# =============================================================================
# tests/test_deletion.py — ADOPT on_delete callable tests.
#
# Validates the ADOPT deletion strategy on AdoptNode:
#   - Direct children are re-parented to grandparent.
#   - Paths are recalculated correctly after adoption.
#   - Root deletion makes children new roots.
#   - QuerySet.delete() produces the same result as instance.delete().
#   - ADOPT.deconstruct() returns the expected dotted path (migrations).
#   - A multi-parent batch (QuerySet.delete() over nodes with different
#     parents, or over a node and its descendant) sends each child under
#     its own nearest surviving ancestor (#108).
#   - Paths are rewritten from the stored paths of the deleted nodes, one
#     prefix per deleted node with surviving descendants, deepest first;
#     a stale in-memory instance still rewrites its real subtree, and the
#     plan of a deletion that failed is never run later (#114).
#   - PROTECT and RESTRICT (#139): a refused deletion leaves every path
#     unchanged; an accepted one leaves no surviving descendant, so the
#     paths of the remaining nodes stay as they were, and the path
#     maintenance reads nothing after the DELETE.
#   - RESTRICT on MariaDB (#152): the whole subtree in one QuerySet.delete()
#     fails there (strict xfail, fix tracked in #153); deleting from the
#     leaves up, one level per call, works on every engine.
#
# The multi-parent, path-rewrite, PROTECT and RESTRICT cases also run on
# PostgreSQL and MariaDB, through subclasses marked ``integration`` (#114,
# #139).
#
# Reference tree (AdoptNode):
#     A (root)
#     ├── B  ← will be deleted in most tests
#     │   ├── D
#     │   │   └── G
#     │   └── E
#     └── C
#
# Refs: DD-014 (#41), #43, #44, #49, #108, #114, #139, #152, #153
# =============================================================================

import gc

import pytest
from django.db import DEFAULT_DB_ALIAS, IntegrityError, connection, transaction
from django.db.models import ProtectedError, RestrictedError
from django.db.models.deletion import Collector
from django.db.models.signals import pre_delete

from clade.deletion import ADOPT
from tests.models import AdoptNode, ProtectNode, RestrictNode

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def adopt_tree(db):
    """Reference tree using AdoptNode (on_delete=ADOPT).

    Mirrors the SimpleNode fixture in conftest.py but uses AdoptNode
    so that deletions trigger the ADOPT callable.
    """
    a = AdoptNode.objects.create(name="A")
    b = AdoptNode.objects.create(name="B", parent=a)
    c = AdoptNode.objects.create(name="C", parent=a)
    d = AdoptNode.objects.create(name="D", parent=b)
    e = AdoptNode.objects.create(name="E", parent=b)
    g = AdoptNode.objects.create(name="G", parent=d)

    for node in (a, b, c, d, e, g):
        node.refresh_from_db()

    return {"A": a, "B": b, "C": c, "D": d, "E": e, "G": g}


# ---------------------------------------------------------------------------
# ADOPT callable contract
# ---------------------------------------------------------------------------


class TestAdoptDeconstruct:
    """ADOPT.deconstruct() is required for Django migration serialisation."""

    def test_deconstruct_path(self):
        path, args, kwargs = ADOPT.deconstruct()
        assert path == "clade.deletion.ADOPT"
        assert args == []
        assert kwargs == {}


# ---------------------------------------------------------------------------
# Instance delete
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAdoptInstanceDelete:
    """instance.delete() with on_delete=ADOPT re-parents children."""

    def test_children_adopted_by_grandparent(self, adopt_tree):
        """D and E are re-parented to A when B is deleted."""
        a, b, d, e = (
            adopt_tree["A"],
            adopt_tree["B"],
            adopt_tree["D"],
            adopt_tree["E"],
        )
        b.delete()

        d.refresh_from_db()
        e.refresh_from_db()
        assert d.parent_id == a.pk
        assert e.parent_id == a.pk

    def test_deleted_node_is_gone(self, adopt_tree):
        """Deleted node no longer exists in the database."""
        b = adopt_tree["B"]
        b.delete()
        assert not AdoptNode.objects.filter(pk=b.pk).exists()

    def test_no_orphan_after_adoption(self, adopt_tree):
        """No node is left without a valid parent reference."""
        adopt_tree["B"].delete()
        for node in AdoptNode.objects.all():
            if node.parent_id is not None:
                assert AdoptNode.objects.filter(pk=node.parent_id).exists()

    def test_paths_updated_after_adoption(self, adopt_tree):
        """D, E, and G have correct paths after B is adopted."""
        a, b, d, e, g = (
            adopt_tree["A"],
            adopt_tree["B"],
            adopt_tree["D"],
            adopt_tree["E"],
            adopt_tree["G"],
        )
        b.delete()

        d.refresh_from_db()
        e.refresh_from_db()
        g.refresh_from_db()

        assert d.path == f"{a.path}.{d.pk}"
        assert e.path == f"{a.path}.{e.pk}"
        assert g.path == f"{d.path}.{g.pk}"

    def test_root_deletion_makes_children_roots(self, adopt_tree):
        """Deleting a root node makes its children new roots."""
        a, b, c = adopt_tree["A"], adopt_tree["B"], adopt_tree["C"]
        a.delete()

        b.refresh_from_db()
        c.refresh_from_db()
        assert b.parent_id is None
        assert c.parent_id is None

    def test_root_deletion_updates_children_paths(self, adopt_tree):
        """Children of deleted root get new single-pk paths."""
        a, b, c = adopt_tree["A"], adopt_tree["B"], adopt_tree["C"]
        a.delete()

        b.refresh_from_db()
        c.refresh_from_db()
        assert b.path == str(b.pk)
        assert c.path == str(c.pk)


# ---------------------------------------------------------------------------
# QuerySet delete
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAdoptQuerySetDelete:
    """QuerySet.delete() with on_delete=ADOPT produces the same result."""

    def test_queryset_delete_adopts_children(self, adopt_tree):
        """D and E are re-parented to A when B is deleted via QuerySet."""
        a, b, d, e = (
            adopt_tree["A"],
            adopt_tree["B"],
            adopt_tree["D"],
            adopt_tree["E"],
        )
        AdoptNode.objects.filter(pk=b.pk).delete()

        d.refresh_from_db()
        e.refresh_from_db()
        assert d.parent_id == a.pk
        assert e.parent_id == a.pk

    def test_queryset_delete_updates_paths(self, adopt_tree):
        """Paths are correct after QuerySet.delete() with ADOPT."""
        a, b, d, e, g = (
            adopt_tree["A"],
            adopt_tree["B"],
            adopt_tree["D"],
            adopt_tree["E"],
            adopt_tree["G"],
        )
        AdoptNode.objects.filter(pk=b.pk).delete()

        d.refresh_from_db()
        e.refresh_from_db()
        g.refresh_from_db()

        assert d.path == f"{a.path}.{d.pk}"
        assert e.path == f"{a.path}.{e.pk}"
        assert g.path == f"{d.path}.{g.pk}"


# ---------------------------------------------------------------------------
# Multi-parent batches (#108)
# ---------------------------------------------------------------------------
#
# Django's Collector gathers the children of a whole batch with a single
# ``parent__in`` query and calls ``on_delete`` once for that batch, so
# ADOPT receives children of *different* parents in one call. Each child
# must end under its nearest surviving ancestor, or become a root when
# no ancestor survives.
#
# Every scenario runs through both deletion entry points:
#   "queryset"  one QuerySet.delete() over all nodes  (one ADOPT batch)
#   "instance"  instance.delete() on each node in turn (one batch each)
# The resulting tree must be the same for both. Scenario 5 of #108
# (correct paths, no orphan) is checked by _assert_tree() in every test.
#
# The FK check matters: pytest-django rolls each test back, so deferred
# FK constraints are never checked at commit. A child re-parented to a
# node deleted in the same batch would pass every parent/path assertion
# unnoticed; ``connection.check_constraints()`` makes it fail.


def _make(name, parent=None):
    node = AdoptNode.objects.create(name=name, parent=parent)
    node.refresh_from_db()
    return node


def _delete(mode, nodes):
    """Delete ``nodes`` through the entry point named by ``mode``."""
    if mode == "queryset":
        AdoptNode.objects.filter(pk__in=[n.pk for n in nodes]).delete()
    else:
        for node in nodes:
            AdoptNode.objects.get(pk=node.pk).delete()


def _assert_tree(expected):
    """Assert the surviving tree is exactly ``expected``.

    ``expected`` maps each surviving node name to its parent name, or to
    ``None`` for a root. Checks, in order: the set of survivors, every
    ``parent_id``, every path (rebuilt independently from the expected
    parents), and the database FK constraints (no orphan).
    """
    survivors = {n.name: n for n in AdoptNode.objects.all()}
    assert set(survivors) == set(expected)

    for name, parent_name in expected.items():
        parent = survivors[parent_name] if parent_name else None
        assert survivors[name].parent_id == (parent.pk if parent else None), name

    def expected_path(name):
        node, parent_name = survivors[name], expected[name]
        if parent_name is None:
            return str(node.pk)
        return f"{expected_path(parent_name)}.{node.pk}"

    for name in expected:
        assert survivors[name].path == expected_path(name), name

    connection.check_constraints()


@pytest.fixture(params=["queryset", "instance"])
def delete_mode(request):
    return request.param


@pytest.mark.django_db
class TestAdoptMultiParentDelete:
    """ADOPT re-parents each child under its own nearest surviving ancestor."""

    def test_siblings_with_same_parent(self, adopt_tree, delete_mode):
        """Scenario 1 — D and E share B: G goes to B, as before."""
        _delete(delete_mode, [adopt_tree["D"], adopt_tree["E"]])
        _assert_tree({"A": None, "B": "A", "C": "A", "G": "B"})

    def test_two_distinct_trees(self, db, delete_mode):
        """Scenario 2 — M1 and M2 in separate trees: C2 stays under G2.

        v0.7.0 sends C2 under G1 (the grandparent of the first child).
        """
        g1, g2 = _make("G1"), _make("G2")
        m1, m2 = _make("M1", g1), _make("M2", g2)
        _make("C1", m1)
        _make("C2", m2)

        _delete(delete_mode, [m1, m2])

        _assert_tree({"G1": None, "G2": None, "C1": "G1", "C2": "G2"})

    def test_two_branches_of_one_tree(self, db, delete_mode):
        """Scenario 3 — X1 under M1, X2 under M2, same root R."""
        r = _make("R")
        m1, m2 = _make("M1", r), _make("M2", r)
        x1, x2 = _make("X1", m1), _make("X2", m2)
        _make("C1", x1)
        _make("C2", x2)

        _delete(delete_mode, [x1, x2])

        _assert_tree({"R": None, "M1": "R", "M2": "R", "C1": "M1", "C2": "M2"})

    @pytest.mark.parametrize(
        ("deleted", "expected"),
        [
            pytest.param(
                ["B", "D"],
                {"A": None, "C": "A", "E": "A", "G": "A"},
                id="node-and-child",
            ),
            pytest.param(
                ["A", "D"],
                {"B": None, "C": None, "E": "B", "G": "B"},
                id="root-and-grandchild",
            ),
            pytest.param(
                ["A", "B", "D"],
                {"C": None, "E": None, "G": None},
                id="whole-ancestor-chain",
            ),
        ],
    )
    def test_node_and_descendant_in_same_batch(
        self, adopt_tree, delete_mode, deleted, expected
    ):
        """Scenario 4 — children skip every deleted ancestor (see #108).

        Finding on v0.7.0 (QuerySet.delete()): "node-and-child" and
        "whole-ancestor-chain" happen to be right, "root-and-grandchild"
        makes G a root instead of leaving it under B. Grouping by parent
        alone re-parents G to D's parent, itself deleted in the batch:
        a dangling FK caught only by check_constraints().
        """
        _delete(delete_mode, [adopt_tree[name] for name in deleted])
        _assert_tree(expected)


@pytest.mark.integration
class TestAdoptMultiParentDeleteOnEngine(TestAdoptMultiParentDelete):
    """The same scenarios on PostgreSQL and MariaDB (#114)."""


# ---------------------------------------------------------------------------
# Path rewrite (#114)
# ---------------------------------------------------------------------------
#
# Each deleted node with surviving descendants gives one prefix rewrite, its
# stored path -> its parent's, applied deepest first; a deleted root has its
# prefix removed. The paths come from the database, never from the deleted
# instances.


@pytest.mark.django_db
class TestAdoptPathRewrite:
    def test_root_with_deep_subtree(self, adopt_tree, delete_mode):
        """A deleted root: every path below loses its first label."""
        _delete(delete_mode, [adopt_tree["A"]])
        _assert_tree({"B": None, "C": None, "D": "B", "E": "B", "G": "D"})

    def test_survivors_between_deleted_levels(self, db, delete_mode):
        """R -> X -> Y -> Z -> W -> V, X and Z deleted: two prefixes."""
        r = _make("R")
        x = _make("X", r)
        y = _make("Y", x)
        z = _make("Z", y)
        w = _make("W", z)
        _make("V", w)

        _delete(delete_mode, [x, z])

        _assert_tree({"R": None, "Y": "R", "W": "Y", "V": "W"})

    def test_stale_instance_rewrites_real_subtree(self, adopt_tree):
        """B is loaded, then moved under C elsewhere: deleting the stale
        instance still rewrites the paths below B's stored path."""
        stale = AdoptNode.objects.get(pk=adopt_tree["B"].pk)
        moved = AdoptNode.objects.get(pk=stale.pk)
        moved.parent = adopt_tree["C"]
        moved.save()

        stale.delete()

        _assert_tree({"A": None, "C": "A", "D": "C", "E": "C", "G": "D"})

    def test_plan_of_a_failed_deletion_is_never_run(self, db):
        """A deletion fails after ADOPT built its plan; one of its instances,
        reused in a later deletion where ADOPT is not called, must not run it.

        Only a Collector used directly can hand several nodes' instances back
        to the caller, so the first deletion goes through one. It fails in
        pre_delete, inside Django's transaction: nothing is written.
        """
        r = _make("R")
        x, y = _make("X", r), _make("Y", r)
        c1 = _make("C1", x)
        _make("C2", y)

        def refuse(sender, **kwargs):
            raise RuntimeError("refused")

        collector = Collector(using=DEFAULT_DB_ALIAS, origin=None)
        collector.collect([x, y])
        pre_delete.connect(refuse, sender=AdoptNode)
        try:
            with pytest.raises(RuntimeError), transaction.atomic():
                collector.delete()
        finally:
            pre_delete.disconnect(refuse, sender=AdoptNode)
        del collector
        gc.collect()

        AdoptNode.objects.get(pk=c1.pk).delete()
        x.delete()  # no child left: Django does not call ADOPT

        _assert_tree({"R": None, "Y": "R", "C2": "Y"})


@pytest.mark.integration
class TestAdoptPathRewriteOnEngine(TestAdoptPathRewrite):
    """The same cases on PostgreSQL and MariaDB."""


# ---------------------------------------------------------------------------
# PROTECT and RESTRICT (#139)
# ---------------------------------------------------------------------------
#
# The two other values clade.E005 accepts. Neither leaves a surviving
# descendant of a deleted node: PROTECT refuses any deletion of a node with
# children, RESTRICT refuses it unless the children are deleted as well.
# Same reference tree as above, on ProtectNode or RestrictNode.

_REFUSAL = {ProtectNode: ProtectedError, RestrictNode: RestrictedError}


@pytest.fixture(params=[ProtectNode, RestrictNode], ids=["PROTECT", "RESTRICT"])
def guarded_tree(request, db):
    """``(model, nodes)``: the reference tree on ProtectNode or RestrictNode."""
    model = request.param
    a = model.objects.create(name="A")
    b = model.objects.create(name="B", parent=a)
    c = model.objects.create(name="C", parent=a)
    d = model.objects.create(name="D", parent=b)
    e = model.objects.create(name="E", parent=b)
    g = model.objects.create(name="G", parent=d)
    return model, {"A": a, "B": b, "C": c, "D": d, "E": e, "G": g}


def _stored(model):
    """``{name: (parent_id, path)}`` of every stored node of ``model``."""
    return {
        name: (parent_id, path)
        for name, parent_id, path in model.objects.values_list(
            "name", "parent_id", "path"
        )
    }


@pytest.mark.django_db
class TestGuardedDelete:
    """PROTECT and RESTRICT leave the stored paths unchanged."""

    def test_node_with_children_is_refused(self, guarded_tree, delete_mode):
        model, nodes = guarded_tree
        before = _stored(model)

        with pytest.raises(_REFUSAL[model]):
            if delete_mode == "queryset":
                model.objects.filter(pk=nodes["B"].pk).delete()
            else:
                model.objects.get(pk=nodes["B"].pk).delete()

        assert _stored(model) == before

    def test_leaf_deletion_keeps_the_other_paths(self, guarded_tree):
        model, nodes = guarded_tree
        before = _stored(model)

        model.objects.get(pk=nodes["G"].pk).delete()

        del before["G"]
        assert _stored(model) == before
        connection.check_constraints()

    def test_whole_subtree(self, guarded_tree, request):
        """B with all its descendants in one QuerySet.delete(): PROTECT
        still refuses (D, E and G are protected by B's deletion), RESTRICT
        accepts, as every restricted child is deleted too.

        Not on MariaDB under RESTRICT (#152): the engine checks the foreign
        key row by row, in key order, and Django sends the four rows in one
        DELETE without clearing ``parent`` first, as its CASCADE does on
        engines that cannot defer constraints. Strict, so that the fix of
        #153 turns this case back into a pass.
        """
        model, nodes = guarded_tree
        if model is RestrictNode and connection.vendor == "mysql":
            request.applymarker(
                pytest.mark.xfail(
                    raises=IntegrityError,
                    strict=True,
                    reason="#152: MariaDB checks the self-referencing key "
                    "row by row; fix tracked in #153",
                )
            )
        before = _stored(model)
        subtree = [nodes[name].pk for name in ("B", "D", "E", "G")]

        if model is ProtectNode:
            with pytest.raises(ProtectedError):
                model.objects.filter(pk__in=subtree).delete()
            assert _stored(model) == before
            return

        model.objects.filter(pk__in=subtree).delete()

        assert _stored(model) == {name: before[name] for name in ("A", "C")}
        connection.check_constraints()

    def test_subtree_from_the_leaves_up(self, guarded_tree):
        """The workaround documented for MariaDB (#152): B's subtree
        deleted one level per call, from the leaves up. No call deletes a
        node whose children are still stored, so PROTECT and RESTRICT
        accept every call, on every engine."""
        model, nodes = guarded_tree
        before = _stored(model)

        for level in (("G",), ("D", "E"), ("B",)):
            model.objects.filter(pk__in=[nodes[name].pk for name in level]).delete()

        assert _stored(model) == {name: before[name] for name in ("A", "C")}
        connection.check_constraints()


@pytest.mark.integration
class TestGuardedDeleteOnEngine(TestGuardedDelete):
    """The same cases on PostgreSQL and MariaDB."""


@pytest.mark.django_db
class TestGuardedDeleteQueries:
    """No path read after the DELETE: no descendant can survive (#139).

    Deleting a leaf costs Django's read of its children (empty) and the
    DELETE; the path maintenance adds nothing.
    """

    def test_leaf(self, guarded_tree, django_assert_num_queries):
        model, nodes = guarded_tree
        leaf = model.objects.get(pk=nodes["G"].pk)

        with django_assert_num_queries(2):
            leaf.delete()

    def test_restrict_subtree(self, db, django_assert_num_queries):
        """B, D and G deleted together: Django's read of the batch, its read
        of their children and the DELETE; no read per deleted node."""
        a = RestrictNode.objects.create(name="A")
        b = RestrictNode.objects.create(name="B", parent=a)
        d = RestrictNode.objects.create(name="D", parent=b)
        RestrictNode.objects.create(name="G", parent=d)
        subtree = RestrictNode.objects.filter(name__in=["B", "D", "G"])

        with django_assert_num_queries(3):
            subtree.delete()
