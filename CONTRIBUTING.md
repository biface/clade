# Contributing to Clade

Thank you for your interest in contributing. This document explains how to set up
the development environment and how to submit changes.

---

## Prerequisites

- Python 3.10 or later
- [uv](https://github.com/astral-sh/uv), which manages the local environment
  and runs [tox](https://tox.wiki/) with [tox-uv](https://github.com/tox-dev/tox-uv)
  through `uvx`: neither needs to be installed
- PyCharm is the recommended IDE, but any editor works

For integration tests only:

- A running PostgreSQL instance (≥ 14) with the `ltree` extension enabled
- A dedicated database and user (see [Integration tests](#integration-tests) below)

---

## Setting up the environment

```bash
git clone git@gitlab.com:open-works/clade.git
cd clade
uv sync              # or uv sync -p 3.14 to choose the interpreter
```

`uv sync` creates `.venv` with the project and its runtime dependencies
only. `[tool.uv] constraint-dependencies` in `pyproject.toml` keeps Django
there on the tested release (5.2 LTS); it applies to uv's resolution, never
to the published package. `uv.lock` stays local (gitignored). The toolchain
— linters, type checker, tests, coverage, documentation — runs through
tox, never from `.venv`.

---

## Running the checks locally

All quality checks are orchestrated by tox, run through `uvx` so that tox
and tox-uv are as recent as in CI:

```bash
uvx --with tox-uv tox -e pre-push
```

`--with tox-uv` lets tox use uv from the start instead of provisioning
tox-uv itself. In the rest of this document, `tox` stands for
`uvx --with tox-uv tox`. The PyCharm run configurations of `.run/` call it
the same way.

```bash
tox -e pre-push     # full chain: format + quality + tests + coverage
tox -e flake8       # flake8 — lint
tox -e black-check  # black — format check
tox -e isort-check  # isort — import order check
tox -e basedpyright # basedpyright — type checking
tox -e bandit       # bandit — security analysis
tox -e py312        # pytest — one Python version: py310 to py314, one CI job each
tox -e coverage     # pytest + coverage report (editable install)
```

All environments must pass before opening a merge request.

### The `scale` marker

The query-count cases at N = 1,000 (`tests/test_query_counts.py`) and the
large-batch cases of `tests/test_batching.py` are marked `scale`. Their
result does not depend on the Python version and they take several seconds,
so they run once per pipeline, in `py312` and `coverage`; `py310`, `py311`,
`py313` and `py314` deselect them. Run them locally with `tox -e py312`, or
alone with `pytest -m "scale and not integration"`.

Mark a new test `scale` when its result does not depend on the Python
version and it takes more than a few seconds.

### Query-count tests

`tests/test_query_counts.py` pins every write and read path of clade to an
exact number of SQL statements, and proves that an operation which must not
grow with N sends the same number at N = 10 and N = 1,000.

- Counts are exact. A change that alters one updates it in the same merge
  request, with the reason in the comment that records it.
- When an optimisation changes a count, keep the existing test and its
  scenario, adjust the count, then add the new cases.
- A term that belongs to the backend — how many rows a bulk write sends per
  statement, how Django's `CASCADE` nulls a foreign key on MariaDB — is
  computed from the backend (`clade._batching`, `connection.features`,
  `connection.ops`), never avoided by keeping N small.

---

## Integration tests

Integration tests run against a real PostgreSQL instance with the `ltree`
extension. They are run locally only until v1.0.0 (DD-011).

### PostgreSQL setup

Connect as the PostgreSQL superuser and run:

```sql
CREATE USER clade_dev WITH PASSWORD 'your_password';
CREATE DATABASE clade_test OWNER clade_dev;
\c clade_test
CREATE EXTENSION IF NOT EXISTS ltree;
GRANT ALL PRIVILEGES ON DATABASE clade_test TO clade_dev;
```

Django creates the test database by cloning `template1`. The `ltree` extension
must therefore also be enabled on `template1`:

```sql
\c template1
CREATE EXTENSION IF NOT EXISTS ltree;
```

This step requires superuser privileges and is a one-time operation per
PostgreSQL installation.

Add the following lines to `pg_hba.conf`:

```
local  clade_test  clade_dev              password
host   clade_test  clade_dev  127.0.0.1/32  scram-sha-256
```

Then reload PostgreSQL:

```bash
sudo systemctl reload postgresql
```

### Local settings file

Create `tests/settings_integration_local.py` with the following content,
then replace `"your_password"` with your local password:

```python
# =============================================================================
# tests/settings_integration_local.py — Local credentials for integration tests.
#
# THIS FILE IS GITIGNORED — never commit it.
# =============================================================================

from tests.settings_integration import *  # noqa: F401, F403

DATABASES["default"]["PASSWORD"] = "your_password"  # noqa: F405
```

This file is gitignored — never commit it.

### Running integration tests

**Local** — uses `settings_integration_local.py` (credentials in the file):

```bash
tox -e integration
```

**CI** — uses `settings_integration.py` (password via `CLADE_DB_PASSWORD` env var):

```bash
CLADE_DB_PASSWORD=your_password tox -e integration-ci
```

The `integration-ci` environment is used by the GitLab scheduled pipeline
from v1.0.0 (DD-011), with `CLADE_DB_PASSWORD` declared as a masked variable
in the repository settings.

---

## Benchmarks

The benchmark suite (`tests/benchmarks/`, marker `benchmark`) measures how
clade's operations grow with the number of nodes: tree writes and kinship
reads on three tree shapes (chain, flat, balanced), and Affinity saves and
deletes on a direct group and on a `shared=True` closure component. It runs
on the PostgreSQL database of the integration tests, through real models
and real signals, and reports timings only: nothing fails on a slow result.

Every other environment deselects it, so `tox -e pre-push` never runs it.

```bash
tox -e benchmark                          # full run
tox -e benchmark -- -k "flat-1000-"       # one shape and size
CLADE_BENCH_BUDGET=1 tox -e benchmark     # fewer rounds, quicker run
```

- **Prerequisites**: the PostgreSQL setup and the `settings_integration_local.py`
  file of [Integration tests](#integration-tests), and `pytest-benchmark`
  (installed by the tox environment).
- **Report**: `.benchmarks/benchmark.json` (gitignored), in pytest-benchmark's
  JSON format. Each measurement carries `extra_info` (`op`, `shape`, `n`,
  `rows`, `queries`) and the report records the database engine under
  `machine_info.clade`; the host name is removed.
- **Rounds**: one untimed run warms the caches and counts the queries, then
  as many rounds as fit in `CLADE_BENCH_BUDGET` seconds (default 10), between
  1 and 10. Each round runs in a savepoint rolled back afterwards, so every
  round starts from the same tree.
- **Sizes**: N = 100 to 100,000 in steps of √10, three decades. A chain is
  as deep as it is long, so its depth is capped by the path field: clade
  refuses a path longer than `max_length`, and with the default field the
  deeper points of the chain grid are reported as skipped. The chain
  therefore never spans the two decades a growth class needs. Closure
  components stop at n = 1,000: they hold n(n−1)/2 rows.
- **Order and compaction**: each module compacts its tables once they are
  built, outside the test transaction (`VACUUM FULL ANALYZE` on PostgreSQL,
  statistics only elsewhere), then measures the reads before the writes,
  each GiST variant right after its operation, and last the writes that
  rewrite the whole table. Every round of a write is rolled back, and on
  PostgreSQL a rolled-back write leaves dead row versions behind: reads
  measured after such writes would scan more pages than the table holds.
  Keep this order when adding an operation (`tests/test_bench_order.py`
  checks it).
- **Reference runs**: the baseline run before a milestone's optimisations and
  the final run after them are taken on the same machine and committed under
  `docs/source/performance/data/`. The performance guide
  (`docs/source/concepts/performance.md`) presents them, with the tables
  generated from them under `docs/source/performance/`.

To analyse a report — exponent, fitted models and growth class per
operation, shape and engine, as a Markdown table, optionally with one SVG
figure per operation — use the growth-curve script. It needs only the
standard library; the figures need matplotlib, which `tox -e growth`
installs in its own environment:

```bash
python .tox-config/scripts/growth.py .benchmarks/benchmark.json
tox -e growth -- .benchmarks/benchmark.json --plots figures/
tox -e growth -- --compare BASELINE.json FINAL.json --output comparison.md
```

A class needs at least two decades of N: shorter series (the chain) are
reported as *insufficient range*. Constant and logarithmic are decided on the
growth over the whole range; linear and polynomial on the exponent of the
approximation a + b·N^k, which sets the fixed cost apart.

In CI, the job `benchmark:mariadb` runs the same suite on MariaDB
(`tox -e benchmark-mariadb-ci`) on version tags and on scheduled pipelines
whose schedule sets `CLADE_BENCHMARK=1`. It never blocks a pipeline and keeps
the JSON report as an artifact.

---

## Branch naming

Follow the project branching strategy:

```
feature/short-description  →  update/x.y.z  →  staging  →  main
```

Branch name examples:
- `feature/ltree-lookups`
- `feature/sibling-edge-case`
- `feature/contributing-guide`

---

## Commit messages

Follow the [Conventional Commits](https://www.conventionalcommits.org/) format:

```
type(scope): short description

Optional body explaining the why, not the what.

Refs: #42
```

Types: `feat`, `fix`, `docs`, `chore`, `ci`, `test`, `refactor`, `perf`, `style`.

---

## Opening a merge request

1. Create a `feature/*` branch from `update/x.y.z`
2. Make your changes — keep the scope focused
3. Ensure `tox -e pre-push` passes
4. Open a merge request targeting `update/x.y.z` on GitLab with:
   - A clear title following the commit convention
   - A description explaining the motivation and approach
   - A reference to the related issue (`Closes #xx`)

---

## Design decisions

Significant architectural choices are documented in the
[DD issues on GitLab](https://gitlab.com/open-works/clade/-/issues?label_name=type%3A+decision)
as numbered `DD-xxx` records.
If your contribution involves an architectural choice, open a `type: decision`
issue first and reference it in your merge request.

---

## Code of conduct

All contributors are expected to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).
