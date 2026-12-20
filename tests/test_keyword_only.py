# =============================================================================
# tests/test_keyword_only.py — ``degree`` and ``channel`` are keyword-only
# (#138, point 3).
#
# Nine signatures take their option by keyword only, like AffinityRule,
# rebuild_paths() and rebuild_affinities() already do:
#
#   degree   CladeNode.cousins, NodeQuerySet.cousins_of,
#            NodeManager.cousins_of
#   channel  CladeNode.affinities, CladeNode.affinities_grouped,
#            NodeManager.affinities_of, NodeManager.affinities_of_grouped,
#            clade.affinity.affinities_of, clade.affinity.affinities_of_grouped
#
# For each: a positional call raises TypeError, the keyword call returns
# the same result as before. The surface test (tests/test_public_api.py)
# records the ``*`` of the seven methods; the two functions of
# clade.affinity are covered here only, the signatures of module functions
# joining the surface test in v0.10.0.
#
# Breaking change of v0.9.0, without a deprecation period (decision of
# @biface on #138, 2026-12-18).
#
# Refs: #133 (DA-021), #134 (DQ-022), #138
# =============================================================================

import pytest

from clade.affinity import affinities_of, affinities_of_grouped
from tests.models import AffinityDepartment, AffinityProject, SimpleNode

_POSITIONAL = r"positional argument"


# -----------------------------------------------------------------------------
# degree — reference tree of tests/conftest.py::kinship_tree:
# E and F are 1st cousins (degree=2, common ancestor A).
# -----------------------------------------------------------------------------

_COUSIN_READS = {
    "CladeNode.cousins": (
        lambda node: node.cousins(2),
        lambda node: node.cousins(degree=2),
    ),
    "NodeQuerySet.cousins_of": (
        lambda node: SimpleNode.objects.all().cousins_of(node, 2),
        lambda node: SimpleNode.objects.all().cousins_of(node, degree=2),
    ),
    "NodeManager.cousins_of": (
        lambda node: SimpleNode.objects.cousins_of(node, 2),
        lambda node: SimpleNode.objects.cousins_of(node, degree=2),
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("read", sorted(_COUSIN_READS))
class TestDegreeKeywordOnly:
    """``degree`` is accepted by keyword only."""

    def test_positional_degree_is_refused(self, kinship_tree, read):
        positional, _keyword = _COUSIN_READS[read]

        with pytest.raises(TypeError, match=_POSITIONAL):
            positional(kinship_tree["E"])

    def test_keyword_degree_returns_the_cousins(self, kinship_tree, read):
        _positional, keyword = _COUSIN_READS[read]

        assert set(keyword(kinship_tree["E"])) == {kinship_tree["F"]}


# -----------------------------------------------------------------------------
# channel — one AffinityDepartment matching one AffinityProject on "geo".
# -----------------------------------------------------------------------------


@pytest.fixture
def geo_pair(db):
    """``(department, project)`` paired on the "geo" channel."""
    project = AffinityProject.objects.create(title="P1", cost_center="paris")
    department = AffinityDepartment.objects.create(name="D1", region="paris")
    return department, project


def _grouped_sets(grouped):
    """``{model: set(instances)}`` for comparing grouped reads."""
    return {model: set(queryset) for model, queryset in grouped.items()}


_FLAT_READS = {
    "CladeNode.affinities": (
        lambda node: node.affinities("geo"),
        lambda node: node.affinities(channel="geo"),
    ),
    "NodeManager.affinities_of": (
        lambda node: AffinityDepartment.objects.affinities_of(node, "geo"),
        lambda node: AffinityDepartment.objects.affinities_of(node, channel="geo"),
    ),
    "clade.affinity.affinities_of": (
        lambda node: affinities_of(node, "geo"),
        lambda node: affinities_of(node, channel="geo"),
    ),
}

_GROUPED_READS = {
    "CladeNode.affinities_grouped": (
        lambda node: node.affinities_grouped("geo"),
        lambda node: node.affinities_grouped(channel="geo"),
    ),
    "NodeManager.affinities_of_grouped": (
        lambda node: AffinityDepartment.objects.affinities_of_grouped(node, "geo"),
        lambda node: AffinityDepartment.objects.affinities_of_grouped(
            node, channel="geo"
        ),
    ),
    "clade.affinity.affinities_of_grouped": (
        lambda node: affinities_of_grouped(node, "geo"),
        lambda node: affinities_of_grouped(node, channel="geo"),
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("read", sorted(_FLAT_READS))
class TestChannelKeywordOnly:
    """``channel`` is accepted by keyword only (single QuerySet reads)."""

    def test_positional_channel_is_refused(self, geo_pair, read):
        positional, _keyword = _FLAT_READS[read]
        department, _project = geo_pair

        with pytest.raises(TypeError, match=_POSITIONAL):
            positional(department)

    def test_keyword_channel_returns_the_partners(self, geo_pair, read):
        _positional, keyword = _FLAT_READS[read]
        department, project = geo_pair

        result = keyword(department)

        assert result.model is AffinityProject
        assert set(result) == {project}


@pytest.mark.django_db
@pytest.mark.parametrize("read", sorted(_GROUPED_READS))
class TestChannelKeywordOnlyGrouped:
    """``channel`` is accepted by keyword only (grouped reads)."""

    def test_positional_channel_is_refused(self, geo_pair, read):
        positional, _keyword = _GROUPED_READS[read]
        department, _project = geo_pair

        with pytest.raises(TypeError, match=_POSITIONAL):
            positional(department)

    def test_keyword_channel_returns_the_partners(self, geo_pair, read):
        _positional, keyword = _GROUPED_READS[read]
        department, project = geo_pair

        assert _grouped_sets(keyword(department)) == {AffinityProject: {project}}
