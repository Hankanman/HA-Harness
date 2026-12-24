"""The commands every harness has."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path
import socket
import sys
import time

from .. import backfill, plugins, snapshots, sources, storage, swap
from ..instance import Instance, InstanceError, free_port
from ..instance.base import safe_name
from ..plugins import plugin_label
from .arguments import instance_path, project
from .output import BOLD, GREEN, PROG, RED, YELLOW, colour
from .running import build, signals_as_ctrl_c, start, stopped_on_failure


def cmd_new(args: argparse.Namespace) -> int:
    """Create an instance and, unless told not to, start it."""
    instance = build(args, args.available)
    if args.no_start:
        print(f"\nstart it with: {PROG} start --dir {instance.path}")
        return 0
    return start(instance, follow=not args.detach, simulating=not args.no_simulate)


def cmd_start(args: argparse.Namespace) -> int:
    """Start an existing instance."""
    instance = Instance.load(instance_path(args))
    return start(instance, follow=not args.detach, simulating=not args.no_simulate)


def cmd_stop(args: argparse.Namespace) -> int:
    """Stop a running instance."""
    instance = Instance.load(instance_path(args))
    instance.stop()
    print(f"stopped {instance.path}")
    return 0


def cmd_destroy(args: argparse.Namespace) -> int:
    """Stop and delete an instance, even one that was never finished."""
    instance = Instance.load(instance_path(args), building=True)
    path = instance.path
    instance.destroy()
    print(f"destroyed {path}")
    return 0


def _port_free(port: int) -> bool:
    """Whether a localhost port can be listened on now."""
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def cmd_snapshot(args: argparse.Namespace) -> int:
    """Snapshot an instance, stopping it for the copy if it is running."""
    instance = Instance.load(instance_path(args))
    was_running = instance.is_running()
    was_simulating = instance.simulator_running()
    if was_running:
        print(f"stopping {instance.path} for the snapshot ...")
        instance.stop()
    label = safe_name(args.label or instance.path.name, "snapshot label")
    # A running instance is started again whatever happens to the copy (a
    # full disk, say), simulating if it was; the copy's own error still
    # carries on.
    try:
        snapshot = snapshots.create(instance, label)
    except BaseException:
        if was_running:
            try:
                _ = start(instance, follow=False, simulating=was_simulating)
            except Exception as err:  # noqa: BLE001 - the snapshot's error matters more
                print(f"could not start {instance.path} again: {err}", file=sys.stderr)
        raise
    size = snapshot.path.stat().st_size / 1e6
    until = snapshot.lived_until
    print(f"{colour('saved', GREEN)} {snapshot.path} ({size:.0f} MB)")
    if until:
        print(f"  lived until   {until.astimezone():%a %d %b %Y %H:%M}")
    print(f"  restore with: {PROG} restore {label} --name <instance>")
    # After the report, so a failed restart cannot hide that it was saved.
    if was_running:
        _ = start(instance, follow=False, simulating=was_simulating)
    return 0


def cmd_snapshots(_args: argparse.Namespace) -> int:
    """List the snapshots."""
    problems: list[str] = []
    found = snapshots.all_snapshots(problems=problems)
    for problem in problems:
        print(f"{colour('warning', YELLOW)}: {problem} (left out)", file=sys.stderr)
    if not found:
        print(f"no snapshots in {snapshots.SNAPSHOT_DIR}")
        return 0
    for snapshot in found:
        until = snapshot.lived_until
        manifest = snapshot.manifest
        lived = (
            f"lived until {until.astimezone():%a %d %b %H:%M}"
            if until
            else "no recorder history"
        )
        print(
            f"{snapshot.label:20s} {manifest.get('profile') or '?':10s} {lived}  "
            f"{snapshot.path.stat().st_size / 1e6:6.0f} MB  "
            f"from {manifest.get('source')} at {manifest.get('commit')}"
        )
    return 0


def cmd_swap(args: argparse.Namespace) -> int:
    """Change an integration's version, keep what is saved, and start again."""
    instance = Instance.load(instance_path(args))
    plugin, text = plugins.resolve(args.to, args.available)
    swap.check(instance, plugin)
    source = sources.resolve(plugin, text, project())
    if warning := sources.stale(source):
        print(f"warning: {warning}", file=sys.stderr)
    notes = instance.integrations[plugin.name]
    was = f"{notes['version']} ({sources.describe_installed(notes)})"

    if source.kind == sources.RELEASE:
        # Before anything is stopped, as this is what can fail.
        _ = sources.download_release(source, plugin.domain, plugin.release_asset)
    if was_running := instance.is_running():
        print(f"stopping {instance.path} ...")
        instance.stop()
    entries_were = swap.entry_versions(instance.path, plugin.domain)
    try:
        with signals_as_ctrl_c():
            swap.replace_code(instance, plugin, source)
    except BaseException:
        print(
            f"{plugin.name} is still {was}"
            + (", and the instance is stopped" if was_running else ""),
            file=sys.stderr,
        )
        raise
    notes = instance.integrations[plugin.name]
    now = f"{notes['version']} ({sources.describe_installed(notes)})"
    print(f"{colour('swapped', GREEN)} {plugin.name}\n  from          {was}")
    print(f"  to            {now}")
    if args.no_start:
        print(f"\nstart it with: {PROG} start --dir {instance.path}")
        return 0

    swap.set_log_aside(instance)
    print(f"\nstarting {instance.path} ...")
    found: list[str] = []
    with stopped_on_failure(instance):
        _ = instance.start()
        try:
            _ = instance.wait_until_ready()
        except InstanceError as err:
            # A result to report, not a reason to stop: the instance is left
            # running to look into.
            found.append(str(err).splitlines()[0])
        instance.wait_for_running()
        if not args.no_simulate and instance.meta["profile"] is not None:
            _ = instance.start_simulator()
        print(f"waiting {args.wait:g}s for what it does next ...")
        time.sleep(args.wait)
        if not instance.is_running():
            raise InstanceError(
                f"Home Assistant stopped by itself:\n{instance.log_tail()}"
            )
    entries = instance.client().config_entries(plugin.domain)
    entries_are = swap.entry_versions(instance.path, plugin.domain)
    for entry_id, (title, version) in entries_are.items():
        _, before = entries_were.get(entry_id, (title, "-"))
        print(f"  entry         {title}: {before} -> {version}")
    errors = swap.logged_errors(instance.path)
    for error in errors:
        print(f"  {colour('logged', YELLOW)}        {error}")
    found += swap.problems(plugin.domain, entries, errors)
    for problem in found:
        print(f"{colour('problem', RED)}: {problem}")
    print(f"{colour('running', GREEN)} {instance.base_url}")
    print(f"\nstop it with:  {PROG} stop --dir {instance.path}")
    return 1 if found else 0


def cmd_restore(args: argparse.Namespace) -> int:
    """Restore a snapshot, backfill the time since it last lived, and start it."""
    # Asked for by number: fail before touching anything, rather than hand out
    # another port.
    if args.port is not None and not _port_free(args.port):
        print(f"{colour('error', RED)}: port {args.port} is in use", file=sys.stderr)
        return 1
    try:
        snapshot = snapshots.find(args.snapshot)
        path = instance_path(args)
        instance = snapshots.unpack(snapshot, path, force=args.force)
    except snapshots.SnapshotError as err:
        print(err, file=sys.stderr)
        return 1
    print(f"{colour('restored', GREEN)} {snapshot.label} into {path}")

    if args.port is not None:
        port = args.port
    else:
        port = instance.port
        if not port or not _port_free(port):
            port = free_port()
            print(f"  port          {port} (the snapshot's {instance.port} is in use)")
    # Always pinned again, to loopback: a snapshot from before the loopback
    # fix would otherwise keep listening on every interface.
    storage.write_http_config(path, port)
    if port != instance.port:
        instance.meta["port"] = port
        instance.save()

    until = snapshot.lived_until
    # Plain Home Assistant has recorder history too, but no house to live the
    # gap with.
    if (
        until is not None
        and not args.no_catch_up
        and instance.meta.get("profile") is not None
    ):
        gap = datetime.now(UTC) - until
        if gap > timedelta(minutes=1):
            print(f"  catching up   {gap} since it last lived")
            try:
                backfill.run(
                    path,
                    days=0,
                    seed=datetime.now(UTC).isoformat(),
                    # The people are the ones the build lived, not new ones.
                    household_seed=str(instance.meta.get("seed", "")) or None,
                    since=until,
                )
            except RuntimeError as err:
                print(
                    f"{colour('error', RED)}: catching up failed, so {path} is "
                    f"restored but has not lived the gap: {err}\n"
                    f"start it as it is with: {PROG} start --dir {path}",
                    file=sys.stderr,
                )
                return 1
    if args.no_start:
        print(f"\nstart it with: {PROG} start --dir {path}")
        return 0
    return start(instance, follow=not args.detach, simulating=not args.no_simulate)


def cmd_info(args: argparse.Namespace) -> int:
    """Print what an instance is and whether it is running."""
    instance = Instance.load(instance_path(args))
    running = instance.is_running()
    print(f"{colour(str(instance.path), BOLD)}")
    print(f"  state         {'running' if running else 'stopped'}")
    print(f"  url           {instance.base_url}")
    for key in ("profile", "days", "seed", "time_zone"):
        print(f"  {key:13s} {instance.meta[key]}")
    for name, notes in instance.integrations.items():
        source = sources.describe_installed(notes)
        print(f"  {name:13s} {notes.get('version')} ({source})")
    if rows := instance.meta.get("rows"):
        for table, count in rows.items():
            if count:
                print(f"  {table:13s} {count} rows")
    return 0


def cmd_plugins(args: argparse.Namespace) -> int:
    """List the plugins and where each finds its integration."""
    defaults = plugins.default_integrations(project())
    for name, plugin in sorted(args.available.items()):
        marker = (
            " (default)" if name in {plugins.split_spec(s)[0] for s in defaults} else ""
        )
        local = plugin.local_path(project())
        print(f"{colour(name, BOLD)}{marker}  {plugin_label(plugin)}")
        print(f"  local         {local or 'no checkout here'}")
        print(f"  releases      {plugin.github or 'none'}")
    return 0


def cmd_tui(args: argparse.Namespace) -> int:
    """Open the terminal UI."""
    from .. import tui  # noqa: PLC0415 - Textual is slow to import

    return tui.run(Path(args.root) if args.root else None)


def cmd_scaffold(args: argparse.Namespace) -> int:
    """Start a new custom integration, already wired for the harness."""
    from .. import scaffold  # noqa: PLC0415

    interactive = not args.yes and sys.stdin.isatty()
    try:
        spec = scaffold.ask_spec(
            args.domain,
            {
                "name": args.name,
                "github": args.github,
                "behaviour": args.behaviour,
                "platforms": args.platform,
                "options_flow": args.options_flow,
                "tests": args.tests,
                "ci": args.ci,
                "hacs": args.hacs,
                "license": args.license,
            },
            ask=input,
            interactive=interactive,
        )
        target = Path(args.dir) if args.dir else Path(spec.repo)
        if interactive and not args.dir:
            answer = input(f"Directory [{target}]: ").strip()
            target = Path(answer) if answer else target
        written = scaffold.write(spec, target, force=args.force, git=args.git)
    except scaffold.ScaffoldError as err:
        print(f"{colour('error', RED)}: {err}", file=sys.stderr)
        return 2
    except EOFError, KeyboardInterrupt:
        print("\nnothing written", file=sys.stderr)
        return 130
    print(f"{colour('created', GREEN)} {spec.name} in {target} ({len(written)} files)")
    print(f"\nnext, from {target}:")
    print(
        "  uvx ha-harness new --name demo --days 2    # a house, around your integration"
    )
    if spec.behaviour == "occupancy":
        print("  uvx ha-harness score --name demo           # grade it")
    print("  grep -rn TODO custom_components             # where your code goes")
    return 0
