#!/usr/bin/env python3
"""tests/test_page_voice.py — optional headless check of voice in artifact/board.html: 🎤 dictates
into a text field, 🔊 reads shown text aloud, and the Talk panel (a half-duplex prototype).

  - 🎤 next to the Messages composer, a decision's free-text box (the pane form's "Type something"
    and a board ask's answer box) and a thread's follow-up box: the words go in at the caret, the
    field keeps the focus, nothing is sent; interim words show faint; a pane form's 200-character
    box cuts the rest and says so;
  - the board server's recognition (MediaRecorder -> POST /api/voice/stt with the recording's type,
    X-Board and X-Lang): the text comes back into the field; 413 / 429 in the page's words;
  - 🔊 on a decision's question, a reply, what a session says: speechSynthesis gets exactly the shown
    text (a zh-TW voice); a second press or a mic stops it; the server's voice plays from a blob: URL;
  - where the audio goes, next to the mic: Chrome → Google, Edge → Microsoft, the server's label;
  - no mic when neither the browser nor the server can hear; none where the frame forbids the
    microphone (the Artifact); the demo has the browser's voice only (no Talk, no /api/voice);
  - Talk: hold to talk (button or Space) -> an editable transcript -> Send posts /api/messages with
    to=CODE -> the session's reply is read aloud, its first 300 characters and "the full text is on
    the page"; talking again stops the reading;
  - new owner's calls read aloud once when the viewer turns it on;
  - what the page reads by itself (a Talk reply, an owner's call) waits while a mic is open and never
    stops it; a 🔊 press does stop it;
  - a field sent (composer, follow-up, a decision's answer), removed (a card answered elsewhere) or
    hidden takes no more words: its dictation is dropped, a server recording not uploaded;
  - Talk: Send is off while recording and while the server turns speech into text; words added
    while a Send is on its way stay; a picked session that goes offline stays picked, disabled
    ("(offline)"), never replaced by another; Space's recording stops when the window or the panel
    loses the focus;
  - phone width in both themes: no side scroll; zh-TW strings.

The browser's speech objects (SpeechRecognition, speechSynthesis, MediaRecorder, getUserMedia,
Audio) are stubs from an init script; /api/voice/* is answered by page.route, so this runs with or
without the server side of voice.

Needs python playwright and a Chromium it can launch; without them it prints "skipped" and
exits 0, so it never blocks anyone. CI's page-chain job installs both and sets
VOICE_PAGE_REQUIRED=1: then a missing playwright or browser fails (exit 1) instead of skipping.

  python3 tests/test_page_voice.py [-v]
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
PAGE = "file://" + os.path.join(REPO, "artifact", "board.html")
VERBOSE = "-v" in sys.argv[1:]
REQUIRED = os.environ.get("VOICE_PAGE_REQUIRED") == "1"


def skip(why):
    print(("FAIL (VOICE_PAGE_REQUIRED=1): " if REQUIRED else "skipped: ") + why)
    sys.exit(1 if REQUIRED else 0)


try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("python playwright is not installed")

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


# The stubs. window.__VCFG (set before this script) picks what the "browser" has: sr (speech
# recognition), synth (speechSynthesis), rec (MediaRecorder + getUserMedia), noMic (the frame's
# Permissions Policy forbids the microphone). window.__V records what the page did with them.
STUBS = r"""
(() => {
  const C = Object.assign({ sr: true, synth: true, rec: true, noMic: false, bytes: 3000 }, window.__VCFG || {});
  const V = window.__V = { said: [], cancels: 0, recs: [], gum: 0, stops: 0, audio: [], played: 0, paused: 0 };
  const def = (o, k, v) => { try { Object.defineProperty(o, k, { value: v, configurable: true, writable: true }); } catch (e) { /* read-only */ } };
  if (C.sr) {
    class FakeRec {
      constructor() { this.lang = ''; V.recs.push(this); }
      start() { V.active = this; this.on = true; }
      stop() { this.on = false; setTimeout(() => { if (this.onend) this.onend({}); }, 20); }
      abort() { this.on = false; if (this.onerror) this.onerror({ error: 'aborted' }); if (this.onend) this.onend({}); }
    }
    def(window, 'SpeechRecognition', FakeRec); def(window, 'webkitSpeechRecognition', FakeRec);
    V.emit = (text, final) => { const r = [{ transcript: text }]; r.isFinal = !!final; V.active.onresult({ resultIndex: 0, results: [r] }); };
    V.fail = (error) => { V.active.onerror({ error }); V.active.stop(); };
  } else { def(window, 'SpeechRecognition', undefined); def(window, 'webkitSpeechRecognition', undefined); }
  if (C.synth) {
    const voices = [{ name: 'Google US English', lang: 'en-US', localService: false },
      { name: 'Microsoft Hanhan - Chinese (Traditional, Taiwan)', lang: 'zh-TW', localService: true },
      { name: 'Google 國語（臺灣）', lang: 'zh-TW', localService: false }];
    const synth = { q: [], speak(u) { V.said.push({ text: u.text, lang: u.lang, rate: u.rate, voice: u.voice && u.voice.name }); this.q.push(u); },
      cancel() { V.cancels++; const q = this.q; this.q = []; q.forEach((u) => u.onerror && u.onerror({ error: 'interrupted' })); },
      getVoices() { return voices; }, addEventListener() {}, pause() {}, resume() {} };
    V.finish = () => { const q = synth.q; synth.q = []; q.forEach((u) => u.onend && u.onend({})); };
    def(window, 'speechSynthesis', synth);
    def(window, 'SpeechSynthesisUtterance', class { constructor(t) { this.text = t; this.lang = ''; this.rate = 1; this.voice = null; } });
  } else { def(window, 'speechSynthesis', undefined); def(window, 'SpeechSynthesisUtterance', undefined); }
  if (C.rec) {
    class FakeMR {
      constructor(stream, o) { this.mimeType = (o && o.mimeType) || 'audio/webm'; this.state = 'inactive'; V.mr = this; }
      static isTypeSupported(t) { return t.startsWith('audio/webm'); }
      start() { this.state = 'recording'; }
      stop() { this.state = 'inactive'; setTimeout(() => { if (this.ondataavailable) this.ondataavailable({ data: new Blob([new Uint8Array(C.bytes)], { type: this.mimeType }) }); if (this.onstop) this.onstop(); }, 20); }
    }
    def(window, 'MediaRecorder', FakeMR);
    def(navigator, 'mediaDevices', { getUserMedia: async () => { V.gum++; return { getTracks: () => [{ stop() { V.stops++; } }] }; } });
  } else def(window, 'MediaRecorder', undefined);
  def(window, 'Audio', class { constructor(u) { this.src = u; V.audio.push(u); } play() { V.played++; return Promise.resolve(); } pause() { V.paused++; } });
  if (C.noMic) { const pp = { allowsFeature: (f) => f !== 'microphone' }; def(document, 'featurePolicy', pp); def(document, 'permissionsPolicy', pp); }
})();
"""
FAKE_TMUX = "#!/usr/bin/env bash\nexit 0\n"
CFG = {"stt": {"enabled": True, "max_bytes": 2097152, "max_seconds": 60, "label": "local whisper"},
       "tts": {"enabled": True, "max_chars": 2000, "label": "local TTS", "format": "mp3"}}
QS = [{"question": "Which color for the banner?", "header": "Color", "multiSelect": False,
       "options": [{"label": "Red", "description": "warm"}, {"label": "Blue", "description": "cool"}]},
      {"question": "Which size for the banner?", "header": "Size", "multiSelect": False,
       "options": [{"label": "Small", "description": "compact"}, {"label": "Large", "description": "wide"}]}]
DID = "d-1794650400-vq11"
SIDE = """(sel) => { const out = [...document.querySelectorAll(sel)].filter((e) => { const r = e.getBoundingClientRect(); return r.width && r.right > innerWidth + 1; })
  .map((e) => e.tagName + '.' + e.className); return { sw: document.scrollingElement.scrollWidth, vw: innerWidth, out: out.slice(0, 5) }; }"""


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(data if isinstance(data, str) else json.dumps(data))


def main():
    tmp = tempfile.mkdtemp(prefix="sb-voice-page.")
    srv = None
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True, executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
            except Exception as exc:  # noqa: BLE001 - no browser installed: skip, don't fail
                skip("cannot launch Chromium (%s)" % str(exc).splitlines()[0][:160])
            errors = []

            def new_page(cfg=None, pre="", **kw):
                ctx = browser.new_context(**dict({"viewport": {"width": 1280, "height": 900}}, **kw))
                ctx.add_init_script("window.__VCFG = %s;\n%s\n%s" % (json.dumps(cfg or {}), pre, STUBS))
                ctx.route("https://fonts.googleapis.com/**", lambda r: r.fulfill(status=200, content_type="text/css", body=""))
                ctx.route("https://fonts.gstatic.com/**", lambda r: r.fulfill(status=404, body=""))
                pg = ctx.new_page()
                pg.on("pageerror", lambda e: errors.append(str(e)))
                pg.on("console", lambda m: errors.append(m.text) if m.type == "error" and not m.text.startswith("Failed to load resource") else None)
                return pg

            def voice_reqs(pg):
                seen = []
                pg.on("request", lambda r: seen.append(r.url) if "/api/voice/" in r.url else None)
                return seen

            def mic(pg, key):
                return pg.locator('.vmic[data-vmic="%s"]' % key)

            def st(pg, key):
                return pg.evaluate("(k) => { const e = document.querySelector('[data-vst=\"' + k + '\"]'); return e ? e.textContent : null; }", key)

            # ---------------------------------------------------------------- demo
            print("demo: the browser's voice only:")
            pg = new_page()
            seen = voice_reqs(pg)
            pg.goto(PAGE + "?demo=1")
            pg.wait_for_selector("#dec-d-2-demo .vmic", timeout=5000)
            r = pg.evaluate("""() => { const b = document.querySelector('#dec-d-2-demo .free .vmic');
              return { tag: b.tagName, type: b.type, label: b.getAttribute('aria-label'), pressed: b.getAttribute('aria-pressed'), text: b.textContent,
                title: b.title, talk: document.getElementById('talk').hidden, where: document.querySelector('#msg-vbar .vwhere').textContent,
                h3: document.querySelector('#dec-d-2-demo h3').textContent }; }""")
            check("a board ask's answer box has a 🎤: a real button with a name, not pressed, no text of its own",
                  r["tag"] == "BUTTON" and r["type"] == "button" and r["label"] == "Dictate into this field" and r["pressed"] == "false" and r["text"] == "", r)
            check("  the composer's mic says where the audio goes: Chrome → Google", r["where"] == "Browser speech recognition (Chrome → Google)"
                  and "Chrome → Google" in r["title"], r)
            check("  the question's heading is only the question (the 🔊 sits in the meta row)",
                  r["h3"] == "Keep the old settings URL as a redirect, or remove it?", r)
            check("  no Talk panel in the demo (it needs board-serve)", r["talk"], r)
            pg.fill("#ans-d-2-demo", "AB")
            pg.evaluate("() => document.getElementById('ans-d-2-demo').setSelectionRange(1, 1)")
            mic(pg, "ans-d-2-demo").click()
            check("pressing 🎤 starts listening: aria-pressed, a status line", mic(pg, "ans-d-2-demo").get_attribute("aria-pressed") == "true"
                  and "Listening" in st(pg, "ans-d-2-demo") and pg.evaluate("() => window.__V.active.lang") == "zh-TW", st(pg, "ans-d-2-demo"))
            pg.evaluate("() => window.__V.emit('keep the', false)")
            check("  interim words show faint under the field, not in it", pg.evaluate("() => document.querySelector('[data-vst=\"ans-d-2-demo\"] .vint').textContent") == "keep the"
                  and pg.input_value("#ans-d-2-demo") == "AB")
            pg.evaluate("() => window.__V.emit('保留', true)")
            check("  the final words go in at the caret", pg.input_value("#ans-d-2-demo") == "A保留B", pg.input_value("#ans-d-2-demo"))
            mic(pg, "ans-d-2-demo").click()
            pg.wait_for_function("() => document.querySelector('.vmic[data-vmic=\"ans-d-2-demo\"]').getAttribute('aria-pressed') === 'false'")
            r = pg.evaluate("() => ({ focus: document.activeElement.id, toasts: [...document.querySelectorAll('.toast')].map((t) => t.textContent), card: !!document.getElementById('dec-d-2-demo') })")
            check("  pressed again: stops, the focus is back in the field, nothing was answered",
                  r["focus"] == "ans-d-2-demo" and r["card"] and not r["toasts"] and pg.input_value("#ans-d-2-demo") == "A保留B", r)
            mic(pg, "ans-d-2-demo").click()
            pg.evaluate("() => window.__V.fail('not-allowed')")
            pg.wait_for_function("() => document.querySelector('.vmic[data-vmic=\"ans-d-2-demo\"]').getAttribute('aria-pressed') === 'false'")
            check("a blocked microphone says so in the page's words", st(pg, "ans-d-2-demo")
                  == "The microphone is blocked for this page. Allow it in the browser's site settings.", st(pg, "ans-d-2-demo"))

            # 🔊
            pg.click("#dec-d-2-demo .vspk")
            r = pg.evaluate("() => ({ said: window.__V.said.slice(-1)[0], pressed: document.querySelector('#dec-d-2-demo .vspk').getAttribute('aria-pressed'), label: document.querySelector('#dec-d-2-demo .vspk').getAttribute('aria-label') })")
            check("🔊 on a question speaks exactly its text, in a zh-TW voice (Hanhan first)", r["said"]["text"] == "Keep the old settings URL as a redirect, or remove it?"
                  and r["said"]["voice"] == "Microsoft Hanhan - Chinese (Traditional, Taiwan)" and r["said"]["lang"] == "zh-TW" and r["pressed"] == "true"
                  and r["label"] == "Stop reading", r)
            c0 = pg.evaluate("() => window.__V.cancels")
            pg.click("#dec-d-2-demo .vspk")
            check("  a second press stops it", pg.evaluate("() => window.__V.cancels") > c0
                  and pg.get_attribute("#dec-d-2-demo .vspk", "aria-pressed") == "false")
            pg.click("#dec-d-2-demo .vspk")
            c0 = pg.evaluate("() => window.__V.cancels")
            mic(pg, "ans-d-2-demo").click()
            check("  a mic stops the reading (barge-in)", pg.evaluate("() => window.__V.cancels") > c0
                  and pg.get_attribute("#dec-d-2-demo .vspk", "aria-pressed") == "false")
            mic(pg, "ans-d-2-demo").click()
            tid = pg.evaluate("() => { const b = document.querySelector('#threads .replies li:not(.followup) .vspk'); return b ? b.closest('li.thread').id : null; }")
            if tid:
                pg.evaluate("(id) => document.querySelector('#' + id + ' .thread-exp').click()", tid)
                r = pg.evaluate("""(id) => { const li = document.querySelector('#' + id + ' .replies li:not(.followup)'); li.querySelector('.vspk').click();
                  return { said: window.__V.said.slice(-1)[0].text, shown: li.querySelector('.rbody').textContent }; }""", tid)
                check("🔊 on a reply speaks the reply as shown", r["said"] == r["shown"].replace("\n", " ").strip() or r["said"] == " ".join(r["shown"].split()), r)
            else:
                check("the demo has a thread with a reply to read", False)
            pg.click("#board .scard-toggle:has(.code:text-is('API'))")
            pg.wait_for_selector("#board .sdetail .vspk", timeout=3000)
            r = pg.evaluate("""() => { const d = document.querySelector('#board .sdetail:not([hidden])'); d.querySelector('.vspk').click();
              return { said: window.__V.said.slice(-1)[0].text, shown: d.querySelector('q.says').textContent }; }""")
            check("🔊 on a session card speaks what it says", r["said"] == r["shown"] and r["shown"].startswith("The migration is ready"), r)
            mic(pg, "ans-d-2-demo").click()
            n0 = pg.evaluate("() => window.__V.said.length")
            pg.click("#dec-d-2-demo .vspk")
            pg.wait_for_function("() => document.querySelector('.vmic[data-vmic=\"ans-d-2-demo\"]').getAttribute('aria-pressed') === 'false'")
            r = pg.evaluate("(n) => ({ said: window.__V.said.slice(n).map((x) => x.text), on: window.__V.active.on })", n0)
            check("a 🔊 press stops an open mic (the one speech that may) and reads", not r["on"]
                  and r["said"] == ["Keep the old settings URL as a redirect, or remove it?"], r)
            pg.click("#dec-d-2-demo .vspk")
            mic(pg, "msg").click()
            r = pg.evaluate("""() => { document.getElementById('composer').style.display = 'none';
              document.getElementById('vo-rate').dispatchEvent(new Event('change', { bubbles: true }));   // a renderAll
              const out = { on: window.__V.active.on, pressed: document.querySelector('.vmic[data-vmic="msg"]').getAttribute('aria-pressed') };
              document.getElementById('composer').style.display = ''; return out; }""")
            check("a field a render hides (the composer here): its dictation is dropped", r == {"on": False, "pressed": "false"}, r)
            pg.fill("#msg-input", "@API ")
            mic(pg, "msg").click()
            pg.evaluate("() => window.__V.emit('請重跑', true)")
            pg.click("#msg-send")
            r = pg.evaluate("""() => { const on = window.__V.active.on; window.__V.emit('晚到的字', true);
              return { on, v: document.getElementById('msg-input').value, pressed: document.querySelectorAll('.vmic[aria-pressed="true"]').length }; }""")
            check("the composer's Send drops its dictation: late words go nowhere", r == {"on": False, "v": "", "pressed": 0}, r)
            mic(pg, "ans-d-2-demo").click()
            pg.evaluate("() => window.__V.emit('就保留', true)")
            pg.click("#dec-d-2-demo .free .btn.primary")
            r = pg.evaluate("""() => { const on = window.__V.active.on; window.__V.emit('晚到的字', true);
              return { on, pressed: document.querySelectorAll('.vmic[aria-pressed="true"]').length, box: !!document.getElementById('ans-d-2-demo') }; }""")
            check("  a decision's Send answer drops its dictation too", r == {"on": False, "pressed": 0, "box": False}, r)
            pg.close()

            print("demo in 繁體中文; Edge; nothing to hear with:")
            pg = new_page(pre="try { localStorage.setItem('switchboard.lang', 'zh-TW'); } catch (e) {}")
            pg.goto(PAGE + "?demo=1")
            pg.wait_for_selector("#dec-d-2-demo .vmic", timeout=5000)
            r = pg.evaluate("""() => ({ mic: document.querySelector('#dec-d-2-demo .vmic').getAttribute('aria-label'), spk: document.querySelector('#dec-d-2-demo .vspk').getAttribute('aria-label'),
              where: document.querySelector('#msg-vbar .vwhere').textContent, legend: document.querySelector('#acct-voice legend').textContent,
              talk: document.querySelector('#talk summary').textContent.trim(), set: document.getElementById('vo-where').textContent }) """)
            check("zh-TW: the mic, the 🔊, where the audio goes, the settings", r["mic"] == "用說的輸入到這個欄位" and r["spk"] == "朗讀這個問題"
                  and r["where"] == "瀏覽器語音辨識（Chrome → Google）" and r["legend"] == "語音" and r["set"] == "🎤 聲音送到：瀏覽器語音辨識（Chrome → Google）"
                  and r["talk"] == "🎙 和 session 對話（原型）", r)
            pg.close()
            pg = new_page(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")
            pg.goto(PAGE + "?demo=1")
            pg.wait_for_selector("#msg-vbar .vwhere", timeout=5000)
            check("Edge: the audio goes to Microsoft", pg.text_content("#msg-vbar .vwhere") == "Browser speech recognition (Edge → Microsoft)",
                  pg.text_content("#msg-vbar .vwhere"))
            pg.close()
            pg = new_page({"sr": False})
            seen = voice_reqs(pg)
            pg.goto(PAGE + "?demo=1")
            pg.wait_for_selector("#dec-d-2-demo .vspk", timeout=5000)
            r = pg.evaluate("() => ({ mics: document.querySelectorAll('.vmic').length, slot: document.getElementById('msg-vbar').hidden, set: document.getElementById('vo-where').textContent })")
            check("no browser recognition and no server (demo): no mic anywhere, the settings say why", r["mics"] == 0 and r["slot"]
                  and r["set"] == "No speech input here: this browser or this frame does not allow the microphone.", r)
            check("  the demo never asks the board server about voice", not seen, seen)
            pg.close()
            pg = new_page({"noMic": True})
            pg.goto(PAGE + "?demo=1")
            pg.wait_for_selector("#dec-d-2-demo .vspk", timeout=5000)
            check("a frame that forbids the microphone (the Artifact): no mic, the 🔊 stays", pg.evaluate("() => document.querySelectorAll('.vmic').length") == 0)
            pg.close()
            pg = new_page({"noMic": True})
            seen = voice_reqs(pg)
            pg.goto(PAGE)
            pg.wait_for_timeout(600)
            check("the Artifact (no demo, no board-serve): no mic, no Talk, no /api/voice", pg.evaluate(
                "() => document.querySelectorAll('.vmic').length === 0 && document.getElementById('talk').hidden") and not seen, seen)
            pg.close()

            # --------------------------------------------------------- board-serve
            print("board-serve:")
            home, cfg, fbin = (os.path.join(tmp, x) for x in ("home", "config", "bin"))
            for d in (os.path.join(home, "state"), os.path.join(home, "decisions"), cfg, fbin, os.path.join(tmp, "sessions")):
                os.makedirs(d)
            port = free_port()
            write(os.path.join(cfg, "fleet.yaml"), "owners: [local]\napprovers: [local]\nsessions:\n  - code: API\n    cwd: /w\n  - code: WEB\n    cwd: /w\n"
                  "serve:\n  enabled: true\n  port: %d\n" % port)
            now = int(time.time() * 1000)
            write(os.path.join(home, "snapshot.json"), {"generated_at": now, "sessions": [
                {"code": "API", "aliases": ["API"], "state": "working", "updated_at": now},
                {"code": "WEB", "aliases": ["WEB"], "state": "working", "updated_at": now}]})
            msgs = os.path.join(home, "messages")
            own = "m-%d-own" % (now - 60000)
            write(os.path.join(msgs, own + ".json"), {"id": own, "to": "WEB", "by": "local", "status": "replied", "relayed_to": ["WEB"],
                                                      "body": "Is DEMO-123 done?", "created_at": now - 60000, "relayed_at": now - 59000})
            write(os.path.join(msgs, own, "replies", "r-%d-aaaaaa.json" % (now - 10000)),
                  {"id": "r-%d-aaaaaa" % (now - 10000), "from": "WEB", "body": "Yes: merged in abc1234.", "created_at": now - 10000})
            write(os.path.join(home, "decisions", DID + ".json"), {"id": DID, "kind": "question", "source": "pane", "from": "API", "question": QS[0]["question"],
                                                                   "options": [], "questions": QS, "questions_clipped": False, "labels_clipped": False,
                                                                   "pressable": True, "status": "pending", "answer": None, "tool_use_id": "tu_v",
                                                                   "tool_name": "AskUserQuestion", "created_at": now})
            write(os.path.join(fbin, "tmux"), FAKE_TMUX)
            os.chmod(os.path.join(fbin, "tmux"), 0o755)
            proc = os.path.join(tmp, "proc")
            subprocess.run([sys.executable, os.path.join(REPO, "tests", "fake_proc.py"), proc], check=True)
            env = dict(os.environ, BOARD_HOME=home, BOARD_CONFIG_DIR=cfg, CLAUDE_SESSIONS_DIR=os.path.join(tmp, "sessions"), BOARD_PROC_ROOT=proc,
                       ALERT_DESKTOP="0", PATH=fbin + os.pathsep + os.environ.get("PATH", ""),
                       BOARD_COMMITTEE_TEST="1")   # test mode: a browser started under an agent session may still write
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

            def board(*args):
                return subprocess.run([os.path.join(REPO, "bin", "board")] + list(args), env=env, capture_output=True, text=True)

            def serve_page(cfg=None, pre="", voice=CFG, **kw):
                pg = new_page(cfg, pre, **kw)
                if voice is None:
                    pg.route("**/api/voice/config", lambda r: r.fulfill(status=404, content_type="application/json", body=json.dumps({"error": "voice_off", "detail": "off"})))
                else:
                    pg.route("**/api/voice/config", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(voice)))
                posts = []
                pg.on("request", lambda r: posts.append(r.url) if r.method == "POST" and ("/api/messages" in r.url or "/api/decisions" in r.url) else None)
                pg.goto(base)
                pg.wait_for_function("() => !document.getElementById('composer').hidden", timeout=10000)
                return pg, posts

            pg, posts = serve_page()
            pg.wait_for_selector('.vmic[data-vmic="msg"]', timeout=5000)
            pg.fill("#msg-input", "@API ")
            mic(pg, "msg").click()
            pg.evaluate("() => { window.__V.emit('請重跑測試', true); }")
            mic(pg, "msg").click()
            pg.wait_for_function("() => document.querySelector('.vmic[data-vmic=\"msg\"]').getAttribute('aria-pressed') === 'false'")
            pg.wait_for_timeout(200)
            r = pg.evaluate("() => ({ v: document.getElementById('msg-input').value, focus: document.activeElement.id, to: document.getElementById('msg-to-line').textContent })")
            check("the composer: words at the caret, focus back, the To line follows, nothing sent", r["v"] == "@API 請重跑測試" and r["focus"] == "msg-input"
                  and "API" in r["to"] and not posts, (r, posts))
            pg.click("#thread-%s .fu-open" % own)
            fk = "fu-" + own
            pg.wait_for_selector('.vmic[data-vmic="%s"]' % fk, timeout=3000)
            mic(pg, fk).click()
            pg.evaluate("() => window.__V.emit('Which commit?', true)")
            mic(pg, fk).click()
            pg.wait_for_timeout(150)
            r = pg.evaluate("(id) => ({ v: document.getElementById('fu-' + id).value, send: document.querySelector('#thread-' + id + ' .fu-send').disabled, focus: document.activeElement.id })", own)
            check("a follow-up box: the words go in, Send turns on, nothing sent", r["v"] == "Which commit?" and not r["send"] and r["focus"] == fk and not posts, (r, posts))
            pk = "dec-%s|q2" % DID
            pg.wait_for_selector('.vmic[data-vmic="%s"]' % pk, timeout=3000)
            mic(pg, pk).click()
            long = "大" * 150 + " and " + "x" * 95
            pg.evaluate("(t) => window.__V.emit(t, true)", long)
            r = pg.evaluate("(k) => ({ v: document.querySelector('[data-vkey=\"' + k + '\"]').value, st: document.querySelector('[data-vst=\"' + k + '\"]').textContent })", pk)
            mic(pg, pk).click()
            pg.wait_for_timeout(150)
            r2 = pg.evaluate("(k) => ({ st: document.querySelector('[data-vst=\"' + k + '\"]').textContent, bad: document.querySelector('[data-vst=\"' + k + '\"]').classList.contains('bad'), send: document.querySelector('#dec-%s button[data-focus=\"send-form\"]').disabled })" % DID, pk)
            check("a pane form's box: at most 200 characters, the rest cut with a visible note", len(r["v"]) == 200 and r["v"] == long[:200]
                  and "Cut to 200 characters: 50 recognized characters did not fit." in r["st"]
                  and r2["st"] == "Cut to 200 characters: 50 recognized characters did not fit." and r2["bad"], (len(r["v"]), r, r2))
            check("  the typed-in text counts as the question's answer (the input event ran), nothing sent", not posts, posts)
            r = pg.evaluate("() => ({ where: document.querySelector('#msg-vbar .vwhere').textContent, set: document.getElementById('vo-where').textContent })")
            check("the browser's recognition is the automatic choice even with the server's on", r["where"] == "Browser speech recognition (Chrome → Google)", r)
            fu_url = "**/api/messages/%s/followup" % own
            pg.route(fu_url, lambda r: r.fulfill(status=201, content_type="application/json", body=json.dumps({"id": own, "status": "new"})))
            mic(pg, fk).click()
            pg.evaluate("() => window.__V.emit('and the tests?', true)")
            pg.click("#thread-%s .fu-send" % own)
            on = pg.evaluate("() => window.__V.active.on")
            pg.wait_for_function("(id) => document.getElementById('fu-' + id).value === ''", arg=own, timeout=5000)
            pg.evaluate("() => window.__V.emit('晚到的字', true)")
            r = pg.evaluate("(id) => ({ v: document.getElementById('fu-' + id).value, pressed: document.querySelectorAll('.vmic[aria-pressed=\"true\"]').length })", own)
            check("a follow-up's Send drops its dictation: the emptied box gets no late words", not on and r == {"v": "", "pressed": 0}, (on, r))
            pg.unroute(fu_url)
            del posts[:]

            print("Talk:")
            check("the Talk panel is there on board-serve", pg.evaluate("() => !document.getElementById('talk').hidden"))
            pg.click("#talk summary")
            pg.select_option("#talk-to", "API")
            pg.locator("#talk-ptt").scroll_into_view_if_needed()   # a press off the viewport hits nothing
            box = pg.locator("#talk-ptt").bounding_box()
            pg.mouse.move(box["x"] + 10, box["y"] + 10)
            pg.mouse.down()
            check("holding the button records (aria-pressed)", pg.get_attribute("#talk-ptt", "aria-pressed") == "true")
            pg.evaluate("() => window.__V.emit('請回報進度', true)")
            pg.mouse.up()
            pg.wait_for_function("() => document.getElementById('talk-ptt').getAttribute('aria-pressed') === 'false'")
            check("  releasing stops; the words are in the editable box; nothing sent", pg.input_value("#talk-text") == "請回報進度" and not posts,
                  (pg.input_value("#talk-text"), posts))
            pg.focus("#talk-body")
            pg.keyboard.down("Space")
            r1 = pg.get_attribute("#talk-ptt", "aria-pressed")
            pg.evaluate("() => window.__V.emit('謝謝', true)")
            pg.keyboard.up("Space")
            pg.wait_for_function("() => document.getElementById('talk-ptt').getAttribute('aria-pressed') === 'false'")
            check("Space held on the panel talks too (and adds at the caret)", r1 == "true" and pg.input_value("#talk-text") == "請回報進度謝謝",
                  (r1, pg.input_value("#talk-text")))
            send_off = "() => document.getElementById('talk-send').disabled"
            pressed = "() => document.getElementById('talk-ptt').getAttribute('aria-pressed')"
            released = "() => document.getElementById('talk-ptt').getAttribute('aria-pressed') === 'false'"
            pg.focus("#talk-body")
            pg.keyboard.down("Space")
            r1, s1 = pg.evaluate(pressed), pg.evaluate(send_off)
            pg.evaluate("() => window.dispatchEvent(new Event('blur'))")
            pg.wait_for_function(released, timeout=3000)
            pg.keyboard.up("Space")
            check("  Send is off while Space records; the window losing the focus stops the recording",
                  r1 == "true" and s1 and not pg.evaluate(send_off), (r1, s1))
            pg.focus("#talk-body")
            pg.keyboard.down("Space")
            r1 = pg.evaluate(pressed)
            pg.focus("#msg-input")
            pg.wait_for_function(released, timeout=3000)
            pg.keyboard.up("Space")
            check("  so does the focus leaving the panel (the keyup would never come)", r1 == "true"
                  and pg.input_value("#talk-text") == "請回報進度謝謝", (r1, pg.input_value("#talk-text")))
            pg.fill("#talk-text", "請回報進度，謝謝")
            with pg.expect_request(lambda x: x.url.endswith("/api/messages") and x.method == "POST") as rq:
                pg.click("#talk-send")
            sent = json.loads(rq.value.post_data)
            check("Send posts /api/messages with to=CODE and the edited words", sent == {"to": "API", "body": "請回報進度，謝謝"}
                  and rq.value.headers.get("x-board") == "1", (sent, rq.value.headers.get("x-board")))
            pg.wait_for_function("() => document.getElementById('talk-st').textContent.startsWith('Sent to API')", timeout=5000)
            pg.wait_for_function("() => document.querySelector('#threads > li.thread .body') && document.querySelector('#threads > li.thread .body').textContent === '請回報進度，謝謝'", timeout=10000)
            mid = pg.evaluate("() => document.querySelector('#threads > li.thread').id.replace('thread-', '')")
            reply = ("進度：測試全部通過。" * 40)[:420]
            n0 = pg.evaluate("() => window.__V.said.length")
            mic(pg, "msg").click()   # dictating in the composer when the reply lands
            rp = board("message", "reply", mid, "--from", "API", reply)
            check("  the CLI stores the session's reply", rp.returncode == 0, (rp.returncode, rp.stdout, rp.stderr))
            try:
                pg.wait_for_function("() => document.getElementById('talk-reply').textContent.startsWith('API')", timeout=10000)
            except Exception:
                # what the page, the server and the disk hold when the reply never showed
                rdir = os.path.join(home, "messages", mid, "replies")
                print("  reply files:", sorted(os.listdir(rdir)) if os.path.isdir(rdir) else None)
                # the page's own view first: the fetch below makes board-serve refresh its state
                print("  page:", mid, pg.evaluate("""async (id) => { const shown = { talk: document.getElementById('talk-reply').textContent,
                    st: document.getElementById('talk-st').textContent, banners: document.getElementById('banners').textContent,
                    first: document.querySelector('#threads > li.thread').id };
                  const st = await (await fetch('/api/state', { cache: 'no-store' })).json();
                  return Object.assign(shown, { served: (st.replies || {})[id] || null, served_first: (st.messages || []).slice(0, 3).map((m) => [m.id, m.status]) }); }""", mid))
                print("  page errors:", errors)
                raise
            pg.wait_for_timeout(200)
            r = pg.evaluate("(n) => ({ said: window.__V.said.length - n, on: window.__V.active.on, pressed: document.querySelector('.vmic[data-vmic=\"msg\"]').getAttribute('aria-pressed') })", n0)
            check("a reply landing while a mic is open waits: shown, not read, the mic stays on", r == {"said": 0, "on": True, "pressed": "true"}, r)
            mic(pg, "msg").click()
            pg.wait_for_function("(n) => window.__V.said.length > n", arg=n0, timeout=10000)
            said = "".join(x["text"] for x in pg.evaluate("(n) => window.__V.said.slice(n)", n0))
            want = reply[:300] + "… The full text is on the page."
            check("the reply is read aloud: its first 300 characters, then 'the full text is on the page'",
                  said.replace(" ", "") == want.replace(" ", ""), (len(said), said[-60:]))
            check("  and shown in the panel", pg.evaluate("() => document.getElementById('talk-reply').textContent").startswith("API" + reply[:20]))
            c0 = pg.evaluate("() => window.__V.cancels")
            pg.locator("#talk-ptt").scroll_into_view_if_needed()
            box = pg.locator("#talk-ptt").bounding_box()
            pg.mouse.move(box["x"] + 10, box["y"] + 10)
            pg.mouse.down()
            check("  talking again stops the reading (barge-in)", pg.evaluate("() => window.__V.cancels") > c0, box)
            pg.mouse.up()
            pg.close()

            print("board-serve, the server's recognition and voice:")
            pg, posts = serve_page({"sr": False, "synth": False})
            stt = {"status": 200, "body": {"text": "伺服器聽到的話"}}
            got = []

            def fake_stt(route):
                got.append({"headers": route.request.headers, "n": len(route.request.post_data_buffer or b"")})
                route.fulfill(status=stt["status"], content_type="application/json", body=json.dumps(stt["body"]))
            pg.route("**/api/voice/stt", fake_stt)
            pg.wait_for_selector('.vmic[data-vmic="msg"]', timeout=5000)
            check("no browser recognition: the server's, labelled with its name", pg.text_content("#msg-vbar .vwhere") == "Board server: local whisper",
                  pg.text_content("#msg-vbar .vwhere"))
            mic(pg, "msg").click()
            pg.wait_for_function("() => /● 0:0\\d Recording/.test(document.querySelector('[data-vst=\"msg\"]').textContent)", timeout=3000)
            check("  recording shows the time so far", "Recording. Press again to stop (at most 60 s)." in st(pg, "msg"), st(pg, "msg"))
            mic(pg, "msg").click()
            pg.wait_for_function("() => document.getElementById('msg-input').value !== ''", timeout=5000)
            h = got[0]["headers"] if got else {}
            check("  Stop uploads the recording: its type, X-Board, X-Lang", got and h.get("content-type") == "audio/webm;codecs=opus" and h.get("x-board") == "1"
                  and h.get("x-lang") == "zh-TW" and got[0]["n"] == 3000, got)
            check("  the returned text is in the box, the recorder's tracks stopped, nothing sent", pg.input_value("#msg-input") == "伺服器聽到的話"
                  and pg.evaluate("() => window.__V.stops") >= 1 and not posts, (pg.input_value("#msg-input"), posts))
            for status, code, want in ((413, "too_large", "Too long: speak a shorter part (at most 60 seconds)."),
                                       (429, "rate_limited", "Too many voice requests. Wait a moment and try again."),
                                       (502, "weird_thing", "Voice did not work. Try again.")):
                stt.update(status=status, body={"error": code, "detail": "raw upstream detail"})
                mic(pg, "msg").click()
                pg.wait_for_function("() => window.__V.mr && window.__V.mr.state === 'recording'")
                mic(pg, "msg").click()
                pg.wait_for_function("() => document.querySelector('.vmic[data-vmic=\"msg\"]').getAttribute('aria-pressed') === 'false'", timeout=5000)
                check("  %d %s: in the page's words, never the raw detail" % (status, code), st(pg, "msg") == want, st(pg, "msg"))
            stt.update(status=200, body={"text": "伺服器聽到的話"})
            did2 = "d-%d-vq22" % (now // 1000)
            ask = {"id": did2, "kind": "question", "source": "board", "from": "API", "question": "Ship it today?", "options": [],
                   "status": "pending", "answer": None, "created_at": now}
            write(os.path.join(home, "decisions", did2 + ".json"), ask)
            pg.wait_for_selector('.vmic[data-vmic="ans-%s"]' % did2, timeout=10000)
            n_got, stops = len(got), pg.evaluate("() => window.__V.stops")
            mic(pg, "ans-" + did2).click()
            pg.wait_for_function("() => window.__V.mr && window.__V.mr.state === 'recording'")
            write(os.path.join(home, "decisions", did2 + ".json"), dict(ask, status="answered", answer="yes", answered_by="local", answered_at=now))
            pg.wait_for_function("(id) => !document.getElementById('ans-' + id)", arg=did2, timeout=10000)
            pg.wait_for_timeout(300)
            r = pg.evaluate("() => ({ pressed: document.querySelectorAll('.vmic[aria-pressed=\"true\"]').length, mr: window.__V.mr.state, stops: window.__V.stops })")
            check("a card answered elsewhere while its box records: dropped, the recording not uploaded, the mic released",
                  len(got) == n_got and r["pressed"] == 0 and r["mr"] == "inactive" and r["stops"] > stops, (len(got) - n_got, r))
            pg.click("#talk summary")
            pg.select_option("#talk-to", "API")
            pg.fill("#talk-text", "第一句")
            pg.locator("#talk-ptt").scroll_into_view_if_needed()
            box = pg.locator("#talk-ptt").bounding_box()
            pg.mouse.move(box["x"] + 10, box["y"] + 10)
            pg.mouse.down()
            pg.wait_for_function("() => window.__V.mr && window.__V.mr.state === 'recording'")
            s_rec = pg.evaluate("() => document.getElementById('talk-send').disabled")
            pg.mouse.up()
            s_fin = pg.evaluate("() => document.getElementById('talk-send').disabled")
            pg.wait_for_function("() => document.getElementById('talk-text').value === '第一句伺服器聽到的話'", timeout=5000)
            check("Talk, the server's recognition: Send is off while recording and while the speech turns into text",
                  s_rec and s_fin and not pg.evaluate("() => document.getElementById('talk-send').disabled"), (s_rec, s_fin))
            held = []
            pg.route("**/api/messages", lambda r: held.append(r) if r.request.method == "POST" else r.continue_())
            pg.click("#talk-send")
            for _ in range(50):
                if held:
                    break
                pg.wait_for_timeout(50)
            pg.mouse.down()
            p1 = pg.get_attribute("#talk-ptt", "aria-pressed")
            pg.mouse.up()
            pg.fill("#talk-text", "第一句伺服器聽到的話，還有一句")
            if held:
                held[0].fulfill(status=201, content_type="application/json", body=json.dumps({"id": "m-%d-zzzzzz" % now, "to": "API", "status": "new"}))
            pg.wait_for_function("() => document.getElementById('talk-st').textContent.startsWith('Sent to API')", timeout=5000)
            check("  while a Send is on its way: no recording, and the words typed meanwhile stay in the box",
                  held and p1 == "false" and pg.input_value("#talk-text") == "第一句伺服器聽到的話，還有一句", (len(held), p1, pg.input_value("#talk-text")))
            pg.unroute("**/api/messages")
            snap = os.path.join(home, "snapshot.json")

            def sessions(web):
                return {"generated_at": int(time.time() * 1000), "sessions": [
                    {"code": "API", "aliases": ["API"], "state": "working", "updated_at": now},
                    {"code": "WEB", "aliases": ["WEB"], "state": web, "updated_at": now}]}
            pg.select_option("#talk-to", "WEB")
            write(snap, sessions("offline"))
            pg.wait_for_function("() => document.getElementById('talk-to').selectedOptions[0].textContent === 'WEB (offline)'", timeout=10000)
            r = pg.evaluate("""() => { const s = document.getElementById('talk-to'); return { v: s.value, off: s.selectedOptions[0].disabled,
              send: document.getElementById('talk-send').disabled, opts: [...s.options].map((o) => o.value) }; }""")
            check("Talk: the picked session goes offline: it stays picked, disabled, Send off (never another session)",
                  r == {"v": "WEB", "off": True, "send": True, "opts": ["WEB", "API"]}, r)
            write(snap, sessions("working"))
            pg.wait_for_function("() => document.getElementById('talk-to').selectedOptions[0].textContent === 'WEB'", timeout=10000)
            check("  back online: picked again, Send on", not pg.evaluate("() => document.getElementById('talk-send').disabled"))
            tts = []

            def fake_tts(route):
                tts.append(route.request.post_data_json)
                route.fulfill(status=200, content_type="audio/mpeg", body=b"ID3fakeaudio")
            pg.route("**/api/voice/tts", fake_tts)
            pg.evaluate("(id) => document.querySelector('#thread-' + id + ' .thread-exp').click()", own)
            pg.click("#thread-%s .replies .vspk" % own)
            pg.wait_for_function("() => window.__V.played > 0", timeout=5000)
            r = pg.evaluate("(id) => ({ src: window.__V.audio[0], pressed: document.querySelector('#thread-' + id + ' .replies .vspk').getAttribute('aria-pressed') })", own)
            check("no browser voice: 🔊 asks the server (JSON text) and plays a blob: URL", tts == [{"text": "Yes: merged in abc1234."}]
                  and r["src"].startswith("blob:") and r["pressed"] == "true", (tts, r))
            pg.click("#thread-%s .replies .vspk" % own)
            check("  a second press pauses it", pg.evaluate("() => window.__V.paused") == 1)
            pg.close()

            pg, posts = serve_page({"sr": False, "synth": False}, voice=None)
            pg.wait_for_timeout(500)
            r = pg.evaluate("() => ({ mics: document.querySelectorAll('.vmic').length, spk: document.querySelectorAll('.vspk').length, talk: document.getElementById('talk').hidden })")
            check("voice off on the server (404) and none in the browser: no mic, no 🔊, no Talk", r == {"mics": 0, "spk": 0, "talk": True}, r)
            pg.close()

            print("new owner's calls read aloud:")
            pg, posts = serve_page(pre="try { localStorage.setItem('switchboard.voice', JSON.stringify({ calls: true })); } catch (e) {}")
            pg.wait_for_selector('.vmic[data-vmic="msg"]', timeout=5000)
            pg.wait_for_timeout(500)
            n0 = pg.evaluate("() => window.__V.said.length")
            mic(pg, "msg").click()   # dictating when the call comes
            os.environ.update({"BOARD_HOME": home, "BOARD_CONFIG_DIR": cfg, "CLAUDE_SESSIONS_DIR": os.path.join(tmp, "sessions"), "ALERT_DESKTOP": "0",
                               "BOARD_COMMITTEE_TEST": "1"})
            sys.path.insert(0, os.path.join(REPO, "lib"))
            import messages  # noqa: E402
            import owner_call  # noqa: E402
            m = messages.create(home, "API", "please pick the rollout day", "ann@example.com")
            did = owner_call.create(home, m["id"], "BOARD", note="pick the rollout day for search")[0]
            pg.wait_for_selector("#dec-" + did, timeout=10000)
            pg.wait_for_timeout(300)
            r = pg.evaluate("(n) => ({ said: window.__V.said.length - n, on: window.__V.active.on, v: document.getElementById('msg-input').value })", n0)
            check("a new owner's call while a mic is open: not read yet (the recognizer would write it in), the mic stays on",
                  r == {"said": 0, "on": True, "v": ""}, r)
            mic(pg, "msg").click()
            pg.wait_for_function("(n) => window.__V.said.length > n", arg=n0, timeout=5000)
            said = [x["text"] for x in pg.evaluate("(n) => window.__V.said.slice(n)", n0)]
            who, title = pg.evaluate("(id) => [document.querySelector('#dec-' + id + ' .code-chip').textContent, document.querySelector('#dec-' + id + ' h3').textContent]", did)
            check("  read once the mic closes, once: its title", said == ["Owner's call from %s: %s" % (who, title)], (said, who, title))
            pg.close()

            for theme in ("light", "dark"):
                pg, posts = serve_page(pre="try { localStorage.setItem('switchboard.theme', '%s'); localStorage.setItem('switchboard.lang', 'zh-TW'); } catch (e) {}" % theme,
                                       viewport={"width": 390, "height": 844}, has_touch=True)
                pg.wait_for_selector('.vmic[data-vmic="msg"]', timeout=5000)
                pg.click("#talk summary")
                mic(pg, "msg").click()
                pg.evaluate("() => window.__V.emit('這是一段很長很長的辨識中文字，' + 'x'.repeat(120), false)")
                r = pg.evaluate(SIDE, "#messages *, #decisions *")
                mic(pg, "msg").click()
                z = pg.evaluate("() => ({ ptt: document.getElementById('talk-ptt').textContent.trim(), send: document.getElementById('talk-send').textContent, lbl: document.querySelector('label[for=\"talk-text\"]').textContent })")
                check("390 px, %s: no side scroll with the Talk panel open and a long interim line" % theme, r["sw"] <= r["vw"] and not r["out"], r)
                check("  zh-TW in the Talk panel", z == {"ptt": "🎤 按住說話", "send": "送出", "lbl": "你說的話（送出前可修改）"}, z)
                pg.close()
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
