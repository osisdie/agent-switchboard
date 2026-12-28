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
dark-mode contrast, the element budget and the Artifact mirror (no card, no recent tools). The
surroundings: teammates by the desk (pane ∪ bg, busy from the pane only, +N past 4), subagent dots
(+N past 3), ⏳ waiting on teammates, the server room (+N past 6 lights), the meeting table (its ?c= /
?d= / ?chain= links) and talk lines (a fresh "→ <code>" in card.done; gone after 2 minutes on the
page clock; stale, malformed or unknown targets drawn nowhere). A real bin/board-serve on a
temporary BOARD_HOME covers the approver / non-approver views (bg labels other than a description
never reach a non-approver), a live (SSE) update and the element budget with every desk full.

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

# Around each desk (teammates, dots, +N, marks, its label), the racks, the meetings and the talk lines.
CREW_JS = """() => {
  const q = (s, r = document) => [...r.querySelectorAll(s)];
  const plus = (el) => el ? [el.textContent, el.getAttribute('aria-label')] : null;
  const desks = {};
  for (const d of q('#of-desks > .of-desk')) {
    const chr = d.querySelector('.of-chr[data-code]');
    desks[d.dataset.code] = { label: chr ? chr.getAttribute('aria-label') : '', marks: (d.querySelector('.of-marks') || {}).textContent || '',
      mates: q('.of-mate', d).map((m) => ({ name: m.dataset.name, busy: m.dataset.busy, label: m.getAttribute('aria-label'), tabindex: m.getAttribute('tabindex'),
        isChr: m.matches('.of-chr'), anim: m.classList.contains('of-st-working') ? 'work' : m.classList.contains('of-st-sleep') ? 'sleep' : '' })),
      matesMore: plus(d.querySelector('.of-mates > .of-plus')), dots: q('.of-dot', d).map((x) => ({ kind: x.dataset.ofDot, label: x.getAttribute('aria-label'), opacity: Number(getComputedStyle(x).opacity) })),
      dotsMore: plus(d.querySelector('.of-dots > .of-plus')) };
  }
  return { desks,
    racks: q('#of-racks .of-rack').map((r) => ({ code: r.dataset.code, label: r.getAttribute('aria-label'), more: (r.querySelector('.of-plus') || {}).textContent || '',
      leds: q('.of-led', r).map((l) => l.dataset.status + (l.classList.contains('of-dup') ? ' dup' : '')) })),
    meet: q('#of-meet .of-mtg').map((m) => ({ links: q('a', m).map((a) => a.getAttribute('href')), text: m.querySelector('.of-topic').textContent,
      seats: q('.of-mseat', m).map((x) => x.children[1].textContent + ' ' + x.children[2].textContent) })),
    talk: q('#of-talk g').map((g) => g.dataset.from + '>' + g.dataset.to), plane: q('#of-talk text').length };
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
  const own = (sel) => { const el = document.querySelector(sel); if (!el) return 0; const s = getComputedStyle(el); return pair(s.color, s.backgroundColor); };
  const plus = document.querySelector('#of-desks .of-mates > .of-plus');
  const p = plus ? Math.min(pair(getComputedStyle(plus).color, tile('--office-floor-a')), pair(getComputedStyle(plus).color, tile('--office-floor-b'))) : 0;
  probe.remove();
  return { chip: chip ? ratio(chip) : 0, badge: badge ? ratio(badge) : 0, gone: g, rack: own('#of-racks .of-rack'), seat: own('#of-meet .of-mseat'), plus: p,
    bg: getComputedStyle(document.body).backgroundColor };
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
        check("a usage limit goes to the break room", o["chars"]["DATA"]["area"] == "rest", o["chars"].get("DATA"))
        check("idle 26 min but waiting on its background agent: QA stays at its desk", o["chars"]["QA"]["area"] == "desk" and not desk["QA"]["chair"],
              (o["chars"].get("QA"), desk["QA"]))
        b = {c: v["bubble"] for c, v in o["chars"].items()}
        check("bubbles: permission with the tool name, question, plan",
              b["API"] == "🔑 Permission: Bash" and b["WEB"] == "❓ Waiting for you" and b["CP"] == "📜 Plan approval", b)
        check("bubbles: editing, talking to DOCS (a fresh → DOCS), usage limit, waiting on teammates",
              b["DOCS"] == "✏️ Editing" and b["OPS"] == "💬 → DOCS" and b["DATA"] == "⏳ Usage limit" and b["QA"] == "⏳ Waiting on teammates", b)
        check("never a tool summary in the office", not any(x in o["text"] for x in ("npm run migrate", "kubectl", "configuration.md", "upgrade-v2")), o["text"][:300])
        check("unread board messages put ✉️ on the desk", "✉️" in desk["DOCS"]["marks"] and "✉️" not in desk["CP"]["marks"], [(d["code"], d["marks"]) for d in o["desks"]])
        check("a pending production gate puts 🚩 on its desk", "🚩" in desk["OPS"]["marks"], desk["OPS"]["marks"])
        check("animation classes by state", "of-st-working" in o["chars"]["DOCS"]["anim"] and "of-st-needs" in o["chars"]["API"]["anim"]
              and "of-st-sleep" in o["chars"]["DATA"]["anim"], [o["chars"][c]["anim"] for c in ("DOCS", "API", "DATA")])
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

        print("demo: the surroundings (teammates, subagents, server room, meeting table, talk lines)")
        c = pg.evaluate(CREW_JS)
        ops = c["desks"]["OPS"]
        check("teammates sit by their lead's desk, past 4 a +N chip", [m["name"] for m in ops["mates"]] == ["probe", "renewer", "scanner", "notes"]
              and ops["matesMore"] == ["+1", "1 more teammate"], ops)
        busy = {m["name"]: (m["busy"], m["anim"]) for m in ops["mates"]}
        check("  busy only from the pane: renewer idles in its pane although its bg item runs",
              busy == {"probe": ("true", "work"), "renewer": ("false", "sleep"), "scanner": ("true", "work"), "notes": ("false", "sleep")}, busy)
        check("  DOCS: its two pane teammates", [(m["name"], m["busy"]) for m in c["desks"]["DOCS"]["mates"]] == [("writer", "true"), ("checker", "false")], c["desks"]["DOCS"]["mates"])
        check("  never tab stops; a label that opens the lead's drawer", all(m["tabindex"] == "-1" for m in ops["mates"])
              and ops["mates"][0]["label"] == "Teammate probe of OPS: working. Opens the drawer of OPS" and not any(m["isChr"] for m in ops["mates"]), ops["mates"][:1])
        check("subagents: dots on the desk, bright in progress, half for background, past 3 a +N",
              [x["kind"] for x in ops["dots"]] == ["fg", "fg", "bg"] and ops["dotsMore"] == ["+1", "1 more subagent"]
              and ops["dots"][0]["label"] == "Subagent: Find the hosts that use each certificate" and ops["dots"][2]["label"].startswith("background agent: ")
              and ops["dots"][2]["opacity"] < 1 <= ops["dots"][0]["opacity"], ops["dots"])
        check("  QA's background agent: one half-bright dot", [x["kind"] for x in c["desks"]["QA"]["dots"]] == ["bg"], c["desks"]["QA"])
        check("⏳ a lead that is done waits on its background agent (desk and label)", "⏳" in c["desks"]["QA"]["marks"] and "waiting on teammates" in c["desks"]["QA"]["label"]
              and "⏳" not in ops["marks"], (c["desks"]["QA"], ops["marks"]))
        check("  the desk label counts what is around it", "5 teammates · 4 subagents · 2 in the server room" in ops["label"], ops["label"])
        check("the server room: a rack per session, by fleet order, with its lights", [r["code"] for r in c["racks"]] == ["API", "CP", "OPS"]
              and [x for r in c["racks"] for x in r["leds"]] == ["running dup", "running dup", "scheduled", "scheduled"], c["racks"])
        check("  each rack says what runs (kind, status, label)", c["racks"][2]["label"] == "Rack OPS: session cron, scheduled: check certificate expiry and report; durable cron, scheduled: weekly cost report",
              c["racks"][2]["label"])
        check("  teammates and agents never go to the server room", not any("teammate" in r["label"] or "agent" in r["label"] or "workflow" in r["label"] for r in c["racks"]), c["racks"])
        check("the meeting table: the pending consensus and the open advice", [m["links"] for m in c["meet"]] == [
              ["?demo=1&c=c-2-demo", "?demo=1&chain=c-2-demo"], ["?demo=1&d=d-5-demo", "?demo=1&chain=d-5-demo"], ["?demo=1&d=d-6-demo", "?demo=1&chain=d-6-demo"]], c["meet"])
        check("  a head per participant with its vote or stance (★ recommends, as in the chain)", c["meet"][0]["seats"] == ["API ✅", "WEB ✅", "QA ⏳"] and c["meet"][1]["seats"] == ["WEB ★", "API ⏳", "QA ✅"]
              and c["meet"][2]["seats"] == ["DATA ★", "OPS ⏳", "API ❌"], c["meet"])
        check("  the text the Consensus and Decisions sections show", "Bump the shared test fixture to v2" in c["meet"][0]["text"]
              and "Committee advice: Release the certificate rotation to production?" in c["meet"][2]["text"], c["meet"])
        check("a talk line from OPS to DOCS (a fresh → DOCS), with a paper plane", c["talk"] == ["OPS>DOCS"] and c["plane"] == 1, c["talk"])
        check("  the room never scrolls sideways with it", pg.evaluate(OVERFLOW_JS)["out"] == [], pg.evaluate(OVERFLOW_JS))
        pg.click('#of-desks .of-mate[data-name="renewer"]')
        until(pg, DRAWER_ON, "OPS")
        d = pg.evaluate(DRAWER_JS)
        check("clicking a teammate opens its lead's drawer", d["open"] and d["code"] == "OPS", d["code"])
        check("  the drawer lists teammates (state from the pane; bg only: unknown), subagents and the server room",
              all(x in d["text"] for x in ("probe · working · Probe every ingress host", "renewer · idle · Renew the staging certificates",
                                           "auditor · state unknown · Audit who can read the certificate secrets", "Subagent: Draft the rotation runbook",
                                           "workflow: Certificate rollout dry run · in the background", "Server room: 2 scheduled")), d["text"])
        check("  in order after Doing", d["secs"] == ["doing", "crew", "done", "pending"], d["secs"])
        pg.keyboard.press("Escape")
        until(pg, DRAWER_OFF)
        f = pg.evaluate(FOCUS_JS)
        check("  Escape: the focus goes to OPS's own character", f["code"] == "OPS" and f["zone"] == "of-desks", f)
        pg.click('#of-desks .of-dot[data-of-lead="QA"]', force=True)   # it floats: never "stable"
        until(pg, DRAWER_ON, "QA")
        d = pg.evaluate(DRAWER_JS)
        check("clicking a dot opens its lead's drawer; ⏳ waiting on teammates there", d["code"] == "QA" and "Waiting on teammates" in d["text"]
              and "background agent: Re-run the flaky upload test 20 times" in d["text"], d["text"])
        pg.keyboard.press("Escape")
        until(pg, DRAWER_OFF)
        pg.click('#of-meet a[href="?demo=1&c=c-2-demo"]')
        until(pg, "() => { const c = document.getElementById('cons-c-2-demo'), b = c && c.getBoundingClientRect(); return !!b && b.bottom > 0 && b.top < innerHeight; }")
        r = pg.evaluate("() => [location.search, (() => { const b = document.getElementById('cons-c-2-demo').getBoundingClientRect(); return b.bottom > 0 && b.top < innerHeight; })()]")
        check("a meeting's ?c= link shows the consensus card on this page", r == ["?demo=1", True], r)
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.click('#of-meet a[href="?demo=1&chain=d-6-demo"]')
        until(pg, CHAIN_ON, "d-6-demo")
        check("  its ⛓ Trace opens the chain", pg.evaluate("() => document.getElementById('chain').open && document.getElementById('chain-id').textContent") == "d-6-demo")
        pg.keyboard.press("Escape")
        until(pg, CHAIN_OFF)
        check("  Escape: back on that link", pg.evaluate("() => document.activeElement.getAttribute('href')") == "?demo=1&chain=d-6-demo")
        # the office scrolled out of view while the chain was open: Escape brings that link back on screen
        pg.click('#of-meet a[href="?demo=1&chain=d-6-demo"]')
        until(pg, CHAIN_ON, "d-6-demo")
        pg.evaluate("() => window.scrollTo(0, 0)")
        pg.focus("#chain-close")
        pg.keyboard.press("Escape")
        until(pg, CHAIN_OFF)
        r = pg.evaluate("""() => { const a = document.activeElement, b = a.getBoundingClientRect();
          return [a.getAttribute('href'), b.bottom > 0 && b.top < innerHeight]; }""")
        check("  the office out of view: Escape focuses that link and brings it on screen", r == ["?demo=1&chain=d-6-demo", True], r)
        # the office folded while the chain was open: the section heading, never <body>
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        pg.click('#of-meet a[href="?demo=1&chain=d-6-demo"]')
        until(pg, CHAIN_ON, "d-6-demo")
        pg.evaluate("() => document.querySelector('#office .sec-fold').click()")
        until(pg, "() => document.getElementById('office').classList.contains('sec-folded')")
        pg.focus("#chain-close")
        pg.keyboard.press("Escape")
        until(pg, CHAIN_OFF)
        check("  the office folded: Escape focuses the Office heading", pg.evaluate("() => document.activeElement.id") == "h-office", pg.evaluate("() => document.activeElement.outerHTML.slice(0, 80)"))
        pg.evaluate("() => document.querySelector('#office .sec-fold').click()")
        until(pg, "() => !document.getElementById('office').classList.contains('sec-folded') && document.querySelectorAll('#of-meet a').length > 0")
        pg.evaluate("() => document.getElementById('office').scrollIntoView({ block: 'start' })")
        until(pg, "() => document.querySelectorAll('#of-talk g').length === 1")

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
        check("  sections in order", d["secs"] == ["doing", "crew", "done", "pending"], d["secs"])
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
        check("dark: rack labels, meeting seats and the +N chip on the floor at least 4.5:1", c["rack"] >= 4.5 and c["seat"] >= 4.5 and c["plus"] >= 4.5, c)
        pg.emulate_media(color_scheme="light")
        c = pg.evaluate(CONTRAST_JS)
        check("light: chip and badge at least 4.5:1", c["chip"] >= 4.5 and c["badge"] >= 4.5, c)
        check("light: the → 🛎 / → 🛋 text on the floor tiles is at least 4.5:1", c["gone"] >= 4.5, c)
        check("light: rack labels, meeting seats and the +N chip on the floor at least 4.5:1", c["rack"] >= 4.5 and c["seat"] >= 4.5 and c["plus"] >= 4.5, c)
        check("motion: the characters animate when allowed", pg.evaluate(RUNNING_JS) > 0, pg.evaluate(RUNNING_JS))
        pg.close()

        print("reduced motion")
        pg = new_page(reduced_motion="reduce")
        open_office(pg)
        check("no running animation in the office", pg.evaluate(RUNNING_JS) == 0, pg.evaluate(RUNNING_JS))
        pg.close()

        print("the 30 s clock")
        pg = new_page("window.__ofT0 = Date.now();")
        pg.clock.install()
        open_office(pg)
        before = pg.evaluate("() => document.querySelector('#of-bench .of-chr[data-code=\"API\"] .of-min').textContent")
        pg.evaluate("() => { for (const e of document.querySelectorAll('#of-bench .of-chr')) e.__keep = 1; }")
        talk_js = "() => [[...document.querySelectorAll('#of-talk g')].map((g) => g.dataset.from + '>' + g.dataset.to), document.querySelector('#of-desks .of-chr[data-code=\"OPS\"] .of-bubble').textContent]"
        until(pg, "() => document.querySelectorAll('#of-talk g').length === 1")
        # The demo's → DOCS is 75 s old when the demo starts (at or after T0, when the page began), so
        # it expires within [T0 + 45 s, ref + 45 s]; the 30 s clock ticks at T0 + 30 s and next at or
        # after T0 + 60 s. P1 = T0 + 42 s: still drawn. P2 = ref + 46 s: past the expiry, before the
        # next tick, so only the expiry timer (ofTalkTimer) can have taken it away.
        t_ref, t_0 = pg.evaluate("() => [Date.now(), window.__ofT0]")
        t0 = pg.evaluate(talk_js)
        pg.clock.fast_forward(t_0 + 42000 - pg.evaluate("() => Date.now()"))
        until(pg, "() => document.querySelectorAll('#of-talk g').length === 1")
        t1 = pg.evaluate(talk_js)
        check("talk line: drawn while the → DOCS is under 2 minutes old (75 s, then about 117 s)", t0 == [["OPS>DOCS"], "💬 → DOCS"] and t1 == t0, (t0, t1))
        check("  (the page started under 12 s before the reference, so the next tick is after P2)", t_ref - t_0 < 12000, t_ref - t_0)
        pg.clock.run_for(t_ref + 46000 - pg.evaluate("() => Date.now()"))
        until(pg, "() => document.querySelectorAll('#of-talk g').length === 0", timeout=2000)
        t2 = pg.evaluate(talk_js)
        check("  gone just past 2 minutes, between two 30 s ticks (the expiry timer); the bubble is the tool again", t2 == [[], "⚙️ Running a command"], t2)
        pg.clock.fast_forward(t_ref + 5 * 60000 - pg.evaluate("() => Date.now()"))
        until(pg, "() => document.querySelector('#of-bench .of-chr[data-code=\"API\"] .of-min').textContent === '9 min'")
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
              and f["floor"] == ["Waiting bench (needs you)", "Desks", "Break room (usage limit · long idle)", "Offline",
                                  "Meeting table (consensus · committee)", "Server room (background work)"], f)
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
        for code, sel in (("API", "#of-bench"), ("DOCS", "#of-desks"), ("MOBILE", "#of-desks"), ("OPS", "#of-desks")):
            pg.click('%s .of-chr[data-code="%s"]' % (sel, code))
            until(pg, DRAWER_ON, code)
            texts = pg.evaluate(TEXTS_JS)
            left = sorted({t for t in texts for k, rx in en_res if rx.match(t)})
            check("  the %s drawer: no English UI string left" % code, not left and pg.evaluate(DRAWER_JS)["code"] == code, left[:20])
        d = pg.evaluate(DRAWER_JS)
        check("  the drawer's own words in Chinese", "打開 session 卡片" in d["text"] and "關閉" in d["text"], d["text"][-120:])
        pg.close()

        print("demo variant: a test run, just finished, a production gate on the bench, stale and malformed talk")
        # A copy of the page whose demo differs in three places (the demo itself stays as other
        # tests know it): OPS runs a test, CP is done a minute ago with no message, and the
        # production gate is API's.
        src = open(PAGE_FILE, encoding="utf-8").read()
        for a, b in (("summary: 'kubectl -n staging get certificates'", "summary: 'npm test -- certs'"),
                     ("{ code: 'CP', about: 'build and deploy pipeline', aliases: ['CP', 'pipeline'], state: 'needs-you'",
                      "{ code: 'CP', about: 'build and deploy pipeline', aliases: ['CP', 'pipeline'], state: 'done'"),
                     ("{ id: 'd-6-demo', kind: 'question', from: 'OPS'", "{ id: 'd-6-demo', kind: 'question', from: 'API'"),
                     ("{ code: 'QA', kind: 'agent', id: 'a9f1', label: 'Re-run the flaky upload test 20 times', detail: 'general-purpose', status: 'running'",
                      "{ code: 'QA', kind: 'agent', id: 'a9f1', label: 'Re-run the flaky upload test 20 times', detail: 'general-purpose', status: 'stale'"),
                     ("{ tool: 'SendMessage', summary: '→ DOCS', ms: 4, ok: true, at: now - 1.25 * min }",
                      "{ tool: 'SendMessage', summary: '→ DOCS', ms: 4, ok: true, at: now - 3 * min }, { tool: 'SendMessage', summary: 'to DOCS', ms: 4, ok: true, at: now - 0.5 * min }, "
                      "{ tool: 'SendMessage', summary: '→ DOCS; and more', ms: 4, ok: true, at: now - 0.5 * min }")):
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
            check("💤 long idle with nothing running (QA's agent went stale): the break room", b.get("QA") == ("rest", "💤 Idle"), b.get("QA"))
            check("🚩 a production gate wins on the bench", b.get("API") == ("bench", "🚩 Production gate"), b.get("API"))
            check("  the summary still never shows", "npm test" not in o["text"], o["text"][:200])
            check("no talk line for a → DOCS over 2 minutes old, nor for summaries in another shape",
                  pg.evaluate("() => document.querySelectorAll('#of-talk g').length") == 0 and "💬" not in o["text"], o["text"][:200])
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
                                                   {"tool": "Edit", "summary": "…/a.py", "ms": 100, "ok": True, "at": now - 400000},
                                                   {"tool": "CronCreate", "summary": "every hour: the secret cron prompt", "ms": 5, "ok": True, "at": now - 350000},
                                                   {"tool": "SendMessage", "summary": "\u2192 WEB", "ms": 5, "ok": True, "at": now - 300000},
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

        print("board-serve: the surroundings (talk lines, busy from the pane, bg labels per viewer, +N racks)")
        tmp = tempfile.mkdtemp(prefix="switchboard-office-crew.")
        srv = None
        try:
            home, cfg, sess = (os.path.join(tmp, x) for x in ("home", "config", "sessions"))
            for x in (home, cfg, sess):
                os.makedirs(x)
            port = free_port()

            def fleet2(approver):
                with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
                    fh.write("approvers: [%s]\nserve:\n  enabled: true\n  port: %d\n" % (approver, port))

            fleet2("local")
            now = int(time.time() * 1000)

            def row(i, code, state, title="Work"):
                return {"code": code, "aliases": [code], "name": code, "pid": 100 + i, "session_id": "s-" + code.lower(), "tmux": None, "tmux_pane": None,
                        "status": "busy" if state == "working" else "idle", "state": state, "pending": None, "remote_url": None, "updated_at": now,
                        "title": title, "repo": "demo-repo", "branch": "main", "last_event": "PreToolUse" if state == "working" else "Stop",
                        "notification_type": None, "recent": [{"tool": "Edit", "summary": "…/x.py"}] if state == "working" else []}

            def bgi(code, kind, iid, label, src, status="running"):
                return {"code": code, "kind": kind, "id": iid, "label": label, "label_src": src, "detail": "secret-detail " + iid, "status": status,
                        "started_at": now - 60000, "source": "tool"}

            bg_items = ([bgi("LEAD", "shell", "b0", "Watch the deploy", "description"), bgi("LEAD", "cron", "c1", "secret-cron-prompt", "prompt", "stale")]
                        + [bgi("LEAD", "shell", "b%d" % n, "secret-cmd-label-%d" % n, "command") for n in range(1, 6)]
                        + [bgi("LEAD", "teammate", "dev@crew", "dev", "name"), bgi("LEAD", "teammate", "helper@crew", "Help with the docs", "description"),
                           bgi("PEER", "agent", "a1", "secret-agent-prompt", "prompt"), bgi("PEER", "workflow", "w1", "Nightly dry run", "description"),
                           bgi("LONG", "agent", "a9", "Long check", "description")])

            def write_snap2(lead_title="Lead"):
                rows = [row(0, "LEAD", "done", lead_title), row(1, "WAIT", "done"), row(2, "TALK1", "working"), row(3, "TALK2", "working"),
                        row(4, "TALK3", "working"), row(5, "PEER", "working"), row(6, "TALK4", "working"), row(7, "LONG", "done"), row(8, "IDLE", "done")]
                with open(os.path.join(home, "snapshot.json.tmp"), "w", encoding="utf-8") as fh:
                    json.dump({"generated_at": now, "sessions": rows, "decisions": [], "tasks": [], "bg": {"items": bg_items, "groups": []}}, fh)
                os.replace(os.path.join(home, "snapshot.json.tmp"), os.path.join(home, "snapshot.json"))

            def done(*xs):
                return [{"tool": "SendMessage", "summary": x, "ms": 3, "ok": True, "at": at} for x, at in xs]

            write_snap2()
            mtg = "d-1700000009-mtg"
            os.makedirs(os.path.join(home, "decisions"))
            os.makedirs(os.path.join(home, "advice"))
            with open(os.path.join(home, "owner-away"), "w", encoding="utf-8") as fh:
                json.dump({"since": now - 600000, "by": "LEAD", "said": "out"}, fh)

            def write_mtg(status):
                with open(os.path.join(home, "decisions", mtg + ".json"), "w", encoding="utf-8") as fh:
                    json.dump(dict({"id": mtg, "kind": "question", "from": "LEAD", "question": "Ship the crew view?", "options": ["yes", "no"],
                                    "status": status, "created_at": now - 60000}, **({"answer": "yes", "answered_by": "local", "answered_at": now} if status == "answered" else {})), fh)

            write_mtg("pending")
            with open(os.path.join(home, "advice", mtg + ".json"), "w", encoding="utf-8") as fh:
                json.dump({"decision_id": mtg, "from": "WAIT", "participants": ["WAIT"], "recommendation": "Ship it.", "status": "open",
                           "stances": [{"by": "WAIT", "stance": "recommend", "at": now - 50000}, {"by": "PEER", "stance": "object", "at": now - 40000}],
                           "away": {"since": now - 600000}, "created_at": now - 50000, "updated_at": now - 40000}, fh)
            with open(os.path.join(home, "cards.json"), "w", encoding="utf-8") as fh:
                json.dump({"sessions": {
                    "LEAD": {"state_since": now - 60000, "teammates": [{"name": "dev", "title": "Card fields", "busy": False, "idle": False, "idle_s": 30, "rss_mb": 300}], "done": []},
                    "WAIT": {"state_since": now - 60000, "teammates": [{"name": "w1", "title": "Tests", "busy": True, "idle": False, "idle_s": 1, "rss_mb": 300}], "done": []},
                    "TALK1": {"state_since": now - 60000, "teammates": [], "done": done(("\u2192 PEER", now - 30000))},
                    "TALK2": {"state_since": now - 60000, "teammates": [], "done": done(("\u2192 PEER", now - 180000))},
                    "TALK3": {"state_since": now - 60000, "teammates": [], "done": done(("\u2192 PEER; rm -rf /", now - 10000), ("to PEER", now - 10000),
                                                                                        ("\u2192 " + "P" * 65, now - 10000))},
                    "TALK4": {"state_since": now - 60000, "teammates": [], "done": done(("\u2192 NOBODY", now - 10000))},
                    "LONG": {"state_since": now - 20 * 60000, "teammates": [], "done": []},
                    "IDLE": {"state_since": now - 20 * 60000, "teammates": [], "done": []},
                    "PEER": {"state_since": now - 60000, "teammates": [], "done": []}}}, fh)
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
            pg.clock.install()
            open_office(pg, "http://127.0.0.1:%d/" % port)
            until(pg, "() => document.querySelectorAll('#of-talk g').length > 0 && document.querySelectorAll('#of-racks .of-rack').length > 0")
            c = pg.evaluate(CREW_JS)
            check("talk lines: only the fresh, well-formed → <code> to a session on the board (TALK1 → PEER)", c["talk"] == ["TALK1>PEER"], c["talk"])
            b = {k: v["bubble"] for k, v in pg.evaluate(OFFICE_JS)["chars"].items()}
            check("  stale, malformed or too long: no 💬", b.get("TALK1") == "💬 → PEER" and all(b.get(k) == "✏️ Editing" for k in ("TALK2", "TALK3")), b)
            check("  a target that is not on the board: the bubble says so, no line", b.get("TALK4") == "💬 → NOBODY" and not any(x.startswith("TALK4>") for x in c["talk"]), b)
            lead = c["desks"]["LEAD"]
            check("busy only from the pane: dev idles (its bg item runs), helper is only in bg (unknown, neutral)",
                  [(m["name"], m["busy"], m["anim"]) for m in lead["mates"]] == [("dev", "false", "sleep"), ("helper", "null", "")], lead["mates"])
            check("  a running bg teammate is not \"waiting on teammates\": LEAD just finished", b.get("LEAD") == "☕ Just finished" and "⏳" not in lead["marks"], (b.get("LEAD"), lead["marks"]))
            o = pg.evaluate(OFFICE_JS)["chars"]
            check("done for 20 minutes with a running bg agent: LONG stays at its desk with ⏳ (never 💤)",
                  (o.get("LONG") or {}).get("area") == "desk" and b.get("LONG") == "⏳ Waiting on teammates" and "⏳" in c["desks"]["LONG"]["marks"], (o.get("LONG"), c["desks"].get("LONG")))
            check("  done for 20 minutes with nothing running: IDLE is in the break room", (o.get("IDLE") or {}).get("area") == "rest" and b.get("IDLE") == "💤 Idle", o.get("IDLE"))
            check("  a busy teammate pane is: ⏳ for WAIT", b.get("WAIT") == "⏳ Waiting on teammates" and "⏳" in c["desks"]["WAIT"]["marks"], (b.get("WAIT"), c["desks"]["WAIT"]["marks"]))
            rack = next((r for r in c["racks"] if r["code"] == "LEAD"), None)
            check("a rack lights 6 items, then +N; stale is grey", rack is not None and len(rack["leds"]) == 6 and rack["more"] == "+1"
                  and rack["leds"][:3] == ["running", "stale", "running"], rack)
            check("  an approver sees every label (as in Background work)", rack is not None and "secret-cmd-label-1" in rack["label"] and "Watch the deploy" in rack["label"], rack)
            check("  and the background agent's label on its dot", any(x["label"] == "background agent: secret-agent-prompt" for x in c["desks"]["PEER"]["dots"]), c["desks"]["PEER"]["dots"])
            check("  never the command or prompt (detail)", "secret-detail" not in pg.evaluate("() => document.getElementById('office').outerHTML"))
            pg.clock.fast_forward(100000)
            until(pg, "() => document.querySelectorAll('#of-talk g').length === 0")
            c2 = pg.evaluate(CREW_JS)
            check("  the TALK1 line is gone once 2 minutes old (the page clock moved on)", c2["talk"] == [], c2["talk"])

            # The meeting ends while its chain is open (opened from the meeting table): Escape still
            # puts the focus in the office, never on <body>
            m = [x for x in c2["meet"] if "Ship the crew view?" in x["text"]]
            check("open advice at the meeting table, someone who weighed in seated too", len(m) == 1 and m[0]["seats"] == ["WAIT ★", "PEER ❌"]
                  and m[0]["links"] == ["?d=" + mtg, "?chain=" + mtg], m)
            pg.click('#of-meet a[href="?chain=%s"]' % mtg)
            until(pg, CHAIN_ON, mtg, timeout=8000)
            write_mtg("answered")
            until(pg, "() => !document.querySelector('#of-meet .of-mtg')", timeout=8000)
            r = pg.evaluate("() => [document.getElementById('chain').open, document.querySelectorAll('#of-meet .of-mtg').length]")
            check("  (answered: the meeting is gone while the chain is open)", r == [True, 0], r)
            pg.keyboard.press("Escape")
            until(pg, CHAIN_OFF)
            r = pg.evaluate("""() => { const a = document.activeElement; return [a.tagName, !!a.closest('#office'), a.dataset.code || a.id || '']; }""")
            check("  Escape: the focus lands in the office (the room's tab stop or the 📜 link), not <body>", r[0] != "BODY" and r[1] and r[2] != "", r)

            fleet2("boss@example.com")
            write_snap2("Lead v2")
            pg.wait_for_function("() => !document.getElementById('office').outerHTML.includes('secret-cmd-label')", timeout=8000)
            c = pg.evaluate(CREW_JS)
            html = pg.content()
            rack = next((r for r in c["racks"] if r["code"] == "LEAD"), None)
            check("a non-approver: no bg label other than a description, anywhere on the page",
                  not any(x in html for x in ("secret-cmd-label", "secret-cron-prompt", "secret-agent-prompt", "secret-detail")), [x for x in ("secret-cmd-label", "secret-cron-prompt", "secret-agent-prompt") if x in html])
            check("  the description stays on its rack; the others say (no description), as Background work does", rack is not None
                  and "background shell, running: Watch the deploy; session cron, stale (not confirmed for a day): (no description); background shell, running: (no description)" in rack["label"], rack)
            check("  dots: the agent without its label, the workflow's description", sorted(x["label"] for x in c["desks"]["PEER"]["dots"]) == ["background agent: (no description)", "workflow: Nightly dry run"],
                  c["desks"]["PEER"]["dots"])
            check("  teammates still by name (bg ids are public), busy still from the pane", [(m["name"], m["busy"]) for m in c["desks"]["LEAD"]["mates"]] == [("dev", "false"), ("helper", "null")],
                  c["desks"]["LEAD"]["mates"])
            pg.click('#of-desks .of-chr[data-code="LEAD"]')
            until(pg, DRAWER_ON, "LEAD")
            d = pg.evaluate(DRAWER_JS)
            check("  the drawer: teammates and the server room counts, no hidden label", "dev · idle · Card fields" in d["text"] and "helper · state unknown · Help with the docs" in d["text"]
                  and "Server room: 6 running · 1 stale (not confirmed for a day)" in d["text"] and "secret" not in d["text"], d["text"])
            pg.keyboard.press("Escape")
            until(pg, DRAWER_OFF)

            # The element budget at scale: 8 sessions, every desk full (5 teammates, 2 Agent calls and
            # 3 background agents, 8 shells): the caps hold it under 1500 in the room and the floor list.
            codes = ["API", "WEB", "OPS", "QA", "DOCS", "DATA", "MOBILE", "CP"]
            rows = []
            for i, code in enumerate(codes):
                r = row(i, code, "working")
                r["recent"] = [{"tool": "Agent", "summary": "Look into part %d" % n} for n in range(2)] + [{"tool": "Edit", "summary": "…/x.py"}]
                rows.append(r)
            bg_items = [bgi(code, kind, "%s%d" % (kind[0], n), "Item %d" % n, "description") for code in codes for kind, k in (("agent", 3), ("shell", 8)) for n in range(k)]
            with open(os.path.join(home, "cards.json"), "w", encoding="utf-8") as fh:
                json.dump({"sessions": {code: {"state_since": now - 60000, "done": [], "teammates": [
                    {"name": "t%d" % n, "title": "Part %d" % n, "busy": n % 2 == 0, "idle": False, "idle_s": 1, "rss_mb": 200} for n in range(5)]} for code in codes}}, fh)
            with open(os.path.join(home, "snapshot.json.tmp"), "w", encoding="utf-8") as fh:
                json.dump({"generated_at": now, "sessions": rows, "decisions": [], "tasks": [], "bg": {"items": bg_items, "groups": []}}, fh)
            os.replace(os.path.join(home, "snapshot.json.tmp"), os.path.join(home, "snapshot.json"))
            until(pg, "() => document.querySelectorAll('#of-desks .of-mate').length === 32 && document.querySelectorAll('#of-racks .of-rack').length === 8", timeout=10000)
            r = pg.evaluate("""() => ({ mates: document.querySelectorAll('#of-desks .of-mate').length, dots: document.querySelectorAll('#of-desks .of-dot').length,
              plus: document.querySelectorAll('#office .of-plus').length, leds: document.querySelectorAll('#of-racks .of-led').length, count: document.querySelectorAll('#office *').length })""")
            check("at scale: 4 teammates, 3 dots and 6 lights per session, the rest as +N", r["mates"] == 32 and r["dots"] == 24 and r["leds"] == 48 and r["plus"] == 24, r)
            check("  the element budget at 1280 px with every desk full: under 1500", r["count"] < 1500, r["count"])
            pg.set_viewport_size({"width": 390, "height": 860})
            until(pg, "() => document.querySelectorAll('#of-floor .of-chr').length === 8")
            r = pg.evaluate("() => [document.querySelectorAll('#office *').length, document.querySelectorAll('#of-desks *').length]")
            check("  and at 390 px (the floor list): under 1500, the room not drawn", r[0] < 1500 and r[1] == 0, r)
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
