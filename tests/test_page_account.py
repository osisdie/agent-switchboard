#!/usr/bin/env python3
"""tests/test_page_account.py — optional headless check of the account-switch controls in
artifact/board.html: the "Account switch: waiting to continue" chip, the owner's "Continue on this
account" row (with a confirm step; only when both accounts are in the same organisation, else
"Answer in the session"), the banner with "Continue all on this account", and the operator
banners' "Operator session is waiting on an account-switch dialog". Non-owners see the chip and
the texts only.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0, so it never blocks anyone. CI does not run it.

  python3 tests/test_page_account.py [-v]

PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell when the one
playwright expects is not installed. Uses a real bin/board-serve on a temporary BOARD_HOME, with
tests/fake_tmux.py as tmux (no screen: every attempt is refused, nothing sent) and a calm fixture
/proc (tests/fake_proc.py: no `board-serve --watch`); never touches ~/.agent-switchboard.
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


CHIPS_JS = """() => Object.fromEntries([...document.querySelectorAll('.scard')].map((c) => {
  const chip = c.querySelector('.achip');
  return [c.querySelector('.code').textContent, chip ? chip.textContent : null];
}))"""
OVERFLOW_JS = "() => document.scrollingElement.scrollWidth > innerWidth + 1"
CODES = ("CP", "QA", "BOARD")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def events(home, kind):
    try:
        with open(os.path.join(home, "events.jsonl"), encoding="utf-8") as fh:
            return [e for e in (json.loads(x) for x in fh) if e.get("type") == kind]
    except (OSError, ValueError):
        return []


def wait_for(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    return fn()


def proc_start(pid):
    with open("/proc/%d/stat" % pid) as st:
        stat = st.read()
    return str(int(stat[stat.rindex(")") + 2:].split()[19]))


def serve(tmp, owners, lives):
    """board-serve on a fresh BOARD_HOME: CP, QA and BOARD (the operator) run; the last look saw CP
    and BOARD on the dialog (same organisation) and QA on the confirm (another one). The operator's
    heartbeat is an hour old."""
    home, cfg, sess, fbin = (os.path.join(tmp, x) for x in ("home", "config", "sessions", "bin"))
    shutil.rmtree(tmp, ignore_errors=True)
    for d in (home, cfg, sess, fbin):
        os.makedirs(d)
    with open(os.path.join(fbin, "tmux"), "w") as fh:
        fh.write('#!/bin/sh\nexec %s %s "$@"\n' % (sys.executable, os.path.join(REPO, "tests", "fake_tmux.py")))
    os.chmod(os.path.join(fbin, "tmux"), 0o755)
    subprocess.run([sys.executable, os.path.join(REPO, "tests", "fake_proc.py"), os.path.join(tmp, "proc")], check=True)
    port = free_port()
    with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write("owners: %s\napprovers: [local]\nserve:\n  enabled: true\n  port: %d\n"
                 "session_actions:\n  lock_wait_seconds: 1\nsessions:\n%s"
                 % (json.dumps(owners), port, "".join("  - code: %s\n    cwd: /w\n" % c for c in CODES)))
    now = int(time.time() * 1000)
    scan = {}
    for (code, (live, acct)) in zip(CODES, lives):
        sid = "s-" + code.lower()
        with open(os.path.join(sess, "%d.json" % live.pid), "w") as fh:
            json.dump({"pid": live.pid, "sessionId": sid, "name": code, "tmux": "%s:@1.%%4%d" % (code, CODES.index(code)),
                       "status": "idle", "bridgeSessionId": None, "startedAt": 1, "procStart": proc_start(live.pid)}, fh)
        scan[code] = {"sid": sid, "state": None, "since": now - 60000, "at": now,
                      "account": dict(acct, since=now - 120000)}
    with open(os.path.join(home, "resume-scan.json"), "w") as fh:
        json.dump({"at": now, "sessions": scan}, fh)
    with open(os.path.join(home, "operator.json"), "w") as fh:
        json.dump({"heartbeat_at": now - 3600 * 1000, "operator_session": "BOARD"}, fh)
    env = dict(os.environ, BOARD_HOME=home, BOARD_CONFIG_DIR=cfg, CLAUDE_SESSIONS_DIR=sess,
               CLAUDE_JSON=os.path.join(home, "no-claude.json"), PATH=fbin + os.pathsep + os.environ["PATH"],
               BOARD_PROC_ROOT=os.path.join(tmp, "proc"))
    for k in list(env):
        if k.startswith(("SLACK_", "SMTP_", "ALERT_", "LINE_", "AWS_", "BOARD_PUBLIC_URL", "BOARD_NOW_MS", "TMUX", "FAKE_TMUX")):
            env.pop(k)
    env.update({"ALERT_DESKTOP": "0", "BOARD_ACTIONS_AUTO": "0", "FAKE_TMUX_LOG": os.path.join(tmp, "tmux.log")})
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
    return proc, "http://127.0.0.1:%d" % port, home


def sent_keys(tmp):
    try:
        with open(os.path.join(tmp, "tmux.log"), encoding="utf-8") as fh:
            return [x for x in fh if x.startswith("send-keys")]
    except OSError:
        return []


def card(page, code):
    return page.locator(".scard", has=page.locator(".code", has_text=code)).first


def open_card(page, code):
    c = card(page, code)
    c.locator(".scard-toggle").click()
    c.locator(".acct-ctl").wait_for(state="visible", timeout=5000)
    return card(page, code)


def chips_ready(page):
    page.wait_for_function("() => document.querySelectorAll('.scard .achip').length >= 3", timeout=10000)


def main():
    tmp = tempfile.mkdtemp(prefix="switchboard-page-account.")
    srv = None
    lives = [subprocess.Popen(["sleep", "300"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in CODES]
    accts = [{"state": "dialog", "same_org": True}, {"state": "confirm", "same_org": False}, {"state": "dialog", "same_org": True}]
    try:
        with sync_playwright() as p:
            exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
            try:
                browser = p.chromium.launch(headless=True, executable_path=exe)
            except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
                print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
                return 0
            ctx = browser.new_context(viewport={"width": 390, "height": 760})
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            chips = lambda: page.evaluate(CHIPS_JS)  # noqa: E731

            print("local adapter (board-serve, owner):")
            srv, base, home = serve(os.path.join(tmp, "a"), ["local"], list(zip(lives, accts)))
            page.goto(base + "/")
            chips_ready(page)
            c = chips()
            check("chip on every session on the dialog", all(c.get(x) == "Account switch: waiting to continue" for x in CODES), c)
            check("  the card says it waits", "Account switch: waiting to continue" in card(page, "CP").locator(".snow").text_content())
            banner = page.locator("#acct-banner")
            banner.wait_for(state="visible", timeout=5000)
            bt = banner.text_content()
            check("banner lists them", "3 sessions waiting on an account-switch dialog:" in bt and all(x in bt for x in CODES), bt)
            check("  another organisation: answer in the session", "Answer in the session for QA" in bt, bt)
            ops = page.locator(".banner .op-acct")
            ops.first.wait_for(state="visible", timeout=5000)
            texts = ops.all_text_contents()
            check("operator banners name the dialog (offline and watch)",
                  len(texts) == 2 and all(t == "Operator session is waiting on an account-switch dialog" for t in texts), texts)
            check("  offline banner", page.locator(".banner.down", has_text="Operator offline since").locator(".op-acct").count() == 1)
            check("  watch banner", page.locator(".banner.down", has_text="Operator watch is not running").locator(".op-acct").count() == 1)
            check("no horizontal scroll", not page.evaluate(OVERFLOW_JS))
            qa = open_card(page, "QA")
            check("other organisation: no button, answer in the session",
                  qa.locator("[data-acct=ask]").count() == 0 and qa.locator("[data-acct=manual]").count() == 1,
                  qa.locator(".acct-ctl").text_content())
            cp = open_card(page, "CP")
            check("same organisation: Continue on this account", cp.locator("[data-acct=ask]").text_content() == "Continue on this account")
            cp.locator("[data-acct=ask]").click()
            card(page, "CP").locator("[data-acct=confirm]").wait_for(state="visible", timeout=5000)
            check("  asks first", "Continue CP on the account now logged in?" in card(page, "CP").locator(".acct-ctl").text_content())
            card(page, "CP").locator("[data-acct=cancel]").click()
            card(page, "CP").locator("[data-acct=ask]").wait_for(state="visible", timeout=5000)
            check("  cancel: back to the button", card(page, "CP").locator("[data-acct=confirm]").count() == 0)
            card(page, "CP").locator("[data-acct=ask]").click()
            card(page, "CP").locator("[data-acct=confirm]").click()
            ev = wait_for(lambda: events(home, "account-continue"))
            check("confirmed → board resume --account CP --by board:local", ev and ev[-1].get("code") == "CP"
                  and ev[-1].get("by") == "board:local", ev)
            check("  the pane shows no dialog here: refused, nothing sent",
                  ev and ev[-1].get("result") == "refused" and not sent_keys(os.path.join(tmp, "a")), (ev, sent_keys(os.path.join(tmp, "a"))))
            audit = [e for e in events(home, "serve") if e.get("action") == "resume"]
            check("  audited with mode account", audit and audit[-1].get("mode") == "account" and audit[-1].get("result") == "ok", audit)
            # the refusal cleared CP's look: the board follows once the collector runs again; until
            # then the banner still offers the rest
            page.click("[data-acct=all]")
            page.locator("[data-acct=all-confirm]").wait_for(state="visible", timeout=5000)
            check("Continue all asks first", "Continue " in page.text_content("#acct-banner") and "on the account now logged in?" in page.text_content("#acct-banner"))
            page.click("[data-acct=all-confirm]")
            audit2 = wait_for(lambda: [e for e in events(home, "serve") if e.get("action") == "resume"][1:])
            check("Continue all → exactly the same-organisation codes shown", audit2 and sorted(audit2[-1].get("codes") or []) in (["BOARD", "CP"], ["BOARD"]),
                  events(home, "serve"))
            check("  never QA", audit2 and "QA" not in (audit2[-1].get("codes") or []), audit2)
            page.evaluate("() => { localStorage.setItem('switchboard.lang', 'zh-TW'); }")
            page.reload()
            page.wait_for_function("() => [...document.querySelectorAll('.scard .achip')].some((c) => c.textContent === '切換帳號：等待繼續')", timeout=10000)
            check("zh-TW: chip and operator line", page.locator(".banner .op-acct").first.text_content() == "Operator session 停在切換帳號的對話框")
            page.evaluate("() => { localStorage.removeItem('switchboard.lang'); }")
            srv.terminate()
            srv.wait()

            print("local adapter (board-serve, not an owner):")
            srv, base, home = serve(os.path.join(tmp, "b"), ["boss@example.com"], list(zip(lives, accts)))
            page.goto("about:blank")
            page.goto(base + "/")
            chips_ready(page)
            check("non-owner: chips shown", all(v == "Account switch: waiting to continue" for k, v in chips().items() if k in CODES), chips())
            page.locator("#acct-banner").wait_for(state="visible", timeout=5000)
            check("  banner text, no Continue all", page.locator("[data-acct=all]").count() == 0)
            check("  operator wording too", page.locator(".banner .op-acct").count() == 2)
            cp = open_card(page, "CP")
            check("  no Continue button", cp.locator("[data-acct=ask]").count() == 0)
            errs = [e for e in errors if "ERR_CONNECTION_REFUSED" not in e]
            check("no page errors", not errs, errs)
    finally:
        if srv:
            srv.terminate()
            srv.wait()
        for live in lives:
            live.kill()          # the sleeps this test started (their recorded pids)
            live.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    print("%d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
