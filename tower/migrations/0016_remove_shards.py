from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tower', '0015_duplicates_market_and_shard_retirement'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='wallet',
            name='tower_shards_range',
        ),
        migrations.RemoveField(
            model_name='wallet',
            name='universal_shards',
        ),
        migrations.RemoveConstraint(
            model_name='herodefinition',
            name='tower_hero_positive_cost',
        ),
        # A default lets a rollback re-create the column on existing rows
        # (shard costs come back as 1; nothing reads them any more).
        migrations.AlterField(
            model_name='herodefinition',
            name='shard_cost',
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.RemoveField(
            model_name='herodefinition',
            name='shard_cost',
        ),
        migrations.AddConstraint(
            model_name='herodefinition',
            constraint=models.CheckConstraint(condition=models.Q(('required_fragments__gt', 0)), name='tower_hero_positive_fragments'),
        ),
    ]
