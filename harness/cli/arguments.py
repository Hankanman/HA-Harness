"""The arguments the commands share."""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .. import backfill, plugins
from ..instance.base import safe_name
from ..plugins import Plugin
from ..profiles import DEFAULT_PROFILE, PROFILES

#: Where instances live unless ``--dir`` says otherwise.
DEFAULT_ROOT = Path("instances")

#: ``--with none``: install no integration.
NONE = "none"


def port_number(text: str) -> int:
    """``--port``: 0 for any free port, else a port number."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not 0 <= value <= 65535:
        raise argparse.ArgumentTypeError(f"{value} is not a port (0-65535)")
    return value


def _days(text: str) -> int:
    """``--days``: how many days of history, 0 or more."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"{value} is negative; 0 for no history")
    return value


def _time_zone(text: str) -> str:
    """``--time-zone``: an IANA zone name this machine knows."""
    try:
        _ = ZoneInfo(text)
    except ZoneInfoNotFoundError, ValueError, OSError:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a time zone it knows (try Europe/London or UTC)"
        ) from None
    return text


def project() -> Path:
    """The directory the harness runs in, whose ``pyproject.toml`` it reads."""
    return Path.cwd()


def instance_path(args: argparse.Namespace) -> Path:
    """Resolve the instance directory an invocation refers to.

    Args:
        args: Parsed arguments.

    Returns:
        The directory path.
    """
    if args.dir:
        return Path(args.dir)
    return DEFAULT_ROOT / safe_name(args.name, "instance name")


def add_target_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the arguments identifying which instance to act on.

    Args:
        parser: The subcommand parser to extend.
    """
    parser.add_argument(
        "--name",
        default="dev",
        help="instance name under ./instances (default: dev)",
    )
    parser.add_argument(
        "--dir",
        default=None,
        help="explicit instance directory, overriding --name",
    )


def _add_simulate_argument(parser: argparse.ArgumentParser) -> None:
    """Add ``--no-simulate`` to a command that starts an instance."""
    parser.add_argument(
        "--no-simulate",
        action="store_true",
        help=(
            "don't run the live simulation alongside it (by default the mock "
            "sensors follow the profile's routine for as long as it runs)"
        ),
    )


def positive_float(text: str) -> float:
    """An argparse type: a finite number above zero.

    Raises:
        argparse.ArgumentTypeError: If the text isn't one.
    """
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a finite number above 0, not {text}")
    return value


def add_build_arguments(
    parser: argparse.ArgumentParser, available: dict[str, Plugin]
) -> None:
    """Add the arguments describing how to build an instance.

    Args:
        parser: The subcommand parser to extend.
        available: The plugins, which add options of their own.
    """
    defaults = plugins.default_integrations(project())
    names = ", ".join(sorted(available)) or "none"
    parser.add_argument(
        "--with",
        dest="integrations",
        action="append",
        default=None,
        metavar="INTEGRATION",
        help=(
            "an integration to install: a plugin name with an optional "
            "@source (@local, @latest, @pre, @<release tag>, @ref:<git ref>, "
            "@<path>), or a path to any custom integration; repeat for more, "
            f"or 'none' for a bare house. Plugins: {names}. Default: "
            f"{', '.join(defaults) or NONE} (from pyproject.toml)"
        ),
    )
    add_history_arguments(
        parser,
        without_profile=(
            f"plain Home Assistant, or the {DEFAULT_PROFILE} profile if an "
            "integration needs a house"
        ),
    )
    parser.add_argument(
        "--port",
        type=port_number,
        default=0,
        help="port to listen on, 0 picks a free one (default: 0)",
    )
    _ = parser.add_argument(
        "--no-frontend",
        action="store_true",
        help="skip the frontend for a faster boot (no clicking, API only)",
    )
    parser.add_argument(
        "--force", action="store_true", help="replace an existing instance"
    )
    for plugin in available.values():
        plugin.add_build_arguments(parser)


def add_history_arguments(
    parser: argparse.ArgumentParser, *, without_profile: str
) -> None:
    """Add the arguments describing the house and the days it lives.

    Args:
        parser: The subcommand parser to extend.
        without_profile: What is built when ``--profile`` isn't given.
    """
    _ = parser.add_argument(
        "--profile",
        default=None,
        metavar="NAME_OR_FILE",
        help=(
            "the house to build: one of "
            f"{', '.join(sorted(PROFILES))}, or the path of a .yaml profile "
            f"file; without it {without_profile}"
        ),
    )
    parser.add_argument(
        "--days",
        type=_days,
        default=14,
        help="days of synthetic history to seed, 0 for none (default: 14)",
    )
    _ = parser.add_argument(
        "--until",
        type=backfill.aware_time,
        default=None,
        help=(
            "end the history here (ISO time with offset) instead of now; builds "
            "with the same --until and --seed live identical histories, for A/B"
        ),
    )
    _ = parser.add_argument(
        "--without",
        action="append",
        default=[],
        metavar="SENSOR",
        help="don't tell the integration of a kind of sensor (motion), a room's "
        "(kitchen.motion) or one sensor (kitchen.motion_1); they still exist and "
        "nothing else changes. Repeat for more",
    )
    add_seed_arguments(parser)


def add_seed_arguments(parser: argparse.ArgumentParser) -> None:
    """Add what the days lived depend on besides the house: seed and time zone."""
    parser.add_argument(
        "--seed", type=int, default=1234, help="random seed for history (default: 1234)"
    )
    _ = parser.add_argument(
        "--time-zone",
        type=_time_zone,
        default="Europe/London",
        help=(
            "instance time zone; routines run on local time, so a zone with "
            "DST is the more honest default (default: Europe/London)"
        ),
    )
