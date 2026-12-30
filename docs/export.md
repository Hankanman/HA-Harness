# Exporting homes

Something that learns from sensor histories needs many homes whose answers are
known. `harness export` writes them to a folder, without running Home Assistant:

```bash
harness export dataset --profile couple --profile family --seeds 25 --days 30
```

That is 50 homes: each house under 25 seeds. A home is the one
`harness new --profile couple --seed 1234 --days 30` would build with the same
`--until`, so any of them can be lived in the normal way and looked into.

For houses that differ too, ask for [made-up ones](houses.md#made-up-houses):

```bash
harness export dataset --varied 2000 --days 60
```

Add `--sensors rough` for [presence sensors that lose
people](houses.md#imperfect-presence-sensors), as real ones do. The manifest says which was
used.

Home `varied-1240` is the house `harness invent` makes from seed 1240, lived under
the same seed.

## The folder

```
dataset/
  manifest.json
  homes/couple-1234/
    home.json
    events.csv.gz
    answers/
      profile.yaml
      answers.json
      people.csv.gz
      rooms.csv.gz
      outages.csv
```

Learn from `home.json` and `events.csv.gz`. Everything a real home couldn't tell
you is under `answers/`, faults included, so keep that folder out of what a model
is given.

| File | What is in it |
| --- | --- |
| `manifest.json` | The layout's version (`format`), the `harness` version, the `generator` version (of the days lived), the `houses` version (of made-up houses), the command, and for each home its `id`, `profile`, `like`, `seed`, `days`, `start`, `end`, `time_zone`, and how many `sensors`, `events` and `outages` it has. Written last: a folder without it is an export that didn't finish. |
| `home.json` | The `rooms` (purpose, floor, neighbours), the residents (`people`), and every entity (`sensors`): its room, any others it is listed in, its `kind`, device, device class and unit. |
| `events.csv.gz` | `t,sensor,state` |
| `answers/profile.yaml` | The house, as a [profile file](houses.md). |
| `answers/answers.json` | Everyone, visitors and pets included; each room's volume and damp; each sensor's channel, fault, hold time, noise, drift, how long it sees someone still, which part of the room it covers and whose it is. |
| `answers/people.csv.gz` | `start,end,person,kind,place,asleep,activity`, as in [the truth file](scoring.md#the-truth-file). A pet is never occupancy. |
| `answers/rooms.csv.gz` | `start,end,room,awake,asleep`: how many people were in each room, while anyone was. |
| `answers/outages.csv` | `start,end`: when Home Assistant was off. |

- **Times** are whole microseconds since 1970, UTC. Nothing is rounded or
  resampled. Spans include their start and not their end.
- **Rows of `events.csv.gz` are in the order things happened**, including those at
  the same microsecond, as Home Assistant writes them. Keep that order. (Only a
  person's own sensors, moved together by their phone, may come in another.)
- **`sensor`** is a place in `home.json`'s `sensors`, counting from 0.
- **`state`** is what Home Assistant shows, `unavailable` and `unknown` included.
  Each sensor's state at the start comes first.
- **During an outage nothing is recorded**, but the answers still cover it. Every
  sensor's state is written again when it ends.
- **Ignore columns and keys you don't know.** More can be added without a new
  `format`.

The same profile, seed, days and end give the same files as long as the
`generator` version is the same, and `houses` too for made-up ones.

## Things to know

- **Split by home, never by day.** Two days of one home share its people and
  their habits. Two seeds of one house share its rooms and routines, so to find
  out how something does in a house it hasn't seen, hold back whole houses.
- **Keep homes with the same `like` together**, in training or in the test. They
  have the same kinds of room on the same floors, the same sensors in them and as
  many people. Homes from one house always share it, and two small made-up
  houses could by chance.
- **`binary_sensor.<person>_home` is always right**, unlike a phone
  (`device_tracker.<person>_phone`), which notices late. Few real homes have
  anything like it, so consider leaving out the kinds `home` and `anyone_home`.
- **Times are when things happened.** Home Assistant records each a moment later,
  usually well under 2 milliseconds, and takes a fraction of a second to write the
  states after an outage.
- **A house without people** (`minimal`) has nobody in `people.csv.gz`; its
  `rooms.csv.gz` says one person, awake.

`scripts/check_export.py` lives four homes through Home Assistant and compares
every state, and the order of them, with the export. CI runs it on every change.
