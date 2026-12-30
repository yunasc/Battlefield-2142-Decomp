#!/usr/bin/env python3
"""Series of headless bf2142 --simulate rounds of two builds: a queue that
survives interruption, results kept by everything a round depends on, and a
comparison in pairs. See README.md beside this file.
"""
import argparse
import collections
import contextlib
import datetime
import fcntl
import gzip
import hashlib
import json
import math
import os
import platform
import random
import re
import select
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # python -I (a round's owner) leaves it out
import telemetry  # noqa: E402

SOURCE = HERE.parents[1]
PARSERS = HERE / "parsers"

TICKS = 30               # the simulation's ticks a second
MAX_JOBS, JOBS = 4, 3      # rounds at once: at most, and without --jobs; a machine may set its own (machine_jobs)
MIN_FREE = 15 << 30      # below this no round starts
NICE = 15
POLL = 0.2
ORPHAN_WAIT = 10         # seconds for the rounds of a dead dispatcher to end, when nothing else is to do
TRIES = 2                # runs of a round that times out or is killed from outside
AI_SEED_MAX = 2**32 - 1
WORLD_SEED_MAX = 2**31 - 2
EXTERNAL = (signal.SIGKILL, signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
RUN_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "ALSOFT_DRIVERS": "null"}
RESERVED_ENV = {*RUN_ENV, "HOME", "TMPDIR", "BF2142_CONFIG_DIR", "BF2142_GAME_DIR", "BF2142_BOT_SEED", "BF2142_WORLD_SEED"}
SWITCHES = ("synthetic_areas", "nearest_flag_goal")  # what --lab-disable takes, in the order the game repeats it
# Without these in its working directory the game falls back to the source tree's (main.cpp, parseOptions).
SYMBOLS = ("BF2142.exe.console.csv", "RendDX9_ori.dll.console.csv")

SCHEMA = """
CREATE TABLE IF NOT EXISTS run (
  key TEXT PRIMARY KEY,           -- SHA-256 of the conditions
  grp TEXT NOT NULL,              -- the same without the seeds
  conditions TEXT NOT NULL,       -- canonical JSON
  launch TEXT NOT NULL,           -- what doesn't change the round: the game's place, the time limit
  build_sha TEXT NOT NULL,
  world_seed INTEGER NOT NULL, ai_seed INTEGER NOT NULL, spawn_seed INTEGER NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('pending','running','done','failed','nondeterministic')),
  tries INTEGER NOT NULL DEFAULT 0,  -- timeouts and outside kills so far
  good_attempt INTEGER REFERENCES attempt(id)
);
CREATE INDEX IF NOT EXISTS run_grp ON run(grp);
CREATE TABLE IF NOT EXISTS attempt (
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_key TEXT NOT NULL REFERENCES run(key),
  purpose TEXT NOT NULL CHECK (purpose IN ('run','audit')),
  started_at TEXT NOT NULL, finished_at TEXT, exit_code INTEGER,
  outcome TEXT CHECK (outcome IN ('ok','failed','timeout','killed','interrupted')),  -- NULL: not finished
  error TEXT, facts TEXT, ticks INTEGER, fingerprint TEXT,
  load_ms REAL, sim_ms REAL, cpu_s REAL, max_rss INTEGER,
  check_s REAL,                   -- the checks that nothing a round depends on changed, before and after it
  suspended INTEGER NOT NULL DEFAULT 0, jobs INTEGER NOT NULL,
  log_path TEXT, log_sha TEXT, log_size INTEGER,
  -- the telemetry, where it was ordered
  tele_path TEXT, tele_sha TEXT, tele_size INTEGER
);
CREATE INDEX IF NOT EXISTS attempt_run ON attempt(run_key);
CREATE TABLE IF NOT EXISTS series (
  name TEXT PRIMARY KEY, spec TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS series_run (
  series TEXT NOT NULL REFERENCES series(name), pair TEXT NOT NULL, arm TEXT NOT NULL,
  position INTEGER NOT NULL, run_key TEXT NOT NULL REFERENCES run(key), PRIMARY KEY (series, pair, arm)
);
CREATE INDEX IF NOT EXISTS series_run_key ON series_run(run_key);
CREATE TABLE IF NOT EXISTS metric (
  attempt INTEGER NOT NULL REFERENCES attempt(id), parser_sha TEXT NOT NULL,
  name TEXT NOT NULL, value REAL, reason TEXT, PRIMARY KEY (attempt, parser_sha, name)
);
"""
# Only a cache. The ctime too: a copy that puts the old mtime back can't put that back.
FILE_HASH = """
CREATE TABLE file_hash (
  path TEXT PRIMARY KEY, size INTEGER NOT NULL, inode INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, ctime_ns INTEGER NOT NULL,
  sha TEXT NOT NULL
)"""


class Error(Exception):
    """Something the user has to put right."""


class Invalid(Exception):
    """A round's output that doesn't count."""


def need(condition, text):
    if not condition:
        raise Error(text)


def say(text):
    print(text, flush=True)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def text_sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def file_sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def disk_free(root):
    return shutil.disk_usage(root).free


def machine():
    return {"machine": platform.machine(), "os": platform.mac_ver()[0] or platform.release()}


# ---- the description of a series -------------------------------------------

def fields(what, given, known):
    """`given` checked against {name: (type, default)}; a default of ... means it must be there."""
    need(isinstance(given, dict), f"{what}: an object is expected")
    unknown = sorted(set(given) - set(known))
    need(not unknown, f"{what}: unknown field {', '.join(unknown)}")
    out = {}
    for name, (kind, default) in known.items():
        if name not in given:
            need(default is not ..., f"{what}: {name} is missing")
            out[name] = default
            continue
        value = given[name]
        if kind is float and type(value) is int:
            value = float(value)
        need(kind is object or type(value) is kind, f"{what}: {name} must be {kind.__name__}, not {given[name]!r}")
        out[name] = value
    return out


def seed_list(what, given, top):
    """"42-65,100" or a list; every seed once, from 1 to `top`."""
    seeds = []
    if isinstance(given, str):
        for part in given.split(","):
            found = re.fullmatch(r"\s*([0-9]{1,10})(?:-([0-9]{1,10}))?\s*", part)
            need(found, f"{what}: {part!r} is neither a seed nor a range")
            first, last = int(found[1]), int(found[2] or found[1])
            need(first <= last < first + 100000, f"{what}: the range {part.strip()}")
            seeds += range(first, last + 1)
    else:
        need(isinstance(given, list) and all(type(seed) is int for seed in given), f"{what}: whole numbers or \"42-65\"")
        seeds = list(given)
    need(seeds, f"{what}: none given")
    for seed in seeds:
        # The game takes 0 for "no seed" and runs its usual one, silently.
        need(1 <= seed <= top, f"{what}: {seed} is not from 1 to {top}")
    twice = sorted(seed for seed, count in collections.Counter(seeds).items() if count > 1)
    need(not twice, f"{what}: given more than once, which would be the same round again: {', '.join(map(str, twice))}")
    return seeds


def absolute(what, text):
    path = Path(text)
    need(path.is_absolute(), f"{what}: an absolute path is expected, not {text!r}")
    return str(path)


def load_spec(path):
    try:
        given = json.loads(Path(path).read_text())
    except ValueError as error:
        raise Error(f"{path}: {error}")
    spec = fields("spec", given, {
        "series": (str, ...), "hypothesis": (str, ...), "primary_metric": (str, ...), "arms": (dict, ...),
        "scenario": (dict, ...), "bot_seeds": (object, ...), "world_seeds": (object, ...), "parser": (str, None),
        "game": (str, str(SOURCE / "source" / "Battlefield 2142")), "profile": (str, None), "timeout": (int, 1800)})
    need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", spec["series"]), "series: letters, digits, . _ - (64 at most)")
    need(spec["hypothesis"].strip(), "hypothesis: say what is expected before the first round")
    need(spec["timeout"] > 0, "timeout: seconds above 0")
    spec["game"] = absolute("game", spec["game"])
    if spec["profile"] is not None:
        spec["profile"] = absolute("profile", spec["profile"])

    need(len(spec["arms"]) == 2, "arms: exactly two are compared")
    for name, arm in spec["arms"].items():
        need(re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", name), f"arms: the name {name!r}")
        arm = fields(f"arms.{name}", {"binary": arm} if isinstance(arm, str) else arm, {
            "binary": (str, ...), "symbols": (str, str(SOURCE / "symbols")), "note": (str, ""), "disable": (list, None)})
        off = arm.pop("disable")
        need(off is None or off and all(type(switch) is str for switch in off) and not set(off) - set(SWITCHES),
             f"arms.{name}.disable: a list from {', '.join(SWITCHES)}")
        if off:  # an arm without it stays, with its rounds' keys, what it always was
            arm["disable"] = [switch for switch in SWITCHES if switch in off]
        spec["arms"][name] = {**arm, "binary": absolute(f"arms.{name}", arm["binary"]),
                              "symbols": absolute(f"arms.{name}.symbols", arm["symbols"])}

    scenario = spec["scenario"] = fields("scenario", spec["scenario"], {
        "mod": (str, ...), "level": (str, ...), "mode": (str, ...), "size": (int, ...), "bots": (int, ...),
        "skill": (float, ...), "seconds": (int, ...), "play": (int, 0), "enhanced": (bool, False),
        "enhanced_settings": (dict, {}), "unlock_all": (bool, False), "console": (list, []), "env": (dict, {}),
        "telemetry": (dict, None)})
    if scenario["telemetry"] is None:
        del scenario["telemetry"]  # the conditions of a round without it stay what they always were
    else:
        try:
            scenario["telemetry"] = telemetry.order(scenario["telemetry"])
        except ValueError as error:
            raise Error(f"scenario.telemetry: {error}")
    need(re.fullmatch(r"mods/[^/\\]+", scenario["mod"]) and scenario["mod"] not in ("mods/.", "mods/.."),
         "scenario.mod: mods/<name>")
    for name in ("level", "mode"):
        need(re.fullmatch(r"[A-Za-z0-9_]+", scenario[name]), f"scenario.{name}: {scenario[name]!r}")
    for name, low, high in (("size", 1, 256), ("bots", 0, 255), ("skill", 0, 1), ("play", 0, 2), ("seconds", 1, 86400)):
        need(low <= scenario[name] <= high, f"scenario.{name}: from {low} to {high}")
    settings = {}
    for name, value in scenario["enhanced_settings"].items():
        need(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name) and name != "enabled",
             f"scenario.enhanced_settings: {name!r} (the mode itself is scenario.enhanced)")
        need(type(value) in (bool, int, float, str), f"scenario.enhanced_settings.{name}: {value!r}")
        settings[name] = str(int(value) if type(value) is bool else value)
    scenario["enhanced_settings"] = settings
    need(all(type(line) is str and line and "\n" not in line for line in scenario["console"]), "scenario.console: commands")
    for name, value in scenario["env"].items():
        need(re.fullmatch(r"[A-Z][A-Z0-9_]*", name) and not name.startswith(("DYLD_", "LD_")) and name not in RESERVED_ENV,
             f"scenario.env: {name} can't be set")
        need(type(value) is str and "\0" not in value, f"scenario.env.{name}: a string is expected")

    spec["bot_seeds"] = seed_list("bot_seeds", spec["bot_seeds"], AI_SEED_MAX)
    spec["world_seeds"] = seed_list("world_seeds", spec["world_seeds"], WORLD_SEED_MAX)
    ordered = scenario.get("telemetry")
    for name in parser_names(spec):
        wanted = load_parser(name)[3]
        need(not wanted or ordered and not ordered["filter"] and set(wanted) <= set(ordered["categories"]),
             f"parser {name}: scenario.telemetry must have {', '.join(wanted)} and no filter")
    kinds = metric_kinds(spec)
    need(spec["primary_metric"] in kinds, f"primary_metric: not one of {', '.join(kinds)}")
    return spec


# ---- parsers ---------------------------------------------------------------

def load_parser(name):
    """(its SHA-256, METRICS, parse, the telemetry it reads), all from the same bytes."""
    need(re.fullmatch(r"[a-z][a-z0-9_]*", name), f"parser: the name {name!r}")
    path = PARSERS / f"{name}.py"
    need(path.is_file(), f"parser: there is no {path}")
    code = path.read_bytes()
    module = {"__name__": f"simlab_parser_{name}", "__file__": str(path)}
    try:
        exec(compile(code, str(path), "exec"), module)
    except Exception as error:
        raise Error(f"{path}: {error!r}")
    wanted = tuple(module.get("TELEMETRY", ()))
    sha = hashlib.sha256(code + telemetry.SHA.encode() if wanted else code).hexdigest()
    return sha, module["METRICS"], module["parse"], wanted


def parser_names(spec):
    return ["common"] + ([spec["parser"]] if spec["parser"] not in (None, "common") else [])


def metric_kinds(spec):
    kinds = {}
    for name in parser_names(spec):
        metrics = load_parser(name)[1]
        for metric, kind in metrics.items():
            kind, _, condition = kind.partition(" if ")  # "number if eu_arrived": it has a value only where that is so
            need(metric not in kinds and kind in ("binary", "number") and (not condition or metrics.get(condition) == "binary"),
                 f"parser {name}: the metric {metric}")
            kind = metrics[metric]
            kinds[metric] = kind
    return kinds


# ---- what a round printed --------------------------------------------------

def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def judge(path, conditions):
    """The START and END objects of a round that ran as ordered to its end, else Invalid."""
    lines, places = {"START": [], "END": []}, {}
    with open(path, "rb") as log:
        for number, line in enumerate(log):
            for kind, found in lines.items():
                if line.startswith(b"SIMLAB-%s " % kind.encode()):
                    found.append(line)
                    places[kind] = number
    report = {}
    for kind, found in lines.items():
        if len(found) != 1:
            raise Invalid(f"{len(found)} SIMLAB-{kind} lines instead of one")
        try:
            report[kind] = json.loads(found[0].split(b" ", 1)[1])
        except ValueError:
            raise Invalid(f"the SIMLAB-{kind} line is cut or broken")
        if not isinstance(report[kind], dict) or report[kind].get("v") != 1:
            raise Invalid(f"the SIMLAB-{kind} line is of an unknown version")
    start, end = report["START"], report["END"]
    if places["START"] > places["END"]:
        raise Invalid("SIMLAB-END came before SIMLAB-START")
    scenario = conditions["scenario"]
    expected = {name: conditions[name] for name in ("world_seed", "ai_seed", "spawn_seed")}
    expected.update({name: scenario[name] for name in ("size", "bots", "play", "enhanced")})
    expected["disabled"] = scenario.get("disable")
    for name, value in expected.items():
        if start.get(name) != value:
            raise Invalid(f"{name} was {start.get(name)}, not {value}")
    for name in ("mod", "level", "mode"):
        if str(start.get(name)).strip("/").lower() != scenario[name].lower():
            raise Invalid(f"{name} was {start.get(name)}, not {scenario[name]}")
    if scenario["bots"]:
        skill = start.get("skill")
        if not finite(skill) or abs(skill - scenario["skill"]) > 1e-4:
            raise Invalid(f"skill was {skill}, not {scenario['skill']}")
    ticks, wanted = end.get("ticks"), scenario["seconds"] * TICKS
    if end.get("requested_ticks") != wanted or type(ticks) is not int or not 0 < ticks <= wanted:
        raise Invalid(f"{ticks} ticks of {end.get('requested_ticks')}, not {wanted}")
    ended = end.get("round_ended")
    if type(ended) is not bool:
        raise Invalid("whether the round ended isn't said")
    if end.get("reason") not in ("time", "round_end"):
        raise Invalid(f"stopped for an unknown reason: {end.get('reason')}")
    if end["reason"] == "round_end" and not ended:
        raise Invalid(f"stopped after {ticks} ticks for the round's end, but the round hadn't ended")
    if ticks != wanted and end["reason"] != "round_end":
        raise Invalid(f"stopped after {ticks} of {wanted} ticks")
    tickets = end.get("tickets")
    if not isinstance(tickets, list) or len(tickets) != 2 or not all(map(finite, tickets)):
        raise Invalid(f"the tickets are {tickets}")
    for name, value in (("load_ms", start.get("load_ms")), ("sim_ms", end.get("sim_ms"))):
        if not finite(value) or value < 0:
            raise Invalid(f"{name} is {value}")
    if not re.fullmatch(r"[0-9a-f]{16}", str(end.get("fingerprint"))):
        raise Invalid("no state fingerprint")
    return start, end


# ---- processes -------------------------------------------------------------

def lock_free(directory):
    """Whether nothing of the attempt in `directory` lives: its owner and its
    game hold the lock file they inherited. The process number written there is
    for a person to read; nothing is ever signalled by it."""
    try:
        lock = os.open(directory / "lock", os.O_RDWR)
    except FileNotFoundError:
        return True
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(lock)


def own(lock):
    """A round's owner, a process of its own between the dispatcher and the
    game ("simlab.py own <lock>", not for the command line). It alone signals
    the game, its own child not yet waited for, so never another process. The
    order comes as a line of JSON on stdin, then single letters: s stops the
    game where it is, c lets it go on, k ends it; so does the end of the pipe,
    which is how a killed dispatcher takes its rounds, paused ones too, along.
    It also times the game, pauses left out: the dispatcher may look late."""
    line = b""
    while not line.endswith(b"\n"):
        byte = os.read(0, 1)
        if not byte:
            return 1
        line += byte
    order = json.loads(line)
    asked = []
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, lambda *_: asked.append(True))
    os.nice(NICE)
    try:
        with open(order["stdout"], "wb") as stdout, open(order["stderr"], "wb") as stderr:
            child = subprocess.Popen(order["arguments"], cwd=order["cwd"], env=order["environment"], stdin=subprocess.DEVNULL,
                                     stdout=stdout, stderr=stderr, start_new_session=True, pass_fds=(lock,))
    except (OSError, subprocess.SubprocessError) as error:
        print(json.dumps({"error": str(error)}), flush=True)
        return 0
    os.pwrite(lock, str(child.pid).encode(), 0)

    def tell(number):
        with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS: EPERM when it has just ended
            os.killpg(child.pid, number)

    # ran: up to the last look that found it alive, so never more than it really ran.
    ran, seen, stopped, killed = 0.0, time.monotonic(), False, False
    while True:
        moment = time.monotonic()  # before the look
        pid, status, usage = os.wait4(child.pid, os.WNOHANG)
        if pid:
            break
        ran, seen = ran + (0 if stopped else moment - seen), moment
        letter = os.read(0, 1) if select.select([0], [], [], POLL / 2)[0] else None
        if asked or letter in (b"", b"k"):
            tell(signal.SIGKILL)
            _, status, usage = os.wait4(child.pid, 0)
            killed = os.WIFSIGNALED(status)  # else it had ended by itself since the last look
            break
        if letter:
            moment = time.monotonic()
            ran, seen = ran + (0 if stopped else moment - seen), moment
            stopped = letter == b"s"
            tell(signal.SIGSTOP if stopped else signal.SIGCONT)
    child.returncode = os.waitstatus_to_exitcode(status)
    with contextlib.suppress(BrokenPipeError):
        print(json.dumps({"code": child.returncode, "ran_s": ran, "killed": killed, "cpu_s": usage.ru_utime + usage.ru_stime,
                          "max_rss": usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)}), flush=True)
    return 0


# ---- the store -------------------------------------------------------------

class Lab:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.hashes = None  # file_hash, once read
        for name in ("builds", "symbols", "profiles", "attempts", "logs"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "simlab.sqlite", timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.execute("PRAGMA foreign_keys = ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        need(version in (0, 1, 2, 3), f"{self.root}: made by another version of simlab ({version})")
        if version == 0:
            self.db.executescript(SCHEMA)
        if version < 3:
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]  # another process may have been first
                if version == 1:
                    for column in ("tele_path TEXT", "tele_sha TEXT", "tele_size INTEGER"):
                        self.db.execute(f"ALTER TABLE attempt ADD COLUMN {column}")
                if version < 3:
                    self.db.execute("DROP TABLE IF EXISTS file_hash")
                    self.db.execute(FILE_HASH)
                    self.db.execute("PRAGMA user_version = 3")

    def close(self):
        self.db.close()

    @contextlib.contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def rows(self, query, *values):
        return self.db.execute(query, values).fetchall()

    def row(self, query, *values):
        return self.db.execute(query, values).fetchone()

    @contextlib.contextmanager
    def only_dispatcher(self):
        with open(self.root / "run.lock", "a") as lock:
            for attempt in range(10):  # status tries the lock for a moment too
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(0.1)
            else:
                raise Error("another run or audit is working here")
            yield

    def dispatcher_works(self):
        with open(self.root / "run.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def hold_reason(self):
        """Why no round starts now, or None."""
        if (self.root / "paused").exists():
            return "paused by hand (simlab.py resume)"
        free = disk_free(self.root)
        if free < MIN_FREE:
            return f"{free / (1 << 30):.1f} GiB free, {MIN_FREE >> 30} are kept"
        return None

    # -- what a round depends on

    def shas(self, paths):
        """{path: SHA-256}; a file is read again only when its size, inode or one of its times changed."""
        if self.hashes is None:
            self.hashes = {row["path"]: tuple(row)[1:] for row in self.rows("SELECT path, size, inode, mtime_ns, ctime_ns, sha FROM file_hash")}
        out, fresh = {}, []
        for path in map(str, paths):
            def stamp():
                stat = os.stat(path)
                return stat.st_size, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns
            seen = stamp()
            known = self.hashes.get(path)
            if known and known[:-1] == seen:
                out[path] = known[-1]
                continue
            out[path] = file_sha(path)
            need(stamp() == seen, f"{path} changed while it was read")
            self.hashes[path] = (*seen, out[path])
            fresh.append((path, *self.hashes[path]))
        if fresh:
            with self.transaction():
                self.db.executemany("INSERT OR REPLACE INTO file_hash VALUES (?, ?, ?, ?, ?, ?)", fresh)
        return out

    def tree_sha(self, root, files=None):
        root = str(root)
        shas = self.shas(tree_files(root) if files is None else files)
        return text_sha(canonical(sorted([os.path.relpath(path, root), sha] for path, sha in shas.items())))

    def data_sha(self, game, mod):
        return self.tree_sha(game, data_files(game, mod))

    def libraries(self, binary):
        """{path: SHA-256} of what a Mach-O program loads from outside the
        system. A library whose place isn't certain is an error: results kept
        without it could be taken for those of another library."""
        with open(binary, "rb") as file:
            if file.read(4) not in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"):
                return {}
        program = Path(binary).resolve()
        found, queue = {}, [(program, [])]  # with the run paths of those that loaded it, as dyld has them
        while queue:
            path, run_paths = queue.pop()
            names, own_paths = load_commands(path)

            def place(name):
                if name.startswith(("@loader_path/", "@executable_path/")):
                    base = path if name.startswith("@loader") else program
                    # The kept copy of the program has nothing beside it.
                    need(base != program, f"{binary} looks for {name} beside itself, which its kept copy can't have")
                    return base.parent / name.partition("/")[2]
                need(name.startswith("/"), f"{path}: {name} can't be placed")
                return Path(name)

            run_paths = [place(name + "/") for name in own_paths] + run_paths
            for name in names:
                if name.startswith("@rpath/"):
                    tail = name.partition("/")[2]
                    real = next((folder / tail for folder in run_paths if (folder / tail).exists()), None)
                    need(real, f"{path} loads {name}, which is in none of its run paths: what it would get is unknown")
                else:
                    real = place(name)
                if str(real).startswith(("/usr/lib/", "/System/")):
                    continue  # the system's version stands for them
                need(real.exists(), f"{path} loads {name}, which isn't there")
                # Kept by the path the game opens: a link that leads elsewhere later (brew upgrade) is a change.
                if str(real) in found:
                    continue
                found.update(self.shas([real]))
                queue.append((real.resolve(), run_paths))
                # An embedded Python reads its library from beside it.
                scripts = real.parent / "lib" / f"python{real.parent.name}"
                if real.name == "Python" and scripts.is_dir():
                    found[str(scripts)] = self.tree_sha(scripts)
        return found

    def changed(self, conditions, launch):
        """What differs now from the conditions the run was ordered with, or None."""
        # shortcut: every file of the installation gets a stat before and after each round; when check_s shows that it
        # matters, measure first and keep the check whole (one walk shared by the rounds started together)
        try:
            for name, value in machine().items():
                if conditions[name] != value:
                    return f"{name} is {value}, was {conditions[name]}"
            build = self.root / "builds" / conditions["build"] / "bf2142"
            if self.shas([build])[str(build)] != conditions["build"]:
                return f"{build} changed"
            for path, sha in conditions["libs"].items():
                if (self.tree_sha(path) if os.path.isdir(path) else self.shas([path])[path]) != sha:
                    return f"the library {path} changed"
            for name in ("symbols", "profile"):
                copy = self.snapshot(name, conditions[name])
                if self.tree_sha(copy) != conditions[name]:
                    return f"{copy} changed"
            if self.data_sha(launch["game"], conditions["scenario"]["mod"]) != conditions["data"]:
                return f"the game's files in {launch['game']} changed"
        except (OSError, Error) as error:
            return str(error)
        return None

    def snapshot(self, kind, sha):
        return self.root / {"symbols": "symbols", "profile": "profiles"}[kind] / sha

    def keep_build(self, source, sha):
        target = self.root / "builds" / sha / "bf2142"
        if not target.exists():
            target.parent.mkdir(exist_ok=True)
            part = target.with_name(f"part-{os.getpid()}")
            shutil.copyfile(source, part)
            os.chmod(part, 0o755)
            need(file_sha(part) == sha, f"{source} changed while it was copied")
            os.replace(part, target)

    def keep_tree(self, kind, source, sha):
        target = self.snapshot(kind, sha)
        if target.exists():
            return
        part = target.with_name(f"part-{os.getpid()}")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir()
        for path in tree_files(source) if source else []:
            copy = part / os.path.relpath(path, source)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, copy)
        need(self.tree_sha(part) == sha, f"{source} changed while it was copied")
        os.rename(part, target)

    # -- results

    def log_fine(self, attempt):
        """Whether what was kept of the attempt, its log and its telemetry, is as it was."""
        for kind in ("log", "tele") if attempt["tele_path"] else ("log",):
            path = self.root / attempt[f"{kind}_path"]
            if not (path.is_file() and path.stat().st_size == attempt[f"{kind}_size"] and file_sha(path) == attempt[f"{kind}_sha"]):
                return False
        return True

    def store(self, name, source, stderr=None):
        """A file of a round, compressed and on disk before the database hears of it: (path, SHA-256, size)"""
        name = f"logs/{name}"
        part = self.root / f"{name}.part"
        with open(part, "wb") as file:
            with gzip.GzipFile(filename="", mode="wb", fileobj=file, mtime=0) as packed:
                with open(source, "rb") as log:
                    shutil.copyfileobj(log, packed)
                if stderr:
                    with open(stderr, "rb") as log:
                        for index, line in enumerate(log):
                            packed.write((b"\n" if index == 0 else b"") + b"STDERR " + line)
            file.flush()
            os.fsync(file.fileno())
        os.replace(part, self.root / name)
        directory = os.open(self.root / "logs", os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return name, file_sha(self.root / name), (self.root / name).stat().st_size

    def analyse(self, log_path, tele_path, name):
        """({metric: (value, None) or (None, why there is none)}, why the parser can't read the log or None).
        A log it can't read has no metrics; the round itself may well have run as ordered."""
        kinds = {}
        try:
            _, kinds, parse, wanted = load_parser(name)
            if wanted and not tele_path:
                raise ValueError("no telemetry was kept")
            values = parse(self.root / log_path, self.root / tele_path) if wanted else parse(self.root / log_path)
            if set(values) != set(kinds):
                raise ValueError("it doesn't give the metrics it names")
            out = {}
            for metric, value in values.items():
                if isinstance(value, str):
                    out[metric] = (None, value)
                    continue
                value = float(value)
                if not math.isfinite(value) or kinds[metric] == "binary" and value not in (0, 1):
                    raise ValueError(f"{metric} is {value}")
                out[metric] = (value, None)
            return out, None
        except Exception as error:  # a parser is somebody's script: whatever it raises is about this log
            why = f"parser {name}: {error if type(error) in (Error, ValueError) else repr(error)}"
            return {metric: (None, why) for metric in kinds}, why

    def metrics(self, attempt, spec):
        """analyse() by the series' parsers, kept per version of the parser: (metrics, [why a parser failed])"""
        out, failures = {}, []
        for name in parser_names(spec):
            sha = load_parser(name)[0]
            known = self.rows("SELECT name, value, reason FROM metric WHERE attempt = ? AND parser_sha = ?", attempt["id"], sha)
            if known:
                out.update({row["name"]: (row["value"], row["reason"]) for row in known})
                continue
            values, failure = self.analyse(attempt["log_path"], attempt["tele_path"], name)
            out.update(values)
            if failure:
                failures.append(failure)
                continue
            with self.transaction():
                self.db.executemany("INSERT OR REPLACE INTO metric VALUES (?, ?, ?, ?, ?)",
                                    [(attempt["id"], sha, metric, value, reason) for metric, (value, reason) in values.items()])
        return out, failures

    def differs(self, key, number, facts, log_path, tele_path):
        """(whether another accepted attempt of the same conditions ended otherwise, why that can't be told or None):
        the seeds, ticks, tickets, fingerprint and telemetry, and what the parsers read from
        the logs (kills, points, the series' own), which the fingerprint leaves out."""
        good = self.row("SELECT good_attempt FROM run WHERE key = ?", key)["good_attempt"]
        unsure = None if good else "there is no accepted round to compare with"
        specs = self.rows("SELECT DISTINCT n.spec FROM series_run s JOIN series n ON n.name = s.series WHERE s.run_key = ?", key)
        parsers = {name for row in specs for name in parser_names(json.loads(row["spec"]))}
        for other in self.rows("SELECT * FROM attempt WHERE run_key = ? AND id != ? AND outcome = 'ok'", key, number):
            if other["facts"] != facts:
                return True, None
            if not self.log_fine(other):
                if other["id"] == good:
                    unsure = "what was kept of the accepted round is damaged or gone"
                continue
            for name in sorted(parsers):
                values, failure = self.analyse(log_path, tele_path, name)
                if values != self.analyse(other["log_path"], other["tele_path"], name)[0]:
                    return True, None
                unsure = unsure or failure  # neither can be read: that they fail alike is no agreement
        return False, unsure

    def spec(self, series):
        row = self.row("SELECT spec FROM series WHERE name = ?", series)
        need(row, f"there is no series {series}")
        return json.loads(row["spec"])

    def twins(self, series):
        """Different seeds of one build that ended in the same state: the seeds weren't applied, whatever the log says."""
        found = self.rows("""
            SELECT a.fingerprint, COUNT(DISTINCT r.key) AS runs FROM attempt a JOIN run r ON r.key = a.run_key
            WHERE a.outcome = 'ok' AND r.grp IN
                (SELECT q.grp FROM series_run s JOIN run q ON q.key = s.run_key WHERE s.series = ?)
            GROUP BY r.grp, a.fingerprint HAVING runs > 1""", series)
        if found:
            return "different seeds of one build gave the same fingerprint: " + ", ".join(
                f"{row['fingerprint']} ({row['runs']} rounds)" for row in found)
        return None

    def problem(self, series):
        """Why the series shouldn't go on, or None."""
        if twins := self.twins(series):
            return twins
        latest = self.row("""SELECT a.* FROM series_run s JOIN run r ON r.key = s.run_key JOIN attempt a ON a.id = r.good_attempt
            WHERE s.series = ? AND r.state = 'done' ORDER BY a.id DESC LIMIT 1""", series)
        if latest and self.log_fine(latest):
            # The round counts, but more like it would be wasted on this series.
            failures = self.metrics(latest, self.spec(series))[1]
            return failures[0] if failures else None
        return None


def load_commands(path):
    """([libraries it loads], [run paths]) of a Mach-O file"""
    listing = subprocess.run(["/usr/bin/otool", "-l", str(path)], capture_output=True, text=True)
    need(listing.returncode == 0, f"otool -l {path}: {listing.stderr.strip()}")
    names, run_paths, command = [], [], ""
    for line in listing.stdout.splitlines():
        word, _, rest = line.strip().partition(" ")
        value = rest.strip().rpartition(" (offset")[0]
        if word == "cmd":
            command = rest.strip()
        elif word == "name" and command.endswith("_DYLIB") and command != "LC_ID_DYLIB":
            names.append(value)
        elif word == "path" and command == "LC_RPATH":
            run_paths.append(value)
    return names, run_paths


def tree_files(top, above=()):
    """The files under `top`, links followed; a link back to where it is reached from is an error."""
    stat = os.stat(top)
    here = (stat.st_dev, stat.st_ino)
    need(here not in above, f"{top}: a link leads back to a directory it is in")
    out = []
    with os.scandir(top) as entries:
        for entry in entries:
            if entry.name in ("__pycache__", ".DS_Store"):
                continue
            if entry.is_dir():
                out += tree_files(entry.path, (*above, here))
            else:
                out.append(entry.path)
    return out


def data_files(game, mod):
    """The installation's files a round may read: all but mods/, and of those
    the mod, bf2142 and what the mods' archive lists mount."""
    game = str(game)
    mods = os.path.join(game, "mods")
    names = {name.lower(): name for name in os.listdir(mods)}
    out = []
    for name in sorted(os.listdir(game)):
        path = os.path.join(game, name)
        if name.lower() == "mods" or name in (".DS_Store", "__pycache__"):
            continue
        out += tree_files(path) if os.path.isdir(path) else [path]
    queue, seen = [mod.partition("/")[2].lower(), "bf2142"], set()
    need(queue[0] in names, f"{game} has no {mod}")
    while queue:
        name = queue.pop()
        if name in seen or name not in names:
            continue
        seen.add(name)
        files = tree_files(os.path.join(mods, names[name]))
        out += files
        for path in files:
            if os.path.basename(path).lower() in ("serverarchives.con", "clientarchives.con"):
                text = Path(path).read_text(errors="replace")
                queue += [found.lower() for found in re.findall(r"mods[/\\]([^/\\\s\"]+)", text, re.IGNORECASE)]
    return out


# ---- submit ----------------------------------------------------------------

def plan(lab, spec):
    """[(pair, arm, conditions, key, grp)] in the order they run."""
    need(Path(spec["game"]).is_dir(), f"game: there is no {spec['game']}")
    data = lab.data_sha(spec["game"], spec["scenario"]["mod"])
    profile = lab.tree_sha(spec["profile"]) if spec["profile"] else text_sha(canonical([]))
    arms = {}
    for name, arm in spec["arms"].items():
        need(os.access(arm["binary"], os.X_OK) and os.path.isfile(arm["binary"]), f"arms.{name}: {arm['binary']} isn't a program")
        for table in SYMBOLS:
            need((Path(arm["symbols"]) / table).is_file(), f"arms.{name}: {arm['symbols']} has no {table}")
        arms[name] = {"v": 1, "build": lab.shas([arm["binary"]])[arm["binary"]], "libs": lab.libraries(arm["binary"]),
                      "data": data, "symbols": lab.tree_sha(arm["symbols"]), "profile": profile,
                      "scenario": {**spec["scenario"], **({"disable": ",".join(arm["disable"])} if "disable" in arm else {})}, "env": RUN_ENV, **machine()}
    first, second = arms
    need(arms[first] != arms[second], "arms: both are the same build, with the same switches off")
    out = []
    pairs = [(world, bot) for world in spec["world_seeds"] for bot in spec["bot_seeds"]]
    for index, (world, bot) in enumerate(pairs):
        # First one arm first, then the other: a series cut short stays balanced.
        for name in (first, second) if index % 2 == 0 else (second, first):
            conditions = {**arms[name], "world_seed": world, "ai_seed": bot, "spawn_seed": bot}
            out.append((f"{world}:{bot}", name, conditions, text_sha(canonical(conditions)), text_sha(canonical(arms[name]))))
    return out


def submit(lab, path, yes, retry_failed):
    spec = load_spec(path)
    runs = plan(lab, spec)
    name = spec["series"]
    launch = canonical({"game": spec["game"], "timeout": spec.pop("timeout")})
    stored = lab.row("SELECT spec FROM series WHERE name = ?", name)
    if stored:
        before = [tuple(row) for row in lab.rows("SELECT pair, arm, run_key FROM series_run WHERE series = ? ORDER BY position", name)]
        need(json.loads(stored["spec"]) == spec, f"{name} was submitted with another description: give this one a new name")
        need(before == [(pair, arm, key) for pair, arm, _, key, _ in runs],
             f"{name}: a build, the game's files, the system or another condition changed since: give this one a new name")

    counts, requeue = collections.Counter(), []
    for pair, arm, _, key, _ in runs:
        run = lab.row("SELECT * FROM run WHERE key = ?", key)
        state = run["state"] if run else "new"
        if state == "done" and not lab.log_fine(lab.row("SELECT * FROM attempt WHERE id = ?", run["good_attempt"])):
            state = "damaged"
            say(f"  {pair} {arm}: what was kept is damaged or gone, the round runs again")
        if state == "damaged" or state == "failed" and retry_failed:
            requeue.append(key)
        counts[state] += 1
    say(f"{name}: {len(runs)} rounds, {len(runs) // 2} pairs, {spec['scenario']['seconds']} s each: " +
        ", ".join(f"{count} {state}" for state, count in counts.items()))
    if counts["done"]:
        say("  the done ones are kept results, used as they are: not repeats, and no proof that a round repeats (audit)")
    if counts["failed"] and not retry_failed:
        say("  failed rounds stay so; --retry-failed runs them again")
    if not yes:
        say("nothing was queued: add --yes")
        return 0

    for pair, arm, conditions, _, _ in runs[:2]:  # the first pair has both arms
        lab.keep_build(spec["arms"][arm]["binary"], conditions["build"])
        lab.keep_tree("symbols", spec["arms"][arm]["symbols"], conditions["symbols"])
        lab.keep_tree("profile", spec["profile"], conditions["profile"])
    with lab.transaction():
        if not stored:
            lab.db.execute("INSERT INTO series VALUES (?, ?, ?)", (name, canonical(spec), now()))
        for position, (pair, arm, conditions, key, group) in enumerate(runs):
            lab.db.execute("""INSERT INTO run (key, grp, conditions, launch, build_sha, world_seed, ai_seed, spawn_seed, state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending') ON CONFLICT (key) DO UPDATE SET launch = excluded.launch""",
                (key, group, canonical(conditions), launch, conditions["build"], conditions["world_seed"],
                 conditions["ai_seed"], conditions["spawn_seed"]))
            if not stored:
                lab.db.execute("INSERT INTO series_run VALUES (?, ?, ?, ?, ?)", (name, pair, arm, position, key))
        lab.db.executemany("""UPDATE run SET state = 'pending', tries = 0, good_attempt = NULL
            WHERE key = ? AND state IN ('done', 'failed')""", [(key,) for key in requeue])
    say(f"queued: {counts['new'] + len(requeue)}")
    return 0


# ---- the dispatcher --------------------------------------------------------

def arguments(build, conditions, launch):
    scenario = conditions["scenario"]
    out = [str(build), "--game", launch["game"], "+modPath", scenario["mod"], "+level", scenario["level"],
           "+gameMode", scenario["mode"], "+mapSize", str(scenario["size"]), "--bots", str(scenario["bots"]),
           "--bot-skill", str(scenario["skill"])]
    if scenario["play"]:
        out += ["--play", str(scenario["play"])]
    if scenario["enhanced"]:
        out.append("--enhanced")
    for name, value in sorted(scenario["enhanced_settings"].items()):
        out += [f"+enhanced.{name}", value]
    if scenario["unlock_all"]:
        out.append("--unlock-all")
    for command in scenario["console"]:
        out += ["--console", command]
    if "disable" in scenario:
        out += ["--lab-disable", scenario["disable"]]
    if "telemetry" in scenario:
        out += telemetry.arguments(scenario["telemetry"])
    return out + ["--no-movies", "--nosound", "--simulate", str(scenario["seconds"])]


class Dispatcher:
    """Runs the queue, or with `audit` those finished runs once more."""

    def __init__(self, lab, jobs, audit=None):
        self.lab, self.jobs, self.audit = lab, jobs, audit
        self.running = []
        self.orphans = {}  # attempts of owners that are gone -> (outcome, error) once nothing of them lives
        self.blocked = {}  # series -> why it doesn't go on
        self.held = {}     # grp -> why its rounds can't start
        self.stop = False

    def work(self):
        with self.lab.only_dispatcher():
            self.recover()
            handlers = {number: signal.signal(number, self.on_signal) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
            try:
                if self.audit is None:
                    for row in self.lab.rows("""SELECT DISTINCT s.series FROM series_run s JOIN run r ON r.key = s.run_key
                            WHERE r.state = 'pending'"""):
                        self.check(row["series"])
                self.loop()
            finally:
                for job in list(self.running):
                    self.end(job, "interrupted", "the dispatcher was stopped")
                for number, handler in handlers.items():
                    signal.signal(number, handler)
        if self.stop:
            say("stopped; the unfinished rounds start over with the next run")
        return not (self.stop or self.blocked or self.held or self.orphans)

    def on_signal(self, number, frame):
        self.stop = True

    def recover(self):
        """Finds what a dispatcher that died left behind."""
        self.orphans = {row["id"]: ("interrupted", "the dispatcher died")
                        for row in self.lab.rows("SELECT id FROM attempt WHERE outcome IS NULL")}
        self.settle()
        for directory in (self.lab.root / "attempts").iterdir():
            if directory.name.isdigit() and int(directory.name) not in self.orphans and lock_free(directory):
                shutil.rmtree(directory)

    def settle(self):
        """Takes orphans back into the queue once nothing of them lives. Until
        then the round isn't started again, and nobody is signalled."""
        for number, (outcome, error) in list(self.orphans.items()):
            directory = self.lab.root / "attempts" / str(number)
            if not lock_free(directory):
                continue
            for name in (f"{number}.part", f"{number}.log.gz.part", f"{number}.log.gz", f"{number}.telemetry.gz.part", f"{number}.telemetry.gz"):
                (self.lab.root / "logs" / name).unlink(missing_ok=True)
            shutil.rmtree(directory, ignore_errors=True)
            attempt = self.lab.row("SELECT * FROM attempt WHERE id = ?", number)
            state = self.record(number, attempt["run_key"], attempt["purpose"], {"outcome": outcome, "error": error})
            del self.orphans[number]
            say(f"#{number} {outcome} ({error}){f': {state}' if state else ''}")

    def check(self, series):
        problem = self.lab.problem(series)
        if problem and series not in self.blocked:
            self.blocked[series] = problem
            say(f"{series} stops: {problem}")

    def waiting(self):
        """The runs that may start, in order."""
        if self.audit is not None:
            return [run for run in self.audit if run["grp"] not in self.held]
        rows = self.lab.rows("""SELECT r.key, r.grp, s.series FROM series_run s JOIN run r ON r.key = s.run_key
            JOIN series n ON n.name = s.series WHERE r.state = 'pending' ORDER BY n.rowid, s.position""")
        free = {row["key"]: row for row in rows if row["series"] not in self.blocked and row["grp"] not in self.held}
        return list(free.values())

    def loop(self):
        last, said, alone = time.monotonic(), None, 0.0
        while not self.stop:
            moment = time.monotonic()
            passed, last = moment - last, moment
            for job in list(self.running):
                if job.owner.poll() is not None:
                    self.finish(job)
            self.settle()
            paused = (self.lab.root / "paused").exists()
            for job in list(self.running):
                if job.owner.poll() is not None:
                    continue  # it ended while another's results were being kept
                # Its own clock, since keeping a round's results holds this loop up; macOS and Linux stop it while the computer sleeps.
                moment = time.monotonic()
                if not job.stopped:
                    job.active += moment - job.seen
                job.seen = moment
                if paused != job.stopped:
                    self.tell(job, b"s" if paused else b"c")
                    job.stopped = paused
                    job.suspended = True
                elif not paused and job.active > job.launch["timeout"]:
                    self.end(job, "timeout", f"longer than {job.launch['timeout']} s")
            queue = self.waiting() if len(self.running) + len(self.orphans) < self.jobs else []
            if not queue and not self.running:
                alone += passed
                if not self.orphans:
                    return
                if alone > ORPHAN_WAIT:
                    for number in self.orphans:
                        say(f"#{number} from before is still alive, its round waits for it to end "
                            f"(process number in {self.lab.root / 'attempts' / str(number) / 'lock'})")
                    return
            else:
                alone = 0.0
            reason = self.lab.hold_reason()
            if reason != said:
                say(f"no new rounds: {reason}" if reason else "going on")
                said = reason
            if not reason:
                for run in queue:
                    if len(self.running) + len(self.orphans) >= self.jobs or self.stop:
                        break
                    if run["grp"] not in self.held:
                        self.start(run["key"])
            time.sleep(POLL)

    def start(self, key):
        lab = self.lab
        run = lab.row("SELECT * FROM run WHERE key = ?", key)
        conditions, launch = json.loads(run["conditions"]), json.loads(run["launch"])
        began = time.monotonic()
        changed = lab.changed(conditions, launch)
        check_s = time.monotonic() - began
        if changed:
            self.hold(run, changed)
            return
        purpose = "run" if self.audit is None else "audit"
        with lab.transaction():
            number = lab.db.execute("INSERT INTO attempt (run_key, purpose, started_at, jobs) VALUES (?, ?, ?, ?)",
                                    (key, purpose, now(), self.jobs)).lastrowid
            if self.audit is None:
                lab.db.execute("UPDATE run SET state = 'running' WHERE key = ?", (key,))
        if self.audit is not None:
            self.audit = [other for other in self.audit if other["key"] != key]
        directory = lab.root / "attempts" / str(number)
        directory.mkdir()
        for name in ("home", "tmp"):
            (directory / name).mkdir()
        shutil.copytree(lab.snapshot("profile", conditions["profile"]), directory / "profile")
        (directory / "symbols").symlink_to(lab.snapshot("symbols", conditions["symbols"]))
        environment = {**RUN_ENV, **conditions["scenario"]["env"], "HOME": str(directory / "home"),
                       "TMPDIR": str(directory / "tmp"), "BF2142_CONFIG_DIR": str(directory / "profile"),
                       "BF2142_BOT_SEED": str(conditions["ai_seed"]), "BF2142_WORLD_SEED": str(conditions["world_seed"])}
        stdout, stderr = lab.root / "logs" / f"{number}.part", directory / "stderr"
        lock = os.open(directory / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with open(directory / "owner", "wb") as complaints:
                owner = subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve()), "own", str(lock)], bufsize=0,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=complaints,
                                         start_new_session=True, pass_fds=(lock,))
        finally:
            os.close(lock)  # the owner's copy, and the game's, keep it
        job = SimpleNamespace(id=number, run=run, purpose=purpose, conditions=conditions, launch=launch, directory=directory,
                              stdout=stdout, stderr=stderr, owner=owner, active=0.0, seen=time.monotonic(), check_s=check_s, stopped=False, suspended=False)
        self.running.append(job)
        self.tell(job, json.dumps({
            "arguments": arguments(lab.root / "builds" / conditions["build"] / "bf2142", conditions, launch),
            "environment": environment, "cwd": str(directory), "stdout": str(stdout), "stderr": str(stderr)}).encode() + b"\n")
        say(f"#{number} starts: {self.title(run)}")

    def tell(self, job, words):
        with contextlib.suppress(BrokenPipeError):  # an owner that is gone shows in the loop
            job.owner.stdin.write(words)

    def hold(self, run, why):
        self.held[run["grp"]] = why
        say(f"{self.title(run)} and the rounds like it wait: {why}")

    def title(self, run):
        names = self.lab.rows("SELECT series, pair, arm FROM series_run WHERE run_key = ?", run["key"])
        return ", ".join(f"{row['series']} {row['pair']} {row['arm']}" for row in names)

    def end(self, job, outcome, error):
        self.tell(job, b"k")
        job.owner.wait()
        self.finish(job, outcome, error)

    def finish(self, job, outcome=None, error=None):
        self.running.remove(job)
        words = job.owner.stdout.read()
        job.owner.stdout.close()
        job.owner.stdin.close()
        try:
            report = json.loads(words)
        except ValueError:
            # The owner was killed; its game may live on and holds the lock then.
            self.orphans[job.id] = ("killed", "its owner process ended without a report")
            return
        if "error" in report:
            self.hold(job.run, f"it doesn't start: {report['error']}")
            outcome, error = "interrupted", report["error"]
        elif not report["killed"] and outcome in (None, "timeout"):
            # It ended by itself: whether in time its owner knows, however late we looked.
            late = report["ran_s"] > job.launch["timeout"]
            outcome, error = ("timeout", f"longer than {job.launch['timeout']} s") if late else (None, None)
        code = report.get("code")
        start = end = recorded = None
        recording = job.directory / telemetry.FILE
        if outcome is None:
            if code < 0:
                outcome = "killed" if -code in EXTERNAL else "failed"
                error = f"ended by {signal.Signals(-code).name}"
            elif code:
                outcome, error = "failed", f"exit code {code}"
            else:
                try:
                    start, end = judge(job.stdout, job.conditions)
                    if "telemetry" in job.conditions["scenario"]:
                        recorded = telemetry.check(recording, job.conditions, end)
                    outcome = "ok"
                except (Invalid, ValueError, OSError) as invalid:
                    outcome, error = "failed", str(invalid)
                began = time.monotonic()
                changed = outcome == "ok" and self.lab.changed(job.conditions, job.launch)
                job.check_s += time.monotonic() - began
                if changed:
                    self.hold(job.run, changed)
                    outcome, error = "interrupted", f"during the round: {changed}"
        values = {"outcome": outcome, "error": error, "exit_code": code, "suspended": int(job.suspended),
                  "check_s": job.check_s, "cpu_s": report.get("cpu_s"), "max_rss": report.get("max_rss")}
        if outcome != "interrupted":
            values["log_path"], values["log_sha"], values["log_size"] = self.lab.store(
                f"{job.id}.log.gz", job.stdout, job.stderr)
            if recording.is_file():  # a broken one too, to look into
                values["tele_path"], values["tele_sha"], values["tele_size"] = self.lab.store(f"{job.id}.telemetry.gz", recording)
        if outcome == "ok":
            facts = canonical({"start": {k: v for k, v in start.items() if k != "load_ms"},
                               "end": {k: v for k, v in end.items() if k != "sim_ms"},
                               **({"telemetry": recorded} if recorded else {})})
            values.update(facts=facts, ticks=end["ticks"], fingerprint=end["fingerprint"],
                          load_ms=start.get("load_ms"), sim_ms=end.get("sim_ms"))
        state = self.record(job.id, job.run["key"], job.purpose, values)
        job.stdout.unlink(missing_ok=True)
        shutil.rmtree(job.directory, ignore_errors=True)
        say(f"#{job.id} {outcome}{f' ({error})' if error else ''}{f': {state}' if state and state != 'done' else ''}")
        if job.purpose == "run" and outcome == "ok":
            for row in self.lab.rows("SELECT DISTINCT series FROM series_run WHERE run_key = ?", job.run["key"]):
                self.check(row["series"])

    def record(self, number, key, purpose, values):
        """The attempt's end and what it makes of the run, in one transaction; the run's new state, None if as before."""
        lab, outcome = self.lab, values["outcome"]
        differs, unsure = lab.differs(key, number, values["facts"], values["log_path"], values.get("tele_path")) if outcome == "ok" else (False, None)
        if purpose == "audit" and unsure:
            say(f"#{number} gives no verdict: {unsure}")
            outcome = "interrupted"
            values = {**values, "outcome": outcome, "error": f"no verdict: {unsure}"}
        values = {**values, "finished_at": now()}
        with lab.transaction():
            lab.db.execute(f"UPDATE attempt SET {', '.join(f'{name} = ?' for name in values)} WHERE id = ?", (*values.values(), number))
            if purpose == "audit":
                # Stopped from outside is no verdict; another end, or none, is.
                state = "nondeterministic" if differs or outcome == "failed" else None
            elif outcome == "ok":
                state = "nondeterministic" if differs else "done"
                lab.db.execute("UPDATE run SET good_attempt = ? WHERE key = ?", (number, key))
            elif outcome == "failed":
                state = "failed"
            elif outcome == "interrupted":
                state = "pending"
            else:
                lab.db.execute("UPDATE run SET tries = tries + 1 WHERE key = ?", (key,))
                state = "failed" if lab.row("SELECT tries FROM run WHERE key = ?", key)["tries"] >= TRIES else "pending"
            if state:
                lab.db.execute("UPDATE run SET state = ? WHERE key = ?", (state, key))
        return state


def audit(lab, series, count, jobs):
    lab.spec(series)
    done = lab.rows("""SELECT DISTINCT r.key, r.grp, r.good_attempt, (SELECT COUNT(*) FROM attempt a WHERE a.run_key = r.key AND a.purpose = 'audit'
        AND a.outcome = 'ok') AS audits FROM series_run s JOIN run r ON r.key = s.run_key WHERE s.series = ? AND r.state = 'done'""", series)
    need(done, f"{series} has no finished rounds")
    # Those not audited yet first, then by the key: nobody picks them.
    chosen = sorted(done, key=lambda run: (run["audits"], run["key"]))[:count]
    latest = lab.row("SELECT COALESCE(MAX(id), 0) AS id FROM attempt")["id"]
    whole = [run for run in chosen if lab.log_fine(lab.row("SELECT * FROM attempt WHERE id = ?", run["good_attempt"]))]
    if len(whole) < len(chosen):
        say(f"{len(chosen) - len(whole)} rounds aren't run again: what was kept of them is damaged or gone (submit again)")
    finished = Dispatcher(lab, jobs, whole).work()
    marks = ",".join("?" * len(chosen))
    keys = [run["key"] for run in chosen]
    same = lab.row(f"""SELECT COUNT(DISTINCT a.run_key) AS n FROM attempt a JOIN run r ON r.key = a.run_key
        WHERE a.id > ? AND a.purpose = 'audit' AND a.outcome = 'ok' AND r.state = 'done' AND r.key IN ({marks})""", latest, *keys)["n"]
    different = lab.row(f"SELECT COUNT(*) AS n FROM run WHERE state = 'nondeterministic' AND key IN ({marks})", *keys)["n"]
    say(f"{series}: of {len(chosen)} rounds run again {same} ended the same, {different} differently, "
        f"{len(chosen) - same - different} without a verdict")
    return 0 if finished and same == len(chosen) else 1


# ---- reports ---------------------------------------------------------------

def series_runs(lab, series):
    return lab.rows("""SELECT s.pair, s.arm, r.*, (SELECT error FROM attempt a WHERE a.run_key = r.key AND a.error IS NOT NULL
        ORDER BY a.id DESC LIMIT 1) AS error FROM series_run s JOIN run r ON r.key = s.run_key
        WHERE s.series = ? ORDER BY s.position""", series)


def status(lab, series):
    works = lab.dispatcher_works()
    say(f"dispatcher: {'working' if works else 'not running'}; {lab.hold_reason() or 'nothing holds the queue'}")
    names = [series] if series else [row["name"] for row in lab.rows("SELECT name FROM series ORDER BY rowid")]
    for name in names:
        lab.spec(name)
        runs = series_runs(lab, name)
        counts = collections.Counter(run["state"] for run in runs)
        say(f"{name}: {len(runs)} rounds: " + ", ".join(f"{count} {state}" for state, count in counts.items()))
        if counts["running"] and not works:
            say("  the running ones are left from a dispatcher that died: the next run starts them over")
        if problem := lab.problem(name):
            say(f"  stopped: {problem}")
        for run in runs:
            if run["state"] in ("failed", "nondeterministic") or series and run["state"] == "pending" and run["error"]:
                say(f"  {run['pair']} {run['arm']} {run['state']}: {run['error'] or 'the same conditions ended differently'}")
    return 0


def paired_binary(a, b):
    """(only in a, only in b, the exact two-sided p of the pairs that differ)"""
    only_a, only_b = sum(x > y for x, y in zip(a, b)), sum(y > x for x, y in zip(a, b))
    n = only_a + only_b
    tail = sum(math.comb(n, k) for k in range(min(only_a, only_b) + 1))
    return only_a, only_b, min(1.0, 2 * tail / 2**n)


def paired_interval(a, b):
    """The mean of b - a and its 95 % bootstrap interval (always the same for the same numbers)."""
    differences = [y - x for x, y in zip(a, b)]
    n = len(differences)
    if n < 2:
        return differences[0], None
    source = random.Random(1)
    means = sorted(math.fsum(source.choices(differences, k=n)) / n for _ in range(5000))
    return math.fsum(differences) / n, (means[125], means[4874])


def compare(lab, series):
    spec = lab.spec(series)
    twins = lab.twins(series)
    need(not twins, f"{series} isn't compared: {twins}")
    runs = series_runs(lab, series)
    first, second = dict.fromkeys(run["arm"] for run in runs)
    pairs, excluded, attempts = {}, [], {first: [], second: []}
    states = {first: collections.Counter(), second: collections.Counter()}
    after_failure = repeated = 0
    for run in runs:
        pair, arm = run["pair"], run["arm"]
        states[arm][run["state"]] += 1
        pairs.setdefault(pair, {})
        if run["state"] != "done":
            excluded.append(f"{pair} {arm}: {run['state']}{': ' + run['error'] if run['error'] else ''}")
            continue
        attempt = lab.row("SELECT * FROM attempt WHERE id = ?", run["good_attempt"])
        if not lab.log_fine(attempt):
            excluded.append(f"{pair} {arm}: what was kept is damaged or gone (submit again)")
            continue
        tries = lab.rows("SELECT * FROM attempt WHERE run_key = ?", run["key"])
        after_failure += any(row["outcome"] == "failed" for row in tries)
        repeated += any(row["outcome"] == "ok" and row["id"] != attempt["id"] and lab.log_fine(row) for row in tries)
        attempts[arm].append(attempt)
        pairs[pair][arm] = (lab.metrics(attempt, spec)[0], json.loads(attempt["facts"])["start"])
    whole = [pair for pair in pairs.values() if len(pair) == 2]
    applied = {(start["world_seed"], start["ai_seed"], start["spawn_seed"]) for pair in whole for _, start in pair.values()}
    say(f"{series}: {spec['hypothesis']}")
    say(f"  {first} -> {second}; pairs ordered {len(pairs)}, whole {len(whole)}, different seeds applied {len(applied)}")
    for arm in (first, second):
        off = spec["arms"][arm].get("disable")
        say(f"  {arm}{' without ' + ', '.join(off) if off else ''}: " + ", ".join(f"{count} {state}" for state, count in states[arm].items()))
    for line in excluded:
        say(f"  left out: {line}")
    if len(whole) < len(pairs):
        say("  WARNING: the series isn't whole; what is left out may not be left out by chance")
    if after_failure:
        say(f"  WARNING: {after_failure} rounds finished only after a failed attempt")
    say(f"  run again and the same: {repeated} of {len(runs)} rounds; the others are taken from one run each, "
        "which says nothing of whether they repeat (audit)")
    need(len(applied) == len(whole), f"{len(whole)} pairs of only {len(applied)} different seeds")
    if not whole:
        say("  nothing to compare yet")
        return 0

    kinds = metric_kinds(spec)
    for metric in sorted(kinds, key=lambda name: name != spec["primary_metric"]):
        label = f"  {'PRIMARY' if metric == spec['primary_metric'] else 'auxiliary'} {metric}"
        if condition := kinds[metric].partition(" if ")[2]:
            known = [(x, y) for x, y in ((pair[first][0][condition][0], pair[second][0][condition][0]) for pair in whole) if None not in (x, y)]
            label += (f" (ONLY where {condition} in both rounds: {sum(x == y == 1 for x, y in known)} of {len(whole)} pairs; {condition} "
                      f"{first} {sum(x for x, _ in known):.0f}/{len(known)}, {second} {sum(y for _, y in known):.0f}/{len(known)})")
        values, reasons = [], collections.Counter()
        for pair in whole:
            (x, why_x), (y, why_y) = pair[first][0][metric], pair[second][0][metric]
            if x is not None and y is not None:
                values.append((x, y))
            else:
                reasons.update({why for why in (why_x, why_y) if why})
        missing = ""
        if reasons:
            missing = f"; {len(whole) - len(values)} pairs left out: " + "; ".join(f"{why} ({count})" for why, count in reasons.items())
        if not values:
            say(f"{label}: no pair has a value{missing}")
            continue
        a, b = zip(*values)
        if kinds[metric] == "binary":
            only_a, only_b, p = paired_binary(a, b)
            say(f"{label}: {sum(a):.0f}/{len(a)} -> {sum(b):.0f}/{len(b)}; only {first} {only_a}, only {second} {only_b}, "
                f"exact paired p = {p:.3g}{missing}")
        else:
            mean, interval = paired_interval(a, b)
            say(f"{label}: mean {statistics.fmean(a):.2f} -> {statistics.fmean(b):.2f}, median {statistics.median(a):.2f} -> "
                f"{statistics.median(b):.2f}, difference {mean:+.2f}"
                + (f" [{interval[0]:+.2f}, {interval[1]:+.2f}]" if interval else "") + missing)
    say("  the auxiliary metrics are many: one of them off zero proves nothing by itself")
    for arm in (first, second):
        timed = [attempt for attempt in attempts[arm] if not attempt["suspended"]]
        if timed:
            middle = {name: statistics.median(attempt[name] or 0 for attempt in timed) for name in ("load_ms", "sim_ms", "cpu_s", "max_rss", "check_s")}
            say(f"  {arm}, medians of {len(timed)} rounds never paused: load {middle['load_ms'] / 1000:.1f} s, "
                f"simulation {middle['sim_ms'] / 1000:.1f} s, CPU {middle['cpu_s']:.1f} s, memory {middle['max_rss'] / (1 << 20):.0f} MiB, "
                f"our checks {middle['check_s']:.2f} s")
    return 0


# ---- the command line ------------------------------------------------------

def default_root():
    if root := os.environ.get("SIMLAB_ROOT"):
        return root
    work = HERE.parents[4] / "work" if len(HERE.parents) > 4 else None
    need(work and work.is_dir(), "where to keep the results: --root <directory> or SIMLAB_ROOT")
    return work / "simlab"


def machine_jobs():
    """This machine's own number of rounds at once, None where it has none. It is no part of a round's conditions."""
    path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "simlab.json"
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    try:
        given = json.loads(text)
    except ValueError as error:
        raise Error(f"{path}: {error}")
    need(isinstance(given, dict) and set(given) == {"jobs"}, f'{path}: {{"jobs": <number>}} and nothing else')
    cores = os.cpu_count() or 1
    need(type(given["jobs"]) is int and 1 <= given["jobs"] <= cores, f"{path}: jobs: from 1 to {cores}, this machine's cores")
    return given["jobs"]


def allowed_jobs(asked):
    limit = machine_jobs()
    need((asked or 1) <= (limit or MAX_JOBS), f"--jobs: from 1 to {limit or MAX_JOBS}")
    return asked or limit or JOBS


def number_between(low, high=None):
    def parse(text):
        value = int(text)
        if value < low or high is not None and value > high:
            raise argparse.ArgumentTypeError(f"from {low} to {high}" if high is not None else f"{low} or more")
        return value
    return parse


def main(argv=None):
    parser = argparse.ArgumentParser(prog="simlab.py", description=__doc__)
    parser.add_argument("--root", help="where the queue and the results are (default: SIMLAB_ROOT, else the workspace's work/simlab)")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("submit", help="check a description and show how many rounds it needs; --yes queues them")
    command.add_argument("spec")
    command.add_argument("--yes", action="store_true")
    command.add_argument("--retry-failed", action="store_true")
    command = commands.add_parser("run", help="run the queue; Ctrl-C is safe")
    command.add_argument("--jobs", type=number_between(1), help="rounds at once (default: this machine's setting, else 3)")
    command = commands.add_parser("status")
    command.add_argument("series", nargs="?")
    commands.add_parser("pause", help="stop the rounds where they are and start no others")
    commands.add_parser("resume")
    command = commands.add_parser("compare")
    command.add_argument("series")
    command = commands.add_parser("audit", help="run finished rounds again and compare how they ended")
    command.add_argument("series")
    command.add_argument("--count", type=number_between(1, 1000), required=True)
    command.add_argument("--jobs", type=number_between(1), help="rounds at once (default: this machine's setting, else 3)")
    options = parser.parse_args(argv)
    lab = None
    try:
        lab = Lab(options.root or default_root())
        if options.command == "submit":
            return submit(lab, options.spec, options.yes, options.retry_failed)
        if options.command == "run":
            return 0 if Dispatcher(lab, allowed_jobs(options.jobs)).work() else 1
        if options.command == "status":
            return status(lab, options.series)
        if options.command == "pause":
            (lab.root / "paused").touch()
            say("paused" if lab.dispatcher_works() else "paused; no dispatcher is running")
            return 0
        if options.command == "resume":
            (lab.root / "paused").unlink(missing_ok=True)
            say("resumed" if lab.dispatcher_works() else "resumed; start the queue with run")
            return 0
        if options.command == "compare":
            return compare(lab, options.series)
        return audit(lab, options.series, options.count, allowed_jobs(options.jobs))
    except (Error, OSError, sqlite3.Error) as error:
        print(f"simlab: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    finally:
        if lab:
            lab.close()


if __name__ == "__main__":
    sys.exit(own(int(sys.argv[2])) if sys.argv[1:2] == ["own"] else main())
