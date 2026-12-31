#!/usr/bin/env python3
"""tests/test_page_triage.py — optional headless check of triage in the Messages section
(artifact/board.html with board-serve): chips, the sender picker, filters in the address bar,
pins, the archive and bulk archive. All of the triage state is the viewer's own, in this browser
(localStorage switchboard.msgPins / switchboard.msgArchived); the server never stores it.

  - chips with counts: Unread, Awaiting reply, Waiting on me (held the viewer may release, an
    owner's call that is a decision for an approver), Sent by me (the follow-up rule: any case,
    no board:/cli: prefix), Held, Replied, Relayed, Declined; each shows exactly its threads;
  - the sender picker: "you" and a masked email, never a whole address; it filters;
  - #messages?chip=…&from=…&to=…&q=… survives a reload; unknown values (a made-up chip, an email
    as the sender, a path as the session) are ignored, a long search is cut to 200 characters and
    markup in it stays text;
  - a manual pin goes to the top, keeps through a reload, and unpins;
  - Archive: the card leaves the list for "Archived (n)" at the bottom, Unarchive brings it back;
    a new reply brings an archived thread back by itself, unread;
  - Select mode: Archive selected and Archive all replied (pinned ones stay) ask first in the page
    (never confirm()); Cancel archives nothing;
  - localStorage blocked: the page works and says so, the pins last for the page view only;
  - 繁體中文, and no side scroll at phone width.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0, so it never blocks anyone.

  python3 tests/test_page_triage.py [-v]

PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell when the one
playwright expects is not installed. Uses a temporary BOARD_HOME with a fake tmux; never touches
~/.agent-switchboard.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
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
            print("       " + str(detail)[:500])


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


VIEW_JS = """() => {
  const ids = (sel) => [...document.querySelectorAll(sel)].map((l) => l.id.replace('thread-', ''));
  const chips = {};
  for (const b of document.querySelectorAll('#msg-chips .fchip')) chips[b.dataset.chip] = { text: b.textContent, on: b.getAttribute('aria-pressed') === 'true', hidden: b.hidden };
  const e = document.getElementById('msg-empty');
  return { shown: ids('#threads > li'), archived: ids('#msg-arch-list > li'), hist: ids('#msg-hist-list > li'), chips,
    from: document.getElementById('msg-from').value, to: document.getElementById('msg-to').value, q: document.getElementById('msg-q').value,
    fromOpts: [...document.querySelectorAll('#msg-from option')].map((o) => [o.value, o.textContent]),
    arch: document.getElementById('msg-arch').hidden ? null : document.getElementById('msg-arch-t').textContent,
    empty: e.hidden ? '' : e.textContent, hash: location.hash, note: document.getElementById('msg-local-note').textContent,
    confirm: document.getElementById('msg-triage-confirm').hidden ? null : document.getElementById('msg-triage-q').textContent,
    unread: ids('#threads > li.unread') };
}"""
TOASTS_JS = "() => [...document.querySelectorAll('#toasts .toast')].map((t) => t.textContent)"


def count(chip):
    return int(chip["text"].rsplit("·", 1)[1].strip())


def main():
    tmp = tempfile.mkdtemp(prefix="switchboard-triage-page.")
    srv = None
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True, executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
            except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
                print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
                return 0
            errors = []
            home, cfg, fbin = (os.path.join(tmp, x) for x in ("home", "config", "bin"))
            for d in (os.path.join(home, "state"), cfg, fbin, os.path.join(tmp, "sessions")):
                os.makedirs(d)
            port = free_port()
            with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
                fh.write("owners: [local]\napprovers: [local]\naskers: [asker@example.com]\nserve:\n  enabled: true\n  port: %d\n"
                         "sessions:\n  - code: WEB\n    cwd: /w\n  - code: API\n    cwd: /a\n" % port)
            now = int(time.time() * 1000)
            msgs = os.path.join(home, "messages")
            # newest first: A B C D E F G H (G and H the oldest: not among the latest 5)
            names = "ABCDEFGH"
            mid = {n: "m-%d-%s" % (now - (i + 1) * 60000, n.lower() + "x") for i, n in enumerate(names)}
            base = {"to": "WEB", "relayed_to": ["WEB"]}
            recs = {
                "A": dict(base, by="local", status="replied", body="A: is DEMO-123 merged?"),
                "B": dict(base, by="asker@example.com", kind="asker", asker="asker@example.com", status="relayed", body="B: asker question"),
                "C": dict(base, by="cli:LOCAL", status="held", held_reason="secret request: asks to reveal a secret value", body="C: held one"),
                "D": dict(base, to="API", relayed_to=["API"], by="local", status="awaiting_owner",
                          owner_call={"decision": "d-%d-abcdef" % now, "fyi": False}, body="D: needs the owner's call"),
                "E": dict(base, by="asker@example.com", kind="asker", asker="asker@example.com", status="declined", declined_reason="owner_dnd", body="E: declined"),
                "F": dict(base, by="asker@example.com", kind="asker", asker="asker@example.com", status="awaiting_owner",
                          owner_call={"decision": "d-%d-fedcba" % now, "fyi": True}, body="F: FYI for the owner"),
                "G": dict(base, by="board:Local", status="replied", body="G: older replied one"),
                "H": dict(base, by="local", status="new", relayed_to=[], body="H: waiting for BOARD"),
            }
            for i, n in enumerate(names):
                t = now - (i + 1) * 60000
                write(os.path.join(msgs, mid[n] + ".json"), dict(recs[n], id=mid[n], created_at=t))
            for n in ("A", "G"):
                t = now - names.index(n) * 60000 - 30000
                write(os.path.join(msgs, mid[n], "replies", "r-%d-aaaaaa.json" % t), {"id": "r-%d-aaaaaa" % t, "from": "WEB", "body": "Done.", "created_at": t})
            with open(os.path.join(fbin, "tmux"), "w") as fh:
                fh.write("#!/usr/bin/env bash\nexit 0\n")
            os.chmod(os.path.join(fbin, "tmux"), 0o755)
            proc = os.path.join(tmp, "proc")
            subprocess.run([sys.executable, os.path.join(REPO, "tests", "fake_proc.py"), proc], check=True)
            env = dict(os.environ, BOARD_HOME=home, BOARD_CONFIG_DIR=cfg, CLAUDE_SESSIONS_DIR=os.path.join(tmp, "sessions"), BOARD_PROC_ROOT=proc,
                       ALERT_DESKTOP="0", PATH=fbin + os.pathsep + os.environ.get("PATH", ""))
            for k in [x for x in env if x.startswith(("SLACK_", "SMTP_", "ALERT_", "LINE_", "AWS_")) and x != "ALERT_DESKTOP"] + ["TMUX", "TMUX_PANE", "BOARD_PUBLIC_URL"]:
                env.pop(k, None)
            srv = subprocess.Popen([os.path.join(REPO, "bin", "board-serve"), "--quiet"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(50):
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                    break
                except OSError:
                    time.sleep(0.1)
            url = "http://127.0.0.1:%d/" % port

            def board(*args):
                return subprocess.run([os.path.join(REPO, "bin", "board")] + list(args), env=env, capture_output=True, text=True)

            def new_ctx(init=None, **kw):
                ctx = browser.new_context(**dict({"viewport": {"width": 1280, "height": 900}}, **kw))
                # confirm() must never be used: record any call
                ctx.add_init_script("window.__confirms = 0; window.confirm = () => { window.__confirms++; return true; };")
                if init:
                    ctx.add_init_script(init)
                ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
                return ctx

            def open_page(ctx, path=""):
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(url + path)
                # the threads are in: the chips count them (a filter may hide every card)
                pg.wait_for_function("() => /· [1-9]/.test(document.getElementById('msg-chips').textContent)", timeout=10000)
                pg.wait_for_timeout(200)
                return pg

            def reload(pg):
                pg.reload()
                pg.wait_for_function("() => /· [1-9]/.test(document.getElementById('msg-chips').textContent)", timeout=10000)
                pg.wait_for_timeout(200)

            ids = lambda *ns: sorted(mid[n] for n in ns)  # noqa: E731

            print("chips and their counts:")
            ctx = new_ctx()
            pg = open_page(ctx)
            v = pg.evaluate(VIEW_JS)
            check("the latest 5 and the held one, no filter on", sorted(v["shown"]) == ids("A", "B", "C", "D", "E"), v["shown"])
            want = {"unread": (), "waiting": ("B", "D", "F", "H"), "needs": ("C", "D"), "mine": ("A", "C", "D", "G", "H"),
                    "held": ("C",), "replied": ("A", "G"), "relayed": ("B",), "declined": ("E",)}
            for chip, exp in want.items():
                c = v["chips"].get(chip)
                check("  chip %s counts %d" % (chip, len(exp)), c is not None and count(c) == len(exp) and not c["hidden"], c)
                pg.click("#msg-chips .fchip[data-chip='%s']" % chip)
                w = pg.evaluate(VIEW_JS)
                check("    and shows exactly those", sorted(w["shown"]) == ids(*exp) and w["chips"][chip]["on"], (chip, w["shown"]))
                if exp:
                    pg.click("#msg-chips .fchip[data-chip='%s']" % chip)
                else:
                    check("    an empty chip says nothing matches, with Clear filters", "No messages match." in w["empty"]
                          and pg.locator("#msg-empty .msg-empty-clear").count() == 1, w["empty"])
                    pg.click("#msg-empty .msg-empty-clear")
            v = pg.evaluate(VIEW_JS)
            check("  one chip at a time; all off again", not any(c["on"] for c in v["chips"].values()) and len(v["shown"]) == 5, v)

            print("the sender picker:")
            opts = dict(v["fromOpts"])
            check("  you and a masked email, never a whole address", opts.get("you") == "you" and "a…@example.com" in opts.values()
                  and not any("asker@" in t for t in opts.values()) and not any("@" in k for k in opts), v["fromOpts"])
            mail = [k for k, t in v["fromOpts"] if t == "a…@example.com"][0]
            pg.select_option("#msg-from", "you")
            v = pg.evaluate(VIEW_JS)
            check("  you: the threads this viewer sent (any case, board:/cli: prefixes)", sorted(v["shown"]) == ids("A", "C", "D", "G", "H"), v["shown"])
            pg.select_option("#msg-from", mail)
            v = pg.evaluate(VIEW_JS)
            check("  the asker: theirs only", sorted(v["shown"]) == ids("B", "E", "F") and "@" not in v["hash"].replace("%40", "@"), v)
            pg.select_option("#msg-from", "")

            print("filters in the address bar:")
            pg.click("#msg-chips .fchip[data-chip='replied']")
            pg.select_option("#msg-from", "you")
            pg.fill("#msg-q", "DEMO-123")
            v = pg.evaluate(VIEW_JS)
            check("  the hash carries chip, sender and search", v["hash"].startswith("#messages?") and "chip=replied" in v["hash"] and "from=you" in v["hash"]
                  and "q=DEMO-123" in v["hash"] and v["shown"] == [mid["A"]], v)
            reload(pg)
            v = pg.evaluate(VIEW_JS)
            check("  a reload keeps them", v["chips"]["replied"]["on"] and v["from"] == "you" and v["q"] == "DEMO-123" and v["shown"] == [mid["A"]], v)
            pg.fill("#msg-q", "")
            pg.click("#msg-chips .fchip[data-chip='replied']")
            pg.select_option("#msg-from", "")
            v = pg.evaluate(VIEW_JS)
            check("  cleared: the hash goes back to #messages", v["hash"] == "#messages" and len(v["shown"]) == 5, v)
            pg.close()
            bad = "#messages?chip=evil&from=asker%40example.com&to=..%2Fx&q=" + "%3Cimg%20src%3Dx%20onerror%3D%22window.__x%3D1%22%3E" + "y" * 300
            pg = open_page(ctx, bad)
            v = pg.evaluate(VIEW_JS)
            x = pg.evaluate("() => ({ x: window.__x || 0, img: document.querySelectorAll('#messages img').length })")
            check("  unknown values are ignored; markup in the search stays text, cut to 200", not any(c["on"] for c in v["chips"].values())
                  and v["from"] == "" and v["to"] == "" and len(v["q"]) == 200 and v["q"].startswith("<img src=x") and x == {"x": 0, "img": 0}, (v, x))
            pg.fill("#msg-q", "")
            pg.close()
            pg = open_page(ctx, "#messages?chip=needs&to=API")
            v = pg.evaluate(VIEW_JS)
            check("  a shared link: Waiting on me for @API", v["chips"]["needs"]["on"] and v["to"] == "API" and v["shown"] == [mid["D"]], v)
            pg.click("#msg-chips .fchip[data-chip='needs']")
            pg.select_option("#msg-to", "")

            print("pins:")
            v = pg.evaluate(VIEW_JS)
            check("  G is not among the latest 5", mid["G"] not in v["shown"], v["shown"])
            # pin it from History (the older threads)
            pg.click("#msg-hist-btn")
            pg.wait_for_function("(id) => !!document.querySelector('#msg-hist-list #thread-' + id)", arg=mid["G"], timeout=10000)
            pg.click("#msg-hist-list #thread-%s .thread-pin" % mid["G"])
            pg.wait_for_timeout(200)
            v = pg.evaluate(VIEW_JS)
            pin = pg.evaluate("(id) => { const b = document.querySelector('#thread-' + id + ' .thread-pin'); return [b.getAttribute('aria-pressed'), b.getAttribute('aria-label')]; }", mid["G"])
            check("  pinned: first in the list, out of History", v["shown"][0] == mid["G"] and mid["G"] not in v["hist"] and pin == ["true", "Unpin"], (v["shown"], pin))
            pg.click("#thread-%s .thread-pin" % mid["C"])
            v = pg.evaluate(VIEW_JS)
            check("  two pins: both on top, newest activity first", v["shown"][:2] == [mid["C"], mid["G"]], v["shown"])
            reload(pg)
            v = pg.evaluate(VIEW_JS)
            stored = pg.evaluate("() => JSON.parse(localStorage.getItem('switchboard.msgPins'))")
            check("  a reload keeps them (switchboard.msgPins)", v["shown"][:2] == [mid["C"], mid["G"]] and sorted(stored["ids"]) == ids("C", "G"), (v["shown"], stored))
            pg.click("#thread-%s .thread-pin" % mid["C"])
            v = pg.evaluate(VIEW_JS)
            check("  unpin: back in its place", v["shown"][0] == mid["G"] and v["shown"][1] != mid["C"], v["shown"])

            print("archive:")
            pg.click("#thread-%s .thread-arch" % mid["A"])
            v = pg.evaluate(VIEW_JS)
            check("  archived: gone from the list, Archived (1) at the bottom", mid["A"] not in v["shown"] and v["arch"] == "Archived (1)", v)
            check("  a toast says where it went", any(t.startswith("Archived: it is under Archived") for t in pg.evaluate(TOASTS_JS)), pg.evaluate(TOASTS_JS))
            pg.click("#msg-arch-btn")
            v = pg.evaluate(VIEW_JS)
            check("  Archived opens with the thread", v["archived"] == [mid["A"]], v)
            pg.click("#msg-arch-list #thread-%s .thread-arch" % mid["A"])
            v = pg.evaluate(VIEW_JS)
            check("  Unarchive: back in the list", mid["A"] in v["shown"] and v["arch"] is None, v)
            pg.click("#thread-%s .thread-arch" % mid["A"])
            reload(pg)
            v = pg.evaluate(VIEW_JS)
            stored = pg.evaluate("() => JSON.parse(localStorage.getItem('switchboard.msgArchived'))")
            check("  a reload keeps it archived ({id: [archived_at, status]})", mid["A"] not in v["shown"] and v["arch"] == "Archived (1)"
                  and stored["t"][mid["A"]][1] == "replied", (v, stored))
            board("message", "reply", mid["A"], "--from", "WEB", "One more thing: the tag is v1.2.3.")
            pg.wait_for_function("(id) => !!document.querySelector('#threads > #thread-' + id)", arg=mid["A"], timeout=10000)
            v = pg.evaluate(VIEW_JS)
            check("  a new reply brings it back by itself, unread", mid["A"] in v["shown"] and mid["A"] in v["unread"] and v["arch"] is None
                  and count(v["chips"]["unread"]) == 1, v)
            pg.click("#thread-%s .thread-foot .btn.linkish" % mid["A"])   # Mark read
            v = pg.evaluate(VIEW_JS)
            check("  Mark read clears it", mid["A"] not in v["unread"], v["unread"])

            print("select mode and bulk archive:")
            pg.click("#msg-select")
            v = pg.evaluate(VIEW_JS)
            boxes = pg.evaluate("() => [...document.querySelectorAll('#threads .thread-sel')].map((b) => b.getAttribute('aria-label'))")
            check("  every card gets a labelled box", len(boxes) == len(v["shown"]) and all(b.startswith("Select the thread to @") for b in boxes), boxes)
            check("  Archive selected starts off", pg.evaluate("() => document.getElementById('msg-arch-sel').disabled"))
            pg.check("#thread-%s .thread-sel" % mid["B"])
            pg.check("#thread-%s .thread-sel" % mid["E"])
            # an older thread in History (board-serve's pages) can be selected too
            pg.click("#msg-hist-btn")
            pg.wait_for_function("(id) => !!document.querySelector('#msg-hist-list #thread-' + id + ' .thread-sel')", arg=mid["H"], timeout=10000)
            pg.check("#msg-hist-list #thread-%s .thread-sel" % mid["H"])
            pg.wait_for_timeout(100)
            check("  Archive selected (3), one of them from History", pg.evaluate("() => document.getElementById('msg-arch-sel').textContent") == "Archive selected (3)"
                  and pg.is_checked("#msg-hist-list #thread-%s .thread-sel" % mid["H"]))
            pg.click("#msg-arch-sel")
            v = pg.evaluate(VIEW_JS)
            check("  it asks first, in the page", v["confirm"] is not None and v["confirm"].startswith("Archive 3 threads?"), v["confirm"])
            pg.click("#msg-triage-cancel")
            v = pg.evaluate(VIEW_JS)
            check("  Cancel archives nothing", v["confirm"] is None and mid["B"] in v["shown"] and mid["E"] in v["shown"], v)
            pg.click("#msg-arch-sel")
            pg.click("#msg-triage-yes")
            v = pg.evaluate(VIEW_JS)
            check("  Confirm: all three archived", mid["B"] not in v["shown"] and mid["E"] not in v["shown"] and mid["H"] not in v["hist"]
                  and v["arch"] == "Archived (3)", v)
            pg.click("#msg-select")
            # G is pinned: Archive all replied leaves it
            rep = pg.evaluate("() => document.getElementById('msg-arch-replied').textContent")
            check("  Archive all replied counts the unpinned replied ones", rep == "Archive all replied (1)", rep)
            pg.click("#msg-arch-replied")
            v = pg.evaluate(VIEW_JS)
            check("  it asks first, and says pinned ones stay", v["confirm"] is not None and v["confirm"].startswith("Archive 1 replied thread? Pinned ones stay."), v["confirm"])
            pg.click("#msg-triage-yes")
            v = pg.evaluate(VIEW_JS)
            check("  A archived, pinned G stays", mid["A"] not in v["shown"] and mid["G"] in v["shown"] and v["arch"] == "Archived (4)", v)
            check("  confirm() was never called; no server write (the files are as they were)", pg.evaluate("() => window.__confirms") == 0
                  and json.load(open(os.path.join(msgs, mid["B"] + ".json"), encoding="utf-8"))["status"] == "relayed")
            pg.close()
            ctx.close()

            print("storage blocked:")
            ctx = new_ctx("Object.defineProperty(window, 'localStorage', { configurable: true, get() { throw new Error('blocked'); } });")
            pg = open_page(ctx)
            v = pg.evaluate(VIEW_JS)
            check("  the page works and says pins last for this page view", len(v["shown"]) == 5 and v["note"].startswith("This browser blocks storage"), v)
            pg.click("#thread-%s .thread-pin" % mid["E"])
            check("  a pin works in the page", pg.evaluate(VIEW_JS)["shown"][0] == mid["E"])
            reload(pg)
            check("  and is gone after a reload", pg.evaluate(VIEW_JS)["shown"][0] != mid["E"])
            pg.close()
            ctx.close()

            print("繁體中文:")
            ctx = new_ctx("try { localStorage.setItem('switchboard.lang', 'zh-TW'); } catch (e) {}")
            pg = open_page(ctx)
            z = pg.evaluate("""(id) => ({ chips: [...document.querySelectorAll('#msg-chips .fchip')].map((b) => b.textContent),
              sel: document.getElementById('msg-select').textContent, from0: document.querySelector('#msg-from option').textContent,
              fromLabel: document.getElementById('msg-from').getAttribute('aria-label'), note: document.getElementById('msg-local-note').textContent,
              arch: document.querySelector('#thread-' + id + ' .thread-arch').textContent, pin: document.querySelector('#thread-' + id + ' .thread-pin').getAttribute('aria-label'),
              rep: document.getElementById('msg-arch-replied').textContent })""", mid["A"])
            check("  chips, picker, buttons and the note", "要我處理 · 2" in z["chips"] and "我發的 · 5" in z["chips"] and "已回覆 · 2" in z["chips"]
                  and z["sel"] == "選取" and z["from0"] == "所有寄件人" and z["fromLabel"] == "寄件人" and z["note"].startswith("釘選和封存只存在這個瀏覽器")
                  and z["arch"] == "封存" and z["pin"] == "釘選在最上面" and z["rep"] == "封存所有已回覆（2）", z)
            pg.click("#msg-arch-replied")
            q = pg.evaluate("() => document.getElementById('msg-triage-q').textContent")
            check("  the confirm too", q.startswith("要封存 2 個已回覆的對話串嗎？"), q)
            pg.click("#msg-triage-cancel")
            pg.fill("#msg-q", "zzz-nothing")
            e = pg.evaluate("() => document.getElementById('msg-empty').textContent")
            check("  the empty state", "沒有符合的訊息。" in e and "清除篩選" in e, e)
            pg.close()
            ctx.close()

            print("phone width:")
            ctx = new_ctx(viewport={"width": 400, "height": 800})
            pg = open_page(ctx)
            pg.click("#msg-select")
            pg.check("#thread-%s .thread-sel" % mid["B"])
            pg.click("#msg-arch-sel")
            pg.evaluate("() => document.getElementById('messages').scrollIntoView()")
            w = pg.evaluate("""() => ({ doc: document.documentElement.scrollWidth, vw: window.innerWidth,
              wide: [...document.querySelectorAll('#messages *')].filter((el) => el.getClientRects().length && el.getBoundingClientRect().right > window.innerWidth + 1)
                .map((el) => el.tagName + '.' + el.className + '#' + el.id).slice(0, 5),
              chipRows: new Set([...document.querySelectorAll('#msg-chips .fchip')].filter((b) => !b.hidden).map((b) => Math.round(b.getBoundingClientRect().top))).size })""")
            check("  no side scroll at 400px; the chips wrap", w["doc"] <= w["vw"] and not w["wide"] and w["chipRows"] > 1, w)
            pg.close()
            ctx.close()

            check("no page errors", not errors, errors[:3])
    finally:
        if srv:
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    print("%d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
