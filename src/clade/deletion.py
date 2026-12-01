# =============================================================================
# clade/deletion.py — Custom on_delete callables for CladeNode.
#
# Provides:
#     ADOPT   Re-parents direct children to grandparent before deletion.
#             Works with both instance.delete() and QuerySet.delete()
#             because it is a proper on_delete callable, not a delete()
#             override.
#
#             A batch may hold nodes with different parents, or a node
#             and one of its descendants: each child goes to its own
#             nearest surviving ancestor, or becomes a root (#108).
#
# Usage::
#
#     from clade.deletion import ADOPT
#     from clade.fields import descent
#
#     class Department(CladeNode):
#         parent = descent(on_delete=ADOPT)
#
# Refs: DD-014 (#41), DD-020 (#107), #43, #108, #116, #128
# =============================================================================

from clade._batching import in_chunks


class _AdoptCallable:
    """Re-parent direct children to grandparent before deletion.

    Implemented as a class so that ``deconstruct`` can be declared as a
    proper method — assigning attributes to a ``FunctionType`` is not
    allowed by strict type checkers.

    Use the module-level ``ADOPT`` singleton rather than instantiating
    this class directly.
    """

    def __call__(self, collector, field, sub_objs, using) -> None:
        """Send each child in ``sub_objs`` to its nearest surviving ancestor.

        Django's ``Collector`` gathers the children of a whole deleted
        batch with one ``parent__in`` query and calls ``on_delete`` once
        for that batch, so ``sub_objs`` may mix children of different
        parents. Children are grouped by parent; each group's target is
        found by walking up from its parent while that ancestor is itself
        being deleted (present in ``collector.data``). Stopping at the
        grandparent instead would leave a foreign key to a deleted row
        when a node and its descendant are deleted together.

        The parents of the deleted nodes are read from the database, never
        from the in-memory instances, which may be stale: one query per
        chunk of keys, chunks sized by the backend (#128), so that a large
        deleted batch never exceeds its variable or packet limit.
        """
        if not sub_objs:
            return

        model = field.related_model
        doomed = {
            obj.pk
            for collected_model, objs in collector.data.items()
            if issubclass(collected_model, model)
            for obj in objs
        }
        parent_of: dict = {}
        for chunk in in_chunks(list(doomed), using):
            parent_of.update(
                model._default_manager.using(using)
                .filter(pk__in=chunk)
                .values_list("pk", field.attname)
            )

        groups: dict = {}
        for obj in sub_objs:
            groups.setdefault(getattr(obj, field.attname), []).append(obj)

        for parent_pk, children in groups.items():
            target = parent_pk
            while target in doomed:
                target = parent_of.get(target)
            collector.add_field_update(field, target, children)

    def deconstruct(self):
        """Return the dotted import path for Django migration serialisation."""
        return ("clade.deletion.ADOPT", [], {})

    def __repr__(self) -> str:
        return "clade.deletion.ADOPT"


#: Singleton callable — use this in ForeignKey ``on_delete`` arguments.
ADOPT = _AdoptCallable()
