# =============================================================================
# clade/affinity.py — Affinity: non-hierarchical shared-attribute grouping.
#
# AffinityRule            Declarative rule, registered via Meta.affinity_rules
#                         (à la Meta.constraints). Resolved lazily via
#                         apps.get_model() — no hard import coupling between
#                         user apps.
#
# Affinity                Concrete, single global table (django.contrib.
#                         contenttypes-backed). Stores materialised pairwise
#                         relationships — never computed on-the-fly (DD-005).
#
# register_affinity_signals()
#                         Builds the bidirectional AffinityRule registry and
#                         wires pre_save/post_save/post_delete on the union
#                         of source and target models. Called once from
#                         CladeConfig.ready() (clade/apps.py) — mirrors the
#                         logic/wiring split already used for path
#                         maintenance (clade/signals.py + clade/apps.py).
#
# Scope
# -----
# Only concrete CladeNode subclasses are scanned for Meta.affinity_rules —
# consistent with DD-005 ("Any two CladeNode subclasses can enter an
# Affinity relationship"). A model declaring affinity_rules without being a
# CladeNode subclass is not supported in v0.5.0.
#
# Field-type allowlist
# ---------------------
# local_field/target_field are restricted to an explicit allowlist of
# scalar field types (see _ALLOWED_FIELD_TYPES below), enforced by
# clade.E002 (clade/checks.py) — not repeated here.
#
# Statement sizes
# ---------------
# Bulk inserts are split by clade._batching.insert_batch_size(): Django's
# own limit on SQLite, the server's max_allowed_packet on MariaDB, one
# statement on PostgreSQL. Reads of partners use subqueries, never a
# literal list of keys (#128).
#
# Stored values
# -------------
# Affinity.value holds the text of a value as the database returns it, not
# str() of the value in memory (#129): equal values written in different
# forms (Decimal("1.5") and Decimal("1.50"), 1 and True, one instant in two
# time zones) must share one (channel, value) group, since the closure
# groups rows by that text (DD-018).
#
# Raw saves
# ---------
# A save sent with raw=True (loaddata, fixtures) writes no Affinity row: the
# objects a row relates may not be loaded yet. rebuild_affinities() /
# clade_rebuild restore the rows after a load (#122).
#
# Resync on save
# --------------
# A save resynchronises only the rules whose field changed, compared with
# a pre_save snapshot of the stored values (#119). A save that changes no
# rule field writes no Affinity row: rows broken by writes that bypass
# save() are repaired by the rebuild tools (#122), not by a resave.
#
# Refs: DD-004 (#4), DD-005 (#5, amended 2026-08 — allowlist), DT-020 (#107),
#       #66, #109, #119, #120, #121, #122, #128, #129, #138
# =============================================================================

from __future__ import annotations

import datetime
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple, cast

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models, router
from django.db.backends.utils import format_number
from django.db.models import Q
from django.utils import timezone

from clade._batching import in_chunks, insert_batch_size

if TYPE_CHECKING:
    from django.db.models import Field, Model, QuerySet

# Public names (DA-021). ``Meta.affinity_rules`` is public too; the signal
# handlers and their registration are internal.
__all__ = [
    "AffinityRule",
    "Affinity",
    "HeterogeneousAffinityError",
    "affinities_of",
    "affinities_of_grouped",
]


class AffinityRule:
    """Declarative Affinity rule, registered via ``Meta.affinity_rules``.

    Follows the same declarative pattern as ``Meta.constraints``::

        class Department(CladeNode):
            region = models.CharField(...)

            class Meta(CladeNode.Meta):
                affinity_rules = [
                    AffinityRule(
                        "region", to="projects.Project",
                        target_field="cost_center", channel="geo",
                    ),
                ]

    Parameters
    ----------
    local_field : str
        Name of the scalar field on the declaring model.
    to : str
        Target model, using the ``"app_label.Model"`` string convention
        (identical to ``ForeignKey(to=...)``). Resolved lazily via
        ``apps.get_model()`` — never at declaration time, so no hard
        import coupling between user apps.
    target_field : str
        Explicit field name on the target model. Never inferred by
        same-name matching (DD-005: two unrelated models sharing a
        field name, e.g. ``name``, must not silently enter Affinity).
    channel : str
        Free-form label identifying the rule and, transitively, its
        target model. Must be unique within a single model's
        ``affinity_rules`` list (enforced by ``clade.E001``) — reusable
        across different source models.
    shared : bool, default False
        Opt-in consent, per rule, to let this model act as a pivot for
        declared-rule graph closure under this ``channel`` name (DD-018,
        v0.6.0). A model's participation in a channel is only unlocked
        for chaining once every ``AffinityRule`` touching it under that
        name carries ``shared=True`` -- one-sided consent still fails
        ``clade.E003``. Purely declarative here: this flag has no effect
        on rule resolution or signal wiring by itself, it is read by
        ``clade.E003`` and the closure engine (``_recompute_shared_closure()``,
        this module).
    """

    def __init__(
        self,
        local_field: str,
        *,
        to: str,
        target_field: str,
        channel: str,
        shared: bool = False,
    ) -> None:
        self.local_field = local_field
        self.to = to
        self.target_field = target_field
        self.channel = channel
        self.shared = shared

    def get_target_model(self) -> type[Model]:
        """Resolve ``to`` to a concrete model class via ``apps.get_model()``.

        Lazy by design — called only when a rule is actually evaluated
        (registry construction, checks, signal handling), never at
        declaration time.
        """
        from django.apps import apps

        return apps.get_model(self.to)

    def __repr__(self) -> str:  # pragma: no cover — debugging aid only
        return (
            f"AffinityRule({self.local_field!r}, to={self.to!r}, "
            f"target_field={self.target_field!r}, channel={self.channel!r}, "
            f"shared={self.shared!r})"
        )


# =============================================================================
# Affinity — concrete, single global table.
#
# Two GenericForeignKey sides (content_type_a/object_id_a,
# content_type_b/object_id_b) rather than one join table per model pair
# (DD-005 §Storage): any two CladeNode subclasses can enter an Affinity
# relationship without clade generating per-pair schema.
#
# One row per pair, not two mirrored rows — see indexing note below.
# =============================================================================


class Affinity(models.Model):
    """A single materialised Affinity relationship between two nodes.

    One row per pair (not two mirrored rows): ``node.affinities()`` reads
    across both sides, so consistency has exactly one row to maintain per
    relationship rather than two that could drift apart. Enforced by the
    ``clade_affinity_unique_pair`` constraint (#66); a rule targeting its
    own model on the same field stores its canonical orientation only
    (#109).

    ``is_derived`` distinguishes a direct pair (materialised by the
    v0.5.0 signal handlers below, DD-005) from a derived pair produced
    by the declared-rule graph closure (DD-018, v0.6.0). Both kinds
    share this single table — no separate model.

    Do not create or update instances directly — maintained exclusively by
    the signal handlers wired via ``register_affinity_signals()`` (direct
    rows) and ``_recompute_shared_closure()`` below (derived rows).
    """

    # Without django-stubs, Manager takes no type argument.
    objects: ClassVar[
        models.Manager[Affinity]  # type: ignore[reportInvalidTypeArguments]
    ] = models.Manager()

    content_type_a = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        related_name="+",
    )
    # Set at runtime by the descriptor of content_type_a; an annotation only,
    # so that type checkers know it.
    content_type_a_id: int
    object_id_a = models.PositiveBigIntegerField()
    side_a = GenericForeignKey("content_type_a", "object_id_a")

    content_type_b = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        related_name="+",
    )
    # Set at runtime by the descriptor of content_type_b, as above.
    content_type_b_id: int
    object_id_b = models.PositiveBigIntegerField()
    side_b = GenericForeignKey("content_type_b", "object_id_b")

    channel = models.CharField(max_length=255)
    value = models.CharField(max_length=255)

    is_derived = models.BooleanField(
        # Without django-stubs, Field's default parameter is inferred from its
        # NOT_PROVIDED sentinel.
        default=False,  # type: ignore[reportArgumentType]
        help_text=(
            "False for a direct pair materialised by the v0.5.0 signal "
            "handlers (DD-005). True for a pair produced by the "
            "declared-rule graph closure (DD-018, v0.6.0) — see "
            "_recompute_shared_closure() in this module."
        ),
    )

    class Meta:
        constraints = [
            # At most one row per (pair, channel) — required by #66. A
            # directed self-referencing rule stores (a, b) and (b, a) as two
            # distinct rows, a symmetric one only its canonical orientation
            # (#109): both satisfy this constraint.
            models.UniqueConstraint(
                fields=[
                    "content_type_a",
                    "object_id_a",
                    "content_type_b",
                    "object_id_b",
                    "channel",
                ],
                name="clade_affinity_unique_pair",
            ),
        ]
        indexes = [
            # Duplicated composite index on both sides: post_save/post_delete
            # must look up existing rows regardless of which side the saved
            # instance occupies (a model may be a source in one rule and a
            # passive target in another — see DD-005 §Maintenance).
            models.Index(
                fields=["content_type_a", "object_id_a", "channel", "value"],
                name="clade_affin_side_a_idx",
            ),
            models.Index(
                fields=["content_type_b", "object_id_b", "channel", "value"],
                name="clade_affin_side_b_idx",
            ),
            # The closure reads, clears and lists one (channel, value) group
            # at a time (DD-018); the side indexes start with a content type
            # and cannot serve it (DT-020, #118).
            models.Index(
                fields=["channel", "value"],
                name="clade_affin_channel_value_idx",
            ),
        ]

    def __repr__(self) -> str:  # pragma: no cover — debugging aid only
        return (
            f"Affinity(a=({self.content_type_a_id}, {self.object_id_a}), "
            f"b=({self.content_type_b_id}, {self.object_id_b}), "
            f"channel={self.channel!r}, value={self.value!r}, "
            f"is_derived={self.is_derived!r})"
        )


# =============================================================================
# Registry — built once by register_affinity_signals(), called from
# CladeConfig.ready(). See clade/apps.py for the call site.
#
# _source_registry   model → its declared AffinityRule list.
# _target_registry   model → [(source_model, AffinityRule), ...] naming it
#                     as a passive target.
#
# Both registries are needed so that saving *either* side of a pair
# triggers recalculation — the gap DD-005 closed (a passive target model,
# never itself declaring affinity_rules, would otherwise leave stale
# Affinity rows when its own matched field changes).
# =============================================================================

_source_registry: dict[type[Model], list[AffinityRule]] = {}
_target_registry: dict[type[Model], list[tuple[type[Model], AffinityRule]]] = {}

# Derived from the registry once, rebuilt with it (#120): the save and
# delete paths read these tables and never walk the registry nor resolve
# a rule's target. Content type ids are not kept: they belong to a
# database, and Django's ContentType cache serves them without a query
# once warm.
_rule_targets: dict[AffinityRule, type[Model]] = {}
_pivot_models: dict[str, frozenset[type[Model]]] = {}
_shared_channels: dict[type[Model], frozenset[str]] = {}


def _build_registry() -> tuple[
    dict[type[Model], list[AffinityRule]],
    dict[type[Model], list[tuple[type[Model], AffinityRule]]],
]:
    """Scan concrete CladeNode subclasses for ``Meta.affinity_rules``.

    Only ``CladeNode`` subclasses are scanned (DD-005 §Storage: "Any two
    CladeNode subclasses can enter an Affinity relationship") — a plain
    Django model declaring ``affinity_rules`` without being a CladeNode
    subclass is not supported in v0.5.0.
    """
    from clade._discovery import iter_installed_subclasses
    from clade.models import CladeNode

    source_registry: dict[type[Model], list[AffinityRule]] = {}
    target_registry: dict[type[Model], list[tuple[type[Model], AffinityRule]]] = {}

    # Installed models only: a class declared under isolate_apps() may stay
    # in CladeNode.__subclasses__() until it is garbage-collected (#122).
    for model in iter_installed_subclasses(CladeNode):
        # Without django-stubs, Model has no _meta (the metaclass sets it).
        meta = model._meta  # type: ignore[reportAttributeAccessIssue]
        rules = getattr(meta, "affinity_rules", None)
        if not rules:
            continue
        source_registry[model] = list(rules)
        for rule in rules:
            target_model = rule.get_target_model()
            target_registry.setdefault(target_model, []).append((model, rule))

    return source_registry, target_registry


def _build_tables(
    source_registry: dict[type[Model], list[AffinityRule]],
    target_registry: dict[type[Model], list[tuple[type[Model], AffinityRule]]],
) -> tuple[
    dict[AffinityRule, type[Model]],
    dict[str, frozenset[type[Model]]],
    dict[type[Model], frozenset[str]],
]:
    """Resolve, once, what the save and delete paths need (#120).

    Returns each rule's target model, the consented pivots of each
    channel, and each model's channels that have at least one pivot.

    A consented pivot under a channel is a model touched by more than one
    distinct ``AffinityRule`` (as source or target), every one of which
    carries ``shared=True``. Mirrors ``clade.E003``'s own graph
    (``checks.py``), rebuilt here rather than imported, to avoid a
    dependency from ``clade/affinity.py`` on ``clade/checks.py``. A model
    touched by only one rule under a channel is never a valid pivot —
    DD-018's closure connects two *different* declared relationships
    through a shared model; it is not triggered by a single relationship
    fanning out to several matching instances. Rules are counted by
    identity, so a rule that names its own declaring model as its target
    does not inflate the degree to 2 from a single edge.
    """
    rule_targets: dict[AffinityRule, type[Model]] = {}
    incident: dict[str, dict[type[Model], dict[int, AffinityRule]]] = {}
    for source, rules in source_registry.items():
        for rule in rules:
            target = rule_targets.setdefault(rule, rule.get_target_model())
            by_model = incident.setdefault(rule.channel, {})
            by_model.setdefault(source, {})[id(rule)] = rule
            by_model.setdefault(target, {})[id(rule)] = rule

    pivot_models = {
        channel: frozenset(
            model
            for model, rules_by_id in by_model.items()
            if len(rules_by_id) > 1 and all(r.shared for r in rules_by_id.values())
        )
        for channel, by_model in incident.items()
    }

    shared_channels: dict[type[Model], frozenset[str]] = {}
    for model in set(source_registry) | set(target_registry):
        channels = {rule.channel for rule in source_registry.get(model, [])}
        channels |= {rule.channel for _, rule in target_registry.get(model, [])}
        shared_channels[model] = frozenset(
            channel for channel in channels if pivot_models.get(channel)
        )

    return rule_targets, pivot_models, shared_channels


def _target_of(rule: AffinityRule) -> type[Model]:
    """*rule*'s target model, from the table built at ``ready()``; a rule
    outside the registry is resolved on the spot."""
    target = _rule_targets.get(rule)
    return target if target is not None else rule.get_target_model()


def register_affinity_signals() -> None:
    """Build the Affinity registry and wire post_save/post_delete.

    Called once from ``CladeConfig.ready()``. Connects on the union of
    every model that declares ``affinity_rules`` (source) and every model
    named as a target by at least one rule (passive target) — the
    bidirectional coverage required by DD-005 §Maintenance. ``pre_save``
    takes the snapshot of the rule fields that ``post_save`` compares
    with (#119). The tables the save and delete paths read (rule
    targets, consented pivots, shared channels) are rebuilt here, with
    the registry (#120).

    Safe to call more than once (e.g. app reload in tests): signal
    connections use ``dispatch_uid`` and Django's ``Signal.connect()`` is
    itself idempotent per ``(receiver, sender, dispatch_uid)``.
    """
    from django.db.models.signals import post_delete, post_save, pre_save

    global _source_registry, _target_registry
    global _rule_targets, _pivot_models, _shared_channels
    _source_registry, _target_registry = _build_registry()
    _rule_targets, _pivot_models, _shared_channels = _build_tables(
        _source_registry, _target_registry
    )

    connected_models = set(_source_registry) | set(_target_registry)

    for model in connected_models:
        # Without django-stubs, Model has no _meta (the metaclass sets it).
        meta = model._meta  # type: ignore[reportAttributeAccessIssue]
        uid = meta.label  # e.g. "myapp.Department"
        pre_save.connect(
            on_affinity_pre_save,
            sender=model,
            dispatch_uid=f"clade.affinity.pre_save.{uid}",
            weak=False,
        )
        post_save.connect(
            on_affinity_save,
            sender=model,
            dispatch_uid=f"clade.affinity.save.{uid}",
            weak=False,
        )
        post_delete.connect(
            on_affinity_delete,
            sender=model,
            dispatch_uid=f"clade.affinity.delete.{uid}",
            weak=False,
        )


# =============================================================================
# Signal handlers.
#
# pre_save reads the stored values of the instance's rule fields (one
# query, none for a new instance or when update_fields names no rule
# field) and keeps them on the instance; post_save compares them with the
# saved values and resynchronises only the rules whose field changed
# (#119, DT-020). A changed rule keeps DD-005's delete-then-recreate for
# its (instance, channel) scope; an unchanged one is left alone. Without
# a snapshot (a new instance, a row that was not found), every rule is
# resynchronised, as before v0.8.0.
#
# A field left out of update_fields is not written, so it is not compared:
# its rows must keep describing the stored value, not the one in memory.
#
# NULL handling: a value of None never matches anything (skip early,
# regardless of side) — Django's `filter(field=None)` translates to
# `IS NULL` and would otherwise silently match other NULLs. This mirrors
# ordinary SQL equality semantics rather than treating NULL as a wildcard.
# =============================================================================


def _is_symmetric_self_rule(source_model: type[Model], rule: AffinityRule) -> bool:
    """True when *rule* targets its own declaring model on the same field.

    Such a rule is symmetric — ``p`` matches ``q`` exactly when ``q``
    matches ``p`` — so a pair is one fact, stored once in its canonical
    orientation (``object_id_a < object_id_b``) and written by the source
    branch alone (#109). A self-referencing rule across two fields
    (``local_field != target_field``) is directed: ``p -> q`` and
    ``q -> p`` are two distinct facts, handled like any other rule.
    """
    return rule.local_field == rule.target_field and _target_of(rule) is source_model


def _affinity_value(field: Field, value: Any) -> str:
    """The text ``Affinity.value`` stores for *value*, a value of *field* (#129).

    It is ``str()`` of the value as the database returns it, computed
    without a query, so that every form of one value gives one text:

    - the field's ``to_python()`` first, as the field prepares a value
      for the database (``"05"`` becomes ``5``, ``1`` becomes ``True``,
      a UUID string becomes a ``UUID``, a datetime given to a
      ``DateField`` becomes its date in the current time zone);
    - a ``DecimalField`` value is formatted to its declared decimal
      places, as every backend returns it (``Decimal("1.5")`` gives
      ``"1.50"`` for ``decimal_places=2``);
    - a ``DateTimeField`` value is written in UTC when ``USE_TZ`` is on,
      as the database returns it; a naive one is first read in the
      default time zone, as Django does when it saves it.

    *value* has just been saved through *field*, which already accepted
    it: ``to_python()`` cannot refuse it here.
    """
    value = field.to_python(value)
    if isinstance(field, models.DecimalField):
        # format_number() returns None for None only; callers never pass None.
        return cast("str", format_number(value, field.max_digits, field.decimal_places))
    if isinstance(field, models.DateTimeField) and settings.USE_TZ:
        if timezone.is_naive(value):
            value = timezone.make_aware(value, timezone.get_default_timezone())
        return str(value.astimezone(datetime.timezone.utc))
    return str(value)


def _rule_field(model: type[Model], name: str) -> Field:
    """The field *name* of *model*: a rule field is a concrete scalar
    field (clade.E002), never a relation."""
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    return cast("Field", meta.get_field(name))


def _sync_source_instance(
    instance: Model, source_model: type[Model], rule: AffinityRule
) -> None:
    """(Re)synchronise Affinity rows for one *(source instance, rule)* pair.

    Deletes every previously materialised row for this instance under
    this rule's channel, then recreates one row per current match on the
    target model. A no-op recreate (value unchanged, same matches) still
    costs a delete + re-insert — see module-level note above.

    For a symmetric self-referencing rule (``_is_symmetric_self_rule``),
    the instance may sit on either side of a canonical row: both sides
    are cleared, and each pair is recreated with the lower pk on side a.
    """
    ct_source = ContentType.objects.get_for_model(source_model)
    symmetric = _is_symmetric_self_rule(source_model, rule)

    stale = Affinity.objects.filter(content_type_a=ct_source, channel=rule.channel)
    if symmetric:
        stale = stale.filter(
            Q(object_id_a=instance.pk) | Q(object_id_b=instance.pk),
            content_type_b=ct_source,
        )
    else:
        stale = stale.filter(object_id_a=instance.pk)
    stale.delete()

    value = getattr(instance, rule.local_field, None)
    if value is None:
        return  # NULL never matches — nothing to recreate.
    text = _affinity_value(_rule_field(source_model, rule.local_field), value)

    target_model = _target_of(rule)
    ct_target = ContentType.objects.get_for_model(target_model)
    matches = (
        _default_manager(target_model)
        .filter(**{rule.target_field: value})
        .values_list("pk", flat=True)
    )

    rows: list[Affinity] = []
    for match_pk in matches:
        if ct_target.pk == ct_source.pk and match_pk == instance.pk:
            continue
        side_a, side_b = instance.pk, match_pk
        if symmetric and side_b < side_a:
            side_a, side_b = side_b, side_a
        rows.append(
            Affinity(
                content_type_a=ct_source,
                object_id_a=side_a,
                content_type_b=ct_target,
                object_id_b=side_b,
                channel=rule.channel,
                value=text,
            )
        )
    _bulk_create_affinities(rows)


def _sync_target_instance(
    instance: Model,
    target_model: type[Model],
    source_model: type[Model],
    rule: AffinityRule,
) -> None:
    """(Re)synchronise Affinity rows for one *(target instance, rule)* pair.

    Mirrors ``_sync_source_instance`` for the passive-target side. Scoped
    by ``content_type_a=ct_source`` in addition to channel: two different
    source models may reuse the same channel name against the same
    target model (DD-005 — channel uniqueness is per-source-model, not
    global), so scoping only by channel would let one rule's recreate
    silently wipe out another's rows.
    """
    ct_target = ContentType.objects.get_for_model(target_model)
    ct_source = ContentType.objects.get_for_model(source_model)

    Affinity.objects.filter(
        content_type_a=ct_source,
        content_type_b=ct_target,
        object_id_b=instance.pk,
        channel=rule.channel,
    ).delete()

    value = getattr(instance, rule.target_field, None)
    if value is None:
        return  # NULL never matches — nothing to recreate.
    text = _affinity_value(_rule_field(target_model, rule.target_field), value)

    sources = (
        _default_manager(source_model)
        .filter(**{rule.local_field: value})
        .values_list("pk", flat=True)
    )

    _bulk_create_affinities(
        [
            Affinity(
                content_type_a=ct_source,
                object_id_a=src_pk,
                content_type_b=ct_target,
                object_id_b=instance.pk,
                channel=rule.channel,
                value=text,
            )
            for src_pk in sources
            if not (ct_source.pk == ct_target.pk and src_pk == instance.pk)
        ]
    )


# Key of the pre_save snapshot in the instance's __dict__. post_save
# removes it; a failed save leaves it behind, and the next pre_save
# replaces it before anything reads it.
_SNAPSHOT = "_clade_affinity_snapshot"


def _rule_fields(model: type[Model]) -> set[str]:
    """Fields of *model* that a rule matches on: the ``local_field`` of
    its own rules and the ``target_field`` of the rules naming it."""
    fields = {rule.local_field for rule in _source_registry.get(model, [])}
    fields |= {rule.target_field for _, rule in _target_registry.get(model, [])}
    return fields


def on_affinity_pre_save(
    sender: type[Model],
    instance: Model,
    using: str,
    update_fields: Iterable[str] | None = None,
    **kwargs: Any,
) -> None:
    """pre_save: keep the stored values of the rule fields about to be
    written, for ``on_affinity_save`` to compare with (#119).

    Reads nothing for a new instance (no snapshot: every rule is
    synchronised), nor when ``update_fields`` names no rule field (an
    empty snapshot: nothing to synchronise). Otherwise one query reads
    the stored values of the rule fields being written. A row that
    cannot be found leaves no snapshot. A raw save (``loaddata``) takes
    none either: ``on_affinity_save`` leaves it alone (#122).
    """
    vars(instance).pop(_SNAPSHOT, None)
    if kwargs.get("raw") or instance._state.adding:
        return
    fields = _rule_fields(sender)
    if update_fields is not None:
        fields &= set(update_fields)
    names = sorted(fields)
    if not names:
        vars(instance)[_SNAPSHOT] = {}
        return
    stored = (
        _base_manager(sender)
        .using(using)
        .filter(pk=instance.pk)
        .values_list(*names)
        .first()
    )
    if stored is not None:
        vars(instance)[_SNAPSHOT] = dict(zip(names, stored))


def _changed_fields(
    model: type[Model], instance: Model, snapshot: dict[str, Any]
) -> set[str]:
    """The fields of *snapshot* whose saved value differs from the stored one.

    The saved value goes through the field's ``to_python()``, so that a
    value assigned in another type (``"5"`` to an ``IntegerField``)
    compares as the database returns it. A value ``to_python()`` refuses
    counts as changed: a needless resync costs queries, never wrong rows.
    """
    changed: set[str] = set()
    for name, stored in snapshot.items():
        field = _rule_field(model, name)
        try:
            saved = field.to_python(getattr(instance, name))
        except ValidationError:
            changed.add(name)
            continue
        if saved != stored:
            changed.add(name)
    return changed


def on_affinity_save(sender: type[Model], instance: Model, **kwargs: Any) -> None:
    """post_save: resynchronise the Affinity rows of the rules whose
    field changed (#119).

    Handles both roles independently — a model may declare rules
    (source) *and* be named as a target by another rule at the same
    time; both branches run when applicable. With the snapshot taken by
    ``on_affinity_pre_save``, only the rules matching on a changed field
    run, and a save that changes no rule field returns without a query.
    Without one (new instance, row not found), every rule runs.

    Closure invalidation (DD-018, #93), restricted to the shared=True
    channels of the rules that run: captures which ``(channel, value)``
    groups *instance* belonged to *before* the direct-row resync below,
    then again *after* — the union of both is exactly the set of groups
    whose derived pairs may now be stale (old value no longer connects
    through *instance*) or incomplete (new value may connect it to a
    fresh chain). Each affected group is brought in line with its direct
    rows (see ``_reclose_channel_values``).

    A raw save (``loaddata``, fixtures) writes no Affinity row: the
    objects it relates may not be loaded yet. ``rebuild_affinities()``
    restores the rows after a load (#122).
    """
    snapshot: dict[str, Any] | None = vars(instance).pop(_SNAPSHOT, None)
    if kwargs.get("raw"):
        return
    source_rules = list(_source_registry.get(sender, []))
    # A symmetric self rule's target side is written by its source branch (#109).
    target_rules = [
        (source_model, rule)
        for source_model, rule in _target_registry.get(sender, [])
        if not _is_symmetric_self_rule(source_model, rule)
    ]
    if snapshot is not None:
        changed = _changed_fields(sender, instance, snapshot)
        if not changed:
            return
        source_rules = [rule for rule in source_rules if rule.local_field in changed]
        target_rules = [
            (source_model, rule)
            for source_model, rule in target_rules
            if rule.target_field in changed
        ]

    channels = {rule.channel for rule in source_rules}
    channels |= {rule.channel for _, rule in target_rules}
    relevant_channels: AbstractSet[str] = (
        _shared_channels_for(sender) & channels if channels else frozenset()
    )
    old_pairs = (
        _instance_values_by_channel(instance, sender, relevant_channels)
        if relevant_channels
        else {}
    )

    for rule in source_rules:
        _sync_source_instance(instance, sender, rule)
    for source_model, rule in target_rules:
        _sync_target_instance(instance, sender, source_model, rule)

    if relevant_channels:
        new_pairs = _instance_values_by_channel(instance, sender, relevant_channels)
        _reclose_channel_values(_merge_channel_values(old_pairs, new_pairs))


def on_affinity_delete(sender: type[Model], instance: Model, **kwargs: Any) -> None:
    """post_delete: purge every Affinity row referencing the deleted
    instance, on either side, regardless of channel.

    Unconditional — does not consult the registry, since a deleted
    instance's rows must be purged even if it no longer resolves to a
    live rule (e.g. mid-refactor, or a target-only model).

    Closure invalidation (DD-018, #93): the ``(channel, value)`` groups
    *instance* belonged to must be captured *before* the purge below —
    once its rows are gone, there is no longer any record of what it
    was connected to. A bridging node's own direct rows never carry the
    derived pairs that depended on it (e.g. deleting ``P`` removes
    ``D-P``/``P-S`` but not the derived ``D-S`` row, which references
    only ``D`` and ``S``) — ``_reclose_channel_values`` wipes and
    recomputes each affected group so an unjustified derived pair is
    dropped, and one still reachable through an alternate pivot is
    recreated.
    """
    relevant_channels = _shared_channels_for(sender)
    old_pairs = (
        _instance_values_by_channel(instance, sender, relevant_channels)
        if relevant_channels
        else {}
    )

    ct = ContentType.objects.get_for_model(sender)
    Affinity.objects.filter(
        Q(content_type_a=ct, object_id_a=instance.pk)
        | Q(content_type_b=ct, object_id_b=instance.pk)
    ).delete()

    if old_pairs:
        _reclose_channel_values(old_pairs)


# =============================================================================
# Closure engine — derived-pair materialisation (DD-018, #88, v0.6.0).
#
# _recompute_shared_closure(channel, seed_instances=None)
#     The computation only — callable in isolation for testing (#92).
#     Does not itself decide *when* to run: invalidation wiring
#     (post_save/post_delete hooks calling this after the existing
#     DD-005 direct-row resync) is a separate concern (#93).
#
# Algorithm (#121): union-find over the consented pivots of one
# (channel, value) group, computed from its direct rows only. Pivots
# joined by a direct row form one component C; M(C) is C plus every
# direct neighbour of its pivots; every pair of M(C) not already direct
# is a justified derived pair. This is exactly what the fixed point of
# v0.6.0/v0.7.0 produced (DD-018): v-w was inferred when a path
# v - p1 - ... - pk - w had only pivots inside, and those pivots form
# one component whose M(C) holds v and w. A non-pivot node shared by two
# components belongs to both and does not join them. Never re-walks
# AffinityRule or compares field names on the pivot — correctness with
# respect to DD-004's "same shared value" requirement falls out of row
# equality on (channel, value), by construction.
#
# The result is applied as a difference: missing derived rows inserted,
# unjustified ones deleted, justified ones left untouched (they keep
# their primary keys). The rows always follow the state of the objects,
# whatever the derived rows held before.
#
# Restricted to channels with at least one genuine declared-rule
# junction (a model touched by more than one distinct AffinityRule
# under the channel, all consenting via shared=True — exactly the
# clade.E003 graph). A model matched by a *single* rule fanning out to
# several target instances (ordinary DD-005 behaviour — e.g. one
# Department matching several Projects sharing a region) is never
# mistaken for a chain, no matter how many rows it produces: the
# pivot restriction operates at the declared-rule (model) level, not
# by counting rows at the instance level.
#
# Two rows only ever join if they share the same `value` (DD-004:
# transitivity holds only on directly shared values) — each distinct
# value under `channel` is therefore an independent closure problem,
# processed separately.
# =============================================================================


def _consented_pivot_models(channel: str) -> frozenset[type[Model]]:
    """Models that are genuine declared-rule junctions under *channel*,
    read from the table built at ``ready()`` (see ``_build_tables``)."""
    return _pivot_models.get(channel, frozenset())


def _consented_pivot_content_type_ids(channel: str) -> set[int]:
    """``ContentType`` ids for ``_consented_pivot_models(channel)`` —
    the representation the closure below actually needs, since row
    endpoints are ``(content_type_id, object_id)`` tuples, not classes.
    """
    return {
        ContentType.objects.get_for_model(model).pk
        for model in _consented_pivot_models(channel)
    }


# One endpoint of a row, ``(content_type_id, object_id)``, and an
# unordered pair of endpoints stored in sorted order — the orientation a
# derived row is written in.
_Endpoint = tuple[int, int]
_Pair = tuple[_Endpoint, _Endpoint]

# The columns of a row the closure reads, in the order _group_difference()
# expects them.
_ROW_COLUMNS = (
    "pk",
    "content_type_a_id",
    "object_id_a",
    "content_type_b_id",
    "object_id_b",
    "is_derived",
)


def _closure_pairs(
    direct: AbstractSet[_Pair], pivot_content_type_ids: AbstractSet[int]
) -> set[_Pair]:
    """Return the derived pairs justified by the *direct* pairs of a group.

    Pivots (endpoints whose content type is in *pivot_content_type_ids*)
    joined by a direct pair are united into components (union-find). For
    each component, its pivots and their direct neighbours form one
    clique; the pairs of those cliques that are not already *direct* are
    the result. Pure: no query.

    *direct* holds pairs in sorted order; so does the result.
    """
    parent: dict[_Endpoint, _Endpoint] = {}

    def find(node: _Endpoint) -> _Endpoint:
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:  # path compression
            parent[node], node = root, parent[node]
        return root

    for a, b in direct:
        for node in (a, b):
            if node[0] in pivot_content_type_ids:
                parent.setdefault(node, node)
    for a, b in direct:
        if a in parent and b in parent:
            root_a, root_b = find(a), find(b)
            if root_a != root_b:
                parent[root_a] = root_b

    members: dict[_Endpoint, set[_Endpoint]] = {}
    for a, b in direct:
        if a in parent:
            members.setdefault(find(a), set()).update((a, b))
        if b in parent:
            members.setdefault(find(b), set()).update((a, b))

    justified: set[_Pair] = set()
    for component in members.values():
        ordered = sorted(component)
        for i, u in enumerate(ordered):
            for w in ordered[i + 1 :]:
                justified.add((u, w))
    return justified - direct


class _GroupDifference(NamedTuple):
    """What it takes to bring one group's derived rows in line."""

    unjustified: list[int]  # primary keys of derived rows to delete
    missing: set[_Pair]  # derived pairs to insert
    survivors: bool  # whether a derived row of the group stays


def _group_difference(
    rows: Iterable[tuple[Any, int, int, int, int, bool]],
    pivot_content_type_ids: AbstractSet[int],
) -> _GroupDifference:
    """Compare one ``(channel, value)`` group's rows with its closure.

    *rows* are ``(pk, content_type_a_id, object_id_a, content_type_b_id,
    object_id_b, is_derived)`` tuples; a direct row not stored yet has no
    pk (``rebuild_affinities()``). The justified pairs are computed
    from the direct rows only (``_closure_pairs``). Pure: no query. Shared
    by ``_close_one_value()`` and ``rebuild_affinities()`` (#122).
    """
    direct: set[_Pair] = set()
    derived: dict[_Pair, list[int]] = {}
    for pk, ct_a_id, obj_a, ct_b_id, obj_b, is_derived in rows:
        a, b = (ct_a_id, obj_a), (ct_b_id, obj_b)
        if a == b:  # defensive: self-loops are not expected to exist
            continue
        pair = (a, b) if a < b else (b, a)
        if is_derived:
            derived.setdefault(pair, []).append(pk)
        else:
            direct.add(pair)

    justified = _closure_pairs(direct, pivot_content_type_ids)
    unjustified = [
        pk for pair, pks in derived.items() if pair not in justified for pk in pks
    ]
    return _GroupDifference(
        unjustified=unjustified,
        missing=justified.difference(derived),
        survivors=not justified.isdisjoint(derived),
    )


def _derived_rows(channel: str, value: str, pairs: Iterable[_Pair]) -> list[Affinity]:
    """Unsaved derived rows of one group, in sorted orientation."""
    return [
        Affinity(
            content_type_a_id=ct_a_id,
            object_id_a=obj_a,
            content_type_b_id=ct_b_id,
            object_id_b=obj_b,
            channel=channel,
            value=value,
            is_derived=True,
        )
        for (ct_a_id, obj_a), (ct_b_id, obj_b) in pairs
    ]


def _close_one_value(channel: str, value: str, pivot_content_type_ids: set[int]) -> int:
    """Bring the derived rows of one ``(channel, value)`` group in line
    with its direct rows, and return the number of rows inserted.

    One read of the group as tuples (served by the ``(channel, value)``
    index, #118). The justified pairs are computed from the direct rows
    only (``_group_difference``); derived rows outside them are deleted —
    by primary key in ``in_chunks()`` lists, or with one ``DELETE`` on
    the group when none survives — and missing pairs are inserted. A
    justified derived row is left untouched. Idempotent: a closed group
    writes nothing (#92 acceptance).
    """
    using = router.db_for_write(Affinity)
    rows = Affinity.objects.filter(channel=channel, value=value).values_list(
        *_ROW_COLUMNS
    )
    difference = _group_difference(rows, pivot_content_type_ids)

    if difference.unjustified:
        if not difference.survivors:
            Affinity.objects.filter(
                channel=channel, value=value, is_derived=True
            ).delete()
        else:
            for chunk in in_chunks(difference.unjustified, using):
                Affinity.objects.filter(pk__in=chunk).delete()

    _bulk_create_affinities(_derived_rows(channel, value, difference.missing))
    return len(difference.missing)


def _values_for_instances(instances: Iterable[Model], channel: str) -> set[str]:
    """Distinct ``value`` strings that *instances* currently participate in
    under *channel* (direct or derived rows, either side)."""
    values: set[str] = set()
    for instance in instances:
        ct = ContentType.objects.get_for_model(type(instance))
        rows = Affinity.objects.filter(
            Q(content_type_a=ct, object_id_a=instance.pk)
            | Q(content_type_b=ct, object_id_b=instance.pk),
            channel=channel,
        ).values_list("value", flat=True)
        values.update(rows)
    return values


# =============================================================================
# Invalidation wiring (DD-018 §Invalidation, #93).
#
# Extends on_affinity_save/on_affinity_delete above — no new signal
# connections. Both invalidation triggers named in DD-018 (deleting a
# bridging node, changing a pivot's value away from the shared value)
# reduce to the same operation: bring every affected (channel, value)
# group's derived rows in line with the direct rows that remain,
# inserting what is missing and deleting what is no longer justified
# (#121; v0.6.0 and v0.7.0 wiped the group's derived rows and
# recreated them).
#
# _shared_channels_for()          Which of *model*'s channels can ever
#                                  need this (one lookup in the table
#                                  built at ready(), #120).
# _instance_values_by_channel()   channel -> {value, ...} snapshot for
#                                  one instance, at a point in time.
# _merge_channel_values()         Union several such snapshots.
# _reclose_channel_values()       Apply the closure to each (channel,
#                                  value) pair in a snapshot.
# =============================================================================


def _shared_channels_for(model: type[Model]) -> frozenset[str]:
    """Channels *model* participates in (as source or target) that have
    at least one genuine consented pivot (``_consented_pivot_models``)
    — the only channels where a save/delete on *model* could ever
    affect a derived row. Empty for the common case of a project with
    no declared-rule junction at all. Read from the table built at
    ``ready()`` (#120): the save/delete hot path is a single dict lookup.
    """
    return _shared_channels.get(model, frozenset())


def _instance_values_by_channel(
    instance: Model, model: type[Model], channels: AbstractSet[str]
) -> dict[str, set[str]]:
    """Snapshot: ``channel -> {value, ...}`` for *instance*, restricted
    to *channels*, from whatever ``Affinity`` rows reference it (either
    side, direct or derived) at the moment this is called. Callers take
    this snapshot both before and after a resync to see what changed.
    """
    if not channels:
        return {}
    ct = ContentType.objects.get_for_model(model)
    rows = Affinity.objects.filter(
        Q(content_type_a=ct, object_id_a=instance.pk)
        | Q(content_type_b=ct, object_id_b=instance.pk),
        channel__in=channels,
    ).values_list("channel", "value")

    result: dict[str, set[str]] = {}
    for channel, value in rows:
        result.setdefault(channel, set()).add(value)
    return result


def _merge_channel_values(
    *snapshots: dict[str, set[str]],
) -> dict[str, set[str]]:
    """Union several ``channel -> {value, ...}`` snapshots into one."""
    merged: dict[str, set[str]] = {}
    for snapshot in snapshots:
        for channel, values in snapshot.items():
            merged.setdefault(channel, set()).update(values)
    return merged


def _reclose_channel_values(pairs: dict[str, set[str]]) -> None:
    """Bring the derived rows of each ``(channel, value)`` group in
    *pairs* in line with its direct rows (``_close_one_value``).

    No dependency tracking exists between a derived row and the pivot
    that justified it, so each affected group is recomputed from its
    direct rows — both DD-018 invalidation triggers (bridging-node
    deletion, pivot value change) reduce to exactly this. Only the
    difference is written (#121). Each ``(channel, value)`` is an
    independent closure problem (DD-004: transitivity only holds on a
    directly shared value), so groups never interact with each other.
    """
    for channel, values in pairs.items():
        pivot_content_type_ids = _consented_pivot_content_type_ids(channel)
        if not pivot_content_type_ids:
            continue
        for value in values:
            _close_one_value(channel, value, pivot_content_type_ids)


# Called by no clade module: the entry point of the closure for tests (#92).
def _recompute_shared_closure(  # pyright: ignore[reportUnusedFunction]
    channel: str, seed_instances: Model | Iterable[Model] | None = None
) -> int:
    """Recompute the derived-pair closure for *channel* (DD-018, #92).

    Restricted to channels with at least one genuine consented pivot
    (see ``_consented_pivot_models``) — a channel with no such junction
    is left exactly as DD-005 already handles it: no derived rows,
    ever.

    ``seed_instances`` — a single node or an iterable of nodes — scopes
    the recomputation to the ``(channel, value)`` group(s) those
    instances currently participate in, rather than every value ever
    seen under *channel* (DD-018 §Invalidation: cost scales with
    component size, not with the whole channel). Omit it (``None``,
    the default) to recompute every value under *channel* in one call —
    the mode used here for direct, isolated testing; #93 wires the
    scoped mode into the post_save/post_delete invalidation path.

    Each group is brought in line with its direct rows, unjustified
    derived rows included (#121). Returns the number of new derived rows
    created (0 if the channel has no consented pivot, no seed value
    groups were found, or the closure was already complete).
    """
    pivot_content_type_ids = _consented_pivot_content_type_ids(channel)
    if not pivot_content_type_ids:
        return 0

    if seed_instances is not None:
        seeds = (
            [seed_instances]
            if isinstance(seed_instances, models.Model)
            else seed_instances
        )
        values = _values_for_instances(seeds, channel)
        if not values:
            return 0
    else:
        values = set(
            Affinity.objects.filter(channel=channel).values_list("value", flat=True)
        )

    return sum(
        _close_one_value(channel, value, pivot_content_type_ids) for value in values
    )


# =============================================================================
# Read side — affinities_of() / affinities_of_grouped() (#70).
#
# Affinity is inter-model by design (DD-005), so "the partner nodes" of a
# given node cannot in general be a single homogeneous QuerySet: a target
# model may be named by more than one source model under the same channel
# (channel uniqueness is per declaring model, not global — see
# TestAffinityChannelCollision in tests/test_affinity.py). Two entry
# points, not one flag-controlled function, so the return type never
# depends on the data found at runtime:
#
#   affinities_of(node, *, channel=None)          -> QuerySet[Model]
#       Single-model QuerySet. Raises HeterogeneousAffinityError if the
#       result would span more than one partner model.
#
#   affinities_of_grouped(node, *, channel=None)  -> dict[type[Model], QuerySet]
#       Never raises. One key per distinct partner model found.
#
# CladeNode.affinities()/affinities_grouped() and
# NodeManager.affinities_of()/affinities_of_grouped() are thin proxies
# onto these two functions (see clade/models.py, clade/managers.py).
# =============================================================================


class HeterogeneousAffinityError(Exception):
    """Raised by ``affinities_of()`` when partners span more than one model.

    Use ``affinities_of_grouped()`` instead when that is expected — e.g.
    two different source models reusing the same channel name toward the
    same target instance (DD-005: channel uniqueness is per declaring
    model, not global).
    """


def _rows_naming(
    node: Model, ct_self: ContentType, side: str, channel: str | None
) -> QuerySet[Affinity]:
    """Return the ``Affinity`` rows holding *node* on *side* (``"a"``/``"b"``).

    Internal — callers use ``affinities_of()``/``affinities_of_grouped()``.
    Unordered, so that it can serve in a ``UNION`` and as a subquery.
    """
    qs = Affinity.objects.filter(
        **{f"content_type_{side}": ct_self, f"object_id_{side}": node.pk}
    )
    if channel is not None:
        qs = qs.filter(channel=channel)
    return qs.order_by()


def _bulk_create_affinities(rows: list[Affinity]) -> None:
    """Insert *rows* in statements sized by the backend (#128).

    An empty list issues no query, as ``bulk_create([])`` does.
    """
    if not rows:
        return
    using = router.db_for_write(Affinity)
    Affinity.objects.using(using).bulk_create(
        rows, batch_size=insert_batch_size(Affinity, rows, using)
    )


def _default_manager(model: type[Model]):
    """Return *model*'s default manager."""
    return model._default_manager


def _base_manager(model: type[Model]):
    """Return *model*'s base manager, the one Django saves through."""
    return model._base_manager


def _model_label(model: type[Model]) -> str:
    """Return *model*'s ``app_label.ModelName`` label."""
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    return meta.label


def _rule_target_model_for_channel(node: Model, channel: str) -> type[Model] | None:
    """Resolve the declared target model for *node*'s own rule on
    *channel*, if *node*'s model declares one. Used only as a fallback
    to type an otherwise-empty result — see ``affinities_of()``.
    """
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = type(node)._meta  # type: ignore[reportAttributeAccessIssue]
    rules = getattr(meta, "affinity_rules", None)
    if not rules:
        return None
    for rule in rules:
        if rule.channel == channel:
            return rule.get_target_model()
    return None


def affinities_of_grouped(
    node: Model, *, channel: str | None = None
) -> dict[type[Model], QuerySet[Model]]:
    """Return ``{partner_model: QuerySet}`` for every partner of *node*.

    Never raises — the dict has one key per distinct model found on the
    "other side" of a matching ``Affinity`` row. In the common case
    (single declaring source, or a ``channel`` narrowing to one rule),
    the dict has exactly one key. Empty dict if *node* has no Affinity
    rows (optionally, for *channel*).

    One query finds the partner models (a ``UNION`` of the content types
    on the other side of *node*'s rows). Each returned ``QuerySet`` selects
    its partners through subqueries on ``Affinity``, never through a
    literal list of keys: a group of any size is one parameter, so the
    read cannot exceed a backend's variable or packet limit, and the
    ``QuerySet`` stays lazy and chainable for the caller. Chunking the
    key list instead (#128) would have meant a ``UNION`` of chunks, on
    which callers could no longer filter or order.
    """
    ct_self = ContentType.objects.get_for_model(type(node))
    as_a = _rows_naming(node, ct_self, "a", channel)
    as_b = _rows_naming(node, ct_self, "b", channel)

    partner_ct_ids = as_a.values_list("content_type_b", flat=True).union(
        as_b.values_list("content_type_a", flat=True)
    )

    result: dict[type[Model], QuerySet[Model]] = {}
    for ct_id in sorted(set(partner_ct_ids)):
        partner_model = ContentType.objects.get_for_id(ct_id).model_class()
        if partner_model is None:
            continue  # Stale ContentType (model removed) — skip defensively.
        partners = Q(
            pk__in=as_a.filter(content_type_b=ct_id).values("object_id_b")
        ) | Q(pk__in=as_b.filter(content_type_a=ct_id).values("object_id_a"))
        result[partner_model] = _default_manager(partner_model).filter(partners)
    return result


def affinities_of(node: Model, *, channel: str | None = None) -> QuerySet[Model]:
    """Return a single ``QuerySet`` of *node*'s Affinity partners.

    Raises ``HeterogeneousAffinityError`` if the matching rows reference
    more than one distinct partner model — use
    ``affinities_of_grouped()`` in that case instead.

    When no matching row exists, the result is an empty QuerySet. Its
    model is inferred from *node*'s own declared rule for *channel* when
    possible (giving a correctly-typed empty QuerySet); if that cannot
    be determined (no ``channel``, or *node* declares no matching rule —
    e.g. *node* is a passive target with no Affinity rows yet), an empty
    ``Affinity`` QuerySet is returned as a documented fallback. This is
    behaviourally indistinguishable from any other empty QuerySet for
    iteration, ``.exists()``, ``.count()``, etc. — only ``.model``
    reports ``Affinity`` rather than the (undeterminable) partner type.
    """
    grouped = affinities_of_grouped(node, channel=channel)

    if len(grouped) > 1:
        labels = ", ".join(_model_label(m) for m in grouped)
        where = f" on channel {channel!r}" if channel else ""
        raise HeterogeneousAffinityError(
            f"affinities_of({node!r}{where}) spans more than one partner "
            f"model ({labels}) — use affinities_of_grouped() instead."
        )

    if grouped:
        return next(iter(grouped.values()))

    if channel is not None:
        target_model = _rule_target_model_for_channel(node, channel)
        if target_model is not None:
            return _default_manager(target_model).none()

    return Affinity.objects.none()
