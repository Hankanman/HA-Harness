"""Bermuda, without the Bluetooth: phones tracked to rooms.

``--with bermuda`` adds a stand-in for Bermuda BLE Trilateration beside the
integration under test, with a receiver in every room and each resident's
phone tracked. Both it and the ``bluetooth`` it needs are the harness's own
(``integration/``), so no adapter is needed or touched.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .. import mock_config, storage
from ..profiles import Profile
from . import BuildContext, Configured, Plugin, PluginError
from .devices import link_integration

if TYPE_CHECKING:
    from ..household import Person
    from ..instance import Instance

INTEGRATIONS = Path(__file__).resolve().parents[1] / "integration"

#: Metres from the middle of a room to its own receiver, and what each room
#: further away adds.
IN_ROOM = 2.0
PER_ROOM = 4.0

#: How many rooms away two rooms count as when nothing says how they join.
UNJOINED = 3

#: What "Restart in safe mode" leaves for Home Assistant's next start.
SAFE_MODE = "safe-mode"

DEFAULT_NOISE = 0.4


def address(kind: str, name: str) -> str:
    """A Bluetooth address for a phone or receiver, the same in every build.

    Locally administered, so it is no real maker's.
    """
    digest = hashlib.sha256(f"{kind}:{name}".encode()).digest()
    return ":".join(f"{byte:02x}" for byte in (0x02, *digest[:5]))


def rooms_apart(profile: Profile, start: str, end: str) -> int:
    """How many doorways are between two rooms."""
    if start == end:
        return 0
    links: dict[str, set[str]] = {area.slug: set() for area in profile.areas}
    pairs = [(area.slug, other) for area in profile.areas for other in area.adjacent]
    if profile.household is not None:
        pairs += profile.household.doors
    for a, b in pairs:
        links.setdefault(a, set()).add(b)
        links.setdefault(b, set()).add(a)
    seen, edge, apart = {start}, {start}, 0
    while edge:
        apart += 1
        edge = {step for here in edge for step in links[here]} - seen
        if end in edge:
            return apart
        seen |= edge
    return UNJOINED


def describe(profile: Profile, noise: float, seed: int = 0) -> dict[str, Any]:
    """The stand-in's config entry data for a house."""
    assert profile.household is not None
    receivers = [
        {
            "address": address("receiver", area.slug),
            "name": f"{area.name} Bluetooth",
            "area_id": area.slug,
            "area_name": area.name,
        }
        for area in profile.areas
    ]
    return {
        "phones": [
            {
                "address": address("phone", person.slug),
                "name": f"{person.name}'s Phone",
                "room": mock_config.room_knob(person),
            }
            for person in profile.household.people
            if person.phone
        ],
        "receivers": receivers,
        "areas": {area.name: area.slug for area in profile.areas},
        "away": mock_config.ROOM_AWAY,
        "metres": {
            area.slug: {
                receiver["address"]: IN_ROOM
                + PER_ROOM * rooms_apart(profile, area.slug, receiver["area_id"])
                for receiver in receivers
            }
            for area in profile.areas
        },
        "noise": noise,
        "seed": seed,
    }


def _noise(text: str) -> float:
    value = float(text)
    if not 0 <= value <= 2:
        raise argparse.ArgumentTypeError("from 0 to 2")
    return value


class Bermuda(Plugin):
    """The stand-in, installed from the harness itself."""

    name = "bermuda"
    domain = "bermuda"
    title = "Bermuda stand-in"

    def local_path(self, project: Path) -> Path | None:
        """The harness's own copy, wherever it runs."""
        del project
        return INTEGRATIONS / self.domain

    def add_build_arguments(self, parser: argparse.ArgumentParser) -> None:
        """How noisy the distances are."""
        _ = parser.add_argument(
            "--bermuda-noise",
            type=_noise,
            default=DEFAULT_NOISE,
            metavar="SPREAD",
            help="how far off the Bermuda stand-in's distances are: the spread of "
            f"their logarithm, 0 for exact (default: {DEFAULT_NOISE})",
        )

    def configure(self, context: BuildContext) -> Configured:
        """Add a receiver per room, and track every resident's phone.

        Raises:
            PluginError: If nobody in the house has a phone.
        """
        profile = context.profile
        if profile is None or profile.household is None:
            raise PluginError("bermuda needs a house with people in it")
        noise = context.options.get("bermuda_noise", DEFAULT_NOISE)
        data = describe(profile, noise, context.seed)
        if not data["phones"]:
            raise PluginError("bermuda needs someone with a phone")
        self.restore_code(context.config_dir)
        entry = storage.config_entry(
            self.domain,
            title="Bermuda",
            data=data,
            options={"configured_devices": [p["address"] for p in data["phones"]]},
        )
        receivers = [
            storage.config_entry(
                "bluetooth",
                title=receiver["name"],
                data={"area_name": receiver["area_name"]},
            )
            | {"unique_id": receiver["address"].upper()}
            for receiver in data["receivers"]
        ]
        return Configured(
            entries=[*receivers, entry], meta={"entry_id": entry["entry_id"]}
        )

    def after_create(self, instance: Instance, context: BuildContext) -> None:
        """Give each person their phone's tracker, as its owner would."""
        assert context.profile is not None
        path = instance.path / "configuration.yaml"
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        household = context.profile.household
        trackers = tracker_entities(household.people if household else ())
        for person in config.get("person", []):
            if person["id"] in trackers:
                person["device_trackers"].append(trackers[person["id"]])
        _ = path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    def restore_code(self, config_dir: Path) -> None:
        """Link the ``bluetooth`` it needs in place of Home Assistant's own."""
        link_integration(config_dir, INTEGRATIONS / "bluetooth")

    def before_start(self, config_dir: Path) -> None:
        """Make sure Home Assistant's own ``bluetooth`` can't be what starts.

        It would be if the link to the stand-in no longer led anywhere (the
        harness has moved, say), so that is made again, or in safe mode, which
        leaves every custom integration out.

        Raises:
            PluginError: If Home Assistant would start in safe mode.
        """
        if (config_dir / SAFE_MODE).exists():
            raise PluginError(
                "in safe mode Home Assistant would use this computer's real "
                f"Bluetooth, not the stand-in; delete {config_dir / SAFE_MODE} "
                "to start it normally"
            )
        self.restore_code(config_dir)


def tracker_entities(people: Iterable[Person]) -> dict[str, str]:
    """The entity id Home Assistant gives each phone's Bermuda tracker.

    By the person's id. Two people of one name are told apart by a number, in
    the order their phones are added.
    """
    from homeassistant.util import slugify  # noqa: PLC0415

    found: dict[str, str] = {}
    for person in people:
        if not person.phone:
            continue
        first = f"device_tracker.{slugify(f"{person.name}'s Phone Bermuda Tracker")}"
        entity, number = first, 1
        while entity in found.values():
            number += 1
            entity = f"{first}_{number}"
        found[person.slug] = entity
    return found


#: The plugin ``--with bermuda`` loads.
plugin = Bermuda()
