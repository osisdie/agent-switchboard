#!/usr/bin/env python3
"""tests/test_voice.py — the optional server speech proxy (lib/voice.py, GET /api/voice/config,
POST /api/voice/stt, POST /api/voice/tts) against a fake OpenAI-compatible audio server.

  - no `voice:` section: config says both halves are off, stt/tts answer 404 voice_off;
  - config never carries a URL, model or key; plain http to a public host is refused;
  - STT: multipart fields (file, model, language from X-Lang or the config, prompt), the key only in
    the Authorization header, the transcript cleaned to one line; 411 / 413 / 415 / 400 before the
    body is read; only who may send messages (else 403 forbidden, audited);
  - TTS: JSON {text} -> the upstream's bytes with our own Content-Type and no-store; 2000 characters
    at most (413); any board reader;
  - CSRF (X-Board, Origin) on both POSTs; upstream redirect refused (502 upstream_error), upstream
    timeout (504 upstream_timeout), upstream error body never echoed; 429 rate_limited + Retry-After;
  - the page's CSP allows media from blob: and the page response grants the microphone to itself.

  python3 tests/test_voice.py [-v]
"""
import email
import email.policy
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, os.path.join(REPO, "lib"))

TMP = tempfile.mkdtemp(prefix="sb-voice.")
HOME = os.path.join(TMP, "home")
CFG = os.path.join(TMP, "config")
os.makedirs(CFG)
os.makedirs(HOME, mode=0o700)
for k in list(os.environ):
    if k.startswith(("SLACK_", "SMTP_", "ALERT_", "LINE_", "AWS_", "BOARD_NOW", "VOICE_")) \
            or k in ("TMUX", "TMUX_PANE", "BOARD_PUBLIC_URL"):
        os.environ.pop(k, None)
os.environ.update({"BOARD_HOME": HOME, "BOARD_CONFIG_DIR": CFG, "ALERT_DESKTOP": "0"})

import voice  # noqa: E402

STT_KEY = "sk-test-stt-7f3a9c"
TRANSCRIPT = "你好\u202e 世界\n第二行\u200b。"
AUDIO = b"\x1aE\xdf\xa3" + b"\x00fake-webm-opus" * 64
SPEECH = b"ID3\x03\x00fake-mp3-bytes" * 32


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


PORT = free_port()
UP_PORT = free_port()


# ------------------------------------------------------------------ fake OpenAI-compatible server
class Up:
    mode = "ok"         # ok | redirect | slow | error
    seen = []           # (path, headers dict, body bytes)
    lock = threading.Lock()


class UpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, data, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with Up.lock:
            Up.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        if Up.mode == "redirect":
            return self._send(302, b"", "text/plain", {"Location": "http://127.0.0.1:%d/elsewhere" % UP_PORT})
        if Up.mode == "slow":
            time.sleep(2.5)
        if Up.mode == "error":
            return self._send(500, b'{"error": "UPSTREAM-SECRET-DETAIL"}', "application/json")
        if self.path.endswith("/audio/transcriptions"):
            return self._send(200, json.dumps({"text": TRANSCRIPT}).encode("utf-8"), "application/json")
        if self.path.endswith("/audio/speech"):
            return self._send(200, SPEECH, "application/octet-stream")
        return self._send(404, b"{}", "application/json")


def multipart(headers, body):
    msg = email.message_from_bytes(b"Content-Type: " + headers["content-type"].encode() + b"\r\n\r\n" + body,
                                   policy=email.policy.HTTP)
    out = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        out[name] = (part.get_payload(decode=True), part.get_filename(), part.get_content_type())
    return out


# ------------------------------------------------------------------ board-serve
def write_fleet(voice_yaml="", local_role=True):
    approvers = ["boss@example.com"] + (["local"] if local_role else [])
    with open(os.path.join(CFG, "fleet.yaml"), "w", encoding="utf-8") as fh:
        fh.write("approvers: %s\nsessions:\n  - code: API\n    cwd: /w\nserve:\n  port: %d\n%s"
                 % (json.dumps(approvers), PORT, voice_yaml))


VOICE_ON = """voice:
  stt:
    base_url: http://127.0.0.1:%(p)d/v1/
    model: fake-whisper-turbo
    key_env: VOICE_STT_KEY
    language: en
    prompt: "以下是繁體中文。"
    label: "本機 whisper\\u202e on this very machine, over the loopback"
    timeout_s: 1
  tts:
    base_url: http://127.0.0.1:%(p)d/v1
    model: fake-tts
    voice: fake-voice
    format: mp3
    label: 本機 TTS
    timeout_s: 1
""" % {"p": UP_PORT}

SRV = UP = None


def setUpModule():
    global SRV, UP
    with open(os.path.join(CFG, ".env"), "w", encoding="utf-8") as fh:
        fh.write("VOICE_STT_KEY=%s\n" % STT_KEY)
    write_fleet(VOICE_ON)
    UP = ThreadingHTTPServer(("127.0.0.1", UP_PORT), UpHandler)
    UP.daemon_threads = True
    threading.Thread(target=UP.serve_forever, daemon=True).start()
    with open(os.path.join(TMP, "serve.err"), "w") as err:
        SRV = subprocess.Popen([sys.executable, os.path.join(REPO, "lib", "serve.py"), "--quiet"],
                               stdout=subprocess.DEVNULL, stderr=err)
    for _ in range(150):
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        raise RuntimeError("board-serve did not start: " + open(os.path.join(TMP, "serve.err")).read())


def tearDownModule():
    if SRV:
        SRV.terminate()
        SRV.wait(10)
    if UP:
        UP.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)


def call(method, path, data=None, headers=None, csrf=True):
    """(status, headers, raw body)."""
    hdrs = {"Host": "127.0.0.1:%d" % PORT}
    if csrf:
        hdrs.update({"X-Board": "1", "Origin": "http://127.0.0.1:%d" % PORT})
    hdrs.update(headers or {})
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    c.request(method, path, body=data, headers=hdrs)
    r = c.getresponse()
    raw = r.read()
    c.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, raw


def js(raw):
    return json.loads(raw) if raw else None


def stt(data=AUDIO, ctype="audio/webm;codecs=opus", lang=None, **kw):
    h = {"Content-Type": ctype}
    if lang:
        h["X-Lang"] = lang
    st, hd, raw = call("POST", "/api/voice/stt", data, h, **kw)
    return st, hd, js(raw)


def tts(text, **kw):
    return call("POST", "/api/voice/tts", json.dumps({"text": text}).encode("utf-8"),
                {"Content-Type": "application/json"}, **kw)


def declared(length, ctype="audio/webm"):
    """A POST that declares LENGTH bytes and sends only a few: refused before the body is read."""
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    c.putrequest("POST", "/api/voice/stt", skip_host=True)
    hdrs = [("Host", "127.0.0.1:%d" % PORT), ("X-Board", "1"), ("Origin", "http://127.0.0.1:%d" % PORT),
            ("Content-Type", ctype)]
    if length is not None:
        hdrs.append(("Content-Length", str(length)))
    for k, v in hdrs:
        c.putheader(k, v)
    c.endheaders()
    c.send(AUDIO[:64])
    r = c.getresponse()
    out = (r.status, js(r.read()))
    c.close()
    return out


class TestVoice(unittest.TestCase):
    def setUp(self):
        write_fleet(VOICE_ON)
        Up.mode = "ok"
        with Up.lock:
            del Up.seen[:]

    def test_config_off(self):
        write_fleet("")
        st, hd, raw = call("GET", "/api/voice/config", csrf=False)
        self.assertEqual(st, 200)
        self.assertEqual(js(raw), {"stt": {"enabled": False, "max_bytes": 2097152, "max_seconds": 60, "label": None},
                                   "tts": {"enabled": False, "max_chars": 2000, "label": None, "format": "mp3"}})
        self.assertEqual(hd.get("cache-control"), "no-store")
        st, _, body = stt()
        self.assertEqual((st, body["error"]), (404, "voice_off"))
        st, _, raw = tts("hello")
        self.assertEqual((st, js(raw)["error"]), (404, "voice_off"))
        self.assertEqual(Up.seen, [])

    def test_config_on_leaks_nothing(self):
        st, _, raw = call("GET", "/api/voice/config", csrf=False)
        self.assertEqual(st, 200)
        cfg = js(raw)
        self.assertEqual(cfg["stt"]["enabled"], True)
        self.assertEqual(cfg["tts"], {"enabled": True, "max_chars": 2000, "label": "本機 TTS", "format": "mp3"})
        label = cfg["stt"]["label"]
        self.assertTrue(label.startswith("本機 whisper on"), label)       # bidi control gone
        self.assertLessEqual(len(label), 40)
        self.assertTrue(label.endswith("\u2026"))
        text = raw.decode("utf-8")
        for secret in (STT_KEY, str(UP_PORT), "127.0.0.1", "fake-whisper", "fake-tts", "fake-voice", "v1", "http"):
            self.assertNotIn(secret, text)

    def test_http_to_public_host_refused(self):
        self.assertEqual(voice.check_base("http://example.com/v1")[0], None)
        self.assertEqual(voice.check_base("https://gw.example.com/v1/")[0], "https://gw.example.com/v1")
        self.assertEqual(voice.check_base("http://192.168.1.20:8000/v1")[0], "http://192.168.1.20:8000/v1")
        for bad in ("ftp://127.0.0.1/v1", "http://user:pw@127.0.0.1/v1", "https://gw.example.com/v1?x=1", "", None):
            self.assertEqual(voice.check_base(bad)[0], None, bad)
        write_fleet("voice:\n  stt: {base_url: 'http://example.com/v1'}\n")
        self.assertEqual(js(call("GET", "/api/voice/config", csrf=False)[2])["stt"]["enabled"], False)
        self.assertEqual(stt()[0], 404)

    def test_lang_mapping(self):
        self.assertEqual(voice.whisper_lang("zh-TW"), "zh")
        self.assertEqual(voice.whisper_lang("zh-Hant-TW"), "zh")
        self.assertEqual(voice.whisper_lang("EN"), "en")
        for bad in ("", "x", "zh_TW", "zh-TW\r\nX: y", "toolongtag"):
            self.assertIsNone(voice.whisper_lang(bad), bad)

    def test_stt_happy_path(self):
        st, hd, body = stt(lang="zh-TW")
        self.assertEqual(st, 200, body)
        self.assertEqual(body, {"text": "你好 世界 第二行 。"})
        self.assertEqual(hd.get("cache-control"), "no-store")
        path, h, raw = Up.seen[-1]
        self.assertEqual(path, "/v1/audio/transcriptions")
        self.assertEqual(h.get("authorization"), "Bearer " + STT_KEY)
        self.assertNotIn(STT_KEY.encode(), raw)
        parts = multipart(h, raw)
        self.assertEqual(parts["file"][0], AUDIO)
        self.assertEqual((parts["file"][1], parts["file"][2]), ("audio.webm", "audio/webm"))
        self.assertEqual(parts["model"][0], b"fake-whisper-turbo")
        self.assertEqual(parts["language"][0], b"zh")                  # X-Lang over the config's "en"
        self.assertEqual(parts["prompt"][0].decode("utf-8"), "以下是繁體中文。")
        self.assertEqual(parts["response_format"][0], b"json")
        # no X-Lang: the config's language; other audio types carry their own file name
        st, _, body = stt(ctype="audio/x-wav")
        self.assertEqual(st, 200)
        parts = multipart(Up.seen[-1][1], Up.seen[-1][2])
        self.assertEqual((parts["language"][0], parts["file"][1]), (b"en", "audio.wav"))
        # nothing written under $BOARD_HOME for the audio
        for root, _dirs, files in os.walk(HOME):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    self.assertNotIn(b"fake-webm-opus", fh.read())

    def test_stt_refused_before_reading(self):
        st, _, body = stt(ctype="video/webm")
        self.assertEqual((st, body["error"]), (415, "bad_type"))
        st, _, body = stt(ctype="application/json")
        self.assertEqual((st, body["error"]), (415, "bad_type"))
        st, body = declared(voice.MAX_AUDIO + 1)
        self.assertEqual((st, body["error"]), (413, "too_large"))
        st, body = declared(None)
        self.assertEqual((st, body["error"]), (411, "length_required"))
        st, _, body = stt(data=b"")
        self.assertEqual((st, body["error"]), (400, "empty"))
        self.assertEqual(Up.seen, [])

    def test_csrf(self):
        st, _, body = stt(csrf=False)
        self.assertEqual((st, body["error"]), (403, "csrf"))
        st, _, raw = tts("hi", csrf=False)
        self.assertEqual((st, js(raw)["error"]), (403, "csrf"))
        for hdrs in ({"X-Board": "1", "Origin": "http://evil.example"}, {"X-Board": "1"},
                     {"Origin": "http://127.0.0.1:%d" % PORT}):
            st, _, raw = call("POST", "/api/voice/stt", AUDIO, dict(hdrs, **{"Content-Type": "audio/webm"}), csrf=False)
            self.assertEqual((st, js(raw)["error"]), (403, "csrf"), hdrs)
            st, _, raw = call("POST", "/api/voice/tts", b'{"text": "hi"}',
                              dict(hdrs, **{"Content-Type": "application/json"}), csrf=False)
            self.assertEqual((st, js(raw)["error"]), (403, "csrf"), hdrs)
        self.assertEqual(Up.seen, [])

    def test_stt_only_for_messagers_tts_for_readers(self):
        write_fleet(VOICE_ON, local_role=False)
        st, _, body = stt()
        self.assertEqual((st, body["error"]), (403, "forbidden"))
        with open(os.path.join(HOME, "events.jsonl"), encoding="utf-8") as fh:
            ev = [json.loads(x) for x in fh if '"voice-stt"' in x]
        self.assertTrue(any(e.get("result") == "refused" for e in ev))
        st, hd, raw = tts("hello")
        self.assertEqual(st, 200)
        self.assertEqual(raw, SPEECH)
        self.assertEqual(len(Up.seen), 1)

    def test_tts_happy_path(self):
        st, hd, raw = tts("  第一行\n第二行\u202e  ")
        self.assertEqual(st, 200)
        self.assertEqual(raw, SPEECH)
        self.assertEqual(hd.get("content-type"), "audio/mpeg")
        self.assertEqual(hd.get("cache-control"), "no-store")
        self.assertEqual(hd.get("x-content-type-options"), "nosniff")
        path, h, body = Up.seen[-1]
        self.assertEqual(path, "/v1/audio/speech")
        self.assertNotIn("authorization", h)                           # tts has no key_env
        self.assertEqual(json.loads(body), {"model": "fake-tts", "voice": "fake-voice", "input": "第一行 第二行",
                                            "response_format": "mp3"})

    def test_tts_refusals(self):
        st, _, raw = tts("字" * 2001)
        self.assertEqual((st, js(raw)["error"]), (413, "too_large"))
        self.assertEqual(tts("字" * 2000)[0], 200)
        for bad in ("", "  \u200b ", None, 5):
            st, _, raw = call("POST", "/api/voice/tts", json.dumps({"text": bad}).encode(),
                              {"Content-Type": "application/json"})
            self.assertEqual((st, js(raw)["error"]), (400, "bad_text"), bad)
        st, _, raw = call("POST", "/api/voice/tts", b"text=hi", {"Content-Type": "text/plain"})
        self.assertEqual(st, 415)
        self.assertEqual(len(Up.seen), 1)

    def test_upstream_redirect_refused(self):
        Up.mode = "redirect"
        st, _, body = stt()
        self.assertEqual((st, body["error"]), (502, "upstream_error"))
        st, _, raw = tts("hi")
        self.assertEqual((st, js(raw)["error"]), (502, "upstream_error"))
        self.assertEqual([p for p, _, _ in Up.seen], ["/v1/audio/transcriptions", "/v1/audio/speech"])

    def test_upstream_timeout(self):
        Up.mode = "slow"
        t0 = time.monotonic()
        st, _, body = stt()
        self.assertEqual((st, body["error"]), (504, "upstream_timeout"))
        st, _, raw = tts("hi")
        self.assertEqual((st, js(raw)["error"]), (504, "upstream_timeout"))
        self.assertLess(time.monotonic() - t0, 8)

    def test_upstream_error_not_echoed(self):
        Up.mode = "error"
        st, _, body = stt()
        self.assertEqual((st, body["error"]), (502, "upstream_error"))
        self.assertNotIn("UPSTREAM-SECRET", json.dumps(body))
        st, _, raw = tts("hi")
        self.assertEqual(st, 502)
        self.assertNotIn(b"UPSTREAM-SECRET", raw)

    def test_page_headers(self):
        st, hd, _ = call("GET", "/", csrf=False)
        self.assertEqual(st, 200)
        self.assertIn("media-src 'self' blob:", hd["content-security-policy"])
        self.assertIn("connect-src 'self'", hd["content-security-policy"])
        self.assertEqual(hd.get("permissions-policy"), "microphone=(self)")


class TestZRateLimitAndLogs(unittest.TestCase):
    """Last (class names sort): it spends the identity's per-minute budgets."""

    def setUp(self):
        write_fleet(VOICE_ON)
        Up.mode = "ok"

    def test_rate_limited(self):
        for which, per_min, fn in (("stt", voice.STT_PER_MIN, lambda: stt()[:2]),
                                   ("tts", voice.TTS_PER_MIN, lambda: tts("hi")[:2])):
            for _ in range(per_min + 1):
                st, hd = fn()
                if st == 429:
                    break
                self.assertEqual(st, 200, which)
            else:
                self.fail("%s: no 429 after %d calls" % (which, per_min + 1))
            self.assertTrue(1 <= int(hd["retry-after"]) <= 61, hd)

    def test_rate_limit_unit(self):
        rl = voice.RateLimit(2)
        self.assertEqual([rl.take("A", 0), rl.take("a", 1), rl.take("b", 1)], [0, 0, 0])
        self.assertGreater(rl.take("A", 2), 0)                # case-insensitive identity
        self.assertEqual(rl.take("A", 60.5), 0)               # the first call has left the window

    def test_zz_logs_hold_no_key_or_text(self):
        with open(os.path.join(TMP, "serve.err"), encoding="utf-8") as fh:
            err = fh.read()
        with open(os.path.join(HOME, "events.jsonl"), encoding="utf-8") as fh:
            events = fh.read()
        for text in (err, events):
            for secret in (STT_KEY, "你好", "第一行", "UPSTREAM-SECRET", "fake-webm"):
                self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]] + (["-v"] if "-v" in sys.argv[1:] else []))
