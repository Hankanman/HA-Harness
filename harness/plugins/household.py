"""The people who live in the house, over its rooms and devices.

Asking for a profile (``new --profile``), or for anything that needs a
lived-in house, installs this and the mock devices it moves. Its commands are
the ones that need a house: ``simulate``, ``score``, ``compare``, ``scenario``,
``export`` and ``profiles``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
import contextlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import json
from pathlib import Path
import shlex
import sys
import threading
from typing import Any

from .. import (
    cli,
    compare,
    mock_config,
    play,
    scenario,
    score,
    simulate,
    sources,
    washing,
)
from ..client import Client
from ..export import command as export_command
from ..instance import Instance
from ..instance.base import MARKER
from ..profiles import (
    DEFAULT_PROFILE,
    PROFILES,
    ProfileError,
    leave_out,
    resolve_profile,
)
from ..realism import command as realism_command
from ..varied import command as invent_command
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


def _scenario_plan(args: argparse.Namespace) -> compare.Plan:
    """What ``compare --scenario`` asks for: the file says most of it.

    Raises:
        CompareError: If an option contradicts the file.
    """
    given = {
        "--profile": args.profile,
        "--days": args.days,
        "--score-days": args.score_days,
        "--until": args.until,
        "--min-visit": args.min_visit or None,
    }
    if extra := [name for name, value in given.items() if value is not None]:
        raise compare.CompareError(
            f"{', '.join(extra)}: not with --scenario, whose file says what is "
            "lived and what is scored"
        )
    file = Path(args.scenario)
    script = scenario.load(file)
    return compare.Plan(
        profile=script.reference,
        days=script.learn,
        score_days=script.learn,
        seeds=_seeds(args),
        until=datetime.now(UTC),
        time_zone=args.time_zone,
        entity=args.entity,
        options=vars(args) | {"days": script.learn},
        script=script,
        script_text=file.read_text(encoding="utf-8"),
    )


def _seeds(args: argparse.Namespace) -> tuple[int, ...]:
    if args.seeds < 1:
        raise compare.CompareError("--seeds must be 1 or more")
    return tuple(range(args.seed, args.seed + args.seeds))


def _compare_plan(args: argparse.Namespace) -> compare.Plan:
    """What ``compare``'s arguments ask for.

    Raises:
        CompareError: If they don't make sense together.
    """
    if args.scenario:
        return _scenario_plan(args)
    days = compare.DEFAULT_DAYS if args.days is None else args.days
    if days < 1:
        raise compare.CompareError("--days must be 1 or more: there is no history")
    score_days = args.score_days or days
    if score_days > days:
        raise compare.CompareError(
            f"--score-days {score_days:g} is more than the {days} days lived"
        )
    now = datetime.now(UTC)
    until = args.until or now.replace(minute=0, second=0, microsecond=0)
    if until > now:
        raise compare.CompareError("--until is in the future: nothing is scored there")
    return compare.Plan(
        profile=args.profile or DEFAULT_PROFILE,
        days=days,
        score_days=score_days,
        seeds=_seeds(args),
        until=until,
        time_zone=args.time_zone,
        min_visit_seconds=args.min_visit,
        entity=args.entity,
        options=vars(args) | {"days": days},
    )


def _live_seed(
    plan: compare.Plan,
    paths: Mapping[Path, compare.Version],
    seed: int,
    warn: Callable[[str], None],
    *,
    keep: bool,
) -> list[score.Truth]:
    """Live and score each version under one seed, one after another."""
    lived: list[score.Truth] = []
    for path, version in paths.items():
        print(f"\n{version.label}, seed {seed}", flush=True)
        with _own_instance(path, keep=keep):
            lived.append(compare.live(path, plan, version, seed, warn))
    return lived


def _play_seed(
    plan: compare.Plan,
    script: scenario.Scenario,
    paths: Mapping[Path, compare.Version],
    seed: int,
    warn: Callable[[str], None],
    *,
    keep: bool,
) -> list[score.Truth]:
    """Build each version under one seed, then play the script in all at once.

    Side by side rather than in turn, because what an integration does can
    depend on the time of day.
    """
    # The days end now, not when the first seed was built, so the gap before
    # the script is only the building.
    plan = replace(plan, until=datetime.now(UTC).replace(microsecond=0))
    lived: list[score.Truth] = []
    with contextlib.ExitStack() as stack:
        stages: list[Stage] = []
        for path, version in paths.items():
            stack.enter_context(_own_instance(path, keep=keep))
            print(f"\n{version.label}, seed {seed}", flush=True)
            instance = compare.build(path, plan, version, seed, warn)
            if script.learn:
                lived.append(score.load_truth(path))
            entity = compare.entity_for(plan, version.plugin)
            stages.append(Stage(version.label, instance, entity))
        for version, run in zip(paths.values(), play_in(stages, script), strict=True):
            version.plays[seed] = (run.played, run.rooms)
            version.runs[seed] = [room.score for room in run.rooms]
            for text in run.warnings:
                warn(f"{version.label}, seed {seed}: {text}")
            print(
                f"\n{version.label}, seed {seed}\n{play.format_results(run.rooms)}",
                flush=True,
            )
    return lived


def _compare(args: argparse.Namespace) -> None:
    """Live and score every version under every seed, and report."""
    without = tuple(args.without)
    if len(set(args.versions)) < len(args.versions) or (
        len(args.versions) < 2 and not without
    ):
        raise compare.CompareError(
            "name two or more different versions, or one and what to try it --without"
        )
    plan = _compare_plan(args)
    try:  # before the build that has everything, which wouldn't notice
        _ = leave_out(resolve_profile(plan.profile), without)
    except ProfileError as err:
        raise compare.CompareError(str(err)) from err
    asked = argparse.Namespace(integrations=args.versions)
    versions = [
        compare.Version(label, plugin, source, without=without)
        for label, (plugin, source) in zip(
            args.versions, cli.chosen_integrations(asked, args.available), strict=True
        )
    ]
    if len(versions) == 1:
        # The one version, with everything and then without.
        (less,) = versions
        label = f"{less.label} without {', '.join(without)}"
        versions = [replace(less, without=()), replace(less, label=label)]
    warned: dict[str, None] = {}

    def warn(text: str) -> None:
        if text not in warned:
            warned[text] = None
            print(f"warning: {text}", file=sys.stderr)

    for version in versions:
        _ = compare.entity_for(plan, version.plugin)  # before an hour of building
        if stale := sources.stale(version.source):
            warn(stale)

    # Its own names, so it never meets an instance of yours or another run.
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    for done, seed in enumerate(plan.seeds, 1):
        print(f"\n[seed {done} of {len(plan.seeds)}]", flush=True)
        paths = {
            cli.DEFAULT_ROOT / f"compare-{stamp}-{number}-seed{seed}": version
            for number, version in enumerate(versions, 1)
        }
        if plan.script is None:
            lived = _live_seed(plan, paths, seed, warn, keep=args.keep)
        else:
            lived = _play_seed(plan, plan.script, paths, seed, warn, keep=args.keep)
        if any(truth != lived[0] for truth in lived):
            warn(
                f"seed {seed}: the versions did not live the same days, so "
                "their difference is not only their code"
            )
        # After every seed, so a run that fails late still has the rest.
        if args.save:
            record = compare.to_record(plan, versions, shlex.join(sys.argv))
            record["warnings"] = list(warned)
            _ = Path(args.save).write_text(
                json.dumps(record, indent=2) + "\n", encoding="utf-8"
            )
    print(f"\n{compare.format_comparison(plan, versions)}", flush=True)
    if plan.script is not None:
        # They were first said hours ago, and can undo the whole result.
        for text in warned:
            print(f"warning: {text}", file=sys.stderr)
    if args.save:
        print(f"\nsaved {args.save}")


def _discard(path: Path) -> None:
    """Delete an instance a command made for itself, finished or not."""
    if (path / MARKER).is_file():
        Instance.load(path, building=True).destroy()


@contextlib.contextmanager
def _own_instance(path: Path, *, keep: bool) -> Generator[None]:
    """Clear up an instance a command makes for itself in this block.

    It goes when the block ends, unless it is to be kept, and when it is
    interrupted. A failure leaves it, and says where.
    """
    try:
        yield
    except KeyboardInterrupt:
        _discard(path)
        raise
    except Exception:
        if (path / MARKER).is_file():
            print(f"left {path} to look into", file=sys.stderr)
        raise
    if not keep:
        _discard(path)


def cmd_compare(args: argparse.Namespace) -> int:
    """Put versions of an integration through the same days, and score each."""
    try:
        _compare(args)
    except (RuntimeError, OSError) as err:
        print(f"{cli.colour('error', cli.RED)}: {err}", file=sys.stderr)
        return 2
    return 0


def _scenario_entity(
    args: argparse.Namespace, chosen: list[tuple[Plugin, sources.Source]]
) -> Callable[[str], str]:
    """Which entity a scenario grades per area: ``--entity``, else a plugin's.

    Raises:
        PlayError: If nothing names one.
    """
    if args.entity:
        try:
            return score.entity_template(args.entity)
        except ValueError as err:
            raise play.PlayError(str(err)) from err
    for plugin, _source in chosen:
        if plugin.occupancy_entity("area") is not None:
            return lambda slug: str(plugin.occupancy_entity(slug))
    raise play.PlayError(
        "nothing in --with names an occupancy entity per area; pass --entity, "
        "e.g. --entity 'binary_sensor.{area}_occupied'"
    )


@dataclass(frozen=True, slots=True)
class Stage:
    """An instance to play a script in, and the entity to grade per area."""

    label: str
    instance: Instance
    entity_for: Callable[[str], str]


@dataclass(frozen=True, slots=True)
class Run:
    """How a script went on one stage, and what to know before believing it."""

    played: play.Played
    rooms: list[play.RoomResult]
    warnings: list[str]


def _together[T](
    stages: Sequence[Stage], work: Callable[[Stage, Callable[[float], None]], T]
) -> list[T]:
    """Do the same on every stage at once; the first failure ends them all.

    Args:
        stages: Where to do it.
        work: What to do, given the stage and how to sleep: a sleep that ends
            when another stage fails, or on Ctrl-C.
    """
    halt = threading.Event()

    def sleep(seconds: float) -> None:
        if halt.wait(seconds):
            raise play.PlayError("stopped, because another version failed")

    with ThreadPoolExecutor(len(stages)) as pool:
        futures = [pool.submit(work, stage, sleep) for stage in stages]
        try:
            done = wait(futures, return_when=FIRST_EXCEPTION).done
            for stage, future in zip(stages, futures, strict=True):
                if future not in done or (err := future.exception()) is None:
                    continue
                if len(stages) == 1 or not isinstance(err, RuntimeError):
                    raise err
                raise play.PlayError(f"{stage.label}: {err}") from err
        finally:
            halt.set()
        return [future.result() for future in futures]


def _power(instance: Instance) -> play.Power:
    """How a script stops an instance and starts it again."""

    def start(helpers: dict[str, str]) -> None:
        with mock_config.starting_with(instance.path, helpers):
            _ = instance.start()
            _ = instance.wait_until_ready()
            instance.wait_for_running()

    return play.Power(instance.stop, start)


def play_in(stages: Sequence[Stage], script: scenario.Scenario) -> list[Run]:
    """Start the instances, play a scenario in all of them at once, and stop them."""
    with contextlib.ExitStack() as stack:
        print("\nstarting Home Assistant, and waiting for the rooms to clear")
        clients: dict[str, Client] = {}
        for stage in stages:
            stack.enter_context(cli.stopped_on_failure(stage.instance))
            clients[stage.label] = stage.instance.start()
        for stage in stages:
            _ = stage.instance.wait_until_ready()
            stage.instance.wait_for_running()
        uncleared = _together(
            stages,
            lambda stage, sleep: play.settle(
                clients[stage.label], script, stage.entity_for, sleep=sleep
            ),
        )
        for stage, busy in zip(stages, uncleared, strict=True):
            if busy:
                print(
                    f"warning: {stage.label}: not clear yet: {', '.join(busy)}",
                    file=sys.stderr,
                )
        print(f"\nplaying, {scenario.clock_text(script.duration)}", flush=True)

        def say(line: str) -> None:
            print(line, flush=True)

        played = _together(
            stages,
            lambda stage, sleep: play.play(
                clients[stage.label],
                script,
                power=_power(stage.instance),
                # The same events everywhere, so one stage tells them.
                log=say if stage is stages[0] else lambda _line: None,
                sleep=sleep,
            ),
        )
    runs: list[Run] = []
    for stage, when, busy in zip(stages, played, uncleared, strict=True):
        warnings: list[str] = []
        if busy:
            warnings.append(
                f"still not clear when the script began, "
                f"{scenario.clock_text(script.settle)} after the house went still: "
                f"{', '.join(busy)}"
            )
        if when.latest >= 1:
            warnings.append(
                f"an event landed {when.latest:.1f}s late; the machine may be too "
                "busy for this script"
            )
        if when.held_up >= 1:
            warnings.append(
                f"Home Assistant was still starting after a restart when "
                f"something was due, or the script was over, for up to "
                f"{when.held_up:.1f}s; leave it longer to come back"
            )
        stage.instance.stop()  # so the recorder has written everything
        play.write_truth(stage.instance.path, script, when)
        rooms = play.results(stage.instance.path, script, when, stage.entity_for)
        runs.append(Run(when, rooms, warnings))
    return runs


def _scenario(args: argparse.Namespace) -> None:
    """Show a scenario and, given an integration, play it."""
    script = scenario.load(Path(args.file))
    print(scenario.describe(script))
    if args.integrations is None:
        return
    chosen = cli.chosen_integrations(args, args.available)
    entity_for = _scenario_entity(args, chosen)
    print()
    for plugin, source in chosen:
        print(f"installing {plugin.name} from {source.describe()}")
        if stale := sources.stale(source):
            print(f"warning: {stale}", file=sys.stderr)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    path = cli.DEFAULT_ROOT / f"scenario-{stamp}"
    with _own_instance(path, keep=args.keep):
        instance = Instance.create(
            path,
            profile_name=script.reference,
            integrations=chosen,
            options=vars(args),
            days=script.learn,
            seed=args.seed,
            time_zone=args.time_zone,
            port=0,
            backfill=True,
        )
        [run] = play_in([Stage(script.name, instance, entity_for)], script)
        print(f"\n{play.format_results(run.rooms)}", flush=True)
        for warning in run.warnings:
            print(f"warning: {warning}", file=sys.stderr)
    if args.keep:
        print(f"\nkept {path}")


def cmd_scenario(args: argparse.Namespace) -> int:
    """Check a scenario file, show it, and play it if given an integration."""
    try:
        _scenario(args)
    except (RuntimeError, OSError) as err:
        print(f"{cli.colour('error', cli.RED)}: {err}", file=sys.stderr)
        return 2
    return 0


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
        """Add the commands that need a house."""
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

        versus = subparsers.add_parser(
            "compare",
            help="live the same days with two or more versions of an integration, "
            "over several seeds, and score them side by side",
        )
        versus.add_argument(
            "versions",
            nargs="+",
            metavar="VERSION",
            help="what to compare, as new's --with takes it: aod@ref:main "
            "aod@ref:next, say. Changes are shown against the first",
        )
        cli.add_history_arguments(
            versus, without_profile=f"the {DEFAULT_PROFILE} profile"
        )
        versus.set_defaults(days=None)  # to tell whether it was given
        versus.add_argument(
            "--scenario",
            default=None,
            metavar="FILE",
            help="play this scenario file in every version at once, in real time, "
            "and score that; the house and the days come from the file",
        )
        versus.add_argument(
            "--seeds",
            type=int,
            default=3,
            help="how many seeds, counting up from --seed (default: 3)",
        )
        versus.add_argument(
            "--score-days",
            type=cli.positive_float,
            default=None,
            help="score only the last N of the days, leaving the rest to learn "
            "from (default: all of them)",
        )
        versus.add_argument(
            "--min-visit",
            type=float,
            default=0.0,
            help="leave out visits shorter than this many seconds (walks through)",
        )
        versus.add_argument(
            "--entity",
            default=None,
            help="the entity to grade per area, with {area} for its slug (default: "
            "each integration's, from its plugin)",
        )
        versus.add_argument(
            "--save",
            default=None,
            metavar="FILE",
            help="write every seed's scores, and what was run, to this JSON file",
        )
        versus.add_argument(
            "--keep",
            action="store_true",
            help="keep the instances (instances/compare-...) to look into",
        )
        for plugin in available.values():
            plugin.add_build_arguments(versus)
        versus.set_defaults(func=cmd_compare)

        script = subparsers.add_parser(
            "scenario",
            help="show a scenario file (what each sensor does, and who is really "
            "there) as a timeline, and play it in real time against --with",
        )
        script.add_argument("file", metavar="FILE", help="the scenario's .yaml file")
        script.add_argument(
            "--with",
            dest="integrations",
            action="append",
            default=None,
            metavar="INTEGRATION",
            help="play it against this, as new's --with takes it; repeat for more. "
            "Without it the file is only checked and shown",
        )
        script.add_argument(
            "--entity",
            default=None,
            help="the entity to grade per area, with {area} for its slug (default: "
            "the integration's, from its plugin)",
        )
        cli.add_seed_arguments(script)
        script.add_argument(
            "--keep",
            action="store_true",
            help="keep the instance (instances/scenario-...) to look into",
        )
        for plugin in available.values():
            plugin.add_build_arguments(script)
        script.set_defaults(func=cmd_scenario)

        export_command.add_command(subparsers)
        invent_command.add_command(subparsers)
        realism_command.add_command(subparsers)

        profiles = subparsers.add_parser("profiles", help="list the available profiles")
        profiles.set_defaults(func=cmd_profiles)


plugin = Household()
