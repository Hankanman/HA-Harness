# Hello Occupancy

A complete, working example of putting an integration into the harness: a tiny
custom integration (`custom_components/hello_occupancy/`) and the plugin that
sets it up (`harness_plugin.py`). It is walked through in the
[plugin guide](../../docs/plugin-walkthrough.md).

The integration makes one `binary_sensor.<area>_hello_occupied` per area, on
while any of the area's motion sensors is. It is deliberately naive, so the
score has something to say.

## Try it

From this directory:

```bash
uv run --project ../.. harness new --name demo --days 2
uv run --project ../.. harness score --name demo
uv run --project ../.. harness destroy --name demo
```

`--project ../..` is only because this example lives inside the harness's own
repository; in your own project, install `ha-harness` and run `harness` there.

## What is in it

| File | What it is |
| --- | --- |
| `pyproject.toml` | Tells the harness the plugin exists and installs it by default. |
| `harness_plugin.py` | The plugin: seeds the config entry, says when it is ready, names the entity to score. |
| `custom_components/hello_occupancy/` | The integration itself. |
