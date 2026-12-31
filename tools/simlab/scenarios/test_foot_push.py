"""parsers/foot_push.py on made-up rounds: a bot that is held, and everything that only looks like one."""
import gzip
import json
import math
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import scenario  # noqa: E402

_, METRICS, parse, TELEMETRY = scenario.simlab.load_parser("foot_push")
MOD, LEVEL = "mods/made_up", "Nowhere"


def qtr(side=200.0):
    """A flat floor from 0/0 to side/side at height 0: one leaf, two triangles."""
    def rows(form, *given):
        return struct.pack("<I", len(given)) + b"".join(struct.pack(form, *row) for row in given)
    corners = (0, 0, 0), (0, 0, side), (side, 0, side), (side, 0, 0)
    return struct.pack("<2I5f", 1, 3, -500, -500, 500, 500, 1000) + rows("<4I2B2xI", (0, 0, 0, 0, 1, 2, 0)) \
        + rows("<2BHI3f", (3, 0, 0, 0, 0, 1, 0), (3, 0, 0, 3, 0, 1, 0)) + rows("<I", (0,), (1,)) + rows("<3f", *corners) \
        + rows("<I", (0,), (1,), (2,), (0,), (2,), (3,)) + rows("<i", *[(-1,)] * 6)


class Round:
    def __init__(self, seconds=100, every=10, **begin):
        self.seconds, self.every, self.events = seconds, every, []
        self.begin = {"level": LEVEL, "mode": "gpm_ti", "size": 48, "filter": None, "categories": list(TELEMETRY), **begin}

    def bot(self, start, stop, where, player=3, soldier=1003, keys=lambda i: 1, does="MoveTo", flag=False, seat=None):
        """`where` is a place, or gives one for the seconds since `start`; `keys` None: no record of that sample."""
        for i, t in enumerate(range(round(start * 30), round(stop * 30) + 1, self.every)):
            if keys(i) is None:
                continue
            x, y, z = where(i * self.every / 30) if callable(where) else where
            self.events.append((t, "ai.navigation", "move", dict(player=player, object=soldier, team=1, type="soldier", seat=seat, x=x, y=y, z=z,
                                                                 throttle=keys(i), strafe=0, behaviour=does, route="found", stuck=flag)))
        return self

    def titan(self, second, x, after=1.0, part=None):
        self.events.append((round(second * 30), "damage", "hit", dict(type="as_titan_playtest", part=part, before=1.0, after=after, x=x, y=152, z=0)))
        return self

    def parsed(self, mesh=True, game=True):
        with tempfile.TemporaryDirectory() as top:
            top = Path(top)
            level = top / "game" / MOD / "Levels" / LEVEL
            level.mkdir(parents=True)
            if game:
                with zipfile.ZipFile(level / "server.zip", "w") as packed:
                    packed.writestr("AIPathFinding/Infantry.qtr" if mesh else "Init.con", qtr())
            lines = [(0, "telemetry", "begin", {"v": 1, "hz": 30, "every": self.every, **self.begin}), (0, "telemetry", "start", {})]
            lines += sorted(self.events, key=lambda event: event[0]) + [(self.seconds * 30, "telemetry", "end", {"reason": "time"})]
            with gzip.open(top / "r.gz", "wt") as file:
                for n, (t, c, e, values) in enumerate(lines):
                    file.write(json.dumps({"n": n, "t": t, "c": c, "e": e, **values, **({"lines": n} if e == "end" else {})}) + "\n")
            with gzip.open(top / "l.gz", "wt") as file:
                file.write("some line\nSIMLAB-START " + json.dumps({"v": 1, "mod": MOD, "level": LEVEL}) + "\n")
            with mock.patch.dict(os.environ, {"BF2142_GAME_DIR": str(top / "game")}):
                out = parse(top / "l.gz", top / "r.gz")
        assert set(out) == set(METRICS)
        return {name[5:]: value for name, value in out.items()}


FLOOR, BESIDE = (50, 0, 50), (-50, 0, 50)


class Parser(unittest.TestCase):
    def seconds(self, got, **wanted):
        """These metrics, and every other of the pushes and waits is 0."""
        for name in ("push_s", "pinned_s", "fight_push_s", "wait_s", "slow_s", "mesh_push_s", "off_push_s", "deck_push_s", "deck_unmeasured_s"):
            self.assertAlmostEqual(got[name], wanted.get(name, 0), delta=0.5, msg=name)

    def crowd(self):
        """Somebody who walks on the mesh, or a round mostly off it is refused."""
        return Round().bot(0, 60, lambda s: (3 * s, 0, 99), player=9, soldier=9)

    def test_held_at_a_wall(self):
        """It jumps every two seconds, which is no way gone, and the game never called it stuck."""
        got = Round().bot(10, 50, lambda s: (50 + 0.1 * (s % 1), 1.2 * (s % 2 < 0.5), 50)).parsed()
        self.seconds(got, push_s=40, pinned_s=40, mesh_push_s=40)
        self.assertEqual((got["push_episodes"], got["push_over_60s"], got["push_longest_s"], got["flag_s"]), (1, 0, 40, 0))

    def test_who_only_stands(self):
        self.seconds(Round().bot(10, 50, FLOOR, keys=lambda i: 0).parsed(), wait_s=40)
        self.seconds(Round().bot(10, 50, FLOOR, keys=lambda i: i % 3 == 0).parsed(), wait_s=40)       # a tap of the keys now and then
        self.seconds(Round().bot(10, 50, FLOOR, seat=2).parsed())                                    # a passenger
        self.seconds(Round().bot(10, 50, lambda s: (50 + 1.5 * (s % 2 < 1), 0, 50), does="Fire").parsed(), fight_push_s=40)

    def test_who_walks(self):
        self.seconds(Round().bot(10, 50, lambda s: (20 + 3 * s, 0, 50)).parsed())
        self.seconds(self.crowd().bot(10, 50, lambda s: (50, 1.5 * s, 50)).parsed())  # up a ladder
        self.seconds(Round().bot(10, 19.6, FLOOR).parsed())                      # freed before the 10 s

    def test_the_fight_its_peace_and_both(self):
        """Three bots: held for 40 s, held for 20 s in a fight, walking for 60 s in one. Each rate is by its own pressed time."""
        got = Round().bot(10, 50, FLOOR).bot(10, 30, FLOOR, player=4, soldier=1004, does="Fire") \
            .bot(0, 60, lambda s: (3 * s, 0, 99), player=5, soldier=1005, does="Fire").parsed()
        for name, seconds in (("push_s", 40), ("try_s", 40), ("fight_push_s", 20), ("fight_try_s", 80), ("all_push_s", 60), ("all_try_s", 120)):
            self.assertAlmostEqual(got[name], seconds, delta=1.1, msg=name)
        for name in ("", "fight_", "all_"):
            self.assertAlmostEqual(got[f"{name}push_per_100min"], 6000 * got[f"{name}push_s"] / got[f"{name}try_s"])
        self.assertEqual(got["all_push_s"], got["push_s"] + got["fight_push_s"])
        self.assertEqual(got["mesh_try_s"], got["try_s"])  # the three places split the first line only
        self.assertIn("nobody walked", Round().bot(10, 50, FLOOR).parsed()["fight_push_per_100min"])

    def test_the_length_has_the_gaps_and_the_rate_time_has_not(self):
        """Keys let go in one sample of six, and a third of another push in a fight: all of it is length, only its own is under the rate."""
        gaps = Round().bot(10, 50, FLOOR, keys=lambda i: i % 6 != 3).parsed()
        self.seconds(gaps, push_s=40, pinned_s=40, mesh_push_s=40)
        self.assertAlmostEqual(gaps["try_s"], 40 * 5 / 6, delta=0.7)
        self.assertGreater(gaps["push_per_100min"], 6000)
        mixed = Round().bot(10, 36, FLOOR).bot(36.334, 50, FLOOR, does="Fire").parsed()
        self.seconds(mixed, push_s=40, pinned_s=40, mesh_push_s=40)
        self.assertAlmostEqual(mixed["fight_try_s"], 40 / 3, delta=1)

    def test_a_push_is_one_life_seen_without_a_hole(self):
        self.seconds(Round().bot(10, 18, FLOOR).bot(18 + 1 / 3, 26, FLOOR, soldier=1004).parsed())
        self.seconds(Round().bot(10, 18, FLOOR).bot(20, 28, FLOOR).parsed())

    def test_a_missing_record_is_no_let_go(self):
        """One or two samples without a record, on foot and aboard a Titan under way: nobody knows of a push there. Without keys they are in it."""
        ashore = lambda keys: Round().bot(10, 50, FLOOR, keys=keys).parsed()
        aboard = lambda keys: self.aboard(lambda s: (300 + 1.1 * (10 + s), 150, 5), keys=keys)
        for parsed, place in (ashore, "mesh"), (aboard, "deck"):
            for missing in (60,), (60, 61):
                gone = parsed(lambda i: None if i in missing else 1)
                hole = (len(missing) + 1) / 3
                self.assertAlmostEqual(gone["push_s"], 40 - hole, places=6)
                self.assertAlmostEqual(gone[f"{place}_push_s"], 40 - hole, places=6)
                self.assertLessEqual(gone["push_s"], gone["try_s"])
                self.assertEqual(gone["push_episodes"], 2)
                self.assertAlmostEqual(gone["push_longest_s"], 20, delta=0.5)
                let_go = parsed(lambda i: i not in missing)
                self.assertAlmostEqual(let_go["push_s"], 40, places=6)
                self.assertEqual(let_go["push_episodes"], 1)
            self.seconds(parsed(lambda i: None if i % 25 == 24 else 1))  # never 10 s on end: 8 s at most are known

    def test_to_and_fro_is_not_held(self):
        got = Round().bot(10, 50, lambda s: (50 + 1.5 * abs(s % 2 - 1), 0, 50)).parsed()
        self.seconds(got, push_s=40, pinned_s=0, mesh_push_s=40)

    def test_what_two_metres_do_not_see(self):
        self.seconds(Round().bot(10, 50, lambda s: (50 + 0.25 * s, 0, 50)).parsed(), slow_s=40)           # along a wall
        self.seconds(Round().bot(10, 50, lambda s: (50 + 4 * abs(s / 3 % 2 - 1), 0, 50)).parsed(), slow_s=40)  # from a wall and back to it

    def test_on_the_mesh_and_beside_it(self):
        got = Round().bot(10, 50, FLOOR).bot(10, 30, BESIDE, player=4, soldier=1004).parsed()
        self.seconds(got, push_s=60, pinned_s=60, mesh_push_s=40, off_push_s=20)
        self.assertAlmostEqual(got["mesh_push_per_100min"], 6000 * 40 / got["mesh_try_s"])
        self.seconds(Round().bot(10, 50, FLOOR).bot(10, 30, (50, 7, 50), player=4, soldier=1004).parsed(),
                     push_s=60, pinned_s=60, mesh_push_s=40, off_push_s=20)  # on a roof over it
        half = self.crowd().bot(10, 30, lambda s: (0.5 if s < 10 else -0.5, 0, 50)).parsed()
        self.seconds(half, push_s=20, pinned_s=20, mesh_push_s=10, off_push_s=10)

    def test_waiting_does_not_dilute(self):
        alone, among = Round().bot(10, 50, FLOOR), Round().bot(10, 50, FLOOR)
        for player in range(10, 20):
            among.bot(0, 100, FLOOR, player=player, soldier=player, keys=lambda i: 0)
        self.assertEqual(alone.parsed()["push_per_100min"], among.parsed()["push_per_100min"])
        self.assertIn("nobody walked", Round().bot(10, 50, FLOOR, keys=lambda i: 0).parsed()["push_per_100min"])

    def aboard(self, where, **how):
        return Round().bot(0, 1, FLOOR, player=9, soldier=9).titan(0, 300).titan(100, 410).bot(10, 50, where, **how).parsed()

    def test_a_titan_under_way(self):
        """1.1 m/s: who stands goes 44 m, and who stays where he was in the world has walked."""
        self.seconds(self.aboard(lambda s: (300 + 1.1 * (10 + s), 150, 5)), push_s=40, pinned_s=40, deck_push_s=40)
        self.seconds(self.aboard(lambda s: (300 + 1.1 * (10 + s), 150, 5), keys=lambda i: 0), wait_s=40)
        self.seconds(self.aboard((330, 150, 5)))

    def test_a_titan_before_its_first_place(self):
        """It goes at full speed from its first place on, at 30 s. What it did before nobody saw, in whatever order one asks."""
        got = Round().bot(0, 1, FLOOR, player=9, soldier=9).titan(30, 333).titan(100, 410) \
            .bot(10, 50, lambda s: (300 + 1.1 * (10 + s), 150, 5)).parsed()
        self.seconds(got, push_s=20, pinned_s=20, deck_push_s=20, deck_unmeasured_s=20)
        ship = parse.__globals__["Ship"]()
        for t, x in ((300, 0), (600, 11)):
            ship.add({"t": t, "e": "spawn", "x": x, "y": 0, "z": 0})
        self.assertEqual([ship.at(t) for t in (450, 150, 700, 450)], [(5.5, 0, 0, True), (0, 0, 0, False), (11, 0, 0, False), (5.5, 0, 0, True)])

    def test_a_titan_that_stands(self):
        for ship in (Round().titan(0, 300).titan(100, 300),                       # seen there before and after
                     Round().titan(0, 200).titan(1, 200, after=0.6).titan(5, 300)):  # below 60 % of its hull it can't move
            self.seconds(ship.bot(0, 1, FLOOR, player=9, soldier=9).bot(20, 60, (300, 150, 5)).parsed(), push_s=40, pinned_s=40, deck_push_s=40)

    def test_a_titan_whose_way_is_not_known(self):
        """It went 50 m in 100 s: half the time at full speed, but which half?"""
        got = Round().bot(0, 1, FLOOR, player=9, soldier=9).titan(0, 300).titan(100, 350).bot(10, 50, (310, 150, 5)).parsed()
        self.seconds(got, deck_unmeasured_s=40)
        self.assertEqual(got["deck_try_s"], 0)

    def test_the_flag(self):
        got = Round().bot(10, 50, lambda s: (20 + 3 * s, 0, 50), flag=True).bot(10, 30, FLOOR, player=4, soldier=1004, flag=True) \
            .bot(10, 40, FLOOR, player=5, soldier=1005, flag=True, keys=lambda i: 0).parsed()
        for name, seconds in (("flag_s", 90), ("flag_moving_s", 40), ("flag_push_s", 20), ("flag_wait_s", 30)):
            self.assertAlmostEqual(got[name], seconds, delta=1.1, msg=name)

    def test_episodes(self):
        """40 s, 3 m further another 40 s: one of 80. The next is 10 m away."""
        got = Round(200).bot(10, 90.4, lambda s: (50 + 3 * (s > 40), 0, 50)).bot(95, 115, (63, 0, 50)).parsed()
        self.assertEqual((got["push_episodes"], got["push_over_60s"]), (2, 1))
        self.assertAlmostEqual(got["push_longest_s"], 80, delta=0.5)

    def test_once_a_second(self):
        got = Round(every=30).bot(10, 50, FLOOR).parsed()
        self.assertEqual(got["push_s"], 40)
        self.assertIn("every 10 ticks", got["pinned_s"])

    def test_without_a_mesh_there_are_reasons(self):
        got = Round().bot(10, 50, FLOOR).parsed(mesh=False)
        self.assertEqual(got["push_s"], 40)
        for name in ("mesh_push_s", "off_try_s", "off_push_per_100min"):
            self.assertIn("no mesh", got[name])

    def test_what_is_refused(self):
        with self.assertRaisesRegex(ValueError, "isn't this round's"):
            Round().bot(10, 50, BESIDE).parsed()
        for begin in ({"filter": "team=1"}, {"categories": ["ai.navigation"]}):
            with self.assertRaisesRegex(ValueError, "is needed"):
                Round(**begin).parsed()
        self.seconds(Round().bot(10, 50, BESIDE, keys=lambda i: 0).parsed(), wait_s=40)  # spawned there and never got away
        with self.assertRaisesRegex(ValueError, "BF2142_GAME_DIR"):  # another game's round: no answer to keep
            Round().bot(10, 50, FLOOR).parsed(game=False)
        with self.assertRaisesRegex(ValueError, "once a second"):
            Round(every=60).parsed()

    def test_a_series_takes_it(self):
        kinds = scenario.simlab.metric_kinds({"parser": "foot_push"})
        self.assertTrue(set(METRICS) < set(kinds) and all(name.startswith("foot_") for name in METRICS))
        self.assertTrue(math.isfinite(Round().bot(10, 50, FLOOR).parsed()["s"]))


if __name__ == "__main__":
    unittest.main()
