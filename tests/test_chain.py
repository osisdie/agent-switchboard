#!/usr/bin/env python3
"""tests/test_chain.py — decision chains (lib/chain.py, GET /api/chains and /api/chains/<id>):

  - output only through the allowlists: session ids, summary hashes, answer_texts, press internals,
    an owner's call's request excerpt, API key ids and the desk's internals never appear, and every
    key served is a known one;
  - a viewer who is not an approver or release manager sees no ticket title anywhere (tasks, gates,
    ticket messages, done tickets, a question that copies a task title);
  - notes are hidden from askers and viewers (a count only), with every edge, node, topic and
    committee row only a note gave, and the search finds none of it; a bad chain.notes_visible_to
    fails closed and "viewers" opens notes to every board reader;
  - notes never count in the committee stats; a session that only left notes is "not asked";
  - the per-source caps, the 300-node cap and its drop order (notes, replies, older stances, older
    votes), what is never dropped, and the `truncated` counts.

Every test uses a temporary BOARD_HOME and BOARD_CONFIG_DIR and a board-serve on 127.0.0.1; nothing
reaches the network and ~/.agent-switchboard is never touched.

  python3 tests/test_chain.py [-v]
"""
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
# `board answer` refuses under an agent session (lib/committee.py answer_guard): the committee's
# test mode (a board home under /tmp, a registry of its own) keeps this runnable from one.
os.environ.setdefault("BOARD_COMMITTEE_TEST", "1")
os.environ.setdefault("CLAUDE_SESSIONS_DIR", os.path.join(tempfile.gettempdir(), "sb-no-sessions-%d" % os.getpid()))

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, os.path.join(REPO, "lib"))

TMP = tempfile.mkdtemp(prefix="switchboard-chain-test.")
HOME = os.path.join(TMP, "home")
CONF = os.path.join(TMP, "config")
os.environ.update({"BOARD_HOME": HOME, "BOARD_CONFIG_DIR": CONF, "CLAUDE_SESSIONS_DIR": os.path.join(TMP, "sessions"),
                   "CLAUDE_JSON": os.path.join(TMP, "no-claude.json"), "ALERT_DESKTOP": "0"})
for k in list(os.environ):
    if k.startswith(("SLACK_", "SMTP_", "LINE_", "AWS_")) or k in ("BOARD_MOCK", "TMUX", "TMUX_PANE",
                                                                   "BOARD_PUBLIC_URL", "BOARD_NOW_MS"):
        os.environ.pop(k)
for d in (CONF, os.environ["CLAUDE_SESSIONS_DIR"]):
    os.makedirs(d)

import chain  # noqa: E402

NOW = int(time.time() * 1000)
MIN = 60000
TOPIC = "t-%d-abcdef" % (NOW - 90 * MIN)
LEAKS = ("SID-LEAK-1", "sha-leak-0001", "ANSWER-TEXT-LEAK", "EXCERPT-LEAK", "KEYID-LEAK", "DESK-LEAK",
         "PRESS-LEAK", "OWNER-NOTE-LEAK", "OPERATOR-NOTE-LEAK")
TICKET_TITLE = "Quokka Migration Plan"
NOTE_TEXT = "ZEBRA-NOTE-TEXT"
TOPIC_TITLE = "TOPIC-TITLE-SECRET"
BIND = {"verified": True, "mode": "committee", "red_lines": "committee"}


def w(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def jl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def note(nid_ms, topic, frm, text, kind="comment", refs=(), reply_to=None, to=()):
    return {"id": "n-%d-%06x" % (nid_ms, nid_ms % 0xffffff), "topic": topic, "from": frm, "to": list(to), "kind": kind,
            "text": text, "reply_to": reply_to, "refs": list(refs), "at": nid_ms}


def fixtures(home):
    p = lambda *a: os.path.join(home, *a)  # noqa: E731
    # the root: a committee decision on a gate of a task taken from a ticket, with every field that must stay on disk
    w(p("decisions", "d-100-root.json"), {
        "id": "d-100-root", "kind": "question", "from": "API", "question": "Ship %s this week?" % TICKET_TITLE,
        "options": ["Keep redirect", "Remove it"], "context": "ctx", "status": "relayed", "answer": "Keep redirect",
        "answered_by": "committee", "answered_at": NOW - 50 * MIN, "relayed_at": NOW - 48 * MIN, "created_at": NOW - 80 * MIN,
        "task_id": "t-task1", "stage": "build", "gate": "owner", "follows": ["d-90-up", TOPIC],
        "session_id": "SID-LEAK-1", "summary_sha256": "sha-leak-0001", "answer_texts": ["ANSWER-TEXT-LEAK"],
        "press_screen": "PRESS-LEAK", "request": {"excerpt": "EXCERPT-LEAK"}, "operator_note": "OPERATOR-NOTE-LEAK",
        "committee": {"participants": ["API", "WEB"], "recommended_by": "WEB", "option": "Keep redirect",
                      "rationale": "Keep it for one release.", "red_line": True, "production": False,
                      "stances": [{"by": "WEB", "stance": "recommend", "at": NOW - 70 * MIN},
                                  {"by": "API", "stance": "agree", "note": "monitoring added", "at": NOW - 55 * MIN}],
                      "settings": {"mode": "committee", "red_lines": "committee"}, "decided_at": NOW - 50 * MIN,
                      "away": {"since": NOW - 100 * MIN, "by": "owner@example.com"}}})
    w(p("decisions", "d-90-up.json"), {"id": "d-90-up", "kind": "question", "from": "WEB", "question": "Upstream ask?",
                                       "status": "answered", "answer": "yes", "answered_by": "owner@example.com",
                                       "answered_at": NOW - 95 * MIN, "created_at": NOW - 99 * MIN})
    w(p("decisions", "d-95-noteonly.json"), {"id": "d-95-noteonly", "kind": "question", "from": "OPS",
                                             "question": "Only a note links here?", "status": "pending", "created_at": NOW - 97 * MIN})
    # an owner's call raised from an asker's message (the request excerpt stays on disk)
    w(p("decisions", "d-400-oc.json"), {"id": "d-400-oc", "kind": "owner_call", "from": "asker@example.com",
                                        "question": "Owner's call: a request", "options": ["approve", "decline"],
                                        "status": "pending", "created_at": NOW - 30 * MIN, "message_id": "m-310-ask",
                                        "advisor": "WEB", "request": {"excerpt": "EXCERPT-LEAK", "note": "OWNER-NOTE-LEAK"}})
    w(p("advice", "d-100-root.json"), {
        "decision_id": "d-100-root", "from": "WEB", "participants": ["WEB", "API", "BOARD"], "option": "Keep redirect",
        "recommendation": "Keep it for one release.", "created_at": NOW - 70 * MIN, "updated_at": NOW - 55 * MIN,
        "session_id": "SID-LEAK-1",
        "stances": [{"by": "WEB", "stance": "recommend", "at": NOW - 70 * MIN, "binding": BIND},
                    {"by": "API", "stance": "object", "note": "needs monitoring", "at": NOW - 65 * MIN, "binding": BIND},
                    {"by": "API", "stance": "agree", "note": "monitoring added", "at": NOW - 55 * MIN, "binding": BIND}]})
    jl(p("advice", "asked.jsonl"), [{"did": "d-100-root", "to": "BOARD", "kind": "weigh", "at": NOW - 68 * MIN},
                                    {"did": "d-100-root", "to": "API", "kind": "weigh", "at": NOW - 68 * MIN},
                                    {"did": "d-100-root", "to": "BOARD", "kind": "weigh", "at": NOW - 60 * MIN}])
    jl(p("discuss", "d-100-root.jsonl"), [
        note(NOW - 75 * MIN, "d-100-root", "OPS", NOTE_TEXT + " keep for one release", kind="propose",
             refs=["DEMO-777", "https://git.example.com/grp/api/-/merge_requests/99", "d-95-noteonly"]),
        note(NOW - 72 * MIN, "d-100-root", "WEB", "add monitoring first", kind="concern")])
    jl(p("discuss", TOPIC + ".jsonl"), [{"kind": "topic", "title": TOPIC_TITLE, "from": "OPS", "to": ["API"], "at": NOW - 90 * MIN},
                                        note(NOW - 89 * MIN, TOPIC, "OPS", "topic note", kind="question")])
    w(p("tasks", "t-task1.json"), {"id": "t-task1", "title": TICKET_TITLE, "owner": "API", "stage": "build", "status": "active",
                                   "ticket": {"provider": "demo", "key": "DEMO-123", "url": "https://tracker.example.com/DEMO-123",
                                              "title_at_take": TICKET_TITLE},
                                   "pr": {"url": "https://git.example.com/grp/api/-/merge_requests/7", "state": "merged", "head": "abc"},
                                   "gates": [{"stage": "build", "gate": "owner", "status": "approved", "decision_id": "d-100-root",
                                              "approved_by": "owner@example.com"}],
                                   "updated_at": NOW - 40 * MIN, "secret_field": "SID-LEAK-1"})
    jl(p("tickets", "done.jsonl"), [{"id": "dt-1", "at": NOW - 20 * MIN, "provider": "demo", "key": "DEMO-123",
                                     "title": TICKET_TITLE, "url": "https://tracker.example.com/DEMO-123", "note": "shipped",
                                     "how": "task", "by": "local", "session": "API", "task_id": "t-task1"}])
    w(p("consensus", "c-200-con.json"), {"id": "c-200-con", "from": "API", "participants": ["API", "WEB"], "ref": "d-100-root",
                                         "proposal": "Remove the redirect next release.", "status": "agreed",
                                         "created_at": NOW - 45 * MIN, "decided_at": NOW - 40 * MIN, "session_id": "SID-LEAK-1",
                                         "votes": [{"by": "API", "vote": "agree", "note": "proposer", "at": NOW - 45 * MIN},
                                                   {"by": "WEB", "vote": "agree", "at": NOW - 40 * MIN}]})
    w(p("messages", "m-300-tkt.json"), {"id": "m-300-tkt", "kind": "ticket", "to": "API", "body": "", "by": "local",
                                        "created_at": NOW - 42 * MIN, "status": "relayed", "task_id": "t-task1",
                                        "ticket": {"provider": "demo", "key": "DEMO-123", "title": TICKET_TITLE,
                                                   "url": "https://tracker.example.com/DEMO-123"},
                                        "api": {"key_id": "KEYID-LEAK", "name": "ci-bot", "owner": "owner@example.com"},
                                        "desk": {"pid": 4242, "detail": "DESK-LEAK"}, "operator_note": "OPERATOR-NOTE-LEAK"})
    w(p("messages", "m-310-ask.json"), {"id": "m-310-ask", "to": "triage", "body": "please approve the rollout", "by": "asker@example.com",
                                        "created_at": NOW - 31 * MIN, "status": "awaiting_owner", "kind": "asker",
                                        "api": {"key_id": "KEYID-LEAK", "name": "helper", "owner": "owner@example.com"},
                                        "owner_call": {"decision": "d-400-oc", "state": "pending", "at": NOW - 30 * MIN,
                                                       "by": "local", "prior": "relayed"}})
    w(p("messages", "m-310-ask", "replies", "r-%d-aa11bb.json" % (NOW - 29 * MIN)),
      {"id": "r-%d-aa11bb" % (NOW - 29 * MIN), "from": "WEB", "body": "looking", "created_at": NOW - 29 * MIN, "args": {"x": "DESK-LEAK"}})
    # a thread two approvers replied to (masked to the same label for a non-owner: the graph's lanes)
    w(p("messages", "m-320-two.json"), {"id": "m-320-two", "to": "API", "body": "who takes the rollback drill?",
                                        "by": "owner@example.com", "created_at": NOW - 28 * MIN, "status": "replied"})
    for i, who in enumerate(("first.approver@example.com", "board:second.approver@example.com", "API", "First.Approver@example.com")):
        w(p("messages", "m-320-two", "replies", "r-%d-cc%04x.json" % (NOW - (27 - i) * MIN, i)),
          {"id": "r-%d-cc%04x" % (NOW - (27 - i) * MIN, i), "from": who, "body": "reply %d" % i, "created_at": NOW - (27 - i) * MIN})
    # a permission prompt: in the list, left out with permissions=0 (the board's decision log default)
    w(p("decisions", "d-85-perm.json"), {"id": "d-85-perm", "kind": "permission", "from": "OPS", "tool_name": "Bash",
                                         "summary": "make deploy", "status": "answered", "answer": "allow",
                                         "answered_by": "local", "answered_at": NOW - 84 * MIN, "created_at": NOW - 85 * MIN})


def write_fleet(port, approvers="[local]", askers="[]", extra=""):
    with open(os.path.join(CONF, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write("approvers: %s\naskers: %s\nowners: [owner@example.com]\nserve:\n  enabled: true\n  port: %d\n"
                 "sessions:\n  - code: API\n    cwd: /w/api\n  - code: WEB\n    cwd: /w/web\n  - code: OPS\n    cwd: /w/ops\n"
                 "  - code: BOARD\n    cwd: /w/board\n%s" % (approvers, askers, port, extra))


def keys_of(obj, out=None):
    out = set() if out is None else out
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(k)
            keys_of(v, out)
    elif isinstance(obj, list):
        for v in obj:
            keys_of(v, out)
    return out


# Every key /api/chains* may serve: the allowlist projections and the chain's own fields.
ALLOWED = set(chain.DECISION_KEYS) | set(chain.MESSAGE_KEYS) | set(chain.REPLY_KEYS) | set(chain.TASK_KEYS) | {
    # chain, list
    "root", "nodes", "edges", "committee", "notes_hidden", "truncated", "notes_visible", "items", "next",
    "notes", "replies", "stances", "votes", "refs", "title", "participants", "answered_via", "red_line",
    "production", "decided_at", "silent", "agree", "object",
    # nodes and edges
    "type", "at", "by", "decision_id", "formal", "via", "to", "from", "latest", "binding", "reason", "option",
    "stance", "vote", "consensus_id", "proposal", "ref", "message_id", "reply_id", "thread", "note_kind", "text",
    "reply_to", "topic", "task_id", "task_title", "gates", "pr", "ticket", "provider", "key", "url", "state",
    "retained", "how", "done_by", "session", "repo", "tag", "env", "release_kind", "target", "dir", "depth",
    "note", "recommended_by", "rationale", "settings", "mode", "red_lines", "away_since", "api", "name",
    "owner_call", "decision", "attachments", "lane",
    # the committee table
    "rows", "stats", "recommend", "role", "asked_first_at", "asked_last_at", "asked_kind", "history", "no_discussion",
    "note_column", "task"}


class ChainServe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(HOME, exist_ok=True)
        fixtures(HOME)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        cls.port = s.getsockname()[1]
        s.close()
        write_fleet(cls.port)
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
        write_fleet(self.port)

    def get(self, path, headers=None):
        h = {"X-Board": "1"} if headers is None else headers
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def everything(self):
        """The list and every chain it names, plus the t- topic and the messages: all as one text."""
        st, lst = self.get("/api/chains?limit=100")
        self.assertEqual(st, 200, lst)
        outs = [lst]
        for rid in [r["id"] for r in lst["items"]] + ["m-300-tkt", "m-310-ask", TOPIC]:
            st, out = self.get("/api/chains/" + rid)
            if st == 200:
                outs.append(out)
        return outs, json.dumps(outs, ensure_ascii=False)

    def as_viewer(self):
        write_fleet(self.port, approvers="[owner@example.com]")

    def as_asker(self):
        write_fleet(self.port, approvers="[owner@example.com]", askers="[local]")

    # ---------------------------------------------------------------- allowlist
    def test_allowlist_only(self):
        for who in ("decider", "viewer"):
            if who == "viewer":
                self.as_viewer()
            outs, text = self.everything()
            for leak in LEAKS:
                self.assertNotIn(leak, text, "%s: %s leaked" % (who, leak))
            for k in ("session_id", "summary_sha256", "answer_texts", "excerpt", "key_id", "desk", "press_screen",
                      "operator_note", "head", "approved_by", "title_at_take", "secret_field", "pid", "args"):
                self.assertNotIn(k, keys_of(outs), "%s: key %s served" % (who, k))
            extra = keys_of(outs) - ALLOWED
            self.assertEqual(extra, set(), "%s: keys beyond the allowlist" % who)

    def test_decider_sees_everything(self):
        st, out = self.get("/api/chains/d-100-root")
        self.assertEqual(st, 200)
        ids = {n["id"] for n in out["nodes"]}
        for nid in ("q:d-100-root", "a:d-100-root", "cm:d-100-root", "r:d-100-root", "task:t-task1", "gate:t-task1:0",
                    "tk:DEMO-123", "tk:DEMO-777", "pr:https://git.example.com/grp/api/-/merge_requests/7",
                    "pr:https://git.example.com/grp/api/-/merge_requests/99", "link:d-90-up", "link:d-95-noteonly",
                    "link:" + TOPIC, "link:c-200-con", "msg:m-300-tkt"):
            self.assertIn(nid, ids)
        notes = [n for n in out["nodes"] if n["type"] == "note"]
        self.assertEqual(len(notes), 2)
        self.assertTrue(all(n["formal"] is False for n in notes))
        self.assertEqual(out["notes_hidden"], 0)
        self.assertTrue(out["notes_visible"])
        self.assertIn(TICKET_TITLE, json.dumps(out))
        self.assertEqual([n["retained"] for n in out["nodes"] if n["id"] == "tk:DEMO-123"], [True])
        self.assertEqual(out["root"]["answered_via"], "committee")

    # ---------------------------------------------------------------- ticket text
    def test_viewer_sees_no_ticket_title(self):
        for role in (self.as_viewer, self.as_asker):
            role()
            outs, text = self.everything()
            self.assertNotIn(TICKET_TITLE, text)
            self.assertNotIn("Quokka", text)
            st, out = self.get("/api/chains/d-100-root")
            task = [n for n in out["nodes"] if n["type"] == "task"][0]
            self.assertEqual((task["title"], task["ticket"]), ("DEMO-123", {"provider": "demo", "key": "DEMO-123"}))
            gate = [n for n in out["nodes"] if n["type"] == "gate"][0]
            self.assertEqual(gate["task_title"], "DEMO-123")
            self.assertEqual(out["root"]["title"], "Ship DEMO-123 this week?")
            msg = [n for n in out["nodes"] if n["id"] == "msg:m-300-tkt"][0]
            self.assertEqual(msg["ticket"], {"provider": "demo", "key": "DEMO-123"})
            tk = [n for n in out["nodes"] if n["id"] == "tk:DEMO-123"][0]
            self.assertNotIn("title", tk)
            self.assertEqual(out["committee"]["task"], "DEMO-123")

    # ---------------------------------------------------------------- notes
    def test_notes_hidden_from_askers_and_viewers(self):
        for role in (self.as_viewer, self.as_asker):
            role()
            st, out = self.get("/api/chains/d-100-root")
            self.assertEqual(st, 200)
            self.assertEqual(out["notes_hidden"], 2)
            self.assertFalse(out["notes_visible"])
            self.assertEqual([n for n in out["nodes"] if n["type"] == "note"], [])
            self.assertNotIn(NOTE_TEXT, json.dumps(out))
            self.assertEqual(out["truncated"]["notes"], 0)
            self.assertIsNone(out["root"]["notes"])

    def test_note_only_edges_and_nodes_hidden(self):
        self.as_viewer()
        st, out = self.get("/api/chains/d-100-root")
        ids = {n["id"] for n in out["nodes"]}
        for nid in ("tk:DEMO-777", "pr:https://git.example.com/grp/api/-/merge_requests/99", "link:d-95-noteonly",
                    "link:" + TOPIC):
            self.assertNotIn(nid, ids)
        # what the records give stays: the task's PR and ticket, the record follows, the consensus
        for nid in ("pr:https://git.example.com/grp/api/-/merge_requests/7", "tk:DEMO-123", "link:d-90-up", "link:c-200-con"):
            self.assertIn(nid, ids)
        self.assertFalse(any(e.get("note") for e in out["edges"]))
        self.assertFalse(any(e["type"] == "notes" for e in out["edges"]))
        ends = {e["from"] for e in out["edges"]} | {e["to"] for e in out["edges"]}
        self.assertTrue(all(x.startswith("s:") or x in ids for x in ends))
        self.assertNotIn(TOPIC, json.dumps(out))
        # downstream: d-95's chain names the root only through a note, so a viewer gets no link back
        st, out95 = self.get("/api/chains/d-95-noteonly")
        self.assertNotIn("link:d-100-root", {n["id"] for n in out95["nodes"]})
        write_fleet(self.port)
        st, out95 = self.get("/api/chains/d-95-noteonly")
        self.assertIn("link:d-100-root", {n["id"] for n in out95["nodes"]})

    def test_topic_root(self):
        st, out = self.get("/api/chains/" + TOPIC)
        self.assertEqual(st, 200)
        self.assertEqual(out["root"]["title"], TOPIC_TITLE)
        st, lst = self.get("/api/chains?limit=100")
        self.assertIn(TOPIC, [r["id"] for r in lst["items"]])
        for role in (self.as_viewer, self.as_asker):
            role()
            st, out = self.get("/api/chains/" + TOPIC)
            self.assertEqual((st, out), (404, {"error": "not_found"}))
            st, gone = self.get("/api/chains/t-1700000000000-fedcba")
            self.assertEqual((st, gone), (404, {"error": "not_found"}), "the same as a topic that never existed")
            st, lst = self.get("/api/chains?limit=100")
            self.assertNotIn(TOPIC, [r["id"] for r in lst["items"]])
            self.assertNotIn(TOPIC, json.dumps(lst))
            self.assertNotIn(TOPIC_TITLE, json.dumps(lst))

    def test_committee_table(self):
        st, out = self.get("/api/chains/d-100-root")
        t = out["committee"]
        rows = {r["session"]: r for r in t["rows"]}
        self.assertEqual(rows["WEB"]["role"], "recommender")
        self.assertEqual((rows["API"]["role"], rows["API"]["stance"], rows["API"]["reason"]), ("asker", "agree", "monitoring added"))
        self.assertEqual([h["stance"] for h in rows["API"]["history"]], ["object"])
        self.assertEqual((rows["BOARD"]["stance"], rows["BOARD"]["asked_first_at"], rows["BOARD"]["asked_last_at"]),
                         ("silent", NOW - 68 * MIN, NOW - 60 * MIN))
        self.assertEqual((rows["OPS"]["role"], rows["OPS"]["stance"], rows["OPS"]["notes"]), (None, "not_asked", 1),
                         "only notes: never a stance")
        self.assertEqual(rows["WEB"]["notes"], 1)
        self.assertEqual(t["stats"], {"recommend": 1, "agree": 1, "object": 0, "silent": 1},
                         "notes never count; a recommendation is not an agree (contract: Decision chains)")
        self.assertTrue(rows["API"]["binding"])
        self.assertTrue(t["note_column"])
        self.as_viewer()
        st, out = self.get("/api/chains/d-100-root")
        t = out["committee"]
        self.assertNotIn("OPS", [r["session"] for r in t["rows"]], "a note-only row is hidden")
        self.assertFalse(any("notes" in r for r in t["rows"]))
        self.assertFalse(t["note_column"])
        self.assertEqual(t["stats"], {"recommend": 1, "agree": 1, "object": 0, "silent": 1})

    def test_consensus_chain(self):
        st, out = self.get("/api/chains/c-200-con")
        self.assertEqual(st, 200)
        self.assertEqual([n["vote"] for n in out["nodes"] if n["type"] == "vote"], ["agree", "agree"])
        self.assertIn("link:d-100-root", {n["id"] for n in out["nodes"]})
        self.assertEqual(out["committee"]["stats"], {"recommend": 0, "agree": 2, "object": 0, "silent": 0})

    def test_owner_call_chain(self):
        st, out = self.get("/api/chains/d-400-oc")
        self.assertEqual(st, 200)
        ids = {n["id"] for n in out["nodes"]}
        self.assertIn("msg:m-310-ask", ids)
        self.assertTrue(any(e["type"] == "raises" for e in out["edges"]))
        self.assertTrue(any(n["type"] == "reply" for n in out["nodes"]))
        msg = [n for n in out["nodes"] if n["id"] == "msg:m-310-ask"][0]
        self.assertEqual(msg["api"], {"name": "helper"})

    # ---------------------------------------------------------------- search
    def test_search_finds_no_hidden_content(self):
        def found(q):
            st, lst = self.get("/api/chains?limit=100&q=" + urllib.request.quote(q))
            self.assertEqual(st, 200, lst)
            return [r["id"] for r in lst["items"]]

        def by(s):
            return [r["id"] for r in self.get("/api/chains?limit=100&session=" + s)[1]["items"]]
        self.assertIn("d-100-root", found("quokka"))
        self.assertIn(TOPIC, found(TOPIC_TITLE.lower()))
        self.assertIn("d-100-root", found(TOPIC))
        self.assertIn("d-100-root", by("OPS"))
        for role in (self.as_viewer, self.as_asker):
            role()
            self.assertEqual(found("quokka"), [], "a hidden ticket title")
            self.assertEqual(found(TOPIC_TITLE), [], "a topic title")
            self.assertEqual(found(TOPIC), [], "a t- ref")
            self.assertNotIn("d-100-root", by("OPS"), "a session that only left notes")
            self.assertEqual(found("owner@example.com"), [], "an email the viewer does not get")
            self.assertIn("d-100-root", found("DEMO-123"), "what the viewer does get is searchable")

    def test_list_rows_and_filters(self):
        st, lst = self.get("/api/chains?limit=100")
        rows = {r["id"]: r for r in lst["items"]}
        self.assertEqual(set(rows), {"d-100-root", "d-90-up", "d-95-noteonly", "d-400-oc", "c-200-con", "d-85-perm", TOPIC})
        r = rows["d-100-root"]
        self.assertEqual((r["committee"], r["red_line"], r["notes"], r["stances"]),
                         (True, True, 2, {"recommend": 1, "agree": 1, "object": 0, "silent": 1}))
        self.assertEqual(r["refs"], ["d-90-up", TOPIC, "d-95-noteonly"])
        ids = [x["id"] for x in lst["items"]]
        self.assertEqual(ids, sorted(ids, key=lambda i: (rows[i]["created_at"], i), reverse=True))
        self.assertEqual([x["id"] for x in self.get("/api/chains?committee=1")[1]["items"]], ["d-100-root"])
        self.assertEqual([x["id"] for x in self.get("/api/chains?kind=consensus")[1]["items"]], ["c-200-con"])
        self.assertEqual([x["id"] for x in self.get("/api/chains?kind=owner_call")[1]["items"]], ["d-400-oc"])
        self.assertEqual([x["id"] for x in self.get("/api/chains?status=pending")[1]["items"]], ["d-400-oc", "d-95-noteonly"])
        self.assertEqual([x["id"] for x in self.get("/api/chains?since=%d&until=%d" % (NOW - 81 * MIN, NOW - 79 * MIN))[1]["items"]],
                         ["d-100-root"])
        st, p1 = self.get("/api/chains?limit=2")
        st, p2 = self.get("/api/chains?limit=2&before=" + p1["next"])
        self.assertEqual(len(p1["items"]) + len(p2["items"]), 4)
        self.assertNotEqual({x["id"] for x in p1["items"]} & {x["id"] for x in p2["items"]}, {p1["items"][0]["id"]})
        self.as_viewer()
        st, lst = self.get("/api/chains?limit=100")
        self.assertTrue(all(r["notes"] is None for r in lst["items"]))
        self.assertEqual([r["refs"] for r in lst["items"] if r["id"] == "d-100-root"], [["d-90-up"]])
        self.assertNotIn("OPS", [r for r in lst["items"] if r["id"] == "d-100-root"][0]["participants"])
        self.assertFalse(lst["notes_visible"])

    def test_list_red_line_and_permissions(self):
        ids = lambda q: [x["id"] for x in self.get("/api/chains?limit=100&" + q)[1]["items"]]  # noqa: E731
        self.assertEqual(ids("red_line=1"), ["d-100-root"])
        self.assertNotIn("d-100-root", ids("red_line=0"))
        self.assertIn("d-85-perm", ids("permissions=1"))
        self.assertIn("d-85-perm", ids(""), "no permissions= keeps today's list")
        self.assertNotIn("d-85-perm", ids("permissions=0"))
        self.assertEqual(ids("permissions=0&kind=permission"), [])
        self.assertEqual(ids("kind=permission"), ["d-85-perm"])
        self.assertEqual(set(ids("permissions=0")), set(ids("")) - {"d-85-perm"})
        for q in ("red_line=yes", "permissions=2", "red_line=1&red_line=0", "permissions="):
            self.assertEqual(self.get("/api/chains?" + q)[0], 400, q)

    def test_person_lanes(self):
        """The graph's lanes: two approvers both masked as "approver" keep two lanes (an opaque per-chain
        key, never the label or the email); one person under two spellings is one lane; a session
        code has no lane key (its code is the lane)."""
        write_fleet(self.port, approvers="[local, first.approver@example.com, second.approver@example.com]")
        st, out = self.get("/api/chains/m-320-two")
        self.assertEqual(st, 200, out)
        got = [(n["by"], n.get("lane")) for n in out["nodes"] if n["type"] in ("message", "reply")]
        self.assertEqual(got, [("owner", "p1"), ("approver", "p2"), ("approver", "p3"), ("API", None), ("approver", "p2")])
        self.assertNotIn("example.com", json.dumps(out))
        st, out = self.get("/api/chains/d-100-root")
        self.assertEqual([n for n in out["nodes"] if "lane" in n and n["type"] in ("stance", "question", "note")], [],
                         "sessions are lanes by their code")

    # ---------------------------------------------------------------- config
    def test_bad_config_fails_closed(self):
        for val in ('"everyone"', "[viewers]", "true", "1", '""', "{a: b}"):
            write_fleet(self.port, approvers="[owner@example.com]", extra="chain:\n  notes_visible_to: %s\n" % val)
            st, out = self.get("/api/chains/d-100-root")
            self.assertEqual((st, out["notes_hidden"], out["notes_visible"]), (200, 2, False), val)
        write_fleet(self.port, approvers="[owner@example.com]", extra="chain: viewers\n")
        self.assertFalse(self.get("/api/chains/d-100-root")[1]["notes_visible"], "chain must be a mapping")
        write_fleet(self.port, approvers="[owner@example.com]", extra="chain:\n  notes_visible_to: viewers\n")
        st, out = self.get("/api/chains/d-100-root")
        self.assertEqual((out["notes_hidden"], out["notes_visible"]), (0, True))
        self.assertEqual(len([n for n in out["nodes"] if n["type"] == "note"]), 2)
        self.assertEqual(self.get("/api/chains/" + TOPIC)[0], 200)
        self.assertNotIn(TICKET_TITLE, json.dumps(out), "notes for viewers never opens ticket text")
        self.assertEqual(chain.notes_visible_to({"chain": {"notes_visible_to": " Viewers "}}), "viewers")
        self.assertEqual(chain.notes_visible_to({}), "deciders")
        self.assertEqual(chain.notes_visible_to(None), "deciders")

    # ---------------------------------------------------------------- the route's checks
    def test_route_checks(self):
        self.assertEqual(self.get("/api/chains", {})[0], 403)
        self.assertEqual(self.get("/api/chains/d-100-root", {})[0], 403)
        st, out = self.get("/api/chains/d-100-root", {"X-Board": "1", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual((st, out["error"]), (403, "csrf"))
        self.assertEqual(self.get("/api/chains/d-100-root", {"X-Board": "1", "Sec-Fetch-Site": "same-origin"})[0], 200)
        for bad in ("x-1-a", "d-1", "t-1-abc", "t-17000-ABCDEF", "..%2Fetc", "d-1-a%2F..", "", "t-1700000000-abcdef12"):
            st, out = self.get("/api/chains/" + bad)
            self.assertEqual((st, out.get("error")), (400, "bad_id"), bad)
        self.assertEqual(self.get("/api/chains/d-1-missing")[0], 404)
        for q in ("limit=0", "limit=101", "before=x", "kind=nope", "committee=yes", "since=abc", "session=a%20b",
                  "status=Pending", "q=" + "x" * 201, "zzz=1", "limit=1&limit=2"):
            self.assertEqual(self.get("/api/chains?" + q)[0], 400, q)
        self.assertEqual(self.get("/api/chains/d-100-root", {"X-Board": "1", "Host": "evil.example"})[0], 421)

    def test_emails_masked_for_non_owners(self):
        st, out = self.get("/api/chains/d-90-up")
        self.assertNotIn("owner@example.com", json.dumps(out), "local is an approver, not an owner")
        st, out = self.get("/api/chains/d-400-oc")
        self.assertNotIn("asker@example.com", json.dumps(out))


# ---------------------------------------------------------------------- caps (no server)
class Caps(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="caps.", dir=TMP)

    def p(self, *a):
        return os.path.join(self.home, *a)

    def decision(self, sessions, per_session, replies=0, notes=0):
        """d-1-cap answered by the committee, an owner's call on m-1-cap (REPLIES), advice with PER_SESSION
        stances from each of SESSIONS, NOTES notes."""
        stances = []
        for i in range(per_session):
            for s in sessions:
                stances.append({"by": s, "stance": "agree" if i % 2 else "object", "note": "%s %d" % (s, i),
                                "at": NOW - 10 ** 6 + i * 1000 + sessions.index(s), "binding": BIND})
        w(self.p("decisions", "d-1-cap.json"), {
            "id": "d-1-cap", "kind": "owner_call", "from": "asker", "question": "Q?", "status": "relayed", "answer": "approve",
            "answered_by": "committee", "answered_at": NOW - 1000, "relayed_at": NOW - 500, "created_at": NOW - 2 * 10 ** 6,
            "message_id": "m-1-cap", "advisor": sessions[0],
            "committee": {"participants": sessions, "stances": [{"by": s, "stance": "agree", "at": NOW - 2000} for s in sessions],
                          "decided_at": NOW - 1000}})
        w(self.p("advice", "d-1-cap.json"), {"decision_id": "d-1-cap", "from": sessions[0], "participants": sessions,
                                             "recommendation": "r", "stances": stances, "created_at": NOW - 10 ** 6})
        w(self.p("messages", "m-1-cap.json"), {"id": "m-1-cap", "to": "triage", "body": "hi", "by": "asker",
                                               "created_at": NOW - 3 * 10 ** 6, "status": "relayed"})
        for i in range(replies):
            w(self.p("messages", "m-1-cap", "replies", "r-%d-%06x.json" % (NOW - 10 ** 6 + i, i)),
              {"from": sessions[0], "body": "reply %d" % i, "created_at": NOW - 10 ** 6 + i})
        jl(self.p("discuss", "d-1-cap.jsonl"), [note(NOW - 10 ** 6 + i * 10, "d-1-cap", "OPS", "note %d" % i) for i in range(notes)])

    def build(self, reader=True):
        return chain.build(self.home, "d-1-cap", reader, reader, now=NOW)

    def types(self, out):
        c = {}
        for n in out["nodes"]:
            c[n["type"]] = c.get(n["type"], 0) + 1
        return c

    def assert_never_dropped(self, out, sessions):
        ids = {n["id"] for n in out["nodes"]}
        for nid in ("q:d-1-cap", "a:d-1-cap", "cm:d-1-cap"):
            self.assertIn(nid, ids)
        latest = {n["by"] for n in out["nodes"] if n["type"] == "stance" and n["latest"]}
        self.assertEqual(latest, set(sessions))

    def test_owner_call_draws_no_relay(self):
        """An owner's call goes back to its thread, never to a session: no relay node or relays edge,
        answered (by the committee here), noted or replaced."""
        self.decision(["API", "WEB"], 1)
        for extra in ({}, {"owner_call_result": "noted", "answer": None, "answered_by": None, "committee": None},
                      {"owner_call_result": "replaced"}):
            path = self.p("decisions", "d-1-cap.json")
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
            d.update(extra)
            d = {k: v for k, v in d.items() if v is not None}
            w(path, d)
            out = self.build()
            self.assertFalse([n for n in out["nodes"] if n["type"] == "relay"], extra)
            self.assertFalse([e for e in out["edges"] if e["type"] == "relays"], extra)
            if extra.get("owner_call_result") == "noted":     # noted: no answer either
                self.assertNotIn("a:d-1-cap", {n["id"] for n in out["nodes"]})

    def test_per_source_caps(self):
        self.decision(["API", "WEB"], 25, replies=60, notes=210)
        out = self.build()
        c = self.types(out)
        self.assertEqual(c["reply"], 50)
        self.assertEqual(c["stance"], 40)
        self.assertEqual(c["note"], 200)
        self.assertEqual(out["truncated"], {"notes": 10, "replies": 10, "stances": 10, "votes": 0})
        self.assertLessEqual(len(out["nodes"]), chain.MAX_NODES)
        self.assert_never_dropped(out, ["API", "WEB"])
        kept = sorted(n["at"] for n in out["nodes"] if n["type"] == "note")
        self.assertEqual(kept[0], NOW - 10 ** 6 + 10 * 10, "the oldest notes go first")

    def test_total_cap_drops_notes_first(self):
        # 200 notes + 50 replies + 3 x 20 stances + the rest: over 300, so old notes go
        self.decision(["API", "WEB", "QA"], 20, replies=50, notes=200)
        out = self.build()
        c = self.types(out)
        self.assertEqual(len(out["nodes"]), chain.MAX_NODES)
        self.assertEqual((c["reply"], c["stance"]), (50, 60))
        dropped = 200 - c["note"]
        self.assertGreater(dropped, 0)
        self.assertEqual(out["truncated"], {"notes": dropped, "replies": 0, "stances": 0, "votes": 0})
        self.assert_never_dropped(out, ["API", "WEB", "QA"])

    def test_total_cap_then_replies_then_stances(self):
        sessions = ["S%02d" % i for i in range(16)]
        self.decision(sessions, 20, replies=50, notes=5)
        out = self.build()
        c = self.types(out)
        self.assertEqual(len(out["nodes"]), chain.MAX_NODES)
        self.assertNotIn("note", c)
        self.assertNotIn("reply", c)
        t = out["truncated"]
        self.assertEqual((t["notes"], t["replies"]), (5, 50))
        self.assertEqual(t["stances"], 320 - c["stance"])
        self.assert_never_dropped(out, sessions)
        # the stances kept are the newest of each session's history
        self.assertEqual(len([n for n in out["nodes"] if n["type"] == "stance" and n["latest"]]), 16)

    def test_non_reader_notes_neither_shown_nor_counted_as_truncated(self):
        self.decision(["API", "WEB"], 1, notes=210)
        out = self.build(reader=False)
        self.assertEqual(out["notes_hidden"], 210)
        self.assertEqual(out["truncated"]["notes"], 0)
        self.assertNotIn("note", self.types(out))

    def test_votes_cap(self):
        votes = [{"by": "API", "vote": "agree" if i % 2 else "object", "at": NOW - 10 ** 5 + i} for i in range(25)]
        w(self.p("consensus", "c-1-cap.json"), {"id": "c-1-cap", "from": "API", "participants": ["API"], "proposal": "p",
                                                "status": "pending", "created_at": NOW - 10 ** 6, "votes": votes})
        out = chain.build(self.home, "c-1-cap", True, True, now=NOW)
        self.assertEqual(len([n for n in out["nodes"] if n["type"] == "vote"]), 20)
        self.assertEqual(out["truncated"]["votes"], 5)
        self.assertEqual([n["vote"] for n in out["nodes"] if n["type"] == "vote" and n["latest"]], ["object"])

    def test_bad_root_id(self):
        for bad in ("../x", "d-1", "t-1-abcdef0", None, 5):
            with self.assertRaises(ValueError):
                chain.build(self.home, bad, True, True)
        self.assertIsNone(chain.build(self.home, "d-2-none", True, True))

    def test_never_reads_events(self):
        os.makedirs(self.home, exist_ok=True)
        self.decision(["API"], 1)
        os.mkdir(self.p("events.jsonl"))   # a directory: any read of it would raise
        self.assertIsNotNone(self.build())


class Hardening(unittest.TestCase):
    """Review fixes: hidden-title replacement touches text only, stray files, least-privilege nodes."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="hard.", dir=TMP)

    def p(self, *a):
        return os.path.join(self.home, *a)

    def base(self):
        w(self.p("decisions", "d-1-ans.json"), {
            "id": "d-1-ans", "kind": "question", "from": "API", "question": "Ship rollout-plan now?", "options": ["yes", "no"],
            "context": "CONTEXT-LEAK", "summary": "SUMMARY-LEAK", "status": "relayed", "answer": "yes", "answered_by": "local",
            "answered_at": NOW - 1000, "relayed_at": NOW - 500, "created_at": NOW - 10 ** 6, "task_id": "t-ans"})
        w(self.p("tasks", "t-ans.json"), {"id": "t-ans", "title": "answer", "status": "active", "owner": "API",
                                          "ticket": {"provider": "demo", "key": "DEMO-5"}, "gates": []})
        w(self.p("tasks", "t-rel.json"), {"id": "t-rel", "title": "rollout-plan", "status": "active", "owner": "WEB",
                                          "ticket": {"provider": "demo", "key": "DEMO-6"},
                                          "pr": {"url": "https://example.com/rollout-plan/pull/7", "state": "open"},
                                          "gates": [{"stage": "review", "gate": "review", "decision_id": "d-1-ans", "status": "approved"}]})

    def test_hidden_titles_touch_text_only(self):
        self.base()
        out = chain.build(self.home, "d-1-ans", False, False, now=NOW)
        types = sorted(n["type"] for n in out["nodes"])
        self.assertEqual(types, sorted(["question", "answer", "relay", "task", "task", "gate", "ticket", "ticket", "pr"]), types)
        ans = [n for n in out["nodes"] if n["type"] == "answer"][0]
        self.assertEqual((ans["id"], ans["via"]), ("a:d-1-ans", "board"))
        pr = [n for n in out["nodes"] if n["type"] == "pr"][0]
        self.assertEqual((pr["id"], pr["url"]), ("pr:https://example.com/rollout-plan/pull/7", "https://example.com/rollout-plan/pull/7"))
        q = [n for n in out["nodes"] if n["type"] == "question"][0]
        self.assertEqual((q["kind"], q["question"]), ("question", "Ship DEMO-6 now?"), "text is still replaced")
        self.assertEqual(sorted(n["title"] for n in out["nodes"] if n["type"] == "task"), ["DEMO-5", "DEMO-6"])
        self.assertEqual({e["type"] for e in out["edges"]} >= {"answers", "gates", "led_to"}, True)
        self.assertEqual(out["root"]["kind"], "question")

    def test_hidden_title_in_every_free_text_field(self):
        """Fail closed: a ticket title copied into any free-text field reaches no non-reader."""
        title = "Capybara Rollout Plan"
        w(self.p("tasks", "t-cap.json"), {"id": "t-cap", "title": title, "status": "active",
                                          "ticket": {"provider": "demo", "key": "DEMO-40"}, "gates": []})
        w(self.p("decisions", "d-10-cap.json"), {
            "id": "d-10-cap", "kind": "question", "from": "API", "question": "Which first?", "options": [title, "later"],
            "status": "relayed", "answer": title, "answered_by": "committee", "answered_at": NOW - 100,
            "relayed_at": NOW - 50, "created_at": NOW - 10 ** 6, "task_id": "t-cap", "resolve_note": "per " + title,
            "committee": {"participants": ["API", "WEB"], "recommended_by": "WEB", "option": title,
                          "rationale": "do %s first" % title, "decided_at": NOW - 100,
                          "stances": [{"by": "WEB", "stance": "recommend", "at": NOW - 300, "note": "because " + title},
                                      {"by": "API", "stance": "agree", "at": NOW - 200, "note": title}]}})
        w(self.p("advice", "d-10-cap.json"), {
            "decision_id": "d-10-cap", "from": "WEB", "participants": ["API", "WEB"], "option": title,
            "recommendation": "start with " + title, "created_at": NOW - 400, "updated_at": NOW - 200,
            "stances": [{"by": "WEB", "stance": "recommend", "at": NOW - 300, "note": "because " + title, "binding": BIND},
                        {"by": "API", "stance": "object", "at": NOW - 250, "note": "not " + title, "binding": BIND},
                        {"by": "API", "stance": "agree", "at": NOW - 200, "note": "ok " + title, "binding": BIND}]})
        w(self.p("consensus", "c-11-cap.json"), {
            "id": "c-11-cap", "from": "API", "participants": ["API", "WEB"], "ref": "d-10-cap", "proposal": "Ship " + title,
            "status": "agreed", "created_at": NOW - 90, "decided_at": NOW - 80,
            "votes": [{"by": "API", "vote": "agree", "at": NOW - 90, "note": "for " + title},
                      {"by": "WEB", "vote": "agree", "at": NOW - 80, "note": title}]})
        w(self.p("messages", "m-12-cap.json"), {
            "id": "m-12-cap", "to": "API", "body": "about " + title, "by": "local", "created_at": NOW - 70,
            "status": "declined", "release_note": "released: " + title, "held_reason": "held: " + title,
            "declined_reason": "declined: " + title})
        w(self.p("messages", "m-12-cap", "replies", "r-%d-aaaaaa.json" % (NOW - 60)),
          {"from": "API", "body": "reply on " + title, "created_at": NOW - 60})
        jl(self.p("discuss", "m-12-cap.jsonl"), [note(NOW - 55, "m-12-cap", "WEB", "note on " + title)])
        for reader in (True, False):
            outs = [chain.build(self.home, r, reader, reader, now=NOW) for r in ("d-10-cap", "c-11-cap", "m-12-cap")]
            outs.append(chain.listing(self.home, reader, reader, now=NOW))
            blob = json.dumps(outs)
            if reader:
                self.assertIn(title, blob, "a reader still reads it")
                continue
            self.assertNotIn(title, blob)
            self.assertNotIn("Capybara", blob)
        d = chain.build(self.home, "d-10-cap", False, False, now=NOW)
        q = [n for n in d["nodes"] if n["type"] == "question"][0]
        self.assertEqual(q["options"], ["DEMO-40", "later"])
        st = {n["stance"]: n for n in d["nodes"] if n["type"] == "stance" and n["latest"]}
        self.assertEqual((st["recommend"]["option"], st["recommend"]["reason"]), ("DEMO-40", "because DEMO-40"))
        cm = [n for n in d["nodes"] if n["type"] == "committee"][0]
        self.assertEqual((cm["option"], cm["stances"][0]["note"]), ("DEMO-40", "because DEMO-40"))
        self.assertEqual({n["type"] for n in d["nodes"]} >= {"question", "stance", "committee", "answer", "relay", "task"}, True)
        m = chain.build(self.home, "m-12-cap", False, False, now=NOW)
        msg = [n for n in m["nodes"] if n["type"] == "message"][0]
        self.assertEqual((msg["id"], msg["status"], msg["held_reason"], msg["declined_reason"], msg["release_note"]),
                         ("msg:m-12-cap", "declined", "held: DEMO-40", "declined: DEMO-40", "released: DEMO-40"))

    def test_question_and_task_nodes_least_privilege(self):
        self.base()
        out = chain.build(self.home, "d-1-ans", True, True, now=NOW)
        blob = json.dumps(out)
        self.assertNotIn("CONTEXT-LEAK", blob)
        self.assertNotIn("SUMMARY-LEAK", blob)
        q = [n for n in out["nodes"] if n["type"] == "question"][0]
        self.assertFalse({"summary", "context"} & set(q))
        for n in out["nodes"]:
            if n["type"] == "task":
                self.assertNotIn("by", n)

    def test_stray_decision_file_is_skipped(self):
        self.base()
        w(self.p("decisions", "x.json"), {"id": "x", "created_at": "soon"})
        w(self.p("decisions", "d-2-bad.json"), {"id": "x", "created_at": NOW})
        self.assertIsNotNone(chain.build(self.home, "d-1-ans", True, True, now=NOW))
        ids = [r["id"] for r in chain.listing(self.home, True, True, now=NOW)["items"]]
        self.assertEqual(ids, ["d-1-ans"])

    def test_listing_hides_every_copied_title(self):
        self.base()
        jl(self.p("tickets", "done.jsonl"), [{"id": "dt-1", "at": NOW - 100, "provider": "demo", "key": "DEMO-8",
                                              "title": "Walrus Cleanup", "how": "manual", "by": "local"}])
        w(self.p("tasks", "t-take.json"), {"id": "t-take", "title": "x", "status": "active",
                                           "ticket": {"provider": "demo", "key": "DEMO-9", "title_at_take": "Narwhal Audit"}})
        w(self.p("messages", "m-1-tk.json"), {"id": "m-1-tk", "to": "API", "body": "b", "by": "local", "created_at": NOW - 10 ** 6,
                                              "status": "relayed", "ticket": {"provider": "demo", "key": "DEMO-7", "title": "Okapi Sync"}})
        w(self.p("decisions", "d-3-t.json"), {"id": "d-3-t", "kind": "question", "from": "WEB", "status": "pending",
                                              "question": "Walrus Cleanup, Narwhal Audit or Okapi Sync first?", "created_at": NOW - 10})
        rows = {r["id"]: r for r in chain.listing(self.home, False, False, now=NOW)["items"]}
        self.assertEqual(rows["d-3-t"]["title"], "DEMO-8, DEMO-9 or DEMO-7 first?")
        rows = {r["id"]: r for r in chain.listing(self.home, True, True, now=NOW)["items"]}
        self.assertEqual(rows["d-3-t"]["title"], "Walrus Cleanup, Narwhal Audit or Okapi Sync first?")

    def test_consensus_topic_ref_and_link_summaries(self):
        w(self.p("snapshot.json"), {"sessions": [{"session_id": "sid-9", "code": "OPS"}]})
        w(self.p("decisions", "d-5-up.json"), {"id": "d-5-up", "kind": "question", "session_id": "sid-9", "question": "Up?",
                                               "status": "pending", "created_at": NOW - 10 ** 6})
        w(self.p("consensus", "c-6-con.json"), {"id": "c-6-con", "from": "API", "participants": ["API"], "ref": TOPIC,
                                                "proposal": "P", "status": "pending", "votes": [], "created_at": NOW - 10})
        w(self.p("decisions", "d-7-down.json"), {"id": "d-7-down", "kind": "question", "from": "API", "question": "Down?",
                                                 "status": "pending", "created_at": NOW - 5, "follows": ["d-5-up"]})
        out = chain.build(self.home, "c-6-con", False, False, now=NOW)
        self.assertIsNone([n for n in out["nodes"] if n["type"] == "consensus"][0]["ref"])
        self.assertEqual(out["root"]["refs"], [])
        out = chain.build(self.home, "c-6-con", True, True, now=NOW)
        self.assertEqual([n for n in out["nodes"] if n["type"] == "consensus"][0]["ref"], TOPIC)
        out = chain.build(self.home, "d-7-down", True, True, now=NOW)
        link = [n for n in out["nodes"] if n["type"] == "link"][0]
        self.assertEqual((link["target"], link["from"]), ("d-5-up", "OPS"), "summary through decision_row (by_sid)")
        self.assertEqual(chain.build(self.home, "d-5-up", True, True, now=NOW)["root"]["from"], "OPS")

    def test_committee_fallback_binding_only_for_stances(self):
        w(self.p("decisions", "d-8-cm.json"), {
            "id": "d-8-cm", "kind": "question", "from": "API", "question": "Q?", "status": "relayed", "answer": "yes",
            "answered_by": "committee", "answered_at": NOW - 100, "created_at": NOW - 10 ** 6,
            "committee": {"participants": ["API", "WEB"], "decided_at": NOW - 100,
                          "stances": [{"by": "WEB", "stance": "agree", "at": NOW - 200}, {"by": "OPS", "stance": "maybe", "at": NOW - 150}]}})
        rows = {r["session"]: r for r in chain.build(self.home, "d-8-cm", True, True, now=NOW)["committee"]["rows"]}
        self.assertTrue(rows["WEB"]["binding"])
        self.assertNotEqual(rows.get("OPS", {}).get("binding"), True)


def main():
    try:
        return unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a == "-v"], exit=False).result.wasSuccessful()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
