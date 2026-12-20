# ✨ Feature

<!-- Title: start with `[FEAT]` followed by a short summary. -->

## Why?

<!-- What problem does this solve? Which use case is impossible or cumbersome
     today? -->

## What?

<!-- Precise description of the desired feature. Say explicitly if it changes a
     user-visible contract (public API, database schema, system checks). -->

## Acceptance criteria

<!-- Verifiable conditions; each should map to a test. Add feature-specific
     criteria in the description. -->

- [ ] `uvx --with tox-uv tox -e pre-push` passes (quality gates, docstrings,
      every supported Python and Django version, coverage floor kept)
- [ ] `uvx --with tox-uv tox -e integration` passes (PostgreSQL)
- [ ] `uvx --with tox-uv tox -e docs` builds without warning
- [ ] Existing public interface unchanged, or the change is documented as
      breaking (with a deprecation period from v0.10.0, DQ-022)
- [ ] `CHANGELOG.md` updated under `[Unreleased]`

## Interface sketch (optional)

<!-- Proposed model options, manager methods, function signatures or usage
     example. Need not be final. -->

<!-- Example:
     ```python
     class Node(CladeNode):
         class Meta(CladeNode.Meta):
             affinity_rules = [AffinityRule("region", to="app.Site", ...)]

     Node.objects.cousins_of(node, degree=3)
     ``` -->

## Related decisions

<!-- Decision issues covering the design choices (DA/DD/DT/DQ). -->

<!-- Example:
     #133 (DA-021) -->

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

## Breaking change?

<!-- If yes, replace `type: feature` with `type: breaking` and plan the version
     bump. Keep one option, delete the others. -->

- [ ] No — backward-compatible
- [ ] Yes — requires a minor or major version bump

## Pre-submission checklist

- [ ] The feature does not already exist (checked docs and open issues)
- [ ] The backward-compatibility constraint has been assessed
- [ ] A decision issue is created or referenced if design choices are involved

---

/label ~"type: feature" ~"status: triage"
