"""The Paper endpoints use the service token. Portal actions use Django sessions."""

import hmac
import json
import os
from functools import wraps

from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from tower.collection_security import collection_unlocked_required
from tower.permissions import tower_student_required, tower_teacher_required

from . import service
from .season.engine import Problem, invalid
from .season.store import DATABASE_ERRORS


def payload(request):
    if len(request.body) > 65536:
        raise invalid("Слишком большой запрос.")
    try:
        body = json.loads(request.body)
    except (ValueError, UnicodeError):
        raise invalid("Требуется JSON.") from None
    if not isinstance(body, dict):
        raise invalid("Требуется объект JSON.")
    return body


def endpoint(view):
    @never_cache
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            status, data = view(request, *args, **kwargs)
            return JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})
        except Problem as error:
            return JsonResponse(error.body(), status=error.status, content_type="application/problem+json")
        except (DatabaseError, *DATABASE_ERRORS):
            error = Problem(503, "UNAVAILABLE", "База данных временно недоступна. Повторите запрос.")
            return JsonResponse(error.body(), status=503, content_type="application/problem+json")
    return wrapped


def require_paper_token(request):
    # A token pasted into the hosting dashboard may end with a space or a line break.
    expected = os.environ.get("DBUG_PLUGIN_TOKEN", "").strip()
    supplied = request.headers.get("Authorization", "")
    if len(expected) < 24 or not hmac.compare_digest(supplied.encode(), f"Bearer {expected}".encode()):
        raise Problem(401, "UNAUTHENTICATED", "Требуется токен игрового сервера.")


def paper(view):
    @csrf_exempt
    @endpoint
    @wraps(view)
    def wrapped(request, sid, **kwargs):
        require_paper_token(request)
        engine = service.get_engine()
        with engine.lock:
            engine._require_season(sid)
            return view(request, engine, sid, **kwargs)
    return wrapped


@csrf_exempt
@require_GET
@endpoint
def current_season(request):
    """Which season this portal runs, so a Paper server can be pointed at it without copying ids."""
    require_paper_token(request)
    engine = service.get_engine()
    with engine.lock:
        if not engine.season_id:
            raise Problem(404, "NOT_FOUND", "Сезон ещё не запущен.")
        return 200, {"seasonId": engine.season_id, "layoutId": engine.layout["layoutId"],
                     "phase": engine.phase(engine.now())}


@require_GET
@paper
def projection(request, engine, sid):
    service.reconcile(engine)
    return 200, engine.projection(sid)


@require_GET
@paper
def state(request, engine, sid, uid):
    service.reconcile(engine)
    data = engine.player_state(sid, str(uid))
    if service.practice_teacher(request, engine, uid):
        data["teacherTools"] = True
    return 200, data


@require_GET
@paper
def options(request, engine, sid, uid, tid):
    return 200, engine.territory_options(sid, str(uid), tid)


@require_POST
@paper
def quote(request, engine, sid, uid):
    body = payload(request)
    if not isinstance(body.get("territoryId"), str):
        raise invalid("Укажите участок.")
    return 201, engine.create_quote(sid, str(uid), body)


@require_POST
@paper
def command(request, engine, sid, uid):
    body = payload(request)
    if not isinstance(body.get("action"), str):
        raise invalid("Укажите действие.")
    if body["action"] == "practiceGrant":
        return 200, service.practice_grant(request, engine, uid, request.headers.get("Idempotency-Key"), body)
    if body["action"] == "practicePhase":
        return 200, service.practice_phase(request, engine, uid, request.headers.get("Idempotency-Key"), body)
    service.reconcile(engine)
    receipt = engine.execute_command(sid, str(uid), request.headers.get("Idempotency-Key"), body)
    if "legendaryReward" in receipt:
        service.sync_rewards(engine)
    return 200, receipt


@require_POST
@paper
def challenge(request, engine, sid, uid):
    return 201, engine.issue_link_challenge(sid, str(uid))


@require_POST
@tower_teacher_required
@endpoint
def launch(request):
    return service.launch(request, payload(request), request.headers.get("Idempotency-Key"))


@require_POST
@tower_teacher_required
@endpoint
def enroll(request, sid):
    return service.enroll(request, sid, payload(request), request.headers.get("Idempotency-Key"))


@require_POST
@tower_student_required
@collection_unlocked_required
@endpoint
def confirm(request, sid):
    session = {"studentId": service.student_key(request.tower_student.pk)}
    return 200, service.get_engine().confirm_link(sid, session, payload(request))
