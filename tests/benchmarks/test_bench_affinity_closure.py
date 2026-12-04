# =============================================================================
# tests/benchmarks/test_bench_affinity_closure.py — shared=True closure
# component (#111, DD-018, DD-020).
#
# n BenchMembers and one BenchPartner (the consented pivot) sharing a value
# under `bench_shared`: n direct rows and n(n-1)/2 derived rows once closed.
#
# Two fixture states, one parameter each:
#
#   open    members carry the value, the partner does not: no row yet.
#           Measured: `close`, the partner taking the value (closure from
#           scratch).
#   closed  the same, after that save. Measured: a member resaved
#           unchanged, a member leaving the value, a member deleted; the
#           rebuild tools (#122): `rebuild_affinities` after the
#           component's rows were deleted (untimed), `check_affinities` on
#           the closed component.
#
# Built through real saves only (DD-006). Members first, partner last: a
# component built member by member would recompute the whole group at
# every save, O(n**3) rows written for one fixture; this order needs one
# closure (none for `open`).
#
# Grid stops at n = 1,000 (decided on #111, 2026-11-30): 500,500 rows and
# about 0.5 GiB of Python memory per closure on v0.7.0 code; n = 5,000
# would be 12.5 M rows and about 12 GiB.
#
# Order (#132): the tables are compacted once built; on the closed
# component the audit (a read) is measured first, then the writes, the
# rebuild (the whole component rewritten) last.
#
# Refs: DD-018 (#88), DD-020 (#107), DD-006 (#6), #111, #122, #132
# =============================================================================

from __future__ import annotations

from dataclasses import dataclass

import pytest
from django.db import transaction

from clade.affinity import Affinity
from clade.rebuild import rebuild_affinities
from tests.benchmarks._support import (
    CLOSURE_GRID,
    compact_tables,
    empty_tables,
    measure,
)
from tests.models import BenchMember, BenchMemberAlt, BenchPartner

pytestmark = [pytest.mark.benchmark, pytest.mark.django_db]

_VALUE = "z"
_TABLES = (Affinity, BenchMember, BenchMemberAlt, BenchPartner)
_MODELS = (BenchMember, BenchMemberAlt, BenchPartner)


@dataclass(frozen=True)
class Component:
    state: str
    n: int
    partner: int
    member: int


@pytest.fixture(scope="module")
def component(request, django_db_setup, django_db_blocker):
    state, n = request.param
    with django_db_blocker.unblock():
        empty_tables(*_TABLES)
        with transaction.atomic():
            members = [BenchMember.objects.create(zone=_VALUE) for _ in range(n)]
            partner = BenchPartner.objects.create(zone=None)
            if state == "closed":
                partner.zone = _VALUE
                partner.save()
        expected = n + n * (n - 1) // 2 if state == "closed" else 0
        assert Affinity.objects.count() == expected
        compact_tables(*_TABLES)

    yield Component(state, n, partner.pk, members[-1].pk)

    with django_db_blocker.unblock():
        empty_tables(*_TABLES)


def _params(state: str):
    return [pytest.param((state, n), id=f"closure-{state}-{n}") for n in CLOSURE_GRID]


def _set_zone(node, zone: str | None) -> None:
    node.zone = zone
    node.save()


def _member(c: Component) -> BenchMember:
    return BenchMember.objects.get(pk=c.member)


# In measurement order (#132).
_CLOSED_OPS = {
    "check_affinities": (
        lambda c: (),
        lambda: rebuild_affinities(_MODELS, check=True),
    ),
    "resave_member": (lambda c: (_member(c),), lambda m: m.save()),
    "leave_member": (lambda c: (_member(c), "other"), _set_zone),
    "delete_member": (lambda c: (_member(c),), lambda m: m.delete()),
    "rebuild_affinities": (
        lambda c: (Affinity.objects.all().delete(),),
        lambda _: rebuild_affinities(_MODELS),
    ),
}

_WRITES = frozenset(
    {"resave_member", "leave_member", "delete_member", "rebuild_affinities"}
)


@pytest.mark.parametrize("component", _params("open"), indirect=True)
def test_close_component(benchmark, component):
    measure(
        benchmark,
        op="close",
        shape="closure",
        n=component.n,
        prepare=lambda: (BenchPartner.objects.get(pk=component.partner), _VALUE),
        action=_set_zone,
    )


@pytest.mark.parametrize("op", list(_CLOSED_OPS))
@pytest.mark.parametrize("component", _params("closed"), indirect=True)
def test_closed_component_operation(benchmark, component, op):
    prepare, action = _CLOSED_OPS[op]
    measure(
        benchmark,
        op=op,
        shape="closure",
        n=component.n,
        prepare=lambda: prepare(component),
        action=action,
    )
