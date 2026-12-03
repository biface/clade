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
# DELETE on the Affinity table is explained on the engine at hand. A change
# to the closure's statements (#121) is checked the same way, without
# touching these tests.
#
# The table holds several channels and many values, so that a group is a
# small part of it and an index has a reason to be chosen:
#   SQLite       EXPLAIN QUERY PLAN names the index, no SCAN of the table.
#   PostgreSQL   sequential scans disabled for the statement (as for #117),
#                the plan names the index with an index condition.
#   MariaDB      EXPLAIN gives a ref or range access through the index.
#
# Refs: DD-005 (#5), DD-018 (#88), DD-020 (#107), #118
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


def _assert_indexed(sql, plan):
    table = Affinity._meta.db_table
    assert INDEX in plan, f"{sql}\n{plan}"
    if connection.vendor == "sqlite":
        assert f"SCAN {table}" not in plan, f"{sql}\n{plan}"
    elif connection.vendor == "postgresql":
        assert "Index Cond" in plan, f"{sql}\n{plan}"
    else:
        assert "type=ref" in plan or "type=range" in plan, f"{sql}\n{plan}"


@pytest.mark.django_db
class TestClosureReadsItsGroupThroughTheIndex:
    def _check(self, action):
        _populate()
        log = StatementLog()
        with connection.execute_wrapper(log):
            action()
        verbs = {sql.lstrip().split(None, 1)[0].upper() for sql in log.statements}
        assert verbs, "the closure sent no statement on the Affinity table"
        for sql, params in log.statements.items():
            _assert_indexed(sql, _plan(sql, params))
        return verbs

    def test_reclose_one_group(self):
        """Wipe of the derived rows, then read of the group (#93)."""
        verbs = self._check(lambda: _reclose_channel_values({"geo": {"v-7"}}))
        assert verbs == {"SELECT", "DELETE"}

    def test_close_every_value_of_a_channel(self):
        """List of the channel's values, then one read per group (#92)."""
        verbs = self._check(lambda: _recompute_shared_closure("geo"))
        assert verbs == {"SELECT"}


@pytest.mark.integration
class TestClosureReadsItsGroupThroughTheIndexOnEngine(
    TestClosureReadsItsGroupThroughTheIndex
):
    """The same statements, explained on PostgreSQL and MariaDB."""
