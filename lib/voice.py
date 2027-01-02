#!/usr/bin/env python3
"""voice: the optional server-side speech-to-text / text-to-speech proxy of the board page
(docs/contract.md, "Voice").

The board page speaks and listens with the browser's own engines by default (Web Speech and
speechSynthesis): board-serve is not involved. This module is the optional second provider: an
OpenAI-compatible audio endpoint (speaches / faster-whisper-server, a LiteLLM gateway, OpenAI
itself) configured in fleet.yaml `voice:`

  voice:
    stt: {base_url: http://127.0.0.1:8000/v1, model: ..., key_env: VOICE_STT_KEY, language: zh,
          prompt: "以下是繁體中文。", label: "本機 whisper", timeout_s: 60}
    tts: {base_url: ..., model: ..., voice: ..., key_env: VOICE_TTS_KEY, format: mp3,
          label: ..., timeout_s: 30}

Each half is on only with a valid base_url: https, or http to a loopback or private address
(lib/desk.py local_host; the key goes in the Authorization header, never over plain http to the
internet). The key is never in fleet.yaml: key_env names a variable, read from the process
environment, else <config dir>/.env. URLs and keys never reach the page (public() is all it gets)
and are never logged.

  STT  POST {base}/audio/transcriptions, multipart: file, model, response_format=json, language?,
       prompt?  ->  {"text": ...}, cleaned to one line of plain text (control, format and bidi
       characters removed, whitespace collapsed).
  TTS  POST {base}/audio/speech, JSON {model, voice, input, response_format}  ->  audio bytes.

Limits: audio at most MAX_AUDIO bytes (the page records at most MAX_SECONDS), TTS text at most
MAX_TTS_CHARS characters after trimming (longer is refused, never cut), per-identity rate limits in
memory (STT_PER_MIN, TTS_PER_MIN). Audio is never written to disk: it goes from the request body
to the upstream and is dropped. The opener never follows a redirect and never uses a proxy; an
upstream error is reported by a fixed code only (the upstream's body is never passed on).
"""
import collections
import http.client
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import desk  # noqa: E402
import fleet  # noqa: E402

MAX_AUDIO = 2 * 1024 * 1024
MAX_SECONDS = 60
MAX_TTS_CHARS = 2000
TTS_BODY = 32 * 1024            # the JSON body of POST /api/voice/tts (2000 characters, \u-escaped)
MAX_STT_TEXT = 4000             # a transcript longer than a board message is not a transcript
MAX_STT_REPLY = 256 * 1024      # the upstream's JSON answer
MAX_TTS_REPLY = 16 * 1024 * 1024
LABEL_MAX = 40
STT_PER_MIN = 20
TTS_PER_MIN = 30
WINDOW_S = 60
# The Content-Types POST /api/voice/stt takes (parameters such as ;codecs=opus allowed) and the
# file name the upstream sees (some servers go by its extension).
AUDIO_TYPES = {"audio/webm": "webm", "audio/ogg": "ogg", "audio/wav": "wav", "audio/x-wav": "wav",
               "audio/mp4": "mp4", "audio/mpeg": "mp3"}
# TTS response_format -> the Content-Type board-serve answers with (never the upstream's).
FORMATS = {"mp3": "audio/mpeg", "opus": "audio/ogg", "aac": "audio/aac", "flac": "audio/flac", "wav": "audio/wav"}
DEFAULTS = {"stt": {"model": "whisper-1", "timeout_s": 60},
            "tts": {"model": "tts-1", "voice": "alloy", "format": "mp3", "timeout_s": 30}}
KEY_ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
LANG_RE = re.compile(r"[a-z]{2,3}")
BCP47_RE = re.compile(r"([A-Za-z]{2,3})(-[A-Za-z0-9]{1,8}){0,4}")
# Characters that are never text in a transcript or in what is spoken: C0/C1 controls, zero-width,
# bidi embeddings / overrides / isolates, the BOM (the page's free-text cleaning, serve.py
# FREE_TEXT_STRIP_RE, plus every other format character below).
STRIP_RE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")


class Error(Exception):
    """A refusal or an upstream failure: HTTP status, fixed error code, short detail (no upstream
    text), Retry-After seconds when it helps."""

    def __init__(self, status, code, detail="", retry_after=None):
        super().__init__(code)
        self.status, self.code, self.detail, self.retry_after = status, code, detail, retry_after


def log(msg):
    sys.stderr.write("board-serve: voice: %s\n" % msg)


def _num(v, default, lo, hi):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi else default


def clean_text(v):
    """Plain text on one line: control, format (Cf) and separator characters removed, whitespace
    runs one space, trimmed. Anything but a string is ""."""
    if not isinstance(v, str):
        return ""
    t = "".join(c for c in STRIP_RE.sub(" ", v) if unicodedata.category(c) not in ("Cf", "Zl", "Zp"))
    return re.sub(r"\s+", " ", t).strip()


def label_text(v):
    """A half's `label` for the page: one clean line of at most LABEL_MAX characters (an ellipsis
    when cut), or None."""
    t = clean_text(v)
    if not t:
        return None
    return t if len(t) <= LABEL_MAX else t[:LABEL_MAX - 1].rstrip() + "\u2026"


def check_base(raw):
    """(base URL without a trailing slash, None) or (None, why): http(s), a host, no user name or
    password, no query or fragment; plain http only to a loopback or private address."""
    u, why = desk.check_url(raw)
    if not u:
        return None, why
    p = urllib.parse.urlsplit(u)
    if p.query:
        return None, "must not have a query"
    if p.scheme == "http" and not desk.local_host((p.hostname or "").lower()):
        return None, "must use https (http only for a loopback or private address)"
    return u.rstrip("/"), None


def _key(name, env):
    if not isinstance(name, str) or not KEY_ENV_RE.fullmatch(name):
        return None
    v = os.environ.get(name) or env.get(name) or ""
    return v if v and not re.search(r"[\x00-\x20\x7f]", v) else None


def _half(cfg, which, env):
    v = cfg.get("voice") if isinstance(cfg, dict) and isinstance(cfg.get("voice"), dict) else {}
    p = v.get(which) if isinstance(v.get(which), dict) else {}
    base, why = check_base(p.get("base_url"))
    if not base:
        if p.get("base_url") not in (None, ""):
            log("%s.base_url refused (%s); %s is off" % (which, why, which))
        return None
    d = DEFAULTS[which]
    out = {"base_url": base, "model": clean_text(p.get("model")) or d["model"],
           "key": _key(p.get("key_env"), env), "label": label_text(p.get("label")),
           "timeout_s": _num(p.get("timeout_s"), d["timeout_s"], 1, 300)}
    if which == "stt":
        lang = str(p.get("language") or "").strip().lower()
        out["language"] = lang if LANG_RE.fullmatch(lang) else None
        out["prompt"] = clean_text(p.get("prompt"))[:500] or None
    else:
        out["voice"] = clean_text(p.get("voice")) or d["voice"]
        fmt = str(p.get("format") or "").strip().lower()
        out["format"] = fmt if fmt in FORMATS else d["format"]
    return out


def settings(cfg=None):
    """{"stt": half or None, "tts": half or None}: fleet.yaml `voice:` normalized (None = off)."""
    cfg = cfg if cfg is not None else fleet.load_fleet()
    env = fleet.read_dotenv()
    return {"stt": _half(cfg, "stt", env), "tts": _half(cfg, "tts", env)}


def public(s):
    """What GET /api/voice/config serves: on/off, limits and labels. Never a URL, model or key."""
    stt, tts = s.get("stt"), s.get("tts")
    return {"stt": {"enabled": bool(stt), "max_bytes": MAX_AUDIO, "max_seconds": MAX_SECONDS,
                    "label": stt["label"] if stt else None},
            "tts": {"enabled": bool(tts), "max_chars": MAX_TTS_CHARS, "label": tts["label"] if tts else None,
                    "format": tts["format"] if tts else DEFAULTS["tts"]["format"]}}


def audio_type(raw):
    """The bare audio type of a Content-Type header when POST /api/voice/stt takes it, else None."""
    t = str(raw or "").split(";")[0].strip().lower()
    return t if t in AUDIO_TYPES else None


def whisper_lang(raw):
    """X-Lang (a BCP 47 tag such as zh-TW) -> whisper's language (its primary subtag, "zh"), or None."""
    t = str(raw or "").strip()
    return t.split("-")[0].lower() if BCP47_RE.fullmatch(t) else None


# ------------------------------------------------------------------ rate limit
class RateLimit:
    """At most `per_min` calls per identity in any WINDOW_S seconds, in memory (a restart forgets)."""

    def __init__(self, per_min):
        self.per_min = per_min
        self.lock = threading.Lock()
        self.calls = {}

    def take(self, ident, now=None):
        """0 when the call may go (and it is counted), else the seconds to wait."""
        now = time.monotonic() if now is None else now
        who = str(ident or "").strip().lower()
        with self.lock:
            q = self.calls.setdefault(who, collections.deque())
            while q and now - q[0] >= WINDOW_S:
                q.popleft()
            if len(q) >= self.per_min:
                return max(1, int(WINDOW_S - (now - q[0])) + 1)
            q.append(now)
            if len(self.calls) > 4096:       # forget identities that are idle
                for k in [k for k, v in self.calls.items() if not v or now - v[-1] >= WINDOW_S]:
                    del self.calls[k]
            return 0


STT_LIMIT = RateLimit(STT_PER_MIN)
TTS_LIMIT = RateLimit(TTS_PER_MIN)


def check_rate(limiter, ident):
    wait = limiter.take(ident)
    if wait:
        raise Error(429, "rate_limited", "at most %d requests a minute; try again in %d s"
                    % (limiter.per_min, wait), retry_after=wait)


# ------------------------------------------------------------------ upstream
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a, **_k):
        return None


def _post(which, half, path, data, ctype, accept, limit):
    """POST to the upstream: its answer's bytes (at most `limit`). Never follows a redirect, never
    uses a proxy. Raises Error 502 upstream_error / 504 upstream_timeout; the reason goes to stderr
    only."""
    hdrs = {"Content-Type": ctype, "Accept": accept, "User-Agent": "agent-switchboard-voice"}
    if half.get("key"):
        hdrs["Authorization"] = "Bearer " + half["key"]
    req = urllib.request.Request(half["base_url"] + path, data=data, headers=hdrs, method="POST")
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.ProxyHandler({}))
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=half["timeout_s"]) as r:
            raw = r.read(limit + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        log("%s upstream answered http_%d" % (which, exc.code))
        raise Error(502, "upstream_error", "the %s service answered with an error" % which.upper()) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            log("%s upstream timed out after %.1f s" % (which, time.monotonic() - t0))
            raise Error(504, "upstream_timeout", "the %s service did not answer in time" % which.upper()) from None
        log("%s upstream unreachable" % which)
        raise Error(502, "upstream_error", "the %s service is unreachable" % which.upper()) from None
    except (socket.timeout, TimeoutError):
        log("%s upstream timed out after %.1f s" % (which, time.monotonic() - t0))
        raise Error(504, "upstream_timeout", "the %s service did not answer in time" % which.upper()) from None
    except (OSError, ValueError, http.client.HTTPException):
        log("%s upstream failed" % which)
        raise Error(502, "upstream_error", "the %s service failed" % which.upper()) from None
    if len(raw) > limit:
        log("%s upstream answer over %d bytes" % (which, limit))
        raise Error(502, "upstream_error", "the %s service answered too much" % which.upper())
    return raw


def transcribe(half, audio, ctype, language=None):
    """STT: the audio bytes (ctype one of AUDIO_TYPES) -> one clean line of text ("" for silence)."""
    t = audio_type(ctype)
    boundary = "----board-voice-" + secrets.token_hex(12)
    fields = [("model", half["model"]), ("response_format", "json")]
    lang = language or half.get("language")
    if lang:
        fields.append(("language", lang))
    if half.get("prompt"):
        fields.append(("prompt", half["prompt"]))
    parts = []
    for name, value in fields:
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                      % (boundary, name, value)).encode("utf-8"))
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"audio.%s\"\r\n"
                  "Content-Type: %s\r\n\r\n" % (boundary, AUDIO_TYPES[t], t)).encode("ascii"))
    parts.append(audio)
    parts.append(("\r\n--%s--\r\n" % boundary).encode("ascii"))
    raw = _post("stt", half, "/audio/transcriptions", b"".join(parts),
                   "multipart/form-data; boundary=" + boundary, "application/json", MAX_STT_REPLY)
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        log("stt upstream answer is not JSON")
        raise Error(502, "upstream_error", "the STT service answered something unexpected") from None
    text = obj.get("text") if isinstance(obj, dict) else None
    if not isinstance(text, str):
        log("stt upstream answer has no text")
        raise Error(502, "upstream_error", "the STT service answered something unexpected")
    text = clean_text(text)
    if len(text) > MAX_STT_TEXT:
        log("stt upstream text over %d characters" % MAX_STT_TEXT)
        raise Error(502, "upstream_error", "the STT service answered something unexpected")
    return text


def tts_text(v):
    """The text to speak: one clean line, 1..MAX_TTS_CHARS characters. Raises Error 400 / 413."""
    if not isinstance(v, str):
        raise Error(400, "bad_text", "text must be a non-empty string")
    t = clean_text(v)
    if not t:
        raise Error(400, "bad_text", "text must be a non-empty string")
    if len(t) > MAX_TTS_CHARS:
        raise Error(413, "too_large", "at most %d characters" % MAX_TTS_CHARS)
    return t


def speak(half, text):
    """TTS: (audio bytes, Content-Type) for already checked text (tts_text)."""
    body = json.dumps({"model": half["model"], "voice": half["voice"], "input": text,
                       "response_format": half["format"]}, ensure_ascii=False).encode("utf-8")
    raw = _post("tts", half, "/audio/speech", body, "application/json", "audio/*", MAX_TTS_REPLY)
    if not raw:
        log("tts upstream answer is empty")
        raise Error(502, "upstream_error", "the TTS service answered no audio")
    return raw, FORMATS[half["format"]]
