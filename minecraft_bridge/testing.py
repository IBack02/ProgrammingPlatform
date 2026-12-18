"""A private season for each test: a temporary SQLite file, or a fresh Postgres schema."""

import uuid
from tempfile import TemporaryDirectory

from django.db import connection
from django.test import override_settings

from . import service


def isolate_season(test, **overrides):
    """Switch the bridge on for ``test`` with a season store nobody else uses, removed afterwards."""
    values = {
        "TOWER_ENABLED": True,
        "MINECRAFT_ENABLED": True,
        "MINECRAFT_LINK_EVERY_LOGIN": False,
        "MINECRAFT_PRACTICE_TOOLS": False,
        "MINECRAFT_PUBLIC_BASE": "http://testserver",
        **overrides,
    }
    schema = None
    if connection.vendor == "postgresql":
        schema = values.setdefault("MINECRAFT_SEASON_SCHEMA", "mc_test_" + uuid.uuid4().hex[:12])
    else:
        values.setdefault("MINECRAFT_SEASON_DIR", test.enterContext(TemporaryDirectory(prefix="minecraft-season-")))
    test.enterContext(override_settings(**values))
    service.reset_engines()
    test.addCleanup(_remove, schema)


def _remove(schema):
    if schema:
        store = service.season_store()
        if getattr(store, "schema", None) == schema:
            store.drop()
    service.reset_engines()
