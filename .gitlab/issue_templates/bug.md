# 🐛 Bug

<!-- Title: start with `[BUG]` followed by a short summary. -->

## Summary

<!-- One sentence: what happens vs what should happen. -->

## Expected behaviour

## Observed behaviour

<!-- Error messages, traceback, SQL error (redact credentials). -->

<!-- Example:
     ```
     django.db.utils.IntegrityError: duplicate key value violates unique
     constraint "clade_affinity_unique_pair"
     ```
     -->

## Reproduction steps

<!-- Minimal reproduction. A failing `pytest` test is ideal: the models
     involved (with `Meta.affinity_rules` if any) and the calls. -->

<!-- Example:
     ```python
     @pytest.mark.django_db
     def test_repro_moved_subtree():
         root = Node.objects.create(name="root")
         child = Node.objects.create(name="child", parent=root)
         ...
     ``` -->

## Versions

<!-- Python, Django, clade (`uv pip show django-clade`, or a commit) and the
     database engine. -->

<!-- Example:
     - Python 3.13.1
     - Django 6.1.4
     - django-clade 0.9.0
     - PostgreSQL 18 (ltree) / SQLite 3.45 / MariaDB 11.4 -->

## Environment

<!-- OS and any other relevant dependency. -->

<!-- Example:
     - OS: Ubuntu 24.04 / macOS 15 / Windows 11
     - Relevant deps: psycopg 3.2.3 -->

## Affected scopes

<!-- Apply the matching `scope:` labels after creation. -->

- [ ] `api` — public Python API: models, managers, lookups, checks, command
- [ ] `ui` — check and error messages, output of `clade_rebuild`
- [ ] `docs` — Sphinx documentation, docstrings, README
- [ ] `tests` — pytest suites, coverage
- [ ] `ci` — GitLab CI, tox environments

## Severity

<!-- `priority: high` is applied by default. Adjust if needed. Keep one option,
     delete the others. -->

- [ ] high — crash, data loss or corruption, public regression
- [ ] medium — incorrect behaviour, workaround available
- [ ] low — cosmetic, imprecise error message

## Estimated fix effort

<!-- Apply the matching `effort:` label after creation. Keep one option,
     delete the others. -->

- [ ] XS — under 1 hour
- [ ] S  — half a day or less
- [ ] M  — one to two days
- [ ] L  — several days
- [ ] XL — may need splitting

## Is the fix a breaking change?

<!-- If yes, also add `type: breaking`. Keep one option, delete the others. -->

- [ ] No — transparent fix
- [ ] Yes — public interface change required

## Additional context

<!-- Full traceback, `manage.py check` output, `manage.py clade_rebuild
     --check` output, logs (redact credentials), etc. -->

---

/label ~"type: bug" ~"status: triage" ~"priority: high"
