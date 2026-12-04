# =============================================================================
# tests/test_affinity_transitivity_integration.py — Parity tests: DD-018
# closure engine and invalidation on PostgreSQL and MariaDB.
#
# The cases live in tests/test_affinity_transitivity.py (SQLite); each class
# here replays one of them on the integration engine. The closure engine and
# its invalidation introduce no backend-specific DDL or query dispatch — the
# self-join is plain Python over ContentType/object_id tuples, and
# Affinity.is_derived is an ordinary BooleanField (#89) — so, exactly like
# #74's parity suite for direct Affinity rows, this exists to confirm that
# observation empirically rather than leave it merely asserted in a comment.
#
# The base module is imported as a module, not its classes by name: pytest
# collects every Test* name of a module, so importing the base classes here
# would run them a second time.
#
# clade.E003 (TestAffinityE003 in test_affinity.py) is deliberately NOT
# mirrored here, for the same reason clade.E001/E002 aren't mirrored in
# test_affinity_integration.py — django.core.checks validates
# Meta.affinity_rules in pure Python, no database access involved.
#
# Run with:
#   tox -e integration              (local — settings_integration_local.py)
#   tox -e integration-ci           (CI    — settings_integration.py + env var)
#   tox -e integration-mariadb-ci   (CI only — MariaDB, DD-019: runs unmodified)
#
# Marker: @pytest.mark.integration
# Requires: PostgreSQL >= 14, clade_test database (ltree not required by
# Affinity itself, but already enabled for the tree/kinship parity suite).
#
# Refs: DD-018 (#88), #92, #93, #97, #118
# =============================================================================

import pytest

from tests import test_affinity_transitivity as base


@pytest.mark.integration
class TestClosureOnEngine(base.TestClosure):
    """The closure cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestInvalidationOnEngine(base.TestInvalidation):
    """The invalidation cases on PostgreSQL and MariaDB."""
