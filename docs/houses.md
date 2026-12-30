# Houses

A house, or **profile**, says which rooms exist, which mock sensors each has,
and who lives there. It is the single source of truth for an instance: the
Home Assistant areas and devices, the generated configuration, each plugin's
config entry and the history are all derived from it.

## Choosing a house

```bash
harness profiles                                  # what there is
harness new --profile family                      # a bundled house, by name
harness new --profile ./my-house.yaml             # a file
harness new --profile mine                        # profiles/mine.yaml in the project
```

`--profile` is a path when it ends in `.yaml` or `.yml`, and a name
otherwise. The houses on offer are:

1. the four bundled with the harness (below);
2. every `.yaml` and `.yml` file (in any case) in a `profiles/` folder of the
   directory you run the harness from, offered by the `name:` inside it;
3. any a [plugin](plugins.md) adds.

The loader checks a file as it reads it and says where the fault is
(`people[0].age: a whole number from 0 (got 'forty')`). It refuses a key given
twice (YAML would let the second win silently), a `true`/`false` written as
text (`'false'` is not false), weights that are all zero, a fault's `index`
past the room's sensors, `adjacent` or `wifi_covers` naming a room that isn't
there (or the room itself), a `let` that shadows `wake` or `bed`, and a pet
that follows itself or a pet listed after it.

A routine is also planned for 400 days under three seeds when a file is
loaded, so a branch that fails only now and then (in an odd week's draw) is
found at load, not in the middle of someone's simulation; the bundled houses are
tried under one, to keep start-up quick. A name used before it is set names its
place in the file.

A name can't be offered twice. A file in `profiles/` that fails to load, or
reuses a name, is named in a warning on stderr and left out; the other files
and every command still work.

An instance built from a file path keeps its own copy (`profile.yaml`), so it
still opens if the file moves. One built from a name looks the name up each
time it is opened, so run the harness from the same project.

## The bundled houses

Each is a YAML file in `harness/house/profiles/` that doubles as a worked
example.

| Profile | Contents |
| --- | --- |
| `family` | The default. Nine rooms, one for each the household uses, lived in by a family of five on the harness's built-in roles. Away mode is pointed at the household's vacation switch. A TV comes on by itself twice a day, a kitchen sensor drops out and the dishwasher sticks on now and then (see [Faults](house-model.md#faults)). |
| `couple` | Eight rooms on two floors, fitted unlike the family's (no mmWave downstairs, a PIR-only bedroom, an mmWave-only en suite): a nurse on rotating shifts, a partner working from home and a dog. |
| `home` | Thirteen rooms on two floors with three dogs, a dog walker and two adults whose weeks are written out in the [routine language](#routines). The only bundled house that shows it. |
| `minimal` | One social room, motion only, nobody living there. Fastest to boot. |

## A profile file

```yaml
name: my-house                  # lower-case letters, digits and -
description: Sam and a dog
rooms:
  hall:
    purpose: passageway
    floor: ground
    entrance: true              # the front door is here
    sensors: {motion: 1, door: 1}
  lounge:                       # the key is the room's slug
    purpose: social             # what it is for
    floor: ground               # basement, ground, first or loft
    volume: 40                  # m³, for the air
    adjacent: [hall]
    sensors: {motion: 1, mmwave: 1, temperature: 1}
  bedroom:
    purpose: sleeping
    floor: first
    sensors: {motion: 1}
layout:
  doors: [[hall, lounge], [hall, bedroom], [hall, elsewhere]]
people:
  - id: sam
    name: Sam
    bedroom: bedroom
    sleep: binary
    routine:
      - {wake: "07:00 ±15m", bed: "23:00 ±20m"}
      - when: {weekday: mon-fri}
        out: [{label: work, from: "08:15 ±10m", until: "17:30 ±20m"}]
pets:
  - {id: rex, name: Rex, follows: [sam]}
```

Unknown keys are errors everywhere, and a mistake is reported with where it
is: `people[0].routine[2].stays[1].room: no room 'attic'`.

### Top level

| Key | Required | Meaning |
| --- | --- | --- |
| `name` | yes | What `--profile` calls it: lower-case letters, digits and `-`. |
| `description` | | One line for `harness profiles`. |
| `rooms` | yes | The rooms, by slug. |
| `layout` | | How the rooms connect. |
| `week` | | Draws shared by everyone, made once a week. |
| `people` | | The residents. |
| `visitors` | | People who come and go: a cleaner, a dog walker. |
| `pets` | | Animals. |
| `integrations` | | What the house asks of an integration, by its plugin's name. See [For an integration](#for-an-integration). |
| `downtime` | | When the house's Home Assistant is off, day by day. See [Downtime](house-model.md#downtime). |

A house with no `people` is an empty house whose rooms are occupied at random
(as `minimal` is): every room then needs an `occupancy`. Visitors and pets need
residents.

### Rooms

The key is the room's slug. It becomes the area's id and the start of every
entity id in it (`binary_sensor.<slug>_motion_1`), so it must be lower-case
letters, digits and `_`, starting with a letter (`living_room`, not
`Living Room`).

| Key | Default | Meaning |
| --- | --- | --- |
| `purpose` | required | What it is for: `social`, `food_prep`, `eating`, `sleeping`, `bathroom`, `working`, `passageway`, `utility`, `garage` and so on. Integrations may read it; Area Occupancy Detection does. |
| `sensors` | required | `{kind: count}`, from the kinds [below](#sensor-kinds). |
| `name` | the slug in title case | The area's name. |
| `floor` | none | `basement`, `ground`, `first` or `loft`. |
| `volume` | `40` | Cubic metres, for CO2 and humidity. |
| `adjacent` | `[]` | Neighbouring rooms, for integrations that use adjacency. |
| `entrance` | `false` | The front door is here. At most one room. |
| `appliances` | `[]` | What its `appliance` sensors are, in order: `dishwasher`, `dryer`, `hob`, `kettle`, `lamp`, `oven`, `screen`, `washer`. |
| `damp` | `0` | Percentage points the room's humidity sits above a dry room's all day: a bathroom that stays humid. From -40 to 40; readings are held to the helper's 0-100 range. |
| `devices` | each sensor its own device | Groups of sensors that are one device: `[[motion:1, mmwave:1]]` for a multisensor. |
| `sees_still` | never loses anyone | How long its mmWaves go on seeing someone who sits still, in minutes: `{mmwave: 10}`. See [Losing someone who sits still](house-model.md#losing-someone-who-sits-still). |
| `flickers` | steady | An mmWave that comes and goes while someone sits still: `{mmwave_1: {sees: 30, loses: 20}}`. See [Flickering](house-model.md#flickering). |
| `covers` | the whole room | Which part of the room an mmWave sees: `{mmwave_2: [desk]}`. See [Sensors that see different things](house-model.md#sensors-that-see-different-things). |
| `sees_into` | its own room only | Other rooms a PIR or mmWave also sees: `{motion_1: [dining_room]}`. See [Seeing into the next room](house-model.md#seeing-into-the-next-room). |
| `used_by` | anyone | Whose a seat, computer, TV or `screen` is, by id: `{chair_1: sam}`. |
| `mid_stay` | never | How often someone who stays in the room uses its buttons, doors, windows and appliances, in times an hour: `{button: 0.5}`. See [Using a room without leaving it](house-model.md#using-a-room-without-leaving-it). |
| `leads_to` | the way in | Where a door leads: another room, or `elsewhere` for the garden: `{door_1: elsewhere}`. |
| `left_on` | | How often a `desk`, a `media` or a `screen` is left on when whoever used it goes, and typically for how long: `{desk_1: {chance: 0.2, hours: 3}}`. See [Left on](house-model.md#left-on). |
| `faults` | `[]` | Misbehaving sensors: `{sensor: motion, index: 2, kind: dropouts}`. See [Faults](house-model.md#faults). |
| `hold` | each kind's own | How long its PIRs and mmWaves hold on, in seconds: `{motion: 90}`. See [Hold times](house-model.md#hold-times). |
| `retriggers` | none | Which of its PIRs hold on again each time they see someone move: `[motion_1]`, or `[motion]` for all. See [Hold times](house-model.md#hold-times). |
| `noise` | each kind's own | How far its `temperature`, `humidity` and `co2` readings scatter, in their unit: `{co2: 30}`. See [Noise and drift](house-model.md#noise-and-drift). |
| `drift` | none | How far those readings wander from the truth, likewise: `{co2: 80}`. |
| `shares` | `[]` | Other rooms' sensors that are this room's too: `[kitchen.motion_1]`. See [Shared sensors](house-model.md#shared-sensors). |
| `metadata` | tidy | What a sensor is called and says it is, for one that isn't set up neatly: `{motion_1: {name: Sensor 3, device_class: none}}`. See [Untidy sensors](house-model.md#untidy-sensors). |
| `wifi_covers` | | Rooms a `wifi_clients` access point here can see. |
| `occupancy` | | For a house with no people: `{night, morning, day, evening}` probabilities of being occupied, and optionally `visit` (mean minutes, default 35) and `weekend` (a scale, default 1). |

### Sensor kinds

| Kind | Entity | What it is |
| --- | --- | --- |
| `motion` | `binary_sensor`, motion | A PIR. |
| `mmwave` | `binary_sensor`, occupancy | An mmWave presence sensor, with the odd phantom. |
| `mmwave_steady` | `binary_sensor`, occupancy | The same, without phantoms. |
| `mmwave_slow` | `binary_sensor`, occupancy | The same, holding for ten minutes after the room empties. |
| `desk` | `binary_sensor`, occupancy | A PC in use, only while someone works there. |
| `bed_pad` | `binary_sensor`, occupancy | A pressure pad under one side of a bed; give a bed two. |
| `sofa`, `chair`, `toilet_seat` | `binary_sensor`, occupancy | Seat pressure sensors. |
| `door`, `window` | `binary_sensor`, door / window | Contact sensors. |
| `appliance` | `binary_sensor`, power | An appliance running; say which in `appliances`. |
| `media` | `media_player` | A TV or speaker. |
| `lock` | `lock` | The front door lock. |
| `cover` | `cover` | A blind. |
| `button` | `event` | A light switch button. |
| `temperature`, `humidity`, `illuminance`, `co2` | `sensor` | The room's air and light. |
| `power` | `sensor`, power | A smart plug under a desk. |
| `wifi_clients` | `sensor` | Phones within reach of an access point. |
| `custom_binary`, `custom_numeric` | `binary_sensor` / `sensor` | Generic sensors for integrations with free-form inputs. |

What each does is in [The simulated house](house-model.md#what-the-sensors-do).

### Layout

| Key | Meaning |
| --- | --- |
| `doors` | Pairs of rooms with a door between them; `elsewhere` is the garden or the street. People walk the shortest way through them. Without `doors`, every walk passes through a room called `hallway`. |
| `unsensored` | Rooms people use that have no sensors (a utility room, a pantry). They aren't areas, but people go there. |
| `places` | Maps the generic room names the built-in roles use (`hallway`, `kitchen`, `living_room`, `bathroom`, `study`, `utility`, `bedroom`) onto your rooms: `{living_room: lounge}`. Only needed with `role:` people. |
| `also_used` | Rooms that residents with a `role:` use as well as those in `places`: `[laundry, loft_bathroom]`. How often goes by the room's `purpose`. Someone with `weights` of their own goes by those. |
| `shut_to_pets` | Rooms a pet never follows anyone into. |

### People, visitors and pets

| Key | For | Default | Meaning |
| --- | --- | --- | --- |
| `id` | all | required | Lower-case letters, digits and `_`; their entities are named from it. |
| `name` | all | required | Their name. |
| `bedroom` | residents (required), visitors, pets | pets: `bedroom` | Where they sleep. |
| `routine` | residents, visitors | | Their week, in the [routine language](#routines). |
| `role` | residents, visitors | | One of the harness's built-in day plans instead of a routine. Give one or the other. |
| `sleep` | residents | `none` | Their sleep sensor: `binary` (a bed sensor or watch), `confidence` (a phone sleep app's 0-100) or `none`. |
| `phone` | residents, visitors | residents `true` | Whether they carry a phone the household's trackers see. |
| `phone_unavailable_when_away` | residents | `false` | Their phone's tracker and room sensor are `unavailable` while it is away. |
| `does_laundry` | residents | `false` | Who runs the washer and dryer. |
| `age` | all | `40`, pets `5` | |
| `weights` | all | the role's | How likely they are to be in each room when at home. One set, or one each for `morning`, `day`, `evening` and `late`. Rooms may be `elsewhere`. |
| `kind` | pets | `dog` | `dog` or `cat`. |
| `follows` | pets | | Ids of people (or earlier pets) to keep company with; the first at home wins. |

The built-in roles, as `family` and `couple` use them, are
`office_parent`, `school_run_parent`, `infant`, `secondary`, `student`,
`shift_worker` and `home_worker` for residents, and `cleaner`, `guest`,
`secondary_friend` and `infant_friend` for visitors. They follow the family's
shared calendar (dinner, the school run, weekends away) and expect the rooms
named in `places`. They never spend time in a room they don't know, such as a second
bathroom, unless `also_used` lists it; they may still walk through it.

### For an integration

`integrations` holds settings for the integrations you install in the house, under
their plugin's name. Each is read by that plugin when it is installed, and ignored
otherwise.

```yaml
integrations:
  aod:
    away_entity: lounge.custom_binary_1
```

| Key | Meaning |
| --- | --- |
| `aod.away_entity` | The entity Area Occupancy Detection's away mode follows: an entity id the house has (`binary_sensor.vacation_mode`, `input_boolean.mock_lounge_custom_binary_1`), or a room's sensor (`lounge.custom_binary_1`). It has to be a `binary_sensor`, `input_boolean` or `switch`. |

`harness new` refuses an entity the house doesn't have. `family` uses its vacation
mode without being told.

## Routines

A routine is a list of blocks applied in order. Within a block, `when` and
`chance` are checked first; the other keys are then applied in the order they
are written.

| Key | Meaning |
| --- | --- |
| `when` | Conditions, all of which must hold: `weekday` (`mon-fri`, `[sat, sun]`), `weekend` (true on bank holidays), `school` (a school day), `week` (a name from `week`), `not` and `any`. |
| `chance` | A probability, 0 to 1. |
| `let` | Names for times: `{up: "07:45 ±10m"}`. |
| `wake`, `bed` | When they get up and fall asleep. A resident must have both every day. |
| `out` | Time away: `{label: London, from: "07:12 ±20m", until: "18:54 ±30m"}`, with optional `chance`, and `with_pets: true` to take the pets. |
| `stays` | Time at home in a room: `{room: study, label: work, from: "08:48", until: "12:24"}` or `for: 20m`, with optional `chance`. |
| `present`, `absent` | For visitors: `present: {from, until}` when they are about (away the rest of the day), or `absent: <label>` for a day they don't come. |
| `first` | A list of blocks; only the first whose `when` and `chance` hold applies. It is how to write "otherwise". |

A stay or an out that ends before it starts is dropped.

### Times

A time is a clock time (`06:24`) or a name set earlier that day by `let`,
`wake` or `bed`, then any number of durations added or taken off
(`wake + 3m`, `up - 1h30m`), then `±` (or `+-`) the jitter's standard
deviation: `"19:00 ±8m"`. Durations are `20m`, `1h`, `1h30m`. Names are
case-insensitive.

Days run from 04:00 to 28:00: a time past `24:00` is after midnight, so a
night out ends at `"25:30"`. Quote anything with a space in it.

### Weeks

The `week` section holds draws made once a week (Monday to Sunday) and shared
by everyone, so a household agrees:

```yaml
week:
  london: {pick: mon-fri, count: {1: 4, 2: 4, 3: 2}}   # 1-3 weekdays, weighted
  early: {one_of: [wed, thu]}                          # one day
  away: {chance: 0.17}                                 # a week that is or isn't
```

Read one with `when: {week: london}`.

### The calendar

`weekend` is Saturday, Sunday, Christmas Day, Boxing Day and New Year's Day.
`school` is a weekday outside a fixed set of English school holidays (the
same dates every year). The family's roles also use university terms and a
weekend away about one week in six.

### Checks

Every day is drawn from the seed and the date alone, so a history is
repeatable. When a file is loaded every routine is tried on 400 days, to catch
one that leaves a resident without a wake or bed time; that check uses one
seed, so a rare branch can still fail later with another.

## Made-up houses

Something tuned on four houses may only work in them. `harness invent` makes up
more, each an ordinary profile file to read, edit or live in:

```bash
harness invent houses --count 20                      # varied-1234 to varied-1253
harness new --profile houses/varied-1240.yaml
```

The same seed gives the same house. They differ in:

- **who lives there**: one person to a family of five, sharers and retired people,
  who work out, at home or nights, study, or go to school; dogs and cats;
  friends, cleaners and dog walkers;
- **their weeks**: their own hours, meals, evenings out, weekends away and
  holidays;
- **the building**: flats to three storeys, now and then with a basement, open
  plan or not, en suites, utilities, studies, and guest rooms that are hardly
  used;
- **the sensors**: a few or dozens. Most houses have rooms with sensors but
  nothing that detects people, and many have rooms with no sensor at all;
- **how good they are**: hold times, noise, drift, faults, untidy names, and
  sometimes a Home Assistant that is off now and then.

### Imperfect presence sensors

By default a made-up house's mmWaves never lose anyone who is awake. With `--sensors
mild` or `--sensors rough` they are more like real ones:

```bash
harness invent rough --count 20 --sensors rough
```

- each has its own [`sees_still`](house-model.md#losing-someone-who-sits-still): around
  45 minutes for `mild`, and around 7 for `rough`, where they run from nearly perfect to
  one in ten that only sees people stir;
- some [cover part of the room](house-model.md#sensors-that-see-different-things), and
  some have another mmWave, a bed pad, a sofa, chair or computer sensor beside them.

`--sensors lifelike` has presence sensors like `rough`'s, but one in five
[flickers](house-model.md#flickering) instead; half its PIRs [hold on
again](house-model.md#hold-times) while someone is busy; some of either [see into the
next room](house-model.md#seeing-into-the-next-room); and people [use the room while
they stay in it](house-model.md#using-a-room-without-leaving-it): they press buttons,
switch lamps, shut doors and open windows without leaving, and a kitchen's door sensor
may be on the back door. Some computers, TVs and consoles are one person's or [left
on](house-model.md#left-on), and one presence sensor in ten sticks on every few weeks.
It is **still being added to**, so the same seed may give other sensors in the next
release. `plain`, `mild` and `rough` stay as they are.

It is the same house with the same people, who live the same days, so you can compare
good sensors with bad ones. A room's other sensors stay as they are, but for the noise of
its temperature, humidity and CO2 where a second mmWave is added. Keep a seed's homes
of every level on the same side of a split: they are one home, though their `like` can
differ.

The proportions are believable guesses, not taken from any survey of homes. No
real home was used.

## Profiles as code

A plugin's `profiles()` can build houses in Python, from the `Profile`
dataclass in `harness.profiles`. That is the way to vary a bundled house:

```python
from dataclasses import replace

from harness.plugins import Plugin
from harness.profiles import PROFILES, Profile


class OurHouse(Plugin):
    name = "our_house"  # the same as its key below
    requires = ()  # it installs nothing

    def profiles(self) -> list[Profile]:
        return [replace(PROFILES["couple"], name="ours", description="Our house")]


plugin = OurHouse
```

```toml
[tool.harness.plugins]
our_house = "~/harness/our_house.py:plugin"
```

A profile's name must not be one already offered: not `couple`, `family`,
`home` or `minimal`, nor one in `profiles/`. An instance built from a plugin's
house can only be opened from the project whose plugin offers it.

The harness's own tests build their variants of the bundled houses this way,
one change at a time (`tests/variants.py`).

## Privacy

A house description of a real home, with its routines, says when that home is
empty. Keep one out of any public repository: put it in your own `profiles/`
folder and add that to `.gitignore`, or keep it outside the project and pass
its path.
