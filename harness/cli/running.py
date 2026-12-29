"""Building and starting instances for a command."""

from __future__ import annotations

import argparse
from collections.abc import Generator
import contextlib
import signal
import sys
import threading
import time
from types import FrameType

from .. import plugins, simulate, sources
from ..instance import DEFAULT_PASSWORD, DEFAULT_USERNAME, Instance
from ..plugins import Plugin, PluginError
from .arguments import NONE, instance_path, project
from .output import GREEN, PROG, colour


def chosen_integrations(
    args: argparse.Namespace, available: dict[str, Plugin]
) -> list[tuple[Plugin, sources.Source]]:
    """What ``--with`` (or the project's default) asks to install, resolved.

    Raises:
        PluginError: If a plugin or source can't be found.
    """
    specs = args.integrations
    if specs is None:
        specs = plugins.default_integrations(project())
    if NONE in specs:
        if len(specs) > 1:
            raise PluginError(
                f"--with {NONE} stands alone (a bare house, nothing installed); "
                f"drop it or the other --with values ({', '.join(specs)})"
            )
        return []
    chosen: list[tuple[Plugin, sources.Source]] = []
    for spec in specs:
        plugin, text = plugins.resolve(spec, available)
        if plugin.part:
            # Part of the harness: nothing to download, so no source to find.
            chosen.append((plugin, sources.Source(sources.LOCAL, "")))
            continue
        chosen.append((plugin, sources.resolve(plugin, text, project())))
    return chosen


def build(args: argparse.Namespace, available: dict[str, Plugin]) -> Instance:
    """Create an instance from build arguments.

    Args:
        args: Parsed arguments.
        available: The plugins.

    Returns:
        The created instance.
    """
    path = instance_path(args)
    chosen = chosen_integrations(args, available)
    for plugin, source in chosen:
        print(f"installing    {plugin.name} from {source.describe()}")
        if warning := sources.stale(source):
            print(f"warning: {warning}", file=sys.stderr)
    instance = Instance.create(
        path,
        profile_name=args.profile,
        integrations=chosen,
        options=vars(args),
        days=args.days,
        seed=args.seed,
        time_zone=args.time_zone,
        port=args.port,
        frontend=not args.no_frontend,
        force=args.force,
        backfill=not getattr(args, "seed_db", False),
        until=args.until,
        without=args.without,
    )
    rows = instance.meta["rows"]
    print(f"{colour('created', GREEN)} {path}")
    if instance.meta["profile"] is None:
        print("  profile       none (plain Home Assistant)")
    else:
        print(
            f"  profile       {instance.meta['profile']} "
            f"({len(instance.profile.areas)} areas)"
        )
    for name, notes in instance.integrations.items():
        print(f"  integration   {name} {notes['version']}")
    if not instance.integrations:
        print("  integration   none")
    if args.without:
        print(f"  not told of   {', '.join(args.without)}")
    print(f"  time zone     {args.time_zone}")
    if instance.meta.get("seeding") == "backfill":
        print(f"  backfilled    {args.days} days, lived through Home Assistant")
    elif rows:
        summary = ", ".join(
            f"{count} {table}" for table, count in rows.items() if count
        )
        print(f"  seeded        {args.days} days -- {summary}")
    else:
        print("  seeded        no history")
    return instance


@contextlib.contextmanager
def signals_as_ctrl_c() -> Generator[None]:
    """Let SIGTERM and SIGHUP interrupt like Ctrl-C while the block runs.

    Home Assistant runs in its own session, so none of these reach it: what
    reaches the harness has to stop it. Only the main thread can take a
    signal handler.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def interrupt(_signum: int, _frame: FrameType | None) -> None:
        raise KeyboardInterrupt

    wanted = [signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])]
    previous = [(number, signal.signal(number, interrupt)) for number in wanted]
    try:
        yield
    finally:
        for number, handler in previous:
            _ = signal.signal(number, handler)


def _stop_quietly(instance: Instance) -> None:
    """Stop an instance on the way out of something else failing."""
    try:
        instance.stop()
    except Exception as err:  # noqa: BLE001 - the original failure matters more
        print(f"could not stop {instance.path}: {err}", file=sys.stderr)


def start(instance: Instance, *, follow: bool, simulating: bool = True) -> int:
    """Start an instance and report how to reach it.

    Whatever stops this before the instance is ready (Ctrl-C, SIGTERM,
    SIGHUP, an error) stops the instance too: Home Assistant is in its own
    session, so it would otherwise carry on with nobody told.

    Args:
        instance: The instance to start.
        follow: Stay in the foreground and stop the instance on Ctrl-C.
        simulating: Run the live simulation alongside it, moving the mock
            sensors through the profile's routine until it stops.

    Returns:
        Process exit code.
    """
    print(f"\nstarting {instance.path} ...")
    ready = False
    with signals_as_ctrl_c():
        try:
            _ = instance.start()
            statuses = instance.wait_until_ready()
            instance.wait_for_running()
            ready = True
            print(f"{colour('running', GREEN)} {instance.base_url}")
            print(f"  login         {DEFAULT_USERNAME} / {DEFAULT_PASSWORD}")
            print(f"  token         {instance.meta['token']}")
            for name, status in statuses.items():
                print(f"  {name:13s} {status}")
            print(f"  log           {instance.path / 'home-assistant.log'}")
            if simulating and instance.meta["profile"] is not None:
                pid = instance.start_simulator()
                print(
                    f"  simulating    pid {pid}, log {instance.simulator_log_path}; "
                    f"{simulate.PAUSE_SWITCH} on pauses it"
                )

            if not follow:
                print(f"\nstop it with:  {PROG} stop --dir {instance.path}")
                return 0

            print("\nCtrl-C to stop the instance.")
            while instance.is_running():
                time.sleep(1.0)
        except KeyboardInterrupt:
            print(
                "\nstopping ..."
                if ready
                else "\ninterrupted before it was ready; stopping ..."
            )
            _stop_quietly(instance)
            print("stopped")
            return 0 if ready else 130
        except BaseException:
            _stop_quietly(instance)
            raise
    instance.stop()
    print("stopped")
    return 0


@contextlib.contextmanager
def stopped_on_failure(instance: Instance) -> Generator[None]:
    """Stop an instance this block started if the block doesn't finish."""
    with signals_as_ctrl_c():
        try:
            yield
        except BaseException:
            _stop_quietly(instance)
            raise


def ensure_running(instance: Instance) -> None:
    """Start an instance if it isn't running, and wait until it is ready.

    One this starts is stopped again if the wait is interrupted or fails;
    one that was already running is left alone.
    """
    running = instance.is_running()
    if not running:
        print(f"starting {instance.path} ...")
    with contextlib.nullcontext() if running else stopped_on_failure(instance):
        if not running:
            _ = instance.start()
        _ = instance.wait_until_ready()
        instance.wait_for_running()


def after_command(command: str, args: argparse.Namespace, instance: Instance) -> int:
    """Run every installed integration's plugin after a command.

    Returns:
        The first non-zero exit code, else 0.
    """
    for plugin, _notes in instance.plugins():
        if code := plugin.after_command(command, args, instance):
            return code
    return 0
