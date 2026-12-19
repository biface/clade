# =============================================================================
# clade/managers.py — Hierarchy query methods for CladeNode.
#
# NodeQuerySet   Custom QuerySet with hierarchy traversal methods.
#                All methods return QuerySets in the model's Meta.ordering
#                (by path, from CladeNode, unless a subclass changes it).
#
# NodeManager    Manager that exposes NodeQuerySet methods at class level.
#
# Backend dispatch
# ----------------
# NodeQuerySet detects the active backend via connection.vendor and
# selects the appropriate query strategy:
#
#   PostgreSQL   Uses native ltree operators via LtreeField lookups:
#                  ancestors_of  → path @> node.path  (AncestorOf lookup)
#                  descendants_of → path <@ node.path  (DescendantOf lookup)
#
#   Other        Uses portable Django ORM queries:
#                  ancestors_of  → path__in=[list of ancestor paths]
#                  descendants_of → path__descends_from=node.path (#125)
#
# The dispatch is transparent to the caller — the public API is identical
# on all backends. The developer never interacts with connection.vendor.
#
# LtreeField detection
# --------------------
# NodeQuerySet locates the LtreeField through get_path_field(), the
# resolver shared with the path-maintenance signals (DT-020, #116). This
# allows CladeNode subclasses to rename the field without breaking clade.
# Exactly one LtreeField per model is enforced at runtime.
#
# Kinship on parent_id
# --------------------
# siblings_of() and piblings_of() compare parent_id values and never load
# the parent object; a root has no sibling, so two trees of a forest share
# no kinship (#115). piblings_of() reads the grandparent's key from the
# node's own path when that path matches the node (#131): the planner then
# filters parent_id on a value and uses its index, where a subquery hid
# the value and let PostgreSQL walk a whole flat family.
#
# Options by keyword only
# -----------------------
# cousins_of() takes ``degree``, affinities_of() and affinities_of_grouped()
# take ``channel``, by keyword only, as across the public API (#138).
#
# Typing
# ------
# NodeQuerySet and NodeManager are generic in the node model, so that
# Person.objects.ancestors_of(p) reads as a NodeQuerySet[Person] (#140).
# Generic[_N] is spelled out: without django-stubs, Django's QuerySet and
# Manager are not generic. Both accept a subscript at runtime.
#
# Refs: DT-003 (#3), DD-013 (#40), DT-015, DD-016 (#56), DT-020 (#107), #45,
#       #115, #116, #131, #138, #140
# =============================================================================

from __future__ import annotations

from typing import TYPE_CHECKING, Generic, Self, TypeVar, cast

from django.db import connection, models
from django.db.models import Subquery, Value
from django.db.models.functions import Length, Replace

from clade.fields import LtreeField, NLevel, get_path_field

if TYPE_CHECKING:
    from django.db.models import ForeignKey, Model, QuerySet

    from clade.models import CladeNode

__all__ = ["NodeManager", "NodeQuerySet"]

_N = TypeVar("_N", bound="CladeNode")


def _parent_field(node: CladeNode) -> ForeignKey:
    """The parent foreign key of *node*'s model."""
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = node._meta  # type: ignore[reportAttributeAccessIssue]
    # get_field() is typed for any field; "parent" is descent()'s ForeignKey.
    return cast("ForeignKey", meta.get_field("parent"))


def _cached_parent(node: _N) -> _N | None:
    """*node*'s cached parent object, if it can stand for ``parent_id``.

    ``None`` when the parent is not cached, when the cache no longer
    matches ``parent_id``, or when the cached parent was deleted (Django
    sets its primary key to ``None``): never a query.
    """
    field = _parent_field(node)
    if not field.is_cached(node):
        return None
    # The parent of a node is a node of the same model.
    parent = cast("_N | None", field.get_cached_value(node))
    if parent is None or parent.pk is None or parent.pk != node.parent_id:
        return None
    return parent


#: Returned by _grandparent_from_path() when the path cannot tell.
_UNKNOWN = object()


def _grandparent_from_path(node: CladeNode) -> object:
    """The key of *node*'s grandparent as its path names it (#131).

    Every label of a path is the key of a node (``_join()`` in
    ``clade.signals``), so a path ``... .g.p.n`` names the grandparent
    ``g``. ``None`` when the parent is a root (two labels); ``_UNKNOWN``
    when the path cannot be trusted: not loaded (deferred), empty, or not
    ending with the node's key and ``parent_id``, as when ``parent_id``
    was changed in memory. Never a query.
    """
    field = get_path_field(type(node))
    # Without django-stubs, Field.attname reads as str | None.
    attname: str = field.attname  # type: ignore[reportAssignmentType]
    path: str | None = vars(node).get(attname)
    if not path:
        return _UNKNOWN
    labels = path.split(".")
    if (
        len(labels) < 2
        or labels[-1] != str(node.pk)
        or labels[-2] != str(node.parent_id)
    ):
        return _UNKNOWN
    return labels[-3] if len(labels) > 2 else None


class NodeQuerySet(models.QuerySet[_N], Generic[_N]):
    """QuerySet with hierarchy traversal for CladeNode subclasses."""

    # ── LtreeField detection ──────────────────────────────────────────────────

    def _path_field(self) -> LtreeField:
        """Return the path field of this model (``get_path_field()``).

        The field may be renamed in CladeNode subclasses. Raises
        ``ImproperlyConfigured`` if the model has zero or more than one
        ``LtreeField``.
        """
        assert self.model is not None  # noqa: S101
        return get_path_field(self.model)

    # ── Traversal ─────────────────────────────────────────────────────────────

    def ancestors_of(self, node: _N) -> Self:
        """Return all ancestors of *node* (root to direct parent).

        On PostgreSQL, uses the native ltree ``@>`` operator via the
        ``ancestor_of`` lookup registered on ``LtreeField``.

        On other backends, builds a Python list of ancestor paths and
        issues a single ``IN`` query.

        The QuerySet follows the model's ``Meta.ordering``: by path, root
        first, as set by ``CladeNode`` unless a subclass changes it. Call
        ``.order_by()`` for another order.

        Returns an empty QuerySet for root nodes (no ancestors).
        """
        field = self._path_field()
        # Without django-stubs, Field.name reads as str | None.
        field_name: str = field.name  # type: ignore[reportAssignmentType]
        node_path = getattr(node, field_name)
        if not node_path:
            return self.none()
        if connection.vendor == "postgresql":
            return self.filter(**{f"{field_name}__ancestor_of": node_path}).exclude(
                pk=node.pk
            )
        parts = node_path.split(".")
        ancestor_paths = [".".join(parts[:i]) for i in range(1, len(parts))]
        if not ancestor_paths:
            return self.none()
        return self.filter(**{f"{field_name}__in": ancestor_paths})

    def descendants_of(self, node: _N) -> Self:
        """Return all descendants of *node* (children, grandchildren, …).

        Uses the portable ``descends_from`` lookup: ltree ``<@`` on
        PostgreSQL, an index-friendly range on the path elsewhere — single
        SQL statement on every backend (#125).

        The QuerySet follows the model's ``Meta.ordering``: by path, depth
        first, as set by ``CladeNode`` unless a subclass changes it. Call
        ``.order_by()`` for another order.

        Returns an empty QuerySet for leaf nodes.
        """
        field = self._path_field()
        # Without django-stubs, Field.name reads as str | None.
        field_name: str = field.name  # type: ignore[reportAssignmentType]
        node_path = getattr(node, field_name)
        if not node_path:
            return self.none()
        return self.filter(**{f"{field_name}__descends_from": node_path})

    def siblings_of(self, node: _N) -> Self:
        """Return nodes sharing the same parent as *node*.

        *node* itself is excluded from the result.

        Returns an empty QuerySet for root nodes and for only-children.
        Roots have no parent: each starts its own family, and two roots
        are not siblings (#115).

        Filters on ``parent_id``: the parent is never loaded, and building
        the QuerySet costs no query.
        """
        if node.parent_id is None:
            return self.none()
        return self.filter(parent_id=node.parent_id).exclude(pk=node.pk)

    def root_of(self, node: _N) -> Self:
        """Return the root of the tree containing *node*.

        If *node* is already the root, returns a QuerySet containing
        *node* itself.
        """
        field = self._path_field()
        # Without django-stubs, Field.name reads as str | None.
        field_name: str = field.name  # type: ignore[reportAssignmentType]
        node_path = getattr(node, field_name)
        if not node_path:
            return self.none()
        root_path = node_path.split(".")[0]
        return self.filter(**{field_name: root_path})

    # ── Extended kinship (DD-016, #56) ────────────────────────────────────────

    def piblings_of(self, node: _N) -> Self:
        """Return siblings of *node*'s parent (gender-neutral aunt/uncle).

        Fixed degree only in v0.4.0 — no "grand-pibling" (see DD-016).

        Returns an empty QuerySet if *node* is a root, or if its parent is
        one (roots are not siblings, see ``siblings_of()``).

        The parent is never loaded (#115); building the QuerySet costs no
        query. The grandparent's key comes, in this order:

        - from the cached parent object, still pointed to by ``parent_id``
          and not deleted (Django sets a deleted instance's primary key to
          ``None``);
        - when no parent is cached, from the node's path, if it ends with
          the node's key and ``parent_id`` (#131). Like ``ancestors_of()``,
          this trusts the path the instance was loaded with;
        - otherwise from a subquery on the parent's key, in the single
          query that evaluates the QuerySet. A parent that is a root, or no
          longer exists, yields ``NULL`` there, hence no row.

        A cached parent that cannot be used (deleted, or no longer the one
        ``parent_id`` names) marks a stale instance: its path is not read.
        """
        if node.parent_id is None:
            return self.none()
        parent = _cached_parent(node)
        if parent is not None:
            if parent.parent_id is None:
                return self.none()
            return self.filter(parent_id=parent.parent_id).exclude(pk=parent.pk)
        if not _parent_field(node).is_cached(node):
            grandparent = _grandparent_from_path(node)
            if grandparent is None:
                return self.none()
            if grandparent is not _UNKNOWN:
                return self.filter(parent_id=grandparent).exclude(pk=node.parent_id)
        manager = type(node)._base_manager.using(self.db)
        grandparent = manager.filter(pk=node.parent_id).values("parent_id")[:1]
        return self.filter(parent_id=Subquery(grandparent)).exclude(pk=node.parent_id)

    def niblings_of(self, node: _N) -> Self:
        """Return children of *node*'s siblings (gender-neutral nephew/niece).

        Fixed degree only in v0.4.0 (see DD-016). Implemented as
        ``filter(parent__in=siblings_of(node))`` — introduces no new SQL
        beyond the existing ``siblings_of()`` primitive.

        Returns an empty QuerySet if *node* has no siblings, or if none
        of *node*'s siblings have children.
        """
        return self.filter(parent__in=self.siblings_of(node))

    def cousins_of(self, node: _N, *, degree: int = 2) -> Self:
        """Return nodes sharing a common ancestor exactly *degree* levels
        above *node*, at the same depth as *node* (**symmetric degree**,
        not genealogical ``degree``/``removed`` — see DD-016).

        ``degree=2`` corresponds to genealogical "1st cousin"; ``degree=3``
        to "2nd cousin". ``degree=1`` is degenerate and returns the same
        set as ``siblings_of()``.

        This definition is symmetric: it does **not** cover genealogical
        "removed" cousins (candidates at a different depth than *node*
        that share a common ancestor at an equivalent distance). That
        parameter is deferred to post-v1.0.0 (see DD-016).

        Returns an empty QuerySet if *node* has no ancestor *degree*
        levels up (i.e. *node* is too close to the root).

        Raises
        ------
        ValueError
            If *degree* is less than 1.
        """
        if degree < 1:
            raise ValueError(f"degree must be >= 1, got {degree!r}")

        field = self._path_field()
        # Without django-stubs, Field.name reads as str | None.
        field_name: str = field.name  # type: ignore[reportAssignmentType]
        node_path = getattr(node, field_name)
        if not node_path:
            return self.none()

        parts = node_path.split(".")
        if len(parts) <= degree:
            return self.none()

        ancestor_path = ".".join(parts[: len(parts) - degree])
        closer_ancestor_path = (
            node_path if degree == 1 else ".".join(parts[: len(parts) - (degree - 1)])
        )

        # descends_from is strict (#125): the closer branch is excluded as
        # its descendants plus closer_ancestor_path itself, which also removes
        # node when degree == 1 (closer_ancestor_path == node_path).
        candidates = (
            self.filter(**{f"{field_name}__descends_from": ancestor_path})
            .exclude(**{f"{field_name}__descends_from": closer_ancestor_path})
            .exclude(**{field_name: closer_ancestor_path})
        )
        if connection.vendor == "postgresql":
            return candidates.annotate(_nlevel=NLevel(field_name)).filter(
                _nlevel=len(parts)
            )
        return candidates.annotate(
            _dots=Length(field_name)
            - Length(Replace(field_name, Value("."), Value(""))),
        ).filter(_dots=len(parts) - 1)


class NodeManager(
    # Without django-stubs, Manager takes no type argument.
    models.Manager[_N],  # type: ignore[reportInvalidTypeArguments]
    Generic[_N],
):
    """Manager that surfaces NodeQuerySet methods at the class level."""

    def get_queryset(self) -> NodeQuerySet[_N]:
        """Return a ``NodeQuerySet`` on the manager's model and database."""
        return NodeQuerySet(self.model, using=self._db)

    # Proxy methods — enable ConcreteModel.objects.ancestors_of(node)

    def ancestors_of(self, node: _N) -> NodeQuerySet[_N]:
        """Shortcut for ``get_queryset().ancestors_of()``."""
        return self.get_queryset().ancestors_of(node)

    def descendants_of(self, node: _N) -> NodeQuerySet[_N]:
        """Shortcut for ``get_queryset().descendants_of()``."""
        return self.get_queryset().descendants_of(node)

    def siblings_of(self, node: _N) -> NodeQuerySet[_N]:
        """Shortcut for ``get_queryset().siblings_of()``."""
        return self.get_queryset().siblings_of(node)

    def root_of(self, node: _N) -> NodeQuerySet[_N]:
        """Shortcut for ``get_queryset().root_of()``."""
        return self.get_queryset().root_of(node)

    def piblings_of(self, node: _N) -> NodeQuerySet[_N]:
        """Shortcut for ``get_queryset().piblings_of()``."""
        return self.get_queryset().piblings_of(node)

    def niblings_of(self, node: _N) -> NodeQuerySet[_N]:
        """Shortcut for ``get_queryset().niblings_of()``."""
        return self.get_queryset().niblings_of(node)

    def cousins_of(self, node: _N, *, degree: int = 2) -> NodeQuerySet[_N]:
        """Shortcut for ``get_queryset().cousins_of()``."""
        return self.get_queryset().cousins_of(node, degree=degree)

    # ── Affinity (DD-005, #70) ──────────────────────────────────────────────
    # Not NodeQuerySet methods: Affinity queries a different table
    # (clade.affinity.Affinity), not self.model — logic lives in
    # clade/affinity.py, these are thin proxies.

    def affinities_of(self, node: _N, *, channel: str | None = None) -> QuerySet[Model]:
        """Same as :func:`clade.affinity.affinities_of`."""
        from clade.affinity import affinities_of

        return affinities_of(node, channel=channel)

    def affinities_of_grouped(
        self, node: _N, *, channel: str | None = None
    ) -> dict[type[Model], QuerySet[Model]]:
        """Same as :func:`clade.affinity.affinities_of_grouped`."""
        from clade.affinity import affinities_of_grouped

        return affinities_of_grouped(node, channel=channel)
