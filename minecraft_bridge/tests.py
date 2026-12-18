"""Test the real Django endpoints with a temporary game database per test."""

import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.db import OperationalError
from django.test import Client, TestCase, override_settings

from core.models import ClassGroup, Student, Teacher
from core.security import auth_version
from tower.models import CharacterSetEntitlement, HeroDefinition, PlayerHero, TowerPlayer

from . import conf, service
from .season.catalog import DEFAULT_FIRST_MARKET, RULES_VERSION
from .testing import isolate_season


API = "/api/minecraft/v1/seasons"
PAPER_TOKEN = "local-test-paper-token-123456789"
MINECRAFT_UUID = "11111111-1111-4111-8111-111111111111"
LEGENDARY = "nis-inventor"


class BridgeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher = Teacher.objects.create(full_name="Тестовый преподаватель", pin_hash="fixture",
                                             can_manage_tower=True)
        cls.other_teacher = Teacher.objects.create(full_name="Другой преподаватель", pin_hash="fixture",
                                                   can_manage_tower=True)
        cls.ordinary_teacher = Teacher.objects.create(full_name="Преподаватель без доступа", pin_hash="fixture")
        cls.group = ClassGroup.objects.create(name="Группа Minecraft", owner=cls.teacher, tower_enabled=True)
        cls.other_group = ClassGroup.objects.create(name="Чужая группа", owner=cls.other_teacher, tower_enabled=True)
        cls.disabled_group = ClassGroup.objects.create(name="Недоступная группа", owner=cls.teacher)
        cls.legend = HeroDefinition.objects.get(pk=LEGENDARY)

    def setUp(self):
        self.game_dir = Path(self.enterContext(TemporaryDirectory(prefix="bridge-unit-")))
        isolate_season(self)
        self.enterContext(patch.dict(os.environ, {"DBUG_PLUGIN_TOKEN": PAPER_TOKEN}))
        self.staff = self.teacher_client(self.teacher)
        self.paper = Client(headers={"Authorization": f"Bearer {PAPER_TOKEN}"})

    def teacher_client(self, teacher):
        client = Client()
        session = client.session
        session.update({"teacher_id": teacher.pk, "teacher_auth_version": auth_version(teacher.pin_hash)})
        session.save()
        return client

    def pupil(self, name, group=None):
        return Student.objects.create(full_name=name, class_group=group or self.group, pin_hash="fixture")

    def post(self, client, url, body, key=None):
        return client.post(url, body, content_type="application/json",
                           headers={"Idempotency-Key": str(key or uuid.uuid4())})

    def launch(self, group=None, client=None, key=None):
        project_layout = conf.layout_path()
        layout_id = json.loads(project_layout.read_text(encoding="utf-8"))["layoutId"]
        return self.post(client or self.staff, API, {
            "classId": f"class-{(group or self.group).pk}", "layoutId": layout_id,
            "rulesVersion": RULES_VERSION, "firstMarketDate": DEFAULT_FIRST_MARKET,
        }, key)

    def assert_status(self, response, code):
        self.assertEqual(response.status_code, code, response.content.decode())
        return response.json()

    def test_teacher_cannot_launch_or_enroll_for_another_class(self):
        self.pupil("Участник своей группы")
        outsider = self.pupil("Участник чужой группы", self.other_group)
        self.pupil("Участник недоступной группы", self.disabled_group)
        for actor, group, code in (
            (Client(), self.group, 401),
            (self.teacher_client(self.ordinary_teacher), self.group, 403),
            (self.teacher_client(self.other_teacher), self.group, 403),
            (self.staff, self.other_group, 403),
            (self.staff, self.disabled_group, 403),
        ):
            with self.subTest(group=group.pk, code=code):
                self.assert_status(self.launch(group=group, client=actor), code)
        self.assertIsNone(service.get_engine().season_id)

        launch_key = uuid.uuid4()
        receipt = self.assert_status(self.launch(key=launch_key), 201)
        self.assertEqual(self.assert_status(self.launch(key=launch_key), 201), receipt)
        late_student = self.pupil("Поздний участник")
        url = f"{API}/{receipt['seasonId']}/participants"
        self.assert_status(self.post(self.teacher_client(self.other_teacher), url,
                                     {"studentId": service.student_key(late_student.pk)}), 403)
        self.assert_status(self.post(self.staff, url, {"studentId": service.student_key(outsider.pk)}), 403)
        self.assertEqual(len(service.participants(service.get_engine())), 1)

    def test_full_map_has_forty_distinct_headquarters_and_rejects_next_student(self):
        students = Student.objects.bulk_create([
            Student(full_name=f"Ученик {index:02}", class_group=self.group, pin_hash="fixture")
            for index in range(1, 42)
        ])
        refused = self.assert_status(self.launch(), 409)
        self.assertEqual(refused["code"], "SEASON_FULL")
        self.assertIsNone(service.get_engine().season_id)

        last_two = Student.objects.filter(pk__in=[student.pk for student in students[-2:]])
        last_two.update(is_active=False)
        launched = self.assert_status(self.launch(), 201)
        self.assertEqual(launched["participantCount"], 39)
        last_two.update(is_active=True)
        season_url = f"{API}/{launched['seasonId']}"
        request = {"studentId": service.student_key(students[-2].pk)}
        key = uuid.uuid4()
        accepted = self.assert_status(self.post(self.staff, season_url + "/participants", request, key), 201)
        self.assertEqual(self.assert_status(self.post(self.staff, season_url + "/participants", request, key), 201),
                         accepted)
        rejected = self.assert_status(self.post(self.staff, season_url + "/participants",
                                               {"studentId": service.student_key(students[-1].pk)}), 409)
        self.assertEqual(rejected["code"], "SEASON_FULL")
        projection = self.assert_status(self.paper.get(season_url + "/projection"), 200)
        headquarters = [land for land in projection["territories"] if land["kind"] == "hq"]
        self.assertEqual(len(headquarters), 40)
        for field in ("participantId", "flagId"):
            self.assertEqual(len({land["owner"][field] for land in headquarters}), 40)

    def prepare_nearby_vault(self):
        original = conf.layout_path()
        layout = json.loads(original.read_text(encoding="utf-8"))
        old = next(cell for cell in layout["territories"] if cell.get("landmarkId") == "legendary_vault")
        hq_id = layout["reserveSites"][0]["territoryId"]
        hq = next(cell for cell in layout["territories"] if cell["id"] == hq_id)
        nearby = next(cell for cell in layout["territories"]
                      if cell["id"] in hq["neighbors"] and cell["kind"] == "neutral")
        old.pop("landmarkId")
        old["kind"] = "neutral"
        nearby.update(kind="landmark", landmarkId="legendary_vault")
        layout_dir = self.game_dir / "map"
        layout_dir.mkdir()
        (layout_dir / "world-layout.json").write_text(json.dumps(layout), encoding="utf-8")
        self.enterContext(override_settings(MINECRAFT_LAYOUT=layout_dir / "world-layout.json"))
        service.reset_engines()
        return nearby["id"]

    def test_vault_recovers_fulfilment_and_does_not_grant_a_copy_twice(self):
        vault_id = self.prepare_nearby_vault()
        HeroDefinition.objects.filter(rarity="legendary").exclude(pk=LEGENDARY).update(is_active=False)
        student = self.pupil("Покупатель Хранилища")
        player = TowerPlayer.objects.create(student=student)
        fragments = min(2, self.legend.required_fragments - 1)
        card = PlayerHero.objects.create(player=player, hero=self.legend, fragments=fragments)
        season = self.assert_status(self.launch(), 201)["seasonId"]
        engine = service.get_engine()
        link = engine.admin_link(service.student_key(student.pk), MINECRAFT_UUID)
        participant = link["participantId"]
        market = datetime.fromisoformat(f"{DEFAULT_FIRST_MARKET}T09:00:00+05:00")
        engine.set_clock(at=int(market.timestamp()))
        player_url = f"{API}/{season}/players/{MINECRAFT_UUID}"
        quote = self.assert_status(self.post(self.paper, player_url + "/purchase-quotes",
                                             {"territoryId": vault_id}), 201)
        self.assertEqual(quote["price"], 30)
        command = {"action": "purchase", "quoteId": quote["quoteId"]}
        command_key = uuid.uuid4()

        with patch.object(service, "receive_copy", side_effect=OperationalError("test outage")):
            response = self.post(self.paper, player_url + "/commands", command, command_key)
            self.assertEqual(self.assert_status(response, 503)["code"], "UNAVAILABLE")
            self.assertEqual(response["Content-Type"], "application/problem+json")
        card.refresh_from_db()
        self.assertIsNone(card.assembled_at)
        self.assertEqual([entry["delta"] for entry in engine.ledger(participant)], [36, -30])

        service.reset_engines()
        recovered = service.get_engine()
        with patch.object(service, "receive_copy", wraps=service.receive_copy) as grant:
            service.reconcile(recovered)
            service.reconcile(recovered)
            grant.assert_called_once()
        retry = self.assert_status(self.post(self.paper, player_url + "/commands", command, command_key), 200)
        self.assertEqual(retry["legendaryReward"], {
            "catalogCharacterId": LEGENDARY, "characterId": f"{participant}.{LEGENDARY}",
        })

        marker = f"vault:{participant}:{command_key}"
        with recovered._tx() as db:
            db.execute("DELETE FROM stub_meta WHERE key=?", (marker,))
        with patch.object(service, "receive_copy", wraps=service.receive_copy) as grant:
            service.reconcile(recovered)
            grant.assert_not_called()
        card.refresh_from_db()
        self.assertIsNotNone(card.assembled_at)
        self.assertEqual((card.fragments, card.duplicate_fragments, card.duplicates),
                         (self.legend.required_fragments, fragments, 0))
        self.assertEqual(PlayerHero.objects.filter(player=player, hero=self.legend).count(), 1)
        self.assertEqual(CharacterSetEntitlement.objects.filter(player=player, hero=self.legend).count(), 1)
        self.assertEqual([entry["delta"] for entry in recovered.ledger(participant)], [36, -30])
        projection = self.assert_status(self.paper.get(f"{API}/{season}/projection"), 200)
        self.assertEqual([npc["characterId"] for npc in projection["npcs"]], [f"{participant}.{LEGENDARY}"])
