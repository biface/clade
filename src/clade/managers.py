# =============================================================================
# clade/managers.py — Hierarchy query methods for CladeNode.
#
# NodeQuerySet   Custom QuerySet with hierarchy traversal methods.
#                All methods return QuerySets (unordered by default).
#                Callers apply .order_by(field_name) when order matters.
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
# resolver shared with the path-maintenance signals (DD-020, #116). This
# allows CladeNode subclasses to rename the field without breaking clade.
# Exactly one LtreeField per model is enforced at runtime.
#
# Kinship on parent_id
# --------------------
# siblings_of() and piblings_of() compare parent_id values and never load
# the parent object; a root has no sibling, so two trees of a forest share
# no kinship (#115).
#
# Refs: DD-003 (#3), DD-013 (#40), DD-015, DD-016 (#56), DD-020 (#107), #45,
#       #115, #116
# =============================================================================

from __future__ import annotations

from django.db import connection, models
from django.db.models import Subquery, Value
from django.db.models.functions import Length, Replace

from clade.fields import LtreeField, NLevel, get_path_field


def _cached_parent(node):
    """*node*'s cached parent object, if it can stand for ``parent_id``.

    ``None`` when the parent is not cached, when the cache no longer
    matches ``parent_id``, or when the cached parent was deleted (Django
    sets its primary key to ``None``): never a query.
    """
    field = node._meta.get_field("parent")
    if not field.is_cached(node):
        return None
    parent = field.get_cached_value(node)
    if parent is None or parent.pk is None or parent.pk != node.parent_id:
        return None
    return parent


class NodeQuerySet(models.QuerySet):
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

    def ancestors_of(self, node):
        """Return all ancestors of *node* (root to direct parent).

        On PostgreSQL, uses the native ltree ``@>`` operator via the
        ``ancestor_of`` lookup registered on ``LtreeField``.

        On other backends, builds a Python list of ancestor paths and
        issues a single ``IN`` query.

        Returns an **unordered** QuerySet; call ``.order_by(field_name)``
        for root-first ordering.

        Returns an empty QuerySet for root nodes (no ancestors).
        """
        field = self._path_field()
        field_name: str = field.name  # type: ignore[assignment]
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

    def descendants_of(self, node):
        """Return all descendants of *node* (children, grandchildren, …).

        Uses the portable ``descends_from`` lookup: ltree ``<@`` on
        PostgreSQL, an index-friendly range on the path elsewhere — single
        SQL statement on every backend (#125).

        Returns an **unordered** QuerySet; call ``.order_by(field_name)``
        for depth-first ordering.

        Returns an empty QuerySet for leaf nodes.
        """
        field = self._path_field()
        field_name: str = field.name  # type: ignore[assignment]
        node_path = getattr(node, field_name)
        if not node_path:
            return self.none()
        return self.filter(**{f"{field_name}__descends_from": node_path})

    def siblings_of(self, node):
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

    def root_of(self, node):
        """Return the root of the tree containing *node*.

        If *node* is already the root, returns a QuerySet containing
        *node* itself.
        """
        field = self._path_field()
        field_name: str = field.name  # type: ignore[assignment]
        node_path = getattr(node, field_name)
        if not node_path:
            return self.none()
        root_path = node_path.split(".")[0]
        return self.filter(**{field_name: root_path})

    # ── Extended kinship (DD-016, #56) ────────────────────────────────────────

    def piblings_of(self, node):
        """Return siblings of *node*'s parent (gender-neutral aunt/uncle).

        Fixed degree only in v0.4.0 — no "grand-pibling" (see DD-016).

        Returns an empty QuerySet if *node* is a root, or if its parent is
        one (roots are not siblings, see ``siblings_of()``).

        The parent is never loaded (#115). Its own parent comes from the
        cached parent object when there is one, still pointed to by
        ``parent_id`` and not deleted (Django sets a deleted instance's
        primary key to ``None``); otherwise from a subquery on its key, in
        the single query that evaluates the QuerySet. A parent that is a
        root, or no longer exists, yields ``NULL`` there, hence no row.
        """
        if node.parent_id is None:
            return self.none()
        parent = _cached_parent(node)
        if parent is not None:
            if parent.parent_id is None:
                return self.none()
            return self.filter(parent_id=parent.parent_id).exclude(pk=parent.pk)
        manager = type(node)._base_manager.using(self.db)
        grandparent = manager.filter(pk=node.parent_id).values("parent_id")[:1]
        return self.filter(parent_id=Subquery(grandparent)).exclude(pk=node.parent_id)

    def niblings_of(self, node):
        """Return children of *node*'s siblings (gender-neutral nephew/niece).

        Fixed degree only in v0.4.0 (see DD-016). Implemented as
        ``filter(parent__in=siblings_of(node))`` — introduces no new SQL
        beyond the existing ``siblings_of()`` primitive.

        Returns an empty QuerySet if *node* has no siblings, or if none
        of *node*'s siblings have children.
        """
        return self.filter(parent__in=self.siblings_of(node))

    def cousins_of(self, node, degree: int = 2):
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
        field_name: str = field.name  # type: ignore[assignment]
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


class NodeManager(models.Manager):
    """Manager that surfaces NodeQuerySet methods at the class level."""

    def get_queryset(self):
        return NodeQuerySet(self.model, using=self._db)

    # Proxy methods — enable ConcreteModel.objects.ancestors_of(node)

    def ancestors_of(self, node):
        return self.get_queryset().ancestors_of(node)

    def descendants_of(self, node):
        return self.get_queryset().descendants_of(node)

    def siblings_of(self, node):
        return self.get_queryset().siblings_of(node)

    def root_of(self, node):
        return self.get_queryset().root_of(node)

    def piblings_of(self, node):
        return self.get_queryset().piblings_of(node)

    def niblings_of(self, node):
        return self.get_queryset().niblings_of(node)

    def cousins_of(self, node, degree: int = 2):
        return self.get_queryset().cousins_of(node, degree=degree)

    # ── Affinity (DD-005, #70) ──────────────────────────────────────────────
    # Not NodeQuerySet methods: Affinity queries a different table
    # (clade.affinity.Affinity), not self.model — logic lives in
    # clade/affinity.py, these are thin proxies.

    def affinities_of(self, node, channel: str | None = None):
        from clade.affinity import affinities_of

        return affinities_of(node, channel=channel)

    def affinities_of_grouped(self, node, channel: str | None = None):
        from clade.affinity import affinities_of_grouped

        return affinities_of_grouped(node, channel=channel)
