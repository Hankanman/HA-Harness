# Scenarios

A [house](houses.md) lives days drawn at random. A scenario is one fixed
situation in one of those houses, written down so it can be played again
exactly: "the mmWave sticks on, and they leave after five minutes".

For now the harness reads a scenario, checks it and shows it. Playing it against
an integration is the next step
([#67](https://github.com/Hankanman/HA-Harness/issues/67)).

```bash
harness scenario stuck.yaml
```

## A scenario file

```yaml
name: mmWave sticks after they leave
profile: family
learn: 14
duration: 40m
rooms:
  living_room:
    occupied:
      - {from: 0s, to: 310s}
    events:
      - {at: 3s,   sensor: mmwave_1, state: on}
      - {at: 300s, sensor: motion_1, state: on, for: 10s}
      - {at: 20m,  sensor: media_1,  state: unavailable}
      - {at: 35m,  sensor: mmwave_1, state: off}
```

`harness scenario` prints it as the timeline it describes, with the real entity
ids, so a script that drives the wrong sensor shows before it is played:

```text
mmWave sticks after they leave
  family: 14 days learnt first, then 0:40:00 in real time

Living Room (living_room)
     0:00:00  * someone is there
     0:00:03  binary_sensor.living_room_mmwave_1 -> on
     0:05:00  binary_sensor.living_room_motion_1 -> on
     0:05:10  * nobody is there
     0:05:10  binary_sensor.living_room_motion_1 -> off
     0:20:00  media_player.living_room_media_1 -> unavailable
     0:35:00  binary_sensor.living_room_mmwave_1 -> off
```

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | the file's name | What it is called. |
| `profile` | required | The house: a profile's name, or a profile file's path from this file's folder. |
| `duration` | required | How long the script runs, in real time. |
| `rooms` | required | What happens, by room. A room that isn't mentioned stays still, with nobody in it. |
| `learn` | `0` | Days lived first, on a fast clock, for the integration to learn from. |
| `settle` | `10m` | How long to wait, at most, for the rooms to clear before the script starts. |
| `sample` | `1s` | How often each `peak` is read. |

Times are lengths from the start of the script, with their unit: `3s`, `5m`,
`1h30m`, `0.5s`.

### A room

| Key | Meaning |
| --- | --- |
| `occupied` | When someone is really there: `{from, to}`, in order. Without it, never. |
| `events` | What its sensors do. |
| `peak` | An entity to report the highest value of, such as a probability sensor. |

### An event

| Key | Meaning |
| --- | --- |
| `at` | When. Each sensor's events go in order; different sensors' may be mixed. |
| `sensor` | The kind and number, as the house has it: `motion_1`. |
| `state` | What it reports: `on` or `off`, a number, one of the words its kind uses (`playing`, `locked`), `press` for a button, or `unavailable` or `unknown`. |
| `for` | Put it back after this long, to what it was before. Without it, it stays. |

Every sensor starts idle, except those that read numbers, which start at whatever
they last read.

The file is checked as it is read. A room or sensor the house doesn't have, a
state the sensor can't take, events out of order or past the end, and a key given
twice are all refused, naming the place in the file.
