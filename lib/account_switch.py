#!/usr/bin/env python3
"""Continue sessions stuck on Claude Code's account-switch dialog (docs/contract.md, "Continue
after an account switch").

When the machine's Claude login changes, every running Claude Code session stops on its next turn
at a dialog that asks what to do with a session started under the other account:

  dialog   "This session belongs to another account", "Started as … (Org)", "Logged in as …
           (Org)" and the rows "Exit Claude Code", "Change login", "Copy to … and continue",
           "Continue, and don't ask again for … → …", above the "enter to confirm" hint.
  confirm  the share-history confirm that follows the last row: "Continue this session as …?",
           the rows "Continue" and "Go Back" ("Go Back" preselected), above the hint.

`board resume --account` reads the pane, recognizes the screen with patterns (fleet.yaml
account_switch, defaults for Claude Code 2.1.x) and walks it to "continue on this account":
on the dialog the cursor moves (Down / Up, one row at a time, the pane read again after each)
to the "Continue, and don't ask again" row, the highlighted row is checked again, then Enter; on
the confirm screen the cursor moves to "Continue", is checked again, then Enter. Then the dialog
must be gone. Escape is never sent (it exits Claude Code on the dialog), and Enter is never sent
on "Exit Claude Code", "Change login", "Copy to …" or "Go Back".

Only when both accounts belong to the same organisation (the label in parentheses after "Started
as" and "Logged in as" is equal): `same_org`. A session that moves to another organisation is
answered in the session, never from the board. The account names and the organisation are read
in memory only, to compare: never stored, logged, printed or served; only the boolean is kept.

Usage (bin/board runs these as `board resume --account ...`):
  account_switch.py CODE [CODE...] [--by WHO] [--dry-run] [--json]   these sessions
  account_switch.py --all [--by WHO] [--dry-run] [--json]            every running session on the
                                                                     dialog; the others skipped
  account_switch.py --scan [--json]                                  classify every running pane

Exit codes: 0 continued (also --dry-run of a dialog screen, and --all with nothing to do), 1 error,
            2 usage, 3 refused: nothing sent (reason_code not_dialog, other_org, offline, pane,
            locked), 5 partial: keys sent, the dialog not answered, 6 answered but the dialog did
            not close in time.

State: the collector's look shares $BOARD_HOME/resume-scan.json with lib/resume.py (an `account`
entry per session: {state, same_org, since}); every attempt and refusal appends {"type":
"account-continue", code, result, reason, reason_code, state, keys, by, dry_run, pane} to
events.jsonl. reason is a fixed text, never pane text.
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import actions  # noqa: E402
import fleet  # noqa: E402
import prefs  # noqa: E402

STATES = ("dialog", "confirm")
EXIT = {"continued": 0, "dry-run": 0, "skipped": 0, "refused": 3, "partial": 5, "unconfirmed": 6, "failed": 1}
MARK = "❯"
BULLET = ("●", "⏺")
MAX_CODES = 64
EVENT = "account-continue"
# The rows of each screen, in the order the patterns are tried, and the one row each walks to.
DIALOG_ROWS = (("exit", "exit_regex"), ("change", "change_login_regex"), ("copy", "copy_regex"),
               ("continue", "continue_regex"))
CONFIRM_ROWS = (("continue", "confirm_continue_regex"), ("back", "confirm_back_regex"))
TARGET = {"dialog": "continue", "confirm": "continue"}
NEVER = ("exit", "change", "copy", "back")   # rows Enter is never pressed on
# A line that starts like another picker's row (a pointer, a bullet, a box edge, "1."): never a
# wrapped part of one of the dialog's rows.
WRAP_NOT = re.compile(r"^(\d+[.)]\s|[›>▸▶►❯➜➤•●○◉◯*│|┃])")


class UsageError(ValueError):
    """A bad argument (exit 2)."""


def now_ms():
    return prefs.now_ms()


def conf(cfg):
    """account_switch settings over the defaults, plus the session_actions patterns
    (rule_regex) it shares."""
    out = dict(actions.conf(cfg))
    out.update(fleet.DEFAULTS["account_switch"])
    own = cfg.get("account_switch")
    out.update(own if isinstance(own, dict) else {})
    return out


def _rx(c, key):
    """A configured pattern (case-insensitive), or its default when it does not compile."""
    try:
        return re.compile(str(c.get(key) or fleet.DEFAULTS["account_switch"][key]), re.I)
    except re.error:
        return re.compile(str(fleet.DEFAULTS["account_switch"][key]), re.I)


def _text(line):
    """A row's text: the cursor mark and the surrounding blanks removed."""
    s = (line or "").replace("\u00a0", " ").strip()
    if s.startswith(MARK):
        s = s[len(MARK):].strip()
    return s


def _cursor(line):
    return (line or "").replace("\u00a0", " ").strip().startswith(MARK)


def _org(rx, text):
    """The `org` group of RX in TEXT, stripped; None when it does not match or has no such group."""
    m = rx.search(text or "")
    if not m:
        return None
    try:
        org = m.group("org")
    except IndexError:
        return None
    org = " ".join((org or "").split())
    return org or None


class Screen:
    """One look at a pane. state: dialog | confirm | none | unknown. rows: the row kinds in screen
    order; cursor: the kind of the highlighted row ("other" for a highlighted line that is no known
    row, None when none is highlighted). same_org: both organisation labels parsed and equal. No
    account text is kept on it."""

    def __init__(self, state, detail, rows=(), cursor=None, same_org=False):
        self.state, self.detail = state, detail
        self.rows, self.cursor, self.same_org = list(rows), cursor, bool(same_org)

    def index(self, kind):
        return self.rows.index(kind) if kind in self.rows else None


def _num(c, key, cast=int):
    """A numeric setting: the configured value, or its default when it is missing or not a
    number (a broken fleet.yaml never stops the CLI)."""
    try:
        v = cast(c.get(key))
        if v > 0:
            return v
    except (TypeError, ValueError):
        pass
    return cast(fleet.DEFAULTS["account_switch"][key])


def _footer(lines, c):
    """The index of the dialog's hint (footer_regex) when it is on one of the last
    `bottom_lines` non-blank lines of LINES, else None."""
    nonblank = [k for k, ln in enumerate(lines) if ln.strip()]
    if not nonblank:
        return None
    return next((k for k in reversed(nonblank[-_num(c, "bottom_lines"):])
                 if _rx(c, "footer_regex").search(lines[k])), None)


def _col(line):
    """The column a row's text starts at (after the indent and the cursor mark)."""
    ln = (line or "").replace("\u00a0", " ")
    k = len(ln) - len(ln.lstrip())
    if ln[k:].startswith(MARK):
        k += len(MARK)
        k += len(ln[k:]) - len(ln[k:].lstrip())
    return k


def _rows(body, table, c):
    """(rows, first, why) for BODY: rows = [(kind, cursor)] in screen order, first = the index in
    BODY of the first row. The rows must be the last content of BODY: after a row, only blank
    lines and at most 2 wrapped lines of that row (indented at least to the row's text) may
    follow before the next row or the end. A highlighted line that is no known row, or any other
    line among or after the rows, makes WHY a fixed text (then the screen is not the dialog)."""
    out, first, last_col, wraps = [], None, None, 0
    pats = [(kind, _rx(c, key)) for kind, key in table]
    for k, ln in enumerate(body):
        t = _text(ln)
        if not t:
            continue
        kind = next((kd for kd, rx in pats if rx.search(t)), None)
        if kind is not None:
            out.append((kind, _cursor(ln)))
            first = k if first is None else first
            last_col, wraps = _col(ln), 0
            continue
        if _cursor(ln):
            return out, first, "a highlighted line is not one of the dialog's rows"
        if first is None:
            continue                                  # text above the rows (the dialog's header)
        wraps += 1
        if wraps > 2 or _col(ln) < last_col or WRAP_NOT.match(t):
            return out, first, "other text among or below the dialog's rows"
    return out, first, None


def classify(lines, c):
    """The Screen on LINES (the last `lines` lines of the pane). Only a dialog at the bottom of
    the screen counts: its hint on one of the last few non-blank lines with nothing below it that
    looks like the transcript; its title within `block_lines` above; for the dialog, "Started as"
    and "Logged in as" between the title and the first row; its rows the last content before the
    hint (blank lines and at most 2 wrapped lines of a row between them); and between title and
    hint no assistant "●" line, no input-box rule, no echoed prompt and no highlighted line that
    is not one of its rows. The same text quoted in a transcript, also above another modal, is
    never it."""
    if lines is None:
        return Screen("unknown", "capture-pane failed")
    if not any(ln.strip() for ln in lines):
        return Screen("unknown", "the pane is empty")
    foot = _footer(lines, c)
    if foot is None:
        return Screen("none", "no account-switch dialog at the bottom of the screen")
    rule = actions._rx(c, "rule_regex")  # noqa: SLF001
    for ln in lines[foot + 1:]:
        s = ln.replace("\u00a0", " ").strip()
        if s and (actions._has(c, "busy_regex", [ln]) or rule.search(ln) or s.startswith(BULLET + (MARK, "✻", "⎿"))):  # noqa: SLF001
            return Screen("none", "the dialog text is part of the transcript, not the screen")
    top = max(0, foot - _num(c, "block_lines"))
    title_rx, confirm_rx = _rx(c, "title_regex"), _rx(c, "confirm_title_regex")
    title, state = None, None
    for k in range(foot - 1, top - 1, -1):
        t = _text(lines[k])
        if title_rx.search(t):
            title, state = k, "dialog"
            break
        if confirm_rx.search(t):
            title, state = k, "confirm"
            break
    if title is None:
        return Screen("none", "no account-switch dialog at the bottom of the screen")
    body = lines[title + 1:foot]
    for ln in body:
        s = ln.replace("\u00a0", " ").strip()
        if s.startswith(BULLET) or rule.search(ln):
            return Screen("none", "the dialog text is part of the transcript, not the screen")
    table = DIALOG_ROWS if state == "dialog" else CONFIRM_ROWS
    rows, first, why = _rows(body, table, c)
    if why:
        return Screen("none", why)
    kinds = [k for k, _ in rows]
    if state == "dialog":
        if "exit" not in kinds or "continue" not in kinds:
            return Screen("unknown", "the account-switch dialog's rows are not recognized")
        head = [_text(ln) for ln in body[:first]]
        srx, lrx, orx = _rx(c, "started_regex"), _rx(c, "logged_in_regex"), _rx(c, "org_regex")
        started = [t for t in head if srx.search(t)]
        logged = [t for t in head if lrx.search(t)]
        if not started or not logged:
            return Screen("unknown", "the account-switch dialog has no Started as / Logged in as lines above its rows")
        a, b = _org(orx, started[0]), _org(orx, logged[0])
        same = a is not None and b is not None and a == b
        detail = "the account-switch dialog is open"
    else:
        if "continue" not in kinds or "back" not in kinds:
            return Screen("unknown", "the account-switch confirm's rows are not recognized")
        # the confirm text names both accounts; it may wrap, so it is read as one line
        text = " ".join(_text(ln) for ln in [lines[title]] + body[:first] if _text(ln))
        m = _rx(c, "confirm_orgs_regex").search(text)
        same = False
        if m:
            try:
                a, b = " ".join(m.group("a").split()), " ".join(m.group("b").split())
                same = bool(a) and a == b
            except IndexError:
                same = False
        detail = "the account-switch confirm is open"
    hl = [k for k, cur in rows if cur]
    cursor = hl[0] if len(hl) == 1 else None
    return Screen(state, detail, kinds, cursor, same)


def plan(scr):
    """The keys a screen leads to (dry run): moves to the target row, Enter, and for the dialog
    the confirm's moves (not known before it shows) and Enter."""
    target = TARGET.get(scr.state)
    i = scr.index(scr.cursor) if scr.cursor not in (None, "other") else None
    j = scr.index(target) if target else None
    if i is None or j is None:
        return []
    moves = ["Down" if j > i else "Up"] * abs(j - i)
    return moves + ["Enter"] + (["Up", "Enter"] if scr.state == "dialog" else [])


# ------------------------------------------------------------------ one session

class Run:
    def __init__(self, cfg, row):
        self.c = conf(cfg)
        self.row = row
        self.pane = row.get("tmux_pane")
        self.nlines = _num(self.c, "lines")
        self.keys = []

    def look(self):
        return classify(actions._screen(self.pane, self.nlines), self.c)  # noqa: SLF001

    def send(self, key):
        self.keys.append(key)
        return actions._send(self.pane, key)  # noqa: SLF001

    def wait(self, pred, secs):
        """Polls the pane until PRED(screen) or SECS: the last screen."""
        deadline = time.time() + secs
        while True:
            actions._settle()  # noqa: SLF001
            scr = self.look()
            if pred(scr) or time.time() >= deadline:
                return scr
            _sleep()

    def wait_stable(self, pred, secs):
        """Like wait, but PRED must hold on two equal reads `stable_seconds` apart: one transient
        redraw is never taken for the next screen."""
        deadline = time.time() + secs
        gap = _num(self.c, "stable_seconds", float)
        while True:
            scr = self.wait(pred, max(0.0, deadline - time.time()))
            if not pred(scr):
                return scr
            time.sleep(gap)
            again = self.look()
            if pred(again) and _same(scr, again):
                return again
            if time.time() >= deadline:
                return again
            _sleep()

    def fail(self, reason):
        return ("partial" if self.keys else "refused"), reason

    def walk(self, scr):
        """Moves the highlight on SCR (dialog or confirm) to its target row, one row at a time,
        each move checked on the next screen. Returns (screen, None) or (None, (result, reason))."""
        state, target = scr.state, TARGET[scr.state]
        secs = _num(self.c, "step_seconds", float)
        for _ in range(_num(self.c, "max_moves") + 1):
            if scr.cursor == target:
                return scr, None
            i, j = scr.index(scr.cursor) if scr.cursor not in (None, "other") else None, scr.index(target)
            if i is None or j is None:
                return None, self.fail("no known row is highlighted on the %s; nothing more sent" % state)
            key = "Down" if j > i else "Up"
            if not self.send(key):
                return None, ("partial", "send-keys failed (%s)" % key)
            want = i + (1 if key == "Down" else -1)
            new = self.wait(lambda s, cur=scr.cursor: s.state != state or s.cursor != cur, secs)
            if new.state != state:
                return None, ("partial", "after %s the %s is gone (the screen shows %s); nothing more sent" % (key, state, new.state))
            if new.rows != scr.rows or new.cursor in (None, "other") or new.index(new.cursor) != want:
                return None, ("partial", "after %s the highlight is not on the next row; nothing more sent" % key)
            scr = new
        return None, ("partial", "the highlight did not reach the target row in %d moves" % _num(self.c, "max_moves"))

    def press(self, state, org_checked=False):
        """Reads the pane again, checks the highlighted row is the target (and no row Enter must
        never answer), then Enter. The organisations must match on this screen, unless
        ORG_CHECKED (the dialog a step earlier showed them; the confirm may cut its text).
        Returns None or (result, reason)."""
        scr = self.look()
        target = TARGET[state]
        if scr.state != state or scr.cursor != target or scr.cursor in NEVER:
            return self.fail("the highlighted row is not \"%s\" before Enter; nothing more sent" % target)
        if not (scr.same_org or org_checked):
            return self.fail("the accounts are not in the same organisation; answer in the session")
        if not self.send("Enter"):
            return "partial", "send-keys failed (Enter)"
        return None

    def go(self, scr):
        """Walks from SCR (dialog or confirm) to a closed dialog. Returns (result, reason)."""
        secs = _num(self.c, "confirm_seconds", float)
        checked = False
        if scr.state == "dialog":
            scr, err = self.walk(scr)
            if err:
                return err
            err = self.press("dialog")
            if err:
                return err
            scr = self.wait_stable(lambda s: s.state != "dialog", secs)
            if scr.state == "dialog":
                return "partial", "the dialog is still there after Enter; nothing more sent"
            if scr.state != "confirm":
                if scr.state == "none":
                    return "continued", "the dialog closed (no confirm screen)"
                return "partial", "after Enter the screen shows %s (%s); nothing more sent" % (scr.state, scr.detail)
            checked = True
        if actions.session_now(self.row)[0] is None:
            return "failed", "the session ended"
        scr, err = self.walk(scr)
        if err:
            return err
        err = self.press("confirm", org_checked=checked)
        if err:
            return err
        scr = self.wait_stable(lambda s: s.state not in STATES, secs)
        if scr.state in STATES:
            return "unconfirmed", "the %s is still there %gs after Enter; nothing more sent" % (scr.state, secs)
        if scr.state == "unknown" and scr.detail == "capture-pane failed":
            return "unconfirmed", "the pane could not be read after Enter"
        return "continued", "the account-switch dialog is closed"


def _sleep():
    actions._sleep("BOARD_ACTION_POLL", "0.5")  # noqa: SLF001


def _same(a, b):
    return (a.state, a.rows, a.cursor, a.same_org) == (b.state, b.rows, b.cursor, b.same_org)


def continue_one(home, cfg, row, by=None, dry_run=False, lock_wait=None):
    """(result, reason, state, keys) for one snapshot row, with every guard; audited (a fixed
    reason and reason_code; no pane text, no account text)."""
    import resume  # noqa: WPS433 - the shared scan file
    c = conf(cfg)
    state, keys, rcode = None, [], None
    code = str(row.get("code") or "")
    if not actions.CODE_RE.fullmatch(code):
        result, reason, rcode = "refused", "not a session code the board acts on", "not_dialog"
    elif not row.get("session_id") or not row.get("pid") or actions.session_now(row)[0] is None:
        result, reason, rcode = "refused", "the session is not running", "offline"
    elif not row.get("tmux_pane"):
        result, reason, rcode = "refused", "the session has no tmux pane", "pane"
    elif actions.check_pane(row, row["tmux_pane"]):
        result, reason, rcode = "refused", actions.check_pane(row, row["tmux_pane"]), "pane"
    else:
        lock = actions.SessionLock(home, code)
        try:
            wait = float(c.get("lock_wait_seconds") or 20) if lock_wait is None else lock_wait
        except (TypeError, ValueError):
            wait = 20.0
        if not lock.acquire(wait):
            result, reason, rcode = "refused", "another action runs on this session; nothing sent", "locked"
        else:
            try:
                r = Run(cfg, row)
                scr = r.look()
                state = scr.state
                if state not in STATES:
                    result, reason, rcode = "refused", "not on the account-switch dialog: %s; nothing sent" % scr.detail, "not_dialog"
                    if scr.detail != "capture-pane failed":
                        resume.remember_account(home, row, None)
                elif not scr.same_org:
                    result, reason, rcode = "refused", "the accounts are not in the same organisation (or it cannot be read); answer in the session; nothing sent", "other_org"
                elif dry_run:
                    keys = plan(scr)
                    result, reason = "dry-run", scr.detail
                else:
                    try:
                        result, reason = r.go(scr)
                    except Exception as exc:  # noqa: BLE001 - one session never stops the rest
                        result, reason = "failed", "error: %s" % exc.__class__.__name__
                    if result == "refused":
                        rcode = "other_org" if "organisation" in reason else "not_dialog"
                    keys = r.keys
                    after = r.look()
                    resume.remember_account(home, row, after if after.state in STATES else None)
            finally:
                lock.release()
    log(home, {"code": code, "result": result, "reason": reason, "reason_code": rcode, "state": state,
               "keys": keys, "by": by, "dry_run": bool(dry_run), "pane": row.get("tmux_pane")})
    return result, reason, state, keys


def log(home, ev):
    prefs._log(home, dict({"ts": now_ms(), "type": EVENT}, **ev))  # noqa: SLF001


def look(cfg, row, lines=None):
    """The Screen of one running session's pane, read-only (LINES: an already captured screen);
    None when it cannot be read."""
    if lines is None:
        pane = row.get("tmux_pane")
        if (not pane or not row.get("session_id") or not row.get("pid") or row.get("state") == "offline"
                or not actions.CODE_RE.fullmatch(str(row.get("code") or ""))):
            return None
        if actions.check_pane(row, pane):
            return None
        c = conf(cfg)
        lines = actions._screen(pane, _num(c, "lines"))  # noqa: SLF001
    return classify(lines, conf(cfg))


# ------------------------------------------------------------------ CLI

def run(home, cfg, codes=None, all_=False, by=None, dry_run=False):
    """[(code, result, reason, state, keys)]; --all reports the sessions not on the dialog as
    skipped (nothing sent, not audited)."""
    import resume  # noqa: WPS433
    out = []
    snap = resume.rows(home)
    if not all_:
        by_code = {r["code"]: r for r in snap}
        for code in codes:
            out.append((code,) + continue_one(home, cfg, by_code.get(code) or {"code": code}, by, dry_run))
        return out
    for r in snap:
        if not r.get("session_id") or r.get("state") == "offline" or not r.get("tmux_pane"):
            continue
        scr = look(cfg, r)
        if scr is None or scr.state not in STATES:
            out.append((r["code"], "skipped", "not on the account-switch dialog (%s)" % (scr.state if scr else "pane not readable"),
                        scr.state if scr else None, []))
            continue
        out.append((r["code"],) + continue_one(home, cfg, r, by, dry_run))
    return out


def exit_for(results):
    return max([EXIT.get(r[1], 1) for r in results] or [0])


def main(argv):
    import resume  # noqa: WPS433
    ap = argparse.ArgumentParser(prog="board resume --account",
                                 description="continue sessions stuck on Claude Code's account-switch dialog")
    ap.add_argument("codes", nargs="*", metavar="CODE")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("--by", default="cli")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    home = fleet.ensure_home()
    cfg = fleet.load_fleet()
    try:
        if args.scan:
            if args.codes or args.all or args.dry_run:
                raise UsageError("--scan takes no CODE, --all or --dry-run")
            found = {}
            for r in resume.rows(home):
                scr = look(cfg, r)
                if scr is not None:
                    found[r["code"]] = {"state": scr.state, "same_org": scr.same_org}
            if args.json:
                print(json.dumps(found, sort_keys=True))
            else:
                for code, v in sorted(found.items()):
                    print("%-16s %s%s" % (fleet.safe_text(code), v["state"],
                                          (" (same organisation)" if v["same_org"] else " (other organisation)") if v["state"] in STATES else ""))
            return 0
        if bool(args.codes) == bool(args.all):
            raise UsageError("give session CODEs or --all")
        if len(args.codes) > MAX_CODES or len(set(args.codes)) != len(args.codes):
            raise UsageError("at most %d distinct session CODEs" % MAX_CODES)
        known = {s["code"] for s in cfg["sessions"]} | {r["code"] for r in actions.snapshot_rows(home)}
        for code in args.codes:
            actions.check_code(code)
            if code not in known:
                raise UsageError("no such session: %s" % code)
        actions.check_by(args.by)
        results = run(home, cfg, args.codes, args.all, args.by, args.dry_run)
        if args.json:
            print(json.dumps([{"code": r[0], "result": r[1], "reason": r[2], "state": r[3], "keys": r[4]}
                              for r in results], ensure_ascii=False))
        else:
            if args.all and not results:
                print("no running session with a tmux pane")
            for code, result, reason, state, keys in results:
                extra = ""
                if args.dry_run and result == "dry-run":
                    extra = " — would send: %s, checking the screen after each key" % " ".join(keys)
                elif keys:
                    extra = " — sent: %s" % ", ".join(keys)
                print("%s: %s [%s] (%s)%s" % (fleet.safe_text(code), result, state or "-", fleet.safe_text(reason), extra))
        if args.dry_run:
            return 0 if all(r[1] in ("dry-run", "skipped") for r in results) else exit_for(results)
        return exit_for(results)
    except (UsageError, actions.UsageError) as exc:
        print("board: %s" % exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print("board: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
