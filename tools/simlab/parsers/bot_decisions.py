"""What the bots' anti-air and their ways out of a vehicle in danger came to, from the categories
ai.anti_air and ai.bail_out (docs/telemetry.md, which says what each event leaves out). Both sides' bots together.

Seconds are the time between two changes, up to the recording's end. Where nothing of a kind was there to
be seen (no aircraft flown, no vehicle in danger) a metric has a reason, not a 0.

    PYTHONPATH=tools/simlab python3 tools/simlab/parsers/bot_decisions.py <n>.telemetry.gz ...

prints these and, for each kind of gun or launcher, why its trigger wasn't pressed.
"""
import collections
import sys

import telemetry

TELEMETRY = ("ai.anti_air", "ai.bail_out")
HZ = telemetry.HZ
# What keeps a trigger up at an aircraft (BotManager::fire). "allowed": nothing, which is leave to fire and no shot;
# None: the plan with the trigger didn't run.
WHY = ("allowed", "weapon_not_in_hand", "not_in_sight", "too_near", "too_far", "no_lock", "lock_tracking", "off_aim",
       "overheated", "blast", "mate_in_line", "pose", "waiting", "no_rounds", None)
METRICS = {
    "aircraft_s": "number",          # seconds of each aircraft with somebody in it, added up; of these:
    "aircraft_tracked_s": "number",  # an enemy's lock was closing or closed
    "aircraft_locked_s": "number",   # closed
    "aircraft_chased_s": "number",   # an enemy's seeker was on its way
    "aa_target_s": "number",         # bot-seconds with an enemy aircraft for a target; of these:
    **{f"aa_{why or 'unasked'}_s": "number" for why in WHY},
    "aa_shots": "number",            # that really went off meanwhile, of any weapon
    "aa_launches": "number",         # heat seekers launched by bots with an aircraft (somebody in it as the bots last looked, a tick before) locked, or in the lock's sight
    "aa_launches_unlocked": "number",  # of these before the lock closed: they chase nothing at first
    "bail_dangers": "number",        # times a bot weighed a way out in danger; how they ended:
    "bail_left": "number",           # was out of it alive
    "bail_died": "number",           # died before it was seen outside
    "bail_gone": "number",           # left the round while in it
    "bail_released": "number",       # no longer a bot's player: a script took it over
    "bail_over": "number",           # the danger was over at a later look
    "bail_open": "number",           # the recording ended first
    "bail_left_s": "number",         # the mean time from the first decision to being out, of those that got out
    "bail_decisions": "number",      # wishes, none of them an exit yet; of these:
    "bail_not_out": "number",        # for something else than the way out
    "bail_overruled": "number",      # for the way out while another behaviour ran
}


def read(path):
    """(aircraft seconds by what, target seconds by (type, weapon, why), shots, launches, dangers' ends, their times, decisions)"""
    sky, aimed, launches, shots = collections.Counter(), collections.Counter(), [], 0
    ends, times, decisions = collections.Counter(), [], collections.Counter()
    open_ = {}  # ("exposed", object) or ("engage", player) -> its last record
    danger = set()

    def close(key, t):
        last = open_.pop(key, None)
        if not last:
            return
        seconds = (t - last["t"]) / HZ
        if key[0] == "engage":
            aimed[last["type"], last["weapon"], last["gate"]] += seconds
            return
        for name, so in (("flown", True), ("tracked", last["lock"] != "none"), ("locked", last["lock"] == "locked"), ("chased", last["chased"])):
            sky[name] += seconds if so else 0

    for record in telemetry.records(path):
        kind, t = (record["c"], record["e"]), record["t"]
        if kind == ("telemetry", "begin") and (record.get("filter") or set(TELEMETRY) - set(record["categories"])):
            raise ValueError(f"a recording of {' and '.join(TELEMETRY)} without a filter is needed")
        if kind == ("telemetry", "end"):
            for key in list(open_):
                close(key, t)
        elif kind == ("ai.anti_air", "exposed"):
            key = "exposed", record["object"]
            close(key, t)
            if record["lock"] is not None:
                open_[key] = record
        elif kind == ("ai.anti_air", "engage"):
            key = "engage", record["player"]
            close(key, t)
            if record["target"] is not None:
                if record["gate"] not in WHY:
                    raise ValueError(f"a trigger held back for an unknown reason: {record['gate']}")
                open_[key] = record
        elif kind == ("ai.anti_air", "shot"):
            if "rounds" in record:
                raise ValueError("a draft build's recording: its shots are not one a line")
            shots += 1
        elif kind == ("ai.anti_air", "launch") and record["ai"] and ("exposed", record["lock_target"]) in open_:
            launches.append(record)
        elif kind == ("ai.bail_out", "decision"):
            danger.add(record["player"])
            decisions["all"] += 1
            decisions["not_out"] += record["choice"] != "out"
            decisions["overruled"] += record["choice"] == "out" and record["behaviour"] != "Change"
        elif kind == ("ai.bail_out", "ended"):
            danger.discard(record["player"])
            ends[record["why"]] += 1
            if record["why"] == "left":
                times.append(record["ticks"] / HZ)
    ends["open"] = len(danger)
    return sky, aimed, shots, launches, ends, times, decisions


def parse(log, recording):
    sky, aimed, shots, launches, ends, times, decisions = read(recording)
    ground = None if sky["flown"] else "not reached: nobody flew an aircraft"
    target = ground or (None if aimed else "not reached: no bot had an enemy aircraft for a target")
    why = collections.Counter()
    for (_, _, gate), seconds in aimed.items():
        why[gate] += seconds
    safe = None if decisions["all"] else "not reached: no bot weighed a way out in danger"
    return {
        "aircraft_s": ground or sky["flown"],
        **{f"aircraft_{name}_s": ground or sky[name] for name in ("tracked", "locked", "chased")},
        "aa_target_s": target or sum(why.values()),
        **{f"aa_{name or 'unasked'}_s": target or why[name] for name in WHY},
        "aa_shots": target or shots,
        "aa_launches": ground or len(launches),
        "aa_launches_unlocked": ground or sum(one["locked_on"] is None for one in launches),
        "bail_dangers": safe or sum(ends.values()),
        "bail_left": safe or ends["left"], "bail_died": safe or ends["dead"],
        "bail_gone": safe or ends["gone"], "bail_released": safe or ends["released"], "bail_over": safe or ends["over"],
        "bail_open": safe or ends["open"],
        "bail_left_s": safe or (sum(times) / len(times) if times else "not reached: nobody got out"),
        "bail_decisions": safe or decisions["all"], "bail_not_out": safe or decisions["not_out"],
        "bail_overruled": safe or decisions["overruled"],
    }


def main(paths):
    for path in paths:
        print(path)
        for name, value in parse(None, path).items():
            print(f"  {name}: {value if isinstance(value, str) else f'{value:g}'}")
        for (kind, weapon, why), seconds in sorted(read(path)[1].items(), key=lambda item: -item[1]):
            print(f"    {seconds:7.1f} s  {kind}, {weapon}: {why or 'unasked'}")


if __name__ == "__main__":
    main(sys.argv[1:])
