"""A throwaway instance: building, opening and destroying one."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import contextlib
from datetime import datetime
import json
from pathlib import Path
import shutil
from typing import Any, cast

from .. import plugins
from ..plugins import BuildContext, Plugin
from ..profiles import DEFAULT_PROFILE, ProfileError, resolve_profile
from ..sources import Source
from . import build
from .base import MARKER, PROFILE_FILE, InstanceError, free_port
from .integrations import Installed


class Instance(Installed):
    """A throwaway instance: building, opening and destroying one."""

    __slots__ = ()

    # -- construction ---------------------------------------------------

    @classmethod
    def create(
        cls,
        path: Path,
        *,
        profile_name: str | None = None,
        integrations: Sequence[tuple[Plugin, Source]] = (),
        options: Mapping[str, Any] | None = None,
        days: int,
        seed: int,
        time_zone: str,
        port: int,
        frontend: bool = True,
        force: bool = False,
        backfill: bool = False,
        until: datetime | None = None,
        without: Sequence[str] = (),
    ) -> Instance:
        """Build a new instance directory, seeded and ready to start.

        Args:
            path: Directory to create. Must not already exist unless
                ``force``.
            profile_name: Profile to build. Without one the instance is
                plain Home Assistant, unless an integration requires a house,
                which is then the default profile.
            integrations: What to install, and from where. Each plugin
                configures its integration for the profile before the
                instance first starts.
            options: Every parsed command line option, for the plugins.
            days: Days of synthetic history to generate, 0 for none.
            seed: Random seed for history generation.
            time_zone: IANA time zone for the instance.
            port: Port to listen on, or 0 to pick a free one.
            frontend: Whether to load the frontend.
            force: Replace an existing harness instance at this path.
            backfill: Live the days through Home Assistant on a fast clock
                (``harness.backfill``). Otherwise the plugins write the
                generated history straight into their integrations' stores
                (``new --seed-db``), which only some can.
            until: End the history here instead of now. Two instances built
                with the same ``until`` and ``seed`` live identical histories,
                which is what pairs an A/B comparison; without it each build's
                window starts a little later and its sensors differ.
            without: Sensors the integrations aren't told of (``leave_out``).

        Returns:
            The created instance.

        Raises:
            InstanceError: If the path exists and cannot be replaced, or an
                integration can't be installed or set up.
        """
        if path.exists():
            if not force:
                raise InstanceError(
                    f"{path} already exists; pass --force to replace it"
                )
            # Stop it first: left running, it writes into its replacement.
            if (path / MARKER).is_file():
                with contextlib.suppress(InstanceError):
                    cls.load(path, building=True).stop()
            cls._remove_tree(path)

        builtins, integrations = build.parts_for(profile_name, integrations)
        try:
            profile = (
                resolve_profile(profile_name or DEFAULT_PROFILE) if builtins else None
            )
        except ProfileError as err:
            raise InstanceError(str(err)) from err
        port = port or free_port()

        path.mkdir(parents=True)
        # Mark the directory as ours before seeding anything: if a step below
        # raises, the half-built instance can still be replaced with --force.
        # The real marker overwrites this once the build completes.
        (path / MARKER).write_text(json.dumps({"building": True}), encoding="utf-8")

        base = BuildContext(
            config_dir=path,
            profile=profile,
            code_dir=path / "custom_components",
            options=dict(options or {}),
            time_zone=time_zone,
            days=days,
            seed=seed,
            until=until,
            backfill=backfill,
        )
        try:
            setup = build.configure(base, builtins, integrations, without=without)
            build.write_configuration(base, setup, port=port, frontend=frontend)
            rows = (
                build.seed_database(base, setup, integrations)
                if profile is not None and days > 0 and not backfill
                else {}
            )
        except BaseException:
            # A refused setting, usually: nothing in there is worth keeping,
            # and it would only stop the corrected command. A failure further
            # on leaves what it had, with the log of the history it lived.
            cls._remove_tree(path)
            raise

        instance = cls(
            path=path,
            meta={
                "profile": profile.name if profile else None,
                # Where a plugin's house or plugin is found again from: they
                # are looked up from the directory the harness runs in, which
                # is not always the project that built this.
                "project": str(Path.cwd().resolve()),
                "integrations": setup.installed,
                # No house, no history.
                "days": days if profile else 0,
                "seed": seed,
                "seeding": (
                    "backfill" if profile and backfill and days > 0 else "database"
                ),
                "without": list(without),
                "time_zone": time_zone,
                "port": port,
                "frontend": frontend,
                "rows": rows,
                "token": None,
                "refresh_token": None,
                "pid": None,
                "until": until.isoformat() if until is not None else None,
            },
        )
        if (
            profile is not None
            and profile_name
            and profile_name.lower().endswith((".yaml", ".yml"))
        ):
            # Built from a file: keep a copy, so the instance never needs it again.
            _ = shutil.copyfile(profile_name, path / PROFILE_FILE)
        instance.save()
        for builtin in builtins:
            builtin.after_create(instance, base)
        for plugin, _source in integrations:
            plugin.after_create(instance, setup.contexts[plugin.name])
        return instance

    @classmethod
    def load(cls, path: Path, *, building: bool = False) -> Instance:
        """Open an existing instance directory.

        An instance built before integrations were plugins has no
        ``integrations`` in its notes; the plugins are asked to fill it in.

        Args:
            path: The instance directory.
            building: Open one whose build didn't finish too, which only
                destroying or replacing it needs.

        Returns:
            The instance.

        Raises:
            InstanceError: If the directory is not a harness instance, its
                notes are unreadable, or its build never finished.
        """
        marker = path / MARKER
        if not marker.is_file():
            raise InstanceError(f"{path} is not a harness instance (no {MARKER})")
        try:
            meta: Any = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise InstanceError(
                f"{marker} can't be read ({err}); destroy {path} or rebuild it "
                "with `new --force`"
            ) from err
        if not isinstance(meta, dict):
            raise InstanceError(
                f"{marker} is not what the harness wrote; destroy {path} or "
                "rebuild it with `new --force`"
            )
        meta = cast("dict[str, Any]", meta)
        if meta.get("building") and not building:
            raise InstanceError(
                f"{path} was never finished: an earlier `new` failed or was "
                f"interrupted (see {path / 'backfill.log'} if it got that far). "
                "Run `destroy` on it, or `new --force` to build it again"
            )
        instance = cls(path=path, meta=meta)
        if "integrations" not in instance.meta and "building" not in instance.meta:
            instance.meta["integrations"] = {}
            for plugin in plugins.available(Path.cwd()).values():
                plugin.migrate_meta(instance.meta)
            instance.save()
        return instance

    @staticmethod
    def _remove_tree(path: Path) -> None:
        """Delete an instance directory, refusing anything unmarked.

        Args:
            path: Directory to delete.

        Raises:
            InstanceError: If the directory has no marker file.
        """
        if not (path / MARKER).is_file():
            raise InstanceError(
                f"refusing to delete {path}: no {MARKER}, so it was not built by the harness"
            )
        shutil.rmtree(path)

    def destroy(self) -> None:
        """Stop the instance if running and delete its directory."""
        self.stop()
        self._remove_tree(self.path)
