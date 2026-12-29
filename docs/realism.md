# Checking realism

Something that works on generated homes only works in a real one if their sensors
behave alike. `harness realism` compares a real home's recorder with generated
homes, and says where they differ:

```bash
harness realism ~/ha-copy/home-assistant_v2.db --time-zone Europe/London
```

```
motion  (6 here, 212 generated)
  changes an hour                12.4         6.32  (0.441 to 11.9)  above
  on for, median                 60 s         45 s  (12.2 s to 3.48 min)
```

The first figure is the middle one of the recorder's sensors, the second the
middle one of the generated sensors. In brackets is where 90% of the generated
ones are. `above` and `below` mark a figure outside that. The figures above are
made up.

The generated homes live the same dates, so that days are as long. Compare with
`--profile` to try a house of your own: a [profile file](houses.md) written after
the real home should come closer than made-up ones do.

## What stays private

A recorder says when people are home and asleep. So:

- It runs entirely on this machine, sends nothing anywhere, and opens the database
  read-only.
- What it prints and saves is only the figures below, the number of sensors of
  each kind and the number of days. There are no entity names, dates or
  states.

With one sensor of a kind, its figures are that sensor's own. Look through them
before you share them.

Copy the database while Home Assistant is stopped, or take it out of a backup,
rather than reading the one in use. Keep the copy out of the repository.

## What is compared

Sensors are told apart by what Home Assistant says of them: the domain and device
class.

| Kind | Entities |
| --- | --- |
| motion, occupancy, door, window, power on/off | `binary_sensor` with that device class |
| temperature, humidity, illuminance, CO2, power | `sensor` with that device class |
| media player, device tracker, lock, cover | every one |

| Figure | Meaning |
| --- | --- |
| changes an hour | New states, while it was available. |
| time on | Share of the time it was on: playing, home, unlocked or open for those that aren't on or off. |
| on for | How long it stays on, each time: the middle one, and what 90% are below. |
| goes on beside another | How often another on/off sensor changed within 10 seconds of it going on. |
| typical step | The middle difference between one reading and the next. |
| range in a day | Between the reading 5% are below and the one 95% are below, on the middle day. |
| shift from day to day | How far one day's middle reading is from the next's. |
| time unavailable, dropouts a day | Unavailable or unknown. The minute after Home Assistant starts isn't counted. |

Time Home Assistant was off is left out of everything.

## Reading it

- **A few figures are always outside.** Even a generated home compared with
  others like it has some, most often for a kind it has one or two of.
- **Integrations add sensors of their own.** An occupancy integration's result is
  an `occupancy` sensor too, and a group repeats its members. Leave them out with
  `--exclude 'binary_sensor.*_occupancy_status'`.
- **One home is one home.** It tells you that the generated homes miss something,
  not what most homes are like.
