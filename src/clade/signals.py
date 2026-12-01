# =============================================================================
# clade/signals.py — Path maintenance signal handlers.
#
# Maintains the path field on all concrete CladeNode subclasses:
#
#   post_save   Recalculates path after create or reparent.
#               Cascades path update to all descendants on reparent.
#               Refuses a path longer than the path field's max_length
#               (PathLengthError), before writing any path.
#
#   post_delete Recalculates paths for nodes adopted by ADOPT callable.
#               Triggered after the FK bulk-update made by ADOPT. ADOPT
#               only removes labels from paths: no length check is needed.
#
# The path field is resolved by get_path_field(), never written "path" by
# hand: a CladeNode subclass may rename it (DD-020, #116).
#
# Signals are connected in CladeConfig.ready() (clade/apps.py).
# Using sender-specific connections via dispatch_uid prevents duplicate
# handler registration when the app is reloaded (e.g. in tests).
#
# Subtrees are selected with the descends_from lookup, served by the path
# field's index on every backend (#125).
#
# Refs: DD-013 (#40), DD-014 (#41), DD-020 (#107), #44, #116, #125
# =============================================================================

from clade.fields import LtreeField, PathLengthError, get_path_field


def _compute_path(instance, field_name: str) -> str:
    """Compute the materialized path for a CladeNode instance.

    Returns ``str(pk)`` for root nodes and
    ``parent_path + '.' + str(pk)`` for child nodes.

    Fetches the parent's path from the database to guarantee consistency
    even when the in-memory instance is stale.
    """
    if instance.parent_id is None:
        return str(instance.pk)

    parent = (
        type(instance)
        ._default_manager.filter(pk=instance.parent_id)
        .values(field_name)
        .first()
    )
    parent_path = parent[field_name] if parent and parent[field_name] else ""
    return f"{parent_path}.{instance.pk}" if parent_path else str(instance.pk)


def _check_length(model, pk, path: str, field: LtreeField) -> None:
    """Raise ``PathLengthError`` if *path* exceeds the field's max_length."""
    if field.max_length is not None and len(path) > field.max_length:
        raise PathLengthError(model, pk, path, field)


def _plan_subtree_paths(
    model, field: LtreeField, old_root_path: str, new_root_path: str
) -> list[tuple]:
    """Return ``(pk, new_path)`` for every descendant after a reparent.

    Replaces the ``old_root_path + '.'`` prefix with ``new_root_path + '.'``
    and checks every new path against the field's max_length, so that a
    refusal happens before anything is written.
    """
    old_prefix = old_root_path + "."
    new_prefix = new_root_path + "."
    name: str = field.name  # type: ignore[assignment]

    descendants = (
        model._default_manager.filter(**{f"{name}__descends_from": old_root_path})
        .order_by(name)
        .values_list("pk", name)
    )
    plan = []
    for pk, path in descendants:
        new_path = new_prefix + path[len(old_prefix) :]
        _check_length(model, pk, new_path, field)
        plan.append((pk, new_path))
    return plan


def on_cladenode_save(sender, instance, created, **kwargs) -> None:
    """Post-save: maintain the path field.

    Recalculates the path for the saved instance.  If the node was
    reparented (i.e. the path changed and the node is not new),
    cascades the path update to all descendants.

    Every new path is checked against the path field's max_length before
    the first write; ``CladeNode.save()`` runs in a transaction, so a
    refusal also rolls back the node's own write.

    Uses ``QuerySet.update()`` to avoid re-triggering ``post_save``
    and to update the database without loading the full instance.
    """
    field = get_path_field(sender)
    name: str = field.name  # type: ignore[assignment]
    old_path = getattr(instance, name)
    new_path = _compute_path(instance, name)

    if new_path == old_path:
        return  # Nothing changed — skip DB write.

    _check_length(sender, instance.pk, new_path, field)
    plan = (
        _plan_subtree_paths(sender, field, old_path, new_path)
        if old_path and not created
        else []
    )

    # Persist the new path without re-triggering post_save.
    sender._default_manager.filter(pk=instance.pk).update(**{name: new_path})
    setattr(instance, name, new_path)  # Keep in-memory instance consistent.

    # Node was reparented — cascade to descendants.
    for pk, path in plan:
        sender._default_manager.filter(pk=pk).update(**{name: path})


def on_cladenode_delete(sender, instance, **kwargs) -> None:
    """Post-delete: recalculate paths for adopted descendants.

    Called after ``ADOPT`` has bulk-updated the FK on direct children.
    At this point the children's ``parent_id`` is correct (points to
    grandparent) but their path is still the old one.

    Processes nodes in path order (shallow before deep) so that each
    node's updated path is in the DB when its children are processed.
    """
    name: str = get_path_field(sender).name  # type: ignore[assignment]
    instance_path = getattr(instance, name)
    if not instance_path:
        return

    # All formerly-descendant nodes have stale paths.
    stale = list(
        sender._default_manager.filter(
            **{f"{name}__descends_from": instance_path}
        ).order_by(name)
    )
    for node in stale:
        new_path = _compute_path(node, name)
        if new_path != getattr(node, name):
            sender._default_manager.filter(pk=node.pk).update(**{name: new_path})
