"""What is measured of a sensor, real or generated."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
import math
from statistics import median

HOUR = 3600.0
DAY = 24 * HOUR

#: States that say nothing about what is sensed.
LOST = frozenset({"unavailable", "unknown"})

#: Sensors that change this close together, in seconds, change together.
TOGETHER = 10.0

#: How long Home Assistant takes to settle after a start. States written
#: meanwhile are its own doing, not the sensors'.
SETTLES = 60.0

#: How far past what is usual still counts as usual: a share of it, and at
#: least so much of the unit. Home Assistant's own delays are a few milliseconds.
SLACK = 0.02
LEAST = {"%": 0.1, "s": 1.0}

#: Less known time than this says too little to measure.
ENOUGH = DAY


@dataclass(frozen=True, slots=True)
class Kind:
    """A kind of sensor, told by what any Home Assistant says of an entity.

    Attributes:
        label: What it is called.
        on: The state that counts as on, or ``None`` for a number.
    """

    label: str
    on: str | None = None


_ON_OFF = {
    "motion": "motion",
    "occupancy": "occupancy",
    "door": "door",
    "window": "window",
    "power": "power on/off",
}
_NUMBERS = {
    "temperature": "temperature",
    "humidity": "humidity",
    "illuminance": "illuminance",
    "carbon_dioxide": "CO2",
    "power": "power",
}
_DOMAINS = {
    "media_player": Kind("media player", "playing"),
    "device_tracker": Kind("device tracker", "home"),
    "lock": Kind("lock", "unlocked"),
    "cover": Kind("cover", "open"),
}

#: The domains any of them are in.
DOMAINS = ("binary_sensor", "sensor", *_DOMAINS)


def kind_of(entity_id: str, device_class: str | None) -> Kind | None:
    """The kind an entity is of, or ``None`` for one that isn't compared."""
    domain = entity_id.partition(".")[0]
    if domain == "binary_sensor" and device_class in _ON_OFF:
        return Kind(_ON_OFF[device_class], "on")
    if domain == "sensor" and device_class in _NUMBERS:
        return Kind(_NUMBERS[device_class])
    return _DOMAINS.get(domain)


@dataclass(frozen=True, slots=True)
class Measure:
    """Something measured of each sensor.

    Attributes:
        key: Its name in the saved figures.
        label: Its name in the table.
        unit: ``%``, ``s``, or nothing.
    """

    key: str
    label: str
    unit: str = ""


MEASURES = (
    Measure("changes_per_hour", "changes an hour"),
    Measure("on_share", "time on", "%"),
    Measure("on_median", "on for, median", "s"),
    Measure("on_p90", "on for, 90th percentile", "s"),
    Measure("together", "goes on beside another", "%"),
    Measure("step", "typical step"),
    Measure("daily_range", "range in a day"),
    Measure("daily_shift", "shift from day to day"),
    Measure("lost_share", "time unavailable", "%"),
    Measure("losses_per_day", "dropouts a day"),
)

#: A sensor's measures by key. One that can't be had isn't there.
type Measured = Mapping[str, float]


@dataclass(frozen=True, slots=True)
class Sensor:
    """What one sensor did.

    Attributes:
        kind: Its kind.
        states: Its states and when each began, in seconds, oldest first.
    """

    kind: Kind
    states: Sequence[tuple[float, str]]


@dataclass(frozen=True, slots=True)
class Home:
    """What a home's sensors did over a window.

    Attributes:
        sensors: Its sensors.
        start: When the window begins, in seconds.
        end: When it ends.
        outages: When Home Assistant was off, in order.
    """

    sensors: Sequence[Sensor]
    start: float
    end: float
    outages: Sequence[tuple[float, float]] = ()


@dataclass(frozen=True, slots=True)
class _Stretch:
    """A time in one state. ``whole`` if both its ends were seen."""

    start: float
    end: float
    state: str
    whole: bool


def quantile(values: Sequence[float], share: float) -> float:
    """The value that ``share`` of them are below, between two if need be."""
    ordered = sorted(values)
    place = share * (len(ordered) - 1)
    low = math.floor(place)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (place - low)


def _watched(home: Home) -> list[tuple[float, float]]:
    """When the home was being recorded, and had settled."""
    found: list[tuple[float, float]] = []
    moment = home.start
    for off, on in home.outages:
        if off > moment:
            found.append((moment, off))
        moment = max(moment, on + SETTLES)
    if home.end > moment:
        found.append((moment, home.end))
    return found


def _stretches(
    sensor: Sensor, watched: Sequence[tuple[float, float]]
) -> list[_Stretch]:
    """A sensor's states as stretches of time, cut where nobody watched."""
    found: list[_Stretch] = []
    times = [at for at, _ in sensor.states]
    for start, end in watched:
        first = bisect_right(times, start) - 1
        last = bisect_left(times, end)
        # The state it was in as this began, then each new one.
        inside: list[tuple[float, str]] = []
        for at, state in sensor.states[max(first, 0) : last]:
            if not inside or inside[-1][1] != state:
                inside.append((max(at, start), state))
        for index, (at, state) in enumerate(inside):
            until = inside[index + 1][0] if index + 1 < len(inside) else end
            whole = index > 0 and index + 1 < len(inside)
            found.append(_Stretch(at, until, state, whole))
    return found


def _on_off(sensor: Sensor, known: Sequence[_Stretch], time: float) -> dict[str, float]:
    on = [stretch for stretch in known if stretch.state == sensor.kind.on]
    lasted = [stretch.end - stretch.start for stretch in on if stretch.whole]
    found = {"on_share": 100 * sum(s.end - s.start for s in on) / time}
    if lasted:
        found |= {"on_median": median(lasted), "on_p90": quantile(lasted, 0.9)}
    return found


def _number(known: Sequence[_Stretch]) -> dict[str, float]:
    readings: list[tuple[float, float]] = []
    for stretch in known:
        try:
            value = float(stretch.state)
        except ValueError:
            continue
        if math.isfinite(value):
            readings.append((stretch.start, value))
    found: dict[str, float] = {}
    if len(readings) > 1:
        found["step"] = median(abs(b - a) for (_, a), (_, b) in pairwise(readings))
    days: dict[int, list[float]] = defaultdict(list)
    for at, value in readings:
        days[int(at // DAY)].append(value)
    if days:
        found["daily_range"] = median(
            quantile(day, 0.95) - quantile(day, 0.05) for day in days.values()
        )
    shifts = [
        abs(median(days[day + 1]) - median(days[day]))
        for day in days
        if day + 1 in days
    ]
    if shifts:
        found["daily_shift"] = median(shifts)
    return found


def measure(home: Home) -> list[tuple[Kind, Measured]]:
    """Measure every sensor of a home that was there long enough to.

    Returns:
        Each one's kind and measures, in no order that says which it was.
    """
    watched = _watched(home)
    whole = sum(end - start for start, end in watched)
    seen = [(sensor, _stretches(sensor, watched)) for sensor in home.sensors]
    # When each on/off sensor changed, to find what changes together.
    moves = sorted(
        (stretch.start, index)
        for index, (sensor, stretches) in enumerate(seen)
        if sensor.kind.on is not None
        for before, stretch in pairwise(stretches)
        if before.end == stretch.start
        and before.state not in LOST
        and stretch.state not in LOST
    )
    times = [at for at, _ in moves]

    def beside_another(at: float, index: int) -> bool:
        near = moves[
            bisect_left(times, at - TOGETHER) : bisect_right(times, at + TOGETHER)
        ]
        return any(other != index for _, other in near)

    found: list[tuple[Kind, Measured]] = []
    for index, (sensor, stretches) in enumerate(seen):
        known = [stretch for stretch in stretches if stretch.state not in LOST]
        time = sum(stretch.end - stretch.start for stretch in known)
        if time < ENOUGH:
            continue
        there = sum(stretch.end - stretch.start for stretch in stretches)
        changes = sum(
            before.end == after.start and before.state != after.state
            for before, after in pairwise(known)
        )
        measured = {
            "changes_per_hour": changes * HOUR / time,
            "lost_share": 100 * (there - time) / there,
            "losses_per_day": DAY
            * sum(
                after.state in LOST and before.state not in LOST
                for before, after in pairwise(stretches)
                if before.end == after.start
            )
            / whole,
        }
        if sensor.kind.on is None:
            measured |= _number(known)
        else:
            measured |= _on_off(sensor, known, time)
            starts = [s.start for s in known if s.state == sensor.kind.on and s.whole]
            if starts:
                measured["together"] = (
                    100 * sum(beside_another(at, index) for at in starts) / len(starts)
                )
        found.append((sensor.kind, measured))
    found.sort(key=_nameless)
    return found


def _nameless(item: tuple[Kind, Measured]) -> tuple[str, float]:
    return item[0].label, item[1]["changes_per_hour"]


@dataclass(frozen=True, slots=True)
class Finding:
    """One measure of one kind of sensor, there and in the generated homes.

    Attributes:
        kind: The kind.
        measure: The measure.
        real: The middle one of the recording's sensors.
        usual: The middle one of the generated sensors, and what 5% and 95%
            of them are below; ``None`` if no generated sensor has it.
    """

    kind: Kind
    measure: Measure
    real: float
    usual: tuple[float, float, float] | None

    @property
    def verdict(self) -> str:
        """Whether it is well ``above`` or ``below`` what is usual, or neither."""
        if self.usual is None:
            return ""
        _, low, high = self.usual
        least = LEAST.get(self.measure.unit, 0.0)
        if self.real > high + max(SLACK * abs(high), least):
            return "above"
        return "below" if self.real < low - max(SLACK * abs(low), least) else ""


def compare(
    real: Sequence[tuple[Kind, Measured]], generated: Sequence[tuple[Kind, Measured]]
) -> list[Finding]:
    """Set a recording's sensors beside the generated ones, kind by kind."""

    def values(
        of: Sequence[tuple[Kind, Measured]],
    ) -> Callable[[Kind, Measure], list[float]]:
        by_kind: dict[Kind, list[Measured]] = defaultdict(list)
        for kind, measured in of:
            by_kind[kind].append(measured)
        return lambda kind, wanted: [
            measured[wanted.key] for measured in by_kind[kind] if wanted.key in measured
        ]

    theirs, ours = values(real), values(generated)
    found: list[Finding] = []
    for kind in dict.fromkeys(kind for kind, _ in real):
        for wanted in MEASURES:
            if not (there := theirs(kind, wanted)):
                continue
            here = ours(kind, wanted)
            usual = (
                (median(here), quantile(here, 0.05), quantile(here, 0.95))
                if here
                else None
            )
            found.append(Finding(kind, wanted, median(there), usual))
    return found
