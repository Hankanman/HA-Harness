"""Tests for leaving sensors out of what an integration is told (``--without``)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import override

import pytest

from harness import history
from harness.house.loader import load_text
from harness.instance.base import InstanceError
from harness.instance.instance import Instance
from harness.plugins import BuildContext, Configured, Plugin, aod
from harness.profiles import (
    PROFILES,
    Profile,
    ProfileError,
    area_entities,
    leave_out,
    shared_entities,
)
from harness.sources import LOCAL, Source

UNTIL = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def house() -> Profile:
    return load_text(
        "name: shared\ndescription: Two rooms\nrooms:\n"
        "  lounge:\n    purpose: social\n    sensors: {motion: 2, mmwave_steady: 1, "
        "temperature: 1, custom_binary: 1}\n"
        "  hall: {purpose: passageway, sensors: {motion: 1}, "
        "shares: [lounge.motion_1, lounge.motion_2]}\n"
        "people: [{id: a, name: A, bedroom: lounge, role: home_worker}]\n"
        "integrations: {aod: {away_entity: lounge.custom_binary_1}}\n"
    )


def _told(profile: Profile, slug: str) -> set[str]:
    area = profile.area(slug)
    lists = [*area_entities(area).values(), *shared_entities(profile, area).values()]
    return {entity for entities in lists for entity in entities}


class TestNames:
    def test_a_kind_goes_from_every_room_and_from_those_sharing_it(self, house) -> None:
        less = leave_out(house, ["motion"])
        assert "motion" not in area_entities(less.area("lounge"))
        assert _told(less, "hall") == set()

    def test_mmwave_is_every_sort_of_it(self, house) -> None:
        less = leave_out(house, ["mmwave"])
        assert _told(house, "lounge") - _told(less, "lounge") == {
            "binary_sensor.lounge_mmwave_steady_1"
        }

    def test_one_rooms_kind_leaves_the_others(self, house) -> None:
        less = leave_out(house, ["hall.motion"])
        assert _told(less, "lounge") == _told(house, "lounge")
        assert "binary_sensor.hall_motion_1" not in _told(less, "hall")

    def test_one_sensor_leaves_the_next_its_own_name(self, house) -> None:
        less = leave_out(house, ["lounge.motion_1"])
        assert area_entities(less.area("lounge"))["motion"] == [
            "binary_sensor.lounge_motion_2"
        ]
        assert "binary_sensor.lounge_motion_1" not in _told(less, "hall")

    @pytest.mark.parametrize(
        "name",
        ["sonar", "motion_1", "attic.motion", "lounge.motion_3", "hall.mmwave", ""],
    )
    def test_what_the_house_lacks_is_refused(self, house, name: str) -> None:
        with pytest.raises(ProfileError, match="to leave out"):
            _ = leave_out(house, [name])


def test_nothing_that_happens_changes() -> None:
    full = PROFILES["couple"]
    less = leave_out(full, ["motion", "bedroom.temperature"])

    def lived(profile: Profile):
        lives = history.generate(profile, days=2, time_zone="UTC", seed=3, end=UNTIL)
        # Only the rooms' own descriptions say what is left out.
        return {
            slug: replace(life, area=full.area(slug)) for slug, life in lives.items()
        }

    assert lived(less) == lived(full)


class TestBuild:
    def test_the_integration_is_not_told_but_the_house_is_whole(self, tmp_path) -> None:
        seen: list[BuildContext] = []

        class Listens(Plugin):
            name = "listens"
            domain = "listens"

            @override
            def configure(self, context: BuildContext) -> Configured:
                seen.append(context)
                return Configured()

        code = tmp_path / "listens"
        code.mkdir()
        (code / "manifest.json").write_text('{"domain": "listens", "version": "1"}')
        built = Instance.create(
            tmp_path / "inst",
            profile_name="couple",
            integrations=[(Listens(), Source(LOCAL, str(code)))],
            days=0,
            seed=1,
            time_zone="UTC",
            port=8123,
            without=["motion"],
        )
        (context,) = seen
        assert context.profile is not None
        assert all("motion" not in area_entities(a) for a in context.profile.areas)
        assert built.meta["without"] == ["motion"]
        assert any("motion" in area_entities(a) for a in built.profile.areas)
        config = (built.path / "configuration.yaml").read_text()
        assert "office_motion_1" in config

    @pytest.mark.parametrize(
        ("profile", "message"), [(None, "give a house"), ("couple", "no 'sonar'")]
    )
    def test_nothing_to_leave_out_is_refused(
        self, tmp_path, profile: str | None, message: str
    ) -> None:
        with pytest.raises(InstanceError, match=message):
            _ = Instance.create(
                tmp_path / "inst",
                profile_name=profile,
                days=0,
                seed=1,
                time_zone="UTC",
                port=8123,
                without=["sonar"],
            )
        assert not (tmp_path / "inst").exists()


def test_aod_does_not_follow_an_away_sensor_it_is_not_told_of(house) -> None:
    assert aod.away_entity(house) == "binary_sensor.lounge_custom_binary_1"
    assert aod.away_entity(leave_out(house, ["custom_binary"])) is None
