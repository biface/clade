# =============================================================================
# tests/test_affinity_index.py — the closure reads its (channel, value)
# group through an index (#118).
#
# The closure reads, wipes and lists the rows of one (channel, value) group;
# the two side indexes of DD-005 start with a content type, so before #118
# every one of these statements scanned the whole Affinity table, whatever
# the size of the group.
#
# The statements checked are the ones clade sends: they are captured with
# connection.execute_wrapper while the closure runs, then each SELECT and
# DELETE on the Affinity table is explained on the engine at hand.
#
# Since #121 the closure writes only the difference: a statement filtered on
# the group goes through the (channel, value) index; unjustified derived rows
# are deleted by primary key, which goes through the primary key. A group
# whose derived rows are all unjustified is cleared with one DELETE on the
# group, through the index.
#
# The table holds several channels and many values, so that a group is a
# small part of it and an index has a reason to be chosen:
#   SQLite       EXPLAIN QUERY PLAN names the index, no SCAN of the table.
#   PostgreSQL   sequential scans disabled for the statement (as for #117),
#                the plan names the index with an index condition.
#   MariaDB      EXPLAIN gives a ref or range access through the index.
#
# Refs: DD-005 (#5), DD-018 (#88), DD-020 (#107), #118, #121
# =============================================================================

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction

from clade.affinity import (
    Affinity,
    _reclose_channel_values,
    _recompute_shared_closure,
)
from tests.models import (
    AffinityChainA,
    AffinityChainB,
    AffinityDepartment,
    AffinityDepartmentAlt,
    AffinityProject,
)

INDEX = "clade_affin_channel_value_idx"
VALUES = 200


class StatementLog:
    """``connection.execute_wrapper`` keeping the SELECT and DELETE
    statements sent to the Affinity table, one per distinct SQL text."""

    def __init__(self) -> None:
        self.statements: dict[str, tuple] = {}

    def __call__(self, execute, sql, params, many, context):
        table = Affinity._meta.db_table
        verb = sql.lstrip().split(None, 1)[0].upper()
        if verb in ("SELECT", "DELETE") and table in sql and not many:
            self.statements.setdefault(sql, tuple(params or ()))
        return execute(sql, params, many, context)


def _populate():
    """Three channels x VALUES values, a few rows per group.

    Under "geo", each group has one AffinityProject (the consented pivot)
    matched by an AffinityDepartment and an AffinityDepartmentAlt, so the
    closure of a group derives one row. Object ids are synthetic: the
    closure reads rows, never the nodes they name.
    """
    ct = ContentType.objects.get_for_model
    dept, alt, proj = (
        ct(AffinityDepartment),
        ct(AffinityDepartmentAlt),
        ct(AffinityProject),
    )
    chain_a, chain_b = ct(AffinityChainA), ct(AffinityChainB)
    rows = []
    for i in range(VALUES):
        value = f"v-{i}"
        rows += [
            Affinity(
                content_type_a=dept,
                object_id_a=i,
                content_type_b=proj,
                object_id_b=i,
                channel="geo",
                value=value,
            ),
            Affinity(
                content_type_a=alt,
                object_id_a=i,
                content_type_b=proj,
                object_id_b=i,
                channel="geo",
                value=value,
            ),
            Affinity(
                content_type_a=dept,
                object_id_a=i,
                content_type_b=proj,
                object_id_b=i,
                channel="management",
                value=value,
            ),
            Affinity(
                content_type_a=chain_a,
                object_id_a=i,
                content_type_b=chain_b,
                object_id_b=i,
                channel="chain",
                value=value,
            ),
        ]
    Affinity.objects.bulk_create(rows, batch_size=500)


def _plan(sql, params) -> str:
    """The plan of one captured statement, as text, on the current engine."""
    with transaction.atomic(), connection.cursor() as cursor:
        if connection.vendor == "sqlite":
            cursor.execute(f"EXPLAIN QUERY PLAN {sql}", params)
            return "\n".join(str(row[-1]) for row in cursor.fetchall())
        if connection.vendor == "postgresql":
            cursor.execute("SET LOCAL enable_seqscan = off")
            cursor.execute(f"EXPLAIN {sql}", params)
            return "\n".join(row[0] for row in cursor.fetchall())
        cursor.execute(f"EXPLAIN {sql}", params)
        columns = [col[0] for col in cursor.description]
        return "\n".join(
            f"type={row['type']} key={row['key']}"
            for row in (dict(zip(columns, r)) for r in cursor.fetchall())
            if row["table"] == Affinity._meta.db_table
        )


def _by_key(sql) -> bool:
    """A statement filtered on primary keys, not on a group (#121)."""
    return "channel" not in sql.split("WHERE", 1)[-1]


def _assert_indexed(sql, plan):
    """The group's index, or the primary key for a statement by key."""
    table = Affinity._meta.db_table
    by_key = _by_key(sql)
    if connection.vendor == "sqlite":
        expected = "INTEGER PRIMARY KEY" if by_key else INDEX
    elif connection.vendor == "postgresql":
        expected = f"{table}_pkey" if by_key else INDEX
    else:
        expected = "key=PRIMARY" if by_key else f"key={INDEX}"
    assert expected in plan, f"{sql}\n{plan}"
    if connection.vendor == "sqlite":
        assert f"SCAN {table}" not in plan, f"{sql}\n{plan}"
    elif connection.vendor == "postgresql":
        assert "Index Cond" in plan, f"{sql}\n{plan}"
    else:
        assert "type=ref" in plan or "type=range" in plan, f"{sql}\n{plan}"


def _derived(dept_id, alt_id, value):
    """A derived "geo" row between a department and an alt department."""
    ct = ContentType.objects.get_for_model
    return Affinity.objects.create(
        content_type_a=ct(AffinityDepartment),
        object_id_a=dept_id,
        content_type_b=ct(AffinityDepartmentAlt),
        object_id_b=alt_id,
        channel="geo",
        value=value,
        is_derived=True,
    )


@pytest.mark.django_db
class TestClosureReadsItsGroupThroughTheIndex:
    def _check(self, action, stale=()):
        """Run *action* on the populated table, plus the derived rows
        *stale* (``(dept_id, alt_id, value)``); check every statement."""
        _populate()
        for row in stale:
            _derived(*row)
        log = StatementLog()
        with connection.execute_wrapper(log):
            action()
        self.statements = log.statements
        verbs = {sql.lstrip().split(None, 1)[0].upper() for sql in log.statements}
        assert verbs, "the closure sent no statement on the Affinity table"
        for sql, params in log.statements.items():
            _assert_indexed(sql, _plan(sql, params))
        return verbs

    def _deletes(self):
        return [
            sql for sql in self.statements if sql.lstrip().upper().startswith("DELETE")
        ]

    def test_reclose_one_group(self):
        """Read of the group, then its missing derived row (#93).

        v0.7.0 also wiped the group's derived rows first; nothing in it is
        unjustified, so no DELETE is sent since #121.
        """
        verbs = self._check(lambda: _reclose_channel_values({"geo": {"v-7"}}))
        assert verbs == {"SELECT"}

    def test_reclose_deletes_unjustified_rows_by_key(self):
        """One derived row justified, one stale: the stale one is deleted
        by primary key, the justified one stays (#121)."""
        verbs = self._check(
            lambda: _reclose_channel_values({"geo": {"v-7"}}),
            stale=[(7, 7, "v-7"), (7, 9999, "v-7")],
        )
        assert verbs == {"SELECT", "DELETE"}
        assert [_by_key(sql) for sql in self._deletes()] == [True]

    def test_reclose_clears_a_group_with_no_justified_row(self):
        """Every derived row stale: one DELETE on the group, through the
        index, then the missing row (#121)."""
        verbs = self._check(
            lambda: _reclose_channel_values({"geo": {"v-7"}}),
            stale=[(7, 9998, "v-7"), (7, 9999, "v-7")],
        )
        assert verbs == {"SELECT", "DELETE"}
        assert [_by_key(sql) for sql in self._deletes()] == [False]

    def test_close_every_value_of_a_channel(self):
        """List of the channel's values, then one read per group (#92)."""
        verbs = self._check(lambda: _recompute_shared_closure("geo"))
        assert verbs == {"SELECT"}


@pytest.mark.integration
class TestClosureReadsItsGroupThroughTheIndexOnEngine(
    TestClosureReadsItsGroupThroughTheIndex
):
    """The same statements, explained on PostgreSQL and MariaDB."""
