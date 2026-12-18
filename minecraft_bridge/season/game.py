import json
from contextlib import closing, contextmanager
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from secrets import choice

from .rules import (
    ACCRUAL_DENOMINATOR,
    BASE_LAND,
    BUILDINGS,
    CAPACITY,
    LANDMARK_VALUE,
    LEVEL_COST,
    LEVEL_VALUE,
    START_BALANCE,
    TRADE_VALUE,
    Season,
    ceil_percent,
    epoch,
    income_numerator,
    validate_character,
)
from .store import SqliteStore

SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS player (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    seat INTEGER NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE','SPECTATOR')),
    wallet INTEGER NOT NULL CHECK (wallet >= 0),
    remainder INTEGER NOT NULL DEFAULT 0,
    shield_until INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_join (
    sequence INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    activate_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS territory (
    id TEXT PRIMARY KEY,
    reserve INTEGER UNIQUE,
    owner TEXT REFERENCES player(id),
    is_hq INTEGER NOT NULL DEFAULT 0,
    landmark TEXT UNIQUE,
    building TEXT,
    level INTEGER NOT NULL DEFAULT 0,
    purchases INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS border (
    territory TEXT REFERENCES territory(id),
    neighbor TEXT REFERENCES territory(id),
    PRIMARY KEY (territory, neighbor)
);
CREATE TABLE IF NOT EXISTS character (
    id TEXT NOT NULL,
    player TEXT NOT NULL REFERENCES player(id),
    rarity TEXT NOT NULL,
    stats TEXT NOT NULL,
    work_site TEXT REFERENCES territory(id),
    PRIMARY KEY (id, player)
);
CREATE TABLE IF NOT EXISTS receipt (
    scope TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    request TEXT NOT NULL,
    response TEXT NOT NULL,
    PRIMARY KEY (scope, operation_id)
);
CREATE TABLE IF NOT EXISTS wallet_log (
    sequence INTEGER PRIMARY KEY,
    player TEXT NOT NULL REFERENCES player(id),
    at INTEGER NOT NULL,
    delta INTEGER NOT NULL,
    reason TEXT NOT NULL
);
"""

LEGENDARY_CATALOGUE = {
    "demo-legend-analysis": (10, 7, 4, 1),
    "demo-legend-athletics": (4, 2, 6, 10),
}
VAULT_FALLBACK = ("demo-legend-vault", (7, 5, 5, 5))


class RuleError(Exception):
    pass


def compact(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class Game:
    """Local SQLite reference implementation with synthetic players and explicit time."""

    def __init__(self, db_path, layout_path: Path, season: Season, *,
                 vault_catalogue=None, vault_fallback=VAULT_FALLBACK):
        # A path keeps the historical SQLite file; the portal passes a store (SQLite or Postgres).
        self.store = db_path if hasattr(db_path, "connect") else SqliteStore(db_path)
        self.db_path = getattr(self.store, "path", None)
        self.season = season
        self.vault_catalogue = LEGENDARY_CATALOGUE if vault_catalogue is None else vault_catalogue
        self.vault_fallback = vault_fallback
        layout = json.loads(layout_path.read_text(encoding="utf-8-sig"))
        self.flags = {seat["number"]: seat["flagId"] for seat in layout["reserveSites"]}
        config = compact({
            "engine": 2,
            "layout": sha256(compact(layout).encode()).hexdigest(),
            "start": epoch(season.start),
            "windows": list(season.windows()),
        })
        self.store.ensure(SCHEMA)
        with self._transaction() as db:
            existing = db.execute("SELECT value FROM metadata WHERE key = 'config'").fetchone()
            if existing:
                if existing["value"] != config:
                    raise ValueError("This database belongs to a different season or map.")
                return
            seats = {seat["territoryId"]: seat["number"] for seat in layout["reserveSites"]}
            db.executemany(
                "INSERT INTO territory (id, reserve, landmark) VALUES (?, ?, ?)",
                [(land["id"], seats.get(land["id"]), land.get("landmarkId"))
                 for land in layout["territories"]],
            )
            db.executemany(
                "INSERT INTO border VALUES (?, ?)",
                [(land["id"], neighbor) for land in layout["territories"]
                 for neighbor in land["neighbors"]],
            )
            db.execute("INSERT INTO metadata VALUES ('config', ?)", (config,))
            db.execute("INSERT INTO metadata VALUES ('settled', ?)", (str(epoch(season.start)),))

    def _connect(self):
        return self.store.connect(foreign_keys=True)

    @contextmanager
    def _transaction(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _run(self, scope, operation_id, request, moment, execute):
        at = epoch(moment)
        if not operation_id:
            raise ValueError("An operation ID is required.")
        encoded = compact(request)
        with self._transaction() as db:
            receipt = db.execute(
                "SELECT request, response FROM receipt WHERE scope=? AND operation_id=?",
                (scope, operation_id),
            ).fetchone()
            if receipt:
                if receipt["request"] != encoded:
                    raise RuleError("IDEMPOTENCY_CONFLICT")
                return json.loads(receipt["response"])
            self._settle(db, at)
            result = execute(db, at)
            db.execute(
                "INSERT INTO receipt VALUES (?, ?, ?, ?)",
                (scope, operation_id, encoded, compact(result)),
            )
            return result

    def _settle(self, db, at):
        previous = int(db.execute(
            "SELECT value FROM metadata WHERE key='settled'"
        ).fetchone()["value"])
        if at < epoch(self.season.start) and previous == epoch(self.season.start):
            return
        capped = min(at, self.season.finish)
        if capped < previous:
            raise RuleError("TIME_REVERSED")
        if capped == previous:
            return
        for player in db.execute("SELECT id, remainder FROM player WHERE status='ACTIVE'"):
            player_id = player["id"]
            landmarks = self._landmarks(db, player_id)
            jobs = db.execute(
                "SELECT t.building, t.level, c.stats, c.rarity FROM character c "
                "JOIN territory t ON c.work_site=t.id WHERE c.player=? AND t.owner=?",
                (player_id, player_id),
            )
            total_rate = sum(
                income_numerator(
                    job["building"], job["level"], tuple(json.loads(job["stats"])),
                    landmarks, job["rarity"],
                )
                for job in jobs
            )
            units, remainder = divmod(
                player["remainder"] + total_rate * (capped - previous), ACCRUAL_DENOMINATOR
            )
            db.execute("UPDATE player SET remainder=? WHERE id=?", (remainder, player_id))
            if units:
                self._move_wallet(db, player_id, units, capped, "income")
        db.execute("UPDATE metadata SET value=? WHERE key='settled'", (str(capped),))
        pending = db.execute(
            "SELECT * FROM pending_join WHERE activate_at <= ? ORDER BY activate_at, sequence",
            (capped,),
        ).fetchall()
        for request in pending:
            self._activate(db, request["id"], request["display_name"], request["activate_at"])
            db.execute("DELETE FROM pending_join WHERE id=?", (request["id"],))

    @staticmethod
    def _landmarks(db, player_id) -> set[str]:
        return {row["landmark"] for row in db.execute(
            "SELECT landmark FROM territory WHERE owner=? AND landmark IS NOT NULL", (player_id,)
        )}

    @staticmethod
    def _move_wallet(db, player_id, delta, at, reason):
        changed = db.execute(
            "UPDATE player SET wallet=wallet+? WHERE id=? AND wallet+? >= 0",
            (delta, player_id, delta),
        )
        if not changed.rowcount:
            raise RuleError("INSUFFICIENT_FUNDS")
        db.execute(
            "INSERT INTO wallet_log (player, at, delta, reason) VALUES (?, ?, ?, ?)",
            (player_id, at, delta, reason),
        )

    @staticmethod
    def _player(db, player_id, active=True):
        player = db.execute("SELECT * FROM player WHERE id=?", (player_id,)).fetchone()
        if not player or (active and player["status"] != "ACTIVE"):
            raise RuleError("PLAYER_INACTIVE")
        return player

    @staticmethod
    def _territory(db, territory_id):
        territory = db.execute("SELECT * FROM territory WHERE id=?", (territory_id,)).fetchone()
        if not territory:
            raise RuleError("UNKNOWN_TERRITORY")
        return territory

    def _require_phase(self, at, expected):
        if self.season.phase(at) != expected:
            raise RuleError("WRONG_PHASE")

    def join(self, operation_id, player_id, display_name, moment):
        def run(db, at):
            phase = self.season.phase(at)
            if phase not in {"DEVELOPMENT", "MARKET"}:
                raise RuleError("WRONG_PHASE")
            if db.execute(
                "SELECT id FROM player WHERE id=? UNION ALL SELECT id FROM pending_join WHERE id=?",
                (player_id, player_id),
            ).fetchone():
                raise RuleError("ALREADY_ENROLLED")
            available = db.execute(
                "SELECT (SELECT COUNT(*) FROM territory WHERE reserve IS NOT NULL AND owner IS NULL) "
                "- (SELECT COUNT(*) FROM pending_join)"
            ).fetchone()[0]
            if available <= 0:
                raise RuleError("NO_FREE_RESERVES")
            if phase == "MARKET":
                resumes = self._market_close(at)
                if resumes == self.season.finish:
                    raise RuleError("WRONG_PHASE")
                db.execute(
                    "INSERT INTO pending_join (id,display_name,activate_at) VALUES (?,?,?)",
                    (player_id, display_name, resumes),
                )
                return {"player": player_id, "status": "QUEUED", "activateAt": resumes}
            return self._activate(db, player_id, display_name, at)
        return self._run(
            "enrolment", operation_id, ["enrol", player_id, display_name], moment, run
        )

    def _activate(self, db, player_id, display_name, at):
        reserve = db.execute(
            "SELECT id, reserve FROM territory WHERE reserve IS NOT NULL AND owner IS NULL "
            "ORDER BY reserve LIMIT 1"
        ).fetchone()
        if not reserve:
            raise RuleError("NO_FREE_RESERVES")
        seat = reserve["reserve"]
        db.execute(
            "INSERT INTO player (id,display_name,seat,status,wallet,shield_until) "
            "VALUES (?,?,?,'ACTIVE',0,?)",
            (player_id, display_name, seat, self.season.shield_until(at)),
        )
        db.execute(
            "UPDATE territory SET owner=?, is_hq=1, version=version+1 WHERE id=?",
            (player_id, reserve["id"]),
        )
        self._move_wallet(db, player_id, START_BALANCE, at, "enrolment")
        return {"player": player_id, "hq": reserve["id"], "flag": self.flags[seat]}

    def grant_character(self, event_id, player_id, character_id, rarity, stats, moment):
        validate_character(rarity, tuple(stats))

        def run(db, at):
            if self.season.phase(at) not in {"DEVELOPMENT", "MARKET"}:
                raise RuleError("WRONG_PHASE")
            self._player(db, player_id, active=False)
            inserted = db.execute(
                "INSERT INTO character (id,player,rarity,stats) VALUES (?,?,?,?) "
                "ON CONFLICT (id,player) DO NOTHING",
                (character_id, player_id, rarity, compact(stats)),
            )
            return {"character": character_id, "added": bool(inserted.rowcount)}
        return self._run(
            "collection", event_id, ["grant", player_id, character_id, rarity, list(stats)], moment, run
        )

    def change_building(self, operation_id, player_id, territory_id, action, moment, building=None):
        def run(db, at):
            self._require_phase(at, "DEVELOPMENT")
            self._player(db, player_id)
            territory = self._territory(db, territory_id)
            if territory["owner"] != player_id or territory["landmark"]:
                raise RuleError("SITE_NOT_EDITABLE")
            current = territory["building"]
            level = territory["level"]
            if action == "build" and current is None and building in BUILDINGS:
                new_building, new_level = building, 1
            elif action == "upgrade" and 1 <= level < 4:
                new_building, new_level = current, level + 1
            elif action == "demolish" and level:
                new_building, new_level = None, 0
                db.execute("UPDATE character SET work_site=NULL WHERE work_site=?", (territory_id,))
            else:
                raise RuleError("INVALID_BUILDING_CHANGE")
            cost = LEVEL_COST[new_level]
            if "master_builders_guild" in self._landmarks(db, player_id):
                cost = ceil_percent(cost, 85)
            if cost:
                self._move_wallet(db, player_id, -cost, at, action)
            db.execute(
                "UPDATE territory SET building=?, level=?, version=version+1 WHERE id=?",
                (new_building, new_level, territory_id),
            )
            return {"building": new_building, "level": new_level, "cost": cost}
        return self._run(
            f"player/{player_id}", operation_id, [action, territory_id, building], moment, run
        )

    def assign(self, operation_id, player_id, character_id, territory_id, moment):
        def run(db, at):
            self._require_phase(at, "DEVELOPMENT")
            self._player(db, player_id)
            character = db.execute(
                "SELECT work_site FROM character WHERE player=? AND id=?", (player_id, character_id)
            ).fetchone()
            if not character:
                raise RuleError("CHARACTER_UNAVAILABLE")
            if territory_id is not None:
                territory = self._territory(db, territory_id)
                if territory["owner"] != player_id or not territory["building"]:
                    raise RuleError("INVALID_WORK_SITE")
                colleagues = db.execute(
                    "SELECT COUNT(*) FROM character WHERE work_site=? AND id<>?",
                    (territory_id, character_id),
                ).fetchone()[0]
                if colleagues >= CAPACITY[territory["level"]]:
                    raise RuleError("SITE_FULL")
            db.execute(
                "UPDATE character SET work_site=? WHERE player=? AND id=?",
                (territory_id, player_id, character_id),
            )
            return {"character": character_id, "workSite": territory_id}
        return self._run(
            f"player/{player_id}", operation_id, ["assign", character_id, territory_id], moment, run
        )

    @staticmethod
    def _value(territory) -> int:
        return (
            BASE_LAND + LEVEL_VALUE[territory["level"]] + TRADE_VALUE * territory["purchases"]
            + (LANDMARK_VALUE if territory["landmark"] else 0)
        )

    def _market_close(self, at):
        return next(end for start, end in self.season.windows() if start <= at < end)

    def _quote(self, db, player_id, territory_id, at):
        self._require_phase(at, "MARKET")
        self._player(db, player_id)
        land = self._territory(db, territory_id)
        seller = land["owner"]
        if seller == player_id or (seller is None and land["reserve"] is not None):
            raise RuleError("SITE_NOT_FOR_SALE")
        if not db.execute(
            "SELECT 1 FROM border b JOIN territory n ON b.neighbor=n.id "
            "WHERE b.territory=? AND n.owner=?",
            (territory_id, player_id),
        ).fetchone():
            raise RuleError("NOT_ADJACENT")
        value = self._value(land)
        payment = 0
        estate_ids = []
        if land["is_hq"]:
            if self._player(db, seller)["shield_until"] > at:
                raise RuleError("HQ_PROTECTED")
            seller_lands = db.execute(
                "SELECT * FROM territory WHERE owner=? ORDER BY id", (seller,)
            ).fetchall()
            estate = sum(self._value(owned) for owned in seller_lands)
            estate_ids = [owned["id"] for owned in seller_lands]
            price = BASE_LAND + (estate + 2) // 3
            kind = "hq"
        else:
            kind = "forced" if seller else "neutral"
            payment = value if seller else 0
            price = 2 * value if seller else value
            if "land_exchange" in self._landmarks(db, player_id):
                price = ceil_percent(price, 90)
        return {
            "buyer": player_id, "territory": territory_id, "version": land["version"], "seller": seller,
            "kind": kind, "price": price, "sellerCredit": payment,
            "estate": estate_ids,
            "marketClosesAt": self._market_close(at),
        }

    def quote(self, player_id, territory_id, moment):
        at = epoch(moment)
        with self._transaction() as db:
            self._settle(db, at)
            return self._quote(db, player_id, territory_id, at)

    def buy(self, operation_id, player_id, quote, moment):
        territory_id = quote["territory"]

        def run(db, at):
            current = self._quote(db, player_id, territory_id, at)
            if current != quote:
                raise RuleError("QUOTE_CHANGED")
            seller = current["seller"]
            self._move_wallet(db, player_id, -current["price"], at, current["kind"])
            if current["kind"] == "hq":
                self._capture_hq(db, player_id, seller, territory_id, at)
            else:
                if seller:
                    self._move_wallet(db, seller, current["sellerCredit"], at, "compensation")
                db.execute("UPDATE character SET work_site=NULL WHERE work_site=?", (territory_id,))
                db.execute(
                    "UPDATE territory SET owner=?, purchases=purchases+1, version=version+1 WHERE id=?",
                    (player_id, territory_id),
                )
                if self._territory(db, territory_id)["landmark"] == "legendary_vault":
                    reward = self._open_vault(db, player_id)
                    db.execute("UPDATE territory SET landmark=NULL WHERE id=?", (territory_id,))
                    return {**current, "reward": reward}
            return {**current, "reward": None}
        return self._run(
            f"player/{player_id}", operation_id, ["buy", quote], moment, run
        )

    def _capture_hq(self, db, buyer, seller, territory_id, at):
        victim = self._player(db, seller)
        if victim["wallet"]:
            self._move_wallet(db, seller, -victim["wallet"], at, "eliminated")
        db.execute("UPDATE player SET status='SPECTATOR', remainder=0 WHERE id=?", (seller,))
        db.execute("UPDATE character SET work_site=NULL WHERE player=?", (seller,))
        db.execute(
            "UPDATE territory SET owner=?, purchases=purchases+1, version=version+1 WHERE owner=?",
            (buyer, seller),
        )
        db.execute(
            "UPDATE territory SET is_hq=0, building=NULL, level=0 WHERE id=?",
            (territory_id,),
        )

    def _open_vault(self, db, player_id):
        owned = {row["id"] for row in db.execute(
            "SELECT id FROM character WHERE player=?", (player_id,)
        )}
        available = [(cid, stats) for cid, stats in self.vault_catalogue.items() if cid not in owned]
        reward = choice(available) if available else self.vault_fallback
        if reward is None or reward[0] in owned:
            raise RuleError("NO_ELIGIBLE_LEGENDARY")
        character_id, stats = reward
        validate_character("legendary", stats)
        db.execute(
            "INSERT INTO character (id,player,rarity,stats) VALUES (?,?,'legendary',?)",
            (character_id, player_id, compact(stats)),
        )
        return character_id

    def market_map(self, player_id, moment):
        with self._transaction() as db:
            self._settle(db, epoch(moment))
            self._player(db, player_id)
            if "scout_post" in self._landmarks(db, player_id):
                visible = db.execute("SELECT * FROM territory ORDER BY id")
            else:
                visible = db.execute(
                    "SELECT t.* FROM territory t WHERE owner=? OR EXISTS "
                    "(SELECT 1 FROM border b JOIN territory n ON b.neighbor=n.id "
                    "WHERE b.territory=t.id AND n.owner=?) ORDER BY id", (player_id, player_id),
                )
            values = {}
            for land in visible:
                value = self._value(land)
                if land["is_hq"]:
                    estate = db.execute("SELECT * FROM territory WHERE owner=?", (land["owner"],))
                    value = BASE_LAND + (sum(self._value(owned) for owned in estate) + 2) // 3
                values[land["id"]] = value
            return values

    def snapshot(self, moment: datetime):
        at = epoch(moment)
        with self._transaction() as db:
            self._settle(db, at)
            players = [dict(row) for row in db.execute("SELECT * FROM player ORDER BY seat")]
            territories = [dict(row) for row in db.execute("SELECT * FROM territory ORDER BY id")]
            characters = [dict(row) for row in db.execute(
                "SELECT * FROM character ORDER BY player,id"
            )]
        ranking = sorted(
            ({"player": p["id"], "territories": sum(t["owner"] == p["id"] for t in territories)}
             for p in players if p["status"] == "ACTIVE"),
            key=lambda row: (-row["territories"], row["player"]),
        )
        best = ranking[0]["territories"] if ranking else 0
        return {
            "phase": self.season.phase(at), "players": players, "territories": territories,
            "characters": characters, "ranking": ranking,
            "winners": [row["player"] for row in ranking if row["territories"] == best]
            if self.season.phase(at) == "FINISHED" else [],
        }
