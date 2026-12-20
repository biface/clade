# =============================================================================
# tests/test_query_counts.py — Query-count regression tests (#110, DT-020).
#
# Every clade write and read path is pinned to an exact number of queries.
# The counts below are the v0.7.0 baseline, measured on the code base before
# any v0.8.0 optimisation. An optimisation issue that changes a count updates
# it here in the same merge request:
#
#   reparent of a subtree         N + 4      -> 3, or 4 when the path grows
#                                                          #113
#   ADOPT delete, subtree behind  2N + 7     -> 5          #114
#   CASCADE delete, N children    N + 4      -> 3          #114
#   any CASCADE delete            one SELECT less per node #114
#   siblings / piblings / niblings  2 / 3 / 2  -> 1        #115
#   siblings of a root            1          -> 0          #115
#   Affinity resave, rule fields unchanged  rewrites the group
#                                            -> 2 (snapshot) #119
#   Affinity save, update_fields without rule field  -> 1  #119
#   Affinity closure of a group  wipe + read + INSERTs
#                                -> read + DELETEs of unjustified rows
#                                   + INSERTs of missing ones      #121
#
# Constant-in-N proofs run the same operation at N=10 and N=1000 and expect
# the same count. The N axis is chosen so that it measures what clade does,
# not how Django splits a statement:
#
# - ADOPT grows the subtree *behind* a fixed number of adopted children;
#   the Collector's own batching only depends on the deleted nodes and their
#   direct children.
# - CASCADE stays at N=10, where no Collector batch limit applies on any
#   backend. The flat ADOPT case runs at N=10 and N=1000: one node is
#   deleted, its N children are read in one SELECT and updated in one
#   UPDATE (#114).
# - Affinity writes of N rows add one INSERT per bulk_create batch. The
#   batch size is the backend's (SQLite: 999 parameters per statement;
#   PostgreSQL and MariaDB: unbounded), so the expected count is computed
#   from ``connection.ops.bulk_batch_size`` instead of being hard-coded.
# - On a backend that cannot defer constraint checks (MariaDB), Django's
#   CASCADE first sets a nullable self-referencing FK to NULL, in chunks of
#   ``GET_ITERATOR_CHUNK_SIZE``. That term is computed from the backend
#   features in the same way.
#
# The N=1000 cases carry the ``scale`` marker. A query count does not depend
# on the Python version, so they run once, in the py312 environment on the
# long-support Django release (and in the coverage pass), like coverage
# itself; py311, py313, py314 and the latest-Django environments deselect
# them (#136). The N=10 cases run everywhere.
#
# The ContentType cache is cleared and warmed before every test: otherwise
# the first ``get_for_model`` of a test costs one query, depending on test
# order. A warm cache is also the steady state of a running application.
#
# Affinity INSERT batches follow clade._batching.insert_batch_size() since
# #128; MariaDB's max_allowed_packet is read once by the autouse fixture.
# Since #121, the closure deletes unjustified derived rows by key, in
# clade._batching.in_chunks() lists, or with one DELETE when none of the
# group's derived rows survives; which derived rows a source sync already
# deleted depends on the content type ids and primary keys (a derived row
# is stored in sorted orientation), so that term is computed too.
#
# The rebuild tools (#122) read once per model or channel, plus two
# queries per declared rule for Affinity; their writes are batched by
# update_batch_size() and insert_batch_size().
#
# Refs: DT-020 (#107), #110, #113, #114, #115, #119, #121, #122, #128, #136
# =============================================================================

import math

import pytest
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models.sql.constants import GET_ITERATOR_CHUNK_SIZE

from clade._batching import (
    in_chunks,
    insert_batch_size,
    max_allowed_packet,
    update_batch_size,
)
from clade.affinity import Affinity, _recompute_shared_closure
from clade.fields import get_path_field
from clade.rebuild import rebuild_affinities, rebuild_paths
from tests.models import (
    AdoptNode,
    AffinityDepartment,
    AffinityDepartmentAlt,
    AffinityProject,
    AffinityRelay,
    AffinityTranslation,
    SimpleNode,
)

SIZES = [10, pytest.param(1000, marks=pytest.mark.scale, id="1000")]


@pytest.fixture(autouse=True)
def warm_content_types(db):
    """Make ContentType lookups free and order-independent.

    Also reads MariaDB's ``max_allowed_packet`` once (#128): clade caches
    it per connection, and the first bulk insert of a session would
    otherwise count one more query in whichever test runs first.
    """
    ContentType.objects.clear_cache()
    for model in apps.get_app_config("tests").get_models():
        ContentType.objects.get_for_model(model)
    ContentType.objects.get_for_model(Affinity)
    max_allowed_packet()


def affinity_insert_batches(rows):
    """Number of INSERT statements clade issues for *rows* Affinity rows.

    clade passes ``batch_size=insert_batch_size(...)`` (#128): Django's
    own limit on SQLite, the server's ``max_allowed_packet`` on MariaDB,
    one statement on PostgreSQL. The sizes themselves are checked against
    the backend in tests/test_batching.py.
    """
    if rows == 0:
        return 0
    return math.ceil(rows / insert_batch_size(Affinity, [None] * rows))


def cascade_fk_nulling(model, rows):
    """UPDATEs Django's CASCADE issues to null *rows* self-referencing FKs.

    Mirrors ``django.db.models.deletion.CASCADE``: only for a nullable FK,
    only on a backend that cannot defer constraint checks.
    """
    nullable = model._meta.get_field("parent").null
    if rows == 0 or not nullable or connection.features.can_defer_constraint_checks:
        return 0
    return math.ceil(rows / GET_ITERATOR_CHUNK_SIZE)


def key_chunks(keys):
    """Number of DELETE statements for *keys* primary keys (#121)."""
    return len(list(in_chunks(range(keys))))


def derived_rows_on_side_b(node):
    """Derived rows naming *node* on side ``b`` (sorted orientation).

    A source sync deletes the instance's rows from side ``a`` only, so
    these are the derived rows the closure itself has to delete.
    """
    ct = ContentType.objects.get_for_model(type(node))
    return Affinity.objects.filter(
        content_type_b=ct, object_id_b=node.pk, is_derived=True
    ).count()


def reload(node):
    """A fresh instance, with no related object cached."""
    return type(node).objects.get(pk=node.pk)


def flat(model, n, parent=None, **fields):
    """A node under *parent* with *n* leaf children, reloaded."""
    top = model.objects.create(name="top", parent=parent, **fields)
    for i in range(n):
        model.objects.create(name=f"leaf-{i}", parent=top, **fields)
    return reload(top)


@pytest.fixture
def chain(db):
    """root -> mid -> node -> leaf, plus a pibling and a nibling for node."""
    root = SimpleNode.objects.create(name="root")
    mid = SimpleNode.objects.create(name="mid", parent=root)
    aunt = SimpleNode.objects.create(name="aunt", parent=root)
    SimpleNode.objects.create(name="cousin", parent=aunt)
    node = SimpleNode.objects.create(name="node", parent=mid)
    sister = SimpleNode.objects.create(name="sister", parent=mid)
    SimpleNode.objects.create(name="nibling", parent=sister)
    SimpleNode.objects.create(name="leaf", parent=node)
    return {"root": root, "mid": mid, "node": node}


# ---------------------------------------------------------------------------
# Tree writes
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestTreeCreate:
    """INSERT, SELECT of the parent path (non-root), UPDATE of the path."""

    def test_create_root(self, django_assert_num_queries):
        with django_assert_num_queries(2):
            SimpleNode.objects.create(name="root")

    def test_create_child(self, chain, django_assert_num_queries):
        with django_assert_num_queries(3):
            SimpleNode.objects.create(name="child", parent=chain["root"])

    def test_create_deep_child(self, chain, django_assert_num_queries):
        with django_assert_num_queries(3):
            SimpleNode.objects.create(name="child", parent=chain["node"])

    @pytest.mark.parametrize("n", SIZES)
    def test_create_child_constant_in_siblings(self, n, django_assert_num_queries):
        parent = flat(SimpleNode, n)
        with django_assert_num_queries(3):
            SimpleNode.objects.create(name="child", parent=parent)


@pytest.mark.django_db
class TestTreeResave:
    """A save that changes no parent rewrites no path."""

    def test_resave_root(self, chain, django_assert_num_queries):
        root = reload(chain["root"])
        with django_assert_num_queries(1):
            root.save()

    def test_resave_child(self, chain, django_assert_num_queries):
        node = reload(chain["node"])
        with django_assert_num_queries(2):
            node.save()


@pytest.mark.django_db
class TestTreeReparent:
    """A reparent is constant in the subtree size since #113.

    SELECT of the stored paths (cycle guard, #126), Django's UPDATE of the
    row, one UPDATE of the node and its whole subtree. When the path grows,
    one more SELECT reads the longest descendant path for the length guard
    (#116). A move to the root reads nothing: it cannot close a cycle.
    """

    def test_reparent_leaf(self, chain, django_assert_num_queries):
        """The leaf moves up under the root: its path shrinks."""
        leaf = SimpleNode.objects.get(name="leaf")
        leaf.parent = chain["root"]
        with django_assert_num_queries(3):
            leaf.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_reparent_subtree(self, n, django_assert_num_queries):
        """Root to root: "new" is created after the N leaves, so its key may
        have more digits than "old"'s, depending on N and on the sequence.
        Whether the path grows is read from the two paths, not assumed."""
        top = flat(SimpleNode, n, parent=SimpleNode.objects.create(name="old"))
        top.parent = SimpleNode.objects.create(name="new")
        grows = len(f"{top.parent.path}.{top.pk}") > len(top.path)
        with django_assert_num_queries(3 + grows):
            top.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_reparent_subtree_shorter(self, n, django_assert_num_queries):
        """a -> b -> top moves under a: one label less."""
        a = SimpleNode.objects.create(name="a")
        top = flat(SimpleNode, n, parent=SimpleNode.objects.create(name="b", parent=a))
        top.parent = a
        with django_assert_num_queries(3):
            top.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_reparent_subtree_longer(self, n, django_assert_num_queries):
        """old -> top moves under r -> d, created later: one label more."""
        top = flat(SimpleNode, n, parent=SimpleNode.objects.create(name="old"))
        r = SimpleNode.objects.create(name="r")
        top.parent = SimpleNode.objects.create(name="d", parent=r)
        with django_assert_num_queries(4):
            top.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_reparent_subtree_to_root(self, n, django_assert_num_queries):
        """No guard read for a root: Django's UPDATE and the rewrite."""
        top = flat(SimpleNode, n, parent=SimpleNode.objects.create(name="old"))
        top.parent = None
        with django_assert_num_queries(2):
            top.save()


@pytest.mark.django_db
class TestTreeDelete:
    """A delete reads no path once its rows are gone since #114.

    Django's Collector reads the children of the deleted nodes (one SELECT
    per level under CASCADE), then deletes. Under CASCADE nothing survives,
    so the post_delete handler returns at once. Under ADOPT, the callable
    reads the deleted nodes' parents and paths in one SELECT, Django updates
    the adopted children's foreign key in one UPDATE per target, and the first
    post_delete rewrites the paths: one UPDATE per deleted node with
    surviving descendants, whatever their number.
    """

    def test_cascade_delete_leaf(self, chain, django_assert_num_queries):
        """SELECT of the children (none), DELETE."""
        leaf = SimpleNode.objects.get(name="leaf")
        with django_assert_num_queries(2):
            leaf.delete()

    def test_cascade_delete_children(self, django_assert_num_queries):
        """SELECT of the children, SELECT of theirs (none), DELETE."""
        n = 10
        top = flat(SimpleNode, n, parent=SimpleNode.objects.create(name="root"))
        with django_assert_num_queries(3 + cascade_fk_nulling(SimpleNode, n)):
            top.delete()

    def test_adopt_delete_leaf(self, django_assert_num_queries):
        """No child: Django does not call ADOPT, nothing is rewritten."""
        leaf = reload(
            AdoptNode.objects.create(
                name="leaf", parent=AdoptNode.objects.create(name="root")
            )
        )
        with django_assert_num_queries(2):
            leaf.delete()

    def test_adopt_delete_children(self, django_assert_num_queries):
        """Children, ADOPT's read, the FK UPDATE, DELETE, one rewrite."""
        n = 10
        top = flat(AdoptNode, n, parent=AdoptNode.objects.create(name="root"))
        with django_assert_num_queries(5):
            top.delete()

    @pytest.mark.parametrize("n", SIZES)
    def test_adopt_delete_children_constant_in_n(self, n, django_assert_num_queries):
        """N adopted children: one FK UPDATE per target, whatever N.

        The children go to Django's field update as a QuerySet, not as a
        list of keys sent in chunks of ``GET_ITERATOR_CHUNK_SIZE``."""
        top = flat(AdoptNode, n, parent=AdoptNode.objects.create(name="root"))
        with django_assert_num_queries(5):
            top.delete()

    @pytest.mark.parametrize("n", SIZES)
    def test_adopt_delete_subtree_behind_one_child(self, n, django_assert_num_queries):
        """One adopted child, N nodes below it: the same five queries."""
        doomed = AdoptNode.objects.create(
            name="doomed", parent=AdoptNode.objects.create(name="root")
        )
        flat(AdoptNode, n, parent=doomed)
        doomed = reload(doomed)
        with django_assert_num_queries(5):
            doomed.delete()

    @pytest.mark.parametrize("n", SIZES)
    def test_adopt_delete_root_subtree_behind_one_child(
        self, n, django_assert_num_queries
    ):
        """The deleted node is a root: its prefix is removed, same count."""
        root = AdoptNode.objects.create(name="root")
        flat(AdoptNode, n, parent=root)
        root = reload(root)
        with django_assert_num_queries(5):
            root.delete()

    @pytest.mark.parametrize("n", SIZES)
    def test_adopt_delete_node_and_child_grandchild_survives(
        self, n, django_assert_num_queries
    ):
        """doomed -> child -> top, the first two deleted in one QuerySet.delete().

        SELECT of the deleted nodes, of their children, ADOPT's read, one FK
        UPDATE (child and top both go to root), DELETE, then two rewrites:
        child's prefix, then doomed's.
        """
        doomed = AdoptNode.objects.create(
            name="doomed", parent=AdoptNode.objects.create(name="root")
        )
        child = AdoptNode.objects.create(name="child", parent=doomed)
        flat(AdoptNode, n, parent=child)
        with django_assert_num_queries(7):
            AdoptNode.objects.filter(pk__in=[doomed.pk, child.pk]).delete()


# ---------------------------------------------------------------------------
# Tree reads — one fresh instance, nothing cached
# ---------------------------------------------------------------------------


READS = [
    ("ancestors", lambda node: list(node.ancestors()), 1),
    ("descendants", lambda node: list(node.descendants()), 1),
    ("cousins", lambda node: list(node.cousins()), 1),
    ("root", lambda node: node.root, 1),
    ("is_leaf", lambda node: node.is_leaf, 1),
    ("is_root", lambda node: node.is_root, 0),
    # Filters on parent_id (#115); piblings take the grandparent from the
    # node's path when it matches the node (#131).
    ("siblings", lambda node: list(node.siblings()), 1),
    ("piblings", lambda node: list(node.piblings()), 1),
    ("niblings", lambda node: list(node.niblings()), 1),
]


@pytest.mark.django_db
class TestTreeReads:
    @pytest.mark.parametrize("name, read, expected", READS, ids=[r[0] for r in READS])
    def test_read(self, chain, name, read, expected, django_assert_num_queries):
        node = reload(chain["node"])
        with django_assert_num_queries(expected):
            read(node)

    @pytest.mark.parametrize("n", SIZES)
    @pytest.mark.parametrize("name, read, expected", READS, ids=[r[0] for r in READS])
    def test_read_constant_in_tree_size(
        self, chain, n, name, read, expected, django_assert_num_queries
    ):
        flat(SimpleNode, n, parent=chain["mid"])
        node = reload(chain["node"])
        with django_assert_num_queries(expected):
            read(node)

    def test_siblings_of_root(self, chain, django_assert_num_queries):
        """A root has no sibling: an empty QuerySet, no query (#115)."""
        root = reload(chain["root"])
        with django_assert_num_queries(0):
            list(root.siblings())

    def test_kinship_querysets_build_without_queries(
        self, chain, django_assert_num_queries
    ):
        """No parent is loaded to build them (#115)."""
        node = reload(chain["node"])
        with django_assert_num_queries(0):
            node.siblings()
            node.piblings()
            node.niblings()

    def test_piblings_with_cached_parent(self, chain, django_assert_num_queries):
        """The cached parent gives the grandparent, no subquery needed."""
        node = SimpleNode.objects.select_related("parent").get(pk=chain["node"].pk)
        with django_assert_num_queries(1):
            list(node.piblings())

    def test_piblings_of_child_of_root(self, chain, django_assert_num_queries):
        """The path shows a root parent: an empty QuerySet, no query (#131)."""
        mid = reload(chain["mid"])
        with django_assert_num_queries(0):
            assert list(mid.piblings()) == []

    def test_piblings_filter_on_a_value(self, chain):
        """The grandparent comes from the path: no subquery (#131)."""
        node = reload(chain["node"])
        assert str(node.piblings().query).count("SELECT") == 1

    def test_piblings_without_the_path_use_a_subquery(
        self, chain, django_assert_num_queries
    ):
        """A node loaded without its path: the grandparent through a
        subquery, still one query and none to build (#115, #131)."""
        node = SimpleNode.objects.defer("path").get(pk=chain["node"].pk)
        with django_assert_num_queries(0):
            qs = node.piblings()
        assert str(qs.query).count("SELECT") == 2
        with django_assert_num_queries(1):
            assert [n.name for n in qs] == ["aunt"]

    def test_piblings_after_a_parent_change_in_memory_use_a_subquery(
        self, chain, django_assert_num_queries
    ):
        """parent_id no longer matches the path: the path is not used (#131)."""
        node = reload(chain["node"])
        node.parent_id = chain["root"].pk
        with django_assert_num_queries(0):
            qs = node.piblings()
        assert str(qs.query).count("SELECT") == 2

    def test_piblings_of_child_of_root_cached(self, chain, django_assert_num_queries):
        """The cached parent is a root: an empty QuerySet, no query."""
        mid = SimpleNode.objects.select_related("parent").get(pk=chain["mid"].pk)
        with django_assert_num_queries(0):
            assert list(mid.piblings()) == []


# ---------------------------------------------------------------------------
# Affinity — writes
#
# Every save of a CladeNode with Affinity rules pays its own path queries
# (1 for a root UPDATE, 2 when resaving a child) on top of the Affinity
# work below. All the models used here are roots.
# ---------------------------------------------------------------------------


def projects(n, **fields):
    for i in range(n):
        AffinityProject.objects.create(title=f"p-{i}", **fields)


@pytest.mark.django_db
class TestAffinityDirectedWrites:
    """Directed rules: each matching partner adds one row."""

    @pytest.mark.parametrize("n", SIZES)
    def test_relay_source_create(self, n, django_assert_num_queries):
        for i in range(n):
            AffinityRelay.objects.create(name=f"r-{i}", in_ref="k")
        with django_assert_num_queries(5 + affinity_insert_batches(n)):
            AffinityRelay.objects.create(name="source", out_ref="k")

    @pytest.mark.parametrize("n", SIZES)
    def test_source_create(self, n, django_assert_num_queries):
        """AffinityDepartment: "management" matches n projects, "geo" is null."""
        projects(n, lead="L")
        with django_assert_num_queries(7 + affinity_insert_batches(n)):
            AffinityDepartment.objects.create(name="dept", manager="L")

    @pytest.mark.parametrize("n", SIZES)
    def test_source_resave_unchanged(self, n, django_assert_num_queries):
        """The UPDATE and the snapshot of the rule fields; no Affinity write.

        v0.7.0 deleted and rewrote the group: 6 + its INSERT batches (#119).
        """
        projects(n, lead="L")
        dept = reload(AffinityDepartment.objects.create(name="dept", manager="L"))
        with django_assert_num_queries(2):
            dept.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_source_save_without_rule_field(self, n, django_assert_num_queries):
        """update_fields names no rule field: the UPDATE only (#119)."""
        projects(n, lead="L")
        dept = reload(AffinityDepartment.objects.create(name="dept", manager="L"))
        dept.name = "renamed"
        with django_assert_num_queries(1):
            dept.save(update_fields=["name"])

    @pytest.mark.parametrize("n", SIZES)
    def test_source_change_one_rule(self, n, django_assert_num_queries):
        """Only "management" changes: its group is rewritten, "geo" is left alone.

        UPDATE, snapshot, DELETE of the old rows, read of the new partners,
        their INSERT batches (#119).
        """
        projects(n, lead="M")
        dept = reload(
            AffinityDepartment.objects.create(name="dept", manager="L", region="X")
        )
        dept.manager = "M"
        with django_assert_num_queries(4 + affinity_insert_batches(n)):
            dept.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_target_resave_constant(self, n, django_assert_num_queries):
        """A target with one matching source, among n projects sharing the value.

        v0.7.0 rewrote the target's rows under its three rules: 7 + one
        INSERT batch (#119).
        """
        projects(n, lead="L")
        AffinityDepartment.objects.create(name="dept", manager="L")
        project = AffinityProject.objects.get(title="p-0")
        with django_assert_num_queries(2):
            project.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_target_change_constant(self, n, django_assert_num_queries):
        """The target's "lead" changes: only the rule naming it on lead runs.

        UPDATE, snapshot, DELETE of its "management" row, read of the
        sources with the new value, one INSERT batch (#119).
        """
        projects(n, lead="L")
        AffinityDepartment.objects.create(name="dept", manager="L")
        AffinityDepartment.objects.create(name="other", manager="M")
        project = AffinityProject.objects.get(title="p-0")
        project.lead = "M"
        with django_assert_num_queries(4 + affinity_insert_batches(1)):
            project.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_target_delete_constant(self, n, django_assert_num_queries):
        projects(n, lead="L")
        AffinityDepartment.objects.create(name="dept", manager="L")
        project = AffinityProject.objects.get(title="p-0")
        with django_assert_num_queries(4):
            project.delete()


@pytest.mark.django_db
class TestAffinitySharedWrites:
    """shared=True ("geo"): source writes, then the closure of the group."""

    @pytest.mark.parametrize("n", SIZES)
    def test_source_create(self, n, django_assert_num_queries):
        projects(n, cost_center="X")
        with django_assert_num_queries(8 + affinity_insert_batches(n)):
            AffinityDepartment.objects.create(name="dept", region="X")

    @pytest.mark.parametrize("n", SIZES)
    def test_second_source_create_closes(self, n, django_assert_num_queries):
        """The derived dept <-> alt row is written in its own batch.

        No wipe of the group's derived rows before its read (#121).
        """
        projects(n, cost_center="X")
        AffinityDepartment.objects.create(name="dept", region="X")
        with django_assert_num_queries(
            7 + affinity_insert_batches(n) + affinity_insert_batches(1)
        ):
            AffinityDepartmentAlt.objects.create(name="alt", zone="X")

    @pytest.mark.parametrize("n", SIZES)
    def test_source_resave_unchanged(self, n, django_assert_num_queries):
        """The UPDATE and the snapshot; neither the group nor its closure runs.

        v0.7.0 rewrote the group and its closure: 8 + the INSERT batches of
        the group and of the derived row (#119).
        """
        projects(n, cost_center="X")
        dept = reload(AffinityDepartment.objects.create(name="dept", region="X"))
        AffinityDepartmentAlt.objects.create(name="alt", zone="X")
        with django_assert_num_queries(2):
            dept.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_unshared_change_leaves_closure_alone(self, n, django_assert_num_queries):
        """Only "management" changes: no closure read for "geo" (#119).

        UPDATE, snapshot, DELETE, read of the new partners, their INSERT
        batches.
        """
        projects(n, cost_center="X", lead="M")
        dept = reload(
            AffinityDepartment.objects.create(name="dept", region="X", manager="L")
        )
        AffinityDepartmentAlt.objects.create(name="alt", zone="X")
        dept.manager = "M"
        with django_assert_num_queries(4 + affinity_insert_batches(n)):
            dept.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_shared_change_recloses(self, n, django_assert_num_queries):
        """The "geo" value changes from X to a value no project holds.

        Snapshot, UPDATE, closure read before, DELETE, read of the new
        partners (none), closure read after, then the read of the "X"
        group; the new value has no rows, so no group to close (#119).
        The derived dept <-> alt row is no longer justified: deleted by
        the sync when dept is on side ``a``, otherwise by the closure in
        one DELETE (no derived row of the group survives). v0.7.0 always
        wiped the group first: 8 (#121).
        """
        projects(n, cost_center="X", lead="L")
        dept = reload(
            AffinityDepartment.objects.create(name="dept", region="X", manager="L")
        )
        AffinityDepartmentAlt.objects.create(name="alt", zone="X")
        dept.region = "Y"
        closure_delete = 1 if derived_rows_on_side_b(dept) else 0
        with django_assert_num_queries(7 + closure_delete):
            dept.save()

    @pytest.mark.parametrize("n", SIZES)
    def test_source_delete_constant(self, n, django_assert_num_queries):
        projects(n, cost_center="X")
        dept = reload(AffinityDepartment.objects.create(name="dept", region="X"))
        AffinityDepartmentAlt.objects.create(name="alt", zone="X")
        # The delete handler removes every row naming dept, derived ones
        # included: the closure only reads the group (v0.7.0: 6, #121).
        with django_assert_num_queries(5):
            dept.delete()

    @pytest.mark.parametrize("n", SIZES)
    def test_closure_of_closed_group_constant(self, n, django_assert_num_queries):
        projects(n, cost_center="X")
        AffinityDepartment.objects.create(name="dept", region="X")
        AffinityDepartmentAlt.objects.create(name="alt", zone="X")
        with django_assert_num_queries(2):
            _recompute_shared_closure("geo")


@pytest.mark.django_db
class TestAffinityClosedComponent:
    """One project (the pivot of "geo") and N departments sharing its value.

    The component holds N(N-1)/2 derived rows, so these paths are pinned at
    N=10 only (#121): only the derived rows that change are written.
    """

    N = 10

    @pytest.fixture
    def component(self, db):
        project = AffinityProject.objects.create(title="p", cost_center="X")
        for i in range(self.N):
            AffinityDepartment.objects.create(name=f"d-{i}", region="X")
        return project

    def test_member_joining(self, component, django_assert_num_queries):
        """INSERT, path, closure read before, two syncs (DELETE, partners,
        direct row; DELETE for "management"), closure read after, read of
        the group, then only the N new derived rows. v0.7.0 wiped and
        rewrote the N(N-1)/2 rows of the group."""
        with django_assert_num_queries(
            8 + affinity_insert_batches(1) + affinity_insert_batches(self.N)
        ):
            AffinityDepartment.objects.create(name="new", region="X")

    def test_member_leaving(self, component, django_assert_num_queries):
        """Snapshot, UPDATE, closure read before, DELETE, read of the new
        partners (none), closure read after, read of the group, then the
        member's derived rows the sync left, deleted by key; the others
        stay."""
        member = reload(AffinityDepartment.objects.get(name=f"d-{self.N - 1}"))
        member.region = "Y"
        with django_assert_num_queries(7 + key_chunks(derived_rows_on_side_b(member))):
            member.save()

    def test_pivot_leaving(self, component, django_assert_num_queries):
        """Snapshot, UPDATE, closure read before, the project's two target
        syncs (DELETE, read of the new partners each), closure read after,
        read of the group, then one DELETE: no derived row survives."""
        project = reload(component)
        project.cost_center = "Y"
        with django_assert_num_queries(10):
            project.save()


@pytest.mark.django_db
class TestAffinitySymmetricWrites:
    """Symmetric self-referencing rule (#109).

    A group of n members holds n(n-1)/2 rows, so building one at N=1000
    would cost about 500,000 rows: these paths are pinned at N=10 only.
    """

    N = 10

    @pytest.fixture
    def group(self, db):
        for i in range(self.N):
            AffinityTranslation.objects.create(title=f"t-{i}", order_id="g")

    def test_create_joining_group(self, group, django_assert_num_queries):
        with django_assert_num_queries(4 + affinity_insert_batches(self.N)):
            AffinityTranslation.objects.create(title="new", order_id="g")

    def test_create_without_match(self, group, django_assert_num_queries):
        with django_assert_num_queries(4):
            AffinityTranslation.objects.create(title="solo", order_id="other")

    def test_create_null_value(self, group, django_assert_num_queries):
        with django_assert_num_queries(3):
            AffinityTranslation.objects.create(title="null")

    def test_resave_unchanged(self, group, django_assert_num_queries):
        """The UPDATE and the snapshot. v0.7.0 deleted and rewrote the
        member's rows: 3 + their INSERT batches (#119)."""
        member = AffinityTranslation.objects.get(title="t-0")
        with django_assert_num_queries(2):
            member.save()

    def test_change_value_leaving_group(self, group, django_assert_num_queries):
        """UPDATE, snapshot (#119), DELETE, read of the new partners (none)."""
        member = AffinityTranslation.objects.get(title="t-0")
        member.order_id = "elsewhere"
        with django_assert_num_queries(4):
            member.save()

    def test_delete_member(self, group, django_assert_num_queries):
        member = AffinityTranslation.objects.get(title="t-0")
        with django_assert_num_queries(3):
            member.delete()


# ---------------------------------------------------------------------------
# Affinity — reads
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAffinityReads:
    """One query for the rows, one per partner model."""

    @pytest.mark.parametrize("n", SIZES)
    def test_affinities_constant(self, n, django_assert_num_queries):
        projects(n, lead="L")
        dept = reload(AffinityDepartment.objects.create(name="dept", manager="L"))
        with django_assert_num_queries(2):
            list(dept.affinities())

    @pytest.mark.parametrize("n", SIZES)
    def test_affinities_grouped_constant(self, n, django_assert_num_queries):
        projects(n, lead="L")
        dept = reload(AffinityDepartment.objects.create(name="dept", manager="L"))
        with django_assert_num_queries(2):
            {key: list(rows) for key, rows in dept.affinities_grouped().items()}


# ---------------------------------------------------------------------------
# Rebuild tools (#122)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRebuild:
    """One read, then batches: constant in N except for batching."""

    @pytest.mark.parametrize("n", SIZES)
    def test_paths_of_a_consistent_tree(self, n, django_assert_num_queries):
        flat(SimpleNode, n)
        with django_assert_num_queries(1):
            rebuild_paths(SimpleNode)

    @pytest.mark.parametrize("n", SIZES)
    def test_paths_check(self, n, django_assert_num_queries):
        flat(SimpleNode, n)
        SimpleNode.objects.update(path="")
        with django_assert_num_queries(1):
            rebuild_paths(SimpleNode, check=True)

    @pytest.mark.parametrize("n", SIZES)
    def test_paths_all_broken(self, n, django_assert_num_queries):
        flat(SimpleNode, n)
        SimpleNode.objects.update(path="")
        objs = list(SimpleNode.objects.all())
        size = update_batch_size(SimpleNode, [get_path_field(SimpleNode)], objs)
        with django_assert_num_queries(1 + math.ceil(len(objs) / size)):
            rebuild_paths(SimpleNode)

    @pytest.mark.parametrize("n", SIZES)
    def test_affinities_of_a_consistent_group(self, n, django_assert_num_queries):
        """AffinityDepartment names two channels ("geo", "management") and
        one rule in each: one read per channel, two queries per rule."""
        projects(n, cost_center="X")
        AffinityDepartment.objects.create(name="dept", region="X")
        with django_assert_num_queries(2 + 2 * 2):
            rebuild_affinities([AffinityDepartment])

    @pytest.mark.parametrize("n", SIZES)
    def test_affinities_of_a_wiped_group(self, n, django_assert_num_queries):
        """The same reads, then the n direct rows in INSERT batches."""
        projects(n, cost_center="X")
        AffinityDepartment.objects.create(name="dept", region="X")
        Affinity.objects.all().delete()
        with django_assert_num_queries(2 + 2 * 2 + affinity_insert_batches(n)):
            rebuild_affinities([AffinityDepartment])
