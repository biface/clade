# =============================================================================
# tests/lineage/test_checks.py — clade.W001 and clade.E004 (#116).
#
# clade.W001  The path field or the ``parent`` foreign key lacks an
#             attribute clade relies on. Judged on attributes, not on how the
#             field was written: a hand-written field with the canonical
#             attributes passes (BenchNode and AdoptNode do), cosmetic
#             attributes (verbose_name, help_text) are ignored.
#               path:   blank=True, editable=False, db_index=True
#               parent: ForeignKey to the model itself, null=True, blank=True
# clade.E004  The path field is renamed but ``ordering`` still names "path"
#             (typically inherited from CladeNode.Meta).
#
# Each faulty model is declared under isolate_apps; results are filtered on
# the model under test, since the check functions walk every CladeNode
# subclass still alive.
#
# Refs: DD-020 (#107), #116
# =============================================================================

import pytest
from django.apps import apps
from django.db import models
from django.test.utils import isolate_apps

from clade.checks import check_path_fields, check_path_ordering
from clade.deletion import ADOPT
from clade.fields import LtreeField, descent, lineage
from clade.models import CladeNode


def _ids_for(errors, model) -> list:
    return [e.id for e in errors if e.obj is model]


class TestRegistry:
    def test_registered_models_are_clean(self):
        registered = set(apps.get_models())
        for check in (check_path_fields, check_path_ordering):
            assert [e for e in check(app_configs=None) if e.obj in registered] == []


class TestW001Path:
    @isolate_apps("tests")
    def test_hand_written_without_canonical_attributes(self):
        class LoosePathNode(CladeNode):
            path = LtreeField(max_length=255)

        errors = check_path_fields(app_configs=None)
        assert _ids_for(errors, LoosePathNode) == ["clade.W001"]
        error = next(e for e in errors if e.obj is LoosePathNode)
        assert "path" in error.msg
        assert "lineage(" in error.hint

    @isolate_apps("tests")
    def test_missing_db_index_only(self):
        class UnindexedPathNode(CladeNode):
            path = LtreeField(max_length=255, blank=True, editable=False)

        errors = check_path_fields(app_configs=None)
        assert _ids_for(errors, UnindexedPathNode) == ["clade.W001"]

    @isolate_apps("tests")
    def test_hand_written_with_canonical_attributes(self):
        class CanonicalPathNode(CladeNode):
            path = LtreeField(max_length=500, blank=True, editable=False, db_index=True)

        assert _ids_for(check_path_fields(app_configs=None), CanonicalPathNode) == []

    @isolate_apps("tests")
    def test_factory_with_another_length(self):
        class LongPathNode(CladeNode):
            path = lineage(max_length=1024)

        assert _ids_for(check_path_fields(app_configs=None), LongPathNode) == []

    @isolate_apps("tests")
    def test_renamed_factory_field(self):
        class TrailNode(CladeNode):
            path = None  # type: ignore[assignment]
            trail = lineage()

            class Meta(CladeNode.Meta):
                ordering = ["trail"]

        assert _ids_for(check_path_fields(app_configs=None), TrailNode) == []


class TestW001Parent:
    @isolate_apps("tests")
    def test_not_nullable(self):
        class StrictParentNode(CladeNode):
            parent = models.ForeignKey(  # type: ignore[assignment]
                "self", on_delete=ADOPT, related_name="children"
            )

        errors = check_path_fields(app_configs=None)
        assert _ids_for(errors, StrictParentNode) == ["clade.W001"]
        error = next(e for e in errors if e.obj is StrictParentNode)
        assert "parent" in error.msg
        assert "descent(" in error.hint

    @isolate_apps("tests")
    def test_not_a_self_reference(self):
        class Owner(models.Model):
            pass

        class ForeignParentNode(CladeNode):
            parent = models.ForeignKey(  # type: ignore[assignment]
                Owner, null=True, blank=True, on_delete=models.CASCADE
            )

        assert _ids_for(check_path_fields(app_configs=None), ForeignParentNode) == [
            "clade.W001"
        ]

    @isolate_apps("tests")
    def test_not_a_foreign_key(self):
        class ScalarParentNode(CladeNode):
            parent = models.IntegerField(  # type: ignore[assignment]
                null=True, blank=True
            )

        assert _ids_for(check_path_fields(app_configs=None), ScalarParentNode) == [
            "clade.W001"
        ]

    @isolate_apps("tests")
    def test_hand_written_with_canonical_attributes(self):
        """The shape of AdoptNode and BenchNode: no verbose_name, no warning."""

        class HandAdoptNode(CladeNode):
            parent = models.ForeignKey(  # type: ignore[assignment]
                "self",
                null=True,
                blank=True,
                on_delete=ADOPT,
                related_name="children",
            )

        assert _ids_for(check_path_fields(app_configs=None), HandAdoptNode) == []

    @isolate_apps("tests")
    def test_descent_with_adopt(self):
        class DescentAdoptNode(CladeNode):
            parent = descent(on_delete=ADOPT, related_name="offspring")

        assert _ids_for(check_path_fields(app_configs=None), DescentAdoptNode) == []

    @isolate_apps("tests")
    def test_both_fields_faulty_give_two_warnings(self):
        class AllLooseNode(CladeNode):
            path = LtreeField(max_length=255)
            parent = models.ForeignKey(  # type: ignore[assignment]
                "self", on_delete=models.CASCADE
            )

        assert _ids_for(check_path_fields(app_configs=None), AllLooseNode) == [
            "clade.W001",
            "clade.W001",
        ]


class TestE004:
    @isolate_apps("tests")
    def test_renamed_with_inherited_ordering(self):
        class InheritedOrderingNode(CladeNode):
            path = None  # type: ignore[assignment]
            trail = lineage()

        errors = check_path_ordering(app_configs=None)
        assert _ids_for(errors, InheritedOrderingNode) == ["clade.E004"]
        error = next(e for e in errors if e.obj is InheritedOrderingNode)
        assert "trail" in error.hint

    @isolate_apps("tests")
    def test_renamed_with_descending_path_ordering(self):
        class DescendingNode(CladeNode):
            path = None  # type: ignore[assignment]
            trail = lineage()

            class Meta(CladeNode.Meta):
                ordering = ["-path"]

        assert _ids_for(check_path_ordering(app_configs=None), DescendingNode) == [
            "clade.E004"
        ]

    @isolate_apps("tests")
    def test_renamed_with_own_ordering(self):
        class OrderedTrailNode(CladeNode):
            path = None  # type: ignore[assignment]
            trail = lineage()

            class Meta(CladeNode.Meta):
                ordering = ["trail"]

        assert _ids_for(check_path_ordering(app_configs=None), OrderedTrailNode) == []

    @isolate_apps("tests")
    def test_default_name_with_inherited_ordering(self):
        class PlainNode(CladeNode):
            pass

        assert _ids_for(check_path_ordering(app_configs=None), PlainNode) == []

    @isolate_apps("tests")
    def test_unresolvable_path_field_is_left_to_runtime(self):
        """No path field at all: E004 does not apply, nothing is reported."""

        class PathlessNode(CladeNode):
            path = None  # type: ignore[assignment]

            class Meta(CladeNode.Meta):
                ordering = ["pk"]

        assert _ids_for(check_path_ordering(app_configs=None), PathlessNode) == []
        assert _ids_for(check_path_fields(app_configs=None), PathlessNode) == []


@pytest.mark.django_db
class TestRegistration:
    def test_checks_run_with_manage_py_check(self):
        from django.core import checks

        registered = checks.registry.registry.get_checks()
        assert check_path_fields in registered
        assert check_path_ordering in registered
