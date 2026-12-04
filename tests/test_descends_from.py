# =============================================================================
# tests/test_descends_from.py — The portable strict-descendant lookup (#125).
#
# ``path__descends_from=P`` selects every node strictly below P (P itself
# excluded), on every backend, through the path field's index:
#
#   SQLite, MariaDB  path >= 'P.' AND path < 'P/'   ('/' follows '.')
#   PostgreSQL       path <@ 'P' AND path <> 'P'     (indexed by GiST, #117)
#
# It replaces ``path__startswith`` (``LIKE 'P.%'``), which no engine served
# from the index: SQLite scanned the table, MariaDB scanned the whole index,
# PostgreSQL cast the column to text. It is the strict, portable mirror of
# the PostgreSQL-only, inclusive ``descendant_of`` lookup, and is public.
#
# Reference tree (explicit keys, so that "1" and "10" sit side by side):
#     1                 10
#     ├── 2             └── 11
#     │   └── 3
#     └── 5
#
# Refs: DD-013 (#40), DD-015 (#51), DD-020 (#107), #110, #116, #125
# =============================================================================

import pytest
from django.db import connection
from django.db.models import Exists, OuterRef, Value
from django.test.utils import CaptureQueriesContext, isolate_apps

from clade.fields import LtreeField
from tests.models import AdoptNode, SimpleNode

requires_sqlite = pytest.mark.skipif(
    connection.vendor != "sqlite", reason="SQLite query plan"
)
requires_mysql_family = pytest.mark.skipif(
    connection.vendor != "mysql",
    reason="MariaDB-specific check — runs only in the CI-only MariaDB job (DD-019)",
)


@pytest.fixture
def keyed_tree(db):
    def node(pk, parent=None):
        return SimpleNode.objects.create(pk=pk, name=str(pk), parent=parent)

    one = node(1)
    two = node(2, one)
    node(3, two)
    node(5, one)
    ten = node(10)
    node(11, ten)
    return SimpleNode.objects.all()


def _paths(qs) -> set:
    return set(qs.values_list("path", flat=True))


# ---------------------------------------------------------------------------
# Semantics, on SQLite and (subclass below) on the integration engines
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestBoundaries:
    def test_children_and_deeper_are_inside(self, keyed_tree):
        assert _paths(keyed_tree.filter(path__descends_from="1")) == {
            "1.2",
            "1.2.3",
            "1.5",
        }

    def test_the_node_itself_is_outside(self, keyed_tree):
        assert "1" not in _paths(keyed_tree.filter(path__descends_from="1"))

    def test_a_key_sharing_the_prefix_is_outside(self, keyed_tree):
        """'10' and '10.11' start with '1' but do not descend from '1'."""
        paths = _paths(keyed_tree.filter(path__descends_from="1"))
        assert not paths & {"10", "10.11"}

    def test_inner_node(self, keyed_tree):
        assert _paths(keyed_tree.filter(path__descends_from="1.2")) == {"1.2.3"}

    def test_leaf_has_no_descendant(self, keyed_tree):
        assert not keyed_tree.filter(path__descends_from="1.2.3").exists()

    def test_unknown_path_has_no_descendant(self, keyed_tree):
        assert not keyed_tree.filter(path__descends_from="99").exists()

    def test_exclude_is_the_complement(self, keyed_tree):
        assert _paths(keyed_tree.exclude(path__descends_from="1")) == {
            "1",
            "10",
            "10.11",
        }

    def test_expression_right_hand_side(self, keyed_tree):
        """Nodes that have at least one descendant, through OuterRef."""
        below = SimpleNode.objects.filter(path__descends_from=OuterRef("path"))
        assert _paths(keyed_tree.filter(Exists(below))) == {"1", "1.2", "10"}

    def test_value_right_hand_side(self, keyed_tree):
        assert _paths(keyed_tree.filter(path__descends_from=Value("10"))) == {"10.11"}


@pytest.mark.integration
class TestBoundariesOnEngine(TestBoundaries):
    """The same cases on PostgreSQL and MariaDB."""


# ---------------------------------------------------------------------------
# The subtree filters of clade go through the lookup
# ---------------------------------------------------------------------------


def _like_statements(queries) -> list:
    return [q["sql"] for q in queries if " LIKE " in q["sql"].upper()]


@pytest.mark.django_db
class TestNoPrefixLike:
    """No subtree filter of clade emits ``LIKE 'P.%'`` any more."""

    def test_descendants_of(self, keyed_tree):
        node = SimpleNode.objects.get(pk=1)
        with CaptureQueriesContext(connection) as ctx:
            list(SimpleNode.objects.descendants_of(node))
        assert _like_statements(ctx.captured_queries) == []

    def test_cousins_of(self, keyed_tree):
        node = SimpleNode.objects.get(pk=3)
        with CaptureQueriesContext(connection) as ctx:
            list(SimpleNode.objects.cousins_of(node, degree=2))
        assert _like_statements(ctx.captured_queries) == []

    def test_reparent(self, keyed_tree):
        node = SimpleNode.objects.get(pk=2)
        node.parent = SimpleNode.objects.get(pk=10)
        with CaptureQueriesContext(connection) as ctx:
            node.save()
        assert _like_statements(ctx.captured_queries) == []
        assert SimpleNode.objects.get(pk=3).path == "10.2.3"

    def test_adopt_delete(self, db):
        root = AdoptNode.objects.create(name="r")
        middle = AdoptNode.objects.create(name="m", parent=root)
        leaf = AdoptNode.objects.create(name="l", parent=middle)
        with CaptureQueriesContext(connection) as ctx:
            middle.delete()
        assert _like_statements(ctx.captured_queries) == []
        leaf.refresh_from_db()
        assert leaf.path == f"{root.pk}.{leaf.pk}"


@pytest.mark.integration
class TestNoPrefixLikeOnEngine(TestNoPrefixLike):
    """The same checks on PostgreSQL and MariaDB."""


# ---------------------------------------------------------------------------
# Query plans: the path index serves the lookup
# ---------------------------------------------------------------------------


def _flat_forest(roots: int, children: int) -> list[int]:
    """Insert *roots* roots with *children* children each, paths written
    directly (bulk_create bypasses the path signals by design). Return the
    roots' keys."""
    nodes = []
    root_pks = []
    pk = 0
    for _ in range(roots):
        pk += 1
        root_pk = pk
        root_pks.append(root_pk)
        nodes.append(SimpleNode(pk=root_pk, name="r", path=str(root_pk)))
        for _ in range(children):
            pk += 1
            nodes.append(
                SimpleNode(pk=pk, name="c", parent_id=root_pk, path=f"{root_pk}.{pk}")
            )
    SimpleNode.objects.bulk_create(nodes, batch_size=1_000)
    return root_pks


@requires_sqlite
@pytest.mark.django_db
class TestSQLitePlan:
    def test_index_search(self):
        roots = _flat_forest(roots=50, children=40)
        qs = SimpleNode.objects.filter(path__descends_from=str(roots[6]))
        sql, params = qs.query.sql_with_params()
        with connection.cursor() as cursor:
            cursor.execute(f"EXPLAIN QUERY PLAN {sql}", params)
            details = [row[-1] for row in cursor.fetchall()]
        table = SimpleNode._meta.db_table
        assert any("USING INDEX" in d or "USING COVERING INDEX" in d for d in details)
        assert not any(d.startswith(f"SCAN {table}") for d in details)
        assert qs.count() == 40


@pytest.mark.integration
@requires_mysql_family
@pytest.mark.django_db
class TestMariaDBPlan:
    def _explain(self, qs) -> list[dict]:
        sql, params = qs.query.sql_with_params()
        with connection.cursor() as cursor:
            cursor.execute(f"EXPLAIN {sql}", params)
            columns = [col[0] for col in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]

    def test_index_range_scan(self):
        roots = _flat_forest(roots=50, children=99)
        qs = SimpleNode.objects.filter(path__descends_from=str(roots[6]))
        (row,) = self._explain(qs)
        assert row["type"] == "range"
        assert "path" in (row["key"] or "")
        assert qs.count() == 99

    @isolate_apps("tests")
    @pytest.mark.django_db(transaction=True)
    def test_range_on_a_prefix_index(self):
        """A path field longer than MariaDB's key limit gets a 768-character
        prefix index (#116); the range still uses it, the rows are rechecked,
        and the result stays exact."""
        from django.db import models

        class LongPathRange(models.Model):
            path = LtreeField(max_length=1024, db_index=True)

            class Meta:
                app_label = "tests"

        tail = ".".join(str(n) for n in range(1, 220))  # 767 characters
        with connection.schema_editor() as editor:
            editor.create_model(LongPathRange)
        try:
            rows = [
                LongPathRange(path=f"{root}.{tail}.{leaf}")
                for root in range(1, 41)
                for leaf in range(1, 26)
            ] + [LongPathRange(path=str(root)) for root in range(1, 41)]
            LongPathRange.objects.bulk_create(rows)
            prefix = f"7.{tail}"
            assert len(prefix) > 768  # longer than the prefix index
            qs = LongPathRange.objects.filter(path__descends_from=prefix)
            (row,) = self._explain(qs)
            assert row["type"] == "range"
            assert qs.count() == 25
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(LongPathRange)
