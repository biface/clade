# =============================================================================
# tests/test_installed_models.py — Only installed models feed the Affinity
# registry and clade_rebuild (#122).
#
# CladeNode.__subclasses__() also holds the classes declared under
# django.test.utils.isolate_apps() until the garbage collector frees them.
# When that happens depends on the interpreter: under Python 3.14 the
# classes of tests/test_affinity.py were still alive later in the run, so
# the command walked a model without a table ("no such table:
# tests_dupchannelnode") and a registry rebuild saw rules no installed model
# declares (test_affinity_pivots.py::TestTables::test_rebuilt_with_the_
# registry). Reproduced on any version with the garbage collector disabled.
#
# Here the stray class is kept alive on purpose, so the cases do not depend
# on the collector. The system checks still walk every subclass: their own
# tests declare faulty models that way (tests/test_affinity.py).
#
# Refs: DD-005 (#5), DD-020 (#107), #120, #122
# =============================================================================

from io import StringIO

import pytest
from django.core.management import call_command
from django.db import models
from django.test.utils import isolate_apps

import clade.affinity as affinity
from clade.affinity import AffinityRule
from clade.models import CladeNode


def _stray():
    """A CladeNode subclass of an isolated registry, with a rule."""

    class StrayNode(CladeNode):
        region = models.CharField(max_length=64, null=True)

        class Meta(CladeNode.Meta):
            app_label = "tests"
            affinity_rules = [
                AffinityRule(
                    "region",
                    to="tests.AffinityProject",
                    target_field="cost_center",
                    channel="stray",
                )
            ]

    return StrayNode


class TestRegistry:
    @isolate_apps("tests")
    def test_rebuilt_registry_ignores_a_model_outside_the_project(self):
        stray = _stray()  # kept alive until the end of the test
        try:
            affinity.register_affinity_signals()
            assert stray not in affinity._source_registry
            assert all(
                rule.channel != "stray"
                for rules in affinity._source_registry.values()
                for rule in rules
            )
        finally:
            del stray
            affinity.register_affinity_signals()


@pytest.mark.django_db
class TestCommand:
    @isolate_apps("tests")
    def test_check_ignores_a_model_outside_the_project(self):
        stray = _stray()
        out = StringIO()

        call_command("clade_rebuild", "--check", stdout=out)

        assert f"Paths tests.{stray.__name__}" not in out.getvalue()
        assert out.getvalue().rstrip().endswith("No drift.")


@pytest.mark.integration
class TestCommandOnEngine(TestCommand):
    """The same case on PostgreSQL and MariaDB."""
