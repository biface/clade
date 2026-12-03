# =============================================================================
# tests/test_gist_index.py — AddPathGistIndex, the opt-in GiST index (#117).
#
# The operation is applied the way a migration applies it: through a schema
# editor, on a ProjectState built from the app registry. On every backend it
# leaves the migration state untouched; off PostgreSQL it emits no SQL. On
# PostgreSQL the index exists, is dropped on reverse, and serves the ltree
# operators of ancestors_of() (@>) and descendants_of() (<@), which the B-tree
# operator class of ltree cannot serve.
#
# The tests run with transaction=True: SQLite's schema editor refuses to open
# inside a transaction, and CREATE INDEX CONCURRENTLY must run outside one.
# The PostgreSQL cases run through the subclass marked ``integration``.
#
# Refs: DD-015 (#51), DD-020 (#107), #116, #117
# =============================================================================

from contextlib import contextmanager

import pytest
from django.apps import apps
from django.db import NotSupportedError, connection, transaction
from django.db.migrations.state import ProjectState
from django.db.migrations.writer import OperationWriter

from clade.fields import AddPathGistIndex
from tests.lineage.models import RenamedPathNode
from tests.models import SimpleNode

pytestmark = pytest.mark.django_db(transaction=True)

requires_postgresql = pytest.mark.skipif(
    connection.vendor != "postgresql", reason="GiST index: PostgreSQL only"
)
off_postgresql = pytest.mark.skipif(
    connection.vendor == "postgresql", reason="no-op checked off PostgreSQL"
)


def _run(op, *, backwards=False, collect=False, atomic=True):
    """Apply *op* as a migration does; return the SQL it collected."""
    state = ProjectState.from_apps(apps)
    with connection.schema_editor(collect_sql=collect, atomic=atomic) as editor:
        method = op.database_backwards if backwards else op.database_forwards
        method("tests", editor, state, state)
    return editor.collected_sql if collect else None


@contextmanager
def _applied(op, *, atomic=True):
    """Apply *op*, then reverse it whatever happens.

    transaction=True empties the tables after each test but leaves the
    indexes: an index left behind would break the next test.
    """
    _run(op, atomic=atomic)
    try:
        yield
    finally:
        _run(op, backwards=True, atomic=atomic)


def _gist_indexes(model):
    """(name, definition) of the GiST indexes on *model*'s table."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT indexname, indexdef FROM pg_indexes "
            "WHERE tablename = %s AND indexdef LIKE %s",
            [model._meta.db_table, "%USING gist%"],
        )
        return cursor.fetchall()


def _plan(queryset):
    """The plan of *queryset* with sequential scans disabled.

    A small table is always read sequentially; disabling that choice for
    the statement shows which index can serve the filter at all.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
        return queryset.explain()


class TestAddPathGistIndex:
    def test_state_is_unchanged(self):
        """No index in the state: makemigrations never proposes RemoveIndex."""
        state = ProjectState.from_apps(apps)
        before = state.clone()
        AddPathGistIndex(model_name="simplenode").state_forwards("tests", state)
        assert state == before
        assert state.models["tests", "simplenode"].options.get("indexes", []) == []

    def test_deconstruct_round_trip(self):
        op = AddPathGistIndex(
            model_name="simplenode", name="node_gist", concurrently=True
        )
        name, args, kwargs = op.deconstruct()
        assert name == "AddPathGistIndex"
        assert args == []
        assert kwargs == {
            "model_name": "simplenode",
            "name": "node_gist",
            "concurrently": True,
        }
        assert AddPathGistIndex(*args, **kwargs).deconstruct() == (name, args, kwargs)

    def test_deconstruct_omits_defaults(self):
        _, _, kwargs = AddPathGistIndex(model_name="simplenode").deconstruct()
        assert kwargs == {"model_name": "simplenode"}

    def test_written_into_a_migration(self):
        """Django's migration writer imports it from clade.fields."""
        op = AddPathGistIndex(model_name="simplenode", concurrently=True)
        text, imports = OperationWriter(op, indentation=0).serialize()
        assert text.startswith("clade.fields.AddPathGistIndex(")
        assert "import clade.fields" in imports

    def test_describe(self):
        op = AddPathGistIndex(model_name="simplenode")
        assert "GiST" in op.describe() and "simplenode" in op.describe()

    @off_postgresql
    @pytest.mark.parametrize("concurrently", [False, True])
    def test_no_sql_off_postgresql(self, concurrently):
        op = AddPathGistIndex(model_name="simplenode", concurrently=concurrently)
        assert _run(op, collect=True) == []
        assert _run(op, backwards=True, collect=True) == []

    @requires_postgresql
    def test_index_created_then_dropped(self):
        with _applied(AddPathGistIndex(model_name="simplenode")):
            indexes = _gist_indexes(SimpleNode)
            assert len(indexes) == 1
            name, definition = indexes[0]
            assert name.endswith("_gist") and len(name) <= 30
            assert definition.endswith("USING gist (path)")
        assert _gist_indexes(SimpleNode) == []

    @requires_postgresql
    def test_explicit_name(self):
        op = AddPathGistIndex(model_name="simplenode", name="simplenode_path_gist")
        with _applied(op):
            names = [name for name, _ in _gist_indexes(SimpleNode)]
            assert names == ["simplenode_path_gist"]
        assert _gist_indexes(SimpleNode) == []

    @requires_postgresql
    def test_renamed_path_field_is_followed(self):
        with _applied(AddPathGistIndex(model_name="renamedpathnode")):
            ((_, definition),) = _gist_indexes(RenamedPathNode)
            assert definition.endswith("USING gist (trail)")

    @requires_postgresql
    def test_serves_ancestors_and_descendants(self):
        root = SimpleNode.objects.create(name="root")
        mid = SimpleNode.objects.create(name="mid", parent=root)
        leaf = SimpleNode.objects.create(name="leaf", parent=mid)
        with _applied(AddPathGistIndex(model_name="simplenode")):
            ((name, _),) = _gist_indexes(SimpleNode)
            assert name in _plan(SimpleNode.objects.ancestors_of(leaf))
            assert name in _plan(SimpleNode.objects.descendants_of(root))

    @requires_postgresql
    def test_concurrently_refused_inside_a_transaction(self):
        op = AddPathGistIndex(model_name="simplenode", concurrently=True)
        with pytest.raises(NotSupportedError, match="atomic = False"):
            _run(op)
        assert _gist_indexes(SimpleNode) == []

    @requires_postgresql
    def test_concurrently_outside_a_transaction(self):
        op = AddPathGistIndex(model_name="simplenode", concurrently=True)
        with _applied(op, atomic=False):
            assert len(_gist_indexes(SimpleNode)) == 1
        assert _gist_indexes(SimpleNode) == []


@pytest.mark.integration
class TestAddPathGistIndexOnEngine(TestAddPathGistIndex):
    """The same cases on PostgreSQL (index) and MariaDB (no-op)."""
