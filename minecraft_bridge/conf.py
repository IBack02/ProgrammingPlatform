"""Settings of the Minecraft bridge. Defaults point at the map data shipped inside this app."""

from pathlib import Path

from django.conf import settings

DATA = Path(__file__).resolve().parent / "data"


def enabled() -> bool:
    return bool(getattr(settings, "MINECRAFT_ENABLED", False))


def layout_path() -> Path:
    """Season grid: territories, neighbours and reserve seats (also hashed into the season config)."""
    return Path(getattr(settings, "MINECRAFT_LAYOUT", "") or DATA / "world-layout.json")


def atlas_path() -> Path:
    """Terrain, plots and building templates the land atlas draws (local/tools/terrain_atlas.py)."""
    return Path(getattr(settings, "MINECRAFT_ATLAS_DATA", "") or DATA / "atlas-data.json")


def skins_dir() -> Path:
    return Path(getattr(settings, "MINECRAFT_SKINS_DIR", "") or DATA / "skins")


def public_base() -> str:
    return getattr(settings, "MINECRAFT_PUBLIC_BASE", "https://dbug.ink").rstrip("/")


def season_schema() -> str:
    return getattr(settings, "MINECRAFT_SEASON_SCHEMA", "minecraft")


def season_dir() -> Path:
    """SQLite folder of the season when the portal itself runs on SQLite (a local stand, tests)."""
    configured = getattr(settings, "MINECRAFT_SEASON_DIR", "")
    return Path(configured) if configured else Path(settings.BASE_DIR) / "minecraft-season"


def link_every_login() -> bool:
    return bool(getattr(settings, "MINECRAFT_LINK_EVERY_LOGIN", True))


def practice_tools() -> bool:
    """Teacher's cuboid grants and phase switch: the private local practice stand only."""
    return bool(getattr(settings, "MINECRAFT_PRACTICE_TOOLS", False))


def server_address() -> str:
    """The address students type in Minecraft, shown on their page (for example 192.168.1.20)."""
    return getattr(settings, "MINECRAFT_SERVER_ADDRESS", "")
