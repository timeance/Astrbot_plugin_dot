<p align="center">
  <img src="logo.png" width="120" alt="astrbot_plugin_dot logo" />
</p>

<h1 align="center">Dot · AstrBot 私聊桥接</h1>

<p align="center">
  <a href="README_EN.md">English</a> ·
  <a href="USER_TEST.md">用户验收</a> ·
  <a href="docs/PROTOCOL_MATRIX.md">协议矩阵</a> ·
  <a href="docs/THIRD_PARTY.md">第三方声明</a>
</p>

把本人的微信、QQ、飞书私聊接到一个已有的 ChatGPT Dot。一个主人、一个账号、一个选中的 Dot，可绑定多个平台实例。插件只转发通信、同步和关联消息，不维护 AI 上下文，不提供普通模型服务，不接群聊。

**0.1.0 是待实测候选包。** 本地客户端、管理页、恢复和交互路径已实现，离线测试使用合成报文和替代的外部边界。真实宿主、设备授权、平台投递、代理及每类交互均待用户验证。专有附件、表单和选择器载荷并未全部证实；不能识别时回 ChatGPT 操作。详见协议矩阵，不把接口返回当作送达。

## 架构与核心流程

### 1. 整体架构与多渠道路由

```mermaid
flowchart LR
  WX["微信私聊<br/>(weixin_oc · direct)"] --> R["AstrBot DotPlugin<br/>优先级 10000"]
  QQ["QQ 私聊<br/>(aiocqhttp · *dot / *zar)"] --> R
  FS["飞书单聊<br/>(lark · 字符串 ID)"] --> R

  R -->|"未命中前缀/非绑定"| OTHER["原有 AstrBot 插件流程"]
  R -->|"命中并 stop_event()"| SYNC["路由与同步引擎<br/>(SQLite WAL · 游标/队列/收件箱)"]
  WEB["独立 WebUI 三标签页<br/>(Dashboard 管理员 + 同源校验)"] <--> SYNC

  SYNC -->|"原生 DotClient"| PROXY["可选网络代理<br/>(HTTP/HTTPS/SOCKS5/SOCKS5H)"]
  PROXY -->|"HTTPS + WebSocket"| DOT["已有 OpenAI Dot 主房间<br/>(唯一对话上下文)"]
```

### 2. 出入站可靠性与防重复状态

```mermaid
flowchart TD
  IN["合法私聊入站"] -->|"持久化 request_id + sending"| SUB["提交至 Dot"]
  SUB -->|"正常回执"| LINK["关联 room_messages"]
  SUB -->|"超时/崩溃"| LOOKUP["按原 request_id 只读回查"]
  LOOKUP -->|"命中"| LINK
  LOOKUP -->|"未命中"| IN_UNC["保留 uncertain<br/>绝不新建请求重跑 Dot"]

  LIVE["Dot 实时通知 + 增量校准"] -->|"按房间成员表核验发送者"| FILTER["过滤进度/增量<br/>按渠道求 assistant_only / full"]
  FILTER -->|"去重并抑制原渠道回显"| OUTQ["持久化 pending → sending"]
  OUTQ -->|"send_message 返回 True"| SENT["sent_called<br/>(仅记接口返回)"]
  OUTQ -->|"返回 False / 地址无效"| FROZEN["failed_frozen<br/>冻结该渠道待修复"]
  OUTQ -->|"超时/异常/重启残留"| OUT_UNC["uncertain 收件箱<br/>排除批量 · 仅单条确认补发"]
```

### 3. D1 结构化交互一次提交状态机

```mermaid
stateDiagram-v2
  [*] --> open: 已校验上游结构化事件生成短编号
  open --> confirm_wait: MCP 持久授权 (always) 需 60s 二次确认
  confirm_wait --> submitting: 同渠道确认码校验通过
  confirm_wait --> open: 超时或取消 (零写入)
  open --> submitting: 原子状态切换 (并发最多一次)
  submitting --> submitted: 上游明确返回 applied
  submitting --> uncertain: 401 / 超时 / 提交中重启 (绝不重放)
  uncertain --> closed_or_changed: 只读刷新发现远端已闭环 (不误报本次成功)
  open --> closed: 其他端已处理 / 指纹变化 / 失效
  open --> expired: 超过有效期或切换 Dot
```

## 安装与首次连接

1. 使用隔离的 AstrBot v4.30.0+ 实例（离线测试使用 Python 3.12），备份已有数据。源码目录运行 `python scripts/build_zip.py` 可生成 `dist/astrbot_plugin_dot-0.1.0.zip`，在宿主插件管理中上传该 ZIP 安装。
2. 或手动解压到 `data/plugins/`，确保只有一层 `astrbot_plugin_dot/main.py`，`metadata.yaml` 与它同级。若宿主未安装依赖，在插件目录用宿主的 Python 执行 `python -m pip install -r requirements.txt`，然后加载插件。不要同时安装两份。
3. 原生配置只有 `relay_enabled`，默认关闭。用 Dashboard 管理员打开扩展功能中的 **Dot**。管理写入要求同源；API Key 不能代替管理员。请保护 Dashboard，管理员能查看收件箱正文和控制绑定。
4. **连接与账号**：按需先配置代理。阅读风险，点「获取设备码」，本人手动访问页面给出的授权网址并输入用户码，返回点「检查授权」。可「取消授权」，过期后「重新申请设备码」。核对账号，「选择 Dot」并「确认选择」。没有合适房间时先在 ChatGPT 核实，不会自动新建。
5. **渠道与同步**：先在 AstrBot 平台页接好本人账号。「绑定渠道」输入平台实例 ID，点「发起配对」。5 分钟内在该实例的本人私聊发送页面提供的完整 `/dot pair …`，点「刷新配对」，核对实例和脱敏身份，再「确认绑定」。逐一配对，保持转发关闭。身份按实例和发送者识别，不按昵称或会话地址认领。
6. 核对各行「实际生效」，回首签「启用转发」。监听中可按渠道「测试发送」。首次从最新位置开始；需临时停用时点「暂停」，复核后「恢复」。切换 Dot 会暂停、冻结旧队列、退役旧绑定、取消附件等待和旧交互；关闭转发，重新配对，开启后如仍暂停则恢复。

**网络代理**：「配置代理」填如 `socks5h://proxy.example:1080`。支持 `http`、`https`、`socks5`、`socks5h`，显式主机和端口 1–65535，不附路径、查询或片段。认证需同时提供用户名和密码，特殊字符按 URL 百分号编码。状态只显示掩码。变更会重建 Dot HTTP 和 WebSocket 连接，请重新核对授权状态；留空或「清除代理」直连，不继承环境代理。仅使用可信代理，不改变平台适配器设置。

## 渠道与命令

| 平台 | 本人私聊规则 |
|---|---|
| 微信 `weixin_oc` | 默认直通 `direct`，普通消息进入 Dot，管理命令用 `/dot`。 |
| QQ `aiocqhttp` | 默认 `prefix`，`*dot` 或 `*zar` 后接空白或结束。`*dot 继续` 命中；`*dotx`、`*签到`、无前缀引用留给原流程。可在「编辑」改前缀。优先级 10000，若其他插件抢先响应，请调序或隔离后复测。 |
| 飞书 `lark` | 默认直通，仅本人单聊。保留字符串 ID，先私聊建立映射；无法核实地址时检查实例、open_id 和 chat_id，不猜目标。 |

前缀只管上行。全局默认「仅 Dot」(`assistant_only`)，转发最终回复、主动消息和操作请求，过滤进度和生成中增量。「修改策略」影响跟随全局 (`inherit`) 的渠道；「完整同步」(`full`) 还显示今后能确认的本人其他端输入，不回抄历史或回显原渠道。来源不明先隔离。「修改展示」和「修改补发参数」会覆盖已有渠道并用于新增渠道，个别例外再逐行编辑。

以下用直通写法；前缀端把 `/dot` 换成实际前缀，如 `*dot status`。编号用当前私聊卡片的 8 位十六进制短编号，勿跨渠道复用。只处理本人理解且仍有效的请求。

| 操作 | 命令与限制 |
|---|---|
| 本地管理 | `/dot status`、`/dot inbox`、`/dot help`；`/dot attach` 等下一次附件 60 秒，`/dot cancel-attach` 取消。 |
| 二元确认 | `/dot approve 编号` 同意一次，或 `/dot deny 编号` 拒绝。 |
| MCP 工具 | `/dot approve 编号 once`；仅按卡片提供的范围换为 `session` 或 `always`。长期授权还需同渠道在 60 秒内且到期前 `/dot confirm 编号 确认码`；也可拒绝。 |
| 单选表单 | `/dot choose 编号 2` 选第 2 项，提交存储值。 |
| option_picker | 同样从 1 计数，`/dot choose 编号 1` 关联原消息，不提交表单。 |
| 多选 | `/dot choose 编号 1,3` 按序提交一次，遵守数量限制，不重复。 |
| 自由输入 | `/dot answer 编号 文本`，正文可含空格、换行和命令字面量，不递归执行；最多 4096 字符且受字段限制。 |
| 未知或多义 | 无有效操作编号，回 ChatGPT 核实，不用普通文本模拟审批。 |

QQ 可引用同一私聊能核验归属的附件，发 `*dot` 或 `*dot 正文`。出现「未能读取引用附件，请用 *dot attach 重新发送」时用该命令后直接发原件。图片和文件受类型、数量及大小限制（PNG、JPEG、UTF-8 文本、PDF，最多 8 件、合计 10 MiB，取更严限制）；语音仅使用平台提供的转写。

## 收件箱与诊断

默认每渠道仅自动补发最近 24 小时内最新 20 条明确未发送的消息，按时间正序。超限转「超限待补发」，默认保留 7 天，最多批选 50 段补发或删除。缩短保留期可能清除内容。「结果未知」(`uncertain`) 先核对聊天、目标和分段，再逐条「确认补发」，可能重复，不会重跑 Dot。上行提交不明只按原请求 ID 回查；审批不重放，用「只读刷新」核对，远端已处理不证明本次成功。

| 现象 | 处理 |
|---|---|
| 微信明确缺少 `context_token` | 请在微信私聊中发一条消息，再尝试接收 |
| `getupdates` 返回 `-14` 且登录态已清空 | 请在 AstrBot 平台页重新扫码 |
| 离线或原因不明 | 暂时无法投递，查看诊断。核对平台和网络，不推断已送达。 |
| 代理保存失败或无法连接 | 检查格式、认证、证书及 SOCKS 依赖，核对实际生效值；允许直连时清除代理再试。遇访问质询停止自动请求，手动核实账号。 |
| `instance_busy` 或冻结 | 等待旧实例完全退出，排查重复加载，不强删锁。复核平台账号和目标，必要时关闭转发并重新配对。 |

「导出诊断」仅含时间和事件码。不要公开收件箱、附件、设备码、配对码、截图或代理认证信息。

## 安全与维护

非官方项目，协议可能变更、中断，授权范围可能超出所选 Dot。插件不读取浏览器、Codex 或 sub2api 已有凭据，不自动打开浏览器。消息和附件会经过宿主、相关平台与上游；开启完整同步前检查每个接收端。

数据位于 `get_astrbot_plugin_data_path()/astrbot_plugin_dot/`。`private/credentials.json` 和 `private/proxy_url` 是权限受限的**明文**，与原生配置及 `dot.sqlite` 分开。数据库、WAL、SHM、媒体文件和备份也可能含私人内容。限制目录访问，不把这些数据放入插件源码或发布包。

- 升级：关闭转发并停机，受限备份专属数据与配置，替换代码、更新依赖后加载。SQLite 自动迁移至 v4，重载不清库。遇未知版本停止，勿强行降级；回退时还原匹配的代码与冷备份。
- 停用和卸载：关闭转发，按需解绑、清除代理、退出账号。退出清除本地授权，不等于远端撤销；到 ChatGPT 账号安全设置检查并撤销相关授权或会话。停止插件，确认任务和句柄释放后卸载。确认不再需要时仅删除本插件代码和上述专属数据目录（含私有文件、媒体、数据库及锁），通过宿主清理本插件配置，另行处理备份。不要删除共享父目录。平台和上游副本不会随卸载消失。

本项目采用 [Apache-2.0](LICENSE)。再分发请保留 [NOTICE](NOTICE)。
