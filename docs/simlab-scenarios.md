# Regression scenarios for simlab

Series of bot rounds with their conditions, seeds and criteria fixed beforehand, for the question
"what did this change do on these seeds?". They find changes to look into. They don't show that a build is safe, or what
other seeds would give. The rounds are [simlab](../tools/simlab/README.md)'s: its
descriptions, queue, parsers and statistics. `tools/simlab/scenarios/scenario.py` only writes the description
with your paths and says what the finished series showed. It starts nothing.

| Scenario | Conditions | Looked at |
|---|---|---|
| `gibraltar-retail`, `gibraltar-enhanced` | Camp Gibraltar, Project Remaster v17, `gpm_sp` 32, 47 bots, skill 0.85, 240 s | EU's and PAC's first walker at the Toll Station, stuck in the gate, stuck anywhere, rollovers |
| `cerbere-retail`, `cerbere-enhanced` | Cerbere Landing, the same mod, `gpm_sp` 16, 15 bots, skill 0.85, 240 s | tickets, control points, objects out of the world |
| `suez-retail`, `suez-enhanced` | Suez Canal, the same mod, `gpm_sp` 16, 15 bots, skill 0.85, 240 s | the same |
| `suez-titan-retail`, `suez-titan-enhanced` | Suez Canal, the same mod, Titan mode `gpm_ti` 48, 47 bots, skill 0.85, 600 s | the same (tickets are the Titans' hulls), and what "The Titan parser" below lists |

All use bot seeds 42 to 65 and world seed 1973272912, the same for both builds: 24 pairs, 48 rounds.
**Retail** is this engine with Enhanced off, not the original game. Retail and Enhanced are series
of their own and are never compared with each other here.

## Running one

Needed: two different `bf2142` builds that both have `--telemetry` and the `SIMLAB` lines, and an installation with the mod. From
the repository's root, one series at a time, in a store of its own (`run` takes everything queued in its store):

```sh
LAB=/path/to/an/empty/directory
python3 tools/simlab/scenarios/scenario.py make gibraltar-retail --series gib-retail-1 \
  --base /path/to/base/bf2142 --new /path/to/new/bf2142 --game "/path/to/Battlefield 2142" --out gib-retail-1.json
python3 tools/simlab/simlab.py --root "$LAB" submit gib-retail-1.json         # check it
python3 tools/simlab/simlab.py --root "$LAB" submit gib-retail-1.json --yes
python3 tools/simlab/simlab.py --root "$LAB" run --jobs 1
python3 tools/simlab/simlab.py --root "$LAB" compare gib-retail-1             # every metric
python3 tools/simlab/scenarios/scenario.py verdict gib-retail-1 --root "$LAB"
```

Relative paths become absolute. `--game` is simlab's default if left out; `--symbols` is for builds of another tree.
The first `submit` in a store reads the whole installation, so not while something else is being measured.

## The verdict

| | Exit code | |
|---|---|---|
| `held on these seeds` | 0 | Every yes-or-no metric of its criteria stayed within its margin, clearly enough. **Not** "no regression". |
| `WORSE on these seeds` | 1 | One of them got worse, clearly enough. It may still be by less than the margin. |
| `UNDETERMINED` | 3 | Anything else. |

2 is an error. Undetermined is never a pass. It is also the answer, with the reason, when

- a round is missing, failed, damaged or didn't repeat, or there are fewer than 24 pairs;
- a listed metric, a number too, has no value in any one of the rounds (no walker, gaps, "insufficient data"), unless another got worse;
- different seeds ended the same;
- the series' conditions aren't the scenario's, or the scenario file changed since: its hash is kept in the series' hypothesis;
- a yes-or-no metric with `seen` in its criterion is good in fewer of base's rounds than that: what base hardly has can't be seen to go;
- the scenario has numbers only. **So Cerbere, `suez-*` and `suez-titan-retail` are always undetermined**: read their lines.

The margins, new against base, on average over the pairs:

| Metric | Worse is | Margin | |
|---|---|---|---|
| `eu_arrived`, `pac_arrived` | fewer | 15 percentage points | decides |
| `titan_play`, `titans_moved` (`suez-titan-enhanced`) | fewer | 15 percentage points | decides |
| `many_stranded` (`suez-titan-enhanced`) | more | 15 percentage points | decides |
| `gate_stuck_s`, `driver_stuck_s` | more | 10 s | described |
| `foot_stuck_s` | more | 3 s | described |
| `rollover_wrecks` | more | 0.5 | described |
| `eu_tickets`, `pac_tickets` | either way | 10 | described |
| `eu_points`, `pac_points` | either way | 0.5 | described |
| `objects_out` | more | 0.5 | described |

These are practical choices made before any series was run with them, not taken from the original game.

**Numbers are described only**: means, the mean difference, the smallest and the largest difference of a pair. A rare jump
spoils any interval from 24 pairs: 240 s more in the gate in 4.2 % of the rounds is 10 s on average, and 36 % of such series don't have one.

## What "clearly enough" means

Only the pairs that got worse and better are counted, so the order of the pairs doesn't matter.

- **Held:** outcomes are put in an order in which one more gain never speaks less for the build and one more loss never more. The p-value is the
  chance of an outcome at least as good as the one seen, the largest for any true fall of 15 points *or more* and any share of pairs that
  differ. For a given chance of gains, a fall of exactly 15 is the worst case. The remaining range is cut into 500 cells, each replaced by something more likely than
  all in it, so nothing falls between them. Held needs 2.5 % or less.
- **Worse:** the exact one-sided sign test, 2.5 %.

With 24 pairs: 0 losses hold, 1 loss needs 2 gains, 2 losses need 4; 1 loss alone is undetermined; 6 losses without a gain are worse.
A trial of all outcomes for chances of loss and gain in steps of 2.5 points stays within 2.5 % for both claims (a test).
A bootstrap stood here before: with 15 % losses and no gains it was wrong in 10.6 % of the series, now in 2.0 %.
It could also give another verdict for the same pairs in another order.

**This is a yardstick for how strict the verdict is, not a promise about other seeds:**

- 2.5 % holds for *one* claim about *one* metric, for seeds drawn at random, used once. Seeds 42 to 65 weren't: they are fixed, were
  used while the bots' rules were made, and serve every change again.
- The whole answer has no error rate of its own. If one arrival really fell by 15 points or more, `held` is no likelier than 2.5 % under the same
  assumption. "Worse" by chance, from either of the two, may reach 5 %. The numbers are in neither.

**Before acting on "worse"**, look at the rounds. A statement about other seeds needs seeds nobody has looked at, drawn at random
for a finished build, and a plan of its own. Seeds 42 to 209 have been used already; 101 to 124, once named here, aren't fresh. `--bot-seeds` is for trials: `verdict`
says when the seeds aren't the scenario's own, and with fewer than 24 it is always undetermined. Whether rounds repeat at all is `simlab.py audit`'s question.

## The smallest check with the game

One pair each of `gibraltar-retail` and `cerbere-enhanced`, 4 rounds, when nothing else is being measured: `make` with
`--bot-seeds 42`, then as above with `--jobs 1`. In `compare` every metric in the table above must have a value in both builds and no pair left out.
`verdict` must say `UNDETERMINED`, "1 pairs, the scenario asks for 24": it stops there and reads no metric, so `compare` is the check.
It shows that the scenarios run, and nothing about the builds.

## Limits

- 24 pairs show large changes only. EU's walker arrives in some rounds and not in others, so builds that play differently will often be
  undetermined. Builds that play the same hold; `verdict` says how many pairs end with the same fingerprint.
- `compare` still prints bootstrap intervals and p-values for all metrics. The same reservations hold for them.
- `*_arrived` is the team's first walker within 50 m of the Toll, not its capture. When the Toll changes hands isn't recorded.
- `gate_stuck_s` counts the path follower's own flag; a walker can stand in the gate without it. `gate_s` and `gate_60` count presence.
  Neither these nor the arrival times (only there where the walker arrived) are in the verdict; read them in `compare`.
- `driver_stuck_s` includes the seconds in the gate, so the two aren't independent.
- The gate holds EU's walker in the base too. The criteria ask whether it got worse, not whether it is good.
- One mod, one layout a scenario, one world seed, the first 240 s (600 s in Titan mode), the player on EU's side.

## Suez Canal

**Which layouts.** The mod has `gpm_sp` 16, 32, 48 and 64, the same for `gpm_coop`, `gpm_cq` 16, 32 and 64, and `gpm_ti` 48. The scenario takes `gpm_sp` 16: the
level's one navigation mesh was made for it (docs/engine.md), and in the larger ones bots start or are sent off the mesh.
`gpm_sp` 48, the mod's own bots' layout with Titans, isn't Titan mode to the engine, which goes by `gpm_ti`: in a trial round of 600 s the bots took silos, but no
missile was fired and both Titans kept all their hit points. So the Titan scenario is `gpm_ti` 48.

**Titan mode with bots** needs this mod's Suez; the original's isn't covered. It runs without a window in Retail and in Enhanced:

- Retail's bots go for the silos by the areas the engine makes for every control point (the level has none for `gpm_ti`), take them and so fire
  missiles at the Titans. It has no bot play aboard them. Bots that start off the navigation mesh may stand all round:
  on seed 42 seven of 47 never moved in 600 s, 4 of EU at about -408/-64 and 3 of PAC at about 574/-316. They were alive, on foot,
  without input, their route `failed` in every sample, and not `stuck` to the game. This is this engine's Retail; the original wasn't looked at.
- Enhanced adds ways over the ground, crews and boarding (`enhanced.botTitan`).
- `eu_tickets` and `pac_tickets` are **300 until the Titan is first hit**, after that its hull's hit points left, in percent, rounded up. So a
  difference of some 200 only means that one build's Titan was never hit: look at both values, not at the mean.
- `*_points` count silos and also each Titan's own point, which never changes hands.
- 600 s are the opening: on seed 42 both shields still stood. In one Enhanced round of 2400 s they fell at 945 s (PAC) and 1933 s (EU).

### The Titan parser

`parsers/titan.py` reads the log's last lines and the recording, for Suez Canal `gpm_ti` 48 only, and refuses a round where the two
disagree. It protects **our Enhanced against an earlier build of it**. `pac_` and `eu_` name the side that acts, or whose Titan it is.

| | Metrics | Known from |
|---|---|---|
| Silos | `*_silo_captures`, `*_first_silo_s` | the silo's team, once a second |
| Missiles | `*_missile_hits`, `missiles_fired` | hits on the enemy's Titan; the log |
| Shield | `*_shield_fell`, `*_shield_fell_s`, `*_hull` | the end of the Titan's force field, near 61 % of the hull. The log says "shield up" down to 60 % |
| Its own Titan | `*_own_deck_bots`, `_s`, `_starts` | on foot at its height within 100 m of its middle, not falling, for 3 samples; `_starts` are lives first seen there |
| The enemy's Titan | `*_seen_aboard`, `*_aboard_lives`, `*_aboard_after_s`, `*_arrivals`; `shield_up_aboard_s` | the same at the enemy's with its shield down; `_arrivals` adds the shorter ones; the same with it up |
| Pods | `*_pod_exits`, `*_pod_exit_deaths` | bots leaving a pod with the enemy's shield down, wherever they land; deaths within a second of it |
| Inside | `*_consoles_broken`, `*_console_damage`, `*_core_exposed`, `*_core_destroyed` | hits on the enemy's consoles; the log's last state |
| Standing | `*_stuck_s`; `*_stranded_bots`, `*_stranded_s`; `*_idle_s` | the game's own flag; an unbroken minute on foot without input with the route `failed` or `lost` (a new search found none either); a minute without input otherwise |
| Enhanced's signs | `titan_play`, `titan_play_s`, `titans_moved`, `many_stranded`, `titan_play_shield_down_s` | 5 bot-seconds or more of known `Titan...` behaviours, on foot or flying; both Titans seen 50 m from their starts; 5 stranded bots or more |

- **A phase that wasn't reached has no value but the reason, never 0 or no**: "not reached: the enemy's shield never fell",
  "not observed long enough" under 300 s after it fell, "unknown" where a bot may be on either Titan. So none of the metrics after the shield is a
  criterion, and a round without boarding under standing shields is no loss. `compare` leaves such pairs out and counts them.
- **Aboard is a place, not a proven boarding.** Contact with the deck isn't recorded. Damage to a console by an enemy is the firmer sign.
- **A destroyed Titan is removed 100 s later, and the log then prints only the other.** Such a round is read if the recording shows the hull
  shot to 0 and drained to the wreck's end without a gap, and the log says the other side won; a line missing for any other reason is refused.
  Nobody is aboard from the moment it is destroyed, and `*_hull` is 0. The core and consoles that go down with the hull are nobody's doing, so
  `*_core_destroyed` is about a core destroyed before it. All other counts run on to the end of the recording, past the end of the round.
- `titan_play` leaves out `TitanPod`: a label can stay on through a ride. So **nothing here decides on pods, landing or play inside**; they
  are only described, and 600 s don't reach them on seed 42.
- `titans_moved` goes by places seen. A Titan that left and came back unseen between two of them passes for standing.
- Two builds whose shields fall at different times had different time to board: read arrivals and console damage next to `*_shield_fell_s`.
- `titan_play` and `titans_moved` are of one stretch: the first 600 s, or up to the first shield's fall. One cut short can show them but not deny them. They decide in
  `suez-titan-enhanced` only: Retail has neither, and 0 of 24 against 0 of 24 would pass for holding. Base must show each in 6 rounds (`seen`).
  How often it does over the 24 seeds isn't known yet; only seed 42 was played.
- `many_stranded`'s 5 lies between the 13 bots of Retail and the 1 of Enhanced on that one seed.
- A Titan's place is known at each hit on it and while a bot sits in it, and guessed in between; the nearer Titan counts if the guess can't
  change that. In the 2400 s round this never contradicted the AI's own word (`TitanAttack`, `TitanDefend` and so on) where it was sure.
- Arrivals shorter than 3 samples are counted by `TitanAttack` only, so in Retail they are missed, and one that ends between two samples
  is missed everywhere: in the 2400 s round EU has 57 arrivals, but 168 pod exits, 160 of them deaths within a second. Go by the exits.
- `*_idle_s` includes bots that stand guard or shoot. `deck_unknown_s` includes a bot stuck on a ledge far from the Titan's middle.
- Not recorded: who took a silo, which silo a missile came from, how a bot that didn't come by pod got aboard.

### The foot parser

`parsers/foot_push.py` measures bots on foot that push and don't get away, on any level and in any mode, from `ai.navigation` and `damage`.
Give it as a series' `parser`, or run it on one recording: it then lists every push with its player, ticks and place.

```sh
BF2142_GAME_DIR="/path/to/Battlefield 2142" PYTHONPATH=tools/simlab \
  python3 tools/simlab/parsers/foot_push.py mods/Project_Remaster_v17_Final round.jsonl.gz
```

**A push** is 10 s or more with the keys pressed (let go for a second at most, pressed in 80 % of the samples) within 2 m seen from above.
It is what the game's flag `stuck` is meant to say and often doesn't: a new route takes the flag down on a bot that still stands at the wall,
and nothing takes it down while `groundWalk` leads one that walks on.

| Metrics | |
|---|---|
| `foot_push_s`, `foot_try_s`, `foot_push_per_100min` | **No fight, the ones to decide by**: the pushes, the time with the keys pressed, the first a 100 minutes of the second |
| `foot_fight_*` | The same three in `Fire`: strafing on the spot and being held look much alike there |
| `foot_all_*` | The same three of both together. Its rate is that of the sums: not the sum of the two rates, nor their mean |
| `foot_push_episodes`, `_over_60s`, `_longest_s` | Pushes of one life at most 10 s and 4 m apart are one episode, if every sample between them is there |
| `foot_pinned_s` | Of the pushes, those slower than 0.75 m/s: held. The others go to and fro or slide back down a slope. Needs `every` 10 or less |
| `foot_mesh_*`, `foot_off_*`, `foot_deck_*` | Seconds pressed, pushes and the rate on the infantry mesh, on the ground beside it, aboard a Titan |
| `foot_deck_unmeasured_s` | Aboard a Titan whose own motion isn't known then: in no push, and not in `foot_deck_try_s` |
| `foot_slow_s` | 30 s pressed within 10 m, but no push: crawling along a wall, from a wall and back to it. To look at, not to decide by |
| `foot_wait_s` | 10 s within 2 m without a push |
| `foot_flag_*` | The game's flag against this: in a push, in a wait, on the move |

- **Read the three lines together.** A push belongs whole to where most of its samples are, a pressed second to its own. So a build whose bots
  only shoot more while they are held moves its pushes from the first line to the second; the third shows that nothing was won.
- **`_push_s` is a length, `_per_100min` a rate.** The length runs from a push's first sample to its last, with what lies between: up to a second
  with the keys let go, and the few samples of the other kind. The time under the rate has neither, nor any waiting, so a build whose bots wait more
  doesn't look better. The rate is thus no share: one who does nothing but push gets 6000 and, with gaps, more. The length grows with the round
  and the bots in it: compare it between rounds as long and as full only. The rate doesn't, but over little pressed time it jumps.
- `compare` takes the mean of the rounds' rates. All rounds as one is the sum of the lengths by the sum of the pressed times, another number.
- **On the mesh** is the bots' own question (`NavMesh::findPolygon`): a floor at most 5 m below or 2 m above. The recording doesn't have it, so the
  parser reads the level's `Infantry.qtr`. It knows the mod from the log, not the installation: a series with a `game` of its own needs `BF2142_GAME_DIR`.
  A round whose bots walk mostly off the mesh is refused: that is another level's mesh.
- **Aboard, places are from the Titan's**, or a bot at a wall would seem to walk with it. A Titan's motion is certain where it went
  at full speed or not at all between two places known, and 10 s after its hull was shot to 60 %; else the time is unmeasured:
  in `foot_deck_unmeasured_s` without a fight, in no number with one.
- **Both arms need the same `every`.** At 30 a push loses up to 2 s at its ends and ends with the first sample without a key: some 5 to 10 % less in all.
- **A missing record isn't a let-go of the keys.** A sample that isn't there ends the push and the episode, and its time is in no number.
  Most often the bot sat in a vehicle for a moment: getting in and out over and over is no push.
- Not told apart: a wall, a prop, a vehicle or a mate in the way; a bot that pushes on purpose.
- A fall in `foot_push_s` alone is no success: bots that give up pushing do that too. Read `foot_wait_s`, `foot_slow_s` and the round's own aims next to it.

## Not covered yet

There is no scenario for these, because no parser gives a number:

| | What is missing |
|---|---|
| Cerbere, Suez: stuck vehicles, rollovers, arrivals | A parser: `gibraltar` refuses other levels. The series record the telemetry it would read, so kept rounds can be used. |
| When and by whom the Toll is captured | An event for a control point's change of owner. |
| Titan: boarding and after as a verdict | Rounds long enough for the shields to fall; the parser reads them, but 600 s don't reach it on seed 42. |
| Shooting | `ai.combat` and `damage` record shots and hits, but no parser pairs them or gives accuracy. |
| Camera | Nothing is recorded, and rounds here have no window. |
| Network volleys | `--telemetry` is for local rounds; hosting and joining are refused. |

A new scenario is a file beside the others: `spec` as for simlab without `series`, `arms` and paths, and
`criteria` with a metric that exists in every round, `good` (`higher`, `lower`, for a number also `either`) and `margin` (below 1 for yes or no); a yes-or-no metric may add `seen`, the rounds in which base must be good. Add its name to the test.

## Checking the scripts

Without the game, some 20 s (simlab's own tests don't include these):

```sh
python3 -m unittest discover -s tools/simlab/scenarios -p 'test_*.py'
```
