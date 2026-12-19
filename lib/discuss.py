#!/usr/bin/env python3
"""Discussion notes: what sessions said to each other about a board ask, a consensus, a message or a
free topic, recorded on purpose with `board discuss` (docs/contract.md, "Discussion notes").

A note is information. It is never a vote, never an approval and never counts toward consensus or a
committee decision: formal stances are only `board advise` and `board consensus vote`. Recording a
note changes no decision, sends no notification and relays nothing.

$BOARD_HOME/discuss/<id>.jsonl (0600), one record per line, written under discuss/discuss.lock:

  topic  {kind: "topic", title, from, to, at}         the first line of a t-… file only, never trimmed
  note   {id: "n-<ms>-<6hex>", topic, from, to, kind, text, reply_to, refs, at}      NOTE_KEYS

<id> is the thing discussed: a decision d-…, a consensus c-…, a message m-… (it must exist) or a free
topic t-… (`board discuss new`; its file starts with the topic line). Note kinds: propose, comment,
support, concern, question, link; none is a stance word. Text is at most 1000 characters, screened by
the secret guard (a request for a secret value is refused, exit 6), scrubbed, never relay-shaped
(messages.defang) and never claims the owner or the committee (messages.not_owner, not_committee);
reads scrub it again. --from must be the session the command runs in (lib/committee.py verify, as
`board advise`): otherwise exit 4, audited. This is not a security boundary: it stops a session from
writing under the wrong name by mistake.

Caps (each refusal exits 2, says when to retry and appends {type: "discuss", action: "refused",
reason} to events.jsonl): 200 notes per file (topic_cap), 20 t- topics per session in 30 days
(topics), 30 writes per session in 10 minutes (rate, kept in discuss/rate.json under the lock) and
20 MB for discuss/ (size, plus one `board-notify send --level warn --key discuss:full` a day).
Retention: 180 days, trimmed on write (the topic line always stays). Exit 8: the lock was busy.

Events never carry text: {type: "discuss", action: "note"|"new"|"refused", id, topic, from[, reason]}.

CLI (bin/board):
  board discuss ID --from CODE [--to A,B] [--kind K] [--reply-to NOTE_ID] [--ref REF]... --file F | "text"
  board discuss new --from CODE --title "topic" [--to A,B]          prints the new t-… id
  board discuss show ID [--json]
  board discuss ls [--json]
  discuss.py exists ID      exit 0 when ID names something that exists (board ask --ref)
"""
import contextlib
import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import committee  # noqa: E402
import done_tickets  # noqa: E402
import fleet  # noqa: E402
import guard  # noqa: E402
import messages  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
DIR = "discuss"
LOCK = os.path.join(DIR, "discuss.lock")
RATE = os.path.join(DIR, "rate.json")
KINDS = ("propose", "comment", "support", "concern", "question", "link")
STANCE_WORDS = ("agree", "object", "approve", "reject", "vote")
STANCE_HINT = "formal stance: board advise / board consensus vote"
NOTE_KEYS = ("id", "topic", "from", "to", "kind", "text", "reply_to", "refs", "at")
TOPIC_KEYS = ("kind", "title", "from", "to", "at")

ID_RE = re.compile(r"(?:[dcm]-[0-9]+-[a-z0-9]+|t-[0-9]+-[0-9a-f]{6})")
TOPIC_RE = re.compile(r"t-[0-9]+-[0-9a-f]{6}")
NOTE_RE = re.compile(r"n-[0-9]+-[0-9a-f]{6}")
LINK_RE = re.compile(r"(?:[dc]-[0-9]+-[a-z0-9]+|t-[0-9]+-[0-9a-f]{6})")    # board ask --ref, note refs
TICKET_RE = re.compile(r"[A-Z][A-Z0-9_]{0,19}-[0-9]{1,9}")
CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
NOT_COMMITTEE_RE = messages.NOT_COMMITTEE_RE

MAX_TEXT = 1000
MAX_TITLE = 200
MAX_TO = 20
MAX_REFS = 10
MAX_NOTES = 200                         # per file (topic_cap)
MAX_TOPICS = 20                         # t- topics per session per TOPICS_MS (topics)
TOPICS_MS = 30 * 24 * 3600 * 1000
RATE_MAX = 30                           # writes per session per RATE_MS (rate)
RATE_MS = 10 * 60 * 1000
MAX_BYTES = 20 * 1024 * 1024            # discuss/ in all (size)
FULL_NOTIFY_MS = 24 * 3600 * 1000       # the discuss:full alert, at most once a day from here
KEEP_MS = 180 * 24 * 3600 * 1000        # retention
SWEEP_MS = 24 * 3600 * 1000             # how often a write also trims the other files
LOCK_WAIT_S = 5.0


class Bad(ValueError):
    """Refused: exit `code` (2 usage or cap, 4 identity, 6 guard, 8 busy), message on stderr."""

    def __init__(self, msg, code=2, reason=None, topic=None):
        super().__init__(msg)
        self.code, self.reason, self.topic = code, reason, topic


def now_ms():
    v = os.environ.get("BOARD_NOW_MS")
    return int(v) if v and v.isdigit() else int(time.time() * 1000)


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _path(home, *rel):
    return os.path.join(home, *rel)


def file_of(home, tid):
    """The note file of ID; only a strictly valid id ever becomes a file name."""
    if not isinstance(tid, str) or not ID_RE.fullmatch(tid):
        raise Bad("invalid id %r: d-…, c-…, m-… or t-…" % fleet.safe_text(tid)[:80])
    return _path(home, DIR, tid + ".jsonl")


# ------------------------------------------------------------------ text
def _plain(s, one_line=False):
    """No control or format characters (newlines and tabs stay unless one_line)."""
    s = "" if s is None else str(s)
    out = []
    for ch in s:
        if ch in "\n\t" and not one_line:
            out.append(ch)
        elif unicodedata.category(ch) in ("Cc", "Cf"):
            out.append(" " if ch in "\n\r\t" else "")
        else:
            out.append(ch)
    return "".join(out).strip()


def clean(s, one_line=False):
    """Stored and shown text: scrubbed by the secret guard, never relay-shaped, never claiming the
    owner or the committee. Idempotent: reads run it again over what was stored."""
    t = guard.scrub(_plain(s, one_line)) or ""
    t = messages.defang(t)
    t = messages.not_owner(t)
    return messages.not_committee(t)


def stance_word(text):
    t = re.sub(r"\s+", "", text or "").lower()
    return t in STANCE_WORDS


# ------------------------------------------------------------------ storage
@contextlib.contextmanager
def locked(home, wait_s=LOCK_WAIT_S):
    os.makedirs(_path(home, DIR), mode=0o700, exist_ok=True)
    fd = os.open(_path(home, LOCK), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        end = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Bad("the discussion store is busy (discuss.lock); run the same command again",
                              code=8) from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def _read_raw(path):
    """(records, clean): every whole, parsable line; clean is False when a line was skipped (an
    incomplete last line, or one that does not parse)."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return [], True
    ok = True
    end = raw.rfind(b"\n") + 1
    if end != len(raw):
        ok = False                       # a partial last line: never read, dropped on the next rewrite
    out = []
    for ln in raw[:end].decode("utf-8", "replace").splitlines():
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except ValueError:
            ok = False
            continue
        if isinstance(r, dict):
            out.append(r)
        else:
            ok = False
    return out, ok


def _is_topic(r):
    return isinstance(r, dict) and r.get("kind") == "topic" and isinstance(r.get("title"), str)


def _is_note(r):
    return isinstance(r, dict) and isinstance(r.get("id"), str) and NOTE_RE.fullmatch(r["id"]) is not None \
        and r.get("kind") in KINDS


def load(home, tid):
    """(topic record or None, notes oldest first) of ID; the topic counts only as a t- file's first line."""
    rows, _ = _read_raw(file_of(home, tid))
    topic = rows[0] if rows and TOPIC_RE.fullmatch(tid) and _is_topic(rows[0]) else None
    notes = [r for r in (rows[1:] if topic else rows) if _is_note(r)]
    return topic, notes


def _rewrite(path, rows):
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


def _trim(tid, rows, now):
    """Retention: notes younger than KEEP_MS; a t- file's topic line always stays."""
    head = rows[:1] if rows and TOPIC_RE.fullmatch(tid) and _is_topic(rows[0]) else []
    notes = [r for r in rows[len(head):] if _is_note(r) and now - _int(r.get("at")) < KEEP_MS]
    return head + notes


def _append(home, tid, rec, now):
    """(lock held) one line on ID's file: O_APPEND, or a trim-and-rewrite when retention trimming is
    due (or a skipped line has to go)."""
    path = file_of(home, tid)
    rows, ok = _read_raw(path)
    keep = _trim(tid, rows, now)
    if not ok or len(keep) != len(rows):
        _rewrite(path, keep + [rec])
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _files(home):
    try:
        names = os.listdir(_path(home, DIR))
    except OSError:
        return []
    return sorted(n[:-6] for n in names if n.endswith(".jsonl") and ID_RE.fullmatch(n[:-6]))


def _sweep(home, now):
    """(lock held) retention over every file; a d-/c-/m- file left empty is removed."""
    for tid in _files(home):
        path = file_of(home, tid)
        rows, ok = _read_raw(path)
        keep = _trim(tid, rows, now)
        if ok and len(keep) == len(rows):
            continue
        try:
            if keep:
                _rewrite(path, keep)
            else:
                os.unlink(path)
        except OSError:
            pass


def _size(home):
    total = 0
    try:
        with os.scandir(_path(home, DIR)) as it:
            for e in it:
                with contextlib.suppress(OSError):
                    if e.is_file(follow_symlinks=False):
                        total += e.stat(follow_symlinks=False).st_size
    except OSError:
        pass
    return total


def _rate_load(home):
    try:
        with open(_path(home, RATE), encoding="utf-8") as fh:
            r = json.load(fh)
    except (OSError, ValueError):
        r = {}
    if not isinstance(r, dict):
        r = {}
    w = r.get("writes") if isinstance(r.get("writes"), dict) else {}
    r["writes"] = {k: [_int(t) for t in v if _int(t)] for k, v in w.items()
                   if isinstance(k, str) and CODE_RE.fullmatch(k) and isinstance(v, list)}
    return r


def _rate_save(home, r):
    path = _path(home, RATE)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(r, fh, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def _mins(ms):
    return max(1, -(-int(ms) // 60000))


def _notify_full(home):
    cmd = [os.path.join(REPO, "bin", "board-notify"), "send", "--level", "warn", "--key", "discuss:full",
           "--title", "[board] Discussion notes are full (%d MB): new notes are refused" % (MAX_BYTES // 1048576),
           "--body", "board discuss refuses new notes until retention (180 days) trims old ones or the owner "
                     "removes old files under the board's discuss/ directory."]
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


def _first_line(path):
    """The first line of a file, parsed (only a whole line); None when it cannot be read."""
    try:
        with open(path, "rb") as fh:
            ln = fh.readline(64 * 1024)
    except OSError:
        return None
    if not ln.endswith(b"\n"):
        return None
    try:
        r = json.loads(ln.decode("utf-8", "replace"))
    except ValueError:
        return None
    return r if isinstance(r, dict) else None


def _topics_of(home, code, now):
    """t- topics CODE opened in the last TOPICS_MS (their first line)."""
    n = 0
    for tid in _files(home):
        if not TOPIC_RE.fullmatch(tid):
            continue
        t = _first_line(file_of(home, tid))
        if _is_topic(t) and t.get("from") == code and now - _int(t.get("at")) < TOPICS_MS:
            n += 1
    return n


def _caps(home, code, tid, new_topic, now, r):
    """(lock held) the four caps, in the order size, rate, topics | topic_cap; raises Bad (exit 2)."""
    if _size(home) >= MAX_BYTES:
        if now - _int(r.get("full_notified_at")) >= FULL_NOTIFY_MS:
            r["full_notified_at"] = now
            with contextlib.suppress(OSError):
                _rate_save(home, r)
            _notify_full(home)
        raise Bad("the discussion store is full (%d MB); retry once retention (180 days) trims old notes, "
                  "or ask the owner to remove old topics" % (MAX_BYTES // 1048576), reason="size", topic=tid)
    mine = sorted(t for t in r["writes"].get(code, []) if 0 <= now - t < RATE_MS)
    if len(mine) >= RATE_MAX:
        wait = mine[-RATE_MAX] + RATE_MS - now
        raise Bad("%s wrote %d notes in the last %d minutes; retry in %d minute(s)"
                  % (code, len(mine), RATE_MS // 60000, _mins(wait)), reason="rate", topic=tid)
    if new_topic:
        if _topics_of(home, code, now) >= MAX_TOPICS:
            raise Bad("%s opened %d topics in the last 30 days; add notes to an existing topic, or retry once "
                      "the oldest is 30 days old" % (code, MAX_TOPICS), reason="topics", topic=tid)
    else:
        _, notes = load(home, tid)
        live = [n for n in notes if now - _int(n.get("at")) < KEEP_MS]
        if len(live) >= MAX_NOTES:
            oldest = min(_int(n.get("at")) for n in live)
            raise Bad("%s already has %d notes; retry in %d day(s), when the oldest passes retention, or start a "
                      "topic (board discuss new)" % (tid, MAX_NOTES, max(1, -(-(oldest + KEEP_MS - now) // 86400000))),
                      reason="topic_cap", topic=tid)


def _rate_note(r, code, now):
    r["writes"][code] = [t for t in r["writes"].get(code, []) if 0 <= now - t < RATE_MS] + [now]
    r["writes"] = {k: v for k, v in r["writes"].items() if any(0 <= now - t < RATE_MS for t in v)}


# ------------------------------------------------------------------ checks
def exists(home, tid):
    """ID names something that exists: a decision, a consensus, a message, or a topic (first line)."""
    if not isinstance(tid, str) or not ID_RE.fullmatch(tid):
        return False
    sub = {"d": "decisions", "c": "consensus", "m": "messages"}.get(tid[0])
    if sub:
        return os.path.isfile(_path(home, sub, tid + ".json"))
    return load(home, tid)[0] is not None


def audit(home, action, frm, topic=None, nid=None, reason=None, now=None):
    """No text, ever."""
    ev = {"ts": now if now is not None else now_ms(), "type": "discuss", "action": action}
    if nid:
        ev["id"] = nid
    if topic:
        ev["topic"] = topic
    ev["from"] = frm
    if reason:
        ev["reason"] = reason
    try:
        with open(_path(home, "events.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except OSError:
        pass


def fleet_code(name, what):
    m, codes = committee.canon_map()
    c = committee.canon(m, name)
    if not isinstance(name, str) or not CODE_RE.fullmatch(name) or c not in codes:
        raise Bad("%s %s is not a fleet.yaml session (a code or an alias); nothing recorded"
                  % (what, fleet.safe_text(name)[:64]))
    return c


def check_identity(home, code, topic):
    ok, found = committee.verify(home, code)
    if not ok:
        raise Bad("refused: --from %s, but this command does not run inside that session (found: %s); a session "
                  "records notes only as itself" % (code, fleet.safe_text(found or "none")[:64]),
                  code=4, reason="identity", topic=topic)


def parse_to(raw):
    out = []
    for part in ",".join(raw).split(","):
        p = part.strip()
        if not p:
            continue
        c = fleet_code(p, "--to")
        if c not in out:
            out.append(c)
    if len(out) > MAX_TO:
        raise Bad("--to names at most %d sessions" % MAX_TO)
    return out


def parse_refs(home, raw):
    out = []
    for r in raw:
        r = (r or "").strip()
        if LINK_RE.fullmatch(r):
            if not exists(home, r):
                raise Bad("--ref %s: no such decision, consensus or topic" % r)
        elif TICKET_RE.fullmatch(r):
            pass
        elif r.lower().startswith("https://"):
            why = done_tickets.url_problem(r)
            if why:
                raise Bad(why.replace("--url", "--ref"))
            r = done_tickets.clean_url(r)
        else:
            raise Bad("--ref is a d-…/c-…/t-… id, a ticket KEY (DEMO-123) or an https URL")
        if r and r not in out:
            out.append(r)
    if len(out) > MAX_REFS:
        raise Bad("at most %d --ref" % MAX_REFS)
    return out


def screen(home, text, frm, topic):
    why = guard.screen(text)
    if why:
        raise Bad("refused by the secret guard (%s); nothing recorded" % why, code=6, reason="guard", topic=topic)


# ------------------------------------------------------------------ writes
def add_note(home, tid, frm, text="", kind=None, to=(), reply_to=None, refs=(), now=None):
    """Record one note on ID. Returns the record. Raises Bad."""
    if not isinstance(tid, str) or not ID_RE.fullmatch(tid):
        raise Bad("invalid id %r: d-…, c-…, m-… or t-…" % fleet.safe_text(tid)[:80])
    text = text or ""
    if kind is None:
        kind = "link" if refs and not text.strip() else "comment"
    if kind not in KINDS:
        raise Bad("--kind is one of %s (%s)" % ("|".join(KINDS), STANCE_HINT))
    if stance_word(text):
        raise Bad("a note is not a stance (%s)" % STANCE_HINT)
    if not CODE_RE.fullmatch(frm or ""):
        raise Bad("invalid session code: %s" % fleet.safe_text(frm)[:64])
    code = fleet_code(frm, "--from")
    try:
        check_identity(home, code, tid)
    except Bad as exc:
        audit(home, "refused", code, topic=tid, reason=exc.reason, now=now)
        raise
    to = parse_to(list(to))
    if not exists(home, tid):
        raise Bad("%s: no such decision, consensus, message or topic" % tid)
    refs = parse_refs(home, list(refs))
    if not text.strip() and not refs:
        raise Bad("a note needs text (or --ref for a link)")
    if kind == "link" and not refs:
        raise Bad("--kind link needs --ref")
    if len(text) > MAX_TEXT:
        raise Bad("the note is longer than %d characters" % MAX_TEXT)
    if reply_to is not None and not NOTE_RE.fullmatch(reply_to):
        raise Bad("--reply-to is a note id (n-…)")
    try:
        screen(home, text, code, tid)
    except Bad as exc:
        audit(home, "refused", code, topic=tid, reason=exc.reason, now=now)
        raise
    text = clean(text)
    if not text.strip() and not refs:
        raise Bad("a note needs text (or --ref for a link)")
    now = now_ms() if now is None else int(now)
    with locked(home):
        r = _rate_load(home)
        if now - _int(r.get("swept_at")) >= SWEEP_MS:
            _sweep(home, now)
            r["swept_at"] = now
            _rate_save(home, r)          # saved now: a refused write must not sweep again
        try:
            _caps(home, code, tid, False, now, r)
        except Bad as exc:
            audit(home, "refused", code, topic=tid, reason=exc.reason, now=now)
            raise
        if reply_to is not None and not any(n.get("id") == reply_to for n in load(home, tid)[1]):
            raise Bad("--reply-to %s is not a note on %s" % (reply_to, tid))
        rec = {"id": "n-%d-%s" % (now, secrets.token_hex(3)), "topic": tid, "from": code, "to": to, "kind": kind,
               "text": text, "reply_to": reply_to, "refs": refs, "at": now}
        _append(home, tid, rec, now)
        _rate_note(r, code, now)
        _rate_save(home, r)
    audit(home, "note", code, topic=tid, nid=rec["id"], now=now)
    return rec


def new_topic(home, frm, title, to=(), now=None):
    """Open a free topic t-…; returns its id. Raises Bad."""
    if not CODE_RE.fullmatch(frm or ""):
        raise Bad("invalid session code: %s" % fleet.safe_text(frm)[:64])
    code = fleet_code(frm, "--from")
    try:
        check_identity(home, code, None)
    except Bad as exc:
        audit(home, "refused", code, reason=exc.reason, now=now)
        raise
    to = parse_to(list(to))
    title = _plain(title, one_line=True)
    if not title:
        raise Bad("a topic needs --title")
    if len(title) > MAX_TITLE:
        raise Bad("--title is longer than %d characters" % MAX_TITLE)
    if stance_word(title):
        raise Bad("a topic is not a stance (%s)" % STANCE_HINT)
    try:
        screen(home, title, code, None)
    except Bad as exc:
        audit(home, "refused", code, reason=exc.reason, now=now)
        raise
    title = clean(title, one_line=True)
    if not title.strip():
        raise Bad("a topic needs --title")
    now = now_ms() if now is None else int(now)
    with locked(home):
        r = _rate_load(home)
        if now - _int(r.get("swept_at")) >= SWEEP_MS:
            _sweep(home, now)
            r["swept_at"] = now
            _rate_save(home, r)          # saved now: a refused write must not sweep again
        try:
            _caps(home, code, None, True, now, r)
        except Bad as exc:
            audit(home, "refused", code, reason=exc.reason, now=now)
            raise
        while True:
            tid = "t-%d-%s" % (now, secrets.token_hex(3))
            if not os.path.lexists(file_of(home, tid)):
                break
        rec = {"kind": "topic", "title": title, "from": code, "to": to, "at": now}
        fd = os.open(file_of(home, tid), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _rate_note(r, code, now)
        _rate_save(home, r)
    audit(home, "new", code, topic=tid, nid=tid, now=now)
    return tid


# ------------------------------------------------------------------ reads
def note_view(n):
    """NOTE_KEYS only, text scrubbed again; always informal."""
    v = {k: n.get(k) for k in NOTE_KEYS}
    v["text"] = clean(n.get("text") or "")
    v["to"] = [c for c in (n.get("to") or []) if isinstance(c, str) and CODE_RE.fullmatch(c)]
    v["refs"] = [guard.scrub(r, structural=True) for r in (n.get("refs") or []) if isinstance(r, str)]
    v["at"] = _int(n.get("at"))
    v.update({"type": "note", "formal": False})
    return v


def topic_view(t):
    if not t:
        return None
    return {"title": clean(t.get("title") or "", one_line=True), "from": t.get("from"),
            "to": [c for c in (t.get("to") or []) if isinstance(c, str) and CODE_RE.fullmatch(c)],
            "at": _int(t.get("at"))}


def show(home, tid, now=None):
    now = now_ms() if now is None else int(now)
    if not exists(home, tid) and not os.path.isfile(file_of(home, tid)):
        raise Bad("%s: no such decision, consensus, message or topic" % tid)
    topic, notes = load(home, tid)
    notes = [n for n in notes if now - _int(n.get("at")) < KEEP_MS]
    return {"id": tid, "topic": topic_view(topic), "notes": [note_view(n) for n in notes]}


def ls(home, now=None):
    now = now_ms() if now is None else int(now)
    out = []
    for tid in _files(home):
        topic, notes = load(home, tid)
        notes = [n for n in notes if now - _int(n.get("at")) < KEEP_MS]
        if not notes and not topic:
            continue
        who = []
        for n in notes:
            if n.get("from") not in who and isinstance(n.get("from"), str):
                who.append(n["from"])
        last = max([_int(n.get("at")) for n in notes] + [_int(topic.get("at")) if topic else 0])
        out.append({"id": tid, "title": topic_view(topic)["title"] if topic else None, "notes": len(notes),
                    "from": who, "last_at": last})
    out.sort(key=lambda r: -r["last_at"])
    return out


# ------------------------------------------------------------------ CLI
USAGE = """usage: board discuss ID --from CODE [--to A,B] [--kind propose|comment|support|concern|question|link]
                     [--reply-to NOTE_ID] [--ref d-…|c-…|t-…|KEY|https://…]... --file PATH | "text"
       board discuss new --from CODE --title "topic" [--to A,B]
       board discuss show ID [--json] | board discuss ls [--json]
  a note on a board ask (d-…), consensus (c-…), message (m-…) or free topic (t-…): information only,
  never a vote, an approval or part of a consensus/committee (%s).
  --from must be the session this runs in (exit 4). Text: at most %d characters; a request for a secret
  value is refused (exit 6). Caps (exit 2): %d notes per topic, %d topics per session in 30 days, %d writes
  per session in 10 minutes, %d MB in all. Exit 8: busy, run it again.""" % (
    STANCE_HINT, MAX_TEXT, MAX_NOTES, MAX_TOPICS, RATE_MAX, MAX_BYTES // 1048576)


class Usage(Exception):
    pass


def _when(at):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(_int(at) / 1000))


def _parse(args, opts, multi=(), flags=()):
    pos, op, fl = [], {}, set()
    it = iter(args)
    for a in it:
        if a in flags:
            fl.add(a)
        elif a in opts or a in multi:
            try:
                v = next(it)
            except StopIteration:
                raise Usage() from None
            if a in multi:
                op.setdefault(a, []).append(v)
            elif a in op:
                raise Usage()
            else:
                op[a] = v
        elif a.startswith("--"):
            raise Usage()
        else:
            pos.append(a)
    return pos, op, fl


def _read_file(p):
    if not p or not os.path.isfile(p) or not os.access(p, os.R_OK):
        raise Bad("--file needs a readable file")
    with open(p, encoding="utf-8", errors="replace") as fh:
        return fh.read(MAX_TEXT * 4 + 1)


def _print_show(v):
    if v["topic"]:
        t = v["topic"]
        print(fleet.safe_text("%s  %s  (opened by %s %s%s)" % (v["id"], t["title"], t["from"], _when(t["at"]),
                                                              ", to " + ", ".join(t["to"]) if t["to"] else "")))
    else:
        print(v["id"])
    if not v["notes"]:
        print("  no notes")
    for n in v["notes"]:
        head = "%s  %s  %s%s%s" % (_when(n["at"]), n["from"], n["kind"], " → " + ", ".join(n["to"]) if n["to"] else "",
                                   "  (reply to %s)" % n["reply_to"] if n.get("reply_to") else "")
        print(fleet.safe_text("  " + head + "  [" + n["id"] + "]"))
        for ln in (n["text"] or "").splitlines():
            print("    " + fleet.safe_text(ln))
        if n["refs"]:
            print("    refs: " + fleet.safe_text(" ".join(n["refs"])))
    print("  notes are information only: never a vote or an approval")


def main(argv):
    args = argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0 if args else 2
    home = fleet.ensure_home()
    cmd = args[0]
    try:
        if cmd == "exists":
            return 0 if len(args) == 2 and exists(home, args[1]) else 1
        if cmd in ("show", "ls"):
            pos, _, fl = _parse(args[1:], (), flags=("--json",))
            if (cmd == "show" and len(pos) != 1) or (cmd == "ls" and pos):
                raise Usage()
            out = show(home, pos[0]) if cmd == "show" else ls(home)
            if "--json" in fl:
                print(json.dumps(out, ensure_ascii=False, indent=1))
            elif cmd == "show":
                _print_show(out)
            else:
                if not out:
                    print("no discussion notes yet")
                for r in out:
                    print(fleet.safe_text("%s  %s  %d note(s)  %s%s" % (
                        r["id"], _when(r["last_at"]), r["notes"], ", ".join(r["from"]) or "-",
                        "  " + r["title"] if r["title"] else "")))
            return 0
        if cmd == "new":
            pos, op, _ = _parse(args[1:], ("--from", "--title"), multi=("--to",))
            if pos or "--from" not in op or "--title" not in op:
                raise Usage()
            tid = new_topic(home, op["--from"], op["--title"], op.get("--to", []))
            print(tid)
            return 0
        if cmd.startswith("-"):
            raise Usage()
        pos, op, _ = _parse(args[1:], ("--from", "--kind", "--reply-to", "--file"), multi=("--to", "--ref"))
        if "--from" not in op or len(pos) > 1 or (pos and "--file" in op):
            raise Usage()
        text = _read_file(op["--file"]) if "--file" in op else (pos[0] if pos else "")
        rec = add_note(home, cmd, op["--from"], text, kind=op.get("--kind"), to=op.get("--to", []),
                       reply_to=op.get("--reply-to"), refs=op.get("--ref", []))
        print(rec["id"])
        sys.stderr.write("note recorded on %s (%s): information only, never a vote or an approval\n"
                         % (rec["topic"], rec["kind"]))
        return 0
    except Usage:
        sys.stderr.write(USAGE.split("\n  ", 1)[0] + "\n")
        return 2
    except Bad as exc:
        sys.stderr.write("board discuss: %s\n" % fleet.safe_text(exc))
        return exc.code
    except OSError as exc:
        sys.stderr.write("board discuss: the note was not written (%s)\n" % type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
