# =============================================================================
# tests/test_growth.py — Growth-curve analysis script (#112).
#
# The script lives in .tox-config/scripts/ (not a package): it is loaded
# from its path. Synthetic series of known class carry ±5 % multiplicative
# noise from fixed seeds, so every run sees the same values.
#
# The figures (growth_plot.py) need matplotlib, installed only by
# `tox -e growth`: their tests are skipped elsewhere.
#
# Refs: DD-020 (#107), #111, #112
# =============================================================================

from __future__ import annotations

import importlib.util
import json
import math
import random
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent / ".tox-config" / "scripts"


def _load(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before execution: dataclasses resolve their module there.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


growth = _load("growth")

GRID = [100, 316, 1_000, 3_162, 10_000, 31_623, 100_000]
CHAIN = [3, 10, 32, 100, 316]
SEEDS = range(50)

CURVES = {
    "constant": (lambda n: 2e-3, "constant"),
    "logarithmic": (lambda n: 1e-3 * (1 + math.log(n)), "logarithmic"),
    "linear": (lambda n: 3e-6 * n, "linear"),
    "quadratic": (lambda n: 1e-9 * n * n, "polynomial"),
    "exponential": (lambda n: 1e-4 * math.exp(n / 8_000), "exponential"),
    # Constant term dominating the small N, linear term the large ones.
    "constant_plus_linear": (lambda n: 1e-3 + 0.1 * n / 100_000, "linear"),
    "square_root": (lambda n: 1e-5 * n**0.5, "polynomial"),
}


def _noisy(curve, seed: int, noise: float = 0.05) -> list[float]:
    rng = random.Random(seed)
    return [curve(n) * (1 + rng.uniform(-noise, noise)) for n in GRID]


# -----------------------------------------------------------------------------
# Classification
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(CURVES))
def test_known_class_recovered_under_noise(name):
    curve, expected = CURVES[name]
    labels = {growth.classify_values(GRID, _noisy(curve, seed))[0] for seed in SEEDS}
    assert all(label.startswith(expected) for label in labels), labels


def test_polynomial_reports_its_exponent():
    label, numbers = growth.classify_values(GRID, [1e-9 * n * n for n in GRID])
    assert label == "polynomial (k ≈ 2.00)"
    assert numbers["k"] == pytest.approx(2.0)


def test_class_decided_on_growth_exponent():
    """a + bN: the global exponent is sub-linear, the growing term linear."""
    times = [1e-3 + 0.1 * n / 100_000 for n in GRID]
    label, numbers = growth.classify_values(GRID, times)
    assert numbers["k"] < 0.85
    assert numbers["k_growth"] == pytest.approx(1.0, abs=0.05)
    assert label == "linear"


@pytest.mark.parametrize("seed", SEEDS)
def test_fixed_cost_still_weighing_in_last_decade(seed):
    """The chain shape: a fixed cost comparable to the linear term up to the
    last decade. Its slope there is about 0.7; the class must stay linear,
    and a convex log-log curve must not read as exponential."""
    rng = random.Random(seed)
    times = [(4e-4 + 1.2e-5 * n) * (1 + rng.uniform(-0.05, 0.05)) for n in CHAIN]
    label, numbers = growth.classify_values(CHAIN, times)
    assert numbers["k_tail"] < 0.85
    assert label == "linear"


def test_exponent_on_grid_edge_is_not_a_growth():
    """Flat series with one high last point: no N^3 term, a constant."""
    times = [7e-4, 8e-4, 7e-4, 8e-4, 7e-4, 7e-4, 1.3e-3]
    fit = growth.approximate(GRID, times)
    assert fit.b == 0.0


def test_short_range_is_insufficient():
    """The chain on MariaDB: 3 to 32, one decade."""
    ns = [3, 10, 32]
    label, numbers = growth.classify_values(ns, [3e-6 * n for n in ns])
    assert label == growth.INSUFFICIENT
    assert numbers["k"] == pytest.approx(1.0)


def test_r2_of_each_model_in_its_own_space():
    _, numbers = growth.classify_values(GRID, [3e-6 * n for n in GRID])
    assert numbers["r2_power"] == pytest.approx(1.0)
    assert numbers["r2_log"] < numbers["r2_power"]
    assert numbers["r2_exp"] < numbers["r2_power"]


# -----------------------------------------------------------------------------
# Approximation t = a + b N^k
# -----------------------------------------------------------------------------


def test_approximation_recovers_constant_plus_power():
    times = [2e-3 + 4e-8 * n**1.5 for n in GRID]
    fit = growth.approximate(GRID, times)
    assert fit.k == pytest.approx(1.5, abs=0.02)
    assert fit.a == pytest.approx(2e-3, rel=0.05)
    assert fit.error < 0.01


def test_approximation_of_noisy_flat_series_is_constant():
    fit = growth.approximate(GRID, _noisy(lambda n: 2e-3, seed=7))
    assert fit.b == 0.0
    assert fit.a == pytest.approx(2e-3, rel=0.05)


# -----------------------------------------------------------------------------
# Reports
# -----------------------------------------------------------------------------


def _report(path: Path, points, *, engine="postgresql", schema=1) -> Path:
    """Minimal pytest-benchmark report in the #111 contract."""
    benchmarks = [
        {
            "name": f"test[{shape}-{n}-{op}]",
            "extra_info": {
                "op": op,
                "shape": shape,
                "n": n,
                "rows": None,
                "queries": queries,
            },
            "stats": {"min": t, "median": t * 1.1},
        }
        for op, shape, n, t, queries in points
    ]
    path.write_text(
        json.dumps(
            {
                "machine_info": {"clade": {"engine": engine, "bench_schema": schema}},
                "benchmarks": benchmarks,
            }
        ),
        encoding="utf-8",
    )
    return path


def _linear_points(op="reparent_subtree", shape="flat", scale=3e-6, ns=GRID):
    return [(op, shape, n, scale * n, n + 3) for n in ns]


def test_load_groups_series_and_sorts_by_n(tmp_path):
    points = list(reversed(_linear_points()))
    series = growth.load_reports([_report(tmp_path / "r.json", points)])
    entry = series[("postgresql", "reparent_subtree", "flat")]
    assert [p.n for p in entry.points] == GRID
    assert entry.points[0].queries == 103


def test_load_median_statistic(tmp_path):
    path = _report(tmp_path / "r.json", _linear_points())
    series = growth.load_reports([path], stat="median")
    point = series[("postgresql", "reparent_subtree", "flat")].points[0]
    assert point.time == pytest.approx(point.median)


@pytest.mark.parametrize("schema", [None, 2])
def test_load_refuses_other_schema(tmp_path, schema):
    path = _report(tmp_path / "r.json", _linear_points(), schema=schema)
    with pytest.raises(growth.ReportError, match="bench_schema"):
        growth.load_reports([path])


def test_load_refuses_duplicate_point(tmp_path):
    a = _report(tmp_path / "a.json", _linear_points())
    b = _report(tmp_path / "b.json", _linear_points(ns=[100]))
    with pytest.raises(growth.ReportError, match="appears twice"):
        growth.load_reports([a, b])


def test_markdown_report(tmp_path):
    path = _report(tmp_path / "r.json", _linear_points())
    text = growth.markdown_report(growth.fit_all(growth.load_reports([path])))
    assert "### postgresql" in text
    row = next(line for line in text.splitlines() if "`reparent_subtree`" in line)
    assert "| flat |" in row and row.rstrip().endswith("| linear |")
    assert "103 → 100,003 (k 1.00)" in row
    assert "two decades" in text


def test_constant_shown_as_its_level(tmp_path):
    points = [("is_leaf", "flat", n, 3e-4, 1) for n in GRID]
    path = _report(tmp_path / "r.json", points)
    (fit,) = growth.fit_all(growth.load_reports([path]))
    assert fit.label == "constant"
    assert growth.fmt_formula(fit) == "300 µs"
    assert growth.predict(fit, 1e9) == pytest.approx(3e-4)


def test_fast_points_are_marked(tmp_path):
    path = _report(tmp_path / "r.json", _linear_points(scale=1e-9))
    text = growth.markdown_report(growth.fit_all(growth.load_reports([path])))
    assert "†" in next(line for line in text.splitlines() if "`reparent" in line)


def test_comparison_matches_points_and_reports_unmatched(tmp_path):
    base = growth.load_reports(
        [_report(tmp_path / "b.json", _linear_points(scale=3e-6))]
    )
    final = growth.load_reports(
        [_report(tmp_path / "f.json", _linear_points(scale=1e-6, ns=GRID[:-1]))]
    )
    (row,) = growth.compare(base, final)
    assert row.n == 31_623
    assert row.ratio == pytest.approx(1 / 3)
    assert row.only_baseline == (100_000,)
    text = growth.markdown_comparison([row])
    assert "0.33" in text and "baseline only: 100,000" in text


def test_main_writes_markdown(tmp_path, capsys):
    path = _report(tmp_path / "r.json", _linear_points())
    out = tmp_path / "t.md"
    assert growth.main([str(path), "--output", str(out)]) == 0
    assert "`reparent_subtree`" in out.read_text(encoding="utf-8")


def test_main_reports_unreadable_report(tmp_path, capsys):
    path = _report(tmp_path / "r.json", _linear_points(), schema=None)
    assert growth.main([str(path)]) == 2
    assert "bench_schema" in capsys.readouterr().err


def test_main_needs_reports_or_compare():
    with pytest.raises(SystemExit):
        growth.main([])


# -----------------------------------------------------------------------------
# Figures (matplotlib: tox -e growth only)
# -----------------------------------------------------------------------------


def test_figures_are_reproducible_svg(tmp_path):
    pytest.importorskip("matplotlib")
    path = _report(
        tmp_path / "r.json",
        _linear_points() + _linear_points(shape="balanced", scale=4e-6),
    )
    for run in ("a", "b"):
        assert growth.main([str(path), "--plots", str(tmp_path / run)]) == 0
    (figure,) = sorted((tmp_path / "a").glob("*.svg"))
    assert figure.name == "r-postgresql-reparent_subtree.svg"
    assert figure.read_bytes() == (tmp_path / "b" / figure.name).read_bytes()
