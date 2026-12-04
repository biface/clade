# =============================================================================
# tests/test_raw_saves.py — loaddata and other raw saves (#122).
#
# Django's deserialisation (loaddata, TestCase fixtures) saves every object
# with raw=True: the row is stored as the fixture describes it. clade's
# handlers used to run anyway. The path handler read the parent, which a
# fixture may list after its child: a correct fixture listing a child first
# was stored with the child's path rewritten as a root path ("2" instead of
# "1.2", found on 2026-12-04). The Affinity handlers matched against a
# database still being loaded.
#
# Since #122, a raw save is left alone: the fixture's paths are kept as
# written, no Affinity row is written during the load, and clade_rebuild
# (rebuild_paths(), rebuild_affinities()) restores whatever the fixture
# leaves inconsistent.
#
# Refs: DD-005 (#5), DD-013 (#40), DD-020 (#107), #122
# =============================================================================

import json
from io import StringIO

import pytest
from django.core.management import call_command

from clade.affinity import Affinity
from clade.rebuild import rebuild_affinities, rebuild_paths
from tests.models import AffinityDepartment, AffinityProject, SimpleNode


def _load(tmp_path, objects):
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps(objects))
    call_command("loaddata", str(fixture), verbosity=0)


def _node(pk, parent, path):
    return {
        "model": "tests.simplenode",
        "pk": pk,
        "fields": {"name": f"n{pk}", "parent": parent, "path": path},
    }


@pytest.mark.django_db
class TestPaths:
    def test_child_listed_before_its_parent_keeps_its_path(self, tmp_path):
        _load(tmp_path, [_node(2, 1, "1.2"), _node(1, None, "1")])

        assert dict(SimpleNode.objects.values_list("pk", "path")) == {1: "1", 2: "1.2"}
        assert not rebuild_paths(SimpleNode, check=True).drift

    def test_fixture_without_paths_is_rebuilt(self, tmp_path):
        _load(tmp_path, [_node(1, None, ""), _node(2, 1, ""), _node(3, 2, "")])
        assert set(SimpleNode.objects.values_list("path", flat=True)) == {""}

        rebuild_paths(SimpleNode)

        assert dict(SimpleNode.objects.values_list("pk", "path")) == {
            1: "1",
            2: "1.2",
            3: "1.2.3",
        }

    def test_ordinary_save_still_maintains_paths(self):
        """raw=False — save(), create() — is unchanged."""
        root = SimpleNode.objects.create(name="root")
        child = SimpleNode.objects.create(name="child", parent=root)
        assert child.path == f"{root.pk}.{child.pk}"


@pytest.mark.django_db
class TestAffinity:
    def test_load_writes_no_row_and_the_rebuild_writes_the_rows_of_saves(
        self, tmp_path
    ):
        AffinityProject.objects.create(title="p", cost_center="north", lead="ann")
        AffinityDepartment.objects.create(name="d", region="north", manager="ann")
        saved = set(
            Affinity.objects.values_list(
                "object_id_a", "object_id_b", "channel", "value", "is_derived"
            )
        )
        assert saved
        objects = json.loads(_dump("tests.AffinityProject")) + json.loads(
            _dump("tests.AffinityDepartment")
        )
        AffinityDepartment.objects.all().delete()
        AffinityProject.objects.all().delete()
        assert not Affinity.objects.exists()

        _load(tmp_path, objects)

        assert not Affinity.objects.exists()
        rebuild_affinities()
        assert (
            set(
                Affinity.objects.values_list(
                    "object_id_a", "object_id_b", "channel", "value", "is_derived"
                )
            )
            == saved
        )


def _dump(label):
    out = StringIO()
    call_command("dumpdata", label, stdout=out)
    return out.getvalue()


@pytest.mark.integration
class TestPathsOnEngine(TestPaths):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestAffinityOnEngine(TestAffinity):
    """The same case on PostgreSQL and MariaDB."""
