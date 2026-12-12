# Getting started

## What you need

- Python 3.14.2 or newer, as Home Assistant needs. [uv](https://docs.astral.sh/uv/)
  fetches it for you.
- A C++ compiler. Two of Home Assistant's voice dependencies (`pymicro-vad`,
  `pyspeex-noise`) have no Python 3.14 wheel yet, so they are built on
  install. Debian/Ubuntu: `build-essential`; Fedora: `gcc-c++`; macOS:
  `xcode-select --install`.
- Linux or macOS. The harness starts and signals Home Assistant as a child
  process and is not tested on Windows.

The harness installs Home Assistant itself, with exact pins, so give it an
environment of its own. Don't `pip install` it into your integration's
virtualenv, where its pins will clash with yours.

The package is `ha-harness`; the command it installs is `harness`:

```bash
uv tool install ha-harness        # or: pipx install ha-harness
harness --help
```

To run it without installing it, the command is named after the package:

```bash
uvx ha-harness --help
uvx ha-harness@2026.12.0 --help   # a particular release
```

The rest of these docs write `harness`.

## Where instances go

Run the harness from your integration's repository. Instances are created
under `instances/` in the current directory, one directory each, named by
`--name` (`dev` by default). `--dir` puts one anywhere else. Add `instances/`
to your `.gitignore`.

The harness also reads the current directory's `pyproject.toml` for
`[tool.harness]` settings and plugins (see [Plugins](plugins.md)), and its
`profiles/` folder for houses of your own (see [Houses](houses.md)). Running
the harness in a project runs that project's plugins, as running its tests
would, so only run it in a project you trust.

## Your first instance

```bash
harness new
```

That builds plain Home Assistant (no house, no integrations), starts it, and
stays in the foreground until Ctrl-C, which stops it. It prints:

```text
running http://127.0.0.1:41733
  login         dev / devpassword
  token         eyJhbGciOi...
  log           instances/dev/home-assistant.log
```

Open the URL and log in as `dev` / `devpassword`, or call the REST and
WebSocket APIs with the bearer token. The port is a free one picked at build
time and kept, so several instances can run at once. Instances listen on
`127.0.0.1` only, as long as that port is free when they start (see
[Worth knowing](commands.md#worth-knowing)).

`--detach` leaves it running in the background instead; `harness stop`
stops it and `harness destroy` deletes it:

```bash
harness new --detach
harness info
harness stop
harness destroy
```

## A house with history

```bash
harness new --name family --profile family --detach
```

`--profile` builds a house: nine rooms of mock sensors on real devices in real
areas, a family of five living in it, and 14 days of their history lived
through Home Assistant before it starts (`--days` to change that, `--days 0`
for none). Once it is running, a companion process carries on living: the
mock sensors keep following the household in real time for as long as the
instance runs. See [The simulated house](house-model.md) for what it does.

`harness profiles` lists the houses that ship with the harness.

## Your integration in the house

```bash
harness new --name mine --profile family \
    --with path/to/custom_components/my_thing
```

A path to a `custom_components/<domain>` directory links that integration
into the instance as it is, so edits show on the next restart. The harness
knows nothing about it, so add it through the UI as you would on a real
install. It then sees the house, its history and the live simulation like
any other integration.

If your integration needs occupancy to work from, install
[Area Occupancy Detection](https://github.com/Hankanman/Area-Occupancy-Detection)
beside it, already configured for the house:

```bash
harness new --name mine --with aod@latest --with path/to/custom_components/my_thing
```

To have the harness configure your integration too (write its config entry
before the first start, wait for it to load, and know which entity
`score` should grade), write a [plugin](plugins.md).

## Grading an integration

The harness knows, to the second, when each room really was occupied, because
it generated it. `score` grades an entity per room against that truth:

```bash
harness score --name mine --entity 'binary_sensor.{area}_occupied'
```

See [Scoring](scoring.md).

## Keeping a long history

Backfilling a month through Home Assistant takes hours. Snapshot it once and
restore it whenever you need it:

```bash
harness new --name month --profile family --days 30 --no-start
harness snapshot --name month --label family-month
harness restore family-month --name today --detach
```

`restore` lives the time since the snapshot was taken, so the history comes
back up to date. See [History](history.md).

## The terminal UI

```bash
harness tui
```

A dashboard over the same commands: the instances, their logs, live entity
states, the simulation, snapshots and scores. See [Terminal UI](tui.md).
