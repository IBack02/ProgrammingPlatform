"""What dbug.ink adds to the local stand: the feature switch, a code at every Minecraft login,
the current-season lookup for Paper and several worker processes sharing one season."""

import json
import os
import uuid
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import ClassGroup, Student, Teacher
from core.security import auth_version
from tower.collection_security import SESSION_KEY
from tower.models import CollectionCredential

from . import conf, service
from .season.catalog import DEFAULT_FIRST_MARKET, RULES_VERSION
from .testing import isolate_season

API = "/api/minecraft/v1/seasons"
PAPER_TOKEN = "dbug-ink-test-paper-token-0123456789"
AIDA_NAME_UUID = "0b8a5b8e-0a6e-3a43-9d5c-3f2c6c7e2a11"


class DbugInkBase(TestCase):
    every_login = True

    @classmethod
    def setUpTestData(cls):
        cls.teacher = Teacher.objects.create(full_name="Куратор", pin_hash="fixture", can_manage_tower=True)
        cls.group = ClassGroup.objects.create(name="7А", owner=cls.teacher, tower_enabled=True)
        cls.aida = Student.objects.create(full_name="Аида", class_group=cls.group, pin_hash="fixture")
        cls.amir = Student.objects.create(full_name="Амир", class_group=cls.group, pin_hash="fixture")

    def setUp(self):
        isolate_season(self, MINECRAFT_LINK_EVERY_LOGIN=self.every_login, MINECRAFT_SERVER_ADDRESS="192.168.1.20")
        self.enterContext(patch.dict(os.environ, {"DBUG_PLUGIN_TOKEN": PAPER_TOKEN}))
        self.paper = Client(headers={"Authorization": f"Bearer {PAPER_TOKEN}"})

    def teacher_client(self):
        client = Client()
        session = client.session
        session.update({"teacher_id": self.teacher.pk, "teacher_auth_version": auth_version(self.teacher.pin_hash)})
        session.save()
        return client

    def student_client(self, student):
        client = Client()
        session = client.session
        session.update({"student_id": student.pk, "student_class_id": student.class_group_id,
                        "student_auth_version": auth_version(student.pin_hash)})
        credential, _ = CollectionCredential.objects.get_or_create(student=student,
                                                                   defaults={"password_hash": "fixture-hash"})
        session[SESSION_KEY] = {"student_id": student.pk, "version": auth_version(credential.password_hash)}
        session.save()
        return client

    def launch(self):
        layout_id = json.loads(conf.layout_path().read_text(encoding="utf-8"))["layoutId"]
        response = self.teacher_client().post(API, {
            "classId": f"class-{self.group.pk}", "layoutId": layout_id, "rulesVersion": RULES_VERSION,
            "firstMarketDate": DEFAULT_FIRST_MARKET,
        }, content_type="application/json", headers={"Idempotency-Key": str(uuid.uuid4())})
        self.assertEqual(response.status_code, 201, response.content.decode())
        return response.json()["seasonId"]

    def code_for(self, season, minecraft_uuid):
        response = self.paper.post(f"{API}/{season}/players/{minecraft_uuid}/link-challenges")
        self.assertEqual(response.status_code, 201, response.content.decode())
        return response.json()

    def confirm(self, student, code):
        return self.student_client(student).post("/tower/minecraft/", {"code": code})

    def state(self, season, minecraft_uuid):
        return self.paper.get(f"{API}/{season}/players/{minecraft_uuid}/state")


class EveryLoginTests(DbugInkBase):
    def test_each_login_needs_a_fresh_code_from_the_journal(self):
        season = self.launch()
        challenge = self.code_for(season, AIDA_NAME_UUID)
        self.assertEqual(challenge["portalPage"], "http://testserver/tower/minecraft/")
        self.assertEqual(self.state(season, AIDA_NAME_UUID).status_code, 404)
        self.assertEqual(self.confirm(self.aida, challenge["code"]).status_code, 302)
        state = self.state(season, AIDA_NAME_UUID)
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.json()["displayName"], "Аида")

        # The next login (or anyone else using the name "Aida") starts without access.
        second = self.code_for(season, AIDA_NAME_UUID)
        self.assertEqual(self.state(season, AIDA_NAME_UUID).json()["code"], "NOT_LINKED")
        self.assertEqual(self.confirm(self.aida, challenge["code"]).status_code, 302)  # old code: refused
        self.assertEqual(self.state(season, AIDA_NAME_UUID).status_code, 404)
        self.confirm(self.aida, second["code"])
        self.assertEqual(self.state(season, AIDA_NAME_UUID).status_code, 200)

    def test_a_borrowed_name_only_ever_plays_as_the_account_that_confirmed(self):
        season = self.launch()
        self.confirm(self.aida, self.code_for(season, AIDA_NAME_UUID)["code"])
        # Amir joins under Aida's Minecraft name and confirms the code with his own dBug account.
        self.confirm(self.amir, self.code_for(season, AIDA_NAME_UUID)["code"])
        state = self.state(season, AIDA_NAME_UUID).json()
        self.assertEqual(state["displayName"], "Амир")
        self.assertEqual(state["participantId"], f"part-{self.amir.pk}")
        # Aida's next login takes her name back; Amir's binding moves with it.
        self.confirm(self.aida, self.code_for(season, AIDA_NAME_UUID)["code"])
        self.assertEqual(self.state(season, AIDA_NAME_UUID).json()["participantId"], f"part-{self.aida.pk}")
        engine = service.get_engine()
        self.assertIsNone(engine._one("SELECT 1 FROM stub_link WHERE participant=?", (f"part-{self.amir.pk}",)))

    def test_student_page_shows_the_server_and_the_code_form(self):
        self.launch()
        page = self.student_client(self.aida).get("/tower/minecraft/").content.decode()
        self.assertIn("192.168.1.20", page)
        self.assertIn("Подтвердить вход", page)


class OneBindingTests(DbugInkBase):
    every_login = False

    def test_the_local_stand_keeps_one_permanent_link(self):
        season = self.launch()
        self.confirm(self.aida, self.code_for(season, AIDA_NAME_UUID)["code"])
        refused = self.paper.post(f"{API}/{season}/players/{AIDA_NAME_UUID}/link-challenges")
        self.assertEqual(refused.json()["code"], "LINK_CONFLICT")
        self.assertEqual(self.state(season, AIDA_NAME_UUID).status_code, 200)


class SwitchAndSeasonTests(DbugInkBase):
    def test_everything_is_hidden_while_switched_off(self):
        with override_settings(MINECRAFT_ENABLED=False):
            for url in ("/tower/minecraft/", "/tower/minecraft/atlas/", "/teacher/minecraft/",
                        f"{API}/current", f"{API}/S-x/projection"):
                with self.subTest(url=url):
                    self.assertEqual(self.paper.get(url).status_code, 404)
            journal = self.student_client(self.aida).get(reverse("tower:home"))
            self.assertNotIn("/tower/minecraft/", journal.content.decode())
        journal = self.student_client(self.aida).get(reverse("tower:home"))
        self.assertIn("/tower/minecraft/atlas/", journal.content.decode())

    def test_paper_finds_the_current_season_with_its_token_only(self):
        self.assertEqual(self.paper.get(f"{API}/current").status_code, 404)
        season = self.launch()
        self.assertEqual(Client().get(f"{API}/current").status_code, 401)
        current = self.paper.get(f"{API}/current").json()
        self.assertEqual(current["seasonId"], season)
        self.assertEqual(current["phase"]["mode"], "development")
        # A token pasted into the dashboard with a trailing line break still matches.
        with patch.dict(os.environ, {"DBUG_PLUGIN_TOKEN": PAPER_TOKEN + "\r\n"}):
            self.assertEqual(self.paper.get(f"{API}/current").status_code, 200)

    def test_another_worker_process_follows_the_launch(self):
        other_worker = service._build_engine(service.season_store())  # same store, separate engine
        self.assertIsNone(other_worker.season_id)
        season = self.launch()
        other_worker.refresh()
        self.assertEqual(other_worker.season_id, season)
        self.assertEqual(other_worker._snapshot(other_worker.now())["players"][0]["display_name"], "Аида")
