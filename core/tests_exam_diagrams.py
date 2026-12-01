"""draw.io exam answers: SVG picture stored in Cloudflare R2 (or the DB) and shown for grading."""

import json
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from .diagram_storage import MAX_DIAGRAM_SVG_BYTES, clean_svg
from .exam_views import _create_question
from .models import (
    ClassGroup, Exam, ExamAnswer, ExamAttempt, ExamClass, PeerAssessmentAssignment, PeerAssessmentSession,
    Student, Teacher,
)
from .security import auth_version

SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60"><rect x="10" y="10" width="100" height="40" fill="#dae8fc" stroke="#6c8ebf"/><text x="60" y="35">Router</text></svg>'
XML = '<mxfile><diagram id="d1"><mxGraphModel><root><mxCell id="0"/></root></mxGraphModel></diagram></mxfile>'
R2 = dict(R2_ACCOUNT_ID="a" * 32, R2_ACCESS_KEY_ID="test-key", R2_SECRET_ACCESS_KEY="test-secret",
          R2_EXAM_BUCKET="exam-work", R2_EXAM_PREFIX="exam-diagrams")


def _student_client(student):
    client = Client()
    session = client.session
    session.update({"student_id": student.id, "student_class_id": student.class_group_id,
                    "student_name": student.full_name, "student_auth_version": auth_version(student.pin_hash)})
    session.save()
    return client


class CleanSvgTests(TestCase):
    def test_plain_drawio_svg_is_accepted(self):
        self.assertEqual(clean_svg("﻿  " + SVG), SVG)
        self.assertEqual(clean_svg('<?xml version="1.0"?>' + SVG), '<?xml version="1.0"?>' + SVG)
        self.assertEqual(clean_svg(""), "")

    def test_active_or_foreign_content_is_rejected(self):
        for bad in (
            SVG.replace("<text", "<script>alert(1)</script><text"),
            SVG.replace("<rect", '<rect onload="alert(1)"'),
            SVG.replace("<text", '<a href="javascript:alert(1)"><text'),
            '<!DOCTYPE svg [<!ENTITY x "y">]>' + SVG,
            "<html><body>not a picture</body></html>",
            SVG.replace("</svg>", "<iframe src='https://example.com'></iframe></svg>"),
        ):
            with self.subTest(bad=bad[:40]), self.assertRaises(ValueError):
                clean_svg(bad)

    def test_size_limit(self):
        with self.assertRaises(ValueError):
            clean_svg(SVG[:-6] + "x" * MAX_DIAGRAM_SVG_BYTES + "</svg>")


class ExamDiagramStorageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.teacher = Teacher.objects.create(full_name="Teacher", pin_hash="!")
        self.group = ClassGroup.objects.create(name="10C", owner=self.teacher)
        self.student = Student.objects.create(full_name="Artist", class_group=self.group, pin_hash="!")
        self.other = Student.objects.create(full_name="Other", class_group=self.group, pin_hash="!")
        self.exam = Exam.objects.create(owner=self.teacher, title="Networks", status="running")
        ExamClass.objects.create(exam=self.exam, class_group=self.group)
        self.question = _create_question(self.exam, {"position": 1, "question_type": "diagram", "prompt": "Draw a LAN",
                                                     "model_answer": "Router + switch", "max_score": 5})
        self.client = _student_client(self.student)
        self.base = f"/api/student/exams/{self.exam.id}"
        self.assertEqual(self.client.post(self.base + "/start/", "{}", content_type="application/json").status_code, 200)
        self.url = f"{self.base}/questions/{self.question.id}/answer/"
        self.teacher_client = Client()
        session = self.teacher_client.session
        session.update({"teacher_id": self.teacher.id, "teacher_auth_version": auth_version("!")})
        session.save()

    def save(self, payload):
        return self.client.post(self.url, json.dumps(payload), content_type="application/json")

    def answer(self):
        return ExamAnswer.objects.get(question=self.question)

    def test_without_r2_the_picture_is_kept_in_the_database_and_served_sandboxed(self):
        response = self.save({"diagram_xml": XML, "diagram_svg": SVG, "upload_to_drive": True})
        self.assertEqual(response.status_code, 200, response.content)
        image_url = response.json()["answer"]["diagram_image_url"]
        answer = self.answer()
        self.assertEqual((answer.diagram_svg, answer.diagram_object_key, answer.diagram_svg_revision), (SVG, "", answer.revision))
        self.assertTrue(image_url.startswith(f"/exam-diagrams/{answer.id}.svg?v="))

        picture = self.teacher_client.get(image_url)
        self.assertEqual(picture.status_code, 200)
        self.assertEqual(picture["Content-Type"], "image/svg+xml; charset=utf-8")
        self.assertIn("sandbox", picture["Content-Security-Policy"])
        self.assertEqual(picture.content.decode(), SVG)
        self.assertEqual(self.client.get(image_url).status_code, 200)  # the author

    def test_only_owner_author_reviewer_and_staff_can_see_the_picture(self):
        self.save({"diagram_xml": XML, "diagram_svg": SVG, "upload_to_drive": True})
        url = f"/exam-diagrams/{self.answer().id}.svg"
        self.assertEqual(Client().get(url).status_code, 404)
        self.assertEqual(_student_client(self.other).get(url).status_code, 404)
        stranger = Teacher.objects.create(full_name="Stranger", pin_hash="!")
        stranger_client = Client()
        session = stranger_client.session
        session.update({"teacher_id": stranger.id, "teacher_auth_version": auth_version("!")})
        session.save()
        self.assertEqual(stranger_client.get(url).status_code, 404)

        attempt = ExamAttempt.objects.get()
        peer = PeerAssessmentSession.objects.create(owner=self.teacher, title="Peer", reviewer_class=self.group, status="running")
        PeerAssessmentAssignment.objects.create(session=peer, reviewer=self.other, exam_attempt=attempt)
        self.assertEqual(_student_client(self.other).get(url).status_code, 200)
        review = _student_client(self.other).get(f"/api/student/peer-assignments/{peer.assignments.get().id}/").json()
        self.assertEqual(review["assignment"]["questions"][0]["answer"]["diagram_image_url"].split("?")[0], url)

    @override_settings(**R2)
    def test_with_r2_source_and_picture_go_to_the_private_bucket(self):
        fake = MagicMock()
        fake.generate_presigned_url.return_value = "https://acct.r2.cloudflarestorage.com/exam-work/signed?X-Amz-Signature=abc"
        with patch("core.diagram_storage._client", return_value=fake), \
                patch("core.exam_views.upload_exam_diagram") as drive:
            response = self.save({"diagram_xml": XML, "diagram_svg": SVG, "upload_to_drive": True})
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()["warning"], "")
            answer = self.answer()
            prefix = f"exam-diagrams/exam-{self.exam.id}/attempt-{answer.attempt_id}/question-{self.question.id}"
            self.assertEqual(answer.diagram_object_key, prefix)
            self.assertEqual(answer.diagram_svg, "")
            calls = {call.kwargs["Key"]: call.kwargs for call in fake.put_object.call_args_list}
            self.assertEqual(set(calls), {prefix + ".drawio", prefix + ".svg"})
            self.assertEqual(calls[prefix + ".svg"]["Bucket"], "exam-work")
            self.assertEqual(calls[prefix + ".svg"]["ContentType"], "image/svg+xml")
            self.assertEqual(calls[prefix + ".drawio"]["Body"], XML.encode())
            drive.assert_not_called()

            redirect = self.teacher_client.get(response.json()["answer"]["diagram_image_url"])
            self.assertEqual(redirect.status_code, 302)
            self.assertEqual(redirect["Location"], fake.generate_presigned_url.return_value)
            self.assertEqual(redirect["Cache-Control"], "private, no-store")
            params = fake.generate_presigned_url.call_args.kwargs["Params"]
            self.assertEqual((params["Bucket"], params["Key"]), ("exam-work", prefix + ".svg"))

    @override_settings(**R2)
    def test_r2_failure_falls_back_to_the_database(self):
        fake = MagicMock()
        fake.put_object.side_effect = ConnectionError("r2 down")
        with patch("core.diagram_storage._client", return_value=fake):
            response = self.save({"diagram_xml": XML, "diagram_svg": SVG, "upload_to_drive": True})
        self.assertEqual(response.status_code, 200)
        self.assertIn("R2", response.json()["warning"])
        self.assertEqual((self.answer().diagram_svg, self.answer().diagram_object_key), (SVG, ""))

    def test_autosave_after_the_picture_marks_it_stale_for_the_teacher(self):
        self.save({"diagram_xml": XML, "diagram_svg": SVG, "upload_to_drive": True})
        self.save({"diagram_xml": XML.replace("d1", "d2"), "upload_to_drive": False})
        attempt = ExamAttempt.objects.get()
        data = self.teacher_client.get(f"/api/teacher/exam-attempts/{attempt.id}/").json()
        answer = data["answers"][0]["answer"]
        self.assertTrue(answer["diagram_image_url"])
        self.assertTrue(answer["diagram_image_stale"])
        self.assertIn('id="diagramViewer"', self.teacher_client.get(f"/teacher/exams/attempts/{attempt.id}/grade/").content.decode())

    def test_invalid_picture_is_rejected_before_anything_is_saved(self):
        response = self.save({"diagram_xml": XML, "diagram_svg": SVG.replace("<rect", "<rect onclick='x()'"), "upload_to_drive": True})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ExamAnswer.objects.exists())

    def test_autosave_alone_does_not_call_storage(self):
        with patch("core.diagram_storage.put_diagram") as put:
            self.save({"diagram_xml": XML, "upload_to_drive": False})
        put.assert_not_called()
        self.assertEqual(self.client.get(f"/exam-diagrams/{self.answer().id}.svg").status_code, 404)

    def test_student_result_page_shows_the_picture(self):
        self.save({"diagram_xml": XML, "diagram_svg": SVG, "upload_to_drive": True})
        attempt = ExamAttempt.objects.get()
        ExamAttempt.objects.filter(pk=attempt.pk).update(status="submitted", submitted_at=timezone.now())
        page = self.client.get(f"/student/exam-results/{attempt.id}/")
        self.assertContains(page, f"/exam-diagrams/{self.answer().id}.svg")
