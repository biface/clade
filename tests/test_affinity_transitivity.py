# =============================================================================
# tests/test_affinity_transitivity.py — DD-018 closure engine and its
# invalidation, on SQLite.
#
# The closure comments of #95 and #96 named this module (94423c6), but it
# was never committed: until v0.8.0 the closure ran on SQLite only through
# the query-count tests of #110. Added with #118, before any change to the
# closure or the resync (#119, #121). The same cases run on PostgreSQL and
# MariaDB through the subclasses of
# tests/test_affinity_transitivity_integration.py.
#
# Fixtures:
#   "geo"    AffinityDepartment and AffinityDepartmentAlt -> AffinityProject,
#            both shared=True: AffinityProject is the consented pivot.
#   "chain"  ring AffinityChainA -> B -> C -> D -> A, every model a pivot.
#   "management"  AffinityDepartment -> AffinityProject, shared=False:
#            fan-out only, never a pivot.
#
# Beyond the cases announced by #95 and #96, the closure is checked where a
# single-group fixture cannot fail: several values of one channel, two
# closure channels side by side, several pivot components inside one
# (channel, value) group, and a non-pivot node shared by two components.
# The last two states are not reachable through saves (every member of a
# group matches every pivot of that group), so they are written as rows and
# closed by the engine directly, as the mismatched-value case already is.
#
# Refs: DD-018 (#88), #92, #93, #95, #96, #118
# =============================================================================

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

from clade.affinity import Affinity, _recompute_shared_closure
from tests.models import (
    AffinityChainA,
    AffinityChainB,
    AffinityChainC,
    AffinityChainD,
    AffinityDepartment,
    AffinityDepartmentAlt,
    AffinityProject,
)


def _ct(model):
    return ContentType.objects.get_for_model(model)


def _key(node):
    """``(content_type_id, object_id)`` — an endpoint as the closure sees it."""
    return (_ct(type(node)).pk, node.pk)


def _pair_exists(a, b, channel, is_derived=None):
    ct_a, ct_b = _ct(type(a)), _ct(type(b))
    qs = Affinity.objects.filter(
        Q(
            content_type_a=ct_a,
            object_id_a=a.pk,
            content_type_b=ct_b,
            object_id_b=b.pk,
        )
        | Q(
            content_type_a=ct_b,
            object_id_a=b.pk,
            content_type_b=ct_a,
            object_id_b=a.pk,
        ),
        channel=channel,
    )
    if is_derived is not None:
        qs = qs.filter(is_derived=is_derived)
    return qs.exists()


def _all_pairs(channel):
    """{frozenset({a_key, b_key}): is_derived} for every row under
    *channel*, keyed by (content_type_id, object_id)."""
    result = {}
    for row in Affinity.objects.filter(channel=channel):
        a = (row.content_type_a_id, row.object_id_a)
        b = (row.content_type_b_id, row.object_id_b)
        result[frozenset((a, b))] = row.is_derived
    return result


def _derived(channel):
    """The derived pairs under *channel*, as frozensets of endpoints."""
    return {pair for pair, derived in _all_pairs(channel).items() if derived}


def _derived_pks(channel):
    return set(
        Affinity.objects.filter(channel=channel, is_derived=True).values_list(
            "pk", flat=True
        )
    )


def _direct_row(a, b, channel, value):
    """Write one direct row by hand, for states saves cannot reach."""
    Affinity.objects.create(
        content_type_a=_ct(type(a)),
        object_id_a=a.pk,
        content_type_b=_ct(type(b)),
        object_id_b=b.pk,
        channel=channel,
        value=value,
    )


@pytest.mark.django_db
class TestClosure:
    """Closure correctness (#95)."""

    def test_two_hop_chain_produces_exact_derived_set(self):
        p = AffinityProject.objects.create(title="P", cost_center="west")
        d = AffinityDepartment.objects.create(name="D", region="west")
        s = AffinityDepartmentAlt.objects.create(name="S", zone="west")

        assert _pair_exists(d, p, "geo", is_derived=False)
        assert _pair_exists(s, p, "geo", is_derived=False)
        assert _pair_exists(d, s, "geo", is_derived=True)

        pairs = _all_pairs("geo")
        assert len(pairs) == 3
        assert list(pairs.values()).count(True) == 1

    def test_ring_closes_into_complete_graph(self):
        a = AffinityChainA.objects.create(v="west")
        b = AffinityChainB.objects.create(v="west")
        c = AffinityChainC.objects.create(v="west")
        d = AffinityChainD.objects.create(v="west")

        for x, y in [(a, b), (b, c), (c, d), (d, a)]:
            assert _pair_exists(x, y, "chain", is_derived=False)

        assert _pair_exists(a, c, "chain", is_derived=True)
        assert _pair_exists(b, d, "chain", is_derived=True)

        pairs = _all_pairs("chain")
        assert len(pairs) == 6
        assert list(pairs.values()).count(True) == 2
        assert list(pairs.values()).count(False) == 4

    def test_mismatched_value_at_pivot_produces_no_derived_row(self):
        d = AffinityDepartment.objects.create(name="D")
        p = AffinityProject.objects.create(title="P")
        s = AffinityDepartmentAlt.objects.create(name="S")
        _direct_row(d, p, "geo", "west")
        _direct_row(p, s, "geo", "east")

        created = _recompute_shared_closure("geo")

        assert created == 0
        assert not _pair_exists(d, s, "geo")

    def test_rerunning_closure_creates_nothing_new(self):
        AffinityChainA.objects.create(v="west")
        AffinityChainB.objects.create(v="west")
        AffinityChainC.objects.create(v="west")
        AffinityChainD.objects.create(v="west")

        pairs_before = _all_pairs("chain")
        assert len(pairs_before) == 6

        created = _recompute_shared_closure("chain")

        assert created == 0
        assert _all_pairs("chain") == pairs_before
        assert _recompute_shared_closure("chain") == 0

    def test_values_of_one_channel_close_separately(self):
        """Two values of "geo": each group closes on its own members."""
        AffinityProject.objects.create(title="P-west", cost_center="west")
        AffinityProject.objects.create(title="P-east", cost_center="east")
        d_west = AffinityDepartment.objects.create(name="D-west", region="west")
        d_east = AffinityDepartment.objects.create(name="D-east", region="east")
        s_west = AffinityDepartmentAlt.objects.create(name="S-west", zone="west")
        s_east = AffinityDepartmentAlt.objects.create(name="S-east", zone="east")

        assert _derived("geo") == {
            frozenset((_key(d_west), _key(s_west))),
            frozenset((_key(d_east), _key(s_east))),
        }
        assert set(
            Affinity.objects.filter(channel="geo", is_derived=True).values_list(
                "value", flat=True
            )
        ) == {"west", "east"}

    def test_two_closure_channels_side_by_side(self):
        """ "geo" and "chain" close at the same time, each within itself."""
        p = AffinityProject.objects.create(title="P", cost_center="west")
        d = AffinityDepartment.objects.create(name="D", region="west")
        s = AffinityDepartmentAlt.objects.create(name="S", zone="west")
        a = AffinityChainA.objects.create(v="west")
        b = AffinityChainB.objects.create(v="west")
        c = AffinityChainC.objects.create(v="west")
        d_ring = AffinityChainD.objects.create(v="west")

        assert _derived("geo") == {frozenset((_key(d), _key(s)))}
        assert _derived("chain") == {
            frozenset((_key(a), _key(c))),
            frozenset((_key(b), _key(d_ring))),
        }
        assert not _pair_exists(p, a, "geo")
        assert not _pair_exists(p, a, "chain")

    def test_unshared_channel_beside_a_shared_one_derives_nothing(self):
        """ "management" fans out to one project; "geo" closes alongside."""
        AffinityProject.objects.create(title="P", cost_center="west", lead="L")
        d1 = AffinityDepartment.objects.create(name="D1", region="west", manager="L")
        d2 = AffinityDepartment.objects.create(name="D2", manager="L")
        s = AffinityDepartmentAlt.objects.create(name="S", zone="west")

        assert len(_all_pairs("management")) == 2
        assert _derived("management") == set()
        assert _recompute_shared_closure("management") == 0
        assert not _pair_exists(d1, d2, "management")
        assert _derived("geo") == {frozenset((_key(d1), _key(s)))}

    def test_pivot_components_in_one_group_stay_apart(self):
        """Two pivots under "geo"/"west", each with its own members."""
        p1 = AffinityProject.objects.create(title="P1")
        p2 = AffinityProject.objects.create(title="P2")
        d1 = AffinityDepartment.objects.create(name="D1")
        d2 = AffinityDepartment.objects.create(name="D2")
        s1 = AffinityDepartmentAlt.objects.create(name="S1")
        s2 = AffinityDepartmentAlt.objects.create(name="S2")
        _direct_row(d1, p1, "geo", "west")
        _direct_row(s1, p1, "geo", "west")
        _direct_row(d2, p2, "geo", "west")
        _direct_row(s2, p2, "geo", "west")

        assert _recompute_shared_closure("geo") == 2

        assert _derived("geo") == {
            frozenset((_key(d1), _key(s1))),
            frozenset((_key(d2), _key(s2))),
        }

    def test_non_pivot_node_shared_by_components_is_no_hinge(self):
        """D1 touches both pivots; it joins each component, never links them."""
        p1 = AffinityProject.objects.create(title="P1")
        p2 = AffinityProject.objects.create(title="P2")
        d1 = AffinityDepartment.objects.create(name="D1")
        s1 = AffinityDepartmentAlt.objects.create(name="S1")
        s2 = AffinityDepartmentAlt.objects.create(name="S2")
        _direct_row(d1, p1, "geo", "west")
        _direct_row(s1, p1, "geo", "west")
        _direct_row(d1, p2, "geo", "west")
        _direct_row(s2, p2, "geo", "west")

        assert _recompute_shared_closure("geo") == 2

        assert _derived("geo") == {
            frozenset((_key(d1), _key(s1))),
            frozenset((_key(d1), _key(s2))),
        }
        assert not _pair_exists(s1, s2, "geo")
        assert not _pair_exists(p1, p2, "geo")


@pytest.mark.django_db
class TestInvalidation:
    """Invalidation on bridge deletion and value change (#96), through the
    real post_save/post_delete signals."""

    def test_deleting_sole_bridge_removes_derived_pair(self):
        d = AffinityDepartment.objects.create(name="D", region="west")
        p = AffinityProject.objects.create(title="P", cost_center="west")
        s = AffinityDepartmentAlt.objects.create(name="S", zone="west")

        assert _pair_exists(d, s, "geo", is_derived=True)

        p.delete()

        assert not _pair_exists(d, s, "geo")

    def test_deleting_bridge_with_alternate_path_recreates_pair(self):
        a = AffinityChainA.objects.create(v="west")
        b = AffinityChainB.objects.create(v="west")
        c = AffinityChainC.objects.create(v="west")
        AffinityChainD.objects.create(v="west")

        assert _pair_exists(a, c, "chain", is_derived=True)

        b.delete()

        assert not _pair_exists(a, b, "chain")
        assert not _pair_exists(b, c, "chain")
        assert _pair_exists(a, c, "chain", is_derived=True)

    def test_value_change_away_from_shared_value_removes_derived_pair(self):
        d = AffinityDepartment.objects.create(name="D", region="west")
        p = AffinityProject.objects.create(title="P", cost_center="west")
        s = AffinityDepartmentAlt.objects.create(name="S", zone="west")

        assert _pair_exists(d, s, "geo", is_derived=True)

        p.cost_center = "lyon"
        p.save()

        assert not _pair_exists(d, p, "geo")
        assert not _pair_exists(s, p, "geo")
        assert not _pair_exists(d, s, "geo")

    def test_value_change_to_match_different_chain_produces_new_pair(self):
        d = AffinityDepartment.objects.create(name="D", region="west")
        p = AffinityProject.objects.create(title="P", cost_center="west")
        s_west = AffinityDepartmentAlt.objects.create(name="S-west", zone="west")
        s_east = AffinityDepartmentAlt.objects.create(name="S-east", zone="east")

        assert _pair_exists(d, s_west, "geo", is_derived=True)
        assert not _pair_exists(d, s_east, "geo")

        d.region = "east"
        p.cost_center = "east"
        d.save()
        p.save()

        assert not _pair_exists(d, s_west, "geo")
        assert _pair_exists(d, s_east, "geo", is_derived=True)

    def test_other_value_of_the_channel_left_untouched(self):
        """Deleting the "west" bridge keeps the "east" derived row as it is."""
        p_west = AffinityProject.objects.create(title="P-west", cost_center="west")
        AffinityProject.objects.create(title="P-east", cost_center="east")
        d_west = AffinityDepartment.objects.create(name="D-west", region="west")
        AffinityDepartment.objects.create(name="D-east", region="east")
        s_west = AffinityDepartmentAlt.objects.create(name="S-west", zone="west")
        AffinityDepartmentAlt.objects.create(name="S-east", zone="east")
        east = set(
            Affinity.objects.filter(
                channel="geo", value="east", is_derived=True
            ).values_list("pk", flat=True)
        )
        assert len(east) == 1

        p_west.delete()

        assert not _pair_exists(d_west, s_west, "geo")
        assert _derived_pks("geo") == east

    def test_other_closure_channel_left_untouched(self):
        """Deleting the "geo" bridge keeps the "chain" derived rows as they are."""
        p = AffinityProject.objects.create(title="P", cost_center="west")
        d = AffinityDepartment.objects.create(name="D", region="west")
        s = AffinityDepartmentAlt.objects.create(name="S", zone="west")
        AffinityChainA.objects.create(v="west")
        AffinityChainB.objects.create(v="west")
        AffinityChainC.objects.create(v="west")
        AffinityChainD.objects.create(v="west")
        chain = _derived_pks("chain")
        assert len(chain) == 2

        p.delete()

        assert not _pair_exists(d, s, "geo")
        assert _derived_pks("chain") == chain
