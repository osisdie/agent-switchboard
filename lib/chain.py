#!/usr/bin/env python3
"""Decision chains, read-only: how a board ask, a consensus item, a message or a free discussion
topic came about and what followed, derived from the records that already exist (docs/contract.md,
"Decision chains"). Nothing is stored: every chain is built again from $BOARD_HOME.

  build(home, root, reader, notes_ok)    one chain: {root, nodes, edges, committee, notes_hidden,
                                         truncated}; None when the root does not exist for this
                                         viewer (a t- topic for someone who may not read notes)
  listing(home, reader, notes_ok, ...)   one row per root, newest first (GET /api/chains; filters
                                         include red_line and permissions=0 for the board's log)
  notes_visible_to(cfg)                  "deciders" (default) or "viewers"; anything else fails closed

What a chain may carry (the privacy rules):

- Nodes come only from allowlist projections: DECISION_KEYS plus the fixed-code filters
  (decision_row, which board-serve's state uses too), committee.compact, advice.view (plus a boolean
  `binding` computed from the raw stance), away.compact (consensus), MESSAGE_KEYS / REPLY_KEYS,
  discuss.note_view, TASK_KEYS, done_tickets.view and releases.view. A raw record never reaches the
  output: session ids, summary hashes, answer_texts, press internals, an owner's call's request
  excerpt, API key ids and the desk's internals stay on disk.
- `reader` is the viewer being an approver or release manager. For anyone else, tasks go through
  tickets.viewer.tasks_for (title -> ticket KEY, ticket -> {provider, key}), a ticket message keeps
  {provider, key}, a done ticket loses its title and note, and every copy of a hidden task or
  ticket title anywhere in the chain becomes its KEY.
- `notes_ok` is whether this viewer may read discussion notes (fleet.yaml chain.notes_visible_to).
  Without it: no note, no edge or node that only a note gave (a ref's ticket, URL or follows), no
  t- topic (root, link or ref), no note-only row or note column in the committee table; only
  `notes_hidden: N`. listing() then leaves out t- roots and note-only message roots, and its
  search runs on what the viewer gets.
- Notes are information, never stances: they carry formal: false and never count in the stats.
- A node made by someone who is not a session code gets `lane`, an opaque per-chain key ("p1",
  "p2", ...) set before the viewer mask, so the board's graph keeps two people masked to the same
  label in two lanes without learning who they are.
- events.jsonl is never read.

Caps: replies, latest REPLIES_PER_THREAD per thread; stance history, the latest STANCES_PER_SESSION
per session; consensus votes, VOTES_PER_PARTICIPANT x participants; notes, NOTES_PER_TOPIC. Then at
most MAX_NODES nodes: the oldest notes go first, then the oldest replies, then older stances and
votes (each session keeps its latest). The question, the answer, the committee block and each
session's latest stance or vote are never dropped. Every drop is counted in `truncated`.

The output is scrubbed (guard.scrub_tree); board-serve masks emails per viewer (viewer_mask).
"""
import glob
import json
import os
import re
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import advice  # noqa: E402
import away  # noqa: E402
import committee  # noqa: E402
import discuss  # noqa: E402
import done_tickets  # noqa: E402
import fleet  # noqa: E402
import guard  # noqa: E402
import releases  # noqa: E402
from tickets.viewer import tasks_for  # noqa: E402

# ------------------------------------------------------------------ the decision projection
# The decision fields the board serves (an allowlist: anything else a writer put in a file stays on
# disk). board-serve's state and the chains share it (decision_row).
DECISION_KEYS = ("id", "kind", "from", "question", "options", "context", "tool_use_id", "tool_name",
                 "summary", "status", "answer", "answered_by", "answered_at", "relayed_at",
                 "hint", "hint_at", "resolved_by", "resolved_via", "resolved_at", "resolve_note",
                 "created_at", "updated_at", "task_id", "stage", "gate", "artifact_ref",
                 "escalation_level", "notified_via", "summary_truncated",
                 "labels_clipped", "answer_options", "press_note", "press_note_code", "press_not_visible",
                 "status_reason",
                 # the local desk's forward card: why an answer was not applied (a fixed code)
                 "ignored_why",
                 # settled from the session's own report (lib/reconcile.py)
                 "delivered_via", "reconciled_from", "reconcile_result",
                 # pane questions (an AskUserQuestion picker): source "pane"
                 "source", "questions", "questions_clipped", "pressable", "answer_index", "relay",
                 # an owner's call (lib/owner_call.py), each rebuilt by decision_row from the record:
                 # the sessions that had replied in the thread (codes), a decision turned into a
                 # notice ({by, at, reason}), and the "may be out of date" hint ({latest} | {waited_days})
                 "replied_by", "downgraded", "stale_hint")
# Why a recorded answer was not delivered (decision status_reason; the page words them).
REASON_CODES = ("screen", "partial", "partial_box", "moved_on", "timeout", "not_approver", "unknown_session", "operator",
                "config")
UNDELIVERED = ("stale", "timeout", "unauthorized")
# How a pane prompt was settled from the session's report (lib/reconcile.py RESULTS).
RECONCILE_RESULTS = ("match", "differs", "unknown", "no_answer")
# How an owner's call was closed (lib/owner_call.py): answered, by the committee, its message gone,
# replaced by a newer call, or noted by the owner (seen, no decision).
OWNER_CALL_RESULTS = ("answered", "committee", "gone", "replaced", "noted")


def decision_row(d, mark_reason=None, by_sid=None):
    """A decision record as the board serves it: DECISION_KEYS, fixed codes only where a field is a
    code, the committee block compact (only on a decision the committee really answered), and the
    asking session's code when the record has only a session id. mark_reason: the last mark event's
    reason code for this decision (board-serve reads events; chains never do)."""
    row = {k: d[k] for k in DECISION_KEYS if k in d}
    # Why an answer was not delivered: the record's own code, else (a record from before the code
    # existed) the last mark/press event's reason, as a fixed code, never its text.
    if row.get("status") in UNDELIVERED and not row.get("status_reason") and mark_reason:
        row["status_reason"] = mark_reason
    if row.get("status_reason") not in REASON_CODES:
        row.pop("status_reason", None)
    # fixed codes only, never free text a record may carry
    if row.get("delivered_via") != "session":
        row.pop("delivered_via", None)
    if row.get("reconciled_from") not in REASON_CODES + ("stale",):
        row.pop("reconciled_from", None)
    if row.get("reconcile_result") not in RECONCILE_RESULTS:
        row.pop("reconcile_result", None)
    # an owner's call (lib/owner_call.py): an FYI for the owner (a flag), and how it was closed (a code)
    if d.get("kind") == "owner_call" and d.get("fyi") is True:
        row["fyi"] = True
    if d.get("kind") == "owner_call" and d.get("owner_call_result") in OWNER_CALL_RESULTS:
        row["owner_call_result"] = d["owner_call_result"]
    for k in ("replied_by", "downgraded", "stale_hint"):
        row.pop(k, None)
    if d.get("kind") == "owner_call":
        _owner_call_extras(d, row)
    # decided by committee consensus while the owner was away (lib/committee.py): compact, and only
    # on a decision the committee really answered
    row.pop("committee", None)
    if committee.is_committee(d):
        row["committee"] = committee.compact(d["committee"])
    if not row.get("from") and by_sid and d.get("session_id") in by_sid:
        row["from"] = by_sid[d["session_id"]]
    return row


def _owner_call_extras(d, row):
    """An owner's call's projections (never the request's excerpt or note): replied_by (session codes
    from request.replied_by), downgraded ({by: operator|owner, at, reason}: never the options it had
    or an id) and stale_hint
    (lib/owner_call.py stale_hint, on an open call only; computed now for a card made before
    request.dates)."""
    import owner_call  # noqa: WPS433 - lib/owner_call.py imports what this module imports
    req = d.get("request") if isinstance(d.get("request"), dict) else {}
    codes = [c for c in req.get("replied_by") or [] if isinstance(c, str) and CODE_RE.fullmatch(c)][:8]
    if codes:
        row["replied_by"] = codes
    dg = d.get("downgraded")
    if isinstance(dg, dict):
        # who, as a role only (an owner's id never reaches a viewer here): the owner's writes carry
        # board:/cli:, the operator's its code
        who = "owner" if re.match(r"(board|cli):", str(dg.get("by") or "")) else "operator"
        row["downgraded"] = {"by": who, "at": dg.get("at") if isinstance(dg.get("at"), int) else None,
                             "reason": str(dg.get("reason") or "")[:owner_call.MAX_REASON]}
    try:
        hint = owner_call.stale_hint(d, advice.now_ms())
    except Exception:  # noqa: BLE001 - only a hint: none when unsure
        hint = None
    if hint:
        row["stale_hint"] = hint


# ------------------------------------------------------------------ constants
ROOT_RE = discuss.ID_RE                                  # d-/c-/m-…, or a topic t-<ms>-<6 hex>
DEC_RE = re.compile(r"d-[0-9]+-[a-z0-9]+")
CON_RE = re.compile(r"c-[0-9]+-[a-z0-9]+")
MSG_RE = re.compile(r"m-[0-9]+-[a-z0-9]+")
TOPIC_RE = discuss.TOPIC_RE
LINK_RE = discuss.LINK_RE                                # d-/c-/t- ids a follows link may name
TICKET_RE = discuss.TICKET_RE
CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
CURSOR_RE = re.compile(r"([0-9]{1,16})\.((?:[dcm]-[0-9]+-[a-z0-9]+|t-[0-9]+-[0-9a-f]{6}))")
URL_RE = re.compile(r"https://[^\s\x00-\x1f\x7f]{1,490}")

REPLIES_PER_THREAD = 50          # lib/serve.py REPLIES_PER_THREAD
STANCES_PER_SESSION = 20
VOTES_PER_PARTICIPANT = 20
NOTES_PER_TOPIC = discuss.MAX_NOTES
MAX_NODES = 300
FOLLOW_DEPTH = 2
MAX_FOLLOW_LINKS = 40            # summary nodes per direction
TITLE_MAX = 200
LIST_DEFAULT = 50
LIST_MAX = 100
ROW_KINDS = ("question", "permission", "owner_call", "consensus", "message", "topic")
TASK_KEYS = ("id", "title", "status", "gates", "pr", "ticket")
GATE_KEYS = ("stage", "gate", "decision_id", "status")
GATE_STATUSES = ("pending", "approved", "rejected", "skipped")
PR_STATES = ("open", "merged", "closed")
# A recommendation is its own count, not an agree (docs/contract.md "Decision chains", committee).
STANCE_COUNT = {"recommend": "recommend", "agree": "agree", "object": "object"}
VOTE_COUNT = {"agree": "agree", "object": "object"}
VISIBLE = ("deciders", "viewers")


def _ms(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _clip(s, n=TITLE_MAX):
    return away._clip(s, n)  # noqa: SLF001 - one line, clipped, safe characters


def notes_visible_to(cfg):
    """fleet.yaml `chain.notes_visible_to`: "viewers" lets every board reader read discussion notes;
    the default, and any value this version does not know (a typo, a list, a number), is
    "deciders": it fails closed."""
    c = cfg.get("chain") if isinstance(cfg, dict) else None
    v = c.get("notes_visible_to") if isinstance(c, dict) else None
    return "viewers" if isinstance(v, str) and v.strip().lower() == "viewers" else "deciders"


def notes_ok(cfg, reader):
    return bool(reader) or notes_visible_to(cfg) == "viewers"


# ------------------------------------------------------------------ the records, cached
_CACHE = {}
_LOCK = threading.Lock()


def _stat_sig(paths):
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((p, st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            out.append((p, None))
    return tuple(out)


def _signature(home):
    """Every file a chain reads, by name, mtime, size and inode: rebuilt when anything changes, with
    no index of its own on disk."""
    p = lambda *a: os.path.join(home, *a)  # noqa: E731
    files = []
    for pat in (("decisions", "*.json"), ("advice", "*.json"), ("consensus", "c-*.json"), ("messages", "*.json"),
                ("tasks", "*.json"), ("discuss", "*.jsonl")):
        files.extend(sorted(glob.glob(p(*pat))))
    files.extend([p("advice", "asked.jsonl"), p("tickets", "done.jsonl"), p("releases", "releases.jsonl"),
                  p("decisions"), p("advice"), p("consensus"), p("messages"), p("tasks"), p("discuss")])
    return _stat_sig(files)


def _load(home):
    decisions, consensus, msgs, tasks, recs, topics = {}, {}, {}, {}, {}, {}
    for path in glob.glob(os.path.join(home, "decisions", "*.json")):
        d = _read_json(path)
        if (isinstance(d, dict) and isinstance(d.get("id"), str) and DEC_RE.fullmatch(d["id"])
                and d["id"] == os.path.basename(path)[:-5]):
            decisions[d["id"]] = d
    for path in glob.glob(os.path.join(home, "consensus", "c-*.json")):
        c = _read_json(path)
        if isinstance(c, dict) and isinstance(c.get("id"), str) and CON_RE.fullmatch(c["id"]):
            consensus[c["id"]] = c
    for path in glob.glob(os.path.join(home, "messages", "*.json")):
        m = _read_json(path)
        if isinstance(m, dict) and isinstance(m.get("id"), str) and MSG_RE.fullmatch(m["id"]):
            msgs[m["id"]] = m
    for path in glob.glob(os.path.join(home, "tasks", "*.json")):
        t = _read_json(path)
        if isinstance(t, dict) and isinstance(t.get("id"), str):
            tasks[t["id"]] = t
    for rec, _dec in advice.records(home):
        recs[rec["decision_id"]] = rec
    notes = {}
    for tid in discuss._files(home):  # noqa: SLF001 - the store's own list of well-named files
        topic, ns = discuss.load(home, tid)
        if topic:
            topics[tid] = topic
        if ns:
            notes[tid] = ns
    return {"decisions": decisions, "consensus": consensus, "messages": msgs, "tasks": tasks, "advice": recs,
            "topics": topics, "notes": notes, "done": done_tickets.cached(home), "releases": releases.cached(home)}


def corpus(home):
    sig = _signature(home)
    with _LOCK:
        hit = _CACHE.get(home)
        if hit and hit[0] == sig:
            return hit[1]
    data = _load(home)
    with _LOCK:
        _CACHE[home] = (sig, data)
    return data


def _live_notes(data, tid, now):
    """The notes on ID still within retention, oldest first."""
    return [n for n in data["notes"].get(tid) or [] if now - _ms(n.get("at")) < discuss.KEEP_MS]


def _by_sid(home):
    snap = _read_json(os.path.join(home, "snapshot.json")) or {}
    return {s.get("session_id"): s.get("code") for s in snap.get("sessions") or []
            if isinstance(s, dict) and s.get("session_id") and s.get("code")}




# The message and reply fields a chain serves: lib/serve.py's allowlists, narrowed. `api` keeps
# the key's display name only (never its id or owner), an owner's call keeps its decision and state,
# and the desk's block is left out.
MESSAGE_KEYS = ("id", "to", "body", "by", "created_at", "status", "relayed_to", "relayed_at", "held_reason",
                "held_at", "released_by", "released_at", "kind", "asker", "event", "ticket", "task_id", "via",
                "routed_to", "routed_at", "declined_reason", "declined_at", "away_route", "away_at",
                "declined_by", "release_note")
REPLY_KEYS = ("id", "from", "body", "created_at", "redacted", "canned", "local_model", "notice")


def message_row(m, reader):
    row = {k: m[k] for k in MESSAGE_KEYS if k in m}
    api = m.get("api")
    if isinstance(api, dict) and isinstance(api.get("name"), str):
        row["api"] = {"name": api["name"]}
    oc = m.get("owner_call")
    if isinstance(oc, dict):
        row["owner_call"] = {k: oc.get(k) for k in ("decision", "state", "at", "by") if k in oc}
    if isinstance(m.get("attachments"), list):
        row["attachments"] = len(m["attachments"])     # a count: names and ids stay with the thread
    tk = row.get("ticket")
    if isinstance(tk, dict):
        row["ticket"] = {k: tk.get(k) for k in (("provider", "key", "title", "url") if reader else ("provider", "key"))
                         if k in tk}
    elif "ticket" in row:
        row.pop("ticket")
    return row


def thread_replies(home, mid):
    """(the latest REPLIES_PER_THREAD replies through REPLY_KEYS, oldest first; how many older ones
    were left out). A follow-up row (kind "followup", lib/messages.py followup) is the sender
    asking again, not a session's reply: a chain leaves it out (it has no session to draw it on)."""
    rs = []
    for f in glob.glob(os.path.join(home, "messages", mid, "replies", "*.json")):
        r = _read_json(f)
        if isinstance(r, dict) and r.get("kind") != "followup":
            r.setdefault("id", os.path.basename(f)[:-5])
            rs.append({k: r[k] for k in REPLY_KEYS if k in r})
    rs.sort(key=lambda r: (_ms(r.get("created_at")), str(r.get("id") or "")))   # same ms: by id (glob order varies)
    return rs[-REPLIES_PER_THREAD:], max(0, len(rs) - REPLIES_PER_THREAD)


def task_row(t):
    """TASK_KEYS only, each field checked (a gate keeps stage, gate, decision_id and a known status;
    a PR its url and a known state)."""
    out = {"id": t.get("id"), "title": _clip(t.get("title")) if t.get("title") else None,
           "status": t.get("status") if isinstance(t.get("status"), str) else None}
    gates = []
    for g in t.get("gates") or []:
        if isinstance(g, dict):
            row = {k: g.get(k) for k in GATE_KEYS if isinstance(g.get(k), str)}
            if row.get("status") not in GATE_STATUSES:
                row.pop("status", None)
            gates.append(row)
    out["gates"] = gates[:20]
    pr = t.get("pr")
    if isinstance(pr, dict) and isinstance(pr.get("url"), str) and URL_RE.fullmatch(pr["url"]):
        out["pr"] = {"url": pr["url"], "state": pr.get("state") if pr.get("state") in PR_STATES else None}
    else:
        out["pr"] = None
    tk = t.get("ticket")
    out["ticket"] = {k: tk.get(k) for k in ("provider", "key", "url") if k in tk} \
        if isinstance(tk, dict) and tk.get("key") else None
    return out


def _title_of_decision(d):
    q = d.get("question")
    if isinstance(q, str) and q.strip():
        return _clip(q)
    if d.get("kind") == "permission":
        return _clip("%s permission" % (d.get("tool_name") or "tool"))
    if d.get("gate") or d.get("stage"):
        return _clip("%s gate" % (d.get("stage") or d.get("gate")))
    return "Question"


def answered_via(d):
    """How a decision was settled, as a fixed code: committee, pane (in the session), board, or None."""
    if committee.is_committee(d):
        return "committee"
    if d.get("status") == "answered_in_pane" or d.get("resolved_via") == "pane":
        return "pane"
    if d.get("answered_by") or d.get("resolved_by"):
        return "board"
    return None


def red_line(d, rec=None):
    """A production gate, a red line flagged on the advice or the owner's call, or a committee
    decision taken as a red line."""
    return advice.is_red_line(d, rec) or (committee.is_committee(d) and d["committee"].get("red_line") is True)


def _follows(d):
    return [x for x in (d.get("follows") or []) if isinstance(x, str) and LINK_RE.fullmatch(x)][:5]


def _visible_ref(ref, notes_ok):
    """A consensus item's free-form ref as served: a free topic's id only for a reader of notes."""
    if isinstance(ref, str) and TOPIC_RE.fullmatch(ref.strip()) and not notes_ok:
        return None
    return ref


def _con_ref(c):
    r = c.get("ref")
    return r.strip() if isinstance(r, str) and DEC_RE.fullmatch(r.strip()) else None


# ------------------------------------------------------------------ building one chain
class _Chain:
    def __init__(self, home, data, reader, notes_ok, now, away_rec):
        self.home, self.data, self.reader, self.notes_ok, self.now = home, data, reader, notes_ok, now
        self.away_rec = away_rec
        self.nodes = {}            # id -> node (insertion order)
        self.note_only = set()     # node ids that only a note gave
        self.edges = []            # [{from, to, type, formal?, note?}]
        self.edge_keys = set()
        self.truncated = {"notes": 0, "replies": 0, "stances": 0, "votes": 0}
        self.hidden = {}           # hidden task / ticket title -> KEY (non-readers)

    # nodes and edges --------------------------------------------------
    def add(self, node, via_note=False):
        nid = node["id"]
        if nid in self.nodes:
            if not via_note:
                self.note_only.discard(nid)
            return self.nodes[nid]
        self.nodes[nid] = node
        if via_note:
            self.note_only.add(nid)
        return node

    def edge(self, src, dst, kind, formal=None, via_note=False):
        key = (src, dst, kind)
        if key in self.edge_keys:
            if not via_note:
                for e in self.edges:
                    if (e["from"], e["to"], e["type"]) == key:
                        e.pop("note", None)
            return
        self.edge_keys.add(key)
        e = {"from": src, "to": dst, "type": kind}
        if formal is not None:
            e["formal"] = formal
        if via_note:
            e["note"] = True
        self.edges.append(e)

    # sources -----------------------------------------------------------
    def decision(self, did, root=True):
        d = self.data["decisions"][did]
        row = decision_row(d, by_sid=self.by_sid)
        qid = "q:" + did
        q = {k: row.get(k) for k in ("kind", "source", "question", "options", "tool_name",
                                     "status", "task_id", "stage", "gate", "artifact_ref", "status_reason",
                                     "created_at") if k in row}
        self.add(dict(q, id=qid, type="question", at=_ms(d.get("created_at")) or None, by=row.get("from"),
                      decision_id=did, red_line=red_line(d, self.data["advice"].get(did)),
                      production=fleet.is_production(d)))
        asker = advice.asking_session(d)
        if isinstance(asker, str) and CODE_RE.fullmatch(asker):
            self.edge("s:" + asker, qid, "asks")
        # the owner's call: the message it came from
        mid = d.get("message_id") if d.get("kind") == "owner_call" else None
        if isinstance(mid, str) and MSG_RE.fullmatch(mid) and mid in self.data["messages"]:
            self.message(mid)
            self.edge("msg:" + mid, qid, "raises")
        # the answer
        via = answered_via(d)
        if d.get("answer") not in (None, "") or via:
            at = _ms(d.get("answered_at")) or _ms(d.get("resolved_at")) or None
            self.add({"id": "a:" + did, "type": "answer", "at": at, "by": d.get("answered_by") or d.get("resolved_by"),
                      "answer": row.get("answer"), "via": via, "status": row.get("status"), "formal": True,
                      "decision_id": did, "resolve_note": row.get("resolve_note")})
            self.edge("a:" + did, qid, "answers", formal=True)
        # an owner's call goes back to its thread (lib/owner_call.py), never to a session: no relay node
        if _ms(d.get("relayed_at")) and isinstance(asker, str) and CODE_RE.fullmatch(asker) \
                and d.get("kind") != "owner_call":
            self.add({"id": "r:" + did, "type": "relay", "at": _ms(d.get("relayed_at")), "to": asker,
                      "relay": d.get("relay") if d.get("relay") in ("press", "operator") else None, "decision_id": did})
            self.edge("r:" + did, "s:" + asker, "relays")
        if "committee" in row:
            c = row["committee"]
            self.add(dict(c, id="cm:" + did, type="committee", at=c.get("decided_at"), formal=True,
                          answer=row.get("answer"), decision_id=did))
            self.edge("cm:" + did, qid, "answers", formal=True)
        self.stances(did, d)
        self.tasks_of(did, d)

    def stances(self, did, d):
        rec = self.data["advice"].get(did)
        if not rec:
            return
        v = advice.view(rec, d, self.away_rec)
        red = red_line(d, rec)
        raw = [s for s in rec.get("stances") or [] if isinstance(s, dict) and s.get("stance") in advice.STANCES]
        self.advice_view = v
        by_session = {}
        for i, s in enumerate(v["stances"]):
            b = committee.binding(raw[i], red) if i < len(raw) else False
            by_session.setdefault(s["by"], []).append((i, s, b))
        for who, items in by_session.items():
            keep = items[-STANCES_PER_SESSION:]
            self.truncated["stances"] += len(items) - len(keep)
            for j, (i, s, b) in enumerate(keep):
                nid = "st:%s:%d" % (did, i)
                self.add({"id": nid, "type": "stance", "stance": s["stance"], "by": s["by"], "at": s["at"],
                          "reason": s["note"], "binding": bool(b), "formal": True, "latest": j == len(keep) - 1,
                          "decision_id": did, "option": v.get("option") if s["stance"] == "recommend" else None})
                self.edge(nid, "q:" + did, {"recommend": "recommends", "agree": "agrees", "object": "objects"}[s["stance"]],
                          formal=True)

    def tasks_of(self, did, d):
        tids = []
        if isinstance(d.get("task_id"), str):
            tids.append(d["task_id"])
        for t in self.data["tasks"].values():
            if any(isinstance(g, dict) and g.get("decision_id") == did for g in t.get("gates") or []):
                tids.append(t["id"])
        for tid in dict.fromkeys(tids):
            t = self.data["tasks"].get(tid)
            if not t:
                continue
            self.task(t, "q:" + did, did)

    def task(self, t, src, did=None):
        row = task_row(t)
        if not self.reader:
            tk = row.get("ticket")
            if tk and row.get("title"):
                self.hidden[row["title"]] = str(tk.get("key") or "")
            raw = t.get("ticket") if isinstance(t.get("ticket"), dict) else {}
            if tk and isinstance(raw.get("title_at_take"), str) and raw["title_at_take"].strip():
                self.hidden[_clip(raw["title_at_take"])] = str(tk.get("key") or "")
            row = tasks_for([row], False)[0]
        tid = "task:" + str(row["id"])
        self.add(dict(row, id=tid, type="task", task_id=row["id"], at=_ms(t.get("updated_at")) or None))
        self.edge(src, tid, "gates")
        for i, g in enumerate(row["gates"]):
            if did and g.get("decision_id") == did:
                gid = "gate:%s:%d" % (row["id"], i)
                self.add(dict(g, id=gid, type="gate", task_id=row["id"], task_title=row.get("title"), at=None))
                self.edge(tid, gid, "gates")
        if row.get("pr"):
            self.pr(row["pr"]["url"], row["pr"].get("state"), tid, via_note=False)
        tk = row.get("ticket")
        if tk:
            self.ticket(tk.get("provider"), tk.get("key"), tid, via_note=False, url=tk.get("url"))
        # done tickets recorded for this task; ticket messages about it
        for r in self.data["done"]:
            if r.get("task_id") == row["id"]:
                self.ticket(r.get("provider"), r.get("key"), tid, via_note=False, done=r)
        for mid, m in self.data["messages"].items():
            if m.get("kind") == "ticket" and m.get("task_id") == row["id"]:
                self.message(mid)
                self.edge(tid, "msg:" + mid, "led_to")

    def ticket(self, provider, key, src, via_note, url=None, done=None):
        if not isinstance(key, str) or not key.strip():
            return
        key = key.strip()
        nid = "tk:%s" % key
        node = self.nodes.get(nid)
        if node is None:
            node = self.add({"id": nid, "type": "ticket", "key": key, "provider": provider if isinstance(provider, str) else None,
                             "at": None, "retained": False}, via_note=via_note)
        else:
            self.add(node, via_note=via_note)
        if url and isinstance(url, str) and self.reader:
            node.setdefault("url", url)
        if done is None:
            for r in reversed(self.data["done"]):
                if r.get("key") == key and (provider is None or r.get("provider") == provider):
                    done = r
                    break
        if done is not None:
            v = done_tickets.view(done)
            node.update({"retained": True, "at": _ms(v.get("at")) or None, "how": v.get("how"),
                         "done_by": v.get("by"), "session": v.get("session")})
            if not node.get("provider"):
                node["provider"] = v.get("provider")
            if self.reader:
                node.update({"title": v.get("title"), "url": v.get("url") or node.get("url")})
            elif isinstance(v.get("title"), str) and v["title"].strip():
                self.hidden[_clip(v["title"])] = key
        self.edge(src, nid, "led_to", via_note=via_note)

    def pr(self, url, state, src, via_note):
        rel = None
        for r in self.data["releases"]:
            if r.get("url") == url:
                rel = r
        if rel is not None:
            v = releases.view(rel)
            nid = "rel:" + str(v["id"])
            self.add({"id": nid, "type": "release", "at": _ms(v.get("at")) or None, "repo": v.get("repo"),
                      "tag": v.get("tag"), "env": v.get("env"), "url": url, "release_kind": v.get("kind")}, via_note=via_note)
        else:
            nid = "pr:" + url
            node = self.add({"id": nid, "type": "pr", "url": url, "state": state, "at": None}, via_note=via_note)
            if state and not node.get("state"):
                node["state"] = state
        self.edge(src, nid, "led_to", via_note=via_note)

    def message(self, mid):
        m = self.data["messages"][mid]
        nid = "msg:" + mid
        if nid in self.nodes:
            return
        row = message_row(m, self.reader)
        if not self.reader and isinstance(m.get("ticket"), dict) and isinstance(m["ticket"].get("title"), str) \
                and m["ticket"]["title"].strip():
            self.hidden[_clip(m["ticket"]["title"])] = str(m["ticket"].get("key") or "")
        self.add(dict(row, id=nid, type="message", message_id=mid, at=_ms(m.get("created_at")) or None,
                      by=m.get("by")))
        rs, dropped = thread_replies(self.home, mid)
        self.truncated["replies"] += dropped
        for r in rs:
            rid = "rp:%s:%s" % (mid, r.get("id"))
            self.add(dict(r, id=rid, type="reply", reply_id=r.get("id"), thread=mid, at=_ms(r.get("created_at")) or None,
                          by=r.get("from")))
            self.edge(rid, nid, "replies_to")

    def consensus(self, cid):
        c = self.data["consensus"][cid]
        v = away.compact(c)
        nid = "con:" + cid
        self.add({"id": nid, "type": "consensus", "consensus_id": cid, "at": v["created_at"], "by": v["from"],
                  "proposal": v["proposal"], "status": v["status"], "participants": v["participants"],
                  "ref": _visible_ref(v["ref"], self.notes_ok), "decided_at": v["decided_at"]})
        if v["from"] and CODE_RE.fullmatch(v["from"]):
            self.edge("s:" + v["from"], nid, "asks")
        cap = VOTES_PER_PARTICIPANT * max(1, len(v["participants"]))
        votes = list(enumerate(v["votes"]))
        if len(votes) > cap:
            self.truncated["votes"] += len(votes) - cap
            votes = votes[-cap:]
        last = {}
        for i, x in votes:
            last[x["by"]] = i
        for i, x in votes:
            vid = "v:%s:%d" % (cid, i)
            self.add({"id": vid, "type": "vote", "vote": x["vote"], "by": x["by"], "at": x["at"], "reason": x["note"],
                      "formal": True, "latest": last.get(x["by"]) == i, "consensus_id": cid})
            self.edge(vid, nid, "votes", formal=True)
        ref = _con_ref(c)
        if ref:
            self.link(ref, "up", 1, nid, via_note=False)

    def notes(self, tid, root_node):
        notes = _live_notes(self.data, tid, self.now)
        self.all_notes = notes
        if not self.notes_ok:
            return
        if len(notes) > NOTES_PER_TOPIC:
            self.truncated["notes"] += len(notes) - NOTES_PER_TOPIC
            notes = notes[-NOTES_PER_TOPIC:]
        ids = {n["id"] for n in notes}
        for n in notes:
            v = discuss.note_view(n)
            nid = v["id"]
            self.add({"id": nid, "type": "note", "formal": False, "at": v["at"] or None, "by": v["from"],
                      "note_kind": v["kind"], "text": v["text"], "to": v["to"], "reply_to": v["reply_to"],
                      "refs": v["refs"], "topic": v["topic"]})
            if v.get("reply_to") in ids:
                self.edge(nid, v["reply_to"], "replies_to", formal=False, via_note=True)
            else:
                self.edge(nid, root_node, "notes", formal=False, via_note=True)
            for ref in v.get("refs") or []:
                self.note_ref(ref, nid, root_node)

    def note_ref(self, ref, nid, root_node):
        if LINK_RE.fullmatch(ref):
            self.link(ref, "up", 1, root_node, via_note=True)
        elif TICKET_RE.fullmatch(ref):
            self.ticket(None, ref, root_node, via_note=True)
        elif URL_RE.fullmatch(ref):
            self.pr(ref, None, root_node, via_note=True)

    # follows links: summary nodes only, depth <= FOLLOW_DEPTH -----------
    def summary(self, target):
        d = self.data["decisions"].get(target)
        if d:
            row = decision_row(d, by_sid=self.by_sid)
            return {"kind": "decision", "title": _title_of_decision(row), "status": row.get("status"),
                    "at": _ms(row.get("created_at")) or None, "from": row.get("from")}
        c = self.data["consensus"].get(target)
        if c:
            v = away.compact(c)
            return {"kind": "consensus", "title": v["proposal"], "status": v["status"],
                    "at": v["created_at"] or None, "from": v["from"]}
        t = self.data["topics"].get(target)
        if t:
            return {"kind": "topic", "title": discuss.topic_view(t)["title"], "status": None,
                    "at": _ms(t.get("at")) or None, "from": t.get("from")}
        return None

    def link(self, target, direction, depth, anchor, via_note):
        if target == self.root or depth > FOLLOW_DEPTH:
            return
        s = self.summary(target)
        if s is None or self.links[direction] >= MAX_FOLLOW_LINKS:
            return
        nid = "link:" + target
        new = nid not in self.nodes
        node = self.add(dict(s, id=nid, type="link", target=target, dir=direction, depth=depth),
                        via_note=via_note or s["kind"] == "topic")
        if new:
            self.links[direction] += 1
        else:
            node["depth"] = min(node.get("depth") or depth, depth)
        if direction == "up":
            self.edge(nid, anchor, "follows", via_note=via_note)
        else:
            self.edge(anchor, nid, "follows", via_note=via_note)
        if new and depth < FOLLOW_DEPTH:
            for nxt, vn in (self.upstream(target) if direction == "up" else self.downstream(target)):
                self.link(nxt, direction, depth + 1, nid, via_note=via_note or vn)

    def upstream(self, target):
        """[(id, via_note)]: what TARGET follows from."""
        out = []
        d = self.data["decisions"].get(target)
        if d:
            out += [(x, False) for x in _follows(d)]
        c = self.data["consensus"].get(target)
        if c and _con_ref(c):
            out.append((_con_ref(c), False))
        if self.notes_ok:
            for n in _live_notes(self.data, target, self.now):
                out += [(r, True) for r in n.get("refs") or [] if isinstance(r, str) and LINK_RE.fullmatch(r)]
        return out

    def downstream(self, target):
        """[(id, via_note)]: what follows from TARGET (asks made with --ref, consensus items that name
        it, and, for note readers, discussions whose notes reference it)."""
        out = []
        for did, d in self.data["decisions"].items():
            if target in _follows(d):
                out.append((did, False))
        for cid, c in self.data["consensus"].items():
            if _con_ref(c) == target:
                out.append((cid, False))
        if self.notes_ok:
            for tid, ns in self.data["notes"].items():
                if tid != target and any(target in (n.get("refs") or []) for n in ns
                                         if self.now - _ms(n.get("at")) < discuss.KEEP_MS):
                    out.append((tid, True))
        return out

    # the committee table -----------------------------------------------
    def committee_table(self, kind, root_id):
        rows, order = {}, []

        def row(code):
            if code not in rows:
                rows[code] = {"session": code, "role": None, "stance": "not_asked", "reason": None, "at": None,
                              "binding": None, "asked_first_at": None, "asked_last_at": None, "asked_kind": None,
                              "history": []}
                order.append(code)
            return rows[code]

        if kind == "decision":
            d = self.data["decisions"][root_id]
            asker = advice.asking_session(d)
            rec = self.data["advice"].get(root_id)
            v = getattr(self, "advice_view", None)
            parts = list((v or {}).get("participants") or [])
            if committee.is_committee(d):
                parts += [p for p in (d["committee"].get("participants") or []) if isinstance(p, str)]
            asked = advice.asked(self.home, root_id, self.now) if rec or committee.is_committee(d) else []
            if not rec and not committee.is_committee(d) and not asked:
                parts = []
            if parts or asked:
                if isinstance(asker, str):
                    row(asker)["role"] = "asker"
                for p in parts:
                    r = row(p)
                    r["role"] = r["role"] or "asked"
                    r["stance"] = "silent"
                for a in asked:
                    r = row(a["to"])
                    r["role"] = r["role"] or "asked"
                    if r["stance"] == "not_asked":
                        r["stance"] = "silent"
                    r.update({"asked_first_at": a["first_at"], "asked_last_at": a["last_at"], "asked_kind": a["kind"]})
                if isinstance(asker, str) and rows[asker]["stance"] == "not_asked":
                    rows[asker]["stance"] = "silent"
            stance_nodes = [n for n in self.nodes.values() if n["type"] == "stance"]
            for n in stance_nodes:
                r = row(n["by"])
                if n["stance"] == "recommend" and r["role"] != "asker":
                    r["role"] = "recommender"
                r["role"] = r["role"] or "asked"
                if n.get("latest"):
                    r.update({"stance": n["stance"], "reason": n["reason"], "at": n["at"], "binding": n["binding"]})
                else:
                    r["history"].append({"stance": n["stance"], "at": n["at"], "reason": n["reason"]})
            # the committee block's own stances when the advice record is gone
            if committee.is_committee(d) and not stance_nodes:
                for x in committee.compact(d["committee"])["stances"]:
                    if x["stance"] not in advice.STANCES:
                        continue
                    r = row(x["by"])
                    r.update({"stance": x["stance"], "reason": x["note"], "at": x["at"], "binding": True})
                    r["role"] = r["role"] or "asked"
        elif kind == "consensus":
            c = self.data["consensus"][root_id]
            v = away.compact(c)
            for p in v["participants"]:
                r = row(p)
                r["role"] = "asked"
                r["stance"] = "silent"
            if v["from"]:
                r = row(v["from"])
                r["role"] = "asker"
                if r["stance"] == "not_asked":
                    r["stance"] = "silent"
            for n in [n for n in self.nodes.values() if n["type"] == "vote"]:
                r = row(n["by"])
                r["role"] = r["role"] or "asked"
                if n.get("latest"):
                    r.update({"stance": n["vote"], "reason": n["reason"], "at": n["at"]})
                else:
                    r["history"].append({"stance": n["vote"], "at": n["at"], "reason": n["reason"]})
        formal = bool(rows)
        note_counts = {}
        for n in getattr(self, "all_notes", []):
            if isinstance(n.get("from"), str):
                note_counts[n["from"]] = note_counts.get(n["from"], 0) + 1
        if self.notes_ok:
            for code in note_counts:
                if code not in rows:
                    row(code)                    # took part in the discussion only: never a stance
            for code in order:
                rows[code]["notes"] = note_counts.get(code, 0)
        stats = {"recommend": 0, "agree": 0, "object": 0, "silent": 0}
        for code in order:
            st = rows[code]["stance"]
            if st == "silent":
                stats["silent"] += 1
            elif st in STANCE_COUNT:
                stats[STANCE_COUNT[st]] += 1
        task = None
        if kind == "decision":
            t = self.data["tasks"].get(self.data["decisions"][root_id].get("task_id"))
            if t:
                task = task_row(t)["title"]
        return {"rows": [rows[c] for c in order], "stats": stats, "formal": formal, "task": task,
                "no_discussion": formal and not getattr(self, "all_notes", []),
                "note_column": self.notes_ok}

    # caps ----------------------------------------------------------------
    def cap(self):
        if len(self.nodes) <= MAX_NODES:
            return
        over = len(self.nodes) - MAX_NODES
        by_at = lambda n: (_ms(n.get("at")), n["id"])  # noqa: E731

        def drop(cands, key):
            nonlocal over
            for n in sorted(cands, key=by_at)[:max(0, over)]:
                self.nodes.pop(n["id"])
                self.note_only.discard(n["id"])
                self.truncated[key] += 1
                over -= 1

        drop([n for n in self.nodes.values() if n["type"] == "note"], "notes")
        drop([n for n in self.nodes.values() if n["type"] == "reply"], "replies")
        drop([n for n in self.nodes.values() if n["type"] == "stance" and not n.get("latest")], "stances")
        drop([n for n in self.nodes.values() if n["type"] == "vote" and not n.get("latest")], "votes")
        self.edges = [e for e in self.edges if self._end_ok(e["from"]) and self._end_ok(e["to"])]

    def _end_ok(self, end):
        return end.startswith("s:") or end in self.nodes

    def hide_notes(self):
        """For a viewer who may not read notes: no note, nothing only a note gave, no topic."""
        for nid in [n for n, v in self.nodes.items() if v["type"] == "note" or n in self.note_only
                    or (v["type"] == "link" and v.get("kind") == "topic")]:
            self.nodes.pop(nid)
        self.note_only.clear()
        self.edges = [e for e in self.edges if not e.get("note") and self._end_ok(e["from"]) and self._end_ok(e["to"])]


# Structure a hidden-title rewrite never touches: types, ids, codes, enums, times, urls, session
# codes. Every other string (inside lists too) is treated as text and rewritten, so a new free-text
# field is covered by default (fail closed).
STRUCT_KEYS = frozenset((
    "type", "id", "kind", "via", "stance", "vote", "url", "key", "provider", "status", "from", "to", "by", "at",
    "dir", "target", "role", "binding", "formal", "latest", "depth", "refs", "reply_to", "topic", "thread",
    "decision", "state", "relay", "note_kind", "how", "source", "stage", "gate", "status_reason", "release_kind",
    "repo", "tag", "env", "session", "participants", "relayed_to", "routed_to", "asker", "event", "mode",
    "red_lines", "asked_kind", "answered_via", "notes_visible", "away_route", "lane"))


def _structural(k):
    return k in STRUCT_KEYS or k.endswith(("_id", "_at", "_by"))


def _replace_hidden(obj, hidden):
    """Every copy of a hidden task or ticket title becomes its KEY, in every string that is not
    structure (STRUCT_KEYS, *_id, *_at, *_by): an exact value, and inside longer text for titles of
    four characters or more."""
    if not hidden:
        return obj
    long = sorted((t for t in hidden if len(t) >= 4), key=len, reverse=True)

    def fix(s):
        if s in hidden:
            return hidden[s]
        for t in long:
            if t in s:
                s = s.replace(t, hidden[t])
        return s

    def walk(o, struct=False):
        if isinstance(o, str):
            return o if struct else fix(o)
        if isinstance(o, dict):
            return {k: walk(v, _structural(k)) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v, struct) for v in o]
        return o
    return walk(obj)


PERSON_PREFIX_RE = re.compile(r"^(?:board|cli):", re.I)


def _person_lanes(nodes):
    """The graph's lane key for every node made by someone who is not a session code (an email, a
    prefixed identity): board-serve masks those to role labels per viewer, and two approvers both
    shown as "approver" must still be two lanes. `lane` ("p1", "p2", ... in order of first
    appearance in this chain) says only which nodes share a person, never who."""
    seen = {}
    for n in nodes:
        by = n.get("by")
        if isinstance(by, str) and by.strip() and not CODE_RE.fullmatch(by.strip()):
            k = PERSON_PREFIX_RE.sub("", by.strip()).lower()
            n["lane"] = seen.setdefault(k, "p%d" % (len(seen) + 1))
    return nodes


def _node_order(n):
    """Oldest first; a node with no time of its own (a task, a gate, a ticket, a PR) after the dated
    ones, in the order it was found."""
    at = _ms(n.get("at"))
    return (0, at, n["id"]) if at else (1, 0, "")


def _root_kind(rid):
    return {"d": "decision", "c": "consensus", "m": "message", "t": "topic"}[rid[0]]


def exists_for(data, rid, notes_ok):
    k = _root_kind(rid)
    if k == "decision":
        return rid in data["decisions"]
    if k == "consensus":
        return rid in data["consensus"]
    if k == "message":
        return rid in data["messages"]
    return notes_ok and rid in data["topics"]


def hidden_titles(data):
    """{title: KEY} for a viewer who may not read tickets: every ticket title the store copied, from
    any task with a ticket (its title and the title at take), the done-ticket log and messages that
    carry a ticket. A chain and a list row replace them with the KEY in their text fields."""
    out = {}

    def put(title, key):
        if isinstance(title, str) and title.strip() and isinstance(key, str) and key:
            out.setdefault(_clip(title), key)
    for t in data["tasks"].values():
        tk = t.get("ticket")
        if isinstance(tk, dict) and tk.get("key"):
            put(t.get("title"), str(tk["key"]))
            put(tk.get("title_at_take"), str(tk["key"]))
    for r in data["done"]:
        if isinstance(r, dict) and r.get("key"):
            put(r.get("title"), str(r["key"]))
    for m in data["messages"].values():
        tk = m.get("ticket")
        if isinstance(tk, dict) and tk.get("key"):
            put(tk.get("title"), str(tk["key"]))
    return out


def build(home, root, reader, notes_ok, now=None):
    """One chain for one viewer, or None when ROOT does not exist for them (a t- topic, for a viewer
    who may not read notes, does not exist: never a different answer from a missing one).
    Raises ValueError for an id that is not a root id."""
    if not isinstance(root, str) or not ROOT_RE.fullmatch(root):
        raise ValueError("bad_id")
    now = now if now is not None else discuss.now_ms()
    data = corpus(home)
    if not exists_for(data, root, notes_ok):
        return None
    ch = _Chain(home, data, reader, notes_ok, now, away.away_record(home))
    ch.root, ch.links, ch.by_sid = root, {"up": 0, "down": 0}, _by_sid(home)
    kind = _root_kind(root)
    if kind == "decision":
        ch.decision(root)
        anchor = "q:" + root
        for x in _follows(data["decisions"][root]):
            ch.link(x, "up", 1, anchor, via_note=False)
    elif kind == "consensus":
        ch.consensus(root)
        anchor = "con:" + root
    elif kind == "message":
        ch.message(root)
        anchor = "msg:" + root
    else:
        t = discuss.topic_view(data["topics"][root])
        anchor = "topic:" + root
        ch.add({"id": anchor, "type": "topic", "title": t["title"], "by": t["from"], "to": t["to"], "at": t["at"]})
    for nxt, vn in ch.downstream(root):
        ch.link(nxt, "down", 1, anchor, via_note=vn)
    ch.notes(root, anchor)
    notes_total = len(getattr(ch, "all_notes", []))
    if not notes_ok:
        ch.hide_notes()
    ch.cap()
    table = ch.committee_table(kind, root) if kind in ("decision", "consensus") else None
    root_out = root_row(data, root, reader, notes_ok, now, ch.advice_view if hasattr(ch, "advice_view") else None,
                        by_sid=ch.by_sid)
    out = {"root": root_out, "nodes": _person_lanes(sorted(ch.nodes.values(), key=_node_order)),
           "edges": ch.edges, "committee": table, "notes_hidden": 0 if notes_ok else notes_total,
           "truncated": ch.truncated if notes_ok else dict(ch.truncated, notes=0)}
    if not reader:
        hidden = dict(ch.hidden)
        for k, v in hidden_titles(data).items():
            hidden.setdefault(k, v)
        out = _replace_hidden(out, hidden)
    return guard.scrub_tree(out)


# ------------------------------------------------------------------ list rows
def _stance_counts(latest, participants):
    out = {"recommend": 0, "agree": 0, "object": 0, "silent": 0}
    for st in latest.values():
        if st in STANCE_COUNT:
            out[STANCE_COUNT[st]] += 1
    out["silent"] = len([p for p in participants if p not in latest])
    return out


def root_row(data, rid, reader, notes_ok, now, adv_view=None, away_rec=None, by_sid=None):
    """The list row of one root (also the `root` of a chain)."""
    kind = _root_kind(rid)
    notes = _live_notes(data, rid, now)
    note_from = [n["from"] for n in notes if isinstance(n.get("from"), str)]
    base = {"id": rid, "notes": len(notes) if notes_ok else None, "refs": []}
    if kind == "decision":
        d = data["decisions"][rid]
        rec = data["advice"].get(rid)
        v = adv_view or (advice.view(rec, d, away_rec) if rec else None)
        latest, parts = {}, []
        if v:
            for s in v["stances"]:
                latest[s["by"]] = s["stance"]
            parts = list(v["participants"])
        c = committee.compact(d["committee"]) if committee.is_committee(d) else None
        if c:
            parts += c["participants"]
            if not v:
                latest = {x["by"]: x["stance"] for x in c["stances"] if x["stance"] in advice.STANCES}
        asker = advice.asking_session(d)
        who = []
        for p in ([asker] if isinstance(asker, str) else []) + parts + list(latest):
            if p not in who:
                who.append(p)
        stances = _stance_counts(latest, [p for p in who]) if (v or c) else {"recommend": 0, "agree": 0, "object": 0, "silent": 0}
        row = decision_row(d, by_sid=by_sid)
        base.update({"kind": d.get("kind") if d.get("kind") in ROW_KINDS else "question",
                     "title": _title_of_decision(row), "from": row.get("from"), "status": row.get("status"),
                     "answer": row.get("answer"), "answered_by": row.get("answered_by"),
                     "answered_via": answered_via(d), "committee": c is not None,
                     "red_line": red_line(d, rec), "production": fleet.is_production(d),
                     "participants": who, "stances": stances,
                     "refs": [x for x in _follows(d) if notes_ok or not TOPIC_RE.fullmatch(x)],
                     "created_at": _ms(d.get("created_at")) or None,
                     "decided_at": (c or {}).get("decided_at") or _ms(d.get("answered_at")) or _ms(d.get("resolved_at")) or None,
                     "relayed_at": _ms(d.get("relayed_at")) or None})
    elif kind == "consensus":
        v = away.compact(data["consensus"][rid])
        latest = {x["by"]: x["vote"] for x in v["votes"]}
        who = []
        for p in [v["from"]] + v["participants"] + list(latest):
            if p and p not in who:
                who.append(p)
        counts = {"recommend": 0, "agree": 0, "object": 0, "silent": 0}
        for x in latest.values():
            if x in VOTE_COUNT:
                counts[VOTE_COUNT[x]] += 1
        counts["silent"] = len([p for p in who if p not in latest])
        ref = _con_ref(data["consensus"][rid])   # a d- id only: never a free topic
        base.update({"kind": "consensus", "title": v["proposal"], "from": v["from"], "status": v["status"],
                     "answer": None, "answered_by": None, "answered_via": None, "committee": False, "red_line": False,
                     "production": False, "participants": who, "stances": counts, "refs": [ref] if ref else [],
                     "created_at": v["created_at"], "decided_at": v["decided_at"], "relayed_at": None})
    elif kind == "message":
        m = data["messages"][rid]
        body = m.get("body") if isinstance(m.get("body"), str) else ""
        base.update({"kind": "message", "title": _clip(body.split("\n", 1)[0]) if body.strip() else "Message",
                     "from": m.get("by"), "status": m.get("status"), "answer": None, "answered_by": None,
                     "answered_via": None, "committee": False, "red_line": False, "production": False,
                     "participants": [], "stances": {"recommend": 0, "agree": 0, "object": 0, "silent": 0},
                     "created_at": _ms(m.get("created_at")) or None, "decided_at": None,
                     "relayed_at": _ms(m.get("relayed_at")) or None})
    else:
        t = discuss.topic_view(data["topics"][rid])
        base.update({"kind": "topic", "title": t["title"], "from": t["from"], "status": None, "answer": None,
                     "answered_by": None, "answered_via": None, "committee": False, "red_line": False,
                     "production": False, "participants": list(t["to"]),
                     "stances": {"recommend": 0, "agree": 0, "object": 0, "silent": 0}, "created_at": t["at"] or None,
                     "decided_at": None, "relayed_at": None})
    if notes_ok:
        for p in note_from:
            if p not in base["participants"]:
                base["participants"].append(p)
        refs = [r for n in notes for r in n.get("refs") or [] if isinstance(r, str) and LINK_RE.fullmatch(r)]
        for r in refs:
            if r not in base["refs"] and r != rid:
                base["refs"].append(r)
    return base


def list_query(qs):
    """GET /api/chains query: before, limit, session, status, committee, red_line, permissions, kind,
    since, until, q (each at most once). Returns a dict, or raises ValueError(detail)."""
    keys = {"before", "limit", "session", "status", "committee", "red_line", "permissions", "kind", "since", "until", "q"}
    if set(qs) - keys or any(len(v) != 1 for v in qs.values()):
        raise ValueError("expected before, limit, session, status, committee, red_line, permissions, kind, since, until "
                         "and q, each at most once")
    get = lambda k: qs[k][0] if k in qs else None  # noqa: E731
    out = {"before": None, "limit": LIST_DEFAULT, "session": None, "status": None, "committee": None,
           "red": None, "permissions": None, "kind": None, "since": None, "until": None, "q": None}
    if get("before") is not None:
        m = CURSOR_RE.fullmatch(get("before"))
        if not m:
            raise ValueError("before must be a cursor from `next`")
        out["before"] = (int(m.group(1)), m.group(2))
    if get("limit") is not None:
        if not re.fullmatch(r"[0-9]{1,3}", get("limit")) or not 1 <= int(get("limit")) <= LIST_MAX:
            raise ValueError("limit must be 1..%d" % LIST_MAX)
        out["limit"] = int(get("limit"))
    if get("session") is not None:
        if not CODE_RE.fullmatch(get("session")):
            raise ValueError("session must be a session code")
        out["session"] = get("session")
    if get("status") is not None:
        if not re.fullmatch(r"[a-z_]{1,32}", get("status")):
            raise ValueError("status must be a status word")
        out["status"] = get("status")
    for k in ("committee", "red_line", "permissions"):
        if get(k) is not None:
            if get(k) not in ("0", "1"):
                raise ValueError("%s must be 0 or 1" % k)
            out["red" if k == "red_line" else k] = get(k) == "1"
    if get("kind") is not None:
        if get("kind") not in ROW_KINDS:
            raise ValueError("kind must be one of " + ", ".join(ROW_KINDS))
        out["kind"] = get("kind")
    for k in ("since", "until"):
        if get(k) is not None:
            if not re.fullmatch(r"[0-9]{1,16}", get(k)):
                raise ValueError("%s must be epoch milliseconds" % k)
            out[k] = int(get(k))
    if get("q") is not None:
        if len(get("q")) > 200:
            raise ValueError("q is at most 200 characters")
        out["q"] = get("q").strip().lower() or None
    return out


def listing(home, reader, notes_ok, before=None, limit=LIST_DEFAULT, session=None, status=None, committee=None,
            kind=None, since=None, until=None, q=None, view=None, now=None, red=None, permissions=None):
    """{items, next}: one row per root, newest first (created_at, then id). `view(row) -> row` is the
    viewer's mask; the session filter and the search run on what it returns, so they never find text
    the viewer would not get. Without notes_ok there are no t- roots and no message roots (a message
    is a row only when it was discussed)."""
    now = now if now is not None else discuss.now_ms()
    data = corpus(home)
    away_rec = away.away_record(home)
    ids = list(data["decisions"]) + list(data["consensus"])
    if notes_ok:
        ids += list(data["topics"]) + [m for m in data["messages"] if _live_notes(data, m, now)]
    hidden = {} if reader else hidden_titles(data)
    by_sid = _by_sid(home)
    keyed = []
    for rid in ids:
        at = 0
        k = _root_kind(rid)
        src = data["decisions"].get(rid) if k == "decision" else data["consensus"].get(rid) if k == "consensus" \
            else data["messages"].get(rid) if k == "message" else None
        at = _ms((src or {}).get("created_at")) if src else _ms(data["topics"][rid].get("at"))
        keyed.append((at, rid))
    keyed.sort(reverse=True)
    items, more = [], False
    for at, rid in keyed:
        if before is not None and (at, rid) >= before:
            continue
        if since is not None and at < since:
            continue
        if until is not None and at > until:
            continue
        row = root_row(data, rid, reader, notes_ok, now, away_rec=away_rec, by_sid=by_sid)
        if kind and row["kind"] != kind:
            continue
        if status and row["status"] != status:
            continue
        if committee is not None and row["committee"] != committee:
            continue
        if red is not None and bool(row["red_line"]) != red:
            continue
        # permissions=0: no permission prompts (the board's decision log leaves them out by default)
        if permissions is False and row["kind"] == "permission":
            continue
        row = guard.scrub_tree(_replace_hidden(row, hidden) if hidden else row)
        if view:
            row = view(row)
        if session and session not in (row.get("participants") or []) and row.get("from") != session:
            continue
        if q and q not in json.dumps([row.get("id"), row.get("title"), row.get("from"), row.get("answer"),
                                      row.get("participants"), row.get("refs")], ensure_ascii=False).lower():
            continue
        if len(items) == limit:
            more = True
            break
        items.append(row)
    nxt = "%d.%s" % (_ms(items[-1].get("created_at")), items[-1]["id"]) if more and items else None
    return {"items": items, "next": nxt, "notes_visible": bool(notes_ok)}
