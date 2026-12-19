# API Reference

This page lists clade's public API and documents it from the source
docstrings, through `sphinx.ext.autodoc` and `sphinx.ext.napoleon`
([DQ-017](https://gitlab.com/open-works/clade/-/work_items/78)). The
narrative guides ({doc}`../concepts/tree`, {doc}`../concepts/kinship`,
{doc}`../concepts/affinity`) explain how the pieces fit together; the
system checks have their own page, {doc}`checks`.

(api-public)=
## What is public

The public API is defined by
[DA-021](https://gitlab.com/open-works/clade/-/work_items/133). It is made
of:

- the names exported by `clade` itself;
- the names listed in the `__all__` of the public submodules, imported
  from those submodules as in Django (`from clade.affinity import
  AffinityRule`): `clade.models`, `clade.managers`, `clade.fields`,
  `clade.affinity` and `clade.rebuild`, plus `ADOPT` in `clade.deletion`;
- the members of the public classes whose names do not start with an
  underscore;
- the lookup names of the path field (see [Lookups](#api-lookups));
- the `manage.py clade_rebuild` command and its options;
- the system check identifiers, `clade.E001` to `clade.E006` and
  `clade.W001`.

Everything else is internal: the signal handlers, the deletion machinery
apart from `ADOPT`, the check functions, the application config, the
modules whose names start with an underscore, and the lookup and
expression classes of `clade.fields`. Internal code may change in any
release, without notice. {doc}`internals` describes it for contributors.

A public name changes only through the deprecation policy of
{doc}`compatibility`. Every page below documents a public name, and a test
keeps this page and the `__all__` lists in step.

`clade` exports these names: `ADOPT`, `LtreeField`, `ConditionalAlterField`,
`AddPathGistIndex`, `PathLengthError`, `lineage`, `descent`,
`get_path_field`, `rebuild_paths`, `rebuild_affinities`, `CladeNode`,
`Affinity`, `AffinityRule` and `HeterogeneousAffinityError`. The last six
need Django's application registry: `clade` imports them on first access,
and accessing one before `django.setup()` raises `AppRegistryNotReady`, as
importing its module would.

### Typing

clade ships a `py.typed` marker and is checked in strict mode by
[basedpyright](https://docs.basedpyright.com/). `NodeQuerySet` and
`NodeManager` are generic in the node model: `CladeNode.objects` is a
`NodeManager[Self]`, so with
[django-stubs](https://github.com/typeddjango/django-stubs) installed,
`Department.objects.ancestors_of(node)` is a `NodeQuerySet[Department]`
and `.first()` a `Department | None`. Both classes accept a subscript at
runtime, `NodeQuerySet[Department]` included.

## Tree & hierarchy

### Manager and instance names

Each tree read exists on the manager (and its QuerySet) and on the
instance. The instance name is the manager name without `_of`:

| Manager and QuerySet | Instance | Returns |
|---|---|---|
| `ancestors_of(node)` | `ancestors()` | QuerySet of the node's model |
| `descendants_of(node)` | `descendants()` | QuerySet of the node's model |
| `siblings_of(node)` | `siblings()` | QuerySet of the node's model |
| `piblings_of(node)` | `piblings()` | QuerySet of the node's model |
| `niblings_of(node)` | `niblings()` | QuerySet of the node's model |
| `cousins_of(node, *, degree=2)` | `cousins(*, degree=2)` | QuerySet of the node's model |
| `root_of(node)` | `root` (property) | QuerySet on the manager, instance on the node |
| `affinities_of(node, *, channel=None)` (manager only) | `affinities(*, channel=None)` | QuerySet of the partner model |
| `affinities_of_grouped(node, *, channel=None)` (manager only) | `affinities_grouped(*, channel=None)` | `dict` of model to QuerySet |

The QuerySets are lazy and empty when there is no result. They follow the
model's `Meta.ordering`, by path from `CladeNode` unless a subclass
changes it, so ancestors come root first. Options (`degree`, `channel`)
are taken by keyword only.

### Properties and their cost

| Property | Cost |
|---|---|
| `is_root` | None: reads `parent_id`. |
| `is_leaf` | One query on each access, not cached. |
| `root` | One query on each access, not cached. On a node not saved yet, whose path is empty, it raises the model's `DoesNotExist`. |

Read `root` or `is_leaf` once into a variable when a loop needs it more
than once.

### CladeNode

```{eval-rst}
.. autoclass:: clade.models.CladeNode
   :members:
   :show-inheritance:
```

### Manager and QuerySet

The methods of `NodeManager` are shortcuts for the `NodeQuerySet` methods
of the same name, so that they read as `Department.objects.siblings_of(node)`.

```{eval-rst}
.. autoclass:: clade.managers.NodeManager
   :members:
   :show-inheritance:

.. autoclass:: clade.managers.NodeQuerySet
   :members:
   :show-inheritance:
```

### Deletion

`on_delete` on the parent foreign key accepts `CASCADE`, `ADOPT`, `PROTECT`
and `RESTRICT`; `clade.E005` refuses any other value
({ref}`deletion-strategies`).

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

(api-lookups)=
### Lookups

The path field registers three lookups. Their names are public; the
classes that implement them are not.

| Lookup | Selects | Backends |
|---|---|---|
| `descends_from` | The nodes strictly below a path, the path itself excluded. | All; served by the path field's index |
| `descendant_of` | The nodes at or below a path (ltree `<@`). | PostgreSQL only |
| `ancestor_of` | The nodes at or above a path (ltree `@>`). | PostgreSQL only |

The right-hand side is a path or an expression yielding one:

```python
from django.db.models import OuterRef

Department.objects.filter(path__descends_from="1.2")
Department.objects.filter(path__descends_from=OuterRef("path"))
```

Use `descends_from` in portable code. The two ltree lookups are inclusive
and exist on PostgreSQL only; clade's own reads use them where they serve
an index.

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
