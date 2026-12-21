import io
import uuid
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase, override_settings

from tower.models import PackOpening, PlayerCosmetic, PlayerHero, TowerPlayer, Wallet
from tower.services.collection import buy_cosmetic, exchange_fragments, open_pack
from tower.services.wallet import adjust_wallet
from . import test_wallet_concurrency as wallet_races
from .wallet_fixtures import WalletFixtures


@skipUnless(connection.vendor == "postgresql", "Collection races require PostgreSQL row locks")
@override_settings(TOWER_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class CollectionConcurrencyTests(WalletFixtures, TransactionTestCase):
    parallel = wallet_races.WalletConcurrencyTests.parallel

    def setUp(self):
        self.create_accounts()
        call_command("seed_tower_catalog", stdout=io.StringIO())

    def pack(self, key):
        return open_pack(student=self.student, offer="school", version="school-v5", request_id=key)

    def test_identical_request_keeps_one_charge_and_one_random_result(self):
        self.award(amount=100)
        key = uuid.uuid4()
        results = self.parallel(lambda: self.pack(key), lambda: self.pack(key))
        self.assertTrue(all(kind == "ok" for kind, result in results))
        self.assertEqual(sorted(result["replayed"] for kind, result in results), [False, True])
        self.assertEqual(results[0][1]["drops"], results[1][1]["drops"])
        self.assertEqual((Wallet.objects.get().niscoin, PackOpening.objects.count()), (50, 1))
        self.assertEqual(TowerPlayer.objects.get().pack_cycle_position, 1)

    @patch("tower.services.collection._draw", return_value=("nis-coder", "common"))
    @patch("tower.services.collection._legendary_slot", return_value=None)
    def test_two_different_packs_advance_counters_without_losing_a_step(self, gate, draw):
        self.award(amount=100)
        TowerPlayer.objects.update(pack_cycle_position=3, epic_pity=8, legendary_pity=3)
        results = self.parallel(lambda: self.pack(uuid.uuid4()), lambda: self.pack(uuid.uuid4()))
        self.assertTrue(all(kind == "ok" for kind, result in results))
        self.assertEqual(sorted(result["legendary_chance_bps"] for kind, result in results), [207, 256])
        # Exactly one of the two packs is the 10th without an epic, so exactly one gets the guarantee.
        self.assertEqual(sorted(result["epic_guaranteed"] for kind, result in results), [False, True])
        player = TowerPlayer.objects.get()
        self.assertEqual((player.pack_cycle_position, player.epic_pity, player.legendary_pity), (5, 0, 5))
        self.assertEqual((Wallet.objects.get().niscoin, PackOpening.objects.count()), (0, 2))

    def test_two_packs_cannot_spend_the_same_coins(self):
        self.award(amount=50)
        results = self.parallel(lambda: self.pack(uuid.uuid4()), lambda: self.pack(uuid.uuid4()))
        self.assertEqual(sorted(kind for kind, result in results), ["error", "ok"])
        self.assertIn(("error", "insufficient_funds"), results)
        self.assertEqual((Wallet.objects.get().niscoin, PackOpening.objects.count()), (0, 1))

    def test_same_cosmetic_cannot_be_bought_twice(self):
        self.award(amount=100)
        def buy():
            return buy_cosmetic(student=self.student, cosmetic_id="cap", request_id=uuid.uuid4())
        results = self.parallel(buy, buy)
        self.assertEqual(sorted(kind for kind, result in results), ["error", "ok"])
        self.assertIn(("error", "already_owned"), results)
        self.assertEqual((Wallet.objects.get().niscoin, PlayerCosmetic.objects.count()), (70, 1))

    def test_concurrent_legacy_exchanges_are_both_denied(self):
        self.award(amount=100)
        def exchange():
            return exchange_fragments(student=self.student, hero_id="nis-coder", quantity=10, request_id=uuid.uuid4())
        results = self.parallel(exchange, exchange)
        self.assertEqual(results, [("error", "fragment_exchange_disabled"), ("error", "fragment_exchange_disabled")])
        self.assertEqual(Wallet.objects.get().niscoin, 100)
        self.assertFalse(PlayerHero.objects.exists())
