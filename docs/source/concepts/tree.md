# The Node Tree

Clade's primary data model is a **tree of nodes**: each node has one parent
and zero or more children, forming a hierarchy rooted at a single ancestor.
This page covers how that tree is represented, stored, and queried.

## The core concept

A tree in Clade is a directed acyclic graph where every node has at most one
parent. This is the natural shape for the data Clade was built for —
genealogy, org charts, taxonomies, category trees — and it maps cleanly onto
relational tables without needing a general graph model. Clade deliberately
does not support multiple parents per node; if your data needs that, it's
outside Clade's scope.

## `CladeNode`: one abstract class, zero configuration

You get a working tree by inheriting from `CladeNode` and adding your own
fields — nothing else:

```python
from django.db import models
from clade.models import CladeNode


class Department(CladeNode):
    name = models.CharField(max_length=255)
```

`CladeNode` is abstract, so `Department` gets its own database table, its
own migrations, and no shared state with any other model in your project.
Everything hierarchy-related — the `parent` field, the `path` field, query
methods, path maintenance on save and delete — comes from `CladeNode` and its
manager. You never write `parent`/`path` yourself: when a model needs
something else than the defaults, it redeclares the field with one of the
two factories `CladeNode` uses, `descent()` for `parent` (to choose the
`on_delete` behaviour, see [Deletion strategies](#deletion-strategies)) and
`lineage()` for `path` (to choose its length or its name, see
[Path length, depth and renaming](#path-length)).

## How the path is stored: Materialized Path

Each node stores its full ancestor chain as a dot-separated string of primary
keys — its **path**. For a small tree:

```
A (pk=1)                 → path = "1"
└── B (pk=2)              → path = "1.2"
    └── D (pk=4)           → path = "1.2.4"
        └── G (pk=6)        → path = "1.2.4.6"
```

Storing the full chain — rather than just a parent pointer — is what lets
ancestors, descendants, and depth-ordering resolve in a **single SQL query**,
with no recursive CTEs and no walking the tree in Python:

```python
# Descendants of a node (the node itself excluded)
Category.objects.filter(path__descends_from=node.path)

# Ancestors of a node
parts = node.path.split(".")
Category.objects.filter(path__in=[".".join(parts[:i]) for i in range(1, len(parts))])

# Depth-ordered, consistently across backends
Category.objects.order_by("path")
```

The path is maintained automatically: creating or moving a node recalculates
its own path, and moving a node with descendants cascades the update to the
whole subtree — you never edit `path` by hand.

`descends_from` is a lookup clade registers on the path field. It selects
every node strictly below the given path and is served by the path field's
index on every backend: a range on the path (`>= "1.2."` and `< "1.2/"`,
`/` being the character right after `.`) on SQLite and MariaDB, the `ltree`
operator `<@` on PostgreSQL, indexed once the opt-in GiST index is in place.
A prefix match such as `path__startswith=node.path + "."` returns the same
rows but compiles to `LIKE`, which none of the three engines serves from the
index. `NodeQuerySet.descendants_of()` and the path maintenance use
`descends_from`. PostgreSQL also offers `descendant_of`, its inclusive,
PostgreSQL-only counterpart (the node itself included).

## One format, two backends

The materialized path format (dot-separated integer PKs) was chosen
specifically because it's compatible with PostgreSQL's `ltree` extension.
That lets Clade offer the same tree behind two different storage strategies
without changing your code:

| Backend | Field type | Path maintenance |
|---|---|---|
| SQLite (and other non-PostgreSQL backends) | plain `CharField` | Django `post_save` signal |
| PostgreSQL with `ltree` | `LtreeField` | database-native |

`LtreeField` is a small custom field (`clade/fields.py`) that extends
`CharField` and only overrides how it reports its column type: `ltree` on
PostgreSQL, ordinary `VARCHAR` everywhere else. Because the two are
API-compatible, the queries above — `path__descends_from`, `path__in`,
`order_by("path")` — work unchanged regardless of which backend is
running underneath. Moving a project from SQLite to PostgreSQL is a schema
migration on `path`'s column type; nothing in your query code changes.

This mirrors Clade's general backend philosophy: use a database's native
tree support when it's available (PostgreSQL + `ltree`), and fall back to a
pure-Django implementation that still gives correct, single-query behaviour
everywhere else.

(gist-index)=
### Indexing on PostgreSQL

The path field carries an ordinary B-tree index (`db_index=True`). On SQLite
and MariaDB it serves every query above: `descends_from` is a range on the
indexed column there. On PostgreSQL, `ancestors_of()` and `descendants_of()`
use the `ltree` operators `@>` and `<@`, and the B-tree operator class of
`ltree` has neither of them (see the
[ltree documentation](https://www.postgresql.org/docs/current/ltree.html)):
without another index, these filters read the whole table. A GiST index
serves both.

That index is opt-in. Add the `AddPathGistIndex` operation to one of your own
migrations:

```python
from django.db import migrations

from clade.fields import AddPathGistIndex


class Migration(migrations.Migration):
    dependencies = [("orgs", "0003_department")]
    operations = [AddPathGistIndex(model_name="department")]
```

- It indexes the model's path field, whatever its name.
- It runs on PostgreSQL only: on other backends it does nothing, so the same
  migration applies everywhere.
- It is not recorded in the migration state, so `makemigrations` never
  proposes to remove it; it is reversible.
- `concurrently=True` builds the index without locking writes. PostgreSQL
  cannot do that inside a transaction, so the migration must set
  `atomic = False`.

A GiST index costs space and slows writes, as any index does. The
performance guide weighs it against the reads it serves, with figures:
see {ref}`perf-gist`.

(path-length)=
## Path length, depth and renaming

### Length is the setting, depth follows

The path field holds at most `max_length` characters: 255 by default. How
deep a tree can go depends on that length *and* on the width of the primary
keys: a path of `L` characters made of `d`-digit keys holds
`(L + 1) // (d + 1)` levels.

| Widest key | Digits | Levels with 255 | Levels with 1,024 |
|---|---|---|---|
| 999 | 3 | 64 | 256 |
| 99,999 | 5 | 42 | 170 |
| 9,999,999 | 7 | 32 | 128 |
| `BigAutoField` ceiling | 19 | 12 | 51 |

The figures assume every key on the path has the widest width: a real tree,
whose older nodes have shorter keys, goes deeper. A model that needs more
depth redeclares its path field with a longer length:

```python
from clade.fields import lineage


class Department(CladeNode):
    name = models.CharField(max_length=255)
    path = lineage(max_length=1024)
```

The length is set per model, never globally. On an existing model, changing
it is an ordinary migration (`AlterField`): nothing on PostgreSQL, where the
column type stays `ltree`; a table rebuild on SQLite; a `MODIFY` of the
column on MariaDB. A model that redefines nothing keeps 255 characters and
gets no migration from this feature.

### The engines set their own ceilings

`max_length` is the length clade allows; the engine may reach its own limit
first. Those limits depend on the engine, its version and its configuration,
so check them in the engine's documentation when you raise `max_length`
well above the default:

- **PostgreSQL** ignores `max_length` on the `ltree` column. The ceiling
  comes from the B-tree index on the path field, whose entries have a
  maximum size: past it, PostgreSQL refuses the row.
- **MariaDB** limits the length of an index key. An indexed path field
  longer than that limit is created without error, but its index silently
  covers a prefix of the path only: lookups stay correct, the index is less
  selective on very long paths.
- **SQLite** stores any length.

### clade refuses a path that does not fit

When a computed path would exceed `max_length`, clade raises
`clade.fields.PathLengthError` instead of leaving the outcome to the engine
(SQLite would store the path, MariaDB in strict mode would refuse it, in
non-strict mode truncate it). The check runs before any path is written, on
creation and on reparenting, for the moved node and for every node of its
subtree. Deleting with `ADOPT` only shortens paths and is never refused.

The same rule applies on PostgreSQL, although `ltree` itself would store the
longer path: the declared length is part of the model, and a model behaves
the same way on every engine.

`PathLengthError` is a subclass of `django.db.DataError`, the error Django
raises when an engine refuses a value too long for its column. Its message
gives the model, the key, the depth, the length and the field to redeclare;
the attributes `model`, `pk`, `path`, `max_length` and `field_name` carry
the same information.

`CladeNode.save()` runs inside a transaction (`transaction.atomic` with
`savepoint=False`), so that the path maintenance belongs to the same
transaction as the node's own write: a refused save leaves nothing behind,
neither a new node with an empty path nor a moved node with a stale one.
Inside a transaction of your own, the refusal marks that transaction for
rollback, as any database error would.

### Renaming the path field

The path field may have another name. Remove the inherited field, declare
`lineage()` under the new name, and order on it:

```python
class Department(CladeNode):
    name = models.CharField(max_length=255)
    path = None
    trail = lineage()

    class Meta(CladeNode.Meta):
        ordering = ["trail"]
```

clade finds the field whatever its name: it is the model's only
`LtreeField`, returned by `clade.fields.get_path_field(model)`. Querying,
path maintenance and deletion all go through that resolver. The `parent`
field keeps its name.

### System checks

Two checks run with `manage.py check` on the path field and `parent`
({doc}`../reference/checks` lists every check of clade):

- **`clade.W001`** (warning) — the path field lacks `blank=True`,
  `editable=False` or `db_index=True`, or `parent` is not a nullable,
  blank foreign key to the model itself. The check looks at these
  attributes only: a hand-written field that has them passes, whatever its
  length, name, `on_delete` or `related_name`. Redeclaring the field with
  `lineage()` or `descent()` always satisfies it.
- **`clade.E004`** (error) — the path field is renamed but `Meta.ordering`
  still names `"path"`, usually because `Meta` inherits from
  `CladeNode.Meta`. Django also reports `models.E015` when no field is
  called `path`; when another field has that name, the ordering would
  silently use it.

(moving-a-node)=
## Moving a node

Assign a new parent and save: the node and its whole subtree get their new
paths in the same transaction.

```python
node.parent = new_parent
node.save()
```

A node cannot be moved under itself or under one of its descendants: the
tree would lose its root and the `parent` keys would form a cycle.
`save()` refuses such a move with `ValueError` before writing anything, so
a transaction of your own stays usable after catching it. `full_clean()`
reports the same refusal as a `ValidationError` on `parent`, which forms
built on the model display next to the field.

The check reads the paths as stored, not those of the instance in memory:
an instance loaded before one of its ancestors moved is checked, and moves
its subtree, correctly.

Only `save()` maintains paths and refuses cycles. `QuerySet.update()`,
`bulk_update()` and raw SQL send no signal: a parent changed that way
leaves the paths of the moved subtree unchanged and is not checked.
`clade_rebuild --check` finds such writes and `rebuild_paths()` repairs
them: see {ref}`perf-bypass`.

(deletion-strategies)=
## Deletion strategies

Deleting a node with children raises a question Clade doesn't answer for
you implicitly: what happens to those children? The `parent` foreign key
accepts four `on_delete` values, so you choose per model:

- **`CASCADE`** (Django's built-in) — deletes the node and its entire
  subtree.
- **`ADOPT`** (Clade's own) — re-parents the deleted node's direct children
  to *its* parent (their grandparent), then deletes the node alone. The
  rest of each child's own subtree is untouched; only the immediate
  children move up one level.
- **`PROTECT`** (Django's built-in) — refuses to delete a node that has
  children (`ProtectedError`), even when they are deleted in the same call.
- **`RESTRICT`** (Django's built-in) — refuses to delete a node whose
  children would survive it (`RestrictedError`); deleting the node with
  its whole subtree, in one `QuerySet.delete()`, is accepted.

```{note}
On MariaDB and MySQL, `RESTRICT` refuses that last case with an
`IntegrityError`. These engines check a foreign key as each row is deleted,
not at the end of the statement
([MySQL documentation](https://dev.mysql.com/doc/en/ansi-diff-foreign-keys.html)),
and Django deletes the subtree's rows in one `DELETE` without clearing
their `parent` first, as its `CASCADE` does on such engines. Delete the
subtree from the leaves up, one level per `delete()`, or declare `CASCADE`
on models whose subtrees are deleted whole.
```

None of the four leaves a path to recompute row by row. Any other value
(`SET_NULL`, `SET_DEFAULT`, `SET(...)`, `DO_NOTHING`, and the `DB_*`
options of Django 6.1, which run in the database without the signals Clade
relies on) is refused by the system check `clade.E005`.

```python
from clade.deletion import ADOPT
from clade.fields import descent


class Department(CladeNode):
    name = models.CharField(max_length=255)
    parent = descent(on_delete=ADOPT)
```

`descent()` returns the same nullable foreign key to the model itself that
`CladeNode` declares, with the `on_delete` behaviour you choose
(`related_name` stays `"children"` unless you pass another one).

`ADOPT` is implemented as a proper `on_delete` callable — the same mechanism
Django uses for `CASCADE` and `SET_NULL` — rather than as an override of
`.delete()`. That distinction matters: overriding `.delete()` on the model
only catches deletion through a single instance; it's silently bypassed by
`QuerySet.delete()` (bulk deletion), which Django routes through the
`on_delete` callables directly. `ADOPT` works correctly either way.

If the deleted node is a root (no parent of its own), its children become
new roots. That's expected behaviour for `ADOPT`, not an error case to guard
against.

`ADOPT` is a good fit for organisational or category trees, where the
subtree below a deleted node should generally survive the deletion of one
level. Use `CASCADE` wherever the whole branch really should disappear with
its parent.

## Where to go next

- {doc}`kinship` — the relationship queries built on top of this tree:
  siblings, piblings, niblings, cousins.
- {doc}`performance` — what tree operations cost, the GiST index, and
  repairing paths written outside `save()`.
- {doc}`affinity` — a non-hierarchical counterpart to everything on this
  page: relationships between nodes that share attribute values, with no
  parent/child link at all.
