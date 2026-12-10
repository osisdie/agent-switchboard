#!/usr/bin/env python3
"""tests/test_page_done_tickets.py — optional headless check of the "Done tickets" section in
artifact/board.html at phone width (390 px):

  - demo: the section and its nav entry, rows newest first, the away banner and the badge, the
    "Only while away" filter, 繁體中文 + dark, no horizontal overflow;
  - a real bin/board-serve: a plain viewer (not an approver or release manager) sees the list
    with titles; the KEY links to the server's ticket link (a placeholder template in fleet.yaml),
    a recorded url beside it, an origin-only url never; `board ticket done` from a terminal shows up without a reload; the last away
    period (board away on / off) gives the banner and the filter (?away=last); Load more pages;
  - the claude.ai Artifact: a note that the list lives on the self-hosted board, no rows.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0, so it never blocks anyone. CI does not run it.

  python3 tests/test_page_done_tickets.py [-v]

PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell when the one
playwright expects is not installed. Never touches ~/.agent-switchboard.
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PAGE = "file://" + os.path.join(REPO, "artifact", "board.html")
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


VIEW_JS = """() => {
  const q = (s) => document.querySelector(s);
  const vis = (el) => !!el && !el.closest('[hidden]');
  return {
    section: vis(q('#done-tickets')), nav: vis(q('#nav-dt-li')),
    badge: vis(q('#nav-dt')) ? q('#nav-dt').textContent : null,
    banner: vis(q('#dt-away')) ? q('#dt-away-text').textContent : null,
    note: vis(q('#dt-note')) ? q('#dt-note').textContent : null,
    empty: vis(q('#dt-empty')) ? q('#dt-empty').textContent : null,
    keys: [...document.querySelectorAll('#dt-list .dt-row .dt-key')].map((e) => e.textContent),
    hrefs: Object.fromEntries([...document.querySelectorAll('#dt-list .dt-row')].map((r) => [r.querySelector('.dt-key').textContent,
      [r.querySelector('a.dt-key') ? r.querySelector('a.dt-key').getAttribute('href') : null,
       r.querySelector('a.dt-url') ? r.querySelector('a.dt-url').getAttribute('href') : null]])),
    titles: [...document.querySelectorAll('#dt-list .dt-title')].map((e) => e.textContent),
    marks: document.querySelectorAll('#dt-list .dt-mark').length,
    more: vis(q('#dt-more')),
    heading: q('#h-done-tickets').textContent,
    overflow: document.scrollingElement.scrollWidth > innerWidth + 1,
    rowOverflow: [...document.querySelectorAll('#dt-list .dt-row')].some((r) => r.scrollWidth > r.clientWidth + 1),
    bg: q('.dt-row') ? getComputedStyle(q('.dt-row')).backgroundColor : null,
  };
}"""

# The claude.ai viewer stand-in (as in test_page_tickets.py): an empty board.
CLAUDE_STUB = """(() => {
  const snap = (docs) => ({ docs, metadata: { fromCache: false } });
  const query = () => { const q = { orderBy: () => q, limit: () => q,
    onSnapshot(cb) { setTimeout(() => cb(snap([])), 0); return () => {}; } }; return q; };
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


TICKET_TPL = "https://tracker.example.com/tasks?task={key}"   # placeholder: the operator's own goes in fleet.yaml
MR = "https://code.example.com/group/app/-/merge_requests/1"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def serve(tmp):
    """A board-serve on a fresh BOARD_HOME where `local` is neither approver nor release manager."""
    home, cfg, sess = (os.path.join(tmp, x) for x in ("home", "config", "sessions"))
    for d in (home, cfg, sess):
        os.makedirs(d)
    port = free_port()
    with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write("approvers: [owner@example.com]\nrelease_managers: [rm@example.com]\nserve:\n  enabled: true\n"
                 "  port: %d\nsessions:\n  - code: API\n    cwd: /w\n  - code: WEB\n    cwd: /w\n" % port
                 + "releases:\n  links:\n    ticket: \"%s\"\n  ticket_prefixes: [WEB]\n" % TICKET_TPL)
    env = dict(os.environ, BOARD_HOME=home, BOARD_CONFIG_DIR=cfg, CLAUDE_SESSIONS_DIR=sess,
               CLAUDE_JSON=os.path.join(home, "no-claude.json"), ALERT_DESKTOP="0")
    for k in list(env):
        if k.startswith(("SLACK_", "SMTP_", "LINE_", "AWS_", "BOARD_PUBLIC_URL", "BOARD_NOW_MS", "BOARD_MOCK")):
            env.pop(k)
    subprocess.run([os.path.join(REPO, "bin", "board-collect"), "--once", "--no-notify"],
                   env=env, check=True, stdout=subprocess.DEVNULL)
    proc = subprocess.Popen([os.path.join(REPO, "bin", "board-serve"), "--quiet"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, "http://127.0.0.1:%d" % port, home, env


def board(env, *args):
    return subprocess.run([os.path.join(REPO, "bin", "board")] + list(args), env=env, capture_output=True,
                          text=True, timeout=60)


def main():
    tmp = tempfile.mkdtemp(prefix="switchboard-page-done.")
    srv = None
    try:
        with sync_playwright() as p:
            exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
            try:
                browser = p.chromium.launch(headless=True, executable_path=exe)
            except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
                print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
                return 0
            ctx = browser.new_context(viewport={"width": 390, "height": 800}, color_scheme="light")
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 4" not in m.text else None)
            view = lambda: page.evaluate(VIEW_JS)  # noqa: E731

            print("demo (phone width):")
            page.goto(PAGE + "?demo=1")
            page.wait_for_timeout(700)
            v = view()
            check("demo: section and nav entry", v["section"] and v["nav"], v)
            check("demo: newest first", v["keys"] == ["DEMO-7", "demo:DEMO-3", "DEMO-6", "demo:DEMO-5"], v["keys"])
            check("demo: titles", v["titles"][0] == "Fix the flaky upload test", v["titles"])
            check("demo: KEY links to the ticket link, a recorded url beside it",
                  v["hrefs"].get("DEMO-7") == ["#demo-ticket-7", "#demo-merge-request-7"], v["hrefs"])
            check("demo: ticket link only", v["hrefs"].get("demo:DEMO-3") == ["#demo-ticket-3", None], v["hrefs"])
            check("demo: no link: plain KEY", v["hrefs"].get("DEMO-6") == [None, None], v["hrefs"])
            check("demo: no ticket link: the KEY links to the url", v["hrefs"].get("demo:DEMO-5") == ["#demo-ticket-5", None], v["hrefs"])
            check("demo: away banner counts 2", v["banner"] and "2 tickets done" in v["banner"], v["banner"])
            check("demo: badge 2", v["badge"] == "2", v["badge"])
            check("demo: rows in the window marked", v["marks"] == 2, v["marks"])
            check("demo: note", v["note"] and "board ticket done" in v["note"], v["note"])
            check("demo: no overflow", not v["overflow"] and not v["rowOverflow"], v)
            light_bg = v["bg"]
            page.check("#dt-only")
            page.wait_for_timeout(150)
            check("demo: only while away", view()["keys"] == ["DEMO-7", "demo:DEMO-3"], view()["keys"])
            page.uncheck("#dt-only")
            page.wait_for_timeout(150)
            check("demo: filter off again", len(view()["keys"]) == 4)

            print("demo in 繁體中文, dark:")
            zh = ctx.new_page()
            zh.add_init_script("try { localStorage.setItem('switchboard.lang', 'zh-TW'); localStorage.setItem('switchboard.theme', 'dark'); } catch (e) {}")
            zh.on("pageerror", lambda e: errors.append(str(e)))
            zh.goto(PAGE + "?demo=1")
            zh.wait_for_timeout(600)
            vz = zh.evaluate(VIEW_JS)
            check("zh-TW: heading", vz["heading"] == "已完成的工單", vz["heading"])
            check("zh-TW: banner", vz["banner"] and "完成了 2 張工單" in vz["banner"], vz["banner"])
            check("zh-TW: data stays", vz["titles"][0] == "Fix the flaky upload test", vz["titles"])
            check("dark: rows differ from light", vz["bg"] and vz["bg"] != light_bg, (vz["bg"], light_bg))
            check("zh-TW dark: no overflow", not vz["overflow"] and not vz["rowOverflow"])
            zh.close()

            print("claude.ai Artifact:")
            ap = ctx.new_page()
            ap.add_init_script(CLAUDE_STUB)
            ap.on("pageerror", lambda e: errors.append(str(e)))
            ap.goto(PAGE)
            ap.wait_for_timeout(900)
            va = ap.evaluate(VIEW_JS)
            check("artifact: note, no rows", va["section"] and va["note"] and "board ticket done --list" in va["note"] and va["keys"] == [], va)
            check("artifact: no banner, no empty text", va["banner"] is None and va["empty"] is None, va)
            ap.close()

            print("local board-serve: a plain viewer")
            srv, base, home, env = serve(os.path.join(tmp, "a"))
            page.goto(base + "/")
            page.wait_for_timeout(1200)
            v = view()
            check("viewer: section shown", v["section"] and v["nav"], v)
            check("viewer: empty state", v["empty"] and "No done tickets yet." in v["empty"], v["empty"])
            r = board(env, "ticket", "done", "WEB-1", "--title", "Login button does nothing", "--from", "WEB",
                      "--url", MR)
            check("cli: recorded", r.returncode == 0, r.stderr)
            board(env, "ticket", "done", "API-2", "--title", "Orders export", "--from", "API")
            page.wait_for_timeout(2000)
            v = view()
            check("viewer: live update, newest first, with titles", v["keys"] == ["API-2", "WEB-1"]
                  and v["titles"] == ["Orders export", "Login button does nothing"], v)
            check("viewer: no banner while nobody was away", v["banner"] is None and v["badge"] is None, v)
            check("viewer: KEY links to the template link, the recorded url beside it",
                  v["hrefs"].get("WEB-1") == ["https://tracker.example.com/tasks?task=WEB-1", MR], v["hrefs"])
            check("viewer: no template, no url: plain KEY", v["hrefs"].get("API-2") == [None, None], v["hrefs"])
            r = board(env, "ticket", "done", "WEB-3", "--title", "Origin only", "--from", "WEB",
                      "--url", "https://tracker.example.com/")
            check("cli: origin-only url warns, exit 0", r.returncode == 0 and "only an origin" in r.stderr, r.stderr)
            board(env, "ticket", "done", "API-4", "--title", "Origin only, no template", "--from", "API",
                  "--url", "https://tracker.example.com")
            page.wait_for_timeout(2000)
            v = view()
            check("viewer: origin-only url not shown, template link kept",
                  v["hrefs"].get("WEB-3") == ["https://tracker.example.com/tasks?task=WEB-3", None], v["hrefs"])
            check("viewer: origin-only url and no template: plain KEY", v["hrefs"].get("API-4") == [None, None], v["hrefs"])
            check("viewer: links open in a new tab, no opener", page.evaluate("""() => [...document.querySelectorAll(
              '#dt-list a.dt-key, #dt-list a.dt-url')].every((a) => a.target === '_blank' && a.rel === 'noopener noreferrer')"""))
            check("viewer: no overflow with links", not v["overflow"] and not v["rowOverflow"], v)

            r1 = board(env, "away", "on", "--by", "owner@example.com", "--said", "back tomorrow")
            check("away on", r1.returncode == 0, r1.stderr)
            board(env, "ticket", "done", "WEB-9", "--title", "Done while away", "--from", "WEB")
            r2 = board(env, "away", "off", "--by", "owner@example.com")
            check("away off", r2.returncode == 0, r2.stderr)
            check("away-last.json written", os.path.exists(os.path.join(home, "away-last.json")))
            page.wait_for_timeout(2000)
            v = view()
            check("viewer: last away banner", v["banner"] and "While the owner was away" in v["banner"]
                  and "1 ticket done." in v["banner"], v["banner"])
            check("viewer: badge 1", v["badge"] == "1", v["badge"])
            page.check("#dt-only")
            page.wait_for_timeout(800)
            check("viewer: only while away (server filter)", view()["keys"] == ["WEB-9"], view()["keys"])
            page.uncheck("#dt-only")
            page.wait_for_timeout(800)

            evil = '<img src=x onerror="window.__dtPwned=1">'
            r = board(env, "ticket", "done", "WEB-66", "--title", evil, "--from", "WEB", "--note", "<b>bold</b>")
            check("cli: html-looking title recorded", r.returncode == 0, r.stderr)
            page.wait_for_timeout(2000)
            got = page.evaluate("""() => ({ title: document.querySelector('#dt-list .dt-title').textContent,
              imgs: document.querySelectorAll('#dt-list img, #dt-list b').length, pwned: window.__dtPwned === 1 })""")
            check("html title renders as text, no element, no handler", got["title"] == evil and got["imgs"] == 0
                  and not got["pwned"], got)

            for i in range(55):
                board(env, "ticket", "done", "BULK-%d" % i, "--title", "Bulk %d" % i, "--from", "API")
            page.wait_for_timeout(2000)
            v = view()
            check("viewer: first page of 50, Load more", len(v["keys"]) == 50 and v["more"], (len(v["keys"]), v["more"]))
            page.click("#dt-more")
            page.wait_for_timeout(800)
            v = view()
            check("viewer: all 61 after Load more", len(v["keys"]) == 61 and not v["more"], len(v["keys"]))
            check("viewer: no overflow", not v["overflow"] and not v["rowOverflow"], v)
            srv.terminate()
            srv.wait(10)
            srv = None

            check("no page errors", not errors, errors)
            browser.close()
    finally:
        if srv:
            srv.terminate()
        shutil.rmtree(tmp, ignore_errors=True)
    print("\npassed: %d  failed: %d" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
