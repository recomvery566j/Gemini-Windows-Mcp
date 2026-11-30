# Gemini-Windows-Mcp (`pc-work-mcp`) · Windows Local Solo Workbench MCP Server

> **Language:** [简体中文](README.md) | English

> ### 🔗 Two independent projects (physically separate · different responsibilities · one shared front-end userscript bridge)
> This project and its sibling Master–Worker orchestration project both connect through the same browser userscript, **`Gemini Local MCP Bridge`**, switching slots at runtime — yet the **two backend repositories are fully independent and their tool surfaces are never merged** (avoiding the master overstepping into code edits and the cross-talk caused by the cloud MCP gateway caching historical tool lists):
> - 🛠 **Solo workbench foundation (this repo, default `:15672`)**: [**`recomvery566j/Gemini-Windows-Mcp`**](https://github.com/recomvery566j/Gemini-Windows-Mcp) — Web-side Gemini itself reads, writes, and edits local files, runs PowerShell / Python / Bash, sends and receives media, and continues solo runs.
> - 🎯 **Master–Worker orchestration console (sibling repo, default `:15673`)**: [**`recomvery566j/web2pc-harness`**](https://github.com/recomvery566j/web2pc-harness) (**Web2Pc-Harness**) — physically strips the Web master of write access; the master focuses on read-only reconnaissance, single-session multi-dispatch DAG decomposition, and incremental Diff acceptance, while independent local Harness / CLI workers build in parallel.

A pure, self-bootstrapping Windows local solo-workbench MCP server:

- **Zero mandatory third-party dependencies**: the server itself uses only the Python standard library; unzip and run.
- **Native read-only search and lightweight post-write validation**: built-in standard-library `find_files` / `grep_search` (no `exec` permission needed; supports `workspace.ignored_dirs` to exclude history directories and browser caches); `write_file` / `edit_file` support multiple atomic replacements, mismatch line-number hints, and automatically run instant syntax checks (`.py` / `.json` / `.toml` / `.ps1` / optional `.js`) plus optional project `lint/test` commands with structured feedback.
- **Lightweight task plan and controlled self-wake (`task_plan`)**: persists the current conversation's task steps and auto-continue round cap; together with the userscript bridge, wakes the next round after a settle cooldown + random jitter; the continue prompt embeds the current and next steps directly to save extra fetches, and the quota is only deducted after the userscript actually sends successfully.
- **First-run workspace bootstrap**: pops up a workspace picker on first run (Cancel aborts initialization and never creates desktop folders; if already under `<workspace>\Gemini-Windows-Mcp\` it automatically falls back to the outer clean workspace; `--use-desktop-workspace` explicitly creates it on the desktop), and places the full source, config, docs, and tests under the workspace's `Gemini-Windows-Mcp\` subdirectory, keeping the workspace root clean.
- **Mandatory local auth before connection**: an `auth.token` must be issued locally before the service starts or responds to OAuth / Google connections.
- **Transparent media boundary and dynamic probe**: states the current gateway/sandbox boundary defects in the MCP `instructions` and tool prompts, and includes a 1×1 pixel probe image to sense whether upstream restrictions have loosened.
- **On-demand dynamic workspace prompt injection (`workspace_rules`)**: no reliance on fragile packet hijacking that breaks with Google front-end changes; automatically scans the workspace's `AGENTS.md`, `GEMINI.md`, `.gemini/rules/*.md` and computes SHA-256 — only on the conversation's **first call to any tool**, when a **rules document is modified/added/removed**, or when the re-anchor threshold is reached under long context (**every 20 tool calls** or **96,000 characters** of accumulated tool output, whichever comes first) does it append the latest `<workspace_rules>` block to the tail of tool returns, to counter random web-side context compression and long-range attention decay.
- **No legacy external protocol coupling**: CDP injection, cookie sniffing, and local reverse-proxy image-generation/image-reading channels have been completely removed.

---

## 1. What tools and environment are required by default

As a local workbench, system environments vary widely between users — distinguish **required baseline** from **optional extensions**:

### Required (minimum runtime baseline)
1. **Windows 10 / 11**
2. **Python 3.10+** (`server.py` depends only on the Python standard library; **no `pip` package needs to be installed beforehand** to start)
3. **PowerShell** (Windows built-in `powershell.exe`, or PowerShell 7 `pwsh.exe`) — the most basic fallback command-line execution environment.

### Optional / on demand (absence does not prevent the service from starting)
- **Git Bash** (for the `bash` tool): requires Git for Windows; if only PowerShell is available, the model should switch to `powershell` or guide/assist in installing Bash.
- **Pillow (`pip install Pillow`)**: used by `read_image` / `push_file` for resizing, EXIF rotation, and JPEG re-encoding; falls back to sending raw image bytes when not installed.
- **Windows OCR language pack**: `read_image` optionally calls WinRT `Windows.Media.Ocr` for text recognition; if the system is slimmed down or lacks the language pack, OCR is simply skipped without affecting image reading.
- **Other command-line tools and Python libraries** (such as `node`, `ffmpeg`, `pandas`, `openpyxl`, `python-docx`, etc.): **not assumed to be preinstalled**. The prompt already tells the model to check the actual available engines via `workspace_status` first, and to have the user install or install them itself as needed to deliver the result.
- **HTTPS reverse proxy / intranet tunneling** (such as `cloudflared`, `caddy`, `nginx`, `frp`, etc.): only needed when exposing the local listening port (default `15672`) to cloud services (such as Google / Gemini MCP connectors); fill in `oauth.public_base_url` in `config.json`.

---

## 2. Quick Start (required before connecting to Google services)

### Step 1: First-run workspace initialization + local dispatch auth token

`config.json` contains no `auth.token` or workspace path by default. You can **double-click `server.py` (or run `python server.py`) to enter the wizard**, or initialize explicitly from the command line:

```powershell
python server.py --issue-token --public-url "https://your-public-domain:port"
```

(For local debugging `--public-url` can be omitted; if you connect to Google MCP through a reverse proxy such as `lucky`, fill in `oauth.public_base_url` or pass `--public-url` — otherwise a proxy that rewrites the `Host` header can make Google OAuth auto-registration pick up an internal IP and fail.)

The wizard or the command above completes two things in order:
1. **Select and initialize the workspace**: pops up a Windows folder picker (it still appears when launched through `.vbs` / without a console window; you can also pass `--workspace "D:\MyWorkspace"`, or use `--no-gui` to enter it on the command line).
   - If you click **"Cancel"** in the dialog: initialization is aborted and the program exits, without creating a desktop directory or copying files on its own;
   - If you already organized the program directory under `<workspace>\Gemini-Windows-Mcp\`, it automatically falls back to the outer clean workspace when no directory is chosen;
   - If you really need it under the current desktop `pc-work-mcp-workspace`, add the explicit flag `--use-desktop-workspace`.
   - To keep the workspace root clean, all MCP source, config, docs, and tests are stored under the workspace's `Gemini-Windows-Mcp\` subdirectory.
2. **Issue the local auth token**: generates a high-entropy random token (`pcmcp_...`), writes it to both the source directory and `<workspace>\Gemini-Windows-Mcp\config.json`, and **prints the token in plaintext plus a save reminder** in the terminal; if this wizard was triggered by double-clicking / running `server.py` interactively, pressing Enter to confirm the token is saved continues straight into starting the service (no flash-exit).

Common helper commands:
- Show current token status (redacted): `python server.py --token-status`
- Rotate the token and invalidate old OAuth sessions: `python server.py --rotate-token`

> If started non-interactively / with an explicit `--config` and no local token has been issued first, the service strictly refuses to start (exit code `2`), and OAuth endpoints such as `/register`, `/authorize`, `/token` return `403 local_token_not_issued`.

### Step 2: Allow inbound Windows Firewall (required for cross-host reverse proxying / LAN access)

If your reverse proxy or intranet tunnel (such as `lucky`, `nginx`, `caddy`, `frp` on a router / NAS / another host) needs to reach the Windows listening port (default `15672`) from outside this machine, **you must run PowerShell as administrator and add the inbound rule before connecting** — otherwise Windows Firewall silently drops inbound traffic:

```powershell
# Open PowerShell as administrator and run from the project or workspace directory
# (by default allows LocalSubnet to TCP 15672)
powershell -ExecutionPolicy Bypass -File ".\admin\add-firewall.ps1"

# Custom port, or a specific reverse-proxy IP / cross-subnet / virtual network:
# powershell -ExecutionPolicy Bypass -File ".\admin\add-firewall.ps1" -Port 15672 -RemoteAddress "<reverse-proxy host IP>"
```

(The default rule applies to the `Private,Domain` network profiles; make sure the current Windows network is set to "Private". If the reverse proxy runs on the same Windows machine as `pc-work-mcp` and only loops back over `127.0.0.1`, you can skip this step.)

### Step 3: Start the service and connect

It is recommended to start from the organized `Gemini-Windows-Mcp` subdirectory inside the workspace:

```powershell
python "<your workspace path>\Gemini-Windows-Mcp\server.py"
```

- **On-demand public connectivity self-check (does not block default startup)**: `oauth.startup_tcp_check` defaults to `false`, so double-clicking / starting `server.py` directly still works before a public domain or reverse proxy is configured. Once your domain and proxy are ready, **before setting up the Google / Gemini MCP service** it is strongly recommended to click **"🌐 Test public dual-stack TCP connectivity"** in the userscript panel (or run `python server.py --check-public-url`) to confirm that the outside world can really reach this machine over IPv6 / IPv4. To force the check on every startup, set `oauth.startup_tcp_check` to `true` in `config.json`.
- When connecting Google / Gemini custom MCP, use the locally issued token as the Bearer Token or as the access password on the `/authorize` consent page.

---

## 3. Runtime prompt constraints for the model

Once connected, the MCP `initialize.instructions` and the `workspace_status` / `read_image` / `push_file` prompts tell the model the following explicitly:

1. **Current media boundary defects (effective as of 2026-11-26)**:
   - Gemini web-side generated images are locked inside the sandbox and cannot be brought back to disk through MCP;
   - Images on the user's computer cannot reach the model layer through MCP either; they are dropped at the gateway layer;
   - Dynamic probing rule: **if you find that an MCP call puts a small pixel in front of your eyes (such as the 1×1 pixel probe image attached to `workspace_status`), it proves Google has opened read permission; whether writing works is still for the Agent to judge.**
2. **Environment adaptation and delivery principles**:
   - Do not assume libraries or Bash are preinstalled; use the `engines` returned by `workspace_status` as the source of truth. If only PowerShell is available, guide the user or install the required tools/dependencies yourself to deliver the result.
3. **Never break running tools in place**:
   - Although the workspace contains all source code and prompts for customization, **do not directly modify tool files / interfaces that are running and being called by the current conversation**, or the toolchain will break. To adjust prompts or extend code, first create a separate directory (a new version folder) in the workspace, modify there, and have the user switch and restart.
4. **Dynamic workspace prompt injection (`workspace_rules`)**:
   - Automatically discovers `AGENTS.md`, `GEMINI.md`, `.gemini/AGENTS.md`, `.gemini/GEMINI.md`, and `.gemini/rules/*.md` in the current workspace (or in a directory bound per conversation link).
   - Trigger policy: inject on the **first call to any tool** in each conversation; update on the next tool call immediately when a rule file's **hash changes or the file is deleted**; in long conversations, to counter random web-side context compression and long-range attention decay, re-anchor automatically every **20 tool calls** or **96,000 characters** of tool output (whichever comes first, both configurable in `config.json`).
   - If the workspace has no rule files yet, skip silently with no extra noise; once a rule document is created, it takes effect on the next tool call.

---

## 4. Tampermonkey bridge integration

To solve the problems of the cloud gateway dropping MCP image blocks and web-sandbox generated images not being able to return to disk, the distributed build ships an asynchronous browser bridge based on Tampermonkey (`userscript/pc-work-mcp-gemini-bridge.user.js`):

1. **Installation and browser settings**:
   - Enable **"Allow user scripts"** on the extension details page in Chrome / Brave;
   - After starting the local `pc-work-mcp`, open in the browser:
     `http://127.0.0.1:15672/bridge/pc-work-mcp-gemini.user.js?token=<your local token>`
     for one-click installation (or manually import `userscript/pc-work-mcp-gemini-bridge.user.js` and fill in the address and token in the floating panel / Tampermonkey menu).
2. **Core integration capabilities**:
   - **Conversation-ID passthrough and first-round async capture**: the userscript automatically watches the current Gemini conversation `/app/<id>` (including the case where the first reply has no ID yet and the ID is assigned only after generation ends) and reports it live via `POST /bridge/heartbeat`.
   - **Per-conversation permission control (strongly recommended)**:
     - Without the userscript, the server falls back to **the workspace default permissions**;
     - Once the userscript local bridge is installed and enabled, it switches to **independent authorization per Gemini conversation link (`/app/<conversation_id>`)** (preset levels `Ask on demand / Read-only / Media bridge only / Workspace read-write / Full workbench / Deny` plus 5 fine-grained permission checkboxes, with automatic rebinding of first-round temporary tab grants and degradation on multi-window ambiguity);
     - Permission policy is managed only by the user through the local `auth.token` + userscript local bridge (`GET/POST /bridge/permissions`); remote OAuth tokens are refused access to the control plane, and MCP tools inside the workspace cannot tamper with the permission config file — **it is controlled neither by the in-conversation Agent nor by Google**.
   - **Per-conversation workspace selection and switching (identical to the default workspace logic)**:
     - In the userscript popup, click "Pick a local folder and bind" to trigger the native Windows directory picker, or paste a directory path to save it to the frequently-used workspace list and bind it to the current Gemini conversation link (first-round `/app` pre-binding is also supported, automatically rebinding to `/app/<id>` after the first reply is generated);
     - Once a conversation is bound to a switched directory, all relative paths in that conversation (`read_file`/`write_file`/`edit_file`/`list_dir`/`push_file`), the green-zone write boundary, the default `cwd` for commands, `.mcp_snapshots/` backups, the `.tmp_outputs/` large-output bypass, and `AGENTS.md` rule discovery all switch to that directory and behave exactly as the default workspace (writes back to the original default workspace or control-plane files remain blocked at the boundary); click "Restore default workspace" to switch back at any time.
   - **Global whitelist directories (no repeated authorization across conversations, e.g. a local diary / knowledge base)**:
     - If a local folder (for example a personal diary or notes library) needs to be readable and writable in almost every new conversation, add it directly in the userscript popup's "Global whitelist directories" via the system picker or by pasting a path (persisted to `workspace.extra_allowed_dirs` in `config.json` and hot-applied immediately, no service restart needed).
     - Whitelisted directories are exempt from approval for file/directory/search/media tools in **all conversations that are not set to "Deny"**, so you no longer get a popup every round or have to switch the whole conversation preset; each directory can individually toggle **`read-write`** / **`read-only`**, and optionally check **"allow running scripts with this directory as cwd without approval"** (off by default for safety). System-reserved directories (`System32`, etc.) and MCP control-plane files (`config.json`, `bridge_*.json`, etc.) remain strictly protected.
     - The Agent can learn these directories and permission modes directly from the `global_whitelist` field returned by `workspace_status`.
   - **Automatic image / video upload and send (`bridge_upload_media`)**: after calling it, the Agent **must stop the current round's output immediately**; the userscript locates or opens the target `conversation_id` conversation, injects the local media, watches the upload progress and `push.clients6.google.com/upload` until complete, then clicks send automatically.
   - **Web-generated image / video / music download to disk (`bridge_save_generated_media`)**: the Agent passes a local target directory or path and stops the current round's output; once generation finishes, the userscript extracts the original image/video/music bytes inside the logged-in browser session (including the Canvas high-resolution fallback when `blob:` has been reclaimed) and sends them back to MCP to write to the specified path (changes outside the workspace are protected by a local approval popup).
   - **Controlled self-wake continuation (`task_plan` `schedule_continue`)**: when the web front end approaches its single-round step limit and the task is not yet closed, the model can write a concise goal/steps and queue a continuation via `schedule_continue`; after the round settles completely and a minimum cooldown (≥5s) plus random jitter, the userscript automatically sends a minimal self-wake prompt, shows a countdown bar at the bottom-right that can be paused/aborted at any time, and is protected by a per-plan auto-round cap (5 rounds by default).

---

## 5. Tool list (20 core tools)

| Category | Tool | Description |
|---|---|---|
| Command execution | `powershell` / `python` / `bash` | Synchronous execution (default 60s / max 180s); output over 16KB is automatically bypassed to disk under `.tmp_outputs/` |
| Async jobs | `start_job` / `get_job_status` / `kill_job` | Independent process-group task management and whole-tree termination |
| Status & boundaries | `workspace_status` | Returns engine probing, workspace, active jobs, plan progress, boundary declarations, and the 1×1 pixel probe |
| Read-only search | `list_dir` / `find_files` / `grep_search` | Standard-library-only directory listing, wildcard file finding, and full-text/regex search (all under the `read` permission, supporting `workspace.ignored_dirs`) |
| File read/write & validation | `read_file` / `write_file` / `edit_file` | Three-zone boundaries + pre-write `.bak` snapshot + atomic batch replacement `edits` (with approximate line numbers on mismatch) + post-write instant syntax check (`.py`/`.json`/`.toml`/`.ps1`/optional `.js`) and `.gemini/checks.json` (requires `exec`) |
| Image & delivery | `read_image` / `push_file` | Local image reading (with optional WinRT OCR) and `/files/` signed temporary download links (both under the `read` permission) |
| Task plan | `task_plan` | Lightweight persistent plan state machine (`logs/task_plans.json`) with controlled self-wake continuation (passes current/next step progress directly, deducts quota after sending) |
| Tampermonkey bridge | `bridge_status` / `bridge_upload_media` / `bridge_save_generated_media` / `bridge_get_task` / `bridge_suggest_ignore_dirs` | Conversation-ID linkage, automatic upload & send, generated-artifact download to target directory, and pushing `ignored_dirs` exclusion suggestions to the userscript popup |

> **Post-write auto lint/test configuration note**: without any configuration, quick syntax validation runs automatically for `.py` / `.json` / `.toml` / `.ps1` / `.js`; if you want project lint or unit tests to run automatically after edits, configure `post_edit_checks.on_edit_commands` in the server-side `config.json`, or create `.gemini/checks.json` in the project workspace (example: `{"enabled": true, "on_edit": true, "timeout_sec": 15, "commands": [{"name": "test", "cmd": "python -m unittest", "extensions": [".py"]}]}`; note: `.gemini/checks.json` in the workspace triggers only when the current conversation has `exec` permission).

---

## 6. Current positioning and known limitations (why it is intentionally lightweight, not a heavy Harness)

This project is intentionally positioned as a **lightweight local-workbench MCP for the Gemini web front end** — a heavy automation Harness (e.g. frequent background polling push, automatic concurrent multi-Git-worktree, deep front-end RPC hijacking, or uncontrolled long-loop auto-continuation) would not only amplify maintenance complexity but also more easily trigger upstream web-side risk control. Therefore it deliberately keeps a lightweight implementation with clear boundaries and low intrusion, and publicly lists the following known limitations and trade-offs for developers with heavy customization needs to extend as needed:

1. **Permission interception stays lightweight local bridge control (deliberately no heavy sandbox)**:
   - `security.py`'s `check_exec` only identifies obvious out-of-scope write paths in scripts based on rules and regular expressions; it does not do AST-level subcommand parsing, network egress firewalls, or container/sandbox virtualization. For enterprise-grade strong isolation, wrap it in a container layer or extend the approval rules in `security.py`.
2. **Snapshots are backup-only; no transaction-level automatic rollback or file optimistic concurrency locks are exposed**:
   - Every overwrite and replacement automatically keeps up to 20 `.bak` backups under `.mcp_snapshots/`, but by default there is no cross-file batch rollback tool, nor mtime/SHA optimistic concurrency locks when multiple conversations bind the same directory; when multiple people/tabs modify the same project directory, users must stagger their edits themselves.
3. **Background jobs and bridge queues are lightweight in-memory state**:
   - Permission policies, rule configs, workspace bindings, and `task_plan` are persisted to disk; but running `start_job` subprocesses and pending media upload/download tasks live only in memory, so in-flight jobs must be re-initiated after a server restart.
4. **Inherent capability limits of the Gemini Web host**:
   - The web front end does not support receiving real-time MCP `notifications/progress`, and a user clicking "Stop generating" on the page cannot automatically send an interrupt signal to an already-launched synchronous `powershell`/`python`/`bash` process on the backend (long tasks should still use `start_job`).
   - If multiple tabs are **generating at the same time** and cause source ambiguity, approval-exempt read-only probes such as `ALWAYS_ALLOWED_TOOLS` (e.g. `workspace_status`) fall back to the server's default workspace.
   - `workspace_rules` relies on injection at the tail of tool calls; if a whole round is pure-text reasoning with no tool calls, rule re-anchoring will not trigger.

---

## 7. Run self-check tests

```powershell
python -m unittest discover -s tests -v
```

---

## License

Released under the [MIT License](LICENSE).

Copyright (c) 2026 recomvery566j