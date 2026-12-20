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
- **Multi-channel coexistence**: WeChat defaults to `direct`, QQ defaults to strict prefixes (`*dot` / `!dot`, customizable) so unmatched messages keep flowing to your existing AstrBot plugins, and Feishu/Lark shares the same channel abstraction.
- **Structured interactions (D1)**: Supports binary confirmations, Codex MCP tool approvals (with 2nd confirmation for persistent scopes), single-select forms, `option_picker`, multi-select, and free-text inputs.
- **Dedicated Notion-style WebUI**: Native config keeps only the `relay_enabled` toggle. Login, channels, proxy, inbox, and diagnostics live in a light 3-tab AstrBot plugin page.
- **Built-in proxy support**: Supports HTTP, HTTPS, SOCKS5, and SOCKS5H proxies for both Dot HTTP requests and WebSocket live updates.

---

## How It Works

Private chats from WeChat, QQ, and Feishu enter AstrBot and pass through the plugin's routing gate: matched messages go to the sync engine and your existing Dot room (optionally via proxy), while unmatched messages stay in your normal AstrBot plugin pipeline.

![System architecture and multi-channel routing](docs/images/architecture.svg)

Inbound submissions persist a stable `request_id` before calling Dot so timeouts or restarts perform a read-only lookup instead of re-running Dot; outbound delivery verifies senders via the room member table and isolates uncertain deliveries.

![Inbound/outbound sync, echo suppression, and recovery](docs/images/sync-flow.svg)

Validated upstream structured requests are rendered as 8-character short-code cards and guarded by an atomic `open -> submitting` state machine so concurrent WeChat/QQ responses submit at most once.

![D1 structured interactions and once-only protection](docs/images/interactions.svg)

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
   - Connect your bot in AstrBot. Check the target DM's profile and session overrides: `astrbot_plugin_dot` must be allowed there as well as enabled globally.
   - Select the bot in the channel binding dialog. If it is missing, check its connection or send `/sid` in a DM and enter the **Bot ID** manually (not the UID or full UMO).
   - Start pairing, send the generated `/dot pair ...` command to that bot in your own DM within 5 minutes, then refresh pairing and check the masked identity, target Dot and sync scope.
   - Confirm binding and forwarding. The listener briefly stops during binding. Successful binding enables forwarding for all active channels and clears any pause.
   - Adjust per-channel trigger mode (`direct` / `prefix`) and sync mode (`assistant_only` / `full`).
3. **Verify Forwarding**: Once the listener is running, use **Test Send**. If binding succeeded but forwarding could not be confirmed, check the switch in the first tab without pairing again.

---

## Channels & Commands

| Adapter | Default Mode | Behavior |
| :--- | :--- | :--- |
| WeChat `weixin_oc` | `direct` | Plain DMs go straight to Dot; use `/dot` for local commands. |
| QQ OneBot v11 `aiocqhttp` | `prefix` | Matches `*dot` or `!dot` followed by whitespace or end-of-message (`*dotx`, `*签到`, and unprefixed quotes pass through). |
| QQ Official Bot `qq_official` / `qq_official_webhook` | `prefix` | WebSocket / Webhook C2C only. Same prefixes as OneBot. No groups or guild DMs. |
| Feishu/Lark `lark` | `direct` | Owner DMs only; keeps string IDs intact. |

- **Outbound sync**: Defaults to `assistant_only` (forwards final replies, proactive messages, and action cards; hides progress and streaming deltas). Enabling `full` on a channel forwards future owner messages from other endpoints without backfilling history or echoing back to the source.
- **Attachments & quotes**: On OneBot, quote an attachment in the same DM with `*dot`; if the quote cannot be read, send `*dot attach` and upload the original file within 60s. Supports PNG, JPEG, UTF-8 text, and PDF (up to 8 files / 10 MiB total, subject to stricter platform limits). Voice messages use platform-provided transcripts.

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
