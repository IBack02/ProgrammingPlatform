"""Season identifiers, plus synthetic test data for the local dBug double. No real students live here."""

from .game import LEGENDARY_CATALOGUE, VAULT_FALLBACK

DEFAULT_CLASS_ID = "class-test-7a"
DEFAULT_FIRST_MARKET = "2027-01-09"
RULES_VERSION = "season-rules-0.1"

# catalogue id -> (display name, rarity, stats as analysis/engineering/communication/athletics)
CHARACTERS = {
    "arman": ("Арман", "rare", (8, 1, 4, 1)),
    "dana": ("Дана", "rare", (1, 8, 4, 1)),
}
_LEGEND_NAMES = {
    "demo-legend-analysis": "Легенда аналитики",
    "demo-legend-athletics": "Легенда атлетики",
    VAULT_FALLBACK[0]: "Хранитель легенд",
}
for _id, _stats in {**LEGENDARY_CATALOGUE, VAULT_FALLBACK[0]: VAULT_FALLBACK[1]}.items():
    CHARACTERS[_id] = (_LEGEND_NAMES.get(_id, _id), "legendary", tuple(_stats))

# student id -> (display name, role)
STUDENTS = {
    "stu-aida": ("Аида", "student"),
    "stu-amir": ("Амир", "student"),
    "stu-dana": ("Дана К.", "student"),
    "stu-teacher": ("Учитель (тест)", "staff"),
}
for _n in range(1, 46):
    STUDENTS[f"stu-test-{_n:02d}"] = (f"Тест {_n:02d}", "student")

# class id -> ordered roster of student ids
CLASSES = {
    DEFAULT_CLASS_ID: ["stu-aida", "stu-amir"],
}

# Collections already complete in the synthetic journal before the season starts.
JOURNAL_SEED = [
    ("seed-stu-aida-arman", "stu-aida", "arman"),
]


def participant_id(student_id: str) -> str:
    return "part-" + student_id.removeprefix("stu-")


def student_for_participant(participant: str) -> str:
    return "stu-" + participant.removeprefix("part-")


def instance_id(participant: str, catalogue_id: str) -> str:
    return f"{participant}.{catalogue_id}"


def split_instance(character_id: str) -> tuple[str, str]:
    participant, _, catalogue_id = character_id.partition(".")
    return participant, catalogue_id
