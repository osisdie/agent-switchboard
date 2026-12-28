#!/usr/bin/env python3
"""tests/test_page_chain.py — optional headless check of the decision chain drawer in
artifact/board.html (docs/contract.md "Decision chains"):

  - demo: the Trace button in Recent decisions, on a pending card's committee advice and on a
    consensus item opens the drawer; ?d= with no live card and ?chain= open it too; it is
    non-modal; formal records and discussion notes look different; the filters; the committee
    table (a session that only left notes is "not asked", notes in their own column, the stats
    count formal stances only); the asker view shows the hidden-note count and no note;
    繁體中文 is complete; no horizontal scroll at 390 px; dark mode;
  - the graph tab (demo): one focusable button per timeline entry; Enter / Space / a click jump to
    and highlight the entry; notes dashed, formal records solid; two approvers masked alike keep two
    lanes; past 7 columns the rest share "Others"; the element budget; dark mode; 390 px (the graph
    scrolls in its own box);
  - the decision log (demo): Recent decisions unchanged until opened; the filters; no permission
    prompt by default; Trace; kept across a reload; storage blocked; 390 px;
  - a real bin/board-serve: an approver reads the notes, a viewer gets the count only and no
    ticket title; ?d= for an answered decision opens its chain, an unknown one shows the notice;
    the graph has a note-only lane for the approver and no note, note edge or note lane for the
    viewer; the decision log pages through /api/chains with "Load more" (the `next` cursor),
    sends its filters there and keeps them across a reload;
  - the claude.ai Artifact: a partial chain from the mirrored state, marked as such.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and exits
0, so it never blocks anyone. CI installs both and sets CHAIN_PAGE_REQUIRED=1: then a missing
playwright or browser fails (exit 1) instead of skipping.

  python3 tests/test_page_chain.py [-v]

PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell when the one
playwright expects is not installed. Screenshots go to $CHAIN_SHOTS when it is set. Never touches
~/.agent-switchboard.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
# `board answer` refuses under an agent session (lib/committee.py answer_guard): the committee's
# test mode (a board home under /tmp, a registry of its own) keeps this runnable from one.
os.environ.setdefault("BOARD_COMMITTEE_TEST", "1")
os.environ.setdefault("CLAUDE_SESSIONS_DIR", os.path.join(tempfile.gettempdir(), "sb-no-sessions-%d" % os.getpid()))

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PAGE_FILE = os.path.join(REPO, "artifact", "board.html")
PAGE = "file://" + PAGE_FILE
VERBOSE = "-v" in sys.argv[1:]
SHOTS = os.environ.get("CHAIN_SHOTS") or None
REQUIRED = os.environ.get("CHAIN_PAGE_REQUIRED") == "1"


def skip(why):
    print(("FAIL (CHAIN_PAGE_REQUIRED=1): " if REQUIRED else "skipped: ") + why)
    sys.exit(1 if REQUIRED else 0)


try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("python playwright is not installed")

passed = failed = 0


def check(name, cond, detail=None):
    global passed, failed
    if cond:
        passed += 1
        if VERBOSE:
            print("  ok   " + name)
    else:
        failed += 1
        print("  FAIL " + name)
        if detail is not None:
            print("       " + str(detail)[:500])


def dictionary():
    src = open(PAGE_FILE, encoding="utf-8").read()
    body = src[src.index("function ZH_TW() {"):]
    body = body[body.index("return {") + len("return "):body.index("\n    };") + 6]
    return json.loads(re.sub(r",\s*}$", "}", body.strip()))


VIEW_JS = """() => {
  const q = (s) => document.querySelector(s);
  const all = (s) => [...document.querySelectorAll(s)];
  const d = q('#chain');
  const ev = (sel) => { const e = q(sel); if (!e) return null; const s = getComputedStyle(e);
    return { border: s.borderLeftStyle, bg: s.backgroundColor, indent: s.marginLeft, verbWeight: getComputedStyle(e.querySelector('.verb')).fontWeight,
             verbStyle: getComputedStyle(e.querySelector('.verb')).fontStyle }; };
  return {
    open: !!d && d.open, modal: !!d && d.matches(':modal'), id: q('#chain-id') ? q('#chain-id').textContent : null,
    body: q('#chain-body') ? q('#chain-body').innerText : '',
    types: all('#chain-body .ch-ev').map((e) => e.dataset.type),
    formal: ev('#chain-body .ch-ev.formal'), informal: ev('#chain-body .ch-ev.informal'),
    rows: all('#chain-body table.ch-cmt tbody tr').map((r) => [...r.children].map((c) => c.textContent)),
    heads: all('#chain-body table.ch-cmt thead th').map((e) => e.textContent),
    stats: q('#chain-body .ch-stats') ? q('#chain-body .ch-stats').textContent : null,
    hidden: q('#chain-body .ch-hidden') ? q('#chain-body .ch-hidden').textContent : null,
    tabs: all('#chain-body [role=tab]').map((e) => [e.textContent, e.getAttribute('aria-selected')]),
    toasts: all('.toast').map((t) => t.textContent), search: location.search,
    hl: all('#chain-body .ch-ev.ch-hl').map((e) => e.dataset.node), active: document.activeElement ? (document.activeElement.dataset.node || null) : null,
    overflow: document.scrollingElement.scrollWidth > innerWidth + 1,
    dlgOverflow: !!d && d.open && d.scrollWidth > d.clientWidth + 1,
    rowOverflow: all('#chain-body .ch-ev, #chain-body tr').some((r) => r.scrollWidth > r.clientWidth + 1),
    width: d && d.open ? d.getBoundingClientRect().width : 0,
    bg: d ? getComputedStyle(d).backgroundColor : null,
    focus: document.activeElement ? document.activeElement.id : null,
  };
}"""

GRAPH_JS = """() => {
  const q = (s) => document.querySelector(s), all = (s) => [...document.querySelectorAll(s)];
  const svg = q('#chain-graph svg.chg'), wrap = q('#chain-graph .chg-wrap');
  const cs = (e, p) => (e ? getComputedStyle(e)[p] : null);
  const nodes = all('#chain-graph .chg-node');
  const heads = all('#chain-graph .chg-lh');
  const xOf = (g) => Number((g.getAttribute('transform') || '').slice('translate('.length).split(' ')[0]);
  return {
    svg: !!svg, ariaHidden: svg ? svg.getAttribute('aria-hidden') : null, role: svg ? svg.getAttribute('role') : null,
    heads: heads.map((e) => [...e.childNodes].filter((c) => c.nodeType === 3).map((c) => c.textContent).join('')), headX: heads.map((e) => Number(e.getAttribute('x'))),
    nodes: nodes.map((g) => ({ id: g.dataset.node, lane: g.dataset.lane, cls: g.getAttribute('class'), tab: g.getAttribute('tabindex'),
      role: g.getAttribute('role'), label: g.getAttribute('aria-label') || '', x: xOf(g), dash: cs(g.querySelector('.chg-dot'), 'strokeDasharray') })),
    edges: all('#chain-graph .chg-edge').map((e) => ({ for: e.dataset.for, cls: e.getAttribute('class'), dash: cs(e, 'strokeDasharray'), stroke: cs(e, 'stroke') })),
    timeline: 0, count: all('#chain-graph *').length, formalFill: cs(q('#chain-graph .chg-node.formal .chg-dot'), 'fill'),
    wrapBg: cs(wrap, 'backgroundColor'), wrapScroll: wrap ? wrap.scrollWidth > wrap.clientWidth : null,
    overflow: document.scrollingElement.scrollWidth > innerWidth + 1,
    dlgOverflow: q('#chain').scrollWidth > q('#chain').clientWidth + 1,
    cap: q('#chain-graph-cap') ? q('#chain-graph-cap').textContent : null,
    tabs: all('#chain-body [role=tab]').map((e) => [e.id, e.getAttribute('aria-selected')]),
  };
}"""

LOG_JS = """() => {
  const q = (s) => document.querySelector(s), all = (s) => [...document.querySelectorAll(s)];
  const bar = q('#dlog-bar'), more = q('#dlog-more');
  return {
    open: q('#dlog-toggle').getAttribute('aria-expanded') === 'true', bar: !!bar && !bar.hidden,
    ids: all('#dec-history-list li').map((li) => li.dataset.id || li.dataset.key), traces: all('#dec-history-list li .trace-btn').length,
    status: q('#dlog-status').hidden ? null : q('#dlog-status').textContent, sum: q('#dec-history-sum').textContent,
    more: !!more && !more.hidden, kind: (q('#dlog-bar select[data-f=kind]') || {}).value, kw: (q('#dlog-bar input[data-f=q]') || {}).value,
    red: (q('#dlog-bar input[data-f=red]') || {}).checked, overflow: document.scrollingElement.scrollWidth > innerWidth + 1,
    rowOverflow: all('#dec-history-list li, #dlog-bar').some((r) => r.scrollWidth > r.clientWidth + 1),
  };
}"""

OPEN_LOG_JS = """() => { const d = document.getElementById('dec-history'); d.hidden = false; d.open = true;
  const t = document.getElementById('dlog-toggle'); if (t.getAttribute('aria-expanded') !== 'true') t.click(); }"""

TEXTS_JS = """() => {
  const out = [], root = document.getElementById('chain');
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const t = n.textContent.trim(); if (t) out.push(t); }
  for (const el of root.querySelectorAll('[title], [aria-label], [data-label]')) {
    for (const a of ['title', 'aria-label']) { const v = el.getAttribute(a); if (v && v.trim()) out.push(v.trim()); }
  }
  return out;
}"""

CLAUDE_STUB = """(() => {
  const now = Date.now();
  const rows = { decisions: [{ id: 'd-1700000000-art1', kind: 'question', from: 'API', question: 'Ship the artifact build?',
      options: ['yes', 'no'], status: 'relayed', answer: 'yes', answered_by: 'u_x', answered_at: now - 60000,
      relayed_at: now - 30000, created_at: now - 120000 }] };
  const snap = (docs) => ({ docs: docs.map((d) => ({ id: d.id, exists: true, data: () => d })), metadata: { fromCache: false } });
  const query = (name) => { const q = { orderBy: () => q, limit: () => q, where: () => q,
    onSnapshot(cb) { setTimeout(() => cb(snap(rows[name] || [])), 0); return () => {}; } }; return q; };
  const doc = (path) => ({
    onSnapshot(cb) { const d = path === 'meta/operator' ? { heartbeat_at: Date.now(), approver_ids: [], release_manager_ids: [] } : null;
      setTimeout(() => cb({ exists: !!d, data: () => d }), 0); return () => {}; },
    set: async () => {}, update: async () => {} });
  const db = { collection: query, doc };
  const me = { id: 'u_test_me', name: '', avatarUrl: '', color: '#777', email: null, isOwner: false, canEdit: true };
  const user = { id: async () => me.id, canEdit: async () => true, isOwner: async () => false,
    can: async () => null, me: async () => me };
  window.claude = { use: (name) => Promise.resolve(name === 'user' ? user : name === 'db' ? db : null) };
})();"""


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def w(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def fixtures(home, pages=0):
    now = int(time.time() * 1000)
    m = 60000
    # the decision log's paging: older answered asks (after done1 in Recent decisions) and a
    # permission prompt the log leaves out by default
    for i in range(pages):
        w(os.path.join(home, "decisions", "d-17000001%02d-pg%02d.json" % (i, i)), {
            "id": "d-17000001%02d-pg%02d" % (i, i), "kind": "question", "from": "WEB", "question": "Paged ask %02d?" % i,
            "options": ["yes", "no"], "status": "answered", "answer": "yes", "answered_by": "local",
            "answered_at": now - (99 + i) * m, "created_at": now - (100 + i) * m})
    if pages:
        # sessions no longer on the board, named as CODE_RE allows: lower case and tmux's default "0"
        w(os.path.join(home, "decisions", "d-1700000400-lc1.json"), {
            "id": "d-1700000400-lc1", "kind": "question", "from": "web", "question": "Ended sessions ask?",
            "options": ["yes", "no"], "status": "answered", "answer": "yes", "answered_by": "local",
            "answered_at": now - 60 * m, "created_at": now - 70 * m})
        w(os.path.join(home, "advice", "d-1700000400-lc1.json"), {
            "decision_id": "d-1700000400-lc1", "from": "0", "participants": ["0", "web"], "option": "yes",
            "recommendation": "yes", "created_at": now - 68 * m, "updated_at": now - 65 * m,
            "stances": [{"by": "0", "stance": "recommend", "at": now - 68 * m}, {"by": "web", "stance": "agree", "note": "ok", "at": now - 65 * m}]})
        # a message thread: an ended lower-case session replies, at length (over the timeline's 400)
        w(os.path.join(home, "messages", "m-1700000500-lcm.json"), {
            "id": "m-1700000500-lcm", "to": "web", "by": "local", "body": "Ended session thread?",
            "status": "replied", "created_at": now - 50 * m})
        w(os.path.join(home, "messages", "m-1700000500-lcm", "replies", "r-1700000501-aaaaaa.json"), {
            "id": "r-1700000501-aaaaaa", "from": "web", "body": "Long reply. " * 40 + "TAILEND",
            "created_at": now - 49 * m})
        # an owner's call raised by that thread, following the ended sessions' ask: its chain shows the
        # thread and a link up to that ask, whose chain links back down (an in-page round trip)
        w(os.path.join(home, "decisions", "d-1700000600-oc1.json"), {
            "id": "d-1700000600-oc1", "kind": "owner_call", "from": "BOARD", "message_id": "m-1700000500-lcm",
            "question": "An asker's request waits for your decision", "options": ["yes", "no"],
            "status": "answered", "answer": "yes", "answered_by": "local", "answered_at": now - 47 * m,
            "created_at": now - 48 * m, "follows": ["d-1700000400-lc1"]})
        w(os.path.join(home, "decisions", "d-1700000300-perm1.json"), {
            "id": "d-1700000300-perm1", "kind": "permission", "from": "OPS", "tool_name": "Bash", "summary": "make deploy",
            "status": "answered", "answer": "allow", "answered_by": "local", "answered_at": now - 41 * m, "created_at": now - 42 * m})
    w(os.path.join(home, "decisions", "d-1700000000-done1.json"), {
        "id": "d-1700000000-done1", "kind": "question", "from": "API", "question": "Keep the redirect for %s?" % "Quokka Rollout",
        "options": ["keep", "remove"], "status": "relayed", "answer": "keep", "answered_by": "local", "answered_at": now - 20 * m,
        "relayed_at": now - 19 * m, "created_at": now - 40 * m, "task_id": "t-quokka"})
    w(os.path.join(home, "tasks", "t-quokka.json"), {"id": "t-quokka", "title": "Quokka Rollout", "owner": "API",
                                                     "ticket": {"provider": "demo", "key": "DEMO-9"}, "gates": [], "updated_at": now})
    w(os.path.join(home, "advice", "d-1700000000-done1.json"), {
        "decision_id": "d-1700000000-done1", "from": "WEB", "participants": ["WEB", "API"], "option": "keep",
        "recommendation": "keep it one release", "created_at": now - 35 * m, "updated_at": now - 30 * m,
        "stances": [{"by": "WEB", "stance": "recommend", "at": now - 35 * m}, {"by": "API", "stance": "agree", "note": "fine", "at": now - 30 * m}]})
    os.makedirs(os.path.join(home, "discuss"), exist_ok=True)
    with open(os.path.join(home, "discuss", "d-1700000000-done1.jsonl"), "w", encoding="utf-8") as fh:
        for i, (who, kind, text) in enumerate((("OPS", "concern", "add monitoring first"), ("WEB", "propose", "keep for one release"))):
            fh.write(json.dumps({"id": "n-%d-%06x" % (now - (38 - i) * m, i), "topic": "d-1700000000-done1", "from": who, "to": [],
                                 "kind": kind, "text": text, "reply_to": None, "refs": [], "at": now - (38 - i) * m}) + "\n")


def serve(tmp, approvers, pages=0):
    home, cfg, sess = (os.path.join(tmp, x) for x in ("home", "config", "sessions"))
    for d in (home, cfg, sess):
        os.makedirs(d)
    port = free_port()
    with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write("approvers: %s\nserve:\n  enabled: true\n  port: %d\nsessions:\n  - code: API\n    cwd: /w/api\n"
                 "  - code: WEB\n    cwd: /w/web\n  - code: OPS\n    cwd: /w/ops\n" % (approvers, port))
    fixtures(home, pages)
    env = dict(os.environ, BOARD_HOME=home, BOARD_CONFIG_DIR=cfg, CLAUDE_SESSIONS_DIR=sess,
               CLAUDE_JSON=os.path.join(home, "no-claude.json"), ALERT_DESKTOP="0")
    for k in list(env):
        if k.startswith(("SLACK_", "SMTP_", "LINE_", "AWS_", "BOARD_PUBLIC_URL", "BOARD_NOW_MS", "BOARD_MOCK")):
            env.pop(k)
    proc = subprocess.Popen([os.path.join(REPO, "bin", "board-serve"), "--quiet"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, "http://127.0.0.1:%d" % port


def main():
    tmp = tempfile.mkdtemp(prefix="switchboard-page-chain.")
    srvs = []
    try:
        with sync_playwright() as p:
            exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
            try:
                browser = p.chromium.launch(headless=True, executable_path=exe)
            except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
                skip("cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
            errors = []

            def new_page(ctx):
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 4" not in m.text else None)
                return pg

            def go(pg, url, wait=900):
                pg.goto("about:blank")
                pg.goto(url)
                pg.wait_for_timeout(wait)
                return pg.evaluate(VIEW_JS)

            print("demo, wide, light:")
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme="light")
            pg = new_page(ctx)
            go(pg, PAGE + "?demo=1")
            pg.evaluate("() => { const d = document.getElementById('dec-history'); d.hidden = false; d.open = true; }")
            pg.click("#dec-history-list button.trace-btn >> nth=0")
            pg.wait_for_timeout(300)
            v = pg.evaluate(VIEW_JS)
            check("Trace in Recent decisions opens the drawer", v["open"] and v["id"] == "d-3-demo", v["id"])
            check("non-modal", v["open"] and not v["modal"])
            check("focus moves into the drawer", v["focus"] == "chain-title", v["focus"])
            check("timeline: question, notes, stances, answer, relay, follow-ups",
                  {"question", "note", "stance", "answer", "relay", "ticket", "pr"} <= set(v["types"]), v["types"])
            f, i = v["formal"], v["informal"]
            check("formal and informal look different", f and i and f["border"] == "solid" and i["border"] == "dashed"
                  and f["bg"] != i["bg"] and i["indent"] != "0px" and f["verbWeight"] != i["verbWeight"] and i["verbStyle"] == "italic", (f, i))
            check("a note says it is not a vote", "discussion, not a vote" in v["body"])
            check("the board stays usable behind it", pg.evaluate("() => { const b = document.querySelector('#to-top, .secnav a, button');"
                                                                  " return !!b && !b.closest('[inert]'); }"))
            if SHOTS:
                pg.screenshot(path=os.path.join(SHOTS, "chain-wide-light.png"))
            pg.click("#chain-body .ch-filter button >> nth=1")
            v = pg.evaluate(VIEW_JS)
            check("filter: formal records only", v["types"] and "note" not in v["types"] and set(v["types"]) <= {"stance", "answer", "committee", "vote"}, v["types"])
            pg.click("#chain-body .ch-filter button >> nth=2")
            v = pg.evaluate(VIEW_JS)
            check("filter: discussion only", v["types"] == ["note", "note", "note"], v["types"])
            pg.click("#chain-tab-committee")
            v = pg.evaluate(VIEW_JS)
            rows = {r[0]: r for r in v["rows"]}
            check("committee: columns, notes last", v["heads"] == ["Session", "Role", "Stance", "Reason", "Time", "When asked", "Counts (binding)", "Notes"], v["heads"])
            check("committee: a discussion-only session is not asked", rows.get("OPS", [None] * 3)[2] == "not asked (discussion only)"
                  and rows["OPS"][7] == "1", rows.get("OPS"))
            check("committee: stances from advice only", rows.get("API", [None] * 3)[2] == "recommends" and rows.get("QA", [None] * 3)[2] == "agrees", v["rows"])
            check("committee: asked time and kind", "to weigh in" in rows.get("QA", [""] * 6)[5], rows.get("QA"))
            check("committee: stats count formal stances only", v["stats"] == "Formal stances only: agree 1 · object 0 · no stance 0", v["stats"])
            pg.keyboard.press("Escape")
            v = pg.evaluate(VIEW_JS)
            check("Escape closes it", not v["open"])

            pg.click("#adv-d-6-demo button.trace-btn")
            pg.wait_for_timeout(300)
            v = pg.evaluate(VIEW_JS)
            check("Trace on a pending card's advice", v["open"] and v["id"] == "d-6-demo", v["id"])
            check("asker view: the hidden count, no note", v["hidden"] and v["hidden"].startswith("Discussion hidden (3)") and "note" not in v["types"], v["hidden"])
            check("asker view: no discussion filter", "Discussion only" not in v["body"])
            pg.click("#chain-close")
            pg.click("#cons-c-2-demo button.trace-btn")
            pg.wait_for_timeout(300)
            v = pg.evaluate(VIEW_JS)
            check("Trace on a consensus item", v["open"] and v["id"] == "c-2-demo" and v["types"].count("vote") == 2, v)
            pg.click("#chain-tab-committee")
            v = pg.evaluate(VIEW_JS)
            check("consensus committee: silent QA", any(r[0] == "QA" and r[2] == "no stance yet" for r in v["rows"]), v["rows"])
            check("wide: drawer on the right", 0 < v["width"] <= 721, v["width"])
            light_bg = v["bg"]

            v = go(pg, PAGE + "?demo=1&d=d-3-demo")
            check("?d= with no live card opens the chain", v["open"] and v["id"] == "d-3-demo" and not v["toasts"], v)
            check("?d= dropped from the address bar", v["search"] == "?demo=1", v["search"])
            v = go(pg, PAGE + "?demo=1&chain=c-1-demo")
            check("?chain= opens any root", v["open"] and v["id"] == "c-1-demo", v)
            check("?chain= dropped from the address bar", v["search"] == "?demo=1", v["search"])
            v = go(pg, PAGE + "?demo=1&chain=d-77-gone")
            check("?chain= unknown: a notice, no drawer", not v["open"] and any("No chain" in t for t in v["toasts"]), v)
            v = go(pg, PAGE + "?demo=1&chain=x%3Cy")
            check("?chain= malformed: ignored", not v["open"] and not v["toasts"] and "chain=" in v["search"], v)
            v = go(pg, PAGE + "?demo=1&d=d-5-demo")
            check("?d= with a live card still goes to the card", not v["open"], v)
            ctx.close()

            print("demo, dark:")
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme="dark")
            pg = new_page(ctx)
            v = go(pg, PAGE + "?demo=1&chain=d-3-demo")
            check("dark: drawer background differs", v["open"] and v["bg"] != light_bg, (v["bg"], light_bg))
            if SHOTS:
                pg.screenshot(path=os.path.join(SHOTS, "chain-wide-dark.png"))
            ctx.close()

            print("demo, phone width:")
            ctx = browser.new_context(viewport={"width": 390, "height": 800}, color_scheme="light")
            pg = new_page(ctx)
            v = go(pg, PAGE + "?demo=1&chain=d-3-demo")
            check("390px: full width", abs(v["width"] - 390) <= 1, v["width"])
            check("390px: no horizontal scroll", not v["overflow"] and not v["dlgOverflow"] and not v["rowOverflow"], v)
            if SHOTS:
                pg.screenshot(path=os.path.join(SHOTS, "chain-390.png"))
            pg.click("#chain-tab-committee")
            v = pg.evaluate(VIEW_JS)
            check("390px committee: cards, no horizontal scroll", not v["overflow"] and not v["dlgOverflow"] and not v["rowOverflow"], v)
            check("390px committee: one card per session, cells labelled", pg.evaluate(
                "() => getComputedStyle(document.querySelector('.ch-cmt tr')).display === 'block'"
                " && getComputedStyle(document.querySelectorAll('.ch-cmt td[data-label]')[2], '::before').content.includes('Stance')"))
            if SHOTS:
                pg.screenshot(path=os.path.join(SHOTS, "chain-390-committee.png"))
            ctx.close()

            print("繁體中文:")
            en = {k for k in dictionary() if re.search(r"[A-Za-z]", k)}
            zh = set(dictionary().values())
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            pg = new_page(ctx)
            pg.add_init_script("try { localStorage.setItem('switchboard.lang', 'zh-TW'); } catch (e) {}")
            for root, tab in (("d-3-demo", None), ("d-3-demo", "committee"), ("d-6-demo", None), ("c-2-demo", "committee"),
                              ("d-3-demo", "graph"), ("m-2-demo", "graph"), ("m-1-demo", "graph")):
                go(pg, PAGE + "?demo=1&chain=" + root)
                if tab:
                    pg.click("#chain-tab-" + tab)
                texts = pg.evaluate(TEXTS_JS)
                left = sorted({t for t in texts if t in en and t not in zh})
                check("zh-TW %s %s: no English UI string left" % (root, tab or "timeline"), not left, left)
            v = pg.evaluate(VIEW_JS)
            check("zh-TW: tabs", [t[0] for t in v["tabs"]] == ["時間軸", "委員會", "關係圖"], v["tabs"])
            pg.focus("#chain-graph .chg-node")
            check("zh-TW: the graph's node labels", re.search(r"[㐀-鿿]", pg.evaluate("() => document.activeElement.getAttribute('aria-label')")) is not None)
            go(pg, PAGE + "?demo=1")
            pg.evaluate(OPEN_LOG_JS)
            log_texts = pg.evaluate("() => { const r = document.getElementById('dec-history'), out = [];"
                                    " const w = document.createTreeWalker(r, NodeFilter.SHOW_TEXT);"
                                    " for (let n = w.nextNode(); n; n = w.nextNode()) { const t = n.textContent.trim(); if (t) out.push(t); }"
                                    " for (const el of r.querySelectorAll('[title], [aria-label], [placeholder]')) for (const a of ['title', 'aria-label', 'placeholder'])"
                                    " { const x = el.getAttribute(a); if (x && x.trim()) out.push(x.trim()); } return out; }")
            left = sorted({t for t in log_texts if t in en and t not in zh})
            check("zh-TW decision log: no English UI string left", not left and "搜尋與篩選決策紀錄" not in log_texts and "回到最近的決策" in log_texts, left or log_texts[:20])
            go(pg, PAGE + "?demo=1&chain=d-3-demo")
            v = pg.evaluate(VIEW_JS)
            check("zh-TW: data stays", "Quarantine the flaky upload test?" in v["body"] and "討論·提案" in v["body"], v["body"][:300])
            ctx.close()

            print("graph (demo):")
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme="light")
            pg = new_page(ctx)
            go(pg, PAGE + "?demo=1&chain=d-3-demo")
            entries = pg.evaluate("() => [...document.querySelectorAll('#chain-tl li.ch-ev')].map((e) => e.dataset.node)")
            pg.click("#chain-tab-graph")
            g = pg.evaluate(GRAPH_JS)
            check("graph: a third tab, selected", ["chain-tab-graph", "true"] in g["tabs"] and len(g["tabs"]) == 3, g["tabs"])
            check("graph: an inline SVG, not aria-hidden", g["svg"] and g["ariaHidden"] is None and g["role"] == "group", g)
            aria = pg.evaluate("() => { const s = document.querySelector('#chain-graph svg'); return [s.getAttribute('aria-roledescription'), s.getAttribute('aria-label')]; }")
            check("graph: a role description, and its label says the arrow keys move", aria[0] == "graph" and "arrow keys" in aria[1], aria)
            check("graph: one node per timeline entry, same order", [n["id"] for n in g["nodes"]] == entries, ([n["id"] for n in g["nodes"]], entries))
            check("graph: every node is a button with a label; one tab stop (the first), the rest -1",
                  all(n["role"] == "button" and len(n["label"]) > 5 for n in g["nodes"])
                  and [n["tab"] for n in g["nodes"]] == ["0"] + ["-1"] * (len(g["nodes"]) - 1), g["nodes"][:2])
            pg.focus("#chain-tab-graph")
            pg.keyboard.press("Tab")
            ids = [n["id"] for n in g["nodes"]]
            at = lambda: pg.evaluate("() => document.activeElement.dataset.node || document.activeElement.id")  # noqa: E731
            check("graph: Tab from the tabs reaches the first record", at() == ids[0], at())
            pg.keyboard.press("ArrowDown")
            pg.keyboard.press("ArrowRight")
            check("graph: ArrowDown / ArrowRight move to the next records", at() == ids[2], (at(), ids[:3]))
            pg.keyboard.press("ArrowUp")
            check("  ArrowUp back one; it keeps the tab stop alone",
                  at() == ids[1] and pg.evaluate("() => [...document.querySelectorAll('#chain-graph .chg-node[tabindex=\"0\"]')].map((g) => g.dataset.node)") == [ids[1]], at())
            pg.keyboard.press("End")
            check("  End: the last record", at() == ids[-1], at())
            pg.keyboard.press("Home")
            check("  Home: the first", at() == ids[0], at())
            pg.keyboard.press("End")
            pg.keyboard.press("Tab")
            check("  Tab leaves the graph in one step", not pg.evaluate("() => !!document.activeElement.closest('#chain-graph svg')"), at())
            check("graph: lanes are participants (asker first), then BOARD and follow-ups",
                  g["heads"][:3] == ["QA", "API", "OPS"] and g["heads"][-2:] == ["BOARD", "Follow-ups"], g["heads"])
            ans = [n for n in g["nodes"] if n["id"].startswith("a:")]
            check("graph d-3: the answer is \"you\" in its lane and its label", "you" in g["heads"] and ans and ans[0]["label"].split(" · ")[1] == "you", (g["heads"], ans))
            graph_html = pg.evaluate("() => document.getElementById('chain-body').outerHTML")
            pg.click("#chain-tab-timeline")
            tl_html, tl_body = pg.evaluate("() => document.getElementById('chain-body').outerHTML"), pg.evaluate(VIEW_JS)["body"]
            check("d-3: no raw user id anywhere in the drawer (graph and timeline)", "u_demo_" not in graph_html + tl_html and "you" in tl_body, tl_body[:300])
            pg.click("#chain-tab-graph")
            notes = [n for n in g["nodes"] if n["id"].startswith("n-")]
            formal = [n for n in g["nodes"] if "formal" in n["cls"].split()]
            check("graph: notes are dashed and informal, formal records solid",
                  len(notes) == 3 and all("informal" in n["cls"] and n["dash"] not in (None, "none") for n in notes)
                  and formal and all(n["dash"] == "none" for n in formal), (notes, formal))
            ne = [e for e in g["edges"] if e["for"].startswith("n-")]
            fe = [e for e in g["edges"] if e["for"].startswith("st:")]
            check("graph: a note's arrow is dashed and lighter, a stance's solid",
                  ne and all("informal" in e["cls"] and e["dash"] != "none" for e in ne) and fe and all(e["dash"] == "none" for e in fe)
                  and ne[0]["stroke"] != fe[0]["stroke"], (ne, fe))
            check("graph: element budget (under 8 per record + 6 per lane + 40)",
                  g["count"] <= 8 * len(g["nodes"]) + 6 * len(g["heads"]) + 40, (g["count"], len(g["nodes"]), len(g["heads"])))
            light_fill = g["formalFill"]
            if SHOTS:
                pg.screenshot(path=os.path.join(SHOTS, "chain-graph-wide-light.png"))
            pg.focus('#chain-graph .chg-node[data-node="n-2-demo"]')
            g = pg.evaluate(GRAPH_JS)
            check("graph: focus shows the record under the graph", "OPS" in g["cap"] and "times out under load" in g["cap"], g["cap"])
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(150)
            v = pg.evaluate(VIEW_JS)
            inview = pg.evaluate("() => { const r = document.querySelector('#chain-tl li.ch-hl').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }")
            check("graph: Enter goes to the timeline, highlights and focuses that entry",
                  v["tabs"][0][1] == "true" and v["types"], v["tabs"])
            check("graph: the entry is highlighted, focused and in view", v["hl"] == ["n-2-demo"] and v["active"] == "n-2-demo" and inview, (v["hl"], v["active"], inview))
            pg.click("#chain-tab-graph")
            pg.focus('#chain-graph .chg-node[data-node^="st:"]')
            sid = pg.evaluate("() => document.activeElement.dataset.node")
            pg.keyboard.press(" ")
            pg.wait_for_timeout(150)
            v = pg.evaluate(VIEW_JS)
            check("graph: Space does the same", v["hl"] == [sid] and v["active"] == sid, (sid, v["hl"], v["active"]))
            pg.click("#chain-body .ch-filter button >> nth=1")
            pg.click("#chain-tab-graph")
            pg.focus('#chain-graph .chg-node[data-node^="st:"]')
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(150)
            check("graph: a formal record keeps the formal-only filter", pg.evaluate(
                "() => document.querySelector('#chain-body .ch-filter button:nth-child(2)').getAttribute('aria-pressed')") == "true"
                  and "note" not in pg.evaluate(VIEW_JS)["types"])
            pg.click("#chain-tab-graph")
            pg.click('#chain-graph .chg-node[data-node="n-1-demo"]')
            pg.wait_for_timeout(150)
            v = pg.evaluate(VIEW_JS)
            check("graph: a click on a note shows it even when the timeline was filtered to formal records", v["hl"] == ["n-1-demo"] and "note" in v["types"], v["hl"])
            pg.focus("#chain-tab-timeline")
            pg.keyboard.press("ArrowLeft")
            check("tabs: arrow keys cycle through all three", pg.evaluate("() => document.activeElement.id") == "chain-tab-graph")

            v = go(pg, PAGE + "?demo=1&chain=m-1-demo")
            pg.click("#chain-tab-graph")
            g = pg.evaluate(GRAPH_JS)
            lane = {n["id"]: n["lane"] for n in g["nodes"]}
            check("graph: two approvers masked alike keep two lanes", "approver 1" in g["heads"] and "approver 2" in g["heads"]
                  and lane["rp:m-1-demo:a1"] != lane["rp:m-1-demo:a2"] and lane["rp:m-1-demo:a1"] == lane["rp:m-1-demo:a3"], (g["heads"], lane))
            check("graph: a lane's DOM handle is its position, never an id or a label", all(re.fullmatch(r"lane-[0-9]+", x) for x in lane.values()), lane)
            check("graph: the author of the message shows as an editor, never the raw id", g["heads"][0] == "an editor", g["heads"])

            go(pg, PAGE + "?demo=1&chain=m-2-demo")
            pg.click("#chain-tab-graph")
            g = pg.evaluate(GRAPH_JS)
            xs = {n["id"]: n["x"] for n in g["nodes"]}
            others_x = g["headX"][g["heads"].index("Others (2)")] if "Others (2)" in g["heads"] else None
            check("graph: at most 7 columns, the rest in Others", len(g["heads"]) == 7 and g["heads"][-1] == "Others (2)", g["heads"])
            check("graph: DATA and CP are drawn in Others", others_x is not None and xs["rp:m-2-demo:5"] == others_x == xs["rp:m-2-demo:6"], (xs, others_x))
            check("graph: a node in Others still names its author", "CP" in [n for n in g["nodes"] if n["id"] == "rp:m-2-demo:6"][0]["label"])
            check("graph m-2: the viewer is \"you\" in the header and the label", g["heads"][0] == "you"
                  and [n for n in g["nodes"] if n["id"].startswith("msg:")][0]["label"].split(" · ")[1] == "you", (g["heads"], g["nodes"][0]))
            check("graph m-2: no raw user id anywhere in the drawer", "u_demo_" not in pg.evaluate("() => document.getElementById('chain-body').outerHTML"))
            check("graph: a lane header carries its full label as a title", pg.evaluate(
                "() => [...document.querySelectorAll('#chain-graph .chg-lh')].every((t) => t.querySelector('title') && t.querySelector('title').textContent.length)"))
            check("graph: Others is explained under the graph", "DATA, CP" in pg.inner_text("#chain-graph"), pg.inner_text("#chain-graph")[-200:])

            go(pg, PAGE + "?demo=1&chain=d-6-demo")
            pg.click("#chain-tab-graph")
            g = pg.evaluate(GRAPH_JS)
            check("graph, asker view: no note node or edge", g["nodes"] and not [n for n in g["nodes"] if "informal" in n["cls"]]
                  and not [e for e in g["edges"] if "informal" in e["cls"]], g["nodes"])
            check("graph, asker view: the hidden-note count stays", (pg.evaluate(VIEW_JS)["hidden"] or "").startswith("Discussion hidden (3)"))
            ctx.close()

            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme="dark")
            pg = new_page(ctx)
            go(pg, PAGE + "?demo=1&chain=d-3-demo")
            pg.click("#chain-tab-graph")
            g = pg.evaluate(GRAPH_JS)
            check("graph dark: colors from the dark tokens", g["formalFill"] != light_fill and g["wrapBg"] not in ("rgb(251, 252, 253)", None), (g["formalFill"], light_fill, g["wrapBg"]))
            if SHOTS:
                pg.screenshot(path=os.path.join(SHOTS, "chain-graph-wide-dark.png"))
            ctx.close()

            ctx = browser.new_context(viewport={"width": 390, "height": 800}, color_scheme="light")
            pg = new_page(ctx)
            for root in ("d-3-demo", "m-2-demo"):
                go(pg, PAGE + "?demo=1&chain=" + root)
                pg.click("#chain-tab-graph")
                g = pg.evaluate(GRAPH_JS)
                check("graph 390px %s: no horizontal page scroll; the graph scrolls in its own box" % root,
                      not g["overflow"] and not g["dlgOverflow"] and g["wrapScroll"], g)
                if SHOTS:
                    pg.screenshot(path=os.path.join(SHOTS, "chain-graph-390-%s.png" % root))
            ctx.close()

            print("decision log (demo):")
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            pg = new_page(ctx)
            go(pg, PAGE + "?demo=1")
            pg.evaluate("() => { const d = document.getElementById('dec-history'); d.hidden = false; d.open = true; }")
            recent = pg.evaluate(LOG_JS)
            check("log: closed by default, Recent decisions as before", not recent["open"] and not recent["bar"] and recent["sum"].startswith("Recent decisions"), recent)
            pg.evaluate(OPEN_LOG_JS)
            pg.wait_for_timeout(150)
            lg = pg.evaluate(LOG_JS)
            check("log: open shows the filter bar", lg["open"] and lg["bar"] and lg["sum"].startswith("Decision log"), lg)
            check("log: no permission prompt by default", lg["ids"] and not {"d-1-demo", "d-4-demo", "d-8-demo"} & set(lg["ids"]), lg["ids"])
            check("log: pending asks and consensus items too", {"d-2-demo", "d-3-demo", "c-2-demo"} <= set(lg["ids"]), lg["ids"])
            check("log: a Trace button on every row", lg["traces"] == len(lg["ids"]), lg)
            check("log: no Load more without board-serve", not lg["more"])
            check("log: statuses include replied and back to the owner", {"replied", "owner_back"} <= set(pg.evaluate(
                "() => [...document.querySelectorAll('#dlog-bar select[data-f=status] option')].map((o) => o.value)")))
            pg.select_option("#dlog-bar select[data-f=kind]", "all")
            lg = pg.evaluate(LOG_JS)
            check("log: kind Everything brings permission prompts back", {"d-1-demo", "d-8-demo"} <= set(lg["ids"]), lg["ids"])
            pg.select_option("#dlog-bar select[data-f=kind]", "permission")
            check("log: kind Permission prompts", set(pg.evaluate(LOG_JS)["ids"]) == {"d-1-demo", "d-4-demo", "d-8-demo"}, pg.evaluate(LOG_JS)["ids"])
            pg.select_option("#dlog-bar select[data-f=kind]", "")
            pg.check("#dlog-bar input[data-f=red]")
            check("log: red lines only", pg.evaluate(LOG_JS)["ids"] == ["d-6-demo"], pg.evaluate(LOG_JS)["ids"])
            pg.uncheck("#dlog-bar input[data-f=red]")
            pg.select_option("#dlog-bar select[data-f=session]", "QA")
            ids = pg.evaluate(LOG_JS)["ids"]
            check("log: session QA (asker or participant)", {"d-3-demo", "c-2-demo"} <= set(ids) and "d-2-demo" not in ids, ids)
            pg.select_option("#dlog-bar select[data-f=session]", "")
            pg.select_option("#dlog-bar select[data-f=status]", "relayed")
            check("log: status relayed", pg.evaluate(LOG_JS)["ids"] == ["d-3-demo"], pg.evaluate(LOG_JS)["ids"])
            pg.select_option("#dlog-bar select[data-f=status]", "")
            pg.select_option("#dlog-bar select[data-f=kind]", "consensus")
            check("log: kind consensus", set(pg.evaluate(LOG_JS)["ids"]) == {"c-1-demo", "c-2-demo"}, pg.evaluate(LOG_JS)["ids"])
            pg.select_option("#dlog-bar select[data-f=kind]", "")
            pg.fill("#dlog-bar input[data-f=since]", "2001-01-01")
            pg.fill("#dlog-bar input[data-f=until]", "2001-01-02")
            check("log: since / until", pg.evaluate(LOG_JS)["ids"] == [] and "No decisions match" in pg.evaluate(LOG_JS)["status"], pg.evaluate(LOG_JS))
            pg.fill("#dlog-bar input[data-f=since]", "")
            pg.fill("#dlog-bar input[data-f=until]", "")
            pg.fill("#dlog-bar input[data-f=q]", "flaky")
            pg.wait_for_timeout(100)
            check("log: keyword", pg.evaluate(LOG_JS)["ids"] == ["d-3-demo"], pg.evaluate(LOG_JS)["ids"])
            if SHOTS:
                pg.fill("#dlog-bar input[data-f=q]", "")
                pg.select_option("#dlog-bar select[data-f=kind]", "all")
                pg.locator("#dec-history").screenshot(path=os.path.join(SHOTS, "decision-log-wide.png"))
                pg.select_option("#dlog-bar select[data-f=kind]", "")
                pg.fill("#dlog-bar input[data-f=q]", "flaky")
            pg.click("#dec-history-list li .trace-btn")
            pg.wait_for_timeout(300)
            v = pg.evaluate(VIEW_JS)
            check("log: Trace opens the chain", v["open"] and v["id"] == "d-3-demo", v["id"])
            pg.click("#chain-close")
            pg.reload()
            pg.wait_for_timeout(700)
            pg.evaluate("() => { const d = document.getElementById('dec-history'); d.hidden = false; d.open = true; }")
            lg = pg.evaluate(LOG_JS)
            check("log: open and its filters kept across a reload", lg["open"] and lg["kw"] == "flaky" and lg["ids"] == ["d-3-demo"], lg)
            pg.click("#dlog-bar [data-f=reset]")
            lg = pg.evaluate(LOG_JS)
            check("log: Clear filters", lg["kw"] == "" and len(lg["ids"]) > 5, lg)
            pg.click("#dlog-toggle")
            lg = pg.evaluate(LOG_JS)
            check("log: back to recent decisions", not lg["open"] and not lg["bar"] and lg["sum"].startswith("Recent decisions")
                  and pg.evaluate("() => JSON.parse(localStorage.getItem('switchboard.decisionLog')).open") is False, lg)
            ctx.close()

            ctx = browser.new_context(viewport={"width": 390, "height": 800})
            pg = new_page(ctx)
            pg.add_init_script("Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('blocked', 'SecurityError'); } });")
            go(pg, PAGE + "?demo=1")
            pg.evaluate(OPEN_LOG_JS)
            pg.select_option("#dlog-bar select[data-f=kind]", "all")
            lg = pg.evaluate(LOG_JS)
            check("log: works with storage blocked", lg["open"] and {"d-1-demo"} <= set(lg["ids"]), lg)
            check("log 390px: no horizontal scroll", not lg["overflow"] and not lg["rowOverflow"], lg)
            if SHOTS:
                pg.locator("#dec-history").screenshot(path=os.path.join(SHOTS, "decision-log-390.png"))
            ctx.close()

            print("claude.ai Artifact (partial chain):")
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            pg = new_page(ctx)
            pg.add_init_script(CLAUDE_STUB)
            v = go(pg, PAGE + "?chain=d-1700000000-art1", 1500)
            check("artifact: ?chain= opens a partial chain", v["open"] and "Ship the artifact build?" in v["body"], v)
            check("artifact: marked as possibly incomplete", "may be incomplete" in v["body"], v["body"][:400])
            check("artifact: no hidden-note count (it cannot know)", v["hidden"] is None, v["hidden"])
            v = go(pg, PAGE + "?d=d-1700000000-gone", 1500)
            check("artifact: ?d= with no chain either: the old notice", not v["open"] and any("already answered" in t for t in v["toasts"]), v)
            ctx.close()

            print("local board-serve: an approver")
            srv, base = serve(os.path.join(tmp, "a"), "[local]", pages=30)
            srvs.append(srv)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            pg = new_page(ctx)
            v = go(pg, base + "/?d=d-1700000000-done1", 1800)
            check("local ?d= answered: its chain opens", v["open"] and v["id"] == "d-1700000000-done1" and not v["toasts"], v)
            check("approver: notes", v["types"].count("note") == 2 and v["hidden"] is None, v["types"])
            check("approver: the ticket title", "Quokka Rollout" in v["body"])
            pg.click("#chain-tab-committee")
            v = pg.evaluate(VIEW_JS)
            check("approver: the discussion-only session has a row", any(r[0] == "OPS" and r[2] == "not asked (discussion only)" for r in v["rows"]), v["rows"])
            pg.click("#chain-tab-graph")
            g = pg.evaluate(GRAPH_JS)
            check("approver graph: the note-only session has a lane, notes dashed", "OPS" in g["heads"]
                  and len([n for n in g["nodes"] if "informal" in n["cls"]]) == 2 and [e for e in g["edges"] if "informal" in e["cls"]], (g["heads"], g["nodes"]))
            v = go(pg, base + "/?chain=d-1700000400-lc1", 1800)
            chips = pg.evaluate("() => [...document.querySelectorAll('#chain-body .ch-q .code-chip, #chain-tl .code-chip')].map((e) => e.textContent)")
            check("ended sessions (web, 0) keep their codes in the timeline", chips[:1] == ["web"] and {"web", "0"} <= set(chips) and "someone" not in v["body"], (chips, v["body"][:300]))
            pg.click("#chain-tab-committee")
            v = pg.evaluate(VIEW_JS)
            check("  and in the committee table", {r[0] for r in v["rows"]} == {"web", "0"}, v["rows"])
            pg.click("#chain-tab-graph")
            g = pg.evaluate(GRAPH_JS)
            check("  and as graph lanes and labels", g["heads"][:2] == ["web", "0"]
                  and any(n["label"].split(" · ")[1] == "0" for n in g["nodes"] if n["id"].startswith("st:")), (g["heads"], [n["label"] for n in g["nodes"]]))
            v = go(pg, base + "/?chain=m-1700000500-lcm", 1800)
            tl = pg.evaluate("""() => { const li = document.querySelector('#chain-tl li[data-type="reply"]');
              if (!li) return null;
              const t = li.querySelector('.txt'), b = li.querySelector('.ch-more');
              return { who: li.querySelector('.code-chip').textContent, text: t.textContent, title: t.title, more: !!b }; }""")
            check("an ended lower-case session's reply in a thread keeps its code", tl and tl["who"] == "web" and "someone" not in v["body"], (tl, v["body"][:300]))
            check("  a reply over 400 characters: cut with an ellipsis, the whole text in its title and a Show more",
                  tl and tl["text"].endswith("…") and "TAILEND" not in tl["text"] and tl["title"].endswith("TAILEND") and tl["more"], tl)
            pg.click('#chain-tl li[data-type="reply"] .ch-more')
            full = pg.evaluate("""() => document.querySelector('#chain-tl li[data-type="reply"] .txt').textContent""")
            check("  Show more shows all of it", full.endswith("TAILEND") and "…" not in full, full[-40:])
            # in the page, no reload: the owner's call shows the same thread; open it there, go up to
            # the ask it follows and back down: the reply is cut again ("Show more" belongs to a chain)
            go(pg, base + "/?chain=d-1700000600-oc1", 1800)
            rp = '#chain-tl li[data-type="reply"]'
            pg.click(rp + " .ch-more")
            opened = pg.evaluate("(s) => document.querySelector(s + ' .txt').textContent", rp)
            pg.click('#chain-tl .ch-go:text("d-1700000400-lc1")')
            pg.wait_for_function("() => document.getElementById('chain-id').textContent === 'd-1700000400-lc1' && !!document.querySelector('#chain-tl .ch-go')", timeout=8000)
            pg.click('#chain-tl .ch-go:text("d-1700000600-oc1")')
            pg.wait_for_function("(s) => document.getElementById('chain-id').textContent === 'd-1700000600-oc1' && !!document.querySelector(s + ' .txt')", arg=rp, timeout=8000)
            again = pg.evaluate("(s) => document.querySelector(s + ' .txt').textContent", rp)
            check("  another chain opened in between (in the page): back to the cut text",
                  opened.endswith("TAILEND") and again.endswith("…"), (opened[-20:], again[-20:]))
            v = go(pg, base + "/?d=d-1700000000-done1", 1800)
            pg.click("#chain-close")
            pg.evaluate("() => { const d = document.getElementById('dec-history'); d.hidden = false; d.open = true; }")
            pg.click("#dec-history-list button.trace-btn >> nth=0")
            pg.wait_for_timeout(800)
            v = pg.evaluate(VIEW_JS)
            check("local Trace button fetches the chain", v["open"] and v["id"] == "d-1700000000-done1" and "note" in v["types"], v["id"])
            v = go(pg, base + "/?d=d-1700000000-nope", 1800)
            check("local ?d= unknown: the notice", not v["open"] and any("already answered" in t for t in v["toasts"]), v)
            ctx.close()

            print("local board-serve: the decision log")
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, timezone_id="America/New_York", locale="en-US")
            pg = new_page(ctx)
            pg.add_init_script("try { if (!sessionStorage.getItem('t')) { sessionStorage.setItem('t', '1');"
                               " localStorage.setItem('switchboard.decisionLog', JSON.stringify({ open: true, f: { since: '0099-01-01', session: 'A/B' } })); } } catch (e) {}")
            go(pg, base + "/", 1500)
            lg = pg.evaluate(LOG_JS)
            check("live log, restored open but not fetched: no count, no \"no match\"", lg["sum"] == "Decision log"
                  and "No decisions" not in (lg["status"] or "") and "Loading" in (lg["status"] or ""), lg)
            pg.evaluate("() => { document.getElementById('dec-history').open = true; }")
            pg.wait_for_timeout(800)
            got = pg.evaluate("() => [document.querySelector('#dlog-bar input[data-f=since]').value, document.querySelector('#dlog-bar select[data-f=session]').value]")
            check("live log: a stored day before 1970 and a session with \"/\" are not restored", got == ["", ""], got)
            asked = []
            pg.on("request", lambda r: asked.append(r.url) if "/api/chains?" in r.url else None)
            # typed key by key, as a person does: the year passes through 0002, 0020, 0202 on the way
            for k in ("since", "until"):
                pg.focus("#dlog-bar input[data-f=%s]" % k)
                pg.keyboard.type("03082026", delay=40)
            pg.wait_for_timeout(800)
            got = pg.evaluate("() => [...document.querySelectorAll('#dlog-bar input[type=date]')].map((e) => e.value)")
            check("live log: a day typed digit by digit sticks (never cleared on the way)", got == ["2026-03-08", "2026-03-08"], got)
            qs = dict(x.split("=", 1) for x in asked[-1].split("?", 1)[1].split("&")) if asked else {}
            check("live log: a 23-hour DST day is from its first to its last millisecond", "since" in qs and "until" in qs
                  and int(qs["until"]) - int(qs["since"]) == 23 * 3600000 - 1, qs)
            check("live log: no request ever carried a pre-1970 day", not any(re.search(r"(since|until)=-", u) for u in asked), [u for u in asked if "-" in u.split("?")[1]][:2])
            pg.focus("#dlog-bar input[data-f=since]")
            pg.keyboard.press("Tab")
            pg.keyboard.press("Tab")
            pg.keyboard.type("1999", delay=40)
            pg.wait_for_timeout(800)
            check("live log: editing just the year", pg.evaluate("() => document.querySelector('#dlog-bar input[data-f=since]').value") == "1999-03-08"
                  and "since=920" in asked[-1], asked[-1:])
            pg.fill("#dlog-bar input[data-f=since]", "0099-12-31")
            pg.wait_for_timeout(800)
            check("live log: a day before 1970 is dropped, never sent or kept", "since=" not in asked[-1]
                  and pg.evaluate("() => JSON.parse(localStorage.getItem('switchboard.decisionLog')).f.since") == "", asked[-1:])
            pg.focus("#dlog-bar input[data-f=q]")
            check("  and cleared from the field when it is left", pg.evaluate("() => document.querySelector('#dlog-bar input[data-f=since]').value") == "")
            ctx.close()

            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            pg = new_page(ctx)
            asked = []
            pg.on("request", lambda r: asked.append(r.url) if "/api/chains?" in r.url else None)
            go(pg, base + "/", 1500)
            pg.evaluate(OPEN_LOG_JS)
            pg.wait_for_timeout(800)
            lg = pg.evaluate(LOG_JS)
            check("live log: the first page from /api/chains (25), Load more", len(lg["ids"]) == 25 and lg["more"], lg)
            check("live log: asks permissions=0 by default, no permission row", asked and "permissions=0" in asked[-1] and "limit=25" in asked[-1]
                  and "d-1700000300-perm1" not in lg["ids"], asked[-1:])
            first = lg["ids"]
            pg.click("#dlog-more")
            pg.wait_for_timeout(800)
            lg = pg.evaluate(LOG_JS)
            # 33 records: the fixtures' decisions (the owner's call d-1700000600-oc1 included) and consensus
            check("live log: Load more follows the next cursor", "before=" in asked[-1] and len(lg["ids"]) == 33 and lg["ids"][:25] == first
                  and len(set(lg["ids"])) == 33 and not lg["more"], (asked[-1:], len(lg["ids"])))
            check("live log: focus stays in the list after the last page", pg.evaluate("() => !!document.activeElement.closest('#dec-history-list')"))
            pg.select_option("#dlog-bar select[data-f=kind]", "all")
            pg.wait_for_timeout(800)
            check("live log: Everything lists the permission prompt", "d-1700000300-perm1" in pg.evaluate(LOG_JS)["ids"] and "permissions" not in asked[-1], asked[-1:])
            pg.fill("#dlog-bar input[data-f=q]", "paged ask 07")
            pg.wait_for_timeout(1200)
            lg = pg.evaluate(LOG_JS)
            check("live log: the keyword goes to board-serve", lg["ids"] == ["d-1700000107-pg07"] and "q=paged+ask+07" in asked[-1], (lg["ids"], asked[-1:]))
            pg.reload()
            pg.wait_for_timeout(1500)
            n_before = len(asked)
            pg.evaluate("() => { const d = document.getElementById('dec-history'); d.hidden = false; d.open = true; }")
            pg.wait_for_timeout(800)
            lg = pg.evaluate(LOG_JS)
            check("live log: the filters survive a reload and are fetched again", lg["open"] and lg["kw"] == "paged ask 07" and lg["kind"] == "all"
                  and lg["ids"] == ["d-1700000107-pg07"] and len(asked) > n_before, lg)
            pg.click("#dec-history-list li .trace-btn")
            pg.wait_for_timeout(800)
            v = pg.evaluate(VIEW_JS)
            check("live log: Trace opens the chain", v["open"] and v["id"] == "d-1700000107-pg07", v["id"])
            ctx.close()

            print("local board-serve: a viewer")
            srv2, base2 = serve(os.path.join(tmp, "v"), "[owner@example.com]")
            srvs.append(srv2)
            ctx = browser.new_context(viewport={"width": 390, "height": 800})
            pg = new_page(ctx)
            v = go(pg, base2 + "/?chain=d-1700000000-done1", 1800)
            check("viewer: the chain opens", v["open"], v)
            check("viewer: hidden notes as a count", v["hidden"] and v["hidden"].startswith("Discussion hidden (2)") and "note" not in v["types"], v["hidden"])
            check("viewer: no ticket title", "Quokka" not in v["body"] and "DEMO-9" in v["body"], v["body"][:400])
            pg.click("#chain-tab-graph")
            g = pg.evaluate(GRAPH_JS)
            check("viewer graph: no note node, edge or note-only lane", g["nodes"] and "OPS" not in g["heads"]
                  and not [n for n in g["nodes"] if "informal" in n["cls"]] and not [e for e in g["edges"] if "informal" in e["cls"]], (g["heads"], g["nodes"]))
            check("viewer graph: no ticket title in any label", not any("Quokka" in n["label"] for n in g["nodes"]))
            check("viewer graph 390px: no horizontal page scroll", not g["overflow"] and not g["dlgOverflow"], g)
            pg.click("#chain-tab-timeline")
            pg.click("#chain-tab-committee")
            v = pg.evaluate(VIEW_JS)
            check("viewer: no note-only row, no notes column", "Notes" not in v["heads"] and all(r[0] != "OPS" for r in v["rows"]), v)
            check("viewer 390px: no horizontal scroll", not v["overflow"] and not v["dlgOverflow"], v)
            ctx.close()

            check("no page errors", not errors, errors)
            browser.close()
    finally:
        for s in srvs:
            s.terminate()
            s.wait(10)
        shutil.rmtree(tmp, ignore_errors=True)
    print("\npassed: %d  failed: %d" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
