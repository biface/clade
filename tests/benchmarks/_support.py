# =============================================================================
# tests/benchmarks/_support.py — Shared machinery of the benchmark suite.
#
# Grids        N in geometric progression (ratio sqrt(10)), per DD-020.
# Tables       empty_tables() / compact_tables() / analyze_tables(): each
#              module owns its tables, built once per parameter, compacted,
#              and emptied afterwards. Each module measures its reads
#              first, then its writes, those rewriting the whole table
#              last (#132).
# Measurement  measure(): one untimed run (warm-up and query count), then
#              pytest-benchmark rounds, each inside its own savepoint.
#
# The JSON written by --benchmark-json is the input of the growth-curve
# script (#112). Its contract is the `extra_info` of every benchmark:
#
#   op       operation name (e.g. "reparent_subtree")
#   shape    "chain", "flat", "balanced", "direct" or "closure"
#   n        size on the growth axis (tree size, or group/component size)
#   rows     rows returned by a read, None for a write
#   queries  SQL statements of the untimed run
#
# plus `machine_info["clade"]` (engine, server version, Django, clade,
# bench_schema), added by tests/benchmarks/conftest.py.
#
# Refs: DD-020 (#107), DD-006 (#6), #111, #112
# =============================================================================

from __future__ import annotations

import math
import os
import time
from typing import Any, Callable

from django.core.management.color import no_style
from django.db import connection, transaction

#: Tree and direct-group sizes: 10**2 to 10**5, three decades. DD-020 set
#: 10**4.5; 10**5 was added on 2026-11-30 (#112) so that the exponent of
#: the last decade, which decides linear and polynomial classes, rests on
#: points measured well above the fixed costs.
GRID = (100, 316, 1_000, 3_162, 10_000, 31_623, 100_000)

#: Chain depths. Depth is capped by the path field: since #116, clade
#: refuses a path longer than its max_length (255 by default) on every
#: engine, before the engine itself would (PostgreSQL's B-tree index on the
#: path, MariaDB's VARCHAR). With the default field the chain reaches 32
#: and stops before 100; the deeper points are skipped, so the chain no
#: longer spans the two decades a growth class needs (#112).
CHAIN_GRID = (3, 10, 32, 100, 316, 1_000)

#: Closure component sizes. n(n-1)/2 derived rows: at 1,000, 500,500 rows
#: and about 0.5 GiB of Python memory per closure on v0.7.0 code; 5,000
#: would be 12.5 M rows and about 12 GiB.
CLOSURE_GRID = (10, 32, 100, 316, 1_000)

#: Branching factor of the balanced shape (depth 4 to 9 over GRID).
BRANCHING = 4

#: Version of the extra_info / machine_info contract read by #112.
BENCH_SCHEMA = 1

#: Maximum rounds per measurement, whatever the budget allows.
MAX_ROUNDS = 10


def budget() -> float:
    """Seconds of timed rounds aimed at per measurement.

    ``CLADE_BENCH_BUDGET`` overrides the default of 10 s (e.g. ``1`` for a
    quick smoke run).
    """
    return float(os.environ.get("CLADE_BENCH_BUDGET", "10"))


def rounds_for(elapsed: float) -> int:
    """Rounds that fit the budget, given the duration of one run.

    At least one round, at most ``MAX_ROUNDS``: a closure of half a million
    rows runs once, a sub-millisecond read runs ``MAX_ROUNDS`` times.
    """
    return max(1, min(MAX_ROUNDS, math.ceil(budget() / max(elapsed, 1e-9))))


def empty_tables(*models) -> None:
    """Delete every row of *models* and reset their sequences.

    Uses the backend's own flush statements (``TRUNCATE ... RESTART
    IDENTITY`` on PostgreSQL, ``TRUNCATE`` on MariaDB, ``DELETE`` plus a
    ``sqlite_sequence`` reset on SQLite). Primary keys restart at 1, so a
    given tree has the same paths, hence the same path lengths, in every
    run.
    """
    # A statement the server refused may have dropped the connection
    # (MariaDB closes it on max_allowed_packet): reconnect rather than let
    # the next fixture fail on "server has gone away".
    connection.close_if_unusable_or_obsolete()
    tables = [model._meta.db_table for model in models]
    statements = connection.ops.sql_flush(no_style(), tables, reset_sequences=True)
    connection.ops.execute_sql_flush(statements)


def compact_tables(*models) -> None:
    """Give a freshly built fixture the layout of a table without history.

    PostgreSQL: ``VACUUM FULL ANALYZE`` rewrites the table and its indexes
    without the dead row versions the build left (``save()`` inserts then
    sets the path; ``rebuild_paths()`` rewrites every row), then refreshes
    the statistics. ``VACUUM`` cannot run inside a transaction: call it
    from the module fixture, outside the test transaction. Elsewhere, the
    statistics only (``analyze_tables()``): InnoDB purges old row versions
    itself and SQLite keeps none (#132).
    """
    if connection.vendor != "postgresql":
        analyze_tables(*models)
        return
    with connection.cursor() as cursor:
        for model in models:
            table = connection.ops.quote_name(model._meta.db_table)
            cursor.execute(f"VACUUM FULL ANALYZE {table}")


def analyze_tables(*models) -> None:
    """Refresh planner statistics after a fixture is built.

    Without it, PostgreSQL would plan the first measurements with the
    statistics of an empty table and switch plans whenever autovacuum
    catches up, in the middle of a run.
    """
    vendor = connection.vendor
    with connection.cursor() as cursor:
        for model in models:
            table = connection.ops.quote_name(model._meta.db_table)
            if vendor == "mysql":
                cursor.execute(f"ANALYZE TABLE {table}")
                cursor.fetchall()
            else:
                cursor.execute(f"ANALYZE {table}")


def depth_of(path: str) -> int:
    """Number of labels in a materialized path ('' has none)."""
    return path.count(".") + 1 if path else 0


class QueryCounter:
    """``connection.execute_wrapper`` counting every statement sent.

    Not ``CaptureQueriesContext``: Django's query log keeps only the last
    9,000 queries, and a reparent or an ``ADOPT`` delete at N = 10,000
    issues more. An ``executemany`` counts once, as in the query log.
    """

    def __init__(self) -> None:
        self.count = 0

    def __call__(self, execute, sql, params, many, context):
        self.count += 1
        return execute(sql, params, many, context)


def measure(
    benchmark,
    *,
    op: str,
    shape: str,
    n: int,
    prepare: Callable[[], tuple],
    action: Callable[..., Any],
) -> None:
    """Benchmark *action* on the state left by the module fixture.

    *prepare* runs untimed before every run and returns the arguments of
    *action*: it re-reads the instances, so that no run sees an instance
    changed in memory by the previous one. Every run (the untimed one
    and each round) happens inside a savepoint rolled back afterwards, so
    each one starts from the fixture state without rebuilding it.

    The untimed run warms the caches (ContentType, query compilation,
    database buffers), counts the SQL statements (``QueryCounter``) and
    sets the number of rounds (``rounds_for``). Counting there keeps the
    counter out of the timed rounds.

    Rolled-back writes leave dead tuples behind on PostgreSQL, which no
    vacuum can reclaim inside the test transaction: later rounds of a
    write can be slightly slower than the first. #112 therefore reads
    ``stats.min``.
    """
    benchmark.group = f"{op}[{shape}]"

    savepoint = transaction.savepoint()
    args = prepare()
    counter = QueryCounter()
    with connection.execute_wrapper(counter):
        started = time.perf_counter()
        result = action(*args)
        elapsed = time.perf_counter() - started
    transaction.savepoint_rollback(savepoint)
    transaction.savepoint_commit(savepoint)

    benchmark.extra_info.update(
        op=op,
        shape=shape,
        n=n,
        rows=len(result) if isinstance(result, list) else None,
        queries=counter.count,
    )

    state: dict[str, Any] = {}

    def setup():
        state["savepoint"] = transaction.savepoint()
        return prepare(), {}

    def teardown(*_args, **_kwargs):
        transaction.savepoint_rollback(state["savepoint"])
        transaction.savepoint_commit(state["savepoint"])

    benchmark.pedantic(
        action,
        setup=setup,
        teardown=teardown,
        rounds=rounds_for(elapsed),
        iterations=1,
    )
