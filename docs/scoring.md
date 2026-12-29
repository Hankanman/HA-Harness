# Scoring

The harness knows, to the second, when each room really was occupied: it
generated it. `score` grades an entity per area against that truth.

```bash
harness score --name family                 # everything it has lived
harness score --name family --hours 24      # the last day
harness score --name family --json          # to compare two runs
harness score --name family --min-visit 60  # leave out walks through
harness score --name mine --entity 'binary_sensor.{area}_occupied'
```

![The Score tab of the terminal UI grading each room's first PIR](images/tui/score.png)

## Which entity

`--entity` is a template with `{area}` for the area's slug, the part of its
entity ids after the domain (`living_room`). Without it, the first installed
plugin that names an occupancy entity is used (`aod`:
`binary_sensor.{area}_occupancy_status`). With neither, `score` says to pass
`--entity`.

The entity is `on` for occupied and anything else for empty. Time it was
`unavailable` or `unknown`, and time before its first recorded state, are not
scored. An area whose entity has no history in the recorder (a mistyped
`--entity`, say) is left out with a warning naming the entity, and if none of
them has any, `score` fails rather than print a table of zeros.

## What is scored

Only time both sides cover is scored: the time the harness drove (from the
instance's `truth.jsonl`), and the entity's history in the recorder. Truth is
written by the backfill, a restore's catch-up and the real-time live
simulation, not by `simulate --speed` or `--seed-db`. `--hours H` takes the
last `H` hours of the truth.

`--min-visit S` removes visits shorter than `S` seconds (people walking
through) from the scored time altogether: neither credited nor held against
the entity.

If the recorder's history ends more than an hour before the truth (its last
writes were lost), `score` warns that it is holding each area's last state.

## The columns

| Column | Meaning |
| --- | --- |
| `hours` | Time scored. |
| `occ h` | Of that, hours someone was in the room. |
| `acc` | Share of the time the entity agreed with the truth. |
| `recall` | Share of the occupied time it said occupied. |
| `prec` | Share of the time it said occupied that someone was. |
| `clears/d` | Times a day it went off for a minute or more on someone still there. A stretch off from the start of a visit is detection delay, not a clear. |
| `phantom h` | Hours it said occupied with nobody there, more than ten minutes after the last person left. |
| `clear lag`, `p90` | Median and 90th percentile (nearest rank) time it stayed on after someone left. Only visits it was still on for when they left count: going off early is a clear, not a lag. Lags over two hours are left out. |
| `detect` | Median time to come on after someone walked into an empty room it showed as empty, counting only an `on` during that visit (0 if it came on at that moment). A room it already showed occupied, or one it only noticed after they left, adds no sample; over two hours is left out. |

The `all areas` row weights `acc` by hours, adds up `phantom h`, and gives
`clears/d` for the house as a whole. Its `recall` and `prec` are of all the
areas' time together, and its lags are over every visit in the house, so a busy
room counts for more than one nobody uses.

`--json` prints one object per area with `area`, `hours`, `occupied_hours`,
`accuracy`, `recall`, `precision` (fractions, 0 to 1, or `null` where there is
nothing to divide by: recall for an area never occupied, precision for an
entity that never said occupied, shown as `-` in the table), `false_clears`,
`false_clears_per_day`, `phantom_hours`, and `clear_lag_median`,
`clear_lag_p90`, `detect_lag_median` and `detect_lag_p90` (seconds, or `null`).
It also has three the table has no room for, which [`compare`](#comparing-two-versions)
shows:

| Key | Meaning |
| --- | --- |
| `missed_minutes` | Minutes someone was there and it didn't say so. |
| `false_minutes` | Minutes it said occupied with nobody there, clear lag included. |
| `changes_per_day` | Times a day it went on or off. |

## Comparing two versions

`compare` puts two or more versions through the same days, over several seeds,
and scores them side by side:

```bash
harness compare aod@ref:main aod@ref:next --days 14 --score-days 7 --seeds 5 --save result.json
```

Each version is named as `new --with` takes it. For every seed each version
gets a fresh instance, lives the same days, is scored and is deleted. That is
versions × seeds full builds, one after another, so try it with few days and
one seed first.

The table gives each figure as the mean over the seeds, with the lowest and
highest. Every version after the first also gets a change column. It is worked
out seed by seed, since the same seed is the same household on the same days,
and then averaged. A change that keeps its sign across the seeds says far more
than one that doesn't: seeds usually differ from each other by more than the
versions do.

Very small changes may be no change at all. The sensors do exactly the same
thing for each version, but an integration with timers of its own needn't repeat
itself to the second. To see how much one varies by itself, compare a commit
with itself under two names (`aod@ref:next` and `aod@ref:<its hash>`): one run of
Area Occupancy Detection moved lags by up to 9 seconds and shares by up to 0.1
points. A near miss can also tip over a threshold, so don't read much into one
seed.

`--score-days N` scores only the last `N` days and leaves the ones before for
the integration to learn from. Without it everything is scored, the days before
it had learned anything included.

`--save FILE` writes every seed's scores for every area, with what is needed to
run it again: the command, each version's source and commit, the Home Assistant
and harness versions, the seeds, the days lived and scored, and the text of a
profile file. It is rewritten after each seed, so a run that fails late still
has the seeds before it.

Compare commits (`@ref:`) or releases rather than `@local`: a linked checkout
that is edited part-way through gives seeds that ran different code. `compare`
warns when the checkout's commit changes, but can't see a second edit to files
that already had uncommitted changes.

To compare them over one fixed situation instead of days drawn at random, give it
a [scenario](scenarios.md#comparing-versions-over-it) with `--scenario FILE`.

### With and without a sensor

To see how much an integration relies on a kind of sensor, give one version and
what to leave out:

```bash
harness compare aod@ref:next --without motion
```

It lives the same days twice, told of everything and then not of the motion
sensors. See [Leaving sensors out](commands.md#leaving-sensors-out).

### By hand

To look into two instances yourself, build each with the same `--seed` and
`--until`, so they live identical histories, then score both:

```bash
harness new --name a --with my_thing@2026.11.0 --seed 7 --until 2026-12-01T00:00:00+00:00 --no-start
harness new --name b --with my_thing@local     --seed 7 --until 2026-12-01T00:00:00+00:00 --no-start
harness score --name a --json > a.json
harness score --name b --json > b.json
```

Score them before starting them: the live simulation draws a fresh day from
whenever it starts, so two running instances drift apart.

## Showers and baths

An integration that names what someone is doing
(`sensor.<area>_detected_activity`) can be wrong at a bathroom two ways: call
a short visit a shower because the room is damp, or miss a real shower.
`score --washing` grades that, from the truth's `showering` and `bathing`
activities and the entity's state, which is the activity's name
(`showering`, `bathing`):

```bash
harness new --name damp --profile ./damp-family.yaml --with aod   # a bathroom with damp: 16
harness score --name damp --washing 'sensor.{area}_detected_activity'
```

| Column | Meaning |
| --- | --- |
| `washes`, `detected`, `missed` | Showers and baths there were, how many it named by their own name for at least ten seconds while they went on, and the rest. |
| `delay` | Median time from a wash starting to being named. |
| `visits`, `mistaken`, `share` | Short visits (20 minutes or less) that were not a wash, how many it began naming a shower or a bath during, and that as a share. Still saying `showering` from the wash before is that wash's lag, not a mistake. |

Only areas with a wash and the entity's history get a row, and time the entity
was `unavailable` is not scored. `--washing` refuses `--entity` and
`--min-visit`, which belong to the occupancy score. The JSON keys are the
table's columns: `detected`, `mistaken` and `mistaken_share`. With nothing to
score, `--json` prints `[]` and exits 0; the table form says so and exits 1.

A room is damp by `damp:` in its [profile file](houses.md#rooms): percentage
points its humidity sits above a dry room's all day. Only humidity is
modelled; a damp room's temperature is not.

## The truth file

`truth.jsonl` in the instance has one JSON record per line, in the order
written:

| Record | Meaning |
| --- | --- |
| `{"window": [start, end]}` | Time covered. |
| `{"gap": [start, end]}` | Time not driven (a pause, a stop), taken out of what came before. |
| `{"area": "Study", "span": [start, end]}` | Someone was in the area (by name). |
| `{"activity": {"kind": "work", "area": "Study", "span": [start, end]}}` | Someone was doing something a partial sensor is tied to. |
| `{"person": {"id": "nurse", "kind": "resident", "place": "bedroom", "asleep": true, "activity": "asleep", "span": [start, end]}}` | Where one person or pet was. |

Times are ISO 8601 with a UTC offset. The activity kinds so far:

| Kind | When | For |
| --- | --- | --- |
| `work` | Someone at the desk's stays | `desk` |
| `in_bed_left`, `in_bed_right` | Each side's time in bed, asleep or awake | `bed_pad` |
| `in_bed_awake` | Anyone lying awake | `bed_pad` |
| `cooking` | The cook in the kitchen | `hob` |
| `cooking_spell` | Each dinner's whole spell, steps out included | `hob` |
| `on_sofa`, `in_chair`, `on_toilet` | The whole stays a seat was used in | seats |
| `laundry` | Someone in the utility room (the machines run with nobody there) | washer, dryer |
| `showering`, `bathing` | A stay labelled `getting ready` or `shower`, or `bath` | damp bathrooms, `--washing` |

A `person` record's `kind` is `resident`, `visitor` or `pet`; a pet is never
occupancy. Its `place` is the id of a room in the profile (not its name), `out`,
or `elsewhere`: at home, but in none of the profile's rooms. Its `activity` is
in the routine's own words and often empty. Between them, one person's records
cover all the time the harness drove. A house without a household has none, and
neither does time a [scenario](scenarios.md) played, as a script says which rooms
are occupied but not by whom.

Read it with `harness.score.read_truth(path)`, which returns a `Truth` with
`covered`, `occupied` (by area name), `activities` (by `(area name, kind)`) and
`people` (each one's stays, by id), and skips record types it doesn't know. A sensor's own on-spans are not in the
truth; they are in the recorder. A grader of your own works out "sensor off
while occupied" and "sensor on while empty" from the two.

The live simulation records the truth as covered up to what it has driven, a
minute of plan time at a time, so a simulation that is killed outright or
crashes leaves the truth covering what it did, not the day it had planned. A
clean stop (`harness stop`, Ctrl-C) also closes the truth where it stopped.
Occupancy the plan wrote beyond what was driven is ignored, as only covered
time is scored.
