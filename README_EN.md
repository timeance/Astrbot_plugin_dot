<p align="center">
  <img src="logo.png" width="120" alt="astrbot_plugin_dot logo" />
</p>

<h1 align="center">Dot for AstrBot</h1>

<p align="center">
  <a href="README.md">中文</a> ·
  <a href="USER_TEST.md">User checks</a> ·
  <a href="docs/PROTOCOL_MATRIX.md">Protocol matrix</a> ·
  <a href="docs/THIRD_PARTY.md">Third-party notices</a>
</p>

Connect your private WeChat, QQ and Lark conversations to one existing ChatGPT Dot. One owner uses one account and one selected Dot across multiple platform instances. The plugin relays messages and reconciles history. It does not manage AI context, serve a general model or handle group chats.

**0.1.0 is a candidate for user testing.** The native client, management page, recovery and decision paths are implemented and tested offline with synthetic traffic. Real AstrBot integration, device login, platform delivery, proxy handshakes and each interaction type still need user checks. Proprietary media, form and picker formats are not fully verified. Use ChatGPT for unsupported requests. A successful API call does not prove delivery.

## Architecture and key flows

### 1. Overall architecture & multi-channel routing

```mermaid
flowchart LR
  WX["WeChat DM<br/>(weixin_oc · direct)"] --> R["AstrBot DotPlugin<br/>Priority 10000"]
  QQ["QQ DM<br/>(aiocqhttp · *dot / *zar)"] --> R
  FS["Feishu/Lark DM<br/>(lark · string IDs)"] --> R

  R -->|"Unmatched / Unbound"| OTHER["Existing AstrBot Plugins"]
  R -->|"Matched + stop_event()"| SYNC["Routing & Sync Engine<br/>(SQLite WAL · cursors/queue/inbox)"]
  WEB["3-Tab Notion WebUI<br/>(Dashboard Admin + Same-Origin)"] <--> SYNC

  SYNC -->|"Native DotClient"| PROXY["Optional Proxy<br/>(HTTP/HTTPS/SOCKS5/SOCKS5H)"]
  PROXY -->|"HTTPS + WebSocket"| DOT["Existing OpenAI Dot Room<br/>(Single Source of Context)"]
```

### 2. Inbound/outbound reliability & recovery

```mermaid
flowchart TD
  IN["Verified Owner DM"] -->|"Persist request_id + sending"| SUB["Submit to Dot"]
  SUB -->|"Ack"| LINK["Link room_messages"]
  SUB -->|"Timeout / Crash"| LOOKUP["Read-only lookup by request_id"]
  LOOKUP -->|"Found"| LINK
  LOOKUP -->|"Not found"| IN_UNC["Keep uncertain<br/>Never re-run Dot"]

  LIVE["Dot Live + Incremental Fetch"] -->|"Verify sender via room member table"| FILTER["Filter progress/deltas<br/>Evaluate assistant_only / full"]
  FILTER -->|"Dedup & suppress source echo"| OUTQ["Persist pending → sending"]
  OUTQ -->|"send_message returns True"| SENT["sent_called<br/>(API return only)"]
  OUTQ -->|"Returns False / Invalid target"| FROZEN["failed_frozen<br/>Freeze channel for repair"]
  OUTQ -->|"Timeout / Error / Restart"| OUT_UNC["uncertain inbox<br/>Excluded from bulk · manual confirm"]
```

### 3. D1 structured interaction once-only state machine

```mermaid
stateDiagram-v2
  [*] --> open: Verified upstream structured event
  open --> confirm_wait: MCP persistent scope (always) 60s 2nd confirm
  confirm_wait --> submitting: Matching confirm nonce
  confirm_wait --> open: Expired or cancelled (zero writes)
  open --> submitting: Atomic transition (at most once)
  submitting --> submitted: Upstream confirms applied
  submitting --> uncertain: 401 / Timeout / Restart (never replayed)
  uncertain --> closed_or_changed: Read-only refresh (never assumes success)
  open --> closed: Handled elsewhere / Fingerprint changed
  open --> expired: Expired or Dot switched
```

## Installation and setup

1. Back up existing data and use an isolated AstrBot v4.30.0+ instance (offline tests use Python 3.12). From the source tree, `python scripts/build_zip.py` produces `dist/astrbot_plugin_dot-0.1.0.zip`. Upload this archive in AstrBot's plugin manager.
2. Alternatively, extract it under `data/plugins/` with exactly one `astrbot_plugin_dot/` directory containing `main.py` and `metadata.yaml`. If necessary, run `python -m pip install -r requirements.txt` in that directory with AstrBot's interpreter, then load the plugin. Do not install both copies.
3. The only native setting is `relay_enabled`, off by default. Open **Dot** in Dashboard extensions as an administrator. Writes require the same origin. An API key is not sufficient. Restrict Dashboard access: administrators can read inbox content and control bindings.
4. **Connection and account (连接与账号)**: configure a proxy first if needed. Read the warning, request a device code (获取设备码), visit the displayed authorization site manually, enter the user code and check authorization (检查授权). You can cancel or request a new code after expiry. Verify the account, choose an existing Dot (选择 Dot) and confirm (确认选择). Check ChatGPT if no suitable conversation appears.
5. **Channels and sync (渠道与同步)**: sign in to each platform in AstrBot first. With forwarding off, choose 绑定渠道, enter the platform instance ID and start pairing (发起配对). Within five minutes send the exact `/dot pair …` instruction shown, in your own private chat on that instance. Refresh (刷新配对), check the instance and masked identity, then confirm (确认绑定). Repeat per channel. Identity is based on instance and sender, not display name or session address.
6. Check each effective policy (实际生效), enable forwarding (启用转发) on the first tab and test a channel (测试发送) while listening. Initial sync starts at the latest position. Pause (暂停) and resume (恢复) as needed. Switching Dot pauses forwarding, freezes old queues, retires bindings and invalidates attachment waits and interactions. Turn forwarding off, pair again, enable and resume if still paused.

**Proxy (配置代理)**: use a trusted `http`, `https`, `socks5` or `socks5h` URL with a host and explicit port 1–65535, e.g. `socks5h://proxy.example:1080`. No path, query or fragment. Supply both username and password for authentication and percent-encode reserved characters. Status masks credentials. Changes rebuild Dot HTTP and WebSocket connections; recheck authorization. Leave blank or clear (清除代理) for a direct connection without environment proxies. Platform adapter settings are separate.

## Channels and commands

| Adapter | Private chat behavior |
|---|---|
| WeChat `weixin_oc` | Direct by default. Ordinary messages go to Dot. Use `/dot` for controls. |
| QQ `aiocqhttp` | Prefix by default. `*dot` or `*zar` must end the message or precede whitespace. `*dot continue` matches; `*dotx`, `*签到` and unprefixed replies stay in the normal pipeline. Edit prefixes per channel. Priority 10000 cannot undo earlier handlers; reorder or isolate conflicting plugins. |
| Lark `lark` | Direct by default. Start a private chat to establish routing. Keep IDs as strings. Verify the instance, open_id and chat_id if routing fails; never guess a recipient. |

Prefixes affect inbound traffic only. The global default `assistant_only` forwards final replies, proactive messages and action requests, not progress or streaming fragments. Global policy changes affect `inherit` channels. `full` adds verified future inputs from your other endpoints without backfilling history or echoing to the source. Ambiguous origins are held for review. Global display (`[我]` or plain) and recovery edits overwrite existing channel values and apply to new ones. Edit exceptions individually afterwards.

Replace `/dot` below with your configured prefix on prefix channels, e.g. `*dot status`. Use the eight lowercase hex digits from the current channel's valid card as CODE. Check the target and scope before acting.

| Action | Command |
|---|---|
| Local controls | `/dot status`, `/dot inbox`, `/dot help`, `/dot attach` (next attachment within 60 seconds), `/dot cancel-attach`. |
| Binary | `/dot approve CODE` once or `/dot deny CODE` to decline. |
| MCP tool | `/dot approve CODE once` or deny. Use `session` or `always` only when offered. Persistent grants also require `/dot confirm CODE NONCE` on that channel within 60 seconds and before expiry. |
| Single-select form | `/dot choose CODE 2` sends the second option's stored value. |
| option_picker | `/dot choose CODE 1` selects the first option on the original message, not a form. |
| Multi-select | `/dot choose CODE 1,3` submits one ordered collection. Respect count limits; no duplicate indices. |
| Free text | `/dot answer CODE text` accepts spaces, newlines and literal commands without recursion. Field limits apply, up to 4096 characters. |
| Unknown or ambiguous | No actionable code. Review in ChatGPT. Plain chat cannot create an approval. |

For QQ, quote a verifiable attachment in the same private conversation with `*dot` and optional text. If the quote cannot be read, send `*dot attach` then resend the original file. Use PNG, JPEG, UTF-8 plain text or PDF, at most eight files and 10 MiB total, subject to stricter limits. Voice requires a platform-provided transcript.

## Inbox and diagnostics (收件箱与诊断)

By default each channel resumes only known pending messages, the newest 20 within 24 hours, oldest first. Overflow (超限待补发) defaults to seven days of retention. Select up to 50 segments to resend or delete. Shortening retention can erase content. For `uncertain` (结果未知), check chat history, destination and segment before confirming an individual resend (确认补发). It can duplicate a message but never reruns Dot. Unknown inbound submissions use read-only request ID lookup. Decisions are not replayed. Read-only refresh (只读刷新) cannot establish who closed a request.

| Symptom | Action |
|---|---|
| WeChat explicitly lacks `context_token` | Send a private WeChat message, then try receiving again. |
| `getupdates` returns `-14` and login was cleared | Scan again on the AstrBot platform page. |
| Offline or unknown failure | Check diagnostics, platform and network. Do not infer delivery or session expiry. |
| Proxy failure | Check URL, credentials, certificates, SOCKS dependencies and effective settings. Clear only if direct access is acceptable. Stop on access challenges and verify the account manually. |
| `instance_busy` or frozen channel | Wait for the old instance to stop. Check for duplicate loads; never force-delete locks. Verify platform account and target, disable forwarding and re-pair if necessary. |

Export diagnostics (导出诊断) for timestamps and event codes only. Do not share inbox content, attachments, screenshots, device or pairing codes, or proxy credentials.

## Privacy and maintenance

This unofficial protocol may change or stop working. Authorization may extend beyond the selected room. The plugin never imports existing browser, Codex or sub2api credentials or automatically opens a browser. Messages and files pass through the host, relevant platforms and upstream. Check every destination before enabling full sync.

Under `get_astrbot_plugin_data_path()/astrbot_plugin_dot/`, `private/credentials.json` and `private/proxy_url` are access-restricted **plaintext**, separate from configuration and `dot.sqlite`. The database, WAL, SHM, media and backups can also contain private data. Restrict access and keep them out of source and distribution archives.

- Upgrade: disable forwarding, stop the plugin, privately back up its data and settings, replace code and update dependencies. Loading migrates SQLite to v4. Reloading preserves data. Stop on unknown versions; restore matching code and cold backup together instead of forcing a downgrade.
- Remove: disable forwarding, unbind channels, clear the proxy and log out (退出账号). Local logout does not revoke upstream access. Review and revoke the relevant authorization or session in ChatGPT account security settings. Stop the plugin, verify handles are released and uninstall. When ready to erase, remove only this plugin's code and dedicated data directory including private files, media, database and locks. Remove its configuration through AstrBot and handle backups separately. Never delete shared parent directories. Platform and upstream copies remain.

[Apache-2.0 License](LICENSE). Preserve [NOTICE](NOTICE) when redistributing.
