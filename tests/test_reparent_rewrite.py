# =============================================================================
# tests/test_reparent_rewrite.py — Reparent in one UPDATE (#113).
#
# A reparent rewrites the moved node and its whole subtree in one UPDATE:
#
#   SET path = CASE WHEN pk = <node> THEN '<new>'
#                   ELSE <new> + <suffix after old> END
#   WHERE pk = <node> OR path descends_from '<old>'
#
# The suffix rewrite is clade.fields.ReplacePathPrefix: ltree || subpath()
# on PostgreSQL, Concat + Substr on SQLite and MariaDB. The cases below run
# on SQLite and, through the subclass marked ``integration``, on PostgreSQL
# and MariaDB (decided on #113: no reparent integration case existed).
#
# Reference tree (explicit keys, so that "1" and "10" sit side by side):
#     1                 10
#     ├── 2             └── 11
#     │   └── 3
#     │       └── 4
#     └── 5
#
# Refs: DD-013 (#40), DD-020 (#107), #110, #113, #125, #126
# =============================================================================

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from tests.models import SimpleNode

requires_postgresql = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="PostgreSQL SQL form"
)


@pytest.fixture
def keyed_tree(db):
    for pk, parent in ((1, None), (2, 1), (3, 2), (4, 3), (5, 1), (10, None), (11, 10)):
        SimpleNode.objects.create(pk=pk, name=str(pk), parent_id=parent)


def _paths() -> dict:
    return dict(SimpleNode.objects.values_list("pk", "path"))


def _move(pk: int, parent: int | None) -> None:
    node = SimpleNode.objects.get(pk=pk)
    node.parent_id = parent
    node.save()


def _updates(queries) -> list:
    return [q["sql"] for q in queries if q["sql"].upper().startswith("UPDATE")]


@pytest.mark.django_db
class TestRewrite:
    def test_subtree_moves_deeper(self, keyed_tree):
        _move(2, 11)
        paths = _paths()
        assert paths[2] == "10.11.2"
        assert paths[3] == "10.11.2.3"
        assert paths[4] == "10.11.2.3.4"

    def test_subtree_moves_up(self, keyed_tree):
        _move(3, 1)
        paths = _paths()
        assert paths[3] == "1.3"
        assert paths[4] == "1.3.4"

    def test_subtree_moves_to_root(self, keyed_tree):
        _move(2, None)
        paths = _paths()
        assert paths[2] == "2"
        assert paths[3] == "2.3"
        assert paths[4] == "2.3.4"

    def test_other_rows_untouched(self, keyed_tree):
        """Moving 1 leaves 10 and 11 alone, although "10" starts with "1"."""
        before = _paths()
        _move(1, 11)
        after = _paths()
        assert after[10] == before[10] == "10"
        assert after[11] == before[11] == "10.11"
        assert after[5] == "10.11.1.5"
        assert after[4] == "10.11.1.2.3.4"

    def test_in_memory_path_follows(self, keyed_tree):
        node = SimpleNode.objects.get(pk=2)
        node.parent_id = 11
        node.save()
        assert node.path == "10.11.2"

    def test_one_update_for_the_subtree(self, keyed_tree):
        """Django's UPDATE of the row, then one UPDATE for the paths."""
        node = SimpleNode.objects.get(pk=1)
        node.parent_id = 11
        with CaptureQueriesContext(connection) as ctx:
            node.save()
        assert len(_updates(ctx.captured_queries)) == 2

    def test_stale_instance_moved_to_root(self, keyed_tree):
        """No stored path is read for a move to the root: the node's own row
        still gets its exact path, whatever the in-memory path says."""
        stale = SimpleNode.objects.get(pk=3)
        _move(2, 11)  # 3 is now stored as 10.11.2.3; the instance says 1.2.3
        stale.parent_id = None
        stale.save()
        assert _paths()[3] == "3"
        assert stale.path == "3"


@pytest.mark.integration
class TestRewriteOnEngine(TestRewrite):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
@requires_postgresql
@pytest.mark.django_db
class TestPostgreSQLForm:
    def test_ltree_operators(self, keyed_tree):
        """ltree concatenation, subpath() and the <@ filter (GiST-ready, #117)."""
        node = SimpleNode.objects.get(pk=2)
        node.parent_id = 11
        with CaptureQueriesContext(connection) as ctx:
            node.save()
        (rewrite,) = [sql for sql in _updates(ctx.captured_queries) if "CASE" in sql]
        assert "subpath(" in rewrite
        assert "::ltree ||" in rewrite
        assert "<@" in rewrite
