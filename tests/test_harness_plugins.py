"""Tests for plugins, sources and the bundled ``aod`` plugin."""

from __future__ import annotations

import argparse
import ast
from collections.abc import Iterator
from http.client import HTTPMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
import urllib.request
import zipfile

import pytest
import yaml

from harness import cli, instance as instance_module, plugins, sections, sources
from harness.cli import running as cli_running
from harness.house.loader import load_directory, load_text
from harness.instance import build
from harness.mock_config import device_spec
from harness.plugins import PluginError, aod
from harness.profiles import CHANNELS, PROFILES, ProfileError, get_profile

REPO_ROOT = Path(__file__).resolve().parent.parent
DOMAIN = aod.DOMAIN
CONF_VERSION = max(aod.SEED_VERSIONS)


class TestBoundary:
    def test_the_core_imports_no_integration(self) -> None:
        offenders = []
        for path in (REPO_ROOT / "harness").rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                else:
                    continue
                offenders.extend(
                    f"{path.name}: {name}"
                    for name in names
                    if name.startswith("custom_components.")
                )
        assert offenders == []


class TestParts:
    def test_a_part_brings_what_it_is_built_on(self) -> None:
        names = [part.name for part in plugins.parts(["household"])]

        assert names == ["backfill", "devices", "household"]

    def test_without_a_profile_the_instance_has_no_house(self, tmp_path) -> None:
        built = instance_module.Instance.create(
            tmp_path / "bare", days=14, seed=1, time_zone="UTC", port=8123
        )

        assert built.meta["profile"] is None
        assert built.meta["days"] == 0
        assert not (built.path / "custom_components").exists()
        with pytest.raises(instance_module.InstanceError, match="no house"):
            _ = built.profile

    def test_a_plugin_that_requires_a_house_gets_one(self, tmp_path) -> None:
        class NeedsHouse(plugins.Plugin):
            name = "needs-house"
            part = True

        built = instance_module.Instance.create(
            tmp_path / "inst",
            integrations=[(NeedsHouse(), None)],
            days=0,
            seed=1,
            time_zone="UTC",
            port=8123,
        )

        assert built.profile.name == "family"
        assert built.integrations == {}


class TestBundledAod:
    def test_every_channel_has_a_section(self) -> None:
        assert set(aod.SECTIONS) == set(CHANNELS)

    def test_every_profile_seeds_one_subentry_per_area(self) -> None:
        for profile in PROFILES.values():
            entry = aod.config_entry(profile, version=CONF_VERSION, minor=0)
            assert len(entry["subentries"]) == len(profile.areas)

    def test_bathrooms_get_wasp_and_the_family_away_mode(self) -> None:
        entry = aod.config_entry(get_profile("family"), version=CONF_VERSION, minor=0)
        bathrooms = [
            sub["data"]
            for sub in entry["subentries"]
            if sub["data"]["purpose"] == "bathroom"
        ]
        assert bathrooms
        assert all(area[aod.CONF_WASP_ENABLED] for area in bathrooms)
        assert entry["options"][aod.CONF_AWAY_MODE_ENTITY]

    @staticmethod
    def _away(asked: str, name: str = "tiny") -> str | None:
        house = load_text(
            f"name: {name}\ndescription: One room\n"
            "rooms:\n  lounge:\n    purpose: social\n"
            "    sensors: {motion: 1, custom_binary: 2, temperature: 1}\n"
            "people: [{id: a, name: A, bedroom: lounge, role: home_worker}]\n"
            f"integrations: {asked}\n"
        )
        entry = aod.config_entry(house, version=CONF_VERSION, minor=0)
        return entry["options"].get(aod.CONF_AWAY_MODE_ENTITY)

    @pytest.mark.parametrize(
        ("asked", "entity"),
        [
            ("lounge.custom_binary_2", "binary_sensor.lounge_custom_binary_2"),
            *(
                (entity, entity)
                for entity in (
                    "binary_sensor.lounge_custom_binary_1",
                    "input_boolean.mock_lounge_custom_binary_1",
                    "binary_sensor.vacation_mode",
                )
            ),
        ],
    )
    def test_a_house_names_its_away_entity(self, asked: str, entity: str) -> None:
        assert self._away(f"{{aod: {{away_entity: {asked}}}}}") == entity
        assert self._away(f"{{aod: {{away_entity: {asked}}}}}", "family") == entity

    def test_no_away_entity_unless_asked_and_other_plugins_are_left_alone(self) -> None:
        assert self._away("{}") is None
        assert self._away("{thing: {whatever: 1}}") is None

    def test_a_family_with_nobody_in_it_has_no_vacation_to_follow(self) -> None:
        empty = load_text(
            "name: family\ndescription: Empty\nrooms:\n  hall:\n    purpose: utility\n"
            "    sensors: {motion: 1}\n"
            "    occupancy: {night: 0, morning: 0, day: 0, evening: 0}\n"
        )
        assert aod.away_entity(empty) is None

    @pytest.mark.parametrize(
        ("asked", "message"),
        [
            (
                "{away_entity: lounge.custom_binary_3}",
                "has no 'lounge.custom_binary_3'",
            ),
            ("{away_entity: input_boolean.nope}", "has no 'input_boolean.nope'"),
            ("{away: lounge.motion_1}", "unknown away"),
            (
                "{away_entity: lounge.temperature_1}",
                "can't follow sensor.lounge_temperature_1",
            ),
            (
                "{away_entity: input_number.mock_lounge_temperature_1}",
                "can't follow input_number",
            ),
        ],
    )
    def test_an_away_entity_the_house_lacks_is_refused(
        self, asked: str, message: str
    ) -> None:
        with pytest.raises(PluginError, match=message):
            self._away(f"{{aod: {asked}}}")

    def test_a_shared_sensor_is_in_both_rooms_and_built_once(self) -> None:
        house = load_text(
            "name: tiny\ndescription: Two rooms\nrooms:\n"
            "  kitchen: {purpose: food_prep, sensors: {motion: 2}}\n"
            "  diner: {purpose: eating, sensors: {mmwave: 1}, "
            "shares: [kitchen.motion_2]}\n"
            "people: [{id: a, name: A, bedroom: diner, role: home_worker}]\n"
        )
        kitchen, diner = (
            sub["data"]["motion_sensors"]
            for sub in aod.config_entry(house, version=CONF_VERSION, minor=0)[
                "subentries"
            ]
        )
        shared = "binary_sensor.kitchen_motion_2"
        assert kitchen == ["binary_sensor.kitchen_motion_1", shared]
        assert diner == ["binary_sensor.diner_mmwave_1", shared]
        built = [entity["entity_id"] for entity in device_spec(house)["entities"]]
        assert sorted(built) == sorted({*kitchen, *diner})

    def test_an_entry_version_it_cannot_write_is_refused(self, tmp_path) -> None:
        code = tmp_path / "code"
        code.mkdir()
        (code / "manifest.json").write_text('{"domain": "area_occupancy"}')
        (code / "const.py").write_text("CONF_VERSION = 19\n")
        with pytest.raises(instance_module.InstanceError, match="v19"):
            instance_module.Instance.create(
                tmp_path / "inst",
                profile_name="minimal",
                integrations=[(aod.plugin, sources.Source(sources.LOCAL, str(code)))],
                days=0,
                seed=1,
                time_zone="UTC",
                port=8123,
                frontend=False,
            )


def _git(root: Path, *args: str) -> str:
    """Run git in a test repository."""
    who = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    return subprocess.run(
        ["git", *who, "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(root: Path, version: str) -> str:
    """Commit the integration at a version, and return the commit."""
    code = root / "custom_components" / DOMAIN
    code.mkdir(parents=True, exist_ok=True)
    (code / "manifest.json").write_text(
        json.dumps({"domain": DOMAIN, "version": version})
    )
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", version)
    return _git(root, "rev-parse", "HEAD")


def _checkout(root: Path, version: str) -> str:
    """Make a checkout of the integration on ``main``; return its commit."""
    root.mkdir(exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    return _commit(root, version)


class TestWhichCode:
    """Knowing, and keeping, the exact code an instance runs."""

    def test_a_ref_stays_at_its_commit_when_the_branch_moves(self, tmp_path) -> None:
        repo, config = tmp_path / "repo", tmp_path / "inst"
        config.mkdir()
        first = _checkout(repo, "1")
        source = sources.resolve(aod.plugin, "ref:main", repo)
        _commit(repo, "2")

        # As a restore does: from what harness.json kept.
        kept = sources.Source.from_meta(json.loads(json.dumps(source.to_meta())))
        assert sources.install(kept, DOMAIN, config, None) == "1"
        assert kept.describe() == f"git ref main at {first[:10]}"

    def test_a_ref_kept_without_a_commit_still_installs(self, tmp_path) -> None:
        repo, config = tmp_path / "repo", tmp_path / "inst"
        config.mkdir()
        _checkout(repo, "1")
        old = {"kind": "ref", "value": "main", "repo": str(repo)}
        source = sources.Source.from_meta(old)
        assert sources.install(source, DOMAIN, config, None) == "1"
        assert source.describe() == "git ref main"

    def test_an_unknown_ref_is_refused_by_name(self, tmp_path) -> None:
        _checkout(tmp_path, "1")
        with pytest.raises(plugins.PluginError, match="no git ref 'nope'"):
            sources.resolve(aod.plugin, "ref:nope", tmp_path)

    @pytest.mark.parametrize("key", ["commit", "value"])
    def test_a_kept_ref_is_never_a_git_option(self, tmp_path, key: str) -> None:
        repo, config = tmp_path / "repo", tmp_path / "inst"
        config.mkdir()
        _checkout(repo, "1")
        written = tmp_path / "written"
        kept = {"kind": "ref", "value": "main", "repo": str(repo)}
        source = sources.Source.from_meta(kept | {key: f"--output={written}"})
        with pytest.raises(plugins.PluginError, match="no git ref"):
            sources.install(source, DOMAIN, config, None)
        assert not written.exists()

    def test_looking_at_a_checkout_starts_no_file_monitor(self, tmp_path) -> None:
        _checkout(tmp_path, "1")
        ran = tmp_path / "ran"
        hook = tmp_path / "monitor.sh"
        hook.write_text(f"#!/bin/sh\ntouch '{ran}'\n")
        hook.chmod(0o755)
        _git(tmp_path, "config", "core.fsmonitor", str(hook))
        source = sources.resolve(aod.plugin, "local", tmp_path)
        assert sources.checkout(source) is not None
        assert not ran.exists()

    def test_a_link_says_what_it_ran_and_what_it_is_now(self, tmp_path) -> None:
        first = _checkout(tmp_path, "1")
        code = tmp_path / "custom_components" / DOMAIN
        source = sources.resolve(aod.plugin, "local", tmp_path)
        notes = {"source": source.to_meta()}
        sources.record_checkout(notes)
        ran = f"local {code}, main at {first[:10]}"
        assert sources.describe_installed(notes) == ran

        # Running it is not changing it; another branch at the same commit is
        # the same code.
        (code / "__pycache__").mkdir()
        (code / "__pycache__" / "x.pyc").write_text("")
        _git(tmp_path, "switch", "-q", "-c", "other")
        assert sources.describe_installed(notes) == ran

        (code / "new.py").write_text("")
        assert sources.describe_installed(notes) == (
            f"{ran}; the checkout is now other at {first[:10]} with uncommitted changes"
        )
        second = _commit(tmp_path, "2")
        assert sources.describe_installed(notes).endswith(
            f"{ran}; the checkout is now other at {second[:10]}"
        )

    def test_a_link_outside_git_is_only_its_path(self, tmp_path) -> None:
        notes = {"source": sources.Source(sources.LOCAL, str(tmp_path)).to_meta()}
        sources.record_checkout(notes)
        assert notes["checkout"] is None
        assert sources.describe_installed(notes) == f"local {tmp_path}"

    def test_a_branch_behind_its_remote_is_warned_about(self, tmp_path) -> None:
        remote, clone = tmp_path / "remote", tmp_path / "clone"
        _checkout(remote, "1")
        _git(tmp_path, "clone", "-q", str(remote), str(clone))
        assert sources.stale(sources.resolve(aod.plugin, "ref:main", clone)) is None

        _commit(remote, "2")
        _git(clone, "fetch", "-q")
        warning = sources.stale(sources.resolve(aod.plugin, "ref:main", clone))
        assert warning is not None
        assert "main is 1 commit behind origin/main" in warning
        for current in ("ref:origin/main", "ref:HEAD~0"):
            assert sources.stale(sources.resolve(aod.plugin, current, clone)) is None


class TestSources:
    """Where ``--with aod@...`` gets its code."""

    def test_specs_split_into_plugin_and_source(self) -> None:
        assert plugins.split_spec("aod") == ("aod", None)
        assert plugins.split_spec("aod@latest") == ("aod", "latest")
        assert plugins.split_spec("aod@ref:next") == ("aod", "ref:next")

    def test_a_bare_path_links_any_integration(self, tmp_path) -> None:
        code = tmp_path / "my_thing"
        code.mkdir()
        (code / "manifest.json").write_text('{"domain": "my_thing", "version": "0.1"}')
        plugin, text = plugins.resolve(str(code), {"aod": aod.plugin})
        assert isinstance(plugin, plugins.LocalIntegration)
        assert plugin.domain == "my_thing"
        source = sources.resolve(plugin, text, tmp_path)
        assert source.kind == sources.LOCAL

    @pytest.mark.parametrize(
        "spec",
        ["aod@/home/me/code", "aod@ref:feature/x", "aod@v1/x", "aod@~/code", "aod@./c"],
    )
    def test_a_slash_after_the_at_does_not_make_it_a_path(self, spec: str) -> None:
        # Only the plugin name decides: these all name aod and give a source.
        assert not plugins.is_path_spec(spec)
        plugin, source = plugins.resolve(spec, {"aod": aod.plugin})
        assert plugin is aod.plugin
        assert source == spec.partition("@")[2]

    def test_a_ref_with_a_slash_is_a_ref(self, tmp_path) -> None:
        commit = _checkout(tmp_path, "1")
        _git(tmp_path, "branch", "feature/x")
        source = sources.resolve(aod.plugin, "ref:feature/x", tmp_path)
        assert source.kind == sources.REF
        assert source.value == "feature/x"
        assert source.commit == commit

    def test_a_path_after_the_at_links_that_directory(self, tmp_path) -> None:
        code = tmp_path / "my_thing"
        code.mkdir()
        (code / "manifest.json").write_text('{"domain": "my_thing", "version": "0.1"}')
        source = sources.resolve(aod.plugin, str(code), tmp_path)
        assert source == sources.Source(sources.LOCAL, str(code.resolve()))

    def test_a_tag_with_a_slash_is_a_release_tag(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked = []

        def release(repo: str, name: str) -> dict:
            asked.append(name)
            return {"tag_name": name}

        monkeypatch.setattr(sources, "_release", release)
        source = sources.resolve(aod.plugin, "v1/x", tmp_path)
        assert source.kind == sources.RELEASE
        assert asked == ["v1/x"]

    def test_a_plain_directory_name_links_that_directory(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        code = tmp_path / "mydir"
        code.mkdir()
        (code / "manifest.json").write_text('{"domain": "my_thing", "version": "0.1"}')
        monkeypatch.chdir(tmp_path)
        plugin, text = plugins.resolve("mydir", {"aod": aod.plugin})
        assert isinstance(plugin, plugins.LocalIntegration)
        assert text == "local"
        with pytest.raises(plugins.PluginError, match="no plugin 'absent'"):
            plugins.resolve("absent", {"aod": aod.plugin})

    def test_none_stands_alone(self) -> None:
        args = argparse.Namespace(integrations=["none", "aod"])
        with pytest.raises(plugins.PluginError, match="stands alone"):
            cli_running.chosen_integrations(args, {"aod": aod.plugin})
        args = argparse.Namespace(integrations=["none"])
        assert cli_running.chosen_integrations(args, {"aod": aod.plugin}) == []

    def test_an_unknown_plugin_names_the_alternatives(self) -> None:
        with pytest.raises(plugins.PluginError, match="aod"):
            plugins.resolve("nope", {"aod": aod.plugin})

    def test_without_a_checkout_the_latest_release_is_pinned(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked = []

        def release(repo: str, name: str) -> dict:
            asked.append((repo, name))
            return {"tag_name": "2026.11.3"}

        monkeypatch.setattr(sources, "_release", release)
        source = sources.resolve(aod.plugin, None, tmp_path)
        assert source == sources.Source(sources.RELEASE, "2026.11.3", aod.plugin.github)
        assert asked == [(aod.plugin.github, sources.LATEST)]

    @pytest.mark.parametrize(
        "prefix",
        [
            "",
            "Hankanman-Area-Occupancy-Detection-abc123/custom_components/area_occupancy/",
        ],
    )
    def test_releases_install_from_either_archive_layout(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, prefix: str
    ) -> None:
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr(f"{prefix}manifest.json", '{"version": "2026.11.3"}')
            archive.writestr(f"{prefix}const.py", "CONF_VERSION = 20\n")
            if prefix:
                # A source archive holds the whole repository.
                archive.writestr("top/README.md", "not part of it")
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setattr(
            sources,
            "_release",
            lambda _repo, _name: {
                "assets": [{"name": "area_occupancy.zip", "browser_download_url": "u"}],
                "zipball_url": "z",
            },
        )
        fetched = []
        monkeypatch.setattr(
            sources,
            "_request",
            lambda url, **_kw: fetched.append(url) or bundle.getvalue(),
        )
        source = sources.Source(sources.RELEASE, "2026.11.3", aod.plugin.github)
        config = tmp_path / "inst"
        config.mkdir()

        version = sources.install(source, DOMAIN, config, aod.plugin.release_asset)
        # Cached: a second install downloads nothing.
        sources.install(source, DOMAIN, config, aod.plugin.release_asset)

        installed = config / "custom_components" / DOMAIN
        assert version == "2026.11.3"
        assert not installed.is_symlink()
        assert sorted(p.name for p in installed.iterdir()) == [
            "const.py",
            "manifest.json",
        ]
        assert aod.code_entry_version(installed) == (20, 0)
        assert fetched == ["u"]

    def test_the_source_archive_asks_for_the_api_media_type(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A release with no matching asset falls back to the archive (#31).

        The API's zipball endpoint answers ``application/octet-stream`` with
        415, so the fallback has to ask for its own media type.
        """
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr(
                f"top/custom_components/{DOMAIN}/manifest.json",
                '{"version": "1.0"}',
            )
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setattr(
            sources,
            "_release",
            lambda _repo, _name: {
                "assets": [{"name": "other.zip", "browser_download_url": "u"}],
                "zipball_url": "z",
            },
        )
        asked: list[tuple[str, str]] = []
        monkeypatch.setattr(
            sources,
            "_request",
            lambda url, *, accept: asked.append((url, accept)) or bundle.getvalue(),
        )
        source = sources.Source(sources.RELEASE, "2026.11.3", aod.plugin.github)
        config = tmp_path / "inst"
        config.mkdir()

        sources.install(source, DOMAIN, config, aod.plugin.release_asset)

        assert asked == [("z", "application/vnd.github+json")]

    def test_an_archive_escaping_its_folder_is_refused(self, tmp_path) -> None:
        bundle = io.BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("manifest.json", "{}")
            archive.writestr("../evil.py", "")
        with pytest.raises(plugins.PluginError, match="unsafe"):
            sources._extract(bundle.getvalue(), DOMAIN, tmp_path / "code")  # noqa: SLF001
        assert not (tmp_path / "evil.py").exists()


@pytest.mark.enable_socket
class TestFetching:
    """``GITHUB_TOKEN`` goes to the host asked for, and no further (#21)."""

    @pytest.fixture
    def servers(self) -> Iterator[tuple[str, str, dict[str, str | None]]]:
        """Two local servers: the first redirects, the second receives.

        Yields:
            Their base URLs and the ``Authorization`` each path received.
        """
        seen: dict[str, str | None] = {}
        other: list[str] = []

        class Origin(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen[f"origin{self.path}"] = self.headers.get("Authorization")
                if self.path == "/elsewhere":
                    self.send_response(302)
                    self.send_header("Location", f"{other[0]}/asset")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"origin")

            def log_message(self, *_args) -> None:
                pass

        class Elsewhere(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen[f"elsewhere{self.path}"] = self.headers.get("Authorization")
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"asset")

            def log_message(self, *_args) -> None:
                pass

        origin = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        elsewhere = ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
        other.append(f"http://127.0.0.1:{elsewhere.server_port}")
        threads = [
            threading.Thread(target=server.serve_forever, daemon=True)
            for server in (origin, elsewhere)
        ]
        for thread in threads:
            thread.start()
        try:
            yield f"http://127.0.0.1:{origin.server_port}", other[0], seen
        finally:
            for server in (origin, elsewhere):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join()

    def test_a_redirect_to_another_host_drops_the_token(
        self, servers, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        origin, _elsewhere, seen = servers
        monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
        body = sources._request(f"{origin}/elsewhere")  # noqa: SLF001
        assert body == b"asset"
        assert seen["origin/elsewhere"] == "Bearer secret-token"
        assert seen["elsewhere/asset"] is None

    @pytest.mark.parametrize(
        ("location", "keeps"),
        [
            ("https://api.github.com/repos/o/r/releases/1", True),
            ("https://codeload.github.com/o/r/legacy.zip/refs/tags/1", True),
            ("https://release-assets.githubusercontent.com/a/r/1", True),
            ("http://codeload.github.com/o/r/legacy.zip/refs/tags/1", False),
            ("https://github.com.evil.example/r/1", False),
            ("https://evilgithub.com/r/1", False),
            ("https://githubusercontent.com.evil.example/r/1", False),
            ("http://127.0.0.1:8000/r/1", False),
        ],
    )
    def test_where_the_token_goes_after_a_redirect(
        self, location: str, keeps: bool
    ) -> None:
        """GitHub's own hosts over HTTPS keep it; anything else loses it."""
        request = urllib.request.Request(
            "https://api.github.com/repos/o/r/releases/latest",
            headers={"Authorization": "Bearer secret-token"},
        )
        redirected = sources._TokenStaysHome().redirect_request(  # noqa: SLF001
            request,
            io.BytesIO(),
            302,
            "Found",
            HTTPMessage(),
            location,
        )
        assert redirected is not None
        assert redirected.full_url == location
        assert redirected.has_header("Authorization") is keeps

    def test_without_a_token_nothing_is_sent(
        self, servers, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        origin, _elsewhere, seen = servers
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        assert sources._request(f"{origin}/elsewhere") == b"asset"  # noqa: SLF001
        assert seen["origin/elsewhere"] is None
        assert seen["elsewhere/asset"] is None

    def test_a_redirect_off_https_drops_the_token(self) -> None:
        """A redirect to plain HTTP would send the token in clear."""
        request = urllib.request.Request(
            "https://api.github.com/repos/o/r/releases/latest",
            headers={"Authorization": "Bearer secret-token"},
        )
        redirected = sources._TokenStaysHome().redirect_request(  # noqa: SLF001
            request,
            io.BytesIO(),
            302,
            "Found",
            HTTPMessage(),
            "http://api.github.com/repos/o/r/releases/latest",
        )
        assert redirected is not None
        assert not redirected.has_header("Authorization")


class TestSections:
    """Sections from the house and from plugins are merged, not replaced."""

    @staticmethod
    def _flagged(name: str, config: dict) -> plugins.Plugin:
        class Adds(plugins.Plugin):
            part = True

            def configure(self, context):
                return plugins.Configured(config=config)

        Adds.name = name
        return Adds()

    def _build(self, tmp_path, *added):
        # The harness's own household part, then the plugins under test.
        base = plugins.BuildContext(
            config_dir=tmp_path,
            profile=get_profile("family"),
            code_dir=tmp_path / "custom_components",
            time_zone="UTC",
        )
        builtins = [*plugins.parts(["household"]), *added]
        setup = build.configure(base, builtins, [])
        build.write_configuration(base, setup, port=8123, frontend=False)
        text = (tmp_path / "configuration.yaml").read_text(encoding="utf-8")
        return yaml.safe_load(text)

    def test_a_plugins_helper_sits_beside_the_houses(self, tmp_path) -> None:
        config = self._build(
            tmp_path,
            self._flagged(
                "flag",
                {
                    "input_boolean": {"my_flag": {"name": "Mine"}},
                    "logger": {"logs": {"custom_components.mine": "debug"}},
                    "template": [{"sensor": [{"name": "Mine", "state": "1"}]}],
                },
            ),
        )

        helpers = config["input_boolean"]
        assert "my_flag" in helpers
        assert any(key.startswith("mock_") for key in helpers), "the house's helpers"
        assert "custom_components.mine" in config["logger"]["logs"]
        assert config["logger"]["default"] == "warning"
        assert len(config["template"]) >= 2, "its template entry joined the house's"

    def test_two_plugins_both_keep_their_helpers(self, tmp_path) -> None:
        config = self._build(
            tmp_path,
            self._flagged("one", {"input_boolean": {"one": {"name": "One"}}}),
            self._flagged("two", {"input_boolean": {"two": {"name": "Two"}}}),
        )

        assert {"one", "two"} <= set(config["input_boolean"])

    def test_a_clashing_key_fails_the_build_naming_it(self, tmp_path) -> None:
        with pytest.raises(instance_module.InstanceError, match="input_boolean.x"):
            self._build(
                tmp_path,
                self._flagged("one", {"input_boolean": {"x": {"name": "A"}}}),
                self._flagged("two", {"input_boolean": {"x": {"name": "B"}}}),
            )

    def test_a_plugin_cannot_change_the_harnesss_own_settings(self, tmp_path) -> None:
        with pytest.raises(instance_module.InstanceError, match="homeassistant.name"):
            self._build(
                tmp_path,
                self._flagged("rename", {"homeassistant": {"name": "Mine"}}),
            )


def test_merging_agrees_with_itself() -> None:
    into: dict = {"a": {"b": 1}, "c": [1]}
    sections.merge(into, {"a": {"b": 1, "d": 2}, "c": [2]})
    assert into == {"a": {"b": 1, "d": 2}, "c": [1, 2]}
    with pytest.raises(sections.SectionError, match="a.b is set twice by me"):
        sections.merge(into, {"a": {"b": 9}}, who="me")


class TestBrokenSetups:
    """A broken plugin, pyproject.toml or profile file doesn't stop every command."""

    @staticmethod
    def _project(tmp_path: Path, pyproject: str = "", **files: str) -> Path:
        (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
        for name, text in files.items():
            target = tmp_path / name.replace("__", "/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return tmp_path

    def test_a_plugin_that_fails_to_import_is_named_and_left_out(
        self, tmp_path
    ) -> None:
        project = self._project(
            tmp_path,
            '[tool.harness.plugins]\nbroken = "broken.py:plugin"\n',
            **{"broken.py": "def (:\n"},
        )
        problems: list[str] = []
        found = plugins.available(project, problems=problems)

        assert "aod" in found
        assert "broken" not in found
        (problem,) = problems
        assert "plugin 'broken' ('" in problem
        assert "SyntaxError" in problem

    def test_without_asking_to_skip_it_still_raises(self, tmp_path) -> None:
        project = self._project(
            tmp_path,
            '[tool.harness.plugins]\nbroken = "broken.py:plugin"\n',
            **{"broken.py": "raise RuntimeError('boom')\n"},
        )
        with pytest.raises(plugins.PluginError, match="plugin 'broken'.*boom"):
            plugins.available(project)

    @pytest.mark.parametrize(
        ("pyproject", "message"),
        [
            ("[tool.harness\n", "can't read it"),
            (
                '[tool.harness]\nplugins = ["a"]\n',
                r"\[tool.harness.plugins\] must be a table",
            ),
            ("[tool.harness]\nplugins = { a = 3 }\n", "must be a table"),
            ('[tool.harness]\nintegrations = "aod"\n', "integrations must be a list"),
            ('tool = { harness = "x" }\n', r"\[tool.harness\] must be a table"),
        ],
    )
    def test_a_malformed_pyproject_is_one_clear_error(
        self, tmp_path, pyproject: str, message: str
    ) -> None:
        project = self._project(tmp_path, pyproject)
        with pytest.raises(plugins.PluginError, match=message):
            plugins.project_config(project)
        problems: list[str] = []
        found = plugins.available(project, problems=problems)
        assert "aod" in found, "the bundled plugins still load"
        assert len(problems) == 1

    def test_a_bad_profile_file_is_skipped_and_the_rest_load(self, tmp_path) -> None:
        good = REPO_ROOT / "profiles" / "family.yaml"
        if not good.is_file():
            good = next((REPO_ROOT / "harness").rglob("couple.yaml"))
        folder = tmp_path / "profiles"
        folder.mkdir()
        (folder / "bad.yaml").write_text("name: [\n", encoding="utf-8")
        (folder / "mine.yaml").write_text(
            good.read_text(encoding="utf-8").replace(
                f"name: {good.stem}", "name: mine", 1
            ),
            encoding="utf-8",
        )
        problems: list[str] = []
        found = load_directory(folder, problems=problems)

        assert "mine" in found
        (problem,) = problems
        assert "bad.yaml" in problem
        with pytest.raises(ProfileError):
            load_directory(folder)

    def test_help_still_works_with_a_broken_plugin_and_profile(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        self._project(
            tmp_path,
            '[tool.harness.plugins]\nbroken = "broken.py:plugin"\n',
            **{"broken.py": "def (:\n", "profiles__bad.yaml": "name: [\n"},
        )
        monkeypatch.chdir(tmp_path)

        with pytest.raises(SystemExit) as stopped:
            cli.main(["--help"])
        out = capsys.readouterr()
        assert stopped.value.code == 0
        assert "plugin 'broken'" in out.err
        assert "bad.yaml" in out.err
        assert "(left out)" in out.err
        assert "usage:" in out.out
        # And a command that needs nothing of them runs.
        assert cli.main(["profiles"]) == 0


class TestPluginRules:
    """What a third-party plugin has to get right, checked rather than assumed."""

    @staticmethod
    def _project(tmp_path: Path, plugin_source: str) -> Path:
        (tmp_path / "mine.py").write_text(plugin_source, encoding="utf-8")
        (tmp_path / "pyproject.toml").write_text(
            '[tool.harness.plugins]\nmine = "mine.py:plugin"\n', encoding="utf-8"
        )
        return tmp_path

    def test_every_bundled_plugin_is_named_by_its_key(self) -> None:
        found = plugins.available(Path("/nonexistent"))
        assert {key: plugin.name for key, plugin in found.items()} == {
            key: key for key in found
        }

    def test_a_plugin_named_otherwise_than_its_key_is_refused(self, tmp_path) -> None:
        project = self._project(
            tmp_path,
            "from harness.plugins import Plugin\n"
            "class P(Plugin):\n    name = 'other'\n"
            "plugin = P()\n",
        )
        with pytest.raises(plugins.PluginError, match="'other'.*set name = 'mine'"):
            plugins.available(project)

    def test_a_plugin_with_no_name_is_called_by_its_key(self, tmp_path) -> None:
        project = self._project(
            tmp_path,
            "from harness.plugins import Plugin\nplugin = Plugin()\n",
        )
        assert plugins.available(project)["mine"].name == "mine"

    def test_part_is_only_for_the_harness_own_parts(self, tmp_path) -> None:
        project = self._project(
            tmp_path,
            "from harness.plugins import Plugin\n"
            "class P(Plugin):\n    name = 'mine'\n    part = True\n"
            "plugin = P()\n",
        )
        with pytest.raises(plugins.PluginError, match="part = True"):
            plugins.available(project)

    def test_a_bundled_part_cannot_be_replaced(self, tmp_path) -> None:
        (tmp_path / "pyproject.toml").write_text(
            '[tool.harness.plugins]\nhousehold = "mine.py:plugin"\n', encoding="utf-8"
        )
        (tmp_path / "mine.py").write_text(
            "from harness.plugins import Plugin\n"
            "class P(Plugin):\n    name = 'household'\n    part = True\n"
            "plugin = P()\n",
            encoding="utf-8",
        )
        with pytest.raises(plugins.PluginError, match="part = True"):
            plugins.available(tmp_path)

    def test_a_plugin_cannot_overwrite_the_harness_notes(self, tmp_path) -> None:
        class Noisy(plugins.Plugin):
            name = "noisy"
            domain = "noisy"

            def configure(self, context):
                return plugins.Configured(meta={"version": "nonsense", "mine": 1})

        local = tmp_path / "code"
        local.mkdir()
        (local / "manifest.json").write_text('{"domain": "noisy", "version": "1"}')
        base = plugins.BuildContext(
            config_dir=tmp_path / "inst",
            profile=None,
            code_dir=tmp_path / "inst" / "custom_components",
        )
        (tmp_path / "inst").mkdir()
        setup = build.configure(
            base, [], [(Noisy(), sources.Source(sources.LOCAL, str(local)))]
        )
        notes = setup.installed["noisy"]
        assert notes["version"] != "nonsense"
        assert notes["mine"] == 1


class TestHouseFromAPlugin:
    """An instance of a plugin's house opens from anywhere its project is."""

    def test_the_project_is_found_again_from_elsewhere(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        project = tmp_path / "proj"
        project.mkdir()
        (project / "pyproject.toml").write_text(
            '[tool.harness.plugins]\nmine = "mine.py:plugin"\n', encoding="utf-8"
        )
        (project / "mine.py").write_text(
            "from harness.plugins import Plugin\n"
            "from harness.profiles import get_profile\n"
            "from dataclasses import replace\n"
            "class P(Plugin):\n"
            "    name = 'mine'\n"
            "    def profiles(self):\n"
            "        return [replace(get_profile('couple'), name='plugin-house')]\n"
            "plugin = P()\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(project)
        PROFILES.pop("plugin-house", None)
        plugins.register_profiles(plugins.available(project))
        built = instance_module.Instance.create(
            tmp_path / "inst",
            profile_name="plugin-house",
            days=0,
            seed=1,
            time_zone="UTC",
            port=8123,
            frontend=False,
        )
        assert built.meta["project"] == str(project.resolve())

        # Somewhere else, with the house not registered: it is found through
        # the project that built it.
        PROFILES.pop("plugin-house", None)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        reopened = instance_module.Instance.load(tmp_path / "inst")
        assert reopened.profile.name == "plugin-house"
        PROFILES.pop("plugin-house", None)

    def test_with_the_project_gone_it_says_where_to_run_from(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        built = instance_module.Instance.create(
            tmp_path / "inst",
            profile_name="couple",
            days=0,
            seed=1,
            time_zone="UTC",
            port=8123,
            frontend=False,
        )
        built.meta["profile"] = "vanished-house"
        built.meta["project"] = str(tmp_path / "gone")
        built.save()
        monkeypatch.chdir(tmp_path)
        with pytest.raises(
            instance_module.InstanceError, match="vanished-house.*run the harness from"
        ):
            _ = instance_module.Instance.load(tmp_path / "inst").profile


EXAMPLE = REPO_ROOT / "examples" / "hello-occupancy"


class TestTheExample:
    """The worked example in the plugin guide keeps working."""

    def test_its_plugin_loads_through_its_own_pyproject(self) -> None:
        found = plugins.available(EXAMPLE)
        assert "hello" in found
        assert found["hello"].name == "hello"
        assert plugins.default_integrations(EXAMPLE) == ["hello"]
        assert found["hello"].local_path(EXAMPLE) == (
            EXAMPLE / "custom_components" / "hello_occupancy"
        )

    @pytest.mark.parametrize("profile", sorted(PROFILES))
    def test_it_seeds_an_entry_for_every_bundled_house(
        self, profile: str, tmp_path
    ) -> None:
        plugin = plugins.available(EXAMPLE)["hello"]
        context = plugins.BuildContext(
            config_dir=tmp_path,
            profile=get_profile(profile),
            code_dir=tmp_path / "custom_components",
        )

        configured = plugin.configure(context)

        (entry,) = configured.entries
        areas = entry["data"]["areas"]
        assert all(motion for motion in areas.values())
        assert all(
            entity.startswith("binary_sensor.") and "_motion_" in entity
            for motion in areas.values()
            for entity in motion
        )
        assert (
            plugin.occupancy_entity("kitchen") == "binary_sensor.kitchen_hello_occupied"
        )

    def test_the_integration_ships_what_home_assistant_needs(self) -> None:
        code = EXAMPLE / "custom_components" / "hello_occupancy"
        manifest = json.loads((code / "manifest.json").read_text())
        assert manifest["domain"] == "hello_occupancy"
        # An entry can't be set up without a flow, so the manifest says it has one.
        assert manifest["config_flow"] is True
        assert (code / "config_flow.py").is_file()


class TestACheckoutWithItsOwnCustomComponents:
    def test_a_namespace_package_gets_the_instances_code_first(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A checkout's ``custom_components`` has no ``__init__.py``.

        That makes it a namespace package with a read-only path, and running
        from one crashed the backfill (``no attribute 'insert'``).
        """
        from harness import backfill  # noqa: PLC0415

        checkout = tmp_path / "checkout"
        (checkout / "custom_components" / "mine").mkdir(parents=True)
        instance = tmp_path / "inst"
        (instance / "custom_components").mkdir(parents=True)
        monkeypatch.syspath_prepend(str(checkout))
        monkeypatch.delitem(sys.modules, "custom_components", raising=False)
        try:
            import custom_components  # noqa: PLC0415

            assert not hasattr(custom_components.__path__, "insert")

            backfill._use_instance_code(instance)  # noqa: SLF001

            assert list(custom_components.__path__)[0] == str(
                (instance / "custom_components").absolute()
            )
            assert str(checkout / "custom_components") in list(
                custom_components.__path__
            )
        finally:
            sys.modules.pop("custom_components", None)
