"""Single-process season adapter. Tower owns students, collection access and cards."""

import json
from contextlib import closing
from datetime import datetime, timezone
from threading import RLock

from django.db import connections, transaction
from django.urls import reverse

from core.models import Student
from tower.models import HeroDefinition, PlayerHero, TowerPlayer
from tower.permissions import eligible_student_classes, managed_classes, wallet_students
from tower.services.collection import receive_copy

from . import conf
from .roster import character_catalogue
from .season import catalog
from .season.engine import (Engine, Problem, _check_uuid, body_hash, bump_revision, invalid, parse_instant,
                            problem_from_rule)
from .season.game import RuleError, compact
from .season.store import PostgresStore, SqliteStore, postgres_params

initialise = RLock()
PRACTICE_TEACHER_UUID = "b2d89cfd-43f5-3844-aae1-1e5094fce7f9"
_engines = {}


def season_store():
    """The season sits next to the portal's own data: a Postgres schema on dbug.ink, SQLite locally."""
    connection = connections["default"]
    if connection.vendor == "postgresql":
        return PostgresStore(postgres_params(connection.settings_dict), conf.season_schema())
    return SqliteStore(conf.season_dir() / "stub.sqlite3")


def _build_engine(store):
    heroes = character_catalogue()
    legendary = {slug: stats for slug, (_, rarity, stats) in heroes.items() if rarity == "legendary"}
    return Engine(
        None, conf.layout_path(), public_base=conf.public_base(), students={}, classes={}, characters=heroes,
        journal_seed=(), vault_catalogue=legendary, vault_fallback=None, store=store,
        portal_path=reverse("minecraft_student"), relink_each_login=conf.link_every_login(),
    )


def get_engine():
    store = season_store()
    with initialise:
        engine = _engines.get(store.key)
        if engine is None:
            engine = _engines[store.key] = _build_engine(store)
    engine.refresh()
    return engine


def reset_engines():
    """Forget cached engines (tests, or after the season store was removed)."""
    with initialise:
        engines = list(_engines.values())
        _engines.clear()
    for engine in engines:
        close = getattr(engine.store, "close_all", None)
        if close:
            close()


def student_key(pk):
    return f"stu-{pk}"


def allowed_groups(request):
    return managed_classes(request).filter(
        is_guest=False, tower_enabled=True, owner__is_active=True, owner__can_manage_tower=True,
    )


def current_group(engine):
    row = engine._one("SELECT class_id FROM stub_season WHERE id=1")
    return int(row["class_id"].removeprefix("class-")) if row else None


def practice_teacher(request, engine, uid):
    """Only the linked Teacher in the private practice season gets local testing tools."""
    if (str(uid) != PRACTICE_TEACHER_UUID or not conf.practice_tools()
            or request.META.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"}):
        return None
    row = engine._one(
        "SELECT p.id FROM stub_link l JOIN player p ON p.id=l.participant "
        "WHERE l.minecraft_uuid=? AND p.display_name='Teacher' AND p.status='ACTIVE'", (str(uid),)
    )
    if not row:
        return None
    student = Student.objects.filter(pk=int(row["id"].removeprefix("part-")), full_name="Teacher").first()
    if eligible_student_classes(student).filter(pk=current_group(engine)).exists():
        return row["id"]
    return None


def practice_grant(request, engine, uid, key, body):
    """One durable command receipt and one wallet entry, committed in the same transaction."""
    actor = practice_teacher(request, engine, uid)
    if not actor:
        raise Problem(403, "FORBIDDEN", "Выдавать Кубоиды может только Teacher на локальном стенде.")
    _check_uuid(key, "Idempotency-Key")
    key = key.lower()
    recipient, amount = body.get("participantId"), body.get("amount")
    if (body.keys() != {"action", "participantId", "amount"} or not isinstance(recipient, str)
            or type(amount) is not int or not 1 <= amount <= 2_147_483_647):
        raise invalid("Укажите участника и положительное целое количество Кубоидов до 2147483647.")
    fingerprint = body_hash(body)
    at = engine.now()
    try:
        with engine.game._transaction() as db:
            previous = db.execute(
                "SELECT body_hash, response FROM stub_command WHERE participant=? AND idem_key=?", (actor, key)
            ).fetchone()
            if previous:
                if previous["body_hash"] != fingerprint:
                    raise Problem(409, "IDEMPOTENCY_CONFLICT", "Ключ уже использован для другого действия.")
                return json.loads(previous["response"])
            if engine.phase(at)["mode"] not in {"development", "market"}:
                raise Problem(409, "PHASE_CLOSED", "Сезон не активен.")
            engine.game._settle(db, at)
            engine.game._player(db, actor)
            target = engine.game._player(db, recipient)
            engine.game._move_wallet(db, recipient, amount, at, f"practiceGrant:{actor}:{key}")
            bump_revision(db)
            receipt = {
                "commandId": key, "affectedTerritoryIds": [],
                "revision": int(db.execute("SELECT value FROM metadata WHERE key='stub_revision'").fetchone()[0]),
                "balance": engine.game._player(db, actor)["wallet"],
                "grantedBy": actor, "recipientId": recipient, "recipientBalance": target["wallet"] + amount,
                "amount": amount, "issuedAt": datetime.now(timezone.utc).isoformat(),
            }
            db.execute("INSERT INTO stub_command VALUES (?, ?, ?, ?, ?)",
                       (actor, key, fingerprint, compact(receipt), at))
            return receipt
    except RuleError as error:
        raise problem_from_rule(error) from None


PHASE_MODES = {"market": "Рынок", "development": "Развитие"}


def practice_phase(request, engine, uid, key, body):
    """Teacher switches the practice season between market and development by moving its clock forward
    to the next boundary, exactly like the teacher cabinet does. A replayed key returns the first receipt."""
    actor = practice_teacher(request, engine, uid)
    if not actor:
        raise Problem(403, "FORBIDDEN", "Переключать рынок и развитие может только Teacher на локальном стенде.")
    _check_uuid(key, "Idempotency-Key")
    key = key.lower()
    mode = body.get("mode")
    if body.keys() != {"action", "mode"} or mode not in PHASE_MODES:
        raise invalid("Укажите режим: market (рынок) или development (развитие).")
    fingerprint = body_hash(body)
    previous = engine._one("SELECT body_hash, response FROM stub_command WHERE participant=? AND idem_key=?",
                           (actor, key))
    if previous:
        if previous["body_hash"] != fingerprint:
            raise Problem(409, "IDEMPOTENCY_CONFLICT", "Ключ уже использован для другого действия.")
        return json.loads(previous["response"])
    current = engine.phase(engine.now())
    changed = current["mode"] != mode
    if changed:
        if current["mode"] not in PHASE_MODES or not current["nextTransitionAt"]:
            raise Problem(409, "PHASE_CLOSED", "Сезон не активен.")
        target = parse_instant(current["nextTransitionAt"])
        if engine.phase(target)["mode"] != mode:
            raise Problem(409, "PHASE_CLOSED", "Это был последний рынок: следующий шаг завершит сезон.",
                          "Завершение сезона выполняется только в кабинете учителя.")
        reconcile(engine)
        engine.set_clock(at=target, mode="frozen")
        engine.projection(engine.season_id)
    try:
        with engine.game._transaction() as db:
            if changed:
                bump_revision(db)
            receipt = {
                "commandId": key, "affectedTerritoryIds": [],
                "revision": int(db.execute("SELECT value FROM metadata WHERE key='stub_revision'").fetchone()[0]),
                "balance": engine.game._player(db, actor)["wallet"],
                "changed": changed, "phase": engine.phase(engine.now()),
                "issuedAt": datetime.now(timezone.utc).isoformat(),
            }
            db.execute("INSERT INTO stub_command VALUES (?, ?, ?, ?, ?)",
                       (actor, key, fingerprint, compact(receipt), engine.now()))
            return receipt
    except RuleError as error:
        raise problem_from_rule(error) from None


def require_group(request, pk):
    group = allowed_groups(request).filter(pk=pk).first()
    if group is None:
        raise Problem(403, "FORBIDDEN", "Этот класс недоступен для управления сезоном.")
    return group


def roster(group):
    return list(wallet_students(group).order_by("pk").values_list("pk", "full_name"))


def participants(engine):
    if not engine.season_id:
        return {}
    with closing(engine._connect()) as db:
        rows = db.execute(
            "SELECT id, status FROM player UNION ALL SELECT id, 'QUEUED' FROM pending_join"
        ).fetchall()
    return {int(row["id"].removeprefix("part-")): row["status"] for row in rows}


def sync_cards(engine, student_ids):
    """Reconcile complete collections, including changes committed while Paper was offline."""
    if not student_ids:
        return
    cards = PlayerHero.objects.filter(
        player__student_id__in=student_ids, assembled_at__isnull=False, hero_id__in=engine.characters,
    ).values_list("player__student_id", "hero_id")
    events = [(f"tower:{pk}:{slug}", student_key(pk), slug) for pk, slug in cards]
    if not events:
        return
    with engine._tx() as db:
        # The first import may predate the simulated clock, so t=0 is immediately eligible.
        db.executemany(
            "INSERT INTO stub_journal VALUES (?, ?, ?, 0) ON CONFLICT(event_id) DO NOTHING", events
        )


def sync_rewards(engine):
    """Recover a committed vault reward even when the Django process died before delivery."""
    with closing(engine._connect()) as db:
        candidates = db.execute(
            "SELECT participant, idem_key, response FROM stub_command "
            "WHERE response LIKE '%\"legendaryReward\"%' "
            "AND NOT EXISTS (SELECT 1 FROM stub_meta WHERE key='vault:' || participant || ':' || idem_key)"
        ).fetchall()
    pending = [(row, json.loads(row["response"])) for row in candidates]
    for row, response in pending:
        if not isinstance(response.get("legendaryReward"), dict):
            continue
        hero_id = response["legendaryReward"]["catalogCharacterId"]
        pk = int(row["participant"].removeprefix("part-"))
        with transaction.atomic():
            # Lock the student row first, as packs, the market and wallet changes do, so a vault reward
            # and a pack opening never update the same collection row at once.
            Student.objects.select_for_update().filter(pk=pk).first()
            player, _ = TowerPlayer.objects.select_for_update().get_or_create(student_id=pk)
            if not PlayerHero.objects.filter(
                player=player, hero_id=hero_id, assembled_at__isnull=False
            ).exists():
                receive_copy(player, HeroDefinition.objects.get(pk=hero_id))
        with engine._tx() as db:
            key = f"vault:{row['participant']}:{row['idem_key']}"
            db.execute("INSERT INTO stub_meta VALUES (?, ?) ON CONFLICT (key) DO NOTHING", (key, hero_id))


def reconcile(engine):
    with engine.lock:
        if engine.season_id:
            sync_rewards(engine)
            sync_cards(engine, participants(engine))


def launch(request, body, key):
    class_id = body.get("classId")
    if not isinstance(class_id, str) or not class_id.startswith("class-") or not class_id[6:].isdigit():
        raise invalid("Выберите класс.")
    group = require_group(request, int(class_id[6:]))
    engine = get_engine()
    with engine.lock:
        rows = roster(group)
        if not engine.season_id and not 1 <= len(rows) <= 40:
            raise Problem(409, "SEASON_FULL", "Для запуска выберите от 1 до 40 учеников.")
        engine.students.update({student_key(pk): (name, "student") for pk, name in rows})
        engine.classes[class_id] = [student_key(pk) for pk, _ in rows]
        if not engine.season_id:
            sync_cards(engine, [pk for pk, _ in rows])
        return engine.launch_class({"role": "staff"}, key, body)


def enroll(request, sid, body, key):
    engine = get_engine()
    with engine.lock:
        engine._require_season(sid)
        group = require_group(request, current_group(engine))
        candidates = {student_key(pk): name for pk, name in roster(group)}
        student = body.get("studentId")
        if not isinstance(student, str) or student not in candidates:
            raise Problem(403, "FORBIDDEN", "Сначала добавьте ученика в класс этого сезона.")
        engine.students[student] = (candidates[student], "student")
        sync_cards(engine, [int(student.removeprefix("stu-"))])
        return engine.enroll(sid, {"role": "staff"}, key, body)


def student_status(engine, student):
    if not engine.season_id:
        return {"state": "UNENROLLED"}
    with engine.lock:
        if student.pk not in participants(engine):
            return {"state": "UNENROLLED"}
        reconcile(engine)
        snapshot = engine._snapshot(engine.now())
        participant = catalog.participant_id(student_key(student.pk))
        stats = next((row for row in snapshot["players"] if row["id"] == participant), None)
        linked = engine._one("SELECT 1 FROM stub_link WHERE participant=?", (participant,))
        return {
            "state": stats["status"] if stats else "QUEUED",
            "linked": bool(linked),
            "hq": next((t["id"] for t in snapshot["territories"]
                        if t["is_hq"] and t["owner"] == participant), None),
            "cards": sum(c["player"] == participant for c in snapshot["characters"]),
        }
