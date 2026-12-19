# =============================================================================
# clade/signals.py — Path maintenance signal handlers.
#
# Maintains the path field on all concrete CladeNode subclasses:
#
#   save()      Before any write, CladeNode.save() enters guarded_save():
#               one query reads the stored paths of the new parent and of
#               the node, refuses a parent that is the node itself or one
#               of its descendants (ValueError), and hands both paths to
#               post_save, which then reads nothing more (#126).
#
#   post_save   Recalculates path after create or reparent.
#               On reparent, rewrites the node and its whole subtree in one
#               UPDATE (#113): the node gets its exact path through a CASE,
#               its descendants the new prefix (ReplacePathPrefix). The
#               subtree is selected from the node's stored path, never its
#               in-memory one, which may be stale (#126).
#               Refuses a path longer than the path field's max_length
#               (PathLengthError), before writing any path: the node's in
#               Python, its subtree's through one read of the longest
#               descendant path, only when the path grows.
#
#   post_delete Rewrites the paths of the surviving descendants, by the
#               parent foreign key's on_delete (#114): nothing under
#               CASCADE, PROTECT or RESTRICT, which leave no surviving
#               descendant (#139); under ADOPT, the plan built during
#               collection, run once per deletion (clade/deletion.py);
#               otherwise a recomputation of every descendant path, reached
#               only by a project that silences clade.E005. ADOPT only
#               removes labels from paths: no length check is needed.
#
# The path field is resolved by get_path_field(), never written "path" by
# hand: a CladeNode subclass may rename it (DT-020, #116).
#
# A save sent with raw=True (loaddata, fixtures) is left alone: the row is
# stored as the fixture describes it, path included, and the parent may
# not be loaded yet. clade_rebuild restores consistency after a load
# (#122).
#
# Signals are connected in CladeConfig.ready() (clade/apps.py).
# Using sender-specific connections via dispatch_uid prevents duplicate
# handler registration when the app is reloaded (e.g. in tests).
#
# Subtrees are selected with the descends_from lookup, served by the path
# field's index on every backend (#125).
#
# Refs: DD-013 (#40), DD-014 (#41), DT-020 (#107), DA-021 (#133), #44, #113,
#       #114, #116, #122, #125, #126, #139
# =============================================================================

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, cast

from django.db.models import (
    CASCADE,
    PROTECT,
    RESTRICT,
    Case,
    F,
    Q,
    TextField,
    Value,
    When,
)
from django.db.models.functions import Cast, Length

from clade.deletion import ADOPT, run_adopt_plan
from clade.fields import (
    LtreeField,
    PathLengthError,
    ReplacePathPrefix,
    get_path_field,
)

if TYPE_CHECKING:
    from django.db.models import ForeignKey, Model

    from clade.models import CladeNode

# Instance attribute through which guarded_save() hands the stored paths
# (new parent, node) to on_cladenode_save(). Set right before the write,
# removed by the handler or on leaving guarded_save(): it never outlives
# one save.
_SAVED_PATHS = "_clade_saved_paths"


def _join(parent_path: str | None, pk: Any) -> str:
    """``parent_path + '.' + str(pk)``, or ``str(pk)`` without a parent path."""
    return f"{parent_path}.{pk}" if parent_path else str(pk)


def _compute_path(instance: CladeNode, field_name: str) -> str:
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
    return _join(parent[field_name] if parent else None, instance.pk)


def _read_paths(
    instance: CladeNode, field_name: str, using: str | None
) -> tuple[str | None, str | None]:
    """Return the stored paths ``(new parent, node)`` in one query.

    The node's own row is read only when it has a key; a missing row (a
    node not saved yet) gives ``None``.
    """
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = instance._meta  # type: ignore[reportAttributeAccessIssue]
    parent_id = meta.pk.to_python(instance.parent_id)
    pk = instance.pk
    keys = [parent_id] if pk is None else [parent_id, pk]
    stored = dict(
        type(instance)
        ._default_manager.db_manager(using)
        .filter(pk__in=keys)
        .values_list("pk", field_name)
    )
    return stored.get(parent_id), (None if pk is None else stored.get(pk))


def _cycle_message(
    instance: CladeNode, parent_path: str | None, path: str | None
) -> str | None:
    """Return why the new parent is refused, or ``None`` if it is accepted.

    Refused when the new parent is the node itself, or when its stored
    path equals the node's stored path or starts with it followed by the
    separator: the node would become its own ancestor. A node without a
    stored path yet is checked on its key only.
    """
    pk = instance.pk
    if pk is None:
        return None
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = instance._meta  # type: ignore[reportAttributeAccessIssue]
    parent_id = meta.pk.to_python(instance.parent_id)
    if parent_id == pk:
        cyclic = True
    elif path and parent_path:
        cyclic = parent_path == path or parent_path.startswith(path + ".")
    else:
        cyclic = False
    if not cyclic:
        return None
    label = meta.label
    return (
        f"Cannot move {label} pk={pk} under pk={parent_id}: the new parent is "
        "the node itself or one of its descendants."
    )


def _check_parent(
    instance: CladeNode, using: str | None
) -> tuple[str | None, tuple[str | None, str | None] | None]:
    """Return ``(refusal message or None, stored paths or None)``.

    The new parent being the node itself is refused without a query;
    otherwise the stored paths are read once.
    """
    message = _cycle_message(instance, None, None)
    if message is not None:
        return message, None
    field = get_path_field(type(instance))
    # Without django-stubs, Field.name reads as str | None.
    name: str = field.name  # type: ignore[reportAssignmentType]
    paths = _read_paths(instance, name, using)
    return _cycle_message(instance, *paths), paths


def parent_cycle_message(instance: CladeNode, using: str | None = None) -> str | None:
    """Return why the node's parent would close a cycle, or ``None``.

    Used by ``CladeNode.clean()``.
    """
    if instance.parent_id is None:
        return None
    return _check_parent(instance, using)[0]


@contextmanager
def guarded_save(instance: CladeNode, using: str | None) -> Generator[None, None, None]:
    """Refuse a cyclic parent, then hand the stored paths to ``post_save``.

    Entered by ``CladeNode.save()`` before its transaction, so a refusal
    writes nothing and leaves a caller's transaction usable. A root reads
    nothing: it cannot close a cycle. The paths are removed on exit,
    whether the save succeeded or not.

    Raises ``ValueError`` when the new parent is the node itself or one of
    its descendants.
    """
    vars(instance).pop(_SAVED_PATHS, None)
    if instance.parent_id is not None:
        message, paths = _check_parent(instance, using)
        if message is not None:
            raise ValueError(message)
        vars(instance)[_SAVED_PATHS] = paths
    try:
        yield
    finally:
        vars(instance).pop(_SAVED_PATHS, None)


def _check_length(model: type[Model], pk: Any, path: str, field: LtreeField) -> None:
    """Raise ``PathLengthError`` if *path* exceeds the field's max_length."""
    if field.max_length is not None and len(path) > field.max_length:
        raise PathLengthError(model, pk, path, field)


def _check_subtree_length(
    model: type[Model], field: LtreeField, old: str, new: str
) -> None:
    """Raise ``PathLengthError`` if a descendant's new path would be too long.

    Every descendant path changes by the same amount as the node's, so only
    the longest one needs checking, and only when the path grows: one query
    in that case, none otherwise. The error names that descendant.
    """
    if field.max_length is None or len(new) <= len(old):
        return
    # Without django-stubs, Field.name reads as str | None.
    name: str = field.name  # type: ignore[reportAssignmentType]
    longest = (
        model._default_manager.filter(**{f"{name}__descends_from": old})
        # PostgreSQL has no length(ltree): measure the text form.
        .annotate(_clade_length=Length(Cast(F(name), output_field=TextField())))
        .order_by("-_clade_length")
        .values_list("pk", name)
        .first()
    )
    if longest is not None:
        pk, path = longest
        _check_length(model, pk, new + path[len(old) :], field)


def on_cladenode_save(
    sender: type[CladeNode], instance: CladeNode, created: bool, **kwargs: Any
) -> None:
    """Post-save: maintain the path field.

    Recalculates the path for the saved instance.  If the node was
    reparented (i.e. the path changed and the node is not new), rewrites
    the node and all its descendants in one ``UPDATE`` (#113).

    Every new path is checked against the path field's max_length before
    the first write; ``CladeNode.save()`` runs in a transaction, so a
    refusal also rolls back the node's own write.

    The paths read by ``guarded_save()`` are used when present: the
    parent's for the new path, the node's stored one as the old path, so
    that a stale in-memory instance still moves its real subtree. Without
    them (``save_base()`` called directly, or a root), the parent path is
    read here and the in-memory path is taken as the old one.

    Uses ``QuerySet.update()`` to avoid re-triggering ``post_save``
    and to update the database without loading the full instance.

    Does nothing for a raw save (``loaddata``): the fixture's path is kept
    as stored (#122).
    """
    if kwargs.get("raw"):
        return
    field = get_path_field(sender)
    # Without django-stubs, Field.name reads as str | None.
    name: str = field.name  # type: ignore[reportAssignmentType]
    old_path = getattr(instance, name)
    paths = vars(instance).pop(_SAVED_PATHS, None)
    if paths is None:
        new_path = _compute_path(instance, name)
    else:
        parent_path, stored_path = paths
        new_path = _join(parent_path, instance.pk)
        if stored_path is not None:
            old_path = stored_path

    if new_path == old_path:
        setattr(instance, name, new_path)  # Refresh a stale in-memory path.
        return  # Nothing changed — skip DB write.

    _check_length(sender, instance.pk, new_path, field)
    manager = sender._default_manager

    if old_path and not created:
        # Reparent: the node and its subtree in one UPDATE (#113). The node
        # gets its exact path; its descendants get the new prefix.
        _check_subtree_length(sender, field, old_path, new_path)
        manager.filter(
            Q(pk=instance.pk) | Q(**{f"{name}__descends_from": old_path})
        ).update(
            **{
                name: Case(
                    When(pk=instance.pk, then=Value(new_path, output_field=field)),
                    default=ReplacePathPrefix(F(name), old_path, new_path),
                    output_field=field,
                )
            }
        )
    else:
        # New node, or a node without a stored path yet: its row only.
        manager.filter(pk=instance.pk).update(**{name: new_path})
    setattr(instance, name, new_path)  # Keep in-memory instance consistent.


def on_cladenode_delete(
    sender: type[CladeNode], instance: CladeNode, **kwargs: Any
) -> None:
    """Post-delete: rewrite the paths of the surviving descendants.

    Chosen by the ``on_delete`` of the parent foreign key (#114):

    - ``CASCADE``, ``PROTECT``, ``RESTRICT``: no descendant survives the
      deletion (``PROTECT`` and ``RESTRICT`` refuse one that would leave a
      descendant behind); nothing to do (#139).
    - ``ADOPT``: run the rewrite plan built during collection, once per
      deletion (``clade.deletion``); a node without one has nothing to
      rewrite.
    - Anything else (``SET_NULL``, ``SET(...)``, ``DO_NOTHING``), refused by
      ``clade.E005`` and reached only by a project that silences it:
      recompute every descendant path, below.

    The generic recomputation runs after Django has updated the children's
    foreign key: their ``parent_id`` is right, their path is still the old
    one. Nodes are processed in path order (shallow before deep) so that
    each node's updated path is in the DB when its children are processed.
    """
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = sender._meta  # type: ignore[reportAttributeAccessIssue]
    # get_field() is typed for any field; "parent" is descent()'s ForeignKey.
    fk = cast("ForeignKey", meta.get_field("parent"))
    # Without django-stubs, remote_field reads as optional.
    on_delete = fk.remote_field.on_delete  # type: ignore[reportOptionalMemberAccess]
    if on_delete is CASCADE or on_delete is PROTECT or on_delete is RESTRICT:
        return
    if on_delete is ADOPT:
        run_adopt_plan(instance)
        return

    # Without django-stubs, Field.name reads as str | None.
    name: str = get_path_field(sender).name  # type: ignore[reportAssignmentType]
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
