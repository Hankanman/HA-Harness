"""Putting the sections of ``configuration.yaml`` together.

The harness's own helpers, a plugin's and another plugin's all contribute to
the same top-level sections (``input_boolean``, ``template``, ``logger``...).
Replacing a section with the last one named would drop the house's helpers
the moment a plugin added one of its own, so sections are merged instead.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any, cast


class SectionError(ValueError):
    """Two contributors set the same thing in ``configuration.yaml`` differently."""


def merge(into: dict[str, Any], new: Mapping[str, Any], *, who: str = "") -> None:
    """Add ``new``'s sections to ``into``, merging what both have.

    Mappings merge key by key, lists are joined (a ``template:`` list gains
    the other's entries), and a value both set is accepted only when they
    agree.

    Args:
        into: The sections so far, changed in place.
        new: What one contributor adds.
        who: Who that is, for the error.

    Raises:
        SectionError: If both set the same key to different values.
    """
    _merge(into, new, path="", who=who)


def _merge(
    into: dict[str, Any], new: Mapping[str, Any], *, path: str, who: str
) -> None:
    for key, value in new.items():
        here = f"{path}.{key}" if path else str(key)
        if key not in into:
            into[key] = deepcopy(value)
            continue
        current: Any = into[key]
        if isinstance(current, dict) and isinstance(value, Mapping):
            _merge(cast("dict[str, Any]", current), value, path=here, who=who)  # pyright: ignore[reportUnknownArgumentType]
        elif isinstance(current, list) and isinstance(value, list):
            cast("list[Any]", current).extend(deepcopy(cast("list[Any]", value)))
        elif current != value:
            by = f" by {who}" if who else ""
            raise SectionError(
                f"configuration.yaml: {here} is set twice{by}, to different "
                f"values ({current!r} and {value!r})"
            )
