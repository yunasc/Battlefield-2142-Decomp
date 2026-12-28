"""A Titan round on Suez Canal (gpm_ti, 48): silos, missiles, shields, who stands
on which Titan, consoles, core, bots that are stuck or stranded, and whether the
Enhanced AI's Titan play is there at all. docs/simlab-scenarios.md, "The Titan parser".

The recording has places, not contacts: "aboard" is a bot on foot, not falling, within
reach of a Titan. Whether its feet are on the deck isn't known.

A phase the round never came to has no value but the reason: "not reached: ...".
It is never 0 or no, so a round whose shields held says nothing of boarding.

`pac_` and `eu_` name the side that does it (captures, boards, breaks consoles),
or whose it is (the hull, the shield). Seconds are the round's, samples 1 s apart.
"""
import bisect
import collections
import gzip
import re
from math import hypot

import telemetry

TELEMETRY = ("ai.navigation", "vehicle", "damage")

EACH = {
    "silo_captures": "number", "first_silo_s": "number",  # a silo's own team, sampled once a second
    "missile_hits": "number",               # its silos' missiles that hit the enemy's Titan
    "hull": "number",                       # % of its Titan's hit points left
    "titan_moved_m": "number",              # the furthest its Titan was known from its start
    "shield_fell": "binary", "shield_fell_s": "number if {}_shield_fell",  # its own Titan's force field, gone
    "own_deck_bots": "number", "own_deck_s": "number",  # on foot on its own Titan: bots, bot-seconds
    "own_deck_starts": "number",            # lives first seen there
    "seen_aboard": "binary",                    # on foot at the ENEMY's Titan, its shield down, for STANDS samples
    "arrivals": "number",                   # lives that got there, with those gone sooner (these only by the Enhanced AI's word)
    "pod_exits": "number", "pod_exit_deaths": "number",  # pods left, enemy's shield down; dead within a second of it
    "aboard_lives": "number if {}_seen_aboard",     # lives
    "aboard_after_s": "number if {}_seen_aboard",  # after the enemy's shield fell
    "consoles_broken": "number",            # of the enemy's; a broken one can't be repaired
    "console_damage": "number",             # hit points its enemy's consoles lost, broken or not
    "core_exposed": "binary", "core_destroyed": "binary",  # the enemy's
    "stuck_s": "number",                    # bot-seconds the game itself calls stuck
    "stranded_bots": "number", "stranded_s": "number",  # on foot, no route found, no push
    "idle_s": "number",                     # on foot, no push, though not for want of a route
}
METRICS = {f"{team}_{name}": kind.format(team) for team in ("pac", "eu") for name, kind in EACH.items()}
METRICS |= {
    "missiles_fired": "number",
    "shield_up_aboard_s": "number",       # bot-seconds on the enemy's Titan with its shield still up
    "deck_unknown_s": "number",             # bot-seconds up there that can't be given to one Titan
    # The Enhanced AI's signs of life in the first PHASE seconds, before any shield fell.
    "titan_play": "binary", "titan_play_s": "number", "titans_moved": "binary",
    "many_stranded": "binary",              # MANY bots or more of both teams: Retail's sign
    "titan_play_shield_down_s": "number",   # the same after the first shield fell, a minute of it
}

HZ = 30
TEAMS = {"pac": 1, "eu": 2}
TYPES = {"as_titan_playtest": 1, "eu_titan_playtest": 2}
FIELDS = {"as_titan_forcefield", "eu_forcefield"}  # the shields; the corridors have force fields of their own
START = {1: (601.0, -242.0), 2: (-424.0, 3.0)}  # Suez Canal's layout of 48
HEIGHT = 152.4    # they fly level
MOVES = 0.6       # kMoveAbove, Titans.cpp: with more of its hull than this it can move, and the log says "shield up"
SLOWS = 4.0       # m it still coasts after that
SPEED = 1.2       # m/s; the fastest seen is 1.09
HULL = 100.0      # m from the Titan's middle; bots that the AI itself puts aboard were within 95
BOX = 160.0, 70.0  # m around and up or down: aboard(), BotsTitan.cpp
STANDS = 3        # samples in a row, so that one falling past isn't a boarder
PHASE = 600       # s
LONG_ENOUGH = 300  # s with the enemy's shield down before "nobody" is said
FAR = 50.0        # m a Titan must have gone to have moved
MANY = 5          # seed 42: 13 in Retail, 1 in Enhanced
SIGN = 5          # s of play together before it counts as there; 46 on seed 42
LASTS = 60        # s without a push before a bot counts as stranded or idle

NO_ROUTE = {"failed", "lost"}  # "none": it asked for none

TITAN = re.compile(r"  titan (PAC|EU): (-?\d+) / (\d+) hit points \(\S+ %, (a wreck|shield up|shield down)\), "
                   r"consoles (\d+) of (\d+), core (destroyed|exposed|closed), at (-?\d+)/(-?\d+)/(-?\d+)")
SILO = re.compile(r"  silo (\d+): (PAC|EU|neutral), .*, (\d+) missiles fired")
SIDES = {"PAC": 1, "EU": 2, "neutral": 0}
WON = re.compile(r"round over: team (\d) won")
WRECK = 0.5  # of the hull's hit points: a wreck drains this far below 0 in 100 s and is then removed (stepTitanWreck, Titans.cpp)


def printed(path):
    titans, silos, winner = {}, {}, None
    with gzip.open(path, "rt", errors="replace") as log:
        for line in log:
            if found := TITAN.match(line):
                titans[SIDES[found[1]]] = {"left": int(found[2]), "max": int(found[3]), "state": found[4], "whole": int(found[5]),
                                           "consoles": int(found[6]), "core": found[7], "at": (float(found[8]), float(found[10]))}
            elif found := SILO.match(line):
                silos[int(found[1])] = SIDES[found[2]], int(found[3])
            elif found := WON.match(line):
                winner = int(found[1])
    if not titans or not silos:
        raise ValueError("the log doesn't print the Titans and the silos at its end")
    return titans, silos, winner


def removed(team, round_, winner, most):
    """The Titan the log doesn't print, as the recording has it: destroyed, drained as a wreck and removed. ValueError for any other."""
    hits = round_["hits"][team]
    if not hits or hits[-1][2] > 0:
        raise ValueError(f"the log doesn't print both Titans, and team {team}'s wasn't destroyed in the recording")
    if hits[-1][2] > -0.99 * WRECK * most:  # the last tick's drain isn't recorded
        raise ValueError(f"the log doesn't print both Titans, and team {team}'s is still a wreck in the recording")
    if winner != 3 - team:
        raise ValueError(f"team {team}'s Titan is gone, and the log doesn't say that team {3 - team} won")
    broken = {part for _, part, _, destroyed in round_["parts"][team] if destroyed and "console" in part}
    return {"left": hits[-1][2], "max": most, "state": "removed", "whole": 4 - len(broken), "consoles": 4, "at": round_["tracks"][team].points[-1][1:]}


class Track:
    """Where a Titan was: known at each hit on it and while a bot sits in it, a straight line in between."""

    def __init__(self, team):
        self.points = [(0, *START[team])]
        self.stands_from = float("inf")  # (canMove, Titans.cpp)
        self.destroyed = float("inf")    # nobody is aboard a wreck

    def add(self, t, x, z):
        if t > self.points[-1][0]:
            self.points.append((t, x, z))

    def at(self, t):
        """(x, z, how far off that may be)"""
        i = bisect.bisect(self.points, t, key=lambda point: point[0])
        a, b = self.points[i - 1], self.points[min(i, len(self.points) - 1)]
        if a is b:
            return a[1], a[2], 0.0
        if t >= self.stands_from:
            return b[1], b[2], SLOWS
        share = (t - a[0]) / (b[0] - a[0])
        return a[1] + share * (b[1] - a[1]), a[2] + share * (b[2] - a[2]), SPEED * min(t - a[0], b[0] - t) / HZ

    def distance(self, t):
        x, z, _ = self.at(t)
        return hypot(x - self.points[0][1], z - self.points[0][2])

    def moved(self, until):
        return max(hypot(x - self.points[0][1], z - self.points[0][2]) for t, x, z in self.points if t <= until)


def read(path):
    round_ = {"silos": {}, "points": {}, "hits": {1: [], 2: []}, "parts": {1: [], 2: []}, "missiles": {1: 0, 2: 0}, "exits": [], "deaths": [],
              "tracks": {team: Track(team) for team in (1, 2)}}
    moves, silo_at = [], {}
    for record in telemetry.records(path):
        kind, t = (record["c"], record["e"]), record["t"]
        if kind == ("telemetry", "begin"):
            if (str(record["level"]).strip("/").lower(), record["mode"], record["size"]) != ("suez_canal", "gpm_ti", 48):
                raise ValueError(f"the recording is of {record['level']} {record['mode']} {record['size']}, "
                                 "not of Suez_Canal gpm_ti 48")
            if record["every"] != HZ:
                raise ValueError(f"a sample every {record['every']} ticks: this parser needs one every {HZ}")
        elif kind == ("telemetry", "control_point"):
            round_["points"][record["point"]] = record["x"], record["z"]
        elif kind == ("telemetry", "end"):
            round_["end"] = t
        elif record.get("type") == "missile_silo_v2" and kind in (("vehicle", "appeared"), ("vehicle", "state")):
            owners = round_["silos"].setdefault(record["object"], [])
            silo_at[record["object"]] = record["x"], record["z"]
            if not owners or owners[-1][1] != record["team"]:
                owners.append((t, record["team"]))
        elif kind == ("damage", "hit") and (team := TYPES.get(record["type"])):
            round_["tracks"][team].add(t, record["x"], record["z"])
            if record["part"] is None:
                round_["hits"][team].append((t, record["before"], record["after"]))
                round_["missiles"][3 - team] += record["projectile"] == "msilo_missile"
            elif record["cause"] != "parent_wrecked" or record["part"].lower() in FIELDS:  # the core goes with its hull: nobody's doing
                round_["parts"][team].append((t, record["part"].lower(), record["before"] - record["after"], record["destroyed"]))
        elif kind == ("damage", "death"):
            round_["deaths"].append((record["player"], t))
        elif kind == ("vehicle", "leave") and record.get("why") == "pod_over":
            round_["exits"].append((record["player"], record["team"], t))
        elif kind == ("ai.navigation", "move"):
            if team := TYPES.get(record["type"]):
                round_["tracks"][team].add(t, record["x"], record["z"])
            else:
                moves.append(record)
    if "end" not in round_ or not moves:
        raise ValueError("the recording has no end or no bot")
    # A silo stands at its control point: 902 and 907 are the Titans' own and have none.
    round_["silos"] = {min(round_["points"], key=lambda point: hypot(round_["points"][point][0] - silo_at[silo][0],
                                                                    round_["points"][point][1] - silo_at[silo][1])): owners
                       for silo, owners in round_["silos"].items()}
    return round_, moves


# What only a bot on its own Titan, or only one on the enemy's, does (BotsTitan.cpp).
AT_HOME = {"TitanCrew", "TitanDefend", "TitanEmbark", "TitanGun", "TitanHunt", "TitanPodArray", "TitanRepair"}
AIRCRAFT = {"as_ag", "us_ag", "as_at_spawn", "eu_at_spawn"}  # the deck's gunships and transports
IN_THE_AIR = {"TitanFly", "TitanSortie", "TitanSupport", "TitanTakeoff"}
# On the way in a pod or an APC the last behaviour may just stay on (Bots.cpp), so these alone are no sign of play.
NO_SIGN = {"TitanPod", "TitanLeave", "TitanGunWrecked"}


def playing(record):
    """The Enhanced AI's Titan play, where the bot really is what the behaviour says: on foot or flying."""
    if record["seat"] is None:
        return record["behaviour"] in AT_HOME | {"TitanAttack"}
    return record["behaviour"] in IN_THE_AIR and record["type"] in AIRCRAFT


def place(record, tracks):
    """Whose Titan a bot on foot is on: "own", "enemy", "unknown" (perhaps the enemy's),
    "edge" (by its own Titan only, further out than anybody was seen to walk) or None."""
    if abs(record["y"] - HEIGHT) >= BOX[1]:
        return None
    team = record["team"]
    away, off = {}, {}
    for side, track in tracks.items():
        if record["t"] >= track.destroyed:
            continue
        x, z, off[side] = track.at(record["t"])
        away[side] = hypot(record["x"] - x, record["z"] - z)
    if all(away[side] >= BOX[0] + off[side] for side in away):
        return None
    if record["behaviour"] == "TitanAttack" and 3 - team in away:
        return "enemy"
    if record["behaviour"] in AT_HOME and team in away:
        return "own"
    near = min(away, key=away.get)
    if away[near] + off[near] < HULL and away.get(3 - near, float("inf")) - away[near] > sum(off.values()):
        return "own" if near == team else "enemy"
    return "unknown" if 3 - team in away and away[3 - team] < BOX[0] + off[3 - team] else "edge"


def settled(run, where):
    """Nobody walks from one Titan to the other: one certain sample tells for the whole unbroken run."""
    seen = {where[sample["t"]] for sample in run}
    certain = seen & {"own", "enemy"}
    return certain.pop() if len(certain) == 1 else "unknown" if certain or "unknown" in seen else "edge"


def runs(samples, same):
    """Samples a second apart for as long as `same` holds from one to the next."""
    run = []
    for sample in samples:
        if run and not (sample["t"] - run[-1]["t"] == HZ and same(run[-1], sample)):
            yield run
            run = []
        run.append(sample)
    if run:
        yield run


def still(record):
    return max(abs(record["throttle"]), abs(record["strafe"])) <= 0.1


def check(titans, silos, round_):
    """The log and the recording are of one round, and neither lacks a part of it."""
    for team, titan in titans.items():
        left = titan["max"]
        for t, before, after in round_["hits"][team]:
            if abs(before - left) > 1:
                raise ValueError(f"a hit on team {team}'s Titan at {t / HZ:.0f} s finds {before:.0f} hit points where {left:.0f} were left")
            left = after
        if abs(left - titan["left"]) > 1:
            raise ValueError(f"team {team}'s Titan ends with {titan['left']} hit points in the log and {left:.0f} in the recording")
        if (titan["state"] == "shield up") != (left > MOVES * titan["max"]):
            raise ValueError(f"team {team}'s Titan: {titan['state']} with {left:.0f} of {titan['max']} hit points")
    if set(silos) != set(round_["silos"]):
        raise ValueError(f"the log has the silos {sorted(silos)}, the recording {sorted(round_['silos'])}")
    for point, (owner, _) in silos.items():
        last = round_["silos"][point][-1][1]
        if owner != last and owner and last:  # by way of neutral, so not between the last sample and the end
            raise ValueError(f"the silo {point} ends as team {owner}'s in the log and team {last}'s in the recording")
        if owner != last:
            round_["silos"][point].append((round_["end"], owner))
    if sum(round_["missiles"].values()) > sum(fired for _, fired in silos.values()):
        raise ValueError("more missiles hit than were fired")


def parse(log, recording):
    titans, silos, winner = printed(log)
    round_, moves = read(recording)
    titans = {team: titans.get(team) or removed(team, round_, winner, titans[3 - team]["max"]) for team in (1, 2)}
    check(titans, silos, round_)
    for team, titan in titans.items():
        if titan["left"] <= 0:  # the log's core is down with the hull, whoever did it
            lost = {part for _, part, _, destroyed in round_["parts"][team] if destroyed}
            titan["core"] = "destroyed" if any(part.endswith("coree3") for part in lost) else \
                "exposed" if any(part.endswith("coree3_doors") for part in lost) else "closed"
    end, tracks = round_["end"], round_["tracks"]
    for team, titan in titans.items():
        tracks[team].add(end, *titan["at"])

    fell = {team: next((t for t, part, _, destroyed in round_["parts"][team] if part in FIELDS and destroyed), None) for team in titans}
    first_fell = min((t for t in fell.values() if t is not None), default=None)

    for team, titan in titans.items():
        for t, _, after in round_["hits"][team]:
            if after <= MOVES * titan["max"]:
                tracks[team].stands_from = t
                break
        tracks[team].destroyed = next((t for t, _, after in round_["hits"][team] if after <= 0), float("inf"))
        if titan["left"] <= MOVES * titan["max"] and fell[team] is None:
            raise ValueError(f"team {team}'s Titan has {titan['left']} hit points and its force field never went")

    count = {team: collections.Counter() for team in titans}
    deck_bots, stranded_bots, boarders, landed = ({team: set() for team in titans} for _ in range(4))
    boarded_at, lives = {}, collections.defaultdict(list)
    for record in moves:
        count[record["team"]]["stuck"] += record["stuck"]
        if record["seat"] is None:
            lives[record["player"], record["object"]].append(record)
    for (player, soldier), samples in lives.items():
        team = samples[0]["team"]
        where = {record["t"]: place(record, tracks) for record in samples}
        down = fell[3 - team] if fell[3 - team] is not None else end + 1
        if any(record["behaviour"] == "TitanAttack" and where[record["t"]] == "enemy" and record["t"] >= down for record in samples):
            landed[team].add((player, soldier))
        for run in runs(samples, lambda a, b: (where[a["t"]] is None) == (where[b["t"]] is None) and abs(a["y"] - b["y"]) <= 3
                        and (a["t"] < down) == (b["t"] < down)):
            if where[run[0]["t"]] is None or len(run) < STANDS:
                continue
            spot = settled(run, where)
            if spot == "enemy" and run[0]["t"] < down:
                count[team]["early"] += len(run)
                continue
            count[team][spot] += len(run)
            if spot == "own":
                deck_bots[team].add(player)
                count[team]["starts"] += run[0] is samples[0]
            elif spot == "enemy":
                boarders[team].add((player, soldier))
                boarded_at[team] = min(boarded_at.get(team, end), run[0]["t"])
        for run in runs(samples, lambda a, b: still(a) and still(b)):
            if len(run) < LASTS or not still(run[0]):
                continue
            stretches = [len(part) for part in runs(run, lambda a, b: (a["route"] in NO_ROUTE) == (b["route"] in NO_ROUTE))
                         if part[0]["route"] in NO_ROUTE]
            lost = sum(length for length in stretches if length >= LASTS)
            count[team]["stranded"] += lost
            count[team]["idle"] += len(run) - lost
            if lost:
                stranded_bots[team].add(player)

    out = {"missiles_fired": sum(fired for _, fired in silos.values()),
           "shield_up_aboard_s": sum(count[team]["early"] for team in titans),
           "deck_unknown_s": sum(count[team]["unknown"] + count[team]["edge"] for team in titans)}
    for name, team in TEAMS.items():
        enemy = 3 - team
        taken = [t for owners in round_["silos"].values() for t, owner in owners[1:] if owner == team]
        # Why nothing seen of a boarding is no answer, or None where it is one.
        over = min(end, tracks[enemy].destroyed)
        late = "not reached: the enemy's shield never fell" if fell[enemy] is None else \
            f"not observed long enough: the enemy's shield fell {(over - fell[enemy]) / HZ:.0f} s before the end of the round or its Titan" \
            if over - fell[enemy] < LONG_ENOUGH * HZ else None
        consoles = [hit for hit in round_["parts"][enemy] if "console" in hit[1]]
        broken = {part for _, part, _, destroyed in consoles if destroyed}
        if titans[enemy]["consoles"] - titans[enemy]["whole"] > len(broken):
            raise ValueError(f"the log has more broken consoles on team {enemy}'s Titan than the recording")
        exits = [(player, t) for player, side, t in round_["exits"] if side == team and fell[enemy] is not None and t >= fell[enemy]]
        died = sum(any(who == player and 0 <= at - t <= HZ for who, at in round_["deaths"]) for player, t in exits)
        aboard, core = team in boarded_at, titans[enemy]["core"]
        mine = {
            "silo_captures": len(taken), "first_silo_s": min(taken) / HZ if taken else "never took a silo",
            "missile_hits": round_["missiles"][team], "hull": max(0, 100 * titans[team]["left"] / titans[team]["max"]),
            "titan_moved_m": tracks[team].moved(end),
            "shield_fell": fell[team] is not None,
            "shield_fell_s": "not reached: its shield never fell" if fell[team] is None else fell[team] / HZ,
            "own_deck_bots": len(deck_bots[team]), "own_deck_s": count[team]["own"], "own_deck_starts": count[team]["starts"],
            "seen_aboard": True if aboard else f"unknown: {count[team]['unknown']} s on one Titan or the other" if count[team]["unknown"]
            else late or False,
            "arrivals": len(landed[team] | boarders[team]) or late or 0,
            "pod_exits": len(exits) or late or 0, "pod_exit_deaths": died if exits else late or 0,
            "aboard_lives": len(boarders[team]) if aboard else late or "nobody was seen aboard",
            "aboard_after_s": late or "nobody was seen aboard" if not aboard else (boarded_at[team] - fell[enemy]) / HZ,
            "consoles_broken": len(broken) or late or 0,
            "console_damage": sum(max(0, lost) for _, _, lost, _ in consoles) or late or 0,
            "core_exposed": True if core != "closed" else late or False,
            "core_destroyed": core == "destroyed" if core != "closed" else late or "not reached: the core stayed closed",
            "stuck_s": count[team]["stuck"], "stranded_bots": len(stranded_bots[team]), "stranded_s": count[team]["stranded"],
            "idle_s": count[team]["idle"],
        }
        out |= {f"{name}_{metric}": value for metric, value in mine.items()}

    played = [record["t"] for record in moves if playing(record)]
    known = AT_HOME | IN_THE_AIR | NO_SIGN | {"TitanAttack"}
    strange = [(record["t"], record["behaviour"]) for record in moves if record["behaviour"].startswith("Titan") and record["behaviour"] not in known]
    # One and the same stretch for both signs: to PHASE, or to where the round or the first shield ended it.
    until = min(PHASE * HZ, end, first_fell if first_fell is not None else end)
    cut = f"the round is only {end / HZ:.0f} s long" if end < PHASE * HZ else \
        f"a shield fell at {first_fell / HZ:.0f} s, before {PHASE} s" if until < PHASE * HZ else None
    unknown = [", ".join(sorted({name for t, name in strange if after == (t > until)})) for after in (False, True)]
    early = sum(t <= until for t in played)
    out["titan_play"] = early >= SIGN or cut or (f"unknown behaviours: {unknown[0]}" if unknown[0] else False)
    out["titan_play_s"] = cut or early
    # Seen away from its start, or there at the end of the stretch; one that left and came back unseen passes for standing.
    away = {team: max(tracks[team].moved(until), tracks[team].distance(until)) for team in titans}
    unsure = max(tracks[team].at(until)[2] for team in titans)
    out["titans_moved"] = min(away.values()) >= FAR + unsure or cut or (
        f"unknown: where a Titan was at {PHASE} s is known to {unsure:.0f} m only" if min(away.values()) + unsure >= FAR else False)
    out["many_stranded"] = sum(map(len, stranded_bots.values())) >= MANY
    out["titan_play_shield_down_s"] = "not reached: no shield fell" if first_fell is None else \
        "not observed long enough" if end - first_fell < LONG_ENOUGH * HZ else \
        f"unknown behaviours: {unknown[1]}" if unknown[1] else \
        sum(t > first_fell for t in played) * 60 * HZ / (end - first_fell)
    return out
