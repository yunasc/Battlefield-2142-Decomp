"""scenario.py without the game: made-up numbers, and fake_bf2142.py in its place.

    python3 -m unittest discover -s tools/simlab/scenarios -p 'test_*.py'
"""
import contextlib
import io
import json
import math
import random
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import scenario  # noqa: E402
import test_simlab  # noqa: E402
import test_titan  # noqa: E402
from scenario import HELD, UNDETERMINED, WORSE  # noqa: E402

ROUNDS = {"cerbere": ("Cerbere_Landing", "gpm_sp", 16, 15, 240), "gibraltar": ("Camp_Gibraltar", "gpm_sp", 32, 47, 240),
          "suez": ("Suez_Canal", "gpm_sp", 16, 15, 240), "suez-titan": ("Suez_Canal", "gpm_ti", 48, 47, 600)}


class Files(unittest.TestCase):
    def test_retail_and_enhanced_differ_in_the_mode_only(self):
        self.assertEqual({path.stem for path in HERE.glob("*.json")}, {f"{name}-{mode}" for name in ROUNDS for mode in ("retail", "enhanced")})
        seeds = set()
        for level, conditions in ROUNDS.items():
            (retail, judged), (enhanced, judged_too) = scenario.load(f"{level}-retail"), scenario.load(f"{level}-enhanced")
            self.assertEqual(tuple(retail["scenario"][name] for name in ("level", "mode", "size", "bots", "seconds")), conditions)
            self.assertEqual((retail["scenario"].pop("enhanced"), enhanced["scenario"].pop("enhanced")), (False, True))
            for spec in (retail, enhanced):
                del spec["hypothesis"]
                seeds.add((spec["bot_seeds"], *spec["world_seeds"]))
            if level == "suez-titan":  # Retail has none of the Enhanced AI's Titan play: 0 of 24 against 0 of 24 would pass for holding
                self.assertEqual([c["metric"] for c in judged_too[len(judged):]], ["titan_play", "titans_moved", "many_stranded"])
                del judged_too[len(judged):]
            self.assertEqual((retail, judged), (enhanced, judged_too))
            self.assertIn(retail["primary_metric"], [criterion["metric"] for criterion in judged])
        self.assertEqual(seeds, {("42-65", 1973272912)})


class Numbers(unittest.TestCase):
    def test_a_rare_jump_is_shown_and_decides_nothing(self):
        text = scenario.describe({"good": "lower", "margin": 10}, [0] * 24, [0] * 23 + [240])
        self.assertIn("mean 0 -> 10, difference +10, in single pairs +0 to +240, 1 of 24 differ", text)
        self.assertGreater((1 - 0.042) ** 24, 0.35)  # so often are 24 seeds without a jump that comes in 4.2 %


class Arrivals(unittest.TestCase):
    def outcome(self, losses, gains, n=24, good="higher"):
        same = n - losses - gains
        base, new = [1] * losses + [0] * gains + [0, 1] * n, [0] * losses + [1] * gains + [0, 1] * n
        base, new = base[:losses + gains + same], new[:losses + gains + same]
        return scenario.weigh({"good": good, "margin": 0.15}, *((new, base) if good == "lower" else (base, new)))[0]

    def test_bounds(self):
        for good in ("higher", "lower"):
            got = {pair: self.outcome(*pair, good=good) for pair in
                   ((0, 0), (1, 0), (1, 1), (1, 2), (2, 3), (2, 4), (5, 0), (6, 0), (7, 1), (8, 1), (12, 12), (0, 24), (24, 0))}
            self.assertEqual([pair for pair, outcome in got.items() if outcome == HELD], [(0, 0), (1, 2), (2, 4), (0, 24)])
            self.assertEqual([pair for pair, outcome in got.items() if outcome == WORSE], [(6, 0), (8, 1), (24, 0)])
        self.assertEqual([self.outcome(0, 0, n) for n in (1, 22, 23)], [UNDETERMINED, UNDETERMINED, HELD])

    def test_the_order_of_the_pairs_does_not_matter(self):
        shuffled = random.Random(3)
        for losses, gains in ((3, 5), (1, 2), (6, 0)):  # 3 and 5: the bootstrap once said one thing, once another
            pairs = [(1, 0)] * losses + [(0, 1)] * gains + [(1, 1), (0, 0)] * 12
            pairs = pairs[:24]
            seen = set()
            for _ in range(30):
                shuffled.shuffle(pairs)
                base, new = zip(*pairs)
                seen.add((scenario.weigh({"good": "higher", "margin": 0.15}, base, new),
                          scenario.describe({"good": "lower", "margin": 10}, [x * 0.1 for x in base], [y * 0.7 for y in new])))
            self.assertEqual(len(seen), 1)

    def test_the_errors_are_held_everywhere(self):
        """Every outcome of 24 pairs counted, for chances all over both hypotheses, not only at their edge."""
        n = 24
        outcomes = {(l, g): self.outcome(l, g) for l in range(n + 1) for g in range(n + 1 - l)}

        def chance(wanted, loss, gain):
            return math.fsum(math.comb(n, l) * math.comb(n - l, g) * loss**l * gain**g * max(0.0, 1 - loss - gain)**(n - l - g)
                             for (l, g), outcome in outcomes.items() if outcome == wanted)
        steps = [(l / 40, g / 40) for l in range(41) for g in range(41 - l)]
        false_pass = {pair: chance(HELD, *pair) for pair in steps if pair[0] - pair[1] >= 0.15 - 1e-9}
        false_alarm = {pair: chance(WORSE, *pair) for pair in steps if pair[0] <= pair[1]}
        self.assertLessEqual(max(false_pass.values()), 0.025)
        self.assertLessEqual(max(false_alarm.values()), 0.025)
        self.assertAlmostEqual(false_pass[0.15, 0], 0.85**24)  # 2.0 %; the bootstrap passed one loss too, 10.6 %
        self.assertGreater(0.85**24 + 24 * 0.15 * 0.85**23, 0.105)

    def test_the_order_the_proof_needs(self):
        for n in (1, 24):
            for l in range(n + 1):
                for g in range(n + 1 - l):
                    here = scenario.evidence(g, l, n, 0.15)
                    if l:
                        self.assertLess(here, scenario.evidence(g, l - 1, n, 0.15))
                        self.assertLess(here, scenario.evidence(g + 1, l - 1, n, 0.15))
                    if l + g < n:
                        self.assertLess(here, scenario.evidence(g + 1, l, n, 0.15))


class Series(test_simlab.Case):
    def setUp(self):
        super().setUp()
        mod = self.game / "mods/Project_Remaster_v17_Final/Init.con"
        mod.parent.mkdir()
        mod.write_text("x")

    def scenario(self, *arguments, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            got = scenario.main(list(map(str, arguments)))
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def made(self, name, *more):
        path = self.top / "made.json"
        self.scenario("make", name, "--series", "s", "--base", self.top / "old", "--new", self.top / "new", "--game", self.game,
                      "--symbols", self.top / "symbols", "--out", path, *more)
        return path

    def ran(self, name, *more, code=0):
        self.simlab("submit", self.made(name, *more), "--yes")
        self.simlab("run", "--jobs", 3, code=code)

    def verdict(self, code):
        return self.scenario("verdict", "s", "--root", self.root, code=code)

    def test_a_whole_series(self):
        self.ran("cerbere-retail")
        text = self.verdict(3)  # the stand-in's second build has 10 tickets more
        self.assertIn("eu_tickets: only described: mean 100 -> 110, difference +10, in single pairs +10 to +10, 24 of 24 differ", text)
        self.assertIn("nothing is decided", text)
        self.assertNotIn("NOT the scenario's", text)
        with self.subTest("the criteria changed afterwards"):
            copy = self.top / "scenarios"
            shutil.copytree(HERE, copy)
            path = copy / "cerbere-retail.json"
            path.write_text(path.read_text().replace('"margin": 10}', '"margin": 5}'))
            with mock.patch.object(scenario, "HERE", copy):
                self.assertIn("were changed", self.verdict(3))
        with self.subTest("a round's log is gone"):
            next(self.root.glob("logs/*.gz")).unlink()
            self.assertIn("1 rounds have no result", self.verdict(3))

    def test_a_trial_decides_nothing(self):
        self.ran("cerbere-retail", "--bot-seeds", "42-43")
        text = self.verdict(3)
        self.assertIn("2 pairs, the scenario asks for 24", text)
        self.assertIn("NOT the scenario's own bot seeds: 42, 43", text)

    def test_rounds_not_run(self):
        self.simlab("submit", self.made("cerbere-retail"), "--yes")
        self.assertIn("48 rounds have no result", self.verdict(3))

    def test_metrics_without_a_value(self):
        self.ran("cerbere-retail")
        real = scenario.simlab.Lab.metrics

        def holes(lab, attempt, spec):
            values, failures = real(lab, attempt, spec)
            return {**values, "pac_points": (None, "insufficient data: made up")}, failures
        with mock.patch.object(scenario.simlab.Lab, "metrics", holes):
            self.assertIn("pac_points: UNDETERMINED: 24 pairs without a value: insufficient data: made up", self.verdict(3))

    def test_a_recording_the_parser_refuses(self):
        self.ran("gibraltar-retail", code=1)  # the stand-in's has no Toll: the series stops
        self.assertIn("s: UNDETERMINED", self.verdict(3))

    def test_arrivals_of_a_whole_series(self):
        losses, hole = 0, False

        def metrics(lab, attempt, spec):  # the stand-in's recording has no Toll
            run = lab.row("SELECT * FROM run WHERE key = ?", attempt["run_key"])
            new = lab.row("SELECT arm FROM series_run WHERE run_key = ?", run["key"])["arm"] == "new"
            values = {name: (0, None) for name in scenario.simlab.metric_kinds(spec)}
            values["pac_arrived"] = 1, None
            values["eu_arrived"] = (None, "the eu team had no walker") if hole and new and run["ai_seed"] == 65 else \
                (int(not (new and run["ai_seed"] < 42 + losses)), None)
            return values, []
        with mock.patch.object(scenario.simlab.Lab, "metrics", metrics):
            self.ran("gibraltar-retail")
            text = self.verdict(0)
            self.assertIn("s: held on these seeds", text)
            self.assertNotIn("no regression", text)
            self.assertIn("gate_stuck_s: only described", text)
            losses = 1
            self.assertIn("eu_arrived: UNDETERMINED: 1 pairs worse, 0 better of 24", self.verdict(3))
            losses = 6
            self.assertIn("eu_arrived: WORSE on these seeds: 6 pairs worse", self.verdict(1))
            losses, hole = 0, True
            self.assertIn("eu_arrived: UNDETERMINED: 1 pairs without a value: the eu team had no walker", self.verdict(3))

    def titan(self, base, new, code):
        """24 pairs of made-up Titan rounds through the real parser: base(i) against new(i)."""
        real, made = scenario.simlab.load_parser("titan")[1], {}

        def metrics(lab, attempt, spec):  # the stand-in's recording has no Titan
            run = lab.row("SELECT * FROM run WHERE key = ?", attempt["run_key"])
            key = lab.row("SELECT arm FROM series_run WHERE run_key = ?", run["key"])["arm"], run["ai_seed"] - 42
            if key not in made:
                made[key] = {"base": base, "new": new}[key[0]](key[1]).parsed()
            values = {name: (0, None) for name in scenario.simlab.metric_kinds(spec) if name not in real}
            return values | {name: (None, value) if type(value) is str else (value, None) for name, value in made[key].items()}, []
        with mock.patch.object(scenario.simlab.Lab, "metrics", metrics):
            if not self.root.exists():
                self.ran("suez-titan-enhanced")
            return self.verdict(code)

    def test_the_enhanced_titan_play_disappears(self):
        alive = test_titan.alive
        self.assertIn("s: held on these seeds", self.titan(lambda i: alive(), lambda i: alive(), 0))
        self.assertIn("titan_play: WORSE on these seeds: 6 pairs worse", self.titan(lambda i: alive(), lambda i: alive(play=i >= 6), 1))
        self.assertIn("titans_moved: WORSE", self.titan(lambda i: alive(), lambda i: alive(moved=False), 1))
        self.assertIn("many_stranded: WORSE", self.titan(lambda i: alive(), lambda i: alive(stranded=7), 1))
        self.assertIn("titan_play: UNDETERMINED: base is good in 5 of 24 rounds only",
                      self.titan(lambda i: alive(play=i < 5), lambda i: alive(play=i < 5), 3))

    def test_no_boarding_with_the_shields_up_is_no_loss(self):
        def boarded(_):
            made = test_titan.alive(when=100)
            made.events.clear()  # the shield falls first, the two hits of alive() don't
            made.left = {1: test_titan.FULL, 2: test_titan.FULL}
            made.fired = 0
            made.bot(40, 1, 0, 1, (574, 55, -316))
            made.bot(8, 1, 100, 110, (601, 163, -242), "TitanCrew")
            made.hit(150, 1, 0.9, at=(400, -200))
            made.hit(160, 2, 0.9, at=(-200, 20))
            made.hit(200, 1, 0.5)
            made.bot(4, 2, 250, 300, (400, 148, -200), "TitanAttack")
            return made
        self.assertIs(boarded(0).parsed()["eu_seen_aboard"], True)
        text = self.titan(boarded, lambda i: test_titan.alive(), 0)
        self.assertNotIn("seen_aboard", text)

    def test_other_conditions(self):
        path = self.made("cerbere-retail")
        path.write_text(path.read_text().replace('"seconds": 240', '"seconds": 2'))
        self.simlab("submit", path, "--yes")
        self.assertIn("were changed", self.verdict(3))

    def test_what_is_refused(self):
        self.assertIn("exists", self.scenario("make", "cerbere-retail", "--series", "s", "--base", "a", "--new", "b",
                                              "--out", self.made("cerbere-retail"), code=2))
        self.assertIn("no results", self.scenario("verdict", "s", "--root", self.top / "nowhere", code=2))
        self.assertFalse((self.top / "nowhere").exists())
        self.simlab("submit", self.spec(), "--yes")
        self.assertIn("wasn't made from a scenario", self.scenario("verdict", "s1", "--root", self.root, code=2))


if __name__ == "__main__":
    unittest.main()
