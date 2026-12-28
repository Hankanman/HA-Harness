# Scenarios

A [house](houses.md) lives days drawn at random. A scenario is one fixed
situation in one of those houses, written down so it can be played again
exactly: "the mmWave sticks on, and they leave after five minutes".

```bash
harness scenario stuck.yaml                       # check it and show it
harness scenario stuck.yaml --with aod@ref:next   # and play it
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
| `people` | nobody moves | Who leaves home and comes back, and when. |
| `restarts` | none | When Home Assistant restarts, or is down for a while. |
| `learn` | `0` | Days lived first, on a fast clock, for the integration to learn from. |
| `settle` | `30m` | How long to wait, at most, for the rooms to clear before the script starts. |

Times are lengths from the start of the script, with their unit: `3s`, `5m`,
`1h30m`, `0.5s`.

### Restarts

```yaml
restarts:
  - {at: 10m}            # stops, and starts again at once
  - {at: 20m, for: 5m}   # stops, and starts again five minutes later
```

The rest of the script goes on while Home Assistant is down, unseen: a sensor that
goes off meanwhile is off when it comes back, and everything else is as it was. Home
Assistant takes a while to stop and to start, so leave half a minute or so before anything whose
exact moment matters. An event that falls due before it is back lands late, with a
warning, and so does a script that ends before then.

- The time it is down isn't scored, as the integration has no answer to give. The
  timeline shows it as `unavailable`. No clear lag is timed for a room that was still
  on when it stopped, and one that comes back off with someone still there counts as a
  false clear.
- A sensor can't be `unavailable` or `unknown` across a restart, and a button can't be
  pressed during one. Both are refused.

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

Every sensor starts idle, except those that read numbers, which start at an empty
room's usual reading. Everyone who lives there starts at home, and is awake
throughout, with their phone in no known room.

### People

```yaml
people:
  alex:
    - {at: 5m,  state: away}
    - {at: 30m, state: home}
```

`state` is `home` or `away`, for anyone in the house's household. Their home sensor
and phone follow at once. This says nothing about any room: use a room's `occupied`
for that.

The file is checked as it is read. A room or sensor the house doesn't have, a
state the sensor can't take, events out of order or past the end, and a key given
twice are all refused, naming the place in the file.

## Playing it

`--with` builds an instance of its own, lives the `learn` days in it, starts Home
Assistant and stills the house. Once every room has been clear for ten seconds it
plays the script in real time, because an integration's decay and timeouts run on
Home Assistant's own clock: a 40 minute script takes 40 minutes, on top of the
building and the settling.

Then it puts what really happened and what the integration said on one timeline
for each room in the script:

```text
Living Room (binary_sensor.living_room_hello_occupied)
       start  off
     0:00:05  * someone is there
     0:00:05  on
     0:01:10  * nobody is there
         end  on
  right 38.9% of the time, 0.0 min missed, 1.8 min falsely on
```

A room with a `peak` also gets that entity's highest value and when it reached
it. This is read from everything Home Assistant recorded, so a value that lasted
a fraction of a second still counts.

- **A room that never clears:** a room can still be on from the days just lived.
  If one is when `settle` runs out, the script plays anyway, with a warning that
  is repeated under the result. Give it a longer `settle`.
- **A script that can't be played as written:** if a sensor can't be moved, or
  doesn't then show what the script says, the run stops with an error rather than
  giving a result about something else.
- **A busy machine:** an event that lands a second or more late is marked, and
  warned about.

The instance is deleted afterwards unless you pass `--keep`.

## Comparing versions over it

```bash
harness compare aod@ref:main aod@ref:next --scenario stuck.yaml --seeds 3
```

[`compare`](scoring.md#comparing-two-versions) takes a scenario in place of days
to score. For each seed it builds every version, has each live the `learn` days,
and then plays the script in all of them at once, side by side. They share the
time of day that way, which an integration's answer can depend on, and a 40
minute script takes 40 minutes for each seed however many versions there are.

You get every version's timeline once a seed has played, and at the end the usual
table. It leaves out the figures that are by the day, and has a row for the `peak`. The
house and the days come from the file, so `--profile`, `--days`, `--score-days`,
`--until` and `--min-visit` are refused.

The script is the same for every seed. The seeds only change the days learnt
first, so with `learn: 0` they show how much a version varies by itself.

Every version waits until all of them have cleared. One that doesn't clear in
time is warned about, and again under the table: its rooms were on before the
script began, so its figures aren't about the script.
