import base64
import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from urllib.request import url2pathname

if "." in __package__:
    from ..dot.models import DotAttachment
else:
    from dot.models import DotAttachment

MISSING = "未能读取引用附件，请用 *dot attach 重新发送"
LIMIT = "附件超限、类型不支持或无法安全读取，请检查后重新发送。"
MAX = 10 * 1024 * 1024
EXT = {"image/png": ".png", "image/jpeg": ".jpg", "text/plain": ".txt", "application/pdf": ".pdf"}


class Rejected(Exception):
    pass


def kind(part):
    return type(part).__name__.lower()


def files(parts):
    return [p for p in parts if kind(p) in ("image", "file")]


def segments(obj):
    raw = getattr(obj, "raw_message", None)
    data = raw.get("message") if isinstance(raw, Mapping) else None
    return [s for s in data if isinstance(s, dict)] if isinstance(data, list) else []


def text_of(obj, qq):
    text = getattr(obj, "message_str", "")
    if not isinstance(text, str):
        return None
    raw = getattr(obj, "raw_message", None)
    if not qq and isinstance(raw, Mapping) and raw.get("item_list"):
        pieces = []
        for item in raw["item_list"]:
            if item.get("type") in (1, 3):
                field = "text_item" if item["type"] == 1 else "voice_item"
                value = item.get(field, {}).get("text")
                if isinstance(value, str):
                    pieces.append(value)
        text = "\n".join(pieces)
    if qq and segments(obj):
        text = "".join(s["data"]["text"] for s in segments(obj) if s.get("type") == "text")
    if not text.strip():
        transcript = getattr(obj, "transcription", None)
        for part in getattr(obj, "message", ()) or ():
            if kind(part) == "record":
                transcript = transcript or getattr(part, "text", None)
        if isinstance(transcript, str):
            return transcript
    return text


def limits(inst):
    cap = getattr(inst, "max_attachment_size", MAX)
    return min(MAX, cap) if type(cap) is int and cap > 0 else 0, getattr(inst, "allowed_mime_types", None)


def detect(data, name):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if str(name).lower().endswith(".txt") and b"\0" not in data:
        data.decode("utf8")
        return "text/plain"
    raise Rejected(LIMIT)


async def read_part(p, inst, part, limit):
    # Never invoke File.file: some host versions download its URL implicitly.
    image = kind(part) == "image"
    value = getattr(part, "path", None) or getattr(part, "file" if image else "file_", None)
    url = getattr(part, "url", None)
    if isinstance(value, str) and value.startswith("base64://"):
        if len(value) - 9 > ((limit + 2) // 3) * 4:
            raise Rejected(LIMIT)
        data = base64.b64decode(value[9:], validate=True)
    elif inst.meta().name == "aiocqhttp" and (url or str(value).startswith("https://")):
        data = await p.network.fetch(url or value, limit, qq=True)
    elif isinstance(value, str) and value:
        from astrbot.api.util import get_astrbot_data_path

        root = (Path(get_astrbot_data_path()) / "temp").resolve()
        path = Path(url2pathname(value[7:]) if value.startswith("file:///") else value)
        if (
            not path.is_absolute()
            or str(path).startswith(("\\\\", "//"))
            or ":" in str(path)[2:]
            or not path.resolve().is_relative_to(root)
            or not path.is_file()
        ):
            raise Rejected(LIMIT)
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    else:
        raise Rejected(MISSING)
    mime = detect(data, getattr(part, "name", ""))
    if image and not mime.startswith("image/"):
        raise Rejected(LIMIT)
    DotAttachment("local", mime, len(data)).validate(limit, limits(inst)[1])
    return "attachment" + EXT[mime], mime, data


async def reference(p, inst, c, part):
    mid = str(part.id)
    if c["adapter"] == "aiocqhttp":
        if not getattr(part, "chain", None) or not mid.lstrip("-").isdigit():
            raise Rejected(MISSING)
        async with asyncio.timeout(10):
            msg = await inst.bot.call_action(action="get_msg", message_id=int(mid), self_id=c["bot_account"])
        if (
            msg.get("message_type") != "private"
            or msg.get("group_id")
            or str(msg.get("message_id")) != mid
            or str(msg.get("self_id", c["bot_account"])) != c["bot_account"]
            or str(msg["sender"]["user_id"]) != c["sender_id"]
            or str(getattr(part, "sender_id", c["sender_id"])) != c["sender_id"]
            or str(msg.get("target_id", c["bot_account"])) != c["bot_account"]
        ):
            raise Rejected(MISSING)
    linked = p.db.conn.execute(
        "SELECT message_id FROM request_mappings WHERE account_id=? AND room_id=? "
        "AND platform_id=? AND sender_id=? AND source_id=? AND binding_id=? AND state='linked'",
        (*p.sync.scope(), c["platform_id"], c["sender_id"], mid, c["id"]),
    ).fetchone()
    if linked:
        return linked[0], []
    if c["adapter"] != "aiocqhttp":
        raise Rejected(MISSING)
    parts = files(part.chain)
    types = [s["type"] for s in msg["message"] if s["type"] in ("image", "file")]
    if not parts or types != [kind(f) for f in parts]:
        raise Rejected(MISSING)
    return None, parts


async def prepare(p, c, obj, text):
    inst = p.context.get_platform_inst(c["platform_id"])
    parts = getattr(obj, "message", ()) or ()
    attachments = files(parts)
    replies = [part for part in parts if kind(part) == "reply"]
    raw = segments(obj)
    markers = [s for s in raw if s.get("type") == "reply"]
    media = [s for s in raw if s.get("type") in ("image", "file")]
    reply_to = None
    try:
        if c["adapter"] == "weixin_oc":
            items = obj.raw_message.get("item_list", [])
            if items and sum(i.get("type") in (2, 4) for i in items) != len(attachments):
                raise Rejected(LIMIT)
        if getattr(obj, "is_reply", False) and not replies:
            raise Rejected(MISSING)
        if (
            len(replies) > 1
            or markers
            and (len(markers) != 1 or not replies or str(markers[0]["data"]["id"]) != str(replies[0].id))
            or media
            and len(media) != len(attachments)
        ):
            raise Rejected(MISSING)
        if replies:
            reply_to, extra = await reference(p, inst, c, replies[0])
            attachments.extend(extra)
        if not attachments and not text.strip():
            raise Rejected(MISSING)
    except Rejected:
        raise
    except Exception:
        raise Rejected(MISSING) from None
    result = []
    try:
        left, _ = limits(inst)
        if len(attachments) > 8:
            raise Rejected(LIMIT)
        for part in attachments:
            item = await read_part(p, inst, part, left)
            left -= len(item[2])
            result.append(item)
    except Rejected:
        raise
    except Exception:
        raise Rejected(MISSING if replies else LIMIT) from None
    return reply_to, result


async def outgoing(p, c, encoded):
    inst = p.context.get_platform_inst(c["platform_id"])
    left, allowed = limits(inst)
    result = []
    rows = json.loads(encoded)
    if len(rows) > 8:
        raise Rejected(LIMIT)
    for row in rows:
        mime, data = await p.client.download(DotAttachment(**row), left, allowed)
        left -= len(data)
        if detect(data, EXT[mime]) != mime:
            raise Rejected(LIMIT)
        result.append((EXT[mime], data))
    return result
