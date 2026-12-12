"""Tests for plugins, sources and the bundled ``aod`` plugin."""

from __future__ import annotations

import ast
import io
from pathlib import Path
import zipfile

import pytest

from harness import instance as instance_module, plugins, sources
from harness.plugins import aod
from harness.profiles import CHANNELS, PROFILES, get_profile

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
