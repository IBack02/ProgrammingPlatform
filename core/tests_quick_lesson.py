import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openai import RateLimitError
from openai.lib._pydantic import to_strict_json_schema

from .models import (
    ClassGroup, GameModule, MindRacePrompt, QuickLessonJob, Session, SessionClass, SessionTask,
    Teacher, TheoryMaterialBlock, TheoryMaterialModule, TheoryQuizModule, TheoryQuizQuestion,
)
from .quick_lesson import DEFAULT_MODEL, LessonDraft
from .security import auth_version


def lesson_draft(**overrides):
    draft = {
        "title": "Циклы for",
        "description": "Повторяем range и пишем первые циклы.",
        "topic": "for loops",
        "theory": [{
            "title": "Цикл for",
            "blocks": [
                {"block_type": "heading", "heading_level": "h1", "content": "Цикл for"},
                {"block_type": "text", "heading_level": "", "content": "Цикл повторяет действия."},
                {"block_type": "code", "heading_level": "", "content": "for i in range(3):\n    print(i)"},
                {"block_type": "text", "heading_level": "", "content": "Что выведет range(2)?"},
                {"block_type": "hidden_text", "heading_level": "", "content": "0 и 1"},
                {"block_type": "text", "heading_level": "", "content": "   "},
            ],
        }],
        "quizzes": [{
            "title": "Проверка",
            "instructions": "Ответьте на вопросы.",
            "questions": [
                {"question_type": "single_choice", "prompt": "Сколько раз выполнится range(3)?",
                 "choices": [{"text": "2", "is_correct": False}, {"text": "3", "is_correct": True},
                             {"text": "4", "is_correct": False}],
                 "model_answer": "", "pairs": []},
                # Two correct answers: dropped.
                {"question_type": "single_choice", "prompt": "Broken",
                 "choices": [{"text": "a", "is_correct": True}, {"text": "b", "is_correct": True},
                             {"text": "c", "is_correct": False}],
                 "model_answer": "", "pairs": []},
                # Five choices: trimmed to the correct one plus three wrong ones.
                {"question_type": "single_choice", "prompt": "Первое значение range(5)?",
                 "choices": [{"text": "1", "is_correct": False}, {"text": "2", "is_correct": False},
                             {"text": "0", "is_correct": True}, {"text": "3", "is_correct": False},
                             {"text": "5", "is_correct": False}],
                 "model_answer": "", "pairs": []},
                {"question_type": "open_answer", "prompt": "Зачем нужен цикл?", "choices": [],
                 "model_answer": "Чтобы повторять действия.", "pairs": []},
                {"question_type": "matching", "prompt": "Сопоставьте", "choices": [], "model_answer": "",
                 "pairs": [{"left_text": "range(2)", "right_text": "0, 1"},
                           {"left_text": "range(1, 3)", "right_text": "1, 2"}]},
            ],
        }],
        "coding_tasks": [{
            "title": "Сумма до N",
            "statement": "Дано N. Выведите сумму чисел от 1 до N.",
            "constraints": "1 <= N <= 1000",
            "tests": [
                {"stdin": "3\n", "expected_stdout": "6\n", "is_visible": False},
                {"stdin": "1\n", "expected_stdout": "1\n", "is_visible": False},
                {"stdin": "2\n", "expected_stdout": "", "is_visible": False},
            ],
        }, {
            "title": "No tests",
            "statement": "This task has no tests and is dropped.",
            "constraints": "",
            "tests": [],
        }],
        "games": [{
            "rubric": "mind_race",
            "title": "Гонка умов",
            "items": [
                {"text": "Функция range создаёт последовательность чисел.", "answer": "range"},
                {"text": "Answer missing from sentence.", "answer": "loop"},
            ],
        }],
    }
    draft.update(overrides)
    return draft


def completed(draft):
    return SimpleNamespace(
        id="resp_done", status="completed", output_text=json.dumps(draft, ensure_ascii=False),
        usage=SimpleNamespace(input_tokens=900, output_tokens=4200),
    )


def openai_client(parse=None, retrieve=None):
    """A client double shaped like ``with _get_openai_client() as c: c.with_options(...).responses``."""
    api = MagicMock()
    if parse is not None:
        api.responses.parse.side_effect = parse
    if retrieve is not None:
        api.responses.retrieve.side_effect = retrieve
    client = MagicMock()
    client.with_options.return_value = api
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    return client, api


def flex_unavailable():
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    return RateLimitError(
        "Flex capacity unavailable",
        response=httpx.Response(429, request=request),
        body={"code": "flex_unavailable", "message": "Flex capacity unavailable"},
    )


class QuickLessonTests(TestCase):
    def setUp(self):
        self.teacher = Teacher.objects.create(full_name="Teacher", pin_hash="!", is_active=True)
        self.group = ClassGroup.objects.create(name="8A", owner=self.teacher)
        self.start_url = reverse("teacher_quick_lesson_start")

    def sign_in(self, teacher):
        session = self.client.session
        session.update({"teacher_id": teacher.pk, "teacher_auth_version": auth_version(teacher.pin_hash)})
        session.save()

    def start(self, **payload):
        body = {"prompt": "Циклы for в Python для 8 класса",
                "counts": {"theory": 1, "quiz": 1, "coding": 2, "game": 1},
                "language": "ru", "class_ids": [self.group.pk]}
        body.update(payload)
        return self.client.post(self.start_url, data=json.dumps(body), content_type="application/json")

    def make_job(self, **fields):
        values = {
            "teacher": self.teacher, "prompt": "Циклы for", "response_id": "resp_1",
            "model_name": DEFAULT_MODEL, "service_tier": "flex",
            "options": {"counts": {"theory": 1, "quiz": 1, "coding": 2, "game": 1}, "language": "ru",
                        "programming_language": "python", "class_ids": [self.group.pk]},
        }
        values.update(fields)
        return QuickLessonJob.objects.create(**values)

    def poll(self, job):
        return self.client.get(reverse("teacher_quick_lesson_status", args=[job.pk]))

    def test_schema_is_strict_compatible(self):
        schema = to_strict_json_schema(LessonDraft)
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertFalse(schema["additionalProperties"])

    def test_requires_teacher_and_validates_input(self):
        self.assertEqual(self.start().status_code, 401)
        self.sign_in(self.teacher)
        self.assertEqual(self.client.get(self.start_url).status_code, 405)
        self.assertEqual(self.start(prompt="loops").status_code, 400)
        self.assertEqual(self.start(prompt="x" * 3001).status_code, 400)
        self.assertEqual(self.start(counts={}).status_code, 400)
        self.assertEqual(self.start(counts=["theory"]).status_code, 400)
        self.assertEqual(self.start(counts={"theory": 0, "quiz": 0, "coding": 0, "game": 0}).status_code, 400)
        self.assertEqual(self.start(counts={"essay": 1}).status_code, 400)
        self.assertEqual(self.start(counts={"theory": 4}).status_code, 400)
        self.assertEqual(self.start(counts={"coding": -1, "quiz": 1}).status_code, 400)
        self.assertEqual(self.start(counts={"quiz": True}).status_code, 400)
        self.assertEqual(self.start(counts={"quiz": "2"}).status_code, 400)
        foreign = ClassGroup.objects.create(name="9B", owner=Teacher.objects.create(full_name="Other", pin_hash="!"))
        self.assertEqual(self.start(class_ids=[foreign.pk]).status_code, 400)
        self.assertFalse(QuickLessonJob.objects.exists())

    @patch("core.quick_lesson._get_openai_client")
    def test_start_runs_in_background_on_flex(self, get_client):
        client, api = openai_client(parse=[SimpleNamespace(id="resp_42", status="queued")])
        get_client.return_value = client
        self.sign_in(self.teacher)
        response = self.start()
        self.assertEqual(response.status_code, 202, response.content)
        job = QuickLessonJob.objects.get()
        self.assertEqual((job.response_id, job.model_name, job.service_tier), ("resp_42", DEFAULT_MODEL, "flex"))
        self.assertEqual(job.options["class_ids"], [self.group.pk])
        self.assertEqual(job.options["counts"], {"theory": 1, "quiz": 1, "coding": 2, "game": 1})
        self.assertEqual(job.options["programming_language"], "python")
        self.assertEqual(response.json()["job"]["status"], "pending")
        kwargs = api.responses.parse.call_args.kwargs
        self.assertTrue(kwargs["background"])
        self.assertEqual(kwargs["service_tier"], "flex")
        self.assertEqual(kwargs["reasoning"], {"effort": "low"})
        self.assertIs(kwargs["text_format"], LessonDraft)
        self.assertIn("Russian", kwargs["instructions"])
        self.assertIn("Python", kwargs["instructions"])
        self.assertIn("theory 1, quizzes 1, coding_tasks 2, games 1", kwargs["instructions"])
        self.assertIn("detailed", kwargs["instructions"])
        request_input = json.loads(kwargs["input"])
        self.assertEqual(request_input["teacher_request"], "Циклы for в Python для 8 класса")
        self.assertEqual(request_input["module_counts"], {"theory": 1, "quizzes": 1, "coding_tasks": 2, "games": 1})

    @patch("core.quick_lesson._get_openai_client")
    def test_flex_capacity_error_falls_back_to_standard_tier(self, get_client):
        client, api = openai_client(parse=[flex_unavailable(), SimpleNamespace(id="resp_std", status="queued")])
        get_client.return_value = client
        self.sign_in(self.teacher)
        self.assertEqual(self.start().status_code, 202)
        self.assertEqual(QuickLessonJob.objects.get().service_tier, "default")
        tiers = [call.kwargs["service_tier"] for call in api.responses.parse.call_args_list]
        self.assertEqual(tiers, ["flex", "default"])

    @patch("core.quick_lesson._get_openai_client")
    def test_pending_jobs_are_capped(self, get_client):
        client, _ = openai_client(parse=[SimpleNamespace(id=f"resp_{n}", status="queued") for n in range(3)])
        get_client.return_value = client
        self.sign_in(self.teacher)
        self.assertEqual(self.start().status_code, 202)
        self.assertEqual(self.start().status_code, 202)
        self.assertEqual(self.start().status_code, 429)

    @patch("core.quick_lesson._get_openai_client")
    def test_completed_response_becomes_one_draft_lesson(self, get_client):
        client, api = openai_client(retrieve=lambda _id: completed(lesson_draft()))
        get_client.return_value = client
        job = self.make_job()
        self.sign_in(self.teacher)

        data = self.poll(job).json()["job"]
        self.assertEqual(data["status"], "completed", data)
        session = Session.objects.get()
        self.assertEqual((session.title, session.status, session.author), ("Циклы for", "draft", self.teacher))
        self.assertTrue(SessionClass.objects.filter(session=session, class_group=self.group).exists())
        self.assertEqual(data["editor_url"], f"/teacher/modules/?session_id={session.pk}")
        self.assertEqual(data["module_count"], 4)

        theory = TheoryMaterialModule.objects.get(session=session)
        self.assertEqual(theory.position, 1)
        self.assertEqual(theory.blocks.count(), 5)
        self.assertEqual(theory.blocks.get(block_type="hidden_text").content, "0 и 1")
        quiz = TheoryQuizModule.objects.get(session=session)
        self.assertEqual(quiz.position, 2)
        questions = list(quiz.questions.order_by("ordinal"))
        self.assertEqual(len(questions), 4)
        trimmed = questions[1]
        self.assertEqual(trimmed.choices.count(), 4)
        self.assertEqual(trimmed.choices.get(is_correct=True).text, "0")
        self.assertTrue(questions[2].accept_suitable_answer)
        self.assertEqual(questions[3].question_type, TheoryQuizQuestion.QuestionType.MATCHING)
        task = SessionTask.objects.get(session=session)
        self.assertEqual((task.position, task.title), (3, "Сумма до N"))
        tests = list(task.testcases.order_by("ordinal"))
        self.assertEqual([t.expected_stdout for t in tests], ["6\n", "1\n"])
        self.assertTrue(tests[0].is_visible)
        game = GameModule.objects.get(session=session)
        self.assertEqual((game.position, game.rubric), (4, GameModule.Rubric.MIND_RACE))
        self.assertEqual(list(MindRacePrompt.objects.filter(module=game).values_list("missing_text", flat=True)), ["range"])

        job.refresh_from_db()
        self.assertEqual((job.tokens_in, job.tokens_out), (900, 4200))
        # Polling again (another tab) reads the stored result and never creates a second lesson.
        self.assertEqual(self.poll(job).json()["job"]["status"], "completed")
        self.assertEqual(Session.objects.count(), 1)
        self.assertEqual(api.responses.retrieve.call_count, 1)

    @patch("core.quick_lesson._get_openai_client")
    def test_counts_cap_saved_modules(self, get_client):
        draft = lesson_draft()
        draft["theory"] = draft["theory"] * 2
        draft["quizzes"] = draft["quizzes"] * 2
        client, _ = openai_client(retrieve=lambda _id: completed(draft))
        get_client.return_value = client
        counts = {"theory": 1, "quiz": 2, "coding": 0, "game": 0}
        job = self.make_job(options={"counts": counts, "language": "en", "programming_language": "python", "class_ids": []})
        self.sign_in(self.teacher)
        self.assertEqual(self.poll(job).json()["job"]["module_count"], 3)
        self.assertEqual(TheoryMaterialModule.objects.count(), 1)
        self.assertEqual(TheoryQuizModule.objects.count(), 2)
        self.assertFalse(SessionTask.objects.exists() or GameModule.objects.exists())

    @patch("core.quick_lesson._get_openai_client")
    def test_jobs_started_before_counts_still_finish(self, get_client):
        client, _ = openai_client(retrieve=lambda _id: completed(lesson_draft()))
        get_client.return_value = client
        job = self.make_job(options={"include": ["quiz"], "language": "en", "programming_language": "python", "class_ids": []})
        self.sign_in(self.teacher)
        self.assertEqual(self.poll(job).json()["job"]["module_count"], 1)
        self.assertEqual(TheoryQuizModule.objects.count(), 1)
        self.assertFalse(SessionTask.objects.exists() or TheoryMaterialModule.objects.exists() or GameModule.objects.exists())

    @patch("core.quick_lesson._get_openai_client")
    def test_pending_invalid_and_empty_outputs(self, get_client):
        responses = iter([
            SimpleNamespace(status="in_progress"),
            SimpleNamespace(status="completed", output_text="{not json", usage=None),
        ])
        client, _ = openai_client(retrieve=lambda _id: next(responses))
        get_client.return_value = client
        job = self.make_job()
        self.sign_in(self.teacher)
        self.assertEqual(self.poll(job).json()["job"]["status"], "pending")
        data = self.poll(job).json()["job"]
        self.assertEqual(data["status"], "failed")
        self.assertIn("неполный", data["error"])

        empty = lesson_draft(theory=[], quizzes=[], coding_tasks=[], games=[])
        client, _ = openai_client(retrieve=lambda _id: completed(empty))
        get_client.return_value = client
        job = self.make_job(response_id="resp_2")
        self.assertEqual(self.poll(job).json()["job"]["status"], "failed")
        self.assertFalse(Session.objects.exists())

    @patch("core.quick_lesson._get_openai_client")
    def test_failed_flex_response_restarts_once_on_standard(self, get_client):
        client, api = openai_client(
            retrieve=lambda _id: SimpleNamespace(status="failed", usage=None),
            parse=[SimpleNamespace(id="resp_retry", status="queued")],
        )
        get_client.return_value = client
        job = self.make_job()
        self.sign_in(self.teacher)
        self.assertEqual(self.poll(job).json()["job"]["status"], "pending")
        job.refresh_from_db()
        self.assertEqual((job.response_id, job.service_tier, job.attempts), ("resp_retry", "default", 2))
        self.assertEqual(api.responses.parse.call_args.kwargs["service_tier"], "default")
        self.assertEqual(self.poll(job).json()["job"]["status"], "failed")

    @patch("core.quick_lesson._get_openai_client")
    def test_old_pending_job_times_out_and_owner_only(self, get_client):
        client, api = openai_client()
        get_client.return_value = client
        job = self.make_job()
        QuickLessonJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - timedelta(minutes=40))
        self.assertEqual(self.poll(job).status_code, 401)
        self.sign_in(Teacher.objects.create(full_name="Other", pin_hash="!", is_active=True))
        self.assertEqual(self.poll(job).status_code, 404)
        self.sign_in(self.teacher)
        self.assertEqual(self.poll(job).json()["job"]["status"], "failed")
        api.responses.cancel.assert_called_once_with("resp_1")
        api.responses.retrieve.assert_not_called()

    def test_dashboard_is_light_and_analytics_moved(self):
        self.sign_in(self.teacher)
        Session.objects.create(author=self.teacher, title="Recent lesson")
        self.make_job(status=QuickLessonJob.Status.PENDING)
        with self.assertNumQueries(6):
            page = self.client.get(reverse("teacher_dashboard_page"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="quickLessonForm"')
        for kind, default, maximum in (("theory", 1, 3), ("quiz", 1, 2), ("coding", 2, 5), ("game", 0, 2)):
            self.assertContains(page, f'data-kind="{kind}" value="{default}" min="0" max="{maximum}"')
        self.assertNotContains(page, "qlProgramming")
        self.assertContains(page, "Recent lesson")
        self.assertContains(page, 'id="quick-lesson-jobs"')
        self.assertNotContains(page, "chart.js")
        self.assertNotContains(page, "data-student-id")
        self.assertNotIn("student_cards", page.context)

        analytics = self.client.get(reverse("teacher_analytics_page"))
        self.assertEqual(analytics.status_code, 200)
        self.assertIn("student_cards", analytics.context)
        self.assertContains(analytics, "chart.js")
