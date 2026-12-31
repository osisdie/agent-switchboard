# Contributing

Thanks for helping. Keep changes small and focused, and keep the repo generic.

## Before you commit

- Run `scripts/setup-dev.sh` once per clone. It enables the git hooks (gitleaks + banned terms).
- Create `tmp-local/banned-terms.txt` with the names that must never appear in the repo. See
  [Secrets & sanitization](README.md#secrets--sanitization).
- No company, product or person names, real hostnames, emails or machine paths. Use
  `example.com` and placeholders such as `API`, `WEB`, `<your id>`.
- Commit messages follow the conventional style (`feat:`, `fix:`, `docs:`, `chore:` …).

## Tests

`.github/workflows/ci.yml` is the list of record, so this file does not repeat it: the `tests`
job runs every suite, one step each (`tests/run.sh` and the other `tests/test_*.sh`, and the
`tests/test_*.py` suites); the `gitleaks`, `shellcheck` and `readme-sync` jobs run the rest. A new
suite gets its own step there.

Run the suites your change touches, each on its own:

```bash
export BOARD_HOME="$(mktemp -d)" ALERT_DESKTOP=0
tests/run.sh -v                    # the hook, collector and CLI
tests/test_serve.sh -v             # a shell suite
python3 tests/test_bgwork.py -v    # a Python suite
python3 scripts/check-readme-sync.py README.md README.zh-TW.md
```

Every suite CI runs, in CI's order (stops at the first failure, names it and exits non-zero;
each suite gets `/dev/null` as its stdin, so none can read the remaining command lines):

```bash
sed -n 's/^ *run: \(\(python3 \)\{0,1\}tests\/.*\)$/\1/p' .github/workflows/ci.yml |
  ( while read -r cmd; do sh -c "$cmd" </dev/null || { echo "FAILED: $cmd" >&2; exit 1; }; done )
```

- Keep `TMPDIR` short (for example a directory under `/tmp`): the tmux tests put sockets there,
  and a long socket path fails.
- Running the suites from an agent session (a Claude Code session or one of its teammates): the
  suites that answer decisions set the committee's test mode (`BOARD_COMMITTEE_TEST=1` with a
  registry of their own), since `board answer` and board-serve's answer route refuse a caller under
  an agent session. Test mode applies only to a board home under `/tmp/`, so keep `TMPDIR` there.
  For a page check that answers and does not set it yet, export `BOARD_COMMITTEE_TEST=1
  CLAUDE_SESSIONS_DIR=$(mktemp -d)` yourself.
- Some steps set an env var such as `ROLES_REQUIRE_CRYPTO=1` or `APIKEYS_REQUIRE_GITLEAKS=1`, so a
  missing dependency fails there instead of skipping those cases; see the step's `env:`.
- Page and site checks (`tests/test_page_*.py`, `tests/test_site.py`) need python playwright and
  skip without it. CI does not install it: the ones it lists (`test_page_bgwork.py`,
  `test_page_triage.py`) skip there, so run the page checks for the parts you change locally.

Shell scripts must pass `shellcheck -s bash` (CI checks the files listed in
`.github/workflows/ci.yml`; add new scripts to that list).

## Documentation

- When you change README.md, update README.zh-TW.md in the same PR, or say in the PR that it lags.
- If the translation lags, still mirror any added, removed or moved `##` / `###` heading in
  README.zh-TW.md (English text is fine for now). CI runs `scripts/check-readme-sync.py`, which
  fails when the heading count, order or inline code in headings differ.
- README.md is the source of truth.
