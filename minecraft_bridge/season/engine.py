"""Contract-shaped season engine, shared by dBug (minecraft_bridge) and the local HTTP double.

The season rules come from ``game.Game``. This module adds what the HTTP
contract needs on top of it: participants linked to Minecraft UUIDs, a controllable
clock, a monotonic projection revision, stored quotes, idempotent command receipts,
worker slots, link codes and synthetic portal sessions.
"""

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import uuid
from collections import defaultdict, deque
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo

from . import catalog
from .game import Game, RuleError, VAULT_FALLBACK, compact
from .rules import (
    BUILDINGS, CAPACITY, LEVEL_COST, Season, ceil_percent, epoch, income_numerator, validate_character,
)
from .store import SqliteStore


TZ = ZoneInfo("Asia/Qyzylorda")
QUOTE_TTL_SECONDS = 120
LINK_TTL_SECONDS = 300
LINK_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
UUID_TEXT = "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"

STUB_SCHEMA = """
CREATE TABLE IF NOT EXISTS stub_season (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    season_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    first_market TEXT NOT NULL,
    launch_body TEXT NOT NULL,
    receipt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stub_launch (idem_key TEXT PRIMARY KEY, body_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stub_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stub_clock (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL CHECK (mode IN ('frozen', 'running')),
    frozen_at INTEGER NOT NULL,
    offset_seconds INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stub_link (
    participant TEXT PRIMARY KEY,
    minecraft_uuid TEXT NOT NULL UNIQUE,
    linked_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stub_link_challenge (
    code_hash TEXT PRIMARY KEY,
    minecraft_uuid TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    used_at INTEGER
);
CREATE TABLE IF NOT EXISTS stub_session (
    token_hash TEXT PRIMARY KEY,
    student_id TEXT NOT NULL,
    csrf TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stub_quote (
    quote_id TEXT PRIMARY KEY,
    participant TEXT NOT NULL,
    territory TEXT NOT NULL,
    body TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stub_command (
    participant TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    body_hash TEXT NOT NULL,
    response TEXT NOT NULL,
    at INTEGER NOT NULL,
    PRIMARY KEY (participant, idem_key)
);
CREATE TABLE IF NOT EXISTS stub_enrol (
    idem_key TEXT PRIMARY KEY,
    body_hash TEXT NOT NULL,
    status INTEGER NOT NULL,
    response TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stub_slot (
    participant TEXT NOT NULL,
    catalogue_id TEXT NOT NULL,
    territory TEXT NOT NULL,
    slot INTEGER NOT NULL,
    PRIMARY KEY (participant, catalogue_id)
);
CREATE TABLE IF NOT EXISTS stub_journal (
    event_id TEXT PRIMARY KEY,
    student_id TEXT NOT NULL,
    catalogue_id TEXT NOT NULL,
    completed_at INTEGER NOT NULL
);
"""

RULE_PROBLEMS = {
    "WRONG_PHASE": (409, "PHASE_CLOSED", "Действие недоступно в текущей фазе сезона."),
    "PLAYER_INACTIVE": (403, "ROLE_BLOCKED", "Участник не может выполнять игровые действия."),
    "SITE_NOT_EDITABLE": (403, "TERRITORY_LOCKED", "Территория недоступна для изменения."),
    "INVALID_BUILDING_CHANGE": (409, "BUILDING_LOCKED", "Это изменение здания сейчас невозможно."),
    "INSUFFICIENT_FUNDS": (409, "INSUFFICIENT_BALANCE", "Недостаточно Кубоидов."),
    "CHARACTER_UNAVAILABLE": (409, "ASSIGNMENT_UNAVAILABLE", "Персонаж недоступен."),
    "INVALID_WORK_SITE": (409, "ASSIGNMENT_UNAVAILABLE", "Здесь нет подходящего рабочего места."),
    "SITE_FULL": (409, "ASSIGNMENT_UNAVAILABLE", "Свободных рабочих мест нет."),
    "SITE_NOT_FOR_SALE": (409, "TERRITORY_LOCKED", "Территория не продаётся."),
    "NOT_ADJACENT": (409, "NOT_ADJACENT", "Участок не граничит с вашими владениями."),
    "HQ_PROTECTED": (409, "HQ_PROTECTED", "Штаб под защитой новичка."),
    "QUOTE_CHANGED": (409, "STALE_QUOTE", "Условия изменились, нужен новый расчёт."),
    "UNKNOWN_TERRITORY": (404, "NOT_FOUND", "Территория не найдена."),
    "IDEMPOTENCY_CONFLICT": (409, "IDEMPOTENCY_CONFLICT", "Ключ уже использован с другим телом."),
    "NO_FREE_RESERVES": (409, "SEASON_FULL", "Свободных мест в сезоне нет."),
    "NO_ELIGIBLE_LEGENDARY": (409, "TERRITORY_LOCKED", "Награда Хранилища недоступна."),
    "TIME_REVERSED": (503, "UNAVAILABLE", "Часы двойника отстают от последнего расчёта."),
}


class Problem(Exception):
    def __init__(self, status: int, code: str, title: str, detail: str | None = None):
        super().__init__(code)
        self.status, self.code, self.title, self.detail = status, code, title, detail

    def body(self) -> dict:
        result = {"type": f"/problems/{self.code.lower()}", "title": self.title,
                  "status": self.status, "code": self.code}
        if self.detail:
            result["detail"] = self.detail[:350]
        return result


def problem_from_rule(error: RuleError) -> Problem:
    status, code, title = RULE_PROBLEMS.get(str(error), (409, "INVALID_REQUEST", "Операция отклонена."))
    return Problem(status, code, title)


def invalid(detail: str) -> Problem:
    return Problem(400, "INVALID_REQUEST", "Некорректный запрос.", detail)


def iso(at: int) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def local_iso(at: int) -> str:
    return datetime.fromtimestamp(at, TZ).isoformat()


def parse_instant(text: str) -> int:
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TZ)
    return int(moment.timestamp())


def decimal_text(value: Fraction) -> str:
    text = format((Decimal(value.numerator) / Decimal(value.denominator)).normalize(), "f")
    return text


def body_hash(body) -> str:
    return hashlib.sha256(compact(body).encode()).hexdigest()


def season_for(first_market: str) -> Season:
    day = date.fromisoformat(first_market)
    opens = datetime(day.year, day.month, day.day, 9, 0, 0, tzinfo=TZ)
    return Season(opens - timedelta(days=6, hours=21), opens)


class StubGame(Game):
    """Game whose writes bump the projection revision and may store an HTTP receipt."""

    after_write = None

    def __init__(self, db_path, layout_path, season, *, characters,
                 vault_catalogue=None, vault_fallback=VAULT_FALLBACK):
        self.characters = characters
        super().__init__(db_path, layout_path, season, vault_catalogue=vault_catalogue,
                         vault_fallback=vault_fallback)

    def _run(self, scope, operation_id, request, moment, execute):
        hook = self.after_write

        def wrapped(db, at):
            result = execute(db, at)
            bump_revision(db)
            return hook(db, at, result) if hook else result

        return super()._run(scope, operation_id, request, moment, wrapped)

    def _activate(self, db, player_id, display_name, at):
        result = super()._activate(db, player_id, display_name, at)
        bump_revision(db)
        return result

    def _settle(self, db, at):
        super()._settle(db, at)
        if self.season.phase(at) in {"DEVELOPMENT", "MARKET"}:
            return self.import_journal(db, at)
        return set()

    def import_journal(self, db, at):
        # catalog.participant_id in SQL, so SQLite and Postgres evaluate it the same way.
        available = db.execute(
            "SELECT DISTINCT p.id AS participant, j.catalogue_id FROM stub_journal j "
            "JOIN player p ON p.id = 'part-' || CASE WHEN substr(j.student_id, 1, 4) = 'stu-' "
            "THEN substr(j.student_id, 5) ELSE j.student_id END "
            "WHERE j.completed_at <= ? AND NOT EXISTS "
            "(SELECT 1 FROM character c WHERE c.player=p.id AND c.id=j.catalogue_id) "
            "ORDER BY p.id, j.catalogue_id",
            (at,),
        )
        granted = set()
        for row in available.fetchall():
            participant, catalogue_id = row["participant"], row["catalogue_id"]
            _, rarity, stats = self.characters[catalogue_id]
            validate_character(rarity, stats)
            db.execute("INSERT INTO character (player,id,rarity,stats) VALUES (?,?,?,?)",
                       (participant, catalogue_id, rarity, compact(stats)))
            granted.add((participant, catalogue_id))
        if granted:
            bump_revision(db)
        return granted


def bump_revision(db) -> None:
    db.execute(
        "INSERT INTO metadata (key, value) VALUES ('stub_revision', '1') "
        "ON CONFLICT (key) DO UPDATE SET value = CAST(metadata.value AS INTEGER) + 1"
    )


class RateLimiter:
    def __init__(self, limit: int, window_seconds: int):
        self.limit, self.window = limit, window_seconds
        self.events: dict[str, deque] = defaultdict(deque)

    def hit(self, key: str) -> None:
        now = time.monotonic()
        events = self.events[key]
        while events and now - events[0] > self.window:
            events.popleft()
        if len(events) >= self.limit:
            raise Problem(429, "RATE_LIMITED", "Слишком много запросов, попробуйте позже.")
        events.append(now)


class Engine:
    def __init__(self, data_dir: Path | None, layout_path: Path, public_base: str = "http://127.0.0.1:8787",
                 *, students=None, classes=None, characters=None, journal_seed=None,
                 vault_catalogue=None, vault_fallback=VAULT_FALLBACK, store=None, portal_path="/portal",
                 relink_each_login=False):
        if store is None:
            data_dir.mkdir(parents=True, exist_ok=True)
            store = SqliteStore(data_dir / "stub.sqlite3")
        self.store = store
        self.db_path = getattr(store, "path", None)
        self.portal_path = portal_path
        # Offline Minecraft names can be borrowed: then every login proves the dBug account again.
        self.relink_each_login = relink_each_login
        self.layout_path = layout_path
        self.layout = json.loads(layout_path.read_text(encoding="utf-8-sig"))
        self.cells = {cell["id"]: cell for cell in self.layout["territories"]}
        self.flags = {seat["number"]: seat["flagId"] for seat in self.layout["reserveSites"]}
        self.public_base = public_base.rstrip("/")
        self.students = catalog.STUDENTS if students is None else students
        self.classes = catalog.CLASSES if classes is None else classes
        self.characters = catalog.CHARACTERS if characters is None else characters
        self.vault_catalogue, self.vault_fallback = vault_catalogue, vault_fallback
        self.lock = store.mutex()
        self.faults = {"dropCommandResponses": 0, "unavailable": False}
        self.challenge_limit = RateLimiter(12 if relink_each_login else 5, 600)
        self.confirm_limit = RateLimiter(10, 600)
        self.quote_limit = RateLimiter(60, 60)
        store.ensure(STUB_SCHEMA)
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM stub_meta WHERE key='link_pepper'").fetchone():
                db.execute("INSERT INTO stub_meta VALUES ('link_pepper', ?)", (secrets.token_hex(32),))
            seeds = catalog.JOURNAL_SEED if journal_seed is None else journal_seed
            db.executemany(
                "INSERT INTO stub_journal VALUES (?, ?, ?, 0) ON CONFLICT (event_id) DO NOTHING",
                seeds,
            )
        self.game: StubGame | None = None
        self.season: Season | None = None
        self.season_id: str | None = None
        row = self._one("SELECT * FROM stub_season WHERE id=1")
        if row:
            self._open_game(row["season_id"], row["first_market"])

    # ------------------------------------------------------------------ storage helpers
    def _connect(self):
        return self.store.connect()

    @contextmanager
    def _tx(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _one(self, sql, params=()):
        with closing(self._connect()) as db:
            try:
                return db.execute(sql, params).fetchone()
            except sqlite3.OperationalError:
                return None

    def _open_game(self, season_id: str, first_market: str):
        season = season_for(first_market)
        self.game, self.season, self.season_id = self._new_game(season), season, season_id

    def refresh(self):
        """Follow a season that another worker process launched or that was reset."""
        with self.lock:
            row = self._one("SELECT season_id, first_market FROM stub_season WHERE id=1")
            if row is None:
                if self.season_id is not None:
                    self.game, self.season, self.season_id = None, None, None
            elif row["season_id"] != self.season_id:
                self._open_game(row["season_id"], row["first_market"])

    def _new_game(self, season):
        return StubGame(self.store, self.layout_path, season, characters=self.characters,
                        vault_catalogue=self.vault_catalogue, vault_fallback=self.vault_fallback)

    def _require_season(self, season_id: str):
        if self.game is None or season_id != self.season_id:
            raise Problem(404, "NOT_FOUND", "Сезон не найден.")

    def _revision(self) -> int:
        row = self._one("SELECT value FROM metadata WHERE key='stub_revision'")
        return int(row["value"]) if row else 0

    # ------------------------------------------------------------------ clock
    def now(self) -> int:
        row = self._one("SELECT * FROM stub_clock WHERE id=1")
        if row is None:
            return int(time.time())
        if row["mode"] == "frozen":
            return row["frozen_at"]
        return int(time.time()) + row["offset_seconds"]

    def _moment(self, at: int) -> datetime:
        return datetime.fromtimestamp(at, TZ)

    def _settled(self) -> int:
        row = self._one("SELECT value FROM metadata WHERE key='settled'")
        return int(row["value"]) if row else 0

    def clock_state(self) -> dict:
        row = self._one("SELECT * FROM stub_clock WHERE id=1")
        at = self.now()
        result = {"mode": row["mode"] if row else "running", "now": iso(at), "local": local_iso(at)}
        if self.game:
            result["phase"] = self.phase(at)
        return result

    def set_clock(self, at: int | None = None, advance: int | None = None, mode: str | None = None) -> dict:
        with self.lock:
            current = self.now()
            target = current if at is None else at
            if advance is not None:
                target = current + advance
            if self.game and target < self._settled():
                raise Problem(409, "INVALID_REQUEST", "Часы двойника идут только вперёд.",
                              f"Последний расчёт сезона: {local_iso(self._settled())}.")
            row = self._one("SELECT mode FROM stub_clock WHERE id=1")
            new_mode = mode or (row["mode"] if row else "frozen")
            with self._tx() as db:
                db.execute(
                    "INSERT INTO stub_clock VALUES (1, ?, ?, ?) ON CONFLICT (id) DO UPDATE "
                    "SET mode=excluded.mode, frozen_at=excluded.frozen_at, offset_seconds=excluded.offset_seconds",
                    (new_mode, target, target - int(time.time())),
                )
            return self.clock_state()

    # ------------------------------------------------------------------ phase
    def phase(self, at: int, season: Season | None = None) -> dict:
        season = season or self.season
        windows = list(season.windows())
        mode, next_at, window = None, None, None
        if at < epoch(season.start):
            mode, next_at, window = "staging", epoch(season.start), 1
        else:
            for number, (opens, closes) in enumerate(windows, 1):
                if opens <= at < closes:
                    mode, next_at, window = "market", closes, number
                    break
            if mode is None:
                if at >= season.finish:
                    mode = "finished"
                else:
                    window, next_at = next((n, o) for n, (o, _) in enumerate(windows, 1) if o > at)
                    mode = "development"
        return {
            "mode": mode, "timezone": "Asia/Qyzylorda", "serverTime": iso(at),
            "nextTransitionAt": iso(next_at) if next_at is not None else None,
            "marketWindow": window,
        }

    # ------------------------------------------------------------------ portal sessions (synthetic)
    def portal_login(self, student_id: str) -> tuple[str, str]:
        if student_id not in self.students:
            raise Problem(404, "NOT_FOUND", "Тестовый профиль не найден.")
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with self._tx() as db:
            db.execute("INSERT INTO stub_session VALUES (?, ?, ?, ?)",
                       (hashlib.sha256(token.encode()).hexdigest(), student_id, csrf, int(time.time())))
        return token, csrf

    def portal_session(self, token: str | None, csrf: str | None = None, require_csrf=True) -> dict:
        if not token:
            raise Problem(401, "UNAUTHENTICATED", "Требуется вход в dBug.")
        row = self._one("SELECT * FROM stub_session WHERE token_hash=?",
                        (hashlib.sha256(token.encode()).hexdigest(),))
        if row is None:
            raise Problem(401, "UNAUTHENTICATED", "Сессия dBug не найдена.")
        if require_csrf and not (csrf and hmac.compare_digest(csrf, row["csrf"])):
            raise Problem(403, "FORBIDDEN", "Проверка CSRF не пройдена.")
        name, role = self.students[row["student_id"]]
        return {"studentId": row["student_id"], "displayName": name, "role": role, "csrf": row["csrf"]}

    def _require_staff(self, session: dict):
        if session["role"] != "staff":
            raise Problem(403, "FORBIDDEN", "Действие доступно сотрудникам.")

    # ------------------------------------------------------------------ class launch and enrolment
    def launch_class(self, session: dict, idem_key: str, body: dict) -> tuple[int, dict]:
        self._require_staff(session)
        _check_uuid(idem_key, "Idempotency-Key")
        idem_key = idem_key.lower()
        _check_fields(body, {"classId", "layoutId", "rulesVersion", "firstMarketDate"})
        for field, value in body.items():
            if not isinstance(value, str) or not value or len(value) > 64:
                raise invalid(f"{field} должен быть непустой строкой длиной до 64.")
        with self.lock:
            fingerprint = body_hash(body)
            previous = self._one("SELECT body_hash FROM stub_launch WHERE idem_key=?", (idem_key,))
            if previous and previous["body_hash"] != fingerprint:
                raise Problem(409, "IDEMPOTENCY_CONFLICT", "Ключ уже использован с другим телом.")
            existing = self._one("SELECT * FROM stub_season WHERE id=1")
            if existing:
                if existing["launch_body"] == compact(body):
                    with self._tx() as db:
                        db.execute("INSERT INTO stub_launch VALUES (?, ?) ON CONFLICT (idem_key) DO NOTHING",
                                   (idem_key, fingerprint))
                    receipt = json.loads(existing["receipt"])
                    if "phase" not in receipt:  # Databases written before phase was saved with the receipt.
                        receipt["phase"] = self.phase(self.now())
                    return 201, receipt
                raise Problem(409, "INVALID_REQUEST", "В двойнике уже запущен другой сезон.",
                              "Двойник обслуживает один сезон. Удалите каталог данных для нового запуска.")
            if body["classId"] not in self.classes:
                raise Problem(404, "NOT_FOUND", "Класс не найден.")
            if body["layoutId"] != self.layout["layoutId"]:
                raise invalid("layoutId не совпадает с картой двойника.")
            if body["rulesVersion"] != catalog.RULES_VERSION:
                raise invalid("rulesVersion не поддерживается двойником.")
            try:
                season = season_for(body["firstMarketDate"])
            except ValueError as error:
                raise invalid(f"firstMarketDate: {error}") from None
            roster = self.classes[body["classId"]]
            if not 1 <= len(roster) <= 40:
                raise invalid("Для запуска в классе должно быть от 1 до 40 учащихся.")
            if len(set(roster)) != len(roster) or any(
                    self.students.get(student, (None, None))[1] != "student" for student in roster):
                raise invalid("Состав класса содержит повтор или профиль, который не является учеником.")
            initialise_clock = self._one("SELECT 1 FROM stub_clock WHERE id=1") is None
            at = epoch(season.start) + 300 if initialise_clock else self.now()
            if season.phase(at) != "DEVELOPMENT":
                raise Problem(409, "PHASE_CLOSED", "Запуск класса доступен в фазе развития.",
                              f"Сезон открывается {local_iso(epoch(season.start))}.")
            season_id = f"S-{body['classId']}-{body['firstMarketDate'].replace('-', '')}"[:64]
            game = self._new_game(season)
            receipt = {"seasonId": season_id, "participantCount": len(roster),
                       "phase": self.phase(at, season)}
            try:
                with game._transaction() as db:
                    game._settle(db, at)
                    for student in roster:
                        participant = catalog.participant_id(student)
                        if not db.execute("SELECT 1 FROM player WHERE id=?", (participant,)).fetchone():
                            game._activate(db, participant, self.students[student][0], at)
                    game.import_journal(db, at)
                    db.execute("INSERT INTO stub_season VALUES (1, ?, ?, ?, ?, ?)",
                               (season_id, body["classId"], body["firstMarketDate"], compact(body), compact(receipt)))
                    db.execute("INSERT INTO stub_launch VALUES (?, ?)", (idem_key, fingerprint))
                    if initialise_clock:
                        db.execute("INSERT INTO stub_clock VALUES (1, 'frozen', ?, 0)", (at,))
            except RuleError as error:
                raise problem_from_rule(error) from None
            self.game, self.season, self.season_id = game, season, season_id
            return 201, receipt

    def _enrol_student(self, student_id: str, at: int) -> dict:
        participant = catalog.participant_id(student_id)
        name = self.students[student_id][0]
        try:
            return self.game.join(f"enrol:{participant}", participant, name, self._moment(at))
        except RuleError as error:
            raise problem_from_rule(error) from None

    def enroll(self, season_id: str, session: dict, idem_key: str, body: dict) -> tuple[int, dict]:
        self._require_staff(session)
        self._require_season(season_id)
        _check_uuid(idem_key, "Idempotency-Key")
        idem_key = idem_key.lower()
        _check_fields(body, {"studentId"})
        student = body["studentId"]
        if not isinstance(student, str):
            raise invalid("studentId должен быть строкой.")
        if self.students.get(student, (None, None))[1] != "student":
            raise Problem(404, "NOT_FOUND", "Ученик не найден.")
        with self.lock:
            fingerprint = body_hash(body)
            stored = self._one("SELECT * FROM stub_enrol WHERE idem_key=?", (idem_key,))
            if stored:
                if stored["body_hash"] != fingerprint:
                    raise Problem(409, "IDEMPOTENCY_CONFLICT", "Ключ уже использован с другим телом.")
                return stored["status"], json.loads(stored["response"])
            at, participant = self.now(), catalog.participant_id(student)
            self._snapshot(at)

            def save(db, status, response):
                db.execute("INSERT INTO stub_enrol VALUES (?, ?, ?, ?) ON CONFLICT (idem_key) DO NOTHING",
                           (idem_key, fingerprint, status, compact(response)))
                receipt = db.execute("SELECT * FROM stub_enrol WHERE idem_key=?", (idem_key,)).fetchone()
                if receipt["body_hash"] != fingerprint:
                    raise Problem(409, "IDEMPOTENCY_CONFLICT", "Ключ уже использован с другим телом.")
                return receipt["status"], json.loads(receipt["response"])

            with self._tx() as db:
                existing = self._existing_enrolment(db, participant)
                if existing is not None:
                    return save(db, *existing)

            def hook(db, enrolled_at, result):
                self.game.import_journal(db, enrolled_at)
                save(db, *self._existing_enrolment(db, participant))
                return result

            self.game.after_write = hook
            try:
                self._enrol_student(student, at)
            finally:
                self.game.after_write = None
            with self._tx() as db:
                return save(db, *self._existing_enrolment(db, participant))

    def _existing_enrolment(self, db, participant: str):
        row = db.execute(
            "SELECT p.seat, t.id AS hq FROM player p LEFT JOIN territory t ON t.reserve = p.seat WHERE p.id=?",
            (participant,),
        ).fetchone()
        if row is not None:
            revision = db.execute("SELECT value FROM metadata WHERE key='stub_revision'").fetchone()
            return 201, {"participantId": participant, "territoryId": row["hq"],
                         "flagId": self.flags[row["seat"]], "revision": int(revision["value"])}
        pending = db.execute("SELECT activate_at FROM pending_join WHERE id=?", (participant,)).fetchone()
        if pending is not None:
            return 202, {"requestId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"dbug-stub:{participant}")),
                         "eligibleAt": iso(pending["activate_at"])}
        return None

    # ------------------------------------------------------------------ journal
    def complete_journal(self, event_id: str, student_id: str, catalogue_id: str) -> dict:
        if not isinstance(event_id, str) or not 1 <= len(event_id) <= 128:
            raise invalid("eventId должен быть непустой строкой длиной до 128.")
        if not isinstance(student_id, str) or not isinstance(catalogue_id, str):
            raise invalid("Идентификаторы ученика и персонажа должны быть строками.")
        if self.students.get(student_id, (None, None))[1] != "student" or catalogue_id not in self.characters:
            raise Problem(404, "NOT_FOUND", "Ученик или персонаж не найден.")
        with self.lock, self._tx() as db:
            at = self.now()
            previous = db.execute("SELECT * FROM stub_journal WHERE event_id=?", (event_id,)).fetchone()
            if previous and (previous["student_id"], previous["catalogue_id"]) != (student_id, catalogue_id):
                raise Problem(409, "IDEMPOTENCY_CONFLICT", "Событие уже записано с другим телом.")
            if not previous:
                db.execute("INSERT INTO stub_journal VALUES (?, ?, ?, ?)",
                           (event_id, student_id, catalogue_id, at if self.game else 0))
            try:
                granted = self.game._settle(db, at) if self.game else set()
            except RuleError as error:
                raise problem_from_rule(error) from None
            participant = catalog.participant_id(student_id)
            rev = db.execute("SELECT value FROM metadata WHERE key='stub_revision'").fetchone() if self.game else None
            return {"eventId": event_id, "characterId": catalog.instance_id(participant, catalogue_id),
                    "imported": (participant, catalogue_id) in granted,
                    "revision": int(rev["value"]) if rev else 0}

    # ------------------------------------------------------------------ links
    def _pepper(self) -> bytes:
        return bytes.fromhex(self._one("SELECT value FROM stub_meta WHERE key='link_pepper'")["value"])

    def _code_hash(self, code: str) -> str:
        normalized = "".join(ch for ch in code.upper() if ch.isalnum())
        return hmac.new(self._pepper(), normalized.encode(), hashlib.sha256).hexdigest()

    def participant_for_uuid(self, minecraft_uuid: str) -> str:
        _check_uuid(minecraft_uuid, "minecraftUuid")
        row = self._one("SELECT participant FROM stub_link WHERE minecraft_uuid=?", (minecraft_uuid.lower(),))
        if row is None:
            raise Problem(404, "NOT_LINKED", "Аккаунт Minecraft не привязан к участнику сезона.")
        return row["participant"]

    def issue_link_challenge(self, season_id: str, minecraft_uuid: str) -> dict:
        self._require_season(season_id)
        _check_uuid(minecraft_uuid, "minecraftUuid")
        uid = minecraft_uuid.lower()
        with self.lock:
            if not self.relink_each_login and self._one("SELECT 1 FROM stub_link WHERE minecraft_uuid=?", (uid,)):
                raise Problem(409, "LINK_CONFLICT", "Аккаунт уже привязан.")
            self.challenge_limit.hit(uid)
            code = "-".join("".join(secrets.choice(LINK_ALPHABET) for _ in range(4)) for _ in range(4))
            expires = int(time.time()) + LINK_TTL_SECONDS
            with self._tx() as db:
                if self.relink_each_login:
                    # A new login under this Minecraft name: its old binding ends until a code is confirmed.
                    db.execute("DELETE FROM stub_link WHERE minecraft_uuid=?", (uid,))
                db.execute("DELETE FROM stub_link_challenge WHERE minecraft_uuid=? AND used_at IS NULL", (uid,))
                db.execute("INSERT INTO stub_link_challenge VALUES (?, ?, ?, NULL)",
                           (self._code_hash(code), uid, expires))
            return {"code": code, "expiresAt": iso(expires), "portalPage": self.public_base + self.portal_path}

    def confirm_link(self, season_id: str, session: dict, body: dict) -> dict:
        self._require_season(season_id)
        _check_fields(body, {"code"})
        code = body["code"]
        if not isinstance(code, str) or not 12 <= len(code) <= 64:
            raise invalid("code должен быть строкой длиной 12–64.")
        with self.lock:
            self.confirm_limit.hit(session["studentId"])
            digest = self._code_hash(code)
            now = int(time.time())
            row = self._one("SELECT * FROM stub_link_challenge WHERE code_hash=?", (digest,))
            if row is None or row["used_at"] is not None or row["expires_at"] <= now:
                raise Problem(400, "LINK_CODE_INVALID", "Код неверный или истёк.")
            participant = catalog.participant_id(session["studentId"])
            enrolled = self._one("SELECT 1 FROM player WHERE id=? UNION ALL SELECT 1 FROM pending_join WHERE id=?",
                                 (participant, participant))
            if not enrolled:
                raise Problem(403, "FORBIDDEN", "Ученик не участвует в этом сезоне.")
            self._store_link(participant, row["minecraft_uuid"], digest)
            return {"participantId": participant, "minecraftUuid": row["minecraft_uuid"]}

    def admin_link(self, student_id: str, minecraft_uuid: str) -> dict:
        _check_uuid(minecraft_uuid, "minecraftUuid")
        if self.students.get(student_id, (None, None))[1] != "student":
            raise Problem(404, "NOT_FOUND", "Ученик не найден.")
        with self.lock:
            participant = catalog.participant_id(student_id)
            self._store_link(participant, minecraft_uuid.lower(), None)
            return {"participantId": participant, "minecraftUuid": minecraft_uuid.lower()}

    def _store_link(self, participant: str, uid: str, code_digest: str | None):
        with self._tx() as db:
            if self.relink_each_login:
                # The latest confirmed code wins: one Minecraft name per participant and vice versa.
                db.execute("DELETE FROM stub_link WHERE participant=? OR minecraft_uuid=?", (participant, uid))
            by_participant = db.execute("SELECT minecraft_uuid FROM stub_link WHERE participant=?",
                                        (participant,)).fetchone()
            by_uuid = db.execute("SELECT participant FROM stub_link WHERE minecraft_uuid=?", (uid,)).fetchone()
            if (by_participant and by_participant[0] != uid) or (by_uuid and by_uuid[0] != participant):
                raise Problem(409, "LINK_CONFLICT", "Участник или аккаунт уже связаны иначе.")
            if code_digest:
                db.execute("UPDATE stub_link_challenge SET used_at=? WHERE code_hash=?", (int(time.time()), code_digest))
            if not by_participant:
                db.execute("INSERT INTO stub_link VALUES (?, ?, ?)", (participant, uid, int(time.time())))

    # ------------------------------------------------------------------ read models
    def _snapshot(self, at: int) -> dict:
        try:
            return self.game.snapshot(self._moment(at))
        except RuleError as error:
            raise problem_from_rule(error) from None

    def _slots(self) -> dict:
        with closing(self._connect()) as db:
            return {(r["participant"], r["catalogue_id"]): (r["territory"], r["slot"])
                    for r in db.execute("SELECT * FROM stub_slot")}

    def _worker_slots(self, snap: dict) -> dict:
        """(participant, catalogue id) -> slot for every working character."""
        stored = self._slots()
        result, taken = {}, defaultdict(set)
        working = sorted((c for c in snap["characters"] if c["work_site"]), key=lambda c: (c["player"], c["id"]))
        for c in working:
            row = stored.get((c["player"], c["id"]))
            if row and row[0] == c["work_site"] and row[1] not in taken[c["work_site"]]:
                result[(c["player"], c["id"])] = row[1]
                taken[c["work_site"]].add(row[1])
        for c in working:
            key = (c["player"], c["id"])
            if key not in result:
                slot = next(n for n in range(1, 10) if n not in taken[c["work_site"]])
                result[key] = slot
                taken[c["work_site"]].add(slot)
        return result

    def _owner(self, players: dict, participant: str | None):
        if participant is None:
            return None
        player = players[participant]
        return {"participantId": participant, "displayName": player["display_name"],
                "flagId": self.flags[player["seat"]]}

    def _territory_view(self, row: dict, players: dict) -> dict:
        if row["is_hq"]:
            kind = "hq"
        elif row["landmark"]:
            kind = "landmark"
        elif row["owner"]:
            kind = "ordinary"
        elif row["reserve"] is not None:
            kind = "reserved"
        else:
            kind = "neutral"
        building = None
        if row["building"]:
            building = {"type": row["building"], "level": row["level"],
                        "modelKey": f"{row['building']}:{row['level']}"}
        return {"id": row["id"], "revision": row["version"], "kind": kind,
                "owner": self._owner(players, row["owner"]), "building": building,
                "landmarkId": row["landmark"]}

    def projection(self, season_id: str) -> dict:
        self._require_season(season_id)
        with self.lock:
            at = self.now()
            snap = self._snapshot(at)
            players = {p["id"]: p for p in snap["players"]}
            territories = [self._territory_view(t, players) for t in snap["territories"]]
            hq = {t["owner"]: t["id"] for t in snap["territories"] if t["is_hq"]}
            slots = self._worker_slots(snap)
            npcs = []
            for participant, player in sorted(players.items(), key=lambda item: item[1]["seat"]):
                if player["status"] != "ACTIVE" or participant not in hq:
                    continue
                idle = 0
                for c in sorted((c for c in snap["characters"] if c["player"] == participant), key=lambda c: c["id"]):
                    name = self.characters.get(c["id"], (c["id"],))[0]
                    if c["work_site"]:
                        territory, anchor, state = c["work_site"], f"work_{slots[(participant, c['id'])]:02d}", "working"
                    else:
                        idle += 1
                        territory, anchor, state = hq[participant], f"idle_{idle:02d}", "headquarters"
                    npcs.append({"characterId": catalog.instance_id(participant, c["id"]),
                                 "modelKey": f"npc:{c['id']}", "displayName": name,
                                 "participantId": participant, "territoryId": territory,
                                 "anchorKey": anchor, "state": state})
            leaderboard = []
            ranking = snap["ranking"]
            for row in ranking:
                rank = 1 + sum(other["territories"] > row["territories"] for other in ranking)
                leaderboard.append({"rank": rank, "participantId": row["player"],
                                    "displayName": players[row["player"]]["display_name"],
                                    "territoryCount": row["territories"]})
            return {"revision": self._revision(), "layoutId": self.layout["layoutId"],
                    "rulesVersion": catalog.RULES_VERSION, "phase": self.phase(at),
                    "territories": territories, "npcs": npcs, "leaderboard": leaderboard[:40]}

    @staticmethod
    def _landmarks(snap: dict, participant: str) -> set:
        return {t["landmark"] for t in snap["territories"] if t["owner"] == participant and t["landmark"]}

    @staticmethod
    def _rate(building: str, level: int, character: dict, landmarks: set) -> str:
        numerator = income_numerator(building, level, tuple(json.loads(character["stats"])),
                                     landmarks, character["rarity"])
        return decimal_text(Fraction(numerator, 200 * 100 * 100))

    def player_state(self, season_id: str, minecraft_uuid: str) -> dict:
        self._require_season(season_id)
        participant = self.participant_for_uuid(minecraft_uuid)
        with self.lock:
            at = self.now()
            snap = self._snapshot(at)
            phase = self.phase(at)
            player = next((p for p in snap["players"] if p["id"] == participant), None)
            if player is None:
                student = catalog.student_for_participant(participant)
                queued = self._one("SELECT display_name FROM pending_join WHERE id=?", (participant,))
                name = queued["display_name"] if queued else self.students.get(student, (participant,))[0]
                return {"revision": self._revision(), "role": "active", "participantId": participant,
                        "displayName": name,
                        "headquarters": None, "balance": 0, "characters": [], "properties": [],
                        "phase": phase, "marketValuations": []}
            sites = {t["id"]: t for t in snap["territories"]}
            landmarks = self._landmarks(snap, participant)
            slots = self._worker_slots(snap)
            characters = []
            for c in sorted((c for c in snap["characters"] if c["player"] == participant), key=lambda c: c["id"]):
                name = self.characters.get(c["id"], (c["id"],))[0]
                stats = json.loads(c["stats"])
                assignment, rate = None, "0"
                if c["work_site"] and player["status"] == "ACTIVE":
                    site = sites[c["work_site"]]
                    assignment = {"territoryId": c["work_site"], "workerSlot": slots[(participant, c["id"])]}
                    rate = self._rate(site["building"], site["level"], c, landmarks)
                characters.append({
                    "id": catalog.instance_id(participant, c["id"]), "catalogCharacterId": c["id"],
                    "displayName": name, "rarity": c["rarity"],
                    "stats": dict(zip(("analysis", "engineering", "communication", "athletics"), stats)),
                    "assignment": assignment, "kuboidsPerDay": rate,
                })
            active = player["status"] == "ACTIVE"
            valuations = []
            if active:
                try:
                    values = self.game.market_map(participant, self._moment(at))
                    valuations = [{"territoryId": tid, "valuation": value} for tid, value in sorted(values.items())]
                except RuleError:
                    valuations = []
            return {
                "revision": self._revision(), "role": "active" if active else "spectator",
                "participantId": participant, "displayName": player["display_name"],
                "headquarters": next((t["id"] for t in snap["territories"]
                                      if t["owner"] == participant and t["is_hq"]), None),
                "balance": player["wallet"], "characters": characters,
                "properties": sorted(t["id"] for t in snap["territories"] if t["owner"] == participant),
                "phase": phase, "marketValuations": valuations,
            }

    def _price(self, snap: dict, participant: str, level: int) -> int:
        cost = LEVEL_COST[level]
        if "master_builders_guild" in self._landmarks(snap, participant):
            cost = ceil_percent(cost, 85)
        return cost

    def territory_options(self, season_id: str, minecraft_uuid: str, territory_id: str) -> dict:
        self._require_season(season_id)
        participant = self.participant_for_uuid(minecraft_uuid)
        if territory_id not in self.cells:
            raise Problem(404, "NOT_FOUND", "Территория не найдена.")
        with self.lock:
            at = self.now()
            snap = self._snapshot(at)
            phase = self.phase(at)
            site = next(t for t in snap["territories"] if t["id"] == territory_id)
            player = next((p for p in snap["players"] if p["id"] == participant), None)
            active = bool(player and player["status"] == "ACTIVE")
            developing = active and phase["mode"] == "development" and site["owner"] == participant
            build_options, upgrade, assignments = [], None, []
            if developing and not site["landmark"] and site["building"] is None:
                price = self._price(snap, participant, 1)
                build_options = [{"buildingType": kind, "price": price} for kind in BUILDINGS]
            if developing and site["building"] and site["level"] < 4:
                upgrade = self._price(snap, participant, site["level"] + 1)
            if developing and site["building"]:
                landmarks = self._landmarks(snap, participant)
                mine = [c for c in snap["characters"] if c["player"] == participant]
                occupied = sum(c["work_site"] == territory_id for c in mine)
                if occupied < CAPACITY[site["level"]]:
                    for c in sorted(mine, key=lambda c: c["id"]):
                        if c["work_site"] != territory_id:
                            assignments.append({
                                "characterId": catalog.instance_id(participant, c["id"]),
                                "kuboidsPerDay": self._rate(site["building"], site["level"], c, landmarks),
                            })
            can_purchase = False
            if active and phase["mode"] == "market":
                try:
                    self.game.quote(participant, territory_id, self._moment(at))
                    can_purchase = True
                except RuleError:
                    can_purchase = False
            return {"territoryId": territory_id, "territoryRevision": site["version"], "phase": phase,
                    "buildOptions": build_options, "upgradePrice": upgrade,
                    "assignmentOptions": assignments,
                    "canDemolish": bool(developing and site["building"]), "canPurchase": can_purchase}

    # ------------------------------------------------------------------ market
    def create_quote(self, season_id: str, minecraft_uuid: str, body: dict) -> dict:
        self._require_season(season_id)
        participant = self.participant_for_uuid(minecraft_uuid)
        _check_fields(body, {"territoryId"})
        territory_id = body["territoryId"]
        if territory_id not in self.cells:
            raise Problem(404, "NOT_FOUND", "Территория не найдена.")
        self.quote_limit.hit(participant)
        with self.lock:
            at = self.now()
            try:
                quote = self.game.quote(participant, territory_id, self._moment(at))
            except RuleError as error:
                raise problem_from_rule(error) from None
            quote_id = str(uuid.uuid4())
            expires = min(at + QUOTE_TTL_SECONDS, quote["marketClosesAt"])
            with self._tx() as db:
                db.execute("INSERT INTO stub_quote VALUES (?, ?, ?, ?, ?)",
                           (quote_id, participant, territory_id, compact(quote), expires))
            return {"quoteId": quote_id, "territoryId": territory_id, "price": quote["price"],
                    "expiresAt": iso(expires), "kind": {"forced": "foreign"}.get(quote["kind"], quote["kind"]),
                    "targetRevision": quote["version"],
                    "affectedTerritoryCount": max(1, len(quote["estate"]))}

    # ------------------------------------------------------------------ commands
    def execute_command(self, season_id: str, minecraft_uuid: str, idem_key: str | None, body: dict) -> dict:
        self._require_season(season_id)
        participant = self.participant_for_uuid(minecraft_uuid)
        _check_uuid(idem_key, "Idempotency-Key")
        action = body.get("action") if isinstance(body, dict) else None
        required = {
            "build": {"action", "territoryId", "expectedTerritoryRevision", "buildingType", "maxPrice"},
            "upgrade": {"action", "territoryId", "expectedTerritoryRevision", "maxPrice"},
            "demolish": {"action", "territoryId", "expectedTerritoryRevision"},
            "assign": {"action", "territoryId", "expectedTerritoryRevision", "characterId",
                       "expectedAssignmentTerritoryId"},
            "unassign": {"action", "territoryId", "expectedTerritoryRevision", "characterId"},
            "purchase": {"action", "quoteId"},
        }
        if action not in required:
            raise invalid("Неизвестное действие.")
        _check_fields(body, required[action])
        for name in ("expectedTerritoryRevision", "maxPrice"):
            if name in body and (type(body[name]) is not int or body[name] < 0):
                raise invalid(f"{name} должен быть неотрицательным целым.")
        for name in ("territoryId", "characterId", "quoteId", "buildingType"):
            if name in body and not isinstance(body[name], str):
                raise invalid(f"{name} должен быть строкой.")
        if action == "assign" and body["expectedAssignmentTerritoryId"] is not None \
                and not isinstance(body["expectedAssignmentTerritoryId"], str):
            raise invalid("expectedAssignmentTerritoryId должен быть строкой или null.")
        fingerprint = body_hash(body)
        with self.lock:
            stored = self._one("SELECT * FROM stub_command WHERE participant=? AND idem_key=?",
                               (participant, idem_key.lower()))
            if stored:
                if stored["body_hash"] != fingerprint:
                    raise Problem(409, "IDEMPOTENCY_CONFLICT", "Ключ уже использован с другим телом.")
                return json.loads(stored["response"])
            at = self.now()
            snap = self._snapshot(at)
            player = next((p for p in snap["players"] if p["id"] == participant), None)
            if player is None or player["status"] != "ACTIVE":
                raise Problem(403, "ROLE_BLOCKED", "Участник не может выполнять игровые действия.")
            sites = {t["id"]: t for t in snap["territories"]}
            moment = self._moment(at)
            key = idem_key.lower()
            affected = []
            slot_update = None

            def site_for(tid):
                if tid not in sites:
                    raise Problem(404, "NOT_FOUND", "Территория не найдена.")
                if body["expectedTerritoryRevision"] != sites[tid]["version"]:
                    raise Problem(409, "STALE_TERRITORY", "Территория изменилась, обновите меню.")
                return sites[tid]

            if action == "purchase":
                if self.phase(at)["mode"] != "market":
                    raise Problem(409, "PHASE_CLOSED", "Окно покупки закрыто.")
                quote_row = self._one("SELECT * FROM stub_quote WHERE quote_id=? AND participant=?",
                                      (str(body["quoteId"]).lower(), participant))
                if quote_row is None:
                    raise Problem(404, "NOT_FOUND", "Расчёт не найден.")
                if quote_row["expires_at"] <= at:
                    raise Problem(409, "EXPIRED_QUOTE", "Срок расчёта истёк, запросите новый.")
                quote = json.loads(quote_row["body"])
                affected = quote["estate"] or [quote["territory"]]
                operation = lambda: self.game.buy(key, participant, quote, moment)  # noqa: E731
            else:
                if self.phase(at)["mode"] != "development":
                    raise Problem(409, "PHASE_CLOSED", "Развитие доступно вне окна рынка.")
                tid = body["territoryId"]
                site = site_for(tid)
                affected = [tid]
                if action in ("build", "upgrade"):
                    level = 1 if action == "build" else site["level"] + 1
                    if action == "build" and body["buildingType"] not in BUILDINGS:
                        raise invalid("Неизвестный тип здания.")
                    if level <= 4 and self._price(snap, participant, level) > body["maxPrice"]:
                        raise Problem(409, "STALE_QUOTE", "Цена выросла, подтвердите новую цену.")
                    kind = body.get("buildingType")
                    operation = lambda: self.game.change_building(key, participant, tid, action, moment, kind)  # noqa: E731
                elif action == "demolish":
                    operation = lambda: self.game.change_building(key, participant, tid, "demolish", moment)  # noqa: E731
                else:
                    owner, catalogue_id = catalog.split_instance(str(body["characterId"]))
                    character = next((c for c in snap["characters"]
                                      if c["player"] == participant and c["id"] == catalogue_id), None)
                    if owner != participant or character is None:
                        raise Problem(409, "ASSIGNMENT_UNAVAILABLE", "Персонаж недоступен.")
                    if action == "assign":
                        if body["expectedAssignmentTerritoryId"] != character["work_site"]:
                            raise Problem(409, "STALE_TERRITORY", "Назначение персонажа изменилось.")
                        if character["work_site"]:
                            affected.append(character["work_site"])
                        slot_update = (catalogue_id, tid)
                        operation = lambda: self.game.assign(key, participant, catalogue_id, tid, moment)  # noqa: E731
                    else:
                        if character["work_site"] != tid:
                            raise Problem(409, "STALE_TERRITORY", "Персонаж не работает на этой территории.")
                        slot_update = (catalogue_id, None)
                        operation = lambda: self.game.assign(key, participant, catalogue_id, None, moment)  # noqa: E731

            def hook(db, _at, result):
                if slot_update:
                    character_id, territory = slot_update
                    db.execute("DELETE FROM stub_slot WHERE participant=? AND catalogue_id=?",
                               (participant, character_id))
                    if territory:
                        rows = db.execute(
                            "SELECT s.slot FROM stub_slot s JOIN character c ON c.player=s.participant "
                            "AND c.id=s.catalogue_id WHERE s.territory=? AND c.work_site=?",
                            (territory, territory)).fetchall()
                        used = {r[0] for r in rows}
                        slot = next(n for n in range(1, 10) if n not in used)
                        db.execute("INSERT INTO stub_slot VALUES (?, ?, ?, ?)",
                                   (participant, character_id, territory, slot))
                revision = int(db.execute("SELECT value FROM metadata WHERE key='stub_revision'").fetchone()[0])
                balance = db.execute("SELECT wallet FROM player WHERE id=?", (participant,)).fetchone()[0]
                receipt = {"commandId": key, "revision": revision,
                           "affectedTerritoryIds": list(dict.fromkeys(affected)), "balance": balance}
                if reward := result.get("reward"):
                    receipt["legendaryReward"] = {"catalogCharacterId": reward,
                                                  "characterId": catalog.instance_id(participant, reward)}
                db.execute("INSERT INTO stub_command VALUES (?, ?, ?, ?, ?)",
                           (participant, key, fingerprint, compact(receipt), _at))
                return {**result, "_receipt": receipt}

            self.game.after_write = hook
            try:
                result = operation()
            except RuleError as error:
                raise problem_from_rule(error) from None
            finally:
                self.game.after_write = None
            if "_receipt" not in result:
                raise Problem(409, "IDEMPOTENCY_CONFLICT", "Ключ уже использован в другой операции.")
            return result["_receipt"]

    # ------------------------------------------------------------------ diagnostics
    def ledger(self, participant: str) -> list:
        with closing(self._connect()) as db:
            return [dict(r) for r in db.execute(
                "SELECT sequence, at, delta, reason FROM wallet_log WHERE player=? ORDER BY sequence",
                (participant,))]


def _check_uuid(value, name: str) -> None:
    import re
    if not isinstance(value, str) or not re.match(UUID_TEXT, value):
        raise invalid(f"{name} должен быть UUID.")


def _check_fields(body, allowed: set) -> None:
    if not isinstance(body, dict):
        raise invalid("Тело запроса должно быть объектом JSON.")
    missing = allowed - body.keys()
    extra = body.keys() - allowed
    if missing:
        raise invalid("Не хватает полей: " + ", ".join(sorted(missing)))
    if extra:
        raise invalid("Лишние поля: " + ", ".join(sorted(extra)))
