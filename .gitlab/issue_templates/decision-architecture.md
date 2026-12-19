# 🏛️ Decision — Architecture (DA)

<!-- Title: start with `[DA-NNN]` followed by a short summary. -->

<!-- **Category: Architecture** — fixed by this template, carried by the `DA`
     prefix in the title. Do not add a category label; `type: decision` is the
     only decision label. The NNN counter belongs to clade and is shared by
     `DA`/`DD`/`DT`/`DQ`: take the highest number in use across the four
     prefixes, plus one (three digits, zero-padded, e.g. `DA-023`). Wrong
     category? Use the matching template: Architecture (DA), Design (DD),
     Technical (DT) or Quality (DQ). -->

## Summary

<!-- One plain-language sentence, distinct from the short title and from the
     Context. Feeds the decision register. -->

<!-- Example:
     One sentence describing the decision. -->

## Target version

<!-- Version (= milestone) where this decision takes effect. -->

<!-- Example:
     0.10.0 -->

## Context

<!-- Why is this decision necessary? What constraint, gap, or opportunity
     motivates it? -->

## Options considered

<!-- List the alternatives with their trade-offs, and say how each stands
     against the decisions and issues already closed. -->

| Option | Advantage | Risk |
|--------|-----------|------|
| **A** — … | … | … |
| **B** — … | … | … |

## Decision

<!-- The chosen option and a brief justification. -->

<!-- Example:
     Option A — because… -->

## Consequences

<!-- Impact on the public interface, the database schema and migrations,
     dependencies, tests, backward compatibility (deprecation policy of
     DQ-022), or future decisions. Name any mandatory root file this touches
     (README, CHANGELOG, CONTRIBUTING, LICENSE, CODE_OF_CONDUCT). -->

<!-- Example:
     - Changes the signature of `xxx` → breaking change
     - Requires a migration: `000N_…`
     - Related: #xx -->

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

<!-- Time to document, validate and integrate the decision.
     Apply the matching `effort:` label after creation. Keep one option,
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

## Related issues & references

<!-- Previous DA/DD/DT/DQ issues, issues and MRs this applies or amends. -->

<!-- Example:
     - Follows from: #xx
     - Blocks: #xx -->

## Closing checklist

<!-- Check all boxes before closing the issue. -->

- [ ] Affected modules are identified
- [ ] Implementation issues / MRs are linked
- [ ] The decision, and any later amendment, is recorded as a comment on this
      issue — the body is never rewritten
- [ ] The `status: closed` label has been applied
- [ ] The decision register is up to date

---

/label ~"type: decision" ~"status: triage"
