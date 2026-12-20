import json
import re
from collections.abc import Mapping

OFFICIAL_QQ = ("qq_official", "qq_official_webhook")
QQ_ADAPTERS = ("aiocqhttp", *OFFICIAL_QQ)
SUPPORTED = ("weixin_oc", *QQ_ADAPTERS, "lark")

HINTS = {
    "context": "请在微信私聊中发一条消息，再尝试接收",
    "login": "请在 AstrBot 平台页重新扫码",
    "unknown": "暂时无法投递，查看诊断",
    "drift": "账号或私聊目标变化，请重新配对",
    "media": "附件缺失、超限或类型不支持，请到 Dot 查看",
    "failed": "平台未匹配，请核对实例并重新配对",
}


def valid(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value.strip() == value and value.isprintable()


def adapter(context, platform):
    if not valid(platform) or ":" in platform:
        return None
    inst = context.get_platform_inst(platform)
    if inst and inst.meta().id == platform and inst.meta().name in SUPPORTED:
        return inst


def bot_id(inst):
    if inst.meta().name == "aiocqhttp":
        clients = getattr(inst.bot, "_wsr_api_clients", None)
        if isinstance(clients, dict) and len(clients) == 1:
            value = str(next(iter(clients)))
            if value.isdecimal():
                return value
        return None
    if inst.meta().name in OFFICIAL_QQ:
        appid = getattr(inst, "appid", None)
        return str(appid) if type(appid) is int and appid > 0 else appid
    return getattr(inst, "appid" if inst.meta().name == "lark" else "account_id", None)


def match(channel, text):
    if channel["mode"] == "direct":
        return text
    for prefix in json.loads(channel["prefixes"]):
        if text == prefix:
            return ""
        if text.startswith(prefix) and text[len(prefix)].isspace():
            return text[len(prefix) + 1 :]
    return None


def owned(platform, sender, target):
    return valid(sender) and target == f"{platform}:FriendMessage:{sender}"


def check_target(context, row):
    if not owned(row["platform_id"], row["sender_id"], row["target"]):
        return "drift"
    inst = adapter(context, row["platform_id"])
    if not inst:
        return "unknown"
    if inst.meta().name != row["adapter"]:
        return "drift"
    account = bot_id(inst)
    if not account:
        error = getattr(inst, "_last_inbound_error", "")
        if (
            isinstance(error, str)
            and re.match(r"^ret=-?\d+, errcode=-14, errmsg=", error)
            and getattr(inst, "_context_tokens", None) == {}
        ):
            return "login"
        return "unknown"
    if account != row["bot_account"]:
        return "drift"
    if row["adapter"] != "weixin_oc":
        return None
    contexts = getattr(inst, "_context_tokens", None)
    if isinstance(contexts, dict) and not contexts.get(row["sender_id"]):
        return "context"
    if not isinstance(contexts, dict):
        return "unknown"
    return None


def identity(event, context):
    if not event.is_private_chat() or event.get_group_id():
        return None
    platform, sender = event.get_platform_id(), event.get_sender_id()
    if not valid(platform) or not valid(sender) or sender == event.get_self_id():
        return None
    obj = event.message_obj
    raw = getattr(obj, "raw_message", None)
    if (
        getattr(obj, "is_system", False)
        or getattr(obj, "is_bot", False)
        or getattr(getattr(obj, "sender", None), "is_bot", False)
    ):
        return None
    inst = adapter(context, platform)
    if not inst:
        return None
    if inst.meta().name == "aiocqhttp":
        if (
            not isinstance(raw, Mapping)
            or raw.get("post_type") != "message"
            or raw.get("message_type") != "private"
            or raw.get("group_id")
            or str(raw.get("user_id")) != sender
            or str(raw.get("self_id")) != bot_id(inst)
            or sender == bot_id(inst)
        ):
            return None
    elif inst.meta().name in OFFICIAL_QQ:
        # AstrBot also marks guild DMs private. Only C2C messages use user_openid.
        author = getattr(raw, "author", None)
        mid = getattr(raw, "id", None)
        if (
            getattr(author, "user_openid", None) != sender
            or getattr(author, "bot", False)
            or getattr(raw, "group_openid", None)
            or getattr(raw, "guild_id", None)
            or getattr(raw, "channel_id", None)
            or not valid(mid)
            or mid != getattr(obj, "message_id", None)
        ):
            return None
    elif inst.meta().name == "lark":
        if (
            getattr(raw, "chat_type", None) != "p2p"
            or not valid(getattr(raw, "chat_id", None))
            or sender == getattr(inst, "bot_open_id", None)
        ):
            return None
    elif isinstance(raw, Mapping) and (
        raw.get("message_type", 1) != 1 or raw.get("from_user_id", sender) != sender
    ):
        return None
    return platform, sender


def source_id(obj):
    raw = getattr(obj, "raw_message", None)
    mid = getattr(obj, "message_id", None)
    if isinstance(raw, Mapping):
        # The adapter may generate a random UUID when the upstream ID is absent.
        original = raw.get("message_id") or raw.get("msg_id")
        if not original or str(original) != mid:
            return None
    elif getattr(raw, "message_id", mid) != mid:
        return None
    return mid if valid(mid) else None
