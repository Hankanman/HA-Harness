"""The houses that ship with the harness: four YAML files.

``home`` is a real two-storey house, ``family`` a family of five (the
default), ``couple`` a second, differently laid out home, and ``minimal`` one
room with motion only. They are the worked examples for writing your own.
"""

from __future__ import annotations

from pathlib import Path

from .loader import load_directory
from .rooms import Profile

#: Where the files are.
BUNDLED = Path(__file__).resolve().parent / "profiles"

#: The shipped houses, by name.
PROFILES: dict[str, Profile] = load_directory(BUNDLED, thorough=False)
