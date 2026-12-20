<p align="center">
  <img src="logo.png" width="120" alt="astrbot_plugin_dot logo" />
</p>

<h1 align="center">astrbot_plugin_dot</h1>

<p align="center">
  Bridge your private WeChat, QQ, and Feishu/Lark chats in AstrBot to an existing OpenAI Dot conversation.
</p>

<p align="center">
  <a href="README.md">中文</a> ·
  <a href="USER_TEST.md">Live Test Checklist</a> ·
  <a href="docs/PROTOCOL_MATRIX.md">Protocol Matrix</a> ·
  <a href="docs/THIRD_PARTY.md">Third-Party Notices</a>
</p>

---

## Overview

`astrbot_plugin_dot` is a private-chat relay plugin for AstrBot v4.30.0+. It connects your WeChat, QQ, and Feishu/Lark DMs to **one existing ChatGPT Dot conversation**.

- **Pure relay & sync**: All conversation context stays in Dot. The plugin does not call general LLMs, inject personas/history, or handle group chats.
- **Multi-channel coexistence**: WeChat defaults to `direct`, QQ defaults to strict prefixes (`*dot` / `*zar`) so unmatched messages keep flowing to your existing AstrBot plugins, and Feishu/Lark shares the same channel abstraction.
- **Structured interactions (D1)**: Supports binary confirmations, Codex MCP tool approvals (with 2nd confirmation for persistent scopes), single-select forms, `option_picker`, multi-select, and free-text inputs.
- **Dedicated Notion-style WebUI**: Native config keeps only the `relay_enabled` toggle. Login, channels, proxy, inbox, and diagnostics live in a light 3-tab AstrBot plugin page.
- **Built-in proxy support**: Supports HTTP, HTTPS, SOCKS5, and SOCKS5H proxies for both Dot HTTP requests and WebSocket live updates.

---

## How It Works

### 1. Architecture & Multi-Channel Routing

```mermaid
flowchart LR
  WX["WeChat DM<br/>weixin_oc · direct"] --> P["AstrBot DotPlugin<br/>Priority 10000"]
  QQ["QQ DM<br/>aiocqhttp · *dot / *zar"] --> P
  FS["Feishu/Lark DM<br/>lark · string IDs"] --> P

  P -->|"Unmatched / Non-owner"| OTHER["Existing AstrBot Plugins"]
  P -->|"Matched & intercepted"| CORE["Routing & Sync Engine<br/>SQLite WAL · cursors / queue / inbox"]
  UI["3-Tab WebUI<br/>Connection / Channels / Inbox"] <--> CORE

  CORE -->|"Native DotClient"| PROXY["Optional Proxy<br/>HTTP / HTTPS / SOCKS5 / SOCKS5H"]
  PROXY -->|"HTTPS + WebSocket"| DOT["Existing OpenAI Dot Room<br/>Single Source of Context"]
```

### 2. Deduplication & D1 Interaction State Machine

```mermaid
flowchart TD
  subgraph MSG["Message Reliability & Recovery"]
    IN["Owner DM Inbound"] -->|"Persist request_id"| SUB["Submit to Dot"]
    SUB -->|"Timeout / Restart"| LOOKUP["Read-only lookup by request_id"]
    LOOKUP -->|"Not found"| IN_U["Keep uncertain · Never re-run Dot"]
    LIVE["Dot Live + Incremental Fetch"] --> OUT["Per-channel outbound (assistant_only / full)"]
    OUT -->|"send_message=True"| OK["sent_called"]
    OUT -->|"False / Invalid target"| FRZ["Freeze channel"]
    OUT -->|"Timeout / Error / Restart"| OUT_U["uncertain inbox · manual confirm only"]
  end

  subgraph D1["D1 Structured Interactions (At-Most-Once)"]
    O["open (short code)"] -->|"MCP always"| C["60s 2nd confirm"]
    C --> S["submitting (atomic)"]
    O --> S
    S -->|"applied"| DONE["submitted"]
    S -->|"401 / Timeout / Restart"| U["uncertain (read-only refresh · no replay)"]
  end
```

---

## Quick Start

### 1. Install

- **Recommended (ZIP upload)**: Run `python scripts/build_zip.py` to build `dist/astrbot_plugin_dot-0.1.0.zip` and upload it in AstrBot's plugin manager.
- **Manual install**: Extract to `data/plugins/astrbot_plugin_dot/` (so `main.py` and `metadata.yaml` sit at the top level) and install dependencies if needed:
  ```bash
  python -m pip install -r requirements.txt
  ```

### 2. Connect & Pair

Only `relay_enabled` (default `false`) appears in AstrBot's native plugin config. Open **Extensions → Dot** as a Dashboard administrator:

1. **Connection & Account**:
   - Optionally configure a proxy (e.g. `socks5h://127.0.0.1:1080`; credentials are masked in UI/logs).
   - Click **Request Device Code**, sign in manually at the displayed URL, then click **Check Authorization**.
   - Select your existing Dot room and confirm.
2. **Channels & Sync**:
   - Sign in to your WeChat / QQ / Feishu adapter in AstrBot first.
   - Keep forwarding off, start a pairing challenge for your platform instance ID, send the `/dot pair ...` code from your own DM within 5 minutes, and confirm the masked identity in the WebUI.
   - Adjust per-channel trigger mode (`direct` / `prefix`) and sync mode (`assistant_only` / `full`).
3. **Enable Forwarding**: Turn on forwarding in the first tab and use **Test Send** to verify delivery.

---

## Channels & Commands

| Adapter | Default Mode | Behavior |
| :--- | :--- | :--- |
| WeChat `weixin_oc` | `direct` | Plain DMs go straight to Dot; use `/dot` for local commands. |
| QQ `aiocqhttp` | `prefix` | Matches `*dot` or `*zar` followed by whitespace or end-of-message (`*dotx`, `*签到`, and unprefixed quotes pass through). |
| Feishu/Lark `lark` | `direct` | Owner DMs only; keeps string IDs intact. |

- **Outbound sync**: Defaults to `assistant_only` (forwards final replies, proactive messages, and action cards; hides progress and streaming deltas). Enabling `full` on a channel forwards future owner messages from other endpoints without backfilling history or echoing back to the source.
- **Attachments & quotes**: On QQ, quote an attachment in the same DM with `*dot`; if the quote cannot be read, send `*dot attach` and upload the original file within 60s. Supports PNG, JPEG, UTF-8 text, and PDF (up to 8 files / 10 MiB total, subject to stricter platform limits). Voice messages use platform-provided transcripts.

> Replace `/dot` with your configured prefix on prefix channels (e.g. `*dot status`). `CODE` is the 8-character hex code from the card in that chat.

| Action | Command |
| :--- | :--- |
| Local controls | `/dot status` · `/dot inbox` · `/dot help` · `/dot attach` · `/dot cancel-attach` |
| Binary confirm | `/dot approve CODE` · `/dot deny CODE` |
| MCP tool approval | `/dot approve CODE once\|session\|always` · `/dot deny CODE` (`always` requires `/dot confirm CODE NONCE` within 60s) |
| Single-select / `option_picker` | `/dot choose CODE 2` (1-based index) |
| Multi-select | `/dot choose CODE 1,3` (single ordered submission) |
| Free text | `/dot answer CODE your text` (preserves spaces, newlines, and literal `*dot`/`/dot` without recursion) |

---

## Troubleshooting

| Issue | What to do |
| :--- | :--- |
| WeChat missing `context_token` | Send a private message in WeChat to refresh the reply window. |
| WeChat `getupdates` returns `-14` | Session expired; scan the QR code again on the AstrBot platform page. |
| `uncertain` item in Inbox | Delivery outcome is unknown (timeout or restart). Check your chat history first, then confirm per-item resend if needed (never re-runs Dot). |
| Proxy error or disconnect | Verify proxy URL format (explicit port, no path/query) and SOCKS dependencies; clear the proxy to test direct connectivity. |
| `instance_busy` | Another instance still holds the lock; wait for it to shut down or check for duplicate plugin copies. |

### Upgrade & Uninstall

- **Upgrade**: Disable forwarding, stop the plugin, back up `get_astrbot_plugin_data_path()/astrbot_plugin_dot/`, replace the plugin files and dependencies, then restart. SQLite migrates automatically.
- **Uninstall**: Disable forwarding, unbind channels, and click **Log Out** in the WebUI (also revoke the session in ChatGPT account security settings if needed), then uninstall the plugin and remove its dedicated data directory when no longer needed.

---

## Development & Testing

```bash
# Run offline unit & regression tests (166 Python + 9 WebUI DOM contract tests)
.venv/Scripts/python.exe -m pytest -v
node --test tests/view.test.mjs
ruff check

# Build reproducible AstrBot plugin ZIP
.venv/Scripts/python.exe scripts/build_zip.py
```

---

## Notes & License

- Unofficial community plugin built on non-public Dot room endpoints; upstream changes may break compatibility.
- Credentials and proxy settings are stored locally in restricted plugin files. The plugin never reads existing browser, Codex, or sub2api logins and never opens a browser automatically.
- `v0.1.0` is verified with offline regression tests. For live host and upstream verification, follow [USER_TEST.md](USER_TEST.md); protocol details and boundaries are documented in [docs/PROTOCOL_MATRIX.md](docs/PROTOCOL_MATRIX.md).
- Licensed under [Apache-2.0](LICENSE). Please preserve [NOTICE](NOTICE) and [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md) when redistributing.
