# =============================================================================
# tests/test_rebuild_affinities.py — rebuild_affinities() (#122).
#
# rebuild_affinities() recomputes the direct rows of every declared rule —
# one join run by the database per rule — then the closure of the shared
# channels, and writes only the difference. The reference is always what
# saves produce: the same objects saved one by one through the real signals
# (DD-006).
#
# The data set mixes every kind of rule: a shared channel with a consented
# pivot and two source models ("geo"), a directed channel ("management"), a
# symmetric self-referencing rule ("translation", #109), a directed
# self-referencing rule ("relay"), a ring of four models ("chain"), and the
# value forms of #129 ("value_amount"). Some values differ only by case or
# by a trailing space: the database decides whether they match, on save()
# as in the rebuild (MariaDB's collations, DD-019), which is why the pairs
# come from a join run by the database.
#
# Orphan rows — rows no declared rule can produce — are reported, and
# deleted only with prune=True.
#
# Refs: DD-005 (#5), DD-018 (#88), DD-019 (#100), DD-020 (#107), #109, #121,
#       #122, #129
# =============================================================================

from decimal import Decimal

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext

import clade.affinity as affinity_module
from clade.affinity import Affinity
from clade.rebuild import AffinityReport, ChannelReport, rebuild_affinities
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
    AffinityValueMember,
    AffinityValuePivot,
    SimpleNode,
)

ALL_MODELS = (
    AffinityProject,
    AffinityDepartment,
    AffinityDepartmentAlt,
    AffinityTranslation,
    AffinityRelay,
    AffinityChainA,
    AffinityChainB,
    AffinityChainC,
    AffinityChainD,
    AffinityValuePivot,
    AffinityValueMember,
)


def _data():
    """Objects of every rule kind, saved one by one."""
    AffinityProject.objects.create(title="p1", cost_center="north", lead="ann")
    AffinityProject.objects.create(title="p2", cost_center="North", lead="bob")
    AffinityProject.objects.create(title="p3", cost_center="south ", lead=None)
    AffinityDepartment.objects.create(name="d1", region="north", manager="ann")
    AffinityDepartment.objects.create(name="d2", region="south", manager="Bob")
    AffinityDepartment.objects.create(name="d3", region=None, manager=None)
    AffinityDepartmentAlt.objects.create(name="a1", zone="north")
    AffinityDepartmentAlt.objects.create(name="a2", zone="south")
    for title, order in [("t1", "g"), ("t2", "g"), ("t3", "g"), ("t4", "h")]:
        AffinityTranslation.objects.create(title=title, order_id=order)
    AffinityRelay.objects.create(name="r1", out_ref="x", in_ref="y")
    AffinityRelay.objects.create(name="r2", out_ref="y", in_ref="x")
    AffinityRelay.objects.create(name="r3", out_ref="x", in_ref="x")
    for model in (AffinityChainA, AffinityChainB, AffinityChainC, AffinityChainD):
        model.objects.create(v="ring")
    AffinityValuePivot.objects.create(amount=Decimal("1.50"))
    AffinityValueMember.objects.create(amount=Decimal("1.5"))
    AffinityValueMember.objects.create(amount=Decimal("1.50"))


def _rows():
    """Every Affinity row, without its primary key."""
    return set(
        Affinity.objects.values_list(
            "content_type_a_id",
            "object_id_a",
            "content_type_b_id",
            "object_id_b",
            "channel",
            "value",
            "is_derived",
        )
    )


def _writes(captured):
    return [
        q["sql"]
        for q in captured.captured_queries
        if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    ]


def _row(model_a, a, model_b, b, channel, value, derived=False):
    ct = ContentType.objects.get_for_model
    return Affinity.objects.create(
        content_type_a=ct(model_a),
        object_id_a=a,
        content_type_b=ct(model_b),
        object_id_b=b,
        channel=channel,
        value=value,
        is_derived=derived,
    )


@pytest.mark.django_db
class TestSameRowsAsSaves:
    def test_consistent_table_writes_nothing(self):
        _data()
        before = _rows()
        assert any(row[-1] for row in before), "the data set must derive rows"

        with CaptureQueriesContext(connection) as captured:
            report = rebuild_affinities()

        assert _writes(captured) == []
        assert _rows() == before
        assert not report.drift
        assert not rebuild_affinities(check=True).drift

    def test_rows_deleted_by_raw_writes_come_back(self):
        _data()
        saved = _rows()
        Affinity.objects.all().delete()

        check = rebuild_affinities(check=True)
        assert check.drift
        assert _rows() == set()

        report = rebuild_affinities()
        assert _rows() == saved
        direct = sum(1 for row in saved if not row[-1])
        derived = len(saved) - direct
        assert sum(c.direct_missing for c in report.channels.values()) == direct
        assert sum(c.derived_missing for c in report.channels.values()) == derived

    def test_bulk_created_objects_get_the_rows_of_saves(self):
        """The same objects inserted by bulk_create(): no signal, no row;
        the rebuild writes the rows the saves wrote."""
        _data()
        saved = _rows()
        snapshot = {
            model: list(model.objects.order_by("pk").values()) for model in ALL_MODELS
        }
        for model in ALL_MODELS:
            model.objects.all().delete()
        assert _rows() == set()

        for model, values in snapshot.items():
            model.objects.bulk_create(model(**fields) for fields in values)
        assert _rows() == set()

        rebuild_affinities()
        assert _rows() == saved


@pytest.mark.django_db
class TestDrift:
    def test_value_changed_by_update(self):
        """d1 moved from "north" to "south" by update(): its rows are stale,
        the new ones missing, the closures of both groups change. The
        rebuild gives the rows the same change makes through save()."""
        _data()
        d1 = AffinityDepartment.objects.get(name="d1")
        AffinityDepartment.objects.filter(pk=d1.pk).update(region="south")

        report = rebuild_affinities()
        rebuilt = _rows()
        assert report.channels["geo"].direct_stale

        AffinityDepartment.objects.filter(pk=d1.pk).update(region="north")
        rebuild_affinities()
        d1 = AffinityDepartment.objects.get(pk=d1.pk)
        d1.region = "south"
        d1.save()
        assert _rows() == rebuilt

    def test_stored_value_in_another_form(self):
        """A row whose value is not the canonical text (#129) is stale."""
        _data()
        saved = _rows()
        row = Affinity.objects.filter(channel="value_amount", is_derived=False).first()
        Affinity.objects.filter(pk=row.pk).update(value="1.5")

        report = rebuild_affinities(check=True)
        counts = report.channels["value_amount"]
        assert (counts.direct_stale, counts.direct_missing) == (1, 1)

        rebuild_affinities()
        assert _rows() == saved

    def test_derived_rows_missing_and_stale(self):
        _data()
        saved = _rows()
        derived = Affinity.objects.filter(channel="chain", is_derived=True)
        derived.filter(pk=derived.first().pk).delete()
        _row(AffinityDepartment, 999, AffinityDepartmentAlt, 999, "geo", "north", True)

        report = rebuild_affinities(check=True)
        assert report.channels["chain"].derived_missing == 1
        assert report.channels["geo"].derived_stale == 1

        rebuild_affinities()
        assert _rows() == saved

    def test_derived_row_where_a_direct_row_belongs(self):
        """A derived row stored in the orientation of a missing direct row:
        deleted before the direct row is inserted (unique constraint)."""
        _data()
        saved = _rows()
        d1 = AffinityDepartment.objects.get(name="d1")
        p1 = AffinityProject.objects.get(title="p1")
        direct = Affinity.objects.get(
            content_type_a=ContentType.objects.get_for_model(AffinityDepartment),
            object_id_a=d1.pk,
            object_id_b=p1.pk,
            channel="geo",
            is_derived=False,
        )
        Affinity.objects.filter(pk=direct.pk).update(is_derived=True)

        rebuild_affinities()
        assert _rows() == saved


@pytest.mark.django_db
class TestOrphans:
    def _orphans(self):
        _row(SimpleNode, 1, SimpleNode, 2, "gone", "v")
        _row(SimpleNode, 1, SimpleNode, 2, "geo", "north")

    def test_reported_and_kept_without_prune(self):
        _data()
        saved = _rows()
        self._orphans()

        report = rebuild_affinities(check=True)
        assert report.channels["gone"] == ChannelReport(orphans=1)
        assert report.channels["geo"].orphans == 1
        assert report.drift

        report = rebuild_affinities()
        assert report.pruned == 0
        assert len(_rows() - saved) == 2

    def test_deleted_with_prune(self):
        _data()
        saved = _rows()
        self._orphans()

        report = rebuild_affinities(prune=True)

        assert report.pruned == 2
        assert _rows() == saved
        assert not rebuild_affinities(check=True).drift

    def test_prune_refused_with_check_or_models(self):
        with pytest.raises(ValueError):
            rebuild_affinities(check=True, prune=True)
        with pytest.raises(ValueError):
            rebuild_affinities([AffinityTranslation], prune=True)


@pytest.mark.django_db
class TestModels:
    def test_only_the_rules_of_the_models_named(self):
        """Rebuilding AffinityTranslation leaves "geo" broken and does not
        look at orphans."""
        _data()
        saved = _rows()
        Affinity.objects.filter(channel__in=["translation", "geo"]).delete()
        _row(SimpleNode, 1, SimpleNode, 2, "gone", "v")

        report = rebuild_affinities([AffinityTranslation])

        assert set(report.channels) == {"translation"}
        restored = {row for row in saved if row[4] == "translation"}
        assert restored <= _rows()
        assert not any(row[4] == "geo" for row in _rows())
        assert any(row[4] == "gone" for row in _rows())

    def test_a_target_model_names_its_rules(self):
        """AffinityProject is the target of "geo" and "management"."""
        _data()
        report = rebuild_affinities([AffinityProject], check=True)
        assert set(report.channels) == {"geo", "management"}

    def test_reads_the_registry_as_it_stands(self, monkeypatch):
        """register_affinity_signals() rebinds the registry: the rebuild
        reads the current one, not the one of its import."""
        _data()
        monkeypatch.setattr(affinity_module, "_source_registry", {})
        report = rebuild_affinities(check=True)
        assert sum(c.orphans for c in report.channels.values()) == len(_rows())

    def test_report_type(self):
        assert isinstance(rebuild_affinities(check=True), AffinityReport)


@pytest.mark.integration
class TestSameRowsAsSavesOnEngine(TestSameRowsAsSaves):
    """The same cases on PostgreSQL and MariaDB (collations included)."""


@pytest.mark.integration
class TestDriftOnEngine(TestDrift):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestOrphansOnEngine(TestOrphans):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestModelsOnEngine(TestModels):
    """The same cases on PostgreSQL and MariaDB."""
