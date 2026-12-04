# =============================================================================
# tests/test_affinity_closure.py — the closure by union-find, applied as a
# difference (#121).
#
# Reference: the fixed point of v0.6.0/v0.7.0 (``_close_edge_set`` in
# clade/affinity.py at v0.7.0), copied below unchanged. #121 replaces it with
# a union-find over the consented pivots of a group; both must derive the
# same pairs.
#
# - TestSameResultAsV070: the pure computation, ``_closure_pairs()``, on
#   generated graphs — chains, rings, cliques, stars, several components,
#   non-pivot nodes shared by two components, seeded random graphs. Read
#   through the module so that, before #121, each case fails on its own.
# - TestDifferenceOnRows: rows written by hand, with derived rows missing and
#   stale, on two values of a channel. After the closure, the derived rows of
#   a group are exactly the reference's; the derived rows that were already
#   justified keep their primary keys; the other value is untouched.
#
# Object ids are synthetic: the closure reads rows, never the nodes they
# name.
#
# Refs: DD-018 (#88), DD-020 (#107), #118, #121
# =============================================================================

import random

import pytest
from django.contrib.contenttypes.models import ContentType

import clade.affinity as affinity
from clade.affinity import (
    Affinity,
    _consented_pivot_content_type_ids,
    _reclose_channel_values,
    _recompute_shared_closure,
)
from tests.models import (
    AffinityChainA,
    AffinityChainB,
    AffinityDepartment,
    AffinityDepartmentAlt,
    AffinityProject,
)

# ---------------------------------------------------------------------------
# Reference: v0.7.0's fixed point, unchanged.
# ---------------------------------------------------------------------------


def _close_edge_set(edges, pivot_content_type_ids):
    closed = set(edges)
    adjacency = {}
    for edge in closed:
        u, v = tuple(edge)
        adjacency.setdefault(u, set()).add(v)
        adjacency.setdefault(v, set()).add(u)

    changed = True
    while changed:
        changed = False
        newly_found = set()
        for node, neighbors in adjacency.items():
            if node[0] not in pivot_content_type_ids:
                continue
            neighbor_list = list(neighbors)
            for i, v in enumerate(neighbor_list):
                for w in neighbor_list[i + 1 :]:
                    if v == w:
                        continue
                    pair = frozenset((v, w))
                    if pair not in closed:
                        newly_found.add(pair)
        if newly_found:
            changed = True
            closed |= newly_found
            for pair in newly_found:
                u, v = tuple(pair)
                adjacency.setdefault(u, set()).add(v)
                adjacency.setdefault(v, set()).add(u)
    return closed


def reference_derived(direct, pivots):
    """Derived pairs of v0.7.0, as sorted tuples."""
    edges = {frozenset(pair) for pair in direct}
    return {tuple(sorted(pair)) for pair in _close_edge_set(edges, pivots) - edges}


# ---------------------------------------------------------------------------
# Generated graphs. Content types 1 and 2 are pivots, 3 and 4 are not.
# ---------------------------------------------------------------------------

PIVOTS = frozenset({1, 2})


def P(i, ct=1):
    return (ct, i)


def N(i, ct=3):
    return (ct, i)


def pair(u, v):
    return (u, v) if u < v else (v, u)


def path(nodes):
    return {pair(u, v) for u, v in zip(nodes, nodes[1:])}


def ring(nodes):
    return path(nodes) | {pair(nodes[-1], nodes[0])}


def clique(nodes):
    return {pair(u, v) for i, u in enumerate(nodes) for v in nodes[i + 1 :]}


def star(center, leaves):
    return {pair(center, leaf) for leaf in leaves}


def random_graph(seed):
    rng = random.Random(seed)
    size = rng.randint(2, 25)
    pivot_share = rng.random()
    nodes = [
        (rng.choice((1, 2)) if rng.random() < pivot_share else rng.choice((3, 4)), i)
        for i in range(size)
    ]
    density = rng.uniform(0.05, 0.5)
    return {
        pair(u, v)
        for i, u in enumerate(nodes)
        for v in nodes[i + 1 :]
        if rng.random() < density
    }


GRAPHS = {
    "empty": set(),
    "one edge": {pair(P(1), N(1))},
    "chain of pivots": path([P(i) for i in range(8)]),
    "chain of pivots, non-pivot ends": path(
        [N(0)] + [P(i) for i in range(1, 6)] + [N(6)]
    ),
    "chain alternating": path([P(i) if i % 2 else N(i) for i in range(9)]),
    "chain of non-pivots": path([N(i) for i in range(6)]),
    "ring of pivots": ring([P(i, ct=1 + i % 2) for i in range(7)]),
    "ring alternating": ring([P(i) if i % 2 else N(i) for i in range(8)]),
    "clique mixed": clique([P(0), P(1, ct=2), N(2), N(3, ct=4), N(4)]),
    "star, pivot centre": star(P(0), [N(i) for i in range(1, 7)]),
    "star, non-pivot centre": star(N(0), [P(i) for i in range(1, 7)]),
    "two components": star(P(0), [N(1), N(2)]) | star(P(10), [N(11), N(12)]),
    "shared non-pivot": star(P(0), [N(1), N(2), N(5)]) | star(P(10), [N(11), N(5)]),
    "pivots joined through pivots": path([N(0), P(1), P(2, ct=2), P(3), N(4)])
    | star(P(2, ct=2), [N(5), N(6)]),
    "pivots joined through a non-pivot": path([P(0), N(1), P(2)])
    | star(P(0), [N(3)])
    | star(P(2), [N(4)]),
}


class TestSameResultAsV070:
    @pytest.mark.parametrize("name", sorted(GRAPHS))
    def test_shapes(self, name):
        direct = GRAPHS[name]
        assert affinity._closure_pairs(direct, PIVOTS) == reference_derived(
            direct, PIVOTS
        )

    @pytest.mark.parametrize("seed", range(200))
    def test_random(self, seed):
        direct = random_graph(seed)
        assert affinity._closure_pairs(direct, PIVOTS) == reference_derived(
            direct, PIVOTS
        )

    def test_no_pivot_derives_nothing(self):
        direct = GRAPHS["clique mixed"] | GRAPHS["ring of pivots"]
        assert affinity._closure_pairs(direct, frozenset()) == set()

    def test_result_excludes_direct_pairs(self):
        """A pair already direct is never derived as well."""
        direct = star(P(0), [N(1), N(2)]) | {pair(N(1), N(2))}
        assert affinity._closure_pairs(direct, PIVOTS) == set()


# ---------------------------------------------------------------------------
# Rows in the database
# ---------------------------------------------------------------------------


def _ct(model):
    return ContentType.objects.get_for_model(model).pk


def _write(channel, value, pairs, derived=False):
    """Rows for *pairs* (sorted tuples of endpoints) in one group."""
    Affinity.objects.bulk_create(
        Affinity(
            content_type_a_id=a[0],
            object_id_a=a[1],
            content_type_b_id=b[0],
            object_id_b=b[1],
            channel=channel,
            value=value,
            is_derived=derived,
        )
        for a, b in pairs
    )


def _rows(channel, value, derived):
    """``pair -> pk`` for one group's direct or derived rows."""
    rows = Affinity.objects.filter(
        channel=channel, value=value, is_derived=derived
    ).values_list(
        "pk", "content_type_a_id", "object_id_a", "content_type_b_id", "object_id_b"
    )
    return {pair((ct_a, a), (ct_b, b)): pk for pk, ct_a, a, ct_b, b in rows}


def _all_rows():
    return set(
        Affinity.objects.values_list(
            "pk",
            "content_type_a_id",
            "object_id_a",
            "content_type_b_id",
            "object_id_b",
            "channel",
            "value",
            "is_derived",
        )
    )


@pytest.mark.django_db
class TestDifferenceOnRows:
    """Generated graphs on "chain" (four pivot models, departments as
    non-pivots) and hand-written groups on "geo"."""

    def _graph(self, seed, offset=0):
        """A random graph mapped onto real content types, object ids
        shifted by *offset* (a pair is unique per channel, whatever the
        value)."""
        pivots = [_ct(AffinityChainA), _ct(AffinityChainB)]
        others = [_ct(AffinityDepartment), _ct(AffinityDepartmentAlt)]
        mapping = {1: pivots[0], 2: pivots[1], 3: others[0], 4: others[1]}
        return {
            pair((mapping[a[0]], a[1] + offset), (mapping[b[0]], b[1] + offset))
            for a, b in random_graph(seed)
        }

    def _start(self, seed, channel="chain", value="g"):
        """Direct rows of a graph, half of its derived rows, and stale
        derived rows; returns ``(direct, expected)``."""
        rng = random.Random(seed)
        direct = self._graph(seed)
        expected = reference_derived(direct, _consented_pivot_content_type_ids(channel))
        kept = {p for p in expected if rng.random() < 0.5}
        nodes = sorted({node for p in direct for node in p})
        stale = {
            pair(u, v)
            for i, u in enumerate(nodes)
            for v in nodes[i + 1 :]
            if pair(u, v) not in expected
            and pair(u, v) not in direct
            and rng.random() < 0.1
        }
        stale |= (
            {pair((_ct(AffinityDepartment), 900 + seed), nodes[0])} if nodes else set()
        )
        _write(channel, value, direct)
        _write(channel, value, kept | stale, derived=True)
        return direct, expected

    @pytest.mark.parametrize("seed", range(0, 40, 3))
    def test_reclose_matches_the_reference(self, seed):
        direct, expected = self._start(seed)
        _write("chain", "h", self._graph(seed + 1000, offset=100))
        _write(
            "chain",
            "h",
            {pair((_ct(AffinityDepartment), 101), (_ct(AffinityDepartment), 102))},
            derived=True,
        )
        before = _rows("chain", "g", True)
        other = {row for row in _all_rows() if row[6] == "h"}

        _reclose_channel_values({"chain": {"g"}})

        after = _rows("chain", "g", True)
        assert set(after) == expected
        assert set(_rows("chain", "g", False)) == direct
        # Derived rows already justified keep their primary keys.
        for kept in expected & set(before):
            assert after[kept] == before[kept]
        # The other value of the channel is not read as part of this group.
        assert {row for row in _all_rows() if row[6] == "h"} == other

    @pytest.mark.parametrize("seed", range(1, 40, 7))
    def test_recompute_applies_the_same_difference(self, seed):
        """_recompute_shared_closure() also deletes unjustified rows and
        returns the number of rows it inserted."""
        direct, expected = self._start(seed)
        missing = expected - set(_rows("chain", "g", True))

        assert _recompute_shared_closure("chain") == len(missing)
        assert set(_rows("chain", "g", True)) == expected

    def test_closed_group_writes_nothing(self):
        direct, expected = self._start(5)
        _reclose_channel_values({"chain": {"g"}})
        before = _all_rows()

        assert _recompute_shared_closure("chain") == 0
        assert _all_rows() == before

    def test_derived_row_made_direct_is_deleted(self):
        """A derived pair that has become direct is no longer derived."""
        dept, alt, proj = (
            _ct(AffinityDepartment),
            _ct(AffinityDepartmentAlt),
            _ct(AffinityProject),
        )
        direct = {pair((dept, 1), (proj, 1)), pair((alt, 1), (proj, 1))}
        _write("geo", "X", direct)
        _write("geo", "X", {pair((dept, 1), (alt, 1))}, derived=True)
        Affinity.objects.create(
            content_type_a_id=alt,
            object_id_a=1,
            content_type_b_id=dept,
            object_id_b=1,
            channel="geo",
            value="X",
        )

        _reclose_channel_values({"geo": {"X"}})

        assert _rows("geo", "X", True) == {}

    def test_mismatched_values_stay_apart(self):
        """The same nodes under two values: each group is closed on its
        own direct rows only."""
        dept, alt, proj = (
            _ct(AffinityDepartment),
            _ct(AffinityDepartmentAlt),
            _ct(AffinityProject),
        )
        _write("geo", "X", {pair((dept, 1), (proj, 1))})
        _write("geo", "Y", {pair((alt, 1), (proj, 1))})
        _write("geo", "X", {pair((dept, 1), (alt, 1))}, derived=True)

        _reclose_channel_values({"geo": {"X", "Y"}})

        assert _rows("geo", "X", True) == {}
        assert _rows("geo", "Y", True) == {}

    def test_pivot_leaving_clears_the_group(self):
        """No pivot left in the group: every derived row goes."""
        dept, alt = _ct(AffinityDepartment), _ct(AffinityDepartmentAlt)
        _write("geo", "X", {pair((dept, 1), (alt, 1))})
        _write(
            "geo",
            "X",
            {pair((dept, 2), (alt, 2)), pair((dept, 1), (alt, 2))},
            derived=True,
        )

        _reclose_channel_values({"geo": {"X"}})

        assert _rows("geo", "X", True) == {}
        assert set(_rows("geo", "X", False)) == {pair((dept, 1), (alt, 1))}


@pytest.mark.integration
class TestDifferenceOnRowsOnEngine(TestDifferenceOnRows):
    """The same rows, on PostgreSQL and MariaDB."""
