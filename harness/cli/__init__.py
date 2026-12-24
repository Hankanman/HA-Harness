"""Command line interface for the test harness.

``harness --help`` lists the commands; each one takes ``--help`` of its own.
Plugins add commands and options of their own (``harness.plugins``), so what
is listed depends on the project the harness runs in.

The helpers here (building from arguments, starting, colour) are what a
plugin's own commands are written with.
"""

from ..instance import Instance, InstanceError
from .arguments import (
    DEFAULT_ROOT,
    NONE,
    add_build_arguments,
    add_history_arguments,
    add_seed_arguments,
    add_target_arguments,
    instance_path,
    positive_float,
    project,
)
from .commands import (
    cmd_destroy,
    cmd_info,
    cmd_new,
    cmd_plugins,
    cmd_restore,
    cmd_snapshot,
    cmd_snapshots,
    cmd_start,
    cmd_stop,
    cmd_swap,
    cmd_tui,
)
from .output import BOLD, DIM, GREEN, PROG, RED, RESET, colour, run_checks
from .parser import build_parser, main
from .running import (
    after_command,
    build,
    chosen_integrations,
    ensure_running,
    start,
    stopped_on_failure,
)

__all__ = [
    "BOLD",
    "DEFAULT_ROOT",
    "DIM",
    "GREEN",
    "NONE",
    "PROG",
    "RED",
    "RESET",
    "Instance",
    "InstanceError",
    "add_build_arguments",
    "add_history_arguments",
    "add_seed_arguments",
    "add_target_arguments",
    "after_command",
    "build",
    "build_parser",
    "chosen_integrations",
    "cmd_destroy",
    "cmd_info",
    "cmd_new",
    "cmd_plugins",
    "cmd_restore",
    "cmd_snapshot",
    "cmd_snapshots",
    "cmd_start",
    "cmd_stop",
    "cmd_swap",
    "cmd_tui",
    "colour",
    "ensure_running",
    "instance_path",
    "main",
    "positive_float",
    "project",
    "run_checks",
    "start",
    "stopped_on_failure",
]
