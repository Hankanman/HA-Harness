"""The truth of who was where: each person's and pet's own stays."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
import json
from pathlib import Path

import pytest

from harness import household, score, simulate
from harness.profiles import PROFILES, Profile
from harness.score import PET, RESIDENT, VISITOR, Stay
from harness.spans import merge

START = datetime(2026, 3, 2, tzinfo=UTC)


def _at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


def _stay(a: float, b: float, place: str = "kitchen", kind: str = RESIDENT) -> Stay:
    return Stay(_at(a), _at(b), kind, place)


def _planned(path: Path, profile: Profile, hours: float = 72) -> score.Truth:
    simulate.plan(
        profile,
        start=START,
        hours=hours,
        time_zone="Europe/London",
        seed="s",
        truth=score.TruthLog(path, reset=True),
    )
    return score.read_truth(path)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / score.TRUTH_FILE


@pytest.mark.parametrize("name", ["couple", "family"])
def test_everyone_is_accounted_for_the_whole_time(path: Path, name: str) -> None:
    truth = _planned(path, PROFILES[name])

    home = PROFILES[name].household
    assert isinstance(home, household.Household)
    kinds = {who: {stay.kind for stay in stays} for who, stays in truth.people.items()}
    assert kinds == {
        **{person.slug: {RESIDENT} for person in home.people},
        **{person.slug: {VISITOR} for person in home.visitors},
        **{pet.slug: {PET} for pet in home.pets},
    }
    for stays in truth.people.values():
        assert stays[0].start == START
        assert stays[-1].end == START + timedelta(hours=72)
        assert all(a.end == b.start for a, b in pairwise(stays))


@pytest.mark.parametrize("name", ["couple", "family"])
def test_a_room_is_occupied_exactly_when_a_person_is_in_it(
    path: Path, name: str
) -> None:
    truth = _planned(path, PROFILES[name])

    for area in PROFILES[name].areas:
        there = merge(
            (stay.start, stay.end)
            for stays in truth.people.values()
            for stay in stays
            if stay.place == area.slug and stay.kind != PET
        )
        assert there == truth.occupied.get(area.name, [])


def test_people_sleep_in_the_truth_and_go_out(path: Path) -> None:
    stays = [
        s for who in _planned(path, PROFILES["couple"]).people.values() for s in who
    ]
    assert any(s.asleep and s.kind == RESIDENT for s in stays)
    assert any(s.place == household.OUT for s in stays)
    assert any(s.activity for s in stays)
    assert not any(s.asleep and s.place == household.OUT for s in stays)


def test_a_room_the_profile_has_not_is_elsewhere(path: Path) -> None:
    couple = PROFILES["couple"]
    whole = _planned(path, couple)
    truth = _planned(
        path,
        replace(couple, areas=tuple(a for a in couple.areas if a.slug != "office")),
    )

    places = {stay.place for stays in truth.people.values() for stay in stays}
    assert "office" not in places
    assert household.ELSEWHERE in places
    assert "office" in {s.place for stays in whole.people.values() for s in stays}


def test_a_house_without_a_household_has_nobody_in_particular(path: Path) -> None:
    truth = _planned(path, PROFILES["minimal"])
    assert truth.occupied
    assert truth.people == {}


def test_consecutive_plans_carry_on(path: Path) -> None:
    """Two days planned one at a time are the two days planned at once."""
    whole = _planned(path, PROFILES["couple"], hours=48)
    log = score.TruthLog(path, reset=True)
    for day in range(2):
        simulate.plan(
            PROFILES["couple"],
            start=START + timedelta(days=day),
            hours=24,
            time_zone="Europe/London",
            seed=f"another:{day}",
            household_seed="s",
            truth=log,
        )
    halves = score.read_truth(path)
    midnight = START + timedelta(days=1)
    for who, stays in whole.people.items():
        cut = [
            part
            for s in stays
            for part in (
                [replace(s, end=midnight), replace(s, start=midnight)]
                if s.start < midnight < s.end
                else [s]
            )
        ]
        assert halves.people[who] == cut


def test_every_detail_survives_the_file(path: Path) -> None:
    stay = Stay(
        _at(0),
        _at(9) + timedelta(microseconds=123457),
        VISITOR,
        "guest_room",
        asleep=True,
        activity="staying over",
    )
    score.TruthLog(path).person("gran", stay)
    assert score.read_truth(path).people == {"gran": [stay]}


def test_an_older_reader_cannot_take_it_for_occupancy(path: Path) -> None:
    score.TruthLog(path).person("nurse", _stay(0, 9))
    assert set(json.loads(path.read_text())) == {"person"}
    assert score.read_truth(path).occupied == {}


def test_time_not_driven_is_taken_out_of_a_stay(path: Path) -> None:
    log = score.TruthLog(path)
    log.person("nurse", _stay(0, 60))
    log.person("nurse", _stay(60, 90, "hall"))
    log.gap(_at(20), _at(30))
    log.gap(_at(70), _at(9000))

    assert score.read_truth(path).people["nurse"] == [
        _stay(0, 20),
        _stay(30, 60),
        _stay(60, 70, "hall"),
    ]


def test_a_later_plan_replaces_what_a_killed_run_had_planned(path: Path) -> None:
    """A run killed outright leaves a day of plans it never drove."""
    log = score.TruthLog(path)
    log.person("nurse", _stay(0, 60))
    log.person("nurse", _stay(60, 90, "hall"))
    log.person("partner", _stay(0, 90, "office"))
    log.person("nurse", _stay(40, 70, "bedroom"))

    truth = score.read_truth(path)
    assert truth.people["nurse"] == [
        _stay(0, 40),
        _stay(40, 70, "bedroom"),
        _stay(70, 90, "hall"),
    ]
    assert truth.people["partner"] == [_stay(0, 90, "office")]
