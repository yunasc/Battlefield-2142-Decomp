# Telemetry

What bots, vehicles and damage did in a round, one JSON object a line, in a file
of its own. For questions that used to need a build with its own trace ("where
do they get stuck", "what destroyed it"). Off unless asked for: without
`--telemetry` there is no file and each hook is one pointer test. It only
watches: no hook changes the game or draws a random number.

```sh
bf2142 --game "$G" +level Camp_Gibraltar +gameMode gpm_sp +mapSize 32 --bots 47 --simulate 240 \
  --telemetry ai.navigation,vehicle,damage --telemetry-file round.jsonl
bf2142 --game "$G" +level Cerbere_Landing +gameMode gpm_sp +mapSize 16 --bots 15 --play --view \
  --telemetry vehicle,damage --telemetry-filter 'team=2,type=eu_fav*' --telemetry-every 15
```

| Option | |
|---|---|
| `--telemetry <categories>` | Any of `ai.navigation`, `vehicle`, `damage`, `ai.combat`, `spawn`, `ai.anti_air`, `ai.bail_out`, separated by commas. |
| `--telemetry-file <path>` | A file that isn't there yet (default `telemetry-<time>.jsonl` in the working directory). The rounds after the first in one session go to `<name>-2.jsonl`, `<name>-3.jsonl`. |
| `--telemetry-every <ticks>` | How often `state` and `move` are written, 1 to 9999 (default 30, a second). Everything else is written when it happens. |
| `--telemetry-filter <conditions>` | `player=<id>`, `object=<id>`, `team=<0-2>`, `type=<template>` (without case; a last `*` for any end), separated by commas. Several of one kind: any of them; different kinds: all of them. It tests what the line is *about* (the victim, not the attacker). |

Local rounds only, with `--simulate` or in a window, Retail and Enhanced.
`--host`, `--connect`, `--demo`, `--screenshot` and `--keys` are refused; a round
on a server started from the menu gets no file and says so. A wrong option ends
the program. When the file can't be made, a round with `--simulate` ends with an error; one in a window
says so and goes on without a recording.

## A whole file

Every line has `n` (0, 1, 2, ...: none is missing), `t` (`GameWorld::ticks()`, 30 a
second), `c` (the category) and `e` (the event). The recording's own lines have
`c` = `telemetry` and pass every filter:

| `e` | |
|---|---|
| `begin` | First. `v` (1), `hz`, `categories`, `every`, `filter`, `level`, `mode`, `size`, `enhanced`, `world_seed`, `ai_seed`, `spawn_seed`; `disabled` only in an experiment with `--lab-disable`. Before the first tick. |
| `control_point` | One for each: `point`, `team`, `x`, `y`, `z`, `radius`, as they are at `start`. Later owners aren't recorded. |
| `start` | Everyone has joined. `--simulate`'s ticks count from here. |
| `end` | Last. `reason` (`time`, `next_map`, `closed`), `lines` (those before it). |
| `incomplete` | Last instead of `end`: the recording was given up; `why`. |

**No `end`: the file isn't whole** (a crash, a kill, a disk that is full or too slow, over
1 GiB). `telemetry.records` refuses it and simlab never counts such a round.
An `end` says that no line is missing, not that every kind of event was there to be written: a 0 needs another source. The reason is
said on stderr too, and `--simulate` then returns 1.

The game's thread only puts text into a block of 64 KiB. A full one goes to a thread that
does nothing but write, through a ring of 64 (4 MB, made when the file is opened): handing
it over takes no lock, no file and no new memory. (A vehicle or bot seen for the first time does take a little.) When the ring is full, a round in a window
**doesn't wait**: the recording stops there, the game goes on. A headless round, which
nobody plays, waits for the disk. The end of a round, a change of map
and closing the window wait until all is written, in a window for 5 s at most (the wait for the writer only:
making the file, for one, is the game's thread's and has no limit): then the writer is
left to a disk that doesn't answer, the file has no `end`, and until the writer ends there is no other recording:
the rounds until then are played without.
A slow one makes a headless round's `sim_ms` longer. A
crash loses what was still in memory.

A value the game doesn't know is `null`, never 0 or a guess. Object and player
ids are the round's. An object's isn't used twice; a player's is given again
after he leaves, `created` isn't.

There are no names, no paths and no clock in the file: the same round gives the
same file.

## Events

Most have `object`, `type` (its template) and `team`; places are `x`, `y`, `z`.

### ai.navigation

Bots only, as they are when the bots have decided, which is before the world's
tick: `t` is the tick just over.

| `e` | |
|---|---|
| `route` | The path became another one: `route` is `found`, `failed` (no path), `lost` (a reroute found none) or `none` (dropped); the goal, `waypoints`, `plans` (paths asked for so far in this life). Not written while it searches, nor again for the same goal within 1 m. |
| `stuck` | The path follower's own flag went up: no progress for 10 s on foot (2 m) or 20 s driving (4 m) while trying to move. |
| `freed` | The flag went down. `why`: `moved`, `no_input` (it stopped trying), `move_over` (another goal, an arrival, the end of the move), `replanned`, `no_path`, `lost`, `reset`, `dead`, `gone`. **Only `moved` means that it got away.** `null` when several went by in one tick. |
| `move` | Every `--telemetry-every` ticks: place, `yaw`, `seat` (`null` on foot), `driving`, `throttle`, `strafe`, `sprint`, `behaviour`, `route`, `stuck`, `plans`. In a vehicle the place is the vehicle's. |

### vehicle

| `e` | |
|---|---|
| `appeared`, `gone` | In the world's vehicles or out of them (fixed guns too), however it came. |
| `enter`, `seat`, `leave` | A player's; `seat`, and `from` for a change within one vehicle (`null` for the bot a player swaps with). `leave` says `why`: `exit`, `killed`, `vehicle_gone`, `pod_launched`, `pod_over`, `landed`. Parachutes and drop pods count. |
| `wrecked` | Destroyed; `attacker` (a player or `null`). The wreck stays until `gone`. |
| `state` | Every `--telemetry-every` ticks: place, `yaw`, `up` (1 upright, 0 on its side, -1 on its roof), `speed` (m/s), `hp` (`null` without armour), `wreck`, `emp`, `crew` (a player or `null` for each seat). |

### damage

| `e` | |
|---|---|
| `hit` | Hit points really changed: `before`, `after`, `lost`, `destroyed`, `cause`, `attacker`, `weapon`, `projectile`, `source` (the object that struck or blew up), `player` for a soldier, `part` for a Titan's part or a shield cell. |
| `death` | A soldier died: `vehicle` if he sat in one, `attacker`. Riders of a destroyed vehicle die without a `hit`. |

`cause`:

| | |
|---|---|
| `projectile`, `blast` | A round's own hit; an explosion (`projectile` for a round's, `source` for a vehicle's or prop's). |
| `rollover`, `fire`, `water` | Lying on its roof or side; burning below its critical damage; in water. |
| `collision_ground`, `collision_object`, `crushed` | The ground (a fall too); a vehicle or another object (being run over too). |
| `kill_material`, `titan_hull`, `combat_area`, `abandoned` | A Titan's shield and the like; a Titan's closed hull; out of the combat area; left standing too long. |
| `part_damaged`, `part_wrecked`, `parent_wrecked`, `wreck` | A Titan's armour handing damage on; its wreck wearing away. |
| `script` | Set lower by a script (not for a Titan's parts). |
| `unknown` | The place that took them doesn't say. |

Not here: repairs, and the draining of ordinary wrecks.

### ai.combat

| `e` | |
|---|---|
| `target` | A bot's target became another: `target` (a player or `null`), `target_team`, `target_object`, `target_type`, `why` (`dead`, `gone`: the bot itself). As it is at the end of the bots' turn. |
| `shot` | A weapon went off, by anyone: `player` (`null` for a seat's automatic gun), `ai`, `seat`, `weapon`, `gadget`. One line a firing, however many rounds leave. |

Titan silos, drones, sentry guns and commander strikes don't come through here.

### spawn

| `e` | |
|---|---|
| `join`, `left` | A player: `created`, `ai`. |
| `soldier` | Spawned: `player`, `created`, place, `vehicle` when straight into one. |
| `vehicle` | From a spawner: `spawner`, `control_point`, place. |

### ai.anti_air

Why bots do or don't shoot at aircraft. An aircraft is a vehicle whose AI template is `ITAir`, with somebody in
it; a Titan isn't one. Written when something in it changes, not every tick.

| `e` | |
|---|---|
| `engage` | A bot whose target sits in an enemy aircraft: `seat`, `target`, `target_object`, `target_type`, `distance` (now), `weapon`, `lockable` (a lock-on weapon is up), `lock` (`none`, `tracking`, `locked`), `lock_target` (what the lock is on: not always the target) and `gate`. `target` `null`: over; `why` `dead`, `gone` or `released` (below) for the bot itself. |
| `shot` | A weapon of a bot with such an engagement **really went off**: `seat`, `weapon`, `target_object`. Written as it fires, one line a firing like `ai.combat`'s; that it was aimed at the target it doesn't say. |
| `launch` | A heat seeker fired, by anyone (`ai`) and at anything: `weapon` (the one that fired), `projectile`, `lock_target`, and `locked_on`, what it chases from the start (`null`: the lock wasn't closed). |
| `exposed` | An aircraft: the closest an enemy's `lock` on it is, and whether an enemy's seeker is `chased` after it. `lock` `null`: nobody in it any more. As the bots look, before the world's tick: an aircraft left in the same tick as a `launch` is still open there. |

`gate` is what kept the trigger up when the bot last ran its fire plan. **`allowed` is leave to fire, not a shot:** the
weapon may still be cooling or between two rounds, so count `shot` and `launch`. The first that holds, in this order:
`weapon_not_in_hand`; `not_in_sight`; `too_near`, `too_far`; for a guided weapon on foot `no_lock`, `lock_tracking`, `off_aim`; for any other
`overheated`, `blast` (an explosive that could catch a friend or has no clear way, and 10 s after for a soldier), `off_aim`, `mate_in_line`, `pose` (just changed), `waiting` (the reaction time at a new target, or after a mate crossed). `too_far` is also a target no arc reaches. `no_rounds` (an empty magazine) goes before all.
`null`: the plan with the trigger didn't run for a second: another behaviour, a seat without a gun, or a pilot, whose attack runs have a plan of their own.

### ai.bail_out

A bot in a vehicle in danger: its hull at 0.4 or less (`critical`, where retail's bots call "bail out"), over 4 s in a commander's
strike (`strike`), or told by a human to get out (`ordered`).

| `e` | |
|---|---|
| `decision` | **A wish, no exit yet.** Each time the bot weighs its seats (`BBChange`) in danger: `health` (0 to 1), `aboard`, the three reasons, `choice` (`out`, `seat`, `vehicle`: another one, `stay`), `leave` and `current` (what the way out and its seat are worth), `urgency` (of the change) and `behaviour` with `behaviour_urgency` (what then ran: with anything but `Change` the wish came to nothing). |
| `ended` | What became of it, written as it happens: `why`, `ticks` since the first decision, `decisions`. `left`: **got out of that vehicle alive** (or the vehicle went from under it; `vehicle`'s `leave` says which). `dead`: died in it. `over`: no danger at a later look, still in it. `gone`: left the round while in it. `released`: a script took it from the bots (`deactivate`), it plays on. None before `end`: still in it as the recording ended. |

A bot that dies before it weighs its seats has no line here: `damage`'s `death` has them all.

## Reading it

[`tools/simlab/telemetry.py`](../tools/simlab/telemetry.py): `records(path)` gives the
lines and raises for a file that isn't whole. Places of a level (a gate, a
bridge) belong in the reader: see
[`parsers/gibraltar.py`](../tools/simlab/parsers/gibraltar.py).

## Limits

- A path follower's facts only: pilots, Titan walks (`titanGunWalk`) and pods steer
  without one, so they have no `stuck`; their `move` lines are there.
- Two changes of a bot's target or route in one tick are one line. Stuck flags are counted, so none is lost.
- What a script does to an object without the damage routine shows only as `script`, or not at all.
- A new category or event is a line at the place it happens and its name in `EVENTS` of `telemetry.py`, which refuses
  those it doesn't know; a new cause is only the line; a changed meaning of a field is a new `v`.

## Acceptance

Done on 28 December 2026 without a window: 1 on Camp Gibraltar and with seed 42 on Cerbere Landing, 2 on
Gibraltar, 3 and 4 in part (8 turns of 90 s: by instructions nothing with it
off, by time the spread was too wide to tell). Not done: all of 5 and
8 (a window), the disk images of 6, 7. After the build and
`bf2142_tests Telemetry` and `FrameStats` (the first takes in the tests in `GameWorldTest.cpp` and `BotsTest.cpp`):

1. **The same rounds with and without.** `BF2142_BOT_SEED` 42, 43 and 44, Camp
   Gibraltar and Cerbere Landing, Retail and `--enhanced`: without telemetry, with
   all five categories, and with `--telemetry-every 1`. The `state fingerprint`,
   tickets, kills and deaths of the three must be equal. (`simlab audit` can't tell:
   it repeats a round with the same telemetry.)
2. **The same file twice** for one seed (`cmp`).
3. **Off costs nothing measurable.** The parent commit against this one without
   `--telemetry`: ten 240 s rounds each, taking turns, one at a time; compare the
   medians of `sim_ms`. More than 1 % apart: look at the hooks.
4. **On, headless.** The same with the categories Gibraltar needs, then all five: `sim_ms`, the peak
   memory (`/usr/bin/time -l`) and the file's size. Memory must not grow with the length of the round.
5. **On, in a window: does it play the same?** The release build on mains power, nothing else
   running, one map, size, number of bots, resolution and settings, in the middle of a fight
   (Camp Gibraltar 32, 47 bots, at the Toll, and Cerbere Landing), Retail and Enhanced.
   `BF2142_FRAME_STATS=60`; leave out the first minute, then five minutes each: off, on (all five), on
   with `--telemetry-every 1`, in turns, three times each. Compare p95 and p99 of `frame` and
   `ticks`, the maximum and the frames over 50 ms; with vsync on `frame` hides the
   difference, `ticks` doesn't. Passed when on and off lie within the spread of the three
   repeats and there are no new hitches. The samples of all bots and vehicles fall into
   one tick in 30: at 60 frames a second that is 1.7 % of the frames, which p99 sees, above 100 it is
   not. So hold the rate at 60, or go by the maximum of `ticks` and by `--telemetry-every 1`.
6. **Broken on purpose.** `kill -9` during a round, a small full disk image, in a window a disk image on a slow
   drive: no `end`, the game plays on, and `telemetry.records` refuses the file.
7. **Against the old trace.** One seed of Gibraltar with a diagnostic build and `gibraltar_gate`,
   and with `--telemetry` and `gibraltar`: arrival, `gate_s` and stuck seconds within a second or two.
8. **Several rounds:** a round with `--view`, closed by hand (`reason` `closed`), and two maps from the menu (two files).
