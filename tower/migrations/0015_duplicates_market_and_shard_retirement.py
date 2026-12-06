"""Spare copies, the student exchange, and retirement of universal shards.

Shard balances are zeroed through ordinary ledger entries (source
``shards_retired``) so the append-only history still reconciles. The column
itself is dropped in the next migration: PostgreSQL refuses to ALTER a table
in the same transaction that queued row changes on it.
"""
import hashlib
import json
import uuid

import django.db.models.deletion
from django.db import migrations, models


RETIRE_NAMESPACE = uuid.UUID("5f1d7f0e-6a55-4c8e-9a43-2bd6a1b0c901")

PACK_CONFIG = {'price': 50,
 'slots': 3,
 'fragments_per_slot': 2,
 'weights': {'common': 70, 'rare': 22, 'epic': 7, 'legendary': 0},
 'pity_after': 4,
 'legendary_cycle_bps': [60, 109, 158, 207, 256, 304, 353, 402, 451, 500],
 'legendary_fragments': 1,
 'heroes': {'common': ['nis-coder', 'nis-mathematician', 'nis-chemist'],
            'rare': ['nis-roboticist', 'nis-artist', 'nis-biologist'],
            'epic': ['nis-physicist', 'nis-debater', 'nis-astronomer'],
            'legendary': ['nis-musician', 'nis-chessplayer', 'nis-inventor']}}


def retire_shards(apps, schema_editor):
    alias = schema_editor.connection.alias
    wallets = apps.get_model("tower", "Wallet").objects.using(alias)
    operations = apps.get_model("tower", "GameOperation").objects.using(alias)
    entries = apps.get_model("tower", "WalletEntry").objects.using(alias)
    audit = apps.get_model("tower", "TowerAuditEvent").objects.using(alias)
    for wallet in wallets.filter(universal_shards__gt=0).select_related("player").order_by("pk"):
        amount = wallet.universal_shards
        payload = {"wallet": wallet.pk, "retired": amount}
        operation = operations.create(
            player_id=wallet.player_id, actor_scope="system:migration", action="shards_retired",
            request_id=uuid.uuid5(RETIRE_NAMESPACE, str(wallet.pk)),
            payload_hash=hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
            result=payload,
        )
        entry = entries.create(
            wallet=wallet, operation=operation, currency="universal_shards", delta=-amount, balance_after=0,
            reason="Осколки выведены из игры", source="shards_retired", reference="shards-retired",
        )
        audit.create(event_type="shards_retired", student_id=wallet.player.student_id, entry=entry,
                     metadata={"currency": "universal_shards", "before": amount, "after": 0, "delta": -amount})
        wallet.universal_shards = 0
        wallet.save(update_fields=["universal_shards"])


def publish_pack(apps, schema_editor):
    alias = schema_editor.connection.alias
    versions = apps.get_model("tower", "PackVersion").objects.using(alias)
    offers = apps.get_model("tower", "PackOffer").objects.using(alias)
    audit = apps.get_model("tower", "TowerAuditEvent").objects.using(alias)
    version, _ = versions.get_or_create(slug="school-v4", defaults={"config": PACK_CONFIG})
    if version.config != PACK_CONFIG:
        raise RuntimeError("Published school-v4 pack configuration is immutable.")
    offer = offers.filter(pk="school", version__slug__in=["school-v1", "school-v2", "school-v3"]).select_related("version").first()
    if offer:
        before = offer.version.slug
        offer.version_id = version.pk
        offer.save(using=alias, update_fields=["version"])
        audit.create(event_type="catalog_publish", metadata={"offer": offer.pk,
            "before": before, "after": version.slug, "source": "migration_0015"})


class Migration(migrations.Migration):

    dependencies = [
        ('tower', '0014_pack_rewards_and_conversion'),
    ]

    operations = [
        migrations.AddField(
            model_name='playerhero',
            name='duplicate_fragments',
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='playerhero',
            name='duplicates',
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AlterField(
            model_name='walletentry',
            name='currency',
            field=models.CharField(choices=[('niscoin', 'Niscoin'), ('universal_shards', 'Universal shards (retired)')], max_length=24),
        ),
        migrations.AlterField(
            model_name='walletentry',
            name='source',
            field=models.CharField(choices=[('manual_award', 'Teacher award'), ('learning_reward', 'Learning reward'), ('purchase', 'Purchase'), ('correction', 'Administrator correction'), ('fragment_exchange', 'Fragment exchange'), ('fragment_overflow', 'Surplus fragments'), ('shard_conversion', 'Shards to niscoins'), ('shards_retired', 'Shards retired'), ('market_purchase', 'Market purchase'), ('market_sale', 'Market sale')], max_length=32),
        ),
        migrations.CreateModel(
            name='MarketListing',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('price', models.PositiveIntegerField()),
                ('status', models.CharField(choices=[('active', 'Active'), ('sold', 'Sold'), ('cancelled', 'Cancelled')], default='active', max_length=12)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('closed_at', models.DateTimeField(blank=True, null=True)),
                ('buyer', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='market_purchases', to='tower.towerplayer')),
                ('hero', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='market_listings', to='tower.herodefinition')),
                ('listing_operation', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='market_listing', to='tower.gameoperation')),
                ('purchase_operation', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='market_purchase', to='tower.gameoperation')),
                ('seller', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='market_listings', to='tower.towerplayer')),
            ],
            options={
                'indexes': [
                    models.Index(fields=['status', 'hero', 'price', 'id'], name='tower_market_book_idx'),
                    models.Index(fields=['seller', 'status', '-id'], name='tower_market_seller_idx'),
                    models.Index(fields=['buyer', '-closed_at'], name='tower_market_buyer_idx'),
                    models.Index(fields=['hero', 'status', '-closed_at'], name='tower_market_sales_idx'),
                ],
                'constraints': [
                    models.CheckConstraint(condition=models.Q(('price__gte', 1), ('price__lte', 100000)), name='tower_market_price_range'),
                    models.CheckConstraint(condition=models.Q(models.Q(('buyer__isnull', True), ('closed_at__isnull', True), ('purchase_operation__isnull', True), ('status', 'active')), models.Q(('buyer__isnull', False), ('closed_at__isnull', False), ('purchase_operation__isnull', False), ('status', 'sold')), models.Q(('buyer__isnull', True), ('closed_at__isnull', False), ('purchase_operation__isnull', True), ('status', 'cancelled')), _connector='OR'), name='tower_market_status_consistent'),
                    models.CheckConstraint(condition=models.Q(('buyer', models.F('seller')), _negated=True), name='tower_market_not_own'),
                ],
            },
        ),
        migrations.RunPython(retire_shards, migrations.RunPython.noop),
        migrations.RunPython(publish_pack, migrations.RunPython.noop),
    ]
