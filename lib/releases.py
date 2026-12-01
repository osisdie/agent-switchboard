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
environment the page shows the production gate beside.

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
import json
import os
import re
import secrets
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import done_tickets  # noqa: E402
import fleet  # noqa: E402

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
RESERVED = ("env",)                 # `board release env ...`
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
    return {"environments": envs, "repos": names(r.get("repos"), REPO_RE, MAX_REPOS), "production": prod}


def check_repo(repo, conf):
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo) or repo in RESERVED:
        raise Bad("a repo is lowercase letters, digits and _ . - (at most 64, starting with a letter; not 'env')")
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
    to any of them makes the page fetch again), how many repos are shown and how many of their
    repo+environment pairs have something pending."""
    conf = config(cfg)
    rows = cached(home)
    newest = _newest(rows)
    shown = set(conf["repos"]) or {k[1] for k in newest}
    pending = sum(1 for k, r in newest.items()
                  if k[0] == "env" and k[1] in shown and k[2] in conf["environments"] and r.get("note"))
    return {"latest_at": _int(rows[-1].get("at")) if rows else None, "total": len(rows),
            "repos": len(shown), "environments": conf["environments"], "production": conf["production"],
            "allowlist_sig": allowlist_sig(conf["repos"]), "pending": pending}


def allowlist_sig(repos):
    """sha256 of the comma-joined allowlist, first 12 hex characters; None without one."""
    return hashlib.sha256(",".join(repos).encode("utf-8")).hexdigest()[:12] if repos else None


# ------------------------------------------------------------------ CLI
USAGE = """usage: board release REPO TAG --from CODE [--commit SHA] [--note TEXT] [--url URL] [--migrations N]
       board release env REPO ENV TAG --from CODE [--note TEXT]
       board release --list [--history [--limit N]] [--json]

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
