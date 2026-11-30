#!/usr/bin/env python3
# =============================================================================
# .tox-config/scripts/growth.py — Growth-curve analysis of benchmark runs.
#
# Reads the pytest-benchmark JSON written by the benchmark suite
# (tests/benchmarks/, #111) and, per operation x shape x engine, fits how
# the time grows with N:
#
#   power        log t = a + k log N           (slope k, R² in log space)
#   logarithmic  t = a + b log N               (R² in linear space)
#   exponential  log t = a + c N               (R² in log space)
#   approximation t = a + b N^k                (constant plus power term,
#                                               the form of most real costs)
#
# and retains a class: constant, logarithmic, linear, polynomial (k),
# exponential. Writes Markdown tables (one run, or a baseline/final
# comparison) and, with --plots, one SVG figure per operation
# (growth_plot.py, needs matplotlib: run through `tox -e growth`).
#
# Standard library only, apart from the optional figures.
#
# Usage:
#   python .tox-config/scripts/growth.py RUN.json [RUN2.json ...]
#   python .tox-config/scripts/growth.py --compare BASE.json FINAL.json
#   options: --stat min|median   --output FILE.md   --plots DIR
#
# Limits (also printed under every table):
#   - a class needs at least two decades of N; a shorter series is
#     reported as "insufficient range" with its exponent;
#   - points under 50 µs are flagged: caches and timer resolution
#     dominate them;
#   - constant and logarithmic are decided on the growth over the whole
#     range; linear and polynomial on the exponent k of the approximation
#     a + b N^k, i.e. with the fixed cost a set apart (the slope of the
#     last decade mixes both terms wherever the fixed cost still weighs);
#     the global exponent and the last-decade exponent are reported too;
#   - exponential is retained conservatively (it must beat both the power
#     law and the approximation by a factor 2): a mild exponential may read
#     as a polynomial of high degree, which still flags it;
#   - thresholds are calibrated on ±5 % noise over 500 seeds per class; at
#     ±10 %, a slow logarithm (+40 % over the range) and a noisy constant
#     can no longer be told apart. Sub-millisecond operations measured on
#     a busy machine can be noisier than that.
#
# Refs: DD-020 (#107), #111, #112, #123
# =============================================================================

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

#: Version of the benchmark report contract written by tests/benchmarks/.
SCHEMA = 1

#: Exponent band read as constant, and half-width of the band read as linear.
K_CONSTANT = 0.15
K_LINEAR = 0.15

#: The exponential model wins when its log-space error is below this
#: fraction of both the power law's and the approximation's.
EXP_RATIO = 0.5

#: Growth over the measured range below which a series is constant, and
#: above which a slowly rising one is logarithmic.
LOG_MIN_GROWTH = 1.25

#: Minimum R² of the logarithmic model for a logarithmic class.
LOG_MIN_R2 = 0.8

#: Above this global exponent a slow rise is read as a power law, not as
#: logarithmic. Over 2 to 2.5 decades, N^0.25 and log N cannot be told apart.
LOG_MAX_K = 0.3

#: Minimum span of N, in decades, for a class to be retained.
MIN_DECADES = 2.0

#: Points faster than this are flagged as cache- and timer-dominated.
FAST_POINT = 50e-6

#: The approximation keeps a power term only if it brings the log-space
#: error below this fraction of a constant's; otherwise it is a constant.
#: Without it, a flat but noisy series gets fits like 1e-12 · N^3.
APPROX_GAIN = 0.8

#: Exponents tried for the approximation t = a + b N^k.
K_GRID = tuple(round(0.05 + 0.01 * i, 2) for i in range(296))  # 0.05 .. 3.00

INSUFFICIENT = "insufficient range"


class ReportError(ValueError):
    """A benchmark report that this script cannot read."""


# -----------------------------------------------------------------------------
# Data
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Point:
    n: int
    time: float
    median: float
    queries: int | None = None
    rows: int | None = None


@dataclass
class Series:
    op: str
    shape: str
    engine: str
    points: list[Point] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.engine, self.op, self.shape)


def load_reports(paths: Iterable[Path | str], stat: str = "min") -> dict:
    """Read benchmark reports into series keyed by (engine, op, shape).

    Several reports may be merged (e.g. one per engine); the same
    (engine, op, shape, n) twice is an error, since the script would have
    to pick one silently.
    """
    if stat not in ("min", "median"):
        raise ReportError(f"unknown statistic {stat!r} (min or median)")
    series: dict[tuple[str, str, str], Series] = {}
    for path in paths:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ReportError(f"{path}: {exc}") from exc
        clade = data.get("machine_info", {}).get("clade", {})
        if clade.get("bench_schema") != SCHEMA:
            raise ReportError(
                f"{path}: machine_info.clade.bench_schema is "
                f"{clade.get('bench_schema')!r}, expected {SCHEMA} "
                "(report not written by tests/benchmarks/)"
            )
        engine = clade.get("engine") or "unknown"
        for bench in data.get("benchmarks", []):
            info = bench.get("extra_info", {})
            stats = bench.get("stats", {})
            try:
                key = (engine, info["op"], info["shape"])
                point = Point(
                    n=int(info["n"]),
                    time=float(stats[stat]),
                    median=float(stats["median"]),
                    queries=info.get("queries"),
                    rows=info.get("rows"),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise ReportError(
                    f"{path}: benchmark {bench.get('name')!r} lacks {exc}"
                ) from exc
            entry = series.setdefault(key, Series(key[1], key[2], engine))
            if any(p.n == point.n for p in entry.points):
                raise ReportError(
                    f"{path}: {engine} {key[1]}[{key[2]}] N={point.n} appears twice"
                )
            entry.points.append(point)
    for entry in series.values():
        entry.points.sort(key=lambda p: p.n)
    return series


# -----------------------------------------------------------------------------
# Least squares
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    slope: float
    intercept: float
    r2: float


def r_squared(ys: Sequence[float], predicted: Sequence[float]) -> float:
    """Coefficient of determination; 1.0 for an exactly fitted flat series."""
    mean = sum(ys) / len(ys)
    ss_tot = sum((y - mean) ** 2 for y in ys)
    ss_res = sum((y - p) ** 2 for y, p in zip(ys, predicted))
    if ss_tot == 0.0:
        return 1.0 if ss_res <= 1e-24 else 0.0
    return 1.0 - ss_res / ss_tot


def linear_fit(
    xs: Sequence[float], ys: Sequence[float], weights: Sequence[float] | None = None
) -> Line:
    """Weighted least squares y = intercept + slope * x."""
    w = list(weights) if weights is not None else [1.0] * len(xs)
    sw = sum(w)
    mx = sum(wi * x for wi, x in zip(w, xs)) / sw
    my = sum(wi * y for wi, y in zip(w, ys)) / sw
    sxx = sum(wi * (x - mx) ** 2 for wi, x in zip(w, xs))
    sxy = sum(wi * (x - mx) * (y - my) for wi, x, y in zip(w, xs, ys))
    slope = sxy / sxx if sxx else 0.0
    intercept = my - slope * mx
    predicted = [intercept + slope * x for x in xs]
    return Line(slope, intercept, r_squared(ys, predicted))


def log_rmse(times: Sequence[float], predicted: Sequence[float]) -> float:
    """Root mean square of log(predicted / measured); inf if a prediction <= 0."""
    if any(p <= 0 for p in predicted):
        return math.inf
    return math.sqrt(
        sum(math.log(p / t) ** 2 for p, t in zip(predicted, times)) / len(times)
    )


# -----------------------------------------------------------------------------
# Models
# -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Approximation:
    """t = a + b N^k, fitted on relative error."""

    a: float
    b: float
    k: float
    error: float  # log-space RMSE

    def __call__(self, n: float) -> float:
        return self.a + self.b * n**self.k


def approximate(ns: Sequence[int], times: Sequence[float]) -> Approximation:
    """Best t = a + b N^k with a, b >= 0, k in K_GRID.

    For each k the fit is linear in (a, b); weights 1/t² make it minimise
    relative, not absolute, error, so the small N count as much as the
    large ones. Negative coefficients are replaced by the one-term fit.
    A power term is kept only if it beats the constant fit by
    ``APPROX_GAIN``.
    """
    weights = [1.0 / t**2 for t in times]
    level = sum(w * t for w, t in zip(weights, times)) / sum(weights)
    constant = Approximation(level, 0.0, 0.0, log_rmse(times, [level] * len(times)))
    best: Approximation | None = None
    for k in K_GRID:
        xs = [n**k for n in ns]
        line = linear_fit(xs, times, weights)
        a, b = line.intercept, line.slope
        if a < 0 or b < 0:
            # One-term fallbacks: pure power (a = 0) or constant (b = 0).
            b0 = sum(w * x * t for w, x, t in zip(weights, xs, times)) / sum(
                w * x * x for w, x in zip(weights, xs)
            )
            candidates = [(0.0, max(b0, 0.0))]
            candidates.append(
                (sum(w * t for w, t in zip(weights, times)) / sum(weights), 0.0)
            )
        else:
            candidates = [(a, b)]
        for ca, cb in candidates:
            predicted = [ca + cb * x for x in xs]
            error = log_rmse(times, predicted)
            if best is None or error < best.error - 1e-12:
                best = Approximation(ca, cb, k, error)
    assert best is not None
    # An exponent on the edge of the grid is a bound, not a measure: the
    # term is shaped by one point (typically noise on the last one).
    if best.k >= K_GRID[-1] or best.error >= APPROX_GAIN * constant.error:
        return constant
    return best


@dataclass(frozen=True)
class Fit:
    series: Series
    decades: float
    k: float  # global power-law exponent
    k_tail: float  # exponent over the last decade
    r2_power: float
    r2_log: float
    r2_exp: float
    error_power: float
    error_log: float
    error_exp: float
    log_model: Line  # t = intercept + slope ln N
    exp_model: Line  # ln t = intercept + slope N
    approximation: Approximation
    queries_k: float | None
    label: str  # retained class

    @property
    def n_min(self) -> int:
        return self.series.points[0].n

    @property
    def n_max(self) -> int:
        return self.series.points[-1].n

    @property
    def fast_points(self) -> list[int]:
        return [p.n for p in self.series.points if p.time < FAST_POINT]


def exponent(ns: Sequence[int], values: Sequence[float]) -> float:
    """Slope of log(value) on log(N)."""
    return linear_fit([math.log(n) for n in ns], [math.log(v) for v in values]).slope


def classify_values(
    ns: Sequence[int], times: Sequence[float]
) -> tuple[str, dict[str, float]]:
    """Class of a measured series, with the numbers it was decided on."""
    log_n = [math.log(n) for n in ns]
    log_t = [math.log(t) for t in times]

    power = linear_fit(log_n, log_t)
    log_model = linear_fit(log_n, times)
    exp_model = linear_fit([float(n) for n in ns], log_t)

    error_power = log_rmse(
        times, [math.exp(power.intercept + power.slope * x) for x in log_n]
    )
    error_log = log_rmse(
        times, [log_model.intercept + log_model.slope * x for x in log_n]
    )
    error_exp = log_rmse(
        times, [math.exp(exp_model.intercept + exp_model.slope * n) for n in ns]
    )

    tail = [i for i, n in enumerate(ns) if n * 10 >= ns[-1]]
    k_tail = (
        exponent([ns[i] for i in tail], [times[i] for i in tail])
        if len(tail) >= 2
        else power.slope
    )
    decades = math.log10(ns[-1] / ns[0]) if len(ns) > 1 else 0.0
    numbers = {
        "k": power.slope,
        "k_tail": k_tail,
        "decades": decades,
        "r2_power": power.r2,
        "r2_log": log_model.r2,
        "r2_exp": exp_model.r2,
        "error_power": error_power,
        "error_log": error_log,
        "error_exp": error_exp,
        "log_slope": log_model.slope,
        "log_intercept": log_model.intercept,
        "exp_slope": exp_model.slope,
        "exp_intercept": exp_model.intercept,
    }

    approximation = approximate(ns, times)
    numbers["error_approximation"] = approximation.error
    if len(ns) < 3 or decades < MIN_DECADES - 1e-9:
        return INSUFFICIENT, numbers
    exp_growth = math.exp(exp_model.slope * (ns[-1] - ns[0]))
    # A fixed cost followed by a linear one (flat, then rising) is convex in
    # log-log, like an exponential: the exponential must also beat the
    # approximation a + b N^k, which describes that case.
    if (
        exp_growth >= LOG_MIN_GROWTH
        and error_exp < EXP_RATIO * error_power
        and error_exp < EXP_RATIO * approximation.error
    ):
        return "exponential", numbers
    log_low = log_model.intercept + log_model.slope * log_n[0]
    log_high = log_model.intercept + log_model.slope * log_n[-1]
    log_grows = (
        log_model.slope > 0 and log_low > 0 and log_high / log_low >= LOG_MIN_GROWTH
    )
    # Constant and logarithmic are decided on the whole range: the last
    # decade holds only three points of the default grid, too few to tell
    # a slope of 0.1 from 0.2 under noise.
    growth = (ns[-1] / ns[0]) ** power.slope
    if growth < LOG_MIN_GROWTH and k_tail < 0.5:
        return "constant", numbers
    # A logarithm is a trend the log model follows closely; a flat series
    # whose noise happens to clear the growth factor is not.
    if log_grows and power.slope < LOG_MAX_K and log_model.r2 >= LOG_MIN_R2:
        return "logarithmic", numbers
    # Growth exponent: the k of a + b N^k, i.e. with the fixed cost a set
    # apart. The slope of the last decade would mix both terms wherever the
    # fixed cost still weighs there (the chain, a few hundred levels deep).
    k_growth = approximation.k if approximation.b > 0 else 0.0
    numbers["k_growth"] = k_growth
    if k_growth < K_CONSTANT:
        return "constant", numbers
    if abs(k_growth - 1.0) <= K_LINEAR:
        return "linear", numbers
    return f"polynomial (k ≈ {k_growth:.2f})", numbers


def fit_series(series: Series) -> Fit:
    ns = [p.n for p in series.points]
    times = [p.time for p in series.points]
    label, num = classify_values(ns, times)
    queries = [p.queries for p in series.points]
    queries_k = (
        exponent(ns, [float(q) for q in queries])  # type: ignore[arg-type]
        if len(ns) > 1 and all(isinstance(q, int) and q > 0 for q in queries)
        else None
    )
    return Fit(
        series=series,
        decades=num["decades"],
        k=num["k"],
        k_tail=num["k_tail"],
        r2_power=num["r2_power"],
        r2_log=num["r2_log"],
        r2_exp=num["r2_exp"],
        error_power=num["error_power"],
        error_log=num["error_log"],
        error_exp=num["error_exp"],
        log_model=Line(num["log_slope"], num["log_intercept"], num["r2_log"]),
        exp_model=Line(num["exp_slope"], num["exp_intercept"], num["r2_exp"]),
        approximation=approximate(ns, times),
        queries_k=queries_k,
        label=label,
    )


def level(fit: Fit) -> float:
    """Typical time of a constant series: geometric mean of its points."""
    times = [p.time for p in fit.series.points]
    return math.exp(sum(math.log(t) for t in times) / len(times))


def predict(fit: Fit, n: float) -> float:
    """Curve drawn for a fit: the model of its class, else the approximation."""
    if fit.label == "constant":
        return level(fit)
    if fit.label == "logarithmic":
        return fit.log_model.intercept + fit.log_model.slope * math.log(n)
    if fit.label == "exponential":
        return math.exp(fit.exp_model.intercept + fit.exp_model.slope * n)
    return fit.approximation(n)


def fit_all(series: dict) -> list[Fit]:
    return [fit_series(series[key]) for key in sorted(series)]


# -----------------------------------------------------------------------------
# Formatting
# -----------------------------------------------------------------------------


def fmt_time(seconds: float) -> str:
    if seconds < 0:
        return "−" + fmt_time(-seconds)
    if seconds >= 1:
        return f"{seconds:.2f} s"
    if seconds >= 1e-3:
        return f"{seconds * 1e3:.2f} ms"
    return f"{seconds * 1e6:.0f} µs"


def fmt_n(n: int) -> str:
    return f"{n:,}"


def fmt_formula(fit: Fit) -> str:
    """The curve of the retained class, in readable units."""
    if fit.label == "constant":
        return fmt_time(level(fit))
    if fit.label == "logarithmic":
        a, b = fit.log_model.intercept, fit.log_model.slope
        sign = "+" if a >= 0 else "−"
        return f"{fmt_time(b)} · ln N {sign} {fmt_time(abs(a))}"
    if fit.label == "exponential":
        return f"e^({fit.exp_model.intercept:.2f} + {fit.exp_model.slope:.2e} · N) s"
    a = fit.approximation
    if a.b == 0:
        return fmt_time(a.a)
    term = f"{a.b:.2e} · N^{a.k:.2f} s"
    return term if a.a == 0 else f"{fmt_time(a.a)} + {term}"


def fmt_queries(fit: Fit) -> str:
    first, last = fit.series.points[0].queries, fit.series.points[-1].queries
    if first is None or last is None:
        return "—"
    if fit.queries_k is None:
        return f"{first} → {last}"
    shape = "constant" if abs(fit.queries_k) < 0.01 else f"k {fit.queries_k:.2f}"
    return f"{first:,} → {last:,} ({shape})"


LIMITS = (
    "Classes need at least two decades of N. Constant and logarithmic are "
    "decided on the growth over the whole range; linear and polynomial on "
    "the exponent of the approximation a + b·N^k, fixed cost set apart. "
    "*k* is the power-law exponent over the whole range, *k (last decade)* "
    "over N ≥ N max / 10. "
    "Points under 50 µs (marked †) are dominated by caches and timer "
    "resolution. Times are the minimum over the rounds of each measurement."
)


def _engines(fits: Iterable[Fit]) -> list[str]:
    return sorted({f.series.engine for f in fits})


def markdown_report(fits: Sequence[Fit], title: str = "Growth curves") -> str:
    lines = [f"## {title}", ""]
    for engine in _engines(fits):
        lines += [
            f"### {engine}",
            "",
            "| Operation | Shape | N | Time at N max | k | k (last decade) "
            "| R² power | R² log | R² exp | Approximation | Queries | Class |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for f in fits:
            if f.series.engine != engine:
                continue
            fast = " †" if f.fast_points else ""
            lines.append(
                f"| `{f.series.op}` | {f.series.shape} "
                f"| {fmt_n(f.n_min)}–{fmt_n(f.n_max)} "
                f"| {fmt_time(f.series.points[-1].time)}{fast} "
                f"| {f.k:.2f} | {f.k_tail:.2f} "
                f"| {f.r2_power:.3f} | {f.r2_log:.3f} | {f.r2_exp:.3f} "
                f"| {fmt_formula(f)} | {fmt_queries(f)} | {f.label} |"
            )
        lines.append("")
    lines += [LIMITS, ""]
    return "\n".join(lines)


@dataclass(frozen=True)
class Comparison:
    key: tuple[str, str, str]
    baseline: Fit | None
    final: Fit | None
    n: int | None  # largest N measured in both runs
    ratio: float | None  # final / baseline time at that N
    only_baseline: tuple[int, ...]
    only_final: tuple[int, ...]


def compare(baseline: dict, final: dict) -> list[Comparison]:
    result = []
    for key in sorted(set(baseline) | set(final)):
        b, f = baseline.get(key), final.get(key)
        bn = {p.n: p for p in b.points} if b else {}
        fn = {p.n: p for p in f.points} if f else {}
        common = sorted(set(bn) & set(fn))
        n = common[-1] if common else None
        ratio = fn[n].time / bn[n].time if n is not None else None
        result.append(
            Comparison(
                key=key,
                baseline=fit_series(b) if b else None,
                final=fit_series(f) if f else None,
                n=n,
                ratio=ratio,
                only_baseline=tuple(sorted(set(bn) - set(fn))),
                only_final=tuple(sorted(set(fn) - set(bn))),
            )
        )
    return result


def markdown_comparison(
    rows: Sequence[Comparison], title: str = "Baseline vs final"
) -> str:
    lines = [f"## {title}", ""]
    for engine in sorted({r.key[0] for r in rows}):
        lines += [
            f"### {engine}",
            "",
            "| Operation | Shape | N | Baseline | Final | Final / baseline "
            "| Class (baseline → final) | Queries (baseline → final) | Unmatched N |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            if r.key[0] != engine:
                continue
            _, op, shape = r.key
            b, f = r.baseline, r.final

            def at(fit: Fit | None) -> str:
                if fit is None or r.n is None:
                    return "—"
                return fmt_time(next(p.time for p in fit.series.points if p.n == r.n))

            def queries_at(fit: Fit | None) -> str:
                if fit is None or r.n is None:
                    return "—"
                q = next(p.queries for p in fit.series.points if p.n == r.n)
                return "—" if q is None else f"{q:,}"

            unmatched = []
            if r.only_baseline:
                unmatched.append(
                    "baseline only: " + ", ".join(map(fmt_n, r.only_baseline))
                )
            if r.only_final:
                unmatched.append("final only: " + ", ".join(map(fmt_n, r.only_final)))
            lines.append(
                f"| `{op}` | {shape} | {fmt_n(r.n) if r.n else '—'} "
                f"| {at(b)} | {at(f)} "
                f"| {f'{r.ratio:.2f}' if r.ratio is not None else '—'} "
                f"| {b.label if b else '—'} → {f.label if f else '—'} "
                f"| {queries_at(b)} → {queries_at(f)} "
                f"| {'; '.join(unmatched) or '—'} |"
            )
        lines.append("")
    lines += [LIMITS, ""]
    return "\n".join(lines)


# -----------------------------------------------------------------------------
# Command line
# -----------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Growth-curve analysis of clade benchmark reports (#112)."
    )
    parser.add_argument(
        "reports", nargs="*", type=Path, help="benchmark JSON report(s)"
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        type=Path,
        metavar=("BASELINE", "FINAL"),
        help="compare two runs instead of analysing one",
    )
    parser.add_argument("--stat", choices=("min", "median"), default="min")
    parser.add_argument(
        "--output", type=Path, help="write the Markdown here, not stdout"
    )
    parser.add_argument(
        "--plots",
        type=Path,
        metavar="DIR",
        help="write one SVG per operation and engine (needs matplotlib: tox -e growth)",
    )
    parser.add_argument(
        "--prefix",
        default=None,
        help="file name prefix of the figures (default: stem of the report)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if bool(args.reports) == bool(args.compare):
        parser.error("give either report(s) or --compare BASELINE FINAL")

    plot = None
    if args.plots is not None:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import growth_plot as plot  # noqa: PLC0415 — optional dependency
        except ImportError as exc:
            parser.error(
                f"--plots needs matplotlib ({exc}); run it through `tox -e growth`"
            )

    try:
        if args.compare:
            base, final = (load_reports([p], args.stat) for p in args.compare)
            rows = compare(base, final)
            text = markdown_comparison(rows)
            prefix = args.prefix or f"{args.compare[0].stem}-vs-{args.compare[1].stem}"
            if plot:
                plot.write_comparison(rows, args.plots, prefix)
        else:
            fits = fit_all(load_reports(args.reports, args.stat))
            text = markdown_report(fits)
            prefix = args.prefix or args.reports[0].stem
            if plot:
                plot.write_figures(fits, args.plots, prefix)
    except ReportError as exc:
        print(f"growth.py: {exc}", file=sys.stderr)
        return 2

    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
