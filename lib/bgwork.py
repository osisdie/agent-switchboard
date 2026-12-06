#!/usr/bin/env python3
"""bgwork: the background work each Claude Code session runs, on one list, with possible
duplicates across sessions flagged (docs/contract.md, "Background work").

Sources:
  - the hook's `bg` list in each session's state file (hooks/board-hook.sh): background shells,
    Monitors, background subagents and teammates, workflows, session crons and ScheduleWakeup
    wakeups, from the tool results and from the Stop / SubagentStop input (background_tasks,
    session_crons);
  - durable crons: <cwd>/.claude/scheduled_tasks.json under each live or fleet session's cwd
    (deduplicated by id; the owner from createdBySessionId).

Collector (lib/collect.py, inside try/except): collect() returns the snapshot's `bg`:
  {items: [{code, session_id, kind, id, label, label_src, detail, schedule, recurring, durable,
            started_at, next_at, expires_at, last_seen, status, source, unconfirmed?, targets, group,
            ended_at?}],
   groups: [{id, members: [{code, kind, id}], why, why_public, cause, targets, keep_suggested, keep_why}]}
  (why / keep_why: English text; why_public: the same without the target itself ("same URL");
   cause: the same as fields for the page to word: {kind: target|command|prompt, target?,
   target_kind?, pct?, more, same_session, keep: {reason: repo|first, repo?}})
  label_src: where the label came from: description|name|command|prompt. Only approvers see the
  detail, the targets, a group's target, and a label that is not a description (view_for); the
  mirror and the alerts get what every viewer gets.
  kind: shell|monitor|agent|teammate|workflow|cron|wakeup|durable_cron;
  status: running|scheduled|stale|ended; source: stop|tool|file.
  last_seen is rounded down to 10 minutes, so the snapshot does not change on every Stop.
A group keeps its id while its members overlap the group seen before (bg-state.json "groups").
alert() sends one info notification (lib/notify.py) per new duplicate group, never again while the
group lasts (a group absent for less than 30 minutes still lasts); the first run only takes a
baseline. Nothing here ever stops a task.

Liveness: a session whose process is gone: its items end (shown 10 more minutes), durable crons
stay; a Monitor past started + timeout (not persistent) ends; a wakeup or one-shot cron 10 minutes
past next_at ends; a session cron past started + maxAge ends; an item only a tool result saw that the
session's Stop no longer lists (unlisted_since) is "unconfirmed" (never grouped or alerted) and
ends after 15 minutes (the hook ends it at the next such Stop); a durable cron gone from its file
ends when it was first missed; >24 h without being seen is stale.

Duplicates: explainable targets from the redacted label + detail: mr:<repo>!N, pr:<repo>#N,
pipeline:<host>/<id>, url:<host><path>, file:<path> (tail -f), deploy:<ns>/<name> (rollout
status), else cmd:<sha1 of repo + normalized command (the detail; the label only without one)>
for shells and Monitors. Items that share a
target form a group (union-find, the same session too: "same session"); recurring crons/wakeups
whose prompts share >= 60% of their words (Jaccard) too ("similar prompt"). Suggested keeper: the
member session responsible for the target's repo (fleet.yaml cwd, or the repo the live session
works in), else the member that started first.

CLI (bin/board bg):
  bgwork.py ls [CODE] [--dupes] [--json] [--all]
  bgwork.py check "TEXT"                   running items whose targets match TEXT
  bgwork.py suggest GROUP [--keep CODE] --by WHO
                                           a board message to each other member (never stops anything)
                                           exit 1 no such group, 2 usage, 3 --keep not a member,
                                           4 a message refused, 5 --by not a usable sender id,
                                           6 an unexpected failure
Env: BOARD_HOME, BOARD_NOW_MS (tests: a fake clock).
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import fleet  # noqa: E402

KINDS = ("shell", "monitor", "agent", "teammate", "workflow", "cron", "wakeup", "durable_cron")
TASK_KINDS = ("shell", "monitor", "agent", "teammate", "workflow")
STATUSES = ("running", "scheduled", "stale", "ended")
SOURCES = ("stop", "tool", "file")
LABEL_SRCS = ("description", "name", "command", "prompt")
STATE_FILE = "bg-state.json"
MIN = 60 * 1000
ENDED_KEEP_MS = 10 * MIN
ROUND_MS = 10 * MIN
UNLISTED_MS = 15 * MIN
ABSENT_MS = 30 * MIN
STALE_MS = 24 * 60 * MIN
MAX_ITEMS = 300
MAX_GROUPS = 60
LABEL_MAX = 120
DETAIL_MAX = 200
FILE_MAX = 1 << 20
JACCARD_MIN = 0.6
GROUP_RE = re.compile(r"g-[0-9a-f]{10}")
CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,79}")
STOP_HOW = {"cron": "CronDelete {id}", "durable_cron": "CronDelete {id}", "wakeup": "ScheduleWakeup stop: true"}
# label and why were written by a session: defanged and quoted as such, never as the owner's words
SUGGEST_TEXT = ("[board bg] possible duplicate: {keep} also runs \"{label}\" (as {keep} described it; "
                "{why}). If yours is the same, consider stopping yours ({how}); your call.")
# the same without a description: the kind is ours, not the session's words, so it is not quoted
SUGGEST_TEXT_BARE = ("[board bg] possible duplicate: {keep} also runs {what} (no description; "
                     "{why}). If yours is the same, consider stopping yours ({how}); your call.")
# a kind in a sentence ("KEEP also runs a background shell"), as the page names it (BG_KIND)
KIND_WORDS = {"shell": "a background shell", "monitor": "a Monitor", "agent": "a background agent",
              "teammate": "a teammate", "workflow": "a workflow", "cron": "a session cron",
              "wakeup": "a wakeup", "durable_cron": "a durable cron"}


def now_ms():
    v = os.environ.get("BOARD_NOW_MS")
    if v and v.isdigit():
        return int(v)
    return int(time.time() * 1000)


def read_json(path, limit=None):
    try:
        if limit and os.path.getsize(path) > limit:
            return None
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_json_atomic(path, data):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, sort_keys=True)
    os.replace(tmp, path)


def _int(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def _clean(text, limit):
    """Control characters out, redacted like the hook does, single spaces, clipped."""
    import collect  # noqa: PLC0415 - collect imports this module
    if not isinstance(text, str):
        return ""
    text = "".join(" " if (ord(c) < 32 or 0x7f <= ord(c) <= 0x9f) else c for c in text)
    text = " ".join(collect.redact(collect.URL_CREDS_RE.sub(r"\1", text)).split())
    return text[:limit]


def _label(text):
    """A label every viewer sees: no paths (only their last part), clipped (collect.clean_text)."""
    import collect  # noqa: PLC0415
    return collect.clean_text(text, LABEL_MAX) if isinstance(text, str) else ""


def code_of(code):
    """A second instance "API/name" belongs to API's work."""
    return str(code or "").split("/")[0]


# ------------------------------------------------------------------ targets

URL_RE = re.compile(r"""https?://[^\s'"<>|;()`\\]+""", re.I)
REPO_FLAG_RE = re.compile(r"(?:^|\s)(?:-R|--repo)(?:\s+|=)['\"]?((?:[\w.-]+/)*[\w.-]+)")
GLAB_MR_RE = re.compile(r"\bglab\s+mr\s+[a-z-]+\s+!?(\d+)\b")
GH_PR_RE = re.compile(r"\bgh\s+pr\s+[a-z-]+\s+#?(\d+)\b")
MR_WORD_RE = re.compile(r"(?i)\bMR\s*[!#]?\s?(\d+)\b")
PR_WORD_RE = re.compile(r"(?i)\bPR\s*#?\s?(\d+)\b")
BANG_RE = re.compile(r"(?<![\w!&|=$])!(\d+)\b")
API_MR_RE = re.compile(r"merge_requests/(\d+)")
API_PR_RE = re.compile(r"/pulls?/(\d+)")
GH_RUN_RE = re.compile(r"\bgh\s+run\s+(?:watch|view)\s+(\d+)\b")
GLAB_PIPE_RE = re.compile(r"\bglab\s+api\s+\S*?pipelines/(\d+)")
TAIL_RE = re.compile(r"\btail\s+([^|;&]*)")
ROLLOUT_RE = re.compile(r"\bkubectl\b([^|;&]*?)\brollout\s+status\s+(?:(?:deploy|deployment|sts|statefulset|ds|daemonset)[/\s])?([\w.-]+)")
NS_RE = re.compile(r"(?:^|\s)(?:-n|--namespace)(?:\s+|=)([\w.-]+)")
ARGO_RE = re.compile(r"\bargocd\s+app\s+(?:wait|get|sync)\s+([\w.-]+)")
QUOTED_RE = re.compile(r"\"[^\"]*\"|'[^']*'")
NUMS_RE = re.compile(r"\b(sleep|timeout|interval|--interval|-n|--every|-i)(\s*=?\s*)\d+(?:\.\d+)?[smhd]?\b")
WORD_RE = re.compile(r"[a-z0-9][a-z0-9_.-]+")


def _repo_name(v):
    return v.rstrip("/").split("/")[-1].lower() if isinstance(v, str) and v.strip("/") else ""


def url_repo(path):
    """The repo a code-host URL path names: GitLab /grp/sub/repo/-/..., GitHub /owner/repo/..."""
    parts = [p for p in path.split("/") if p]
    if "-" in parts:
        i = parts.index("-")
        return parts[i - 1].lower() if i > 0 else ""
    return parts[1].lower() if len(parts) >= 2 else ""


def normalize_cmd(text):
    t = QUOTED_RE.sub("", text.lower())
    t = NUMS_RE.sub(r"\1", t)
    return re.sub(r"\s+", "", t)


def targets_of(text, repo, kind=None, clipped=False, sha=None, cmd_text=None):
    """Explainable targets of one item's (redacted) label + detail; the command fingerprint from
    cmd_text (the detail alone) when given, so the same command under another description matches."""
    text = text or ""
    repo = _repo_name(repo)
    out = set()
    m = REPO_FLAG_RE.search(text)
    flag_repo = _repo_name(m.group(1)) if m else ""
    r = flag_repo or repo
    for u in URL_RE.findall(text):
        try:
            p = urllib.parse.urlsplit(u.rstrip(".,"))
        except ValueError:
            continue
        host = (p.hostname or "").lower()
        if not host:
            continue
        path = re.sub(r"/+$", "", p.path or "")
        out.add("url:%s%s" % (host, path))
        urepo = url_repo(path)
        mm = re.search(r"/-/merge_requests/(\d+)", path)
        if mm:
            out.add("mr:%s!%s" % (urepo, mm.group(1)))
        mm = re.search(r"/pull/(\d+)", path)
        if mm:
            out.add("pr:%s#%s" % (urepo, mm.group(1)))
        mm = re.search(r"/(?:-/pipelines|actions/runs)/(\d+)", path)
        if mm:
            out.add("pipeline:%s/%s" % (host, mm.group(1)))
    no_urls = URL_RE.sub(" ", text)
    for rx in (GLAB_MR_RE, MR_WORD_RE, BANG_RE, API_MR_RE):
        for n in rx.findall(no_urls):
            out.add("mr:%s!%s" % (r, n))
    for rx in (GH_PR_RE, PR_WORD_RE, API_PR_RE):
        for n in rx.findall(no_urls):
            out.add("pr:%s#%s" % (r, n))
    for n in GH_RUN_RE.findall(no_urls):
        out.add("pipeline:github.com/%s" % n)
    for n in GLAB_PIPE_RE.findall(no_urls):
        out.add("pipeline:gitlab/%s" % n)
    for args in TAIL_RE.findall(no_urls):
        toks = [t.strip("'\"") for t in args.split()]
        flags = [t for t in toks if t.startswith("-")]
        if any(t == "--follow" or (not t.startswith("--") and ("f" in t or "F" in t)) for t in flags):
            files = [t for t in toks if t and not t.startswith("-") and not t.isdigit()]
            if files:
                out.add("file:%s" % files[-1])
    for m in ROLLOUT_RE.finditer(no_urls):
        seg = re.split(r"[|;&]", no_urls[m.start():], maxsplit=1)[0]
        ns = NS_RE.search(seg)
        out.add("deploy:%s/%s" % (ns.group(1) if ns else "default", m.group(2)))
    for name in ARGO_RE.findall(no_urls):
        out.add("deploy:argocd/%s" % name)
    if not out and kind in ("shell", "monitor"):
        norm = normalize_cmd(text if cmd_text is None else cmd_text)
        if norm:
            key = "%s|%s%s" % (repo, norm, ("|" + sha) if clipped and sha else "")
            out.add("cmd:%s" % hashlib.sha1(key.encode("utf-8")).hexdigest()[:12])
    return sorted(out)


def target_repo(t):
    if t.startswith("mr:"):
        return t[3:].rsplit("!", 1)[0]
    if t.startswith("pr:"):
        return t[3:].rsplit("#", 1)[0]
    if t.startswith("url:"):
        rest = t[4:]
        return url_repo(rest[rest.find("/"):]) if "/" in rest else ""
    return ""


def target_text(t):
    """How a target reads in a group's `why` (every viewer sees it): a file by its last part."""
    kind, _, rest = t.partition(":")
    if kind == "mr":
        return "MR " + rest
    if kind == "pr":
        return "PR " + rest
    if kind == "pipeline":
        return "pipeline " + rest
    if kind == "url":
        return "URL " + (rest if len(rest) <= 80 else rest[:79] + "…")
    if kind == "file":
        return "file …/" + rest.rstrip("/").split("/")[-1]
    if kind == "deploy":
        return "rollout " + rest
    if kind == "cmd":
        return "the same command"
    return t


TARGET_WORD = {"mr": "MR", "pr": "PR", "pipeline": "pipeline", "url": "URL", "file": "file", "deploy": "rollout"}


def target_public(t):
    """A target as every viewer may see it: only its kind ("URL"), never which one."""
    return TARGET_WORD.get(t.partition(":")[0], "target")


def words(text):
    return set(w for w in WORD_RE.findall((text or "").lower()) if len(w) >= 2)


def jaccard(a, b):
    if len(a) < 3 or len(b) < 3:
        return 0.0
    return len(a & b) / float(len(a | b))


# ------------------------------------------------------------------ collect

def load_state(home):
    st = read_json(os.path.join(home, STATE_FILE))
    return st if isinstance(st, dict) else {}


def save_state(home, st, old):
    if st != old:
        try:
            write_json_atomic(os.path.join(home, STATE_FILE), st)
        except OSError:
            pass


def _item(raw, code, sid, now, gone_at, bg_source):
    """One hook item as a record, with liveness applied. None when it is not a usable item."""
    if not isinstance(raw, dict):
        return None
    kind, iid = raw.get("kind"), raw.get("id")
    if kind not in KINDS or not isinstance(iid, str) or not ID_RE.fullmatch(iid):
        return None
    started = _int(raw.get("started_at"))
    rec = {"code": code, "session_id": sid, "kind": kind, "id": iid,
           "label": _label(raw.get("label")),
           "label_src": raw.get("label_src") if raw.get("label_src") in LABEL_SRCS else None,
           "detail": _clean(raw.get("detail"), DETAIL_MAX),
           "schedule": _clean(raw.get("schedule"), 60) or None,
           "recurring": raw.get("recurring") is True if kind in ("cron", "durable_cron", "wakeup") else None,
           "durable": kind == "durable_cron", "started_at": started, "next_at": _int(raw.get("next_at")),
           "expires_at": None, "last_seen": _int(raw.get("last_seen")) or started,
           "status": raw.get("status") if raw.get("status") in STATUSES else "running",
           "source": raw.get("source") if raw.get("source") in SOURCES else "tool",
           "ended_at": _int(raw.get("ended_at"))}
    rec["_clipped"] = (_int(raw.get("detail_len")) or 0) > DETAIL_MAX
    rec["_sha"] = raw.get("detail_sha256") if isinstance(raw.get("detail_sha256"), str) else None
    timeout, max_age = _int(raw.get("timeout_ms")), _int(raw.get("max_age_ms"))
    if kind == "monitor" and timeout and started and raw.get("persistent") is not True:
        rec["expires_at"] = started + timeout
    elif kind == "cron" and rec["recurring"] and max_age and started:
        rec["expires_at"] = started + max_age

    def end(at):
        rec["status"], rec["ended_at"] = "ended", rec["ended_at"] or at
    if rec["status"] != "ended":
        unlisted = _int(raw.get("unlisted_since"))
        if gone_at is not None and kind != "durable_cron":
            end(gone_at)
        elif rec["expires_at"] and rec["expires_at"] < now:
            end(rec["expires_at"])
        elif kind in ("wakeup", "cron") and not (kind == "cron" and rec["recurring"]) and rec["next_at"] \
                and rec["next_at"] + ENDED_KEEP_MS < now:
            end(rec["next_at"] + ENDED_KEEP_MS)
        elif rec["source"] == "tool" and unlisted and now - unlisted > UNLISTED_MS:
            end(unlisted + UNLISTED_MS)
        elif rec["last_seen"] and now - rec["last_seen"] > STALE_MS:
            rec["status"] = "stale"
        elif rec["status"] == "stale":
            rec["status"] = "scheduled" if kind in ("cron", "wakeup", "durable_cron") else "running"
        if rec["status"] != "ended" and rec["source"] == "tool" and unlisted:
            rec["unconfirmed"] = True   # the session's Stop no longer lists it: never grouped
    if rec["status"] == "ended" and (rec["ended_at"] or 0) + ENDED_KEEP_MS < now:
        return None
    return rec


def durable_crons(dirs, sid_code, cwd_code, now):
    """Durable crons from <dir>/.claude/scheduled_tasks.json: {id: record}, and the dirs read."""
    out, read = {}, set()
    for d in sorted(dirs):
        path = os.path.join(d, ".claude", "scheduled_tasks.json")
        if not os.path.isdir(d):
            continue
        read.add(d)
        doc = read_json(path, FILE_MAX)
        tasks = doc.get("tasks") if isinstance(doc, dict) else None
        for t in (tasks if isinstance(tasks, list) else [])[:200]:
            if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not ID_RE.fullmatch(t["id"]):
                continue
            if t["id"] in out:
                continue
            created, max_age = _int(t.get("createdAt")), _int(t.get("maxAgeMs"))
            recurring = t.get("recurring") is not False
            owner = sid_code.get(t.get("createdBySessionId")) or cwd_code.get(d) or "?"
            rec = {"code": owner, "session_id": t.get("createdBySessionId") if isinstance(t.get("createdBySessionId"), str) else None,
                   "kind": "durable_cron", "id": t["id"], "label": _label(_clean(t.get("prompt"), 60)), "label_src": "prompt",
                   "detail": _clean(t.get("prompt"), DETAIL_MAX), "schedule": _clean(t.get("cron"), 60) or None,
                   "recurring": recurring, "durable": True, "started_at": created, "next_at": None,
                   "expires_at": (created + max_age) if created and max_age and recurring else None,
                   "last_seen": now, "status": "scheduled", "source": "file", "ended_at": None,
                   "_dir": d, "_clipped": False, "_sha": None}
            if rec["expires_at"] and rec["expires_at"] < now:
                rec["status"], rec["ended_at"] = "ended", rec["expires_at"]
                if rec["ended_at"] + ENDED_KEEP_MS < now:
                    continue
            out[t["id"]] = rec
    return out, read


def repo_owners(cfg, sessions):
    """repo name (lowercase) -> the fleet codes responsible for it: the basename of a fleet
    session's cwd, and the repo its live session works in."""
    out = {}
    codes = set()
    for s in cfg.get("sessions") or []:
        codes.add(s["code"])
        name = _repo_name(s.get("cwd") or "")
        if name:
            out.setdefault(name, set()).add(s["code"])
    for r in sessions or []:
        c = code_of(r.get("code"))
        if c in codes and r.get("repo"):
            out.setdefault(_repo_name(r["repo"]), set()).add(c)
    return out


def group_items(items, owners):
    """Union-find over shared targets (and the Jaccard rule for recurring crons/wakeups)."""
    live = [i for i, it in enumerate(items) if it["status"] in ("running", "scheduled") and not it.get("unconfirmed")]
    parent = {i: i for i in live}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    by_target = {}
    for i in live:
        for t in items[i]["targets"]:
            by_target.setdefault(t, []).append(i)
    for idx in by_target.values():
        for j in idx[1:]:
            union(idx[0], j)
    sim = {}
    rec = [i for i in live if items[i]["kind"] in ("cron", "durable_cron", "wakeup") and items[i]["recurring"]]
    wset = {i: words(items[i]["detail"] or items[i]["label"]) for i in rec}
    for a_n, a in enumerate(rec):
        for b in rec[a_n + 1:]:
            j = jaccard(wset[a], wset[b])
            if j >= JACCARD_MIN:
                union(a, b)
                sim[(a, b)] = j
    comps = {}
    for i in live:
        comps.setdefault(find(i), []).append(i)
    groups = []
    for members in comps.values():
        if len(members) < 2:
            continue
        mset = set(members)
        shared = sorted(t for t, idx in by_target.items() if len(mset.intersection(idx)) >= 2)
        if shared:
            # the most specific shared target names the group: an MR before a URL before a command
            order = ("mr", "pr", "pipeline", "deploy", "file", "url", "cmd")
            key_t = sorted(shared, key=lambda t: (order.index(t.split(":")[0]) if t.split(":")[0] in order else 9, t))[0]
            key = key_t
            if key_t.startswith("cmd:"):
                cause = {"kind": "command"}
                why = why_public = "the same command"
            else:
                cause = {"kind": "target", "target": target_text(key_t), "target_kind": key_t.split(":")[0]}
                why, why_public = "same " + target_text(key_t), "same " + target_public(key_t)
            cause["more"] = len(shared) - 1
            if len(shared) > 1:
                why += " (+%d more)" % (len(shared) - 1)
                why_public += " (+%d more)" % (len(shared) - 1)
        else:
            best = max([v for (a, b), v in sim.items() if a in mset and b in mset] or [0])
            key = "prompt:" + min(hashlib.sha1(" ".join(sorted(wset[i])).encode()).hexdigest() for i in members)
            cause = {"kind": "prompt", "pct": int(best * 100), "more": 0}
            why = why_public = "similar prompt (%d%% shared words)" % int(best * 100)
        codes = {code_of(items[i]["code"]) for i in members}
        cause["same_session"] = len(codes) == 1
        if len(codes) == 1:
            why += " · same session"
            why_public += " · same session"
        gid = "g-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
        # the keeper: the member session responsible for the target's repo, else the first started
        repos = [target_repo(t) for t in shared if target_repo(t)]
        if not repos:
            repos = [target_repo(t) for i in members for t in items[i]["targets"] if target_repo(t)]
        repo = repos[0] if repos else ""
        first = sorted(members, key=lambda i: (items[i]["started_at"] or 0, items[i]["code"], items[i]["id"]))
        resp = [i for i in first if code_of(items[i]["code"]) in owners.get(repo, set())] if repo else []
        if resp and len({code_of(items[i]["code"]) for i in resp}) < len(codes):
            keep = items[resp[0]]["code"]
            keep_why = "%s is responsible for %s" % (code_of(keep), repo)
            cause["keep"] = {"reason": "repo", "repo": repo}
        else:
            keep = items[first[0]]["code"]
            keep_why = "started first"
            cause["keep"] = {"reason": "first"}
        mem = [{"code": items[i]["code"], "kind": items[i]["kind"], "id": items[i]["id"]} for i in first]
        for i in members:
            items[i]["group"] = gid
        groups.append({"id": gid, "members": mem, "why": why, "why_public": why_public, "cause": cause, "targets": shared,
                       "keep_suggested": keep, "keep_why": keep_why})
    groups.sort(key=lambda g: g["id"])
    return groups[:MAX_GROUPS]


def collect(cfg, home, sessions, now=None):
    """The snapshot's `bg` from the sessions' state files and the durable-cron files."""
    now = now if now is not None else now_ms()
    old = load_state(home)
    st = json.loads(json.dumps(old)) if old else {}
    known = st.get("known") if isinstance(st.get("known"), dict) else {}
    live = {s["session_id"]: s for s in sessions or [] if isinstance(s, dict) and s.get("pid") and s.get("session_id")}
    for sid, s in live.items():
        known[sid] = {"code": s["code"], "cwd": s.get("cwd") if isinstance(s.get("cwd"), str) else None,
                      "repo": s.get("repo") if isinstance(s.get("repo"), str) else None}
    items = []
    for sid in sorted(known):
        k = known[sid] if isinstance(known[sid], dict) else {}
        gone_at = None
        if sid not in live:
            gone_at = _int(k.get("gone_at"))
            if gone_at is None:
                gone_at = k["gone_at"] = now
            if gone_at + ENDED_KEEP_MS < now:
                known.pop(sid)
                continue
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", sid):
            continue
        state = read_json(os.path.join(home, "state", "%s.json" % sid))
        state = state if isinstance(state, dict) else {}
        raw = state.get("bg") if isinstance(state.get("bg"), list) else []
        for r in raw[:60]:
            rec = _item(r, str(k.get("code") or "?"), sid, now, gone_at, state.get("bg_source"))
            if rec:
                rec["_repo"] = k.get("repo")
                rec["_cwd"] = k.get("cwd")
                items.append(rec)
    st["known"] = known
    # durable crons: one file per project directory
    sid_code = {sid: str(k.get("code")) for sid, k in known.items() if isinstance(k, dict) and k.get("code")}
    cwd_code = {}
    for s in sessions or []:
        if s.get("pid") and isinstance(s.get("cwd"), str):
            cwd_code.setdefault(s["cwd"], s["code"])
    for s in cfg.get("sessions") or []:
        if isinstance(s.get("cwd"), str):
            cwd_code.setdefault(s["cwd"], s["code"])
    dirs = set(cwd_code) | {k.get("cwd") for k in known.values() if isinstance(k, dict) and isinstance(k.get("cwd"), str)}
    files, read_dirs = durable_crons(dirs, sid_code, cwd_code, now)
    gone = st.get("gone_crons") if isinstance(st.get("gone_crons"), dict) else {}
    still = {}
    merged = []
    for rec in items:
        if rec["kind"] == "durable_cron":
            f = files.pop(rec["id"], None)
            if f:   # the file is the truth for its schedule; the hook knows the session
                f["code"], f["session_id"] = rec["code"], rec["session_id"]
                f["started_at"] = rec["started_at"] or f["started_at"]
                rec = dict(f, _repo=rec.get("_repo"))
            elif rec.get("_cwd") in read_dirs and rec["status"] != "ended":
                # gone from its project's file: ended when it was first missed, so it is pruned
                at = _int(gone.get(rec["id"])) or now
                still[rec["id"]] = at
                if at + ENDED_KEEP_MS < now:
                    continue
                rec["status"], rec["ended_at"] = "ended", at
        merged.append(rec)
    st["gone_crons"] = still
    for f in files.values():
        k = next((v for v in known.values() if isinstance(v, dict) and v.get("code") == f["code"]), {})
        f["_repo"] = k.get("repo") or _repo_name(f["_dir"])
        merged.append(f)
    items = merged
    for it in items:
        it["targets"] = targets_of("%s %s" % (it["label"], it["detail"]), it.get("_repo"), it["kind"],
                                   it.get("_clipped"), it.get("_sha"), cmd_text=it["detail"] or it["label"])
        it["group"] = None
        if it["last_seen"]:
            it["last_seen"] -= it["last_seen"] % ROUND_MS
    items.sort(key=lambda i: (i["status"] == "ended", i["code"], i["started_at"] or 0, i["id"]))
    items = items[:MAX_ITEMS]
    groups = keep_ids(st, group_items(items, repo_owners(cfg, sessions)), items, now)
    for it in items:
        for k in [k for k in it if k.startswith("_")]:
            it.pop(k)
        if it["ended_at"] is None:
            it.pop("ended_at")
        if it["label_src"] is None:
            it.pop("label_src")
    save_state(home, st, old)
    return {"items": items, "groups": groups}


def keep_ids(st, groups, items, now):
    """A group keeps the id it had while its members overlap that group's (bg-state.json "groups",
    kept 30 minutes after a group was last seen), so a member joining or leaving is no new group."""
    prev = st.get("groups") if isinstance(st.get("groups"), dict) else {}
    prev = {g: v for g, v in prev.items() if GROUP_RE.fullmatch(g) and isinstance(v, dict)
            and isinstance(v.get("members"), list) and (_int(v.get("seen")) or 0) + ABSENT_MS >= now}
    own = {g["id"] for g in groups}
    taken, rename = set(), {}
    # a group whose own id is still known claims it first; another may take over an old id only
    # when no group of this run has that id
    for g in sorted(groups, key=lambda g: (g["id"] not in prev, g["id"])):
        mk = {"%s|%s" % (m["code"], m["id"]) for m in g["members"]}
        # an old id carries over only when more than half of the smaller member set overlaps, so a
        # chain {A,B} -> {A,C} -> {C,D} does not keep one id forever
        cands = [(pg != g["id"], -len(mk.intersection(v["members"])), pg) for pg, v in prev.items()
                 if pg not in taken and (pg == g["id"] or (pg not in own and mk.intersection(v["members"])
                                                           and 2 * len(mk.intersection(v["members"]))
                                                           > min(len(mk), len(v["members"]))))]
        gid = min(cands)[2] if cands else g["id"]
        if gid in taken:
            gid = g["id"]
        taken.add(gid)
        if gid != g["id"]:
            rename[g["id"]] = gid
        # seen is rounded like last_seen, so bg-state.json is not rewritten on every run
        prev[gid] = {"members": sorted(mk), "seen": now - now % ROUND_MS}
    for g in groups:
        g["id"] = rename.get(g["id"], g["id"])
    for it in items:
        if it.get("group") in rename:
            it["group"] = rename[it["group"]]
    st["groups"] = prev
    groups.sort(key=lambda g: g["id"])
    return groups


# ------------------------------------------------------------------ alerts

def alert(home, bg, now=None, seed=False, send=None):
    """One info notification per new duplicate group (key bg:dupe:<group>), never again while the
    group lasts; a group that is gone resolves its key. The first run (no record yet) or seed=True
    only records the groups open now. Returns the group ids alerted."""
    if not isinstance(bg, dict):
        return []
    now = now if now is not None else now_ms()
    old = load_state(home)
    st = json.loads(json.dumps(old)) if old else {}
    alerted = st.get("alerted")
    first = not isinstance(alerted, dict)
    alerted = dict(alerted) if isinstance(alerted, dict) else {}
    groups = {g["id"]: g for g in bg.get("groups") or [] if isinstance(g, dict) and GROUP_RE.fullmatch(str(g.get("id")))}
    items = {(i.get("code"), i.get("id")): i for i in bg.get("items") or [] if isinstance(i, dict)}
    import notify  # noqa: PLC0415
    send = send or notify.send
    absent = st.get("absent") if isinstance(st.get("absent"), dict) else {}
    absent = {g: v for g, v in absent.items() if g in alerted}
    for gid in [g for g in alerted if g not in groups]:
        since = absent.setdefault(gid, now)
        if not isinstance(since, int) or now - since < ABSENT_MS:
            continue    # flapping: still the same group for 30 minutes
        alerted.pop(gid)
        absent.pop(gid)
        try:
            notify.resolve("bg:dupe:%s" % gid, now)
        except Exception:  # noqa: BLE001 - an alert never breaks the collector
            pass
    for gid in groups:
        absent.pop(gid, None)
    st["absent"] = absent
    out = []
    for gid, g in sorted(groups.items()):
        if gid in alerted:
            continue
        alerted[gid] = now
        if first or seed:
            continue
        codes = sorted({m["code"] for m in g["members"]})
        # what every viewer may see: alerts reach channels outside the board
        labels = [alert_line(m, items.get((m["code"], m["id"]))) for m in g["members"]][:6]
        body = "%s\nSuggested keeper: %s (%s). Nothing was stopped; see Background work on the board." % (
            "\n".join(labels), g["keep_suggested"], g["keep_why"])
        send("info", "bg:dupe:%s" % gid, "Possible duplicate background work (%s): %s" % (
            ", ".join(codes), g.get("why_public") or "possible duplicate"),
             body=body, escalate=False, repeat=False)
        out.append(gid)
    st["alerted"] = alerted
    save_state(home, st, old)
    return out


# ------------------------------------------------------------------ board views

ITEM_KEYS = ("code", "session_id", "kind", "id", "label", "label_src", "detail", "schedule", "recurring", "durable",
             "started_at", "next_at", "expires_at", "last_seen", "status", "source", "unconfirmed", "targets", "group",
             "ended_at")
PRIVATE = ("detail", "targets")


def public_desc(i):
    """An item's description for every viewer, else "": a label taken from the command, the prompt
    or a name is not one."""
    i = i if isinstance(i, dict) else {}
    return str(i.get("label") or "") if i.get("label_src") == "description" else ""


def public_label(i):
    """An item's label for every viewer: only a description; a label taken from the command, the
    prompt or a name gives way to the kind ("shell")."""
    return public_desc(i) or str((i if isinstance(i, dict) else {}).get("kind") or "item")


def kind_words(kind):
    """A kind in a sentence: "a background shell"; an unknown kind "a background item"."""
    return KIND_WORDS.get(kind, "a background item")


def alert_line(m, item):
    """One member in an alert body, with what every viewer sees: "API shell: watch MR 12", or
    "API shell (no description)" rather than repeating the kind as if it were a label."""
    desc = public_desc(item)
    return "%s %s: %s" % (m["code"], m["kind"], desc) if desc else "%s %s (no description)" % (m["code"], m["kind"])


def board_view(bg):
    """What board-serve keeps of the snapshot's `bg` (the known keys, capped)."""
    if not isinstance(bg, dict):
        return {"items": [], "groups": []}
    items = [{k: i.get(k) for k in ITEM_KEYS if k in i} for i in (bg.get("items") or [])[:MAX_ITEMS]
             if isinstance(i, dict) and i.get("kind") in KINDS]
    groups = [g for g in (bg.get("groups") or [])[:MAX_GROUPS] if isinstance(g, dict) and GROUP_RE.fullmatch(str(g.get("id")))]
    return {"items": items, "groups": groups}


def view_for(bg, approver):
    """Per viewer: the detail (redacted command or prompt), the targets, a label that is not a
    description and a group's target only for approvers; everyone else (the mirror too) sees kind,
    a description label, schedule and status, `private: "hidden"`, and a group's target by its kind
    ("same URL"). New dicts."""
    bg = bg if isinstance(bg, dict) else {"items": [], "groups": []}
    if approver:
        return dict(bg, detail_visible=True)
    items = []
    for i in bg.get("items") or []:
        i = {k: v for k, v in i.items() if k not in PRIVATE}
        if i.get("label_src") != "description":
            i["label"] = ""
        i["private"] = "hidden"
        items.append(i)
    groups = []
    for g in bg.get("groups") or []:
        pub = {k: v for k, v in g.items() if k not in ("targets", "why_public")}
        pub["why"] = g.get("why_public") or "possible duplicate"
        if isinstance(g.get("cause"), dict):
            pub["cause"] = {k: v for k, v in g["cause"].items() if k != "target"}
        groups.append(pub)
    return {"items": items, "groups": groups, "detail_visible": False}


# ------------------------------------------------------------------ CLI

def snapshot_bg(home):
    snap = read_json(os.path.join(home, "snapshot.json"))
    bg = snap.get("bg") if isinstance(snap, dict) else None
    return bg if isinstance(bg, dict) else {"items": [], "groups": []}


def _age(ms, now):
    if not ms:
        return "-"
    d = max(0, now - ms) // 1000
    return "%ds" % d if d < 60 else "%dm" % (d // 60) if d < 3600 else "%dh" % (d // 3600) if d < 86400 else "%dd" % (d // 86400)


def _matches_code(item_code, code):
    return code is None or item_code == code or code_of(item_code) == code


def cmd_ls(home, args):
    code, dupes, as_json, show_all = None, False, False, False
    for a in args:
        if a == "--dupes":
            dupes = True
        elif a == "--json":
            as_json = True
        elif a == "--all":
            show_all = True
        elif a.startswith("-") or code is not None:
            sys.stderr.write("usage: board bg [CODE] [--dupes] [--json] [--all]\n")
            return 2
        else:
            code = a
    bg, now = snapshot_bg(home), now_ms()
    items = [i for i in bg.get("items") or [] if isinstance(i, dict) and _matches_code(i.get("code"), code)
             and (show_all or i.get("status") != "ended")]
    groups = [g for g in bg.get("groups") or [] if code is None or any(_matches_code(m.get("code"), code) for m in g.get("members") or [])]
    if dupes:
        ids = {(m["code"], m["id"]) for g in groups for m in g["members"]}
        items = [i for i in items if (i.get("code"), i.get("id")) in ids]
    if as_json:
        print(json.dumps({"items": items, "groups": groups}, ensure_ascii=False, indent=2))
        return 0
    if dupes:
        if not groups:
            print("no possible duplicates")
        for g in groups:
            print("%s  possible duplicate: %s" % (g["id"], g["why"]))
            print("    suggested keeper: %s (%s)" % (g["keep_suggested"], g["keep_why"]))
            for m in g["members"]:
                it = next((i for i in items if i.get("code") == m["code"] and i.get("id") == m["id"]), {})
                print("    %-10s %-12s %-12s %s" % (m["code"], m["kind"], m["id"], it.get("label") or ""))
        return 0
    if not items:
        print("no background work" + (" for %s" % code if code else ""))
        return 0
    print("%-10s %-12s %-10s %-6s %-12s %s" % ("CODE", "KIND", "STATUS", "AGE", "ID", "LABEL"))
    for i in items:
        mark = "  [possible duplicate %s]" % i["group"] if i.get("group") else ""
        sched = (" (%s)" % i["schedule"]) if i.get("schedule") else ""
        print("%-10s %-12s %-10s %-6s %-12s %s%s%s" % (i.get("code"), i.get("kind"), i.get("status"),
                                                       _age(i.get("started_at"), now), i.get("id"),
                                                       i.get("label") or "", sched, mark))
    return 0


def cmd_check(home, args):
    if len(args) != 1 or not args[0].strip():
        sys.stderr.write("usage: board bg check \"TEXT\"   (what you are about to poll, watch or loop on)\n")
        return 2
    import collect  # noqa: PLC0415
    text = _clean(args[0], 2000)
    repo = collect.git_where(os.getcwd())[0]
    tg = set(targets_of(text, repo))
    tg.update(targets_of(text, repo, kind="shell"))   # the command fingerprint too
    tw = words(text)
    hits = []
    for i in snapshot_bg(home).get("items") or []:
        if not isinstance(i, dict) or i.get("status") not in ("running", "scheduled", "stale"):
            continue
        same = sorted(tg.intersection(i.get("targets") or []))
        why = ", ".join(target_text(t) for t in same)
        if not same and i.get("kind") in ("cron", "durable_cron", "wakeup"):
            j = jaccard(tw, words(i.get("detail") or i.get("label")))
            if j >= JACCARD_MIN:
                why = "similar prompt (%d%% shared words)" % int(j * 100)
        if why:
            hits.append((i, why))
    if not hits:
        print("no running background work matches; go ahead")
        return 0
    print("already running (ask its session instead of starting your own):")
    for i, why in hits:
        print("  %-10s %-12s %-12s %s  [%s]" % (i.get("code"), i.get("kind"), i.get("id"), i.get("label") or "", why))
    return 0


class NoSuchGroup(Exception):
    """Not LookupError: a KeyError from a bad record must not read as "no such group"."""


class BadKeep(Exception):
    pass


def suggest(home, gid, keep, by, bg=None):
    """Board messages to the other members of group `gid`: KEEP runs the same, consider stopping
    yours. Returns {keep, sent: [{to, id, status}], skipped: [code], error?}. Never stops anything.
    A board message is seen by every board viewer and the mirror, so it carries only what every viewer
    sees (public_desc, why_public; the recipient runs `board bg` for the details), still defanged
    (messages.defang) and quoted, so it never reads as a board relay line. Every message is built and checked before the first is sent;
    a refusal while sending (messages.MessageError) stops there and is returned as `error`."""
    import messages  # noqa: PLC0415
    bg = bg if bg is not None else snapshot_bg(home)
    g = next((x for x in bg.get("groups") or [] if isinstance(x, dict) and x.get("id") == gid), None)
    if g is None:
        raise NoSuchGroup("no such group: %s" % gid)
    codes = [m["code"] for m in g["members"]]
    keep = keep or g.get("keep_suggested")
    if keep not in codes:
        raise BadKeep("--keep must be one of: %s" % ", ".join(sorted(set(codes))))
    items = {(i.get("code"), i.get("id")): i for i in bg.get("items") or [] if isinstance(i, dict)}
    kept_m = next(m for m in g["members"] if m["code"] == keep)
    kept = items.get((kept_m["code"], kept_m["id"])) or {}
    desc = messages.defang(public_desc(kept))
    why = messages.defang(g.get("why_public") or "possible duplicate")
    others = sorted({c for c in codes if c != keep})
    if not others:   # the same session runs it twice
        others = [keep]
    out = {"keep": keep, "sent": [], "skipped": []}
    todo = []
    for to in others:
        mine = [m for m in g["members"] if m["code"] == to and not (to == keep and m["id"] == kept_m["id"])]
        how = " / ".join(STOP_HOW.get(m["kind"], "TaskStop {id}").format(id=m["id"]) for m in mine) or "TaskStop <id>"
        if not CODE_RE.fullmatch(to) or fleet.is_reserved(to):
            out["skipped"].append(to)
            continue
        if desc:
            body = SUGGEST_TEXT.format(keep=keep, label=desc, why=why, how=how)
        else:   # no description: name the kind in plain words, not as a quoted label KEEP never wrote
            body = SUGGEST_TEXT_BARE.format(keep=keep, what=kind_words(kept.get("kind") or kept_m.get("kind")), why=why, how=how)
        body = body[:messages.MAX_MESSAGE]
        todo.append((to, body))
    for to, body in todo:
        try:
            rec = messages.create(home, to, body, by)
        except messages.MessageError as exc:
            out["error"] = "%s: %s" % (exc.code, exc.detail)
            break
        out["sent"].append({"to": to, "id": rec["id"], "status": rec["status"]})
    try:
        with open(os.path.join(home, "events.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": now_ms(), "type": "bg-suggest", "group": gid, "keep": keep, "by": by,
                                 "to": [s["to"] for s in out["sent"]]}) + "\n")
    except OSError:
        pass
    return out


def cmd_suggest(home, args):
    import messages  # noqa: PLC0415
    gid, keep, by, rest = None, None, None, list(args)
    while rest:
        a = rest.pop(0)
        if a in ("--keep", "--by") and rest:
            v = rest.pop(0)
            if a == "--keep":
                keep = v
            else:
                by = v
        elif gid is None and not a.startswith("-"):
            gid = a
        else:
            gid = None
            break
    if not gid or not GROUP_RE.fullmatch(gid) or not by \
            or (keep is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,128}", keep)):
        sys.stderr.write("usage: board bg suggest GROUP [--keep CODE] --by WHO\n")
        return 2
    if not messages.BY_RE.fullmatch(by):
        sys.stderr.write("board bg: --by is not a usable sender id\n")
        return 5
    try:
        out = suggest(home, gid, keep, by)
    except NoSuchGroup as exc:
        sys.stderr.write("board bg: %s\n" % exc)
        return 1
    except BadKeep as exc:
        sys.stderr.write("board bg: %s\n" % exc)
        return 3
    for s in out["sent"]:
        print("sent %s to %s (%s)" % (s["id"], s["to"], s["status"]))
    for c in out["skipped"]:
        print("skipped %s (not a session code a message can go to)" % c)
    if out.get("error"):
        sys.stderr.write("board bg: message refused (%s); nothing more was sent\n" % out["error"])
        return 4
    if not out["sent"] and not out["skipped"]:
        print("nobody else to tell")
    return 0


USAGE = """usage: board bg [CODE] [--dupes] [--json] [--all]   background work per session (snapshot.json)
       board bg check "TEXT"                       before a poll/watch/loop: who already runs it
       board bg suggest GROUP [--keep CODE] --by WHO
                                                   tell the other members of a possible duplicate
                                                   (a board message each; never stops anything)"""


def main(argv):
    try:
        return _main(argv)
    except Exception as exc:  # noqa: BLE001 - its own exit code, never read as "no such group"
        sys.stderr.write("board bg: failed: %s\n" % type(exc).__name__)
        return 6


def _main(argv):
    args = argv[1:]
    home = fleet.ensure_home()
    if args and args[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    if args and args[0] == "check":
        return cmd_check(home, args[1:])
    if args and args[0] == "suggest":
        return cmd_suggest(home, args[1:])
    if args and args[0] == "ls":
        args = args[1:]
    return cmd_ls(home, args)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
