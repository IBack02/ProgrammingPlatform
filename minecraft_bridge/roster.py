"""Versioned season skill profiles, keyed by Tower's immutable HeroDefinition slug."""

from .season.rules import validate_character
from tower.models import HeroDefinition

# Analysis, engineering, communication, athletics. Arman's season profile is
# deliberately rare in the playtest to keep the specified 3/1 production rates.
PROFILES = {
    "nis-coder": ("rare", (8, 1, 4, 1)),
    "nis-mathematician": ("common", (6, 2, 1, 1)),
    "nis-chemist": ("common", (3, 5, 1, 1)),
    "nis-roboticist": ("rare", (3, 8, 1, 2)),
    "nis-artist": ("rare", (2, 2, 7, 3)),
    "nis-biologist": ("rare", (4, 3, 2, 5)),
    "nis-physicist": ("epic", (6, 9, 2, 1)),
    "nis-debater": ("epic", (5, 1, 9, 3)),
    "nis-astronomer": ("epic", (8, 5, 3, 2)),
    "nis-musician": ("legendary", (3, 3, 8, 8)),
    "nis-chessplayer": ("legendary", (10, 3, 6, 3)),
    "nis-inventor": ("legendary", (5, 10, 4, 3)),
}


def character_catalogue():
    heroes = {}
    for hero in HeroDefinition.objects.filter(is_active=True):
        if hero.pk not in PROFILES:
            raise ValueError(f"Отсутствуют сезонные характеристики для {hero.pk}.")
        rarity, stats = PROFILES[hero.pk]
        validate_character(rarity, stats)
        heroes[hero.pk] = (hero.name, rarity, stats)
    if not heroes:
        raise ValueError("Каталог журнала пуст. Выполните seed_tower_catalog.")
    return heroes
