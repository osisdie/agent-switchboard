#!/usr/bin/env python3
"""tests/test_page_chain.py — optional headless check of the decision chain drawer in
artifact/board.html (docs/contract.md "Decision chains"):

  - demo: the Trace button in Recent decisions, on a pending card's committee advice and on a
    consensus item opens the drawer; ?d= with no live card and ?chain= open it too; it is
    non-modal; formal records and discussion notes look different; the filters; the committee
    table (a session that only left notes is "not asked", notes in their own column, the stats
    count formal stances only); the asker view shows the hidden-note count and no note;
    繁體中文 is complete; no horizontal scroll at 390 px; dark mode;
  - a real bin/board-serve: an approver reads the notes, a viewer gets the count only and no
    ticket title; ?d= for an answered decision opens its chain, an unknown one shows the notice;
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
    overflow: document.scrollingElement.scrollWidth > innerWidth + 1,
    dlgOverflow: !!d && d.open && d.scrollWidth > d.clientWidth + 1,
    rowOverflow: all('#chain-body .ch-ev, #chain-body tr').some((r) => r.scrollWidth > r.clientWidth + 1),
    width: d && d.open ? d.getBoundingClientRect().width : 0,
    bg: d ? getComputedStyle(d).backgroundColor : null,
    focus: document.activeElement ? document.activeElement.id : null,
  };
}"""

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


def fixtures(home):
    now = int(time.time() * 1000)
    m = 60000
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


def serve(tmp, approvers):
    home, cfg, sess = (os.path.join(tmp, x) for x in ("home", "config", "sessions"))
    for d in (home, cfg, sess):
        os.makedirs(d)
    port = free_port()
    with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write("approvers: %s\nserve:\n  enabled: true\n  port: %d\nsessions:\n  - code: API\n    cwd: /w/api\n"
                 "  - code: WEB\n    cwd: /w/web\n  - code: OPS\n    cwd: /w/ops\n" % (approvers, port))
    fixtures(home)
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
            for root, tab in (("d-3-demo", None), ("d-3-demo", "committee"), ("d-6-demo", None), ("c-2-demo", "committee")):
                go(pg, PAGE + "?demo=1&chain=" + root)
                if tab:
                    pg.click("#chain-tab-" + tab)
                texts = pg.evaluate(TEXTS_JS)
                left = sorted({t for t in texts if t in en and t not in zh})
                check("zh-TW %s %s: no English UI string left" % (root, tab or "timeline"), not left, left)
            v = pg.evaluate(VIEW_JS)
            check("zh-TW: tabs", [t[0] for t in v["tabs"]] == ["時間軸", "委員會"], v["tabs"])
            go(pg, PAGE + "?demo=1&chain=d-3-demo")
            v = pg.evaluate(VIEW_JS)
            check("zh-TW: data stays", "Quarantine the flaky upload test?" in v["body"] and "討論·提案" in v["body"], v["body"][:300])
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
            srv, base = serve(os.path.join(tmp, "a"), "[local]")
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
            pg.click("#chain-close")
            pg.evaluate("() => { const d = document.getElementById('dec-history'); d.hidden = false; d.open = true; }")
            pg.click("#dec-history-list button.trace-btn >> nth=0")
            pg.wait_for_timeout(800)
            v = pg.evaluate(VIEW_JS)
            check("local Trace button fetches the chain", v["open"] and v["id"] == "d-1700000000-done1" and "note" in v["types"], v["id"])
            v = go(pg, base + "/?d=d-1700000000-nope", 1800)
            check("local ?d= unknown: the notice", not v["open"] and any("already answered" in t for t in v["toasts"]), v)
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
