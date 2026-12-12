# pyright: reportAny=false, reportExplicitAny=false, reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
# (these modules read untyped YAML and check it as they go)
"""A person's day, written as data rather than code.

A profile file gives each resident a ``routine``: a list of blocks, each of
which may say when it applies and what it adds to the day. The harness turns
the list into a day plan (``household.DayPlan``) for any date, from the seed
and the date alone, like every other day in the simulation.

A block is a mapping. Its keys are read, and so applied, in the order they
are written:

``when``
    Conditions, all of which must hold (see below). Without it the block
    always applies.
``chance``
    A probability from 0 to 1, drawn after ``when`` holds.
``let``
    Names for times, ``{up: "07:45 ±10m"}``, to use later in the day.
``wake``, ``bed``
    When they get up and when they fall asleep. A resident needs both.
``out``
    Time away: ``{label: London, from: "07:12 ±20m", until: "18:54 ±30m"}``.
    ``with_pets: true`` takes the pets too.
``stays``
    Fixed stays at home: ``{room: study, label: work, from: "08:48 ±15m",
    until: "12:24 ±15m"}`` or ``from`` and ``for: 20m``. A stay can carry a
    ``chance`` of its own.
``present``, ``absent``
    For a visitor: ``{from, until}``, the only time they are about, or
    ``absent: elsewhere`` for a day they don't come.
``first``
    A list of blocks, of which only the first whose ``when`` and ``chance``
    hold applies.

A time is a clock time (``6:24``), a name set by ``let``, ``wake`` or
``bed``, with minutes added or taken off (``wake + 3m``, ``up - 1h30m``), and
then ``±`` the standard deviation of its jitter, in minutes (``19:00 ±8m``).
Past ``24:00`` is after midnight.

``when`` conditions: ``weekday`` (``[mon, tue]`` or ``mon-fri``), ``weekend``
(true on bank holidays too), ``school`` (a term-time school day), ``week``
(a name from the profile's ``week`` section that holds today), ``not`` and
``any`` (a list of conditions).

The profile's ``week`` section draws once a week, the same for everyone who
reads it: ``{london: {pick: [mon-fri], count: {1: 4, 2: 4, 3: 2}}}`` for
some days of the week, ``{early: {one_of: [wed, thu]}}`` for one day and
``{away: {chance: 0.17}}`` for a week that is or isn't.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
import random
import re
from typing import Any, final

from ..household import (
    DAY_END,
    DAY_START,
    WITH_PETS,
    Anchor,
    DayContext,
    DayPlan,
    Out,
    day_context,
)

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_DURATION = r"(?:\d+(?:\.\d+)?h(?:\d+(?:\.\d+)?m)?|\d+(?:\.\d+)?m)"
_TIME = re.compile(
    rf"^(?P<base>\d{{1,2}}:\d{{2}}|[a-z_][a-z0-9_]*)"
    rf"(?P<terms>(?:[+-]{_DURATION})*)"
    rf"(?:(?:±|\+-)(?P<jitter>{_DURATION}))?$"
)
_LENGTH = re.compile(rf"^(?P<length>{_DURATION})(?:(?:±|\+-)(?P<jitter>{_DURATION}))?$")


class ProfileError(ValueError):
    """A profile file that can't be used."""


def _minutes(text: str) -> float:
    """``1h30m`` as minutes."""
    return sum(
        float(number) * (60.0 if unit == "h" else 1.0)
        for number, unit in re.findall(r"(\d+(?:\.\d+)?)([hm])", text)
    )


@dataclass(frozen=True, slots=True)
class Time:
    """A time of day, or a length of time, with the jitter it is drawn with.

    Attributes:
        base: Clock hours, or the name of a time set earlier in the day.
        offset: Hours added to it.
        jitter: Standard deviation of the noise drawn on top, in hours.
        where: Where in the file it was written, for the error a run-time
            fault (a name used before it is set) is reported with.
    """

    base: float | str
    offset: float = 0.0
    jitter: float = 0.0
    where: str = ""

    def at(self, day: _Day) -> float:
        """The time, drawing its jitter from the day's random stream."""
        base = self.base
        if isinstance(base, str):
            if base not in day.scope:
                here = f"{self.where}: " if self.where else ""
                raise ProfileError(
                    f"{here}{base!r} is not set on {day.ctx.day:%A %d %B %Y}: a "
                    "time can only use a name a block before it (or its own "
                    "block) has set"
                )
            base = day.scope[base]
        value = base + self.offset
        if self.jitter:
            value += day.rng.gauss(0, self.jitter)
        return value


def parse_time(value: Any, where: str) -> Time:
    """Read a time like ``19:00 ±8m`` or ``wake + 3m``.

    Raises:
        ProfileError: If it isn't one.
    """
    if not isinstance(value, str):
        raise ProfileError(
            f'{where}: a time is written in quotes, like "07:30 ±10m" (got {value!r})'
        )
    match = _TIME.match(value.replace(" ", "").lower())
    if match is None:
        raise ProfileError(
            f"{where}: can't read the time {value!r}; use a clock time like "
            '"07:30" or a name like "wake", then optionally +20m or -1h, '
            "then optionally ±10m of jitter"
        )
    base: Any = match["base"]
    if ":" in base:
        hours, minutes = base.split(":")
        base = int(hours) + int(minutes) / 60.0
        if not 0 <= base <= DAY_END or int(minutes) > 59:
            raise ProfileError(f"{where}: {value!r} is not a time of day (0:00-28:00)")
    offset = sum(
        (1 if sign == "+" else -1) * _minutes(duration)
        for sign, duration in re.findall(rf"([+-])({_DURATION})", match["terms"])
    )
    jitter = _minutes(match["jitter"]) if match["jitter"] else 0.0
    return Time(base, offset / 60.0, jitter / 60.0, where)


def parse_length(value: Any, where: str) -> Time:
    """Read a length of time like ``20m`` or ``1h30m ±5m``.

    Raises:
        ProfileError: If it isn't one.
    """
    if not isinstance(value, str):
        raise ProfileError(
            f'{where}: a length is written in quotes, like "20m" (got {value!r})'
        )
    match = _LENGTH.match(value.replace(" ", "").lower())
    if match is None:
        raise ProfileError(
            f"{where}: can't read the length {value!r}; use 20m, 1h or 1h30m, "
            "then optionally ±5m"
        )
    jitter = _minutes(match["jitter"]) if match["jitter"] else 0.0
    return Time(0.0, _minutes(match["length"]) / 60.0, jitter / 60.0, where)


def parse_weekdays(value: Any, where: str) -> tuple[int, ...]:
    """Read days of the week: ``[mon, wed]``, ``sat``, or a range ``mon-fri``.

    Raises:
        ProfileError: If it isn't.
    """
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items:
        raise ProfileError(f"{where}: expected days of the week, like [mon, tue]")
    days: list[int] = []
    for item in items:
        text = str(item).strip().lower()
        first, dash, last = text.partition("-")
        try:
            start = WEEKDAYS.index(first[:3])
            end = WEEKDAYS.index(last[:3]) if dash else start
        except ValueError:
            raise ProfileError(
                f"{where}: {item!r} is not a day of the week (mon, tue, ... sun)"
            ) from None
        if end < start:
            raise ProfileError(f"{where}: the range {item!r} runs backwards")
        days.extend(range(start, end + 1))
    return tuple(dict.fromkeys(days))


# -- the week --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WeekDraw:
    """Something drawn once a week and shared by everyone who reads it.

    Attributes:
        kind: ``pick`` (some days), ``one_of`` (one day) or ``chance``.
        days: The days drawn from.
        counts: For ``pick``, how many, with their weights.
        chance: For ``chance``, the probability.
    """

    kind: str
    days: tuple[int, ...] = ()
    counts: tuple[tuple[int, float], ...] = ((1, 1.0),)
    chance: float = 0.0

    def draw(self, rng: random.Random) -> frozenset[int] | bool:
        """This week's result."""
        if self.kind == "chance":
            return rng.random() < self.chance
        if self.kind == "one_of":
            return frozenset({rng.choice(self.days)})
        count = rng.choices(
            [c for c, _ in self.counts], weights=[w for _, w in self.counts]
        )[0]
        return frozenset(rng.sample(self.days, count))


def _count(count: Any, weight: Any, where: str) -> tuple[int, float]:
    """One ``{how many: weight}`` entry of a week draw."""
    if isinstance(count, bool) or not isinstance(count, int):
        raise ProfileError(f"{where}: how many is a whole number (got {count!r})")
    if isinstance(weight, bool) or not isinstance(weight, (int, float)) or weight < 0:
        raise ProfileError(f"{where}.{count}: a weight of 0 or more (got {weight!r})")
    return count, float(weight)


def parse_week(spec: Any, where: str) -> dict[str, WeekDraw]:
    """Read a profile's ``week`` section.

    Raises:
        ProfileError: If it isn't one.
    """
    if spec is None:
        return {}
    if not isinstance(spec, Mapping):
        raise ProfileError(f"{where}: expected names, each with a way to draw it")
    draws: dict[str, WeekDraw] = {}
    for name, body in spec.items():
        here = f"{where}.{name}"
        if not isinstance(body, Mapping):
            raise ProfileError(f"{here}: expected pick, one_of or chance")
        kinds = [k for k in ("pick", "one_of", "chance") if k in body]
        if len(kinds) != 1:
            raise ProfileError(f"{here}: give exactly one of pick, one_of or chance")
        kind = kinds[0]
        extra = set(body) - {kind, "count"}
        if extra:
            raise ProfileError(f"{here}: unknown key {min(extra)!r}")
        if kind == "chance":
            chance = body["chance"]
            if not isinstance(chance, (int, float)) or not 0 <= chance <= 1:
                raise ProfileError(f"{here}.chance: a probability from 0 to 1")
            draws[name] = WeekDraw("chance", chance=float(chance))
            continue
        days = parse_weekdays(body[kind], f"{here}.{kind}")
        counts: tuple[tuple[int, float], ...] = ((1, 1.0),)
        if "count" in body:
            raw_counts: Any = body["count"]
            if kind != "pick" or not isinstance(raw_counts, Mapping):
                raise ProfileError(
                    f"{here}.count: only pick takes {{how many: weight}}"
                )
            counts = tuple(
                _count(c, w, f"{here}.count")
                for c, w in dict[Any, Any](raw_counts).items()
            )
            if not counts or any(c < 1 or c > len(days) for c, _ in counts):
                raise ProfileError(f"{here}.count: each count is from 1 to {len(days)}")
            if sum(w for _, w in counts) <= 0:
                raise ProfileError(f"{here}.count: the weights can't all be zero")
        draws[name] = WeekDraw(kind, days=days, counts=counts)
    return draws


# -- conditions ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class When:
    """Conditions on a day, all of which must hold."""

    weekday: tuple[int, ...] | None = None
    weekend: bool | None = None
    school: bool | None = None
    week: tuple[str, ...] = ()
    negated: When | None = None
    either: tuple[When, ...] = ()

    def holds(self, day: _Day) -> bool:
        """Whether they all hold on this day."""
        ctx = day.ctx
        if self.weekday is not None and ctx.weekday not in self.weekday:
            return False
        if self.weekend is not None and ctx.weekend != self.weekend:
            return False
        if self.school is not None and ctx.school != self.school:
            return False
        for name in self.week:
            drawn = day.week(name)
            if not (drawn if isinstance(drawn, bool) else ctx.weekday in drawn):
                return False
        if self.negated is not None and self.negated.holds(day):
            return False
        return not self.either or any(w.holds(day) for w in self.either)


def _parse_when(raw: Any, where: str, weeks: Mapping[str, WeekDraw]) -> When:
    if not isinstance(raw, Mapping):
        raise ProfileError(f"{where}: expected conditions, like {{weekday: mon-fri}}")
    spec: dict[str, Any] = dict(raw)
    allowed = {"weekday", "weekend", "school", "week", "not", "any"}
    for key in spec:
        if key not in allowed:
            raise ProfileError(
                f"{where}: unknown condition {key!r} (allowed: {', '.join(sorted(allowed))})"
            )
    for key in ("weekend", "school"):
        if key in spec and not isinstance(spec[key], bool):
            raise ProfileError(f"{where}.{key}: true or false")
    names = spec.get("week", ())
    if isinstance(names, str):
        names = (names,)
    elif isinstance(names, (list, tuple)):
        names = tuple(names)
    else:
        raise ProfileError(f"{where}.week: the name of a week draw, or a list of them")
    for name in names:
        if name not in weeks:
            known = ", ".join(sorted(weeks)) or "none: add a week section"
            raise ProfileError(f"{where}.week: no week draw named {name!r} ({known})")
    either = spec.get("any", [])
    if not isinstance(either, list):
        raise ProfileError(f"{where}.any: a list of conditions")
    return When(
        weekday=parse_weekdays(spec["weekday"], f"{where}.weekday")
        if "weekday" in spec
        else None,
        weekend=spec.get("weekend"),
        school=spec.get("school"),
        week=names,
        negated=_parse_when(spec["not"], f"{where}.not", weeks)
        if "not" in spec
        else None,
        either=tuple(
            _parse_when(item, f"{where}.any[{n}]", weeks)
            for n, item in enumerate(either)
        ),
    )


# -- blocks ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OutSpec:
    """Time away."""

    label: str
    start: Time
    end: Time
    with_pets: bool = False
    chance: float | None = None


@dataclass(frozen=True, slots=True)
class StaySpec:
    """A fixed stay at home."""

    room: str
    label: str
    start: Time
    end: Time | None = None
    length: Time | None = None
    chance: float | None = None


@dataclass(frozen=True, slots=True)
class Block:
    """Part of a day's routine, and when it applies.

    Attributes:
        when: Conditions on the day, if any.
        chance: The probability it applies, if it isn't certain.
        steps: What it does, in order: ``(kind, payload)``.
    """

    when: When | None
    chance: float | None
    steps: tuple[tuple[str, Any], ...]


@final
class _Day:
    """One person's day while it is being planned."""

    def __init__(self, ctx: DayContext, rng: random.Random, seed: int | str) -> None:
        self.ctx = ctx
        self.rng = rng
        self.seed = seed
        self.plan = DayPlan(wake=DAY_START, bed=DAY_END)
        self.scope: dict[str, float] = {}
        self.woke = False
        self.slept = False
        self.weeks: Mapping[str, WeekDraw] = {}
        self._drawn: dict[str, frozenset[int] | bool] = {}

    def week(self, name: str) -> frozenset[int] | bool:
        """This week's draw of ``name``, the same for everyone."""
        if name not in self._drawn:
            year, number, _ = self.ctx.day.isocalendar()
            rng = random.Random(f"{self.seed}:week:{name}:{year}-{number}")
            self._drawn[name] = self.weeks[name].draw(rng)
        return self._drawn[name]


def _flag(value: Any, where: str) -> bool:
    """A true or false that really is one (``'false'`` is text, and truthy)."""
    if not isinstance(value, bool):
        raise ProfileError(f"{where}: true or false (got {value!r})")
    return value


def _chance(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProfileError(f"{where}: a probability from 0 to 1")
    if not 0 <= value <= 1:
        raise ProfileError(f"{where}: a probability from 0 to 1 (got {value})")
    return float(value)


def _entries(value: Any, where: str) -> list[Mapping[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(v, Mapping) for v in value):
        raise ProfileError(f"{where}: expected a list of entries")
    return value


def _unknown(spec: Mapping[str, Any], allowed: set[str], where: str) -> None:
    for key in spec:
        if key not in allowed:
            raise ProfileError(
                f"{where}: unknown key {key!r} (allowed: {', '.join(sorted(allowed))})"
            )


def _parse_out(spec: Mapping[str, Any], where: str) -> OutSpec:
    _unknown(spec, {"label", "from", "until", "with_pets", "chance"}, where)
    for key in ("label", "from", "until"):
        if key not in spec:
            raise ProfileError(f"{where}: needs {key}")
    if not isinstance(spec["label"], str):
        raise ProfileError(f"{where}.label: where they go, e.g. London")
    return OutSpec(
        label=spec["label"],
        start=parse_time(spec["from"], f"{where}.from"),
        end=parse_time(spec["until"], f"{where}.until"),
        with_pets=_flag(spec.get("with_pets", False), f"{where}.with_pets"),
        chance=_chance(spec["chance"], f"{where}.chance") if "chance" in spec else None,
    )


def _parse_stay(spec: Mapping[str, Any], where: str, rooms: frozenset[str]) -> StaySpec:
    _unknown(spec, {"room", "label", "from", "until", "for", "chance"}, where)
    for key in ("room", "label", "from"):
        if key not in spec:
            raise ProfileError(f"{where}: needs {key}")
    if ("until" in spec) == ("for" in spec):
        raise ProfileError(f"{where}: give either until or for (how long)")
    if not isinstance(spec["room"], str) or spec["room"] not in rooms:
        known = ", ".join(sorted(rooms))
        raise ProfileError(f"{where}.room: no room {spec['room']!r} ({known})")
    return StaySpec(
        room=spec["room"],
        label=str(spec["label"]),
        start=parse_time(spec["from"], f"{where}.from"),
        end=parse_time(spec["until"], f"{where}.until") if "until" in spec else None,
        length=parse_length(spec["for"], f"{where}.for") if "for" in spec else None,
        chance=_chance(spec["chance"], f"{where}.chance") if "chance" in spec else None,
    )


def _parse_block(
    spec: Any,
    where: str,
    rooms: frozenset[str],
    weeks: Mapping[str, WeekDraw],
) -> Block:
    if not isinstance(spec, Mapping):
        raise ProfileError(f"{where}: expected a block (a mapping)")
    when: When | None = None
    chance: float | None = None
    steps: list[tuple[str, Any]] = []
    for key, value in spec.items():
        here = f"{where}.{key}"
        if key == "when":
            when = _parse_when(value, here, weeks)
        elif key == "chance":
            chance = _chance(value, here)
        elif key == "let":
            if not isinstance(value, Mapping):
                raise ProfileError(f'{here}: names for times, like {{up: "07:45"}}')
            for name, text in value.items():
                if not re.fullmatch(r"[a-z_][a-z0-9_]*", str(name)):
                    raise ProfileError(f"{here}.{name}: use lower-case letters and _")
                if name in ("wake", "bed"):
                    raise ProfileError(
                        f"{here}.{name}: wake and bed are set by their own keys, "
                        "not by let"
                    )
                steps.append(("let", (str(name), parse_time(text, f"{here}.{name}"))))
        elif key in ("wake", "bed"):
            steps.append((key, parse_time(value, here)))
        elif key == "out":
            steps.append(
                (
                    "out",
                    tuple(
                        _parse_out(item, f"{here}[{n}]")
                        for n, item in enumerate(_entries(value, here))
                    ),
                )
            )
        elif key == "stays":
            steps.append(
                (
                    "stays",
                    tuple(
                        _parse_stay(item, f"{here}[{n}]", rooms)
                        for n, item in enumerate(_entries(value, here))
                    ),
                )
            )
        elif key == "present":
            if not isinstance(value, Mapping):
                raise ProfileError(f"{here}: {{from: ..., until: ...}}")
            _unknown(value, {"from", "until"}, here)
            steps.append(
                (
                    "present",
                    (
                        parse_time(value.get("from"), f"{here}.from"),
                        parse_time(value.get("until"), f"{here}.until"),
                    ),
                )
            )
        elif key == "absent":
            steps.append(("absent", str(value)))
        elif key == "first":
            if not isinstance(value, list) or not value:
                raise ProfileError(f"{here}: a list of blocks")
            steps.append(
                (
                    "first",
                    tuple(
                        _parse_block(item, f"{here}[{n}]", rooms, weeks)
                        for n, item in enumerate(value)
                    ),
                )
            )
        else:
            allowed = "when, chance, let, wake, bed, out, stays, present, absent, first"
            raise ProfileError(f"{where}: unknown key {key!r} (allowed: {allowed})")
    return Block(when, chance, tuple(steps))


@dataclass(frozen=True, slots=True)
class Routine:
    """A person's day, for any date: what ``Person.plan`` calls.

    Attributes:
        blocks: The routine, applied in order.
        weeks: The week draws the blocks may read.
        resident: Whether they live there, and so must wake and sleep.
    """

    blocks: tuple[Block, ...]
    weeks: tuple[tuple[str, WeekDraw], ...] = ()
    resident: bool = True

    def __call__(self, ctx: DayContext, rng: random.Random, seed: int | str) -> DayPlan:
        """Plan the day."""
        day = _Day(ctx, rng, seed)
        day.weeks = dict(self.weeks)
        self._run(self.blocks, day, first_only=False)
        if self.resident and not (day.woke and day.slept):
            missing = "wake" if not day.woke else "bed"
            raise ProfileError(
                f"nothing set {missing} on {ctx.day:%A %d %B %Y}: a resident's "
                "routine must set wake and bed every day"
            )
        return day.plan

    def _passes(self, block: Block, day: _Day) -> bool:
        if block.when is not None and not block.when.holds(day):
            return False
        return block.chance is None or day.rng.random() < block.chance

    def _run(self, blocks: Sequence[Block], day: _Day, *, first_only: bool) -> None:
        for block in blocks:
            if not self._passes(block, day):
                continue
            self._apply(block, day)
            if first_only:
                return

    def _apply(self, block: Block, day: _Day) -> None:
        plan = day.plan
        for kind, payload in block.steps:
            if kind == "let":
                name, time = payload
                day.scope[name] = time.at(day)
            elif kind == "wake":
                plan.wake = day.scope["wake"] = payload.at(day)
                day.woke = True
            elif kind == "bed":
                plan.bed = day.scope["bed"] = payload.at(day)
                day.slept = True
            elif kind == "out":
                for out in payload:
                    if out.chance is not None and day.rng.random() >= out.chance:
                        continue
                    start, end = out.start.at(day), out.end.at(day)
                    if end > start:
                        label = WITH_PETS if out.with_pets else out.label
                        plan.outs.append(Out(start, end, label))
            elif kind == "stays":
                for stay in payload:
                    if stay.chance is not None and day.rng.random() >= stay.chance:
                        continue
                    start = stay.start.at(day)
                    if stay.end is not None:
                        end = stay.end.at(day)
                    else:
                        assert stay.length is not None  # parsed: until or for
                        end = start + stay.length.at(day)
                    if end > start:
                        plan.anchors.append(Anchor(start, end, stay.room, stay.label))
            elif kind == "present":
                start, end = payload[0].at(day), payload[1].at(day)
                plan.outs += [Out(DAY_START, start, "away"), Out(end, DAY_END, "away")]
            elif kind == "absent":
                plan.outs.append(Out(DAY_START, DAY_END, payload))
            elif kind == "first":
                self._run(payload, day, first_only=True)

    def check(self, who: str, seed: int | Sequence[int] = 0, days: int = 400) -> None:
        """Plan a long run of days, to find a routine that fails on some.

        A branch that is rare (a week draw, a ``chance``) can pass one seed
        and fail another, so a file can be tried under several.

        Args:
            who: Where the routine is in the file, for the message.
            seed: The seed, or each of several to try.
            days: How many days to plan under each.

        Raises:
            ProfileError: With ``who`` and what went wrong.
        """
        start = date(2026, 1, 5)
        for each in [seed] if isinstance(seed, int) else seed:
            for n in range(days):
                day = start + timedelta(days=n)
                try:
                    plan = self(
                        day_context(each, day), random.Random(f"check:{n}"), each
                    )
                except ProfileError as err:
                    raise ProfileError(f"{who}: {err}") from None
                if self.resident and not DAY_START <= plan.wake < plan.bed <= DAY_END:
                    raise ProfileError(
                        f"{who}: on {day:%A %d %B %Y} they wake at {plan.wake:.2f} and "
                        f"sleep at {plan.bed:.2f} (hours): wake must be before bed, "
                        "between 4:00 and 28:00"
                    )


def parse_routine(
    spec: Any,
    where: str,
    *,
    rooms: frozenset[str],
    weeks: Mapping[str, WeekDraw],
    resident: bool,
) -> Routine:
    """Read a person's ``routine``.

    Args:
        spec: A list of blocks (or one block).
        where: Where it is in the file, for messages.
        rooms: The rooms a stay may be in.
        weeks: The profile's week draws.
        resident: Whether they live there.

    Raises:
        ProfileError: If it can't be used, with where.
    """
    blocks = [spec] if isinstance(spec, Mapping) else spec
    if not isinstance(blocks, list) or not blocks:
        raise ProfileError(f"{where}: a list of blocks")
    return Routine(
        blocks=tuple(
            _parse_block(block, f"{where}[{n}]", rooms, weeks)
            for n, block in enumerate(blocks)
        ),
        weeks=tuple(weeks.items()),
        resident=resident,
    )
