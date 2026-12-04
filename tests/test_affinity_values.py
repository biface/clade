# =============================================================================
# tests/test_affinity_values.py — Affinity.value holds the value as the
# database returns it (#129).
#
# The database compares typed values: a DecimalField holding 1.50 matches
# Decimal("1.5"), a BooleanField holding true matches 1, a DateTimeField
# matches the same instant written in another time zone. Affinity.value is
# text, and the closure groups rows by that text (DD-018): before #129 it
# held str() of the value in memory, so equal values written in different
# forms fell into different (channel, value) groups, and the closure lost
# the pairs that crossed them.
#
#   TestStoredText     For every type clade.E002 allows, the text clade
#                      stores for a value in some in-memory form equals
#                      str() of that value read back from the database.
#   TestRuleRows       The same through the real signals: rows written from
#                      the source side and from the target side carry that
#                      text, and two members holding equal values in
#                      different forms are chained by a derived row.
#
# The same cases run on PostgreSQL and MariaDB through the integration
# subclasses at the end of this module.
#
# Refs: DD-005 (#5), DD-018 (#88), DD-020 (#107), #129
# =============================================================================

import datetime
import uuid
from decimal import Decimal

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q

from clade import affinity
from clade.affinity import Affinity
from tests.models import (
    AffinityValueMember,
    AffinityValueMemberAlt,
    AffinityValuePivot,
    AffinityValueSample,
)

UTC = datetime.timezone.utc
PLUS_ONE = datetime.timezone(datetime.timedelta(hours=1))
UID = uuid.UUID("12345678-1234-5678-1234-567812345678")

# (field of AffinityValueSample, in-memory forms of one value)
FORMS = [
    ("text_char", ["Paris"]),
    ("text_long", ["Paris"]),
    ("text_slug", ["paris"]),
    ("text_email", ["team@example.org"]),
    ("text_url", ["https://example.org/a"]),
    ("ip", ["192.0.2.1", "2001:db8::1", "2001:DB8:0:0:0:0:0:1"]),
    ("uid", [UID, str(UID), str(UID).upper(), UID.hex]),
    ("count", [5, "5", "05"]),
    ("count_small", [5, "05"]),
    ("count_big", [5, "05"]),
    ("count_positive", [5, "05"]),
    ("count_positive_small", [5, "05"]),
    ("count_positive_big", [5, "05"]),
    ("flag", [True, 1, "1", "t", False, 0]),
    (
        "day",
        [
            datetime.date(2026, 1, 1),
            "2026-01-01",
            datetime.datetime(2026, 1, 1, 12, tzinfo=UTC),
        ],
    ),
    (
        "moment",
        [
            datetime.datetime(2026, 1, 1, 9, tzinfo=UTC),
            datetime.datetime(2026, 1, 1, 10, tzinfo=PLUS_ONE),
            "2026-01-01T09:00:00+00:00",
            datetime.datetime(2026, 1, 1, 9, 0, 0, 250000, tzinfo=UTC),
        ],
    ),
    ("clock", [datetime.time(9, 30), "09:30", "09:30:00"]),
    # Django saves a DurationField from a timedelta only.
    (
        "span",
        [datetime.timedelta(hours=1), datetime.timedelta(seconds=3600, microseconds=5)],
    ),
    ("amount", [Decimal("1.50"), Decimal("1.5"), "1.5", 1.5, Decimal("1.500")]),
]

CASES = [
    pytest.param(name, form, id=f"{name}-{form!r}")
    for name, forms in FORMS
    for form in forms
]


def _field(model, name):
    return model._meta.get_field(name)


def _read_back(model, pk, name):
    """The value of *name* as the database returns it."""
    return model.objects.values_list(name, flat=True).get(pk=pk)


@pytest.mark.django_db
class TestStoredText:
    """The helper clade writes ``Affinity.value`` with, on every allowed type."""

    @pytest.mark.parametrize("name,form", CASES)
    def test_text_is_the_value_read_back(self, name, form):
        sample = AffinityValueSample.objects.create(**{name: form})
        stored = _read_back(AffinityValueSample, sample.pk, name)

        text = affinity._affinity_value(_field(AffinityValueSample, name), form)

        assert text == str(stored)

    @pytest.mark.filterwarnings("ignore:DateTimeField .* received a naive datetime")
    def test_naive_datetime_is_read_in_the_default_time_zone(self):
        """Django stores a naive datetime as local time when ``USE_TZ`` is on."""
        naive = datetime.datetime(2026, 1, 1, 9)
        sample = AffinityValueSample.objects.create(moment=naive)
        stored = _read_back(AffinityValueSample, sample.pk, "moment")

        text = affinity._affinity_value(_field(AffinityValueSample, "moment"), naive)

        assert text == str(stored)


# (rule field, form stored on the pivot, another form of the same value)
RULE_CASES = [
    pytest.param("amount", Decimal("1.50"), Decimal("1.5"), id="amount"),
    pytest.param("flag", True, 1, id="flag"),
    pytest.param(
        "moment",
        datetime.datetime(2026, 1, 1, 9, tzinfo=UTC),
        datetime.datetime(2026, 1, 1, 10, tzinfo=PLUS_ONE),
        id="moment",
    ),
    pytest.param(
        "day",
        datetime.date(2026, 1, 1),
        datetime.datetime(2026, 1, 1, 12, tzinfo=UTC),
        id="day",
    ),
    pytest.param("count", 5, "05", id="count"),
]


def _channel_values(name):
    return set(
        Affinity.objects.filter(channel=f"value_{name}").values_list("value", flat=True)
    )


def _derived_between(a, b, name):
    ct = ContentType.objects.get_for_model
    ct_a, ct_b = ct(type(a)), ct(type(b))
    return Affinity.objects.filter(
        Q(content_type_a=ct_a, object_id_a=a.pk, content_type_b=ct_b, object_id_b=b.pk)
        | Q(
            content_type_a=ct_b,
            object_id_a=b.pk,
            content_type_b=ct_a,
            object_id_b=a.pk,
        ),
        channel=f"value_{name}",
        is_derived=True,
    ).exists()


@pytest.mark.django_db
class TestRuleRows:
    """Rows written by the real signals for typed rule fields."""

    @pytest.mark.parametrize("name,stored,other", RULE_CASES)
    def test_source_side_writes_the_read_back_text(self, name, stored, other):
        """The pivot first; a member then matches it with another form."""
        pivot = AffinityValuePivot.objects.create(**{name: stored})
        AffinityValueMember.objects.create(**{name: other})
        AffinityValueMemberAlt.objects.create(**{name: stored})

        expected = str(_read_back(AffinityValuePivot, pivot.pk, name))
        assert _channel_values(name) == {expected}

    @pytest.mark.parametrize("name,stored,other", RULE_CASES)
    def test_target_side_writes_the_read_back_text(self, name, stored, other):
        """The members first; the pivot then matches them with another form."""
        AffinityValueMember.objects.create(**{name: stored})
        AffinityValueMemberAlt.objects.create(**{name: stored})
        pivot = AffinityValuePivot.objects.create(**{name: other})

        expected = str(_read_back(AffinityValuePivot, pivot.pk, name))
        assert _channel_values(name) == {expected}

    @pytest.mark.parametrize("name,stored,other", RULE_CASES)
    def test_equal_values_in_two_forms_close_into_one_group(self, name, stored, other):
        AffinityValuePivot.objects.create(**{name: stored})
        member = AffinityValueMember.objects.create(**{name: other})
        alt = AffinityValueMemberAlt.objects.create(**{name: stored})

        assert _derived_between(member, alt, name)


@pytest.mark.integration
class TestStoredTextOnEngine(TestStoredText):
    """The same read-back comparison on PostgreSQL and MariaDB."""


@pytest.mark.integration
class TestRuleRowsOnEngine(TestRuleRows):
    """The same rows on PostgreSQL and MariaDB."""
