"""Score an instance's occupancy against the truth the harness drove it with.

The harness knows, to the second, when each area really was occupied: it
generated it. An integration only sees the sensors. So a lived-in instance
can be graded: how often each area's occupancy entity (one per area that is
``on`` while it thinks someone is there) agreed with the truth, how often
it cleared on someone still there, how long it held a room after they left,
and how long it took to notice someone arrive.

The truth is written as it is driven, to ``truth.jsonl`` in the instance:
by the backfill (the whole window it lives through) and by the live
simulation (each window it plans, in real time only, and minus any time it
was paused). The integration's side is read from the instance's recorder.
Only the time both cover is scored.

Run it with ``harness score --name <instance>``. Which entity is graded
comes from the installed integration's plugin, or ``--entity`` names it
with ``{area}`` for the area's slug (``binary_sensor.{area}_occupied``),
for any integration at all.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
import io
from itertools import pairwise
import json
import logging
import math
from pathlib import Path
import sqlite3
import statistics
from typing import Any

from .spans import Span, intersect, merge, subtract

#: Where an instance's truth is written.
TRUTH_FILE = "truth.jsonl"

#: An Occupancy Status off for less than this while someone is there is a
#: flicker, not a clear.
CLEAR_MIN_SECONDS = 60.0


def _repair_tail(path: Path) -> None:
    """Separate a complete last record or drop only an interrupted write."""
    with path.open("r+b") as handle:
        _ = handle.seek(-1, 2)
        if handle.read(1) == b"\n":
            return
        _ = handle.seek(0)
        tail = handle.read().rpartition(b"\n")[2]
        try:
            json.loads(tail)
        except json.JSONDecodeError, UnicodeDecodeError:
            logging.getLogger(__name__).warning(
                "Removing incomplete record from %s", path
            )
            _ = handle.truncate(handle.tell() - len(tail))
        else:
            _ = handle.write(b"\n")


class TruthLog:
    """Appends the truth to an instance's ``truth.jsonl`` as it is driven.

    Args:
        path: The truth file.
        reset: Start the file afresh (a new backfill) rather than append.
    """

    def __init__(self, path: Path, *, reset: bool = False) -> None:
        """Open the log."""
        self.path = path
        if reset and path.exists():
            path.unlink()
        elif path.exists() and path.stat().st_size:
            _repair_tail(path)

    def _write(self, record: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")

    def window(self, start: datetime, end: datetime) -> None:
        """Record that the truth covers ``[start, end)``."""
        self._write({"window": [start.isoformat(), end.isoformat()]})

    def gap(self, start: datetime, end: datetime) -> None:
        """Record that ``[start, end)`` was not driven (paused)."""
        self._write({"gap": [start.isoformat(), end.isoformat()]})

    def __call__(self, area: str, start: datetime, end: datetime) -> None:
        """Record that ``area`` was occupied over ``[start, end)``."""
        self._write({"area": area, "span": [start.isoformat(), end.isoformat()]})

    def activity(self, area: str, kind: str, start: datetime, end: datetime) -> None:
        """Record that someone in ``area`` was doing ``kind`` over ``[start, end)``.

        Written nested, with no top-level ``area`` or ``span``, so a reader
        that predates activities can't take it for occupancy.
        """
        self._write(
            {
                "activity": {
                    "kind": kind,
                    "area": area,
                    "span": [start.isoformat(), end.isoformat()],
                }
            }
        )

    def person(self, who: str, stay: Stay) -> None:
        """Record where ``who`` (a person's or a pet's id) was for a stay.

        Nested like an activity, for the same reason: an older reader skips it.
        """
        self._write(
            {
                "person": {
                    "id": who,
                    "kind": stay.kind,
                    "place": stay.place,
                    "asleep": stay.asleep,
                    "activity": stay.activity,
                    "span": [stay.start.isoformat(), stay.end.isoformat()],
                }
            }
        )


#: Who a stay in the truth is of. A pet is never occupancy.
RESIDENT, VISITOR, PET = "resident", "visitor", "pet"


@dataclass(frozen=True, slots=True)
class Stay:
    """A stretch of one person's (or pet's) time in one place.

    Attributes:
        start: Start, aware UTC.
        end: End, aware UTC.
        kind: ``RESIDENT``, ``VISITOR`` or ``PET``.
        place: The id of a room of the profile, ``"out"``, or
            ``"elsewhere"``: at home, but in none of them.
        asleep: Whether they were asleep.
        activity: What they were doing, in the routine's own words; often
            nothing in particular (``""``).
    """

    start: datetime
    end: datetime
    kind: str
    place: str
    asleep: bool = False
    activity: str = ""


def _without(stays: Sequence[Stay], hole: Span) -> list[Stay]:
    """``stays``, in order, with a stretch of time taken out of them."""
    kept: list[Stay] = []
    for stay in stays:
        if stay.end <= hole[0] or stay.start >= hole[1]:
            kept.append(stay)
            continue
        if stay.start < hole[0]:
            kept.append(replace(stay, end=hole[0]))
        if stay.end > hole[1]:
            kept.append(replace(stay, start=hole[1]))
    return kept


@dataclass(slots=True)
class Truth:
    """What the harness drove: the covered time, and each area's occupancy.

    Attributes:
        covered: The time the truth covers.
        occupied: Each area's occupied spans, by area name.
        activities: When someone was doing an activity in an area, keyed
            ``(area name, kind)``, e.g. ``("Study", "work")``: the stays a
            partial-coverage sensor (a PC in use) is tied to. Empty for
            profiles without one.
        people: Each person's and pet's stays by their id, in order and never
            overlapping. Empty for a house without a household, and missing
            for time a scenario played: a script says which rooms are
            occupied, not by whom.
    """

    covered: list[Span]
    occupied: dict[str, list[Span]]
    activities: dict[tuple[str, str], list[Span]] = field(default_factory=dict)
    people: dict[str, list[Stay]] = field(default_factory=dict)


def _seconds(spans: Iterable[Span]) -> float:
    return sum((b - a).total_seconds() for a, b in spans)


def read_truth(path: Path) -> Truth:
    """Read an instance's truth file.

    Raises:
        FileNotFoundError: If the instance has none (built with
            ``--seed-db``, or never lived through backfill or simulation).
    """
    # In order: a window adds what it covers, a gap takes away what came
    # before it (a stopped simulation's undriven tail), and a later window
    # (the next run) adds time back.
    covered: list[Span] = []
    occupied: dict[str, list[Span]] = {}
    activities: dict[tuple[str, str], list[Span]] = {}
    people: dict[str, list[Stay]] = {}
    # Only LF delimits records. A bare CR must not look like an unfinished tail.
    for line in io.BytesIO(path.read_bytes()):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError, UnicodeDecodeError:
            if line.endswith(b"\n"):
                raise
            logging.getLogger(__name__).warning(
                "Ignoring incomplete record in %s", path
            )
            break
        if "window" in record:
            a, b = record["window"]
            covered = merge(
                [*covered, (datetime.fromisoformat(a), datetime.fromisoformat(b))]
            )
        elif "gap" in record:
            a, b = record["gap"]
            hole = [(datetime.fromisoformat(a), datetime.fromisoformat(b))]
            covered = subtract(covered, hole)
            # The plan's spans for the hole weren't driven either, so a
            # later window over the same time mustn't bring them back.
            occupied = {
                area: subtract(merge(spans), hole) for area, spans in occupied.items()
            }
            activities = {
                key: subtract(merge(spans), hole) for key, spans in activities.items()
            }
            people = {who: _without(stays, hole[0]) for who, stays in people.items()}
        elif "person" in record:
            detail = record["person"]
            a, b = (datetime.fromisoformat(moment) for moment in detail["span"])
            stay = Stay(
                a,
                b,
                detail["kind"],
                detail["place"],
                asleep=detail["asleep"],
                activity=detail["activity"],
            )
            stays = people.setdefault(detail["id"], [])
            if stays and a < stays[-1].end:
                # Planned again (the run before was killed): the later plan
                # is the one that was driven.
                stays[:] = sorted(
                    [*_without(stays, (a, b)), stay], key=lambda item: item.start
                )
            else:
                stays.append(stay)
        elif "activity" in record:
            detail = record["activity"]
            a, b = detail["span"]
            activities.setdefault((detail["area"], detail["kind"]), []).append(
                (datetime.fromisoformat(a), datetime.fromisoformat(b))
            )
        elif "area" in record and "span" in record:
            a, b = record["span"]
            occupied.setdefault(record["area"], []).append(
                (datetime.fromisoformat(a), datetime.fromisoformat(b))
            )
        # Anything else is a record type from a newer harness: not ours to
        # read, and not occupancy.
    return Truth(
        covered=covered,
        occupied={area: merge(spans) for area, spans in occupied.items()},
        activities={key: merge(spans) for key, spans in activities.items()},
        people=people,
    )


def read_changes(
    recorder: Path, entity_ids: Iterable[str], *, stopped: Iterable[datetime] = ()
) -> dict[str, list[tuple[datetime, str]]]:
    """Each entity's state changes from the recorder, oldest first.

    Home Assistant doesn't record that it stopped, so an entity's last state
    would seem to last until it was back. With the moments it had ``stopped``,
    every entity is ``unavailable`` from then on instead.
    """
    wanted = list(entity_ids)
    connection = sqlite3.connect(f"file:{recorder}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            f"""
            SELECT m.entity_id, s.state, s.last_updated_ts
            FROM states s JOIN states_meta m ON s.metadata_id = m.metadata_id
            WHERE m.entity_id IN ({",".join("?" * len(wanted))})
            ORDER BY m.entity_id, s.last_updated_ts
            """,  # noqa: S608 -- placeholders only
            wanted,
        ).fetchall()
    finally:
        connection.close()
    by_entity: dict[str, list[tuple[datetime, str]]] = {}
    for entity_id, state, stamp in rows:
        by_entity.setdefault(entity_id, []).append(
            (datetime.fromtimestamp(stamp, UTC), state)
        )
    for changes in by_entity.values():
        first = changes[0][0]
        changes += [(at, "unavailable") for at in stopped if at > first]
        changes.sort(key=lambda change: change[0])
    return by_entity


def read_states(
    recorder: Path, entity_ids: Iterable[str], *, stopped: Iterable[datetime] = ()
) -> dict[str, tuple[list[Span], list[Span]]]:
    """Each entity's ``on`` and known (not unavailable) stretches from the recorder.

    Returns:
        entity_id -> ``(on, known)``.
    """
    now = datetime.now(UTC)
    result: dict[str, tuple[list[Span], list[Span]]] = {}
    for entity_id, changes in read_changes(
        recorder, entity_ids, stopped=stopped
    ).items():
        on: list[Span] = []
        known: list[Span] = []
        for (at, state), following in zip(
            changes, [*changes[1:], (now, "")], strict=True
        ):
            until = following[0]
            if state not in ("unavailable", "unknown"):
                known.append((at, until))
            if state == "on":
                on.append((at, until))
        result[entity_id] = (merge(on), merge(known))
    return result


@dataclass(frozen=True, slots=True)
class Tally:
    """What an area's scores are worked out from, to add areas up exactly.

    Attributes:
        occupied: Seconds it was really occupied.
        said: Seconds it said occupied.
        both: Seconds both at once.
        changes: Times it went on or off.
        clear_lags: Every clear lag timed, in seconds.
        detect_lags: Every detection lag timed, in seconds.
    """

    occupied: float
    said: float
    both: float
    changes: int
    clear_lags: tuple[float, ...]
    detect_lags: tuple[float, ...]


@dataclass(slots=True)
class AreaScore:
    """How an area's occupancy entity did against the truth.

    Attributes:
        area: The area's name.
        hours: Hours scored.
        occupied_hours: Hours it was really occupied.
        accuracy: Share of the time it agreed with the truth; ``None`` with
            no time scored.
        recall: Share of the occupied time it said occupied; ``None`` when
            the area was never occupied.
        precision: Share of the time it said occupied that someone was;
            ``None`` when it never said occupied.
        false_clears: Times it cleared for a minute or more on someone
            still there.
        false_clears_per_day: The same, per day scored.
        phantom_hours: Hours it said occupied with nobody there, more than
            ten minutes after the last person left (the rest is clear lag).
        clear_lag_median: Median seconds it stayed on after someone left.
        clear_lag_p90: 90th percentile of the same.
        detect_lag_median: Median seconds to come on after someone arrived
            to an empty room.
        detect_lag_p90: 90th percentile of the same.
        missed_minutes: Minutes it didn't say occupied with someone there.
        false_minutes: Minutes it said occupied with nobody there, clear lag
            included (``phantom_hours`` leaves the first ten minutes out).
        changes_per_day: Times it went on or off, per day scored.
        tally: What these came from; not part of the JSON.
    """

    area: str
    hours: float
    occupied_hours: float
    accuracy: float | None
    recall: float | None
    precision: float | None
    false_clears: int
    false_clears_per_day: float
    phantom_hours: float
    clear_lag_median: float | None
    clear_lag_p90: float | None
    detect_lag_median: float | None
    detect_lag_p90: float | None
    missed_minutes: float
    false_minutes: float
    changes_per_day: float
    tally: Tally = field(repr=False)

    def to_json(self) -> dict[str, Any]:
        """The scores alone, as printed and saved."""
        found = asdict(self)
        del found["tally"]
        return found


def quantile(values: Sequence[float], q: float) -> float | None:
    """The nearest-rank quantile: the smallest value with ``q`` at or below it."""
    if not values:
        return None
    ranked = sorted(values)
    return ranked[min(len(ranked) - 1, max(0, math.ceil(q * len(ranked)) - 1))]


def _median(values: Sequence[float]) -> float | None:
    """The median, ``None`` of nothing."""
    return statistics.median(values) if values else None


def _clear_lag(
    moment: datetime,
    status: Sequence[Span],
    scored: Sequence[Span],
    limit: timedelta,
) -> float | None:
    """Seconds the status stayed on after ``moment``, when it was on then.

    ``None`` if it was already off (it cleared before they left, which is a
    false clear, not a lag), stayed on past ``limit``, or was still on when
    the scored time broke off: nobody saw it clear.
    """
    for a, b in status:
        if a < moment <= b:
            if not any(s_a <= b < s_b for s_a, s_b in scored):
                return None
            lag = (b - moment).total_seconds()
            return lag if b - moment <= limit else None
    return None


def _detect_lag(
    arrival: datetime,
    leaves: datetime,
    status: Sequence[Span],
    limit: timedelta,
) -> float | None:
    """Seconds from an arrival until the status came on, for a room it was off in.

    ``None`` if it was already on before they arrived (nothing to detect),
    came on only after they had left (it never noticed this visit), or took
    longer than ``limit``. Coming on at the very moment is a lag of zero.
    """
    if any(a < arrival < b for a, b in status):
        return None
    for a, _ in status:
        if a >= arrival:
            if a >= leaves or a - arrival > limit:
                return None
            return (a - arrival).total_seconds()
    return None


def score_area(
    area: str,
    truth: Sequence[Span],
    status: Sequence[Span],
    scored: Sequence[Span],
    *,
    min_visit_seconds: float = 0.0,
) -> AreaScore:
    """Grade one area over the scored time.

    Args:
        area: The area's name.
        truth: When it was really occupied.
        status: When its occupancy entity was on.
        scored: The time to grade (covered by both sides).
        min_visit_seconds: Visits shorter than this (a walk through) are
            left out: their time is neither credited nor penalised, and
            they time no lag. What follows them is still scored, with the
            usual grace for clearing.
    """
    merged = merge(truth)
    brief = [(a, b) for a, b in merged if (b - a).total_seconds() < min_visit_seconds]
    scored = subtract(scored, brief)
    lag_zone = merge((b, b + timedelta(minutes=10)) for _, b in merged)
    truth = intersect(merged, scored)
    status = intersect(merge(status), scored)
    total = _seconds(scored)
    occupied = _seconds(truth)
    said = _seconds(status)
    both = _seconds(intersect(truth, status))
    agree = both + (total - occupied - said + both)

    empty = subtract(scored, truth)
    status_off = subtract(scored, status)
    # Off while someone is there, having been on: a stretch that starts
    # with the visit is the status being slow to notice (detection lag). So is
    # one that starts with the scored time, unless the status was on when that
    # last broke off (Home Assistant stopped) in the same visit: it forgot.
    arrivals = {a for a, _ in truth}
    on_until = {b for _, b in status}
    for (_, broke_off), (resumed, _) in pairwise(truth):
        if broke_off in on_until and any(
            a < broke_off and resumed < b for a, b in merged
        ):
            arrivals.discard(resumed)
    clears = [
        (a, b)
        for a, b in intersect(truth, status_off)
        if a not in arrivals and (b - a).total_seconds() >= CLEAR_MIN_SECONDS
    ]
    phantom = subtract(intersect(status, empty), lag_zone)

    limit = timedelta(hours=2)
    clear_lags: list[float] = []
    for index, (_, b) in enumerate(truth):
        if not any(s_a <= b < s_b for s_a, s_b in scored):
            continue
        lag = _clear_lag(b, status, scored, limit)
        back = truth[index + 1][0] if index + 1 < len(truth) else None
        # Someone back before it cleared: there was no clear to time.
        if lag is not None and (back is None or b + timedelta(seconds=lag) < back):
            clear_lags.append(lag)
    detect_lags = [
        lag
        for a, b in truth
        if any(s_a < a < s_b for s_a, s_b in scored)
        and (lag := _detect_lag(a, b, status, limit)) is not None
    ]

    # Where the scored time begins or ends the status didn't change: it was
    # only first or last seen there.
    changes = sum(
        any(s_a < moment < s_b for s_a, s_b in scored)
        for span in status
        for moment in span
    )
    days = total / 86400 if total else 0.0
    return AreaScore(
        area=area,
        hours=round(total / 3600, 2),
        occupied_hours=round(occupied / 3600, 2),
        accuracy=round(agree / total, 4) if total else None,
        recall=round(both / occupied, 4) if occupied else None,
        precision=round(both / said, 4) if said else None,
        false_clears=len(clears),
        false_clears_per_day=round(len(clears) / days, 2) if days else 0.0,
        phantom_hours=round(_seconds(phantom) / 3600, 2),
        clear_lag_median=_median(clear_lags),
        clear_lag_p90=quantile(clear_lags, 0.9),
        detect_lag_median=_median(detect_lags),
        detect_lag_p90=quantile(detect_lags, 0.9),
        missed_minutes=round((occupied - both) / 60, 1),
        false_minutes=round((said - both) / 60, 1),
        changes_per_day=round(changes / days, 2) if days else 0.0,
        tally=Tally(
            occupied, said, both, changes, tuple(clear_lags), tuple(detect_lags)
        ),
    )


def entity_template(template: str) -> Callable[[str], str]:
    """An area slug to entity id mapping from ``--entity``.

    Args:
        template: An entity id with ``{area}`` where the slug goes.

    Returns:
        The mapping.

    Raises:
        ValueError: If the template has no ``{area}``, or isn't an entity id.
    """
    if "{area}" not in template or "." not in template:
        raise ValueError(
            f"{template!r} needs {{area}} where the area's slug goes, e.g. "
            "binary_sensor.{area}_occupied"
        )
    return lambda slug: template.replace("{area}", slug)


def _so_far(truth: Truth) -> Truth:
    """``truth`` without what hasn't happened yet.

    A running simulation writes its plan ahead of the clock, and only takes
    back what it didn't drive when it stops.
    """
    ahead = [(datetime.now(UTC), datetime.max.replace(tzinfo=UTC))]
    return replace(truth, covered=subtract(truth.covered, ahead))


def load_truth(config_dir: Path) -> Truth:
    """An instance's truth, without what hasn't happened yet.

    Raises:
        FileNotFoundError: If it has no truth file.
    """
    return _so_far(read_truth(config_dir / TRUTH_FILE))


def missing_history(config_dir: Path) -> timedelta | None:
    """How much of the truth's end the recorder holds nothing for, if any.

    The mock sensors and the household's helpers change every few minutes,
    so a recorder whose newest row is well before the truth ends lost its
    last writes (a Home Assistant stop that timed out with rows still
    queued). Scoring would then hold each occupancy entity at its last
    state for the lost stretch.

    Returns:
        The lost stretch when it is over an hour, else ``None``.
    """
    truth = _so_far(read_truth(config_dir / TRUTH_FILE))
    recorder = config_dir / "home-assistant_v2.db"
    if not truth.covered or not recorder.is_file():
        return None
    connection = sqlite3.connect(f"file:{recorder}?mode=ro", uri=True)
    try:
        (newest,) = connection.execute(
            "SELECT MAX(last_updated_ts) FROM states"
        ).fetchone()
    finally:
        connection.close()
    if newest is None:
        return None
    lost = truth.covered[-1][1] - datetime.fromtimestamp(newest, UTC)
    return lost if lost > timedelta(hours=1) else None


def score_instance(
    config_dir: Path,
    areas: Sequence[tuple[str, str]],
    entity_for: Callable[[str], str],
    *,
    since: datetime | None = None,
    last_hours: float | None = None,
    min_visit_seconds: float = 0.0,
    missing: list[str] | None = None,
    stopped: Sequence[datetime] = (),
) -> list[AreaScore]:
    """Grade every area of an instance.

    Args:
        config_dir: The instance directory.
        areas: ``(slug, name)`` per area.
        entity_for: The occupancy entity of an area, by slug.
        since: Score only from here on.
        last_hours: Score only the last this-many hours of the truth (from
            where it ends, not from now: a ``--until`` build ended earlier).
        min_visit_seconds: Leave out visits shorter than this.
        missing: When given, an area whose entity has no history in the
            recorder (a mistyped ``--entity``) is left out and its entity
            id added here; otherwise it would score as all zeros.
        stopped: When Home Assistant had stopped, if it did. The time until
            it says something again isn't scored.

    Raises:
        FileNotFoundError: If it has no truth file or no recorder.
    """
    truth = _so_far(read_truth(config_dir / TRUTH_FILE))
    if last_hours and truth.covered:
        since = truth.covered[-1][1] - timedelta(hours=last_hours)
    recorder = config_dir / "home-assistant_v2.db"
    if not recorder.is_file():
        raise FileNotFoundError(recorder)
    states = read_states(
        recorder, [entity_for(slug) for slug, _ in areas], stopped=stopped
    )
    scores: list[AreaScore] = []
    for slug, name in areas:
        if missing is not None and entity_for(slug) not in states:
            missing.append(entity_for(slug))
            continue
        on, known = states.get(entity_for(slug), ([], []))
        scored = intersect(truth.covered, known)
        if since is not None:
            scored = intersect(scored, [(since, datetime.max.replace(tzinfo=UTC))])
        scores.append(
            score_area(
                name,
                truth.occupied.get(name, []),
                on,
                scored,
                min_visit_seconds=min_visit_seconds,
            )
        )
    return scores


def house_totals(scores: Sequence[AreaScore]) -> dict[str, float | None]:
    """The house as a whole, by ``AreaScore`` field.

    Accuracy is weighted by the hours scored. Recall and precision are of all
    the areas' time together, and the lags of every visit in the house, so a
    busy room counts for more than one nobody uses. The rest adds up. Empty
    with no time scored.
    """
    hours = sum(s.hours for s in scores)
    if not hours:
        return {}
    days = max(s.hours for s in scores) / 24
    tallies = [s.tally for s in scores]
    occupied = sum(t.occupied for t in tallies)
    said = sum(t.said for t in tallies)
    both = sum(t.both for t in tallies)
    clear_lags = [lag for t in tallies for lag in t.clear_lags]
    detect_lags = [lag for t in tallies for lag in t.detect_lags]
    return {
        "accuracy": sum((s.accuracy or 0.0) * s.hours for s in scores) / hours,
        "recall": both / occupied if occupied else None,
        "precision": both / said if said else None,
        "false_clears_per_day": sum(s.false_clears for s in scores) / days,
        "phantom_hours": sum(s.phantom_hours for s in scores),
        "clear_lag_median": _median(clear_lags),
        "clear_lag_p90": quantile(clear_lags, 0.9),
        "detect_lag_median": _median(detect_lags),
        "detect_lag_p90": quantile(detect_lags, 0.9),
        "missed_minutes": (occupied - both) / 60,
        "false_minutes": (said - both) / 60,
        "changes_per_day": sum(t.changes for t in tallies) / days,
    }


def format_scores(scores: Sequence[AreaScore]) -> str:
    """A table of scores, one row per area and a total."""

    def seconds(value: float | None) -> str:
        if value is None:
            return "-"
        return f"{value / 60:.1f}m" if value >= 60 else f"{value:.0f}s"

    def share(value: float | None, width: int) -> str:
        del width
        return "-" if value is None else f"{value:.1%}"

    header = (
        f"{'area':<16}{'hours':>7}{'occ h':>7}{'acc':>7}{'recall':>8}{'prec':>7}"
        f"{'clears/d':>9}{'phantom h':>10}{'clear lag':>10}{'p90':>8}{'detect':>8}"
    )
    lines = [header, "-" * len(header)]
    lines.extend(
        f"{s.area:<16}{s.hours:>7.1f}{s.occupied_hours:>7.1f}{share(s.accuracy, 7):>7}"
        f"{share(s.recall, 8):>8}{share(s.precision, 7):>7}{s.false_clears_per_day:>9.2f}"
        f"{s.phantom_hours:>10.2f}{seconds(s.clear_lag_median):>10}"
        f"{seconds(s.clear_lag_p90):>8}{seconds(s.detect_lag_median):>8}"
        for s in scores
    )
    if house := house_totals(scores):
        lines.append("-" * len(header))
        lines.append(
            f"{'all areas':<16}{'':>7}{'':>7}{share(house['accuracy'], 7):>7}"
            f"{share(house['recall'], 8):>8}{share(house['precision'], 7):>7}"
            f"{house['false_clears_per_day']:>9.2f}{house['phantom_hours']:>10.2f}"
            f"{seconds(house['clear_lag_median']):>10}"
            f"{seconds(house['clear_lag_p90']):>8}"
            f"{seconds(house['detect_lag_median']):>8}"
        )
    return "\n".join(lines)


def scores_json(scores: Sequence[AreaScore]) -> str:
    """The scores as JSON, for comparing runs."""
    return json.dumps([s.to_json() for s in scores], indent=2)
