#!/usr/bin/env python3
"""tests/test_page_releases.py — optional headless check of the "Releases" section in
artifact/board.html:

  - demo, desktop width: the section and its nav entry, one table row per repo, a column per
    environment (production marked), "= latest" / "behind" by tag equality only, the pending note,
    the release link; the production gate box lists the waiting gate with a link to its decision
    card and offers no button at all;
  - demo, phone width (390 px): one stacked card per repo, labels per cell, no horizontal overflow;
    繁體中文 + dark;
  - the claude.ai Artifact: a note that the rows live on the self-hosted board, the gate box stays;
  - links: the tag, commit and env tags link to the server-built code host links (a click opens
    the expected example.com URL), ticket keys in the note link to the tracker, nothing links
    without configuration, and a note with markup stays text;
  - release probes (demo): stage badges per cell (tagged / promoted / pinned / live), the source
    label (probe vs reported), a failed check with its code and the last good time, the
    "Check now" bar and its cooldown after a click; 繁體中文;
  - a real bin/board-serve with probes in fleet.yaml (a fake script): a plain viewer sees the bar
    without the button; an approver presses "Check now" (the trigger is queued, the button turns
    to "Check queued…"), a run of lib/release_probe.py updates the page without a reload (stage
    badges, "checked"), and the button then waits out its cooldown;
  - a real bin/board-serve: a plain viewer (not an approver or release manager) sees the empty
    state and the fleet.yaml hint when no environments are configured; `board release` from a
    terminal shows up without a reload; configuring releases.environments adds the columns.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0, so it never blocks anyone. CI does not run it.

  python3 tests/test_page_releases.py [-v]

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
  const all = (s) => [...document.querySelectorAll(s)];
  const vis = (el) => !!el && !el.closest('[hidden]');
  const rows = all('#rel-body tr');
  return {
    section: vis(q('#releases')), nav: vis(q('#nav-rel-li')),
    badge: vis(q('#nav-rel')) ? q('#nav-rel').textContent : null,
    heading: q('#h-releases').textContent,
    note: vis(q('#rel-note')) ? q('#rel-note').textContent : null,
    empty: vis(q('#rel-empty')) ? q('#rel-empty').textContent : null,
    noenv: vis(q('#rel-noenv')) ? q('#rel-noenv').textContent : null,
    table: vis(q('#rel-wrap')),
    head: all('#rel-head th').map((e) => e.textContent),
    prodHead: all('#rel-head th.prod').map((e) => e.textContent),
    repos: rows.map((r) => r.dataset.repo),
    cells: rows.map((r) => [...r.children].map((td) => td.textContent)),
    labels: rows.length ? [...rows[0].children].map((td) => td.dataset.label) : [],
    chips: all('#rel-body .rel-chip').map((e) => e.textContent),
    pending: all('#rel-body .rel-pending').map((e) => e.textContent),
    links: all('#rel-body a').map((e) => e.getAttribute('href')),
    release: all('#rel-body a').filter((e) => !e.matches('.rel-tag, .rel-ticket, .mono')).map((e) => e.getAttribute('href')),
    tagLinks: all('#rel-body a.rel-tag').map((e) => [e.textContent, e.getAttribute('href'), e.target, e.rel]),
    commitLinks: all('#rel-body .rel-sub a.mono').map((e) => [e.textContent, e.getAttribute('href')]),
    ticketLinks: all('#rel-body a.rel-ticket').map((e) => [e.textContent, e.getAttribute('href'), e.target, e.rel]),
    notes: all('#rel-body .rel-note').map((e) => e.textContent),
    imgs: all('#releases img').length,
    gateWho: q('#rel-gate-who').textContent,
    gateItems: all('#rel-gate-list li').map((e) => e.textContent),
    gateLinks: all('#rel-gate-list a').map((e) => e.getAttribute('href')),
    recent: all('#rel-gate-recent li').map((e) => e.textContent),
    controls: all('#releases .rel-layout button, #releases .rel-layout input, #releases .rel-layout select, #releases .rel-layout textarea').length,
    theadShown: !!q('#rel-table thead') && getComputedStyle(q('#rel-table thead')).display !== 'none',
    rowDisplay: rows.length ? getComputedStyle(rows[0]).display : null,
    overflow: document.scrollingElement.scrollWidth > innerWidth + 1,
    rowOverflow: rows.some((r) => r.scrollWidth > r.clientWidth + 1),
    bg: rows.length ? getComputedStyle(rows[0]).backgroundColor : null,
    stages: rows.map((r) => [...r.children].map((td) => [...td.querySelectorAll('.rel-stage')].map((e) => e.textContent).join('|'))),
    srcs: all('#rel-body .rel-src').map((e) => e.textContent),
    probeErr: all('#rel-body .rel-probe-err').map((e) => e.textContent),
    bar: vis(q('#rel-probe-bar')), barInfo: q('#rel-probe-info').textContent, barMsg: q('#rel-probe-msg').textContent,
    check: vis(q('#rel-check')) ? (q('#rel-check').disabled ? 'disabled' : 'enabled') + ':' + q('#rel-check').textContent : null,
  };
}"""

# The claude.ai viewer stand-in (as in test_page_done_tickets.py): an empty board.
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

FLEET = ("approvers: [owner@example.com]\nrelease_managers: [rm@example.com]\nserve:\n  enabled: true\n"
         "  port: %d\nsessions:\n  - code: API\n    cwd: /w\n  - code: WEB\n    cwd: /w\n")


LINKED = ("releases:\n  environments: [dev, prod]\n  production: prod\n  repos: [{name: api, path: group/api}]\n"
          "  ticket_prefixes: [ABC]\n  links:\n"
          "    tag: 'https://git.example.com/org/{path}/-/tags/{tag}'\n"
          "    commit: 'https://git.example.com/org/{repo}/-/commit/{commit}'\n"
          "    ticket: 'https://tracker.example.com/browse/{key}'\n"
          "tickets:\n  trackers:\n    - name: issues\n      type: http-json\n      base_url: https://issues.example.com\n"
          "      key_pattern: '^WEB-[0-9]+$'\n      get: {path: '/i/{key}', link: 'https://issues.example.com/i/{key}'}\n")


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
        fh.write(FLEET % port)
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
    return proc, "http://127.0.0.1:%d" % port, port, cfg, env


def board(env, *args):
    return subprocess.run([os.path.join(REPO, "bin", "board")] + list(args), env=env, capture_output=True,
                          text=True, timeout=60)


def wait_for(page, cond, timeout_ms=8000):
    end = time.time() + timeout_ms / 1000
    v = page.evaluate(VIEW_JS)
    while not cond(v) and time.time() < end:
        page.wait_for_timeout(200)
        v = page.evaluate(VIEW_JS)
    return v


def main():
    tmp = tempfile.mkdtemp(prefix="switchboard-page-rel.")
    srv = None
    try:
        with sync_playwright() as p:
            exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
            try:
                browser = p.chromium.launch(headless=True, executable_path=exe)
            except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
                print("skipped: cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
                return 0
            errors = []

            def new_page(width, scheme="light", init=None):
                ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme)
                pg = ctx.new_page()
                if init:
                    pg.add_init_script(init)
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and "status of 4" not in m.text and "status of 500" not in m.text else None)
                return pg

            print("demo (desktop width):")
            page = new_page(1280)
            page.goto(PAGE + "?demo=1")
            page.wait_for_timeout(700)
            v = page.evaluate(VIEW_JS)
            check("demo: section and nav entry", v["section"] and v["nav"], v)
            check("demo: header", v["head"] == ["Repo", "Latest", "Summary", "Migrations", "dev", "staging", "prod · production"], v["head"])
            check("demo: production column marked", v["prodHead"] == ["prod · production"], v["prodHead"])
            check("demo: one row per repo", v["repos"] == ["app", "api", "worker"], v["repos"])
            check("demo: table, thead shown", v["table"] and v["theadShown"] and v["rowDisplay"] == "table-row", v)
            check("demo: chips by tag equality", v["chips"] == ["= latest", "= latest", "behind", "= latest", "= latest", "= latest", "= latest"], v["chips"])
            check("demo: pending notes", v["pending"] == ["Pending: release window on Thursday", "Pending: infra ticket open"], v["pending"])
            check("demo: release link", v["release"] == ["#demo-release-app"], v["release"])
            check("demo: tag links", [t[:2] for t in v["tagLinks"]] == [["v2.4.0", "#demo-tag-app"], ["v2.3.1", "#demo-tag-app-prod"]], v["tagLinks"])
            check("demo: commit link", v["commitLinks"] == [["9f1c2ab", "#demo-commit-app"]], v["commitLinks"])
            check("demo: ticket keys in the note link", [t[:2] for t in v["ticketLinks"]] == [["DEMO-7", "#demo-ticket-7"], ["DEMO-6", "#demo-ticket-6"]], v["ticketLinks"])
            check("demo: the note text is unchanged", v["notes"][0] == "DEMO-7, DEMO-6: upload fix, settings redirect", v["notes"])
            check("demo: migrations", [c[3] for c in v["cells"]] == ["1", "0", "3"], v["cells"])
            check("demo: no env reported shows a dash", v["cells"][2][5:] == ["—", "—"], v["cells"][2])
            check("demo: note", v["note"] and "board release" in v["note"], v["note"])
            check("demo: no environments hint hidden", v["noenv"] is None, v["noenv"])
            check("demo gate: who answers", "release managers" in v["gateWho"] or "release manager" in v["gateWho"], v["gateWho"])
            check("demo gate: the waiting gate", len(v["gateItems"]) == 1 and "OPS" in v["gateItems"][0], v["gateItems"])
            check("demo gate: link to its decision card", v["gateLinks"] == ["#dec-d-6-demo"], v["gateLinks"])
            check("demo gate: card exists", page.evaluate("() => !!document.getElementById('dec-d-6-demo')"))
            check("demo gate: recent production approvals", len(v["recent"]) >= 1 and v["recent"][0].startswith("approve"), v["recent"])
            check("demo gate: nav badge counts waiting gates", v["badge"] == "1", v["badge"])
            check("demo: no control in the panel (never approves or deploys)", v["controls"] == 0, v["controls"])
            page.click("#rel-gate-list a")
            page.wait_for_timeout(400)
            check("demo gate: the link goes to the card", page.evaluate("() => location.hash") == "#dec-d-6-demo")
            check("demo: no overflow", not v["overflow"], v)
            check("demo probes: stages per cell", v["stages"][0][1] == "promoted" and v["stages"][0][4:] == ["live", "pinned", "live"], v["stages"])
            check("demo probes: a report without probe evidence has no stage", v["stages"][1][4:] == ["", "", "pinned"], v["stages"][1])
            check("demo probes: source labels", v["srcs"].count("probe") == 4 and v["srcs"].count("last good") == 2 and v["srcs"].count("reported") == 4, v["srcs"])
            check("demo probes: last good cells are dimmed", page.evaluate("() => [...document.querySelectorAll('#rel-body .rel-src.stale')].every((e) => getComputedStyle(e).opacity === '0.6')"))
            check("demo probes: failed check with its code", v["probeErr"] == ["Check failed: timeout"], v["probeErr"])
            check("demo probes: last good time", "last good" in v["cells"][1][0], v["cells"][1][0])
            check("demo probes: the bar and Check now", v["bar"] and "every 60 min" in v["barInfo"] and v["check"] == "enabled:Check now", v)
            page.click("#rel-check")
            page.wait_for_timeout(300)
            v = page.evaluate(VIEW_JS)
            check("demo probes: after a click, a cooldown", v["check"] == "disabled:Check now" and v["barMsg"] == "Checked.", v)

            print("demo (phone width):")
            ph = new_page(390)
            ph.goto(PAGE + "?demo=1")
            ph.wait_for_timeout(700)
            v = ph.evaluate(VIEW_JS)
            check("phone: stacked cards", not v["theadShown"] and v["rowDisplay"] == "block", v)
            check("phone: labels", v["labels"] == ["Repo", "Latest", "Summary", "Migrations", "dev", "staging", "prod · production"], v["labels"])
            check("phone: no overflow", not v["overflow"] and not v["rowOverflow"], v)
            light_bg = v["bg"]
            ph.context.close()

            print("demo in 繁體中文, dark:")
            zh = new_page(390, "dark", "try { localStorage.setItem('switchboard.lang', 'zh-TW'); localStorage.setItem('switchboard.theme', 'dark'); } catch (e) {}")
            zh.goto(PAGE + "?demo=1")
            zh.wait_for_timeout(700)
            vz = zh.evaluate(VIEW_JS)
            check("zh-TW: heading", vz["heading"] == "版本發布", vz["heading"])
            check("zh-TW: chips", "落後" in vz["chips"] and "= 最新" in vz["chips"], vz["chips"])
            check("zh-TW: data stays", vz["repos"] == ["app", "api", "worker"] and "infra ticket open" in " ".join(vz["pending"]), vz)
            check("dark: rows differ from light", vz["bg"] and vz["bg"] != light_bg, (vz["bg"], light_bg))
            check("zh-TW dark: no overflow", not vz["overflow"] and not vz["rowOverflow"])
            check("zh-TW: probe strings", vz["check"] == "enabled:立即檢查" and "已上線" in vz["stages"][0] and vz["probeErr"] == ["檢查失敗：timeout"], vz)
            zh.context.close()

            print("claude.ai Artifact:")
            ap = new_page(390, init=CLAUDE_STUB)
            ap.goto(PAGE)
            ap.wait_for_timeout(900)
            va = ap.evaluate(VIEW_JS)
            check("artifact: note, no rows", va["section"] and va["note"] and "board release --list" in va["note"] and va["repos"] == [], va)
            check("artifact: no empty text, no hint", va["empty"] is None and va["noenv"] is None, va)
            check("artifact: the gate box stays", va["gateItems"] == ["No production gate is waiting."], va["gateItems"])
            ap.context.close()

            print("local board-serve: a plain viewer")
            srv, base, port, cfg, env = serve(os.path.join(tmp, "a"))
            page.goto(base + "/")
            v = wait_for(page, lambda v: v["empty"] is not None)
            check("viewer: section shown", v["section"] and v["nav"], v)
            check("viewer: empty state", v["empty"] and "No releases yet." in v["empty"], v["empty"])
            check("viewer: no environments hint", bool(v["noenv"]) and "releases: { environments:" in v["noenv"], v["noenv"])
            check("viewer: release managers answer", "release manager" in v["gateWho"], v["gateWho"])
            r = board(env, "release", "api", "v1.0.0", "--from", "API", "--note", "WEB-1 login fix",
                      "--url", "https://example.com/releases/v1.0.0", "--migrations", "2")
            check("cli: recorded", r.returncode == 0, r.stderr)
            v = wait_for(page, lambda v: v["repos"] == ["api"])
            check("viewer: the row arrives without a reload", v["repos"] == ["api"] and "WEB-1 login fix" in v["cells"][0][2], v)
            check("viewer: link kept", v["links"] == ["https://example.com/releases/v1.0.0"], v["links"])
            check("viewer: no link config, plain tag and commit", v["tagLinks"] == [] and v["ticketLinks"] == [], v)
            r = board(env, "release", "env", "api", "prod", "v1.0.0", "--from", "API")
            check("cli: env refused without environments", r.returncode == 2 and "releases.environments" in r.stderr, r.stderr)
            with open(os.path.join(cfg, "fleet.yaml"), "a", encoding="utf-8") as fh:
                fh.write("releases:\n  environments: [dev, prod]\n  production: prod\n")
            r = board(env, "release", "env", "api", "prod", "v0.9.0", "--from", "WEB", "--note", "infra ticket open")
            check("cli: env recorded", r.returncode == 0, r.stderr)
            v = wait_for(page, lambda v: "prod · production" in v["head"])
            check("viewer: columns from config", v["head"][4:] == ["dev", "prod · production"] and v["noenv"] is None, v["head"])
            check("viewer: behind + pending", v["chips"] == ["behind"] and v["pending"] == ["Pending: infra ticket open"], v)
            check("viewer: no control in the panel", v["controls"] == 0, v["controls"])
            check("viewer: without probes, no source labels and no probe bar", v["srcs"] == [] and v["stages"] == [["", "", "", "", "", ""]] and not v["bar"], v)
            check("viewer: no overflow", not v["overflow"] and not v["rowOverflow"], v)

            print("local board-serve: the allowlist alone, and a failed fetch")
            with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
                fh.write(FLEET % port + "releases:\n  environments: [dev, prod]\n  production: prod\n  repos: [web, api]\n")
            v = wait_for(page, lambda v: v["repos"] == ["web", "api"])
            check("viewer: a change to releases.repos alone reaches the page", v["repos"] == ["web", "api"], v["repos"])
            # one failed fetch: the error shows, and the next state (an unrelated change) retries
            fails = []

            def fail_once(route):
                if not fails:
                    fails.append(1)
                    route.fulfill(status=500, content_type="application/json", body='{"error": "boom"}')
                else:
                    route.continue_()
            page.route("**/api/releases*", fail_once)
            r = board(env, "release", "web", "v1", "--from", "WEB")
            v = wait_for(page, lambda v: bool(v["note"]) and "Could not load releases" in v["note"])
            check("viewer: a failed fetch shows its error", v["note"] and "Could not load releases" in v["note"], v["note"])
            r = board(env, "ticket", "done", "WEB-1", "--title", "Unrelated", "--from", "WEB")
            check("cli: unrelated state change", r.returncode == 0, r.stderr)
            v = wait_for(page, lambda v: v["note"] is None and v["cells"] and "v1" in v["cells"][0][1])
            check("viewer: recovers on the next state", v["note"] is None and "v1" in v["cells"][0][1], v)
            check("viewer: the release did not cause the retry (still one failure)", fails == [1], fails)
            page.unroute("**/api/releases*")

            print("local board-serve: links from fleet.yaml")
            with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
                fh.write(FLEET % port + LINKED)
            note = "ABC-12, WEB-3: fix <img src=x onerror=\"window.__pwn=1\"> (ABC-12.) XABC-1"
            r = board(env, "release", "api", "v1.0.0-rc.5", "--from", "API", "--commit", "abcdef1234", "--note", note)
            check("cli: linked release recorded", r.returncode == 0, r.stderr)
            r = board(env, "release", "env", "api", "prod", "v1.0.0-rc.4", "--from", "API", "--note", "waiting on ABC-9")
            v = wait_for(page, lambda v: len(v["tagLinks"]) == 2 and len(v["ticketLinks"]) >= 3)
            check("links: tag hrefs from the server", [t[:2] for t in v["tagLinks"]] == [
                ["v1.0.0-rc.5", "https://git.example.com/org/group/api/-/tags/v1.0.0-rc.5"],
                ["v1.0.0-rc.4", "https://git.example.com/org/group/api/-/tags/v1.0.0-rc.4"]], v["tagLinks"])
            check("links: new tab, noopener noreferrer", all(t[2] == "_blank" and t[3] == "noopener noreferrer" for t in v["tagLinks"] + v["ticketLinks"]), v)
            check("links: commit", v["commitLinks"] == [["abcdef1", "https://git.example.com/org/api/-/commit/abcdef1234"]], v["commitLinks"])
            check("links: ticket keys", [t[:2] for t in v["ticketLinks"]] == [
                ["ABC-12", "https://tracker.example.com/browse/ABC-12"], ["WEB-3", "https://issues.example.com/i/WEB-3"],
                ["ABC-12", "https://tracker.example.com/browse/ABC-12"], ["ABC-9", "https://tracker.example.com/browse/ABC-9"]], v["ticketLinks"])
            check("links: the note stays text (no <img>, no handler ran)", v["imgs"] == 0 and "<img src=x" in v["notes"][0]
                  and page.evaluate("() => window.__pwn") is None, v)
            check("links: the note reads the same", v["notes"][0].startswith("ABC-12, WEB-3: fix <img") and v["notes"][0].endswith("(ABC-12.) XABC-1"), v["notes"])
            check("links: the pending note keeps its prefix", v["pending"] == ["Pending: waiting on ABC-9"], v["pending"])
            page.context.route("https://git.example.com/**", lambda route: route.fulfill(status=200, content_type="text/plain", body="ok"))
            with page.expect_popup() as pop:
                page.click("#rel-body a.rel-tag")
            check("links: a click opens the tag page", pop.value.url == "https://git.example.com/org/group/api/-/tags/v1.0.0-rc.5", pop.value.url)
            pop.value.close()
            check("links: no overflow", not v["overflow"] and not v["rowOverflow"], v)

            print("local board-serve: release probes")
            pdir = os.path.join(tmp, "probe-bin")
            os.makedirs(pdir)
            probe = os.path.join(pdir, "probe")
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho '{\"repo\": \"'$1'\", \"tag\": \"v2.0.0\", \"stage\": \"promoted\", "
                         "\"envs\": {\"prod\": {\"tag\": \"v1.9.0\", \"stage\": \"live\"}}}'\n")
            os.chmod(probe, 0o755)
            probes = "  probes:\n    interval_minutes: 60\n    command: {argv: [%s]}\n" % probe
            rel = "releases:\n  environments: [dev, prod]\n  production: prod\n  repos: [api]\n"
            with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
                fh.write(FLEET % port + rel + probes)
            v = wait_for(page, lambda v: v["bar"])
            check("viewer: the probe bar without the button", v["bar"] and v["check"] is None, v)
            with open(os.path.join(cfg, "fleet.yaml"), "w", encoding="utf-8") as fh:
                fh.write((FLEET % port).replace("approvers: [owner@example.com]", "approvers: [local]") + rel + probes)
            page.reload()
            v = wait_for(page, lambda v: v["check"] == "enabled:Check now")
            check("approver: Check now", v["check"] == "enabled:Check now", v)
            page.click("#rel-check")
            v = wait_for(page, lambda v: v["barMsg"] == "Check queued…" and v["check"] == "disabled:Check now")
            check("approver: queued, the button waits", v["barMsg"] == "Check queued…" and v["check"] == "disabled:Check now", v)
            check("approver: the trigger is queued", os.path.exists(os.path.join(env["BOARD_HOME"], "releases", "probe-trigger.json")))
            r = subprocess.run([sys.executable, os.path.join(REPO, "lib", "release_probe.py"), "run"], env=env, capture_output=True, text=True, timeout=60)
            check("run: ok", r.returncode == 0, r.stderr)
            v = wait_for(page, lambda v: v["stages"] and v["stages"][0][1] == "promoted")
            check("approver: stages arrive without a reload", v["stages"] and v["stages"][0][1] == "promoted" and v["stages"][0][5] == "live", v["stages"])
            check("approver: checked time", "checked" in v["cells"][0][0], v["cells"])
            check("approver: the reported tag stays visible", "reported v1.0.0-rc.5" in v["cells"][0][1] or "v2.0.0" in v["cells"][0][1], v["cells"][0])
            check("approver: cooldown after a check", v["check"] == "disabled:Check now" and "again in" in v["barMsg"], v)
            check("probes: no overflow", not v["overflow"] and not v["rowOverflow"], v)

            browser.close()
    finally:
        if srv:
            srv.terminate()
            srv.wait(10)
        shutil.rmtree(tmp, ignore_errors=True)
    check("no page errors", not errors, errors)
    print("%d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
