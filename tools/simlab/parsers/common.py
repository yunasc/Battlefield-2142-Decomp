"""What every --simulate run prints at its end (main.cpp, "after N s: ...")."""
import gzip
import re

METRICS = {
    "pac_tickets": "number", "eu_tickets": "number",
    "pac_points": "number", "eu_points": "number", "neutral_points": "number",
    "pac_kills": "number", "eu_kills": "number", "pac_deaths": "number", "eu_deaths": "number",
    "objects_out": "number",
}

RESULT = re.compile(r"after \d+ s: tickets PAC (-?\d+), EU (-?\d+); control points:(.*)")
PLAYER = re.compile(r"  .+ (PAC|EU ) (?:alive|dead) +at \S+ kills (-?\d+) deaths (\d+), ")
OUT = re.compile(r"  (\d+) objects out of the world")


def parse(path):
    results, objects_out = [], 0
    kills, deaths = {"PAC": 0, "EU": 0}, {"PAC": 0, "EU": 0}
    with gzip.open(path, "rt", errors="replace") as log:
        for line in log:
            if found := RESULT.match(line):
                results.append(found)
            elif found := PLAYER.match(line):
                team = found[1].strip()
                kills[team] += int(found[2])
                deaths[team] += int(found[3])
            elif found := OUT.match(line):  # printed only when there are any
                objects_out = int(found[1])
    if len(results) != 1:
        raise ValueError(f"{len(results)} lines \"after N s: tickets ...\" instead of one")
    owners = [point.rpartition(":")[2] for point in results[0][3].split()]
    return {
        "pac_tickets": int(results[0][1]), "eu_tickets": int(results[0][2]),
        "pac_points": owners.count("PAC"), "eu_points": owners.count("EU"), "neutral_points": owners.count("-"),
        "pac_kills": kills["PAC"], "eu_kills": kills["EU"], "pac_deaths": deaths["PAC"], "eu_deaths": deaths["EU"],
        "objects_out": objects_out,
    }
