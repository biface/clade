# =============================================================================
# tests/lineage/test_length_guard.py — The path-length guard (#116).
#
# clade refuses a computed path longer than the path field's max_length with
# PathLengthError, instead of leaving it to the engine (SQLite stores it,
# MariaDB strict refuses it, MariaDB non-strict truncates it, PostgreSQL's
# ltree ignores max_length). The refusal happens before any path is written,
# and CladeNode.save() runs inside transaction.atomic(savepoint=False), so the
# INSERT or UPDATE of the node is rolled back with it: no node is left with
# an empty or stale path.
#
# ShortPathNode has max_length=16. Keys are explicit (4 or 5 digits) so that
# lengths are exact on every engine: with 4-digit keys the depth capacity is
# (16 + 1) / (4 + 1) = 3 levels.
#
# Since #113 a reparent rewrites the subtree in one UPDATE and checks only
# its longest descendant path, read in one query when the path grows; the
# reparent cases also run on PostgreSQL and MariaDB.
#
# Refs: DD-013 (#40), DD-020 (#107), #113, #116
# =============================================================================

import pytest
from django.db import DataError, transaction

from clade.fields import PathLengthError
from tests.lineage.models import ShortPathNode


def _chain(*pks, parent=None):
    """Create a chain of ShortPathNode with the given primary keys."""
    nodes = []
    for pk in pks:
        parent = ShortPathNode.objects.create(pk=pk, name=str(pk), parent=parent)
        nodes.append(parent)
    return nodes


@pytest.mark.django_db
class TestGuardOnCreate:
    def test_depth_capacity_matches_the_table(self):
        a, b, c = _chain(1001, 1002, 1003)
        assert c.path == "1001.1002.1003"

    def test_exact_limit_is_accepted(self):
        a, b, c = _chain(10001, 10002, 1234)
        c.refresh_from_db()
        assert c.path == "10001.10002.1234"
        assert len(c.path) == 16

    def test_over_limit_is_refused(self):
        a, b, c = _chain(1001, 1002, 1003)
        with transaction.atomic():
            with pytest.raises(PathLengthError):
                ShortPathNode.objects.create(pk=1004, name="1004", parent=c)

    def test_error_is_a_data_error(self):
        assert issubclass(PathLengthError, DataError)

    def test_error_describes_the_path(self):
        a, b, c = _chain(1001, 1002, 1003)
        with transaction.atomic():
            with pytest.raises(PathLengthError) as info:
                ShortPathNode.objects.create(pk=1004, name="1004", parent=c)
        error = info.value
        assert error.model is ShortPathNode
        assert error.path == "1001.1002.1003.1004"
        assert error.max_length == 16
        assert error.field_name == "path"
        message = str(error)
        assert "tests.ShortPathNode" in message
        assert "depth 4" in message
        assert "19 characters" in message
        assert "max_length=16" in message
        assert "lineage(max_length=" in message

    def test_refused_node_is_rolled_back(self):
        a, b, c = _chain(1001, 1002, 1003)
        with pytest.raises(PathLengthError):
            with transaction.atomic():
                ShortPathNode.objects.create(pk=1004, name="1004", parent=c)
        assert not ShortPathNode.objects.filter(pk=1004).exists()
        assert ShortPathNode.objects.count() == 3


@pytest.mark.django_db
class TestGuardOnReparent:
    def test_node_over_limit_is_refused(self):
        a, b, c = _chain(1001, 1002, 1003)
        (x,) = _chain(2001)
        x.parent = c
        with pytest.raises(PathLengthError):
            with transaction.atomic():
                x.save()
        x.refresh_from_db()
        assert x.parent_id is None
        assert x.path == "2001"

    def test_descendant_over_limit_is_refused(self):
        """The moved node fits; its child would not."""
        a, b, c = _chain(1001, 1002, 1003)
        x1, x2 = _chain(2001, 2002)
        b.parent = x2
        with pytest.raises(PathLengthError) as info:
            with transaction.atomic():
                b.save()
        assert info.value.path == "2001.2002.1002.1003"
        b.refresh_from_db()
        c.refresh_from_db()
        assert b.parent_id == a.pk
        assert b.path == "1001.1002"
        assert c.path == "1001.1002.1003"

    def test_shorter_move_is_accepted(self):
        a, b, c = _chain(1001, 1002, 1003)
        (x,) = _chain(9)
        b.parent = x
        b.save()
        c.refresh_from_db()
        assert c.path == "9.1002.1003"

    def test_error_names_the_longest_descendant(self):
        """1003 comes first in path order, 99999 has the longest path."""
        a, b = _chain(1001, 1002)
        ShortPathNode.objects.create(pk=1003, name="1003", parent=b)
        ShortPathNode.objects.create(pk=99999, name="99999", parent=b)
        x1, x2 = _chain(2001, 2002)
        b.parent = x2
        with pytest.raises(PathLengthError) as info:
            with transaction.atomic():
                b.save()
        assert info.value.pk == 99999
        assert info.value.path == "2001.2002.1002.99999"


@pytest.mark.integration
class TestGuardOnReparentOnEngine(TestGuardOnReparent):
    """The same cases on PostgreSQL and MariaDB (#113)."""


@pytest.mark.django_db(transaction=True)
class TestGuardInAutocommit:
    """Outside any transaction, a refused save leaves nothing behind."""

    def test_refused_create_leaves_no_row(self):
        a, b, c = _chain(1001, 1002, 1003)
        with pytest.raises(PathLengthError):
            ShortPathNode.objects.create(pk=1004, name="1004", parent=c)
        assert not ShortPathNode.objects.filter(pk=1004).exists()

    def test_refused_reparent_leaves_the_tree_unchanged(self):
        a, b, c = _chain(1001, 1002, 1003)
        x1, x2 = _chain(2001, 2002)
        b.parent = x2
        with pytest.raises(PathLengthError):
            b.save()
        b.refresh_from_db()
        c.refresh_from_db()
        assert b.parent_id == a.pk
        assert c.path == "1001.1002.1003"
