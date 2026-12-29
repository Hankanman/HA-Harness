"""Tests for ``harness compare``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import cli, compare, play, score
from harness.instance.base import MARKER
from harness.plugins import Plugin, household
from harness.profiles import PROFILES
from harness.score import AreaScore
from harness.sources import LOCAL, Source

UNTIL = datetime(2026, 12, 1, tzinfo=UTC)
AREAS = [SimpleNamespace(slug="kitchen", name="Kitchen")]


class Thing(Plugin):
    """An integration that names an occupancy entity."""

    name = "thing"
    domain = "thing"

    def occupancy_entity(self, area_slug: str) -> str | None:
        return f"binary_sensor.{area_slug}_occupied"


def _score(accuracy: float, lag: float | None = 60.0, area: str = "Kitchen"):
    return AreaScore(
        area=area,
        hours=24.0,
        occupied_hours=6.0,
        accuracy=accuracy,
        recall=0.9,
        precision=0.8,
        false_clears=2,
        false_clears_per_day=2.0,
        phantom_hours=0.5,
        clear_lag_median=lag,
        clear_lag_p90=lag,
        detect_lag_median=None,
        detect_lag_p90=None,
        missed_minutes=36.0,
        false_minutes=81.0,
        changes_per_day=8.0,
        tally=score.Tally(
            occupied=21600.0,
            said=24300.0,
            both=19440.0,
            changes=8,
            clear_lags=() if lag is None else (lag,),
            detect_lags=(),
        ),
    )


def _plan(**changes) -> compare.Plan:
    settings = {
        "profile": "minimal",
        "days": 3,
        "score_days": 1.0,
        "seeds": (1, 2),
        "until": UNTIL,
        "time_zone": "UTC",
    }
    return compare.Plan(**(settings | changes))


def _version(label: str, runs: dict[int, list[AreaScore]]) -> compare.Version:
    return compare.Version(
        label, Thing(), Source(LOCAL, "/x"), {"version": "1"} | _SOURCE, runs
    )


_SOURCE = {"source": Source(LOCAL, "/x").to_meta(), "checkout": None}


class TestReport:
    def test_changes_are_per_seed_then_averaged(self) -> None:
        # The seeds differ far more than the versions: the change still shows.
        a = _version("a", {1: [_score(0.50)], 2: [_score(0.90)]})
        b = _version("b", {1: [_score(0.51)], 2: [_score(0.93)]})
        text = compare.format_comparison(_plan(), [a, b])
        row = next(line for line in text.splitlines() if "accuracy" in line)
        assert "70.0% (50.0% to 90.0%)" in row
        assert "72.0% (51.0% to 93.0%)" in row
        assert "+2.0pt (+1.0pt to +3.0pt)" in row

    def test_a_seed_with_no_lag_in_one_version_is_not_a_change(self) -> None:
        a = _version("a", {1: [_score(0.5, 60)], 2: [_score(0.5, None)]})
        b = _version("b", {1: [_score(0.5, 30)], 2: [_score(0.5, 600)]})
        text = compare.format_comparison(_plan(), [a, b])
        row = next(line for line in text.splitlines() if "clear lag, median" in line)
        assert row.endswith("-30s")
        assert "detect lag" not in text  # nobody had one

    def test_no_change_reads_as_none(self) -> None:
        a = _version("a", {1: [_score(0.5, 60)], 2: [_score(0.5, 60)]})
        b = _version("b", {1: [_score(0.5, 59.9)], 2: [_score(0.5, 60.1)]})
        text = compare.format_comparison(_plan(), [a, b])
        row = next(line for line in text.splitlines() if "clear lag, median" in line)
        assert row.endswith("  +0s")

    def test_an_area_only_one_version_has_is_still_shown(self) -> None:
        a = _version("a", {1: [_score(0.5)]})
        b = _version("b", {1: [_score(0.5), _score(0.5, area="Hall")]})
        assert "Hall" in compare.format_comparison(_plan(), [a, b]).splitlines()

    def test_the_record_says_what_was_scored_and_carries_the_house(
        self, tmp_path
    ) -> None:
        house = tmp_path / "mine.yaml"
        house.write_text("name: mine\n")
        a = _version("a", {1: [_score(0.5)]})
        record = compare.to_record(_plan(profile=str(house)), [a, a], "harness x")
        json.dumps(record)
        assert record["house"]["file"] == "name: mine\n"
        assert record["scored"] == [
            "2026-11-30T00:00:00+00:00",
            "2026-12-01T00:00:00+00:00",
        ]
        assert record["lived"][0] == "2026-11-28T00:00:00+00:00"
        assert record["versions"][0]["runs"][0]["all_areas"]["accuracy"] == 0.5

    def test_house_totals_are_the_score_tables(self) -> None:
        scores = [_score(0.5, 60), _score(0.7, 120, area="Hall")]
        house = score.house_totals(scores)
        assert house["accuracy"] == pytest.approx(0.6)
        assert house["false_clears_per_day"] == 4.0
        assert house["phantom_hours"] == 1.0
        assert house["clear_lag_median"] == 90.0
        assert house["detect_lag_median"] is None
        assert "1.5m" in score.format_scores(scores).splitlines()[-1]
        assert score.house_totals([]) == {}

    def test_the_tally_stays_out_of_the_json(self) -> None:
        a = _version("a", {1: [_score(0.5)]})
        record = compare.to_record(_plan(), [a, a], "harness x")
        assert "tally" not in record["versions"][0]["runs"][0]["areas"][0]
        assert "tally" not in score.scores_json([_score(0.5)])


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty project with two integrations to compare by path."""
    monkeypatch.chdir(tmp_path)
    for name in ("one", "two"):
        code = tmp_path / name / "thing"
        code.mkdir(parents=True)
        (code / "manifest.json").write_text('{"domain": "thing", "version": "1"}')
    return tmp_path


ENTITY = ("--entity", "binary_sensor.{area}_occupied")
PATHS = ("./one/thing", "./two/thing")


class TestCommand:
    @pytest.fixture
    def built(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
        """Stand in for the hour of building: note each build, score it 0.5."""
        builds: list[tuple[str, int]] = []

        def live(path, plan, version, seed, warn):
            del warn
            path.mkdir(parents=True)
            (path / MARKER).write_text(json.dumps({"building": True}))
            builds.append((version.label, seed))
            version.notes = {"version": "1"} | _SOURCE
            version.runs[seed] = [_score(0.5)]
            return score.Truth([(plan.window[0], plan.until)], {})

        monkeypatch.setattr(compare, "live", live)
        return builds

    def test_it_lives_two_weeks_unless_told(self, project, built, monkeypatch) -> None:
        good = compare.live

        def live(path, plan, version, seed, warn):
            assert plan.days == plan.options["days"] == 14
            return good(path, plan, version, seed, warn)

        monkeypatch.setattr(compare, "live", live)
        assert cli.main(["compare", *PATHS, *ENTITY, "--seeds", "1"]) == 0
        assert built

    def test_every_version_lives_every_seed_and_nothing_is_left(
        self, project, built, capsys
    ) -> None:
        argv = ["compare", *PATHS, *ENTITY, "--seeds", "2", "--seed", "7"]
        assert cli.main([*argv, "--save", "out.json"]) == 0
        assert built == [(p, s) for s in (7, 8) for p in PATHS]
        assert not list((project / "instances").iterdir())
        assert "B - A" in capsys.readouterr().out
        record = json.loads((project / "out.json").read_text())
        assert [len(v["runs"]) for v in record["versions"]] == [2, 2]

    def test_one_version_is_tried_with_everything_and_without(
        self, project, built, monkeypatch
    ) -> None:
        good, told = compare.live, []

        def live(path, plan, version, seed, warn):
            told.append(version.without)
            return good(path, plan, version, seed, warn)

        monkeypatch.setattr(compare, "live", live)
        argv = ["compare", PATHS[0], *ENTITY, "--seeds", "1", "--without", "motion"]
        assert cli.main([*argv, "--save", "out.json"]) == 0
        assert built == [(PATHS[0], 1234), (f"{PATHS[0]} without motion", 1234)]
        assert told == [(), ("motion",)]
        record = json.loads((project / "out.json").read_text())
        assert [v["without"] for v in record["versions"]] == [[], ["motion"]]

    def test_several_versions_all_do_without(self, project, built, monkeypatch) -> None:
        good, told = compare.live, []

        def live(path, plan, version, seed, warn):
            told.append(version.without)
            return good(path, plan, version, seed, warn)

        monkeypatch.setattr(compare, "live", live)
        argv = ["compare", *PATHS, *ENTITY, "--seeds", "1", "--without", "motion"]
        assert cli.main(argv) == 0
        assert told == [("motion",), ("motion",)]

    def test_keep_keeps_the_instances(self, project, built) -> None:
        assert cli.main(["compare", *PATHS, *ENTITY, "--seeds", "1", "--keep"]) == 0
        assert len(list((project / "instances").iterdir())) == len(built) == 2

    def test_a_failure_keeps_the_instance_and_the_seeds_before_it(
        self, project, built, monkeypatch, capsys
    ) -> None:
        good = compare.live

        def live(path, plan, version, seed, warn):
            truth = good(path, plan, version, seed, warn)
            if seed == 2:
                raise RuntimeError("backfill failed")
            return truth

        monkeypatch.setattr(compare, "live", live)
        argv = ["compare", *PATHS, *ENTITY, "--seed", "1", "--save", "out.json"]
        assert cli.main(argv) == 2
        err = capsys.readouterr().err
        assert "backfill failed" in err
        assert "to look into" in err
        assert len(list((project / "instances").iterdir())) == 1
        record = json.loads((project / "out.json").read_text())
        assert [run["seed"] for run in record["versions"][0]["runs"]] == [1]

    def test_different_lives_are_warned_about(
        self, project, built, monkeypatch, capsys
    ) -> None:
        good = compare.live

        def live(path, plan, version, seed, warn):
            truth = good(path, plan, version, seed, warn)
            if version.label == PATHS[1]:
                truth.occupied["Kitchen"] = [plan.window]
            return truth

        monkeypatch.setattr(compare, "live", live)
        assert cli.main(["compare", *PATHS, *ENTITY, "--seeds", "1"]) == 0
        assert "did not live the same days" in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("argv", "message"),
        [
            ([PATHS[0], *ENTITY], "two or more"),
            ([PATHS[0], PATHS[0], *ENTITY], "two or more"),
            ([*PATHS], "pass --entity"),
            ([PATHS[0], *ENTITY, "--without", "sonar"], "no 'sonar' to leave out"),
            ([*PATHS, "--entity", "nope"], "needs {area}"),
            ([*PATHS, *ENTITY, "--days", "0"], "--days"),
            ([*PATHS, *ENTITY, "--days", "2", "--score-days", "3"], "--score-days"),
            ([*PATHS, *ENTITY, "--seeds", "0"], "--seeds"),
            ([*PATHS, *ENTITY, "--until", "2999-01-01T00:00:00+00:00"], "future"),
        ],
    )
    def test_nonsense_is_refused_before_anything_is_built(
        self, project, built, capsys, argv: list[str], message: str
    ) -> None:
        assert cli.main(["compare", *argv]) == 2
        assert message in capsys.readouterr().err
        assert not built


def _played(version: compare.Version, seed: int, peak: float) -> None:
    """Note a script of two rooms as played, with that peak in the first."""
    found = []
    for name, value in (("Kitchen", (peak, 4.0)), ("Hall", (5.0, 1.0))):
        area = SimpleNamespace(slug=name.lower(), name=name)
        found.append(
            play.RoomResult(
                SimpleNamespace(area=area, occupied=(), peak="sensor.p"),  # type: ignore[arg-type]
                f"binary_sensor.{name.lower()}_occupied",
                "off",
                ((3.0, "on"),),
                _score(0.5, area=name),
                value,
            )
        )
    played = play.Played(UNTIL, UNTIL + timedelta(minutes=10), 0.0)
    version.plays[seed] = (played, found)
    version.runs[seed] = [result.score for result in found]


class TestScenario:
    @pytest.fixture
    def script(self, project: Path) -> str:
        (project / "s.yaml").write_text(
            "name: stuck\nprofile: minimal\nlearn: 2\nduration: 10m\n"
            f"rooms: {{{next(iter(PROFILES['minimal'].areas)).slug}: {{}}}}\n"
        )
        return "s.yaml"

    @pytest.fixture
    def untils(self) -> list[datetime]:
        """When the days learnt ended, for each build."""
        return []

    @pytest.fixture
    def built(
        self, project: Path, untils, monkeypatch: pytest.MonkeyPatch
    ) -> list[tuple[str, int, int]]:
        """Stand in for building and playing: note each build."""
        builds: list[tuple[str, int, int]] = []

        def build(path, plan, version, seed, warn):
            del warn
            path.mkdir(parents=True)
            (path / MARKER).write_text(json.dumps({"building": True}))
            builds.append((version.label, seed, plan.days))
            assert plan.options["days"] == plan.days
            untils.append(plan.until)
            (project / "s.yaml").write_text("edited: while it played")
            version.notes = {"version": "1"} | _SOURCE
            return SimpleNamespace(path=path)

        def play_in(stages, _script):
            runs = []
            for stage in stages:
                version = compare.Version(stage.label, Thing(), Source(LOCAL, "/x"))
                _played(version, 0, 60.0 if stage.label == PATHS[0] else 90.0)
                runs.append(household.Run(*version.plays[0], ["it was late"]))
            return runs

        monkeypatch.setattr(compare, "build", build)
        monkeypatch.setattr(household, "play_in", play_in)
        monkeypatch.setattr(score, "load_truth", lambda _path: score.Truth([], {}))
        return builds

    def test_the_versions_play_it_under_every_seed(
        self, project, script, built, untils, capsys
    ) -> None:
        written = (project / script).read_text()
        argv = ["compare", *PATHS, *ENTITY, "--scenario", script, "--seeds", "2"]
        assert cli.main([*argv, "--seed", "1", "--save", "out.json"]) == 0
        assert built == [(p, s, 2) for s in (1, 2) for p in PATHS]
        assert not list((project / "instances").iterdir())
        out, err = capsys.readouterr()
        table = out.rsplit("all areas", 1)[1].splitlines()
        peaks = [line.split() for line in table if line.startswith("  peak")]
        assert peaks == [
            ["peak", "60.00", "90.00", "+30.00"],
            ["peak", "5.00", "5.00", "+0.00"],
        ]
        assert "changes/day" not in out
        assert "phantom" not in out
        assert untils[0] == untils[1] <= untils[2] == untils[3]
        assert "2 days learnt first" in out
        assert err.count("seed 2: it was late") == 4  # as it plays, and at the end
        record = json.loads((project / "out.json").read_text())
        assert record["scenario"]["file"] == written
        assert "scored" not in record
        run = record["versions"][1]["runs"][0]
        assert run["rooms"][0] == {
            "area": "Kitchen",
            "entity": "binary_sensor.kitchen_occupied",
            "before": "off",
            "changes": [{"at": 3.0, "state": "on"}],
            "peak": {"value": 90.0, "at": 4.0},
        }
        assert run["played"][0] == UNTIL.isoformat()
        assert len(record["warnings"]) == 4

    def test_versions_that_learnt_different_days_are_warned_about(
        self, script, built, monkeypatch, capsys
    ) -> None:
        lives = iter([{}, {"Kitchen": [(UNTIL, UNTIL)]}])
        monkeypatch.setattr(
            score, "load_truth", lambda _path: score.Truth([], next(lives))
        )
        argv = ["compare", *PATHS, *ENTITY, "--scenario", script, "--seeds", "1"]
        assert cli.main(argv) == 0
        assert built
        assert "did not live the same days" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "extra",
        [
            ("--days", "3"),
            ("--profile", "minimal"),
            ("--score-days", "1"),
            ("--min-visit", "5"),
            ("--until", "2026-01-01T00:00:00+00:00"),
        ],
    )
    def test_what_the_file_says_cant_be_said_again(
        self, script, built, capsys, extra
    ) -> None:
        argv = ["compare", *PATHS, *ENTITY, "--scenario", script, *extra]
        assert cli.main(argv) == 2
        assert f"{extra[0]}: not with --scenario" in capsys.readouterr().err
        assert not built


class TestLive:
    def test_code_that_changes_between_seeds_is_warned_about(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        commits = iter(["one", "two"])
        windows = []

        def create(path, **options):
            del path, options
            notes = _SOURCE | {"version": "1", "checkout": {"commit": next(commits)}}
            return SimpleNamespace(
                integrations={"thing": notes}, profile=SimpleNamespace(areas=AREAS)
            )

        def grade(*_args, since, **_options):
            windows.append(since)
            return [_score(0.5)]

        monkeypatch.setattr(compare.Instance, "create", create)
        monkeypatch.setattr(score, "score_instance", grade)
        monkeypatch.setattr(score, "missing_history", lambda _path: None)
        monkeypatch.setattr(score, "load_truth", lambda _path: score.Truth([], {}))
        warnings: list[str] = []
        version = compare.Version("thing@local", Thing(), Source(LOCAL, "/x"))
        for seed in (1, 2):
            compare.live(tmp_path, _plan(), version, seed, warnings.append)
        assert len(warnings) == 1
        assert "changed between runs" in warnings[0]
        assert windows == [datetime(2026, 11, 30, tzinfo=UTC)] * 2
