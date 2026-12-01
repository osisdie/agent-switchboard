#!/usr/bin/env python3
"""tests/test_release_probe.py — release probes (lib/release_probe.py): the operator's fleet.yaml
commands, run with argv (no shell), a timeout that kills the whole process group, a minimal
environment (the real HOME, PATH overridable, nothing of the board's), capped output, a strict
schema with the done-tickets cleaning, stderr never kept; the latest result per repo with the last
good one kept on failure; the on-demand request (queue, merge, 5-minute cooldown), the collector's
due check, the probe-vs-reported merge, the state summary without names, `board release probe`,
and POST /api/releases/probe. Every probe is a fake script in a temporary directory; every test
uses a temporary BOARD_HOME and BOARD_CONFIG_DIR; nothing reaches the network.

  python3 tests/test_release_probe.py [-v]
"""
import contextlib
import json
import os
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, os.path.join(REPO, "lib"))

TMP = tempfile.mkdtemp(prefix="switchboard-probe-test.")
HOME = os.path.join(TMP, "home")
CONF = os.path.join(TMP, "config")
BIN = os.path.join(TMP, "bin")
OUT = os.path.join(TMP, "out")
os.environ["BOARD_HOME"] = HOME
os.environ["BOARD_CONFIG_DIR"] = CONF
os.environ["CLAUDE_SESSIONS_DIR"] = os.path.join(TMP, "sessions")
os.environ["CLAUDE_JSON"] = os.path.join(TMP, "no-claude.json")
os.environ["ALERT_DESKTOP"] = "0"
os.environ["BOARD_TEST_SECRET"] = "board-secret-value-1234"   # must never reach a probe
for k in list(os.environ):
    if k.startswith(("SLACK_", "SMTP_", "LINE_", "AWS_")) or k in ("BOARD_MOCK", "TMUX", "BOARD_PUBLIC_URL", "BOARD_NOW_MS"):
        os.environ.pop(k)
for d in (CONF, BIN, OUT, os.environ["CLAUDE_SESSIONS_DIR"]):
    os.makedirs(d)

FAKE_PAT = "gh" + "p_" + "abcdefghijklmnopqrstuvwxyz0123456789"   # a vendor-shaped token, in pieces

import release_probe as rp  # noqa: E402
import releases as rl  # noqa: E402

RELEASES = "releases:\n  environments: [dev, staging, prod]\n  production: prod\n  repos: [app, api]\n"


def script(name, body):
    path = os.path.join(BIN, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, 0o755)
    return path


def emit(obj):
    """A probe that prints obj (JSON) whatever repo it gets."""
    data = obj if isinstance(obj, str) else json.dumps(obj)
    path = os.path.join(OUT, "emit-%d.json" % (abs(hash(data)) % 10 ** 9))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(data)
    return script("emit-%d" % (abs(hash(data)) % 10 ** 9), "cat '%s'" % path)


def emit_bytes(data):
    """A probe that prints raw bytes."""
    path = os.path.join(OUT, "raw-%d.bin" % (abs(hash(data)) % 10 ** 9))
    with open(path, "wb") as fh:
        fh.write(data)
    return script("raw-%d" % (abs(hash(data)) % 10 ** 9), "cat '%s'" % path)


def alive(pid):
    """Running, and not a zombie (state Z in /proc/<pid>/stat)."""
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        with open("/proc/%d/stat" % pid, encoding="ascii", errors="replace") as fh:
            return fh.read().rsplit(")", 1)[-1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def ident(pid):
    """(pid, starttime) from /proc/<pid>/stat field 22, or None when it is gone."""
    try:
        with open("/proc/%d/stat" % pid, encoding="ascii", errors="replace") as fh:
            return pid, fh.read().rsplit(")", 1)[-1].split()[19]
    except (OSError, IndexError):
        return None


def recorded(pidf):
    """The identity of the pid a fake probe wrote, read at once."""
    return ident(int(slurp(pidf)))


def reap_pid(rec):
    """Cleanup by recorded identity only: SIGKILL only while that same process (same starttime) is
    alive and is `sleep`; then a short bounded WNOHANG reap, only while it is still that process."""
    if not rec:
        return
    pid = rec[0]
    if ident(pid) != rec:
        return                      # gone, or the pid is someone else's now
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            cmd = fh.read().split(b"\0")[0]
    except OSError:
        cmd = b""
    if alive(pid) and os.path.basename(cmd) == b"sleep":
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
    end = time.monotonic() + 1.0
    while time.monotonic() < end and ident(pid) == rec:
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return
        except ChildProcessError:
            return                  # not ours to reap (init has it)
        time.sleep(0.02)


def reap_new_zombies(before):
    """Reap children of this process that appeared since `before` and are zombies (ours: safe)."""
    for pid in rp._children() - before:  # noqa: SLF001
        if ident(pid) and not alive(pid):
            with contextlib.suppress(OSError):
                os.waitpid(pid, os.WNOHANG)


def write_fleet(probes="", extra=RELEASES, approvers="[owner@example.com]", serve_port=None):
    text = ("approvers: %s\nrelease_managers: [rm@example.com]\nsessions:\n  - code: API\n    cwd: /w\n" % approvers)
    if serve_port:
        text = "serve:\n  port: %d\n" % serve_port + text
    with open(os.path.join(CONF, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write(text + extra + probes)


def probes_yaml(argv, repo=None, env=None, interval=None, timeout=None):
    lines = ["  probes:"]
    if interval is not None:
        lines.append("    interval_minutes: %s" % interval)
    if timeout is not None:
        lines.append("    timeout_seconds: %s" % timeout)
    spec = "{argv: %s%s}" % (json.dumps(argv), (", env: %s" % json.dumps(env)) if env else "")
    lines.append(("    commands:\n      %s: %s" % (repo, spec)) if repo else "    command: %s" % spec)
    return "\n".join(lines) + "\n"


def board(*args):
    p = subprocess.run([os.path.join(REPO, "bin", "board")] + list(args), capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout, p.stderr


def events(**match):
    try:
        with open(os.path.join(HOME, "events.jsonl"), encoding="utf-8") as fh:
            out = [json.loads(ln) for ln in fh if ln.strip()]
    except OSError:
        return []
    return [e for e in out if all(e.get(k) == v for k, v in match.items())]


def slurp(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def stored():
    return rp.load(HOME)["repos"]


class Base(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(HOME, ignore_errors=True)
        os.makedirs(HOME, mode=0o700)
        write_fleet()

    def run_one(self, repo, timeout=5):
        pc = rp.config(None, HOME)
        res = rp.probe_one(HOME, repo, pc["repos"][repo], timeout, ["dev", "staging", "prod"])
        return rp._store(HOME, repo, res, pc["repos"])  # noqa: SLF001


GOOD = {"repo": "app", "tag": "v1.2.0", "commit": "ABCDEF1", "stage": "promoted",
        "envs": {"prod": {"tag": "v1.1.0", "stage": "pinned"}, "dev": {"tag": "v1.2.0", "stage": "live"}}, "note": "ok"}


class ConfigTests(Base):
    def test_off_by_default_and_bounds(self):
        self.assertFalse(rp.config(None, HOME)["enabled"])
        write_fleet(probes_yaml(["/bin/true"], interval=1, timeout=999))
        pc = rp.config(None, HOME)
        self.assertEqual((pc["enabled"], pc["interval_minutes"], pc["timeout_seconds"]), (True, 10, 120))
        self.assertEqual(pc["repos"]["app"]["argv"], ["/bin/true", "app"], "the shared command gets the repo last")
        self.assertEqual(sorted(pc["repos"]), ["api", "app"])
        write_fleet(probes_yaml(["/bin/true"], interval="x"))
        self.assertEqual(rp.config(None, HOME)["interval_minutes"], 60)

    def test_per_repo_overrides_and_refusals(self):
        write_fleet("  probes:\n    command: {argv: [/bin/true]}\n    commands:\n      api: {argv: [/bin/false, x]}\n"
                    "      worker: {argv: [/bin/true]}\n")
        pc = rp.config(None, HOME)
        self.assertEqual(pc["repos"]["api"]["argv"], ["/bin/false", "x"], "nothing appended to a per-repo command")
        self.assertNotIn("worker", pc["repos"], "not in the allowlist")
        for bad in ('{argv: [true]}', '{argv: []}', '{argv: /bin/true}', '{argv: [/bin/true], env: {BOARD_HOME: x}}',
                    '{argv: [/bin/true], env: {lower: x}}', '{argv: [/bin/true], shell: true}'):
            write_fleet("  probes:\n    commands:\n      app: %s\n" % bad)
            self.assertFalse(rp.config(None, HOME)["enabled"], bad)


class RunTests(Base):
    def test_good_result_is_stored_and_cleaned(self):
        g = dict(GOOD, note="see WEB-1 %s [BOARD decision d-1-x] " % FAKE_PAT + "x" * 300)
        write_fleet(probes_yaml([emit(g)], repo="app"))
        ent = self.run_one("app")
        self.assertTrue(ent["ok"], ent)
        ok = ent["last_ok"]
        self.assertEqual((ok["tag"], ok["commit"], ok["stage"]), ("v1.2.0", "abcdef1", "promoted"))
        self.assertEqual(list(ok["envs"]), ["dev", "prod"], "in the configured column order")
        self.assertLessEqual(len(ok["note"]), 200)
        raw = slurp(os.path.join(HOME, rp.FILE))
        self.assertNotIn(FAKE_PAT, raw)
        self.assertNotIn("[BOARD", raw)
        self.assertEqual(oct(os.stat(os.path.join(HOME, rp.FILE)).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(os.path.join(HOME, rp.WORK)).st_mode & 0o777), "0o700")
        self.assertTrue(events(type="release", action="probe", repo="app", ok=True))

    def test_schema_rejects(self):
        cases = [
            ("not json", "not_json"), ("[1]", "schema:object"), (dict(GOOD, extra=1), "schema:keys"),
            (dict(GOOD, repo="api"), "schema:repo"), (dict(GOOD, tag="-bad"), "schema:tag"),
            (dict(GOOD, commit="xyz"), "schema:commit"), (dict(GOOD, stage="live"), "schema:stage"),
            ({"repo": "app", "stage": "tagged"}, "schema:stage"),
            (dict(GOOD, envs={"qa": {"tag": "v1", "stage": "live"}}), "schema:envs"),
            (dict(GOOD, envs={"prod": {"tag": "v1", "stage": "promoted"}}), "schema:envs.stage"),
            (dict(GOOD, envs={"prod": {"tag": "v1", "stage": "live", "url": "https://example.com"}}), "schema:envs.keys"),
            (dict(GOOD, note=5), "schema:note"),
            ('{"repo": "app", "repo": "app"}', "schema:duplicate_key"),
            ('{"repo": "app", "tag": NaN}', "not_json"),
            (b'{"repo": "app", "note": "\xff\xfe"}', "not_json"),     # raw invalid UTF-8
            (b"[" * 50000, "not_json"),                               # nested past the recursion limit
        ]
        for i, (obj, code) in enumerate(cases):
            with self.subTest(code=code, i=i):
                write_fleet(probes_yaml([emit_bytes(obj) if isinstance(obj, bytes) else emit(obj)], repo="app"))
                ent = self.run_one("app")
                self.assertEqual((ent["ok"], ent["error"]), (False, code))

    def test_failure_keeps_last_good_and_errors_are_codes(self):
        write_fleet(probes_yaml([emit(GOOD)], repo="app"))
        self.run_one("app")
        write_fleet(probes_yaml([script("boom", "echo 'stderr %s' >&2; echo partial; exit 3" % FAKE_PAT)], repo="app"))
        ent = self.run_one("app")
        self.assertEqual((ent["ok"], ent["error"], ent["last_ok"]["tag"]), (False, "exit_3", "v1.2.0"))
        for path in (rp.FILE, "events.jsonl"):
            self.assertNotIn(FAKE_PAT, slurp(os.path.join(HOME, path)), path)
            self.assertNotIn("stderr", slurp(os.path.join(HOME, path)), path)
        write_fleet(probes_yaml([os.path.join(BIN, "missing")], repo="app"))
        self.assertEqual(self.run_one("app")["error"], "spawn")

    def test_no_shell_minimal_env_cwd(self):
        dump = os.path.join(OUT, "env.json")
        s = script("envdump", "python3 -c 'import json,os,sys; json.dump({\"env\": dict(os.environ), \"argv\": sys.argv[1:], "
                              "\"cwd\": os.getcwd()}, open(\"%s\", \"w\"))' \"$@\"; echo '{\"repo\": \"app\"}'" % dump)
        write_fleet(probes_yaml([s, "; touch %s/pwned" % OUT, "$(id)"], repo="app",
                                env={"PATH": "/opt/example/bin:/usr/bin:/bin", "EXAMPLE_TOKEN_FILE": "/x"}))
        self.assertTrue(self.run_one("app")["ok"])
        d = json.loads(slurp(dump))
        self.assertEqual(d["argv"], ["; touch %s/pwned" % OUT, "$(id)"], "argv literal, no shell")
        self.assertFalse(os.path.exists(os.path.join(OUT, "pwned")))
        self.assertEqual(d["cwd"], os.path.realpath(os.path.join(HOME, rp.WORK)))
        env = d["env"]
        self.assertEqual(env["PATH"], "/opt/example/bin:/usr/bin:/bin", "the operator may override PATH")
        self.assertEqual(env["HOME"], os.environ["HOME"], "the operator's real HOME")
        self.assertEqual(env["EXAMPLE_TOKEN_FILE"], "/x")
        self.assertFalse([k for k in env if k.startswith("BOARD_")], env)
        self.assertNotIn("board-secret-value-1234", json.dumps(env))
        self.assertLessEqual(set(env) - {"PATH", "HOME", "LANG", "LC_ALL", "EXAMPLE_TOKEN_FILE", "PWD", "SHLVL", "_"}, set())

    def test_timeout_kills_the_group(self):
        pidf = os.path.join(OUT, "child.pid")
        s = script("slow", "sleep 30 & echo $! > %s; sleep 30" % pidf)
        write_fleet(probes_yaml([s], repo="app"))
        t0 = time.monotonic()
        ent = self.run_one("app", timeout=1)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual(ent["error"], "timeout")
        rec = None
        try:
            rec = recorded(pidf)
            time.sleep(0.2)
            self.assertFalse(rec and alive(rec[0]), "the backgrounded child went with the group")
        finally:
            reap_pid(rec)

    def setsid_probe(self):
        pidf = os.path.join(OUT, "escapee.pid")
        with contextlib.suppress(OSError):
            os.unlink(pidf)
        s = script("escape", "setsid sh -c 'echo $$ > %s; exec sleep 30' & while [ ! -s %s ]; do sleep 0.05; done; "
                             "echo '{\"repo\": \"app\"}'" % (pidf, pidf))
        write_fleet(probes_yaml([s], repo="app"))
        return pidf

    def test_setsid_escape_is_swept(self):
        reaper = rp.enable_reaper()     # as main() does for run / probe; this test process stays one
        pidf = self.setsid_probe()
        rec = None
        try:
            t0 = time.monotonic()
            ent = self.run_one("app", timeout=20)
            took = time.monotonic() - t0
            rec = recorded(pidf)
            self.assertTrue(ent["ok"], ent)
            self.assertLess(took, 5, "a clean exit is not a timeout")
            if reaper:  # Linux: reparented here and swept
                self.assertFalse(rec and alive(rec[0]), "the setsid process was killed after the probe")
        finally:
            reap_pid(rec)

    def test_setsid_escape_without_sweep_still_ends(self):
        # The test process may already be a subreaper (test_setsid_escape_is_swept ran enable_reaper),
        # so the escapee can be reparented to it and must be reaped here, by its recorded identity.
        pidf = self.setsid_probe()
        saved = list(rp._SUBREAPER)  # noqa: SLF001
        rp._SUBREAPER[:] = [False]  # noqa: SLF001 - no sweep: as for an importer, or off Linux
        rec = None
        try:
            t0 = time.monotonic()
            ent = self.run_one("app", timeout=20)
            took = time.monotonic() - t0
            rec = recorded(pidf)
            self.assertTrue(ent["ok"], ent)
            self.assertLess(took, 5, "the pipes get a 1 s grace, then the result is used")
        finally:
            rp._SUBREAPER[:] = saved  # noqa: SLF001
            reap_pid(rec)

    def test_stuck_child_never_holds_the_run(self):
        """A leader or a leftover that can not be reaped (D state, simulated: waitpid never
        reports it) costs at most REAP_S + SWEEP_S, then the probe ends as "signal"."""
        reaper = rp.enable_reaper()
        pidf = self.setsid_probe()
        before = rp._children()  # noqa: SLF001
        rec = None
        real = os.waitpid
        try:
            with unittest.mock.patch.object(rp, "REAP_S", 0.5), unittest.mock.patch.object(rp, "SWEEP_S", 0.5), \
                    unittest.mock.patch("os.waitpid", lambda pid, opts: (0, 0)):
                t0 = time.monotonic()
                ent = self.run_one("app", timeout=20)
                took = time.monotonic() - t0
            rec = recorded(pidf)
            self.assertEqual((ent["ok"], ent["error"]), (False, "signal"))
            self.assertLess(took, 4, "bounded: the leader's reap and the sweep give up")
            if not reaper:
                self.skipTest("no subreaper here: the sweep part does not run")
        finally:
            self.assertIs(os.waitpid, real)
            reap_pid(rec)
            reap_new_zombies(before)

    def test_output_caps(self):
        s = script("big", "head -c 200000 /dev/zero | tr '\\0' 'x'")
        write_fleet(probes_yaml([s], repo="app"))
        self.assertEqual(self.run_one("app")["error"], "too_large")
        s = script("noisy", "head -c 500000 /dev/zero >&2; echo '{\"repo\": \"app\"}'")
        write_fleet(probes_yaml([s], repo="app"))
        self.assertTrue(self.run_one("app")["ok"], "a noisy stderr is drained, not kept")
        s = script("leftover", "(sleep 30 &) ; echo '{\"repo\": \"app\"}'")
        write_fleet(probes_yaml([s], repo="app"))
        t0 = time.monotonic()
        self.assertTrue(self.run_one("app", timeout=20)["ok"])
        self.assertLess(time.monotonic() - t0, 10, "a child left holding stdout does not hold the run")


class RequestTests(Base):
    def setUp(self):
        super().setUp()
        write_fleet(probes_yaml([emit(GOOD)], repo="app"))

    def test_queue_merge_cooldown(self):
        with self.assertRaisesRegex(rl.Bad, "unknown_repo"):
            rp.request(HOME, "api", "owner@example.com")
        out = rp.request(HOME, "app", "owner@example.com")
        self.assertEqual((out["status"], out["repos"]), ("queued", ["app"]))
        self.assertEqual(rp.request(HOME, "app", "owner@example.com")["status"], "already_queued")
        self.assertTrue(rp.due(HOME))
        res = rp.run(HOME, scheduled=False)
        self.assertEqual(list(res), ["app"])
        self.assertIsNone(rp.trigger(HOME))
        self.assertIsNone(rp.load(HOME)["last_run_at"], "an on-demand run leaves the schedule alone")
        with self.assertRaises(rp.Cooling) as cm:
            rp.request(HOME, "app", "owner@example.com")
        self.assertGreater(cm.exception.retry_ms, 4 * 60000)
        self.assertTrue(events(type="release", action="probe-request", result="queued"))
        write_fleet("")
        with self.assertRaisesRegex(rl.Bad, "not_configured"):
            rp.request(HOME, None, "owner@example.com")

    def test_due_and_schedule(self):
        self.assertTrue(rp.due(HOME), "never run: due")
        res = rp.run(HOME)
        self.assertEqual(list(res), ["app"])
        self.assertFalse(rp.due(HOME))
        self.assertFalse(rp.due(HOME, now=rp.now_ms() + 59 * 60000))
        self.assertTrue(rp.due(HOME, now=rp.now_ms() + 61 * 60000))
        fd = rp._try_run_lock(HOME)  # noqa: SLF001 - a run in progress
        try:
            self.assertTrue(rp.running(HOME))
            self.assertFalse(rp.due(HOME, now=rp.now_ms() + 61 * 60000))
            self.assertIsNone(rp.run(HOME))
        finally:
            os.close(fd)

    def test_spawned_run(self):
        rp.request(HOME, None, "owner@example.com")
        self.assertTrue(rp.spawn(HOME))
        for _ in range(100):
            if stored().get("app"):
                break
            time.sleep(0.1)
        self.assertTrue(stored()["app"]["ok"])


class MergeTests(Base):
    def test_probe_vs_reported(self):
        T = 1_800_000_000_000
        out = {"repos": [{"repo": "app", "latest": {"tag": "v2", "at": T}, "envs": {
            "prod": {"tag": "v1", "at": T}, "dev": {"tag": "v3", "at": T + 10}, "staging": {"tag": "v2", "at": T}}}]}
        per = {"app": {"checked_at": T + 5, "ok": True, "error": None, "last_ok": {
            "at": T + 5, "tag": "v2", "stage": "promoted", "commit": None, "note": None,
            "envs": {"prod": {"tag": "v2", "stage": "pinned"}, "dev": {"tag": "v2", "stage": "live"}}}}}
        st = rp.merge(out, per, ["dev", "staging", "prod"])["repos"][0]["state"]
        self.assertEqual((st["latest"]["source"], st["latest"]["stage"]), ("probe", "promoted"))
        self.assertEqual((st["envs"]["prod"]["source"], st["envs"]["prod"]["tag"], st["envs"]["prod"]["reported_tag"]),
                         ("probe", "v2", "v1"), "the probe beats an older report")
        self.assertEqual((st["envs"]["dev"]["source"], st["envs"]["dev"]["tag"], st["envs"]["dev"]["stage"]),
                         ("reported", "v3", None), "a newer report with another tag stays labeled reported")
        self.assertEqual((st["envs"]["staging"]["source"], st["envs"]["staging"]["stage"]), ("reported", None),
                         "a report without probe evidence has no stage")
        out = {"repos": [{"repo": "app", "latest": None, "envs": {}}]}
        st = rp.merge(out, {}, ["prod"])["repos"][0]["state"]
        self.assertEqual(st, {"latest": None, "envs": {}})
        # a failed last check: the probe cells are the last good result, marked stale
        per["app"] = dict(per["app"], ok=False, error="timeout")
        out = {"repos": [{"repo": "app", "latest": None, "envs": {}}]}
        st = rp.merge(out, per, ["prod"])["repos"][0]["state"]
        self.assertEqual((st["latest"]["source"], st["latest"]["stale"], st["envs"]["prod"]["stale"]), ("probe", True, True))
        # a probed repo with nothing reported still gets a row
        out = rp.merge({"repos": [{"repo": "app", "latest": None, "envs": {}}]}, {"app": None, "worker": None}, ["prod"])
        self.assertEqual([r["repo"] for r in out["repos"]], ["app", "worker"])
        self.assertEqual(out["repos"][1]["state"], {"latest": None, "envs": {}})

    def test_summary_has_no_names(self):
        write_fleet(probes_yaml([script("bad", "exit 1")], repo="app"))
        self.assertEqual(rp.summary(HOME)["checked_at"], None)
        rp.run(HOME)
        s = rp.summary(HOME)
        self.assertEqual((s["enabled"], s["errors"], s["running"], s["queued"]), (True, 1, 0, 0))
        self.assertNotIn("app", json.dumps(s))
        self.assertNotIn("exit", json.dumps(s))


class CliTests(Base):
    def test_cli(self):
        rc, _, err = board("release", "probe")
        self.assertEqual(rc, 2)
        self.assertIn("releases.probes", err)
        write_fleet(probes_yaml([emit(GOOD)], repo="app"))
        rc, _, err = board("release", "probe", "api")
        self.assertEqual(rc, 2)
        rc, out, err = board("release", "probe")
        self.assertEqual(rc, 0, err)
        self.assertIn("app  promoted v1.2.0", out)
        self.assertIn("prod: pinned v1.1.0", out)
        rc, out, err = board("release", "probe", "app")
        self.assertEqual(rc, 3)
        self.assertIn("5 minutes", err)
        shutil.rmtree(HOME)
        os.makedirs(HOME, mode=0o700)
        write_fleet(probes_yaml([script("fail", "exit 4")], repo="app"))
        rc, out, _ = board("release", "probe", "--json")
        self.assertEqual((rc, json.loads(out)["checked"]["app"]["error"]), (0, "exit_4"))
        rc, out, _ = board("release", "probe", "--help")
        self.assertEqual(rc, 0)
        self.assertIn("usage: board release probe", out)
        rc, _, err = board("release", "probe", "--from", "API")
        self.assertEqual(rc, 2)
        with self.assertRaises(rl.Bad):
            rl.record_release(HOME, "probe", "v1", "API")


class RouteTests(Base):
    @classmethod
    def setUpClass(cls):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        cls.port = s.getsockname()[1]
        s.close()
        os.makedirs(HOME, exist_ok=True)
        write_fleet(serve_port=cls.port)
        cls.err = open(os.path.join(TMP, "serve.err"), "w", encoding="utf-8")
        cls.srv = subprocess.Popen([os.path.join(REPO, "bin", "board-serve"), "--quiet"], stderr=cls.err,
                                   stdout=subprocess.DEVNULL)
        for _ in range(100):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/api/me" % cls.port, timeout=5).close()
                break
            except (OSError, urllib.error.URLError):
                time.sleep(0.1)
        else:
            raise RuntimeError("board-serve did not start")

    @classmethod
    def tearDownClass(cls):
        cls.srv.terminate()
        cls.srv.wait(10)
        cls.err.close()

    def call(self, path, body=None, headers=None):
        h = {"X-Board": "1"}
        if body is not None:
            h["Content-Type"] = "application/json"
            h["Origin"] = "http://127.0.0.1:%d" % self.port
        h.update(headers or {})
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), headers=h, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read()), dict(r.headers)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}"), dict(e.headers)

    def test_route(self):
        write_fleet(probes_yaml([emit(GOOD)], repo="app"), serve_port=self.port)
        st, out, _ = self.call("/api/releases/probe", {})
        self.assertEqual((st, out["error"]), (403, "not_approver"), "local is not an approver here")
        self.assertTrue(events(type="serve", action="release-probe", result="refused"))
        st, out, _ = self.call("/api/releases")
        self.assertEqual((st, out["probes"]["enabled"], out["probes"]["can_trigger"]), (200, True, False))
        write_fleet(probes_yaml([emit(GOOD)], repo="app"), approvers="[local]", serve_port=self.port)
        st, out, _ = self.call("/api/releases/probe", {}, {"Origin": "https://evil.example.com"})
        self.assertEqual(st, 403)
        for bad in ({"repo": "app", "argv": ["/bin/sh"]}, {"repo": "../x"}, {"repo": 5}):
            st, out, _ = self.call("/api/releases/probe", bad)
            self.assertEqual((st, out["error"]), (400, "bad_request"), bad)
        self.assertTrue(events(type="serve", action="release-probe", reason="bad_request"), "a bad body is audited")
        st, out, _ = self.call("/api/releases/probe", {"repo": "api"})
        self.assertEqual((st, out["error"]), (400, "unknown_repo"))
        st, out, _ = self.call("/api/releases/probe", {"repo": "app"})
        self.assertEqual((st, out["status"], out["repos"]), (202, "queued", ["app"]))
        st, out, _ = self.call("/api/releases")
        self.assertEqual((out["probes"]["queued"], out["probes"]["can_trigger"]), (["app"], True))
        time.sleep(1.2)
        summ = self.call("/api/state")[1]["releases"]["probes"]
        self.assertEqual((summ["enabled"], summ["queued"]), (True, 1))
        rp.run(HOME, scheduled=False)
        st, out, hd = self.call("/api/releases/probe", {"repo": "app"})
        self.assertEqual((st, out["error"]), (429, "rate_limited"))
        self.assertTrue(int(hd["Retry-After"]) > 200)
        st, out, _ = self.call("/api/releases")
        row = out["repos"][0]
        self.assertEqual((row["repo"], row["probe"]["ok"], row["state"]["envs"]["prod"]["stage"]), ("app", True, "pinned"))
        self.assertIn("app", out["probes"]["cooldown_until"])
        self.assertNotIn("argv", json.dumps(out))
        self.assertNotIn(BIN, json.dumps(out), "the command never reaches the page")
        write_fleet("", serve_port=self.port, approvers="[local]")
        st, out, _ = self.call("/api/releases/probe", {})
        self.assertEqual((st, out["error"]), (409, "not_configured"))


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-v" in sys.argv else 1, argv=[sys.argv[0]])
