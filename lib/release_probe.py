#!/usr/bin/env python3
"""Release probes: the board checks release state itself, with commands the operator configures
(docs/contract.md, "Releases: probes"). A tag is not a release: each probe says which stage it has
evidence for, for the repo's latest tag (tagged, promoted) and for each environment (pinned, live).

fleet.yaml (the operator's own; nothing in this repo knows a host, a tool or a command):

  releases:
    probes:
      interval_minutes: 60          # 10..1440; every repo is checked this often
      timeout_seconds: 30           # 5..120 per command
      command: {argv: [/abs/path/probe, --flag], env: {PATH: "/home/me/.local/bin:/usr/bin:/bin"}}
                                    # shared: the repo name is appended as the last argument
      commands:                     # per repo, overrides `command`; nothing is appended
        api: {argv: [/abs/path/probe-api]}

A command runs with argv (never a shell), argv[0] an absolute path (never looked up on PATH),
stdin /dev/null, its own process group (killed as a whole on timeout or once it exits; on Linux
`run` and `probe` (main) make their process a child subreaper, so what it left in a session of its
own is killed too, within 2 s; a module importer never sweeps), cwd
$BOARD_HOME/releases/probe-work (0700) and a minimal environment: PATH=/usr/local/bin:/usr/bin:/bin,
HOME (the operator's real home, so a tool's own login config under ~/.config works), LANG and
LC_ALL C.UTF-8, then the configured `env` literals (which may override PATH or HOME; no BOARD_*
name). Nothing else is inherited: no board setting, token or webhook. stdout is capped at 64 KiB;
stderr is read (at most 4 KiB kept, then dropped) and never stored, shown or logged.

It prints one JSON object, checked strictly (an unknown key, a wrong type, an environment that is
not configured, a bad tag or commit rejects the whole result):

  {"repo": "app", "tag": "v1.2.0", "commit": "0123abc", "stage": "promoted",
   "envs": {"prod": {"tag": "v1.1.0", "stage": "pinned"}}, "note": "one line"}

repo must be the probed repo; tag, commit, stage, envs and note are optional; stage needs tag.
The note goes through the done-tickets cleaning (secret guard, defang, 200 characters). A failure
is a fixed code, never the command's text: timeout, exit_<n>, signal, too_large, not_json,
schema:<field>, spawn.

$BOARD_HOME/releases/probes.json (0600) keeps the latest result per repo (no history):
  {last_run_at, running: {since, repos, pid}|null,
   repos: {<repo>: {checked_at, ok, error|null, last_ok: {at, tag, commit, stage, envs, note}|null}}}
A failed check keeps last_ok. $BOARD_HOME/releases/probe-trigger.json {repos, at, by} asks for
a check now (the page's "Check now", POST /api/releases/probe); the looping collector starts
`release_probe.py run` in the background when it exists or when the interval has passed.
One run at a time (releases/probe.lock); a repo checked in the last 5 minutes is not checked again
on demand (429 / exit 3), and a request for a repo already queued or running is merged.

CLI (bin/board):
  board release probe [REPO] [--json]   check now, in the foreground, under the same lock and cooldown
"""
import contextlib
import fcntl
import json
import os
import pwd
import re
import selectors
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import done_tickets  # noqa: E402
import fleet  # noqa: E402
import releases  # noqa: E402

FILE = os.path.join("releases", "probes.json")
TRIGGER = os.path.join("releases", "probe-trigger.json")
RUN_LOCK = os.path.join("releases", "probe.lock")          # held for a whole run
STATE_LOCK = os.path.join("releases", "probe-state.lock")  # short: probes.json / trigger updates
WORK = os.path.join("releases", "probe-work")

INTERVAL_MIN, INTERVAL_DEFAULT, INTERVAL_MAX = 10, 60, 1440
TIMEOUT_MIN, TIMEOUT_DEFAULT, TIMEOUT_MAX = 5, 30, 120
COOLDOWN_MS = 5 * 60 * 1000
OUT_MAX = 64 * 1024
ERR_MAX = 4 * 1024
NOTE_RAW_MAX = 2000
ARGV_MAX, ARG_MAX = 32, 1024
ENV_MAX, ENV_VAL_MAX = 32, 4096
ENV_NAME_RE = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
REPO_STAGES = ("tagged", "promoted")
ENV_STAGES = ("pinned", "live")
STAGES = REPO_STAGES + ENV_STAGES
KEYS = {"repo", "tag", "commit", "stage", "envs", "note"}
ENV_KEYS = {"tag", "stage"}
BASE_PATH = "/usr/local/bin:/usr/bin:/bin"
ERROR_RE = re.compile(r"timeout|signal|too_large|not_json|spawn|exit_[0-9]{1,3}|schema:[a-z_.]{1,40}")


def now_ms():
    return done_tickets.now_ms()


_int = done_tickets._int  # noqa: SLF001


class Bad(ValueError):
    """A probe result that does not pass the schema (the message is the fixed error code)."""


# ------------------------------------------------------------------ config
def _bounded(v, lo, default, hi):
    if isinstance(v, bool) or not isinstance(v, int):
        return default
    return min(max(v, lo), hi)


def _command(spec, where):
    """{argv, env} from a fleet.yaml entry, or None (one stderr line, never the argv or a value)."""
    if not isinstance(spec, dict) or set(spec) - {"argv", "env"}:
        releases._warn(where, "expected {argv: [...], env?: {...}}")  # noqa: SLF001
        return None
    argv = spec.get("argv")
    if (not isinstance(argv, list) or not 1 <= len(argv) <= ARGV_MAX
            or not all(isinstance(a, str) and 0 < len(a) <= ARG_MAX and "\0" not in a for a in argv)):
        releases._warn(where, "argv must be 1-%d non-empty strings" % ARGV_MAX)  # noqa: SLF001
        return None
    if not os.path.isabs(argv[0]):
        releases._warn(where, "argv[0] must be an absolute path (it is never looked up on PATH)")  # noqa: SLF001
        return None
    env = spec.get("env") or {}
    if not isinstance(env, dict) or len(env) > ENV_MAX:
        releases._warn(where, "env must be a mapping of at most %d names" % ENV_MAX)  # noqa: SLF001
        return None
    out = {}
    for k, v in env.items():
        if not isinstance(k, str) or not ENV_NAME_RE.fullmatch(k) or k.startswith("BOARD_"):
            releases._warn(where, "an env name must be UPPER_CASE and not BOARD_*")  # noqa: SLF001
            return None
        if isinstance(v, bool) or not isinstance(v, (str, int)) or len(str(v)) > ENV_VAL_MAX or "\0" in str(v):
            releases._warn(where, "an env value must be a string of at most %d characters" % ENV_VAL_MAX)  # noqa: SLF001
            return None
        out[k] = str(v)
    return {"argv": list(argv), "env": out}


def config(cfg=None, home=None):
    """fleet.yaml releases.probes -> {enabled, interval_minutes, timeout_seconds, repos: {repo:
    {argv, env}}} (the argv already has the repo appended for the shared command). Probed repos: the
    allowlist (releases.repos) with the shared command, or without an allowlist the repos in the
    log; plus every valid per-repo entry. Never raises."""
    cfg = cfg if cfg is not None else fleet.load_fleet()
    rconf = releases.config(cfg)
    r = cfg.get("releases") if isinstance(cfg.get("releases"), dict) else {}
    p = r.get("probes")
    off = {"enabled": False, "interval_minutes": INTERVAL_DEFAULT, "timeout_seconds": TIMEOUT_DEFAULT, "repos": {}}
    if p is None:
        return off
    if not isinstance(p, dict):
        releases._warn("releases.probes", "expected a mapping")  # noqa: SLF001
        return off
    out = dict(off, interval_minutes=_bounded(p.get("interval_minutes"), INTERVAL_MIN, INTERVAL_DEFAULT, INTERVAL_MAX),
               timeout_seconds=_bounded(p.get("timeout_seconds"), TIMEOUT_MIN, TIMEOUT_DEFAULT, TIMEOUT_MAX))
    shared = _command(p["command"], "releases.probes.command") if p.get("command") is not None else None
    per = {}
    raw = p.get("commands") if isinstance(p.get("commands"), dict) else {}
    for name, spec in raw.items():
        try:
            releases.check_repo(name, rconf)
        except releases.Bad:
            releases._warn("releases.probes.commands", "a repo that is not a valid or allowlisted name")  # noqa: SLF001
            continue
        c = _command(spec, "releases.probes.commands.%s" % name)
        if c:
            per[name] = c
    names = list(rconf["repos"])
    if not names and shared and home:
        names = sorted({x["repo"] for x in releases.cached(home)})
    repos = {}
    for name in names + [n for n in per if n not in names]:
        if name in per:
            repos[name] = per[name]
        elif shared:
            repos[name] = {"argv": shared["argv"] + [name], "env": shared["env"]}
    out["repos"] = repos
    out["enabled"] = bool(repos)
    return out


# ------------------------------------------------------------------ files
def _p(home, rel):
    return os.path.join(home, rel)


def _dir(home):
    os.makedirs(os.path.join(home, "releases"), mode=0o700, exist_ok=True)


def _read(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path, data):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def _state_lock(home, timeout_s=5.0):
    _dir(home)
    fd = os.open(_p(home, STATE_LOCK), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        end = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise releases.Busy("the probe state is busy; try again") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def _try_run_lock(home, wait_s=0.0):
    """The run lock's fd when it was free (held until closed), else None. wait_s: keep trying that
    long (running() takes the lock for an instant, so a run that meets it tries again)."""
    _dir(home)
    fd = os.open(_p(home, RUN_LOCK), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    end = time.monotonic() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= end:
                os.close(fd)
                return None
            time.sleep(0.02)


def running(home):
    """Is a run holding the lock now?"""
    if not os.path.exists(_p(home, RUN_LOCK)):
        return False
    fd = _try_run_lock(home)
    if fd is None:
        return True
    os.close(fd)
    return False


def load(home):
    d = _read(_p(home, FILE))
    repos = d.get("repos") if isinstance(d.get("repos"), dict) else {}
    run = d.get("running") if isinstance(d.get("running"), dict) else None
    return {"last_run_at": _int(d.get("last_run_at")) or None, "running": run,
            "repos": {k: v for k, v in repos.items() if isinstance(v, dict) and releases.REPO_RE.fullmatch(str(k))}}


def trigger(home):
    """The queued request: {repos: [..], at, by} or None."""
    d = _read(_p(home, TRIGGER))
    reps = d.get("repos")
    if not isinstance(reps, list):
        return None
    return {"repos": [x for x in reps if isinstance(x, str) and releases.REPO_RE.fullmatch(x)],
            "at": _int(d.get("at")), "by": d.get("by") if isinstance(d.get("by"), str) else None}


# ------------------------------------------------------------------ validation
def _pairs(items):
    out = {}
    for k, v in items:
        if k in out:
            raise Bad("schema:duplicate_key")
        out[k] = v
    return out


def _no_const(_):
    raise Bad("not_json")


def parse(raw, repo, environments):
    """The probe's stdout (bytes) -> the stored result, or Bad(code)."""
    if len(raw) > OUT_MAX:
        raise Bad("too_large")
    try:
        text = raw.decode("utf-8")
        d = json.loads(text, object_pairs_hook=_pairs, parse_constant=_no_const)
    except Bad:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Bad("not_json") from None
    if not isinstance(d, dict):
        raise Bad("schema:object")
    extra = set(d) - KEYS
    if extra:
        raise Bad("schema:keys")
    if d.get("repo") != repo:
        raise Bad("schema:repo")
    tag, commit, stage = d.get("tag"), d.get("commit"), d.get("stage")
    if tag is not None and not (isinstance(tag, str) and releases.TAG_RE.fullmatch(tag)):
        raise Bad("schema:tag")
    if commit is not None and not (isinstance(commit, str) and releases.COMMIT_RE.fullmatch(commit)):
        raise Bad("schema:commit")
    if stage is not None and stage not in REPO_STAGES:
        raise Bad("schema:stage")
    if stage is not None and tag is None:
        raise Bad("schema:stage")
    envs_in = d.get("envs")
    envs = {}
    if envs_in is not None:
        if not isinstance(envs_in, dict) or len(envs_in) > releases.MAX_ENVS:
            raise Bad("schema:envs")
        for e, x in envs_in.items():
            if e not in environments:
                raise Bad("schema:envs")
            if not isinstance(x, dict) or set(x) != ENV_KEYS:
                raise Bad("schema:envs.keys")
            if not (isinstance(x["tag"], str) and releases.TAG_RE.fullmatch(x["tag"])):
                raise Bad("schema:envs.tag")
            if x["stage"] not in ENV_STAGES:
                raise Bad("schema:envs.stage")
            envs[e] = {"tag": x["tag"], "stage": x["stage"]}
    note = d.get("note")
    if note is not None and not (isinstance(note, str) and len(note) <= NOTE_RAW_MAX):
        raise Bad("schema:note")
    return {"tag": tag, "commit": commit.lower() if commit else None, "stage": stage,
            "envs": {e: envs[e] for e in environments if e in envs},
            "note": done_tickets.clean(note) or None if note else None}


# ------------------------------------------------------------------ running one
def home_dir():
    """The operator's real home (a tool's own login config lives there)."""
    h = os.environ.get("HOME")
    if h and os.path.isabs(h):
        return h
    try:
        return pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return "/"


def child_env(cmd):
    env = {"PATH": BASE_PATH, "HOME": home_dir(), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
    env.update(cmd.get("env") or {})
    return env


def _kill(pgid):
    """SIGKILL a probe's process group. Only called while its leader is not reaped yet (alive or a
    zombie), so the group id can not have been recycled."""
    with contextlib.suppress(OSError):
        os.killpg(pgid, signal.SIGKILL)


_SUBREAPER = []     # [ok] once enable_reaper() ran: only main() (run, probe) calls it


def enable_reaper():
    """Linux, best effort: make this process the child subreaper (prctl PR_SET_CHILD_SUBREAPER), so
    whatever a probe leaves behind, even in a session of its own (setsid), is reparented here and
    swept after the probe (_sweep). Called only by main() for `run` and `probe` (short-lived
    processes of their own); a process that merely imports this module (board-serve, the
    collector, tests) never becomes a subreaper and never sweeps. Elsewhere nothing happens; the
    group kill still applies."""
    if _SUBREAPER:
        return _SUBREAPER[0]
    ok = False
    if sys.platform.startswith("linux"):
        try:
            import ctypes  # noqa: PLC0415
            libc = ctypes.CDLL(None, use_errno=True)
            ok = libc.prctl(36, 1, 0, 0, 0) == 0   # PR_SET_CHILD_SUBREAPER
        except (OSError, AttributeError):
            ok = False
    _SUBREAPER.append(ok)
    return ok


def _reaping():
    return bool(_SUBREAPER and _SUBREAPER[0])


def _procs():
    """[(pid, ppid, pgrp)] from /proc (empty where there is none)."""
    out = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for n in names:
        if not n.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % n, "rb") as fh:
                st = fh.read().decode("ascii", "replace")
        except OSError:
            continue
        rest = st.rsplit(")", 1)[-1].split()
        if len(rest) > 2 and rest[1].isdigit() and rest[2].isdigit():
            out.append((int(n), int(rest[1]), int(rest[2])))
    return out


def _children():
    """The pids whose parent is this process."""
    me = os.getpid()
    return {pid for pid, ppid, _ in _procs() if ppid == me}


SWEEP_S = 2.0       # the whole sweep after one probe, then it gives up (a child stuck in D state)
REAP_S = 5.0        # how long the leader may take to be reaped after its group was killed


def _sweep(before, pgid, budget=None):
    """Kill and reap what a probe left behind: children of this process that were not children
    before it started (reparented here, setsid included; each is our own unreaped child when it is
    killed, so its pid can not have been recycled; its own children come to us next), while waiting
    for any process still in the probe's group to go. Bounded: at most `budget` seconds in all,
    WNOHANG only, so nothing can hold the run lock forever."""
    end = time.monotonic() + (SWEEP_S if budget is None else budget)
    me = os.getpid()
    while True:
        procs = _procs()
        left = {pid for pid, ppid, _ in procs if ppid == me} - before
        group = [pid for pid, _, pg in procs if pg == pgid and pid not in left]
        if not left and not group:
            return True
        for pid in left:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
            with contextlib.suppress(OSError):
                os.waitpid(pid, os.WNOHANG)
        if time.monotonic() >= end:
            return False
        time.sleep(0.02)


def _exited(proc):
    """Has the leader exited? Without reaping it (waitid WNOWAIT), so its pid and group id stay
    ours until _kill and proc.wait()."""
    if not hasattr(os, "waitid"):
        return proc.poll() is not None
    try:
        return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    except ChildProcessError:
        return True


GRACE_S = 1.0      # after the leader exits: how long its pipes may stay open (a process it left)


def execute(home, cmd, timeout_s):
    """Run one command. Returns (stdout bytes, None) or (None, error code)."""
    work = _p(home, WORK)
    os.makedirs(work, mode=0o700, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(work, 0o700)
    reaper = _reaping()
    before = _children() if reaper else set()
    try:
        proc = subprocess.Popen(cmd["argv"], cwd=work, env=child_env(cmd), stdin=subprocess.DEVNULL,  # noqa: S603
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, close_fds=True)
    except (OSError, ValueError):
        return None, "spawn"
    out, error, rc, reaped = bytearray(), None, None, False
    deadline = time.monotonic() + timeout_s
    grace_end = None

    def finish():   # the leader has exited (or must go): kill its group, then reap it
        nonlocal rc, reaped
        if not reaped:
            _kill(proc.pid)
            reaped = True
            try:
                rc = proc.wait(timeout=REAP_S)
            except subprocess.TimeoutExpired:
                rc = None       # stuck (D state): given up, reported as "signal" (or the timeout)
            if reaper:
                _sweep(before, proc.pid)

    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ, "out")
    sel.register(proc.stderr, selectors.EVENT_READ, "err")
    try:
        while sel.get_map():
            now = time.monotonic()
            if grace_end is None and now >= deadline:
                error = "timeout"
                break
            if grace_end is not None and now >= grace_end:
                break           # something it left holds a pipe: use what was read
            if not reaped and _exited(proc):
                finish()
                grace_end = time.monotonic() + GRACE_S
            limit = grace_end if grace_end is not None else deadline
            for key, _ in sel.select(timeout=max(0.0, min(limit - time.monotonic(), 0.2))):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    sel.unregister(key.fileobj)
                    continue
                if key.data == "out":
                    out += chunk
                    if len(out) > OUT_MAX:
                        error = "too_large"
                        break
                # stderr: drained and dropped, never kept or shown
            if error:
                break
        while not error and not reaped:   # both pipes closed: wait for the exit within the timeout
            if _exited(proc):
                finish()
            elif time.monotonic() >= deadline:
                error = "timeout"
            else:
                time.sleep(0.05)
    finally:
        sel.close()
        finish()        # the whole group, and (Linux) whatever it left in a session of its own
        for fh in (proc.stdout, proc.stderr):
            with contextlib.suppress(OSError):
                fh.close()
    if error:
        return None, error
    if rc is None or rc < 0:
        return None, "signal"
    if rc != 0:
        return None, "exit_%d" % min(rc, 255)
    return bytes(out), None


def probe_one(home, repo, cmd, timeout_s, environments, now=None):
    """Run and validate one probe. Returns the entry stored for the repo (without last_ok)."""
    raw, err = execute(home, cmd, timeout_s)
    at = now_ms() if now is None else now
    if err is None:
        try:
            return {"checked_at": at, "ok": True, "error": None, "result": parse(raw, repo, environments)}
        except Bad as exc:
            err = str(exc)
    return {"checked_at": at, "ok": False, "error": err if ERROR_RE.fullmatch(err) else "schema:other", "result": None}


def _store(home, repo, res, conf_repos):
    with _state_lock(home):
        doc = load(home)
        prev = doc["repos"].get(repo) or {}
        ent = {"checked_at": res["checked_at"], "ok": res["ok"], "error": res["error"],
               "last_ok": dict(res["result"], at=res["checked_at"]) if res["ok"] else prev.get("last_ok")}
        doc["repos"][repo] = ent
        doc["repos"] = {k: v for k, v in doc["repos"].items() if k in conf_repos}
        _write(_p(home, FILE), doc)
    _audit(home, {"action": "probe", "repo": repo, "ok": res["ok"], **({"error": res["error"]} if res["error"] else {})})
    return ent


def _audit(home, ev):
    ev = dict({"ts": now_ms(), "type": "release"}, **ev)
    try:
        with open(os.path.join(home, "events.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ scheduling
def due(home, cfg=None, now=None):
    """Cheap, for the collector: should a background run start now?"""
    pc = config(cfg, home)
    if not pc["enabled"]:
        return False
    if running(home):
        return False
    if trigger(home) is not None:
        return True
    now = now_ms() if now is None else now
    last = load(home)["last_run_at"]
    return not last or now - last >= pc["interval_minutes"] * 60000


def spawn(home):
    try:
        subprocess.Popen([sys.executable, os.path.realpath(__file__), "run"],  # noqa: S603
                         env=dict(os.environ, BOARD_HOME=home), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except OSError:
        return False


def run(home, cfg=None, only=None, scheduled=None, by=None, on_result=None):
    """One run under the run lock. only: the repos to check (None: decided here from the trigger
    and the interval). Returns {repo: entry} or None when another run holds the lock."""
    cfg = cfg if cfg is not None else fleet.load_fleet()
    pc = config(cfg, home)
    envs = releases.config(cfg)["environments"]
    fd = _try_run_lock(home, wait_s=0.25)
    if fd is None:
        return None
    try:
        now = now_ms()
        with _state_lock(home):
            doc = load(home)
            if only is None:
                trig = trigger(home)
                if scheduled is None:
                    last = doc["last_run_at"]
                    scheduled = not last or now - last >= pc["interval_minutes"] * 60000
                todo = list(pc["repos"]) if scheduled else [r for r in pc["repos"] if trig and r in trig["repos"]]
                if trig is not None:
                    with contextlib.suppress(OSError):
                        os.unlink(_p(home, TRIGGER))
                if scheduled:
                    doc["last_run_at"] = now
            else:
                todo = [r for r in only if r in pc["repos"]]
            doc["running"] = {"since": now, "repos": todo, "pid": os.getpid()} if todo else None
            _write(_p(home, FILE), doc)
        out = {}
        try:
            for repo in todo:
                res = probe_one(home, repo, pc["repos"][repo], pc["timeout_seconds"], envs)
                out[repo] = _store(home, repo, res, pc["repos"])
                if on_result:
                    on_result(repo, out[repo])
        finally:
            with _state_lock(home):
                doc = load(home)
                doc["running"] = None
                _write(_p(home, FILE), doc)
        return out
    finally:
        os.close(fd)


# ------------------------------------------------------------------ on demand
class Cooling(Exception):
    def __init__(self, retry_ms):
        super().__init__("cooldown")
        self.retry_ms = retry_ms


def _busy_repos(home, doc):
    run_ = doc.get("running") if running(home) else None
    trig = trigger(home)
    return set((run_ or {}).get("repos") or []) | set((trig or {}).get("repos") or [])


def cooldown_until(doc, repo):
    at = _int(((doc["repos"].get(repo) or {}).get("checked_at")))
    return at + COOLDOWN_MS if at else 0


def request(home, repo, by, cfg=None, now=None):
    """Queue a check now (the page's "Check now"): repo None = every configured repo. Returns
    {status: queued|already_queued, repos, skipped}; raises releases.Bad (not configured, unknown
    repo) or Cooling(retry_ms) when every asked repo was checked in the last 5 minutes."""
    pc = config(cfg, home)
    if not pc["enabled"]:
        raise releases.Bad("not_configured")
    if repo is not None and repo not in pc["repos"]:
        raise releases.Bad("unknown_repo")
    now = now_ms() if now is None else now
    asked = [repo] if repo else list(pc["repos"])
    with _state_lock(home):
        doc = load(home)
        busy = _busy_repos(home, doc)
        merged = [r for r in asked if r in busy]
        cooling = {r: cooldown_until(doc, r) for r in asked if r not in busy and cooldown_until(doc, r) > now}
        new = [r for r in asked if r not in busy and r not in cooling]
        if not new and not merged:
            raise Cooling(min(cooling.values()) - now)
        if new:
            trig = trigger(home) or {"repos": []}
            reps = trig["repos"] + [r for r in new if r not in trig["repos"]]
            _write(_p(home, TRIGGER), {"repos": reps, "at": now, "by": by})
    _audit(home, {"action": "probe-request", "repos": new or merged, "by": by,
                  "result": "queued" if new else "already_queued"})
    return {"status": "queued" if new else "already_queued", "repos": new or merged, "skipped": sorted(cooling)}


# ------------------------------------------------------------------ views
def view(home, cfg=None, now=None):
    """GET /api/releases additions: ({repo: probe entry}, the panel block)."""
    pc = config(cfg, home)
    doc = load(home)
    now = now_ms() if now is None else now
    run_ = doc["running"] if doc["running"] and running(home) else None
    trig = trigger(home)
    per = {r: doc["repos"].get(r) for r in pc["repos"]}
    block = {"enabled": pc["enabled"], "interval_minutes": pc["interval_minutes"], "last_run_at": doc["last_run_at"],
             "running": sorted((run_ or {}).get("repos") or []), "queued": sorted((trig or {}).get("repos") or []),
             "repos": sorted(pc["repos"]),
             "cooldown_until": {r: cooldown_until(doc, r) for r in pc["repos"] if cooldown_until(doc, r) > now}}
    return per, block


def _pick(rep, probe, stale):
    """One cell: the probe's evidence unless a newer report names another tag. stale: the last
    check failed, so the probe's part is its last good result."""
    if probe and probe.get("tag"):
        if rep and _int(rep.get("at")) > _int(probe.get("at")) and rep.get("tag") != probe.get("tag"):
            return {"tag": rep["tag"], "stage": None, "source": "reported", "at": rep.get("at"),
                    "probe_tag": probe["tag"], "probe_stage": probe.get("stage")}
        return {"tag": probe["tag"], "stage": probe.get("stage"), "source": "probe", "at": probe.get("at"),
                "stale": stale, "reported_tag": rep.get("tag") if rep and rep.get("tag") != probe["tag"] else None}
    if rep:
        return {"tag": rep.get("tag"), "stage": None, "source": "reported", "at": rep.get("at")}
    return None


def merge(out, per, environments):
    """Add `probe` and `state` ({latest, envs: {e: cell}}) to each current() row, and an empty row
    for each probed repo that has no row yet (no allowlist and nothing reported: it is probed, so it
    is shown). Only when probes are configured (per: the repos with a probe)."""
    have = {row["repo"] for row in out.get("repos") or []}
    for repo in sorted(r for r in per if r not in have):
        out.setdefault("repos", []).append({"repo": repo, "latest": None, "envs": {}})
    for row in out.get("repos") or []:
        ent = per.get(row["repo"]) if per else None
        row["probe"] = ent
        ok = (ent or {}).get("last_ok") or None
        stale = bool(ent) and ent.get("ok") is False
        latest_p = {"tag": ok.get("tag"), "stage": ok.get("stage"), "at": ok.get("at")} if ok and ok.get("tag") else None
        cells = {"latest": _pick(row.get("latest"), latest_p, stale), "envs": {}}
        for e in environments:
            pe = ((ok or {}).get("envs") or {}).get(e)
            c = _pick((row.get("envs") or {}).get(e), dict(pe, at=ok.get("at")) if pe else None, stale)
            if c:
                cells["envs"][e] = c
        row["state"] = cells
    return out


def summary(home, cfg=None):
    """For the state summary: counts and times only, never a name, tag or error text."""
    pc = config(cfg, home)
    if not pc["enabled"]:
        return {"enabled": False, "checked_at": None, "errors": 0, "running": 0, "queued": 0}
    doc = load(home)
    ents = [doc["repos"].get(r) or {} for r in pc["repos"]]
    run_ = doc["running"] if doc["running"] and running(home) else None
    trig = trigger(home)
    return {"enabled": True, "checked_at": max([_int(e.get("checked_at")) for e in ents] or [0]) or None,
            "errors": sum(1 for e in ents if e and e.get("ok") is False),
            "running": len((run_ or {}).get("repos") or []), "queued": len((trig or {}).get("repos") or [])}


# ------------------------------------------------------------------ CLI
USAGE = """usage: board release probe [REPO] [--json]

  Checks release state now with the commands configured in fleet.yaml releases.probes, in the
  foreground, under the same lock and 5-minute cooldown as the board's "Check now". Prints, per
  repo, the stage and tag it has evidence for and each environment's, or the error code.
  Exit codes: 0 checked (a failed probe still exits 0: see its error), 1 a run is already going,
  2 usage or not configured or an unknown repo, 3 every asked repo was checked in the last 5 minutes."""


def _fmt(repo, ent):
    when = releases._when  # noqa: SLF001
    if not ent:
        return "%s  (not checked yet)" % repo
    ok = ent.get("last_ok") or {}

    def body(x):
        bits = []
        if x.get("tag"):
            bits.append("%s %s" % (x.get("stage") or "seen", x["tag"]))
        envs = ", ".join("%s: %s %s" % (e, v["stage"], v["tag"]) for e, v in (x.get("envs") or {}).items())
        if envs:
            bits.append(envs)
        return "  ".join(bits) or "(nothing reported)"
    if ent.get("ok"):
        return "%s  %s  (checked %s)" % (repo, body(ok), when(ent.get("checked_at")))
    line = "%s  FAILED %s  (checked %s)" % (repo, ent.get("error"), when(ent.get("checked_at")))
    if ok:
        line += "\n    last good %s: %s" % (when(ok.get("at")), body(ok))
    return line


def cli(args):
    if args[:1] in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    js = "--json" in args
    pos = [a for a in args if a != "--json"]
    if len(pos) > 1 or any(a.startswith("-") for a in pos):
        sys.stderr.write(USAGE.split("\n\n", 1)[0] + "\n")
        return 2
    home = fleet.ensure_home()
    cfg = fleet.load_fleet()
    pc = config(cfg, home)
    if not pc["enabled"]:
        sys.stderr.write("board release probe: no probes are configured (fleet.yaml releases.probes)\n")
        return 2
    repo = pos[0] if pos else None
    if repo is not None and repo not in pc["repos"]:
        sys.stderr.write("board release probe: %s has no probe configured\n" % fleet.safe_text(repo)[:64])
        return 2
    now = now_ms()
    doc = load(home)
    asked = [repo] if repo else list(pc["repos"])
    todo = [r for r in asked if cooldown_until(doc, r) <= now]
    if not todo:
        wait = max(1, (min(cooldown_until(doc, r) for r in asked) - now + 59999) // 60000)
        sys.stderr.write("board release probe: checked in the last 5 minutes; try again in %d min\n" % wait)
        if not js:
            for r in asked:
                print(fleet.safe_text(_fmt(r, doc["repos"].get(r))))
        return 3
    res = run(home, cfg, only=todo,
              on_result=None if js else (lambda r, e: print(fleet.safe_text(_fmt(r, e)), flush=True)))
    if res is None:
        sys.stderr.write("board release probe: a probe run is already going; try again shortly\n")
        return 1
    if js:
        print(json.dumps({"checked": res, "skipped": [r for r in asked if r not in todo]}, ensure_ascii=False, indent=1))
    else:
        for r in asked:
            if r not in todo:
                print(fleet.safe_text("%s  (skipped: checked in the last 5 minutes)" % r))
    return 0


def main(argv):
    args = argv[1:]
    if args[:1] == ["run"]:          # the collector's background run
        enable_reaper()
        home = fleet.ensure_home()
        try:
            run(home)
        except (OSError, releases.Bad):
            return 1
        return 0
    if args[:1] == ["probe"]:
        enable_reaper()
        return cli(args[1:])
    print(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
