#!/usr/bin/env python3
"""tests/test_page_resync.py — optional headless check that the self-hosted board (board-serve's
local mode) catches up when you come back to it (artifact/board.html, localAdapter resync()).

A tab the browser froze, or a laptop that slept, can leave the update stream open but silent
(board-serve's keepalives are SSE comments, which the page never sees): the page kept showing a
decision that had been answered meanwhile. Coming back to the page now catches up:
  - a short time away with the stream open: visibilitychange → visible fetches /api/state, and the
    answered decision is gone; focus does not fetch while the page is hidden; focus and
    visibilitychange together fetch once; unsent text (an answer box, the message box) is kept;
  - a failed fetch (network down) does not hold off the next try: a focus right after fetches
    again, and `online` right after opens a fresh stream that catches up;
  - after a long time away (hidden, or a late timer tick after sleep), with the stream not open or
    closed, on `online` and on pageshow from the back/forward cache: a fresh stream replaces the
    old one (its first frame is the full state, so no fetch beside it); exactly one stays open; a
    late frame from a replaced stream is ignored; many resume events at once open one stream
    (and fetch at most once);
  - a fetched snapshot that answers after a newer stream frame is dropped;
  - "Preview with demo data" after a failed start closes the stream; resume events then neither
    fetch nor open one.

The page is served on a stub origin with board-serve's local-mode meta tag; /api/state is answered
from a dict the test changes, and EventSource is a stand-in the test drives (like board-serve, a new
one sends the full state first). No real server.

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


# A stand-in EventSource the test drives (a new one sends the full state first, as board-serve does:
# fetched from /__first_frame, which the test answers), a clock it can move forward (time away), and
# a visibilityState it can set: the page reads all three from the window.
INIT_JS = """(() => {
  window.__es = [];
  class FakeES {
    constructor(url) {
      this.url = url; this.readyState = 1; this.l = {}; window.__es.push(this);
      fetch('/__first_frame').then((r) => (r.ok ? r.json() : null)).then((s) => { if (s && this.readyState !== 2) this.emit('state', s); }, () => {});
    }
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
FIRE_JS = "(ev) => window.dispatchEvent(ev === 'pageshow' ? new PageTransitionEvent('pageshow', { persisted: true }) : new Event(ev))"
SKEW_JS = "(ms) => { window.__skew += ms; }"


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


def state_with(*pending, answered=()):
    return {"sessions": [{"code": "CP", "state": "needs-you", "status": "busy"}],
            "decisions": [decision(i) for i in pending] + [decision(i, "relayed") for i in answered],
            "messages": [], "tasks": [], "approvals": [],
            "me": "local", "writable": True, "can_message": True, "approver": True, "owner": True}


def shown(i):
    return "() => !!document.getElementById('ans-d-%d')" % i


def gone(i):
    return "() => !document.getElementById('ans-d-%d')" % i


def main():
    with open(PAGE_FILE, encoding="utf-8") as fh:
        html = '<!doctype html>\n<meta charset="utf-8"><meta name="board-mode" content="local">\n' + fh.read()
    srv = {"state": state_with(1, 2), "down": False, "hold": False, "held": []}
    errors = []
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True, executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
            print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
            return 0

        def handle(route):
            path = route.request.url[len(ORIGIN):].split("?")[0]
            if path in ("/", "/index.html"):
                return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
            if path in ("/api/state", "/__first_frame"):
                if srv["down"]:
                    return route.abort("internetdisconnected") if path == "/api/state" else route.fulfill(status=503, body="")
                if path == "/api/state" and srv["hold"]:
                    srv["held"].append((route, json.dumps(srv["state"])))   # answered later, by the test
                    return None
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(srv["state"]))
            return route.fulfill(status=404, content_type="application/json", body='{"error": "not_found"}')

        def new_page():
            ctx = browser.new_context(viewport={"width": 1280, "height": 900})
            ctx.add_init_script(INIT_JS)
            ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
            ctx.route("https://fonts.gstatic.com/**", lambda r: r.fulfill(status=404, body=""))
            ctx.route(ORIGIN + "/**", handle)
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(ORIGIN + "/")
            return pg

        pg = new_page()
        wait(pg, shown(2))
        open_ids = lambda: pg.evaluate("() => [...document.querySelectorAll('#dec-list input[id^=\"ans-\"]')].map((e) => e.id.slice(4)).sort()")
        fetches = lambda: pg.evaluate("() => window.__stateFetches")
        es = lambda: pg.evaluate(ES_JS)

        print("first load:")
        pg.wait_for_timeout(300)
        check("one /api/state, one open stream", fetches() == 1 and es() == {"all": 1, "open": 1}, (fetches(), es()))
        pg.evaluate(FIRE_JS, "focus")
        pg.wait_for_timeout(200)
        check("a focus right at open does not fetch again", fetches() == 1, fetches())

        print("stalled stream, answered meanwhile (a short time away):")
        pg.fill("#ans-d-2", "half an answer")
        pg.fill("#msg-input", "half a note")
        drafts = lambda: pg.evaluate("() => [document.getElementById('ans-d-2').value, document.getElementById('msg-input').value]")
        srv["state"] = state_with(2, answered=(1,))
        pg.evaluate(LEAVE_JS, 5000)
        pg.evaluate(FIRE_JS, "focus")
        pg.wait_for_timeout(300)
        check("hidden: the stale decision is still shown, focus does not fetch", open_ids() == ["d-1", "d-2"] and fetches() == 1, (open_ids(), fetches()))
        pg.evaluate(BACK_JS)
        pg.evaluate(FIRE_JS, "focus")   # often fires with it
        wait(pg, gone(1))
        check("visible again: refetched, the answered decision is gone", open_ids() == ["d-2"], open_ids())
        check("  focus + visibilitychange together: one fetch", fetches() == 2, fetches())
        check("  the open stream is kept", es() == {"all": 1, "open": 1}, es())
        check("  unsent text kept (answer box, message box)", drafts() == ["half an answer", "half a note"], drafts())

        print("a failed fetch (network down):")
        srv["down"] = True
        pg.evaluate(SKEW_JS, 3000)
        pg.evaluate(LEAVE_JS, 1000)
        pg.evaluate(BACK_JS)
        wait(pg, "() => window.__stateFetches === 3")
        pg.wait_for_timeout(200)
        srv["down"] = False
        srv["state"] = state_with(2, 3, answered=(1,))
        pg.evaluate(FIRE_JS, "focus")   # within RESYNC_GAP_MS of the failure
        wait(pg, shown(3))
        check("a focus right after fetches again and catches up", fetches() == 4 and open_ids() == ["d-2", "d-3"], (fetches(), open_ids()))
        srv["down"] = True
        pg.evaluate(SKEW_JS, 3000)
        pg.evaluate(LEAVE_JS, 1000)
        pg.evaluate(BACK_JS)
        wait(pg, "() => window.__stateFetches === 5")
        pg.wait_for_timeout(200)
        srv["down"] = False
        srv["state"] = state_with(2, answered=(1, 3))
        pg.evaluate(FIRE_JS, "online")   # within RESYNC_GAP_MS of the failure
        wait(pg, gone(3))
        check("online right after: a fresh stream catches up, one open, no fetch beside it",
              open_ids() == ["d-2"] and es() == {"all": 2, "open": 1} and fetches() == 5, (open_ids(), es(), fetches()))

        print("long time away (frozen / asleep):")
        srv["state"] = state_with(2, 4, answered=(1, 3))
        pg.evaluate(LEAVE_JS, 120000)
        pg.evaluate(BACK_JS)
        wait(pg, shown(4))
        check("a fresh stream catches up: exactly one open, no fetch beside it",
              open_ids() == ["d-2", "d-4"] and es() == {"all": 3, "open": 1} and fetches() == 5, (open_ids(), es(), fetches()))
        pg.evaluate("(s) => window.__es[1].emit('state', s)", state_with(1, 2, 3, 4))
        pg.wait_for_timeout(200)
        check("  a late frame from a replaced stream is ignored", open_ids() == ["d-2", "d-4"], open_ids())
        srv["state"] = state_with(2, answered=(1, 3, 4))
        pg.evaluate("(s) => window.__es[window.__es.length - 1].emit('state', s)", srv["state"])
        wait(pg, gone(4))
        check("  the current stream's frames apply", open_ids() == ["d-2"], open_ids())
        check("  unsent text still kept", drafts() == ["half an answer", "half a note"], drafts())

        print("stream not open:")
        pg.evaluate("() => { window.__es[window.__es.length - 1].readyState = 0; window.__skew += 3000; }")
        pg.evaluate(FIRE_JS, "focus")
        pg.wait_for_timeout(300)
        check("reconnecting: focus opens a fresh one, one open", es() == {"all": 4, "open": 1}, es())
        pg.evaluate("() => { window.__es[window.__es.length - 1].readyState = 2; }")   # closed right after it opened
        pg.evaluate(FIRE_JS, "focus")
        pg.wait_for_timeout(300)
        check("closed: a fresh one at once, even moments after the last", es() == {"all": 5, "open": 1}, es())

        print("many resume events at once:")
        pg.evaluate(SKEW_JS, 3000)
        before = fetches()
        pg.evaluate("""() => { for (let i = 0; i < 5; i++) {
            window.dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange'));
            window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); window.dispatchEvent(new Event('online')); } }""")
        pg.wait_for_timeout(400)
        # the first focus may fetch before pageshow / online open the fresh stream; that answer is then dropped
        check("one fresh stream, at most one fetch, exactly one open", fetches() - before <= 1 and es() == {"all": 6, "open": 1}, (fetches() - before, es()))
        pg.wait_for_timeout(300)
        before = fetches()

        print("a late timer tick (asleep with the page shown):")
        srv["state"] = state_with(2, 5, answered=(1, 3, 4))
        pg.evaluate(SKEW_JS, 60000)
        wait(pg, shown(5), timeout=8000)   # the next 5 s tick sees the gap
        check("the tick catches up through a fresh stream, one open, no fetch",
              open_ids() == ["d-2", "d-5"] and es() == {"all": 7, "open": 1} and fetches() == before, (open_ids(), es(), fetches() - before))

        print("online on its own:")
        srv["state"] = state_with(2, answered=(1, 3, 4, 5))
        pg.evaluate(SKEW_JS, 3000)
        pg.evaluate(FIRE_JS, "online")
        wait(pg, gone(5))
        check("a fresh stream catches up, one open", open_ids() == ["d-2"] and es() == {"all": 8, "open": 1}, (open_ids(), es()))

        print("back/forward cache:")
        srv["state"] = state_with(2, 6, answered=(1, 3, 4, 5))
        pg.evaluate(SKEW_JS, 3000)
        pg.evaluate(FIRE_JS, "pageshow")
        wait(pg, shown(6))
        check("pageshow (persisted): a fresh stream catches up, one open", open_ids() == ["d-2", "d-6"] and es() == {"all": 9, "open": 1}, (open_ids(), es()))
        check("  unsent text still kept", drafts() == ["half an answer", "half a note"], drafts())

        print("a snapshot older than a stream frame:")
        srv["hold"] = True
        srv["state"] = state_with(2, 6, 7, answered=(1, 3, 4, 5))   # what the held fetch will answer
        pg.evaluate(SKEW_JS, 3000)
        pg.evaluate(LEAVE_JS, 1000)
        pg.evaluate(BACK_JS)
        wait(pg, "() => window.__stateFetches === %d" % (before + 1))
        newer = state_with(2, answered=(1, 3, 4, 5, 6, 7))
        pg.evaluate("(s) => window.__es[window.__es.length - 1].emit('state', s)", newer)
        wait(pg, gone(6))
        srv["hold"] = False
        for route, body in srv["held"]:
            route.fulfill(status=200, content_type="application/json", body=body)
        srv["held"] = []
        pg.wait_for_timeout(400)
        check("the fetch that answers after a newer frame is dropped", open_ids() == ["d-2"], open_ids())
        srv["state"] = newer
        pg.context.close()

        print("demo preview after a failed start:")
        srv["down"] = True
        pg = new_page()
        fetches = lambda: pg.evaluate("() => window.__stateFetches")
        es = lambda: pg.evaluate(ES_JS)
        ok = wait(pg, "() => [...document.querySelectorAll('#banners button')].some((b) => b.textContent === 'Preview with demo data')")
        check("the board server did not answer: the demo preview is offered", ok)
        if ok:
            pg.locator("#banners button", has_text="Preview with demo data").click()
            pg.wait_for_timeout(300)
            before, esb = fetches(), es()
            check("  the preview closes the stream", esb == {"all": 1, "open": 0}, esb)
            srv["down"] = False
            pg.evaluate(LEAVE_JS, 120000)
            pg.evaluate(BACK_JS)
            for ev in ("focus", "online", "pageshow"):
                pg.evaluate(SKEW_JS, 3000)
                pg.evaluate(FIRE_JS, ev)
            pg.evaluate(SKEW_JS, 60000)
            pg.wait_for_timeout(5600)   # a tick too
            check("  resume events then neither fetch nor open a stream", fetches() == before and es() == esb, (fetches() - before, es()))
            check("  still the demo", pg.evaluate("() => !document.getElementById('demo-tag').hidden"))
        pg.context.close()
        srv["down"] = False

        check("no page errors", not errors, errors)
        browser.close()
    print()
    print("passed: %d  failed: %d" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
