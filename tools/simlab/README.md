# simlab: series of bot rounds

Runs headless `--simulate` rounds of two builds with the same seeds, keeps
every result with all it depends on, and compares the builds in pairs. Python 3.9
or later, standard library only; macOS (`otool`) or another POSIX system.

```sh
python3 tools/simlab/simlab.py submit spec.json         # check the description, show what it needs
python3 tools/simlab/simlab.py submit spec.json --yes   # queue it (--retry-failed: the failed rounds too)
python3 tools/simlab/simlab.py run [--jobs 3]           # run the queue, 4 rounds at once at most (see below); Ctrl-C is safe
python3 tools/simlab/simlab.py status [series]
python3 tools/simlab/simlab.py pause                    # stops the rounds where they are (memory stays taken)
python3 tools/simlab/simlab.py resume
python3 tools/simlab/simlab.py compare series
python3 tools/simlab/simlab.py audit series --count 5   # run finished rounds again, compare how they end
```

The queue and the logs are in the workspace's `work/simlab`, else where `--root`
or `SIMLAB_ROOT` says. Nothing there is deleted by itself. `run` starts no round
with less than 15 GiB free. It doesn't look at the power source: pause by hand.

`run` and `audit` run 3 rounds at once, and 4 at most. A machine that can take more (or
should take fewer) says so outside the repository, in `~/.config/simlab.json`
(`$XDG_CONFIG_HOME/simlab.json` where that is set):

```json
{"jobs": 8}
```

That is then both the most and what is used without `--jobs`; `--jobs` still asks for fewer.
From 1 to the number of the machine's cores; anything else in the file is an error, and no
round starts. How many ran at once is kept with each attempt but is no part of a round's
key, so results made with another number are used again.

## The description

[`examples/gibraltar-telemetry.json`](examples/gibraltar-telemetry.json). Paths are absolute.

| Field | |
|---|---|
| `series`, `hypothesis`, `primary_metric` | Set before the first round. Another hypothesis, metric, seed list or build is a new series with a new name. |
| `arms` | Two: a program's path, or `{"binary", "symbols", "note", "disable"}`. `symbols` is this tree's unless given; `disable` is in "An experiment on one build" below. |
| `scenario` | `mod`, `level`, `mode`, `size`, `bots`, `skill`, `seconds`; optional `play` (0, 1, 2), `enhanced`, `enhanced_settings`, `unlock_all`, `console`, `env`, `telemetry`. |
| `scenario.telemetry` | `{"categories": ["vehicle", "damage"], "every": 30, "filter": "team=2"}`, the last two optional: the game's [`--telemetry`](../../docs/telemetry.md). Left out, nothing is recorded and the round's key is what it always was. |
| `bot_seeds`, `world_seeds` | `"42-65,100"` or a list. A bot seed also moves where players spawn. 0 is refused: the game would take its usual seed instead. |
| `parser` | A file of `parsers/` besides `common`; optional. |
| `game`, `profile`, `timeout` | The installation (default: this tree's), a settings directory to copy for each round (default: empty), seconds of running time (default 1800). Don't give a profile with a login in it: it is copied. |

## What counts

- **A round is done** when the game returned 0 and printed one `SIMLAB-START`
  and then one `SIMLAB-END`: the ordered seeds, mod, level, mode, size, number of
  bots, skill, player's team and Enhanced on or off, and all `seconds * 30` ticks, or fewer
  if the round really ended (`round_end` with `round_ended` true). Anything else is
  `failed` and stays so until `--retry-failed`. Only a timeout or a kill from outside is
  tried once more.
- **Not confirmed by the game:** `enhanced_settings`, `console`, `env` and `unlock_all`
  (which does nothing) are passed on and are part of the key, but a misspelt one
  isn't refused. Look into a log before trusting a series that depends on one.
- **A result is used again** only for the same build, libraries, symbols, game
  files, profile, scenario, seeds and system. A library whose place can't be told
  is an error. Using a result again is not a repeat of the round: `audit` is.
- **`audit`** runs finished rounds afresh and compares the ticks, tickets,
  fingerprint and every metric of the series' parsers. A difference makes the run
  `nondeterministic` and leaves it out. It adds no observations. Without the accepted round's
  log whole, or with logs no parser can read, there is no verdict.
- **Telemetry, where ordered,** is a file of the attempt, kept compressed beside the log
  (`logs/<n>.telemetry.gz`) with its SHA-256 and checked with it. A round without a whole one
  (ordered categories, rate, filter, seeds and level, no line missing, its end, all ticks) or
  with one the game gave up is `failed`,
  not a round where nothing happened. `audit` compares the recordings byte for byte.
- **A whole recording isn't proof that everything is in it.** The checks above are of the file: lines, order,
  end, conditions. Whether a 0 is one is the parser's to show from another source; `gibraltar` holds the deaths
  against the game's own count, the rollovers against the wrecks, and says "insufficient data" where they differ.
- **The time limit** is on the game's own running time as its owner process measured it, pauses left out,
  however late the dispatcher looks. It looks ten times a second and counts to the last look that found
  the game alive, so an end that much past the limit may pass.
- **A metric without a value** is left out with its reason, per pair. A log the
  parser can't read doesn't make the round a failure, but the series stops, so
  that no more rounds are spent on a question they can't answer.
- **Different seeds, one fingerprint** in one build: the series stops and isn't
  compared.
- One seed only lines up the start of the two rounds. After the first difference
  they go their own ways, so pairs reduce the spread little.

A finished run has exactly one accepted attempt behind its result; an
interrupted round starts over, so a round may *execute* more than once.

Each round has an owner process that alone signals the game, its own child. It
ends the game when the dispatcher dies. If the owner is killed too, the game
keeps its lock: the round waits until that process ends, and nobody is
signalled by a stored process number. A *paused* game left like that never
ends by itself; `run` says where its number is written.

## Limits

- Local rounds without a window only. Both builds need the `SIMLAB` lines, so the
  base too must contain that change; older logs can't be imported.
- `reason` is always `time` here: `round_end` and `next_map` (left with the round still on,
  never accepted) need a playlist. A round decided
  early keeps ticking to the end; `round_ended` says so.
- The fingerprint doesn't cover everything (hit points, points' owners, most of
  the bots' state). Equal fingerprints aren't proof of equal rounds.
- Libraries opened by name at run time (`dlopen`) aren't seen, apart from the
  embedded Python's own library.
- The first `submit` reads the whole installation. After that every file gets a
  `stat` before and after each round; `compare` shows the time as "our checks".
  To be measured before anything is made of it.

## An experiment on one build

An arm's `disable` switches parts of the bots' strategy off, each on its own (the game's `--lab-disable`):

| | |
|---|---|
| `synthetic_areas` | The strategic areas made from the control points where a level has none of its own for the mode and size (Suez Canal `gpm_ti` 48 and `gpm_cq`, for two). With authored areas it changes nothing. |
| `nearest_flag_goal` | The nearest control point as the goal of a bot whose side has no order for it. Enhanced's own Titan goals come before it and stay. |

So the two arms may be the same program:
[`examples/suez-synthetic-areas.json`](examples/suez-synthetic-areas.json).
`disable` is part of the round's key; an arm without it keeps the key, and the kept results, it always had.
The game repeats what is off in `SIMLAB-START` and in the telemetry's `begin`, and a round where that differs from
what was ordered is `failed`: a build that doesn't know the switch can't pass for one with it off. Outside a
headless local `--simulate` the game refuses the option; nothing in a profile, the menu or the console sets it.

`bot_decisions` reads `ai.anti_air` and `ai.bail_out` ([docs/telemetry.md](../../docs/telemetry.md)), both, without a
filter: aircraft tracked, locked and chased, what kept the bots' triggers up, **shots that really went off**; and bots in
danger, what they wished, and **what became of them**. Its metrics are listed in the file. For one recording, by weapon:

```sh
PYTHONPATH=tools/simlab python3 tools/simlab/parsers/bot_decisions.py round.jsonl
```

`foot_push` reads `ai.navigation` and `damage` of any level: bots on foot that push and don't get away, by where they really
were, on the navigation mesh, beside it and aboard a Titan. Use it rather than the game's `stuck` for them:
[docs/simlab-scenarios.md](../../docs/simlab-scenarios.md), "The foot parser".

## Gibraltar

`common` works on any build: tickets, control points, kills, deaths, objects out of
the world. `gibraltar` (arrival at the Toll, time in the gate, stuck and wedged bots,
vehicles lost to a rollover) reads the telemetry of any build that has `--telemetry`:
`ai.navigation`, `vehicle` and `damage`, at least once a second, no filter. When the Toll
changes hands isn't in it.

`gibraltar_gate`, for older diagnostic builds, asks the same of the log. It
needs a once-a-second trace the ordinary build **doesn't print**; with an ordinary
build it gives no values. Both arms must be diagnostic builds with
the same probe, made by the workspace's `work/gib-integration/build3.py`. This change
replaced two lines it patches (`BF2142_WORLD_SEED` does what `GIB_WORLD` did):

```sh
cd ../../../work/gib-integration      # from the root of this repository
sed -e '/GIB_WORLD/d' -e '/GIB_SPAWN/d' build3.py > build4.py
python3 build4.py new                 # -> bf2142-new, from the tree and build/release as they are
```

Don't set `GIB_EXIT` (it leaves before `SIMLAB-END`). A parser is a file with
`METRICS = {name: "binary" or "number"}` (`"number if arrived"`: only a round where the binary
`arrived` holds has one, and `compare` says so with the share that arrived) and `parse(path)`, which returns each metric's value or
a string that says why there is none, and raises `ValueError` for a log it can't read.
With `TELEMETRY = (categories it needs)` it is `parse(path, recording)`, and a series
that doesn't record them is refused; [`telemetry.py`](telemetry.py) reads the recording.

## Acceptance

Done once without a window, on 28 December 2026: Camp Gibraltar, Remaster, bot seeds 42 to 47. To repeat it, from the
repository's root, in this order (into a build directory of its own if `build/release` is the one you play with):

```sh
python3 -m unittest discover -s tools/simlab -p 'test_*.py'
nice ninja -C build/release -j 6 bf2142 bf2142_tests
BF2142_GAME_DIR="$PWD/source/Battlefield 2142" nice build/release/tests/bf2142_tests SimulationReport
BF2142_GAME_DIR="$PWD/source/Battlefield 2142" nice build/release/tests/bf2142_tests Telemetry
```

Then with the game:

1. **Nothing changed by default.** Build the parent commit elsewhere. For
   `BF2142_BOT_SEED` 42, 43 and 44, without and with `--enhanced`, both builds print the
   same `state fingerprint`:

   ```sh
   BF2142_BOT_SEED=42 ALSOFT_DRIVERS=null nice <bf2142> --game "$PWD/source/Battlefield 2142" \
     +modPath mods/Project_Remaster_v17_Final +level Camp_Gibraltar +gameMode gpm_sp +mapSize 32 \
     --bots 47 --bot-skill 0.85 --play 2 --no-movies --nosound --simulate 240 | grep -E 'SIMLAB|fingerprint'
   ```

2. **The world seed is applied.** The same with `BF2142_WORLD_SEED=1973272912` gives the
   same fingerprint, with `BF2142_WORLD_SEED=5` another; with 0 the program ends with an
   error. With `--host` the variable is ignored.
3. **Rounds repeat.** A series of 6 pairs without `parser`, its primary metric from `common`, then:

   ```sh
   python3 tools/simlab/simlab.py submit spec.json --yes
   python3 tools/simlab/simlab.py run --jobs 1
   python3 tools/simlab/simlab.py audit <series> --count 12 --jobs 3
   ```

   All 12 must end the same. During another `audit`, `pause`, wait, `resume`: again the same.
4. **Interruption.** `kill -9` the dispatcher in the middle of a series: its games end,
   and the next `run` finishes the series.

If step 3 fails, don't use kept results as a control until the cause is found.

The telemetry's own list is in [docs/telemetry.md](../../docs/telemetry.md#acceptance).
