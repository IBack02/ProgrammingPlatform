"""Guaranteed epic and legendary drops (pack school-v5).

The 10th pack in a row without an epic drop holds an epic slot; the 20th pack in a row without a legendary
holds a legendary character (one legendary fragment completes the card). Both counters reset when that rarity
drops, by chance or by guarantee, and so does the rising legendary chance.

Existing players keep their history: the counters are filled from their past openings and stop one pack
short of a guarantee, so nobody receives a reward retroactively.
"""
from django.db import migrations, models


PACK_CONFIG = {'price': 50,
 'slots': 3,
 'fragments_per_slot': 2,
 'weights': {'common': 70, 'rare': 22, 'epic': 7, 'legendary': 0},
 'pity_after': 4,
 'legendary_cycle_bps': [60, 109, 158, 207, 256, 304, 353, 402, 451, 500],
 'legendary_fragments': 1,
 'epic_pity_after': 10,
 'legendary_pity_after': 20,
 'heroes': {'common': ['nis-coder', 'nis-mathematician', 'nis-chemist'],
            'rare': ['nis-roboticist', 'nis-artist', 'nis-biologist'],
            'epic': ['nis-physicist', 'nis-debater', 'nis-astronomer'],
            'legendary': ['nis-musician', 'nis-chessplayer', 'nis-inventor']}}


def _streak(openings, rarity):
    """Openings in a row, newest first, without a drop of this rarity."""
    count = 0
    for drops in openings:
        if any(drop.get("rarity") == rarity for drop in drops):
            break
        count += 1
    return count


def fill_counters(apps, schema_editor):
    alias = schema_editor.connection.alias
    players = apps.get_model("tower", "TowerPlayer").objects.using(alias)
    openings = apps.get_model("tower", "PackOpening").objects.using(alias)
    cycle = len(PACK_CONFIG["legendary_cycle_bps"])
    for player in players.filter(pk__in=openings.values("player_id")).order_by("pk"):
        history = list(openings.filter(player_id=player.pk).order_by("-id").values_list("drops", flat=True))
        epic = min(_streak(history, "epic"), PACK_CONFIG["epic_pity_after"] - 1)
        legendary = min(_streak(history, "legendary"), PACK_CONFIG["legendary_pity_after"] - 1)
        # The legendary chance now rises until a legendary drops instead of restarting every ten packs.
        players.filter(pk=player.pk).update(epic_pity=epic, legendary_pity=legendary,
                                            pack_cycle_position=min(legendary, cycle - 1))


def publish_pack(apps, schema_editor):
    alias = schema_editor.connection.alias
    versions = apps.get_model("tower", "PackVersion").objects.using(alias)
    offers = apps.get_model("tower", "PackOffer").objects.using(alias)
    audit = apps.get_model("tower", "TowerAuditEvent").objects.using(alias)
    version, _ = versions.get_or_create(slug="school-v5", defaults={"config": PACK_CONFIG})
    if version.config != PACK_CONFIG:
        raise RuntimeError("Published school-v5 pack configuration is immutable.")
    offer = offers.filter(pk="school", version__slug="school-v4").select_related("version").first()
    if offer:
        before = offer.version.slug
        offer.version_id = version.pk
        offer.save(using=alias, update_fields=["version"])
        audit.create(event_type="catalog_publish", metadata={"offer": offer.pk,
            "before": before, "after": version.slug, "source": "migration_0017"})


class Migration(migrations.Migration):

    dependencies = [
        ('tower', '0016_remove_shards'),
    ]

    operations = [
        migrations.AddField(
            model_name='towerplayer',
            name='epic_pity',
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='towerplayer',
            name='legendary_pity',
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.RunPython(fill_counters, migrations.RunPython.noop),
        migrations.RunPython(publish_pack, migrations.RunPython.noop),
    ]
