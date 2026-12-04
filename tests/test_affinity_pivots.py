# =============================================================================
# tests/test_affinity_pivots.py — consented pivots, shared channels and rule
# targets resolved once, at ready() (#120).
#
# The save and delete paths used to walk the whole registry, resolving
# each rule's target through apps.get_model(), every time they asked which
# channels of a model can carry derived rows, and again for each group
# they reclosed. #120 builds three tables in register_affinity_signals()
# and the paths read them.
#
#   Equivalence   the tables give what the v0.7.0 walk gives, for every
#                 channel and every model of the registry. The walk is
#                 kept below as the reference.
#   Rebuild       a second register_affinity_signals() gives the same
#                 tables (the rebuild point is the registry's).
#   Rule targets  each rule's resolved target is the one it declares.
#   No walk       a spy that delegates to AffinityRule.get_target_model()
#                 counts no call while saves and deletes run on every kind
#                 of rule. The models and signals are real (DD-006); only
#                 the counter is added.
#
# The tables are read through the module (affinity.<name>), not imported
# by name: before #120 only these tests fail, instead of the collection of
# the whole module.
#
# Refs: DD-018 (#88), DD-020 (#107), #92, #109, #120
# =============================================================================

import pytest

from clade import affinity
from clade.affinity import AffinityRule
from tests.models import (
    AffinityChainB,
    AffinityDepartment,
    AffinityDepartmentAlt,
    AffinityProject,
    AffinityRelay,
    AffinityTranslation,
)


def _walk_pivot_models(channel):
    """The v0.7.0 walk of ``_consented_pivot_models``, kept as reference."""
    incident = {}
    for source, rules in affinity._source_registry.items():
        for rule in rules:
            if rule.channel != channel:
                continue
            try:
                target = rule.get_target_model()
            except LookupError:
                continue
            incident.setdefault(source, {})[id(rule)] = rule
            incident.setdefault(target, {})[id(rule)] = rule
    return {
        model
        for model, rules_by_id in incident.items()
        if len(rules_by_id) > 1 and all(r.shared for r in rules_by_id.values())
    }


def _walk_shared_channels(model):
    """The v0.7.0 ``_shared_channels_for``, kept as reference."""
    channels = {rule.channel for rule in affinity._source_registry.get(model, [])}
    channels |= {rule.channel for _, rule in affinity._target_registry.get(model, [])}
    return {channel for channel in channels if _walk_pivot_models(channel)}


def _channels():
    return {
        rule.channel for rules in affinity._source_registry.values() for rule in rules
    }


def _models():
    return set(affinity._source_registry) | set(affinity._target_registry)


class TestTables:
    def test_fixture_has_pivots_and_plain_channels(self):
        """The reference has something to compare: pivots and channels
        without any."""
        assert _walk_pivot_models("geo") == {AffinityProject}
        assert len(_walk_pivot_models("chain")) == 4
        assert _walk_pivot_models("management") == set()
        assert _walk_pivot_models("translation") == set()

    def test_pivot_models_as_the_walk(self):
        for channel in _channels() | {"no-such-channel"}:
            expected = _walk_pivot_models(channel)
            assert affinity._pivot_models.get(channel, frozenset()) == expected
            assert affinity._consented_pivot_models(channel) == expected

    def test_shared_channels_as_the_walk(self):
        for model in _models():
            expected = _walk_shared_channels(model)
            assert affinity._shared_channels.get(model, frozenset()) == expected
            assert affinity._shared_channels_for(model) == expected

    def test_rule_targets(self):
        for rules in affinity._source_registry.values():
            for rule in rules:
                assert affinity._rule_targets[rule] is rule.get_target_model()

    def test_rebuilt_with_the_registry(self):
        before = (
            dict(affinity._rule_targets),
            dict(affinity._pivot_models),
            dict(affinity._shared_channels),
        )

        affinity.register_affinity_signals()

        assert (
            affinity._rule_targets,
            affinity._pivot_models,
            affinity._shared_channels,
        ) == before


@pytest.fixture
def target_calls(monkeypatch):
    """Count calls to AffinityRule.get_target_model(), still resolving."""
    calls = []
    real = AffinityRule.get_target_model

    def spy(self):
        calls.append(self)
        return real(self)

    monkeypatch.setattr(AffinityRule, "get_target_model", spy)
    return calls


@pytest.mark.django_db
class TestNoWalkOnTheWritePaths:
    def test_saves_and_deletes(self, target_calls):
        project = AffinityProject.objects.create(
            title="P", cost_center="west", lead="L"
        )
        dept = AffinityDepartment.objects.create(name="D", region="west", manager="L")
        AffinityDepartmentAlt.objects.create(name="S", zone="west")
        ring = AffinityChainB.objects.create(v="v")
        member = AffinityTranslation.objects.create(title="t", order_id="o")
        AffinityTranslation.objects.create(title="u", order_id="o")
        relay = AffinityRelay.objects.create(name="r", out_ref="x", in_ref="y")
        assert affinity.Affinity.objects.filter(is_derived=True).exists()

        dept.region = "east"
        dept.save()
        project.lead = "M"
        project.save()
        member.order_id = "p"
        member.save()
        relay.in_ref = "z"
        relay.save()
        ring.delete()
        project.delete()

        assert target_calls == []
