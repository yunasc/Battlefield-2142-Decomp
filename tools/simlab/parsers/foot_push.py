"""Bots on foot that push and don't get away, from where they really were and what they really pressed. The game's own
flag `stuck` is only held against it: it stays up on a bot that walks on, and a new route takes it down on one that doesn't.

    BF2142_GAME_DIR=<game> PYTHONPATH=tools/simlab python3 tools/simlab/parsers/foot_push.py mods/<mod> round.jsonl.gz ...

prints the metrics and every push. docs/simlab-scenarios.md, "The foot parser", says what they can't tell.
All of them are seconds or counts of both sides' bots together, unless a line says otherwise.
"""
import bisect
import collections
import gzip
import json
import math
import os
import re
import struct
import sys
import zipfile
from pathlib import Path

import telemetry

TELEMETRY = ("ai.navigation", "damage")
HZ = telemetry.HZ
RADIUS, LEAST = 2.0, 10 * HZ  # the game's own measure of no progress on foot (AIDLL 0x10092bc0)
CLIMB = 4.0           # m up or down is progress, on a ladder
GAP = HZ              # a let-go of the keys, seen in the samples, up to this long doesn't end a push; the game's own clock starts anew after 0.1 s
PRESSED = 0.8         # and this share of its samples has them pressed
PINNED = 0.75         # m/s: slower than this it is held; faster it goes to and fro (saved rounds: 0.04 to 0.4 against 0.9 to 3.8)
AGAIN = 10 * HZ, 4.0  # pushes no further apart than this are one episode
SLOW = 10.0, 30 * HZ  # round trips and crawling along a wall, which the 2 m don't see: a walk goes 90 m in that time
FIGHTS = {"Fire"}     # it means to stay about: the shooting, not the way there
PLACES = ("mesh", "off", "deck")

TITANS = {"as_titan_playtest", "eu_titan_playtest"}
BOX = 160.0, 70.0     # m around a Titan and up or down: aboard(), BotsTitan.cpp
FULL_SPEED = 1.0      # m/s; a Titan's fastest seen is 1.09
STOOD = 0.5           # m between two known places
MOVES = 0.6           # of its hull: below it a Titan stands (kMoveAbove, Titans.cpp) after coasting for
COASTS = 10 * HZ

METRICS = {
    "foot_s": "number",                  # on foot, whatever they do
    # Three times the same, side by side: no fight, a fight, both. Each rate has the pressed time of its own line under it.
    "foot_push_s": "number",             # THE metric: 10 s and more pressed within 2 m, no fight
    "foot_try_s": "number",              # keys pressed, no fight
    "foot_push_per_100min": "number",    # foot_push_s a 100 minutes of foot_try_s
    "foot_fight_push_s": "number",       # as foot_push_s, but mostly in a fight: in no other number but foot_all_
    "foot_fight_try_s": "number",        # keys pressed in a fight
    "foot_fight_push_per_100min": "number",
    "foot_all_push_s": "number", "foot_all_try_s": "number",  # the sums of the two
    "foot_all_push_per_100min": "number",  # of the sums: not the sum of the two rates, nor their mean
    "foot_wait_s": "number",             # 10 s and more within 2 m without a push
    "foot_pinned_s": "number",           # of foot_push_s, held; the rest goes to and fro or slides back. Needs 3 samples a second
    "foot_push_episodes": "number", "foot_push_over_60s": "number", "foot_push_longest_s": "number",
    "foot_slow_s": "number",             # 30 s and more pressed within 10 m, no fight, what foot_push_s has left out
    **{f"foot_{place}_{name}": "number" for place in PLACES for name in ("try_s", "push_s", "push_per_100min")},
    "foot_deck_unmeasured_s": "number",  # pressed aboard a Titan whose own motion isn't known: in no other foot_deck_ or push
    "foot_flag_s": "number",             # flagged stuck on foot; of these:
    "foot_flag_push_s": "number",        # in a push or a fight's push
    "foot_flag_wait_s": "number",        # within 2 m for 10 s, but no push: mostly nothing pressed
    "foot_flag_moving_s": "number",      # not even 10 s within 2 m: a false flag, or one just before it goes
}


class Mesh:
    """AIPathFinding/Infantry.qtr, asked as the bots ask it (src/AI/NavMesh.cpp: parseQuadTree, findLeaf, standsOn)."""

    def __init__(self, data):
        trees, version, *self.box, self.size = struct.unpack_from("<2I5f", data)
        if trees != 1 or version != 3:
            raise ValueError(f"the mesh has {trees} trees, version {version}")
        at = 28

        def rows(form):
            nonlocal at
            count, = struct.unpack_from("<I", data, at)
            size = struct.calcsize(form)
            out = list(struct.iter_unpack(form, data[at + 4:at + 4 + count * size]))
            if len(out) != count:
                raise ValueError("the mesh is cut")
            at += 4 + count * size
            return out

        self.nodes = rows("<4I2B2xI")
        polygons, self.lists, points, edges = rows("<2BHI3f"), rows("<I"), rows("<3f"), rows("<I")
        self.polygons = [([points[edges[first + k][0]] for k in range(count)], normal) if normal[1] > 0 else None
                         for count, _, _, first, *normal in polygons]

    def stands(self, x, y, z):
        left, low, right, high = self.box
        if not (left <= x <= right and low <= z <= high):
            return False
        node, size = self.nodes[0], self.size
        while not node[4]:
            size /= 2
            east, north = left + size <= x, low + size <= z
            child = node[2 * east + north]
            if not child:
                return False
            left, low, node = left + size * east, low + size * north, self.nodes[child]
        for (polygon,) in self.lists[node[6]:node[6] + node[5]]:
            if not self.polygons[polygon]:
                continue
            corners, (nx, ny, nz) = self.polygons[polygon]
            if all((x - a[0]) * (b[2] - a[2]) - (z - a[2]) * (b[0] - a[0]) >= -0.001 for a, b in zip(corners, corners[1:] + corners[:1])):
                a = corners[0]
                if -5 <= a[1] - (nx * (x - a[0]) + nz * (z - a[2])) / ny - y <= 2:
                    return True
        return False


def mesh_of(mod, level):
    """The level's mesh in the installation (BF2142_GAME_DIR's, else this tree's), None for a level without one.
    No level is an error, which simlab doesn't keep as this round's result: a series played from elsewhere needs the variable."""
    game = Path(os.environ.get("BF2142_GAME_DIR") or Path(telemetry.__file__).resolve().parents[2] / "source" / "Battlefield 2142")
    path = game / mod / "Levels" / level / "server.zip"
    if not path.is_file():
        raise ValueError(f"no level to take the mesh from: there is no {path}; is BF2142_GAME_DIR the round's game?")
    with zipfile.ZipFile(path) as level_zip:
        names = {name.lower(): name for name in level_zip.namelist()}
        name = names.get("aipathfinding/infantry.qtr")
        return name and Mesh(level_zip.read(name))


class Ship:
    """A Titan's known places: where it is hit, spawned and flown. Between two of them only a whole stand or full speed is certain."""

    def __init__(self):
        self.places, self.hull, self.stands = [], None, math.inf

    def add(self, record):
        t = record["t"]
        if not self.places or t > self.places[-1][0]:
            self.places.append((t, record["x"], record["y"], record["z"]))
        if record["e"] == "hit" and record.get("part") is None:
            self.hull = self.hull or record["before"]
            if record["after"] <= MOVES * self.hull:
                self.stands = min(self.stands, t + COASTS)

    def at(self, t):
        """(x, y, z, whether its motion about then is known): it isn't before the first place or after the last."""
        after = bisect.bisect_right(self.places, (t, math.inf))
        a, b = self.places[max(0, after - 1)], self.places[min(after, len(self.places) - 1)]
        if t >= self.stands:  # it goes no further, not as a wreck either: one place for all this time
            return *self.places[-1][1:], True
        if a is b:
            return *a[1:], False
        way, share = math.dist(a[1:], b[1:]), (t - a[0]) / (b[0] - a[0])
        known = way < STOOD or way >= FULL_SPEED * (b[0] - a[0]) / HZ
        return *(p + share * (q - p) for p, q in zip(a[1:], b[1:])), known


Sample = collections.namedtuple("Sample", "t x y z pressed fight stuck place at behaviour route")  # x y z: aboard, from the Titan


def read(path, mesh):
    """({(player, soldier): its samples on foot}, seconds a sample stands for, seconds unmeasured aboard)"""
    ships, moves, step = collections.defaultdict(Ship), [], None
    for record in telemetry.records(path):
        if record["e"] == "begin":
            if record.get("filter") or set(TELEMETRY) - set(record["categories"]) or record["every"] > HZ:
                raise ValueError(f"a recording of {' and '.join(TELEMETRY)} without a filter, at least once a second, is needed")
            step = record["every"] / HZ
        elif record.get("type") in TITANS and "x" in record:
            ships[record["type"]].add(record)
        elif record["e"] == "move" and record["seat"] is None:
            moves.append(record)
    lives, unmeasured, ground = collections.defaultdict(list), 0.0, collections.Counter()
    for r in moves:
        t, at = r["t"], (r["x"], r["y"], r["z"])
        pressed, fight, place, here = max(abs(r["throttle"]), abs(r["strafe"])) > 0.1, r["behaviour"] in FIGHTS, None, at
        near = min(((math.hypot(at[0] - x, at[2] - z), name, (x, y, z), known) for name, ship in ships.items()
                    for x, y, z, known in [ship.at(t)] if abs(at[1] - y) < BOX[1]), default=None)
        if mesh and mesh.stands(*at):
            place = "mesh"
        elif near:  # up there and no ship within reach: perhaps it wasn't where a straight line has it
            place = f"deck {near[1]}" if near[3] and near[0] < BOX[0] else "deck ?"
            here = tuple(a - b for a, b in zip(at, near[2]))
        else:
            place = "off" if mesh else "ground"
        ground[place] += pressed  # who only stands may well do so where no bot can walk: vanilla Suez spawns them there
        if place == "deck ?":
            unmeasured += step * (pressed and not fight)
        lives[r["player"], r["object"]].append(Sample(t, *here, pressed, fight, r["stuck"], place, at, r["behaviour"], r["route"]))
    if ground["off"] > ground["mesh"]:
        raise ValueError(f"{ground['off']} of {ground['off'] + ground['mesh']} samples of walking on the ground are off the mesh: it isn't this round's")
    return lives, step, unmeasured


def stretches(samples, step):
    """A life's samples in one frame of reference without a missing record (it sat in a vehicle, mostly); none where the frame isn't known."""
    run = []
    for sample in samples:
        frame = sample.place if sample.place[:4] == "deck" else "ground"
        if run and (frame != was or sample.t - run[-1].t > round(step * HZ)):
            yield run
            run = []
        if frame != "deck ?":
            run.append(sample)
        was = frame
    if run:
        yield run


def pressing(run):
    """The parts of it with the keys pressed from the first sample to the last, let go for GAP at most."""
    first = last = None
    for i, sample in enumerate(run):
        if sample.pressed:
            if first is not None and sample.t - run[last].t > GAP + 1:
                yield run[first:last + 1]
                first = None
            first, last = i if first is None else first, i
    if first is not None:
        yield run[first:last + 1]


def stays(run, radius, least):
    """Its parts, as long as they go, that stay within `radius` of where they began for `least` ticks."""
    i = 0
    while i < len(run):
        j = i + 1
        while j < len(run) and flat(run[i], run[j]) <= radius and abs(run[i].y - run[j].y) <= CLIMB:
            j += 1
        if run[j - 1].t - run[i].t >= least:
            yield run[i:j]
            i = j
        else:
            i += 1


def flat(a, b):
    """m between two samples seen from above: a stuck bot jumps every 2 s, which is no way gone."""
    return math.hypot(a.x - b.x, a.z - b.z)


def seconds(part):
    return (part[-1].t - part[0].t) / HZ


def mostly(part, what):
    return 2 * sum(map(what, part)) > len(part)


def speed(part):
    return sum(map(flat, part, part[1:])) / seconds(part)


def pushes(run, radius=RADIUS, least=LEAST):
    for part in pressing(run):
        for stay in stays(part, radius, least):
            if sum(sample.pressed for sample in stay) >= PRESSED * len(stay):
                yield stay


def measure(lives, step, unmeasured):
    """(the metrics, [(player, the push's samples, fight or not)])"""
    got, found, episodes = collections.Counter({"deck_unmeasured_s": unmeasured}), [], []
    for (player, _), samples in lives.items():
        for sample in samples:
            got["s"] += step
            got["flag_s"] += step * sample.stuck
            if sample.pressed and sample.place != "deck ?":
                got["fight_try_s" if sample.fight else "try_s"] += step
                if not sample.fight:
                    got[f"{sample.place.split()[0]}_try_s"] += step
        for run in stretches(samples, step):
            pushed, last = set(), None  # no episode goes on over what wasn't seen
            for push in pushes(run):
                fight, length = mostly(push, lambda sample: sample.fight), seconds(push)
                found.append((player, push, fight))
                pushed.update(sample.t for sample in push)
                got["fight_push_s" if fight else "push_s"] += length
                if fight:
                    continue
                got["pinned_s"] += length * (speed(push) < PINNED)
                for place, count in collections.Counter(sample.place.split()[0] for sample in push).items():
                    got[f"{place}_push_s"] += length * count / len(push)
                if last and push[0].t - last[-1].t <= AGAIN[0] and math.dist(push[0].at, last[-1].at) <= AGAIN[1]:
                    episodes[-1] += length
                else:
                    episodes.append(length)
                last = push
            got["slow_s"] += step * sum(sample.t not in pushed for slow in pushes(run, *SLOW) if not mostly(slow, lambda sample: sample.fight)
                                        for sample in slow)
            stood = {sample.t for stay in stays(run, RADIUS, LEAST) for sample in stay}
            got["wait_s"] += step * len(stood - pushed)
            got["flag_push_s"] += step * sum(sample.stuck and sample.t in pushed for sample in run)
            got["flag_wait_s"] += step * sum(sample.stuck and sample.t in stood - pushed for sample in run)
            got["flag_moving_s"] += step * sum(sample.stuck and sample.t not in pushed | stood for sample in run)
    got["push_episodes"], got["push_over_60s"], got["push_longest_s"] = len(episodes), sum(e > 60 for e in episodes), max(episodes, default=0)
    if step > 0.34:
        got["pinned_s"] = "a sample every 10 ticks is needed: with fewer, going to and fro looks like being held"
    for name in ("push_s", "try_s"):
        got[f"all_{name}"] = got[name] + got[f"fight_{name}"]
    for name in ("", "fight_", "all_", *(f"{place}_" for place in PLACES)):
        got[f"{name}push_per_100min"] = 6000 * got[f"{name}push_s"] / got[f"{name}try_s"] if got[f"{name}try_s"] else "not reached: nobody walked there"
    return {metric: got[metric.removeprefix("foot_")] for metric in METRICS}, found


def split(path, mod, level):
    """measure(), with a reason instead of the numbers that need a mesh where the level has none."""
    mesh = mesh_of(mod, level)
    out, found = measure(*read(path, mesh))
    if not mesh:
        out |= {name: "the level has no mesh" for name in METRICS if name.startswith(("foot_mesh_", "foot_off_"))}
    return out, found


def parse(log, recording):
    with gzip.open(log, "rt", errors="replace") as lines:
        starts = [json.loads(line.split(" ", 1)[1]) for line in lines if line.startswith("SIMLAB-START ")]
    if len(starts) != 1 or not re.fullmatch(r"mods/[^/\\]+", str(starts[0].get("mod")).strip("/")):
        raise ValueError("the log doesn't say which mod it was")
    return split(recording, starts[0]["mod"].strip("/"), str(starts[0]["level"]).strip("/"))[0]


def main(mod, *paths):
    for path in paths:
        out, found = split(path, mod, next(telemetry.records(path))["level"].strip("/"))
        print(f"{path}\n  {'':10}{'push s':>10}{'pressed s':>12}{'push s per 100 min pressed':>29}")
        for label, name in ("no fight", ""), ("fight", "fight_"), ("both", "all_"):
            rate = out[f"foot_{name}push_per_100min"]
            print(f"  {label:10}{out[f'foot_{name}push_s']:10.0f}{out[f'foot_{name}try_s']:12.0f}{rate if isinstance(rate, str) else format(rate, '.1f'):>29}")
        for name, value in out.items():
            print(f"  {name}: {value if isinstance(value, str) else f'{value:.6g}'}")
        for player, push, fight in sorted(found, key=lambda one: -seconds(one[1])):
            places = "+".join(sorted({sample.place for sample in push}))
            print(f"    {seconds(push):6.1f} s  player {player}, ticks {push[0].t}-{push[-1].t}, at {push[0].at[0]:.1f}/{push[0].at[1]:.1f}/{push[0].at[2]:.1f}, "
                  f"{places}, {speed(push):.2f} m/s{' fight' if fight else ''}, {collections.Counter(s.behaviour for s in push).most_common(1)[0][0]}, "
                  f"route {push[0].route}, flagged {sum(s.stuck for s in push) / len(push):.0%}")


if __name__ == "__main__":
    main(*sys.argv[1:])
