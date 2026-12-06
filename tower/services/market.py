"""The student exchange ("Биржа"): complete spare copies traded for niscoins.

A listed copy leaves the seller's spares and is held by the listing until it is
bought or withdrawn. Prices never come from the client without a server check,
and every money movement is a ledger entry. Lock order: Student rows in
ascending id, then the listing row — the same first lock as packs and wallets.
"""
import hashlib
import json
import uuid

from django.db import transaction
from django.utils import timezone

from core.models import Student
from tower.models import (
    MARKET_MAX_PRICE, GameOperation, HeroDefinition, MarketListing, PlayerHero, TowerAuditEvent, Wallet, WalletEntry,
)
from .collection import _debit, _finish, _identifier, _start, receive_copy
from .wallet import WalletError, _locked_wallet, _record_wallet_delta, _request_id

MARKET_MAX_ACTIVE_LISTINGS = 20


def market_price(value):
    if type(value) is not int or not 1 <= value <= MARKET_MAX_PRICE:
        raise WalletError("invalid_price")
    return value


def _listing_id(value):
    if type(value) is not int or value <= 0:
        raise WalletError("invalid_identifier")
    return value


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _lock_students(ids):
    for student_id in sorted(set(ids)):
        Student.objects.select_for_update().filter(pk=student_id).first()


@transaction.atomic
def list_duplicate(*, student, hero_id, price, request_id):
    payload = {"hero_id": _identifier(hero_id), "price": market_price(price)}
    key = _request_id(request_id)
    wallet = _locked_wallet(student.pk)
    identity = {"actor_scope": f"student:{student.pk}", "action": "market_list", "request_id": key}
    existing = GameOperation.objects.filter(**identity).first()
    if existing:
        if existing.payload_hash != _digest(payload):
            raise WalletError("request_conflict", 409)
        return {**existing.result, "replayed": True}
    player = wallet.player
    card = PlayerHero.objects.filter(player=player, hero_id=hero_id, hero__is_active=True,
                                     assembled_at__isnull=False).first()
    if card is None or card.duplicates < 1:
        raise WalletError("no_duplicate", 409)
    if MarketListing.objects.filter(seller=player, status=MarketListing.Status.ACTIVE).count() >= MARKET_MAX_ACTIVE_LISTINGS:
        raise WalletError("listing_limit", 409)
    operation = GameOperation.objects.create(**identity, player=player, payload_hash=_digest(payload))
    card.duplicates -= 1
    card.save(update_fields=["duplicates"])
    listing = MarketListing.objects.create(seller=player, hero_id=hero_id, price=price, listing_operation=operation)
    TowerAuditEvent.objects.create(event_type="market_list", student_id=student.pk,
        metadata={"listing": listing.pk, "hero": hero_id, "price": price})
    operation.result = {"listing_id": listing.pk, "hero_id": hero_id, "price": price, "duplicates": card.duplicates}
    operation.save(update_fields=["result"])
    return {**operation.result, "replayed": False}


@transaction.atomic
def cancel_listing(*, student, listing_id):
    listing_id = _listing_id(listing_id)
    wallet = _locked_wallet(student.pk)
    listing = (MarketListing.objects.select_for_update().select_related("hero")
               .filter(pk=listing_id, seller=wallet.player).first())
    if listing is None:
        raise WalletError("listing_unavailable", 404)
    if listing.status != MarketListing.Status.ACTIVE:
        raise WalletError("listing_unavailable", 409)
    listing.status = MarketListing.Status.CANCELLED
    listing.closed_at = timezone.now()
    listing.save(update_fields=["status", "closed_at"])
    returned = receive_copy(wallet.player, listing.hero)
    TowerAuditEvent.objects.create(event_type="market_cancel", student_id=student.pk,
        metadata={"listing": listing.pk, "hero": listing.hero_id, "price": listing.price})
    return {"listing_id": listing.pk, "hero_id": listing.hero_id, "returned": returned}


@transaction.atomic
def buy_listing(*, student, listing_id, price, request_id):
    payload = {"listing_id": _listing_id(listing_id), "price": market_price(price)}
    seller_student_id = (MarketListing.objects.filter(pk=listing_id)
                         .values_list("seller__student_id", flat=True).first())
    if seller_student_id is None:
        raise WalletError("listing_unavailable", 404)
    _lock_students([student.pk, seller_student_id])
    wallet, key, replay = _start(student, "market_buy", request_id, payload)
    if replay:
        return replay
    listing = MarketListing.objects.select_for_update().select_related("hero", "seller").get(pk=listing_id)
    if listing.seller_id == wallet.player_id:
        raise WalletError("own_listing", 409)
    if listing.status != MarketListing.Status.ACTIVE or not listing.hero.is_active:
        raise WalletError("listing_unavailable", 409)
    if listing.price != price:
        raise WalletError("price_changed", 409)
    hero = listing.hero
    result = _debit(student, key, price, "market_buy", f"Биржа: покупка «{hero.name}»",
                    f"market:{listing.pk}", source=WalletEntry.Source.MARKET_PURCHASE)
    purchase = GameOperation.objects.get(entries__id=result["entry_id"])

    # The seller is credited even if their class has since left the journal.
    seller_wallet = Wallet.objects.select_for_update().get(player=listing.seller)
    sale = GameOperation.objects.create(
        player=listing.seller, actor_scope=f"market:{listing.pk}", action="market_sale",
        request_id=uuid.uuid4(), payload_hash=_digest({"listing": listing.pk, "price": price}),
    )
    credit = _record_wallet_delta(
        wallet=seller_wallet, operation=sale, currency=WalletEntry.Currency.NISCOIN, delta=price,
        reason=f"Биржа: продажа «{hero.name}»", source=WalletEntry.Source.MARKET_SALE,
        student_id=seller_student_id, reference=f"market:{listing.pk}",
    )
    sale.result = {"entry_id": credit.pk, "listing_id": listing.pk, "price": price}
    sale.save(update_fields=["result"])

    listing.status = MarketListing.Status.SOLD
    listing.buyer = wallet.player
    listing.purchase_operation = purchase
    listing.closed_at = timezone.now()
    listing.save(update_fields=["status", "buyer", "purchase_operation", "closed_at"])
    received = receive_copy(wallet.player, hero, operation=purchase)
    return _finish(result, payload, hero_id=hero.pk, received=received, sale_entry_id=credit.pk)


def lowest_prices(hero_ids=None):
    rows = MarketListing.objects.filter(status=MarketListing.Status.ACTIVE)
    if hero_ids is not None:
        rows = rows.filter(hero_id__in=hero_ids)
    result = {}
    for hero_id, price in rows.order_by("hero_id", "price").values_list("hero_id", "price"):
        result.setdefault(hero_id, price)
    return result


def active_hero(hero_id):
    return HeroDefinition.objects.filter(pk=hero_id, is_active=True).first()
