# =============================================================================
# tests/test_bench_order.py — The benchmark suite measures reads on a
# compacted table (#132).
#
# Every round of a measured write is rolled back, but on PostgreSQL each
# rolled-back write leaves a dead version of every row it touched, and no
# vacuum runs inside the test transaction. Since v0.8.0 made the whole-table
# writes fast (#113, #114), they run ten rounds instead of one: a read
# measured after them scanned several times the pages of the tree. So each
# module measures its reads first, on a table compacted once built, then
# its writes, those rewriting the whole table last.
#
# Refs: DD-020 (#107), #111, #122, #132
# =============================================================================

import pytest
from django.db import connection

from tests.benchmarks import test_bench_affinity_closure as closure
from tests.benchmarks import test_bench_affinity_direct as direct
from tests.benchmarks import test_bench_tree as tree
from tests.benchmarks._support import compact_tables, empty_tables
from tests.models import BenchNode


def _reads_first(order, writes):
    positions = [i for i, op in enumerate(order) if op in writes]
    assert positions, "no write in the order"
    assert positions == list(range(positions[0], len(order))), order


class TestOrder:
    def test_tree_reads_before_writes(self):
        _reads_first(tree._ORDER, tree._WRITES)

    def test_tree_order_covers_every_operation_once(self):
        plain = [op for op in tree._ORDER if not op.endswith("_gist")]
        assert sorted(plain) == sorted(tree._OPS)
        assert len(set(tree._ORDER)) == len(tree._ORDER)

    def test_tree_gist_variant_follows_its_operation(self):
        for i, op in enumerate(tree._ORDER):
            if op.endswith("_gist"):
                assert tree._ORDER[i - 1] == op.removesuffix("_gist")

    def test_whole_table_rewrites_come_last(self):
        tail = tree._ORDER[-4:]
        assert set(tail) == {
            "reparent_subtree",
            "reparent_subtree_gist",
            "adopt_delete_root",
            "rebuild_paths",
        }

    def test_direct_group_reads_before_writes(self):
        _reads_first(list(direct._OPS), direct._WRITES)

    def test_closed_component_reads_before_writes(self):
        _reads_first(list(closure._CLOSED_OPS), closure._WRITES)


def _table_bytes() -> int:
    table = BenchNode._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_relation_size(%s)", [table])
        return cursor.fetchone()[0]


@pytest.mark.django_db(transaction=True)
class TestCompactTables:
    def test_compact_tables_keeps_the_rows(self):
        empty_tables(BenchNode)
        try:
            tree._BUILDERS["balanced"](30)
            rows = list(BenchNode.objects.order_by("pk").values_list("pk", "path"))
            compact_tables(BenchNode)
            assert (
                list(BenchNode.objects.order_by("pk").values_list("pk", "path")) == rows
            )
        finally:
            empty_tables(BenchNode)


@pytest.mark.integration
class TestCompactTablesOnEngine(TestCompactTables):
    """The same on PostgreSQL and MariaDB, and the space given back."""

    @pytest.mark.skipif(
        connection.vendor != "postgresql", reason="dead row versions: PostgreSQL"
    )
    def test_compact_tables_reclaims_rewritten_rows(self):
        """rebuild_paths() rewrites every row: the table holds a dead version
        of each until compacted."""
        empty_tables(BenchNode)
        try:
            tree._BUILDERS["flat"](2_000)
            before = _table_bytes()
            compact_tables(BenchNode)
            assert _table_bytes() < before
        finally:
            empty_tables(BenchNode)
