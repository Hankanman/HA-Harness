# ha-harness

Throwaway Home Assistant instances for integration developers: a house with
mock devices in areas, a family living in it, their history lived through Home
Assistant, and your integration watching.

## Install

Needs Python 3.14.2 or newer, as Home Assistant does. The easiest route is
[uv](https://docs.astral.sh/uv/), which fetches the interpreter for you. The
package is `ha-harness`; the command it installs is `harness`:

```bash
uv tool install ha-harness                 # or: pipx install ha-harness
harness profiles
harness new                                # plain Home Assistant, started
harness new --profile family               # a house, 14 days of history
harness new --profile ./my-house.yaml      # or a house described in YAML
harness new --with aod@latest              # a house with Area Occupancy Detection's newest release
harness new --profile family --with custom_components/my_thing
```

To run it without installing it: `uvx ha-harness profiles`.

Writing an integration? `uvx ha-harness scaffold` asks a few questions and
writes a working custom integration, already wired for the harness.

Instances are created under `instances/` in the directory you run from, so run
it from your integration's repo.

`harness tui` opens a terminal dashboard for them: build, start, stop,
snapshot and score instances, and watch their logs and live entity states.

![The terminal UI](https://raw.githubusercontent.com/Hankanman/HA-Harness/main/docs/images/tui/overview.png)

The harness installs Home Assistant itself, so give it its own environment
(`uv tool`, `uvx` or `pipx`) rather than `pip install` it into a project's
virtualenv, where the pinned packages will clash with yours.

Two of Home Assistant's voice dependencies (`pymicro-vad`, `pyspeex-noise`) have
no prebuilt wheel for Python 3.14 yet, so installing needs a C++ compiler
(Debian/Ubuntu: `build-essential`; Fedora: `gcc-c++`; macOS:
`xcode-select --install`).

To work on the harness itself, clone it and run `scripts/setup.sh`. It checks
for uv, Python 3.14.2+ and a compiler, offers to install whatever is missing
(it asks first), builds the environment and checks that it works, then offers
to open the terminal UI, or just a shell with the environment activated.
`--check` only reports; `--yes` answers every question for you and never opens
anything. Without activating, use `uv run harness`.

The [documentation](https://haharness.dev/)
covers getting started, every command, the terminal UI, houses and the routine
language, the simulated household and its sensors, backfill, snapshots, the
live simulation, scoring and plugins.

## Home Assistant version

`pyproject.toml` pins Home Assistant and the companion packages its bundled
components need. Move them together.

A workflow (`.github/workflows/bump.yml`) checks every six hours for a Home
Assistant release that `pytest-homeassistant` has too, moves the pins (and the
companions they need, from that release's `requirements_all.txt`) with
`scripts/bump.py`, tests them and commits them to `main`. If that fails it
raises an issue and leaves the pins alone.

## Releases

Releases are `YEAR.MONTH.PATCH` on the harness's own schedule, so the number
says nothing about Home Assistant; each release's notes say which it is for.
To make one, run the Release workflow (`gh workflow run release.yml`): it
numbers the release, tests it, tags it, releases it on GitHub and publishes it
to PyPI.

## Development

```bash
scripts/setup.sh        # once, on a fresh clone
uv run pytest
uv run ruff check .
uv run basedpyright     # only findings not in .basedpyright/baseline.json fail
```

`harness/` must never import a specific integration; a test enforces it.
