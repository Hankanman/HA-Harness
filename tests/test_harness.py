"""Tests for the throwaway-instance harness's core (``harness/``).

Only the deterministic parts are covered here -- profiles, generated YAML,
seeded storage and synthesised history. Starting a real Home Assistant is
what ``scripts/harness verify`` is for; these tests guard the pieces that
decide what that instance will contain, so a broken generator is caught in
CI rather than in a five-minute boot.

The core knows no integration, so nothing here imports Area Occupancy
Detection: its instances are bare houses. What the AOD plugin and tooling
add is tested in ``test_harness_aod.py``.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from http.client import HTTPMessage
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
from unittest.mock import Mock
import urllib.error

import pytest
import yaml

from harness import (
    backfill,
    cli as harness_cli,
    history,
    instance as instance_module,
    mock_config,
    plugins,
    score,
    simulate,
    snapshots,
    sources,
    storage,
)
from harness.client import ApiError
from harness.instance import build as instance_build
from harness.plugins import (
    LocalIntegration,
    PluginError,
    devices,
    household as household_plugin,
)
from harness.profiles import (
    CHANNELS,
    FAULT_SILENT,
    PROFILES,
    AreaSpec,
    OccupancySpec,
    Profile,
    area_entities,
    get_profile,
)
from homeassistant.components.http import config as ha_http_config

FIXED_END = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)


def bare(
    path: Path, *, port: int = 8123, **overrides: object
) -> instance_module.Instance:
    """Build a bare house (no integration) with no history."""
    arguments: dict = {
        "profile_name": "minimal",
        "days": 0,
        "seed": 1,
        "time_zone": "UTC",
        "port": port,
        "frontend": False,
    } | overrides
    return instance_module.Instance.create(path, **arguments)


def parser() -> argparse.ArgumentParser:
    """The command line with no plugins, so nothing integration-specific."""
    return harness_cli.build_parser({})


@pytest.fixture
def profile() -> Profile:
    """A two-area profile small enough to generate quickly."""
    return Profile(
        name="test",
        description="test profile",
        areas=(
            AreaSpec(
                slug="living_room",
                name="Living Room",
                purpose="social",
                channels={"motion": 2, "media": 1, "temperature": 1},
                occupancy=OccupancySpec(hourly=(0.4,) * 24, mean_visit_minutes=45.0),
                adjacent=("kitchen", "not_in_profile"),
            ),
            AreaSpec(
                slug="kitchen",
                name="Kitchen",
                purpose="food_prep",
                channels={"motion": 1},
                occupancy=OccupancySpec(hourly=(0.1,) * 24, mean_visit_minutes=15.0),
                adjacent=("living_room",),
            ),
        ),
    )


class TestProfiles:
    def test_shipped_profiles_are_self_consistent(self) -> None:
        for name, shipped in PROFILES.items():
            assert shipped.name == name
            assert shipped.areas, f"{name} has no areas"
            slugs = [area.slug for area in shipped.areas]
            assert len(slugs) == len(set(slugs))
            for area in shipped.areas:
                assert set(area.channels) <= set(CHANNELS)

    def test_unknown_profile_names_the_alternatives(self) -> None:
        with pytest.raises(SystemExit, match="house"):
            get_profile("nope")

    def test_occupancy_needs_a_full_day(self) -> None:
        with pytest.raises(ValueError, match="24 values"):
            OccupancySpec(hourly=(0.5,) * 23)

    def test_weekend_scaling_clamps(self) -> None:
        spec = OccupancySpec(hourly=(0.8,) * 24, weekend_scale=2.0)
        assert spec.fraction_at(12, weekday=0) == 0.8
        assert spec.fraction_at(12, weekday=5) == 1.0

    def test_entity_ids_follow_the_channel_domain(self, profile: Profile) -> None:
        entities = area_entities(profile.area("living_room"))
        assert entities["motion"] == [
            "binary_sensor.living_room_motion_1",
            "binary_sensor.living_room_motion_2",
        ]
        assert entities["media"] == ["media_player.living_room_media_1"]
        assert entities["temperature"] == ["sensor.living_room_temperature_1"]


class TestMockConfig:
    def test_every_configured_sensor_has_a_backing_entity(
        self, profile: Profile
    ) -> None:
        # Nothing an area points at may be missing, or the instance loads
        # with dead sensors: every one is a mock device's entity.
        spec = mock_config.device_spec(profile)
        defined = {entity["entity_id"] for entity in spec["entities"]}
        for entity in spec["entities"]:
            assert entity["device"] in spec["devices"]

        for area in profile.areas:
            for entities in area_entities(area).values():
                for entity_id in entities:
                    assert entity_id in defined

    def test_knobs_exist_for_every_mock_entity(self, profile: Profile) -> None:
        document = yaml.safe_load(
            mock_config.render(
                profile, time_zone="Europe/London", frontend=True, port=8123
            )
        )
        helpers = (
            {f"input_boolean.{key}" for key in document.get("input_boolean", {})}
            | {f"input_select.{key}" for key in document.get("input_select", {})}
            | {f"input_number.{key}" for key in document.get("input_number", {})}
            | {f"input_button.{key}" for key in document.get("input_button", {})}
        )
        knobs = {
            entity["knob"] for entity in mock_config.device_spec(profile)["entities"]
        }
        # Every entity's helper exists, and every helper drives something.
        # The live simulation's pause switch drives no sensor: the simulator
        # reads it over the API.
        assert knobs <= helpers
        assert simulate.PAUSE_SWITCH in helpers
        assert helpers - knobs == {simulate.PAUSE_SWITCH}

    def test_no_http_block_is_rendered(self, profile: Profile) -> None:
        document = yaml.safe_load(
            mock_config.render(profile, time_zone="UTC", frontend=False, port=9999)
        )
        # Since 2026.9 an http: block is migrated into the HTTP config store
        # as an unconfirmed trial that reverts after five minutes, restarting
        # Home Assistant to do it. The port is seeded as the confirmed config
        # instead, so the YAML must not mention it.
        assert "http" not in document
        # Without the frontend the API pieces have to be asked for explicitly.
        assert "onboarding" in document
        assert "frontend" not in document

    def test_recorder_is_always_configured(self, profile: Profile) -> None:
        # The analysis pipeline's first step goes through the recorder and
        # raises without it, so an instance without one is not usable.
        document = yaml.safe_load(
            mock_config.render(profile, time_zone="UTC", frontend=True, port=8123)
        )
        assert "recorder" in document


class TestHttpConfig:
    def test_port_is_seeded_as_the_confirmed_config(self, tmp_path) -> None:
        storage.write_http_config(tmp_path, 54321)
        document = json.loads(
            (tmp_path / ".storage" / "http").read_text(encoding="utf-8")
        )

        assert document["data"]["stable"]["server_port"] == 54321
        # The login is fixed, so nothing off this machine may reach it.
        assert document["data"]["stable"]["server_host"] == ["127.0.0.1"]
        # A pending config is a five-minute trial that reverts; there must not
        # be one, and the YAML migration must look done so a stray http:
        # block cannot stage one either.
        assert document["data"]["pending"] is None
        assert document["data"]["yaml_migration_done"] is True

    def test_store_carries_the_cores_version_stamps(self, tmp_path) -> None:
        storage.write_http_config(tmp_path, 8123)
        document = json.loads(
            (tmp_path / ".storage" / "http").read_text(encoding="utf-8")
        )
        assert document["version"] == ha_http_config.STORAGE_VERSION
        assert document["minor_version"] == ha_http_config.STORAGE_MINOR_VERSION
        assert document["key"] == ha_http_config.STORAGE_KEY


class TestStorage:
    def test_entries_round_trip_by_domain(self, tmp_path, profile: Profile) -> None:
        entry = storage.config_entry(
            "example",
            title="Example",
            data={"key": 1},
            subentries=[
                storage.subentry("area", title="Kitchen", data={}, unique_id="k")
            ],
            version=3,
            minor_version=2,
        )
        storage.write_config_entries(tmp_path, [storage.devices_entry(profile), entry])

        (read,) = storage.read_config_entries(tmp_path, "example")
        assert read["entry_id"] == entry["entry_id"]
        assert (read["version"], read["minor_version"]) == (3, 2)
        assert read["subentries"][0]["unique_id"] == "k"
        assert storage.read_config_entries(tmp_path, "nothing") == []
        devices = storage.read_config_entries(tmp_path, mock_config.DEVICES_DOMAIN)
        assert len(devices) == 1

    def test_reading_without_a_store_finds_nothing(self, tmp_path) -> None:
        assert storage.read_config_entries(tmp_path, "example") == []

    def test_entry_ids_are_fresh(self) -> None:
        assert storage.new_id() != storage.new_id()

    def test_area_registry_names_every_area(self, tmp_path, profile: Profile) -> None:
        storage.write_area_registry(tmp_path, profile)
        document = json.loads(
            (tmp_path / ".storage" / "core.area_registry").read_text(encoding="utf-8")
        )
        areas = {area["id"]: area["name"] for area in document["data"]["areas"]}
        assert areas == {"living_room": "Living Room", "kitchen": "Kitchen"}


class TestHistory:
    @pytest.fixture
    def generated(self, profile: Profile) -> dict[str, history.AreaHistory]:
        return history.generate(
            profile, days=2, time_zone="UTC", seed=99, end=FIXED_END
        )

    def test_generation_is_reproducible(self, profile: Profile) -> None:
        first = history.generate(
            profile, days=1, time_zone="UTC", seed=5, end=FIXED_END
        )
        second = history.generate(
            profile, days=1, time_zone="UTC", seed=5, end=FIXED_END
        )
        assert [run.start for run in first["kitchen"].occupied] == [
            run.start for run in second["kitchen"].occupied
        ]

    def test_occupancy_tracks_the_routine(
        self, generated: dict[str, history.AreaHistory]
    ) -> None:
        # The chain is solved so its stationary occupancy matches the
        # routine; over two days it should land near it.
        assert generated["living_room"].global_prior == pytest.approx(0.4, abs=0.15)
        assert generated["kitchen"].global_prior == pytest.approx(0.1, abs=0.1)

    def test_runs_cover_the_window_without_gaps(
        self, generated: dict[str, history.AreaHistory]
    ) -> None:
        area = generated["living_room"]
        sensor = next(
            item for item in area.sensors if item.entity_id.endswith("motion_1")
        )
        assert sensor.runs[0].start == area.start
        assert sensor.runs[-1].end == area.end
        for earlier, later in zip(sensor.runs, sensor.runs[1:], strict=False):
            assert earlier.end == later.start
            assert earlier.active is not later.active

    def test_numeric_channels_produce_samples_not_runs(
        self, generated: dict[str, history.AreaHistory]
    ) -> None:
        sensor = next(
            item
            for item in generated["living_room"].sensors
            if item.channel == "temperature"
        )
        assert not sensor.runs
        assert sensor.samples
        values = [value for _, value in sensor.samples]
        assert min(values) > 15.0
        assert max(values) < 27.0

    def test_measured_correlation_is_reported(
        self, generated: dict[str, history.AreaHistory]
    ) -> None:
        sensor = next(
            item
            for item in generated["living_room"].sensors
            if item.channel == "motion"
        )
        # Measured, not declared: a sensor with a dwell time cannot track
        # occupancy exactly, and the measurement is what gets seeded.
        assert 0.0 < sensor.observed_prob_given_true <= 1.0
        assert 0.0 <= sensor.observed_prob_given_false < sensor.observed_prob_given_true

    def test_until_pins_the_window(self, profile: Profile) -> None:
        """Two generations ending at the same moment are the same: an A/B."""
        first = history.generate(
            profile, days=1, time_zone="UTC", seed=7, end=FIXED_END
        )
        second = history.generate(
            profile, days=1, time_zone="UTC", seed=7, end=FIXED_END
        )
        assert first["kitchen"].end == FIXED_END
        assert [s.runs for s in first["kitchen"].sensors] == [
            s.runs for s in second["kitchen"].sensors
        ]


class TestWifiSamples:
    def test_a_room_occupied_from_the_start_opens_on_one_sample(self) -> None:
        # The direct seed stores one value per entity and moment, so an
        # occupied start must not emit 0.0 and 1.0 together.
        start = FIXED_END - timedelta(hours=2)
        end = FIXED_END
        stub = Mock()
        stub.residents = None
        stub.start, stub.end = start, end
        stub.occupied = [
            history.Run(True, start, start + timedelta(minutes=30)),
            history.Run(True, start + timedelta(hours=1), end),
        ]

        samples = history._wifi_samples(stub)  # noqa: SLF001

        assert samples == [
            (start, 1.0),
            (start + timedelta(minutes=30), 0.0),
            (start + timedelta(hours=1), 1.0),
        ]


class TestFaults:
    """The showcase profile's misbehaving sensors (for the Occupancy page)."""

    def test_offline_sensor_has_an_availability_switch(self) -> None:
        showcase = get_profile("showcase")
        rendered = yaml.safe_load(
            mock_config.render(showcase, time_zone="UTC", frontend=False, port=8123)
        )
        bedroom = showcase.area("bedroom")
        online = mock_config.online_knob(bedroom, "window", 1)
        assert rendered["input_boolean"][online]["initial"] == "off"
        window = next(
            entity
            for entity in mock_config.device_spec(showcase)["entities"]
            if entity["unique_id"] == "bedroom_window_1"
        )
        assert window["online"] == f"input_boolean.{online}"

    def test_silent_sensor_is_idle_from_the_start(self) -> None:
        showcase = get_profile("showcase")
        generated = history.generate(
            showcase, days=2, time_zone="UTC", seed=3, end=FIXED_END
        )
        door = next(
            s
            for s in generated["hallway"].sensors
            if s.entity_id == "binary_sensor.hallway_door_2"
        )
        assert [run.active for run in door.runs] == [False]
        assert door.runs[0].start == generated["hallway"].start
        assert door.fault == FAULT_SILENT

    def test_faults_leave_the_other_sensors_unchanged(self) -> None:
        house = history.generate(
            get_profile("house"), days=1, time_zone="UTC", seed=3, end=FIXED_END
        )
        showcase = history.generate(
            get_profile("showcase"), days=1, time_zone="UTC", seed=3, end=FIXED_END
        )
        for slug, area in house.items():
            for before, after in zip(area.sensors, showcase[slug].sensors, strict=True):
                if after.fault is None:
                    assert before.runs == after.runs
                    assert before.samples == after.samples


class TestBackfill:
    def test_recorder_keeps_a_week_past_the_backfill(self, profile: Profile) -> None:
        config = mock_config.build(
            profile, time_zone="UTC", frontend=False, port=1, history_days=60
        )
        assert config["recorder"]["purge_keep_days"] == 67
        short = mock_config.build(profile, time_zone="UTC", frontend=False, port=1)
        assert short["recorder"]["purge_keep_days"] == 30

    def test_recorder_keeps_a_history_that_ends_in_the_past(
        self, profile: Profile
    ) -> None:
        # Home Assistant counts from the real date, so a build whose history
        # ended N days ago has to be kept N days longer. These used to lose
        # 13 of 50 days, and everything for an --until older than 30 days.
        def keep(days: int, ago: int | None) -> int:
            until = None if ago is None else datetime.now(UTC) - timedelta(days=ago)
            config = mock_config.build(
                profile,
                time_zone="UTC",
                frontend=False,
                port=1,
                history_days=days,
                history_until=until,
            )
            return config["recorder"]["purge_keep_days"]

        assert keep(30, 20) >= 30 + 20 + 7 - 1
        assert keep(30, 20) <= 30 + 20 + 7 + 1
        assert keep(14, 90) >= 14 + 90 + 7 - 1
        # Nothing to add for a history that ends now or ahead of it.
        assert keep(60, None) == 67
        assert keep(14, -3) == 30

    def test_next_stop_skips_fast_housekeeping_intervals(self) -> None:
        # Stand-ins named like Home Assistant's interval tracker and the
        # asyncio pieces next_stop reads.
        class _TrackTimeInterval:
            def __init__(self, seconds: float) -> None:
                self.seconds = seconds

            def listener(self) -> None:
                """The bound method a timer handle calls."""

        class Handle:
            def __init__(self, when: float, callback: object) -> None:
                self._when = when
                self._callback = callback

            def when(self) -> float:
                return self._when

            def cancelled(self) -> bool:
                return False

        class Loop:
            def __init__(self, handles: list[Handle]) -> None:
                self._scheduled = handles

            def time(self) -> float:
                return 100.0

        commit = Handle(101.0, _TrackTimeInterval(1).listener)
        loop = Loop(
            [
                commit,
                Handle(110.0, lambda: None),
                Handle(105.0, _TrackTimeInterval(3600).listener),
            ]
        )
        # The 1 s commit is passed over; the next stop is the hourly interval.
        assert backfill.next_stop(loop) == pytest.approx(5.0)  # type: ignore[arg-type]
        assert backfill.next_stop(Loop([commit])) is None  # type: ignore[arg-type]

    async def test_a_drain_keeps_simulated_time_still(self, monkeypatch) -> None:
        """A recorder taking 0.3 real seconds moves the replay clock by none."""
        import asyncio  # noqa: PLC0415
        import time  # noqa: PLC0415

        import freezegun  # noqa: PLC0415

        from homeassistant.components import recorder  # noqa: PLC0415
        from homeassistant.util import dt as dt_util  # noqa: PLC0415

        class SlowRecorder:
            async def async_block_till_done(self) -> None:
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, time.sleep, 0.3)

        monkeypatch.setattr(recorder, "get_instance", lambda _hass: SlowRecorder())
        with freezegun.freeze_time("2026-12-01 12:00:00", tick=True) as frozen:
            before = dt_util.utcnow()
            await backfill._drain_recorder(None, frozen)  # noqa: SLF001
            moved = dt_util.utcnow() - before
        assert moved < timedelta(seconds=0.1)

    async def test_a_stuck_recorder_ends_the_drain(self, monkeypatch) -> None:
        """A recorder that never answers fails the backfill instead of hanging."""
        import asyncio  # noqa: PLC0415

        import freezegun  # noqa: PLC0415

        from homeassistant.components import recorder  # noqa: PLC0415

        class StuckRecorder:
            async def async_block_till_done(self) -> None:
                await asyncio.Event().wait()

        monkeypatch.setattr(recorder, "get_instance", lambda _hass: StuckRecorder())
        monkeypatch.setattr(backfill, "DRAIN_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(backfill, "_DRAIN_POLL_SECONDS", 0.05)
        with (
            freezegun.freeze_time("2026-12-01 12:00:00", tick=True) as frozen,
            pytest.raises(RuntimeError, match="did not catch up"),
        ):
            await backfill._drain_recorder(None, frozen)  # noqa: SLF001

    def test_a_failed_backfill_keeps_its_traceback(self, tmp_path) -> None:
        # Not an instance: the process fails before Home Assistant's own
        # logging starts, which is the traceback that used to be lost.
        with pytest.raises(RuntimeError) as raised:
            backfill.run(tmp_path, days=1, seed="x")
        assert "InstanceError" in str(raised.value)
        assert "InstanceError" in (tmp_path / "backfill.log").read_text()

    def test_a_killed_backfill_leaves_the_configuration_as_it_was(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = tmp_path / "configuration.yaml"
        config.write_text("recorder:\n  commit_interval: 1\n")

        class Killed:
            """A child that swapped in the backfill's config, then died."""

            def __init__(self, *_args: object, **_kwargs: object) -> None:
                config.write_text("recorder:\n  commit_interval: 30\n")

            def wait(self, timeout: float | None = None) -> int:
                return -9

        monkeypatch.setattr(backfill.subprocess, "Popen", Killed)
        with pytest.raises(RuntimeError, match="exit -9"):
            backfill.run(tmp_path, days=1, seed="x")
        assert config.read_text() == "recorder:\n  commit_interval: 1\n"

    @pytest.mark.parametrize(
        ("waits", "calls"),
        [
            # Shut down within the grace period: left alone.
            ([0], []),
            # Overran it: terminated.
            ([subprocess.TimeoutExpired("x", 1), 0], ["terminate"]),
            # Ctrl-C again: terminated at once.
            ([KeyboardInterrupt(), 0], ["terminate"]),
            # Ctrl-C while waiting on terminate: killed, and reaped.
            (
                [subprocess.TimeoutExpired("x", 1), KeyboardInterrupt(), 0],
                ["terminate", "kill"],
            ),
            # Ignored terminate too: killed.
            (
                [
                    subprocess.TimeoutExpired("x", 1),
                    subprocess.TimeoutExpired("x", 1),
                    0,
                ],
                ["terminate", "kill"],
            ),
        ],
    )
    def test_an_interrupted_backfill_gets_time_to_stop(
        self, waits: list[object], calls: list[str]
    ) -> None:
        made: list[str] = []
        outcomes = iter(waits)

        class Child:
            def wait(self, timeout: float | None = None) -> int:
                outcome = next(outcomes)
                if isinstance(outcome, BaseException):
                    raise outcome
                return int(outcome)  # type: ignore[call-overload]

            def terminate(self) -> None:
                made.append("terminate")

            def kill(self) -> None:
                made.append("kill")

        backfill._stop_child(Child())  # type: ignore[arg-type]  # noqa: SLF001
        assert made == calls

    def test_new_backfills_after_the_instance_is_written(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple[Path, float, str]] = []

        def fake_run(
            path: Path, *, days: float, seed: str, until: datetime | None = None
        ) -> None:
            # The instance must be complete on disk when the backfill boots it.
            assert json.loads((path / instance_module.MARKER).read_text())[
                "seeding"
            ] == ("backfill")
            calls.append((path, days, seed))

        monkeypatch.setattr(backfill, "run", fake_run)
        path = tmp_path / "inst"
        created = bare(path, port=1234, days=3, seed=9, backfill=True)
        assert calls == [(path, 3, "9")]
        assert created.meta["rows"] == {}

    def test_seed_db_needs_an_integration_that_can_take_it(self, tmp_path) -> None:
        with pytest.raises(instance_module.InstanceError, match="--seed-db"):
            bare(tmp_path / "inst", days=1)


class TestSnapshots:
    LIVED = datetime(2026, 11, 30, 9, 15, tzinfo=UTC)

    @pytest.fixture
    def built(self, tmp_path) -> instance_module.Instance:
        """A built (never started) instance with a little recorder history."""
        made = bare(tmp_path / "instances" / "house")
        db = made.path / snapshots.RECORDER_DB
        with sqlite3.connect(db) as connection:
            connection.execute("CREATE TABLE states (last_updated_ts FLOAT)")
            connection.executemany(
                "INSERT INTO states VALUES (?)",
                [(self.LIVED.timestamp() - 600,), (self.LIVED.timestamp(),)],
            )
        (made.path / "home-assistant.log").write_text("noise")
        (made.path / "backfill.log").write_text("noise")
        return made

    def test_lived_until_is_the_recorders_latest_state(
        self, built: instance_module.Instance
    ) -> None:
        assert snapshots.lived_until(built.path) == self.LIVED
        assert snapshots.lived_until(built.path / "nowhere") is None

    def test_a_snapshot_keeps_the_history_not_the_logs_or_the_code_link(
        self, built: instance_module.Instance, tmp_path
    ) -> None:
        saved = snapshots.create(built, "month", directory=tmp_path / "snaps")

        assert saved.path == tmp_path / "snaps" / "month.tar.zst"
        assert saved.lived_until == self.LIVED
        assert saved.manifest["profile"] == "minimal"
        with tarfile.open(saved.path, "r:zst") as archive:
            names = archive.getnames()
        assert names[0] == snapshots.MANIFEST
        assert snapshots.RECORDER_DB in names
        assert instance_module.MARKER in names
        assert not any(n.endswith(".log") for n in names)
        assert not any(n.startswith("custom_components") for n in names)
        # Listed and found again by path.
        assert [s.label for s in snapshots.all_snapshots(tmp_path / "snaps")] == [
            "month"
        ]
        assert snapshots.find(str(saved.path)).label == "month"

    def test_a_running_instance_is_not_snapshotted(
        self,
        built: instance_module.Instance,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(instance_module.Instance, "is_running", lambda _self: True)
        with pytest.raises(snapshots.SnapshotError, match="running"):
            snapshots.create(built, "x", directory=tmp_path / "snaps")

    def test_a_failed_reinstall_leaves_the_old_instance_in_place(
        self,
        built: instance_module.Instance,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        saved = snapshots.create(built, "month", directory=tmp_path / "snaps")
        target = bare(tmp_path / "instances" / "copy", seed=77)

        def offline(_self: instance_module.Instance) -> None:
            raise instance_module.InstanceError("can't download the release")

        monkeypatch.setattr(instance_module.Instance, "install_code", offline)
        with pytest.raises(instance_module.InstanceError, match="download"):
            snapshots.unpack(saved, target.path, force=True)

        # The old instance, not a half-restored one with no code.
        assert instance_module.Instance.load(target.path).meta["seed"] == 77
        assert sorted(p.name for p in target.path.parent.iterdir()) == ["copy", "house"]

    def test_a_failed_reinstall_into_a_new_place_leaves_nothing(
        self,
        built: instance_module.Instance,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        saved = snapshots.create(built, "month", directory=tmp_path / "snaps")
        target = tmp_path / "instances" / "fresh"

        def offline(_self: instance_module.Instance) -> None:
            raise instance_module.InstanceError("can't download the release")

        monkeypatch.setattr(instance_module.Instance, "install_code", offline)
        with pytest.raises(instance_module.InstanceError):
            snapshots.unpack(saved, target)
        assert not target.exists()
        assert not target.with_name(".fresh.restoring").exists()

    def _restore(self, saved, target, monkeypatch, *extra: str) -> int:
        args = parser().parse_args(
            ["restore", str(saved.path), "--dir", str(target), "--no-start", *extra]
        )
        monkeypatch.setattr(harness_cli.commands, "_port_free", lambda _port: True)
        return harness_cli.commands.cmd_restore(args)

    def test_a_snapshot_of_plain_home_assistant_is_not_caught_up(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        made = bare(tmp_path / "instances" / "plain", profile_name=None)
        db = made.path / snapshots.RECORDER_DB
        with sqlite3.connect(db) as connection:
            connection.execute("CREATE TABLE states (last_updated_ts FLOAT)")
            connection.execute(
                "INSERT INTO states VALUES (?)",
                ((datetime.now(UTC) - timedelta(hours=3)).timestamp(),),
            )
        saved = snapshots.create(made, "plain", directory=tmp_path / "snaps")
        assert saved.lived_until is not None
        ran: list[object] = []
        monkeypatch.setattr(backfill, "run", lambda *a, **k: ran.append(a))

        code = self._restore(saved, tmp_path / "instances" / "again", monkeypatch)

        assert code == 0
        assert ran == [], "there is no house to live the gap with"

    def test_a_failed_catch_up_is_one_line_not_a_traceback(
        self, built: instance_module.Instance, tmp_path, monkeypatch, capsys
    ) -> None:
        saved = snapshots.create(built, "month", directory=tmp_path / "snaps")

        def fails(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("backfill failed (exit 1): boom")

        monkeypatch.setattr(backfill, "run", fails)

        code = self._restore(saved, tmp_path / "instances" / "again", monkeypatch)

        err = capsys.readouterr().err
        assert code == 1
        assert "catching up failed" in err
        assert "boom" in err
        assert "Traceback" not in err
        assert (tmp_path / "instances" / "again").is_dir(), "it is restored"

    def test_restoring_links_the_devices_again(
        self, built: instance_module.Instance, tmp_path
    ) -> None:
        saved = snapshots.create(built, "month", directory=tmp_path / "snaps")
        target = tmp_path / "instances" / "copy"

        restored = snapshots.unpack(saved, target)

        assert (target / snapshots.RECORDER_DB).is_file()
        code = target / "custom_components"
        assert (code / mock_config.DEVICES_DOMAIN).resolve() == (
            devices.DEVICES_INTEGRATION
        )
        assert restored.meta["restored_from"] == "month"
        assert restored.meta["pid"] is None
        assert snapshots.lived_until(target) == self.LIVED
        # An existing instance is only replaced when asked.
        with pytest.raises(snapshots.SnapshotError, match="already exists"):
            snapshots.unpack(saved, target)
        snapshots.unpack(saved, target, force=True)

    def test_an_unknown_snapshot_says_where_it_looked(self) -> None:
        with pytest.raises(snapshots.SnapshotError, match="no snapshot"):
            snapshots.find("never-made")

    def test_force_never_deletes_what_the_harness_did_not_build(
        self, built: instance_module.Instance, tmp_path
    ) -> None:
        saved = snapshots.create(built, "month", directory=tmp_path / "snaps")
        precious = tmp_path / "precious"
        precious.mkdir()
        (precious / "thesis.tex").write_text("years of work")

        with pytest.raises(snapshots.SnapshotError, match="refusing to replace"):
            snapshots.unpack(saved, precious, force=True)
        assert (precious / "thesis.tex").read_text() == "years of work"

    def test_a_damaged_archive_leaves_the_existing_instance(
        self, built: instance_module.Instance, tmp_path
    ) -> None:
        # A readable manifest, but no instance inside.
        broken = tmp_path / "broken.tar.zst"
        with tarfile.open(broken, "w:zst") as archive:
            body = json.dumps({"label": "broken"}).encode()
            info = tarfile.TarInfo(snapshots.MANIFEST)
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))

        with pytest.raises(snapshots.SnapshotError, match="holds no harness instance"):
            snapshots.unpack(snapshots.read(broken), built.path, force=True)
        # The existing history is untouched, and nothing is left half-unpacked.
        assert snapshots.lived_until(built.path) == self.LIVED
        assert not (built.path.with_name(f".{built.path.name}.restoring")).exists()

    def test_a_manifest_that_is_not_json_is_a_snapshot_error(self, tmp_path) -> None:
        bad = tmp_path / "bad.tar.zst"
        with tarfile.open(bad, "w:zst") as archive:
            info = tarfile.TarInfo(snapshots.MANIFEST)
            info.size = 5
            archive.addfile(info, io.BytesIO(b"{oops"))
        with pytest.raises(snapshots.SnapshotError, match="can't read"):
            snapshots.read(bad)

    def test_a_failed_snapshot_still_restarts_a_running_instance(
        self,
        built: instance_module.Instance,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        started: list[Path] = []
        monkeypatch.setattr(instance_module.Instance, "is_running", lambda _self: True)
        monkeypatch.setattr(instance_module.Instance, "stop", lambda _self: None)
        monkeypatch.setattr(
            harness_cli.commands,
            "start",
            lambda inst, **_kwargs: started.append(inst.path) or 0,
        )

        def full_disk(*_args: object, **_kwargs: object) -> None:
            raise OSError("No space left on device")

        monkeypatch.setattr(snapshots, "create", full_disk)
        args = parser().parse_args(["snapshot", "--dir", str(built.path)])
        with pytest.raises(OSError, match="No space"):
            harness_cli.cmd_snapshot(args)
        assert started == [built.path]

    def test_a_snapshot_without_history_still_lists_its_label(
        self,
        built: instance_module.Instance,
        tmp_path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        (built.path / snapshots.RECORDER_DB).unlink()
        snapshots.create(built, "empty", directory=tmp_path / "snaps")
        monkeypatch.setattr(snapshots, "SNAPSHOT_DIR", tmp_path / "snaps")

        harness_cli.cmd_snapshots(Mock())

        line = capsys.readouterr().out
        assert "empty" in line
        assert "minimal" in line
        assert "no recorder history" in line


class TestBackfillWindow:
    @pytest.mark.parametrize(
        "text", ["2026-11-29T09:00:00", "yesterday", "2026-13-01T00:00:00+00:00"]
    )
    def test_times_need_an_offset(self, text: str) -> None:
        with pytest.raises(argparse.ArgumentTypeError):
            backfill.aware_time(text)

    def test_an_offset_time_is_kept(self) -> None:
        assert backfill.aware_time("2026-11-29T09:00:00+01:00").utcoffset() == (
            timedelta(hours=1)
        )

    async def test_a_reversed_window_fails_before_home_assistant_starts(
        self, tmp_path
    ) -> None:
        built = bare(tmp_path / "inst", port=8124)
        with pytest.raises(ValueError, match="nothing to backfill"):
            await backfill.replay(
                built.path,
                days=0,
                seed="x",
                since=FIXED_END,
                until=FIXED_END - timedelta(hours=1),
            )


class TestSimulateSpeed:
    @pytest.mark.parametrize("text", ["0", "-2", "inf", "nan", "fast"])
    def test_rejects_what_cannot_pace_a_replay(self, text: str) -> None:
        with pytest.raises(SystemExit):
            parser().parse_args(["simulate", "--name", "x", "--speed", text])

    def test_accepts_positive_speeds(self) -> None:
        args = parser().parse_args(["simulate", "--name", "x", "--speed", "0.5"])
        assert args.speed == 0.5


class FakeClient:
    def __init__(self, paused: bool | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        # None: no pause switch at all (an older instance).
        self.paused = paused

    def set_state(self, entity_id: str, state: str) -> None:
        self.calls.append((entity_id, state))

    def state(self, entity_id: str) -> dict[str, str] | None:
        if entity_id != simulate.PAUSE_SWITCH or self.paused is None:
            return None
        return {"state": "on" if self.paused else "off"}


class FakeClock:
    """A monotonic clock that sleeping moves on."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class TestSimulate:
    def test_plan_drives_every_healthy_sensor_in_order(self) -> None:
        showcase = get_profile("showcase")
        start = FIXED_END
        changes = simulate.plan(
            showcase, start=start, hours=2, time_zone="UTC", seed="s"
        )
        assert [c.at for c in changes] == sorted(c.at for c in changes)
        knobs = {c.knob for c in changes if c.knob}
        bedroom = showcase.area("bedroom")
        hallway = showcase.area("hallway")
        # Faulty sensors are left alone; everything else gets a state at the start.
        assert mock_config.knob_entity(bedroom, "window", 1) not in knobs
        assert mock_config.knob_entity(hallway, "door", 2) not in knobs
        assert mock_config.knob_entity(hallway, "door", 1) in knobs
        first = {c.knob for c in changes if c.knob and c.at == start}
        assert mock_config.knob_entity(hallway, "door", 1) in first
        assert "input_number.mock_bedroom_temperature_1" in first

    def test_run_lives_the_household_the_instance_was_built_with(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str | None] = []
        real = simulate._windows  # noqa: SLF001

        def spy(*args, household_seed=None, **kwargs):
            seen.append(household_seed)
            return real(*args, household_seed=household_seed, **kwargs)

        monkeypatch.setattr(simulate, "_windows", spy)

        def run(meta: dict, **kwargs) -> None:
            instance = Mock()
            instance.profile = get_profile("minimal")
            instance.meta = {"time_zone": "UTC", **meta}
            simulate.run(
                instance,
                hours=1,
                speed=3600,
                seed="fresh",
                log=lambda _line: None,
                client=FakeClient(),  # type: ignore[arg-type]
                sleep=lambda _s: None,
                **kwargs,
            )

        run({"seed": 1234})
        run({"seed": 1234}, household_seed="explicit")
        run({})
        # The build's seed by default (it is an int in the record), what was
        # asked for when given, the run's own for an instance with no record.
        assert seen == ["1234", "explicit", "fresh"]

    def test_run_replays_the_plan_against_the_helpers(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The plan starts at the current time, and the minimal house does
        # nothing between 02:00 and 17:00 (only its initial state is set), so
        # the test would fail whenever it ran in those hours. Pin an evening.
        evening = datetime(2026, 3, 15, 18, 0, tzinfo=UTC)
        monkeypatch.setattr(simulate.dt_util, "utcnow", lambda: evening)
        instance = Mock()
        instance.profile = get_profile("minimal")
        instance.meta = {"time_zone": "UTC"}
        client = FakeClient()
        waits: list[float] = []

        applied = simulate.run(
            instance,
            hours=1,
            speed=3600,
            seed="fixed",
            log=lambda _line: None,
            client=client,  # type: ignore[arg-type]
            sleep=waits.append,
        )

        assert applied == len(client.calls) > 0
        assert {knob for knob, _ in client.calls} == {
            "input_boolean.mock_living_room_motion_1"
        }
        assert {state for _, state in client.calls} <= {"on", "off"}
        # Waits run to each change's due time; at 3600x an hour of plan is
        # due within a second.
        assert waits
        assert max(waits) <= 1.0

    @staticmethod
    def _minimal() -> Mock:
        instance = Mock()
        instance.profile = get_profile("minimal")
        instance.meta = {"time_zone": "UTC"}
        return instance

    def test_the_pause_switch_holds_the_sensors(self) -> None:
        clock = FakeClock()
        client = FakeClient(paused=True)

        applied = simulate.run(
            self._minimal(),
            hours=2,
            speed=1,
            seed="p",
            log=lambda _line: None,
            client=client,  # type: ignore[arg-type]
            sleep=clock.sleep,
            clock=clock,
        )

        assert applied == 0
        assert client.calls == []

    def test_without_an_end_it_plans_day_after_day(self) -> None:
        clock = FakeClock()
        days_seen: set[int] = set()

        class Counting(FakeClient):
            def set_state(self, entity_id: str, state: str) -> None:
                days_seen.add(int(clock.now // 86400))
                if clock.now > 2.5 * 86400:
                    raise KeyboardInterrupt  # stand-in for stopping it
                super().set_state(entity_id, state)

        simulate.run(
            self._minimal(),
            hours=None,
            speed=1,
            seed="e",
            log=lambda _line: None,
            client=Counting(),  # type: ignore[arg-type]
            sleep=clock.sleep,
            clock=clock,
        )

        # It kept going past the first day's window, into the third.
        assert days_seen >= {0, 1, 2}

    def test_it_stops_once_home_assistant_has_been_gone_a_while(self) -> None:
        clock = FakeClock()
        lines: list[str] = []

        class Gone(FakeClient):
            def set_state(self, entity_id: str, state: str) -> None:
                raise OSError("connection refused")

        applied = simulate.run(
            self._minimal(),
            hours=None,
            speed=1,
            seed="g",
            log=lines.append,
            client=Gone(),  # type: ignore[arg-type]
            sleep=clock.sleep,
            clock=clock,
        )

        assert applied == 0
        assert any("unreachable" in line for line in lines)
        assert clock.now >= simulate.GIVE_UP_SECONDS

    def test_a_failed_write_is_kept_out_of_the_truth_until_it_lands(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The plan starts at the current time, and whether the failed helper
        # is written again within the hour depends on the time of day: pin it.
        monkeypatch.setattr(simulate.dt_util, "utcnow", lambda: FIXED_END)
        clock = FakeClock()

        class FailsOnce(FakeClient):
            def set_state(self, entity_id: str, state: str) -> None:
                if not self.calls and not getattr(self, "failed", False):
                    self.failed = True
                    raise OSError("connection reset")
                super().set_state(entity_id, state)

        client = FailsOnce()
        instance = self._minimal()
        instance.path = tmp_path
        instance.client = lambda: client

        simulate.run(
            instance,
            hours=1,
            speed=1,
            # A seed whose first sensor is written again within the hour.
            seed="a",
            log=lambda _line: None,
            sleep=clock.sleep,
            clock=clock,
        )

        records = [
            json.loads(line)
            for line in (tmp_path / score.TRUTH_FILE).read_text().splitlines()
        ]
        windows = [r["window"] for r in records if "window" in r]
        gaps = [r["gap"] for r in records if "gap" in r]
        # The first write (at the start) failed: no truth from then until the
        # next write to the same helper landed. Coverage grows as changes are
        # driven, so the run's extent is its first start to its last end.
        assert gaps[0][0] == windows[0][0]
        assert gaps[0][1] < windows[-1][1]
        assert client.calls

    def test_stopping_with_sigterm_closes_the_truth_like_ctrl_c(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # `harness stop` sends SIGTERM; without a handler the run is killed
        # before it writes the gap that ends the truth, which then claims the
        # rest of the planned day.
        monkeypatch.setattr(simulate.dt_util, "utcnow", lambda: FIXED_END)
        client = FakeClient()
        instance = self._minimal()
        instance.path = tmp_path
        instance.client = lambda: client
        handler_before = signal.getsignal(signal.SIGTERM)

        def terminate(_seconds: float) -> None:
            os.kill(os.getpid(), signal.SIGTERM)

        lines: list[str] = []
        simulate.run(
            instance,
            hours=1,
            speed=1,
            seed="t",
            log=lines.append,
            sleep=terminate,
        )

        assert "stopped" in lines
        records = [
            json.loads(line)
            for line in (tmp_path / score.TRUTH_FILE).read_text().splitlines()
        ]
        assert [r for r in records if "gap" in r], "no closing gap was written"
        assert signal.getsignal(signal.SIGTERM) is handler_before

    def test_a_second_replay_beside_the_companion_is_refused(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        made = bare(tmp_path / "inst", port=8125)
        monkeypatch.setattr(instance_module.Instance, "is_running", lambda _self: True)
        monkeypatch.setattr(
            instance_module.Instance, "simulator_running", lambda _self: True
        )
        made.meta["simulator_pid"] = 4242
        made.save()
        ran: list[object] = []
        monkeypatch.setattr(simulate, "run", lambda *a, **k: ran.append(a))

        args = parser().parse_args(["simulate", "--dir", str(made.path)])
        assert household_plugin.cmd_simulate(args) == 1
        assert ran == []
        # The companion itself (--endless) is let through.
        args = parser().parse_args(["simulate", "--dir", str(made.path), "--endless"])
        assert household_plugin.cmd_simulate(args) == 0
        assert len(ran) == 1


class TestCatchUp:
    def test_the_stretch_the_backfill_took_is_lived_until_up_to_date(self) -> None:
        end = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
        later = end + timedelta(hours=2)
        assert backfill.catch_up_span(end, later) == (end, later)
        # Within the margin there is nothing worth planning.
        near = end + backfill.CATCH_UP_GAP
        assert backfill.catch_up_span(end, near) is None
        assert backfill.catch_up_span(end, end) is None

    def test_a_replay_is_faster_than_real_time_so_the_passes_end(self) -> None:
        # Each pass takes a fraction r < 1 of the stretch it lives, so what is
        # left after it shrinks geometrically and the loop stops.
        end = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
        lived, now, passes = end, end + timedelta(hours=3), 0
        while span := backfill.catch_up_span(lived, now):
            took = (span[1] - span[0]) * 0.05
            lived, now = span[1], span[1] + took
            passes += 1
            assert passes < 20
        assert passes >= 2


class TestRecordedProcesses:
    """The pids in ``harness.json`` are checked, not trusted.

    After a reboot or a crash a pid can belong to something else of the user's.
    """

    @staticmethod
    def _sleeper() -> subprocess.Popen:
        return subprocess.Popen(["sleep", "300"])

    def test_a_pid_that_is_another_process_is_not_the_instance(self, tmp_path) -> None:
        made = bare(tmp_path / "inst")
        other = self._sleeper()
        try:
            made.meta["pid"] = other.pid
            made.meta["simulator_pid"] = other.pid
            made.save()

            assert not made.is_running()
            assert not made.simulator_running()

            # stop forgets the pid and leaves the process alone.
            made.stop()
            assert other.poll() is None, "an unrelated process was signalled"
            assert instance_module.Instance.load(made.path).meta["pid"] is None
            assert (
                instance_module.Instance.load(made.path).meta["simulator_pid"] is None
            )
        finally:
            other.kill()
            other.wait()

    def test_start_is_not_refused_by_a_stranger_holding_the_pid(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        made = bare(tmp_path / "inst")
        other = self._sleeper()
        try:
            made.meta["pid"] = other.pid
            made.save()
            assert not made.is_running()
        finally:
            other.kill()
            other.wait()

    def test_the_process_the_harness_started_is_recognised(self, tmp_path) -> None:
        made = bare(tmp_path / "inst")
        # A stand-in with the command line the harness gives Home Assistant.
        launch = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import time; time.sleep(300)",
                "harness._launch",
                str(made.path.absolute()),
            ]
        )
        try:
            # Until it has exec'd, a forked child still has our command line.
            deadline = time.monotonic() + 5
            while "harness._launch" not in (
                instance_module.base.command_line(launch.pid) or ""
            ):
                assert time.monotonic() < deadline, "the stand-in never started"
                time.sleep(0.05)
            made.meta["pid"] = launch.pid
            assert made.is_running()
            # The same marker for another instance's directory is not this one.
            elsewhere = bare(tmp_path / "other", port=8124)
            elsewhere.meta["pid"] = launch.pid
            assert not elsewhere.is_running()
        finally:
            launch.kill()
            launch.wait()


class FakeStarting:
    """An instance for ``start``, failing or interrupted at a chosen step."""

    def __init__(self, *, at: str | None = None, how: str = "interrupt") -> None:
        self.path = Path("fake-instance")
        self.base_url = "http://127.0.0.1:1"
        self.meta: dict = {"token": "t", "profile": None}
        self.at = at
        self.how = how
        self.stopped = 0
        self.running = False

    def _step(self, name: str) -> None:
        if self.at != name:
            return
        if self.how == "sigterm":
            os.kill(os.getpid(), signal.SIGTERM)
        elif self.how == "sighup":
            os.kill(os.getpid(), signal.SIGHUP)
        elif self.how == "error":
            raise RuntimeError("it broke")
        else:
            raise KeyboardInterrupt

    def start(self) -> None:
        self._step("start")
        self.running = True

    def wait_until_ready(self) -> dict[str, str]:
        self._step("ready")
        return {}

    def wait_for_running(self) -> None:
        self._step("running")

    def is_running(self) -> bool:
        self._step("follow")
        return self.running and not self.stopped

    def stop(self) -> None:
        self.stopped += 1


class TestStartingIsInterrupted:
    """Whatever interrupts the harness while it starts one has to stop it.

    Home Assistant is in its own session, so nothing else would.
    """

    @pytest.mark.parametrize("at", ["start", "ready", "running"])
    @pytest.mark.parametrize("how", ["interrupt", "sigterm", "sighup"])
    def test_an_interrupt_before_ready_stops_it(
        self, at: str, how: str, capsys
    ) -> None:
        instance = FakeStarting(at=at, how=how)

        code = harness_cli.running.start(instance, follow=True)  # type: ignore[arg-type]

        assert code == 130
        assert instance.stopped == 1
        assert "stopped" in capsys.readouterr().out

    def test_an_error_before_ready_stops_it_and_is_raised(self) -> None:
        instance = FakeStarting(at="ready", how="error")

        with pytest.raises(RuntimeError, match="it broke"):
            harness_cli.running.start(instance, follow=False)  # type: ignore[arg-type]
        assert instance.stopped == 1

    def test_in_the_foreground_sigterm_stops_it_like_ctrl_c(self) -> None:
        instance = FakeStarting(at="follow", how="sigterm")

        code = harness_cli.running.start(instance, follow=True)  # type: ignore[arg-type]

        assert code == 0
        assert instance.stopped == 1

    def test_detached_it_is_left_running_once_ready(self) -> None:
        instance = FakeStarting()

        assert harness_cli.running.start(instance, follow=False) == 0  # type: ignore[arg-type]
        assert instance.stopped == 0

    def test_the_handlers_are_put_back(self) -> None:
        before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP))
        harness_cli.running.start(FakeStarting(), follow=False)  # type: ignore[arg-type]
        harness_cli.running.start(FakeStarting(at="start"), follow=False)  # type: ignore[arg-type]
        assert (
            signal.getsignal(signal.SIGTERM),
            signal.getsignal(signal.SIGHUP),
        ) == before

    def test_ensure_running_stops_one_it_started_if_interrupted(self) -> None:
        instance = FakeStarting(at="ready", how="sigterm")

        with pytest.raises(KeyboardInterrupt):
            harness_cli.running.ensure_running(instance)  # type: ignore[arg-type]
        assert instance.stopped == 1

    def test_ensure_running_leaves_one_that_was_already_running_alone(self) -> None:
        instance = FakeStarting(at="ready")
        instance.running = True

        with pytest.raises(KeyboardInterrupt):
            harness_cli.running.ensure_running(instance)  # type: ignore[arg-type]
        assert instance.stopped == 0


class TestCommandLineRobustness:
    """Mistakes at the command line end in a message, not a traceback.

    Nor in a file written where it was never meant to go.
    """

    @pytest.mark.parametrize(
        ("flag", "value", "message"),
        [
            ("--port", "99999", "not a port"),
            ("--port", "-1", "not a port"),
            ("--port", "http", "not a number"),
            ("--days", "-5", "negative"),
            ("--time-zone", "Foo/Bar", "not a time zone"),
        ],
    )
    def test_nonsense_values_are_refused_before_anything_is_built(
        self, flag: str, value: str, message: str, tmp_path, capsys
    ) -> None:
        with pytest.raises(SystemExit) as stopped:
            parser().parse_args(["new", "--dir", str(tmp_path / "x"), flag, value])
        assert stopped.value.code == 2
        assert message in capsys.readouterr().err
        assert not (tmp_path / "x").exists()

    def test_sensible_values_are_accepted(self) -> None:
        args = parser().parse_args(
            ["new", "--port", "8123", "--days", "0", "--time-zone", "UTC"]
        )
        assert (args.port, args.days, args.time_zone) == (8123, 0, "UTC")

    @pytest.mark.parametrize("name", ["../../zz", "a/b", "..", "a\\b", ""])
    def test_a_name_that_leaves_its_folder_is_refused(
        self, name: str, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.chdir(tmp_path)
        code = harness_cli.main(["new", "--name", name, "--with", "none"])

        assert code == 2
        assert "plain name" in capsys.readouterr().err
        assert not (tmp_path.parent / "zz").exists()
        assert not (tmp_path / "instances").exists()

    @pytest.mark.parametrize("label", ["../x", "a/b", ".."])
    def test_a_snapshot_label_cannot_leave_the_snapshot_folder(
        self, label: str, tmp_path
    ) -> None:
        made = bare(tmp_path / "inst")
        with pytest.raises(snapshots.SnapshotError, match="plain name"):
            snapshots.create(made, label, directory=tmp_path / "snaps")
        assert not list(tmp_path.rglob("*.tar.zst*"))

    def test_the_snapshot_command_refuses_such_a_label_too(
        self, tmp_path, capsys
    ) -> None:
        made = bare(tmp_path / "inst")
        code = harness_cli.main(
            ["snapshot", "--dir", str(made.path), "--label", "../x"]
        )
        assert code == 2
        assert "plain name" in capsys.readouterr().err

    def test_an_unfinished_build_says_so_and_can_be_destroyed(
        self, tmp_path, capsys
    ) -> None:
        path = tmp_path / "half"
        path.mkdir()
        (path / instance_module.MARKER).write_text('{"building": true}')

        assert harness_cli.main(["info", "--dir", str(path)]) == 2
        err = capsys.readouterr().err
        assert "never finished" in err
        assert "destroy" in err
        assert harness_cli.main(["destroy", "--dir", str(path)]) == 0
        assert not path.exists()

    @pytest.mark.parametrize(
        ("refuses", "error"),
        [
            ("configure", instance_module.InstanceError),
            ("write_configuration", PluginError),
            ("seed_database", PluginError),
            ("configure", KeyboardInterrupt),
        ],
    )
    def test_a_refused_setting_leaves_nothing_behind(
        self, tmp_path, monkeypatch, refuses: str, error: type[BaseException]
    ) -> None:
        """Else the corrected command stops at a directory that is there."""
        code = tmp_path / "thing"
        code.mkdir()
        (code / "manifest.json").write_text('{"domain": "thing", "version": "1"}')
        plugin = LocalIntegration(code)
        path = tmp_path / "inst"

        def build() -> instance_module.Instance:
            return instance_module.Instance.create(
                path,
                profile_name="minimal",
                integrations=[(plugin, sources.Source(sources.LOCAL, str(code)))],
                days=1,
                seed="s",
                time_zone="UTC",
                port=1,
                backfill=refuses != "seed_database",
            )

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise error("no such sensor")

        with monkeypatch.context() as patched:
            patched.setattr(instance_build, refuses, refuse)
            with pytest.raises(error, match="no such sensor"):
                build()
        assert not path.exists()
        # Only unlinked: the code itself is someone's checkout.
        assert (code / "manifest.json").is_file()
        monkeypatch.setattr(backfill, "run", lambda *_a, **_k: None)
        monkeypatch.setattr(instance_build, "seed_database", lambda *_a: {})
        assert build().path == path

    def test_an_unfinished_build_is_replaced_by_new_force(self, tmp_path) -> None:
        path = tmp_path / "half"
        path.mkdir()
        (path / instance_module.MARKER).write_text('{"building": true}')

        made = bare(path, force=True)

        assert made.meta["profile"] == "minimal"
        assert instance_module.Instance.load(path).meta["port"] == 8123

    @pytest.mark.parametrize("text", ["{not json", "[1, 2]", ""])
    def test_a_corrupt_marker_is_one_message(self, text: str, tmp_path, capsys) -> None:
        path = tmp_path / "bad"
        path.mkdir()
        (path / instance_module.MARKER).write_text(text)

        assert harness_cli.main(["info", "--dir", str(path)]) == 2
        assert "destroy" in capsys.readouterr().err
        assert harness_cli.main(["destroy", "--dir", str(path)]) == 2, (
            "a marker that can't be read is not deleted on a guess"
        )

    def test_one_unreadable_snapshot_does_not_hide_the_list(self, tmp_path) -> None:
        made = bare(tmp_path / "inst")
        snaps = tmp_path / "snaps"
        snapshots.create(made, "good", directory=snaps)
        (snaps / "broken.tar.zst").write_bytes(b"not an archive")

        problems: list[str] = []
        found = snapshots.all_snapshots(snaps, problems=problems)

        assert [s.label for s in found] == ["good"]
        assert len(problems) == 1 and "broken.tar.zst" in problems[0]
        with pytest.raises(snapshots.SnapshotError):
            snapshots.all_snapshots(snaps)

    def test_a_snapshot_or_api_error_is_a_message(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        made = bare(tmp_path / "inst")

        def refused(_path: Path, **_kwargs: object) -> None:
            raise ApiError("GET /api failed: nobody home")

        monkeypatch.setattr(instance_module.Instance, "load", staticmethod(refused))
        assert harness_cli.main(["info", "--dir", str(made.path)]) == 2
        assert "nobody home" in capsys.readouterr().err

        def unreadable(_name: str) -> None:
            raise snapshots.SnapshotError("can't read it")

        monkeypatch.setattr(snapshots, "find", unreadable)
        assert harness_cli.main(["restore", "x"]) == 1  # restore reports its own

    def test_the_marker_is_replaced_whole_and_leaves_no_temporary(
        self, tmp_path
    ) -> None:
        made = bare(tmp_path / "inst")
        made.meta["token"] = "abc"
        made.save()

        assert instance_module.Instance.load(made.path).meta["token"] == "abc"
        assert sorted(p.name for p in made.path.glob("harness.json*")) == [
            "harness.json"
        ]


class TestRestoreOptions:
    LIVED = datetime(2026, 11, 30, 9, 15, tzinfo=UTC)

    def _saved(self, tmp_path):
        made = bare(tmp_path / "instances" / "house")
        return snapshots.create(made, "month", directory=tmp_path / "snaps")

    def _restore(self, saved, target, monkeypatch, *extra: str) -> int:
        args = parser().parse_args(
            ["restore", str(saved.path), "--dir", str(target), "--no-start", *extra]
        )
        return harness_cli.commands.cmd_restore(args)

    def test_a_port_asked_for_that_is_taken_fails_without_restoring(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        saved = self._saved(tmp_path)
        target = tmp_path / "instances" / "copy"
        # (the tests may not open sockets, so the taken port is a stand-in)
        monkeypatch.setattr(harness_cli.commands, "_port_free", lambda port: False)

        code = self._restore(saved, target, monkeypatch, "--port", "8123")

        assert code == 1
        assert "port 8123 is in use" in capsys.readouterr().err
        assert not target.exists(), "nothing was restored"

    def test_a_snapshots_own_port_that_is_taken_is_replaced_and_says_so(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        saved = self._saved(tmp_path)
        monkeypatch.setattr(
            harness_cli.commands, "_port_free", lambda port: port != 8123
        )
        monkeypatch.setattr(harness_cli.commands, "free_port", lambda: 9191)
        target = tmp_path / "instances" / "copy"

        assert self._restore(saved, target, monkeypatch) == 0

        assert "the snapshot's 8123 is in use" in capsys.readouterr().out
        assert instance_module.Instance.load(target).meta["port"] == 9191

    def test_loopback_is_pinned_again_even_when_the_port_is_kept(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        saved = self._saved(tmp_path)
        target = tmp_path / "instances" / "copy"
        monkeypatch.setattr(harness_cli.commands, "_port_free", lambda _port: True)
        pinned: list[tuple[Path, int]] = []
        monkeypatch.setattr(
            storage, "write_http_config", lambda path, port: pinned.append((path, port))
        )

        assert self._restore(saved, target, monkeypatch) == 0

        assert pinned == [(target, 8123)]


class TestSnapshotOfARunningInstance:
    def test_a_restart_that_fails_does_not_hide_that_it_was_saved(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        made = bare(tmp_path / "instances" / "house")
        state = {"running": True}
        monkeypatch.setattr(
            instance_module.Instance, "is_running", lambda _self: state["running"]
        )
        monkeypatch.setattr(
            instance_module.Instance, "simulator_running", lambda _self: False
        )
        monkeypatch.setattr(
            instance_module.Instance,
            "stop",
            lambda _self, **_kw: state.update(running=False),
        )

        def cannot_restart(*_args: object, **_kwargs: object) -> int:
            raise instance_module.InstanceError("it will not come back")

        monkeypatch.setattr(harness_cli.commands, "start", cannot_restart)
        monkeypatch.chdir(tmp_path)

        code = harness_cli.main(
            ["snapshot", "--dir", str(made.path), "--label", "kept"]
        )

        captured = capsys.readouterr()
        assert code == 2
        assert "saved" in captured.out
        assert "it will not come back" in captured.err
        assert (tmp_path / "instances" / "snapshots" / "kept.tar.zst").is_file()


class TestFetchingReleases:
    def _fail_with(self, monkeypatch: pytest.MonkeyPatch, code: int, text: str):
        def refuse(request, timeout):
            raise urllib.error.HTTPError(
                request.full_url, code, text, HTTPMessage(), None
            )

        monkeypatch.setattr(sources._OPENER, "open", refuse)  # noqa: SLF001

    def test_a_rate_limit_suggests_a_token(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._fail_with(monkeypatch, 403, "rate limit exceeded")
        with pytest.raises(plugins.PluginError, match="GITHUB_TOKEN"):
            sources._request("https://api.github.com/x")  # noqa: SLF001

    def test_a_page_that_is_not_json_is_a_clear_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            sources, "_request", lambda url, **_kw: b"<html>sign in to the wifi</html>"
        )
        with pytest.raises(plugins.PluginError, match="did not answer with JSON"):
            sources._json("https://api.github.com/x")  # noqa: SLF001

    def test_a_corrupt_archive_is_a_clear_error(self, tmp_path) -> None:
        with pytest.raises(plugins.PluginError, match="not a zip file"):
            sources._extract(b"<html>captive portal</html>", "x", tmp_path / "out")  # noqa: SLF001


class TestFaultStreams:
    """A fault's episodes belong to the run's seed, like every other stream."""

    @staticmethod
    def _dropouts(seed: int) -> list[tuple[datetime, datetime]]:
        showcase = history.generate(
            get_profile("showcase"),
            days=10,
            time_zone="UTC",
            seed=seed,
            end=FIXED_END,
        )
        (sensor,) = [
            s for s in showcase["kitchen"].sensors if s.entity_id.endswith("motion_2")
        ]
        return sensor.offline

    def test_the_same_seed_gives_the_same_dropouts(self) -> None:
        assert self._dropouts(5) == self._dropouts(5)
        assert self._dropouts(5)

    def test_another_seed_gives_other_dropouts(self) -> None:
        assert self._dropouts(5) != self._dropouts(6)


class TestTruthCoverage:
    """The truth covers what was driven, however the run ended."""

    @staticmethod
    def _records(tmp_path) -> list[dict]:
        return [
            json.loads(line)
            for line in (tmp_path / score.TRUTH_FILE).read_text().splitlines()
        ]

    def _run(self, tmp_path, monkeypatch: pytest.MonkeyPatch, *, ends_by: str) -> None:
        clock = FakeClock()
        # Time moves with the fake clock, as it does for a real run.
        monkeypatch.setattr(
            simulate.dt_util,
            "utcnow",
            lambda: FIXED_END + timedelta(seconds=clock.now),
        )
        instance = TestSimulate._minimal()  # noqa: SLF001
        instance.path = tmp_path
        instance.client = FakeClient
        driven = {"changes": 0}

        class Killed(BaseException):
            """Stands in for SIGKILL: nothing after it runs."""

        def sleep(seconds: float) -> None:
            clock.sleep(seconds)
            driven["changes"] += 1
            if ends_by == "killed" and driven["changes"] > 30:
                raise Killed

        if ends_by == "killed":
            # A kill gives the run no chance to write its closing gap.
            monkeypatch.setattr(score.TruthLog, "gap", lambda *_a, **_k: None)
            with pytest.raises(Killed):
                simulate.run(
                    instance,
                    hours=24,
                    speed=1,
                    seed="c",
                    log=lambda _line: None,
                    sleep=sleep,
                    clock=clock,
                )
        else:
            simulate.run(
                instance,
                hours=1,
                speed=1,
                seed="c",
                log=lambda _line: None,
                sleep=sleep,
                clock=clock,
            )

    def test_a_run_killed_outright_does_not_claim_the_rest_of_the_day(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._run(tmp_path, monkeypatch, ends_by="killed")

        truth = score.read_truth(tmp_path / score.TRUTH_FILE)
        (first, *_) = truth.covered
        last_end = max(b for _, b in truth.covered)
        # A day was planned; only what was driven (well under it) is covered.
        assert last_end - first[0] < timedelta(hours=2)
        assert last_end > first[0]

    def test_a_run_that_ends_by_itself_covers_what_it_drove_to_its_end(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._run(tmp_path, monkeypatch, ends_by="finishing")

        truth = score.read_truth(tmp_path / score.TRUTH_FILE)
        (span,) = truth.covered
        assert span[0] == FIXED_END
        assert span[1] > FIXED_END
