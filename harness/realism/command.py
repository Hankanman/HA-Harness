"""``harness realism``: is a real home like the generated ones?"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from importlib.metadata import version
import json
import math
from multiprocessing import get_context
import os
from pathlib import Path
import sys
from typing import Any

from .. import cli
from ..export import record
from ..export.command import profile_text
from ..house.loader import load_text
from ..profiles import ProfileError
from ..varied import GENERATOR as HOUSES, invent
from .measure import (
    DAY,
    Finding,
    Home,
    Kind,
    Measured,
    Sensor,
    compare,
    kind_of,
    measure,
)
from .recorder import RecorderError, read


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
    """Add ``realism``."""
    parser = subparsers.add_parser(
        "realism",
        help="compare a real home's recorder with generated homes, on this machine: "
        "summary figures by kind of sensor",
    )
    parser.add_argument(
        "recorder",
        metavar="RECORDER",
        help="a Home Assistant database (home-assistant_v2.db); it is only read",
    )
    parser.add_argument(
        "--homes",
        type=_count,
        default=20,
        help="made-up homes to compare it with, one per seed counting up from --seed "
        "(default: 20)",
    )
    parser.add_argument(
        "--profile",
        default=None,
        metavar="NAME_OR_FILE",
        help="compare it with this house, lived --homes times, not made-up ones",
    )
    parser.add_argument(
        "--days",
        type=_count,
        default=14,
        help="how many of the recorder's last days to use (default: 14)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="ENTITY",
        help="leave this entity out, * standing for anything; repeat for more",
    )
    cli.add_seed_arguments(parser)
    parser.add_argument(
        "--save", metavar="FILE", help="write the figures as JSON too, to a new file"
    )
    parser.add_argument(
        "--workers",
        type=_count,
        default=max(1, (os.process_cpu_count() or 2) // 2),
        help="processes to use (default: half the CPUs)",
    )
    parser.set_defaults(func=cmd_realism)


def generated(
    text: str, seed: int, start: datetime, days: int, time_zone: str
) -> list[tuple[Kind, Measured]]:
    """Live a home on paper, and measure its sensors."""
    recording = record(
        load_text(text), start=start, days=days, time_zone=time_zone, seed=seed
    )
    states: list[list[tuple[float, str]]] = [[] for _ in recording.sensors]
    for event in recording.events:
        states[event.sensor].append((event.at.timestamp(), event.state))
    return measure(
        Home(
            [
                Sensor(kind, rows)
                for sensor, rows in zip(recording.sensors, states, strict=True)
                if (kind := kind_of(sensor.entity_id, sensor.device_class)) is not None
            ],
            start.timestamp(),
            start.timestamp() + days * DAY,
            [(a.timestamp(), b.timestamp()) for a, b in recording.outages],
        )
    )


def _shown(value: float, unit: str) -> str:
    """A figure to three places that matter."""
    if unit == "s" and value >= 90:
        return f"{value / 60:.3g} min" if value < 5400 else f"{value / 3600:.3g} h"
    text = f"{value:.3g}" if value < 1000 else f"{value:.0f}"
    return f"{text}{' s' if unit == 's' else unit}"


def table(findings: Sequence[Finding], real: Counter[Kind], ours: Counter[Kind]) -> str:
    """The figures as text, a block for each kind."""
    lines: list[str] = []
    for kind in dict.fromkeys(finding.kind for finding in findings):
        lines += ["", f"{kind.label}  ({real[kind]} here, {ours[kind]} generated)"]
        if not ours[kind]:
            lines.append("  the generated homes have none")
            continue
        for finding in findings:
            if finding.kind != kind or finding.usual is None:
                continue
            unit = finding.measure.unit
            middle, low, high = (_shown(value, unit) for value in finding.usual)
            lines.append(
                f"  {finding.measure.label:<25}{_shown(finding.real, unit):>10}"
                f"   {middle:>10}  ({low} to {high})"
                f"{f'  {finding.verdict}' if finding.verdict else ''}"
            )
    return "\n".join(lines)


def _rounded(value: float) -> float:
    return float(f"{value:.3g}") if math.isfinite(value) else 0.0


def figures(
    findings: Sequence[Finding], real: Counter[Kind], ours: Counter[Kind]
) -> list[dict[str, Any]]:
    """The figures as JSON: the same ones, and no more, than are shown."""
    return [
        {
            "kind": finding.kind.label,
            "sensors": real[finding.kind],
            "generated_sensors": ours[finding.kind],
            "measure": finding.measure.key,
            "real": _rounded(finding.real),
            "generated": (
                None
                if finding.usual is None
                else dict(
                    zip(
                        ("median", "p5", "p95"),
                        map(_rounded, finding.usual),
                        strict=True,
                    )
                )
            ),
            "verdict": finding.verdict or None,
        }
        for finding in findings
    ]


def _live(
    text: str | None, start: datetime, days: int, args: argparse.Namespace
) -> list[tuple[Kind, Measured]]:
    """The sensors of the generated homes, several homes at a time."""
    with ProcessPoolExecutor(
        max_workers=min(args.workers, args.homes), mp_context=get_context("spawn")
    ) as pool:
        running = [
            pool.submit(
                generated, text or invent(seed), seed, start, days, args.time_zone
            )
            for seed in range(args.seed, args.seed + args.homes)
        ]
        return [sensor for future in running for sensor in future.result()]


def _realism(args: argparse.Namespace) -> None:
    """Measure the recorder, measure generated homes, and set them side by side.

    Raises:
        RecorderError: If there is nothing to compare, or nowhere to save it.
    """
    text = profile_text(args.profile) if args.profile else None
    if args.save and Path(args.save).exists():
        raise RecorderError(f"{args.save} is already there; give a new file")
    home, others = read(Path(args.recorder), days=args.days, exclude=args.exclude)
    real = measure(home)
    if not real:
        raise RecorderError("the recorder has no sensors of the kinds compared")
    days = max(2, round((home.end - home.start) / DAY))
    # The same time of year: how light it is matters.
    start = datetime.fromtimestamp(home.start // DAY * DAY, UTC)
    ours = _live(text, start, days, args)

    findings = compare(real, ours)
    counts = Counter(kind for kind, _ in real), Counter(kind for kind, _ in ours)
    print(
        f"{len(real)} sensors over {days} days, beside {len(ours)} in {args.homes} "
        f"{'generated' if text else 'made-up'} homes\n"
        "Each figure is the middle sensor's: here, then generated, then the range "
        "90% of generated ones are in."
    )
    print(table(findings, *counts))
    print(
        f"\nnot compared: {others} of other kinds, {len(home.sensors) - len(real)} "
        "with less than a day of states"
    )
    beside = [finding for finding in findings if finding.usual is not None]
    odd = sum(bool(finding.verdict) for finding in beside)
    print(f"{odd} of {len(beside)} figures are outside the generated range")
    if args.save:
        saved = {
            "harness": version("ha-harness"),
            "houses": HOUSES,
            "days": days,
            "homes": args.homes,
            "figures": figures(findings, *counts),
        }
        _ = Path(args.save).write_text(
            json.dumps(saved, indent=1) + "\n", encoding="utf-8"
        )
        print(f"saved {args.save}")


def cmd_realism(args: argparse.Namespace) -> int:
    """Say how a recorder's sensors compare with generated ones."""
    try:
        _realism(args)
    except (RecorderError, ProfileError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0
