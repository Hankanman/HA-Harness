"""Compare versions of an integration over the same homes.

Each version lives the same days, ending at the same moment, once per seed.
Everything the versions see is a function of the seed and the date, so for
one seed the only difference between them is their code: what is worth reading
is the change *per seed*, and how much that varies between seeds.

Run it with ``harness compare aod@ref:main aod@ref:next``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from importlib import metadata
from pathlib import Path
from statistics import fmean
from typing import Any

from . import score, sources
from .instance import Instance
from .plugins import Plugin
from .score import AreaScore, Truth
from .sources import Source

#: The row for the house as a whole.
ALL_AREAS = "all areas"

SHARE, SECONDS, NUMBER = "share", "seconds", "number"

#: What the table shows: each ``AreaScore`` field, its label and its unit.
METRICS = (
    ("accuracy", "accuracy", SHARE),
    ("recall", "recall", SHARE),
    ("precision", "precision", SHARE),
    ("false_clears_per_day", "false clears/day", NUMBER),
    ("changes_per_day", "on/off changes/day", NUMBER),
    ("missed_minutes", "minutes missed", NUMBER),
    ("false_minutes", "minutes falsely on", NUMBER),
    ("phantom_hours", "phantom hours", NUMBER),
    ("clear_lag_median", "clear lag, median", SECONDS),
    ("clear_lag_p90", "clear lag, p90", SECONDS),
    ("detect_lag_median", "detect lag, median", SECONDS),
    ("detect_lag_p90", "detect lag, p90", SECONDS),
)


class CompareError(RuntimeError):
    """The versions can't be compared."""


@dataclass(frozen=True, slots=True)
class Plan:
    """What every version is put through.

    Attributes:
        profile: The house, by name or file.
        days: Days lived.
        score_days: How many of the last of them are scored. The ones before
            are for the integration to learn from.
        seeds: The seeds, each a different household life.
        until: When the days end.
        time_zone: The instances' time zone.
        min_visit_seconds: Visits shorter than this are left out.
        entity: ``--entity``, or ``None`` for each plugin's own.
        options: Every parsed option, for the plugins.
    """

    profile: str
    days: int
    score_days: float
    seeds: tuple[int, ...]
    until: datetime
    time_zone: str
    min_visit_seconds: float = 0.0
    entity: str | None = None
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def window(self) -> tuple[datetime, datetime]:
        """The time that is scored."""
        return self.until - timedelta(days=self.score_days), self.until


@dataclass(slots=True)
class Version:
    """One version under comparison, and how it did.

    Attributes:
        label: What it was asked for as (``aod@ref:next``).
        plugin: Its plugin.
        source: Where its code comes from.
        notes: Its ``harness.json`` notes from the first build: the version
            and, for a linked checkout, the commit.
        runs: Its scores, by seed.
    """

    label: str
    plugin: Plugin
    source: Source
    notes: dict[str, Any] = field(default_factory=dict)
    runs: dict[int, list[AreaScore]] = field(default_factory=dict)

    def describe(self) -> str:
        """Its version and exactly where the code came from."""
        if not self.notes:
            return self.source.describe()
        return f"{self.notes.get('version')} ({sources.describe_installed(self.notes)})"


def entity_for(plan: Plan, plugin: Plugin) -> Callable[[str], str]:
    """Which entity is graded per area: the plan's, else the plugin's.

    Raises:
        CompareError: If neither names one.
    """
    if plan.entity:
        try:
            return score.entity_template(plan.entity)
        except ValueError as err:
            raise CompareError(str(err)) from err
    if plugin.occupancy_entity("area") is None:
        raise CompareError(
            f"{plugin.name} names no occupancy entity per area; pass --entity, "
            "e.g. --entity 'binary_sensor.{area}_occupied'"
        )
    return lambda slug: str(plugin.occupancy_entity(slug))


def live(
    path: Path, plan: Plan, version: Version, seed: int, warn: Callable[[str], None]
) -> Truth:
    """Live one version's days under one seed, and score them.

    Args:
        path: Where to build the instance. It is left there.
        plan: What to put it through.
        version: The version, which the scores are added to.
        seed: The seed.
        warn: Told of anything that makes the scores less than they seem.

    Returns:
        What really happened, to check the versions lived the same.

    Raises:
        CompareError: If there is nothing to score.
    """
    entity = entity_for(plan, version.plugin)
    instance = Instance.create(
        path,
        profile_name=plan.profile,
        integrations=[(version.plugin, version.source)],
        options=plan.options,
        days=plan.days,
        seed=seed,
        time_zone=plan.time_zone,
        port=0,
        backfill=True,
        until=plan.until,
    )
    notes = instance.integrations[version.plugin.name]
    if version.notes and version.notes.get("checkout") != notes.get("checkout"):
        warn(
            f"{version.label} changed between runs, so its seeds ran different "
            "code; compare commits (@ref:...) instead"
        )
    version.notes = version.notes or notes

    missing: list[str] = []
    scores = score.score_instance(
        path,
        [(area.slug, area.name) for area in instance.profile.areas],
        entity,
        since=plan.window[0],
        min_visit_seconds=plan.min_visit_seconds,
        missing=missing,
    )
    if not any(area.hours for area in scores):
        raise CompareError(
            f"nothing to score for {version.label}: no area's entity has any "
            f"history in the scored time ({entity('<area>')})"
        )
    for name in missing:
        warn(f"{version.label}: {name} has no history, so its area is left out")
    if lost := score.missing_history(path):
        warn(
            f"{version.label}, seed {seed}: the recorder lost the last "
            f"{lost.total_seconds() / 3600:.1f} h, scored at each area's last state"
        )
    version.runs[seed] = scores
    return score.load_truth(path)


# -- reading the results ----------------------------------------------------


def _value(scores: Sequence[AreaScore], area: str, metric: str) -> float | None:
    """One metric of one run, for an area or the whole house."""
    if area == ALL_AREAS:
        return score.house_totals(scores).get(metric)
    for found in scores:
        if found.area == area:
            return getattr(found, metric)
    return None


def _values(version: Version, area: str, metric: str) -> dict[int, float]:
    """A metric by seed, without the seeds that have none (no lag to time)."""
    found = {s: _value(scores, area, metric) for s, scores in version.runs.items()}
    return {seed: value for seed, value in found.items() if value is not None}


def _show(value: float, unit: str, *, change: bool = False) -> str:
    """A value, or a change in one, in its unit."""
    sign = "+z" if change else "z"  # z: what rounds to nothing isn't "-0"
    if unit == SHARE:
        return f"{value * 100:{sign}.1f}{'pt' if change else '%'}"
    if unit == SECONDS:
        if abs(value) >= 60:
            return f"{value / 60:{sign}.1f}m"
        return f"{value:{sign}.0f}s"
    return f"{value:{sign}.2f}"


def _cell(values: Sequence[float], unit: str, *, change: bool = False) -> str:
    """The mean over the seeds, with the lowest and highest if they differ."""
    if not values:
        return "-"
    mean = _show(fmean(values), unit, change=change)
    low = _show(min(values), unit, change=change)
    high = _show(max(values), unit, change=change)
    return mean if low == high else f"{mean} ({low} to {high})"


def format_comparison(plan: Plan, versions: Sequence[Version]) -> str:
    """The versions side by side, and each one's change from the first.

    A change is worked out seed by seed, over the seeds both have a value
    for, and only then averaged.
    """
    letters = [chr(ord("A") + index) for index in range(len(versions))]
    start, end = plan.window
    lines = [
        f"{letter}  {version.label}: {version.describe()}"
        for letter, version in zip(letters, versions, strict=True)
    ]
    lines += [
        "",
        (
            f"house {plan.profile}, {plan.days} days lived, scored from "
            f"{start:%Y-%m-%d %H:%M} to {end:%Y-%m-%d %H:%M %Z}"
        ),
        (
            f"seeds {', '.join(map(str, versions[0].runs))}; each figure is the mean "
            "over the seeds (lowest to highest)"
        ),
    ]
    names = [
        area.area
        for version in versions
        for scores in version.runs.values()
        for area in scores
    ]
    header = ["", *letters, *(f"{letter} - A" for letter in letters[1:])]
    rows: list[list[str]] = []
    for area in (ALL_AREAS, *dict.fromkeys(names)):
        rows.append([area])
        for metric, label, unit in METRICS:
            found = [_values(version, area, metric) for version in versions]
            if not any(found):
                continue
            changes = [
                [other[seed] - found[0][seed] for seed in other if seed in found[0]]
                for other in found[1:]
            ]
            rows.append(
                [
                    f"  {label}",
                    *(_cell(list(values.values()), unit) for values in found),
                    *(_cell(change, unit, change=True) for change in changes),
                ]
            )
    table = [header, *rows]
    widths = [
        max(len(row[column]) for row in table if len(row) > column)
        for column in range(len(header))
    ]
    lines.append("")
    lines += [
        "  ".join(
            cell.ljust(width) for cell, width in zip(row, widths, strict=False)
        ).rstrip()
        for row in table
    ]
    return "\n".join(lines)


def to_record(plan: Plan, versions: Sequence[Version], command: str) -> dict[str, Any]:
    """Everything needed to read the comparison later, or run it again."""
    start, end = plan.window
    house: dict[str, Any] = {"profile": plan.profile}
    if plan.profile.lower().endswith((".yaml", ".yml")):
        # Whoever is sent the record won't have the file.
        house["file"] = Path(plan.profile).read_text(encoding="utf-8")
    return {
        "command": command,
        "harness": metadata.version("ha-harness"),
        "home_assistant": metadata.version("homeassistant"),
        "house": house,
        "time_zone": plan.time_zone,
        "days": plan.days,
        "lived": [(end - timedelta(days=plan.days)).isoformat(), end.isoformat()],
        "scored": [start.isoformat(), end.isoformat()],
        "min_visit_seconds": plan.min_visit_seconds,
        "seeds": list(plan.seeds),
        "versions": [
            {
                "label": version.label,
                "integration": version.plugin.name,
                "version": version.notes.get("version"),
                "source": version.source.to_meta(),
                "checkout": version.notes.get("checkout"),
                "entity": entity_for(plan, version.plugin)("{area}"),
                "runs": [
                    {
                        "seed": seed,
                        ALL_AREAS.replace(" ", "_"): score.house_totals(scores),
                        "areas": [area.to_json() for area in scores],
                    }
                    for seed, scores in version.runs.items()
                ],
            }
            for version in versions
        ],
    }
