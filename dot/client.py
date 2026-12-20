from datetime import datetime
from dataclasses import replace
import math
from . import forms

from .errors import (AccountDriftError, OutcomeUnknownError, ProtocolError,
                     ReauthRequiredError, WorkspaceSuspendedError)
from .models import (DotAttachment, DotInteraction, DotMessage, DotRoom,
                     RoomMember, SubmitResult, ident)
from .transport import BASE


def objects(value):
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ProtocolError()
    return value


def timestamp(row):
    stamp = row.get("created_at")
    if type(stamp) in (int, float) and math.isfinite(stamp):
        return stamp / 1000 if stamp > 1e11 else stamp
    if isinstance(stamp, str):
        try:
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if parsed.tzinfo:
                return parsed.timestamp()
        except ValueError:
            pass
    raise ProtocolError()


def parse_room(account, row):
    preview = row.get("messaging_room_preview")
    if not isinstance(preview, dict):
        raise ProtocolError()
    raw_members = objects(preview.get("members"))
    seen = {}
    for m in raw_members:
        uid = m.get("account_user_id")
        if not isinstance(uid, str) or not uid.strip() or not uid.isprintable() or len(uid) > 256:
            raise ProtocolError()
        is_dot = bool(m.get("aeon_id"))
        if uid in seen and seen[uid] != is_dot:
            raise ProtocolError()
        seen[uid] = is_dot
    members = tuple(RoomMember(uid, is_dot) for uid, is_dot in seen.items())
    if len(members) != 2 or sum(m.is_dot for m in members) != 1:
        raise ProtocolError()
    name = row.get("display_name") or preview.get("name") or "Dot"
    if not isinstance(name, str):
        raise ProtocolError()
    return DotRoom(account, ident(row.get("id")), ident(row.get("messaging_room_id")),
                   name, members)


def parse_message(room, row):
    if not isinstance(row, dict) or row.get("room_id", room.room_id) != room.room_id:
        raise ProtocolError()
    sender = next((m for m in room.members if m.user_id == row.get("account_user_id")), None)
    content = row.get("content")
    if sender is None or not isinstance(content, dict) or not isinstance(content.get("text", ""), str):
        raise ProtocolError()
    files = []
    kind = row.get("kind") or content.get("type") or "message"
    for item in objects(content.get("attachments", [])):
        if item.get("type", "file") != "file":
            if item["type"] in ("thread", "task", "status", "progress"):
                kind = "status"
            if item["type"] == "elicitation":
                kind = "elicitation"
            continue
        meta = item.get("file", {})
        if not isinstance(meta, dict):
            raise ProtocolError()
        mime = meta.get("mime_type", item.get("mime_type"))
        size = meta.get("size", item.get("size"))
        if (mime is not None and not isinstance(mime, str)) or (size is not None and type(size) is not int):
            raise ProtocolError()
        files.append(DotAttachment(ident(item.get("file_id") or meta.get("id")), mime, size))
    rid = row.get("request_id")
    status = row.get("status") or ""
    if kind in ("approval","elicitation","option_picker") and not status:
        status="open"
    expiry = row.get("expires_at")
    prompt = content.get("elicitation")
    metadata = row.get("message_metadata") or {}
    picker = metadata.get("option_picker") if isinstance(metadata,dict) else None
    form = fingerprint = selection = None
    mid = ident(row.get("id"))
    if sender.is_dot and "elicitation" in content:
        kind = "elicitation"
        prompt = prompt if isinstance(prompt,dict) else {}
        status = prompt.get("status") or "open"
        expiry = prompt.get("expires_at", expiry)
        if prompt.get("can_respond",True) is not True or row.get("can_respond",True) is not True:
            status = "closed"
        elif (isinstance(metadata,dict) and "option_picker" not in metadata and not content.get("attachments")
              and "option_picker" not in content and row.get("kind") not in ("option_picker","progress","status")):
            form = forms.parse(kind,mid,prompt)
            fingerprint = row.get("request_fingerprint",prompt.get("request_fingerprint"))
            if (fingerprint is not None and (not isinstance(fingerprint,str) or not fingerprint.strip())
                    or prompt.get("request_fingerprint",fingerprint)!=fingerprint):
                form = fingerprint = None
    elif sender.is_dot and picker is not None:
        kind,status="option_picker", "open"
        if (not content.get("attachments") and row.get("can_respond",True) is True
                and row.get("kind") not in ("elicitation","approval","progress","status")):
            form=forms.parse(kind,mid,picker)
        if isinstance(picker,dict) and type(picker.get("selected")) is int and picker["selected"]>=0:
            status="closed"
    elif sender.is_dot and ("option_picker" in content or "interaction" in content
                              or isinstance(metadata,dict) and "option_picker" in metadata):
        kind,status="approval","open"
    elif not sender.is_dot and isinstance(picker,dict) and isinstance(row.get("reply_to"),dict):
        index=picker.get("selection")
        if type(index) is int and index>=0 and isinstance(row["reply_to"].get("message_id"),str):
            selection=(row["reply_to"]["message_id"],index)
            kind="picker_response"
    if kind in ("option_picker","elicitation") and row.get("status") in (
            "closed","expired","cancelled","processed","resolved","answered","failed","declined","accepted"):
        status="closed"
    if row.get("deleted_at"):
        kind, status = "deleted", "deleted"
    if not isinstance(status, str) or not isinstance(kind, str):
        raise ProtocolError()
    if expiry is not None:
        expiry = timestamp({"created_at": expiry})
    return DotMessage(mid, sender, content.get("text", ""),
                      ident(rid) if rid is not None else None, status.lower(), tuple(files),
                      timestamp(row) if "created_at" in row else None, kind, expiry,form,fingerprint,selection)


class DotClient:
    def __init__(self, store, guard=None):
        self.store, self.guard = store, guard
        self.room = None

    async def call(self, method, path, account, *, before_send=None, **kwargs):
        if self.guard:
            self.guard()
        token = await self.store.access(account)
        if self.guard:
            self.guard()
        headers = {"Accept": "application/json",
                   "User-Agent": "Codex Desktop",
                   "Authorization": "Bearer " + token.access_token,
                   "ChatGPT-Account-Id": account.account_id,
                   "OAI-Product-Sku": "CODEX", "originator": "Codex Desktop"}
        try:
            if before_send:
                before_send()
            body = await self.store.protocol.call(method, BASE + path, headers=headers, **kwargs)
        except (ReauthRequiredError, WorkspaceSuspendedError) as exc:
            await self.store.pause_version(token, exc)
            raise
        if self.guard:
            self.guard()
        if (body.get("account_id", account.account_id) != account.account_id
                or body.get("workspace_id", account.workspace_id) != account.workspace_id):
            await self.store.pause_version(token, AccountDriftError())
            raise AccountDriftError()
        return body

    async def primary_room(self, account):
        data = await self.call("GET", "/tbo/primary", account)
        if "selection" not in data:
            raise ProtocolError()
        selected = data["selection"]
        if selected is None:
            return None
        if not isinstance(selected, dict):
            raise ProtocolError()
        self.check_scope(account, selected)
        if selected.get("available") is False:
            return None
        if selected.get("available") is not True:
            raise ProtocolError()
        thread = ident(selected.get("thread_id"))
        dot = ident(selected.get("aeon_id"))
        room = ident(selected.get("messaging_room_id"))
        profile = await self.call("GET", f"/tbo/by-thread/{thread}", account)
        if (profile.get("status") != "active" or profile.get("id") != dot
                or profile.get("messaging_room_id") != room
                or profile.get("active_root_thread_id") not in (None, "", thread)):
            raise ProtocolError()
        detail = await self.call("GET", f"/messaging/rooms/{room}", account)
        if (detail.get("type") != "DM" or detail.get("app_source") != "chatgpt:messaging"
                or detail.get("id") != room or detail.get("aeon_id") != dot):
            raise ProtocolError()
        members = objects(detail.get("members"))
        if any(m.get("aeon_id") and m["aeon_id"] != dot for m in members):
            raise ProtocolError()
        return parse_room(account, {**profile, "messaging_room_preview": detail})

    @staticmethod
    def check_scope(account, row):
        if (row.get("account_id", account.account_id) != account.account_id
                or row.get("workspace_id", account.workspace_id) != account.workspace_id):
            raise AccountDriftError()

    async def discover_rooms(self):
        if self.guard:
            self.guard()
        account = (await self.store.access()).account
        data = await self.call("GET", "/tbo", account)
        rows = data.get("items")
        if not isinstance(rows, list):
            raise ProtocolError()
        info = {"total": len(rows), "missing_room": 0, "invalid": 0,
                "primary": False, "has_more": bool(data.get("has_more"))}
        rooms = {}
        for row in rows:
            if not isinstance(row, dict):
                info["invalid"] += 1
                continue
            self.check_scope(account, row)
            if not row.get("messaging_room_id"):
                info["missing_room"] += 1
                continue
            try:
                room = parse_room(account, row)
            except ProtocolError:
                info["invalid"] += 1
                continue
            if room.room_id in rooms and rooms[room.room_id] != room:
                raise ProtocolError()
            rooms[room.room_id] = room
        # A primary selection is not proof that this is the account's only Dot.
        if not rooms:
            room = await self.primary_room(account)
            if room:
                rooms[room.room_id] = room
                info["primary"] = True
        return list(rooms.values()), info

    async def list_rooms(self):
        rooms, _ = await self.discover_rooms()
        return rooms

    async def select(self, room_id):
        ident(room_id)
        matches = [r for r in await self.list_rooms() if r.room_id == room_id]
        if len(matches) != 1:
            raise ProtocolError()
        self.room = matches[0]
        return self.room

    def bound(self):
        if not self.room:
            raise ProtocolError()
        return self.room

    async def messages(self, method, suffix="", **kwargs):
        room = self.bound()
        path = f"/messaging/rooms/{room.room_id}/messages" + suffix
        return await self.call(method, path, room.account, **kwargs)

    async def upload(self, name, mime, data):
        room = self.bound()
        DotAttachment("upload", mime, len(data)).validate()
        body = await self.call("POST", f"/messaging/rooms/{room.room_id}/files", room.account,
                               files={"file": (name, data, mime)})
        return DotAttachment(ident(body.get("id")), mime, len(data))

    async def download(self, attachment, limit, allowed):
        room = self.bound()
        fid = ident(attachment.file_id)
        if attachment.size is not None and not 0 < attachment.size <= limit:
            raise ProtocolError()
        meta = await self.call("GET", f"/messaging/rooms/{room.room_id}/files/{fid}", room.account)
        mime = meta.get("mime_type") or attachment.mime
        size = meta.get("size", attachment.size)
        if (meta.get("id", fid) != fid or meta.get("status") == "error"
                or attachment.mime not in (None, mime) or attachment.size not in (None, size)):
            raise ProtocolError()
        cap = limit if size is None else size
        DotAttachment(fid, mime, cap).validate(limit, allowed)
        data = await self.store.protocol.transport.fetch(meta.get("download_url"), cap)
        if size is not None and len(data) != size:
            raise ProtocolError()
        DotAttachment(fid, mime, len(data)).validate(limit, allowed)
        return mime, data

    async def submit(self, text, request_id, attachments=(), reply_to=None):
        if not isinstance(text, str) or (not text.strip() and not attachments):
            raise ProtocolError()
        files = [{"type": "file", "file_id": a.validate().file_id} for a in attachments]
        payload = {"request_id": ident(request_id), "idempotency_token": request_id,
                   "content": {"text": text, "attachments": files}}
        if reply_to:
            payload["reply_to"] = {"message_id": ident(reply_to)}
        body = await self.messages("POST", json=payload)
        try:
            msg = parse_message(self.bound(), body.get("message", body))
            if msg.request_id != request_id or msg.sender.is_dot:
                raise ProtocolError()
        except ProtocolError:
            raise OutcomeUnknownError() from None
        return SubmitResult(request_id, msg.message_id)

    async def pages(self):
        params = {"limit": "32"}
        seen = set()
        for _ in range(100):
            body = await self.messages("GET", params=params.copy())
            rows = objects(body.get("items"))
            if not rows:
                return
            if len(rows) > 1:
                rows = sorted(rows, key=timestamp)
            page = []
            room = self.bound()
            for row in rows:
                if (row.get("room_id", room.room_id) == room.room_id
                        and not any(m.user_id == row.get("account_user_id") for m in room.members)):
                    # Preserve only the cursor and identifiers, never an unverified body.
                    rid = row.get("request_id")
                    page.append(DotMessage(ident(row.get("id")), RoomMember("", False), "",
                                           ident(rid) if rid else None, kind="unverified"))
                else:
                    page.append(parse_message(room, row))
            ids = {msg.message_id for msg in page}
            if len(ids) != len(page) or seen.intersection(ids):
                raise ProtocolError()
            seen.update(ids)
            yield page
            if len(page) < 32 and not body.get("has_more"):
                return
            params["before"] = page[0].message_id
        raise ProtocolError()

    async def incremental(self, cursor):
        if cursor.room_id != self.bound().room_id:
            raise ProtocolError()
        result = []
        async for page in self.pages():
            for msg in reversed(page):
                if msg.message_id == cursor.message_id:
                    return result[::-1]
                if msg.form and msg.kind=="elicitation" and not msg.fingerprint and msg.status in forms.OPEN:
                    detail=await self.interaction(msg.message_id)
                    fresh,fp=self.verify_detail(detail)
                    if fresh != msg.form or not fp:
                        msg=replace(msg,form=None,status="closed" if detail.payload.get("can_respond") is False else "open")
                    else:
                        msg=replace(msg,fingerprint=fp)
                result.append(msg)
        if cursor.message_id is not None:
            raise ProtocolError()
        return result[::-1]

    async def lookup_by_request_id(self, request_id):
        ident(request_id)
        async for page in self.pages():
            hits = [m for m in page if m.request_id == request_id and not m.sender.is_dot
                    and m.sender.user_id and self.bound().account.user_id in (None, m.sender.user_id)]
            if len(hits) > 1:
                raise ProtocolError()
            if hits:
                return hits[0]
        return None

    async def interaction(self, message_id):
        path = "/" + ident(message_id) + "/elicitation"
        return DotInteraction(self.bound().room_id, message_id, await self.messages("GET", path))

    def verify_detail(self, interaction):
        d=interaction.payload
        if (d.get("can_respond") is not True or d.get("room_id",interaction.room_id)!=interaction.room_id
                or d.get("message_id",interaction.message_id)!=interaction.message_id
                or d.get("runtime_status") in ("closed","expired","completed","cancelled","failed")):
            return None,None
        fp=d.get("request_fingerprint")
        current=d.get("elicitation")
        if (not isinstance(fp,str) or not fp.strip() or not isinstance(current,dict)
                or current.get("request_fingerprint",fp)!=fp or d.get("status","open") not in forms.OPEN):
            return None,None
        return forms.parse("elicitation",interaction.message_id,current),fp

    async def picker(self, mid):
        async for page in self.pages():
            if any(m.selection and m.selection[0]==mid for m in page):
                return None
            for msg in page:
                if msg.message_id==mid:
                    return msg if msg.sender.is_dot and msg.kind=="option_picker" and msg.status in forms.OPEN else None
        raise ProtocolError()

    async def submit_picker(self, msg, index, rid, before_send):
        if not msg.form or msg.form.kind!="picker" or type(index) is not int or not 0<=index<len(msg.form.values):
            raise ProtocolError()
        payload={"request_id":ident(rid),"idempotency_token":rid,
                 "reply_to":{"message_id":ident(msg.message_id)},
                 "content":{"text":msg.form.values[index]},
                 "message_metadata":{"option_picker":{"selection":index}}}
        body=await self.messages("POST",json=payload,before_send=before_send)
        reply=parse_message(self.bound(),body.get("message",body))
        return (reply.selection==(msg.message_id,index) and reply.request_id==rid
                and not reply.sender.is_dot and self.bound().account.user_id in (None,reply.sender.user_id))

    async def submit_interaction(self, interaction, result, before_send=None):
        if interaction.room_id != self.bound().room_id or not isinstance(result, dict):
            raise ProtocolError()
        fingerprint = interaction.payload.get("request_fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            raise ProtocolError()
        return await self.messages("POST", "/" + ident(interaction.message_id) + "/elicitation/response",
                                   json={"request_fingerprint": fingerprint, "result": result},before_send=before_send)
