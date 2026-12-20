# =============================================================================
# tests/test_affinity_migration.py — data steps of clade 0003 (#109).
#
# The test suite builds tables from the models (--no-migrations), so the
# two RunPython functions of 0003 are called directly on rows written in
# the v0.7.0 shape. The UniqueConstraint already exists in that schema:
# the exact-duplicate case drops it for the duration of the test and adds
# it back, which also proves the cleaned data satisfies it.
#
# TestMigration0003Data runs in the standard suite (SQLite);
# TestMigration0003DataIntegration reruns it on PostgreSQL / MariaDB.
# `tox -e migrations` applies 0003 itself on a fresh database.
#
# TestMigration0003SelfContained checks that 0003 runs no code of clade
# (#142): it imports Django only, and finds the symmetric self rules with
# AffinityRule.get_target_model() made to fail.
#
# Refs: #66, #109, #133 (DA-021), #142
# =============================================================================

import ast
import importlib
import inspect
from types import SimpleNamespace

import pytest
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import connection

from clade.affinity import Affinity, AffinityRule
from tests.models import AffinityRelay, AffinityTranslation

migration_0003 = importlib.import_module("clade.migrations.0003_affinity_unique_pair")
_EDITOR = SimpleNamespace(connection=connection)
_CONSTRAINT = next(
    c for c in Affinity._meta.constraints if c.name == "clade_affinity_unique_pair"
)


def _row(model, a, b, channel, value="v"):
    ct = ContentType.objects.get_for_model(model)
    return Affinity.objects.create(
        content_type_a=ct,
        object_id_a=a,
        content_type_b=ct,
        object_id_b=b,
        channel=channel,
        value=value,
    )


def _stored(channel):
    return sorted(
        Affinity.objects.filter(channel=channel).values_list(
            "object_id_a", "object_id_b", "value"
        )
    )


@pytest.mark.django_db(transaction=True)
class TestMigration0003Data:
    """remove_duplicate_rows() and remove_mirrored_rows() on v0.7.0 data."""

    def test_mirrored_rows_of_symmetric_rule_removed(self):
        for a, b in [(1, 2), (2, 1), (1, 3), (3, 1), (2, 3), (3, 2)]:
            _row(AffinityTranslation, a, b, "translation")

        migration_0003.remove_mirrored_rows(apps, _EDITOR)

        assert _stored("translation") == [(1, 2, "v"), (1, 3, "v"), (2, 3, "v")]

    def test_lone_reversed_row_flipped(self):
        _row(AffinityTranslation, 9, 7, "translation", "w")

        migration_0003.remove_mirrored_rows(apps, _EDITOR)

        assert _stored("translation") == [(7, 9, "w")]

    def test_directed_rule_rows_kept(self):
        _row(AffinityRelay, 1, 2, "relay", "1")
        _row(AffinityRelay, 2, 1, "relay", "2")

        migration_0003.remove_mirrored_rows(apps, _EDITOR)

        assert _stored("relay") == [(1, 2, "1"), (2, 1, "2")]

    def test_exact_duplicates_removed_lowest_pk_kept(self):
        # SQLite drops a constraint by rebuilding the table from the model's
        # Meta, so the live Meta must not list it while it is dropped.
        meta = Affinity._meta
        declared = meta.constraints
        meta.constraints = [c for c in declared if c is not _CONSTRAINT]
        with connection.schema_editor() as editor:
            editor.remove_constraint(Affinity, _CONSTRAINT)
        try:
            kept = _row(AffinityTranslation, 4, 5, "translation", "x")
            _row(AffinityTranslation, 4, 5, "translation", "x")
            _row(AffinityTranslation, 4, 5, "translation", "y")
            other = _row(AffinityRelay, 4, 5, "relay", "x")

            migration_0003.remove_duplicate_rows(apps, _EDITOR)

            assert set(Affinity.objects.values_list("pk", flat=True)) == {
                kept.pk,
                other.pk,
            }
        finally:
            meta.constraints = declared
            with connection.schema_editor() as editor:
                editor.add_constraint(Affinity, _CONSTRAINT)


@pytest.mark.integration
class TestMigration0003DataIntegration(TestMigration0003Data):
    """Same data steps on the real engine (PostgreSQL, or MariaDB in CI)."""


class TestMigration0003SelfContained:
    """0003 reads the rules as declared and runs no code of clade (#142)."""

    @pytest.fixture(autouse=True)
    def _no_rule_code(self, monkeypatch):
        def refuse(rule):
            raise AssertionError("0003 called AffinityRule.get_target_model()")

        monkeypatch.setattr(AffinityRule, "get_target_model", refuse)

    def test_imports_django_only(self):
        tree = ast.parse(inspect.getsource(migration_0003))
        modules = {
            node.module if isinstance(node, ast.ImportFrom) else alias.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        assert modules
        assert all(name.split(".")[0] == "django" for name in modules), modules

    def test_symmetric_self_rules_found(self):
        found = migration_0003._symmetric_self_rules()

        assert ("tests", "affinitytranslation", "translation") in found
        assert ("tests", "affinityrelay", "relay") not in found

    @pytest.mark.django_db(transaction=True)
    def test_mirrored_rows_removed(self):
        for a, b in [(1, 2), (2, 1), (3, 1)]:
            _row(AffinityTranslation, a, b, "translation")

        migration_0003.remove_mirrored_rows(apps, _EDITOR)

        assert _stored("translation") == [(1, 2, "v"), (1, 3, "v")]
