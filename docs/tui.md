# Terminal UI

```bash
harness tui [--root DIR]
```

`harness tui` is a dashboard over the [commands](commands.md), for the
instances in `./instances` (or `--root DIR`). The list on the left shows each
instance's state, profile and whether its live simulation is running; the tabs
on the right follow the highlighted one.

![The Overview tab: a running family instance highlighted in the list, with its URL, login, profile, seed and the plugins available](images/tui/overview.png)

Every action runs the same command you would type (`harness start --dir ...`)
in a child process, from the directory above the instances, so it behaves as
the command line does. Its output goes to the Activity tab. The UI always
passes `--detach`, so nothing it starts holds the foreground. It reads the same
files as the command line, so an instance started or stopped in another
terminal shows within two seconds.

## The instance list

Only directories under the root holding a `harness.json` are listed. A state
is one of:

| State | Meaning |
| --- | --- |
| `running` | Home Assistant is up. |
| `stopped` | Built, not running. |
| `building` | Still being built (or a build that died part-way: destroy it or rebuild it with `--force`). |
| `broken` | Its `harness.json` can't be read; the Overview tab says why. |
| `working...` | An action the UI started on it is still running. |

With no instances it says so, and `n` builds one. On a short terminal the logo
is dropped to give the list room.

## Tabs

| Tab (key) | Shows |
| --- | --- |
| Overview (`1`) | What the instance is: path, state, URL, login, profile, days, seed, time zone, integrations, and the plugins available. |
| Log (`2`) | Home Assistant's log, following as it grows. |
| Entities (`3`) | Every entity's state and when it last changed, with a filter on id, name or state. |
| Simulation (`4`) | Whether the live simulation is running, a button to start or stop it, and the simulator's log. |
| Snapshots (`5`) | The saved snapshots; snapshot the highlighted instance or restore one into a new instance. |
| Score (`6`) | Run `score`, optionally over the last N hours or with an entity template, and read the table. |
| Activity (`7`) | The output of everything the UI has run. |

![The Entities tab filtered to the living room: the mock binary sensors, cover, media player and numeric sensors beside the input helpers that drive them](images/tui/entities.png)

The entity table polls the instance every two seconds, while the tab is open
and the instance is running. A stopped instance shows an empty table, and so
does one still starting.

The logs show the last 200 lines when first opened, then follow the file once
a second. They keep 5,000 lines; a log replaced or truncated (a restart)
starts over.

![The Log tab following Home Assistant's log](images/tui/log.png)

![The Simulation tab of a simulating instance, with its stop button and the simulator's log](images/tui/simulation.png)

The Score tab takes the hours to score and an entity template with `{area}` for
the area's slug; leave the entity blank to use the installed plugin's. Enter in
either field, the button or `c` runs it.

![The Score tab grading each room's first PIR against the truth over two days](images/tui/score.png)

![The Snapshots tab with one saved snapshot](images/tui/snapshots.png)

## Keys

| Key | Does |
| --- | --- |
| `n` | Build a new instance (see [below](#building-an-instance)). |
| `s` / `x` | Start / stop the highlighted instance. |
| `R` | Restart it (stop, then start), keeping its live simulation if it had one. |
| `p` | Turn its live simulation on or off. |
| `t` | Snapshot it, asking for a label (the instance's name by default; letters, digits, `.`, `_` and `-`, and not one a snapshot already has). It is stopped for the copy, then started again. |
| `u` | Restore the highlighted snapshot into a new instance, asking for its name. |
| `c` | Score it, with what the Score tab's fields say. |
| `X` | Cancel what is running on the highlighted instance (the command gets SIGTERM, which the harness turns into a clean stop). |
| `d` | Destroy it, after confirming. |
| `o` | Open it in the browser (login `dev` / `devpassword`). |
| `:` | Run any harness command, such as one a plugin adds. Its output goes to the Activity tab, and a command with `--dir` or `--name` locks that instance like any action. `tui` is refused, and one that never ends by itself (`start`, `new` or `restore` without `--detach`, `simulate --endless`) is flagged; `X` cancels it. |
| `r` / `q` | Refresh / quit. Instances keep running when you quit; an action still running is cancelled and waited for first. |
| `1`-`7` | Switch tab. |

Keys that move the keyboard: `i` (the instance list), `/` (the entity filter),
`e` (the entities), `g` (the snapshots), `h` and `m` (the Score tab's hours and
entity), and `l` (the visible tab's log, to scroll it). `Esc` goes back to the
instance list. Typing in a field never triggers an action key. Every control
shows its key in its own label.

Start, stop, restart, the simulation, snapshot, open and destroy are greyed out
in the footer when they can't apply to the highlighted instance, and while an
action is already running on it: one action per instance at a time (turning
the simulation on or off counts). Score is greyed out without a readable
instance, restore without a snapshot, and cancel without something to cancel.

## Building an instance

![The New instance form: name, profile, days of history, time zone, integrations and the start and simulate checkboxes](images/tui/new.png)

| Field | Default | Becomes |
| --- | --- | --- |
| Name | `dev`, or `dev2`, `dev3`... if taken | `--name`. Letters, digits, `.`, `_` and `-`, not an existing instance. |
| Profile | `family` | `--profile`: the bundled houses, any a plugin adds and any in the project's `profiles/` folder. |
| Days of history | `14` | `--days`. |
| Time zone | `Europe/London` | `--time-zone`. |
| Integrations | the project's default | `--with`, comma-separated; `none` for a bare house. |
| Start it once built (`ctrl+t`) | on | Otherwise `--no-start`. |
| Simulate live (`ctrl+s`) | on | Otherwise `--no-simulate`. |

`Tab` and `Shift+Tab` move between fields, `Enter` creates and `Esc` cancels.
For anything the form doesn't offer (`--seed`, `--until`, `--port`,
`--no-frontend`, a profile file), use `:` and type the command:
`new --name ab --profile ./my-house.yaml --seed 7 --detach`.

## Errors

A failed action shows a red notice and its full output on the Activity tab.

## The project directory

The directory above the instances is the project: the UI changes into it, so
its `pyproject.toml` plugins, its `profiles/` folder, its snapshots and every
command it runs all look in the one place. `--root` may be relative
(`--root proj/instances`); it is resolved first.

## Quitting and cancelling

Quitting while an action runs asks first, then cancels what is running and
waits for it (up to twenty seconds, then kills it) instead of walking away: a
command left with nobody reading its output would die on its next line, part-way
through a build or between a snapshot's stop and its restart.
