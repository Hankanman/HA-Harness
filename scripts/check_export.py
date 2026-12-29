"""Hold ``harness export`` to what homes lived through Home Assistant record.

Lives a few short homes for real, works the same ones out on paper, and
compares every sensor's states, reporting by kind of sensor. Slow for a unit
test (each home boots Home Assistant), so ``scripts/check.sh`` runs it.

What may differ: Home Assistant records a change a little after it happens
(the report says how long), and while it starts it writes states that soon
settle, of which only the last counts. One change to a phone can move several of
its person's sensors at once, and the order of those is Home Assistant's affair.
"""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import tempfile
from typing import Any

import yaml

from harness.export import record
from harness.house.bundled import BUNDLED
from harness.profiles import resolve_profile
from harness.varied import invent

DAYS = 2
SEED = 7
ZONE = "Europe/London"
#: A made-up house with what the others lack: a basement, a power sensor in a
#: bedroom or by a TV, and a phone that comes back with its room.
VARIED = 37
#: Over the end of summer time, to have a 25-hour day in it.
UNTIL = datetime(2026, 10, 26, tzinfo=UTC)

#: How long Home Assistant has to settle after it starts: a few seconds, and
#: more on a busy machine.
SETTLES = timedelta(seconds=30)

#: The latest a change may be recorded, a busy machine allowed for.
LATEST = timedelta(seconds=2)

#: And the latest one usually is, in milliseconds: times that were rounded
#: would be within ``LATEST``, but not within this.
USUALLY = 100.0

Row = tuple[datetime, str]


def rough_house() -> str:
    """The couple's house with what theirs lacks: outages, faults and the rest."""
    house: dict[str, Any] = yaml.safe_load((BUNDLED / "couple.yaml").read_text())
    house["name"] = "couple-rough"
    house["downtime"] = [
        {"from": "03:00", "to": "03:20"},
        {"from": "18:00", "to": "19:30"},
    ]
    rooms = house["rooms"]
    rooms["office"]["faults"] = [
        {"sensor": "motion", "index": 1, "kind": "dropouts"},
        {"sensor": "appliance", "index": 1, "kind": "unavailable_when_off"},
    ]
    rooms["living_kitchen"]["faults"] = [
        {"sensor": "motion", "index": 2, "kind": "offline"},
        {"sensor": "temperature", "index": 1, "kind": "dropouts"},
        {"sensor": "media", "index": 1, "kind": "unavailable_when_off"},
    ]
    rooms["bedroom"]["faults"] = [{"sensor": "motion", "index": 1, "kind": "silent"}]
    rooms["hall"]["sensors"] |= {"button": 1, "lock": 1}
    rooms["bedroom"]["sensors"] |= {"cover": 1}
    for person in house["people"]:
        person |= {"phone_unavailable_when_away": True, "sleep": "confidence"}
    return yaml.safe_dump(house, sort_keys=False)


def live(folder: Path, profile: str) -> None:
    """Build a home the usual way, its days lived but not started after."""
    done = subprocess.run(
        [
            *(sys.executable, "-m", "harness", "new", "--dir", str(folder)),
            *("--profile", profile, "--days", str(DAYS), "--seed", str(SEED)),
            *("--until", UNTIL.isoformat(), "--time-zone", ZONE, "--no-start"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise SystemExit(f"could not live {profile}:\n{done.stdout}{done.stderr}")


def recorded(folder: Path) -> dict[str, list[Row]]:
    """Every entity's states, from a home's recorder."""
    found: dict[str, list[Row]] = defaultdict(list)
    recorder = sqlite3.connect(
        f"file:{folder / 'home-assistant_v2.db'}?mode=ro", uri=True
    )
    for entity, state, at in recorder.execute(
        "SELECT m.entity_id, s.state, s.last_updated_ts FROM states s"
        " JOIN states_meta m USING (metadata_id)"
        " ORDER BY s.last_updated_ts, s.state_id"
    ):
        found[entity].append((datetime.fromtimestamp(at, UTC), state))
    recorder.close()
    return found


def settled(rows: list[Row], starts: list[datetime]) -> list[tuple[bool, Row]]:
    """The rows, only the last of each start-up's kept and marked."""
    kept: list[tuple[bool, Row]] = []
    last: datetime | None = None
    for at, state in rows:
        start = next((s for s in starts if s <= at < s + SETTLES), None)
        if start is not None and start == last:
            kept[-1] = (True, (at, state))
        else:
            kept.append((start is not None, (at, state)))
        last = start
    return kept


def same(paper: str, lived: str) -> bool:
    """Whether two states agree: a press is stamped when it is recorded."""
    if paper == lived:
        return True
    try:
        late = datetime.fromisoformat(lived) - datetime.fromisoformat(paper)
    except ValueError:
        return False
    return timedelta(0) <= late <= LATEST


def check(name: str, folder: Path, reference: str) -> bool:
    """Compare one home, and print how each kind of sensor did."""
    start = UNTIL - timedelta(days=DAYS)
    home = record(
        resolve_profile(reference), start=start, days=DAYS, time_zone=ZONE, seed=SEED
    )
    paper: dict[str, list[Row]] = defaultdict(list)
    for event in home.events:
        paper[home.sensors[event.sensor].entity_id].append((event.at, event.state))
    lived = recorded(folder)
    starts = [start, *(back for _, back in home.outages if back < UNTIL)]

    kinds: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    late: dict[str, list[float]] = defaultdict(list)
    wrong: list[str] = []
    for sensor in home.sensors:
        expected = settled(paper[sensor.entity_id], starts)
        found = settled(
            [row for row in lived[sensor.entity_id] if row[0] < UNTIL], starts
        )
        count = kinds[sensor.kind]
        count[0] += 1
        count[1] += len(expected)
        for index in range(max(len(expected), len(found))):
            if index < min(len(expected), len(found)):
                starting, (at, state) = expected[index]
                _, (at_lived, state_lived) = found[index]
                delay = at_lived - at
                if same(state, state_lived) and (
                    timedelta(0) <= delay <= (SETTLES if starting else LATEST)
                ):
                    if not starting:
                        late[sensor.kind].append(delay.total_seconds() * 1000)
                    continue
            count[2] += 1
            wrong.append(
                f"  {sensor.entity_id}: state {index + 1} of {len(expected)} is "
                f"{expected[index : index + 1]}, lived {found[index : index + 1]}"
            )
            break

    wrong += [
        f"  {kind}: usually recorded {statistics.median(delays):.0f} ms late"
        for kind, delays in sorted(late.items())
        if statistics.median(delays) > USUALLY
    ]

    # And in the same order across sensors, ties included, a person's own
    # counting as one.
    whose = {s.entity_id: s.person or s.entity_id for s in home.sensors}
    began = [(s, s + SETTLES) for s in starts]
    order = [
        whose[home.sensors[event.sensor].entity_id]
        for event in home.events
        if not any(a <= event.at < b for a, b in began)
    ]
    order_lived = [
        whose[entity]
        for _, entity in sorted(
            (
                (at, entity)
                for entity in paper
                for at, _ in lived[entity]
                if at < UNTIL and not any(a <= at < b for a, b in began)
            ),
            key=lambda row: row[0],
        )
    ]
    if order != order_lived and not wrong:
        first = next(
            i
            for i, (a, b) in enumerate(zip(order, order_lived, strict=False))
            if a != b
        )
        wrong.append(
            f"  the order differs from event {first + 1}: "
            f"{order[first : first + 4]}, lived {order_lived[first : first + 4]}"
        )

    print(f"\n{name}: {len(home.events)} events, {len(home.outages)} outages")
    print(f"  {'kind':16}{'sensors':>8}{'states':>8}{'differ':>8}   recorded late by")
    for kind, (sensors, states, differ) in sorted(kinds.items()):
        delays = late[kind]
        text = (
            f"{statistics.median(delays):.2f} ms, at most {max(delays):.1f}"
            if delays
            else "-"
        )
        print(f"  {kind:16}{sensors:8}{states:8}{differ:8}   {text}")
    print("\n".join(wrong[:20]))
    return not wrong


def main() -> int:
    """Live the homes side by side, then compare each."""
    with tempfile.TemporaryDirectory(prefix="harness-export-") as made:
        root = Path(made)
        rough = root / "couple-rough.yaml"
        _ = rough.write_text(rough_house(), encoding="utf-8")
        varied = root / "varied.yaml"
        _ = varied.write_text(invent(VARIED), encoding="utf-8")
        houses = {
            "couple": "couple",
            "family": "family",
            "rough": str(rough),
            "varied": str(varied),
        }
        with ThreadPoolExecutor() as pool:
            for lived in [
                pool.submit(live, root / name, reference)
                for name, reference in houses.items()
            ]:
                lived.result()
        good = [check(name, root / name, ref) for name, ref in houses.items()]
    if not all(good):
        print("\nharness export no longer matches what Home Assistant records")
        return 1
    print("\nharness export matches what Home Assistant records")
    return 0


if __name__ == "__main__":
    sys.exit(main())
