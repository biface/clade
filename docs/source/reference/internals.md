# Going further: clade's internals

```{warning}
Nothing on this page is public API. The modules, functions and classes
described here may change in any release, without deprecation
({ref}`deprecation-policy`). Import from the public surface of
{doc}`api` in your project; read this page to understand, debug or
contribute to clade.
```

This page follows clade from start-up to a write: how paths are kept, how
deletions rewrite them, how Affinity rows are derived, and which limits of
the database engines bound the statements clade sends. Every function and
class below has a docstring; the private reference at the end of the page
gathers them, and each entry links to its source.

## Module map

| Module | Role | Public names |
|---|---|---|
| `clade` | Package entry point; imports the model-dependent names on first access | its `__all__` |
| `clade.models` | `CladeNode`, the abstract base class | `CladeNode` |
| `clade.managers` | Tree reads, with the backend dispatch | `NodeManager`, `NodeQuerySet` |
| `clade.fields` | Path field, its factories, lookups and expressions, migration operations | its `__all__` |
| `clade.affinity` | Affinity rules, rows, registry, signal handlers and closure | its `__all__` |
| `clade.rebuild` | Rebuild and audit tools | its `__all__` |
| `clade.deletion` | `ADOPT` and the rewrite plan of a deletion | `ADOPT` |
| `clade.signals` | Path maintenance on save and delete | none |
| `clade.checks` | System checks | none (identifiers only, {doc}`checks`) |
| `clade.apps` | Application config: wiring of signals and checks | none |
| `clade._batching` | Statement sizes read from the backend | none |
| `clade._discovery` | Discovery of the concrete `CladeNode` subclasses | none |
| `clade.management.commands.clade_rebuild` | The `clade_rebuild` command | the command and its options |

## Start-up

Importing `clade.apps` registers `affinity_rules` as a `Meta` option, so
that models declaring it can be imported at all. This relies on Django's
`options.DEFAULT_NAMES`, an undocumented internal of Django; the CI job on
the latest Django release guards it.

`CladeConfig.ready()` then wires two independent sets of signals and
registers the system checks:

1. **Path maintenance** (`clade.signals`) is connected to every concrete
   `CladeNode` subclass already loaded, found by `_discovery`, and, through
   Django's `class_prepared` signal, to subclasses declared later. Each
   connection carries a `dispatch_uid`, so a reload never connects a
   handler twice.
2. **Affinity** (`clade.affinity.register_affinity_signals()`) builds the
   registry of declared rules once, resolves their target models, and
   precomputes what the write paths need: the consented pivots, the shared
   channels, the rule fields of each model. It connects `pre_save`,
   `post_save` and `post_delete` on both sides of each rule, sources and
   targets, so that neither side goes stale.

`_discovery.iter_installed_subclasses()` keeps only the models of the
project's application registry. Classes declared under Django's
`isolate_apps()` linger in `__subclasses__()` until the garbage collector
frees them: the system checks want them, the Affinity registry and
`clade_rebuild` must not see them.

## Keeping paths

A path is the chain of primary keys from the root, joined by dots
(`"1.4.9"`). `get_path_field()` finds the path field whatever its name; no
code writes `"path"` by hand.

- **Before the write**, `CladeNode.save()` enters `signals.guarded_save()`:
  one query reads the stored paths of the new parent and of the node, and
  refuses a parent that is the node itself or one of its descendants. The
  check reads stored paths, never the in-memory ones, which may be stale.
- **After the write**, `on_cladenode_save()` computes the node's path. On a
  move, the node and its whole subtree are rewritten in one `UPDATE`: the
  node gets its exact path, its descendants a new prefix through the
  `ReplacePathPrefix` expression. A path longer than the field's
  `max_length` raises `PathLengthError` before any path is written; the
  subtree costs one read of its longest path, and only when paths grow.
- **Raw saves** (`loaddata`) are left alone: the row is stored as the
  fixture describes it, and its parent may not be loaded yet. The rebuild
  tools restore consistency after a load.

`save()` runs in `transaction.atomic(savepoint=False)`, so a refused path
rolls back the node's own write.

## Deleting

`on_delete` decides what happens to the descendants, and
`on_cladenode_delete()` returns early for the values that leave none:
`CASCADE`, `PROTECT` and `RESTRICT`.

`ADOPT` is an `on_delete` callable, the mechanism Django uses for
`CASCADE`, so it works for `instance.delete()` and `QuerySet.delete()`
alike. During collection it moves each direct child under its nearest
surviving ancestor (several parents in one batch, or a node with one of
its descendants, included) and records a rewrite plan on the deleted
instances. The first `post_delete` of the deletion runs the plan once:
one `UPDATE` per deleted node with surviving descendants, deepest first,
replacing the node's stored path by its parent's. The cost does not depend
on the size of the subtrees. The `IN` lists of the plan are sized by
`_batching`.

Any other `on_delete` value, reached only when a project silences
`clade.E005`, falls back to a recomputation of every descendant path.

## Reading the tree and backend dispatch

`NodeQuerySet` chooses its SQL from `connection.vendor`, behind one public
API:

- On PostgreSQL, the path is an `ltree` column, and reads use its
  operators through the `AncestorOf` (`@>`) and `DescendantOf` (`<@`)
  lookups and the `NLevel` expression (`nlevel()`).
- Elsewhere, the path is a `VARCHAR`. Ancestors are read through an
  `__in` list of the prefixes of the path; descendants through the
  `DescendsFrom` lookup, a half-open range on the path
  (`path >= 'P.' AND path < 'P/'`), which every engine serves from the
  path's index, unlike `LIKE 'P.%'`.
- Siblings, piblings and niblings compare `parent_id` and never load the
  parent; the roots of a forest share no kinship.

`ConditionalAlterField` turns the column into `ltree` on PostgreSQL only;
`AddPathGistIndex` adds the opt-in GiST index there.

## Affinity rows

The rows are materialised, never computed at read time: one row per pair
and channel, under a unique constraint, in a single table keyed by content
types.

- **Resync on save.** `on_affinity_pre_save()` keeps the stored values of
  the rule fields; `on_affinity_save()` resynchronises only the rules
  whose field changed. A save that changes no rule field writes nothing,
  which is also why a save does not repair rows written outside `save()`.
- **Stored values.** `Affinity.value` holds the text of the value as the
  database returns it (`_affinity_value()`), so that equal values written
  in different forms share one group.
- **Closure.** On a shared channel, rows chain through the consented
  pivots ({doc}`../concepts/affinity`). For each `(channel, value)` group
  touched by a write, `_closure_pairs()` unites the pivots joined by
  direct rows (union-find) and derives the pairs of each component;
  `_group_difference()` compares them with the stored derived rows. Only
  the difference is written, and derived rows still justified keep their
  primary keys.
- **Bulk inserts** go through `_bulk_create_affinities()`, sized by
  `_batching`; partner reads use subqueries, never literal key lists.

The checks `clade.E003` and `clade.E006` share one walk of the rule graph,
`checks._junctions()`: the models that join two rules of one channel. The
closure pivots on the same junctions, which keeps the checks and the
engine in step.

## Statement sizes

`_batching` bounds every bulk write and every literal `IN` list by the
limits the backend reports, never by a constant of clade's:

- SQLite: Django's own batch sizes, and for an `IN` list the variable limit
  less the other variables of the statement (`in_chunks(..., reserved=)`).
- MariaDB: the server's `max_allowed_packet`, read once per connection,
  divided by an upper bound of the encoded size of a row or a value.
- PostgreSQL: no limit from the backend, one statement.

`bulk_update()` also stops at a fixed number of rows per statement: Django
writes it as one `CASE` branch per row, and its cost grows with rows times
branches whatever the backend allows.

## Rebuild tools

`rebuild_paths()` reads `(pk, parent, path)` once, computes the paths in
memory from the roots down, refuses cycles, orphans and paths too long
before writing, and writes only the paths that differ.
`rebuild_affinities()` plans each channel: the direct rows of each rule
come from one join run by the database on the two default managers, so
that values compare as they do on save; then the closure. Deletions are
written first, then insertions, in one transaction. With `check=True`
both compute the same report and write nothing.

## Migrations

clade's migrations run no code of clade, so that a later change to that
code never changes what an old migration does. `0003` needs to know which
rules are symmetric, which the migration state does not carry: it reads
the declared attributes of the live `Meta.affinity_rules`, public with
that option, and resolves their target models through Django's app
registry. Keep it that way when a migration needs model knowledge.

## Private reference

The entries below are generated with `:private-members:`; those already
documented in {doc}`api` are left out.

### `clade.managers`

```{eval-rst}
.. automodule:: clade.managers
   :no-index:
   :ignore-module-all:
   :members:
   :private-members:
   :exclude-members: NodeManager, NodeQuerySet
```

### `clade.fields`

```{eval-rst}
.. automodule:: clade.fields
   :no-index:
   :ignore-module-all:
   :members:
   :private-members:
   :exclude-members: LtreeField, ConditionalAlterField, AddPathGistIndex, PathLengthError, lineage, descent, get_path_field
```

### `clade.signals`

```{eval-rst}
.. automodule:: clade.signals
   :no-index:
   :members:
   :private-members:
```

### `clade.deletion`

```{eval-rst}
.. automodule:: clade.deletion
   :no-index:
   :ignore-module-all:
   :members:
   :private-members:
   :exclude-members: ADOPT
```

### `clade.affinity`

```{eval-rst}
.. automodule:: clade.affinity
   :no-index:
   :ignore-module-all:
   :members:
   :private-members:
   :exclude-members: AffinityRule, Affinity, HeterogeneousAffinityError, affinities_of, affinities_of_grouped
```

### `clade.checks`

```{eval-rst}
.. automodule:: clade.checks
   :no-index:
   :members:
   :private-members:
```

### `clade.rebuild`

```{eval-rst}
.. automodule:: clade.rebuild
   :no-index:
   :ignore-module-all:
   :members:
   :private-members:
   :exclude-members: rebuild_paths, rebuild_affinities, PathReport, ChannelReport, AffinityReport
```

### `clade.apps`

```{eval-rst}
.. automodule:: clade.apps
   :no-index:
   :members:
   :private-members:
```

### `clade._batching`, `clade._discovery`

```{eval-rst}
.. automodule:: clade._batching
   :no-index:
   :members:
   :private-members:

.. automodule:: clade._discovery
   :no-index:
   :members:
   :private-members:
```

### `clade_rebuild` command

```{eval-rst}
.. automodule:: clade.management.commands.clade_rebuild
   :no-index:
   :members:
   :private-members:
```
