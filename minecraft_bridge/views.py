"""Teacher preview and journal linking through the portal's existing access checks."""

import gzip
import uuid
from datetime import datetime

from django.contrib import messages
from django.http import HttpResponse, HttpResponseNotModified, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from tower.collection_security import collection_unlocked_required
from tower.permissions import tower_student_required, tower_teacher_required

from . import atlas, conf, service
from .season.catalog import DEFAULT_FIRST_MARKET, RULES_VERSION
from .season.engine import Problem, TZ, parse_instant

PHASES = {"development": "Развитие", "market": "Рынок", "finished": "Сезон завершён"}
STATES = {"ACTIVE": "В игре", "SPECTATOR": "Наблюдатель", "QUEUED": "В очереди"}


def teacher_action(request, engine):
    action = request.POST.get("action")
    key = request.POST.get("key")
    if action == "launch":
        body = {
            "classId": request.POST.get("classId"),
            "layoutId": engine.layout["layoutId"],
            "rulesVersion": RULES_VERSION,
            "firstMarketDate": request.POST.get("firstMarketDate"),
        }
        _, result = service.launch(request, body, key)
        return f"Класс на карте. Участников при запуске — {result['participantCount']}."
    if action == "enroll":
        status, _ = service.enroll(request, engine.season_id, {
            "studentId": request.POST.get("studentId"),
        }, key)
        return "Место зарезервировано до закрытия рынка." if status == 202 else "Штаб добавлен на карту."
    if action == "advance" and engine.season_id:
        service.require_group(request, service.current_group(engine))
        with engine.lock:
            next_at = engine.phase(engine.now())["nextTransitionAt"]
            if not next_at or request.POST.get("transition") != next_at:
                raise Problem(409, "PHASE_CLOSED", "Фаза уже сменилась. Обновите страницу.")
            service.reconcile(engine)
            engine.set_clock(at=parse_instant(next_at), mode="frozen")
            engine.projection(engine.season_id)
        return "Часы тестового сезона переведены вперёд."
    raise Problem(400, "INVALID_REQUEST", "Выберите действие.")


@require_http_methods(["GET", "POST"])
@tower_teacher_required
def teacher(request):
    engine = service.get_engine()
    if request.method == "POST":
        try:
            messages.success(request, teacher_action(request, engine))
        except Problem as error:
            messages.error(request, error.title)
        return redirect("minecraft_teacher")

    groups = list(service.allowed_groups(request))
    active_pk = service.current_group(engine)
    selected = str(active_pk or request.GET.get("class", ""))
    group = next((g for g in groups if str(g.pk) == selected), None)
    if group is None and groups and not active_pk:
        group = groups[0]
    if not group:
        return render(request, "minecraft_bridge/teacher.html", {"groups": []})
    members = service.roster(group)
    context = {
        "groups": groups, "group": group, "active": "tower", "counter": len(members),
        "first_market": DEFAULT_FIRST_MARKET, "key": uuid.uuid4(), "season": engine.season_id,
    }
    if not active_pk:
        sites = engine.layout["reserveSites"]
        context["preview"] = [
            (name, atlas.label(engine.layout, sites[i]["territoryId"]) if i < len(sites) else "Нет места")
            for i, (_, name) in enumerate(members)
        ]
    else:
        with engine.lock:
            service.reconcile(engine)
            at = engine.now()
            snap = engine._snapshot(at)
            statuses = service.participants(engine)
            phase = engine.phase(at)
            next_at = phase["nextTransitionAt"]
            hqs = {t["owner"]: t["id"] for t in snap["territories"] if t["is_hq"]}
            names = {int(p["id"].removeprefix("part-")): p["display_name"] for p in snap["players"]}
            names.update(members)
            context.update(
                counter=len(statuses), moment=datetime.fromtimestamp(at, TZ),
                phase=PHASES[phase["mode"]], window=phase["marketWindow"],
                transition=next_at, next_time=datetime.fromtimestamp(parse_instant(next_at), TZ) if next_at else None,
                candidates=[(pk, name) for pk, name in members if pk not in statuses],
                roster=[(names.get(pk, f"№ {pk}"), atlas.label(engine.layout, hqs.get(f"part-{pk}", "—")),
                         STATES[state]) for pk, state in statuses.items()],
            )
    return render(request, "minecraft_bridge/teacher.html", context)


@require_http_methods(["GET", "POST"])
@tower_student_required
@collection_unlocked_required
def student(request):
    engine = service.get_engine()
    student = request.tower_student
    if request.method == "POST":
        try:
            session = {"studentId": service.student_key(student.pk)}
            engine.confirm_link(engine.season_id, session, {"code": request.POST.get("code", "").strip()})
            messages.success(request, "Вход подтверждён. Вернитесь в Minecraft."
                             if conf.link_every_login() else "Аккаунт привязан. Вернитесь в Minecraft.")
        except Problem as error:
            messages.error(request, error.title)
        return redirect("minecraft_student")
    context = service.student_status(engine, student)
    context["hq"] = atlas.label(engine.layout, context.get("hq"))
    context["name"] = student.full_name
    context["every_login"] = conf.link_every_login()
    context["server_address"] = conf.server_address()
    return render(request, "minecraft_bridge/student.html", context)


# ------------------------------------------------------------------ land atlas
def _atlas_page(request, *, viewer, back, back_text, teacher):
    engine = service.get_engine()
    _, version = atlas.bundle()
    return render(request, "minecraft_bridge/atlas.html", {
        "back": back, "back_text": back_text, "teacher": teacher, "version": version,
        "assets": atlas.assets_version(),
        "guide": atlas.guide(engine), "viewer": viewer,
    })


def _atlas_state(request, viewer):
    since = request.GET.get("since", "")
    data = atlas.state(service.get_engine(), viewer, int(since) if since.isdigit() else None)
    return JsonResponse(data, json_dumps_params={"ensure_ascii": False})


def _atlas_data(request):
    body, etag = atlas.bundle()
    if request.headers.get("If-None-Match") == f'"{etag}"':
        return HttpResponseNotModified()
    if "gzip" in request.headers.get("Accept-Encoding", ""):
        response = HttpResponse(body, content_type="application/json")
        response["Content-Encoding"] = "gzip"
    else:
        response = HttpResponse(gzip.decompress(body), content_type="application/json")
    response["ETag"] = f'"{etag}"'
    response["Vary"] = "Accept-Encoding"
    return response


@require_GET
@tower_student_required
@collection_unlocked_required
def atlas_student(request):
    return _atlas_page(request, viewer=atlas.viewer_for_student(request.tower_student.pk),
                       back=reverse("tower:home"), back_text="Коллекционный журнал", teacher=False)


@require_GET
@tower_student_required
@collection_unlocked_required
def atlas_student_state(request):
    return _atlas_state(request, atlas.viewer_for_student(request.tower_student.pk))


@require_GET
@tower_student_required
@collection_unlocked_required
def atlas_student_data(request):
    return _atlas_data(request)


@require_GET
@tower_teacher_required
def atlas_teacher(request):
    return _atlas_page(request, viewer=None, back=reverse("minecraft_teacher"), back_text="Класс на карте",
                       teacher=True)


@require_GET
@tower_teacher_required
def atlas_teacher_state(request):
    return _atlas_state(request, None)


@require_GET
@tower_teacher_required
def atlas_teacher_data(request):
    return _atlas_data(request)
