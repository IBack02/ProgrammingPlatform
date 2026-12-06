"""Read side of the student exchange, modelled on a Steam-style community market:
one row per character with its lowest ask and number of offers, searchable and
sortable; an item page lists every offer cheapest first with recent sales."""
from datetime import timedelta
from statistics import median
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Count, Min, Q
from django.utils import timezone

from .models import MARKET_MAX_PRICE, MarketListing, PlayerHero
from .services.market import MARKET_MAX_ACTIVE_LISTINGS

SECTIONS = ("browse", "sell", "listings", "history")
SORTS = ("price_asc", "price_desc", "quantity", "name")
LISTINGS_PER_PAGE = 20


def _url(**params):
    return "?" + urlencode({"tab": "market", **{key: value for key, value in params.items() if value not in (None, "")}})


def _matches(card, query):
    if not query:
        return True
    query = query.casefold()
    return query in card["name"].casefold() or query in card["role"].casefold()


def market_context(request, *, player, wallet, cards):
    """``cards`` is the journal's per-player card list (catalogue + progress)."""
    by_id = {card["id"]: card for card in cards}
    section = request.GET.get("section", "browse")
    section = section if section in SECTIONS else "browse"
    query = " ".join(request.GET.get("q", "").split())[:60]
    rarity = request.GET.get("rarity", "all")
    rarity = rarity if rarity in {card["rarity"] for card in cards} else "all"
    sort = request.GET.get("sort", "price_asc")
    sort = sort if sort in SORTS else "price_asc"
    active = MarketListing.objects.filter(status=MarketListing.Status.ACTIVE, hero__is_active=True)

    book = {row["hero_id"]: row for row in active.values("hero_id").annotate(count=Count("id"), lowest=Min("price"))}
    week_ago = timezone.now() - timedelta(days=7)
    sold_week = dict(MarketListing.objects.filter(status=MarketListing.Status.SOLD, closed_at__gte=week_ago)
                     .values("hero_id").annotate(count=Count("id")).values_list("hero_id", "count"))
    rows = []
    for hero_id, summary in book.items():
        card = by_id.get(hero_id)
        if not card or not _matches(card, query) or (rarity != "all" and card["rarity"] != rarity):
            continue
        rows.append({"card": card, "count": summary["count"], "lowest": summary["lowest"],
                     "sold_week": sold_week.get(hero_id, 0), "url": _url(item=hero_id)})
    order = {
        "price_asc": lambda row: (row["lowest"], row["card"]["name"]),
        "price_desc": lambda row: (-row["lowest"], row["card"]["name"]),
        "quantity": lambda row: (-row["count"], row["lowest"], row["card"]["name"]),
        "name": lambda row: row["card"]["name"].casefold(),
    }
    rows.sort(key=order[sort])

    context = {
        "market_section": section, "market_query": query, "market_rarity": rarity, "market_sort": sort,
        "market_rows": rows, "market_total_offers": sum(row["count"] for row in book.values()),
        "market_max_price": MARKET_MAX_PRICE, "market_max_listings": MARKET_MAX_ACTIVE_LISTINGS,
        "market_item": None,
        "market_sort_urls": {key: _url(q=query, rarity="" if rarity == "all" else rarity, sort=key) for key in SORTS},
        "market_sort_options": [{"id": key, "selected": key == sort} for key in SORTS],
    }

    item_id = request.GET.get("item")
    card = by_id.get(item_id) if item_id else None
    if card:
        offers = active.filter(hero_id=card["id"]).order_by("price", "id")
        page = Paginator(offers, LISTINGS_PER_PAGE).get_page(request.GET.get("page"))
        sales = list(MarketListing.objects.filter(hero_id=card["id"], status=MarketListing.Status.SOLD)
                     .order_by("-closed_at", "-id")[:20])
        context["market_item"] = {
            "card": card, "display_card": {**card, "state": ""}, "page": page,
            "offers": [{"listing": row, "own": row.seller_id == player.pk,
                        "affordable": wallet.niscoin >= row.price} for row in page],
            "count": book.get(card["id"], {}).get("count", 0),
            "lowest": book.get(card["id"], {}).get("lowest"),
            "sales": sales[:10],
            "median": round(median([row.price for row in sales])) if sales else None,
            "sold_week": sold_week.get(card["id"], 0),
            "prev_url": _url(item=card["id"], page=page.previous_page_number()) if page.has_previous() else "",
            "next_url": _url(item=card["id"], page=page.next_page_number()) if page.has_next() else "",
            "self_url": _url(item=card["id"], page=page.number if page.number > 1 else None),
        }

    lowest = {hero_id: summary["lowest"] for hero_id, summary in book.items()}
    spares = PlayerHero.objects.filter(player=player, assembled_at__isnull=False, hero__is_active=True).filter(
        Q(duplicates__gt=0) | Q(duplicate_fragments__gt=0)).order_by("hero__name")
    context["market_spares"] = [{"card": by_id[row.hero_id], "duplicates": row.duplicates,
                                 "progress": row.duplicate_fragments, "required": by_id[row.hero_id]["required"],
                                 "lowest": lowest.get(row.hero_id)}
                                for row in spares if row.hero_id in by_id]
    mine = list(MarketListing.objects.filter(seller=player, status=MarketListing.Status.ACTIVE).order_by("-id"))
    context["market_my_listings"] = [{"listing": row, "card": by_id.get(row.hero_id),
                                      "lowest": lowest.get(row.hero_id)} for row in mine]
    context["market_listing_slots_left"] = max(0, MARKET_MAX_ACTIVE_LISTINGS - len(mine))
    history = (MarketListing.objects.filter(Q(seller=player) | Q(buyer=player))
               .exclude(status=MarketListing.Status.ACTIVE).order_by("-closed_at", "-id")[:30])
    context["market_history"] = [{"listing": row, "card": by_id.get(row.hero_id),
                                  "kind": "bought" if row.buyer_id == player.pk else row.status}
                                 for row in history]
    context["market_return"] = urlencode({key: value for key, value in {
        "section": section, "item": card["id"] if card else "",
        "page": request.GET.get("page", "") if card else "",
    }.items() if value})
    return context
