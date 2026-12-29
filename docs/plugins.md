# Plugins

New to this? [Putting your integration in the harness](plugin-walkthrough.md)
is a short, working walk-through; this page is the reference.

The harness knows nothing about any particular integration. Any custom
integration can be linked into an instance as it is
(`--with path/to/custom_components/my_thing`) and set up through the UI. A
**plugin** goes further: it tells the harness how to set an integration up
for a house, so the integration is configured before Home Assistant first
starts and lives the whole backfilled history.

A plugin can:

- write the integration's config entries, and sections of
  `configuration.yaml`, for the profile being built;
- say when the integration has finished setting up;
- name the entity per area that `score` grades;
- offer houses of its own to `--profile`;
- add options to `new` and `score`, and commands of its own;
- download the integration's releases from GitHub for `@latest`, `@pre` and
  `@<tag>`.

## Where plugins come from

Plugins are found by name, in this order, later ones replacing earlier ones of
the same name:

1. the bundled ones: `aod`, `bermuda`, and the harness's own parts (`household`,
   `devices`, `backfill`);
2. the `harness.plugins` entry-point group of installed packages;
3. `[tool.harness.plugins]` in the `pyproject.toml` of the directory the
   harness runs in.

A reference is `module:attribute`, or `path/to/file.py:attribute` for a file
that is not an installed package. A file path is relative to the project
directory, and `~` is expanded. The attribute may be a `Plugin` instance or a
`Plugin` subclass (which is instantiated); without `:attribute` it is
`plugin`.

```toml
[tool.harness]
integrations = ["my_thing"]          # what `new` installs without --with

[tool.harness.plugins]
my_thing = "tools/harness_plugin.py:plugin"
```

A package registers one with an entry point:

```toml
[project.entry-points."harness.plugins"]
my_thing = "my_thing_harness:plugin"
```

`harness plugins` lists what the current directory can use. Every plugin is
loaded, and its `profiles()` called, on every command. One that fails to load
(a missing module, file or attribute, a syntax error, anything raised on
import) is named in a warning on stderr, `warning: plugin 'my_thing'
('my_thing_harness:plugin') failed to load: ... (left out)`, and left out, so
`--help`, `stop` and `destroy` still work; a `--with my_thing` then says there
is no such plugin. A `pyproject.toml` that can't be read, or whose
`[tool.harness]` isn't the shape above, is reported the same way and only the
bundled plugins are used.

The harness reads `pyproject.toml` and `profiles/` from the current directory,
so run it from the project that built an instance, for every command on that
instance. An instance remembers the project that built it, so from another directory its plugin, or a house the plugin offers, is looked for there as well, and if that is gone the error says which directory to run from.

Plugins are ordinary Python, run in the harness's process. Running the harness
in a project runs its plugins, as running its tests would, so only run it in a
project you trust.

## A minimal plugin

```python
"""Set My Thing up in the harness's house."""

from harness import storage
from harness.plugins import BuildContext, Configured, Plugin


class MyThing(Plugin):
    name = "my_thing"  # what --with calls it
    domain = "my_thing"  # its Home Assistant domain
    title = "My Thing"
    github = "me/my-thing"  # for @latest, @pre and @<tag>
    release_asset = "my_thing.zip"  # a HACS zip_release; else the source archive

    def configure(self, context: BuildContext) -> Configured:
        areas = [area.slug for area in context.profile.areas]
        entry = storage.config_entry(
            self.domain, title=self.title, data={"areas": areas}
        )
        return Configured(entries=[entry], meta={"entry_id": entry["entry_id"]})

    def occupancy_entity(self, area_slug: str) -> str | None:
        return f"binary_sensor.{area_slug}_my_thing_occupied"


plugin = MyThing()
```

With that in `[tool.harness.plugins]`, `harness new --with my_thing` installs
the checkout's `custom_components/my_thing` (or its newest release if there is
no checkout), writes the entry, starts Home Assistant, waits for the entry to
load, and `harness score` grades `binary_sensor.<area>_my_thing_occupied`.

## The `Plugin` class

Every hook has a default that does nothing, so a plugin overrides only what
its integration needs.

### Attributes

| Attribute | Default | Meaning |
| --- | --- | --- |
| `name` | required | What `--with` calls it. It must be the same as its key in `[tool.harness.plugins]` or the entry point (the instance records it by `name` and finds its plugin by key), and loading a plugin whose `name` differs fails naming the key to use. Left empty, it is the key. |
| `domain` | required | The integration's Home Assistant domain, and the directory under `custom_components/` it is installed to. |
| `title` | | Its name, for messages. |
| `github` | `None` | `owner/repo` its releases are published in. Without it, only local sources work. |
| `release_asset` | `None` | The release asset holding the integration. Without one, the release's source archive is used. |
| `requires` | `("household",)` | The harness's parts it is built on, installed with it. The default gives it a lived-in house (and the `family` profile if `--profile` is not given). `()` for an integration that needs no house. |
| `part` | `False` | Reserved for the harness's own parts. Leave it `False`: loading a plugin of yours with `part = True` fails, and so does replacing a bundled part (`household`, `devices`, `backfill`) by that name in `[tool.harness.plugins]`. `requires` can only name the harness's parts. |

### Hooks

In the order the harness calls them:

| Hook | When | Does |
| --- | --- | --- |
| `profiles() -> list[Profile]` | Every command, at start-up | Houses to add to `--profile` and `harness profiles`. A name already taken is an error. |
| `add_build_arguments(parser)` | Building the command line | Add options to `new` and `compare`. Read them back from `context.options`. |
| `add_commands(subparsers, available)` | Building the command line | Add commands of your own. `harness.cli.add_target_arguments` and `add_build_arguments` give them the standard options. |
| `add_command_arguments(command, parser)` | Building the command line | Add options to one of the harness's commands; called with `"new"`, `"start"` and `"score"`. |
| `local_path(project) -> Path \| None` | Resolving `--with` | Where the integration's code is in a checkout. Defaults to `custom_components/<domain>` if it holds a `manifest.json`. |
| `configure(context) -> Configured` | Building, after the code is installed, before anything is written | Return the config entries to seed, notes to keep and `configuration.yaml` sections to add. |
| `seed_history(context, histories, meta) -> dict[str, int] \| None` | `new --seed-db` only | Write the generated history straight into the integration's store; return rows written per table, or `None` if it can't. No bundled plugin implements it. |
| `after_create(instance, context)` | The instance is on disk and its backfill has been lived; not yet started | Anything else. |
| `before_start(config_dir)` | Just before every start | Refuse to start an instance that isn't safe to. |
| `wait_until_ready(instance, meta) -> str` | Every start | Block until the integration has set up; return a short status for the start report. The default waits for the entry in `meta["entry_id"]`, or any entry of the domain, to leave the setup states. |
| `occupancy_entity(area_slug) -> str \| None` | `score` without `--entity` | The entity whose `on` means the area is occupied. The first installed plugin that names one is used. |
| `after_command(command, args, instance) -> int` | After `score` | Act on options you added; a non-zero return fails the command. |
| `restore_code(config_dir)` | After a snapshot is restored | Put back code the plugin links in itself. |
| `migrate_meta(meta)` | Opening an instance built before integrations were plugins | Bring its `harness.json` up to date, in place. |

### `BuildContext`

What `configure`, `seed_history` and `after_create` are told:

| Field | Meaning |
| --- | --- |
| `config_dir` | The instance directory. |
| `profile` | The `Profile` being built (`harness.profiles`): its `areas`, each with `slug`, `name`, `purpose`, `floor`, `adjacent` and sensor channels, its `household`, if any, and its `integrations`: what a [profile file](houses.md#for-an-integration) asks of each plugin by name, for `configure` to check and use. |
| `code_dir` | The installed integration's code, `custom_components/<domain>`, whatever its source. Read its `const.py` or `manifest.json` here to decide what shape of entry to write. |
| `options` | Every parsed command-line option (`vars(args)`). |
| `time_zone`, `days`, `seed`, `until` | As given to `new`. |
| `backfill` | Whether the history is to be lived through Home Assistant (otherwise `--seed-db`). |

### `Configured`

| Field | Meaning |
| --- | --- |
| `entries` | Config entries to write into `.storage/core.config_entries`, beside the harness's own. Build them with `harness.storage.config_entry(domain, title=..., data=..., options=..., subentries=..., version=..., minor_version=...)` and `harness.storage.subentry(type, title=..., data=..., unique_id=...)`. |
| `meta` | Notes kept in the instance's `harness.json` under the plugin's name, beside the harness's own `domain`, `asset`, `source`, `version` and `local` (which always win: a plugin's note of the same name is replaced), and handed back to `wait_until_ready` as `meta`. Put the entry id here. |
| `config` | Top-level sections to add to `configuration.yaml`. They are merged with the harness's own and with other plugins': mappings key by key, lists joined, so a plugin can add an `input_boolean` or a `template` entry beside the house's helpers. Setting the same key to a different value than something else does fails the build, naming the key and the plugin. |

### The house's entities

`harness.profiles.area_entities(area)` gives every mock entity id in an area by
channel (`{"motion": ["binary_sensor.kitchen_motion_1", ...], ...}`), which is
what most integrations are configured with. Sensors the user chose to
[leave out](commands.md#leaving-sensors-out) aren't in it, so take them from here
rather than from `area.channels`.
`harness.profiles.shared_entities(profile, area)` gives, the same way, the sensors of
other rooms that a house [shares](house-model.md#shared-sensors) with it. The household's people have
`person.<id>` entities and sleep sensors: see `harness.mock_config.person_entity`
and `sleep_entity`, and [The simulated house](house-model.md#the-households-devices)
for the full list.

## The bundled `aod` plugin

[Area Occupancy Detection](https://github.com/Hankanman/Area-Occupancy-Detection),
configured for the profile: one area per room pointed at its mock sensors,
adjacency from the profile, Wasp in Box on bathrooms, and the household's
people set up for sleep detection (everyone with a sleep sensor whose bedroom
the profile has an area for). Away mode is pointed at the entity the profile
[names](houses.md#for-an-integration), or at the household's vacation switch in a
profile named `family`.

It reads the entry version from the installed code's `const.py` and writes
versions 20 and 21 (releases from 2026.11 on); it refuses others rather than
half-configure them. Each area's `binary_sensor.<area>_occupancy_status` is
what `score` grades.

### Reading its room tracker

```bash
harness aod tracker --name dev                     # is it in charge yet, and of what
harness aod emissions --name dev --area lounge     # what it has learned
harness aod emissions --name dev --json > before.json
harness aod diff before.json after.json            # what a change did to it
```

- **`tracker`** shows, for each area, whether the room tracker is engaged and why not,
  its thresholds, and which kind it took each sensor for and why. It reads the
  integration's diagnostics, so the instance has to be running.
- **`emissions`** shows how often it has learned each sensor is on: in each state of
  the room, by day or night, and by what the sensor said a moment before. The
  diagnostics don't have these, so they come from its private store, which works on a
  stopped instance and can lag a running one. A release that stores them differently is
  refused rather than misread.
- **`diff`** compares two files saved with `--json` by the same command, from any two
  instances. It leaves out numbers that moved by less than `--min-change` (0.005).

`--name`, `--dir`, `--area` and `--json` work on both of the first two.

### Beside your own integration

Installed next to your own integration, it gives a house with an occupancy
sensor in every room:

```bash
harness new --with aod@latest --with path/to/custom_components/my_thing
```

## The bundled `bermuda` plugin

```bash
harness new --with aod --with bermuda
```

A stand-in for [Bermuda BLE Trilateration](https://github.com/agittins/bermuda), for an
integration that reads which room each phone is in. It has Bermuda's domain, unique ids,
names and attributes (checked against v0.8.7), and needs no Bluetooth: a `bluetooth` of
the harness's own takes the place of Home Assistant's in the instance, so the computer's
real adapter is never used. Home Assistant leaves that out in safe mode, so `start`
refuses to start such an instance in it.

- **Receivers.** One in every room, each a device of the `bluetooth` integration.
- **Phones.** One device per resident with a phone, with an Area sensor and a tracker,
  which their `person` uses too. The room is that of their `sensor.<id>_area`
  ([what it gets wrong](house-model.md#the-households-devices)), so it lags and slips
  next door in the same way.
- **Distances.** From each phone to each receiver, disabled until you enable them, as
  Bermuda's are. They are measured every ten seconds: 2 m in the same room and 4 m more
  for each doorway between. `--bermuda-noise` sets the spread of the error (0.4 by
  default, 0 for exact), half of it shared by every receiver. A phone in no known room
  has no distances.
- **Options.** Configure, then Select devices, chooses the phones tracked.

It leaves out Bermuda's floor, nearest-receiver and diagnostic sensors. Two receivers
sharing an address, a receiver going quiet, and a phone left behind are not covered yet.
`compare` installs only the versions it compares, so it can't have this beside them.

## The harness's parts

The house itself is built by three parts that use the same hooks as any
plugin but have no code to install:

| Part | Requires | Builds |
| --- | --- | --- |
| `backfill` | | Lives `--days` of history through Home Assistant once the instance exists. |
| `devices` | `backfill` | The rooms as Home Assistant areas on floors, and the mock sensors as devices in them (`harness_devices`). |
| `household` | `devices` | The people, pets and visitors, their tracker, sleep and room entities, and the `simulate`, `score` and `profiles` commands. |

`--profile` installs `household` and so all three, as does any plugin whose
`requires` names it.

## Rules the harness keeps

`harness/` never imports a specific integration: a test enforces it.
Everything integration-specific lives in a plugin, and the bundled `aod`
plugin spells out the config keys it writes rather than importing them, because
a release downloaded into an instance is not importable from the harness.
