#!/usr/bin/env bash
# board-hook.sh — Claude Code hook that records per-session state for agent-switchboard.
#
# Reads the hook JSON on stdin and writes $BOARD_HOME/state/<session_id>.json (atomically),
# appends one line to $BOARD_HOME/events.jsonl, and on a permission prompt creates
# $BOARD_HOME/decisions/<id>.json (kind=permission, deduplicated by tool_use_id). An AskUserQuestion
# picker becomes a decision of kind=question (source=pane) built from its questions and options.
# StopFailure / Notification text that looks like a usage limit records $BOARD_HOME/limit.json;
# the next PreToolUse or Stop after that ends the episode.
#
# A Stop / StopFailure with agent_id (inside a subagent or an in-process teammate) leaves the
# session state as a SubagentStop does; only the lead's own turn end sets done / last_stop_at.
#
# Never blocks or changes Claude: prints nothing, always exits 0. Prompt text is never
# recorded; the only tool input captured is a <=200-char summary of the pending tool's input, and
# for AskUserQuestion its questions and options (redacted, clipped, control characters removed).
# recent_done keeps the last 8 completed tool calls (name, that summary clipped to 120, duration,
# ok/failed, time) inside the same state file write: no extra process per event.
# A PostToolUse / PostToolUseFailure line on events.jsonl says how a prompt ended, never with its
# answer text: for a submitted AskUserQuestion the option numbers (or keyed hashes of free text),
# for a failure `denied: true` when it reads as a rejection (lib/reconcile.py).
# Background work (`bg`, at most 40 items, lib/bgwork.py): what the session runs in the background:
# background shells, Monitors, background subagents and teammates, workflows, session crons,
# ScheduleWakeup wakeups. Per item its kind, id, a label (the tool's description, or the start of a
# cron prompt; <=120 chars, a cron's <=60), a detail (the command, a cron or wakeup prompt, a
# subagent's type; <=200 chars) with detail_sha256 of the whole redacted text, schedule and times,
# and status. Taken from the PostToolUse results of Bash run_in_background, Monitor, Agent (async or
# teammate), Workflow, CronCreate and ScheduleWakeup; TaskStop, CronDelete, a wakeup stop and SubagentStop end
# items; a Stop / SubagentStop whose input lists background_tasks / session_crons replaces that set
# (an older Claude Code without them: the paired set is kept, bg_source "pairing"); SessionEnd
# clears it. Every stored string is redacted, control characters removed, clipped.
#
# Env: BOARD_HOME (default ~/.agent-switchboard)
set -u

case "${1:-}" in
  -h|--help)
    awk 'NR > 1 && !/^#/ { exit } NR > 1 && !/shellcheck/ { sub(/^# ?/, ""); print }' "$0"
    exit 0 ;;
esac

# Nothing we do may reach Claude's stdout/stderr.
exec 1>/dev/null 2>/dev/null

command -v jq >/dev/null 2>&1 || exit 0

# Read fd 0 with cat, not $(</dev/stdin): Claude Code hands hooks stdin as a socket, and opening
# /dev/stdin on a socket fails (ENXIO), which silently dropped every event.
input="$(cat)"
[ -n "$input" ] || exit 0

BOARD_HOME="${BOARD_HOME:-$HOME/.agent-switchboard}"
state_dir="$BOARD_HOME/state"
dec_dir="$BOARD_HOME/decisions"
umask 077   # state, decisions and events are private to this user
[ -d "$BOARD_HOME" ] || { mkdir -p "$BOARD_HOME" && chmod 700 "$BOARD_HOME"; } 2>/dev/null || exit 0
mkdir -p "$state_dir" "$dec_dir" 2>/dev/null || exit 0

# session_id from input (no fork); only filename-safe ids are accepted.
re='"session_id"[[:space:]]*:[[:space:]]*"([A-Za-z0-9_-][A-Za-z0-9._-]*)"'
[[ $input =~ $re ]] || exit 0
sid="${BASH_REMATCH[1]}"

# Find the claude process (first ancestor that isn't a shell). Pure bash, no forks.
claude_pid=0
if [ -r "/proc/$$/status" ]; then
  p=$PPID
  for _ in 1 2 3 4 5 6; do
    [ -r "/proc/$p/comm" ] || break
    read -r comm < "/proc/$p/comm"
    case "$comm" in
      sh|bash|dash|zsh|env|timeout|flock) ;;
      *) claude_pid=$p; break ;;
    esac
    ppid=""
    while read -r k v; do [ "$k" = "PPid:" ] && { ppid=$v; break; }; done < "/proc/$p/status"
    [ -n "$ppid" ] && [ "$ppid" != 0 ] || break
    p=$ppid
  done
fi

if [ -n "${EPOCHREALTIME:-}" ]; then
  now_us="${EPOCHREALTIME/./}"
  now_ms=$(( now_us / 1000 ))
else
  now_ms="$(date +%s%3N 2>/dev/null || echo 0)"
fi
dec_id="d-$(( now_ms / 1000 ))-$(printf '%04x%04x' "$RANDOM" "$RANDOM")"

state_file="$state_dir/$sid.json"

self="$(readlink -f "$0")"
LIB="${self%/*}/../lib"
LIMIT_RE='usage[ _]limit|rate[ _]limit|limit reached|hit your (usage )?limit|resets? at|resets [0-9]|weekly limit|5-hour limit|out of (extra )?usage'
event_re='"hook_event_name"[[:space:]]*:[[:space:]]*"([A-Za-z]+)"'
event=""
[[ $input =~ $event_re ]] && event="${BASH_REMATCH[1]}"

# The tool input as one string: the field a human recognizes (command, path, url, ...) or JSON.
FULLIN='def fullin: (.tool_input // null)
  | if . == null then ""
    elif type == "object" then
      (.command // .file_path // .notebook_path // .url // .pattern // .query // .description
         // (.questions[0]?.question) // tojson)
    else . end
  | if type == "string" then . else tojson end;'
full_sha=""
case "$event" in
  PreToolUse|PermissionRequest)
    full_sha="$(printf '%s' "$input" | jq -j "$FULLIN fullin" 2>/dev/null | sha256sum 2>/dev/null)"
    full_sha="${full_sha%% *}" ;;
esac

# Token-like values never reach the state file, the db or Slack. (A quoted heredoc keeps the
# regexes readable; `read -d ''` is a builtin, so this costs no fork.)
IFS= read -r -d '' REDACT <<'JQ' || true
def redact:
  # Authorization headers
  gsub("(?<k>(?i:bearer|basic))\\s+[A-Za-z0-9._~+/=-]{6,}"; "\(.k) [REDACTED]")
  # URL userinfo: scheme://user:password@host
  | gsub("://[^/\\s:@]+:[^/\\s@]+@"; "://[REDACTED]@")
  # vendor tokens
  | gsub("asb_(live|test)_[A-Za-z0-9_-]{8,}"; "[REDACTED]")
  | gsub("xox[abposr]-[A-Za-z0-9-]+"; "[REDACTED]")
  | gsub("(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"; "[REDACTED]")
  | gsub("\\b(sk|pk|rk)_(live|test)_[A-Za-z0-9]{16,}"; "[REDACTED]")
  | gsub("glpat-[A-Za-z0-9_-]{20,}"; "[REDACTED]")
  | gsub("AIza[A-Za-z0-9_-]{35}"; "[REDACTED]")
  | gsub("npm_[A-Za-z0-9]{36}"; "[REDACTED]")
  | gsub("A[KS]IA[0-9A-Z]{16}"; "[REDACTED]")
  # command-line credentials: --password X, --token=X, -p X (not a path/number: mkdir -p, ssh -p 22),
  # curl -u / --user user:password
  | gsub("(?<f>(?<![\\w-])(?i:--(?:password|passwd|pass|token|secret|api[_-]?key))(?:\\s+|=))(?<v>\"[^\"]*\"|'[^']*'|[^\\s\"';|&]+)";
         "\(.f)[REDACTED]")
  | gsub("(?<f>(?<![\\w-])-p\\s+)(?<v>[^\\s\"'/.~0-9;|&-][^\\s\"';|&]*)"; "\(.f)[REDACTED]")
  | gsub("(?<f>(?<![\\w-])(?:-u|--user)(?:\\s+|=))(?<v>[^\\s:\"']+:[^\\s\"']+)"; "\(.f)[REDACTED]")
  # key=value / key: value / "key": "value" (JSON) for credential-like keys
  | gsub("(?<k>(?i:password|passwd|token|secret|api[_-]?key|access[_-]?key|client[_-]?secret))(?<q>[\"']?)(?<s>\\s*[=:]\\s*)(?<v>\"[^\"]*\"|'[^']*'|[^\\s&'\",}]+)";
         "\(.k)\(.q)\(.s)[REDACTED]")
  # long hex (except a 40-char git object id) and mixed-case base64-ish runs
  | gsub("(?<h>\\b[0-9a-fA-F]{32,}\\b)";
         if (.h | length) == 40 and (.h | test("^[0-9a-f]+$")) then .h else "[REDACTED]" end)
  | gsub("(?<b>[A-Za-z0-9+/_-]{40,}={0,2})";
         if (.b | test("[0-9]")) and (.b | test("[a-z]")) and (.b | test("[A-Z]"))
            and ((.b | split("/") | map(length) | max) >= 24) then "[REDACTED]" else .b end);
# AskUserQuestion: questions and options as the picker shows them, redacted and clipped. `clipped`
# is true when anything was cut short (a question, a header, an option label, a count);
# `labels_clipped` only when what an answer is matched by was: an option label, or options or
# questions left out. A question or header cut short still lets the card be pressed: the press
# checks the labels and the start of the question on screen, never the clipped tail.
def qtext($n): (. // "") | tostring | gsub("[\u0000-\u001f\u007f-\u009f]+"; " ") | redact
  | if length > $n then {t: (.[0:$n - 1] + "…"), c: true} else {t: ., c: false} end;
def qinfo:
  (.tool_input.questions // null) as $qs
  | if ($qs | type) != "array" then null
    else [ $qs[0:6][] | select(type == "object")
           | (.question | qtext(300)) as $q | (.header | qtext(40)) as $h
           | [ (.options // [])[0:10][]? | (if type == "object" then . else {label: .} end)
               | {l: (.label | qtext(80) | .t |= gsub("^\\s+|\\s+$"; "")), d: (.description | qtext(160))} ] as $os
           | { question: $q.t, header: $h.t, multiSelect: (.multiSelect == true),
               question_clipped: $q.c, header_clipped: $h.c,
               options: [ $os[] | {label: .l.t, description: .d.t} ],
               lc: (any($os[]; .l.c) or (((.options // []) | length) > 10)) } ] as $out
      | { questions: [ $out[] | del(.lc) ],
          labels_clipped: (any($out[]; .lc) or ($qs | length) > 6),
          clipped: (any($out[]; .lc or .question_clipped or .header_clipped) or ($qs | length) > 6) } end;
JQ

# Did this event fire inside a subagent or an in-process teammate? Claude Code puts agent_id in a
# hook's input only there (that context may share the lead's session_id). agent_type alone is not
# such a sign: a session started with an agent definition sends it on its own events too. A
# teammate that runs as its own claude process has its own session_id, so its events never reach
# the lead's state file in the first place.
# shellcheck disable=SC2016  # a jq program, not shell
INAGENT='def inagent: ((.agent_id // "") | tostring | gsub("[\u0000-\u0020\u007f-\u009f\"\\\\]+"; "")) != "";'

# Background work: the items this event adds or confirms, each with the sha256 of its whole
# redacted detail. One extra jq (and one sha256sum per item not hashed before) only for the events
# that carry background work, never for an ordinary tool call.
IFS= read -r -d '' BGDEFS <<'JQ' || true
def bgs: (. // "") | tostring | gsub("[\u0000-\u001f\u007f-\u009f]+"; " ") | redact | gsub("^\\s+|\\s+$"; "");
def bgid: (. // "") | tostring | gsub("[\u0000-\u0020\u007f-\u009f\"\\\\]+"; "") | .[0:80];
def bgnum: if type == "number" then floor elif type == "string" and test("^[0-9]{1,15}$") then tonumber else null end;
def bgtime: if type == "number" then (if . < 100000000000 then . * 1000 else . end | floor)
            elif type == "string" and test("^[0-9]{10,15}$") then (tonumber | bgtime)
            elif type == "string" then (try (sub("\\.[0-9]+"; "") | fromdateiso8601 * 1000) catch null)
            else null end;
def bgo: if type == "object" then . else {} end;
# label + label_src: where the label came from (description|name|command|prompt). Only a
# description is shown to every viewer; the others are the command or prompt (lib/bgwork.py view_for).
def bglab($pairs): ([ $pairs[] | select((.[0] // "") | tostring | test("\\S")) ] | first // null) as $p
  | if $p == null then {label: null, label_src: null} else {label: $p[0], label_src: $p[1]} end;
# The items an event names, before clipping: kind, id, label, detail and the times it carries.
def bgraw:
  (.hook_event_name // "") as $ev | (.tool_name // "") as $tn
  | (.tool_input | bgo) as $ti | (.tool_response | bgo) as $tr
  | if $ev == "PostToolUse" then
      ( if $tn == "Bash" and ($tr.backgroundTaskId // "") != "" then
          [{kind: "shell", id: ($tr.backgroundTaskId | bgid), detail: $ti.command}
           + bglab([[$ti.description, "description"], [$ti.command, "command"]])]
        elif $tn == "Monitor" and ($tr.taskId // "") != "" then
          [{kind: "monitor", id: ($tr.taskId | bgid),
            detail: ($ti.command // $ti.ws), timeout_ms: (($tr.timeoutMs // $ti.timeout_ms) | bgnum),
            persistent: (($tr.persistent // $ti.persistent) == true)}
           + bglab([[$ti.description, "description"], [$ti.command, "command"], [$ti.ws, "command"]])]
        elif $tn == "Agent" and ($tr.status == "async_launched" or $tr.status == "teammate_spawned") then
          [{kind: (if $tr.status == "teammate_spawned" then "teammate" else "agent" end),
            id: (($tr.agentId // $tr.agent_id // $ti.name // "") | bgid), detail: ($ti.subagent_type // "")}
           + bglab([[$ti.description, "description"], [$tr.description, "description"], [$ti.name, "name"]])]
          | map(select(.id != ""))
        elif $tn == "Workflow" and $tr.status == "async_launched" and (($tr.error // "") | tostring) == "" then
          # taskId is the id the Stop's background_tasks lists it by (runId, wf_..., is the run's own);
          # a launch with an error (the script did not compile) never ran. Never the script or args.
          [{kind: "workflow", id: (($tr.taskId // $tr.task_id // "") | bgid), detail: ($tr.workflowName // $ti.name // "")}
           + bglab([[$tr.summary, "description"], [$tr.description, "description"], [$ti.description, "description"],
                    [$tr.workflowName, "name"], [$ti.name, "name"]])]
          | map(select(.id != ""))
        elif $tn == "CronCreate" and ($tr.id // "") != "" then
          (($tr.durable // $ti.durable) == true) as $dur
          | [{kind: (if $dur then "durable_cron" else "cron" end), id: ($tr.id | bgid), label: $ti.prompt,
              label_src: "prompt", detail: $ti.prompt, schedule: ($ti.cron // $tr.humanSchedule), recurring: (($tr.recurring // $ti.recurring) != false),
              durable: $dur, next_at: ($tr.nextFireAt | bgtime), max_age_ms: ($tr.maxAgeMs | bgnum)}]
        elif $tn == "ScheduleWakeup" and $ti.stop != true and $tr.stopped != true then
          # one wakeup per session: each tick moves next_at, the id (and started_at) stay
          ($tr.scheduledFor | bgtime) as $at
          | [{kind: "wakeup", id: "wakeup", detail: $ti.prompt, next_at: $at, recurring: true}
             + bglab([[$ti.reason, "description"], [$ti.prompt, "prompt"]])]
        else [] end )
    elif $ev == "Stop" or $ev == "SubagentStop" then
      ( if (.background_tasks | type) == "array" then
          # only what still runs: a finished task (any other status) is left out, so bgreplace ends it
          [ .background_tasks[0:60][] | select(type == "object") | (.type // "") as $ty
            | select($ty == "shell" or $ty == "monitor" or $ty == "subagent" or $ty == "workflow")
            | select((.status // "running") == "running")
            | (.id | bgid) as $id | select($id != "")
            | {kind: (if $ty == "subagent" then (if ($id | contains("@")) then "teammate" else "agent" end) else $ty end),
               id: $id,
               detail: (if $ty == "subagent" then (.agent_type // "") elif $ty == "workflow" then (.name // "")
                        else (.command // "") end)}
              + bglab([[.description, "description"], [.name, "name"], [.command, "command"]]) ]
        else [] end )
      + ( if (.session_crons | type) == "array" then
            [ .session_crons[0:60][] | select(type == "object") | (.id | bgid) as $id | select($id != "")
              | {kind: "cron", id: $id, label: .prompt, label_src: "prompt", detail: .prompt, schedule: .schedule,
                 recurring: (.recurring != false)} ]
          else [] end )
    else [] end;
# One stored item: redacted, clipped, with the sha256 of the whole detail when this event hashed it.
def bgitem($sha):
  (.label | bgs) as $l | (.detail | bgs) as $d
  | { kind, id, label: $l[0:(if .kind == "cron" or .kind == "durable_cron" then 60 else 120 end)],
      label_src: (if $l == "" then null else (.label_src // null) end),
      detail: $d[0:200], detail_len: ($d | length), detail_sha256: ($sha[.id] // null),
      schedule: (if .schedule == null then null else (.schedule | bgs | .[0:60]) end),
      recurring, durable, next_at, timeout_ms, persistent, max_age_ms }
  | with_entries(select(.value != null));
def bglive: if (.kind | test("cron|wakeup")) then "scheduled" else "running" end;
def bgend($now): if .status == "ended" then . else . + {status: "ended", ended_at: $now} end;
def bgfresh($now; $src): . + {started_at: $now, last_seen: $now, source: $src, status: bglive};
def bgmerge($x; $n; $now; $src):
  ($x + ($n | with_entries(select(.value != null and .value != "")))
   + {kind: (if $x.kind == "durable_cron" then "durable_cron" else $n.kind end),
      started_at: ($x.started_at // $now), last_seen: $now,
      source: (if $src == "stop" or $x.source == "stop" then "stop" else "tool" end)})
  | . + {status: bglive} | del(.ended_at, .unlisted_since);
def bgupsert($new; $now):
  reduce $new[] as $n (.;
    if any(.[]; .id == $n.id) then map(if .id == $n.id then bgmerge(.; $n; $now; "tool") else . end)
    else . + [$n | bgfresh($now; "tool")] end);
def bgendid($a; $now): if $a == "" then . else map(if .id == $a then bgend($now) else . end) end;
# The lead's Stop list is the truth for the kinds it covers: listed items are confirmed; an item it
# no longer lists ended. An item only a tool result saw is first marked unlisted_since (shown as
# unconfirmed, never grouped) and ended by the next such Stop that still leaves it out (or by the
# collector after 15 minutes).
def bgreplace($listed; $kinds; $now):
  . as $old
  | ($listed | map({(.id): .}) | add // {}) as $L
  | [ $old[] | . as $x
      | if $L[$x.id] != null then bgmerge($x; $L[$x.id]; $now; "stop")
        elif ($kinds | index($x.kind)) == null or $x.status == "ended" then $x
        elif $x.source == "tool" and $x.unlisted_since == null then $x + {unlisted_since: $now}
        else $x | bgend($now) end ]
  + [ $listed[] | select(. as $n | any($old[]; .id == $n.id) | not) | bgfresh($now; "stop") ];
def bgprune($now):
  [ .[] | select(.status != "ended" or ((.ended_at // 0) > $now - 600000)) ]
  | (map(select(.status != "ended")) | sort_by(-(.started_at // 0)))
    + (map(select(.status == "ended")) | sort_by(-(.ended_at // 0)))
  | .[0:40];
# {bg, bg_source, bg_stop_at} to merge into the state, or {} when this event changes nothing.
def bgupdate($o; $now; $shas):
  . as $in
  | (($o.bg // []) | if type == "array" then map(select(type == "object" and (.id | type) == "string")) else [] end) as $old
  | ($in.hook_event_name // "") as $ev | ($in.tool_name // "") as $tn
  | ($in.tool_input | bgo) as $ti | ($in.tool_response | bgo) as $tr
  | ([ $shas | split("\n")[] | split("\t") | select(length == 2) | {(.[0]): .[1]} ] | add // {}) as $sha
  | ([ $in | bgraw[] | bgitem($sha) ]) as $raw
  | if $ev == "SessionEnd" then {bg: []}
    elif $ev == "PostToolUse" then
      ( if $tn == "TaskStop" then
          (($tr.task_id // $ti.task_id // $ti.shell_id // "") | tostring) as $t
          | if $t == "" then {} else
              {bg: ([ $old[] | if .id == $t or (.id | startswith($t + "@")) or (.kind == "teammate" and .label == $t)
                               then bgend($now) else . end ] | bgprune($now))} end
        elif $tn == "CronDelete" then
          (($ti.id // $tr.id // "") | tostring) as $t
          | if $t == "" then {} else {bg: ([ $old[] | if .id == $t then bgend($now) else . end ] | bgprune($now))} end
        elif $tn == "ScheduleWakeup" then
          # the stable "wakeup" item moves on; a stop (no item) ends it; an older per-tick id ends too
          {bg: ([ $old[] | if .kind == "wakeup" and (.id != "wakeup" or ($raw | length) == 0) then bgend($now) else . end ]
                | bgupsert($raw; $now) | bgprune($now))}
        elif ($raw | length) > 0 then {bg: ($old | bgupsert($raw; $now) | bgprune($now))}
        else {} end )
    elif $ev == "Stop" or $ev == "SubagentStop" then
      ((($in.background_tasks | type) == "array")) as $hb
      | ((($in.session_crons | type) == "array")) as $hc
      | (($in.agent_id // "") | bgid) as $aid
      # only the lead's own Stop (no agent_id) replaces; a subagent's or an in-process teammate's
      # Stop (which may carry the lead's session_id) only confirms what it lists
      | ($ev == "Stop" and ($in | inagent | not)) as $lead
      | ( $old
          | if $lead then
              (if $hb then bgreplace([ $raw[] | select(.kind | test("cron|wakeup") | not) ];
                                     ["shell", "monitor", "agent", "teammate", "workflow"]; $now) else . end)
              | (if $hc then bgreplace([ $raw[] | select(.kind == "cron") ]; ["cron"]; $now) else . end)
            else bgupsert([ $raw[] | select(.id != $aid) ]; $now) end
          # a subagent is still listed as running at its own SubagentStop; a Stop with agent_id is an
          # in-process teammate going idle, not ending
          | (if $ev == "SubagentStop" then bgendid($aid; $now) else . end)
          | bgprune($now) ) as $bg
      | {bg: $bg}
        + (if $lead and $hb then {bg_source: "stop", bg_stop_at: $now} elif $lead then {bg_source: "pairing"} else {} end)
    else {} end;
JQ
tool_re='"tool_name"[[:space:]]*:[[:space:]]*"([A-Za-z]+)"'
bg_tool=""
[[ $input =~ $tool_re ]] && bg_tool="${BASH_REMATCH[1]}"
bg_shas=""
bg_hash() {
  # Reads the state file without the lock update() takes: a stale read only costs a re-hash (the
  # hash is skipped when the stored detail already has one), never a wrong state.
  local old="/dev/null" k txt h
  [ -s "$state_file" ] && old="$state_file"
  while IFS=$'\t' read -r k txt; do
    [ -n "$k" ] || continue
    h="$(printf '%s' "$txt" | sha256sum 2>/dev/null)"
    bg_shas+="$k"$'\t'"${h%% *}"$'\n'
  done < <(printf '%s' "$input" | jq -r --slurpfile old "$old" "$REDACT$INAGENT$BGDEFS"'
    (($old[0].bg // []) | if type == "array" then . else [] end) as $prev
    | bgraw[] | (.detail | bgs) as $d | select($d != "")
    | select(.id as $i | any($prev[]; .id == $i and (.detail_sha256 // "") != "" and .detail == $d[0:200]) | not)
    | .id + "\t" + $d' 2>/dev/null)
}
bg_re='"(background_tasks|session_crons)"[[:space:]]*:[[:space:]]*\[[[:space:]]*\{'
# Only the events that can change background work compile its jq; every other event gets a stub.
# shellcheck disable=SC2016  # a jq program, not shell
BGPROG='def bgupdate($o; $now; $shas): {};'
case "$event" in
  PostToolUse)
    case "$bg_tool" in
      Bash) [[ $input == *'"backgroundTaskId"'* ]] && BGPROG="$BGDEFS" ;;
      Monitor|Agent|Workflow|CronCreate|CronDelete|ScheduleWakeup|TaskStop) BGPROG="$BGDEFS" ;;
    esac ;;
  Stop|SubagentStop|SessionEnd) BGPROG="$BGDEFS" ;;
esac
case "$event" in
  PostToolUse)
    case "$bg_tool" in
      Bash) [[ $input == *'"backgroundTaskId"'* ]] && bg_hash ;;
      Monitor|CronCreate|ScheduleWakeup) bg_hash ;;
    esac ;;
  Stop|SubagentStop) [[ $input =~ $bg_re ]] && bg_hash ;;
esac

# A submitted AskUserQuestion picker: how it was answered, without the answer text (lib/reconcile.py
# hook-outcome: per question the option number its label matched, or an HMAC of free text under
# this install's key; none for text that looks like a secret, an email or a phone number). Only for
# that one event, so python never runs on the hot path.
outcome="null"
case "$event" in
  PostToolUse)
    if [[ $input == *'"AskUserQuestion"'* ]]; then
      outcome="$(printf '%s' "$input" | BOARD_HOME="$BOARD_HOME" python3 "$LIB/reconcile.py" hook-outcome 2>/dev/null)"
      case "$outcome" in '{'*'}') ;; *) outcome="null" ;; esac
    fi ;;
esac

update() {
  local old="/dev/null" out st ev dec lim tmp
  [ -s "$state_file" ] && old="$state_file"
  out="$(printf '%s' "$input" | jq -c \
    --slurpfile old "$old" \
    --argjson outcome "$outcome" \
    --argjson now "$now_ms" \
    --argjson pid "$claude_pid" \
    --arg pane "${TMUX_PANE:-}" \
    --arg dec_id "$dec_id" \
    --arg sid "$sid" \
    --arg limre "$LIMIT_RE" \
    --arg bgshas "$bg_shas" \
    --arg sha "$full_sha" "$FULLIN$REDACT$INAGENT$BGPROG"'
    def clean: with_entries(select(.value != null and .value != ""));
    def info($full; $sha):
      ($full | redact) as $r
      | { summary: $r[0:200], summary_truncated: (($r | length) > 200),
          summary_len: ($full | length), summary_sha256: (if $sha == "" then null else $sha end) };

    select((.session_id // "") == $sid)
    | . as $in
    | ($old[0] // {}) as $o
    | ($in | bgupdate($o; $now; $bgshas)) as $bgu
    # A Stop / StopFailure inside a subagent or an in-process teammate is not the lead ending its
    # turn: for the lead state it counts as a SubagentStop. (The event line keeps the real name.)
    | ($in.hook_event_name // "") as $ev0
    | (if ($ev0 == "Stop" or $ev0 == "StopFailure") and ($in | inagent) then "SubagentStop" else $ev0 end) as $ev
    | ($in.notification_type // "") as $nt
    | ($in.tool_use_id // "") as $tu
    | ($in.tool_name // "") as $tn
    | (info($in | fullin; $sha)
       + (if $tn == "AskUserQuestion" then ($in | qinfo) as $qi
            | if $qi == null then {} else {questions: $qi.questions, questions_clipped: $qi.clipped,
                                            labels_clipped: $qi.labels_clipped} end
          else {} end)) as $si
    | ($o.recent_pre // []) as $recent
    | ($o.pending // null) as $pend
    # Display only: the recipient of a SendMessage (cleaned like a background id, at most 64), which
    # a card shows as "→ <to>" in place of the message. Never part of a summary, its hash or pending.
    | ( if $tn == "SendMessage" then
          ($in.tool_input.to? // "") | if type == "string" then . else "" end
          | gsub("[\u0000-\u0020\u007f-\u009f\"\\\\]+"; "") | .[0:64]
        else "" end ) as $to
    # Which PreToolUse does a permission prompt belong to? Never guess: when several in-flight
    # tool uses could match, the prompt is "ambiguous" and gets no pressable decision.
    | ( if $tu != "" then {tool_use_id: $tu, tool_name: $tn} + $si
        elif $ev == "PermissionRequest" then
          [ $recent[] | select(.tool_name == $tn and $sha != "" and .summary_sha256 == $sha) ] as $exact
          | [ $recent[] | select(.tool_name == $tn) ] as $named
          | if ($exact | length) == 1 then $exact[0]
            elif ($named | length) > 0 then {tool_use_id: null, tool_name: $tn, ambiguous: true} + $si
            else {tool_use_id: null, tool_name: $tn} + $si end
        elif ($recent | length) == 1 then $recent[0]
        elif ($recent | length) > 1 then {tool_use_id: null, tool_name: null, summary: "", ambiguous: true}
        else null end ) as $match
    # An AskUserQuestion picker is on screen from its PreToolUse on: it is a prompt event too.
    | ( $ev == "PermissionRequest" or ($ev == "Notification" and $nt == "permission_prompt")
        or ($ev == "PreToolUse" and $tn == "AskUserQuestion" and $tu != "") ) as $prompt_ev
    | ( if $prompt_ev then
          ( if $pend != null and ($ev == "Notification" or $match == null
                                   or ($pend.tool_use_id // "") == ($match.tool_use_id // "")) then $pend
            else ($match // null) end ) as $p
          | { state: "needs-you",
              pending: (if $p == null then null
                        else { tool_use_id: ($p.tool_use_id // null), tool_name: ($p.tool_name // null),
                               summary: ($p.summary // ""),
                               summary_truncated: ($p.summary_truncated // false),
                               summary_len: ($p.summary_len // null),
                               summary_sha256: ($p.summary_sha256 // null),
                               ambiguous: ($p.ambiguous // false),
                               decision_id: ($p.decision_id // null) }
                             + (if $p.questions == null then {}
                                else {questions: $p.questions, questions_clipped: ($p.questions_clipped // false),
                                      labels_clipped: (if ($p | has("labels_clipped")) then $p.labels_clipped
                                                       else ($p.questions_clipped // false) end)} end)
                        end) }
        elif $ev == "UserPromptSubmit" then {state: "working", pending: null}
        elif $ev == "Stop" or $ev == "StopFailure" then {state: "done", pending: null}
        elif $ev == "Notification" and $nt == "idle_prompt" then {state: "done", pending: $pend}
        elif $ev == "PostToolUse" or $ev == "PostToolUseFailure" then
          ( if $pend == null or ($pend.tool_use_id // "") == "" or $tu == "" or $pend.tool_use_id == $tu
            then {state: "working", pending: null}
            else {state: "needs-you", pending: $pend} end )
        elif $ev == "PreToolUse" then
          ( if $pend != null and ($pend.tool_use_id // "") != $tu
            then {state: "needs-you", pending: $pend}
            else {state: "working", pending: $pend} end )
        elif $ev == "SessionStart" then {state: "rest", pending: null}
        elif $ev == "SessionEnd" then {state: "offline", pending: null}
        else {state: ($o.state // "rest"), pending: $pend} end ) as $t
    # A permission decision is created once per tool_use_id.
    | ( if $t.state == "needs-you" and $t.pending != null and ($t.pending.tool_use_id // "") != ""
           and ($t.pending.ambiguous | not) and ($t.pending.decision_id // null) == null
        then $dec_id else null end ) as $new_dec
    | ( if $new_dec != null then $t.pending + {decision_id: $new_dec} else $t.pending end ) as $pending
    | ( if $ev == "PreToolUse" and $tu != "" then
          ($recent + [{tool_use_id: $tu, tool_name: $tn, at: $now} + $si
                      + (if $to != "" then {to: $to} else {} end)]) | .[-8:]
        elif ($ev == "PostToolUse" or $ev == "PostToolUseFailure") and $tu != "" then
          [ $recent[] | select(.tool_use_id != $tu) ]
        elif $ev == "SessionEnd" or $ev == "Stop" or $ev == "StopFailure" then []
        else $recent end ) as $recent2
    # The last 8 completed tool calls ("Recent" on a card): name, the redacted summary clipped to
    # 120, how long it ran (from its PreToolUse), ok or failed, and when it ended.
    | ( if ($ev == "PostToolUse" or $ev == "PostToolUseFailure") and $tu != "" then
          ([ $recent[] | select(.tool_use_id == $tu) ] | .[0]) as $pre
          | (($o.recent_done // []) + [{
              tool: ($tn | if . == "" then ($pre.tool_name // "") else . end | .[0:40]),
              summary: (($pre.summary // $si.summary // "") | .[0:120]),
              ms: (if ($pre.at | type) == "number" and $now >= $pre.at then $now - $pre.at else null end),
              ok: ($ev == "PostToolUse"), at: $now }
              + ((($pre.to // "") | if . != "" then . else $to end) as $dto
                 | if $dto != "" then {to: $dto} else {} end)]) | .[-8:]
        else ($o.recent_done // []) end ) as $done
    | ( { session_id: $in.session_id,
          pid: (if $pid > 0 then $pid else ($o.pid // null) end),
          cwd: ($in.cwd // $o.cwd // null),
          tmux_pane: (if $pane != "" then $pane else ($o.tmux_pane // null) end),
          state: $t.state,
          last_event: (if $ev == "SubagentStop" then ($o.last_event // $ev0) else $ev end),
          notification_type: (if $ev == "Notification" then $nt else ($o.notification_type // null) end),
          pending: $pending,
          recent_pre: $recent2,
          # When the last prompt was submitted and the last turn ended (for the collector
          # "maybe answered in the session" hint for board asks).
          last_prompt_at: (if $ev == "UserPromptSubmit" then $now else ($o.last_prompt_at // null) end),
          last_stop_at: (if $ev == "Stop" or $ev == "StopFailure" then $now else ($o.last_stop_at // null) end),
          recent_done: $done,
          # background work (lib/bgwork.py): kept from the last event that changed it
          bg: (if $bgu | has("bg") then $bgu.bg else ($o.bg // []) end),
          bg_source: ($bgu.bg_source // $o.bg_source // null),
          bg_stop_at: ($bgu.bg_stop_at // $o.bg_stop_at // null),
          updated_at: $now } ),
      # How a tool use ended, for the collector to settle its decision (lib/reconcile.py): the
      # outcome of a picker (option numbers / free-text hashes), and on a failure only whether it reads as the
      # rejection of the prompt by the user (the error text itself is never stored).
      ( { ts: $now, type: "hook", session_id: $in.session_id, event: $ev0,
          notification_type: $nt, tool_name: $tn, tool_use_id: $tu, state: $t.state,
          outcome: (if $ev == "PostToolUse" and $tu != "" and ($outcome | type) == "object" then $outcome else null end),
          denied: (if $ev == "PostToolUseFailure" and $tu != ""
                      and (($in.error // "") | tostring | test("doesn.t want to proceed with this tool use|tool use was rejected|rejected by the user"; "i"))
                   then true else null end) } | clean ),
      ( if $new_dec == null then null
        elif $pending.tool_name == "AskUserQuestion" then
          ($pending.questions // []) as $qs
          # Pressable unless an option label (or an option or question) was cut short; a long
          # question or header alone does not stop it. An older pending without labels_clipped
          # counts any clipping, as before.
          | (if ($pending | has("labels_clipped")) then $pending.labels_clipped
             else ($pending.questions_clipped // false) end) as $labels_clipped
          # A form of 1-4 questions, each with 1-8 options whose labels are whole and unique
          # (case-insensitive: a label answer must be unambiguous). A multi-select question is
          # answered by its labels and pressed box by box. Several questions are answered one
          # option (or one set of boxes) each and pressed question by question (board press), which tells
          # them apart by their text: no start of a question (as stored, whitespace removed, Unicode
          # spaces and the box glyph "│" too, as board press removes them) may begin
          # another, or a screen still on one question could pass for the next.
          | [ $qs[] | .question // "" | tostring | split("…")[0] | split("[REDACTED")[0] | gsub("[\\s\u0085\u00a0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u3000\ufeff\u2502]"; "") ] as $qkeys
          | (($qs | length) >= 1 and ($qs | length) <= 4 and ($labels_clipped | not)
             and all($qs[]; (.options | length) >= 1 and (.options | length) <= 8
                     and ([ .options[].label | ascii_downcase ] | unique | length) == (.options | length))
             and all(range(0; $qkeys | length) as $a | range(0; $qkeys | length) as $b | select($a != $b) | [$a, $b];
                     . as $p | $qkeys[$p[1]] | startswith($qkeys[$p[0]]) | not)
            ) as $pressable
          | { id: $new_dec, kind: "question", source: "pane", from: null,
              question: (if ($qs | length) > 0 then $qs[0].question else ($pending.summary // "") end),
              options: (if ($qs | length) == 1 then [ $qs[0].options[].label ] else [] end),
              questions: $qs, questions_clipped: ($pending.questions_clipped // false),
              labels_clipped: $labels_clipped,
              pressable: $pressable, context: null,
              tool_use_id: $pending.tool_use_id, tool_name: $pending.tool_name,
              summary: $pending.summary, summary_truncated: $pending.summary_truncated,
              summary_len: $pending.summary_len, summary_sha256: $pending.summary_sha256,
              session_id: $in.session_id,
              tmux_pane: (if $pane != "" then $pane else ($o.tmux_pane // null) end),
              status: "pending", answer: null, answered_by: null, answered_at: null,
              relayed_at: null, created_at: $now }
        else { id: $new_dec, kind: "permission", from: null,
               question: ("Allow " + ($pending.tool_name // "tool") + "?"),
               options: ["allow", "deny"], context: null,
               tool_use_id: $pending.tool_use_id, tool_name: $pending.tool_name,
               summary: $pending.summary, summary_truncated: $pending.summary_truncated,
               summary_len: $pending.summary_len, summary_sha256: $pending.summary_sha256,
               session_id: $in.session_id,
               tmux_pane: (if $pane != "" then $pane else ($o.tmux_pane // null) end),
               status: "pending", answer: null, answered_by: null, answered_at: null,
               relayed_at: null, created_at: $now } end ),
      # Usage-limit text: all of a StopFailure (error details), or a matching notification message.
      ( if $ev0 == "StopFailure" then
          ([ $in | del(.session_id, .transcript_path, .cwd, .hook_event_name, .permission_mode)
             | .. | strings ] | join(" | ") | .[0:600])
        elif $ev == "Notification" and (($in.message // "") | test($limre; "i")) then $in.message
        else null end )
  ' 2>/dev/null)" || return 0

  { IFS= read -r st; IFS= read -r ev; IFS= read -r dec; IFS= read -r lim; } <<<"$out"
  [ -n "${st:-}" ] || return 0
  # An AskUserQuestion picker carries free text (questions, headers, option labels and descriptions)
  # into the state file and a pane-question decision: run those through the board's secret guard
  # (lib/guard.py: literal .env values, JWTs, ... beyond the jq redact) before they are stored, so
  # the stored labels are what the board shows and what an answer is checked against. Only for
  # pickers (one python start while a picker is open), never on the hot path. If the guard fails,
  # the jq-redacted text is kept.
  case "$st$dec" in
    *'"questions":'*)
      guard_json() { local o rc; o="$(printf '%s' "$1" | python3 "$LIB/guard.py" scrub-json 2>/dev/null)"; rc=$?
                     if { [ "$rc" = 0 ] || [ "$rc" = 3 ]; } && [ -n "$o" ]; then printf '%s' "$o"; else printf '%s' "$1"; fi; }
      st="$(guard_json "$st")"
      if [ -n "${dec:-}" ] && [ "$dec" != "null" ]; then dec="$(guard_json "$dec")"; fi ;;
  esac

  # The event line goes first: a state file that no longer shows a prompt always comes with the
  # line that says how it ended (the collector settles the prompt's decision from it).
  [ -n "${ev:-}" ] && printf '%s\n' "$ev" >> "$BOARD_HOME/events.jsonl"
  tmp="$state_file.tmp.$$"
  printf '%s\n' "$st" > "$tmp" && mv -f "$tmp" "$state_file"
  if [ -n "${dec:-}" ] && [ "$dec" != "null" ]; then
    tmp="$dec_dir/.$dec_id.tmp.$$"
    printf '%s\n' "$dec" > "$tmp" && mv -f "$tmp" "$dec_dir/$dec_id.json"
  fi
  if [ -n "${lim:-}" ] && [ "$lim" != "null" ]; then
    python3 "$LIB/limit.py" record --event "$event" --text "$lim"
  fi
}

# End an active usage-limit episode once a model response gets through again.
maybe_clear_limit() {
  local f="$BOARD_HOME/limit.json"
  case "$event" in PreToolUse|Stop) ;; *) return 0 ;; esac
  [ -f "$f" ] || return 0
  grep -q '"cleared_at"' "$f" && return 0
  python3 "$LIB/limit.py" clear --after-ms "$(( now_ms - ${BOARD_LIMIT_GRACE_MS:-5000} ))"
}

# Serialize concurrent hooks of the same session (parallel tool calls); give up after 2 s.
if command -v flock >/dev/null 2>&1; then
  exec 9>>"$state_dir/.$sid.lock" || exit 0
  flock -w 2 9 || exit 0
fi
update
maybe_clear_limit
exit 0
