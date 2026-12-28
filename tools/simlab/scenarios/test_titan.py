"""parsers/titan.py on made-up rounds. test_scenario.py judges whole series of them."""
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import scenario  # noqa: E402

titan = scenario.simlab.load_parser("titan")[2].__globals__
parse = titan["parse"]
FULL = 6_000_000
SILOS = {901: (358, 49), 903: (-115, 16)}


class Round:
    """Both Titans at their starts, two silos, nobody about; the rest is told."""

    def __init__(self, seconds=600, level="Suez_Canal", mode="gpm_ti"):
        self.seconds, self.begin = seconds, {"level": level, "mode": mode, "size": 48, "every": 30}
        self.events, self.left, self.at = [], {1: FULL, 2: FULL}, {1: (601, -242), 2: (-424, 3)}
        self.owner, self.fired, self.core, self.whole = dict.fromkeys(SILOS, 0), 0, {1: "closed", 2: "closed"}, {1: 4, 2: 4}
        self.won, self.removed = None, set()
        self.bot(40, 1, 0, 1, (574, 55, -316))  # somebody is always there

    def add(self, second, category, event, **values):
        self.events.append((round(second * 30), category, event, values))

    def silo(self, second, point, team):
        self.owner[point] = team
        self.add(second, "vehicle", "state", object=point, type="missile_silo_v2", team=team, x=SILOS[point][0], z=SILOS[point][1])

    def hit(self, second, team, to, at=None, part=None, projectile="msilo_missile", destroyed=False, cause="projectile"):
        self.at[team] = at or self.at[team]
        if part is None:
            before, self.left[team] = self.left[team], to * FULL
            self.fired += projectile == "msilo_missile"
        else:
            before = 1
        if part is None and to <= 0.61 < before / FULL:  # the force field goes a little before the 60 %
            self.hit(second + 1 / 30, team, 0, part={1: "as_titan_forcefield", 2: "eu_forcefield"}[team], projectile=None, destroyed=True, cause="parent_wrecked")
        self.add(second, "damage", "hit", type={1: "as", 2: "eu"}[team] + "_titan_playtest", team=team, part=part, before=before,
                 after=self.left[team] if part is None else 0, projectile=projectile, destroyed=destroyed, cause=cause,
                 x=self.at[team][0], y=152.4, z=self.at[team][1])

    def destroy(self, second, team, drained=2999, core="parent_wrecked"):
        """The hull's last hit points gone, its core with it or before it, then the wreck's drain: 1000 a tick, the 3000th not recorded."""
        self.hit(second, team, 0, part={1: "as_coree3", 2: "eu_coree3"}[team], projectile=None, destroyed=True, cause=core)
        self.hit(second, team, 0, destroyed=True)
        self.core[team], self.won = "destroyed", 3 - team  # as the log has it, whoever did it
        for tick in range(1, drained + 1):
            self.hit(second + tick / 30, team, -1000 * tick / FULL, projectile=None, cause="wreck")
        if drained == 2999:
            self.removed.add(team)

    def bot(self, player, team, start, stop, at, behaviour="MoveTo", route="found", throttle=1, seat=None, fall=0, kind="soldier"):
        for i, second in enumerate(range(start, stop)):
            self.add(second, "ai.navigation", "move", player=player, team=team, object=1000 + player, type=kind, seat=seat,
                     x=at[0], y=at[1] - fall * i, z=at[2], behaviour=behaviour, route=route, throttle=throttle, strafe=0, stuck=False)

    def write(self, directory, log=lambda text: text, category="damage"):
        lines = [(0, "telemetry", "begin", {"v": 1, "hz": 30, "categories": ["ai.navigation", "vehicle", category], **self.begin})]
        lines += [(1, "vehicle", "appeared", {"object": point, "type": "missile_silo_v2", "team": 0, "x": x, "z": z}) for point, (x, z) in SILOS.items()]
        lines += [(1, "telemetry", "control_point", {"point": point, "x": x, "z": z}) for point, (x, z) in SILOS.items()]
        lines += [(1, "telemetry", "start", {})] + sorted(((max(1, e[0]), *e[1:]) for e in self.events), key=lambda e: e[0])
        lines += [(self.seconds * 30 + 1, "telemetry", "end", {"reason": "time"})]
        with gzip.open(directory / "r.gz", "wt") as file:
            for n, (t, c, e, values) in enumerate(lines):
                file.write(json.dumps({"n": n, "t": t, "c": c, "e": e, **values, **({"lines": n} if e == "end" else {})}) + "\n")
        text = f"round over: team {self.won} won (victory type 3)\n" if self.won else ""
        for team, name in ((1, "PAC"), (2, "EU")):
            if team in self.removed:
                continue
            share = self.left[team] / FULL
            text += (f"  titan {name}: {self.left[team]:.0f} / {FULL} hit points ({100 * share:.1f} %, {'a wreck' if share <= 0 else 'shield up' if share > 0.6 else 'shield down'}), "
                     f"consoles {self.whole[team]} of 4, core {self.core[team]}, at {self.at[team][0]:.0f}/152/{self.at[team][1]:.0f}\n")
        for point, owner in self.owner.items():
            text += f"  silo {point}: {('neutral', 'PAC', 'EU')[owner]}, loaded, {self.fired if point == 901 else 0} missiles fired\n"
        with gzip.open(directory / "l.gz", "wt") as file:
            file.write(log(text))
        return directory / "l.gz", directory / "r.gz"

    def parsed(self, **how):
        with tempfile.TemporaryDirectory() as directory:
            out = parse(*self.write(Path(directory), **how))
        assert set(out) == set(titan["METRICS"])
        return out


def alive(play=True, moved=True, stranded=1, seconds=600, when=440):
    """An Enhanced round of ten minutes, or one that lost some of its signs."""
    made = Round(seconds)
    made.hit(300, 1, 0.9, at=(400, -200) if moved else None)
    made.hit(400, 2, 0.95, at=(-200, 20) if moved else None)
    if play:
        made.bot(8, 1, when, when + 10, (made.at[1][0], 163, made.at[1][1]), "TitanCrew")
    for player in range(stranded):
        made.bot(10 + player, 2, 0, 200, (-408, 50, -64), route="failed", throttle=0)
    return made


class Parser(unittest.TestCase):
    def reason(self, value, start):
        self.assertIsInstance(value, str)
        self.assertTrue(value.startswith(start), value)

    def test_silos_and_missiles(self):
        made = Round()
        made.silo(100, 901, 1)
        made.silo(200, 901, 0)
        made.silo(210, 901, 2)
        made.hit(150, 2, 0.98)
        made.hit(250, 1, 0.98)
        made.hit(251, 1, 0.97, projectile=None)
        out = made.parsed()
        self.assertEqual([out[name] for name in ("pac_silo_captures", "pac_first_silo_s", "eu_silo_captures", "eu_first_silo_s",
                                                 "pac_missile_hits", "eu_missile_hits", "missiles_fired")], [1, 100, 1, 210, 1, 1, 2])
        self.reason(Round().parsed()["eu_first_silo_s"], "never")

    def test_shields_up_say_nothing_of_boarding(self):
        out = Round().parsed()
        for name in ("shield_fell_s", "seen_aboard", "aboard_lives", "aboard_after_s", "arrivals", "pod_exits", "pod_exit_deaths", "consoles_broken", "console_damage", "core_exposed",
                     "core_destroyed"):
            self.reason(out[f"eu_{name}"], "not reached")
        self.reason(out["titan_play_shield_down_s"], "not reached")
        self.assertIs(out["eu_shield_fell"], False)

    def test_the_shield_falls_with_its_force_field(self):
        made = Round()
        made.hit(100, 1, 0.62)
        self.assertIs(made.parsed()["pac_shield_fell"], False)
        made.hit(200, 1, 0.605)  # the log still says "shield up": it goes by 60 %
        out = made.parsed()
        self.assertEqual((out["pac_shield_fell"], round(out["pac_shield_fell_s"]), out["eu_shield_fell"]), (True, 200, False))
        made.hit(300, 1, 0.5)
        made.events = [event for event in made.events if "forcefield" not in str(event[3].get("part"))]
        with self.assertRaisesRegex(ValueError, "force field never went"):
            made.parsed()

    def test_a_shield_that_fell_late_and_one_that_fell_early(self):
        for at, wanted in ((400, "not observed long enough"), (200, False)):
            made = Round()
            made.hit(at, 1, 0.5)
            out = made.parsed()
            if wanted:
                self.reason(out["eu_seen_aboard"], wanted)
                self.reason(out["eu_consoles_broken"], wanted)
            else:
                self.assertEqual((out["eu_seen_aboard"], out["eu_consoles_broken"], out["eu_core_exposed"]), (False, 0, False))
                self.reason(out["eu_aboard_lives"], "nobody was seen aboard")
                self.reason(out["eu_core_destroyed"], "not reached")
            self.reason(out["pac_seen_aboard"], "not reached")

    def test_the_own_titan_and_the_enemys(self):
        made = Round()
        made.hit(100, 1, 0.5)
        made.bot(3, 1, 120, 130, (620, 163, -240))        # home
        made.bot(4, 2, 150, 170, (620, 148, -240), "Fire")  # aboard the enemy's
        made.bot(5, 2, 150, 170, (620, 220, -240), fall=9)  # only falls past
        made.bot(6, 2, 150, 170, (620, 163, -240), seat=0)  # flies by
        made.bot(7, 2, 160, 161, (620, 169, -240), "TitanAttack")  # lands and is gone within a second
        for second, player in ((50, 7), (159, 7), (170, 8)):  # the first with the shield up
            made.add(second, "vehicle", "leave", player=player, team=2, type="eu_pod", why="pod_over")
        made.add(159.4, "damage", "death", player=7)
        made.add(180, "damage", "death", player=8)
        made.hit(300, 1, 0, part="as_titan_console_01", projectile="c4", destroyed=True)
        made.whole[1] = 3
        out = made.parsed()
        self.assertEqual((out["pac_own_deck_bots"], out["pac_own_deck_s"], out["pac_own_deck_starts"]), (1, 10, 1))
        self.assertEqual((out["eu_seen_aboard"], out["eu_aboard_lives"], round(out["eu_aboard_after_s"]), out["eu_consoles_broken"]), (True, 1, 50, 1))
        self.assertEqual((out["eu_arrivals"], out["eu_pod_exits"], out["eu_pod_exit_deaths"]), (2, 2, 1))
        self.assertEqual((out["eu_own_deck_bots"], out["deck_unknown_s"], out["eu_console_damage"]), (0, 0, 1))

    def test_between_two_titans_nothing_is_guessed(self):
        made = Round()
        made.hit(100, 1, 0.5, at=(0, 0))
        made.hit(101, 2, 0.9, at=(150, 0))
        made.bot(4, 2, 200, 220, (75, 163, 0))
        self.reason(made.parsed()["eu_seen_aboard"], "unknown")
        made.bot(5, 2, 200, 220, (75, 163, 0), "TitanAttack")  # the AI itself says where it is
        self.assertIs(made.parsed()["eu_seen_aboard"], True)
        far = Round()
        far.bot(29, 2, 85, 500, (-390, 117, 106), route="failed", throttle=0)  # as in Retail on seed 42
        out = far.parsed()
        self.assertEqual((out["eu_own_deck_s"], out["deck_unknown_s"]), (0, 415))
        self.reason(out["eu_seen_aboard"], "not reached")

    def test_stranded_idle_and_neither(self):
        made = Round()
        made.bot(3, 2, 1, 601, (-408, 50, -64), route="failed", throttle=0)
        made.bot(4, 2, 1, 101, (-300, 50, 0), throttle=0)
        made.bot(5, 2, 1, 60, (-300, 50, 0), throttle=0)
        made.bot(6, 2, 0, 600, (-300, 50, 0), route="failed")
        out = made.parsed()
        self.assertEqual((out["eu_stranded_bots"], out["eu_stranded_s"], out["eu_idle_s"], out["eu_stuck_s"], out["many_stranded"]),
                         (1, 600, 100, 0, False))
        self.assertIs(alive(stranded=5).parsed()["many_stranded"], True)

    def test_the_signs_of_the_enhanced_ai(self):
        self.assertEqual([alive().parsed()[name] for name in ("titan_play", "titan_play_s", "titans_moved")], [True, 10, True])
        gone = alive(play=False, moved=False).parsed()
        self.assertEqual([gone[name] for name in ("titan_play", "titan_play_s", "titans_moved")], [False, 0, False])
        self.reason(alive(play=False, seconds=590).parsed()["titan_play"], "the round is only")
        early = alive(play=False)
        early.hit(500, 1, 0.5)
        self.reason(early.parsed()["titan_play"], "a shield fell at 500 s")

    def test_a_label_alone_is_no_play(self):
        def also(*args, **how):
            made = alive(play=False)
            made.bot(8, 1, *args, **how)
            return made.parsed()["titan_play"]
        at = (400, 163, -200)
        self.assertIs(also(440, 460, at, "TitanPod", seat=0), False)   # rides, and never gets out
        self.assertIs(also(440, 460, at, "TitanCrew", seat=0), False)  # a label that stayed on
        self.assertIs(also(440, 441, at, "TitanCrew"), False)          # one sample
        self.assertIs(also(440, 460, at, "TitanSortie", seat=0, kind="as_ag"), True)
        self.assertIs(also(440, 460, at, "TitanSortie", seat=0, kind="as_apc_pods"), False)
        self.assertIs(also(440, 460, at, "TitanSortie", seat=0, kind="as_tank"), False)
        self.reason(also(440, 460, at, "TitanUnknown"), "unknown behaviours: TitanUnknown")
        late = alive(play=False, seconds=1200)
        late.hit(700, 1, 0.5)
        late.bot(8, 1, 800, 820, at, "TitanUnknown")  # after the stretch: no matter for it
        out = late.parsed()
        self.assertIs(out["titan_play"], False)
        self.reason(out["titan_play_shield_down_s"], "unknown behaviours: TitanUnknown")

    def test_both_titans_must_move_before_the_first_shield_falls(self):
        made = Round()
        made.hit(50, 1, 0.7, at=(540, -230))
        made.hit(100, 1, 0.5)
        made.hit(300, 2, 0.9, at=(-300, 0))
        self.reason(made.parsed()["titans_moved"], "a shield fell at 100 s")
        both = Round()
        both.hit(80, 2, 0.9, at=(-340, 0))
        both.hit(90, 1, 0.5, at=(530, -230))
        both.hit(91, 2, 0.8)
        self.assertIs(both.parsed()["titans_moved"], True)

    def test_a_lost_route_strands_and_a_flickering_one_does_not(self):
        for route, wanted in (("lost", True), ("failed", True), ("none", False)):
            made = alive(stranded=0)
            for player in range(5):
                made.bot(10 + player, 2, 1, 201, (-408, 50, -64), route=route, throttle=0)
            out = made.parsed()
            self.assertEqual((out["many_stranded"], out["eu_stranded_s"], out["eu_idle_s"]), (wanted, 1000 * wanted, 1000 * (not wanted)))
        made = Round()
        for second in range(1, 201):
            made.bot(3, 2, second, second + 1, (-408, 50, -64), route=("failed", "found")[second % 2], throttle=0)
        out = made.parsed()
        self.assertEqual([out[name] for name in ("eu_stranded_bots", "eu_stranded_s", "eu_idle_s")], [0, 0, 200])

    def test_aboard_counts_with_the_shield_down_only(self):
        made = Round()
        made.bot(4, 2, 50, 60, (601, 148, -242))
        self.assertEqual(made.parsed()["shield_up_aboard_s"], 10)
        made.hit(100, 1, 0.5)
        out = made.parsed()
        self.assertEqual((out["eu_seen_aboard"], out["eu_arrivals"], out["shield_up_aboard_s"]), (False, 0, 10))

    def test_a_stay_across_the_fall_counts_on_both_sides(self):
        made = Round()
        made.bot(4, 2, 195, 205, (601, 148, -242))
        made.hit(200, 1, 0.5)
        out = made.parsed()
        self.assertEqual((out["shield_up_aboard_s"], out["eu_seen_aboard"], out["eu_aboard_lives"]), (6, True, 1))  # it falls a tick after 200 s

    def test_a_corridors_force_field_is_not_the_shield(self):
        made = alive()
        made.hit(100, 1, 0, part="as_titan_corridor_forcefield", projectile=None, destroyed=True)
        out = made.parsed()
        self.assertEqual((out["pac_shield_fell"], out["titan_play"], out["titans_moved"]), (False, True, True))

    def test_a_titan_shot_down_and_gone(self):
        """As on bot seed 210, 2400 s: missiles end the hull, the core goes with it, 100 s later the log has one Titan."""
        for team, us, them in ((1, "eu", "pac"), (2, "pac", "eu")):
            made = Round(900)
            made.hit(100, team, 0.5)
            x, z = made.at[team]
            made.bot(4, 3 - team, 150, 170, (x + 19, 148, z), "Fire")
            made.hit(300, team, 0, part="titan_console_01", projectile="c4", destroyed=True)
            made.destroy(500, team)
            made.bot(5, 3 - team, 510, 530, (x + 19, 148, z), "TitanAttack")  # on the wreck, and where it was
            made.bot(6, team, 700, 720, (x + 19, 148, z), "TitanCrew")
            out = made.parsed()
            self.assertEqual([out[f"{us}_{name}"] for name in ("seen_aboard", "aboard_lives", "arrivals", "consoles_broken", "console_damage", "core_exposed")],
                             [True, 1, 1, 1, 1, False])
            self.reason(out[f"{us}_core_destroyed"], "not reached: the core stayed closed")
            self.assertEqual((out[f"{them}_hull"], out[f"{us}_hull"], out[f"{them}_shield_fell"], out[f"{them}_own_deck_s"]), (0, 100, True, 0))

    def test_a_core_blown_up_by_somebody(self):
        made = Round(900)
        made.hit(100, 1, 0.5)
        made.hit(450, 1, 0, part="as_coree3_doors", projectile=None, destroyed=True, cause="part_wrecked")
        made.destroy(500, 1, core="projectile")
        out = made.parsed()
        self.assertEqual((out["eu_core_exposed"], out["eu_core_destroyed"], out["pac_hull"]), (True, True, 0))

    def test_a_wreck_still_there_at_the_end(self):
        made = Round(520)
        made.hit(100, 1, 0.5)
        made.destroy(500, 1, drained=600)
        out = made.parsed()
        self.assertEqual((out["pac_hull"], out["eu_seen_aboard"], out["eu_core_exposed"]), (0, False, False))
        late = Round(900)
        late.hit(400, 1, 0.5)
        late.destroy(500, 1)  # 500 s to the end, but only 100 s with a Titan to board
        self.reason(late.parsed()["eu_seen_aboard"], "not observed long enough: the enemy's shield fell 100 s")

    def test_a_titan_missing_for_another_reason_is_refused(self):
        def made(**how):
            out = Round(900)
            out.hit(100, 1, 0.5)
            out.destroy(500, 1, **how)
            return out
        made().parsed()
        whole = Round(900)
        whole.hit(100, 1, 0.5)
        whole.removed.add(1)
        untouched = Round(900)
        untouched.removed.add(1)
        wreck = made(drained=2000)
        wreck.removed.add(1)
        both = made()
        both.removed.add(2)
        gap = made()
        gap.events = [event for event in gap.events if not 510 * 30 < event[0] < 511 * 30 or event[1] != "damage"]
        start = made()
        start.events = [event for event in start.events if event[0] > 101 * 30 or event[3].get("part") or event[1] != "damage"]
        for name, bad, how, wanted in (
                ("the log lost the line of a standing Titan", whole, {}, "wasn't destroyed"), ("of one never hit", untouched, {}, "wasn't destroyed"),
                ("of a wreck not yet drained", wreck, {}, "still a wreck"), ("of both", both, {}, "Titans and the silos"),
                ("hits missing from the drain", gap, {}, "a hit on team 1"), ("the first hit missing", start, {}, "a hit on team 1"),
                ("the log ends before the silos", made(), {"log": lambda text: text.split("  silo")[0]}, "Titans and the silos"),
                ("nobody won", made(), {"log": lambda text: text.replace("round over", "round")}, "doesn't say that team 2 won"),
                ("the wrong side won", made(), {"log": lambda text: text.replace("team 2 won", "team 1 won")}, "doesn't say that team 2 won"),
                ("the other Titan's line is the one that's gone", made(), {"log": lambda text: text.replace("titan EU", "titan PAC")}, "wasn't destroyed")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, wanted):
                bad.parsed(**how)

    def test_a_cut_file_is_refused(self):
        made = Round(900)
        made.hit(100, 1, 0.5)
        made.destroy(500, 1)
        with tempfile.TemporaryDirectory() as directory:
            for which in (0, 1):
                files = made.write(Path(directory))
                parse(*files)
                files[which].write_bytes(files[which].read_bytes()[:-40])
                with self.subTest(files[which].name), self.assertRaises((ValueError, EOFError)):
                    parse(*files)
                files = made.write(Path(directory))
                text = gzip.decompress(files[which].read_bytes()).splitlines(keepends=True)
                files[which].write_bytes(gzip.compress(b"".join(text[:-2])))  # a whole archive of a cut file
                with self.subTest(f"{files[which].name}, lines"), self.assertRaises(ValueError):
                    parse(*files)

    def test_what_is_refused(self):
        def short(text):
            return text.replace("hit points", "HIT", 1)
        for made, how, wanted in (
                (Round(level="Verdun"), {}, "not of Suez_Canal"), (Round(mode="gpm_cq"), {}, "not of Suez_Canal"),
                (alive(), {"log": short}, "both Titans"), (alive(), {"log": lambda text: text.replace("5400000", "5300000")}, "in the log"),
                (alive(), {"log": lambda text: text.replace("shield up", "shield down", 1)}, "shield down with"),
                (alive(), {"log": lambda text: text.replace("901: neutral", "901: EU").replace("2 missiles", "1 missiles")}, "more missiles"),
                (alive(), {"category": "spawn"}, "doesn't belong")):
            with self.subTest(wanted), self.assertRaisesRegex(ValueError, wanted):
                made.parsed(**how)
        lost = alive()
        lost.events = [event for event in lost.events if event[0] != 300 * 30]  # a hit that isn't in the recording
        with self.assertRaisesRegex(ValueError, "in the log"):
            lost.parsed()


if __name__ == "__main__":
    unittest.main()
