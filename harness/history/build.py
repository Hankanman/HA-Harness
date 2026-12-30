"""Generating a profile's history, sensor by sensor."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
import random
from zoneinfo import ZoneInfo

from homeassistant.util import dt as dt_util

from ..profiles import (
    CHANNELS,
    FAULT_DROPOUTS,
    FAULT_FLAPPING,
    FAULT_LOSES_PRESENCE,
    FAULT_SILENT,
    FAULT_STICKS_RARELY,
    FAULT_STUCK,
    FAULT_TIMER,
    MODEL_APPLIANCE,
    MODEL_BUTTON,
    MODEL_CHAIN,
    MODEL_COVER,
    MODEL_DESK,
    MODEL_DOOR,
    MODEL_LOCK,
    MODEL_MEDIA,
    MODEL_MMWAVE,
    MODEL_PAD,
    MODEL_PIR,
    MODEL_POWER,
    MODEL_SEAT,
    MODEL_WIFI,
    PULSE_CROSSING,
    PULSE_ENTRY,
    AreaSpec,
    ChannelSpec,
    Profile,
    fitted_entities,
)
from ..spans import merge
from ..timeline import (
    ELSEWHERE,
    Presence,
    Segment,
    area_presence,
    entries,
    exits,
    front_door,
)
from . import environment
from .model import SAMPLE_INTERVAL, STEP, AreaHistory, Run, SensorHistory
from .sensors.appliances import _appliance_runs, _media_runs, _switched_on
from .sensors.faults import _flapping, _loses_presence, _timer_spans
from .sensors.fixtures import (
    _button_runs,
    _cover_runs,
    _door_runs,
    _lock_runs,
    door_between_runs,
)
from .sensors.furniture import _activities, _desk_runs, _pad_runs, _seat_runs
from .sensors.left_on import for_one, left_on
from .sensors.midstay import back_door_runs, used_mid_stay, window_runs
from .sensors.numeric import _power_samples, _wifi_samples
from .sensors.presence import _mmwave_runs, _pir_runs
from .signals import (
    _alternating,
    _episodes,
    _occupancy_target,
    _occupied_at,
    _overlap_seconds,
    _presence_at,
    _walk,
    _with_pulses,
    labelled_spans,
)


def _pulses_for(spec: ChannelSpec, history: AreaHistory, index: int) -> list[datetime]:
    """The moments a sensor fires as people move, if it does."""
    if spec.pulse_on == PULSE_ENTRY:
        return history.entries
    if spec.pulse_on == PULSE_CROSSING:
        if history.area.entrance:
            # The front door opens for comings and goings; any other door in
            # the entrance (a back door) isn't on the way through.
            return history.departures if index == 1 else []
        return sorted([*history.entries, *history.exits])
    return []


def _accumulate_slots(history: AreaHistory, tz: ZoneInfo) -> None:
    """Fill in per-slot occupied and total seconds for prior seeding.

    Args:
        history: The area history to annotate, with ``occupied`` already set.
        tz: Instance time zone, since slots are local.
    """
    is_occupied = _occupied_at(history.occupied)
    moment = history.start
    seconds = STEP.total_seconds()
    while moment < history.end:
        local = moment.astimezone(tz)
        slot = (local.weekday(), local.hour)
        history.slot_total_seconds[slot] = (
            history.slot_total_seconds.get(slot, 0.0) + seconds
        )
        if is_occupied(moment):
            history.slot_occupied_seconds[slot] = (
                history.slot_occupied_seconds.get(slot, 0.0) + seconds
            )
        moment += STEP


def _samples(
    spec: ChannelSpec,
    history: AreaHistory,
    rng: random.Random,
    head_count: Callable[[datetime], tuple[int, int]],
) -> list[tuple[datetime, float]]:
    """A numeric sensor's readings, none outside what its helper accepts.

    Noise is added after a model's own limits, so each reading is held to the
    helper's range last: ``input_number.set_value`` rejects one outside it,
    which would end a backfill part-way.
    """
    model = spec.numeric
    assert model is not None
    low, high, _ = model.bounds()
    return [
        (at, min(high, max(low, value)))
        for at, value in _drawn_samples(spec, history, rng, head_count)
    ]


def _drawn_samples(
    spec: ChannelSpec,
    history: AreaHistory,
    rng: random.Random,
    head_count: Callable[[datetime], tuple[int, int]],
) -> list[tuple[datetime, float]]:
    model = spec.numeric
    assert model is not None
    if history.residents is not None and spec.model in environment.MODELS:
        return environment.MODELS[spec.model](history, rng, spec)
    if spec.model == MODEL_POWER:
        return _power_samples(spec, history, rng)
    if spec.model == MODEL_WIFI:
        return _wifi_samples(history)
    samples = []
    moment = history.start
    while moment < history.end:
        mean = model.mean(*head_count(moment))
        if spec.drift is not None:
            mean += spec.drift.at(moment)
        sd = model.sd if spec.noise is None else spec.noise
        value = round(rng.gauss(mean, sd), model.decimals)
        samples.append((moment, value))
        moment += SAMPLE_INTERVAL
    return samples


def _draw_runs(
    sensor: SensorHistory,
    spec: ChannelSpec,
    history: AreaHistory,
    rng: random.Random,
    head_count: Callable[[datetime], tuple[int, int]],
    index: int,
    seed: int | str,
) -> None:
    """Give a sensor with states its runs, by the model its channel follows."""
    entity_id = sensor.entity_id

    def target(moment: datetime) -> float:
        return spec.p_active(*head_count(moment))

    lived_in = history.residents is not None
    own = random.Random(f"usedby:{seed}:{entity_id}:{history.start.isoformat()}")
    if spec.model == MODEL_PIR:
        sensor.runs = _pir_runs(spec, history, rng, seed, entity_id)
    elif spec.model == MODEL_MMWAVE:
        sensor.runs = _mmwave_runs(spec, history, rng, seed, entity_id)
    elif spec.model == MODEL_DESK and lived_in:
        # Its own stream: adding a desk to a room leaves the room's other
        # sensors as they were.
        desk_rng = random.Random(f"desk:{seed}:{entity_id}:{history.start.isoformat()}")
        sensor.runs = _desk_runs(spec, history, desk_rng)
    elif spec.model == MODEL_SEAT and lived_in:
        seat_rng = random.Random(f"seat:{seed}:{entity_id}:{history.start.isoformat()}")
        sensor.runs, sensor.used = _seat_runs(spec, history, seat_rng)
    elif spec.model == MODEL_PAD and lived_in:
        pad_rng = random.Random(f"pad:{seed}:{entity_id}:{history.start.isoformat()}")
        sensor.runs = _pad_runs(spec, history, pad_rng, index)
    elif spec.model == MODEL_LOCK and lived_in:
        sensor.runs = _lock_runs(spec, history, rng)
    elif spec.model == MODEL_COVER and lived_in:
        sensor.runs, sensor.states = _cover_runs(history)
    elif spec.model == MODEL_BUTTON and lived_in:
        sensor.runs = _button_runs(spec, history, rng)
    elif spec.model == MODEL_DOOR and lived_in:
        # Drawn even if it isn't used: the room's others draw from the same stream.
        sensor.runs = _door_runs(spec, history, rng, index)
        if spec.leads_to is not None and spec.leads_to != ELSEWHERE:
            sensor.runs = door_between_runs(history, spec.leads_to, seed, entity_id)
    elif spec.model == MODEL_APPLIANCE and lived_in:
        sensor.runs = _appliance_runs(spec, history, rng, index, seed)
        if spec.used_by is not None:
            # Again, for them: what was drawn above is the room's own stream.
            sensor.runs = _appliance_runs(
                spec, for_one(history, spec.used_by), own, index, seed
            )
    elif spec.model == MODEL_MEDIA and lived_in:
        sensor.runs, sensor.states = _media_runs(history, rng)
        if spec.used_by is not None:
            sensor.runs, sensor.states = _media_runs(
                for_one(history, spec.used_by), own
            )
    else:
        sensor.runs = list(
            _walk(history.start, history.end, target, spec.mean_active_minutes, rng)
        )


def _add_pulses(
    sensor: SensorHistory,
    spec: ChannelSpec,
    history: AreaHistory,
    rng: random.Random,
    index: int,
) -> None:
    """Add the firings as people move, for the sensors that have them."""
    if spec.model == MODEL_CHAIN and (pulses := _pulses_for(spec, history, index)):
        front_door = history.area.entrance and spec.pulse_on == PULSE_CROSSING
        sensor.runs = _with_pulses(
            sensor.runs,
            pulses,
            spec.pulse_seconds,
            1.0 if front_door else spec.pulse_probability,
            rng,
            history.start,
            history.end,
        )


def _apply_fault(
    sensor: SensorHistory,
    spec: ChannelSpec,
    fault: str,
    history: AreaHistory,
    fault_rng: random.Random,
) -> None:
    """Break a sensor's history in the way its fault does."""
    if fault in (FAULT_STUCK, FAULT_STICKS_RARELY):
        often = 1 / 3 if fault == FAULT_STUCK else 1 / 21
        stuck = _episodes(history, fault_rng, per_day=often, minutes=(120.0, 480.0))
        active = [(r.start, r.end) for r in sensor.runs if r.active]
        sensor.runs = _alternating([*active, *stuck], history.start, history.end)
        sensor.states = []
    elif fault == FAULT_FLAPPING:
        sensor.runs = _flapping(sensor.runs, history, fault_rng)
        sensor.states = []
    elif fault == FAULT_LOSES_PRESENCE:
        sensor.runs = _loses_presence(sensor.runs, history, fault_rng)
        sensor.states = []
    elif fault == FAULT_TIMER:
        sensor.runs, sensor.states = _switched_on(
            sensor.runs,
            sensor.states,
            _timer_spans(history),
            spec.active_states[0] if spec.active_states else None,
        )
    if fault == FAULT_SILENT:
        # Walked anyway, so the random stream (and every sensor after this
        # one) matches the unfaulted profile.
        sensor.runs = [Run(active=False, start=history.start, end=history.end)]
        sensor.states = []


def _generate_sensor(
    entity_id: str,
    channel: str,
    spec: ChannelSpec,
    history: AreaHistory,
    rng: random.Random,
    fault: str | None = None,
    index: int = 1,
    seed: int | str = 0,
) -> SensorHistory:
    """Generate one sensor's history conditioned on the area's occupancy.

    Args:
        entity_id: The sensor's entity id.
        channel: Channel name.
        spec: The channel's behaviour.
        history: The area history, with occupancy already generated.
        rng: Seeded random source.
        fault: A silent sensor stays idle throughout.
        index: 1-based index within the channel (an entrance's first door
            is its front door).
        seed: The run's seed, for the sensors that draw from a stream of
            their own.

    Returns:
        The sensor's generated history, including the correlation actually
        realised, which will differ slightly from the declared one.
    """
    sensor = SensorHistory(entity_id=entity_id, channel=channel, fault=fault)
    head_count = _presence_at(history.presence)
    # A fault draws from its own stream, so faulting one sensor leaves every
    # other sensor's history as it was. The run's seed is in it, as in the
    # other private streams, so each seed has its own dropouts and sticks.
    fault_rng = random.Random(f"fault:{seed}:{entity_id}:{history.start.isoformat()}")
    if fault == FAULT_DROPOUTS:
        sensor.offline = _episodes(history, fault_rng, per_day=2.0, minutes=(0.5, 10.0))

    if spec.is_numeric:
        sensor.samples = _samples(spec, history, rng, head_count)
        return sensor

    _draw_runs(sensor, spec, history, rng, head_count, index, seed)
    _add_pulses(sensor, spec, history, rng, index)
    if spec.left_on is not None:
        sensor.runs, sensor.states = left_on(
            sensor.runs, sensor.states, spec, history, seed, entity_id
        )
    if spec.leads_to == ELSEWHERE:
        sensor.runs = back_door_runs(spec, history, seed, entity_id)
    elif spec.mid_stay is not None and spec.device_class == "window":
        sensor.runs = window_runs(spec, history, seed, entity_id)
    elif spec.mid_stay is not None:
        kind = dict(enumerate(history.area.appliances, start=1)).get(index)
        sensor.runs = used_mid_stay(sensor.runs, spec, history, kind, seed, entity_id)
    if fault is not None:
        _apply_fault(sensor, spec, fault, history, fault_rng)

    # Measured exactly, by intersecting the sensor's active stretches with
    # the occupied ones, so the seeded likelihoods are the true ones.
    active = [run for run in sensor.runs if run.active]
    active_seconds = sum(run.seconds for run in active)
    sensor.occupied_seconds = history.occupied_seconds
    sensor.empty_seconds = history.total_seconds - history.occupied_seconds
    sensor.active_occupied_seconds = _overlap_seconds(active, history.occupied)
    sensor.active_empty_seconds = active_seconds - sensor.active_occupied_seconds
    return sensor


def generate(
    profile: Profile,
    *,
    days: int,
    time_zone: str,
    seed: int | str = 1234,
    end: datetime | None = None,
    start: datetime | None = None,
    household_seed: int | str | None = None,
) -> dict[str, AreaHistory]:
    """Generate history for every area in a profile.

    Args:
        profile: The profile to generate for.
        days: How many days of history to synthesise, ending at ``end``.
        time_zone: Instance time zone, used for routines and prior slots.
        seed: Random seed, so a given profile and seed always produce the
            same history.
        end: End of the window, defaulting to now.
        start: Start of the window, overriding ``days`` (the simulator
            generates forward from now).
        household_seed: Seed for the household's lives, ``seed`` by
            default. The simulation plans one window at a time with a
            fresh ``seed`` each, but passes the same household seed
            throughout, so people carry on across windows instead of
            starting a new life every day.

    Returns:
        Mapping of area slug to its generated history.
    """
    tz = ZoneInfo(time_zone)
    window_end = end or dt_util.utcnow()
    window_start = start or window_end - timedelta(days=days)

    people: dict[str, list[Segment]] | None = None
    pet: list[Segment] = []
    departures: list[datetime] = []
    if profile.household is not None:
        lives = profile.household.lives(
            start=window_start,
            end=window_end,
            time_zone=time_zone,
            seed=seed if household_seed is None else household_seed,
        )
        people, pet = lives.people, lives.pet
        departures = front_door(people)

    histories: dict[str, AreaHistory] = {}
    for area in profile.areas:
        # Seed per area so adding an area to a profile does not reshuffle the
        # history of the ones before it.
        rng = random.Random(f"{seed}:{area.slug}")
        history = AreaHistory(
            area=area,
            area_name=area.name,
            start=window_start,
            end=window_end,
            time_zone=time_zone,
        )
        if people is not None:
            _live_in(history, people, pet)
            history.departures = departures
            history.residents = profile.household
            for slug in {s for seen in area.sees_into.values() for s in seen}:
                other = next(
                    (a for a in profile.areas if a.slug == slug),
                    AreaSpec(slug=slug, name=slug, purpose="", channels={}),
                )
                history.beside[slug] = AreaHistory(
                    area=other,
                    area_name=other.name,
                    start=window_start,
                    end=window_end,
                    time_zone=time_zone,
                )
                _live_in(history.beside[slug], people, pet)
        else:
            assert area.occupancy is not None  # Profile checks this.
            history.occupied = [
                run
                for run in _walk(
                    window_start,
                    window_end,
                    _occupancy_target(area, tz),
                    area.occupancy.mean_visit_minutes,
                    rng,
                )
                if run.active
            ]
            history.presence = [
                Presence(run.start, run.end, awake=1, asleep=0)
                for run in history.occupied
            ]
        _accumulate_slots(history, tz)

        # States before readings: a room's CO2 needs its window, its light
        # needs its blinds.
        channels = sorted(
            fitted_entities(area).items(), key=lambda item: CHANNELS[item[0]].is_numeric
        )
        for channel, entities in channels:
            for index, entity in enumerate(entities, start=1):
                history.sensors.append(
                    _generate_sensor(
                        entity,
                        channel,
                        area.behaviour(channel, index),
                        history,
                        rng,
                        area.fault(channel, index),
                        index,
                        seed,
                    )
                )
        if people is not None:
            for channel, entities in fitted_entities(area).items():
                spec = CHANNELS[channel]
                for index, entity in enumerate(entities, start=1):
                    found = _activities(spec, history, index, entity)
                    for kind, spans in found.items():
                        history.activities.setdefault(kind, spans)

        if people is not None:
            history.activities.update(_washing(history))
        histories[area.slug] = history
    return histories


def _live_in(
    history: AreaHistory, people: dict[str, list[Segment]], pet: list[Segment]
) -> None:
    """Fill in who was in a room, and when they came and went."""
    slug = history.area.slug
    history.presence = area_presence(people, slug)
    history.occupied = _merge_presence(history.presence)
    history.entries = entries(people, slug)
    history.exits = exits(people, slug)
    history.people = people
    history.pet = [s for s in pet if s.place == slug]


def _washing(history: AreaHistory) -> dict[str, list[tuple[datetime, datetime]]]:
    """When someone showered or bathed in the area, for the activities it has."""
    labels_for = {
        "showering": environment.SHOWER_LABELS,
        "bathing": environment.BATH_LABELS,
    }
    spans = {
        kind: merge(span for label in labels for span in labelled_spans(history, label))
        for kind, labels in labels_for.items()
    }
    return {kind: washed for kind, washed in spans.items() if washed}


def _merge_presence(presence: Sequence[Presence]) -> list[Run]:
    """Occupied runs: presence stretches joined wherever they touch."""
    runs: list[Run] = []
    for item in presence:
        if runs and runs[-1].end >= item.start:
            runs[-1] = Run(
                active=True, start=runs[-1].start, end=max(runs[-1].end, item.end)
            )
        else:
            runs.append(Run(active=True, start=item.start, end=item.end))
    return runs


def run_states(spec: ChannelSpec, sensor: SensorHistory) -> list[str]:
    """The state of each of a sensor's runs, as Home Assistant shows it.

    Args:
        spec: The channel being recorded.
        sensor: Its generated history.

    Returns:
        One state per run: the sensor's own (a blind's ``open`` or
        ``closed``) where it has them, else the channel's first active
        state or its idle state.
    """
    if sensor.states:
        return list(sensor.states)
    return [
        spec.active_states[0] if run.active else spec.idle_state for run in sensor.runs
    ]
