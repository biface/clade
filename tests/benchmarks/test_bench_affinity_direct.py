# =============================================================================
# tests/benchmarks/test_bench_affinity_direct.py — Direct Affinity group
# (#111, DD-005, DD-020).
#
# One BenchSource (`member`) matching N BenchTargets under the
# `bench_direct` rule (shared=False, no closure): N Affinity rows. A second
# source (`outsider`, tag NULL) is the one that joins the group.
#
# Built through real saves (DD-006), in an order that keeps the build
# linear: outsider, then the N targets (no source matches them yet), then
# the member (one resync writing the N rows).
#
# Separate module from the closure benchmarks: each module empties the
# Affinity table, and a measured table must hold only its own group.
#
# Rebuild tools (#122): `rebuild_affinities` after the group's rows were
# deleted (untimed, in `prepare`), `check_affinities` on the consistent
# group. Neither exists in the baseline run: measured from the final run on.
#
# Order (#132): the tables are compacted once built; the audit (a read) is
# measured first, then the writes, the rebuild (the whole group rewritten)
# last.
#
# Refs: DD-005 (#5), DD-020 (#107), DD-006 (#6), #111, #122, #132
# =============================================================================

from __future__ import annotations

from dataclasses import dataclass

import pytest
from django.db import transaction

from clade.affinity import Affinity
from clade.rebuild import rebuild_affinities
from tests.benchmarks._support import GRID, compact_tables, empty_tables, measure
from tests.models import BenchSource, BenchTarget

pytestmark = [pytest.mark.benchmark, pytest.mark.django_db]

_VALUE = "g"
_TABLES = (Affinity, BenchSource, BenchTarget)
_MODELS = (BenchSource, BenchTarget)


@dataclass(frozen=True)
class Group:
    n: int
    member: int
    outsider: int


@pytest.fixture(scope="module", params=GRID, ids=lambda n: f"direct-{n}")
def direct_group(request, django_db_setup, django_db_blocker):
    n = request.param
    with django_db_blocker.unblock():
        empty_tables(*_TABLES)
        with transaction.atomic():
            outsider = BenchSource.objects.create(tag=None)
            for _ in range(n):
                BenchTarget.objects.create(tag=_VALUE)
            member = BenchSource.objects.create(tag=_VALUE)
        assert Affinity.objects.count() == n
        compact_tables(*_TABLES)

    yield Group(n, member.pk, outsider.pk)

    with django_db_blocker.unblock():
        empty_tables(*_TABLES)


def _get(pk: int) -> BenchSource:
    return BenchSource.objects.get(pk=pk)


def _set_tag(source: BenchSource, tag: str | None) -> None:
    source.tag = tag
    source.save()


# In measurement order (#132).
_OPS = {
    # Audit of the consistent group (#122).
    "check_affinities": (
        lambda g: (),
        lambda: rebuild_affinities(_MODELS, check=True),
    ),
    "resave_unchanged": (lambda g: (_get(g.member),), lambda s: s.save()),
    "join": (lambda g: (_get(g.outsider), _VALUE), _set_tag),
    "leave": (lambda g: (_get(g.member), "other"), _set_tag),
    "delete_member": (lambda g: (_get(g.member),), lambda s: s.delete()),
    # The group's rows deleted untimed, then rebuilt (#122).
    "rebuild_affinities": (
        lambda g: (Affinity.objects.all().delete(),),
        lambda _: rebuild_affinities(_MODELS),
    ),
}

_WRITES = frozenset(
    {"resave_unchanged", "join", "leave", "delete_member", "rebuild_affinities"}
)


@pytest.mark.parametrize("op", list(_OPS))
def test_direct_affinity_operation(benchmark, direct_group, op):
    prepare, action = _OPS[op]
    measure(
        benchmark,
        op=op,
        shape="direct",
        n=direct_group.n,
        prepare=lambda: prepare(direct_group),
        action=action,
    )
