# agent-switchboard

[![ci](https://github.com/osisdie/agent-switchboard/actions/workflows/ci.yml/badge.svg)](https://github.com/osisdie/agent-switchboard/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![secret scanning: gitleaks](https://img.shields.io/badge/secret%20scanning-gitleaks-blue)](https://github.com/gitleaks/gitleaks)
[![shellcheck](https://img.shields.io/badge/shellcheck-checked-brightgreen)](https://www.shellcheck.net/)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue?logo=python&logoColor=white)](#quick-start)
[![Bash](https://img.shields.io/badge/shell-bash-4EAA25?logo=gnubash&logoColor=white)](bin/)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)
[![live demo](https://img.shields.io/badge/live%20demo-try%20it%20in%20the%20browser-orange)](https://osisdie.github.io/agent-switchboard/demo.html)

**文件：** [English](README.md) | 繁體中文

> 以英文版 [README.md](README.md) 為準；這份翻譯可能會落後。

替一整組長時間執行的 **Claude Code** session 準備的總機（switchboard）：用一個看板（**Agent Switchboard**）呈現誰在工作、誰卡住了，
以及哪些事正在等人類做決定。你可以直接在看板上回答，用手機也行。它也用 [🍅 番茄鐘](#-ai-focus-pomodoros)計算整組 session 的專注工作。可以先試試
[線上 demo](https://osisdie.github.io/agent-switchboard/demo.html)（只有範例資料，不會送出任何東西）。

同一個看板頁面可以走**兩種通道**：自架（`board-serve`，透過 Cloudflare Tunnel 並以 Cloudflare Access
把關，手機就連得到），以及 claude.ai Artifact。**建議兩者並用**。請見
[兩種通道](#two-channels-self-hosted-and-artifact-recommended-both)。

> 狀態：早期階段。資料契約在 [`docs/contract.md`](docs/contract.md)，其餘一切都以它為依據。

<a id="-ai-focus-pomodoros"></a>
## 🍅 AI 專注番茄鐘

一整組 AI session 一天到底完成了多少專注工作？看板用人類的番茄鐘來算。每個 session 和每個 teammate
工作時都各自計自己的番茄鐘：專注 25 分鐘算一個 🍅，多出來的接著算。**今日**把整組加起來，分開列出
session 和 teammate，把總時數換算成人的專注工時，並選出當天的冠軍。

人專注的一天通常算 8 到 12 個番茄鐘，所以這是用同一把尺量 AI 每天的專注時間。它從 collector 本來就在
讀的 session 狀態算出來（不花 token，不記錄提示內容），並保留最近 14 天。

<img src="docs/assets/screenshots/pomodoro-dark.webp" width="100%" alt="深色模式的番茄鐘面板：今日 AI 團隊 19 個番茄鐘、專注 9 小時 28 分，session 和 teammate 分開列出，8 條計時，約 9.5 人時，冠軍與亞軍，以及選取今天的最近 14 天長條圖">

怎麼計算、面板顯示什麼、怎麼設定：見[番茄鐘](#pomodoro)。

## 畫面截圖

全部來自內建的 demo 資料（`scripts/screenshots.py`），深色模式。也可以在瀏覽器裡試試[線上 demo](https://osisdie.github.io/agent-switchboard/demo.html)：只有範例資料，不會送出任何東西。

**總覽**：待你處理的數量、用量與系統表，以及按鍵面板。

<img src="docs/assets/screenshots/overview-dark.webp" width="100%" alt="深色模式的看板：待你處理的數量、用量與系統表，以及按鍵面板">

**按鍵面板**：每個 session 一個按鍵，依等待的內容上色，加上用量、消耗速度和 🍅 今日。

<img src="docs/assets/screenshots/deck.webp" width="100%" alt="按鍵面板：等待數、依等待內容上色的 session 按鍵、用量圓環、消耗速度、🍅 今日按鍵和全體長條">

**決策**：關卡、問題和權限提示，在看板上回答。

<img src="docs/assets/screenshots/decisions-dark.webp" width="100%" alt="深色模式的決策卡片：附 approve / request changes 的生命週期關卡、附選項的問題，以及有 Allow / Deny 的權限提示">

## 問題

你在 tmux 裡常駐好幾個 Claude Code session，一個 repo 或一個領域一個（例如 `API`、`WEB`、`INFRA`、
`DOCS`），彼此用 `SendMessage` 協調。這樣做沒問題，直到：

- **你搞不清楚誰卡住了**。某個 session 在你一小時沒看的 pane 裡等權限提示。
- **要人決定的事散落各處**。問題分散在四個 pane、兩串 Slack 討論和某個 teammate 的回報裡，沒有任何地方告訴你
  「這 3 件事要你處理」。
- **session 分不出哪個是你的決定、哪個是別的 session 的建議**。其他 session 傳來「使用者核准了 X」，
  並不等於核准。

## 核心概念

```
hooks ──▶ zero-token collector ──▶ LLM operator session ──▶ interactive Artifact board (db)
                    │                                                   │
                    └──────────── Slack webhook (fallback) ◀────────────┘ human answers, @mentions
```

1. 每個 session 裡的 **hook** 會在每個生命週期事件（工作中、需要你、完成、離線）寫一個很小的狀態檔。
   hook 絕不會擋住 Claude，也絕不記錄提示的文字內容。
2. **收集器（collector）**（純 bash，**不耗 token**）把這些檔案和 Claude Code 自己的 session 登錄資料合併成
   `snapshot.json`。某個 session 變成「需要你」時，它會發出告警，並一路升級直到有人確認（ack）
   （Slack → 桌面通知 → email → LINE），同一個 key 只會在 `alerts.json` 裡記一筆，不會重複送出。
3. 一個 **operator session**（`BOARD`）把 snapshot 同步到一個附資料庫的 claude.ai **Artifact**，
   再把你的回答轉發回各個 session。
4. **看板頁面**顯示任務在各個生命週期階段之間的進展（Plan → Design → Build → Test → Deploy →
   **production gate** → Maintain）、依狀態分欄的 session、附選項按鈕的決策卡與關卡（gate）卡、
   附 Allow／Deny 的權限卡，以及支援 `@CODE`、`@triage`（由 operator 挑 session）和 `@all` 的訊息列。

## 架構

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img alt="架構：在本機上，tmux 裡的 worker session 把生命週期事件送進 hooks/board-hook.sh，由它寫入 $BOARD_HOME；bin/board-collect（不耗 token）產生 snapshot.json，並呼叫 lib/notify.py 發送告警。operator session 跨越信任邊界把 snapshot 寫進 Artifact 看板，讀回人類的回答，再用 SendMessage 或受防護的 bin/board press 轉發。" src="docs/assets/architecture-light.svg" width="100%">
</picture>

<details>
<summary>圖的原始碼（mermaid）</summary>

```mermaid
flowchart LR
  subgraph host["Your machine (Linux / WSL2) — trust boundary"]
    direction LR
    W1["worker session API<br/>(tmux)"]
    W2["worker session WEB<br/>(tmux)"]
    H["hooks/board-hook.sh<br/>exit 0, never blocks"]
    S[("$BOARD_HOME<br/>state/ · decisions/ · events.jsonl")]
    C["bin/board-collect<br/>bash loop, 0 tokens"]
    SNAP[("snapshot.json")]
    OP["BOARD operator session<br/>(Claude Code + Remote Control)"]
    CLI["bin/board<br/>ask · press · mark · notify"]
  end
  subgraph cloud["claude.ai"]
    A["Artifact board<br/>db · user · room"]
  end
  SL["Slack webhook<br/>(send-only)"]
  HU(("Human"))

  W1 & W2 -- lifecycle events --> H --> S
  W1 & W2 -- "board ask" --> CLI --> S
  S --> C --> SNAP
  C -- needs-you / limit alerts --> SL --> HU
  SNAP -- Monitor --> OP
  OP -- write_db diff --> A
  HU -- answers, @mentions --> A
  A -- read_db every ~3 min --> OP
  OP -- "SendMessage [BOARD decision …]" --> W1
  OP -- "board press (guarded)" --> CLI
  CLI -- tmux send-keys --> W2
```

</details>

主要路徑：worker 遇到權限提示 → hook 寫入 `needs-you` → 收集器更新 snapshot（並通知 Slack）→
operator 把卡片寫到看板 → 你按下 **Allow** → operator 執行 `board press` → 只有兩道防護都通過，
按鍵才會送進那個 pane（見下文）。

<a id="quick-start"></a>

## 快速開始

**事前準備**

- 支援 **Remote Control**（`--remote-control`）的 Claude Code CLI，並登入一個可以發布 Artifact 的
  claude.ai 帳號
- `tmux`、`jq`、`curl`、`flock`（util-linux）、`column`（Debian／Ubuntu 上在 bsdextrautils），以及
  裝了 `pyyaml` 的 `python3` 3.9+；只有 tunnel 監聽器需要 `cryptography` 模組；`inotify-tools`
  可有可無（沒有的話，收集器每 5 秒輪詢一次）。`board doctor` 會檢查這些項目
- Linux 或 WSL2（macOS 未經測試）

**安裝**

```bash
git clone https://github.com/osisdie/agent-switchboard.git
cd agent-switchboard
scripts/install.sh --dry-run   # prints the planned actions and the settings.json diff; changes nothing
scripts/install.sh             # links bin/*, creates $BOARD_HOME, merges the hook, adds the statusline tap
scripts/setup-dev.sh           # only if you'll commit to this repo: pre-commit gitleaks + banned terms
```

`install.sh` 會先把 `~/.claude/settings.json` 備份成 `settings.json.bak-<date>`，接著：

- 為 **11 個事件**（`UserPromptSubmit`、`PreToolUse`、`PostToolUse`、`PostToolUseFailure`、
  `PermissionRequest`、`Notification`、`Stop`、`StopFailure`、`SubagentStop`、`SessionStart`、`SessionEnd`）加上
  `hooks/board-hook.sh`，原有的 hook 全部保留；
- 用用量計的 tap 包住你的 `statusLine` 指令（見[用量計](#usage-meter-see-the-limit-coming)），
  原本的 `statusLine` 存到 `$BOARD_HOME/statusline.prev.json`；
- 把 `bin/` 裡的每個指令（`board`、`board-collect`、`board-notify`、`board-serve` 和 `fleet-up`）
  連結到 `~/.local/bin`。

重複執行不會有任何變動。`scripts/install.sh --uninstall` 會移除 hook 項目、還原你的 `statusLine`，
並移除這些符號連結。加上 `--tab-bell` 還會讓需要你處理的 session 的終端機分頁響鈴（見
[分頁鈴聲](#tab-bell-light-up-the-tab-that-needs-you)）。

**設定**放在 `$BOARD_CONFIG_DIR`（預設：repo 裡有 `tmp-local/` 就用它，否則用
`~/.config/agent-switchboard`）：

- `fleet.yaml`：從 `fleet.example.yaml` 開始改。

  | Key | 預設值 | 說明 |
  |---|---|---|
  | `sessions[]` | 不適用 | `code`（tmux session 名稱）、`cwd`、`autostart`、`resume_name`、`resume`、`initial_prompt`、`extra_args`、`aliases` |
  | `sessions[].resume` | `true` | `false` = 一律開**全新**的 session，忽略 `resume_name`（不用 `claude -r`） |
  | `sessions[].initial_prompt` | 無 | 第一個提示；只要 session 是**全新**啟動（`resume: false`、沒有 `resume_name`，或 resume 失敗後退回），就當作參數傳入。resume 成功時不會送出 |
  | `approvers` | `[]` | 可以回答決策（因此也可以允許／拒絕權限提示）的看板使用者 ID。**空的 = 所有回答都被拒絕**（fail closed：`board answer` 以 exit 4 結束，決策維持 pending） |
  | `release_managers` | `[]` | 可以回答 production 決策（`gate` 或 `stage` 為 `production`）的使用者 ID。空的就退回用 `approvers`。**兩者都空 = production 一律拒絕** |
  | `poll_interval` | `3` | 每次重建 snapshot 之間的秒數 |
  | `decision_timeout_hours` | `24` | pending 超過這個時數的決策會變成 `timeout` |
  | `resume_fallback_seconds` | `15` | `claude -r NAME` 在這麼短的時間內就結束時，`fleet-up` 才改開全新的 session |
  | `alerting` | 內建 | 路由、勿擾時段、重送、升級、用量門檻；見[告警與升級](#alerting--escalation)（也可以放在 `alerting.yaml`） |
  | `remote_url_prefix` | `https://claude.ai/code/` | 每個 session 的 Remote Control 連結前綴 |
  | `serve.enabled`、`serve.port` | `false`、`39410` | 自架看板：由 `fleet-up` 啟動 `board-serve`；本機監聽器（身分為 `local`） |
  | `serve.tunnel.*` | 關閉 | `enabled`、`port`（port + 1）、`hostname`、`team_domain`、`aud`：cloudflared 指向的監聽器；身分 = 經過驗證的 Cloudflare Access token 裡的 email |
  | `press.prompt_regex`、`press.question_regex`、`press.free_text_label`、`press.tabbar_regex`、`press.review_regex`、`press.submit_label`、`press.next_key`、`press.focus_regex`、`press.lines`、`press.allow_keys`、`press.deny_keys`、`press.scrollback_lines`、`press.turn_regex` | 見範例 | `board press` 用的畫面檢查與按鍵（`question_regex`：AskUserQuestion 選單；`tabbar_regex`、`review_regex`、`submit_label`：多題表單；`next_key`（Right 或 Tab）：離開複選題；`scrollback_lines`（200，0 = 關閉）、`turn_regex`：比 pane 還高的截短問題，到哪裡找它的開頭） |

- `.env`：告警管道（Slack、email、LINE、SNS、webhook，全部選用，見
  [告警與升級](#alerting--escalation)）。從 `.env.example` 開始改。

**執行**

```bash
board doctor    # checks dependencies and the installation
fleet-up        # idempotent: creates missing tmux sessions with Remote Control, starts the collector
```

接著打開 `BOARD` session，把 `prompts/board-operator.md` 交給它。第一次執行時，它會用
`artifact/board.html` 發布看板，並把連結給你。

**在手機上開啟看板**（自架通道；詳見
[兩種通道](#two-channels-self-hosted-and-artifact-recommended-both)）：

```bash
pip install cryptography          # or your distro's python3-cryptography: verifies Access tokens
cloudflared tunnel login          # once, for your Cloudflare zone
cloudflared tunnel create board   # a tunnel used only for the board
scripts/expose-cloudflare.sh --hostname board.example.com --tunnel board            # dry run: prints every step
```

1. 在 Cloudflare Zero Trust 為 `board.example.com`（整個主機）建立一個 **self-hosted Access
   application**，並加上允許核准者 email 的 Allow 原則。One-time PIN 不需要身分提供者（IdP）也能用。
   複製它的 **AUD tag**。
2. 加進 `fleet.yaml`，然後執行 `fleet-up`（或 `bin/board-serve`）：
   ```yaml
   approvers: [local, you@example.com]   # "local" = anything on this machine (single-user hosts only)
   serve:
     enabled: true
     port: 39410                         # local listener: http://127.0.0.1:39410
     tunnel:
       enabled: true
       port: 39411                       # what cloudflared points at
       hostname: board.example.com
       team_domain: yourteam.cloudflareaccess.com
       aud: <AUD tag>
   ```
3. `scripts/expose-cloudflare.sh --hostname board.example.com --tunnel board --apply --access-checked`
   會寫一份它自己專用的 cloudflared 設定檔，並設定 DNS 路由。接著執行
   `cloudflared tunnel --config ~/.cloudflared/agent-switchboard-board.yml run board`。
4. 在手機上打開 `https://board.example.com`，用 email 收到的驗證碼登入。
5. 選用：在 `fleet.yaml` 設定 `board_url: https://board.example.com`（或在 `.env` 設定
   `BOARD_PUBLIC_URL`）。之後每則告警都會附上像 `https://board.example.com/?d=<decision id>` 這樣的連結：
   在手機上點下去，通過 Access 登入後，就會打開看板並直接顯示那個決策，馬上可以回答。用量與上限告警則連到
   看板首頁。`board doctor` 會檢查這個網址（只接受 https，不能有 query 或 fragment）；沒設定的話，
   告警就不帶看板連結。

**建議：在全新、context 小的 session 裡執行 operator**。operator 每隔幾分鐘醒來一次，**每次
tick 都會重新讀取整個 context**，所以對話拖得越長，每次 tick 就越貴。比較好的做法是讓 `BOARD`
每次都全新啟動，從持久化的狀態重建。提示檔、`board snapshot`／`board decisions` 和看板資料庫裡已經有它需要的一切：

```yaml
sessions:
  - code: BOARD
    cwd: ~/agent-switchboard
    autostart: true
    resume: false               # always a new session, no old context
    initial_prompt: "Read prompts/board-operator.md and follow it. ARTIFACT_URL=https://claude.ai/…"
```

重新啟動它（例如每天一次，或 `/compact` 已經沒什麼幫助時）只需要花一次追進度的成本，而 operator
提示正是為此而寫（第 0 節「Fresh-session start」）。worker session 則維持 `resume: true`，因為它們的對話
*就是*它們的工作內容。

**自動啟動**（選用）。詳見 [`autostart/README.md`](autostart/README.md)：

- **有 systemd 的 Linux／WSL**：把 `claude-fleet.service` 複製到 `~/.config/systemd/user/`，然後執行
  `systemctl --user enable --now claude-fleet.service`。在 WSL 中，要在 `/etc/wsl.conf` 的 `[boot]`
  底下設定 `systemd=true`。
- **Windows（WSL）：**`windows-task.ps1 -Distro <name>` 會註冊一個每位使用者各自的登入工作
  （`claude-fleet`），以隱藏視窗在該 distro 裡執行 `fleet-up`。如果工作結束後 WSL 會把 distro 關掉，
  就加上 `-KeepAlive`；要移除則用 `-Unregister`。

預設只有 `BOARD` 會自動啟動，其他 session 都列為 `autostart: false`。

**Worker session**：把 [`snippets/worker-protocol.md`](snippets/worker-protocol.md) 貼進你的全域或
專案 `CLAUDE.md`，讓 worker 知道怎麼向看板發問，以及怎麼看待看板的回答。

## 看板如何運作

看板**沿著一套 agent-ready 的 SDLC 追蹤任務**。每個階段都會 commit 一份產出物，並停在一個指名的
人類關卡（gate），而看板就是回答這些關卡的地方。在底層，它也追蹤 session 狀態、權限提示和訊息。

### 生命週期與關卡

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/lifecycle-gates-dark.svg">
  <img alt="生命週期與關卡：Plan（intent.md，負責人核准）→ Design（選用，spec.md，負責人簽核；簡單的修正可略過設計）→ Build（plan.md + 程式碼，工程師／技術主管）→ Test（evals/，程式碼負責人審查）→ Deploy（review-findings.md，程式碼負責人）→ production gate：agent 在此停下，由 release manager 授權 → Maintain（新的 intent.md，服務負責人分類處理）→ 回到 Plan。要求修改會讓任務留在同一個階段；每個階段都讀取上一個階段的最後一個 commit；每次核准都記錄在核准紀錄裡。" src="docs/assets/lifecycle-gates-light.svg" width="100%">
</picture>

<details>
<summary>圖的原始碼（mermaid）</summary>

```mermaid
flowchart LR
  P["1 · Plan<br/>intent.md<br/><i>questions first</i>"] -->|"gate: owner approves"| D
  P -.->|"simple fix: skip design<br/>(owner confirms)"| B
  D["2 · Design<br/>spec.md"] -->|"gate: owner signs off"| B
  B["3 · Build<br/>plan.md + code"] -->|"gate: engineer / tech lead"| T
  T["4 · Test<br/>evals/"] -->|"gate: code owner reviews results"| R
  R["5 · Deploy<br/>review-findings.md<br/>merge · staging · smoke"] -->|"gate: code owner"| G
  G{{"⛔ Production gate<br/>agent STOPS here"}} -->|"release manager authorizes"| M
  M["6 · Maintain<br/>new intent.md"] -->|"gate: service owner triages"| P
  P -. request changes .-> P
  D -. request changes .-> D
  B -. request changes .-> B
  T -. request changes .-> T
  R -. request changes .-> R
```

</details>

| 階段 | 產出物（已 commit） | 人類關卡 |
|---|---|---|
| Plan | `intent.md`：agent 先在檔案裡用選擇題的形式提問 | 負責人核准計畫 |
| Design | `spec.md`，只在需要時才寫（簡單的修正可略過） | 負責人簽核 |
| Build | `plan.md` + 程式碼 | 工程師／技術主管 |
| Test | `evals/`（測試與評估結果） | 程式碼負責人審查結果 |
| Deploy | `review-findings.md` | 程式碼負責人 |
| **Production gate** | 不適用 | **由 release manager 授權；agent 在此停下** |
| Maintain | 新的 `intent.md` | 服務負責人分類處理 |

- **每個階段都讀取上一個階段的最後一個 commit**。沒有任何東西是憑記憶或從未 commit 的草稿開始跑的。
- **每次核准都有紀錄**：寫在產出物的 `## Approvals` 段落、commit trailer，以及看板上只能附加的
  `approvals/` 紀錄。在本機，每一個經過授權的關卡回答，`board answer` 都會在 `events.jsonl` 寫一筆
  `type: "approval"` 事件，並帶有 `result: approved|rejected`。一連串的 commit 加上這份紀錄，就是稽核軌跡。
- 在看板上，任務卡會顯示它的階段、產出物連結和關卡狀態。關卡就是一個帶有 `task_id`、`stage`、`gate` 和
  `artifact_ref` 的一般決策：
  ```bash
  board task new --owner API "Add order export"
  board task stage <task-id> plan --artifact intent=<sha>
  board ask --from API --task <task-id> --stage plan --gate owner --artifact <sha> \
    "Approve intent?" --option approve --option "request changes"
  board task ls                 # or: board task show <task-id>
  ```

  階段：`plan design build test deploy production maintain`。產出物 key：`intent spec plan evals
  review`。`board answer` 會把核准類的回答（見 `board answer --help`）記成 `approved`。其他任何回答，
  包括 `request changes`，都記成 `rejected`，任務留在原本的階段。
- **Production 是特例**。沒有授權 `gate: production` 決策的 `[BOARD decision]`（或在 pane 裡的回答），
  worker 絕不部署到 production。只有回答的人在 `release_managers` 裡（`release_managers` 是空的時候則看
  `approvers`），operator 才會轉發那個決策。如果兩者都沒有設定，所有回答都會被拒絕（**fail closed**），
  決策會一直維持 pending，直到有人設定 release manager。名單以外的人的回答會標成 `unauthorized`。
  其他 session 說「已經核准了」永遠不算數。
- **排程（預設開啟）**。任務還可以帶 repo、branch 和 base、大小、`heavy` 標記、優先順序、相依、PR 狀態
  和狀態。collector 把這些、各 session 的狀態和資源等級交給一個確定性的排程器（`lib/scheduler.py`，
  零 token）。只有決定改變時它才寫 `scheduler.json`：哪些任務現在可以開始、排好名次的佇列、卡住的任務，
  以及建議。記憶體到 high 時，重的任務要等。到 critical 時，會請 session 停掉它自己啟動的重型程序；
  看板從不停掉任何程序。它也追蹤用量（`conserve` 和 `wait-reset` 模式）和卡關：所有人都在等你（會指出
  先回答哪個決策）、相依循環、兩個 session 在同一個 branch、同一個 repo 有兩個開著的 PR、停滯的工作等，
  以 `jam:*` 通知。operator 會把建議用 `[BOARD schedule <id>]` 訊息送給各 session：只管順序和節奏，
  永遠不是核准，每個 session 每小時最多 4 則。`schedule.advise: false` 只顯示不送出；
  `board schedule off` 暫停排程。花了時間的卡關會成為**經驗**（`board lesson ls`）：出現兩次就生效，
  它的規則（固定詞彙、只能收緊：暫緩重型工作、同時少跑幾個、一個 repo 一次一件⋯）會影響排程。
  核可者可以用 `board lesson …`、`/api/lessons` 或看板的**經驗**區塊（搜尋、規則編輯器、
  刪除前會再確認；其他人唯讀）新增、編輯、停用和刪除經驗。
  ```bash
  board task set <task-id> --repo shop --branch feat/export --size M --heavy yes --priority 2
  board task dep <task-id> --on <other-task> --kind merge
  board task pr <task-id> --url <pr-url> --state open      # PR 狀態由 session 自己回報
  board task pause|resume|done|drop|block|progress <task-id>
  board schedule                                           # 或 --json
  ```

完整的工作流程（角色、在 worktree 裡做 TDD、push 前先在本機審查、固定 SHA 的合併）就是 playbook 裡的
[`delivery-harness`](playbook/delivery-harness/SKILL.md) skill。

### 這週先拿一個低風險服務試試

- [ ] **挑一個低風險的服務**，不要挑最關鍵的那個。內部工具或文件網站最理想。
- [ ] **加上規則**。安裝 [`delivery-harness`](playbook/delivery-harness/SKILL.md) skill，並填好它的
      「Configure once」表格。
- [ ] **把 intent 寫成檔案**。第一個任務從 `intent.md` 開始，讓 agent 在那裡提問。
- [ ] **用 CLAUDE.md + hook，讓規則不只存在 wiki 裡**。把
      [`snippets/worker-protocol.md`](snippets/worker-protocol.md) 貼進 `CLAUDE.md`，並執行
      `scripts/install.sh` 安裝 hook。
- [ ] **指定 release manager**。在第一個任務走到 production gate 之前，把他們的使用者 ID 寫進
      `fleet.yaml` 的 `release_managers`。

### Session 狀態

| 欄 | 說明 | 由誰設定 |
|---|---|---|
| **Needs you** ★ | 有權限提示待處理，或有未決的決策 | `PermissionRequest`、Notification `permission_prompt` |
| **Working** | session 正在執行工具或思考 | `UserPromptSubmit`、`Pre/PostToolUse` |
| **Done / idle** | 這一輪已結束，等待輸入 | `Stop`、Notification `idle_prompt` |
| **Offline** | 列在 `fleet.yaml` 裡但沒有在執行 | 收集器（沒有存活的行程） |

每張卡片顯示 session 的代號和狀態、Claude Code 寫在 pane 標題裡的工作標題、`repo · branch`（git
toplevel 的名稱和目前的分支，絕不顯示路徑），以及它現在在做什麼：「Running Bash: npm test」、
「Waiting: permission for Edit」、「Idle since 14:05」。點一下或按 Enter 會展開詳細資料：完整標題、
它在等的決策（各自連到決策卡）、執行中的工具呼叫、tmux 目標和 Remote Control 連結。展開的卡片在
即時更新時會保持展開。

這些內容一律視為不可信的文字：移除控制字元、路徑只留最後一段、過長的文字會截斷。工具呼叫的摘要
可能含有指令內容，所以只出現在自架看板上；Artifact 看板只會拿到標題和 `repo · branch`。

在自架看板上，卡片還會顯示：在目前狀態待了多久、等你處理的決策與問題數量徽章、它的 teammate（各自
pane 標題裡的任務、執行中或閒置、記憶體用量）、已用的 context 與目前花費（來自 statusline tap），
以及分支相對 `origin/<預設分支>` 的領先／落後數和最新 commit 標題。展開的卡片分成「在做什麼」、
「最近」（最近 8 個完成的工具呼叫，含耗時與成功／失敗）、Teammate、用量、分支、待處理和位置。
「在做什麼」會引用 session 最後一則訊息和最後一個指示的第一行，從 transcript 結尾讀取並經過機密
防護。這兩項**只給核可者**看：其他人只會看到一行說明；它們也絕不會鏡像到 Artifact 或放進告警。
在 `fleet.yaml` 設 `cards: {show_prompt: false}` 可以關掉指示那一行。

<a id="tab-bell-light-up-the-tab-that-needs-you"></a>
### 分頁鈴聲：讓需要你的分頁亮起來

每個 session 各開在一個終端機分頁時，`scripts/install.sh --tab-bell` 會讓需要你處理的 session 的分頁
出現鈴鐺圖示（工作列也會閃），你在別的分頁做事也看得到。它會把 `hooks/tab-bell.sh` 加成
`Notification` hook，對應四個 matcher：`permission_prompt`、`elicitation_dialog`、
`elicitation_url_dialog` 和 `agent_needs_input`。這個 hook 只對 tmux pane 的 tty 寫一個 BEL（不在
tmux 裡時，有控制終端機才寫到控制終端機），不輸出任何東西，一律 exit 0。

Claude Code 本身也能響終端機鈴聲（`/config` 的通知管道 `terminal_bell`，也就是
`preferredNotifChannel` 設定），但那會套用到它所有的通知。這個 hook 依 matcher 響鈴，所以
`idle_prompt` 保持安靜：否則每一輪結束都會響。

看不看得到，取決於這個 repo 以外的兩個設定：

- tmux：確認 `bell-action` 是 `any`（tmux 的預設值；有些設定檔會改成 `none` 或 `current`），
  `visual-bell` 是 `off`（或 `both`）：`visual-bell on` 只會顯示一行訊息，不會把 BEL 傳出去。
  執行中的 tmux server 不是這些值時，`install.sh --tab-bell` 會提醒你。

  ```bash
  tmux set -g bell-action any; tmux set -g visual-bell off   # and the same lines in ~/.tmux.conf
  ```

- 終端機：Windows Terminal 在它的 settings.json 的 `profiles.defaults` 底下加上
  `"bellStyle": ["window", "taskbar"]`（分頁出現鈴鐺圖示、工作列閃爍，沒有聲音）。其他終端機
  請查它們的鈴聲設定（視覺鈴聲、分頁上的鈴聲或活動標記）。

要關掉某個 session 的鈴聲，在它的環境變數設 `BOARD_TAB_BELL=0`（`off`、`false`、`no` 也可以）；設
`BOARD_TAB_BELL=tmux` 則只透過 tmux 響鈴。要移除，執行 `scripts/install.sh --uninstall`，或手動從
`~/.claude/settings.json` 刪掉執行 `hooks/tab-bell.sh` 的那四個 `Notification` 項目。

### 決策

- **關卡**。階段關卡是一個連結到任務、階段和產出物的問題型決策（見上文）。回答就是選項的文字：
  `approve` 讓任務進入下一個階段，`request changes` 則讓它留在同一個階段修改。
- **問題**。worker 執行 `board ask --from API "Ship behind a flag?" --option yes --option no`，
  同時也在自己的 pane 裡發問。你可以在看板或 pane 上回答，先回答的算數。operator 會把看板上的回答以
  `[BOARD decision <id>] <answer> (by owner on board)` 的格式轉發。如果是在 pane（或另一個 session）
  裡回答的，worker 會用 `board resolve <id> --from API --in-pane` 關閉卡片（狀態 `answered_in_pane`）。
  如果它忘了，當那個 session 在提問之後收到新的指示並完成一輪，卡片會顯示「可能已在 session 中回答」，
  核可者可以按 **標記為已在 session 中回答** 關閉（會先要求確認，不會傳送任何內容給 session）。這種
  卡片會淡化顯示並排到清單最後。卡片絕不會被自動關閉。提問的 session 沒有在執行時（離線，或沒有任何
  session 以這個代號執行），卡片會註明：在看板上的回答會先保留，等那個 session 再次執行之後，由 operator 轉發。
- **由 session 結案的提示**。權限提示或 pane 問題結束時，session 自己會回報（`PostToolUse`／
  `PostToolUseFailure`），看板就照這個回報更新：session 收到的正好是看板的回答時，決策顯示**已送達**
  （按鍵停在 Submit、後來有人在 pane 裡送出表單也一樣，顯示「已送達（在 session 中完成）」），否則顯示
  **已在 session 中回答**（只有確定 session 收到的是別的回答時，才會註明「看板的回答沒有用上」）。hook
  只記錄選項編號和自由文字的帶金鑰雜湊（每個安裝各自一把金鑰，放在 `$BOARD_HOME/secrets/`），絕不記錄回答內容
  （docs/contract.md，「Session outcomes」）。
- **權限提示**。卡片會顯示工具名稱，以及其輸入內容的摘要（最多 200 個字元），讓你知道自己允許的是什麼。
  摘要裡看起來像 token 的值會被替換成 `[REDACTED]`。按下 **Allow** 或 **Deny** 後，operator 會執行
  `board answer <id> --answer-file <file> --by <you>`（檔案內容是 `allow` 或 `deny`），接著執行 `board press <CODE> allow|deny --expect <tool_use_id>`。
  只有**每一項檢查**都通過，才會透過 `tmux send-keys` 送出按鍵：
  1. **已授權**（否則 exit 4）。必須有核准者以相同動作執行過 `board answer` 並留下紀錄。沒有核准者就不會送出按鍵。
  2. **同一個提示**（否則 exit 3）。hook 的狀態檔仍顯示同一個待處理的 `tool_use_id`，以及同一個
     `summary_sha256`（完整輸入的雜湊值）。如果已經有人在 pane 裡回答過，或是被新的提示取代，這兩個值就會不同。
  3. **提示在畫面上**（否則 exit 3；完全看不到提示時是 exit 7，見下方「畫面捲動時」）。`tmux capture-pane` 顯示 pane 的最後幾行確實是權限提示，而且摘要的
     開頭就在畫面上。比對樣式和按鍵都可以設定（`fleet.yaml` 的 `press:`），因為提示的 UI 會隨 Claude Code
     版本改變。
  4. **完整輸入可見**（否則 exit 4）。如果輸入比摘要長（`summary_truncated`），你就無法在看板上看清楚
     自己要允許的內容。頁面不提供一鍵 Allow（「請到 session 的 pane 回答」），`board press` 也會拒絕。
     只有在 pane 裡讀過完整輸入的人，才可以加上 `--allow-truncated`。operator 絕不會這麼做。

  畫面檢查失敗時，不會送出任何按鍵，卡片會變成 **stale**（「請到 session 裡處理」）。如果 hook 無法判斷
  某個提示屬於哪一次工具呼叫（`ambiguous`），就完全不建立卡片。每一次按鍵嘗試都會記錄到 `events.jsonl`。

  **畫面捲動時**。提示開著的時候若有新訊息進來，Claude Code 的 TUI 可能停在往上捲的位置，最後幾行顯示
  「4 new messages (ctrl+End) ↓」而不是提示。如果最後 2 個非空白行之一整行符合 `press.scrolled_regex`
  （預設 `^[[:space:]]*[0-9]+ new messages? .*ctrl\+End.*$`；session 自己寫出的文字，例如「3 new messages for you」或「see below ↓」，永遠不會符合），
  而且 pane 執行的是 Claude Code（`press.tui_command_regex`，預設 `^(claude(\.exe)?|node|[0-9]+(\.[0-9]+){2})$`：`claude`、`claude.exe`、`node`，或像 `2.1.3` 這樣的版本號，也就是原生安裝程式的執行檔），`board press` 會送出
  一次 `press.scroll_key`（`C-End`，只會捲到最底，在 Claude Code 的 TUI 裡絕不會送出任何內容），再用新的
  畫面跑完所有檢查。如果這樣
  仍看不到提示，而 hook 狀態仍顯示同一個提示在等待，就以 exit 7 結束：只送出了那一個鍵，決策會回到
  **pending** 並附上說明，你可以在看板上再回答一次。只有捲動提示那一行仍在畫面上時，說明才會寫「已捲動」；
  否則會寫畫面上看不到這個提示（可能捲動、被蓋住或尚未重繪：hook 可能比 TUI 先回報提示）。同一張卡片連續
  第 2 次這樣按不下去之後，卡片不再把「再試一次」放在最前面：改成顯示 **請在 session 中回答** 和該 session 的
  tmux 位置，問題卡片並提供 **標記為已在 session 中回答**（在那之前卡片維持 pending）。只有 session 已經往下走了，決策才會變成 stale。提示
  仍在等待、但決策已經 stale 的 session 卡片，會顯示「請在 session 中回答」，而不是指向失效卡片的連結。
  在「最近的決策」裡，已記錄但從未送達的回答（按鍵被拒、做到一半、session 已經往下走）會有紅色的
  「未送達」標籤，並寫成「未送達：<原因> → <回答>」，不會看起來像已轉達。

  **坦白說風險**：這是畫面自動化。這些防護讓按錯鍵的機率很低，但不是不可能：提示可能在檢查和按鍵之間改變，
  未來的 UI 也可能長得像舊的樣式。Allow 只用在你不看 pane 也會核准的動作上。如果你的環境不能接受這種風險，
  就把它關掉。
- **pane 裡的問題（AskUserQuestion）**：session 用 Claude Code 的提問選單問你時，卡片會寫「`<CODE>` asks:」
  加上問題，每個選項一個按鈕（標籤與說明），還有一個 **Type something** 欄位，不再是沒有意義的 Allow/Deny。
  hook 會保留問題與選項（遮蔽機密、截短：問題 300、標籤 80、說明 160 字元）。問題被截短時會照存下的內容顯示並標上
  **（已截短）**；只要每個選項標籤都完整，按鈕仍然可用，按下時會檢查畫面上的問題開頭和每一個標籤。
  問題比 pane 還高時，開頭已經在畫面上方：這時會到最後 `press.scrollback_lines` 行捲動紀錄裡找（預設 200；0 = 關閉），
  以最後一次出現的位置為準，之後要依序看到每一個標籤、選單的頁尾要在畫面最底，而且中間不能有別的回合
  （`press.turn_regex`：Claude 的「●」／「⏺」項目符號或「❯」提示；選單裡被選取的「❯ 2.」那一列不算）。
  按鍵仍然要等可見畫面上的檢查全部通過才會送出。只有一題且是單選時，點按鈕會執行
  `board answer`（把標籤對應到選項編號）和 `board press <CODE> answer --expect <tool_use_id>`，檢查與
  permission 按鍵相同：核准者的回答、同一個 pending `tool_use_id` 與雜湊、畫面上有選單
  （`press.question_regex`）而且看得到問題開頭（或每一個選項標籤）。選項會送出它的數字鍵，立即選定。
  自由文字（一行、≤200 字元）會先選 **Type something**，用 `send-keys -l` 原樣輸入，只有選單上被選取的 **Type something**
  那一列（`press.free_text_label`）出現這段文字才按 Enter。送出部分按鍵後檢查失敗，就不按 Enter，卡片會請你到 session
  裡完成（exit 5）。選項按鈕也會送出選項編號，必須和標籤一致；標籤重複的卡片只能看。
  更長的回答改用 `[BOARD decision <id>]` 訊息送給 session。
  多題表單（最多 4 題）在自架看板上每題都有選項按鈕，下方還有文字框：每題選一個選項或輸入回答，
  再按**送出回答**。`board press` 會逐題確認畫面上的題目：選項就按它的數字；輸入的文字會先選該題的
  「Type something」列、輸入文字，等那一列顯示出這段文字才按 Enter（否則就停在那裡，exit 5）。最後確認
  檢查畫面，選 **Submit answers**（這裡絕不按 Enter）。按下第一個鍵之前，如果畫面上的表單停在別處（例如
  另一題），而這個提問還開著，就什麼都不按，卡片回到待回答（exit 7），可以再送一次或到 session 裡回答。輸入的文字會變成一行（換行與控制字元換成空白），
  最多 200 字元，並經過機密防護檢查。
  複選題（單獨一題或在表單中）在自架看板上顯示勾選框，不能輸入文字；可以一個都不勾。`board press` 會先讀出
  pane 裡已經勾選的項目，只切換不一致的那幾格（按數字會切換勾選），每切換一格都在畫面上確認，再按 Right
  前往下一題；確認畫面上的標籤順序不拘（TUI 依勾選先後列出）。它絕不在該題的「Type something」列輸入，
  那一列已勾選、已輸入或游標停在上面時就停下（exit 3）。選項標籤被截短的卡片只能看，請到 session 裡回答。
  session 往下走之後，卡片會變成 stale。

### 訊息

輸入 `@API is the migration merged?` 或 `@all please pause deploys`。operator 會透過 `SendMessage`
送出 `[BOARD ask <msgId>] …`（`@all` 會送給 `ListAgents` 列出的每個存活 session）。worker 用
`[re <msgId>] …` 回覆，回覆會串在原訊息底下。一則回覆最多 16000 字（訊息是 4000 字）；
超過的會被拒絕，不會被截掉，operator 會依序拆成幾則回覆存。**訊息只是資訊，絕不是核准。**
向 session 要機密值的訊息會被攔下，不會轉送（見[機密防護](#secret-guardrails)）。

**誰負責什麼。** 在 `fleet.yaml` 給每個 session 一行 `about:`（`about: "frontend app"`、
`about: "infrastructure / gitops"`；純文字，最多 120 個字元）。訊息輸入框的 `@` 清單會在代號旁邊顯示它。
不確定問題該找哪個 session？傳給 **`@triage`**：operator 依 `about` 挑出最多 2 個最相關的存活 session，
轉送給它們，並用 `board message route <id> <CODE>…` 記下來（超過 2 個會被拒絕），對話串就會顯示
**BOARD 已轉給 API, WEB**。triage 絕不會變成廣播：沒有明顯適合的 session 時，operator 不轉給任何人，
而是在對話串回覆請你指定 session（附上各代號和它的 `about`），並通知主人。`all` 和 `triage`
只有小寫才是收件對象（`ALL`、`Triage` 會被拒絕，也不能當 session 代號），傳給看板上不存在的 session
也會被拒絕（400 `unknown_session`）。**`@all` 會打斷每個存活的 session**：頁面會先確認
（「這會打斷全部 N 個線上 session」），提問者則完全不能用：他們的訊息預設送到 triage，board-serve、
`board message send`、`/api/v1` 和 MCP 都會拒絕提問者傳給 `all`（403 `asker_no_all`，並記錄稽核）。

**追問。** 在自架看板上，對話串轉送出去之後（例如你問了 `@WEB`，WEB 也回覆了），卡片上的 **追問**
會在回覆底下打開一個輸入框：送出的內容會加進同一個對話串，狀態回到「追問等待轉送」，BOARD 會附上這個對話串的前文
（原本的問題和最近一則回覆），用同一個 `[re <msgId>]` 轉給同一批 session，session 就回在同一個對話串。
只有寄件人可以追問（提問者只能追問自己的對話串，API key 只能透過 `/api/v1` 或 MCP `follow_up_message`
追問自己開的對話串，其他對話串由核准者追問）；頁面上最多 16000 字（`/api/v1` 和 MCP 和一般訊息一樣最多 4000 字）；索取機密的追問會被拒絕；上一則追問還在等
BOARD 轉送時，要等轉送後才能再追問；主人開著勿擾或不在時，提問者的追問和新訊息一樣會被自動婉拒（這段期間每個對話串只收一則被婉拒的追問）。
本機提問者窗口回答的對話串目前還不能追問。在終端機可以用 `board message followup <msgId>`（只限主人）。詳見
[docs/contract.md 的「Thread follow-ups」](docs/contract.md#thread-follow-ups)。

**圖片。** 在自架看板上，訊息輸入框的 **📎 附加圖片**（或直接貼上、拖放）可以替一則訊息附上最多 4 張圖片
（PNG、JPEG、GIF 或 WebP，每張最多 5 MB）；對話串只以標籤顯示檔名和大小，不顯示預覽。board-serve
依檔案內容判斷類型，把圖片存在 `$BOARD_HOME/uploads/`（0600，檔名由伺服器產生；沒送出的圖片一小時後刪除，
所有圖片兩週後刪除，board-serve 每小時檢查一次；按 ✕ 會立刻刪除沒送出的圖片；每人有儲存上限，提問者的較小）。轉送的訊息會列出圖片的路徑，session 用自己的檔案工具開啟；CLI 用
`board message send --attach IMAGE`。本機提問者窗口只會被告知訊息附有圖片（它不能讀 repo 以外的檔案），
圖片重要時會請主人轉給 session。詳見
[docs/contract.md 的「Message attachments」](docs/contract.md#message-attachments)。

這一區只顯示最近有動靜的 5 則對話（有新回覆的對話會再回到上面）。被攔下的訊息，以及有你還沒標為已讀的回覆的對話，
會固定在最上面；**標為已讀** 會記在你的瀏覽器裡。**歷史（N 則較舊）** 打開其餘的對話，一次 20 則（**載入更多**），
可依 session 篩選、也可搜尋。長的訊息和回覆只顯示前 4 行（**顯示更多**），每則對話顯示最新的 3 則回覆。自架看板的狀態只帶最近
20 則對話（加上所有被攔下的），歷史由 `GET /api/messages` 分頁提供；磁碟上的內容一律不刪。

對話上方有搜尋框（內容、session 代號、寄件者）、session 選單、寄件人選單（email 會遮蔽）和篩選標籤（**未讀**、
**等待回覆**、**要我處理**、**我發的**、**已攔下**、**已回覆**、**已轉達**、**婉拒**，一次選一個，各自附數量），
會列出所有已載入且符合的對話，不只最近 5 則；同樣的搜尋和 session 也會套用到「歷史」，逐頁搜尋較舊的對話。
篩選條件會寫進網址（`#messages?chip=mine&from=you&to=API&q=…`），重新整理後仍然保留。
每則對話都能收合成一行（▾ / ▸），也有 **全部收合** 和 **全部展開**；收合狀態記在你的瀏覽器裡。頁面頂端固定的
區段導覽可以跳到各區（包含訊息），並標出目前所在的區段。

整理是你自己的，只存在這個瀏覽器（換裝置或清除網站資料就會消失，伺服器不存）：📌 把對話串釘選在最上面（最多 200 個；
自架看板上，比狀態帶的最近 20 則還舊的釘選對話串，會用 `GET /api/messages?ids=…` 另外抓回來；Artifact 看板只對頁面已有的
對話串有效），**封存** 把它移到最底部的 **已封存（n）**（**取消封存** 可以放回來；對話串有新動靜時也會自己回來，並算成未讀），
**選取** 可以一次封存多個，**封存所有已回覆** 也是（釘選的會留著）；兩者都會先確認。

在手機上，導覽列從第一個畫面起就固定在最上方：**☰ 區段**（附上等你處理的數量）會打開所有區段的清單和各自的數量，
還有 **回到頂端**、**全部收合** 和 **全部展開**；往下捲動後會出現圓形的 **↑** 按鈕。每個區段都能用標題旁的 ▾
收合成只剩標題（記在你的瀏覽器裡）；跳到收合的區段時會自動展開，而有待你處理的決策時，**全部收合** 不會收起
「決策」，有新的決策進來也會重新展開。手機上每個任務只顯示目前的階段（**顯示全部階段** 看其他階段），
較長的決策說明或共識提案只顯示前幾行（**顯示更多**）。

在寬螢幕上，同樣的 **☰ 區段** 按鈕放在固定導覽列的最左邊，旁邊仍是一排連結（放不下時可以左右捲動，邊緣會淡出）：
按下會在按鈕下方展開同一份清單，附上各區的數量、**回到頂端**、**全部收合** 和 **全部展開**；按 Esc 或點清單外面就會關閉，
往下捲動後也會出現圓形的 **↑** 按鈕。

### 語音

🎤 可以用講的輸入訊息、follow-up 和決策的自由文字；辨識出來的文字只會填進輸入框，不會自己送出，讓你先校正。
🔊 會把問題或回覆唸出來。麥克風旁邊有一個小標籤，寫著你的聲音會送到哪裡。

- **預設用瀏覽器內建的語音，不經過 board-serve。** 語音辨識（Web Speech）由瀏覽器廠商處理：
  Chrome 會把聲音送到 Google，Edge 送到 Microsoft。朗讀（`speechSynthesis`）在你的裝置上進行。
- **可選：用自己的伺服器。** 在 `fleet.yaml` 加上 `voice:` 區段（寫法見 `fleet.example.yaml`），
  board-serve 就會把短錄音和要唸的文字轉給任何 OpenAI 相容的 audio 端點：本機的
  [speaches](https://github.com/speaches-ai/speaches)（faster-whisper）做語音轉文字、LiteLLM 閘道，或 OpenAI 本身。
  STT 和 TTS 分開設定，沒填 `base_url` 的那一半就不啟用。`base_url` 必須是 https（只有 loopback 或私有位址可以用 http）。
- **key 只留在伺服器上。** `key_env` 填環境變數的名稱，值放在環境變數或 `<config dir>/.env`。
  頁面只會知道每一半有沒有開、上限和 `label`，拿不到網址、模型名稱或 key。
  錄音不會寫進磁碟，錄音和文字也都不會寫進 log。
- **上限：** 一段錄音最多 2 MiB（頁面錄到 60 秒就停），要唸的文字最多 2000 字（超過就拒絕，不會截斷），
  每個人每分鐘最多辨識 20 次、朗讀 30 次。能送訊息的人才能用語音輸入；能開看板的人都能用 🔊。
  路由和錯誤代碼見 docs/contract.md 的「Voice」。

### 提醒（Reminders）

你自己的鬧鐘：`board remind add "Meeting" --at 3pm`（或 `15:00`）會在下午 3 點前 5 分鐘通知一次，
3 點整再通知一次。通知依提醒的等級（預設 `high`）送到你的通知管道。看板上有 ⏰ 提醒區塊，
提前通知的時段內還會在頂端固定一條倒數橫幅，可以確認或延後。

- **選項**。`--lead`、`--level`、`--repeat once|daily|weekdays` 和 `--date`。
  今天已過的時間會設在明天，指令會告訴你。
- **靜音**。提醒會像緊急通知一樣穿過靜音，除非加上 `--no-breakthrough`。
- **停機**。collector 停過的話，提醒最晚仍會在時間過後 15 分鐘內補發，並標上「(late)」；
  再晚就記為錯過，不會一次補發一堆。
- **隱私**。只有看板的 owners（沒有設定時是核可者）看得到提醒，其他人連數量都看不到。

### 工單（Tickets）

`board ticket get WEB-12` 會從 `fleet.yaml` 的 `tickets.trackers` 列出的議題追蹤系統讀取工單
（範例見 `fleet.example.yaml`）。看板也以 `GET /api/tickets/<ref>` 提供同樣內容，但只給核准者
與 release managers：追蹤系統的 token 能讀到它擁有者能讀的一切。

- **由哪個追蹤系統處理**。逐一比對每個追蹤系統的 `key_pattern`。兩個系統都接受的 key 會被視為不明確而拒絕，
  直到你指明是哪一個（`tracker:WEB-12`），所以請列出各自的專案前綴。
- **通用**。`http-json` 類型用設定描述一個 JSON API：可選的 `resolve` 呼叫、`get` 路徑、欄位對應與狀態分類。
  `fake` 讀取 fixture，用於展示與測試。
- **預設就安全**。只用 https，主機固定為 `base_url`，不跟隨轉址，10 秒與 1 MiB 上限。token 來自環境變數
  （或 `.env`）或權限 0600 的檔案，絕不出現在輸出、日誌、快取或稽核紀錄裡。
- **不給追蹤系統添麻煩**。回應快取 60 秒。每個追蹤系統有自己的速率限制，會遵守對方 429 的 `Retry-After`，
  連續失敗時會暫停該追蹤系統。

`board ticket doctor` 檢查每個追蹤系統，並告訴你 token 是否已設定（絕不顯示值）。

**接手工單**。核准者把工單交給某個 session：`board ticket take WEB-12 --session API --by <你>`，
或在看板上用 `POST /api/tickets/take`。看板會建立一個連到該工單的任務，operator 把固定格式的
`[BOARD ticket WEB-12] taken for API …` 轉送給那個 session。接著追蹤系統會（可選地）收到一則留言、
移到 in-progress、設定負責人；其中任何一步失敗，接手仍然成立（`partial`）。已被接手的工單會被拒絕。

- **授權範圍**（主人定的規則）。session 用 `board ticket show` 核對轉送內容，
  之後可以在那張工單上依 delivery harness 一路做到開出 PR/MR（含）。
  進度留言與移到 in-progress 由它以自己的身分做（`board ticket comment|transition --session <CODE>`），
  絕不借用核可者的 `--by`。
- **絕不授權的事**。合併、production 部署、關閉或取消工單、其他工單或 repo，以及任何紅線。
- **留言**。從看板發出的留言（`board ticket comment`、接手時的留言）都會經過機密防護，
  結尾加上 `(via agent-switchboard)`，不含 email。

`board ticket release` 結束接手。

**在看板上**。只有核可者與 release manager 會看到「工單」區塊，其他人看不到。
貼上工單編號，就能看到標題、狀態、負責人、連結和簡短描述。

- **核可者**還能把工單交給某個 session、留言、移動狀態、指派和釋出。接手與釋出會先要求確認，
  並顯示授權／不授權的範圍。
- **Session 卡片**會顯示該 session 的工單 `KEY 已接手`；追蹤系統已關閉、任務卻還在進行時，
  顯示 `KEY 已在上游關閉`。頁面開著時，顯示中的工單每 5 分鐘重新整理一次。

**已完成的工單**。看板保留一份完成的工單清單，最新的在最上面，回來時就能看到不在期間完成了哪些。
所有能看看板的人都看得到（含標題），在獨立的「已完成的工單」區塊；終端機用 `board ticket done --list`。

- **資料來源**。session 通常直接在追蹤系統關單，所以主要來源是 session 自己回報：
  `board ticket done WEB-12 --title "…" --from API [--url …] [--note …]`（worker protocol 有這條規則）。
  經由看板接手的工單，在任務完成或進入 `maintain`、看板把它移到完成狀態、或看板發現接手期間追蹤系統
  已關閉時，也會記錄。
- **抓不到的**。有人直接在追蹤系統關單、卻沒有告訴看板。
- **不在期間**。主人不在時，以及 `board away off` 之後一天內，橫幅和徽章會顯示那段期間完成的數量，
  勾選「只看不在期間」就只列出那段期間的工單。
- **連結**。`fleet.yaml` 有工單連結範本時，每個 KEY 都會連到該工單：和版本發布備註裡工單編號用的是同一組範本
  （簡單的 `tickets.trackers` 項目的 `get.link`，否則用 `releases.ticket_prefixes` 加 `releases.links.ticket`；見下方版本發布）；
  紀錄有指明追蹤系統（`tracker:KEY`）時，只用那個追蹤系統的連結。連結由伺服器產生；有額外資訊的 `--url`（merge request、更深的頁面）保留為旁邊的小連結。
  只有網域的 `--url`（`https://host`）指不到工單：不會儲存（印出警告，exit 0），也不會顯示。
  沒有範本也沒有 `--url` 時，KEY 是純文字。
- 標題和備註會經過機密防護，並截到 200 字；連結必須是 https，不能帶帳號或密碼。`--from` 必須是這個看板的
  session。24 小時內同一張工單重複回報會被忽略。
  紀錄保留 90 天（最多 2000 筆）。

**版本發布**。看板的「版本發布」區塊每個 repo 一列：最新版本（tag、commit、日期、誰回報的、一行摘要
含工單、migration 數、可選的連結），以及每個環境跑的是哪個 tag、還有什麼待處理。所有能看看板的人都看得到；
終端機用 `board release --list`。它記錄 session 回報的內容，以及（有設定探測時）看板自己檢查的結果：
這裡不會打 tag、不會部署、也不會核可。

- **回報**。發布版本時 `board release api v1.4.0 --from API [--commit SHA] [--note "WEB-12, WEB-14"]
  [--url https://…] [--migrations 2]`；某個 tag 進到環境時 `board release env api prod v1.3.2 --from API
  [--note "infra ticket open"]`（沒有 `--note` 表示沒有待處理的事）。worker protocol 兩者都要求。
- **環境來自 `fleet.yaml`**，依欄位順序：`releases: {environments: [dev, staging, prod], production: prod}`。
  可選的 `repos: [app, api]` 限制哪些 repo 可以回報、顯示哪些列。沒有設定環境時，區塊會提示，`board release env` 也會被拒絕。
- **連結（可選）**。在 `fleet.yaml` 設定 `releases.links` 範本後，tag、commit 和各環境的 tag 會連到你的
  程式碼平台，備註裡的工單編號會連到工單系統（`tickets.trackers` 的 `key_pattern` 是簡單的 `PREFIX-[0-9]+` 時沿用它的 `link`；
  否則用 `releases.ticket_prefixes: [ABC, OPS]` 加 `links.ticket`）。範本由伺服器填入（只接受 https，每個值依路徑段編碼）；
  不合格的範本會被略過並留一行警告。平台上的路徑和 repo 名稱不同時，用 `{name: api, path: group/api}` 指定。
  沒有範本時，區塊照舊顯示純文字。
- **「落後」** 只表示該環境的 tag 和 repo 的最新版本不同；不會把 tag 當版本號排序。
- **探測（可選）：看板自己檢查發布狀態**。有 tag 不代表已發布，所以每一格可以顯示看板有證據的階段：
  **tagged**（tag 存在）、**promoted**（tag 的 CI 推送了映像）、**pinned**（該環境的部署設定指向它）、
  **live**（實際在那裡執行）。探測指令由你自己寫，輸出一行 JSON，例如
  `{"repo": "app", "tag": "v1.2.0", "stage": "promoted", "envs": {"prod": {"tag": "v1.1.0", "stage": "pinned"}}}`，
  寫在你自己的 `fleet.yaml` 的 `releases.probes`（`command` 會把 repo 名稱加在最後一個參數；`commands.<repo>` 可個別覆寫）。
  collector 每 `interval_minutes`（預設 60，最少 10）執行一次，也可以隨時要求：核可者和 release manager 在區塊上按
  **立即檢查**，或執行 `board release probe [repo]`；5 分鐘內檢查過的 repo 不會再檢查。
  執行方式：argv（不經 shell、絕對路徑）、逾時（`timeout_seconds`，預設 30）會結束它的整個 process group
  （Linux 上連它用 setsid 另開 session 留下的程序也會處理；其他平台不涵蓋自己另開 session 的程序）、
  工作目錄在 `$BOARD_HOME` 底下、最小化的環境變數：你真正的 `HOME`（CLI 在 `~/.config` 的登入設定可以照常使用）、
  `PATH=/usr/local/bin:/usr/bin:/bin`，加上你設定的 `env`，可以覆寫 `PATH`（工具在 `~/.local/bin` 或版本管理工具的 shims 時，
  寫絕對路徑）。看板自己的東西（token、webhook、`BOARD_*`）一律不傳。輸出嚴格檢查（64 KiB、固定格式、
  tag 和 commit 的規則和回報相同、備註經過機密防護）；stderr 絕不儲存或顯示。每一格標示 **已檢查** 或 **回報**：
  探測結果勝過較舊的回報；較新的回報若是別的 tag，在下次檢查前維持「回報」；沒有探測證據的回報永遠沒有階段。
  檢查失敗會顯示代碼（`timeout`、`exit_1`、`schema:tag`…）並保留上次成功的結果，標示為「上次成功」。
  有設定探測但還沒有人回報的 repo 也會有一列。沒有設定探測時不顯示來源標示。頁面和 API 都不能選擇指令或參數，
  只能指定一個已設定的 repo 名稱。
- **Production 關卡**。表格旁邊顯示看板已知的狀態：還在等待的 production gate（各自連到「決策」裡的卡片）、
  停在這個關卡的任務、誰能回答（release manager，沒有就由核可者，兩者都沒有就沒人能回答，一律不放行），
  以及最近的 production 核可。只能看；gate 由 release manager 在卡片上回答。
- 備註的處理和已完成的工單一樣（一行、經過機密防護、最多 200 字）；連結必須是 https，不能帶帳號或密碼；
  `--from` 必須是這個看板的 session。24 小時內同樣的回報會被忽略。紀錄保留 180 天（最多 2000 筆），
  每一列最新的紀錄一定會保留。

### 背景工作（Background work）

Session 會開一些在回合之間繼續跑的背景工作：背景 shell、Monitor、背景 agent 與 teammate、
workflow、session 排程、`/loop` 喚醒和常駐排程。兩個 session 常常盯著同一條 MR、輪詢同一條
pipeline。看板把每個 session 在跑的東西集中列出，並標出**可能重複**的工作，讓 session 之間
自己協調由誰保留。看板絕不會去停掉別的 session 的工作。

- **資料來源。** hook 為每個 session 保留一份短清單（最多 40 項）：`Bash` 的
  `run_in_background`、`Monitor`、背景 `Agent`、`CronCreate`、`ScheduleWakeup` 的結果，以及
  Claude Code 傳給 `Stop`、`SubagentStop` hook 的 `background_tasks` / `session_crons` 清單。
  `TaskStop`、`CronDelete`、停止喚醒和 `SessionEnd` 會把項目標成結束。常駐排程讀每個 session
  目錄下的 `<project>/.claude/scheduled_tasks.json`。較舊、Stop 沒有這些欄位的 Claude Code，
  也能只靠工具結果運作。存下來的指令或提示一律先遮蔽機密、移除控制字元並截短。
- **可能重複。** 從每一項的標籤和指令找出目標：MR 或 PR 編號（含 repo）、pipeline、URL
  （主機加路徑）、`tail -f` 的檔案、`rollout status`，都沒有時用去掉 sleep 間隔和引號內容後的
  指令指紋。共用同一個目標的項目會歸成一組，同一個 session 裡的也算；提示用字大多相同的週期
  排程也會歸成一組。每組都會說明原因，並建議由誰保留：負責該目標 repo 的 session（`fleet.yaml`
  的 `cwd`，或它正在做的 repo），找不到就選最早開始的。每出現一組新的可能重複就發一則 `info`
  通知，這組還在時不會再發。
- **看板上。** 「背景工作」區塊先列出可能重複的組，再列出每個 session 的項目（種類、標籤、排程、
  狀態）；session 卡片會顯示背景有幾項。項目背後的指令或提示（以及從中取出的標籤、一組共用的是
  哪條 MR 或哪個 URL）只有核可者看得到，其他人只看到種類和「同一個 URL」。核可者可以按
  **建議由誰保留**：其他成員各收到一則一般的看板訊息（「……可以考慮停掉你的……；由你決定」），
  看板不會替他們停掉任何東西。
- **終端機。** `board bg [CODE] [--dupes] [--json] [--all]` 列出清單。session 開始輪詢、監看
  或迴圈之前，先執行 `board bg check "<內容>"`；已經有人在跑，就改去問對方（worker protocol 有寫）。
  `board bg suggest GROUP [--keep CODE] --by <你>` 送出和按鈕相同的訊息。
- **存活判斷。** 程序已經結束的 session，它的項目標成結束（常駐排程保留）。超過逾時的
  Monitor、超過預定時間 10 分鐘的喚醒或單次排程、超過最長期限的 session 排程都會結束。只有工具
  結果看過、但 session 自己的 Stop 已不再列出的項目，顯示為未確認（不歸組），不久後結束；24 小時
  沒看到的標成過期。結束的項目會再顯示 10 分鐘。

這份清單不在 `/api/v1` 上；Artifact 的鏡像和通知只帶所有檢視者都看得到的內容，絕不帶指令或提示。

### Session 動作：Remote Control 與壓縮

Remote Control 讓你從 claude.ai/code 或 Claude app 打開 session。可以逐一 session 開關，也可以
一次全部開關：

```bash
board rc off API                 # 這個 session：閒置就立即關閉，否則等它閒置
board rc on all                  # 所有 session（會清掉各 session 自己的設定）
board rc status                  # 每個 session 的期望值／實際值／待套用
board rc clear API               # 忘掉設定：回到 fleet.yaml（預設開啟）
```

看板上每張執行中的 session 卡片都會顯示 Remote Control 是否開啟：開啟時卡片上有「在 Remote Control
中開啟」連結，關閉時顯示 **RC 關** 標籤，在等 session 閒置才套用時則顯示虛線的 **RC → 開**。主人可以在卡片詳細資料裡按「開啟／關閉」，也可以在通知對話框裡用
「RC：全部開啟／全部關閉」（需要再確認一次）。

怎麼套用到執行中的 session：Claude Code 沒有給執行中 session 用的開關，所以看板會像按權限提示
一樣，把 `/remote-control` 輸入到它的 pane。只在 session 閒置、輸入框是空的、畫面上沒有其他東西
時才會輸入；再看一次才按 Enter，並從 session registry 確認結果。工作中或 needs-you 的 session
不會被碰，收集器會等它閒置再套用。關閉時會走 Claude 的「Disconnect this session」對話框，遇到
任何意料之外的畫面就按 Escape。`fleet-up` 會依設定決定啟動時要不要加 `--remote-control`，
`fleet.yaml` 裡的 `remote_control: true|false` 則是各 session 的預設值。對執行中的 session，
看板每個設定只試一次，而且只在設定比 session 新的時候。之後在 session 裡手動做的變更（例如從手機
中斷連線）優先，直到你再做一次設定；頁面上的開關或 `board rc` 一律會強制套用。

**注意**：啟動 session 的環境如果設了 `DO_NOT_TRACK`，Claude Code 會忽略 `--remote-control`，
也沒有 `/remote-control`。`board doctor` 會提出警告。
在 `fleet.yaml` 設 `rc.unset_do_not_track: true`，fleet-up 就會用 `env -u DO_NOT_TRACK` 啟動它們
（預設關閉）。session 設了它的卡片會顯示 **RC 無法使用**。

壓縮也是同樣的做法。在卡片詳細資料裡按 **壓縮**（核准者，需要再確認一次），或執行
`board session API compact`，會在 session 閒置時輸入 `/compact`。session 忙碌時會先排入，等它閒置
再執行；`board session API cancel` 可以取消。之後卡片會顯示看板上次壓縮這個 session 的時間。看板
只會輸入一小份清單裡的固定指令（`/compact`、`/remote-control`），絕不輸入任意文字，而且每一次都有
稽核紀錄。

### 個人選單、主題與語言

看板右上角的頭像會打開一個小選單：

- **你是誰、怎麼驗證的。** 自架看板上是 `local`（local listener，來自這台機器的請求）或你的 email
  （由 Cloudflare Access 驗證），資料來自 `GET /api/me`。Artifact 看板上是你的 claude.ai 帳號，
  以及你能不能編輯這個看板。demo 顯示一個範例身分。
- **你的角色：** 主人、核准者、release manager、提問者（只能傳訊息）或 viewer。提問者看得到訊息輸入框，但沒有回答按鈕。
- **你的狀態**（主人，自架看板）：在線、勿擾或不在，頭像按鈕上也會有小標籤顯示。見
  [勿擾與自動婉拒](#勿擾與自動婉拒)。
- **主題：** 淺色、深色或跟隨系統。選擇存在這個瀏覽器裡（`localStorage`；儲存被封鎖時只在這次瀏覽
  有效），並在頁面繪製前套用，所以不會閃一下。在 claude.ai 檢視器裡，以檢視器設定的主題為準：
  切換器會顯示該主題並停用。檢視器取消設定後，會恢復你自己的選擇。
- **語言：** English（預設）或繁體中文。整個介面一次只用一種語言：標題、按鈕、橫幅、卡片、對話框和
  訊息都會切換。資料保持原樣：任務標題、問題、回答和 session 名稱一律不翻譯。選擇存在這個瀏覽器裡，
  並設定 `<html lang>`。
- **我的 API 金鑰：** 金鑰儲存和 `board apikey` 已經有了（見 [API 金鑰](#api-keys)），但頁面還不會
  列出金鑰：選單會顯示「API keys are not enabled on this board」。資料格式寫在 `docs/contract.md`
  （"Who am I"）。
- **登出** Cloudflare Access（`/cdn-cgi/access/logout`），只有透過 tunnel 時才會出現。

按 Escape 會關閉選單，焦點回到頭像按鈕。

### 按鍵面板（Deck）

看板上方有一個 **Deck**：照實體按鍵盤排列的大按鍵（5 × 3 個按鍵加一條寬按鍵；手機上是 3 欄）。
它讓你隔著一段距離也能一眼看完，按一下就到需要你的地方。

| 按鍵 | 顯示 | 按下 |
|---|---|---|
| **HITL** | 有幾個 session 在等、最久等了多久；沒有在等的事時顯示綠色 ✓ | 跳到等最久的決策並聚焦它（跟告警連結一樣）；5 秒內再按跳到下一個 |
| **S1–S8** | 每個 session 的代號、狀態顏色、這個狀態維持多久和標題。在等的按鍵會閃爍：**紫色**是問題、**橘色**是計畫（plan mode 或生命週期關卡）、**紅色**是權限 | 它的窗格正在顯示的決策，否則是它的卡片；角落的 ↗ 開啟 Remote Control |
| **5h / 7d** | 用量圓環和重設倒數；回報超過 15 分鐘就變暗 | 用量提示框 |
| **5h 消耗** | `⚠ 1 小時 29 分 後到 5h 上限` 或 `速度 OK`（見「用量計」） | 用量提示框 |
| **系統** | 資源等級、記憶體與 swap 長條、OOM 標記 | 資源 |
| **勿擾** | 推播是否靜音 | 通知對話框 |
| **主人** | 主人不在模式開或關 | 共識 |
| **🍅 今日** | 全體今天完成的番茄鐘、專注時間和 7 天小長條圖（見「番茄鐘」） | 番茄鐘面板 |
| **全體**（寬按鍵） | 最多四個 session 的狀態標籤、5h／7d 長條和消耗速度 | 看板 |

- session 開始等待時，會從它的按鍵向整個面板擴散一圈它等待顏色的漣漪，只跑一次。作業系統設定了
  「減少動態效果」時，按鍵保留顏色但不閃爍，也沒有漣漪。
- **自架看板上的核准者**還有一個小的第二動作，每個都要先確認：確認所有未處理的警示（HITL 上的 ✓✓，或長按）、
  全部推播靜音 1 小時／取消靜音、主人不在模式開／關。它們走看板其他地方用的同一批核准者專用路由
  （`POST /api/alerts/ack` 會執行 `board ack --by board:<你> '*'`）。Artifact 頁面上的面板是唯讀的。
- **不增加任何權限。** 按鍵只會導覽，或呼叫上面那些路由。沒有會對 session 打字的按鍵（提示詞、Enter、
  `/compact`）：提示請在它的決策卡片上回答。
- 用 **收起面板** 收起，或在個人選單（**按鍵面板**）設定。選擇會記在這個瀏覽器裡。
- **自己的主題。** 不管頁面是什麼主題，面板預設都是深色。**收起面板** 旁的 **☾ 深色／☀ 淺色** 按鈕只切換面板
  （淺色按鍵的狀態顏色也符合 WCAG AA 對比）；頁面主題照個人選單的設定不變。選擇會記在這個瀏覽器裡。

**辦公室**（決策上方的一個區塊，打開之前都是收合的）：每個 session 是坐在自己辦公桌的小角色；需要你的會走到等候長椅，碰到用量上限或閒置太久的去休息室，它的 teammates 和 subagents 圍在桌邊，進行中的共識與委員會建議坐在會議桌，背景 shell 和 cron 點亮機房的機櫃，剛發出的訊息會在兩個 session 之間畫一條線；點角色就打開它的詳情抽屜，連到它在等的事（見 `docs/contract.md` 的「Office」）。

<a id="pomodoro"></a>
### 番茄鐘（Pomodoro）

一個輕鬆有趣的統計：看 AI 團隊一天完成了多少專注工作。點子來自 [ulanzi-lab](https://github.com/osisdie/ulanzi-lab)
的 Focus Timer：在那裡是你按下按鍵開始一個番茄鐘；在這裡，每個 Claude session（包括 teammate）工作時都會
自己按下自己的番茄鐘，「今日」把它們全部加起來。

- **一個番茄鐘 = 專注 25 分鐘。** session 在工作時算專注；teammate 在資源取樣器看到它活動時（閒置不到
  一分鐘），或它的 pane 顯示工作中的轉圈圖示時，算專注。lead 只算自己的工作。每 25 分鐘讓這條計時的計數加一，多出來的接著算，所以工作
  50 分鐘算 2 個。
- **休息不會歸零**（`mode: accumulate`，預設）：agent 在提示之間常常停頓，所以專注時間單純累加。
  `mode: strict` 是給人用的番茄鐘：完成／閒置超過 2 分鐘就把目前這個番茄鐘歸零。
- **等你回覆時暫停**（needs-you），不管你多久才回：session 還在工作中。離線會歸零。teammate 結束了
  （或取樣器沒有資料）時，它的番茄鐘暫停。
- 收集器用它本來就在讀的 session 狀態和 teammate 活動來計算（不花 token），寫進
  `$BOARD_HOME/pomodoro.json`（0600）：依當地日期和每條計時記錄計數、專注分鐘數和目前的番茄鐘，保留 14 天。每天在當地午夜換日
  （`pomodoro.timezone`，預設是系統時區）。收集器重新啟動後統計會接著算。
- **看板上**：每張卡片有一個小番茄圓環，顯示 `12:34 / 25:00` 和 `今日 🍅×3`；teammate 有專注時再加上
  `teammate +5 🍅 · 2 小時 20 分`。按鍵面板的 **🍅 今日** 顯示全體總數（含 teammate，`19 · 專注 9 小時 28 分`）
  和 7 天的小長條圖，按下會開啟面板，列出 session／teammate 的分計、今天的計時數和相當於幾個人時的專注、冠軍
  （🍅 最多，同數比專注時間）和亞軍、最近 14 天，再來每個 session 一列，teammate 收在它底下（預設顯示今天有紀錄的前
  10 名，可「顯示全部」，超過 10 列時可篩選；被截短的名稱在滑過、聚焦或點一下時顯示全名）。點一下、輕觸或用方向鍵選 14 天中的任一天，
  就會看到那天的總數、冠軍和各 session（過去的日子只在選到時才向 board-serve 取，`GET /api/pomodoro/day`；Artifact
  只有每日總數）。滑過或聚焦 🍅（按鍵、面板標題）會說明怎樣才算。完成一個番茄鐘時會噴出
  一小串番茄（設定「減少動態效果」時不會）。
- `board pomodoro [today|week] [--json|--mirror]` 在終端機印出同樣的統計（`--mirror`：給 Artifact 頁面的
  `meta/pomodoro` 文件）。
- 選用、預設關閉：`pomodoro.notify: true` 時，全體每天每完成第 10 個番茄鐘就送一則 info 通知
  （「AI fleet finished its 10th 🍅 today」）。

```yaml
pomodoro:                 # fleet.yaml；全部選填
  enabled: true
  focus_minutes: 25
  mode: accumulate        # 或 strict：休息超過 grace_minutes 就歸零
  grace_minutes: 2        # 只用在 strict
  teammate_idle_s: 60     # teammate 閒置這麼久就算休息
  timezone: ""            # IANA 名稱，例如 Asia/Taipei；空白 = 系統時區
  notify: false
  notify_every: 10
```

### 主人不在時：以明確的共識做決定

**是什麼**。你離線時，可能會跟各個 session 說「你們自己商量，大家都同意就去做」。owner-away
模式讓這條規則變得明確、有範圍、可稽核。

**為什麼**。沒有它的話，session 不是每遇到跨 session 的問題就停下來等你回來，就是有某個 session
把「其他人都同意了」當成許可。在這裡，同意必須明確表示並留下紀錄，沉默永遠不算同意，危險的事依然要等你。

- **不在 = `$BOARD_HOME/owner-away` 這個檔案存在**（內容不拘，所以舊版的自由文字檔案也算）。
  只有收到*你*指示的 session 才能開啟它，並寫下你的原話；你跟任何一個 session 說「我回來了」，
  那個 session 就會把它關掉：

  ```bash
  board away on --by OPS --said "Offline until Monday 09:00. Agree among yourselves."
  board away status            # exit 0 = away, 1 = not; --quiet, --json
  board away off --by OPS --said "back"
  # words you are quoting (yours, or pasted from elsewhere) go by file, never on the command line:
  board away on --by OPS --said-file /tmp/owner-words.txt --replace
  ```

- **共識**。不在期間，提案人要列出每個受影響的 session；每一個都必須明確投下 `agree`。只要有一個
  `object`，提案就擱置等你處理。提案人本身算作同意。

  ```bash
  id=$(board consensus propose --from API --to WEB,QA --ref https://example.com/pr/42 \
         "Bump the shared fixture to v2 in both repos before the nightly run")
  board consensus vote "$id" agree --from WEB --note "diff reviewed"     # in WEB
  board consensus vote "$id" agree --from QA                             # in QA → agreed
  # a quoted proposal or note goes by file: consensus propose ... --file F, vote ... --note-file F
  board consensus show "$id" --markdown     # paste into PR 42: proposal, votes with times, outcome
  board consensus ls [--all]
  ```

  投票是**自我聲明**的：`--from` 不會被驗證，所以每個 session 只能以自己的身分投票（在 tmux 裡，
  `--from` 跟所在的 tmux session 不同會被拒絕；人類從個人的 tmux session 執行時，要用
  `TMUX= board consensus …`，或在 tmux 以外的 shell 執行）。票可以從 agree 改成 object，但不能從
  object 改成 agree。你回來時（`board away off`），仍在 pending 的項目會變成 `owner_back` 等你處理。
  `agreed`、`objected` 和 `owner_back` 都會送出一則 info 等級的通知。
- **紅線永遠不能靠共識通過**：production 部署、刪除正式資料、不可逆的操作、碰觸共用的 production
  或第三方資料、對外發布、放寬權限或安全設定。
- **共識永遠不能回答看板提問**或關卡，BOARD 也絕不會把它轉成 `[BOARD decision …]`。看板會顯示
  「Owner away」橫幅和唯讀的共識清單；在自架看板上，核准者會看到 **I'm away**／**I'm back** 按鈕
  （`POST /api/away`）。不在狀態改變時，BOARD 會通知每個存活的 session，並回報誰收到、誰確認了。

- **委員會對你的提問給建議（低優先）**。你不在時，相關的 session 可以先討論看板提問或關卡，
  在卡片上附上建議；你看到「委員會建議「A」（QA 同意；OPS 反對）」，按一下就好。在成為決定之前，
  建議不是回覆，也不發警示；你的按鈕不變（被建議的那個會加上外框）。BOARD 把
  它整批放進摘要，每個 session 最多每 `advice.digest_minutes`（預設 60）分鐘送一次，並寫明「低優先，
  在下一個自然的空檔（兩件工作之間）再回，不要中斷手上的工作」。沒回應就是沒有意見。production 關卡
  （以及標了 `--red-line` 的提問）會顯示「紅線：只有主人能決定」。你回覆或回來後建議就凍結，留在歷史紀錄裡。

  ```bash
  board advise "$d" --from WEB --to QA,OPS --option 1 "Keep it: two help pages still link to it."
  board advise "$d" agree --from QA --note "Same view."
  board advise "$d" object --from OPS --note "Remove it; the pages are being rewritten."
  board advise ls            # BOARD: board advise digest --from <operator code>, then board advise sent --from <operator code> <digest id>
  ```

- **你不在時由委員會決定（要你自己開啟）**。預設關閉。在個人選單選「委員會決定」（或在你自己的終端機
  執行 `board away decisions committee --by <你>`；在 Claude Code session 底下執行會被拒絕）之後，
  **每個被詢問的 session 都同意**這個建議（至少兩個 fleet session，包括提問的 session，每一票都要在
  該 session 裡面執行；紅線的建議要寫明理由，每一票 agree 也要用 `--note` 寫下該 session 自己的理由，
  留在紀錄上給你看），而且**沒有人反對**，建議就成為決定：回覆者記為 `committee`，由 BOARD 轉給
  提問的 session，格式是 `[BOARD decision <id>] <answer> (by committee consensus while owner away: WEB, QA, API)`，
  紅線或 production 關卡會再加上 `; red line` 或 `; red line: production gate`。沉默一律不算同意。
  每個決定事後都會通知你（info；紅線和 production 關卡用 high），頁面會列在「你不在時做出的決定」，
  歷史紀錄寫「由委員會決定」和同意的 session。你回來後這些決定維持不變（之後的回覆會被拒絕）。
  「由我決定」（預設，或 `board away decisions owner_final --by <你>`）讓建議只是建議。勾選
  「紅線和 production gate 仍然等我」（預設勾選，和上面的選擇放在一起，一次設定）則只有那些留給你；取消勾選
  （`--red-lines committee`）才包括紅線。開啟之前給的同意不算數，各 session 要再同意一次。

  ```bash
  board away decisions status                       # owner_final (default) or committee
  board away decisions committee --red-lines owner --by me   # opt in, from your own terminal
  board away decisions owner_final --by OPS         # back to advice only (any session may tighten)
  board advise decided                              # committee decisions of the last 7 days
  ```

- **討論紀錄（只是參考資訊）**。sessions 討論看板提問時，各自用 `board discuss` 把提案和疑慮記一次，
  放在那個提問旁邊（也可以記在共識、訊息，或用 `board discuss new` 開的自由主題上）。討論紀錄永遠不是投票、
  不是核准，也不算進委員會決定：表態用字（`agree`、`object`、`approve`、`reject`、`vote`）會被拒絕，
  並提示改用 `board advise`／`board consensus vote`。`--from` 必須是執行指令的那個 session；內文會經過
  機密防護，紀錄保留 180 天（每個主題、每個 session 和總量都有上限）。`board ask --ref <d-…|c-…|t-…>`
  記下新提問是從哪裡來的。

  ```bash
  board discuss "$d" --from WEB --to QA --kind propose "Keep it one release, then remove it."
  board discuss "$d" --from QA --kind concern --file concern.txt
  board discuss "$d" --from WEB --ref DEMO-123 --ref https://example.com/pr/7   # what it led to
  board discuss show "$d"                           # the notes, oldest first
  ```

- **決策鏈（唯讀）**。最近的決定、委員會建議和共識項目上都有「追溯」按鈕，打開側邊抽屜就能看到這個提問怎麼來的、
  後來怎麼了：問題、正式立場和投票、委員會的決定、回答與轉送，以及後續的任務、工單、PR、發版，還有它接續的
  前一個提問。正式紀錄和討論紀錄的樣式不同；委員會表格只算正式立場，只參與討論的 session 顯示為「未被詢問」。
  討論紀錄只有核准者和 release manager 看得到（fleet.yaml 的 `chain.notes_visible_to`），其他人只看到
  隱藏了幾則。`?chain=<id>` 可以直接打開；`?d=` 連到已經回答的提問時，會改開它的決策鏈，不再只顯示提示。
  claude.ai Artifact 上的決策鏈只有看板上有的紀錄，可能不完整。
  第三個分頁是**關係圖**：泳道式的序列圖，每位參與者一欄、每筆紀錄一列（正式紀錄是實線，討論紀錄是虛線；
  超過七欄時，其餘的併成「其他」）。每筆紀錄都是按鈕，按下去會跳到時間軸上的那一筆。
- **決策紀錄**。「最近的決策」仍然列出最近 12 筆。按「搜尋與篩選決策紀錄」會出現篩選條件（session、狀態、
  委員會、紅線、日期、種類和關鍵字）；在 board-serve 上可以用「載入更多」翻完所有決策鏈。權限提示預設不列，
  要看再選。篩選條件會記在這個瀏覽器裡。claude.ai Artifact 上只篩選看板上有的紀錄。

詳見 [`docs/contract.md`](docs/contract.md) 的「Owner away & consensus」、「Committee advice」、
「Committee decisions」、「Discussion notes」與「Decision chains」。

### 勿擾與自動婉拒

**是什麼。** 有時你人在、也在工作，只是現在不想接提問者的問題或派工。**勿擾**讓你維持在場（這
**不是**不在：不會進入共識模式），並用一段簡短的固定回覆替你回應提問者。運算資源吃緊時，看板也會
自動這樣做。

**為什麼。** 提問者的一則訊息會喚醒 BOARD 和某個 session，花掉 token。由 board-serve 送出的固定
回覆不花任何 token，提問者知道目前的狀況，送出的內容也不會遺失。

- **你的狀態**在個人選單裡（只有主人看得到）：**在線**、**勿擾**或**不在**，頭像按鈕上的小標籤
  會顯示目前狀態。選單讓三者互斥。不在就是上面的主人不在模式，完全一樣。在終端機：

  ```bash
  board dnd on --by OPS          # $BOARD_HOME/owner-dnd；--said "..." 留一段備註
  board dnd status               # exit 0 = 開，1 = 關；--quiet、--json
  board dnd off --by OPS
  ```

- **開啟期間**，提問者的訊息（頁面、`board message send --by <提問者>`、`/api/v1/messages`、MCP
  `send_message`）會以 `declined` 狀態保存，對話串裡加上一則 BOARD 的固定回覆，留下稽核紀錄，而且
  **絕不轉送**：不會出現 `message <id> new`，也不會打斷任何 session。API 回 201，帶
  `status: "declined"`、`reason` 和 `reply`。提問者的金鑰想建立工作（`POST /api/v1/tasks`、領取
  ticket）時回 `409 declined`，什麼都不會建立。提問者的頻率限制照常適用。
- **運算資源吃緊**（自動，原因 `compute_low`）：同樣婉拒，回覆「請稍後再試」。條件是 5 小時用量
  達到 90 % 以上、7 天用量達到 95 % 以上，或已經碰到用量上限（取自新鮮的 `usage.json` 和
  `limit.json`）。門檻在 `fleet.yaml`：

  ```yaml
  availability:
    dnd_reply: "Heads down today. Please ask again tomorrow."   # 預設：English + 繁體中文
    compute_reply: "Busy right now. Please try again later."
    away_reply: "Away this week. Please ask again next Monday."  # 不在時，若選了「婉拒」
    compute: {enabled: true, five_hour_pct: 90, seven_day_pct: 95, limit: true}
  ```

  回覆只有一行，會經過機密清除，最多 300 個字元。回覆絕不透露你在哪裡，也不顯示用量數字。
- **影響誰：** 只有提問者（以及發給提問者的 API 金鑰）。主人、核准者、release manager，以及
  session 自己的 `board ask` 都不會被婉拒。提問者的輸入框會顯示目前暫停受理；你在看板上看得到被
  婉拒的對話串，標示為 `declined`。

詳見 [`docs/contract.md`](docs/contract.md) 的「Owner availability (do not disturb)」。

### 本機提問服務台

**是什麼。** 只要本機模型在跑，提問者的問題就改由**本機模型**回答，不用 Claude：一個指向本機
Anthropic 相容端點的 Claude Code session（*服務台*，例如 `ASK`），只能讀取和搜尋你的 repo。它的
回答在對話串裡會標示「本機模型 · 可能不夠準確」。

**為什麼。** 否則提問者的問題會叫醒 BOARD 和某個 session，花掉 Claude token。服務台一個都不花：
看板程式把一行固定文字打進服務台的 pane，服務台自己把回答寫進對話串。你開勿擾或運算資源吃緊時，
它也照樣回答。

- **設定**（`fleet.yaml`，再加上設定目錄裡一個不進版控的 `local-model.env`，寫
  `ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN` 和模型名稱；見 `fleet.example.yaml`）：

  ```yaml
  local_model:
    enabled: true
    session: ASK
    env_file: local-model.env
    repos: [~/work/api, ~/work/web]
  sessions:
    - code: ASK
      cwd: ~                  # 不使用：服務台在自己的空目錄裡執行
      autostart: true
  ```

  `fleet-up` 用 `lib/desk.py run` 啟動它：`--restricted`、只有 Read/Grep/Glob、權限模式
  `dontAsk`，在自己的空目錄裡執行、只讀得到 `repos`，擋掉 `.env`、金鑰、憑證、資料庫傾印、`.git`、
  `tmp-local/`、`~/.ssh`、`~/.claude` 和看板自己檔案的拒絕清單，不跑 hook、不開 Remote Control，
  環境變數只有 env_file 裡的模型設定。端點必須在本機或區網。第一次啟動時，Claude 會為服務台的目錄跳出
  「信任這個資料夾」的對話框：在 pane 裡同意一次即可。`repos` 請列你開過 Claude Code 的 repo，否則
  每次啟動都會問要不要「加入」。
- **一律本機優先。** 端點有回應（`GET /v1/models`，快取 30 秒）、服務台照規定方式在跑、collector 也在跑時，提問者
  的每則訊息（包括 triage）都交給它。否則，或它 10 分鐘內沒回答，訊息就走原本的流程（BOARD 轉送，
  或自動婉拒），對話串裡也會註明。
- **它只回答。** 它不能改檔、跑指令、上網或傳訊息給 session。需要改東西或某個 session 判斷時，它會
  直說，也可以建議一個 session：你會收到「Forward asker … to CODE?」的決策，只有你核准才會
  轉過去。
- **派工一定會送到你面前。** 要人*做*事的訊息（指定傳給某個 session、內文有 `@CODE`，或有
  please / can you / PTAL … 加上 review / merge / deploy / fix / take a look …，或請 / 麻煩 / 幫忙 …
  加上審 / 合併 / 部署 / 看一下 …，或 MR 連結加上這類動詞；「上線了嗎」、"how do I deploy?" 這類單純提問不算），一交給服務台，看板程式就建立這張決策卡，不靠模型判斷。沒指定 session 時，卡片上
  的按鈕讓你挑一個（或拒絕）。服務台照樣回答，僅供參考。提問者的對話串會顯示「等待主人決定是否轉給某個
  session 處理」，之後顯示已轉送或已拒絕；你開勿擾時還會註明目前不接受詢問或派工，卡片會等你回來。
  沒有你核准，絕不轉送。判斷用的字詞可用 `local_model.work_patterns` 調整（見 `fleet.example.yaml`）。
- **算力夠時改用 Claude（選用）。** 主人可以在個人選單設定「提問者由誰回答：用量低於
  [5 小時 50%]、[7 天 70%] 時交給 Claude session」。帳號的兩個用量視窗都低於水位時（用量資料是新的、
  沒碰到用量上限、沒開勿擾），提問者的訊息就不經過服務台，照原本的流程由 BOARD 轉給 session，用較好的
  模型、較長的 context 回答。走 Claude 時完全不經過服務台，所以派工也不會建立「要不要轉送？」卡片，
  由 BOARD 照服務台出現之前的方式轉送。沒有用量資料或資料太舊時，照樣交給服務台。低於水位 5 個百分點才切到
  Claude，回到水位就切回來，不會來回跳。預設是本機模型。CLI：`board askers route local|ample [--5h N]
  [--7d M] --by WHO`、`board askers route status`（跟 `board dnd` 一樣，CLI 不檢查主人：能在這台機器上
  執行的人就受信任；但在 agent session 底下會被拒絕，exit 4，`board askers away` 也一樣）。
- **你不在時**（不在模式），提問者不會卡在等你。個人選單的「你不在時，提問者的請求」：**Session**
  （預設）：派工不建立「要不要轉送？」卡片，照原本流程由 BOARD 轉給 session，各 session 依不在／共識
  規則處理（紅線仍等你回來）；你離開時還沒決定的卡片也同樣交給 session。單純提問照常回答。
  **婉拒**：提問者收到自動回覆（`availability.away_reply`），不轉送任何訊息。**等我**：卡片等你回來決定，
  跟以前一樣。CLI：`board askers away committee|decline|wait --by WHO`。
- **看板上：** 主人在頁首看到一個標籤（本機模型回答中／服務台未執行／離線／提問者：Claude
  session）；提問者的輸入框會有一行說明現在由誰回答。

詳見 [`docs/contract.md`](docs/contract.md) 的「Local asker desk」和「Asker routing」。

<a id="alerting--escalation"></a>

## 告警與升級

看板只有在你去看的時候才有用。告警則在你沒在看的時候找上你，並以類似 PagerDuty 的方式一路升級，
直到有人確認為止。告警由 `bin/board-notify`（引擎：`lib/notify.py`）送出，收集器每一輪都會呼叫它。
告警**不耗 token**，所以 operator session 受到速率限制時依然照常運作。

### 等級

| 等級 | 何時發出 | 管道（預設路由） |
|---|---|---|
| `info` | 僅供參考（`board-notify send --level info …`） | slack |
| `warn`（**L1**） | 有 session 需要你、有新的決策、用量 ≥ 80% | slack **並 @-mention** + desktop |
| `high`（**L2**） | 10 分鐘後仍未確認、用量 ≥ 90%（「準備切換帳號」） | + **email** |
| `urgent`（**L3**） | 30 分鐘後仍未確認（asker 的請求除外，見下方）、權限提示 10 分鐘未確認、**production gate**（立即 urgent）、用量 ≥ 95%、達到用量上限 | + **line**、sns、webhook |

- **確認就會停止升級**。決策離開 `pending`（不論在哪裡回答）、session 離開 needs-you，或上限事件結束時，
  告警會自動確認。要手動確認，執行 `board ack 'session:API:*'`（或 `board-notify ack …`），可以用萬用字元。
  key 的格式像 `decision:<id>`、`owner_call:digest`、`session:<code>:needs-you`、`limit:<hit_at>`、`usage:<window>:<threshold>`，
  以及下面的資源與 operator key。
- **看板連結**：設定了 `board_url`（或 `BOARD_PUBLIC_URL`）時，每則告警都會連到看板上對應的項目
  （`<board_url>/?d=<decision id>`、`?c=`、`?m=`，或看板首頁）。請見「在手機上開啟看板」，以及契約文件的
  「Board links in alerts」。
- **去除重複**：同一個 key 在同一個等級最多只送一次。仍未關閉的告警，要過了 `repeat_minutes`（預設 60）
  才會以相同等級重送。用量告警在每個重設週期裡，每個門檻只觸發一次。
- **asker 的請求**（不是 FYI、production gate 或紅線的 owner's call）最高只升到 `owner_call.max_level`
  （預設 `high`，不會到 urgent），而且不重送：建立時送一次，每升一級送一次。改由一則彙整告警
  （`owner_call:digest`，「N 個 asker 的請求在等你決定」，附上最舊的等了多久；只算這些被限制的請求）在
  `owner_call.digest_hours` 的每個整點送出（預設 `[9, 17]`，當地時間；`[]` 表示不送），條件是其中有請求在
  那個整點之前就在等。等級是 `owner_call.digest_level`（預設 `warn`，不寄 email；不會超過 `max_level`）。
  確認（ack）這則彙整後，當天不再送。production gate、紅線和一般 board ask 照原本的規則升級；FYI 只送一則 info。
- **勿擾時段**（預設關閉）：設定 `quiet_hours: "23:00-08:00"`（當地時間）時，只會送出 `urgent`。
  其他告警都會先保留，等勿擾時段結束再送，除非期間已經被確認。
- **第一次執行：**`board-collect --baseline` 會建立 snapshot，並把所有已經存在的狀況都確認掉，
  不送出任何告警。所以在一台忙碌的機器上安裝時，不會因為舊的 needs-you session 和決策而把你吵醒。
  只要 `alerts.json` 還不存在，它就會自動執行（透過 `fleet-up` 或收集器）。
- 每一次送出嘗試都會記錄到 `events.jsonl`（`type: "alert"`、管道、等級、ok/error），絕不包含機密值。
  `board-notify status` 會顯示尚未關閉的告警和哪些管道已啟用，同樣不顯示值。

### 管道

只有在 `$BOARD_CONFIG_DIR/.env` 裡設定了對應變數，管道才會啟用（行程的環境變數優先於檔案）。
所有變數都列在 `.env.example`。

| 管道 | 需要 | 說明 |
|---|---|---|
| `slack` | `SLACK_WEBHOOK_URL`、`SLACK_MENTION`（`<@your member id>`） | 讓手機震動的是 mention。標題和內文都會**跳脫**（`&`、`<`、`>`），所以 session 傳來的文字無法注入 mention 或連結。只有你自己設定裡的 `SLACK_MENTION` 會以標記語法送出，也只有一般的 `http(s)` 網址會變成連結 |
| `desktop` | 不需要；`ALERT_DESKTOP=0` 可關閉 | WSL（`powershell.exe` toast）、Linux 上的 `notify-send`，或 macOS 通知。盡力而為，絕不阻塞 |
| `email` | `SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`SMTP_FROM`、`ALERT_EMAIL_TO` | 任何 SMTP 伺服器皆可，**只走 TLS**：port 465 用 SSL，其他 port 一律要求 STARTTLS。伺服器不提供 STARTTLS 就不會送出。`SMTP_SECURITY=ssl\|starttls` 可強制指定模式。`none`（明文）只在**沒有**帳密時才接受，登入資訊絕不會以未加密方式送出。**不相容變更**：以前在 465 以外的 port、不支援 STARTTLS 的伺服器會收到明文郵件（連同登入資訊）；現在會直接失敗，除非你設定 `SMTP_SECURITY=none` 並移除帳密，或改用 TLS |
| `line` | `LINE_CHANNEL_ACCESS_TOKEN`、`LINE_TO`（使用者或群組 ID） | LINE Messaging API 推播。注意你方案的每月推播額度 |
| `sns` | `AWS_SNS_TOPIC_ARN`，加上設定好的 `aws` CLI | 在 topic 上訂閱 SMS 或 email |
| `webhook` | `ALERT_WEBHOOK_URL`，`ALERT_WEBHOOK_AUTH` 選用 | 通用的 JSON POST：推播服務、事件管理工具的事件橋接，或你自己的轉發服務 |

**設定步驟**

1. **Slack：**
   - 為一個你會看的頻道建立 incoming webhook。**私人頻道也可以**：以該頻道成員的身分建立 webhook，
     並在 Slack app 的 *Incoming Webhooks* 頁面選擇那個頻道。
   - 把 `SLACK_MENTION` 設成你自己的 member ID（`<@U…>`）。一般的頻道貼文通常不會推播到手機，
     但 mention 會。
   - 拿不到 member ID？incoming webhook 無法查詢 member ID。改用 `SLACK_MENTION=<!channel>`
     （通知頻道所有成員），或 `<!here>`（只通知目前在線的成員）。兩者都會強制觸發手機推播。
2. **Email**：使用應用程式專用密碼，絕不要用主要密碼，並寄到手機收得到的信箱。
3. **LINE**：建立 Messaging API channel，簽發長期的 channel access token，把該帳號加為好友
   （或加入群組），再把你的使用者或群組 ID 填入 `LINE_TO`。
4. **SNS／webhook**：選用，用於 SMS 或事件管理工具。
5. 在整晚依賴之前，**先測試每個管道**：
   ```bash
   board-notify test --channel slack     # also: desktop, email, line, sns, webhook; --level to pick a level
   board-notify status                   # enabled channels and open alerts
   ```

這些值全都是機密。它們只存在於被 gitignore 的 `.env`，絕不會被印出，也不會寫進看板資料庫。

### 原則：路由、勿擾時段、門檻

原則依下列順序合併（後面的優先）：

1. 內建預設值，
2. `$BOARD_CONFIG_DIR/alerting.yaml`（如果存在；可以是 `alerting:` key 或直接寫區塊內容），
   讓一台機器不必動 `fleet.yaml` 就能保有自己的原則，
3. `fleet.yaml` 裡的 `alerting:` 區塊。

```yaml
alerting:
  routes:                     # level -> channels (defaults shown)
    info:   [slack]
    warn:   [slack, desktop]
    high:   [slack, desktop, email]
    urgent: [slack, desktop, email, line, sns, webhook]
  quiet_hours: "23:00-08:00"  # default: off
  repeat_minutes: 60          # 0 = never repeat
  escalate_minutes: {high: 10, urgent: 30, permission_urgent: 10}
  thresholds: [80, 90, 95]    # usage % -> warn / high / urgent
  min_level: {}               # triage floors, e.g. {all: warn, email: high}; `board notify-level` overrides
  presence: {reduce: true, min_level: high, window_seconds: 120, idle_seconds: 900}
  owner_call: {max_level: high, digest_hours: [9, 17], digest_level: warn}   # asker requests: cap, daily digest
```

<a id="quieting-the-board-mute-triage-presence"></a>

### 讓看板安靜下來：靜音、分級、在場

像 Slack 一樣控制哪些通知會**推播**給你。看板本身永遠顯示全部內容，告警照常升級，每一則被擋下的推播
都會記錄在 `events.jsonl`（`type: "alert-suppressed"`，原因是 `muted:<channel>`、`muted:all`、
`below_min_level` 或 `owner_present`），不會悄悄消失。

**靜音**某個管道（`slack`、`desktop`、`email`、`line`、`sns`、`webhook`）或 `all`，可以設定一段時間，
或直到你取消為止：

```bash
board mute slack --for 1h            # 30m, 4h, 2d ... (at most 30 days)
board mute all --until 08:00         # the next 08:00 local time; an ISO time works too
board mute email                     # until `board unmute email`
board mute all --include-urgent      # everything, urgent too: total silence
board unmute all                     # removes every mute
board mute status                    # what is muted, floors, presence, who is watching
```

**分級**：每個管道和「全部」各有一個最低等級。管道採用兩者中較嚴格的那一個；`default` 會移除你的設定
（改用 fleet.yaml 的 `alerting.min_level`，沒有就是 `info`）：

```bash
board notify-level slack high        # Slack only high and urgent
board notify-level email urgent      # email only urgent
board notify-level all high          # everything only high+
board notify-level slack default
```

**你在看的時候**。當某位核准者開著自架看板、頁面可見而且正在使用（最近 2 分鐘內有心跳，最近 15 分鐘內
有點擊、觸控、捲動或按鍵），低於 `high` 的推播會被擋下，因為你已經看得到了。升級計時器照常跑：你一離開，
還沒處理的項目會照常升級並通知你。用 `board notify-presence off` 關閉，或用
`board notify-presence on --level urgent` 改等級。

**突破規則**。

- 預設情況下，`urgent` 會突破所有靜音和在場減量：production 關卡、用量上限、用量 ≥ 95%、權限提示放了
  10 分鐘、任何項目放了 30 分鐘，或任何 `board-notify send --level urgent`。分級也擋不住它，因為 urgent
  是最高等級。（operator 沉默告警 `operator:stale` 從 high 開始，30 分鐘後升為 urgent 時就會突破。）
- 只有**加上 `--include-urgent`** 的靜音才擋得住 urgent。這是明確的「全部靜音，包括 urgent」開關；
  請搭配到期時間使用。
- 勿擾時段（`alerting.quiet_hours`）仍然疊加生效：urgent 以外的項目會先保留，之後再送出。
- 靜音結束時不會補送任何東西。仍然開著的告警會在下一次升級（或每小時的重送）時，依當下的規則送出。
- `board notify` 的訊息算是 Slack 上的 `info`，同樣遵守這些規則。`board-notify test` 刻意忽略它們。

**在看板上**。**Notifications** 按鈕打開同一組控制項：全部靜音（1 小時、4 小時、到 08:00、直到我取消，
可選擇包含 urgent）、每個管道的靜音和最低等級、「全部」的等級，以及「我在看的時候減少推播」。橫幅會顯示
哪些管道被靜音（例如「Slack muted until 14:00」）以及 urgent 是否仍會突破。在自架看板上只有核准者能修改
（`POST /api/notify-prefs`，以 `--by board:<you>` 執行上面的指令）；在 Artifact 看板上是唯讀的，由
operator 鏡像到 `meta/notify`。

設定存在 `$BOARD_HOME/notify-prefs.json`；`board-notify status` 顯示實際生效的狀態，不會印出任何憑證。
詳見合約的「Notification controls」。

### 系統資源與沉默的 operator

收集器也會每 15 秒取樣一次這台機器（`lib/resources.py`，不花 token）：記憶體、swap、記憶體壓力（PSI）、
負載、磁碟、OOM kill，以及每個 session 正在跑什麼，包括 teammate。teammate 是 session 在額外 tmux pane
裡啟動的獨立 `claude` 程序（`--agent-id`）；停下來卻沒關掉的，常常每個佔 250–400 MB。看板上有
**System 系統** 方塊和 **Resources 資源** 區塊，閒置的 teammate 會被標出來。看板**從不停止任何程序**；
它只告訴你，由 session 自己停掉自己啟動的程序。

| Key | 等級 | 時機 |
|---|---|---|
| `res:mem`、`res:swap`、`res:disk:<id>` | warn → high | 超過 `resources.thresholds`（有遲滯，需連續 2 次取樣；swap 只在記憶體吃緊時才算）；未處理時每小時重送。記憶體告警會先列出可回收的閒置 teammate |
| `res:oom:<count>` | high | 核心的 OOM killer 觸發了 |
| `res:idle-teammates:<code>` | info（記憶體吃緊時為 warn） | session 的 teammate 閒置超過 `resources.teammate_idle_minutes`（30） |
| `operator:stale` | high → 30 分鐘後 urgent | `serve.enabled` 時：operator 的 heartbeat 超過 10 分鐘，或 `board-serve --watch` 沒在跑，而且有回答或訊息等著轉送 |

`operator:stale` 補上了 operator session 悄悄掛掉的缺口：以前只有頁面上的橫幅會顯示。原始數字存在
`resources.json`；snapshot 只帶等級，所以 operator 的 Monitor 不會每次取樣都被叫醒。`board resources`
印出最近一次取樣，`board doctor` 顯示這個平台能取得哪些指標（macOS 和其他平台改用 `ps`；讀不到的會標示為
不可用）。用 `resources.enabled: false` 關閉。

## 在用量上限下運作

operator 是一個 LLM session。帳號碰到 **5 小時或每週用量上限**時，operator 會停下來，看板也會凍結。
這套系統的設計是讓降級狀態看得見：

- **心跳橫幅**。operator 每一輪都會寫入 `meta/operator.heartbeat_at`。超過 10 分鐘沒有更新，頁面就會顯示紅色的
  「operator offline since HH:MM」橫幅，並把回答按鈕變灰。回答仍會被儲存，等 operator 回來後再轉發。
- **告警照常運作**。收集器和 `board-notify` 都不耗 token。上限事件開始時，它們會送出一則 `urgent` 的
  「usage limit hit, resets ~HH:MM, N decisions pending」告警，並持續為 needs-you 的狀態轉換和決策升級告警。
  看板凍結期間，告警加上 tmux 就是你的溝通管道。
- **容錯移轉**。另一個帳號上的 session，如果是看板的 **Editor**（以 email 邀請；絕不要把看板開放給整個組織編輯），
  並且在**同一台機器**上（因為 operator 必須跟 worker 在同一處執行），就可以對同一個網址執行
  `prompts/board-operator.md` 來接手。原本的 operator 回來後，看到比自己更新的心跳，就會保持被動。
- **追進度**。恢復後的第一輪會重寫每個 session、轉發每個已回答的決策，並送出每則新訊息，從最舊的開始。
- **上限事件**。hook 看到 `StopFailure`，或看起來像用量上限的通知文字時，會記錄
  `$BOARD_HOME/limit.json`。事件在下一個 `PreToolUse` 或 `Stop` 時結束（表示 session 真的又在跑了）。
  它**不會**在 `UserPromptSubmit` 時結束，因為在受限的 session 裡輸入提示，不代表上限已經解除。
  `board limit` 顯示目前的事件，`board limit --clear` 則手動結束它。

<a id="usage-meter-see-the-limit-coming"></a>

### 用量計：提早看到上限

Claude Code 會把 `rate_limits.five_hour` 和 `rate_limits.seven_day`（`used_percentage`、
`resets_at`）傳給 statusline 指令。`scripts/install.sh` 會用 `hooks/board-statusline-tap.sh`
包住你現有的 statusline 指令（你的指令會移到 `BOARD_STATUSLINE_NEXT`；其他 `statusLine` 設定都保留）：

- tap 會把 `$BOARD_HOME/usage.json` 寫成
  `{five_hour:{pct,resets_at}, seven_day:{pct,resets_at}, updated_at, session_id}`，其中 `pct`
  介於 0 到 100，`resets_at` 是以毫秒為單位的 epoch 時間。它以原子方式在背景寫入，而且只在輸入帶有
  rate limits 時才寫。
- 接著它用完全相同（逐位元組一致）的輸入執行你的指令。statusline 的輸出和結束狀態都跟以前一模一樣，
  額外負擔只有幾毫秒。沒有 `jq` 時，它就直接把輸入原樣傳下去。
- `scripts/install.sh --uninstall` 會還原你原本的 `statusLine` 設定。

| 用量（5 小時或每週） | 告警 | 看板 | 意義 |
|---|---|---|---|
| ≥ 80% | L1 `warn`：「5h usage 82%, resets ~14:20, heads up」 | 用量計會顯示 | 留意一下 |
| ≥ 90% | L2 `high`：「5h usage 90%, resets ~14:20, prepare to switch account」 | 琥珀色的 **Prepare to switch account** 橫幅 | 準備好第二個帳號 |
| ≥ 95%，或達到上限 | L3 `urgent`：「weekly usage 95%, resets Mon 09:00, switch account now」 | 紅色橫幅 | 立刻切換 |

把滑鼠移到用量計上或聚焦它（手機上點一下），會顯示詳細資料：兩個區間的已用百分比和重設時間、最後一次
回報用量的時間、達到的門檻，以及 session 使用的帳號。帳號來自 `~/.claude.json`（只取
`oauthAccount.emailAddress` 和 `organizationName`，絕不讀 token），而且**只有 owner 看得到**（`fleet.yaml`
的 `owners`；沒設定 owners 時由核准者代替）。不是 owner 的核准者、提問者、其他人，以及 Artifact 看板的
所有檢視者，都只會看到「帳號：已隱藏」。用 `BOARD_SHOW_ACCOUNT=0`
或 `fleet.yaml` 的 `usage: {show_account: false}` 關閉。

頁首其他的方塊、計數和標籤也用同樣的方式說明自己（滑鼠移上、聚焦或點一下；按 Escape 或點別處關閉）：
**Needs you** 列出在等的事，等最久的在前，並附上前往最久那一項和決策區的連結；**Working**、**Done / idle** 和
**Offline** 列出各 session 以及在這個狀態多久；**System** 顯示記憶體、swap、負載和磁碟的等級、OOM kill、
重度工作、閒置 teammate 和取樣時間，並附上前往資源區的連結；operator 標籤顯示最後心跳、operator watch 是否執行，以及這是哪一種看板；
**主人不在**和通知標籤顯示從何時開始、由誰設定、待決共識，以及每個管道的靜音或最低等級。

門檻可以設定（`alerting.thresholds`）。每個門檻在每個重設週期只觸發一次。頁面會同時顯示兩個用量計
（5h 和 7d）以及重設倒數。用量計反映的是最後一次繪製 statusline 的那個 session。同一台機器上有兩個帳號時，
它可能顯示其中任何一個。

**消耗速度。** 收集器也會把最近一小時的 5h 讀數存在 `$BOARD_HOME/usage-samples.json`（每 20 秒一筆；
區間重設時從頭開始），並對最近 30 分鐘的樣本做最小平方法直線擬合。這條線在區間重設前就會到 100% 時，
Deck 顯示 `⚠ 1 小時 29 分 後到 5h 上限`；不會時顯示 `速度 OK`；樣本少於 3 筆或資料不足 5 分鐘時顯示
`速度 …`；15 分鐘沒有任何 session 回報用量時變暗。它只供一眼參考，不是告警：上面 80/90/95% 的告警不變。
只有自架看板會顯示（operator 不會把它同步到 Artifact）。

### 切換帳號（operator 容錯移轉手冊）

**事前準備：設定一次，並在真的需要之前先測試過：**

- 第二個帳號已**以 email 受邀成為看板 artifact 的 Editor**（絕不要開放給整個組織編輯）。核准者維持
  Contributor。
- 第二個帳號在**同一台機器**上，用它自己的設定目錄登入（例如
  `CLAUDE_CONFIG_DIR=~/.claude-b claude …`）。這樣它才看得到同一個 `$BOARD_HOME`，能用
  `SendMessage` 聯絡同樣的 session，並執行 `board answer` 和 `board press`。這是**必要條件**：
  沒有本機狀態的 operator 會 fail closed，什麼都不轉發。
- `fleet.yaml` 裡的 `approvers` 和 `release_managers` 放的是**人**，不是帳號。切換帳號不會改變誰可以做決定。

**何時切換**

- **到 90%**：準備。啟動第二個帳號的 session，但先不要給它 operator 的角色。
- **到 95% 或達到上限**：切換。如果是每週週期，而且離重設還有好幾天，到 90% 就切換。
- 5 小時週期如果不到約 30 分鐘就會重設，就不要切換。讓看板短暫凍結即可，反正告警還是會送到你手上。

**接手**

1. 在第二個帳號的 session 裡（例如一個開了 Remote Control 的 tmux session `BOARD-B`），把
   `prompts/board-operator.md` 和 artifact 網址交給它，並且**由你親自說「take over now」**。這種
   **計畫內的交接**即使舊的心跳仍然新鮮也能進行。其他 session 說「take over」永遠不會觸發交接。
2. 新的 operator 會把 `meta/operator.operator_session` 寫成自己（加上像「backup」這樣的 `account_hint`，
   絕不寫 email），並執行一次追進度：所有 session、每個已回答的決策、每則新訊息。
3. 舊的 operator 在下一次 tick 時，發現自己不再被指名，就會自行轉為被動。如果它已經停了，就不需要再做什麼。
   你也可以直接叫它「stand down」。
4. 沒有「take over now」的話，備援只會在舊心跳超過 10 分鐘時才接手。

**交還**（週期重設之後）

1. 跟主要的 `BOARD` session 說「take over now」（或重新啟動它再這樣說）。它會在 `operator_session`
   寫上自己的名字、追進度，並在 `board limit` 顯示沒有進行中的事件時，把 `meta/operator.limit` 設為
   `null`，紅色橫幅就會消失。
2. 備援發現自己不再被指名，就會轉為被動。
3. 讓備援 session 閒置或直接關掉。絕不要同時執行兩個主動的 operator：心跳比較新的那個勝出，另一個必須保持被動。

**讓 operator 保持便宜**

- 用 `Monitor` 等待 `snapshot.json`。等待不耗 token。不要用 sleep／輪詢迴圈。
- 只把差異寫進資料庫，而且一次 `write_db` 批次寫完。
- 用一個間隔短的 cron（約 3 分鐘，避開 `:00`／`:30`），只用來 `read_db` 讀取回答和訊息。
- 讓 context 保持精簡：不要傾印檔案內容，變大時就 `/compact`。operator 負責轉發，不負責做事。

### 額度恢復後讓 session 繼續

額度用完時，每個 session 都會停在 Claude 的某個上限畫面：「What do you want to do?」對話框、等待自動繼續
（「Continuing automatically at 3pm · Esc to cancel」），或是「Usage limit reached」下方空著的輸入框。
換了帳號（或額度重置）之後，可以一次讓它們全部繼續，不必逐一進每個 pane：

```bash
board resume --all --dry-run     # 哪些 session 停在上限，以及各自第一步會送的按鍵
board resume --all               # 讓它們繼續；其他 session 會略過，不送任何按鍵
board resume API WEB             # 只處理這幾個 session
```

它會先讀取 pane，再送出最少的按鍵：用 Escape 關掉對話框（等同對話框自己的「Stop」；絕不選列，因為有些選項會花錢或換帳號），
或取消等待；接著輸入繼續用的提示（`fleet.yaml` 的 `limit_resume.prompt`，預設為「Quota is available again.
Continue where you left off.」），確認輸入框裡的文字無誤後才按 Enter。每按一個鍵都會重新讀取 pane，
遇到任何預期外的畫面就停下。它只認 Claude 自己的上限通知，助理回覆裡單純提到上限的文字不算；畫面不是已知的
上限狀態時，什麼都不送（exit 3）。每次嘗試都會記錄在 `events.jsonl`。

在看板上，停在上限的 session 會顯示 **用量上限** 標籤（collector 每 30 秒看一次 pane），主人則可以在
卡片詳情裡按 **繼續**，或在橫幅上按 **全部繼續**，兩者都有確認步驟；全部繼續只處理橫幅上列出的 session。畫面的比對樣式放在 `fleet.yaml` 的
`limit_resume`；Claude Code 改版換了畫面時再調整。詳見 [docs/contract.md](docs/contract.md) 的
「Resume after a usage limit」。

### 切換帳號後讓 session 繼續

這台機器的 Claude 登入帳號一換，每個執行中的 session 下一輪都會停在 Claude Code 的「This session
belongs to another account」對話框。兩個帳號屬於同一個組織時，可以讓它們改用目前登入的帳號繼續：

```bash
board resume --account --all --dry-run   # 哪些 session 停在對話框，以及各自會送的按鍵
board resume --account --all             # 讓它們繼續；其他 session 會略過
board resume --account API               # 只處理這個 session
```

它會把反白移到「Continue, and don't ask again」，讀回畫面確認後才按 Enter；接著在分享歷史的確認畫面
（預設反白在「Go Back」）用同樣的方式選「Continue」。它絕不送 Escape（那會結束 Claude Code），也絕不在
「Exit Claude Code」、「Change login」、「Copy to …」或「Go Back」上按 Enter。組織不同或讀不出組織時會拒絕，
請到 session 裡自己回答。帳號名稱和組織只在記憶體裡比對，不會儲存、記錄或顯示，只留下「是否相同」。

在看板上，這種 session 會顯示 **切換帳號：等待繼續**，並算成需要你處理；主人可以在詳情裡按
**用這個帳號繼續**，或在橫幅上按 **全部用這個帳號繼續**，兩者都有確認步驟。operator session 停在對話框時，
「Operator 離線」和「operator watch」橫幅也會說明。session 停在對話框超過 10 分鐘時會送一則 `warn` 告警
（`account_switch.alert_minutes`；設成 `0` 就不發告警，看板仍會顯示）。比對樣式在 `fleet.yaml` 的
`account_switch`。比對樣式認不出的對話框（例如新版 Claude Code 改了文字或順序）看板完全看不到：
session 看起來像閒置，也不會告警，請直接到 session 裡回答，再調整比對樣式（`board resume --account --scan`
會列出每個 pane 被判讀成什麼）。詳見
[docs/contract.md](docs/contract.md) 的「Continue after an account switch」。

<a id="two-channels-self-hosted-and-artifact-recommended-both"></a>

## 兩種通道：自架與 Artifact（建議兩者並用）

看板頁面（`artifact/board.html`）有兩個資料轉接器（adapter），載入時會選擇其中一個：

| adapter | 資料 | 何時使用 |
|---|---|---|
| **local** | `$BOARD_HOME`，透過 `bin/board-serve` | 由 `board-serve` 提供頁面時，它會注入一個 `board-mode` meta 標籤 |
| **claude** | claude.ai Artifact 資料庫，由 operator 寫入 | 以已發布的 Artifact 開啟時 |
| demo | 內建的範例資料 | `?demo=1`，或「Preview with demo data」按鈕 |

所以同一個頁面提供兩種通道：

| | 自架：`board-serve` + Cloudflare Tunnel + Access | claude.ai Artifact 看板 |
|---|---|---|
| **帳號依賴** | 不依賴 claude.ai。需要一個 Cloudflare 帳號（免費方案即可）和託管在上面的網域 | 擁有該 artifact 的 claude.ai 帳號；每位核准者都要有存取權 |
| **Token 成本** | 顯示即時狀態和按下權限提示都不耗 token。operator 只在轉發問題和訊息時才花 token | operator 同步每一個變更都要花 token，再加上它的 cron tick |
| **在用量上限下能否運作** | 可以：即時狀態，Allow／Deny 會立刻按下。問題則等 operator 處理 | 凍結（顯示資料過時橫幅）。回答會排隊，直到有 operator 回來 |
| **機器關機時能否連上** | 不能 | 不能：頁面打得開，但只會顯示最後一次同步的狀態，也不會轉發任何東西 |
| **驗證模式** | Cloudflare Access（email one-time PIN 或你的 IdP）→ 經過驗證的 Access JWT 裡的 email，對照 `approvers` 檢查。本機上的任何行程則是 `local`（僅限單一使用者的主機） | claude.ai 分享。核准者是 Contributor，只能寫入自己的 `answers/<user id>/`。operator 從這個路徑取得身分 |
| **設定工作量** | 大約 15 分鐘：一條專用的 tunnel、一個 Access application、`fleet.yaml`（`scripts/expose-cloudflare.sh` 會印出每個步驟） | 透過 operator 發布一次，再分享連結 |

機器關機時兩種通道都無法使用，因為 session、`$BOARD_HOME` 和 operator 全都在那台機器上。
要做到這點需要雲端版本，而目前還沒有。

### 擇一使用，或兩者並用

- **只用自架**。完全不牽涉 claude.ai 帳號。設定 `serve.enabled: true`，要在手機上用的話再設定
  `serve.tunnel`。以 local 模式執行 operator（`prompts/board-operator.md` 第 9 節）。
- **只用 Artifact**。這是最初的架設方式：operator 同步到 Artifact，並從那裡轉發。
- **兩者並用（建議）**。兩種通道讀寫同一個 `$BOARD_HOME`。不論從哪一邊回答，都會經過 `board answer`，
  所以先到先贏，另一邊則顯示結果。`board-serve` 一定能用。operator 只在連得到 Artifact 時才同步過去
  （否則改為只用本機，第 1a 節），並用 `board-serve --watch` 轉發自架看板上的回答。即使 claude.ai
  帳號碰到上限或失去存取權，你的手機仍然可以繼續用。

**尚未支援（未來工作）：**

- **在 Artifact 看板上讓核准者傳訊息**。訊息是共用文件，所以在那裡只有 Editor 能送出訊息，
  核准者（Contributor）只能回答。若有一個 `messages/{self}` 寄件匣，由 operator 複製到 `messages/`，
  核准者就不必成為 Editor 也能傳訊息。
- **雲端版本**，讓機器關機時也能連上看板。

### 自架看板

```bash
bin/board-serve --check      # listeners, Access settings, who may answer
bin/board-serve              # local: http://127.0.0.1:39410
```

或者讓 `fleet-up` 在 tmux session `switchboard` 的 `serve` 視窗裡啟動它（`serve.enabled: true`）。
只有 port 已經有回應，或某個 `serve` 視窗裡確實在跑 board-serve（還在啟動中）時，它才會略過。
tmux-resurrect 還原出來的空 shell `serve` 視窗不算數：fleet-up 會在第一個閒置的視窗裡重新啟動 board-serve
（`respawn-window -k`），忙碌中或多出來的視窗則保持原樣。

- **即時且不耗 token。**`board-serve` 讀取 `$BOARD_HOME`，並透過 Server-Sent Events 把每個變更推送到開著的頁面。
  回到分頁時（切回來、從睡眠喚醒、重新連上網路），頁面會追上最新狀態：重新讀取一次狀態；離開很久的話則改開
  一條新的串流（第一個 frame 就是完整狀態），所以串流悄悄停住時，已經回答的決策也不會一直留在畫面上。
- **權限提示不需要 operator**。Allow／Deny 會先執行 `board answer`（核准者檢查），再執行
  `board press CODE allow|deny --expect TOOL_USE_ID`。卡片會變成 `relayed`；如果提示已經不在，則變成
  `stale`。摘要被截斷的請求只能在 session 裡允許。
- **問題和關卡**以 `board answer --by <identity>` 記錄。operator 以事件驅動的方式轉發
  （在 `Monitor` 裡執行 `board-serve --watch`），不需要 cron。
- **訊息**寫到 `$BOARD_HOME/messages/<id>.json`，回覆則寫到 `messages/<id>/replies/`。

**兩個監聽器，兩種身分**。兩者都綁定在 127.0.0.1：

| 監聽器 | port | 誰連得到 | 身分 |
|---|---|---|---|
| local | `serve.port`（39410） | 這台機器上的任何行程：你的瀏覽器、腳本、其他作業系統使用者 | `local`。帶有任何 proxy 或 Cloudflare header（`X-Forwarded-For`、`Forwarded`、`Cf-Connecting-IP`、`Cf-Ray`……）的請求一律拒絕 |
| tunnel | `serve.tunnel.port`（39411） | 只有 cloudflared（把 ingress 指到這裡） | **經過驗證**的 `Cf-Access-Jwt-Assertion` 裡的 `email`：以你團隊的金鑰驗證 RS256，並檢查 audience（`aud`）、issuer 和有效期限。絕不會是 `local`。單憑 email header 毫無作用 |

缺少 `hostname`、`team_domain`、`aud` 或 python 的 `cryptography` 模組時，tunnel 監聽器會**拒絕啟動**。
沒有「信任 header」模式，因為 cloudflared 跟其他本機行程一樣是從 127.0.0.1 連進來，而 header 的可信度
只取決於設定它的那一站。

**對外開放。**`scripts/expose-cloudflare.sh` 預設是 dry run。加上 `--apply` 時：

- 除非有 Cloudflare Access application 涵蓋這個主機名稱（所有路徑），否則拒絕執行。設定了
  `CLOUDFLARE_API_TOKEN` 和 `CLOUDFLARE_ACCOUNT_ID` 時會透過 API 檢查；否則由你在主控台確認後加上
  `--access-checked`。
- 它要求看板使用**專屬的 tunnel**，如果該 tunnel 已經被其他 cloudflared 設定檔使用，就會拒絕。
- 它只寫自己的設定檔（`~/.cloudflared/agent-switchboard-<tunnel>.yml`），絕不修改 `config.yml`
  或其他 tunnel 的 ingress。

兩個監聽器共同的**其他防護**：

- 只服務監聽器自己的 `Host` 名稱，藉此擋下 DNS rebinding。
- POST 需要 `X-Board: 1`，以及來自監聽器自身來源的 `Origin`（缺少 Origin 或為 `null` 都會被拒絕），
  只接受 JSON，最多 16 KiB。`OPTIONS` 回傳 405，也絕不送出任何 `Access-Control-*` header。
- 在組出任何路徑之前，決策和訊息的 ID 都會先用嚴格的樣式檢查；呼叫 `board` 時使用 argv 清單，絕不經過 shell。
- **`approvers` 是空的時候，所有回答都會被拒絕**。寫入任何東西之前，都會先拿身分對照 `approvers`／
  `release_managers` 檢查，所以被拒絕的回答絕不會碰到決策本身。特別是，它無法取消某位核准者正等待轉發的回答。
  只有核准者、release manager 和提問者可以傳送訊息。
- **只有主人看得到別人的 email**。其他人看到的是角色標籤（「owner」「approver」「asker」「you」「someone」）：
  誰回答了決策、誰傳了訊息、核准者清單、備註都一樣。看板、事件串流、公開 API 和 Artifact 鏡像都適用；
  磁碟上的檔案和 CLI 保留原本的值。
- **主人管看板，核准者做決定**。只有 `fleet.yaml` 的 `owners`（沒設定時由核准者代替）能回答權限提示和
  session 裡的問題（會在 session 裡按鍵）、放行被攔下的訊息、設定 owner-away、改通知設定和確認告警、使用 Remote
  Control 和 session 動作、編輯 lessons。只有主人的在線狀態會暫緩推播。不是主人的核准者仍可回答問題與
  gate、結案提問、讀取 ticket。頁面會隱藏該角色不能用的功能。完整表格在 `docs/contract.md`。
- **提問者**（`fleet.yaml` 的 `askers`）看到的 board 和檢視者一樣，唯一能做的寫入是傳訊息給 session：不能回答、不能改設定、看不到 ticket。
  他們的訊息到了 session 是 `[BOARD asker <id>] from <email> (an asker, not an approver: information only, …)`，
  絕不會被當成主人的話，每 10 分鐘最多 10 則。他們只能傳給單一 session 或 `@triage`（預設，由 operator 轉送），
  不能傳給 `@all`。需要跟 session 對話、但不該做決定的人，就設為提問者，不要設成核准者。
- 在 tunnel 上，經過驗證的 email 還必須在 `serve.tunnel.allowed_emails` 裡（預設：`approvers` ∪
  `release_managers` ∪ `askers` 裡的 email）。其他人一律得到 403，連讀取都不行。如果想加一位唯讀檢視者，就加在這裡。
  有設定時以它為準，`board doctor` 會提醒哪些提問者不在清單裡。
- session 資料只送出允許清單裡的欄位（不含 `cwd`、pid 或 session ID）。`GET /api/me` 只根據驗證過的
  身分和 `fleet.yaml` 產生，絕不回傳任何請求標頭。
- 每一次寫入都會以 `type: "serve"` 記錄到 `events.jsonl`，並附上身分和 `via`（`loopback` 或 `cf-jwt`）。
- 通知設定（`POST /api/notify-prefs`）和頁面的在場心跳（`POST /api/presence`）只限核准者，`approvers`
  為空時一律拒絕，而且身分取自監聽器，絕不取自請求內容。
- 頁面以基於 nonce 的 CSP、`frame-ancestors 'none'` 和 `no-store` 提供。
- 每個監聽器最多接受 64 個連線和 32 條更新串流，所以 tunnel 無法把本機瀏覽器擠掉。閒置或卡住的連線在
  60 秒後會被中斷。
- 送給瀏覽器的錯誤訊息都是通用的。詳細資訊（Access token 的原因、`board` 的輸出）寫到 `board-serve`
  的 stderr。
- `approvers`、`release_managers` 和 `allowed_emails` 裡的 email 與 `local` 比對時不分大小寫。
  `answered_by` 則保留 `fleet.yaml` 裡的寫法。

**`local` 真正的意思。**`local` 不是一個人，而是這台機器上**任何**連到 127.0.0.1:`serve.port`、
並送出正確 `Origin` 和 `X-Board: 1` header 的**行程**，在共用主機上這也包括腳本和**其他作業系統使用者**。
在單一使用者的工作站上，那就是你。在**多使用者的主機上，不要把 `local` 列進** `approvers` 或
`release_managers`。改填你的 email 並透過 tunnel（經 Access 驗證）回答，或乾脆不要在那台主機上執行
`board-serve`。

**誰是核准者：兩種命名空間**。在自架看板上，`approvers` 和 `release_managers` 放的是來自 Cloudflare
Access 的 **email**，以及字面上的 **`local`**（這台機器上的瀏覽器，只有列出時才算數）。在 Artifact
看板上，放的是 **claude.ai 使用者 ID**，它是不透明的，而且每個組織各不相同。兩者彼此永遠對不上，所以兩種通道
並用時，同一個人要用兩種形式都列出來：

```yaml
approvers: [local, you@example.com, <your claude.ai user id>]
release_managers: [you@example.com, <your claude.ai user id>]
```

### 加到主畫面（iPhone）

自架看板可以安裝成主畫面 app。`board-serve` 提供圖示（`artifact/icon.svg`、`favicon.png`、
`apple-touch-icon.png`、`icons/icon-{192,512}.png`）和 `manifest.webmanifest`（standalone，起始網址
`/`），並在頁面加上對應的 head 標籤。這些檔案和頁面走同樣的 Host 與身分檢查：透過 tunnel 時，
它們和其他內容一樣在 Cloudflare Access 後面。

1. 在 Safari 開啟看板的 tunnel 網址，並且**先登入 Cloudflare Access**。Safari 抓圖示時會帶
   Access cookie；manifest 連結加了 `crossorigin="use-credentials"`（不加的話 manifest 會在沒有
   cookie 的情況下抓取），所以登入前就加入的話，存到的會是 Access 登入頁，不是看板。
2. 分享 → **加入主畫面**。app 會以全螢幕開啟。狀態列是 `black-translucent`，所以頁面在它底下
   放一條深色帶，標題和頁面底部也會避開瀏海和 Home 指示條。
3. Access 工作階段過期時，app 會再顯示 Access 登入頁，在那裡登入即可。

Artifact 頁面無法提供同層的檔案，所以只有以 `data:` URI 內嵌的 favicon，沒有 manifest。
`scripts/render-icons.py` 用 headless Chromium 從 SVG 產生 PNG。

**沒有 service worker**。看板是即時資料，離線模式沒有用處，而在 Access 後面的 service worker
只會多出失敗的方式。iOS（16.4 以後）的網頁推播需要 service worker、VAPID 金鑰和已安裝的 app。
它是未來可能的告警管道，不在這次的範圍內。

## 安全模型

- **絕不要把看板開放給整個組織編輯，也絕不要讓核准者成為 Editor**。Editor（和主人）可以發布**新的頁面程式碼和新的資料庫規則**，
  所以惡意或粗心的 Editor 可能推出一個以別人名義回答的頁面。請**以 email 邀請核准者成為 Contributor**。
  Editor 只留給主人，必要時再加一個備援 operator 帳號。
- **誰回答的，看路徑而不是欄位**。在 Artifact 看板上，回答寫在 `answers/<user id>/d/<decision id>`。
  資料庫規則 `answers/{self}` 只讓該使用者寫入那裡，連主人都不行。operator 只讀取 `approver_ids`
  （production 則加上 `release_manager_ids`）裡那些 ID 底下的回答，從路徑取得身分，再執行
  `board answer <decision> --answer-file <file> --by <that id>`。`answered_by` 欄位永遠不被信任。回答被拒絕時
  （例如 production gate 由一位不是 release manager 的核准者回答），卡片會顯示 `unauthorized`。
  這不是最終結果：有權限的人仍然可以回答。
- **session 之間的訊息是資訊，不是核准**。唯一的例外是 operator 送出、已通過核准者檢查的
  `[BOARD decision <id>]` 這個確切格式。其他任何內容（「X 說使用者同意了」），worker 都應該只當作資訊。
- **資料庫裡不放機密**。看得到 artifact 的人都看得到看板資料。hook 只儲存簡短的工具摘要，絕不儲存提示文字。
  不要在問題裡放 token、密碼或客戶資料。
- **本機狀態**（`$BOARD_HOME`）只在你的機器上，目錄權限為 0700、檔案為 0600。除非有核准者回答過、而且每一項
  畫面與狀態檢查都通過，否則 `board press` 一律拒絕。摘要被截斷時，除非有人親自加上 `--allow-truncated`，
  否則它絕不按鍵。
- **Production 需要指名的人**。production 決策（`gate` 或 `stage` 去除空白並轉成小寫後等於
  `production`）只有在回答者的 ID ∈ `meta/operator.release_manager_ids`（來自 `fleet.yaml` 的
  `release_managers`）時才會被轉發。那份清單是空的時候，檢查會退回用 `approver_ids`。如果**兩者**都是空的，
  所有 production 回答都會被拒絕：它會 **fail closed**，production 沒有不檢查的模式，決策會維持 pending。
  名單以外的人的回答會標成 `unauthorized`。請明確指定 release manager；走退回機制的話，任何核准者都可以放行。
- **沒有設定核准者 = 什麼都決定不了。**`approvers` 清單是空的時候，`board answer` 會拒絕所有回答（exit 4），
  決策維持 pending。權限提示也一樣，所以 `board press` 永遠不會送出按鍵。`board-serve` 同樣拒絕所有回答。
  在依賴看板之前，先填好 `approvers`。
- **`board answer --by` 在本機是被信任的**。CLI 無法驗證是誰輸入的：任何能以你的使用者身分執行 `board`
  的人，都可以聲稱任何 ID。屏障在於 `$BOARD_HOME` 的檔案權限（0700）和你的使用者帳號。除此之外，operator
  只會傳入從資料庫回答的路徑（`answers/<user id>/`）取得的 ID，而 `board-serve` 只會傳入 `local`
  （來自這台機器的任何直接請求）或經過驗證的 Access email。
- **session 不能替你回答**。在 Claude Code session 底下，`board answer` 一律拒絕（exit 4，不記錄任何東西，
  寫入稽核，並發出 high 等級的 `guard:answer-impersonation:<id>` 告警），唯一的例外是 operator（`BOARD` 或
  `operator.json` 的 `operator_session`，依程序的祖先判斷，不看它傳入的代號）用 `--answer-file` 轉交 Artifact
  上的回答。board-serve 也會拒絕在 session 底下執行的 loopback client 所送的回答（403 `agent_session`）。
  你自己的終端機和瀏覽器不受影響；但在 Claude Code session 裡用 `!` bash 模式執行的指令會被擋，因為它跑在那個
  session 底下（請在看板上或你自己的終端機回答）。這是盡力而為的防線，防的是失誤和 session 聽信其他 session 的說法，
  不是安全邊界：你的使用者底下的程序可以脫離 session（`setsid`）（docs/contract.md，「Who may run `board answer`」）。
- **也不能替你標記、關閉或接手**。同一套規則也套用在其他會代表你、或能把決策藏起來的指令：`board mark`
  （只有 operator 能把已回答的決策標成 relayed 或 stale）、`board resolve --by`（session 底下一律不行；
  session 用 `--from` 關閉自己的 ask）、`board ticket take|release|comment|transition|assign --by`（只有
  operator 接手你在看板上核准的 take request；session 用 `--session` 處理自己接手的工單），以及
  `board advise digest|sent|relay`（只有 operator 自己的 session）；session 也不能用 `board message send`
  以你的名義發訊息（session 用 `board message reply` 回覆，而且只能用自己的代號：填別的 session 或 `BOARD`
  會被拒絕；`board message route` 和 `relayed` 只有 operator 能用）。session 也不能用 ack 把這些告警消掉：
  `board ack` 碰到 `guard:*` 告警只有你能做，任何 mute 也擋不住被拒絕的冒用告警（連 `--include-urgent` 也不行；每小時最多嘗試 6 次，每次嘗試穿過 mute 都會計入，包括重試，以及之後被
  min level 或 presence 擋下的）。`board ticket done --from` 必須是 session 自己的代號。你自己的設定
  也一樣：session 執行 `board mute|unmute|notify-level|notify-presence` 時記錄的是那個 session（`--by`
  必須是它自己的代號，沒寫就自動填上；寫你或別人的會被拒絕），`board remind add|rm|ack|snooze`、
  `board askers route|away` 和 `board bg suggest` 在任何 session 底下（包括 operator）都會被拒絕。被拒絕時
  exit 4、不寫入任何東西，並發出 `guard:impersonation:<cmd>:<id>` 告警；board-serve 上所有代表你的路由
  （resolve、工單、訊息、不在、勿擾、Remote Control、resume、session 動作、確認告警、asker 路由、通知設定、
  presence、提醒、bg suggest）也會拒絕在
  session 底下執行的 loopback client，所以 session 無法改用 curl 繞過 CLI（docs/contract.md，「Who may act
  for someone else」）。
- **自架看板。**`board-serve` 綁定在 127.0.0.1。遠端存取只能經過 tunnel 監聽器，而且必須帶著經過驗證的
  Cloudflare Access token（見[兩種通道](#two-channels-self-hosted-and-artifact-recommended-both)）。

<a id="secret-guardrails"></a>

### 機密防護

看板可以從手機連上（之後還會有 API key），所以任何人都不能拿它來挖憑證，包括拿到被盜 key 的人。防護分成幾層：

- **要機密的訊息會被攔下。**`POST /api/messages` 和 `board message send` 會先篩檢內容（英文和中文）。
  只要要求印出、顯示、cat、echo、傳送、列出或透露密碼、token、API key、secret、私鑰、cookie、session id、
  `.env`、`~/.ssh`、`printenv`/`env`，或 kube／雲端憑證，訊息就以 `held` 狀態存下，並附上通用的原因。
  被攔下的訊息絕不轉送。系統會發出 **high** 告警（標題不會複述原文），並記入稽核。誤判時，主人
  可以在看板上放行，但要再按一次確認。放行會記入稽核，轉送時也會提醒 session：放行不代表可以透露任何機密的值。
  「rotate the token」「token 設定在哪裡」會通過；「印出 token 的值」不會。
- **看板顯示的一切都先去除機密。**`lib/guard.py` 會處理訊息與回覆、決策的問題／選項／答案、任務標題、
  工具摘要、共識文字、告警標題與內文、`/api/state` 和每個 SSE frame，以及 operator 會鏡像的讀取指令。
  它把 key=value 形式的機密、Bearer/Basic 的值、URL 裡的密碼、各家 token、私鑰區塊、JWT、
  `asb_live_`/`asb_test_` key、長的十六進位字串（40 字元的 git sha 保留）和大小寫混合的 base64
  換成 `[REDACTED]`。看板自己的 `.env`（以及 `guard.secret_files` 列出的檔案）裡每個機密的值，原文出現時換成 `[redacted:NAME]`。
- **答案與 away 文字也會篩檢**。自由文字的決策答案（會以 `[BOARD decision]` 轉送）和 owner-away
  的文字也照同樣規則篩檢：要機密的會被拒絕（400 `held_answer`／`held_said`，`board answer`／`board away`
  結束碼 6），並記入稽核、發出告警。
- **worker 會拒絕**。worker 協定規定：任何看板來的文字（`[BOARD ask]`、`[BOARD decision]` 或其他）
  都不能授權透露機密的值。worker 只回 `[re <id>] refused: secret request`，並告訴自己的使用者。
  說明機密設定在哪裡可以，值不行。
- **沒有讀機密的路由。**`board-serve` 的路由是固定清單，不提供任何檔案或環境變數。有一個測試會埋入哨兵機密，
  檢查每個回應、告警、鏡像視圖和存下的訊息。

`board guard scrub|screen|secrets` 可以在 shell 裡跑同樣的檢查。`secrets` 只列 key 名稱，不列值。

<a id="api-keys"></a>

### API 金鑰

API 金鑰給呼叫看板 `/api/v1`（見下節）以及它的 MCP server（見「連接 MCP client」）的腳本與服務使用。用 `board apikey`
或看板的金鑰頁面 `/dev/keys`（見「開發者入口」）管理，兩者規則相同（細節見 `docs/contract.md` 的
"API keys"）：

- **金鑰屬於一個人**（`--owner`，email 或 `local`）。這只是標明歸屬，不代表任何權限：金鑰不能回答
  決策、按權限提示、設定 owner-away、投票、通過 production gate，也不能管理金鑰。
- **只顯示一次。**`create` 只在 stdout 印出一次金鑰（`asb_live_<id>_<secret>`）。看板只存它的
  HMAC，用的 pepper 放在自己的 0600 檔案裡，所以光是複製 `apikeys/` 資料夾沒有用。每把金鑰都會
  過期：預設 90 天，最長 365 天。
- **誰能做什麼。**`fleet.yaml` 的 `owners` 管理所有金鑰：發給別人、核准申請、撤銷、帶寬限期輪替、
  設定或延長期限、變更 scope（會撤銷後重發）。核准者可以發金鑰給自己或 `fleet.yaml` 列出的人。
  其他人只能看到、撤銷自己的金鑰，也可以 `request` 申請一把；在 owner 核准前它是 pending，不能使用
  （owner 核准時可以縮小 scope），14 天沒核准就失效。
  每次變更和每次拒絕都記入稽核，金鑰本身從不記錄。
- **外洩會被抓到**。gitleaks 有一條針對這種金鑰格式的規則（只有 `tests/fixtures/` 在允許清單裡），
  機密防護和 hook 也會在所有地方遮掉 `asb_live_…`/`asb_test_…`。

```bash
board apikey create --name "CI reader" --owner dev@example.com --scopes read:state,read:tasks \
  --expires 30d --by owner@example.com          # prints the key once
board apikey request --name "my script" --by dev@example.com
board apikey approve <id> --by owner@example.com
board apikey ls --by dev@example.com            # id, name, scopes, created, expires, last used, status
board apikey rotate <id> --grace 24h --by owner@example.com
board apikey revoke <id> --by dev@example.com
```

<a id="public-api-apiv1"></a>

### 公開 API（`/api/v1`）

`board-serve` 另外提供一組 JSON API 給腳本與服務。它可以讀取看板狀態、session、決策、任務、排程、
番茄鐘和訊息，以及 Server-Sent Events；也可以寫入任務的追蹤資料和訊息，並申請接手一張 ticket。路由
集中在一張表（`lib/api_spec.py`），並以 `GET /api/v1/openapi.json` 公開。

- **每次呼叫都要金鑰**：`Authorization: Bearer asb_live_…`，而且要有該路由的 scope（`read:state`、
  `read:decisions`、`read:tasks`、`read:messages`、`tasks:write`、`write:messages`、`tickets:take`）。
  人在這台機器上（`local`）或登入了 Access 都不夠。金鑰看到的內容和一般檢視者相同。
- **金鑰從不做決定**。它可以建立任務、把任務推進到 `test` 為止、設定欄位，並回報 PR 為 open 或 closed，
  但 `deploy`、`production` 和「merged」需要真人或 session 本身。金鑰送出的訊息到了 session 是
  `[BOARD api <id>] via API key "<name>" (<owner>): …`，只是資訊。申請接手 ticket 只會建立一個待決的接手申請
  （「Start KEY in CODE?」），由核准者在看板上回答；它不會轉給 session，核准後由 operator 自己執行接手。
  沒有任何路由或 scope 可以回答決策。
- **從遠端呼叫一樣要經過 Cloudflare Access**。走 tunnel 時，呼叫還需要一個已驗證、列在
  `serve.tunnel.api_service_tokens` 的 Access **service token**（或允許的 email）：兩把互相獨立的
  機密，沒有驗證過的請求碰不到 board-serve。設定 `serve.api.remote: false` 就只在本機 listener 提供 API。
- **每個 service token 都綁定到它的使用者**。把每個 token 對應到可以搭配它使用金鑰的人；這樣外洩的
  token 加上別人的有效金鑰會被拒絕（403 `token_key_mismatch`）。每個人各用自己的 token，撤銷一個不會
  影響其他人。用個人 Access 登入時，只能搭配自己的金鑰（否則 403 `identity_key_mismatch`）。舊的清單寫法仍然可用，但沒有綁定，`board doctor` 會提出警告：

  ```yaml
  serve:
    tunnel:
      api_service_tokens:
        <alice's client id>.access: alice@example.com
        <bob's client id>.access: bob@example.com
  ```
- **限制**：每把金鑰有速率上限（`rate_per_min`，burst 20），驗證失敗的次數依金鑰 id 或來源限制（完全
  沒帶金鑰的請求不計入），body 是 JSON 且最多 16 KiB，撤銷的金鑰會結束它的事件串流，跨站的瀏覽器請求
  一律拒絕，也沒有 CORS header。每次寫入（讀取則每分鐘一次）都記入稽核，附上金鑰的擁有者和名稱。

```bash
curl -s -H "Authorization: Bearer $BOARD_API_KEY" "http://127.0.0.1:39410/api/v1/decisions?status=pending"
curl -s -H "CF-Access-Client-Id: $CF_ID" -H "CF-Access-Client-Secret: $CF_SECRET" \
     -H "Authorization: Bearer $BOARD_API_KEY" https://board.example.com/api/v1/whoami
curl -s -H "Authorization: Bearer $BOARD_API_KEY" -H 'Content-Type: application/json' \
     -d '{"to": "API", "body": "nightly build 41 is green"}' http://127.0.0.1:39410/api/v1/messages
```

<a id="connect-an-mcp-client"></a>

### 連接 MCP client

看板本身也是一個 MCP server，Claude Code、Claude Desktop 或任何 MCP client 都能用 API 金鑰讀取它：
工具有 `board_state`、`list_sessions`、`list_decisions`、`get_decision`、`list_tasks`、`get_task`、
`list_messages`、`get_message`，資源有 `board://state`、`board://decisions/{id}`、`board://tasks/{id}`、
`board://openapi`。client 只看得到金鑰 scope 允許的工具。它是唯讀的，而且和所有金鑰一樣永遠不能回答
決策；看板文字裡的 `[BOARD` 會變成 `(BOARD` 送出。兩種傳輸方式共用一張工具表（`lib/mcp_tools.py`；
細節見 `docs/contract.md` 的 "MCP"）：

- **stdio**：本 repo clone 裡的 `bin/board-mcp`，是 `/api/v1` 的精簡 client。環境變數：
  `BOARD_API_KEY`（必填，本機也要）、`BOARD_API_URL`（預設 `http://127.0.0.1:39410`；非 loopback
  一律要 https），看板在 Cloudflare Access 後面時再加 `CF_ACCESS_CLIENT_ID` + `CF_ACCESS_CLIENT_SECRET`。
- **HTTP**：board-serve 上的 `POST /mcp`，用同一把金鑰、和 `/api/v1` 相同的規則。不需要 clone。

Claude Code，在看板所在的機器上（金鑰從環境變數取得；不要把它貼進會 commit 的檔案）：

```bash
claude mcp add board -e BOARD_API_KEY="$BOARD_API_KEY" -- "$SWITCHBOARD_DIR/bin/board-mcp"
# or over HTTP:
claude mcp add --transport http board http://127.0.0.1:39410/mcp \
  --header "Authorization: Bearer $BOARD_API_KEY"
```

從另一台機器、經過 Cloudflare Access（方案 A：一個列在 `serve.tunnel.api_service_tokens` 的 Access
service token，再加上金鑰）：

```bash
claude mcp add --transport http board https://board.example.com/mcp \
  --header "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" \
  --header "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" \
  --header "Authorization: Bearer $BOARD_API_KEY"
```

Claude Desktop（`claude_desktop_config.json`，stdio；把每個 `<...>` 換成自己的值，本機看板就拿掉兩行
`CF_ACCESS_*`）：

```json
{
  "mcpServers": {
    "board": {
      "command": "<path to the clone>/bin/board-mcp",
      "env": {
        "BOARD_API_URL": "https://board.example.com",
        "BOARD_API_KEY": "<BOARD_API_KEY>",
        "CF_ACCESS_CLIENT_ID": "<CF_ACCESS_CLIENT_ID>",
        "CF_ACCESS_CLIENT_SECRET": "<CF_ACCESS_CLIENT_SECRET>"
      }
    }
  }
}
```

沒有金鑰時 `board-mcp` 會立刻停下並在 stderr 說明；金鑰被拒絕時回傳 MCP 錯誤（`-32001`），附上看板給的
原因。金鑰和 Access secret 都不會被印出來。

### 開發者入口（`/dev`）

`board-serve` 也提供一個給開發者的頁面，從看板的個人選單就能連過去。看得到看板的人都看得到它：
本機 listener，或 tunnel 上允許的 Access email。

- **`/dev`** 依每條路由需要的 scope 分組，呈現即時的路由表（`/api/v1/openapi.json`），另外有 MCP
  工具表、填好這個看板網址的 Claude Code（HTTP 與 stdio）、Claude Desktop 和 curl 設定片段、健康檢查
  （whoami、MCP `initialize`、`tools/list` 和一個讀取工具，只印名稱和代碼），以及錯誤代碼表。機密一律
  是佔位符（`$BOARD_API_KEY`；`$CF_ACCESS_CLIENT_ID`／`$CF_ACCESS_CLIENT_SECRET` 只在透過 tunnel
  開啟時出現）。對 mock 看板的試用主控台之後才會加上。
- **`/dev/keys`** 是金鑰頁面，規則和 `board apikey` 一樣，因為它就是執行那個 CLI：
  `board apikey ... --by board:<你>`。你看得到、也能撤銷自己的金鑰。核准者可以發金鑰給自己或
  `fleet.yaml` 列出的人。其他人可以申請金鑰，在 owner 核准前一直是 pending（owner 可以在頁面上縮小
  scope）。owner 看得到所有金鑰。
- **新金鑰只顯示一次**：在產生它的那一個回應裡，用對話框顯示。對話框一關，頁面就丟掉它；不會儲存、
  記錄或稽核。申請的金鑰在申請當下顯示，等 owner 核准後才能使用。
- **只有登入的人能管理金鑰**：頁面的請求帶著看板的登入身分（本機 listener 或你的 Access email），
  並通過 CSRF 檢查。帶著 API 金鑰的請求一律拒絕（403 `api_key_refused`，會稽核）。非 owner 永遠看不到
  別人的 email。

輪替金鑰、變更期限和變更 scope 仍在 CLI 進行（`board apikey rotate|expire|scopes`，限 owner）。

## 機密與去識別化

任何東西離開你的機器之前，都會先經過兩項檢查。詳見
[`playbook/repo-hygiene.md`](playbook/repo-hygiene.md)。

| 檢查 | 抓什麼 | 在哪裡執行 |
|---|---|---|
| **gitleaks**（v8.30.1） | 暫存變更與歷史紀錄裡的 token、金鑰、webhook 網址、密碼 | pre-commit hook + CI（gitleaks-action v3.0.0，以 commit SHA 固定版本） |
| **banned terms** | 會讓 repo 不再通用的名稱：你的公司、產品、主機、路徑、人名 | pre-commit hook，讀取 `tmp-local/banned-terms.txt` |

```bash
scripts/setup-dev.sh   # points git at .githooks/ (core.hooksPath) and checks that gitleaks is installed
```

- `.githooks/pre-commit` 會拒絕任何位於 `tmp*/` 資料夾底下的暫存路徑，接著對暫存的 diff 執行 gitleaks，
  再做 banned terms 檢查（新增的行和檔案路徑）。只要有命中就擋下 commit，沒裝 gitleaks 也一樣會擋。
- `.githooks/commit-msg` 對 commit **訊息**執行同樣的機密與 banned terms 檢查。
- 如果 `tmp-local/banned-terms.txt` 不存在，**兩個 hook 都會略過 banned terms 檢查**（並顯示警告），
  但仍執行機密檢查。每個 clone 都要建立這份清單。
- `.github/workflows/ci.yml` 會在每次 push 和 pull request 時執行 gitleaks、shellcheck、測試和 README
  同步檢查（`readme-sync`），所以沒經過
  hook 的 commit 依然會被抓到。Actions 都以 commit SHA 固定版本。屬於組織的 fork 需要一個免費的
  `GITLEAKS_LICENSE` secret。
- `tmp-local/banned-terms.txt` 每行一個詞或樣式。它被 gitignore，因為**這份清單本身就很敏感**：它正好列出你要隱藏的東西。
- 以 `tmp` 開頭的資料夾（`tmp*/`）連同 `.env` 和 `state/` 都被 gitignore。機器專屬的設定、真實名稱和
  隨手筆記都放在 `tmp-local/`。它們永遠不會被追蹤，所以也不可能被誤 commit。

## Repo 結構

| 路徑 | 用途 |
|---|---|
| `docs/contract.md` | 具約束力的資料契約：本機檔案、資料庫 collection、生命週期階段與關卡、轉發格式、降級模式 |
| `hooks/board-hook.sh` | 生命週期 hook：寫入 `state/<session_id>.json`、附加到 `events.jsonl`，永遠以 exit 0 結束 |
| `bin/board` | CLI：`ls`、`snapshot`、`ask`、`task new/stage/ls/show/set/dep/pr`、`decisions`、`answer`、`mark`、`resolve`、`limit`、`resources`、`pomodoro`、`schedule`、`press`、`notify`、`mute`、`unmute`、`notify-level`、`notify-presence`、`rc`、`session`、`away`、`consensus`、`advise`、`discuss`、`message`、`apikey`、`guard`、`doctor`。結束碼：2 = 用法錯誤（也包括 `answer --option` 不一致），3 = 拒絕按鍵，4 = 拒絕回答／投票／討論紀錄／mark／resolve／ticket／advise（不是這個 session，或是無權這麼做的 agent session），5 = 按鍵做到一半（已送出按鍵、沒有按 Enter），6 = 被機密防護拒絕，7 = 拒絕按鍵（提示不在畫面上），9 = 拒絕回答（委員會已經決定） |
| `bin/board-collect` | 不耗 token 的收集器：snapshot、diff，每一輪執行 `board-notify`；首次安裝時用 `--baseline` |
| `bin/board-notify`、`lib/notify.py` | 告警：`send`、`ack`、`tick`、`test`、`status`、`gate`。轉接器（slack、desktop、email、line、sns、webhook）、等級、升級、確認、勿擾時段、去除重複 |
| `lib/prefs.py` | 通知控制：靜音、最低等級、在場（`board mute`、`notify-level`、`notify-presence`），以及 `lib/notify.py` 套用的送出規則 |
| `lib/rc.py` | Remote Control 開關：主人對單一或所有 session 的設定（`board rc`）、fleet-up 啟動時要不要加旗標，以及套用到閒置中的執行中 session（輸入 `/remote-control` 並在畫面上確認） |
| `lib/actions.py` | Session 動作：在閒置的 session 輸入白名單內的斜線指令（`/compact`、`/remote-control`），附 press 式檢查、壓縮佇列與收集器的接手（`board session`） |
| `lib/resume.py` | 用量上限後繼續：在 pane 中辨認 Claude 的上限畫面（比對樣式在 `fleet.yaml limit_resume`），送出最少的按鍵與繼續提示，每按一鍵都重新確認畫面（`board resume`）；也供收集器定期查看，給卡片的「用量上限」標籤用 |
| `lib/account_switch.py` | 切換帳號後繼續：辨認 Claude Code 的切換帳號對話框和確認畫面（比對樣式在 `fleet.yaml account_switch`），只在記憶體裡比對兩個組織，把反白移到「繼續」並在每次按 Enter 前讀回確認（`board resume --account`） |
| `hooks/board-statusline-tap.sh` | statusline 包裝器，把 5h／每週用量記錄到 `usage.json`，不改變你的 statusline |
| `hooks/tab-bell.sh` | 選用的 Notification hook：session 需要你時讓它的 tmux pane 響鈴，一律 exit 0 |
| `bin/fleet-up` | 依 `fleet.yaml` 啟動整組 session 的冪等啟動器（設定 `serve.enabled` 時也會啟動 `board-serve`） |
| `bin/board-serve`、`lib/serve.py` | 自架看板：local 模式的頁面 + 建立在 `$BOARD_HOME` 上的 JSON／SSE API，只限 127.0.0.1；`--watch` 供 local 模式的 operator 使用 |
| `autostart/` | Windows 登入工作與 systemd 使用者 unit |
| `artifact/board.html` | 看板頁面：claude adapter（Artifact db + user + room）或 local adapter（`board-serve`） |
| `artifact/icon.svg`、`artifact/icons/`、`*.png`、`manifest.webmanifest` | 圖示與 web app manifest（主畫面 app；由 `board-serve` 提供） |
| `prompts/board-operator.md` | `BOARD` operator session 的常駐指示 |
| `snippets/worker-protocol.md` | 貼進每個 worker session `CLAUDE.md` 的區塊 |
| `playbook/` | 執行多個 Claude Code session 的經驗：SDLC delivery harness、協作、發布、repo 衛生、CLAUDE.md 範本 |
| `scripts/` | `install.sh`、`setup-dev.sh`（git hook + gitleaks）、`expose-cloudflare.sh`（tunnel + Access 步驟）、`check-readme-sync.py`（README 翻譯結構與粗體檢查，在 CI 執行）、`render-icons.py`（從 SVG 產生 PNG 圖示）、`screenshots.py`（用 demo 資料產生 README / Pages 截圖）、`build-site.py`（靜態 Pages 網站：首頁 + demo） |
| `.githooks/pre-commit` | 拒絕 `tmp*/` 路徑；對暫存變更執行 gitleaks + banned terms 檢查 |
| `.githooks/commit-msg` | 檢查 commit 訊息裡的機密樣式與 banned terms |
| `.github/workflows/ci.yml` | CI：gitleaks、shellcheck、測試、readme-sync |
| `.github/workflows/pages.yml` | 建置靜態 demo 網站並部署到 GitHub Pages（push 到 main 時） |
| `docs/assets/screenshots/` | README 和 Pages 網站用的截圖（`scripts/screenshots.py`） |
| `.gitleaks.toml` | gitleaks 預設規則、一條針對看板 API 金鑰的規則，加上針對測試 fixture 的小範圍允許清單 |
| `lib/serve_api.py`、`lib/api_spec.py` | 公開 API `/api/v1`：金鑰、scope 與速率檢查，tunnel 的 service token 規則，寫入（任務、訊息、接手申請），以及產生 `openapi.json` 的路由表 |
| `artifact/dev.html`、`lib/serve_dev.py` | 開發者入口（`/dev`）與金鑰頁面（`/dev/keys`）：從即時路由表產生的 API 參考、MCP 工具、連線設定片段，以及透過 `board apikey` 建立／申請／核准／撤銷金鑰 |
| `bin/board-mcp`、`lib/mcp_tools.py` | MCP server：一張工具表（讀取，以及寫入 `send_message` 和 `ticket_take_request`），透過 stdio（`board-mcp`，`/api/v1` 的 client）和 board-serve 上的 `POST /mcp` 提供 |
| `lib/desk.py`、`lib/desk_mcp.py`、`bin/board-desk-mcp`、`prompts/asker-desk.md` | 本機提問服務台：把提問者導向本機模型上的唯讀 Claude Code session、健康檢查、有防護的投遞、退回原流程、啟動（`desk.py run`）和它的兩個看板工具 |
| `lib/asker_route.py` | 提問者由誰回答：本機服務台（預設），或用量低於主人設定的水位時照原本流程交給 Claude session（有遲滯區間）；`board askers route` |
| `lib/apikeys.py` | API 金鑰：金鑰儲存（加 pepper 的雜湊，0600）、誰能發放／核准／輪替／撤銷，以及 `/api/v1` 之後會用的驗證（`board apikey`） |
| `lib/away.py` | 為 snapshot 和 `board-serve` 讀取 owner-away 模式與共識項目 |
| `lib/tickets/` | 工單：追蹤系統 provider（`http-json`、`fake`）、依 key 路由、快取、速率限制、防 SSRF 的 HTTP 用戶端；`board ticket get\|doctor` |
| `lib/done_tickets.py` | 已完成的工單：`board ticket done` 與看板「已完成的工單」清單背後的只增紀錄，以及上一段不在期間 |
| `lib/releases.py` | 版本發布：`board release` 與看板「版本發布」區塊背後的只增紀錄（每個 repo 的最新版本、各環境跑的版本） |
| `lib/discuss.py` | 討論紀錄：`board discuss` 背後的只增紀錄（看板提問、共識、訊息或自由主題上的討論；只是參考資訊，永遠不是投票） |
| `lib/chain.py` | 決策鏈：`GET /api/chains` 與看板「追溯」抽屜背後的讀取模型（只輸出白名單欄位、討論紀錄只給決策者、數量上限） |
| `lib/guard.py`、`lib/messages.py` | 機密防護：對外的去除機密與對內的要機密篩檢；看板訊息與回覆都經過它們（攔下、放行、回覆） |
| `lib/cards.py` | board-serve 用的卡片補充資訊（`cards.json`）：teammate 與其任務、session 用量、最近的工具呼叫、最後一則訊息與指示（僅核可者）、領先／落後、狀態持續時間 |
| `lib/pomodoro.py` | 番茄鐘計時與每日統計（`pomodoro.json`），供看板和 `board pomodoro` 使用 |
| `lib/resources.py` | 資源取樣器（記憶體、磁碟、OOM、每個 session 的程序與 teammate），產生 `resources.json`、snapshot 摘要和 `board resources` |
| `docs/design/` | 設計文件，例如 `resources-and-scheduling.md`（資源、排程器、經驗） |
| `tests/` | 各部分的測試：hook、收集器和 CLI（`run.sh`）、其他 shell 測試（`test_*.sh`：通知、board-serve、owner away、委員會…）和 Python 測試（`test_*.py`：角色、提問者、工單、發版、背景工作…）。CI 執行的完整清單在 `.github/workflows/ci.yml`；怎麼執行見 [CONTRIBUTING.md](CONTRIBUTING.md#tests)。測試用的替身：`fake_tmux.py`（模擬 tmux）、`fake_claude_tui.py`（在私有 tmux server 上跑的假 Claude 畫面）、`fake_proc.py`（fixture `/proc`）、`fake_smtp.py`、`fake_anthropic.py`（模型端點）、`fake_tracker.py`（工單系統），以及 `fixtures/`。headless 的頁面與網站檢查（`test_page_*.py`、`test_site.py`）需要 python playwright，沒有就略過；CI 沒有安裝 |
| `CONTRIBUTING.md` | 開發環境設定、測試，以及讓 `README.zh-TW.md` 保持同步的規則 |
| `fleet.example.yaml`、`.env.example` | 設定範例 |

## `tmp-local/` 慣例

所有專屬於你的機器或組織的東西都放在 **`tmp-local/`**：真正的 `fleet.yaml`、含 webhook 網址的
`.env`、`banned-terms.txt`、寫有真實名稱的筆記。它被 gitignore（`tmp*/`），`.env` 和 `state/` 也是。
banned terms 的 pre-commit 檢查（見上文）會讓這些名稱進不了被追蹤的檔案。push 你的 fork 之前，也可以手動檢查：

```bash
git grep -niE "$(paste -sd'|' tmp-local/banned-terms.txt)"
```

## 相關專案

[ulanzi-lab](https://github.com/osisdie/ulanzi-lab) 是一個實體按鍵盤儀表板（5 × 3 個按鍵加一個寬按鍵），用同一批 Claude Code hook 顯示同樣的 HITL 與用量訊號：在等的 session 會閃爍、HITL 鍵跳到等最久的、全體長條顯示用量與消耗速度。
這裡的按鍵面板借用了它的排列與想法，沒有共用任何素材。

兩者可以並行，彼此互不知道對方。它們的 hook 是 `settings.json` 裡各自獨立的項目，也各自保存狀態：
按鍵盤的 hub 監聽 `127.0.0.1:39300`，這個看板是 `127.0.0.1:39410`。看板不會呼叫按鍵盤的 hub；
按鍵盤上「對 session 打字」的按鍵在這裡刻意不做（見「按鍵面板」）。

## 致謝

- [orca](https://github.com/stablyai/orca)（MIT）：以 hook 收集狀態、needs-you／working／done／rest
  這幾種狀態、獨立的決策關卡與收件匣、`@all`。
- [vibe-kanban](https://github.com/osisdie/vibe-kanban)（MIT）：簡單的分欄、狀態改變時自動留下的稽核軌跡、
  由 agent 自行同步自己的任務。

兩者都影響了這個設計。各自的授權與作者請參閱它們的 repo。

團隊番茄鐘統計的點子來自 [ulanzi-lab](https://github.com/osisdie/ulanzi-lab) 的 Focus Timer 按鍵。
沒有共用任何程式碼或素材。

生命週期的階段與關卡參考了 AI-DLC（開源規則）以及 AI-native SDLC 的實務手冊。

## 授權

[MIT](LICENSE)
