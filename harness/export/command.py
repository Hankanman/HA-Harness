"""``harness export``: a folder of homes to learn from."""

from __future__ import annotations

import argparse
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
import json
from multiprocessing import get_context
import os
from pathlib import Path
import shlex
import sys
from typing import Any, cast

import yaml

from .. import backfill, cli
from ..house.bundled import BUNDLED
from ..house.loader import load_text
from ..profiles import DEFAULT_PROFILE, PROFILES, ProfileError
from ..varied import GENERATOR as HOUSES, PLAIN, invent
from ..varied.command import add_sensors_argument
from .files import FORMAT, GENERATOR, Home, write_home

#: Written last, so a folder without it is an export that didn't finish.
MANIFEST = "manifest.json"


class ExportError(RuntimeError):
    """An export that can't be made as asked."""


def _count(text: str) -> int:
    """An argparse type: a whole number, 1 or more."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, not {value}")
    return value


def add_command(subparsers: Any) -> None:
    """Add ``export``."""
    parser = subparsers.add_parser(
        "export",
        help="write many homes' sensor events, and the true answers, to a folder "
        "without running Home Assistant",
    )
    parser.add_argument("folder", metavar="FOLDER", help="where to: a new folder")
    parser.add_argument(
        "--profile",
        dest="profiles",
        action="append",
        default=None,
        metavar="NAME_OR_FILE",
        help=f"the house: one of {', '.join(sorted(PROFILES))}, or the path of a "
        f".yaml profile file; repeat for more (default: {DEFAULT_PROFILE}, unless "
        "--varied is given)",
    )
    parser.add_argument(
        "--varied",
        type=_count,
        default=0,
        metavar="N",
        help="and N made-up houses, each its own (see harness invent), one per seed "
        "counting up from --seed",
    )
    add_sensors_argument(parser)
    parser.add_argument(
        "--seeds",
        type=_count,
        default=1,
        help="how many homes of each house, one per seed counting up from --seed "
        "(default: 1)",
    )
    parser.add_argument(
        "--days", type=_count, default=30, help="days each one lives (default: 30)"
    )
    parser.add_argument(
        "--until",
        type=backfill.aware_time,
        default=None,
        help="end the days here (ISO time with offset; default: today at 00:00 UTC)",
    )
    cli.add_seed_arguments(parser)
    parser.add_argument(
        "--workers",
        type=_count,
        default=max(1, (os.process_cpu_count() or 2) // 2),
        help="processes to use (default: half the CPUs)",
    )
    parser.set_defaults(func=cmd_export)


def _files(folder: Path) -> Iterator[Path]:
    if folder.is_dir():
        yield from sorted(
            p for p in folder.iterdir() if p.suffix.lower() in (".yaml", ".yml")
        )


def profile_text(reference: str) -> str:
    """A profile's file, by the name or path ``--profile`` takes.

    Raises:
        ProfileError: If there is no such file, or it can't be used.
    """
    if reference.lower().endswith((".yaml", ".yml")):
        path = Path(reference)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as err:
            raise ProfileError(f"{path}: {err.strerror or err}") from None
        _ = load_text(text, str(path))
        return text
    for path in (*_files(BUNDLED), *_files(cli.project() / "profiles")):
        text = path.read_text(encoding="utf-8")
        try:
            found = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
        if isinstance(found, dict) and cast("Any", found).get("name") == reference:
            _ = load_text(text, str(path))
            return text
    raise ProfileError(
        f"unknown profile {reference!r}; available: {', '.join(sorted(PROFILES))}"
    )


def homes(
    texts: Sequence[str],
    *,
    seeds: Sequence[int],
    varied: Sequence[int] = (),
    sensors: str = PLAIN,
    until: datetime,
    days: int,
    time_zone: str,
) -> list[Home]:
    """Every house under every seed, then a made-up one for each of ``varied``.

    Raises:
        ExportError: If two houses share a name, and so would share folders.
    """
    named = [(str(yaml.safe_load(text)["name"]), text) for text in texts]
    names = [name for name, _ in named]
    if twice := sorted({name for name in names if names.count(name) > 1}):
        raise ExportError(f"two of the houses are called {', '.join(twice)}")
    wanted = [(f"{name}-{seed}", text, seed) for name, text in named for seed in seeds]
    # Its seed is in its name already.
    wanted += [(f"varied-{seed}", invent(seed, sensors), seed) for seed in varied]
    return [
        Home(
            name=name,
            text=text,
            seed=seed,
            start=until - timedelta(days=days),
            days=days,
            time_zone=time_zone,
        )
        for name, text, seed in wanted
    ]


def export(
    folder: Path,
    wanted: Sequence[Home],
    *,
    workers: int,
    command: str,
    sensors: str = PLAIN,
) -> list[dict[str, Any]]:
    """Write a dataset.

    Args:
        folder: Where: missing or empty.
        wanted: The homes.
        workers: How many processes to use.
        command: What was run, for the manifest.
        sensors: How good the made-up houses' sensors are, likewise.

    Returns:
        What the manifest says of each home, in the order asked for.

    Raises:
        ExportError: If the folder holds something, or a home fails.
    """
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ExportError(f"{folder} is not empty; give a new folder")
    folder.mkdir(parents=True, exist_ok=True)
    done: dict[str, dict[str, Any]] = {}
    with ProcessPoolExecutor(
        max_workers=min(workers, len(wanted)), mp_context=get_context("spawn")
    ) as pool:
        running = {
            pool.submit(write_home, folder / "homes" / home.name, home): home
            for home in wanted
        }
        try:
            for future in as_completed(running):
                home = running[future]
                try:
                    done[home.name] = entry = future.result()
                except Exception as err:
                    raise ExportError(f"{home.name}: {err}") from err
                print(
                    f"[{len(done)} of {len(wanted)}] {home.name}: "
                    f"{entry['events']:,} events",
                    flush=True,
                )
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise
    entries = [done[home.name] for home in wanted]
    _ = (folder / MANIFEST).write_text(
        json.dumps(
            {
                "format": FORMAT,
                "harness": version("ha-harness"),
                "generator": GENERATOR,
                "houses": HOUSES,
                "sensors": sensors,
                "command": command,
                "homes": entries,
            },
            indent=1,
        )
        + "\n",
        encoding="utf-8",
    )
    return entries


def cmd_export(args: argparse.Namespace) -> int:
    """Write the homes asked for."""
    until = args.until or datetime.now(UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    folder = Path(args.folder)
    profiles = args.profiles or ([] if args.varied else [DEFAULT_PROFILE])
    if args.sensors != PLAIN and not args.varied:
        print("error: --sensors is for made-up houses: add --varied", file=sys.stderr)
        return 1
    try:
        wanted = homes(
            [profile_text(name) for name in profiles],
            seeds=range(args.seed, args.seed + args.seeds),
            varied=range(args.seed, args.seed + args.varied),
            sensors=args.sensors,
            until=until.astimezone(UTC),
            days=args.days,
            time_zone=args.time_zone,
        )
        # In full, with what was left to its default, so it can be run again.
        command = shlex.join(
            [
                *("harness", "export", args.folder),
                *(word for name in profiles for word in ("--profile", name)),
                *(("--varied", str(args.varied)) if args.varied else ()),
                *(("--sensors", args.sensors) if args.sensors != PLAIN else ()),
                *("--seed", str(args.seed), "--seeds", str(args.seeds)),
                *("--days", str(args.days), "--until", until.isoformat()),
                *("--time-zone", args.time_zone),
            ]
        )
        entries = export(
            folder,
            wanted,
            workers=args.workers,
            command=command,
            sensors=args.sensors,
        )
    except (ExportError, ProfileError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    print(
        f"wrote {len(entries)} homes, {sum(e['events'] for e in entries):,} events, "
        f"{size / 1e6:.1f} MB to {folder}"
    )
    return 0
