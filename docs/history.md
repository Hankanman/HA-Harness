# History

An instance with no past is only half an instance: an integration that learns
from history has nothing to learn from. The harness gives a house its past in
three ways, all from the same generator, so they join up:

- **backfill** lives `--days` of history through Home Assistant before the
  first start;
- **snapshots** keep a long backfill, and catch it up to now when restored;
- **the live simulation** carries on living, in real time, while the instance
  runs.

## Backfill

`harness new --days N` (14 by default) lives the instance's past through its
own Home Assistant before it first starts (`harness/backfill.py`, in a process
of its own):

1. Boot Home Assistant from the instance directory (its configuration,
   recorder and integrations) on a clock set `N` days in the past.
2. Switch each mock sensor's helper through Home Assistant's own services
   when the generated plan says, and move the clock from one due timer to the
   next in between, so integrations' refresh and decay timers, hourly
   analyses, the recorder's statistics and daily jobs all run as if the time
   had passed.
3. Catch up to the present (or `--until`), stop cleanly so everything is
   saved, and leave the instance ready to start.

The harness writes nothing but helper states. Everything an integration
holds, and Home Assistant's own history and statistics, come from the real
code reacting to those helpers.

The clock is freezegun with `tick=True`, as Home Assistant's own test tooling
uses it, which moves wall time and the event loop's monotonic clock together.
Fast interval timers (the recorder's one-second commit) are not stopped at one
by one; they run whenever the clock passes them. Installed integrations'
debug logging is turned down to warnings for the backfill only.

Home Assistant's log for the backfill is the instance's `home-assistant.log`,
and anything the backfill process itself prints (a traceback) is in
`backfill.log`; the terminal shows progress. A failed backfill quotes the last
lines of `backfill.log`.

The recorder keeps `--days` plus a week, and at least 30 days, counted back
from the real date; for a build with `--until` in the past it also keeps the
days between there and now. So the first night's purge leaves a backfill alone,
however old its `--until`. It is a fixed number of days, so an instance left
running for weeks past that will in time lose its oldest days.

The plan ends at the moment the backfill started. The time the backfill itself
took (minutes, or hours for a long one) is lived too: once the plan is done, the
stretch since it ended is planned and replayed, and the next, until the clock
is within five minutes of now, which is only skipped over. Each pass is shorter
than the one before, because replaying is faster than real time. The truth
covers all of it, and the live simulation picks up from there.

How long it takes depends on what is installed. The bare `family` house,
with no integration watching, lives two days in about twenty seconds. With Area Occupancy Detection watching it, a
week takes about 15 minutes and a month about three hours, which is what
snapshots are for.

`--seed-db` skips the backfill and has a plugin write the history straight
into its integration's store instead, which only a plugin that implements
`seed_history` can do. Such an instance has no recorder history and no truth,
so it can't be scored.

### A day in the future

The backfill module can also be run on its own, with `--since` and `--until`.
`--until` ahead of now lives a throwaway copy into the future, which is how to
look at a late-history day without waiting for one:

```bash
harness restore family-month --name prof --no-catch-up --no-start
python -m cProfile -o day.prof -m harness.backfill instances/prof 1 \
    --seed 1234 --since <lived until> --until <a day later>
harness destroy --name prof
```

`python -m harness.backfill <instance> <days> [--seed S] [--since T] [--until T]`
takes times with a UTC offset. `days` is required but ignored with `--since`.
Pass the instance's `--seed`: the module's own default is `backfill`, a
different household.

## Snapshots

A snapshot is one zstd-compressed tar of a whole stopped instance: its
configuration, `.storage` (integrations' stores, Home Assistant's registries
and auth) and the recorder's database, with a `SNAPSHOT.json` manifest. A
month of the family house with Area Occupancy Detection is about 250 MB. Logs,
lock files and `custom_components` are left out: restoring reinstalls each
integration from the source recorded in `harness.json`, so a linked local
integration runs today's code, and a snapshot can be copied to another
machine.

```bash
harness snapshot --name lived --label family-month   # ~10 s
harness snapshots                                     # what's saved
harness restore family-month --name today --detach
```

Snapshots are kept in `instances/snapshots/<label>.tar.zst` under the
directory you run from. Taking one of a running instance stops it for the
copy and starts it again afterwards. A snapshot with the same label is
replaced.

Restoring unpacks the snapshot into a new instance, then lives the gap from
when its house last lived up to now (if that is more than a minute), so a
snapshot from weeks ago comes back current. "Last lived" is read from the
recorder's latest state, so a snapshot of an instance that sat stopped catches
up from the right place. The catch-up uses a fresh seed. `--no-catch-up`
restores it exactly as saved. If the snapshot's port is taken (the instance it
came from is still running), a free one is picked and said so; a port given with
`--port` that is taken fails before anything is restored. The port is always
pinned again to loopback, so a snapshot from before that was enforced doesn't
keep listening on every interface.

Run `snapshot`, `snapshots` and `restore` from the same directory: snapshots
live under its `instances/snapshots/`. An archive holds the instance's
`harness.json`, tokens included; the login is the fixed `dev` / `devpassword`
anyway, but treat a snapshot as giving access to the instance.

A snapshot moves between machines when its integrations came from a release
(fetched again, or from the cache) or from the checkout of the project you
restore in. One whose integration was a path (`--with path/to/...`) or a git
ref (`@ref:`) points at a directory on the machine that made it.

Restoring a snapshot of plain Home Assistant (no house) skips the catch-up,
as there is nobody to live the gap with. If the catch-up of a house fails, the
instance is left restored and `restore` reports it in one line; start it as it
is, or restore again with `--force`. Reinstalling the code is part of the
restore: if it fails (offline, a release not in the cache) an instance already
at that directory is put back as it was, and a new one leaves nothing behind.

## Live simulation

A running instance keeps living. `new`, `start` and `restore` launch the
simulation beside it: a companion process that carries the same generator
forward from now and does one thing, moving the mock sensors' `input_*`
helpers as each change falls due, as a person flipping them by hand would.
Everything else is the integrations' real code reacting to those sensors.

- It plans a day at a time and runs until the instance stops (`stop` ends it
  first). Its log is the instance's `simulator.log`.
- Turning `input_boolean.harness_pause_simulation` on in Home Assistant
  pauses it, to move the sensors by hand; off resumes. A pause survives
  restarts.
- `--no-simulate` starts an instance without it; the TUI's `p` turns it on
  and off.
- It gives up if its writes to Home Assistant have been failing for five
  minutes.
- It leaves `silent` and `offline` sensors alone, and drives the other faulty
  ones with their faults.
- Each day it plans starts from scratch (see
  [The simulated house](house-model.md)), with a fresh seed unless `--seed`
  is given.

With a household it logs people leaving and coming home, and why
(`07:55  Leo leaves (school)`), and vacation mode going on and off. Without one
it logs each room's visits starting and ending.

### Driving it yourself

`harness simulate` runs the same replay in the foreground, for a set time or
at speed. It refuses while the companion runs (they would fight over the same
helpers), so start the instance with `--no-simulate` first:

```bash
harness new --name lived --profile family --days 30 --detach   # simulating
harness stop --name lived
harness start --name lived --no-simulate --detach
harness simulate --name lived --speed 30   # 30x, for a quick look
```

Each run uses a fresh seed (or `--seed` to repeat one) and stops cleanly on
Ctrl-C.

`--speed` only packs the sensor changes closer together. Home Assistant's
clock is not sped up, so its timers still run in real time: at 30x the house
is simply very busy. Use real time to judge behaviour, and speed to see the
page move. A run at speed doesn't write the truth, so it can't be scored.

## The truth

The backfill and the real-time simulation write what they drove to the
instance's `truth.jsonl`: when each room was occupied, where each person
and pet was, and when people were doing the things partial sensors are tied to. That is what
[`score`](scoring.md) grades against.
