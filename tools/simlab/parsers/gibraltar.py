"""The opening of Camp Gibraltar from the game's own telemetry: the first
walkers' way to the Toll and the gate on it, and bots that push without moving.

The same questions as gibraltar_gate.py, which needs a diagnostic build. The
places are the level's and are known here only, not in the game. When the Toll
changed hands isn't in the telemetry. A walker's story ends when it is wrecked:
its wreck stands there for some seconds more, but neither arrives nor waits.

A whole file isn't yet proof that everything is in it. So a number that could be
0 only because lines are missing is held against something else: the deaths
against the game's own count in the log, the rollovers against the wrecks, the
stuck seconds against the driver's samples. Where that fails it is "insufficient
data", not 0.
"""
import gzip
import re
from math import hypot

import telemetry

TELEMETRY = ("ai.navigation", "vehicle", "damage")
METRICS = {
    "eu_arrived": "binary", "pac_arrived": "binary",        # the team's first walker came within 50 m of the Toll
    "eu_arrival_s": "number if eu_arrived", "pac_arrival_s": "number if pac_arrived",  # when, if it did
    "gate_s": "number", "gate_stuck_s": "number", "gate_60": "binary",  # EU's first walker in the gate's box
    "driver_wedged_s": "number", "driver_stuck_s": "number", "driver_kmh": "number",
    "foot_wedged_s": "number", "foot_stuck_s": "number", "foot_mps": "number",
    "deaths": "number", "rollover_wrecks": "number",
}

LEVEL = "camp_gibraltar"  # other levels have points of the same numbers
TOLL = (203, 305)  # the control point's id in the level's two layouts
NEAR = 50.0
WALKER = "heavy_mech"
HZ = 30
PLAYER = re.compile(r"  .+ (?:PAC|EU ) (?:alive|dead) +at \S+ kills -?\d+ deaths (\d+), ")  # main.cpp, at a --simulate run's end


def printed_deaths(log):
    """The deaths by the game's own count, None where it didn't print any player."""
    with gzip.open(log, "rt", errors="replace") as lines:
        found = [int(player[1]) for line in lines if (player := PLAYER.match(line))]
    return sum(found) if found else None


def runs(track, every):
    """The samples of a bot in one state, split where one is missing (dead, or in another state)."""
    run = []
    for t in sorted(track):
        if run and t - run[-1][0] != every:
            yield run
            run = []
        run.append((t, *track[t]))
    if run:
        yield run


def moving(tracks, every, radius, seconds, jump):
    """(seconds beyond `seconds` of pushing within `radius` metres, seconds stuck, seconds, metres)"""
    wedged = stuck = count = steps = 0
    metres = 0.0
    for track in tracks.values():
        for run in runs(track, every):
            at = since = before = None
            for t, x, z, is_stuck, pushed in run:
                count += 1
                stuck += is_stuck
                if before is not None and (step := hypot(x - before[0], z - before[1])) < jump:
                    metres += step
                    steps += 1
                before = x, z
                if not pushed or at is None or hypot(x - at[0], z - at[1]) > radius:
                    at, since = (x, z), t
                elif t - since >= seconds * HZ:
                    wedged += 1
    second = every / HZ
    return wedged * second, stuck * second, steps * second, metres


def parse(log, recording):
    begin = start = end = None
    tolls = []
    beats = set()                   # the ticks at which vehicles were sampled
    first, born, over = {}, {}, {}  # team -> its first walker; walker -> when it came, and when it was wrecked or went
    walkers = {}                    # walker -> tick -> (x, z, its driver)
    held = {}                       # (vehicle, tick) -> whether its driver is stuck
    wrecks, destroyed = set(), set()  # vehicles that became wrecks; objects with the hit that did it
    drivers, walking = {}, {}       # bot -> tick -> (x, z, stuck, pushing)
    deaths = rollovers = 0

    for r in telemetry.records(recording):
        t, what = r["t"], (r["c"], r["e"])
        if what == ("telemetry", "begin"):
            begin = r
            if set(TELEMETRY) - set(r["categories"]) or r["filter"] is not None or r["every"] > HZ:
                raise ValueError(f"{', '.join(TELEMETRY)} are needed, at least once a second and without a filter")
            if str(r["level"]).strip("/").lower() != LEVEL:
                raise ValueError(f"this is no recording of Camp Gibraltar but of {r['level']}")
        elif what == ("telemetry", "control_point"):
            if r["point"] in TOLL:
                tolls.append((r["x"], r["z"]))
        elif what == ("telemetry", "start"):
            start = t
        elif what == ("telemetry", "end"):
            end = t
        elif what == ("vehicle", "appeared") and WALKER in r["type"].lower():
            first.setdefault("pac" if r["type"].lower().startswith("as") else "eu", r["object"])
            born[r["object"]] = t
        elif what in (("vehicle", "wrecked"), ("vehicle", "gone")):
            over.setdefault(r["object"], t)
            if r["e"] == "wrecked":
                wrecks.add(r["object"])
        elif what == ("vehicle", "state"):
            beats.add(t)
            if r["wreck"]:
                wrecks.add(r["object"])
            if r["object"] in born:
                if r["wreck"] != (r["object"] in over):
                    raise ValueError(f"the walker {r['object']} is a wreck at tick {t} in one line and not in another")
                if not r["wreck"]:
                    walkers.setdefault(r["object"], {})[t] = r["x"], r["z"], next(iter(r["crew"]), None)
        elif what == ("ai.navigation", "move"):
            side = drivers if r["driving"] else walking if r["seat"] is None else None
            if r["driving"]:
                held[r["object"], t] = r["stuck"]
            if side is not None:
                pushing = max(abs(r["throttle"]), abs(r["strafe"]), r["sprint"]) > 0.1
                side.setdefault(r["player"], {})[t] = r["x"], r["z"], r["stuck"], pushing
        elif what == ("damage", "death"):
            deaths += 1
        elif what == ("damage", "hit") and r["destroyed"]:
            destroyed.add(r["object"])
            rollovers += r["cause"] == "rollover"
    if len(tolls) != 1:
        raise ValueError(f"Camp Gibraltar with {len(tolls)} Tolls: which one is meant isn't known")
    toll, = tolls
    if not drivers and not walking:
        raise ValueError("no bot ever moved in the recording")

    every = begin["every"]
    # Some vehicle or fixed gun is always there, so a tick without any is a hole, and nothing below may be read as 0.
    if missing := set(range(-(-(start + 1) // every) * every, end + 1, every)) - beats:
        raise ValueError(f"the vehicles' samples leave out {len(missing)} ticks, first {min(missing)}")
    out = {"deaths": deaths, "rollover_wrecks": rollovers}
    if (printed := printed_deaths(log)) != deaths:
        out["deaths"] = f"insufficient data: {deaths} deaths recorded, {'none' if printed is None else printed} printed by the game"
    if unexplained := wrecks - destroyed:
        out["rollover_wrecks"] = f"insufficient data: {len(unexplained)} vehicles were wrecked and no hit says how"
    for team in ("pac", "eu"):
        walker = first.get(team)
        track = walkers.get(walker, {})
        gate = [t for t, (x, z, _) in track.items() if 134 < x < 143 and 48 < z < 60]
        arrivals = [t for t, (x, z, _) in track.items() if hypot(x - toll[0], z - toll[1]) < NEAR]
        why = None
        if walker is None:
            why = f"the {team} team had no walker"
        elif not set(track).issuperset(range(-(-born[walker] // every) * every, over.get(walker, end + 1), every)):
            why = f"the {team} walker's samples have gaps"
        out[f"{team}_arrived"] = why or bool(arrivals)
        out[f"{team}_arrival_s"] = why or ((min(arrivals) - start) / HZ if arrivals else f"the {team} walker never arrived")
        if team == "eu":
            # The bots are looked at after the tick, so not any more after the last.
            unknown = [t for t in gate if track[t][2] is not None and (walker, t) not in held and t < end]
            out["gate_s"] = why or len(gate) * every / HZ
            out["gate_stuck_s"] = why or (
                f"insufficient data: the walker's driver has no sample at {len(unknown)} of {len(gate)} ticks in the gate" if unknown
                else sum(held.get((walker, t), False) for t in gate) * every / HZ)
            out["gate_60"] = why or len(gate) * every >= 60 * HZ

    wedged, flagged, seconds, metres = moving(drivers, every, 4, 20, float("inf"))
    why = None if drivers else "no bot drove"
    out.update({"driver_wedged_s": why or wedged, "driver_stuck_s": why or flagged,
                "driver_kmh": metres / seconds * 3.6 if seconds else "no bot drove"})
    wedged, flagged, seconds, metres = moving(walking, every, 2, 10, 12 * every / HZ)  # farther is no walking
    why = None if walking else "no bot walked"
    out.update({"foot_wedged_s": why or wedged, "foot_stuck_s": why or flagged, "foot_mps": metres / seconds if seconds else "no bot walked"})
    return out
