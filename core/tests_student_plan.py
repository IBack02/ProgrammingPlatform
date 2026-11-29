"""Student dashboard: the "what to do next" panel that replaced the chart."""

from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from .exam_views import _create_question
from .models import (
    ClassGroup, Exam, ExamAnswer, ExamAttempt, ExamClass, GameModule, GameParticipant, GameRound,
    PeerAssessmentAssignment, PeerAssessmentSession, Session, SessionClass, SessionTask, Student,
    StudentSession, StudentTaskProgress, StudentTheoryQuizAttempt, Teacher, TheoryMaterialModule,
    TheoryQuizModule,
)
from .security import auth_version


class StudentPlanTests(TestCase):
    def setUp(self):
        cache.clear()
        now = timezone.now()
        self.teacher = Teacher.objects.create(full_name="Teacher", pin_hash="!")
        self.group = ClassGroup.objects.create(name="8B", owner=self.teacher)
        self.student = Student.objects.create(full_name="Pupil", class_group=self.group, pin_hash="!")
        self.author = Student.objects.create(full_name="Author", class_group=self.group, pin_hash="!")

        self.lesson = Session.objects.create(title="Loops", status="running", author=self.teacher, starts_at=now - timedelta(minutes=5))
        SessionClass.objects.create(session=self.lesson, class_group=self.group)
        self.solved = SessionTask.objects.create(session=self.lesson, position=1, title="Sum", statement="-")
        self.started = SessionTask.objects.create(session=self.lesson, position=2, title="Table", statement="-",
                                                  hints_enabled=True)
        self.untouched = SessionTask.objects.create(session=self.lesson, position=6, title="Primes", statement="-")
        self.theory = TheoryMaterialModule.objects.create(session=self.lesson, position=3, title="For loop")
        self.quiz = TheoryQuizModule.objects.create(session=self.lesson, position=4, title="Quiz")
        self.game = GameModule.objects.create(session=self.lesson, position=5, title="Race")
        ss = StudentSession.objects.create(student=self.student, session=self.lesson, started_at=now)
        StudentTaskProgress.objects.create(student_session=ss, task=self.solved, status="solved", attempts_total=2, solved_at=now)
        StudentTaskProgress.objects.create(student_session=ss, task=self.started, status="in_progress", attempts_total=3,
                                           hint1_unlocked_at=now)
        StudentTheoryQuizAttempt.objects.create(student_session=ss, module=self.quiz, attempt_no=1, score_percent=Decimal("75"))

        old = Session.objects.create(title="Old lesson", status="closed", author=self.teacher, starts_at=now - timedelta(days=7))
        SessionClass.objects.create(session=old, class_group=self.group)

        self.client = Client()
        session = self.client.session
        session.update({"student_id": self.student.id, "student_class_id": self.group.id,
                        "student_name": self.student.full_name, "student_auth_version": auth_version("!")})
        session.save()

    def plan(self):
        response = self.client.get("/api/student/dashboard")
        self.assertEqual(response.status_code, 200)
        return response.json()["plan"]

    def test_current_lesson_modules_have_status_and_links(self):
        lesson = self.plan()["lesson"]
        self.assertEqual((lesson["title"], lesson["running"]), ("Loops", True))
        rows = {row["title"]: row for row in lesson["modules"]}
        self.assertEqual(rows["Sum"]["status"], "done")
        self.assertEqual(rows["Table"]["status"], "in_progress")
        self.assertEqual(rows["Table"]["detail"], {"attempts": 3, "hints_open": 1})
        self.assertEqual(rows["Primes"]["status"], "not_started")
        self.assertEqual(rows["For loop"]["status"], "material")
        self.assertEqual(rows["Quiz"]["status"], "done")
        self.assertEqual(rows["Quiz"]["detail"]["best_percent"], 75.0)
        self.assertEqual(rows["Race"]["status"], "waiting")
        self.assertEqual(rows["Table"]["url"], f"/student/?session_id={self.lesson.id}&task_id={self.started.id}&module_type=coding_task")
        # Coding tasks and quizzes count; theory and teacher-started games do not.
        self.assertEqual((lesson["done"], lesson["total"]), (2, 4))
        self.assertEqual([row["position"] for row in lesson["modules"]], [1, 2, 3, 4, 5, 6])
        self.assertEqual(self.plan()["next_action"]["title"], "Table")

    def test_open_game_round_is_live_and_becomes_the_next_action(self):
        GameRound.objects.create(module=self.game, class_group=self.group, moderator=self.teacher, run_number=1, status="lobby")
        plan = self.plan()
        race = next(row for row in plan["lesson"]["modules"] if row["title"] == "Race")
        self.assertEqual(race["status"], "live")
        self.assertEqual(plan["next_action"]["kind"], "game")

    def test_finished_game_shows_place(self):
        game_round = GameRound.objects.create(module=self.game, class_group=self.group, moderator=self.teacher,
                                              run_number=1, status="finished")
        GameParticipant.objects.create(round=game_round, student=self.student, avatar_shape="square",
                                       avatar_color="#ffffff", finish_place=2)
        race = next(row for row in self.plan()["lesson"]["modules"] if row["title"] == "Race")
        self.assertEqual((race["status"], race["detail"]), ("done", {"place": 2}))

    def test_exam_in_progress_comes_first_and_submitted_exam_moves_to_results(self):
        now = timezone.now()
        running = Exam.objects.create(owner=self.teacher, title="Networks", status="running", duration_minutes=40)
        fresh = Exam.objects.create(owner=self.teacher, title="Databases", status="running", duration_minutes=30)
        done = Exam.objects.create(owner=self.teacher, title="Algorithms", status="running")
        hidden = Exam.objects.create(owner=self.teacher, title="Draft", status="draft")
        for exam in (running, fresh, done, hidden):
            ExamClass.objects.create(exam=exam, class_group=self.group)
        question = _create_question(done, {"position": 1, "question_type": "open_text", "prompt": "Q", "model_answer": "A", "max_score": 4})
        ExamAttempt.objects.create(exam=running, student=self.student, started_at=now, expires_at=now + timedelta(minutes=25))
        finished = ExamAttempt.objects.create(exam=done, student=self.student, started_at=now, expires_at=now,
                                              status="submitted", submitted_at=now)
        ExamAnswer.objects.create(attempt=finished, question=question, awarded_score=Decimal("3"))

        plan = self.plan()
        self.assertEqual([(row["title"], row["state"]) for row in plan["exams"]],
                         [("Networks", "in_progress"), ("Databases", "available")])
        self.assertEqual(plan["exams"][0]["url"], f"/student/exams/?exam_id={running.id}")
        self.assertEqual(plan["next_action"], {"kind": "exam", "title": "Networks", "url": f"/student/exams/?exam_id={running.id}"})
        self.assertEqual(plan["results"][0]["title"], "Algorithms")
        self.assertEqual(plan["results"][0]["teacher_percent"], 75.0)

    def test_timed_out_attempt_is_closed_and_listed_in_results(self):
        now = timezone.now()
        exam = Exam.objects.create(owner=self.teacher, title="Late", status="running", duration_minutes=10)
        ExamClass.objects.create(exam=exam, class_group=self.group)
        _create_question(exam, {"position": 1, "question_type": "open_text", "prompt": "Q", "model_answer": "A", "max_score": 1})
        attempt = ExamAttempt.objects.create(exam=exam, student=self.student, started_at=now - timedelta(minutes=30),
                                             expires_at=now - timedelta(minutes=20))
        plan = self.plan()
        self.assertEqual(plan["exams"], [])
        self.assertEqual(plan["results"][0]["title"], "Late")
        self.assertIsNone(plan["results"][0]["teacher_percent"])
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "expired")

    def test_pending_peer_reviews_are_listed_until_every_question_is_reviewed(self):
        now = timezone.now()
        exam = Exam.objects.create(owner=self.teacher, title="Exam", status="stopped")
        _create_question(exam, {"position": 1, "question_type": "open_text", "prompt": "Q", "model_answer": "A", "max_score": 1})
        attempt = ExamAttempt.objects.create(exam=exam, student=self.author, started_at=now, expires_at=now, status="submitted")
        peer = PeerAssessmentSession.objects.create(owner=self.teacher, title="Peer week", reviewer_class=self.group, status="running")
        PeerAssessmentAssignment.objects.create(session=peer, reviewer=self.student, exam_attempt=attempt)
        rows = self.plan()["peer_reviews"]
        self.assertEqual([(row["title"], row["pending_works"], row["total_works"]) for row in rows], [("Peer week", 1, 1)])
        peer.status = "stopped"
        peer.save()
        self.assertEqual(self.plan()["peer_reviews"], [])

    def test_without_a_running_lesson_the_last_opened_one_is_shown(self):
        Session.objects.filter(id=self.lesson.id).update(status="closed")
        lesson = self.plan()["lesson"]
        self.assertEqual((lesson["title"], lesson["running"]), ("Loops", False))

    def test_dashboard_page_shows_panel_instead_of_chart(self):
        page = self.client.get("/student/dashboard/")
        self.assertContains(page, 'id="nextStepsPanel"')
        self.assertNotContains(page, "chart.js")
        self.assertNotContains(page, 'id="metricsChart"')
