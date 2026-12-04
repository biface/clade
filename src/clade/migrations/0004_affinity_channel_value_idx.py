# =============================================================================
# clade/migrations/0004_affinity_channel_value_idx.py — Index on
# (channel, value) for the closure groups (DD-020, #118).
#
# The closure (DD-018) reads, wipes and lists the rows of one
# (channel, value) group at a time. The side indexes of 0001 start with a
# content type and cannot serve these filters: every closure statement
# scanned the whole table (or a whole side index), whatever the size of
# the group.
#
# Identical DDL on every backend: a plain B-tree index on two CharFields
# (see 0001_affinity.py). It is built by an ordinary CREATE INDEX: on
# PostgreSQL that blocks writes to clade_affinity while the index builds.
#
# Reverse: the index is dropped.
#
# Refs: DD-005 (#5), DD-018 (#88), DD-020 (#107), #118
# =============================================================================

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("clade", "0003_affinity_unique_pair"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="affinity",
            index=models.Index(
                fields=["channel", "value"],
                name="clade_affin_channel_value_idx",
            ),
        ),
    ]
