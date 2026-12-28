#!/usr/bin/env python3
"""board ticket — tracker tickets (fleet.yaml `tickets.trackers`).

usage: board ticket get REF [--refresh] [--json]
       board ticket doctor [--json]
       board ticket show REF [--json]
       board ticket take REF --session CODE --by WHO [--comment-file F | --no-comment] [--no-transition] [--no-assign] [--json]
       board ticket release REF --by WHO
       board ticket comment REF --by WHO --file F
       board ticket transition REF STATE --by WHO
       board ticket assign REF NAME --by WHO
       board ticket comment REF --session CODE --file F
       board ticket transition REF [STATE] --session CODE
       board ticket done REF --title TITLE --from CODE [--url URL] [--note TEXT]
       board ticket done --list [--limit N] [--json]

  get         REF is KEY (matched against every tracker's key_pattern) or tracker:KEY. Served from
              the cache for tickets.cache_ttl_seconds (60) unless --refresh. Every field is redacted
              (tracker tokens, then the secret guard) before it is printed or cached.
  doctor      each tracker: type, host, key pattern, capabilities, token set/unset (never a value).
  show        the take of a ticket (tickets/links/): status, session, task, who took it and whether
              they are an approver now. Exit 0 only for an active take. Workers check a
              [BOARD ticket] relay with it.
  take        an approver takes the ticket for session CODE: fresh fetch, task (board task new
              --ticket), link, a ticket relay for the operator, then the tracker's `take:` writes
              (comment with the "(via agent-switchboard)" footer, transition, assign). A failed
              tracker write leaves status "partial" (exit 0, failed ops on stderr).
  release     end an active take; the session is told.
  comment     post the file's text (scrubbed, plus the footer); transition / assign: the tracker's
              configured write. All writes: WHO must be in approvers.
  --by        speaks for an approver: refused (exit 4, nothing sent or written, audited, a high
              alert) when this runs under an agent session, except the operator's take of a take
              request an approver approved on the board (its request.ref, request.session and
              answered_by; no --comment-file). The owner runs these in a terminal, or on the board.
  --session   the session that holds an active take of the ticket, run from inside that session
              (its registered Claude process must be an ancestor of this command): a progress
              comment (footer "(via agent-switchboard, session CODE)") or the move to the tracker's
              take.transition (in progress) only. Never pass someone else's identity in --by.
  done        record that a ticket was completed (the board's "Done tickets" list): a session that
              moved REF to done in its tracker runs it with its own code in --from (a session of
              this board, else unknown_session, exit 2). No tracker call; the title and note are
              scrubbed and cut to 200 characters, the url must be https, without a user or
              password, at most 500 bytes; a url that is only an origin (https://host) is not
              stored (a warning, exit 0). The same KEY again within 24 h is a duplicate: nothing
              is written, exit 0. Under an agent session CODE must be that session (found by
              process ancestry; an alias counts), else exit 4, nothing recorded, audited.
              --list: the newest first (default 20, at most 100).

Exit codes: 0 ok, 1 error (upstream, auth, unconfigured, already taken, not taken; doctor: a
            tracker has problems; show: no active take), 2 usage, bad or unknown ref, ambiguous
            ref (candidates on stderr), bad value, unknown session, 3 not found, 4 not an approver
            (--session: not this session, or it holds no active take of the ticket; --by: under
            an agent session),
            5 rate limited (retry_after on stderr).
"""
import json
import os
import sys
import time

# Run as a script, this file's directory comes first on sys.path; use lib/ instead, so nothing
# here can shadow a standard module.
LIB = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path[0] = LIB

import done_tickets  # noqa: E402
import fleet  # noqa: E402
import tickets  # noqa: E402
from tickets import TicketError, writes  # noqa: E402

EXIT = {"ticket_not_found": 3, "ticket_rate_limited": 5, "unknown_ticket_ref": 2, "bad_ticket_ref": 2,
        "ticket_ambiguous": 2, "bad_transition": 2, "bad_comment": 2, "bad_body": 2, "unknown_session": 2,
        "ticket_unsupported": 2, "not_approver": 4, "no_approvers": 4, "not_this_session": 4, "not_your_ticket": 4}


def usage(out=sys.stdout):
    out.write(__doc__.split("\n\n", 1)[1].split("\n\nExit", 1)[0].strip() + "\n")


class Usage(Exception):
    pass


def parse(args, flags=(), opts=(), npos=1):
    """(positionals, {flag: True}, {opt: value}) or Usage."""
    pos, fl, op = [], {}, {}
    it = iter(args)
    for a in it:
        if a in flags:
            fl[a] = True
        elif a in opts:
            v = next(it, None)
            if v is None:
                raise Usage()
            op[a] = v
        elif a.startswith("-") and a != "-":
            raise Usage()
        else:
            pos.append(a)
    if len(pos) != npos:
        raise Usage()
    return pos, fl, op


def fail(exc):
    sys.stderr.write("board ticket: %s: %s\n" % (exc.code, fleet.safe_text(exc.detail)))
    if exc.candidates:
        sys.stderr.write("  candidates: %s\n" % ", ".join(exc.candidates))
    if exc.retry_after is not None:
        sys.stderr.write("  retry_after: %d s\n" % exc.retry_after)
    for k, v in sorted(exc.extra.items()):
        sys.stderr.write("  %s: %s\n" % (k, fleet.safe_text(v)))
    return EXIT.get(exc.code, 1)


def show(t):
    a = t.get("assignee") or {}
    lines = ["%s:%s  %s (%s)" % (t["provider"], t["key"], t.get("status") or "?", t.get("status_category")),
             "title:    %s" % t.get("title", ""),
             "assignee: %s" % (a.get("name") or a.get("id") or "-"),
             "updated:  %s" % (t.get("updated_at") or "-"),
             "url:      %s" % (t.get("url") or "-")]
    if t.get("excerpt"):
        lines += ["", t["excerpt"]]
    return "\n".join(fleet.safe_text(ln) for ln in lines)


def read_file(path):
    if path == "-":
        return sys.stdin.read()
    if not os.path.exists(path) or os.path.isdir(path):
        raise Usage()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def cmd_get(args):
    (ref,), fl, _ = parse(args, flags=("--json", "--refresh"))
    t = tickets.get(ref, refresh="--refresh" in fl, by="local", via="cli")
    print(json.dumps(t, ensure_ascii=False, indent=1) if "--json" in fl else show(t))
    return 0


def cmd_doctor(args):
    _, fl, _ = parse(args, flags=("--json",), npos=0)
    rows = tickets.redact_tree(tickets.doctor())
    if "--json" in fl:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    elif not rows:
        print("no trackers configured (fleet.yaml tickets.trackers)")
    for r in ([] if "--json" in fl else rows):
        tok = r.get("token")
        print("%s %s (%s)%s%s  key_pattern %s  can %s" % (
            "ok  " if r["ok"] else "FAIL", r["name"], r["type"] or "?", "  host " + r["host"] if r.get("host") else "",
            "  token " + tok + (" (%s)" % r["token_source"] if r.get("token_source") else "") if tok else "",
            r.get("key_pattern"), ",".join(r.get("capabilities") or []) or "-"))
        for p in r["problems"]:
            print("     - %s" % p)
        for w in r.get("warnings") or []:
            print("     ! %s" % w)
    return 0 if all(r["ok"] for r in rows) else 1


def cmd_show(args):
    (ref,), fl, _ = parse(args, flags=("--json",))
    home = fleet.ensure_home()
    rows = writes.links(home, ref)
    cfg = fleet.load_fleet()
    for d in rows:
        d["taken_by_approver"] = writes.is_approver(d.get("taken_by"), cfg)
    rows = tickets.redact_tree(rows)
    if "--json" in fl:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    elif not rows:
        print("%s: never taken" % fleet.safe_text(ref))
    for d in ([] if "--json" in fl else rows):
        up = ", ".join("%s %s" % (u.get("op"), u.get("result")) for u in d.get("upstream") or []) or "-"
        print("\n".join(fleet.safe_text(x) for x in (
            "%s:%s  %s" % (d.get("provider"), d.get("key"), d.get("status")),
            "session:   %s" % d.get("session"),
            "task:      %s" % d.get("task_id"),
            "taken_by:  %s (approver now: %s)" % (d.get("taken_by"), "yes" if d["taken_by_approver"] else "no"),
            "taken_at:  %s" % d.get("taken_at"),
            "message:   %s" % d.get("msg_id"),
            "upstream:  %s" % up)))
    active = [d for d in rows if d.get("status") == "active"]
    if len(active) > 1:
        sys.stderr.write("board ticket: several trackers have an active take; use tracker:KEY\n")
        return 2
    return 0 if active else 1


class Refused(Exception):
    """act_guard refused a `--by` write (already audited and alerted); exit 4, nothing written."""


def operator_take(home, ref, session, by):
    """The operator's form of `board ticket take` (prompts/board-operator.md, "Take requests from the
    API"): an approver approved a ticket_take_request on the board, and the take names exactly its
    request.ref, request.session and answered_by. Anything else is not the operator's to run."""
    import glob  # noqa: PLC0415
    want = str(by or "").strip().lower()
    for path in glob.glob(os.path.join(home, "decisions", "*.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        req = d.get("request") if isinstance(d, dict) else None
        if not isinstance(req, dict) or d.get("kind") != "ticket_take_request" or d.get("status") != "answered" \
                or str(d.get("answer") or "").strip().lower() != "approve":
            continue
        if req.get("ref") == ref and req.get("session") == session and want \
                and str(d.get("answered_by") or "").strip().lower() == want:
            return True
    return False


def by_guard(action, ref, operator_form=False):
    """A `--by` write speaks for an approver: refused under an agent session unless it is the
    operator in its own form (lib/committee.py act_guard). Refusals are audited and alerted
    (guard:impersonation:ticket-ACTION:REF) without the --by value; the check failing refuses too."""
    home = fleet.ensure_home()
    what = "ticket-" + action
    committee = None
    try:
        import committee  # noqa: PLC0415 - lib/committee.py
        ok, via, found = committee.act_guard(home, None, operator_form)
    except Exception as exc:  # noqa: BLE001 - fail closed, said as such
        if committee is not None:
            committee.refuse_check_failed(home, what, ref, type(exc).__name__)
        sys.stderr.write("board ticket: refused — the guard check failed (%s); nothing sent or written\n" % type(exc).__name__)
        raise Refused() from None
    if ok:
        return
    sess = committee.refuse_impersonation(home, what, ref, via, found)
    if via == "operator-form":
        sys.stderr.write("board ticket: refused — the operator runs only `board ticket take` for a take request an "
                         "approver approved on the board (its ref, session and answered_by; no --comment-file); "
                         "nothing sent or written\n")
    else:
        sys.stderr.write("board ticket: refused — --by speaks for an approver, and this runs under an agent session "
                         "(%s); approvers act on the board; a session uses --session for its own take; nothing sent "
                         "or written\n" % (sess or "unregistered"))
    raise Refused()


def from_guard(home, ref, code):
    """`board ticket done --from CODE` under an agent session: CODE must be the session this runs in
    (lib/committee.py caller_session, by ancestry; an alias counts as its code), never only what it
    claims. The owner's terminal (no agent ancestor) may name any session; board-serve never runs
    this. The walk starts at this process's parent (bin/board's subshell), never at a pid it is
    told. Refused: audited and a warn alert (guard:impersonation:ticket-done:REF), never CODE."""
    committee = None
    try:
        import committee  # noqa: PLC0415 - lib/committee.py
        start = os.getppid()
        if not committee.agent_ancestor(home, start=start):
            return True
        found = committee.caller_session(home, start=start)
        m, _codes = committee.canon_map()
        tmux = committee.caller_tmux(home, start=start)
        reserved = False
        if tmux and committee.is_operator(home, tmux):
            # the operator reports as itself: told by its tmux session, never by a name it was given
            if committee.canon(m, tmux) == committee.canon(m, code):
                return True
        else:
            # a session renamed cli, local, an owner, an approver or the operator's code is never
            # itself under that name (lib/committee.py reserved_self)
            reserved = bool(found) and committee.reserved_self(home, found)
            if found and not reserved and committee.canon(m, found) == committee.canon(m, code):
                return True
    except Exception as exc:  # noqa: BLE001 - fail closed, said as such
        if committee is not None:
            committee.refuse_check_failed(home, "ticket-done", ref, type(exc).__name__)
        sys.stderr.write("board ticket: refused — the guard check failed (%s); nothing recorded\n" % type(exc).__name__)
        return False
    sess = committee.refuse_impersonation(home, "ticket-done", ref, "reserved-name" if reserved else "agent-session",
                                          found, level="warn")
    sys.stderr.write("board ticket: refused — --from must be the session this runs in (%s); a session reports only "
                     "its own done tickets; nothing recorded\n" % (sess or "unregistered"))
    return False


def cmd_take(args):
    (ref,), fl, op = parse(args, flags=("--json", "--no-comment", "--no-transition", "--no-assign"),
                           opts=("--session", "--by", "--comment-file"))
    if "--session" not in op or "--by" not in op or ("--comment-file" in op and "--no-comment" in fl):
        raise Usage()
    # the operator's form never carries its own comment text (the tracker's take.comment, or none)
    by_guard("take", ref, "--comment-file" not in op
             and operator_take(fleet.ensure_home(), ref, op["--session"], op["--by"]))
    text = read_file(op["--comment-file"]) if "--comment-file" in op else None
    r = writes.take(ref, op["--session"], op["--by"], via="cli", comment_text=text,
                    do_comment="--no-comment" not in fl, do_transition="--no-transition" not in fl,
                    do_assign="--no-assign" not in fl)
    if "--json" in fl:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        print("%s %s task %s message %s" % (r["status"], fleet.safe_text(ref), r["task_id"], r["msg_id"]))
    if r["failed"]:
        sys.stderr.write("board ticket: tracker writes failed: %s (the take stands)\n" % ", ".join(r["failed"]))
    return 0


def cmd_release(args):
    (ref,), _, op = parse(args, opts=("--by",))
    if "--by" not in op:
        raise Usage()
    by_guard("release", ref)
    r = writes.release(ref, op["--by"], via="cli")
    print("released %s:%s message %s" % (r["link"]["provider"], r["link"]["key"], r["msg_id"]))
    return 0


def cmd_write(cmd, args):
    if cmd in ("comment", "transition") and "--session" in args:
        return cmd_session_write(cmd, args)
    if cmd == "comment":
        (ref,), _, op = parse(args, opts=("--by", "--file"))
        if "--by" not in op or "--file" not in op:
            raise Usage()
        by_guard(cmd, ref)
        r = writes.comment(ref, read_file(op["--file"]), op["--by"], via="cli")
    else:
        (ref, value), _, op = parse(args, opts=("--by",), npos=2)
        if "--by" not in op:
            raise Usage()
        by_guard(cmd, ref)
        r = getattr(writes, cmd)(ref, value, op["--by"], via="cli")
    t = r.get("ticket")
    print("ok %s%s" % (cmd, " -> %s (%s)" % (t.get("status"), t.get("status_category")) if t else ""))
    return 0


def cmd_session_write(cmd, args):
    """The session's own taken ticket (owner decision Q4): no --by, never another identity."""
    if cmd == "comment":
        (ref,), _, op = parse(args, opts=("--session", "--file"))
        if "--file" not in op:
            raise Usage()
        r = writes.session_comment(ref, read_file(op["--file"]), op["--session"])
    else:
        pos, _, op = parse(args, opts=("--session",), npos=len([a for a in args if not a.startswith("-")]) - 1)
        if len(pos) not in (1, 2):
            raise Usage()
        r = writes.session_transition(pos[0], op["--session"], to=pos[1] if len(pos) == 2 else None)
    t = r.get("ticket")
    print("ok %s as session %s%s" % (cmd, op["--session"], " -> %s (%s)" % (t.get("status"), t.get("status_category")) if t else ""))
    return 0


def cmd_done(args):
    if "--list" in args:
        _, fl, op = parse(args, flags=("--list", "--json"), opts=("--limit",), npos=0)
        lim = op.get("--limit", "20")
        if not lim.isdigit() or not 1 <= int(lim) <= done_tickets.PAGE_MAX:
            sys.stderr.write("board ticket: --limit is 1..%d\n" % done_tickets.PAGE_MAX)
            return 2
        items = done_tickets.page(fleet.ensure_home(), limit=int(lim))["items"]
        if "--json" in fl:
            print(json.dumps(items, ensure_ascii=False, indent=1))
        elif not items:
            print("no done tickets yet")
        for r in ([] if "--json" in fl else items):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime((r.get("at") or 0) / 1000))
            ref = "%s:%s" % (r["provider"], r["key"]) if r.get("provider") else r["key"]
            line = "%s  %-14s %s  (%s%s)" % (when, ref, r.get("title") or "", r.get("how"),
                                             ", " + r["by"] if r.get("by") else "")
            print(fleet.safe_text(line))
            for extra in (r.get("note"), r.get("url")):
                if extra:
                    print("                  " + fleet.safe_text(extra))
        return 0
    (ref,), _, op = parse(args, opts=("--title", "--from", "--url", "--note"))
    if "--title" not in op or "--from" not in op:
        raise Usage()
    why = done_tickets.url_problem(op["--url"]) if "--url" in op else None
    if why:
        sys.stderr.write("board ticket: %s\n" % why)
        return 2
    if "--url" in op and done_tickets.origin_only(op["--url"]):
        # a bare https://host names no ticket: warn, keep going without it (never fail the caller)
        sys.stderr.write("board ticket: warning: --url is only an origin (no path); not stored. Give the "
                         "ticket's own page, or leave --url out: the board links the KEY itself when "
                         "fleet.yaml has a ticket link template\n")
        op.pop("--url")
    home = fleet.ensure_home()
    if not from_guard(home, ref, op["--from"]):
        return 4
    if not writes.known_session(home, op["--from"]):
        sys.stderr.write("board ticket: unknown_session: --from %s is not a session on this board (fleet.yaml or the "
                         "snapshot)\n" % fleet.safe_text(op["--from"])[:64])
        return 2
    try:
        rec, dup = done_tickets.record(home, ref, op["--title"], "reported", by=op["--from"], session=op["--from"],
                                       url=op.get("--url"), note=op.get("--note"))
    except done_tickets.Bad as exc:
        sys.stderr.write("board ticket: %s\n" % fleet.safe_text(exc))
        return 2
    ref = "%s:%s" % (rec["provider"], rec["key"]) if rec.get("provider") else rec["key"]
    if dup:
        print("%s already recorded as done (%s, %s); nothing written" % (
            fleet.safe_text(ref), rec.get("how"), time.strftime("%Y-%m-%d %H:%M", time.localtime((rec.get("at") or 0) / 1000))))
    else:
        print("done %s recorded (%s)" % (fleet.safe_text(ref), rec["id"]))
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        usage()
        return 0 if argv else 2
    if "-h" in argv or "--help" in argv:
        usage()
        return 0
    cmd, rest = argv[0], argv[1:]
    table = {"get": cmd_get, "doctor": cmd_doctor, "show": cmd_show, "take": cmd_take, "release": cmd_release,
             "done": cmd_done}
    try:
        if cmd in table:
            return table[cmd](rest)
        if cmd in ("comment", "transition", "assign"):
            return cmd_write(cmd, rest)
        raise Usage()
    except Usage:
        usage(sys.stderr)
        return 2
    except Refused:
        return 4
    except TicketError as exc:
        return fail(exc)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
