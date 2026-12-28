"""Houses written as YAML files: the format, its errors and how it is found."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import random
import re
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


# -- input the loader has to turn into a located message ----------------------

PETS = """
rooms:
  den:
    purpose: sleeping
    sensors: {motion: 1}
  hall:
    purpose: passageway
    sensors: {motion: 1}
people:
  - id: sam
    name: Sam
    bedroom: den
    routine:
      - wake: "07:00"
        bed: "23:00"
pets:
  - {id: rex, name: Rex, bedroom: den, follows: [sam]}
"""


def _house(
    body: str = "", *, head: str = "name: tiny\ndescription: A tiny house\n"
) -> str:
    return head + body


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        # Raw ValueError / TypeError before.
        ({"purpose: sleeping": "purpose: sleeping\n    damp: wet"}, "rooms.den.damp"),
        (
            {"bedroom: den": "bedroom: den\n    age: forty"},
            r"people\[0\]\.age: a whole number",
        ),
        (
            {"purpose: sleeping": "purpose: sleeping\n    devices: [[motion:x]]"},
            "rooms.den.devices",
        ),
        (
            {"purpose: sleeping": "purpose: sleeping\n    devices: nope"},
            "rooms.den.devices: a list of groups",
        ),
        (
            {
                "purpose: sleeping": "purpose: sleeping\n"
                "    faults: [{sensor: motion, index: lots, kind: stuck}]"
            },
            "faults\\[0\\].index: a whole number",
        ),
        (
            {"purpose: sleeping": "purpose: sleeping\n    adjacent: den"},
            "rooms.den.adjacent: a list of room names",
        ),
        # Loads, then fails in the simulation, before.
        (
            {
                "purpose: sleeping": "purpose: sleeping\n"
                "    faults: [{sensor: motion, index: 3, kind: stuck}]"
            },
            "index: the room has 1 motion sensor",
        ),
        (
            {"purpose: sleeping": "purpose: sleeping\n    adjacent: [den]"},
            "a room isn't next to itself",
        ),
        (
            {"purpose: sleeping": "purpose: sleeping\n    wifi_covers: [attic]"},
            "wifi_covers: no room 'attic'",
        ),
        (
            {"bedroom: den": "bedroom: den\n    weights: {den: 0}"},
            "the weights can't all be zero",
        ),
        # Accepted silently, before.
        ({"den:\n": "Living Room:\n"}, "lower-case letters, digits and _"),
        (
            {"purpose: sleeping": "purpose: sleeping\n    entrance: 'false'"},
            "rooms.den.entrance: true or false",
        ),
        (
            {"bedroom: den": "bedroom: den\n    phone: 'no'"},
            r"people\[0\]\.phone: true or false",
        ),
        (
            {"bedroom: den": "bedroom: den\n    does_laundry: 'false'"},
            r"people\[0\]\.does_laundry: true or false",
        ),
        (
            {'bed: "23:00"': 'bed: "23:00"\n        let: {wake: "07:00"}'},
            "set by their own keys",
        ),
    ],
)
def test_input_the_loader_used_to_drop_or_crash_on(
    changes: dict[str, str], message: str
) -> None:
    with pytest.raises(ProfileError, match=message):
        load_text(_small(**changes), "mine.yaml")


def test_a_key_given_twice_is_refused_naming_the_line() -> None:
    text = _small(**{'bed: "23:00"': 'bed: "23:00"\n        bed: "22:00"'})
    with pytest.raises(ProfileError, match=r"'bed' is given twice \(line \d+\)"):
        load_text(text, "mine.yaml")


def test_a_room_given_twice_is_refused() -> None:
    text = _small(
        **{
            "people:": "  den:\n    purpose: sleeping\n    sensors: {motion: 1}\npeople:"
        }
    )
    with pytest.raises(ProfileError, match="'den' is given twice"):
        load_text(text, "mine.yaml")


WEEK = """
week:
  trip: {pick: [sat, sun], count: {1: 1}}
"""


@pytest.mark.parametrize(
    ("week", "message"),
    [
        ("trip: {pick: [sat, sun], count: {one: 1}}", "how many is a whole number"),
        ("trip: {pick: [sat, sun], count: {1: heavy}}", "a weight of 0 or more"),
        ("trip: {pick: [sat, sun], count: {1: 0}}", "weights can't all be zero"),
        ("trip: {pick: [sat, sun], count: {1: -1}}", "a weight of 0 or more"),
    ],
)
def test_week_counts_are_checked(week: str, message: str) -> None:
    text = _small() + "week:\n  " + week + "\n"
    with pytest.raises(ProfileError, match=message):
        load_text(text, "mine.yaml")


def test_a_week_condition_that_is_not_a_name_is_located() -> None:
    text = _small(
        **{'- wake: "07:00 ±10m"': '- when: {week: 5}\n        wake: "07:00 ±10m"'}
    )
    with pytest.raises(
        ProfileError, match=r"routine\[0\].when.week: the name of a week"
    ):
        load_text(text, "mine.yaml")


def test_a_stay_in_a_list_of_rooms_is_located_not_a_traceback() -> None:
    text = _small(
        **{
            'bed: "23:00"': 'bed: "23:00"\n        stays: [{room: [den], label: x, from: "08:00", for: 1h}]'
        }
    )
    with pytest.raises(ProfileError, match=r"stays\[0\].room: no room"):
        load_text(text, "mine.yaml")


def test_with_pets_is_a_real_boolean() -> None:
    text = _small(
        **{
            'bed: "23:00"': 'bed: "23:00"\n        out: [{label: walk, from: "08:00", until: "09:00", with_pets: "false"}]'
        }
    )
    with pytest.raises(ProfileError, match="with_pets: true or false"):
        load_text(text, "mine.yaml")


@pytest.mark.parametrize(
    ("pets", "message"),
    [
        ("{id: rex, name: Rex, bedroom: den, follows: [rex]}", "can't follow itself"),
        (
            "{id: rex, name: Rex, bedroom: den, follows: [tom]}",
            "a pet listed after it",
        ),
        ("{id: rex, name: Rex, bedroom: den, follows: [nobody]}", "isn't anyone's id"),
    ],
)
def test_a_pet_follows_only_people_and_earlier_pets(pets: str, message: str) -> None:
    text = PETS.replace(
        "  - {id: rex, name: Rex, bedroom: den, follows: [sam]}",
        f"  - {pets}\n  - {{id: tom, name: Tom, bedroom: den, follows: [sam]}}",
    )
    with pytest.raises(ProfileError, match=message):
        load_text(_house(text), "mine.yaml")


def test_a_pet_may_follow_an_earlier_pet() -> None:
    text = PETS + "  - {id: tom, name: Tom, bedroom: den, follows: [rex]}\n"
    profile = load_text(_house(text), "mine.yaml")
    assert [p.slug for p in profile.household.pets] == ["rex", "tom"]  # type: ignore[union-attr]


def test_a_shape_the_checks_missed_still_names_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from harness.house import loader  # noqa: PLC0415

    def explode(_data: object) -> None:
        raise TypeError("something unexpected")

    monkeypatch.setattr(loader, "_profile", explode)
    with pytest.raises(ProfileError, match=r"^mine\.yaml: can't be used \(TypeError"):
        load_text(SMALL, "mine.yaml")


def test_a_profile_file_is_found_whatever_the_case_of_its_extension(tmp_path) -> None:
    (tmp_path / "Mine.YAML").write_text(SMALL, encoding="utf-8")
    assert list(load_directory(tmp_path)) == ["small"]


def test_the_duplicate_id_reported_is_always_the_same_one() -> None:
    people = (
        "  - {id: b, name: B, bedroom: den, routine: [{wake: '07:00', bed: '23:00'}]}\n"
        "  - {id: a, name: A, bedroom: den, routine: [{wake: '07:00', bed: '23:00'}]}\n"
    )
    text = _small() + people + people
    messages = set()
    for _ in range(5):
        with pytest.raises(ProfileError) as stopped:
            load_text(text, "mine.yaml")
        messages.add(str(stopped.value))
    assert messages == {"mine.yaml: the id 'a' is used more than once"}


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        (
            "{sensor: temperature, kind: stuck}",
            "a temperature sensor reads numbers, so only dropouts, offline, silent",
        ),
        ("{sensor: temperature, kind: timer}", "so only dropouts, offline, silent"),
        (
            "{sensor: motion, kind: unavailable_when_off}",
            "is for things with a power switch: appliance, desk, media",
        ),
        ("{sensor: motion, index: 9, kind: stuck}", "the room has 1 motion sensor"),
        ("{sensor: motion, index: 0, kind: stuck}", "a whole number from 1"),
        ("{sensor: motion, index: 1.5, kind: stuck}", "a whole number from 1"),
    ],
)
def test_a_fault_that_would_do_nothing_is_refused(fault: str, message: str) -> None:
    text = _small(
        **{
            "sensors: {motion: 1}": "sensors: {motion: 1, temperature: 1}\n"
            f"    faults: [{fault}]"
        }
    )
    with pytest.raises(ProfileError, match=message):
        load_text(text, "mine.yaml")


def test_faults_that_work_load() -> None:
    text = _small(
        **{
            "sensors: {motion: 1}": "sensors: {motion: 1, temperature: 1}\n"
            "    faults: [{sensor: motion, kind: stuck}, "
            "{sensor: temperature, kind: dropouts}]"
        }
    )
    (area,) = load_text(text, "mine.yaml").areas
    assert [(f.channel, f.kind) for f in area.faults] == [
        ("motion", "stuck"),
        ("temperature", "dropouts"),
    ]


def _rare_branch(name: str) -> str:
    """A routine that fails only in the odd week a rare draw comes up."""
    return (
        _small(
            **{
                'bed: "23:00"': 'bed: "23:00"\n'
                f'      - when: {{week: {name}}}\n        wake: "soon + 1h"'
            }
        )
        + f"week:\n  {name}: {{chance: 0.01}}\n"
    )


def test_a_rare_branch_that_passes_one_seed_is_caught_under_more() -> None:
    # Under seed 0 the draw never comes up in 400 days; under another it does.
    text = _rare_branch("odd")
    load_text(text, "mine.yaml", thorough=False)
    with pytest.raises(ProfileError, match="'soon' is not set"):
        load_text(text, "mine.yaml")


def test_the_bundled_houses_are_only_tried_under_one_seed() -> None:
    from harness.house.bundled import BUNDLED  # noqa: PLC0415

    # They load either way; what matters is that both are accepted.
    assert load_directory(BUNDLED, thorough=False).keys() == (
        load_directory(BUNDLED).keys()
    )


def test_a_name_used_before_it_is_set_says_where() -> None:
    text = _small(
        **{
            'bed: "23:00"': 'bed: "23:00"\n        stays: [{room: den, label: x, from: "soon", for: 1h}]'
        }
    )
    with pytest.raises(
        ProfileError, match=r"routine\[0\]\.stays\[0\]\.from: 'soon' is not set"
    ):
        load_text(text, "mine.yaml")


def test_a_phone_that_drops_off_when_away_needs_a_phone() -> None:
    text = _small(
        **{
            "    name: Sam\n": "    name: Sam\n    phone: false\n"
            "    phone_unavailable_when_away: true\n"
        }
    )
    with pytest.raises(ProfileError, match="they carry no phone"):
        load_text(text, "mine.yaml")


def test_what_a_house_asks_of_an_integration_is_a_mapping() -> None:
    text = SMALL + "integrations: {thing: {a: 1}}\n"
    assert load_text(text).integrations == {"thing": {"a": 1}}
    assert load_text(SMALL).integrations == {}
    empty = (
        "name: empty\ndescription: Nobody\nrooms:\n  hall:\n    purpose: utility\n"
        "    sensors: {motion: 1}\n"
        "    occupancy: {night: 0, morning: 0, day: 0, evening: 0}\n"
    )
    asked = load_text(empty + "integrations: {thing: {a: 1}}\n")
    assert asked.integrations == {"thing": {"a": 1}}
    with pytest.raises(ProfileError, match="integrations.thing"):
        load_text(SMALL + "integrations: {thing: yes}\n")


@pytest.mark.parametrize(
    ("shares", "message"),
    [
        ("[hall.motion_1]", "no sensor 'hall.motion_1'"),
        ("[bath.motion_2]", "no sensor 'bath.motion_2'"),
        ("[bath.motion_0]", "no sensor 'bath.motion_0'"),
        ("[bath.motion_1, bath.motion_01]", "no sensor 'bath.motion_01'"),
        ("[bath.motion]", "no sensor 'bath.motion'"),
        ("[motion_1]", "no sensor 'motion_1'"),
        ("[den.motion_1]", "the room's own already"),
        ("[bath.motion_1, bath.motion_1]", "given twice"),
        ("bath.motion_1", "a list of sensors"),
    ],
)
def test_a_share_that_makes_no_sense_is_refused(shares: str, message: str) -> None:
    text = _small(
        **{
            "    sensors: {motion: 1}\n": "    sensors: {motion: 1}\n"
            f"    shares: {shares}\n"
            "  bath: {purpose: bathroom, sensors: {motion: 1}}\n"
        }
    )
    with pytest.raises(ProfileError, match=re.escape(message)):
        load_text(text)
