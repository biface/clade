# =============================================================================
# tests/test_affinity_self_rule.py — AffinityRule targeting its own model.
#
# A rule whose target is its declaring model runs both branches of
# on_affinity_save for every save: the source branch writes
# (saved -> match) and the target branch writes (match -> saved). For a
# symmetric rule (local_field == target_field) that is the same fact
# twice: v0.7.0 stores n(n-1) rows for n instances sharing a value,
# instead of n(n-1)/2 (#109).
#
#   AffinityTranslation   order_id -> order_id   symmetric: one row per
#                                                unordered pair
#   AffinityRelay         out_ref  -> in_ref     directed: p->q and q->p
#                                                are distinct facts, both
#                                                kept (unchanged)
#
# Also covers the UniqueConstraint required by #66 on
# (content_type_a, object_id_a, content_type_b, object_id_b, channel).
#
# Refs: DD-005 (#5), #66, #69, #109
# =============================================================================

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction

from clade.affinity import Affinity, affinities_of
from tests.models import AffinityRelay, AffinityTranslation


def _rows(channel):
    return Affinity.objects.filter(channel=channel)


def _pairs(channel, value=None):
    """Unordered pairs of object ids stored under *channel* (and *value*)."""
    qs = _rows(channel)
    if value is not None:
        qs = qs.filter(value=value)
    return [frozenset((a, b)) for a, b in qs.values_list("object_id_a", "object_id_b")]


def _assert_one_row_per_pair(channel, value, instances):
    """Exactly one row per unordered pair of *instances*, none mirrored."""
    pks = [i.pk for i in instances]
    expected = {frozenset((p, q)) for i, p in enumerate(pks) for q in pks[i + 1 :]}
    stored = _pairs(channel, value)
    assert len(stored) == len(expected)
    assert set(stored) == expected


def _translation(title, order_id="v"):
    return AffinityTranslation.objects.create(title=title, order_id=order_id)


# ---------------------------------------------------------------------------
# Symmetric self-referencing rule
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSymmetricSelfRule:
    """order_id -> order_id: n instances sharing a value, n(n-1)/2 rows."""

    @pytest.mark.parametrize("n", [2, 3, 5])
    def test_one_row_per_unordered_pair(self, n):
        instances = [_translation(f"T{i}") for i in range(n)]
        assert _rows("translation").count() == n * (n - 1) // 2
        _assert_one_row_per_pair("translation", "v", instances)

    def test_save_order_does_not_matter(self):
        """Values assigned after creation, in reverse pk order, then re-saved."""
        instances = [_translation(f"T{i}", order_id=None) for i in range(4)]
        assert _rows("translation").count() == 0

        for instance in reversed(instances):
            instance.order_id = "v"
            instance.save()
        _assert_one_row_per_pair("translation", "v", instances)

        for instance in (instances[2], instances[0]):
            instance.save()
        _assert_one_row_per_pair("translation", "v", instances)

    def test_value_change_moves_pairs(self):
        v1 = [_translation(f"A{i}", "v1") for i in range(3)]
        v2 = [_translation(f"B{i}", "v2") for i in range(2)]

        moved = v1.pop()
        moved.order_id = "v2"
        moved.save()

        _assert_one_row_per_pair("translation", "v1", v1)
        _assert_one_row_per_pair("translation", "v2", [*v2, moved])
        assert _rows("translation").count() == 1 + 3

    def test_value_set_to_null_removes_its_pairs(self):
        instances = [_translation(f"T{i}") for i in range(3)]
        instances[1].order_id = None
        instances[1].save()

        _assert_one_row_per_pair("translation", "v", [instances[0], instances[2]])

    def test_delete_keeps_count_exact(self):
        instances = [_translation(f"T{i}") for i in range(4)]
        instances.pop(1).delete()

        _assert_one_row_per_pair("translation", "v", instances)

    def test_partners_are_every_other_instance(self):
        """Read side unchanged: n-1 distinct partners, self excluded."""
        instances = [_translation(f"T{i}") for i in range(4)]
        _translation("other", "w")

        partners = set(affinities_of(instances[0]).values_list("pk", flat=True))
        assert partners == {i.pk for i in instances[1:]}

    def test_no_derived_rows(self):
        """A single self-referencing rule is not a closure pivot."""
        for i in range(3):
            _translation(f"T{i}")
        assert not _rows("translation").filter(is_derived=True).exists()


# ---------------------------------------------------------------------------
# Directed self-referencing rule (two fields) — behaviour preserved
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestDirectedSelfRule:
    """out_ref -> in_ref: each direction is its own fact, kept as in v0.7.0."""

    def test_both_directions_kept_with_their_own_value(self):
        p = AffinityRelay.objects.create(name="P", out_ref="1", in_ref="2")
        q = AffinityRelay.objects.create(name="Q", out_ref="2", in_ref="1")

        stored = set(_rows("relay").values_list("object_id_a", "object_id_b", "value"))
        assert stored == {(p.pk, q.pk, "1"), (q.pk, p.pk, "2")}

    def test_both_directions_kept_with_equal_values(self):
        p = AffinityRelay.objects.create(name="P", out_ref="v", in_ref="v")
        q = AffinityRelay.objects.create(name="Q", out_ref="v", in_ref="v")

        stored = set(_rows("relay").values_list("object_id_a", "object_id_b"))
        assert stored == {(p.pk, q.pk), (q.pk, p.pk)}

    def test_one_direction_only(self):
        p = AffinityRelay.objects.create(name="P", out_ref="1", in_ref="x")
        q = AffinityRelay.objects.create(name="Q", out_ref="y", in_ref="1")

        stored = list(_rows("relay").values_list("object_id_a", "object_id_b"))
        assert stored == [(p.pk, q.pk)]
        assert list(affinities_of(q).values_list("pk", flat=True)) == [p.pk]


# ---------------------------------------------------------------------------
# UniqueConstraint (#66)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAffinityUniqueConstraint:
    """No two rows with the same (ct_a, obj_a, ct_b, obj_b, channel)."""

    def _row(self, a, b, channel="translation", value="v"):
        ct = ContentType.objects.get_for_model(AffinityTranslation)
        return Affinity(
            content_type_a=ct,
            object_id_a=a,
            content_type_b=ct,
            object_id_b=b,
            channel=channel,
            value=value,
        )

    def test_exact_duplicate_rejected(self):
        self._row(1, 2).save()
        with pytest.raises(IntegrityError), transaction.atomic():
            self._row(1, 2, value="other").save()

    def test_reverse_orientation_allowed(self):
        """Directed rules need (a, b) and (b, a) as two rows."""
        self._row(1, 2).save()
        self._row(2, 1).save()
        assert Affinity.objects.count() == 2

    def test_other_channel_allowed(self):
        self._row(1, 2).save()
        self._row(1, 2, channel="relay").save()
        assert Affinity.objects.count() == 2
