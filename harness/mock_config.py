"""Generation of a throwaway instance's ``configuration.yaml`` and devices.

The sensors an integration is pointed at have to exist, or it loads with
every entity unavailable and nothing can be exercised. Each mock sensor is
two things:

- an ``input_*`` helper, the knob, which the harness moves (and which
  anyone can flip in the UI);
- a real entity on a real device, which integrations watch. These
  come from the harness's own ``harness_devices`` integration
  (``harness/integration``), described by :func:`device_spec` and stored
  in its config entry. Templates did this job until devices mattered: a
  template entity can't belong to a device, so a combined PIR and mmWave
  sensor, an ``event`` button, a lock or a cover couldn't be built.

The household's own sensors (presence, phones, sleep) are still templates:
they describe people, not devices in rooms.

Only the components the harness actually needs are configured -- no
``default_config`` -- so an instance boots in seconds and its log is not
buried in missing-dependency errors for integrations nobody is testing.
"""

from __future__ import annotations

from collections.abc import Generator, Iterable, Mapping
import contextlib
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Any

import yaml

from .profiles import (
    CHANNELS,
    FAULT_OFFLINE,
    FAULT_UNAVAILABLE_WHEN_OFF,
    FAULTS_WITH_ONLINE,
    AreaSpec,
    ChannelSpec,
    Profile,
    entity_id,
)
from .sections import merge
from .timeline import LATITUDE, LONGITUDE, SLEEP_CONFIDENCE, Resident as Person

#: Prefix for the helper entities that drive the mock sensors.
KNOB_PREFIX = "mock"

#: The harness's own integration, which provides the mock devices.
DEVICES_DOMAIN = "harness_devices"

#: The helper behind ``timeline.VACATION_SENSOR``.
VACATION_KNOB = f"input_boolean.{KNOB_PREFIX}_household_vacation"

#: What each channel's device is, for the device registry.
DEVICE_MODELS: dict[str, str] = {
    "motion": "PIR motion sensor",
    "mmwave": "mmWave presence sensor",
    "mmwave_slow": "mmWave presence sensor",
    "mmwave_steady": "mmWave presence sensor",
    "media": "TV",
    "appliance": "Smart plug",
    "desk": "PC in use",
    "bed_pad": "Bed occupancy pad",
    "sofa": "Seat pressure sensor",
    "chair": "Seat pressure sensor",
    "toilet_seat": "Seat pressure sensor",
    "door": "Contact sensor",
    "window": "Contact sensor",
    "custom_binary": "Generic binary sensor",
    "custom_numeric": "Generic sensor",
    "temperature": "Temperature sensor",
    "humidity": "Humidity sensor",
    "illuminance": "Light sensor",
    "co2": "CO2 sensor",
    "lock": "Smart lock",
    "cover": "Motorised blind",
    "button": "Wall switch",
    "power": "Smart plug",
    "wifi_clients": "Wi-Fi access point",
}


def person_knob(person: Person) -> str:
    """Entity id of the helper that says whether a person is home."""
    return f"input_boolean.{KNOB_PREFIX}_person_{person.slug}_home"


def person_sensor(person: Person) -> str:
    """Entity id of a person's presence sensor, e.g. ``binary_sensor.mia_home``."""
    return f"binary_sensor.{person.slug}_home"


def person_entity(person: Person) -> str:
    """Entity id of a person's Home Assistant person, e.g. ``person.alex``."""
    return f"person.{person.slug}"


def tracker_entity(person: Person) -> str:
    """Entity id of a person's phone tracker, e.g. ``device_tracker.alex_phone``."""
    return f"device_tracker.{person.slug}_phone"


def phone_knob(person: Person) -> str:
    """Entity id of the helper behind a person's phone: on while it says home.

    Separate from ``person_knob`` (where they really are), because a phone
    notices comings and goings late.
    """
    return f"input_boolean.{KNOB_PREFIX}_person_{person.slug}_phone_home"


def room_knob(person: Person) -> str:
    """Entity id of the helper behind a person's room tracker."""
    return f"input_select.{KNOB_PREFIX}_person_{person.slug}_area"


def room_sensor(person: Person) -> str:
    """Entity id of a person's room tracker, e.g. ``sensor.alex_area``."""
    return f"sensor.{person.slug}_area"


#: What a room tracker says when the phone is home but in no known area,
#: and when it isn't home.
ROOM_UNKNOWN = "Unknown"
ROOM_AWAY = "Away"


def sleep_knob(person: Person) -> str:
    """Entity id of the helper behind a person's sleep sensor."""
    if person.sleep_sensor == SLEEP_CONFIDENCE:
        return f"input_number.{KNOB_PREFIX}_person_{person.slug}_sleep_confidence"
    return f"input_boolean.{KNOB_PREFIX}_person_{person.slug}_asleep"


def sleep_entity(person: Person) -> str:
    """Entity id of a person's sleep sensor, as the integration is given it."""
    if person.sleep_sensor == SLEEP_CONFIDENCE:
        return f"sensor.{person.slug}_sleep_confidence"
    return f"binary_sensor.{person.slug}_asleep"


def knob_id(area: AreaSpec, channel: str, index: int) -> str:
    """Object id of the helper entity behind one mock sensor.

    Args:
        area: The area the sensor belongs to.
        channel: Channel name.
        index: 1-based index within the channel.

    Returns:
        The helper's object id, without its domain.
    """
    return f"{KNOB_PREFIX}_{area.slug}_{channel}_{index}"


def _knob_domain(spec: ChannelSpec) -> str:
    """Which helper drives a channel."""
    if spec.is_numeric:
        return "input_number"
    if spec.domain == "event":
        return "input_button"
    if spec.idle_state != "off" or spec.domain == "media_player":
        return "input_select"
    return "input_boolean"


def knob_entity(area: AreaSpec, channel: str, index: int) -> str:
    """Full entity id of the helper that drives one mock sensor.

    Args:
        area: The area the sensor belongs to.
        channel: Channel name.
        index: 1-based index within the channel.

    Returns:
        The helper's entity id, e.g. ``input_boolean.mock_kitchen_motion_1``.
    """
    return f"{_knob_domain(CHANNELS[channel])}.{knob_id(area, channel, index)}"


def online_knob(area: AreaSpec, channel: str, index: int) -> str:
    """Object id of the helper that brings an offline-fault sensor back."""
    return f"{knob_id(area, channel, index)}_online"


def _friendly(area: AreaSpec, channel: str, index: int) -> str:
    """Human-readable name whose slug matches the expected entity id.

    Args:
        area: The area the sensor belongs to.
        channel: Channel name.
        index: 1-based index within the channel.

    Returns:
        A name that HA slugifies back to ``<slug>_<channel>_<index>``.
    """
    return f"{area.name} {channel.replace('_', ' ').title()} {index}"


def _numeric_bounds(spec: ChannelSpec) -> tuple[float, float, float]:
    """Slider bounds and step for a numeric channel's knob.

    Args:
        spec: The channel being rendered.

    Returns:
        Tuple of ``(minimum, maximum, step)``.

    Raises:
        ValueError: If the channel is not numeric.
    """
    model = spec.numeric
    if model is None:
        raise ValueError("channel is not numeric")
    return model.bounds()


def _helpers(profile: Profile) -> dict[str, Any]:
    """Build the ``input_*`` helper sections that drive the mock sensors.

    Args:
        profile: The profile being rendered.

    Returns:
        Mapping of helper domain to its entity definitions, omitting domains
        the profile does not need.
    """
    booleans: dict[str, Any] = {}
    selects: dict[str, Any] = {}
    numbers: dict[str, Any] = {}
    buttons: dict[str, Any] = {}

    for area in profile.areas:
        for channel, count in area.channels.items():
            spec = CHANNELS[channel]
            domain = _knob_domain(spec)
            for index in range(1, count + 1):
                object_id = knob_id(area, channel, index)
                name = f"{area.name}: {channel} {index}"
                if domain == "input_number":
                    assert spec.numeric is not None
                    low, high, step = _numeric_bounds(spec)
                    numbers[object_id] = {
                        "name": name,
                        "min": low,
                        "max": high,
                        "step": step,
                        "initial": spec.numeric.empty_mean,
                        "mode": "box",
                    }
                elif domain == "input_button":
                    buttons[object_id] = {"name": name}
                elif spec.domain == "media_player":
                    selects[object_id] = {
                        "name": name,
                        "options": [*spec.active_states, "idle", spec.idle_state],
                        "initial": spec.idle_state,
                    }
                elif domain == "input_select":
                    # A channel whose states are words rather than on/off
                    # needs a picker, not a toggle.
                    selects[object_id] = {
                        "name": name,
                        "options": [
                            *spec.active_states,
                            spec.idle_state,
                            *spec.extra_states,
                        ],
                        "initial": spec.idle_state,
                    }
                else:
                    booleans[object_id] = {"name": name, "initial": "off"}
                fault = area.fault(channel, index)
                if fault in FAULTS_WITH_ONLINE:
                    # Offline starts off; one that drops out starts on.
                    booleans[online_knob(area, channel, index)] = {
                        "name": f"{name} online",
                        "initial": "off" if fault == FAULT_OFFLINE else "on",
                    }

    if profile.household is not None:
        # No initial, like the pause switch: the simulation sets them, and
        # a restart keeps what it last set.
        for person in profile.household.people:
            booleans[person_knob(person).split(".", 1)[1]] = {
                "name": f"Household: {person.name} home",
                "icon": "mdi:account",
            }
            if person.phone:
                booleans[phone_knob(person).split(".", 1)[1]] = {
                    "name": f"Household: {person.name}'s phone says home",
                    "icon": "mdi:cellphone",
                }
                selects[room_knob(person).split(".", 1)[1]] = {
                    "name": f"Household: {person.name}'s phone is in",
                    "options": [
                        *(area.name for area in profile.areas),
                        ROOM_UNKNOWN,
                        ROOM_AWAY,
                    ],
                    "initial": ROOM_UNKNOWN,
                    "icon": "mdi:map-marker",
                }
            knob = sleep_knob(person).split(".", 1)[1]
            if person.sleep_sensor == SLEEP_CONFIDENCE:
                numbers[knob] = {
                    "name": f"Household: {person.name} sleep confidence",
                    "min": 0,
                    "max": 100,
                    "step": 1,
                    "mode": "box",
                    "icon": "mdi:sleep",
                }
            elif person.sleep_sensor is not None:
                booleans[knob] = {
                    "name": f"Household: {person.name} asleep",
                    "icon": "mdi:sleep",
                }
        booleans[VACATION_KNOB.split(".", 1)[1]] = {
            "name": "Household: vacation mode",
            "icon": "mdi:airplane",
        }

    # The live simulation's pause switch (harness.simulate.PAUSE_SWITCH).
    # Off (a new helper's state) simulates; on leaves the sensors to be
    # moved by hand. No initial, so a pause survives restarts.
    booleans["harness_pause_simulation"] = {
        "name": "Harness: pause the simulated household",
        "icon": "mdi:pause-circle-outline",
    }

    sections: dict[str, Any] = {}
    if booleans:
        sections["input_boolean"] = booleans
    if selects:
        sections["input_select"] = selects
    if numbers:
        sections["input_number"] = numbers
    if buttons:
        sections["input_button"] = buttons
    return sections


def device_spec(profile: Profile) -> dict[str, Any]:
    """Every mock device and entity, for the ``harness_devices`` config entry.

    Each sensor is its own device unless its area groups it with others
    (``AreaSpec.devices``), and each device is placed in its area.

    Args:
        profile: The profile being rendered.

    Returns:
        ``{"devices": {key: device}, "entities": [entity, ...]}``, the
        entry's data.
    """
    devices: dict[str, dict[str, Any]] = {}
    entities: list[dict[str, Any]] = []
    for area in profile.areas:
        for channel, count in area.channels.items():
            spec = CHANNELS[channel]
            for index in range(1, count + 1):
                key = area.device_key(channel, index)
                given = area.metadata.get(f"{channel}:{index}", {})
                name = given.get("name") or _friendly(area, channel, index)
                model = DEVICE_MODELS[channel]
                if key in devices:
                    if model not in devices[key]["model"]:
                        devices[key]["model"] += f" + {model}"
                else:
                    shared = key != f"{area.slug}_{channel}_{index}"
                    devices[key] = {
                        "name": (
                            f"{area.name} Multisensor {key.rsplit('_', 1)[1]}"
                            if shared
                            else name
                        ),
                        "model": model,
                        "manufacturer": "Harness",
                        "area": area.name,
                    }
                entity: dict[str, Any] = {
                    "platform": spec.domain,
                    "entity_id": entity_id(area, channel, index),
                    "unique_id": f"{area.slug}_{channel}_{index}",
                    "name": name,
                    "device": key,
                    "knob": knob_entity(area, channel, index),
                }
                if device_class := given.get("device_class", spec.device_class):
                    entity["device_class"] = device_class
                if spec.unit:
                    entity["unit"] = spec.unit
                if spec.numeric is not None:
                    entity["decimals"] = spec.numeric.decimals
                if area.fault(channel, index) == FAULT_UNAVAILABLE_WHEN_OFF:
                    entity["unavailable_at"] = spec.idle_state
                if area.fault(channel, index) in FAULTS_WITH_ONLINE:
                    entity["online"] = (
                        f"input_boolean.{online_knob(area, channel, index)}"
                    )
                entities.append(entity)
    return {"devices": devices, "entities": entities}


def built_entities(profile: Profile) -> set[str]:
    """Every entity id a house has that an integration could be pointed at.

    The mock sensors, the helpers that move them, and the household's
    presence sensors.
    """
    found = {entity["entity_id"] for entity in device_spec(profile)["entities"]}
    for domain, helpers in _helpers(profile).items():
        found |= {f"{domain}.{object_id}" for object_id in helpers}
    if profile.household is not None:
        # Slow to import, and only a build that asks needs it.
        from homeassistant.util import slugify  # noqa: PLC0415

        found |= {
            f"binary_sensor.{slugify(sensor['name'])}"
            for sensor in _household_sensors(profile)
        }
    return found


def _template_entities(profile: Profile) -> list[dict[str, Any]]:
    """The household's template sensors: presence, phones, sleep.

    Args:
        profile: The profile being rendered.

    Returns:
        A list for the top-level ``template`` key, empty without a
        household.
    """
    if profile.household is None:
        return []
    binary = _household_sensors(profile)
    # Room trackers (as Bermuda's BLE area sensors give): which area each
    # phone is in.
    numeric: list[dict[str, Any]] = [
        {
            "name": f"{person.name} Area",
            "unique_id": f"person_{person.slug}_area",
            "state": f"{{{{ states('{room_knob(person)}') }}}}",
            # The room goes first as they leave, a little before the phone does.
            **_while_home(
                person, f" and not is_state('{room_knob(person)}', '{ROOM_AWAY}')"
            ),
        }
        for person in profile.household.people
        if person.phone
    ]
    for person in profile.household.people:
        if person.sleep_sensor == SLEEP_CONFIDENCE:
            numeric.append(
                {
                    "name": f"{person.name} Sleep Confidence",
                    "unique_id": f"person_{person.slug}_sleep_confidence",
                    "unit_of_measurement": "%",
                    "state_class": "measurement",
                    "state": f"{{{{ states('{sleep_knob(person)}') }}}}",
                }
            )
        elif person.sleep_sensor is not None:
            binary.append(
                {
                    "name": f"{person.name} Asleep",
                    "unique_id": f"person_{person.slug}_asleep",
                    "state": f"{{{{ states('{sleep_knob(person)}') }}}}",
                }
            )

    blocks: list[dict[str, Any]] = [{"binary_sensor": binary}]
    if numeric:
        blocks.append({"sensor": numeric})
    if trackers := _phone_trackers(profile):
        blocks.append({"device_tracker": trackers})
    return blocks


def _while_home(person: Person, also: str = "") -> dict[str, str]:
    """When a phone's entities are available, for one that drops off when away."""
    if not person.phone_unavailable_when_away:
        return {}
    return {"availability": f"{{{{ is_state('{phone_knob(person)}', 'on'){also} }}}}"}


def _phone_trackers(profile: Profile) -> list[dict[str, Any]]:
    """A template device tracker per phone, in the home zone while its helper is on."""
    assert profile.household is not None
    return [
        {
            "name": f"{person.name} Phone",
            "unique_id": f"person_{person.slug}_phone",
            "in_zones": (
                f"{{{{ ['zone.home'] if is_state('{phone_knob(person)}', 'on') "
                "else [] }}"
            ),
            **_while_home(person),
        }
        for person in profile.household.people
        if person.phone
    ]


def _people(profile: Profile) -> list[dict[str, Any]]:
    """Home Assistant persons for the household, each tracked by their phone.

    Someone without a phone gets a person with no trackers, which Home
    Assistant reports as ``unknown`` -- as a young child's would be.
    """
    assert profile.household is not None
    return [
        {
            "id": person.slug,
            "name": person.name,
            "device_trackers": [tracker_entity(person)] if person.phone else [],
        }
        for person in profile.household.people
    ]


def _household_sensors(profile: Profile) -> list[dict[str, Any]]:
    """Presence sensors for the household: each person, anyone, vacation.

    What a real home has from phones and a manual switch: who is home,
    whether anyone is, and the switch the family flips when they go away.
    The anyone-home sensor is worked out from the people, so it can't
    disagree with them.
    """
    assert profile.household is not None
    sensors: list[dict[str, Any]] = [
        {
            "name": f"{person.name} Home",
            "unique_id": f"person_{person.slug}_home",
            "device_class": "presence",
            "state": f"{{{{ states('{person_knob(person)}') }}}}",
        }
        for person in profile.household.people
    ]
    knobs = ", ".join(f"'{person_knob(p)}'" for p in profile.household.people)
    sensors.append(
        {
            "name": "Anyone Home",
            "unique_id": "household_anyone_home",
            "device_class": "presence",
            "state": f"{{{{ [{knobs}] | select('is_state', 'on') | list | count > 0 }}}}",
        }
    )
    sensors.append(
        {
            "name": "Vacation Mode",
            "unique_id": "household_vacation_mode",
            "state": f"{{{{ states('{VACATION_KNOB}') }}}}",
        }
    )
    return sensors


def _keep_days(days: int, until: datetime | None) -> int:
    """How many days the recorder keeps: the history, a week more, at least 30.

    The purge counts back from the real date, so a history that ends in the
    past (``--until``) is that much older by the time the purge looks at it.
    """
    age = 0
    if until is not None:
        age = max(0, ceil((datetime.now(UTC) - until).total_seconds() / 86400))
    return max(30, days + age + 7)


def build(
    profile: Profile | None,
    *,
    time_zone: str,
    frontend: bool,
    port: int,
    history_days: int = 0,
    history_until: datetime | None = None,
    domains: Iterable[str] = (),
    sections: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the full configuration for a profile.

    Args:
        profile: The profile to render, or ``None`` for plain Home Assistant.
        domains: The integrations installed in the instance, whose logs
            are kept at debug.
        time_zone: IANA time zone for the instance. Prior time slots are
            local-time based, so this is worth varying deliberately.
        frontend: Whether to load the frontend. It is needed to click through
            the UI and to reach onboarding, and costs a few seconds of boot.
        port: Port the instance listens on. Not written here -- since 2026.9
            an ``http:`` block is migrated into the HTTP config store as an
            unconfirmed trial that reverts after five minutes, so
            ``storage.write_http_config`` seeds it as the confirmed config
            instead. Kept as a parameter because the rendered header names
            the port, and to keep the two in one place.
        history_days: Days of history the instance is built with; the
            recorder keeps at least a week longer.
        history_until: Where that history ends, if not now. Home Assistant
            counts what to keep from the real date, so the recorder also
            keeps the days between there and now.
        sections: What the plugins add; ``profile_sections`` when not given.

    Returns:
        The configuration as a mapping ready to be dumped to YAML.
    """
    config: dict[str, Any] = {
        "homeassistant": {
            "name": f"Harness {profile.name}" if profile else "Harness",
            "time_zone": time_zone,
            "unit_system": "metric",
            "country": "GB",
            "currency": "GBP",
            # The household's sunrise and sunset come from the same place.
            "latitude": LATITUDE,
            "longitude": LONGITUDE,
            "elevation": 25,
        },
        # The recorder is not optional: backfill lives the history into it,
        # scoring reads it back, and an integration that learns from
        # history imports it through it.
        # Kept a week past the backfill, so its first night's purge leaves
        # all of it.
        "recorder": {
            "commit_interval": 1,
            "purge_keep_days": _keep_days(history_days, history_until),
        },
        "history": {},
        "logger": {
            "default": "warning",
            "logs": {debug_logger(domain): "debug" for domain in domains},
        },
    }
    if frontend:
        # Pulls in api, auth, config, onboarding, websocket_api and lovelace,
        # which is everything the harness client and a browsing dev need.
        config["frontend"] = {}
    else:
        config["api"] = {}
        config["auth"] = {}
        config["config"] = {}
        config["onboarding"] = {}
        config["websocket_api"] = {}

    if sections is None:
        sections = profile_sections(profile) if profile else {}
    merge(config, sections)
    return config


def profile_sections(profile: Profile) -> dict[str, Any]:
    """The configuration a profile's rooms and household need.

    Args:
        profile: The profile to render.

    Returns:
        The helpers behind the mock sensors, and the household's template
        entities and persons.
    """
    sections: dict[str, Any] = dict(_helpers(profile))
    if templates := _template_entities(profile):
        sections["template"] = templates
    if profile.household is not None:
        sections["person"] = _people(profile)
    return sections


def debug_logger(domain: str) -> str:
    """The logger a custom integration logs under."""
    return f"custom_components.{domain}"


def render(
    profile: Profile | None,
    *,
    time_zone: str,
    frontend: bool,
    port: int,
    history_days: int = 0,
    history_until: datetime | None = None,
    domains: Iterable[str] = (),
    sections: Mapping[str, Any] | None = None,
) -> str:
    """Render a profile's configuration as YAML text.

    Args:
        profile: The profile to render.
        time_zone: IANA time zone for the instance.
        frontend: Whether to load the frontend.
        port: Port to listen on.
        history_days: Days of history the instance is built with.
        history_until: Where that history ends, if not now.
        domains: The integrations installed, logged at debug.
        sections: What the plugins add; ``profile_sections`` when not given.

    Returns:
        The YAML document, with a header explaining where it came from.
    """
    config = build(
        profile,
        time_zone=time_zone,
        frontend=frontend,
        port=port,
        history_days=history_days,
        history_until=history_until,
        domains=domains,
        sections=sections,
    )
    body = yaml.safe_dump(config, sort_keys=False, default_flow_style=False, width=100)
    if profile is None:
        return (
            "# Generated by harness -- do not edit.\n"
            "# Plain Home Assistant, with no house.\n"
            f"# Listens on port {port}, pinned in .storage/http.\n\n"
        ) + body
    return (
        "# Generated by harness -- do not edit.\n"
        f"# Profile: {profile.name} ({profile.description})\n"
        f"# Listens on port {port}, pinned in .storage/http.\n"
        "#\n"
        "# Each mock sensor is an entity of the harness_devices integration that\n"
        "# mirrors an input helper. Flip the input_boolean / input_select /\n"
        "# input_number / input_button to move what the integration sees.\n\n"
    ) + body


@contextlib.contextmanager
def starting_with(config_dir: Path, helpers: Mapping[str, str]) -> Generator[None]:
    """Have an instance's helpers start in these states, while in this block.

    Most have a fixed state to start in, so without this a sensor that was on
    when Home Assistant stopped would come back off.
    """
    path = config_dir / "configuration.yaml"
    original = path.read_text(encoding="utf-8")
    config = yaml.safe_load(original)
    for entity, state in helpers.items():
        domain, name = entity.split(".", 1)
        if (helper := config.get(domain, {}).get(name)) is not None:
            helper["initial"] = float(state) if domain == "input_number" else state
    try:
        _ = path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        yield
    finally:
        _ = path.write_text(original, encoding="utf-8")


def helper_states(states: Iterable[tuple[str, str]]) -> dict[str, str]:
    """The helpers that keep a state, of every ``(entity, state)`` there is.

    A button doesn't: its state is only its last press.
    """
    return {
        entity: state
        for entity, state in states
        if entity.startswith(("input_boolean.", "input_number.", "input_select."))
        and state not in ("unavailable", "unknown")
    }
