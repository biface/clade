# =============================================================================
# tests/test_clade_rebuild_command.py — manage.py clade_rebuild (#122).
#
#   clade_rebuild [--model app_label.Model ...] [--check] [--prune]
#
# --check writes nothing and exits with status 1 on any drift (paths, nodes
# not reached from a root, Affinity rows), so that it can run in CI. Without
# it, the command rebuilds the paths, then the Affinity rows; orphan rows
# are kept and reported unless --prune is given.
#
# Refs: DD-020 (#107), #122, #126
# =============================================================================

from io import StringIO

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.core.management.base import CommandError

from clade.affinity import Affinity
from tests.models import AffinityDepartment, AffinityProject, SimpleNode


def _run(*args):
    out = StringIO()
    call_command("clade_rebuild", *args, stdout=out)
    return out.getvalue()


def _tree():
    root = SimpleNode.objects.create(name="root")
    child = SimpleNode.objects.create(name="child", parent=root)
    SimpleNode.objects.create(name="leaf", parent=child)
    AffinityProject.objects.create(title="p", cost_center="north")
    AffinityDepartment.objects.create(name="d", region="north")
    return root, child


def _orphan():
    ct = ContentType.objects.get_for_model(SimpleNode)
    Affinity.objects.create(
        content_type_a=ct,
        object_id_a=1,
        content_type_b=ct,
        object_id_b=2,
        channel="gone",
        value="v",
    )


@pytest.mark.django_db
class TestCheck:
    def test_consistent_database(self):
        _tree()
        out = _run("--check")
        assert "Paths tests.SimpleNode: 3 nodes, 0 to rewrite, depth 3" in out
        assert out.rstrip().endswith("No drift.")

    def test_drift_exits_with_status_one_and_writes_nothing(self):
        root, _ = _tree()
        SimpleNode.objects.filter(pk=root.pk).update(path="x")
        Affinity.objects.filter(channel="geo").delete()

        with pytest.raises(CommandError) as error:
            _run("--check")

        assert error.value.returncode == 1
        assert SimpleNode.objects.get(pk=root.pk).path == "x"
        assert not Affinity.objects.filter(channel="geo").exists()

    def test_cycle_reported(self):
        root, child = _tree()
        SimpleNode.objects.filter(pk=root.pk).update(parent_id=child.pk)
        out = StringIO()
        with pytest.raises(CommandError):
            call_command("clade_rebuild", "--check", stdout=out)
        assert "not reached from a root" in out.getvalue()


@pytest.mark.django_db
class TestRebuild:
    def test_repairs_then_checks_clean(self):
        root, _ = _tree()
        SimpleNode.objects.update(path="")
        Affinity.objects.all().delete()

        out = _run()

        assert "3 rewritten" in out
        assert "Affinity 'geo'" in out
        assert SimpleNode.objects.get(pk=root.pk).path == str(root.pk)
        assert Affinity.objects.filter(channel="geo").count() == 1
        assert _run("--check").rstrip().endswith("No drift.")

    def test_cycle_refused(self):
        root, child = _tree()
        SimpleNode.objects.filter(pk=root.pk).update(parent_id=child.pk)
        with pytest.raises(CommandError, match="not reached from a root"):
            _run()

    def test_model_option_limits_the_paths(self):
        _tree()
        out = _run("--model", "tests.SimpleNode")
        assert [line for line in out.splitlines() if line.startswith("Paths")] == [
            line
            for line in out.splitlines()
            if line.startswith("Paths tests.SimpleNode")
        ]
        assert "Paths tests.SimpleNode" in out

    def test_orphans_kept_then_pruned(self):
        _tree()
        _orphan()

        out = _run()
        assert "Orphan Affinity rows kept: 1" in out
        assert Affinity.objects.filter(channel="gone").exists()

        out = _run("--prune")
        assert "Orphan Affinity rows deleted: 1" in out
        assert not Affinity.objects.filter(channel="gone").exists()


@pytest.mark.django_db
class TestArguments:
    @pytest.mark.parametrize(
        "args",
        [
            ("--check", "--prune"),
            ("--prune", "--model", "tests.SimpleNode"),
            ("--model", "tests.Missing"),
            ("--model", "contenttypes.ContentType"),
        ],
    )
    def test_refused(self, args):
        with pytest.raises(CommandError):
            _run(*args)


@pytest.mark.integration
class TestCheckOnEngine(TestCheck):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestRebuildOnEngine(TestRebuild):
    """The same cases on PostgreSQL and MariaDB."""
