"""Land atlas for the season: chess-board squares, the live map of owners and the hero/building guide.

The geometry (terrain, plots, every structure template) comes from the bundle that
local/tools/terrain_atlas.py writes next to the layout. Everything live is read from the season
engine's projection, the same view the Minecraft plugin draws, so the atlas shows what stands in the
world. Nothing here writes to the season.
"""

import base64
import gzip
import hashlib
import json
from fractions import Fraction
from pathlib import Path
from threading import Lock


from . import conf
from .season import catalog
from .season.engine import Problem
from .season.rules import (BUILDINGS, CAPACITY, LEVEL_COST, LEVEL_PRODUCTIVITY, LEVEL_VALUE, RARITIES,
                             STAT_NAMES, income_numerator)

STATS = {"analysis": "Аналитика", "engineering": "Инженерия", "communication": "Коммуникация",
         "athletics": "Атлетика"}
RARITY_NAMES = {"common": "Обычный", "rare": "Редкий", "epic": "Эпический", "legendary": "Легендарный"}
# Same names as the plugin's Templates.describeType and the season rules.
BUILDING_NAMES = {
    "it_center": "Айти-центр",
    "physics_lab": "Лаборатория физики",
    "sports_hall": "Спортзал",
    "media_studio": "Медиастудия",
    "workshop": "Мастерская",
    "community_center": "Центр проектов",
}
LANDMARKS = {
    "athletics_academy": ("Академия спорта", "Удваивает атлетику всех персонажей владельца."),
    "legendary_vault": ("Хранилище легенд", "Даёт нового легендарного героя при первой покупке. "
                                            "Затем участок освобождается под стройку."),
    "land_exchange": ("Земельная биржа", "Снижает цену покупки земли на 10%. Скидка не действует при покупке штаба."),
    "research_archive": ("Научный архив", "Добавляет 2 очка аналитики всем персонажам владельца."),
    "engineering_hub": ("Инженерный кластер", "Добавляет 2 очка инженерии всем персонажам владельца."),
    "media_tower": ("Башня связи", "Добавляет 2 очка коммуникации всем персонажам владельца."),
    "master_builders_guild": ("Гильдия строителей", "Снижает стоимость строительства и улучшения зданий на 15%."),
    "innovation_center": ("Центр инноваций", "Увеличивает доход всех работающих персонажей на 10%."),
    "training_camp": ("Учебный лагерь", "Добавляет по 1 очку к каждому навыку обычных и редких персонажей."),
    "scout_post": ("Картографический пост", "Открывает оценки земель и штабов за пределами общей границы."),
}
PHASES = {"development": "Развитие", "market": "Рынок", "finished": "Сезон завершён"}


def square(col: int, row: int, rows: int) -> str:
    """Chess-board name of a zero-based cell: column 0 is A, the southern row is 1 (A1 in the south-west)."""
    return f"{chr(65 + col)}{rows - row}"


def labels(layout: dict) -> dict:
    """dBug territory id (T-rr-cc) -> square, for every cell of a layout."""
    rows = layout["grid"]["rows"]
    return {t["id"]: square(t["col"], t["row"], rows) for t in layout["territories"]}


def label(layout: dict, territory_id):
    """The square people read for a dBug id; anything unknown (None, a dash) is returned unchanged."""
    return labels(layout).get(territory_id, territory_id)


# ------------------------------------------------------------------ geometry bundle
_bundle_lock = Lock()
_bundle = {}


def bundle_path() -> Path:
    return conf.atlas_path()


def bundle():
    """(gzip bytes, etag) of the geometry bundle, rebuilt only when the file changes."""
    path = bundle_path()
    stamp = path.stat().st_mtime_ns
    with _bundle_lock:
        if _bundle.get("key") != (str(path), stamp):
            raw = path.read_bytes()
            _bundle.update(key=(str(path), stamp), body=gzip.compress(raw, 6),
                           etag=hashlib.sha256(raw).hexdigest()[:20])
        return _bundle["body"], _bundle["etag"]


def assets_version() -> str:
    """Short hash of the atlas script and style, so a browser never mixes a new page with an old file."""
    digest = hashlib.sha256()
    for name in ("atlas.js", "atlas.css"):
        digest.update((Path(__file__).parent / "static" / "minecraft_bridge" / name).read_bytes())
    return digest.hexdigest()[:12]


# ------------------------------------------------------------------ heroes and buildings
def _skins() -> dict:
    """catalogue id and hero name -> skin PNG data URL from assets/minecraft/skins."""
    root = conf.skins_dir()
    try:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    found = {}
    for entry in manifest:
        file = root / "classic" / entry["file"]
        try:
            data = file.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
            continue
        url = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
        skin = {"url": url, "slim": entry.get("model") == "slim", "subject": entry.get("subject", "")}
        found[Path(entry["file"]).stem] = skin
        found["name:" + entry["name"].casefold()] = skin
    return found


def _rate(building: str, level: int, stats, rarity: str) -> float:
    value = Fraction(income_numerator(building, level, tuple(stats), set(), rarity), 200 * 100 * 100)
    return round(float(value), 3)


def guide(engine) -> dict:
    """Heroes with their skills, buildings with their weights, and each hero's daily income everywhere."""
    skins = _skins()
    heroes = []
    for hero_id, (name, rarity, stats) in sorted(
            engine.characters.items(), key=lambda item: (list(RARITIES).index(item[1][1]), item[1][0])):
        skin = skins.get(hero_id) or skins.get("name:" + name.casefold())
        income = {b: [_rate(b, level, stats, rarity) for level in range(1, 5)] for b in BUILDINGS}
        best = max(BUILDINGS, key=lambda b: (income[b][0], -list(BUILDINGS).index(b)))
        heroes.append({
            "id": hero_id, "name": name, "rarity": rarity, "rarityName": RARITY_NAMES.get(rarity, rarity),
            "stats": list(stats), "budget": RARITIES[rarity][0], "cap": RARITIES[rarity][1],
            "subject": skin["subject"] if skin else "", "skin": skin["url"] if skin else None,
            "slim": bool(skin and skin["slim"]), "income": income, "best": best,
        })
    buildings = [{"type": b, "name": BUILDING_NAMES.get(b, b), "weights": list(weights)}
                 for b, weights in BUILDINGS.items()]
    levels = [{"level": n, "cost": LEVEL_COST[n], "places": CAPACITY[n], "productivity": LEVEL_PRODUCTIVITY[n],
               "value": LEVEL_VALUE[n]} for n in range(1, 5)]
    return {"stats": [{"id": s, "name": STATS[s]} for s in STAT_NAMES], "heroes": heroes,
            "buildings": buildings, "levels": levels,
            "landmarks": [{"id": k, "name": n, "note": note} for k, (n, note) in LANDMARKS.items()],
            "rarities": [{"id": r, "name": RARITY_NAMES[r], "budget": b, "cap": c} for r, (b, c) in RARITIES.items()]}


# ------------------------------------------------------------------ live season
def state(engine, viewer: str | None, since: int | None = None) -> dict:
    """Owners, buildings and workers of every square, as the plugin sees them.

    With since equal to the current revision only the revision and phase are returned.
    """
    with engine.lock:
        result = {"viewer": viewer, "season": bool(engine.season_id),
                  "phase": {"mode": "draft", "name": "Сезон не запущен", "next": None}}
        if not engine.season_id:
            result.update(revision=0, territories={}, players=[], npcs={}, mine=[])
            return result
        phase = engine.phase(engine.now())
        result["phase"] = {"mode": phase["mode"], "name": PHASES.get(phase["mode"], phase["mode"]),
                           "next": phase.get("nextTransitionAt")}
        revision = engine._revision()
        result["revision"] = revision
        if since is not None and since == revision:
            result["unchanged"] = True
            return result
        try:
            view = engine.projection(engine.season_id)
        except Problem:
            result.update(revision=0, territories={}, players=[], npcs={}, mine=[])
            return result
    names = labels(engine.layout)
    territories, holders = {}, {}
    for t in view["territories"]:
        owner = t.get("owner")
        entry = {"kind": t["kind"]}
        if owner:
            entry["owner"] = owner["participantId"]
            holder = holders.setdefault(owner["participantId"], {
                "id": owner["participantId"], "name": owner["displayName"], "flag": owner["flagId"],
                "count": 0, "hq": None, "buildings": 0})
            holder["count"] += 1
            if t["kind"] == "hq":
                holder["hq"] = names.get(t["id"], t["id"])
        if t.get("building"):
            entry["building"] = {"type": t["building"]["type"], "level": t["building"]["level"],
                                 "name": BUILDING_NAMES.get(t["building"]["type"], t["building"]["type"])}
            if owner:
                holders[owner["participantId"]]["buildings"] += 1
        if t.get("landmarkId"):
            entry["landmark"] = t["landmarkId"]
        territories[t["id"]] = entry
    for row in view.get("leaderboard", []):
        if row["participantId"] in holders:
            holders[row["participantId"]]["rank"] = row["rank"]
    npcs = {}
    for npc in view.get("npcs", []):
        npcs.setdefault(npc["territoryId"], []).append({
            "name": npc["displayName"], "hero": npc["modelKey"].removeprefix("npc:"),
            "owner": npc["participantId"], "working": npc["state"] == "working"})
    mine = sorted({n["hero"] for group in npcs.values() for n in group if n["owner"] == viewer}) if viewer else []
    players = sorted(holders.values(), key=lambda h: (-h["count"], h["name"]))
    result.update(revision=view["revision"], territories=territories, players=players, npcs=npcs, mine=mine)
    return result


def viewer_for_student(student_pk) -> str:
    return catalog.participant_id(f"stu-{student_pk}")
