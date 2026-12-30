"""simlab.py without the game: fake_bf2142.py runs in its place.

    python3 -m unittest discover -s tools/simlab -p 'test_*.py'
"""
import contextlib
import copy
import fcntl
import gzip
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import simlab  # noqa: E402
import telemetry  # noqa: E402

PLENTY = 1 << 50
# The command line in a process of its own, whatever the disk has left.
CLI = f"import sys; sys.path.insert(0, {str(HERE)!r}); import simlab; simlab.disk_free = lambda root: {PLENTY}; sys.exit(simlab.main())"


def wait_for(condition, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := condition():
            return found
        time.sleep(0.05)
    raise AssertionError("waited in vain")


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name).resolve()
        self.root, self.game = self.top / "lab", self.top / "game"
        for path, text in {
            "game/voip.con": "x", "game/mods/bf2142/Init.con": "x", "game/mods/other/Init.con": "x", "game/mods/base/a.con": "x",
            "game/mods/test/Init.con": "x", "game/mods/test/python/game.py": "x",
            "game/mods/test/ServerArchives.con": "fileManager.mountArchive mods/base/Objects.zip Objects\n",
            "symbols/BF2142.exe.console.csv": "x", "symbols/RendDX9_ori.dll.console.csv": "x", "profile/video.con": "x",
        }.items():
            (self.top / path).parent.mkdir(parents=True, exist_ok=True)
            (self.top / path).write_text(text)
        fake = (HERE / "fake_bf2142.py").read_text()
        for name, text in (("old", fake), ("new", fake.replace("ARM = 0", "ARM = 1"))):
            (self.top / name).write_text(f"#!{sys.executable}\n{text}")
            (self.top / name).chmod(0o755)
        environment = mock.patch.dict(os.environ, XDG_CONFIG_HOME=str(self.top / "config"))  # not this machine's own settings
        environment.start()
        self.addCleanup(environment.stop)
        for name, value in (("disk_free", lambda root: PLENTY), ("POLL", 0.02)):
            patch = mock.patch.object(simlab, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.description = {
            "series": "s1", "hypothesis": "none", "primary_metric": "eu_tickets",
            "arms": {"old": {"binary": str(self.top / "old"), "symbols": str(self.top / "symbols")},
                     "new": {"binary": str(self.top / "new"), "symbols": str(self.top / "symbols")}},
            "scenario": {"mod": "mods/test", "level": "Camp_Gibraltar", "mode": "gpm_sp", "size": 32, "bots": 47, "skill": 0.85,
                         "play": 2, "seconds": 2},
            "bot_seeds": "42-43", "world_seeds": [1973272912], "game": str(self.game), "profile": str(self.top / "profile"),
            "timeout": 60}

    def spec(self, fakes=(), **changes):
        spec = copy.deepcopy(self.description)
        spec["scenario"].update(changes.pop("scenario", {}))
        spec["scenario"]["console"] = [f"fake {fake}" for fake in fakes]
        spec.update(changes)
        path = self.top / "spec.json"
        path.write_text(json.dumps(spec))
        return str(path)

    def simlab(self, *arguments, code=0):
        out, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errors):
            got = simlab.main(["--root", str(self.root), *map(str, arguments)])
        text = out.getvalue() + errors.getvalue()
        self.assertEqual(got, code, text)
        return text

    def process(self, *arguments):
        """The same in a process of its own, which the tests may kill."""
        process = subprocess.Popen([sys.executable, "-c", CLI, "--root", str(self.root), *map(str, arguments)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def end():
            if process.poll() is None:
                process.kill()
            process.wait()
        self.addCleanup(end)
        return process

    @contextlib.contextmanager
    def lab(self):
        lab = simlab.Lab(self.root)
        try:
            yield lab
        finally:
            lab.close()

    def query(self, text, *values):
        with self.lab() as lab:
            return [tuple(row) for row in lab.rows(text, *values)]

    def states(self):
        return sorted(state for state, in self.query("SELECT state FROM run"))

    def attempts(self):
        return self.query("SELECT COUNT(*) FROM attempt")[0][0]

    def game_process(self):
        """The number of the one stand-in game now running."""
        def find():
            for lock in self.root.glob("attempts/*/lock"):
                with contextlib.suppress(OSError):
                    if text := lock.read_text():
                        return int(text)
        return wait_for(find)

    def gone(self, pid):
        def check():
            state = self.process_state(pid)
            return not state or state.startswith("Z")
        return check

    def process_state(self, pid):
        return subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


class Description(Case):
    def refused(self, words, **changes):
        self.assertIn(words, self.simlab("submit", self.spec(**changes), "--yes", code=2))

    def test_wrong_descriptions(self):
        self.refused("unknown field", scenario={"botz": 3})
        self.refused("must be int", scenario={"bots": True})
        self.refused("mods/<name>", scenario={"mod": "mods/../x"})
        self.refused("can't be set", scenario={"env": {"DYLD_INSERT_LIBRARIES": "x"}})
        self.refused("can't be set", scenario={"env": {"BF2142_WORLD_SEED": "5"}})
        self.refused("not one of", primary_metric="eu_arrived")  # the common parser hasn't got it
        self.refused("same build", arms={"a": self.description["arms"]["old"], "b": self.description["arms"]["old"]})
        self.refused("not from 1", bot_seeds="0-5")
        self.refused("not from 1", world_seeds=[2**31 - 1])
        self.assertEqual(self.states(), [])

    def test_cerbere_seeds_with_shifts(self):
        # The series meant as 90 rounds: the tests' own seeds plus shifts, which meet.
        shifts = [*range(1, 7), *range(8, 12), *range(100, 120)]
        seeds = [base + shift for base in (0, 7, 1234) for shift in shifts]
        self.assertEqual((len(seeds), len(set(seeds))), (90, 73))
        self.refused("more than once", bot_seeds=seeds)
        self.simlab("submit", self.spec(bot_seeds=sorted(set(seeds))), "--yes")
        self.assertEqual(self.query("SELECT COUNT(DISTINCT pair) FROM series_run"), [(73,)])

    def test_only_yes_queues(self):
        self.assertIn("4 new", self.simlab("submit", self.spec()))
        self.assertEqual(self.states(), [])

    def test_a_name_keeps_its_description(self):
        self.simlab("submit", self.spec(), "--yes")
        self.assertIn("another description", self.simlab("submit", self.spec(primary_metric="pac_tickets"), "--yes", code=2))
        self.assertIn("another description", self.simlab("submit", self.spec(bot_seeds="42-44"), "--yes", code=2))
        (self.game / "voip.con").write_text("y")
        self.assertIn("changed since", self.simlab("submit", self.spec(), "--yes", code=2))

    def test_every_condition_is_in_the_key(self):
        def keys(**changes):
            with self.lab() as lab:
                return {key for _, _, _, key, _ in simlab.plan(lab, simlab.load_spec(self.spec(**changes)))}
        seen = keys()
        self.assertEqual(seen, keys(series="another", hypothesis="another", timeout=5))
        (self.game / "mods/other/Init.con").write_text("another mod")
        self.assertEqual(seen, keys())

        def fresh(**changes):
            got = keys(**changes)
            self.assertFalse(got & seen)
            seen.update(got)
        for name, value in {"level": "Suez", "mode": "gpm_cq", "size": 64, "bots": 46, "skill": 0.5, "play": 1, "enhanced": True,
                            "enhanced_settings": {"botRecovery": 1}, "unlock_all": True, "env": {"GIB_JOIN": "1"}, "seconds": 3}.items():
            with self.subTest(name):
                fresh(scenario={name: value})
        fresh(bot_seeds="52-53")
        fresh(world_seeds=[5])
        fresh(fakes=["sleep 0"])
        for path in ("game/voip.con", "game/mods/test/python/game.py", "game/mods/bf2142/Init.con", "game/mods/base/a.con",
                     "symbols/BF2142.exe.console.csv", "profile/video.con"):
            with self.subTest(path):
                (self.top / path).write_text("another")
                fresh()
        for name in ("old", "new"):
            with open(self.top / name, "a") as file:
                file.write("#")
        fresh()

    def switched(self, *off, arm="new", **changes):
        arms = copy.deepcopy(self.description["arms"])
        arms[arm]["disable"] = list(off)
        return self.spec(arms=arms, **changes)

    def test_switches_are_an_arm_s(self):
        def plan(path):
            with self.lab() as lab:
                return {(pair, arm): (key, conditions) for pair, arm, conditions, key, _ in simlab.plan(lab, simlab.load_spec(path))}
        without = plan(self.spec())
        self.assertNotIn("disable", without["1973272912:42", "new"][1]["scenario"])
        self.assertNotIn("--lab-disable", simlab.arguments("x", without["1973272912:42", "new"][1], {"game": "y"}))
        both = plan(self.switched("nearest_flag_goal", "synthetic_areas"))
        self.assertEqual(both, plan(self.switched("synthetic_areas", "nearest_flag_goal")))
        self.assertIn("--lab-disable synthetic_areas,nearest_flag_goal",
                      " ".join(simlab.arguments("x", both["1973272912:42", "new"][1], {"game": "y"})))
        keys = {plan(self.switched(*off))["1973272912:42", "new"][0] for off in (["synthetic_areas"], ["nearest_flag_goal"])}
        self.assertEqual(len(keys | {both["1973272912:42", "new"][0], without["1973272912:42", "new"][0]}), 4)
        for pair, arm in without:  # the other arm's kept rounds are used again
            self.assertEqual(without[pair, arm] == both[pair, arm], arm == "old")
        for wrong in (["areas"], [], [1], ["synthetic_areas,nearest_flag_goal"]):
            self.assertIn("arms.new.disable", self.simlab("submit", self.switched(*wrong), code=2))

    def test_one_build_with_and_without(self):
        arms = {"on": self.description["arms"]["old"], "off": {**self.description["arms"]["old"], "disable": ["synthetic_areas"]}}
        order = {"telemetry": {"categories": ["vehicle"]}}
        self.simlab("submit", self.spec(arms=arms, scenario=order), "--yes")
        self.simlab("submit", self.spec(arms=arms, scenario=order), "--yes")  # the same description, said again
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)
        self.assertIn("off without synthetic_areas: 2 done", self.simlab("compare", "s1"))

    def test_a_build_that_ignores_a_switch(self):
        order = {"telemetry": {"categories": ["vehicle"]}}
        for index, (fake, why) in enumerate({"ignores-disable": "disabled was None, not synthetic_areas",
                                             "telemetry-not-disabled": "telemetry: disabled was None"}.items()):
            self.simlab("submit", self.switched("synthetic_areas", fakes=[fake], series=f"d{index}", bot_seeds="42", scenario=order), "--yes")
            self.simlab("run")
            rows = dict(self.query("""SELECT s.arm, r.state || ' ' || COALESCE(a.error, '') FROM series_run s
                JOIN run r ON r.key = s.run_key JOIN attempt a ON a.run_key = r.key WHERE s.series = ?""", f"d{index}"))
            self.assertEqual(rows["old"], "done ")
            self.assertIn(f"failed {why}", rows["new"])

    def test_a_link_in_a_circle(self):
        (self.game / "mods/test/again").symlink_to(self.game / "mods/test")
        self.assertIn("leads back", self.simlab("submit", self.spec(), code=2))

    def test_libraries(self):
        """As dyld finds them, by the run paths of the program and of the library that loads another."""
        files = {name: self.top / name for name in ("program", "lib/a.dylib", "lib/b.dylib", "more/c.dylib")}
        for path in files.values():
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"\xcf\xfa\xed\xfe" + path.name.encode())

        def names(listing):
            def otool(arguments, **_):
                commands = listing.get(Path(arguments[-1]).name, [])
                text = "".join(f"Load command 1\n          cmd {command}\n      cmdsize 56\n"
                               f"         {'path' if command == 'LC_RPATH' else 'name'} {value} (offset 24)\n" for command, value in commands)
                return subprocess.CompletedProcess(arguments, 0, text, "")
            with self.lab() as lab, mock.patch.object(simlab.subprocess, "run", otool):
                return {Path(path).name for path in lab.libraries(files["program"])}
        listing = {
            "program": [("LC_LOAD_DYLIB", "/usr/lib/libSystem.B.dylib"), ("LC_LOAD_DYLIB", "@rpath/a.dylib"), ("LC_RPATH", str(self.top / "lib"))],
            "a.dylib": [("LC_ID_DYLIB", "@rpath/a.dylib"), ("LC_LOAD_DYLIB", "@loader_path/b.dylib"), ("LC_LOAD_WEAK_DYLIB", "@rpath/c.dylib"),
                        ("LC_RPATH", "@loader_path/../more")]}
        self.assertEqual(names(listing), {"a.dylib", "b.dylib", "c.dylib"})
        # Kept by the path that is opened, so a link led elsewhere (brew upgrade) shows.
        link = self.top / "linked.dylib"
        link.symlink_to(files["lib/b.dylib"])
        self.assertEqual(names({"program": [("LC_LOAD_DYLIB", str(link))]}), {"linked.dylib"})
        with self.lab() as lab:
            before = lab.shas([link])
            link.unlink()
            link.symlink_to(files["more/c.dylib"])
            self.assertNotEqual(lab.shas([link]), before)
        for command in (("LC_LOAD_DYLIB", "@rpath/nowhere.dylib"), ("LC_LOAD_DYLIB", "@executable_path/a.dylib"),
                        ("LC_LOAD_DYLIB", "/nowhere/a.dylib")):
            with self.subTest(command), self.assertRaises(simlab.Error):
                names({"program": [command]})


class Rounds(Case):
    def test_a_series_to_its_report(self):
        self.simlab("submit", self.spec(["stderr"]), "--yes")
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)
        report = self.simlab("compare", "s1")
        self.assertIn("pairs ordered 2, whole 2, different seeds applied 2", report)
        self.assertIn("PRIMARY eu_tickets: mean 100.00 -> 110.00, median 100.00 -> 110.00, difference +10.00 [+10.00, +10.00]", report)
        self.assertIn("auxiliary objects_out: mean 2.00", report)
        self.assertIn("run again and the same: 0 of 4", report)
        self.assertNotIn("WARNING", report)
        name, = self.query("SELECT log_path FROM attempt LIMIT 1")[0]
        with gzip.open(self.root / name, "rt") as log:
            self.assertIn("STDERR a complaint", log.read())
        self.assertEqual(list((self.root / "attempts").iterdir()), [])
        # Both arms of a pair next to each other, the arms taking turns.
        self.assertEqual([arm for arm, in self.query("SELECT arm FROM series_run ORDER BY position")], ["old", "new", "new", "old"])

    def test_finished_rounds_are_kept(self):
        self.simlab("submit", self.spec(), "--yes")
        self.simlab("run")
        self.assertIn("4 done", self.simlab("submit", self.spec(), "--yes"))
        self.assertIn("4 done, 2 new", self.simlab("submit", self.spec(series="s2", bot_seeds="42-44"), "--yes"))
        self.simlab("run")
        self.assertEqual(self.attempts(), 6)

    def test_what_never_counts(self):
        for index, (fake, why) in enumerate({
            "exit 3": "exit code 3", "cut": "cut", "no-start": "0 SIMLAB-START", "twice": "2 SIMLAB-END", "short": "stopped after 59",
            "left-short": "the round hadn't ended", "left-late": "the round hadn't ended",
            "requested-short": "30 ticks of 30, not 60", "backwards": "before SIMLAB-START",
            "no-tickets": "the tickets are None", "nan": "sim_ms is nan", "odd-reason": "unknown reason", "wrong-seed": "ai_seed was", "fewer-bots": "bots was 46"}.items()):
            with self.subTest(fake):
                name = f"bad{index}"
                self.simlab("submit", self.spec([fake], series=name, bot_seeds="42"), "--yes")
                self.simlab("run")
                rows = self.query("""SELECT r.state, a.outcome, a.error, a.log_path FROM series_run s JOIN run r ON r.key = s.run_key
                    JOIN attempt a ON a.run_key = r.key WHERE s.series = ?""", name)
                self.assertEqual(len(rows), 2)  # each once: a failure isn't repeated by itself
                for state, outcome, error, log in rows:
                    self.assertEqual((state, outcome), ("failed", "failed"))
                    self.assertIn(why, error)
                    self.assertTrue((self.root / log).is_file())
                self.assertIn(why, self.simlab("status", name))
                self.assertIn("nothing to compare", self.simlab("compare", name))

    def test_a_round_that_ended(self):
        # Early for the next map, or early with its ticks going on to the last: both whole.
        for fake in ("ended-short", "ended-early"):
            with self.subTest(fake):
                self.simlab("submit", self.spec([fake], series=fake, bot_seeds="42"), "--yes")
                self.simlab("run")
                self.assertEqual(self.query("""SELECT DISTINCT r.state FROM series_run s JOIN run r ON r.key = s.run_key
                    WHERE s.series = ?""", fake), [("done",)])

    def test_failures_repeat_only_when_asked(self):
        spec = self.spec(["exit 3@42"])
        self.simlab("submit", spec, "--yes")
        self.simlab("run")
        self.assertEqual(self.states(), ["done", "done", "failed", "failed"])
        report = self.simlab("compare", "s1")
        self.assertIn("left out: 1973272912:42 old: failed: exit code 3", report)
        self.assertIn("WARNING: the series isn't whole", report)
        self.simlab("submit", spec, "--yes")
        self.simlab("run")
        self.assertEqual(self.attempts(), 4)
        self.simlab("submit", spec, "--yes", "--retry-failed")
        self.simlab("run")
        self.assertEqual(self.attempts(), 6)

    def test_an_outside_kill_repeats_once(self):
        self.simlab("submit", self.spec([f"kill-once {self.top / 'flag'}", "kill@43"]), "--yes")
        self.simlab("run")
        self.assertEqual(self.states(), ["done", "done", "failed", "failed"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM attempt WHERE outcome = 'killed'"), [(5,)])

    def test_a_timeout_repeats_once(self):
        self.simlab("submit", self.spec(["hang"], bot_seeds="42", timeout=1), "--yes")
        self.simlab("run")
        self.assertEqual(self.states(), ["failed", "failed"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM attempt WHERE outcome = 'timeout'"), [(4,)])

    def test_a_damaged_log_runs_again(self):
        self.simlab("submit", self.spec(), "--yes")
        self.simlab("run")
        name, = self.query("SELECT log_path FROM attempt LIMIT 1")[0]
        damaged = bytearray((self.root / name).read_bytes())
        damaged[-1] ^= 1
        (self.root / name).write_bytes(damaged)
        self.assertIn("damaged", self.simlab("compare", "s1"))
        self.assertIn("1 damaged", self.simlab("submit", self.spec(), "--yes"))
        self.simlab("run")
        self.assertEqual((self.attempts(), self.states()), (5, ["done"] * 4))

    def test_changed_files_hold_the_rounds(self):
        self.simlab("submit", self.spec(), "--yes")
        (self.game / "voip.con").write_text("y")
        self.assertIn("changed", self.simlab("run", code=1))
        self.assertEqual((self.attempts(), self.states()), (0, ["pending"] * 4))
        (self.game / "voip.con").write_text("x")
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)

    def test_a_file_with_its_old_time_put_back(self):
        path = self.game / "voip.con"
        with self.lab() as lab:
            before, stat = lab.shas([path]), path.stat()
            path.write_text("y")  # as long, in the same inode
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            now = path.stat()
            self.assertEqual((now.st_size, now.st_ino, now.st_mtime_ns), (stat.st_size, stat.st_ino, stat.st_mtime_ns))
            self.assertNotEqual(lab.shas([path]), before)

    def test_a_rebuild_does_not_reach_the_queue(self):
        self.simlab("submit", self.spec(), "--yes")
        (self.top / "old").write_text("another build")
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)


class Jobs(Case):
    def machine(self, text):
        (self.top / "config").mkdir(exist_ok=True)
        (self.top / "config/simlab.json").write_text(text)

    def used(self):
        return self.query("SELECT jobs FROM attempt ORDER BY id DESC LIMIT 1")[0][0]

    def test_without_a_setting(self):
        self.simlab("submit", self.spec(bot_seeds="42"), "--yes")
        for command in (("run",), ("audit", "s1", "--count", 1)):
            self.assertIn("--jobs: from 1 to 4", self.simlab(*command, "--jobs", 5, code=2))
            self.simlab(*command)
            self.assertEqual(self.used(), 3)
        self.simlab("audit", "s1", "--count", 1, "--jobs", 4)
        self.assertEqual(self.used(), 4)

    def test_the_machines_own(self):
        self.machine('{"jobs": 8}')
        with mock.patch.object(simlab.os, "cpu_count", lambda: 8):
            self.simlab("submit", self.spec(bot_seeds="42"), "--yes")
            for command in (("run",), ("audit", "s1", "--count", 1)):
                self.assertIn("--jobs: from 1 to 8", self.simlab(*command, "--jobs", 9, code=2))
                self.simlab(*command)
                self.assertEqual(self.used(), 8)
            self.simlab("audit", "s1", "--count", 1, "--jobs", 2)
            self.assertEqual(self.used(), 2)
            # Fewer than the usual number is a limit as well.
            self.machine('{"jobs": 2}')
            self.assertIn("--jobs: from 1 to 2", self.simlab("audit", "s1", "--count", 1, "--jobs", 3, code=2))
            self.simlab("audit", "s1", "--count", 1)
            self.assertEqual(self.used(), 2)

    def test_eight_at_once_and_the_same_key(self):
        self.simlab("submit", self.spec(["sleep 1"], bot_seeds="42-45"), "--yes")
        self.machine('{"jobs": 8}')
        most = []
        start = simlab.Dispatcher.start

        def starting(dispatcher, *arguments):
            start(dispatcher, *arguments)
            most.append(len(dispatcher.running))
        with mock.patch.object(simlab.os, "cpu_count", lambda: 8), mock.patch.object(simlab.Dispatcher, "start", starting):
            self.simlab("run")
        self.assertEqual((max(most), self.states()), (8, ["done"] * 8))
        self.machine('{"jobs": 1}')
        self.assertIn("8 done", self.simlab("submit", self.spec(["sleep 1"], bot_seeds="42-45"), "--yes"))

    def test_a_broken_setting(self):
        self.simlab("submit", self.spec(bot_seeds="42"), "--yes")
        with mock.patch.object(simlab.os, "cpu_count", lambda: 8):
            for text in ("", "8", "{}", '{"jobs": 0}', '{"jobs": 9}', '{"jobs": -1}', '{"jobs": true}', '{"jobs": 2.0}', '{"jobs": "8"}',
                         '{"jobs": null}', '{"jobs": 8, "job": 4}'):
                with self.subTest(text):
                    self.machine(text)
                    self.assertIn("simlab.json", self.simlab("run", code=2))
                    self.assertIn("simlab.json", self.simlab("run", "--jobs", 1, code=2))
        self.assertEqual(self.attempts(), 0)
        self.simlab("status")  # needs no jobs
        for jobs in ("0", "-1", "x"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                simlab.main(["--root", str(self.root), "run", "--jobs", jobs])


class Repeats(Case):
    def test_seeds_that_change_nothing(self):
        # Cerbere's first mistake: the shift wasn't applied, though the log said so.
        self.simlab("submit", self.spec(["same-fingerprint"], bot_seeds="42-61"), "--yes")
        self.assertIn("same fingerprint", self.simlab("run", "--jobs", 1, code=1))
        self.assertLess(self.attempts(), 5)
        self.assertIn("isn't compared", self.simlab("compare", "s1", code=2))
        self.assertIn("same fingerprint", self.simlab("status"))

    def test_an_audit_that_agrees(self):
        self.simlab("submit", self.spec(), "--yes")
        self.simlab("run")
        self.assertIn("3 ended the same, 0 differently, 0 without", self.simlab("audit", "s1", "--count", 3))
        self.assertEqual((self.attempts(), self.states()), (7, ["done"] * 4))
        report = self.simlab("compare", "s1")
        self.assertIn("run again and the same: 3 of 4", report)
        self.assertIn("different seeds applied 2", report)  # a repeat is no new observation

    def test_an_audit_that_does_not(self):
        # The fingerprint alone, then what it leaves out.
        for fake in ("other-fingerprint", "other-kills"):
            with self.subTest(fake):
                self.simlab("submit", self.spec([fake], series=fake), "--yes")
                self.simlab("run")
                self.assertIn("0 ended the same, 1 differently", self.simlab("audit", fake, "--count", 1, code=1))
                self.assertIn("1 nondeterministic", self.simlab("status", fake))
                self.assertIn("left out", self.simlab("compare", fake))


    def damage(self, attempt):
        name, = self.query("SELECT log_path FROM attempt WHERE id = ?", attempt)[0]
        (self.root / name).write_bytes((self.root / name).read_bytes()[:-1])

    def test_an_audit_of_a_damaged_round(self):
        # Its kills are others each time, which only the damaged log could have told.
        self.simlab("submit", self.spec(["other-kills"], bot_seeds="42"), "--yes")
        self.simlab("run", "--jobs", 1)
        for attempt in (1, 2):
            self.damage(attempt)
        text = self.simlab("audit", "s1", "--count", 2, code=1)
        self.assertIn("0 ended the same, 0 differently, 2 without", text)
        self.assertEqual(self.attempts(), 2)  # nothing to compare with, so nothing is spent on it

    def test_a_round_damaged_during_its_audit(self):
        self.simlab("submit", self.spec(["other-kills"], bot_seeds="42"), "--yes")
        self.simlab("run", "--jobs", 1)
        store = simlab.Lab.store

        def late(lab, *arguments):
            for attempt in (1, 2):
                self.damage(attempt)
            return store(lab, *arguments)
        with mock.patch.object(simlab.Lab, "store", late):
            self.assertIn("0 ended the same, 0 differently, 1 without", self.simlab("audit", "s1", "--count", 1, code=1))
        self.assertEqual(self.query("SELECT outcome FROM attempt WHERE purpose = 'audit'"), [("interrupted",)])
        self.assertIn("run again and the same: 0 of 2", self.simlab("compare", "s1"))

    def test_logs_nobody_can_read_do_not_agree(self):
        self.simlab("submit", self.spec(["no-result"], bot_seeds="42"), "--yes")
        self.simlab("run", "--jobs", 1, code=1)
        self.assertIn("0 ended the same, 0 differently, 1 without", self.simlab("audit", "s1", "--count", 1, code=1))


class Telemetry(Case):
    ORDER = {"categories": ["damage", "vehicle"]}

    def recorded(self, fakes=(), **changes):
        order = changes.pop("order", self.ORDER)
        return self.spec(fakes, scenario={"telemetry": order}, **changes)

    def test_a_recording_is_kept_with_the_round(self):
        self.simlab("submit", self.recorded(), "--yes")
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)
        paths = self.query("SELECT log_path, tele_path FROM attempt")
        for log, path in paths:
            self.assertEqual([record["e"] for record in telemetry.records(self.root / path)],
                             ["begin", "appeared", "start", "state", "state", "end"])
        damaged = bytearray((self.root / paths[0][1]).read_bytes())
        damaged[-1] ^= 1
        (self.root / paths[0][1]).write_bytes(damaged)
        self.assertIn("damaged", self.simlab("compare", "s1"))
        self.assertIn("1 damaged", self.simlab("submit", self.recorded(), "--yes"))
        self.simlab("run")
        self.assertEqual((self.attempts(), self.states()), (5, ["done"] * 4))

    def test_what_never_counts(self):
        for index, (fake, why) in enumerate({
                "no-telemetry": "the game wrote none", "telemetry-cut": "cut or broken", "telemetry-gap": "record 3 is missing",
                "telemetry-no-end": "has no end", "telemetry-incomplete": "gave it up: the disk is too slow",
                "telemetry-short": "covers 59 ticks of 60", "telemetry-hz": "no known version", "telemetry-closed": "it ended for closed",
                "telemetry-odd-event": "a vehicle exploded", "telemetry-gave-up-before": "goes on after its end",
                "telemetry-two-starts": "a start after its start", "telemetry-no-start": "has no start",
                "telemetry-of-another": "world_seed was"}.items()):
            with self.subTest(fake):
                self.simlab("submit", self.recorded([fake], series=f"bad{index}", bot_seeds="42"), "--yes")
                self.simlab("run")
                rows = self.query("""SELECT r.state, a.error FROM series_run s JOIN run r ON r.key = s.run_key
                    JOIN attempt a ON a.run_key = r.key WHERE s.series = ?""", f"bad{index}")
                self.assertEqual([state for state, _ in rows], ["failed"] * 2)
                self.assertIn(why, rows[0][1])

    def test_a_round_that_ended_for_the_next_map(self):
        self.simlab("submit", self.recorded(["ended-short"]), "--yes")
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)

    def test_an_audit_compares_the_recordings(self):
        self.simlab("submit", self.recorded(["other-telemetry"]), "--yes")
        self.simlab("run")
        self.assertIn("0 ended the same, 1 differently", self.simlab("audit", "s1", "--count", 1, code=1))

    def test_the_order_is_a_condition(self):
        def plan(**scenario):
            with self.lab() as lab:
                return [(key, conditions) for _, _, conditions, key, _ in simlab.plan(lab, simlab.load_spec(self.spec(scenario=scenario)))]
        without = plan()
        # A round without it is the round it was before there was any.
        self.assertNotIn("telemetry", without[0][1]["scenario"])
        self.assertNotIn("--telemetry", simlab.arguments("x", without[0][1], {"game": "y"}))
        with_it = plan(telemetry=self.ORDER)
        self.assertNotEqual(without[0][0], with_it[0][0])
        self.assertEqual(with_it, plan(telemetry={"categories": ["vehicle", "damage"], "every": 30, "filter": ""}))
        self.assertNotEqual(with_it[0][0], plan(telemetry={**self.ORDER, "every": 15})[0][0])
        words = " ".join(simlab.arguments("x", with_it[0][1], {"game": "y"}))
        self.assertIn("--telemetry vehicle,damage --telemetry-every 30 --telemetry-file telemetry.jsonl", words)

    def test_wrong_orders(self):
        for order in ({}, {"categories": []}, {"categories": ["cars"]}, {"categories": "vehicle"}, {**self.ORDER, "every": 0},
                      {**self.ORDER, "every": True}, {**self.ORDER, "filter": 1}, {**self.ORDER, "rate": 1}):
            with self.subTest(order):
                self.assertIn("scenario.telemetry", self.simlab("submit", self.recorded(order=order), code=2))
        # A parser that reads a recording gets what it reads.
        whole = {"categories": ["ai.navigation", "vehicle", "damage"]}
        for order in (self.ORDER, {**whole, "filter": "team=1"}):
            text = self.simlab("submit", self.recorded(order=order, parser="gibraltar", primary_metric="eu_arrived"), code=2)
            self.assertIn("parser gibraltar: scenario.telemetry must have ai.navigation, vehicle, damage", text)
        self.simlab("submit", self.recorded(order=whole, parser="gibraltar", primary_metric="eu_arrived"))

    def test_a_store_from_before(self):
        self.simlab("submit", self.spec(), "--yes")
        self.simlab("run")
        with self.lab() as lab:  # as version 1 left it
            for column in ("tele_path", "tele_sha", "tele_size"):
                lab.db.execute(f"ALTER TABLE attempt DROP COLUMN {column}")
            lab.db.execute("ALTER TABLE file_hash DROP COLUMN ctime_ns")
            lab.db.execute("PRAGMA user_version = 1")
        self.assertIn("4 done", self.simlab("submit", self.spec(), "--yes"))
        self.assertIn("whole 2", self.simlab("compare", "s1"))

    def gibraltar(self, change=lambda records: records, seconds=90, every=30, printed=1, **begin):
        """The same story as Metrics.trace, as the game itself tells it; `printed`: the deaths in the log."""
        def line(t, category, name, **more):
            return {"t": t, "c": category, "e": name, **more}
        records = [line(0, "telemetry", "begin", **{"v": 1, "hz": 30, "level": "Camp_Gibraltar", "categories": ["ai.navigation", "vehicle", "damage"],
                                                        "every": every, "filter": None, **begin}),
                   line(1, "vehicle", "appeared", object=7, type="eu_heavy_mech"), line(1, "vehicle", "appeared", object=8, type="as_heavy_mech"),
                   line(1, "telemetry", "control_point", point=203, x=200.0, z=50.0), line(1, "telemetry", "start")]
        for t in range(every, seconds * 30 + 1, every):
            inside = 5 * 30 <= t < 70 * 30
            x = 100 if t < 5 * 30 else 140 if inside else 190
            move = {"y": 0.0, "z": 50.0, "strafe": 0, "sprint": False}
            if t == 5 * 30:
                records.append(line(t, "ai.navigation", "stuck", player=1, object=7, driving=True))
            if t == 70 * 30:
                records.append(line(t, "ai.navigation", "freed", player=1, object=7, why="moved"))
            records += [line(t, "vehicle", "state", object=7, x=x, z=50.0, wreck=False, crew=[1, None]),
                        line(t, "vehicle", "state", object=8, x=900.0, z=50.0, wreck=False, crew=[None, None]),
                        line(t, "ai.navigation", "move", player=1, object=7, seat=0, driving=True, x=x, stuck=inside, throttle=1.0, **move),
                        line(t, "ai.navigation", "move", player=3, object=33, seat=None, driving=False, x=10 + t / 15, stuck=False, throttle=1.0, **move)]
        records += [line(seconds * 30, "damage", "hit", object=9, destroyed=True, cause="rollover"), line(seconds * 30, "damage", "death"),
                    line(seconds * 30 + 1, "telemetry", "end", reason="time")]
        records = change(records)
        records[-1]["lines"] = len(records) - 1
        path = self.top / "recording.gz"
        with gzip.open(path, "wt") as file:
            file.writelines(json.dumps({"n": n, **record}) + "\n" for n, record in enumerate(records))
        log = self.top / "log.gz"
        with gzip.open(log, "wt") as file:
            file.write("after 90 s\n" + (f"  A Bot  EU  dead   at 1.00/2.00/3.00 kills 0 deaths {printed}, 1 rounds fired\n" if printed is not None else ""))
        return simlab.load_parser("gibraltar")[2](log, path)

    def test_the_gate(self):
        for every in (30, 15):
            with self.subTest(every):
                got = self.gibraltar(every=every)
                self.assertEqual({name: got[name] for name in ("eu_arrived", "gate_s", "gate_stuck_s", "gate_60", "pac_arrived",
                                                               "driver_stuck_s", "foot_wedged_s", "deaths", "rollover_wrecks")},
                                 {"eu_arrived": True, "gate_s": 65, "gate_stuck_s": 65, "gate_60": True, "pac_arrived": False,
                                  "driver_stuck_s": 65, "foot_wedged_s": 0, "deaths": 1, "rollover_wrecks": 1})
                self.assertAlmostEqual(got["eu_arrival_s"], 2099 / 30)
                self.assertIn("never arrived", got["pac_arrival_s"])
                self.assertAlmostEqual(got["foot_mps"], 2)
                self.assertAlmostEqual(got["driver_wedged_s"], 46, delta=0.5)

    def test_holes_give_no_zeros(self):
        got = self.gibraltar(lambda records: [r for r in records if (r["e"], r["t"], r.get("object")) != ("state", 900, 7)])
        self.assertIn("gaps", got["eu_arrived"])
        self.assertIn("gaps", got["gate_s"])
        self.assertFalse(got["pac_arrived"])
        got = self.gibraltar(lambda records: [r for r in records if r.get("object") != 7])
        self.assertIn("no walker", got["eu_arrived"])
        for begin in ({"categories": ["vehicle"]}, {"filter": "team=1"}, {"every": 60}):
            with self.subTest(begin), self.assertRaisesRegex(ValueError, "are needed"):
                self.gibraltar(**begin)
        with self.assertRaisesRegex(ValueError, "0 Tolls"):
            self.gibraltar(lambda records: [r for r in records if r["e"] != "control_point"])
        # A point of the same number on another level is no Toll.
        with self.assertRaisesRegex(ValueError, "but of Suez_Canal"):
            self.gibraltar(level="Suez_Canal")
        with self.assertRaisesRegex(ValueError, "leave out 1 ticks, first 900"):
            self.gibraltar(lambda records: [r for r in records if (r["e"], r["t"]) != ("state", 900)])
        # Nobody drove: no 0 seconds stuck. Nobody died: that is a 0.
        got = self.gibraltar(lambda records: [r for r in records if r.get("player") != 1 and r["e"] != "death"], printed=0)
        self.assertEqual((got["driver_wedged_s"], got["driver_stuck_s"], got["deaths"]), ("no bot drove", "no bot drove", 0))

    def wrecked(self, at, x=None, change=lambda records: records):
        """The same story, but EU's walker is wrecked `at` seconds in; its wreck lies at `x`, or where it was, 20 s."""
        def tell(records):
            out = []
            for r in records:
                if r.get("object") == 7 and r["e"] == "state" and r["t"] >= at * 30:
                    if r["t"] == at * 30:
                        out.append({"t": r["t"], "c": "damage", "e": "hit", "object": 7, "destroyed": True, "cause": "projectile"})
                        out.append({"t": r["t"], "c": "vehicle", "e": "wrecked", "object": 7})
                    if r["t"] == (at + 20) * 30:
                        out.append({"t": r["t"], "c": "vehicle", "e": "gone", "object": 7})
                    if r["t"] >= (at + 20) * 30:
                        continue
                    r = {**r, "wreck": True, "x": r["x"] if x is None else x}
                out.append(r)
            return change(out)
        return self.gibraltar(tell)

    def test_a_wreck_neither_waits_nor_arrives(self):
        for name, x in (("in the gate", 140.0), ("by the Toll", 190.0)):  # pushed there, or fallen
            with self.subTest(name):
                got = self.wrecked(30, x)
                self.assertEqual((got["eu_arrived"], got["gate_s"], got["gate_stuck_s"], got["gate_60"]), (False, 25, 25, False))
                self.assertIn("never arrived", got["eu_arrival_s"])
        # The last live sample at the Toll counts; one tick of samples later it is a wreck and doesn't.
        self.assertTrue(self.wrecked(71)["eu_arrived"])
        self.assertFalse(self.wrecked(70)["eu_arrived"])
        self.assertEqual(self.wrecked(70)["gate_s"], 65)

    def test_a_category_taken_out(self):
        # Renumbered and with a right count of lines, so the file is whole; what is gone is no 0 all the same.
        def without(*gone):
            return lambda records: [r for r in records if r["c"] not in gone and (r["c"], r["e"]) not in gone]
        got = self.gibraltar(without("damage"))
        self.assertEqual(got["deaths"], "insufficient data: 0 deaths recorded, 1 printed by the game")
        self.assertTrue(got["eu_arrived"])  # doesn't depend on it
        got = self.wrecked(30, change=without("damage"))
        self.assertEqual(got["rollover_wrecks"], "insufficient data: 1 vehicles were wrecked and no hit says how")
        got = self.wrecked(30, change=without(("damage", "hit")))
        self.assertEqual((got["deaths"], got["rollover_wrecks"][:17]), (1, "insufficient data"))
        self.assertIn("none printed", self.gibraltar(printed=None)["deaths"])
        with self.assertRaisesRegex(ValueError, "no bot ever moved"):
            self.gibraltar(without("ai.navigation"))
        got = self.gibraltar(lambda records: [r for r in records if (r["e"], r.get("player")) != ("move", 1)])
        self.assertIn("no sample at 65 of 65", got["gate_stuck_s"])
        self.assertEqual((got["driver_stuck_s"], got["gate_s"]), ("no bot drove", 65))
        with self.assertRaisesRegex(ValueError, "samples leave out"):
            self.gibraltar(without("vehicle"))
        with self.assertRaisesRegex(ValueError, "0 Tolls"):
            self.gibraltar(lambda records: [r for r in records if r["e"] in ("begin", "start", "end")])
        # Nobody died, nothing was wrecked, and the other sources say so too: these are zeros.
        got = self.gibraltar(without("damage"), printed=0)
        self.assertEqual((got["deaths"], got["rollover_wrecks"]), (0, 0))

    def test_a_wreck_and_holes(self):
        def without(second):
            return lambda records: [r for r in records if (r["e"], r["t"], r.get("object")) != ("state", second * 30, 7)]
        self.assertIn("gaps", self.wrecked(30, change=without(20))["eu_arrived"])
        self.assertFalse(self.wrecked(30, change=without(40))["eu_arrived"])  # the wreck's own samples aren't needed
        with self.assertRaisesRegex(ValueError, "is a wreck at tick 900 in one line and not in another"):
            self.wrecked(30, change=lambda records: [r for r in records if r["e"] != "wrecked"])


class Decisions(Case):
    """parsers/bot_decisions.py: leave to fire against rounds fired, a wish to get out against being out."""
    def parse(self, *events, **begin):
        def line(t, category, name, **more):
            return {"t": t, "c": category, "e": name, **more}
        begin = {"v": 1, "hz": 30, "categories": ["ai.anti_air", "ai.bail_out"], "filter": None, **begin}
        records = [line(0, "telemetry", "begin", **begin),
                   line(0, "telemetry", "start"), *(line(t, f"ai.{kind}", name, **more) for t, kind, name, more in events)]
        records.append(line(300, "telemetry", "end", reason="time", lines=len(records)))
        path = self.top / "t.jsonl"
        path.write_text("".join(json.dumps({"n": n, **record}) + "\n" for n, record in enumerate(records)))
        _, metrics, parse, _ = simlab.load_parser("bot_decisions")
        values = parse(None, path)
        self.assertEqual(set(values), set(metrics))
        return values

    def test_a_shot_is_not_the_leave_to_fire(self):
        def exposed(t, lock, chased=False):
            return t, "anti_air", "exposed", {"object": 9, "type": "us_ag", "team": 2, "lock": lock, "chased": chased}
        def engage(t, target, gate=None):
            return t, "anti_air", "engage", {"player": 5, "type": "s", "weapon": "w", "target": target, "gate": gate}
        launch = {"player": 5, "ai": True, "lock_target": 9}
        events = [exposed(0, "none"), engage(30, 7, "no_lock"), exposed(60, "tracking"), engage(60, 7, "lock_tracking"),
                  exposed(90, "locked"), engage(90, 7, "allowed"), engage(150, None), exposed(240, None)]
        got = self.parse(*events)
        self.assertEqual((got["aircraft_s"], got["aircraft_tracked_s"], got["aircraft_locked_s"], got["aircraft_chased_s"]), (8, 6, 5, 0))
        self.assertEqual((got["aa_target_s"], got["aa_no_lock_s"], got["aa_lock_tracking_s"], got["aa_allowed_s"]), (4, 1, 1, 2))
        self.assertEqual((got["aa_shots"], got["aa_launches"]), (0, 0))
        events[6:6] = [(100, "anti_air", "shot", {"player": 5}), (100, "anti_air", "shot", {"player": 5}), (100, "anti_air", "launch", {**launch, "locked_on": 9}),
                       (101, "anti_air", "launch", {**launch, "locked_on": None}),
                       (102, "anti_air", "launch", {**launch, "lock_target": 77, "locked_on": 77}),  # no aircraft
                       (103, "anti_air", "launch", {**launch, "ai": False, "locked_on": 9})]
        events.append((250, "anti_air", "launch", {**launch, "locked_on": 9}))  # nobody in it any more
        got = self.parse(*events)
        self.assertEqual((got["aa_shots"], got["aa_launches"], got["aa_launches_unlocked"]), (2, 2, 1))
        with self.assertRaisesRegex(ValueError, "unknown reason"):
            self.parse(engage(1, 7, "tired"))
        with self.assertRaisesRegex(ValueError, "draft"):
            self.parse((1, "anti_air", "shot", {"player": 5, "rounds": 2}))
        with self.assertRaisesRegex(ValueError, "ai.anti_air and ai.bail_out"):
            self.parse(categories=["ai.anti_air"])

    def test_a_wish_is_not_an_exit(self):
        def wish(t, player, choice="out", behaviour="Change"):
            return t, "bail_out", "decision", {"player": player, "choice": choice, "behaviour": behaviour}
        def ended(t, player, why, ticks=0):
            return t, "bail_out", "ended", {"player": player, "why": why, "ticks": ticks}
        got = self.parse(wish(10, 1), wish(20, 1, behaviour="Fire"), ended(40, 1, "left", 30), wish(50, 2), ended(60, 2, "dead"),
                         wish(70, 3, "stay", "Fire"), ended(80, 3, "over"), wish(90, 4),
                         wish(100, 5), ended(110, 5, "gone"), wish(120, 6), ended(130, 6, "released"))
        self.assertEqual({name: value for name, value in got.items() if name.startswith("bail_")}, {
            "bail_dangers": 6, "bail_left": 1, "bail_died": 1, "bail_gone": 1, "bail_released": 1, "bail_over": 1, "bail_open": 1, "bail_left_s": 1,
            "bail_decisions": 7, "bail_not_out": 1, "bail_overruled": 1})

    def test_nothing_seen_is_no_zero(self):
        self.assertTrue(all(str(value).startswith("not reached") for value in self.parse().values()))


class Interruptions(Case):
    def test_a_killed_dispatcher(self):
        self.simlab("submit", self.spec([f"hang-once {self.top / 'flag'}"]), "--yes")
        dispatcher = self.process("run", "--jobs", 1)
        game = self.game_process()
        wait_for((self.top / "flag").exists)
        dispatcher.kill()
        dispatcher.wait()
        wait_for(self.gone(game))  # its owner sees the pipe end
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)
        self.assertEqual(self.query("SELECT outcome, COUNT(*) FROM attempt GROUP BY outcome ORDER BY outcome"),
                         [("interrupted", 1), ("ok", 4)])

    def test_a_dispatcher_killed_while_paused(self):
        self.simlab("submit", self.spec(["hang"], bot_seeds="42"), "--yes")
        dispatcher = self.process("run", "--jobs", 1)
        game = self.game_process()
        self.simlab("pause")
        wait_for(lambda: self.process_state(game).startswith("T"))
        dispatcher.kill()
        wait_for(self.gone(game))

    def test_ctrl_c(self):
        self.simlab("submit", self.spec(["hang"], bot_seeds="42"), "--yes")
        dispatcher = self.process("run", "--jobs", 1)
        game = self.game_process()
        dispatcher.send_signal(signal.SIGINT)
        self.assertEqual(dispatcher.wait(20), 1)
        self.assertTrue(self.gone(game)())
        self.assertEqual(self.states(), ["pending", "pending"])

    def orphan(self):
        """An unfinished attempt, as a dispatcher and an owner that were both killed leave it; its directory."""
        self.simlab("submit", self.spec(), "--yes")
        with self.lab() as lab:
            key = lab.row("SELECT run_key FROM series_run ORDER BY position LIMIT 1")["run_key"]
            lab.db.execute("INSERT INTO attempt (run_key, purpose, started_at, jobs) VALUES (?, 'run', 'then', 1)", (key,))
            lab.db.execute("UPDATE run SET state = 'running' WHERE key = ?", (key,))
        directory = self.root / "attempts" / "1"
        directory.mkdir()
        return directory

    def test_a_stranger_with_the_old_number_is_left_alone(self):
        stranger = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        (self.orphan() / "lock").write_text(str(stranger.pid))  # nobody holds it: that game is gone
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)
        self.assertIsNone(stranger.poll())

    def test_a_living_orphan_is_waited_for(self):
        path = self.orphan() / "lock"
        with open(path, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            holder = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True, pass_fds=(lock.fileno(),))
            lock.write(str(holder.pid))
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        with mock.patch.object(simlab, "ORPHAN_WAIT", 0.3):
            self.assertIn("still alive", self.simlab("run", code=1))
        self.assertIsNone(holder.poll())  # not ours to signal any more
        self.assertEqual(self.states(), ["done"] * 3 + ["running"])
        holder.kill()
        holder.wait()
        self.simlab("run")
        self.assertEqual(self.states(), ["done"] * 4)

    def test_pause_and_resume(self):
        self.simlab("submit", self.spec(["sleep 1"], bot_seeds="42", timeout=4), "--yes")
        dispatcher = self.process("run", "--jobs", 1)
        game = self.game_process()
        self.simlab("pause")
        wait_for(lambda: self.process_state(game).startswith("T"))
        time.sleep(4.5)  # longer than the round's limit: a pause doesn't use it up
        self.assertEqual((self.attempts(), self.states()), (1, ["pending", "running"]))
        self.assertIn("paused by hand", self.simlab("status"))
        self.simlab("resume")
        self.assertEqual(dispatcher.wait(30), 0)
        self.assertEqual(self.states(), ["done", "done"])
        self.assertEqual(self.query("SELECT suspended FROM attempt ORDER BY id"), [(1,), (0,)])

    def slow(self, seconds, also=lambda: None):
        """Lab.store as on a slow disk, the first time."""
        store, calls = simlab.Lab.store, []

        def slowly(lab, *arguments):
            if not calls:
                calls.append(True)
                also()
                time.sleep(seconds)
            return store(lab, *arguments)
        return mock.patch.object(simlab.Lab, "store", slowly)

    def test_a_slow_disk_and_the_time_limit(self):
        # Both rounds of 43 run while the first of 42 is kept. They end in time by themselves: no timeouts.
        self.simlab("submit", self.spec(["sleep 1@43"], bot_seeds="43,42", timeout=2), "--yes")
        with self.slow(2.5):
            self.simlab("run", "--jobs", 3)
        self.assertEqual((self.states(), self.attempts()), (["done"] * 4, 4))

    def test_a_slow_disk_hides_no_late_end(self):
        # They end by themselves too, but after the limit: nobody looked then, their owners tell.
        self.simlab("submit", self.spec(["sleep 3@43"], bot_seeds="43,42", timeout=2), "--yes")
        with self.slow(4), mock.patch.object(simlab, "TRIES", 1):
            self.simlab("run", "--jobs", 3)
        self.assertEqual(self.states(), ["done", "done", "failed", "failed"])
        self.assertEqual(self.query("SELECT outcome, exit_code, error FROM attempt WHERE outcome != 'ok'"), [("timeout", 0, "longer than 2 s")] * 2)

    def test_an_end_between_the_look_and_the_kill(self):
        # The owner finds the game alive; it ends by itself; only then comes the k.
        late = """import os, sys
sys.path.insert(0, sys.argv[1])
import simlab
wait4 = os.wait4
def look(pid, flags):
    if flags != os.WNOHANG:
        return wait4(pid, flags)
    os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
    return 0, 0, None
os.wait4 = look
simlab.own(os.open(sys.argv[2], os.O_RDWR | os.O_CREAT))
"""
        for command, expected in ((["/usr/bin/true"], (0, False)), (["/bin/sh", "-c", "kill -9 $$"], (-9, True))):
            order = {"arguments": command, "environment": {}, "cwd": str(self.top), "stdout": str(self.top / "o"), "stderr": str(self.top / "e")}
            told = subprocess.run([sys.executable, "-c", late, str(HERE), str(self.top / "lock")], input=json.dumps(order) + "\nk",
                                  capture_output=True, text=True, timeout=20)
            report = json.loads(told.stdout)
            self.assertEqual((report["code"], report["killed"]), expected, told.stderr)

    def test_an_end_in_time_that_the_limit_overtakes(self):
        # The dispatcher takes it for late and says so; it had ended by itself before that, in time.
        self.simlab("submit", self.spec(["sleep 0.5"], bot_seeds="42", timeout=5), "--yes")
        end, calls = simlab.Dispatcher.end, []

        def late(dispatcher, job, *arguments):
            job.owner.wait()
            calls.append(arguments[0])
            end(dispatcher, job, *arguments)
        poll = simlab.Dispatcher.settle

        def overtake(dispatcher):
            poll(dispatcher)
            for job in dispatcher.running:
                job.active = 6
        with mock.patch.object(simlab.Dispatcher, "end", late), mock.patch.object(simlab.Dispatcher, "settle", overtake):
            self.simlab("run", "--jobs", 1)
        self.assertEqual((calls, self.states()), (["timeout"] * 2, ["done"] * 2))

    def test_a_slow_disk_uses_time_up(self):
        self.simlab("submit", self.spec(["hang@43"], bot_seeds="43,42", timeout=2), "--yes")
        began, took = {}, []
        start, end = simlab.Dispatcher.start, simlab.Dispatcher.end

        def started(dispatcher, key):
            start(dispatcher, key)
            began[dispatcher.running[-1].id] = time.monotonic()

        def ended(dispatcher, job, *arguments):
            took.append(time.monotonic() - began[job.id])
            end(dispatcher, job, *arguments)
        with self.slow(1.5), mock.patch.object(simlab.Dispatcher, "start", started), mock.patch.object(simlab.Dispatcher, "end", ended):
            self.simlab("run", "--jobs", 3)
        self.assertEqual(self.states(), ["done", "done", "failed", "failed"])
        self.assertLess(max(took), 3)  # the 1.5 s count: without them it would be 3.4

    def test_a_pause_on_a_slow_disk(self):
        # Asked for while a round is kept, the pause comes when that is done; it doesn't use the other's time up.
        self.simlab("submit", self.spec(["sleep 1.5@43"], bot_seeds="43,42", timeout=3), "--yes")
        paused, told = self.root / "paused", []
        tell = simlab.Dispatcher.tell

        def listen(dispatcher, job, words):
            told.append((words, time.monotonic()))
            tell(dispatcher, job, words)

        def pause():
            told.append(("pause", time.monotonic()))
            paused.touch()
            timer = threading.Timer(4, paused.unlink)
            timer.start()
            self.addCleanup(timer.join)
        with self.slow(0.5, pause), mock.patch.object(simlab.Dispatcher, "tell", listen):
            self.simlab("run", "--jobs", 3)
        self.assertEqual((self.states(), self.attempts()), (["done"] * 4, 4))
        times = dict(reversed(told))  # the first of each
        self.assertTrue(0.5 <= times[b"s"] - times["pause"] < 1.5)

    def test_little_disk_starts_nothing(self):
        self.simlab("submit", self.spec(), "--yes")
        free = iter([0, 0, 0])
        with mock.patch.object(simlab, "disk_free", lambda root: next(free, PLENTY)):
            text = self.simlab("run")
        self.assertLess(text.index("0.0 GiB free"), text.index("#1 starts"))
        self.assertEqual(self.states(), ["done"] * 4)

    def test_one_dispatcher(self):
        with self.lab() as lab, lab.only_dispatcher():
            self.assertIn("another run", self.simlab("run", code=2))


class Metrics(Case):
    def trace(self, change=lambda lines: lines, seconds=90):
        """A log of the diagnostic build: EU's walker 65 s in the gate, then at the Toll; PAC's never gets there."""
        lines = ['SIMLAB-START {"v":1,"level":"Camp_Gibraltar"}', "CP 0.00 203 -1 0 200.0 50.0 10.0", "WNEW 0.00 7 eu_heavy_mech 100.0 0.0 50.0 spot=0.0 poly=1",
                 "WNEW 0.00 8 as_heavy_mech 900.0 0.0 50.0 spot=0.0 poly=1"]
        for t in range(seconds + 1):
            inside = 5 <= t < 70
            x = 100 if t < 5 else 140 if inside else 190
            lines += [f"W {t} 7 {x}.00 0.00 50.00 v=0.00 hp=1.00 poly=1 work=1 spot=0.0 drv=1 beh=x stuck={int(inside)} thr=1.00",
                      f"W {t} 8 900.00 0.00 50.00 v=0.00 hp=1.00 poly=1 work=1 spot=0.0 drv=2 beh=x stuck=0 thr=0.00",
                      f"P {t} 1 2 1 {x}.0 0.0 50.0 veh=7 seat=0 x cp=1 goal=0.0/0.0 fail=0 stuck={int(inside)} tgt=0 fire=0 sq=0",
                      f"F {t} 1 in=1.00,0.00,0 plan=1 wp=0/1 fid=0 drv=1 hold=0",
                      f"P {t} 3 1 1 {10 + 2 * t}.0 0.0 50.0 veh=0 seat=-1 x cp=1 goal=0.0/0.0 fail=0 stuck=0 tgt=0 fire=0 sq=0",
                      f"F {t} 3 in=1.00,0.00,0 plan=1 wp=0/1 fid=0 drv=0 hold=0"]
        lines += ["CP 71.50 203 0 2 200.0 50.0 10.0", "DEATH 80.00 3 1 1.0 2.0 by=1 team=2",
                  'SIMLAB-END {"v":1,"ticks":%d}' % (seconds * 30)]
        path = self.top / "trace.gz"
        with gzip.open(path, "wt") as log:
            log.write("\n".join(change(lines)) + "\n")
        return simlab.load_parser("gibraltar_gate")[2](path)

    def test_the_gate(self):
        got = self.trace()
        self.assertEqual({name: got[name] for name in ("eu_arrived", "eu_arrival_s", "gate_s", "gate_stuck_s", "gate_60", "pac_arrived",
                                                       "driver_stuck_s", "driver_wedged_s", "foot_wedged_s", "deaths", "toll_first_change_s")},
                         {"eu_arrived": True, "eu_arrival_s": 70, "gate_s": 65, "gate_stuck_s": 65, "gate_60": True, "pac_arrived": False,
                          "driver_stuck_s": 65, "driver_wedged_s": 46, "foot_wedged_s": 0, "deaths": 1, "toll_first_change_s": 71.5})
        self.assertIn("never arrived", got["pac_arrival_s"])
        self.assertAlmostEqual(got["foot_mps"], 180 / 91)

    def test_a_trace_with_holes_gives_no_zeros(self):
        got = self.trace(lambda lines: [line for line in lines if not line.startswith("W 30 7 ")])
        self.assertIn("gaps", got["eu_arrived"])
        self.assertIn("gaps", got["gate_s"])
        self.assertFalse(got["pac_arrived"])
        got = self.trace(lambda lines: [line for line in lines if " 7 " not in line or line[0] != "W" and not line.startswith("WNEW")])
        self.assertIn("no walker", got["eu_arrived"])
        with self.assertRaisesRegex(ValueError, "leaves out 1 of 90"):
            self.trace(lambda lines: [line for line in lines if not line.startswith(("P 30 ", "F 30 "))])
        with self.assertRaisesRegex(ValueError, "don't go together"):
            self.trace(lambda lines: [line for line in lines if not line.startswith("F 30 1 ")])

    def test_a_wreck_in_the_trace(self):
        def wrecked(at, until=91):
            def change(lines):
                return [line.replace("work=1", "work=0")
                        if line.startswith("W ") and line.split()[2] == "7" and at <= int(line.split()[1]) < until else line for line in lines]
            return change
        got = self.trace(wrecked(30))  # from 70 s on the wreck lies by the Toll
        self.assertEqual((got["eu_arrived"], got["gate_s"], got["gate_stuck_s"], got["gate_60"]), (False, 25, 25, False))
        self.assertTrue(self.trace(wrecked(71))["eu_arrived"])
        got = self.trace(wrecked(30, 40))  # it works again: an EMP, no wreck
        self.assertEqual((got["eu_arrived"], got["gate_s"]), (True, 65))
        with self.assertRaisesRegex(ValueError, "of suez_canal, not of Camp"):
            self.trace(lambda lines: [line.replace("Camp_Gibraltar", "Suez_Canal") for line in lines])

    def test_when_is_told_only_of_those_that_arrived(self):
        kinds = {"base": "binary", "a_s": "number if a"}
        with mock.patch.object(simlab, "load_parser", lambda name: ("", kinds, None, ())), self.assertRaises(simlab.Error):
            simlab.metric_kinds({"parser": None})
        self.simlab("submit", self.spec(bot_seeds="42-44"), "--yes")
        self.simlab("run")
        parser = {"arrived": "binary", "arrival_s": "number if arrived", "eu_tickets": "number"}
        answers = iter([(1, 10), (1, 20), (0, None), (1, 30), (1, 40), (0, None)])  # the arms of pair 1, of pair 2, of pair 3

        def metrics(lab, attempt, spec):
            arrived, when = next(answers)
            return {"arrived": (arrived, None), "arrival_s": (when, None if when else "never arrived"), "eu_tickets": (1, None)}, []
        with mock.patch.object(simlab, "metric_kinds", lambda spec: parser), mock.patch.object(simlab.Lab, "metrics", metrics):
            report = self.simlab("compare", "s1")
        # In the order they run: old new, new old, old new.
        self.assertIn("arrival_s (ONLY where arrived in both rounds: 1 of 3 pairs; arrived old 3/3, new 1/3): mean 10.00 -> 20.00", report)

    def test_an_ordinary_build_has_no_gate(self):
        self.simlab("submit", self.spec(parser="gibraltar_gate", primary_metric="eu_arrived"), "--yes")
        self.assertIn("diagnostic builds", self.simlab("run", "--jobs", 1, code=1))
        # The round ran as ordered; it just can't answer this question.
        self.assertEqual(self.states(), ["done"] + ["pending"] * 3)
        self.simlab("submit", self.spec(), "--yes", code=2)
        self.simlab("submit", self.spec(series="s2"), "--yes")
        self.simlab("run", code=1)  # s1 still stops, s2 ran the rounds they share
        report = self.simlab("compare", "s1")
        self.assertRegex(report, "PRIMARY eu_arrived: no pair has a value; 2 pairs left out: .*diagnostic builds")
        self.assertIn("auxiliary eu_tickets: mean 100.00 -> 110.00", report)

    def test_a_log_without_the_result(self):
        self.simlab("submit", self.spec(["no-result"]), "--yes")
        self.assertIn("tickets", self.simlab("run", "--jobs", 1, code=1))
        self.assertIn("no pair has a value", self.finished_report())

    def finished_report(self):
        with mock.patch.object(simlab.Lab, "problem", lambda self, series: None):
            self.simlab("run")
        return self.simlab("compare", "s1")

    def test_statistics(self):
        self.assertEqual(simlab.paired_binary([1, 0, 0, 0, 0, 0, 1], [1, 1, 1, 1, 1, 1, 0]), (1, 5, 2 * 7 / 64))
        self.assertEqual(simlab.paired_binary([1, 0], [1, 0]), (0, 0, 1.0))
        mean, (low, high) = simlab.paired_interval([0] * 10, range(10))
        self.assertEqual(mean, 4.5)
        self.assertTrue(2 < low < 4.5 < high < 7)
        self.assertEqual(simlab.paired_interval([1], [3]), (2, None))


if __name__ == "__main__":
    unittest.main()
