from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

STAT_NAMES = ("analysis", "engineering", "communication", "athletics")
RARITIES = {
    "common": (10, 6),
    "rare": (14, 8),
    "epic": (18, 9),
    "legendary": (22, 10),
}
BUILDINGS = {
    "it_center": (65, 20, 15, 0),
    "physics_lab": (10, 75, 10, 5),
    "sports_hall": (0, 10, 10, 80),
    "media_studio": (15, 5, 70, 10),
    "workshop": (10, 50, 5, 35),
    "community_center": (25, 10, 40, 25),
}
LEVEL_COST = (0, 12, 16, 25, 40)
CAPACITY = (0, 1, 2, 2, 3)
LEVEL_PRODUCTIVITY = (0, 100, 130, 170, 220)
LEVEL_VALUE = (0, 8, 16, 28, 44)
START_BALANCE = 36
BASE_LAND = 18
TRADE_VALUE = 3
LANDMARK_VALUE = 12
ACCRUAL_DENOMINATOR = 200 * 100 * 100 * 86_400


def epoch(moment: datetime) -> int:
    if moment.utcoffset() is None or moment.microsecond:
        raise ValueError("Provide a timezone-aware timestamp with whole seconds.")
    return int(moment.timestamp())


@dataclass(frozen=True)
class Season:
    start: datetime
    first_market: datetime

    def __post_init__(self):
        if self.first_market.weekday() != 5 or (
            self.first_market.hour, self.first_market.minute, self.first_market.second
        ) != (9, 0, 0):
            raise ValueError("First market must be a local Saturday at 09:00.")
        if epoch(self.start) >= epoch(self.first_market):
            raise ValueError("Season must start before its first market.")
        if self.start != self.first_market - timedelta(days=6, hours=21):
            raise ValueError("Season opens at noon on the Saturday before its first market.")

    def windows(self):
        for week in range(4):
            opens = self.first_market + timedelta(weeks=week)
            yield epoch(opens), epoch(opens + timedelta(hours=3))

    def phase(self, at: int) -> str:
        if at < epoch(self.start):
            return "DRAFT"
        for start, end in self.windows():
            if start <= at < end:
                return "MARKET"
        return "FINISHED" if at >= self.finish else "DEVELOPMENT"

    @property
    def finish(self) -> int:
        return tuple(self.windows())[-1][1]

    def shield_until(self, activated: int) -> int:
        return next((end for start, end in self.windows() if start >= activated), self.finish)


def validate_character(rarity: str, stats: tuple[int, ...]) -> None:
    maximum, maximum_stat = RARITIES[rarity]
    if (
        len(stats) != len(STAT_NAMES)
        or any(type(stat) is not int or not 0 <= stat <= maximum_stat for stat in stats)
        or sum(stats) != maximum
    ):
        raise ValueError("Character stats must use the rarity budget and per-stat cap.")


def income_numerator(
    building: str, level: int, stats: tuple[int, ...], landmarks: set[str], rarity: str = ""
) -> int:
    effective = list(stats)
    if "training_camp" in landmarks and rarity in {"common", "rare"}:
        effective = [stat + 1 for stat in effective]
    for index, landmark in enumerate(("research_archive", "engineering_hub", "media_tower")):
        if landmark in landmarks:
            effective[index] += 2
    if "athletics_academy" in landmarks:
        effective[3] *= 2
    weighted = sum(
        weight * stat for weight, stat in zip(BUILDINGS[building], effective, strict=True)
    )
    return weighted * LEVEL_PRODUCTIVITY[level] * (
        110 if "innovation_center" in landmarks else 100
    )


def income_per_day(building: str, level: int, stats: tuple[int, ...]) -> Fraction:
    return Fraction(income_numerator(building, level, stats, set()), 200 * 100 * 100)


def ceil_percent(amount: int, percent: int) -> int:
    return (amount * percent + 99) // 100
