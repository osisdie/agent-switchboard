#!/usr/bin/env python3
"""tests/test_page_reload.py — optional headless check of the header's reload button
(artifact/board.html): an installed app (a home-screen PWA) has no reload control of its own.
  - present at 320, 360, 430 and 480px (phone; 430/480 also in zh-TW; the Sections badge shown) and
    1440px (desktop), light and dark: a 44px circle, on top
    (not covered), inside the viewport, overlapping no other header or section-bar item, adding no
    width, no horizontal scroll (at 1280px without the web fonts the header itself overflows a
    little, button or not, so the desktop check runs at 1440px). At the top of the page it sits
    under the profile button on a desktop and in the section bar's row on a phone;
  - always in reach: scrolled far down it stays in the sticky section bar's row, at its right end,
    and its question opens in view there; on a desktop, scrolled through the Deck, it stays at the
    top right and covers none of the Deck's controls;
  - Tab reaches it after the header's controls and before the Deck (not first on the page);
  - labelled through tr(): "Reload" / "重新載入";
  - a click reloads the page; with unsent text (the message box) it asks first, in the page
    (no window.confirm): Cancel keeps the page and the text, Reload reloads.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0. CI does not run it.

  python3 tests/test_page_reload.py [-v]

PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell.
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PAGE = "file://" + os.path.join(REPO, "artifact", "board.html") + "?demo=1"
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
            print("       " + str(detail)[:400])


GEOM_JS = """() => {
  const b = document.getElementById('reload-btn'); if (!b) return null;
  const r = b.getBoundingClientRect();
  const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  const box = (el) => { const x = el.getBoundingClientRect(); return { l: x.left, t: x.top, r: x.right, b: x.bottom }; };
  const hit = (a, c) => a.l < c.r && c.l < a.r && a.t < c.b && c.t < a.b;
  const me = box(b);
  // the header's items only where the header is (scrolled away, the page slides under the sticky bars)
  // the Deck's controls slide under the top right as you scroll: it must not cover them anywhere
  const sel = '.secnav-in > button, .secnav-in > .nav-row, #rm-banner > *, .deck-head > button, #deck-grid button, #deck-grid a, #deck-grid [tabindex], .dsec'
    + (scrollY > 0 ? '' : ', .mast .brand-row > *, .mast .brand > p, .mast .meters > *, #acct-btn');
  const others = [...document.querySelectorAll(sel)]
    .filter((el) => el.offsetParent !== null && el.getBoundingClientRect().width > 0);
  const holder = document.getElementById('reload'); holder.style.display = 'none';
  const swWithout = document.documentElement.scrollWidth; holder.style.display = '';
  const acct = document.getElementById('acct-btn').getBoundingClientRect();
  const row = document.querySelector('.secnav-in').getBoundingClientRect();
  // nothing in the header or the section bar reaches past the viewport's right edge
  const past = [...document.querySelectorAll('.mast *, .secnav-in > *, #reload *')].filter((el) => el.offsetParent !== null
    && el.getBoundingClientRect().right > innerWidth + 0.5).map((el) => el.id || el.className);
  return { w: r.width, h: r.height, swWithout, sameColumn: Math.abs(r.right - acct.right) < 2, underAcct: r.top >= acct.bottom,
    inRow: r.top >= row.top - 0.5 && r.bottom <= row.bottom + 0.5 && Math.abs(r.right - row.right) < 2,
    inView: r.left >= 0 && r.right <= window.innerWidth && r.top >= 0 && r.bottom <= window.innerHeight,
    onTop: !!at && (at === b || b.contains(at)), label: b.getAttribute('aria-label'), title: b.getAttribute('title'),
    overlaps: others.filter((el) => hit(me, box(el))).map((el) => el.id || el.className),
    past, wide: document.documentElement.scrollWidth > innerWidth, bg: getComputedStyle(b).backgroundColor,
    fg: getComputedStyle(b).color, rect: [r.left, r.top, r.right, r.bottom], row: [row.left, row.top, row.right, row.bottom], sw: document.documentElement.scrollWidth };
}"""
FAR_JS = """(y) => { document.documentElement.style.scrollBehavior = 'auto'; scrollTo(0, y); return scrollY; }"""
# the section bar's "needs you" badge at its widest likely count
BADGE_JS = """() => { const n = document.getElementById('nav-toggle-n'); n.hidden = false; n.textContent = '88'; return true; }"""
# Tab order (the page has no positive tabindex, so it is the DOM order of what can take focus):
# where Reload falls between the header, the Deck and the section bar
TAB_JS = """() => {
  const sel = 'a[href], button, input, select, textarea, [tabindex]';
  const all = [...document.querySelectorAll(sel)].filter((el) => el.tabIndex >= 0 && el.offsetParent !== null && !el.disabled);
  const where = (el) => el.id === 'reload-btn' ? 'reload' : el.closest('.mast') ? 'header' : el.closest('#deck') ? 'deck' : el.closest('#secnav') ? 'secnav' : 'other';
  const seq = []; for (const el of all) { const w = where(el); if (seq[seq.length - 1] !== w) seq.push(w); }
  return { seq: seq.slice(0, 4), positive: [...document.querySelectorAll('[tabindex]')].filter((el) => el.tabIndex > 0).length };
}"""
# well inside the sections (the section bar stuck at the top), and the very bottom
DEEP_JS = """() => document.getElementById('decisions').getBoundingClientRect().top + scrollY + 400"""


def main():
    errors = []
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True, executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
            print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
            return 0

        def new_page(width, scheme="light", lang=None):
            ctx = browser.new_context(viewport={"width": width, "height": 800}, color_scheme=scheme)
            if lang:
                ctx.add_init_script("try { localStorage.setItem('switchboard.lang', %r); } catch (e) {}" % lang)
            ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
            ctx.route("https://fonts.gstatic.com/**", lambda r: r.fulfill(status=404, body=""))
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.on("dialog", lambda d: (errors.append("a browser dialog: " + d.message), d.dismiss()))
            pg.goto(PAGE)
            pg.wait_for_selector("#reload-btn")
            pg.wait_for_function("() => document.querySelector('.secnav') && document.fonts.status === 'loaded'")
            pg.wait_for_timeout(800)   # the demo data renders after load
            return pg

        print("layout:")
        for width, scheme, lang in [(w, sc, None) for w in (320, 360, 430, 480, 1440) for sc in ("light", "dark")] + [(430, "light", "zh-TW"), (480, "light", "zh-TW")]:
            if True:  # one page per layout
                pg = new_page(width, scheme, lang)
                pg.evaluate(BADGE_JS)
                g = pg.evaluate(GEOM_JS)
                name = "%dpx %s%s" % (width, scheme, " " + lang if lang else "")
                place = (g["sameColumn"] and g["underAcct"]) if width > 860 else g["inRow"]
                check(name + ": a 44px button " + ("under the profile button" if width > 860 else "in the section bar's row")
                      + ", on top", g and g["w"] >= 44 and g["h"] >= 44 and place and g["onTop"], g)
                # 320px: some decision cards of the demo data are wider than the screen, with or without
                # this button; there the check is that the header and section bar stay inside it
                wide_ok = (lambda g: not g["past"]) if width < 360 else (lambda g: not g["past"] and not g["wide"])
                check(name + ": overlaps no header item, adds no width", g and not g["overlaps"] and g["sw"] == g["swWithout"], g)
                check(name + ": in view, no horizontal scroll", g["inView"] and wide_ok(g), g)
                check(name + ": icon visible on its background", g and g["fg"] != g["bg"], g)
                if width > 860:
                    # between the header and the section bar (the Deck): it stays at the top right and
                    # covers none of the Deck's controls as they slide under it
                    end = pg.evaluate("() => document.getElementById('secnav').getBoundingClientRect().top + scrollY")
                    bad = []
                    for y in range(60, int(end) + 1, 30):
                        at = pg.evaluate(FAR_JS, y)
                        pg.wait_for_timeout(40)
                        g = pg.evaluate(GEOM_JS)
                        if not (g["onTop"] and g["inView"] and g["sameColumn"] and not g["overlaps"]):
                            bad.append((at, g["overlaps"], g["rect"], g["onTop"]))
                    check("%s scrolled through the Deck: at the top right, on top, covering no control" % name, not bad, bad[:3])
                # scrolled far down: still there, at the right end of the sticky section bar's row
                for y in (pg.evaluate(DEEP_JS), 100000):
                    at = pg.evaluate(FAR_JS, y)
                    pg.wait_for_timeout(150)
                    g = pg.evaluate(GEOM_JS)
                    sub = "%s scrolled to %d" % (name, at)
                    check(sub + ": in the section bar's row, on top, in view", g and at > 0 and g["inRow"] and g["onTop"] and g["inView"], g)
                    check(sub + ": overlaps nothing, adds no width, no horizontal scroll", g and not g["overlaps"]
                          and g["sw"] == g["swWithout"] and wide_ok(g), g)
                pg.evaluate("() => { document.getElementById('msg-input').value = 'x'; }")   # unsent text: Reload asks first
                pg.click("#reload-btn")
                pg.wait_for_timeout(200)
                ask = pg.evaluate("""() => { const r = document.getElementById('reload-ask').getBoundingClientRect();
                  return { shown: !document.getElementById('reload-ask').hidden, focus: document.activeElement && document.activeElement.id,
                    inView: r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight }; }""")
                check(name + " scrolled: its question opens in view", ask == {"shown": True, "focus": "reload-no", "inView": True}, ask)
                pg.keyboard.press("Escape")
                check(name + " scrolled: Escape closes it, focus back on the button", pg.evaluate(
                    "() => document.getElementById('reload-ask').hidden && document.activeElement.id === 'reload-btn'"))
                pg.context.close()

        print("tab order:")
        for width in (360, 1440):
            pg = new_page(width)
            t = pg.evaluate(TAB_JS)
            check("%dpx: the header's controls, then Reload, then the Deck, then the section bar" % width,
                  t == {"seq": ["header", "reload", "deck", "secnav"], "positive": 0}, t)
            pg.context.close()

        print("labels:")
        pg = new_page(360)
        g = pg.evaluate(GEOM_JS)
        check("aria-label and title 'Reload'", g["label"] == "Reload" and g["title"] == "Reload", g)
        pg.context.close()
        pg = new_page(360, lang="zh-TW")
        g = pg.evaluate(GEOM_JS)
        check("zh-TW: '重新載入'", g["label"] == "重新載入" and g["title"] == "重新載入", g)
        pg.context.close()

        print("reload:")
        pg = new_page(360)
        pg.evaluate("() => { window.__mark = 1; }")
        with pg.expect_navigation(timeout=5000):
            pg.click("#reload-btn")
        pg.wait_for_selector("#reload-btn")
        check("a click reloads the page", pg.evaluate("() => window.__mark === undefined"))
        pg.evaluate("() => { window.__mark = 1; }")
        pg.fill("#msg-input", "half-written note")
        pg.click("#reload-btn")
        pg.wait_for_timeout(300)
        ask = pg.evaluate("""() => ({ shown: !document.getElementById('reload-ask').hidden, mark: window.__mark,
          expanded: document.getElementById('reload-btn').getAttribute('aria-expanded'),
          focus: document.activeElement && document.activeElement.id,
          wide: document.documentElement.scrollWidth > window.innerWidth })""")
        check("unsent text: asks in the page first, nothing reloaded", ask == {"shown": True, "mark": 1, "expanded": "true", "focus": "reload-no", "wide": False}, ask)
        pg.click("#reload-no")
        kept = pg.evaluate("() => ({ hidden: document.getElementById('reload-ask').hidden, mark: window.__mark, text: document.getElementById('msg-input').value })")
        check("Cancel keeps the page and the text", kept == {"hidden": True, "mark": 1, "text": "half-written note"}, kept)
        pg.click("#reload-btn")
        pg.keyboard.press("Escape")
        check("Escape closes the question", pg.evaluate("() => document.getElementById('reload-ask').hidden"))
        pg.click("#reload-btn")
        with pg.expect_navigation(timeout=5000):
            pg.click("#reload-yes")
        pg.wait_for_selector("#reload-btn")
        check("Reload in the question reloads", pg.evaluate("() => window.__mark === undefined"))
        pg.context.close()

        check("no page errors, no browser dialogs", not errors, errors)
        browser.close()
    print()
    print("passed: %d  failed: %d" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
