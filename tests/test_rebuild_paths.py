# =============================================================================
# tests/test_rebuild_paths.py — rebuild_paths() (#122).
#
# rebuild_paths(model) recomputes every path from the parent foreign keys:
# one read, paths computed in memory from the roots down, only the paths
# that differ written in batches. check=True computes the same report and
# writes nothing.
#
# Reference forest (SimpleNode), built through real saves:
#     A            E
#     ├── B        └── F
#     │   └── C
#     └── D
#
# Writes that bypass save() — QuerySet.update(), bulk_create() — break it;
# the rebuild must give back exactly the paths saves would have given.
# Nodes no root reaches (a parent cycle written by update(), a missing
# parent) and paths longer than max_length are refused before any write
# (note of #126 on #122). The renamed path field of #116 is followed.
#
# Refs: DD-013 (#40), DD-020 (#107), #116, #122, #126
# =============================================================================

import math

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from clade._batching import update_batch_size
from clade.fields import PathLengthError, get_path_field
from clade.rebuild import PathReport, rebuild_paths
from tests.lineage.models import RenamedPathNode, ShortPathNode
from tests.models import SimpleNode


def _paths(model=SimpleNode):
    name = get_path_field(model).name
    return dict(model.objects.values_list("pk", name))


def _forest(model=SimpleNode):
    a = model.objects.create(name="A")
    b = model.objects.create(name="B", parent=a)
    c = model.objects.create(name="C", parent=b)
    d = model.objects.create(name="D", parent=a)
    e = model.objects.create(name="E")
    f = model.objects.create(name="F", parent=e)
    return {node.name: node.pk for node in (a, b, c, d, e, f)}


def _write_statements(captured):
    return [
        q["sql"]
        for q in captured
        if q["sql"].lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE"))
    ]


@pytest.mark.django_db
class TestConsistentTable:
    def test_rebuild_writes_nothing(self, django_assert_num_queries):
        _forest()
        before = _paths()

        with django_assert_num_queries(1):
            report = rebuild_paths(SimpleNode)

        assert _paths() == before
        assert report == PathReport(
            model=SimpleNode,
            nodes=6,
            drifted=0,
            written=0,
            unreached=(),
            too_long=(),
            depth=3,
            headroom=report.headroom,
        )
        assert not report.drift

    def test_check_reports_nothing(self, django_assert_num_queries):
        _forest()
        with django_assert_num_queries(1):
            report = rebuild_paths(SimpleNode, check=True)
        assert not report.drift
        assert report.written == 0

    def test_empty_table(self):
        report = rebuild_paths(SimpleNode, check=True)
        assert (report.nodes, report.depth, report.headroom) == (0, 0, None)
        assert not report.drift

    def test_headroom_from_the_widest_key(self):
        """Levels left below the deepest node, every label as wide as the
        largest primary key: (max_length + 1) // (digits + 1) - depth."""
        keys = _forest()
        report = rebuild_paths(SimpleNode, check=True)
        digits = len(str(max(keys.values())))
        max_length = get_path_field(SimpleNode).max_length
        assert report.headroom == (max_length + 1) // (digits + 1) - 3


@pytest.mark.django_db
class TestRepair:
    def test_reparent_written_by_update(self):
        """B moved under E by update(): B and C drift; a check sees it and
        writes nothing, the rebuild gives the paths saves would give."""
        keys = _forest()
        SimpleNode.objects.filter(pk=keys["B"]).update(parent_id=keys["E"])
        broken = _paths()

        report = rebuild_paths(SimpleNode, check=True)
        assert (report.drifted, report.written) == (2, 0)
        assert report.drift
        assert _paths() == broken

        report = rebuild_paths(SimpleNode)
        assert (report.drifted, report.written) == (2, 2)
        e, b, c = keys["E"], keys["B"], keys["C"]
        assert _paths()[keys["B"]] == f"{e}.{b}"
        assert _paths()[keys["C"]] == f"{e}.{b}.{c}"
        assert not rebuild_paths(SimpleNode, check=True).drift

    def test_bulk_create_gives_the_paths_of_saves(self):
        """The same forest inserted by bulk_create() (no signal, empty
        paths), then rebuilt: the paths of the save-built forest."""
        _forest()
        saved = list(SimpleNode.objects.values_list("pk", "parent_id", "name", "path"))
        SimpleNode.objects.filter(parent__isnull=False).update(parent=None)
        SimpleNode.objects.all().delete()

        SimpleNode.objects.bulk_create(
            SimpleNode(pk=pk, name=name) for pk, _, name, _ in saved
        )
        for pk, parent_id, _, _ in saved:
            SimpleNode.objects.filter(pk=pk).update(parent_id=parent_id)
        assert set(_paths().values()) == {""}

        rebuild_paths(SimpleNode)

        assert set(
            SimpleNode.objects.values_list("pk", "parent_id", "name", "path")
        ) == (set(saved))

    def test_batch_size_lowers_the_statement_size(self, django_assert_num_queries):
        keys = _forest()
        SimpleNode.objects.update(path="")
        with django_assert_num_queries(1 + math.ceil(len(keys) / 2)):
            report = rebuild_paths(SimpleNode, batch_size=2)
        assert report.written == len(keys)

    def test_batch_size_never_raises_the_backend_size(self):
        """A batch_size larger than the backend's leaves the backend's."""
        keys = _forest()
        SimpleNode.objects.update(path="")
        objs = list(SimpleNode.objects.all())
        size = update_batch_size(SimpleNode, [get_path_field(SimpleNode)], objs)
        assert size >= 1
        report = rebuild_paths(SimpleNode, batch_size=10**9)
        assert report.written == len(keys)

    def test_no_signal_sent(self):
        """bulk_update() sends no post_save: only UPDATE statements."""
        _forest()
        SimpleNode.objects.update(path="")
        with CaptureQueriesContext(connection) as captured:
            rebuild_paths(SimpleNode)
        writes = _write_statements(captured.captured_queries)
        assert writes and all(
            sql.lstrip().upper().startswith("UPDATE") for sql in writes
        )


@pytest.mark.django_db
class TestRefusals:
    def test_parent_cycle_written_by_update(self):
        """A moved under C by update(): A, B, C form a cycle and D hangs
        below it. Nothing is written, not even the drift of F."""
        keys = _forest()
        SimpleNode.objects.filter(pk=keys["A"]).update(parent_id=keys["C"])
        SimpleNode.objects.filter(pk=keys["F"]).update(path="broken")
        expected = tuple(sorted(keys[name] for name in "ABCD"))

        report = rebuild_paths(SimpleNode, check=True)
        assert report.unreached == expected
        assert report.drift

        with pytest.raises(ValueError, match="not reached from a root") as error:
            rebuild_paths(SimpleNode)
        assert str(keys["A"]) in str(error.value)
        assert _paths()[keys["F"]] == "broken"

    @pytest.mark.skipif(
        connection.vendor == "mysql",
        reason="MariaDB checks foreign keys immediately (no dangling parent)",
    )
    def test_missing_parent(self):
        """A parent key that names no row: the node is not reached."""
        keys = _forest()
        SimpleNode.objects.filter(pk=keys["F"]).update(parent_id=999_999)
        try:
            report = rebuild_paths(SimpleNode, check=True)
            assert report.unreached == (keys["F"],)
            with pytest.raises(ValueError):
                rebuild_paths(SimpleNode)
        finally:
            # The constraint check at teardown would refuse the dangling key.
            SimpleNode.objects.filter(pk=keys["F"]).update(parent_id=keys["E"])

    def test_path_too_long(self):
        """ShortPathNode (max_length=16): a chain inserted by bulk_create()
        with seven-digit keys would get 23 characters at depth 3. Refused
        before any write; every node within the limit is reported fine."""
        keys = [1_000_001, 1_000_002, 1_000_003]
        ShortPathNode.objects.bulk_create(
            ShortPathNode(pk=pk, name=str(pk)) for pk in keys
        )
        for parent, child in zip(keys, keys[1:]):
            ShortPathNode.objects.filter(pk=child).update(parent_id=parent)

        report = rebuild_paths(ShortPathNode, check=True)
        assert report.too_long == (keys[2],)
        with pytest.raises(PathLengthError):
            rebuild_paths(ShortPathNode)
        assert set(_paths(ShortPathNode).values()) == {""}


@pytest.mark.django_db
class TestRenamedPathField:
    def test_rebuild_follows_the_renamed_field(self):
        """RenamedPathNode stores its path in ``trail`` (#116)."""
        keys = _forest(RenamedPathNode)
        saved = _paths(RenamedPathNode)
        RenamedPathNode.objects.update(trail="")

        report = rebuild_paths(RenamedPathNode)

        assert report.written == len(keys)
        assert _paths(RenamedPathNode) == saved


@pytest.mark.integration
class TestConsistentTableOnEngine(TestConsistentTable):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestRepairOnEngine(TestRepair):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestRefusalsOnEngine(TestRefusals):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestRenamedPathFieldOnEngine(TestRenamedPathField):
    """The same case on PostgreSQL and MariaDB."""
