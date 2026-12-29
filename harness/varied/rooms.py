"""The rooms of a made-up house, and the doors between them."""

from __future__ import annotations

from dataclasses import dataclass, field
import random
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .family import Family

ELSEWHERE = "elsewhere"

#: What a kind of room may be called, and how big it is (cubic metres).
_KINDS: dict[str, tuple[tuple[str, ...], str, tuple[float, float]]] = {
    "hall": (("hall", "hallway", "entrance_hall"), "passageway", (9, 28)),
    "landing": (("landing", "upstairs_hall"), "passageway", (7, 22)),
    "living": (("living_room", "lounge", "sitting_room"), "social", (32, 75)),
    "kitchen": (("kitchen",), "food_prep", (18, 45)),
    "open": (("living_kitchen", "open_plan", "family_room"), "social", (60, 130)),
    "dining": (("dining_room", "dining"), "eating", (22, 42)),
    "wc": (("wc", "toilet", "cloakroom"), "bathroom", (3, 7)),
    "bathroom": (("bathroom", "family_bathroom"), "bathroom", (8, 20)),
    "ensuite": (("ensuite", "shower_room"), "bathroom", (6, 13)),
    "utility": (("utility", "laundry_room"), "utility", (8, 20)),
    "study": (("study", "office"), "working", (14, 32)),
    "garage": (("garage",), "garage", (35, 75)),
    "conservatory": (("conservatory", "sun_room"), "social", (22, 50)),
    "pantry": (("pantry", "store"), "utility", (4, 9)),
    "cellar": (("basement", "cellar"), "utility", (20, 70)),
    "den": (("den", "games_room"), "social", (28, 60)),
}


@dataclass(frozen=True, slots=True)
class Room:
    """One room."""

    slug: str
    kind: str
    purpose: str
    floor: str
    volume: float


@dataclass(slots=True)
class House:
    """The rooms, and how they connect.

    Attributes:
        rooms: Every room, whether or not it will have a sensor.
        doors: Pairs of them, or of one and ``elsewhere``.
        entrance: Where the front door is.
        beds: Whose bedroom is whose, by person.
        washing: Where each person washes.
        machine: Where the washing machine is.
    """

    rooms: list[Room] = field(default_factory=list[Room])
    doors: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    entrance: str = ""
    beds: dict[str, str] = field(default_factory=dict[str, str])
    washing: dict[str, str] = field(default_factory=dict[str, str])
    machine: str = ""

    def find(self, *kinds: str) -> str | None:
        """The first room of the first of these kinds there is."""
        for kind in kinds:
            for room in self.rooms:
                if room.kind == kind:
                    return room.slug
        return None

    def get(self, *kinds: str) -> str:
        """``find``, where there is sure to be one."""
        found = self.find(*kinds)
        assert found is not None, kinds
        return found

    @property
    def places(self) -> dict[str, str]:
        """The harness's own names for rooms, as this house's."""
        return {
            "hallway": self.entrance,
            "kitchen": self.get("kitchen", "open"),
            "living_room": self.get("living", "open"),
            "bathroom": self.get("bathroom"),
        }


def build(family: Family, rng: random.Random) -> House:
    """A house with a bedroom for everyone who needs one."""
    house = House()

    def add(kind: str, floor: str, beside: str | None, slug: str | None = None) -> str:
        names, purpose, (low, high) = _KINDS.get(
            kind, (("bedroom",), "sleeping", (20, 48))
        )
        slug = slug or rng.choice(names)
        volume = round(rng.uniform(low, high))
        house.rooms.append(Room(slug, kind, purpose, floor, volume))
        if beside:
            house.doors.append((beside, slug))
        return slug

    sleepers = family.bedrooms
    spare = rng.random() < 0.35
    wanted = len(sleepers) + spare
    storeys = (
        rng.choices((1, 2, 3), (6, 3, 0))[0]
        if wanted == 1
        else rng.choices((1, 2, 3), (3, 7, 0))[0]
        if wanted == 2
        else rng.choices((1, 2, 3), (1, 7, 3))[0]
    )

    ground = "ground"
    # A small flat's front door may open straight into the living room.
    open_plan = rng.random() < (0.55 if storeys == 1 else 0.3)
    if wanted <= 2 and rng.random() < 0.25:
        house.entrance = add("open" if open_plan else "living", ground, None)
        living = middle = house.entrance
    else:
        house.entrance = middle = add("hall", ground, None)
        living = add("open" if open_plan else "living", ground, middle)
    kitchen = living
    if not open_plan:
        kitchen = add("kitchen", ground, rng.choice((middle, living)))
        if rng.random() < 0.35:
            dining = add("dining", ground, kitchen)
            if rng.random() < 0.4:
                house.doors.append((living, dining))
    house.doors.append((house.entrance, ELSEWHERE))
    if rng.random() < (0.35 if storeys == 1 else 0.9):
        house.doors.append((rng.choice((kitchen, living)), ELSEWHERE))

    if storeys > 1 and rng.random() < 0.65:
        _ = add("wc", ground, middle)
    if rng.random() < (0.15 if storeys == 1 else 0.4):
        house.machine = add("utility", ground, kitchen)
    if rng.random() < 0.15:
        _ = add("pantry", ground, kitchen)
    if storeys > 1 and rng.random() < 0.25:
        _ = add("garage", ground, house.machine or middle)
    if storeys > 1 and rng.random() < 0.12:
        _ = add("conservatory", ground, living)

    if storeys > 1 and rng.random() < 0.15:
        cellar = add("cellar", "basement", middle)
        if not house.machine and rng.random() < 0.5:
            house.machine = cellar
        if rng.random() < 0.45:
            _ = add("den", "basement", cellar)

    upstairs = "ground" if storeys == 1 else "first"
    top = middle if storeys == 1 else add("landing", "first", middle)
    # The first bedroom is the biggest; one may be up in the loft.
    names = ["bedroom", "back_bedroom", "small_bedroom", "front_bedroom", "box_room"]
    for number in range(wanted):
        loft = storeys == 3 and number == wanted - 1
        guest = number >= len(sleepers)
        slug = "loft_room" if loft else "guest_room" if guest else names[number]
        kind = "guest" if guest else "bedroom"
        _ = add(kind, "loft" if loft else upstairs, top, slug)
        if guest:
            continue
        for who in sleepers[number]:
            house.beds[who] = slug
    bathroom = add("bathroom", upstairs, top)
    house.washing = dict.fromkeys(house.beds, bathroom)
    if rng.random() < (0.15 if storeys == 1 else 0.45):
        ensuite = add("ensuite", upstairs, "bedroom")
        house.washing |= dict.fromkeys(sleepers[0], ensuite)
    if rng.random() < (0.6 if family.desk else 0.12):
        # Downstairs in some houses, a room off the landing in others.
        below = storeys > 1 and rng.random() < 0.4
        _ = add("study", ground if below else upstairs, middle if below else top)
    house.machine = house.machine or rng.choice((kitchen, kitchen, bathroom))
    return house
