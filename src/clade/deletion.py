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
#             The paths are rewritten from a plan built during collection
#             and run once, by the first post_delete of the deletion (#114):
#             one UPDATE per deleted node with surviving descendants,
#             deepest first, its stored path replaced by its parent's
#             (ReplacePathPrefix). The cost does not depend on the size of
#             the subtrees below.
#
# Usage::
#
#     from clade.deletion import ADOPT
#     from clade.fields import descent
#
#     class Department(CladeNode):
#         parent = descent(on_delete=ADOPT)
#
# Refs: DD-014 (#41), DT-020 (#107), #43, #108, #114, #116, #128, #135
# =============================================================================

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary, ref

from django.db.models import F

from clade._batching import in_chunks
from clade.fields import ReplacePathPrefix, get_path_field

if TYPE_CHECKING:
    from django.db.models import ForeignKey, Model, QuerySet
    from django.db.models.deletion import Collector

# The module is internal, apart from ADOPT (DA-021).
__all__ = ["ADOPT"]

# Instance attribute through which each deleted node carries the rewrite plan
# of its deletion: post_delete receives the instances, not the Collector.
_PLAN = "_clade_adopt_plan"


class _RewritePlan:
    """Path prefixes to rewrite once a deletion's rows are gone (#114).

    Holds, for each deleted node with surviving descendants, its stored
    path and its parent's: the node's path without its last label, empty
    for a root. Run once, inside the ``Collector``'s transaction, after
    Django has deleted the rows and updated the adopted children's foreign
    key.

    The plan holds a weak reference to its ``Collector``, alive while that
    ``Collector`` deletes. A deletion that fails after ``ADOPT`` (an error
    in collection or in Django's transaction, rolled back) leaves the plan
    on its instances; once its ``Collector`` is gone, the plan never runs,
    even if one of them is reused in a later deletion.
    """

    def __init__(self, collector: Collector, model: type[Model]) -> None:
        self.collector = ref(collector)
        self.model = model
        self.using: str = collector.using
        # pk of a deleted node -> (its stored path, its parent's path).
        self.prefixes: dict[Any, tuple[str, str]] = {}
        # target -> parents whose children went to Django as a QuerySet,
        # or None once they no longer fit one IN list.
        self.adopted_by: dict[Any, list[Any] | None] = {}
        self.done = False

    def record(self, pk: Any, path: str) -> None:
        """Rewrite the descendants of the deleted node *pk*, stored at *path*."""
        self.prefixes[pk] = (path, path.rpartition(".")[0])

    def children_for(
        self,
        field: ForeignKey,
        target: Any,
        parents: list[Any],
        children: list[Model],
    ) -> QuerySet[Model] | list[Model]:
        """What Django's field update gets to send *children* to *target*.

        Django merges every ``QuerySet`` for one target into a single
        ``UPDATE`` with ``OR``, and sends a list of instances in chunks of
        ``GET_ITERATOR_CHUNK_SIZE`` keys. So: a ``QuerySet`` selecting the
        children by parent while all the parents sent to *target* in this
        deletion fit one ``IN`` list (``in_chunks()``, #128), with room for
        the ``SET`` value of that ``UPDATE`` (#135); the list of children
        past that, where Django's own chunks keep each statement within
        the backend's limits.
        """
        sent = self.adopted_by.get(target, [])
        if sent is not None:
            merged = sent + parents
            if len(list(in_chunks(merged, self.using, reserved=1))) <= 1:
                self.adopted_by[target] = merged
                return self.model._default_manager.using(self.using).filter(
                    **{f"{field.attname}__in": parents}
                )
            self.adopted_by[target] = None
        return children

    def run(self) -> None:
        """One ``UPDATE`` per recorded node, deepest first; then never again.

        Removing a deeper label leaves the shallower prefixes as stored, so
        every rewrite still finds its subtree under the stored path.
        """
        if self.done or self.collector() is None:
            return
        self.done = True
        # Without django-stubs, Field.name reads as str | None.
        path_field = get_path_field(self.model)
        name: str = path_field.name  # type: ignore[reportAssignmentType]
        manager = self.model._default_manager.db_manager(self.using)
        for old, new in sorted(
            self.prefixes.values(), key=lambda p: (-p[0].count("."), p[0])
        ):
            manager.filter(**{f"{name}__descends_from": old}).update(
                **{name: ReplacePathPrefix(F(name), old, new)}
            )


# One plan per deletion and per model: a Collector may delete nodes of
# several CladeNode models. Extended by every ADOPT call of the deletion.
_plans: WeakKeyDictionary[Collector, dict[type[Model], _RewritePlan]] = (
    WeakKeyDictionary()
)


def _plan_for(collector: Collector, model: type[Model]) -> _RewritePlan:
    """Return the rewrite plan of *model* in *collector*'s deletion,
    created on first use."""
    by_model = _plans.setdefault(collector, {})
    if model not in by_model:
        by_model[model] = _RewritePlan(collector, model)
    return by_model[model]


def run_adopt_plan(instance: Model) -> None:
    """Run the rewrite plan *instance* carries, if any (``post_delete``).

    The first deleted node of the deletion runs it; the others find it
    done. Without a plan (Django called ``ADOPT`` for no batch, as no
    deleted node had children) nothing is rewritten, nor with the plan of
    an earlier deletion that failed.
    """
    plan: _RewritePlan | None = vars(instance).pop(_PLAN, None)
    if plan is not None:
        plan.run()


class _AdoptCallable:
    """Re-parent direct children to grandparent before deletion.

    Implemented as a class so that ``deconstruct`` can be declared as a
    proper method — assigning attributes to a ``FunctionType`` is not
    allowed by strict type checkers.

    Use the module-level ``ADOPT`` singleton rather than instantiating
    this class directly.
    """

    def __call__(
        self,
        collector: Collector,
        field: ForeignKey,
        sub_objs: Sequence[Model] | QuerySet[Model],
        using: str,
    ) -> None:
        """Send each child in ``sub_objs`` to its nearest surviving ancestor.

        Django's ``Collector`` gathers the children of a whole deleted
        batch with one ``parent__in`` query and calls ``on_delete`` once
        for that batch, so ``sub_objs`` may mix children of different
        parents. Children are grouped by parent; each group's target is
        found by walking up from its parent while that ancestor is itself
        being deleted (present in ``collector.data``). Stopping at the
        grandparent instead would leave a foreign key to a deleted row
        when a node and its descendant are deleted together.

        The parents and paths of the deleted nodes are read from the
        database, never from the in-memory instances, which may be stale:
        one query per chunk of keys, chunks sized by the backend (#128), so
        that a large deleted batch never exceeds its variable or packet
        limit.

        The deleted nodes crossed by the walk from a surviving child are
        the ones with surviving descendants: each is recorded in the
        deletion's rewrite plan (#114), which every deleted node then
        carries to ``post_delete``.

        The children are handed to Django's field update per target, as a
        ``QuerySet`` while their parents fit one ``IN`` list, so that one
        ``UPDATE`` moves them whatever their number (#114).
        """
        if not sub_objs:
            return

        # Without django-stubs, related_model reads as a cached_property and
        # attname as str | None.
        model: type[Model] = field.related_model  # type: ignore[reportAssignmentType]
        attname: str = field.attname  # type: ignore[reportAssignmentType]
        doomed_objs = [
            obj
            for collected_model, objs in collector.data.items()
            if issubclass(collected_model, model)
            for obj in objs
        ]
        doomed = {obj.pk for obj in doomed_objs}
        path_name = get_path_field(model).name
        parent_of: dict[Any, Any] = {}
        path_of: dict[Any, str] = {}
        for chunk in in_chunks(list(doomed), using):
            for pk, parent_pk, path in (
                model._default_manager.using(using)
                .filter(pk__in=chunk)
                .values_list("pk", attname, path_name)
            ):
                parent_of[pk] = parent_pk
                path_of[pk] = path

        plan = _plan_for(collector, model)
        groups: dict[Any, list[Model]] = {}
        for obj in sub_objs:
            groups.setdefault(getattr(obj, attname), []).append(obj)

        by_target: dict[Any, tuple[list[Any], list[Model]]] = {}
        for parent_pk, children in groups.items():
            survives = any(child.pk not in doomed for child in children)
            target = parent_pk
            while target in doomed:
                if survives and path_of.get(target):
                    plan.record(target, path_of[target])
                target = parent_of.get(target)
            parents, adopted = by_target.setdefault(target, ([], []))
            parents.append(parent_pk)
            adopted.extend(children)

        for target, (parents, adopted) in by_target.items():
            collector.add_field_update(
                field, target, plan.children_for(field, target, parents, adopted)
            )

        for obj in doomed_objs:
            vars(obj)[_PLAN] = plan

    def deconstruct(self) -> tuple[str, list[Any], dict[str, Any]]:
        """Return the dotted import path for Django migration serialisation."""
        return ("clade.deletion.ADOPT", [], {})

    def __repr__(self) -> str:
        return "clade.deletion.ADOPT"


#: Singleton callable — use this in ForeignKey ``on_delete`` arguments.
ADOPT = _AdoptCallable()
