"""A bathroom that never dries, and grading how showers and baths are named."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from statistics import mean, median

from helpers import generate
import pytest
from test_harness_score import _recorder

from harness import history, score, simulate, washing
from harness.history import environment
from harness.profiles import CHANNELS, PROFILES, get_profile

START = datetime(2026, 3, 2, tzinfo=UTC)
T0 = datetime(2026, 11, 9, 8, 0, tzinfo=UTC)


def _at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def _span(a: float, b: float) -> tuple[datetime, datetime]:
    return (_at(a), _at(b))


def _humidity(room: history.AreaHistory) -> list[tuple[datetime, float]]:
    return next(s for s in room.sensors if s.channel == "humidity").samples


def _inside(room: history.AreaHistory):
    occupied = [(run.start, run.end) for run in room.occupied]
    return lambda moment: any(a <= moment < b for a, b in occupied)


@pytest.fixture(scope="module")
def damp() -> history.AreaHistory:
    return generate(START, "family-damp-bathroom", days=21)["bathroom"]


@pytest.fixture(scope="module")
def dry() -> history.AreaHistory:
    return generate(START, "family", days=21)["bathroom"]


class TestDampBathroom:
    def test_it_sits_damp_with_nobody_there(
        self, damp: history.AreaHistory, dry: history.AreaHistory
    ) -> None:
        empty = _inside(damp)
        resting = mean(v for t, v in _humidity(damp) if not empty(t))
        dry_empty = _inside(dry)
        dry_resting = mean(v for t, v in _humidity(dry) if not dry_empty(t))
        assert 64 <= resting <= 72
        assert dry_resting < 56

    def test_only_the_bathroom_differs_from_the_family(self) -> None:
        family = generate(START, "family", days=3)
        damp_house = generate(START, "family-damp-bathroom", days=3)
        for slug, room in family.items():
            same = all(
                (a.runs, a.samples, a.states) == (b.runs, b.samples, b.states)
                for a, b in zip(room.sensors, damp_house[slug].sensors, strict=True)
            )
            assert same == (slug != "bathroom"), slug

    def test_a_shower_still_steams_it_up(self, damp: history.AreaHistory) -> None:
        samples = _humidity(damp)
        peaks = [
            max(v for t, v in samples if a <= t <= b + timedelta(minutes=10))
            for a, b in damp.activities["showering"]
        ]
        assert median(peaks) > 85

    def test_a_room_can_be_damp_only_if_it_says_so(self) -> None:
        assert PROFILES["family"].area("bathroom").damp == 0.0
        assert PROFILES["family-damp-bathroom"].area("bathroom").damp > 0.0


class TestWashingTruth:
    def test_the_bathroom_records_its_showers(self, damp: history.AreaHistory) -> None:
        assert damp.activities["showering"]
        for a, b in damp.activities["showering"]:
            assert (b - a) >= timedelta(minutes=2)

    def test_only_a_room_someone_washed_in_has_any(
        self, damp: history.AreaHistory
    ) -> None:
        kitchen = generate(START, "family-damp-bathroom", days=7)["kitchen"]
        assert "showering" not in kitchen.activities
        assert "bathing" not in kitchen.activities

    def test_the_infants_bath_is_a_bath(self, damp: history.AreaHistory) -> None:
        assert damp.activities["bathing"]

    def test_a_shower_is_inside_a_stay(self, damp: history.AreaHistory) -> None:
        stays = [(run.start, run.end) for run in damp.occupied]
        for a, b in damp.activities["showering"]:
            assert any(c <= a and b <= d for c, d in stays)

    def test_a_label_called_shower_steams_a_room_too(self) -> None:
        # A household with an ensuite labels it "shower", not "getting ready".
        assert "shower" in environment.SHOWER_LABELS
        assert "getting ready" in environment.SHOWER_LABELS
        assert "bath" in environment.BATH_LABELS

    def test_the_plan_writes_it_to_the_truth(self, tmp_path: Path) -> None:
        path = tmp_path / score.TRUTH_FILE
        simulate.plan(
            PROFILES["family-damp-bathroom"],
            start=START,
            hours=24 * 3,
            time_zone="UTC",
            seed="s",
            truth=score.TruthLog(path, reset=True),
        )
        truth = score.read_truth(path)
        assert truth.activities[("Bathroom", "showering")]
        assert truth.activities[("Bathroom", "bathing")]


class TestScoreArea:
    SCORED = [_span(0, 600)]

    def _score(self, visits, washes, named) -> washing.WashScore:
        return washing.score_area("Bathroom", visits, washes, named, self.SCORED)

    def test_every_shower_named_and_no_visit_mistaken_is_perfect(self) -> None:
        shower = [_span(10, 25)]
        result = self._score(
            [*shower, _span(100, 104)],
            {"showering": shower},
            {"showering": [_span(12, 26)]},
        )
        assert (result.washes, result.detected, result.missed) == (1, 1, 0)
        assert result.detect_lag_median == 120.0
        assert (result.visits, result.mistaken, result.mistaken_share) == (1, 0, 0.0)

    def test_a_shower_never_named_is_missed(self) -> None:
        shower = [_span(10, 25)]
        result = self._score(shower, {"showering": shower}, {})
        assert (result.detected, result.missed) == (0, 1)
        assert result.detect_lag_median is None

    def test_a_shower_named_as_a_bath_is_not_named(self) -> None:
        shower = [_span(10, 25)]
        result = self._score(
            shower, {"showering": shower}, {"bathing": [_span(11, 25)]}
        )
        assert result.missed == 1

    def test_a_short_visit_named_a_shower_is_mistaken(self) -> None:
        visits = [_span(100, 104), _span(200, 203), _span(300, 306), _span(400, 405)]
        named = {"showering": [_span(101, 110), _span(301, 303), _span(401, 410)]}
        result = self._score(visits, {}, named)
        assert (result.visits, result.mistaken) == (4, 3)
        assert result.mistaken_share == 0.75

    def test_a_long_stay_is_not_a_short_visit(self) -> None:
        result = self._score([_span(100, 160)], {}, {"showering": [_span(101, 110)]})
        assert result.visits == 0
        assert result.mistaken_share is None

    def test_a_visit_that_was_a_wash_is_not_a_mistake(self) -> None:
        shower = [_span(10, 25)]
        result = self._score(
            shower, {"showering": shower}, {"showering": [_span(11, 25)]}
        )
        assert (result.visits, result.mistaken) == (0, 0)

    def test_only_the_scored_time_counts(self) -> None:
        result = washing.score_area(
            "Bathroom",
            [_span(100, 104), _span(500, 504)],
            {"showering": [_span(10, 25), _span(510, 520)]},
            {},
            [_span(0, 50)],
        )
        assert result.washes == 1
        assert result.visits == 0


class TestWashingMeasures:
    SCORED = [_span(0, 600)]

    def _score(self, visits, washes, named) -> washing.WashScore:
        return washing.score_area("Bathroom", visits, washes, named, self.SCORED)

    def test_a_short_visit_straight_after_a_shower_is_not_blamed_for_it(self) -> None:
        # The entity went on saying "showering" after the shower, into the
        # next visit: that is the shower's slow clearing, not a mistake.
        shower = [_span(10, 25)]
        named = {"showering": [_span(11, 106)]}
        result = self._score([*shower, _span(100, 104)], {"showering": shower}, named)
        assert (result.visits, result.mistaken) == (1, 0)
        assert result.detected == 1

    def test_naming_for_an_instant_is_not_naming_it(self) -> None:
        shower = [_span(10, 25)]
        blip = (_at(12), _at(12) + timedelta(seconds=1))
        result = self._score(
            [*shower, _span(100, 104)], {"showering": shower}, {"showering": [blip]}
        )
        assert result.detected == 0
        assert result.missed == 1

    def test_the_summary_keys_say_what_the_table_columns_say(self) -> None:
        shower = [_span(10, 25)]
        result = self._score(
            [*shower], {"showering": shower}, {"showering": [_span(11, 20)]}
        )
        keys = set(json.loads(washing.scores_json([result]))[0])
        assert {"detected", "mistaken", "mistaken_share"} <= keys
        assert "named" not in keys and "named_share" not in keys
        header = washing.format_scores([result]).splitlines()[0]
        assert "detected" in header and "mistaken" in header

    def test_time_the_entity_was_unavailable_is_not_scored_as_missed(
        self, tmp_path: Path
    ) -> None:
        log = score.TruthLog(tmp_path / score.TRUTH_FILE, reset=True)
        log.window(_at(0), _at(600))
        log("Bathroom", _at(10), _at(25))
        log.activity("Bathroom", "showering", _at(10), _at(25))
        log.gap(_at(600), _at(100_000))
        entity = "sensor.bathroom_detected_activity"
        _recorder(
            tmp_path / "home-assistant_v2.db",
            [
                (entity, "idle", _at(0)),
                (entity, "unavailable", _at(5)),
                (entity, "idle", _at(30)),
            ],
        )
        entity_for = score.entity_template("sensor.{area}_detected_activity")

        (result,) = washing.score_instance(
            tmp_path, [("bathroom", "Bathroom")], entity_for
        )

        assert result.washes == 0, "the shower fell in time the entity was unavailable"


class TestWashingCommand:
    @staticmethod
    def _args(path: Path, *extra: str):
        from test_harness import parser  # noqa: PLC0415

        return parser().parse_args(
            ["score", "--dir", str(path), "--washing", "sensor.{area}_x", *extra]
        )

    @staticmethod
    def _made(tmp_path: Path) -> Path:
        from test_harness import bare  # noqa: PLC0415

        return bare(tmp_path / "inst").path

    def test_entity_and_min_visit_are_refused_not_ignored(
        self, tmp_path: Path, capsys
    ) -> None:
        from harness.plugins import household  # noqa: PLC0415

        path = self._made(tmp_path)
        for extra in (("--entity", "binary_sensor.{area}_o"), ("--min-visit", "30")):
            assert household.cmd_score(self._args(path, *extra)) == 1
            assert "belong to the occupancy score" in capsys.readouterr().err

    def test_nothing_to_score_is_an_empty_list_under_json(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        from harness.plugins import household  # noqa: PLC0415

        path = self._made(tmp_path)
        monkeypatch.setattr(washing, "score_instance", lambda *_a, **_k: [])

        assert household.cmd_score(self._args(path, "--json")) == 0
        assert json.loads(capsys.readouterr().out) == []
        assert household.cmd_score(self._args(path)) == 1
        err = capsys.readouterr().err
        assert "no shower or bath to score" in err
        assert "family-damp-bathroom" not in err


class TestInstance:
    ENTITY = "sensor.bathroom_detected_activity"

    def _instance(self, tmp_path: Path, rows: list[tuple[str, str, datetime]]) -> None:
        log = score.TruthLog(tmp_path / score.TRUTH_FILE, reset=True)
        log.window(_at(0), _at(600))
        log("Bathroom", _at(10), _at(25))
        log("Bathroom", _at(100), _at(104))
        log.activity("Bathroom", "showering", _at(10), _at(25))
        log.gap(_at(600), _at(100_000))
        _recorder(tmp_path / "home-assistant_v2.db", rows)

    def test_it_scores_an_instance_from_its_files(self, tmp_path: Path) -> None:
        self._instance(
            tmp_path,
            [
                (self.ENTITY, "idle", _at(0)),
                (self.ENTITY, "showering", _at(11)),
                (self.ENTITY, "idle", _at(26)),
                (self.ENTITY, "showering", _at(101)),
                (self.ENTITY, "idle", _at(120)),
            ],
        )
        entity_for = score.entity_template("sensor.{area}_detected_activity")
        (result,) = washing.score_instance(
            tmp_path, [("bathroom", "Bathroom"), ("kitchen", "Kitchen")], entity_for
        )
        assert result.area == "Bathroom"
        assert (result.detected, result.missed) == (1, 0)
        assert result.detect_lag_median == 60.0
        assert (result.visits, result.mistaken) == (1, 1)
        text = washing.format_scores([result])
        assert "Bathroom" in text
        assert "100%" in text

    def test_an_entity_with_no_history_is_not_scored(self, tmp_path: Path) -> None:
        self._instance(tmp_path, [("sensor.other", "idle", _at(0))])
        entity_for = score.entity_template("sensor.{area}_detected_activity")
        assert (
            washing.score_instance(tmp_path, [("bathroom", "Bathroom")], entity_for)
            == []
        )

    def test_no_truth_is_an_error(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            washing.score_instance(
                tmp_path, [("bathroom", "Bathroom")], lambda slug: slug
            )


class TestReadingsStayInRange:
    """No generated reading is outside its helper's range.

    ``input_number.set_value`` refuses one, which ends a backfill part-way.
    """

    def test_a_very_damp_room_stays_at_or_below_a_hundred(self) -> None:
        room = generate(START, "family-damp-bathroom", days=7)["bathroom"]
        sensor = next(s for s in room.sensors if s.channel == "humidity")
        spec = CHANNELS["humidity"].numeric
        assert spec is not None
        low, high, _ = spec.bounds()
        assert all(low <= v <= high for _, v in sensor.samples)

    def test_every_numeric_reading_is_in_its_helpers_range(self) -> None:
        # A loft of six cubic metres breathes its CO2 past 5000 ppm; a
        # cramped, damp bathroom pushes humidity past 100 before the noise.
        cramped = replace(
            get_profile("family"),
            areas=tuple(
                replace(area, volume_m3=6.0, damp=40.0)
                if area.slug in {"bathroom", "loft_room", "bedroom"}
                else area
                for area in get_profile("family").areas
            ),
        )
        histories = history.generate(
            cramped, days=7, time_zone="UTC", seed=3, end=START + timedelta(days=7)
        )
        checked = 0
        for area in histories.values():
            for sensor in area.sensors:
                spec = CHANNELS[sensor.channel].numeric
                if spec is None:
                    continue
                low, high, _ = spec.bounds()
                for at, value in sensor.samples:
                    assert low <= value <= high, (sensor.entity_id, at, value)
                    checked += 1
        assert checked
