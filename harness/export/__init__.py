"""Many homes as files: what their sensors reported, and what was true.

For developing something that learns from sensor histories. A home here is
the one ``new`` would build from the same profile, seed and days, worked out
without running Home Assistant: ``recorded`` turns the harness's plan into the
states a recorder would hold, ``files`` writes them, and ``command`` is
``harness export``.
"""

from __future__ import annotations

from .files import FORMAT, Home, write_home
from .recorded import Event, Recording, Sensor, record

__all__ = [
    "FORMAT",
    "Event",
    "Home",
    "Recording",
    "Sensor",
    "record",
    "write_home",
]
