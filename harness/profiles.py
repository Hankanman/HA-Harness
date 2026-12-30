"""Declarative descriptions of the instances the harness can build.

A profile is the single source of truth for one throwaway instance: which
areas exist, which mock sensors each area has, and how those sensors behave
relative to occupancy. Every other module derives its output from it --
``mock_config`` renders the entities and devices, ``storage`` writes the
areas and floors, ``history`` synthesises sensor histories that match the
declared correlations, and a plugin (``harness.plugins``) points its
integration at the sensors. Change a profile and all of them follow.

Nothing here belongs to an integration: a profile describes a house, its
sensors and the people living in it. ``purpose`` names what a room is for
(``sleeping``, ``food_prep``, ``bathroom`` ...), which the household and the
environment use to decide who goes there and what the air does.

A profile with a ``household`` is lived in by people (``household/``):
areas are occupied by whoever is in them, so the house empties when
everyone is out, sleep is quiet, and doors open as people pass. A profile
without one gives each area its own routine chain, the original model.
"""

from __future__ import annotations

from pathlib import Path

from .house import (
    APPLIANCE_DISHWASHER,
    APPLIANCE_DRYER,
    APPLIANCE_HOB,
    APPLIANCE_KETTLE,
    APPLIANCE_LAMP,
    APPLIANCE_OVEN,
    APPLIANCE_SCREEN,
    APPLIANCE_WASHER,
    CHANNELS,
    FAULT_DROPOUTS,
    FAULT_FLAPPING,
    FAULT_LOSES_PRESENCE,
    FAULT_OFFLINE,
    FAULT_SILENT,
    FAULT_STICKS_RARELY,
    FAULT_STUCK,
    FAULT_TIMER,
    FAULT_UNAVAILABLE_WHEN_OFF,
    FAULTS_WITH_ONLINE,
    FLOORS,
    MODEL_APPLIANCE,
    MODEL_BUTTON,
    MODEL_CHAIN,
    MODEL_CO2,
    MODEL_COVER,
    MODEL_DESK,
    MODEL_DOOR,
    MODEL_HUMIDITY,
    MODEL_LIGHT,
    MODEL_LOCK,
    MODEL_MEDIA,
    MODEL_MMWAVE,
    MODEL_PAD,
    MODEL_PIR,
    MODEL_POWER,
    MODEL_SEAT,
    MODEL_TEMPERATURE,
    MODEL_WIFI,
    PULSE_CROSSING,
    PULSE_ENTRY,
    TIMER_SPANS,
    AreaSpec,
    ChannelSpec,
    Fault,
    NumericModel,
    OccupancySpec,
    Profile,
    Room,
    area_entities,
    entity_id,
    fitted_entities,
    in_bed_awake,
    leave_out,
    shared_entities,
    with_area,
)
from .house.bundled import PROFILES
from .house.loader import load_directory, load_profile
from .house.routine import ProfileError

__all__ = [
    "APPLIANCE_DISHWASHER",
    "APPLIANCE_DRYER",
    "APPLIANCE_HOB",
    "APPLIANCE_KETTLE",
    "APPLIANCE_LAMP",
    "APPLIANCE_OVEN",
    "APPLIANCE_SCREEN",
    "APPLIANCE_WASHER",
    "CHANNELS",
    "DEFAULT_PROFILE",
    "FAULTS_WITH_ONLINE",
    "FAULT_DROPOUTS",
    "FAULT_FLAPPING",
    "FAULT_LOSES_PRESENCE",
    "FAULT_OFFLINE",
    "FAULT_SILENT",
    "FAULT_STICKS_RARELY",
    "FAULT_STUCK",
    "FAULT_TIMER",
    "FAULT_UNAVAILABLE_WHEN_OFF",
    "FLOORS",
    "MODEL_APPLIANCE",
    "MODEL_BUTTON",
    "MODEL_CHAIN",
    "MODEL_CO2",
    "MODEL_COVER",
    "MODEL_DESK",
    "MODEL_DOOR",
    "MODEL_HUMIDITY",
    "MODEL_LIGHT",
    "MODEL_LOCK",
    "MODEL_MEDIA",
    "MODEL_MMWAVE",
    "MODEL_PAD",
    "MODEL_PIR",
    "MODEL_POWER",
    "MODEL_SEAT",
    "MODEL_TEMPERATURE",
    "MODEL_WIFI",
    "PROFILES",
    "PULSE_CROSSING",
    "PULSE_ENTRY",
    "TIMER_SPANS",
    "AreaSpec",
    "ChannelSpec",
    "Fault",
    "NumericModel",
    "OccupancySpec",
    "Profile",
    "ProfileError",
    "Room",
    "area_entities",
    "entity_id",
    "fitted_entities",
    "get_profile",
    "in_bed_awake",
    "leave_out",
    "register_directory",
    "resolve_profile",
    "shared_entities",
    "with_area",
]

DEFAULT_PROFILE = "family"


def resolve_profile(reference: str) -> Profile:
    """A profile by name, or from a file.

    Args:
        reference: A profile name, or the path of a ``.yaml`` profile file.

    Returns:
        The profile.

    Raises:
        ProfileError: If the file can't be used.
        SystemExit: If it is a name no profile has.
    """
    if reference.lower().endswith((".yaml", ".yml")):
        return load_profile(Path(reference))
    return get_profile(reference)


def register_directory(directory: Path, *, problems: list[str] | None = None) -> None:
    """Offer the profile files in a folder to ``--profile``, by name.

    Args:
        directory: The folder.
        problems: When given, a file that can't be used is skipped and its
            error added here, rather than stopping at it.

    Raises:
        ProfileError: If one can't be used, or reuses another profile's
            name, and ``problems`` is not given.
    """
    for profile in load_directory(directory, problems=problems).values():
        if PROFILES.setdefault(profile.name, profile) != profile:
            message = f"{directory}: there is already a profile {profile.name!r}"
            if problems is None:
                raise ProfileError(message)
            problems.append(message)


def get_profile(name: str) -> Profile:
    """Look up a profile by name.

    Args:
        name: Profile name.

    Returns:
        The matching profile.

    Raises:
        SystemExit: If the name is not a known profile, with the list of
            names that are.
    """
    try:
        return PROFILES[name]
    except KeyError:
        known = ", ".join(sorted(PROFILES))
        raise SystemExit(f"unknown profile {name!r}; available: {known}") from None
