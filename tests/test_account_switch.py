#!/usr/bin/env python3
"""tests/test_account_switch.py — continuing sessions stuck on Claude Code's account-switch dialog
(lib/account_switch.py, `board resume --account`, the collector's `account` on session rows, the
account-switch alert, board-serve's POST /api/resume with mode "account").

tmux is tests/fake_tmux.py on PATH: scripted screens (the screen advances with every send-keys),
every call logged, never a tmux server. Never reads ~/.agent-switchboard, ~/.claude or a real
config. The account fixture uses alice@example.com / bob@example.com and "Example Org": none of
those strings may reach a file, an event, an alert or an API answer.

  python3 tests/test_account_switch.py [-v]
"""
import atexit
import base64
import glob
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
# board-serve's owner routes refuse a loopback client under an agent session (lib/serve.py
# refuse_agent_client): the committee's test mode (a board home under /tmp, a registry of its own)
# keeps this runnable from one.
os.environ.setdefault("BOARD_COMMITTEE_TEST", "1")
sys.path.insert(0, os.path.join(REPO, "lib"))

TMP = tempfile.mkdtemp(prefix="switchboard-account-test.")


def remove_tmp(timeout=10.0):
    """Remove TMP once no other process points into it (board-serve's background `board resume`)."""
    needle = (TMP.rstrip("/") + "/").encode()
    deadline = time.time() + timeout
    while time.time() < deadline:
        busy = False
        for path in glob.glob("/proc/[0-9]*/environ"):
            if path == "/proc/%d/environ" % os.getpid():
                continue
            try:
                with open(path, "rb") as fh:
                    busy = needle in fh.read()
            except OSError:
                continue
            if busy:
                break
        if not busy:
            break
        time.sleep(0.1)
    shutil.rmtree(TMP, ignore_errors=True)


atexit.register(remove_tmp, 3.0)
HOME = os.path.join(TMP, "home")
CFG = os.path.join(TMP, "config")
SESS = os.path.join(TMP, "sessions")
BIN = os.path.join(TMP, "bin")
os.environ.update({"BOARD_HOME": HOME, "BOARD_CONFIG_DIR": CFG, "CLAUDE_SESSIONS_DIR": SESS,
                   "CLAUDE_JSON": os.path.join(TMP, "claude.json"), "CLAUDE_SETTINGS": os.path.join(TMP, "settings.json"),
                   "ALERT_DESKTOP": "0", "BOARD_PRESS_SETTLE": "0", "BOARD_ACTIONS_AUTO": "0", "BOARD_ACTION_POLL": "0.05"})
for k in list(os.environ):
    if k.startswith(("SLACK_", "SMTP_", "ALERT_", "LINE_", "AWS_", "BOARD_NOW")) or k in ("TMUX", "TMUX_PANE", "BOARD_PUBLIC_URL", "DO_NOT_TRACK"):
        if k != "ALERT_DESKTOP":
            os.environ.pop(k)
for d in (HOME, CFG, SESS, BIN):
    os.makedirs(d)
subprocess.run([sys.executable, os.path.join(REPO, "tests", "fake_proc.py"), os.path.join(TMP, "proc")], check=True)
os.environ["BOARD_PROC_ROOT"] = os.path.join(TMP, "proc")
with open(os.path.join(BIN, "tmux"), "w") as fh:
    fh.write('#!/bin/sh\nexec %s %s "$@"\n' % (sys.executable, os.path.join(REPO, "tests", "fake_tmux.py")))
os.chmod(os.path.join(BIN, "tmux"), 0o755)
os.environ["PATH"] = BIN + os.pathsep + os.environ["PATH"]
LOG = os.path.join(TMP, "tmux.log")
TCFG = os.path.join(TMP, "tmux.json")
os.environ["FAKE_TMUX_LOG"] = LOG

import account_switch  # noqa: E402
import fleet  # noqa: E402
import notify  # noqa: E402
import resume  # noqa: E402

BOARD = os.path.join(REPO, "bin", "board")
RULE = "─" * 40
TOP = RULE + " CP ─"
NB = "\u00a0"
A, B, ORG = "alice@example.com", "bob@example.com", "Example Org"
SECRETS = (A, B, ORG, "alice", "bob", "Example")
HEAD = ["Claude Code v2", "", "❯ fix the flaky upload test", "● Looking at the upload handler first.", ""]
HEALTHY = "\n".join(HEAD + ["● Done.", TOP, "❯" + NB, RULE, "  ⏵⏵ auto mode on (shift+tab to cycle)"])
WORKING = "\n".join(HEAD + ["✻ Thinking… (3s · esc to interrupt)", TOP, "❯" + NB, RULE, "  esc to interrupt"])
ROWS = ["Exit Claude Code", "Change login", "Copy to %s (%%s) and continue" % B,
        "Continue, and don't ask again for %s (%%s) → %s (%%s)" % (A, B)]


def dialog(cursor=0, a_org=ORG, b_org=ORG, hint="enter to confirm · esc to exit", wrap=False, rule=False, numbered=False):
    """Claude Code's account-switch dialog, the highlight on row CURSOR (0-3)."""
    rows = [ROWS[0], ROWS[1], ROWS[2] % b_org, ROWS[3] % (a_org, b_org)]
    if numbered:
        rows = ["%d. %s" % (i + 1, r) for i, r in enumerate(rows)]
    started = "  Started as    %s (%s)" % (A, a_org) if a_org else "  Started as    %s" % A
    logged = "  Logged in as  %s (%s)" % (B, b_org) if b_org else "  Logged in as  %s" % B
    out = HEAD + (["  " + RULE] if rule else []) + ["  This session belongs to another account", "", started, logged, ""]
    for i, r in enumerate(rows):
        pre = "  ❯ " if i == cursor else "    "
        if wrap and i == 3:                                    # a narrow pane wraps the long row
            cut = r.index("→")
            out += [pre + r[:cut].rstrip(), "    " + r[cut:]]
        else:
            out.append(pre + r)
    return "\n".join(out + ["", "  " + hint])


def confirm(cursor=1, hint="enter to confirm · esc to cancel", orgs=True, b_org=ORG):
    """The share-history confirm, "Go Back" (1) highlighted by default."""
    out = HEAD + ["  Continue this session as %s (%s)?" % (B, b_org), "",
                  "  Continuing this conversation in a new account shares its history, including the files that "
                  "Claude read, with that account. Its organizatio…", ""]
    if orgs:
        out.append("  You won't be asked again about sessions started as %s (%s) while you're logged in as %s (%s)."
                   % (A, ORG, B, b_org))
    else:
        out.append("  You won't be asked again about sessions started as %s…" % A)
    out += [""] + [("  ❯ " if i == cursor else "    ") + r for i, r in enumerate(["Continue", "Go Back"])]
    return "\n".join(out + ["", "  " + hint])


def quoted_above_modal(pointer):
    """The reviewer's screens: the dialog quoted in a reply (highlight on its continue row, no
    hint), then a different modal whose own hint matches the dialog's."""
    quoted = dialog(3).split("\n")[len(HEAD):-2]
    return "\n".join(HEAD + ["● The dialog reads:"] + quoted + ["", "  Select model", "  %s 1. Default" % pointer,
                                                                "    2. Other", "", "  Enter to confirm · Esc to exit"])


REPROS = [quoted_above_modal("❯"), quoted_above_modal("›"), quoted_above_modal("│ ❯").replace("  │ ❯", "  │ ❯"),
          # the same without the modal's title, its rows indented like the dialog's
          "\n".join(HEAD + ["● The dialog reads:"] + dialog(3).split("\n")[len(HEAD):-2]
                    + ["    › Default", "    Other", "  Enter to confirm · Esc to exit"]),
          "\n".join(HEAD + ["● The dialog reads:"] + dialog(3).split("\n")[len(HEAD):-2]
                    + ["    1. Default", "  Enter to confirm · Esc to exit"])]


def run(*args, env=None):
    r = subprocess.run(list(args), capture_output=True, text=True, env=dict(os.environ, **(env or {})), timeout=120)
    return r.returncode, r.stdout, r.stderr


def board(*args, **kw):
    return run(BOARD, *args, **kw)


def write_fleet(extra="", sessions=None, top=""):
    sessions = sessions if sessions is not None else "  - code: CP\n    cwd: /w\n  - code: QA\n    cwd: /w\n"
    with open(os.path.join(CFG, "fleet.yaml"), "w") as fh:
        fh.write("%sapprovers: [local]\nsession_actions:\n  lock_wait_seconds: 1\n"
                 "limit_resume:\n  confirm_seconds: 1\naccount_switch:\n  confirm_seconds: 1\n  step_seconds: 0.5\n  stable_seconds: 0.1\n%s\nsessions:\n%s"
                 % (top, extra, sessions))


def events(kind="account-continue"):
    out = []
    try:
        with open(os.path.join(HOME, "events.jsonl")) as fh:
            for ln in fh:
                ev = json.loads(ln)
                if kind is None or ev.get("type") == kind:
                    out.append(ev)
    except OSError:
        pass
    return out


def proc_start(pid):
    with open("/proc/%d/stat" % pid) as fh:
        data = fh.read()
    return str(int(data[data.rindex(")") + 2:].split()[19]))


LIVES = []


class Live:
    """One running session: a live pid (a sleep, child of this test), its registry file and hook state."""

    def __init__(self, code="CP", status="idle", state="done", sid="s-cp", pane="%42"):
        self.proc = subprocess.Popen(["sleep", "600"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        LIVES.append(self)
        self.pid, self.sid = self.proc.pid, sid
        self.reg = os.path.join(SESS, "%d.json" % self.pid)
        self.state = os.path.join(HOME, "state", "%s.json" % sid)
        os.makedirs(os.path.dirname(self.state), exist_ok=True)
        with open(self.reg, "w") as fh:
            json.dump({"pid": self.pid, "sessionId": sid, "cwd": "/w", "startedAt": 1, "statusUpdatedAt": 5,
                       "procStart": proc_start(self.pid), "status": status, "name": code,
                       "tmux": "%s:@1.%s" % (code, pane)}, fh)
        with open(self.state, "w") as fh:
            json.dump({"session_id": sid, "state": state, "tmux_pane": pane, "updated_at": 1}, fh)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()      # only the sleep this test started (its recorded pid)
        self.proc.wait()
        for p in (self.reg, self.state):
            if os.path.exists(p):
                os.remove(p)


def close_lives():
    while LIVES:
        LIVES.pop().close()


def script(screens, seq=None, session="CP", panes=None):
    cfg = {"session": session, "screens": screens, "seq": seq or {}, "pane_pid": os.getpid(), "panes": panes or {}}
    with open(TCFG, "w") as fh:
        json.dump(cfg, fh)
    for p in (TCFG + ".state", LOG):
        if os.path.exists(p):
            os.remove(p)
    os.environ["FAKE_TMUX_CFG"] = TCFG


def sent():
    """The send-keys calls, as "key" strings, in order."""
    try:
        with open(LOG) as fh:
            return ["|".join(ln.rstrip("\n").split("|")[3:]) for ln in fh if ln.startswith("send-keys|")]
    except OSError:
        return []


def sent_to(pane):
    try:
        with open(LOG) as fh:
            return [ln for ln in fh if ln.startswith("send-keys|-t|%s|" % pane)]
    except OSError:
        return []


def reset_home():
    for n in os.listdir(HOME):
        if n.endswith(".lock") or n in ("events.jsonl", "snapshot.json", "resume-scan.json", "resume-scan.spawned", "alerts.json"):
            os.remove(os.path.join(HOME, n))


def C(**extra):
    cfg = fleet.load_fleet()
    if extra:
        cfg["account_switch"] = dict(cfg.get("account_switch") or {}, **extra)
    return account_switch.conf(cfg)


def home_text():
    """Every file under BOARD_HOME, as one string (the privacy checks)."""
    out = []
    for root, _dirs, files in os.walk(HOME):
        for n in files:
            try:
                with open(os.path.join(root, n), encoding="utf-8", errors="replace") as fh:
                    out.append(fh.read())
            except OSError:
                pass
    return "\n".join(out)


NEVER_ENTER = ("Exit Claude Code", "Change login", "Copy to", "Go Back")


# ----------------------------------------------------------------------------- classify
class ClassifyTest(unittest.TestCase):
    def setUp(self):
        write_fleet()

    def scr(self, text, **kw):
        return account_switch.classify(text.split("\n"), C(**kw))

    def test_dialog(self):
        s = self.scr(dialog())
        self.assertEqual((s.state, s.rows, s.cursor, s.same_org), ("dialog", ["exit", "change", "copy", "continue"], "exit", True))
        self.assertEqual(self.scr(dialog(2)).cursor, "copy")
        self.assertEqual(self.scr(dialog(3)).cursor, "continue")
        self.assertEqual(self.scr(dialog(rule=True)).state, "dialog", "a rule above the title is the dialog's frame")
        self.assertEqual(self.scr(dialog(numbered=True)).rows, ["exit", "change", "copy", "continue"])
        w = self.scr(dialog(3, wrap=True))
        self.assertEqual((w.state, w.rows, w.cursor, w.same_org), ("dialog", ["exit", "change", "copy", "continue"], "continue", True))

    def test_confirm(self):
        s = self.scr(confirm())
        self.assertEqual((s.state, s.rows, s.cursor, s.same_org), ("confirm", ["continue", "back"], "back", True))
        self.assertEqual(self.scr(confirm(0)).cursor, "continue")
        self.assertFalse(self.scr(confirm(orgs=False)).same_org, "a cut confirm text cannot tell the organisations")
        self.assertFalse(self.scr(confirm(b_org="Other Org")).same_org)

    def test_hint_case(self):
        for hint in ("Enter to confirm · Esc to exit", "ENTER TO CONFIRM · ESC TO EXIT", "enter to confirm · esc to exit"):
            self.assertEqual(self.scr(dialog(hint=hint)).state, "dialog", hint)
        for hint in ("Enter to confirm · Esc to cancel", "ENTER TO CONFIRM · ESC TO CANCEL"):
            self.assertEqual(self.scr(confirm(hint=hint)).state, "confirm", hint)

    def test_other_org(self):
        self.assertFalse(self.scr(dialog(b_org="Other Org")).same_org)
        self.assertFalse(self.scr(dialog(a_org="Example Org 2")).same_org)
        self.assertFalse(self.scr(dialog(a_org=None, b_org=None)).same_org, "no organisation label: cannot tell")
        self.assertEqual(self.scr(dialog(a_org=None, b_org=None)).state, "dialog")

    def test_transcript_never_counts(self):
        quoted = dialog().split("\n")[len(HEAD):]
        # the dialog's text quoted in a reply, above the input box
        t1 = "\n".join(HEAD + ["● The dialog reads:"] + quoted + ["", TOP, "❯" + NB, RULE, "  ⏵⏵ auto mode on"])
        self.assertEqual(self.scr(t1).state, "none")
        # ... while the session works
        t2 = "\n".join(HEAD + quoted + ["✻ Thinking… (3s · esc to interrupt)"])
        self.assertEqual(self.scr(t2).state, "none")
        # tool output that ends with it, then the box
        t3 = "\n".join(HEAD + ["● Bash(cat dialog.txt)"] + ["  ⎿  " + quoted[0]] + quoted[1:] + [TOP, "❯" + NB, RULE])
        self.assertEqual(self.scr(t3).state, "none")
        # a "●" line between the title and the hint: the title is older text
        t4 = dialog().replace("    Change login", "● Something Claude said")
        self.assertEqual(self.scr(t4).state, "none")
        # an input box between the title and the hint
        t5 = "\n".join(HEAD + quoted[:3] + [TOP, "❯ note", RULE, "  enter to confirm · esc to exit"])
        self.assertEqual(self.scr(t5).state, "none")
        for i, r in enumerate(REPROS):
            self.assertNotEqual(self.scr(r).state, "dialog", "repro %d:\n%s" % (i, r))
        # a dialog without its Started as / Logged in as lines above the rows is not it
        no_head = "\n".join(ln for ln in dialog(3).split("\n") if "Started as" not in ln and "Logged in as" not in ln)
        self.assertNotEqual(self.scr(no_head).state, "dialog")
        moved = dialog(3).split("\n")
        hdr = [ln for ln in moved if "Started as" in ln or "Logged in as" in ln]
        moved = [ln for ln in moved if ln not in hdr]
        moved[-2:-2] = hdr                                      # below the rows instead
        self.assertNotEqual(self.scr("\n".join(moved)).state, "dialog")
        self.assertEqual(self.scr(HEALTHY).state, "none")
        self.assertEqual(self.scr(WORKING).state, "none")
        self.assertEqual(self.scr("").state, "unknown")
        self.assertEqual(account_switch.classify(None, C()).state, "unknown")

    def test_rows_must_be_known(self):
        for scr in (dialog().replace("Exit Claude Code", "Leave"), dialog(1).replace("Exit Claude Code", "Leave"),
                    dialog().replace("Continue, and don't", "Proceed, and don't"), confirm().replace("Go Back", "Later"),
                    confirm(0).replace("Go Back", "Later")):
            self.assertIn(self.scr(scr).state, ("none", "unknown"), scr)
        # a highlighted line that is no known row: not the dialog at all
        odd = dialog(cursor=9).replace("    Change login", "  ❯ Something new")
        self.assertEqual(self.scr(odd).state, "none")

    def test_patterns_are_configurable(self):
        self.assertEqual(self.scr(dialog(), title_regex="nothing like it").state, "none")
        self.assertEqual(self.scr(dialog(), title_regex="([").state, "dialog", "a broken pattern falls back to its default")
        # a continue pattern that also matches Exit: Exit is still "exit" (tried first), never the target
        s = self.scr(dialog(), continue_regex="Exit|Continue, and")
        self.assertEqual(s.rows[0], "exit")

    def test_plan(self):
        self.assertEqual(account_switch.plan(self.scr(dialog())), ["Down", "Down", "Down", "Enter", "Up", "Enter"])
        self.assertEqual(account_switch.plan(self.scr(confirm())), ["Up", "Enter"])
        odd = dialog(cursor=9).replace("    Change login", "  ❯ Something new")
        self.assertEqual(account_switch.plan(self.scr(odd)), [], "no plan from an unknown highlighted row")


# ----------------------------------------------------------------------------- press flow
class PressTest(unittest.TestCase):
    def setUp(self):
        reset_home()
        write_fleet()

    def tearDown(self):
        close_lives()

    def go(self, *args):
        return board("resume", "--account", "CP", *args)

    def assert_safe(self):
        keys = sent()
        self.assertNotIn("Escape", keys, "Escape exits Claude Code on the dialog")
        self.assertTrue(all(k in ("Down", "Up", "Enter") for k in keys), keys)

    def test_dialog_to_continued(self):
        Live()
        script([dialog(0), dialog(1), dialog(2), dialog(3), confirm(1), confirm(0), HEALTHY])
        rc, out, err = self.go("--by", "tester")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("CP: continued [dialog]", out)
        self.assertEqual(sent(), ["Down", "Down", "Down", "Enter", "Up", "Enter"])
        ev = events()[-1]
        self.assertEqual((ev["result"], ev["state"], ev["keys"], ev["by"], ev["pane"], ev["reason_code"]),
                         ("continued", "dialog", ["Down", "Down", "Down", "Enter", "Up", "Enter"], "tester", "%42", None))
        self.assert_safe()

    def test_wrapped_and_numbered(self):
        Live()
        script([dialog(i, wrap=True, numbered=True) for i in range(4)] + [confirm(1), confirm(0), WORKING])
        rc, out, err = self.go()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(sent(), ["Down", "Down", "Down", "Enter", "Up", "Enter"])

    def test_from_confirm(self):
        Live()
        script([confirm(1), confirm(0), HEALTHY])
        rc, out, err = self.go()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(sent(), ["Up", "Enter"])

    def test_dialog_closes_without_confirm(self):
        Live()
        script([dialog(3), HEALTHY])
        rc, out, err = self.go()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(sent(), ["Enter"])

    def test_cut_confirm_after_the_dialog_still_continues(self):
        Live()
        script([dialog(3), confirm(1, orgs=False), confirm(0, orgs=False), HEALTHY])
        rc, out, err = self.go()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(sent(), ["Enter", "Up", "Enter"])

    def test_other_org_refused(self):
        Live()
        for scr in (dialog(b_org="Other Org"), dialog(a_org=None, b_org=None), confirm(orgs=False), confirm(b_org="Other Org")):
            script([scr])
            rc, out, _ = self.go()
            self.assertEqual(rc, 3, out)
            self.assertEqual(sent(), [])
            self.assertEqual(events()[-1]["reason_code"], "other_org")

    def test_not_on_dialog_refused(self):
        Live()
        quoted = dialog().split("\n")[len(HEAD):]
        for scr in (HEALTHY, WORKING, "\n".join(HEAD + quoted + [TOP, "❯" + NB, RULE]), *REPROS):
            script([scr])
            rc, out, _ = self.go()
            self.assertEqual(rc, 3, out)
            self.assertEqual(sent(), [])
            self.assertEqual(events()[-1]["reason_code"], "not_dialog")

    def test_highlight_that_does_not_move(self):
        Live()
        script([dialog(0), dialog(0)])
        rc, out, _ = self.go()
        self.assertEqual(rc, 5, out)
        self.assertEqual(sent(), ["Down"], "nothing after a move that did not happen")
        self.assertEqual(events()[-1]["result"], "partial")

    def test_highlight_that_jumps(self):
        Live()
        script([dialog(0), dialog(2)])
        rc, out, _ = self.go()
        self.assertEqual(rc, 5, out)
        self.assertEqual(sent(), ["Down"])
        self.assertIn("not on the next row", out)

    def test_wrong_row_before_enter(self):
        Live()
        # the walk sees the target highlighted; the read-back right before Enter shows "Copy to"
        script([dialog(0), dialog(1), dialog(2), dialog(3)], seq={"3": [dialog(3), dialog(2)]})
        rc, out, _ = self.go()
        self.assertEqual(rc, 5, out)
        self.assertEqual(sent(), ["Down", "Down", "Down"], "no Enter on Copy to")
        self.assertIn("before Enter", out)

    def test_go_back_never_pressed(self):
        Live()
        script([dialog(3), confirm(1), confirm(1)])               # Up does not reach Continue
        rc, out, _ = self.go()
        self.assertEqual(rc, 5, out)
        self.assertEqual(sent(), ["Enter", "Up"], "no Enter on Go Back")
        script([dialog(3), confirm(1), confirm(0)], seq={"2": [confirm(0), confirm(1)]})   # read back on Go Back
        rc, out, _ = self.go()
        self.assertEqual(rc, 5, out)
        self.assertEqual(sent(), ["Enter", "Up"])

    def test_exit_never_pressed(self):
        Live()
        # the highlight walks back to Exit instead of down: stopped at once
        script([dialog(1), dialog(0)])
        rc, out, _ = self.go()
        self.assertEqual(rc, 5, out)
        self.assertEqual(sent(), ["Down"])
        # an unknown highlighted row: nothing sent
        odd = dialog(cursor=9).replace("    Change login", "  ❯ Something new")
        script([odd])
        rc, out, _ = self.go()
        self.assertEqual(rc, 3, out)
        self.assertEqual(sent(), [])
        # whatever the patterns say, Enter is only ever pressed on the continue rows
        for ev in events():
            self.assertNotIn("Escape", ev["keys"])

    def test_dialog_still_there_after_enter(self):
        Live()
        script([dialog(3)])
        rc, out, _ = self.go()
        self.assertEqual(rc, 5, out)
        self.assertEqual(sent(), ["Enter"])
        self.assertIn("still there", out)

    def test_transient_read_is_not_the_next_screen(self):
        Live()
        # after Enter on the confirm one read shows a healthy box, then the confirm again
        script([confirm(1), confirm(0)], seq={"2": [HEALTHY, confirm(0)]})
        rc, out, _ = self.go()
        self.assertEqual(rc, 6, out)
        self.assertIn("unconfirmed", out)
        self.assertEqual(sent(), ["Up", "Enter"])
        # after Enter on the dialog one read shows no dialog, then the dialog again
        script([dialog(3)], seq={"1": [HEALTHY, dialog(3)]})
        rc, out, _ = self.go()
        self.assertEqual(rc, 5, out)
        self.assertIn("still there", out)
        self.assertEqual(sent(), ["Enter"])

    def test_bad_numbers_fall_back(self):
        write_fleet("  lines: lots\n  max_moves: many\n  step_seconds: soon\n  bottom_lines: -1\n  block_lines: null")
        Live()
        script([dialog(0)])
        rc, out, err = self.go("--dry-run")
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("Traceback", out + err)
        script([dialog(0), dialog(1), dialog(2), dialog(3), confirm(1), confirm(0), HEALTHY])
        rc, out, err = self.go()
        self.assertEqual(rc, 0, out + err)

    def test_confirm_does_not_close(self):
        Live()
        script([confirm(0)])
        rc, out, _ = self.go()
        self.assertEqual(rc, 6, out)
        self.assertEqual(sent(), ["Enter"])
        self.assertIn("unconfirmed", out)

    def test_dry_run_sends_nothing(self):
        Live()
        script([dialog(0)])
        rc, out, err = self.go("--dry-run")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("would send: Down Down Down Enter Up Enter", out)
        self.assertEqual(sent(), [])
        self.assertEqual((events()[-1]["result"], events()[-1]["dry_run"]), ("dry-run", True))

    def test_all_only_touches_sessions_on_the_dialog(self):
        Live()
        Live(code="QA", sid="s-qa", pane="%43")
        script([dialog(3), confirm(1), confirm(0), HEALTHY], panes={"%43": {"session": "QA", "screen": HEALTHY}})
        rc, out, err = board("resume", "--account", "--all")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("CP: continued", out)
        self.assertIn("QA: skipped", out)
        self.assertEqual(sent_to("%43"), [])
        script([HEALTHY], panes={"%43": {"session": "QA", "screen": HEALTHY}})
        rc, out, _ = board("resume", "--account", "--all", "--json")
        self.assertEqual(rc, 0, out)
        self.assertEqual({r["code"]: r["result"] for r in json.loads(out)}, {"CP": "skipped", "QA": "skipped"})
        self.assertEqual(sent(), [])

    def test_scan(self):
        Live()
        script([dialog(0)])
        rc, out, _ = board("resume", "--account", "--scan", "--json")
        self.assertEqual((rc, json.loads(out)), (0, {"CP": {"state": "dialog", "same_org": True}}))
        self.assertEqual(sent(), [])
        for s in SECRETS:
            self.assertNotIn(s, out)

    def test_guards(self):
        Live()
        script([dialog(3)], session="OTHER")
        rc, out, _ = self.go()
        self.assertEqual((rc, events()[-1]["reason_code"]), (3, "pane"), out)
        self.assertEqual(sent(), [])
        close_lives()
        script([dialog(3)])
        rc, out, _ = self.go()
        self.assertEqual((rc, events()[-1]["reason_code"]), (3, "offline"), out)
        self.assertEqual(board("resume", "--account")[0], 2)
        self.assertEqual(board("resume", "--account", "NOPE")[0], 2)
        self.assertEqual(board("resume", "--account", "CP", "--all")[0], 2)
        self.assertEqual(board("resume", "--account", "CP", "CP")[0], 2)
        self.assertEqual(board("resume", "--account", "--scan", "CP")[0], 2)
        self.assertEqual(sent(), [])

    def test_lock_held_refuses(self):
        import actions
        Live()
        script([dialog(3)])
        lock = actions.SessionLock(HOME, "CP")
        self.assertTrue(lock.acquire(0))
        try:
            rc, out, _ = self.go()
        finally:
            lock.release()
        self.assertEqual((rc, events()[-1]["reason_code"]), (3, "locked"), out)
        self.assertEqual(sent(), [])

    def test_audit_has_no_account_data(self):
        Live()
        for scr in ([dialog(0), dialog(1), dialog(2), dialog(3), confirm(1), confirm(0), HEALTHY], [dialog(b_org="Other Org")],
                    [confirm(1)], [dialog(0), dialog(0)]):
            script(scr)
            rc, out, err = self.go()
            for s in SECRETS:
                self.assertNotIn(s, out + err)
        raw = home_text()
        for s in SECRETS:
            self.assertNotIn(s, raw)


# ----------------------------------------------------------------------------- collector + alert
class CollectorTest(unittest.TestCase):
    def setUp(self):
        reset_home()
        write_fleet("  alert_minutes: 1")
        with open(os.path.join(CFG, "fleet.yaml")) as fh:      # the look every second
            body = fh.read().replace("limit_resume:\n", "limit_resume:\n  scan_seconds: 1\n")
        with open(os.path.join(CFG, "fleet.yaml"), "w") as fh:
            fh.write(body)

    def tearDown(self):
        close_lives()

    def collect(self, *flags):
        rc, out, err = run(sys.executable, os.path.join(REPO, "lib", "collect.py"), "--no-notify", *flags)
        self.assertEqual(rc, 0, out + err)
        with open(os.path.join(HOME, "snapshot.json")) as fh:
            return {s["code"]: s for s in json.load(fh)["sessions"]}

    def scanned(self, after=0, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.collect("--scan-limits")
            if int(resume.load_scan(HOME).get("at") or 0) > after and not resume.scan_running(HOME):
                return self.collect()
            time.sleep(0.2)
        self.fail("the background look did not finish")

    def test_account_on_the_row(self):
        Live()
        script([dialog(0)])
        rows = self.scanned()
        acct = rows["CP"]["account"]
        self.assertEqual((acct["state"], acct["same_org"]), ("dialog", True))
        self.assertNotIn("limit", rows["CP"], "the limit look of the same capture is separate")
        self.assertEqual(sent(), [], "the collector only looks")
        self.assertEqual(os.stat(os.path.join(HOME, "resume-scan.json")).st_mode & 0o777, 0o600)
        since = acct["since"]
        time.sleep(1.1)
        rows = self.scanned(after=resume.load_scan(HOME)["at"])
        self.assertEqual(rows["CP"]["account"]["since"], since, "the same dialog keeps its since")
        raw = home_text()
        for s in SECRETS:
            self.assertNotIn(s, raw)
        # another organisation: same_org false
        script([dialog(0, b_org="Other Org")])
        time.sleep(1.1)
        rows = self.scanned(after=resume.load_scan(HOME)["at"])
        self.assertFalse(rows["CP"]["account"]["same_org"])
        self.assertNotIn("Other Org", home_text())
        # continued from the board: the row follows at once
        script([dialog(3), confirm(1), confirm(0), HEALTHY])
        rows = self.scanned(after=resume.load_scan(HOME)["at"])
        self.assertEqual(rows["CP"]["account"]["state"], "dialog")
        self.assertEqual(board("resume", "--account", "CP")[0], 0)
        self.assertNotIn("account", self.collect()["CP"])

    def test_limit_and_account_share_the_look(self):
        live = Live()
        script([dialog(0)])
        row = {"code": "CP", "session_id": "s-cp", "pid": live.pid, "tmux_pane": "%42", "tmux": "CP:@1.%42", "state": "done"}
        doc = resume.scan(HOME, fleet.load_fleet(), [row], int(time.time() * 1000))
        self.assertEqual((doc["sessions"]["CP"]["state"], doc["sessions"]["CP"]["account"]["state"]), (None, "dialog"))
        with open(LOG) as fh:
            caps = [ln for ln in fh if ln.startswith("capture-pane")]
        self.assertEqual(len(caps), 1, "one capture per pane per look")
        resume.remember(HOME, {"code": "CP", "session_id": "s-cp"}, "idle", now=1000)
        self.assertEqual(resume.load_scan(HOME)["sessions"]["CP"]["account"]["state"], "dialog",
                         "a limit resume keeps the account look")
        resume.remember_account(HOME, {"code": "CP", "session_id": "s-cp"}, None, now=5000)
        e = resume.load_scan(HOME)["sessions"]["CP"]
        self.assertEqual((e["state"], e["at"], e["account"], e["account_at"]), ("idle", 1000, None, 5000),
                         "an account continue never renews the limit look")

    def test_alert(self):
        now = int(time.time() * 1000)
        snap = {"generated_at": now, "decisions": [], "sessions": [
            {"code": "CP", "state": "done", "account": {"state": "dialog", "same_org": True, "since": now - 5 * 60000}},
            {"code": "QA", "state": "done", "account": {"state": "confirm", "same_org": False, "since": now - 10000}}]}
        with open(os.path.join(HOME, "snapshot.json"), "w") as fh:
            json.dump(snap, fh)
        notify.tick(now=now, env={})
        with open(os.path.join(HOME, "alerts.json")) as fh:
            e = json.load(fh)[notify.ACCOUNT_KEY]
        self.assertEqual((e["level"], e["kind"]), ("warn", "account"))
        self.assertIn("1 session waiting on an account-switch dialog: CP", e["title"], "QA is too recent")
        first = e["sent"]["warn"]
        notify.tick(now=now + 120000, env={})                     # QA now old enough too: one alert, no resend
        with open(os.path.join(HOME, "alerts.json")) as fh:
            e = json.load(fh)[notify.ACCOUNT_KEY]
        self.assertIn("2 sessions waiting on an account-switch dialog: CP, QA", e["title"])
        self.assertEqual(e["sent"]["warn"], first, "deduped")
        with open(os.path.join(HOME, "alerts.json")) as fh:
            raw = fh.read() + "".join(json.dumps(x) for x in events(None))
        for s in SECRETS:
            self.assertNotIn(s, raw)
        for row in snap["sessions"]:
            row.pop("account")
        with open(os.path.join(HOME, "snapshot.json"), "w") as fh:
            json.dump(snap, fh)
        notify.tick(now=now + 180000, env={})
        with open(os.path.join(HOME, "alerts.json")) as fh:
            self.assertTrue(json.load(fh)[notify.ACCOUNT_KEY]["resolved"])

    def test_alert_off(self):
        self.assertIsNone(notify.account_alert([{"code": "CP", "account": {"state": "dialog", "since": 0}}], 10 ** 12, 0))
        self.assertIsNone(notify.account_alert([{"code": "a b", "account": {"state": "dialog", "since": 0}}], 10 ** 12, 1))


# ----------------------------------------------------------------------------- board-serve
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


try:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    HAVE_CRYPTO = True
except ImportError:  # pragma: no cover
    HAVE_CRYPTO = False

HOSTNAME = "board.example.com"
ROLES = {"owner": "own@example.net", "approver": "boss@example.net", "asker": "ann@example.net", "viewer": "viewer@example.net"}


def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def make_jwts():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = key.public_key().public_numbers()
    num = lambda n: b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))  # noqa: E731
    with open(os.path.join(TMP, "certs.json"), "w") as fh:
        json.dump({"keys": [{"kty": "RSA", "kid": "k1", "alg": "RS256", "n": num(pub.n), "e": num(pub.e)}]}, fh)

    def tok(email):
        now = int(time.time())
        h = b64(json.dumps({"alg": "RS256", "kid": "k1"}).encode())
        p = b64(json.dumps({"aud": ["AUD123"], "iss": "https://team.example.com", "exp": now + 3600, "iat": now,
                            "email": email}).encode())
        return h + "." + p + "." + b64(key.sign((h + "." + p).encode(), padding.PKCS1v15(), hashes.SHA256()))
    return {e: tok(e) for e in ROLES.values()}


SERVE_ERR = open(os.path.join(TMP, "serve.err"), "a")  # noqa: SIM115 - closed at exit


class ServeTest(unittest.TestCase):
    srv = None

    @classmethod
    def setUpClass(cls):
        cls.port, cls.tport = free_port(), free_port()
        tunnel = ""
        if HAVE_CRYPTO:
            cls.jwt = make_jwts()
            tunnel = ("  tunnel:\n    enabled: true\n    port: %d\n    hostname: %s\n    team_domain: team.example.com\n"
                      "    aud: AUD123\n    certs_url: file://%s/certs.json\n    allowed_emails: [%s]\n"
                      % (cls.tport, HOSTNAME, TMP, ", ".join(ROLES.values())))
        reset_home()
        write_fleet("serve:\n  port: %d\n%s" % (cls.port, tunnel),
                    top="owners: [local, %s]\naskers: [%s]\n" % (ROLES["owner"], ROLES["asker"]))
        with open(os.path.join(CFG, "fleet.yaml")) as fh:
            body = fh.read().replace("approvers: [local]", "approvers: [local, %s, %s]" % (ROLES["owner"], ROLES["approver"]))
        with open(os.path.join(CFG, "fleet.yaml"), "w") as fh:
            fh.write(body)
        cls.srv = subprocess.Popen([os.path.join(REPO, "bin", "board-serve"), "--quiet"],
                                   stdout=subprocess.DEVNULL, stderr=SERVE_ERR)
        for _ in range(100):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/api/state" % cls.port, timeout=1)
                return
            except (urllib.error.URLError, OSError):
                time.sleep(0.1)
        raise RuntimeError("board-serve did not start")

    @classmethod
    def tearDownClass(cls):
        if cls.srv:
            cls.srv.terminate()       # the server this class started (its recorded pid)
            cls.srv.wait()

    def tearDown(self):
        close_lives()

    def post(self, body, headers=None, path="/api/resume"):
        base = "http://127.0.0.1:%d" % self.port
        h = {"Content-Type": "application/json", "X-Board": "1", "Origin": base}
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def tunnel_get(self, who, path="/api/state"):
        hdrs = {"Host": HOSTNAME, "Cf-Access-Jwt-Assertion": self.jwt[who], "X-Board": "1", "Origin": "https://" + HOSTNAME}
        c = http.client.HTTPConnection("127.0.0.1", self.tport, timeout=30)
        c.request("GET", path, headers=hdrs)
        r = c.getresponse()
        raw = r.read().decode("utf-8", "replace")
        c.close()
        return r.status, raw

    def wait_event(self, n, kind="account-continue", timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            evs = events(kind)
            if len(evs) >= n:
                return evs
            time.sleep(0.2)
        return events(kind)

    def test_route_mode_account(self):
        st, js = self.post({"code": "CP", "mode": "other"})
        self.assertEqual((st, js.get("error")), (400, "bad_mode"), js)
        st, js = self.post({"code": "CP", "mode": ["account"]})
        self.assertEqual(st, 400, js)
        self.assertEqual(events(), [], "nothing ran for a refused request")
        Live()
        script([dialog(3), confirm(1), confirm(0), HEALTHY])
        st, js = self.post({"code": "CP", "mode": "account"})
        self.assertEqual((st, js["status"]), (200, "started"), js)
        ev = self.wait_event(1)[-1]
        self.assertEqual((ev["result"], ev["by"]), ("continued", "board:local"), ev)
        self.assertEqual(sent(), ["Enter", "Up", "Enter"])
        audit = [e for e in events("serve") if e.get("action") == "resume"]
        self.assertEqual((audit[-1]["result"], audit[-1]["mode"], audit[-1]["codes"]), ("ok", "account", ["CP"]))
        # without a mode: the usage-limit resume, never the account flow
        n = len(events("resume"))
        script([dialog(3)])
        st, js = self.post({"code": "CP"})
        self.assertEqual(st, 200, js)
        evs = self.wait_event(n + 1, kind="resume")
        self.assertEqual(evs[-1]["result"], "refused")
        self.assertEqual(sent(), [])

    @unittest.skipUnless(HAVE_CRYPTO, "python3 cryptography missing")
    def test_state_for_every_viewer(self):
        """Collector look → snapshot → /api/state for the owner, an approver, an asker, a viewer and
        local: the same `account` projection, and none of the account strings anywhere."""
        Live()
        script([dialog(0)])
        resume.scan(HOME, fleet.load_fleet(), [{"code": "CP", "session_id": "s-cp", "pid": LIVES[-1].pid, "tmux_pane": "%42",
                                                "tmux": "CP:@1.%42", "state": "done"}], int(time.time() * 1000))
        rc, out, err = run(sys.executable, os.path.join(REPO, "lib", "collect.py"), "--no-notify")
        self.assertEqual(rc, 0, out + err)
        want = None
        deadline = time.time() + 15
        for who in list(ROLES.values()) + ["local"]:
            while True:
                if who == "local":
                    with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % self.port, timeout=10) as r:
                        raw = r.read().decode()
                    st = 200
                else:
                    st, raw = self.tunnel_get(who)
                self.assertEqual(st, 200, (who, raw[:200]))
                rows = {s["code"]: s for s in json.loads(raw)["sessions"]}
                if rows.get("CP", {}).get("account") or time.time() > deadline:
                    break
                time.sleep(0.3)
            acct = rows["CP"].get("account")
            self.assertEqual((acct or {}).get("state"), "dialog", who)
            self.assertEqual(set(acct), {"state", "same_org", "since"}, who)
            want = want or acct
            self.assertEqual(acct, want, "the same projection for %s" % who)
            for s in (A, B, ORG):
                self.assertNotIn(s, raw, who)
        raw = home_text()
        for s in (A, B, ORG):
            self.assertNotIn(s, raw)


def tearDownModule():
    close_lives()
    SERVE_ERR.close()
    remove_tmp()


if __name__ == "__main__":
    unittest.main(verbosity=2 if "-v" in sys.argv else 1, argv=[a for a in sys.argv if a != "-v"])
