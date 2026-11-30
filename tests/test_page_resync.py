#!/usr/bin/env python3
"""tests/test_page_resync.py — optional headless check that the self-hosted board (board-serve's
local mode) catches up when you come back to it (artifact/board.html, localAdapter resync()).

A tab the browser froze, or a laptop that slept, can leave the update stream open but silent
(board-serve's keepalives are SSE comments, which the page never sees): the page kept showing a
decision that had been answered meanwhile. Coming back to the page now fetches /api/state again.
  - a stalled stream + a decision answered meanwhile: visibilitychange → visible removes it;
    focus does not fetch while the page is hidden;
  - unsent text (a decision's answer box, the message box) survives the catch-up;
  - after a long time away (hidden, frozen, asleep) or with the stream not open, a fresh stream
    replaces the old one: exactly one stays open, and a late frame from a replaced one is ignored;
  - focus, visibilitychange, pageshow (back/forward cache) and online firing together fetch once;
  - pageshow from the back/forward cache catches up too;
  - demo mode never fetches.

The page is served on a stub origin with board-serve's local-mode meta tag; /api/state is answered
from a dict the test changes, and EventSource is a stand-in the test drives (no real server).

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0. CI does not run it.

  python3 tests/test_page_resync.py [-v]

PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell.
"""
import copy
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PAGE_FILE = os.path.join(REPO, "artifact", "board.html")
ORIGIN = "http://board.test"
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


# A stand-in EventSource the test drives, a clock it can move forward (time away), and a
# visibilityState it can set: the page reads all three from the window.
INIT_JS = """(() => {
  window.__es = [];
  class FakeES {
    constructor(url) { this.url = url; this.readyState = 1; this.l = {}; window.__es.push(this); }
    addEventListener(t, f) { (this.l[t] = this.l[t] || []).push(f); }
    close() { this.readyState = 2; }
    emit(t, data) { for (const f of this.l[t] || []) f({ data: JSON.stringify(data) }); }
  }
  FakeES.CONNECTING = 0; FakeES.OPEN = 1; FakeES.CLOSED = 2;
  window.EventSource = FakeES;
  const now = Date.now.bind(Date); window.__skew = 0; Date.now = () => now() + window.__skew;
  window.__vis = 'visible';
  Object.defineProperty(Document.prototype, 'visibilityState', { configurable: true, get: () => window.__vis });
  Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get: () => window.__vis === 'hidden' });
  window.__stateFetches = 0;
  const f = window.fetch.bind(window);
  window.fetch = (u, i) => { if (String(u).includes('/api/state')) window.__stateFetches++; return f(u, i); };
})();"""

LEAVE_JS = "(ms) => { window.__vis = 'hidden'; document.dispatchEvent(new Event('visibilitychange')); window.__skew += ms; }"
BACK_JS = "() => { window.__vis = 'visible'; document.dispatchEvent(new Event('visibilitychange')); }"
ES_JS = "() => ({ all: window.__es.length, open: window.__es.filter((e) => e.readyState !== 2).length })"


def wait(pg, js, timeout=5000):
    """wait_for_function that reports instead of raising: the check after it says what was wrong"""
    try:
        pg.wait_for_function(js, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001 - a timeout is a failed check, not a crash
        return False


def decision(i, status="pending"):
    d = {"id": "d-%d" % i, "kind": "question", "from": "CP", "question": "Question number %d?" % i,
         "options": [], "status": status, "answer": None, "created_at": int(time.time() * 1000) - i * 60000}
    if status != "pending":
        d.update(answer="yes", answered_by="local", answered_at=int(time.time() * 1000))
    return d


def base_state():
    return {"sessions": [{"code": "CP", "state": "needs-you", "status": "busy"}],
            "decisions": [decision(1), decision(2)], "messages": [], "tasks": [], "approvals": [],
            "me": "local", "writable": True, "can_message": True, "approver": True, "owner": True}


def main():
    with open(PAGE_FILE, encoding="utf-8") as fh:
        html = '<!doctype html>\n<meta charset="utf-8"><meta name="board-mode" content="local">\n' + fh.read()
    state = {"v": base_state()}
    errors = []
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True, executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
            print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
            return 0

        def handle(route):
            url = route.request.url
            path = url[len(ORIGIN):].split("?")[0]
            if path in ("/", "/index.html"):
                return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            if path == "/api/state":
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(state["v"]))
            return route.fulfill(status=404, content_type="application/json", body='{"error": "not_found"}')

        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        ctx.add_init_script(INIT_JS)
        ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
        ctx.route("https://fonts.gstatic.com/**", lambda r: r.fulfill(status=404, body=""))
        ctx.route(ORIGIN + "/**", handle)
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(ORIGIN + "/")
        pg.wait_for_selector("#ans-d-1")
        pg.wait_for_selector("#ans-d-2")
        open_ids = lambda: pg.evaluate("() => [...document.querySelectorAll('#dec-list input[id^=\"ans-\"]')].map((e) => e.id.slice(4)).sort()")
        fetches = lambda: pg.evaluate("() => window.__stateFetches")

        print("first load:")
        pg.wait_for_timeout(300)
        check("one /api/state, one open stream", fetches() == 1 and pg.evaluate(ES_JS) == {"all": 1, "open": 1}, (fetches(), pg.evaluate(ES_JS)))
        pg.evaluate("() => window.dispatchEvent(new Event('focus'))")
        pg.wait_for_timeout(200)
        check("a focus right at open does not fetch again", fetches() == 1, fetches())

        print("stalled stream, answered meanwhile:")
        pg.fill("#ans-d-2", "half an answer")
        pg.fill("#msg-input", "half a note")
        st = base_state()
        st["decisions"][0] = decision(1, "relayed")
        state["v"] = st
        pg.evaluate(LEAVE_JS, 5000)          # a short time away: the stream stays
        pg.evaluate("() => window.dispatchEvent(new Event('focus'))")
        pg.wait_for_timeout(300)
        check("hidden: the stale decision is still shown, focus does not fetch", open_ids() == ["d-1", "d-2"] and fetches() == 1, (open_ids(), fetches()))
        pg.evaluate(BACK_JS)
        pg.evaluate("() => window.dispatchEvent(new Event('focus'))")   # often fires with it
        wait(pg, "() => !document.getElementById('ans-d-1')")
        check("visible again: refetched, the answered decision is gone", open_ids() == ["d-2"], open_ids())
        check("  focus + visibilitychange together: one fetch", fetches() == 2, fetches())
        check("  a short time away keeps the open stream", pg.evaluate(ES_JS) == {"all": 1, "open": 1}, pg.evaluate(ES_JS))
        kept = pg.evaluate("() => [document.getElementById('ans-d-2').value, document.getElementById('msg-input').value]")
        check("  unsent text kept (answer box, message box)", kept == ["half an answer", "half a note"], kept)

        print("long time away (frozen / asleep):")
        pg.evaluate(LEAVE_JS, 120000)
        pg.evaluate(BACK_JS)
        wait(pg, "() => window.__stateFetches === 3")
        es = pg.evaluate(ES_JS)
        check("a fresh stream replaces the old one: exactly one open", es == {"all": 2, "open": 1}, es)
        stale = base_state()   # a late frame from the replaced stream: d-1 pending again
        pg.evaluate("(s) => window.__es[0].emit('state', s)", stale)
        pg.wait_for_timeout(200)
        check("  a late frame from the replaced stream is ignored", open_ids() == ["d-2"], open_ids())
        cur = copy.deepcopy(state["v"])
        cur["decisions"].append(decision(3))
        pg.evaluate("(s) => window.__es[window.__es.length - 1].emit('state', s)", cur)
        wait(pg, "() => !!document.getElementById('ans-d-3')")
        check("  the new stream's frames apply", open_ids() == ["d-2", "d-3"], open_ids())
        state["v"] = cur

        print("stream not open:")
        pg.evaluate("() => { window.__es[window.__es.length - 1].readyState = 0; window.__skew += 3000; }")
        pg.evaluate("() => window.dispatchEvent(new Event('focus'))")
        pg.wait_for_timeout(300)
        es = pg.evaluate(ES_JS)
        check("focus with the stream reconnecting: a fresh one, one open", es == {"all": 3, "open": 1}, es)

        print("many resume events at once:")
        pg.evaluate("() => { window.__skew += 3000; }")
        before = fetches()
        pg.evaluate("""() => { for (let i = 0; i < 5; i++) {
            window.dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange'));
            window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); window.dispatchEvent(new Event('online')); } }""")
        pg.wait_for_timeout(400)
        es = pg.evaluate(ES_JS)
        check("one fetch, one new stream, exactly one open", fetches() == before + 1 and es == {"all": 4, "open": 1}, (fetches() - before, es))

        print("back/forward cache:")
        st = copy.deepcopy(state["v"])
        st["decisions"] = [d if d["id"] != "d-3" else decision(3, "relayed") for d in st["decisions"]]
        state["v"] = st
        pg.evaluate("() => { window.__skew += 3000; window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); }")
        wait(pg, "() => !document.getElementById('ans-d-3')")
        es = pg.evaluate(ES_JS)
        check("pageshow (persisted): caught up, a fresh stream, one open", open_ids() == ["d-2"] and es == {"all": 5, "open": 1}, (open_ids(), es))
        kept = pg.evaluate("() => [document.getElementById('ans-d-2').value, document.getElementById('msg-input').value]")
        check("  unsent text still kept", kept == ["half an answer", "half a note"], kept)
        ctx.close()

        print("demo mode:")
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        ctx.add_init_script(INIT_JS)
        ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
        ctx.route("https://fonts.gstatic.com/**", lambda r: r.fulfill(status=404, body=""))
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto("file://" + PAGE_FILE + "?demo=1")
        pg.wait_for_timeout(800)
        pg.evaluate(LEAVE_JS, 120000)
        pg.evaluate(BACK_JS)
        pg.evaluate("""() => { window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('online'));
            window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); }""")
        pg.wait_for_timeout(300)
        check("no fetch, no stream", pg.evaluate("() => window.__stateFetches") == 0 and pg.evaluate(ES_JS) == {"all": 0, "open": 0},
              (pg.evaluate("() => window.__stateFetches"), pg.evaluate(ES_JS)))
        ctx.close()

        check("no page errors", not errors, errors)
        browser.close()
    print()
    print("passed: %d  failed: %d" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
