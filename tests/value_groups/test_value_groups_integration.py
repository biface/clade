# =============================================================================
# tests/value_groups/test_value_groups_integration.py — #143 on PostgreSQL
# and MariaDB.
#
# Replays TestTwoValueGroups of test_value_groups.py on the integration
# engine: clade_affinity_unique_pair is enforced by each engine, so the
# refusal of the second group is checked on each. clade.E006 is pure Python
# (django.core.checks) and is not replayed.
#
# The base module is imported as a module, not its classes by name: pytest
# collects every Test* name of a module.
#
# Run with:
#   tox -e integration              (local — settings_integration_local.py)
#   tox -e integration-ci           (CI    — settings_integration.py)
#   tox -e integration-mariadb-ci   (CI only — MariaDB, DT-019)
#
# Refs: DQ-011 (#32), #143
# =============================================================================

import pytest

from tests.value_groups import test_value_groups as base


@pytest.mark.integration
class TestTwoValueGroupsOnEngine(base.TestTwoValueGroups):
    """The value-group cases on PostgreSQL and MariaDB."""
