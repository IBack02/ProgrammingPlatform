"""End-to-end HTTP tests using an isolated copy of the map and a synthetic roster."""

import os
import shutil
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.test import Client, TestCase, override_settings

from core.models import ClassGroup, Student, Teacher

from . import service
from .season.catalog import DEFAULT_FIRST_MARKET, RULES_VERSION
from .testing import isolate_season


class PracticeBase(TestCase):
    def setUp(self):
        isolate_season(self, MINECRAFT_PRACTICE_TOOLS=True)
        token = uuid.uuid4().hex
        self.enterContext(patch.dict(os.environ, {"DBUG_PLUGIN_TOKEN": token}))
        owner = Teacher.objects.create(full_name="Куратор", pin_hash="fixture", can_manage_tower=True)
        group = ClassGroup.objects.create(name="Тест", tower_enabled=True, owner=owner)
        self.actor, self.other = [
            Student.objects.create(full_name=name, class_group=group, pin_hash="fixture")
            for name in ("Teacher", "Ученик Тест")
        ]
        self.engine = service.get_engine()
        _, result = service.launch(SimpleNamespace(user=AnonymousUser(), tower_teacher=owner), {
            "classId": f"class-{group.pk}", "layoutId": self.engine.layout["layoutId"],
            "rulesVersion": RULES_VERSION, "firstMarketDate": DEFAULT_FIRST_MARKET,
        }, str(uuid.uuid4()))
        self.endpoint = f"/api/minecraft/v1/seasons/{result['seasonId']}/players/"
        self.actor_url = self.endpoint + service.PRACTICE_TEACHER_UUID
        self.paper = Client(headers={"Authorization": f"Bearer {token}"})
        self.key = str(uuid.uuid4())
        self.target = f"part-{self.other.pk}"
        self.request = {"action": "practiceGrant", "participantId": self.target, "amount": 25}

    def link(self):
        self.engine.admin_link(service.student_key(self.actor.pk), service.PRACTICE_TEACHER_UUID)

    def grant(self, url=None, client=None, **changes):
        return (client or self.paper).post(
            (url or self.actor_url) + "/commands", {**self.request, **changes},
            content_type="application/json", headers={"Idempotency-Key": self.key}
        )


class PracticeTeacherTests(PracticeBase):
    def test_recipient_and_audit_survive_replay_and_restart(self):
        self.link()
        self.assertTrue(self.paper.get(self.actor_url + "/state").json()["teacherTools"])
        other_uuid = str(uuid.uuid4())
        self.engine.admin_link(service.student_key(self.other.pk), other_uuid)
        target_url = self.endpoint + other_uuid + "/state"
        before = self.paper.get(target_url).json()
        self.assertNotIn("teacherTools", before)
        response = self.grant()
        self.assertEqual(response.status_code, 200)
        receipt = response.json()
        self.assertEqual(receipt["grantedBy"], f"part-{self.actor.pk}")
        self.assertEqual(receipt["recipientBalance"], before["balance"] + 25)
        self.assertGreater(receipt["revision"], before["revision"])
        service.reset_engines()
        self.assertEqual(self.grant().json(), receipt)
        self.assertEqual(self.grant(amount=26).status_code, 409)
        self.assertEqual(self.paper.get(target_url).json()["balance"], before["balance"] + 25)
        ledger = service.get_engine().ledger(self.target)
        self.assertEqual([entry["delta"] for entry in ledger], [before["balance"], 25])
        self.assertEqual(ledger[-1]["reason"], f"practiceGrant:part-{self.actor.pk}:{self.key}")

    def test_untrusted_requests_cannot_grant(self):
        self.assertEqual(self.grant(client=Client()).status_code, 401)
        self.assertEqual(self.grant().status_code, 403)
        self.link()
        other_uuid = str(uuid.uuid4())
        self.engine.admin_link(service.student_key(self.other.pk), other_uuid)
        self.assertEqual(self.grant(url=self.endpoint + other_uuid).status_code, 403)
        self.paper.defaults["REMOTE_ADDR"] = "192.0.2.1"
        self.assertEqual(self.grant().status_code, 403)
        self.paper.defaults.pop("REMOTE_ADDR")
        with override_settings(MINECRAFT_PRACTICE_TOOLS=False):
            self.assertNotIn("teacherTools", self.paper.get(self.actor_url + "/state").json())
            self.assertEqual(self.grant().status_code, 403)
        self.actor.is_active = False
        self.actor.save()
        self.assertEqual(self.grant().status_code, 403)
        self.assertEqual(len(self.engine.ledger(self.target)), 1)

    def test_teacher_uuid_linked_to_wrong_participant_is_denied(self):
        self.engine.admin_link(service.student_key(self.other.pk), service.PRACTICE_TEACHER_UUID)
        self.assertNotIn("teacherTools", self.paper.get(self.actor_url + "/state").json())
        self.assertEqual(self.grant().status_code, 403)

    def test_validation_and_self_grant(self):
        self.link()
        for value in (0, -1, 2**31, "10", True, None, 1.5):
            with self.subTest(amount=value):
                self.assertEqual(self.grant(amount=value).status_code, 400)
        self.assertEqual(self.grant(extra="oops").status_code, 400)
        self.assertEqual(self.grant(participantId="part-unknown").status_code, 403)
        self.assertEqual(len(self.engine.ledger(self.target)), 1)
        before = self.paper.get(self.actor_url + "/state").json()
        receipt = self.grant(participantId=before["participantId"]).json()
        self.assertEqual(receipt["balance"], before["balance"] + 25)
        self.assertEqual(self.paper.get(self.actor_url + "/state").json()["balance"], receipt["balance"])

    def test_receipt_failure_rolls_back_wallet(self):
        self.link()
        before = self.engine._revision()
        with self.engine._tx() as db:
            if self.engine.store.vendor == "postgresql":
                db.execute("CREATE FUNCTION fail_receipt() RETURNS trigger LANGUAGE plpgsql "
                           "AS $$ BEGIN RAISE EXCEPTION 'unavailable'; END $$")
                db.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON stub_command "
                           "FOR EACH ROW EXECUTE FUNCTION fail_receipt()")
            else:
                db.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON stub_command "
                           "BEGIN SELECT RAISE(ABORT, 'unavailable'); END;")
        self.assertEqual(self.grant().status_code, 503)
        self.assertEqual(len(self.engine.ledger(self.target)), 1)
        self.assertEqual(self.engine._revision(), before)

    def test_grant_during_market_but_no_changes_after_final(self):
        self.link()
        first_open = next(iter(self.engine.season.windows()))[0]
        self.engine.set_clock(at=first_open, mode="frozen")
        receipt = self.grant()
        self.assertEqual(receipt.status_code, 200)
        self.engine.set_clock(at=self.engine.season.finish, mode="frozen")
        self.assertEqual(self.grant().json(), receipt.json())
        self.key = str(uuid.uuid4())
        blocked = self.grant()
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["code"], "PHASE_CLOSED")
        self.assertEqual(len(self.engine.ledger(self.target)), 2)

    def test_spectator_and_missing_idempotency_key(self):
        self.link()
        self.assertEqual(self.paper.post(self.actor_url + "/commands", self.request,
                                         content_type="application/json").status_code, 400)
        with self.engine._tx() as db:
            db.execute("UPDATE player SET status='SPECTATOR' WHERE id=?", (self.target,))
        self.assertEqual(self.grant().status_code, 403)
        with self.engine._tx() as db:
            db.execute("UPDATE player SET status='SPECTATOR' WHERE display_name='Teacher'")
        self.assertNotIn("teacherTools", self.paper.get(self.actor_url + "/state").json())
        self.assertEqual(self.grant().status_code, 403)
        self.assertEqual(len(self.engine.ledger(self.target)), 1)


class PracticePhaseTests(PracticeBase):
    def switch(self, mode, key=None, url=None, client=None, **extra):
        return (client or self.paper).post(
            (url or self.actor_url) + "/commands", {"action": "practicePhase", "mode": mode, **extra},
            content_type="application/json", headers={"Idempotency-Key": key or str(uuid.uuid4())}
        )

    def mode(self):
        return self.paper.get(self.actor_url + "/state").json()["phase"]["mode"]

    def test_teacher_switches_market_and_development(self):
        self.link()
        self.assertEqual(self.mode(), "development")
        balance = self.paper.get(self.actor_url + "/state").json()["balance"]
        key = str(uuid.uuid4())
        opened = self.switch("market", key)
        self.assertEqual(opened.status_code, 200)
        self.assertTrue(opened.json()["changed"])
        self.assertEqual(opened.json()["phase"]["mode"], "market")
        self.assertEqual(self.mode(), "market")
        service.reset_engines()
        self.assertEqual(self.switch("market", key).json(), opened.json())
        self.assertEqual(self.switch("development", key).status_code, 409)
        again = self.switch("market")
        self.assertEqual(again.status_code, 200)
        self.assertFalse(again.json()["changed"])
        closed = self.switch("development")
        self.assertTrue(closed.json()["changed"])
        self.assertEqual(self.mode(), "development")
        self.assertGreater(closed.json()["revision"], opened.json()["revision"])
        self.assertGreaterEqual(self.paper.get(self.actor_url + "/state").json()["balance"], balance)

    def test_only_linked_local_teacher(self):
        self.assertEqual(self.switch("market", client=Client()).status_code, 401)
        self.assertEqual(self.switch("market").status_code, 403)
        self.link()
        other_uuid = str(uuid.uuid4())
        self.engine.admin_link(service.student_key(self.other.pk), other_uuid)
        self.assertEqual(self.switch("market", url=self.endpoint + other_uuid).status_code, 403)
        self.paper.defaults["REMOTE_ADDR"] = "192.0.2.1"
        self.assertEqual(self.switch("market").status_code, 403)
        self.paper.defaults.pop("REMOTE_ADDR")
        self.assertEqual(self.mode(), "development")

    def test_validation_and_season_end(self):
        self.link()
        for mode in ("finished", "staging", "", None, 1):
            with self.subTest(mode=mode):
                self.assertEqual(self.switch(mode).status_code, 400)
        self.assertEqual(self.switch("market", extra="x").status_code, 400)
        self.assertEqual(self.paper.post(self.actor_url + "/commands", {"action": "practicePhase", "mode": "market"},
                                         content_type="application/json").status_code, 400)
        opens, closes = list(self.engine.season.windows())[-1]
        self.engine.set_clock(at=opens, mode="frozen")
        response = self.switch("development")
        if self.engine.phase(closes)["mode"] == "finished":
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["code"], "PHASE_CLOSED")
            self.assertEqual(self.mode(), "market")
        else:
            self.assertEqual(response.json()["phase"]["mode"], "development")
        self.engine.set_clock(at=self.engine.season.finish, mode="frozen")
        self.assertEqual(self.switch("market").status_code, 409)
