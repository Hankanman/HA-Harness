"""Backfill: live an instance's past through Home Assistant on a fast clock.

An integration that learns from history needs a past, and one written
straight into its store only gives it inputs: everything it works out live
would start empty. Backfill instead boots the instance's own Home Assistant
(its configuration, recorder and integrations) on a clock set ``days`` in
the past, switches the mock sensors' helpers through Home Assistant's own
services as the profile's routine says (the same plan ``simulate`` replays
live), and moves the clock from one due timer to the next. Every number the
instance then holds came from the integrations' real code reacting to those
helpers, and the recorder holds the whole history. When the clock reaches
the present, Home Assistant stops cleanly and saves everything; the
instance then starts normally on top of it.

The clock is freezegun with ``tick=True``, which moves wall time and the
monotonic clock (so the event loop's timers) together. Interval timers
faster than ``_HOUSEKEEPING_SECONDS`` (the recorder's commit) are not
stopped at one by one; they run whenever the clock passes them.

Runs in its own process (``python -m harness.backfill <dir> <days>``) because
bootstrap takes over logging, threads and the clock.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
import logging
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from typing import TYPE_CHECKING, Any, cast

import freezegun
import yaml

from .downtime import outages, steps

if TYPE_CHECKING:
    from .simulate import Change

#: Interval timers at least this fast are housekeeping, not stops.
_HOUSEKEEPING_SECONDS = 5.0

#: Seconds of real time between progress lines.
_REPORT_EVERY = 15.0

#: Simulated time between waits for the recorder to write everything
#: queued. The clock runs far faster than the recorder can write, so
#: without them its queue grows for the whole backfill, and Home
#: Assistant's stop gives up on the final write with days of rows (and the
#: integration's long-term statistics behind them) still queued. How much
#: was lost depended on how busy the machine was, so two builds of one
#: history scored differently. Waiting at fixed simulated times keeps every
#: build's writes complete.
DRAIN_EVERY = timedelta(hours=6)

#: Real seconds a drain may take before the backfill gives up on the
#: recorder. A healthy one catches up on six simulated hours in seconds.
DRAIN_TIMEOUT_SECONDS = 600.0

#: Real seconds between checks of that deadline while waiting.
_DRAIN_POLL_SECONDS = 0.5

#: The recorder's commit interval while backfilling. The instance commits
#: every second so live changes show at once; over a backfill that is a
#: commit at nearly every clock stop, and committing is much of the
#: database's cost. Batching changes when rows are written, not what.
BACKFILL_COMMIT_INTERVAL = 30


@contextmanager
def _batched_commits(config_dir: Path) -> Iterator[None]:
    """Run with a longer recorder commit interval, restoring the file after."""
    path = config_dir / "configuration.yaml"
    original = path.read_text(encoding="utf-8")
    config = yaml.safe_load(original)
    config.setdefault("recorder", {})["commit_interval"] = BACKFILL_COMMIT_INTERVAL
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    try:
        yield
    finally:
        path.write_text(original, encoding="utf-8")


def _use_instance_code(config_dir: Path) -> None:
    """Load integrations from the instance, as its own Home Assistant would.

    When this process runs in an integration's checkout, the checkout's
    ``custom_components`` is on the path (``python -m`` puts the working
    directory there), and a plugin may have imported from it to read the
    integration's constants. If it is a regular package it wins over the
    instance's, so Home Assistant's loader would only look in the
    checkout's copy: the harness's mock devices, which live in the
    instance's ``custom_components``, would never load, and an instance
    running a release would silently run the checkout instead. So the
    instance's directory goes first on the package's path, and anything
    imported from it is dropped, for Home Assistant to import afresh from
    there. The harness has planned everything it needs by now. Without such
    a package on the path there is nothing to do.

    Args:
        config_dir: The instance directory.
    """
    try:
        import custom_components  # noqa: PLC0415
    except ImportError:
        return

    instance_code = str((config_dir / "custom_components").absolute())
    if instance_code not in custom_components.__path__:
        # Assigned, not inserted into: a checkout whose ``custom_components``
        # has no ``__init__.py`` is a namespace package, and its path is a
        # read-only view with no ``insert``.
        custom_components.__path__ = [instance_code, *custom_components.__path__]
    for name in [m for m in sys.modules if m.startswith("custom_components.")]:
        del sys.modules[name]


def _patch_freezegun() -> None:
    """Apply Home Assistant's freezegun adjustments, as its test plugin does."""
    from pytest_homeassistant import patch_time  # noqa: PLC0415

    api: Any = freezegun.api
    api.FakeDate = patch_time.HAFakeDate
    api.datetime_to_fakedatetime = patch_time.ha_datetime_to_fakedatetime
    api.FakeDatetime = patch_time.HAFakeDatetime
    api._get_module_attributes = patch_time.ha_get_module_attributes  # noqa: SLF001
    api._get_module_attributes_hash = patch_time.ha_get_module_attributes_hash  # noqa: SLF001
    api._should_use_real_time = patch_time.ha_should_use_real_time  # noqa: SLF001
    api.get_current_time = patch_time.ha_get_current_time
    sqlite3.register_adapter(patch_time.HAFakeDatetime, lambda v: v.isoformat(" "))


def allow_another_setup() -> None:
    """Undo what Home Assistant only does once in a process.

    It patches blocking calls for its event loop, and refuses to do that a
    second time. When it stops it also marks the loop as shutting down, and
    nothing in a later one could then call into the loop from a thread: the
    recorder would quietly write no more statistics. Its own test helpers put
    both back like this. Its log handlers go too, as it would wrap them in
    another set, and each line would gain another prefix.
    """
    from homeassistant import block_async_io  # noqa: PLC0415
    from homeassistant.util import async_ as ha_async  # noqa: PLC0415

    loop = asyncio.get_running_loop()
    mark = ha_async._SHUTDOWN_RUN_CALLBACK_THREADSAFE  # noqa: SLF001
    if hasattr(loop, mark):
        delattr(loop, mark)

    calls: set[Any] = block_async_io._BLOCKED_CALLS.calls  # noqa: SLF001
    for call in calls:
        setattr(call.object, call.function, call.original_func)
    calls.clear()
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()


def _real_seconds() -> float:
    """A stopwatch that the frozen clock doesn't stop."""
    return freezegun.api.real_monotonic()


def _is_housekeeping(handle: asyncio.TimerHandle) -> bool:
    """Whether a timer is a fast interval not worth stopping the clock for."""
    owner = getattr(handle._callback, "__self__", None)  # noqa: SLF001
    seconds = getattr(owner, "seconds", None)
    return (
        type(owner).__name__ == "_TrackTimeInterval"
        and isinstance(seconds, int | float)
        and seconds < _HOUSEKEEPING_SECONDS
    )


def next_stop(loop: asyncio.AbstractEventLoop) -> float | None:
    """Seconds until the next timer worth stopping at, if any."""
    scheduled: list[asyncio.TimerHandle] = loop._scheduled  # type: ignore[attr-defined]  # noqa: SLF001
    due = [
        handle.when()
        for handle in scheduled
        if not handle.cancelled() and not _is_housekeeping(handle)
    ]
    if not due:
        return None
    return max(min(due) - loop.time(), 0.0)


async def _settle(hass: Any) -> None:
    """Let due timers run and the work they start finish."""
    for _ in range(3):
        await asyncio.sleep(0)
    await hass.async_block_till_done()


async def _advance_to(hass: Any, frozen: Any, target: datetime) -> int:
    """Move the clock to ``target``, stopping at every timer due on the way.

    Returns:
        How many stops it took.
    """
    from homeassistant.util import dt as dt_util  # noqa: PLC0415

    loop = asyncio.get_running_loop()
    stops = 0
    while (now := dt_util.utcnow()) < target:
        delay = next_stop(loop)
        step = target
        if delay is not None:
            # At least a millisecond on, so a timer due "now" can't stall it.
            step = min(target, now + timedelta(seconds=max(delay, 0.001)))
        frozen.move_to(step)
        stops += 1
        await _settle(hass)
    return stops


async def _drain_recorder(hass: Any, frozen: Any) -> None:
    """Wait until the recorder has written everything queued so far.

    Simulated time stands still meanwhile: the wait runs under a clock
    that doesn't tick, so no timer comes due during it, and the replay
    clock is then put back to the moment it began, which is safe because
    nothing ran in between. However long the wait takes, every later
    helper change lands at its planned time.

    The wait is bounded in real time (``DRAIN_TIMEOUT_SECONDS``): a
    recorder thread that died with work queued would otherwise never
    answer, and the backfill would never reach Home Assistant's stop.

    Args:
        hass: Home Assistant.
        frozen: The replay's ticking clock.

    Raises:
        RuntimeError: The recorder didn't catch up in time.
    """
    from homeassistant.components.recorder import get_instance  # noqa: PLC0415
    from homeassistant.util import dt as dt_util  # noqa: PLC0415

    loop = asyncio.get_running_loop()
    at = dt_util.utcnow()
    with freezegun.freeze_time(at):
        wait = asyncio.ensure_future(get_instance(hass).async_block_till_done())
        deadline = _real_seconds() + DRAIN_TIMEOUT_SECONDS
        # The event loop's own timeouts run on the stopped clock, so the
        # deadline is checked against real time, waking every so often.
        while not wait.done():
            if _real_seconds() > deadline:
                wait.cancel()
                raise RuntimeError(
                    "the recorder did not catch up within "
                    f"{DRAIN_TIMEOUT_SECONDS:.0f}s; it may have stopped"
                )
            _ = await asyncio.wait(
                {wait, loop.run_in_executor(None, time.sleep, _DRAIN_POLL_SECONDS)},
                return_when=asyncio.FIRST_COMPLETED,
            )
        wait.result()
    frozen.move_to(at)


async def _apply(hass: Any, knob: str, state: str) -> None:
    """Move one helper through Home Assistant's own service."""
    domain = knob.split(".", 1)[0]
    if domain == "input_boolean":
        service = "turn_on" if state == "on" else "turn_off"
        data: dict[str, Any] = {}
    elif domain == "input_select":
        service, data = "select_option", {"option": state}
    elif domain == "input_button":
        service, data = "press", {}
    else:
        service, data = "set_value", {"value": float(state)}
    await hass.services.async_call(
        domain, service, {"entity_id": knob, **data}, blocking=True
    )


#: How far behind the real present the replay may finish: a stretch shorter
#: than this is not worth planning, and is only skipped over.
CATCH_UP_GAP = timedelta(minutes=5)


def catch_up_span(
    lived_to: datetime, now: datetime
) -> tuple[datetime, datetime] | None:
    """The stretch still to live, or ``None`` once the replay is up to date."""
    return (lived_to, now) if now - lived_to > CATCH_UP_GAP else None


async def replay(
    config_dir: Path,
    *,
    days: float,
    seed: str,
    household_seed: str | None = None,
    log: Callable[[str], None] = print,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict[str, int]:
    """Live up to now through the instance's own Home Assistant.

    Args:
        config_dir: The instance directory, not running.
        days: How far back to begin, unless ``since`` is given.
        seed: Seed for the routine's plan.
        household_seed: Seed for the household's lives, ``seed`` by default.
            A catch-up passes the build's, so the people are the ones the
            backfill lived.
        log: Where progress lines go.
        since: Begin here instead: where a restored snapshot's house last
            lived, so only the gap since is filled.
        until: End here instead of now. Only for throwaway copies: a time
            ahead of now leaves the instance's history in the future
            (profiling a late-history day on a restored copy).

    Returns:
        Counts for the report: helper changes and clock stops.
    """
    from homeassistant import bootstrap  # noqa: PLC0415
    from homeassistant.runner import RuntimeConfig  # noqa: PLC0415
    from homeassistant.util import dt as dt_util  # noqa: PLC0415

    from . import mock_config, simulate  # noqa: PLC0415
    from .instance import Instance  # noqa: PLC0415
    from .score import TRUTH_FILE, TruthLog  # noqa: PLC0415

    instance = Instance.load(config_dir)
    end = (until or dt_util.utcnow()).replace(microsecond=0)
    start = since if since is not None else end - timedelta(days=days)
    if end <= start:
        raise ValueError(
            f"nothing to backfill: the window ends ({end.isoformat()}) "
            f"at or before it starts ({start.isoformat()})"
        )
    hours = (end - start).total_seconds() / 3600
    # What really happened, for ``harness score``: afresh for a new past,
    # added to when catching a restored snapshot up.
    truth = TruthLog(config_dir / TRUTH_FILE, reset=since is None)
    changes = [
        change
        for change in simulate.plan(
            instance.profile,
            start=start,
            hours=hours,
            time_zone=str(instance.meta["time_zone"]),
            seed=seed,
            household_seed=household_seed,
            # Catching a restored snapshot up carries on from where it
            # left the helpers.
            carry_state=since is not None,
            truth=truth,
        )
        if change.knob
    ]
    log(
        f"backfill: {hours / 24:.2f} days from {dt_util.as_local(start):%a %d %b %H:%M},"
        f" {len(changes)} sensor changes"
    )

    wall = _real_seconds()
    stops = 0
    restarts = 0
    # While it is off: since when, until when, and what its helpers are to say.
    down = cast("tuple[datetime, datetime, dict[str, str]] | None", None)
    _use_instance_code(config_dir)
    with (
        _batched_commits(config_dir),
        freezegun.freeze_time(start, tick=True) as frozen,
    ):

        async def boot() -> Any:
            """Home Assistant, set up but not started."""
            made = await bootstrap.async_setup_hass(
                RuntimeConfig(config_dir=str(config_dir), skip_pip=True)
            )
            if made is None:
                raise RuntimeError("Home Assistant failed to set up for the backfill")
            return made

        async def started(hass: Any) -> None:
            """Start it, and wait until it has nothing left to do."""
            await hass.async_start()
            # The instance logs its integrations at debug for live work;
            # over a month that is gigabytes and most of the time. Warnings
            # only here, without touching the instance's own configuration.
            if quiet := {
                mock_config.debug_logger(notes["domain"]): "warning"
                for notes in instance.integrations.values()
            }:
                await hass.services.async_call(
                    "logger", "set_level", quiet, blocking=True
                )
            await _settle(hass)

        hass = await boot()
        # Shut down whatever happens from here, so a failure part-way still
        # runs Home Assistant's stop and final writes; the error carries on.
        try:
            await started(hass)
            reported = _real_seconds()
            next_drain = start + DRAIN_EVERY

            async def come_back(at: datetime) -> None:
                """Start again, with the house as it has become meanwhile."""
                nonlocal hass, down, restarts
                assert down is not None
                since, _, helpers = down
                frozen.move_to(at)
                with mock_config.starting_with(config_dir, helpers):
                    hass = await boot()
                    down = None
                    await started(hass)
                # Told last, as a later stretch's truth covers it again.
                truth.gap(since, at)
                restarts += 1

            async def live(
                lived: list[Change], first: datetime, last: datetime
            ) -> None:
                """Apply ``lived`` through the clock, ``first`` to ``last``."""
                nonlocal stops, reported, next_drain, down
                off = outages(
                    instance.profile.downtime,
                    first,
                    last,
                    time_zone=str(instance.meta["time_zone"]),
                    seed=household_seed or seed,
                )
                done = 0
                for step in steps(
                    lived, off, last, down_until=down[1] if down else None
                ):
                    change = step.change
                    done += change is not None
                    if step.kind == "down":
                        assert step.until is not None
                        stops += await _advance_to(hass, frozen, step.at)
                        await _drain_recorder(hass, frozen)
                        helpers = mock_config.helper_states(
                            (state.entity_id, state.state)
                            for state in hass.states.async_all()
                        )
                        await hass.async_stop()
                        allow_another_setup()
                        down = (step.at, step.until, helpers)
                    elif step.kind == "up":
                        await come_back(step.at)
                    elif step.kind == "missed":
                        assert change is not None
                        assert down is not None
                        # A press nobody hears leaves nothing behind.
                        if not change.knob.startswith("input_button."):
                            down[2][change.knob] = change.state
                    else:
                        assert change is not None
                        stops += await _advance_to(hass, frozen, change.at)
                        if change.at >= next_drain:
                            await _drain_recorder(hass, frozen)
                            next_drain = change.at + DRAIN_EVERY
                        await _apply(hass, change.knob, change.state)
                    if _real_seconds() - reported >= _REPORT_EVERY:
                        reported = _real_seconds()
                        share = (step.at - first) / (last - first)
                        log(
                            f"  {share:5.1%}  "
                            f"{dt_util.as_local(step.at):%a %d %b %H:%M}"
                            f"  {done}/{len(lived)} changes"
                            f"  {_real_seconds() - wall:.0f}s"
                        )

            await live(changes, start, end)
            # The real present moved on while that ran, perhaps by hours for a
            # long backfill, and the sensors stood where the plan left them
            # for all of it. Live that stretch too, and the one that took,
            # until the clock has caught up (each pass is shorter than the
            # one before: it replays faster than real time).
            lived_to = end
            passes = 0
            while until is None and (
                span := catch_up_span(
                    lived_to, freezegun.api.real_datetime.now(dt_util.UTC)
                )
            ):
                passes += 1
                first, last = span
                last = last.replace(microsecond=0)
                more = [
                    change
                    for change in simulate.plan(
                        instance.profile,
                        start=first,
                        hours=(last - first).total_seconds() / 3600,
                        time_zone=str(instance.meta["time_zone"]),
                        seed=f"{seed}:caught-up:{passes}",
                        household_seed=household_seed or seed,
                        carry_state=True,
                        truth=truth,
                    )
                    if change.knob
                ]
                took = timedelta(seconds=round((last - first).total_seconds()))
                log(
                    f"backfill: catching up the {took} it took, {len(more)} sensor changes"
                )
                # Just before, for an outage that begins right there.
                await live(more, first - timedelta(microseconds=1), last)
                changes += more
                lived_to = last
            if down is not None:
                # The history ends in an outage: cut it short.
                now = freezegun.api.real_datetime.now(dt_util.UTC)
                await come_back(end if until is not None else now)
            # Catch up to the real present, which moved on while this ran
            # (not when told where to end).
            while until is None and (
                (now := freezegun.api.real_datetime.now(dt_util.UTC)) > dt_util.utcnow()
            ):
                stops += await _advance_to(hass, frozen, now)
            if until is not None:
                stops += await _advance_to(hass, frozen, end)
            # Everything written before the stop, whose final write has a
            # time limit.
            await _drain_recorder(hass, frozen)
        finally:
            if down is None:
                await hass.async_stop()
    log(
        f"backfill: done in {_real_seconds() - wall:.0f}s ({stops} clock stops"
        + (f", Home Assistant off {restarts} times" if restarts else "")
        + ")"
    )
    return {"changes": len(changes), "stops": stops}


def run(
    config_dir: Path,
    *,
    days: float,
    seed: str,
    household_seed: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> None:
    """Backfill an instance in a separate process.

    ``since`` begins there instead of ``days`` ago (catching a restored
    snapshot up to now). ``until`` ends there instead of now (``days``
    before it), so builds given the same one are paired.

    Progress lines reach the terminal. Everything the process writes to
    stderr -- Home Assistant's console output and any traceback, including
    one from before Home Assistant's own logging starts -- goes to
    ``backfill.log`` in the instance directory, beside its
    ``home-assistant.log``.

    On Ctrl-C the process gets the same interrupt and stops Home Assistant
    cleanly; it is given ``_SHUTDOWN_GRACE`` seconds to, and only then
    terminated. Whatever happens, the instance's ``configuration.yaml`` is
    left as it was: if the process didn't get to restore it, this does.

    Raises:
        RuntimeError: If the backfill process fails, quoting the end of
            ``backfill.log``.
    """
    from .instance import child_environment  # noqa: PLC0415

    config_file = config_dir / "configuration.yaml"
    original_config = (
        config_file.read_text(encoding="utf-8") if config_file.exists() else None
    )
    stderr_log = config_dir / "backfill.log"
    try:
        with stderr_log.open("w", encoding="utf-8") as stderr:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "harness.backfill",
                    str(config_dir),
                    str(days),
                    "--seed",
                    seed,
                    *(
                        ["--household-seed", household_seed]
                        if household_seed is not None
                        else []
                    ),
                    *(["--since", since.isoformat()] if since is not None else []),
                    *(["--until", until.isoformat()] if until is not None else []),
                ],
                stderr=stderr,
                env=child_environment(),
            )
            try:
                returncode = process.wait()
            except KeyboardInterrupt:
                _stop_child(process)
                raise
    finally:
        if (
            original_config is not None
            and config_file.read_text(encoding="utf-8") != original_config
        ):
            config_file.write_text(original_config, encoding="utf-8")
    if returncode != 0:
        tail = stderr_log.read_text(encoding="utf-8").splitlines()[-15:]
        raise RuntimeError(
            f"backfill failed (exit {returncode}); see {stderr_log} "
            f"and {config_dir / 'home-assistant.log'}\n" + "\n".join(tail)
        )


#: Seconds a backfill process gets to stop Home Assistant after Ctrl-C.
_SHUTDOWN_GRACE = 60.0


def _stop_child(process: subprocess.Popen[bytes]) -> None:
    """Let an interrupted backfill finish shutting down, then make sure.

    A second Ctrl-C during the grace period ends it at once.
    """
    try:
        process.wait(timeout=_SHUTDOWN_GRACE)
    except subprocess.TimeoutExpired, KeyboardInterrupt:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired, KeyboardInterrupt:
            # Reaped before returning, so the caller restores the
            # configuration only once nothing can rewrite it.
            process.kill()
            process.wait()


def aware_time(text: str) -> datetime:
    """An argparse type: an ISO time with a UTC offset.

    Raises:
        argparse.ArgumentTypeError: If it isn't one, or has no offset (a
            naive time can't be placed against the instance's clock).
    """
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an ISO time") from None
    if value.tzinfo is None or value.utcoffset() is None:
        raise argparse.ArgumentTypeError(
            f"{text!r} has no UTC offset; add one, e.g. +00:00"
        )
    return value


def main(argv: list[str] | None = None) -> int:
    """Entry point for the backfill process."""
    parser = argparse.ArgumentParser(prog="python -m harness.backfill")
    parser.add_argument("config_dir", type=Path)
    parser.add_argument("days", type=float)
    parser.add_argument("--seed", default="backfill")
    parser.add_argument(
        "--household-seed",
        default=None,
        help="seed for the household's lives, --seed by default",
    )
    parser.add_argument(
        "--since",
        type=aware_time,
        default=None,
        help="begin here (ISO time with offset) instead of DAYS ago",
    )
    parser.add_argument(
        "--until",
        type=aware_time,
        default=None,
        help="end here instead of now; ahead of now only on a throwaway copy",
    )
    args = parser.parse_args(argv)
    _patch_freezegun()

    def log(line: str) -> None:
        print(line, flush=True)

    asyncio.run(
        replay(
            args.config_dir,
            days=args.days,
            seed=args.seed,
            household_seed=args.household_seed,
            log=log,
            since=args.since,
            until=args.until,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
