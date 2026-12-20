# 🔧 Maintenance

<!-- Title: start with `[MAINT]` followed by a short summary. -->

## Task type

<!-- Select the primary type, then apply the matching `type:` label after
     creation. Keep one option, delete the others. -->

- [ ] chore       — dependencies, housekeeping, configuration
- [ ] docs        — Sphinx docs, docstrings, README, guides
- [ ] test        — adding or fixing tests, coverage
- [ ] refactor    — restructuring without behaviour change
- [ ] ci          — tox, GitLab CI
- [ ] perf        — performance optimisation
- [ ] deprecation — mark obsolete behaviour as deprecated

## Description

<!-- What needs to be done, and why now? -->

## Completion criteria

<!-- Objective conditions to close this issue. -->

- [ ] `uvx --with tox-uv tox -e pre-push` passes (quality gates, docstrings,
      every supported Python and Django version, coverage floor kept)
- [ ] `uvx --with tox-uv tox -e integration` passes (PostgreSQL)
- [ ] `uvx --with tox-uv tox -e docs` builds without warning
- [ ] `CHANGELOG.md` updated if necessary

## Urgency (optional)

<!-- Why this task now rather than later? E.g. vulnerability (CVE, PYSEC),
     end of support of a Python or Django version, blocking technical debt,
     prerequisite for a feature. -->

## Affected scopes

<!-- Apply the matching `scope:` labels after creation. -->

- [ ] `api` — public Python API: models, managers, lookups, checks, command
- [ ] `ui` — check and error messages, output of `clade_rebuild`
- [ ] `docs` — Sphinx documentation, docstrings, README
- [ ] `tests` — pytest suites, coverage
- [ ] `ci` — GitLab CI, tox environments

## Priority

<!-- Apply the matching `priority:` label after creation. Keep one option,
     delete the others. -->

- [ ] none — informational or nice to have, outside the current cycle
- [ ] low — address when bandwidth allows
- [ ] medium — in the current cycle / target version
- [ ] high — blocks progress, users or the release

## Estimated effort

<!-- Apply the matching `effort:` label after creation. Keep one option,
     delete the others. -->

- [ ] XS — under 1 hour
- [ ] S  — half a day or less
- [ ] M  — one to two days
- [ ] L  — several days
- [ ] XL — may need splitting

## Ecosystem layer

<!-- Apply the matching `ecosystem:` label after creation. Keep one option,
     delete the others. -->

- [ ] language — Python idioms, typing, supported Python versions
- [ ] framework — Django (ORM, signals, checks) and database engines
- [ ] ops — packaging, PyPI publishing, Read the Docs
- [ ] pipeline — tox, black, isort, flake8, basedpyright, bandit,
      interrogate, GitLab CI

## Dependency update detail (optional)

<!-- Fill in only for a dependency-update chore. -->

| Package | Before | After | Breaking? | Advisory |
|---|---|---|---|---|
| Django | 6.1.3 | 6.1.4 | No | — |
| basedpyright | 1.30 | 1.31 | No | — |

---

<!-- Uncomment the matching type label: /label ~"type: chore" · /label
     ~"type: docs" · /label ~"type: test" · /label ~"type: refactor" · /label
     ~"type: ci" · /label ~"type: perf" · /label ~"type: deprecation" -->

/label ~"status: triage"
