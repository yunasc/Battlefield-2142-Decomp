"""The opening of Camp Gibraltar: the first walkers' way to the Toll and the
gate on it, and bots that push without moving.

Needs the once-a-second trace of a diagnostic build (CP/WNEW/W/P/F/DEATH
lines); the ordinary build doesn't print it. See the README, "Gibraltar". A log
without the whole trace is refused: a line that is missing would otherwise read
as "didn't arrive" or "0 seconds stuck".

The trace doesn't name a wreck: it is work=0, which an EMP gives too. So a walker
that is work=0 up to its last line counts as wrecked from the first of these.
"""
import gzip
import json
from math import ceil, hypot

METRICS = {
    "eu_arrived": "binary", "pac_arrived": "binary",        # the team's first walker came within 50 m of the Toll
    "eu_arrival_s": "number if eu_arrived", "pac_arrival_s": "number if pac_arrived",  # when, if it did
    "gate_s": "number", "gate_stuck_s": "number", "gate_60": "binary",  # EU's first walker in the gate's box
    "driver_wedged_s": "number", "driver_stuck_s": "number", "driver_kmh": "number",
    "foot_wedged_s": "number", "foot_stuck_s": "number", "foot_mps": "number",
    "deaths": "number",
    "toll_first_change_s": "number",
}

LEVEL = "camp_gibraltar"  # other levels have points of the same numbers
TOLL = (203, 305)  # the control point's id in the level's two layouts
NEAR = 50.0
TEAMS = {"pac": 1, "eu": 2}


def wedged(track, inputs, radius, seconds):
    """Seconds spent beyond `seconds` of pushing within `radius` metres."""
    count, at, since = 0, None, None
    for t in sorted(track):
        alive, x, z = track[t][:3]
        if not alive or inputs[t][0] <= 0.1 or at is None or hypot(x - at[0], z - at[1]) > radius:
            at, since = (x, z), t
        elif t - since >= seconds:
            count += 1
    return count


def steps(track):
    """Metres from each second to the next, where both are there."""
    for t, (alive, x, z, *_) in track.items():
        if t + 1 in track:
            alive_next, x_next, z_next = track[t + 1][:3]
            yield alive and alive_next, hypot(x_next - x, z_next - z)


def parse(path):
    toll = toll_id = toll_change = seconds = level = None
    first, born, gone = {}, {}, {}  # team -> its first walker; walker -> when it came and went
    walkers = {}                    # walker -> second -> (x, z, stuck, working)
    places, inputs = {}, {}         # bot -> second -> ...
    deaths = 0
    with gzip.open(path, "rt", errors="replace") as log:
        for line in log:
            a = line.split()
            if not a:
                continue
            if a[0] == "CP":
                t, point = float(a[1]), int(a[2])
                if t == 0 and point in TOLL:
                    toll, toll_id = (float(a[5]), float(a[6])), point
                elif t > 0 and point == toll_id and toll_change is None:
                    toll_change = t
            elif a[0] == "WNEW":
                first.setdefault(1 if a[3].startswith("as") else 2, a[2])
                born.setdefault(a[2], float(a[1]))
            elif a[0] == "WGONE":
                gone.setdefault(a[2], float(a[1]))
            elif a[0] == "W":
                walkers.setdefault(a[2], {})[int(a[1])] = (float(a[3]), float(a[5]), "stuck=1" in a, "work=0" not in a)
            elif a[0] == "P":
                places.setdefault(a[2], {})[int(a[1])] = (
                    a[4] == "1", float(a[5]), float(a[7]), a[8] != "veh=0", "stuck=1" in a)
            elif a[0] == "F":
                throttle, strafe, sprint = (float(v) for v in a[3][len("in="):].split(","))
                inputs.setdefault(a[2], {})[int(a[1])] = (max(abs(throttle), abs(strafe), sprint), "drv=1" in a)
            elif a[0] == "DEATH":
                deaths += 1
            elif a[0] == "SIMLAB-START":
                level = str(json.loads(line.split(" ", 1)[1])["level"]).strip("/").lower()
            elif a[0] == "SIMLAB-END":
                seconds = json.loads(line.split(" ", 1)[1])["ticks"] // 30
    if toll is None or not places:
        raise ValueError("the log has no trace of Camp Gibraltar: the ordinary build doesn't print one, "
                         "both arms must be diagnostic builds")
    if level != LEVEL:
        raise ValueError(f"the log is of {level}, not of Camp Gibraltar")
    if seconds is None:
        raise ValueError("the log has no SIMLAB-END")
    covered = {t for track in places.values() for t in track}
    if not covered.issuperset(range(1, seconds + 1)):
        raise ValueError(f"the trace leaves out {len(set(range(1, seconds + 1)) - covered)} of {seconds} seconds")
    if any(set(track) != set(inputs.get(bot, ())) for bot, track in places.items()):
        raise ValueError("the trace's P and F lines don't go together")

    out = {"deaths": deaths, "toll_first_change_s": "the Toll never changed hands" if toll_change is None else toll_change}
    for team, number in TEAMS.items():
        walker = first.get(number)
        track = walkers.get(walker, {})
        until = gone.get(walker, seconds + 1)
        for t in sorted(track, reverse=True):
            if track[t][3]:
                break
            until = t
        track = {t: sample for t, sample in track.items() if t < until}
        gate = [stuck for x, z, stuck, _ in track.values() if 134 < x < 143 and 48 < z < 60]
        arrivals = [t for t, (x, z, *_) in track.items() if hypot(x - toll[0], z - toll[1]) < NEAR]
        why = None
        if walker is None:
            why = f"the {team} team had no walker"
        elif not set(track).issuperset(range(ceil(born[walker]), ceil(until))):
            why = f"the {team} walker's trace has gaps"
        out[f"{team}_arrived"] = why or bool(arrivals)
        out[f"{team}_arrival_s"] = why or (min(arrivals) if arrivals else f"the {team} walker never arrived")
        if team == "eu":
            out["gate_s"] = why or len(gate)
            out["gate_stuck_s"] = why or sum(gate)
            out["gate_60"] = why or len(gate) >= 60

    driver = {"wedged": 0, "stuck": 0, "s": 0, "m": 0.0}
    foot = {"wedged": 0, "stuck": 0, "s": 0, "m": 0.0}
    for bot, track in places.items():
        pushed = inputs[bot]
        driving = {t: p for t, p in track.items() if p[3] and pushed[t][1]}
        walking = {t: p for t, p in track.items() if not p[3]}
        driver["wedged"] += wedged(driving, pushed, 4, 20)
        driver["stuck"] += sum(p[4] for p in driving.values())
        driver["s"] += len(driving)
        driver["m"] += sum(d for _, d in steps(driving))
        foot["wedged"] += wedged(walking, pushed, 2, 10)
        foot["stuck"] += sum(p[4] and p[0] for p in walking.values())
        foot["s"] += sum(p[0] for p in walking.values())
        foot["m"] += sum(d for alive, d in steps(walking) if alive and d < 12)  # not a respawn's jump
    out.update({
        "driver_wedged_s": driver["wedged"] if driver["s"] else "no bot drove",
        "driver_stuck_s": driver["stuck"] if driver["s"] else "no bot drove",
        "driver_kmh": driver["m"] / driver["s"] * 3.6 if driver["s"] else "no bot drove",
        "foot_wedged_s": foot["wedged"] if foot["s"] else "no bot walked",
        "foot_stuck_s": foot["stuck"] if foot["s"] else "no bot walked",
        "foot_mps": foot["m"] / foot["s"] if foot["s"] else "no bot walked",
    })
    return out
