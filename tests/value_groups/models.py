# =============================================================================
# tests/value_groups/models.py — Fixture models for #143: one pair of nodes
# in two value groups of one shared channel.
#
# Every rule declares channel "value_groups" with shared=True, so every
# junction consents (clade.E003 passes):
#
#   ValueGroupByP.x  -> ValueGroupHub.p
#   ValueGroupByQ.y  -> ValueGroupHub.q
#   ValueGroupFeedP.k -> ValueGroupByP.x     (makes ValueGroupByP a pivot)
#   ValueGroupFeedQ.k -> ValueGroupByQ.y     (makes ValueGroupByQ a pivot)
#
# ValueGroupHub takes part in the channel through two fields, p and q, so a
# hub node sits in the group of its p and in the group of its q. Two hubs
# with the same p and the same q are joined by a pivot of each group: the
# closure derives the pair (hub1, hub2) in both groups, and the second row
# breaks clade_affinity_unique_pair. clade.E006 refuses this declaration;
# the models exist to show what happens without the check (#143).
#
# Imported by tests/models.py: the Affinity registry is built once, at
# CladeConfig.ready(), from the models loaded with the tests app.
#
# Refs: DD-018 (#88), #66, #121, #143
# =============================================================================

from django.db import models

from clade.affinity import AffinityRule
from clade.models import CladeNode

CHANNEL = "value_groups"


def _rule(local_field: str, to: str, target_field: str) -> AffinityRule:
    return AffinityRule(
        local_field,
        to=f"tests.{to}",
        target_field=target_field,
        channel=CHANNEL,
        shared=True,
    )


class ValueGroupHub(CladeNode):
    """Named by two rules of one channel, on two different fields."""

    p = models.CharField(max_length=16, null=True, blank=True)
    q = models.CharField(max_length=16, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"


class ValueGroupByP(CladeNode):
    """Matches a hub on ``p``; a pivot, as ``ValueGroupFeedP`` names it."""

    x = models.CharField(max_length=16, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [_rule("x", "ValueGroupHub", "p")]


class ValueGroupByQ(CladeNode):
    """Matches a hub on ``q``; a pivot, as ``ValueGroupFeedQ`` names it."""

    y = models.CharField(max_length=16, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [_rule("y", "ValueGroupHub", "q")]


class ValueGroupFeedP(CladeNode):
    """Second rule on ``ValueGroupByP``: makes it a junction."""

    k = models.CharField(max_length=16, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [_rule("k", "ValueGroupByP", "x")]


class ValueGroupFeedQ(CladeNode):
    """Second rule on ``ValueGroupByQ``: makes it a junction."""

    k = models.CharField(max_length=16, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [_rule("k", "ValueGroupByQ", "y")]
