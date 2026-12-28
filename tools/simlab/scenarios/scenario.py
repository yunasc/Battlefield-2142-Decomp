#!/usr/bin/env python3
"""Regression scenarios for simlab: `make` turns one into an ordinary simlab
description with your paths, `verdict` says what a finished series showed on
its own seeds, not what others would show. Neither starts a round. See docs/simlab-scenarios.md.
"""
import argparse
import contextlib
import hashlib
import json
import math
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import simlab  # noqa: E402
from simlab import need, say  # noqa: E402

HELD, WORSE, UNDETERMINED = "held on these seeds", "WORSE on these seeds", "UNDETERMINED"
CODES = {HELD: 0, WORSE: 1, UNDETERMINED: 3}  # 2: an error, as in simlab.py


def load(name):
    """A scenario: (its spec without series, arms and paths; its criteria). The hypothesis carries the file's hash:
    simlab keeps it with the series, so criteria changed afterwards are noticed."""
    path = HERE / f"{name}.json"
    need(re.fullmatch(r"[a-z0-9-]+", name) and path.is_file(), f"there is no scenario {name}")
    data = path.read_bytes()
    given = json.loads(data)
    spec = given["spec"]
    spec["hypothesis"] += f" [{name} {hashlib.sha256(data).hexdigest()[:16]}]"
    kinds = simlab.metric_kinds({"parser": None, **spec})
    for criterion in given["criteria"]:
        metric, margin = criterion["metric"], criterion["margin"]
        need(kinds.get(metric) in ("binary", "number"), f"{name}: {metric} isn't there in every round")
        need(criterion["good"] in ("higher", "lower", "either") and simlab.finite(margin) and margin > 0
             and (kinds[metric] == "number" or criterion["good"] != "either" and margin < 1), f"{name}: {metric}'s criterion")
        need("seen" not in criterion or kinds[metric] == "binary" and type(criterion["seen"]) is int and criterion["seen"] > 0,
             f"{name}: {metric}'s seen")
    return spec, given["criteria"]


def normal(spec):
    """The description as simlab reads and keeps it."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "spec.json"
        path.write_text(json.dumps(spec))
        out = simlab.load_spec(path)
    del out["timeout"]  # simlab keeps it elsewhere
    return out


def make(options):
    spec, _ = load(options.scenario)
    spec["series"] = options.series
    spec["arms"] = {arm: {"binary": str(Path(getattr(options, arm)).resolve())} for arm in ("base", "new")}
    if options.symbols:
        for arm in spec["arms"].values():
            arm["symbols"] = str(Path(options.symbols).resolve())
    if options.game:
        spec["game"] = str(Path(options.game).resolve())
    if options.bot_seeds:
        spec["bot_seeds"] = options.bot_seeds
    normal(spec)
    with open(options.out, "x") as file:
        file.write(json.dumps(spec, indent=2) + "\n")
    say(f"{options.out}: check and queue it with simlab.py submit")
    return 0


def describe(criterion, base, new):
    """A number's differences. Nothing is decided by them: a rare jump may be missing from all of these seeds."""
    differences = [y - x for x, y in zip(base, new)]
    n = len(differences)
    return (f"mean {math.fsum(base) / n:.4g} -> {math.fsum(new) / n:.4g}, difference {math.fsum(differences) / n:+.4g}, "
            f"in single pairs {min(differences):+.4g} to {max(differences):+.4g}, {sum(map(bool, differences))} of {n} differ; "
            f"wanted {criterion['good']}, margin {criterion['margin']:g}")


def evidence(gains, losses, n, margin):
    """How much `n` pairs speak for "the share fell by less than `margin`". Only an order of the outcomes is needed here:
    one more gain never lowers it, one more loss never raises it."""
    return sum((1 + part * (1 + margin))**gains * (1 - part * (1 - margin))**losses * (1 + part * margin)**(n - gains - losses)
               for part in (i / 10 for i in range(1, 10)))


def exceeds(gains, losses, n, margin, cells=500):
    """An upper bound of the p-value of "the share fell by `margin` or more", whatever the chances of a gain and a loss.

    The outcomes that speak at least as much against it get less likely with fewer gains and more losses, so a fall of
    exactly `margin` is the worst case: the chance of a gain q, of a loss q + margin. Of these, too, a cell a <= q <= b
    is at most as likely as gain b with loss a + margin. No q between the cells is left out.
    shortcut: every outcome is counted, so up to some hundred pairs."""
    seen = evidence(gains, losses, n, margin) * (1 - 1e-12)
    outcomes = [(g, l, math.comb(n, g) * math.comb(n - g, l)) for g in range(n + 1) for l in range(n + 1 - g)
                if evidence(g, l, n, margin) >= seen]
    top, worst = (1 - margin) / 2, 0.0
    for cell in range(cells):
        gain, loss = top * (cell + 1) / cells, top * cell / cells + margin
        rest = max(0.0, 1 - gain - loss)
        worst = max(worst, math.fsum(ways * gain**g * loss**l * rest**(n - g - l) for g, l, ways in outcomes))
    return min(1.0, worst)


def weigh(criterion, base, new):
    """(outcome, why) of a metric that is yes or no, from how many pairs got worse and better: their order doesn't matter.
    Were the seeds drawn at random, each of the two claims would be wrong in 2.5 % of the series at most."""
    if criterion["good"] == "lower":
        base, new = new, base
    losses, gains, both = simlab.paired_binary(base, new)
    n, margin = len(base), criterion["margin"]
    within = exceeds(gains, losses, n, margin)
    worse = both / 2 if losses > gains else 1.0  # the exact sign test, one side of it
    text = (f"{losses} pairs worse, {gains} better of {n}, margin {margin:g}; were the seeds random: "
            f"p <= {within:.3g} for worse by the margin or more, p <= {worse:.3g} for not worse")
    return HELD if within <= 0.025 else WORSE if worse <= 0.025 else UNDETERMINED, text


def judge(lab, series):
    """(outcome, lines to print)"""
    spec = lab.spec(series)
    found = re.search(r" \[([a-z0-9-]+) [0-9a-f]{16}\]$", spec["hypothesis"])
    need(found, f"{series} wasn't made from a scenario")
    template, criteria = load(found[1])
    seeds = simlab.seed_list("bot_seeds", template["bot_seeds"], simlab.AI_SEED_MAX)
    ordered = len(seeds) * len(template["world_seeds"])
    own = {name: spec[name] for name in ("series", "arms", "game", "profile", "bot_seeds")}
    if set(spec["arms"]) != {"base", "new"} or normal({**template, **{name: value for name, value in own.items() if value is not None}}) != spec:
        return UNDETERMINED, [f"the series isn't {found[1]} as it is now: its conditions or the criteria were changed"]
    if twins := lab.twins(series):
        return UNDETERMINED, [twins]

    lines, pairs, lost = [], {}, 0
    if spec["bot_seeds"] != seeds:
        lines.append(f"NOT the scenario's own bot seeds: {', '.join(map(str, spec['bot_seeds']))}")
    for run in simlab.series_runs(lab, series):
        attempt = lab.row("SELECT * FROM attempt WHERE id = ?", run["good_attempt"]) if run["state"] == "done" else None
        if attempt and lab.log_fine(attempt):
            pairs.setdefault(run["pair"], {})[run["arm"]] = attempt
        else:
            lost += 1
            lines.append(f"no result: {run['pair']} {run['arm']}: {run['error'] or ('damaged or gone' if attempt else run['state'])}")
    whole = [pair for pair in pairs.values() if len(pair) == 2]
    if lost:
        return UNDETERMINED, lines + [f"{lost} rounds have no result"]
    if len(whole) < ordered:
        return UNDETERMINED, lines + [f"{len(whole)} pairs, the scenario asks for {ordered}"]
    same = sum(pair["base"]["fingerprint"] == pair["new"]["fingerprint"] for pair in whole)
    lines.append(f"{len(whole)} pairs, {same} with the same final fingerprint in both builds")

    metrics = [{arm: lab.metrics(attempt, spec)[0] for arm, attempt in pair.items()} for pair in whole]
    kinds, outcomes = simlab.metric_kinds(spec), []
    for criterion in criteria:
        name = criterion["metric"]
        cells = [(pair["base"][name], pair["new"][name]) for pair in metrics]
        reasons = sorted({why or "no value" for cell in cells for value, why in cell if value is None})
        if reasons:
            holes = sum(None in (x, y) for (x, _), (y, _) in cells)
            outcome, text = UNDETERMINED, f"{holes} pairs without a value: {'; '.join(reasons)}"
        else:
            values = [x for (x, _), _ in cells], [y for _, (y, _) in cells]
            if kinds[name] == "number":
                lines.append(f"{name}: only described: {describe(criterion, *values)}")
                continue
            outcome, text = weigh(criterion, *values)
            good = sum(value == (criterion["good"] == "higher") for value in values[0])
            if outcome == HELD and good < criterion.get("seen", 0):  # what base hardly ever has can't be seen to go
                outcome, text = UNDETERMINED, f"base is good in {good} of {len(whole)} rounds only, {criterion['seen']} are needed to see it lost; {text}"
        outcomes.append(outcome)
        lines.append(f"{name}: {outcome}: {text}")
    if not outcomes:
        return UNDETERMINED, lines + ["no metric here is yes or no: the numbers are described, nothing is decided"]
    return next(outcome for outcome in (WORSE, UNDETERMINED, HELD) if outcome in outcomes), lines


def verdict(options):
    root = Path(options.root or simlab.default_root())
    need((root / "simlab.sqlite").is_file(), f"{root}: no results of simlab there")
    with contextlib.closing(simlab.Lab(root)) as lab:
        outcome, lines = judge(lab, options.series)
    for line in lines:
        say(f"  {line}")
    say(f"{options.series}: {outcome}")
    return CODES[outcome]


def main(argv=None):
    parser = argparse.ArgumentParser(prog="scenario.py", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("make", help="write a simlab description")
    command.add_argument("scenario", choices=sorted(path.stem for path in HERE.glob("*.json")))
    command.add_argument("--series", required=True, help="the series' name")
    command.add_argument("--base", required=True, help="the bf2142 to compare with")
    command.add_argument("--new", required=True, help="the changed bf2142")
    command.add_argument("--game", help="the installation (default: simlab's)")
    command.add_argument("--symbols", help="the symbols directory of both builds (default: simlab's)")
    command.add_argument("--bot-seeds", help="other seeds than the scenario's, for a trial")
    command.add_argument("--out", required=True, help="a file that isn't there yet")
    command.set_defaults(run=make)
    command = commands.add_parser("verdict", help="what a finished series showed on its seeds")
    command.add_argument("series")
    command.add_argument("--root", help="as for simlab.py")
    command.set_defaults(run=verdict)
    options = parser.parse_args(argv)
    try:
        return options.run(options)
    except (simlab.Error, OSError, sqlite3.Error) as error:
        print(f"scenario: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
