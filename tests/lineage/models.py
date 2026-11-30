# =============================================================================
# tests/lineage/models.py — Fixture models for the path field factories (#116).
#
# Kept apart from tests/models.py: these models exist only for the field
# factories, the path-length guard and the renamed path field, and are used
# by the modules of this package alone. They join the ``tests`` app through
# ``Meta.app_label`` and are registered when this package is imported, i.e.
# at collection time, before pytest-django creates the test database.
#
# ShortPathNode    lineage(max_length=16): reaches the path-length guard at
#                  depth 3 with 4-digit keys, on every engine (PostgreSQL
#                  included, where ltree itself ignores max_length).
# RenamedPathNode  Path field renamed to ``trail`` (the inherited ``path`` is
#                  removed), ADOPT deletion through descent(), ordering on
#                  the renamed field.
#
# Refs: DD-020 (#107), #116
# =============================================================================

from django.db import models

from clade.deletion import ADOPT
from clade.fields import descent, lineage
from clade.models import CladeNode


class ShortPathNode(CladeNode):
    """Default parent, path length set to 16 characters."""

    name = models.CharField(max_length=64)
    path = lineage(max_length=16)

    class Meta(CladeNode.Meta):
        app_label = "tests"

    def __str__(self) -> str:
        return self.name


class RenamedPathNode(CladeNode):
    """Path field renamed to ``trail``; ADOPT deletion declared by descent()."""

    name = models.CharField(max_length=64)
    path = None  # type: ignore[assignment]
    trail = lineage()
    parent = descent(on_delete=ADOPT)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        ordering = ["trail"]

    def __str__(self) -> str:
        return self.name
