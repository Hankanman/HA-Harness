"""Who lives in a made-up house."""

from __future__ import annotations

from dataclasses import dataclass, field
import random

_NAMES = [
    "Ada",
    "Aisha",
    "Amir",
    "Anna",
    "Arun",
    "Bea",
    "Ben",
    "Cara",
    "Chen",
    "Clara",
    "Dan",
    "Dev",
    "Ella",
    "Emil",
    "Esme",
    "Eva",
    "Farah",
    "Finn",
    "Freya",
    "George",
    "Grace",
    "Hana",
    "Harry",
    "Ines",
    "Iris",
    "Ivan",
    "Jack",
    "Jo",
    "Kai",
    "Kofi",
    "Lena",
    "Lily",
    "Luca",
    "Maya",
    "Milo",
    "Mina",
    "Nadia",
    "Nia",
    "Noah",
    "Nora",
    "Olga",
    "Omar",
    "Otto",
    "Pia",
    "Priya",
    "Quinn",
    "Rafi",
    "Rosa",
    "Ruth",
    "Sofia",
    "Tara",
    "Theo",
    "Uma",
    "Vera",
    "Will",
    "Yara",
    "Yusuf",
    "Zoe",
]
_PET_NAMES = [
    "Biscuit",
    "Bramble",
    "Clover",
    "Domino",
    "Fig",
    "Mango",
    "Pickle",
    "Poppy",
    "Rolo",
    "Ziggy",
]

#: How someone fills their days: ``WORK`` out at work on set hours,
#: ``HYBRID`` some days at home, ``REMOTE`` all of them, ``NIGHTS`` the same
#: nights every week.
WORK, HYBRID, REMOTE, NIGHTS = "work", "hybrid", "remote", "nights"
HOME, RETIRED, STUDENT = "home", "retired", "student"
PUPIL, TODDLER = "pupil", "toddler"
CHILDREN = frozenset({PUPIL, TODDLER})


@dataclass(frozen=True, slots=True)
class Resident:
    """Someone who lives there."""

    slug: str
    name: str
    age: int
    does: str


@dataclass(slots=True)
class Family:
    """Who lives there.

    Attributes:
        description: Them, in a few words.
        people: Everyone, adults first.
        bedrooms: Who shares each bedroom, the main one first.
        pets: Their kind (``dog`` or ``cat``) and names; all of one kind.
    """

    description: str
    people: list[Resident] = field(default_factory=list[Resident])
    bedrooms: list[list[str]] = field(default_factory=list[list[str]])
    pets: tuple[str, list[str]] = ("", [])

    @property
    def desk(self) -> bool:
        """Whether someone works or studies at home."""
        return any(p.does in (HYBRID, REMOTE, STUDENT) for p in self.people)

    @property
    def adults(self) -> list[Resident]:
        """Those who aren't children."""
        return [p for p in self.people if p.does not in CHILDREN]


def move_in(rng: random.Random) -> Family:
    """A household: one person, a couple, a family or people sharing."""
    names = rng.sample(_NAMES, 8)
    kind = rng.choices(
        ("single", "couple", "family", "lone parent", "sharers", "retired"),
        (18, 22, 30, 8, 9, 13),
    )[0]
    adults = {"single": 1, "lone parent": 1, "sharers": rng.randint(2, 4)}.get(kind, 2)
    if kind == "retired" and rng.random() < 0.45:
        adults = 1
    children = 0
    if kind in ("family", "lone parent"):
        children = rng.choices((1, 2, 3), (4, 5, 2))[0]

    family = Family("")
    jobs = (WORK, HYBRID, REMOTE, NIGHTS, HOME, STUDENT)
    for number in range(adults):
        name = names.pop()
        if kind == "retired":
            does, age = RETIRED, rng.randint(64, 88)
        else:
            chances = (
                (45, 25, 14, 7, 9, 0) if kind != "sharers" else (45, 20, 8, 7, 3, 25)
            )
            does = rng.choices(jobs, chances)[0]
            age = rng.randint(20, 34) if kind == "sharers" else rng.randint(27, 62)
        family.people.append(Resident(name.lower(), name, age, does))
        if number == 0 or kind == "sharers":
            family.bedrooms.append([name.lower()])
        else:
            family.bedrooms[0].append(name.lower())
    for number in range(children):
        name = names.pop()
        # Nobody was a parent before they were twenty.
        oldest = min(17, *(p.age - 20 for p in family.people[:adults]))
        age = rng.randint(2, oldest)
        does = TODDLER if age < 5 else PUPIL
        family.people.append(Resident(name.lower(), name, age, does))
        # The third shares with the second.
        if number < 2:
            family.bedrooms.append([name.lower()])
        else:
            family.bedrooms[-1].append(name.lower())

    pets = rng.choices(("", "dog", "cat"), (60, 22, 18))[0]
    if pets:
        count = rng.choices((1, 2), (3, 1))[0]
        family.pets = (pets, rng.sample(_PET_NAMES, count))
    who = {
        "single": "One person",
        "couple": "A couple",
        "family": "A couple",
        "lone parent": "A parent",
        "sharers": f"{adults} people sharing",
        "retired": "A retired couple" if adults == 2 else "One retired person",
    }[kind]
    if children:
        who += f" with {children} {'child' if children == 1 else 'children'}"
    if pets:
        number = len(family.pets[1])
        who += f"{' and' if children else ' with'} {f'a {pets}' if number == 1 else f'{number} {pets}s'}"
    family.description = who
    return family
