"""Pack prices, random draws and collection fulfilment stay on the server."""
import secrets

from django.db import transaction
from django.utils import timezone

from tower.models import (
    CosmeticDefinition, GameOperation, HeroDefinition, PackOffer, PackOpening,
    PlayerCosmetic, PlayerHero, WalletEntry,
)
from .wallet import WalletError, _locked_wallet, _perform, _request_id
from .character_sets import grant_character_set


SHAPES = ("square", "diamond", "triangle", "pentagon", "hexagon")
COLORS = ("#3b82f6", "#ef4444", "#f59e0b", "#10b981", "#8b5cf6", "#ec4899", "#06b6d4", "#64748b")
ACCESSORY_SLOTS = ("head", "glasses", "mustache")


def _identifier(value):
    if not isinstance(value, str) or not value or len(value) > 50:
        raise WalletError("invalid_identifier")
    return value


def _start(student, action, request_id, payload):
    key = _request_id(request_id)
    wallet = _locked_wallet(student.pk)
    operation = GameOperation.objects.filter(actor_scope=f"student:{student.pk}", action=action, request_id=key).first()
    if operation:
        if operation.result.get("input") != payload:
            raise WalletError("request_conflict", 409)
        return wallet, key, {**operation.result, "replayed": True}
    return wallet, key, None


def _finish(result, payload, **extra):
    operation = GameOperation.objects.get(entries__id=result["entry_id"])
    operation.result = {**result, "input": payload, **extra}
    operation.save(update_fields=["result"])
    return operation.result


def _debit(student, key, amount, action, reason, reference, source=WalletEntry.Source.PURCHASE):
    return _perform(student_id=student.pk, currency=WalletEntry.Currency.NISCOIN, delta=-amount, reason=reason,
        request_id=key, action=action, actor_scope=f"student:{student.pk}", source=source, reference=reference)


def _draw(config, guaranteed=False):
    # PostgreSQL JSONB does not preserve object key order.
    weights = [(rarity, config["weights"][rarity]) for rarity in ("common", "rare", "epic", "legendary")
               if not guaranteed or rarity != "common"]
    ticket = secrets.randbelow(sum(weight for _, weight in weights))
    for rarity, weight in weights:
        if ticket < weight:
            return secrets.choice(config["heroes"][rarity]), rarity
        ticket -= weight
    raise WalletError("catalog_unavailable", 409)


def _add_spare_fragments(row, quantity, required):
    """Fragments past the first copy build complete spare copies (duplicates)."""
    progress = row.duplicate_fragments + quantity
    completed = progress // required
    row.duplicates += completed
    row.duplicate_fragments = progress % required
    return completed


def _grant(player, hero, quantity, operation=None):
    row, _ = PlayerHero.objects.get_or_create(player=player, hero=hero)
    added = min(quantity, max(0, hero.required_fragments - row.fragments))
    row.fragments += added
    completed = row.fragments >= hero.required_fragments and row.assembled_at is None
    if completed:
        row.assembled_at = timezone.now()
    spare = quantity - added
    duplicates_completed = _add_spare_fragments(row, spare, hero.required_fragments) if spare else 0
    row.save(update_fields=["fragments", "assembled_at", "duplicate_fragments", "duplicates"])
    result = {"hero_id": hero.pk, "quantity": quantity, "added": added, "to_duplicate": spare,
              "fragments": row.fragments, "required": hero.required_fragments, "completed": completed,
              "duplicate_fragments": row.duplicate_fragments, "duplicates": row.duplicates,
              "duplicates_completed": duplicates_completed}
    if row.assembled_at:
        result["character_set"] = grant_character_set(player=player, hero=hero, operation=operation)
    return result


def receive_copy(player, hero, operation=None):
    """Add one complete copy: it assembles the card, or becomes a tradeable spare."""
    row, _ = PlayerHero.objects.get_or_create(player=player, hero=hero)
    result = {"hero_id": hero.pk}
    if row.assembled_at is None:
        partial = row.fragments
        row.fragments = hero.required_fragments
        row.assembled_at = timezone.now()
        # Fragments already gathered toward the first copy are kept toward a spare.
        result["duplicates_completed"] = _add_spare_fragments(row, partial, hero.required_fragments) if partial else 0
        row.save(update_fields=["fragments", "assembled_at", "duplicate_fragments", "duplicates"])
        result.update(added_to="collection",
                      character_set=grant_character_set(player=player, hero=hero, operation=operation))
    else:
        row.duplicates += 1
        row.save(update_fields=["duplicates"])
        result.update(added_to="duplicates", duplicates_completed=0)
    result.update(duplicates=row.duplicates, duplicate_fragments=row.duplicate_fragments)
    return result


def legendary_chance(config, position):
    """Basis points per pack, independent of rare-slot protection and its outcome."""
    cycle = config.get("legendary_cycle_bps")
    if not cycle:
        return None
    if config.get("legendary_pity_after"):
        # school-v5: the chance climbs to its top step and stays there until a legendary drops.
        return cycle[min(position, len(cycle) - 1)]
    return cycle[position % len(cycle)]


def _legendary_slot(config, chance):
    if chance is not None and secrets.randbelow(10000) >= 10000 - chance:
        return secrets.randbelow(config["slots"])
    return None


def _guarantees(config, player):
    """Which pity guarantees fall on this pack: the Nth pack in a row without that rarity."""
    epic_after, legendary_after = config.get("epic_pity_after"), config.get("legendary_pity_after")
    return (bool(epic_after) and player.epic_pity + 1 >= epic_after,
            bool(legendary_after) and player.legendary_pity + 1 >= legendary_after)


def _plan(config, chance, epic_guaranteed, legendary_guaranteed):
    """Slots fixed before the ordinary draws: guaranteed legendary last, guaranteed epic in the last free slot."""
    plan = [None] * config["slots"]
    if legendary_guaranteed:
        plan[-1] = "legendary"
    else:
        slot = _legendary_slot(config, chance)
        if slot is not None:
            plan[slot] = "legendary"
    free = [index for index, kind in enumerate(plan) if kind is None]
    if epic_guaranteed and free:
        plan[free[-1]] = "epic"
    return plan


def _counter(value):
    return min(value, 32767)


@transaction.atomic
def open_pack(*, student, offer, version, request_id):
    payload = {"offer": _identifier(offer), "version": _identifier(version)}
    wallet, key, replay = _start(student, "pack_open", request_id, payload)
    if replay:
        return replay
    listing = PackOffer.objects.select_related("version").filter(pk=offer, is_active=True).first()
    if not listing:
        raise WalletError("catalog_unavailable", 409)
    if listing.version.slug != version:
        raise WalletError("catalog_changed", 409)
    config = listing.version.config
    price = config["price"]
    if type(price) is not int or price <= 0:
        raise WalletError("catalog_unavailable", 409)
    result = _debit(student, key, price, "pack_open", "Коллекционный пак NIS", f"pack:{version}")
    operation = GameOperation.objects.get(entries__id=result["entry_id"])
    player = wallet.player
    before = player.pack_misses
    guaranteed = before >= config["pity_after"]
    cycle_before = player.pack_cycle_position
    epic_before, legendary_before = player.epic_pity, player.legendary_pity
    epic_guaranteed, legendary_guaranteed = _guarantees(config, player)
    chance = legendary_chance(config, cycle_before)
    plan = _plan(config, chance, epic_guaranteed, legendary_guaranteed)
    drops, rare_found = [], False
    for index, kind in enumerate(plan):
        if kind:
            slug, rarity = secrets.choice(config["heroes"][kind]), kind
        else:
            slug, rarity = _draw(config, guaranteed and index == 0)
        hero = HeroDefinition.objects.get(pk=slug)
        quantity = config.get("legendary_fragments", config["fragments_per_slot"]) if rarity == "legendary" else config["fragments_per_slot"]
        drop = _grant(player, hero, quantity, operation=operation)
        drop["rarity"] = rarity
        if (kind == "epic" and epic_guaranteed) or (kind == "legendary" and legendary_guaranteed):
            drop["guaranteed"] = kind
        drops.append(drop)
        rare_found = rare_found or rarity != "common"
    rarities = {drop["rarity"] for drop in drops}
    player.pack_misses = 0 if rare_found else before + 1
    player.epic_pity = 0 if "epic" in rarities else _counter(epic_before + 1)
    player.legendary_pity = 0 if "legendary" in rarities else _counter(legendary_before + 1)
    if chance is not None:
        cycle = len(config["legendary_cycle_bps"])
        if config.get("legendary_pity_after"):
            player.pack_cycle_position = 0 if "legendary" in rarities else min(cycle_before + 1, cycle - 1)
        else:
            player.pack_cycle_position = (cycle_before + 1) % cycle
    player.save(update_fields=["pack_misses", "pack_cycle_position", "epic_pity", "legendary_pity"])
    opening = PackOpening.objects.create(player=player, operation_id=operation.pk,
        version=listing.version, cost=price, drops=drops, pity_before=before, pity_after=player.pack_misses)
    return _finish(result, payload, opening_id=opening.pk, drops=drops, pity=player.pack_misses,
        guaranteed=guaranteed, legendary_chance_bps=chance, cycle_before=cycle_before,
        cycle_after=player.pack_cycle_position,
        epic_guaranteed=epic_guaranteed, legendary_guaranteed=legendary_guaranteed,
        epic_pity_before=epic_before, epic_pity_after=player.epic_pity,
        legendary_pity_before=legendary_before, legendary_pity_after=player.legendary_pity)


def exchange_fragments(*, student, hero_id, quantity, request_id):
    """Reject legacy callers without changing balances or historical receipts."""
    raise WalletError("fragment_exchange_disabled", 403)


@transaction.atomic
def buy_cosmetic(*, student, cosmetic_id, request_id):
    payload = {"cosmetic_id": _identifier(cosmetic_id)}
    wallet, key, replay = _start(student, "cosmetic_purchase", request_id, payload)
    if replay:
        return replay
    item = CosmeticDefinition.objects.filter(pk=cosmetic_id, is_active=True, acquisition="purchase").first()
    if not item:
        raise WalletError("catalog_unavailable", 409)
    if PlayerCosmetic.objects.filter(player=wallet.player, cosmetic=item).exists():
        raise WalletError("already_owned", 409)
    result = _debit(student, key, item.price, "cosmetic_purchase", f"Оформление: {item.labels.get('ru', item.pk)}", f"cosmetic:{item.pk}")
    PlayerCosmetic.objects.create(player=wallet.player, cosmetic=item, operation_id=GameOperation.objects.get(entries__id=result["entry_id"]).pk)
    return _finish(result, payload, cosmetic_id=item.pk)


@transaction.atomic
def save_avatar(*, student, shape, color, accessories, theme):
    wallet = _locked_wallet(student.pk)
    if shape not in SHAPES or color not in COLORS or not isinstance(accessories, dict) or set(accessories) != set(ACCESSORY_SLOTS):
        raise WalletError("invalid_avatar")
    selected = {key: value for key, value in accessories.items() if value}
    if any(not isinstance(value, str) for value in selected.values()) or not isinstance(theme, str):
        raise WalletError("invalid_avatar")
    if theme != "midnight":
        selected["theme"] = theme
    owned = {row.cosmetic_id: row.cosmetic for row in PlayerCosmetic.objects.filter(
        player=wallet.player, cosmetic__acquisition="purchase").select_related("cosmetic")}
    if any(slug not in owned or owned[slug].slot != slot for slot, slug in selected.items()):
        raise WalletError("item_not_owned", 403)
    player = wallet.player
    player.avatar_shape, player.avatar_color = shape, color
    player.avatar_accessories = {slot: slug for slot, slug in selected.items() if slot != "theme"}
    player.profile_theme = theme
    player.save(update_fields=["avatar_shape", "avatar_color", "avatar_accessories", "profile_theme"])
    return player


@transaction.atomic
def set_favorite(*, student, hero_id, favorite):
    wallet = _locked_wallet(student.pk)
    if type(favorite) is not bool:
        raise WalletError("invalid_payload")
    row = PlayerHero.objects.filter(player=wallet.player, hero_id=hero_id, assembled_at__isnull=False).first()
    if not row:
        raise WalletError("not_collected", 409)
    if favorite and not row.is_favorite and PlayerHero.objects.filter(player=wallet.player, is_favorite=True).count() >= 3:
        raise WalletError("favorite_limit", 409)
    row.is_favorite = favorite
    row.save(update_fields=["is_favorite"])
