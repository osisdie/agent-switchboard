#!/usr/bin/env python3
"""tests/test_page_owner_call.py — optional headless check of owner's calls in artifact/board.html,
through a real board-serve: FYI calls (owner-call --fyi) sit under "For your information", outside
the "Needs you" count; the owner marks a call noted (a confirm step in the page, never confirm()),
an FYI with one click, and several at once from the bar (the ones that fail stay selected); an
owner's call never offers "Mark answered in session"; advice from its advisor alone says the
committee cannot decide it; zh-TW. The default options show translated (the answer sent is the
stored English text), an older card's "I'll handle it" shows in today's words (never "old"),
"<CODE> replied in the thread" and "may be out of date" chips, out-of-date calls sorted after the
fresh ones under their own heading, the "(of which N owner's calls)" count, the FYI count and a
Select all that says it includes the FYIs, and "Make it a notice" (a confirm step in the page)
moves a decision under For your information. A card's headline is the asker's words (the stored
question in its tooltip), with whose words they are (untrusted), the message and the advisor on a
smaller line after them; the noted bar never prints "null". The zh-TW confirms say "not a
decision" once.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and exits 0.
CI does not run it. PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell.
Uses a temporary BOARD_HOME under /tmp; never touches ~/.agent-switchboard.

  python3 tests/test_page_owner_call.py [-v]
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
BOARD = os.path.join(REPO, "bin", "board")
VERBOSE = "-v" in sys.argv[1:]

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("skipped: python playwright is not installed")
    sys.exit(0)

passed = failed = 0
PAGE_FILE = os.path.join(REPO, "artifact", "board.html")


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


VIEW_JS = """() => {
  const ids = (sel) => [...document.querySelectorAll(sel)].map((c) => c.id.slice(4));
  const fyi = document.getElementById('fyi');
  const bar = document.getElementById('noted-bar');
  return { needs: document.getElementById('needs-n').textContent, pending: ids('#dec-list .dcard'),
    fyiShown: !!fyi && !fyi.hidden, fyi: ids('#fyi-list .dcard'), fyiHead: fyi.querySelector('h3 [data-i18n]').textContent,
    fyiN: document.getElementById('fyi-n').textContent, sub: document.getElementById('needs-sub').textContent,
    barShown: !bar.hidden, bar: bar.textContent, scrollW: document.scrollingElement.scrollWidth, vw: innerWidth };
}"""


def zh_repeats():
    """zh-TW strings that say "not a decision" (不是決定 / 不算決定) more than once."""
    import re
    with open(PAGE_FILE, encoding="utf-8") as fh:
        page = fh.read()
    vals = re.findall(r'^\s*"(?:[^"\\]|\\.)*": "((?:[^"\\]|\\.)*)",?$', page, re.M)
    return [v for v in vals if len(re.findall("(?:不是|不算)決定", v)) > 1 or v.count("不是決定") + v.count("沒有做決定") > 1]


def main():
    bad = zh_repeats()
    check("zh-TW: no string says 'not a decision' twice", not bad, bad)
    tmp = tempfile.mkdtemp(prefix="switchboard-owner-call-page.", dir="/tmp")
    srv = None
    try:
        home, cfg, sess = (os.path.join(tmp, x) for x in ("home", "config", "sessions"))
        for x in (home, cfg, sess):
            os.makedirs(x)
        port = free_port()
        with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
            fh.write("approvers: [local]\naskers: [ann@example.com]\nserve:\n  enabled: true\n  port: %d\n"
                     "sessions:\n  - {code: API, cwd: /a}\n  - {code: WEB, cwd: /w}\n" % port)
        env = dict(os.environ, BOARD_HOME=home, BOARD_CONFIG_DIR=cfg, CLAUDE_SESSIONS_DIR=sess, ALERT_DESKTOP="0",
                   BOARD_COMMITTEE_TEST="1")
        for k in ("TMUX", "TMUX_PANE", "SLACK_WEBHOOK_URL", "BOARD_PUBLIC_URL"):
            env.pop(k, None)
        os.environ.update({k: env[k] for k in ("BOARD_HOME", "BOARD_CONFIG_DIR", "CLAUDE_SESSIONS_DIR", "ALERT_DESKTOP",
                                               "BOARD_COMMITTEE_TEST")})
        sys.path.insert(0, os.path.join(REPO, "lib"))
        import messages  # noqa: E402
        import owner_call  # noqa: E402

        def board(*args):
            r = subprocess.run([BOARD, *args], env=env, capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise RuntimeError("board %s: %s" % (" ".join(args[:2]), r.stderr.strip()))
            return r.stdout.strip()

        with open("/proc/self/stat", encoding="utf-8") as fh:
            st = fh.read()
        pst = st[st.rindex(")") + 2:].split()[19]
        reg = os.path.join(sess, "%d.json" % os.getpid())

        def as_session(code, *args):
            with open(reg, "w", encoding="utf-8") as fh:
                json.dump({"pid": os.getpid(), "sessionId": "s-" + code, "name": code, "procStart": pst}, fh)
            try:
                return board(*args)
            finally:
                os.unlink(reg)

        def dec(did):
            with open(os.path.join(home, "decisions", did + ".json"), encoding="utf-8") as fh:
                return json.load(fh)

        def call(text, **kw):
            m = messages.create(home, "API", text, "ann@example.com", asker="ann@example.com")
            return owner_call.create(home, m["id"], "BOARD", **kw)[0]

        now = int(time.time() * 1000)
        with open(os.path.join(home, "snapshot.json"), "w", encoding="utf-8") as fh:
            json.dump({"generated_at": now, "sessions": [], "decisions": [], "tasks": []}, fh)
        board("away", "on", "--by", "API", "--said", "back tomorrow")
        d1 = call("please choose the rollout day for the new search page")
        as_session("API", "advise", d1, "--from", "API", "--option", "1", "I can take it: the change is small.")
        d2 = call("please approve the new vendor contract")
        LONG = ("please move the quarterly planning review to next week, because half of the team is at the "
                "offsite and the numbers from finance are not final yet; tell me if that breaks anything")
        dLong = call(LONG)
        f1 = call("please tell the design lead the review moved to 3pm", fyi=True)
        f2 = call("the docs site at example.com is back up", fyi=True)
        f4 = call("DEMO-123 shipped to staging", fyi=True)
        q1 = board("ask", "--from", "API", "Keep the old endpoint as a redirect?", "--option", "Keep", "--option", "Remove")

        srv = subprocess.Popen([os.path.join(REPO, "bin", "board-serve"), "--quiet"], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        base = "http://127.0.0.1:%d/" % port
        no_confirm = "window.__confirms = 0; window.confirm = () => { window.__confirms++; return false; };"

        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True, executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
            except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
                print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
                return 0
            errors = []

            def new_page(width, wait_id, init=""):
                ctx = browser.new_context(viewport={"width": width, "height": 900})
                ctx.add_init_script(no_confirm + init)
                ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
                ctx.route("https://fonts.gstatic.com/**", lambda r: r.fulfill(status=404, body=""))
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.goto(base)
                pg.wait_for_selector("#dec-" + wait_id, timeout=8000)
                pg.wait_for_function("() => !document.getElementById('noted-bar').hidden", timeout=8000)
                return pg

            print("layout:")
            pg = new_page(1280, f2)
            v = pg.evaluate(VIEW_JS)
            check("FYIs are not counted in Needs you", v["needs"] == "4", v)
            check("the decisions list has the calls and the ask, never an FYI", sorted(v["pending"]) == sorted([d1, d2, dLong, q1]), v)
            check("For your information lists the FYIs", v["fyiShown"] and v["fyi"] == [f1, f2, f4], v)
            check("its heading counts them", v["fyiN"] == "(3)", v)
            check("Needs you says how many are owner's calls, and that the FYIs are not counted",
                  v["sub"] == "4 decisions (of which 3 owner's calls) · 3 FYI not counted", v)
            check("Select all says it includes the FYIs (it adds up with Needs you and the FYI count)",
                  pg.text_content("#noted-all") == "Select all (6: 3 to decide + 3 FYI)", pg.text_content("#noted-all"))
            check("the noted bar with nothing ticked prints no null/undefined",
                  "null" not in v["bar"] and "undefined" not in v["bar"] and v["bar"].startswith("Owner's calls: tick"), v["bar"])
            card = pg.evaluate("""(id) => { const c = document.getElementById('dec-' + id), hd = c.querySelector('h3');
              const kids = [...c.children].map((e) => e.className || e.tagName);
              return { head: hd.textContent, cls: hd.className, title: hd.title, src: c.querySelector('.oc-src').textContent,
                after: kids.indexOf('oc-src') === kids.indexOf('oc-head') + 1, words: !!c.querySelector('.oc-words'),
                text: c.innerText }; }""", d1)
            m1 = dec(d1)["message_id"]
            check("an owner's call's headline is what the asker asks", card["cls"] == "oc-head"
                  and card["head"] == "«please choose the rollout day for the new search page»", card)
            check("  the stored question stays in its tooltip", card["title"] == "Owner's call: ann@example.com's request (message %s)" % m1, card)
            check("  a smaller line after it: whose words (untrusted), the message, the advisor",
                  card["after"] and card["src"] == "The asker's words, untrusted · message %s · advisor while you are away: API" % m1, card)
            check("  the boilerplate is gone from in front of the words; short words are not repeated",
                  "Asker's words (untrusted" not in card["text"] and "Advisor while you are away" not in card["text"] and not card["words"], card)
            fy = pg.evaluate("(id) => { const c = document.getElementById('dec-' + id); return [c.querySelector('h3').textContent, c.querySelector('.oc-src').textContent]; }", f2)
            check("  an FYI card too", fy[0] == "«the docs site at example.com is back up»" and fy[1].startswith("The asker's words, untrusted · message "), fy)
            lc = pg.evaluate("(id) => { const c = document.getElementById('dec-' + id); return [c.querySelector('h3').textContent, (c.querySelector('.oc-words') || {}).textContent || '']; }", dLong)
            check("  long words: a clipped headline, the whole words under it",
                  lc[0].startswith("«please move the quarterly planning") and lc[0].endswith("…»") and len(lc[0]) <= 114
                  and lc[1] == LONG, lc)
            opts = pg.evaluate("(id) => [...document.querySelectorAll('#dec-' + id + ' .opts .btn')].map((b) => [b.textContent, b.dataset.answer])", d2)
            check("the four default options, in English",
                  opts == [[o, o] for o in ("I'll handle it myself", "A session handled it — noted", "Pass it to a session", "Decline (say why)")], opts)
            check("the FYI card has one Noted button and no answer controls",
                  pg.evaluate("(id) => { const c = document.getElementById('dec-' + id); return [c.querySelectorAll('.noted-row .btn').length, c.querySelectorAll('.opts, .free, .resolve-row').length]; }", f1) == [1, 0])
            res = pg.evaluate("(ids) => ids.map((id) => !!document.querySelector('#dec-' + id + ' .resolve-row'))", [d1, d2, q1])
            check("no 'Mark answered in session' on an owner's call; still on a plain board ask", res == [False, False, True], res)
            foot = pg.evaluate("(id) => { const a = document.getElementById('adv-' + id); return a ? [a.querySelector('.adv-tag').textContent, a.querySelector('.adv-foot').textContent] : null; }", d1)
            check("advice from the advisor alone: the committee cannot decide it",
                  foot is not None and foot[0] == "advice only · not a decision"
                  and foot[1] == "Only one session gives advice, so the committee cannot decide this for you: it waits for your decision.", foot)

            print("one call noted (confirm step in the page):")
            pg.click("#dec-%s .noted-row .btn" % d2)
            pg.wait_for_selector("#dec-%s .confirm-row" % d2, timeout=4000)
            q = pg.text_content("#dec-%s .confirm-row .q" % d2)
            check("the confirm says it is no decision", "not a decision or an approval" in q, q)
            pg.click("#dec-%s .confirm-row .btn.solid" % d2)
            pg.wait_for_function("(id) => !document.getElementById('dec-' + id)", arg=d2, timeout=8000)
            r = dec(d2)
            check("the call is closed as noted", (r["status"], r.get("owner_call_result"), r.get("noted_by")) == ("relayed", "noted", "board:local"), r)
            pg.wait_for_function("(mid) => [...document.querySelectorAll('#dec-history-list li')].some((li) => li.textContent.includes(mid) && li.querySelector('.status.noted'))", arg=r["message_id"], timeout=8000)
            check("the history shows it as noted", True)

            print("an FYI noted with one click:")
            pg.click("#dec-%s .noted-row .btn" % f1)
            pg.wait_for_function("(id) => !document.getElementById('dec-' + id)", arg=f1, timeout=8000)
            check("the FYI is closed as noted", dec(f1).get("owner_call_result") == "noted")

            print("batch: one gone, one failing:")
            sent = {}

            def fake(status, error):
                def handler(r):
                    sent[r.request.url] = sent.get(r.request.url, 0) + 1
                    r.fulfill(status=status, content_type="application/json", body=json.dumps({"error": error, "detail": error}))
                return handler
            pg.route("**/api/decisions/%s/answer" % f2, fake(409, "gone"))
            pg.route("**/api/decisions/%s/answer" % f4, fake(503, "busy"))
            pg.click("#noted-all")
            pg.wait_for_function("() => document.querySelectorAll('.note-pick:checked').length === 4", timeout=4000)
            pg.click("#noted-ask")
            pg.wait_for_selector("#noted-yes", timeout=4000)
            bar = pg.text_content("#noted-bar")
            check("the bar asks first, in the page, and says it once: no decision",
                  "Mark 4 owner's calls as noted? Each thread only records that you have seen it: not a decision or an approval." in bar, bar)
            during = pg.evaluate("(id) => { document.getElementById('noted-yes').click(); const c = document.getElementById('dec-' + id); return [!!c.querySelector('.noted-row .btn'), c.querySelector('.note-pick').disabled]; }", f4)
            check("while the batch runs, a card in it has no Noted button and its box is locked", during == [False, True], during)
            pg.wait_for_function("() => { const r = document.getElementById('noted-res'); return r && r.textContent.includes('could not be'); }", timeout=8000)
            res = pg.text_content("#noted-res")
            check("the result: noted, already gone, and the one that failed",
                  res == "2 marked noted. Already closed or gone: %s. 1 could not be marked: %s (busy). They stay selected." % (f2, f4), res)
            check("  shown as a failure", pg.evaluate("document.getElementById('noted-res').classList.contains('bad')"))
            pg.wait_for_function("(id) => !document.getElementById('dec-' + id)", arg=d1, timeout=8000)
            pg.wait_for_function("(id) => !document.getElementById('dec-' + id)", arg=dLong, timeout=8000)
            check("the decisions were noted", dec(d1).get("owner_call_result") == "noted" and dec(dLong).get("owner_call_result") == "noted")
            bar = pg.text_content("#noted-bar")
            check("the noted bar after a batch prints no null/undefined", "null" not in bar and "undefined" not in bar, bar)
            picks = pg.evaluate("(ids) => ids.map((id) => document.querySelector('#dec-' + id + ' .note-pick').checked)", [f2, f4])
            check("the gone one leaves the selection; the failed one stays selected", picks == [False, True], picks)
            check("each was sent once", sorted(sent.values()) == [1, 1], sent)
            pg.unroute("**/api/decisions/%s/answer" % f2)
            pg.unroute("**/api/decisions/%s/answer" % f4)
            pg.click("#noted-all")
            pg.click("#noted-ask")
            pg.click("#noted-yes")
            pg.wait_for_function("() => { const r = document.getElementById('noted-res'); return r && r.textContent === '2 marked noted.'; }", timeout=8000)
            bar = pg.text_content("#noted-bar")
            check("  nothing left ticked: still no null/undefined in the bar", "null" not in bar and "undefined" not in bar, bar)
            check("  a clean result is not shown as a failure", not pg.evaluate("document.getElementById('noted-res').classList.contains('bad')"))
            pg.wait_for_function("() => document.getElementById('fyi').hidden", timeout=8000)
            check("retried: noted, the FYI section is gone", dec(f2).get("owner_call_result") == "noted"
                  and dec(f4).get("owner_call_result") == "noted")
            check("confirm() was never called", pg.evaluate("window.__confirms") == 0)
            pg.context.close()

            print("zh-TW, phone width:")
            f3 = call("the office closes early on Friday", fyi=True)
            d5 = call("please pick the launch date")
            pg = new_page(390, f3, "try{localStorage.setItem('switchboard.lang','zh-TW')}catch(e){}")
            pg.check("#dec-%s .note-pick" % d5)
            v = pg.evaluate(VIEW_JS)
            check("zh-TW: the FYI section", v["fyiHead"] == "給你的通知" and v["fyi"] == [f3], v)
            check("zh-TW: the Noted button", pg.text_content("#dec-%s .noted-row .btn" % f3) == "知悉")
            pg.click("#fyi-all")
            pg.wait_for_selector("#noted-yes", timeout=4000)
            check("zh-TW: Mark all noted asks in the page, for the FYI only, saying 'not a decision' once",
                  "要把 1 筆主人裁決標為知悉嗎？每個對話串只會記下你已經看過，不算決定，也不算核可。" in pg.text_content("#noted-bar"), pg.text_content("#noted-bar"))
            check("  the decision ticked before is no longer selected",
                  not pg.evaluate("(id) => document.querySelector('#dec-' + id + ' .note-pick').checked", d5))
            pg.click("#noted-yes")
            pg.wait_for_function("(id) => !document.getElementById('dec-' + id)", arg=f3, timeout=8000)
            check("  only the FYI was noted", dec(f3).get("owner_call_result") == "noted" and dec(d5)["status"] == "pending")
            check("no horizontal scroll at 390px", v["scrollW"] <= v["vw"], v)
            pg.context.close()

            print("options, chips, Make it a notice:")
            m = messages.create(home, "API", "the office network is down Friday evening, does that block you?",
                                "ann@example.com", asker="ann@example.com")
            messages.reply(home, m["id"], "API", "not blocking: nothing deploys that evening")
            dA = owner_call.create(home, m["id"], "BOARD", note="decide whether to move the Friday release anyway")[0]
            dL = call("please review the old report")
            dS = call("please confirm the maintenance window")
            dF = call("the staging site is slow today")
            now = int(time.time() * 1000)
            for did, upd in ((dL, lambda x: x.update(options=["I'll handle it", "Pass it to a session", "Decline (say why)"],
                                                     committee_options=["I'll handle it", "Pass it to a session"])),
                             (dS, lambda x: (x.update(created_at=now - 5 * 86400000), x["request"].update(dates=[now - 2 * 86400000])))):
                x = dec(did)
                upd(x)
                with open(os.path.join(home, "decisions", did + ".json"), "w", encoding="utf-8") as fh:
                    json.dump(x, fh)
            pg = new_page(1280, dF)
            pg.wait_for_selector("#dec-%s .oc-hint" % dS, timeout=8000)
            check("the replied chip", pg.text_content("#dec-%s .oc-replied" % dA) == "API replied in the thread")
            hint = pg.text_content("#dec-%s .oc-hint" % dS)
            check("the may-be-out-of-date chip", hint.startswith("May be out of date: every date it mentions has passed (latest "), hint)
            order = pg.evaluate("() => [...document.querySelectorAll('#dec-list > *')].map((e) => e.classList.contains('dgroup') ? 'HEAD:' + e.textContent : e.id.slice(4))")
            check("the out-of-date call sorts after the fresh ones, under its own heading",
                  order[-2:] == ["HEAD:May be out of date (1): every date it mentions has passed", dS] and all(x in order[:-2] for x in (dA, dL, dF, q1)), order)
            src = pg.evaluate("(id) => [...document.getElementById('dec-' + id).children].map((e) => [e.className, e.textContent])", dA)
            cls = [c for c, _ in src]
            check("the operator's note follows the words and the untrusted line, labelled",
                  "oc-src" in cls and "ctx oc-note" in cls and cls.index("ctx oc-note") == cls.index("oc-src") + 1
                  and dict(src)["ctx oc-note"] == "Operator's note: decide whether to move the Friday release anyway", src)
            check("  no chip on a card with a time ahead or a fresh undated one", not pg.query_selector("#dec-%s .oc-hint" % dF))
            leg = pg.evaluate("(id) => { const b = document.querySelector('#dec-' + id + ' .opts .btn'); return [b.textContent, b.dataset.answer, b.title]; }", dL)
            check("an older card's option shows in today's words, never 'old', with a tooltip, and sends its own text",
                  leg[0] == "I'll handle it myself" and leg[1] == "I'll handle it" and 'original text "I\'ll handle it"' in leg[2], leg)
            check("  no option anywhere is called old", "old option" not in pg.text_content("#dec-list"))
            v = pg.evaluate(VIEW_JS)
            n_oc = pg.evaluate("() => [...document.querySelectorAll('#dec-list .dcard')].filter((c) => c.querySelector('.note-pick')).length")
            check("the count of owner's calls matches the cards", "(of which %d owner's calls)" % n_oc in v["sub"], [v["sub"], n_oc])
            check("no Make it a notice on a board ask", not pg.query_selector("#dec-%s .fyi-btn" % q1))
            pg.click("#dec-%s .fyi-btn" % dF)
            pg.wait_for_selector("#dec-%s .downgrade-row" % dF, timeout=4000)
            q = pg.text_content("#dec-%s .downgrade-row .q" % dF)
            check("the confirm says there will be no decision and it is no answer", "no decision" in q and "not an answer" in q, q)
            pg.fill("#fyi-reason-%s" % dF, "WEB already looked at it")
            pg.click("#dec-%s .downgrade-row .btn.solid" % dF)
            pg.wait_for_selector("#fyi-list #dec-%s" % dF, timeout=8000)
            r = dec(dF)
            check("the call is a notice, still pending, no answer",
                  (r["fyi"], r["status"], r["answer"], r["options"], r["downgraded"]["reason"], r["downgraded"]["by"])
                  == (True, "pending", None, [], "WEB already looked at it", "board:local"), r)
            note = pg.text_content("#dec-%s .note" % dF)
            check("the FYI card says who turned it into a notice and why", note == "Turned into a notice by the owner: WEB already looked at it", note)
            check("  the FYI count follows", pg.text_content("#fyi-n") == "(1)")
            check("confirm() was never called", pg.evaluate("window.__confirms") == 0)
            pg.context.close()

            pg = new_page(1280, dA, "try{localStorage.setItem('switchboard.lang','zh-TW')}catch(e){}")
            opts = pg.evaluate("(id) => [...document.querySelectorAll('#dec-' + id + ' .opts .btn')].map((b) => b.textContent)", dA)
            check("zh-TW: the default options", opts == ["我自己處理", "session 已處理，我知悉", "交給 session 處理", "婉拒（請說明原因）"], opts)
            check("zh-TW: an older card's option in today's words", pg.text_content("#dec-%s .opts .btn" % dL) == "我自己處理")
            check("zh-TW: the headline's untrusted line and the stale heading",
                  pg.text_content("#dec-%s .oc-src" % dA).startswith("asker 的原話（不受信任） · 訊息 ")
                  and pg.text_content("#dec-list .oc-stale-head") == "可能已過期（1）：內文提到的日期都已過", pg.text_content("#dec-list .oc-stale-head"))
            check("zh-TW: the chips", pg.text_content("#dec-%s .oc-replied" % dA) == "API 已在對話串回覆"
                  and pg.text_content("#dec-%s .oc-hint" % dS).startswith("可能已過期：內文提到的日期都已過（最晚 "))
            check("zh-TW: the count", "（其中 " in pg.text_content("#needs-sub"), pg.text_content("#needs-sub"))
            check("zh-TW: the FYI card's note", pg.text_content("#dec-%s .note" % dF) == "已由主人改為通知：WEB already looked at it")
            pg.click('#dec-%s .opts .btn:has-text("session 已處理，我知悉")' % dA)
            pg.wait_for_function("(id) => !document.getElementById('dec-' + id)", arg=dA, timeout=8000)
            check("zh-TW: a translated option sends the stored English text", dec(dA)["answer"] == "A session handled it — noted", dec(dA))
            pg.context.close()
            browser.close()
        check("no page errors", not errors, errors)
    finally:
        if srv:
            srv.terminate()
            try:
                srv.wait(10)
            except subprocess.TimeoutExpired:
                srv.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    print("%d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
