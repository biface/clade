# =============================================================================
# tests/test_affinity_resync.py — a save resynchronises only the rules
# whose field changed (#119).
#
# pre_save reads the stored values of the rule fields; post_save compares
# them with the saved values and resynchronises the matching rules only.
# A save that changes no rule field writes no Affinity row.
#
# Every case compares the rows left by the save with a reference: the rows
# a full resync produces from the stored state — every row deleted, then
# every node reloaded and synchronised from scratch, as v0.7.0 did on each
# save. The reference is computed inside a nested atomic block marked for
# rollback: a savepoint rolled back at once, written without
# transaction.savepoint(), which Django 6.1 deprecates (#136).
#
# A field left out of update_fields is not written: its rows must keep
# describing the stored value. v0.7.0 resynchronised from the in-memory
# value, so its rows could describe a value the database never held.
#
# These cases also run on PostgreSQL and MariaDB.
#
# Refs: DD-005 (#5), DD-018 (#88), DT-020 (#107), #109, #119, #136
# =============================================================================

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from clade.affinity import (
    Affinity,
    _source_registry,
    _target_registry,
    on_affinity_save,
)
from tests.models import (
    AffinityChainA,
    AffinityChainB,
    AffinityChainC,
    AffinityChainD,
    AffinityDepartment,
    AffinityDepartmentAlt,
    AffinityProject,
    AffinityRelay,
    AffinityTranslation,
)


def _rows():
    """Every Affinity row, without its primary key."""
    return sorted(
        Affinity.objects.values_list(
            "content_type_a",
            "object_id_a",
            "content_type_b",
            "object_id_b",
            "channel",
            "value",
            "is_derived",
        )
    )


def _pks():
    return set(Affinity.objects.values_list("pk", flat=True))


def _reference_rows():
    """The rows a full resync produces from the stored state.

    No snapshot is set on the reloaded nodes, so ``on_affinity_save``
    synchronises every rule of each of them.
    """
    with transaction.atomic():
        Affinity.objects.all().delete()
        for model in set(_source_registry) | set(_target_registry):
            for node in model._default_manager.all():
                on_affinity_save(model, node, created=False)
        rows = _rows()
        transaction.set_rollback(True)
    return rows


def _assert_rows_as_reference():
    assert _rows() == _reference_rows()


@pytest.fixture
def world(db):
    """Every kind of rule, with rows on every channel.

    "geo" (shared, with its closure), "management" (unshared), "chain"
    (ring, every model a pivot), "translation" (symmetric self rule,
    #109) and "relay" (directed self rule).
    """
    nodes = {
        "p": AffinityProject.objects.create(title="P", cost_center="west", lead="L"),
        "q": AffinityProject.objects.create(title="Q", cost_center="east", lead="M"),
        "d": AffinityDepartment.objects.create(name="D", region="west", manager="L"),
        "s": AffinityDepartmentAlt.objects.create(name="S", zone="west"),
        "a": AffinityChainA.objects.create(v="v"),
        "b": AffinityChainB.objects.create(v="v"),
        "c": AffinityChainC.objects.create(v="v"),
        "e": AffinityChainD.objects.create(v="v"),
        "t1": AffinityTranslation.objects.create(title="t1", order_id="o"),
        "t2": AffinityTranslation.objects.create(title="t2", order_id="o"),
        "t3": AffinityTranslation.objects.create(title="t3", order_id="o"),
        "r1": AffinityRelay.objects.create(name="r1", out_ref="x", in_ref="y"),
        "r2": AffinityRelay.objects.create(name="r2", out_ref="y", in_ref="x"),
    }
    assert Affinity.objects.filter(is_derived=True).exists()
    return {key: type(node).objects.get(pk=node.pk) for key, node in nodes.items()}


@pytest.mark.django_db
class TestResync:
    def test_resave_unchanged_writes_nothing(self, world):
        pks, rows = _pks(), _rows()

        for node in world.values():
            node.save()

        assert _pks() == pks
        assert _rows() == rows
        _assert_rows_as_reference()

    def test_same_value_in_another_type_is_unchanged(self, world):
        """``to_python()`` turns the int into the string the database holds."""
        project, dept = world["p"], world["d"]
        project.lead = "7"
        project.save()
        dept.manager = "7"
        dept.save()
        project = AffinityProject.objects.get(pk=project.pk)
        pks = _pks()

        project.lead = 7
        project.save()

        assert _pks() == pks
        _assert_rows_as_reference()

    def test_change_of_one_rule_leaves_the_other_rules_alone(self, world):
        dept = world["d"]
        geo = set(
            Affinity.objects.filter(channel="geo", object_id_a=dept.pk).values_list(
                "pk", flat=True
            )
        )

        dept.manager = "M"
        dept.save()

        assert geo <= _pks()
        _assert_rows_as_reference()

    def test_change_of_a_target_field(self, world):
        project = world["p"]
        project.cost_center = "east"
        project.save()

        _assert_rows_as_reference()

    def test_change_of_a_shared_value_recloses(self, world):
        alt = world["s"]
        alt.zone = "east"
        alt.save()

        _assert_rows_as_reference()

    def test_change_in_a_ring(self, world):
        node = world["b"]
        node.v = "w"
        node.save()

        _assert_rows_as_reference()

    def test_symmetric_self_rule(self, world):
        member = world["t2"]
        member.order_id = "p"
        member.save()

        _assert_rows_as_reference()

    def test_directed_self_rule_target_side_only(self, world):
        relay = world["r1"]
        relay.in_ref = "z"
        relay.save()

        _assert_rows_as_reference()

    def test_field_left_out_of_update_fields(self, world):
        """The region changes in memory only: the rows keep the stored one."""
        dept = world["d"]
        pks = _pks()

        dept.region = "east"
        dept.name = "renamed"
        dept.save(update_fields=["name"])

        _assert_rows_as_reference()
        assert _pks() == pks

    def test_rule_field_in_update_fields(self, world):
        dept = world["d"]
        dept.region = "east"
        dept.save(update_fields=["region"])

        _assert_rows_as_reference()

    def test_deferred_rule_field_is_not_loaded(self, world):
        """Django saves only the loaded fields: no rule field is read and
        no Affinity statement is sent. (The tree side loads the deferred
        ``parent_id`` and path on its own; that is not Affinity's.)"""
        dept = AffinityDepartment.objects.only("name").get(pk=world["d"].pk)
        dept.name = "renamed"

        with CaptureQueriesContext(connection) as ctx:
            dept.save()

        sent = " ".join(query["sql"] for query in ctx.captured_queries)
        assert Affinity._meta.db_table not in sent
        assert "region" not in sent and "manager" not in sent
        _assert_rows_as_reference()

    def test_failed_save_then_save(self, world):
        """A save that fails after pre_save leaves no effect on the next one."""
        dept = world["d"]
        dept.name = None
        with pytest.raises(IntegrityError), transaction.atomic():
            dept.save()

        dept.name = "D"
        dept.region = "east"
        dept.save()

        _assert_rows_as_reference()

    def test_new_instance_synchronises_every_rule(self, world):
        AffinityDepartment.objects.create(name="D2", region="east", manager="M")

        _assert_rows_as_reference()


@pytest.mark.integration
class TestResyncOnEngine(TestResync):
    """The same cases on PostgreSQL and MariaDB."""
