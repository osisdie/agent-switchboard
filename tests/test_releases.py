#!/usr/bin/env python3
"""tests/test_releases.py — the release log (lib/releases.py), `board release` and GET
/api/releases: validation, the done-tickets cleaning rules (scrub, defang, format characters,
https-only links without a user or password), --from checked against the board's sessions,
duplicates, retention that keeps the newest record of every row, the audit event without free
text, the CLI, and the read-only route with its state summary. Every test uses a temporary
BOARD_HOME and BOARD_CONFIG_DIR; nothing reaches the network and ~/.agent-switchboard is never
touched.

  python3 tests/test_releases.py [-v]
"""
import contextlib
import fcntl
import hashlib
import io
import json
import os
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

TMP = tempfile.mkdtemp(prefix="switchboard-release-test.")
HOME = os.path.join(TMP, "home")
CONF = os.path.join(TMP, "config")
os.environ["BOARD_HOME"] = HOME
os.environ["BOARD_CONFIG_DIR"] = CONF
os.environ["CLAUDE_SESSIONS_DIR"] = os.path.join(TMP, "sessions")
os.environ["CLAUDE_JSON"] = os.path.join(TMP, "no-claude.json")
os.environ["ALERT_DESKTOP"] = "0"
for k in list(os.environ):
    if k.startswith(("SLACK_", "SMTP_", "LINE_", "AWS_")) or k in ("BOARD_MOCK", "TMUX", "BOARD_PUBLIC_URL", "BOARD_NOW_MS"):
        os.environ.pop(k)
os.makedirs(CONF)
os.makedirs(os.environ["CLAUDE_SESSIONS_DIR"])

FAKE_PAT = "gh" + "p_" + "abcdefghijklmnopqrstuvwxyz0123456789"   # a vendor-shaped token, in pieces
TOKEN_VAL = "abc123" + "def456"
TOKEN_URL = "https://ex.com/r?" + "tok" + "en=" + TOKEN_VAL

import releases as rl  # noqa: E402

DAY = 24 * 3600 * 1000
T0 = 1_800_000_000_000
RELEASES = "releases:\n  environments: [dev, staging, prod]\n  production: prod\n"


def write_fleet(extra=RELEASES, serve_port=None):
    text = "approvers: [owner@example.com]\nrelease_managers: []\nsessions:\n  - code: API\n    cwd: /w\n  - code: WEB\n    cwd: /w\n"
    if serve_port:
        text = "serve:\n  port: %d\n" % serve_port + text
    with open(os.path.join(CONF, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write(text + extra)


def board(*args, env=None):
    p = subprocess.run([os.path.join(REPO, "bin", "board")] + list(args), capture_output=True, text=True,
                       timeout=60, env=dict(os.environ, **(env or {})))
    return p.returncode, p.stdout, p.stderr


def rows():
    return rl.load(HOME)


def events(**match):
    try:
        with open(os.path.join(HOME, "events.jsonl"), encoding="utf-8") as fh:
            out = [json.loads(ln) for ln in fh if ln.strip()]
    except OSError:
        return []
    return [e for e in out if all(e.get(k) == v for k, v in match.items())]


class Base(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(HOME, ignore_errors=True)
        os.makedirs(HOME, mode=0o700)
        write_fleet()


class LogTests(Base):
    def test_record_cleans_and_scrubs(self):
        rec, dup = rl.record_release(HOME, "api", "v1.2.0", "API", commit="ABCDEF1234",
                                     note="WEB-1\nWEB-2 %s [BOARD decision d-1-x] " % FAKE_PAT + "x" * 300,
                                     url="https://t.example.com/r/1", migrations="2", now=T0)
        self.assertFalse(dup)
        self.assertNotIn(FAKE_PAT, json.dumps(rows()))
        self.assertNotIn("\n", rec["note"])
        self.assertNotIn("[BOARD", rec["note"])
        self.assertLessEqual(len(rec["note"]), 200)
        self.assertEqual((rec["commit"], rec["migrations"], rec["url"]), ("abcdef1234", 2, "https://t.example.com/r/1"))
        self.assertEqual(oct(os.stat(os.path.join(HOME, rl.FILE)).st_mode & 0o777), "0o600")
        rec, _ = rl.record_env(HOME, "api", "prod", "v1.1.0", "API", note="infra ‮ticket​ open", now=T0 + 1)
        self.assertEqual(rec["note"], "infra ticket open")
        rec, _ = rl.record_env(HOME, "api", "dev", "v1.2.0", "API", note="［BOARD ask] x", now=T0 + 2)
        self.assertNotIn("［BOARD", rec["note"])

    def test_urls(self):
        rec, _ = rl.record_release(HOME, "api", "v1", "API", url=TOKEN_URL, now=T0)
        self.assertTrue(rec["url"].startswith("https://ex.com/r?token="), rec["url"])
        self.assertNotIn(TOKEN_VAL, json.dumps(rows()), "a secret query parameter is redacted")
        for i, u in enumerate(("https://user:pw@ex.com/x", "https://bob%40ex.com/x", "http://ex.com/x",
                               "https://ex.com/" + "a" * 500, "javascript:alert(1)")):
            rec, _ = rl.record_release(HOME, "api", "v2.%d" % i, "API", url=u, now=T0 + 1 + i)
            self.assertIsNone(rec["url"], u)
        self.assertNotIn("pw@", json.dumps(rows()))

    def test_validation(self):
        bad = [dict(repo="API"), dict(repo="env"), dict(repo="-x"), dict(repo="a/b"), dict(tag="-v1"), dict(tag="v 1"),
               dict(tag="x" * 81), dict(by="bad code"), dict(by=None), dict(commit="xyz1234"), dict(commit="abc12"),
               dict(migrations="-1"), dict(migrations="1000"), dict(migrations="two")]
        for b in bad:
            kw = dict(repo="api", tag="v1", by="API")
            kw.update(b)
            with self.assertRaises(rl.Bad, msg=b):
                rl.record_release(HOME, kw.pop("repo"), kw.pop("tag"), kw.pop("by"), **kw)
        with self.assertRaises(rl.Bad):
            rl.record_env(HOME, "api", "qa", "v1", "API")
        write_fleet("")
        with self.assertRaisesRegex(rl.Bad, "releases.environments"):
            rl.record_env(HOME, "api", "prod", "v1", "API")
        write_fleet("releases:\n  environments: [dev, prod]\n  repos: [app, api]\n")
        with self.assertRaisesRegex(rl.Bad, "releases.repos"):
            rl.record_release(HOME, "worker", "v1", "API")
        self.assertEqual(rows(), [])

    def test_config(self):
        write_fleet("releases:\n  environments: [dev, Prod, dev, prod, 'a b', env]\n  production: qa\n  repos: [app, X]\n")
        self.assertEqual(rl.config(), {"environments": ["dev", "prod"], "repos": ["app"], "production": None, "repo_extra": {}})
        write_fleet("releases: [oops]\n")
        self.assertEqual(rl.config(), {"environments": [], "repos": [], "production": None, "repo_extra": {}})

    def test_dedupe(self):
        a, dup = rl.record_release(HOME, "api", "v1", "API", note="n", now=T0)
        b, dup = rl.record_release(HOME, "api", "v1", "WEB", note="n", now=T0 + 1000)
        self.assertTrue(dup)
        self.assertEqual(b["id"], a["id"])
        _, dup = rl.record_release(HOME, "api", "v1", "API", note="n2", now=T0 + 2000)
        self.assertFalse(dup, "a changed note is a correction, written")
        _, dup = rl.record_release(HOME, "api", "v1", "API", note="n2", now=T0 + 2000 + DAY)
        self.assertFalse(dup, "after 24 h it is written again")
        rl.record_env(HOME, "api", "prod", "v1", "API", note="pending", now=T0)
        _, dup = rl.record_env(HOME, "api", "prod", "v1", "API", note="pending", now=T0 + 1)
        self.assertTrue(dup)
        _, dup = rl.record_env(HOME, "api", "prod", "v1", "API", now=T0 + 2)
        self.assertFalse(dup, "clearing the pending note is written")
        rl.record_env(HOME, "api", "prod", "v2", "API", now=T0 + 3)
        _, dup = rl.record_env(HOME, "api", "prod", "v1", "API", now=T0 + 4)
        self.assertFalse(dup, "a rollback to v1 is written: only the newest record counts")
        self.assertEqual(len(rows()), 7)

    def test_retention_keeps_the_newest_of_every_row(self):
        os.makedirs(os.path.join(HOME, "releases"), exist_ok=True)
        old = T0 - 400 * DAY
        with open(os.path.join(HOME, rl.FILE), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"id": "r-%d-000001" % old, "at": old, "kind": "release", "repo": "old", "tag": "v0", "by": "API"}) + "\n")
            fh.write(json.dumps({"id": "r-%d-000002" % old, "at": old, "kind": "env", "repo": "old", "env": "prod", "tag": "v0", "by": "API"}) + "\n")
            fh.write(json.dumps({"id": "r-%d-000003" % (old + 1), "at": old + 1, "kind": "release", "repo": "api", "tag": "v0", "by": "API"}) + "\n")
            for i in range(2100):
                fh.write(json.dumps({"id": "r-%d-%06x" % (T0 + i, i + 16), "at": T0 + i, "kind": "release", "repo": "api",
                                     "tag": "v%d" % i, "by": "API"}) + "\n")
            fh.write("not json\n")
        rl.record_release(HOME, "app", "v1", "API", now=T0 + 5000)
        got = rows()
        self.assertLessEqual(len(got), rl.KEEP_LINES)
        cur = {r["repo"]: r for r in rl.current(HOME)["repos"]}
        self.assertEqual(cur["old"]["latest"]["tag"], "v0", "a row older than retention keeps its newest record")
        self.assertEqual(cur["old"]["envs"]["prod"]["tag"], "v0")
        self.assertEqual(cur["api"]["latest"]["tag"], "v2099")
        self.assertNotIn("r-%d-000003" % (old + 1), {r["id"] for r in got}, "an old superseded record goes")
        self.assertEqual(cur["app"]["latest"]["tag"], "v1")

    def test_max_repos(self):
        write_fleet()
        for i in range(rl.MAX_REPOS):
            rl.record_release(HOME, "r%d" % i, "v1", "API", now=T0 + i)
        with self.assertRaisesRegex(rl.Bad, "repos"):
            rl.record_release(HOME, "one-more", "v1", "API", now=T0 + 500)
        rl.record_release(HOME, "r0", "v2", "API", now=T0 + 600)   # a known repo still reports

    def test_audit_has_no_free_text(self):
        rl.record_release(HOME, "api", "v1", "API", note="secret-ish words", url="https://ex.com/r", now=T0)
        rl.record_env(HOME, "api", "prod", "v1", "WEB", note="pending words", now=T0 + 1)
        evs = events(type="release")
        self.assertEqual([(e["action"], e.get("env")) for e in evs], [("reported", None), ("env", "prod")])
        self.assertEqual(set(evs[1]), {"ts", "type", "action", "repo", "tag", "by", "id", "env"})
        self.assertNotIn("words", json.dumps(evs))
        self.assertNotIn("ex.com", json.dumps(evs))

    def test_current_and_summary(self):
        write_fleet("releases:\n  environments: [dev, prod]\n  production: prod\n  repos: [app, api]\n")
        rl.record_release(HOME, "api", "v2", "API", now=T0)
        rl.record_env(HOME, "api", "prod", "v1", "API", note="infra ticket open", now=T0 + 1)
        cur = rl.current(HOME)
        self.assertEqual((cur["environments"], cur["production"]), (["dev", "prod"], "prod"))
        self.assertEqual([r["repo"] for r in cur["repos"]], ["app", "api"], "the allowlist order, even without records")
        self.assertIsNone(cur["repos"][0]["latest"])
        self.assertEqual(cur["repos"][1]["envs"], {"prod": {"id": cur["repos"][1]["envs"]["prod"]["id"], "at": T0 + 1,
                                                            "tag": "v1", "note": "infra ticket open", "by": "API"}})
        s = rl.summary(HOME)
        self.assertEqual((s["total"], s["repos"], s["pending"], s["latest_at"], s["allowlist_sig"]),
                         (2, 2, 1, T0 + 1, rl.allowlist_sig(HOME, ["app", "api"])), "repos: the rows shown (the allowlist)")
        self.assertRegex(s["allowlist_sig"], r"^[0-9a-f]{12}$")
        self.assertNotEqual(s["allowlist_sig"], hashlib.sha256(b"app,api").hexdigest()[:12], "keyed, not a plain sha256")
        self.assertNotIn("allowlist", s)
        self.assertNotIn("infra", json.dumps(s), "the summary carries no note")
        # an environment removed from the config leaves the view (its records stay)
        write_fleet("releases:\n  environments: [dev]\n")
        self.assertEqual(rl.current(HOME)["repos"][0]["envs"], {})
        self.assertEqual(rl.summary(HOME)["pending"], 0)

    def test_allowlist_added_after_other_repos(self):
        write_fleet()   # no allowlist yet
        rl.record_release(HOME, "old", "v1", "API", now=T0)
        rl.record_env(HOME, "old", "prod", "v1", "API", note="hidden pending", now=T0 + 1)
        rl.record_release(HOME, "api", "v3", "API", now=T0 + 2)
        self.assertEqual([r["repo"] for r in rl.current(HOME)["repos"]], ["api", "old"])
        s0 = rl.summary(HOME)
        write_fleet(RELEASES + "  repos: [app, api]\n")
        cur = rl.current(HOME)
        self.assertEqual([r["repo"] for r in cur["repos"]], ["app", "api"], "only allowlisted rows, in order")
        self.assertIsNone(cur["repos"][0]["latest"])
        s1 = rl.summary(HOME)
        self.assertEqual((s1["repos"], s1["pending"], s1["allowlist_sig"]), (2, 0, rl.allowlist_sig(HOME, ["app", "api"])),
                         "the hidden row's pending is not counted")
        self.assertIsNone(s0["allowlist_sig"], "no allowlist: null")
        self.assertNotEqual(s0, s1, "a change to the allowlist alone changes the summary (the page fetches again)")
        self.assertEqual({r["repo"] for r in rows()}, {"old", "api"}, "the hidden repo's records stay on disk")
        with self.assertRaisesRegex(rl.Bad, "releases.repos"):
            rl.record_release(HOME, "old", "v2", "API", now=T0 + 3)
        # retention: a hidden repo is no longer pinned, so it ages out; an allowlisted one stays
        rl.record_release(HOME, "app", "v1", "API", now=T0 + 200 * DAY)
        left = {r["repo"] for r in rows()}
        self.assertNotIn("old", left)
        self.assertEqual(rl.current(HOME, None)["repos"][1]["latest"]["tag"], "v3", "api's newest record is kept")

    def test_allowlist_skips_the_repo_cap(self):
        write_fleet()
        for i in range(rl.MAX_REPOS):
            rl.record_release(HOME, "r%d" % i, "v1", "API", now=T0 + i)
        with self.assertRaises(rl.Bad):
            rl.record_release(HOME, "app", "v1", "API", now=T0 + 500)
        write_fleet(RELEASES + "  repos: [app, r0]\n")
        rec, dup = rl.record_release(HOME, "app", "v1", "API", now=T0 + 600)
        self.assertEqual((rec["repo"], dup), ("app", False), "an allowlisted repo never meets the cap")
        self.assertEqual([r["repo"] for r in rl.current(HOME)["repos"]], ["app", "r0"])

    def test_busy(self):
        os.makedirs(os.path.join(HOME, "releases"), exist_ok=True)
        fd = os.open(os.path.join(HOME, rl.LOCK), os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises(rl.Busy) as cm, rl._locked(HOME, timeout_s=0.2):  # noqa: SLF001
                pass
            self.assertIsInstance(cm.exception, rl.Bad)
        finally:
            os.close(fd)
        # exit 1 only for Busy; any other refusal is 2, even one whose text says "busy"
        orig = rl.record_release
        try:
            def busy(*a, **k):
                raise rl.Busy("the release log is busy; try again")
            rl.record_release = busy
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(rl.main(["releases.py", "api", "v1", "--from", "API"]), 1)
        finally:
            rl.record_release = orig
        write_fleet(RELEASES + "  repos: [app]\n")
        rc, _, err = board("release", "busybox", "v1", "--from", "API")
        self.assertEqual(rc, 2, err)
        self.assertIn("busybox", err)

    def test_no_repo_names_in_summary_or_mirror(self):
        write_fleet(RELEASES + "  repos: [zeta-svc, omega-web]\n")
        rl.record_release(HOME, "zeta-svc", "v1.0.0", "API", note="n", now=T0)
        rl.record_env(HOME, "zeta-svc", "prod", "v1.0.0", "API", note="infra ticket open", now=T0 + 1)
        import mirror  # noqa: PLC0415 - the anonymous Artifact viewer's state
        for name, doc in (("summary", rl.summary(HOME)), ("mirror", mirror.state(HOME))):
            text = json.dumps(doc)
            for repo in ("zeta-svc", "omega-web"):
                self.assertNotIn(repo, text, "%s carries repo name %s" % (name, repo))
        self.assertEqual(mirror.state(HOME)["releases"]["allowlist_sig"], rl.allowlist_sig(HOME, ["zeta-svc", "omega-web"]))

    def test_history_and_query(self):
        for i in range(5):
            rl.record_release(HOME, "api", "v%d" % i, "API", now=T0 + i)
        p1 = rl.history(HOME, limit=2)
        self.assertEqual([r["tag"] for r in p1["items"]], ["v4", "v3"])
        at, rid = p1["next"].split(".", 1)
        p2 = rl.history(HOME, before=(int(at), rid), limit=10)
        self.assertEqual(([r["tag"] for r in p2["items"]], p2["next"]), (["v2", "v1", "v0"], None))
        self.assertEqual(rl.query({}), (False, None, 50))
        self.assertEqual(rl.query({"history": ["1"], "limit": ["3"]}), (True, None, 3))
        for bad in ({"history": ["2"]}, {"limit": ["3"]}, {"history": ["1"], "limit": ["0"]}, {"history": ["1"], "before": ["x"]},
                    {"history": ["1"], "before": ["1.k-1-abcdef"]}, {"history": ["1"], "before": ["1.r-1-ABCDEF"]},
                    {"x": ["1"]}, {"history": ["1", "1"]}):
            with self.assertRaises(ValueError, msg=bad):
                rl.query(bad)


LINKS = ('  links:\n'
         '    tag: "https://git.example.com/org/{path}/-/tags/{tag}"\n'
         '    commit: "https://git.example.com/org/{repo}/-/commit/{commit}"\n')
TRACKER = ('tickets:\n  trackers:\n    - name: tracker\n      type: http-json\n      base_url: https://tracker.example.com\n'
           '      key_pattern: "^(WEB|API)-[0-9]+$"\n      get: {path: "/issue/{key}", link: "https://tracker.example.com/browse/{key}"}\n')


class LinkTests(Base):
    def setUp(self):
        super().setUp()
        rl._WARNED.clear()
        rl._SIG_KEYS.clear()

    def warnings(self, fn):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            out = fn()
        return out, [ln for ln in err.getvalue().splitlines() if ln]

    def test_template_validation(self):
        ok = {"repo", "path", "tag"}
        self.assertIsNone(rl.template_problem("https://git.example.com:8443/org/{path}/-/tags/{tag}", ok, "tag"))
        for bad, why in (("http://git.example.com/{tag}", "not https"),
                         ("https://user:pw@git.example.com/{tag}", "user"),
                         ("https://user@git.example.com/{tag}", "user"),
                         ("https://git%2eexample.com/{tag}", "user, @ or %"),
                         ("https://{repo}.example.com/{tag}", "host"),
                         ("https://git.example.com/{tag}/{secret}", "unknown placeholder"),
                         ("https://git.example.com/{Tag}", "unknown placeholder"),
                         ("https://git.example.com/{tag}}", "stray brace"),
                         ("https://git.example.com/tags", "no {tag}"),
                         ("https://git.example.com/{tag} x", "filled link"),
                         ("https://git.example.com/" + "a" * 500 + "{tag}", "longer"),
                         (["https://git.example.com/{tag}"], "not a string"),
                         # bypass attempts: a backslash, @ in host variants, a unicode host
                         ("https://git.example.com\\@evil.example.com/{tag}", "user, @ or %"),
                         ("https://git.example.com\\evil.example.com/{tag}", "host"),
                         ("https://git.example.com@evil.example.com/{tag}", "user, @ or %"),
                         ("https://evil.example.com%40git.example.com/{tag}", "user, @ or %"),
                         ("https://git.example.com\uff20evil.example.com/{tag}", "host"),
                         ("https://g\u0456t.example.com/{tag}", "host"),
                         ("https://git.example.com:/{tag}", "host"),
                         ("https://git.example.com?@evil.example.com/{tag}", None),
                         ("https://git.example.com/{tag}?private_token=" + "abcdEFGH1234" * 3, "secret guard would redact")):
            if why is None:
                # the @ is after the authority (in the query): the host stays git.example.com
                self.assertIsNone(rl.template_problem(bad, ok, "tag"), bad)
                continue
            self.assertIn(why, rl.template_problem(bad, ok, "tag") or "", bad)
        self.assertEqual(rl.fill("https://git.example.com/{tag}", {"tag": "a\\b@c"}), "https://git.example.com/a%5Cb%40c",
                         "a backslash or @ in a value is encoded")

    def test_bad_templates_are_dropped_with_one_warning(self):
        write_fleet(RELEASES + '  links:\n    tag: "http://git.example.com/{tag}"\n    commit: "https://git.example.com/{commit}"\n'
                    '    nope: "https://git.example.com/{tag}"\n')
        lc, warns = self.warnings(rl.links_config)
        self.assertEqual(lc["links"], {"commit": "https://git.example.com/{commit}"}, "the good one stays")
        self.assertEqual(len(warns), 2, warns)
        self.assertTrue(any("releases.links.tag" in w and "not https" in w for w in warns), warns)
        self.assertFalse(any("git.example.com" in w for w in warns), "a warning never repeats the template")
        _, again = self.warnings(rl.links_config)
        self.assertEqual(again, [], "once per process")
        # an unknown placeholder is named only when it is a plain word; a host-like one never
        rl._WARNED.clear()
        write_fleet(RELEASES + '  links:\n    tag: "https://h.example.com/{internal-host.corp}/{tag}"\n    "internal.corp": "https://h.example.com/{tag}"\n')
        _, warns = self.warnings(rl.links_config)
        self.assertEqual(len(warns), 2, warns)
        self.assertTrue(any("an unknown placeholder" in w for w in warns) and any("an unknown link" in w for w in warns), warns)
        self.assertFalse(any("internal" in w or "corp" in w for w in warns), warns)
        write_fleet(RELEASES + '  links:\n    tag: "https://h.example.com/{secret}/{tag}"\n')
        _, warns = self.warnings(rl.links_config)
        self.assertTrue(any("unknown placeholder {secret}" in w for w in warns), warns)
        # mixed int/str YAML keys: sorted, never a TypeError
        rl._WARNED.clear()
        write_fleet(RELEASES + '  links: {1: "https://git.example.com/{tag}", tag: "https://git.example.com/t/{tag}"}\n')
        lc, warns = self.warnings(rl.links_config)
        self.assertEqual(lc["links"], {"tag": "https://git.example.com/t/{tag}"})
        self.assertTrue(any("an unknown link" in w for w in warns), warns)
        # never a crash: nonsense shapes
        for junk in ("  links: [1, 2]\n", "  links: {tag: 7}\n", "  repos: [{name: app, path: [x]}, {path: y}]\n",
                     '  ticket_prefixes: "("\n  links: {ticket: "https://t.example.com/{key}"}\n',
                     '  ticket_prefixes: [1, null]\n  links: {ticket: "https://t.example.com/{key}"}\n'):
            write_fleet(RELEASES + junk)
            self.warnings(lambda: rl.with_links(rl.current(HOME)))

    def test_encoding(self):
        t = "https://git.example.com/org/{path}/-/tags/{tag}"
        self.assertEqual(rl.fill(t, {"path": "group/sub/app", "tag": "v1.0.0-rc.5"}),
                         "https://git.example.com/org/group/sub/app/-/tags/v1.0.0-rc.5", "readable")
        self.assertEqual(rl.fill(t, {"path": "app", "tag": "a/b?c#d e%"}),
                         "https://git.example.com/org/app/-/tags/a%2Fb%3Fc%23d%20e%25", "/ ? # space % encoded")
        self.assertEqual(rl.fill(t, {"path": "a b/c?d", "tag": "x"}), "https://git.example.com/org/a%20b/c%3Fd/-/tags/x",
                         "{path}: each segment encoded, the / kept")
        self.assertEqual(rl.fill(t, {"path": "app", "tag": "v1+build"}), "https://git.example.com/org/app/-/tags/v1%2Bbuild")
        self.assertIsNone(rl.make_link("https://git.example.com/{tag}", {"tag": "x" * 600}), "over 500 bytes: no link")
        self.assertIsNone(rl.make_link("https://git.example.com/{commit}", {"commit": None}), "no value: no link")

    def test_rows_get_links_and_repo_paths(self):
        write_fleet(RELEASES + LINKS + '  repos:\n    - api\n    - {name: app, path: "group/sub/app"}\n'
                    '    - {name: web, path: "../up", links: {commit: "https://code.example.com/{path}/c/{commit}"}}\n')
        rl.record_release(HOME, "app", "v1.0.0-rc.5", "API", commit="ABCDEF1234", note="n", now=T0)
        rl.record_release(HOME, "api", "v2", "API", now=T0 + 1)
        rl.record_release(HOME, "web", "v3", "WEB", commit="abcdef1", now=T0 + 2)
        rl.record_env(HOME, "app", "prod", "v1.0.0-rc.4", "API", now=T0 + 3)
        self.assertEqual(rl.config()["repos"], ["api", "app", "web"], "the mapping form is part of the allowlist")
        cur, warns = self.warnings(lambda: rl.with_links(rl.current(HOME)))
        self.assertTrue(any("releases.repos[web].path" in w for w in warns), warns)
        by = {r["repo"]: r for r in cur["repos"]}
        self.assertEqual(by["app"]["latest"]["links"],
                         {"tag": "https://git.example.com/org/group/sub/app/-/tags/v1.0.0-rc.5",
                          "commit": "https://git.example.com/org/app/-/commit/abcdef1234"}, "{path} override; {repo} stays the name")
        self.assertEqual(by["app"]["envs"]["prod"]["links"], {"tag": "https://git.example.com/org/group/sub/app/-/tags/v1.0.0-rc.4"})
        self.assertEqual(by["api"]["latest"]["links"], {"tag": "https://git.example.com/org/api/-/tags/v2", "commit": None},
                         "no override: the repo name; no commit: no commit link")
        self.assertEqual(by["web"]["latest"]["links"],
                         {"tag": "https://git.example.com/org/web/-/tags/v3", "commit": "https://code.example.com/web/c/abcdef1"},
                         "a per-repo template wins; a bad path falls back to the name")
        self.assertEqual(by["app"]["latest"]["ticket_links"], [])
        # history items too
        items = rl.with_links(rl.history(HOME))["items"]
        self.assertEqual(items[0]["links"], {"tag": "https://git.example.com/org/group/sub/app/-/tags/v1.0.0-rc.4"})
        self.assertEqual(items[-1]["links"]["tag"], "https://git.example.com/org/group/sub/app/-/tags/v1.0.0-rc.5")
        # no link config: plain rows with null links
        write_fleet(RELEASES)
        cur = rl.with_links(rl.current(HOME))
        self.assertTrue(all(r["latest"]["links"] == {"tag": None, "commit": None} for r in cur["repos"] if r["latest"]))

    def test_ticket_links_tracker_and_fallback(self):
        fallback = '  ticket_prefixes: [ABC, OPS]\n  links: {ticket: "https://issues.example.com/browse/{key}"}\n'
        write_fleet(RELEASES + fallback + TRACKER)
        rl.record_release(HOME, "app", "v1", "API", note="ABC-123, WEB-12. (API-3) XABC-1 ABC-123 ABC-1234567890 DEF-9 OPS-4", now=T0)
        rl.record_env(HOME, "app", "prod", "v0", "API", note="infra ABC-7 open", now=T0 + 1)
        row = rl.with_links(rl.current(HOME))["repos"][0]
        self.assertEqual(row["latest"]["ticket_links"], [
            {"key": "ABC-123", "url": "https://issues.example.com/browse/ABC-123"},
            {"key": "WEB-12", "url": "https://tracker.example.com/browse/WEB-12"},
            {"key": "API-3", "url": "https://tracker.example.com/browse/API-3"},
            {"key": "OPS-4", "url": "https://issues.example.com/browse/OPS-4"}],
            "tracker keys use the tracker link; others the prefixes (at most 9 digits); each key once; token boundaries hold")
        self.assertEqual(row["envs"]["prod"]["ticket_links"], [{"key": "ABC-7", "url": "https://issues.example.com/browse/ABC-7"}])
        self.assertEqual(rl.prefixes_pattern(["ABC", "OPS"])[0].pattern, "^(?:ABC|OPS)-[0-9]{1,9}$")
        for bad in (["abc"], ["A-B"], ["A" * 17], ["^[A-Z0-9]*"], [], "ABC", [1]):
            self.assertIsNone(rl.prefixes_pattern(bad)[0], bad)
        # without the fallback only tracker keys link
        write_fleet(RELEASES + TRACKER)
        row = rl.with_links(rl.current(HOME))["repos"][0]
        self.assertEqual([x["key"] for x in row["latest"]["ticket_links"]], ["WEB-12", "API-3"])
        # two trackers with different links -> ambiguous; a tracker whose link needs a resolved {id}
        # is skipped without a misconfiguration warning
        rl._WARNED.clear()
        write_fleet(RELEASES + TRACKER + '    - name: other\n      type: http-json\n      key_pattern: "^WEB-[0-9]+$"\n'
                    '      get: {link: "https://other.example.com/i/{key}"}\n'
                    '    - name: third\n      type: http-json\n      key_pattern: "^DEF-[0-9]+$"\n      resolve: {path: "/s"}\n'
                    '      get: {link: "https://third.example.com/i/{id}"}\n')
        row, warns = self.warnings(lambda: rl.with_links(rl.current(HOME))["repos"][0])
        self.assertEqual([x["key"] for x in row["latest"]["ticket_links"]], ["API-3"], "WEB-12 is ambiguous, DEF-9 needs an id")
        self.assertEqual(warns, ["board: fleet.yaml tickets.trackers[2] not reused for release notes: needs resolve"], warns)

    def test_tracker_patterns_must_be_simple(self):
        ok = {"^(WEB|API)-[0-9]+$": "^(?:WEB|API)-[0-9]{1,16}$", "^ABC-[0-9]{1,6}$": "^(?:ABC)-[0-9]{1,6}$",
              "(?:WEB)-\\d+": "^(?:WEB)-[0-9]{1,16}$", "^ABC-[0-9]{4}$": "^(?:ABC)-[0-9]{4,4}$",
              "^ABC-[0-9]{1,}$": "^(?:ABC)-[0-9]{1,16}$", "^ABC-[0-9]{0,4}$": "^(?:ABC)-[0-9]{1,4}$"}
        for pat, want in ok.items():
            self.assertEqual(rl.simple_key_pattern(pat).pattern, want, pat)
        for pat in ("^[A-Z0-9]*[A-Z0-9]*-[0-9]+$", "^(WEB|API)-[0-9]{1,20}$", "^(a+)+$", "^WEB-[0-9]+[0-9]+$",
                    "^web-[0-9]+$", "^[A-Z]+-[0-9]+$", "^(?i)WEB-[0-9]+$", "^WEB-.*$", "^WEB-[0-9]{9,3}$", "^WEB-[0-9]+|.*$",
                    "^ABC-[0-9]{0}$", "^ABC-[0-9]{0,0}$", "^ABC-[0-9]{17,}$", "^ABC-[0-9]{,5}$"):
            self.assertIsNone(rl.simple_key_pattern(pat), pat)
        rl._WARNED.clear()
        evil = "^" + "[A-Z0-9]*" * 8 + "-[0-9]+$"
        write_fleet(RELEASES + 'tickets:\n  trackers:\n    - name: t\n      type: http-json\n      key_pattern: "%s"\n'
                    '      get: {link: "https://tracker.example.com/browse/{key}"}\n' % evil)
        rl.record_release(HOME, "app", "v1", "API", note="A" * 40 + "! " + "B" * 31 + "!", now=T0)
        t = time.monotonic()
        row, warns = self.warnings(lambda: rl.with_links(rl.current(HOME))["repos"][0])
        self.assertLess(time.monotonic() - t, 0.5, "never runs the tracker's regex")
        self.assertEqual(row["latest"]["ticket_links"], [])
        self.assertEqual(len(warns), 1, warns)
        self.assertIn("not a simple PREFIX-[0-9]+ shape", warns[0])
        self.assertNotIn("[A-Z0-9]", warns[0], "the warning names no pattern")

    def test_adjacent_star_pattern_is_unreachable(self):
        """The old free-form releases.ticket_pattern is gone: the adjacent-star regex that took a
        second on 40 characters is neither accepted as a prefix nor read at all."""
        evil = "^" + "[A-Z0-9]*" * 8 + "-[0-9]+$"
        rl._WARNED.clear()
        write_fleet(RELEASES + '  ticket_pattern: "%s"\n  ticket_prefixes: ["%s"]\n'
                    '  links: {ticket: "https://issues.example.com/browse/{key}"}\n' % (evil, evil))
        rl.record_release(HOME, "app", "v1", "API", note="A" * 40 + "!", now=T0)
        t = time.monotonic()
        lc, warns = self.warnings(rl.links_config)
        row = rl.with_links(rl.current(HOME))["repos"][0]
        self.assertLess(time.monotonic() - t, 0.5)
        self.assertIsNone(lc["fallback"])
        self.assertEqual(row["latest"]["ticket_links"], [])
        self.assertTrue(any("ticket_prefixes" in w for w in warns) and not any(evil in w for w in warns), warns)
        # a token over 32 characters is never matched, even when the pattern would take it
        p16 = "P" * 16
        lc = {"trackers": [(rl.simple_key_pattern("^%s-[0-9]+$" % p16), "https://issues.example.com/browse/{key}")], "fallback": None}
        k32, k33 = p16 + "-" + "1" * 15, p16 + "-" + "2" * 16
        self.assertTrue(lc["trackers"][0][0].fullmatch(k33), "the pattern alone would match 33 characters")
        self.assertEqual(rl.ticket_keys("%s %s" % (k32, k33), lc), [(k32, "https://issues.example.com/browse/" + k32)])

    def test_signatures_are_keyed(self):
        s1 = rl.allowlist_sig(HOME, ["app", "api"])
        key = os.path.join(HOME, "releases", "sig.key")
        self.assertEqual(os.stat(key).st_mode & 0o777, 0o600)
        self.assertNotEqual(s1, hashlib.sha256(b"app,api").hexdigest()[:12])
        self.assertNotEqual(rl.allowlist_sig(HOME, ["app"]), s1, "changes with the config")
        self.assertEqual(rl.allowlist_sig(HOME, ["app", "api"]), s1, "stable for the same config")
        rl._SIG_KEYS.clear()
        self.assertEqual(rl.allowlist_sig(HOME, ["app", "api"]), s1, "the salt is kept on disk")
        other = os.path.join(TMP, "other-home")
        os.makedirs(other, exist_ok=True)
        self.assertNotEqual(rl.allowlist_sig(other, ["app", "api"]), s1, "another board, another salt")
        os.unlink(key)
        os.symlink(os.path.join(other, "releases", "sig.key"), key)
        rl._SIG_KEYS.clear()
        _, warns = self.warnings(lambda: self.assertNotEqual(rl.allowlist_sig(HOME, ["app", "api"]), rl.allowlist_sig(other, ["app", "api"]),
                                                             "a symlinked key is never followed"))
        self.assertEqual(warns, ["board: $BOARD_HOME/releases/sig.key is not usable; release signatures use a per-process salt"])
        rl._SIG_KEYS.clear()
        _, again = self.warnings(lambda: rl.allowlist_sig(HOME, ["app"]))
        self.assertEqual(again, [], "warned once")
        # an existing key readable by others is made 0600 (and kept)
        os.unlink(key)
        with open(key, "w", encoding="utf-8") as fh:
            fh.write("ab" * 32 + "\n")
        os.chmod(key, 0o644)
        rl._SIG_KEYS.clear()
        self.assertEqual(rl.sig_key(HOME), bytes.fromhex("ab" * 32))
        self.assertEqual(os.stat(key).st_mode & 0o777, 0o600)

    def test_sig_key_failed_write_leaves_no_temp(self):
        real = os.fdopen

        def boom(fd, *a, **k):
            fh = real(fd, *a, **k)
            if "w" in (a[0] if a else k.get("mode", "r")):
                fh.write = lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device"))
            return fh
        with unittest.mock.patch.object(rl.os, "fdopen", boom):
            _, warns = self.warnings(lambda: rl.sig_key(HOME))
        self.assertEqual(os.listdir(os.path.join(HOME, "releases")), [], "no sig.key, no temp file")
        self.assertTrue(any("per-process salt" in w for w in warns), warns)

    def test_no_urls_or_names_in_summary_or_mirror(self):
        write_fleet(RELEASES + LINKS + '    ticket: "https://issues.example.com/browse/{key}"\n  ticket_prefixes: [ABC]\n'
                    '  repos: [{name: zeta-svc, path: "hidden-group/zeta"}]\n' + TRACKER)
        rl.record_release(HOME, "zeta-svc", "v1.0.0", "API", commit="abcdef1", note="ABC-1 WEB-2", now=T0)
        import mirror  # noqa: PLC0415 - the anonymous Artifact viewer's state
        s = rl.summary(HOME)
        self.assertRegex(s["links_sig"] or "", r"^[0-9a-f]{12}$")
        self.assertNotEqual(s["links_sig"], hashlib.sha256(rl.links_doc(rl.links_config()).encode()).hexdigest()[:12],
                            "keyed, not a plain sha256 of the config")
        for name, doc in (("summary", s), ("mirror", mirror.state(HOME))):
            text = json.dumps(doc)
            for bad in ("example.com", "https://", "hidden-group", "zeta-svc", "{tag}", "ABC-"):
                self.assertNotIn(bad, text, "%s carries %s" % (name, bad))
        sig = s["links_sig"]
        write_fleet(RELEASES + '  repos: [{name: zeta-svc, path: "hidden-group/zeta"}]\n' + LINKS.replace("org/", "org2/"))
        self.assertNotEqual(rl.summary(HOME)["links_sig"], sig, "a link change changes the summary")
        write_fleet(RELEASES)
        self.assertIsNone(rl.summary(HOME)["links_sig"])


class CliTests(Base):
    def test_report_and_list(self):
        rc, out, err = board("release", "api", "v1.0.0", "--from", "API", "--commit", "abcdef1", "--note", "WEB-1",
                             "--url", "https://ex.com/r", "--migrations", "1")
        self.assertEqual(rc, 0, err)
        self.assertIn("api v1.0.0 recorded", out)
        rc, out, _ = board("release", "api", "v1.0.0", "--from", "API", "--commit", "abcdef1", "--note", "WEB-1",
                           "--url", "https://ex.com/r", "--migrations", "1")
        self.assertEqual((rc, "nothing written" in out), (0, True))
        rc, out, err = board("release", "env", "api", "prod", "v0.9.0", "--from", "WEB", "--note", "infra ticket open")
        self.assertEqual(rc, 0, err)
        rc, out, _ = board("release", "--list")
        self.assertEqual(rc, 0)
        self.assertIn("api  v1.0.0  abcdef1", out)
        self.assertIn("behind", out)
        self.assertIn("pending: infra ticket open", out)
        rc, out, _ = board("release", "--list", "--json")
        self.assertEqual(json.loads(out)["repos"][0]["envs"]["prod"]["tag"], "v0.9.0")
        rc, out, _ = board("release", "--list", "--history", "--limit", "1", "--json")
        self.assertEqual([r["kind"] for r in json.loads(out)], ["env"])

    def test_cli_refusals(self):
        cases = [
            (("release", "api", "v1", "--from", "NOPE"), "unknown_session"),
            (("release", "api", "v1"), "usage"),
            (("release", "api", "v1", "--from", "API", "--url", "http://ex.com"), "https"),
            (("release", "api", "v1", "--from", "API", "--url", "https://u:p@ex.com/x"), "user or password"),
            (("release", "api", "v1", "--from", "API", "--migrations", "x"), "migrations"),
            (("release", "API", "v1", "--from", "API"), "repo"),
            (("release", "env", "api", "qa", "v1", "--from", "API"), "releases.environments"),
            (("release", "env", "api", "prod", "--from", "API"), "usage"),
            (("release", "api", "v1", "--from", "API", "--bogus", "x"), "usage"),
            (("release", "--list", "--history", "--limit", "0"), "--limit"),
            (("release", "--list", "--limit", "5"), "usage"),
        ]
        for args, why in cases:
            rc, out, err = board(*args)
            self.assertEqual(rc, 2, (args, out, err))
            self.assertIn(why, err, args)
        self.assertEqual(rows(), [])
        rc, out, _ = board("release", "--help")
        self.assertEqual(rc, 0)
        self.assertIn("never tags, deploys, approves", out)
        rc, out, _ = board("release", "env", "-h")
        self.assertEqual((rc, out.startswith("usage: board release")), (0, True))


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

    def setUp(self):
        super().setUp()
        write_fleet(serve_port=self.port)

    def get(self, path, headers=None):
        h = {"X-Board": "1"} if headers is None else headers
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def state(self):
        time.sleep(1.2)   # the hub picks up the change
        return self.get("/api/state", {})[1]

    def test_route(self):
        self.assertEqual(self.get("/api/releases", {})[0], 403, "X-Board: 1 required")
        st, out = self.get("/api/releases", {"X-Board": "1", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual((st, out["error"]), (403, "csrf"))
        st, out = self.get("/api/releases?limit=2")
        self.assertEqual((st, out["error"]), (400, "bad_request"))
        st, out = self.get("/api/releases")
        probes = out.pop("probes", None)
        self.assertEqual((st, out), (200, {"environments": ["dev", "staging", "prod"], "production": "prod", "repos": []}))
        self.assertEqual((probes["enabled"], probes["can_trigger"]), (False, False), "no probes configured (tests/test_release_probe.py)")
        # a plain viewer (local is not an approver) reads the rows, notes included
        board("release", "api", "v1", "--from", "API", "--note", "WEB-1 login fix %s" % FAKE_PAT)
        board("release", "api", "v2", "--from", "API")
        board("release", "env", "api", "prod", "v1", "--from", "WEB", "--note", "infra ticket open")
        st, out = self.get("/api/releases")
        row = out["repos"][0]
        self.assertEqual((st, row["latest"]["tag"], row["envs"]["prod"]["note"]), (200, "v2", "infra ticket open"))
        self.assertFalse({"probe", "state"} & set(row), "without probes the rows stay as reported")
        st, out = self.get("/api/releases?history=1&limit=2")
        self.assertEqual([r["tag"] for r in out["items"]], ["v1", "v2"])
        self.assertTrue(out["next"])
        st, out = self.get("/api/releases?history=1&before=" + out["next"])
        self.assertEqual(([(r["kind"], r["tag"]) for r in out["items"]], out["next"]), ([("release", "v1")], None))
        self.assertNotIn(FAKE_PAT, json.dumps(out))
        summ = self.state()["releases"]
        self.assertEqual((summ["total"], summ["repos"], summ["pending"], summ["environments"]),
                         (3, 1, 1, ["dev", "staging", "prod"]))
        self.assertNotIn("infra", json.dumps(summ), "the state carries no note")
        # no write route: the panel never deploys or approves
        req = urllib.request.Request("http://127.0.0.1:%d/api/releases" % self.port, data=b"{}", method="POST",
                                     headers={"X-Board": "1", "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertIn(cm.exception.code, (403, 404, 405))
        cm.exception.close()

    def test_route_links(self):
        write_fleet(RELEASES + LINKS + '  repos: [{name: api, path: "g/api"}]\n' + TRACKER, serve_port=self.port)
        board("release", "api", "v1.0.0-rc.5", "--from", "API", "--commit", "abcdef1", "--note", "WEB-1 <img src=x onerror=alert(1)>")
        board("release", "env", "api", "prod", "v1.0.0-rc.5", "--from", "API")
        st, out = self.get("/api/releases")
        row = out["repos"][0]
        self.assertEqual((st, row["latest"]["links"]), (200, {"tag": "https://git.example.com/org/g/api/-/tags/v1.0.0-rc.5",
                                                               "commit": "https://git.example.com/org/api/-/commit/abcdef1"}))
        self.assertEqual(row["latest"]["ticket_links"], [{"key": "WEB-1", "url": "https://tracker.example.com/browse/WEB-1"}])
        self.assertEqual(row["envs"]["prod"]["links"], {"tag": "https://git.example.com/org/g/api/-/tags/v1.0.0-rc.5"})
        st, out = self.get("/api/releases?history=1")
        self.assertEqual(out["items"][-1]["links"]["commit"], "https://git.example.com/org/api/-/commit/abcdef1")
        summ = self.state()["releases"]
        self.assertRegex(summ["links_sig"], r"^[0-9a-f]{12}$")
        self.assertNotIn("example.com", json.dumps(summ))


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-v" in sys.argv else 1, argv=[sys.argv[0]])
