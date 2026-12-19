# System checks

clade validates its configuration through Django's
[system check framework](https://docs.djangoproject.com/en/stable/topics/checks/).
The checks are registered when the `clade` application is ready and carry no
tag: they run with `manage.py check`, and before the commands that run the
checks themselves, such as `migrate`, `runserver` and `test`. A
misconfiguration therefore fails at start-up, in development or in CI,
before any data is written.

Their identifiers are part of the public API ({ref}`api-public`).

## Tree

| Identifier | Level | Reported when |
|---|---|---|
| `clade.W001` | Warning | The path field lacks `blank=True`, `editable=False` or `db_index=True`, or `parent` is not a nullable, blank foreign key to the model itself. Judged on these attributes only: `lineage()` and `descent()` always satisfy it. |
| `clade.E004` | Error | The path field is renamed but `Meta.ordering` still names `"path"`, usually through a `Meta` inherited from `CladeNode.Meta`. |
| `clade.E005` | Error | `parent` is declared with an `on_delete` other than `CASCADE`, `ADOPT`, `PROTECT` or `RESTRICT`: `SET_NULL`, `SET_DEFAULT`, `SET(...)`, `DO_NOTHING`, or one of the `DB_*` options of Django 6.1, which run in the database without the signals clade relies on. |

The guide {doc}`../concepts/tree` explains the path field
({ref}`path-length`) and the deletion strategies
({ref}`deletion-strategies`).

## Affinity

| Identifier | Level | Reported when |
|---|---|---|
| `clade.E001` | Error | Two rules of one model's `Meta.affinity_rules` use the same `channel`, even towards different target models. |
| `clade.E002` | Error | A rule's `local_field` or `target_field` is not one of the allowed scalar field types (no `ManyToManyField`, file, binary, JSON, float or relation field). |
| `clade.E003` | Error | A model joins two rules of one channel (a junction) but not every rule touching it under that channel sets `shared=True`. |
| `clade.E006` | Error | At a junction where every rule consents, a model takes part in the channel through two fields or more: a pair of its nodes could be due in two value groups, which the Affinity table cannot store. Match the model on one field, or give the rules distinct channel names. |

The guide {doc}`../concepts/affinity` explains channels, consent and the
closure through shared models.

## Silencing a check

Django's `SILENCED_SYSTEM_CHECKS` setting hides a check:

```python
SILENCED_SYSTEM_CHECKS = ["clade.W001"]
```

A warning can be silenced once you know why it fires: `clade.W001` only
reports attributes, and a hand-written field may have reasons to differ.
An error means that clade cannot guarantee its data for that
configuration, and silencing it does not change what clade does:

- `clade.E005` silenced: for `SET_NULL`, `SET_DEFAULT` and `SET(...)`,
  clade recomputes the paths row by row from the instances in memory;
  `DO_NOTHING` and the `DB_*` options leave the children's rows to the
  database, out of clade's reach, and their paths go stale.
  `clade_rebuild --check` finds them.
- `clade.E006` silenced: the save that brings a pair into a second value
  group fails with `IntegrityError` on the unique constraint of the
  Affinity table, and is rolled back.
- `clade.E003` silenced: the closure never chains through a junction
  without unanimous consent, so the pairs a developer may expect from it
  are not derived.

Before version 0.9.0, the configurations refused by `clade.E005` and
`clade.E006` were accepted; the CHANGELOG gives the upgrade notes.
