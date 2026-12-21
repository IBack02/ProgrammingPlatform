import importlib
import io
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, override_settings

from tower.models import (CharacterSetEntitlement, HeroDefinition, PackOffer, PackOpening, PackVersion,
                          PlayerCharacterSet, PlayerCosmetic, PlayerHero, TowerPlayer, Wallet)
from tower.services.collection import _legendary_slot, legendary_chance, open_pack
from .wallet_fixtures import WalletFixtures


@override_settings(TOWER_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class CollectionRulesTests(WalletFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.create_accounts()

    def pack(self, key=None, version="school-v5"):
        return open_pack(student=self.student, offer="school", version=version, request_id=key or uuid.uuid4())

    def test_thresholds_and_seed_match_frozen_migration(self):
        self.assertEqual(set(HeroDefinition.objects.filter(rarity="epic").values_list("required_fragments", flat=True)), {6})
        self.assertEqual(set(HeroDefinition.objects.filter(rarity="legendary").values_list("required_fragments", flat=True)), {1})
        call_command("seed_tower_catalog", stdout=io.StringIO())
        self.assertEqual(PackVersion.objects.count(), 5)
        self.assertEqual(PackOffer.objects.get(pk="school").version.slug, "school-v5")

    def test_exact_legendary_roll_boundaries_and_cap(self):
        config = PackVersion.objects.get(slug="school-v2").config
        for position, ticket, hit in [(0, 9939, False), (0, 9940, True), (0, 9999, True),
                                      (9, 9499, False), (9, 9500, True), (9, 9999, True)]:
            chance = legendary_chance(config, position)
            with patch("tower.services.collection.secrets.randbelow", side_effect=[ticket, 2]):
                self.assertEqual(_legendary_slot(config, chance), 2 if hit else None)
        self.assertEqual(legendary_chance(config, 10), 60)
        current = PackVersion.objects.get(slug="school-v5").config
        self.assertEqual((legendary_chance(current, 9), legendary_chance(current, 15)), (500, 500))
        self.assertTrue(all(60 <= value <= 500 for value in config["legendary_cycle_bps"]))
        self.assertEqual(sorted(config["legendary_cycle_bps"]), config["legendary_cycle_bps"])

    @patch("tower.services.collection._draw", return_value=("nis-coder", "common"))
    @patch("tower.services.collection._legendary_slot", return_value=None)
    def test_guarantees_land_on_the_tenth_and_twentieth_pack_and_replay_once(self, gate, draw):
        self.award(amount=1000)
        results, keys = [], []
        for _ in range(20):
            keys.append(uuid.uuid4())
            results.append(self.pack(keys[-1]))
        self.assertEqual([index + 1 for index, result in enumerate(results) if result["epic_guaranteed"]], [10, 20])
        self.assertEqual([index + 1 for index, result in enumerate(results) if result["legendary_guaranteed"]], [20])
        tenth, last = results[9]["drops"], results[19]["drops"]
        self.assertEqual([drop["rarity"] for drop in tenth], ["common", "common", "epic"])
        self.assertEqual([drop["rarity"] for drop in last], ["common", "epic", "legendary"])
        self.assertEqual([drop.get("guaranteed") for drop in last], [None, "epic", "legendary"])
        # One legendary fragment is a whole character.
        self.assertEqual((last[2]["quantity"], last[2]["required"], last[2]["completed"]), (1, 1, True))
        self.assertEqual([result["epic_pity_before"] for result in results[:10]], list(range(10)))
        self.assertEqual(results[10]["epic_pity_before"], 0)
        # The legendary chance climbs to 5% and holds there until the legendary drops.
        chances = [result["legendary_chance_bps"] for result in results]
        self.assertEqual(chances[:10], [60, 109, 158, 207, 256, 304, 353, 402, 451, 500])
        self.assertEqual(set(chances[10:]), {500})
        player = TowerPlayer.objects.get()
        self.assertEqual((player.epic_pity, player.legendary_pity, player.pack_cycle_position), (0, 0, 0))
        replay = self.pack(keys[-1])
        self.assertEqual(replay, {**results[-1], "replayed": True})
        self.assertEqual((PackOpening.objects.count(), Wallet.objects.get().niscoin), (20, 0))
        self.assertEqual(TowerPlayer.objects.get().legendary_pity, 0)

    @patch("tower.services.collection._draw", return_value=("nis-physicist", "epic"))
    @patch("tower.services.collection._legendary_slot", return_value=0)
    @patch("tower.services.collection.secrets.choice", side_effect=lambda values: values[0])
    def test_natural_epic_and_legendary_reset_their_counters_and_the_chance(self, choice, gate, draw):
        self.award(amount=50)
        TowerPlayer.objects.update(epic_pity=7, legendary_pity=15, pack_cycle_position=9)
        result = self.pack()
        self.assertFalse(result["epic_guaranteed"] or result["legendary_guaranteed"])
        self.assertEqual([drop["rarity"] for drop in result["drops"]], ["legendary", "epic", "epic"])
        self.assertNotIn("guaranteed", result["drops"][0])
        self.assertEqual(result["legendary_chance_bps"], 500)
        self.assertEqual((result["epic_pity_after"], result["legendary_pity_after"], result["cycle_after"]), (0, 0, 0))
        self.assertEqual(legendary_chance(PackOffer.objects.get().version.config, 0), 60)

    @patch("tower.services.collection._draw", return_value=("nis-coder", "common"))
    @patch("tower.services.collection._legendary_slot", return_value=None)
    def test_counters_rise_one_per_pack_and_the_guarantee_waits_for_the_tenth(self, gate, draw):
        self.award(amount=100)
        TowerPlayer.objects.update(epic_pity=8, legendary_pity=17)  # eight packs in a row without an epic
        ninth = self.pack()
        self.assertEqual((ninth["epic_guaranteed"], ninth["epic_pity_after"], ninth["legendary_pity_after"]), (False, 9, 18))
        tenth = self.pack()
        self.assertEqual((tenth["epic_guaranteed"], tenth["legendary_guaranteed"]), (True, False))
        self.assertEqual((tenth["epic_pity_after"], tenth["legendary_pity_after"]), (0, 19))

    @patch("tower.services.collection._draw", return_value=("nis-coder", "common"))
    @patch("tower.services.collection._legendary_slot", return_value=1)
    @patch("tower.services.collection.secrets.choice", side_effect=lambda values: values[0])
    def test_legendary_one_fragment_unlocks_set_and_resets_the_chance(self, choice, gate, draw):
        self.award(amount=50)
        TowerPlayer.objects.update(pack_cycle_position=8, pack_misses=4)
        result = self.pack()
        drop = result["drops"][1]
        self.assertEqual((drop["rarity"], drop["quantity"], drop["required"], drop["added"]), ("legendary", 1, 1, 1))
        self.assertTrue(drop["completed"])
        self.assertEqual(PlayerCosmetic.objects.count(), 6)
        self.assertEqual((result["cycle_before"], result["cycle_after"], result["legendary_chance_bps"]), (8, 0, 451))
        self.assertEqual(TowerPlayer.objects.get().pack_cycle_position, 0)

    @patch("tower.services.collection._draw", return_value=("nis-coder", "common"))
    @patch("tower.services.collection._legendary_slot", return_value=None)
    def test_old_pack_versions_keep_their_ten_pack_cycle_and_no_guarantees(self, gate, draw):
        self.award(amount=550)
        PackOffer.objects.update(version=PackVersion.objects.get(slug="school-v4"))
        chances = [self.pack(version="school-v4")["legendary_chance_bps"] for _ in range(11)]
        self.assertEqual(chances, [60, 109, 158, 207, 256, 304, 353, 402, 451, 500, 60])
        self.assertFalse(any(drop.get("guaranteed") for opening in PackOpening.objects.all() for drop in opening.drops))
        self.assertEqual(TowerPlayer.objects.get().epic_pity, 11)

    @patch("tower.services.collection._legendary_slot", return_value=None)
    def test_migration_fills_counters_from_history_one_pack_short_of_a_guarantee(self, gate):
        self.award(amount=1200)
        PackOffer.objects.update(version=PackVersion.objects.get(slug="school-v4"))
        with patch("tower.services.collection._draw", return_value=("nis-physicist", "epic")):
            self.pack(version="school-v4")
        with patch("tower.services.collection._draw", return_value=("nis-coder", "common")):
            for _ in range(2):
                self.pack(version="school-v4")
        migration = importlib.import_module("tower.migrations.0017_pack_guarantees")
        apps = MigrationExecutor(connection).loader.project_state().apps
        TowerPlayer.objects.update(epic_pity=0, legendary_pity=0, pack_cycle_position=0)
        migration.fill_counters(apps, SimpleNamespace(connection=connection))
        player = TowerPlayer.objects.get()
        self.assertEqual((player.epic_pity, player.legendary_pity, player.pack_cycle_position), (2, 3, 3))
        with patch("tower.services.collection._draw", return_value=("nis-coder", "common")):
            for _ in range(20):
                self.pack(version="school-v4")
        migration.fill_counters(apps, SimpleNamespace(connection=connection))
        player = TowerPlayer.objects.get()
        self.assertEqual((player.epic_pity, player.legendary_pity, player.pack_cycle_position), (9, 19, 9))
        PackOffer.objects.update(version=PackVersion.objects.get(slug="school-v5"))
        with patch("tower.services.collection._draw", return_value=("nis-coder", "common")):
            first = open_pack(student=self.student, offer="school", version="school-v5", request_id=uuid.uuid4())
        self.assertEqual((first["epic_guaranteed"], first["legendary_guaranteed"]), (True, True))

    @patch("tower.services.collection._legendary_slot", return_value=None)
    @patch("tower.services.collection._draw", return_value=("nis-physicist", "epic"))
    def test_six_epic_fragments_unlock_once_and_reconcile_wallet(self, draw, gate):
        self.award(amount=50)
        result = self.pack()
        self.assertEqual([drop["completed"] for drop in result["drops"]], [False, False, True])
        self.assertEqual(PlayerCosmetic.objects.count(), 6)
        self.assertEqual(Wallet.objects.get().niscoin, 0)
        self.assertEqual(PlayerHero.objects.get(hero_id="nis-physicist").fragments, 6)
        call_command("reconcile_tower_wallets", stdout=io.StringIO())

    @patch("tower.services.collection._legendary_slot", return_value=None)
    @patch("tower.services.collection._draw", return_value=("nis-coder", "common"))
    def test_failure_rolls_back_cycle_and_money(self, draw, gate):
        self.award(amount=50)
        TowerPlayer.objects.update(pack_cycle_position=9)
        with patch("tower.services.collection.PackOpening.objects.create", side_effect=RuntimeError("storage failed")):
            with self.assertRaises(RuntimeError):
                self.pack()
        self.assertEqual(TowerPlayer.objects.get().pack_cycle_position, 9)
        self.assertEqual((TowerPlayer.objects.get().epic_pity, TowerPlayer.objects.get().legendary_pity), (0, 0))
        self.assertEqual(Wallet.objects.get().niscoin, 50)
        self.assertFalse(PackOpening.objects.exists())

    @patch("tower.services.collection._draw", return_value=("nis-coder", "common"))
    def test_old_receipt_replays_after_upgrade_without_advancing_new_cycle(self, draw):
        self.award(amount=100)
        offer = PackOffer.objects.get(pk="school")
        old = PackVersion.objects.get(slug="school-v1")
        PackOffer.objects.filter(pk=offer.pk).update(version=old)
        key = uuid.uuid4()
        first = self.pack(key, version="school-v1")
        PackOffer.objects.filter(pk=offer.pk).update(version=offer.version)
        replay = self.pack(key, version="school-v1")
        self.assertEqual(replay, {**first, "replayed": True})
        self.assertEqual(TowerPlayer.objects.get().pack_cycle_position, 0)
        self.assertEqual((PackOpening.objects.count(), Wallet.objects.get().niscoin), (1, 50))

    def test_migration_unlocks_existing_progress_and_keeps_grants_idempotent(self):
        self.award(amount=50)
        player = TowerPlayer.objects.get()
        HeroDefinition.objects.filter(rarity__in=["epic", "legendary"]).update(required_fragments=10)
        PlayerHero.objects.create(player=player, hero_id="nis-physicist", fragments=6)
        PlayerHero.objects.create(player=player, hero_id="nis-musician", fragments=2)
        PlayerHero.objects.create(player=player, hero_id="nis-debater", fragments=4)
        frozen_v1 = PackVersion.objects.get(slug="school-v1").config
        PackOffer.objects.update(version=PackVersion.objects.get(slug="school-v1"), is_active=False)
        apps = MigrationExecutor(connection).loader.project_state().apps
        migration = importlib.import_module("tower.migrations.0012_collection_rules_v2")
        for _ in range(2):
            migration.publish_rules(apps, SimpleNamespace(connection=connection))
        self.assertEqual(PlayerHero.objects.filter(assembled_at__isnull=False).count(), 2)
        self.assertEqual(PlayerHero.objects.get(hero_id="nis-musician").fragments, 2)
        self.assertEqual((CharacterSetEntitlement.objects.count(), PlayerCharacterSet.objects.count(), PlayerCosmetic.objects.count()), (2, 2, 12))
        self.assertEqual(PackVersion.objects.get(slug="school-v1").config, frozen_v1)
        self.assertFalse(PackOffer.objects.get().is_active)
        self.assertEqual(Wallet.objects.get().niscoin, 50)
