# Command reference

Every command that acts on one instance takes:

| Option | Default | Meaning |
| --- | --- | --- |
| `--name NAME` | `dev` | The instance `instances/NAME`, under the current directory. |
| `--dir DIR` | | An explicit instance directory, overriding `--name`. |

Errors the harness expects (a missing instance, an unknown plugin or profile,
a bad profile file, an unreadable snapshot or a failed API call) print
`error: ...` and exit with status 2; Ctrl-C exits with 130. Names and labels
must be plain (no `/`, `\` or `..`: use `--dir` for a path), and `--port`,
`--days` and `--time-zone` are checked before anything is built. An instance
whose build never finished says so, and `destroy` or `new --force` clears it.

## `new`

Create an instance, give it its history, and start it.

```bash
harness new [--name NAME | --dir DIR] [--with INTEGRATION ...] [--profile NAME_OR_FILE]
            [--days N] [--seed N] [--until TIME] [--time-zone ZONE] [--port N]
            [--without SENSOR ...]
            [--no-frontend] [--force] [--no-start] [--detach] [--seed-db] [--no-simulate]
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--with INTEGRATION` | `[tool.harness] integrations`, else none | What to install; repeat for more. See [below](#choosing-what-to-install). |
| `--profile NAME_OR_FILE` | none, or `family` if an integration needs a house | The house: a profile's name or the path of a [profile file](houses.md). Without it, and without a plugin that needs a house, the instance is plain Home Assistant. |
| `--days N` | `14` | Days of history to live before the first start. `0` for none. |
| `--seed N` | `1234` | The history's random seed. |
| `--until TIME` | now | End the history at this ISO time, which must carry an offset (`2026-12-01T00:00:00+00:00`). Two builds with the same `--seed` and `--until` live identical histories. |
| `--time-zone ZONE` | `Europe/London` | The instance's IANA time zone. Routines run on local time, so a zone with daylight saving tests more. |
| `--without SENSOR` | | Don't tell the integration of a sensor; repeat for more. See [below](#leaving-sensors-out). |
| `--port N` | `0` | The port to listen on; `0` picks a free one, kept from then on. |
| `--no-frontend` | | Leave the frontend out, for a faster boot: API only. |
| `--force` | | Replace an existing instance of the same name, stopping it first. |
| `--no-start` | | Build it (history included) but don't start it. |
| `--detach` | | Start it in the background and return. Without it, `new` stays in the foreground and Ctrl-C stops the instance. |
| `--seed-db` | | Write the history straight into the integration's own store instead of living it through Home Assistant. Only for a plugin that implements `seed_history`, which no bundled plugin does; the instance then can't be scored. |
| `--no-simulate` | | Don't run the [live simulation](history.md#live-simulation) beside it. |

Plugins can add options of their own to `new`.

When it has started, `new` prints the URL, the login (`dev` / `devpassword`), a
bearer token for the APIs, each integration's setup state and where the log
is.

### Choosing what to install

| Value | Installs |
| --- | --- |
| `<plugin>` | The checkout you are running from if it holds the integration, else its newest release. |
| `<plugin>@local` | That checkout, linked: edits show on the next restart. |
| `<plugin>@latest` | Its newest release, pinned to the tag. |
| `<plugin>@pre` | Its newest release of any kind, pre-releases included. |
| `<plugin>@<tag>` | That release. |
| `<plugin>@ref:<git ref>` | A branch, tag or commit of the checkout, extracted and pinned to its commit. A ref may contain `/` (`feature/x`). It is your local branch: `new` warns if that is behind the remote branch it tracks, as last fetched. `@ref:origin/next` names the remote one. |
| `<plugin>@<path>` | That directory, linked, as `@local` links the checkout. A path starts with `/`, `.` or `~`; anything else after the `@` is a release tag, even with a `/` in it. |
| `path/to/custom_components/<domain>` | Any integration, linked as it is. A value is a path when what comes before any `@` contains `/` or starts with `.` or `~` (a plain directory name works when no plugin has it), and it must hold a `manifest.json`. The harness doesn't configure it: add it in the UI. It gets no house unless `--profile` asks for one. |
| `none` | Nothing, even if `pyproject.toml` lists defaults. It stands alone: with another `--with` the build is refused. |

`harness plugins` lists the plugins the current directory can use. Releases
come from the GitHub API: set `GITHUB_TOKEN` to lift its hourly limit for
anonymous calls. A plugin's release asset is used when it names one, else the
release's source archive. Downloads are cached under
`~/.cache/harness/releases/`.

Each instance records every integration's source and version in its
`harness.json`. A restored snapshot reinstalls the same code for a release (by
its tag) or a git ref (by its commit). A linked directory is linked again, so it
runs whatever that directory holds now.

### Leaving sensors out

`--without` builds the same house with the same history, but doesn't tell the
integration of some of its sensors:

| Value | Leaves out |
| --- | --- |
| `motion` | Every sensor of that [kind](houses.md), in every room. `mmwave` is every kind of mmWave. |
| `kitchen.motion` | Every one in that room. |
| `kitchen.motion_1` | That one. |

Taking a sensor out of the house file instead would change what the others in
its room do. The sensors left out are still in Home Assistant, working, so an
integration that looks for entities itself can still find them. What isn't a
room's sensor, such as people and their sleep sensors, can't be left out.

## `start`

```bash
harness start [--name NAME | --dir DIR] [--detach] [--no-simulate]
```

Start an existing instance and wait until Home Assistant reports `RUNNING`
and every plugin's integration has finished setting up. It then launches the
live simulation, if the instance has a house, unless `--no-simulate`. In the
foreground Ctrl-C stops the instance; `--detach` returns at once. Interrupting
it before it is ready (Ctrl-C, SIGTERM, SIGHUP) or an error while it starts
stops the instance too, since Home Assistant runs in its own session and would
carry on unseen; Ctrl-C then exits with 130.

## `stop`

```bash
harness stop [--name NAME | --dir DIR]
```

Stop the live simulation, then Home Assistant, waiting for a clean shutdown
so everything it holds in memory is saved.

## `destroy`

```bash
harness destroy [--name NAME | --dir DIR]
```

Stop the instance and delete its directory. Its snapshots are kept.

## `info`

```bash
harness info [--name NAME | --dir DIR]
```

Whether it is running, its URL, profile, days, seed, time zone, and each
integration's version and source, to the commit:

```text
  aod           2026.12.2 (git ref next at 1a2b3c4d5e)
  aod           2026.12.2 (local /code/aod/custom_components/area_occupancy, fix-x at 1a2b3c4d5e with uncommitted changes)
```

A linked directory in a git checkout shows the branch and commit it held when
the instance last started (or was built). If its commit has changed since, or
it has gained or lost uncommitted changes, `info` adds what the checkout is
now: restart the instance to run that.

## `profiles`

List the houses `--profile` can name: the bundled ones, any in the project's
`profiles/` folder, and any a plugin adds, each with its rooms and sensors.
The default is marked.

## `scaffold`

Start a new custom integration, already wired for the harness.

```bash
uvx ha-harness scaffold                       # guided: it asks
uvx ha-harness scaffold my_thing --yes        # no questions: defaults
uvx ha-harness scaffold my_thing --behaviour blank --platform sensor --platform switch \
    --options-flow --no-ci --github me --dir ~/code/my-thing
```

With no flags it asks, one question at a time, with a default for each (press
Enter to take it); a flag answers its question in advance, and `--yes` takes the
default for every question it didn't. It needs nothing but the harness: the
templates are in the package, so `uvx` is the whole install.

| Option | Default | Meaning |
| --- | --- | --- |
| `DOMAIN` | asked | The integration's Home Assistant domain: lower-case letters, digits and `_`. |
| `--name NAME` | from the domain | What people see. |
| `--github HANDLE` | `your-github-handle` | The manifest's code owner, and the README's links. |
| `--behaviour` | `occupancy` | `occupancy`: a sensor per area that follows its motion sensors, so there is something to score at once. `blank`: placeholder entities. |
| `--platform P` | `sensor` | For `blank`: `sensor`, `binary_sensor` or `switch`; repeat for more. |
| `--options-flow` / `--no-options-flow` | off | An options flow, with the reload on change wired up. |
| `--tests` / `--no-tests` | on | Tests that the plugin seeds a valid entry for every house. |
| `--ci` / `--no-ci` | on | A GitHub Actions workflow that builds a house around it and starts real Home Assistant on every push. |
| `--hacs` / `--no-hacs` | on | `hacs.json`, and install notes in the README. |
| `--license` | `mit` | `mit` or `none`. |
| `--dir DIR` | `./<domain with dashes>` | Where to write it. A directory with things in it is refused unless `--force`. |
| `--git` | | Run `git init` there. |

It writes `custom_components/<domain>/` (manifest with the `version` a custom
integration needs, config flow, platforms, translations), `harness_plugin.py`,
and the `pyproject.toml` that registers it, so `harness new` works at once. The
places for your code are marked `TODO`. Home Assistant's own
`python -m script.scaffold integration` makes *core* integrations and needs a
core checkout; this makes custom ones.

## `plugins`

List the plugins the current directory can use, which one `[tool.harness]`
makes the default, whether a local checkout of each is here and where its
releases come from. The harness's own parts (`household`, `devices`,
`backfill`) are listed too.

## `simulate`

```bash
harness simulate [--name NAME | --dir DIR] [--hours H] [--endless] [--speed X] [--seed SEED]
```

Drive a running instance's mock sensors in the foreground. It refuses while
the instance's own live simulation runs; start the instance with
`--no-simulate` first.

| Option | Default | Meaning |
| --- | --- | --- |
| `--hours H` | `24` | Simulated hours to run for. |
| `--endless` | | Run until stopped (what `start` launches in the background). |
| `--speed X` | `1` | Simulated seconds per real second. Only packs the sensor changes closer together: Home Assistant's own clock and timers still run in real time. |
| `--seed SEED` | fresh | Repeat a run. |

See [Live simulation](history.md#live-simulation).

## `score`

```bash
harness score [--name NAME | --dir DIR] [--entity TEMPLATE] [--hours H] [--min-visit S]
              [--washing TEMPLATE] [--json]
```

Grade an entity per area against the occupancy the harness drove.

| Option | Default | Meaning |
| --- | --- | --- |
| `--entity TEMPLATE` | the installed plugin's | The entity to grade, with `{area}` for the area's slug: `binary_sensor.{area}_occupied`. |
| `--hours H` | everything | Score only the last `H` hours. |
| `--min-visit S` | `0` | Leave out visits shorter than `S` seconds (walks through). |
| `--washing TEMPLATE` | | Grade how an activity entity names showers and baths instead. |
| `--json` | | Print JSON, to compare runs. |

See [Scoring](scoring.md).

## `compare`

```bash
harness compare VERSION [VERSION ...] [--profile NAME_OR_FILE] [--days N] [--score-days N]
                [--seeds N] [--seed N] [--until TIME] [--time-zone ZONE]
                [--entity TEMPLATE] [--min-visit S] [--save FILE] [--keep] [--without SENSOR ...]
harness compare VERSION [VERSION ...] --scenario FILE
                [--seeds N] [--seed N] [--time-zone ZONE] [--entity TEMPLATE] [--save FILE] [--keep]
                [--without SENSOR ...]
```

Live the same days with two or more versions of an integration, over several
seeds, and score them side by side. A `VERSION` is anything `new --with` takes:
`aod@ref:main`, `aod@2026.12.1`, a path.

| Option | Default | Meaning |
| --- | --- | --- |
| `--profile`, `--days`, `--time-zone` | `family`, `14`, `Europe/London` | As for `new`. |
| `--score-days N` | all of them | Score only the last `N` days. |
| `--seeds N` | `3` | How many seeds, counting up from `--seed`. |
| `--seed N` | `1234` | The first seed. |
| `--until TIME` | the last full hour | When the days end. |
| `--scenario FILE` | | Play this [scenario](scenarios.md#comparing-versions-over-it) in every version at once and score that. The house and the days come from the file. |
| `--without SENSOR` | | [Leave sensors out](#leaving-sensors-out) of what every version is told. With one `VERSION`, compare it with everything and without them. |
| `--entity`, `--min-visit` | | As for `score`. |
| `--save FILE` | | Write every seed's scores, and what was run, as JSON. |
| `--keep` | | Keep the instances (`instances/compare-...`). |

Plugins' options for `new` work here too. If a build fails, its instance is left
to look into. See [Comparing two versions](scoring.md#comparing-two-versions).

## `scenario`

```bash
harness scenario FILE [--with INTEGRATION ...] [--entity TEMPLATE] [--seed N]
                 [--time-zone ZONE] [--keep]
```

Check a [scenario file](scenarios.md) and print it as a timeline. With `--with`,
also play it in real time in an instance of its own, and show what the
integration made of it.

| Option | Default | Meaning |
| --- | --- | --- |
| `--with INTEGRATION` | | What to play it against, as for `new`. Repeat for more. |
| `--entity TEMPLATE` | the integration's | The entity to grade per area, as for `score`. |
| `--seed N`, `--time-zone ZONE` | `1234`, `Europe/London` | For the days learnt first, as for `new`. |
| `--keep` | | Keep the instance (`instances/scenario-...`), stopped. |

Plugins' options for `new` work here too. Exits with status 2 if the file can't
be used or the script can't be played as written; the instance is then left to
look into.

## `export`

```bash
harness export FOLDER [--profile NAME_OR_FILE ...] [--seeds N] [--varied N]
               [--sensors LEVEL] [--seed N] [--days N] [--until TIME] [--time-zone ZONE] [--workers N]
```

Write many homes' sensor events, and the true answers, to a new folder, without
running Home Assistant. See [Exporting homes](export.md).

| Option | Default | Meaning |
| --- | --- | --- |
| `--profile NAME_OR_FILE` | `family`, unless `--varied` is given | The house, as for `new`. Repeat for more. |
| `--varied N` | none | And this many [made-up houses](houses.md#made-up-houses), each its own, one per seed. |
| `--sensors LEVEL` | `plain` | How good a made-up house's presence sensors are: `plain`, `mild`, `rough` or `lifelike`. See [Imperfect presence sensors](houses.md#imperfect-presence-sensors). |
| `--seeds N` | `1` | How many homes of each house, one per seed, counting up from `--seed`. |
| `--seed N` | `1234` | The first seed. |
| `--days N` | `30` | How many days each lives. |
| `--until TIME` | today, 00:00 UTC | When the days end. |
| `--time-zone ZONE` | `Europe/London` | As for `new`. |
| `--workers N` | half the CPUs | How many processes to use. |

## `invent`

```bash
harness invent FOLDER [--seed N] [--count N] [--sensors LEVEL]
```

Make up believable houses and write each to `FOLDER` as a profile file,
`varied-<seed>.yaml`. See [Made-up houses](houses.md#made-up-houses).

| Option | Default | Meaning |
| --- | --- | --- |
| `--seed N` | `1234` | The first house. |
| `--count N` | `1` | How many, one per seed, counting up from `--seed`. |
| `--sensors LEVEL` | `plain` | How good a made-up house's presence sensors are: `plain`, `mild`, `rough` or `lifelike`. See [Imperfect presence sensors](houses.md#imperfect-presence-sensors). |

A file that is already there is never written over.

## `realism`

```bash
harness realism RECORDER [--homes N | --profile NAME_OR_FILE] [--days N]
                [--exclude ENTITY ...] [--save FILE] [--seed N] [--time-zone ZONE] [--workers N]
```

Compare a real home's recorder with generated homes, by kind of sensor. It runs
entirely on this machine and only reads the database. See
[Checking realism](realism.md).

| Option | Default | Meaning |
| --- | --- | --- |
| `RECORDER` | | A Home Assistant SQLite database, `home-assistant_v2.db`. |
| `--homes N` | `20` | How many [made-up homes](houses.md#made-up-houses) to compare it with, one per seed. |
| `--profile NAME_OR_FILE` | | Compare it with this house instead, lived `--homes` times. |
| `--days N` | `14` | How many of the recorder's last days to use. |
| `--exclude ENTITY` | | Leave an entity out; `*` stands for anything. Repeat for more. |
| `--save FILE` | | Write the figures as JSON too, to a new file. |
| `--seed N` | `1234` | The first generated home's seed. |
| `--time-zone ZONE` | `Europe/London` | The generated homes' time zone: give the real home's. |
| `--workers N` | half the CPUs | How many processes to use. |

## `aod`

```bash
harness aod tracker [--name NAME | --dir DIR] [--area AREA] [--json]
harness aod emissions [--name NAME | --dir DIR] [--area AREA] [--json]
harness aod diff BEFORE.json AFTER.json [--min-change N] [--json]
```

Read what Area Occupancy Detection's room tracker has made of a house, from the
bundled `aod` plugin. See [Reading its room tracker](plugins.md#reading-its-room-tracker).

## `snapshot`

```bash
harness snapshot [--name NAME | --dir DIR] [--label LABEL]
```

Save the instance as `instances/snapshots/LABEL.tar.zst` (the label defaults
to the instance's name, and must be a plain name). A running instance is
stopped for the copy and started again afterwards, simulating if it was; if it
can't be started again, the snapshot is still reported as saved.

## `snapshots`

List the saved snapshots under `instances/snapshots/`, newest first: label,
profile, when the house last lived, size, the instance it was taken from and
the git commit of the project it was taken in (`None` outside a git
repository). An archive that can't be read is named in a warning and left out.

## `restore`

```bash
harness restore SNAPSHOT [--name NAME | --dir DIR] [--force] [--port N]
                [--no-catch-up] [--no-start] [--detach] [--no-simulate]
```

`SNAPSHOT` is a label from `harness snapshots` or the path of an archive.

| Option | Default | Meaning |
| --- | --- | --- |
| `--force` | | Replace an existing instance. |
| `--port N` | the snapshot's | The port to listen on. If the snapshot's own is taken a free one is picked; one you name that is taken fails before anything is restored. |
| `--no-catch-up` | | Start from the snapshot exactly as saved, without living the time since. |
| `--no-start`, `--detach`, `--no-simulate` | | As for `new`. |

See [Snapshots](history.md#snapshots).

## `swap`

```bash
harness swap --to INTEGRATION [--name NAME | --dir DIR] [--wait SECONDS]
             [--no-start] [--no-simulate]
```

Change the version of an integration the instance has, to see what a user goes
through when they update it, or go back. `--to` takes what `--with` does, such as
`aod@2026.12.4`, `aod@ref:next` or `aod@local`.

It stops Home Assistant cleanly, puts the other code in place and starts it again.
Only the integration's code and its notes in `harness.json` change: its stores, its
config entry and the recorder are left as the old version saved them. After `--wait`
seconds it reports the version of each config entry before and after and every error
logged since the start, and leaves the instance running. An error counts as the
integration's if it names it, or its traceback goes through its code. An integration that
does something later, such as an hourly analysis, needs a longer wait.

It exits with 1 if a config entry isn't loaded or the integration logged an error, so
an update and the way back can be checked in CI:

```bash
harness new --with aod@2026.12.2 --days 14 --no-start
harness swap --to aod@ref:next && harness swap --to aod@2026.12.2
```

If the new code can't be installed, or the swap is interrupted, the old code is put
back. The old log is kept as
`home-assistant.before-swap.log`. To keep the instance as it was, take a
[`snapshot`](#snapshot) first.

If the two versions need different Python packages, Home Assistant installs the new
ones in the environment every instance shares.

## `tui`

```bash
harness tui [--root DIR]
```

Open the [terminal UI](tui.md) over the instances in `DIR` (default
`./instances`).

## What is in an instance

| File | What it is |
| --- | --- |
| `harness.json` | How it was built and its state: profile, integrations and their sources, days, seed, time zone, port, the tokens, and the pids of Home Assistant and the simulator (a pid is only believed while its process's command line is the harness's own, for that directory, so after a reboot a recycled pid is forgotten rather than signalled). A directory without one is not an instance, and the harness refuses to delete it. |
| `configuration.yaml`, `.storage/` | Home Assistant's own configuration, generated. |
| `custom_components/` | Each integration: a link for a local source, a copy for a release or a git ref, and a link to `harness_devices`. |
| `profile.yaml` | A copy of the profile file it was built from, if it was. |
| `home-assistant.log` | Home Assistant's log. |
| `harness.log` | What the launcher printed, from the latest start. |
| `backfill.log` | What the backfill process printed. |
| `simulator.log` | The live simulation's log. |
| `truth.jsonl` | What the harness drove, for [scoring](scoring.md#the-truth-file). |
| `home-assistant_v2.db` | The recorder. |

## Worth knowing

**Don't start an instance on a port something else is using.** In 2026.12.0
the harness doesn't check first, and when Home Assistant can't bind its port it
falls back to its default, `0.0.0.0:8123`, reachable from your network with
the public `dev` / `devpassword` login, and stays there after the harness gives
up. If `start` hangs and then reports the instance "stayed in state
'unreachable'", run `harness stop` at once.

**The login is fixed and public.** Anyone on the same machine can log in to an
instance. The token `start` prints is a short-lived access token (30 minutes);
for longer, create a long-lived token in the instance's profile page.

**A failed `new` leaves its directory behind.** Remove it with `destroy`, or
build over it with `new --force`.

**A pinned port has to be the confirmed HTTP config.** Since Home Assistant
2026.9, a port arriving any other way is a trial that reverts after five
minutes, restarting Home Assistant. The harness seeds it as confirmed.

**Home Assistant defers writes while it is starting.** Reading `.storage`
before it reaches `RUNNING` shows the state from before start-up. The harness
waits for `RUNNING`, and `stop` waits for a clean shutdown.

**Entity ids vary across Home Assistant versions.** Check what an instance
actually created before relying on one.

**Run one command at a time against an instance.** Nothing locks
`harness.json`.

## Commands from plugins

A plugin can add commands of its own, and options to `new` and `score`;
`harness --help` lists them. `simulate`, `score` and `profiles` are themselves
added by the harness's `household` part.
