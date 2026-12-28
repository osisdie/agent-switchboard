#!/usr/bin/env bash
# shellcheck disable=SC2015  # ok/bad always return 0
# tests/test_notify.sh — offline tests for board-notify / lib/notify.py and the statusline tap.
# No real Slack, LINE, AWS, SMTP server or Windows needed: curl, powershell.exe and aws are
# shimmed on PATH, SMTP goes to tests/fake_smtp.py, the clock is faked with BOARD_NOW_MS.
#
# Usage: tests/test_notify.sh [-v]
set -u

REPO="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
VERBOSE=0; [ "${1:-}" = "-v" ] && VERBOSE=1

T="$(mktemp -d "${TMPDIR:-/tmp}/switchboard-notify-test.XXXXXX")"
SMTP_PID=""
cleanup() {
  [ -n "$SMTP_PID" ] && kill "$SMTP_PID" 2>/dev/null
  # The statusline tap writes from a detached background subshell, which can outlive this script
  # and recreate $T/home/statusline after the rm. Wait (bounded) until no process still has
  # an environment entry pointing into $T; grep runs with an empty environment so it never finds
  # itself. No /proc: nothing to wait for.
  for _ in $(seq 1 100); do
    env -i "$(command -v grep)" -qsazF "$T/" /proc/[0-9]*/environ || break
    sleep 0.1
  done
  rm -rf "$T"
}
trap cleanup EXIT

export TZ=UTC
export BOARD_HOME="$T/home"
export BOARD_CONFIG_DIR="$T/config"
# Resources: a calm fixture /proc (tests/fake_proc.py), so the live machine's numbers never alert.
python3 "$REPO/tests/fake_proc.py" "$T/proc" && export BOARD_PROC_ROOT="$T/proc"
unset BOARD_NOW_MS BOARD_STATUSLINE_NEXT BOARD_PUBLIC_URL
while IFS='=' read -r k _; do
  case "$k" in SLACK_*|SMTP_*|ALERT_*|LINE_*|AWS_*) unset "$k" ;; esac
done < <(env)
mkdir -p "$BOARD_HOME" "$BOARD_CONFIG_DIR" "$T/bin" "$T/curl" "$T/ps" "$T/aws" "$T/mail"

pass=0; fail=0
ok() { pass=$((pass + 1)); [ "$VERBOSE" = 1 ] && echo "  ok   $1"; return 0; }
bad() { fail=$((fail + 1)); echo "  FAIL $1"; [ -n "${2:-}" ] && echo "       $2"; return 0; }
eq() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "got '$2', want '$3'"; fi; }
has() { if printf '%s' "$2" | grep -qF -- "$3"; then ok "$1"; else bad "$1" "'$3' not in: $(printf '%s' "$2" | head -c 300)"; fi; }
hasnt() { if printf '%s' "$2" | grep -qF -- "$3"; then bad "$1" "'$3' unexpectedly present"; else ok "$1"; fi; }

# ---------------------------------------------------------------- shims
cat >"$T/bin/curl" <<'EOF'
#!/usr/bin/env bash
# Records the config read from stdin (-K -) and the argv; prints FAKE_CURL_CODE as http_code.
f="$(mktemp "$SHIM_DIR/curl/call.XXXXXX")"
cat >"$f.cfg"; printf '%s\n' "$*" >"$f.args"; rm -f "$f"
[ -n "${FAKE_CURL_SLEEP:-}" ] && sleep "$FAKE_CURL_SLEEP"
printf '%s' "${FAKE_CURL_CODE:-200}"
EOF
cat >"$T/bin/powershell.exe" <<'EOF'
#!/usr/bin/env bash
f="$(mktemp "$SHIM_DIR/ps/call.XXXXXX")"; printf '%s\n' "$*" >"$f"
sleep "${FAKE_PS_SLEEP:-0}"
EOF
cat >"$T/bin/aws" <<'EOF'
#!/usr/bin/env bash
f="$(mktemp "$SHIM_DIR/aws/call.XXXXXX")"; printf '%s\n' "$*" >"$f"
echo '{"MessageId":"x"}'
EOF
chmod +x "$T/bin/"*
export SHIM_DIR="$T"
export PATH="$T/bin:$PATH"

python3 "$REPO/tests/fake_smtp.py" "$T/smtp.port" "$T/mail" &
SMTP_PID=$!
for _ in $(seq 1 50); do [ -s "$T/smtp.port" ] && break; sleep 0.1; done
SMTP_PORT_NUM="$(cat "$T/smtp.port")"

# Credential-shaped fakes are assembled at runtime, so no single literal here looks like one.
line_tok="line-$(printf %s secret)-token-xyz"
smtp_pw="pw-$(printf %s secret)-123"
cat >"$BOARD_CONFIG_DIR/.env" <<EOF
SLACK_WEBHOOK_URL=https://hooks.example.test/services/T0/B0/SECRETHOOK123
SLACK_MENTION=<@U0TESTER>
SMTP_HOST=127.0.0.1
SMTP_PORT=$SMTP_PORT_NUM
SMTP_SECURITY=none
SMTP_FROM=alerts@example.test
ALERT_EMAIL_TO=me@example.test
LINE_CHANNEL_ACCESS_TOKEN=$line_tok
LINE_TO=U00000000000000000000000000000000
AWS_SNS_TOPIC_ARN=arn:aws:sns:us-east-1:000000000000:switchboard-test
ALERT_WEBHOOK_URL=https://webhook.example.test/alert
EOF
: >"$BOARD_CONFIG_DIR/fleet.yaml"

N="$REPO/bin/board-notify"
T0=1794650400000          # 2026-11-14 10:00 UTC
MIN=60000
reset_calls() { rm -f "$T"/curl/* "$T"/ps/* "$T"/aws/* "$T"/mail/*; }
n_slack() { grep -l 'hooks.example.test' "$T"/curl/*.cfg 2>/dev/null | wc -l | tr -d ' '; }
n_line() { grep -l 'api.line.me' "$T"/curl/*.cfg 2>/dev/null | wc -l | tr -d ' '; }
n_hook() { grep -l 'webhook.example.test' "$T"/curl/*.cfg 2>/dev/null | wc -l | tr -d ' '; }
n_ps() { find "$T/ps" -type f | wc -l | tr -d ' '; }
n_aws() { find "$T/aws" -type f | wc -l | tr -d ' '; }
n_mail() { find "$T/mail" -name '*.eml' | wc -l | tr -d ' '; }
calls() { printf '%s/%s/%s/%s/%s/%s' "$(n_slack)" "$(n_ps)" "$(n_mail)" "$(n_line)" "$(n_aws)" "$(n_hook)"; }
at() { BOARD_NOW_MS="$1"; export BOARD_NOW_MS; }
wait_mail() { for _ in $(seq 1 30); do [ "$(n_mail)" -ge "$1" ] && return 0; sleep 0.1; done; }
# Desktop toasts run detached, so their shim may record the call a little later: poll, don't sleep.
wait_calls() { for _ in $(seq 1 50); do [ "$(calls)" = "$1" ] && return 0; sleep 0.1; done; }
alert() { jq -r "$2" <<<"$(jq --arg k "$1" '.[$k]' "$BOARD_HOME/alerts.json")"; }

echo "routing (slack/desktop/email/line/sns/webhook):"
at "$T0"
reset_calls
out="$("$N" send --level info --key t:info --title "fyi" --body "just so you know")"
has "send prints status" "$out" "t:info info sent"
eq "info -> slack only" "$(calls)" "1/0/0/0/0/0"
hasnt "info: no mention" "$(cat "$T"/curl/*.cfg)" "U0TESTER"

reset_calls
start=$(date +%s%N)
FAKE_PS_SLEEP=5 "$N" send --level warn --key t:warn --title "API needs you" >/dev/null
el=$(( ($(date +%s%N) - start) / 1000000 ))
wait_calls "1/1/0/0/0/0"
eq "warn -> slack + desktop" "$(calls)" "1/1/0/0/0/0"
has "warn: slack mention" "$(cat "$T"/curl/*.cfg)" "<@U0TESTER>"
if [ "$el" -lt 3000 ]; then ok "desktop does not block (${el}ms)"; else bad "desktop does not block" "${el}ms"; fi
has "desktop uses an encoded command" "$(cat "$T"/ps/*)" "-EncodedCommand"

reset_calls
"$N" send --level high --key t:high --title "decision waiting" --body "Q1" >/dev/null
wait_mail 1
wait_calls "1/1/1/0/0/0"
eq "high -> slack + desktop + email" "$(calls)" "1/1/1/0/0/0"
m="$(cat "$T"/mail/*.eml)"
has "email subject has HIGH" "$m" "Subject: [agent-switchboard] HIGH: decision waiting"
has "email to ALERT_EMAIL_TO" "$m" "X-Fake-Rcpt: <me@example.test>"
has "email: no AUTH over plaintext" "$m" "X-Fake-Auth: none"

reset_calls
long="$(head -c 6000 /dev/zero | tr '\0' 'x')"
"$N" send --level urgent --key t:urgent --title "prod gate" --body "$long" --url "https://example.test/a" >/dev/null
wait_mail 1
wait_calls "1/1/1/1/1/1"
eq "urgent -> all six channels" "$(calls)" "1/1/1/1/1/1"
lcfg="$(cat "$(grep -l 'api.line.me' "$T"/curl/*.cfg)")"
has "line: push endpoint" "$lcfg" 'url = "https://api.line.me/v2/bot/message/push"'
has "line: bearer token" "$lcfg" "header = \"Authorization: Bearer $line_tok\""
ltext="$(sed -n 's/^data-binary = //p' <<<"$lcfg" | python3 -c 'import json,sys; print(json.loads(json.loads(sys.stdin.read()))["messages"][0]["text"].__len__())')"
eq "line: text capped at 5000" "$ltext" "5000"
has "line: to = LINE_TO" "$lcfg" 'U00000000000000000000000000000000'
has "sns: aws sns publish" "$(cat "$T"/aws/*)" "sns publish --topic-arn arn:aws:sns:us-east-1:000000000000:switchboard-test"
has "webhook: JSON payload" "$(cat "$(grep -l 'webhook.example.test' "$T"/curl/*.cfg)")" '\"level\": \"urgent\"'
hasnt "secrets not on curl argv" "$(cat "$T"/curl/*.args)" "SECRETHOOK"
hasnt "token not on curl argv" "$(cat "$T"/curl/*.args)" "line-secret"
ev="$(grep '"type": "alert"' "$BOARD_HOME/events.jsonl" | tail -n 1)"
has "event logged with channel/level/ok" "$ev" '"level": "urgent"'

echo "dedupe / repeat:"
reset_calls
out="$("$N" send --level warn --key t:warn --title "API needs you")"
has "same key+level within repeat -> deduped" "$out" "deduped"
eq "deduped: nothing sent" "$(calls)" "0/0/0/0/0/0"
at $((T0 + 61 * MIN))
"$N" send --level warn --key t:warn --title "API needs you" >/dev/null
eq "after repeat_minutes -> re-alert" "$(n_slack)" "1"

echo "adapter failure never raises:"
reset_calls
at $((T0 + 200 * MIN))
out="$(FAKE_CURL_CODE=500 "$N" send --level info --key t:fail --title "boom")"; rc=$?
eq "send exit 0 on failure" "$rc" "0"
has "failure reported" "$out" "slack=FAIL(http 500)"
has "failure logged" "$(tail -n 1 "$BOARD_HOME/events.jsonl")" '"error": "http 500"'
# A port that was just free refuses at once (some hosts silently drop low ports like 1 → 5 s timeout).
closed_port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
out="$(SMTP_PORT="$closed_port" "$N" test --channel email)"; rc=$?
eq "email to a closed port -> exit 1" "$rc" "1"
has "email failure reported" "$out" "email: FAIL"
for f in "$BOARD_HOME/events.jsonl" "$BOARD_HOME/alerts.json"; do
  for s in SECRETHOOK pw-secret line-secret; do hasnt "no $s in $(basename "$f")" "$(cat "$f")" "$s"; done
done

echo "email transport security:"
# The fake server has no TLS. Credentials must never go over it, and plaintext needs SMTP_SECURITY=none.
reset_calls
out="$(SMTP_USER=alerts-user SMTP_PASSWORD="$smtp_pw" "$N" test --channel email)"; rc=$?
eq "none + credentials -> refused (exit 1)" "$rc" "1"
has "none + credentials: reason" "$out" "refusing to send them in plaintext"
out="$(SMTP_SECURITY=auto SMTP_USER=alerts-user SMTP_PASSWORD="$smtp_pw" "$N" test --channel email)"; rc=$?
eq "auto without STARTTLS + credentials -> refused" "$rc" "1"
has "auto without STARTTLS: reason" "$out" "no STARTTLS"
out="$(SMTP_SECURITY=auto "$N" test --channel email)"; rc=$?
eq "auto without STARTTLS, no credentials -> still refused" "$rc" "1"
out="$(SMTP_SECURITY=bogus "$N" test --channel email)"; rc=$?
eq "unknown SMTP_SECURITY -> refused" "$rc" "1"
sleep 0.2
eq "nothing delivered over plaintext with credentials" "$(n_mail)" "0"
if grep -rqs "pw-secret" "$T/mail" "$BOARD_HOME/events.jsonl"; then bad "password never sent or logged"; else ok "password never sent or logged"; fi

echo "slack / desktop escaping:"
out="$(python3 - "$REPO/lib" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify
sent = []
notify.http_post = lambda url, payload, headers=None: (sent.append(payload) or (True, None))
msg = {"level": "warn", "key": "k", "title": "A <!channel> & <@U1>", "body": "see <https://evil.example|bank>",
       "url": "javascript:alert(1)"}
notify.a_slack(msg, {"SLACK_WEBHOOK_URL": "https://hooks.example.test/x", "SLACK_MENTION": "<@U0ME>"}, {"mention_from": "warn"})
print(sent[0]["text"])
msg["url"] = "https://board.example.test/a?b=1&c=2"
notify.a_slack(msg, {"SLACK_WEBHOOK_URL": "https://hooks.example.test/x"}, {"mention_from": "warn"})
print(sent[1]["text"])
argv = []
notify.shutil.which = lambda x: "/usr/bin/notify-send" if x == "notify-send" else None
notify.spawn_detached = lambda a, cwd=None: (argv.append(a) or (True, None))
notify.a_desktop({"level": "warn", "title": "-u critical", "body": "--help"}, {}, {"subject_prefix": ""})
print(" ".join(argv[0]))
PY
)"
has "slack: mention kept" "$out" "<@U0ME>"
has "slack: title escaped" "$out" "A &lt;!channel&gt; &amp; &lt;@U1&gt;"
has "slack: body link escaped" "$out" "see &lt;https://evil.example|bank&gt;"
has "slack: non-http url not a link" "$out" "javascript:alert(1)"
hasnt "slack: no injected link" "$out" "<javascript"
has "slack: http(s) url is a link, & escaped" "$out" "<https://board.example.test/a?b=1&amp;c=2>"
has "notify-send: -- before summary and body" "$out" "notify-send -u normal -- -u critical --help"

echo "test command:"
reset_calls
out="$("$N" test --channel email)"; rc=$?
wait_mail 1
eq "test email exit 0" "$rc" "0"
has "test email subject" "$(cat "$T"/mail/*.eml)" "Subject: [agent-switchboard] test alert"
out="$(LINE_TO='' LINE_CHANNEL_ACCESS_TOKEN='' "$N" test --channel line 2>&1)"; rc=$?
# the .env still has them; an empty environment value does not override the file
eq "env file still configures line" "$rc" "0"
mv "$BOARD_CONFIG_DIR/.env" "$T/env.saved"
out="$("$N" test --channel line)"; rc=$?
eq "unconfigured channel -> exit 3" "$rc" "3"
has "unconfigured message" "$out" "not configured"
mv "$T/env.saved" "$BOARD_CONFIG_DIR/.env"

echo "quiet hours:"
"$N" ack 't:*' >/dev/null   # earlier routing-test alerts (incl. the failed one awaiting retry)
cat >"$BOARD_CONFIG_DIR/alerting.yaml" <<'EOF'
alerting:
  quiet_hours: "23:00-08:00"
EOF
QT=1794699000000          # 2026-11-14 23:30 UTC
at "$QT"
reset_calls
out="$("$N" send --level high --key q:high --title "held" --no-escalate)"
has "high held in quiet hours" "$out" "quiet"
eq "quiet: nothing sent" "$(calls)" "0/0/0/0/0/0"
out="$("$N" send --level urgent --key q:urgent --title "wake up")"
has "urgent passes quiet hours" "$out" "sent"
reset_calls
at $((QT + 30 * MIN)); "$N" tick >/dev/null
eq "tick in quiet hours: still held" "$(n_slack)" "0"
at $((QT + 9 * 60 * MIN)); "$N" tick >/dev/null   # 08:30
eq "tick after quiet hours delivers held alert" "$(n_slack)" "1"
rm -f "$BOARD_CONFIG_DIR/alerting.yaml"

echo "escalation (tick + snapshot):"
rm -f "$BOARD_HOME/alerts.json"
E0=$((T0 + 24 * 60 * MIN))
snap() {  # snap CP_STATE  — CP needs-you (no pending), AP permission prompt, decisions Q and G
  jq -n --arg cp "$1" '{generated_at: 0,
    sessions: [ {code: "CP", state: $cp, pending: null, remote_url: "https://example.test/cp"},
                {code: "AP", state: "needs-you", pending: {tool_name: "Bash", summary: "rm -rf build", tool_use_id: "tu1"}} ],
    decisions: [ {id: "d-q", kind: "question", from: "CP", question: "Ship it?", options: ["yes","no"], status: "pending"},
                 {id: "d-p", kind: "permission", from: "AP", tool_name: "Bash", summary: "rm", status: "pending"},
                 {id: "d-g", kind: "question", from: "CP", question: "Deploy to production?", gate: "production", status: "pending"} ],
    limit: null}' >"$BOARD_HOME/snapshot.json"
}
snap needs-you
reset_calls
at "$E0"; "$N" tick >/dev/null
eq "new needs-you -> warn" "$(alert session:CP:needs-you .level)" "warn"
eq "permission prompt kind" "$(alert session:AP:needs-you .kind)" "permission"
eq "question decision -> warn" "$(alert decision:d-q .level)" "warn"
eq "permission decision folded into session alert" "$(alert decision:d-p .level)" "null"
eq "production gate -> urgent at once" "$(alert decision:d-g .level)" "urgent"
eq "gate reached LINE" "$(n_line)" "1"
reset_calls
at $((E0 + 5 * MIN)); "$N" tick >/dev/null
eq "5 min: nothing new" "$(calls)" "0/0/0/0/0/0"
"$N" ack decision:d-g >/dev/null
at $((E0 + 10 * MIN)); "$N" tick >/dev/null
eq "10 min: needs-you -> high" "$(alert session:CP:needs-you .level)" "high"
eq "10 min: decision -> high" "$(alert decision:d-q .level)" "high"
eq "10 min: permission prompt -> urgent" "$(alert session:AP:needs-you .level)" "urgent"
wait_mail 3
eq "10 min: emails for the two highs + one urgent" "$(n_mail)" "3"
eq "10 min: LINE only for the permission prompt" "$(n_line)" "1"
eq "ack recorded" "$(alert decision:d-g .acked_by)" "cli"
"$N" ack 'decision:d-q' >/dev/null
reset_calls
at $((E0 + 30 * MIN)); "$N" tick >/dev/null
eq "30 min: needs-you -> urgent" "$(alert session:CP:needs-you .level)" "urgent"
eq "30 min: acked decision stays high" "$(alert decision:d-q .level)" "high"
eq "30 min: one LINE push (CP only)" "$(n_line)" "1"
snap working
reset_calls
at $((E0 + 31 * MIN)); "$N" tick >/dev/null
eq "session left needs-you -> auto-acked" "$(alert session:CP:needs-you .acked_by)" "auto"
eq "auto-ack: nothing sent" "$(calls)" "0/0/0/0/0/0"
at $((E0 + 45 * MIN)); "$N" tick >/dev/null
eq "no escalation after auto-ack" "$(calls)" "0/0/0/0/0/0"
at $((E0 + 95 * MIN)); "$N" tick >/dev/null
eq "unacked urgent repeats after repeat_minutes" "$(n_line)" "1"
snap needs-you
at $((E0 + 96 * MIN)); "$N" tick >/dev/null
eq "needs-you again -> new episode at warn" "$(alert session:CP:needs-you .level)" "warn"
eq "new episode not acked" "$(alert session:CP:needs-you .acked_at)" "null"
jq '.limit = {hit_at: 1, kind: "5h", resets_at: null}' "$BOARD_HOME/snapshot.json" >"$T/s" && mv "$T/s" "$BOARD_HOME/snapshot.json"
reset_calls
at $((E0 + 97 * MIN)); "$N" tick >/dev/null
eq "limit hit -> urgent" "$(alert limit:1 .level)" "urgent"
has "limit title" "$(alert limit:1 .title)" "usage limit hit (5h)"
at $((E0 + 98 * MIN)); "$N" tick >/dev/null
eq "limit alert sent once" "$(n_line)" "1"

echo "usage thresholds:"
rm -f "$BOARD_HOME/alerts.json" "$BOARD_HOME/snapshot.json"
U0=$T0                                      # 10:00 UTC
R5=$((U0 / 1000 + 4 * 3600 + 20 * 60))      # 5h window resets 14:20 (epoch seconds)
RW=$(( $(date -u -d '2026-11-16T09:00:00Z' +%s) * 1000 ))   # weekly resets Mon 09:00 (ms)
usage() { jq -n --argjson p "$1" --argjson r "$2" --argjson wp "${3:-10}" --argjson wr "$RW" \
  '{five_hour: {pct: $p, resets_at: $r}, seven_day: {pct: $wp, resets_at: $wr}, updated_at: 0}' >"$BOARD_HOME/usage.json"; }
reset_calls
at "$U0"; usage 50 "$R5"; "$N" tick >/dev/null
eq "50%: no alert" "$(calls)" "0/0/0/0/0/0"
usage 85 "$R5"; "$N" tick >/dev/null
eq "85% -> usage:5h:80 warn" "$(alert usage:5h:80 .level)" "warn"
eq "85% message" "$(alert usage:5h:80 .title)" "5h usage 85% — resets ~14:20 — heads up"
usage 91 "$R5"; at $((U0 + MIN)); "$N" tick >/dev/null
eq "91% -> high" "$(alert usage:5h:90 .level)" "high"
eq "90% message" "$(alert usage:5h:90 .title)" "5h usage 91% — resets ~14:20 — prepare to switch account"
reset_calls
at $((U0 + 2 * MIN)); "$N" tick >/dev/null
at $((U0 + 90 * MIN)); "$N" tick >/dev/null
eq "once per threshold per window (no repeat)" "$(calls)" "0/0/0/0/0/0"
usage 96 "$R5"; "$N" tick >/dev/null
eq "96% -> urgent" "$(alert usage:5h:95 .level)" "urgent"
has "95% message" "$(alert usage:5h:95 .title)" "switch account now"
eq "urgent usage reached LINE" "$(n_line)" "1"
reset_calls
R5B=$((R5 + 5 * 3600))
at $(( (R5 + 60) * 1000 )); usage 91 "$R5B"; "$N" tick >/dev/null
eq "new window: 90% alerts again" "$(n_slack)" "1"
eq "old window alerts resolved" "$(alert usage:5h:95 .resolved)" "true"
reset_calls
usage 92 $(( R5 - 3600 )); "$N" tick >/dev/null
eq "stale reading (reset already passed) ignored" "$(calls)" "0/0/0/0/0/0"
usage 10 "$R5B" 95; "$N" tick >/dev/null
eq "weekly 95% message" "$(alert usage:7d:95 .title)" "weekly usage 95% — resets Mon 09:00 — switch account now"

echo "board links:"
# Alerts carry <board>/?d=<id> (c=, m=, or the root) when a public board URL is set; none when not.
rm -f "$BOARD_HOME/alerts.json" "$BOARD_HOME/snapshot.json"
: >"$BOARD_CONFIG_DIR/fleet.yaml"
payload_of() {  # payload_of HOST_PATTERN — the JSON body of the (first) curl call to that host
  local f; f="$(grep -l -- "$1" "$T"/curl/*.cfg 2>/dev/null | head -n 1)"
  [ -n "$f" ] || return 0
  sed -n 's/^data-binary = //p' "$f" | python3 -c 'import json,sys; print(json.loads(sys.stdin.read()))'
}
slack_text() { payload_of hooks.example.test | jq -r .text; }
line_text() { payload_of api.line.me | jq -r '.messages[0].text'; }
BL=https://board.example.com
DID=d-1794650400-ab12
L0=$((T0 + 4 * 24 * 60 * MIN))

at "$L0"; reset_calls
"$N" send --level urgent --key "decision:$DID" --title "API asks: ship?" --body "options: yes / no" \
  --url https://example.test/pr/1 >/dev/null
wait_mail 1; wait_calls "1/1/1/1/1/1"
# Pinned byte for byte: without a board URL every channel renders exactly what it did before.
eq "unset: slack text unchanged (exact)" "$(slack_text)" \
  $'<@U0TESTER> :rotating_light: [URGENT] API asks: ship?\noptions: yes / no\n<https://example.test/pr/1>'
eq "unset: LINE text unchanged (exact)" "$(line_text)" \
  $'[URGENT] API asks: ship?\noptions: yes / no\nhttps://example.test/pr/1'
hook="$(payload_of webhook.example.test)"
eq "unset: webhook payload unchanged (exact, ts aside)" "$(jq -cS 'del(.ts)' <<<"$hook")" \
  '{"body":"options: yes / no","key":"decision:'"$DID"'","level":"urgent","source":"agent-switchboard","title":"API asks: ship?","url":"https://example.test/pr/1"}'
mail_body="$(python3 -c 'import email,email.policy,sys; print(email.message_from_binary_file(open(sys.argv[1],"rb"), policy=email.policy.default).get_content(), end="")' "$(find "$T/mail" -name '*.eml' | head -n 1)")"
eq "unset: email body unchanged (exact)" "$mail_body" \
  $'[URGENT] API asks: ship?\noptions: yes / no\nhttps://example.test/pr/1\n\n-- \nkey: decision:'"$DID"$'\nsent by agent-switchboard'
has "unset: sns message unchanged" "$(cat "$T"/aws/*)" $'--message [URGENT] API asks: ship?\noptions: yes / no\nhttps://example.test/pr/1 '

export BOARD_PUBLIC_URL="$BL/"
at $((L0 + MIN)); reset_calls
"$N" send --level urgent --key "decision:d-1794650400-cd34" --title "API asks: ship?" --url https://example.test/pr/2 >/dev/null
wait_mail 1; wait_calls "1/1/1/1/1/1"
st="$(slack_text)"
has "slack: labelled board link is a <link>" "$st" $'\nDecide on the board: <'"$BL/?d=d-1794650400-cd34>"
has "slack: original url kept, labelled, on the next line" "$st" $'?d=d-1794650400-cd34>\nOpen the artifact: <https://example.test/pr/2>'

m="$(cat "$T"/mail/*.eml)"
has "email: labelled board link, plain text" "$m" $'\nDecide on the board: '"$BL/?d=d-1794650400-cd34"$'\n'
has "email: moved link, labelled" "$m" "Open the artifact: https://example.test/pr/2"
hasnt "email: plain text, no html" "$m" "<a "
has "line: board link in text" "$(line_text)" "$BL/?d=d-1794650400-cd34"
hook="$(payload_of webhook.example.test)"
eq "webhook: url is the board link" "$(jq -r .url <<<"$hook")" "$BL/?d=d-1794650400-cd34"
eq "webhook: ref is the original url" "$(jq -r .ref <<<"$hook")" "https://example.test/pr/2"
has "sns: board link in message" "$(cat "$T"/aws/*)" "$BL/?d=d-1794650400-cd34"
eq "stored url stays the caller's" "$(alert decision:d-1794650400-cd34 .url)" "https://example.test/pr/2"

reset_calls
"$N" send --level info --key "consensus:c-1794650400-ef56" --title "parked" >/dev/null
has "consensus key -> ?c=" "$(slack_text)" "<$BL/?c=c-1794650400-ef56>"
has "consensus link label" "$(slack_text)" "View on the board: <$BL/?c="
hasnt "no url -> no second link line" "$(slack_text)" "Open the"
reset_calls
"$N" send --level info --key "message:m-1794650400-0a1b" --title "reply" >/dev/null
has "message key -> ?m=" "$(slack_text)" "<$BL/?m=m-1794650400-0a1b>"
reset_calls
"$N" send --level info --key operator:local-only --title "BOARD local-only" >/dev/null
has "operator alert -> board root" "$(slack_text)" "Open the board: <$BL/>"
reset_calls
"$N" send --level info --key operator:x --board "$DID" --title "gate not relayed" >/dev/null
has "--board ID -> that card" "$(slack_text)" "<$BL/?d=$DID>"
reset_calls
"$N" send --level info --key 'decision:d-1-AB"><x' --title "odd id" >/dev/null
st="$(slack_text)"
has "id failing the strict pattern -> root link" "$st" "<$BL/>"
hasnt "odd id never in the link" "$st" "?d="

for bad_url in http://board.example.com https://user:pw@board.example.com "$BL/?x=1" "$BL/#top" "javascript:alert(1)" "$BL/a b" \
    https://-h.example.com https://h-.example.com https://h..example.com https://board.example.com. \
    https://board.example.com:0 "https://bo_ard.example.com"; do
  export BOARD_PUBLIC_URL="$bad_url"
  reset_calls
  "$N" send --level info --key "decision:$DID-x" --title "bad base" >/dev/null
  hasnt "invalid base '$bad_url' -> no link" "$(slack_text)" "board.example.com"
  out="$(python3 "$REPO/lib/fleet.py" board-url-check)"; rc=$?
  eq "board-url-check rejects '$bad_url'" "$rc" "1"
done
has "board-url-check says why" "$out" "env BOARD_PUBLIC_URL rejected"
export BOARD_PUBLIC_URL=http://127.0.0.1:39410
eq "http allowed for 127.0.0.1" "$(python3 "$REPO/lib/fleet.py" board-link "$DID")" "http://127.0.0.1:39410/?d=$DID"
unset BOARD_PUBLIC_URL
out="$(python3 - "$REPO/lib" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import fleet
B = "https://board.example.com"
for i in ("d-1-ab", "d-1-ab\n", "c-2-x\n", "m-3-y\n", "\nd-1-ab", "d-1-AB"):
    print(repr(i), fleet.board_link(B, i))
for u in ("https://a-b.example.com/x/", "https://board.example.com:8443", "https://xn--bcher-kva.example"):
    print(u, fleet.check_board_url(u)[0])
PY
)"
has "id ok -> ?d=" "$out" "'d-1-ab' https://board.example.com/?d=d-1-ab"
has "id + trailing newline -> root, not ?d=" "$out" "'d-1-ab\\n' https://board.example.com/"$'\n'
has "consensus id + newline -> root" "$out" "'c-2-x\\n' https://board.example.com/"$'\n'
hasnt "no link ever carries a newline id" "$out" "=d-1-ab\\n"
has "leading newline -> root" "$out" "'\\nd-1-ab' https://board.example.com/"$'\n'
has "upper-case id -> root" "$out" "'d-1-AB' https://board.example.com/"
has "inner hyphen host accepted" "$out" "https://a-b.example.com/x/ https://a-b.example.com/x"
has "explicit port kept" "$out" "https://board.example.com:8443 https://board.example.com:8443"
has "punycode host accepted" "$out" "https://xn--bcher-kva.example https://xn--bcher-kva.example"
eq "unset: board-link prints nothing" "$(python3 "$REPO/lib/fleet.py" board-link "$DID")" ""
printf 'board_url: https://yaml.example.com\n' >"$BOARD_CONFIG_DIR/fleet.yaml"
eq "fleet.yaml board_url" "$(python3 "$REPO/lib/fleet.py" board-link "$DID")" "https://yaml.example.com/?d=$DID"
printf 'BOARD_PUBLIC_URL=https://dotenv.example.com\n' >>"$BOARD_CONFIG_DIR/.env"
eq ".env BOARD_PUBLIC_URL overrides fleet.yaml" "$(python3 "$REPO/lib/fleet.py" board-link)" "https://dotenv.example.com/"
eq "env BOARD_PUBLIC_URL overrides both" "$(BOARD_PUBLIC_URL=$BL python3 "$REPO/lib/fleet.py" board-link)" "$BL/"
sed -i '/^BOARD_PUBLIC_URL=/d' "$BOARD_CONFIG_DIR/.env"
printf 'board_url: http://board.example.com\n' >"$BOARD_CONFIG_DIR/fleet.yaml"
out="$(python3 "$REPO/lib/fleet.py" board-url-check)"; rc=$?
eq "invalid fleet.yaml board_url rejected" "$rc" "1"
has "names the source" "$out" "fleet.yaml board_url rejected: must use https"
: >"$BOARD_CONFIG_DIR/fleet.yaml"

out="$(python3 - "$REPO/lib" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import notify
sent = []
notify.http_post = lambda url, payload, headers=None: (sent.append(payload) or (True, None))
cfg = {"board_url": "https://board.example.com", "mention_from": "urgent"}
env = {"SLACK_WEBHOOK_URL": "https://hooks.example.test/x"}
for ref in ("javascript:alert(1)", "https://x.example/<!channel>|click", "https://x.example/a?b=1&c=2"):
    msg = notify.with_board_link({"level": "warn", "key": "session:API:needs-you", "title": "t", "url": ref},
                                 cfg, "d-1-abc")
    notify.a_slack(msg, env, cfg)
print("\n=====\n".join(p["text"] for p in sent))
PY
)"
has "moved link: non-http stays text" "$out" "Open the session: javascript:alert(1)"
hasnt "moved link: never a javascript: link" "$out" "<javascript"
has "moved link: markup escaped" "$out" "Open the session: https://x.example/&lt;!channel&gt;|click"
hasnt "moved link: no injected mention" "$out" "<!channel>"
has "moved link: http(s) is a link, & escaped" "$out" "Open the session: <https://x.example/a?b=1&amp;c=2>"
has "board link labelled for a decision" "$out" "Decide on the board: <https://board.example.com/?d=d-1-abc>"

echo "board links on collector alerts (tick):"
export BOARD_PUBLIC_URL="$BL"
rm -f "$BOARD_HOME/alerts.json"
jq -n '{generated_at: 0,
  sessions: [ {code: "AP", session_id: "s-ap", state: "needs-you", remote_url: "https://example.test/ap",
               pending: {tool_name: "Bash", summary: "make deploy", tool_use_id: "tu9"}},
              {code: "CP", state: "needs-you", pending: null} ],
  decisions: [ {id: "d-1794650400-aa11", kind: "permission", from: "AP", session_id: "s-ap", tool_use_id: "tu9", status: "pending"},
               {id: "d-1794650400-bb22", kind: "permission", from: "AP", tool_use_id: "tu-old", status: "pending"},
               {id: "d-1794650400-cc33", kind: "question", from: "CP", question: "Deploy?", gate: "production", status: "pending"} ],
  limit: {hit_at: 7, kind: "5h", resets_at: null}}' >"$BOARD_HOME/snapshot.json"
at $((L0 + 60 * MIN)); reset_calls
"$N" tick >/dev/null
wait_calls "3/3/1/2/2/2"
all="$(for f in "$T"/curl/*.cfg; do sed -n 's/^data-binary = //p' "$f" | python3 -c 'import json,sys; print(json.loads(sys.stdin.read()))' | jq -r '.text // .messages[0].text // .url'; done)"
has "permission prompt -> its decision card" "$all" "<$BL/?d=d-1794650400-aa11>"
hasnt "not an older prompt's card" "$all" "bb22"
has "permission alert: session link moved and labelled" "$all" "Open the session: <https://example.test/ap>"
has "permission alert: board link labelled" "$all" "Decide on the board: <$BL/?d=d-1794650400-aa11>"
cp_cfg="$(grep -l 'CP needs you' "$T"/curl/*.cfg | head -n 1)"
has "needs-you without a prompt -> board root" "$(cat "${cp_cfg:-/dev/null}")" "<$BL/>"
has "production gate -> its card" "$all" "<$BL/?d=d-1794650400-cc33>"
lim_cfg="$(grep -l 'usage limit hit' "$T"/curl/*.cfg | xargs grep -l hooks.example.test | head -n 1)"
has "limit hit -> board root" "$(cat "${lim_cfg:-/dev/null}")" "<$BL/>"
eq "needs-you entry remembers the card" "$(alert session:AP:needs-you .board)" "d-1794650400-aa11"
# Escalation re-send (10 min: permission prompt -> urgent) still carries the link.
reset_calls
at $((L0 + 70 * MIN)); "$N" tick >/dev/null
wait_mail 1
eq "escalated to urgent" "$(alert session:AP:needs-you .level)" "urgent"
has "escalation e-mail carries the link" "$(cat "$T"/mail/*.eml)" "$BL/?d=d-1794650400-aa11"
# The session moves to its next prompt (same needs-you episode): the link follows.
jq '.sessions[0].pending.tool_use_id = "tu-old"' "$BOARD_HOME/snapshot.json" >"$T/s" && mv "$T/s" "$BOARD_HOME/snapshot.json"
"$N" tick >/dev/null
eq "next prompt -> link follows" "$(alert session:AP:needs-you .board)" "d-1794650400-bb22"
unset BOARD_PUBLIC_URL
reset_calls
at $((L0 + 200 * MIN)); "$N" tick >/dev/null
[ "$(n_slack)" -ge 1 ] && ok "unset again: repeats still go out" || bad "unset again: repeats still go out" "no slack call"
hasnt "unset again: repeats carry no board link" "$(cat "$T"/curl/*.cfg 2>/dev/null)" "board.example.com"

echo "board notify --link:"
reset_calls
BOARD_PUBLIC_URL="$BL" "$REPO/bin/board" notify --link c-1794650400-ef56 "Consensus parked"
eq "board notify --link appends the labelled card link" "$(slack_text)" $'Consensus parked\nView on the board: <'"$BL/?c=c-1794650400-ef56>"
reset_calls
BOARD_PUBLIC_URL="$BL" "$REPO/bin/board" notify --link root "BOARD back online"
eq "board notify --link root" "$(slack_text)" $'BOARD back online\nOpen the board: <'"$BL/>"
reset_calls
"$REPO/bin/board" notify --link c-1794650400-ef56 "no url set"
eq "board notify --link without a board URL: text only" "$(slack_text)" "no url set"
reset_calls
BOARD_PUBLIC_URL="$BL" "$REPO/bin/board" notify --link d-1794650400-ab12 "gate <!channel> & <@U1>"
eq "board notify: text escaped, link added after escaping" "$(slack_text)" \
  $'gate &lt;!channel&gt; &amp; &lt;@U1&gt;\nDecide on the board: <'"$BL/?d=d-1794650400-ab12>"
"$REPO/bin/board" notify --link >/dev/null 2>&1; rc=$?
eq "board notify --link without an id -> usage (2)" "$rc" "2"
rm -f "$BOARD_HOME/alerts.json" "$BOARD_HOME/snapshot.json"

echo "resources + operator (res:*, operator:stale):"
RS0=$((T0 + 3 * 24 * 60 * MIN))
rm -f "$BOARD_HOME/alerts.json" "$BOARD_HOME/snapshot.json" "$BOARD_HOME/usage.json"
printf 'serve:\n  enabled: true\n' >"$BOARD_CONFIG_DIR/fleet.yaml"
# res LEVELS_JSON [IDLE] [ORPHAN_IDLE] [OOM_RECENT] [WATCH] — resources.json sampled "now"
res() {
  jq -n --argjson at "$BOARD_NOW_MS" --argjson lv "$1" --argjson idle "${2:-false}" --argjson oi "${3:-false}" \
    --argjson oom "${4:-false}" --argjson w "${5:-true}" '{at: $at, platform: "linux",
    level: ([$lv[]] | if index("critical") then "critical" elif index("high") then "high" elif index("warn") then "warn" else "ok" end),
    levels: $lv, mem: {total_mb: 16384, available_mb: 1900, available_pct: 12, psi_some_avg60: 0},
    swap: {total_mb: 4096, used_pct: 10}, oom_kills: 3, oom_recent: $oom,
    disks: [{id: "disk2", mount: "/data", total_mb: 102400, free_mb: 2048, free_pct: 2, level: "high", labels: ["API"]}],
    sessions: [{code: "CP", children: [{class: "test", comm: "python3", rss_mb: 2100, heavy: true}],
      teammates: [{name: "idle-one", rss_mb: 300, idle_s: 2400, idle: $idle}, {name: "busy-one", rss_mb: 350, idle_s: 0, idle: false}]}],
    orphan_teammates: [{name: "lost-one", rss_mb: 250, idle_s: 3600, idle: $oi}],
    teammate_idle_minutes: 30, operator: {watch: $w}}' >"$BOARD_HOME/resources.json"
}
opjson() { jq -n --argjson hb "$1" '{heartbeat_at: $hb, version: "t", operator_session: "BOARD"}' >"$BOARD_HOME/operator.json"; }
pend() {  # pend N — N answered questions waiting for the relay, plus what the operator never relays:
  # a question still pending on the owner and an answered permission prompt (board-serve presses it)
  jq -n --argjson n "$1" '{generated_at: 0, sessions: [], limit: null,
    decisions: ([range($n) | {id: "d-9-a\(.)", kind: "question", from: "CP", question: "q", status: "answered"}]
      + [{id: "d-9-p", kind: "question", from: "CP", question: "q", status: "pending"},
         {id: "d-9-x", kind: "permission", from: "CP", status: "answered"}])}' >"$BOARD_HOME/snapshot.json"
}
nosnap() { jq -n '{generated_at: 0, sessions: [], decisions: [], limit: null}' >"$BOARD_HOME/snapshot.json"; }
at "$RS0"; opjson "$RS0"; nosnap; reset_calls
res '{"mem":"warn","swap":"ok","load":"ok"}' true
"$N" tick >/dev/null
wait_calls "2/2/0/0/0/0"
eq "res:mem warn" "$(alert res:mem .level)" "warn"
eq "res:mem kind" "$(alert res:mem .kind)" "resources"
eq "res:mem does not escalate" "$(alert res:mem .escalate)" "false"
has "res:mem title" "$(alert res:mem .title)" "Memory warn: 12% available (1.9 GB of 16.0 GB)"
has "res:mem body: reclaim idle teammates first" "$(alert res:mem .body)" "Reclaim idle teammates first: CP 1 idle (300 MB)."
has "res:mem body: largest heavy process" "$(alert res:mem .body)" "Largest: CP python3 2.1 GB."
eq "idle teammates under memory pressure -> warn" "$(alert res:idle-teammates:CP .level)" "warn"
has "idle teammates title" "$(alert res:idle-teammates:CP .title)" "CP has 1 teammate(s) idle > 30 min (300 MB)"
has "idle teammates: the board kills nothing" "$(alert res:idle-teammates:CP .body)" "never stops processes"
eq "res:swap ok -> no alert" "$(alert res:swap .level)" "null"
eq "operator fresh -> no operator:stale" "$(alert operator:stale .level)" "null"
reset_calls
at $((RS0 + MIN)); res '{"mem":"critical","swap":"ok"}' true; "$N" tick >/dev/null
wait_mail 1
eq "res:mem critical -> high" "$(alert res:mem .level)" "high"
has "res:mem title follows" "$(alert res:mem .title)" "Memory critical"
eq "high reaches email" "$(n_mail)" "1"
reset_calls
at $((RS0 + 40 * MIN)); res '{"mem":"critical"}' true; "$N" tick >/dev/null
eq "res:mem: no time-based escalation" "$(alert res:mem .level)" "high"
eq "40 min: nothing re-sent" "$(n_slack)" "0"
at $((RS0 + 62 * MIN)); res '{"mem":"critical"}' true; "$N" tick >/dev/null
eq "res:mem repeats after repeat_minutes" "$(n_slack)" "1"
reset_calls
at $((RS0 + 63 * MIN)); res '{"mem":"ok","swap":"ok"}' false; "$N" tick >/dev/null
eq "mem ok -> res:mem resolved" "$(alert res:mem .resolved)" "true"
eq "  auto-acked" "$(alert res:mem .acked_by)" "auto"
eq "teammates no longer idle -> resolved" "$(alert res:idle-teammates:CP .resolved)" "true"
eq "resolve sends nothing" "$(calls)" "0/0/0/0/0/0"
res '{"mem":"ok","disk:disk2":"high"}' false false true; "$N" tick >/dev/null
wait_mail 2
eq "res:disk:disk2 high" "$(alert res:disk:disk2 .level)" "high"
eq "disk title: an opaque id and what lives there, no path" "$(alert res:disk:disk2 .title)" "Disk disk2 (API) high: 2% free (2.0 GB)"
hasnt "disk body: no teammate hint" "$(alert res:disk:disk2 .body)" "teammates"
eq "res:oom:3 high" "$(alert res:oom:3 .level)" "high"
has "oom title" "$(alert res:oom:3 .title)" "OOM kill: the kernel killed a process (3 so far)"
eq "oom: one-shot" "$(alert res:oom:3 .repeat)" "false"
reset_calls
at $((RS0 + 130 * MIN)); res '{"mem":"ok","disk:disk2":"high"}' false false true; "$N" tick >/dev/null
eq "oom not re-sent" "$(grep -l 'OOM kill' "$T"/curl/*.cfg 2>/dev/null | wc -l | tr -d ' ')" "0"
reset_calls
res '{"mem":"ok"}' true true; "$N" tick >/dev/null
wait_calls "2/0/0/0/0/0"
eq "disk ok -> resolved" "$(alert res:disk:disk2 .resolved)" "true"
eq "oom over -> resolved" "$(alert res:oom:3 .resolved)" "true"
eq "idle teammates without memory pressure -> info" "$(alert res:idle-teammates:CP .level)" "info"
eq "orphaned idle teammates -> info" "$(alert res:orphan-teammates .level)" "info"
has "orphan body" "$(alert res:orphan-teammates .body)" "lost-one (250 MB)"
eq "info -> slack only" "$(calls)" "2/0/0/0/0/0"
res '{"mem":"ok","swap":"high"}' true true; "$N" tick >/dev/null
eq "swap alone does not promote idle teammates" "$(alert res:idle-teammates:CP .level)" "info"
# A stale resources.json (collector stopped): res:* are neither opened nor resolved.
at $((RS0 + 140 * MIN)); "$N" tick >/dev/null
eq "stale sample keeps res:* as they are" "$(alert res:idle-teammates:CP .resolved)" "false"
res '{"mem":"ok"}'; "$N" tick >/dev/null
eq "fresh sample resolves again" "$(alert res:idle-teammates:CP .resolved)" "true"

# operator:stale (J6): heartbeat old, or no board-serve --watch while serve is enabled, and
# something waiting for the operator.
echo '{}' >"$BOARD_HOME/alerts.json"; reset_calls
OP0=$((RS0 + 300 * MIN))
at "$OP0"; res '{"mem":"ok"}'; opjson $((OP0 - 11 * MIN)); pend 0; "$N" tick >/dev/null
eq "old heartbeat, only owner-pending questions and answered prompts -> no alert" "$(alert operator:stale .level)" "null"
pend 2; "$N" tick >/dev/null
wait_mail 1
eq "old heartbeat + pending -> operator:stale high" "$(alert operator:stale .level)" "high"
has "operator:stale title" "$(alert operator:stale .title)" "Board operator is not running — 2 item(s) waiting"
has "operator:stale reason" "$(alert operator:stale .body)" "heartbeat 11 min old"
reset_calls
at $((OP0 + 31 * MIN)); res '{"mem":"ok"}'; "$N" tick >/dev/null
eq "30 min -> urgent" "$(alert operator:stale .level)" "urgent"
eq "urgent reaches LINE" "$(grep -l 'api.line.me' "$T"/curl/*.cfg 2>/dev/null | xargs -r grep -l 'Board operator' | wc -l | tr -d ' ')" "1"
reset_calls
opjson $((OP0 + 31 * MIN)); "$N" tick >/dev/null
eq "fresh heartbeat -> resolved" "$(alert operator:stale .resolved)" "true"
eq "  auto-acked" "$(alert operator:stale .acked_by)" "auto"
eq "resolve sends nothing" "$(calls)" "0/0/0/0/0/0"
at $((OP0 + 40 * MIN)); res '{"mem":"ok"}' false false false false; opjson $((OP0 + 39 * MIN)); "$N" tick >/dev/null
eq "watch missing while serve enabled -> new episode" "$(alert operator:stale .level)" "high"
has "watch reason" "$(alert operator:stale .body)" "board-serve --watch is not running"
eq "  new episode not acked" "$(alert operator:stale .acked_at)" "null"
printf 'serve:\n  enabled: false\n' >"$BOARD_CONFIG_DIR/fleet.yaml"
"$N" tick >/dev/null
eq "serve disabled: the watch does not matter -> resolved" "$(alert operator:stale .resolved)" "true"
printf 'serve:\n  enabled: true\n' >"$BOARD_CONFIG_DIR/fleet.yaml"
pend 0; "$N" tick >/dev/null
eq "nothing pending -> stays resolved" "$(alert operator:stale .resolved)" "true"
printf 'serve:\n  enabled: true\nschedule:\n  operator_stale_minutes: 60\n' >"$BOARD_CONFIG_DIR/fleet.yaml"
res '{"mem":"ok"}'; pend 1; opjson $((OP0 - 20 * MIN)); "$N" tick >/dev/null
eq "operator_stale_minutes: 60 -> 60 min heartbeat is fine" "$(alert operator:stale .resolved)" "true"
printf 'serve:\n  enabled: false\n' >"$BOARD_CONFIG_DIR/fleet.yaml"
opjson $((OP0 - 120 * MIN)); "$N" tick >/dev/null
eq "Artifact mode (serve off): an old operator.json is not judged" "$(alert operator:stale .resolved)" "true"
# Quiet hours: high is held like any non-urgent alert; it passes once it turns urgent at 30 min.
echo '{}' >"$BOARD_HOME/alerts.json"; reset_calls
printf 'serve:\n  enabled: true\n' >"$BOARD_CONFIG_DIR/fleet.yaml"
printf 'alerting:\n  quiet_hours: "00:00-23:59"\n' >"$BOARD_CONFIG_DIR/alerting.yaml"
QO=$(( $(date -u -d '2026-11-20T01:00:00Z' +%s) * 1000 ))
at "$QO"; res '{"mem":"ok"}'; opjson $((QO - 15 * MIN)); pend 1; "$N" tick >/dev/null
eq "quiet hours: operator:stale opened at high" "$(alert operator:stale .level)" "high"
eq "quiet hours: high held" "$(calls)" "0/0/0/0/0/0"
at $((QO + 20 * MIN)); res '{"mem":"ok"}'; "$N" tick >/dev/null
eq "quiet hours: still held at 20 min" "$(n_slack)" "0"
at $((QO + 31 * MIN)); res '{"mem":"ok"}'; "$N" tick >/dev/null
eq "quiet hours: urgent after 30 min" "$(alert operator:stale .level)" "urgent"
[ "$(n_slack)" -ge 1 ] && ok "quiet hours: urgent is delivered" || bad "quiet hours: urgent is delivered" "$(calls)"
rm -f "$BOARD_CONFIG_DIR/alerting.yaml"
# A first run (no alerts.json) takes the open resource conditions as the baseline.
rm -f "$BOARD_HOME/alerts.json"; reset_calls; nosnap
res '{"mem":"high"}' true; "$N" tick >/dev/null 2>&1; rm -f "$BOARD_HOME/alerts.json"
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import notify; print(",".join(sorted(notify.baseline())))' "$REPO/lib" >"$T/base"
eq "baseline acks res:* conditions" "$(cat "$T/base")" "res:idle-teammates:CP,res:mem"
# A refused impersonation (guard:*) is not a condition: board-collect --baseline never acks it.
jq '. + {"guard:impersonation:mark:d1":{"level":"high","title":"t","opened_at":1,"acked_at":null,"resolved":false}}' \
  "$BOARD_HOME/alerts.json" >"$T/a.json" && mv "$T/a.json" "$BOARD_HOME/alerts.json"
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import notify; print(",".join(sorted(notify.baseline())))' "$REPO/lib" >"$T/base"
case ",$(cat "$T/base")," in *,guard:*) bad "baseline skips guard:* alerts" "$(cat "$T/base")" ;; *) ok "baseline skips guard:* alerts" ;; esac
eq "guard alert still open after baseline" "$(alert guard:impersonation:mark:d1 .acked_at)" "null"
rm -f "$BOARD_HOME/alerts.json" "$BOARD_HOME/snapshot.json" "$BOARD_HOME/resources.json" "$BOARD_HOME/operator.json"
: >"$BOARD_CONFIG_DIR/fleet.yaml"

echo "statusline tap:"
TAP="$REPO/hooks/board-statusline-tap.sh"
unset BOARD_NOW_MS
rm -f "$BOARD_HOME/usage.json"
in='{"session_id":"s1","model":{"display_name":"M"},"rate_limits":{"five_hour":{"used_percentage":42.5,"resets_at":1794666000},"seven_day":{"used_percentage":7,"resets_at":1794819600000}}}'
printf '%s\n' "$in" >"$T/tap.in"
out="$(BOARD_STATUSLINE_NEXT="cat > '$T/next.in'; echo LINE-OUT; exit 7" "$TAP" <"$T/tap.in")"; rc=$?
for _ in $(seq 1 40); do [ -s "$BOARD_HOME/usage.json" ] && break; sleep 0.05; done  # written in the background
eq "tap: next command's output" "$out" "LINE-OUT"
eq "tap: next command's exit status" "$rc" "7"
if cmp -s "$T/tap.in" "$T/next.in"; then ok "tap: stdin passed byte-exact"; else bad "tap: stdin passed byte-exact"; fi
eq "tap: usage pct" "$(jq -r .five_hour.pct "$BOARD_HOME/usage.json")" "42.5"
eq "tap: resets_at seconds -> ms" "$(jq -r .five_hour.resets_at "$BOARD_HOME/usage.json")" "1794666000000"
eq "tap: resets_at ms kept" "$(jq -r .seven_day.resets_at "$BOARD_HOME/usage.json")" "1794819600000"
eq "tap: session_id" "$(jq -r .session_id "$BOARD_HOME/usage.json")" "s1"
eq "tap: usage.json is 0600" "$(stat -c %a "$BOARD_HOME/usage.json")" "600"
# The session meter: statusline/<sid>.json with only ctx %, cost, model and time.
eq "tap: meter model" "$(jq -r .model "$BOARD_HOME/statusline/s1.json" 2>/dev/null)" "M"
m_in='{"session_id":"s-meter","transcript_path":"/home/someone/.claude/projects/x/s-meter.jsonl","cwd":"/home/someone/private",
 "workspace":{"current_dir":"/home/someone/private"},"model":{"id":"model-id","display_name":"Model Large"},
 "cost":{"total_cost_usd":2.1034,"total_duration_ms":5000},"context_window":{"used_percentage":34.25,"context_window_size":200000}}'
printf '%s' "$m_in" | "$TAP"
for _ in $(seq 1 40); do [ -s "$BOARD_HOME/statusline/s-meter.json" ] && break; sleep 0.05; done
eq "tap: meter keys" "$(jq -r 'keys | join(",")' "$BOARD_HOME/statusline/s-meter.json")" "at,cost_usd,ctx_pct,model"
eq "tap: meter values" "$(jq -r '"\(.ctx_pct) \(.cost_usd) \(.model)"' "$BOARD_HOME/statusline/s-meter.json")" "34.3 2.1034 Model Large"
eq "tap: meter is 0600" "$(stat -c %a "$BOARD_HOME/statusline/s-meter.json")" "600"
grep -q "someone" "$BOARD_HOME/statusline/s-meter.json" && bad "tap: meter keeps no path" || ok "tap: meter keeps no path"
# No used_percentage: computed from current_usage / context_window_size.
printf '%s' '{"session_id":"s-meter2","context_window":{"context_window_size":200000,"current_usage":{"input_tokens":1000,"cache_creation_input_tokens":3000,"cache_read_input_tokens":46000}}}' | "$TAP"
for _ in $(seq 1 40); do [ -s "$BOARD_HOME/statusline/s-meter2.json" ] && break; sleep 0.05; done
eq "tap: meter pct from current_usage" "$(jq -r .ctx_pct "$BOARD_HOME/statusline/s-meter2.json")" "25"
printf '%s' '{"session_id":"../evil","model":{"display_name":"X"}}' | "$TAP"; sleep 0.3
if find "$BOARD_HOME" -name '*evil*' | grep -q .; then bad "tap: unsafe session_id ignored"; else ok "tap: unsafe session_id ignored"; fi
before="$(cat "$BOARD_HOME/usage.json")"
out="$(printf '{"session_id":"s2"}' | BOARD_STATUSLINE_NEXT='cat' "$TAP")"
sleep 0.3
eq "tap: no rate_limits -> passthrough" "$out" '{"session_id":"s2"}'
eq "tap: no rate_limits -> usage.json untouched" "$(cat "$BOARD_HOME/usage.json")" "$before"
rm -f "$BOARD_HOME/usage.json"
out="$("$TAP" <"$T/tap.in")"; rc=$?
eq "tap: no next -> prints nothing" "$out" ""
eq "tap: no next -> exit 0" "$rc" "0"
# Wait for the background write to finish (usage.json reappears) before looking for leftovers.
for _ in $(seq 1 60); do [ -s "$BOARD_HOME/usage.json" ] && break; sleep 0.05; done
sleep 0.05
if ls "$BOARD_HOME"/usage.json.tmp.* >/dev/null 2>&1; then bad "tap: no temp files left"; else ok "tap: no temp files left"; fi
# overhead: tap+true vs plain true, 20 runs each
# Best of 3 rounds, so a load spike from another process doesn't fail the check.
runs=20; over=""
for _ in 1 2 3; do
  s=$(date +%s%N); for _ in $(seq "$runs"); do /bin/sh -c true <"$T/tap.in"; done; base=$(( ($(date +%s%N) - s) / runs / 1000000 ))
  s=$(date +%s%N); for _ in $(seq "$runs"); do BOARD_STATUSLINE_NEXT=true "$TAP" <"$T/tap.in"; done; with=$(( ($(date +%s%N) - s) / runs / 1000000 ))
  o=$((with - base)); { [ -z "$over" ] || [ "$o" -lt "$over" ]; } && over=$o
  [ "$over" -lt 30 ] && break
done
if [ "$over" -lt 30 ]; then ok "tap overhead ${over}ms < 30ms"; else bad "tap overhead < 30ms" "${over}ms"; fi
[ "$VERBOSE" = 1 ] && echo "  (tap overhead ${over}ms)"

echo
echo "passed: $pass  failed: $fail"
[ "$fail" = 0 ]
