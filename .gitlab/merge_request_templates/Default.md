## Summary

<!-- What and why, in a few lines.
     Promotion MRs (update/X.Y.Z → staging/X.Y.Z → main) are merged without
     squash: each commit is a Conventional Commit with an explanatory body
     and a `Refs:` footer. -->

## Linked issues

<!-- Refs #NN — issues are closed by their own closing comment
     ("Closed by <sha>"), not by the merge: do not write `Closes`. -->

## Type of change

- [ ] `type: feature`  - [ ] `type: bug`  - [ ] `type: refactor`
- [ ] `type: perf`  - [ ] `type: docs`  - [ ] `type: test`
- [ ] `type: chore`  - [ ] `type: ci`  - [ ] `type: security`
- [ ] `type: deprecation`  - [ ] `type: breaking`

## Checklist

- [ ] Commits are Conventional Commits with a body and a `Refs:` footer
- [ ] `uvx --with tox-uv tox -e pre-push` passes (quality gates, docstrings,
      every supported Python and Django version, coverage floor kept)
- [ ] `uvx --with tox-uv tox -e integration` passes (PostgreSQL); MariaDB
      is checked by the pipeline
- [ ] `uvx --with tox-uv tox -e docs` builds without warning
- [ ] Existing public interface unchanged, or the change is documented as
      breaking (deprecation policy of DQ-022)
- [ ] `CHANGELOG.md` updated under `[Unreleased]`
- [ ] README / CONTRIBUTING / docs updated if behaviour or process changed
      (English and French versions together)
- [ ] Pipeline is green

## Notes for the reviewer
