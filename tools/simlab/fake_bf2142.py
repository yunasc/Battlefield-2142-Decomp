"""Stands in for bf2142 in test_simlab.py: takes the same arguments and prints
the lines simlab reads, numbers made up from the seeds. It misbehaves on
--console "fake <what> [argument]", with "@<bot seed>" only in that seed's rounds.
The tests put a #! line before it.
"""
import hashlib
import json
import os
import signal
import sys
import time

ARM = 0  # the tests' second build has 1
WITH_VALUE = ("--game", "+modPath", "+level", "+gameMode", "+mapSize", "--bots", "--bot-skill", "--play", "--console", "--simulate",
              "--telemetry", "--telemetry-every", "--telemetry-file", "--telemetry-filter", "--lab-disable")

options, fakes, enhanced = {}, {}, False
arguments = iter(sys.argv[1:])
for argument in arguments:
    if argument == "--console":
        command, _, seed = next(arguments).partition("@")
        if command.startswith("fake ") and seed in ("", os.environ["BF2142_BOT_SEED"]):
            _, what, *rest = command.split()
            fakes[what] = rest[0] if rest else ""
    elif argument in WITH_VALUE or argument.startswith("+enhanced."):
        options[argument] = next(arguments)
    elif argument == "--enhanced":
        enhanced = True
    elif argument not in ("--no-movies", "--nosound", "--unlock-all"):
        sys.exit(f"unknown option {argument}")


def first_time(what):
    """Whether `what`'s file wasn't there yet: for what happens once."""
    if what not in fakes:
        return False
    try:
        open(fakes[what], "x").close()
        return True
    except FileExistsError:
        return False


assert os.path.isfile("symbols/BF2142.exe.console.csv") and os.path.isdir(os.environ["BF2142_CONFIG_DIR"])
world, bot = int(os.environ["BF2142_WORLD_SEED"]), int(os.environ["BF2142_BOT_SEED"])
if "wrong-seed" in fakes:
    bot += 1
start = {"v": 1, "world_seed": world, "ai_seed": bot, "spawn_seed": bot, "mod": options["+modPath"], "level": options["+level"],
         "mode": options["+gameMode"], "size": int(options["+mapSize"]), "bots": int(options["--bots"]),
         "skill": float(options["--bot-skill"]), "play": int(options.get("--play", 0)), "enhanced": enhanced, "load_ms": 12.5}
if "--lab-disable" in options and "ignores-disable" not in fakes:
    start["disabled"] = options["--lab-disable"]
if "fewer-bots" in fakes:
    start["bots"] -= 1
if "no-start" not in fakes and "backwards" not in fakes:
    print("SIMLAB-START " + json.dumps(start), flush=True)
if "exit" in fakes:
    sys.exit(int(fakes["exit"]))
if "kill" in fakes or first_time("kill-once"):
    os.kill(os.getpid(), signal.SIGKILL)
if "hang" in fakes or first_time("hang-once"):
    time.sleep(600)
if "sleep" in fakes:
    time.sleep(float(fakes["sleep"]))
if "stderr" in fakes:
    print("a complaint", file=sys.stderr)

state = "same" if "same-fingerprint" in fakes else f"{world} {bot} {enhanced} {options.get('--console')} {options.get('--lab-disable')}"
digest = hashlib.sha256((state + (str(time.time_ns()) if "other-fingerprint" in fakes else "")).encode()).hexdigest()
ticks = int(options["--simulate"]) * 30
end = {"v": 1, "ticks": ticks, "requested_ticks": ticks, "reason": "time", "round_ended": False, "sim_ms": 50.0,
       "tickets": [int(digest[:2], 16), 100 + ARM * 10], "fingerprint": digest[:16]}
if "short" in fakes:
    end["ticks"] -= 1
if "ended-short" in fakes:  # as a playlist's round: over, then the next map
    end.update(ticks=ticks - 1, reason="round_end", round_ended=True)
if "left-short" in fakes:  # the same reason with the round still on
    end.update(ticks=ticks - 1, reason="round_end")
if "left-late" in fakes:
    end.update(reason="round_end")
if "ended-early" in fakes:  # over, and its ticks went on
    end.update(round_ended=True)
if "no-tickets" in fakes:
    del end["tickets"]
if "nan" in fakes:
    end["sim_ms"] = float("nan")
if "odd-reason" in fakes:
    end["reason"] = "tired"
if "requested-short" in fakes:  # agrees with itself, not with what was ordered
    end["ticks"] = end["requested_ticks"] = ticks - 30
if "--telemetry" in options and "no-telemetry" not in fakes:
    def line(t, category, name, **more):
        return {"t": t, "c": category, "e": name, **more}
    records = [
        line(0, "telemetry", "begin", v=1, hz=60 if "telemetry-hz" in fakes else 30, categories=options["--telemetry"].split(","), every=int(options["--telemetry-every"]),
             filter=options.get("--telemetry-filter"), level=start["level"], mode=start["mode"], size=start["size"], enhanced=enhanced,
             **({"disabled": options["--lab-disable"]} if "--lab-disable" in options and "telemetry-not-disabled" not in fakes else {}),
             world_seed=world + ("telemetry-of-another" in fakes), ai_seed=bot, spawn_seed=bot),
        line(1, "vehicle", "appeared", object=7, type="eu_fav", team=2, x=time.time_ns() if "other-telemetry" in fakes else 1, y=0, z=0),
        line(1, "telemetry", "start"),
        *(line(t, "vehicle", "state", object=7) for t in range(30, end["ticks"] + 1, 30)),
        line(1 + end["ticks"] - ("telemetry-short" in fakes), "telemetry", "end",
             reason="closed" if "telemetry-closed" in fakes else {"round_end": "next_map"}.get(end["reason"], "time"))]
    if "telemetry-odd-event" in fakes:
        records[3]["e"] = "exploded"
    if "telemetry-gave-up-before" in fakes:
        records[3] = line(30, "telemetry", "incomplete", why="x")
    if "telemetry-two-starts" in fakes:
        records[3] = line(30, "telemetry", "start")
    if "telemetry-no-start" in fakes:
        del records[2]
    records[-1]["lines"] = len(records) - 1
    if "telemetry-incomplete" in fakes:
        records[-1] = line(records[-1]["t"], "telemetry", "incomplete", why="the disk is too slow")
    lines = [json.dumps({"n": n, **record}) + "\n" for n, record in enumerate(records)]
    if "telemetry-gap" in fakes:
        del lines[3]
    if "telemetry-no-end" in fakes:
        del lines[-1]
    with open(options["--telemetry-file"], "x") as file:
        file.write("".join(lines)[:-5 if "telemetry-cut" in fakes else None])
kills = time.time_ns() % 1000000007 if "other-kills" in fakes else 3
if "no-result" not in fakes:
    print(f"after {options['--simulate']} s: tickets PAC {int(digest[:2], 16)}, EU {100 + ARM * 10}; control points: 201:PAC 203:- 205:EU")
    print("  2 objects out of the world")
    print(f"  Bot One  PAC alive  at 1.00/2.00/3.00 kills {kills} deaths 1, 10 rounds fired, 2 hit")
    print("  Bot Two  EU  dead   at 4.00/5.00/6.00 kills 1 deaths 3, 20 rounds fired, 4 hit")
line = "SIMLAB-END " + json.dumps(end)
print(line[:30] if "cut" in fakes else line, end="" if "cut" in fakes else "\n", flush=True)
if "twice" in fakes:
    print(line, flush=True)
if "backwards" in fakes:
    print("SIMLAB-START " + json.dumps(start), flush=True)
