"""How the people of a made-up house spend their weeks."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import random
from typing import Any

from .family import (
    CHILDREN,
    HYBRID,
    NIGHTS,
    PUPIL,
    REMOTE,
    RETIRED,
    STUDENT,
    TODDLER,
    WORK,
    Family,
    Resident,
)
from .rooms import ELSEWHERE, House

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAYS = list(_DAYS[:5])

_AWAY = {"any": [{"week": "away"}, {"week": "holiday"}]}


def _clock(hours: float, jitter: float = 0.0) -> str:
    """A time of day, with its jitter in minutes: ``07:30 ±10m``."""
    minutes = round(hours * 60)
    text = f"{minutes // 60:02d}:{minutes % 60:02d}"
    return f"{text} ±{round(jitter)}m" if jitter >= 1 else text


def _stay(
    room: str, label: str, start: str, *, chance: float = 1.0, **rest: str
) -> Any:
    stay: dict[str, Any] = {"room": room, "label": label, "from": start}
    # ``length`` is ``for`` in the file, which Python keeps for itself.
    stay |= {"for" if key == "length" else key: value for key, value in rest.items()}
    if chance < 1:
        stay["chance"] = round(chance, 2)
    return stay


@dataclass(slots=True)
class _Ways:
    """What the household does together, and so agrees on."""

    dinner: float
    eats_in: str
    dogs: bool
    away: float
    holiday: float
    guests: float
    guests_from: float


def _weights(
    who: Resident, house: House, rng: random.Random
) -> dict[str, dict[str, float]]:
    """How likely they are to be in each room, by the time of day."""
    own = house.beds[who.slug]
    living = house.get("living", "open")
    child, private = who.does in CHILDREN, who.does in (PUPIL, STUDENT)
    # Morning, day, evening, late.
    table: dict[str, tuple[float, float, float, float]] = {
        living: (2, 3, 5, 5),
        own: (2, 4, 4, 6) if private else (1.5, 0.7, 0.8, 2),
        house.washing[who.slug]: (1, 0.5, 0.6, 0.7),
        ELSEWHERE: (0.4, 1.0, 0.6, 0.1),
    }
    extras: dict[str, tuple[float, float, float, float]] = {
        "kitchen": (4, 2.5, 2.5, 0.8),
        "dining": (1, 0.8, 1, 0.2),
        "wc": (0.4, 0.7, 0.6, 0.2),
        "conservatory": (0.4, 1.5, 0.6, 0.1),
        "den": (0.1, 0.8, 1.2, 0.8),
    }
    if not child:
        extras |= {
            "study": (0.3, 0.8, 0.6, 0.3),
            "utility": (0.3, 0.5, 0.2, 0.05),
            "garage": (0.05, 0.4, 0.1, 0),
            "pantry": (0.2, 0.2, 0.2, 0),
            "cellar": (0.1, 0.3, 0.15, 0.02),
            # The spare bed is where the ironing goes.
            "guest": (0.05, 0.2, 0.1, 0.02),
        }
    if house.washing[who.slug] != house.get("bathroom"):
        # They wash in their own, but don't always go that far.
        extras["bathroom"] = (0.15, 0.3, 0.3, 0.1)
    for kind, chances in extras.items():
        if room := house.find(kind):
            table[room] = chances
    taste = {room: rng.lognormvariate(0, 0.45) for room in table}
    return {
        when: {
            room: round(chances[n] * taste[room], 2)
            for room, chances in table.items()
            if chances[n]
        }
        for n, when in enumerate(("morning", "day", "evening", "late"))
    }


def _working_day(
    who: Resident, house: House, weeks: dict[str, Any], rng: random.Random
) -> tuple[list[Any], float]:
    """The blocks for what fills their weekdays, and when they get up for it."""
    desk = house.find("study") or (
        house.beds[who.slug]
        if rng.random() < 0.5
        else house.get("dining", "living", "open")
    )
    kitchen = house.get("kitchen", "open")

    def at_desk(start: float, end: float, label: str) -> list[Any]:
        noon = rng.uniform(12, 13.3)
        return [
            _stay(desk, label, _clock(start, 10), until=_clock(noon, 10)),
            _stay(kitchen, "lunch", _clock(noon + 0.1, 5), length="25m"),
            _stay(desk, label, _clock(noon + 0.7, 8), until=_clock(end, 25)),
        ]

    if who.does in (WORK, HYBRID, REMOTE):
        start = rng.choices((7.0, 8.5, 9.0, 11.0), (3, 6, 5, 1))[0]
        end = start + rng.choices((8.5, 6.0, 9.5), (6, 2, 2))[0]
        travel = rng.uniform(0.2, 1.2)
        out = {
            "label": "work",
            "from": _clock(start - travel, rng.uniform(4, 14)),
            "until": _clock(end + travel, rng.uniform(8, 35)),
        }
        up = start - travel - rng.uniform(0.8, 1.5)
        office: dict[str, Any] = {"out": [out]}
        remote = {"stays": at_desk(start, end, "work")}
        if who.does == HYBRID:
            draw = f"home_{who.slug}"
            some = rng.randint(1, 3)
            weeks[draw] = {"pick": _WEEKDAYS, "count": {some: 3, some + 1: 2}}
            choice = {"first": [{"when": {"week": draw}, **remote}, office]}
            return [{"when": {"weekend": False}, **choice}], up
        if who.does == REMOTE:
            return [{"when": {"weekend": False}, **remote}], start - rng.uniform(
                0.6, 1.6
            )
        days = _WEEKDAYS
        if rng.random() < 0.3:
            # Part time, or a shop's week, weekends and bank holidays included.
            days = sorted(rng.sample(_DAYS, rng.randint(3, 5)), key=_DAYS.index)
        return [{"when": {"weekday": days}, **office}], up
    if who.does == NIGHTS:
        first, count = rng.randrange(7), rng.randint(3, 4)
        nights = [_DAYS[(first + n) % 7] for n in range(count)]
        after = [_DAYS[(first + n + 1) % 7] for n in range(count)]
        home, leave = rng.uniform(6.8, 8.5), rng.uniform(19.5, 21.8)
        shift = {"label": "night shift", "until": _clock(home, 10), "from": "04:00"}
        sleep = _stay(
            house.beds[who.slug],
            "day sleep",
            _clock(home + 0.6, 10),
            until=_clock(rng.uniform(13.5, 15.5), 25),
        )
        tonight = {"label": "night shift", "from": _clock(leave, 6), "until": "28:00"}
        return [
            {"when": {"weekday": after}, "out": [shift], "stays": [sleep]},
            {"when": {"weekday": nights}, "out": [tonight]},
        ], rng.uniform(7.5, 9.5)
    if who.does == STUDENT:
        lectures = {
            "label": "lectures",
            "from": _clock(rng.uniform(9, 11), 30),
            "until": _clock(rng.uniform(14, 17.5), 50),
            "chance": round(rng.uniform(0.4, 0.8), 2),
        }
        study = _stay(
            house.beds[who.slug], "work", _clock(18.2, 40), length="1h30m", chance=0.4
        )
        return [
            {"when": {"weekend": False}, "out": [lectures], "stays": [study]}
        ], rng.uniform(7.8, 10)
    if who.does == PUPIL:
        later = 0.3 if who.age > 10 else 0.0
        school = {
            "label": "school",
            "from": _clock(8.45 - later, 5),
            "until": _clock(15.6 + later, 12),
        }
        club = {
            "label": "club",
            "from": _clock(15.5),
            "until": _clock(17, 12),
            "chance": round(rng.uniform(0.1, 0.4), 2),
        }
        return [{"when": {"school": True}, "out": [school, club]}], rng.uniform(
            6.8, 7.5
        )
    if who.does == TODDLER:
        nursery = {
            "label": "nursery",
            "from": _clock(8.7, 8),
            "until": _clock(rng.choice((12.6, 15.3, 17.3)), 10),
        }
        days = sorted(rng.sample(_WEEKDAYS, rng.randint(2, 5)), key=_DAYS.index)
        when = {"weekday": days, "weekend": False}
        return [{"when": when, "out": [nursery]}], rng.uniform(6, 7.2)
    errands = {
        "label": "errands",
        "from": _clock(rng.uniform(9.5, 14), 40),
        "until": _clock(rng.uniform(14.2, 16), 35),
        "chance": round(rng.uniform(0.25, 0.6), 2),
    }
    return [{"out": [errands]}], rng.uniform(6.3, 8.6)


def _routine(
    who: Resident,
    order: int,
    family: Family,
    house: House,
    ways: _Ways,
    weeks: dict[str, Any],
    rng: random.Random,
) -> list[Any]:
    """One resident's week."""
    child = who.does in CHILDREN
    own, wash = house.beds[who.slug], house.washing[who.slug]
    kitchen, living = house.get("kitchen", "open"), house.get("living", "open")
    fills, up = _working_day(who, house, weeks, rng)
    up = max(up, 5.5)
    lie_in = up + (0.2 if who.does in (TODDLER, RETIRED) else rng.uniform(0.4, 2.2))
    # A day starts at 04:00: nobody may wake before, however unlucky the draw.
    lazy = min(25.0, (lie_in - 4) * 60 / 6)
    if who.does == TODDLER:
        bed = rng.uniform(18.8, 20)
    elif who.does == PUPIL:
        bed = 19.5 + (who.age - 5) * 0.27 + rng.uniform(-0.3, 0.3)
    else:
        bed = rng.uniform(21.8, 24.3)
    dinner = _clock(ways.dinner, 12)

    blocks: list[Any] = [
        {"let": {"dinner": dinner}, "bed": _clock(bed, rng.uniform(10, 30))},
        {
            "first": [
                {"when": {"weekend": True}, "wake": _clock(lie_in, lazy)},
                {"wake": _clock(up, rng.uniform(4, 14))},
            ]
        },
    ]
    # Mornings: a wash (or in the evening) and breakfast.
    label = "bath" if child or rng.random() < 0.12 else "shower"
    if child or rng.random() < 0.25:
        when = f"bed - {50 + 12 * (order % 3)}m"
        shower = _stay(wash, label, when, length="18m", chance=0.6)
    else:
        # One after another, where they share a bathroom.
        when = f"wake + {4 + 16 * (order % 3)}m"
        shower = _stay(wash, label, when, length=f"{rng.randint(8, 18)}m", chance=0.85)
    breakfast = _stay(
        kitchen,
        "breakfast",
        f"wake + {24 + 16 * (order % 3)}m",
        length="12m",
        chance=0.8,
    )
    evening = [
        _stay(ways.eats_in, "dinner", "dinner", length="32m", chance=0.88),
        _stay(own, "in bed", f"bed - {rng.randint(10, 45)}m", until="bed", chance=0.7),
    ]
    if not child:
        tv = _stay(
            living, "tv", "dinner + 50m", until=f"bed - {rng.randint(46, 80)}m",
            chance=rng.uniform(0.3, 0.8),
        )  # fmt: skip
        evening.append(tv)
    blocks.append({"stays": [shower, breakfast]})
    blocks += fills

    adults = family.adults
    if not child:
        # The cooking and the wash go round.
        cooks = [d for n, d in enumerate(_DAYS) if n % len(adults) == order]
        cooking = _stay(kitchen, "cooking", "dinner - 40m", until="dinner", chance=0.85)
        blocks.append({"when": {"weekday": cooks}, "stays": [cooking]})
        if order == 0:
            days = rng.sample(_DAYS, 1 + len(family.people) // 2)
            start = _clock(rng.choice((10.0, 17.5, 18.0)), 20)
            blocks.append(
                {
                    "when": {"weekday": sorted(days, key=_DAYS.index)},
                    "let": {"wash": start},
                    "stays": [
                        _stay(house.machine, "loading the washer", "wash", length="6m"),
                        _stay(
                            house.machine, "moving the wash to the dryer",
                            "wash + 1h36m", length="6m",
                        ),
                    ],
                }
            )  # fmt: skip
        if ways.dogs and order == 0:
            walks = [
                {
                    "label": "dog walk",
                    "from": _clock(at, 12),
                    "until": _clock(at + rng.uniform(0.4, 0.9), 8),
                    "with_pets": True,
                    "chance": 0.85,
                }
                for at in (max(up + 0.4, 6.5), rng.uniform(17.8, 20.5))
            ]
            blocks.append({"out": walks})
    blocks.append({"stays": evening})

    # Out and about, unless they are away or have people round.
    outings: list[Any] = []
    if not child:
        for label, start, length in rng.sample(
            [
                ("gym", 18.3, 1.5),
                ("friends", 19.2, 3.2),
                ("choir", 19.4, 2.0),
                ("drinks", 18.0, 4.0),
            ],
            2,
        ):
            outings.append(
                {
                    "when": {"weekday": sorted(rng.sample(_DAYS, 2), key=_DAYS.index)},
                    "chance": round(rng.uniform(0.1, 0.6), 2),
                    "out": [
                        {
                            "label": label,
                            "from": _clock(start, 20),
                            "until": _clock(start + length, 30),
                        }
                    ],
                }
            )
    outings.append(
        {
            "when": {"weekend": True},
            "chance": round(rng.uniform(0.3, 0.7), 2),
            "out": [
                {
                    "label": "day out",
                    "from": _clock(rng.uniform(9.8, 13), 35),
                    "until": _clock(rng.uniform(13.5, 17.5), 45),
                }
            ],
        }
    )
    blocks.append(
        {
            "first": [
                {
                    "when": {"week": ["guests", "guests_day"]},
                    "stays": [
                        _stay(
                            living, "guests", _clock(ways.guests_from),
                            until=_clock(ways.guests_from + 2.5, 15),
                        )
                    ],
                },
                *outings,
            ]
        }
    )  # fmt: skip
    trip: dict[str, Any] = {"with_pets": True} if ways.dogs else {}
    leave, back = _clock(rng.uniform(9, 9.4)), _clock(17.5)
    blocks += [
        {
            "when": {"week": "holiday"},
            "out": [{"label": "holiday", "from": "04:00", "until": "28:00", **trip}],
        },
        {
            "when": {"weekday": "sat", "week": "away"},
            "out": [{"label": "away", "from": leave, "until": "28:00", **trip}],
        },
        {
            "when": {"weekday": "sun", "week": "away"},
            "out": [{"label": "away", "from": "04:00", "until": back, **trip}],
        },
    ]
    return blocks


def _visitors(house: House, ways: _Ways, rng: random.Random) -> list[Any]:
    """Those who call, and when."""
    living, kitchen = house.get("living", "open"), house.get("kitchen", "open")
    start, end = _clock(ways.guests_from), _clock(ways.guests_from + 2.5, 15)
    friend = {
        "id": "friend",
        "name": "A friend",
        "weights": {living: 6, kitchen: 2, house.places["bathroom"]: 0.5},
        "routine": [
            {
                "first": [
                    {
                        "when": {"week": ["guests", "guests_day"], "not": _AWAY},
                        "present": {"from": start, "until": end},
                        "stays": [_stay(living, "guests", start, length="1h")],
                    },
                    {"absent": ELSEWHERE},
                ]
            }
        ],
    }
    found = [friend]

    def caller(
        slug: str, name: str, days: Sequence[str], at: float, hours: float
    ) -> Any:
        rooms = [r.slug for r in house.rooms if r.kind not in ("garage", "pantry")]
        weights = dict.fromkeys(rooms, 1) if slug == "cleaner" else {kitchen: 1}
        return {
            "id": slug,
            "name": name,
            "weights": weights,
            "routine": [
                {
                    "first": [
                        {
                            "when": {"weekday": list(days), "not": _AWAY},
                            "let": {"arrive": _clock(at, 10)},
                            "present": {
                                "from": "arrive",
                                "until": f"arrive + {round(hours * 60)}m",
                            },
                        },
                        {"absent": ELSEWHERE},
                    ]
                }
            ],
        }

    if rng.random() < 0.15:
        day = [rng.choice(_WEEKDAYS)]
        hours = rng.uniform(1.5, 3)
        found.append(caller("cleaner", "The cleaner", day, rng.uniform(9, 13), hours))
    if ways.dogs and rng.random() < 0.3:
        days = sorted(rng.sample(_WEEKDAYS, rng.randint(1, 4)), key=_DAYS.index)
        at = rng.uniform(11.5, 13.5)
        found.append(caller("dog_walker", "Dog walker", days, at, 0.4))
    return found


def live_in(family: Family, house: House, rng: random.Random) -> dict[str, Any]:
    """The file's ``week``, ``people``, ``visitors`` and ``pets``."""
    kind, pets = family.pets
    young = any(p.does in CHILDREN for p in family.people)
    kitchen = house.get("kitchen", "open")
    ways = _Ways(
        dinner=rng.uniform(17.2, 18.8) if young else rng.uniform(17.8, 20.2),
        eats_in=house.find("dining")
        or rng.choice((kitchen, house.get("living", "open"))),
        dogs=kind == "dog",
        away=rng.uniform(0.02, 0.15),
        holiday=rng.uniform(0.01, 0.06),
        guests=rng.uniform(0.05, 0.6),
        guests_from=rng.choice((14.5, 19.0, 19.5)),
    )
    weeks: dict[str, Any] = {
        "away": {"chance": round(ways.away, 3)},
        "holiday": {"chance": round(ways.holiday, 3)},
        "guests": {"chance": round(ways.guests, 2)},
        "guests_day": {"one_of": ["fri", "sat", "sun"]},
    }
    people: list[Any] = []
    for order, who in enumerate(family.people):
        carries = who.age >= 11 and rng.random() < 0.93
        person: dict[str, Any] = {
            "id": who.slug,
            "name": who.name,
            "age": who.age,
            "bedroom": house.beds[who.slug],
            "sleep": rng.choices(("none", "binary", "confidence"), (6, 2, 2))[0],
            "phone": carries,
        }
        if carries and rng.random() < 0.12:
            person["phone_unavailable_when_away"] = True
        person["weights"] = _weights(who, house, rng)
        person["routine"] = _routine(who, order, family, house, ways, weeks, rng)
        people.append(person)

    visitors = _visitors(house, ways, rng)
    found: dict[str, Any] = {"week": weeks, "people": people, "visitors": visitors}
    if pets:
        rooms = {
            room.slug: round(rng.uniform(0.3, 3), 1)
            for room in house.rooms
            if room.kind in ("living", "open", "kitchen", "hall", "landing", "bedroom")
        }
        after = [p.slug for p in family.adults]
        after += [v["id"] for v in visitors if v["id"] == "dog_walker"]
        found["pets"] = [
            {
                "id": name.lower(),
                "name": name,
                "kind": kind,
                "age": rng.randint(1, 14),
                "bedroom": rng.choice(list(rooms)),
                # Dogs keep people company; cats please themselves.
                **({"follows": after} if kind == "dog" else {}),
                "weights": rooms,
            }
            for name in pets
        ]
    return found
