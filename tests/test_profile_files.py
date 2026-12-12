"""Houses written as YAML files: the format, its errors and how it is found."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import random
import textwrap

import pytest

from harness.house.loader import load_directory, load_text
from harness.house.routine import ProfileError, parse_length, parse_time
from harness.household import day_context
from harness.profiles import PROFILES, get_profile, register_directory

SMALL = """
name: small
description: One person in one room
rooms:
  den:
    purpose: sleeping
    sensors: {motion: 1}
people:
  - id: sam
    name: Sam
    bedroom: den
    routine:
      - wake: "07:00 ±10m"
        bed: "23:00"
"""


def _small(**changes: str) -> str:
    text = SMALL
    for old, new in changes.items():
        assert old in text, old
        text = text.replace(old, new)
    return text


def test_times_read_with_names_offsets_and_jitter() -> None:
    plain = parse_time("07:30", "t")
    assert (plain.base, plain.offset, plain.jitter) == (7.5, 0.0, 0.0)
    jittered = parse_time("19:00 ±8m", "t")
    assert jittered.jitter == pytest.approx(8 / 60)
    named = parse_time("wake + 1h30m - 5m ±2m", "t")
    assert named.base == "wake"
    assert named.offset == pytest.approx(1.5 - 5 / 60)
    assert parse_length("20m", "t").offset == pytest.approx(1 / 3)


@pytest.mark.parametrize("bad", ["Soon!", "25:00 ±5", "7.30", 7.5, "07:30 ±", "99:99"])
def test_a_time_that_cannot_be_read_says_so(bad: object) -> None:
    with pytest.raises(ProfileError, match="t:"):
        parse_time(bad, "t")


def test_a_time_naming_something_never_set_is_refused() -> None:
    with pytest.raises(ProfileError, match="'soon' is not set"):
        load_text(_small(**{'bed: "23:00"': 'bed: "soon"'}))


def test_a_small_profile_loads_and_plans_every_day() -> None:
    profile = load_text(SMALL)
    assert profile.name == "small"
    sam = profile.household.people[0]  # type: ignore[union-attr]
    ctx = day_context(1, date(2026, 3, 2))
    plan = sam.plan(ctx, random.Random(1), 1)  # type: ignore[misc]
    assert 6 < plan.wake < 8
    assert plan.bed == pytest.approx(23.0)


def test_the_same_day_is_planned_the_same_way() -> None:
    sam = load_text(SMALL).household.people[0]  # type: ignore[union-attr]
    ctx = day_context(1, date(2026, 3, 2))
    first = sam.plan(ctx, random.Random("a"), 1)  # type: ignore[misc]
    second = sam.plan(ctx, random.Random("a"), 1)  # type: ignore[misc]
    assert first.wake == second.wake


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {"purpose: sleeping": "purpose: sleeping\n    colour: red"},
            "rooms.den: unknown key 'colour'",
        ),
        ({"motion: 1": "mostion: 1"}, "no kind of sensor 'mostion'"),
        ({"bedroom: den": "bedroom: attic"}, "people[0].bedroom: no room 'attic'"),
        ({'bed: "23:00"': 'bed: "late!"'}, "can't read the time 'late!'"),
        ({'bed: "23:00"': "stays: []"}, "must set wake and bed"),
        ({'- wake: "07:00 ±10m"': '- wek: "07:00"'}, "unknown key 'wek'"),
        ({"name: small": "name: Small House"}, "lower-case"),
        ({"description: One person in one room": ""}, "needs description"),
        (
            {"purpose: sleeping": "purpose: sleeping\n    damp: 48"},
            r"rooms.den.damp: percentage points .* from -40 to 40 \(got 48\)",
        ),
        (
            {"purpose: sleeping": "purpose: sleeping\n    damp: wet"},
            "rooms.den.damp: percentage points",
        ),
    ],
)
def test_mistakes_are_reported_where_they_are(
    changes: dict[str, str], message: str
) -> None:
    with pytest.raises(
        ProfileError, match=message.replace("[", r"\[").replace("]", r"\]")
    ):
        load_text(_small(**changes), "mine.yaml")


def test_a_damp_room_within_range_loads() -> None:
    profile = load_text(
        _small(**{"purpose: sleeping": "purpose: sleeping\n    damp: 35"})
    )
    assert profile.area("den").damp == 35.0


def test_errors_name_the_file() -> None:
    with pytest.raises(ProfileError, match=r"^mine\.yaml: "):
        load_text("name: [", "mine.yaml")


def test_a_routine_that_sets_wake_after_bed_is_refused() -> None:
    with pytest.raises(ProfileError, match="wake must be before bed"):
        load_text(_small(**{'bed: "23:00"': 'bed: "05:00"'}))


def test_a_stay_in_an_unknown_room_is_refused() -> None:
    text = _small(
        **{
            'bed: "23:00"': 'bed: "23:00"\n        stays:\n          - {room: attic, label: x, from: "08:00", for: 5m}'
        }
    )
    with pytest.raises(ProfileError, match="no room 'attic'"):
        load_text(text)


def test_a_week_name_must_exist() -> None:
    text = _small(
        **{'- wake: "07:00 ±10m"': '- when: {week: ghost}\n        wake: "07:00"'}
    )
    with pytest.raises(ProfileError, match="no week draw named 'ghost'"):
        load_text(text)


def test_week_draws_are_shared_between_people() -> None:
    text = textwrap.dedent(
        """
        name: pair
        description: Two who share a week
        rooms: {den: {purpose: sleeping, sensors: {motion: 1}}}
        week: {trip: {pick: mon-fri, count: {2: 1}}}
        people:
          - id: a
            name: A
            bedroom: den
            routine: &r
              - wake: "07:00"
                bed: "23:00"
              - when: {week: trip}
                out: [{label: trip, from: "08:00", until: "17:00"}]
          - id: b
            name: B
            bedroom: den
            routine: *r
        """
    )
    a, b = load_text(text).household.people  # type: ignore[union-attr]
    for n in range(60):
        ctx = day_context(1, date(2026, 3, 2) + timedelta(days=n))
        pa = a.plan(ctx, random.Random(n), 1)  # type: ignore[misc]
        pb = b.plan(ctx, random.Random(n + 1000), 1)  # type: ignore[misc]
        assert bool(pa.outs) == bool(pb.outs)


def test_the_bundled_home_is_offered_by_name() -> None:
    assert "home" in PROFILES
    home = get_profile("home")
    names = {p.name for p in home.household.people}  # type: ignore[union-attr]
    assert names == {"James", "Sarah"}
    assert {p.name for p in home.household.pets} == {"Bug", "Muriel", "Xena"}  # type: ignore[union-attr]


def test_a_folder_of_profiles_loads_by_name(tmp_path: Path) -> None:
    (tmp_path / "small.yaml").write_text(SMALL, encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored", encoding="utf-8")
    assert list(load_directory(tmp_path)) == ["small"]
    assert load_directory(tmp_path / "missing") == {}


def test_two_files_may_not_share_a_name(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(SMALL, encoding="utf-8")
    (tmp_path / "b.yml").write_text(SMALL, encoding="utf-8")
    with pytest.raises(ProfileError, match="already a profile 'small'"):
        load_directory(tmp_path)


def test_a_project_folder_cannot_shadow_a_bundled_profile(tmp_path: Path) -> None:
    (tmp_path / "home.yaml").write_text(
        _small(**{"name: small": "name: home"}), encoding="utf-8"
    )
    with pytest.raises(ProfileError, match="already a profile 'home'"):
        register_directory(tmp_path)


def test_a_part_of_the_harness_needs_no_source() -> None:
    import argparse  # noqa: PLC0415

    from harness import plugins  # noqa: PLC0415
    from harness.cli.running import chosen_integrations  # noqa: PLC0415

    available = plugins.available(Path.cwd())
    args = argparse.Namespace(integrations=["backfill", "devices"])
    chosen = chosen_integrations(args, available)
    assert [plugin.name for plugin, _ in chosen] == ["backfill", "devices"]
