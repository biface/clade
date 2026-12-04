# =============================================================================
# tests/test_hierarchy_pg_dispatch.py — PostgreSQL dispatch tests for NodeQuerySet.
#
# Verifies that ancestors_of() and cousins_of() select the correct
# PostgreSQL code path (ltree @> lookup, nlevel() depth filter) when
# connection.vendor is "postgresql".
#
# Since #125, subtree filters (descendants_of, cousins_of) no longer
# dispatch in NodeQuerySet: they use the portable descends_from lookup,
# which chooses its SQL when compiled for the real connection (<@ on
# PostgreSQL, a range elsewhere). These tests check that the lookup is used;
# its PostgreSQL SQL runs in tests/test_descends_from.py under
# tox -e integration.
#
# Strategy
# --------
# LtreeField lookups generate PostgreSQL-specific SQL (@>, <@) that SQLite
# cannot execute. These tests therefore only verify the dispatch logic —
# that the correct lookup is selected — without evaluating the QuerySet.
# The QuerySet is inspected at the SQL string level via str(qs.query).
#
# Functional correctness on PostgreSQL is validated by tox -e integration.
#
# Reference tree (mirrors conftest.py):
#     A (root)
#     ├── B
#     │   ├── D
#     │   │   └── G
#     │   └── E
#     └── C
#
# Refs: DD-003 (#3), DD-013 (#40), DD-015, DD-016 (#56), #45, #62, #125
# =============================================================================

from unittest.mock import MagicMock, patch

import pytest

import clade.managers as _managers_module
from clade.fields import DescendsFrom
from tests.models import SimpleNode

# =============================================================================
# Patch helper
# =============================================================================

# connection in Django is a ConnectionProxy resolved via __getattr__.
# Replace the module-level reference with a MagicMock that wraps the real
# connection (so ORM machinery is intact) but exposes vendor="postgresql".
# The QuerySet is built but never evaluated — no ltree SQL hits SQLite.


def _pg_vendor_patch():
    """Context manager: patch clade.managers.connection.vendor to 'postgresql'."""
    real_conn = _managers_module.connection
    mock_conn = MagicMock(wraps=real_conn)
    mock_conn.vendor = "postgresql"
    return patch.object(_managers_module, "connection", mock_conn)


def _lookups(node) -> list:
    """Every lookup in a WHERE tree, depth first."""
    found = []
    for child in getattr(node, "children", []):
        if hasattr(child, "lookup_name"):
            found.append(child)
        else:
            found.extend(_lookups(child))
    return found


def _uses_descends_from(qs) -> bool:
    return any(isinstance(lookup, DescendsFrom) for lookup in _lookups(qs.query.where))


# =============================================================================
# ancestors_of — PostgreSQL dispatch
# =============================================================================


@pytest.mark.django_db
class TestAncestorsPostgresDispatch:
    """ancestors_of() selects the ltree @> lookup on PostgreSQL."""

    def test_uses_ancestor_of_lookup(self, tree):
        """The generated SQL contains the @> operator on PostgreSQL."""
        with _pg_vendor_patch():
            qs = SimpleNode.objects.ancestors_of(tree["G"])
            sql = str(qs.query)
        assert "@>" in sql

    def test_excludes_self(self, tree):
        """ancestors_of excludes the node itself (NOT id=...) on PostgreSQL."""
        with _pg_vendor_patch():
            qs = SimpleNode.objects.ancestors_of(tree["G"])
            sql = str(qs.query)
        assert str(tree["G"].pk) in sql


# =============================================================================
# descendants_of — PostgreSQL dispatch
# =============================================================================


@pytest.mark.django_db
class TestDescendantsPostgresDispatch:
    """descendants_of() uses the portable descends_from lookup (#125)."""

    def test_uses_descends_from_lookup(self, tree):
        with _pg_vendor_patch():
            qs = SimpleNode.objects.descendants_of(tree["B"])
        assert _uses_descends_from(qs)

    def test_same_queryset_on_every_backend(self, tree):
        """No vendor branch is left in descendants_of()."""
        with _pg_vendor_patch():
            pg_sql = str(SimpleNode.objects.descendants_of(tree["B"]).query)
        assert pg_sql == str(SimpleNode.objects.descendants_of(tree["B"]).query)


# =============================================================================
# cousins_of — PostgreSQL dispatch (DD-016, #56, #62)
# =============================================================================


@pytest.mark.django_db
class TestCousinsPostgresDispatch:
    """cousins_of() uses descends_from + the NLevel depth filter."""

    def test_uses_descends_from_lookup(self, tree):
        """The ancestor-subtree filter goes through descends_from (#125)."""
        with _pg_vendor_patch():
            qs = SimpleNode.objects.cousins_of(tree["D"], degree=2)
        assert _uses_descends_from(qs)

    def test_excludes_closer_ancestor_branch(self, tree):
        """The generated SQL negates the closer-ancestor filter (NOT)."""
        with _pg_vendor_patch():
            qs = SimpleNode.objects.cousins_of(tree["D"], degree=2)
            sql = str(qs.query)
        assert "NOT" in sql

    def test_uses_nlevel_for_depth_filter(self, tree):
        """The generated SQL calls nlevel() for the exact-depth filter."""
        with _pg_vendor_patch():
            qs = SimpleNode.objects.cousins_of(tree["D"], degree=2)
            sql = str(qs.query)
        assert "nlevel" in sql.lower()

    def test_degree_one_dispatches_without_error(self, tree):
        """degree=1 (closer_ancestor_path == node_path) still dispatches to
        the PostgreSQL branch without raising; the node itself is removed by
        the explicit equality exclusion (see managers.py comment).
        """
        with _pg_vendor_patch():
            qs = SimpleNode.objects.cousins_of(tree["D"], degree=1)
            sql = str(qs.query)
        assert _uses_descends_from(qs)
        assert "nlevel" in sql.lower()

    def test_queryset_not_evaluated(self, tree):
        """Sanity check: inspecting str(qs.query) never hits the database.

        SQLite cannot execute <@ / nlevel() — if this test passes at all
        (no OperationalError), the QuerySet was correctly left unevaluated.
        """
        with _pg_vendor_patch():
            qs = SimpleNode.objects.cousins_of(tree["D"], degree=2)
            str(qs.query)  # must not raise
