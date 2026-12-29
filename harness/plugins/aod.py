"""Area Occupancy Detection, as an integration the harness can set up.

``--with aod`` puts Area Occupancy Detection in the house: a checkout of it
(``aod@local``, the default when the harness runs inside one), its newest
release (``aod@latest``), the newest pre-release (``aod@pre``) or any
release by tag. It is configured for the profile before the first start --
one area per profile area, each pointed at that area's mock sensors, the
household's people set up for sleep detection -- so it lives the backfilled
history like any other part of the house, and ``score`` grades its
Occupancy Status against the truth.

That makes it a ready-made occupancy source for anyone building an
integration that reacts to rooms being used: install it next to yours and
build on its ``binary_sensor.<area>_occupancy_status``.

This module doesn't import Area Occupancy Detection: the config keys it
writes are spelled out below, because a release downloaded into an instance
is not importable from here. They are the integration's documented config
surface, which only ever changes with an entry version bump, so the entry
versions this writes are listed too and anything else is refused rather
than half-configured. Area Occupancy Detection's own tests hold these keys
to its constants.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import re
from typing import Any

from .. import mock_config, storage
from ..profiles import (
    AreaSpec,
    Profile,
    area_entities,
    fitted_entities,
    shared_entities,
)
from ..timeline import VACATION_SENSOR
from . import BuildContext, Configured, Plugin, PluginError, aod_tracker

DOMAIN = "area_occupancy"
TITLE = "Area Occupancy Detection"

#: Entry versions whose shape this module writes: 20 (2026.11) and 21 (Wasp
#: in Box 2.0, 2026.12). The keys below exist in both; v21 reads the
#: ``wasp_enabled`` an area is seeded with as its closed-door hold.
SEED_VERSIONS = range(20, 22)

#: The area subentry type.
SUBENTRY_TYPE_AREA = "area"

#: Area config keys.
CONF_AREA_ID = "area_id"
CONF_PURPOSE = "purpose"
CONF_THRESHOLD = "threshold"
CONF_DECAY_ENABLED = "decay_enabled"
CONF_DECAY_HALF_LIFE = "decay_half_life"
CONF_ADJACENT_AREAS = "adjacent_areas"
CONF_WASP_ENABLED = "wasp_enabled"

#: Integration-wide option keys.
CONF_PEOPLE = "people"
CONF_PERSON_ENTITY = "person_entity"
CONF_PERSON_SLEEP_SENSORS = "sleep_sensors"
CONF_PERSON_SLEEP_AREA = "sleep_area_id"
CONF_PERSON_CONFIDENCE_THRESHOLD = "confidence_threshold"
CONF_AWAY_MODE_ENTITY = "away_mode_entity"

#: The area config section each mock sensor channel is listed in. PIR and
#: mmWave share one: both are motion sensors.
SECTIONS: dict[str, str] = {
    "motion": "motion_sensors",
    "mmwave": "motion_sensors",
    "mmwave_slow": "motion_sensors",
    "mmwave_steady": "motion_sensors",
    "media": "media_devices",
    "appliance": "appliances",
    # A PC in use is a presence channel that covers only part of a stay.
    "desk": "motion_sensors",
    "bed_pad": "motion_sensors",
    "sofa": "motion_sensors",
    "chair": "motion_sensors",
    "toilet_seat": "motion_sensors",
    "door": "door_sensors",
    "window": "window_sensors",
    "custom_binary": "custom_binary_sensors",
    "custom_numeric": "custom_numeric_sensors",
    "temperature": "temperature_sensors",
    "humidity": "humidity_sensors",
    "illuminance": "illuminance_sensors",
    "co2": "co2_sensors",
    "lock": "lock_sensors",
    "cover": "cover_sensors",
    "button": "button_sensors",
    "power": "power_sensors",
    "wifi_clients": "wifi_clients_sensors",
}

#: Every area's occupancy threshold, in percent: the integration's default,
#: written so the seeded entry says it.
THRESHOLD = 50.0

#: Decay on, at the purpose's own half-life: 0 means "use the purpose's",
#: the sentinel that has regressed more than once, so seeds keep it in play.
DECAY_ENABLED = True
DECAY_HALF_LIFE = 0

#: Purposes whose areas get Wasp in Box: the bathroom, whose door closes
#: on whoever is in there.
WASP_PURPOSES = frozenset({"bathroom"})

#: What a house can ask of it, under ``integrations.aod``.
HOUSE_AWAY_ENTITY = "away_entity"
HOUSE_KEYS = frozenset({HOUSE_AWAY_ENTITY})

#: Profiles whose away mode is wired to the household's vacation switch,
#: unless they name another entity.
AWAY_MODE_PROFILES = frozenset({"family"})

#: Each person's sleep confidence threshold, the integration's default.
SLEEP_CONFIDENCE_THRESHOLD = 75


def code_entry_version(code_dir: Path) -> tuple[int, int]:
    """The entry version an installed copy of the integration writes.

    Read from its ``const.py`` as text: the code may be a release that this
    process can't import.

    Args:
        code_dir: The installed ``custom_components/area_occupancy``.

    Returns:
        ``(CONF_VERSION, CONF_VERSION_MINOR)``.

    Raises:
        PluginError: If ``const.py`` has no ``CONF_VERSION``.
    """
    source = (code_dir / "const.py").read_text(encoding="utf-8")

    def constant(name: str) -> int | None:
        match = re.search(rf"^{name}(?::\s*\w+)?\s*=\s*(\d+)", source, re.MULTILINE)
        return int(match.group(1)) if match else None

    version = constant("CONF_VERSION")
    if version is None:
        raise PluginError(f"no CONF_VERSION in {code_dir / 'const.py'}")
    return version, constant("CONF_VERSION_MINOR") or 0


def area_config(area: AreaSpec, profile: Profile) -> dict[str, Any]:
    """The stored configuration for one area.

    Only the keys a profile decides are written. Everything else is left
    absent so the integration's own defaults apply, which is both closer to
    a hand-configured entry and a standing test that those defaults hold.

    Args:
        area: The area to render.
        profile: The profile it belongs to, used to filter adjacency down to
            areas that exist.

    Returns:
        The area's configuration mapping.

    Raises:
        PluginError: If the area has a sensor channel the integration has no
            section for (a channel added to the harness and not here).
    """
    config: dict[str, Any] = {
        CONF_AREA_ID: area.slug,
        CONF_PURPOSE: area.purpose,
        CONF_THRESHOLD: THRESHOLD,
        CONF_DECAY_ENABLED: DECAY_ENABLED,
        CONF_DECAY_HALF_LIFE: DECAY_HALF_LIFE,
    }

    known = {other.slug for other in profile.areas}
    if adjacent := [slug for slug in area.adjacent if slug in known]:
        config[CONF_ADJACENT_AREAS] = adjacent

    for channel, entities in area_entities(area).items():
        if channel not in SECTIONS:
            raise PluginError(
                f"{TITLE} has no config section for the {channel!r} sensors "
                f"in {area.slug}; add one to harness.plugins.aod.SECTIONS"
            )
        config.setdefault(SECTIONS[channel], []).extend(entities)
    for channel, entities in shared_entities(profile, area).items():
        config.setdefault(SECTIONS[channel], []).extend(entities)

    if area.purpose in WASP_PURPOSES:
        config[CONF_WASP_ENABLED] = True

    return config


#: What the integration lets away mode follow.
AWAY_DOMAINS = frozenset({"binary_sensor", "input_boolean", "switch"})


def away_entity(profile: Profile) -> str | None:
    """The entity away mode follows in a house, if any.

    ``integrations.aod.away_entity`` names it, as an entity id or as a room's
    sensor (``lounge.custom_binary_1``).

    Raises:
        PluginError: If the house asks for something this plugin doesn't
            know, or names an entity it doesn't build.
    """
    wanted = profile.integrations.get("aod", {})
    if unknown := set(wanted) - HOUSE_KEYS:
        raise PluginError(
            f"integrations.aod: unknown {', '.join(sorted(map(str, unknown)))} "
            f"(it takes {', '.join(sorted(HOUSE_KEYS))})"
        )
    if HOUSE_AWAY_ENTITY not in wanted:
        family = profile.name in AWAY_MODE_PROFILES and profile.household is not None
        return VACATION_SENSOR if family else None
    name = str(wanted[HOUSE_AWAY_ENTITY])
    found = _built(profile, name)
    if found is None:
        raise PluginError(
            f"integrations.aod.{HOUSE_AWAY_ENTITY}: the house has no {name!r} (an "
            "entity id, or a room's sensor like lounge.custom_binary_1)"
        )
    if found.split(".", 1)[0] not in AWAY_DOMAINS:
        raise PluginError(
            f"integrations.aod.{HOUSE_AWAY_ENTITY}: away mode can't follow {found}, "
            f"only something that is on or off ({', '.join(sorted(AWAY_DOMAINS))})"
        )
    # Left out (``--without``): then it follows nothing.
    left_out = {
        entity
        for area in profile.areas
        for channel, entities in fitted_entities(area).items()
        for entity in entities
        if entity not in area_entities(area).get(channel, [])
    }
    return None if found in left_out else found


def _built(profile: Profile, name: str) -> str | None:
    """The entity a house builds under this id, or as this sensor of a room."""
    room, _, sensor = name.partition(".")
    for area in profile.areas:
        if area.slug == room:
            for channel, entities in fitted_entities(area).items():
                for index, entity in enumerate(entities, start=1):
                    if sensor == f"{channel}_{index}":
                        return entity
    if name in mock_config.built_entities(profile):
        return name
    return None


def entry_options(profile: Profile) -> dict[str, Any]:
    """The entry's integration-wide options a profile decides.

    A household's people are configured for sleep detection, each with
    their person entity, their sleep sensor and the area they sleep in --
    for everyone whose bedroom the profile has an area for. Away mode gets
    ``away_entity``.

    Args:
        profile: The profile being seeded.

    Returns:
        The options mapping.
    """
    options: dict[str, Any] = {}
    if away := away_entity(profile):
        options[CONF_AWAY_MODE_ENTITY] = away
    if profile.household is None:
        return options
    areas = {area.slug for area in profile.areas}
    people = [
        {
            CONF_PERSON_ENTITY: mock_config.person_entity(person),
            CONF_PERSON_SLEEP_SENSORS: [mock_config.sleep_entity(person)],
            CONF_PERSON_SLEEP_AREA: person.bedroom,
            CONF_PERSON_CONFIDENCE_THRESHOLD: SLEEP_CONFIDENCE_THRESHOLD,
        }
        for person in profile.household.people
        if person.sleep_sensor is not None and person.bedroom in areas
    ]
    if people:
        options[CONF_PEOPLE] = people
    return options


def config_entry(profile: Profile, *, version: int, minor: int) -> dict[str, Any]:
    """The integration's config entry for a profile: one subentry per area.

    Args:
        profile: The profile being seeded.
        version: The entry version to stamp it with.
        minor: The entry minor version.

    Returns:
        The entry, for ``storage.write_config_entries``.
    """
    return storage.config_entry(
        DOMAIN,
        title=TITLE,
        options=entry_options(profile),
        subentries=[
            storage.subentry(
                SUBENTRY_TYPE_AREA,
                title=area.name,
                data=area_config(area, profile),
                unique_id=area.slug,
            )
            for area in profile.areas
        ],
        version=version,
        minor_version=minor,
    )


def occupancy_status(area_slug: str) -> str:
    """The entity id of an area's Occupancy Status."""
    return f"binary_sensor.{area_slug}_occupancy_status"


class AodPlugin(Plugin):
    """Area Occupancy Detection: seeded for the profile, scored per area."""

    name = "aod"
    domain = DOMAIN
    title = TITLE
    github = "Hankanman/Area-Occupancy-Detection"
    release_asset = "area_occupancy.zip"

    def add_commands(self, subparsers: Any, available: Mapping[str, Plugin]) -> None:
        """Add ``aod``, to read its room tracker."""
        aod_tracker.add_commands(subparsers)

    def configure(self, context: BuildContext) -> Configured:
        """Seed the entry at the version the installed code writes.

        Raises:
            PluginError: If that version's shape is not one this writes.
        """
        version, minor = code_entry_version(context.code_dir)
        if version not in SEED_VERSIONS:
            raise PluginError(
                f"the installed {TITLE} writes v{version} config entries; the "
                f"harness seeds v{SEED_VERSIONS.start}-v{SEED_VERSIONS.stop - 1}. "
                "Use a release from 2026.11 on, or update the harness."
            )
        entry = config_entry(context.profile, version=version, minor=minor)
        return Configured(
            entries=[entry],
            meta={"entry_id": entry["entry_id"], "entry_version": version},
        )

    def occupancy_entity(self, area_slug: str) -> str | None:
        """Each area's Occupancy Status."""
        return occupancy_status(area_slug)

    def wait_until_ready(self, instance: Any, meta: Mapping[str, Any]) -> str:
        """Wait for the seeded entry to finish setting up."""
        entry = instance.wait_for_config_entry(DOMAIN, meta.get("entry_id"))
        return f"config entry {entry.get('state')}"


#: The plugin ``--with aod`` loads.
plugin = AodPlugin()
