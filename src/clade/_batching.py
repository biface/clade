# =============================================================================
# clade/_batching.py — Statement sizes read from the backend (#128).
#
# Internal. Every bulk write and every IN list that clade builds from data
# held in memory is bounded by the limits the backend reports, never by a
# constant chosen by clade:
#
#   SQLite      Django's own limits: connection.ops.bulk_batch_size(), the
#               value Django already uses to split bulk_create() and the
#               deletion Collector's queries. For an IN list, also the
#               variable limit (features.max_query_params) less the other
#               variables of the statement: Django 6.1 sizes a single field
#               at the whole limit, where 5.2 left room below it (#135).
#   MariaDB     The server's max_allowed_packet (read once per connection)
#               divided by an upper bound of the encoded size of one row or
#               one value. Django sends a MySQL bulk_create() as a single
#               INSERT: past the packet, the server refuses it (errors
#               1153/2006).
#   PostgreSQL  No backend limit applies: one statement, as Django does.
#
# IN lists that come from the database are not chunked: they are written
# as subqueries, which carry no literal list at all (see
# affinities_of_grouped()).
#
# One exception, for bulk_update() only (#122): Django writes it as
# SET f = CASE WHEN pk = ... THEN ... END with one branch per row, and
# every updated row walks those branches, so a statement costs rows x
# branches. The backend limits bound the size of a statement, not that
# cost — PostgreSQL sets none, and one statement for every row grows
# quadratically. update_batch_size() therefore also stops at
# UPDATE_BATCH_LIMIT rows.
#
# Refs: DD-005 (#5), DD-014 (#41), DD-019 (#100), DD-020 (#107), #110, #122,
#       #128, #135
# =============================================================================

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, TypeVar

from django.db import DEFAULT_DB_ALIAS, connections, models

T = TypeVar("T")

# Upper bounds, in bytes, of one encoded value inside a MySQL statement.
# utf8mb4 stores up to 4 bytes per character; escaping may double each one;
# a string literal adds two quotes.
_BYTES_PER_CHARACTER = 4 * 2
_QUOTES = 2
_NUMBER = 20  # widest signed 64-bit integer, sign included
_SEPARATOR = 1  # the comma between values
_ROW_DELIMITERS = 3  # "(", ")" and the comma between rows
# Room left in the packet for the statement's own text (INSERT INTO ...
# column list, WHERE ... IN, protocol header).
_STATEMENT_OVERHEAD = 4096

_PACKET_CACHE_ATTRIBUTE = "_clade_max_allowed_packet"

#: Rows per bulk_update() statement, at most: bounds the cost of Django's
#: CASE (rows x branches), which no backend limit bounds (#122).
UPDATE_BATCH_LIMIT = 1000


def max_allowed_packet(using: str = DEFAULT_DB_ALIAS) -> int | None:
    """Return the server's ``max_allowed_packet`` on MySQL/MariaDB.

    Read with one query the first time, then cached on the open database
    connection: a new connection (after a reconnect) reads it again.
    Returns ``None`` on any other backend.
    """
    connection = connections[using]
    if connection.vendor != "mysql":
        return None
    connection.ensure_connection()
    raw = connection.connection
    cached = getattr(connection, _PACKET_CACHE_ATTRIBUTE, None)
    if cached is not None and cached[0] is raw:
        return cached[1]
    with connection.cursor() as cursor:
        cursor.execute("SELECT @@max_allowed_packet")
        row = cursor.fetchone()
    packet = int(row[0]) if row else 0
    setattr(connection, _PACKET_CACHE_ATTRIBUTE, (raw, packet))
    return packet


def _value_size_bound(field: Any) -> int:
    """Upper bound, in bytes, of one value of *field* in a MySQL statement."""
    max_length = getattr(field, "max_length", None)
    if isinstance(field, (models.CharField, models.TextField)) and max_length:
        return max_length * _BYTES_PER_CHARACTER + _QUOTES
    return _NUMBER


def row_size_bound(fields: Sequence[Any]) -> int:
    """Upper bound, in bytes, of one row of *fields* in an ``INSERT``.

    Character fields count ``max_length`` characters at 4 bytes each,
    doubled for escaping, plus quotes; any other field counts as a 64-bit
    integer. Fields without ``max_length`` (``TextField``) are not written
    by clade's bulk paths.
    """
    values = sum(_value_size_bound(field) for field in fields)
    return values + _SEPARATOR * max(len(fields) - 1, 0) + _ROW_DELIMITERS


def _packet_capacity(using: str, item_size: int) -> int | None:
    """How many items of *item_size* bytes fit in one packet, if bounded."""
    packet = max_allowed_packet(using)
    if packet is None:
        return None
    return max((packet - _STATEMENT_OVERHEAD) // item_size, 1)


def insert_batch_size(
    model: type[models.Model], objs: Sequence[Any], using: str = DEFAULT_DB_ALIAS
) -> int:
    """Rows per ``INSERT`` for a ``bulk_create()`` of *objs* into *model*.

    The smaller of Django's own limit and, on MySQL/MariaDB, the number of
    rows the server's packet can carry. Pass it as ``batch_size``.
    """
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    fields = [f for f in meta.concrete_fields if not f.primary_key]
    size = max(connections[using].ops.bulk_batch_size(fields, objs), 1)
    capacity = _packet_capacity(using, row_size_bound(fields))
    if capacity is not None:
        size = min(size, capacity)
    return size


def in_chunks(
    values: Sequence[T], using: str = DEFAULT_DB_ALIAS, *, reserved: int = 0
) -> Iterator[list[T]]:
    """Split *values* into lists small enough for one ``IN`` clause.

    Same limit as Django's deletion Collector on SQLite
    (``bulk_batch_size`` for a single field), and never more than the
    backend's variable limit less *reserved*, the number of other
    variables in the statement that carries the list (#135); on
    MySQL/MariaDB, what the packet can carry at 21 bytes per integer key.
    Yields nothing for an empty sequence.
    """
    values = list(values)
    if not values:
        return
    connection = connections[using]
    size = max(connection.ops.bulk_batch_size(["pk"], values), 1)
    limit = connection.features.max_query_params
    if limit is not None:
        size = min(size, max(limit - reserved, 1))
    capacity = _packet_capacity(using, _NUMBER + _SEPARATOR)
    if capacity is not None:
        size = min(size, capacity)
    for start in range(0, len(values), size):
        yield values[start : start + size]


def update_batch_size(
    model: type[models.Model],
    fields: Sequence[Any],
    objs: Sequence[Any],
    using: str = DEFAULT_DB_ALIAS,
) -> int:
    """Rows per ``bulk_update()`` statement for *fields* of *objs* (#122).

    The smallest of Django's own limit for ``bulk_update()`` (two
    primary-key parameters per row plus the fields, as Django counts
    them), on MySQL/MariaDB the rows the server's packet can carry, and
    ``UPDATE_BATCH_LIMIT``. Pass it as ``batch_size``.
    """
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    counted = [meta.pk, meta.pk, *fields]
    size = max(connections[using].ops.bulk_batch_size(counted, objs), 1)
    capacity = _packet_capacity(using, row_size_bound(counted))
    if capacity is not None:
        size = min(size, capacity)
    return min(size, UPDATE_BATCH_LIMIT)
