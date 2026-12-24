"""Reading Area Occupancy Detection's room tracker: ``harness aod ...``.

The tracker decides whether a room is occupied once it has enough history.
These commands say whether it is in charge of each room yet, what it took each
sensor for, and what it has learned about them, and compare two such answers.

What the integration's diagnostics hold is read from there, because they are
meant to be read. The learned emissions aren't in them, so those come from its
private store. That may change shape in any release, so what is read is checked,
and refused if it isn't what this module knows.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Iterator, Mapping, Sequence
import json
from pathlib import Path
import sys
from typing import Any, cast

from .. import cli
from ..client import ApiError
from ..instance import Instance
from . import PluginError

TRACKER = "tracker"
EMISSIONS = "emissions"

#: The tracker's states, in the order its tables have them.
STATES = ("active", "still", "empty", "phantom")
#: Its tables' other two indexes: the time of day, and what the sensor said a
#: moment before.
TIMES = ("day", "night")
PREVIOUS = ("was_off", "was_on")

#: Changes smaller than this aren't shown by ``diff``.
MIN_CHANGE = 0.005


def _entry_id(instance: Instance) -> str:
    """The integration's config entry in an instance.

    Raises:
        PluginError: If it isn't installed there.
    """
    notes = instance.integrations.get("aod")
    if notes is None or not notes.get("entry_id"):
        raise PluginError(f"{instance.path} was not built --with aod")
    return str(notes["entry_id"])


def _dump(kind: str, instance: Instance, areas: dict[str, Any]) -> dict[str, Any]:
    """What a command found, labelled so that two can be compared later."""
    return {
        "kind": kind,
        "instance": instance.path.name,
        "version": instance.integrations["aod"].get("version"),
        "areas": areas,
    }


def _pick(
    areas: dict[str, Any], wanted: str | None, slugs: Mapping[str, str]
) -> dict[str, Any]:
    """All the areas, or the one asked for by slug or name.

    Raises:
        PluginError: If there is no such area.
    """
    if wanted is None:
        return areas
    name = slugs.get(wanted, wanted)
    if name not in areas:
        raise PluginError(f"no area {wanted!r} (there are {', '.join(areas)})")
    return {name: areas[name]}


def read_tracker(instance: Instance) -> dict[str, Any]:
    """Each area's tracker, from a running instance's diagnostics.

    Raises:
        PluginError: If the diagnostics can't be had, or hold no areas.
    """
    entry = _entry_id(instance)
    if not instance.is_running():
        raise PluginError(
            f"{instance.path} is not running, and the tracker's state is read from "
            "its diagnostics; start it first"
        )
    try:
        found = instance.client().get(f"/api/diagnostics/config_entry/{entry}")
    except ApiError as err:
        raise PluginError(f"no diagnostics from {instance.path}: {err}") from err
    areas = found.get("data", {}).get("areas")
    if not isinstance(areas, list) or not areas:
        raise PluginError("the diagnostics have no areas; this release is not known")
    read: dict[str, Any] = {}
    for area in cast("list[dict[str, Any]]", areas):
        current = area.get("current", {})
        if "current_error" in area:
            raise PluginError(f"{area.get('area_name')}: {area['current_error']}")
        tracker = dict(current.get("room_tracker") or {})
        kinds = current.get("sensor_kinds", {})
        channels = tracker.pop("channels", {})
        read[str(area["area_name"])] = {
            **tracker,
            "sensors": {
                entity: {"kind": kind, "why": kinds.get(entity, {}).get("why")}
                for entity, kind in channels.items()
            },
        }
    return read


def _table(values: Any, where: str) -> dict[str, dict[str, dict[str, float]]]:
    """One sensor's learned table, by state, time and what it said before.

    Raises:
        PluginError: If it isn't the shape this module knows.
    """

    def chance(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{value!r} is not a number")
        if not 0 <= value <= 1:  # nor is NaN
            raise ValueError(f"{value!r} is not a probability")
        return float(value)

    try:
        named = {
            state: {
                time: {
                    before: chance(p) for before, p in zip(PREVIOUS, pair, strict=True)
                }
                for time, pair in zip(TIMES, times, strict=True)
            }
            for state, times in zip(STATES, values, strict=True)
        }
    except (TypeError, ValueError) as err:
        raise PluginError(
            f"{where}: this release stores its emissions in a shape the harness "
            f"doesn't know ({err})"
        ) from err
    return named


def read_emissions(instance: Instance) -> dict[str, Any]:
    """Each area's learned emissions, from the integration's store.

    An area it hasn't fitted yet has no ``sensors``.

    Raises:
        PluginError: If there is no store, or it isn't as expected.
    """
    entry = _entry_id(instance)
    path = instance.path / ".storage" / f"area_occupancy.room_tracker.{entry}"
    try:
        areas = json.loads(path.read_text(encoding="utf-8"))["data"]
    except FileNotFoundError:
        raise PluginError(
            f"{instance.path} has no room tracker store yet: it is written once the "
            "instance has run for a while, or has stopped"
        ) from None
    except (ValueError, KeyError, TypeError) as err:
        raise PluginError(f"{path}: not a store this module knows ({err!r})") from err
    if not isinstance(areas, dict):
        raise PluginError(f"{path}: not a store this module knows (it has no areas)")
    read: dict[str, Any] = {}
    for name, state in cast("dict[str, Any]", areas).items():
        try:
            channels, kinds = state["channels"], state["kinds"]
            params = cast("dict[str, Any]", state["params"] or {})
            tables = cast("list[Any]", params.get("emissions") or [])
            sensors = {
                entity: {
                    "kind": kind,
                    "p_on": _table(table, f"{name}, {entity}"),
                }
                for entity, kind, table in cast(
                    "Iterable[tuple[str, str, Any]]",
                    zip(channels, kinds, tables, strict=True) if tables else (),
                )
            }
            read[name] = {
                "group": state["group"],
                "fitted_at": state["fitted_at"],
                "sensors": sensors,
            }
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            raise PluginError(
                f"{name}: this release stores its tracker in a shape the harness "
                f"doesn't know ({err!r})"
            ) from err
    return read


# -- comparing two dumps ----------------------------------------------------


def _leaves(
    value: Any, at: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every value in a dump, with the keys that lead to it.

    Something empty has none: it shows once it has something in it.
    """
    if isinstance(value, Mapping):
        for key, inner in cast("Mapping[str, Any]", value).items():
            yield from _leaves(inner, (*at, str(key)))
    else:
        yield at, value


def _same(a: Any, b: Any, min_change: float) -> bool:
    """Whether two values are equal, or numbers too close to tell apart."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b or abs(b - a) < min_change
    return a == b


def differences(
    before: Mapping[str, Any], after: Mapping[str, Any], *, min_change: float
) -> list[tuple[str, tuple[str, ...], Any, Any]]:
    """What changed between two dumps, as ``(area, keys, before, after)``.

    Numbers count once they differ by ``min_change``. Something only one of
    them has is ``None`` in the other, and an area only one of them has is a
    single change, ``in this file``.

    Raises:
        PluginError: If they aren't two dumps of the same kind.
    """
    kind = before.get("kind")
    if kind not in (TRACKER, EMISSIONS) or after.get("kind") != kind:
        raise PluginError(
            "compare two files saved by the same command, `aod tracker --json` or "
            "`aod emissions --json`"
        )
    found: list[tuple[str, tuple[str, ...], Any, Any]] = []
    for area in dict.fromkeys((*before["areas"], *after["areas"])):
        had, has = area in before["areas"], area in after["areas"]
        if had != has:
            found.append((area, ("in this file",), had, has))
            continue
        old: dict[tuple[str, ...], Any] = dict(_leaves(before["areas"][area]))
        new: dict[tuple[str, ...], Any] = dict(_leaves(after["areas"][area]))
        for at in dict.fromkeys((*old, *new)):
            a, b = old.get(at), new.get(at)
            if not _same(a, b, min_change):
                found.append((area, at, a, b))
    return found


# -- as text ----------------------------------------------------------------


def _percent(value: Any) -> str:
    return "-" if value is None else f"{value:.1%}"


def format_tracker(areas: Mapping[str, Any]) -> str:
    """Each area's tracker, for reading."""
    lines: list[str] = []
    for name, area in areas.items():
        if "engaged" not in area:
            lines.append(f"{name}: no tracker")
            continue
        engaged = "engaged" if area["engaged"] else "not engaged"
        if area["engaged"] and not area.get("in_use", True):
            engaged += ", but not in use"
        reason = f": {area['reason']}" if area.get("reason") else ""
        lines.append(f"{name}: {engaged}{reason}")
        lines.append(
            f"  group {area.get('group')}, {area.get('history_days')} days of history; "
            f"on at {_percent(area.get('on_threshold'))}, "
            f"clear at {_percent(area.get('clear_threshold'))}, "
            f"now {_percent(area.get('probability'))}"
        )
        for entity, sensor in area["sensors"].items():
            partial = " (part of the room)" if entity in area.get("partial", {}) else ""
            why = f": {sensor['why']}" if sensor.get("why") else ""
            lines.append(f"  {entity}  {sensor['kind']}{partial}{why}")
    return "\n".join(lines)


def format_emissions(areas: Mapping[str, Any]) -> str:
    """Each sensor's chance of being on, by what the room is doing."""
    columns = [(time, before) for time in TIMES for before in PREVIOUS]
    head = "".join(f"{f'{t}, {b[4:]}':>12}" for t, b in columns)
    lines = ["P(on), by day or night and what the sensor said a moment before"]
    for name, area in areas.items():
        lines += ["", f"{name} ({area['group']})"]
        if not area["sensors"]:
            lines.append("  nothing learned yet")
        for entity, sensor in area["sensors"].items():
            lines.append(f"  {entity} ({sensor['kind']})")
            lines.append(f"    {'':8}{head}")
            lines += [
                f"    {state:8}"
                + "".join(f"{times[time][before]:12.4f}" for time, before in columns)
                for state, times in sensor["p_on"].items()
            ]
    return "\n".join(lines)


def format_differences(
    found: Sequence[tuple[str, tuple[str, ...], Any, Any]],
) -> str:
    """The changes, by area."""

    def show(value: Any) -> str:
        return f"{value:.4g}" if isinstance(value, float) else json.dumps(value)

    lines: list[str] = []
    last = None
    for area, at, before, after in found:
        if area != last:
            lines.append(area)
            last = area
        lines.append(f"  {' '.join(at)}: {show(before)} -> {show(after)}")
    return "\n".join(lines) or "no differences"


# -- the commands -----------------------------------------------------------


def _show(args: argparse.Namespace) -> None:
    instance = Instance.load(cli.instance_path(args))
    kind = args.aod_command
    areas = read_tracker(instance) if kind == TRACKER else read_emissions(instance)
    slugs = {area.slug: area.name for area in instance.profile.areas}
    areas = _pick(areas, args.area, slugs)
    if args.json:
        print(json.dumps(_dump(kind, instance, areas), indent=2))
    else:
        print(format_tracker(areas) if kind == TRACKER else format_emissions(areas))


def _load(path: str) -> dict[str, Any]:
    def refuse(name: str) -> None:
        raise ValueError(f"{name} is not a number")

    try:
        found = json.loads(
            Path(path).read_text(encoding="utf-8"), parse_constant=refuse
        )
    except ValueError as err:
        raise PluginError(f"{path}: not JSON ({err})") from err
    if not isinstance(found, dict) or not isinstance(
        cast("dict[str, Any]", found).get("areas"), dict
    ):
        raise PluginError(f"{path}: not saved by `aod tracker` or `aod emissions`")
    return cast("dict[str, Any]", found)


def _diff(args: argparse.Namespace) -> None:
    before, after = _load(args.before), _load(args.after)
    found = differences(before, after, min_change=args.min_change)
    if args.json:
        rows = [
            {"area": area, "at": list(at), "before": a, "after": b}
            for area, at, a, b in found
        ]
        print(json.dumps(rows, indent=2))
    else:
        print(format_differences(found))


def _run(args: argparse.Namespace) -> int:
    """Run one of the commands, telling an expected failure in one line."""
    try:
        if args.aod_command == "diff":
            _diff(args)
        else:
            _show(args)
    except (RuntimeError, OSError) as err:
        print(f"{cli.colour('error', cli.RED)}: {err}", file=sys.stderr)
        return 2
    return 0


def add_commands(subparsers: Any) -> None:
    """Add ``harness aod tracker``, ``emissions`` and ``diff``."""
    parser = subparsers.add_parser(
        "aod",
        help="read what Area Occupancy Detection's room tracker has made of a house",
    )
    commands = parser.add_subparsers(dest="aod_command", required=True)
    for name, text in (
        (TRACKER, "whether each area's tracker is engaged, and its sensors' kinds"),
        (EMISSIONS, "how often it has learned each sensor is on, by room state"),
    ):
        show = commands.add_parser(name, help=text)
        cli.add_target_arguments(show)
        show.add_argument(
            "--area", default=None, help="only this area, by slug or name"
        )
        show.add_argument("--json", action="store_true", help="print JSON, for diff")
        show.set_defaults(func=_run)
    diff = commands.add_parser("diff", help="what changed between two saved dumps")
    diff.add_argument("before", metavar="BEFORE.json")
    diff.add_argument("after", metavar="AFTER.json")
    diff.add_argument(
        "--min-change",
        type=cli.positive_float,
        default=MIN_CHANGE,
        help=f"leave out numbers that moved by less than this (default: {MIN_CHANGE})",
    )
    diff.add_argument("--json", action="store_true", help="print JSON")
    diff.set_defaults(func=_run)
