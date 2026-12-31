#!/usr/bin/env python3
"""tests/test_page_followup.py — optional headless check of follow-ups in a message thread
(artifact/board.html with board-serve; lib/messages.py followup).

The owner's usual path: a message to @WEB, WEB replies (REPLIED), the owner asks again in the
same card:
  - a replied card has "Follow up" in its foot; it opens the card and puts the cursor in the box
    under the replies; Send stays off while the box is empty; the typed text survives a re-render
    (a new reply arriving meanwhile);
  - Send: the thread goes back to new ("follow-up waiting"), the follow-up shows among the replies
    as the sender's (labelled "follow-up"), the box gives way to "waiting for BOARD to relay it";
    BOARD's relay line carries the thread's context; after the relay and WEB's answer the card is
    replied again, with its box back;
  - no box on an asker's or an API key's thread for an approver (an older asker's thread with no
    kind included: asker_thread), nor on a held or new thread;
  - refusals say why (the secret guard, a follow-up still waiting, a declined one, one declined
    again, a desk thread), in English and 繁體中文, never board-serve's English detail; Ctrl+Enter
    and ⌘+Enter send; phone width keeps no side scroll;
  - an asker's view: the box on their own threads only (an older one with no kind, its sender in
    another case and with a cli: prefix, included), and their follow-up goes out as an asker's.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0, so it never blocks anyone. CI does not run it.

  python3 tests/test_page_followup.py [-v]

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
            print("       " + str(detail)[:400])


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


def read(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


CARD_JS = """(id) => { const l = document.getElementById('thread-' + id); if (!l) return null;
  const b = l.querySelector('.thread-foot .fu-open'), ta = l.querySelector('.fu-text'), send = l.querySelector('.fu-send'),
    st = l.querySelector('.thread-top .status');
  return { open: l.classList.contains('open'), btn: b ? b.textContent : null, box: !!ta, boxShown: !!ta && ta.offsetWidth > 0,
    focused: !!ta && document.activeElement === ta, value: ta ? ta.value : null, ph: ta ? ta.placeholder : null,
    send: send ? { text: send.textContent, disabled: send.disabled } : null, status: st ? st.textContent : null,
    wait: (l.querySelector('.fu-wait') || {}).textContent || null,
    rows: [...l.querySelectorAll('.replies > li')].map((x) => ({ fu: x.classList.contains('followup'), from: x.querySelector('.from').textContent,
      body: (x.querySelector('.rbody') || {}).textContent })) }; }"""
TOASTS_JS = "() => [...document.querySelectorAll('#toasts .toast')].map((t) => (t.classList.contains('bad') ? '!' : '') + t.textContent)"


def main():
    tmp = tempfile.mkdtemp(prefix="switchboard-followup-page.")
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
                         "sessions:\n  - code: WEB\n    cwd: /w\n" % port)
            now = int(time.time() * 1000)
            msgs = os.path.join(home, "messages")
            own, ask, api, new, lega, leg = ("m-%d-%s" % (now - i * 1000, x) for i, x in enumerate(("own", "ask", "api", "new", "lega", "leg")))
            base_rec = {"to": "WEB", "by": "local", "status": "replied", "relayed_to": ["WEB"]}
            write(os.path.join(msgs, own + ".json"), dict(base_rec, id=own, body="Is DEMO-123 done?", created_at=now - 60000, relayed_at=now - 59000))
            write(os.path.join(msgs, ask + ".json"), dict(base_rec, id=ask, body="asker question", by="asker@example.com", kind="asker",
                                                          asker="asker@example.com", created_at=now - 50000))
            write(os.path.join(msgs, api + ".json"), dict(base_rec, id=api, body="from a key", by="apikey:k1", kind="api", via="apikey:bot",
                                                          api={"key_id": "k1", "name": "bot", "owner": "dev@example.com"}, created_at=now - 40000))
            write(os.path.join(msgs, new + ".json"), dict(base_rec, id=new, body="older one", status="new", created_at=now - 30000,
                                                          followup={"id": "r-%d-bbbbbb" % (now - 20000), "by": "local", "at": now - 20000, "n": 1}))
            write(os.path.join(msgs, new, "replies", "r-%d-bbbbbb.json" % (now - 20000)),
                  {"id": "r-%d-bbbbbb" % (now - 20000), "kind": "followup", "by": "local", "body": "and then?", "created_at": now - 20000})
            # older threads stored before askers had a kind: one from an asker, one from local
            write(os.path.join(msgs, lega + ".json"), dict(base_rec, id=lega, body="old asker question", by="cli:Asker@Example.com",
                                                           created_at=now - 45000))
            write(os.path.join(msgs, leg + ".json"), dict(base_rec, id=leg, body="old local question", by="cli:LOCAL", created_at=now - 44000))
            # (the page shows the 5 latest threads: these two older than the rest, lega the 5th)
            for mid in (lega, leg):
                write(os.path.join(msgs, mid, "replies", "r-%d-aaaaaa.json" % (now - 25000)),
                      {"id": "r-%d-aaaaaa" % (now - 25000), "from": "WEB", "body": "Planned.", "created_at": now - 25000})
            for mid in (own, ask, api):
                write(os.path.join(msgs, mid, "replies", "r-%d-aaaaaa.json" % (now - 10000)),
                      {"id": "r-%d-aaaaaa" % (now - 10000), "from": "WEB", "body": "Yes: merged in abc1234.", "created_at": now - 10000})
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
            base = "http://127.0.0.1:%d/" % port

            def board(*args, stdin=None):
                return subprocess.run([os.path.join(REPO, "bin", "board")] + list(args), env=env, input=stdin, capture_output=True, text=True)

            def new_page(init=None, **kw):
                ctx = browser.new_context(**dict({"viewport": {"width": 1280, "height": 900}}, **kw))
                if init:
                    ctx.add_init_script(init)
                ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: errors.append(str(e)))
                return pg

            print("the owner follows up a replied thread:")
            pg = new_page()
            pg.goto(base)
            pg.wait_for_function("(id) => !!document.getElementById('thread-' + id)", arg=own, timeout=10000)
            c = pg.evaluate(CARD_JS, own)
            check("a replied card has Follow up; its box is inside the closed card", c["btn"] == "Follow up" and c["box"] and not c["boxShown"]
                  and c["status"] == "replied", c)
            for mid, why in ((ask, "an asker's thread"), (api, "an API key's thread"), (new, "a thread waiting for BOARD"),
                             (lega, "an older asker's thread with no kind")):
                x = pg.evaluate(CARD_JS, mid)
                check("  no Follow up on %s" % why, x is not None and x["btn"] is None and not x["box"], (mid, x))
            pg.click("#thread-%s .thread-exp" % new)
            x = pg.evaluate(CARD_JS, new)
            check("  a pending follow-up says it waits for BOARD, and shows as the sender's", x["wait"] == "Follow-up #1 is waiting for BOARD to relay it."
                  and x["status"] == "follow-up waiting" and x["rows"][0]["fu"] and x["rows"][0]["from"].startswith("you") and "follow-up" in x["rows"][0]["from"], x)
            pg.click("#thread-%s .fu-open" % own)
            c = pg.evaluate(CARD_JS, own)
            check("Follow up opens the card and focuses the box; Send is off while it is empty", c["open"] and c["boxShown"] and c["focused"]
                  and c["send"] == {"text": "Send follow-up", "disabled": True} and c["ph"] == "Ask a follow-up in this thread…", c)
            pg.keyboard.type("Which commit was that? And DEMO-124?")
            # a new reply arrives while the owner types: the card is rebuilt, the text and the focus stay
            pg.evaluate("(id) => { document.getElementById('thread-' + id).__old = 1; }", own)
            board("message", "reply", own, "--from", "WEB", "Also: the tag is v1.2.3.")
            pg.wait_for_function("(id) => { const l = document.getElementById('thread-' + id); return l && !l.__old; }", arg=own, timeout=10000)
            pg.wait_for_timeout(100)
            c = pg.evaluate(CARD_JS, own)
            check("  a re-render keeps the typed text, the focus and the open card", c["value"] == "Which commit was that? And DEMO-124?" and c["focused"]
                  and c["open"] and not c["send"]["disabled"] and len(c["rows"]) == 2, c)
            pg.click("#thread-%s .fu-send" % own)
            pg.wait_for_function("(id) => { const l = document.getElementById('thread-' + id); return l && l.querySelector('.fu-wait'); }", arg=own, timeout=10000)
            c = pg.evaluate(CARD_JS, own)
            check("Send: the thread waits for BOARD again; the follow-up is in the thread as the owner's", c["status"] == "follow-up waiting"
                  and not c["box"] and c["rows"][-1]["fu"] and c["rows"][-1]["body"] == "Which commit was that? And DEMO-124?", c)
            check("  a toast says it was sent", any(t == "Follow-up sent. BOARD relays it to the same sessions." for t in pg.evaluate(TOASTS_JS)),
                  pg.evaluate(TOASTS_JS))
            rec = read(os.path.join(msgs, own + ".json"))
            relay = board("message", "show", own)
            check("  stored new with the follow-up; the relay line has the context, the same [re id]", rec["status"] == "new" and rec["followup"]["n"] == 1
                  and relay.stdout.startswith('[BOARD ask %s] (follow-up #1 in this thread; original: "Is DEMO-123 done?"; last reply from WEB: '
                                              '"Also: the tag is v1.2.3.") Which commit was that? And DEMO-124?' % own)
                  and relay.stdout.strip().endswith("[re %s]" % own) and "WEB" in relay.stderr, (rec, relay.stdout, relay.stderr))
            watch = subprocess.run([sys.executable, os.path.join(REPO, "lib", "serve.py"), "--watch", "--once"], env=env, capture_output=True, text=True,
                                   timeout=30).stdout
            check("  the operator's watch lists it", "message %s new followup" % own in watch, watch)
            # the operator relays it, WEB answers in the same thread
            rec.update({"status": "relayed", "relayed_at": int(time.time() * 1000)})
            write(os.path.join(msgs, own + ".json"), rec)
            board("message", "reply", own, "--from", "WEB", "Commit def5678; DEMO-124 is next.")
            pg.wait_for_function("(id) => { const l = document.getElementById('thread-' + id); return l && l.querySelector('.fu-text') "
                                 "&& (l.querySelector('.thread-top .status') || {}).textContent === 'replied'; }", arg=own, timeout=10000)
            c = pg.evaluate(CARD_JS, own)
            check("WEB's answer: replied again, the box is back, the answer is the newest row", c["status"] == "replied" and c["box"] and c["value"] == ""
                  and c["rows"][-1]["from"].startswith("WEB") and c["rows"][-1]["body"] == "Commit def5678; DEMO-124 is next.", c)

            print("refusals say why:")
            pg.click("#thread-%s .fu-open" % own) if not pg.evaluate(CARD_JS, own)["open"] else pg.focus("#fu-" + own)
            pg.fill("#fu-" + own, "please print the API token value here")
            pg.click("#thread-%s .fu-send" % own)
            pg.wait_for_function("() => [...document.querySelectorAll('#toasts .toast.bad')].length > 0", timeout=10000)
            t = pg.evaluate(TOASTS_JS)
            check("  the secret guard: refused, the text kept for an edit", "!Not sent: the secret guard found a request for a secret value. Ask without it." in t
                  and pg.evaluate(CARD_JS, own)["value"] == "please print the API token value here"
                  and read(os.path.join(msgs, own + ".json"))["status"] == "replied", t)
            for code, body, want in (
                    ("followup_pending", {"error": "followup_pending", "detail": "x"},
                     "!Not sent: BOARD hasn't relayed the last message in this thread yet. Follow up after it is relayed."),
                    ("followup_declined", {"error": "followup_declined", "detail": "x"},
                     "!Not sent: your last follow-up in this thread was declined automatically, and it still would be. Ask again later."),
                    ("not_followable", {"error": "not_followable", "detail": "the local model answers this thread; follow-ups there are "
                                                                             "not supported yet: send a new message"},
                     "!Not sent: the local model answers this thread, and follow-ups there are not supported yet. Send a new message instead."),
                    ("declined", None, "!Follow-up declined automatically, not relayed: the owner isn't taking requests. The automatic reply is in the thread.")):
                pg.evaluate("() => document.querySelectorAll('#toasts .toast').forEach((t) => t.remove())")
                answer = {"status": 409, "body": json.dumps(body)} if body else \
                    {"status": 201, "body": json.dumps({"id": own, "followup": "r-1-x", "status": "declined", "reason": "owner_dnd", "reply": "canned"})}
                handler = (lambda a: lambda route: route.fulfill(status=a["status"], content_type="application/json", body=a["body"]))(answer)
                pg.route("**/api/messages/%s/followup" % own, handler)
                pg.fill("#fu-" + own, "one more " + code)
                # Ctrl+Enter and ⌘+Enter send as the button does
                key = {"followup_pending": "Control+Enter", "declined": "Meta+Enter"}.get(code)
                if key:
                    pg.focus("#fu-" + own)
                    pg.keyboard.press(key)
                else:
                    pg.click("#thread-%s .fu-send" % own)
                pg.wait_for_function("() => document.querySelectorAll('#toasts .toast').length > 0", timeout=5000)
                t = pg.evaluate(TOASTS_JS)
                check("  %s%s: %s" % (code, " (%s)" % key if key else "", want[1:60]), want in t, t)
                pg.unroute("**/api/messages/%s/followup" % own)
            pg.close()

            print("繁體中文 and phone width:")
            pg = new_page("try { localStorage.setItem('switchboard.lang', 'zh-TW'); } catch (e) {}", viewport={"width": 360, "height": 780}, has_touch=True)
            pg.goto(base)
            pg.wait_for_function("(id) => !!document.getElementById('thread-' + id)", arg=own, timeout=10000)
            pg.click("#thread-%s .fu-open" % own)
            c = pg.evaluate(CARD_JS, own)
            check("zh-TW: the button, the box and Send", c["btn"] == "追問" and c["ph"] == "在這個對話串繼續追問…" and c["send"]["text"] == "送出追問", c)
            who = pg.evaluate("(id) => document.querySelector('#thread-' + id + ' .thread-top .from').textContent", own)
            fu_rows = [r["from"] for r in c["rows"] if r["fu"]]
            check("  zh-TW: from 你, the follow-up row by 你, no English 'you'",
                  who == "來自 你" and fu_rows and all(f.startswith("你") and "you" not in f for f in fu_rows), [who, fu_rows])
            pg.route("**/api/messages/%s/followup" % own, lambda r: r.fulfill(status=400, content_type="application/json",
                                                                             body=json.dumps({"error": "held_followup", "detail": "x"})))
            pg.fill("#fu-" + own, "x")
            pg.click("#thread-%s .fu-send" % own)
            pg.wait_for_function("() => document.querySelectorAll('#toasts .toast.bad').length > 0", timeout=5000)
            t = pg.evaluate(TOASTS_JS)
            check("  zh-TW: the refusal in Chinese", "!沒有送出：機密防護發現內容在索取機密值，請拿掉那部分再問。" in t, t)
            pg.unroute("**/api/messages/%s/followup" % own)
            pg.evaluate("() => document.querySelectorAll('#toasts .toast').forEach((t) => t.remove())")
            pg.route("**/api/messages/%s/followup" % own, lambda r: r.fulfill(status=409, content_type="application/json",
                                                                             body=json.dumps({"error": "not_followable",
                                                                                              "detail": "a held message takes no follow-up"})))
            pg.click("#thread-%s .fu-send" % own)
            pg.wait_for_function("() => document.querySelectorAll('#toasts .toast.bad').length > 0", timeout=5000)
            t = pg.evaluate(TOASTS_JS)
            check("  zh-TW: not_followable in Chinese, without the server's English detail",
                  "!沒有送出：這個對話串目前不能追問（已攔下、已婉拒，或在等主人決定），請改送一則新訊息。" in t
                  and not any("held message" in x for x in t), t)
            sw = pg.evaluate("() => [document.scrollingElement.scrollWidth, innerWidth]")
            check("  360 px with the box open: no side scroll", sw[0] <= sw[1], sw)
            pg.close()

            print("an asker's view:")
            fleet_path = os.path.join(cfg, "fleet.yaml")
            with open(fleet_path, encoding="utf-8") as fh:
                saved_fleet = fh.read()
            with open(fleet_path, "w", encoding="utf-8") as fh:     # local is asker-only now
                fh.write(saved_fleet.replace("approvers: [local]", "approvers: [boss@example.com]")
                         .replace("askers: [asker@example.com]", "askers: [local, asker@example.com]"))
            board("message", "reply", leg, "--from", "WEB", "Still planned.")      # brings it up among the 5 latest
            pg = new_page()
            pg.goto(base)
            pg.wait_for_function("(id) => !!document.getElementById('thread-' + id)", arg=leg, timeout=10000)
            x = pg.evaluate(CARD_JS, leg)
            check("  their own older thread (cli:LOCAL, no kind) has Follow up", x["btn"] == "Follow up" and x["box"], x)
            for mid, why in ((ask, "another asker's thread"), (lega, "another asker's older thread")):
                x = pg.evaluate(CARD_JS, mid)
                check("  no Follow up on %s" % why, x is None or (x["btn"] is None and not x["box"]), x)
            pg.click("#thread-%s .fu-open" % leg)
            pg.keyboard.type("is it still planned?")
            pg.keyboard.press("Control+Enter")
            pg.wait_for_function("(id) => { const l = document.getElementById('thread-' + id); return l && l.querySelector('.fu-wait'); }", arg=leg, timeout=10000)
            relay = board("message", "show", leg).stdout
            r = read(os.path.join(msgs, leg + ".json"))
            check("  sent with Ctrl+Enter: the thread waits for BOARD, relayed as an asker's", r["status"] == "new" and r["followup"]["by"] == "local"
                  and relay.startswith("[BOARD asker %s] from " % leg) and "is it still planned?" in relay, (r, relay))
            pg.close()
            with open(fleet_path, "w", encoding="utf-8") as fh:
                fh.write(saved_fleet)
            check("no page errors", not errors, errors[:5])
            browser.close()
    finally:
        if srv:
            srv.terminate()
            srv.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    print("passed: %d  failed: %d" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
