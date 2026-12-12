"""Tests for the harness's simulated household (``harness/household.py``).

The household decides who is home, where, and whether they are asleep; the
history generator turns that into areas and sensors. These tests hold the
household to what a real family's week looks like (the house empties on a
school day, the five-year-old is never left alone) and the machinery to
the properties the rest of the harness relies on (timelines without gaps,
any two windows agreeing on their overlap).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
import hashlib
from itertools import pairwise
import json
from zoneinfo import ZoneInfo

import pytest
import variants as houses
from variants import FAMILY
import yaml

from harness import (
    history,
    household,
    mock_config,
    simulate,
    storage,
    timeline as contract,
)
from harness.household import OUT, Segment
from harness.plugins import aod
from harness.plugins.aod import (
    CONF_AWAY_MODE_ENTITY,
    CONF_PEOPLE,
    CONF_PERSON_ENTITY,
    CONF_PERSON_SLEEP_AREA,
    CONF_PERSON_SLEEP_SENSORS,
)
from harness.profiles import CHANNELS, AreaSpec, Profile, area_entities, get_profile
from harness.spans import complement, intersect
from harness.timeline import blind_moves, wall_time

TZ_NAME = "Europe/London"
TZ = ZoneInfo(TZ_NAME)
#: A Monday in term time.
TERM_MONDAY = datetime(2026, 11, 9, 0, 0, tzinfo=TZ)


def _window(days: int, seed: str = "test") -> tuple[datetime, datetime, dict]:
    start = TERM_MONDAY.astimezone(UTC)
    end = start + timedelta(days=days)
    people = household.timelines(
        FAMILY, start=start, end=end, time_zone=TZ_NAME, seed=seed
    )
    return start, end, people


def _at(timeline: list[Segment], moment: datetime) -> Segment:
    for segment in timeline:
        if segment.start <= moment < segment.end:
            return segment
    raise AssertionError(f"no segment at {moment}")


def _local(day: datetime, hour: float) -> datetime:
    return (day + timedelta(hours=hour)).astimezone(UTC)


class TestTimelines:
    def test_every_person_is_somewhere_all_the_time(self) -> None:
        start, end, people = _window(14)
        for slug, timeline in people.items():
            assert timeline[0].start == start, slug
            assert timeline[-1].end == end, slug
            for before, after in pairwise(timeline):
                assert before.end == after.start, slug
                assert after.end > after.start, slug

    def test_nobody_sleeps_away_from_home(self) -> None:
        _, _, people = _window(14)
        for timeline in people.values():
            assert not any(s.asleep and s.place == OUT for s in timeline)

    def test_generation_is_reproducible(self) -> None:
        assert _window(3, "a")[2] == _window(3, "a")[2]
        assert _window(3, "a")[2] != _window(3, "b")[2]

    def test_back_to_back_activities_keep_their_labels(self) -> None:
        # Cooking runs straight into dinner in the kitchen; both must stay
        # findable by label (the oven keys on one, the meal on the other).
        _, _, people = _window(7)
        handovers = [
            (before.label, after.label)
            for timeline in people.values()
            for before, after in pairwise(timeline)
            if before.place == after.place == "kitchen"
        ]
        assert ("cooking", "dinner") in handovers
        for timeline in people.values():
            for before, after in pairwise(timeline):
                if before.place == after.place and before.asleep == after.asleep:
                    assert before.label != after.label

    def test_windows_agree_on_their_overlap(self) -> None:
        # The simulation and the backfill generate one window at a time;
        # people must carry on across the seams.
        start, end, whole = _window(4)
        middle = start + timedelta(days=2, hours=7, minutes=13)
        first = household.timelines(
            FAMILY, start=start, end=middle, time_zone=TZ_NAME, seed="test"
        )
        second = household.timelines(
            FAMILY, start=middle, end=end, time_zone=TZ_NAME, seed="test"
        )
        for slug in whole:
            moment = start
            while moment < end:
                part = first if moment < middle else second
                expected = _at(whole[slug], moment)
                actual = _at(part[slug], moment)
                assert (actual.place, actual.asleep) == (
                    expected.place,
                    expected.asleep,
                ), (slug, moment)
                moment += timedelta(minutes=7)


class TestFamilyLife:
    def test_the_house_empties_on_a_school_day(self) -> None:
        start, _, people = _window(7)
        home = contract.anyone_home(people)
        empty = []
        cursor = start
        for a, b in home:
            if a > cursor:
                empty.append((cursor, a))
            cursor = b
        # Tuesday: office, work, two schools and lectures all overlap.
        tuesday = _local(TERM_MONDAY + timedelta(days=1), 13.0)
        assert any(a <= tuesday < b for a, b in empty)
        assert sum((b - a).total_seconds() for a, b in empty) > 8 * 3600

    def test_children_are_at_school_in_term_time(self) -> None:
        _, _, people = _window(14)
        at_school = checked = 0
        for offset in range(14):
            day = TERM_MONDAY + timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            for slug in ("mia", "leo"):
                checked += 1
                segment = _at(people[slug], _local(day, 11.0))
                at_school += segment.place == OUT and segment.label == "school"
        # Allowing for the odd sick day.
        assert at_school >= checked - 2

    def test_school_nights_are_spent_asleep_in_their_own_rooms(self) -> None:
        _, _, people = _window(14)
        for offset in range(13):
            day = TERM_MONDAY + timedelta(days=offset)
            if day.weekday() >= 4:
                continue
            night = _local(day, 26.0)  # 02:00 the next morning
            for person in FAMILY.people:
                if person.slug in ("jordan", "mia"):
                    # Out late, or in with the parents before dawn.
                    continue
                segment = _at(people[person.slug], night)
                assert segment.asleep, (person.slug, night)
                assert segment.place == person.bedroom

    @pytest.mark.parametrize("seed", ["one", "two", "three"])
    def test_the_five_year_old_is_never_home_alone(self, seed: str) -> None:
        start, end, people = _window(56, seed)
        grown_ups = [people[slug] for slug in ("alex", "sam", "jordan")]
        moment = start
        while moment < end:
            if _at(people["mia"], moment).home:
                assert any(_at(t, moment).home for t in grown_ups), moment
            moment += timedelta(minutes=10)

    def test_children_are_home_in_the_summer_holidays(self) -> None:
        start = datetime(2026, 8, 3, tzinfo=TZ).astimezone(UTC)
        end = start + timedelta(days=21)
        people = household.timelines(
            FAMILY, start=start, end=end, time_zone=TZ_NAME, seed="summer"
        )
        assert not any(s.label == "school" for t in people.values() for s in t), (
            "no school in August"
        )
        assert not any(s.label == "uni" for s in people["jordan"])

    def test_the_cleaner_comes_while_the_family_is_out(self) -> None:
        _, _, people = _window(14)
        residents = {p.slug for p in FAMILY.people}
        cleaning = [s for s in people["cleaner"] if s.home]
        assert cleaning, "a fortnight without the cleaner"
        thursday_alone = 0.0
        for segment in cleaning:
            assert segment.start.astimezone(TZ).weekday() == 3
            middle = segment.start + (segment.end - segment.start) / 2
            if not any(_at(people[slug], middle).home for slug in residents):
                thursday_alone += (segment.end - segment.start).total_seconds()
        # The house is occupied with nobody who lives there in it.
        assert thursday_alone > 3600

    def test_the_cat_is_never_one_of_the_people(self) -> None:
        start, end, people = _window(7)
        assert "pepper" not in people
        pet = household.pet_timeline(
            FAMILY, start=start, end=end, time_zone=TZ_NAME, seed="test"
        )
        assert pet[0].start == start and pet[-1].end == end
        napping = sum((s.end - s.start).total_seconds() for s in pet if s.asleep)
        assert napping > 0.4 * (end - start).total_seconds()

    @pytest.mark.parametrize("seed", ["1234", "trips"])
    def test_vacation_follows_the_people_of_any_house(self, seed: str) -> None:
        # Read off the lives, so a house with no student, or with a different
        # cast, gets it too, and never while a resident is home.
        start = TERM_MONDAY.astimezone(UTC)
        end = start + timedelta(days=200)
        for house in (houses.COUPLE, FAMILY):
            people = household.timelines(
                house, start=start, end=end, time_zone=TZ_NAME, seed=seed
            )
            spans = household.vacation_spans(
                house, start=start, end=end, time_zone=TZ_NAME, seed=seed
            )
            residents = {p.slug for p in house.people}
            home = contract.anyone_home(
                {slug: line for slug, line in people.items() if slug in residents}
            )
            for a, b in spans:
                assert b - a >= timedelta(hours=24), (a, b)
                assert not any(h_a < b and h_b > a for h_a, h_b in home), (a, b)
        couple = household.vacation_spans(
            houses.COUPLE, start=start, end=end, time_zone=TZ_NAME, seed="trips"
        )
        assert couple, "a couple that never goes away in 200 days"

    def test_vacation_spans_agree_across_windows(self) -> None:
        # A trip is the same one whichever window sees it, cut at its edges.
        start = TERM_MONDAY.astimezone(UTC)
        whole = household.vacation_spans(
            houses.COUPLE,
            start=start,
            end=start + timedelta(days=120),
            time_zone=TZ_NAME,
            seed="trips",
        )
        assert whole
        a, b = whole[0]
        middle = a + (b - a) / 2
        cut = household.vacation_spans(
            houses.COUPLE,
            start=middle,
            end=middle + timedelta(hours=6),
            time_zone=TZ_NAME,
            seed="trips",
        )
        assert cut == [(middle, middle + timedelta(hours=6))]

    def test_vacation_mode_only_while_everyone_is_away(self) -> None:
        start = TERM_MONDAY.astimezone(UTC)
        end = start + timedelta(days=120)
        people = household.timelines(
            FAMILY, start=start, end=end, time_zone=TZ_NAME, seed="trips"
        )
        spans = household.vacation_spans(
            FAMILY, start=start, end=end, time_zone=TZ_NAME, seed="trips"
        )
        assert spans, "four months without a weekend away"
        home = contract.anyone_home(people)
        for a, b in spans:
            assert not any(h_a < b and h_b > a for h_a, h_b in home), (a, b)


class TestDevices:
    """What the household's phones and sleep trackers report."""

    @pytest.fixture(scope="class")
    @classmethod
    def window(cls) -> dict:
        start = TERM_MONDAY.astimezone(UTC)
        return {
            "start": start,
            "end": start + timedelta(days=7),
            "time_zone": TZ_NAME,
            "seed": "devices",
        }

    def test_phones_notice_comings_and_goings_late(self, window) -> None:
        people = household.timelines(FAMILY, **window)
        phones = household.phone_reports(FAMILY, **window)
        assert "mia" not in phones, "no phone at five"
        leo = phones["leo"]
        truth = [
            (after.start, after.home)
            for before, after in pairwise(people["leo"])
            if before.home != after.home
        ]
        for moment, home in leo[1:]:
            # Each report follows a real change, within the lag.
            real = max(t for t, h in truth if t <= moment and h == home)
            assert timedelta(0) <= moment - real <= timedelta(minutes=6)

    def test_sleep_trackers_lag_and_sleep_through_the_loo(self, window) -> None:
        people = household.timelines(FAMILY, **window)
        reports = household.sleep_reports(FAMILY, **window)
        sam = reports["sam"]
        asleep_spans = [
            (a, b) for (a, on), (b, _) in pairwise([*sam, (window["end"], False)]) if on
        ]
        loo_trips = [s for s in people["sam"] if s.label == "night-time loo"]
        assert loo_trips, "a week without getting up in the night"
        for trip in loo_trips:
            # Still "asleep" while actually in the bathroom.
            assert any(a <= trip.start and trip.end <= b for a, b in asleep_spans)
        for a, _ in asleep_spans[1:]:
            segment = _at(people["sam"], a)
            assert segment.asleep, "the tracker only decides once they are asleep"

    def test_sleep_confidence_reads_high_while_asleep(self, window) -> None:
        reports = household.sleep_reports(FAMILY, **window)
        readings = household.sleep_confidence(
            reports["jordan"], end=window["end"], seed="devices", slug="jordan"
        )
        state = dict(reports["jordan"])
        current = False
        high = low = 0
        for moment, value in readings:
            current = state.get(moment, current)
            if current:
                high += value >= 75
            else:
                low += value < 75
        assert high and low
        assert high + low >= 0.97 * len(readings)

    def test_reports_agree_across_windows(self, window) -> None:
        middle = window["start"] + timedelta(days=3, hours=5, minutes=17)
        whole = household.sleep_reports(FAMILY, **window)
        later = household.sleep_reports(FAMILY, **{**window, "start": middle})

        def state_at(states, moment):
            value = states[0][1]
            for at, v in states:
                if at > moment:
                    break
                value = v
            return value

        moment = middle
        while moment < window["end"]:
            for slug in whole:
                assert state_at(whole[slug], moment) == state_at(later[slug], moment)
            moment += timedelta(minutes=11)


class TestSensors:
    @pytest.fixture(scope="class")
    @classmethod
    def generated(cls) -> dict[str, history.AreaHistory]:
        return history.generate(
            get_profile("family"),
            days=7,
            time_zone=TZ_NAME,
            seed="sensors",
            end=(TERM_MONDAY + timedelta(days=7)).astimezone(UTC),
        )

    @staticmethod
    def _sensor(area: history.AreaHistory, channel: str) -> history.SensorHistory:
        return next(s for s in area.sensors if s.channel == channel)

    def test_mmwave_sees_sleepers_the_pir_misses(self, generated) -> None:
        bedroom = generated["bedroom"]
        assert self._sensor(bedroom, "mmwave").observed_prob_given_true > 0.95
        assert self._sensor(bedroom, "motion").observed_prob_given_true < 0.2

    def test_a_long_unoccupied_delay_holds_the_room(self, generated) -> None:
        study = generated["study"]
        slow = self._sensor(study, "mmwave_slow")
        active = [r for r in slow.runs if r.active]
        for run in study.occupied[:-1]:
            # On for the full ten minutes after each visit, unless someone
            # came back sooner.
            held = any(r.start <= run.end and r.end >= run.end for r in active)
            assert held, run.end
        assert slow.observed_prob_given_false > 0.02

    def test_pir_and_mmwave_share_the_motion_section(self) -> None:
        config = aod.area_config(
            get_profile("family").area("bedroom"), get_profile("family")
        )
        assert config[aod.SECTIONS["motion"]] == [
            "binary_sensor.bedroom_motion_1",
            "binary_sensor.bedroom_mmwave_1",
        ]

    def test_the_cat_trips_the_pir_in_an_empty_room(self, generated) -> None:
        living = generated["living_room"]
        assert living.pet, "the cat never came in"
        empty = complement(
            [(r.start, r.end) for r in living.occupied], living.start, living.end
        )
        prowling = intersect(
            empty, [(s.start, s.end) for s in living.pet if not s.asleep]
        )
        pir = self._sensor(living, "motion")
        caught = intersect(prowling, [(r.start, r.end) for r in pir.runs if r.active])
        assert caught, "a PIR that never sees the cat"
        # And the cat is no one: it adds nothing to occupancy.
        assert all(p.awake + p.asleep >= 1 for p in living.presence)

    def test_doors_rest_where_a_household_leaves_them(self, generated) -> None:
        def open_share(slug: str, index: int, while_occupied: bool) -> float:
            area = generated[slug]
            sensor = next(
                s
                for s in area.sensors
                if s.channel == "door" and s.entity_id.endswith(f"_{index}")
            )
            opened = [(r.start, r.end) for r in sensor.runs if r.active]
            occupied = [(r.start, r.end) for r in area.occupied]
            spans = (
                occupied
                if while_occupied
                else complement(occupied, area.start, area.end)
            )
            total = sum((b - a).total_seconds() for a, b in spans)
            overlap = history._overlap_seconds(  # noqa: SLF001
                [history.Run(True, a, b) for a, b in opened],
                [history.Run(True, a, b) for a, b in spans],
            )
            return overlap / total

        # A bathroom door: shut while someone's in, open while it's empty.
        assert open_share("bathroom", 1, while_occupied=True) < 0.3
        assert open_share("bathroom", 1, while_occupied=False) > 0.9
        # The front door: shut nearly all the time.
        assert open_share("hallway", 1, while_occupied=False) < 0.05

    def test_the_lock_is_locked_while_the_house_sleeps_or_is_empty(
        self, generated
    ) -> None:
        hallway = generated["hallway"]
        lock = self._sensor(hallway, "lock")
        unlocked = [r for r in lock.runs if r.active]
        people = next(iter(generated.values())).people
        awake_home = contract.awake_at_home(people)
        for run in unlocked:
            if run.seconds <= 90:
                continue  # someone going through the door
            middle = run.start + (run.end - run.start) / 2
            assert any(a <= middle < b for a, b in awake_home), run
            assert 7 <= middle.astimezone(TZ).hour < 23, run

    def test_blinds_open_in_the_morning_and_close_at_night(self, generated) -> None:
        cover = self._sensor(generated["bedroom"], "cover")
        spec = CHANNELS["cover"]
        moves = [
            (run.start.astimezone(TZ), state)
            for run, state in zip(
                cover.runs, history.run_states(spec, cover), strict=True
            )
            if run.active
        ]
        assert moves, "a week without touching the blinds"
        for moment, state in moves:
            if state == "opening":
                assert 6 <= moment.hour < 12, moment
            else:
                assert state == "closing"
                assert moment.hour >= 16, moment
        # Between moves they rest open or closed, never mid-way.
        idle = {
            state
            for run, state in zip(
                cover.runs, history.run_states(spec, cover), strict=True
            )
            if not run.active
        }
        assert idle <= {"open", "closed"}

    def test_the_light_switch_is_pressed_on_entering_in_the_dark(
        self, generated
    ) -> None:
        hallway = generated["hallway"]
        presses = [r.start for r in self._sensor(hallway, "button").runs if r.active]
        assert presses
        days = (hallway.end - hallway.start).days
        assert len(presses) < 20 * days, "only when the light is off"
        for moment in presses:
            assert contract.is_dark(moment, TZ), moment
            assert any(run.start == moment for run in hallway.occupied)

    def test_a_pc_draws_power_while_someone_is_at_it(self, generated) -> None:
        study = generated["study"]
        samples = self._sensor(study, "power").samples
        # Weighted by time: a reading holds until the next (a plug reports
        # every few minutes while on, hourly on standby).
        held = [
            (at, until, value)
            for (at, value), (until, _) in pairwise([*samples, (study.end, 0.0)])
        ]
        occupied = [(r.start, r.end) for r in study.occupied]

        def share(drawing: bool, in_use: bool) -> float:
            total = matched = 0.0
            for at, until, value in held:
                if any(a <= at < b for a, b in occupied) is not in_use:
                    continue
                seconds = (until - at).total_seconds()
                total += seconds
                matched += seconds if (value > 10) is drawing else 0.0
            return matched / total

        assert share(drawing=True, in_use=True) > 0.6
        assert share(drawing=False, in_use=False) > 0.8

    def test_access_points_count_the_phones_in_reach(self, generated) -> None:
        loft = generated["loft_room"]
        counts = [v for _, v in self._sensor(loft, "wifi_clients").samples]
        phones = sum(1 for p in FAMILY.people if p.phone)
        assert max(counts) <= phones
        assert min(counts) == 0

    def test_the_combined_sensor_is_one_device_in_its_room(self) -> None:
        spec = mock_config.device_spec(get_profile("family"))
        by_id = {e["entity_id"]: e for e in spec["entities"]}
        pir = by_id["binary_sensor.living_room_motion_1"]
        mmwave = by_id["binary_sensor.living_room_mmwave_1"]
        assert pir["device"] == mmwave["device"]
        device = spec["devices"][pir["device"]]
        assert device["area"] == "Living Room"
        assert "PIR" in device["model"] and "mmWave" in device["model"]
        # Everything else is its own device.
        assert by_id["binary_sensor.living_room_motion_2"]["device"] != pir["device"]

    def test_sleepers_barely_move(self, generated) -> None:
        def motion(slug: str) -> float:
            area = generated[slug]
            sensor = next(s for s in area.sensors if s.channel == "motion")
            return sensor.observed_prob_given_true

        # A bedroom is mostly occupied by sleepers; a living room by people
        # awake. The motion each sees follows.
        assert motion("small_bedroom") < motion("living_room") / 2

    def test_motion_fires_as_someone_walks_in(self, generated) -> None:
        area = generated["kitchen"]
        sensor = next(s for s in area.sensors if s.channel == "motion")
        active = [r for r in sensor.runs if r.active]
        # Within a few seconds of walking in (a PIR reports a moment later),
        # not on the step through the door.
        late = timedelta(seconds=history.PIR_ENTRY_LATENCY_SECONDS[1])
        caught = sum(
            any(r.start <= moment + late and moment < r.end for r in active)
            for moment in area.entries
        )
        assert caught >= 0.9 * len(area.entries)
        instant = sum(
            any(r.start <= moment < r.end and r.start != moment for r in active)
            for moment in area.entries
        )
        assert instant < len(area.entries)

    def test_the_front_door_opens_for_comings_and_goings(self, generated) -> None:
        hallway = generated["hallway"]
        front = next(
            s for s in hallway.sensors if s.entity_id == "binary_sensor.hallway_door_1"
        )
        active = [r for r in front.runs if r.active]
        assert hallway.departures
        for moment in hallway.departures:
            assert any(r.start <= moment < r.end for r in active), moment

    def test_presence_counts_heads(self, generated) -> None:
        # Family dinner fills the kitchen.
        assert max(p.awake for p in generated["kitchen"].presence) >= 4
        assert all(p.asleep == 0 for p in generated["kitchen"].presence), (
            "nobody sleeps in the kitchen"
        )


class TestProfiles:
    def test_household_profiles_need_no_routines(self) -> None:
        family = get_profile("family")
        assert family.household is FAMILY
        assert all(area.occupancy is None for area in family.areas[5:])

    def test_routine_profiles_need_every_routine(self) -> None:
        with pytest.raises(ValueError, match="needs an occupancy routine"):
            Profile(
                name="broken",
                description="",
                areas=(AreaSpec("a", "A", "social", {"motion": 1}),),
            )

    def test_family_entry_points_away_mode_at_vacation(self) -> None:
        family = aod.entry_options(get_profile("family"))
        assert family[CONF_AWAY_MODE_ENTITY] == contract.VACATION_SENSOR
        assert CONF_AWAY_MODE_ENTITY not in aod.entry_options(get_profile("house"))

    def test_everyone_with_a_bedroom_area_is_set_up_for_sleep(self) -> None:
        family = aod.entry_options(get_profile("family"))
        people = {p[CONF_PERSON_ENTITY]: p for p in family[CONF_PEOPLE]}
        assert set(people) == {f"person.{p.slug}" for p in FAMILY.people}
        assert people["person.jordan"][CONF_PERSON_SLEEP_AREA] == "loft_room"
        assert people["person.jordan"][CONF_PERSON_SLEEP_SENSORS] == [
            "sensor.jordan_sleep_confidence"
        ]
        assert people["person.mia"][CONF_PERSON_SLEEP_SENSORS] == [
            "binary_sensor.mia_asleep"
        ]
        # The five-area house has only the parents' bedroom.
        house = aod.entry_options(get_profile("house"))
        assert {p[CONF_PERSON_ENTITY] for p in house[CONF_PEOPLE]} == {
            "person.alex",
            "person.sam",
        }
        assert aod.entry_options(get_profile("single")) == {}

    def test_people_phones_and_sleep_sensors_are_rendered(self) -> None:
        rendered = yaml.safe_load(
            mock_config.render(
                get_profile("family"), time_zone=TZ_NAME, frontend=False, port=1
            )
        )
        persons = {p["id"]: p for p in rendered["person"]}
        assert persons["alex"]["device_trackers"] == ["device_tracker.alex_phone"]
        # No phone: the person entity stays unknown.
        assert persons["mia"]["device_trackers"] == []
        trackers = next(
            block["device_tracker"]
            for block in rendered["template"]
            if "device_tracker" in block
        )
        assert {t["unique_id"] for t in trackers} == {
            f"person_{p.slug}_phone" for p in FAMILY.people if p.phone
        }
        sensors = {
            entity["unique_id"]
            for block in rendered["template"]
            for entity in block.get("sensor", []) + block.get("binary_sensor", [])
        }
        assert {"person_alex_sleep_confidence", "person_sam_asleep"} <= sensors

    def test_presence_sensors_are_rendered(self) -> None:
        rendered = yaml.safe_load(
            mock_config.render(
                get_profile("family"), time_zone=TZ_NAME, frontend=False, port=1
            )
        )
        sensors = {
            entity["unique_id"]: entity
            for block in rendered["template"]
            for entity in block.get("binary_sensor", [])
        }
        assert "person_mia_home" in sensors
        assert sensors["household_vacation_mode"]["name"] == "Vacation Mode"
        assert "household_anyone_home" in sensors
        knob = mock_config.person_knob(FAMILY.person(household.INFANT))
        assert knob.split(".", 1)[1] in rendered["input_boolean"]


class TestRealHomeEdges:
    """Floors, misbehaving sensors and room trackers."""

    def test_areas_are_on_floors(self, tmp_path) -> None:
        storage.write_area_registry(tmp_path, get_profile("family"))
        storage_dir = tmp_path / ".storage"
        floors = json.loads((storage_dir / "core.floor_registry").read_text())
        assert {f["floor_id"] for f in floors["data"]["floors"]} == {
            "ground_floor",
            "first_floor",
            "loft",
        }
        areas = json.loads((storage_dir / "core.area_registry").read_text())
        by_id = {a["id"]: a["floor_id"] for a in areas["data"]["areas"]}
        assert by_id["loft_room"] == "loft"
        assert by_id["kitchen"] == "ground_floor"
        assert by_id["bathroom"] == "first_floor"

    @pytest.fixture(scope="class")
    @classmethod
    def showcase(cls) -> dict[str, history.AreaHistory]:
        return history.generate(
            get_profile("showcase"),
            days=10,
            time_zone=TZ_NAME,
            seed="faults",
            end=(TERM_MONDAY + timedelta(days=10)).astimezone(UTC),
        )

    def test_a_sensor_that_drops_out_goes_unavailable_briefly(self, showcase) -> None:
        sensor = next(
            s for s in showcase["kitchen"].sensors if s.entity_id.endswith("motion_2")
        )
        assert sensor.offline, "ten days without a dropout"
        for a, b in sensor.offline:
            assert timedelta(seconds=29) < b - a <= timedelta(minutes=10)
        start = showcase["kitchen"].start
        changes = simulate.plan(
            get_profile("showcase"),
            start=start,
            hours=240,
            time_zone=TZ_NAME,
            seed="faults",
        )
        online = "input_boolean.mock_kitchen_motion_2_online"
        offs = [c for c in changes if c.knob == online and c.state == "off"]
        # The plan lives the sensors from a day before its start, so it
        # agrees with that history, from the start on.
        lived = history.generate(
            get_profile("showcase"),
            days=0,
            time_zone=TZ_NAME,
            seed="faults",
            start=start - simulate.WARM_UP,
            end=start + timedelta(hours=240),
        )
        (planned,) = [
            s for s in lived["kitchen"].sensors if s.entity_id.endswith("motion_2")
        ]
        assert len(offs) == len([span for span in planned.offline if span[1] > start])

    def test_a_stuck_sensor_holds_on_for_hours(self, showcase) -> None:
        sensor = next(
            s
            for s in showcase["living_room"].sensors
            if s.entity_id.endswith("appliance_2")
        )
        longest = max(r.seconds for r in sensor.runs if r.active)
        assert longest >= 2 * 3600

    def test_a_flapping_sensor_flaps(self, showcase) -> None:
        sensor = next(s for s in showcase["bathroom"].sensors if s.channel == "door")
        short = [r for r in sensor.runs if r.seconds <= 10]
        assert len(short) > 50

    def test_a_timed_tv_comes_on_whoever_is_home(self) -> None:
        """The family's TV: on 09:30-11:00 and 13:30-15:00 local every day."""
        start = TERM_MONDAY.astimezone(UTC)
        result = history.generate(
            get_profile("family"),
            days=2,
            time_zone=TZ_NAME,
            seed="timer",
            end=start + timedelta(days=2),
        )
        sensor = next(
            s for s in result["living_room"].sensors if s.entity_id.endswith("media_1")
        )
        tz = ZoneInfo(TZ_NAME)
        for day in range(2):
            for hour, minute in ((9, 45), (14, 0)):
                moment = (TERM_MONDAY + timedelta(days=day)).replace(
                    hour=hour, minute=minute, tzinfo=tz
                )
                assert any(
                    r.active and r.start <= moment < r.end for r in sensor.runs
                ), moment
        # Runs and states stay paired for the plan.
        assert not sensor.states or len(sensor.states) == len(sensor.runs)

    def test_a_timer_keeps_the_states_outside_its_slots(self) -> None:
        """Two evening sessions with a paused gap: still paused, not playing.

        Only the idle stretch inside the timer slot turns on.
        """
        day = datetime(2026, 11, 9, tzinfo=UTC)

        def at(hour: int, minute: int = 0) -> datetime:
            return day.replace(hour=hour, minute=minute)

        runs = [
            history.Run(active=False, start=at(0), end=at(19)),
            history.Run(active=True, start=at(19), end=at(20)),
            history.Run(active=True, start=at(20), end=at(20, 5)),
            history.Run(active=True, start=at(20, 5), end=at(21)),
            history.Run(active=False, start=at(21), end=at(23)),
        ]
        states = ["off", "playing", "paused", "playing", "off"]

        new_runs, new_states = history._switched_on(  # noqa: SLF001
            runs, states, [(at(9, 30), at(11))], "playing"
        )

        assert list(
            zip(new_states, [(r.start, r.end) for r in new_runs], strict=True)
        ) == [
            ("off", (at(0), at(9, 30))),
            ("playing", (at(9, 30), at(11))),
            ("off", (at(11), at(19))),
            ("playing", (at(19), at(20))),
            ("paused", (at(20), at(20, 5))),
            ("playing", (at(20, 5), at(21))),
            ("off", (at(21), at(23))),
        ]

    def test_room_trackers_follow_phones_late(self) -> None:
        start = TERM_MONDAY.astimezone(UTC) + timedelta(hours=6)
        changes = simulate.plan(
            get_profile("family"), start=start, hours=24, time_zone=TZ_NAME, seed="ble"
        )
        knob = mock_config.room_knob(FAMILY.person(household.STUDENT))
        reports = [c for c in changes if c.knob == knob]
        assert reports[0].at == start
        states = {c.state for c in reports}
        assert "Loft Room" in states
        assert mock_config.ROOM_AWAY in states  # off to uni
        # No phone at five, so no tracker.
        mia = mock_config.room_knob(FAMILY.person(household.INFANT))
        assert not any(c.knob == mia for c in changes)


class TestSimulation:
    def test_plan_moves_the_presence_switches(self) -> None:
        start = TERM_MONDAY.astimezone(UTC) + timedelta(hours=6)
        changes = simulate.plan(
            get_profile("house"),
            start=start,
            hours=24,
            time_zone=TZ_NAME,
            seed="plan",
        )
        knob = mock_config.person_knob(FAMILY.person(household.SECONDARY))
        moves = [c for c in changes if c.knob == knob]
        assert moves[0].at == start
        notes = [c.note for c in moves if c.note]
        assert any("leaves (school)" in note for note in notes)
        assert any("comes home (school)" in note for note in notes)
        # The household log replaces the per-area arrivals and departures.
        assert not any(c.occupancy is not None for c in changes)

    def test_windows_carry_people_on(self) -> None:
        start = TERM_MONDAY.astimezone(UTC) + timedelta(hours=9, minutes=30)
        changes = list(
            simulate._windows(  # noqa: SLF001
                get_profile("house"),
                start=start,
                hours=48,
                time_zone=TZ_NAME,
                seed="run",
            )
        )
        people = household.timelines(
            FAMILY,
            start=start,
            end=start + timedelta(hours=48),
            time_zone=TZ_NAME,
            seed="run",
        )
        for person in FAMILY.people:
            knob = mock_config.person_knob(person)
            states = [c for c in changes if c.knob == knob]
            # The second window opens by restating the state, which must be
            # where the first window left them.
            seam = start + timedelta(hours=simulate.WINDOW_HOURS)
            restated = next(c for c in states if c.at == seam and c.note is None)
            assert restated.state == (
                "on" if _at(people[person.slug], seam).home else "off"
            )

    def test_the_household_follows_its_own_seed_not_the_windows(self) -> None:
        # The build's backfill, the live simulation and a restore's catch-up
        # draw sensor noise from different seeds but must live the same
        # people: who is away, the rota, the routine.
        start = TERM_MONDAY.astimezone(UTC) + timedelta(hours=9, minutes=30)
        knobs = {
            mock_config.person_knob(person) for person in FAMILY.people if person.slug
        }

        def people_moves(seed: str, household_seed: str | None) -> list:
            changes = simulate.plan(
                get_profile("house"),
                start=start,
                hours=24,
                time_zone=TZ_NAME,
                seed=seed,
                household_seed=household_seed,
            )
            return [(c.at, c.knob, c.state) for c in changes if c.knob in knobs]

        assert people_moves("sensors-a", "lives") == people_moves("sensors-b", "lives")
        assert people_moves("sensors-a", "lives") != people_moves("sensors-a", "other")
        # Left out, the household's seed is the window's: what a build has
        # always done, so existing builds still reproduce.
        assert people_moves("lives", None) == people_moves("lives", "lives")

    def test_endless_run_passes_the_household_seed_to_every_window(self) -> None:
        start = TERM_MONDAY.astimezone(UTC)
        profile = get_profile("house")
        same = list(
            simulate._windows(  # noqa: SLF001
                profile,
                start=start,
                hours=48,
                time_zone=TZ_NAME,
                seed="a",
                household_seed="lives",
            )
        )
        other_sensors = list(
            simulate._windows(  # noqa: SLF001
                profile,
                start=start,
                hours=48,
                time_zone=TZ_NAME,
                seed="b",
                household_seed="lives",
            )
        )
        knobs = {mock_config.person_knob(p) for p in FAMILY.people}
        assert [(c.at, c.state) for c in same if c.knob in knobs] == [
            (c.at, c.state) for c in other_sensors if c.knob in knobs
        ]


def _couple(days: int, seed: str = "test") -> tuple[datetime, datetime, dict]:
    start = TERM_MONDAY.astimezone(UTC)
    end = start + timedelta(days=days)
    people = household.timelines(
        houses.COUPLE, start=start, end=end, time_zone=TZ_NAME, seed=seed
    )
    return start, end, people


class TestCoupleLife:
    """The second household: different people, rooms and layout."""

    def test_everyone_is_somewhere_all_the_time(self) -> None:
        start, end, people = _couple(21)
        for slug, timeline in people.items():
            assert timeline[0].start == start, slug
            assert timeline[-1].end == end, slug
            for before, after in pairwise(timeline):
                assert before.end == after.start, slug

    def test_every_place_is_one_of_its_rooms(self) -> None:
        # The place map turns the plans' kitchen, bathroom and hallway into
        # this house's rooms; nothing is left pointing at the family's.
        rooms = {area.slug for area in get_profile("couple").areas}
        _, _, people = _couple(21)
        pet = household.pet_timeline(
            houses.COUPLE,
            start=TERM_MONDAY.astimezone(UTC),
            end=TERM_MONDAY.astimezone(UTC) + timedelta(days=21),
            time_zone=TZ_NAME,
            seed="test",
        )
        places = {s.place for timeline in [*people.values(), pet] for s in timeline}
        assert places <= rooms | {OUT, household.ELSEWHERE}
        assert {"living_kitchen", "ensuite", "office", "landing"} <= places

    def test_walks_follow_the_house_plan(self) -> None:
        # Room to room only through a door: the en suite through the
        # bedroom, upstairs through the hall and the landing.
        doors = {frozenset(pair) for pair in houses.COUPLE.doors}
        _, _, people = _couple(21)
        moves = jumps = 0
        for timeline in people.values():
            for before, after in pairwise(timeline):
                if before.home and after.home and before.place != after.place:
                    moves += 1
                    jumps += frozenset((before.place, after.place)) not in doors
        # A stay too short to walk out of skips its walk; that's all.
        assert moves > 1000
        assert jumps / moves < 0.01

    def test_after_a_night_shift_she_sleeps_through_the_day(self) -> None:
        _, _, people = _couple(21)
        priya = people["priya"]
        mornings = {
            s.end.astimezone(TZ).date()
            for s in priya
            if s.label == "night shift" and s.end.astimezone(TZ).hour < 12
        }
        assert mornings, "three weeks should include a run of nights"
        for day in mornings:
            noon = datetime.combine(day, datetime.min.time(), TZ) + timedelta(hours=12)
            segment = _at(priya, noon.astimezone(UTC))
            assert (segment.place, segment.asleep) == ("bedroom", True), day

    def test_he_works_upstairs_on_weekdays(self) -> None:
        _, _, people = _couple(7)
        tuesday = TERM_MONDAY + timedelta(days=1)
        assert _at(people["tom"], _local(tuesday, 10.5)).place == "office"

    def test_the_dog_is_out_only_with_tom(self) -> None:
        start, end, people = _couple(14)
        dog = household.pet_timeline(
            houses.COUPLE, start=start, end=end, time_zone=TZ_NAME, seed="test"
        )
        assert "biscuit" not in people
        for stay in dog:
            if stay.place == OUT and stay.label == "walk":
                middle = stay.start + (stay.end - stay.start) / 2
                assert _at(people["tom"], middle).place == OUT

    def test_the_family_house_is_unchanged(self) -> None:
        # A household without a room plan keeps every walk through the
        # hallway, so adding the couple's house changed nothing here.
        assert not FAMILY.doors
        assert not FAMILY.places


def _digest(home: household.Household, seed: int) -> str:
    start = TERM_MONDAY.astimezone(UTC)
    people = household.timelines(
        home, start=start, end=start + timedelta(days=7), time_zone=TZ_NAME, seed=seed
    )
    sha = hashlib.sha256()
    for name in sorted(people):
        sha.update(name.encode())
        for segment in people[name]:
            sha.update(repr(segment).encode())
    return sha.hexdigest()[:16]


class TestStableTimelines:
    """A seed and window give the same household, release after release.

    A/B comparisons build two instances with the same ``--seed`` and
    ``--until`` and rely on this. If a change to the generator moves these
    digests on purpose, say so in its commit: recordings made before it stop
    being comparable with ones made after.
    """

    DIGESTS = {
        ("family", 1234): "9263454d6146ba23",
        ("family", 999): "77956755e672a781",
        ("couple", 1234): "d2a4ccbfbb98f641",
        ("couple", 999): "ada94dad995660e6",
    }

    @pytest.mark.parametrize(("name", "seed"), sorted(DIGESTS))
    def test_a_week_is_the_same_week(self, name: str, seed: int) -> None:
        home = {"family": houses.FAMILY, "couple": houses.COUPLE}[name]
        assert _digest(home, seed) == self.DIGESTS[name, seed]


class TestRoomNames:
    """Entity ids and registry ids come from the slug, never the display name."""

    @pytest.mark.parametrize("profile_name", ["couple", "family"])
    def test_every_area_is_filed_by_its_slug(self, profile_name: str, tmp_path) -> None:
        profile = get_profile(profile_name)
        storage.write_area_registry(tmp_path, profile)
        registry = json.loads(
            (tmp_path / ".storage" / "core.area_registry").read_text(encoding="utf-8")
        )
        assert {a["id"] for a in registry["data"]["areas"]} == {
            area.slug for area in profile.areas
        }
        for area in profile.areas:
            for entities in area_entities(area).values():
                assert all(
                    f"_{area.slug}_" in e or f".{area.slug}_" in e for e in entities
                )

    def test_a_two_word_room_does_not_follow_its_name(self) -> None:
        # "En Suite" is filed as "ensuite": deriving ids from the title
        # (en_suite) points at nothing.
        ensuite = get_profile("couple").area("ensuite")
        assert ensuite.name.lower().replace(" ", "_") != ensuite.slug
        assert all(
            entity.split(".")[1].startswith("ensuite_")
            for entities in area_entities(ensuite).values()
            for entity in entities
        )


class TestClockChanges:
    """The nights the clocks change must not fold anyone's day back on itself."""

    @pytest.mark.parametrize(
        ("night", "label"),
        [(datetime(2025, 3, 30), "forward"), (datetime(2025, 10, 26), "back")],
    )
    def test_no_one_overlaps_themselves(self, night: datetime, label: str) -> None:
        start = night.replace(tzinfo=TZ).astimezone(UTC) - timedelta(hours=6)
        end = start + timedelta(days=2)
        for seed in range(200):
            people = household.timelines(
                FAMILY, start=start, end=end, time_zone=TZ_NAME, seed=str(seed)
            )
            for slug, timeline in people.items():
                for before, after in pairwise(timeline):
                    assert after.start >= before.end, (
                        label,
                        seed,
                        slug,
                        before,
                        after,
                    )

    def test_wall_times_never_run_backwards(self) -> None:
        for night in (date(2025, 3, 30), date(2025, 10, 26), date(2026, 3, 29)):
            moments = [
                wall_time(night, hours / 4, TZ)
                for hours in range(4 * 25)  # every quarter hour, 00:00-24:00
            ]
            assert moments == sorted(moments)

    def test_the_gap_lands_on_the_moment_the_clocks_change(self) -> None:
        night = date(2025, 3, 30)
        changed = datetime(2025, 3, 30, 1, 0, tzinfo=UTC)
        for hour in (1.0, 1.5, 1.92):
            assert wall_time(night, hour, TZ) == changed
        assert wall_time(night, 2.0, TZ) == changed
        assert wall_time(night, 2.5, TZ) == changed + timedelta(minutes=30)


class TestWindowsJoin:
    """The seam between two live windows: state carries over, not resets."""

    START = TERM_MONDAY.astimezone(UTC) + timedelta(hours=9, minutes=30)

    def _two_windows(self):
        profile = get_profile("house")
        first = simulate.plan(
            profile,
            start=self.START,
            hours=24,
            time_zone=TZ_NAME,
            seed="x:0",
            household_seed="x",
        )
        seam = self.START + timedelta(hours=24)
        second = simulate.plan(
            profile,
            start=seam,
            hours=24,
            time_zone=TZ_NAME,
            seed="x:1",
            household_seed="x",
            carry_state=True,
        )
        return profile, first, second, seam

    def test_the_room_air_carries_across_the_seam(self) -> None:
        _, first, second, seam = self._two_windows()
        checked = 0
        for knob in {c.knob for c in second if "temperature" in c.knob}:
            before = [c for c in first if c.knob == knob and c.at <= seam]
            after = [c for c in second if c.knob == knob and c.at >= seam]
            assert before
            assert after
            # A fresh window used to restart a degree below the setpoint:
            # 14.0 to 17.5 in a bedroom. Now it picks up where it was.
            assert abs(float(before[-1].state) - float(after[0].state)) < 1.5, knob
            checked += 1
        assert checked

    def test_a_carried_window_does_not_reset_the_devices(self) -> None:
        _, _, second, seam = self._two_windows()
        restated = {
            c.knob
            for c in second
            if c.at == seam
            and c.knob
            and not any(w in c.knob for w in ("temperature", "humidity", "co2"))
            and "mock_person" not in c.knob
            and "household" not in c.knob
        }
        assert not any(
            "cover" in k or "lock" in k or "media" in k or "appliance" in k
            for k in restated
        ), restated

    def test_a_fresh_first_window_still_sets_every_sensor(self) -> None:
        profile = get_profile("house")
        fresh = simulate.plan(
            profile,
            start=self.START,
            hours=6,
            time_zone=TZ_NAME,
            seed="y",
            household_seed="y",
        )
        at_start = {c.knob for c in fresh if c.at == self.START}
        assert any("cover" in k for k in at_start)
        assert any("temperature" in k for k in at_start)

    def test_bedroom_blinds_start_by_the_rooms_rule(self) -> None:
        # Asked at 03:00, a bedroom's blinds were closed the evening before,
        # not open as the daytime default guessed.
        night = datetime(2026, 6, 10, 3, 0, tzinfo=TZ).astimezone(UTC)
        evening = datetime(2026, 6, 9, 21, 0, tzinfo=TZ).astimezone(UTC)
        people = {
            "a": [
                Segment(
                    evening - timedelta(hours=3),
                    night + timedelta(hours=8),
                    "bedroom",
                    False,
                    "",
                )
            ]
        }
        is_open, _ = blind_moves(
            people,
            "bedroom",
            bedroom=True,
            start=night,
            end=night + timedelta(hours=6),
            tz=TZ,
        )
        assert is_open is False
        midday = datetime(2026, 6, 9, 13, 0, tzinfo=TZ).astimezone(UTC)
        is_open, _ = blind_moves(
            {"a": []},
            "bedroom",
            bedroom=True,
            start=midday,
            end=midday + timedelta(hours=1),
            tz=TZ,
        )
        assert is_open is True
