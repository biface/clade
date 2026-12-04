# Performance

This page explains what clade's operations cost as a tree or an Affinity
group grows, what v0.8.0 changed, and which costs stay with you: the index
you may add on PostgreSQL, the shape of your Affinity rules, and the writes
that bypass `save()`. The figures come from two reference runs of clade's
benchmark suite; the tables and figures at the end of the page are
generated from them.

(perf-reading)=
## Reading the figures

The benchmark suite (`tox -e benchmark`) measures each operation on trees
and groups of growing size, through real models and real signals. Two runs
are kept under `docs/source/performance/data/`, both taken on the same
development machine with PostgreSQL 18, Python 3.12 and Django 5.2:

- the **baseline**, v0.7.0's code with the two bug fixes of v0.8.0 that
  change results (#108, #109), before any optimisation;
- the **final run**, v0.8.0's code.

Absolute times depend on that machine. What carries over to yours is the
**growth class** of each operation, and the number of SQL statements it
sends.

- **Times** are the minimum over the rounds of a measurement. **Queries**
  are the statements one call sends.
- **Shapes.** A *flat* tree is a root and its N − 1 children; a *balanced*
  tree gives every node four children; a *chain* is as deep as it is long.
  N runs from 100 to 100,000, and the size n of a closed Affinity component
  from 10 to 1,000. The chain stops where the path field is full:
  with the default `max_length` of 255, clade refuses it past 32 levels
  (see {ref}`path-length`), so it never spans the two decades a class
  needs and is reported as *insufficient range*.
- **Classes.** *Constant* and *logarithmic* are decided on the growth over
  the whole range of N; *linear* and *polynomial* on the exponent *k* of an
  approximation a + b·N^k, which sets the fixed cost apart. An
  **output-sensitive** operation is linear because its result is: returning
  the 99,999 descendants of a root cannot cost less than reading them.

**Comparing the two runs.** Every measured write is rolled back after each
round, and on PostgreSQL a rolled-back write leaves a dead version of every
row it touched. In the baseline, the reads of a tree were measured after
writes that rewrote the whole tree, so they scanned more pages than the
tree holds. The final run compacts its tables once they are built and
measures the reads first. For reads, compare the growth classes of the two
runs, not their ratios. The writes of one tree still follow one another in
both runs: the last ones carry the dead versions of those before them.

(perf-changes)=
## What v0.8.0 changes

Every write of v0.8.0 sends a number of statements that no longer depends
on the size of the tree or of the group. Times at N = 100,000 (n = 1,000
for a closed Affinity component), baseline then final:

| Operation | Baseline | Final | Queries |
|---|---|---|---|
| Move the whole tree under a new node (`reparent_subtree`), flat / balanced | 20.3 s / 17.8 s | 0.69 s / 0.86 s | 100,003 → 4 |
| Delete the root under `ADOPT` (`adopt_delete_root`), flat / balanced | 20.3 s / 50.8 s | 2.09 s / 0.93 s | 101,003 / 199,999 → 5 |
| Save a direct-group source unchanged (`resave_unchanged`) | 3.30 s | 440 µs | 4 → 2 |
| Save a closure member unchanged (`resave_member`) | 18.95 s | 466 µs | 9 → 2 |
| Delete a closure member (`delete_member`) | 20.26 s | 1.09 s | 8 → 5 |
| A closure member leaves its value (`leave_member`) | 18.39 s | 1.10 s | 8 → 8 |

Moving a subtree and deleting under `ADOPT` are 10 to 50 times faster. They
stay linear: every path of the moved subtree, or below the deleted node,
is rewritten, in one statement. A save that changes no rule field is now
constant, whatever the size of its groups. Deleting a member of a closed
component, or moving it out of its value, is 17 to 19 times faster: only
its own rows are deleted, the rest of the component stays in place.

```{figure} ../performance/figures/v0-8-0-baseline-postgresql18-vs-v0-8-0-final-postgresql18-postgresql-reparent_subtree.svg
:alt: Time to move a subtree against the number of nodes, baseline and final run

Moving a subtree: one `UPDATE` per move instead of one per node.
```

```{figure} ../performance/figures/v0-8-0-baseline-postgresql18-vs-v0-8-0-final-postgresql18-postgresql-adopt_delete_root.svg
:alt: Time to delete the root under ADOPT against the number of nodes, baseline and final run

Deleting the root under `ADOPT`: five statements whatever the size.
```

```{figure} ../performance/figures/v0-8-0-baseline-postgresql18-vs-v0-8-0-final-postgresql18-postgresql-resave_unchanged.svg
:alt: Time to resave a direct-group source without change, baseline and final run

Saving a source without changing its rule fields: constant in the final run.
```

(perf-reads)=
## Reading the tree

- **Constant**: `root`, `is_leaf`, `siblings()`, `piblings()`,
  `niblings()`, and creating a leaf. `siblings()`, `piblings()` and
  `niblings()` compare `parent_id` values and never load the parent; a
  child of a root has no pibling, and `piblings()` returns it without a
  query.
- **Output-sensitive**: `descendants()`, and `siblings()` on a flat tree,
  where every other node is a sibling. Paginate such querysets when the
  result can be large.
- **Growing with the table on PostgreSQL without a GiST index**:
  `ancestors()`, `cousins()`, and moving a leaf. See the next section.

`ancestors()`, `cousins()` and `piblings()` are computed from the path the
instance was loaded with. An instance loaded before one of its ancestors
moved gets the relatives of its former position. If other code may have
moved the tree since the instance was loaded, call `refresh_from_db()`
first. Writes do not have this limit: a save reads the paths as stored.

(perf-gist)=
## Indexing the path on PostgreSQL

On SQLite and MariaDB, the B-tree index of the path field serves every tree
query: `descends_from` is a range on the indexed column there, and
`ancestors()` looks up a list of paths. On PostgreSQL, `ancestors()` filters
with the `ltree` operator `@>`, and `cousins()` and the subtree selection
of a move with `<@`; the B-tree operator class of `ltree` provides neither:
without another index, PostgreSQL reads the whole table. The opt-in
`AddPathGistIndex` operation adds the GiST index that serves both (how to
add it: {ref}`gist-index`).

What the final run measured on the balanced tree at N = 100,000:

| Operation | Without GiST | With GiST |
|---|---|---|
| `ancestors()` | 9.2 ms, linear | 0.36 ms, constant |
| `cousins()` | 8.9 ms, polynomial | 1.6 ms, polynomial (lower exponent) |
| `descendants()` | 377 ms, linear | 379 ms, linear |
| Creating a leaf | constant | constant |

- `descendants()` gains nothing: the result is the whole subtree, which
  PostgreSQL reads either way.
- **Moving a leaf** stays linear without GiST (11 to 19 ms at N = 100,000):
  the length check and the `UPDATE` select the moved subtree with `<@`, so
  both scan the table, even for a single node. The suite does not measure
  this move with the index.
- **Rewriting a whole subtree costs more with the index.** Moving the
  whole tree under a new node (`reparent_subtree`) took 1.69 s (flat) and
  2.72 s (balanced) with GiST, against 0.69 s and 0.86 s without: every rewritten path is also
  rewritten in the index. These two measurements run right after the same
  operation without the index, so they also carry its dead row versions
  (see {ref}`perf-reading`); the share due to the index itself is not
  separated.

**Recommendation.** On PostgreSQL, add the GiST index when the table is
large and the application reads ancestors or cousins, or moves nodes one
at a time — the usual case for a tree read far more often than it is
restructured. On a small table, a scan costs no more than the index.
Weigh it when the workload is dominated by moves of large subtrees. On an
existing table in production, build it with `concurrently=True`.

```{figure} ../performance/figures/v0-8-0-baseline-postgresql18-vs-v0-8-0-final-postgresql18-postgresql-ancestors.svg
:alt: Time of ancestors() against the number of nodes, without GiST index

`ancestors()` without the GiST index: the table is scanned.
```

```{figure} ../performance/figures/v0-8-0-baseline-postgresql18-vs-v0-8-0-final-postgresql18-postgresql-ancestors_gist.svg
:alt: Time of ancestors() against the number of nodes, with the GiST index

`ancestors()` with the GiST index: constant.
```

```{figure} ../performance/figures/v0-8-0-baseline-postgresql18-vs-v0-8-0-final-postgresql18-postgresql-cousins_gist.svg
:alt: Time of cousins() against the number of nodes, with the GiST index

`cousins()` with the GiST index.
```

(perf-affinity)=
## The cost of Affinity

Affinity rows are stored, so their cost is the number of rows a value
produces.

- **A direct group** — one source matching N targets — holds N rows. A
  source joining it writes N rows; leaving it or being deleted deletes N
  rows. These operations are linear by nature.
- **A closed component** (`shared=True`, see {doc}`affinity`) of n members
  holds n(n − 1)/2 derived rows. Closing it is quadratic: one pivot joining
  1,000 members writes about 500,000 rows (15.1 s on the reference
  machine). Once closed, a member joining writes its own n rows and a
  member leaving deletes its own rows; the rest of the component is left
  in place.
- **Saves that change no rule field** write no Affinity row; a save that
  changes one resynchronises only the rules matching on that field.
- **Bulk writes** are split according to the backend: SQLite bounds the
  number of parameters of a statement, MariaDB the size of a packet
  (`max_allowed_packet`), PostgreSQL neither. The number of statements of
  a large write therefore grows with its size on SQLite and MariaDB, and
  stays at one on PostgreSQL.

```{figure} ../performance/figures/v0-8-0-baseline-postgresql18-vs-v0-8-0-final-postgresql18-postgresql-close.svg
:alt: Time to close a component against its size, baseline and final run

Closing a component: quadratic, by design.
```

```{figure} ../performance/figures/v0-8-0-baseline-postgresql18-vs-v0-8-0-final-postgresql18-postgresql-delete_member.svg
:alt: Time to delete a member of a closed component against its size, baseline and final run

Deleting a member of a closed component: only its own rows are deleted.
```

The quadratic storage of a closure is a choice of clade (DD-018), kept in
v0.8.0. Keeping its effects small is yours, through the way rules are
declared:

- **Value granularity.** A group is every object sharing one value of a
  channel. A value shared by a large share of your objects makes one large
  group; prefer channels whose values split the objects into small groups.
- **No `shared=True` on hub models.** A pivot joins everything that shares
  its value into one component. Consent on a model whose rows each match a
  few partners, not on one that matches most of the table.
- **Paginate reads.** `affinities()` returns a `QuerySet`: slice it or
  iterate over it rather than loading a large group at once.
- **Rule fields that change often** resynchronise their rules on every
  change. Prefer stable fields as `local_field` and `target_field`.

(perf-bypass)=
## Writes that bypass `save()`

Only `save()` and Django's deletions maintain paths and Affinity rows. The
following write rows without sending clade's signals:

- `bulk_create()`, `QuerySet.update()`, `bulk_update()` and raw SQL: paths
  are not computed, a parent changed that way is neither moved with its
  subtree nor checked for cycles, and no Affinity row is written or
  removed;
- `loaddata` and fixtures, which save with `raw=True`: clade keeps the
  values of the fixture as they are (see {ref}`perf-loaddata`).

Do not count on a later `save()` to repair the Affinity rows: a save that
changes no rule field writes none. Repair goes through the rebuild tools.

### `rebuild_paths()` and `rebuild_affinities()`

```python
from clade import rebuild_affinities, rebuild_paths

rebuild_paths(Department)          # recompute every path from the parent keys
rebuild_affinities()               # recompute every declared rule, then the closure

report = rebuild_paths(Department, check=True)   # write nothing, report
report.drift                                      # True if anything is out of line
```

- **`rebuild_paths(model)`** reads every node once, computes the paths from
  the roots down and writes only those that differ, with `bulk_update()`.
  Nodes no root reaches — in a parent cycle, below one, or under a missing
  parent — and paths longer than the field allows are refused before
  anything is written (`ValueError`, `PathLengthError`). The report gives
  the depth of the tree and the levels still available below its deepest
  node.
- **`rebuild_affinities(models=None)`** compares the rows each declared
  rule produces with the stored ones, then recomputes the closure, and
  writes only the difference, deletions first, in one transaction. Rows
  that no declared rule can produce any more — a rule removed from
  `Meta.affinity_rules`, a model gone — are **orphans**: reported, and
  deleted only with `prune=True`, which needs every model.
- **`check=True`** computes the same report and writes nothing.

`rebuild_affinities()` lets the database decide which values are equal: it
matches the two sides of a rule with a join run by the database, as `save()`
does with a filter. Collations, trailing spaces and numeric types therefore
compare the same way in both — on MariaDB, for instance, under a case- and
accent-insensitive collation (see {doc}`affinity`).

`bulk_update()` writes one `CASE` branch per row, and every row of the
statement walks the branches: a statement costs its rows times its
branches. `rebuild_paths()` therefore writes at most 1,000 rows per
statement, whatever the backend allows; `batch_size` lowers that bound.

The same tools serve as a command:

```bash
python manage.py clade_rebuild                    # rebuild every model
python manage.py clade_rebuild --model orgs.Department
python manage.py clade_rebuild --check            # report; exit status 1 on drift
python manage.py clade_rebuild --prune            # also delete orphan Affinity rows
```

`--check` writes nothing and exits with status 1 when anything is out of
line, so it can run in CI against a copy of production data. Run it before
`--prune`, to see which rows would go.

These are **maintenance operations**: run them without concurrent writes
to the tables involved. `rebuild_affinities()` writes in one transaction;
`rebuild_paths()` reads in one statement and writes in batches, so wrap it
in `transaction.atomic()` if its writes must stand or fall together. In
the final run, rebuilding the paths of 100,000 nodes took about 10 s and
checking them about 0.1 s; rebuilding a direct group of 100,000 rows 3.0 s;
rebuilding a closed component of 1,000 members costs about as much as
closing it.

(perf-loaddata)=
### Loading fixtures

Django's deserialisation saves every object with `raw=True`, in the order
of the fixture, before the objects it points to may exist. clade leaves
such saves alone: the paths stored in the fixture are kept, and no
Affinity row is written during the load. Restore consistency afterwards:

```bash
python manage.py loaddata departments.json
python manage.py clade_rebuild
```

The same procedure applies after adopting clade on an existing table — a
self-referencing foreign key renamed `parent`, a path field added by a
migration — and after any import through `bulk_create()`, which is also
the fastest way to load a large tree: insert the rows, then rebuild.

(perf-anti-patterns)=
## Common anti-patterns

- **Writing inside a read helper.** A property or method that calls
  `save()` turns every read into a write, with the path and Affinity
  maintenance that goes with it.
- **Walking up the tree in Python.** Following `node.parent` level by level
  sends one query per level; `ancestors()` sends one in all.
- **Storing the depth in a field of its own.** The path already holds it
  (its number of labels); a separate field drifts as soon as a node moves
  through `update()` or a raw write.
- **Saving a large import one object at a time.** Each save sends several
  statements; insert with `bulk_create()` and rebuild instead.
- **Fixing a value with `update()`.** The Affinity rows keep describing
  the old value until the next rebuild.

(perf-upgrade)=
## Upgrading to 0.8.0

- **Migration `0004`** adds an index on `(channel, value)` to the Affinity
  table with an ordinary `CREATE INDEX`. On PostgreSQL, writes to that
  table wait while the index builds: on a large table, apply the migration
  when writes can wait.
- **Affinity values stored before 0.8.0** may hold equal values in
  different forms — `"1.5"` and `"1.50"` for a `DecimalField`, one instant
  in two time zones — which split one group into two. A save does not
  rewrite them. Run `python manage.py clade_rebuild --check`, then
  `clade_rebuild` if it reports drift.

The other changes of the release are listed in the changelog.

(perf-results)=
## Results

Both tables are generated by the growth-curve script from the reports
under `docs/source/performance/data/`, without hand editing:

```bash
tox -e growth -- --compare docs/source/performance/data/v0.8.0-baseline-postgresql18.json \
    docs/source/performance/data/v0.8.0-final-postgresql18.json \
    --output docs/source/performance/v0.8.0-comparison.md
tox -e growth -- docs/source/performance/data/v0.8.0-final-postgresql18.json \
    --output docs/source/performance/v0.8.0-final.md
```

Adding `--plots DIR` writes one figure per operation; this page shows a
selection of them.

The comparison gives no figures for the operations added in v0.8.0 — the
GiST variants and the rebuild tools — which only the final run measures:
the second table gives them. For reads, compare classes rather than ratios
(see {ref}`perf-reading`).

```{include} ../performance/v0.8.0-comparison.md
:heading-offset: 1
```

```{include} ../performance/v0.8.0-final.md
:heading-offset: 1
```

## Where to go next

- {doc}`tree` — paths, their length, moving and deleting nodes.
- {doc}`affinity` — rules, transitivity and the backends' collations.
- {doc}`../reference/api` — the rebuild tools and their reports.
