"""The house itself: its rooms, and mock devices in them.

Links the ``harness_devices`` integration into the instance, seeds the
profile's areas and the config entry that creates its devices, and adds the
helpers and template entities behind them to the configuration.
"""

from __future__ import annotations

from pathlib import Path
import shutil

from .. import mock_config, storage
from . import BuildContext, Configured, Plugin

#: The mock devices integration shipped with the harness.
DEVICES_INTEGRATION = (
    Path(__file__).resolve().parents[1] / "integration" / mock_config.DEVICES_DOMAIN
)


def link_devices(path: Path) -> None:
    """Link the harness's mock devices integration into an instance.

    ``custom_components`` is a real directory with one entry per
    integration; an instance from before that, whose ``custom_components``
    was a single link, is converted.

    Args:
        path: The instance directory.
    """
    target = path / "custom_components"
    if target.is_symlink() or target.is_file():
        target.unlink()
    link_integration(path, DEVICES_INTEGRATION)


def link_integration(path: Path, integration: Path) -> None:
    """Link one of the harness's own integrations into an instance."""
    target = path / "custom_components"
    target.mkdir(exist_ok=True)
    link = target / integration.name
    if link.is_symlink() or link.is_file():
        link.unlink()
    elif link.exists():
        shutil.rmtree(link)
    link.symlink_to(integration, target_is_directory=True)


class Devices(Plugin):
    """The rooms and mock devices of the instance's profile."""

    name = "devices"
    domain = mock_config.DEVICES_DOMAIN
    title = "Mock devices"
    part = True
    requires = ("backfill",)

    def configure(self, context: BuildContext) -> Configured:
        """Link the integration, create the rooms and describe the devices."""
        assert context.profile is not None
        link_devices(context.config_dir)
        storage.write_area_registry(context.config_dir, context.profile)
        return Configured(
            entries=[storage.devices_entry(context.profile)],
            config=mock_config.profile_sections(context.profile),
        )

    def restore_code(self, config_dir: Path) -> None:
        """Link the integration again."""
        link_devices(config_dir)


plugin = Devices()
