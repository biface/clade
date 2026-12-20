# =============================================================================
# clade/migrations/0003_affinity_unique_pair.py — One Affinity row per
# (pair, channel): the UniqueConstraint required by #66, and the cleanup
# of the rows v0.7.0 stored twice (#109).
#
# 1. remove_duplicate_rows (data, every channel)
#        Exact duplicates on (content_type_a, object_id_a, content_type_b,
#        object_id_b, channel) are not produced by v0.7.0 in sequential
#        use, but nothing prevented them (e.g. two concurrent saves each
#        recreating the same rows). The lowest pk of each group is kept.
# 2. remove_mirrored_rows (data, symmetric self-referencing rules only)
#        A rule targeting its own model on the same field wrote each pair
#        in both orientations. The row with object_id_a < object_id_b is
#        kept; a remaining row in the other orientation is flipped.
#        Mirrored rows of directed rules (local_field != target_field) are
#        distinct facts and are left alone.
#        Which rules are symmetric is read from the live models'
#        Meta.affinity_rules: the migration state does not carry this
#        option, and the rows alone cannot tell a symmetric rule from a
#        directed one. Only the declared attributes are read (to,
#        local_field, target_field, channel), and ``to`` is resolved here
#        with the app registry: the migration runs no code of clade, and
#        depends only on the declared attributes, public with
#        Meta.affinity_rules (DA-021, #142).
# 3. AlterField is_derived
#        help_text only, no SQL: brings the migration state in line with
#        the model (0002 still named a clade/closure.py that never
#        existed), so makemigrations --check is clean.
# 4. AddConstraint clade_affinity_unique_pair
#
# Reverse: the constraint is dropped; removed rows are not restored. Exact
# duplicates carried nothing, and the orientation kept still describes each
# symmetric pair. A save does not rewrite the rows of unchanged rule fields
# (#119): rebuild_affinities() or ``manage.py clade_rebuild`` rewrites the
# rows from the rules (#122).
#
# Pk lists are read first and deleted by chunks: MariaDB refuses a DELETE
# whose subquery reads the table being deleted from (error 1093).
#
# Refs: DD-005 (#5), DA-021 (#133), #66, #109, #119, #122, #142
# =============================================================================

from django.apps import apps as global_apps
from django.db import migrations, models
from django.db.models import Count, Exists, F, Min, OuterRef

_PAIR_FIELDS = (
    "content_type_a",
    "object_id_a",
    "content_type_b",
    "object_id_b",
    "channel",
)
_CHUNK = 500


def _delete_pks(queryset, pks):
    for start in range(0, len(pks), _CHUNK):
        queryset.filter(pk__in=pks[start : start + _CHUNK]).delete()


def _symmetric_self_rules():
    """``(app_label, model_name, channel)`` of every symmetric self rule.

    A rule is symmetric when it targets its own model on the same field.
    ``to`` is resolved as ``AffinityRule`` resolves it, by
    ``apps.get_model()``; a rule whose ``to`` does not resolve is skipped.
    """
    found = []
    for model in global_apps.get_models():
        meta = model._meta
        for rule in getattr(meta, "affinity_rules", None) or []:
            if rule.local_field != rule.target_field:
                continue
            try:
                target = global_apps.get_model(rule.to)
            except (LookupError, ValueError):
                continue
            if target is model:
                found.append((meta.app_label, meta.model_name, rule.channel))
    return found


def remove_duplicate_rows(apps, schema_editor):
    Affinity = apps.get_model("clade", "Affinity")
    rows = Affinity.objects.using(schema_editor.connection.alias)

    groups = (
        rows.values(*_PAIR_FIELDS)
        .annotate(keep=Min("pk"), copies=Count("pk"))
        .filter(copies__gt=1)
    )
    for group in list(groups):
        keep = group.pop("keep")
        group.pop("copies")
        extra = list(rows.filter(**group).exclude(pk=keep).values_list("pk", flat=True))
        _delete_pks(rows, extra)


def remove_mirrored_rows(apps, schema_editor):
    Affinity = apps.get_model("clade", "Affinity")
    ContentType = apps.get_model("contenttypes", "ContentType")
    alias = schema_editor.connection.alias
    rows = Affinity.objects.using(alias)

    for app_label, model_name, channel in _symmetric_self_rules():
        ct = (
            ContentType.objects.using(alias)
            .filter(app_label=app_label, model=model_name)
            .first()
        )
        if ct is None:
            continue
        scope = rows.filter(content_type_a=ct, content_type_b=ct, channel=channel)
        reversed_rows = scope.filter(object_id_a__gt=F("object_id_b"))
        mirror = scope.filter(
            object_id_a=OuterRef("object_id_b"),
            object_id_b=OuterRef("object_id_a"),
        )

        mirrored = list(
            reversed_rows.filter(Exists(mirror)).values_list("pk", flat=True)
        )
        _delete_pks(rows, mirrored)

        for row in reversed_rows:
            row.object_id_a, row.object_id_b = row.object_id_b, row.object_id_a
            row.save(update_fields=["object_id_a", "object_id_b"])


class Migration(migrations.Migration):
    dependencies = [
        ("clade", "0002_affinity_is_derived"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(remove_duplicate_rows, migrations.RunPython.noop),
        migrations.RunPython(remove_mirrored_rows, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="affinity",
            name="is_derived",
            field=models.BooleanField(
                default=False,  # type: ignore[reportArgumentType]
                help_text=(
                    "False for a direct pair materialised by the v0.5.0 "
                    "signal handlers (DD-005). True for a pair produced by "
                    "the declared-rule graph closure (DD-018, v0.6.0) — "
                    "see _recompute_shared_closure() in this module."
                ),
            ),
        ),
        migrations.AddConstraint(
            model_name="affinity",
            constraint=models.UniqueConstraint(
                fields=_PAIR_FIELDS,
                name="clade_affinity_unique_pair",
            ),
        ),
    ]
