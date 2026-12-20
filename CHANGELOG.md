# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

---

## [0.9.0] — 2026-12-20

### Added
- Public names exported by `clade` itself: `CladeNode`, `Affinity`,
  `AffinityRule` and `HeterogeneousAffinityError` join the fields, `ADOPT`
  and the rebuild tools, imported on first access; every public module
  lists its names in `__all__` ([DA-021](https://gitlab.com/open-works/clade/-/work_items/133))
- `py.typed` marker: clade is checked in strict mode; `NodeQuerySet` and
  `NodeManager` are generic in the node model, so that
  `Department.objects.ancestors_of(node)` is a `NodeQuerySet[Department]`
  ([DA-021](https://gitlab.com/open-works/clade/-/work_items/133))
- `clade.E005` system check — refuses an `on_delete` on `parent` other than
  `CASCADE`, `ADOPT`, `PROTECT` or `RESTRICT`, Django 6.1's `DB_*` options
  included ([DA-021](https://gitlab.com/open-works/clade/-/work_items/133), [DD-014](https://gitlab.com/open-works/clade/-/work_items/41))
- `clade.E006` system check — refuses a model that takes part in a shared
  channel through two fields at a consenting junction, which could put one
  pair in two value groups ([DD-018](https://gitlab.com/open-works/clade/-/work_items/88), [DD-005](https://gitlab.com/open-works/clade/-/work_items/5))
- Documentation: what is public, the system checks on one page, the
  support table and the deprecation policy, and a page on clade's
  internals for contributors ([DA-021](https://gitlab.com/open-works/clade/-/work_items/133), [DQ-022](https://gitlab.com/open-works/clade/-/work_items/134), [DQ-017](https://gitlab.com/open-works/clade/-/work_items/78))

### Changed
- `degree` and `channel` are taken by keyword only in `cousins()`,
  `cousins_of()`, `affinities()`, `affinities_grouped()`,
  `affinities_of()` and `affinities_of_grouped()`, on the manager, the
  QuerySet and in `clade.affinity` ([DA-021](https://gitlab.com/open-works/clade/-/work_items/133))
- Support policy: Python 3.11 and later; Django 5.2 LTS and later, the
  latest feature release tested too, the Django 6 series supported from
  its long-term support release; every end of support announced at least
  12 months ahead, and public names removed only after 12 months of
  `DeprecationWarning`, from 0.10.0 on ([DQ-022](https://gitlab.com/open-works/clade/-/work_items/134))
- Deleting a node under `PROTECT` or `RESTRICT` no longer recomputes the
  descendants' paths: one `SELECT` less per deleted node ([DA-021](https://gitlab.com/open-works/clade/-/work_items/133), [DD-014](https://gitlab.com/open-works/clade/-/work_items/41))
- Migration `0003` runs no code of clade: it reads the declared attributes
  of the rules only, so a later change to clade cannot change what it does
  ([DA-021](https://gitlab.com/open-works/clade/-/work_items/133), [DD-005](https://gitlab.com/open-works/clade/-/work_items/5))

### Removed
- Python 3.10 ([DQ-022](https://gitlab.com/open-works/clade/-/work_items/134))
- The `dev` extra of the package: the development tools run through tox
  ([DQ-022](https://gitlab.com/open-works/clade/-/work_items/134))

### Fixed
- `ADOPT` deletion on SQLite with Django 6.1 exceeded the variable limit
  of a statement; its `IN` lists now leave room for the other variables
  ([DD-014](https://gitlab.com/open-works/clade/-/work_items/41))

### Upgrade notes
- The changes below break code written for 0.8.0. They ship without a
  deprecation period, as the policy applies from 0.10.0 on.
- Pass `degree` and `channel` by keyword: `node.cousins(3)` now raises
  `TypeError`; write `node.cousins(degree=3)`.
- `clade.E005`: a `parent` declared with `SET_NULL`, `SET_DEFAULT`,
  `SET(...)`, `DO_NOTHING` or a `DB_*` option now fails
  `manage.py check`: clade cannot keep the paths reliably under them.
  Declare `parent = descent(on_delete=...)` with an accepted value, then
  run `manage.py clade_rebuild --check`.
- `clade.E006`: a model that takes part in a shared channel through two
  fields was accepted until 0.8.0, as the impact of this configuration had
  not been fully analysed. It can put one pair of nodes in two value
  groups, which the Affinity table refuses (`IntegrityError` on save); it
  is refused from 0.9.0. Match the model on one field in every rule of
  the channel, or give the rules distinct channel names.
- `pip install django-clade[dev]` no longer exists; install
  `django-clade`.
- End of Python 3.11 support announced for October 2027.
- Known limitation on MariaDB and MySQL: under `RESTRICT`, deleting a node
  with its whole subtree in one `QuerySet.delete()` raises
  `IntegrityError`, where SQLite and PostgreSQL accept it. Delete the
  subtree from the leaves up, one level per call; see the tree guide.

References:
* [DD-005](https://gitlab.com/open-works/clade/-/work_items/5)
* [DD-014](https://gitlab.com/open-works/clade/-/work_items/41)
* [DD-018](https://gitlab.com/open-works/clade/-/work_items/88)
* [DQ-017](https://gitlab.com/open-works/clade/-/work_items/78)
* [DA-021](https://gitlab.com/open-works/clade/-/work_items/133)
* [DQ-022](https://gitlab.com/open-works/clade/-/work_items/134)

---

## [0.8.0] — 2026-12-04

### Added
- `clade.fields.lineage()` / `descent()` field factories — redeclare the
  path field with another length or name, and `parent` with another
  `on_delete` or `related_name`; the default fields are unchanged and need
  no migration ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107), [DD-013](https://gitlab.com/open-works/clade/-/work_items/40))
- `clade.fields.get_path_field()` — the single resolver of a model's path
  field, whatever its name; querying, path maintenance, deletion and the
  rebuild tools go through it ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `clade.fields.PathLengthError` (a `django.db.DataError`) — raised before
  any write when a computed path would exceed the field's `max_length`, on
  every backend ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107), [DD-013](https://gitlab.com/open-works/clade/-/work_items/40))
- `clade.W001` / `clade.E004` system checks — a hand-written path field or
  `parent` without its canonical attributes; a renamed path field still
  ordered on `"path"` ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `descends_from` lookup on the path field — the nodes strictly below a
  path, served by the path field's index on every backend ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `CladeNode.clean()` — reports a parent that is the node itself or one of
  its descendants as a `ValidationError` on `parent` ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `clade.fields.AddPathGistIndex` — opt-in migration operation adding a
  GiST index on the path field on PostgreSQL (no SQL elsewhere); outside
  the migration state, reversible, `concurrently=True` supported ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107),
  [DT-015](https://gitlab.com/open-works/clade/-/work_items/51))
- `clade.rebuild_paths()` / `clade.rebuild_affinities()` — recompute the
  paths from the parent keys and the Affinity rows from the declared rules,
  writing only the difference; `check=True` reports without writing,
  `prune=True` deletes orphan Affinity rows; reports `PathReport`,
  `AffinityReport` and `ChannelReport` in `clade.rebuild` ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107), [DD-005](https://gitlab.com/open-works/clade/-/work_items/5))
- `manage.py clade_rebuild [--model ...] [--check] [--prune]` — the same
  tools as a command; `--check` exits with status 1 on drift, so it can run
  in CI ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- Index on `Affinity` `(channel, value)` (migration `0004`) — serves the
  read and the clean-up of a closure group ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- Performance guide (`concepts/performance.md`) — measured growth of every
  operation, when to add the GiST index, the cost of Affinity groups,
  writes that bypass `save()` ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))

### Changed
- Moving a node rewrites the paths of its whole subtree in one `UPDATE`:
  3 or 4 statements whatever the size of the subtree, instead of one per
  node ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `ADOPT` deletion moves the adopted children and rewrites the paths below
  them in a constant number of statements, instead of two per node;
  `CASCADE` deletion sends one `SELECT` less per deleted node ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `siblings_of()`, `piblings_of()` and `niblings_of()` compare `parent_id`
  and never load the parent: one statement each, none to build the
  queryset; `piblings_of()` reads its grandparent's key from the node's
  path when that path matches the node ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `CladeNode.save()` runs inside `transaction.atomic(savepoint=False)`: a
  failure of the path maintenance rolls back the node's own write ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- Bulk writes and large `IN` lists are sized from the backend's own limits
  (SQLite's parameter limit, MariaDB's `max_allowed_packet`) ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- Affinity resync on save reads a snapshot of the rule fields before the
  save: a save that changes no rule field writes no Affinity row, one that
  changes some resynchronises only the matching rules. A save therefore no
  longer repairs rows written outside `save()` ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107), [DD-005](https://gitlab.com/open-works/clade/-/work_items/5))
- Consented pivots, shared channels and rule targets are computed once,
  when the Affinity registry is built ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107), [DD-018](https://gitlab.com/open-works/clade/-/work_items/88))
- The Affinity closure is computed per pivot component and applied as a
  difference: derived rows still justified keep their primary keys; the
  rows are the same as in v0.7.0 ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107), [DD-018](https://gitlab.com/open-works/clade/-/work_items/88))

### Fixed
- `ADOPT` with a multi-parent `QuerySet.delete()` re-parented every child
  under the first grandparent; each child now goes under its nearest
  surviving ancestor ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- A symmetric self-referencing `AffinityRule` stored each pair twice;
  migration `0003` removes the duplicates and adds the unique constraint on
  `(pair, channel)` ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107), [DD-005](https://gitlab.com/open-works/clade/-/work_items/5))
- A renamed path field was not followed by the path maintenance ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `CladeNode` subclasses declared after `ready()` got no path maintenance
  ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- Moving a node under itself or one of its descendants corrupted the paths
  and created a cycle of `parent` keys; `save()` now refuses it with
  `ValueError`, before writing anything ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- An instance loaded before one of its ancestors moved left wrong paths
  when it was moved, or deleted under `ADOPT`; the stored paths are read
  instead ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- The roots of a forest were siblings of each other, and their families
  piblings and niblings across trees; roots now start separate families
  ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `save(update_fields=[...])` leaving out a rule field changed in memory
  resynchronised the Affinity rows from the unsaved value ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- Equal rule values written in different forms (`Decimal("1.5")` and
  `Decimal("1.50")`, one instant in two time zones, …) were stored as
  different strings and split a closure group ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- A large closure exceeded MariaDB's default `max_allowed_packet`; large
  primary-key lists exceeded SQLite's variable limit ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- `loaddata` of a fixture listing a child before its parent stored the
  child with a root path; raw saves now keep the fixture's values and write
  no Affinity row ([DT-020](https://gitlab.com/open-works/clade/-/work_items/107))
- Affinity guide: MariaDB's default collation is accent-insensitive as well
  as case-insensitive ([DT-019](https://gitlab.com/open-works/clade/-/work_items/100))

### Upgrade notes
- Migration `0003` deletes duplicated Affinity pairs before adding its
  unique constraint. Migration `0004` builds its index with a plain
  `CREATE INDEX`: on PostgreSQL, writes to the Affinity table wait while it
  builds.
- Affinity rows written by earlier versions may hold equal values in
  different forms. Run `manage.py clade_rebuild --check`, then
  `manage.py clade_rebuild` if it reports drift.
- Rows written outside `save()` (`bulk_create()`, `QuerySet.update()`, raw
  SQL, `loaddata`) are not repaired by a later save: run `clade_rebuild`.
- `CladeNode.save()` runs in a transaction: inside a transaction of yours,
  a refused save marks it for rollback, as any database error does.

References:
* [DD-005](https://gitlab.com/open-works/clade/-/work_items/5)
* [DD-013](https://gitlab.com/open-works/clade/-/work_items/40)
* [DT-015](https://gitlab.com/open-works/clade/-/work_items/51)
* [DD-018](https://gitlab.com/open-works/clade/-/work_items/88)
* [DT-019](https://gitlab.com/open-works/clade/-/work_items/100)
* [DT-020](https://gitlab.com/open-works/clade/-/work_items/107)

---

## [0.7.0] — 2026-09-21

### Added
- MariaDB as a CI-verified backend — the tree/kinship fallback path and
  Affinity now run against a real second engine, not only SQLite; no API,
  schema or runtime change (DT-019)
- Affinity concept guide (`concepts/affinity.md`) documents MariaDB's
  case-insensitive default collation on `Affinity.channel`/`value` and the
  deployer-side fix (DT-019)

References:
* [DT-019](https://gitlab.com/open-works/clade/-/work_items/100)

---

## [0.6.0] — 2026-09-02

### Added
- `Affinity.is_derived` field — distinguishes a materialised pair produced
  by transitive closure from a direct one; both are returned together by
  `affinities_of()` / `affinities_of_grouped()` (DD-018)
- `AffinityRule.shared` keyword-only parameter (default `False`) — opt-in,
  per-rule consent for a model to act as a pivot connecting two declared
  relationships under the same `channel` (DD-018)
- `clade.E003` system check — rejects a declared-rule junction where
  `shared` consent isn't unanimous across every rule touching it, or is
  given on only one side (DD-018)
- Declared-rule graph closure — once every rule at a junction consents,
  Clade derives and stores the transitive Affinity pairs automatically,
  keeping them correct as bridging instances are saved, deleted, or change
  value (DD-018)
- Affinity concept guide (`concepts/affinity.md`) extended with the
  transitivity mechanism, `shared`, and `clade.E003` (DQ-017, DD-018)

References:
* [DQ-017](https://gitlab.com/open-works/clade/-/work_items/78)
* [DD-018](https://gitlab.com/open-works/clade/-/work_items/88)

---

## [0.5.0] — 2026-08-21

### Added
- `Affinity` model and `AffinityRule` declarative descriptor — materialised,
  non-hierarchical relationships between any two `CladeNode` subclasses that
  share an attribute value under a named `channel` (DD-004, DD-005)
- `clade.E001` / `clade.E002` system checks — enforce per-model `channel`
  uniqueness and a scalar-field-only allowlist for `AffinityRule` (DD-005)
- Bidirectional `post_save` / `post_delete` signal registry — recalculates
  `Affinity` rows whenever either the declaring model or a passive target
  model is saved or deleted, so neither side goes stale (DD-005)
- `affinities_of()` / `affinities_of_grouped()` read helpers, proxied as
  `CladeNode.affinities()` / `.affinities_grouped()` and on `NodeManager`
  (DD-005)
- `HeterogeneousAffinityError` — raised when `affinities_of()` would
  otherwise need to merge querysets across more than one target model
- Full documentation site (Sphinx + Furo + MyST-Parser): quickstart,
  core-concepts, kinship, and Affinity guides, plus an autodoc-generated
  API reference — published on Read the Docs (DQ-017)
- `README.md` / `README.fr.md` Affinity usage examples

### Changed
- CI release job promoted to Stage 2 (DT-010) — GitLab Release now created
  automatically from `CHANGELOG.md` on tag push

### Fixed
- `.codecov.yml` — component paths corrected to the project's actual flat
  layout; orphaned `py312` flag removed

References:
* [DD-004](https://gitlab.com/open-works/clade/-/work_items/4)
* [DD-005](https://gitlab.com/open-works/clade/-/work_items/5)
* [DT-010](https://gitlab.com/open-works/clade/-/work_items/31)
* [DQ-017](https://gitlab.com/open-works/clade/-/work_items/78)

---

## [0.4.0] — 2026-07-07

### Added
- `NLevel` — internal `Func` expression wrapping the PostgreSQL `nlevel(path)`
  function; used by `cousins_of()` for exact-depth filtering (DD-016)
- `NodeQuerySet.piblings_of()` / `node.piblings()` — siblings of a node's
  parent; pure composition of `siblings_of()`, no new SQL (DD-016)
- `NodeQuerySet.niblings_of()` / `node.niblings()` — children of a node's
  siblings; pure composition of `siblings_of()`, no new SQL (DD-016)
- `NodeQuerySet.cousins_of(node, degree=2)` / `node.cousins(degree=2)` —
  symmetric-degree cousin queries (DD-016); PostgreSQL dispatch via the
  `descendant_of` ltree lookup and `NLevel`, fallback via `__startswith` and
  `Length`/`Replace` dot-counting
- `NodeManager` proxies for the three new methods
- `kinship_tree` / `pg_kinship_tree` fixtures — additive extended-tree
  fixtures dedicated to the three new relationships (kept separate from
  `tree` / `pg_tree` to avoid breaking existing leaf-node assertions)
- 18 SQLite unit tests, 5 PostgreSQL dispatch tests, and 14 PostgreSQL
  integration parity tests for extended kinship
- `README.md` / `README.fr.md` usage examples for `piblings()`, `niblings()`,
  `cousins()`

References:
* [DD-016](https://gitlab.com/open-works/clade/-/work_items/56)

---

## [0.3.0] — 2026-06-13

### Added
- `LtreeField` — custom `CharField` subclass; returns `ltree` on PostgreSQL,
  `varchar(N)` on all other backends; registers `ancestor_of` (`@>`) and
  `descendant_of` (`<@`) lookups (DT-015)
- `ConditionalAlterField` — custom migration operation; executes
  `ALTER COLUMN … TYPE ltree` on PostgreSQL only, no-op on other backends (DT-015)
- `NodeQuerySet` PostgreSQL dispatch — `ancestors_of` and `descendants_of` use
  native ltree operators on PostgreSQL, `__in` / `__startswith` fallback elsewhere
- Integration test suite — 26 parity tests SQLite vs PostgreSQL
  (`test_integration.py`, `test_hierarchy_pg_dispatch.py`)
- `tests/settings_integration.py` — dedicated Django settings for integration tests,
  credentials injected via `CLADE_DB_*` environment variables
- `tox -e integration` and `tox -e integration-ci` environments (DQ-011)
- CI `integration-ci` job — PostgreSQL 16 service, ltree on `template1`,
  triggered on version tags and scheduled pipelines

### Changed
- `CladeNode.path` field type updated from `CharField` to `LtreeField` (DT-015)
- `pyproject.toml`: `passenv` added to `integration-ci` for `CLADE_DB_*` variables
- `.gitlab-ci.yml`: `POSTGRES_HOST_AUTH_METHOD` set to `trust`; ltree enabled on
  `template1` before Django creates the test database

### Fixed
- ltree operators `@>` / `<@` are inclusive — `.exclude(pk=node.pk)` added to
  `ancestors_of` and `descendants_of` PostgreSQL branches

---

## [0.2.0] — 2026-05-14

### Added
- `CladeNode` abstract base class with `parent` FK and `path` field (DA-012, DD-013)
- `ADOPT` custom `on_delete` callable — re-parents children to grandparent on
  deletion, works with both `instance.delete()` and `QuerySet.delete()` (DD-014)
- Path maintenance via `post_save` and `post_delete` signals, SQLite backend (DD-013)
- `NodeQuerySet`: `ancestors_of`, `descendants_of`, `siblings_of`, `root_of`
- `CladeNode` instance methods: `ancestors()`, `descendants()`, `siblings()`,
  `root`, `is_root`, `is_leaf`
- Test infrastructure: `SimpleNode`, `AdoptNode`, reference tree fixture, `conftest.py`
- Full test suite: path maintenance, hierarchy queries, ADOPT deletion

### Changed
- CI: `--no-migrations` for standard test runs; `migrations` job on MR→staging
- CI: branching strategy `feature/* → update/x.y.z → staging → main`
- CI: remove `|| [ $? -eq 5 ]` workaround — real tests now collected
- Toolchain: `flake8` + `black` + `isort` + `basedpyright` (aligned with ndict-tools)
- Toolchain: `*.django.txt` naming convention for Django-specific requirements
- Toolchain: `typeCheckingMode` standard (django-stubs compatibility)

### Fixed
- `ADOPT` refactored as class-based callable (basedpyright `reportFunctionMemberAccess`)

---

## [0.1.0] — 2026-04-25

### Added
- Django module scaffolding: `src/clade/` structure (`__init__.py`, `apps.py`,
  `models.py`, `migrations/`)
- `tests/settings.py`: minimal pytest-django settings, SQLite in-memory database
- `pyproject.toml`: packaging metadata completed for PyPI distribution
  (classifiers, keywords, project URLs)
- CI pipeline green on all quality and test jobs
- codecov.io connected with repository token

---

## [0.0.5] — 2026-04-24

### Added
- Repository structure and standard project files
- GitLab labels, milestones, and issue/MR templates
- CI pipeline skeleton (lint, type, security, test)
- `pyproject.toml` with full toolchain configuration (Ruff, Pyright, Bandit, tox, uv)
- Design decisions DD-001 to DT-010 documented as [GitLab issues](https://gitlab.com/open-works/clade/-/issues?label_name=type%3A+decision)
- DT-010: progressive release strategy (manual → semi-auto → fully automated)
- Package distributed as `django-clade` on PyPI; Django module name is `clade`

---

[Unreleased]: https://gitlab.com/open-works/clade/-/compare/v0.9.0...HEAD
[0.9.0]: https://gitlab.com/open-works/clade/-/releases/v0.9.0
[0.8.0]: https://gitlab.com/open-works/clade/-/releases/v0.8.0
[0.7.0]: https://gitlab.com/open-works/clade/-/releases/v0.7.0
[0.6.0]: https://gitlab.com/open-works/clade/-/releases/v0.6.0
[0.5.0]: https://gitlab.com/open-works/clade/-/releases/v0.5.0
[0.4.0]: https://gitlab.com/open-works/clade/-/releases/v0.4.0
[0.3.0]: https://gitlab.com/open-works/clade/-/releases/v0.3.0
[0.2.0]: https://gitlab.com/open-works/clade/-/releases/v0.2.0
[0.1.0]: https://gitlab.com/open-works/clade/-/releases/v0.1.0
[0.0.5]: https://gitlab.com/open-works/clade/-/releases/v0.0.5
