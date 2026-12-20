# =============================================================================
# tests/models.py — Concrete test models.
#
# SimpleNode   Default CASCADE deletion (CladeNode default).
# AdoptNode    Custom ADOPT deletion — re-parents children on delete.
# ProtectNode / RestrictNode
#              PROTECT and RESTRICT deletion: a node keeps its children,
#              or the deletion is refused (#139).
# AffinityDepartment / AffinityProject
#              Minimal AffinityRule pair (DD-005) — "geo" channel on
#              region/cost_center, "management" channel on manager/lead.
#              Mirrors the DD-005 §Declaration example almost verbatim.
# AffinityTranslation
#              Self-referencing rule on one field (order_id -> order_id):
#              symmetric, one row per unordered pair (#109).
# AffinityRelay
#              Self-referencing rule across two fields (out_ref -> in_ref):
#              directed, p->q and q->p are distinct facts (#109).
# AffinityValueSample
#              One field per type allowed by clade.E002, no rule (#129).
# AffinityValuePivot / AffinityValueMember / AffinityValueMemberAlt
#              shared=True rules on typed fields: equal values in
#              different in-memory forms must share one group (#129).
# BenchNode, BenchSource / BenchTarget, BenchMember / BenchMemberAlt /
# BenchPartner
#              Benchmark suite only (#111, tests/benchmarks/). Kept apart
#              from the models above so that the baseline and final runs
#              of v0.8.0 measure identical models.
# ValueGroupHub and its rules (tests/value_groups/models.py)
#              One pair in two value groups of a shared channel (#143).
#              Imported at the end of this module: the Affinity registry is
#              built at CladeConfig.ready(), from the models of this app.
#
# Refs: DD-005 (#5), DA-012 (#39), DD-014 (#41), DT-020 (#107), #47, #49,
#       #109, #111, #129, #139, #143
# =============================================================================

from django.db import models

from clade.affinity import AffinityRule
from clade.deletion import ADOPT
from clade.fields import descent
from clade.models import CladeNode


class SimpleNode(CladeNode):
    """Minimal concrete CladeNode for standard hierarchy tests."""

    name = models.CharField(max_length=64)

    class Meta(CladeNode.Meta):
        app_label = "tests"

    def __str__(self) -> str:
        return self.name


class AdoptNode(CladeNode):
    """Concrete CladeNode using ADOPT deletion strategy.

    When an AdoptNode is deleted, its direct children are re-parented
    to the grandparent rather than cascaded.
    """

    name = models.CharField(max_length=64)
    parent = models.ForeignKey(  # type: ignore[assignment]
        "self",
        null=True,
        blank=True,
        on_delete=ADOPT,
        related_name="children",
    )

    class Meta(CladeNode.Meta):
        app_label = "tests"

    def __str__(self) -> str:
        return self.name


class ProtectNode(CladeNode):
    """Concrete CladeNode whose parent field uses ``PROTECT`` (#139).

    A node with children cannot be deleted: Django raises
    ``ProtectedError`` before writing anything.
    """

    name = models.CharField(max_length=64)
    parent = descent(on_delete=models.PROTECT)

    class Meta(CladeNode.Meta):
        app_label = "tests"

    def __str__(self) -> str:
        return self.name


class RestrictNode(CladeNode):
    """Concrete CladeNode whose parent field uses ``RESTRICT`` (#139).

    A node with children is deleted only along with them: Django raises
    ``RestrictedError`` when a child would survive.
    """

    name = models.CharField(max_length=64)
    parent = descent(on_delete=models.RESTRICT)

    class Meta(CladeNode.Meta):
        app_label = "tests"

    def __str__(self) -> str:
        return self.name


class AffinityProject(CladeNode):
    """Passive Affinity target — never itself declares affinity_rules.

    Exercises the target-side (reverse-index) half of DD-005's
    bidirectional registry: saving an AffinityProject must trigger
    recalculation even though this model names no rules of its own.
    """

    title = models.CharField(max_length=64)
    cost_center = models.CharField(max_length=64, null=True, blank=True)
    lead = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"

    def __str__(self) -> str:
        return self.title


class AffinityDepartment(CladeNode):
    """Affinity source — declares two rules toward AffinityProject.

    Mirrors the DD-005 §Declaration example: "geo" on region/cost_center,
    "management" on manager/lead — two simultaneous channels toward the
    same target model.

    "geo" carries ``shared=True`` (DD-018, v0.6.0): AffinityDepartment
    and AffinityDepartmentAlt both reuse "geo" toward AffinityProject —
    a genuine junction under ``clade.E003`` — and consent to being
    chained through it via the declared-rule graph closure. "management"
    has no such junction and stays ``shared=False`` (the default).
    """

    name = models.CharField(max_length=64)
    region = models.CharField(max_length=64, null=True, blank=True)
    manager = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "region",
                to="tests.AffinityProject",
                target_field="cost_center",
                channel="geo",
                shared=True,
            ),
            AffinityRule(
                "manager",
                to="tests.AffinityProject",
                target_field="lead",
                channel="management",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class AffinityDepartmentAlt(CladeNode):
    """A second Affinity source reusing the "geo" channel name.

    DD-005: channel uniqueness is enforced per declaring model, not
    globally — two different source models may reuse the same channel
    label toward the same (or a different) target. Exercises the
    content_type_a scoping in ``_sync_target_instance`` (a naive
    channel-only scope would let this rule's recreate silently wipe out
    AffinityDepartment's "geo" rows for the same AffinityProject).

    ``shared=True`` (DD-018, v0.6.0): mirrors AffinityDepartment's own
    consent on "geo" — symmetric, per ``clade.E003``. Both sides must
    consent for AffinityProject to act as a valid pivot for closure
    under this channel; this fixture pair is the reference case for
    that opt-in.
    """

    name = models.CharField(max_length=64)
    zone = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "zone",
                to="tests.AffinityProject",
                target_field="cost_center",
                channel="geo",
                shared=True,
            ),
        ]

    def __str__(self) -> str:
        return self.name


class AffinityChainA(CladeNode):
    """Permanent 4-node ring fixture for DD-018 transitivity tests
    (#94, #95, #96): A -> B -> C -> D -> A, all ``shared=True`` under
    channel "chain".

    A genuine declared-rule ring — each node both declares (toward its
    successor) and is targeted (by its predecessor), giving every node
    degree 2 under "chain". This is ``clade.E003``'s baseline *valid*
    case for a fully-consented cycle, and the closure engine's
    reference case for "a ring of shared=True edges simply closes into
    one clique" (DD-018). Permanent (not ``isolate_apps``) because
    ``AffinityRule.get_target_model()`` resolves ``to=`` via the
    *global* Django app registry — a chain of 3+ mutually-referencing
    models declared inside a single ``isolate_apps`` block cannot
    resolve each other (each gets its own isolated registry instead of
    the global one), so multi-hop chain scenarios need real, permanent
    models. Single-edge extensions onto this permanent ring (e.g. a
    new non-consenting rule) still use ``isolate_apps`` normally, since
    they only need to resolve *toward* an already-permanent target —
    the same pattern already used by ``TestAffinityChecks`` for
    E001/E002.
    """

    v = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "v",
                to="tests.AffinityChainB",
                target_field="v",
                channel="chain",
                shared=True,
            ),
        ]

    def __str__(self) -> str:
        return f"ChainA({self.pk})"


class AffinityChainB(CladeNode):
    """Second node of the AffinityChainA ring — see its docstring."""

    v = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "v",
                to="tests.AffinityChainC",
                target_field="v",
                channel="chain",
                shared=True,
            ),
        ]

    def __str__(self) -> str:
        return f"ChainB({self.pk})"


class AffinityChainC(CladeNode):
    """Third node of the AffinityChainA ring — see its docstring."""

    v = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "v",
                to="tests.AffinityChainD",
                target_field="v",
                channel="chain",
                shared=True,
            ),
        ]

    def __str__(self) -> str:
        return f"ChainC({self.pk})"


class AffinityChainD(CladeNode):
    """Fourth node of the AffinityChainA ring, closing the cycle back to
    A — see AffinityChainA's docstring."""

    v = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "v",
                to="tests.AffinityChainA",
                target_field="v",
                channel="chain",
                shared=True,
            ),
        ]

    def __str__(self) -> str:
        return f"ChainD({self.pk})"


class AffinityTranslation(CladeNode):
    """Self-referencing rule on a single field — symmetric (#109).

    Instances sharing an ``order_id`` are translations of one another,
    the case that revealed #109 (a source model targeting itself, with
    ``local_field == target_field``). The relation is symmetric: ``p``
    matches ``q`` exactly when ``q`` matches ``p``, so each unordered
    pair must be stored once, whichever instance is saved first and
    whichever save path (source or target branch) writes it.

    A single rule, ``shared=False``: never a pivot under ``clade.E003``
    or for closure, so no derived row is ever produced.
    """

    title = models.CharField(max_length=64)
    order_id = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "order_id",
                to="tests.AffinityTranslation",
                target_field="order_id",
                channel="translation",
            ),
        ]

    def __str__(self) -> str:
        return self.title


class AffinityRelay(CladeNode):
    """Self-referencing rule across two fields — directed (#109).

    A row ``p -> q`` records ``p.out_ref == q.in_ref``; a row ``q -> p``
    records ``q.out_ref == p.in_ref``. Both may hold at once, with
    different values: they are two facts, not a mirrored duplicate, and
    must both be kept. Guards the #109 fix against collapsing them.
    """

    name = models.CharField(max_length=64)
    out_ref = models.CharField(max_length=64, null=True, blank=True)
    in_ref = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "out_ref",
                to="tests.AffinityRelay",
                target_field="in_ref",
                channel="relay",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class AffinityValueSample(models.Model):
    """One nullable field per type ``clade.E002`` allows (#129).

    Not a node and named by no rule: it only lets the tests write a value
    in some in-memory form and read back what the database returns, for
    every allowed type, without a rule per type.
    """

    text_char = models.CharField(max_length=64, null=True)
    text_long = models.TextField(null=True)
    text_slug = models.SlugField(null=True)
    text_email = models.EmailField(null=True)
    text_url = models.URLField(null=True)
    ip = models.GenericIPAddressField(null=True)
    uid = models.UUIDField(null=True)
    count = models.IntegerField(null=True)
    count_small = models.SmallIntegerField(null=True)
    count_big = models.BigIntegerField(null=True)
    count_positive = models.PositiveIntegerField(null=True)
    count_positive_small = models.PositiveSmallIntegerField(null=True)
    count_positive_big = models.PositiveBigIntegerField(null=True)
    flag = models.BooleanField(null=True)
    day = models.DateField(null=True)
    moment = models.DateTimeField(null=True)
    clock = models.TimeField(null=True)
    span = models.DurationField(null=True)
    amount = models.DecimalField(max_digits=5, decimal_places=2, null=True)

    class Meta:
        app_label = "tests"


# Fields of the typed closure fixture below: the types whose in-memory forms
# can differ from what the database returns (#129).
_VALUE_FIELDS = ("amount", "flag", "moment", "day", "count")


def _value_rules() -> list[AffinityRule]:
    return [
        AffinityRule(
            name,
            to="tests.AffinityValuePivot",
            target_field=name,
            channel=f"value_{name}",
            shared=True,
        )
        for name in _VALUE_FIELDS
    ]


class AffinityValuePivot(CladeNode):
    """Consented pivot of the ``value_*`` channels (#129).

    Named by ``AffinityValueMember`` and ``AffinityValueMemberAlt``, both
    ``shared=True``: two members matching one pivot are chained by a
    derived row, as long as their rows carry the same ``value`` text.
    """

    amount = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    flag = models.BooleanField(null=True)
    moment = models.DateTimeField(null=True)
    day = models.DateField(null=True)
    count = models.IntegerField(null=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"


class AffinityValueMember(CladeNode):
    """First source of the ``value_*`` channels (#129)."""

    amount = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    flag = models.BooleanField(null=True)
    moment = models.DateTimeField(null=True)
    day = models.DateField(null=True)
    count = models.IntegerField(null=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = _value_rules()


class AffinityValueMemberAlt(CladeNode):
    """Second source of the ``value_*`` channels (#129)."""

    amount = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    flag = models.BooleanField(null=True)
    moment = models.DateTimeField(null=True)
    day = models.DateField(null=True)
    count = models.IntegerField(null=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = _value_rules()


# =============================================================================
# Benchmark models (#111, DT-020).
#
# Used only by tests/benchmarks/ (marker `benchmark`). Each benchmark module
# owns its tables for the duration of the module and empties them when it
# ends, so that a measured table holds exactly the tree or group under
# measurement: a full scan then costs what it costs at that size.
#
# Do not change these models between the baseline and the final benchmark
# runs of a milestone — the two runs would no longer be comparable.
# =============================================================================


class BenchNode(CladeNode):
    """Tree shapes of the benchmark suite (chain, flat, balanced).

    ``ADOPT`` deletion, so that the same tables serve the ``ADOPT``
    delete measurement and every other tree operation. The path field
    is clade's default (``max_length=255``): the chain shape measures the
    depth a default model can actually reach on each engine.
    """

    parent = models.ForeignKey(  # type: ignore[assignment]
        "self",
        null=True,
        blank=True,
        on_delete=ADOPT,
        related_name="children",
    )

    class Meta(CladeNode.Meta):
        app_label = "tests"


class BenchTarget(CladeNode):
    """Passive target of the direct (``shared=False``) benchmark group."""

    tag = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"


class BenchSource(CladeNode):
    """Source of the direct benchmark group: one DD-005 rule, no closure.

    Touches no ``shared=True`` channel, so its saves never take the
    closure snapshot path: the direct group measures DD-005 resync only.
    """

    tag = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "tag",
                to="tests.BenchTarget",
                target_field="tag",
                channel="bench_direct",
            ),
        ]


class BenchPartner(CladeNode):
    """Pivot of the benchmark closure component (DD-018).

    Named by two ``shared=True`` rules (``BenchMember`` and
    ``BenchMemberAlt``) under ``bench_shared``: a consented junction, so
    members matching one partner are closed into a clique through it.
    """

    zone = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"


class BenchMember(CladeNode):
    """Members of the benchmark closure component."""

    zone = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "zone",
                to="tests.BenchPartner",
                target_field="zone",
                channel="bench_shared",
                shared=True,
            ),
        ]


class BenchMemberAlt(CladeNode):
    """Second ``shared=True`` rule on ``BenchPartner``.

    Exists only to make ``BenchPartner`` a genuine junction under
    ``clade.E003`` and the closure; the benchmarks create no instance.
    """

    zone = models.CharField(max_length=64, null=True, blank=True)

    class Meta(CladeNode.Meta):
        app_label = "tests"
        affinity_rules = [
            AffinityRule(
                "zone",
                to="tests.BenchPartner",
                target_field="zone",
                channel="bench_shared",
                shared=True,
            ),
        ]


# Loaded with this module, so that the Affinity registry built at ready()
# holds their rules (#143).
from tests.value_groups.models import (  # noqa: E402, F401
    ValueGroupByP,
    ValueGroupByQ,
    ValueGroupFeedP,
    ValueGroupFeedQ,
    ValueGroupHub,
)
