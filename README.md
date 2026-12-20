<p align="center">
  <img src="logo.png" width="120" alt="astrbot_plugin_dot logo" />
</p>

<h1 align="center">astrbot_plugin_dot</h1>

<p align="center">
  将已有的 OpenAI Dot 主对话接入 AstrBot，支持微信、QQ 和飞书私聊同步与交互。
</p>

<p align="center">
  <a href="README_EN.md">English</a> ·
  <a href="USER_TEST.md">实机测试清单</a> ·
  <a href="docs/PROTOCOL_MATRIX.md">协议兼容矩阵</a> ·
  <a href="docs/THIRD_PARTY.md">第三方声明</a>
</p>

---

## 这是什么

`astrbot_plugin_dot` 是一个面向 AstrBot v4.30.0+ 的私聊桥接插件：把你自己的微信、QQ、飞书私聊接到 **一个已有的 ChatGPT Dot 主对话**。

- **只做通信与同步**：唯一上下文在 Dot 中，插件不调用普通 LLM、不拼接人格或知识库，也不处理群聊。
- **多渠道共存**：微信默认直通（`direct`），QQ 默认严格前缀（`*dot` / `*zar`），未命中消息继续走你原有的 AstrBot 插件；飞书单聊复用同一套路由抽象。
- **完整交互支持**：支持二元确认、Codex MCP 工具审批（持久授权二次确认）、单选表单、`option_picker`、多选和自由输入。
- **独立管理页**：原生配置仅保留 `relay_enabled` 总开关，完整配置（登录、渠道、代理、收件箱、诊断）都在 AstrBot 扩展页中的浅色 Notion 风格 WebUI 里完成。
- **内置网络代理**：支持 HTTP / HTTPS / SOCKS5 / SOCKS5H 代理，同时作用于 Dot 的 HTTP 与 WebSocket 连接。

---

## 工作原理

### 1. 整体架构与多渠道路由

```mermaid
flowchart LR
  WX["微信私聊<br/>weixin_oc · direct"] --> P["AstrBot DotPlugin<br/>优先级 10000"]
  QQ["QQ 私聊<br/>aiocqhttp · *dot / *zar"] --> P
  FS["飞书单聊<br/>lark · 字符串 ID"] --> P

  P -->|"未命中 / 非本人"| OTHER["原有 AstrBot 插件流程"]
  P -->|"命中并拦截"| CORE["路由与同步引擎<br/>SQLite WAL · 游标 / 队列 / 收件箱"]
  UI["独立 WebUI 三标签页<br/>连接与账号 / 渠道与同步 / 收件箱与诊断"] <--> CORE

  CORE -->|"原生 DotClient"| PROXY["可选代理<br/>HTTP / HTTPS / SOCKS5 / SOCKS5H"]
  PROXY -->|"HTTPS + WebSocket"| DOT["已有 OpenAI Dot 房间<br/>唯一上下文"]
```

### 2. 消息防重与 D1 交互状态机

```mermaid
flowchart TD
  subgraph MSG["消息防重与恢复"]
    IN["私聊上行"] -->|"持久化 request_id"| SUB["提交 Dot"]
    SUB -->|"超时/重启"| LOOKUP["按 request_id 只读回查"]
    LOOKUP -->|"未命中"| IN_U["标为 uncertain · 不重跑 Dot"]
    LIVE["Dot 实时 + 增量拉取"] --> OUT["按渠道出站 (assistant_only / full)"]
    OUT -->|"send_message=True"| OK["sent_called"]
    OUT -->|"False / 地址无效"| FRZ["冻结该渠道"]
    OUT -->|"超时/异常/重启"| OUT_U["进入 uncertain 收件箱 · 仅单条确认补发"]
  end

  subgraph D1["D1 结构化交互（最多提交一次）"]
    O["open (短编号)"] -->|"MCP always"| C["60s 二次确认"]
    C --> S["submitting (原子切换)"]
    O --> S
    S -->|"applied"| DONE["submitted"]
    S -->|"401 / 超时 / 重启"| U["uncertain (只读刷新 · 不重放)"]
  end
```

---

## 快速开始

### 1. 安装插件

- **推荐（ZIP 上传）**：下载或运行 `python scripts/build_zip.py` 生成 `dist/astrbot_plugin_dot-0.1.0.zip`，在 AstrBot 插件管理页上传安装。
- **手动安装**：解压到 `data/plugins/astrbot_plugin_dot/`（确保 `main.py` 与 `metadata.yaml` 在该目录第一层），如需补装依赖可执行：
  ```bash
  python -m pip install -r requirements.txt
  ```

### 2. 登录与配对

原生配置只有 `relay_enabled`（默认关闭）。用 Dashboard 管理员打开 **扩展功能 → Dot**：

1. **连接与账号**：
   - 如需代理，先点「配置代理」（例如 `socks5h://127.0.0.1:1080`，支持认证，界面仅显示掩码）。
   - 点「获取设备码」，手动打开页面给出的授权网址完成登录，返回点「检查授权」。
   - 选择你已有的 Dot 房间并确认。
2. **渠道与同步**：
   - 先在 AstrBot 平台页登好微信 / QQ / 飞书账号。
   - 保持转发关闭，点「绑定渠道」填入平台实例 ID 发起配对；5 分钟内用本人私聊发送页面生成的 `/dot pair ...`，回管理页核对脱敏身份并确认绑定。
   - 按渠道调整触发模式（`direct` / `prefix`）与同步策略（`assistant_only` / `full`）。
3. **开启转发**：回到「连接与账号」打开转发开关，即可点击「测试发送」验证。

---

## 渠道规则与命令速查

| 平台 | 默认模式 | 说明 |
| :--- | :--- | :--- |
| 微信 `weixin_oc` | `direct` | 私聊正文直接进入 Dot，管理命令使用 `/dot`。 |
| QQ `aiocqhttp` | `prefix` | 默认 `*dot` / `*zar` + 空白或结尾触发（`*dotx`、`*签到`、无前缀引用留给原插件）。 |
| 飞书 `lark` | `direct` | 仅限本人单聊，全程保留字符串 ID。 |

- **出站同步**：默认 `assistant_only`（只发 Dot 最终回复、主动消息和交互卡片，过滤进度与流式增量）。单渠道切到 `full` 后会同步今后来自其他端的本人提问，不补抄历史，也不向原渠道回显。
- **附件与引用**：QQ 支持引用同私聊附件并带 `*dot` 发送；若引用读取失败，按提示发 `*dot attach` 后在 60 秒内补发原件即可。支持 PNG / JPEG / UTF-8 文本 / PDF（单次最多 8 件、合计 10 MiB，取平台与上游更严限制）；语音使用平台提供的转写文本。

> 下表以直通端 `/dot` 为例，前缀端替换为实际前缀（如 `*dot status`）；`编号` 为当前私聊卡片中的 8 位短编号。

| 场景 | 命令 |
| :--- | :--- |
| 状态与附件 | `/dot status` · `/dot inbox` · `/dot help` · `/dot attach` · `/dot cancel-attach` |
| 二元确认 | `/dot approve 编号` · `/dot deny 编号` |
| MCP 工具审批 | `/dot approve 编号 once\|session\|always` · `/dot deny 编号`（`always` 需在 60 秒内补发 `/dot confirm 编号 确认码`） |
| 单选 / `option_picker` | `/dot choose 编号 2`（从 1 开始计数） |
| 多选 | `/dot choose 编号 1,3`（按顺序一次提交） |
| 自由输入 | `/dot answer 编号 文本内容`（支持空格、换行及 `*dot`/`/dot` 字面量，不递归触发命令） |

---

## 常见问题排查

| 现象 | 处理方式 |
| :--- | :--- |
| 微信提示缺少 `context_token` | 在微信私聊里主动发一条消息刷新窗口即可恢复接收。 |
| 微信 `getupdates` 返回 `-14` | 登录态已失效，前往 AstrBot 平台页重新扫码。 |
| 收件箱出现 `uncertain` | 代表投递结果未知（如超时或重启中断）。请先核对聊天记录，再单条确认补发（避免批量误重发，绝不会重跑 Dot）。 |
| 代理报错或切换后断连 | 检查代理格式（需显式端口、不含路径/查询参数）及 SOCKS 依赖；变更代理会重建连接，可清空代理切回直连排查。 |
| 提示 `instance_busy` | 旧实例尚未完全释放锁，等待其退出或检查是否重复加载了同一插件。 |

### 升级与卸载

- **升级**：关闭转发并停止插件，备份插件数据目录（`get_astrbot_plugin_data_path()/astrbot_plugin_dot/`），替换代码并更新依赖后重启，SQLite 会自动迁移至最新结构。
- **卸载**：关闭转发后按需在管理页解绑并点「退出账号」（如需彻底撤销远端授权，请同步在 ChatGPT 账号安全设置中移除），停止并卸载插件；确认不再需要时再手动删除该插件专属数据目录。

---

## 开发与测试

```bash
# 离线单元测试与回归（166 项 Python + 9 项前端 DOM 契约）
.venv/Scripts/python.exe -m pytest -v
node --test tests/view.test.mjs
ruff check

# 构建可安装插件 ZIP
.venv/Scripts/python.exe scripts/build_zip.py
```

---

## 说明与许可

- 本项目为非官方社区插件，依赖非公开 Dot 房间协议，上游接口变更可能导致功能中断。
- 插件凭据与代理配置独立存放在受限私有文件中，**不会**读取浏览器、Codex 或 sub2api 的现有登录凭据，也不会自动打开浏览器。
- `v0.1.0` 已完成本地离线回归测试，真实上游协议与宿主环境验收请参考 [USER_TEST.md](USER_TEST.md)，协议细节与已知边界见 [docs/PROTOCOL_MATRIX.md](docs/PROTOCOL_MATRIX.md)。
- 基于 [Apache-2.0](LICENSE) 开源，再分发请保留 [NOTICE](NOTICE) 与 [docs/THIRD_PARTY.md](docs/THIRD_PARTY.md)。
