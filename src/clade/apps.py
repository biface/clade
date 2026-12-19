# =============================================================================
# clade/apps.py — Django application configuration.
#
# Module-level: registers "affinity_rules" as a recognised Meta option
# (see _register_affinity_rules_meta_option below) — must run before any
# models.py is imported, hence at module load time, not inside ready().
#
# CladeConfig.ready() wires two independent signal sets:
#
#   1. Path maintenance (clade/signals.py) — on all concrete CladeNode
#      subclasses. Uses two mechanisms:
#        - class_prepared   Catches subclasses defined *after* ready() runs
#                            (dynamic models, test factories, etc.).
#        - iter_concrete_subclasses
#                            Connects to subclasses already loaded at
#                            startup.
#
#   2. Affinity maintenance (clade/affinity.py) — delegated entirely to
#      clade.affinity.register_affinity_signals(), which owns its own
#      registry-building and signal-wiring logic (DD-005 §Maintenance).
#
# dispatch_uid prevents duplicate connections if the app is reloaded.
#
# Refs: DD-005 (#5), DQ-009 (#9), DD-013 (#40), DT-020 (#107), DA-021 (#133),
#       #44, #116, #139, #143
# =============================================================================

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.apps import AppConfig

if TYPE_CHECKING:
    from django.db.models import Model


def _register_affinity_rules_meta_option() -> None:
    """Register ``affinity_rules`` as a recognised ``Meta`` option.

    Django validates ``class Meta`` contents against a closed list
    (the module-level ``django.db.models.options.DEFAULT_NAMES`` tuple)
    and raises ``TypeError`` for any unrecognised attribute.
    ``affinity_rules`` is not a built-in Django Meta option, so without
    this patch, any user model declaring it (per DD-005's documented
    syntax, "à la Meta.constraints") would fail at class-definition time.

    Safe to run exactly once, at module import time (not inside
    ``ready()``): Django imports every installed app's ``apps.py`` (to
    discover its ``AppConfig``) *before* importing any app's
    ``models.py`` — this patch is therefore guaranteed to be in place
    before any model using ``Meta.affinity_rules`` is defined, regardless
    of ``clade``'s position in ``INSTALLED_APPS``.

    This relies on an undocumented Django internal (the module-level
    ``DEFAULT_NAMES`` tuple, not a public API) — a known point of
    fragility to re-verify on Django version upgrades (see DQ-009
    progressive support matrix).
    """
    from django.db.models import options

    if "affinity_rules" not in options.DEFAULT_NAMES:
        options.DEFAULT_NAMES = options.DEFAULT_NAMES + ("affinity_rules",)


_register_affinity_rules_meta_option()


class CladeConfig(AppConfig):
    """Application configuration of clade: wires signals and system checks."""

    name = "clade"
    # Without django-stubs, AppConfig.default_auto_field reads as a
    # cached_property.
    default_auto_field = (
        "django.db.models.BigAutoField"  # type: ignore[reportAssignmentType]
    )

    def ready(self) -> None:
        """Connect the path and Affinity signals, register the system checks.

        Runs once the app registry is loaded, so that every concrete
        ``CladeNode`` subclass and every ``Meta.affinity_rules`` is known.
        """
        from django.core.checks import register as register_check
        from django.db.models.signals import class_prepared, post_delete, post_save

        from clade._discovery import iter_concrete_subclasses
        from clade.affinity import register_affinity_signals
        from clade.checks import (
            check_affinity_channel_uniqueness,
            check_affinity_field_types,
            check_affinity_shared_channel_consent,
            check_affinity_shared_channel_fields,
            check_parent_on_delete,
            check_path_fields,
            check_path_ordering,
        )
        from clade.models import CladeNode
        from clade.signals import on_cladenode_delete, on_cladenode_save

        def connect(model: type[Model]) -> None:
            """Register path-maintenance signals for one concrete model."""
            # Without django-stubs, Model has no _meta (the metaclass sets it).
            meta = model._meta  # type: ignore[reportAttributeAccessIssue]
            uid = meta.label  # e.g. "myapp.Department"
            post_save.connect(
                on_cladenode_save,
                sender=model,
                dispatch_uid=f"clade.signals.save.{uid}",
                weak=False,
            )
            post_delete.connect(
                on_cladenode_delete,
                sender=model,
                dispatch_uid=f"clade.signals.delete.{uid}",
                weak=False,
            )

        def on_class_prepared(sender: type[Model], **kwargs: Any) -> None:
            """Connect signals when a new CladeNode subclass is declared."""
            if sender is CladeNode or not issubclass(sender, CladeNode):
                return
            # A class without _meta is skipped; without django-stubs, Model
            # declares no _meta anyway (the metaclass sets it).
            meta = getattr(sender, "_meta", None)
            if meta is not None and not meta.abstract:
                connect(sender)

        # 1. Future subclasses (dynamic models, test factories).
        # weak=False: on_class_prepared is local to ready(); a weak reference
        # would be collected as soon as ready() returns, leaving models
        # declared afterwards without path maintenance (found with #116).
        class_prepared.connect(
            on_class_prepared,
            dispatch_uid="clade.class_prepared",
            weak=False,
        )

        # 2. Concrete subclasses already loaded at startup.
        for model in iter_concrete_subclasses(CladeNode):
            connect(model)

        # 3. Affinity maintenance — independent registry/signal set (DD-005).
        register_affinity_signals()

        # 4. Affinity checks — clade.E001 (channel uniqueness), clade.E002
        #    (field-type allowlist), clade.E003 (shared-channel consent,
        #    DD-018), clade.E006 (one field per model at a consenting
        #    junction, #143). Run at `manage.py check` / CI startup.
        # Each check function returns Error(..., id="clade.EXXX") objects —
        # register() itself takes no id kwarg, only optional tags.
        register_check(check_affinity_channel_uniqueness)
        register_check(check_affinity_field_types)
        register_check(check_affinity_shared_channel_consent)
        register_check(check_affinity_shared_channel_fields)

        # 5. Path field and parent checks — clade.W001 (canonical
        #    attributes), clade.E004 (renamed path field still ordered on
        #    "path"), DT-020 (#116).
        register_check(check_path_fields)
        register_check(check_path_ordering)

        # 6. on_delete of the parent foreign key — clade.E005 (DA-021, #139).
        register_check(check_parent_on_delete)
