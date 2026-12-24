"""Putting the command line together, and running it."""

from __future__ import annotations

import argparse
import sys

from .. import plugins
from ..client import ApiError
from ..instance import InstanceError
from ..plugins import Plugin, PluginError
from ..profiles import ProfileError, register_directory
from ..snapshots import SnapshotError
from .arguments import (
    _add_simulate_argument,
    add_build_arguments,
    add_target_arguments,
    port_number,
    positive_float,
    project,
)
from .commands import (
    cmd_destroy,
    cmd_info,
    cmd_new,
    cmd_plugins,
    cmd_restore,
    cmd_scaffold,
    cmd_snapshot,
    cmd_snapshots,
    cmd_start,
    cmd_stop,
    cmd_swap,
    cmd_tui,
)
from .output import PROG, RED, YELLOW, colour

type Subparsers = argparse._SubParsersAction[argparse.ArgumentParser]  # noqa: SLF001


def _add_new(
    subparsers: Subparsers, available: dict[str, Plugin]
) -> argparse.ArgumentParser:
    """``new``."""
    new = subparsers.add_parser("new", help="create an instance and start it")
    add_target_arguments(new)
    add_build_arguments(new, available)
    new.add_argument(
        "--no-start", action="store_true", help="create it but do not start"
    )
    new.add_argument(
        "--detach", action="store_true", help="leave it running in the background"
    )
    new.add_argument(
        "--seed-db",
        action="store_true",
        help=(
            "write the history straight into the integration's own store "
            "(fast, if its plugin can) instead of living it through Home "
            "Assistant (the default, minutes)"
        ),
    )
    _add_simulate_argument(new)
    new.set_defaults(func=cmd_new)

    return new


def _add_start(subparsers: Subparsers) -> argparse.ArgumentParser:
    """``start``."""
    start_parser = subparsers.add_parser("start", help="start an existing instance")
    add_target_arguments(start_parser)
    start_parser.add_argument(
        "--detach", action="store_true", help="leave it running in the background"
    )
    _add_simulate_argument(start_parser)
    start_parser.set_defaults(func=cmd_start)

    return start_parser


def _add_stopping(subparsers: Subparsers) -> None:
    """``stop``, ``destroy``, ``snapshot`` and ``snapshots``."""
    stop = subparsers.add_parser("stop", help="stop a running instance")
    add_target_arguments(stop)
    stop.set_defaults(func=cmd_stop)

    destroy = subparsers.add_parser("destroy", help="stop and delete an instance")
    add_target_arguments(destroy)
    destroy.set_defaults(func=cmd_destroy)

    snap = subparsers.add_parser(
        "snapshot",
        help="save an instance's lived history to instances/snapshots/ "
        "(stops it for the copy, then starts it again)",
    )
    add_target_arguments(snap)
    snap.add_argument(
        "--label", default=None, help="the snapshot's name (default: the instance's)"
    )
    snap.set_defaults(func=cmd_snapshot)

    snaps = subparsers.add_parser("snapshots", help="list the saved snapshots")
    snaps.set_defaults(func=cmd_snapshots)


def _add_restore(subparsers: Subparsers) -> None:
    """``restore``."""
    restore = subparsers.add_parser(
        "restore",
        help="restore a snapshot, backfill the time since it last lived, and start it",
    )
    restore.add_argument("snapshot", help="snapshot label, or path to its archive")
    add_target_arguments(restore)
    restore.add_argument(
        "--force", action="store_true", help="replace an existing instance"
    )
    restore.add_argument(
        "--port",
        type=port_number,
        default=None,
        help="port to listen on (default: the snapshot's, or a free one if taken)",
    )
    restore.add_argument(
        "--no-catch-up",
        action="store_true",
        help="start from the snapshot as it was, without backfilling the gap",
    )
    restore.add_argument(
        "--no-start", action="store_true", help="restore it but do not start"
    )
    restore.add_argument(
        "--detach", action="store_true", help="leave it running in the background"
    )
    _add_simulate_argument(restore)
    restore.set_defaults(func=cmd_restore)


def _add_swap(subparsers: Subparsers) -> None:
    """``swap``."""
    swap = subparsers.add_parser(
        "swap",
        help="change an integration's version, keeping all the instance has saved",
    )
    add_target_arguments(swap)
    _ = swap.add_argument(
        "--to",
        required=True,
        metavar="INTEGRATION",
        help="the integration and its new source, as --with takes them",
    )
    _ = swap.add_argument(
        "--wait",
        type=positive_float,
        default=30.0,
        metavar="SECONDS",
        help="how long to let it run before looking for errors (default: 30)",
    )
    _ = swap.add_argument(
        "--no-start", action="store_true", help="swap the code but do not start"
    )
    _add_simulate_argument(swap)
    swap.set_defaults(func=cmd_swap)


def _add_others(subparsers: Subparsers) -> None:
    """``info``, ``tui`` and ``plugins``."""
    info = subparsers.add_parser("info", help="describe an instance")
    add_target_arguments(info)
    info.set_defaults(func=cmd_info)

    tui_parser = subparsers.add_parser(
        "tui", help="open the terminal UI: build, run, watch and score instances"
    )
    tui_parser.add_argument(
        "--root",
        default=None,
        help="directory instances live in (default: ./instances)",
    )
    tui_parser.set_defaults(func=cmd_tui)

    plugin_list = subparsers.add_parser(
        "plugins", help="list the integrations the harness can set up"
    )
    plugin_list.set_defaults(func=cmd_plugins)

    scaffold = subparsers.add_parser(
        "scaffold",
        help="start a new custom integration, wired for the harness",
        description=(
            "Ask a few questions (or take them as flags) and write a working "
            "custom integration with its harness plugin. Run with --yes for the "
            "defaults."
        ),
    )
    _ = scaffold.add_argument(
        "domain", nargs="?", help="the integration's domain, like my_thing"
    )
    _ = scaffold.add_argument("--name", help="the name people see")
    _ = scaffold.add_argument("--github", help="your GitHub handle")
    _ = scaffold.add_argument(
        "--behaviour", choices=["occupancy", "blank"], help="what it starts as"
    )
    _ = scaffold.add_argument(
        "--platform",
        action="append",
        choices=["sensor", "binary_sensor", "switch"],
        help="a platform, for a blank integration (repeat for more)",
    )
    for flag, text in (
        ("options-flow", "an options flow"),
        ("tests", "tests of the plugin"),
        ("ci", "a GitHub Actions workflow running the harness"),
        ("hacs", "HACS support"),
    ):
        _ = scaffold.add_argument(
            f"--{flag}",
            dest=flag.replace("-", "_"),
            action=argparse.BooleanOptionalAction,
            default=None,
            help=f"include {text}",
        )
    _ = scaffold.add_argument(
        "--license", choices=["mit", "none"], help="the licence file"
    )
    _ = scaffold.add_argument(
        "--dir", help="where to write it (default: ./<domain with dashes>)"
    )
    _ = scaffold.add_argument("--git", action="store_true", help="run git init there")
    _ = scaffold.add_argument(
        "--force", action="store_true", help="write into a directory that isn't empty"
    )
    _ = scaffold.add_argument(
        "--yes", "-y", action="store_true", help="don't ask: use flags and defaults"
    )
    scaffold.set_defaults(func=cmd_scaffold)


def build_parser(available: dict[str, Plugin] | None = None) -> argparse.ArgumentParser:
    """Build the argument parser.

    Args:
        available: The plugins, loaded from the project when omitted.

    Returns:
        The configured parser.
    """
    # A plugin or profile file that can't be loaded is reported and left out,
    # not allowed to stop every command (``--help``, ``stop``, ``destroy``).
    problems: list[str] = []
    if available is None:
        available = plugins.available(project(), problems=problems)
    try:
        plugins.register_profiles(available)
    except PluginError as err:
        problems.append(str(err))
    register_directory(project() / "profiles", problems=problems)
    for problem in problems:
        print(f"{colour('warning', YELLOW)}: {problem} (left out)", file=sys.stderr)
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "Build, run and score throwaway Home Assistant instances: a house "
            "lived in by a family, its history lived through Home Assistant, "
            "and whatever integration you are building watching it."
        ),
    )
    parser.set_defaults(available=available)
    subparsers = parser.add_subparsers(dest="command", required=True)

    commands = {
        "new": _add_new(subparsers, available),
        "start": _add_start(subparsers),
    }
    _add_stopping(subparsers)
    _add_restore(subparsers)
    _add_swap(subparsers)
    _add_others(subparsers)

    # The harness's own parts have commands too, whatever else is on offer.
    own = {part.name: part for part in plugins.parts(["household"])}
    for plugin in {**own, **available}.values():
        plugin.add_commands(subparsers, available)
    # The household's ``score`` takes other plugins' options too.
    if "score" in subparsers.choices:
        commands["score"] = subparsers.choices["score"]
    for plugin in available.values():
        for name, command in commands.items():
            plugin.add_command_arguments(name, command)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.

    Args:
        argv: Argument list, defaulting to ``sys.argv``.

    Returns:
        Process exit code.
    """
    try:
        args = build_parser().parse_args(argv)
        return int(args.func(args))
    except (
        InstanceError,
        PluginError,
        ProfileError,
        SnapshotError,
        ApiError,
    ) as err:
        print(f"{colour('error', RED)}: {err}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
