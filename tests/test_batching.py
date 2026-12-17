# =============================================================================
# tests/test_batching.py — Bulk writes and large IN lists sized by the
# backend's own limits (#128).
#
# Three kinds of statement used to grow with the data with no bound clade
# controls:
#
#   - Affinity bulk_create calls without batch_size: Django splits them by
#     connection.ops.bulk_batch_size(), which bounds SQLite only. On MariaDB
#     a large group became one INSERT larger than max_allowed_packet
#     (errors 1153/2006).
#   - The parents of the deleted nodes, read by ADOPT with pk__in over the
#     whole deleted batch.
#   - affinities_of_grouped() returning Model.objects.filter(pk__in=<every
#     partner key>), a literal list as long as the group.
#
# The sizes come from the backend: Django's own limits on SQLite, the
# server's max_allowed_packet on MariaDB, no limit on PostgreSQL. A
# bulk_update() also stops at UPDATE_BATCH_LIMIT rows, which bounds the cost
# of Django's CASE (rows x branches) where no backend limit applies (#122).
#
# The SQLite failures are reproduced on the real engine: the connection's
# variable limit is lowered to the value Django assumes (999) with
# sqlite3.Connection.setlimit() (Python 3.11+), which is what a SQLite
# built with the compile-time default enforces. The MariaDB failure is
# reproduced with a group sized from the server's max_allowed_packet.
#
# Django 6.1 sizes a single-field SQLite batch at the whole variable limit
# (5.2 used 500): an IN list may then fill the limit, and a statement that
# carries other variables besides the list needs in_chunks(reserved=...)
# to stay within it (#135).
#
# Refs: DD-005 (#5), DD-014 (#41), DD-019 (#100), DD-020 (#107), #110, #114,
#       #122, #128, #135
# =============================================================================

import contextlib
import math
import sqlite3
import sys

import pytest
from django.db import connection

from clade._batching import (
    UPDATE_BATCH_LIMIT,
    in_chunks,
    insert_batch_size,
    max_allowed_packet,
    row_size_bound,
    update_batch_size,
)
from clade.affinity import Affinity, affinities_of, affinities_of_grouped
from clade.fields import get_path_field
from tests.models import AdoptNode, AffinityDepartment, AffinityProject, SimpleNode

requires_sqlite = pytest.mark.skipif(
    connection.vendor != "sqlite", reason="SQLite variable-limit case"
)
requires_setlimit = pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="sqlite3.Connection.setlimit() needs Python 3.11",
)
requires_mysql_family = pytest.mark.skipif(
    connection.vendor != "mysql",
    reason="MariaDB-specific check — runs only in the CI-only MariaDB job (DD-019)",
)

DJANGO_SQLITE_VARIABLES = 999


def _insert_fields():
    return [f for f in Affinity._meta.concrete_fields if not f.primary_key]


@contextlib.contextmanager
def sqlite_variable_limit(limit: int):
    """Lower the live SQLite connection's variable limit, then restore it."""
    connection.ensure_connection()
    raw = connection.connection
    category = sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER  # type: ignore[attr-defined]
    previous = raw.setlimit(category, limit)  # type: ignore[attr-defined]
    try:
        yield
    finally:
        raw.setlimit(category, previous)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Sizes read from the backend
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestInsertBatchSize:
    def test_never_below_one(self):
        assert insert_batch_size(Affinity, [None]) >= 1

    @requires_sqlite
    def test_sqlite_follows_django(self):
        objs = [None] * 10_000
        expected = connection.ops.bulk_batch_size(_insert_fields(), objs)
        assert insert_batch_size(Affinity, objs) == expected

    @pytest.mark.integration
    def test_engine_value(self):
        objs = [None] * 1_000_000
        size = insert_batch_size(Affinity, objs)
        if connection.vendor == "postgresql":
            assert size == len(objs)
        elif connection.vendor == "mysql":
            packet = max_allowed_packet()
            assert packet is not None
            assert size * row_size_bound(_insert_fields()) < packet
            assert size < len(objs)
        else:  # pragma: no cover — integration runs on PostgreSQL and MariaDB
            pytest.fail(f"unexpected engine {connection.vendor}")


@pytest.mark.django_db
class TestUpdateBatchSize:
    def _size(self, objs):
        return update_batch_size(SimpleNode, [get_path_field(SimpleNode)], objs)

    def test_never_below_one_nor_above_the_limit(self):
        assert 1 <= self._size([None]) <= UPDATE_BATCH_LIMIT
        assert self._size([None] * 1_000_000) <= UPDATE_BATCH_LIMIT

    @requires_sqlite
    def test_sqlite_follows_django_below_the_limit(self):
        objs = [None] * 1_000_000
        pk = SimpleNode._meta.pk
        django = connection.ops.bulk_batch_size(
            [pk, pk, get_path_field(SimpleNode)], objs
        )
        assert self._size(objs) == min(django, UPDATE_BATCH_LIMIT)

    @pytest.mark.integration
    def test_engine_value(self):
        """PostgreSQL sets no limit: the CASE bound applies. MariaDB's
        packet carries far more than the bound."""
        assert self._size([None] * 1_000_000) == UPDATE_BATCH_LIMIT


@pytest.mark.django_db
class TestInChunks:
    def test_empty_list_gives_no_chunk(self):
        assert list(in_chunks([])) == []

    def test_chunks_cover_the_values_in_order(self):
        values = list(range(2_345))
        chunks = list(in_chunks(values))
        assert [v for chunk in chunks for v in chunk] == values
        assert all(chunks)

    @requires_sqlite
    def test_sqlite_follows_django_single_field_batch(self):
        """Chunks never exceed Django's single-field batch (#135).

        A bound, not an equality: Django 5.2 sizes the batch at 500, below
        the variable limit, and Django 6.1 at the whole limit, which
        in_chunks() may then lower for the statement's other variables.
        """
        values = list(range(1_200))
        batch = connection.ops.bulk_batch_size(["pk"], values)
        chunks = list(in_chunks(values))
        size = len(chunks[0])
        assert size <= batch
        assert all(len(c) == size for c in chunks[:-1])
        assert len(chunks) == math.ceil(len(values) / size)

    @requires_sqlite
    @requires_setlimit
    def test_sqlite_leaves_room_for_reserved_variables(self):
        """The other variables of the statement count against the limit.

        ADOPT's field update sends ``SET parent_id = %s WHERE parent_id IN
        (...)``: one variable besides the list (#135).
        """
        values = list(range(2 * DJANGO_SQLITE_VARIABLES))
        with sqlite_variable_limit(DJANGO_SQLITE_VARIABLES):
            chunks = list(in_chunks(values, reserved=1))
        assert max(len(c) for c in chunks) <= DJANGO_SQLITE_VARIABLES - 1
        assert [v for chunk in chunks for v in chunk] == values

    @pytest.mark.integration
    def test_postgresql_single_chunk(self):
        if connection.vendor != "postgresql":
            pytest.skip("PostgreSQL case")
        values = list(range(100_000))
        assert len(list(in_chunks(values))) == 1


@pytest.mark.django_db
class TestMaxAllowedPacket:
    def test_none_outside_mysql_family(self):
        if connection.vendor == "mysql":
            pytest.skip("not applicable on MariaDB")
        assert max_allowed_packet() is None

    @pytest.mark.integration
    @requires_mysql_family
    def test_read_from_the_server_once(self, django_assert_num_queries):
        with connection.cursor() as cursor:
            cursor.execute("SELECT @@max_allowed_packet")
            (server_value,) = cursor.fetchone()
        assert max_allowed_packet() == int(server_value)
        with django_assert_num_queries(0):
            assert max_allowed_packet() == int(server_value)


class TestRowSizeBound:
    def test_affinity_row_bound_covers_its_widest_row(self):
        """Every CharField counted at max_length, 4 bytes per character,
        doubled for escaping; integers at 20 characters."""
        bound = row_size_bound(_insert_fields())
        channel = Affinity._meta.get_field("channel").max_length
        value = Affinity._meta.get_field("value").max_length
        assert bound >= 2 * 4 * (channel + value) + 4 * 20


# ---------------------------------------------------------------------------
# SQLite: lists past the variable limit
# ---------------------------------------------------------------------------


@pytest.mark.scale
@requires_sqlite
@requires_setlimit
@pytest.mark.django_db
class TestSQLiteVariableLimit:
    def test_adopt_delete_of_more_nodes_than_the_limit(self):
        """ADOPT reads the parents of the whole deleted batch.

        Django calls ADOPT once per batch of deleted nodes here: every call
        extends the same rewrite plan, executed once (#114)."""
        root = AdoptNode.objects.create(name="root")
        middles = []
        for i in range(DJANGO_SQLITE_VARIABLES + 201):
            middle = AdoptNode.objects.create(name=f"m{i}", parent=root)
            AdoptNode.objects.create(name=f"c{i}", parent=middle)
            middles.append(middle.pk)

        with sqlite_variable_limit(DJANGO_SQLITE_VARIABLES):
            AdoptNode.objects.filter(parent=root).delete()

        children = AdoptNode.objects.filter(name__startswith="c")
        assert children.count() == len(middles)
        assert set(children.values_list("parent_id", flat=True)) == {root.pk}
        assert all(
            path == f"{root.path}.{pk}"
            for pk, path in children.values_list("pk", "path")
        )

    def test_grouped_read_over_more_partners_than_the_limit(self):
        partners = DJANGO_SQLITE_VARIABLES + 201
        AffinityProject.objects.bulk_create(
            AffinityProject(title=f"p{i}", cost_center="north") for i in range(partners)
        )
        department = AffinityDepartment.objects.create(name="d", region="north")
        assert Affinity.objects.filter(channel="geo").count() == partners

        with sqlite_variable_limit(DJANGO_SQLITE_VARIABLES):
            grouped = affinities_of_grouped(department, channel="geo")
            assert grouped[AffinityProject].count() == partners
            assert len(list(affinities_of(department, channel="geo"))) == partners


# ---------------------------------------------------------------------------
# MariaDB: a group larger than one packet
# ---------------------------------------------------------------------------


@pytest.mark.scale
@pytest.mark.integration
@requires_mysql_family
@pytest.mark.django_db
class TestMariaDBPacket:
    def test_group_larger_than_one_packet(self):
        """One source matching more targets than one INSERT can carry.

        Each row's literal holds at least the value, the channel, four
        one-digit keys, the boolean and their separators, so the number of
        targets below makes a single INSERT larger than the packet.
        """
        packet = max_allowed_packet()
        assert packet is not None
        value = "v" * AffinityProject._meta.get_field("cost_center").max_length
        row_lower_bound = len(value) + len("geo") + 4 + 1 + 6 + 2 + 4
        targets = packet // row_lower_bound + 1

        AffinityProject.objects.bulk_create(
            (AffinityProject(title="p", cost_center=value) for _ in range(targets)),
            batch_size=10_000,
        )
        AffinityDepartment.objects.create(name="d", region=value)

        assert Affinity.objects.filter(channel="geo").count() == targets
