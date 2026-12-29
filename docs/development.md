# Working on the harness

## Setting up

```bash
git clone https://github.com/Hankanman/HA-Harness && cd HA-Harness
scripts/setup.sh
```

`scripts/setup.sh` needs only bash and curl or wget. It checks for uv, Python
3.14.2+, a C++ compiler and 3 GB of free disk, offers to install whatever is
missing (asking first), builds the locked environment with retries on network
errors, checks that it works, offers to install the pre-commit hooks (ruff and
ruff-format) — which it skips with a reminder if you decline — then offers to
open the terminal UI or a shell with the environment activated. It runs on
Linux and macOS (Windows through WSL), with brew, apt-get, dnf, pacman, zypper
or apk.

| Option | Does |
| --- | --- |
| `--check` | Report only; install nothing. |
| `--yes` | Answer every question yes, and open nothing at the end. |

Without activating the environment, use `uv run harness`.

## Checks

```bash
uv run pytest           # about 420 tests, under three minutes
uv run ruff check .
uv run ruff format --check .
uv run basedpyright     # only findings not in .basedpyright/baseline.json fail
scripts/check.sh        # all of the above, a real boot and a build
```

No test starts a real Home Assistant. `scripts/check.sh` does: it builds a bare
instance (`new --name boot --with none --days 0 --detach --no-simulate`),
checks its log for `No module named` (instances boot with `--skip-pip`, so a
missing companion pin shows there) and destroys it. It then lives three short
homes and checks that [`harness export`](export.md) gives the same states
(`scripts/check_export.py`), and runs `uv build`. CI runs
`check.sh` in full — tests, lint, typecheck, boot, export and build — on every push to
`main`, `next` and every pull request, then installs the built wheel into a clean
environment and runs `harness --help`, `profiles` and `plugins` from it, so a
packaging regression fails CI rather than at release time. The bump and release
workflows run the same `check.sh`.

basedpyright checks `harness/` only, not the tests. After fixing some baseline
findings, shrink the baseline with `uv run basedpyright --writebaseline`.

## How it fits together

```text
cli/            the command line: parser, shared arguments, commands
instance/       an instance directory: build, process (start/stop), simulator
                companion, integrations, the harness.json record
plugins/        the Plugin API and its discovery; aod, and the parts:
                backfill, devices (rooms and mock sensors), household
house/          profiles: the YAML loader, the routine language, rooms,
                sensor channels, the bundled profiles/*.yaml
household/      the people: calendar, day plans, who is where (at_home),
                timelines, reports (vacation, phones, sleep)
history/        from timelines to sensor histories: signals, the
                environment, one module per kind of sensor, faults
backfill.py     living the history through Home Assistant on a fast clock
simulate.py     the live simulation, a day at a time
score.py        the truth file and grading; washing.py for showers and baths
compare.py      versions side by side over the same days and seeds
scenario.py     scenario files: reading and checking them
play.py         playing one in real time, and reading what came of it
snapshots.py    snapshot and restore
sources.py      where an integration's code comes from (--with ...@source)
mock_config.py  configuration.yaml and the harness_devices entry
storage.py      .storage documents written before the first start
client.py       the REST and WebSocket client for a running instance
integration/    harness_devices, the mock devices' own integration
tui/            the terminal UI
```

A build goes: resolve `--with` (`cli/running.py`) and the parts it needs
(`instance/build.py`); each part and plugin `configure`s; write
`configuration.yaml`, `.storage` and the config entries; save `harness.json`;
then `after_create`, where the `backfill` part lives the history. `start`
launches Home Assistant as a child in its own session, waits for `RUNNING` and
for each plugin's integration, then starts the simulator companion.

## Rules

- **`harness/` never imports a specific integration.** Everything
  integration-specific lives in a plugin, and the bundled `aod` plugin spells
  out the config keys it writes rather than importing them. A test enforces
  it.
- **Everything is a function of the seed and the date.** Random draws use
  `random.Random` seeded from strings of the seed, a name and the date; never
  the global generator, the wall clock or set iteration order. That is what
  keeps the backfill, a catch-up and the live simulation continuous, and two
  builds with the same `--seed` and `--until` identical.
- **A change to one thing leaves the rest of the history alone.** A new sensor
  or fault draws from its own stream, and the tests compare the other sensors
  byte for byte, and weekly digests of the family's timelines, to prove it.
- **Instances listen on loopback only.** The login is fixed and public, so an
  instance must never be reachable from the network.
- **Only what the harness needs is configured.** No `default_config`, so an
  instance boots in seconds.

## Tests

Tests are grouped by feature (`tests/test_harness_<feature>.py`). The variants
of the bundled houses they use are built in `tests/variants.py`, one change at
a time. Most tests generate a house's history in-process and check it; none
boot Home Assistant.

## Home Assistant versions

`pyproject.toml` pins Home Assistant and the companion packages its bundled
components need, with `pytest-homeassistant` at the same version. Move them
together.

The Bump workflow (`.github/workflows/bump.yml`, every six hours and on
demand) looks for a Home Assistant release that `pytest-homeassistant` has
too. It moves `homeassistant` and `pytest-homeassistant` to it and every other
`==` pin to what that release's `requirements_all.txt` says (`scripts/bump.py`;
ranges such as Textual's are left alone), runs `scripts/check.sh`, and commits
`chore(deps): Home Assistant X` to `next`. `scripts/check_bump.py` refuses a
commit that changes anything but version numbers, and the lock is resolved in
the committing job and checked against the one `check.sh` tested. If the move
fails it opens (or comments on) an issue titled "Moving to Home Assistant X
failed"; if the lookup of a newer release fails, one titled "Looking for a
newer Home Assistant failed". Either way the pins are left alone.

## Branches

`main` holds the current stable release only; `next` is the integration branch.
Pull requests go to `next` and are squash-merged (see `CONTRIBUTING.md`). The
Bump workflow commits the new pins to `next`. A stable release is `next` merged
into `main` with a merge commit, in a release pull request from the maintainer,
then the Release workflow below run on `main`. Because that workflow commits
the version and the tag to `main`, its last job merges `main` back into `next`.

A repository ruleset should require pull requests to `main` (a repository
setting, not code).

## Releases

Releases are `YEAR.MONTH.PATCH` (`2026.12.0`; January is `2027.1.0`) on the
harness's own schedule, so the number says nothing about Home Assistant; each
release's notes say which it is for. To make one:

```bash
gh workflow run release.yml
```

From `main` only, after the release pull request has merged `next` into it. The workflow:

1. **check** numbers the release (`scripts/release.py`: this month's tags
   counted from 0), writes it into `pyproject.toml` and runs
   `scripts/check.sh`, with read-only permissions;
2. **release** commits `chore(release): X`, tags it and pushes both to `main`
   atomically, then creates the GitHub release **as a draft**, noting the
   Home Assistant pin. Its notes are written by `scripts/release_notes.py` from
   the conventional-commit messages since the last tag: breaking changes first (a
   `!` before the colon, or a `BREAKING CHANGE:` line in the body, whose text is
   shown), then features, fixes, documentation and maintenance. Write those
   messages for the reader, and edit the draft before it is published if a
   release deserves a summary;
3. **build** builds the wheel and sdist from the tag and checks their names;
4. **publish** uploads them to PyPI by trusted publishing, in the `pypi`
   environment;
5. **assets** attaches them to the GitHub release;
6. **publish-release** makes the draft public, and only once **publish** and
   **assets** have both succeeded.

If **build**, **publish**, **assets** or **publish-release** fails, use
"Re-run failed jobs" on the same run: the release stays a draft until the last
job has run, so a failure part-way leaves nothing half-public. A fresh run
would number a new release instead.

The last job, **sync-next**, merges `main` back into `next` once the release is
public. If `next` has moved so that the merge conflicts, it fails without
affecting the release; merge `main` into `next` by hand.
