# API Reference

This page is generated from source docstrings via `sphinx.ext.autodoc` and
`sphinx.ext.napoleon` (DD-017). It documents Clade's public surface only —
internal wiring (signal registration, `django.core.checks` hooks,
PostgreSQL-only lookup/expression classes) is deliberately left out; see the
narrative guides ({doc}`../concepts/tree`, {doc}`../concepts/kinship`,
{doc}`../concepts/affinity`) for how those pieces fit together.

## Tree & hierarchy

### CladeNode

```{eval-rst}
.. autoclass:: clade.models.CladeNode
   :members:
   :show-inheritance:
```

### Manager and QuerySet

```{eval-rst}
.. autoclass:: clade.managers.NodeManager
   :members:
   :show-inheritance:

.. autoclass:: clade.managers.NodeQuerySet
   :members:
   :show-inheritance:
```

### Deletion

```{eval-rst}
.. autodata:: clade.deletion.ADOPT
   :no-value:
```

### Fields

```{eval-rst}
.. autoclass:: clade.fields.LtreeField
   :members:
   :show-inheritance:

.. autoclass:: clade.fields.ConditionalAlterField
   :members:
   :show-inheritance:

.. autoclass:: clade.fields.AddPathGistIndex
   :members: database_forwards, database_backwards, state_forwards
   :show-inheritance:

.. autofunction:: clade.fields.lineage

.. autofunction:: clade.fields.descent

.. autofunction:: clade.fields.get_path_field

.. autoexception:: clade.fields.PathLengthError
   :show-inheritance:
```

### Lookups

```{eval-rst}
.. autoclass:: clade.fields.DescendsFrom
   :show-inheritance:
```

## Rebuild and audit

`rebuild_paths()` and `rebuild_affinities()` are also importable from
`clade` itself. When to use them, and what they cost:
{ref}`perf-bypass`.

```{eval-rst}
.. autofunction:: clade.rebuild.rebuild_paths

.. autoclass:: clade.rebuild.PathReport
   :members: drift

.. autofunction:: clade.rebuild.rebuild_affinities

.. autoclass:: clade.rebuild.AffinityReport
   :members: drift

.. autoclass:: clade.rebuild.ChannelReport
   :members: drift
```

### `manage.py clade_rebuild`

```text
python manage.py clade_rebuild [--model APP_LABEL.MODEL ...] [--check] [--prune]
```

Rebuilds the paths of every concrete `CladeNode` model of the project (or of
the models named with `--model`, repeatable), then the Affinity rows of the
declared rules and their closure, and prints one line per model and per
channel out of line.

- `--check` writes nothing and exits with status 1 when anything is out of
  line.
- `--prune` also deletes the orphan Affinity rows, which a rebuild otherwise
  reports and keeps. It needs every model (not with `--model`) and cannot
  be combined with `--check`.
- A parent cycle, a missing parent or a path too long for its field stops
  the command before the paths of that model are written.

## Affinity

### Declaration

```{eval-rst}
.. autoclass:: clade.affinity.AffinityRule
   :members:
```

### Storage

```{eval-rst}
.. autoclass:: clade.affinity.Affinity
   :members:
   :show-inheritance:
```

### Querying

```{eval-rst}
.. autofunction:: clade.affinity.affinities_of

.. autofunction:: clade.affinity.affinities_of_grouped

.. autoexception:: clade.affinity.HeterogeneousAffinityError
```
