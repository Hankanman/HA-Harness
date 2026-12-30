"""``harness invent``: made-up houses, as profile files."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

from . import LEVELS, PLAIN, invent


def _count(text: str) -> int:
    """An argparse type: a whole number, 1 or more."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, not {value}")
    return value


def add_sensors_argument(parser: argparse.ArgumentParser) -> None:
    """Add ``--sensors``."""
    _ = parser.add_argument(
        "--sensors",
        choices=LEVELS,
        default=PLAIN,
        help="how good a made-up house's presence sensors are: plain ones never lose "
        "anyone awake, mild ones now and then, rough ones often; the house and the "
        "people stay the same (default: plain)",
    )


def add_command(subparsers: Any) -> None:
    """Add ``invent``."""
    parser = subparsers.add_parser(
        "invent", help="make up believable houses, as profile files"
    )
    parser.add_argument("folder", metavar="FOLDER", help="where to write them")
    parser.add_argument(
        "--seed", type=int, default=1234, help="the first house (default: 1234)"
    )
    parser.add_argument(
        "--count",
        type=_count,
        default=1,
        help="how many, one per seed counting up from --seed (default: 1)",
    )
    add_sensors_argument(parser)
    parser.set_defaults(func=cmd_invent)


def cmd_invent(args: argparse.Namespace) -> int:
    """Write the houses asked for, over nothing that is there."""
    folder = Path(args.folder)
    houses = {
        folder / f"varied-{seed}.yaml": seed
        for seed in range(args.seed, args.seed + args.count)
    }
    if there := [path for path in houses if path.exists()]:
        print(f"error: {there[0]} is already there", file=sys.stderr)
        return 1
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for path, seed in houses.items():
            _ = path.write_text(invent(seed, args.sensors), encoding="utf-8")
            print(path)
    except OSError as err:
        print(f"error: {err.filename}: {err.strerror}", file=sys.stderr)
        return 1
    return 0
