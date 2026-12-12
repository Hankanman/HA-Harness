"""Score an integration's naming of showers and baths against the truth.

An integration that names what someone is doing in a room (Area Occupancy
Detection's ``sensor.<area>_detected_activity``) can be wrong two ways at a
bathroom: call a short visit a shower, because the room is damp, or miss a
real shower. The harness knows which visits were washing: it records
``showering`` and ``bathing`` as the activities of the area where they
happened. A visit is any other stay in the room.

Run it with ``harness score --washing 'sensor.{area}_detected_activity'``.
The entity's state is the activity's name (``showering``, ``bathing``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import statistics

from . import score
from .spans import Span, intersect

#: The activities a wash is recorded as, which an entity names by state.
WASHING = ("showering", "bathing")

#: A visit this short or shorter is a short visit: a wash, a loo trip, teeth.
SHORT_VISIT = timedelta(minutes=20)

#: Naming something for less than this is a blip, not naming it.
MIN_NAMED = timedelta(seconds=10)


@dataclass(slots=True)
class WashScore:
    """How an area's activity entity named its showers and baths.

    Attributes:
        area: The area's name.
        washes: Showers and baths there were.
        detected: Of those, how many it named, by their own name, while
            they went on.
        missed: ``washes - detected``.
        detect_lag_median: Median seconds from a wash starting to being
            named, over those detected.
        visits: Short visits that were not a wash.
        mistaken: Of those, how many it took for a wash: it began naming a
            shower or a bath during the visit.
        mistaken_share: ``mistaken / visits``: how often it mistook a visit
            for a wash.
    """

    area: str
    washes: int
    detected: int
    missed: int
    detect_lag_median: float | None
    visits: int
    mistaken: int
    mistaken_share: float | None


def named_spans(
    changes: Sequence[tuple[datetime, str]], state: str, now: datetime
) -> list[Span]:
    """When an entity was in ``state``, from its changes."""
    spans: list[Span] = []
    for (at, current), following in zip(
        changes, [*changes[1:], (now, "")], strict=True
    ):
        if current == state:
            spans.append((at, following[0]))
    return spans


def score_area(
    name: str,
    visits: Sequence[Span],
    washes: Mapping[str, Sequence[Span]],
    named: Mapping[str, Sequence[Span]],
    scored: Sequence[Span],
    *,
    short_visit: timedelta = SHORT_VISIT,
) -> WashScore:
    """Grade one area's naming of its washes.

    Args:
        name: The area's name.
        visits: When it was occupied, as stays.
        washes: The truth: the spans of each activity (``showering``...).
        named: When the entity named each activity, by the same keys.
        scored: The time the truth and the entity both cover.
        short_visit: The longest stay counted as a short visit.
    """
    wash_spans = sorted(span for spans in washes.values() for span in spans)
    lags: list[float] = []
    total = detected = 0
    for kind, spans in washes.items():
        for a, b in spans:
            if not intersect([(a, b)], scored):
                continue
            total += 1
            hits = [
                hit
                for hit in intersect([(a, b)], named.get(kind, []))
                if hit[1] - hit[0] >= MIN_NAMED
            ]
            if hits:
                detected += 1
                lags.append((hits[0][0] - a).total_seconds())
    short = [
        (a, b)
        for a, b in visits
        if b - a <= short_visit
        and intersect([(a, b)], scored)
        and not intersect([(a, b)], wash_spans)
    ]
    every_name = sorted(span for spans in named.values() for span in spans)
    # Mistaken if it began naming a wash during the visit. Still saying
    # "showering" from the wash before is that wash's lag, not this visit's
    # mistake.
    mistaken = [
        v
        for v in short
        if any(
            v[0] <= n_a < v[1] and min(n_b, v[1]) - n_a >= MIN_NAMED
            for n_a, n_b in every_name
        )
    ]
    return WashScore(
        area=name,
        washes=total,
        detected=detected,
        missed=total - detected,
        detect_lag_median=statistics.median(lags) if lags else None,
        visits=len(short),
        mistaken=len(mistaken),
        mistaken_share=len(mistaken) / len(short) if short else None,
    )


def score_instance(
    config_dir: Path,
    areas: Sequence[tuple[str, str]],
    entity_for: Callable[[str], str],
    *,
    last_hours: float | None = None,
    short_visit: timedelta = SHORT_VISIT,
) -> list[WashScore]:
    """Grade every area that had a shower or a bath.

    Args:
        config_dir: The instance directory.
        areas: ``(slug, name)`` per area.
        entity_for: The activity entity of an area, by slug.
        last_hours: Score only the last this-many hours of the truth.
        short_visit: The longest stay counted as a short visit.

    Raises:
        FileNotFoundError: If it has no truth file or no recorder.
    """
    truth = score.load_truth(config_dir)
    recorder = config_dir / "home-assistant_v2.db"
    if not recorder.is_file():
        raise FileNotFoundError(recorder)
    now = datetime.now(UTC)
    entities = [entity_for(slug) for slug, _ in areas]
    changes = score.read_changes(recorder, entities)
    known_by_entity = {
        entity: known
        for entity, (_on, known) in score.read_states(recorder, entities).items()
    }
    scores: list[WashScore] = []
    for slug, name in areas:
        washes = {
            kind: spans
            for kind in WASHING
            if (spans := truth.activities.get((name, kind)))
        }
        if not washes:
            continue
        history = changes.get(entity_for(slug), [])
        if not history:
            continue  # nothing recorded: not scored, rather than all missed
        # Only from when the entity first had a state.
        covered = intersect(
            intersect(truth.covered, known_by_entity.get(entity_for(slug), [])),
            [(history[0][0], datetime.max.replace(tzinfo=UTC))],
        )
        if last_hours and covered:
            since = covered[-1][1] - timedelta(hours=last_hours)
            covered = intersect(covered, [(since, datetime.max.replace(tzinfo=UTC))])
        scores.append(
            score_area(
                name,
                truth.occupied.get(name, []),
                washes,
                {kind: named_spans(history, kind, now) for kind in WASHING},
                covered,
                short_visit=short_visit,
            )
        )
    return scores


def format_scores(scores: Sequence[WashScore]) -> str:
    """A table of scores, one row per area."""
    header = (
        f"{'area':<16}{'washes':>7}{'detected':>9}{'missed':>7}{'delay':>8}"
        f"{'visits':>8}{'mistaken':>9}{'share':>8}"
    )
    lines = [header, "-" * len(header)]
    for s in scores:
        delay = "-" if s.detect_lag_median is None else f"{s.detect_lag_median:.0f}s"
        share = "-" if s.mistaken_share is None else f"{s.mistaken_share:.0%}"
        lines.append(
            f"{s.area:<16}{s.washes:>7}{s.detected:>9}{s.missed:>7}{delay:>8}"
            f"{s.visits:>8}{s.mistaken:>9}{share:>8}"
        )
    return "\n".join(lines)


def scores_json(scores: Sequence[WashScore]) -> str:
    """The scores as JSON, for comparing runs."""
    return json.dumps([asdict(s) for s in scores], indent=2)
