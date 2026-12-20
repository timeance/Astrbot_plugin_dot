# Dot 协议能力矩阵 · C0–C5

**范围**：原生客户端、多渠道私聊、附件、代理、管理入口与消息恢复。所有成功样本来自本地合成输入，不代表已获授权、已有 Dot 可用或消息已送达。未安装 AstrBot，未运行浏览器、真实账号或设备。非官方房间协议可能变更或停用，授权范围可能大于单房间。元数据仓库地址仅为声明，未发布。

## 证据索引

- W：[wechat2dot 固定提交](https://github.com/AndreLYL/wechat2dot/tree/e850872bb861e8e4242b2b99117597e8c2bbe052)，MIT。直接核对 `wechat2dot/dot/{auth,client,live}.py`、LICENSE、NOTICE.txt。独立实现网络、权限、持久化、状态机与同步；声明见 [THIRD_PARTY.md](THIRD_PARTY.md)。
- A：[AstrBot v4.30.0](https://github.com/AstrBotDevs/AstrBot/tree/v4.30.0) 的 `astrbot/api/web.py`、`core/star/context.py`、`core/config/default.py`、`dashboard/api/plugins.py`；另核对 [固定快照](https://github.com/AstrBotDevs/AstrBot/tree/65c00a75a3c047bea3f080fc140c0a655efc3254) 的 `dashboard/api/{plugins,auth}.py` 和 `core/config/astrbot_config.py`。参考[插件页](https://docs.astrbot.app/dev/star/guides/plugin-views/plugin-page.html)及 [Web API](https://docs.astrbot.app/dev/star/guides/plugin-views/web-api.html)。下限为工程目标，不是实机兼容声明。
- B：参考 [Beeper 固定提交](https://github.com/beeper/chatgpt-dots/blob/d8ae68f10f7d308bf11ef45f010650cc317ce94a/pkg/chatgpt/client.go) 的主 Dot 发现报文及表单行为，不引入 AGPL 源码。
- S：`SPEC.md`、`CODEX_WORKFLOW.md`、`TEST_PLAN.md`、`UI_NOTION.md` 的本地约束；H：通用结构假设或保守限制。所有测试使用合成身份、报文和临时数据。

| 能力与生产入口 | 依据和实现范围 | 离线证据 | 用户实测或后续缺口 |
|---|---|---|---|
| `main.DotPlugin`、`storage.db` | A/S。宿主注册、WAL、事务、版本 1→2→3→4；账号与房间文件锁，随机代次；旧实例退出后接管 | `test_import_metadata_and_native_lifecycle`、`test_v1_migration_preserves_data`、`test_reload_fences_and_close_order` | 加载插件并重载三次，核对单监听与句柄释放。旧版没有微信账号证据的渠道必须重新配对 |
| `web.auth`、`web.api`、`views/dot` | A/S。v1 与 `/api/plug/` 共用宿主认证代理，匹配 Dashboard 管理员及插件路径；写入要求 POST、JSON、Origin 与 Host 和 Dashboard SSL 配置一致；不信转发头 | `test_t01_*`、`test_webui_login_select_enable_disable` | 在宿主打开页面，验证 Bridge、冲突提示、窄屏和键盘；TLS 卸载代理与宿主协议不一致会拒绝写 |
| `dot.transport` | W/S。固定 HTTPS 域名和路径，无环境代理、Cookie、重定向或备用模型；系统 DNS、默认 TLS 证书校验，未移植自定义 resolver | `test_native_transport_host_cookie_redirect_boundary` | 用户环境 DNS、证书及访问限制待测；遇质询停止，核查后由管理员重新授权 |
| `dot.auth` | W `device_start/device_complete`。用户触发 usercode、手动轮询 token、授权码交换；仅首次响应显示短码。H：最长 900 秒，接受更短 `expires_in` | `test_device_*`、`test_cancel_in_flight` | 手动授权、取消、过期；确认可访问已有 Dot，普通 OAuth 成功不证明房间权限 |
| `dot.credentials` | W/S。仅解析 TLS 交换取得的 access token 声明用于身份比对，不作宿主鉴权或独立验签。H：`chatgpt_account_id` 为工作区作用域，存在 `workspace_id`/`chatgpt_user_id` 时另固定；刷新必须返回新 refresh token | `test_t15_*`、`test_challenge_survives_restart_until_manual_login` | 真实声明、轮换及错误码待核；不完整或结果未知保留旧凭据并暂停，禁止自动重放 |
| `DotClient.discover_rooms/select` | W `/tbo` 单项校验；无可用项时按 B 核对 `/tbo/primary`、`/tbo/by-thread/{thread}` 和 `/messaging/rooms/{room}`。只接受一名 Dot 和一名人类，不据此证明人类就是本人。账号或工作区不符则中止 | `test_members_not_role_and_identity`、`test_empty_list_primary_requires_confirmation_and_revalidation` | 主 Dot 须手动确认。真实接口可用性待测，未证实列表翻页参数，报告 `has_more` 时不自动绑定 |
| `submit/lookup_by_request_id` | W `/messaging/rooms/{room}/messages`，同一 request_id 与 idempotency_token；H：回执须为消息对象或 message 包装且 ID 匹配。回查只读历史，不猜专用端点 | `test_submit_and_readonly_lookup`、`test_t09a_*` | 未命中保留 uncertain，不重跑；回查遇首个命中页即停，尚未穷举跨页冲突 |
| `incremental`、`DotLive` | W `before` 分页、`/celsius/ws/user`、`ws.chatgpt.com`、`calpico-chatgpt-messaging`。订阅确认与目标房间通知触发 REST 校准。H：每页 32，最多 100 页，缺游标中止 | `test_incremental_pagination_and_gap`、`test_live_reconnect_reconciles_and_filters` | 真实 WS 握手、更新顺序、同 ID 内容变化和超长离线窗口待验证 |
| `DotAttachment.validate` | W 文件引用；H：默认 10 MiB，PNG/JPEG、UTF-8 纯文本、PDF，调用方可进一步收紧。仅 ID 时读元数据并限制字节流 | `test_attachment_limits_before_submission`、T10 | 平台真实限额、文件域名和元数据待测 |
| `interaction/submit_interaction` | W `elicitation` 详情及 `/response` 绑定指纹，单次调用 | `test_structured_boundary_no_retry`、下表 D1 | 多选与自由输入专有映射未知，不猜端点 |

## C1 微信直通

额外核对 A 的 `core/platform/{message_session,message_type,astr_message_event}.py`、`core/star/filter/event_message_type.py`、[微信适配器](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.0/astrbot/core/platform/sources/weixin_oc/weixin_oc_adapter.py) 和 W 的 `sync/{room,cards,incoming}.py`。以下均为离线覆盖，线上待用户验证。

| 路径 | 实现与限制 | 离线复现（tests/test_relay.py） |
|---|---|---|
| `routing/pairing.py`、`routing/channels.py`、`main.on_private` | A/S：私聊优先级 10000。5 分钟限实例挑战，人工核对脱敏人和实例；绑定同时固定适配器账号。仅接受 `实例:FriendMessage:发送者`，不明格式冻结。没有稳定原始消息 ID 不提交。直通保留 `/dot` 命令 | T01、T02、T07，覆盖两类入口、群聊、错实例、冒领、重复配对和新增渠道边界 |
| `sync/relay.py` | W/S：来源三元组唯一；消息、分段发件和游标同事务提交。流式记录保留在下次读取窗口内。W 的 `content.elicitation` 按下方 D1 表解析，H 的 `kind`、`status`、`expires_at`、状态卡和主动消息分类待对照。普通聊天不生成审批 | T05、T07、T09a、T15，包含丢失提交响应、同文不同 ID、三次重启及触发器回滚 |
| `Relay.deliver/drain` | A/S：每段最多 1500 字符，调用前提交 sending。True 仅为 sent_called；False 冻结，异常和残留 sending 待核实。H：按渠道每批取 24 小时内最新 20 条，7 天到期；默认未给有效期的操作提醒最多 5 分钟。只清理本地引用，不操作宿主文件 | T08、T09b，含平台调用后本地确认丢失、分段、过期、人工补发与换号 |
| `check_target` | A：仅核对适配器当前账号、该私聊上下文是否存在、`_last_inbound_error` 的 getupdates 错误格式。匹配 errcode=-14 且账号和上下文清空才提示扫码。适配器可能迅速清空错误，证据缺失一律待诊断。未读取登录配置或持久化微信令牌 | T08 三分支及恢复，真实会话窗口和登录失效待测 |
| `web/api.py` | S：切换 Dot 时停旧任务、退役旧绑定、冻结旧队列、取消附件等待并使旧交互失效。管理页重新配对并确认后自动开启并恢复；不跨房间补发 | T14；管理页复验见 U10 |

## C2 多渠道与代理

复核 A 固定版本 `core/platform/sources/` 下的 `aiocqhttp/aiocqhttp_platform_adapter.py`、`lark/{lark_adapter,lark_event}.py`、微信适配器及 `core/message/components.py`。W 复核 `dot/client.py` 中 `attachments_of`、`send`、`upload_file` 和 `download_file`。仅使用协议和宿主行为作为依据。下表为 `tests/test_channels.py`、`tests/test_proxy.py` 的本地证据。

| 路径 | 依据、实测边界与限制 | 离线复现 |
|---|---|---|
| `routing/channels.py`、`main.on_private` | A/S。微信、飞书默认直通；QQ 默认 `*dot`、`!dot`，只去掉完整前缀和一个空白字符。OneBot 仅接受唯一可核验的反向 WebSocket 账号，依赖 `_wsr_api_clients`，多账号或字段不兼容时停止。前缀不控制出站 | T02–04、`test_wechat_then_onebot_live_pairing_and_bidirectional_dedup`：模拟配对、去重、双端分发；`stop_event` 无法撤销先响应的插件。需核对会话可用插件和宿主实际排序 |
| QQ 官方 `qq_official`、`qq_official_webhook` | 对照 AstrBot 4.30.0、4.30.5 的 QQ 官方适配器。绑定固定 `appid`，C2C 入站核对 `author.user_openid` 和 `id`，回传使用宿主私聊会话。 | `test_official_qq_c2c` 模拟两种接入的文本配对和收发，拒绝身份、消息编号不符和账号漂移。未实测腾讯平台权限、主动推送或附件。 |
| `sync/relay.py`、SQLite v3 | S/H。扩至 full 前用旧策略对账，不回填。仅按成员、账号声明和作用域内请求/消息 ID 判源。缺失声明不推断外部本人。待核实项按原目标快照隔离，回查解除重叠后仅放行仍有权限的渠道；身份或映射冲突仅在 `inbox.reviews` 展示 ID 与复核结果，不自动转发。各渠道单独排队、限额、过期 | T05、T06、T08、T09a/b、T11、T14：双端并发、同文不同 ID、丢失回执、未知成员、卡住单端、不回显、审批提醒和状态过滤 |
| `routing/media.py`、`DotClient.upload/download` | W/A/H。QQ `get_msg` 验证私聊、发送者、消息 ID 和附件类型数量。缺件停止；`attach` 60 秒一次。已有同绑定来源映射走 `reply_to.message_id`，宿主只返回布尔值时无法推断机器人下行平台消息 ID。只采用平台转写，不调用语音服务 | T10。原生 multipart `/messaging/rooms/{room}/files`；按 ID 取元数据，只从限定 HTTPS 主机下载，不带账号头、Cookie，不跟随重定向。合计最多 8 件、10 MiB；可通过适配器 `max_attachment_size`、`allowed_mime_types` 收紧（H，非保证存在的宿主字段）。检查文件签名或 UTF-8，不是恶意文件扫描。私有文件发送后删除，异常遗留 10 分钟后清理。QQ 非白名单资源、外部路径和未识别格式拒绝 |
| 飞书 `lark` | A。仅 `p2p`，`open_id`、`chat_id`、`message_id` 全程字符串。始终投给原 `open_id` 私聊，由宿主按实例与 appid 查 `private_chat` 映射；插件不猜测 chat_id、不二次发送 | T10：模拟首次无映射且 open_id 失败，记 uncertain；已有映射时模拟适配器回退成功，记 sent_called。未执行真实飞书 SDK 或宿主回退逻辑 |
| `dot/proxy.py`、`transport.py`、`live.py` | 用户新增。HTTPX `proxy=` 与 websockets `proxy=` 显式设置，空值直连。更改先构造新传输，再停旧代次、原子保存、换客户端并恢复。代理原值仅持久化到权限受限的 `private/proxy_url` 明文文件，状态只返回掩码。过滤插件任务的 httpcore SOCKS 认证调试跟踪 | `test_proxy_*`：HTTP、HTTPS、SOCKS5、SOCKS5H 参数、重启、写失败、运行中换代与脱敏。无真实握手、DNS、代理认证或连通性结论 |

管理写入均沿用同源 Dashboard 管理员 POST JSON。`channels/update` 接受 `{"id":1,"settings":{"mode":"prefix","prefixes":["*dot","!dot"],"sync_mode":"inherit","label_self":true,"catchup_hours":24,"catchup_count":20,"retention_days":7}}`，设置项可部分更新；渠道出站可选 `inherit`、`assistant_only`、`full`。`sync` 接受 `{"sync_mode":"assistant_only"}` 或 `full`。`proxy` 接受 `{"proxy_url":""}` 或带显式主机和端口的代理。代理设置与清除见 U02、U09。

## C3 结构化交互 · D1-B

证据：W 固定提交的 `sync/{room,cards,incoming}.py`、`dot/client.py`；B 固定提交的 `pkg/chatgpt/{client,elicitation,interactions}.go` 仅核对字段和行为，未移植 AGPL 实现。H 是本插件限制与合成契约。以下测试均经 `main.on_private`、`sync/interactions.py`、`dot/forms.py` 与原生 `DotClient`，在传输层记录请求。**全部线上状态待用户验证**。

| 类型及依据 | 实现与离线正反例（`tests/test_interactions.py`） | 最小用户复测与缺口 |
|---|---|---|
| 二元 W | 空对象或 `openai/confirmation` v1 单一必填布尔。`approve` 发送 `accept` 与 `{}` 或 `{字段:true}`，`deny` 发送 `decline` 与 `null`。`exact_form_wire`、`preflight_rejects_changes`、`identity_replacement` 验证绑定、拒绝、过期、不可回应和身份变化 | 在无副作用请求分别同意一次、拒绝，核对 ChatGPT 结果与实际 `status` |
| MCP W | 只收 `codex_approval_kind=mcp_tool_call`、无待填属性、不要求额外输入。单次不写 persist；仅允许上游 `persist` 明列的 `session`、`always`，后者在同渠道 60 秒内以新随机码 `confirm`，再次重读。`long_scope`、`confirmation_timeout`、`invalid_input` 覆盖越权、过期、重复和指纹变化 | 用可撤销测试工具核对实际 `_meta`、范围和撤销入口；不为测试授长期权限 |
| 单选表单 B/H | 对象唯一字段，字符串 `enum`+可选 `enumNames`，或 `oneOf`/`anyOf` 的 `const`+`title`；`choose 编号 2` 提交原值。`exact_form_wire`、`single_oneof`、`invalid_input` 验证文案不同、越界、多索引和变更 | 核对三选一第二项对应存储值；非字符串、复杂嵌套不猜测 |
| option_picker B/H | 原消息 `message_metadata.option_picker.options`，未选为缺失、null 或 -1；读取原房间消息和已选回复。`choose` 1 基转 0 基，POST 原房间 `/messages` 携带 `reply_to.message_id`、请求幂等 ID、选项文本与 `message_metadata.option_picker.selection`。不走表单。`picker_*` 覆盖首末项、已选、变更、错误关联及错误回执 | 在两个无害请求分别选首、末项，核对原消息、索引和回执关联；超出分页范围无法复核时拒绝 |
| 多选 H | 单一 `array` 字段，`items` 为上述字符串选择规则，校验 `minItems/maxItems`、唯一性和范围；`choose 编号 1,3` 按输入顺序提交一次值数组。`exact_form_wire` 含逆序，`invalid_input`、`ambiguous_cards` 拒绝重复、数量不符、越界和未知集合 | 仅当真实上游提供同构 schema 时试选第 1、3 项，核对一次响应与两个原值。专有集合编码无证据 |
| 自由输入 H | 单一 `string` 字段，必填、`minLength/maxLength`，本地最多 4096 字符。`answer 编号 文本` 仅去掉一个分隔符。`qq_answer_raw`、`exact_form_wire`、`preflight_rejects_changes` 验证中文、空白、换行、命令不递归、不记原值、超长和字段变更 | 使用无敏感信息的多行文本，核对宿主是否保留空白、实际字段与回执。专有自由输入载荷未知 |
| 未知/多义 S/H | 只显示通用 ChatGPT 提示，无编号、无决定提交。`no_forged_or_ambiguous_cards` 覆盖混合类型、未知元数据、附件、本人消息和普通文本。单卡最多 12 个选项，不能无损显示时拒绝 | 检查未知请求仅在 ChatGPT 操作；不分享原始载荷或指纹 |

表单从经成员表确认的 Dot 消息 `content.elicitation` 解析；缺指纹时先 GET 原消息 `/elicitation`。提交前重新读取，要求 `can_respond=true`、相同请求、线程、轮次、完整参数摘要及指纹。仅 POST 原消息 `/elicitation/response`，`result` 包含 action、content 和 `_meta`。仅明确 `applied` 且无关联冲突才确认；picker 要求响应中相同请求、原消息及索引。已处理不等于本次成功。

SQLite v4 在发件事务内按绑定分配 8 位十六进制编号，固定主人、账号、房间、实例、目标及代次；同一原消息所有编号原子进入 `submitting`，取消其他待发卡片。未给截止时间默认自创建起 5 分钟。直通命令前缀 `/dot`，前缀渠道使用已配置前缀。`approve 编号 [once|session|always]`、`deny 编号`、`choose 编号 序号`、`answer 编号 原值`、`confirm 编号 确认码`。确认码仅在内存，暂停、重载失效。已经发到平台的卡片无法物理撤回，旧编号失效。

管理接口 `GET interactions` 仅列当前有效绑定的编号、类型、实例、截止时间与状态；`POST interactions/refresh {"code":"..."}` 仅向上游读取。`POST channels/remove {"id":1,"confirm":true}` 退役绑定。`two_channels_race`、`unknown_no_replay`、`explicit_401`、`crash_during_submission`、`refresh_expiry_and_unbind`、`switch_and_fingerprint_hydration` 覆盖竞态和恢复。提交中断保留 `uncertain`，只读回查独立记录 `remote_state`，即使远端已关闭也不推断操作者；明确失效或质询期间停止访问。无需真实审批即可复现：`.venv\Scripts\python.exe -m pytest -v tests/test_interactions.py`。

## C4–C5 管理与分发

| 参考与范围 | 离线证据 | [用户验收](../USER_TEST.md) |
|---|---|---|
| A/S：宿主独立插件页、管理员鉴权、三个标签、代理编辑与脱敏、策略覆盖、测试发送、仅 manual 批量处理 | `tests/test_management.py`、`tests/view.test.mjs`：API、模拟 DOM 和桥接；不证明真实渲染、宿主登录或剪贴板 | U01 权限；U02 授权；U09 视觉与代理。分别核对 HTTP 与 WebSocket，代理参数接线不等于实测通畅 |
| A/S/W/H：私聊、补发与媒体 | `tests/test_relay.py`、`tests/test_channels.py`、`tests/test_proxy.py`；宿主和外部传输使用替身 | U03 微信、U04 QQ、U05 来源与飞书、U06 附件、U08 恢复、U10 切换与清理 |
| W/B/H：D1 七类按上表分别取证，B 不代表上游保证，H 不是专有协议证据 | `tests/test_interactions.py` 只证实合成契约与失败保护 | U07a 二元、U07b MCP、U07c 单选、U07d picker、U07e 多选、U07f 输入、U07g 未知；未触发不算通过 |
| S：单根目录、文件白名单、固定 ZIP 元数据、许可保留 | 源码内 `python scripts/build_zip.py`、`tests/test_packaging.py`：重复构建、独立解压导入、v1 迁移、停启和临时目录移除；复用当前解释器依赖和离线宿主垫片 | U01 真实安装、U08 宿主热重载、U10 实际卸载。未测试在线依赖下载或商店分发 |

## 复现和清理

在仓库根目录使用 Windows 普通用户及支持 ACL 的本地卷，安装 `requirements.txt` 和测试用 `pytest`、`pytest-asyncio`、`PyYAML`。执行 `.venv\Scripts\python.exe -m pytest -v`。单独复测可加 `-k "t01 or t15"`。测试拦截 DNS 与真实连接，受限沙箱可能无法访问 Python 创建的私有目录。执行 `node --test tests/view.test.mjs` 检查样式约束和真实页面模块在模拟 DOM 与宿主桥接下的行为。真实宿主与视觉验收见 [USER_TEST.md](../USER_TEST.md)，尚未实测。

管理页：管理员获取设备码，手动前往授权，返回检查授权，读取列表并确认 Dot。选择已登录的实例，发起配对；仅在本人私聊发送完整指令，刷新配对并核对脱敏身份。`pair/confirm` 显式提交 `enable_relay: true` 时，绑定成功后解除暂停并开启转发；`relay_error` 表示绑定已提交但开关保存未确认。旧请求仍需关闭转发且只绑定。先检查微信 `/dot status`、QQ `*dot status`，再发送唯一文本并核对两端回复。暂停后在 Dot 产生新回复，恢复并核对仅补发一次。诊断仅导出时间和预定义事件码。收件箱含私聊正文，切勿公开。退出仅清除本地授权，不代表上游授权已撤销。

卸载时先关闭转发，停止插件并确认任务退出；到账号安全设置检查并撤销授权。热重载不会清理数据。插件数据位于 `get_astrbot_plugin_data_path()/astrbot_plugin_dot/`，凭据为 `private/` 内受权限限制的明文文件，不在消息库或配置中。需要保留时只在停机后受限备份；确认永久删除时仅清除此插件专属目录（含 SQLite、WAL、SHM、锁及私有文件），并通过宿主删除本插件配置。不要删除共享插件数据根目录。遇不支持的数据库版本停止加载，不自动降级或重建。
