import importlib
import io
import json
import uuid
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import Student

from tower.models import (CharacterSetEntitlement, GameOperation, HeroDefinition, MarketListing, PackOffer,
                          PackVersion, PlayerHero, TowerPlayer, Wallet, WalletEntry)
from tower.services.collection import _grant, open_pack
from tower.services.market import MARKET_MAX_ACTIVE_LISTINGS, buy_listing, cancel_listing, list_duplicate
from tower.services.wallet import WalletError, student_wallet
from .wallet_fixtures import WalletFixtures
from . import test_wallet_concurrency as wallet_races


class MarketFixtures(WalletFixtures):
    def buyer_coins(self, amount=200):
        return self.award(teacher=self.other_teacher, student_id=self.other_student.pk,
                          class_id=self.other_group.pk, amount=amount)

    def spare(self, hero_id="nis-coder", copies=1, student=None):
        """Give a complete card plus ``copies`` complete spares."""
        player = student_wallet(student or self.student).player
        hero = HeroDefinition.objects.get(pk=hero_id)
        return _grant(player, hero, hero.required_fragments * (copies + 1))

    def listing(self, price=30, hero_id="nis-coder", key=None):
        return list_duplicate(student=self.student, hero_id=hero_id, price=price, request_id=key or uuid.uuid4())

    def buy(self, listing_id, price=30, key=None, student=None):
        return buy_listing(student=student or self.other_student, listing_id=listing_id, price=price,
                           request_id=key or uuid.uuid4())


@override_settings(TOWER_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DuplicateTests(MarketFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.create_accounts()

    def test_fragments_after_assembly_build_tradeable_spares_with_carry_over(self):
        player = student_wallet(self.student).player
        coder = HeroDefinition.objects.get(pk="nis-coder")
        result = _grant(player, coder, 25)
        row = PlayerHero.objects.get(player=player, hero=coder)
        self.assertEqual((row.fragments, row.duplicates, row.duplicate_fragments), (10, 1, 5))
        self.assertEqual((result["added"], result["to_duplicate"], result["duplicates_completed"]), (10, 15, 1))
        result = _grant(player, coder, 6)
        row.refresh_from_db()
        self.assertEqual((row.duplicates, row.duplicate_fragments, result["duplicates_completed"]), (2, 1, 1))

    def test_pack_never_creates_shards_and_each_extra_legendary_is_a_spare(self):
        self.award(amount=100)
        player = TowerPlayer.objects.get()
        PlayerHero.objects.create(player=player, hero_id="nis-musician", fragments=1, assembled_at=timezone.now())
        with patch("tower.services.collection._legendary_slot", return_value=0), \
                patch("tower.services.collection.secrets.choice", return_value="nis-musician"), \
                patch("tower.services.collection._draw", return_value=("nis-coder", "common")):
            result = open_pack(student=self.student, offer="school", version="school-v5", request_id=uuid.uuid4())
        self.assertEqual(result["drops"][0]["duplicates_completed"], 1)
        self.assertEqual(PlayerHero.objects.get(hero_id="nis-musician").duplicates, 1)
        self.assertFalse(WalletEntry.objects.exclude(currency="niscoin").exists())
        self.assertNotIn("overflow_rates", PackOffer.objects.get(pk="school").version.config)
        call_command("reconcile_tower_wallets", stdout=io.StringIO())

    def test_journal_shows_duplicates_instead_of_shards(self):
        self.spare(copies=2)
        client = self.account_client()
        page = client.get(reverse("tower:home"))
        self.assertEqual(page.context["duplicate_count"], 2)
        self.assertContains(page, "×2")
        for tab in ("collection", "packs", "wallet", "market"):
            body = client.get(reverse("tower:home"), {"tab": tab}).content.decode()
            self.assertNotIn("осколк", body)
            self.assertNotIn("universal_shards", body)
        self.assertEqual(client.post(reverse("tower:student_action_api", args=["convert"]),
                                     json.dumps({"quantity": 1, "request_id": str(uuid.uuid4())}),
                                     content_type="application/json").status_code, 400)


@override_settings(TOWER_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class MarketServiceTests(MarketFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.create_accounts()

    def test_listing_moves_one_spare_into_escrow_once(self):
        self.spare(copies=1)
        key = uuid.uuid4()
        first = self.listing(price=40, key=key)
        self.assertEqual(self.listing(price=40, key=key), {**first, "replayed": True})
        with self.assertRaises(WalletError) as conflict:
            self.listing(price=41, key=key)
        self.assertEqual(conflict.exception.code, "request_conflict")
        self.assertEqual(PlayerHero.objects.get(hero_id="nis-coder").duplicates, 0)
        listing = MarketListing.objects.get()
        self.assertEqual((listing.price, listing.status), (40, "active"))
        with self.assertRaises(WalletError) as none_left:
            self.listing(price=40)
        self.assertEqual(none_left.exception.code, "no_duplicate")
        self.assertEqual(MarketListing.objects.count(), 1)

    def test_cannot_list_main_copy_partial_spare_or_invalid_price(self):
        player = student_wallet(self.student).player
        _grant(player, HeroDefinition.objects.get(pk="nis-coder"), 19)
        for price in (0, -1, 100_001, 1.5, "5", True, None):
            with self.subTest(price=price), self.assertRaises(WalletError) as invalid:
                self.listing(price=price)
            self.assertEqual(invalid.exception.code, "invalid_price")
        with self.assertRaises(WalletError) as partial:
            self.listing(price=10)
        self.assertEqual(partial.exception.code, "no_duplicate")
        self.assertFalse(MarketListing.objects.exists())

    def test_active_listing_limit(self):
        self.spare(copies=MARKET_MAX_ACTIVE_LISTINGS + 1)
        for _ in range(MARKET_MAX_ACTIVE_LISTINGS):
            self.listing(price=5)
        with self.assertRaises(WalletError) as limit:
            self.listing(price=5)
        self.assertEqual(limit.exception.code, "listing_limit")
        self.assertEqual(PlayerHero.objects.get(hero_id="nis-coder").duplicates, 1)

    def test_purchase_pays_seller_assembles_buyer_card_and_keeps_buyer_fragments(self):
        self.spare(hero_id="nis-artist")
        listing_id = self.listing(price=30, hero_id="nis-artist")["listing_id"]
        self.buyer_coins(100)
        buyer = student_wallet(self.other_student).player
        PlayerHero.objects.create(player=buyer, hero_id="nis-artist", fragments=4)
        key = uuid.uuid4()
        result = self.buy(listing_id, key=key)
        self.assertEqual(self.buy(listing_id, key=key), {**result, "replayed": True})
        self.assertEqual(result["received"]["added_to"], "collection")
        card = PlayerHero.objects.get(player=buyer, hero_id="nis-artist")
        self.assertEqual((card.fragments, card.duplicate_fragments, card.duplicates), (10, 4, 0))
        self.assertIsNotNone(card.assembled_at)
        self.assertTrue(CharacterSetEntitlement.objects.filter(player=buyer, hero_id="nis-artist").exists())
        wallets = {wallet.player.student_id: wallet.niscoin for wallet in Wallet.objects.select_related("player")}
        self.assertEqual(wallets, {self.student.pk: 30, self.other_student.pk: 70})
        listing = MarketListing.objects.get()
        self.assertEqual((listing.status, listing.buyer_id), ("sold", buyer.pk))
        self.assertEqual(set(WalletEntry.objects.filter(reference=f"market:{listing.pk}").values_list("source", "delta")),
                         {("market_purchase", -30), ("market_sale", 30)})
        with self.assertRaises(WalletError) as gone:
            self.buy(listing_id)
        self.assertEqual(gone.exception.code, "listing_unavailable")
        call_command("reconcile_tower_wallets", stdout=io.StringIO())

    def test_buyer_who_owns_the_card_gets_a_resellable_spare(self):
        self.spare()
        self.spare(student=self.other_student, copies=0)
        listing_id = self.listing()["listing_id"]
        self.buyer_coins()
        self.assertEqual(self.buy(listing_id)["received"]["added_to"], "duplicates")
        buyer_card = PlayerHero.objects.get(player__student=self.other_student, hero_id="nis-coder")
        self.assertEqual(buyer_card.duplicates, 1)
        resale = list_duplicate(student=self.other_student, hero_id="nis-coder", price=99, request_id=uuid.uuid4())
        self.assertEqual(MarketListing.objects.get(pk=resale["listing_id"]).seller, buyer_card.player)

    def test_rejected_purchases_change_nothing(self):
        self.spare(copies=1)
        listing_id = self.listing(price=30)["listing_id"]
        self.buyer_coins(20)
        for kwargs, code in [({}, "insufficient_funds"), ({"price": 29}, "price_changed"),
                             ({"student": self.student}, "own_listing")]:
            with self.subTest(code=code), self.assertRaises(WalletError) as rejected:
                self.buy(listing_id, **kwargs)
            self.assertEqual(rejected.exception.code, code)
        with self.assertRaises(WalletError) as missing:
            self.buy(listing_id + 100)
        self.assertEqual(missing.exception.code, "listing_unavailable")
        self.assertEqual(MarketListing.objects.get().status, "active")
        self.assertEqual(Wallet.objects.get(player__student=self.other_student).niscoin, 20)
        self.assertFalse(GameOperation.objects.filter(action__in=["market_buy", "market_sale"]).exists())

    def test_cancel_returns_the_spare_and_only_seller_can_cancel(self):
        self.spare(copies=1)
        listing_id = self.listing()["listing_id"]
        with self.assertRaises(WalletError) as foreign:
            cancel_listing(student=self.other_student, listing_id=listing_id)
        self.assertEqual(foreign.exception.code, "listing_unavailable")
        result = cancel_listing(student=self.student, listing_id=listing_id)
        self.assertEqual(result["returned"]["added_to"], "duplicates")
        self.assertEqual(PlayerHero.objects.get(hero_id="nis-coder").duplicates, 1)
        with self.assertRaises(WalletError):
            cancel_listing(student=self.student, listing_id=listing_id)
        self.buyer_coins()
        with self.assertRaises(WalletError) as closed:
            self.buy(listing_id)
        self.assertEqual(closed.exception.code, "listing_unavailable")

    def test_seller_is_paid_after_their_class_leaves_the_journal(self):
        self.spare(copies=1)
        listing_id = self.listing(price=12)["listing_id"]
        self.group.tower_enabled = False
        self.group.save(update_fields=["tower_enabled"])
        self.buyer_coins()
        self.buy(listing_id, price=12)
        self.assertEqual(Wallet.objects.get(player__student=self.student).niscoin, 12)


@override_settings(TOWER_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class MarketPageTests(MarketFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.create_accounts()

    def setUp(self):
        self.spare("nis-coder", copies=2)
        self.spare("nis-musician", copies=1)
        self.coder_cheap = self.listing(price=15)["listing_id"]
        self.listing(price=40)
        self.listing(price=90, hero_id="nis-musician")

    def test_browse_groups_by_character_with_lowest_price_search_rarity_and_sort(self):
        client = self.account_client(self.other_student)
        page = client.get(reverse("tower:home"), {"tab": "market"})
        rows = [(row["card"]["id"], row["count"], row["lowest"]) for row in page.context["market_rows"]]
        self.assertEqual(rows, [("nis-coder", 2, 15), ("nis-musician", 1, 90)])
        self.assertNotContains(page, self.student.full_name)
        by_price = client.get(reverse("tower:home"), {"tab": "market", "sort": "price_desc"}).context["market_rows"]
        self.assertEqual([row["card"]["id"] for row in by_price], ["nis-musician", "nis-coder"])
        by_quantity = client.get(reverse("tower:home"), {"tab": "market", "sort": "quantity"}).context["market_rows"]
        self.assertEqual(by_quantity[0]["card"]["id"], "nis-coder")
        legendary = client.get(reverse("tower:home"), {"tab": "market", "rarity": "legendary"}).context["market_rows"]
        self.assertEqual([row["card"]["id"] for row in legendary], ["nis-musician"])
        name = HeroDefinition.objects.get(pk="nis-musician").name
        search = client.get(reverse("tower:home"), {"tab": "market", "q": name[:3].lower()}).context["market_rows"]
        self.assertIn("nis-musician", [row["card"]["id"] for row in search])
        empty = client.get(reverse("tower:home"), {"tab": "market", "q": "zzzz-nobody"})
        self.assertEqual(empty.context["market_rows"], [])

    def test_item_page_lists_offers_cheapest_first_and_marks_own_listing(self):
        buyer = self.account_client(self.other_student)
        page = buyer.get(reverse("tower:home"), {"tab": "market", "item": "nis-coder"})
        self.assertEqual([row["listing"].price for row in page.context["market_item"]["offers"]], [15, 40])
        self.assertContains(page, reverse("tower:student_action", args=["market_buy"]))
        seller = self.account_client()
        own = seller.get(reverse("tower:home"), {"tab": "market", "item": "nis-coder"})
        self.assertTrue(all(row["own"] for row in own.context["market_item"]["offers"]))
        self.assertNotContains(own, reverse("tower:student_action", args=["market_buy"]))

    def test_html_buy_list_and_cancel_flow_redirects_back(self):
        self.buyer_coins(100)
        buyer = self.account_client(self.other_student)
        url = reverse("tower:student_action", args=["market_buy"]) + "?item=nis-coder"
        response = buyer.post(url, {"listing_id": self.coder_cheap, "price": "15", "request_id": uuid.uuid4()})
        self.assertRedirects(response, reverse("tower:home") + "?tab=market&item=nis-coder", fetch_redirect_response=False)
        self.assertEqual(Wallet.objects.get(player__student=self.other_student).niscoin, 85)
        again = buyer.post(url, {"listing_id": self.coder_cheap, "price": "15", "request_id": uuid.uuid4()})
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.context["active_tab"], "market")

        seller = self.account_client()
        history = seller.get(reverse("tower:home"), {"tab": "market", "section": "history"})
        self.assertEqual([row["kind"] for row in history.context["market_history"]], ["sold"])
        mine = seller.get(reverse("tower:home"), {"tab": "market", "section": "listings"}).context["market_my_listings"]
        response = seller.post(reverse("tower:student_action", args=["market_cancel"]) + "?section=listings",
                               {"listing_id": mine[0]["listing"].pk})
        self.assertRedirects(response, reverse("tower:home") + "?tab=market&section=listings", fetch_redirect_response=False)
        sell = seller.get(reverse("tower:home"), {"tab": "market", "section": "sell"})
        self.assertEqual({row["card"]["id"]: row["duplicates"] for row in sell.context["market_spares"]}["nis-musician"], 1)
        bad = seller.post(reverse("tower:student_action", args=["market_list"]),
                          {"hero_id": "nis-coder", "price": "1e3", "request_id": uuid.uuid4()})
        self.assertEqual(bad.status_code, 400)

    def test_json_api_csrf_and_access(self):
        self.buyer_coins(100)
        url = reverse("tower:student_action_api", args=["market_buy"])
        body = json.dumps({"listing_id": self.coder_cheap, "price": 15, "request_id": str(uuid.uuid4())})
        self.assertEqual(self.account_client(self.other_student, csrf=True).post(url, body, content_type="application/json").status_code, 403)
        self.assertEqual(self.account_client(self.other_student, collection_access=False).post(url, body, content_type="application/json").status_code, 403)
        self.assertEqual(self.account_client(self.teacher).post(url, body, content_type="application/json").status_code, 403)
        extra = json.dumps({"listing_id": self.coder_cheap, "price": 15, "request_id": str(uuid.uuid4()), "seller": 1})
        self.assertEqual(self.account_client(self.other_student).post(url, extra, content_type="application/json").status_code, 400)
        response = self.account_client(self.other_student).post(url, body, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["hero_id"], "nis-coder")


@override_settings(TOWER_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class PackVersionMigrationTests(MarketFixtures, TestCase):
    def test_v4_publication_is_frozen_and_respects_newer_offers(self):
        apps = MigrationExecutor(connection).loader.project_state().apps
        migrate = importlib.import_module("tower.migrations.0015_duplicates_market_and_shard_retirement").publish_pack
        PackOffer.objects.filter(pk="school").update(version=PackVersion.objects.get(slug="school-v3"), is_active=False)
        with patch("pathlib.Path.read_text", side_effect=AssertionError("Migration must use frozen data")):
            migrate(apps, SimpleNamespace(connection=connection))
            migrate(apps, SimpleNamespace(connection=connection))
        offer = PackOffer.objects.get(pk="school")
        self.assertEqual((offer.version.slug, offer.is_active), ("school-v4", False))
        newer = PackVersion.objects.create(slug="school-v9", config={"future": True})
        PackOffer.objects.filter(pk="school").update(version=newer)
        migrate(apps, SimpleNamespace(connection=connection))
        self.assertEqual(PackOffer.objects.get(pk="school").version_id, newer.pk)


@override_settings(TOWER_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class ShardRetirementMigrationTests(TransactionTestCase):
    serialized_rollback = True
    before = [("tower", "0014_pack_rewards_and_conversion")]
    # Current models carry later columns (0017 pity counters), so check the result at the newest state.
    after = [("tower", "0017_pack_guarantees")]

    def wallet_columns(self):
        with connection.cursor() as cursor:
            return {column.name for column in connection.introspection.get_table_description(cursor, "tower_wallet")}

    def test_shard_balances_are_zeroed_through_the_ledger_and_column_removed(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.before)
        try:
            self.assertIn("universal_shards", self.wallet_columns())
            apps = executor.loader.project_state(self.before).apps
            Student = apps.get_model("core", "Student")
            Teacher = apps.get_model("core", "Teacher")
            ClassGroup = apps.get_model("core", "ClassGroup")
            Player = apps.get_model("tower", "TowerPlayer")
            OldWallet = apps.get_model("tower", "Wallet")
            Operation = apps.get_model("tower", "GameOperation")
            Entry = apps.get_model("tower", "WalletEntry")
            teacher = Teacher.objects.create(full_name="Migration teacher", pin_hash="x")
            group = ClassGroup.objects.create(name="Migration class", owner=teacher)
            balances = {}
            for name, shards in (("Shard holder", 37), ("No shards", 0)):
                student = Student.objects.create(full_name=name, class_group=group, pin_hash="x")
                wallet = OldWallet.objects.create(player=Player.objects.create(student=student), niscoin=5,
                                                  universal_shards=shards)
                balances[student.pk] = shards
                for currency, amount in (("niscoin", 5), ("universal_shards", shards)):
                    if amount:
                        operation = Operation.objects.create(player=wallet.player, actor_scope="test", action="seed",
                                                             request_id=uuid.uuid4(), payload_hash="x")
                        Entry.objects.create(wallet=wallet, operation=operation, currency=currency, delta=amount,
                                             balance_after=amount, reason="seed", source="correction")
            executor = MigrationExecutor(connection)
            executor.migrate(self.after)
            self.assertNotIn("universal_shards", self.wallet_columns())
            retired = WalletEntry.objects.select_related("wallet__player").get(source="shards_retired")
            holder = next(pk for pk, shards in balances.items() if shards)
            self.assertEqual((retired.wallet.player.student_id, retired.delta, retired.balance_after), (holder, -37, 0))
            self.assertEqual(GameOperation.objects.get(action="shards_retired").actor_scope, "system:migration")
            self.assertEqual(sorted(Wallet.objects.values_list("niscoin", flat=True)), [5, 5])
            self.assertTrue(PackVersion.objects.filter(slug="school-v4").exists())
            call_command("reconcile_tower_wallets", stdout=io.StringIO())
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())


@skipUnless(connection.vendor == "postgresql", "Market races require PostgreSQL row locks")
@override_settings(TOWER_ENABLED=True, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class MarketConcurrencyTests(MarketFixtures, TransactionTestCase):
    parallel = wallet_races.WalletConcurrencyTests.parallel

    def setUp(self):
        self.create_accounts()
        call_command("seed_tower_catalog", stdout=io.StringIO())
        self.spare(copies=1)
        self.listing_id = self.listing(price=30)["listing_id"]
        self.buyer_coins(100)

    def test_two_buyers_cannot_buy_the_same_listing(self):
        third = Student.objects.create(full_name="Third student", class_group=self.other_group, pin_hash="unused")
        self.award(teacher=self.other_teacher, student_id=third.pk, class_id=self.other_group.pk, amount=100)
        results = self.parallel(lambda: self.buy(self.listing_id), lambda: self.buy(self.listing_id, student=third))
        self.assertEqual(sorted(kind for kind, _ in results), ["error", "ok"])
        self.assertIn(("error", "listing_unavailable"), results)
        self.assertEqual(sorted(Wallet.objects.values_list("niscoin", flat=True)), [30, 70, 100])
        self.assertEqual(PlayerHero.objects.filter(hero_id="nis-coder", assembled_at__isnull=False).count(), 2)
        call_command("reconcile_tower_wallets", stdout=io.StringIO())

    def test_purchase_and_withdrawal_race_settles_once(self):
        results = self.parallel(lambda: self.buy(self.listing_id),
                                lambda: cancel_listing(student=self.student, listing_id=self.listing_id))
        self.assertEqual(sorted(kind for kind, _ in results), ["error", "ok"])
        listing = MarketListing.objects.get()
        seller_card = PlayerHero.objects.get(player__student=self.student, hero_id="nis-coder")
        seller_coins = Wallet.objects.get(player__student=self.student).niscoin
        buyer_coins = Wallet.objects.get(player__student=self.other_student).niscoin
        if listing.status == "sold":
            self.assertEqual((seller_card.duplicates, seller_coins, buyer_coins), (0, 30, 70))
        else:
            self.assertEqual((listing.status, seller_card.duplicates, seller_coins, buyer_coins), ("cancelled", 1, 0, 100))
        call_command("reconcile_tower_wallets", stdout=io.StringIO())
