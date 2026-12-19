# =============================================================================
# clade/models.py — CladeNode abstract base class.
#
# Refs: DD-001 (#1), DA-012 (#39), DD-013 (#40), DT-015, DD-016 (#56),
#       DT-020 (#107)
#   #42  model structure
#   #45  NodeManager wiring
#   #46  instance convenience methods
#   #60  extended kinship instance methods
#   #116 field factories, transactional save
#   #126 reparent cycle guard, clean()
#   #138 degree and channel by keyword only
#   #139 on_delete of the parent field, clade.E005
# =============================================================================

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, Self

from django.core.exceptions import ValidationError
from django.db import models, router, transaction

from clade.fields import descent, lineage
from clade.managers import NodeManager
from clade.signals import guarded_save, parent_cycle_message

if TYPE_CHECKING:
    from django.db.models import Model, QuerySet

    from clade.managers import NodeQuerySet

__all__ = ["CladeNode"]


class CladeNode(models.Model):
    """Abstract base class for hierarchical (tree) models.

    Subclass this to create a concrete hierarchical model::

        class Department(CladeNode):
            name = models.CharField(max_length=255)

    The module manages all hierarchy behaviour — queries, path
    maintenance, and deletion strategy.  User code focuses exclusively
    on domain fields.

    Fields
    ------
    parent : ForeignKey (self, nullable) — ``descent()``
        Direct ancestor.  ``None`` for root nodes.
        ``on_delete`` defaults to ``CASCADE``; redeclare the field with
        ``descent(on_delete=ADOPT)`` to re-parent children on deletion, or
        with ``PROTECT`` or ``RESTRICT`` to refuse deleting a node with
        children. Any other value is refused by ``clade.E005``.
    path : LtreeField — ``lineage()``
        Dot-separated integer PK chain (e.g. ``"1.2.4.6"``).
        Stored as ``ltree`` on PostgreSQL, ``VARCHAR`` elsewhere.
        Populated automatically by the post_save signal (clade.signals).
        **Do not write directly.** Redeclare it with
        ``lineage(max_length=...)`` for longer paths, or under another
        name (with ``Meta.ordering`` on that name) to rename it.

    Saving
    ------
    ``save()`` runs inside ``transaction.atomic(savepoint=False)`` so that
    the path maintenance done by the post_save signal belongs to the same
    transaction as the node's own ``INSERT`` or ``UPDATE``. A path refused
    by the length guard (``clade.fields.PathLengthError``) rolls the save
    back; inside a caller's transaction, it marks that transaction for
    rollback, as any database error would.

    A parent that is the node itself or one of its descendants is refused
    before the transaction: ``save()`` raises ``ValueError`` and
    ``clean()`` reports a ``ValidationError`` on ``parent``. Only
    ``save()`` is guarded: ``QuerySet.update()``, ``bulk_update()`` and
    raw SQL bypass it, as they bypass path maintenance.

    Manager
    -------
    ``objects`` is a ``NodeManager`` exposing hierarchy queries::

        Department.objects.ancestors_of(node)
        Department.objects.descendants_of(node)
        Department.objects.siblings_of(node)
        Department.objects.root_of(node)
        Department.objects.piblings_of(node)
        Department.objects.niblings_of(node)
        Department.objects.cousins_of(node, degree=2)

    Instance methods
    ----------------
    Convenience wrappers that delegate to the manager::

        node.ancestors()       → QuerySet
        node.descendants()     → QuerySet
        node.siblings()        → QuerySet
        node.root              → single instance (property)
        node.is_root           → bool (property)
        node.is_leaf           → bool (property)
        node.piblings()        → QuerySet
        node.niblings()        → QuerySet
        node.cousins(degree=2) → QuerySet
        node.affinities(channel=None)         → QuerySet (DD-005, #70)
        node.affinities_grouped(channel=None) → dict[type, QuerySet]

    Ordering
    --------
    Default ordering by ``path`` produces consistent depth-first
    traversal on every backend. A model that renames the path field
    orders on the new name (``clade.E004``).
    """

    objects: ClassVar[NodeManager[Self]] = NodeManager()

    parent = descent()
    # Set at runtime by the descriptor of parent; an annotation only, so that
    # type checkers know it.
    parent_id: Any
    path = lineage()

    class Meta:
        abstract = True
        ordering = ["path"]

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the node and maintain its path in one transaction.

        Django sends ``post_save`` after its own write, outside the
        transaction of that write: without this wrapper, an error raised
        by the path maintenance (such as ``PathLengthError``) would leave
        the node saved with an empty or stale path. ``savepoint=False``
        adds no query inside an existing transaction.

        A parent that is the node itself or one of its descendants is
        refused with ``ValueError`` before the transaction is entered:
        nothing is written, and a caller's transaction is not marked for
        rollback. The stored paths read for this check are the ones the
        path maintenance uses, so the check costs no query.
        """
        using: str = kwargs.get("using") or router.db_for_write(
            type(self), instance=self
        )
        with guarded_save(self, using):
            # django-stubs types atomic() as a context manager; without the
            # stubs it is inferred from its dual decorator/context-manager body.
            with transaction.atomic(  # type: ignore[reportGeneralTypeIssues]
                using=using, savepoint=False
            ):
                super().save(*args, **kwargs)

    # Templates must not call save(). FunctionType declares no alters_data
    # for any type checker: both runs need this ignore.
    save.alters_data = True  # pyright: ignore[reportFunctionMemberAccess]

    def clean(self) -> None:
        """Refuse a parent that is the node itself or one of its descendants.

        Reported as a ``ValidationError`` on ``parent`` (code
        ``parent_cycle``), with the message ``save()`` raises as
        ``ValueError``.
        """
        super().clean()
        using = router.db_for_write(type(self), instance=self)
        message = parent_cycle_message(self, using)
        if message is not None:
            raise ValidationError(
                {"parent": ValidationError(message, code="parent_cycle")}
            )

    # ── Instance convenience methods (#46) ────────────────────────────────────

    def ancestors(self) -> NodeQuerySet[Self]:
        """Return all ancestors, root first.

        Delegates to ``type(self).objects.ancestors_of(self)``.
        The QuerySet follows the model's ``Meta.ordering`` (by path, from
        ``CladeNode``); call ``.order_by()`` for another order.
        """
        return type(self).objects.ancestors_of(self)

    def descendants(self) -> NodeQuerySet[Self]:
        """Return all descendants, depth first.

        Delegates to ``type(self).objects.descendants_of(self)``.
        The QuerySet follows the model's ``Meta.ordering`` (by path, from
        ``CladeNode``); call ``.order_by()`` for another order.
        """
        return type(self).objects.descendants_of(self)

    def siblings(self) -> NodeQuerySet[Self]:
        """Return sibling nodes as a QuerySet (self excluded).

        Delegates to ``type(self).objects.siblings_of(self)``.
        """
        return type(self).objects.siblings_of(self)

    @property
    def root(self) -> Self:
        """Return the root node of this tree (self if already root)."""
        return type(self).objects.root_of(self).get()

    @property
    def is_root(self) -> bool:
        """``True`` if this node has no parent."""
        return self.parent_id is None

    @property
    def is_leaf(self) -> bool:
        """``True`` if this node has no descendants."""
        return not type(self).objects.descendants_of(self).exists()

    # ── Extended kinship (DD-016, #56, #60) ───────────────────────────────────

    def piblings(self) -> NodeQuerySet[Self]:
        """Return siblings of this node's parent as a QuerySet.

        Gender-neutral for aunt/uncle. Fixed degree only in v0.4.0 (see
        DD-016). Delegates to ``type(self).objects.piblings_of(self)``.

        Returns an empty QuerySet if this node is a root (no parent).
        """
        return type(self).objects.piblings_of(self)

    def niblings(self) -> NodeQuerySet[Self]:
        """Return children of this node's siblings as a QuerySet.

        Gender-neutral for nephew/niece. Fixed degree only in v0.4.0
        (see DD-016). Delegates to
        ``type(self).objects.niblings_of(self)``.

        Returns an empty QuerySet if this node has no siblings, or if
        none of its siblings have children.
        """
        return type(self).objects.niblings_of(self)

    def cousins(self, *, degree: int = 2) -> NodeQuerySet[Self]:
        """Return nodes sharing a common ancestor *degree* levels above
        this node, at the same depth (**symmetric degree** — see DD-016).

        ``degree=2`` corresponds to genealogical "1st cousin". Delegates
        to ``type(self).objects.cousins_of(self, degree=degree)``.

        Returns an empty QuerySet if this node has no ancestor *degree*
        levels up.
        """
        return type(self).objects.cousins_of(self, degree=degree)

    # ── Affinity (DD-005, #70) ──────────────────────────────────────────────

    def affinities(self, *, channel: str | None = None) -> QuerySet[Model]:
        """Return a single QuerySet of this node's Affinity partners.

        Delegates to ``type(self).objects.affinities_of(self, channel=...)``.

        Raises ``clade.affinity.HeterogeneousAffinityError`` if the
        result would span more than one partner model — use
        ``affinities_grouped()`` in that case.
        """
        return type(self).objects.affinities_of(self, channel=channel)

    def affinities_grouped(
        self, *, channel: str | None = None
    ) -> dict[type[Model], QuerySet[Model]]:
        """Return ``{partner_model: QuerySet}`` of this node's Affinity
        partners, grouped by model. Never raises — see
        ``clade.affinity.affinities_of_grouped()``.

        Delegates to
        ``type(self).objects.affinities_of_grouped(self, channel=...)``.
        """
        return type(self).objects.affinities_of_grouped(self, channel=channel)
