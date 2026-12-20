# =============================================================================
# tests/value_groups/test_value_groups.py — One pair of nodes in two value
# groups of one shared channel (#143), and clade.E006.
#
# Two rules of a shared channel can name one model on two different fields.
# A node of that model then sits in two (channel, value) groups, and two
# such nodes joined by a pivot in each group get the same derived pair in
# both. clade_affinity_unique_pair holds one row per (pair, channel)
# (#66): the second row is refused and the save that completes the second
# group raises IntegrityError. The whole save is rolled back.
#
# Decided on #143: clade.E006 refuses the declaration at `manage.py check`
# time, as E001 to E005 do; the table and the closure are unchanged. The
# behaviour tests below show what a project that silences clade.E006 gets.
#
# Fixture: tests/value_groups/models.py. PostgreSQL and MariaDB replay the
# behaviour in test_value_groups_integration.py.
#
# Refs: DD-018 (#88), #66, #121, #143
# =============================================================================

import pytest
from django.db import IntegrityError, transaction
from django.test.utils import isolate_apps

from clade.affinity import Affinity
from clade.checks import check_affinity_shared_channel_consent
from tests.models import AffinityProject
from tests.test_affinity import _on_channel, _registry_errors
from tests.value_groups.models import (
    CHANNEL,
    ValueGroupByP,
    ValueGroupByQ,
    ValueGroupHub,
)


def _e006_check():
    """clade.E006, imported here: the check is added by #143."""
    from clade.checks import check_affinity_shared_channel_fields

    return check_affinity_shared_channel_fields


def _e006():
    """Run clade.E006 on every model, those of isolate_apps() included."""
    return _e006_check()(app_configs=None)


def _derived_pairs():
    """{(value, object_id_a, object_id_b)} of the derived rows of the channel."""
    return set(
        Affinity.objects.filter(channel=CHANNEL, is_derived=True).values_list(
            "value", "object_id_a", "object_id_b"
        )
    )


@pytest.mark.django_db
class TestTwoValueGroups:
    """What the closure does when a hub sits in two groups (no clade.E006)."""

    def test_one_group_derives_the_pair(self):
        """Hubs sharing p only: the pair is derived once, in p's group."""
        ValueGroupByP.objects.create(x="v1")
        ValueGroupByQ.objects.create(y="v2")
        hub1 = ValueGroupHub.objects.create(p="v1", q="v2")
        hub2 = ValueGroupHub.objects.create(p="v1", q="other")

        assert _derived_pairs() == {("v1", hub1.pk, hub2.pk)}

    def test_second_group_is_refused_by_the_unique_constraint(self):
        """Hubs sharing p and q: the pair is due in both groups.

        The row of the second group breaks clade_affinity_unique_pair and
        the save raises IntegrityError; CladeNode.save() rolls back the node
        with its rows. Reached only by a project that silences clade.E006,
        which refuses this declaration.
        """
        ValueGroupByP.objects.create(x="v1")
        ValueGroupByQ.objects.create(y="v2")
        hub1 = ValueGroupHub.objects.create(p="v1", q="v2")
        rows_before = Affinity.objects.count()

        with pytest.raises(IntegrityError), transaction.atomic():
            ValueGroupHub.objects.create(p="v1", q="v2")

        assert list(ValueGroupHub.objects.all()) == [hub1]
        assert Affinity.objects.count() == rows_before

    def test_moving_into_the_second_group_is_refused(self):
        """The same conflict reached by an update of q: refused, q kept."""
        ValueGroupByP.objects.create(x="v1")
        ValueGroupByQ.objects.create(y="v2")
        ValueGroupHub.objects.create(p="v1", q="v2")
        hub2 = ValueGroupHub.objects.create(p="v1", q="other")

        hub2.q = "v2"
        with pytest.raises(IntegrityError), transaction.atomic():
            hub2.save()

        hub2.refresh_from_db()
        assert hub2.q == "other"


class TestCheckE006:
    """clade.E006 — one field per model at a consenting junction."""

    def test_registry_reports_the_hub_only(self):
        """Among the test models, only ValueGroupHub takes part in a
        shared channel through two fields."""
        errors = _registry_errors(_e006_check())
        assert [(e.id, e.obj) for e in errors] == [("clade.E006", ValueGroupHub)]
        assert "'p', 'q'" in errors[0].msg
        assert repr(CHANNEL) in errors[0].msg

    @isolate_apps("tests")
    def test_one_field_at_a_junction_passes(self):
        """Two consenting rules on the same target field: one group per node."""
        from django.db import models as dj_models

        from clade.affinity import AffinityRule
        from clade.models import CladeNode

        class OneFieldA(CladeNode):
            a = dj_models.CharField(max_length=16, null=True)

            class Meta(CladeNode.Meta):
                affinity_rules = [
                    AffinityRule(
                        "a",
                        to="tests.AffinityProject",
                        target_field="cost_center",
                        channel="e006_one_field",
                        shared=True,
                    )
                ]

        class OneFieldB(CladeNode):
            b = dj_models.CharField(max_length=16, null=True)

            class Meta(CladeNode.Meta):
                affinity_rules = [
                    AffinityRule(
                        "b",
                        to="tests.AffinityProject",
                        target_field="cost_center",
                        channel="e006_one_field",
                        shared=True,
                    )
                ]

        assert _on_channel(_e006(), "e006_one_field") == []

    @isolate_apps("tests")
    def test_two_fields_at_a_consenting_junction_are_reported(self):
        """Two consenting rules on cost_center and lead of one model."""
        from django.db import models as dj_models

        from clade.affinity import AffinityRule
        from clade.models import CladeNode

        class TwoFieldsA(CladeNode):
            a = dj_models.CharField(max_length=16, null=True)

            class Meta(CladeNode.Meta):
                affinity_rules = [
                    AffinityRule(
                        "a",
                        to="tests.AffinityProject",
                        target_field="cost_center",
                        channel="e006_two_fields",
                        shared=True,
                    )
                ]

        class TwoFieldsB(CladeNode):
            b = dj_models.CharField(max_length=16, null=True)

            class Meta(CladeNode.Meta):
                affinity_rules = [
                    AffinityRule(
                        "b",
                        to="tests.AffinityProject",
                        target_field="lead",
                        channel="e006_two_fields",
                        shared=True,
                    )
                ]

        reported = _on_channel(_e006(), "e006_two_fields")
        assert [(e.id, e.obj) for e in reported] == [("clade.E006", AffinityProject)]
        assert "'cost_center', 'lead'" in reported[0].msg

    @isolate_apps("tests")
    def test_non_consenting_junction_is_left_to_e003(self):
        """Without consent the model is no pivot: E003 reports it, not E006."""
        from django.db import models as dj_models

        from clade.affinity import AffinityRule
        from clade.models import CladeNode

        class NoConsentA(CladeNode):
            a = dj_models.CharField(max_length=16, null=True)

            class Meta(CladeNode.Meta):
                affinity_rules = [
                    AffinityRule(
                        "a",
                        to="tests.AffinityProject",
                        target_field="cost_center",
                        channel="e006_no_consent",
                        shared=True,
                    )
                ]

        class NoConsentB(CladeNode):
            b = dj_models.CharField(max_length=16, null=True)

            class Meta(CladeNode.Meta):
                affinity_rules = [
                    AffinityRule(
                        "b",
                        to="tests.AffinityProject",
                        target_field="lead",
                        channel="e006_no_consent",
                    )
                ]

        assert _on_channel(_e006(), "e006_no_consent") == []
        e003 = check_affinity_shared_channel_consent(app_configs=None)
        reported = _on_channel(e003, "e006_no_consent")
        assert [(e.id, e.obj) for e in reported] == [("clade.E003", AffinityProject)]
