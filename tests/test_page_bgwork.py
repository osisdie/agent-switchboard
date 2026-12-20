#!/usr/bin/env python3
"""tests/test_page_bgwork.py — optional headless check of the "Background work" panel in
artifact/board.html at phone width (390 px):

  - demo: the panel and its nav entry (badge = possible-duplicate groups), the group first with its
    reason and suggested keeper, the per-session lists, a session card's "in background" chip, the
    approver's "Suggest who keeps it", 繁體中文 + dark, no horizontal overflow;
  - a real bin/board-serve: a plain viewer sees kinds, labels and status but no command or prompt
    and no suggest button; an approver (`local`) sees the detail, and the button posts
    /api/bg/suggest, which leaves a board message for the other member;
  - the claude.ai Artifact: a note that background work lives on the self-hosted board.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and exits
0, so it never blocks anyone.

  python3 tests/test_page_bgwork.py [-v]

PLAYWRIGHT_CHROMIUM_EXECUTABLE points at a specific Chromium / headless shell when the one
playwright expects is not installed. Never touches ~/.agent-switchboard.
"""
import glob
import json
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
  const all = (s) => [...document.querySelectorAll(s)];
  return {
    section: vis(q('#bg')), nav: vis(q('#nav-bg-li')),
    badge: vis(q('#nav-bg')) ? q('#nav-bg').textContent : null,
    heading: q('#h-bg').textContent,
    note: vis(q('#bg-note')) ? q('#bg-note').textContent : null,
    empty: vis(q('#bg-empty')) ? q('#bg-empty').textContent : null,
    groups: all('#bg-groups .bg-group .bg-why').map((e) => e.textContent),
    keep: all('#bg-groups .bg-keep > span').map((e) => e.textContent),
    buttons: all('#bg-groups .bg-keep button').length,
    rows: all('#bg-sessions .bg-row .bg-label').map((e) => e.textContent),
    details: all('#bg-sessions .bg-detail').map((e) => e.textContent),
    status: all('#bg-groups .dt-status').map((e) => e.textContent),
    chips: all('.scard .sm-bg').map((e) => e.textContent),
    overflow: document.scrollingElement.scrollWidth > innerWidth + 1,
    rowOverflow: all('#bg .bg-row, #bg .bg-group').some((r) => r.scrollWidth > r.clientWidth + 1),
    bg: q('.bg-row') ? getComputedStyle(q('.bg-row')).backgroundColor : null,
  };
}"""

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


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def write_fleet(cfg, port, approvers):
    with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write("approvers: %s\nserve:\n  enabled: true\n  port: %d\nsessions:\n  - code: API\n    cwd: /w/api\n"
                 "  - code: WEB\n    cwd: /w/web\n" % (approvers, port))


def snapshot(home):
    now = int(time.time() * 1000)
    bgv = {"items": [
        {"code": "API", "session_id": "s-api", "kind": "shell", "id": "b1", "label": "watch MR 12", "label_src": "description",
         "detail": "glab mr view 12 --repo grp/api; sleep 30", "status": "running", "source": "stop",
         "started_at": now - 600000, "targets": ["mr:api!12"], "group": "g-0123456789"},
        {"code": "WEB", "session_id": "s-web", "kind": "monitor", "id": "m1", "label": "MR 12 pipeline", "label_src": "description",
         "detail": "glab mr view 12 -R grp/api", "status": "running", "source": "tool",
         "started_at": now - 1200000, "targets": ["mr:api!12"], "group": "g-0123456789"},
        {"code": "WEB", "session_id": "s-web", "kind": "cron", "id": "c1", "label": "daily notes", "label_src": "prompt",
         "detail": "write the daily notes", "schedule": "0 9 * * *", "recurring": True, "status": "scheduled",
         "source": "stop", "started_at": now - 3600000, "targets": [], "group": None}],
        "groups": [{"id": "g-0123456789", "members": [{"code": "WEB", "kind": "monitor", "id": "m1"},
                                                      {"code": "API", "kind": "shell", "id": "b1"}],
                    "why": "same MR api!12", "why_public": "same MR", "targets": ["mr:api!12"],
                    "cause": {"kind": "target", "target": "MR api!12", "target_kind": "mr", "more": 0, "same_session": False,
                              "keep": {"reason": "repo", "repo": "api"}},
                    "keep_suggested": "API", "keep_why": "API is responsible for api"}]}
    sessions = [{"code": c, "aliases": [c], "state": "working", "status": "busy", "session_id": "s-" + c.lower(),
                 "pid": 1, "updated_at": now, "recent": []} for c in ("API", "WEB")]
    tmp = os.path.join(home, "snapshot.json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"generated_at": now, "sessions": sessions, "decisions": [], "tasks": [], "bg": bgv}, fh)
    os.replace(tmp, os.path.join(home, "snapshot.json"))


def serve(tmp, approvers):
    home, cfg, sess = (os.path.join(tmp, x) for x in ("home", "config", "sessions"))
    for d in (home, cfg, sess):
        os.makedirs(d)
    port = free_port()
    write_fleet(cfg, port, approvers)
    env = dict(os.environ, BOARD_HOME=home, BOARD_CONFIG_DIR=cfg, CLAUDE_SESSIONS_DIR=sess,
               CLAUDE_JSON=os.path.join(home, "no-claude.json"), ALERT_DESKTOP="0")
    for k in list(env):
        if k.startswith(("SLACK_", "SMTP_", "LINE_", "AWS_", "BOARD_PUBLIC_URL", "BOARD_NOW_MS", "BOARD_MOCK")):
            env.pop(k)
    snapshot(home)
    proc = subprocess.Popen([os.path.join(REPO, "bin", "board-serve"), "--quiet"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, "http://127.0.0.1:%d" % port, home


def main():
    tmp = tempfile.mkdtemp(prefix="switchboard-page-bg.")
    srvs = []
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
            check("demo: panel and nav entry", v["section"] and v["nav"], v)
            check("demo: badge = 1 group", v["badge"] == "1", v["badge"])
            check("demo: the group and its reason", v["groups"] == ["same MR orders-api!41"], v["groups"])
            check("demo: suggested keeper by repo", v["keep"] and "API (API is responsible for orders-api)" in v["keep"][0], v["keep"])
            check("demo: approver gets the button", v["buttons"] == 1, v)
            check("demo: rows per session (the Office's crew included: OPS's teammates, agent and workflow)",
                  "Watch the pipeline for MR !41" in v["rows"] and "Certificate rollout dry run" in v["rows"] and len(v["rows"]) == 9, v["rows"])
            check("demo: details for an approver", "write the weekly cost report" in v["details"], v["details"])
            check("demo: card chip", any("in background · possible duplicate" in c for c in v["chips"]), v["chips"])
            check("demo: no overflow", not v["overflow"] and not v["rowOverflow"], v)
            light_bg = v["bg"]
            page.click("#bg-groups .bg-keep button")
            page.wait_for_timeout(200)
            check("demo: suggest -> sent to the other member", view()["status"] == ["Sent to CP. They decide whether to stop theirs."],
                  view()["status"])

            print("demo in 繁體中文, dark:")
            zh = ctx.new_page()
            zh.add_init_script("try { localStorage.setItem('switchboard.lang', 'zh-TW'); localStorage.setItem('switchboard.theme', 'dark'); } catch (e) {}")
            zh.on("pageerror", lambda e: errors.append(str(e)))
            zh.goto(PAGE + "?demo=1")
            zh.wait_for_timeout(600)
            vz = zh.evaluate(VIEW_JS)
            check("zh-TW: heading", vz["heading"] == "背景工作", vz["heading"])
            check("zh-TW: reason", vz["groups"] == ["相同的 MR orders-api!41"], vz["groups"])
            check("zh-TW: keeper", vz["keep"] and "API 負責 orders-api" in vz["keep"][0], vz["keep"])
            check("zh-TW: data stays", "Watch the pipeline for MR !41" in vz["rows"], vz["rows"])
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
            check("artifact: note, no rows", va["section"] and va["note"] and "board bg" in va["note"] and va["rows"] == [], va)
            ap.close()

            print("local board-serve: a plain viewer")
            srv, base, home = serve(os.path.join(tmp, "v"), "[owner@example.com]")
            srvs.append(srv)
            page.goto(base + "/")
            page.wait_for_timeout(1500)
            v = view()
            check("viewer: panel, group, rows", v["section"] and v["groups"] == ["same MR"] and len(v["rows"]) == 3, v)
            check("viewer: no command or prompt", v["details"] == [] and "glab mr view 12" not in page.evaluate("document.body.innerText"), v["details"])
            check("viewer: a prompt label gives way to the kind", "daily notes" not in page.evaluate("document.body.innerText")
                  and "session cron" in page.evaluate("document.body.innerText"))
            check("viewer: a hidden label says so, not the kind twice", "(no description)" in v["rows"], v["rows"])
            check("viewer: note says approvers only", v["note"] and "Only approvers" in v["note"], v["note"])
            check("viewer: no suggest button", v["buttons"] == 0, v)
            check("viewer: card chips", sorted(v["chips"]) == ["1 in background · possible duplicate", "2 in background · possible duplicate"], v["chips"])

            print("local board-serve: an approver")
            srv2, base2, home2 = serve(os.path.join(tmp, "a"), "[local]")
            srvs.append(srv2)
            page.goto(base2 + "/")
            page.wait_for_timeout(1500)
            v = view()
            check("approver: details", "glab mr view 12 -R grp/api" in v["details"], v["details"])
            check("approver: button", v["buttons"] == 1, v)
            page.click("#bg-groups .bg-keep button")
            page.wait_for_timeout(2500)
            v = view()
            check("approver: sent", v["status"] == ["Sent to WEB. They decide whether to stop theirs."], v["status"])
            msgs = []
            for f in glob.glob(os.path.join(home2, "messages", "**", "*.json"), recursive=True):
                with open(f, encoding="utf-8") as fh:
                    m = json.load(fh)
                if isinstance(m, dict) and m.get("to"):
                    msgs.append(m)
            check("approver: a board message to WEB", len(msgs) == 1 and msgs[0]["to"] == "WEB"
                  and '[board bg] possible duplicate: API also runs "watch MR 12"' in msgs[0]["body"]
                  and msgs[0]["by"] == "board:local", msgs)
            check("approver: no overflow", not v["overflow"] and not v["rowOverflow"], v)

            check("no page errors", not errors, errors)
            browser.close()
    finally:
        for s in srvs:
            s.terminate()
            s.wait(10)
        shutil.rmtree(tmp, ignore_errors=True)
    print("\npassed: %d  failed: %d" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
