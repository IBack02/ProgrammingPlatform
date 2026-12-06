import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse

from .ai_assist import TheoryOpenAnswerEvaluation, TheoryOpenAnswerEvaluations
from .models import (ClassGroup, LessonHighlight, Session, Student, StudentTheoryQuizAttempt,
                     Teacher, TheoryMaterialBlock, TheoryMaterialModule, TheoryQuizChoice,
                     TheoryQuizMatchPair, TheoryQuizModule, TheoryQuizQuestion)
from .security import auth_version


class LessonTests(TestCase):
    def setUp(self):
        self.teacher = Teacher.objects.create(full_name="Teacher", pin_hash="!", is_active=True)
        auth = self.client.session
        auth.update({"teacher_id": self.teacher.id, "teacher_auth_version": auth_version("!")})
        auth.save()
        self.group = ClassGroup.objects.create(name="A", owner=self.teacher)
        self.other_group = ClassGroup.objects.create(name="B", owner=self.teacher)
        self.lesson = Session.objects.create(title="Lesson", author=self.teacher, status="running")
        self.lesson.allowed_classes.add(self.group, self.other_group)
        self.module = TheoryMaterialModule.objects.create(session=self.lesson, position=1, title="Theory")
        self.block = TheoryMaterialBlock.objects.create(module=self.module, ordinal=1, block_type="text", content="Hello 🌍 world")
        self.url = f"/api/teacher/theory-modules/{self.module.id}/highlights/?class_id={self.group.id}"
        self.student_url = f"/api/student/theory-module/{self.module.id}/highlights/"

    def student_client(self, group):
        student = Student.objects.create(full_name="Pupil", class_group=group, pin_hash="!", is_active=True)
        client = Client()
        auth = client.session
        auth.update({"student_id": student.id, "student_class_id": group.id, "student_auth_version": auth_version("!")})
        auth.save()
        return client

    def put(self, ranges):
        return self.client.put(self.url, json.dumps({"ranges": ranges}), content_type="application/json")

    def test_highlights_survive_reload_and_are_scoped_to_class(self):
        self.assertEqual(self.put([{"block_id": self.block.id, "start": 6, "end": 8}]).status_code, 200)
        saved = self.client.get(self.url).json()["ranges"]
        self.assertEqual(saved[0]["text"], self.block.content)
        self.assertEqual(self.student_client(self.group).get(self.student_url).json()["ranges"], saved)
        self.assertEqual(self.student_client(self.other_group).get(self.student_url).json()["ranges"], [])
        self.assertEqual(self.put([]).json()["ranges"], [])

    def test_invalid_ranges_do_not_overwrite_markers(self):
        self.put([{"block_id": self.block.id, "start": 0, "end": 5}])
        for ranges in ([{"block_id": 9999, "start": 0, "end": 1}], [None],
                       [{"block_id": self.block.id, "start": -1, "end": 5}],
                       [{"block_id": self.block.id, "start": 0, "end": 99}], "bad"):
            self.assertEqual(self.put(ranges).status_code, 400)
        self.assertEqual(LessonHighlight.objects.get().ranges[0]["end"], 5)

    def test_hidden_text_is_revealed_only_to_the_selected_class(self):
        content = "Hidden answer <example>\nSecond line"
        block = self.client.post(
            f"/api/teacher/theory-modules/{self.module.id}/blocks/",
            {"ordinal": 2, "block_type": "hidden_text", "content": content},
            content_type="application/json",
        )
        self.assertEqual(block.status_code, 201)
        block_id = str(block.json()["block"]["id"])
        url = f"/api/teacher/theory-modules/{self.module.id}/blocks/{block_id}/reveal/?class_id={self.group.id}"
        student = self.student_client(self.group)
        other_student = self.student_client(self.other_group)
        self.assertNotContains(student.get(f"/api/student/theory-module/{self.module.id}"), "Hidden answer")
        self.assertEqual(student.get(self.student_url).json()["revealed_blocks"], {})
        payload = {"revealed": True, "content": content}
        self.assertEqual(student.put(url, payload, content_type="application/json").status_code, 401)

        self.assertEqual(self.client.put(url, payload, content_type="application/json").status_code, 200)
        self.put([])
        self.assertEqual(student.get(self.student_url).json()["revealed_blocks"], {block_id: content})
        self.assertEqual(other_student.get(self.student_url).json()["revealed_blocks"], {})
        self.assertEqual(self.client.get(self.url).json()["revealed_blocks"], {block_id: content})

        payload["revealed"] = False
        self.assertEqual(self.client.put(url, payload, content_type="application/json").status_code, 200)
        self.assertEqual(student.get(self.student_url).json()["revealed_blocks"], {})
        payload["revealed"] = True
        self.client.put(url, payload, content_type="application/json")
        self.client.patch(
            f"/api/teacher/theory-blocks/{block_id}/", {"content": "Updated answer"},
            content_type="application/json",
        )
        self.assertEqual(student.get(self.student_url).json()["revealed_blocks"], {})
        self.assertEqual(self.client.put(url, payload, content_type="application/json").status_code, 409)

    def test_student_control_is_off_by_default_and_lets_a_student_view_without_revealing(self):
        create_url = f"/api/teacher/theory-modules/{self.module.id}/blocks/"
        default = self.client.post(create_url, {"ordinal": 2, "block_type": "hidden_text", "content": "Teacher only"},
                                   content_type="application/json").json()["block"]
        self.assertFalse(default["student_can_reveal"])
        controlled = self.client.post(create_url, {"ordinal": 3, "block_type": "hidden_text", "content": "Peek answer",
                                                   "student_can_reveal": True}, content_type="application/json")
        self.assertEqual(controlled.status_code, 201)
        controlled = controlled.json()["block"]
        self.assertTrue(controlled["student_can_reveal"])

        student = self.student_client(self.group)
        blocks = {row["id"]: row for row in student.get(f"/api/student/theory-module/{self.module.id}").json()["module"]["blocks"]}
        self.assertEqual((blocks[default["id"]]["content"], blocks[default["id"]]["student_can_reveal"]), ("", False))
        self.assertEqual((blocks[controlled["id"]]["content"], blocks[controlled["id"]]["student_can_reveal"]),
                         ("Peek answer", True))
        # Viewing privately never reveals the text to the class.
        self.assertEqual(student.get(self.student_url).json()["revealed_blocks"], {})
        self.assertEqual(self.student_client(self.other_group).get(self.student_url).json()["revealed_blocks"], {})

        detail = f"/api/teacher/theory-blocks/{controlled['id']}/"
        self.assertEqual(self.client.patch(detail, {"student_can_reveal": "yes"}, content_type="application/json").status_code, 400)
        self.assertFalse(self.client.patch(detail, {"student_can_reveal": False}, content_type="application/json").json()["block"]["student_can_reveal"])
        self.assertNotContains(student.get(f"/api/student/theory-module/{self.module.id}"), "Peek answer")
        self.client.patch(detail, {"student_can_reveal": True}, content_type="application/json")
        changed = self.client.patch(detail, {"block_type": "text"}, content_type="application/json").json()["block"]
        self.assertFalse(changed["student_can_reveal"])
        text = self.client.post(create_url, {"ordinal": 4, "block_type": "text", "content": "Plain",
                                             "student_can_reveal": True}, content_type="application/json").json()["block"]
        self.assertFalse(text["student_can_reveal"])

    def test_session_wide_student_control_allows_or_forbids_every_hidden_block_and_keeps_local_tuning(self):
        second = TheoryMaterialModule.objects.create(session=self.lesson, position=2, title="More theory")
        first_hidden = TheoryMaterialBlock.objects.create(module=self.module, ordinal=2, block_type="hidden_text", content="A1")
        second_hidden = TheoryMaterialBlock.objects.create(module=second, ordinal=1, block_type="hidden_text",
                                                           content="A2", student_can_reveal=True)
        other_lesson = Session.objects.create(title="Other", author=self.teacher, status="running")
        other_module = TheoryMaterialModule.objects.create(session=other_lesson, position=1, title="Elsewhere")
        untouched = TheoryMaterialBlock.objects.create(module=other_module, ordinal=1, block_type="hidden_text", content="X")
        url = reverse("teacher_session_hidden_text_control_api", args=[self.lesson.id])

        def flags():
            return [TheoryMaterialBlock.objects.get(pk=block.pk).student_can_reveal
                    for block in (first_hidden, second_hidden, self.block, untouched)]

        response = self.client.put(url, {"allowed": True}, content_type="application/json")
        self.assertEqual(response.json(), {"ok": True, "allowed": True, "updated": 1, "total": 2})
        self.assertEqual(flags(), [True, True, False, False])
        student = self.student_client(self.group)
        blocks = {row["id"]: row for row in student.get(f"/api/student/theory-module/{self.module.id}").json()["module"]["blocks"]}
        self.assertEqual(blocks[first_hidden.id]["content"], "A1")

        self.assertEqual(self.client.put(url, {"allowed": False}, content_type="application/json").json()["updated"], 2)
        self.assertEqual(flags(), [False, False, False, False])
        # A single block can still be opened for students after the session-wide switch.
        self.client.patch(f"/api/teacher/theory-blocks/{second_hidden.id}/", {"student_can_reveal": True},
                          content_type="application/json")
        self.assertEqual(flags(), [False, True, False, False])

        for body in ({"allowed": "yes"}, {}, {"allowed": 1}):
            self.assertEqual(self.client.put(url, body, content_type="application/json").status_code, 400)
        self.assertEqual(self.client.get(url).status_code, 405)
        stranger = Teacher.objects.create(full_name="Stranger", pin_hash="!", is_active=True)
        other = Client()
        auth = other.session
        auth.update({"teacher_id": stranger.id, "teacher_auth_version": auth_version("!")})
        auth.save()
        self.assertEqual(other.put(url, {"allowed": True}, content_type="application/json").status_code, 404)
        self.assertEqual(Client().put(url, {"allowed": True}, content_type="application/json").status_code, 401)
        self.assertEqual(flags(), [False, True, False, False])

    def test_modules_page_offers_session_wide_hidden_text_switch(self):
        page = self.client.get(reverse("teacher_modules_page"))
        self.assertContains(page, 'id="allowAllHiddenBtn"')
        self.assertContains(page, 'id="denyAllHiddenBtn"')
        self.assertContains(page, "hidden-text-student-control/")

    @patch("core.views.call_openai_theory_material")
    def test_generated_theory_converts_disclosure_and_rejects_incomplete_markup(self, generate):
        url = reverse("teacher_generate_theory_module_api", args=[self.module.id])
        content = "<details><summary>Reveal</summary>Teacher answer</details>"
        block = {"ordinal": 1, "block_type": "text", "content": content}
        generate.return_value = {"data": {"blocks": [block]}}
        response = self.client.post(url, {"prompt": "Add a question"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        expected = [("text", "Reveal"), ("hidden_text", "Teacher answer")]
        self.assertEqual(list(self.module.blocks.values_list("block_type", "content")), expected)

        block["content"] = "<details><summary>Unfinished"
        response = self.client.post(url, {"prompt": "Add a question"}, content_type="application/json")
        self.assertEqual(response.status_code, 502)
        self.assertEqual(list(self.module.blocks.values_list("block_type", "content")), expected)

    def test_permissions(self):
        self.assertEqual(Client().get(self.url).status_code, 401)
        self.assertEqual(Client().get(self.student_url).status_code, 401)
        outsider = Teacher.objects.create(full_name="Other", pin_hash="!")
        self.lesson.author = outsider
        self.lesson.save()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(f"/teacher/sessions/{self.lesson.id}/lesson/").status_code, 404)

    def test_student_without_session_access_cannot_read_highlights(self):
        unassigned = ClassGroup.objects.create(name="Other", owner=self.teacher)
        self.assertEqual(self.student_client(unassigned).get(self.student_url).status_code, 403)

    def test_teacher_practice_uses_student_grading_without_student_attempts(self):
        quiz = TheoryQuizModule.objects.create(session=self.lesson, position=2, title="Quiz")
        choice_q = TheoryQuizQuestion.objects.create(module=quiz, ordinal=1, question_type="single_choice", prompt="Select")
        choice = TheoryQuizChoice.objects.create(question=choice_q, ordinal=1, text="Yes", is_correct=True)
        open_q = TheoryQuizQuestion.objects.create(module=quiz, ordinal=2, question_type="open_answer", prompt="Define", model_answer="Value")
        match_q = TheoryQuizQuestion.objects.create(module=quiz, ordinal=3, question_type="matching", prompt="Match")
        TheoryQuizMatchPair.objects.create(question=match_q, ordinal=1, left_text="Left", right_text="Right")
        url = f"/api/teacher/theory-quizzes/{quiz.id}/practice/"
        public = self.client.get(url).json()["module"]["questions"]
        self.assertNotIn("is_correct", public[0]["choices"][0])
        self.assertNotIn("model_answer", public[1])
        answers = {str(choice_q.id): choice.id, str(open_q.id): "value", str(match_q.id): {
            public[2]["left_items"][0]["id"]: public[2]["right_items"][0]["id"]}}
        result = self.client.post(url, json.dumps({"answers": answers}), content_type="application/json").json()
        self.assertEqual(result["attempt"]["score_percent"], 100)
        self.assertFalse(StudentTheoryQuizAttempt.objects.exists())
        self.assertEqual(Client().get(url).status_code, 401)

    @patch("core.ai_assist._get_openai_client")
    def test_open_quiz_batches_answers_and_preserves_attempt_on_provider_failure(self, openai):
        quiz = TheoryQuizModule.objects.create(session=self.lesson, position=2, title="Open quiz")
        first, second, exact = [
            TheoryQuizQuestion.objects.create(
                module=quiz, ordinal=index, question_type="open_answer",
                prompt=f"Question {index}", model_answer=f"Answer {index}",
            )
            for index in (1, 2, 3)
        ]
        student = self.student_client(self.group)
        url = f"/api/student/theory-quiz/{quiz.pk}/submit"
        answers = {str(first.pk): "Paraphrase", str(second.pk): "Something else", str(exact.pk): "answer 3"}
        session_client = openai.return_value.__enter__.return_value
        parse = session_client.with_options.return_value.responses.parse
        evaluations = TheoryOpenAnswerEvaluations(results=[
            TheoryOpenAnswerEvaluation(question_id=second.pk, is_correct=False, feedback="Check the definition."),
            TheoryOpenAnswerEvaluation(question_id=first.pk, is_correct=True, feedback="Correct paraphrase."),
        ])
        parse.return_value = SimpleNamespace(status="completed", output_parsed=evaluations)
        response = student.post(url, {"answers": answers}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["attempt"]["correct_answers"], 2)
        parse.assert_called_once()
        session_client.with_options.assert_called_once_with(timeout=12, max_retries=0)
        pending = json.loads(parse.call_args.kwargs["input"])["questions"]
        self.assertEqual([row["question_id"] for row in pending], [first.pk, second.pk])
        self.assertEqual([row["feedback"] for row in response.json()["attempt"]["results"]],
                         ["Correct paraphrase.", "Check the definition.", ""])

        parse.return_value.output_parsed = TheoryOpenAnswerEvaluations(results=evaluations.results[:1])
        self.assertEqual(student.post(url, {"answers": answers}, content_type="application/json").status_code, 503)
        teacher_url = f"/api/teacher/theory-quizzes/{quiz.pk}/practice/"
        self.assertEqual(self.client.post(teacher_url, {"answers": answers}, content_type="application/json").status_code, 503)
        self.assertEqual(StudentTheoryQuizAttempt.objects.filter(module=quiz).count(), 1)

    def test_game_controls_only_on_lesson_page(self):
        lesson = self.client.get(f"/teacher/sessions/{self.lesson.id}/lesson/")
        self.assertContains(lesson, 'id="gameOpenLobbyBtn"', count=1)
        self.assertContains(lesson, 'id="quizQuestions"', count=1)
        editor = self.client.get("/teacher/modules/")
        self.assertNotContains(editor, 'id="gameOpenLobbyBtn"')
        self.assertContains(editor, 'id="gameAddPromptBtn"')

    def test_bulk_import_skips_duplicates_and_creates_memberships(self):
        url = "/api/teacher/students/bulk/"
        payload = {"class_id": self.group.id, "pin": "123456", "names": "Алия\r\n\n Борис \nАлия"}
        result = self.client.post(url, json.dumps(payload), content_type="application/json")
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.json()["created_count"], 2)
        self.assertEqual(result.json()["skipped_count"], 1)
        for student in Student.objects.all():
            self.assertTrue(student.check_pin("123456"))
            self.assertTrue(student.class_groups.filter(id=self.group.id).exists())
        repeat = self.client.post(url, json.dumps(payload), content_type="application/json").json()
        self.assertEqual(repeat["created_count"], 0)

    def test_bulk_import_validates_every_name_and_class_before_writing(self):
        url = "/api/teacher/students/bulk/"
        payload = {"class_id": self.group.id, "pin": "123456", "names": "Good\n" + "x" * 121}
        self.assertEqual(self.client.post(url, json.dumps(payload), content_type="application/json").status_code, 400)
        self.assertFalse(Student.objects.exists())
        outsider = Teacher.objects.create(full_name="Other", pin_hash="!")
        group = ClassGroup.objects.create(name="Other", owner=outsider)
        payload.update(class_id=group.id, names="Good")
        self.assertEqual(self.client.post(url, json.dumps(payload), content_type="application/json").status_code, 404)
        self.assertEqual(Client().post(url, json.dumps(payload), content_type="application/json").status_code, 401)

    def test_marker_palette_colors_are_saved_and_shared(self):
        student = self.student_client(self.group)
        for color in ("yellow", "green", "blue", "pink", "purple", "orange", "red"):
            result = self.put([{"block_id": self.block.id, "start": 0, "end": 5, "color": color}])
            self.assertEqual(result.status_code, 200)
            self.assertEqual(student.get(self.student_url).json()["ranges"][0]["color"], color)
        self.assertEqual(self.put([{"block_id": self.block.id, "start": 0, "end": 5, "color": "invalid"}]).status_code, 400)
        self.assertEqual(self.put([{"block_id": self.block.id, "start": 0, "end": 5}]).json()["ranges"][0]["color"], "yellow")
