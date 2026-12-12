"""Start a new custom integration, already wired for the harness.

``harness scaffold`` asks a few questions (or takes them as flags) and writes a
working integration in the shape a custom integration has: the code under
``custom_components/<domain>/``, a config flow, and the plugin that tells the
harness how to set it up for a house, so ``harness new`` runs it straight away.

Home Assistant's own ``script.scaffold`` makes *core* integrations and needs a
core checkout. This makes *custom* ones, with nothing to download but the
harness itself: ``uvx ha-harness scaffold``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
import re
import shutil
import subprocess
from typing import cast

TEMPLATES = Path(__file__).resolve().parent / "templates"

#: What the starter integration does.
BEHAVIOURS = {
    "occupancy": "an occupancy sensor per area that follows its motion sensors "
    "(something to score straight away)",
    "blank": "placeholder entities of the platforms you choose (start from nothing)",
}
#: The platforms a blank integration can have.
PLATFORMS = ("sensor", "binary_sensor", "switch")
LICENSES = {"mit": "MIT", "none": "none (all rights reserved)"}

_DOMAIN = re.compile(r"[a-z][a-z0-9_]*")


class ScaffoldError(RuntimeError):
    """The integration can't be made as asked."""


@dataclass(slots=True)
class Spec:
    """What to generate.

    Attributes:
        domain: The integration's Home Assistant domain (also the plugin's name).
        name: What people see.
        github: The GitHub handle that owns it (manifest codeowner, README links).
        behaviour: One of ``BEHAVIOURS``.
        platforms: The entity platforms, for a blank integration.
        options_flow: Whether to include an options flow.
        tests: Whether to include tests of the plugin.
        ci: Whether to include a GitHub Actions workflow that runs the harness.
        hacs: Whether to make it installable through HACS.
        license: One of ``LICENSES``.
    """

    domain: str
    name: str = ""
    github: str = "your-github-handle"
    behaviour: str = "occupancy"
    platforms: list[str] = field(default_factory=list)
    options_flow: bool = False
    tests: bool = True
    ci: bool = True
    hacs: bool = True
    license: str = "mit"

    def __post_init__(self) -> None:
        """Check it and fill in what follows from it."""
        if not _DOMAIN.fullmatch(self.domain):
            raise ScaffoldError(
                f"{self.domain!r} can't be a domain: lower-case letters, digits "
                "and _, starting with a letter"
            )
        if self.behaviour not in BEHAVIOURS:
            raise ScaffoldError(f"behaviour is one of {', '.join(BEHAVIOURS)}")
        if self.license not in LICENSES:
            raise ScaffoldError(f"license is one of {', '.join(LICENSES)}")
        if not self.name:
            self.name = self.domain.replace("_", " ").title()
        if self.behaviour == "occupancy":
            self.platforms = ["binary_sensor"]
        else:
            self.platforms = self.platforms or ["sensor"]
            bad = [p for p in self.platforms if p not in PLATFORMS]
            if bad:
                raise ScaffoldError(
                    f"no platform {bad[0]!r} (choose from {', '.join(PLATFORMS)})"
                )

    @property
    def repo(self) -> str:
        """The suggested repository name."""
        return self.domain.replace("_", "-")

    @property
    def class_name(self) -> str:
        """The domain in CamelCase, for class names."""
        return "".join(part.title() for part in self.domain.split("_"))


def _fill(text: str, values: dict[str, str]) -> str:
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def _template(name: str, values: dict[str, str]) -> str:
    return _fill((TEMPLATES / name).read_text(encoding="utf-8"), values)


def render(spec: Spec) -> dict[str, str]:
    """Every file to write, as ``{relative path: contents}``.

    Args:
        spec: What to generate.

    Returns:
        The files.
    """
    occupancy = spec.behaviour == "occupancy"
    entity_title = f"{spec.name} Occupied"
    suffix = re.sub(r"[^a-z0-9]+", "_", entity_title.lower()).strip("_")
    values = {
        "domain": spec.domain,
        "name": spec.name,
        "github": spec.github,
        "repo": spec.repo,
        "short": spec.domain,
        "class_name": spec.class_name,
        "platforms": ", ".join(f'"{p}"' for p in spec.platforms),
        "entity_title": entity_title,
        "slug_suffix": suffix,
        "entry_data": '{"areas": {}}' if occupancy else "{}",
        "reload_listener": (
            "    entry.async_on_unload(entry.add_update_listener(_reload))\n"
            if spec.options_flow
            else ""
        ),
        "reload_function": (
            "\n\nasync def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:\n"
            '    """Reload when the options change."""\n'
            "    await hass.config_entries.async_reload(entry.entry_id)\n"
            if spec.options_flow
            else ""
        ),
        "options_imports": (
            "from homeassistant.config_entries import ConfigEntry, OptionsFlow\n"
            "from homeassistant.core import callback\n"
            "import voluptuous as vol\n"
            if spec.options_flow
            else ""
        ),
        "options_strings": (
            ',\n  "options": {\n    "step": {\n      "init": {\n'
            '        "title": "Options",\n        "data": {"verbose": "Verbose"}\n'
            "      }\n    }\n  }"
            if spec.options_flow
            else ""
        ),
        "github_line": (
            f'    github = "{spec.github}/{spec.repo}"  '
            "# where its releases are published, for @latest and @<tag>\n"
        ),
    }
    values["options_flow"] = (
        _fill((TEMPLATES / "options_flow.tmpl").read_text("utf-8"), values)
        if spec.options_flow
        else ""
    )
    if occupancy:
        values["plugin_imports"] = "from harness.profiles import area_entities\n"
        values["configure_body"] = (
            "        assert context.profile is not None  # the household part gives us a house\n"
            "        motion = {\n"
            '            area.slug: area_entities(area).get("motion", [])\n'
            "            for area in context.profile.areas\n"
            "        }\n"
            '        data = {"areas": {slug: ids for slug, ids in motion.items() if ids}}'
        )
        values["occupancy_hook"] = (
            "\n    def occupancy_entity(self, area_slug: str) -> str | None:\n"
            '        """The entity `harness score` grades for an area."""\n'
            f'        return f"binary_sensor.{{area_slug}}_{suffix}"\n'
        )
        values["score_step"] = (
            "      - name: Score it against what the harness knows\n"
            "        run: uvx --from ha-harness harness score --name ci\n"
        )
        values["score_line"] = (
            "uvx ha-harness score --name demo             "
            "# grade it against what really happened\n"
        )
    else:
        values["plugin_imports"] = ""
        values["configure_body"] = "        data: dict[str, Any] = {}"
        values["occupancy_hook"] = ""
        values["score_step"] = ""
        values["score_line"] = ""

    rows: list[str] = []
    if spec.tests:
        rows.append(
            "| `tests/` | Tests that the plugin seeds a valid entry for every house. |"
        )
    if spec.ci:
        rows.append(
            "| `.github/workflows/harness.yml` | Runs the harness on every push. |"
        )
    if spec.hacs:
        rows.append("| `hacs.json` | Makes it installable through HACS. |")
    values["readme_rows"] = "\n".join(rows) + ("\n" if rows else "")
    values["install"] = (
        "Add this repository to [HACS](https://hacs.xyz) as a custom repository "
        "(type: Integration), or copy `custom_components/"
        f"{spec.domain}` into your Home Assistant `custom_components` folder."
        if spec.hacs
        else f"Copy `custom_components/{spec.domain}` into your Home Assistant "
        "`custom_components` folder."
    )

    code = f"custom_components/{spec.domain}"
    files: dict[str, str] = {
        f"{code}/__init__.py": _template("__init__.py.tmpl", values),
        f"{code}/const.py": _template("const.py.tmpl", values),
        f"{code}/manifest.json": _template("manifest.json.tmpl", values),
        f"{code}/config_flow.py": _template("config_flow.py.tmpl", values),
        f"{code}/translations/en.json": _template("strings.json.tmpl", values),
        "harness_plugin.py": _template("harness_plugin.py.tmpl", values),
        "pyproject.toml": _template("pyproject.toml.tmpl", values),
        "README.md": _template("README.md.tmpl", values),
        ".gitignore": "instances/\n__pycache__/\n.venv/\ndist/\n",
    }
    for platform in spec.platforms:
        source = (
            "binary_sensor_occupancy.py.tmpl"
            if occupancy
            else "binary_sensor_blank.py.tmpl"
            if platform == "binary_sensor"
            else f"{platform}.py.tmpl"
        )
        files[f"{code}/{platform}.py"] = _template(source, values)
    if spec.tests:
        files["tests/test_plugin.py"] = _template("test_plugin.py.tmpl", values)
    if spec.ci:
        files[".github/workflows/harness.yml"] = _template("harness.yml.tmpl", values)
    if spec.hacs:
        files["hacs.json"] = (
            f'{{\n  "name": "{spec.name}",\n  "render_readme": true\n}}\n'
        )
    if spec.license == "mit":
        files["LICENSE"] = _mit(spec)
    return files


def _mit(spec: Spec) -> str:
    return (
        "MIT License\n\n"
        f"Copyright (c) {date.today().year} {spec.github}\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        'of this software and associated documentation files (the "Software"), to deal\n'
        "in the Software without restriction, including without limitation the rights\n"
        "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
        "copies of the Software, and to permit persons to whom the Software is\n"
        "furnished to do so, subject to the following conditions:\n\n"
        "The above copyright notice and this permission notice shall be included in all\n"
        "copies or substantial portions of the Software.\n\n"
        'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\n'
        "IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\n"
        "FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE\n"
        "AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER\n"
        "LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,\n"
        "OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\n"
        "SOFTWARE.\n"
    )


def write(
    spec: Spec, target: Path, *, force: bool = False, git: bool = False
) -> list[Path]:
    """Write the integration into ``target``.

    Args:
        spec: What to generate.
        target: The directory; made if needed.
        force: Allow a directory that already has something in it (nothing
            already there is overwritten unless the scaffold writes that file).
        git: Run ``git init`` there afterwards.

    Returns:
        The files written.

    Raises:
        ScaffoldError: If the directory has files in it and ``force`` isn't set.
    """
    if target.exists() and any(target.iterdir()) and not force:
        raise ScaffoldError(
            f"{target} isn't empty; choose another directory or pass --force"
        )
    written: list[Path] = []
    for relative, text in render(spec).items():
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(text, encoding="utf-8")
        written.append(path)
    if git and shutil.which("git") and not (target / ".git").exists():
        _ = subprocess.run(
            ["git", "init", "-q", str(target)], check=False, capture_output=True
        )
    return written


# -- asking ---------------------------------------------------------------

Ask = Callable[[str], str]


def _ask_text(ask: Ask, question: str, default: str) -> str:
    answer = ask(f"{question} [{default}]: ").strip()
    return answer or default


def _ask_yes(ask: Ask, question: str, default: bool) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        answer = ask(f"{question} [{hint}]: ").strip().lower()
        if not answer:
            return default
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False
        print("  please answer y or n")


def _ask_choice(ask: Ask, question: str, options: dict[str, str], default: str) -> str:
    keys = list(options)
    print(question)
    for number, key in enumerate(keys, start=1):
        print(f"  {number}) {key}: {options[key]}")
    while True:
        answer = ask(f"Choose [{keys.index(default) + 1}]: ").strip().lower()
        if not answer:
            return default
        if answer in options:
            return answer
        if answer.isdigit() and 1 <= int(answer) <= len(keys):
            return keys[int(answer) - 1]
        print(f"  a number from 1 to {len(keys)}, or a name")


def _ask_many(
    ask: Ask, question: str, options: Sequence[str], default: str
) -> list[str]:
    while True:
        answer = ask(
            f"{question} ({', '.join(options)}; comma-separated) [{default}]: "
        )
        chosen = [
            p.strip() for p in (answer.strip() or default).split(",") if p.strip()
        ]
        if chosen and all(p in options for p in chosen):
            return chosen
        print(f"  choose from {', '.join(options)}")


def _names(value: object) -> list[str]:
    """A list of strings from whatever a flag held."""
    if isinstance(value, (list, tuple)):
        return [str(item) for item in cast("Sequence[object]", value)]
    return []


def ask_spec(
    domain: str | None,
    given: dict[str, object],
    *,
    ask: Ask,
    interactive: bool,
) -> Spec:
    """Build a spec from flags, asking for what the flags left open.

    Args:
        domain: The domain, if one was given.
        given: The flags that were set (``name``, ``github``, ``behaviour``,
            ``platforms``, ``options_flow``, ``tests``, ``ci``, ``hacs``,
            ``license``); anything missing is asked, or defaulted when not
            ``interactive``.
        ask: Reads one answer (``input``, or a stand-in).
        interactive: Whether to ask at all.

    Returns:
        The spec.

    Raises:
        ScaffoldError: If a domain is needed and there is no one to ask.
    """

    def pick(key: str, fallback: object, asker: Callable[[], object]) -> object:
        if given.get(key) is not None:
            return given[key]
        return asker() if interactive else fallback

    if domain is None:
        if not interactive:
            raise ScaffoldError(
                "give the integration's domain, e.g. `harness scaffold my_thing`"
            )
        while True:
            domain = _ask_text(
                ask, "Domain (the integration's id, like my_thing)", "my_thing"
            )
            if _DOMAIN.fullmatch(domain):
                break
            print("  lower-case letters, digits and _, starting with a letter")
    guess = domain.replace("_", " ").title()
    name = str(pick("name", guess, lambda: _ask_text(ask, "Name people see", guess)))
    github = str(
        pick(
            "github",
            "your-github-handle",
            lambda: _ask_text(ask, "Your GitHub handle", "your-github-handle"),
        )
    )
    behaviour = str(
        pick(
            "behaviour",
            "occupancy",
            lambda: _ask_choice(
                ask, "What should it start as?", BEHAVIOURS, "occupancy"
            ),
        )
    )
    platforms = given.get("platforms")
    if behaviour == "blank" and not platforms:
        platforms = (
            _ask_many(ask, "Platforms", PLATFORMS, "sensor")
            if interactive
            else ["sensor"]
        )
    return Spec(
        domain=domain,
        name=name,
        github=github,
        behaviour=behaviour,
        platforms=_names(platforms),
        options_flow=bool(
            pick(
                "options_flow",
                False,
                lambda: _ask_yes(ask, "Include an options flow?", False),
            )
        ),
        tests=bool(
            pick(
                "tests",
                True,
                lambda: _ask_yes(ask, "Include tests of the plugin?", True),
            )
        ),
        ci=bool(
            pick(
                "ci",
                True,
                lambda: _ask_yes(
                    ask,
                    "Include a GitHub Actions workflow that runs the harness?",
                    True,
                ),
            )
        ),
        hacs=bool(
            pick(
                "hacs",
                True,
                lambda: _ask_yes(ask, "Make it installable through HACS?", True),
            )
        ),
        license=str(
            pick(
                "license",
                "mit",
                lambda: _ask_choice(ask, "Licence?", LICENSES, "mit"),
            )
        ),
    )
