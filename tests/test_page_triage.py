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
            def write_fleet(owners="[local]", approvers="[local]", rms="[rm@example.com]"):
                with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
                    fh.write("owners: %s\napprovers: %s\n%saskers: [asker@example.com]\nserve:\n  enabled: true\n  port: %d\n"
                             "sessions:\n  - code: WEB\n    cwd: /w\n  - code: API\n    cwd: /a\n"
                             % (owners, approvers, "release_managers: %s\n" % rms if rms else "", port))
            write_fleet()
            now = int(time.time() * 1000)
            msgs = os.path.join(home, "messages")
            # newest first: A B C D E F G H I J (G to J the oldest: not among the latest 5)
            names = "ABCDEFGHIJ"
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
                # the desk asks the owner whether to forward it; senders in another script (two of them)
                "I": dict(base, by="cli:用戶甲", status="replied", desk={"state": "answered", "forward": "pending", "work": True}, body="I: forward me?"),
                # an owner's call that is a production decision: a release manager's, not this approver's
                "J": dict(base, by="cli:用戶乙", status="awaiting_owner", owner_call={"decision": "d-%d-prodcd" % now, "fyi": False}, body="J: ship to production?"),
            }
            write(os.path.join(home, "decisions", "d-%d-prodcd.json" % now), {"id": "d-%d-prodcd" % now, "kind": "owner_call", "status": "pending",
                  "gate": "production", "question": "Ship to production?", "from": "BOARD", "message_id": mid["J"], "created_at": now - 600000})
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
            want = {"unread": (), "waiting": ("B", "D", "F", "H", "J"), "needs": ("C", "D", "I", "J"), "mine": ("A", "C", "D", "G", "H"),
                    "held": ("C",), "replied": ("A", "G", "I"), "relayed": ("B",), "declined": ("E",)}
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
            other = [k for k, _ in v["fromOpts"] if k.startswith("id-")]
            check("  two senders in another script: two keys (a hash of each, never empty)", len(set(other)) == 2, v["fromOpts"])
            got = []
            for k in other:
                pg.select_option("#msg-from", k)
                got += pg.evaluate(VIEW_JS)["shown"]
            check("    each filters to its own thread", sorted(got) == ids("I", "J"), got)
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
            # History closed: its card is off screen, so it is no longer selected (never archived unseen)
            pg.click("#msg-hist-btn")
            check("  History closed: Archive selected (2), only cards on screen", pg.evaluate("() => document.getElementById('msg-arch-sel').textContent") == "Archive selected (2)")
            pg.click("#msg-hist-btn")
            pg.wait_for_function("(id) => !!document.querySelector('#msg-hist-list #thread-' + id + ' .thread-sel')", arg=mid["H"], timeout=10000)
            check("    and its box is clear again", not pg.is_checked("#msg-hist-list #thread-%s .thread-sel" % mid["H"]))
            pg.check("#msg-hist-list #thread-%s .thread-sel" % mid["H"])
            pg.wait_for_timeout(100)
            pg.click("#msg-arch-sel")
            v = pg.evaluate(VIEW_JS)
            check("  it asks first, in the page", v["confirm"] is not None and v["confirm"].startswith("Archive 3 threads?"), v["confirm"])
            pg.click("#msg-triage-cancel")
            v = pg.evaluate(VIEW_JS)
            check("  Cancel archives nothing", v["confirm"] is None and mid["B"] in v["shown"] and mid["E"] in v["shown"], v)
            pg.click("#msg-arch-sel")
            pg.keyboard.press("Escape")
            v = pg.evaluate(VIEW_JS)
            check("  Escape cancels too", v["confirm"] is None and mid["B"] in v["shown"], v["confirm"])
            pg.click("#msg-arch-sel")
            pg.click("#msg-triage-yes")
            v = pg.evaluate(VIEW_JS)
            check("  Confirm: all three archived", mid["B"] not in v["shown"] and mid["E"] not in v["shown"] and mid["H"] not in v["hist"]
                  and v["arch"] == "Archived (3)", v)
            pg.click("#msg-select")
            # G is pinned: Archive all replied leaves it
            rep = pg.evaluate("() => document.getElementById('msg-arch-replied').textContent")
            check("  Archive all replied counts the unpinned replied ones", rep == "Archive all replied (2)", rep)
            pg.click("#msg-arch-replied")
            v = pg.evaluate(VIEW_JS)
            check("  it asks first, and says pinned ones stay", v["confirm"] is not None and v["confirm"].startswith("Archive 2 replied threads? Pinned ones stay."), v["confirm"])
            pg.click("#msg-triage-yes")
            v = pg.evaluate(VIEW_JS)
            check("  A and I archived, pinned G stays", mid["A"] not in v["shown"] and mid["G"] in v["shown"] and v["arch"] == "Archived (5)", v)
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
            check("  chips, picker, buttons and the note", "要我處理 · 4" in z["chips"] and "我發的 · 5" in z["chips"] and "已回覆 · 3" in z["chips"]
                  and z["sel"] == "選取" and z["from0"] == "所有寄件人" and z["fromLabel"] == "寄件人" and z["note"].startswith("釘選和封存只存在這個瀏覽器")
                  and z["arch"] == "封存" and z["pin"] == "釘選在最上面" and z["rep"] == "封存所有已回覆（3）", z)
            pg.click("#msg-arch-replied")
            q = pg.evaluate("() => document.getElementById('msg-triage-q').textContent")
            check("  the confirm too", q.startswith("要封存 3 個已回覆的對話串嗎？"), q)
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

            print("storage holding values the page did not write:")
            for seed in ({"switchboard.msgPins": '{"ids": 5}', "switchboard.msgArchived": '[1, 2, "x"]'},
                         {"switchboard.msgPins": "not json {", "switchboard.msgArchived": json.dumps({"t": {"bad id": [1, "x"], mid["A"]: "no"}, "u": 7})}):
                ctx = new_ctx("".join("try { localStorage.setItem(%s, %s); } catch (e) {}" % (json.dumps(k), json.dumps(x)) for k, x in seed.items()))
                pg = open_page(ctx)
                v = pg.evaluate(VIEW_JS)
                check("  the page works, nothing archived, and it does not claim storage is blocked", len(v["shown"]) == 5 and v["arch"] is None
                      and v["note"].startswith("Pins and the archive are kept in this browser only"), (seed, v))
                pg.click("#thread-%s .thread-pin" % mid["E"])
                check("    a pin writes over it", pg.evaluate("() => JSON.parse(localStorage.getItem('switchboard.msgPins')).ids") == [mid["E"]])
                pg.close()
                ctx.close()

            print("the caps (500 archived, 200 pins): the oldest are dropped")
            arch = {"m-%d-zz%d" % (now + i, i): [now + 10 ** 7 + i, "replied"] for i in range(500)}
            arch[mid["E"]] = [now + 10 ** 6, "declined"]   # E: the oldest of 501
            pins = [mid["G"]] + ["m-%d-pp%d" % (now, i) for i in range(200)]   # G: the oldest of 201
            ctx = new_ctx("try { localStorage.setItem('switchboard.msgArchived', %s); localStorage.setItem('switchboard.msgPins', %s); } catch (e) {}"
                          % (json.dumps(json.dumps({"t": arch, "u": []})), json.dumps(json.dumps({"ids": pins}))))
            pg = open_page(ctx)
            v = pg.evaluate(VIEW_JS)
            check("  the oldest archived thread is back in the list, not unread", mid["E"] in v["shown"] and mid["E"] not in v["unread"] and v["arch"] is None, v)
            check("  the oldest pin is gone", mid["G"] not in v["shown"], v["shown"])
            pg.click("#thread-%s .thread-pin" % mid["C"])
            stored = pg.evaluate("() => JSON.parse(localStorage.getItem('switchboard.msgPins')).ids")
            check("  a new pin keeps 200, the newest last", len(stored) == 200 and stored[-1] == mid["C"] and mid["G"] not in stored, len(stored))
            pg.close()
            ctx.close()

            def server_status(n, status):
                path = os.path.join(msgs, mid[n] + ".json")
                with open(path, encoding="utf-8") as fh:
                    rec = json.load(fh)
                rec["status"] = status
                with open(path + ".tmp", "w", encoding="utf-8") as fh:
                    json.dump(rec, fh)
                os.replace(path + ".tmp", path)

            print("History's old copy never brings an archived thread back:")
            ctx = new_ctx()
            pg = open_page(ctx)
            pg.click("#msg-hist-btn")
            pg.wait_for_function("(id) => !!document.querySelector('#msg-hist-list #thread-' + id)", arg=mid["G"], timeout=10000)
            # G changes on the board: the live feed has it declined, History's page still says replied
            server_status("G", "declined")
            pg.wait_for_function("() => /Declined · 2/.test(document.getElementById('msg-chips').textContent)", timeout=10000)
            pg.click("#msg-hist-list #thread-%s .thread-arch" % mid["G"])
            pg.wait_for_timeout(2500)   # a few of board-serve's updates
            v = pg.evaluate(VIEW_JS)
            stored = pg.evaluate("(id) => JSON.parse(localStorage.getItem('switchboard.msgArchived')).t[id]", mid["G"])
            check("  archived from History, it stays archived (the live status is the one stored)", mid["G"] not in v["shown"] and mid["G"] not in v["hist"]
                  and v["arch"] == "Archived (1)" and stored and stored[1] == "declined", (v, stored))

            print("a status change brings an archived thread back:")
            pg.click("#thread-%s .thread-arch" % mid["B"])
            check("  B archived", mid["B"] not in pg.evaluate(VIEW_JS)["shown"])
            server_status("B", "replied")
            pg.wait_for_function("(id) => !!document.querySelector('#threads > #thread-' + id)", arg=mid["B"], timeout=10000)
            v = pg.evaluate(VIEW_JS)
            check("  back by itself, unread, with no new reply", mid["B"] in v["unread"] and v["arch"] == "Archived (1)", v)
            pg.close()
            ctx.close()

            def needs_now(pg):
                return pg.evaluate("""() => { const b = document.querySelector('#msg-chips .fchip[data-chip=needs]'); if (b.hidden) return null;
                  b.click(); const ids = [...document.querySelectorAll('#threads > li')].map((l) => l.id.replace('thread-', '')); b.click(); return ids; }""")

            def needs_settled(pg, want_j):
                # the decisions and GET /api/me arrive after the threads: wait until J's place is decided
                for _ in range(50):
                    n = needs_now(pg) or []
                    if (mid["J"] in n) == want_j and mid["D"] in n:
                        return n
                    pg.wait_for_timeout(100)
                return needs_now(pg)

            print("Waiting on me and an owner's call that is a production decision (J):")
            # an approver who is neither an owner nor a release manager: not J (D, with no card, still is)
            write_fleet(owners="[boss@example.com]", approvers="[local, boss@example.com]")
            time.sleep(1.2)
            ctx = new_ctx()
            pg = open_page(ctx)
            n = needs_settled(pg, False)
            check("  an approver, not an owner, not a release manager: J is not theirs", n is not None and mid["J"] not in n and mid["D"] in n, n)
            pg.close()
            ctx.close()
            # no release managers configured: approvers answer production decisions
            write_fleet(owners="[boss@example.com]", approvers="[local, boss@example.com]", rms=None)
            time.sleep(1.2)
            ctx = new_ctx()
            pg = open_page(ctx)
            n = needs_settled(pg, True)
            check("  no release managers: the approver answers it, J is theirs", n is not None and mid["J"] in n, n)
            pg.close()
            ctx.close()
            # back to the owner (not a release manager); the decision answered: no longer waiting on anyone
            write_fleet()
            dpath = os.path.join(home, "decisions", "d-%d-prodcd.json" % now)
            with open(dpath, encoding="utf-8") as fh:
                drec = json.load(fh)
            # owner_call_result set: the sweep has nothing to write back, so J's thread is left as it is
            drec.update({"status": "answered", "answer": "approve", "answered_by": "rm@example.com", "answered_at": int(time.time() * 1000),
                         "owner_call_result": "answered"})
            write(dpath, drec)
            time.sleep(1.2)
            ctx = new_ctx()
            pg = open_page(ctx)
            pg.wait_for_timeout(800)
            n = needs_settled(pg, False)
            check("  the decision answered: J no longer waits on the owner", n is not None and mid["J"] not in n and mid["D"] in n, n)
            pg.close()
            ctx.close()
            drec.update({"status": "pending", "answer": None, "answered_by": None, "answered_at": None})
            drec.pop("owner_call_result", None)
            write(dpath, drec)

            print("a pin older than the state's 20 threads (board-serve: GET /api/messages?ids=):")
            fillers = []
            for i in range(15):   # 15 newer threads: 25 in all, J (the oldest) outside the window
                t = int(time.time() * 1000) + i
                fillers.append("m-%d-new%d" % (t, i))
                write(os.path.join(msgs, "m-%d-new%d.json" % (t, i)), dict(base, id="m-%d-new%d" % (t, i), by="local", status="relayed",
                                                                          body="filler %d" % i, created_at=t))
            time.sleep(1.5)
            ctx = new_ctx("try { if (!sessionStorage.getItem('seeded')) { localStorage.setItem('switchboard.msgPins', %s); sessionStorage.setItem('seeded', '1'); } } catch (e) {}"
                          % json.dumps(json.dumps({"ids": [mid["J"]]})))
            asked = []
            ctx.on("request", lambda r: asked.append(r.url) if "/api/messages?" in r.url else None)
            pg = open_page(ctx)
            pg.wait_for_function("(id) => !!document.querySelector('#threads > #thread-' + id)", arg=mid["J"], timeout=10000)
            v = pg.evaluate(VIEW_JS)
            inwin = pg.evaluate("async (id) => (await (await fetch('/api/state')).json()).messages.some((m) => m.id === id)", mid["J"])
            check("  J is outside the state's window, fetched by id, and first in the list", not inwin and v["shown"][0] == mid["J"]
                  and [u for u in asked if "ids=" in u] == [url + "api/messages?ids=" + mid["J"]], (inwin, v["shown"][:3], asked))
            reload(pg)
            pg.wait_for_function("(id) => !!document.querySelector('#threads > #thread-' + id)", arg=mid["J"], timeout=10000)
            check("  still first after a reload; asked once per page view, never polled", pg.evaluate(VIEW_JS)["shown"][0] == mid["J"]
                  and len([u for u in asked if "ids=" in u]) == 2, asked)
            pg.wait_for_timeout(2500)
            check("  no further requests while it sits there", len([u for u in asked if "ids=" in u]) == 2, asked)
            pg.click("#thread-%s .thread-pin" % mid["J"])
            check("  unpinned: it leaves the list (back among the older ones)", mid["J"] not in pg.evaluate(VIEW_JS)["shown"])
            pg.close()
            ctx.close()

            print("History after the window, with few threads left there, an old pin and an old held one (F7, F8):")
            # the window: the 15 fillers and A to E; all archived but 4 fillers, J pinned. The latest 5
            # come from the window alone, and History starts right after its 5th, never after J.
            def status_of(i):
                with open(os.path.join(msgs, i + ".json"), encoding="utf-8") as fh:
                    return json.load(fh)["status"]
            # and a held one far older than J, not archived: the state carries every held one (F8)
            held_t = now - 10 * 86400000
            held_old = "m-%d-heldold" % held_t
            write(os.path.join(msgs, held_old + ".json"), dict(base, id=held_old, by="local", status="held", created_at=held_t,
                                                               held_reason="secret request: asks to reveal a secret value", body="an old held one"))
            time.sleep(1.2)
            gone = fillers[:11] + [mid[n] for n in "ABCDE"]
            seed = {"t": {i: [int(time.time() * 1000) + 10 ** 7, status_of(i)] for i in gone}, "u": []}
            ctx = new_ctx("try { if (!sessionStorage.getItem('seeded')) { localStorage.setItem('switchboard.msgArchived', %s); localStorage.setItem('switchboard.msgPins', %s);"
                          " sessionStorage.setItem('seeded', '1'); } } catch (e) {}" % (json.dumps(json.dumps(seed)), json.dumps(json.dumps({"ids": [mid["J"]]}))))
            pg = open_page(ctx)
            pg.wait_for_function("(id) => !!document.querySelector('#threads > #thread-' + id)", arg=mid["J"], timeout=10000)
            v = pg.evaluate(VIEW_JS)
            inwin = pg.evaluate("async (id) => (await (await fetch('/api/state')).json()).messages.some((m) => m.id === id)", held_old)
            check("  the list: J pinned on top, the 4 window threads left, the old held one (in the state)", inwin and v["shown"][0] == mid["J"]
                  and v["shown"][1:] == sorted(fillers[11:], reverse=True) + [held_old], (inwin, v["shown"]))
            pg.click("#msg-hist-btn")
            pg.wait_for_function("() => document.querySelectorAll('#msg-hist-list > li').length > 0 || /No older/.test(document.getElementById('msg-hist-status').textContent)", timeout=10000)
            v = pg.evaluate(VIEW_JS)
            check("  History lists the threads between the window and J (F to I), never after the old held one", all(mid[n] in v["hist"] for n in "FGHI") and mid["J"] not in v["hist"],
                  (v["hist"], pg.evaluate("() => document.getElementById('msg-hist-status').textContent")))
            check("  the old held one is listed once", (v["shown"] + v["hist"]).count(held_old) == 1, (v["shown"], v["hist"]))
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
