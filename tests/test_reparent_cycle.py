# =============================================================================
# tests/test_reparent_cycle.py — Reparent guard and stored-path reparent (#126).
#
# Moving a node under itself or one of its descendants used to be accepted:
# the paths were corrupted and the parent foreign keys formed a cycle. The
# move is now refused before any write:
#
#   save()   raises ValueError, before transaction.atomic() is entered, so a
#            caller's transaction stays usable after catching it;
#   clean()  reports the same message as a ValidationError on "parent".
#
# The guard compares stored paths, read in the query that already fetched
# the new parent's path: no extra query on valid moves (#110 counts are
# pinned in test_query_counts.py). The same stored path selects the subtree
# to rewrite, so a stale in-memory instance no longer leaves its descendants
# with old paths.
#
# Tree used throughout: A -> B -> D -> G, plus a separate root R.
#
# Refs: DD-013 (#40), DD-020 (#107), #110, #126
# =============================================================================

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from tests.lineage.models import RenamedPathNode
from tests.models import SimpleNode


def _snapshot(model):
    """``{pk: (parent_id, path)}`` as stored, for every node of *model*."""
    name = "trail" if model is RenamedPathNode else "path"
    return {
        pk: (parent_id, path)
        for pk, parent_id, path in model.objects.values_list("pk", "parent_id", name)
    }


def _tree(model=SimpleNode):
    """A -> B -> D -> G and a separate root R, as fresh instances."""
    a = model.objects.create(name="A")
    b = model.objects.create(name="B", parent=a)
    d = model.objects.create(name="D", parent=b)
    g = model.objects.create(name="G", parent=d)
    r = model.objects.create(name="R")
    return {n.name: model.objects.get(pk=n.pk) for n in (a, b, d, g, r)}


TARGETS = ["B", "D", "G"]  # the node itself, its child, a deep descendant


# ---------------------------------------------------------------------------
# save()
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRefusedOnSave:
    @pytest.mark.parametrize("target", TARGETS)
    def test_move_is_refused(self, target):
        tree = _tree()
        b = tree["B"]
        b.parent = tree[target]
        with pytest.raises(ValueError, match="itself or one of its descendants"):
            b.save()

    @pytest.mark.parametrize("target", TARGETS)
    def test_nothing_is_written(self, target):
        tree = _tree()
        before = _snapshot(SimpleNode)
        b = tree["B"]
        b.parent = tree[target]
        with pytest.raises(ValueError):
            b.save()
        assert _snapshot(SimpleNode) == before

    def test_message_names_both_nodes(self):
        tree = _tree()
        b, g = tree["B"], tree["G"]
        b.parent = g
        with pytest.raises(ValueError) as info:
            b.save()
        message = str(info.value)
        assert "tests.SimpleNode" in message
        assert f"pk={b.pk}" in message
        assert f"pk={g.pk}" in message

    def test_self_parent_is_refused_without_query(self, django_assert_num_queries):
        b = _tree()["B"]
        b.parent_id = b.pk
        with django_assert_num_queries(0):
            with pytest.raises(ValueError):
                b.save()

    def test_descendant_is_refused_after_the_read_only(self, django_assert_num_queries):
        """One SELECT (both stored paths), then the refusal: no write."""
        tree = _tree()
        b = tree["B"]
        b.parent = tree["G"]
        with django_assert_num_queries(1):
            with pytest.raises(ValueError):
                b.save()

    def test_callers_transaction_stays_usable(self):
        tree = _tree()
        b = tree["B"]
        b.parent = tree["G"]
        with transaction.atomic():
            with pytest.raises(ValueError):
                b.save()
            assert not connection.needs_rollback
            assert SimpleNode.objects.count() == 5

    def test_stale_instance_is_refused(self):
        """The guard reads stored paths: a stale in-memory path is ignored."""
        tree = _tree()
        b = tree["B"]  # loaded before A moves: its in-memory path goes stale
        a = tree["A"]
        a.parent = tree["R"]
        a.save()
        b.parent = SimpleNode.objects.get(name="G")
        before = _snapshot(SimpleNode)
        with pytest.raises(ValueError):
            b.save()
        assert _snapshot(SimpleNode) == before

    def test_renamed_path_field(self):
        tree = _tree(RenamedPathNode)
        before = _snapshot(RenamedPathNode)
        b = tree["B"]
        b.parent = tree["G"]
        with pytest.raises(ValueError):
            b.save()
        assert _snapshot(RenamedPathNode) == before


# ---------------------------------------------------------------------------
# clean() / full_clean()
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRefusedOnClean:
    @pytest.mark.parametrize("target", TARGETS)
    def test_error_on_parent(self, target):
        tree = _tree()
        b = tree["B"]
        b.parent = tree[target]
        with pytest.raises(ValidationError) as info:
            b.full_clean()
        errors = info.value.error_dict
        assert list(errors) == ["parent"]
        assert errors["parent"][0].code == "parent_cycle"
        assert "itself or one of its descendants" in errors["parent"][0].messages[0]

    def test_valid_move_is_clean(self):
        tree = _tree()
        b = tree["B"]
        b.parent = tree["R"]
        b.full_clean()

    def test_root_is_clean(self):
        tree = _tree()
        b = tree["B"]
        b.parent = None
        b.full_clean()


# ---------------------------------------------------------------------------
# Valid moves around the guard
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestValidMoves:
    def test_textual_prefix_is_not_a_descendant(self):
        """Path "1" is a prefix of "12" as text, not as a path."""
        one = SimpleNode.objects.create(pk=1, name="1")
        twelve = SimpleNode.objects.create(pk=12, name="12")
        one.parent = twelve
        one.save()
        one.refresh_from_db()
        assert one.path == "12.1"

    def test_move_to_root(self):
        tree = _tree()
        d = tree["D"]
        d.parent = None
        d.save()
        assert SimpleNode.objects.get(name="G").path == f"{d.pk}.{tree['G'].pk}"

    def test_move_under_a_sibling_subtree(self):
        tree = _tree()
        g = tree["G"]
        g.parent = tree["R"]
        g.save()
        assert SimpleNode.objects.get(name="G").path == f"{tree['R'].pk}.{g.pk}"


# ---------------------------------------------------------------------------
# Stale in-memory path (finding of #126)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestStaleInstance:
    def test_descendants_follow_a_stale_instance(self):
        """A -> B -> C; B loaded; A moved under X; the loaded B moved under Y."""
        a = SimpleNode.objects.create(name="A")
        x = SimpleNode.objects.create(name="X")
        b = SimpleNode.objects.create(name="B", parent=a)
        c = SimpleNode.objects.create(name="C", parent=b)
        stale_b = SimpleNode.objects.get(pk=b.pk)
        a.parent = x
        a.save()
        y = SimpleNode.objects.create(name="Y")
        stale_b.parent = y
        stale_b.save()
        assert SimpleNode.objects.get(pk=b.pk).path == f"{y.pk}.{b.pk}"
        assert SimpleNode.objects.get(pk=c.pk).path == f"{y.pk}.{b.pk}.{c.pk}"
        assert stale_b.path == f"{y.pk}.{b.pk}"

    def test_resave_refreshes_a_stale_path(self):
        a = SimpleNode.objects.create(name="A")
        x = SimpleNode.objects.create(name="X")
        b = SimpleNode.objects.create(name="B", parent=a)
        stale_b = SimpleNode.objects.get(pk=b.pk)
        a.parent = x
        a.save()
        stale_b.save()
        assert stale_b.path == f"{x.pk}.{a.pk}.{b.pk}"
