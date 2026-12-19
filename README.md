# Home Assistant Testing and Simulation Harness

Throwaway Home Assistant instances with a lived-in house inside them: rooms full
of mock sensors, a family moving through them on realistic routines, weeks of
history already in the database, and real Home Assistant running the lot.

Point your integration at it and find out how it behaves in a house, not just in
a unit test. The harness knows where everyone really was, so it can also **score**
what your integration decided.

## Building an integration? One line

```bash
uvx ha-harness scaffold
```

Asks a few questions (Enter takes each default) and writes a working custom
integration, already wired for the harness: a config flow, a plugin, tests, CI
and HACS files if you want them. Then `cd` in and run
`uvx ha-harness new --name demo` to see it in a lived-in house, and
`uvx ha-harness score --name demo` to grade it. Needs only
[uv](https://docs.astral.sh/uv/) (and a C++ compiler); nothing to clone or install.

![The terminal UI, with a running family instance](https://raw.githubusercontent.com/Hankanman/HA-Harness/main/docs/images/tui/overview.png)

## Who it is for

- **Integration developers.** Test against believable data and many different
  houses, repeat a run exactly, and compare two versions of your integration on
  the same history.
- **Anyone who wants a realistic Home Assistant to poke at** (dashboards,
  automations, blueprints) without wiring up devices. Nothing here touches your
  real installation.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and a C++ compiler (Debian/Ubuntu:
`build-essential`; Fedora: `gcc-c++`; macOS: `xcode-select --install`). uv fetches
Python 3.14 for you. Nothing else to install: `uvx` runs the harness straight from
PyPI.

### Just look around

```bash
uvx ha-harness new --profile family     # build a house, live 14 days in it, start Home Assistant
uvx ha-harness tui                      # a dashboard: logs, entities, snapshots, scores
```

`new` prints the URL, the login (`dev` / `devpassword`) and a token. Open the URL
and you have a family of five in a nine-room house, their phones, sleep trackers,
doors, appliances, temperature and CO₂, and two weeks of history. A live
simulation keeps them moving. `uvx ha-harness profiles` lists the houses;
`uvx ha-harness new --profile ./my-house.yaml` builds one you describe in YAML.

When you are done: `uvx ha-harness destroy`.

### Test an integration you have already written

From your integration's repository (the one with `custom_components/<domain>/`):

```bash
uvx ha-harness new --with custom_components/my_thing
```

It links your code into the instance (edit it, restart, see the change) and
leaves you to add the integration in the UI. To have the harness configure it for
you, and score it, give it a small plugin; the
[walkthrough](https://haharness.dev/plugin-walkthrough/) takes ten minutes.

Already shipping releases on GitHub? `--with my_thing@latest` downloads the newest.

### Start a new integration

```bash
uvx ha-harness scaffold                 # asks a few questions; Enter takes each default
cd my-thing
uvx ha-harness new --name demo --days 2
uvx ha-harness score --name demo        # grade it against what really happened
```

`scaffold` writes a working custom integration with its harness plugin already
wired: choose an `occupancy` start (it scores straight away) or a blank one,
and optionally an options flow, tests, a GitHub Actions workflow and HACS files.
[hello-occupancy](https://github.com/Hankanman/hello-occupancy) is a repository
made this way, set up as a template.

## What you get

- **A house** of rooms with real device types (motion, mmWave, doors, windows,
  appliances, temperature, humidity, CO₂, light level, media), on floors, as proper Home Assistant areas
  and devices. Bundled houses, or your own in YAML.
- **People** with their own routines and a shared week: school runs, shifts,
  guests, a dog, holidays, clocks changing. Everything is a function of the seed
  and the date, so a run is exactly repeatable.
- **History lived through Home Assistant**, not faked in the database, so your
  integration sees what it would see after weeks of running. Snapshot a lived-in
  instance and restore it in seconds.
- **Awkward sensors on purpose**: dropouts, stuck, flapping, sensors that lose
  presence, a TV on a timer.
- **Scoring**: accuracy, recall, precision, detection and clearing lag, phantom
  occupancy, false clears, and how well an activity sensor named showers and baths.
  Build two versions with the same `--seed` and `--until`, and compare.
- **A terminal UI** to build, start, stop, snapshot and score instances and watch
  logs and live entity states.

## Good to know

- Instances are created under `instances/` in the directory you run from, so run
  it from your integration's repo.
- The harness installs Home Assistant itself. Give it its own environment (`uvx`,
  `uv tool install ha-harness` or `pipx`) rather than `pip install` it into a
  project's virtualenv, where the pinned packages will clash with yours.
- Instances listen on loopback only, with a fixed public login: don't expose one.
- It is a developer tool. Plugins are ordinary Python run in the harness's
  process, so only run it in a project you trust.

## Documentation

Everything is at **[haharness.dev](https://haharness.dev/)**:
[getting started](https://haharness.dev/getting-started/),
[every command](https://haharness.dev/commands/),
[the terminal UI](https://haharness.dev/tui/),
[houses and the routine language](https://haharness.dev/houses/),
[the simulated household](https://haharness.dev/house-model/),
[history and snapshots](https://haharness.dev/history/),
[scoring](https://haharness.dev/scoring/) and
[plugins](https://haharness.dev/plugins/).

## Home Assistant version

`pyproject.toml` pins Home Assistant and the companion packages its bundled
components need, and moves them together. A workflow checks every six hours for a
new Home Assistant release that `pytest-homeassistant` also has, moves the pins,
tests them and commits to `next`; if that fails it raises an issue and leaves the
pins alone. Each release's notes say which Home Assistant it is for.

## Working on the harness

```bash
git clone https://github.com/Hankanman/HA-Harness && cd HA-Harness
scripts/setup.sh        # checks for uv, Python 3.14.2+ and a compiler, offers to install what is missing
uv run pytest
uv run ruff check .
uv run basedpyright     # only findings not in .basedpyright/baseline.json fail
```

`scripts/setup.sh --check` only reports; `--yes` answers every question and opens
nothing. `harness/` must never import a specific integration; a test enforces
it. Releases are `YEAR.MONTH.PATCH`: run the Release workflow
(`gh workflow run release.yml`) and it numbers, tests, tags, releases and
publishes. See [Working on the harness](https://haharness.dev/development/).
