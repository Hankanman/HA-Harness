# Putting your integration in the harness

This walks through the working example in
[`examples/hello-occupancy`](https://github.com/Hankanman/HA-Harness/tree/main/examples/hello-occupancy):
a small custom integration, and the plugin that lets the harness build a
lived-in house around it, run it, and score it. Everything below was run as
written. The [plugin reference](plugins.md) lists every hook; this page is the
shortest path to a working one.

## 0. Start from the scaffold

No integration yet? One command, nothing to download but the harness, writes a
working one with its plugin already wired:

```bash
uvx ha-harness scaffold             # asks a few questions; Enter takes the default
cd my-thing && uvx ha-harness new --name demo --days 2
```

Pick the `occupancy` start and it already scores. See
[`scaffold`](commands.md#scaffold) for every option, and
[`hello-occupancy`](https://github.com/Hankanman/hello-occupancy), a repository
made this way, that you can use as a template. The rest of this page explains
what the scaffold wrote.

## 1. Try your integration with no plugin at all

Before writing anything, see whether you need a plugin. From your integration's
repository (the one holding `custom_components/<domain>/`):

```bash
harness new --name try --with custom_components/my_thing --profile family
```

This builds a house, lives fourteen days of it through Home Assistant, installs
your code (linked, so edits show on restart) and starts it. You add the
integration in the UI, by hand. That is enough to *look at* your integration in
a house. You need a plugin when you want it **configured automatically**,
**scored**, or built into houses reproducibly.

## 2. The integration

The example integration is three small files, and nothing in them knows about
the harness:

- `manifest.json`, with `"config_flow": true`;
- `config_flow.py`: Home Assistant will not set up a config entry for an
  integration that has no flow, even one the harness seeds itself;
- `__init__.py` and `binary_sensor.py`: one `binary_sensor.<area>_hello_occupied`
  per area, on while any of that area's motion sensors is.

It reads its areas and sensors from the config entry's data, which is where the
plugin comes in.

## 3. The plugin

```python
class HelloOccupancy(Plugin):
    name = "hello"  # what --with calls it
    domain = "hello_occupancy"  # the directory under custom_components/
    title = "Hello Occupancy"

    def configure(self, context):
        areas = {
            area.slug: area_entities(area).get("motion", [])
            for area in context.profile.areas
        }
        areas = {slug: motion for slug, motion in areas.items() if motion}
        entry = storage.config_entry(
            self.domain, title=self.title, data={"areas": areas}
        )
        return Configured(entries=[entry], meta={"entry_id": entry["entry_id"]})

    def wait_until_ready(self, instance, meta):
        entry = instance.wait_for_config_entry(self.domain, meta.get("entry_id"))
        return f"config entry {entry.get('state')}"

    def occupancy_entity(self, area_slug):
        return f"binary_sensor.{area_slug}_hello_occupied"


plugin = HelloOccupancy()
```

Three hooks do all the work:

| Hook | Why |
| --- | --- |
| `configure` | Runs while the instance is being built, with the **house** the user chose (`context.profile`). It returns the config entry to seed, so the integration is already set up, for *this* house's rooms and sensors, the first time Home Assistant starts. `area_entities(area)` gives the entity ids of the mock sensors in a room. |
| `wait_until_ready` | `harness new` waits for this before it says "running", and prints what it returns. |
| `occupancy_entity` | The entity per area that `harness score` grades against the truth. |

Everything else (the house, the people, the history, the simulation) the
harness provides: your plugin only describes your integration.

## 4. Telling the harness about it

```toml
# pyproject.toml, in the directory you run the harness from
[tool.harness]
integrations = ["hello"]            # what `harness new` installs without --with

[tool.harness.plugins]
hello = "harness_plugin.py:plugin"  # name = "file.py:attribute" or "module:attribute"
```

The key (`hello`) must match the plugin's `name`. A file path is relative to the
project; to ship the plugin for other people, package it and register an entry
point instead (see [Plugins](plugins.md#where-plugins-come-from)).

## 5. Run it

```bash
harness new --name demo --days 2
```

```text
installing    hello from local .../custom_components/hello_occupancy
  profile       family (9 areas)
  integration   hello 0.1.0
  backfilled    2 days, lived through Home Assistant
running http://127.0.0.1:56655
  hello         config entry loaded
```

The harness ran from a checkout of the integration, so it used that checkout
(`from local`). With no checkout it would use the plugin's `github` repository's
newest release; `--with hello@v1.2.0`, `@pre` and `@ref:<branch>` choose
others (see [Choosing what to install](commands.md#choosing-what-to-install)).

Then score it against the truth the harness knows:

```bash
harness score --name demo
```

```text
area              hours  occ h    acc  recall   prec clears/d phantom h clear lag     p90  detect
Living Room        48.0   21.7  78.4%   58.4%  90.6%    77.00      0.41       35s    1.2m      1s
Bedroom            48.0   19.3  61.5%    7.0%  72.1%    30.00      0.50       40s     40s      2s
...
```

It is a naive integration, and the numbers say so: a sleeping person barely moves,
so the bedrooms score a recall of 7% (see [Scoring](scoring.md) for each column).
That is what the harness is for: change the integration, rebuild with the same
`--seed` and `--until`, and compare.

## Where to go next

- **A snapshot** (`harness snapshot`) keeps a lived-in instance, so you don't
  wait for a backfill every time.
- **Your own house** with [a profile file](houses.md), when `family` isn't the
  right test.
- **More hooks** in the [plugin reference](plugins.md): your own options and
  commands, houses of your own, release downloads.

!!! note
    A plugin is Python run in the harness's process, so only run the harness in
    a project you trust.
