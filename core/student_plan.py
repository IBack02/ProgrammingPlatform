"""'What to do next' block of the student dashboard.

Answers one question for the student: what needs attention now. It lists the
modules of the current lesson with their status, exams that are running for
the student's classes, peer reviews still to write and the latest exam
results, and picks one ``next_action`` to put on the main button.
"""

from __future__ import annotations

from django.db.models import Count, Max
from django.utils import timezone

from .models import (
    Exam,
    ExamAttempt,
    ExamClass,
    ExamQuestion,
    GameModule,
    GameParticipant,
    GameRound,
    PeerAssessmentAssignment,
    PeerAssessmentSession,
    SessionClass,
    SessionTask,
    StudentClassMembership,
    StudentTaskProgress,
    StudentTheoryQuizAttempt,
    TheoryMaterialModule,
    TheoryQuizModule,
)

DONE, IN_PROGRESS, NOT_STARTED = "done", "in_progress", "not_started"
MATERIAL, LIVE, WAITING = "material", "live", "waiting"
RESULTS_SHOWN = 3


def _class_ids(student) -> list[int]:
    ids = set(StudentClassMembership.objects.filter(student=student).values_list("class_group_id", flat=True))
    ids.add(student.class_group_id)
    return sorted(ids)


def _module_url(session_id: int, module_id: int, module_type: str) -> str:
    return f"/student/?session_id={session_id}&task_id={module_id}&module_type={module_type}"


def _current_session(sessions, ss_map):
    """The lesson running now, else the one the student opened most recently."""

    running = next((session for session in sessions if session.is_active_now()), None)
    if running:
        return running, True
    started = [session for session in sessions if session.id in ss_map]
    if not started:
        return None, False
    latest = max(
        started,
        key=lambda session: (
            ss_map[session.id].last_seen_at or ss_map[session.id].started_at or session.created_at
        ),
    )
    return latest, False


def _lesson_modules(student, session, ss, class_ids) -> list[dict]:
    rows = []

    progress = {}
    if ss:
        progress = {
            row.task_id: row
            for row in StudentTaskProgress.objects.filter(student_session=ss).select_related("task")
        }
    for task in SessionTask.objects.filter(session=session).order_by("position", "id"):
        record = progress.get(task.id)
        detail = {}
        if record and (record.status in (StudentTaskProgress.Status.SOLVED, StudentTaskProgress.Status.LOCKED) or record.solved_at):
            status = DONE
            detail["attempts"] = record.attempts_total
        elif record and (record.attempts_total or record.status == StudentTaskProgress.Status.IN_PROGRESS):
            status = IN_PROGRESS
            detail["attempts"] = record.attempts_total
            if task.hints_enabled:
                detail["hints_open"] = sum(
                    1 for level in (1, 2, 3)
                    if getattr(task, f"hint{level}_enabled") and getattr(record, f"hint{level}_unlocked_at")
                )
        else:
            status = NOT_STARTED
        rows.append({"id": task.id, "module_type": "coding_task", "position": task.position,
                     "title": task.title, "status": status, "detail": detail})

    for module in TheoryMaterialModule.objects.filter(session=session, is_active=True).order_by("position", "id"):
        rows.append({"id": module.id, "module_type": "theory_material", "position": module.position,
                     "title": module.title, "status": MATERIAL, "detail": {}})

    best_quiz = {}
    if ss:
        best_quiz = {
            row["module_id"]: row
            for row in StudentTheoryQuizAttempt.objects.filter(student_session=ss)
            .values("module_id").annotate(best=Max("score_percent"), attempts=Count("id"))
        }
    for module in TheoryQuizModule.objects.filter(session=session, is_active=True).order_by("position", "id"):
        quiz = best_quiz.get(module.id)
        rows.append({
            "id": module.id, "module_type": "theory_quiz", "position": module.position, "title": module.title,
            "status": DONE if quiz else NOT_STARTED,
            "detail": {"best_percent": float(quiz["best"]), "attempts": quiz["attempts"]} if quiz else {},
        })

    games = list(GameModule.objects.filter(session=session, is_active=True).order_by("position", "id"))
    if games:
        lesson_classes = set(
            SessionClass.objects.filter(session=session, class_group_id__in=class_ids).values_list("class_group_id", flat=True)
        )
        latest_round = {}
        for game_round in GameRound.objects.filter(module__in=games, class_group_id__in=lesson_classes).order_by("module_id", "-run_number", "-id"):
            latest_round.setdefault(game_round.module_id, game_round)
        participants = {
            row.round_id: row
            for row in GameParticipant.objects.filter(round__in=latest_round.values(), student=student)
        }
        for game in games:
            game_round = latest_round.get(game.id)
            participant = participants.get(game_round.id) if game_round else None
            detail = {}
            if participant and (participant.finish_place or game_round.status == GameRound.Status.FINISHED):
                status = DONE
                if participant.finish_place:
                    detail["place"] = participant.finish_place
            elif game_round and game_round.status in (GameRound.Status.LOBBY, GameRound.Status.RUNNING):
                status = LIVE
            else:
                status = WAITING
            rows.append({"id": game.id, "module_type": "game", "position": game.position,
                         "title": game.title, "status": status, "detail": detail})

    rows.sort(key=lambda row: (row["position"], row["module_type"], row["id"]))
    for row in rows:
        row["url"] = _module_url(session.id, row["id"], row["module_type"])
    return rows


def _running_exams(student, class_ids, now) -> list[dict]:
    exam_ids = ExamClass.objects.filter(class_group_id__in=class_ids).values_list("exam_id", flat=True)
    exams = list(Exam.objects.filter(id__in=exam_ids, status=Exam.Status.RUNNING).order_by("-created_at"))
    attempts = {
        row.exam_id: row
        for row in ExamAttempt.objects.filter(student=student, exam__in=exams)
    }
    rows = []
    for exam in exams:
        attempt = attempts.get(exam.id)
        if attempt is None:
            state = "available"
        elif attempt.status == ExamAttempt.Status.IN_PROGRESS and attempt.expires_at > now:
            state = "in_progress"
        else:
            continue  # Already submitted or expired: it shows up in the results.
        rows.append({
            "id": exam.id,
            "title": exam.title,
            "state": state,
            "duration_minutes": exam.duration_minutes,
            "expires_at": attempt.expires_at.isoformat() if state == "in_progress" else None,
            "url": f"/student/exams/?exam_id={exam.id}",
        })
    rows.sort(key=lambda row: row["state"] != "in_progress")
    return rows


def _pending_peer_reviews(student, class_ids) -> list[dict]:
    assignments = list(
        PeerAssessmentAssignment.objects.filter(
            reviewer=student,
            session__status=PeerAssessmentSession.Status.RUNNING,
            session__reviewer_class_id__in=class_ids,
        )
        .select_related("session", "exam_attempt")
        .annotate(reviewed=Count("reviews", distinct=True))
    )
    question_counts = {
        row["exam_id"]: row["count"]
        for row in ExamQuestion.objects.filter(exam_id__in={a.exam_attempt.exam_id for a in assignments})
        .values("exam_id").annotate(count=Count("id"))
    }
    sessions = {}
    for assignment in assignments:
        needed = question_counts.get(assignment.exam_attempt.exam_id, 0)
        row = sessions.setdefault(assignment.session_id, {
            "id": assignment.session_id, "title": assignment.session.title,
            "pending_works": 0, "total_works": 0, "url": "/student/peer-assessment/",
        })
        row["total_works"] += 1
        if assignment.reviewed < needed:
            row["pending_works"] += 1
    return [row for row in sessions.values() if row["pending_works"]]


def _latest_results(history: list[dict]) -> list[dict]:
    rows = []
    for row in reversed(history[-RESULTS_SHOWN:]):
        rows.append({
            "attempt_id": row["attempt_id"],
            "title": row["label"],
            "submitted_at": row["submitted_at"],
            "teacher_percent": row["teacher_percent"],
            "peer_percent": row["peer_percent"],
            "url": f"/student/exam-results/{row['attempt_id']}/",
        })
    return rows


def _next_action(lesson, exams, peer) -> dict | None:
    """One thing for the main button, most time-critical first."""

    exam = next((row for row in exams if row["state"] == "in_progress"), None)
    if exam:
        return {"kind": "exam", "title": exam["title"], "url": exam["url"]}
    if lesson:
        live = next((row for row in lesson["modules"] if row["status"] == LIVE), None)
        if live:
            return {"kind": "game", "title": live["title"], "url": live["url"]}
        todo = next((row for row in lesson["modules"] if row["status"] in (IN_PROGRESS, NOT_STARTED)), None)
        if todo:
            return {"kind": "module", "title": todo["title"], "url": todo["url"]}
    exam = next(iter(exams), None)
    if exam:
        return {"kind": "exam", "title": exam["title"], "url": exam["url"]}
    if peer:
        return {"kind": "peer", "title": peer[0]["title"], "url": peer[0]["url"]}
    return None


def build_student_plan(student, *, sessions, ss_map, exam_history) -> dict:
    now = timezone.now()
    class_ids = _class_ids(student)
    current, running = _current_session(sessions, ss_map)
    lesson = None
    if current:
        modules = _lesson_modules(student, current, ss_map.get(current.id), class_ids)
        counted = [row for row in modules if row["module_type"] in ("coding_task", "theory_quiz")]
        lesson = {
            "id": current.id,
            "title": current.title,
            "running": running,
            "ends_at": current.ends_at.isoformat() if current.ends_at else None,
            "done": sum(1 for row in counted if row["status"] == DONE),
            "total": len(counted),
            "modules": modules,
            "url": f"/student/?session_id={current.id}",
        }
    exams = _running_exams(student, class_ids, now)
    peer = _pending_peer_reviews(student, class_ids)
    return {
        "lesson": lesson,
        "exams": exams,
        "peer_reviews": peer,
        "results": _latest_results(exam_history),
        "next_action": _next_action(lesson, exams, peer),
    }
