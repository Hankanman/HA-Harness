"""Houses made up from a seed: as many as you like, each believable.

``invent`` writes a house as profile YAML, the same language a house written by
hand uses, so it can be lived in, read, edited and shared like any other. It
decides who lives there first, then the rooms they need (``rooms``), how they
spend their weeks (``people``) and what is fitted where (``sensors``). Each
part draws from a stream of its own, so a change to one leaves the others.

The same seed gives the same house as long as ``GENERATOR`` is the same.
"""

from __future__ import annotations

import random
from typing import Any, override

import yaml

from .family import move_in
from .imperfect import LEVELS, PLAIN, imperfect
from .people import live_in
from .rooms import build
from .sensors import fit

#: Raised when a seed starts giving another house, which
#: ``tests/test_varied.py`` notices.
GENERATOR = 2


class _Plain(yaml.SafeDumper):
    """Writes a value in full each time, never as a reference to another."""

    @override
    def ignore_aliases(self, data: Any) -> bool:
        return True


def invent(seed: int, sensors: str = PLAIN) -> str:
    """A house, as the text of a profile file.

    Args:
        seed: Which house.
        sensors: One of ``LEVELS``: how good its presence sensors are. It is the
            same house, with the same people, whichever.

    Returns:
        YAML that ``harness.house.loader.load_text`` takes, with the house
        named ``varied-<seed>``.
    """

    def stream(part: str) -> random.Random:
        return random.Random(f"varied:{seed}:{part}")

    family = move_in(stream("family"))
    house = build(family, stream("rooms"))
    lives = live_in(family, house, stream("lives"))
    fitted = fit(family, house, stream("sensors"))
    floors = {room.floor for room in house.rooms}
    above = len(floors - {"basement"})
    storeys = {1: "flat", 2: "two-storey house", 3: "three-storey house"}[above]
    if "basement" in floors:
        storeys += " with a basement"
    data: dict[str, Any] = {
        "name": f"varied-{seed}",
        "description": f"{family.description}, in a {storeys} "
        f"of {len(house.rooms)} rooms",
        "rooms": fitted.rooms,
        "layout": {
            "unsensored": fitted.unsensored,
            "places": house.places,
            "doors": [list(pair) for pair in house.doors],
        },
        **lives,
    }
    if fitted.downtime:
        data["downtime"] = fitted.downtime
    imperfect(data, sensors, stream(f"imperfect:{sensors}"))
    body = yaml.dump(
        data,
        Dumper=_Plain,
        default_flow_style=None,
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )
    given = "" if sensors == PLAIN else f", with {sensors} sensors"
    return (
        f"# Made up by `harness invent` from seed {seed}{given}. Nobody lives here."
        f"\n\n{body}"
    )


__all__ = ["GENERATOR", "LEVELS", "PLAIN", "invent"]
