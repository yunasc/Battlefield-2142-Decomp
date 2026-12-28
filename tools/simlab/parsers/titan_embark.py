"""How the bots' walks to an air transport on their own Titan (TitanEmbark) end, on Suez
Canal (gpm_ti, 48): aboard, over the edge, or otherwise. The defect it watches for: a bot
made for the enemy's empty transport, on the other deck, and walked off its own.

A walk is one unbroken time on foot, from a spawn or a vehicle to the next vehicle, a death
or the end of the play, in which the bot stood on a deck and had TitanEmbark there. How it
ends is told by what happened (enter, death, height), never by the last behaviour: that
changes on the edge, and stays on in the air. A fall on the way to a gunship or a gun
(TitanCrew), with no TitanEmbark on the deck before it, isn't counted here at all.

- A bot that left an aircraft in the air never stood: it is no walk and no fall.
- More than a second without a sample is a hole, also right before an enter or a death. How
  such a walk ended is unknown, and with one of those there is no number of falls, only a reason.
- `fell` is a lower bound of the defect's falls: `fell_later` and `chute` may be more of them,
  and may be the same mistake made for a gunship (TitanCrew). So `embark_defect` is True on a
  lured fall, and no only where a lured walk was seen to its end and nothing was left unclear.

The play ends where a Titan is destroyed. The win is declared only 25 s later (sgl_endGame in gpm_ti.py),
so a recording that stops in between has a destroyed Titan and no winner. That is taken only where log
and recording agree on all of it (agree()); any other round with one and not the other is refused.

"Lured" stands in for the bot's target, which isn't recorded: the enemy's empty transport was
within REACH of the BOT, up on a deck, in a second of its TitanEmbark. The game measured from the
middle of the bot's Titan (aboard(), BotsTitan.cpp), whose place isn't recorded each second.
So a lured walk may have gone for its own transport, and one that wasn't may have had the defect.

    PYTHONPATH=tools/simlab python3 tools/simlab/parsers/titan_embark.py <n>.telemetry.gz ...

prints every walk that didn't end aboard, and the sums (<n>.log.gz has to be beside it).
"""
import collections
import gzip
import json
import re
import sys
from math import hypot

import telemetry

TELEMETRY = ("ai.navigation", "vehicle", "damage")

ENDS = {
    "boarded": "an air transport of its own side",
    "fell": "stood on the deck, then was below it",
    "fell_later": "the same, LATE after its last TitanEmbark or more",
    "left": "off the deck by TitanLeave: it meant to",
    "chute": "a parachute opened and no sample shows it below the deck",
    "died": "on the deck",
    "other": "another vehicle or gun",
    "unfinished": "still at it when a Titan was destroyed or the recording ended",
}
EACH = {
    "walks": "number", "lives": "number",      # walks, and soldiers that made them
    **dict.fromkeys(ENDS, "number"),
    "unknown": "number",                       # a hole in the recording hides the end, or it was too short to tell
    "s": "number",                             # bot-seconds of TitanEmbark on the deck
    "lured_s": "number",                       # of these with the enemy's empty transport within REACH
    "lured_walks": "number", "lured_fell": "number",
    "defect": "binary",                        # a lured walk ended in a fall; not a proof of what it went for
}
METRICS = {f"{team}_embark_{name}": kind for team in ("pac", "eu") for name, kind in EACH.items()}

HZ = 30
TEAMS = {"pac": 1, "eu": 2}
TITANS = {"as_titan_playtest": 1, "eu_titan_playtest": 2}
TRANSPORTS = {"as_at_spawn": 1, "eu_at_spawn": 2}
DECK = 145.0   # m: the Titans fly level at 152.4, the lowest a bot stands aboard is 148
STEP = 3.0     # m up or down in a second is walking; a fall is past that within its first second
STANDS = 3     # samples in a row, as in titan.py
REACH = 160.0  # m around the bot; the game's own 160 m are around the Titan
LATE = 10      # s

WON = re.compile(r"round over: team (\d) won")
HULL = re.compile(r"  titan (PAC|EU): (-?\d+) / \d+ hit points \(\S+ %, a wreck\)")
DELAY = 25 * HZ  # ticks from a Titan's end to the win: host.sgl_endGame(winner, 3, 25), gpm_ti.py
SLACK = 2        # of these ticks: the delay is counted down in floats, from the tick of the end or the next


class Walk:
    """A time on foot; whether it is a walk to a transport is for judge() to say."""

    def __init__(self, record, out):
        self.player, self.object, self.team = record["player"], record["object"], record["team"]
        self.out = out  # of a vehicle, not from a spawn
        self.samples, self.lured, self.unseen = [], set(), set()  # the ticks of these
        self.end, self.t, self.what, self.y = None, None, None, None  # "enter", "death", "cut" or "hole"
        self.outcome = None

    def stop(self, end, t, what=None, y=None):
        self.end, self.t, self.what, self.y = end if t - self.samples[-1]["t"] <= HZ else "hole", t, what, y


def read(path):
    """(every time on foot up to a Titan's end, that end or None, the teams whose transports were recorded, (first, last tick))"""
    done, open_, transports, seen, out = [], {}, {}, set(), set()
    over = start = end = None

    def stop(player, *how):
        if player in open_:
            walk = open_.pop(player)
            walk.stop(*how)
            done.append(walk)

    for record in telemetry.records(path):  # to its end, whatever was decided: only then is it known to be whole
        kind, t = (record["c"], record["e"]), record["t"]
        if kind == ("telemetry", "begin"):
            if (str(record["level"]).strip("/").lower(), record["mode"], record["size"]) != ("suez_canal", "gpm_ti", 48):
                raise ValueError(f"the recording is of {record['level']} {record['mode']} {record['size']}, not of Suez_Canal gpm_ti 48")
            if set(TELEMETRY) - set(record["categories"]) or record["every"] != HZ or record.get("filter"):
                raise ValueError(f"{', '.join(TELEMETRY)} every {HZ} ticks and no filter are needed")
        if kind == ("telemetry", "end"):
            end = t
        elif kind == ("telemetry", "start"):
            start = t
        hull = kind == ("damage", "hit") and record["type"] in TITANS and record["part"] is None
        if over is not None:
            if hull and TITANS[record["type"]] == over["team"]:
                over["left"] = record["after"]
            continue
        if hull and record["after"] <= 0:
            if not record["destroyed"]:
                raise ValueError(f"a Titan has no hit points left at tick {t} and isn't destroyed")
            over = {"t": t, "team": TITANS[record["type"]], "left": record["after"]}
        elif kind[0] == "vehicle" and record.get("type") in TRANSPORTS:
            if kind[1] in ("gone", "wrecked"):
                transports.pop(record["object"], None)
            elif kind[1] in ("appeared", "state"):
                transports[record["object"]] = {"wreck": False, "crew": [], **record}
                seen.add(TRANSPORTS[record["type"]])
        if kind == ("vehicle", "enter"):
            stop(record["player"], "enter", t, record["type"])
        elif kind == ("vehicle", "leave"):
            stop(record["player"], "hole", t)  # got in unseen
            out.add(record["player"])
        elif kind == ("damage", "death"):
            stop(record["player"], "death", t, None, record.get("y"))
            out.discard(record["player"])
        elif kind == ("ai.navigation", "move"):
            player = record["player"]
            walk = open_.get(player)
            if walk and (record["seat"] is not None or record["object"] != walk.object or t - walk.samples[-1]["t"] > HZ):
                stop(player, "hole", t)
            if record["seat"] is None:
                if player not in open_:
                    open_[player] = Walk(record, player in out)
                    out.discard(player)
                walk = open_[player]
                walk.samples.append(record)
                if embarks(record):
                    near = [other for other in transports.values() if TRANSPORTS[other["type"]] != record["team"]]
                    if any(t - other["t"] <= HZ and not other["wreck"] and all(one is None for one in other["crew"]) and other["y"] >= DECK
                           and hypot(other["x"] - record["x"], other["z"] - record["z"]) <= REACH for other in near):
                        walk.lured.add(t)
                    if any(t - other["t"] > HZ and not other["wreck"] for other in near):
                        walk.unseen.add(t)
    if not done and not open_:
        raise ValueError("no bot was ever on foot in the recording")
    cut = over["t"] if over else end
    for player in list(open_):
        stop(player, "cut", cut)
    return done, over, seen, (start, end)


def embarks(record):
    return record["behaviour"] == "TitanEmbark" and record["y"] >= DECK


def judge(walk):
    """How it ended, a key of ENDS or "unknown"; None if it was no walk to a transport."""
    samples = walk.samples
    level = [a["y"] >= DECK and b["y"] >= DECK and abs(a["y"] - b["y"]) <= STEP for a, b in zip(samples, samples[1:])]
    stood = next((i for i in range(len(level)) if all(level[i:i + STANDS - 1]) and i + STANDS <= len(samples)), None)
    aboard = walk.end == "enter" and TRANSPORTS.get(walk.what) == walk.team
    if stood is None and walk.out and not aboard:
        return None  # it left an aircraft in the air
    meant = [sample["t"] for sample in samples[stood or 0:] if embarks(sample)]  # in the air the word may just have stayed on
    if not meant:
        return None
    walk.seconds, walk.lured, walk.unseen = len(meant), len(walk.lured & set(meant)), len(walk.unseen & set(meant))
    walk.edge = max(i for i, sample in enumerate(samples) if sample["y"] >= DECK)
    edge = samples[walk.edge]
    walk.since = (edge["t"] - meant[-1]) / HZ
    if walk.end == "hole" and walk.edge == len(samples) - 1:
        return "unknown"
    below = walk.edge < len(samples) - 1 or walk.end == "death" and walk.y is not None and walk.y < DECK
    if stood is None and (below or walk.end == "enter" and "parachute" in walk.what):
        return "unknown"  # gone within STANDS samples of its spawn, or of a hole
    if below:
        return "left" if edge["behaviour"] == "TitanLeave" else "fell_later" if walk.since >= LATE else "fell"
    if walk.end == "enter":
        return "boarded" if aboard else "other" if "parachute" not in walk.what else \
            "left" if edge["behaviour"] == "TitanLeave" else "chute"
    if walk.end == "death":
        return "unknown" if walk.y is None else "died"
    return "unfinished"


def agree(log, over, start, end):
    """ValueError unless the log tells of the same end of the round as the recording: it bounds every count."""
    won, ended, wrecks = [], [], {}
    with gzip.open(log, "rt", errors="replace") as lines:
        for line in lines:
            if found := WON.match(line):
                won.append(int(found[1]))
            elif line.startswith("SIMLAB-END "):
                ended.append(json.loads(line.split(" ", 1)[1]))
            elif found := HULL.match(line):
                wrecks[TEAMS[found[1].lower()]] = int(found[2])
    if len(ended) != 1 or len(won) > 1:
        raise ValueError(f"the log has {len(ended)} SIMLAB-END lines and {len(won)} wins")
    if ended[0]["ticks"] != end - start:
        raise ValueError(f"the log is of {ended[0]['ticks']} ticks, the recording of {end - start}")
    if ended[0]["round_ended"] is not bool(won):
        raise ValueError(f"the log has {len(won)} wins and round_ended {ended[0]['round_ended']}")
    winner = 3 - over["team"] if over else None
    since = end - over["t"] if over else 0
    if won and (won[0] != winner or since < DELAY - SLACK):
        raise ValueError(f"the log has team {won[0]} winning, the recording {f'team {winner}, its enemy destroyed {since} ticks before the end' if over else 'nobody'}")
    if over and not won:
        if since > DELAY + SLACK:
            raise ValueError(f"the log has nobody winning, the recording team {winner}, its enemy destroyed {since} ticks before the end")
        if over["team"] not in wrecks or abs(wrecks[over["team"]] - over["left"]) > 1:
            raise ValueError(f"team {over['team']}'s Titan is destroyed in the recording with {over['left']:.0f} hit points at its end, "
                             f"and the log has {wrecks.get(over['team'], 'no wreck of it')}")


def walks(log, recording):
    """(the walks to a transport, the teams whose transports were recorded)"""
    feet, over, seen, span = read(recording)
    agree(log, over, *span)
    for walk in feet:
        walk.outcome = judge(walk)
    return [walk for walk in feet if walk.outcome], seen


def parse(log, recording):
    found, seen = walks(log, recording)
    out = {}
    for name, team in TEAMS.items():
        mine = [walk for walk in found if walk.team == team]
        count = collections.Counter(walk.outcome for walk in mine)
        lured = [walk for walk in mine if walk.lured]
        fell = sum(walk.outcome == "fell" for walk in lured)
        none = None if mine else "not reached: nobody walked to a transport"
        hole = f"unknown: how {count['unknown']} walks ended, for a hole in the recording or too few samples" if count["unknown"] else None
        blind = "unknown: the recording has no transport of the enemy's" if 3 - team not in seen else \
            "unknown: samples of the enemy's transports are missing" if any(walk.unseen for walk in mine) else None
        got = {"walks": len(mine), "lives": len({(walk.player, walk.object) for walk in mine}), "unknown": count["unknown"],
               "s": sum(walk.seconds for walk in mine),
               **{end: none or hole or count[end] for end in ENDS},
               "lured_s": none or blind or sum(walk.lured for walk in mine),
               "lured_walks": none or blind or len(lured), "lured_fell": none or blind or hole or fell,
               "defect": True if fell else none or blind or hole
               or (f"unknown: {unclear} falls or parachutes that may be of it" if (unclear := count["fell_later"] + count["chute"] + count["fell"] - fell) else
                   "not reached: the enemy's empty transport was never near a walker" if not lured else
                   "not observed long enough: no such walk was seen to its end" if all(walk.outcome == "unfinished" for walk in lured) else False)}
        out |= {f"{name}_embark_{metric}": value for metric, value in got.items()}
    return out


def main(paths):
    for path in paths:
        log = path.replace(".telemetry.gz", ".log.gz")
        print(path)
        for walk in walks(log, path)[0]:
            if walk.outcome != "boarded":
                last = walk.samples[walk.edge]
                print(f"  {'PAC' if walk.team == 1 else 'EU '} player {walk.player} soldier {walk.object}: {walk.outcome}, last on the deck at {last['t'] / HZ:.0f} s, "
                      f"{last['x']:.0f}/{last['y']:.0f}/{last['z']:.0f}, {last['behaviour']}, {walk.since:.0f} s after TitanEmbark; "
                      f"lured {walk.lured} s; {walk.end} {walk.what or ''}")
        for name, value in parse(log, path).items():
            print(f"  {name}: {value}")


if __name__ == "__main__":
    main(sys.argv[1:])
