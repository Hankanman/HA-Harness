"""``harness scaffold``: what it writes, how it asks, and that the result works."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from harness import cli, plugins, scaffold
from harness.plugins import BuildContext
from harness.profiles import PROFILES, get_profile

COMBOS = [
    {"behaviour": "occupancy"},
    {"behaviour": "occupancy", "options_flow": True, "tests": False, "ci": False},
    {"behaviour": "blank", "platforms": ["sensor"]},
    {
        "behaviour": "blank",
        "platforms": ["sensor", "binary_sensor", "switch"],
        "options_flow": True,
    },
    {"behaviour": "blank", "platforms": ["switch"], "hacs": False, "license": "none"},
]


def _spec(**kw: object) -> scaffold.Spec:
    return scaffold.Spec(domain="my_thing", github="me", **kw)  # type: ignore[arg-type]


class TestWhatItWrites:
    @pytest.mark.parametrize("options", COMBOS)
    def test_everything_it_writes_is_valid(self, options: dict) -> None:
        files = scaffold.render(_spec(**options))
        assert "custom_components/my_thing/manifest.json" in files
        for path, text in files.items():
            if path.endswith(".py"):
                ast.parse(text, path)
            if path.endswith(".json"):
                json.loads(text)
            assert "{{" not in text, f"an unfilled placeholder in {path}"

    def test_the_manifest_is_a_custom_integrations(self) -> None:
        manifest = json.loads(
            scaffold.render(_spec())["custom_components/my_thing/manifest.json"]
        )
        assert manifest["domain"] == "my_thing"
        assert manifest["version"]  # a custom integration needs one
        assert manifest["config_flow"] is True
        assert manifest["codeowners"] == ["@me"]

    def test_each_platform_asked_for_gets_a_file_and_is_listed(self) -> None:
        files = scaffold.render(
            _spec(behaviour="blank", platforms=["sensor", "switch"])
        )
        assert "custom_components/my_thing/sensor.py" in files
        assert "custom_components/my_thing/switch.py" in files
        assert "custom_components/my_thing/binary_sensor.py" not in files
        assert '["sensor", "switch"]' in files["custom_components/my_thing/const.py"]

    def test_the_options_are_honoured(self) -> None:
        plain = scaffold.render(
            _spec(options_flow=False, tests=False, ci=False, hacs=False, license="none")
        )
        for gone in (
            "tests/test_plugin.py",
            ".github/workflows/harness.yml",
            "hacs.json",
            "LICENSE",
        ):
            assert gone not in plain
        assert "OptionsFlow" not in plain["custom_components/my_thing/config_flow.py"]
        full = scaffold.render(_spec(options_flow=True))
        assert "OptionsFlow" in full["custom_components/my_thing/config_flow.py"]
        assert "_reload" in full["custom_components/my_thing/__init__.py"]
        assert '"options"' in full["custom_components/my_thing/translations/en.json"]

    def test_only_the_occupancy_start_can_be_scored(self) -> None:
        assert "occupancy_entity" in scaffold.render(_spec())["harness_plugin.py"]
        blank = scaffold.render(_spec(behaviour="blank"))["harness_plugin.py"]
        assert "occupancy_entity" not in blank

    @pytest.mark.parametrize("bad", ["My Thing", "1thing", "my-thing", "", "Thing"])
    def test_a_domain_that_cannot_be_one_is_refused(self, bad: str) -> None:
        with pytest.raises(scaffold.ScaffoldError, match="can't be a domain"):
            scaffold.Spec(domain=bad)

    def test_an_unknown_platform_is_refused(self) -> None:
        with pytest.raises(scaffold.ScaffoldError, match="no platform 'light'"):
            scaffold.Spec(domain="x", behaviour="blank", platforms=["light"])

    def test_it_does_not_write_into_a_directory_that_has_things_in_it(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "mine.txt").write_text("keep")
        with pytest.raises(scaffold.ScaffoldError, match="isn't empty"):
            scaffold.write(_spec(), tmp_path)
        scaffold.write(_spec(), tmp_path, force=True)
        assert (tmp_path / "mine.txt").read_text() == "keep"


class TestTheResultWorksWithTheHarness:
    @pytest.mark.parametrize("options", COMBOS)
    def test_its_plugin_loads_and_seeds_an_entry_for_every_house(
        self, options: dict, tmp_path: Path
    ) -> None:
        scaffold.write(_spec(**options), tmp_path)
        found = plugins.available(tmp_path)
        plugin = found["my_thing"]
        assert plugins.default_integrations(tmp_path) == ["my_thing"]
        assert (
            plugin.local_path(tmp_path) == tmp_path / "custom_components" / "my_thing"
        )
        for name in PROFILES:
            context = BuildContext(
                config_dir=tmp_path / "inst",
                profile=get_profile(name),
                code_dir=tmp_path / "inst" / "cc",
            )
            (entry,) = plugin.configure(context).entries
            assert entry["domain"] == "my_thing"
            if options["behaviour"] == "occupancy":
                assert entry["data"]["areas"], name

    def test_the_occupancy_entity_names_what_the_integration_creates(
        self, tmp_path: Path
    ) -> None:
        scaffold.write(_spec(), tmp_path)
        plugin = plugins.available(tmp_path)["my_thing"]
        entity = plugin.occupancy_entity("kitchen")
        # binary_sensor.<area>_<slug of "<name> Occupied">, as HA derives it.
        assert entity == "binary_sensor.kitchen_my_thing_occupied"
        source = (tmp_path / "custom_components/my_thing/binary_sensor.py").read_text()
        assert "f\"{slug.replace('_', ' ').title()} My Thing Occupied\"" in source


class TestAsking:
    @staticmethod
    def _answers(*answers: str):
        queue = list(answers)
        return lambda _prompt: queue.pop(0)

    def test_flags_skip_their_questions_and_the_rest_are_asked(self) -> None:
        asked: list[str] = []

        def ask(prompt: str) -> str:
            asked.append(prompt)
            return ""

        spec = scaffold.ask_spec(
            "my_thing",
            {"name": "Mine", "behaviour": "occupancy"},
            ask=ask,
            interactive=True,
        )
        assert spec.name == "Mine"
        assert not any("Name people see" in q or "start as" in q for q in asked)
        assert any("options flow" in q for q in asked)

    def test_a_guided_run_builds_the_spec_from_the_answers(self) -> None:
        spec = scaffold.ask_spec(
            None,
            {},
            ask=self._answers(
                "bad domain!",  # refused, asked again
                "garden_gate",
                "Garden Gate",
                "me",
                "2",  # blank, by number
                "sensor, switch",
                "y",  # options flow
                "n",  # tests
                "",  # ci: default yes
                "n",  # hacs
                "none",  # licence, by name
            ),
            interactive=True,
        )
        assert (spec.domain, spec.name, spec.github) == (
            "garden_gate",
            "Garden Gate",
            "me",
        )
        assert spec.behaviour == "blank"
        assert spec.platforms == ["sensor", "switch"]
        assert (spec.options_flow, spec.tests, spec.ci, spec.hacs, spec.license) == (
            True,
            False,
            True,
            False,
            "none",
        )

    def test_not_interactive_it_uses_the_defaults(self) -> None:
        spec = scaffold.ask_spec(
            "my_thing", {}, ask=lambda _p: pytest.fail("asked"), interactive=False
        )
        assert spec.behaviour == "occupancy"
        assert (spec.tests, spec.ci, spec.hacs, spec.options_flow) == (
            True,
            True,
            True,
            False,
        )

    def test_not_interactive_it_needs_a_domain(self) -> None:
        with pytest.raises(
            scaffold.ScaffoldError, match="give the integration's domain"
        ):
            scaffold.ask_spec(None, {}, ask=lambda _p: "", interactive=False)

    def test_a_blank_start_is_asked_for_its_platforms(self) -> None:
        spec = scaffold.ask_spec(
            "x",
            {
                "behaviour": "blank",
                "options_flow": False,
                "tests": False,
                "ci": False,
                "hacs": False,
                "license": "none",
                "name": "X",
                "github": "me",
            },
            ask=self._answers("light", "switch"),
            interactive=True,
        )
        assert spec.platforms == ["switch"]


class TestTheCommand:
    def test_a_one_liner_writes_the_integration(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.chdir(tmp_path)

        assert cli.main(["scaffold", "garden_gate", "--yes", "--github", "me"]) == 0

        assert (
            tmp_path
            / "garden-gate"
            / "custom_components"
            / "garden_gate"
            / "manifest.json"
        ).is_file()
        out = capsys.readouterr().out
        assert "uvx ha-harness new" in out

    def test_flags_choose_the_options(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        code = cli.main(
            [
                "scaffold",
                "gate",
                "--yes",
                "--behaviour",
                "blank",
                "--platform",
                "switch",
                "--platform",
                "sensor",
                "--no-tests",
                "--no-ci",
                "--no-hacs",
                "--license",
                "none",
                "--options-flow",
                "--dir",
                "out",
                "--name",
                "The Gate",
            ]
        )
        assert code == 0
        out = tmp_path / "out"
        assert (out / "custom_components/gate/switch.py").is_file()
        assert not (out / "tests").exists()
        assert not (out / "LICENSE").exists()
        assert (
            json.loads((out / "custom_components/gate/manifest.json").read_text())[
                "name"
            ]
            == "The Gate"
        )

    def test_a_bad_domain_is_a_message_not_a_traceback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert cli.main(["scaffold", "Bad Name", "--yes"]) == 2
        assert "can't be a domain" in capsys.readouterr().err
        assert not list(tmp_path.iterdir())

    def test_a_directory_in_use_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "gate").mkdir()
        (tmp_path / "gate" / "x").write_text("1")
        assert cli.main(["scaffold", "gate", "--yes"]) == 2
        assert "isn't empty" in capsys.readouterr().err
