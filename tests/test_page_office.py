#!/usr/bin/env python3
"""tests/test_page_office.py — optional headless check of the Office section in artifact/board.html:
one original geometric chibi per session at a fixed desk (fleet order), the waiting bench for
sessions that need you, the break room for usage limits and long idle, an empty desk for an offline
session, icon-and-phrase bubbles (never a tool summary), the filter chips and the code search
(dimmed, never moved), a click opening the office drawer (its ?d= / ?c= / ?m= / ?chain= links,
"Open session card" → the panelId card, never the prompt, what the session says only for an
approver, no summary of a tool outside the allowlist), Escape returning the focus to the same
code's character even after reconcile() or a live update replaced it, the roving-tabindex grid
(one tab stop, arrow keys, Enter / Space), the 📜 link to Decisions, the 30 s clock, zh-TW, the
phone floor list and the full-screen drawer at 390 px with no horizontal scroll, reduced motion,
dark-mode contrast, the element budget and the Artifact mirror (no card, no recent tools). A real
bin/board-serve on a temporary BOARD_HOME covers the approver / non-approver views and a live
(SSE) update.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0, so it never blocks anyone. CI does not run it.

  python3 tests/test_page_office.py [-v]

PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell when the one
playwright expects is not installed. Uses the demo, a stubbed Artifact db and a temporary
bin/board-serve; never touches ~/.agent-switchboard.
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

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("skipped: python playwright is not installed")
    sys.exit(0)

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
            print("       " + str(detail)[:600])


def djb2(code):
    """board.html djb2(): over the code points, unsigned 32-bit."""
    x = 5381
    for ch in code:
        x = ((x * 33) ^ ord(ch)) & 0xFFFFFFFF
    return x


def panel_id(code):
    """board.html panelId(): readable part + the djb2 hash in base 36."""
    digits, n = "", djb2(code)
    while True:
        n, r = divmod(n, 36)
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + digits
        if n == 0:
            break
    return "sd-" + re.sub(r"[^A-Za-z0-9_-]", "_", code)[:40] + "-" + digits


def dictionary():
    src = open(PAGE_FILE, encoding="utf-8").read()
    body = src[src.index("function ZH_TW() {"):]
    body = body[body.index("return {") + len("return "):body.index("\n    };") + 6]
    return json.loads(re.sub(r",\s*}$", "}", body.strip()))


def template_re(s):
    parts = re.split(r"\{\w+\}", s.strip())
    return re.compile("^" + ".+?".join(re.escape(p) for p in parts) + "$", re.S)


DEMO_CODES = ["API", "WEB", "CP", "DOCS", "OPS", "QA", "DATA", "MOBILE"]

# Every session: where its desk is, whether a chibi sits there, where its character is, the bubble.
OFFICE_JS = """() => {
  const q = (s, r = document) => [...r.querySelectorAll(s)];
  const desks = q('#of-desks > .of-desk').map((d) => ({ code: d.dataset.code, offline: d.classList.contains('of-offline'), dim: d.classList.contains('of-dim'),
    chibi: !!d.querySelector('.of-chibi'), chair: !!d.querySelector('.of-empty'), marks: d.querySelector('.of-desk-top').textContent }));
  const chars = {};
  for (const b of q('#office .of-chr[data-code]')) {
    if (!b.querySelector('.of-chibi')) continue;
    chars[b.dataset.code] = { place: b.dataset.place, area: b.closest('#of-bench') ? 'bench' : b.closest('#of-rest') ? 'rest' : b.closest('#of-desks') ? 'desk' : b.closest('#of-floor') ? 'floor' : '',
      bubble: (b.querySelector('.of-bubble, .of-ln2') || {}).textContent || '', label: b.getAttribute('aria-label'), dim: b.classList.contains('of-dim') || !!b.closest('.of-dim'),
      anim: b.className };
  }
  return { desks, chars, folded: document.getElementById('office').classList.contains('sec-folded'),
    count: document.querySelectorAll('#office *').length, text: document.getElementById('office').innerText,
    dec: document.getElementById('of-dec').textContent, navDec: document.getElementById('nav-dec').textContent,
    badge: document.getElementById('nav-office').textContent, hot: document.getElementById('nav-office').classList.contains('hot'),
    bell: document.getElementById('of-bell').textContent, chips: q('#of-filters .of-chip').map((c) => [c.dataset.ofFilter, c.getAttribute('aria-pressed'), c.textContent]) };
}"""

# Visible text and UI attributes inside #office (data marked translate="no", a tool name, is left out).
TEXTS_JS = """() => {
  const out = [], root = document.getElementById('office');
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = w.nextNode(); n; n = w.nextNode()) { const t = n.textContent.trim(); if (t && !n.parentElement.closest('[translate="no"]')) out.push(t); }
  for (const el of root.querySelectorAll('[title], [placeholder], [aria-label]'))
    for (const a of ['title', 'placeholder', 'aria-label']) { const v = el.getAttribute(a); if (v && v.trim()) out.push(v.trim()); }
  return out;
}"""

# The open drawer: its heading, sections, links, text and size.
DRAWER_JS = """() => { const d = document.getElementById('of-drawer'), r = d.getBoundingClientRect();
  return { open: d.open, code: document.getElementById('of-dr-title').textContent, text: d.innerText,
    secs: [...d.querySelectorAll('.of-dr-sec')].map((x) => x.dataset.sec),
    links: [...d.querySelectorAll('a')].map((a) => a.getAttribute('href')),
    done: [...d.querySelectorAll('[data-sec="done"] li')].map((li) => ({ tool: li.querySelector('.of-dr-tool').textContent, text: li.textContent })),
    w: r.width, h: r.height, left: r.left, top: r.top, vw: innerWidth, vh: innerHeight,
    focus: d.contains(document.activeElement) ? (document.activeElement.id || document.activeElement.dataset.focus || '') : null }; }"""

# Where the focus is: the character's code, its area, whether it is a node marked earlier, and
# which characters are tab stops.
FOCUS_JS = """() => { const a = document.activeElement, z = a && a.closest && a.closest('#of-desks, #of-bench, #of-rest, #of-floor');
  return { code: a && a.dataset ? a.dataset.code || null : null, zone: z ? z.id : null, old: !!(a && a.__old), connected: !!(a && a.isConnected),
    stops: [...document.querySelectorAll('#office .of-chr[data-code]')].filter((e) => e.getAttribute('tabindex') !== '-1').map((e) => e.dataset.code) }; }"""

# The code search fades every character and back: reconcile() builds new nodes for them all (the
# node that opened the drawer is gone, so <dialog>.close() has nothing to hand the focus back to).
REBUILD_JS = """() => { const q = document.getElementById('of-q'); q.value = 'zz'; q.dispatchEvent(new Event('input')); q.value = ''; q.dispatchEvent(new Event('input')); }"""

FOLDS_JS = """() => Object.fromEntries([...document.querySelectorAll('section.sec')].filter((s) => !s.hidden).map((s) => [s.id, s.classList.contains('sec-folded')]))"""

RUNNING_JS = """() => document.getAnimations().filter((a) => a.playState === 'running' && a.effect && a.effect.target
  && a.effect.target.closest && a.effect.target.closest('#office')).length"""

OVERFLOW_JS = """() => { const vw = innerWidth, out = [];
  for (const el of document.querySelectorAll('#office *')) { const r = el.getBoundingClientRect(); if (r.width && (r.right > vw + 0.5 || r.left < -0.5)) out.push(el.tagName + '.' + el.getAttribute('class') + ' ' + Math.round(r.left) + '-' + Math.round(r.right)); }
  return { sw: document.scrollingElement.scrollWidth, vw, osw: document.getElementById('office').scrollWidth, ocw: document.getElementById('office').clientWidth, out: out.slice(0, 8) }; }"""

CONTRAST_JS = """() => {
  const rgb = (c) => { const m = c.match(/[\\d.]+/g).map(Number); return m.slice(0, 3); };
  const lum = (c) => { const [r, g, b] = rgb(c).map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = (el) => { const s = getComputedStyle(el), a = lum(s.color), b = lum(s.backgroundColor); return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); };
  const pair = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const chip = document.querySelector('#of-filters .of-chip[aria-pressed="true"]'), badge = document.querySelector('#of-bell b');
  // the text beside an empty chair, against both floor tile colours (resolved through a probe)
  const gone = document.querySelector('#of-desks .of-gone'), probe = document.createElement('i');
  document.getElementById('of-desks').append(probe);
  const tile = (v) => { probe.style.color = 'var(' + v + ')'; return getComputedStyle(probe).color; };
  const g = gone ? Math.min(pair(getComputedStyle(gone).color, tile('--office-floor-a')), pair(getComputedStyle(gone).color, tile('--office-floor-b'))) : 0;
  probe.remove();
  return { chip: chip ? ratio(chip) : 0, badge: badge ? ratio(badge) : 0, gone: g, bg: getComputedStyle(document.body).backgroundColor };
}"""


def claude_stub(empty=False):
    """The Artifact page: a stubbed claude.ai db with sessions (no card, no recent), one pending
    decision; empty: no sessions at all."""
    return ("""(() => {
  const snap = (docs) => ({ docs, metadata: { fromCache: false } });
  const now = Date.now();
  const data = { sessions: [
    { code: 'API', state: 'working', title: 'Paginate', remote_url: null, pending: null, updated_at: now - 60000 },
    { code: 'WEB', state: 'needs-you', title: 'Settings', remote_url: null, pending: { tool_name: 'Bash', summary: 'secret-ish command' }, updated_at: now - 90000 },
    { code: 'OPS', state: 'done', title: 'Deploy', remote_url: null, pending: null, updated_at: now - 40 * 60000 } ],
    decisions: [{ id: 'd-1-stub', kind: 'question', from: 'WEB', question: 'Which one?', status: 'pending', created_at: now - 60000 }],
    messages: [{ id: 'm-1-stub', to: 'API', body: 'hello', status: 'relayed', relayed_to: ['API'], created_at: now - 60000 }] };
  const query = (path) => { const q = { orderBy: () => q, limit: () => q, where: () => q,
    onSnapshot(cb) { setTimeout(() => cb(snap((data[path] || []).map((d) => ({ id: d.id || d.code, exists: true, data: () => d })))), 0); return () => {}; } }; return q; };
  const docs = { 'meta/operator': { heartbeat_at: now, approver_ids: ['u_x'] } };
  const doc = (path) => ({ onSnapshot(cb) { const d = docs[path] || null; setTimeout(() => cb({ exists: !!d, data: () => d }), 0); return () => {}; },
    set: async () => {}, update: async () => {} });
  const user = { id: async () => 'u_x', canEdit: async () => true, isOwner: async () => true, can: async () => null,
    me: async () => ({ id: 'u_x', name: '', avatarUrl: '', color: '#777', email: null, isOwner: true, canEdit: true }) };
  window.claude = { use: (n) => Promise.resolve(n === 'user' ? user : n === 'db' ? { collection: query, doc } : null) };
})();""").replace("const query = (path)", "if (%s) data.sessions = [];\n  const query = (path)" % ("true" if empty else "false"))


# What a step waits for, instead of a fixed pause: the drawer open on a code (or closed), the chain
# drawer open on an id with its body rendered (openChain is async) or closed, a session card shown.
DRAWER_ON = """(code) => document.getElementById('of-drawer').open && document.getElementById('of-dr-title').textContent === code
  && document.getElementById('of-dr-body').children.length > 0"""
DRAWER_OFF = "() => !document.getElementById('of-drawer').open"
CHAIN_ON = """(id) => document.getElementById('chain').open && document.getElementById('chain-id').textContent === id
  && !!document.querySelector('#chain-body .ch-tabs, #chain-body .ch-note')"""
CHAIN_OFF = "() => !document.getElementById('chain').open"
CARD_SHOWN = "(id) => { const p = document.getElementById(id); return !!p && p.getClientRects().length > 0; }"


def until(pg, js, arg=None, timeout=5000):
    """Wait until JS holds in the page; when it never does, the check that follows reports it."""
    try:
        pg.wait_for_function(js, arg=arg, timeout=timeout)
    except Exception:  # noqa: BLE001 - reported by the check that follows
        pass


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def main():
    zh = dictionary()
    en_res = [(k, template_re(k)) for k, v in zh.items() if k.strip() != v.strip() and re.search(r"[A-Za-z]{2}", re.sub(r"\{\w+\}", "", k))]
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True, executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
            print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
            return 0
        errors = []

        def new_page(init=None, **kw):
            ctx = browser.new_context(**dict({"viewport": {"width": 1280, "height": 900}, "timezone_id": "UTC"}, **kw))
            if init:
                ctx.add_init_script(init)
            ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
            ctx.route("https://fonts.gstatic.com/**", lambda r: r.fulfill(status=404, body=""))
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
            return pg

        def open_office(pg, url=PAGE + "?demo=1"):
            pg.goto(url)
            pg.wait_for_function("() => document.querySelectorAll('#board-cols article').length > 0", timeout=20000)
            if pg.evaluate("() => document.getElementById('office').classList.contains('sec-folded')"):
                pg.click("#office .sec-fold")
            pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
            pg.wait_for_function("() => document.querySelectorAll('#office .of-chr[data-code]').length > 0", timeout=20000)
            pg.wait_for_timeout(150)

        print("demo: folded by default")
        pg = new_page()
        pg.goto(PAGE + "?demo=1")
        pg.wait_for_function("() => document.querySelectorAll('#board-cols article').length > 0", timeout=20000)
        pg.wait_for_timeout(300)
        o = pg.evaluate(OFFICE_JS)
        check("the Office starts folded", o["folded"], o["folded"])
        check("  nothing is drawn while folded", not o["chars"] and not o["desks"], o["count"])
        check("  a nav link before Decisions, its badge counts the bench (hot)",
              pg.evaluate("() => [...document.querySelectorAll('#nav-list a')].map((a) => a.getAttribute('href')).slice(0, 2)") == ["#office", "#decisions"]
              and o["badge"] == "3" and o["hot"], o["badge"])
        check("  the section sits after the Deck and before Decisions",
              pg.evaluate("""() => { const o = document.getElementById('office'); return !!(document.getElementById('deck').compareDocumentPosition(o) & 4)
                && !!(o.compareDocumentPosition(document.getElementById('decisions')) & 4); }"""))
        check("  the rest of the board is unchanged: Decisions and Board open",
              not pg.evaluate("() => document.getElementById('decisions').classList.contains('sec-folded') || document.getElementById('board').classList.contains('sec-folded')"))

        print("demo: the room")
        pg.click("#office .sec-fold")
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_function("() => document.querySelectorAll('#office .of-chr[data-code]').length > 0", timeout=20000)
        pg.wait_for_timeout(150)
        o = pg.evaluate(OFFICE_JS)
        check("opened: one desk per session, in fleet order", [d["code"] for d in o["desks"]] == DEMO_CODES, [d["code"] for d in o["desks"]])
        online = [c for c in DEMO_CODES if c != "MOBILE"]
        check("every session that runs has a character", sorted(o["chars"]) == sorted(online), sorted(o["chars"]))
        bench = sorted(c for c, v in o["chars"].items() if v["area"] == "bench")
        check("needs-you sessions sit on the waiting bench", bench == ["API", "CP", "WEB"], bench)
        desk = {d["code"]: d for d in o["desks"]}
        check("  their desks are empty chairs", all(desk[c]["chair"] and not desk[c]["chibi"] for c in bench), [desk[c] for c in bench])
        check("offline is an empty desk (no character, struck name plate)", desk["MOBILE"]["offline"] and desk["MOBILE"]["chair"] and not desk["MOBILE"]["chibi"], desk["MOBILE"])
        check("working sessions stay at their desks", o["chars"]["DOCS"]["area"] == "desk" and o["chars"]["OPS"]["area"] == "desk", o["chars"].get("DOCS"))
        check("a usage limit and long idle go to the break room", o["chars"]["DATA"]["area"] == "rest" and o["chars"]["QA"]["area"] == "rest",
              (o["chars"].get("DATA"), o["chars"].get("QA")))
        b = {c: v["bubble"] for c, v in o["chars"].items()}
        check("bubbles: permission with the tool name, question, plan",
              b["API"] == "🔑 Permission: Bash" and b["WEB"] == "❓ Waiting for you" and b["CP"] == "📜 Plan approval", b)
        check("bubbles: editing, a command, usage limit, idle",
              b["DOCS"] == "✏️ Editing" and b["OPS"] == "⚙️ Running a command" and b["DATA"] == "⏳ Usage limit" and b["QA"] == "💤 Idle", b)
        check("never a tool summary in the office", not any(x in o["text"] for x in ("npm run migrate", "kubectl", "configuration.md", "upgrade-v2")), o["text"][:300])
        check("unread board messages put ✉️ on the desk", "✉️" in desk["DOCS"]["marks"] and "✉️" not in desk["CP"]["marks"], [(d["code"], d["marks"]) for d in o["desks"]])
        check("a pending production gate puts 🚩 on its desk", "🚩" in desk["OPS"]["marks"], desk["OPS"]["marks"])
        check("animation classes by state", "of-st-working" in o["chars"]["DOCS"]["anim"] and "of-st-needs" in o["chars"]["API"]["anim"]
              and "of-st-sleep" in o["chars"]["QA"]["anim"], [o["chars"][c]["anim"] for c in ("DOCS", "API", "QA")])
        check("labels say who, the state and the bubble", o["chars"]["API"]["label"] == "API: Needs you · Permission: Bash. Opens its details", o["chars"]["API"]["label"])
        check("the bell counts the bench", o["bell"] == "🛎3", o["bell"])
        check("📜 N pending links to Decisions with the same count", re.fullmatch(r"📜 (\d+) pending → Decisions", o["dec"]) is not None
              and re.fullmatch(r"📜 (\d+) pending → Decisions", o["dec"]).group(1) == o["navDec"], (o["dec"], o["navDec"]))
        shirt = "hsl(%d 55%% 58%%)" % (djb2("DOCS") % 360)
        fills = pg.evaluate("() => [...document.querySelectorAll('#of-desks .of-desk[data-code=\"DOCS\"] .of-chibi rect')].map((r) => r.getAttribute('fill'))")
        check("the character's colour comes from djb2 of the code", fills[:1] == [shirt], (shirt, fills))
        chibi_js = "() => document.querySelector('#of-desks .of-desk[data-code=\"DOCS\"] .of-chibi').outerHTML"
        chibi = pg.evaluate(chibi_js)
        check("the element budget at 1280 px: under 1500", o["count"] < 1500, o["count"])
        r = pg.evaluate(OVERFLOW_JS)
        check("  no horizontal scroll at 1280 px", r["sw"] <= r["vw"] and r["osw"] <= r["ocw"] and not r["out"], r)

        print("keyed updates")
        pg.evaluate("() => { for (const e of document.querySelectorAll('#office .of-chr')) e.__keep = 1; }")
        pg.click('#of-filters .of-chip[data-of-filter="all"]')
        pg.wait_for_timeout(100)
        check("a re-render keeps the same nodes (no replayed animation)",
              pg.evaluate("() => [...document.querySelectorAll('#office .of-chr')].every((e) => e.__keep === 1)"))

        print("filter")
        pg.click('#of-filters .of-chip[data-of-filter="working"]')
        pg.wait_for_timeout(100)
        o2 = pg.evaluate(OFFICE_JS)
        dim = {d["code"]: d["dim"] for d in o2["desks"]}
        check("Busy: other desks fade, the busy ones do not", not dim["DOCS"] and not dim["OPS"] and all(dim[c] for c in DEMO_CODES if c not in ("DOCS", "OPS")), dim)
        check("  nobody moves", [d["code"] for d in o2["desks"]] == DEMO_CODES and sorted(c for c, v in o2["chars"].items() if v["area"] == "bench") == ["API", "CP", "WEB"])
        check("  the bench fades too", all(o2["chars"][c]["dim"] for c in ("API", "WEB", "CP")))
        check("  the chip is pressed, with its count", ["working", "true", "Busy 2"] in o2["chips"], o2["chips"])
        check("  kept in this browser", pg.evaluate("() => localStorage.getItem('switchboard.officeFilter')") == "working")
        pg.click('#of-filters .of-chip[data-of-filter="all"]')
        pg.fill("#of-q", "ap")
        pg.wait_for_timeout(100)
        dim = {d["code"]: d["dim"] for d in pg.evaluate(OFFICE_JS)["desks"]}
        check("the code search fades the rest", not dim["API"] and all(dim[c] for c in DEMO_CODES if c != "API"), dim)
        pg.fill("#of-q", "")
        pg.wait_for_timeout(100)

        print("the drawer")
        pg.click('#of-desks .of-chr[data-code="DOCS"]')
        until(pg, DRAWER_ON, "DOCS")
        d = pg.evaluate(DRAWER_JS)
        check("clicking a character opens its drawer (non-modal), focus on its heading", d["open"] and d["code"] == "DOCS" and d["focus"] == "of-dr-title"
              and pg.evaluate("() => !document.getElementById('of-drawer').matches(':modal')"), d)
        check("  about, state and how long, title, repo · branch", all(x in d["text"] for x in ("user docs and the changelog", "Working · ✏️ Editing · for 22m",
              "Upgrade guide for v2", "docs-site · main")), d["text"][:300])
        check("  what it is doing, and what it says (an approver, as on the card)", "Running Edit: …/configuration.md" in d["text"]
              and "Two teammates are drafting the configuration" in d["text"], d["text"][:400])
        check("  never the prompt", "Write the v2 upgrade guide" not in d["text"], d["text"])
        check("  the last completed tools, newest first, with their allowlisted summaries",
              [x["tool"] for x in d["done"]] == ["Read", "Bash"] and "npm run build:docs" in d["done"][1]["text"], d["done"])
        check("  pending: the unanswered board messages, linked by ?m= (never their text; the demo keeps demo=1)",
              d["links"] == ["?demo=1&m=m-2-demo", "?demo=1&m=m-95-old"] and "Pause any deploys" not in d["text"], (d["links"], d["text"][-200:]))
        check("  sections in order", d["secs"] == ["doing", "done", "pending"], d["secs"])
        check("the element budget with the drawer open: under 1500", pg.evaluate("() => document.querySelectorAll('#office *').length") < 1500)
        r = pg.evaluate(OVERFLOW_JS)
        check("  no horizontal scroll with the drawer open", r["sw"] <= r["vw"] and not r["out"], r)
        pg.keyboard.press("Escape")
        until(pg, DRAWER_OFF)
        f = pg.evaluate(FOCUS_JS)
        check("Escape closes it and the focus is back on DOCS", not pg.evaluate("() => document.getElementById('of-drawer').open") and f["code"] == "DOCS" and f["zone"] == "of-desks", f)

        print("the drawer: Escape after a re-render replaced the character")
        pg.click('#of-desks .of-chr[data-code="DOCS"]')
        until(pg, DRAWER_ON, "DOCS")
        pg.evaluate("() => { for (const e of document.querySelectorAll('#office .of-chr')) e.__old = 1; }")
        # the code search fades every desk: reconcile() builds new nodes (the focus stays in the drawer)
        pg.evaluate("() => { const q = document.getElementById('of-q'); q.value = 'zz'; q.dispatchEvent(new Event('input')); q.value = ''; q.dispatchEvent(new Event('input')); }")
        pg.wait_for_timeout(100)
        check("  the desk was rebuilt meanwhile", not pg.evaluate("() => document.querySelector('#of-desks .of-chr[data-code=\"DOCS\"]').__old"))
        pg.keyboard.press("Escape")
        until(pg, DRAWER_OFF)
        f = pg.evaluate(FOCUS_JS)
        check("  Escape: the focus is on the new DOCS node", f["code"] == "DOCS" and f["zone"] == "of-desks" and not f["old"] and f["connected"], f)

        print("the drawer: a session waiting for you")
        pg.click('#of-bench .of-chr[data-code="API"]')
        until(pg, DRAWER_ON, "API")
        d = pg.evaluate(DRAWER_JS)
        check("pending links: ?d= with a ?chain= for each decision, ?c= for its consensus, ?m= for messages (demo=1 kept)",
              d["links"] == ["?demo=1&" + x for x in ("d=d-1-demo", "chain=d-1-demo", "d=d-5-demo", "chain=d-5-demo", "c=c-2-demo", "m=m-2-demo", "m=m-97-old")], d["links"])
        check("  the decision as on its card: Permission: Bash, the gate's question", "Permission: Bash" in d["text"]
              and "Test results for order pagination are in." in d["text"] and "Bump the shared test fixture" in d["text"], d["text"])
        check("  never the prompt", "Add cursor pagination to GET /orders" not in d["text"])
        pg.click('#of-drawer a[href="?demo=1&chain=d-1-demo"]')
        until(pg, CHAIN_ON, "d-1-demo")
        r = pg.evaluate("() => [document.getElementById('chain').open, document.getElementById('chain-id').textContent, document.getElementById('of-drawer').open, location.search]")
        check("  ?chain= opens the decision chain over the drawer, on this page", r[0] and r[1] == "d-1-demo" and r[2] and r[3] == "?demo=1", r)
        pg.keyboard.press("Escape")
        until(pg, CHAIN_OFF)
        r = pg.evaluate("() => [document.getElementById('chain').open, document.getElementById('of-drawer').open, document.activeElement.getAttribute('href')]")
        check("  Escape closes the chain only; the focus is back on its link", r == [False, True, "?demo=1&chain=d-1-demo"], r)
        # Escape on a room character while the chain is open: the top layer (the chain) closes, the
        # office drawer stays, the focus stays on that character
        pg.click('#of-drawer a[href="?demo=1&chain=d-1-demo"]')
        until(pg, CHAIN_ON, "d-1-demo")
        pg.focus('#of-desks .of-chr[data-code="DOCS"]')
        pg.keyboard.press("Escape")
        until(pg, CHAIN_OFF)
        r = pg.evaluate("() => [document.getElementById('chain').open, document.getElementById('of-drawer').open, document.activeElement.dataset.code || null]")
        check("  Escape on a character with the chain open: the chain closes, the office drawer stays, the focus stays", r == [False, True, "DOCS"], r)
        pg.keyboard.press("Escape")
        until(pg, DRAWER_OFF)
        r = pg.evaluate("() => [document.getElementById('of-drawer').open, document.activeElement.dataset.code || null, document.activeElement.closest('#of-desks') ? 'desks' : '']")
        check("  again, on a character that is not the opener: the drawer closes and the focus stays on it", r == [False, "DOCS", "desks"], r)
        # Escape in the office drawer with the chain open closes the chain only
        pg.click('#of-bench .of-chr[data-code="API"]')
        until(pg, DRAWER_ON, "API")
        pg.click('#of-drawer a[href="?demo=1&chain=d-1-demo"]')
        until(pg, CHAIN_ON, "d-1-demo")
        pg.focus('#of-drawer a[href="?demo=1&d=d-5-demo"]')
        pg.keyboard.press("Escape")
        until(pg, CHAIN_OFF)
        r = pg.evaluate("() => [document.getElementById('chain').open, document.getElementById('of-drawer').open, document.activeElement.getAttribute('href')]")
        check("  Escape in the office drawer with the chain open: the chain closes, the focus stays", r == [False, True, "?demo=1&d=d-5-demo"], r)
        pg.click('#of-drawer a[href="?demo=1&d=d-1-demo"]')
        try:
            pg.wait_for_function("""() => { const b = document.getElementById('dec-d-1-demo').getBoundingClientRect(); return b.bottom > 0 && b.top < innerHeight; }""", timeout=5000)
        except Exception:  # noqa: BLE001 - reported by the check below
            pass
        r = pg.evaluate("""() => { const c = document.getElementById('dec-d-1-demo'), b = c.getBoundingClientRect();
          return [document.getElementById('of-drawer').open, b.bottom > 0 && b.top < innerHeight, c.contains(document.activeElement), location.search]; }""")
        check("  ?d= closes the drawer and shows the decision's card on this page", r == [False, True, True, "?demo=1"], r)
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_timeout(200)

        print("the drawer: folding the section with the focus inside")
        pg.click('#of-desks .of-chr[data-code="DOCS"]')
        until(pg, DRAWER_ON, "DOCS")
        pg.focus('#of-drawer [data-of-card]')
        pg.evaluate("() => document.querySelector('#office .sec-fold').click()")
        until(pg, "() => document.getElementById('office').classList.contains('sec-folded') && !document.getElementById('of-drawer').open")
        r = pg.evaluate("() => [document.getElementById('office').classList.contains('sec-folded'), document.getElementById('of-drawer').open, document.activeElement.id]")
        check("  the drawer closes and the focus goes to the section heading, never <body>", r == [True, False, "h-office"], r)
        check("  folded hides the room", not pg.evaluate("() => document.getElementById('of-body').getClientRects().length"))
        pg.evaluate("() => document.querySelector('#office .sec-fold').click()")
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_function("() => document.querySelectorAll('#office .of-chr[data-code]').length > 0", timeout=20000)
        pg.wait_for_timeout(150)

        print("the drawer: a link with no card on the board")
        pg2 = new_page()
        open_office(pg2)
        pg2.click('#of-bench .of-chr[data-code="API"]')
        until(pg2, DRAWER_ON, "API")
        pg2.evaluate("() => { for (const e of document.querySelectorAll('#office .of-chr')) e.__old = 1; }")
        pg2.evaluate(REBUILD_JS)
        check("  (the API character was rebuilt meanwhile)", not pg2.evaluate("() => document.querySelector('#of-bench .of-chr[data-code=\"API\"]').__old"))
        pg2.evaluate("() => document.getElementById('cons-c-2-demo').remove()")
        pg2.click('#of-drawer a[href="?demo=1&c=c-2-demo"]')
        until(pg2, DRAWER_OFF)
        f = pg2.evaluate(FOCUS_JS)
        check("  ?c= with no rendered card: the drawer closes, the focus is back on API (not <body>)",
              f["code"] == "API" and f["zone"] == "of-bench" and not pg2.evaluate("() => document.getElementById('of-drawer').open"), f)
        pg2.close()

        print("Open session card")
        pg.click('#of-desks .of-chr[data-code="DOCS"]')
        until(pg, DRAWER_ON, "DOCS")
        pg.click('#of-drawer [data-of-card]')
        pid = panel_id("DOCS")
        try:   # the page scrolls smoothly: wait until the card is in view
            pg.wait_for_function("""(id) => { const p = document.getElementById(id), a = p && p.closest('article'), b = a && a.getBoundingClientRect();
              return !!b && b.bottom > 0 && b.top < innerHeight; }""", arg=pid, timeout=5000)
        except Exception:  # noqa: BLE001 - reported by the check below
            pass
        r = pg.evaluate("""(id) => { const p = document.getElementById(id), a = p && p.closest('article'), b = a && a.getBoundingClientRect();
          return { found: !!p, shown: !!p && p.getClientRects().length > 0, inView: !!b && b.bottom > 0 && b.top < innerHeight,
            board: !document.getElementById('board').classList.contains('sec-folded') }; }""", pid)
        check("DOCS's drawer opens its panelId card on the board", r["found"] and r["shown"] and r["inView"] and r["board"]
              and not pg.evaluate("() => document.getElementById('of-drawer').open"), (pid, r))
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_timeout(200)
        pg.click('#of-bench .of-chr[data-code="API"]')
        until(pg, DRAWER_ON, "API")
        pg.click('#of-drawer [data-of-card]')
        until(pg, CARD_SHOWN, panel_id("API"))
        check("  from the bench too", pg.evaluate("(id) => { const p = document.getElementById(id); return !!p && p.getClientRects().length > 0; }", panel_id("API")))

        print("keyboard: one tab stop, arrow keys")
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_timeout(200)
        f = pg.evaluate(FOCUS_JS)
        check("one tab stop in the room: the last character used (API, on the bench)", f["stops"] == ["API"]
              and pg.evaluate("() => !!document.querySelector('#of-bench .of-chr[tabindex=\"0\"]')"), f["stops"])
        pg.reload()
        pg.wait_for_function("() => document.querySelectorAll('#board-cols article').length > 0", timeout=20000)
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_function("() => document.querySelectorAll('#of-desks .of-chr[data-code]').length > 0", timeout=20000)
        pg.wait_for_timeout(150)
        f = pg.evaluate(FOCUS_JS)
        check("a fresh page: the first character is the only tab stop", f["stops"] == ["API"]
              and pg.evaluate("() => !!document.querySelector('#of-desks .of-chr[tabindex=\"0\"]')"), f["stops"])
        pg.focus("#of-dec")
        pg.keyboard.press("Tab")
        f = pg.evaluate(FOCUS_JS)
        check("Tab from the 📜 link lands on the first character", f["code"] == "API" and f["zone"] == "of-desks", f)
        pg.keyboard.press("ArrowRight")
        f = pg.evaluate(FOCUS_JS)
        check("  → moves to the next desk, and the tab stop moves with it", f["code"] == "WEB" and f["zone"] == "of-desks" and f["stops"] == ["WEB"], f)
        pg.keyboard.press("ArrowLeft")
        check("  ← back", pg.evaluate(FOCUS_JS)["code"] == "API")
        pg.keyboard.press("ArrowDown")
        f = pg.evaluate(FOCUS_JS)
        check("  ↓ the next row of desks, same column (QA)", f["code"] == "QA" and f["zone"] == "of-desks", f)
        pg.keyboard.press("ArrowUp")
        check("  ↑ back to API", pg.evaluate(FOCUS_JS)["code"] == "API")
        pg.keyboard.press("End")
        f = pg.evaluate(FOCUS_JS)
        check("  End: the last character (the break room)", f["code"] == "DATA" and f["zone"] == "of-rest", f)
        pg.keyboard.press("Home")
        check("  Home: the first", pg.evaluate(FOCUS_JS)["code"] == "API")
        for _ in range(3):
            pg.keyboard.press("ArrowRight")
        pg.keyboard.press("Enter")
        until(pg, DRAWER_ON, "DOCS")
        d = pg.evaluate(DRAWER_JS)
        check("  Enter opens the focused character's drawer", d["open"] and d["code"] == "DOCS", d["code"])
        pg.keyboard.press("Escape")
        until(pg, DRAWER_OFF)
        check("  Escape: back on DOCS", pg.evaluate(FOCUS_JS)["code"] == "DOCS")
        pg.keyboard.press("ArrowRight")
        pg.keyboard.press(" ")
        until(pg, DRAWER_ON, "OPS")
        check("  Space opens it too", pg.evaluate(DRAWER_JS)["code"] == "OPS")
        pg.click("#of-dr-close")
        until(pg, DRAWER_OFF)
        f = pg.evaluate(FOCUS_JS)
        check("  Close also returns the focus", f["code"] == "OPS" and not pg.evaluate("() => document.getElementById('of-drawer').open"), f)
        pg.focus("#of-dec")
        pg.keyboard.press("Tab")
        check("Tab back in lands on the last-focused character", pg.evaluate(FOCUS_JS)["code"] == "OPS")
        pg.click('#of-filters .of-chip[data-of-filter="needs"]')
        pg.wait_for_timeout(100)
        pg.focus('#of-desks .of-chr[data-code="OPS"]')
        pg.keyboard.press("ArrowRight")
        f = pg.evaluate(FOCUS_JS)
        check("faded characters stay focusable", f["code"] == "QA" and pg.evaluate("() => !!document.activeElement.closest('.of-dim')"), f)
        pg.click('#of-filters .of-chip[data-of-filter="all"]')
        pg.wait_for_timeout(100)
        pg.click("#of-dec")
        until(pg, "() => { const r = document.getElementById('h-decisions').getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight; }")
        check("the 📜 link lands on Decisions", pg.evaluate("""() => { const r = document.getElementById('h-decisions').getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight; }"""))

        print("kept open")
        pg.reload()
        pg.wait_for_function("() => document.querySelectorAll('#board-cols article').length > 0", timeout=20000)
        check("opened once, it stays open after a reload", not pg.evaluate("() => document.getElementById('office').classList.contains('sec-folded')"))
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_function("() => !!document.querySelector('#of-desks .of-desk[data-code=\"DOCS\"] .of-chibi')", timeout=20000)
        check("  the same character after the reload", pg.evaluate(chibi_js) == chibi)
        pg.evaluate("() => document.getElementById('nav-fold-all').click()")
        check("  Collapse all folds it", pg.evaluate("() => document.getElementById('office').classList.contains('sec-folded')"))
        pg.close()

        print("fold storage: older pages and bad values")
        pg = new_page("try { localStorage.setItem('switchboard.secFolded', JSON.stringify({ ids: ['lessons'] })); } catch (e) {}")
        pg.goto(PAGE + "?demo=1")
        pg.wait_for_function("() => document.querySelectorAll('#board-cols article').length > 0", timeout=20000)
        f = pg.evaluate(FOLDS_JS)
        check("a value from before the Office: the Office and Lessons folded, the rest open",
              f["office"] and f["lessons"] and not any(v for k, v in f.items() if k not in ("office", "lessons")), f)
        pg.evaluate("() => document.getElementById('nav-unfold-all').click()")
        st = pg.evaluate("() => JSON.parse(localStorage.getItem('switchboard.secFolded'))")
        check("Expand all opens the Office and stores it as open", not pg.evaluate(FOLDS_JS)["office"] and st.get("open") == ["office"]
              and "office" not in st.get("ids", []), st)
        pg.close()
        pg = new_page("try { localStorage.setItem('switchboard.secFolded', '{not json'); } catch (e) {}")
        pg.goto(PAGE + "?demo=1")
        pg.wait_for_function("() => document.querySelectorAll('#board-cols article').length > 0", timeout=20000)
        f = pg.evaluate(FOLDS_JS)
        check("a malformed value: the Office folded, the rest open", f["office"] and not any(v for k, v in f.items() if k != "office"), f)
        pg.close()

        print("dark mode")
        pg = new_page(color_scheme="dark")
        open_office(pg)
        c = pg.evaluate(CONTRAST_JS)
        check("dark: the active chip is at least 4.5:1", c["chip"] >= 4.5, c)
        check("dark: the → 🛎 / → 🛋 text on the floor tiles is at least 4.5:1", c["gone"] >= 4.5, c)
        check("dark: the bench badge is at least 4.5:1", c["badge"] >= 4.5, c)
        pg.emulate_media(color_scheme="light")
        c = pg.evaluate(CONTRAST_JS)
        check("light: chip and badge at least 4.5:1", c["chip"] >= 4.5 and c["badge"] >= 4.5, c)
        check("light: the → 🛎 / → 🛋 text on the floor tiles is at least 4.5:1", c["gone"] >= 4.5, c)
        check("motion: the characters animate when allowed", pg.evaluate(RUNNING_JS) > 0, pg.evaluate(RUNNING_JS))
        pg.close()

        print("reduced motion")
        pg = new_page(reduced_motion="reduce")
        open_office(pg)
        check("no running animation in the office", pg.evaluate(RUNNING_JS) == 0, pg.evaluate(RUNNING_JS))
        pg.close()

        print("the 30 s clock")
        pg = new_page()
        pg.clock.install()
        open_office(pg)
        before = pg.evaluate("() => document.querySelector('#of-bench .of-chr[data-code=\"API\"] .of-min').textContent")
        pg.evaluate("() => { for (const e of document.querySelectorAll('#of-bench .of-chr')) e.__keep = 1; }")
        pg.clock.fast_forward(5 * 60000)
        pg.wait_for_timeout(100)
        after = pg.evaluate("() => document.querySelector('#of-bench .of-chr[data-code=\"API\"] .of-min').textContent")
        check("the bench's minutes move on", before == "4 min" and after == "9 min", (before, after))
        check("  updated in place (same nodes)", pg.evaluate("() => [...document.querySelectorAll('#of-bench .of-chr')].every((e) => e.__keep === 1)"))
        pg.click("#office .sec-fold")
        pg.clock.fast_forward(5 * 60000)
        pg.wait_for_timeout(100)
        r = pg.evaluate("() => [document.querySelector('#of-bench .of-chr[data-code=\"API\"] .of-min').textContent, document.getElementById('office').classList.contains('of-paused')]")
        check("folded: the clock stops drawing and animations pause", r == ["9 min", True], r)
        pg.close()

        print("phone (390 px)")
        # no is_mobile: the file has no viewport meta of its own (the host page adds it), so a mobile
        # context would lay it out 980 px wide
        pg = new_page(viewport={"width": 390, "height": 860}, has_touch=True)
        open_office(pg)
        r = pg.evaluate(OVERFLOW_JS)
        check("no horizontal scroll at 390 px", r["sw"] <= r["vw"] and r["osw"] <= r["ocw"] and not r["out"], r)
        f = pg.evaluate("""() => ({ floor: [...document.querySelectorAll('#of-floor h3')].map((e) => e.textContent),
          room: document.querySelectorAll('#of-desks *, #of-bench *, #of-rest *').length,
          rows: [...document.querySelectorAll('#of-floor .of-chr')].map((b) => b.dataset.code + ':' + b.dataset.place), count: document.querySelectorAll('#office *').length })""")
        check("a floor list by area instead of the room (the room is not drawn)", f["room"] == 0
              and f["floor"] == ["Waiting bench (needs you)", "Desks", "Break room (usage limit · long idle)", "Offline"], f)
        check("  every session in it", sorted(x.split(":")[0] for x in f["rows"]) == sorted(DEMO_CODES), f["rows"])
        check("the element budget at 390 px: under 1500", f["count"] < 1500, f["count"])
        pg.click('#of-floor .of-chr[data-code="API"]')
        until(pg, DRAWER_ON, "API")
        d = pg.evaluate(DRAWER_JS)
        check("  a row opens the drawer, full screen", d["open"] and d["code"] == "API" and abs(d["w"] - d["vw"]) < 1 and abs(d["h"] - d["vh"]) < 1
              and d["left"] == 0 and d["top"] == 0, d)
        r = pg.evaluate(OVERFLOW_JS)
        check("  no horizontal scroll with the drawer open", r["sw"] <= r["vw"] and not r["out"], r)
        check("  the element budget with the drawer open: under 1500", pg.evaluate("() => document.querySelectorAll('#office *').length") < 1500)
        pg.keyboard.press("Escape")
        until(pg, DRAWER_OFF)
        f = pg.evaluate(FOCUS_JS)
        check("  Escape: back on the API row", f["code"] == "API" and f["zone"] == "of-floor", f)
        pg.keyboard.press("ArrowDown")
        f = pg.evaluate(FOCUS_JS)
        check("  ↓ moves down the list", f["code"] == "WEB" and f["zone"] == "of-floor" and f["stops"] == ["WEB"], f)
        pg.click('#of-floor .of-chr[data-code="DOCS"]')
        until(pg, DRAWER_ON, "DOCS")
        pg.click('#of-drawer [data-of-card]')
        until(pg, CARD_SHOWN, panel_id("DOCS"))
        check("  Open session card from there", pg.evaluate("(id) => { const p = document.getElementById(id); return !!p && p.getClientRects().length > 0; }", panel_id("DOCS")))
        pg.set_viewport_size({"width": 1100, "height": 860})
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        until(pg, "() => document.querySelectorAll('#of-floor *').length === 0 && document.querySelectorAll('#of-desks .of-desk').length > 0")
        f = pg.evaluate("() => [document.querySelectorAll('#of-floor *').length, document.querySelectorAll('#of-desks .of-desk').length]")
        check("wider again: the room comes back and the floor list is emptied", f[0] == 0 and f[1] == len(DEMO_CODES), f)
        pg.close()

        print("繁體中文")
        pg = new_page("try { localStorage.setItem('switchboard.lang', 'zh-TW'); } catch (e) {}")
        open_office(pg)
        texts = pg.evaluate(TEXTS_JS)
        left = sorted({t for t in texts for k, rx in en_res if rx.match(t)})
        check("no English UI string left in the office", not left, left[:20])
        check("headings in Chinese", pg.inner_text("#h-office") == "辦公室" and "等候長椅" in pg.inner_text("#of-h-bench"), pg.inner_text("#h-office"))
        b = {c: v["bubble"] for c, v in pg.evaluate(OFFICE_JS)["chars"].items()}
        check("  bubbles too", b.get("WEB") == "❓ 等你回答" and b.get("DOCS") == "✏️ 編輯中" and b.get("API") == "🔑 權限：Bash", b)
        for code, sel in (("API", "#of-bench"), ("DOCS", "#of-desks"), ("MOBILE", "#of-desks")):
            pg.click('%s .of-chr[data-code="%s"]' % (sel, code))
            until(pg, DRAWER_ON, code)
            texts = pg.evaluate(TEXTS_JS)
            left = sorted({t for t in texts for k, rx in en_res if rx.match(t)})
            check("  the %s drawer: no English UI string left" % code, not left and pg.evaluate(DRAWER_JS)["code"] == code, left[:20])
        d = pg.evaluate(DRAWER_JS)
        check("  the drawer's own words in Chinese", "打開 session 卡片" in d["text"] and "關閉" in d["text"], d["text"][-120:])
        pg.close()

        print("demo variant: a test run, just finished, a production gate on the bench")
        # A copy of the page whose demo differs in three places (the demo itself stays as other
        # tests know it): OPS runs a test, CP is done a minute ago with no message, and the
        # production gate is API's.
        src = open(PAGE_FILE, encoding="utf-8").read()
        for a, b in (("summary: 'kubectl -n staging get certificates'", "summary: 'npm test -- certs'"),
                     ("{ code: 'CP', about: 'build and deploy pipeline', aliases: ['CP', 'pipeline'], state: 'needs-you'",
                      "{ code: 'CP', about: 'build and deploy pipeline', aliases: ['CP', 'pipeline'], state: 'done'"),
                     ("{ id: 'd-6-demo', kind: 'question', from: 'OPS'", "{ id: 'd-6-demo', kind: 'question', from: 'API'")):
            check("  the demo still has: " + a[:40], src.count(a) == 1)
            src = src.replace(a, b)
        tmp = tempfile.mkdtemp(prefix="switchboard-office-page.")
        try:
            variant = os.path.join(tmp, "board.html")
            with open(variant, "w", encoding="utf-8") as fh:
                fh.write(src)
            pg = new_page()
            open_office(pg, "file://" + variant + "?demo=1")
            o = pg.evaluate(OFFICE_JS)
            b = {c: (v["area"], v["bubble"]) for c, v in o["chars"].items()}
            check("🧪 a Bash test run", b.get("OPS") == ("desk", "🧪 Testing"), b.get("OPS"))
            check("☕ just finished, at its desk", b.get("CP") == ("desk", "☕ Just finished"), b.get("CP"))
            check("🚩 a production gate wins on the bench", b.get("API") == ("bench", "🚩 Production gate"), b.get("API"))
            check("  the summary still never shows", "npm test" not in o["text"], o["text"][:200])
            pg.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

        print("Artifact mirror (no card, no recent)")
        pg = new_page(claude_stub())
        pg.goto(PAGE)
        pg.wait_for_function("() => document.querySelectorAll('#board-cols article').length > 0", timeout=20000)
        pg.click("#office .sec-fold")
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_function("() => document.querySelectorAll('#office .of-chr[data-code]').length > 0", timeout=20000)
        pg.wait_for_timeout(150)
        o = pg.evaluate(OFFICE_JS)
        b = {c: (v["area"], v["bubble"]) for c, v in o["chars"].items()}
        check("state and place only: working, the bench, the break room", b.get("API") == ("desk", "⌨️ Working") and b.get("WEB") == ("bench", "🔑 Permission: Bash")
              and b.get("OPS") == ("rest", "💤 Idle"), b)
        check("  no ✉️ and no summary", not any("✉️" in d["marks"] for d in o["desks"]) and "secret-ish" not in o["text"], [d["marks"] for d in o["desks"]])
        check("  the 📜 link counts the pending decision", o["dec"] == "📜 1 pending → Decisions", o["dec"])
        pg.click('#of-bench .of-chr[data-code="WEB"]')
        until(pg, DRAWER_ON, "WEB")
        d = pg.evaluate(DRAWER_JS)
        check("  the drawer: only what the mirror has (no Done)", d["secs"] == ["doing", "pending"] and d["links"] == ["?d=d-1-stub", "?chain=d-1-stub"]
              and "Which one?" in d["text"], d)
        pg.keyboard.press("Escape")
        pg.click('#of-desks .of-chr[data-code="API"]')
        until(pg, DRAWER_ON, "API")
        d = pg.evaluate(DRAWER_JS)
        check("  no ?m= link in the mirror (as no ✉️)", d["links"] == [] and "hello" not in d["text"], d["links"])
        pg.close()

        print("no sessions at all, on a phone")
        pg = new_page(claude_stub(empty=True), viewport={"width": 390, "height": 860})
        pg.goto(PAGE)
        pg.wait_for_function("() => document.getElementById('of-dec').isConnected && !document.getElementById('board-empty').hidden", timeout=20000)
        pg.click("#office .sec-fold")
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.wait_for_function("() => !document.getElementById('of-floor-none').hidden", timeout=20000)
        r = pg.evaluate("() => { const n = document.getElementById('of-floor-none'); return [n.textContent, n.getClientRects().length > 0, document.querySelectorAll('#of-floor *').length]; }")
        check("the floor list says there are no sessions yet", r == ["No sessions yet.", True, 0], r)
        pg.close()

        print("board-serve: an approver, a live update, a non-approver")
        tmp = tempfile.mkdtemp(prefix="switchboard-office-serve.")
        srv = None
        try:
            home, cfg, sess = (os.path.join(tmp, x) for x in ("home", "config", "sessions"))
            for x in (home, cfg, sess):
                os.makedirs(x)
            port = free_port()

            def fleet(approver):
                with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
                    fh.write("approvers: [%s]\nserve:\n  enabled: true\n  port: %d\n" % (approver, port))

            fleet("local")
            now = int(time.time() * 1000)

            def write_snap(tool, web_title="Settings", web=True):
                # NEED waits with nothing to link; GONE shows a prompt whose decision is not on the
                # board; STALE shows a prompt whose decision went stale (answer in the session)
                waiting = [{"code": c, "aliases": [c], "name": c, "pid": 10 + i, "session_id": "s-" + c.lower(), "tmux": None, "tmux_pane": None,
                            "status": "busy", "state": "needs-you", "pending": p, "remote_url": None, "updated_at": now, "title": "Waiting",
                            "repo": "demo-repo", "branch": "main", "last_event": "Notification", "notification_type": "permission_prompt", "recent": []}
                           for i, (c, p) in enumerate((("NEED", None), ("GONE", {"tool_name": "Bash", "decision_id": "d-1700000001-gone"}),
                                                        ("STALE", {"tool_name": "Bash", "decision_id": "d-1700000002-stale"})))]
                rows = [{"code": "CP", "aliases": ["CP"], "name": "CP", "pid": 1, "session_id": "s1", "tmux": "CP:@3.%7", "tmux_pane": "%7",
                         "status": "busy", "state": "working", "pending": None, "remote_url": None, "updated_at": now, "about": "pipeline",
                         "title": "Office drawer", "repo": "demo-repo", "branch": "feat/drawer", "last_event": "PreToolUse",
                         "notification_type": None, "recent": [{"tool": tool, "summary": "…/drawer.py"}]},
                        {"code": "WEB", "aliases": ["WEB"], "name": "WEB", "pid": 2, "session_id": "s2", "tmux": "WEB:@1.%2", "tmux_pane": "%2",
                         "status": "idle", "state": "done", "pending": None, "remote_url": None, "updated_at": now, "title": web_title,
                         "repo": "web", "branch": "main", "last_event": "Stop", "notification_type": None, "recent": []}][:2 if web else 1] + waiting
                with open(os.path.join(home, "snapshot.json.tmp"), "w", encoding="utf-8") as fh:
                    json.dump({"generated_at": now, "sessions": rows, "decisions": [], "tasks": []}, fh)
                os.replace(os.path.join(home, "snapshot.json.tmp"), os.path.join(home, "snapshot.json"))

            os.makedirs(os.path.join(home, "decisions"))
            for dec in ({"id": "d-1700000003-webq", "kind": "question", "from": "WEB", "question": "Which settings layout?", "options": ["a", "b"],
                         "status": "pending", "created_at": now - 60000},
                        {"id": "d-1700000002-stale", "kind": "permission", "from": "STALE", "tool_name": "Bash", "status": "stale", "created_at": now - 120000}):
                with open(os.path.join(home, "decisions", dec["id"] + ".json"), "w", encoding="utf-8") as fh:
                    json.dump(dec, fh)
            write_snap("Bash")
            # cards.json as the collector writes it, plus summaries the collector would have blanked
            # (a tool outside the allowlist): the drawer must not show them either.
            with open(os.path.join(home, "cards.json"), "w", encoding="utf-8") as fh:
                json.dump({"sessions": {"CP": {"state_since": now - 60000, "doing": "Checking the office drawer now.", "prompt": "Ship the office drawer",
                                               "teammates": [], "meter": None, "branch": None, "done": [
                                                   {"tool": "Edit", "summary": "…/a.py", "ms": 100, "ok": True, "at": now - 60000},
                                                   {"tool": "CronCreate", "summary": "every hour: the secret cron prompt", "ms": 5, "ok": True, "at": now - 50000},
                                                   {"tool": "SendMessage", "summary": "\u2192 WEB", "ms": 5, "ok": True, "at": now - 40000},
                                                   {"tool": "mcp__browser__type", "summary": "typed hunter2", "ms": 5, "ok": True, "at": now - 30000}]}}}, fh)
            env = dict(os.environ, BOARD_HOME=home, BOARD_CONFIG_DIR=cfg, CLAUDE_SESSIONS_DIR=sess,
                       CLAUDE_JSON=os.path.join(home, "no-claude.json"), ALERT_DESKTOP="0")
            for k in list(env):
                if k.startswith(("SLACK_", "SMTP_", "LINE_", "AWS_")) or k in ("BOARD_PUBLIC_URL", "BOARD_NOW_MS", "BOARD_MOCK", "TMUX", "TMUX_PANE"):
                    env.pop(k)
            srv = subprocess.Popen([os.path.join(REPO, "bin", "board-serve"), "--quiet"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(50):
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                    break
                except OSError:
                    time.sleep(0.1)
            pg = new_page()
            open_office(pg, "http://127.0.0.1:%d/" % port)
            pg.click('#of-desks .of-chr[data-code="CP"]')
            until(pg, DRAWER_ON, "CP")
            d = pg.evaluate(DRAWER_JS)
            check("an approver sees what it says, never the prompt", "Checking the office drawer now." in d["text"] and "Ship the office drawer" not in d["text"], d["text"])
            check("  done: newest first, every tool by name", [x["tool"] for x in d["done"]] == ["mcp__browser__type", "SendMessage", "CronCreate"], d["done"])
            check("  no summary for a tool outside the allowlist; SendMessage shows → <to>", "secret cron prompt" not in d["text"] and "hunter2" not in d["text"]
                  and "\u2192 WEB" in d["done"][1]["text"], d["done"])
            pg.evaluate("() => { for (const e of document.querySelectorAll('#office .of-chr')) e.__old = 1; }")
            write_snap("Edit")
            pg.wait_for_function("() => (document.querySelector('#of-desks .of-chr[data-code=\"CP\"] .of-bubble') || {}).textContent === '✏️ Editing'", timeout=8000)
            pg.wait_for_timeout(100)
            r = pg.evaluate("() => [document.querySelector('#of-desks .of-chr[data-code=\"CP\"]').__old || false, document.getElementById('of-drawer').open, document.getElementById('of-drawer').contains(document.activeElement)]")
            check("a live update while the drawer is open: the desk is rebuilt, the drawer and its focus stay", r == [False, True, True], r)
            check("  the drawer follows it", "Running Edit: …/drawer.py" in pg.evaluate(DRAWER_JS)["text"])
            pg.keyboard.press("Escape")
            until(pg, DRAWER_OFF)
            f = pg.evaluate(FOCUS_JS)
            check("  Escape: the focus is on the new CP node", f["code"] == "CP" and f["zone"] == "of-desks" and not f["old"] and f["connected"], f)

            # Pending lists what the card lists (sessionPending), and a needs-you session always says so
            pend_js = "() => { const p = document.querySelector('#of-drawer [data-sec=\"pending\"]'); return p ? p.innerText : ''; }"
            pg.click('#of-bench .of-chr[data-code="NEED"]')
            until(pg, DRAWER_ON, "NEED")
            t = pg.evaluate(pend_js)
            check("needs you with nothing to link: Pending says it waits in the session, never \"Nothing waits on you here.\"",
                  "Waiting for you in the session" in t and "Nothing waits on you here." not in t, t)
            pg.keyboard.press("Escape")
            pg.click('#of-bench .of-chr[data-code="GONE"]')
            until(pg, DRAWER_ON, "GONE")
            d, t = pg.evaluate(DRAWER_JS), pg.evaluate(pend_js)
            check("  a prompt whose decision is not on the board: listed as on the card (Permission: Bash, ?d=)",
                  "Permission: Bash" in t and "?d=d-1700000001-gone" in d["links"] and "Nothing waits on you here." not in t, (d["links"], t))
            pg.keyboard.press("Escape")
            pg.click('#of-bench .of-chr[data-code="STALE"]')
            until(pg, DRAWER_ON, "STALE")
            d, t = pg.evaluate(DRAWER_JS), pg.evaluate(pend_js)
            check("  a prompt whose decision went stale: the card's \"answer in the session\" note, no dead link",
                  "Answer in the session: the board can no longer press this prompt" in t and "?d=d-1700000002-stale" not in d["links"]
                  and "Nothing waits on you here." not in t, (d["links"], t))
            pg.click('#of-drawer [data-of-card]')
            pg.wait_for_function("(id) => { const p = document.getElementById(id); return !!p && p.getClientRects().length > 0; }", arg=panel_id("STALE"), timeout=5000)
            r = pg.evaluate("(id) => document.getElementById(id).textContent", panel_id("STALE"))
            check("  the card shows the same note", "Answer in the session: the board can no longer press this prompt" in r, r[-300:])
            # the prompt's ?d= has no card on the board: the focus goes back to the character (a notice,
            # or the chain drawer, which then returns there), never <body>
            pg.click('#of-bench .of-chr[data-code="GONE"]')
            until(pg, DRAWER_ON, "GONE")
            pg.evaluate("() => { for (const e of document.querySelectorAll('#office .of-chr')) e.__old = 1; }")
            pg.evaluate(REBUILD_JS)
            check("  (the GONE character was rebuilt meanwhile)", not pg.evaluate("() => document.querySelector('#of-bench .of-chr[data-code=\"GONE\"]').__old"))
            pg.click('#of-drawer a[href="?d=d-1700000001-gone"]')
            until(pg, "() => !document.getElementById('of-drawer').open && (document.getElementById('chain').open || !!document.querySelector('.toast'))")
            chain_open = pg.evaluate("() => document.getElementById('chain').open")
            if chain_open:
                pg.keyboard.press("Escape")
                until(pg, CHAIN_OFF)
            f = pg.evaluate(FOCUS_JS)
            check("  its ?d= with no card: the drawer closes and the focus is on the GONE character (chain open: %s)" % chain_open,
                  f["code"] == "GONE" and f["zone"] == "of-bench" and not pg.evaluate("() => document.getElementById('of-drawer').open || document.getElementById('chain').open"), f)

            # The chain drawer opened from the drawer's Trace link, then the drawer is rebuilt under it:
            # Escape still lands on the (new) Trace link
            pg.click('#of-desks .of-chr[data-code="WEB"]')
            until(pg, DRAWER_ON, "WEB")
            pg.click('#of-drawer a[href="?chain=d-1700000003-webq"]')
            pg.wait_for_function("() => document.getElementById('chain').open && document.getElementById('chain').contains(document.activeElement)", timeout=8000)
            pg.evaluate("() => { document.querySelector('#of-drawer a[href=\"?chain=d-1700000003-webq\"]').__old = 1; }")
            write_snap("Edit", web_title="Settings v2")
            pg.wait_for_function("() => document.getElementById('of-drawer').innerText.includes('Settings v2')", timeout=8000)
            r = pg.evaluate("() => [document.getElementById('chain').open, !!document.querySelector('#of-drawer a[href=\"?chain=d-1700000003-webq\"]').__old]")
            check("a drawer rebuilt while the chain is open over it (new nodes)", r == [True, False], r)
            pg.keyboard.press("Escape")
            until(pg, CHAIN_OFF)
            r = pg.evaluate("""() => { const a = document.activeElement; return [document.getElementById('chain').open, document.getElementById('of-drawer').open,
              a.getAttribute('href'), !!a.__old, a.isConnected]; }""")
            check("  Escape closes the chain and the focus is on the new Trace link", r == [False, True, "?chain=d-1700000003-webq", False, True], r)

            # The session goes away while its drawer is open (the focused link with it): the focus goes
            # to the heading, then Escape puts it in the room, never on <body>
            write_snap("Edit", web_title="Settings v2", web=False)
            pg.wait_for_function("() => document.getElementById('of-drawer').innerText.includes('This session is no longer on the board.')", timeout=8000)
            check("  the session is gone: the focus is on the drawer heading", pg.evaluate("() => document.activeElement.id") == "of-dr-title")
            pg.keyboard.press("Escape")
            until(pg, DRAWER_OFF)
            f = pg.evaluate(FOCUS_JS)
            check("  Escape: the opener is gone, the focus goes to a character in the room", bool(f["code"]) and f["code"] != "WEB" and f["connected"]
                  and not pg.evaluate("() => document.getElementById('of-drawer').open"), f)
            write_snap("Edit")
            pg.wait_for_function("() => !!document.querySelector('#of-desks .of-chr[data-code=\"WEB\"]')", timeout=8000)

            fleet("boss@example.com")
            write_snap("Read")
            pg.wait_for_function("() => (document.querySelector('#of-desks .of-chr[data-code=\"CP\"] .of-bubble') || {}).textContent === '🔎 Reading'", timeout=8000)
            pg.wait_for_timeout(300)
            pg.click('#of-desks .of-chr[data-code="CP"]')
            until(pg, DRAWER_ON, "CP")
            d = pg.evaluate(DRAWER_JS)
            check("a non-approver: the note, never what it says or the prompt", "Only approvers see what the session says." in d["text"]
                  and "Checking the office drawer now." not in pg.content() and "Ship the office drawer" not in pg.content(), d["text"])
            pg.close()
        finally:
            if srv:
                srv.terminate()
                try:
                    srv.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    srv.kill()
                    srv.wait()
            shutil.rmtree(tmp, ignore_errors=True)

        check("no page errors", not errors, errors)
        browser.close()
    print()
    print("passed: %d  failed: %d" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
