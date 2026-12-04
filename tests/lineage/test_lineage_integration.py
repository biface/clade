# =============================================================================
# tests/lineage/test_lineage_integration.py — #116 on the real engines.
#
# - The renamed path field (RenamedPathNode) and the path-length guard
#   (ShortPathNode) behave on PostgreSQL and MariaDB as on SQLite. On
#   PostgreSQL the guard refuses a path that ltree itself would store.
# - The AlterField generated when max_length changes on an existing model,
#   collected (never executed) on each engine: expected no SQL on PostgreSQL
#   (the column type stays ``ltree``), a table rebuild on SQLite, a MODIFY on
#   MariaDB. The SQLite case runs in the standard suite.
# - MariaDB's index on a path longer than 768 utf8mb4 characters: the index
#   becomes a 768-character prefix index (3,072 bytes) without error. To be
#   confirmed on mariadb:11.4 by the CI job.
#
# Run with:
#   tox -e integration              (local — PostgreSQL)
#   tox -e integration-mariadb-ci   (CI only — MariaDB, DD-019)
#
# Refs: DD-015 (#51), DD-019 (#100), DD-020 (#107), #116
# =============================================================================

import pytest
from django.db import connection, models, transaction
from django.test.utils import isolate_apps

from clade.fields import LtreeField, PathLengthError, lineage
from tests.lineage.models import RenamedPathNode, ShortPathNode

requires_mysql_family = pytest.mark.skipif(
    connection.vendor != "mysql",
    reason="MariaDB-specific check — runs only in the CI-only MariaDB job (DD-019)",
)
requires_sqlite = pytest.mark.skipif(
    connection.vendor != "sqlite", reason="SQLite case of the AlterField check"
)


def _trail(*nodes) -> str:
    return ".".join(str(n.pk) for n in nodes)


def _alter_length_sql(new_length: int) -> list[str]:
    """SQL Django would run to change ShortPathNode.path's max_length."""
    old_field = ShortPathNode._meta.get_field("path")
    new_field = lineage(max_length=new_length)
    new_field.set_attributes_from_name("path")
    new_field.model = ShortPathNode
    with connection.schema_editor(collect_sql=True) as editor:
        editor.alter_field(ShortPathNode, old_field, new_field)
    return [str(sql) for sql in editor.collected_sql]


# ---------------------------------------------------------------------------
# Renamed path field and guard on the real engines
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.django_db
class TestRenamedPathOnEngine:
    def test_create_reparent_adopt_and_read(self):
        a = RenamedPathNode.objects.create(name="A")
        b = RenamedPathNode.objects.create(name="B", parent=a)
        c = RenamedPathNode.objects.create(name="C", parent=a)
        RenamedPathNode.objects.create(name="E", parent=a)
        d = RenamedPathNode.objects.create(name="D", parent=b)
        g = RenamedPathNode.objects.create(name="G", parent=d)

        b.parent = c
        b.save()
        g.refresh_from_db()
        assert g.trail == _trail(a, c, b, d, g)
        assert {n.name for n in g.ancestors()} == {"A", "C", "B", "D"}
        assert {n.name for n in c.descendants()} == {"B", "D", "G"}

        b.delete()  # ADOPT: D goes under C
        d.refresh_from_db()
        g.refresh_from_db()
        assert d.parent_id == c.pk
        assert g.trail == _trail(a, c, d, g)
        assert {n.name for n in d.piblings()} == {"E"}


@pytest.mark.integration
@pytest.mark.django_db
class TestGuardOnEngine:
    def test_over_limit_is_refused(self):
        parent = None
        for pk in (1001, 1002, 1003):
            parent = ShortPathNode.objects.create(pk=pk, name=str(pk), parent=parent)
        with pytest.raises(PathLengthError):
            with transaction.atomic():
                ShortPathNode.objects.create(pk=1004, name="1004", parent=parent)
        assert not ShortPathNode.objects.filter(pk=1004).exists()


# ---------------------------------------------------------------------------
# AlterField when max_length changes
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestAlterLength:
    @requires_sqlite
    def test_sqlite_rebuilds_the_table(self):
        statements = _alter_length_sql(32)
        assert any('CREATE TABLE "new__' in s for s in statements)

    @pytest.mark.integration
    def test_engine_statement(self):
        statements = _alter_length_sql(32)
        if connection.vendor == "postgresql":
            assert statements == []
        elif connection.vendor == "mysql":
            assert any("MODIFY" in s and "varchar(32)" in s for s in statements)
        else:  # pragma: no cover — integration runs on PostgreSQL and MariaDB
            pytest.fail(f"unexpected engine {connection.vendor}")


# ---------------------------------------------------------------------------
# MariaDB: index on a long path
# ---------------------------------------------------------------------------


@pytest.mark.integration
@requires_mysql_family
@pytest.mark.django_db(transaction=True)
class TestLongPathIndexMariaDB:
    @isolate_apps("tests")
    def test_index_becomes_a_prefix_index(self):
        class LongPathProbe(models.Model):
            path = LtreeField(max_length=1024, db_index=True)

            class Meta:
                app_label = "tests"

        with connection.schema_editor() as editor:
            editor.create_model(LongPathProbe)
        try:
            table = LongPathProbe._meta.db_table
            with connection.cursor() as cursor:
                cursor.execute(f"SHOW INDEX FROM `{table}` WHERE Column_name = 'path'")
                columns = [col[0] for col in cursor.description]
                rows = [dict(zip(columns, row)) for row in cursor.fetchall()]
            assert len(rows) == 1
            assert rows[0]["Sub_part"] == 768

            long_path = ".".join(str(n) for n in range(1, 250))
            assert len(long_path) > 768
            LongPathProbe.objects.create(path=long_path)
            assert (
                LongPathProbe.objects.filter(path__startswith=long_path[:800]).count()
                == 1
            )
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(LongPathProbe)
