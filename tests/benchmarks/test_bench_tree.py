# =============================================================================
# tests/benchmarks/test_bench_tree.py — Tree operations (#111, DD-020).
#
# Three shapes, inserted with bulk_create() and given their paths by
# rebuild_paths() (#122), which #111 allowed for the large fixtures: the
# rows (keys, parents, paths) are those real saves give, which
# tests/test_bench_builders.py checks against saves at small N. The
# measured operations always go through real saves and signals (DD-006).
#
#   chain     N nodes, each the child of the previous one (N = depth).
#   flat      one root and N - 1 leaves.
#   balanced  complete 4-ary tree filled level by level.
#
# Each (shape, N) is built once, shared by every operation of this module
# and emptied before the next one, so the table holds only the tree under
# measurement. Two nodes serve as targets:
#
#   root      the root of the tree.
#   deepest   chain: the last node; flat: the last leaf; balanced: the
#             first node of the last level (it has siblings, piblings,
#             niblings and cousins at every N of the grid).
#
# GiST variant (#117), PostgreSQL only: the operations served by the ltree
# operators (ancestors, descendants, cousins) and two writes (the index's
# cost) run again, reported as "<op>_gist", after AddPathGistIndex is applied
# to the benchmark table inside the test transaction, which rolls it back.
#
# Order (#132): the table is compacted once built, then the reads are
# measured, each GiST variant right after its operation, then the writes,
# those rewriting the whole table last: every rolled-back round leaves a
# dead version of each row it wrote, which later scans would read.
#
# Rebuild tools (#122): `rebuild_paths` rewrites every path after they were
# emptied (untimed, in `prepare`); `check_paths` audits the consistent tree.
# Neither exists in the baseline run: measured from the final run on.
#
# Refs: DD-020 (#107), DD-006 (#6), DD-013 (#40), DD-014 (#41), DD-016,
#       #111, #117, #122, #132
# =============================================================================

from __future__ import annotations

from dataclasses import dataclass

import pytest
from django.apps import apps
from django.core.management.color import no_style
from django.db import DatabaseError, connection, transaction
from django.db.migrations.state import ProjectState

from clade._batching import insert_batch_size
from clade.fields import AddPathGistIndex
from clade.rebuild import rebuild_paths
from tests.benchmarks._support import (
    BRANCHING,
    CHAIN_GRID,
    GRID,
    analyze_tables,
    compact_tables,
    depth_of,
    empty_tables,
    measure,
)
from tests.models import BenchNode

pytestmark = [pytest.mark.benchmark, pytest.mark.django_db]


@dataclass(frozen=True)
class Tree:
    shape: str
    n: int
    root: int
    deepest: int


def _insert(parents: list[int | None]) -> None:
    """Nodes 1..n with *parents* (by key), then their paths (#122).

    The keys are those of saves into an emptied table (sequences reset by
    empty_tables()); the sequence is then set past them, so that the
    measured creations get the next keys, as after saves.
    """
    objs = [
        BenchNode(pk=pk, parent_id=parent) for pk, parent in enumerate(parents, start=1)
    ]
    BenchNode.objects.bulk_create(objs, batch_size=insert_batch_size(BenchNode, objs))
    with connection.cursor() as cursor:
        for sql in connection.ops.sequence_reset_sql(no_style(), [BenchNode]):
            cursor.execute(sql)
    rebuild_paths(BenchNode)


def _build_chain(n: int) -> Tree:
    _insert([None] + list(range(1, n)))
    return Tree("chain", n, 1, n)


def _build_flat(n: int) -> Tree:
    _insert([None] + [1] * (n - 1))
    return Tree("flat", n, 1, n)


def _build_balanced(n: int) -> Tree:
    _insert([None] + [(i - 1) // BRANCHING + 1 for i in range(1, n)])
    # Level k starts at index (b**k - 1) / (b - 1); find the last level.
    start, width = 0, 1
    while start + width < n:
        start, width = start + width, width * BRANCHING
    return Tree("balanced", n, 1, start + 1)


_BUILDERS = {"chain": _build_chain, "flat": _build_flat, "balanced": _build_balanced}

_EXPECTED_DEPTH = {
    "chain": lambda n: n,
    "flat": lambda n: 2,
    "balanced": lambda n: None,  # checked by node count only
}

_PARAMS = (
    [("chain", n) for n in CHAIN_GRID]
    + [("flat", n) for n in GRID]
    + [("balanced", n) for n in GRID]
)


@pytest.fixture(scope="module", params=_PARAMS, ids=lambda p: f"{p[0]}-{p[1]}")
def bench_tree(request, django_db_setup, django_db_blocker):
    """Build one (shape, N) tree, committed, for the whole module.

    A chain whose paths exceed the path field is skipped with clade's
    PathLengthError (a DatabaseError, as the engine's own refusal was
    before #116), and so is a chain whose path the engine shortened
    (MariaDB without strict mode truncates instead of refusing).
    """
    shape, n = request.param
    with django_db_blocker.unblock():
        empty_tables(BenchNode)
        try:
            with transaction.atomic():
                built = _BUILDERS[shape](n)
        except DatabaseError as exc:
            empty_tables(BenchNode)
            pytest.skip(f"{shape} N={n} refused by the engine: {exc}")

        deepest = BenchNode.objects.get(pk=built.deepest)
        expected = _EXPECTED_DEPTH[shape](n)
        if expected is not None and depth_of(deepest.path) != expected:
            empty_tables(BenchNode)
            pytest.skip(
                f"{shape} N={n}: path of depth {depth_of(deepest.path)} stored "
                f"instead of {expected} (truncated by the engine)"
            )
        assert BenchNode.objects.count() == n
        compact_tables(BenchNode)

    yield built

    with django_db_blocker.unblock():
        empty_tables(BenchNode)


def _get(pk: int) -> BenchNode:
    return BenchNode.objects.get(pk=pk)


def _reparent(node: BenchNode, new_parent: BenchNode) -> None:
    node.parent = new_parent
    node.save()


# op -> (prepare(tree) -> args, action(*args)). Every read is evaluated
# with list(), so that the measured time includes fetching its rows.
_OPS = {
    # Writes
    "create_leaf": (
        lambda t: (_get(t.deepest),),
        lambda parent: BenchNode.objects.create(parent=parent),
    ),
    "reparent_subtree": (
        lambda t: (_get(t.root), BenchNode.objects.create()),
        _reparent,
    ),
    "reparent_leaf": (
        lambda t: (_get(t.deepest), BenchNode.objects.create()),
        _reparent,
    ),
    "adopt_delete_root": (
        lambda t: (_get(t.root),),
        lambda node: node.delete(),
    ),
    # Kinship reads
    "ancestors": (
        lambda t: (_get(t.deepest),),
        lambda node: list(node.ancestors()),
    ),
    "descendants": (
        lambda t: (_get(t.root),),
        lambda node: list(node.descendants()),
    ),
    "siblings": (
        lambda t: (_get(t.deepest),),
        lambda node: list(node.siblings()),
    ),
    "root": (
        lambda t: (_get(t.deepest),),
        lambda node: node.root,
    ),
    "is_leaf": (
        lambda t: (_get(t.root),),
        lambda node: node.is_leaf,
    ),
    "piblings": (
        lambda t: (_get(t.deepest),),
        lambda node: list(node.piblings()),
    ),
    "niblings": (
        lambda t: (_get(t.deepest).parent,),
        lambda node: list(node.niblings()),
    ),
    "cousins": (
        lambda t: (_get(t.deepest),),
        lambda node: list(node.cousins(degree=2)),
    ),
    # Rebuild tools (#122)
    "rebuild_paths": (
        lambda t: (BenchNode.objects.update(path=""),),
        lambda _: rebuild_paths(BenchNode),
    ),
    "check_paths": (
        lambda t: (),
        lambda: rebuild_paths(BenchNode, check=True),
    ),
}


#: Measurement order for each tree (#132): reads on the compacted table,
#: then writes, the whole-table rewrites last; a GiST variant right after
#: its operation.
_ORDER = [
    "ancestors",
    "ancestors_gist",
    "descendants",
    "descendants_gist",
    "siblings",
    "root",
    "is_leaf",
    "piblings",
    "niblings",
    "cousins",
    "cousins_gist",
    "check_paths",
    "create_leaf",
    "create_leaf_gist",
    "reparent_leaf",
    "reparent_subtree",
    "reparent_subtree_gist",
    "adopt_delete_root",
    "rebuild_paths",
]

_WRITES = frozenset(
    {
        "create_leaf",
        "create_leaf_gist",
        "reparent_leaf",
        "reparent_subtree",
        "reparent_subtree_gist",
        "adopt_delete_root",
        "rebuild_paths",
    }
)


def _add_gist_index() -> None:
    """Apply the shipped operation to BenchNode's table, then analyse it."""
    state = ProjectState.from_apps(apps)
    with connection.schema_editor() as editor:
        AddPathGistIndex(model_name="benchnode").database_forwards(
            "tests", editor, state, state
        )
    analyze_tables(BenchNode)


@pytest.mark.parametrize("op", _ORDER)
def test_tree_operation(benchmark, bench_tree, op):
    name = op.removesuffix("_gist")
    if name != op:
        if connection.vendor != "postgresql":
            pytest.skip("GiST index: PostgreSQL only (#117)")
        _add_gist_index()
    prepare, action = _OPS[name]
    measure(
        benchmark,
        op=op,
        shape=bench_tree.shape,
        n=bench_tree.n,
        prepare=lambda: prepare(bench_tree),
        action=action,
    )
