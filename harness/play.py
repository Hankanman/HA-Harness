"""Play a scenario against a running instance, in real time.

The script's events move the same input helpers the live simulation does, at
the moments it says, while the integration runs on Home Assistant's own clock.
Afterwards the recorder holds what the integration made of it.

Anything that would make the result about something else stops the run: a
helper that can't be moved, or a sensor that doesn't then show what the script
says it shows.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
import time
from typing import Any

from . import score
from .client import ApiError, Client
from .mock_config import (
    ROOM_AWAY,
    ROOM_UNKNOWN,
    VACATION_KNOB,
    knob_entity,
    online_knob,
    person_knob,
    person_sensor,
    phone_knob,
    room_knob,
    sleep_knob,
)
from .profiles import (
    CHANNELS,
    FAULT_DROPOUTS,
    FAULT_OFFLINE,
    FAULT_UNAVAILABLE_WHEN_OFF,
    MODEL_BUTTON,
    Profile,
)
from .scenario import (
    UNAVAILABLE,
    UNKNOWN,
    Event,
    PersonEvent,
    Restart,
    RoomScript,
    Scenario,
    clock_text,
)
from .score import TRUTH_FILE, AreaScore, TruthLog
from .timeline import SLEEP_CONFIDENCE

#: How long every room must stay clear before the script starts, so one that
#: only blinks off while the integration starts isn't taken for settled.
QUIET_SECONDS = 10.0

#: Seconds between looks at the rooms while they settle.
SETTLE_CHECK_SECONDS = 2.0


class PlayError(RuntimeError):
    """A scenario that couldn't be played as written."""


@dataclass(frozen=True, slots=True)
class Played:
    """When a script really ran.

    Attributes:
        start: The moment its times count from.
        end: When it ended.
        latest: Seconds the most delayed event landed after its time, apart
            from any wait for Home Assistant to be back.
        stopped: When Home Assistant had stopped, each time it did.
        held_up: Seconds the longest wait for Home Assistant to be back held
            up an event, or outlasted the script.
    """

    start: datetime
    end: datetime
    latest: float
    stopped: tuple[datetime, ...] = ()
    held_up: float = 0.0


@dataclass(frozen=True, slots=True)
class Power:
    """How to stop Home Assistant and start it again.

    Attributes:
        stop: Stop it, and wait until it has.
        start: Start it with these helper states, and wait until it is ready.
    """

    stop: Callable[[], None]
    start: Callable[[dict[str, str]], None]


@dataclass(frozen=True, slots=True)
class RoomResult:
    """What an integration made of one room's script.

    Attributes:
        script: The room, and what happened there.
        entity: Its occupancy entity.
        before: That entity's state as the script began.
        changes: Its states from then on, by seconds into the script.
        score: Its grade over the script.
        peak: The highest value of the entity the script asked about, and
            when it was first reached; ``None`` if it had no number.
    """

    script: RoomScript
    entity: str
    before: str | None
    changes: tuple[tuple[float, str], ...]
    score: AreaScore
    peak: tuple[float, float] | None


def _same(found: str | None, wanted: str) -> bool:
    """Whether two states are the same, as numbers if they are numbers."""
    try:
        return found is not None and abs(float(found) - float(wanted)) < 1e-6
    except ValueError:
        return found == wanted


def still_house(profile: Profile) -> dict[str, str]:
    """The helpers' states in a house where nothing is going on.

    Every sensor idle, and everyone at home, awake, with their phone in no
    known room. Numeric sensors are left at what they read.
    """
    wanted: dict[str, str] = {}
    for area in profile.areas:
        for channel, count in area.channels.items():
            spec = CHANNELS[channel]
            for index in range(1, count + 1):
                fault = area.fault(channel, index)
                if fault == FAULT_OFFLINE:
                    continue
                if fault == FAULT_DROPOUTS:
                    online = online_knob(area, channel, index)
                    wanted[f"input_boolean.{online}"] = "on"
                if not spec.is_numeric and spec.model != MODEL_BUTTON:
                    wanted[knob_entity(area, channel, index)] = spec.idle_state
    if profile.household is not None:
        wanted[VACATION_KNOB] = "off"
        for person in profile.household.people:
            wanted[person_knob(person)] = "on"
            if person.phone:
                wanted[phone_knob(person)] = "on"
                wanted[room_knob(person)] = ROOM_UNKNOWN
            if person.sleep_sensor == SLEEP_CONFIDENCE:
                wanted[sleep_knob(person)] = "0"
            elif person.sleep_sensor is not None:
                wanted[sleep_knob(person)] = "off"
    return wanted


def settle(
    client: Client,
    scenario: Scenario,
    entity_for: Callable[[str], str],
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> list[str]:
    """Still the house, and wait for the integration to call its rooms clear.

    Returns:
        The occupancy entities still not off when the wait ran out.

    Raises:
        PlayError: If a room's occupancy or ``peak`` entity doesn't exist.
        ApiError: If a helper can't be moved.
    """
    states = {state["entity_id"]: state["state"] for state in client.states()}
    for room in scenario.rooms:
        if (entity := entity_for(room.area.slug)) not in states:
            raise PlayError(
                f"{entity} doesn't exist, so {room.area.name} can't be scored; "
                "name the occupancy entity with --entity"
            )
        if room.peak and room.peak not in states:
            raise PlayError(f"{room.peak} doesn't exist (rooms.{room.area.slug}.peak)")
    for knob, state in still_house(scenario.profile).items():
        if not _same(states.get(knob), state):
            _ = client.set_state(knob, state)

    # An integration need not cover every room of the house.
    rooms = [
        entity
        for area in scenario.profile.areas
        if (entity := entity_for(area.slug)) in states
    ]
    began = clock()
    quiet_since: float | None = None
    while True:
        states = {state["entity_id"]: state["state"] for state in client.states()}
        busy = [entity for entity in rooms if states.get(entity) != "off"]
        now = clock()
        if busy:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = now
        if quiet_since is not None and now - quiet_since >= QUIET_SECONDS:
            return []
        if now - began >= scenario.settle:
            return busy
        sleep(SETTLE_CHECK_SECONDS)


class _Sensors:
    """The script's sensors, moved and checked one event at a time."""

    def __init__(self, client: Client, scenario: Scenario) -> None:
        self._client: Client = client
        #: What each numeric sensor's helper read before the script.
        self._before: dict[str, str] = {}
        #: Sensors showing a state that isn't their helper's.
        self._overridden: set[str] = set()
        for room in scenario.rooms:
            for event in room.events:
                if CHANNELS[event.channel].is_numeric:
                    knob = knob_entity(room.area, event.channel, event.index)
                    self._before[knob] = self._read(knob)["state"]

    def _read(self, entity: str) -> dict[str, str]:
        state = self._client.state(entity)
        if state is None:
            raise PlayError(f"{entity} doesn't exist in the instance")
        return state

    def knob_move(self, room: RoomScript, event: Event) -> dict[str, str]:
        """The helper an event moves, for one that happens while nobody looks.

        Nothing if it only shows the sensor as unavailable or unknown, which
        is written over its state and never reaches the helper.
        """
        if event.state in (UNAVAILABLE, UNKNOWN):
            return {}
        knob = knob_entity(room.area, event.channel, event.index)
        state = event.state or self._before.get(knob)
        return {} if state is None else {knob: state}

    def apply(self, room: RoomScript, event: Event) -> None:
        """Make one event happen, and check that it did."""
        knob = knob_entity(room.area, event.channel, event.index)
        if event.state in (UNAVAILABLE, UNKNOWN):
            # Few mock sensors have a switch for this, so their state is
            # written over. The helper keeps its own.
            shown = self._read(event.entity)
            _ = self._client.post(
                f"/api/states/{event.entity}",
                {"state": event.state, "attributes": shown["attributes"]},
            )
            self._overridden.add(event.entity)
            wanted = event.state
        else:
            wanted = event.state or self._before.get(knob)
            if wanted is not None:
                _ = self._client.set_state(knob, wanted)
            if event.entity in self._overridden:
                # A helper already in that state doesn't change, so its sensor
                # has to be told to show it again.
                _ = self._client.call_service(
                    "homeassistant", "update_entity", {"entity_id": event.entity}
                )
                self._overridden.discard(event.entity)
            if CHANNELS[event.channel].model == MODEL_BUTTON:
                return  # its state is when it was last pressed
            fault = room.area.fault(event.channel, event.index)
            if (
                fault == FAULT_UNAVAILABLE_WHEN_OFF
                and wanted == CHANNELS[event.channel].idle_state
            ):
                wanted = UNAVAILABLE
        found = self._read(event.entity)["state"]
        if wanted is not None and not _same(found, wanted):
            raise PlayError(f"{event.entity} shows {found!r}, not {wanted!r}")


def _person_moves(event: PersonEvent) -> dict[str, str]:
    """The helpers someone leaving or coming back moves, in order."""
    person, home = event.person, event.home
    moves = [(person_knob(person), "on" if home else "off")]
    if person.phone:
        moves += [
            (phone_knob(person), "on" if home else "off"),
            (room_knob(person), ROOM_UNKNOWN if home else ROOM_AWAY),
        ]
    # As the live simulation has it, the phone goes first as they leave.
    return dict(moves if home else reversed(moves))


def _move_person(client: Client, event: PersonEvent) -> None:
    """Take someone out of the house, or back in, their phone with them."""
    person, home = event.person, event.home
    for knob, state in _person_moves(event).items():
        _ = client.set_state(knob, state)
    sensor = person_sensor(person)
    found = (client.state(sensor) or {}).get("state")
    if found != ("on" if home else "off"):
        raise PlayError(f"{sensor} shows {found!r}, though {event.text()}")


@dataclass(frozen=True, slots=True)
class _Moment:
    """Something the script has happen.

    Attributes:
        at: When, in seconds from the start.
        text: What, in words.
        happen: Makes it happen.
        moves: The helpers it moves, to have it happen while Home Assistant
            is down.
        restart: The restart it is, if it is one.
    """

    at: float
    text: str
    happen: Callable[[], None] = lambda: None
    moves: Callable[[], dict[str, str]] = dict
    restart: Restart | None = None


def _moments(client: Client, scenario: Scenario) -> list[_Moment]:
    """Everything in the script, in order. A restart comes first at its moment."""
    sensors = _Sensors(client, scenario)
    moments = [
        _Moment(restart.at, restart.text(), restart=restart)
        for restart in scenario.restarts
    ]
    moments += [
        _Moment(
            event.at,
            event.text(),
            partial(_move_person, client, event),
            partial(_person_moves, event),
        )
        for event in scenario.people
    ]
    moments += [
        _Moment(
            event.at,
            f"{event.entity} -> {event.state or 'as it was before'}",
            partial(sensors.apply, room, event),
            partial(sensors.knob_move, room, event),
        )
        for room in scenario.rooms
        for event in room.events
    ]
    return sorted(moments, key=lambda moment: moment.at)


def _helper_states(client: Client) -> dict[str, str]:
    """What every helper is set to. A button's state is only its last press."""
    return {
        state["entity_id"]: state["state"]
        for state in client.states()
        if state["entity_id"].startswith(
            ("input_boolean.", "input_number.", "input_select.")
        )
        and state["state"] not in (UNAVAILABLE, UNKNOWN)
    }


def play(
    client: Client,
    scenario: Scenario,
    *,
    power: Power | None = None,
    log: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Played:
    """Play the script from its first second to its last.

    Raises:
        PlayError: If an event didn't happen, saying which.
    """
    if scenario.restarts and power is None:
        raise PlayError("the script restarts Home Assistant, which can't be done here")
    moments = _moments(client, scenario)
    start, began = datetime.now(UTC), clock()

    def wait_until(at: float) -> None:
        if (left := at - (clock() - began)) > 0:
            sleep(left)

    latest = held_up = 0.0
    back = 0.0
    stopped: list[datetime] = []

    def restart(until: float, meanwhile: list[_Moment]) -> None:
        """Stop, let what happens in the meantime happen unseen, and start."""
        nonlocal back
        assert power is not None
        helpers = _helper_states(client)
        power.stop()
        stopped.append(datetime.now(UTC))
        for moment in meanwhile:
            helpers |= moment.moves()
            log(f"  {clock_text(moment.at):>10}  {moment.text} (while it is down)")
        wait_until(until)
        power.start(helpers)
        found = _helper_states(client)
        for helper, state in helpers.items():
            if not _same(found.get(helper), state):
                raise PlayError(
                    f"{helper} came back as {found.get(helper)!r}, not {state!r}"
                )
        back = clock() - began
        log(f"  {clock_text(back):>10}  Home Assistant is back")

    while moments:
        moment = moments.pop(0)
        wait_until(moment.at)
        late = clock() - began - moment.at
        try:
            if moment.restart is None:
                moment.happen()
                late = clock() - began - moment.at
        except (ApiError, PlayError) as err:
            raise PlayError(f"at {clock_text(moment.at)}: {err}") from err
        waited = max(0.0, back - moment.at)
        held_up = max(held_up, waited)
        latest = max(latest, late - waited)
        log(
            f"  {clock_text(moment.at):>10}  {moment.text}"
            + (f" ({late:.1f}s late)" if late >= 1 else "")
        )
        if moment.restart is not None:
            until = moment.restart.until
            unseen = [other for other in moments if other.at <= until]
            del moments[: len(unseen)]
            try:
                restart(until, unseen)
            except RuntimeError as err:
                raise PlayError(f"at {clock_text(moment.at)}: {err}") from err
    wait_until(scenario.duration)
    end = start + timedelta(seconds=scenario.duration)
    held_up = max(held_up, back - scenario.duration)
    return Played(start, end, latest, tuple(stopped), held_up)


def write_truth(config_dir: Path, scenario: Scenario, played: Played) -> None:
    """Add who was really there to the instance's truth."""
    truth = TruthLog(config_dir / TRUTH_FILE)
    truth.window(played.start, played.end)
    for room in scenario.rooms:
        for a, b in room.occupied:
            truth(
                room.area.name,
                played.start + timedelta(seconds=a),
                played.start + timedelta(seconds=b),
            )


def _peak(
    changes: Sequence[tuple[datetime, str]], played: Played
) -> tuple[float, float] | None:
    """The highest number shown during the script, and when it began."""
    best: tuple[float, float] | None = None
    for index, (at, state) in enumerate(changes):
        until = changes[index + 1][0] if index + 1 < len(changes) else played.end
        if at >= played.end or until <= played.start:
            continue
        try:
            value = float(state)
        except ValueError:
            continue
        if best is None or value > best[0]:
            best = (value, max(0.0, (at - played.start).total_seconds()))
    return best


def results(
    config_dir: Path,
    scenario: Scenario,
    played: Played,
    entity_for: Callable[[str], str],
) -> list[RoomResult]:
    """Read what the integration did from a stopped instance's recorder.

    Every state an entity took is there, so a peak between two looks at it
    can't be missed.

    Raises:
        PlayError: If a room's occupancy entity has no history.
    """
    rooms = [(room.area.slug, room.area.name) for room in scenario.rooms]
    missing: list[str] = []
    scores = score.score_instance(
        config_dir,
        rooms,
        entity_for,
        since=played.start,
        missing=missing,
        stopped=played.stopped,
    )
    if missing:
        raise PlayError(f"nothing was recorded for {', '.join(missing)}")
    wanted = [entity_for(slug) for slug, _ in rooms]
    wanted += [room.peak for room in scenario.rooms if room.peak]
    recorded = score.read_changes(
        config_dir / "home-assistant_v2.db", wanted, stopped=played.stopped
    )
    found: list[RoomResult] = []
    for room, grade in zip(scenario.rooms, scores, strict=True):
        entity = entity_for(room.area.slug)
        before: str | None = None
        changes: list[tuple[float, str]] = []
        for at, state in recorded[entity]:
            if at <= played.start:
                before = state
            elif at < played.end and state != (changes[-1][1] if changes else before):
                changes.append(((at - played.start).total_seconds(), state))
        peak = _peak(recorded.get(room.peak, []), played) if room.peak else None
        found.append(RoomResult(room, entity, before, tuple(changes), grade, peak))
    return found


def result_json(result: RoomResult) -> dict[str, Any]:
    """What the integration said in one room, for a record to be read later."""
    peak = result.peak
    return {
        "area": result.script.area.name,
        "entity": result.entity,
        "before": result.before,
        "changes": [{"at": round(at, 3), "state": s} for at, s in result.changes],
        "peak": peak and {"value": peak[0], "at": round(peak[1], 3)},
    }


def format_results(found: Sequence[RoomResult]) -> str:
    """Each room's truth and the integration's answer on one timeline."""
    lines: list[str] = []
    for result in found:
        room, grade = result.script, result.score
        moments = [(a, 0, "* someone is there") for a, _ in room.occupied]
        moments += [(b, 0, "* nobody is there") for _, b in room.occupied]
        moments += [(at, 1, state) for at, state in result.changes]
        last = result.changes[-1][1] if result.changes else result.before
        lines += ["", f"{room.area.name} ({result.entity})"]
        lines.append(f"  {'start':>10}  {result.before}")
        lines += [f"  {clock_text(at):>10}  {text}" for at, _, text in sorted(moments)]
        lines.append(f"  {'end':>10}  {last}")
        accuracy = "-" if grade.accuracy is None else f"{grade.accuracy:.1%}"
        lines.append(
            f"  right {accuracy} of the time, {grade.missed_minutes:.1f} min missed, "
            f"{grade.false_minutes:.1f} min falsely on"
        )
        if room.peak:
            lines.append(
                f"  {room.peak} peaked at {result.peak[0]:g}, "
                f"{clock_text(result.peak[1])} in"
                if result.peak
                else f"  {room.peak} never showed a number"
            )
    return "\n".join(lines).lstrip("\n")
