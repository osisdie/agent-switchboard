#!/usr/bin/env python3
"""Releases: an append-only log of what each repo released and what runs in each environment
(docs/contract.md, "Releases"), for the board's Releases panel and `board release --list`. It only
records what sessions report: it never tags, deploys, approves or calls git, CI or a tracker.

$BOARD_HOME/releases/releases.jsonl (0600), one record per line, written under releases/releases.lock:

  release  {id, at, kind: "release", repo, tag, commit|null, note|null, url|null, migrations|null, by}
  env      {id, at, kind: "env", repo, env, tag, note|null, by}      note: what is pending, free text

The newest release record of a repo is its latest release; the newest env record of a repo and an
environment is what runs there. Environments come from fleet.yaml (`releases.environments`, in
column order); `releases.repos` is an optional allowlist; `releases.production` names the
environment the page shows the production gate beside. Optional `releases.links` templates (and `repos`
entries {name, path, links}, `ticket_prefixes`, the tickets trackers' links) give GET /api/releases
server-built links to the code host and the tracker (with_links; docs "Releases: links").

Every record goes through the done-tickets rules (lib/done_tickets.py): the note is one line, no
control or format characters, never relay-shaped, scrubbed by the secret guard and cut to 200
characters; a url is kept only when it is https with no user or password. A report identical to
the newest record for the same repo (and environment) within 24 h is a duplicate: nothing is
written. Retention: 180 days and at most 2000 records, trimmed on write, but the newest record
for each repo and each repo+environment is always kept, so a row never goes blank.

CLI (bin/board):
  board release REPO TAG --from CODE [--commit SHA] [--note TEXT] [--url URL] [--migrations N]
  board release env REPO ENV TAG --from CODE [--note TEXT]
  board release --list [--history [--limit N]] [--json]
"""
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import done_tickets  # noqa: E402
import fleet  # noqa: E402
import guard  # noqa: E402

FILE = os.path.join("releases", "releases.jsonl")
LOCK = os.path.join("releases", "releases.lock")
KINDS = ("release", "env")
KEEP_MS = 180 * 24 * 3600 * 1000
KEEP_LINES = 2000
DEDUPE_MS = 24 * 3600 * 1000
MAX_REPOS = 100                     # distinct repos the log holds (each keeps its newest records)
MAX_ENVS = 12
MIGRATIONS_MAX = 999
PAGE_LIMIT = 50
PAGE_MAX = 100
RESERVED = ("env", "probe")        # `board release env ...`, `board release probe ...`
REPO_RE = re.compile(r"[a-z][a-z0-9_.-]{0,63}")
ENV_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,79}")
COMMIT_RE = re.compile(r"[0-9a-fA-F]{7,40}")
ID_RE = re.compile(r"r-[0-9]{1,16}-[0-9a-f]{6}")


class Bad(ValueError):
    pass


class Busy(Bad):
    """The log's lock was not free in time (exit 1; every other Bad is exit 2)."""


def now_ms():
    return done_tickets.now_ms()


_int = done_tickets._int  # noqa: SLF001 - the same lenient int


# ------------------------------------------------------------------ config
def config(cfg=None):
    """fleet.yaml `releases` -> {environments: [..], repos: [..], production: env|None}. Names that
    do not fit the patterns are dropped; duplicates keep their first place."""
    cfg = cfg if cfg is not None else fleet.load_fleet()
    r = cfg.get("releases") if isinstance(cfg.get("releases"), dict) else {}

    def names(v, rx, cap):
        out = []
        for x in v if isinstance(v, list) else []:
            x = str(x).strip() if isinstance(x, (str, int)) else ""
            if rx.fullmatch(x) and x not in out and x not in RESERVED:
                out.append(x)
        return out[:cap]

    envs = names(r.get("environments"), ENV_RE, MAX_ENVS)
    prod = r.get("production")
    prod = prod if isinstance(prod, str) and prod in envs else None
    # repos: names, or mappings {name, path?, links?} (the code host path and per-repo link
    # templates, see links_config); either way an entry is part of the allowlist
    items = r.get("repos") if isinstance(r.get("repos"), list) else []
    repos = names([x.get("name") if isinstance(x, dict) else x for x in items], REPO_RE, MAX_REPOS)
    extra = {}
    for x in items:
        if isinstance(x, dict) and x.get("name") in repos and x["name"] not in extra:
            extra[x["name"]] = {k: x.get(k) for k in ("path", "links") if x.get(k) is not None}
    return {"environments": envs, "repos": repos, "production": prod, "repo_extra": extra}


def check_repo(repo, conf):
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo) or repo in RESERVED:
        raise Bad("a repo is lowercase letters, digits and _ . - (at most 64, starting with a letter; not 'env' or 'probe')")
    if conf["repos"] and repo not in conf["repos"]:
        raise Bad("repo %s is not in fleet.yaml releases.repos" % repo)


def check_tag(tag):
    if not isinstance(tag, str) or not TAG_RE.fullmatch(tag):
        raise Bad("a tag is letters, digits and . _ + - (at most 80, starting with a letter or digit)")


def check_by(by):
    if not (isinstance(by, str) and done_tickets.CODE_RE.fullmatch(by)):
        raise Bad("--from must be a session code (letters, digits and _ . : @ -, at most 64)")


# ------------------------------------------------------------------ store
def _path(home, rel):
    return os.path.join(home, rel)


@contextlib.contextmanager
def _locked(home, timeout_s=10.0):
    os.makedirs(os.path.join(home, "releases"), mode=0o700, exist_ok=True)
    fd = os.open(_path(home, LOCK), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        end = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise Busy("the release log is busy; try again") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def _valid(r):
    if not isinstance(r, dict) or r.get("kind") not in KINDS or not isinstance(r.get("id"), str):
        return False
    if not isinstance(r.get("repo"), str) or not isinstance(r.get("tag"), str):
        return False
    return r["kind"] == "release" or isinstance(r.get("env"), str)


def load(home):
    """Every record, oldest first (unreadable lines are skipped)."""
    try:
        with open(_path(home, FILE), "rb") as fh:
            raw = fh.read()
    except OSError:
        return []
    out = []
    for ln in raw.decode("utf-8", "replace").splitlines():
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if _valid(r):
            out.append(r)
    out.sort(key=lambda r: (_int(r.get("at")), r["id"]))
    return out


_CACHE = {}


def cached(home):
    """load() for readers, reused while the file's inode, size and mtime stay the same."""
    try:
        st = os.stat(_path(home, FILE))
    except OSError:
        return []
    sig = (st.st_ino, st.st_size, st.st_mtime_ns)
    hit = _CACHE.get(home)
    if hit and hit[0] == sig:
        return list(hit[1])
    rows = load(home)
    _CACHE[home] = (sig, rows)
    return list(rows)


def _slot(r):
    """What a record is the newest of: ("release", repo) or ("env", repo, env)."""
    return ("release", r["repo"]) if r["kind"] == "release" else ("env", r["repo"], r["env"])


def _newest(rows):
    """{slot: record}: the newest record of each slot (rows oldest first)."""
    out = {}
    for r in rows:
        out[_slot(r)] = r
    return out


SAME = {"release": ("tag", "commit", "note", "url", "migrations"), "env": ("tag", "note")}


def _dup(rows, rec, now):
    prev = _newest(rows).get(_slot(rec))
    if prev and now - _int(prev.get("at")) < DEDUPE_MS and all(prev.get(k) == rec.get(k) for k in SAME[rec["kind"]]):
        return prev
    return None


def trim(rows, now, allow=()):
    """Retention: records younger than KEEP_MS, at most KEEP_LINES - 1 (room for the next one),
    the oldest dropped first; the newest record of every slot is always kept, but with a repo
    allowlist (allow) only for allowlisted repos: the others are hidden and age out."""
    pinned = {r["id"] for r in _newest(rows).values() if not allow or r["repo"] in allow}
    keep = [r for r in rows if r["id"] in pinned or now - _int(r.get("at")) < KEEP_MS]
    extra = len(keep) - (KEEP_LINES - 1)
    if extra > 0:
        out = []
        for r in keep:
            if extra > 0 and r["id"] not in pinned:
                extra -= 1
                continue
            out.append(r)
        keep = out
    return keep


def _rewrite(home, rows):
    path = _path(home, FILE)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _append(home, rec, conf):
    now = rec["at"]
    with _locked(home):
        rows = load(home)
        dup = _dup(rows, rec, now)
        if dup:
            return dup, True
        # The cap guards a log without an allowlist; an allowlisted repo (check_repo) never meets it.
        repos = {r["repo"] for r in rows}
        if not conf["repos"] and rec["repo"] not in repos and len(repos) >= MAX_REPOS:
            raise Bad("the release log already holds %d repos; list them in fleet.yaml releases.repos" % MAX_REPOS)
        keep = trim(rows, now, conf["repos"])
        if len(keep) != len(rows):
            _rewrite(home, keep + [rec])
        else:
            fd = os.open(_path(home, FILE), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    _audit(home, rec)
    return rec, False


def _new_id(now):
    return "r-%d-%s" % (now, secrets.token_hex(3))


def record_release(home, repo, tag, by, commit=None, note=None, url=None, migrations=None, now=None, cfg=None):
    """A repo released TAG. Returns (record, duplicate)."""
    conf = config(cfg)
    check_repo(repo, conf)
    check_tag(tag)
    check_by(by)
    if commit not in (None, "") and not (isinstance(commit, str) and COMMIT_RE.fullmatch(commit)):
        raise Bad("--commit is 7 to 40 hex digits")
    if migrations not in (None, ""):
        m = str(migrations)
        if not m.isdigit() or int(m) > MIGRATIONS_MAX:
            raise Bad("--migrations is 0..%d" % MIGRATIONS_MAX)
        migrations = int(m)
    else:
        migrations = None
    now = now_ms() if now is None else int(now)
    rec = {"id": _new_id(now), "at": now, "kind": "release", "repo": repo, "tag": tag,
           "commit": commit.lower() if commit else None, "note": done_tickets.clean(note) or None,
           "url": done_tickets.clean_url(url), "migrations": migrations, "by": by}
    return _append(home, rec, conf)


def record_env(home, repo, env, tag, by, note=None, now=None, cfg=None):
    """TAG runs in ENV for REPO (note: what is still pending there). Returns (record, duplicate)."""
    conf = config(cfg)
    if not conf["environments"]:
        raise Bad("no environments are configured: set fleet.yaml releases.environments (e.g. [dev, staging, prod])")
    check_repo(repo, conf)
    if env not in conf["environments"]:
        raise Bad("environment %s is not in fleet.yaml releases.environments (%s)" % (
            fleet.safe_text(str(env))[:32], ", ".join(conf["environments"])))
    check_tag(tag)
    check_by(by)
    now = now_ms() if now is None else int(now)
    rec = {"id": _new_id(now), "at": now, "kind": "env", "repo": repo, "env": env, "tag": tag,
           "note": done_tickets.clean(note) or None, "by": by}
    return _append(home, rec, conf)


def _audit(home, rec):
    """No free text: no note, no url."""
    ev = {"ts": rec["at"], "type": "release", "action": "reported" if rec["kind"] == "release" else "env",
          "repo": rec["repo"], "tag": rec["tag"], "by": rec["by"], "id": rec["id"]}
    if rec["kind"] == "env":
        ev["env"] = rec["env"]
    try:
        with open(os.path.join(home, "events.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ reads
REL_KEYS = ("id", "at", "tag", "commit", "note", "url", "migrations", "by")
ENV_KEYS = ("id", "at", "tag", "note", "by")


def view(r):
    keys = ("id", "at", "kind", "repo") + (("tag", "commit", "note", "url", "migrations", "by") if r["kind"] == "release"
                                           else ("env", "tag", "note", "by"))
    return {k: r.get(k) for k in keys}


def current(home, cfg=None):
    """The panel: one row per repo, its latest release and, for each configured environment, what
    runs there. With fleet.yaml releases.repos: exactly those, in order (other repos' records stay
    on disk, hidden, like environments that are not configured); without it every repo, by name."""
    conf = config(cfg)
    newest = _newest(cached(home))
    names = list(conf["repos"]) or sorted({k[1] for k in newest})
    out = []
    for repo in names:
        rel = newest.get(("release", repo))
        envs = {}
        for e in conf["environments"]:
            r = newest.get(("env", repo, e))
            if r:
                envs[e] = {k: r.get(k) for k in ENV_KEYS}
        out.append({"repo": repo, "latest": {k: rel.get(k) for k in REL_KEYS} if rel else None, "envs": envs})
    return {"environments": conf["environments"], "production": conf["production"], "repos": out}


def history(home, before=None, limit=PAGE_LIMIT):
    """Every record, newest first. before: (at, id) of the last one shown. {items, next}."""
    rows = cached(home)
    rows.reverse()
    if before is not None:
        rows = [r for r in rows if (_int(r.get("at")), r["id"]) < before]
    items = rows[:limit]
    nxt = "%d.%s" % (_int(items[-1].get("at")), items[-1]["id"]) if len(rows) > limit else None
    return {"items": [view(r) for r in items], "next": nxt}


def query(qs):
    """GET /api/releases query: history (1), before, limit (each at most once). Returns
    (history, before, limit) or raises ValueError(detail)."""
    if set(qs) - {"history", "before", "limit"} or any(len(v) != 1 for v in qs.values()):
        raise ValueError("expected history, before and limit, each at most once")
    hist = "history" in qs
    if hist and qs["history"][0] != "1":
        raise ValueError("history is 1")
    if not hist and ("before" in qs or "limit" in qs):
        raise ValueError("before and limit go with history=1")
    before = None
    if "before" in qs:
        m = re.fullmatch(r"([0-9]{1,16})\.(.+)", qs["before"][0])
        if not m or not ID_RE.fullmatch(m.group(2)):
            raise ValueError("before is <at>.<id> from the previous page's next")
        before = (int(m.group(1)), m.group(2))
    limit = PAGE_LIMIT
    if "limit" in qs:
        v = qs["limit"][0]
        if not v.isdigit() or not 1 <= int(v) <= PAGE_MAX:
            raise ValueError("limit is 1..%d" % PAGE_MAX)
        limit = int(v)
    return hist, before, limit


def summary(home, cfg=None):
    """For the page state (no notes, tags or links): the newest record's time, how many there
    are, the configuration (environments, production, and allowlist_sig: a short hash of the repo
    allowlist, never its names, as the summary also reaches the anonymous Artifact mirror; a change
    to any of them makes the page fetch again), links_sig (a short hash of the link configuration,
    see links_sig), how many repos are shown and how many of their repo+environment pairs have
    something pending."""
    cfg = cfg if cfg is not None else fleet.load_fleet()
    conf = config(cfg)
    rows = cached(home)
    newest = _newest(rows)
    shown = set(conf["repos"]) or {k[1] for k in newest}
    pending = sum(1 for k, r in newest.items()
                  if k[0] == "env" and k[1] in shown and k[2] in conf["environments"] and r.get("note"))
    return {"latest_at": _int(rows[-1].get("at")) if rows else None, "total": len(rows),
            "repos": len(shown), "environments": conf["environments"], "production": conf["production"],
            "allowlist_sig": allowlist_sig(home, conf["repos"]), "links_sig": links_sig(home, links_config(cfg)),
            "pending": pending}


SIG_KEY = os.path.join("releases", "sig.key")
_SIG_KEYS = {}


def sig_key(home):
    """The random salt behind allowlist_sig and links_sig: $BOARD_HOME/releases/sig.key (0600, 32
    random bytes as hex), made once (a full temp file, then a hard link, so a racing writer's key is
    kept) and never a symlink; an existing key readable by others is chmod-ed to 0600. Unreadable or
    unwritable: a per-process random salt, with one warning (the page then fetches once more after a
    restart, nothing else)."""
    if home in _SIG_KEYS:
        return _SIG_KEYS[home]
    path = os.path.join(home, SIG_KEY)

    def read():
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as fh:
            if os.fstat(fh.fileno()).st_mode & 0o077:
                try:
                    os.fchmod(fh.fileno(), 0o600)
                except OSError:
                    _once("board: $BOARD_HOME/releases/sig.key is readable by others and could not be made 0600")
            v = fh.read(129).strip()
        if not re.fullmatch(rb"[0-9a-f]{64}", v):
            raise ValueError("not a key")
        return bytes.fromhex(v.decode())

    key = None
    try:
        key = read()
    except FileNotFoundError:
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            tmp = "%s.tmp.%d.%s" % (path, os.getpid(), secrets.token_hex(4))
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(secrets.token_hex(32) + "\n")
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)          # also after a failed write (ENOSPC): no temp file left
            key = read()
        except (OSError, ValueError):
            key = None
    except (OSError, ValueError):
        key = None
    if key is None:
        _once("board: $BOARD_HOME/releases/sig.key is not usable; release signatures use a per-process salt")
    _SIG_KEYS[home] = key or secrets.token_bytes(32)
    return _SIG_KEYS[home]


def _sig(home, what, data):
    """HMAC-SHA256 of data under the board's salt, first 12 hex characters: it changes when the
    configuration changes, and a guess of the configuration cannot be checked against it."""
    return hmac.new(sig_key(home), (what + "\0" + data).encode("utf-8"), hashlib.sha256).hexdigest()[:12]


def allowlist_sig(home, repos):
    """The keyed hash (_sig) of the comma-joined allowlist; None without one."""
    return _sig(home, "allowlist", ",".join(repos)) if repos else None


# ------------------------------------------------------------------ links
# Links to the code host and the tracker, built by the server only, from fleet.yaml templates
# (docs/contract.md, "Releases: links"). The page never sees a template; the state summary, /api/v1
# and the Artifact mirror never see a link (links_sig is a hash).
LINK_KINDS = {"tag": ("tag", {"repo", "path", "tag"}), "commit": ("commit", {"repo", "path", "commit"})}
TICKET_PLACEHOLDERS = {"key"}
AUTHORITY_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,252}[A-Za-z0-9])?(?::[0-9]{1,5})?")
BRACE_RE = re.compile(r"\{[^{}]*\}")
PATH_RE = re.compile(r"[A-Za-z0-9_.~-]{1,100}(?:/[A-Za-z0-9_.~-]{1,100}){0,9}")
PREFIX_RE = re.compile(r"[A-Z][A-Z0-9_]{0,15}")
PREFIXES_MAX = 50
TOKEN_MAX = 32                                                # longer tokens are never matched
TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._#-]*")    # a ticket key candidate in a note (a run over 100: none)
TOKEN_TRAIL = "._#-"                                          # "ABC-1." at the end of a sentence
TICKET_LINKS_MAX = 20
# A tracker key_pattern reused for release notes and done-ticket links must have this shape: optional ^, PREFIX or
# (PREFIX|...) / (?:PREFIX|...), "-", digits as [0-9] or \d with +, *, {m}, {m,} or {m,n} (n <= 16),
# optional $.
# The board then matches its own rebuilt pattern, never the tracker's regex.
SIMPLE_KEY_RE = re.compile(r"\^?(?:([A-Z][A-Z0-9_]{0,15})|\((?:\?:)?([A-Z][A-Z0-9_]{0,15}(?:\|[A-Z][A-Z0-9_]{0,15}){0,49})\))"
                           r"-(?:\[0-9\]|\\d)(\+|\*|\{([0-9]{1,2})(?:,([0-9]{0,2}))?\})\$?")
SAMPLE = {"repo": "app", "path": "group/app", "tag": "v1.0.0", "commit": "0123456789abcdef", "key": "ABC-123", "id": "ABC-123"}
_WARNED = set()


def _warn(what, why, verb="ignored"):
    """One stderr line per problem per process (board-serve rebuilds the state often); never the
    template or pattern itself."""
    _once("board: fleet.yaml %s %s: %s" % (what, verb, why))


def _once(msg):
    if msg not in _WARNED:
        _WARNED.add(msg)
        sys.stderr.write(msg + "\n")


def template_problem(t, allowed, required):
    """Why t is not a usable link template, or None: https, a plain host[:port] (no user, no @ or %,
    no placeholder), only the allowed {placeholders} and no other brace, the required one present,
    at most URL_MAX bytes, and a filled sample passes done_tickets.url_problem."""
    if not isinstance(t, str) or not t:
        return "not a string"
    if len(t.encode("utf-8")) > done_tickets.URL_MAX:
        return "longer than %d bytes" % done_tickets.URL_MAX
    if not t.startswith("https://"):
        return "not https"
    auth = re.split(r"[/?#]", t[8:], maxsplit=1)[0]
    if "@" in auth or "%" in auth:
        return "a user, @ or % before the path"
    if not AUTHORITY_RE.fullmatch(auth):
        return "the host is not a plain host[:port] (no placeholder there)"
    found = BRACE_RE.findall(t)
    names = {b[1:-1] for b in found}
    if BRACE_RE.sub("", t).count("{") or BRACE_RE.sub("", t).count("}"):
        return "a stray brace"
    bad = sorted(n for n in names if n not in allowed)
    if bad:
        return "%s (known: %s)" % (_name(bad[0], "unknown placeholder {%s}", "an unknown placeholder"),
                                   ", ".join("{%s}" % a for a in sorted(allowed)))
    if required not in names:
        return "no {%s}" % required
    u = fill(t, SAMPLE)
    why = done_tickets.url_problem(u)
    if why:
        return "the filled link: " + why
    if guard.scrub(u) != u:
        return "the secret guard would redact it"
    return None


def _name(n, shown, hidden):
    """A placeholder or key name in a warning only when it is a plain [a-z_]{1,16} word: the
    rest of a template (a host, a path) never reaches the log."""
    return shown % n if isinstance(n, str) and re.fullmatch(r"[a-z_]{1,16}", n) else hidden


def _seg(v):
    return urllib.parse.quote(str(v), safe="")


def fill(t, ctx):
    """Substitute each placeholder, percent-encoded per path segment: {path} keeps its "/"
    separators and encodes each segment; any other value is one segment ("/", "?", "#", "%",
    spaces encoded; letters, digits and - . _ ~ stay readable)."""
    def one(m):
        name = m.group(1)
        v = ctx.get(name)
        if v is None:
            raise KeyError(name)
        return "/".join(_seg(p) for p in str(v).split("/")) if name == "path" else _seg(v)
    return re.sub(r"\{([a-z_][a-z0-9_]*)\}", one, t)


def make_link(t, ctx):
    """A filled template, or None: a missing value, or a result url_problem refuses (over 500
    bytes, ...); a kept link goes through the secret guard, like a reported url."""
    if not t:
        return None
    try:
        u = fill(t, ctx)
    except KeyError:
        return None
    return None if done_tickets.url_problem(u) else guard.scrub(u)


def _templates(spec, where, kinds):
    out = {}
    spec = spec if isinstance(spec, dict) else {}
    for k in sorted(spec, key=str):     # YAML keys may be ints
        if k not in kinds:
            _warn(where, _name(k, "unknown link %s", "an unknown link") + " (known: %s)" % ", ".join(sorted(kinds)))
            continue
        need, allowed = kinds[k]
        why = template_problem(spec[k], allowed, need)
        if why:
            _warn("%s.%s" % (where, k), why)
        else:
            out[k] = spec[k]
    return out


def prefixes_pattern(prefixes):
    """releases.ticket_prefixes [ABC, OPS] -> the compiled ^(?:ABC|OPS)-[0-9]{1,9}$, or (None,
    reason). Each prefix is [A-Z][A-Z0-9_]{0,15}, at most 50; there is no free-form regex."""
    if not isinstance(prefixes, list) or not prefixes:
        return None, "not a list of prefixes"
    if len(prefixes) > PREFIXES_MAX:
        return None, "more than %d prefixes" % PREFIXES_MAX
    if not all(isinstance(p, str) and PREFIX_RE.fullmatch(p) for p in prefixes):
        return None, "a prefix is not [A-Z][A-Z0-9_]{0,15}"
    return re.compile(r"^(?:%s)-[0-9]{1,9}$" % "|".join(re.escape(p) for p in dict.fromkeys(prefixes))), None


def simple_key_pattern(pat):
    """A tracker key_pattern of the simple shape PREFIX-[0-9]+ (see SIMPLE_KEY_RE) -> the board's
    own bounded pattern ^(?:PREFIX|...)-[0-9]{m,n}$ (n at most 16), or None for anything else."""
    m = SIMPLE_KEY_RE.fullmatch(pat) if isinstance(pat, str) and len(pat) <= 1000 else None
    if not m:
        return None
    one, many, q, lo, hi = m.groups()
    names = [one] if one else many.split("|")
    if q in ("+", "*"):
        lo, hi = (1 if q == "+" else 0), 16
    else:
        lo = int(lo)
        hi = lo if hi is None else 16 if hi == "" else int(hi)    # {m}, {m,} (open: 16), {m,n}
    lo = max(lo, 1)
    if hi > 16 or lo > hi:                                          # also {0} and {0,0}: no digits
        return None
    return re.compile(r"^(?:%s)-[0-9]{%d,%d}$" % ("|".join(re.escape(n) for n in dict.fromkeys(names)), lo, hi))


def _trackers(cfg):
    """The ticket trackers reused for release notes and done-ticket links, from fleet.yaml
    `tickets.trackers`, read directly (no token, no request, no provider object): ([(pattern, link
    template)], named), where named maps every configured tracker name to its (pattern, link) or
    None when that tracker is not reused (in named, the first of a duplicated name wins, as the
    tickets routing does for tracker:KEY; the KEY-only list keeps every reused entry). A tracker counts when its key_pattern has the simple PREFIX-[0-9]+ shape (the board
    matches its own rebuilt pattern, simple_key_pattern) and its get.link passes template_problem
    with {key} (or {id} when there is no resolve step: then id is the key). A tracker whose link
    needs a resolved {id} is skipped with a warning."""
    t = cfg.get("tickets") if isinstance(cfg.get("tickets"), dict) else {}
    out, named = [], {}
    for i, tr in enumerate(t.get("trackers") if isinstance(t.get("trackers"), list) else []):
        if not isinstance(tr, dict):
            continue
        name = tr.get("name") if isinstance(tr.get("name"), str) and done_tickets.NAME_RE.fullmatch(tr["name"]) else None
        first = name is not None and name not in named
        if first:
            named[name] = None
        g = tr.get("get") if isinstance(tr.get("get"), dict) else {}
        link, pat = g.get("link"), tr.get("key_pattern")
        if not isinstance(link, str) or not isinstance(pat, str):
            continue
        where = "tickets.trackers[%d]" % i
        if tr.get("resolve") and "{id}" in link:
            _warn(where, "needs resolve", verb="not reused for ticket links")
            continue
        rx = simple_key_pattern(pat)
        if rx is None:
            _warn(where, "its key_pattern is not a simple PREFIX-[0-9]+ shape", verb="not reused for ticket links")
            continue
        why = template_problem(link, {"key", "id"}, "id" if "{id}" in link and "{key}" not in link else "key")
        if why:
            _warn(where + ".get.link", why, verb="not reused for ticket links")
            continue
        out.append((rx, link))
        if first:
            named[name] = (rx, link)
    return out, named


def links_config(cfg=None):
    """The validated link configuration: links {tag, commit} (global templates), repos {name: {path,
    links}}, trackers [(rebuilt key pattern, link template)], named {tracker name: (pattern, link)
    | None} (not part of links_doc: release notes never use it) and fallback (the pattern built
    from releases.ticket_prefixes, releases.links.ticket) or None. Bad entries are dropped with one
    warning each."""
    cfg = cfg if cfg is not None else fleet.load_fleet()
    conf = config(cfg)
    r = cfg.get("releases") if isinstance(cfg.get("releases"), dict) else {}
    spec = r.get("links") if isinstance(r.get("links"), dict) else {}
    glob = _templates({k: v for k, v in spec.items() if k != "ticket"}, "releases.links", LINK_KINDS)
    repos = {}
    for name, x in conf["repo_extra"].items():
        path = x.get("path")
        if path is not None and not (isinstance(path, str) and PATH_RE.fullmatch(path)
                                     and not any(p in (".", "..") for p in path.split("/"))):
            _warn("releases.repos[%s].path" % name, "not a host path (segments of letters, digits and _ . ~ -; no . or ..)")
            path = None
        own = _templates(x.get("links"), "releases.repos[%s].links" % name, LINK_KINDS)
        if path or own:
            repos[name] = {"path": path, "links": own}
    fallback = None
    if spec.get("ticket") is not None or r.get("ticket_prefixes") is not None:
        why = template_problem(spec.get("ticket"), TICKET_PLACEHOLDERS, "key") if spec.get("ticket") is not None else "no releases.links.ticket"
        rx, pwhy = prefixes_pattern(r.get("ticket_prefixes")) if r.get("ticket_prefixes") is not None else (None, "no releases.ticket_prefixes")
        if why:
            _warn("releases.links.ticket", why)
        elif pwhy:
            _warn("releases.ticket_prefixes", pwhy)
        else:
            fallback = (rx, spec["ticket"])
    trackers, named = _trackers(cfg)
    return {"links": glob, "repos": repos, "trackers": trackers, "named": named, "fallback": fallback}


def links_sig(home, lc):
    """The keyed hash (_sig) of the link configuration (None without any), for the state summary:
    a change makes the page fetch the rows again; it never carries a template, host or name, and a
    guessed configuration cannot be checked against it."""
    if not (lc["links"] or lc["repos"] or lc["trackers"] or lc["fallback"]):
        return None
    return _sig(home, "links", links_doc(lc))


def links_doc(lc):
    """The link configuration as canonical JSON text (what links_sig signs)."""
    doc = {"links": lc["links"], "repos": lc["repos"], "trackers": [[p.pattern, t] for p, t in lc["trackers"]],
           "fallback": [lc["fallback"][0].pattern, lc["fallback"][1]] if lc["fallback"] else None}
    return json.dumps(doc, sort_keys=True)


def _key_templates(key, lc):
    """The link templates a ticket KEY matches: the reused trackers' whose rebuilt key_pattern
    fullmatches it, else the releases.ticket_prefixes fallback's. More than one means ambiguous."""
    hits = {t for p, t in lc["trackers"] if p.fullmatch(key)}
    if not hits and lc["fallback"] and lc["fallback"][0].fullmatch(key):
        hits = {lc["fallback"][1]}
    return hits


def ticket_link(key, lc, provider=None):
    """The tracker link for one ticket KEY (a done ticket), or None. A provider that names a
    configured tracker decides alone: that tracker's link when it is reused and its rebuilt pattern
    fullmatches KEY, else None (never another tracker or the ticket_prefixes fallback). Otherwise
    (no provider, or one no tracker is named) the same templates and matching as a key in a release
    note (ticket_keys): None when nothing matches, two trackers with different links match, or the
    filled link is refused."""
    if not isinstance(key, str) or not done_tickets.KEY_RE.fullmatch(key):
        return None
    named = lc.get("named") or {}
    if isinstance(provider, str) and provider in named:
        hit = named[provider]
        return make_link(hit[1], {"key": key, "id": key}) if hit and hit[0].fullmatch(key) else None
    hits = _key_templates(key, lc)
    return make_link(hits.pop(), {"key": key, "id": key}) if len(hits) == 1 else None


def _same_url(a, b):
    """a and b name the same page: scheme and host compared without case, a trailing "/" on the
    path ignored; the rest exactly."""
    try:
        x, y = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
    except ValueError:
        return False
    norm = lambda u: (u.scheme.lower(), u.netloc.lower(), u.path.rstrip("/"), u.query, u.fragment)  # noqa: E731
    return norm(x) == norm(y)


def ticket_keys(note, lc):
    """[(key, url)] for ticket keys in a note, in order, each key once, at most 20. A token is a
    run of letters, digits and . _ # - (trailing . _ # - dropped when that matches); it is a key
    when a tracker's key_pattern fullmatches it (two trackers with different links: skipped, as the
    tickets routing refuses an ambiguous key), else when the releases.ticket_prefixes pattern does.
    A token over 32 characters is never matched; every pattern here is the board's own bounded one."""
    out, seen = [], set()
    if not isinstance(note, str) or not (lc["trackers"] or lc["fallback"]):
        return out
    for m in TOKEN_RE.finditer(note):
        tok = m.group(0)
        for key in dict.fromkeys((tok, tok.rstrip(TOKEN_TRAIL))):
            if not key or len(key) > TOKEN_MAX or key in seen or not done_tickets.KEY_RE.fullmatch(key):
                continue
            hits = _key_templates(key, lc)
            if not hits:
                continue
            seen.add(key)
            url = make_link(hits.pop(), {"key": key, "id": key}) if len(hits) == 1 else None
            if url:
                out.append((key, url))
            break
        if len(out) >= TICKET_LINKS_MAX:
            break
    return out


def _row_links(repo, rec, lc):
    ex = lc["repos"].get(repo) or {}
    tpl = dict(lc["links"], **ex.get("links", {}))
    ctx = {"repo": repo, "path": ex.get("path") or repo, "tag": rec.get("tag"), "commit": rec.get("commit")}
    return {"tag": make_link(tpl.get("tag"), ctx), "commit": make_link(tpl.get("commit"), ctx) if rec.get("commit") else None}


def _tickets_of(rec, lc):
    return [{"key": k, "url": u} for k, u in ticket_keys(rec.get("note"), lc)]


def with_links(out, cfg=None):
    """GET /api/releases: add the server-built links to current() rows ({latest: {links: {tag,
    commit}, ticket_links}, envs: {e: {links: {tag}, ticket_links}}}) or history() items (links,
    ticket_links). Every value is a url or null; ticket_links a list of {key, url}."""
    lc = links_config(cfg)
    for row in out.get("repos") or []:
        if row.get("latest"):
            row["latest"]["links"] = _row_links(row["repo"], row["latest"], lc)
            row["latest"]["ticket_links"] = _tickets_of(row["latest"], lc)
        for e in (row.get("envs") or {}).values():
            e["links"] = {"tag": _row_links(row["repo"], e, lc)["tag"]}
            e["ticket_links"] = _tickets_of(e, lc)
    for it in out.get("items") or []:
        lk = _row_links(it["repo"], it, lc)
        it["links"] = lk if it.get("kind") == "release" else {"tag": lk["tag"]}
        it["ticket_links"] = _tickets_of(it, lc)
    return out


def with_done_links(out, cfg=None):
    """GET /api/done-tickets: add links {ticket: url|null} to each item, the KEY's tracker link
    (ticket_link, with the record's provider). An item's recorded url that names the same page
    (_same_url) is dropped (null): the page shows a recorded url only when it adds something (an
    MR, a deeper page). Origin-only urls were already dropped by done_tickets.view."""
    lc = links_config(cfg)
    for it in out.get("items") or []:
        link = ticket_link(it.get("key"), lc, it.get("provider"))
        it["links"] = {"ticket": link}
        if link and isinstance(it.get("url"), str) and _same_url(it["url"], link):
            it["url"] = None
    return out


def with_state_links(out, cfg=None):
    """GET /api/releases: the tag link of each merged cell (release_probe.merge's row["state"]),
    from the same fleet.yaml templates, so a tag only the probe saw links too."""
    lc = links_config(cfg)
    for row in out.get("repos") or []:
        st = row.get("state") or {}
        for c in [st.get("latest")] + list((st.get("envs") or {}).values()):
            if c and c.get("tag"):
                c["links"] = {"tag": _row_links(row["repo"], c, lc)["tag"]}
    return out


# ------------------------------------------------------------------ CLI
USAGE = """usage: board release REPO TAG --from CODE [--commit SHA] [--note TEXT] [--url URL] [--migrations N]
       board release env REPO ENV TAG --from CODE [--note TEXT]
       board release --list [--history [--limit N]] [--json]
       board release probe [REPO] [--json]

  Records what a repo released and what runs in each environment, for the board's Releases panel.
  It only records: it never tags, deploys, approves or calls git, CI or a tracker.
  REPO TAG     a release: --from is your own session code (a session of this board, else exit 2);
               --commit 7-40 hex digits; --note one line (scrubbed, at most 200 characters, e.g.
               the tickets in it); --url an https link without a user or password (at most 500
               bytes); --migrations 0..999.
  env          TAG now runs in ENV (one of fleet.yaml releases.environments, else exit 2); --note
               says what is still pending there ("infra ticket open"); without it nothing is.
  --list       the current rows (one per repo); --history every record, newest first (default 20,
               at most 100).
  The same report again within 24 h (nothing changed) is a duplicate: nothing is written, exit 0.
  probe        checks release state now with the operator's fleet.yaml releases.probes commands
               (board release probe --help); the board also checks every interval_minutes.

Exit codes: 0 ok or duplicate, 1 the log is busy or could not be written, 2 usage, a bad value,
            an unknown session, environment or repo."""


class Usage(Exception):
    pass


def _parse(args, opts, flags=(), npos=None):
    pos, op, fl = [], {}, set()
    it = iter(args)
    for a in it:
        if a in flags:
            fl.add(a)
        elif a in opts:
            if a in op:
                raise Usage()
            try:
                op[a] = next(it)
            except StopIteration:
                raise Usage() from None
        elif a.startswith("--"):
            raise Usage()
        else:
            pos.append(a)
    if npos is not None and len(pos) != npos:
        raise Usage()
    return pos, op, fl


def _when(at):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime((_int(at)) / 1000))


def _list(args):
    _, op, fl = _parse(args, ("--limit",), ("--list", "--history", "--json"), npos=0)
    if "--list" not in fl:
        raise Usage()
    home = fleet.ensure_home()
    if "--history" in fl:
        lim = op.get("--limit", "20")
        if not lim.isdigit() or not 1 <= int(lim) <= PAGE_MAX:
            sys.stderr.write("board release: --limit is 1..%d\n" % PAGE_MAX)
            return 2
        items = history(home, limit=int(lim))["items"]
        if "--json" in fl:
            print(json.dumps(items, ensure_ascii=False, indent=1))
            return 0
        if not items:
            print("no releases recorded yet")
        for r in items:
            where = r["repo"] + (" @ " + r["env"] if r["kind"] == "env" else "")
            print(fleet.safe_text("%s  %-22s %s  (%s)%s" % (_when(r["at"]), where, r["tag"], r.get("by") or "",
                                                            "  " + r["note"] if r.get("note") else "")))
        return 0
    if "--limit" in op:
        raise Usage()
    cur = current(home)
    if "--json" in fl:
        print(json.dumps(cur, ensure_ascii=False, indent=1))
        return 0
    if not cur["environments"]:
        print("(no environments configured: fleet.yaml releases.environments)")
    if not cur["repos"]:
        print("no releases recorded yet")
    for row in cur["repos"]:
        rel = row["latest"]
        if rel:
            bits = [rel["tag"]] + ([rel["commit"][:12]] if rel.get("commit") else []) + [_when(rel["at"]), rel.get("by") or ""]
            if rel.get("migrations") is not None:
                bits.append("%d migration%s" % (rel["migrations"], "" if rel["migrations"] == 1 else "s"))
            print(fleet.safe_text("%s  %s" % (row["repo"], "  ".join(bits))))
            for extra in (rel.get("note"), rel.get("url")):
                if extra:
                    print("    " + fleet.safe_text(extra))
        else:
            print(fleet.safe_text("%s  (no release reported)" % row["repo"]))
        for e in cur["environments"]:
            r = row["envs"].get(e)
            if not r:
                continue
            mark = "" if not rel else ("  = latest" if r["tag"] == rel["tag"] else "  behind")
            print(fleet.safe_text("    %-10s %s%s  (%s, %s)%s" % (e, r["tag"], mark, r.get("by") or "", _when(r["at"]),
                                                                  "  pending: " + r["note"] if r.get("note") else "")))
    return 0


def _report(args):
    if args and args[0] == "env":
        pos, op, _ = _parse(args[1:], ("--from", "--note"), npos=3)
    else:
        pos, op, _ = _parse(args, ("--from", "--commit", "--note", "--url", "--migrations"), npos=2)
    if "--from" not in op:
        raise Usage()
    why = done_tickets.url_problem(op["--url"]) if "--url" in op else None
    if why:
        sys.stderr.write("board release: %s\n" % why)
        return 2
    home = fleet.ensure_home()
    from tickets import writes  # noqa: PLC0415 - known_session: the one rule for --from
    try:
        check_by(op["--from"])
        if not writes.known_session(home, op["--from"]):
            return _unknown(op["--from"])
        if args[0] == "env":
            rec, dup = record_env(home, pos[0], pos[1], pos[2], op["--from"], note=op.get("--note"))
        else:
            rec, dup = record_release(home, pos[0], pos[1], op["--from"], commit=op.get("--commit"),
                                      note=op.get("--note"), url=op.get("--url"), migrations=op.get("--migrations"))
    except Bad as exc:
        sys.stderr.write("board release: %s\n" % fleet.safe_text(exc))
        return 1 if isinstance(exc, Busy) else 2
    what = rec["repo"] + (" @ " + rec["env"] if rec["kind"] == "env" else "") + " " + rec["tag"]
    if dup:
        print("%s already recorded (%s); nothing written" % (fleet.safe_text(what), _when(rec.get("at"))))
    else:
        print("%s recorded (%s)" % (fleet.safe_text(what), rec["id"]))
    return 0


def _unknown(code):
    sys.stderr.write("board release: unknown_session: --from %s is not a session on this board (fleet.yaml or "
                     "the snapshot)\n" % fleet.safe_text(code)[:64])
    return 2


def main(argv):
    args = argv[1:]
    if not args or args[0] in ("-h", "--help", "help") or (args[0] == "env" and args[1:2] in (["-h"], ["--help"])):
        print(USAGE)
        return 0 if args else 2
    if args[0] == "probe":          # checks release state now (lib/release_probe.py)
        import release_probe  # noqa: PLC0415 - imports releases itself
        try:
            return release_probe.main(["release_probe.py", "probe"] + args[1:])   # main: the subreaper too
        except (OSError, Bad) as exc:
            sys.stderr.write("board release probe: %s\n" % fleet.safe_text(exc if isinstance(exc, Bad) else type(exc).__name__))
            return 1
    try:
        if args[0] in ("--list", "--history", "--json", "--limit"):
            return _list(args)
        return _report(args)
    except Usage:
        sys.stderr.write(USAGE.split("\n\n", 1)[0] + "\n")
        return 2
    except OSError as exc:
        sys.stderr.write("board release: the release log was not written (%s)\n" % type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
