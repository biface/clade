# =============================================================================
# clade/management/commands/clade_rebuild.py — manage.py clade_rebuild (#122).
#
#   manage.py clade_rebuild [--model app_label.Model ...] [--check] [--prune]
#
# Rebuilds the paths of every concrete CladeNode model (or of the models
# named with --model), then the Affinity rows of the declared rules and
# their closure (clade.rebuild). --check writes nothing, prints the same
# report and exits with status 1 on any drift, so that it can run in CI.
# --prune also deletes the orphan Affinity rows, which a rebuild otherwise
# reports and keeps: run --check first to see them.
#
# Refs: DT-020 (#107), #122
# =============================================================================

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError

from clade._discovery import iter_installed_subclasses
from clade.fields import PathLengthError
from clade.models import CladeNode
from clade.rebuild import AffinityReport, PathReport, rebuild_affinities, rebuild_paths

if TYPE_CHECKING:
    from django.core.management.base import CommandParser
    from django.db.models import Model


def _label(model: type[Model]) -> str:
    """``app_label.ModelName`` of *model*."""
    # Without django-stubs, Model has no _meta (the metaclass sets it).
    meta = model._meta  # type: ignore[reportAttributeAccessIssue]
    return meta.label


class Command(BaseCommand):
    """``manage.py clade_rebuild``: rebuild or check paths and Affinity rows."""

    help = (
        "Rebuild the paths of CladeNode models and the Affinity rows of the "
        "declared rules, or check them with --check (exit status 1 on drift)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Declare ``--model``, ``--check`` and ``--prune``."""
        parser.add_argument(
            "--model",
            action="append",
            dest="models",
            metavar="APP_LABEL.MODEL",
            help="Limit to this CladeNode model (repeatable).",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help="Write nothing; report the drift and exit with status 1 if any.",
        )
        parser.add_argument(
            "--prune",
            action="store_true",
            help=(
                "Also delete orphan Affinity rows (rows no declared rule "
                "produces). Every model only; run --check first."
            ),
        )

    def handle(
        self,
        *args: Any,
        models: list[str] | None = None,
        check: bool = False,
        prune: bool = False,
        **options: Any,
    ) -> None:
        """Rebuild (or check) the paths of each model, then the Affinity rows.

        Raises:
            CommandError: on incompatible options, an unknown model, a
                path that cannot be rebuilt, or any drift under ``--check``
                (exit status 1).
        """
        if check and prune:
            raise CommandError(
                "--check writes nothing: it cannot be used with --prune."
            )
        if prune and models:
            raise CommandError(
                "--prune needs every model: it cannot be used with --model."
            )

        selected = [self._resolve(label) for label in models] if models else None
        tree_models = selected or sorted(
            set(iter_installed_subclasses(CladeNode)), key=_label
        )

        drift = False
        for model in tree_models:
            try:
                report = rebuild_paths(model, check=check)
            except (ValueError, PathLengthError) as exc:
                raise CommandError(str(exc)) from exc
            self._paths(report, check)
            drift = drift or report.drift

        affinities = rebuild_affinities(selected, check=check, prune=prune)
        self._affinities(affinities, check)
        drift = drift or affinities.drift

        if check and drift:
            raise CommandError("Drift found.", returncode=1)
        self.stdout.write("No drift." if not drift else "Rebuilt.")

    def _resolve(self, label: str) -> type[CladeNode]:
        """Return the ``CladeNode`` model named *label*, or raise ``CommandError``."""
        try:
            model = apps.get_model(label)
        except (LookupError, ValueError) as exc:
            raise CommandError(f"Unknown model {label!r}.") from exc
        if not issubclass(model, CladeNode):
            raise CommandError(f"{label} is not a CladeNode model.")
        return model

    def _paths(self, report: PathReport, check: bool) -> None:
        """Write the path report of one model."""
        verb = "to rewrite" if check else "rewritten"
        headroom = "-" if report.headroom is None else str(report.headroom)
        changed = report.drifted if check else report.written
        self.stdout.write(
            f"Paths {_label(report.model)}: {report.nodes} nodes, "
            f"{changed} {verb}, depth {report.depth}, headroom {headroom}"
        )
        if report.unreached:
            self.stdout.write(
                f"  not reached from a root (parent cycle or missing parent): "
                f"{len(report.unreached)}, pk {_sample(report.unreached)}"
            )
        if report.too_long:
            self.stdout.write(
                f"  longer than max_length: {len(report.too_long)}, "
                f"pk {_sample(report.too_long)}"
            )

    def _affinities(self, report: AffinityReport, check: bool) -> None:
        """Write the channels that drifted and the orphan rows."""
        for channel, counts in sorted(report.channels.items()):
            if not counts.drift:
                continue
            self.stdout.write(
                f"Affinity {channel!r}: direct {counts.direct_missing} missing, "
                f"{counts.direct_stale} stale; derived {counts.derived_missing} "
                f"missing, {counts.derived_stale} stale; orphans {counts.orphans}"
            )
        orphans = sum(counts.orphans for counts in report.channels.values())
        if report.pruned:
            self.stdout.write(f"Orphan Affinity rows deleted: {report.pruned}")
        elif orphans and not check:
            self.stdout.write(
                f"Orphan Affinity rows kept: {orphans} (delete them with --prune)"
            )


def _sample(keys: Sequence[Any]) -> str:
    """The first ten of *keys*, comma-separated, for the report."""
    shown = ", ".join(str(key) for key in keys[:10])
    return shown + (", ..." if len(keys) > 10 else "")
