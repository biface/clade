# =============================================================================
# clade/checks.py — django.core.checks registrations for Affinity and for
# the path field and parent foreign key of CladeNode models.
#
# clade.E001   channel must be unique within a single model's
#              affinity_rules list (DD-005 §Declaration).
# clade.E002   local_field/target_field must be one of an explicit
#              allowlist of scalar field types (DD-005 §Constraints,
#              amended — see comment on #5).
# clade.E003   symmetric shared=True consent required to let a model
#              act as a pivot for declared-rule graph closure under a
#              given channel (DD-018 §Guard against accidental chaining).
# clade.E006   a model at a consenting junction of a channel takes part in
#              it through one field only: through two, one pair of its
#              nodes can be due in two (channel, value) groups, which
#              clade_affinity_unique_pair refuses (#143).
#
# clade.W001   the path field or the ``parent`` foreign key lacks an
#              attribute clade relies on (DT-020). Judged on attributes,
#              not on how the field was written.
# clade.E004   the path field is renamed but ``Meta.ordering`` still names
#              "path", typically inherited from CladeNode.Meta (DT-020).
# clade.E005   the ``parent`` foreign key's ``on_delete`` is not one of
#              CASCADE, ADOPT, PROTECT, RESTRICT: clade cannot maintain the
#              paths for any other value, Django 6.1's DB_* options
#              included (DA-021).
#
# All checks fail (or warn) at `manage.py check` / CI startup — never
# silently at write time or from instance data. Registered from
# CladeConfig.ready() via django.core.checks.register().
#
# Refs: DD-005 (#5, amendment: field-type allowlist), DD-018 (#88),
#       DT-020 (#107), DA-021 (#133), #116, #139, #143
# =============================================================================

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any, cast

from django.core.checks import Error, Warning
from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured
from django.db import models

from clade.deletion import ADOPT

if TYPE_CHECKING:
    from django.apps import AppConfig
    from django.db.models import Model

    from clade.affinity import AffinityRule
    from clade.fields import LtreeField

# Allowlist, not a blacklist (DD-005 amendment): an unrecognised or future
# field type is rejected by default rather than silently accepted.
_ALLOWED_FIELD_TYPES: tuple[str, ...] = (
    "CharField",
    "TextField",
    "SlugField",
    "EmailField",
    "URLField",
    "GenericIPAddressField",
    "UUIDField",
    "IntegerField",
    "SmallIntegerField",
    "BigIntegerField",
    "PositiveIntegerField",
    "PositiveSmallIntegerField",
    "PositiveBigIntegerField",
    "BooleanField",
    "DateField",
    "DateTimeField",
    "TimeField",
    "DurationField",
    "DecimalField",
)


def _label(model: type[Model]) -> str:
    """Return *model*'s ``app_label.ModelName`` label."""
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    return meta.label


def _iter_affinity_declaring_models() -> (
    Iterator[tuple[type[Model], list[AffinityRule]]]
):
    """Yield every concrete CladeNode subclass declaring affinity_rules."""
    from clade._discovery import iter_concrete_subclasses
    from clade.models import CladeNode

    for model in iter_concrete_subclasses(CladeNode):
        # Without django-stubs, Model has no _meta (the metaclass sets it).
        meta = model._meta  # type: ignore[reportAttributeAccessIssue]
        rules: list[AffinityRule] | None = getattr(meta, "affinity_rules", None)
        if rules:
            yield model, rules


def check_affinity_channel_uniqueness(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[Error]:
    """clade.E001 — channel must be unique within one model's affinity_rules.

    Uniqueness is per declaring model, not global: two different source
    models may reuse the same channel name (DD-005).
    """
    errors: list[Error] = []
    for model, rules in _iter_affinity_declaring_models():
        seen: dict[str, int] = {}
        for rule in rules:
            seen[rule.channel] = seen.get(rule.channel, 0) + 1
        duplicates = [channel for channel, count in seen.items() if count > 1]
        model_label = _label(model)
        for channel in duplicates:
            errors.append(
                Error(
                    f"Duplicate Affinity channel {channel!r} in "
                    f"{model_label}.Meta.affinity_rules.",
                    hint=(
                        "Each channel must be unique within a single "
                        "model's affinity_rules list, even across "
                        "different target models."
                    ),
                    obj=model,
                    id="clade.E001",
                )
            )
    return errors


def check_affinity_field_types(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[Error]:
    """clade.E002 — local_field/target_field must be on the scalar allowlist.

    Checks both sides of every rule: the declaring model's local_field,
    and the resolved target model's target_field. Both are validated
    independently — an allowed local_field paired with a disallowed
    target_field (or vice versa) is still an error.
    """
    errors: list[Error] = []
    for model, rules in _iter_affinity_declaring_models():
        for rule in rules:
            errors.extend(_check_field(model, rule.local_field, rule, model))
            try:
                target_model = rule.get_target_model()
            except LookupError:
                # Unresolvable `to` is out of scope for E002 — a separate,
                # not-yet-implemented check would cover that case.
                continue
            errors.extend(_check_field(model, rule.target_field, rule, target_model))
    return errors


def _check_field(
    declaring_model: type[Model],
    field_name: str,
    rule: AffinityRule,
    field_owner_model: type[Model],
) -> list[Error]:
    """clade.E002 for one field of a rule: its type must be allowlisted.

    *field_owner_model* holds *field_name* (the declaring model for
    ``local_field``, the target model for ``target_field``). A field that
    does not resolve is left to other checks: no error here.
    """
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = field_owner_model._meta  # type: ignore[reportAttributeAccessIssue]
    try:
        field = meta.get_field(field_name)
    except Exception:
        # Unresolvable field name is out of scope for E002 — a missing/
        # misspelled field is a distinct error class, not a type error.
        return []

    field_type = type(field).__name__
    if field_type in _ALLOWED_FIELD_TYPES:
        return []

    return [
        Error(
            f"AffinityRule channel {rule.channel!r} on "
            f"{_label(declaring_model)} references "
            f"{meta.label}.{field_name}, a "
            f"{field_type} — not an allowed Affinity field type.",
            hint=(
                "local_field/target_field must be one of: "
                + ", ".join(_ALLOWED_FIELD_TYPES)
                + ". ManyToManyField, FileField/ImageField, BinaryField, "
                "JSONField, FloatField and ForeignKey/OneToOneField are "
                "explicitly excluded (see amendment on issue #5)."
            ),
            obj=declaring_model,
            id="clade.E002",
        )
    ]


def _iter_affinity_edges() -> Iterator[tuple[type[Model], type[Model], AffinityRule]]:
    """Yield ``(source_model, target_model, rule)`` for every resolvable rule.

    One edge per declared ``AffinityRule`` whose ``to`` resolves to a real
    model. Unresolvable ``to`` (``LookupError``) is skipped, same as
    ``clade.E002`` — a separate, not-yet-implemented check would cover a
    dangling reference.
    """
    for model, rules in _iter_affinity_declaring_models():
        for rule in rules:
            try:
                target_model = rule.get_target_model()
            except LookupError:
                continue
            yield model, target_model, rule


# A declared rule with its two models: (source, target, rule).
_Edge = tuple[type["Model"], type["Model"], "AffinityRule"]


def _junctions() -> Iterator[tuple[str, type[Model], list[_Edge]]]:
    """Yield ``(channel, model, edges)`` for every junction of the rules.

    For each ``channel`` name, the graph of edges (declaring model <->
    resolved target model) carrying that name. A model with more than one
    incident rule under the name is a junction; *edges* are those rules.
    Shared by ``clade.E003`` and ``clade.E006``.
    """
    edges_by_channel: dict[str, list[_Edge]] = {}
    for source, target, rule in _iter_affinity_edges():
        edges_by_channel.setdefault(rule.channel, []).append((source, target, rule))

    for channel, edges in edges_by_channel.items():
        incident: dict[type[Model], list[_Edge]] = {}
        for edge in edges:
            source, target, _rule = edge
            incident.setdefault(source, []).append(edge)
            incident.setdefault(target, []).append(edge)

        for model, model_edges in incident.items():
            # Deduplicate: a rule targeting its own declaring model under
            # this channel is appended to `incident[model]` twice (once
            # as source, once as target) — dedupe by rule identity so a
            # single self-referencing edge is never mistaken for a
            # junction of degree 2.
            unique_edges = list(
                {
                    id(rule): (source, target, rule)
                    for source, target, rule in model_edges
                }.values()
            )
            if len(unique_edges) > 1:
                yield channel, model, unique_edges


def check_affinity_shared_channel_consent(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[Error]:
    """clade.E003 — symmetric ``shared=True`` consent for channel reuse.

    Following declared-rule chains at closure time (DD-018) introduces a
    naming-collision risk: two ``AffinityRule``s declared independently
    can reuse the same ``channel`` name for unrelated purposes and, if
    they share a common model as an endpoint, silently form a chain
    nobody intended.

    For a given ``channel`` name, build the graph of edges (declaring
    model <-> resolved target model) carrying that name. Any model with
    degree > 1 in that graph is a junction: the chain through it is
    rejected unless **every** incident ``AffinityRule`` carries
    ``shared=True`` — one-sided consent still fails. Two edges sharing a
    channel name with no common model are never flagged, ``shared`` or
    not: only a genuine junction triggers this check.

    Schema/declaration-time only — built entirely from
    ``Meta.affinity_rules`` across the app registry, never from instance
    data or ``value``.
    """
    errors: list[Error] = []
    for channel, model, edges in _junctions():
        if all(rule.shared for _, _, rule in edges):
            continue

        model_label = _label(model)
        edge_descriptions = ", ".join(
            f"{_label(src)}->{_label(tgt)} (shared={rule.shared!r})"
            for src, tgt, rule in edges
        )
        errors.append(
            Error(
                f"{model_label} is a junction for Affinity channel "
                f"{channel!r} (edges: {edge_descriptions}) but not "
                "every incident AffinityRule has shared=True.",
                hint=(
                    "Declared-rule graph closure (DD-018) only "
                    f"chains through {model_label} under channel "
                    f"{channel!r} if every AffinityRule touching it "
                    "under that name sets shared=True — one-sided "
                    "consent is rejected."
                ),
                obj=model,
                id="clade.E003",
            )
        )
    return errors


def check_affinity_shared_channel_fields(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[Error]:
    """clade.E006 — one field per model at a consenting junction (#143).

    A model takes part in a rule through ``local_field`` when it declares
    the rule and through ``target_field`` when the rule names it. At a
    junction where every rule consents (``clade.E003`` passes), the closure
    pivots on the model's nodes (DD-018). If the model takes part through
    two fields, a node sits in the ``(channel, value)`` group of each of
    its values, and two nodes joined by a pivot in each group are due the
    same derived pair twice: ``clade_affinity_unique_pair`` (#66) refuses
    the second row, and the save that completes it raises
    ``IntegrityError``.

    A junction without full consent is left to ``clade.E003``: the closure
    never pivots on it. Declaration-time only, like ``clade.E003``.
    """
    errors: list[Error] = []
    for channel, model, edges in _junctions():
        if not all(rule.shared for _, _, rule in edges):
            continue

        fields: set[str] = set()
        for source, target, rule in edges:
            if source is model:
                fields.add(rule.local_field)
            if target is model:
                fields.add(rule.target_field)
        if len(fields) <= 1:
            continue

        model_label = _label(model)
        field_list = ", ".join(repr(name) for name in sorted(fields))
        errors.append(
            Error(
                f"{model_label} takes part in the shared Affinity channel "
                f"{channel!r} through several fields ({field_list}): a pair "
                "of its nodes can be due in two value groups, which the "
                "Affinity table cannot store.",
                hint=(
                    f"Match {model_label} on one field in every AffinityRule "
                    f"touching it under channel {channel!r}, or give the "
                    "rules distinct channel names."
                ),
                obj=model,
                id="clade.E006",
            )
        )
    return errors


# =============================================================================
# Path field and parent foreign key (DT-020, #116)
# =============================================================================


def _iter_cladenode_models() -> Iterator[type[Model]]:
    """Yield every concrete CladeNode subclass."""
    from clade._discovery import iter_concrete_subclasses
    from clade.models import CladeNode

    yield from iter_concrete_subclasses(CladeNode)


def _resolve_path_field(model: type[Model]) -> LtreeField | None:
    """Return the model's path field, or ``None`` if it cannot be resolved.

    A model with zero or several ``LtreeField`` raises
    ``ImproperlyConfigured`` at its first hierarchy operation; the checks
    below leave that case to runtime.
    """
    from clade.fields import get_path_field

    try:
        return get_path_field(model)
    except ImproperlyConfigured:
        return None


def check_path_fields(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[Warning]:
    """clade.W001 — path field and ``parent`` with their canonical attributes.

    clade relies on these attributes, whatever the field's length, name,
    ``on_delete`` or ``related_name``:

    - path field: ``blank=True``, ``editable=False``, ``db_index=True``;
    - ``parent``: a ``ForeignKey`` to the model itself, ``null=True``,
      ``blank=True``.

    Cosmetic attributes (``verbose_name``, ``help_text``) are ignored, so a
    hand-written field with the canonical attributes passes. The factories
    ``lineage()`` and ``descent()`` always produce them.
    """
    warnings: list[Warning] = []
    for model in _iter_cladenode_models():
        label = _label(model)

        path_field = _resolve_path_field(model)
        if path_field is not None:
            # db_index is set by Field.__init__ but django-stubs does not
            # declare it: read through getattr(), as an ignore would have to
            # name three rules (access, unknown member, unknown variable).
            indexed: bool = getattr(path_field, "db_index")
            missing = [
                attribute
                for attribute, ok in (
                    ("blank=True", path_field.blank),
                    ("editable=False", not path_field.editable),
                    ("db_index=True", indexed),
                )
                if not ok
            ]
            if missing:
                warnings.append(
                    Warning(
                        f"{label}.{path_field.name} is the path field but "
                        f"lacks {', '.join(missing)}.",
                        hint=(
                            f"Declare it with {path_field.name} = "
                            f"lineage(max_length={path_field.max_length}) "
                            "(clade.fields.lineage)."
                        ),
                        obj=model,
                        id="clade.W001",
                    )
                )

        problem = _parent_problem(model)
        if problem:
            warnings.append(
                Warning(
                    f"{label}.parent {problem}.",
                    hint=(
                        "Declare it with parent = descent() or "
                        "descent(on_delete=ADOPT) (clade.fields.descent)."
                    ),
                    obj=model,
                    id="clade.W001",
                )
            )
    return warnings


def _parent_problem(model: type[Model]) -> str:
    """Describe what makes ``model.parent`` non-canonical, or return ``""``."""
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    try:
        field = meta.get_field("parent")
    except FieldDoesNotExist:
        return "is missing"
    if not isinstance(field, models.ForeignKey):
        return "is not a ForeignKey"
    # A ForeignKey always has its remote field; without django-stubs it
    # reads as optional.
    remote = field.remote_field
    if remote.model is not field.model:  # type: ignore[reportOptionalMemberAccess]
        return "is not a foreign key to the model itself"
    missing = [
        attribute
        for attribute, ok in (("null=True", field.null), ("blank=True", field.blank))
        if not ok
    ]
    if missing:
        return f"lacks {', '.join(missing)}"
    return ""


def check_path_ordering(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[Error]:
    """clade.E004 — a renamed path field must not be ordered on as "path".

    ``CladeNode.Meta.ordering`` is ``["path"]``. A model that renames the
    path field and inherits ``Meta`` from ``CladeNode`` still orders on
    "path": Django reports ``models.E015`` when no field has that name, and
    orders on the wrong field silently when another field has it. Ascending
    and descending entries are both reported.
    """
    errors: list[Error] = []
    for model in _iter_cladenode_models():
        path_field = _resolve_path_field(model)
        if path_field is None or path_field.name == "path":
            continue
        meta = model._meta  # type: ignore[reportAttributeAccessIssue]
        ordering = meta.ordering or []
        if not any(
            isinstance(entry, str) and entry.lstrip("-") == "path" for entry in ordering
        ):
            continue
        label = meta.label
        errors.append(
            Error(
                f"{label} renames its path field to {path_field.name!r} but "
                f"Meta.ordering still names 'path': {list(ordering)!r}.",
                hint=(
                    f"Order on the renamed field: ordering = "
                    f"[{path_field.name!r}] in {model.__name__}.Meta."
                ),
                obj=model,
                id="clade.E004",
            )
        )
    return errors


# =============================================================================
# on_delete of the parent foreign key (DA-021, #139)
# =============================================================================

# Allowlist, compared by identity: CASCADE leaves no descendant, ADOPT
# rewrites the paths it changes, PROTECT and RESTRICT refuse a deletion
# that would leave a descendant behind. Every other value, Django's DB_*
# options included, is refused, whatever the Django release.
_ACCEPTED_ON_DELETE = (models.CASCADE, ADOPT, models.PROTECT, models.RESTRICT)
_ACCEPTED_ON_DELETE_NAMES = "CASCADE, ADOPT, PROTECT or RESTRICT"


def _on_delete_name(on_delete: object) -> str:
    """Name an ``on_delete`` value as it is written in a model.

    ``SET(...)`` returns a new function on each call; its ``deconstruct``
    gives the written form, ``SET(None)`` for instance.
    """
    deconstruct = getattr(on_delete, "deconstruct", None)
    if callable(deconstruct):
        path, args, _kwargs = cast(
            "tuple[str, Sequence[object], dict[str, object]]", deconstruct()
        )
        name = path.rpartition(".")[2]
        return f"{name}({', '.join(map(repr, args))})" if args else name
    return getattr(on_delete, "__name__", repr(on_delete))


def check_parent_on_delete(
    app_configs: Sequence[AppConfig] | None, **kwargs: Any
) -> list[Error]:
    """clade.E005 — the ``parent`` foreign key's ``on_delete`` is accepted.

    clade maintains the paths for ``CASCADE``, ``ADOPT``, ``PROTECT`` and
    ``RESTRICT`` only. ``SET_NULL``, ``SET_DEFAULT``, ``SET(...)`` and
    ``DO_NOTHING`` would leave paths to recompute row by row or stale, and
    the ``DB_*`` options run in the database, without the signals clade
    relies on.

    A ``parent`` that is missing or is not a ``ForeignKey`` is left to
    ``clade.W001``.
    """
    errors: list[Error] = []
    for model in _iter_cladenode_models():
        meta = model._meta  # type: ignore[reportAttributeAccessIssue]
        try:
            field = meta.get_field("parent")
        except FieldDoesNotExist:
            continue
        remote = field.remote_field
        if not isinstance(field, models.ForeignKey) or remote is None:
            continue
        # A ForeignKey's remote field is a ManyToOneRel, which carries
        # on_delete; django-stubs types it as the ForeignObject base.
        on_delete = getattr(remote, "on_delete", None)
        if any(on_delete is accepted for accepted in _ACCEPTED_ON_DELETE):
            continue
        label = meta.label
        errors.append(
            Error(
                f"{label}.parent is declared with "
                f"on_delete={_on_delete_name(on_delete)}, for which clade "
                "cannot maintain the paths.",
                hint=(
                    f"Use {_ACCEPTED_ON_DELETE_NAMES}: "
                    "parent = descent(on_delete=...) (clade.fields.descent)."
                ),
                obj=model,
                id="clade.E005",
            )
        )
    return errors
