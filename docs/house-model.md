# The simulated house

The harness models the people, not the rooms. It decides where everyone in
the house is, second by second, and the mock sensors respond to that as real
hardware would. Integrations see only the sensors and the household's
devices; the harness keeps the truth of who was where, for
[scoring](scoring.md).

Every decision is a function of the seed and the date alone, never of the
clock or the order things happen to be computed in, so two builds with the same
`--seed` and `--until` live identical histories.

The live simulation and a snapshot's catch-up live the same household as the
build's backfill (the instance's seed), so the people's plans carry on across
the joins. Each window of the live simulation is lived from a day before it
starts, so the room air, the blinds and the appliances begin where that day left
them, and a window after the first (or on a built history) restates only the
numeric readings: a playing TV, a washer mid-cycle or the lock are left as they
are rather than reset. What is not shared between windows is the sensors' own
randomness, so a reading can still step by a few tenths of a degree, or a
device can change a few minutes sooner or later than it would have, where one
window ends and the next begins.

The nights the clocks change are handled in the instance's own zone: when they
go forward, the hour that doesn't exist has no length in anyone's day, and
when they go back, the repeated hour is lived once. So are the daily
temperature swing and the day's cloud, which follow the local clock.

## The family

`family` (`harness/house/profiles/family.yaml`) is lived in by a family of
five: two working parents, a five-year-old at primary school, an
eleven-year-old at secondary school, and a nineteen-year-old at university
with a part-time job.

- **Their days.** One parent commutes three days a week and works from home
  in the study on the other two. The other does the school run, works school
  hours three days a week and collects the five-year-old on the way home.
  The eleven-year-old takes the bus, with football club on Wednesdays and
  Saturday mornings. The student's lectures move around the week; they work
  Friday-evening and Saturday shifts, go out on Friday and Saturday nights,
  and sometimes stay over at a friend's.
- **Things done together.** The school run, family dinner, the
  five-year-old's bath and story (with whichever grown-up is in), a
  Sunday afternoon out, a visit to the grandparents, the parents' night out
  with the student babysitting.
- **The calendar.** School terms and half terms, university terms,
  Christmas, Boxing Day and New Year's Day, the odd sick day, and a weekend
  away about one week in six, which the student joins about a third of the
  time.
- **The house empty.** Most Monday, Tuesday and Thursday daytimes, whenever
  the family goes out together, and a weekend away. Vacation mode goes on for
  a weekend away only when everyone has gone; if the student stays behind it
  stays off, and the house can still end up empty overnight if they go out.
- **Time at home.** Between fixed points (getting up, breakfast, dinner,
  bed) people move between rooms weighted by who they are and the time of
  day, through the hallway. The student lives in the loft room, the
  eleven-year-old in their bedroom; the five-year-old sometimes climbs into
  the parents' bed before dawn, and the parents get up in the night.
- **Visitors.** A cleaner on Thursday mornings, while the house is
  otherwise empty; grandparents some Sunday afternoons; the children's
  friends. They occupy rooms and trip sensors like anyone, but have no
  phone on the household's trackers, no person entity and no sleep sensor,
  so a cleaner is a house full of evidence with every phone saying nobody's
  home.
- **A cat.** Asleep on a bed or the sofa most of the day, in the kitchen at
  feeding times, out some nights. It is never occupancy, but a PIR catches it
  walking in and while it prowls, and an mmWave sometimes sees it.

An area is occupied by whoever's place matches its slug. A room the profile
has no area for is still part of the home, just unseen, as in a real house
where not every room has a sensor.

A house of your own can give each person their own week in the
[routine language](houses.md#routines), say where they spend their time
(`weights`), and keep pets that follow people about, stay out of rooms
`shut_to_pets`, and go along on an `out` with `with_pets: true`.

## What the sensors do

- **Doors** rest where a household leaves them, which matters because open
  counts as evidence: the bathroom door is shut while someone's in and open
  otherwise, bedroom doors are shut while someone sleeps (and some days left
  shut), the study door is shut for calls, and the front door is shut except
  at comings and goings. A shut door opens for a moment as anyone passes.
- **Appliances** are what they are: a kettle at breakfast, the oven for
  35 minutes, off five minutes before dinner, a hob that flickers as the
  cook steps in and out, a dishwasher that runs on for two hours after dinner
  (often in an empty kitchen), a washer and dryer that run with nobody in the
  utility room, a lamp while someone's up after dark, a console or monitor
  while someone's at it.
- **Media** follows visits, likelier in the evening, paused for a quick trip
  out, now and then left playing to an empty room, sometimes fallen asleep
  to in a bedroom.
- **The front door lock** is unlocked while someone's up in the day, locked
  overnight and whenever the house empties, and unlocked for a moment at
  every coming and going.
- **Blinds** open once someone's up (or with the daylight, downstairs) and
  close when someone goes up for the night, or at dusk. Moving takes twenty
  seconds.
- **A light switch button** (an `event` entity) is pressed, six times in ten,
  on walking into a room after dark that has been empty for ten minutes.
- **Power** is a smart plug under a desk: about 110 W while the PC is in use,
  2.5 W on standby, reported as it changes.
- **Wi-Fi clients** count the phones within reach of an access point.
- **The environment** is physics, a minute at a time
  (`harness/history/environment.py`): CO2 breathed into the room's volume
  and cleared by air changes (two sleepers take a small shut bedroom to
  nearly 2000 ppm), temperature led by the heating schedule and the weather,
  humidity spiking with a shower and decaying over half an hour (sitting
  higher all day in a `damp` room), and light from the sun's height, the
  day's cloud and the blinds, plus the room light.

### Motion and presence

PIRs and presence sensors behave differently, and integrations treat them
differently, so the harness models each as the hardware behaves:

- **PIR** (`motion`): people in a room alternate between moving about and
  sitting still, busier with more people awake, almost still when asleep.
  While someone moves, the PIR is triggered at random. Like most Zigbee
  PIRs, each detection holds it on for 45 s, then it is blind for 15 s. It
  also fires as someone walks in. Its "on" stretches are all 45 s, and it
  catches someone in the room only a third of the time (5-9% in a bedroom at
  night).
- **mmWave** (`mmwave`): on for as long as anyone is in the room, sitting
  still or asleep, and clears 30 s after they go. It has the odd phantom
  detection in an empty room (a fan, a curtain) and the odd dropout on a
  sleeper.
- **mmWave without phantoms** (`mmwave_steady`): the same with no phantom
  detections, so nearly every on-run is someone (or the dog) really there.
- **mmWave with a long unoccupied delay** (`mmwave_slow`): the same, holding
  the room for ten minutes after it empties, as people set them to stop
  lights going off on them.
- **PC in use** (`desk`): a presence channel that covers only part of a stay.
  Only during stays labelled `work`, it is on at the start of 72% of them
  (within 15 s) and otherwise comes on at least five minutes in, if at all.
  While on-task it alternates seated blocks (about 30 minutes) with time off
  the desk, about 25% of the time, and clears two minutes after they leave.
  The room's PIR and mmWave see them throughout.
- **Seat pressure sensors** (`sofa`, `chair`, `toilet_seat`): on in short
  bursts while someone sits (about six minutes on the sofa, ten on a chair,
  two and a half on the toilet seat), off whenever they get up or shift, so
  each covers part of a stay: roughly half the occupied time of a living
  room, a third of a kitchen's, 60% of a bathroom's. Each is used in a share
  of the stays long enough to sit through (85% for the sofa, 50% for the
  chair, 70% for the toilet seat), clears within seconds, and ignores a pet.
- **Bed pads** (`bed_pad`, two per bed): index 1 is the left side, 2 the
  right, in the order the household lists the people who sleep there. Each is
  on only while the person on its side is in bed, asleep or lying awake. A
  partner on nights leaves their side off while the other's is on; a child
  who climbs in presses neither. A pad notices someone settling within a
  minute, clears a minute after they get up, and now and then loses a sleeper
  who turns over for a few minutes. Someone lying awake barely moves, so the
  room's PIR sees almost none of it, while the mmWave and the pad see all of
  it.

In `family`, mmWave is where real homes put it: the living room (alongside its
PIRs), the bathroom (where a shower screen blinds a PIR), the parents'
bedroom and, slow, the study. The children's rooms have PIRs only. The
living room's first PIR and its mmWave are one device, a multisensor.

### Shared sensors

One sensor can belong to two rooms: a PIR at an open doorway, or one that looks
across a kitchen-diner.

```yaml
kitchen:
  sensors: {motion: 1}
dining_room:
  sensors: {}
  shares: [kitchen.motion_1]
```

There is still one sensor. It sees what happens in its own room, the kitchen, and an
integration set up for the dining room is given it as well, as if you had picked the
same entity twice. Truth and scoring don't change: each room is occupied when someone
is in it. While only the dining room is in use, the sensor stays off.

### Hold times

A PIR stays on for 45 seconds after each detection, and an mmWave for 30 seconds
after the room empties (`mmwave_slow` for ten minutes). Real ones range from a few
seconds to several minutes, and an integration may tell kinds of sensor apart by
it. A room can set its own, in seconds:

```yaml
hall:
  sensors: {motion: 3, mmwave: 1}
  hold:
    motion: {from: 5, to: 240}    # each of them its own, somewhere in between
    motion_2: 10                  # but this one exactly
    mmwave: 120
```

A range is drawn from the sensor's own name, so a sensor has the same hold in
every run and under every seed. Changing one sensor's hold leaves every other
sensor's history as it was.

After a detection a PIR is blind for 15 seconds, so it is never on for longer than its
hold time. Many real ones start the time again whenever they see someone move, and so
stay on for minutes in a busy room. `retriggers: [motion_1]` makes one do that
(`[motion]` for all of the room's). It sees the same movements either way.

### Losing someone who sits still

By default an mmWave sees anyone awake for as long as they are in the room. Many real
ones don't: they lose someone who keeps still, and find them again when they stir. A
room can say how long, in minutes, each goes on seeing someone who has stopped moving:

```yaml
study:
  sensors: {mmwave: 2, desk: 1}
  sees_still:
    mmwave_1: 45                    # hardly ever loses anyone
    mmwave_2: {from: 0.5, to: 10}   # its own, somewhere in between
```

At `0` it only sees someone stir, so it comes on in brief bursts. The time is a typical
one: half the time the sensor does better, and now and then much better.

How often someone stirs goes by what they are doing: about 60 times an hour when up and
about, 15 sitting down (at a meal, watching TV), 10 at a desk, 6 lying in bed awake and
3 asleep, and some stays are much stiller than others. That is the same for every
mmWave in the room, so two of them tend to lose someone in the same quiet spell. A gap
lasts until the person next stirs, from seconds to an hour or so. One shorter
than the sensor's [hold time](#hold-times) doesn't show.

**These numbers are assumptions.** We know of no published figures for how often such
sensors lose people. Try a wide range rather than trust one value.

A PIR's quiet spells are drawn separately, so it may see someone move in the same
minute as the mmWave beside it loses them. That makes a room with both a little easier
than a real one.

As with hold times, setting it for one sensor leaves every other sensor's history as it
was.

### Flickering

`sees_still` loses someone for one quiet spell at a time. Some sensors come and go
instead, again and again, with someone sitting there throughout:

```yaml
study:
  sensors: {mmwave: 2}
  hold: {mmwave: 5}
  flickers:
    mmwave_1: {sees: 30, loses: 20}                        # seconds
    mmwave_2: {sees: 30, loses: 20, blind: 35, every: 10}  # blind and every: minutes
```

- **`sees`** and **`loses`** are how long it is typically on and off for. It is never on
  for less than its [hold time](#hold-times), so give it a short one.
- **`blind`**, with **`every`**, has it see nothing at all for much longer now and then:
  typically for 35 minutes here, ten minutes or so after the last time.

It only does so while they sit, work or lie down, and sees anyone who is up and about.
Two people in the room are lost and found separately. It can be combined with
`sees_still` and `covers`, and leaves every other sensor's history as it was.

### Sensors that see different things

Two presence sensors in a room often disagree because they don't see the same thing. An
mmWave can cover part of a room, and a seat or a computer can be one person's:

```yaml
bedroom:
  sensors: {mmwave: 2, bed_pad: 2, desk: 1, chair: 1}
  covers:
    mmwave_1: [bed]
    mmwave_2: [desk, seats]
  used_by: {desk_1: sam, chair_1: sam}
```

- **`covers`** is a list of `bed` (asleep, or lying awake), `desk` (working) and `seats`
  (anything else done sitting down). The sensor sees whoever is there, half the time
  sees someone walking about the room, and otherwise may catch them for a moment as they
  come in. What someone is doing says where they are; for time nothing more is said of,
  the room's purpose does: at the desk in a `working` room, sitting in a `social`,
  `sleeping` or `eating` one, about the room in any other.
- **`used_by`** ties a `sofa`, `chair`, `toilet_seat`, `desk` or `media`, or an
  `appliance` that is a `screen` (a console, a monitor), to a resident or a
  visitor, by id. Nobody else sets it off. `bed_pad` is already one person's.

Both work with [`sees_still`](#losing-someone-who-sits-still), and leave every other
sensor's history as it was.

### Seeing into the next room

In an open-plan space, or through a wide opening, a sensor sees people in the room next
to its own as well. A room can say which of its PIRs and mmWaves do, and where:

```yaml
kitchen:
  sensors: {motion: 1, mmwave: 1}
  sees_into: {mmwave_1: [dining_room]}
dining_room:
  sensors: {mmwave: 1}
  sees_into: {mmwave_1: [kitchen]}
```

It sees the other room as well as its own, with the same hold time and the same faults.
`covers` is only for its own room. It works one way unless both rooms say so. The truth
stays who is in the room itself, so such a sensor is right that someone is there and wrong
about where, and every other sensor's history stays as it was.

### Using a room without leaving it

By default buttons are pressed and doors move as people walk in and out. People also do
those things and stay. A room can say how often, in times an hour while someone awake is
there, and where a door leads:

```yaml
kitchen:
  sensors: {door: 2, button: 1, appliance: 2}
  appliances: [kettle, lamp]
  mid_stay: {button: 0.5, door_1: 0.2, appliance: {from: 0.1, to: 0.5}}
  leads_to: {door_1: hall, door_2: elsewhere}
```

- **`mid_stay`** is for a `button`, a `door`, a `window`, and an `appliance` that is a `kettle`,
  `lamp` or `screen`. A button is pressed and a kettle boiled. A door, lamp or screen is
  changed from however it was, four times in ten until they leave, and otherwise for eight
  minutes or so. It is never within a minute of coming or going.
  A `window` normally opens and shuts at random, whoever is there. With `mid_stay`
  someone in the room opens it, typically for 45 minutes. Half the time they shut it
  before they go if it is still open; otherwise it stays open until someone awake is
  back. The room's CO2, temperature and humidity follow its window, so they change.
- **`leads_to`** names the room on the other side of a door, which then opens only for
  people going straight between the two. `elsewhere` is the garden: that door is shut,
  except when someone in the room opens it, for well under a minute to several, at its
  `mid_stay` rate or 0.3 times an hour. A door without `leads_to` opens for everyone who
  comes or goes, and the entrance's first door is always the front door.

People stay in the room throughout, so the truth doesn't change, and nor does any other
sensor's history, but for the air by a window. The proportions are assumptions.

### Left on

A computer or a console that is on usually means that someone is there, but people leave
them on. A room can say how often, for a `desk`, a `media` or an `appliance` that is a
`screen`:

```yaml
study:
  sensors: {desk: 1, media: 1}
  left_on:
    desk_1: {chance: 0.2, hours: 3}
```

One time in five that everyone who uses it leaves the room while it is in use, it stays
on: typically for three hours, sometimes for much longer, whoever comes and goes
meanwhile. If it is someone's (`used_by`), it goes by when they leave. It comes on top of
the few minutes a TV or a screen is sometimes left on for anyway, and leaves the truth and
every other sensor's history as they were. A `power` plug isn't affected.

### Noise and drift

Two CO2 sensors side by side don't agree. Each reading is a little off (noise),
and a cheap sensor's readings wander from the truth over weeks (drift). A room
can set both for its `temperature`, `humidity` and `co2` sensors, in their own
units:

```yaml
bedroom:
  sensors: {co2: 1, temperature: 2}
  noise:
    co2: 30                             # one standard deviation, in ppm
    temperature: {from: 0.05, to: 0.3}  # each of them its own, in between
  drift:
    co2: 80                             # up to 80 ppm too high, or too low
```

Without them, noise is 12 ppm, 0.05 °C and 0.6 %, and nothing drifts. (In a house
without people, noise is each kind's wider spread.) Drift goes slowly up and down,
taking from 10 to 60 days to come round, and carries on smoothly in a running
instance. As with hold times, a sensor has the same in every run, and changing one
sensor leaves every other sensor's history as it was.

### Untidy sensors

Every sensor is named after its room and kind, and says what it is with a device
class. In a real home many don't: they keep the name they were paired with, have no
class, or have one that says little. An integration that tells kinds of sensor apart
by either gets no help from those. A room can describe them:

```yaml
hall:
  sensors: {motion: 2, mmwave: 1}
  metadata:
    motion_1: {name: Sensor 3, device_class: none}
    motion_2: {device_class: occupancy}
    mmwave_1: {name: Hall sensor}
```

`device_class` is `none`, or for a binary sensor any of Home Assistant's classes. The
name is the entity's, and its device's unless `devices` groups it with others. The
entity id stays `binary_sensor.hall_motion_1`, and so does what the sensor does.

### Faults

Any sensor can be made to misbehave with a `faults` entry on its room:

```yaml
kitchen:
  sensors: {motion: 2}
  faults: [{sensor: motion, index: 2, kind: dropouts}]
```

| Fault | What it does |
| --- | --- |
| `silent` | Never fires; seeded idle all along. |
| `offline` | Unavailable from the start; turn on its `_online` helper to bring it back. |
| `dropouts` | Drops off the network for half a minute to ten minutes, a couple of times a day. |
| `stuck` | Sticks on for hours every few days. |
| `sticks_rarely` | The same, but only every three weeks or so. |
| `flapping` | Bursts of on/off every few seconds for a few minutes, a couple of times a day. |
| `loses_presence` | Reports nobody there for two to ten minutes at a time, about every other hour the room is occupied. It only removes what the sensor reported, so it never comes on in an empty room. |
| `timer` | Also comes on by itself 09:30-11:00 and 13:30-15:00 every day, whoever is home: a TV on a timer, for away mode to see through. |
| `unavailable_when_off` | `unavailable` whenever it would say `off`: a TV or PC that drops off the network when it is switched off. For `media`, `desk` and `appliance`. |

`family` ships with three: the kitchen's second motion sensor drops out, the
dishwasher (appliance 3) sticks on, and the living room's media is on a timer.
A fault draws from its own random stream, which has the run's `--seed` in it:
faulting a sensor leaves every other sensor's history as it was, and each
seed has its own dropouts, sticks and flaps.

Faults work on the on/off kinds of sensor (motion, presence, doors,
appliances, media and so on). A numeric sensor (temperature, CO2, power...)
only takes `silent`, `offline` and `dropouts`; the loader refuses the other
kinds for it, and an `index` past the room's count of that sensor, rather than
ignore them. The live simulation doesn't drive `silent` or `offline` sensors
at all; it drives the others with their faults.

A dead sensor is `silent` (it never fires) or `offline` (it is there but
unavailable). A room whose only PIR has died, next to one that works:

```yaml
hall:
  sensors: {motion: 1}
  faults: [{sensor: motion, kind: silent}]
kitchen:
  sensors: {motion: 1}
```

A phone can drop off too. With `phone_unavailable_when_away: true` on a
[person](houses.md#people-visitors-and-pets), their tracker and their `<name> Area` sensor are
`unavailable` while the phone is away instead of saying so. Their `person` entity,
which follows the tracker, is then `unknown` rather than `not_home`, as Home
Assistant makes it.

### Downtime

Home Assistant isn't always on. It can be off overnight, or down for five minutes
while it updates, and the house carries on without it. A profile says when, in the
house's own time:

```yaml
downtime:
  - {from: 01:00, to: 06:30}               # every night
  - {from: 13:00, to: 13:05, chance: 0.2}  # one day in five
```

The history an instance lives then stops Home Assistant at those times and starts it
again, with every sensor as the house has left it by then. What happened in between
is in no recorder and no integration saw it. `harness score` leaves that time out,
because there was nothing to answer.

- The days a `chance` picks depend on the seed and the date.
- An outage the history would begin in is left out, and one it would end in is cut
  short: an instance is always up when its history is done.
- `backfill.log` holds the warnings and errors of the whole history.
  `home-assistant.log` starts afresh each time Home Assistant does.
- It applies to the history only. The live simulation never stops Home Assistant, and
  nor does `--seed-db`. To restart it at an exact moment, use a
  [scenario](scenarios.md#restarts).

## The mock devices

Every sensor is a real entity on a real device, provided by the harness's own
integration, `harness_devices` (`harness/integration/`, linked into every
instance with a house). Each device sits in its area, and areas are on floors.
Each entity mirrors an `input_*` helper: moving the helper moves what
integrations see, which is how an instance is driven by hand or from a
script.

```text
input_boolean.mock_living_room_motion_1   ->   binary_sensor.living_room_motion_1
input_select.mock_living_room_media_1     ->   media_player.living_room_media_1
input_number.mock_living_room_co2_1       ->   sensor.living_room_co2_1
input_select.mock_hallway_lock_1          ->   lock.hallway_lock_1
input_select.mock_living_room_cover_1     ->   cover.living_room_cover_1
input_button.mock_hallway_button_1        ->   event.hallway_button_1
```

Entity ids are `<domain>.<room>_<kind>_<n>`, numbered from 1 per kind and
room.

## The household's devices

A house with people gets the devices a real household has:

| Entity | Over | What it says |
| --- | --- | --- |
| `person.<id>` | their phone's tracker | Home Assistant's own person. Someone with no phone stays `unknown`. |
| `device_tracker.<id>_phone` | `input_boolean.mock_person_<id>_phone_home` | Home or away, a few minutes late: a departure is noticed 2-6 minutes after it happens, an arrival 0-2 minutes after, and a trip shorter than that not at all. |
| `binary_sensor.<id>_asleep` | `input_boolean.mock_person_<id>_asleep` | For `sleep: binary`: a bed sensor or watch, on 5-20 minutes after they fall asleep, off a few minutes after they wake, and still on through a short wake in the night. |
| `sensor.<id>_sleep_confidence` | `input_number.mock_person_<id>_sleep_confidence` | For `sleep: confidence`: a phone sleep app's 0-100 reading every ten minutes. |
| `binary_sensor.<id>_home` | `input_boolean.mock_person_<id>_home` | Where they really are: the harness's ground truth, for comparison. |
| `binary_sensor.anyone_home` | the above | Whether anyone really is. |
| `binary_sensor.vacation_mode` | `input_boolean.mock_household_vacation` | The switch the household flips for a weekend away. |
| `sensor.<id>_area` | `input_select.mock_person_<id>_area` | Which area their phone is in, as BLE room trackers give it: 10-45 s late, blind to stays under half a minute, `Unknown` somewhere with no area, `Away` out, and now and then the room next door for a minute. |

These are template entities over helpers, because they describe people, not
devices in rooms. The vacation switch is on while nobody who lives in the
house is home, once that has lasted a day, so it follows the people of any
house, bundled or your own; visitors and the pet don't count.

## What else is in an instance

Only the components the harness needs are configured, with no
`default_config`, so an instance boots in seconds and its log is not buried in
errors from integrations nobody is testing. Each plugin's config entries are
written into `.storage/core.config_entries` before Home Assistant first starts,
with one Home Assistant area per room.

Without people (`minimal`), occupancy is generated per room as a two-state
Markov chain from the room's `occupancy`. Either way, every sensor is a second
process conditioned on that occupancy, with its own dwell times.
