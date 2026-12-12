"""The people who live in the house, over its rooms and devices.

Asking for a profile (``new --profile``), or for anything that needs a
lived-in house, installs this and the mock devices it moves. Its commands are
the ones that need a house: ``simulate``, ``score`` and ``profiles``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
import sys
from typing import Any

from .. import cli, score, simulate, washing
from ..instance import Instance
from ..profiles import DEFAULT_PROFILE, PROFILES
from . import Plugin


def _entity_for(
    args: argparse.Namespace, instance: Instance
) -> Callable[[str], str] | None:
    """Which entity ``score`` grades per area: ``--entity``, else a plugin's."""
    if args.entity:
        return score.entity_template(args.entity)
    for plugin, _notes in instance.plugins():
        if plugin.occupancy_entity("area") is not None:
            return lambda slug, plugin=plugin: str(plugin.occupancy_entity(slug))
    return None


def _score_washing(
    args: argparse.Namespace, instance: Instance, areas: list[tuple[str, str]]
) -> int:
    """Grade how an activity entity named the showers and baths."""
    if args.entity or args.min_visit:
        print(
            "--washing grades the entity it is given: --entity and --min-visit "
            "belong to the occupancy score, not this one",
            file=sys.stderr,
        )
        return 1
    try:
        entity_for = score.entity_template(args.washing)
        scores = washing.score_instance(
            instance.path, areas, entity_for, last_hours=args.hours
        )
    except ValueError as err:
        print(err, file=sys.stderr)
        return 1
    except FileNotFoundError as err:
        print(
            f"nothing to score in {instance.path}: no {err.filename}. Scoring "
            "needs an instance that lived through backfill or the real-time "
            "simulation (not --seed-db).",
            file=sys.stderr,
        )
        return 1
    if not scores:
        # Nothing to score is an answer, not a failure of the command: JSON
        # says so as an empty list.
        if args.json:
            print(washing.scores_json(scores))
            return 0
        print(
            "no shower or bath to score: the house has no one who showers or "
            "bathes in a room, or the entity has no history yet",
            file=sys.stderr,
        )
        return 1
    print(washing.scores_json(scores) if args.json else washing.format_scores(scores))
    return cli.after_command("score", args, instance)


def cmd_score(args: argparse.Namespace) -> int:
    """Grade an instance's occupancy against the truth it was driven with."""
    instance = Instance.load(cli.instance_path(args))
    areas = [(area.slug, area.name) for area in instance.profile.areas]
    if args.washing:
        return _score_washing(args, instance, areas)
    try:
        entity_for = _entity_for(args, instance)
    except ValueError as err:
        print(err, file=sys.stderr)
        return 1
    if entity_for is None:
        print(
            "nothing installed names an occupancy entity per area; pass "
            "--entity, e.g. --entity 'binary_sensor.{area}_occupied'",
            file=sys.stderr,
        )
        return 1
    missing: list[str] = []
    try:
        scores = score.score_instance(
            instance.path,
            areas,
            entity_for,
            last_hours=args.hours,
            min_visit_seconds=args.min_visit,
            missing=missing,
        )
    except FileNotFoundError as err:
        print(
            f"nothing to score in {instance.path}: no {err.filename}. Scoring "
            "needs an instance that lived through backfill or the real-time "
            "simulation (not --seed-db).",
            file=sys.stderr,
        )
        return 1
    for entity in missing:
        print(
            f"warning: {entity} has no history in the recorder, so its area is "
            "left out (a mistyped --entity, or an integration that isn't "
            "recording it)",
            file=sys.stderr,
        )
    if not scores:
        print(
            f"nothing to score: none of the {len(missing)} area entities has any "
            "history. Check the entity (--entity must name a real one, with "
            "{area} where the area's slug goes)",
            file=sys.stderr,
        )
        return 1
    if (lost := score.missing_history(instance.path)) is not None:
        print(
            f"warning: the recorder holds nothing for the last "
            f"{lost.total_seconds() / 3600:.1f} h of the truth. Its last writes "
            "were lost, so each area is scored at its last recorded state for "
            "that stretch. Rebuild the instance.",
            file=sys.stderr,
        )
    print(score.scores_json(scores) if args.json else score.format_scores(scores))
    return cli.after_command("score", args, instance)


def cmd_simulate(args: argparse.Namespace) -> int:
    """Drive a running instance's sensors in real time."""
    instance = Instance.load(cli.instance_path(args))
    if not instance.is_running():
        print(f"{instance.path} is not running; start it first", file=sys.stderr)
        return 1
    # --endless is the companion itself; a second replay beside it would
    # fight it for the same helpers.
    if not args.endless and instance.simulator_running():
        print(
            f"{instance.path} already simulates (pid {instance.meta['simulator_pid']}); "
            "restart it with --no-simulate to drive it from here, or turn "
            f"{simulate.PAUSE_SWITCH} on to pause it",
            file=sys.stderr,
        )
        return 1
    simulate.run(
        instance,
        hours=None if args.endless else args.hours,
        speed=args.speed,
        seed=args.seed,
    )
    return 0


def cmd_profiles(args: argparse.Namespace) -> int:
    """List the available profiles."""
    del args
    for name in sorted(PROFILES):
        profile = PROFILES[name]
        marker = " (default)" if name == DEFAULT_PROFILE else ""
        print(f"{cli.colour(name, cli.BOLD)}{marker}")
        print(f"  {profile.description}")
        for area in profile.areas:
            channels = ", ".join(
                f"{channel}x{count}" for channel, count in area.channels.items()
            )
            print(f"    {area.name:14s} {area.purpose:12s} {channels}")
    return 0


class Household(Plugin):
    """A house lived in as its profile describes."""

    name = "household"
    title = "Household"
    part = True
    requires = ("devices",)

    def add_commands(self, subparsers: Any, available: Mapping[str, Plugin]) -> None:
        """Add ``simulate``, ``score`` and ``profiles``."""
        del available
        sim = subparsers.add_parser(
            "simulate",
            help="drive a running instance's sensors in real time, following each "
            "area's routine",
        )
        cli.add_target_arguments(sim)
        sim.add_argument(
            "--hours", type=float, default=24.0, help="simulated hours (default 24)"
        )
        sim.add_argument(
            "--endless",
            action="store_true",
            help="run until stopped (what start launches alongside an instance)",
        )
        sim.add_argument(
            "--speed",
            type=cli.positive_float,
            default=1.0,
            help="simulated seconds per real second (default 1, real time)",
        )
        sim.add_argument("--seed", default=None, help="random seed (default: fresh)")
        sim.set_defaults(func=cmd_simulate)

        grade = subparsers.add_parser(
            "score",
            help="grade each area's occupancy against the truth the harness drove",
        )
        cli.add_target_arguments(grade)
        grade.add_argument(
            "--entity",
            default=None,
            help=(
                "the entity to grade per area, with {area} for its slug (default: "
                "the installed integration's, from its plugin)"
            ),
        )
        grade.add_argument(
            "--hours",
            type=cli.positive_float,
            default=None,
            help="score only the last N hours (default: everything covered)",
        )
        grade.add_argument(
            "--min-visit",
            type=float,
            default=0.0,
            help="leave out visits shorter than this many seconds (walks through)",
        )
        grade.add_argument(
            "--washing",
            default=None,
            metavar="ENTITY",
            help=(
                "grade the naming of showers and baths instead: the activity "
                "entity per area, with {area} for its slug (e.g. "
                "sensor.{area}_detected_activity), whose state is the "
                "activity's name"
            ),
        )
        grade.add_argument("--json", action="store_true", help="print JSON")
        grade.set_defaults(func=cmd_score)

        profiles = subparsers.add_parser("profiles", help="list the available profiles")
        profiles.set_defaults(func=cmd_profiles)


plugin = Household()
