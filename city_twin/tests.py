import json
import re
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from core.middleware import CSP_POLICY


class PublicDigitalTwinTests(SimpleTestCase):
    def test_public_page_has_isolated_mount_without_login_or_database(self):
        response = self.client.get(reverse("city_twin:index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "/static/kyzylorda/assets/")
        self.assertNotIn("Set-Cookie", response.headers)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertNotIn("/student/login/", response.content.decode())
        self.assertEqual(self.client.post("/kyzylorda/").status_code, 405)
        self.assertEqual(self.client.get("/kyzylorda/not-a-route/").status_code, 404)

    @override_settings(KYZYLORDA_GOOGLE_MAPS_API_KEY="", KYZYLORDA_MAP_PROVIDER="google")
    def test_missing_key_starts_local_scene(self):
        html = self.client.get("/kyzylorda/").content.decode()
        config = json.loads(re.search(r'<script id="kyzylorda-config" type="application/json">(.*?)</script>', html, re.S)[1])
        self.assertEqual(config["provider"], "local")
        self.assertEqual(config["apiKey"], "")

    @override_settings(KYZYLORDA_GOOGLE_MAPS_API_KEY='public-test-</script><script>alert(1)</script>')
    def test_public_config_is_escaped_and_does_not_expose_server_secrets(self):
        response = self.client.get("/kyzylorda/")
        html = response.content.decode()
        raw = re.search(r'<script id="kyzylorda-config" type="application/json">(.*?)</script>', html, re.S)[1]
        config = json.loads(raw)
        self.assertEqual(set(config), {"apiKey", "mapId", "provider"})
        self.assertEqual(config["apiKey"], 'public-test-</script><script>alert(1)</script>')
        self.assertNotIn("<script>alert", html)
        policy = response["Content-Security-Policy"]
        nonce = re.search(r"'nonce-([^']+)'", policy)[1]
        self.assertIn(f'<script nonce="{nonce}" type="module"', html)
        self.assertIn("'strict-dynamic'", policy)
        other_nonce = re.search(r"'nonce-([^']+)'", self.client.get("/kyzylorda/")["Content-Security-Policy"])[1]
        self.assertNotEqual(nonce, other_nonce)

    def test_other_platform_routes_keep_existing_policy(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/student/login/")
        self.assertEqual(response["Content-Security-Policy"], CSP_POLICY)

    def test_shipped_city_and_models_are_found_by_collectstatic(self):
        manifest_path = finders.find("kyzylorda/data/city.catalog.json")
        self.assertIsNotNone(manifest_path)
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.assertEqual(manifest["building_count"], 35926)
        self.assertEqual(manifest["road_count"], 1976)
        import hashlib
        total_buildings = total_roads = 0
        for chunk in manifest["chunks"]:
            source = finders.find("kyzylorda/" + chunk["url"].lstrip("/"))
            self.assertIsNotNone(source)
            data = Path(source).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), chunk["sha256"])
            payload = json.loads(data)
            total_buildings += len(payload["buildings"])
            total_roads += len(payload["roads"])
        self.assertEqual(total_buildings, manifest["building_count"])
        self.assertEqual(total_roads, manifest["road_count"])
        self.assertIsNotNone(finders.find("kyzylorda/models/landmarks/syr-ana.glb"))
        for bundle in (Path(settings.BASE_DIR) / "city_twin/static/kyzylorda/assets").glob("*.js"):
            self.assertNotRegex(bundle.read_text(encoding="utf-8"), r"AIza[0-9A-Za-z_-]{35}")
