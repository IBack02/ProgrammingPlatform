import hashlib
import hmac
import json
import logging
import random
import re
import time
import uuid
from functools import wraps
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.hashers import check_password, make_password
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, F, Max, Q, Sum
from django.db.models.deletion import ProtectedError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils import timezone as dj_tz
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from openai import OpenAIError


from .judge0_client import create_batch_submissions, wait_batch
from .theory_disclosures import normalize_theory_disclosures
from .ai_assist import (
    build_prompt_snapshot,
    call_openai_hint,
    sanitize_no_code,
    build_solution_prompt_snapshot,
    call_openai_solution,
    build_theory_material_prompt_snapshot,
    call_openai_theory_open_answers,
    call_openai_theory_material,
)
from .models import (
    ActivityAggregate,
    AiAssistMessage,
    ClassGroup,
    Session,
    SessionClass,
    SessionTask,
    Student,
    StudentClassMembership,
    StudentSession,
    StudentTaskProgress,
    Submission,
    TaskCodeFragment,
    TaskTestCase,
    Teacher,
    TheoryQuizChoice,
    TheoryQuizMatchPair,
    TheoryQuizModule,
    TheoryQuizQuestion,
    TheoryMaterialBlock,
    TheoryMaterialModule,
    StudentTheoryQuizAttempt,
    GameModule,
    GameRound,
    GameParticipant,
    MindRacePrompt,
    PeerAssessmentReview,
    TournamentQuestion,
    TournamentStage,

)
from .ui_translations import SUPPORTED_UI_LANGS, UI_TRANSLATIONS, get_ui_lang
from .security import (
    auth_version,
    clear_login_identity,
    client_ip,
    login_is_limited,
    login_retry_after,
    record_login_failure,
    request_is_limited,
)

PIN_RE = re.compile(r"^\d{6}$")
TEACHER_PASSWORD_RE = re.compile(r"^[\x21-\x7e]{6,15}$")
SUBMIT_COOLDOWN_SECONDS = 15
SESSION_STATUS_DRAFT = "draft"
SESSION_STATUS_RUNNING = "running"
SESSION_STATUS_STOPPED = "closed"
SESSION_STATUSES = {
    SESSION_STATUS_DRAFT,
    SESSION_STATUS_RUNNING,
    SESSION_STATUS_STOPPED,
}
GENERIC_LOGIN_ERROR = "invalid credentials"
DUMMY_PIN_HASH = make_password("not-a-valid-pin")
MAX_STUDENT_CODE_BYTES = int(getattr(settings, "MAX_STUDENT_CODE_BYTES", 100_000))

logger = logging.getLogger(__name__)


def _client_ip(request: HttpRequest) -> str:
    return client_ip(request)


def _login_rate_limited(kind: str, request: HttpRequest, identity: str) -> bool:
    return login_is_limited(kind, request, identity)


def _record_login_failure(kind: str, request: HttpRequest, identity: str) -> None:
    record_login_failure(kind, request, identity)


def _clear_login_failures(kind: str, request: HttpRequest, identity: str) -> None:
    clear_login_identity(kind, request, identity)


def _login_rate_limit_json(kind, request, identity) -> JsonResponse:
    retry_after = login_retry_after(kind, request, identity)
    response = JsonResponse({"ok": False, "error": "too many login attempts", "retry_after_seconds": retry_after}, status=429)
    response["Retry-After"] = str(retry_after)
    response["Cache-Control"] = "no-store"
    return response


def _login_rate_limit_page(kind, request, identity):
    retry_after = login_retry_after(kind, request, identity)
    translations = UI_TRANSLATIONS.get(get_ui_lang(request), UI_TRANSLATIONS["en"])
    response = render(request, f"core/{kind}_login.html", {
        "error": translations["login_locked_countdown"].replace("{seconds}", str(retry_after)),
        "retry_after_seconds": retry_after,
        "full_name": identity,
    }, status=429)
    response["Retry-After"] = str(retry_after)
    response["Cache-Control"] = "no-store"
    return response


def _json_body(request: HttpRequest) -> dict:
    try:
        raw = request.body.decode("utf-8") if request.body else "{}"
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _normalize_session_status_in(value: str) -> str:
    raw = (value or "").strip().lower()
    if raw == "stopped":
        return SESSION_STATUS_STOPPED
    return raw


def _normalize_session_status_out(value: str) -> str:
    raw = (value or "").strip().lower()
    if raw == SESSION_STATUS_STOPPED:
        return "stopped"
    return raw


def _clear_student_auth(request: HttpRequest) -> None:
    for key in [
        "student_id",
        "student_name",
        "student_class_id",
        "student_logged_in_at",
        "student_auth_version",
        "student_selected_session_id",
        "student_selected_class_id",
        "guest_lease_token",
        "tower_collection_access",
    ]:
        request.session.pop(key, None)


def _clear_teacher_auth(request: HttpRequest) -> None:
    for key in ["teacher_id", "teacher_name", "teacher_logged_in_at", "teacher_auth_version"]:
        request.session.pop(key, None)


def _get_logged_in_student(request: HttpRequest):
    student_id = request.session.get("student_id")
    class_id = request.session.get("student_class_id")
    if not student_id or not class_id:
        return None
    student = (
        Student.objects.select_related("class_group")
        .filter(id=student_id, class_group_id=class_id, is_active=True)
        .first()
    )
    session_version = request.session.get("student_auth_version")
    if not student or not session_version or not hmac.compare_digest(
        session_version,
        auth_version(student.pin_hash),
    ):
        _clear_student_auth(request)
        return None
    return student


def _student_id(request: HttpRequest):
    student = _get_logged_in_student(request)
    return student.id if student else None


def _teacher_id(request: HttpRequest):
    teacher = _get_logged_in_teacher(request)
    return teacher.id if teacher else None


def _get_student_from_session(request: HttpRequest):
    student = _get_logged_in_student(request)
    if not student:
        return None, None
    class_ids = _student_class_ids(student.id, primary_class_id=student.class_group_id)
    selected_class_id = request.session.get("student_selected_class_id")
    if selected_class_id not in class_ids:
        selected_class_id = student.class_group_id
    return student.id, selected_class_id


def _get_logged_in_teacher(request: HttpRequest):
    teacher_id = request.session.get("teacher_id")
    if not teacher_id:
        return None
    teacher = Teacher.objects.filter(id=teacher_id, is_active=True).first()
    session_version = request.session.get("teacher_auth_version")
    if not teacher or not session_version or not hmac.compare_digest(
        session_version,
        auth_version(teacher.pin_hash),
    ):
        _clear_teacher_auth(request)
        return None
    return teacher


def _teacher_api_unauthorized():
    return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)


def _internal_api_error(message: str = "internal server error"):
    logger.exception("API operation failed")
    return JsonResponse({"ok": False, "error": message}, status=500)


def _teacher_owned_class_ids(teacher: Teacher):
    return list(
        ClassGroup.objects.filter(owner=teacher).values_list("id", flat=True)
    )


def _require_class_owner_or_404(class_id: int, teacher: Teacher):
    return get_object_or_404(ClassGroup, id=class_id, owner=teacher)


def _require_session_owner_or_404(session_id: int, teacher: Teacher):
    return get_object_or_404(Session, id=session_id, author=teacher)


def _require_task_owner_or_404(task_id: int, teacher: Teacher):
    return get_object_or_404(SessionTask.objects.select_related("session"), id=task_id, session__author=teacher)


def _require_theory_module_owner_or_404(module_id: int, teacher: Teacher):
    return get_object_or_404(
        TheoryMaterialModule.objects.select_related("session"),
        id=module_id,
        session__author=teacher,
    )


def _require_theory_quiz_owner_or_404(module_id: int, teacher: Teacher):
    return get_object_or_404(
        TheoryQuizModule.objects.select_related("session"),
        id=module_id,
        session__author=teacher,
    )


def _student_background_urls() -> dict:
    # Serve the public Drive file itself: /thumbnail can return a reduced preview.
    drive_file_id = "1QOBJ300r04BRBxrKH95aviO0ig0MiJnj"
    background_url = f"https://drive.google.com/uc?export=view&id={drive_file_id}"
    return {
        "dashboard": background_url,
        "coding": background_url,
        "quiz": background_url,
        "theory": background_url,
    }


def _student_class_ids(student_id: int, *, primary_class_id: int | None = None) -> list[int]:
    class_ids = set(
        StudentClassMembership.objects.filter(student_id=student_id).values_list(
            "class_group_id", flat=True
        )
    )
    if primary_class_id:
        class_ids.add(primary_class_id)
    else:
        fallback = Student.objects.filter(id=student_id).values_list(
            "class_group_id", flat=True
        ).first()
        if fallback:
            class_ids.add(fallback)
    return sorted(class_ids)


def _student_session_class_id(
    session: Session,
    *,
    student_id: int,
    preferred_class_id: int | None = None,
) -> int | None:
    class_ids = _student_class_ids(student_id)
    available = set(
        SessionClass.objects.filter(
            session=session,
            class_group_id__in=class_ids,
        ).values_list("class_group_id", flat=True)
    )
    if preferred_class_id in available:
        return preferred_class_id
    return next((class_id for class_id in class_ids if class_id in available), None)


def _student_can_access_session(session: Session, *, class_id: int, student_id: int) -> bool:
    has_class = bool(
        _student_session_class_id(
            session,
            student_id=student_id,
            preferred_class_id=class_id,
        )
    )
    if not has_class:
        return False
    if session.status == SESSION_STATUS_DRAFT:
        return False
    if session.is_active_now():
        return True
    return StudentSession.objects.filter(student_id=student_id, session=session).exists()


def _student_accessible_sessions(*, class_id: int, student_id: int):
    """Sessions the student may open, in two queries instead of three per session.

    Same rules as ``_student_can_access_session``: a non-draft session of one
    of the student's classes that is running now or was already started.
    """
    class_ids = _student_class_ids(student_id)
    sessions = list(
        Session.objects
        .filter(allowed_classes__id__in=class_ids)
        .exclude(status=SESSION_STATUS_DRAFT)
        .distinct()
        # NULLS LAST keeps SQLite (dev) and Postgres (prod) in the same order.
        .order_by(F("starts_at").desc(nulls_last=True), "-created_at")
    )
    if not sessions:
        return []
    started = set(
        StudentSession.objects.filter(
            student_id=student_id,
            session_id__in=[session.id for session in sessions],
        ).values_list("session_id", flat=True)
    )
    return [session for session in sessions if session.is_active_now() or session.id in started]


def _resolve_student_portal_session(
    request: HttpRequest,
    *,
    class_id: int,
    student_id: int,
):
    sessions = _student_accessible_sessions(class_id=class_id, student_id=student_id)
    if not sessions:
        return None, []

    selected_raw = request.GET.get("session_id") or request.session.get("student_selected_session_id")
    selected = None
    if selected_raw is not None:
        try:
            selected_id = int(selected_raw)
            selected = next((s for s in sessions if s.id == selected_id), None)
        except (TypeError, ValueError):
            selected = None

    # Default to the lesson that is running now, not merely the newest one.
    session = selected or next((s for s in sessions if s.is_active_now()), sessions[0])
    request.session["student_selected_session_id"] = session.id
    request.session["student_selected_class_id"] = _student_session_class_id(
        session,
        student_id=student_id,
        preferred_class_id=request.session.get("student_selected_class_id") or class_id,
    )
    return session, sessions


def teacher_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not _get_logged_in_teacher(request):
            return redirect("/teacher/login/")
        return view_func(request, *args, **kwargs)

    return _wrapped


def _parse_dt_or_none(value: str):
    s = (value or "").strip()
    if not s:
        return None

    dt = parse_datetime(s)
    if dt is None:
        return None

    if dj_tz.is_naive(dt):
        dt = dj_tz.make_aware(dt, dj_tz.get_current_timezone())
    return dt


def _get_active_session_for_class(class_id: int):
    session = (
        Session.objects.filter(status=SESSION_STATUS_RUNNING, allowed_classes__id=class_id)
        .distinct()
        .order_by("-starts_at", "-created_at")
        .first()
    )
    if not session or not session.is_active_now():
        return None
    return session


def _get_or_create_student_session(student_id: int, session: Session):
    now = timezone.now()
    ss, created = StudentSession.objects.get_or_create(
        student_id=student_id,
        session=session,
        defaults={"started_at": now, "last_seen_at": now},
    )
    if not created:
        StudentSession.objects.filter(id=ss.id).update(last_seen_at=now)
        ss.last_seen_at = now
    return ss, now


def _get_or_create_progress(ss: StudentSession, task: SessionTask, now=None):
    now = now or timezone.now()
    progress, created = StudentTaskProgress.objects.get_or_create(
        student_session=ss,
        task=task,
        defaults={"status": StudentTaskProgress.Status.IN_PROGRESS, "opened_at": now},
    )
    if not created:
        changed = []
        if not progress.opened_at:
            progress.opened_at = now
            changed.append("opened_at")
        if progress.status == StudentTaskProgress.Status.NOT_STARTED:
            progress.status = StudentTaskProgress.Status.IN_PROGRESS
            changed.append("status")
        if changed:
            progress.save(update_fields=changed)
    return progress


def _unlock_hints_if_needed(progress: StudentTaskProgress, task: SessionTask, now):
    changed = []

    if task.hints_enabled and task.hint1_enabled and progress.attempts_failed >= max(1, int(task.hint1_unlock_attempts or 1)) and not progress.hint1_unlocked_at:
        progress.hint1_unlocked_at = now
        changed.append("hint1_unlocked_at")
    if task.hints_enabled and task.hint2_enabled and progress.attempts_failed >= max(1, int(task.hint2_unlock_attempts or 1)) and not progress.hint2_unlocked_at:
        progress.hint2_unlocked_at = now
        changed.append("hint2_unlocked_at")
    if task.hints_enabled and task.hint3_enabled and progress.attempts_failed >= max(1, int(task.hint3_unlock_attempts or 1)) and not progress.hint3_unlocked_at:
        progress.hint3_unlocked_at = now
        changed.append("hint3_unlocked_at")

    return changed


def _get_task_fragments(task: SessionTask):
    frags = list(
        TaskCodeFragment.objects.filter(task=task, is_active=True)
        .order_by("position", "id")
        .values("position", "code")
    )

    top = ""
    bottom = ""
    for f in frags:
        code = (f.get("code") or "").rstrip()
        if not code:
            continue
        if f.get("position") == TaskCodeFragment.Position.TOP:
            top += code + "\n"
        else:
            bottom += code + "\n"

    return top.rstrip("\n"), bottom.rstrip("\n")


def _join_code(top_block: str, user_code: str, bottom_block: str) -> str:
    parts = []
    if top_block.strip():
        parts.append(top_block.rstrip() + "\n")
    parts.append((user_code or "").rstrip() + "\n")
    if bottom_block.strip():
        parts.append(bottom_block.rstrip() + "\n")
    return "".join(parts)


def _inc_hint_counter(progress: StudentTaskProgress, level: int) -> None:
    ActivityAggregate.objects.get_or_create(progress=progress)

    if level == 1:
        ActivityAggregate.objects.filter(progress=progress).update(
            hint1_requests=F("hint1_requests") + 1
        )
    elif level == 2:
        ActivityAggregate.objects.filter(progress=progress).update(
            hint2_requests=F("hint2_requests") + 1
        )
    elif level == 3:
        ActivityAggregate.objects.filter(progress=progress).update(
            hint3_requests=F("hint3_requests") + 1
        )

def _serialize_class_group(class_group: ClassGroup):
    students = list(
        Student.objects.filter(class_groups=class_group, is_active=True)
        .distinct()
        .order_by("full_name")
        .values("id", "full_name")
    )
    return {
        "id": class_group.id,
        "name": class_group.name,
        "is_guest": class_group.is_guest,
        "guest_url": f"/guest/{class_group.guest_access_token}/" if class_group.is_guest else None,
        "guest_available": class_group.students.filter(is_active=True).filter(Q(guest_lease_expires_at__isnull=True) | Q(guest_lease_expires_at__lte=timezone.now())).count() if class_group.is_guest else None,
        "student_count": len(students),
        "students": students,
    }


def _serialize_student(student: Student):
    prefetched_memberships = getattr(student, "_prefetched_objects_cache", {}).get(
        "class_memberships"
    )
    if prefetched_memberships is None:
        class_groups = list(
            ClassGroup.objects.filter(student_memberships__student=student)
            .order_by("name", "id")
            .values("id", "name")
        )
    else:
        class_groups = sorted(
            [
                {
                    "id": membership.class_group_id,
                    "name": membership.class_group.name,
                }
                for membership in prefetched_memberships
            ],
            key=lambda row: (row["name"], row["id"]),
        )
    if student.class_group_id and not any(
        row["id"] == student.class_group_id for row in class_groups
    ):
        class_groups.append(
            {"id": student.class_group_id, "name": student.class_group.name}
        )
    return {
        "id": student.id,
        "full_name": student.full_name,
        "is_guest": student.class_group.is_guest,
        "class": {
            "id": student.class_group_id,
            "name": student.class_group.name if student.class_group_id else "",
        },
        "classes": class_groups,
        "class_ids": [row["id"] for row in class_groups],
        "is_active": student.is_active,
        "created_at": student.created_at.isoformat() if getattr(student, "created_at", None) else None,
    }


def _serialize_session(session: Session):
    class_links = list(
        SessionClass.objects.filter(session=session)
        .select_related("class_group")
        .order_by("class_group__name")
    )
    return {
        "id": session.id,
        "title": session.title,
        "description": session.description or "",
        "status": _normalize_session_status_out(session.status),
        "starts_at": session.starts_at.isoformat() if session.starts_at else None,
        "ends_at": session.ends_at.isoformat() if session.ends_at else None,
        "created_at": session.created_at.isoformat() if getattr(session, "created_at", None) else None,
        "class_group_ids": [x.class_group_id for x in class_links],
        "class_groups": [{"id": x.class_group_id, "name": x.class_group.name} for x in class_links],
        "tasks_count": SessionTask.objects.filter(session=session).count(),
        "student_sessions_count": StudentSession.objects.filter(session=session).count(),
        "is_active_now": session.is_active_now(),
        "author_id": session.author_id,
        "author_name": session.author.full_name if session.author_id else "",
        "is_shared_template": bool(session.is_shared_template),
        "source_session_id": session.source_session_id,
    }


def _serialize_task(task: SessionTask):
    return {
        "id": task.id,
        "session_id": task.session_id,
        "position": task.position,
        "title": task.title,
        "statement": task.statement or "",
        "constraints": task.constraints or "",
        "programming_language": task.programming_language,
        "hints_enabled": bool(task.hints_enabled),
        "hint1_enabled": bool(task.hint1_enabled),
        "hint2_enabled": bool(task.hint2_enabled),
        "hint3_enabled": bool(task.hint3_enabled),
        "hint1_unlock_attempts": int(task.hint1_unlock_attempts or 0),
        "hint2_unlock_attempts": int(task.hint2_unlock_attempts or 0),
        "hint3_unlock_attempts": int(task.hint3_unlock_attempts or 0),
        "created_at": task.created_at.isoformat() if getattr(task, "created_at", None) else None,
    }

def _serialize_testcase(tc: TaskTestCase):
    return {
        "id": tc.id,
        "task_id": tc.task_id,
        "ordinal": tc.ordinal,
        "stdin": tc.stdin or "",
        "expected_stdout": tc.expected_stdout or "",
        "is_visible": tc.is_visible,
    }


def _serialize_fragment(frag: TaskCodeFragment):
    return {
        "id": frag.id,
        "task_id": frag.task_id,
        "position": frag.position,
        "title": frag.title or "",
        "code": frag.code or "",
        "is_active": frag.is_active,
        "created_at": frag.created_at.isoformat() if getattr(frag, "created_at", None) else None,
    }

def _theory_media_error(block_type: str, content: str) -> str:
    if block_type not in {
        TheoryMaterialBlock.BlockType.IMAGE,
        TheoryMaterialBlock.BlockType.VIDEO,
        TheoryMaterialBlock.BlockType.ATTACHMENT,
    }:
        return ""

    parsed = urlparse(content)
    has_unsafe_chars = any(ord(char) < 32 or char in '"<>\\' for char in content)
    if has_unsafe_chars or parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        return "media content must be a valid HTTPS URL"

    if block_type == TheoryMaterialBlock.BlockType.VIDEO:
        hostname = (parsed.hostname or "").lower()
        allowed_hosts = {
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com",
            "youtu.be",
            "www.youtube-nocookie.com",
        }
        if hostname not in allowed_hosts:
            return "video content must be a YouTube HTTPS URL"

    if block_type == TheoryMaterialBlock.BlockType.ATTACHMENT:
        hostname = (parsed.hostname or "").lower()
        if hostname not in {"drive.google.com", "docs.google.com"}:
            return "attachment content must be a Google Drive HTTPS URL"

    return ""


def _serialize_theory_block(block: TheoryMaterialBlock, *, hide_spoiler=False):
    hidden = block.block_type == TheoryMaterialBlock.BlockType.HIDDEN_TEXT
    self_reveal = hidden and block.student_can_reveal
    return {
        "id": block.id,
        "ordinal": block.ordinal,
        "block_type": block.block_type,
        "heading_level": block.heading_level or "",
        # A student-controlled block is sent so the learner can open it privately.
        "content": "" if hide_spoiler and hidden and not self_reveal else block.content,
        "student_can_reveal": self_reveal,
    }


def _theory_block_student_reveal(data, block_type):
    """Validate the optional flag; it only applies to hidden text."""
    value = data.get("student_can_reveal", False)
    if type(value) is not bool:
        raise ValueError("student_can_reveal must be boolean")
    return value and block_type == TheoryMaterialBlock.BlockType.HIDDEN_TEXT


def _serialize_theory_module(module: TheoryMaterialModule):
    return {
        "id": module.id,
        "session_id": module.session_id,
        "module_type": "theory_material",
        "position": module.position,
        "title": module.title,
        "topic": module.topic,
        "ai_prompt": module.ai_prompt,
        "is_active": module.is_active,
        "blocks": [_serialize_theory_block(b) for b in module.blocks.all().order_by("ordinal", "id")],
    }


def _serialize_theory_quiz_choice(choice: TheoryQuizChoice):
    return {
        "id": choice.id,
        "ordinal": choice.ordinal,
        "text": choice.text,
        "is_correct": choice.is_correct,
    }


def _serialize_theory_quiz_pair(pair: TheoryQuizMatchPair):
    return {
        "id": pair.id,
        "ordinal": pair.ordinal,
        "left_text": pair.left_text,
        "right_text": pair.right_text,
    }


def _serialize_theory_quiz_question(question: TheoryQuizQuestion):
    return {
        "id": question.id,
        "ordinal": question.ordinal,
        "question_type": question.question_type,
        "prompt": question.prompt,
        "model_answer": question.model_answer,
        "accept_suitable_answer": question.accept_suitable_answer,
        "choices": [_serialize_theory_quiz_choice(x) for x in question.choices.all().order_by("ordinal", "id")],
        "pairs": [_serialize_theory_quiz_pair(x) for x in question.pairs.all().order_by("ordinal", "id")],
    }


def _serialize_theory_quiz_module(module: TheoryQuizModule):
    return {
        "id": module.id,
        "session_id": module.session_id,
        "module_type": "theory_quiz",
        "position": module.position,
        "title": module.title,
        "topic": module.topic,
        "instructions": module.instructions,
        "is_active": module.is_active,
        "questions": [
            _serialize_theory_quiz_question(q)
            for q in module.questions.all().order_by("ordinal", "id")
        ],
    }


def _is_module_position_taken(session: Session, position: int, *, skip_type: str = "", skip_id: int | None = None) -> bool:
    if SessionTask.objects.filter(session=session, position=position).exclude(
        id=skip_id if skip_type == "coding_task" else None
    ).exists():
        return True

    if TheoryMaterialModule.objects.filter(session=session, position=position).exclude(
        id=skip_id if skip_type == "theory_material" else None
    ).exists():
        return True

    if TheoryQuizModule.objects.filter(session=session, position=position).exclude(
        id=skip_id if skip_type == "theory_quiz" else None
    ).exists():
        return True

    if GameModule.objects.filter(session=session, position=position).exclude(
        id=skip_id if skip_type == "game" else None
    ).exists():
        return True

    return False


def _quiz_match_token(student_id: int, question_id: int, pair_id: int, side: str) -> str:
    payload = f"quiz-match|{student_id}|{question_id}|{pair_id}|{side}".encode("utf-8")
    return hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()[:32]

def _normalize_open_answer_text(value: str) -> str:
    return " ".join((value or "").strip().lower().split())


def _get_persisted_dashboard_class_id(request: HttpRequest) -> str:
    class_id = (request.GET.get("class_id") or "").strip()
    if class_id:
        request.session["dashboard_class_id"] = class_id
        request.session.modified = True
        return class_id
    return str(request.session.get("dashboard_class_id") or "")


def _parse_theory_quiz_question_payload(data: dict):
    question_type = (data.get("question_type") or "").strip()
    prompt = (data.get("prompt") or "").strip()
    model_answer = (data.get("model_answer") or "").strip()
    accept_suitable_answer = bool(data.get("accept_suitable_answer"))
    choices = data.get("choices") or []
    pairs = data.get("pairs") or []

    if question_type not in {
        TheoryQuizQuestion.QuestionType.SINGLE_CHOICE,
        TheoryQuizQuestion.QuestionType.OPEN_ANSWER,
        TheoryQuizQuestion.QuestionType.MATCHING,
    }:
        return None, JsonResponse({"ok": False, "error": "invalid question_type"}, status=400)

    if not prompt:
        return None, JsonResponse({"ok": False, "error": "prompt is required"}, status=400)

    parsed = {
        "question_type": question_type,
        "prompt": prompt,
        "model_answer": model_answer,
        "accept_suitable_answer": accept_suitable_answer,
        "choices": [],
        "pairs": [],
    }

    if question_type == TheoryQuizQuestion.QuestionType.SINGLE_CHOICE:
        if not isinstance(choices, list) or len(choices) < 2:
            return None, JsonResponse({"ok": False, "error": "single_choice requires at least 2 choices"}, status=400)

        correct_found = False
        for idx, item in enumerate(choices, start=1):
            text = (item.get("text") or "").strip() if isinstance(item, dict) else ""
            is_correct = bool(item.get("is_correct")) if isinstance(item, dict) else False
            if not text:
                return None, JsonResponse({"ok": False, "error": "each choice must have text"}, status=400)
            if is_correct:
                correct_found = True
            parsed["choices"].append({"ordinal": idx, "text": text, "is_correct": is_correct})

        if not correct_found:
            return None, JsonResponse({"ok": False, "error": "single_choice requires one correct choice"}, status=400)

    elif question_type == TheoryQuizQuestion.QuestionType.OPEN_ANSWER:
        if not model_answer:
            return None, JsonResponse({"ok": False, "error": "open_answer requires model_answer"}, status=400)

    elif question_type == TheoryQuizQuestion.QuestionType.MATCHING:
        if not isinstance(pairs, list) or len(pairs) < 2:
            return None, JsonResponse({"ok": False, "error": "matching requires at least 2 pairs"}, status=400)

        for idx, item in enumerate(pairs, start=1):
            if not isinstance(item, dict):
                return None, JsonResponse({"ok": False, "error": "invalid matching pair payload"}, status=400)
            left_text = (item.get("left_text") or "").strip()
            right_text = (item.get("right_text") or "").strip()
            if not left_text or not right_text:
                return None, JsonResponse({"ok": False, "error": "matching pairs require left_text and right_text"}, status=400)
            parsed["pairs"].append({"ordinal": idx, "left_text": left_text, "right_text": right_text})

    return parsed, None


def _to_positive_int(value, default):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return n if n > 0 else default


def _task_hints_from_payload(data: dict, defaults: SessionTask | None = None) -> dict:
    src = defaults
    hints_enabled = bool(data.get("hints_enabled")) if "hints_enabled" in data else (src.hints_enabled if src else False)
    hint1_enabled = bool(data.get("hint1_enabled")) if "hint1_enabled" in data else (src.hint1_enabled if src else True)
    hint2_enabled = bool(data.get("hint2_enabled")) if "hint2_enabled" in data else (src.hint2_enabled if src else True)
    hint3_enabled = bool(data.get("hint3_enabled")) if "hint3_enabled" in data else (src.hint3_enabled if src else True)

    hint1_unlock_attempts = _to_positive_int(
        data.get("hint1_unlock_attempts"),
        src.hint1_unlock_attempts if src else 2,
    )
    hint2_unlock_attempts = _to_positive_int(
        data.get("hint2_unlock_attempts"),
        src.hint2_unlock_attempts if src else 3,
    )
    hint3_unlock_attempts = _to_positive_int(
        data.get("hint3_unlock_attempts"),
        src.hint3_unlock_attempts if src else 3,
    )

    return {
        "hints_enabled": hints_enabled,
        "hint1_enabled": hint1_enabled,
        "hint2_enabled": hint2_enabled,
        "hint3_enabled": hint3_enabled,
        "hint1_unlock_attempts": hint1_unlock_attempts,
        "hint2_unlock_attempts": hint2_unlock_attempts,
        "hint3_unlock_attempts": hint3_unlock_attempts,
    }



def _authenticate_student(full_name: str, pin: str):
    candidates = list(
        Student.objects.select_related("class_group")
        .filter(full_name__iexact=full_name, is_active=True, class_group__is_guest=False)
        .order_by("id")[:21]
    )
    if not candidates:
        check_password(pin, DUMMY_PIN_HASH)
        return None
    matches = [student for student in candidates if student.check_pin(pin)]
    return matches[0] if len(matches) == 1 else None


def _authenticate_teacher(full_name: str, password: str):
    teacher = Teacher.objects.filter(full_name__iexact=full_name, is_active=True).first()
    if not teacher:
        check_password(password, DUMMY_PIN_HASH)
        return None
    return teacher if teacher.check_password(password) else None

# -------------------------
# Student auth API
# -------------------------

@require_POST
def student_login(request: HttpRequest):
    data = _json_body(request)
    full_name = (data.get("full_name") or "").strip()
    pin = str(data.get("pin") or "").strip()

    if not full_name or not pin or len(full_name) > 120:
        return JsonResponse({"ok": False, "error": "full_name and pin are required"}, status=400)
    if not PIN_RE.match(pin):
        return JsonResponse({"ok": False, "error": "pin must be 6 digits"}, status=400)
    if _login_rate_limited("student", request, full_name):
        return _login_rate_limit_json("student", request, full_name)

    student = _authenticate_student(full_name, pin)
    if not student:
        _record_login_failure("student", request, full_name)
        if _login_rate_limited("student", request, full_name):
            return _login_rate_limit_json("student", request, full_name)
        return JsonResponse({"ok": False, "error": GENERIC_LOGIN_ERROR}, status=401)

    _clear_login_failures("student", request, full_name)
    _clear_student_auth(request)
    request.session.cycle_key()
    request.session["student_id"] = student.id
    request.session["student_name"] = student.full_name
    request.session["student_class_id"] = student.class_group_id
    request.session["student_logged_in_at"] = timezone.now().isoformat()
    request.session["student_auth_version"] = auth_version(student.pin_hash)

    return JsonResponse({
        "ok": True,
        "student": {
            "id": student.id,
            "full_name": student.full_name,
            "class": {"id": student.class_group_id, "name": student.class_group.name},
        },
    })


@require_POST
def student_logout(request: HttpRequest):
    request.session.flush()
    return JsonResponse({"ok": True})


@require_GET
def student_me(request: HttpRequest):
    student_id = _student_id(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    student = (
        Student.objects.select_related("class_group")
        .filter(id=student_id, is_active=True)
        .first()
    )
    if not student:
        request.session.flush()
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    return JsonResponse({
        "ok": True,
        "student": {
            "id": student.id,
            "full_name": student.full_name,
            "class": {"id": student.class_group_id, "name": student.class_group.name},
        },
    })


# -------------------------
# Student session/task API
# -------------------------

@require_GET
def student_active_session(request: HttpRequest):
    student_id = _student_id(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    class_id = request.session.get("student_class_id")
    if not class_id:
        return JsonResponse({"ok": False, "error": "invalid session"}, status=401)

    session, sessions = _resolve_student_portal_session(
        request,
        class_id=class_id,
        student_id=student_id,
    )
    if not session:
        return JsonResponse(
            {"ok": True, "active": False, "message": "No available sessions"},
            status=200,
        )

    class_id = _student_session_class_id(
        session,
        student_id=student_id,
        preferred_class_id=request.session.get("student_selected_class_id") or class_id,
    )
    if not class_id:
        return JsonResponse({"ok": False, "error": "session is not accessible"}, status=403)
    request.session["student_selected_class_id"] = class_id

    ss, _ = _get_or_create_student_session(student_id, session)

    coding_tasks = list(
        SessionTask.objects.filter(session=session)
        .order_by("position", "id")
        .values("id", "position", "title")
    )
    theory_modules = list(
        TheoryMaterialModule.objects.filter(session=session, is_active=True)
        .order_by("position", "id")
        .values("id", "position", "title")
    )
    theory_quizzes = list(
        TheoryQuizModule.objects.filter(session=session, is_active=True)
        .order_by("position", "id")
        .values("id", "position", "title")
    )
    game_modules = list(
        GameModule.objects.filter(session=session, is_active=True)
        .order_by("position", "id")
        .values("id", "position", "title")
    )
    latest_game_rounds = {}
    for game_round in GameRound.objects.filter(
        module_id__in=[row["id"] for row in game_modules],
        class_group_id=class_id,
    ).order_by("module_id", "-run_number", "-id"):
        latest_game_rounds.setdefault(game_round.module_id, game_round)
    game_participants = {
        row.round_id: row
        for row in GameParticipant.objects.filter(
            round_id__in=[row.id for row in latest_game_rounds.values()],
            student_id=student_id,
        )
    }

    progress_qs = StudentTaskProgress.objects.filter(student_session=ss).values(
        "task_id", "status", "attempts_total", "attempts_failed"
    )
    progress_map = {p["task_id"]: p for p in progress_qs}

    tasks_out = []

    for t in coding_tasks:
        p = progress_map.get(t["id"])
        tasks_out.append(
            {
                "id": t["id"],
                "position": t["position"],
                "title": t["title"],
                "module_type": "coding_task",
                "progress": p or {
                    "status": "not_started",
                    "attempts_total": 0,
                    "attempts_failed": 0,
                },
            }
        )

    for m in theory_modules:
        tasks_out.append(
            {
                "id": m["id"],
                "position": m["position"],
                "title": m["title"],
                "module_type": "theory_material",
                "progress": {
                    "status": "not_started",
                    "attempts_total": 0,
                    "attempts_failed": 0,
                },
            }
        )

    for q in theory_quizzes:
        tasks_out.append(
            {
                "id": q["id"],
                "position": q["position"],
                "title": q["title"],
                "module_type": "theory_quiz",
                "progress": {
                    "status": "not_started",
                    "attempts_total": 0,
                    "attempts_failed": 0,
                },
            }
        )

    for game in game_modules:
        latest_round = latest_game_rounds.get(game["id"])
        participant = game_participants.get(latest_round.id) if latest_round else None
        status = "not_started"
        if participant:
            status = "solved" if participant.finish_place else "in_progress"
        tasks_out.append(
            {
                "id": game["id"],
                "position": game["position"],
                "title": game["title"],
                "module_type": "game",
                "progress": {
                    "status": status,
                    "attempts_total": participant.correct_answers if participant else 0,
                    "attempts_failed": participant.wrong_answers if participant else 0,
                },
            }
        )

    tasks_out.sort(key=lambda x: (x["position"], x["module_type"], x["id"]))

    return JsonResponse(
        {
            "ok": True,
            "active": True,
            "session": {
                "id": session.id,
                "title": session.title,
                "description": session.description,
                "starts_at": session.starts_at.isoformat() if session.starts_at else None,
                "ends_at": session.ends_at.isoformat() if session.ends_at else None,
            },
            "sessions": [
                {
                    "id": s.id,
                    "title": s.title,
                    "status": _normalize_session_status_out(s.status),
                    "starts_at": s.starts_at.isoformat() if s.starts_at else None,
                    "ends_at": s.ends_at.isoformat() if s.ends_at else None,
                    "is_active_now": s.is_active_now(),
                }
                for s in sessions
            ],
            "tasks": tasks_out,
        }
    )



@require_GET
def student_task_detail(request: HttpRequest, task_id: int):
    student_id, class_id = _get_student_from_session(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    task = get_object_or_404(SessionTask.objects.select_related("session"), id=task_id)
    session = task.session
    if not _student_can_access_session(session, class_id=class_id, student_id=student_id):
        return JsonResponse({"ok": False, "error": "session is not accessible"}, status=403)

    ss, now = _get_or_create_student_session(student_id, session)
    progress = _get_or_create_progress(ss, task, now)
    from tower.services.companion_sources import record_learning_visit
    record_learning_visit(student_id=student_id, module=task, module_type="coding_task")
    read_only_mode = bool(
        progress.status == StudentTaskProgress.Status.SOLVED and progress.locked_after_solve
    )
    readonly_code = ""
    if read_only_mode:
        accepted = (
            Submission.objects
            .filter(progress=progress, verdict=Submission.Verdict.ACCEPTED)
            .order_by("-attempt_no")
            .first()
        )
        latest = accepted or Submission.objects.filter(progress=progress).order_by("-attempt_no").first()
        readonly_code = (latest.code if latest else "") or ""

    visible_tests = list(
        TaskTestCase.objects.filter(task=task, is_visible=True)
        .order_by("ordinal")
        .values("ordinal", "stdin", "expected_stdout")
    )
    top_frag, bottom_frag = _get_task_fragments(task)

    return JsonResponse(
        {
            "ok": True,
            "locked": False,
            "read_only_mode": read_only_mode,
            "readonly_code": readonly_code,
            "task": {
                "id": task.id,
                "position": task.position,
                "title": task.title,
                "statement": task.statement,
                "constraints": task.constraints,
                "programming_language": task.programming_language,
            },
            "progress": {
                "status": progress.status,
                "attempts_total": progress.attempts_total,
                "attempts_failed": progress.attempts_failed,
                "hint1_available": bool(task.hints_enabled and task.hint1_enabled and progress.hint1_unlocked_at),
                "hint2_available": bool(task.hints_enabled and task.hint2_enabled and progress.hint2_unlocked_at),
                "hint3_available": bool(task.hints_enabled and task.hint3_enabled and progress.hint3_unlocked_at),
            },
            "visible_testcases": visible_tests,
            "code_fragments": {
                "top": top_frag,
                "bottom": bottom_frag,
            },
        }
    )
@require_GET
def student_theory_module_detail(request: HttpRequest, module_id: int):
    student_id, class_id = _get_student_from_session(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    module = get_object_or_404(
        TheoryMaterialModule.objects.select_related("session").prefetch_related("blocks"),
        id=module_id,
        is_active=True,
    )
    session = module.session
    if not _student_can_access_session(session, class_id=class_id, student_id=student_id):
        return JsonResponse({"ok": False, "error": "session is not accessible"}, status=403)

    _get_or_create_student_session(student_id, session)
    from tower.services.companion_sources import record_learning_visit
    record_learning_visit(student_id=student_id, module=module, module_type="theory_material")

    from tower.services.rewards import learning_reward
    learning_reward(student_id=student_id,
        class_id=_student_session_class_id(session, student_id=student_id, preferred_class_id=class_id),
        session_id=session.pk, event="page", resource_id=module.pk, title=module.title)

    return JsonResponse({
        "ok": True,
        "module": {
            "id": module.id,
            "position": module.position,
            "title": module.title,
            "topic": module.topic,
            "module_type": "theory_material",
            "blocks": [
                _serialize_theory_block(b, hide_spoiler=True)
                for b in module.blocks.all().order_by("ordinal", "id")
            ],
        },
    })


def _public_quiz_questions(module, student_id):
    questions_out = []
    for question in module.questions.all().order_by("ordinal", "id"):
        row = {
            "id": question.id,
            "ordinal": question.ordinal,
            "question_type": question.question_type,
            "prompt": question.prompt,
        }

        if question.question_type == TheoryQuizQuestion.QuestionType.SINGLE_CHOICE:
            row["choices"] = [
                {
                    "id": choice.id,
                    "ordinal": choice.ordinal,
                    "text": choice.text,
                }
                for choice in question.choices.all().order_by("ordinal", "id")
            ]
        elif question.question_type == TheoryQuizQuestion.QuestionType.MATCHING:
            left_items = []
            right_items = []
            for pair in question.pairs.all().order_by("ordinal", "id"):
                left_items.append({
                    "id": _quiz_match_token(student_id, question.id, pair.id, "left"),
                    "text": pair.left_text,
                })
                right_items.append({
                    "id": _quiz_match_token(student_id, question.id, pair.id, "right"),
                    "text": pair.right_text,
                })
            random.shuffle(right_items)
            row["left_items"] = left_items
            row["right_items"] = right_items

        questions_out.append(row)

    return questions_out


class TheoryQuizGradingUnavailable(RuntimeError):
    pass


def _theory_quiz_unavailable_response(request):
    return JsonResponse({
        "ok": False, "error": UI_TRANSLATIONS[get_ui_lang(request)]["quiz_grading_unavailable"],
    }, status=503)


def _grade_theory_quiz(module, answers, student_id):
    results = []
    pending = []

    for question in module.questions.all():
        answer_key = str(question.id)
        student_value = answers.get(answer_key)
        is_correct = False
        feedback = ""

        if question.question_type == TheoryQuizQuestion.QuestionType.SINGLE_CHOICE:
            try:
                selected_id = int(student_value)
            except (TypeError, ValueError):
                selected_id = None
            correct_choice = next((choice for choice in question.choices.all() if choice.is_correct), None)
            is_correct = bool(correct_choice and selected_id == correct_choice.id)
            feedback = "" if is_correct else "Incorrect choice."

        elif question.question_type == TheoryQuizQuestion.QuestionType.MATCHING:
            submitted_map = student_value if isinstance(student_value, dict) else {}
            expected_map = {
                _quiz_match_token(student_id, question.id, pair.id, "left"):
                _quiz_match_token(student_id, question.id, pair.id, "right")
                for pair in question.pairs.all()
            }
            clean_submitted_map = {
                str(left): str(right)
                for left, right in submitted_map.items()
                if isinstance(left, str) and isinstance(right, str)
            }
            is_correct = bool(expected_map) and clean_submitted_map == expected_map
            feedback = "" if is_correct else "Some matches are incorrect."

        elif question.question_type == TheoryQuizQuestion.QuestionType.OPEN_ANSWER:
            student_answer = student_value.strip() if isinstance(student_value, str) else ""
            model_answer = (question.model_answer or "").strip()
            if student_answer and _normalize_open_answer_text(student_answer) == _normalize_open_answer_text(model_answer):
                is_correct = True
                feedback = ""
            elif student_answer and model_answer:
                pending.append({
                    "question_id": question.id,
                    "prompt": question.prompt,
                    "model_answer": model_answer,
                    "student_answer": student_answer,
                    "accept_suitable_answer": question.accept_suitable_answer,
                })
            else:
                is_correct = False
                feedback = "Answer is required."

        results.append({
            "question_id": question.id,
            "ordinal": question.ordinal,
            "question_type": question.question_type,
            "is_correct": is_correct,
            "feedback": feedback,
        })

    if pending:
        try:
            evaluations = call_openai_theory_open_answers(
                session=module.session, module_title=module.title, questions=pending,
            )
        except (OpenAIError, RuntimeError, ValueError) as exc:
            logger.warning(
                "Theory quiz %s: failed to grade %s open answers (%s)", module.pk, len(pending), type(exc).__name__,
            )
            raise TheoryQuizGradingUnavailable from exc
        for row in results:
            evaluation = evaluations.get(row["question_id"])
            if evaluation is not None:
                row.update(is_correct=evaluation.is_correct, feedback=evaluation.feedback.strip())

    total_questions = len(results)
    correct_answers = sum(row["is_correct"] for row in results)
    score_percent = round((correct_answers * 100.0 / total_questions), 2) if total_questions > 0 else 0.0

    return results, correct_answers, total_questions, score_percent


@require_GET
def student_theory_quiz_detail(request: HttpRequest, module_id: int):
    student_id, class_id = _get_student_from_session(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    module = get_object_or_404(
        TheoryQuizModule.objects.select_related("session").prefetch_related("questions__choices", "questions__pairs"),
        id=module_id,
        is_active=True,
    )
    session = module.session
    if not _student_can_access_session(session, class_id=class_id, student_id=student_id):
        return JsonResponse({"ok": False, "error": "session is not accessible"}, status=403)

    ss, _ = _get_or_create_student_session(student_id, session)
    from tower.services.companion_sources import record_learning_visit
    record_learning_visit(student_id=student_id, module=module, module_type="theory_quiz")
    last_attempt = (
        StudentTheoryQuizAttempt.objects.filter(student_session=ss, module=module)
        .order_by("-attempt_no")
        .first()
    )

    questions_out = _public_quiz_questions(module, student_id)

    return JsonResponse({
        "ok": True,
        "module": {
            "id": module.id,
            "position": module.position,
            "title": module.title,
            "topic": module.topic,
            "instructions": module.instructions,
            "module_type": "theory_quiz",
            "questions": questions_out,
        },
        "last_attempt": {
            "attempt_no": last_attempt.attempt_no,
            "score_percent": float(last_attempt.score_percent),
            "correct_answers": last_attempt.correct_answers,
            "total_questions": last_attempt.total_questions,
            "result_json": last_attempt.result_json,
        } if last_attempt else None,
    })


@require_POST
def student_theory_quiz_submit(request: HttpRequest, module_id: int):
    student_id, class_id = _get_student_from_session(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    module = get_object_or_404(
        TheoryQuizModule.objects.select_related("session").prefetch_related("questions__choices", "questions__pairs"),
        id=module_id,
        is_active=True,
    )
    session = module.session
    if not _student_can_access_session(session, class_id=class_id, student_id=student_id):
        return JsonResponse({"ok": False, "error": "session is not accessible"}, status=403)

    if request_is_limited(
        "theory_quiz_submit",
        str(student_id),
        limit=int(getattr(settings, "STUDENT_QUIZ_HOURLY_LIMIT", 30)),
        window_seconds=3600,
    ):
        response = JsonResponse(
            {"ok": False, "error": "quiz submission limit exceeded"},
            status=429,
        )
        response["Retry-After"] = "3600"
        return response

    data = _json_body(request)
    answers = data.get("answers") or {}
    if not isinstance(answers, dict):
        return JsonResponse({"ok": False, "error": "answers must be an object"}, status=400)

    try:
        results, correct_answers, total_questions, score_percent = _grade_theory_quiz(module, answers, student_id)
    except TheoryQuizGradingUnavailable:
        return _theory_quiz_unavailable_response(request)

    ss, _ = _get_or_create_student_session(student_id, session)
    with transaction.atomic():
        StudentSession.objects.select_for_update().only("pk").get(pk=ss.pk)
        previous = StudentTheoryQuizAttempt.objects.filter(student_session=ss, module=module)
        next_attempt_no = (previous.aggregate(last=Max("attempt_no"))["last"] or 0) + 1
        attempt = previous.create(
            student_session=ss,
            module=module,
            attempt_no=next_attempt_no,
            score_percent=score_percent,
            correct_answers=correct_answers,
            total_questions=total_questions,
            answers_json=answers,
            result_json={"results": results},
        )

    if total_questions and correct_answers == total_questions:
        from tower.services.rewards import learning_reward
        learning_reward(student_id=student_id,
            class_id=_student_session_class_id(session, student_id=student_id, preferred_class_id=class_id),
            session_id=session.pk, event="quiz", resource_id=module.pk, title=module.title)

    return JsonResponse({
        "ok": True,
        "attempt": {
            "id": attempt.id,
            "attempt_no": attempt.attempt_no,
            "score_percent": float(attempt.score_percent),
            "correct_answers": attempt.correct_answers,
            "total_questions": attempt.total_questions,
            "results": results,
        },
    })



@require_POST
def student_submit(request: HttpRequest, task_id: int):
    student_id, class_id = _get_student_from_session(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    task = get_object_or_404(SessionTask.objects.select_related("session"), id=task_id)
    session = task.session
    if not _student_can_access_session(session, class_id=class_id, student_id=student_id):
        return JsonResponse({"ok": False, "error": "session is not accessible"}, status=403)

    data = _json_body(request)
    user_code = (data.get("code") or "").rstrip()
    if not user_code:
        return JsonResponse({"ok": False, "error": "code is required"}, status=400)
    if len(user_code.encode("utf-8")) > MAX_STUDENT_CODE_BYTES:
        return JsonResponse({"ok": False, "error": "code is too large"}, status=413)

    if request_is_limited(
        "judge0_submit",
        str(student_id),
        limit=int(getattr(settings, "STUDENT_SUBMIT_HOURLY_LIMIT", 120)),
        window_seconds=3600,
    ):
        response = JsonResponse(
            {"ok": False, "error": "submission limit exceeded"},
            status=429,
        )
        response["Retry-After"] = "3600"
        return response

    testcases = list(
        TaskTestCase.objects.filter(task=task)
        .order_by("ordinal")
        .values("ordinal", "stdin", "expected_stdout")
    )
    if not testcases:
        return JsonResponse({"ok": False, "error": "No testcases configured for this task"}, status=500)

    ss, _ = _get_or_create_student_session(student_id, session)
    progress = _get_or_create_progress(ss, task)
    code_hash = hashlib.sha256(user_code.encode("utf-8")).hexdigest()

    with transaction.atomic():
        progress = StudentTaskProgress.objects.select_for_update().get(id=progress.id)
        now = timezone.now()

        if progress.status == StudentTaskProgress.Status.SOLVED and progress.locked_after_solve:
            return JsonResponse({"ok": True, "locked": True, "message": "Task already solved"}, status=200)

        if progress.last_submit_at:
            delta = (now - progress.last_submit_at).total_seconds()
            if delta < SUBMIT_COOLDOWN_SECONDS:
                wait_seconds = max(1, int(SUBMIT_COOLDOWN_SECONDS - delta))
                response = JsonResponse(
                    {"ok": False, "error": f"Too frequent submits. Wait {wait_seconds}s"},
                    status=429,
                )
                response["Retry-After"] = str(wait_seconds)
                return response

        if progress.last_code_hash and progress.last_code_hash == code_hash:
            return JsonResponse(
                {"ok": False, "error": "No changes in code since last submit"},
                status=400,
            )

        progress.attempts_total += 1
        attempt_no = progress.attempts_total
        progress.last_submit_at = now
        progress.last_code_hash = code_hash
        progress.save(
            update_fields=["attempts_total", "last_submit_at", "last_code_hash"]
        )

    top_frag, bottom_frag = _get_task_fragments(task)
    final_code = _join_code(top_frag, user_code, bottom_frag)

    # One deadline for the whole Judge0 round trip. Without it a slow checker
    # (25 s POST + 30 s polling + 25 s GET) outlived the gunicorn worker
    # timeout and the student got a 502 with the attempt already counted.
    deadline = time.monotonic() + float(getattr(settings, "JUDGE0_SUBMIT_BUDGET_SECONDS", 20))
    judge_failed = False
    tokens = []
    try:
        tokens = create_batch_submissions(
            final_code,
            testcases,
            programming_language=task.programming_language,
            timeout=min(10.0, deadline - time.monotonic()),
        )
        results = wait_batch(tokens, poll_interval=0.9, deadline=deadline)
    except Exception:
        logger.warning("Judge0 check failed for task %s", task.id, exc_info=True)
        judge_failed = True
        results = []

    from .submission_results import summarize_results
    test_results, passed, verdict, stdout_last, stderr_last = summarize_results(testcases, results, tokens, judge_failed)

    if judge_failed or any(row["verdict"] == "unavailable" for row in test_results):
        # The checker, not the student, failed: give the attempt back so the
        # same code can be resubmitted and hints/attempt counters stay honest.
        with transaction.atomic():
            progress = StudentTaskProgress.objects.select_for_update().get(id=progress.id)
            if progress.attempts_total == attempt_no:
                progress.attempts_total = max(0, attempt_no - 1)
                progress.last_code_hash = ""
                progress.last_submit_at = None
                progress.save(update_fields=["attempts_total", "last_code_hash", "last_submit_at"])
        response = JsonResponse(
            {
                "ok": False,
                "retryable": True,
                "error": UI_TRANSLATIONS[get_ui_lang(request)]["judge_unavailable_retry"],
            },
            status=503,
        )
        response["Retry-After"] = "30"
        return response

    with transaction.atomic():
        progress = StudentTaskProgress.objects.select_for_update().get(id=progress.id)
        changed = []
        completed_at = timezone.now()

        if verdict == Submission.Verdict.ACCEPTED:
            progress.status = StudentTaskProgress.Status.SOLVED
            progress.solved_at = completed_at
            progress.locked_after_solve = True
            changed.extend(["status", "solved_at", "locked_after_solve"])
        else:
            progress.attempts_failed += 1
            changed.append("attempts_failed")
            changed.extend(_unlock_hints_if_needed(progress, task, completed_at))

        if changed:
            progress.save(update_fields=list(dict.fromkeys(changed)))

        sub = Submission.objects.create(
            progress=progress,
            attempt_no=attempt_no,
            code=user_code,
            verdict=verdict,
            stdout=stdout_last,
            stderr=stderr_last,
            passed_tests=passed,
            total_tests=len(testcases),
            test_results=test_results,
            executed_code=final_code,
            programming_language=task.programming_language,
        )

        if verdict == Submission.Verdict.ACCEPTED:
            from tower.services.rewards import learning_reward
            learning_reward(student_id=student_id,
                class_id=_student_session_class_id(session, student_id=student_id, preferred_class_id=class_id),
                session_id=session.pk, event="task", resource_id=task.pk, title=task.title)

    return JsonResponse(
        {
            "ok": True,
            "submission": {
                "id": sub.id,
                "attempt_no": sub.attempt_no,
                "verdict": sub.verdict,
                "stdout": sub.stdout,
                "stderr": sub.stderr,
                "passed_tests": sub.passed_tests,
                "total_tests": sub.total_tests,
            },
            "progress": {
                "status": progress.status,
                "attempts_total": progress.attempts_total,
                "attempts_failed": progress.attempts_failed,
                "hint1_available": bool(
                    task.hints_enabled and task.hint1_enabled and progress.hint1_unlocked_at
                ),
                "hint2_available": bool(
                    task.hints_enabled and task.hint2_enabled and progress.hint2_unlocked_at
                ),
                "hint3_available": bool(
                    task.hints_enabled and task.hint3_enabled and progress.hint3_unlocked_at
                ),
            },
        }
    )



@require_http_methods(["GET", "POST"])
def student_hint_level(request: HttpRequest, task_id: int, level: int):
    student_id, class_id = _get_student_from_session(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    if level not in (1, 2, 3):
        return JsonResponse({"ok": False, "error": "invalid level"}, status=400)

    task = get_object_or_404(SessionTask.objects.select_related("session"), id=task_id)
    session = task.session
    if not _student_can_access_session(session, class_id=class_id, student_id=student_id):
        return JsonResponse({"ok": False, "error": "session is not accessible"}, status=403)

    now = timezone.now()
    ss, _ = StudentSession.objects.get_or_create(
        student_id=student_id,
        session=session,
        defaults={"started_at": now, "last_seen_at": now},
    )
    StudentSession.objects.filter(id=ss.id).update(last_seen_at=now)

    progress, _ = StudentTaskProgress.objects.get_or_create(
        student_session=ss,
        task=task,
        defaults={"status": StudentTaskProgress.Status.IN_PROGRESS, "opened_at": now},
    )

    if not task.hints_enabled:
        return JsonResponse({"ok": False, "error": "hints are disabled for this task"}, status=403)
    if level == 1 and not task.hint1_enabled:
        return JsonResponse({"ok": False, "error": "hint level 1 is disabled for this task"}, status=403)
    if level == 2 and not task.hint2_enabled:
        return JsonResponse({"ok": False, "error": "hint level 2 is disabled for this task"}, status=403)
    if level == 3 and not task.hint3_enabled:
        return JsonResponse({"ok": False, "error": "hint level 3 is disabled for this task"}, status=403)

    if level == 1 and progress.attempts_failed < max(1, int(task.hint1_unlock_attempts or 1)):
        return JsonResponse({"ok": False, "error": "hint level 1 not available yet"}, status=403)
    if level == 2 and progress.attempts_failed < max(1, int(task.hint2_unlock_attempts or 1)):
        return JsonResponse({"ok": False, "error": "hint level 2 not available yet"}, status=403)
    if level == 3 and progress.attempts_failed < max(1, int(task.hint3_unlock_attempts or 1)):
        return JsonResponse({"ok": False, "error": "hint level 3 not available yet"}, status=403)

    if request.method == "GET":
        cached_text = {
            1: progress.hint1_text,
            2: progress.hint2_text,
            3: progress.hint3_text,
        }.get(level, "")
        if cached_text:
            payload = {
                "ok": True,
                "level": level,
                "kind": "code" if level == 3 else "text",
            }
            payload["code" if level == 3 else "text"] = cached_text
            if level == 3:
                payload["insert_into_editor"] = True
            return JsonResponse(payload)
        response = JsonResponse(
            {"ok": False, "error": "POST is required to generate a hint"},
            status=405,
        )
        response["Allow"] = "POST"
        return response

    if level == 1 and progress.hint1_text:
        _inc_hint_counter(progress, 1)
        return JsonResponse({"ok": True, "level": 1, "kind": "text", "text": progress.hint1_text})

    if level == 2 and progress.hint2_text:
        _inc_hint_counter(progress, 2)
        return JsonResponse({"ok": True, "level": 2, "kind": "text", "text": progress.hint2_text})

    if level == 3 and progress.hint3_text:
        progress.hint3_used_at = now
        progress.save(update_fields=["hint3_used_at"])
        _inc_hint_counter(progress, 3)
        return JsonResponse(
            {
                "ok": True,
                "level": 3,
                "kind": "code",
                "code": progress.hint3_text,
                "insert_into_editor": True,
            }
        )

    cached = (
        AiAssistMessage.objects
        .filter(progress=progress, level=level, status=AiAssistMessage.Status.OK)
        .order_by("-created_at")
        .first()
    )

    if cached and cached.response_text:
        if level == 1:
            progress.hint1_text = cached.response_text
            progress.save(update_fields=["hint1_text"])
            _inc_hint_counter(progress, 1)
            return JsonResponse({"ok": True, "level": 1, "kind": "text", "text": cached.response_text})

        if level == 2:
            progress.hint2_text = cached.response_text
            progress.save(update_fields=["hint2_text"])
            _inc_hint_counter(progress, 2)
            return JsonResponse({"ok": True, "level": 2, "kind": "text", "text": cached.response_text})

        if level == 3:
            progress.hint3_text = cached.response_text
            progress.hint3_used_at = now
            progress.save(update_fields=["hint3_text", "hint3_used_at"])
            _inc_hint_counter(progress, 3)
            return JsonResponse(
                {
                    "ok": True,
                    "level": 3,
                    "kind": "code",
                    "code": cached.response_text,
                    "insert_into_editor": True,
                }
            )

    visible_tests = list(
        TaskTestCase.objects.filter(task=task, is_visible=True)
        .order_by("ordinal")
        .values("stdin", "expected_stdout")
    )
    last_sub = Submission.objects.filter(progress=progress).order_by("-attempt_no").first()
    last_subs = list(Submission.objects.filter(progress=progress).order_by("attempt_no")[:50])

    ui_lang = get_ui_lang(request)

    if level in (1, 2):
        prompt_snapshot = build_prompt_snapshot(
            level=level,
            statement=task.statement,
            constraints=task.constraints,
            visible_tests=visible_tests,
            last_submission=last_sub,
            last_submissions=last_subs,
            programming_language=task.programming_language,
            interface_language=ui_lang,
        )
    else:
        top_frag, bottom_frag = _get_task_fragments(task)
        prompt_snapshot = build_solution_prompt_snapshot(
            session_title=session.title,
            session_description=session.description,
            statement=task.statement,
            constraints=task.constraints,
            visible_tests=visible_tests,
            last_submission=last_sub,
            last_submissions=last_subs,
            top_fragment=top_frag,
            bottom_fragment=bottom_frag,
            programming_language=task.programming_language,
            interface_language=ui_lang,
        )


    if request_is_limited(
        "openai_hint",
        str(student_id),
        limit=int(getattr(settings, "STUDENT_HINT_HOURLY_LIMIT", 20)),
        window_seconds=3600,
    ):
        response = JsonResponse(
            {"ok": False, "error": "AI hint limit exceeded"},
            status=429,
        )
        response["Retry-After"] = "3600"
        return response

    with transaction.atomic():
        progress = StudentTaskProgress.objects.select_for_update().get(id=progress.id)
        generation_in_progress = AiAssistMessage.objects.filter(
            progress=progress,
            level=level,
            status=AiAssistMessage.Status.ERROR,
            error_message="pending",
            created_at__gte=now - timedelta(minutes=2),
        ).exists()
        if generation_in_progress:
            return JsonResponse(
                {"ok": False, "error": "hint generation is already in progress"},
                status=409,
            )
        msg = AiAssistMessage.objects.create(
            progress=progress,
            level=level,
            prompt_snapshot=prompt_snapshot,
            status=AiAssistMessage.Status.ERROR,
            error_message="pending",
        )

    try:
        if level in (1, 2):
            out = call_openai_hint(level, prompt_snapshot)
            if out is None or not isinstance(out, dict):
                raise RuntimeError("call_openai_hint returned invalid response")

            data = out.get("data")
            if data is None or not isinstance(data, dict):
                raise RuntimeError("OpenAI response missing 'data'")

            text = (data.get("text") or "").strip()
            if not text:
                raise RuntimeError("Empty AI response text")

            text = sanitize_no_code(text)

            msg.response_text = text
            msg.model = out.get("model", "")
            msg.tokens_in = out.get("tokens_in")
            msg.tokens_out = out.get("tokens_out")
            msg.status = AiAssistMessage.Status.OK
            msg.error_message = ""
            msg.save(update_fields=["response_text", "model", "tokens_in", "tokens_out", "status", "error_message"])

            if level == 1:
                progress.hint1_text = text
                progress.save(update_fields=["hint1_text"])
            else:
                progress.hint2_text = text
                progress.save(update_fields=["hint2_text"])

            _inc_hint_counter(progress, level)
            return JsonResponse({"ok": True, "level": level, "kind": "text", "text": text})

        out = call_openai_solution(prompt_snapshot)
        if out is None or not isinstance(out, dict):
            raise RuntimeError("call_openai_solution returned invalid response")

        data = out.get("data")
        if data is None or not isinstance(data, dict):
            raise RuntimeError("OpenAI response missing 'data'")

        code = (data.get("code") or "").strip()
        if not code:
            raise RuntimeError("Empty solution code")

        msg.response_text = code
        msg.model = out.get("model", "")
        msg.tokens_in = out.get("tokens_in")
        msg.tokens_out = out.get("tokens_out")
        msg.status = AiAssistMessage.Status.OK
        msg.error_message = ""
        msg.save(update_fields=["response_text", "model", "tokens_in", "tokens_out", "status", "error_message"])

        progress.hint3_text = code
        progress.hint3_used_at = now
        progress.save(update_fields=["hint3_text", "hint3_used_at"])

        _inc_hint_counter(progress, 3)

        return JsonResponse(
            {
                "ok": True,
                "level": 3,
                "kind": "code",
                "code": code,
                "insert_into_editor": True,
            }
        )

    except Exception as e:
        msg.status = AiAssistMessage.Status.ERROR
        msg.error_message = f"{type(e).__name__}: {e}"
        msg.save(update_fields=["status", "error_message"])
        return JsonResponse({"ok": False, "error": "AI assistant temporarily unavailable"}, status=502)


# -------------------------
# Student pages
# -------------------------

@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def student_login_page(request: HttpRequest):
    lang = get_ui_lang(request)
    T = UI_TRANSLATIONS.get(lang, UI_TRANSLATIONS["en"])

    if request.method == "GET":
        return render(request, "core/student_login.html")

    full_name = (request.POST.get("full_name") or "").strip()
    pin = (request.POST.get("pin") or "").strip()

    if not full_name or len(full_name) > 120 or not pin or not PIN_RE.match(pin):
        return render(
            request,
            "core/student_login.html",
            {"error": T.get("student_login_error_required", "Enter name and PIN (6 digits).")},
        )
    if _login_rate_limited("student", request, full_name):
        return _login_rate_limit_page("student", request, full_name)

    student = _authenticate_student(full_name, pin)
    if not student:
        _record_login_failure("student", request, full_name)
        if _login_rate_limited("student", request, full_name):
            return _login_rate_limit_page("student", request, full_name)
        return render(
            request,
            "core/student_login.html",
            {"error": T.get("student_login_error_invalid", "Invalid name or PIN.")},
        )

    _clear_login_failures("student", request, full_name)
    _clear_student_auth(request)
    request.session.cycle_key()
    request.session["student_id"] = student.id
    request.session["student_name"] = student.full_name
    request.session["student_class_id"] = student.class_group_id
    request.session["student_logged_in_at"] = timezone.now().isoformat()
    request.session["student_auth_version"] = auth_version(student.pin_hash)
    return redirect("/student/dashboard/")


def _change_pin_page(request: HttpRequest, role: str):
    lang = get_ui_lang(request)
    translations = UI_TRANSLATIONS.get(lang, UI_TRANSLATIONS["en"])
    is_teacher = role == "teacher"
    if role == "student":
        account = _get_logged_in_student(request)
        login_url = "/student/login/"
        return_url = "/student/dashboard/"
        auth_key = "student_auth_version"
        logged_key = "student_logged_in_at"
    else:
        account = _get_logged_in_teacher(request)
        login_url = "/teacher/login/"
        return_url = "/teacher/"
        auth_key = "teacher_auth_version"
        logged_key = "teacher_logged_in_at"

    if not account:
        return redirect(login_url)
    if role == "student" and account.class_group.is_guest:
        return redirect(return_url)
    if is_teacher:
        context = {
            "role": role,
            "account_name": account.full_name,
            "return_url": return_url,
            "credential_title": translations.get("change_password", "Change password"),
            "current_credential_label": translations.get("current_password", "Current password"),
            "new_credential_label": translations.get("new_password", "New password"),
            "confirm_credential_label": translations.get("confirm_new_password", "Repeat new password"),
            "credential_inputmode": "text",
            "credential_pattern": "",
            "credential_maxlength": 15,
        }
        credential_re = TEACHER_PASSWORD_RE
        invalid_key, invalid_default = "password_must_be_6_to_15", "Password must be 6-15 characters without spaces."
        mismatch_key, mismatch_default = "password_confirmation_mismatch", "Password confirmation does not match."
        current_key, current_default = "current_password_invalid", "Current password is incorrect."
        different_key, different_default = "password_must_be_different", "New password must be different."
        changed_key, changed_default = "password_changed_success", "Password changed successfully."
    else:
        context = {
            "role": role,
            "account_name": account.full_name,
            "return_url": return_url,
            "credential_title": translations.get("change_pin", "Change PIN"),
            "current_credential_label": translations.get("current_pin", "Current PIN"),
            "new_credential_label": translations.get("new_pin", "New PIN"),
            "confirm_credential_label": translations.get("confirm_new_pin", "Repeat new PIN"),
            "credential_inputmode": "numeric",
            "credential_pattern": r"\d{6}",
            "credential_maxlength": 6,
        }
        credential_re = PIN_RE
        invalid_key, invalid_default = "pin_must_be_6_digits", "PIN must be 6 digits."
        mismatch_key, mismatch_default = "pin_confirmation_mismatch", "PIN confirmation does not match."
        current_key, current_default = "current_pin_invalid", "Current PIN is incorrect."
        different_key, different_default = "pin_must_be_different", "New PIN must be different."
        changed_key, changed_default = "pin_changed_success", "PIN changed successfully."

    if request.method == "GET":
        return render(request, "core/change_pin.html", context)
    if request_is_limited(f"change_pin_{role}", str(account.id), limit=10, window_seconds=900):
        context["error"] = translations.get("pin_change_too_many", "Too many attempts. Try again later.")
        return render(request, "core/change_pin.html", context, status=429)

    current_credential = request.POST.get("current_pin") or ""
    new_credential = request.POST.get("new_pin") or ""
    confirmation = request.POST.get("confirm_pin") or ""
    if not credential_re.fullmatch(current_credential) or not credential_re.fullmatch(new_credential):
        context["error"] = translations.get(invalid_key, invalid_default)
    elif new_credential != confirmation:
        context["error"] = translations.get(mismatch_key, mismatch_default)
    elif not (account.check_password(current_credential) if is_teacher else account.check_pin(current_credential)):
        context["error"] = translations.get(current_key, current_default)
    elif account.check_password(new_credential) if is_teacher else account.check_pin(new_credential):
        context["error"] = translations.get(different_key, different_default)
    else:
        if is_teacher:
            account.set_password(new_credential)
        else:
            account.set_pin(new_credential)
        account.save(update_fields=["pin_hash"])
        request.session.cycle_key()
        request.session[auth_key] = auth_version(account.pin_hash)
        request.session[logged_key] = timezone.now().isoformat()
        context["success"] = translations.get(changed_key, changed_default)
    return render(request, "core/change_pin.html", context)

@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def student_change_pin_page(request: HttpRequest):
    return _change_pin_page(request, "student")


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def teacher_change_pin_page(request: HttpRequest):
    return _change_pin_page(request, "teacher")

@ensure_csrf_cookie
def student_portal_page(request: HttpRequest):
    if not _get_logged_in_student(request):
        return redirect("/student/login/")
    return render(request, "core/student_portal.html", {"bg_urls": _student_background_urls()})


@ensure_csrf_cookie
def student_dashboard_page(request: HttpRequest):
    if not _get_logged_in_student(request):
        return redirect("/student/login/")
    return render(request, "core/student_dashboard.html", {"bg_urls": _student_background_urls()})


@require_GET
def student_dashboard_data(request: HttpRequest):
    student_id, class_id = _get_student_from_session(request)
    if not student_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    student = (
        Student.objects.select_related("class_group")
        .filter(id=student_id, is_active=True)
        .first()
    )
    if not student:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    sessions = _student_accessible_sessions(class_id=class_id, student_id=student_id)
    session_ids = [s.id for s in sessions]

    ss_qs = StudentSession.objects.filter(student_id=student_id, session_id__in=session_ids)
    ss_ids = list(ss_qs.values_list("id", flat=True))
    ss_map = {x.session_id: x for x in ss_qs}

    submissions_group = (
        Submission.objects
        .filter(progress__student_session_id__in=ss_ids)
        .values("progress__student_session_id")
        .annotate(
            total=Count("id"),
            accepted=Count("id", filter=Q(verdict=Submission.Verdict.ACCEPTED)),
        )
    )
    submissions_map = {
        row["progress__student_session_id"]: {"total": row["total"], "accepted": row["accepted"]}
        for row in submissions_group
    }
    total_tasks_map = {
        row["session_id"]: row["c"]
        for row in SessionTask.objects.filter(session_id__in=session_ids)
        .values("session_id")
        .annotate(c=Count("id"))
    }
    solved_progress_map = {
        row["student_session_id"]: row["c"]
        for row in StudentTaskProgress.objects.filter(student_session_id__in=ss_ids)
        .filter(
            Q(status=StudentTaskProgress.Status.SOLVED)
            | Q(status=StudentTaskProgress.Status.LOCKED)
            | Q(solved_at__isnull=False)
        )
        .values("student_session_id")
        .annotate(c=Count("task_id", distinct=True))
    }

    latest_sub_session = (
        Submission.objects
        .filter(progress__student_session_id__in=ss_ids)
        .values("progress__task__session_id")
        .annotate(last_sub_at=Max("submitted_at"))
    )
    latest_sub_map = {row["progress__task__session_id"]: row["last_sub_at"] for row in latest_sub_session}

    sessions_out = []
    chart_labels = []
    chart_completion = []
    chart_success = []
    chart_solved_counts = []
    chart_total_tasks = []
    chart_accepted_counts = []
    chart_total_attempts = []

    for session in sessions:
        ss = ss_map.get(session.id)
        ss_id = ss.id if ss else None

        session_total_tasks = int(total_tasks_map.get(session.id, 0) or 0)
        session_solved = int(solved_progress_map.get(ss_id, 0) or 0) if ss_id else 0

        sub_stats = submissions_map.get(ss_id, {"total": 0, "accepted": 0}) if ss_id else {"total": 0, "accepted": 0}
        total_sub = int(sub_stats.get("total") or 0)
        accepted_sub = int(sub_stats.get("accepted") or 0)

        task_completion_percent = round((session_solved * 100.0 / session_total_tasks), 2) if session_total_tasks > 0 else 0.0
        success_percent = round((accepted_sub * 100.0 / total_sub), 2) if total_sub > 0 else 0.0
        latest_sub_at = latest_sub_map.get(session.id)
        sessions_out.append(
            {
                "id": session.id,
                "title": session.title,
                "status": _normalize_session_status_out(session.status),
                "starts_at": session.starts_at.isoformat() if session.starts_at else None,
                "ends_at": session.ends_at.isoformat() if session.ends_at else None,
                "is_active_now": session.is_active_now(),
                "started_by_student": session.id in ss_map,
                "task_completion_percent": task_completion_percent,
                "successful_answers_percent": success_percent,
                "tasks_solved": session_solved,
                "total_tasks": session_total_tasks,
                "accepted_answers": accepted_sub,
                "total_attempts": total_sub,
                "latest_submission_at": latest_sub_at.isoformat() if latest_sub_at else None,
            }
        )
        chart_labels.append(session.title)
        chart_completion.append(task_completion_percent)
        chart_success.append(success_percent)
        chart_solved_counts.append(session_solved)
        chart_total_tasks.append(session_total_tasks)
        chart_accepted_counts.append(accepted_sub)
        chart_total_attempts.append(total_sub)

    latest_attempts = (
        Submission.objects
        .select_related("progress__task__session")
        .filter(progress__student_session__student_id=student_id)
        .order_by("-submitted_at")[:10]
    )
    attempts_out = []
    for sub in latest_attempts:
        task = sub.progress.task
        session = task.session
        if session.id not in session_ids:
            continue
        attempts_out.append(
            {
                "submission_id": sub.id,
                "submitted_at": sub.submitted_at.isoformat() if sub.submitted_at else None,
                "verdict": sub.verdict,
                "session_id": session.id,
                "session_title": session.title,
                "task_id": task.id,
                "task_position": task.position,
                "task_title": task.title,
            }
        )

    from .exam_views import _expire_if_needed, build_student_exam_chart, build_student_exam_history
    from .models import ExamAttempt
    from .student_plan import build_student_plan
    # Attempts are closed lazily; close the timed-out ones so they show up in results.
    for attempt in ExamAttempt.objects.select_related("exam").filter(
        student=student, status=ExamAttempt.Status.IN_PROGRESS, expires_at__lte=timezone.now()
    ):
        _expire_if_needed(attempt)
    exam_history = build_student_exam_history(student)
    exam_chart = build_student_exam_chart(student, history=exam_history)
    plan = build_student_plan(student, sessions=sessions, ss_map=ss_map, exam_history=exam_history)

    return JsonResponse(
        {
            "ok": True,
            "student": {
                "id": student.id,
                "full_name": student.full_name,
                "class": {"id": student.class_group_id, "name": student.class_group.name},
            },
            "sessions": sessions_out,
            "chart": {
                "labels": chart_labels,
                "task_completion_rates": chart_completion,
                "success_rates": chart_success,
                "solved_counts": chart_solved_counts,
                "total_tasks": chart_total_tasks,
                "accepted_counts": chart_accepted_counts,
                "total_attempts": chart_total_attempts,
            },
            "exam_chart": exam_chart,
            "plan": plan,
            "last_attempts": attempts_out,
        }
    )


@require_POST
def student_logout_page(request: HttpRequest):
    request.session.flush()
    return redirect("/student/login/")


# -------------------------
# Admin analytics pages
# -------------------------

def _scale_totals_if_needed(values, other_max):
    if not values:
        return values, 1
    mx = max(values) or 0
    if other_max <= 0:
        other_max = 1
    ratio = mx / other_max if other_max else mx
    if ratio >= 10:
        return [v / 10 for v in values], 10
    return values, 1


@staff_member_required
def admin_stats_dashboard(request: HttpRequest) -> HttpResponse:
    context = _build_dashboard_analytics_context(request)
    return render(request, "core/admin_stats_dashboard.html", context)


def _build_student_profile_context(
    student: Student,
    *,
    active: str = "",
    back_url: str = "/teacher/",
    initial_chart_mode: str = "exam",
    exam_teacher: Teacher | None = None,
) -> dict:
    ss_qs = (
        StudentSession.objects.filter(student=student)
        .select_related("session")
        .order_by("session__starts_at", "session__created_at", "id")
    )

    student_session_ids = list(ss_qs.values_list("id", flat=True))
    session_ids = list(ss_qs.values_list("session_id", flat=True))

    total_tasks_map = {
        row["session_id"]: row["c"]
        for row in SessionTask.objects.filter(session_id__in=session_ids)
        .values("session_id")
        .annotate(c=Count("id"))
    }

    solved_progress_map = {
        row["student_session_id"]: row["c"]
        for row in StudentTaskProgress.objects.filter(student_session_id__in=student_session_ids)
        .filter(
            Q(status=StudentTaskProgress.Status.SOLVED)
            | Q(status=StudentTaskProgress.Status.LOCKED)
            | Q(solved_at__isnull=False)
        )
        .values("student_session_id")
        .annotate(c=Count("task_id", distinct=True))
    }

    submission_map = {
        row["progress__student_session_id"]: {
            "total": row["total"],
            "accepted": row["accepted"],
        }
        for row in Submission.objects.filter(progress__student_session_id__in=student_session_ids)
        .values("progress__student_session_id")
        .annotate(
            total=Count("id"),
            accepted=Count("id", filter=Q(verdict=Submission.Verdict.ACCEPTED)),
        )
    }

    labels = []
    task_completion_rates = []
    success_rates = []
    solved_counts = []
    total_tasks = []
    accepted_counts = []
    total_attempts = []

    for ss in ss_qs:
        session = ss.session
        label = session.title or f"Session {session.id}"

        session_total_tasks = int(total_tasks_map.get(session.id, 0) or 0)
        session_solved = int(solved_progress_map.get(ss.id, 0) or 0)

        sub_data = submission_map.get(ss.id, {"total": 0, "accepted": 0})
        session_total_attempts = int(sub_data["total"] or 0)
        session_accepted = int(sub_data["accepted"] or 0)

        task_completion_pct = round((session_solved * 100.0 / session_total_tasks), 2) if session_total_tasks > 0 else 0.0
        success_pct = round((session_accepted * 100.0 / session_total_attempts), 2) if session_total_attempts > 0 else 0.0

        labels.append(label)
        task_completion_rates.append(task_completion_pct)
        success_rates.append(success_pct)
        solved_counts.append(session_solved)
        total_tasks.append(session_total_tasks)
        accepted_counts.append(session_accepted)
        total_attempts.append(session_total_attempts)

    chart = {
        "labels": labels,
        "task_completion_rates": task_completion_rates,
        "success_rates": success_rates,
        "solved_counts": solved_counts,
        "total_tasks": total_tasks,
        "accepted_counts": accepted_counts,
        "total_attempts": total_attempts,
    }

    from .exam_views import build_student_exam_chart, build_student_exam_history

    exam_history = build_student_exam_history(student, teacher=exam_teacher)
    received_reviews_qs = PeerAssessmentReview.objects.filter(
        assignment__exam_attempt__student=student,
    ).select_related(
        "assignment__reviewer",
        "assignment__session",
        "assignment__exam_attempt__exam",
        "question",
    )
    given_reviews_qs = PeerAssessmentReview.objects.filter(
        assignment__reviewer=student,
    ).select_related(
        "assignment__exam_attempt__student",
        "assignment__exam_attempt__exam",
        "assignment__session",
        "question",
    )
    if exam_teacher is not None:
        received_reviews_qs = received_reviews_qs.filter(assignment__session__owner=exam_teacher)
        given_reviews_qs = given_reviews_qs.filter(assignment__session__owner=exam_teacher)

    received_peer_reviews = [
        {
            "id": review.id,
            "exam_title": review.assignment.exam_attempt.exam.title,
            "attempt_id": review.assignment.exam_attempt_id,
            "session_id": review.assignment.session_id,
            "session_title": review.assignment.session.title,
            "reviewer_name": review.assignment.reviewer.full_name,
            "question_position": review.question.position,
            "question_prompt": review.question.prompt,
            "score": float(review.score),
            "max_score": float(review.question.max_score),
            "comment": review.comment,
            "moderation_status": review.moderation_status,
            "teacher_comment": review.teacher_comment,
            "updated_at": review.updated_at,
        }
        for review in received_reviews_qs.order_by("-updated_at", "-id")
    ]
    given_peer_reviews = [
        {
            "id": review.id,
            "exam_title": review.assignment.exam_attempt.exam.title,
            "attempt_id": review.assignment.exam_attempt_id,
            "session_id": review.assignment.session_id,
            "session_title": review.assignment.session.title,
            "author_name": review.assignment.exam_attempt.student.full_name,
            "question_position": review.question.position,
            "question_prompt": review.question.prompt,
            "score": float(review.score),
            "max_score": float(review.question.max_score),
            "comment": review.comment,
            "moderation_status": review.moderation_status,
            "teacher_comment": review.teacher_comment,
            "updated_at": review.updated_at,
        }
        for review in given_reviews_qs.order_by("-updated_at", "-id")
    ]

    teacher_exam_percentages = [
        row["teacher_percent"] for row in exam_history if row["teacher_percent"] is not None
    ]
    peer_exam_percentages = [
        row["peer_percent"] for row in exam_history if row["peer_percent"] is not None
    ]
    programming_attempt_count = sum(total_attempts)
    programming_accepted_count = sum(accepted_counts)
    total_task_count = sum(total_tasks)
    solved_task_count = sum(solved_counts)

    return {
        "student": student,
        "chart_json": chart,
        "exam_chart_json": build_student_exam_chart(student, teacher=exam_teacher),
        "exam_history": exam_history,
        "received_peer_reviews": received_peer_reviews,
        "given_peer_reviews": given_peer_reviews,
        "profile_stats": {
            "session_count": len(labels),
            "solved_tasks": solved_task_count,
            "total_tasks": total_task_count,
            "programming_attempts": programming_attempt_count,
            "programming_success_percent": round(
                programming_accepted_count * 100 / programming_attempt_count,
                2,
            ) if programming_attempt_count else None,
            "exam_count": len(exam_history),
            "average_teacher_percent": round(
                sum(teacher_exam_percentages) / len(teacher_exam_percentages),
                2,
            ) if teacher_exam_percentages else None,
            "average_peer_percent": round(
                sum(peer_exam_percentages) / len(peer_exam_percentages),
                2,
            ) if peer_exam_percentages else None,
            "received_peer_reviews": len(received_peer_reviews),
            "given_peer_reviews": len(given_peer_reviews),
        },
        "initial_chart_mode": "programming" if initial_chart_mode == "programming" else "exam",
        "profile_back_url": back_url,
        "profile_is_teacher": exam_teacher is not None,
        "active": active,
    }


@staff_member_required
def admin_student_profile(request: HttpRequest, student_id: int) -> HttpResponse:
    student = get_object_or_404(
        Student.objects.select_related("class_group"),
        id=student_id,
        is_active=True,
    )
    context = _build_student_profile_context(
        student,
        back_url="/admin-stats/",
        initial_chart_mode=request.GET.get("mode", "exam"),
    )
    return render(request, "core/admin_student_profile.html", context)


@teacher_required
@ensure_csrf_cookie
def teacher_student_profile(request: HttpRequest, student_id: int) -> HttpResponse:
    teacher = _get_logged_in_teacher(request)
    student = get_object_or_404(
        Student.objects.select_related("class_group").filter(
            Q(class_group__owner=teacher)
            | Q(class_memberships__class_group__owner=teacher)
        ).distinct(),
        id=student_id,
        is_active=True,
    )
    context = _build_student_profile_context(
        student,
        active="dashboard",
        back_url="/teacher/",
        initial_chart_mode=request.GET.get("mode", "exam"),
        exam_teacher=teacher,
    )
    return render(request, "core/admin_student_profile.html", context)


# -------------------------
# Teacher auth/pages
# -------------------------

@require_POST
def teacher_login(request: HttpRequest):
    data = _json_body(request)
    full_name = (data.get("full_name") or "").strip()
    # Accept the old `pin` key temporarily so existing API clients are not broken.
    password = str(data.get("password") or data.get("pin") or "")

    if not full_name or not password or len(full_name) > 120:
        return JsonResponse({"ok": False, "error": "full_name and password are required"}, status=400)
    if not TEACHER_PASSWORD_RE.fullmatch(password):
        return JsonResponse(
            {"ok": False, "error": "password must be 6-15 printable ASCII characters without spaces"},
            status=400,
        )
    if _login_rate_limited("teacher", request, full_name):
        return _login_rate_limit_json("teacher", request, full_name)

    teacher = _authenticate_teacher(full_name, password)
    if not teacher:
        _record_login_failure("teacher", request, full_name)
        if _login_rate_limited("teacher", request, full_name):
            return _login_rate_limit_json("teacher", request, full_name)
        return JsonResponse({"ok": False, "error": GENERIC_LOGIN_ERROR}, status=401)

    _clear_login_failures("teacher", request, full_name)
    request.session.cycle_key()
    request.session["teacher_id"] = teacher.id
    request.session["teacher_name"] = teacher.full_name
    request.session["teacher_logged_in_at"] = timezone.now().isoformat()
    request.session["teacher_auth_version"] = auth_version(teacher.pin_hash)
    return JsonResponse({"ok": True, "teacher": {"id": teacher.id, "full_name": teacher.full_name}})

@require_POST
def teacher_logout(request: HttpRequest):
    for key in ["teacher_id", "teacher_name", "teacher_logged_in_at", "teacher_auth_version"]:
        request.session.pop(key, None)
    return JsonResponse({"ok": True})


@require_GET
def teacher_me(request: HttpRequest):
    teacher_id = _teacher_id(request)
    if not teacher_id:
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    teacher = Teacher.objects.filter(id=teacher_id, is_active=True).first()
    if not teacher:
        for key in ["teacher_id", "teacher_name", "teacher_logged_in_at", "teacher_auth_version"]:
            request.session.pop(key, None)
        return JsonResponse({"ok": False, "error": "not authenticated"}, status=401)

    return JsonResponse({"ok": True, "teacher": {"id": teacher.id, "full_name": teacher.full_name}})


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def teacher_login_page(request: HttpRequest):
    translations = UI_TRANSLATIONS.get(get_ui_lang(request), UI_TRANSLATIONS["en"])
    if request.method == "GET":
        return render(request, "core/teacher_login.html")

    full_name = (request.POST.get("full_name") or "").strip()
    password = request.POST.get("password") or request.POST.get("pin") or ""
    if not full_name or len(full_name) > 120 or not password or not TEACHER_PASSWORD_RE.fullmatch(password):
        return render(
            request,
            "core/teacher_login.html",
            {"error": translations.get("teacher_login_error_required", "Enter name and password (6-15 characters).")},
        )
    if _login_rate_limited("teacher", request, full_name):
        return _login_rate_limit_page("teacher", request, full_name)

    teacher = _authenticate_teacher(full_name, password)
    if not teacher:
        _record_login_failure("teacher", request, full_name)
        if _login_rate_limited("teacher", request, full_name):
            return _login_rate_limit_page("teacher", request, full_name)
        return render(
            request,
            "core/teacher_login.html",
            {"error": translations.get("teacher_login_error_invalid", "Invalid name or password.")},
        )

    _clear_login_failures("teacher", request, full_name)
    request.session.cycle_key()
    request.session["teacher_id"] = teacher.id
    request.session["teacher_name"] = teacher.full_name
    request.session["teacher_logged_in_at"] = timezone.now().isoformat()
    request.session["teacher_auth_version"] = auth_version(teacher.pin_hash)
    return redirect("/teacher/")

@teacher_required
@ensure_csrf_cookie
def teacher_dashboard_page(request: HttpRequest):
    """Light start page: quick lesson builder and recent lessons, no analytics queries."""
    from .quick_lesson import dashboard_jobs, dashboard_kinds

    teacher = _get_logged_in_teacher(request)
    labels = UI_TRANSLATIONS[get_ui_lang(request)]
    recent_sessions = (
        Session.objects.filter(author=teacher)
        .order_by("-updated_at")
        .only("id", "title", "status", "updated_at")[:6]
    )
    classes = ClassGroup.objects.filter(owner=teacher).order_by("name").only("id", "name")
    return render(request, "core/teacher/dashboard.html", {
        "active": "dashboard",
        "recent_sessions": recent_sessions,
        "quick_classes": classes,
        "quick_kinds": dashboard_kinds(labels),
        "quick_jobs": dashboard_jobs(teacher, labels),
    })


@teacher_required
@ensure_csrf_cookie
def teacher_analytics_page(request: HttpRequest):
    context = _build_dashboard_analytics_context(request)
    context["active"] = "dashboard"
    return render(request, "core/teacher/analytics.html", context)


@teacher_required
@ensure_csrf_cookie
def teacher_sessions_page(request: HttpRequest):
    return render(request, "core/teacher/sessions.html", {"active": "sessions"})


@teacher_required
@ensure_csrf_cookie
def teacher_classes_page(request: HttpRequest):
    return render(request, "core/teacher/classes.html", {"active": "classes"})


@teacher_required
@ensure_csrf_cookie
def teacher_students_page(request: HttpRequest):
    return render(request, "core/teacher/students.html", {"active": "students"})


@teacher_required
@ensure_csrf_cookie
def teacher_tasks_page(request: HttpRequest):
    query = request.GET.urlencode()
    return redirect("/teacher/modules/" + (f"?{query}" if query else ""))
@teacher_required
@ensure_csrf_cookie
def teacher_modules_page(request: HttpRequest):
    return render(request, "core/teacher/modules.html", {"active": "modules"})


def healthz(request: HttpRequest):
    return HttpResponse("ok", content_type="text/plain")


# -------------------------
# Teacher classes API
# -------------------------

@require_http_methods(["GET", "POST"])
def teacher_classes_api(request: HttpRequest):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    if request.method == "GET":
        classes = ClassGroup.objects.filter(owner=teacher).order_by("name")
        return JsonResponse({"ok": True, "classes": [_serialize_class_group(c) for c in classes]})

    data = _json_body(request)
    if "tower_enabled" in data or "can_manage_tower" in data:
        return JsonResponse({"ok": False, "error": "tower settings require tower management"}, status=403)
    name = (data.get("name") or "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "name is required"}, status=400)
    if ClassGroup.objects.filter(owner=teacher, name__iexact=name).exists():
        return JsonResponse({"ok": False, "error": "class with this name already exists"}, status=409)

    is_guest = data.get("is_guest", False)
    if not isinstance(is_guest, bool):
        return JsonResponse({"ok": False, "error": "is_guest must be a boolean"}, status=400)
    try:
        with transaction.atomic():
            obj = ClassGroup.objects.create(name=name, owner=teacher, is_guest=is_guest, guest_access_token=uuid.uuid4() if is_guest else None)
    except IntegrityError:
        return JsonResponse({"ok": False, "error": UI_TRANSLATIONS[get_ui_lang(request)]["guest_one_class"]}, status=409)
    return JsonResponse({"ok": True, "class": _serialize_class_group(obj)}, status=201)


@require_http_methods(["PATCH", "DELETE"])
def teacher_class_detail_api(request: HttpRequest, class_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    obj = _require_class_owner_or_404(class_id, teacher)

    if request.method == "PATCH":
        data = _json_body(request)
        if "tower_enabled" in data or "can_manage_tower" in data:
            return JsonResponse({"ok": False, "error": "tower settings require tower management"}, status=403)
        name = (data.get("name") or "").strip()
        if not name:
            return JsonResponse({"ok": False, "error": "name is required"}, status=400)
        if ClassGroup.objects.exclude(id=obj.id).filter(owner=teacher, name__iexact=name).exists():
            return JsonResponse({"ok": False, "error": "class with this name already exists"}, status=409)
        obj.name = name
        obj.save(update_fields=["name"])
        return JsonResponse({"ok": True, "class": _serialize_class_group(obj)})

    if StudentClassMembership.objects.filter(class_group=obj).exists():
        return JsonResponse({"ok": False, "error": "cannot delete: class has students"}, status=409)

    try:
        obj.delete()
    except ProtectedError:
        return JsonResponse({"ok": False, "error": "cannot delete: class has protected history"}, status=409)
    return JsonResponse({"ok": True})


# -------------------------
# Teacher students API
# -------------------------

@require_http_methods(["GET", "POST"])
def teacher_students_api(request: HttpRequest):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    if request.method == "GET":
        class_id = request.GET.get("class_id") or ""
        qs = (
            Student.objects.select_related("class_group")
            .prefetch_related("class_memberships__class_group")
            .filter(class_group__owner=teacher)
            .order_by("class_group__name", "full_name")
        )
        if class_id.isdigit():
            qs = qs.filter(
                class_memberships__class_group_id=int(class_id),
                class_memberships__class_group__owner=teacher,
            )
        qs = qs.distinct()
        return JsonResponse({"ok": True, "students": [_serialize_student(s) for s in qs]})

    data = _json_body(request)
    full_name = (data.get("full_name") or "").strip()
    pin = str(data.get("pin") or "").strip()
    class_id = data.get("class_id")

    if not full_name:
        return JsonResponse({"ok": False, "error": "full_name is required"}, status=400)
    if not (isinstance(class_id, int) or (isinstance(class_id, str) and str(class_id).isdigit())):
        return JsonResponse({"ok": False, "error": "class_id is required"}, status=400)
    if Student.objects.filter(class_group__owner=teacher, full_name__iexact=full_name).exists():
        return JsonResponse({"ok": False, "error": "student with this name already exists"}, status=409)

    cg = get_object_or_404(ClassGroup, id=int(class_id), owner=teacher)
    if not cg.is_guest and not PIN_RE.match(pin):
        return JsonResponse({"ok": False, "error": "pin must be 6 digits"}, status=400)
    st = Student(full_name=full_name, class_group=cg, is_active=True)
    st.set_pin(None if cg.is_guest else pin)
    st.save()
    return JsonResponse({"ok": True, "student": _serialize_student(st)}, status=201)


@require_POST
def teacher_students_bulk_api(request: HttpRequest):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()
    data = _json_body(request)
    names_text = data.get("names")
    if not isinstance(names_text, str) or len(names_text) > 50000:
        return JsonResponse({"ok": False, "error": "Provide one name per line"}, status=400)
    names = [line.strip() for line in names_text.splitlines() if line.strip()]
    if not names or len(names) > 200 or any(len(name) > 120 for name in names):
        return JsonResponse({"ok": False, "error": "Use 1–200 names, each up to 120 characters"}, status=400)
    pin = str(data.get("pin") or "").strip()
    class_id = str(data.get("class_id") or "")
    if not class_id.isdigit():
        return JsonResponse({"ok": False, "error": "class_id is required"}, status=400)
    group = get_object_or_404(ClassGroup, id=int(class_id), owner=teacher)
    if not group.is_guest and not PIN_RE.match(pin):
        return JsonResponse({"ok": False, "error": "pin must be 6 digits"}, status=400)
    created, skipped = [], []
    with transaction.atomic():
        Teacher.objects.select_for_update().get(id=teacher.id)
        existing = {name.casefold() for name in Student.objects.filter(class_group__owner=teacher).values_list("full_name", flat=True)}
        for name in names:
            if name.casefold() in existing:
                skipped.append(name)
                continue
            student = Student(full_name=name, class_group=group, is_active=True)
            student.set_pin(None if group.is_guest else pin)
            student.save()
            created.append(student.id)
            existing.add(name.casefold())
    return JsonResponse({"ok": True, "created_count": len(created), "skipped_count": len(skipped), "skipped_names": skipped}, status=201)


@require_http_methods(["PATCH", "DELETE"])
def teacher_student_detail_api(request: HttpRequest, student_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    st = get_object_or_404(Student.objects.select_related("class_group"), id=student_id, class_group__owner=teacher)

    if request.method == "DELETE":
        try:
            st.delete()
        except ProtectedError:
            return JsonResponse({"ok": False, "error": "cannot delete: student has protected history; deactivate the account"}, status=409)
        return JsonResponse({"ok": True})

    data = _json_body(request)

    if "full_name" in data:
        name = (data.get("full_name") or "").strip()
        if not name:
            return JsonResponse({"ok": False, "error": "full_name cannot be empty"}, status=400)
        if Student.objects.exclude(id=st.id).filter(class_group__owner=teacher, full_name__iexact=name).exists():
            return JsonResponse({"ok": False, "error": "student with this name already exists"}, status=409)
        st.full_name = name

    previous_primary_class_id = st.class_group_id
    if "class_id" in data:
        cid = data.get("class_id")
        if not (isinstance(cid, int) or (isinstance(cid, str) and str(cid).isdigit())):
            return JsonResponse({"ok": False, "error": "invalid class_id"}, status=400)
        target_class = get_object_or_404(ClassGroup, id=int(cid), owner=teacher)
        if target_class.id != st.class_group_id and (target_class.is_guest or st.class_group.is_guest):
            return JsonResponse({"ok": False, "error": "Guest accounts cannot move between classes"}, status=400)
        st.class_group = target_class

    if "is_active" in data:
        st.is_active = bool(data.get("is_active"))
        if not st.is_active:
            st.guest_lease_token = None
            st.guest_lease_expires_at = None

    changed_fields = ["full_name", "class_group", "is_active"]
    if not st.is_active:
        changed_fields += ["guest_lease_token", "guest_lease_expires_at"]
    st.save(update_fields=changed_fields)
    if previous_primary_class_id != st.class_group_id:
        StudentClassMembership.objects.filter(
            student=st,
            class_group_id=previous_primary_class_id,
        ).delete()
    return JsonResponse({"ok": True, "student": _serialize_student(st)})


@require_http_methods(["GET", "PATCH"])
def teacher_student_classes_api(request: HttpRequest, student_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    student = Student.objects.select_related("class_group").filter(
        id=student_id,
        class_group__owner=teacher,
    ).first()
    if not student:
        return JsonResponse({"ok": False, "error": "student not found"}, status=404)
    if request.method == "GET":
        return JsonResponse({"ok": True, "student": _serialize_student(student)})

    data = _json_body(request)
    raw_ids = data.get("class_ids")
    if not isinstance(raw_ids, list):
        return JsonResponse({"ok": False, "error": "class_ids must be a list"}, status=400)
    try:
        class_ids = sorted({int(value) for value in raw_ids})
    except (TypeError, ValueError):
        return JsonResponse(
            {"ok": False, "error": "class_ids must contain integers"},
            status=400,
        )
    if student.class_group_id not in class_ids:
        return JsonResponse(
            {"ok": False, "error": "primary class cannot be removed"},
            status=400,
        )
    owned_ids = set(
        ClassGroup.objects.filter(owner=teacher, id__in=class_ids).values_list(
            "id", flat=True
        )
    )
    if owned_ids != set(class_ids):
        return JsonResponse(
            {"ok": False, "error": "one or more classes are unavailable"},
            status=400,
        )

    if (student.class_group.is_guest and class_ids != [student.class_group_id]) or ClassGroup.objects.filter(id__in=class_ids, is_guest=True).exclude(id=student.class_group_id).exists():
        return JsonResponse({"ok": False, "error": "Guest accounts belong only to their guest class"}, status=400)

    with transaction.atomic():
        StudentClassMembership.objects.filter(student=student).exclude(
            class_group_id__in=class_ids
        ).delete()
        StudentClassMembership.objects.bulk_create(
            [
                StudentClassMembership(student=student, class_group_id=class_id)
                for class_id in class_ids
            ],
            ignore_conflicts=True,
        )
    return JsonResponse({"ok": True, "student": _serialize_student(student)})


@require_POST
def teacher_student_reset_pin_api(request: HttpRequest, student_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    st = get_object_or_404(Student, id=student_id, class_group__owner=teacher)
    if st.class_group.is_guest:
        return JsonResponse({"ok": False, "error": "Guest accounts use the guest link, not a PIN"}, status=400)
    data = _json_body(request)
    pin = str(data.get("pin") or "").strip()
    if not PIN_RE.match(pin):
        return JsonResponse({"ok": False, "error": "pin must be 6 digits"}, status=400)

    st.set_pin(pin)
    st.save(update_fields=["pin_hash"])
    return JsonResponse({"ok": True})


# -------------------------
# Teacher sessions API
# -------------------------
@require_http_methods(["GET", "POST"])
def teacher_sessions_api(request: HttpRequest):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    try:
        if request.method == "GET":
            sessions = Session.objects.filter(author=teacher).order_by("-created_at")
            public_sessions = Session.objects.filter(is_shared_template=True).exclude(author=teacher).order_by("-created_at")
            available_classes = list(
                ClassGroup.objects.filter(owner=teacher).order_by("name").values("id", "name")
            )
            return JsonResponse({
                "ok": True,
                "sessions": [_serialize_session(s) for s in sessions],
                "public_sessions": [_serialize_session(s) for s in public_sessions],
                "available_classes": available_classes,
            })

        data = _json_body(request)

        title = (data.get("title") or "").strip()
        if not title:
            return JsonResponse({"ok": False, "error": "title is required"}, status=400)

        status = _normalize_session_status_in(data.get("status") or SESSION_STATUS_DRAFT)
        if status not in SESSION_STATUSES:
            return JsonResponse({"ok": False, "error": "invalid status"}, status=400)

        starts_at = _parse_dt_or_none(data.get("starts_at") or "")
        ends_at = _parse_dt_or_none(data.get("ends_at") or "")
        if starts_at and ends_at and ends_at <= starts_at:
            return JsonResponse({"ok": False, "error": "ends_at must be after starts_at"}, status=400)

        class_ids = data.get("class_group_ids") or []
        if not isinstance(class_ids, list):
            return JsonResponse({"ok": False, "error": "class_group_ids must be a list"}, status=400)

        with transaction.atomic():
            session = Session.objects.create(
                title=title,
                description=(data.get("description") or ""),
                status=status,
                starts_at=starts_at,
                ends_at=ends_at,
                author=teacher,
            )

            clean_ids = []
            for cid in class_ids:
                try:
                    clean_ids.append(int(cid))
                except (TypeError, ValueError):
                    return JsonResponse({"ok": False, "error": "class_group_ids must contain integers"}, status=400)

            if clean_ids:
                existing_ids = set(
                    ClassGroup.objects.filter(owner=teacher, id__in=clean_ids).values_list("id", flat=True)
                )
                missing = [cid for cid in clean_ids if cid not in existing_ids]
                if missing:
                    return JsonResponse(
                        {"ok": False, "error": f"Some classes do not exist: {missing}"},
                        status=400,
                    )

                SessionClass.objects.bulk_create(
                    [SessionClass(session=session, class_group_id=cid) for cid in clean_ids]
                )

        return JsonResponse({"ok": True, "session": _serialize_session(session)}, status=201)

    except Exception as e:
        return _internal_api_error()


@require_POST
def teacher_session_clone_api(request: HttpRequest, session_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    source = get_object_or_404(Session, id=session_id, is_shared_template=True)
    if source.author_id == teacher.id:
        return JsonResponse({"ok": False, "error": "cannot clone your own session as public template"}, status=400)

    try:
        with transaction.atomic():
            clone = Session.objects.create(
                title=f"{source.title} (Copy)",
                description=source.description,
                status=SESSION_STATUS_DRAFT,
                starts_at=source.starts_at,
                ends_at=source.ends_at,
                author=teacher,
                is_shared_template=False,
                source_session=source,
            )

            source_classes = SessionClass.objects.filter(session=source, class_group__owner=teacher)
            SessionClass.objects.bulk_create(
                [SessionClass(session=clone, class_group_id=sc.class_group_id) for sc in source_classes]
            )

            task_map = {}
            source_tasks = list(SessionTask.objects.filter(session=source).order_by("position", "id"))
            for t in source_tasks:
                new_task = SessionTask.objects.create(
                    session=clone,
                    position=t.position,
                    title=t.title,
                    statement=t.statement,
                    constraints=t.constraints,
                    programming_language=t.programming_language,
                    hints_enabled=t.hints_enabled,
                    hint1_enabled=t.hint1_enabled,
                    hint2_enabled=t.hint2_enabled,
                    hint3_enabled=t.hint3_enabled,
                    hint1_unlock_attempts=t.hint1_unlock_attempts,
                    hint2_unlock_attempts=t.hint2_unlock_attempts,
                    hint3_unlock_attempts=t.hint3_unlock_attempts,
                )
                task_map[t.id] = new_task

            for t in source_tasks:
                new_task = task_map[t.id]
                tests = TaskTestCase.objects.filter(task=t).order_by("ordinal", "id")
                TaskTestCase.objects.bulk_create([
                    TaskTestCase(
                        task=new_task,
                        ordinal=tc.ordinal,
                        stdin=tc.stdin,
                        expected_stdout=tc.expected_stdout,
                        is_visible=tc.is_visible,
                    )
                    for tc in tests
                ])
                frags = TaskCodeFragment.objects.filter(task=t).order_by("position", "id")
                TaskCodeFragment.objects.bulk_create([
                    TaskCodeFragment(
                        task=new_task,
                        position=f.position,
                        title=f.title,
                        code=f.code,
                        is_active=f.is_active,
                    )
                    for f in frags
                ])

            source_theory = list(TheoryMaterialModule.objects.filter(session=source).order_by("position", "id"))
            for module in source_theory:
                module_clone = TheoryMaterialModule.objects.create(
                    session=clone,
                    position=module.position,
                    title=module.title,
                    topic=module.topic,
                    ai_prompt=module.ai_prompt,
                    is_active=module.is_active,
                )
                blocks = TheoryMaterialBlock.objects.filter(module=module).order_by("ordinal", "id")
                TheoryMaterialBlock.objects.bulk_create([
                    TheoryMaterialBlock(
                        module=module_clone,
                        ordinal=b.ordinal,
                        block_type=b.block_type,
                        heading_level=b.heading_level,
                        content=b.content,
                        student_can_reveal=b.student_can_reveal,
                    )
                    for b in blocks
                ])

            source_quizzes = list(TheoryQuizModule.objects.filter(session=source).prefetch_related("questions__choices", "questions__pairs").order_by("position", "id"))
            for quiz in source_quizzes:
                quiz_clone = TheoryQuizModule.objects.create(
                    session=clone,
                    position=quiz.position,
                    title=quiz.title,
                    topic=quiz.topic,
                    instructions=quiz.instructions,
                    is_active=quiz.is_active,
                )
                for q in quiz.questions.all().order_by("ordinal", "id"):
                    q_clone = TheoryQuizQuestion.objects.create(
                        module=quiz_clone,
                        ordinal=q.ordinal,
                        question_type=q.question_type,
                        prompt=q.prompt,
                        model_answer=q.model_answer,
                        accept_suitable_answer=q.accept_suitable_answer,
                    )
                    TheoryQuizChoice.objects.bulk_create([
                        TheoryQuizChoice(
                            question=q_clone,
                            ordinal=ch.ordinal,
                            text=ch.text,
                            is_correct=ch.is_correct,
                        )
                        for ch in q.choices.all().order_by("ordinal", "id")
                    ])
                    TheoryQuizMatchPair.objects.bulk_create([
                        TheoryQuizMatchPair(
                            question=q_clone,
                            ordinal=p.ordinal,
                            left_text=p.left_text,
                            right_text=p.right_text,
                        )
                        for p in q.pairs.all().order_by("ordinal", "id")
                    ])

            source_games = list(
                GameModule.objects.filter(session=source)
                .prefetch_related("prompts", "tournament_stages__questions")
                .order_by("position", "id")
            )
            for game in source_games:
                game_clone = GameModule.objects.create(
                    session=clone,
                    position=game.position,
                    title=game.title,
                    topic=game.topic,
                    rubric=game.rubric,
                    tournament_cooldown_seconds=game.tournament_cooldown_seconds,
                    is_active=game.is_active,
                )
                MindRacePrompt.objects.bulk_create([
                    MindRacePrompt(
                        module=game_clone,
                        ordinal=prompt.ordinal,
                        sentence=prompt.sentence,
                        missing_text=prompt.missing_text,
                    )
                    for prompt in game.prompts.all().order_by("ordinal", "id")
                ])
                for stage in game.tournament_stages.all():
                    stage_clone = TournamentStage.objects.create(
                        module=game_clone, ordinal=stage.ordinal, title=stage.title,
                        question_count=stage.question_count,
                    )
                    TournamentQuestion.objects.bulk_create([
                        TournamentQuestion(
                            stage=stage_clone, ordinal=question.ordinal, prompt=question.prompt,
                            answer=question.answer, question_type=question.question_type, choices=question.choices,
                        )
                        for question in stage.questions.all()
                    ])

        return JsonResponse({"ok": True, "session": _serialize_session(clone)}, status=201)
    except Exception as e:
        return _internal_api_error()
@require_http_methods(["GET", "POST"])
def teacher_session_tasks_api(request: HttpRequest, session_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    session = _require_session_owner_or_404(session_id, teacher)

    try:
        if request.method == "GET":
            tasks = SessionTask.objects.filter(session=session).order_by("position", "id")
            return JsonResponse({
                "ok": True,
                "tasks": [_serialize_task(t) for t in tasks],
            })

        data = _json_body(request)

        title = (data.get("title") or "").strip()
        if not title:
            return JsonResponse({"ok": False, "error": "title is required"}, status=400)

        try:
            position = int(data.get("position") or 1)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "position must be integer"}, status=400)

        if position < 1:
            return JsonResponse({"ok": False, "error": "position must be >= 1"}, status=400)

        statement = data.get("statement") or ""
        constraints = data.get("constraints") or ""
        if _is_module_position_taken(session, position):
            return JsonResponse({"ok": False, "error": "position is already used"}, status=409)
        programming_language = str(
            data.get("programming_language") or SessionTask.ProgrammingLanguage.PYTHON
        ).strip()
        if programming_language not in {
            SessionTask.ProgrammingLanguage.PYTHON,
            SessionTask.ProgrammingLanguage.CPP,
        }:
            return JsonResponse({"ok": False, "error": "invalid programming_language"}, status=400)

        task = SessionTask.objects.create(
            session=session,
            position=position,
            title=title,
            statement=statement,
            constraints=constraints,
            programming_language=programming_language,
            **_task_hints_from_payload(data),
        )

        return JsonResponse({
            "ok": True,
            "task": _serialize_task(task),
        }, status=201)

    except Exception as e:
        return _internal_api_error()


@require_http_methods(["PATCH", "DELETE"])
def teacher_session_detail_api(request: HttpRequest, session_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    s = _require_session_owner_or_404(session_id, teacher)

    try:
        if request.method == "DELETE":
            if SessionTask.objects.filter(session=s).exists():
                return JsonResponse({"ok": False, "error": "cannot delete session with tasks"}, status=409)
            if StudentSession.objects.filter(session=s).exists():
                return JsonResponse({"ok": False, "error": "cannot delete session with student activity"}, status=409)
            s.delete()
            return JsonResponse({"ok": True})

        data = _json_body(request)

        if "title" in data:
            title = (data.get("title") or "").strip()
            if not title:
                return JsonResponse({"ok": False, "error": "title cannot be empty"}, status=400)
            s.title = title

        if "description" in data:
            s.description = data.get("description") or ""

        if "starts_at" in data:
            s.starts_at = _parse_dt_or_none(data.get("starts_at") or "")

        if "ends_at" in data:
            s.ends_at = _parse_dt_or_none(data.get("ends_at") or "")

        if "status" in data:
            status = _normalize_session_status_in(data.get("status") or "")
            if status not in SESSION_STATUSES:
                return JsonResponse({"ok": False, "error": "invalid status"}, status=400)
            s.status = status

        if "is_shared_template" in data:
            s.is_shared_template = bool(data.get("is_shared_template"))

        if s.starts_at and s.ends_at and s.ends_at <= s.starts_at:
            return JsonResponse({"ok": False, "error": "ends_at must be after starts_at"}, status=400)

        if "class_group_ids" in data:
            class_ids = data.get("class_group_ids") or []
            if not isinstance(class_ids, list):
                return JsonResponse({"ok": False, "error": "class_group_ids must be a list"}, status=400)

            clean_ids = []
            for cid in class_ids:
                try:
                    clean_ids.append(int(cid))
                except (TypeError, ValueError):
                    return JsonResponse({"ok": False, "error": "class_group_ids must contain integers"}, status=400)

            existing_ids = set(ClassGroup.objects.filter(owner=teacher, id__in=clean_ids).values_list("id", flat=True))
            missing = [cid for cid in clean_ids if cid not in existing_ids]
            if missing:
                return JsonResponse({"ok": False, "error": f"Some classes do not exist: {missing}"}, status=400)

            with transaction.atomic():
                s.save()
                SessionClass.objects.filter(session=s).delete()
                SessionClass.objects.bulk_create(
                    [SessionClass(session=s, class_group_id=cid) for cid in clean_ids]
                )

            return JsonResponse({"ok": True, "session": _serialize_session(s)})

        s.save()
        return JsonResponse({"ok": True, "session": _serialize_session(s)})

    except Exception as e:
        return _internal_api_error()


@require_GET
def teacher_session_classes_api(request: HttpRequest, session_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()
    session = _require_session_owner_or_404(session_id, teacher)
    class_ids = list(SessionClass.objects.filter(session=session).values_list("class_group_id", flat=True))
    return JsonResponse({"ok": True, "class_ids": class_ids})


@require_POST
def teacher_session_assign_classes_api(request: HttpRequest, session_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    session = _require_session_owner_or_404(session_id, teacher)

    try:
        data = _json_body(request)
        raw_ids = data.get("class_ids") or data.get("class_group_ids") or []

        if not isinstance(raw_ids, list):
            return JsonResponse({"ok": False, "error": "class_ids must be a list"}, status=400)

        clean_ids = []
        for cid in raw_ids:
            try:
                clean_ids.append(int(cid))
            except (TypeError, ValueError):
                return JsonResponse({"ok": False, "error": "class_ids must contain integers"}, status=400)

        existing_ids = set(ClassGroup.objects.filter(owner=teacher, id__in=clean_ids).values_list("id", flat=True))
        missing = [cid for cid in clean_ids if cid not in existing_ids]
        if missing:
            return JsonResponse({"ok": False, "error": f"Some classes do not exist: {missing}"}, status=400)

        with transaction.atomic():
            SessionClass.objects.filter(session=session).delete()
            SessionClass.objects.bulk_create(
                [SessionClass(session=session, class_group_id=cid) for cid in clean_ids]
            )

        return JsonResponse({"ok": True, "class_ids": clean_ids})

    except Exception as e:
        return _internal_api_error()


# -------------------------
# Teacher tasks / tests / fragments API
# -------------------------



@require_http_methods(["GET", "PATCH", "DELETE"])
def teacher_task_detail_api(request: HttpRequest, task_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    task = _require_task_owner_or_404(task_id, teacher)

    if request.method == "GET":
        return JsonResponse({"ok": True, "task": _serialize_task(task)})

    if request.method == "DELETE":
        task.delete()
        return JsonResponse({"ok": True})

    data = _json_body(request)
    if "position" in data:
        try:
            task.position = int(data.get("position") or 1)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "position must be integer"}, status=400)
        if task.position < 1:
            return JsonResponse({"ok": False, "error": "position must be >= 1"}, status=400)
        if _is_module_position_taken(task.session, task.position, skip_type="coding_task", skip_id=task.id):
            return JsonResponse({"ok": False, "error": "position is already used"}, status=409)
    if "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            return JsonResponse({"ok": False, "error": "title cannot be empty"}, status=400)
        task.title = title
    if "statement" in data:
        task.statement = data.get("statement") or ""
    if "constraints" in data:
        task.constraints = data.get("constraints") or ""
    if "programming_language" in data:
        programming_language = str(data.get("programming_language") or "").strip()
        if programming_language not in {
            SessionTask.ProgrammingLanguage.PYTHON,
            SessionTask.ProgrammingLanguage.CPP,
        }:
            return JsonResponse({"ok": False, "error": "invalid programming_language"}, status=400)
        task.programming_language = programming_language

    if any(k in data for k in {
        "hints_enabled",
        "hint1_enabled",
        "hint2_enabled",
        "hint3_enabled",
        "hint1_unlock_attempts",
        "hint2_unlock_attempts",
        "hint3_unlock_attempts",
    }):
        hints_cfg = _task_hints_from_payload(data, task)
        task.hints_enabled = hints_cfg["hints_enabled"]
        task.hint1_enabled = hints_cfg["hint1_enabled"]
        task.hint2_enabled = hints_cfg["hint2_enabled"]
        task.hint3_enabled = hints_cfg["hint3_enabled"]
        task.hint1_unlock_attempts = hints_cfg["hint1_unlock_attempts"]
        task.hint2_unlock_attempts = hints_cfg["hint2_unlock_attempts"]
        task.hint3_unlock_attempts = hints_cfg["hint3_unlock_attempts"]

    task.save()
    return JsonResponse({"ok": True, "task": _serialize_task(task)})


@require_http_methods(["GET", "POST"])
def teacher_task_tests_api(request: HttpRequest, task_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    task = _require_task_owner_or_404(task_id, teacher)

    if request.method == "GET":
        tests = TaskTestCase.objects.filter(task=task).order_by("ordinal", "id")
        return JsonResponse({"ok": True, "tests": [_serialize_testcase(t) for t in tests]})

    data = _json_body(request)
    try:
        ordinal = int(data.get("ordinal") or 1)
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "ordinal must be integer"}, status=400)

    tc = TaskTestCase.objects.create(
        task=task,
        ordinal=ordinal,
        stdin=data.get("stdin") or "",
        expected_stdout=data.get("expected_stdout") or "",
        is_visible=bool(data.get("is_visible", False)),
    )
    return JsonResponse({"ok": True, "test": _serialize_testcase(tc)}, status=201)


@require_http_methods(["PATCH", "DELETE"])
def teacher_test_detail_api(request: HttpRequest, test_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    tc = get_object_or_404(TaskTestCase.objects.select_related("task__session"), id=test_id, task__session__author=teacher)

    if request.method == "DELETE":
        tc.delete()
        return JsonResponse({"ok": True})

    data = _json_body(request)
    if "ordinal" in data:
        try:
            tc.ordinal = int(data.get("ordinal") or 1)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "ordinal must be integer"}, status=400)
    if "stdin" in data:
        tc.stdin = data.get("stdin") or ""
    if "expected_stdout" in data:
        tc.expected_stdout = data.get("expected_stdout") or ""
    if "is_visible" in data:
        tc.is_visible = bool(data.get("is_visible"))

    tc.save()
    return JsonResponse({"ok": True, "test": _serialize_testcase(tc)})


@require_http_methods(["GET", "POST"])
def teacher_task_fragments_api(request: HttpRequest, task_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    task = _require_task_owner_or_404(task_id, teacher)

    if request.method == "GET":
        frags = TaskCodeFragment.objects.filter(task=task).order_by("position", "id")
        return JsonResponse({"ok": True, "fragments": [_serialize_fragment(f) for f in frags]})

    data = _json_body(request)
    position = (data.get("position") or "").strip()
    if position not in {TaskCodeFragment.Position.TOP, TaskCodeFragment.Position.BOTTOM}:
        return JsonResponse({"ok": False, "error": "invalid position"}, status=400)
    code = data.get("code") or ""
    if not str(code).strip():
        return JsonResponse({"ok": False, "error": "code is required"}, status=400)

    frag = TaskCodeFragment.objects.create(
        task=task,
        position=position,
        title=(data.get("title") or "").strip(),
        code=code,
        is_active=bool(data.get("is_active", True)),
    )
    return JsonResponse({"ok": True, "fragment": _serialize_fragment(frag)}, status=201)

@require_http_methods(["PUT"])
def teacher_session_hidden_text_control_api(request: HttpRequest, session_id: int):
    """Allow or forbid student self-viewing for every hidden-text block of a session.

    Per-block flags stay editable afterwards for finer control.
    """
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()
    session = _require_session_owner_or_404(session_id, teacher)
    allowed = _json_body(request).get("allowed")
    if type(allowed) is not bool:
        return JsonResponse({"ok": False, "error": "allowed must be boolean"}, status=400)
    blocks = TheoryMaterialBlock.objects.filter(
        module__session=session, block_type=TheoryMaterialBlock.BlockType.HIDDEN_TEXT,
    )
    updated = blocks.exclude(student_can_reveal=allowed).update(student_can_reveal=allowed)
    return JsonResponse({"ok": True, "allowed": allowed, "updated": updated, "total": blocks.count()})


@require_http_methods(["GET", "POST"])
def teacher_theory_modules_api(request: HttpRequest, session_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    session = _require_session_owner_or_404(session_id, teacher)

    try:
        if request.method == "GET":
            modules = (
                TheoryMaterialModule.objects
                .filter(session=session)
                .prefetch_related("blocks")
                .order_by("position", "id")
            )
            return JsonResponse({
                "ok": True,
                "modules": [_serialize_theory_module(m) for m in modules],
            })

        data = _json_body(request)

        title = (data.get("title") or "").strip()
        topic = (data.get("topic") or "").strip()
        ai_prompt = (data.get("ai_prompt") or "").strip()

        if not title:
            return JsonResponse({"ok": False, "error": "title is required"}, status=400)

        try:
            position = int(data.get("position") or 1)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "position must be integer"}, status=400)

        if position < 1:
            return JsonResponse({"ok": False, "error": "position must be >= 1"}, status=400)

        if _is_module_position_taken(session, position):
            return JsonResponse(
                {"ok": False, "error": "position is already used by another module"},
                status=409,
            )

        module = TheoryMaterialModule.objects.create(
            session=session,
            position=position,
            title=title,
            topic=topic,
            ai_prompt=ai_prompt,
        )

        return JsonResponse({"ok": True, "module": _serialize_theory_module(module)}, status=201)

    except Exception as e:
        return _internal_api_error()


@require_http_methods(["GET", "PATCH", "DELETE"])
def teacher_theory_module_detail_api(request: HttpRequest, module_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    module = get_object_or_404(TheoryMaterialModule.objects.prefetch_related("blocks").select_related("session"), id=module_id, session__author=teacher)

    try:
        if request.method == "GET":
            return JsonResponse({"ok": True, "module": _serialize_theory_module(module)})

        if request.method == "DELETE":
            module.delete()
            return JsonResponse({"ok": True})

        data = _json_body(request)

        if "title" in data:
            title = (data.get("title") or "").strip()
            if not title:
                return JsonResponse({"ok": False, "error": "title cannot be empty"}, status=400)
            module.title = title

        if "topic" in data:
            module.topic = (data.get("topic") or "").strip()

        if "ai_prompt" in data:
            module.ai_prompt = data.get("ai_prompt") or ""

        if "is_active" in data:
            module.is_active = bool(data.get("is_active"))

        if "position" in data:
            try:
                position = int(data.get("position"))
            except (TypeError, ValueError):
                return JsonResponse({"ok": False, "error": "position must be integer"}, status=400)

            if position < 1:
                return JsonResponse({"ok": False, "error": "position must be >= 1"}, status=400)

            if _is_module_position_taken(module.session, position, skip_type="theory_material", skip_id=module.id):
                return JsonResponse(
                    {"ok": False, "error": "position is already used by another module"},
                    status=409,
                )

            module.position = position

        module.save()
        return JsonResponse({"ok": True, "module": _serialize_theory_module(module)})

    except Exception as e:
        return _internal_api_error()


@require_http_methods(["GET", "POST"])
def teacher_theory_blocks_api(request: HttpRequest, module_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    module = get_object_or_404(TheoryMaterialModule.objects.select_related("session"), id=module_id, session__author=teacher)

    try:
        if request.method == "GET":
            blocks = TheoryMaterialBlock.objects.filter(module=module).order_by("ordinal", "id")
            return JsonResponse({
                "ok": True,
                "blocks": [_serialize_theory_block(b) for b in blocks],
            })

        data = _json_body(request)

        block_type = (data.get("block_type") or "").strip()
        heading_level = (data.get("heading_level") or "").strip()
        content = (data.get("content") or "").rstrip()

        try:
            ordinal = int(data.get("ordinal") or 1)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "ordinal must be integer"}, status=400)

        if ordinal < 1:
            return JsonResponse({"ok": False, "error": "ordinal must be >= 1"}, status=400)

        if block_type not in TheoryMaterialBlock.BlockType.values:
            return JsonResponse({"ok": False, "error": "invalid block_type"}, status=400)

        if not content.strip():
            return JsonResponse({"ok": False, "error": "content is required"}, status=400)

        media_error = _theory_media_error(block_type, content)
        if media_error:
            return JsonResponse({"ok": False, "error": media_error}, status=400)

        if block_type == TheoryMaterialBlock.BlockType.HEADING:
            if heading_level not in {TheoryMaterialBlock.HeadingLevel.H1, TheoryMaterialBlock.HeadingLevel.H2}:
                return JsonResponse({"ok": False, "error": "heading_level must be h1 or h2"}, status=400)
        else:
            heading_level = ""

        try:
            student_can_reveal = _theory_block_student_reveal(data, block_type)
        except ValueError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)

        if TheoryMaterialBlock.objects.filter(module=module, ordinal=ordinal).exists():
            return JsonResponse({"ok": False, "error": "ordinal is already used"}, status=409)

        block = TheoryMaterialBlock.objects.create(
            module=module,
            ordinal=ordinal,
            block_type=block_type,
            heading_level=heading_level,
            content=content,
            student_can_reveal=student_can_reveal,
        )

        return JsonResponse({"ok": True, "block": _serialize_theory_block(block)}, status=201)

    except Exception as e:
        return _internal_api_error()


@require_http_methods(["PATCH", "DELETE"])
def teacher_theory_block_detail_api(request: HttpRequest, block_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    block = get_object_or_404(
        TheoryMaterialBlock.objects.select_related("module__session"),
        id=block_id,
        module__session__author=teacher,
    )

    try:
        if request.method == "DELETE":
            block.delete()
            return JsonResponse({"ok": True})

        data = _json_body(request)

        if "ordinal" in data:
            try:
                ordinal = int(data.get("ordinal"))
            except (TypeError, ValueError):
                return JsonResponse({"ok": False, "error": "ordinal must be integer"}, status=400)

            if ordinal < 1:
                return JsonResponse({"ok": False, "error": "ordinal must be >= 1"}, status=400)

            conflict = TheoryMaterialBlock.objects.filter(
                module=block.module,
                ordinal=ordinal,
            ).exclude(id=block.id).exists()

            if conflict:
                return JsonResponse({"ok": False, "error": "ordinal is already used"}, status=409)

            block.ordinal = ordinal

        if "block_type" in data:
            block_type = (data.get("block_type") or "").strip()
            if block_type not in TheoryMaterialBlock.BlockType.values:
                return JsonResponse({"ok": False, "error": "invalid block_type"}, status=400)
            block.block_type = block_type

        if "heading_level" in data:
            heading_level = (data.get("heading_level") or "").strip()
            if block.block_type == TheoryMaterialBlock.BlockType.HEADING:
                if heading_level not in {TheoryMaterialBlock.HeadingLevel.H1, TheoryMaterialBlock.HeadingLevel.H2}:
                    return JsonResponse({"ok": False, "error": "heading_level must be h1 or h2"}, status=400)
                block.heading_level = heading_level
            else:
                block.heading_level = ""

        if "content" in data:
            content = (data.get("content") or "").rstrip()
            if not content.strip():
                return JsonResponse({"ok": False, "error": "content cannot be empty"}, status=400)
            block.content = content

        if block.block_type != TheoryMaterialBlock.BlockType.HEADING:
            block.heading_level = ""

        try:
            if "student_can_reveal" in data:
                block.student_can_reveal = _theory_block_student_reveal(data, block.block_type)
            elif block.block_type != TheoryMaterialBlock.BlockType.HIDDEN_TEXT:
                block.student_can_reveal = False
        except ValueError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)

        media_error = _theory_media_error(block.block_type, block.content)
        if media_error:
            return JsonResponse({"ok": False, "error": media_error}, status=400)

        block.save()
        return JsonResponse({"ok": True, "block": _serialize_theory_block(block)})

    except Exception as e:
        return _internal_api_error()


@require_POST
def teacher_generate_theory_module_api(request: HttpRequest, module_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    module = get_object_or_404(TheoryMaterialModule.objects.select_related("session"), id=module_id, session__author=teacher)

    try:
        data = _json_body(request)
        prompt = (data.get("prompt") or module.ai_prompt or "").strip()

        if request_is_limited(
            "teacher_openai_generation",
            str(teacher.id),
            limit=int(getattr(settings, "TEACHER_AI_HOURLY_LIMIT", 30)),
            window_seconds=3600,
        ):
            response = JsonResponse(
                {"ok": False, "error": "AI generation limit exceeded"},
                status=429,
            )
            response["Retry-After"] = "3600"
            return response

        if not prompt:
            return JsonResponse({"ok": False, "error": "prompt is required"}, status=400)

        prompt_snapshot = build_theory_material_prompt_snapshot(
            session_title=module.session.title,
            session_description=module.session.description,
            module_title=module.title,
            topic=module.topic,
            teacher_prompt=prompt,
        )

        out = call_openai_theory_material(prompt_snapshot)
        payload = out.get("data") or {}
        title = (payload.get("title") or "").strip()
        blocks = payload.get("blocks") or []

        clean_blocks = []
        used_ordinals = set()
        for raw in blocks:
            ordinal = int(raw.get("ordinal") or 0)
            block_type = (raw.get("block_type") or "").strip()
            heading_level = (raw.get("heading_level") or "").strip()
            content = (raw.get("content") or "").rstrip()
            if ordinal < 1 or ordinal in used_ordinals or not content:
                continue
            if block_type not in TheoryMaterialBlock.BlockType.values or _theory_media_error(block_type, content):
                continue
            if block_type == "heading" and heading_level not in {"h1", "h2"}:
                heading_level = "h2"
            if block_type != "heading":
                heading_level = ""
            used_ordinals.add(ordinal)
            clean_blocks.append({
                "ordinal": ordinal, "block_type": block_type, "heading_level": heading_level, "content": content,
            })

        try:
            clean_blocks = normalize_theory_disclosures(clean_blocks)
        except ValueError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=502)
        if not clean_blocks:
            return JsonResponse({"ok": False, "error": "AI returned no valid blocks"}, status=502)

        with transaction.atomic():
            module = TheoryMaterialModule.objects.select_for_update().get(id=module.id)
            if title:
                module.title = title
            module.ai_prompt = prompt
            module.save(update_fields=["title", "ai_prompt", "updated_at"])
            module.blocks.all().delete()
            TheoryMaterialBlock.objects.bulk_create([
                TheoryMaterialBlock(module=module, **block) for block in clean_blocks
            ])

        module = TheoryMaterialModule.objects.prefetch_related("blocks").get(id=module.id)
        return JsonResponse({"ok": True, "module": _serialize_theory_module(module)})

    except Exception as e:
        return _internal_api_error()


@require_http_methods(["GET", "POST"])
def teacher_theory_quizzes_api(request: HttpRequest, session_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    session = _require_session_owner_or_404(session_id, teacher)

    try:
        if request.method == "GET":
            modules = (
                TheoryQuizModule.objects
                .filter(session=session)
                .prefetch_related("questions__choices", "questions__pairs")
                .order_by("position", "id")
            )
            return JsonResponse({"ok": True, "modules": [_serialize_theory_quiz_module(m) for m in modules]})

        data = _json_body(request)
        title = (data.get("title") or "").strip()
        topic = (data.get("topic") or "").strip()
        instructions = (data.get("instructions") or "").strip()

        if not title:
            return JsonResponse({"ok": False, "error": "title is required"}, status=400)

        try:
            position = int(data.get("position") or 1)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "position must be integer"}, status=400)

        if position < 1:
            return JsonResponse({"ok": False, "error": "position must be >= 1"}, status=400)

        if _is_module_position_taken(session, position):
            return JsonResponse({"ok": False, "error": "position is already used by another module"}, status=409)

        module = TheoryQuizModule.objects.create(
            session=session,
            position=position,
            title=title,
            topic=topic,
            instructions=instructions,
        )
        return JsonResponse({"ok": True, "module": _serialize_theory_quiz_module(module)}, status=201)

    except Exception as e:
        return _internal_api_error()


@require_http_methods(["GET", "PATCH", "DELETE"])
def teacher_theory_quiz_detail_api(request: HttpRequest, module_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    module = get_object_or_404(
        TheoryQuizModule.objects.prefetch_related("questions__choices", "questions__pairs"),
        id=module_id,
        session__author=teacher,
    )

    try:
        if request.method == "GET":
            return JsonResponse({"ok": True, "module": _serialize_theory_quiz_module(module)})

        if request.method == "DELETE":
            module.delete()
            return JsonResponse({"ok": True})

        data = _json_body(request)
        if "title" in data:
            title = (data.get("title") or "").strip()
            if not title:
                return JsonResponse({"ok": False, "error": "title cannot be empty"}, status=400)
            module.title = title
        if "topic" in data:
            module.topic = (data.get("topic") or "").strip()
        if "instructions" in data:
            module.instructions = data.get("instructions") or ""
        if "is_active" in data:
            module.is_active = bool(data.get("is_active"))
        if "position" in data:
            try:
                position = int(data.get("position"))
            except (TypeError, ValueError):
                return JsonResponse({"ok": False, "error": "position must be integer"}, status=400)
            if position < 1:
                return JsonResponse({"ok": False, "error": "position must be >= 1"}, status=400)
            if _is_module_position_taken(module.session, position, skip_type="theory_quiz", skip_id=module.id):
                return JsonResponse({"ok": False, "error": "position is already used by another module"}, status=409)
            module.position = position

        module.save()
        module = TheoryQuizModule.objects.prefetch_related("questions__choices", "questions__pairs").get(id=module.id)
        return JsonResponse({"ok": True, "module": _serialize_theory_quiz_module(module)})

    except Exception as e:
        return _internal_api_error()


@require_http_methods(["GET", "POST"])
def teacher_theory_quiz_questions_api(request: HttpRequest, module_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    module = get_object_or_404(TheoryQuizModule, id=module_id, session__author=teacher)

    try:
        if request.method == "GET":
            questions = (
                TheoryQuizQuestion.objects.filter(module=module)
                .prefetch_related("choices", "pairs")
                .order_by("ordinal", "id")
            )
            return JsonResponse({"ok": True, "questions": [_serialize_theory_quiz_question(q) for q in questions]})

        data = _json_body(request)
        try:
            ordinal = int(data.get("ordinal") or 1)
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "ordinal must be integer"}, status=400)
        if ordinal < 1:
            return JsonResponse({"ok": False, "error": "ordinal must be >= 1"}, status=400)
        if TheoryQuizQuestion.objects.filter(module=module, ordinal=ordinal).exists():
            return JsonResponse({"ok": False, "error": "ordinal is already used"}, status=409)

        parsed, error = _parse_theory_quiz_question_payload(data)
        if error:
            return error

        with transaction.atomic():
            question = TheoryQuizQuestion.objects.create(
                module=module,
                ordinal=ordinal,
                question_type=parsed["question_type"],
                prompt=parsed["prompt"],
                model_answer=parsed["model_answer"],
                accept_suitable_answer=parsed["accept_suitable_answer"],
            )

            if parsed["choices"]:
                TheoryQuizChoice.objects.bulk_create([
                    TheoryQuizChoice(question=question, **row) for row in parsed["choices"]
                ])
            if parsed["pairs"]:
                TheoryQuizMatchPair.objects.bulk_create([
                    TheoryQuizMatchPair(question=question, **row) for row in parsed["pairs"]
                ])

        question = TheoryQuizQuestion.objects.prefetch_related("choices", "pairs").get(id=question.id)
        return JsonResponse({"ok": True, "question": _serialize_theory_quiz_question(question)}, status=201)

    except Exception as e:
        return _internal_api_error()


@require_http_methods(["PATCH", "DELETE"])
def teacher_theory_quiz_question_detail_api(request: HttpRequest, question_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    question = get_object_or_404(
        TheoryQuizQuestion.objects.select_related("module").prefetch_related("choices", "pairs"),
        id=question_id,
        module__session__author=teacher,
    )

    try:
        if request.method == "DELETE":
            question.delete()
            return JsonResponse({"ok": True})

        data = _json_body(request)
        if "ordinal" in data:
            try:
                ordinal = int(data.get("ordinal"))
            except (TypeError, ValueError):
                return JsonResponse({"ok": False, "error": "ordinal must be integer"}, status=400)
            if ordinal < 1:
                return JsonResponse({"ok": False, "error": "ordinal must be >= 1"}, status=400)
            conflict = TheoryQuizQuestion.objects.filter(module=question.module, ordinal=ordinal).exclude(id=question.id).exists()
            if conflict:
                return JsonResponse({"ok": False, "error": "ordinal is already used"}, status=409)
            question.ordinal = ordinal

        merged = {
            "question_type": data.get("question_type", question.question_type),
            "prompt": data.get("prompt", question.prompt),
            "model_answer": data.get("model_answer", question.model_answer),
            "accept_suitable_answer": data.get("accept_suitable_answer", question.accept_suitable_answer),
            "choices": data.get("choices", [
                {"text": x.text, "is_correct": x.is_correct} for x in question.choices.all().order_by("ordinal", "id")
            ]),
            "pairs": data.get("pairs", [
                {"left_text": x.left_text, "right_text": x.right_text} for x in question.pairs.all().order_by("ordinal", "id")
            ]),
        }

        parsed, error = _parse_theory_quiz_question_payload(merged)
        if error:
            return error

        with transaction.atomic():
            question.question_type = parsed["question_type"]
            question.prompt = parsed["prompt"]
            question.model_answer = parsed["model_answer"]
            question.accept_suitable_answer = parsed["accept_suitable_answer"]
            question.save()

            TheoryQuizChoice.objects.filter(question=question).delete()
            TheoryQuizMatchPair.objects.filter(question=question).delete()

            if parsed["choices"]:
                TheoryQuizChoice.objects.bulk_create([
                    TheoryQuizChoice(question=question, **row) for row in parsed["choices"]
                ])
            if parsed["pairs"]:
                TheoryQuizMatchPair.objects.bulk_create([
                    TheoryQuizMatchPair(question=question, **row) for row in parsed["pairs"]
                ])

        question = TheoryQuizQuestion.objects.prefetch_related("choices", "pairs").get(id=question.id)
        return JsonResponse({"ok": True, "question": _serialize_theory_quiz_question(question)})

    except Exception as e:
        return _internal_api_error()

@require_http_methods(["PATCH", "DELETE"])
def teacher_fragment_detail_api(request: HttpRequest, frag_id: int):
    teacher = _get_logged_in_teacher(request)
    if not teacher:
        return _teacher_api_unauthorized()

    frag = get_object_or_404(
        TaskCodeFragment.objects.select_related("task__session"),
        id=frag_id,
        task__session__author=teacher,
    )

    if request.method == "DELETE":
        frag.delete()
        return JsonResponse({"ok": True})

    data = _json_body(request)
    if "position" in data:
        position = (data.get("position") or "").strip()
        if position not in {TaskCodeFragment.Position.TOP, TaskCodeFragment.Position.BOTTOM}:
            return JsonResponse({"ok": False, "error": "invalid position"}, status=400)
        frag.position = position
    if "title" in data:
        frag.title = (data.get("title") or "").strip()
    if "code" in data:
        code = data.get("code") or ""
        if not str(code).strip():
            return JsonResponse({"ok": False, "error": "code is required"}, status=400)
        frag.code = code
    if "is_active" in data:
        frag.is_active = bool(data.get("is_active"))

    frag.save()
    return JsonResponse({"ok": True, "fragment": _serialize_fragment(frag)})


# -------------------------
# UI language
# -------------------------

@require_POST
def set_ui_language(request):
    lang = (request.POST.get("lang") or "").strip()
    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER") or "/teacher/"
    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = "/teacher/"

    if lang not in SUPPORTED_UI_LANGS:
        lang = "ru"

    request.session["ui_lang"] = lang
    request.session.modified = True

    response = redirect(next_url)
    response.set_cookie("ui_lang", lang, max_age=60 * 60 * 24 * 365, samesite="Lax")
    return response

def _build_dashboard_analytics_context(request: HttpRequest) -> dict:
    teacher = _get_logged_in_teacher(request)
    owned_class_ids = _teacher_owned_class_ids(teacher) if teacher else []
    class_id = _get_persisted_dashboard_class_id(request)
    show_success = True
    show_hints = True

    classes = (ClassGroup.objects.filter(owner=teacher) if teacher else ClassGroup.objects.all()).order_by("name")
    students_qs = Student.objects.filter(is_active=True).select_related("class_group").order_by("class_group__name", "full_name")
    if teacher:
        students_qs = students_qs.filter(class_group_id__in=owned_class_ids)
    if class_id.isdigit():
        students_qs = students_qs.filter(
            class_memberships__class_group_id=int(class_id)
        ).distinct()

    sub_qs = Submission.objects.select_related("progress__student_session__session", "progress__student_session__student")
    if teacher:
        sub_qs = sub_qs.filter(progress__student_session__student__class_group_id__in=owned_class_ids)
    if class_id.isdigit():
        sub_qs = sub_qs.filter(
            progress__student_session__student__class_memberships__class_group_id=int(class_id),
            progress__student_session__session__sessionclass__class_group_id=int(class_id),
        )

    per_session = (
        sub_qs.values("progress__student_session__session_id", "progress__student_session__session__title")
        .annotate(
            total_sub=Count("id"),
            accepted=Count("id", filter=Q(verdict=Submission.Verdict.ACCEPTED)),
        )
        .order_by("progress__student_session__session_id")
    )

    agg_qs = ActivityAggregate.objects.select_related(
        "progress__student_session__session",
        "progress__student_session__student",
    )
    if teacher:
        agg_qs = agg_qs.filter(progress__student_session__student__class_group_id__in=owned_class_ids)
    if class_id.isdigit():
        agg_qs = agg_qs.filter(
            progress__student_session__student__class_memberships__class_group_id=int(class_id),
            progress__student_session__session__sessionclass__class_group_id=int(class_id),
        )

    per_session_hints = (
        agg_qs.values("progress__student_session__session_id")
        .annotate(
            hint1_sum=Sum("hint1_requests"),
            hint2_sum=Sum("hint2_requests"),
            hint3_sum=Sum("hint3_requests"),
        )
    )
    hints_map = {
        x["progress__student_session__session_id"]: (
            (x.get("hint1_sum") or 0)
            + (x.get("hint2_sum") or 0)
            + (x.get("hint3_sum") or 0)
        )
        for x in per_session_hints
    }

    labels, totals, accepted, hints = [], [], [], []
    for row in per_session:
        sid = row["progress__student_session__session_id"]
        title = row["progress__student_session__session__title"] or f"Session {sid}"
        labels.append(title)
        totals.append(row["total_sub"] or 0)
        accepted.append(row["accepted"] or 0)
        hints.append(hints_map.get(sid, 0))

    other_max = max(accepted + hints) if (accepted or hints) else 1
    totals_scaled, scale_factor = _scale_totals_if_needed(totals, other_max)

    session_chart = {
        "labels": labels,
        "datasets": {"totals": totals_scaled, "accepted": accepted, "hints": hints},
        "scale_factor": scale_factor,
    }

    ss_qs = StudentSession.objects.select_related("student", "session")
    if teacher:
        ss_qs = ss_qs.filter(student__class_group_id__in=owned_class_ids)
    if class_id.isdigit():
        ss_qs = ss_qs.filter(
            student__class_memberships__class_group_id=int(class_id),
            session__sessionclass__class_group_id=int(class_id),
        )

    sessions_count_map = {
        x["student_id"]: x["c"]
        for x in ss_qs.values("student_id").annotate(c=Count("id"))
    }

    sub_per_student = (
        sub_qs.values("progress__student_session__student_id")
        .annotate(
            total_sub=Count("id"),
            accepted=Count("id", filter=Q(verdict=Submission.Verdict.ACCEPTED)),
        )
    )
    sub_map = {
        x["progress__student_session__student_id"]: (x["total_sub"] or 0, x["accepted"] or 0)
        for x in sub_per_student
    }

    hints_per_student = (
        agg_qs.values("progress__student_session__student_id")
        .annotate(
            hint1_sum=Sum("hint1_requests"),
            hint2_sum=Sum("hint2_requests"),
            hint3_sum=Sum("hint3_requests"),
        )
    )
    hints_student_map = {
        x["progress__student_session__student_id"]: (
            (x.get("hint1_sum") or 0)
            + (x.get("hint2_sum") or 0)
            + (x.get("hint3_sum") or 0)
        )
        for x in hints_per_student
    }

    from .exam_views import build_teacher_exam_analytics

    exam_analytics = build_teacher_exam_analytics(
        teacher,
        int(class_id) if teacher and class_id.isdigit() else None,
    ) if teacher else {"chart": {"labels": []}, "students": {}}
    student_cards = []
    for st in students_qs:
        sc = sessions_count_map.get(st.id, 0) or 0
        total_s, acc_s = sub_map.get(st.id, (0, 0))
        hint_s = hints_student_map.get(st.id, 0)
        denom = sc if sc > 0 else 1

        exam_row = exam_analytics["students"].get(st.id, {})
        student_cards.append({
            "id": st.id,
            "name": st.full_name,
            "class_name": st.class_group.name if st.class_group_id else "—",
            "sessions_count": sc,
            "avg_total": round(total_s / denom, 2),
            "avg_accepted": round(acc_s / denom, 2),
            "avg_hints": round(hint_s / denom, 2),
            "exam_count": exam_row.get("exam_count", 0),
            "avg_teacher_percent": exam_row.get("avg_teacher_percent"),
            "avg_peer_percent": exam_row.get("avg_peer_percent"),
        })

    return {
        "classes": classes,
        "selected_class_id": int(class_id) if class_id.isdigit() else None,
        "show_success": show_success,
        "show_hints": show_hints,
        "session_chart_json": session_chart,
        "exam_chart_json": exam_analytics["chart"],
        "student_cards": student_cards,
    }
