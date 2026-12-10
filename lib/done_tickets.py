#!/usr/bin/env python3
"""Done tickets: an append-only log of tickets that were completed (docs/contract.md, "Done
tickets"), for the board's "Done tickets" list and `board ticket done --list`.

$BOARD_HOME/tickets/done.jsonl (0600), one record per line, written under tickets/done.lock:

  {id, at, provider|null, key, title, url|null, note|null, how, by|null, session|null, task_id|null}

`how` says where the completion came from:
  reported     a session said so: `board ticket done KEY --title T --from CODE` (the main source:
               sessions close tickets in their tracker directly)
  task_done    `board task done ID` on a task taken from a ticket
  maintain     `board task stage ID maintain` on such a task
  transition   a board transition (route or CLI) to a state whose status_category is done
  upstream     GET /api/tickets/<ref> saw the tracker say done while the board's take was active

Every source goes through record(): the title and the note are cleaned (one line, control
characters dropped, "[BOARD" defanged), scrubbed by the secret guard and cut to 200 characters; a
url is kept only when it is https and more than an origin (origin_only: https://host or
https://host/ names no ticket; reads drop such a url from older records too). A ticket already
recorded within 24 h (same KEY, and the same tracker or either one unnamed), or the same task at
any time, is a duplicate: nothing is written.
Retention: 90 days and at most 2000 records, trimmed on write.

The away window: `board away off` (and an owner-away file removed by hand) writes
$BOARD_HOME/away-last.json {since, until}; summary() tells the page how many tickets were done
while the owner is away, or during the last away period for 24 h after it ended.

CLI (bin/board): done_tickets.py task ID HOW    record a task's ticket (task_done|maintain); quiet
"""
import contextlib
import fcntl
import json
import os
import re
import secrets
import sys
import time
import unicodedata
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import away  # noqa: E402
import fleet  # noqa: E402
import guard  # noqa: E402
import messages  # noqa: E402

FILE = os.path.join("tickets", "done.jsonl")
LOCK = os.path.join("tickets", "done.lock")
AWAY_LAST = "away-last.json"
HOWS = ("reported", "task_done", "maintain", "transition", "upstream")
KEEP_MS = 90 * 24 * 3600 * 1000
KEEP_LINES = 2000
DEDUPE_MS = 24 * 3600 * 1000
AFTER_AWAY_MS = 24 * 3600 * 1000      # the badge keeps the last away period this long after it ended
TEXT_MAX = 200
PAGE_LIMIT = 50
PAGE_MAX = 100
URL_MAX = 500                         # bytes
KEY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._#-]{0,99}")      # the tickets KEY (lib/tickets)
NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")                 # a tracker name
CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,63}")     # a session code (or a board identity)
ID_RE = re.compile(r"k-[0-9]{1,16}-[0-9a-f]{6}")
URL_RE = re.compile(r"https://([^/?#\s\x00-\x1f\x7f\"'<>\\]+)[^\s\x00-\x1f\x7f\"'<>\\]*")
WS_RE = re.compile(r"\s+")
CTRL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


class Bad(ValueError):
    pass


def now_ms():
    v = os.environ.get("BOARD_NOW_MS")
    return int(v) if v and v.isdigit() else int(time.time() * 1000)


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def clean(s, n=TEXT_MAX):
    """One line of free text: no control or format characters (bidi overrides, zero-width), never
    relay-shaped (messages.defang: bracket and letter lookalikes too), scrubbed, at most n."""
    s = "" if s is None else str(s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    s = WS_RE.sub(" ", CTRL_RE.sub(" ", s)).strip()
    s = messages.defang(guard.scrub(s) or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def url_problem(u):
    """Why u is not a link the done log keeps, or None: https only, no user or password in it, at
    most URL_MAX bytes, no spaces, quotes or control characters."""
    u = u.strip() if isinstance(u, str) else ""
    m = URL_RE.fullmatch(u)
    if not m:
        return "--url must be an https URL"
    if "@" in m.group(1) or "%" in m.group(1):
        return "--url must not carry a user or password (no @ or % before the path)"
    if len(u.encode("utf-8")) > URL_MAX:
        return "--url is longer than %d bytes" % URL_MAX
    return None


def clean_url(u):
    """The link as stored: None when url_problem() refuses it; secret-looking query parameters and
    token values are redacted by the secret guard."""
    if not isinstance(u, str) or not u.strip() or url_problem(u):
        return None
    return guard.scrub(u.strip())


def origin_only(u):
    """True for a url that is only an origin, https://host[:port] with no path (or "/"), query or
    fragment: it names no ticket, so the done log neither keeps nor shows it."""
    if not isinstance(u, str) or not u.strip():
        return False
    try:
        p = urllib.parse.urlsplit(u.strip())
    except ValueError:
        return False
    return bool(p.netloc) and p.path in ("", "/") and not p.query and not p.fragment


def parse_ref(ref):
    """KEY or tracker:KEY -> (provider|None, KEY), or Bad."""
    ref = str(ref or "").strip()
    prov, key = ref.split(":", 1) if ":" in ref else (None, ref)
    if not KEY_RE.fullmatch(key) or (prov is not None and not NAME_RE.fullmatch(prov)):
        raise Bad("a ticket is KEY or tracker:KEY (KEY: letters, digits and . _ # -, at most 100)")
    return prov, key


def _path(home, rel):
    return os.path.join(home, rel)


@contextlib.contextmanager
def _locked(home, timeout_s=10.0):
    os.makedirs(os.path.join(home, "tickets"), mode=0o700, exist_ok=True)
    fd = os.open(_path(home, LOCK), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        end = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Bad("the done log is busy; try again") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def load(home):
    """Every record, oldest first (unreadable lines are skipped). The whole file: retention keeps
    it to KEEP_LINES records, and the newest are at its end."""
    try:
        with open(_path(home, FILE), "rb") as fh:
            raw = fh.read()
    except OSError:
        return []
    out = []
    for ln in raw.decode("utf-8", "replace").splitlines():
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("key"), str) and isinstance(r.get("id"), str):
            out.append(r)
    out.sort(key=lambda r: (_int(r.get("at")), r["id"]))
    return out


_CACHE = {}


def cached(home):
    """load() for readers (the page summary, GET /api/done-tickets), reused while the file's inode,
    size and mtime stay the same. record() always reads the file itself, under the lock."""
    try:
        st = os.stat(_path(home, FILE))
    except OSError:
        return []
    sig = (st.st_ino, st.st_size, st.st_mtime_ns)
    hit = _CACHE.get(home)
    if hit and hit[0] == sig:
        return list(hit[1])
    rows = load(home)
    _CACHE[home] = (sig, rows)
    return list(rows)


def _dup(rows, prov, key, task_id, now):
    for r in reversed(rows):
        if task_id and r.get("task_id") == task_id:
            return r
        if r.get("key") != key or now - _int(r.get("at")) >= DEDUPE_MS:
            continue
        if not prov or not r.get("provider") or r.get("provider") == prov:
            return r
    return None


def _rewrite(home, rows):
    path = _path(home, FILE)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def record(home, ref, title, how, by=None, url=None, note=None, session=None, task_id=None, now=None):
    """Append one done ticket. Returns (record, duplicate): duplicate is the earlier record when
    this one was not written (same KEY within 24 h, or the same task)."""
    if how not in HOWS:
        raise Bad("how must be one of %s" % ", ".join(HOWS))
    prov, key = parse_ref(ref)
    title = clean(title)
    if not title:
        raise Bad("a title is required")
    if by is not None and not (isinstance(by, str) and CODE_RE.fullmatch(by)):
        raise Bad("--from must be a session code (letters, digits and _ . : @ -, at most 64)")
    now = now_ms() if now is None else int(now)
    url = None if origin_only(url) else clean_url(url)
    rec = {"id": "k-%d-%s" % (now, secrets.token_hex(3)), "at": now, "provider": prov, "key": key,
           "title": title, "url": url, "note": clean(note) or None, "how": how, "by": by,
           "session": clean(session, 64) or None, "task_id": clean(task_id, 80) or None}
    with _locked(home):
        rows = load(home)
        dup = _dup(rows, prov, key, rec["task_id"], now)
        if dup:
            return dup, True
        keep = [r for r in rows if now - _int(r.get("at")) < KEEP_MS]
        if len(keep) >= KEEP_LINES or len(keep) != len(rows):
            _rewrite(home, keep[-(KEEP_LINES - 1):] + [rec])
        else:
            path = _path(home, FILE)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    _audit(home, rec)
    return rec, False


def _audit(home, rec):
    ev = {"ts": rec["at"], "type": "ticket", "action": "done", "provider": rec["provider"], "key": rec["key"],
          "how": rec["how"], "by": rec["by"], "id": rec["id"]}
    if rec.get("task_id"):
        ev["task_id"] = rec["task_id"]
    try:
        with open(os.path.join(home, "events.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except OSError:
        pass


def from_task(home, task, how, by=None):
    """A task taken from a ticket ended (how: task_done | maintain | transition | upstream).
    Returns (record, duplicate) or None when the task has no ticket. Never raises on bad data."""
    tk = task.get("ticket") if isinstance(task, dict) else None
    if not isinstance(tk, dict) or not isinstance(tk.get("key"), str):
        return None
    prov = tk.get("provider") if isinstance(tk.get("provider"), str) and NAME_RE.fullmatch(tk["provider"]) else None
    ref = "%s:%s" % (prov, tk["key"]) if prov else tk["key"]
    title = tk.get("title_at_take") or tk.get("title") or task.get("title") or tk["key"]
    try:
        return record(home, ref, title, how, by=by, url=tk.get("url"), session=task.get("owner"),
                      task_id=task.get("id"))
    except Bad:
        return None


def from_ticket(home, ticket, how, by=None, link=None):
    """A ticket (lib/tickets shape) reached done on the tracker through the board, or was seen done
    upstream while its take was active."""
    if not isinstance(ticket, dict) or ticket.get("status_category") != "done":
        return None
    link = link if isinstance(link, dict) else {}
    try:
        return record(home, "%s:%s" % (ticket.get("provider"), ticket.get("key")), ticket.get("title") or ticket.get("key"),
                      how, by=by if isinstance(by, str) and CODE_RE.fullmatch(by) else None, url=ticket.get("url"),
                      session=link.get("session"), task_id=link.get("task_id"))
    except Bad:
        return None


# ------------------------------------------------------------------ reads
def away_windows(home):
    """{current: {since}|None, last: {since, until}|None}."""
    rec = away.away_record(home)
    cur = {"since": rec.get("since")} if rec and rec.get("since") else None   # no since: no window
    last = None
    try:
        with open(_path(home, AWAY_LAST), encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict) and _int(d.get("since")) and _int(d.get("until")) >= _int(d.get("since")):
            last = {"since": _int(d["since"]), "until": _int(d["until"])}
    except (OSError, ValueError):
        pass
    return {"current": cur, "last": last}


def window_of(home, which):
    """(since, until|None) for "current" or "last", or None when there is no such period."""
    w = away_windows(home).get(which)
    if not w or not w.get("since"):
        return None
    return w["since"], w.get("until")


def _in(r, win):
    at = _int(r.get("at"))
    return win is not None and at >= win[0] and (win[1] is None or at <= win[1])


def view(r):
    """A record as read (GET /api/done-tickets, `--list`): an origin-only url, which records written
    before origin_only existed may hold, reads as null."""
    out = {k: r.get(k) for k in ("id", "at", "provider", "key", "title", "url", "note", "how", "by",
                                 "session", "task_id")}
    if origin_only(out["url"]):
        out["url"] = None
    return out


def page(home, before=None, limit=PAGE_LIMIT, window=None):
    """Newest first. before: (at, id) of the last record shown; window: (since, until|None).
    Returns {items, next}; next is "<at>.<id>" or None."""
    rows = cached(home)
    rows.reverse()
    if before is not None:
        at, rid = before
        rows = [r for r in rows if (_int(r.get("at")), r["id"]) < (at, rid)]
    if window is not None:
        rows = [r for r in rows if _in(r, window)]
    items = rows[:limit]
    nxt = "%d.%s" % (_int(items[-1].get("at")), items[-1]["id"]) if len(rows) > limit else None
    return {"items": [view(r) for r in items], "next": nxt}


def query(qs):
    """GET /api/done-tickets query: before, limit, away (each at most once). Returns (before,
    limit, away) or raises ValueError(detail)."""
    if set(qs) - {"before", "limit", "away"} or any(len(v) != 1 for v in qs.values()):
        raise ValueError("expected before, limit and away, each at most once")
    before = None
    if "before" in qs:
        m = re.fullmatch(r"([0-9]{1,16})\.(k-[0-9]{1,16}-[0-9a-f]{6})", qs["before"][0])
        if not m:
            raise ValueError("before is <at>.<id> from the previous page's next")
        before = (int(m.group(1)), m.group(2))
    limit = PAGE_LIMIT
    if "limit" in qs:
        v = qs["limit"][0]
        if not v.isdigit() or not 1 <= int(v) <= PAGE_MAX:
            raise ValueError("limit is 1..%d" % PAGE_MAX)
        limit = int(v)
    which = qs.get("away", [None])[0]
    if which is not None and which not in ("current", "last"):
        raise ValueError("away is current or last")
    return before, limit, which


def summary(home, now=None):
    """For the page state (no titles): the newest record's time, how many there are, the away
    windows, and the badge: tickets done while the owner is away, or during the last away period
    for 24 h after it ended (window: "current" | "last" | None)."""
    now = now_ms() if now is None else now
    rows = cached(home)
    wins = away_windows(home)
    which = "current" if wins["current"] else (
        "last" if wins["last"] and now - wins["last"]["until"] < AFTER_AWAY_MS else None)
    win = None
    if which == "current":
        win = (_int(wins["current"].get("since")), None)
    elif which == "last":
        win = (wins["last"]["since"], wins["last"]["until"])
    return {"latest_at": _int(rows[-1].get("at")) if rows else None, "total": len(rows), "away": wins,
            "badge_window": which, "badge": sum(1 for r in rows if _in(r, win)) if win else 0}


def write_away_last(home, since, until):
    """`board away off`: remember the period that just ended."""
    since, until = _int(since), _int(until)
    if not since or until < since:
        return
    path = _path(home, AWAY_LAST)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"since": since, "until": until}, fh)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def main(argv):
    """bin/board's helper: never a traceback for the user (the task change already happened)."""
    try:
        return _main(argv)
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("board: the done-tickets log was not updated (%s)\n" % type(exc).__name__)
        return 1


def _main(argv):
    home = fleet.board_home()
    if len(argv) == 4 and argv[1] == "task" and argv[3] in ("task_done", "maintain"):
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", argv[2]):
            return 2
        try:
            with open(os.path.join(home, "tasks", argv[2] + ".json"), encoding="utf-8") as fh:
                task = json.load(fh)
        except (OSError, ValueError):
            return 1
        r = from_task(home, task, argv[3])
        if r and not r[1]:
            sys.stderr.write("board: ticket %s recorded as done\n" % fleet.safe_text(r[0]["key"]))
        return 0
    if len(argv) == 4 and argv[1] == "away-last":
        write_away_last(home, argv[2], argv[3])
        return 0
    sys.stderr.write("usage: done_tickets.py task ID task_done|maintain | away-last SINCE UNTIL\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
