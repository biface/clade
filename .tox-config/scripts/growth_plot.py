# =============================================================================
# .tox-config/scripts/growth_plot.py — Figures of the growth-curve analysis.
#
# Optional part of growth.py (#112): renders the fits it computed, never
# computes one itself. Needs matplotlib, installed only by `tox -e growth`
# (.tox-config/requirements/growth.txt), so that the project's own
# environments stay free of it.
#
# One SVG per engine and operation, two panels sharing N (log-log):
#   left   time: measured minimum (marker), bar up to the median, and the
#          curve of the retained class over the measured range;
#   right  SQL statements of the untimed run.
# Series are the tree shapes (or the Affinity group), each with a fixed
# colour and marker so that identity never rests on colour alone. In a
# comparison, the baseline is hollow and dashed, the final run filled and
# solid.
#
# SVGs are reproducible: fixed hash salt, no date in the metadata, text
# kept as text. Regenerating a figure from the same report gives the same
# file, so a committed figure only changes when its data does.
#
# Refs: DD-020 (#107), #112, #123
# =============================================================================

from __future__ import annotations

import math
from pathlib import Path
from typing import Sequence

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
from growth import INSUFFICIENT, Comparison, Fit, fmt_formula, predict  # noqa: E402
from matplotlib.ticker import FuncFormatter, LogLocator  # noqa: E402

# Categorical slots 1-3 (validated: CVD separation and normal-vision floor
# pass on white; contrast below 3:1 for slots 2-3 is relieved by markers,
# the legend and the Markdown table next to every figure).
_STYLE = {
    "chain": ("#257de0", "o"),
    "flat": ("#f47230", "s"),
    "balanced": ("#00b894", "^"),
    "direct": ("#257de0", "o"),
    "closure": ("#257de0", "o"),
}
_ORDER = ("chain", "flat", "balanced", "direct", "closure")
_INK = "#1f1f1f"
_MUTED = "#6b6b6b"
_GRID = "#e6e6e6"

matplotlib.rcParams.update(
    {
        "svg.hashsalt": "clade-growth",
        "svg.fonttype": "none",
        "font.size": 9,
        "axes.edgecolor": _MUTED,
        "axes.labelcolor": _INK,
        "axes.titlecolor": _INK,
        "xtick.color": _MUTED,
        "ytick.color": _MUTED,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "legend.frameon": False,
    }
)


def _tick(seconds: float, _pos=None) -> str:
    """Compact time label: 500 µs, 2 ms, 10 s."""
    for unit, scale in (("s", 1.0), ("ms", 1e-3), ("µs", 1e-6)):
        if seconds >= scale:
            return f"{seconds / scale:g} {unit}"
    return f"{seconds / 1e-9:g} ns"


def _geomspace(lo: float, hi: float, count: int = 60) -> list[float]:
    step = (math.log(hi) - math.log(lo)) / (count - 1)
    return [math.exp(math.log(lo) + i * step) for i in range(count)]


def _shape_key(fit: Fit) -> int:
    shape = fit.series.shape
    return _ORDER.index(shape) if shape in _ORDER else len(_ORDER)


def _draw(time_ax, query_ax, fit: Fit, *, hollow: bool, run: str | None) -> None:
    color, marker = _STYLE.get(fit.series.shape, (_INK, "o"))
    ns = [p.n for p in fit.series.points]
    mins = [p.time for p in fit.series.points]
    spread = [max(p.median - p.time, 0.0) for p in fit.series.points]
    face = "white" if hollow else color
    line = "--" if hollow else "-"
    # A curve fitted on less than two decades is drawn dotted: shown, not
    # to be read as a class.
    curve_line = ":" if fit.label == INSUFFICIENT else line
    name = fit.series.shape if run is None else f"{fit.series.shape}, {run}"

    xs = _geomspace(ns[0], ns[-1])
    curve = [predict(fit, x) for x in xs]
    if all(y > 0 for y in curve):
        time_ax.plot(xs, curve, curve_line, color=color, linewidth=1.5, zorder=2)
    time_ax.errorbar(
        ns,
        mins,
        yerr=[[0.0] * len(ns), spread],
        fmt=marker,
        markersize=6,
        markerfacecolor=face,
        markeredgecolor=color,
        markeredgewidth=1.5,
        ecolor=color,
        elinewidth=1,
        capsize=0,
        zorder=3,
        label=f"{name} — {fit.label}: {fmt_formula(fit)}",
    )

    queries = [p.queries for p in fit.series.points]
    if all(isinstance(q, int) and q > 0 for q in queries):
        query_ax.plot(
            ns,
            queries,
            line,
            marker=marker,
            markersize=5,
            markerfacecolor=face,
            markeredgecolor=color,
            color=color,
            linewidth=1.5,
            label=name,
        )


def _figure(engine: str, op: str):
    fig, (time_ax, query_ax) = plt.subplots(
        1, 2, figsize=(10, 4.2), gridspec_kw={"width_ratios": [3, 2]}
    )
    for ax in (time_ax, query_ax):
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.grid(True, which="major", color=_GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        ax.set_xlabel("N")
    time_ax.set_ylabel("time (minimum over rounds)")
    time_ax.yaxis.set_major_formatter(FuncFormatter(_tick))
    time_ax.yaxis.set_minor_formatter(FuncFormatter(lambda v, _: ""))
    query_ax.set_ylabel("SQL statements")
    time_ax.set_title(f"{op} — {engine}", loc="left", fontsize=10)
    query_ax.set_title("queries", loc="left", fontsize=10)
    return fig, time_ax, query_ax


def _save(fig, time_ax, path: Path) -> None:
    low, high = time_ax.get_ylim()
    if low > 0 and math.log10(high / low) < 2:
        # Under two decades a log axis shows one or two labels at most.
        time_ax.yaxis.set_major_locator(LogLocator(subs=(1.0, 2.0, 5.0)))
    handles, labels = time_ax.get_legend_handles_labels()
    if handles:
        fig.legend(
            handles,
            labels,
            loc="lower left",
            bbox_to_anchor=(0.01, -0.02),
            ncol=1,
            fontsize=8,
            labelcolor=_INK,
        )
    fig.tight_layout(rect=(0, 0.02 + 0.042 * len(handles), 1, 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, format="svg", metadata={"Date": None})
    plt.close(fig)


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in text)


def write_figures(fits: Sequence[Fit], directory: Path, prefix: str) -> list[Path]:
    """One SVG per (engine, operation) of a single run."""
    written = []
    groups: dict[tuple[str, str], list[Fit]] = {}
    for fit in fits:
        groups.setdefault((fit.series.engine, fit.series.op), []).append(fit)
    for (engine, op), group in sorted(groups.items()):
        fig, time_ax, query_ax = _figure(engine, op)
        for fit in sorted(group, key=_shape_key):
            _draw(time_ax, query_ax, fit, hollow=False, run=None)
        path = directory / f"{_slug(prefix)}-{engine}-{_slug(op)}.svg"
        _save(fig, time_ax, path)
        written.append(path)
    return written


def write_comparison(
    rows: Sequence[Comparison], directory: Path, prefix: str
) -> list[Path]:
    """One SVG per (engine, operation): baseline hollow/dashed, final solid."""
    written = []
    groups: dict[tuple[str, str], list[Comparison]] = {}
    for row in rows:
        groups.setdefault((row.key[0], row.key[1]), []).append(row)
    for (engine, op), group in sorted(groups.items()):
        fig, time_ax, query_ax = _figure(engine, op)
        for row in sorted(
            group, key=lambda r: _ORDER.index(r.key[2]) if r.key[2] in _ORDER else 99
        ):
            if row.baseline is not None:
                _draw(time_ax, query_ax, row.baseline, hollow=True, run="baseline")
            if row.final is not None:
                _draw(time_ax, query_ax, row.final, hollow=False, run="final")
        path = directory / f"{_slug(prefix)}-{engine}-{_slug(op)}.svg"
        _save(fig, time_ax, path)
        written.append(path)
    return written
