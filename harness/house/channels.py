"""The kinds of sensor a room can be fitted with, and how they misbehave."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from math import pi, sin

PULSE_ENTRY = "entry"
PULSE_CROSSING = "crossing"

#: How a binary channel's history is generated: a chain conditioned on
#: occupancy, a PIR's fixed-length detections, or an mmWave's presence.
MODEL_CHAIN = "chain"
MODEL_PIR = "pir"
MODEL_MMWAVE = "mmwave"
#: Household-driven models (each falls back to the chain without a
#: household): the front door lock, blinds, a light switch button, a PC's
#: power draw, and the phones on an access point.
MODEL_LOCK = "lock"
MODEL_COVER = "cover"
MODEL_BUTTON = "button"
MODEL_POWER = "power"
MODEL_WIFI = "wifi"
MODEL_DOOR = "door"
MODEL_APPLIANCE = "appliance"
MODEL_MEDIA = "media"
#: A sensor that covers only part of a stay: a PC in use at a desk, on while
#: the person is seated at it and off while they stand, fidget or do something
#: else (``history._desk_runs``). With a household; a chain without.
MODEL_DESK = "desk"
#: A pressure pad under one side of a bed (``history._pad_runs``): on while
#: that side's sleeper is in bed, asleep or lying awake. With a household.
MODEL_PAD = "pad"
#: A pressure sensor on a seat (``history._seat_runs``): on in short bursts
#: while someone sits, off whenever they get up or lean away, so it covers
#: only part of a stay. With a household.
MODEL_SEAT = "seat"

#: What an appliance sensor is (``AreaSpec.appliances``), with a household.
APPLIANCE_KETTLE = "kettle"
APPLIANCE_OVEN = "oven"
APPLIANCE_DISHWASHER = "dishwasher"
APPLIANCE_LAMP = "lamp"
APPLIANCE_SCREEN = "screen"
#: A hob: its element cycles on and off every minute or so while someone is
#: cooking (``history._appliance_runs``), however often they step out.
APPLIANCE_HOB = "hob"
#: A washing machine and a tumble dryer: on for a cycle after someone loads
#: them, with nobody in the room (``history._appliance_runs``).
APPLIANCE_WASHER = "washer"
APPLIANCE_DRYER = "dryer"
#: Environmental physics (``environment.py``), with a household: CO2 that
#: builds and clears, heating-led temperature, shower-led humidity, and
#: daylight plus room lights.
MODEL_CO2 = "co2"
MODEL_TEMPERATURE = "temperature"
MODEL_HUMIDITY = "humidity"
MODEL_LIGHT = "light"


@dataclass(frozen=True, slots=True)
class Drift:
    """How a numeric sensor's readings wander from the truth.

    Slowly up and down again, over weeks. It is worked out from the moment
    alone, so that a history made a window at a time carries on smoothly.

    Attributes:
        amount: The furthest it gets, in the sensor's unit.
        days: How long it takes to get there, back, as far the other way and
            back again.
        phase: Where in that it is at the epoch, in turns.
    """

    amount: float
    days: float
    phase: float

    def at(self, moment: datetime) -> float:
        """How far out the sensor reads at a moment."""
        turns = moment.timestamp() / 86400 / self.days + self.phase
        return self.amount * sin(2 * pi * turns)


@dataclass(frozen=True, slots=True)
class NumericModel:
    """How a numeric sensor's readings differ between empty and occupied.

    With a household, ``occupied_mean`` is the reading for one person; more
    people push it further from ``empty_mean`` (two give 1.5 times the
    shift, three 1.75 times), as a crowded room is warmer and stuffier.

    Attributes:
        empty_mean: Mean reading while the area is empty.
        occupied_mean: Mean reading while one person is there.
        sd: Standard deviation applied to both means.
        decimals: Rounding applied to generated readings.
        awake_only: Only people awake count (light: a sleeper is in the
            dark). Otherwise sleepers count too (CO2 rises all night).
        minimum: Lowest value the helper accepts, when the means don't say
            (a count).
        maximum: Highest value the helper accepts, likewise.
    """

    empty_mean: float
    occupied_mean: float
    sd: float
    decimals: int = 1
    awake_only: bool = False
    minimum: float | None = None
    maximum: float | None = None

    def mean(self, awake: int, asleep: int) -> float:
        """The mean reading with this many people present.

        Args:
            awake: People there and awake.
            asleep: People there and asleep.

        Returns:
            The mean to draw a reading around.
        """
        people = awake if self.awake_only else awake + asleep
        if people <= 0:
            return self.empty_mean
        if people == 1:
            return self.occupied_mean
        scale = 2.0 * (1.0 - 0.5**people)
        return self.empty_mean + (self.occupied_mean - self.empty_mean) * scale

    def bounds(self) -> tuple[float, float, float]:
        """The range a helper holding these readings accepts, and its step.

        A crowded room shifts readings up to twice one person's shift
        (``mean``), so unless ``minimum`` and ``maximum`` say otherwise the
        range reaches that far, and six standard deviations beyond it.

        Returns:
            ``(minimum, maximum, step)``.
        """
        crowded = self.empty_mean + 2 * (self.occupied_mean - self.empty_mean)
        low = min(self.empty_mean, crowded) - 6 * self.sd
        high = max(self.empty_mean, crowded) + 6 * self.sd
        if self.minimum is not None:
            low = self.minimum
        if self.maximum is not None:
            high = self.maximum
        step = 1.0 if self.decimals == 0 else 10.0**-self.decimals
        return (round(low, self.decimals), round(high, self.decimals), step)


@dataclass(frozen=True, slots=True)
class LeftOn:
    """How often something is left on when whoever used it goes.

    Attributes:
        chance: The chance each time.
        hours: How long it typically stays on.
    """

    chance: float
    hours: float


@dataclass(frozen=True, slots=True)
class Flicker:
    """How an mmWave comes and goes while someone sits still, in typical times.

    Attributes:
        sees: Seconds it is on for.
        loses: Seconds it is off for.
        blind: Minutes it sees nothing at all for now and then; 0 for never.
        every: Minutes from the end of one of those to the next.
    """

    sees: float
    loses: float
    blind: float = 0.0
    every: float = 0.0


@dataclass(frozen=True, slots=True)
class ChannelSpec:
    """One class of mock sensor: how it is exposed, and how it behaves.

    ``p_active_occupied`` and ``p_active_empty`` are the correlation the
    generator aims for. The realised correlation drifts from them -- a sensor
    with a dwell time cannot track occupancy exactly -- so history generation
    measures what it actually produced and uses that as ground truth.

    Attributes:
        domain: Entity domain the mock entity lives in.
        device_class: Device class of the mock entity.
        unit: Unit of measurement, for numeric channels.
        active_states: States that mean the sensor is active.
        idle_state: State used when the channel is not active.
        p_active_occupied: Target P(active | area occupied).
        p_active_empty: Target P(active | area empty).
        mean_active_minutes: Average length of one active stretch, so that
            generated history has realistic dwell times rather than a state
            change every slot.
        numeric: Reading model for numeric channels, ``None`` for binary ones.
        p_active_asleep: Target P(active) while everyone there is asleep;
            ``None`` treats a sleeper like an empty room. Household
            profiles only.
        pulse_on: ``PULSE_ENTRY`` (a PIR catching someone walking in) or
            ``PULSE_CROSSING`` (a door opened on the way in or out), when
            the sensor also fires on movement through the area's
            threshold. Household profiles only.
        pulse_seconds: How long one pulse holds the sensor on.
        pulse_probability: Chance one crossing fires it (a door left open
            doesn't).
        model: ``MODEL_CHAIN``, ``MODEL_PIR`` or ``MODEL_MMWAVE``. For a
            PIR, ``p_active_*`` and ``mean_active_minutes`` describe
            someone moving about, not the sensor being on.
        trigger_rate: PIR triggers per minute per person moving.
        hold_seconds: How long one PIR detection holds it on.
        blind_seconds: How long a PIR is blind after a detection.
        retriggers: Whether a PIR holds on again each time it sees someone move,
            and isn't blind after.
        release_seconds: How long an mmWave sensor stays on after the
            room empties (its "unoccupied delay").
        phantoms_per_hour: Brief false mmWave detections in an empty room.
        sleeper_dropouts_per_hour: mmWave losing a sleeper for a minute or
            few.
        sees_still: How long an mmWave typically goes on seeing someone who has
            stopped moving, in minutes; ``None`` for one that never loses them.
        flicker: How it comes and goes while someone sits still, if it does.
        covers: The parts of the room an mmWave sees (``SPOTS``); empty for all.
        sees_into: The other rooms a PIR or mmWave sees as well as its own.
        used_by: Whose seat or computer it is, by id; ``None`` for anyone's.
        mid_stay: How many times an hour someone awake in the room uses it and
            stays there; ``None`` for never.
        left_on: How often a computer, TV or console is left on, if it is.
        leads_to: For a door, the room on the other side, or ``elsewhere`` for
            the garden; ``None`` where it is the room's only way in.
        extra_states: Other idle states the helper offers (a blind is
            ``closed`` or ``open``).
        activity: The household activity (a segment label such as ``"work"``)
            a partial-coverage sensor is tied to. Its stays are written to the
            truth as ``activity`` records so a grader can tell "at the desk
            with the sensor off" from "not at the desk".
        onset_share: For ``MODEL_DESK``, the chance the sensor is on at the
            start of a stay. The first on of a stay it missed comes late, if
            at all.
        use_share: For ``MODEL_SEAT``, the chance a stay long enough to sit
            through is one the seat is used in at all.
        min_stay_minutes: For ``MODEL_SEAT``, how long a stay must be before
            anyone sits.
        noise: How far apart a numeric sensor's readings of the same air are
            (one standard deviation, in its unit); ``None`` for its kind's own.
        drift: How its readings wander from the truth, if they do.
    """

    domain: str
    device_class: str | None = None
    unit: str | None = None
    active_states: tuple[str, ...] = ("on",)
    idle_state: str = "off"
    p_active_occupied: float = 0.5
    p_active_empty: float = 0.02
    mean_active_minutes: float = 5.0
    numeric: NumericModel | None = None
    p_active_asleep: float | None = None
    pulse_on: str | None = None
    pulse_seconds: float = 0.0
    pulse_probability: float = 1.0
    model: str = MODEL_CHAIN
    trigger_rate: float = 1.5
    hold_seconds: float = 45.0
    blind_seconds: float = 15.0
    retriggers: bool = False
    release_seconds: float = 30.0
    phantoms_per_hour: float = 0.0
    sleeper_dropouts_per_hour: float = 0.0
    extra_states: tuple[str, ...] = ()
    activity: str | None = None
    onset_share: float = 1.0
    use_share: float = 1.0
    min_stay_minutes: float = 0.0
    noise: float | None = None
    drift: Drift | None = None
    sees_still: float | None = None
    flicker: Flicker | None = None
    covers: tuple[str, ...] = ()
    sees_into: tuple[str, ...] = ()
    used_by: str | None = None
    mid_stay: float | None = None
    leads_to: str | None = None
    left_on: LeftOn | None = None

    @property
    def is_numeric(self) -> bool:
        """Whether this channel produces numeric readings rather than states."""
        return self.numeric is not None

    def p_active(self, awake: int, asleep: int) -> float:
        """Target P(active) with this many people present.

        Each person awake is another chance to trip the sensor, so two
        people in a room keep a PIR busier than one. A room of sleepers is
        nearly still.

        Args:
            awake: People there and awake.
            asleep: People there and asleep.

        Returns:
            The stationary probability for the sensor's chain.
        """
        if awake == 1:
            return self.p_active_occupied
        if awake > 1:
            return 1.0 - (1.0 - self.p_active_occupied) ** awake
        if asleep > 0 and self.p_active_asleep is not None:
            return self.p_active_asleep
        return self.p_active_empty


def with_hold(spec: ChannelSpec, seconds: float) -> ChannelSpec:
    """A PIR or mmWave that holds on for this long.

    For a PIR that is after each detection; for an mmWave, after the room
    empties.
    """
    if spec.model == MODEL_PIR:
        return replace(spec, hold_seconds=seconds)
    return replace(spec, release_seconds=seconds)


# The channels a profile can ask for. Deliberately a useful subset rather than
# every InputType: one channel per distinct behaviour the pipeline treats
# differently (ground truth, session-shaped, transient, numeric).
CHANNELS: dict[str, ChannelSpec] = {
    "motion": ChannelSpec(
        domain="binary_sensor",
        device_class="motion",
        model=MODEL_PIR,
        # Someone is moving about for about half the time they are in a
        # room, in bouts of a few minutes; with more people awake, more.
        p_active_occupied=0.55,
        # A pet or a sunbeam now and then.
        p_active_empty=0.005,
        mean_active_minutes=3.0,
        # Rolling over in bed now and then.
        p_active_asleep=0.03,
        pulse_on=PULSE_ENTRY,
        pulse_probability=0.97,
        trigger_rate=1.5,
        hold_seconds=45.0,
        blind_seconds=15.0,
    ),
    # A 60 GHz presence sensor: sees people sitting still and sleepers
    # breathing, clears half a minute after the room empties, and has the
    # odd phantom (a fan, a curtain) and the odd dropout on a sleeper.
    "mmwave": ChannelSpec(
        domain="binary_sensor",
        device_class="occupancy",
        model=MODEL_MMWAVE,
        release_seconds=30.0,
        phantoms_per_hour=0.15,
        sleeper_dropouts_per_hour=0.3,
    ),
    # The same sensor with no phantom detections: a well-sited one whose
    # on-runs are nearly all someone really there, so a partial sensor beside
    # it (a desk) is a real share of its onsets rather than a sliver of
    # mostly empty-room noise.
    "mmwave_steady": ChannelSpec(
        domain="binary_sensor",
        device_class="occupancy",
        model=MODEL_MMWAVE,
        release_seconds=30.0,
        phantoms_per_hour=0.0,
        sleeper_dropouts_per_hour=0.3,
    ),
    # The same sensor with a long unoccupied delay, as users set to stop
    # lights going off on them: it holds a room for ten minutes after it
    # empties (#697).
    "mmwave_slow": ChannelSpec(
        domain="binary_sensor",
        device_class="occupancy",
        model=MODEL_MMWAVE,
        release_seconds=600.0,
        phantoms_per_hour=0.15,
        sleeper_dropouts_per_hour=0.3,
    ),
    "media": ChannelSpec(
        domain="media_player",
        active_states=("playing", "paused"),
        idle_state="off",
        model=MODEL_MEDIA,
        p_active_occupied=0.35,
        p_active_empty=0.02,
        mean_active_minutes=50.0,
        # Falling asleep to something.
        p_active_asleep=0.05,
    ),
    "appliance": ChannelSpec(
        domain="binary_sensor",
        device_class="power",
        model=MODEL_APPLIANCE,
        p_active_occupied=0.3,
        p_active_empty=0.06,
        mean_active_minutes=25.0,
    ),
    # A PC-in-use sensor: a presence channel that covers only part of the
    # time someone is working. It is on at 72% of the starts of a stay, and
    # while on-task it alternates seated blocks (about half an hour) with
    # time off it (standing, fidgeting, a call): 75% of the time, so gaps
    # of about ten minutes. It clears two minutes after they leave, the time
    # a lock screen takes. Tuned on a real Study (#798).
    "desk": ChannelSpec(
        domain="binary_sensor",
        device_class="occupancy",
        model=MODEL_DESK,
        activity="work",
        onset_share=0.72,
        p_active_occupied=0.75,
        mean_active_minutes=30.0,
        release_seconds=120.0,
    ),
    # A pressure pad under one side of the bed: index 1 is the left side, 2
    # the right. On while that side's sleeper is in bed, asleep or lying
    # awake on a tablet or the TV, where a PIR sees almost nothing. It takes
    # a minute to notice someone settle, clears a minute after they get up,
    # and now and then loses a sleeper who turns over for a few minutes.
    "bed_pad": ChannelSpec(
        domain="binary_sensor",
        device_class="occupancy",
        model=MODEL_PAD,
        activity="in_bed",
        release_seconds=60.0,
        sleeper_dropouts_per_hour=0.25,
    ),
    # Pressure sensors on seats: on for a few minutes at a time while someone
    # sits, off whenever they get up or shift, so each covers only part of a
    # stay (``p_active_occupied`` is the share of a used stay it is on for,
    # ``mean_active_minutes`` the length of a burst, ``use_share`` how many
    # stays it is used in at all). They clear within seconds of the weight
    # going.
    "sofa": ChannelSpec(
        domain="binary_sensor",
        device_class="occupancy",
        model=MODEL_SEAT,
        activity="on_sofa",
        p_active_occupied=0.6,
        mean_active_minutes=6.0,
        release_seconds=15.0,
        use_share=0.85,
        min_stay_minutes=8.0,
    ),
    "chair": ChannelSpec(
        domain="binary_sensor",
        device_class="occupancy",
        model=MODEL_SEAT,
        activity="in_chair",
        p_active_occupied=0.7,
        mean_active_minutes=10.0,
        release_seconds=15.0,
        use_share=0.5,
        min_stay_minutes=5.0,
    ),
    "toilet_seat": ChannelSpec(
        domain="binary_sensor",
        device_class="occupancy",
        model=MODEL_SEAT,
        activity="on_toilet",
        p_active_occupied=0.85,
        mean_active_minutes=2.5,
        release_seconds=5.0,
        use_share=0.7,
        min_stay_minutes=1.0,
    ),
    "door": ChannelSpec(
        domain="binary_sensor",
        device_class="door",
        # With a household, where the door rests (history._door_runs);
        # without, a chain.
        model=MODEL_DOOR,
        p_active_occupied=0.12,
        p_active_empty=0.04,
        mean_active_minutes=1.5,
        pulse_on=PULSE_CROSSING,
        pulse_seconds=25.0,
        pulse_probability=0.6,
    ),
    "window": ChannelSpec(
        domain="binary_sensor",
        device_class="window",
        p_active_occupied=0.1,
        p_active_empty=0.08,
        mean_active_minutes=45.0,
    ),
    # A plain ``binary_sensor`` with no device class, which a sensor picker
    # filtering by device class leaves out: the odd one every real home
    # has. Active when "on".
    "custom_binary": ChannelSpec(
        domain="binary_sensor",
        p_active_occupied=0.45,
        p_active_empty=0.03,
        mean_active_minutes=35.0,
    ),
    # Its numeric twin: an unclassed count that reads below 1 in an empty
    # area and above it in an occupied one (Area Occupancy Detection's
    # default active range for it starts at 1).
    "custom_numeric": ChannelSpec(
        domain="sensor",
        numeric=NumericModel(empty_mean=0.2, occupied_mean=3.1, sd=0.5),
    ),
    "temperature": ChannelSpec(
        domain="sensor",
        device_class="temperature",
        unit="°C",
        model=MODEL_TEMPERATURE,
        numeric=NumericModel(
            empty_mean=20.4, occupied_mean=21.6, sd=0.3, minimum=0.0, maximum=40.0
        ),
    ),
    "humidity": ChannelSpec(
        domain="sensor",
        device_class="humidity",
        unit="%",
        model=MODEL_HUMIDITY,
        numeric=NumericModel(
            empty_mean=45.0, occupied_mean=52.0, sd=2.0, minimum=0.0, maximum=100.0
        ),
    ),
    "illuminance": ChannelSpec(
        domain="sensor",
        device_class="illuminance",
        unit="lx",
        model=MODEL_LIGHT,
        numeric=NumericModel(
            empty_mean=6.0,
            occupied_mean=120.0,
            sd=25.0,
            decimals=0,
            awake_only=True,
            minimum=0.0,
            maximum=5000.0,
        ),
    ),
    "co2": ChannelSpec(
        domain="sensor",
        device_class="carbon_dioxide",
        unit="ppm",
        model=MODEL_CO2,
        numeric=NumericModel(
            empty_mean=450.0,
            occupied_mean=720.0,
            sd=45.0,
            decimals=0,
            minimum=300.0,
            maximum=5000.0,
        ),
    ),
    # A smart lock on the front door: unlocked while someone is home and up
    # in the day, locked overnight and whenever the house empties, and
    # unlocked for a moment at every coming and going.
    "lock": ChannelSpec(
        domain="lock",
        active_states=("unlocked",),
        idle_state="locked",
        model=MODEL_LOCK,
        p_active_occupied=0.4,
        p_active_empty=0.02,
        mean_active_minutes=30.0,
    ),
    # Motorised blinds: opened once someone is up, closed when someone goes
    # up for the night (bedroom) or at dusk (anywhere else). Moving takes
    # twenty seconds, which is all that counts as active.
    "cover": ChannelSpec(
        domain="cover",
        active_states=("opening", "closing"),
        idle_state="closed",
        extra_states=("open",),
        model=MODEL_COVER,
        p_active_occupied=0.02,
        p_active_empty=0.001,
        mean_active_minutes=0.4,
    ),
    # A wall switch for the lights, pressed on the way in after dark.
    "button": ChannelSpec(
        domain="event",
        model=MODEL_BUTTON,
        p_active_occupied=0.02,
        p_active_empty=0.0,
        mean_active_minutes=0.02,
        pulse_probability=0.6,
    ),
    # A smart plug under a desk: a PC drawing around 110 W while in use,
    # 2.5 W on standby, sometimes left on. Reported as it changes, as a
    # plug does, rather than on a clock.
    "power": ChannelSpec(
        domain="sensor",
        device_class="power",
        unit="W",
        model=MODEL_POWER,
        p_active_occupied=0.85,
        p_active_empty=0.03,
        p_active_asleep=0.05,
        mean_active_minutes=40.0,
        numeric=NumericModel(empty_mean=2.5, occupied_mean=110.0, sd=20.0),
    ),
    # A Wi-Fi access point's connected clients: the phones within its
    # reach (one downstairs, one up), counted as they come and go.
    "wifi_clients": ChannelSpec(
        domain="sensor",
        model=MODEL_WIFI,
        p_active_occupied=0.9,
        p_active_empty=0.0,
        mean_active_minutes=30.0,
        numeric=NumericModel(
            empty_mean=0.0, occupied_mean=1.0, sd=0.0, decimals=0, maximum=10.0
        ),
    ),
}


#: The kinds whose hold time a house can set.
HOLD_CHANNELS = frozenset(
    kind for kind, spec in CHANNELS.items() if spec.model in (MODEL_PIR, MODEL_MMWAVE)
)

#: The kinds that can hold on again while they are on.
RETRIGGER_CHANNELS = frozenset(
    kind for kind, spec in CHANNELS.items() if spec.model == MODEL_PIR
)

#: The kinds a house can say lose someone who sits still.
STILL_CHANNELS = frozenset(
    kind for kind, spec in CHANNELS.items() if spec.model == MODEL_MMWAVE
)

#: The parts of a room an mmWave can cover.
BED, DESK, SEATS = "bed", "desk", "seats"
SPOTS = (BED, DESK, SEATS)

#: The kinds that can be one person's: of the appliances, a screen.
OWNED_CHANNELS = frozenset(
    kind
    for kind, spec in CHANNELS.items()
    if spec.model in (MODEL_APPLIANCE, MODEL_DESK, MODEL_MEDIA, MODEL_SEAT)
)

#: The kinds that can be left on: of the appliances, a screen.
LEFT_ON_CHANNELS = frozenset(
    kind
    for kind, spec in CHANNELS.items()
    if spec.model in (MODEL_APPLIANCE, MODEL_DESK, MODEL_MEDIA)
)

#: The kinds someone can use while they stay in the room, and the appliances.
MID_STAY_CHANNELS = frozenset(
    kind
    for kind, spec in CHANNELS.items()
    if spec.model in (MODEL_APPLIANCE, MODEL_BUTTON, MODEL_DOOR) or kind == "window"
)
MID_STAY_APPLIANCES = frozenset({APPLIANCE_KETTLE, APPLIANCE_LAMP, APPLIANCE_SCREEN})
#: How often someone in the room opens a door to the garden, in times an hour,
#: unless the house says.
ELSEWHERE_DOOR_RATE = 0.3

#: The kinds whose noise and drift a house can set.
AIR_CHANNELS = frozenset(
    kind
    for kind, spec in CHANNELS.items()
    if spec.model in (MODEL_CO2, MODEL_HUMIDITY, MODEL_TEMPERATURE)
)


#: Never active: seeded idle all along, so it reads as never triggered.
FAULT_SILENT = "silent"
#: Unavailable: its entity starts offline (a repair after an hour); turn on
#: its ``<knob>_online`` helper to bring it back.
FAULT_OFFLINE = "offline"
#: Drops off the network now and then: unavailable for half a minute to ten
#: minutes, a couple of times a day (its ``_online`` helper is moved).
FAULT_DROPOUTS = "dropouts"
#: Sticks on for hours every few days, then recovers.
FAULT_STUCK = "stuck"
#: The same, but only every few weeks: a good sensor, most of the time.
FAULT_STICKS_RARELY = "sticks_rarely"
#: Flaps on and off every few seconds for a few minutes, a couple of times
#: a day (interference, a failing contact).
FAULT_FLAPPING = "flapping"
#: Reports nobody there for a few minutes at a time while the room is
#: occupied, about every other hour (an mmWave that loses someone sitting
#: still, or a flaky link). It never comes on when the room is empty.
FAULT_LOSES_PRESENCE = "loses_presence"

#: Also comes on by itself at fixed times every day, whoever is home (a TV
#: or radio on a timer): on top of its own use, for ``TIMER_SPANS``. What
#: away mode (#584) is meant to see through in an empty house.
FAULT_TIMER = "timer"
#: Unavailable instead of idle: a TV or PC that drops off the network when it
#: is switched off, so its entity never says ``off``.
FAULT_UNAVAILABLE_WHEN_OFF = "unavailable_when_off"
#: The kinds it makes sense for: things with a power switch.
SWITCHED_OFF_CHANNELS = frozenset({"media", "desk", "appliance"})
#: The local times a ``FAULT_TIMER`` sensor is on each day, as
#: ``(hour, minute, hour, minute)``: mid-morning and early afternoon, when
#: the family's house is often empty on weekdays.
TIMER_SPANS: tuple[tuple[int, int, int, int], ...] = ((9, 30, 11, 0), (13, 30, 15, 0))

#: Faults whose sensor needs an availability switch.
FAULTS_WITH_ONLINE = frozenset({FAULT_OFFLINE, FAULT_DROPOUTS})


@dataclass(frozen=True, slots=True)
class Fault:
    """A sensor that misbehaves on purpose.

    Attributes:
        channel: Channel name.
        index: 1-based index within the channel.
        kind: One of the ``FAULT_*`` kinds.
    """

    channel: str
    index: int
    kind: str
