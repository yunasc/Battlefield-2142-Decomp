"""The game's telemetry (docs/telemetry.md): ordering it, reading it back and
telling a whole recording from a broken one. Used by simlab.py and the parsers."""
import gzip
import hashlib
import json
from pathlib import Path

VERSION = 1
HZ = 30
EVENTS = {
    "ai.navigation": {"route", "stuck", "freed", "move"},
    "vehicle": {"appeared", "gone", "enter", "seat", "leave", "wrecked", "state"},
    "damage": {"hit", "death"},
    "ai.combat": {"target", "shot"},
    "spawn": {"join", "left", "soldier", "vehicle"},
    "ai.anti_air": {"engage", "shot", "exposed", "launch"},
    "ai.bail_out": {"decision", "ended"},
}
CATEGORIES = tuple(EVENTS)
OWN = {"control_point", "start", "end", "incomplete"}  # the recording's own, after its begin
REASONS = {"time", "next_map", "closed"}
FILE = "telemetry.jsonl"  # in the attempt's directory, where the game runs
# A parser that reads recordings is another parser when this file changes.
SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def order(given):
    """scenario.telemetry as it goes into the conditions; ValueError for a wrong one."""
    if not isinstance(given, dict) or set(given) - {"categories", "every", "filter"}:
        raise ValueError("an object with categories, every and filter is expected")
    categories, every, chosen = given.get("categories"), given.get("every", 30), given.get("filter", "")
    if not isinstance(categories, list) or not categories or not all(type(name) is str for name in categories) \
            or set(categories) - set(CATEGORIES):
        raise ValueError(f"categories: a list from {', '.join(CATEGORIES)}")
    if type(every) is not int or not 1 <= every <= 9999:
        raise ValueError("every: ticks from 1 to 9999")
    if type(chosen) is not str:
        raise ValueError("filter: a string is expected")  # the game refuses a wrong one
    # In one order, so that the same recording is the same condition.
    return {"categories": [name for name in CATEGORIES if name in categories], "every": every, "filter": chosen}


def arguments(ordered):
    out = ["--telemetry", ",".join(ordered["categories"]), "--telemetry-every", str(ordered["every"]), "--telemetry-file", FILE]
    return out + (["--telemetry-filter", ordered["filter"]] if ordered["filter"] else [])


def constant(name):
    raise ValueError(f"{name} is no JSON")


def records(path):
    """Every line of a recording, the first and the last too. ValueError where it
    isn't whole; so a reader must go to the end before it trusts what it read."""
    path = Path(path)
    number, tick, last, begin, started = 0, 0, None, None, False
    with gzip.open(path, "rb") if path.suffix == ".gz" else open(path, "rb") as file:
        for line in file:
            try:
                record = json.loads(line, parse_constant=constant) if line.endswith(b"\n") else None
            except ValueError:
                record = None
            if not isinstance(record, dict):
                raise ValueError(f"telemetry: line {number + 1} is cut or broken")
            if last and last["c"] == "telemetry" and last["e"] in ("end", "incomplete"):
                raise ValueError("telemetry: it goes on after its end")
            if type(record.get("n")) is not int or record["n"] != number:
                raise ValueError(f"telemetry: record {number} is missing")
            if type(record.get("t")) is not int or record["t"] < tick:
                raise ValueError(f"telemetry: record {number} goes back in time")
            if type(record.get("c")) is not str or type(record.get("e")) is not str:
                raise ValueError(f"telemetry: record {number} doesn't say what it is")
            if number == 0:
                if (record["c"], record["e"], record.get("v"), record.get("hz")) != ("telemetry", "begin", VERSION, HZ) \
                        or not isinstance(record.get("categories"), list):
                    raise ValueError("telemetry: it begins as no known version does")
                begin = record
            elif record["e"] not in (OWN if record["c"] == "telemetry" else
                                     EVENTS.get(record["c"], ()) if record["c"] in begin["categories"] else ()):
                raise ValueError(f"telemetry: record {number} is a {record['c']} {record['e']}, which doesn't belong there")
            elif record["c"] == "telemetry" and record["e"] in ("control_point", "start"):
                if started:
                    raise ValueError(f"telemetry: a {record['e']} after its start")
                started = record["e"] == "start"
            yield record
            number, tick, last = number + 1, record["t"], record
    if last and (last["c"], last["e"]) == ("telemetry", "incomplete"):
        raise ValueError(f"telemetry: the game gave it up: {last.get('why')}")
    if not last or (last["c"], last["e"]) != ("telemetry", "end"):
        raise ValueError("telemetry: it has no end")
    if not started:
        raise ValueError("telemetry: it has no start")
    if last.get("reason") not in REASONS:
        raise ValueError(f"telemetry: it ended for an unknown reason: {last.get('reason')}")
    if last.get("lines") != number - 1:
        raise ValueError(f"telemetry: {number - 1} records before the end, which counts {last.get('lines')}")


def check(path, conditions, ended):
    """The SHA-256 of a round's recording if it is whole and of that round, else ValueError.
    `ended` is the round's SIMLAB-END."""
    ticks = ended["ticks"]
    scenario = conditions["scenario"]
    ordered = scenario["telemetry"]
    if not Path(path).is_file():
        raise ValueError("telemetry: the game wrote none")
    start = end = None
    for record in records(path):
        if record["c"] != "telemetry":
            continue
        if record["e"] == "begin":
            expected = {"categories": ordered["categories"], "every": ordered["every"], "filter": ordered["filter"] or None,
                        "size": scenario["size"], "enhanced": scenario["enhanced"], "disabled": scenario.get("disable"),
                        **{name: conditions[name] for name in ("world_seed", "ai_seed", "spawn_seed")}}
            for name, value in expected.items():
                if record.get(name) != value:
                    raise ValueError(f"telemetry: {name} was {record.get(name)}, not {value}")
            for name in ("level", "mode"):
                if str(record.get(name)).strip("/").lower() != scenario[name].lower():
                    raise ValueError(f"telemetry: {name} was {record.get(name)}, not {scenario[name]}")
        elif record["e"] == "start":
            start = record["t"]
        elif record["e"] == "end":
            end = record["t"]
            # The one word for what SIMLAB-END calls round_end (the round was over) is next_map (main.cpp).
            if (record["reason"], ended["reason"]) not in (("time", "time"), ("next_map", "round_end")):
                raise ValueError(f"telemetry: it ended for {record['reason']}, the round for {ended['reason']}")
    if end - start != ticks:
        raise ValueError(f"telemetry: it covers {end - start} ticks of {ticks}")
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()
