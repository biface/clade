# =============================================================================
# tests/lineage/test_factories.py — lineage() and descent() (#116).
#
# The factories must return the fields CladeNode declared by hand in v0.7.0,
# argument for argument: a model that redefines nothing gets no migration.
# Two proofs: the deconstruction of each factory's default output against a
# frozen copy of the v0.7.0 declaration, and the migration autodetector run
# between a v0.7.0 state of SimpleNode and its current state.
#
# Refs: DD-012 (#39), DD-014 (#41), DD-015 (#51), DD-020 (#107), #116
# =============================================================================

import pytest
from django.db import models
from django.db.migrations.autodetector import MigrationAutodetector
from django.db.migrations.graph import MigrationGraph
from django.db.migrations.questioner import MigrationQuestioner
from django.db.migrations.state import ModelState, ProjectState
from django.db.migrations.writer import MigrationWriter

from clade.deletion import ADOPT
from clade.fields import LtreeField, descent, lineage
from clade.models import CladeNode
from tests.lineage.models import RenamedPathNode, ShortPathNode
from tests.models import SimpleNode

# ---------------------------------------------------------------------------
# The v0.7.0 declarations of CladeNode, copied verbatim. Never edit them:
# they are the reference the factories must reproduce.
# ---------------------------------------------------------------------------

_V070_HELP_TEXT = (
    "Dot-separated ancestor PK chain (e.g. '1.2.4'). "
    "Managed by the module — do not write directly."
)


def _v070_path(**overrides):
    kwargs = {
        "max_length": 255,
        "blank": True,
        "editable": False,
        "db_index": True,
        "verbose_name": "materialized path",
        "help_text": _V070_HELP_TEXT,
    }
    kwargs.update(overrides)
    return LtreeField(**kwargs)


def _v070_parent(to="self", **overrides):
    kwargs = {
        "null": True,
        "blank": True,
        "on_delete": models.CASCADE,
        "related_name": "children",
        "verbose_name": "parent",
    }
    kwargs.update(overrides)
    return models.ForeignKey(to, **kwargs)


def _changes(before_model_state, after_model_state) -> dict:
    """Run the migration autodetector between two states of one model.

    The ``tests`` app has no migrations: the questioner must accept an
    initial migration, otherwise the autodetector drops every change of
    the app and any comparison would pass.
    """
    before, after = ProjectState(), ProjectState()
    before.add_model(before_model_state)
    after.add_model(after_model_state)
    autodetector = MigrationAutodetector(
        before, after, MigrationQuestioner(defaults={"ask_initial": True})
    )
    return autodetector.changes(graph=MigrationGraph())


# ---------------------------------------------------------------------------
# lineage()
# ---------------------------------------------------------------------------


class TestLineage:
    def test_default_deconstructs_as_v070(self):
        assert lineage().deconstruct() == _v070_path().deconstruct()

    def test_max_length_is_the_only_difference(self):
        assert (
            lineage(max_length=1024).deconstruct()
            == _v070_path(max_length=1024).deconstruct()
        )

    def test_returns_an_ltree_field(self):
        assert isinstance(lineage(), LtreeField)

    def test_max_length_is_keyword_only(self):
        with pytest.raises(TypeError):
            lineage(300)  # type: ignore[misc]

    def test_each_call_returns_a_new_field(self):
        assert lineage() is not lineage()


# ---------------------------------------------------------------------------
# descent()
# ---------------------------------------------------------------------------


class TestDescent:
    def test_default_deconstructs_as_v070(self):
        assert descent().deconstruct() == _v070_parent().deconstruct()

    def test_on_delete_and_related_name_are_the_only_differences(self):
        assert (
            descent(on_delete=ADOPT, related_name="offspring").deconstruct()
            == _v070_parent(on_delete=ADOPT, related_name="offspring").deconstruct()
        )

    def test_arguments_are_keyword_only(self):
        with pytest.raises(TypeError):
            descent(ADOPT)  # type: ignore[misc]

    def test_adopt_serialises_for_migrations(self):
        source, imports = MigrationWriter.serialize(descent(on_delete=ADOPT))
        assert "clade.deletion.ADOPT" in source
        assert "import clade.deletion" in imports


# ---------------------------------------------------------------------------
# CladeNode and the fixture models
# ---------------------------------------------------------------------------


class TestCladeNodeFields:
    def test_abstract_base_declares_the_v070_fields(self):
        path = CladeNode._meta.get_field("path")
        parent = CladeNode._meta.get_field("parent")
        assert path.deconstruct()[1:] == _v070_path().deconstruct()[1:]
        assert parent.deconstruct()[1:] == _v070_parent().deconstruct()[1:]

    def test_default_model_needs_no_migration(self):
        """A v0.7.0 state of SimpleNode and its current state are equal."""
        current = ModelState.from_model(SimpleNode)
        v070 = current.clone()
        v070.fields["path"] = _v070_path()
        v070.fields["parent"] = _v070_parent(to="tests.simplenode")

        assert _changes(v070, current) == {}

    def test_length_override_is_a_field_change(self):
        """Changing the length of an existing model is an AlterField."""
        current = ModelState.from_model(ShortPathNode)
        v070 = current.clone()
        v070.fields["path"] = _v070_path()

        operations = _changes(v070, current)["tests"][0].operations
        assert [type(op).__name__ for op in operations] == ["AlterField"]
        assert operations[0].name == "path"
        assert operations[0].field.max_length == 16

    def test_short_path_node_overrides_the_length_only(self):
        field = ShortPathNode._meta.get_field("path")
        assert field.deconstruct()[1:] == _v070_path(max_length=16).deconstruct()[1:]

    def test_renamed_model_has_no_path_attribute_field(self):
        names = {f.name for f in RenamedPathNode._meta.get_fields()}
        assert "path" not in names
        assert "trail" in names

    def test_renamed_model_parent_uses_adopt(self):
        parent = RenamedPathNode._meta.get_field("parent")
        assert parent.remote_field.on_delete is ADOPT
        assert parent.remote_field.model is RenamedPathNode
