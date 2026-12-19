# =============================================================================
# clade/rebuild.py — Rebuild and audit tools (DT-020, #122).
#
# rebuild_paths(model, *, batch_size=None, check=False)
#     Recomputes every path of a CladeNode model from the parent foreign
#     keys: one read of (pk, parent, path), paths computed in memory from
#     the roots down, only the paths that differ written by bulk_update()
#     in batches (clade._batching.update_batch_size()). Nodes the roots do
#     not reach — in a parent cycle, below one, or under a missing parent —
#     and paths longer than the path field's max_length are refused before
#     any write. The path field is found by get_path_field() (#116).
#
# rebuild_affinities(models=None, *, check=False, prune=False)
#     Recomputes the direct Affinity rows of the declared rules, then the
#     closure of the shared channels (DD-018). Per rule, the expected pairs
#     come from one join run by the database on the two default managers'
#     querysets, so that values compare as they do on save() (collations,
#     trailing spaces, numeric types). The value of a row is written in the
#     form of #129. Rows no declared rule can produce (a channel or a pair
#     of models dropped from Meta.affinity_rules) are orphans: reported,
#     and deleted only with prune=True. Only the difference is written,
#     deletions first, then insertions.
#
# With check=True, both compute the same report and write nothing:
# clade_rebuild --check exits non-zero on any drift.
#
# Both are maintenance operations: run them without concurrent writes to
# the tables involved. rebuild_paths() reads in one statement and writes
# through bulk_update(); rebuild_affinities() reads and writes in one
# transaction. Neither adds a savepoint inside a caller's transaction.
# Writes that bypass save() — QuerySet.update(), bulk_create(),
# bulk_update(), raw SQL, loaddata — are what they repair.
#
# Query counts do not depend on the number of rows, except for batching:
# rebuild_paths() reads once and writes ceil(changed / batch) statements;
# rebuild_affinities() reads each channel once, runs two queries per rule
# (its source values and its join), then deletes and inserts in batches.
#
# Refs: DD-005 (#5), DD-013 (#40), DD-018 (#88), DT-020 (#107), #116, #121,
#       #126, #128, #129
# =============================================================================

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from django.contrib.contenttypes.models import ContentType
from django.db import connections, router, transaction
from django.db.models import F

from clade import affinity
from clade._batching import in_chunks, update_batch_size
from clade.affinity import Affinity, AffinityRule

# The rebuild redoes what the signal handlers of clade.affinity and
# clade.signals do (#122): it shares their private helpers, kept private
# to those modules for everyone else. isort would put each name on its
# own import line because of the comments.
# isort: off
from clade.affinity import (
    _affinity_value,  # pyright: ignore[reportPrivateUsage]
    _bulk_create_affinities,  # pyright: ignore[reportPrivateUsage]
    _consented_pivot_content_type_ids,  # pyright: ignore[reportPrivateUsage]
    _default_manager,  # pyright: ignore[reportPrivateUsage]
    _derived_rows,  # pyright: ignore[reportPrivateUsage]
    _group_difference,  # pyright: ignore[reportPrivateUsage]
    _is_symmetric_self_rule,  # pyright: ignore[reportPrivateUsage]
    _rule_field,  # pyright: ignore[reportPrivateUsage]
    _target_of,  # pyright: ignore[reportPrivateUsage]
)

# isort: on
from clade.fields import PathLengthError, get_path_field
from clade.signals import _join  # pyright: ignore[reportPrivateUsage]

if TYPE_CHECKING:
    from django.db.models import Field, Model

__all__ = [
    "rebuild_paths",
    "rebuild_affinities",
    "PathReport",
    "ChannelReport",
    "AffinityReport",
]

# Keys named in an error message, at most.
_SAMPLE = 10


# -----------------------------------------------------------------------------
# Paths
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class PathReport:
    """What ``rebuild_paths()`` found in one model's table.

    Attributes:
        model: The model rebuilt or checked.
        nodes: Rows read.
        drifted: Nodes reached from a root whose stored path differs from
            the path computed from the parent foreign keys.
        written: Paths written (0 with ``check=True``).
        unreached: Primary keys of the nodes no root reaches: in a parent
            cycle, below one, or under a missing parent.
        too_long: Primary keys of the nodes whose computed path is longer
            than the path field's ``max_length``.
        depth: Greatest depth among the computed paths (0 for an empty
            table).
        headroom: Levels that can still be added below the deepest node
            before the path field is full, counting every label as wide
            as the largest primary key; ``None`` for an empty table or a
            field without ``max_length``.
    """

    model: type[Model]
    nodes: int
    drifted: int
    written: int
    unreached: tuple[Any, ...]
    too_long: tuple[Any, ...]
    depth: int
    headroom: int | None

    @property
    def drift(self) -> bool:
        """Whether the table read was inconsistent in any way."""
        return bool(self.drifted or self.unreached or self.too_long)


def _keys(keys: tuple[Any, ...]) -> str:
    """The first keys of *keys*, comma-separated, for an error message."""
    shown = ", ".join(str(key) for key in keys[:_SAMPLE])
    return shown + (", ..." if len(keys) > _SAMPLE else "")


def rebuild_paths(
    model: type[Model], *, batch_size: int | None = None, check: bool = False
) -> PathReport:
    """Recompute every path of *model* from the parent foreign keys.

    One read of ``(pk, parent, path)``; the paths are computed in memory
    from the roots down and only the ones that differ from the stored path
    are written, with ``bulk_update()`` in batches sized by the backend
    (``batch_size`` lowers that size, never raises it). Rebuilding a
    consistent table writes nothing. No signal is sent.

    Args:
        model: A concrete ``CladeNode`` subclass.
        batch_size: Upper bound on the rows per ``UPDATE``.
        check: Compute the report and write nothing.

    Returns:
        A ``PathReport`` of what the read found.

    Raises:
        ValueError: Some nodes are not reached from a root (parent cycle,
            or missing parent); nothing is written.
        PathLengthError: A computed path is longer than the path field's
            ``max_length``; nothing is written.
    """
    path_field = get_path_field(model)
    # Without django-stubs, Field.name reads as str | None.
    name: str = path_field.name  # type: ignore[reportAssignmentType]
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    parent_attname = cast("Field", meta.get_field("parent")).attname
    using = router.db_for_write(model)
    base = model._base_manager
    manager = base.db_manager(using)

    # One read: a single statement sees one state. Errors are raised before
    # any write and outside any atomic block, so that a caller's transaction
    # stays usable (as for the guard of #126); bulk_update() runs its own
    # atomic block.
    rows = list(manager.order_by().values_list("pk", parent_attname, name))
    stored = {pk: path for pk, _, path in rows}
    children: dict[Any, list[Any]] = {}
    queue: deque[tuple[Any, str]] = deque()
    for pk, parent_id, _ in rows:
        if parent_id is None:
            queue.append((pk, _join(None, pk)))
        else:
            children.setdefault(parent_id, []).append(pk)

    # From the roots down. Each node has one parent, so it is reached at
    # most once; a cycle is never entered from a root.
    computed: dict[Any, str] = {}
    while queue:
        pk, path = queue.popleft()
        computed[pk] = path
        for child in children.get(pk, ()):
            queue.append((child, _join(path, child)))

    max_length = path_field.max_length
    unreached = tuple(sorted(pk for pk in stored if pk not in computed))
    too_long = tuple(
        sorted(
            pk
            for pk, path in computed.items()
            if max_length is not None and len(path) > max_length
        )
    )
    drifted = [pk for pk, path in computed.items() if stored[pk] != path]
    depth = max((path.count(".") + 1 for path in computed.values()), default=0)
    headroom = None
    if max_length is not None and stored:
        width = max(len(str(pk)) for pk in stored)
        headroom = (max_length + 1) // (width + 1) - depth

    written = 0
    if not check:
        if unreached:
            raise ValueError(
                f"{meta.label}: {len(unreached)} node(s) not reached from a "
                "root — in a parent cycle, below one, or under a missing "
                f"parent: pk {_keys(unreached)}. Correct their parent, then "
                "rebuild. Nothing was written."
            )
        if too_long:
            pk = too_long[0]
            raise PathLengthError(model, pk, computed[pk], path_field)
        if drifted:
            objs = [model(pk=pk, **{name: computed[pk]}) for pk in drifted]
            size = update_batch_size(model, [path_field], objs, using)
            if batch_size is not None:
                size = max(min(size, batch_size), 1)
            manager.bulk_update(objs, [name], batch_size=size)
            written = len(objs)

    return PathReport(
        model=model,
        nodes=len(rows),
        drifted=len(drifted),
        written=written,
        unreached=unreached,
        too_long=too_long,
        depth=depth,
        headroom=headroom,
    )


# -----------------------------------------------------------------------------
# Affinity
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class ChannelReport:
    """Rows ``rebuild_affinities()`` found out of line in one channel.

    Attributes:
        direct_missing: Direct rows a declared rule produces, absent.
        direct_stale: Direct rows of a declared rule it no longer
            produces (pair no longer matching, object gone, value stored
            in another form).
        derived_missing: Derived rows the closure justifies, absent.
        derived_stale: Derived rows the closure no longer justifies.
        orphans: Rows no declared rule can produce (counted only when every
            model is rebuilt).
    """

    direct_missing: int = 0
    direct_stale: int = 0
    derived_missing: int = 0
    derived_stale: int = 0
    orphans: int = 0

    @property
    def drift(self) -> bool:
        """Whether any row of the channel is out of line."""
        return bool(
            self.direct_missing
            or self.direct_stale
            or self.derived_missing
            or self.derived_stale
            or self.orphans
        )


@dataclass(frozen=True)
class AffinityReport:
    """What ``rebuild_affinities()`` found, channel by channel.

    Attributes:
        channels: One ``ChannelReport`` per channel examined.
        pruned: Orphan rows deleted (``prune=True`` only).
    """

    channels: Mapping[str, ChannelReport] = field(
        default_factory=dict[str, ChannelReport]
    )
    pruned: int = 0

    @property
    def drift(self) -> bool:
        """Whether any channel examined is out of line."""
        return any(report.drift for report in self.channels.values())


# A declared rule with its two models: (source, rule, target).
_Declared = tuple[type["Model"], AffinityRule, type["Model"]]


def _content_type_id(model: type[Model]) -> int:
    """Primary key of *model*'s ``ContentType`` (cached by Django)."""
    return ContentType.objects.get_for_model(model).pk


def _declared_rules() -> dict[str, list[_Declared]]:
    """Every rule of the registry, by channel."""
    by_channel: dict[str, list[_Declared]] = {}
    # Read through the module: register_affinity_signals() rebinds it.
    registry = affinity._source_registry  # pyright: ignore[reportPrivateUsage]
    for source, rules in registry.items():
        for rule in rules:
            by_channel.setdefault(rule.channel, []).append(
                (source, rule, _target_of(rule))
            )
    return by_channel


def _rule_queryset(model: type[Model], name: str, using: str):
    """``(pk, value)`` of the rows of *model* whose *name* is not null,
    through its default manager — the manager ``save()`` matches on."""
    return (
        _default_manager(model)
        .using(using)
        .exclude(**{f"{name}__isnull": True})
        .order_by()
        .annotate(_clade_pk=F("pk"), _clade_value=F(name))
        .values_list("_clade_pk", "_clade_value")
    )


def _expected_rows(
    source: type[Model], rule: AffinityRule, target: type[Model], using: str
) -> set[tuple[Any, Any, str]]:
    """``(object_id_a, object_id_b, value)`` of the direct rows *rule* produces.

    The pairs come from one join run by the database on the two default
    managers' querysets, compiled as derived tables, so that values match
    exactly as ``save()`` matches them (``filter(field=value)``): the
    database's collations, trailing-space rules and numeric comparisons,
    not Python's. The values come from a second read through the ORM,
    which converts them as the field does; ``_affinity_value()`` gives the
    stored text (#129).
    """
    connection = connections[using]
    qn = connection.ops.quote_name
    sources = _rule_queryset(source, rule.local_field, using)
    targets = _rule_queryset(target, rule.target_field, using)
    source_sql, source_params = sources.query.get_compiler(using).as_sql()
    target_sql, target_params = targets.query.get_compiler(using).as_sql()
    pk, value = qn("_clade_pk"), qn("_clade_value")
    # Every part is SQL compiled by Django or a quoted alias; the values
    # travel as parameters.
    sql = (
        f"SELECT s.{pk}, t.{pk} FROM ({source_sql}) s "  # nosec B608
        f"INNER JOIN ({target_sql}) t ON s.{value} = t.{value}"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, (*source_params, *target_params))
        pairs = cursor.fetchall()

    field_ = _rule_field(source, rule.local_field)
    texts: dict[Any, str] = {}
    values: dict[Any, str] = {}
    for key, raw in sources:
        if raw not in texts:
            texts[raw] = _affinity_value(field_, raw)
        values[key] = texts[raw]

    same_model = source is target
    symmetric = _is_symmetric_self_rule(source, rule)
    expected: set[tuple[Any, Any, str]] = set()
    for side_a, side_b in pairs:
        if same_model and side_a == side_b:
            continue
        text = values.get(side_a)
        if text is None:  # written between the two reads
            continue
        if symmetric and side_b < side_a:
            side_a, side_b = side_b, side_a
        expected.add((side_a, side_b, text))
    return expected


@dataclass
class _Plan:
    """Writes planned for the channels examined."""

    deletions: list[int] = field(default_factory=list)
    insertions: list[Affinity] = field(default_factory=list)
    reports: dict[str, ChannelReport] = field(default_factory=dict)
    pruned: int = 0


def _plan_channel(
    plan: _Plan,
    channel: str,
    declared: list[_Declared],
    in_scope: list[_Declared],
    *,
    orphans_counted: bool,
    prune: bool,
    using: str,
) -> None:
    """Plan one channel: its direct rows rule by rule, then its closure."""
    stored = list(
        Affinity.objects.using(using)
        .filter(channel=channel)
        .values_list(
            "pk",
            "content_type_a_id",
            "object_id_a",
            "content_type_b_id",
            "object_id_b",
            "value",
            "is_derived",
        )
    )
    declared_keys = {
        (_content_type_id(source), _content_type_id(target))
        for source, _, target in declared
    }
    expected: dict[tuple[int, int], set[tuple[Any, Any, str]]] = {
        (_content_type_id(source), _content_type_id(target)): _expected_rows(
            source, rule, target, using
        )
        for source, rule, target in in_scope
    }

    # Direct rows: what stays, what goes.
    # (pk, content type a, object a, content type b, object b, value); a
    # direct row still to insert has no pk.
    kept: list[tuple[Any, int, int, int, int, str]] = []
    found: dict[tuple[int, int], set[tuple[Any, Any, str]]] = {
        key: set() for key in expected
    }
    direct_stale = orphans = 0
    derived: list[tuple[Any, int, int, int, int, str]] = []
    for pk, ct_a, obj_a, ct_b, obj_b, value, is_derived in stored:
        key = (ct_a, ct_b)
        if is_derived:
            if declared_keys:
                derived.append((pk, ct_a, obj_a, ct_b, obj_b, value))
            elif orphans_counted:
                orphans += 1
                if prune:
                    plan.deletions.append(pk)
                    plan.pruned += 1
            continue
        row = (pk, ct_a, obj_a, ct_b, obj_b, value)
        if key in expected:
            fact = (obj_a, obj_b, value)
            if fact in expected[key] and fact not in found[key]:
                found[key].add(fact)
                kept.append(row)
            else:
                direct_stale += 1
                plan.deletions.append(pk)
        elif key in declared_keys or not orphans_counted:
            kept.append(row)
        else:
            orphans += 1
            if prune:
                plan.deletions.append(pk)
                plan.pruned += 1
            else:
                kept.append(row)

    direct_missing = 0
    for (ct_a, ct_b), facts in expected.items():
        for obj_a, obj_b, value in facts - found[(ct_a, ct_b)]:
            direct_missing += 1
            kept.append((None, ct_a, obj_a, ct_b, obj_b, value))
            plan.insertions.append(
                Affinity(
                    content_type_a_id=ct_a,
                    object_id_a=obj_a,
                    content_type_b_id=ct_b,
                    object_id_b=obj_b,
                    channel=channel,
                    value=value,
                )
            )

    # Closure, value by value, on the direct rows that stay (DD-018, #121).
    derived_missing = derived_stale = 0
    if declared_keys:
        pivots = _consented_pivot_content_type_ids(channel)
        groups: dict[str, list[tuple[Any, int, int, int, int, bool]]] = {}
        for pk, ct_a, obj_a, ct_b, obj_b, value in kept:
            groups.setdefault(value, []).append((pk, ct_a, obj_a, ct_b, obj_b, False))
        for pk, ct_a, obj_a, ct_b, obj_b, value in derived:
            groups.setdefault(value, []).append((pk, ct_a, obj_a, ct_b, obj_b, True))
        for value, rows in groups.items():
            difference = _group_difference(rows, pivots)
            derived_stale += len(difference.unjustified)
            derived_missing += len(difference.missing)
            plan.deletions.extend(difference.unjustified)
            plan.insertions.extend(_derived_rows(channel, value, difference.missing))

    plan.reports[channel] = ChannelReport(
        direct_missing=direct_missing,
        direct_stale=direct_stale,
        derived_missing=derived_missing,
        derived_stale=derived_stale,
        orphans=orphans,
    )


def rebuild_affinities(
    models: Iterable[type[Model]] | None = None,
    *,
    check: bool = False,
    prune: bool = False,
) -> AffinityReport:
    """Recompute the Affinity rows of the declared rules and their closure.

    For every declared rule, the direct rows it produces are compared with
    the stored ones; then the closure of each shared channel is computed
    from the direct rows that stay (DD-018). Only the difference is
    written — deletions first, then insertions — inside one transaction.
    Rebuilding a consistent table writes nothing. No signal is sent.

    Args:
        models: Restrict the rebuild to the rules whose source or target
            is one of these models, and to their channels. ``None`` (the
            default) rebuilds every rule and examines every channel stored,
            orphan rows included.
        check: Compute the report and write nothing.
        prune: Also delete the orphan rows — rows no declared rule can
            produce, such as those of a rule removed from
            ``Meta.affinity_rules``. Only when every model is rebuilt; run
            ``check=True`` first to see them.

    Returns:
        An ``AffinityReport`` of what the reads found.

    Raises:
        ValueError: ``check`` and ``prune`` are both set, or ``prune`` is
            set with ``models``.
    """
    if check and prune:
        raise ValueError("check=True writes nothing; it cannot prune.")
    selected = None if models is None else set(models)
    if prune and selected is not None:
        raise ValueError("prune=True needs every model: orphans belong to no rule.")

    using = router.db_for_write(Affinity)
    by_channel = _declared_rules()

    def touches(entry: _Declared) -> bool:
        source, _, target = entry
        return selected is None or source in selected or target in selected

    channels: set[str]
    if selected is None:
        channels = set(by_channel) | set(
            Affinity.objects.using(using)
            .order_by()
            .values_list("channel", flat=True)
            .distinct()
        )
    else:
        channels = {
            channel
            for channel, entries in by_channel.items()
            if any(touches(entry) for entry in entries)
        }

    plan = _Plan()
    # One transaction for the reads and the writes, without a savepoint: no
    # statement is added inside a caller's transaction. django-stubs types
    # atomic() as a context manager; without the stubs it is inferred from
    # its dual decorator/context-manager body.
    with transaction.atomic(  # type: ignore[reportGeneralTypeIssues]
        using=using, savepoint=False
    ):
        for channel in sorted(channels):
            declared = by_channel.get(channel, [])
            _plan_channel(
                plan,
                channel,
                declared,
                [entry for entry in declared if touches(entry)],
                orphans_counted=selected is None,
                prune=prune,
                using=using,
            )
        if not check:
            for chunk in in_chunks(plan.deletions, using):
                Affinity.objects.using(using).filter(pk__in=chunk).delete()
            _bulk_create_affinities(plan.insertions)

    return AffinityReport(channels=plan.reports, pruned=plan.pruned)
