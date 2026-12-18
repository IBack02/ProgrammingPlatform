"""Land atlas: chess-board squares, access from the journal, the live season and the geometry bundle."""

import gzip
import json
import os
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import Client, TestCase, override_settings

from core.models import ClassGroup, Student, Teacher
from core.security import auth_version
from tower.collection_security import SESSION_KEY
from tower.models import CollectionCredential

from . import atlas, conf, service
from .season.catalog import DEFAULT_FIRST_MARKET, RULES_VERSION
from .testing import isolate_season

API = "/api/minecraft/v1/seasons"
PAPER_TOKEN = "local-test-paper-token-123456789"


def layout(path=None):
    return json.loads((path or conf.layout_path()).read_text(encoding="utf-8-sig"))


class SquareTests(TestCase):
    def test_squares_follow_the_chess_board(self):
        squares = atlas.labels(layout())
        self.assertEqual(len(set(squares.values())), 240)
        self.assertEqual(squares["T-01-01"], "A15")   # north-west corner
        self.assertEqual(squares["T-01-16"], "P15")   # north-east
        self.assertEqual(squares["T-15-01"], "A1")    # south-west, like a1 on a chess board
        self.assertEqual(squares["T-15-16"], "P1")
        self.assertEqual(squares["T-04-13"], "M12")
        self.assertEqual(atlas.label(layout(), None), None)
        self.assertEqual(atlas.label(layout(), "—"), "—")

    def test_bundle_carries_the_same_squares_as_the_layout(self):
        data = json.loads(conf.atlas_path().read_text(encoding="utf-8"))
        self.assertEqual({t["id"]: t["label"] for t in data["lots"]}, atlas.labels(layout()))
        # Every model key the plugin can place: 24 workstations, 10 landmarks, the HQ and the empty parcel.
        self.assertEqual(len(data["models"]), 36)
        self.assertIn("it_center:3", data["models"])

    def test_guide_income_matches_the_season_rules(self):
        engine = type("E", (), {"characters": {"arman": ("Арман", "rare", (8, 1, 4, 1))}})()
        hero = atlas.guide(engine)["heroes"][0]
        self.assertEqual(hero["income"]["it_center"], [3.0, 3.9, 5.1, 6.6])  # game-design: 3 and 3,9 per day
        self.assertEqual(hero["best"], "it_center")


class AtlasTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher = Teacher.objects.create(full_name="Тестовый преподаватель", pin_hash="fixture",
                                             can_manage_tower=True)
        cls.ordinary_teacher = Teacher.objects.create(full_name="Преподаватель без доступа", pin_hash="fixture")
        cls.group = ClassGroup.objects.create(name="Группа Minecraft", owner=cls.teacher, tower_enabled=True)

    def setUp(self):
        isolate_season(self)
        self.enterContext(patch.dict(os.environ, {"DBUG_PLUGIN_TOKEN": PAPER_TOKEN}))
        self.staff = self.teacher_client(self.teacher)

    def teacher_client(self, teacher):
        client = Client()
        session = client.session
        session.update({"teacher_id": teacher.pk, "teacher_auth_version": auth_version(teacher.pin_hash)})
        session.save()
        return client

    def student_client(self, student, unlocked=True):
        client = Client()
        session = client.session
        session.update({"student_id": student.pk, "student_class_id": student.class_group_id,
                        "student_auth_version": auth_version(student.pin_hash)})
        if unlocked:
            credential = CollectionCredential.objects.create(student=student, password_hash="fixture-hash")
            session[SESSION_KEY] = {"student_id": student.pk, "version": auth_version(credential.password_hash)}
        session.save()
        return client

    def launch(self):
        layout_id = layout()["layoutId"]
        response = self.staff.post(API, {
            "classId": f"class-{self.group.pk}", "layoutId": layout_id, "rulesVersion": RULES_VERSION,
            "firstMarketDate": DEFAULT_FIRST_MARKET,
        }, content_type="application/json", headers={"Idempotency-Key": str(uuid.uuid4())})
        self.assertIn(response.status_code, (200, 201), response.content.decode())

    def test_locked_journal_sends_the_student_to_the_collection_login_and_back(self):
        pupil = Student.objects.create(full_name="Аида Тест", class_group=self.group, pin_hash="fixture")
        response = self.student_client(pupil, unlocked=False).get("/tower/minecraft/atlas/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("next=%2Ftower%2Fminecraft%2Fatlas%2F", response["Location"])
        self.assertEqual(Client().get("/tower/minecraft/atlas/state").status_code, 302)

    def test_student_sees_their_square_owners_and_heroes(self):
        pupil = Student.objects.create(full_name="Аида Тест", class_group=self.group, pin_hash="fixture")
        other = Student.objects.create(full_name="Амир Тест", class_group=self.group, pin_hash="fixture")
        client = self.student_client(pupil)
        before = client.get("/tower/minecraft/atlas/state").json()
        self.assertFalse(before["season"])
        self.launch()

        page = client.get("/tower/minecraft/atlas/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Персонажи и здания")
        self.assertContains(page, "Владения")
        guide = json.loads(page.content.decode().split('id="atlas-guide" type="application/json">')[1]
                           .split("</script>")[0])
        self.assertEqual(len(guide["heroes"]), 12)
        self.assertTrue(all(h["skin"] and h["skin"].startswith("data:image/png;base64,") for h in guide["heroes"]))

        state = client.get("/tower/minecraft/atlas/state").json()
        me = atlas.viewer_for_student(pupil.pk)
        self.assertEqual(state["viewer"], me)
        mine = [tid for tid, t in state["territories"].items() if t.get("owner") == me]
        self.assertEqual(len(mine), 1)
        self.assertEqual(state["territories"][mine[0]]["kind"], "hq")
        names = {p["id"]: p for p in state["players"]}
        self.assertEqual(names[me]["name"], "Аида Тест")
        self.assertEqual(names[me]["hq"], atlas.label(layout(), mine[0]))
        self.assertIn(atlas.viewer_for_student(other.pk), names)
        unchanged = client.get(f"/tower/minecraft/atlas/state?since={state['revision']}").json()
        self.assertTrue(unchanged["unchanged"])
        self.assertNotIn("territories", unchanged)

        status = client.get("/tower/minecraft/")
        self.assertContains(status, atlas.label(layout(), mine[0]))
        self.assertContains(status, "/tower/minecraft/atlas/")

    def test_teacher_atlas_and_roster_use_squares(self):
        Student.objects.create(full_name="Аида Тест", class_group=self.group, pin_hash="fixture")
        self.launch()
        page = self.staff.get("/teacher/minecraft/atlas/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Класс на карте")
        state = self.staff.get("/teacher/minecraft/atlas/state").json()
        self.assertIsNone(state["viewer"])
        roster = self.staff.get("/teacher/minecraft/")
        self.assertContains(roster, "A15")
        self.assertNotContains(roster, "T-01-01")
        self.assertEqual(self.teacher_client(self.ordinary_teacher).get("/teacher/minecraft/atlas/").status_code, 403)

    def test_geometry_bundle_is_compressed_and_cached(self):
        response = self.staff.get("/teacher/minecraft/atlas/data", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Encoding"], "gzip")
        data = json.loads(gzip.decompress(response.content))
        self.assertEqual(len(data["lots"]), 240)
        again = self.staff.get("/teacher/minecraft/atlas/data", headers={"If-None-Match": response["ETag"]})
        self.assertEqual(again.status_code, 304)
        plain = self.staff.get("/teacher/minecraft/atlas/data")
        self.assertEqual(json.loads(plain.content)["layoutId"], data["layoutId"])
