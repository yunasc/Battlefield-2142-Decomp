"""parsers/titan_embark.py on made-up rounds: what is a fall off one's own Titan, and what only looks like one."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import scenario  # noqa: E402
import test_titan  # noqa: E402  (its Round only)

embark = scenario.simlab.load_parser("titan_embark")[2].__globals__
DECK, EDGE = (30, 163, -140), (16, 163, -134)
ENDS = set(embark["ENDS"]) | {"unknown"}


class Round(test_titan.Round):
    """PAC's bot 3 walks from second 10 to 20; EU's empty transport stands 60 m off for the whole round."""

    def __init__(self, seconds=100, foe=True, crew=(), **how):
        super().__init__(seconds, **how)
        if foe:
            self.transport(0, seconds, crew=crew)

    def transport(self, start, stop, crew=(), at=(80, 160, -100), kind="eu_at_spawn", wreck=False):
        for second in range(start, stop):
            self.add(second, "vehicle", "state", object=500, type=kind, team=0, x=at[0], y=at[1], z=at[2], crew=list(crew), wreck=wreck)

    def walk(self, start=10, stop=20, player=3, team=1, at=DECK, does="TitanEmbark"):
        self.bot(player, team, start, stop, at, does)

    def drop(self, start, player=3, does="TitanEmbark"):
        """Off the edge: a second of it still at the deck's height, then below."""
        self.bot(player, 1, start, start + 4, (16, 157, -132), does, fall=19)

    def enter(self, second, kind, player=3):
        self.add(second, "vehicle", "enter", player=player, team=1, object=600, type=kind, seat=0)

    def leave(self, second, kind, why="exit", player=3):
        self.add(second, "vehicle", "leave", player=player, team=1, object=600, type=kind, seat=0, why=why)

    def die(self, second, player=3, **at):
        self.add(second, "damage", "death", player=player, object=1000 + player, team=1, attacker=None, **at)

    def parsed(self, log=lambda text: text, **how):
        def ended(text):
            return log(text + "SIMLAB-END " + json.dumps({"ticks": self.seconds * 30, "round_ended": bool(self.won)}) + "\n")
        with tempfile.TemporaryDirectory() as directory:
            out = embark["parse"](*self.write(Path(directory), log=ended, **how))
        assert set(out) == set(embark["METRICS"])
        return {name.replace("pac_embark_", ""): value for name, value in out.items()}


class Embark(unittest.TestCase):
    def ends(self, made, **expected):
        """PAC's walks end as told and in no other way."""
        got = made.parsed()
        if expected:
            self.assertEqual({end: got[end] for end in ENDS if got[end]}, expected)
        self.assertEqual(got["walks"], sum(expected.values()))
        return got

    def reason(self, value, words):
        self.assertIsInstance(value, str)
        self.assertRegex(value, words)

    def test_a_fall(self):
        for name, finish in (("chute", lambda made: made.enter(23.5, "parachute")), ("death", lambda made: made.die(23.5, y=60))):
            with self.subTest(name):
                made = Round()
                made.walk()
                made.drop(20)
                finish(made)
                got = self.ends(made, fell=1)
                self.assertEqual((got["defect"], got["lured_walks"], got["lured_fell"], got["s"]), (True, 1, 1, 11))
        made = Round()  # so fast that no sample shows it: the death's own height does
        made.walk()
        made.die(19.9, y=120)
        self.ends(made, fell=1)

    def test_aboard(self):
        made = Round()
        made.walk()
        made.enter(19.5, "as_at_spawn")
        got = self.ends(made, boarded=1)
        self.assertIs(got["defect"], False)
        made = Round()  # the enemy's is no transport of its own
        made.walk()
        made.enter(19.5, "eu_at_spawn")
        self.ends(made, other=1)
        made = Round()  # a step from its spawn: too short to have stood, but the enter tells
        made.walk(10, 12)
        made.enter(11.5, "as_at_spawn")
        self.ends(made, boarded=1)

    # ---- out of a vehicle ----

    def test_out_of_an_aircraft_in_the_air(self):
        made = Round()
        made.walk(10, 15)
        made.enter(14.5, "as_ag")
        made.leave(40.2, "as_ag")
        made.bot(3, 1, 41, 46, (100, 170, -100), "TitanEmbark", fall=15)  # the word stayed on; two samples at the deck's height
        made.enter(45.5, "parachute")
        got = self.ends(made, other=1)
        self.assertIs(got["defect"], False)
        self.assertEqual(got["s"], 5)
        made = Round()  # shot down there
        made.leave(40.2, "as_ag")
        made.walk(41, 42)
        made.die(41.5, y=161)
        self.ends(made)

    def test_the_word_of_the_air_is_no_walk(self):
        made = Round()  # lands on the deck and does something else there, then falls
        made.leave(40.2, "as_ag")
        made.bot(3, 1, 41, 43, (30, 181, -140), "TitanEmbark", fall=9)
        made.walk(43, 50, does="TitanDefend")
        made.drop(50, does="TitanDefend")
        self.ends(made)

    def test_out_of_a_parked_aircraft_and_then_over_the_edge(self):
        made = Round()
        made.leave(9.5, "as_ag")
        made.walk()
        made.drop(20)
        self.ends(made, fell=1)

    def test_a_second_walk_of_one_life(self):
        made = Round()
        made.walk()
        made.enter(19.5, "as_at_spawn")
        made.leave(30.5, "as_at_spawn")
        made.walk(31, 40)
        made.drop(40)
        got = self.ends(made, boarded=1, fell=1)
        self.assertEqual(got["lives"], 1)

    # ---- another behaviour ----

    def test_another_behaviour_before_the_edge(self):
        for does in ("Change", "Fire", "Idle", "TitanCrew"):
            with self.subTest(does):
                made = Round()
                made.walk()
                made.walk(20, 23, at=EDGE, does=does)
                made.drop(23, does=does)
                self.ends(made, fell=1)

    def test_a_late_fall_is_neither_the_defect_nor_its_absence(self):
        made = Round()
        made.walk()
        made.walk(20, 40, at=EDGE, does="TitanCrew")
        made.drop(40, does="TitanCrew")
        got = self.ends(made, fell_later=1)
        self.reason(got["defect"], "unknown: 1 falls")
        made.walk(10, 20, player=4)  # nor does another's good end make it one
        made.enter(19.5, "as_at_spawn", player=4)
        self.reason(self.ends(made, fell_later=1, boarded=1)["defect"], "unknown: 1 falls")

    def test_a_fall_with_nothing_near_is_no_absence(self):
        made = Round(foe=False)
        made.transport(0, 100, at=(300, 160, -100))
        made.walk()
        made.drop(20)
        self.reason(self.ends(made, fell=1)["defect"], "unknown: 1 falls")

    def test_a_parachute_and_no_fall_seen(self):
        made = Round()
        made.walk()
        made.enter(19.8, "parachute")
        self.reason(self.ends(made, chute=1)["defect"], "unknown: 1 falls")

    def test_leaving_on_purpose(self):
        made = Round()
        made.walk()
        made.walk(20, 23, at=EDGE, does="TitanLeave")
        made.drop(23, does="TitanLeave")
        self.assertIs(self.ends(made, left=1)["defect"], False)

    def test_a_death_on_the_deck(self):
        made = Round()
        made.walk()
        made.die(19.5, y=163)
        self.ends(made, died=1)

    # ---- the round's bounds ----

    def test_the_decision_ends_it(self):
        def made(decided):
            made = Round(300)
            made.walk()
            made.drop(20)
            made.enter(23.5, "parachute")
            made.destroy(decided, 2)
            return made
        self.ends(made(23), fell=1)     # just before
        self.ends(made(20.5), unfinished=1)  # on the deck's height still: what came after isn't the round's
        self.ends(made(9))              # all of it after
        got = made(9).parsed()
        self.reason(got["defect"], "not reached: nobody")

    def test_the_end_of_the_recording(self):
        made = Round(20)
        made.walk(10, 21)
        got = self.ends(made, unfinished=1)
        self.reason(got["defect"], "not observed long enough")

    def test_a_decision_only_one_of_them_knows(self):
        made = Round(300)
        made.walk()
        with self.assertRaisesRegex(ValueError, "the log has team 1 winning, the recording nobody"):
            made.parsed(log=lambda text: "round over: team 1 won (victory type 3)\n" + text.replace("false", "true"))
        made.destroy(100, 2)
        with self.assertRaisesRegex(ValueError, "the log has nobody winning, the recording team 1"):
            made.parsed(log=lambda text: text.replace("round over", "").replace("true", "false"))

    def pending(self, ago=16, seconds=100, drained=None):
        """EU's Titan destroyed `ago` seconds before the end, and nobody declared the winner yet."""
        made = Round(seconds)
        made.walk()
        made.drop(20)
        made.enter(23.5, "parachute")
        ticks = round(ago * 30)
        made.destroy(seconds - ago, 2, drained=ticks if drained is None else drained)
        made.won = None
        return made

    def test_destroyed_and_not_yet_won(self):
        for ago in (1, 16, 24.9):
            with self.subTest(ago):
                self.ends(self.pending(ago), fell=1)
        # Destroyed at 15 s, the whole delay before the end; the fall after it isn't the play's, won or not.
        self.ends(self.pending(25, seconds=40), unfinished=1)

    def test_not_yet_won_needs_all_of_it(self):
        def refused(words, made, log=lambda text: text):
            with self.subTest(words), self.assertRaisesRegex(ValueError, words):
                made.parsed(log=log)
        refused("nobody winning, the recording team 1, its enemy destroyed 781 ticks", self.pending(26))
        made = self.pending()
        refused("0 wins and round_ended True", made, lambda text: text.replace("false", "true"))
        refused("0 SIMLAB-END", made, lambda text: text.replace("SIMLAB-END", "SIMLAB-"))
        refused("2 SIMLAB-END", made, lambda text: text + text[text.index("SIMLAB-END"):])
        refused("of 2999 ticks, the recording of 3000", made, lambda text: text.replace("3000,", "2999,"))
        refused("no wreck of it", made, lambda text: text.replace("a wreck", "shield down"))
        refused("the log has -470000", made, lambda text: text.replace("-480000", "-470000"))
        refused("team 1 winning, the recording team 1, its enemy destroyed 481 ticks", made,
                lambda text: "round over: team 1 won (victory type 3)\n" + text.replace("false", "true"))
        made = self.pending()
        for _, category, event, values in made.events:
            if event == "hit" and values["part"] is None:
                values["destroyed"] = False
        refused("isn't destroyed", made)

    def test_the_wrong_winner(self):
        made = Round(300)
        made.walk()
        made.destroy(100, 2)
        with self.assertRaisesRegex(ValueError, "team 2 winning, the recording team 1"):
            made.parsed(log=lambda text: text.replace("team 1 won", "team 2 won"))

    # ---- missing data ----

    def test_a_hole_hides_the_end(self):
        def story(name):
            made = Round()
            made.walk()
            if name == "before the fall":
                made.drop(22)
            elif name == "before an enter":
                made.enter(25, "as_at_spawn")
            elif name == "before a parachute":
                made.enter(25, "parachute")
            elif name == "before a death":
                made.die(25, y=60)
            elif name == "a leave without its enter":
                made.leave(19.5, "as_ag")
            elif name == "a seat without its enter":
                made.bot(3, 1, 20, 25, DECK, "TitanFly", seat=0)
            elif name == "a death without its place":
                made.die(19.5)
            return made
        for name in ("before the fall", "before an enter", "before a parachute", "before a death", "a leave without its enter",
                     "a seat without its enter", "a death without its place", "to the end"):
            with self.subTest(name):
                got = story(name).parsed()
                self.assertEqual((got["walks"], got["unknown"]), (1 + (name == "before the fall"), 1 + (name == "before the fall")))
                for metric in ("fell", "boarded", "died", "lured_fell", "defect"):
                    self.reason(got[metric], "^unknown: how")

    def test_a_proven_fall_stands_beside_a_hole(self):
        made = Round()
        made.walk()
        made.drop(20)
        made.enter(23.5, "parachute")
        made.walk(10, 20, player=4)
        got = made.parsed()
        self.assertIs(got["defect"], True)
        self.reason(got["fell"], "^unknown: how 1 walks")

    def test_nobody_walked(self):
        got = Round().parsed()
        self.assertEqual((got["walks"], got["lives"], got["s"]), (0, 0, 0))
        for metric in ("fell", "boarded", "lured_s", "defect"):
            self.reason(got[metric], "^not reached: nobody walked")

    def test_the_other_recordings(self):
        for how, words in (({"level": "Camp_Gibraltar"}, "not of Suez_Canal"), ({"mode": "gpm_cq"}, "not of Suez_Canal")):
            with self.assertRaisesRegex(ValueError, words):
                Round(**how).parsed()
        for name, value in (("every", 60), ("filter", "team=2")):
            made = Round()
            made.begin[name] = value
            with self.subTest(name), self.assertRaisesRegex(ValueError, "are needed"):
                made.parsed()
        with self.assertRaisesRegex(ValueError, "are needed"):
            Round().parsed(category="spawn")

    # ---- the enemy's empty transport ----

    def walked(self, *transports, **how):
        made = Round(foe=False)
        made.walk()
        made.enter(19.5, "as_at_spawn")
        for one in transports:
            made.transport(0, 100, **{**how, **one})
        return made.parsed()

    def test_what_lures(self):
        for name, how in (("never entered", {}), ("left by all", {"crew": (None, None)})):
            with self.subTest(name):
                got = self.walked(how)
                self.assertEqual((got["lured_s"], got["lured_walks"], got["defect"]), (10, 1, False))
        for name, how in (("bot 0 in it", {"crew": (0, None)}), ("a wreck", {"wreck": True}), ("far", {"at": (300, 160, -100)}),
                          ("on the ground", {"at": (80, 60, -100)})):
            with self.subTest(name):
                got = self.walked(how)
                self.assertEqual((got["lured_s"], got["lured_walks"], got["fell"]), (0, 0, 0))
                self.reason(got["defect"], "^not reached: the enemy's empty transport")

    def test_transports_not_recorded(self):
        got = self.walked()
        self.assertEqual(got["fell"], 0)
        for metric in ("lured_s", "lured_walks", "lured_fell", "defect"):
            self.reason(got[metric], "^unknown: the recording has no transport")
        self.reason(self.walked({"kind": "as_at_spawn"})["defect"], "^unknown: the recording has no transport")  # its own tells nothing
        made = Round(foe=False)
        made.transport(0, 12)  # and then no more, though it neither went nor was wrecked
        made.walk()
        made.enter(19.5, "as_at_spawn")
        self.reason(made.parsed()["defect"], "^unknown: samples of the enemy's transports")


if __name__ == "__main__":
    unittest.main()
