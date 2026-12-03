# =============================================================================
# tests/benchmarks/test_bench_tree.py — Tree operations (#111, DD-020).
#
# Three shapes, each built through real saves and real signals (DD-006):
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
# The rows without the index stay comparable with the baseline run.
#
# Refs: DD-020 (#107), DD-006 (#6), DD-013 (#40), DD-014 (#41), DD-016,
#       #111, #117
# =============================================================================

from __future__ import annotations

from dataclasses import dataclass

import pytest
from django.apps import apps
from django.db import DatabaseError, connection, transaction
from django.db.migrations.state import ProjectState

from clade.fields import AddPathGistIndex
from tests.benchmarks._support import (
    BRANCHING,
    CHAIN_GRID,
    GRID,
    analyze_tables,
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


def _build_chain(n: int) -> Tree:
    node = root = BenchNode.objects.create()
    for _ in range(n - 1):
        node = BenchNode.objects.create(parent=node)
    return Tree("chain", n, root.pk, node.pk)


def _build_flat(n: int) -> Tree:
    root = BenchNode.objects.create()
    leaf = root
    for _ in range(n - 1):
        leaf = BenchNode.objects.create(parent=root)
    return Tree("flat", n, root.pk, leaf.pk)


def _build_balanced(n: int) -> Tree:
    nodes = [BenchNode.objects.create()]
    for i in range(1, n):
        nodes.append(BenchNode.objects.create(parent=nodes[(i - 1) // BRANCHING]))
    # Level k starts at index (b**k - 1) / (b - 1); find the last level.
    start, width = 0, 1
    while start + width < n:
        start, width = start + width, width * BRANCHING
    return Tree("balanced", n, nodes[0].pk, nodes[start].pk)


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

    A chain deeper than the engine accepts is skipped with the engine's
    own error, and so is a chain whose path the engine shortened (MariaDB
    without strict mode truncates instead of refusing).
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
        analyze_tables(BenchNode)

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
}


@pytest.mark.parametrize("op", list(_OPS))
def test_tree_operation(benchmark, bench_tree, op):
    prepare, action = _OPS[op]
    measure(
        benchmark,
        op=op,
        shape=bench_tree.shape,
        n=bench_tree.n,
        prepare=lambda: prepare(bench_tree),
        action=action,
    )


_GIST_OPS = ["ancestors", "descendants", "cousins", "reparent_subtree", "create_leaf"]


def _add_gist_index() -> None:
    """Apply the shipped operation to BenchNode's table, then analyse it."""
    state = ProjectState.from_apps(apps)
    with connection.schema_editor() as editor:
        AddPathGistIndex(model_name="benchnode").database_forwards(
            "tests", editor, state, state
        )
    analyze_tables(BenchNode)


@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="GiST index: PostgreSQL only (#117)"
)
@pytest.mark.parametrize("op", _GIST_OPS)
def test_tree_operation_gist(benchmark, bench_tree, op):
    _add_gist_index()
    prepare, action = _OPS[op]
    measure(
        benchmark,
        op=f"{op}_gist",
        shape=bench_tree.shape,
        n=bench_tree.n,
        prepare=lambda: prepare(bench_tree),
        action=action,
    )
