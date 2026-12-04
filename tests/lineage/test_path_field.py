# =============================================================================
# tests/lineage/test_path_field.py — get_path_field() and the renamed path
# field (#116).
#
# The path field may be renamed: get_path_field(model) is the single
# resolver used by NodeQuerySet and by the path-maintenance signals, which
# wrote "path" by hand in v0.7.0. RenamedPathNode (path field ``trail``,
# ADOPT deletion) goes through creation, reparenting, ADOPT deletion and
# every kinship query. The rebuild tools of #122 add their own cases.
#
# The models of tests/lineage/ are declared after CladeConfig.ready(), so
# they also prove that the class_prepared receiver of ready() stays alive.
#
# Reference tree (RenamedPathNode):
#     A (root)
#     ├── B
#     │   ├── D
#     │   │   └── G
#     │   └── E
#     └── C
#         └── F
#
# Refs: DD-013 (#40), DD-014 (#41), DD-016 (#56), DD-020 (#107), #116
# =============================================================================

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test.utils import isolate_apps

from clade.fields import LtreeField, get_path_field
from tests.lineage.models import RenamedPathNode, ShortPathNode
from tests.models import AdoptNode, SimpleNode

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def renamed_tree(db):
    a = RenamedPathNode.objects.create(name="A")
    b = RenamedPathNode.objects.create(name="B", parent=a)
    c = RenamedPathNode.objects.create(name="C", parent=a)
    d = RenamedPathNode.objects.create(name="D", parent=b)
    e = RenamedPathNode.objects.create(name="E", parent=b)
    f = RenamedPathNode.objects.create(name="F", parent=c)
    g = RenamedPathNode.objects.create(name="G", parent=d)
    nodes = {"A": a, "B": b, "C": c, "D": d, "E": e, "F": f, "G": g}
    for node in nodes.values():
        node.refresh_from_db()
    return nodes


def _trail(*nodes) -> str:
    return ".".join(str(n.pk) for n in nodes)


def _names(qs) -> set:
    return {n.name for n in qs}


# ---------------------------------------------------------------------------
# get_path_field()
# ---------------------------------------------------------------------------


class TestGetPathField:
    def test_default_model(self):
        field = get_path_field(SimpleNode)
        assert isinstance(field, LtreeField)
        assert field.name == "path"
        assert field.model is SimpleNode

    def test_renamed_model(self):
        assert get_path_field(RenamedPathNode).name == "trail"

    def test_length_override(self):
        assert get_path_field(ShortPathNode).max_length == 16

    def test_result_is_cached(self):
        assert get_path_field(AdoptNode) is get_path_field(AdoptNode)

    def test_queryset_resolver_agrees(self):
        qs = RenamedPathNode.objects.all()
        assert qs._path_field() is get_path_field(RenamedPathNode)

    @isolate_apps("tests")
    def test_no_path_field_is_improperly_configured(self):
        from clade.models import CladeNode

        class PathlessNode(CladeNode):
            path = None  # type: ignore[assignment]

            class Meta(CladeNode.Meta):
                ordering = ["pk"]

        with pytest.raises(ImproperlyConfigured, match="has no LtreeField"):
            get_path_field(PathlessNode)

    @isolate_apps("tests")
    def test_two_path_fields_are_improperly_configured(self):
        from clade.fields import lineage
        from clade.models import CladeNode

        class TwoPathNode(CladeNode):
            other = lineage()

        with pytest.raises(ImproperlyConfigured, match="multiple LtreeField"):
            get_path_field(TwoPathNode)


# ---------------------------------------------------------------------------
# Signal wiring of models declared after ready()
# ---------------------------------------------------------------------------


class TestLateModelsAreWired:
    """The models of this package are imported after CladeConfig.ready():
    they get their path-maintenance signals through class_prepared, whose
    receiver must outlive ready()."""

    def test_post_save_is_connected(self):
        from django.db.models.signals import post_save

        assert post_save.has_listeners(RenamedPathNode)
        assert post_save.has_listeners(ShortPathNode)

    def test_post_delete_is_connected(self):
        from django.db.models.signals import post_delete

        assert post_delete.has_listeners(RenamedPathNode)


# ---------------------------------------------------------------------------
# Renamed path field — writes
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRenamedPathWrites:
    def test_root_trail(self):
        a = RenamedPathNode.objects.create(name="A")
        a.refresh_from_db()
        assert a.trail == str(a.pk)

    def test_child_trail(self, renamed_tree):
        t = renamed_tree
        assert t["G"].trail == _trail(t["A"], t["B"], t["D"], t["G"])
        assert t["F"].trail == _trail(t["A"], t["C"], t["F"])

    def test_in_memory_instance_is_updated(self):
        a = RenamedPathNode.objects.create(name="A")
        b = RenamedPathNode.objects.create(name="B", parent=a)
        assert b.trail == _trail(a, b)

    def test_reparent_rewrites_the_subtree(self, renamed_tree):
        t = renamed_tree
        b = t["B"]
        b.parent = t["C"]
        b.save()
        for key in "BDEG":
            t[key].refresh_from_db()
        assert t["B"].trail == _trail(t["A"], t["C"], t["B"])
        assert t["D"].trail == _trail(t["A"], t["C"], t["B"], t["D"])
        assert t["E"].trail == _trail(t["A"], t["C"], t["B"], t["E"])
        assert t["G"].trail == _trail(t["A"], t["C"], t["B"], t["D"], t["G"])

    def test_reparent_to_root(self, renamed_tree):
        t = renamed_tree
        d = t["D"]
        d.parent = None
        d.save()
        t["G"].refresh_from_db()
        assert d.trail == _trail(d)
        assert t["G"].trail == _trail(d, t["G"])

    def test_adopt_reparents_and_recomputes(self, renamed_tree):
        t = renamed_tree
        t["B"].delete()
        for key in "DEG":
            t[key].refresh_from_db()
        assert t["D"].parent_id == t["A"].pk
        assert t["E"].parent_id == t["A"].pk
        assert t["D"].trail == _trail(t["A"], t["D"])
        assert t["G"].trail == _trail(t["A"], t["D"], t["G"])

    def test_adopt_queryset_delete_over_two_parents(self, renamed_tree):
        t = renamed_tree
        RenamedPathNode.objects.filter(pk__in=[t["B"].pk, t["C"].pk]).delete()
        for key in "DEFG":
            t[key].refresh_from_db()
        assert {t[k].parent_id for k in "DEF"} == {t["A"].pk}
        assert t["F"].trail == _trail(t["A"], t["F"])
        assert t["G"].trail == _trail(t["A"], t["D"], t["G"])

    def test_adopt_root_deletion_makes_roots(self, renamed_tree):
        t = renamed_tree
        t["A"].delete()
        for key in "BCG":
            t[key].refresh_from_db()
        assert t["B"].parent_id is None
        assert t["B"].trail == _trail(t["B"])
        assert t["G"].trail == _trail(t["B"], t["D"], t["G"])


# ---------------------------------------------------------------------------
# Renamed path field — reads
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRenamedPathReads:
    def test_default_ordering_is_by_trail(self, renamed_tree):
        assert [n.name for n in RenamedPathNode.objects.all()] == list("ABDGECF")

    def test_ancestors(self, renamed_tree):
        assert _names(renamed_tree["G"].ancestors()) == {"A", "B", "D"}

    def test_descendants(self, renamed_tree):
        assert _names(renamed_tree["B"].descendants()) == {"D", "E", "G"}

    def test_siblings(self, renamed_tree):
        assert _names(renamed_tree["D"].siblings()) == {"E"}

    def test_root(self, renamed_tree):
        assert renamed_tree["G"].root == renamed_tree["A"]

    def test_is_leaf(self, renamed_tree):
        assert renamed_tree["G"].is_leaf
        assert not renamed_tree["D"].is_leaf

    def test_piblings(self, renamed_tree):
        assert _names(renamed_tree["D"].piblings()) == {"C"}

    def test_niblings(self, renamed_tree):
        assert _names(renamed_tree["B"].niblings()) == {"F"}

    def test_cousins(self, renamed_tree):
        assert _names(renamed_tree["D"].cousins(degree=2)) == {"F"}
