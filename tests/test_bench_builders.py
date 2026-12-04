# =============================================================================
# tests/test_bench_builders.py — The benchmark trees are those of saves (#122).
#
# Since #122, tests/benchmarks/test_bench_tree.py inserts its trees with
# bulk_create() and gives them their paths with rebuild_paths(), which #111
# allowed for the large fixtures. The measured operations must find the
# same rows as in the baseline run, which built the trees through real
# saves: same keys, same parents, same paths, and the next key free for the
# measured creations. Checked here, in the standard suite, at small N.
#
# Refs: DD-020 (#107), #111, #122
# =============================================================================

import pytest

from tests.benchmarks._support import BRANCHING, empty_tables
from tests.benchmarks.test_bench_tree import _BUILDERS
from tests.models import BenchNode


def _rows():
    return list(BenchNode.objects.order_by("pk").values_list("pk", "parent_id", "path"))


def _saved(shape: str, n: int) -> None:
    """The builders of the baseline run (#111), through real saves."""
    nodes = [BenchNode.objects.create()]
    for i in range(1, n):
        if shape == "chain":
            parent = nodes[-1]
        elif shape == "flat":
            parent = nodes[0]
        else:
            parent = nodes[(i - 1) // BRANCHING]
        nodes.append(BenchNode.objects.create(parent=parent))


@pytest.mark.django_db(transaction=True)
class TestBuilders:
    @pytest.mark.parametrize("shape", ["chain", "flat", "balanced"])
    @pytest.mark.parametrize("n", [1, 2, 7, 30])
    def test_bulk_built_tree_equals_the_saved_tree(self, shape, n):
        """Both builds start from an emptied table with its sequence reset,
        as the benchmark fixture does (empty_tables())."""
        empty_tables(BenchNode)
        _saved(shape, n)
        saved = _rows()
        next_saved = BenchNode.objects.create().pk

        empty_tables(BenchNode)
        tree = _BUILDERS[shape](n)

        try:
            assert _rows() == saved
            assert tree.root == saved[0][0]
            assert BenchNode.objects.create().pk == next_saved
        finally:
            empty_tables(BenchNode)


@pytest.mark.integration
class TestBuildersOnEngine(TestBuilders):
    """The same trees on PostgreSQL (the reference run) and MariaDB."""
