import asyncio
import json
from collections import Counter
from dataclasses import asdict
from contextlib import nullcontext
from uuid import uuid4
from .interactions import Interactions

if "." in __package__:
    from ..dot.errors import DotError, ProtocolError
    from ..dot.models import SyncCursor
    from ..routing.channels import check_target
    from ..routing.pairing import mask
    from ..routing import media
else:
    from dot.errors import DotError, ProtocolError
    from dot.models import SyncCursor
    from routing.channels import check_target
    from routing.pairing import mask
    from routing import media

DAY = 86400
CHUNK = 1500
RISK = "这条消息可能已发出。请先核对聊天记录，重复发送可能产生两条消息"
STREAM = {"pending", "in_progress", "generating", "streaming", "observing"}
DEFAULTS = {"label_self": True, "catchup_hours": 24, "catchup_count": 20, "retention_days": 7}
LIMITS = {"catchup_hours": 8760, "catchup_count": 1000, "retention_days": 365}


def display(msg, now):
    if not msg.sender.is_dot:
        return None
    if msg.kind in ("approval", "elicitation", "option_picker"):
        if msg.status not in ("open", "pending", "requires_action") or (msg.expires is not None and msg.expires <= now):
            return None
        return "Dot 有待处理的请求，请到 ChatGPT 核实并操作。"
    if msg.kind not in ("message", "text", "final", "proactive", "reminder"):
        return None
    if msg.status not in ("", "final", "completed", "complete", "sent", "done", "success"):
        return None
    return msg.text if msg.text.strip() or msg.attachments else None


class Relay:
    def __init__(self, plugin):
        self.p = plugin
        self.db = plugin.db
        self.sql = self.db.conn.execute
        self.wake = asyncio.Event()
        self.locks = {}
        self.review_event = asyncio.Event()
        self.interactions = Interactions(self)

    def full(self, channel):
        mode = channel["sync_mode"]
        return (self.db.meta("sync_mode") if mode == "inherit" else mode) == "full"

    def defaults(self):
        return DEFAULTS | json.loads(self.db.meta("channel_defaults") or "{}")

    async def configure(self, bid, settings):
        if not isinstance(settings, dict) or not settings:
            raise ValueError()
        settings = settings.copy()
        global_mode = bid is None and "sync_mode" in settings
        if global_mode:
            if set(settings) != {"sync_mode"} or settings["sync_mode"] not in ("assistant_only", "full"):
                raise ValueError()
            targets = [c for c in self.channels() if c["sync_mode"] == "inherit"] if self.db.binding() else []
        else:
            if bid is None:
                if not settings.keys() <= DEFAULTS.keys():
                    raise ValueError()
                targets = self.channels() if self.db.binding() else []
            else:
                targets = [c for c in self.channels() if c["id"] == bid and type(bid) is int]
                if not targets:
                    raise ValueError()
            for key, value in settings.items():
                if key in LIMITS and type(value) is int and 1 <= value <= LIMITS[key]:
                    continue
                if key == "prefixes" and isinstance(value, list) and 1 <= len(value) <= 12 and all(
                        isinstance(v, str) and 1 <= len(v) <= 32 and v.isprintable()
                        and " " not in v and v.lower() != "/dot" for v in value):
                    settings[key] = json.dumps(value)
                elif key == "mode" and value in ("direct", "prefix"):
                    continue
                elif key == "sync_mode" and value in ("inherit", "assistant_only", "full"):
                    continue
                elif key == "label_self" and type(value) is bool:
                    continue
                else:
                    raise ValueError()
        new = settings.get("sync_mode")
        expand = (new == "full" or new == "inherit" and self.db.meta("sync_mode") == "full")
        if new:
            await self.p.pause()
        try:
            if expand and any(not self.full(c) for c in targets):
                binding = self.db.binding()
                cursor, updates = await self.p.latest(binding)
                self.commit(self.p.cursor_key(binding), cursor, updates)
            with self.db.transaction():
                if global_mode:
                    self.db.put("sync_mode", new)
                elif bid is None:
                    self.db.put("channel_defaults", json.dumps(self.defaults() | settings))
                for old in targets:
                    if not global_mode:
                        for key, value in settings.items():
                            self.sql(f"UPDATE channel_bindings SET {key}=? WHERE id=?", (value, old["id"]))
                    c = self.db.rows("SELECT * FROM channel_bindings WHERE id=?", (old["id"],)).fetchone()
                    if not self.full(c):
                        self.sql("UPDATE outbound_queue SET state='deleted',body=NULL,media=NULL WHERE "
                                 "binding_id=? AND is_self=1 AND state IN ('pending','review','manual','uncertain')",
                                 (c["id"],))
                    if "retention_days" in settings:
                        self.sql("UPDATE outbound_queue SET expires=min(expires,created+?) WHERE binding_id=?",
                                 (c["retention_days"]*DAY, c["id"]))
            self.expire()
            self.wake.set()
        finally:
            if new:
                self.p.resume()

    def origin(self, msg, duplicate=False):
        rows = list(self.db.rows("SELECT * FROM request_mappings WHERE account_id=? AND room_id=? "
                                 "AND (request_id=? OR message_id=?)",
                                 (*self.scope(), msg.request_id, msg.message_id)))
        if not msg.sender.user_id or duplicate or len(rows) > 1:
            return "conflict", None
        if msg.sender.is_dot:
            return ("conflict" if rows else "assistant"), None
        account = self.p.store.load().account
        if account.user_id and account.user_id != msg.sender.user_id:
            return "conflict", None
        if rows:
            row = rows[0]
            if (row["state"] not in ("sending","uncertain","linked")
                    or row["message_id"] not in (None, msg.message_id)
                    or msg.request_id and row["request_id"] != msg.request_id):
                return "conflict", None
            self.link(row["request_id"], msg.message_id)
            if row["state"] != "linked" and self.sql("SELECT 1 FROM source_reviews WHERE "
                    "account_id=? AND room_id=? AND state='review'", self.scope()).fetchone():
                self.review_event.set()
            return "local", (row["platform_id"], row["sender_id"])
        if not account.user_id:
            return "conflict", None
        if self.sql("SELECT 1 FROM request_mappings WHERE account_id=? AND room_id=? "
                    "AND state IN ('uncertain','sending')", self.scope()).fetchone():
            return "review", None
        return "external", None

    async def review(self, generation):
        while True:
            await self.review_event.wait()
            self.review_event.clear()
            self.p.check(generation)
            conflicts = self.sql("SELECT DISTINCT request_id FROM source_reviews WHERE account_id=? AND room_id=? "
                                 "AND state='conflict' AND request_id IS NOT NULL AND verification IS NULL",
                                 self.scope()).fetchall()
            for rid, in conflicts:
                try:
                    hit = await self.p.client.lookup_by_request_id(rid)
                except DotError as exc:
                    self.p.record(exc.code)
                    continue
                self.p.check(generation)
                self.sql("UPDATE source_reviews SET verification=CASE WHEN ? IS NULL THEN 'not_found' "
                         "WHEN message_id=? THEN 'id_match' ELSE 'different_id' END WHERE account_id=? "
                         "AND room_id=? AND request_id=? AND state='conflict'",
                         (hit.message_id if hit else None, hit.message_id if hit else None, *self.scope(), rid))
            for rid, in self.sql("SELECT request_id FROM request_mappings WHERE account_id=? AND room_id=? "
                                 "AND state='uncertain'", self.scope()).fetchall():
                await self.reconcile(rid, generation)
            self.resolve_reviews()

    def resolve_reviews(self):
        with self.db.transaction():
            for row in list(self.db.rows("SELECT * FROM source_reviews WHERE account_id=? AND room_id=? "
                                         "AND state='review'", self.scope())):
                ids = (*self.scope(), row["message_id"])
                hits = list(self.db.rows("SELECT * FROM request_mappings WHERE account_id=? AND room_id=? "
                                         "AND message_id=?", ids))
                if len(hits) > 1 or hits and row["request_id"] not in (None, hits[0]["request_id"]):
                    self.sql("UPDATE source_reviews SET state='conflict' WHERE account_id=? AND room_id=? "
                             "AND message_id=?", ids)
                    continue
                if not hits and self.sql("SELECT 1 FROM request_mappings WHERE account_id=? AND room_id=? "
                                         "AND state IN ('sending','uncertain')", self.scope()).fetchone():
                    continue
                for c in self.channels():
                    local = hits and all(c[k] == hits[0][k] for k in ("platform_id", "sender_id"))
                    state = "deleted" if local or not self.full(c) else "pending"
                    self.sql("UPDATE outbound_queue SET state=? WHERE binding_id=? AND message_id=? "
                             "AND state='review'", (state, c["id"], row["message_id"]))
                self.sql("DELETE FROM source_reviews WHERE account_id=? AND room_id=? AND message_id=?", ids)
        self.wake.set()

    def scope(self):
        binding = self.db.binding()
        if not binding:
            raise ValueError()
        return binding[0], binding[2]

    def channels(self):
        return list(self.db.rows("SELECT * FROM channel_bindings WHERE account_id=? AND room_id=? "
                                 "AND state!='retired'", self.scope()))

    def retire(self, channel):
        bid = channel["id"]
        self.sql("UPDATE channel_bindings SET state='retired' WHERE id=?", (bid,))
        count = self.sql("UPDATE outbound_queue SET state='frozen' WHERE binding_id=? "
                         "AND state NOT IN ('sent_called','deleted','expired','frozen')", (bid,)).rowcount
        self.sql("DELETE FROM attachment_waits WHERE binding_id=?", (bid,))
        self.sql("UPDATE interactions SET state='expired' WHERE binding_id=? AND state IN ('open','submitting','uncertain')",
                 (bid,))
        return count

    def switch(self):
        count = sum(self.retire(c) for c in self.channels())
        self.sql("DELETE FROM pairing_challenges")
        self.sql("DELETE FROM attachment_waits")
        self.sql("UPDATE interactions SET state='expired' WHERE account_id=? AND room_id=? "
                 "AND state IN ('open','submitting','uncertain')", self.scope())
        self.db.put("confirm_required", "1")
        self.db.put("frozen_count", str(count))
        return count

    def commit(self, key, previous, updates):
        account, room = self.scope()
        # Keep an unfinished message inside the next read window, even if
        # later messages are already final. The queue key deduplicates them.
        last = previous.message_id
        for item in updates:
            if item.status in STREAM and item.kind not in ("approval", "elicitation", "option_picker"):
                break
            last = item.message_id
        now = int(self.p.clock())
        requests = Counter(m.request_id for m in updates if m.request_id and not m.sender.is_dot)
        # During pairing the binding and its first delta share the caller's transaction.
        with (nullcontext() if self.db.conn.in_transaction else self.db.transaction()):
            if previous.room_id != room or self.db.meta(key) != (previous.message_id or ""):
                raise ProtocolError()
            channels = self.channels()
            for msg in updates:
                self.interactions.observe(msg)
                mid = msg.message_id
                ids = (account, room, mid)
                old = self.sql("SELECT status,sender_id,request_id FROM room_messages WHERE account_id=? AND room_id=? "
                               "AND message_id=?", ids).fetchone()
                if old and (old[1] != msg.sender.user_id or old[2] and msg.request_id and old[2] != msg.request_id):
                    self.sql("INSERT OR REPLACE INTO source_reviews VALUES(?,?,?,?,'conflict',NULL)",
                             (*ids, msg.request_id))
                    self.sql("UPDATE outbound_queue SET state='review' WHERE account_id=? AND room_id=? "
                             "AND message_id=? AND state='pending'", ids)
                    self.review_event.set()
                    continue
                if old and old[0] not in STREAM:
                    continue
                created = min(int(msg.created), now) if msg.created is not None else now
                origin, source = self.origin(msg, requests[msg.request_id] > 1)
                if origin in ("review", "conflict"):
                    self.sql("INSERT OR REPLACE INTO source_reviews VALUES(?,?,?,?,?,NULL)", (*ids, msg.request_id, origin))
                    self.review_event.set()
                text = display(msg, now)
                human = not msg.sender.is_dot
                if human and msg.kind in ("message","text","final") and msg.status in (
                        "", "sent", "completed", "complete", "final", "success", "done"):
                    text = msg.text if msg.text.strip() or msg.attachments else None
                self.sql("INSERT OR REPLACE INTO room_messages(account_id,room_id,message_id,sender_id,"
                         "request_id,status,created,kind,disposition) VALUES(?,?,?,?,?,?,?,?,?)",
                         (*ids, msg.sender.user_id, msg.request_id, msg.status, created, msg.kind, origin))
                if text is None or origin == "conflict" or human and old:
                    continue
                prompt = msg.kind in ("approval", "elicitation", "option_picker")
                media = json.dumps([asdict(a) for a in msg.attachments]) if msg.attachments and not prompt else None
                for c in channels:
                    if human and (not self.full(c) or source == (c["platform_id"], c["sender_id"])):
                        continue
                    expiry = created + c["retention_days"] * DAY
                    if prompt:
                        expiry = min(expiry, int(msg.expires) if msg.expires is not None else created + 300)
                    if expiry <= now:
                        continue
                    body = "[我] " + text if human and c["label_self"] else text
                    if prompt:
                        body=self.interactions.card(msg,c,expiry)
                    for i in range(0, max(1,len(body)), CHUNK):
                        self.sql("INSERT INTO outbound_queue(account_id,room_id,message_id,binding_id,generation,"
                                 "segment,state,body,created,expires,is_self,media) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                                 "ON CONFLICT DO NOTHING",
                                 (*ids, c["id"], c["generation"], i//CHUNK, "review" if origin=="review" else "pending",
                                  body[i:i+CHUNK], created, expiry, human, media if not i else None))
            for c in channels:
                self.sql("UPDATE channel_cursors SET message_id=? WHERE binding_id=?", (last, c["id"]))
            self.db.put(key, last or "")
            self.db.put("last_sync:" + key, str(now))
        self.wake.set()
        return SyncCursor(room, last)

    def link(self, request_id, mid):
        self.sql("UPDATE request_mappings SET state=CASE WHEN message_id IS NULL OR message_id=? "
                 "THEN 'linked' ELSE 'uncertain' END,message_id=coalesce(message_id,?) "
                 "WHERE account_id=? AND room_id=? AND request_id=?", (mid, mid, *self.scope(), request_id))

    async def reconcile(self, rid, generation):
        self.p.check(generation)
        self.sql("UPDATE request_mappings SET state='uncertain' WHERE account_id=? AND room_id=? "
                 "AND request_id=? AND state='sending'", (*self.scope(), rid))
        try:
            hit = await self.p.client.lookup_by_request_id(rid)
        except DotError as exc:
            self.p.record(exc.code)
            return
        self.p.check(generation)
        if hit:
            self.link(rid, hit.message_id)

    async def inbound(self, channel, source, text, generation, obj, waiting):
        self.p.check(generation)
        if not self.sql("SELECT 1 FROM channel_bindings WHERE id=? AND generation=? AND state='active' "
                        "AND account_id=? AND room_id=?", (channel["id"], channel["generation"], *self.scope())).fetchone():
            raise ProtocolError()
        if check_target(self.p.context, channel) == "drift":
            self.reason(channel, "drift")
            return
        rid = uuid4().hex
        source_key = (channel["platform_id"], channel["sender_id"], source)
        if self.sql("SELECT 1 FROM request_mappings WHERE platform_id=? AND sender_id=? AND source_id=?",
                    source_key).fetchone():
            return
        reply_to, items = await media.prepare(self.p, channel, obj, text)
        self.p.check(generation)
        if waiting and not self.sql("DELETE FROM attachment_waits WHERE binding_id=? AND generation=? "
                                    "AND expires=? AND expires>?", (channel["id"], channel["generation"],
                                    waiting[0], self.p.clock())).rowcount:
            return
        if not self.sql("INSERT INTO request_mappings(account_id,room_id,request_id,platform_id,sender_id,"
                        "source_id,state,binding_id) VALUES(?,?,?,?,?,?,'sending',?) "
                        "ON CONFLICT(platform_id,sender_id,source_id) DO NOTHING",
                        (*self.scope(), rid, *source_key, channel["id"])).rowcount:
            return
        try:
            attachments = [await self.p.client.upload(*item) for item in items]
        except DotError as exc:
            self.p.record(exc.code)
            self.sql("UPDATE request_mappings SET state='upload_failed' WHERE account_id=? AND room_id=? "
                     "AND request_id=?", (*self.scope(), rid))
            raise media.Rejected(media.LIMIT) from None
        self.p.check(generation)
        if (check_target(self.p.context, channel) in ("drift","unknown","login") or not self.sql(
                "SELECT 1 FROM channel_bindings WHERE id=? AND state='active'", (channel["id"],)).fetchone()):
            self.reason(channel, "drift")
            return
        try:
            result = await self.p.client.submit(text, rid, attachments, reply_to)
        except DotError as exc:
            self.p.record(exc.code)
            await self.reconcile(rid, generation)
        else:
            self.p.check(generation)
            self.link(rid, result.message_id)
        if self.sql("SELECT 1 FROM source_reviews WHERE account_id=? AND room_id=? AND state='review'",
                    self.scope()).fetchone():
            self.review_event.set()

    async def recover(self, generation):
        await self.interactions.recover(generation)
        with self.db.transaction():
            for row in list(self.db.rows("SELECT * FROM outbound_queue WHERE account_id=? AND room_id=? "
                                         "AND state='sending'", self.scope())):
                self.uncertain(row)
        for rid, in self.sql("SELECT request_id FROM request_mappings WHERE account_id=? AND room_id=? "
                             "AND state IN ('sending','uncertain') ORDER BY rowid", self.scope()).fetchall():
            await self.reconcile(rid, generation)

    def shelve(self, row, state):
        self.sql("UPDATE outbound_queue SET state=? WHERE id=?", (state, row["id"]))
        self.sql("INSERT INTO inbox_items(id,outbound_id,state,expires) VALUES(?,?,?,?) "
                 "ON CONFLICT(outbound_id) DO UPDATE SET state=excluded.state",
                 (row["id"], row["id"], state, row["expires"]))

    def uncertain(self, row):
        self.shelve(row, "uncertain")
        for tail in list(self.db.rows("SELECT * FROM outbound_queue WHERE binding_id=? AND generation=? "
                                      "AND message_id=? AND state='pending' AND segment>?",
                                      (row["binding_id"], row["generation"], row["message_id"], row["segment"]))):
            self.shelve(tail, "manual")

    def expire(self):
        now = int(self.p.clock())
        with self.db.transaction():
            self.sql("DELETE FROM inbox_items WHERE expires<=?", (now,))
            self.sql("UPDATE outbound_queue SET body=NULL,media=NULL,state=CASE WHEN state='sent_called' THEN state "
                     "ELSE 'expired' END WHERE expires<=? AND body IS NOT NULL", (now,))
            self.sql("UPDATE room_messages SET body=NULL WHERE created<=? AND body IS NOT NULL", (now-7*DAY,))
            self.sql("DELETE FROM attachments WHERE expires<=? OR EXISTS (SELECT 1 FROM room_messages r "
                     "WHERE r.account_id=attachments.account_id AND r.room_id=attachments.room_id "
                     "AND r.message_id=attachments.message_id AND r.created<=?)", (now, now-7*DAY))
            self.sql("DELETE FROM pairing_challenges WHERE expires<=?", (now,))
            self.sql("DELETE FROM attachment_waits WHERE expires<=?", (now,))
            self.sql("UPDATE interactions SET state='expired' WHERE expires<=? AND state='open'",(now,))
            for code,(_,until) in list(self.interactions.confirmations.items()):
                if until<=now:
                    self.interactions.confirmations.pop(code,None)
            self.sql("DELETE FROM source_reviews WHERE EXISTS (SELECT 1 FROM room_messages m "
                     "WHERE m.account_id=source_reviews.account_id AND m.room_id=source_reviews.room_id "
                     "AND m.message_id=source_reviews.message_id AND m.created<=?) AND NOT EXISTS "
                     "(SELECT 1 FROM outbound_queue q WHERE q.account_id=source_reviews.account_id AND "
                     "q.room_id=source_reviews.room_id AND q.message_id=source_reviews.message_id AND q.state='review')",
                     (now-7*DAY,))

    def inbox(self):
        if not self.db.binding():
            return []
        return [dict(row, sender=mask(row["sender"])) for row in self.db.rows(
            "SELECT i.id,q.state,q.body,q.segment,q.created,q.expires,c.platform_id,c.sender_id AS sender,"
            "coalesce(json_array_length(q.media),0) AS attachment_count FROM inbox_items i "
            "JOIN outbound_queue q ON q.id=i.outbound_id JOIN channel_bindings c ON c.id=q.binding_id "
            "AND c.generation=q.generation AND c.room_id=q.room_id AND c.account_id=q.account_id "
            "WHERE q.account_id=? AND q.room_id=? AND c.state!='retired' AND q.state IN ('manual','uncertain') "
            "AND q.expires>? ORDER BY q.id", (*self.scope(), self.p.clock()))]

    def reason(self, channel, reason):
        state = "frozen" if reason in ("drift", "failed") else "active"
        self.sql("UPDATE channel_bindings SET state=?,reason=? WHERE id=? AND generation=? AND state='active'",
                 (state, reason, channel["id"], channel["generation"]))

    async def test_channel(self, bid):
        if type(bid) is not int or not self.p.ready:
            raise ValueError()
        generation = self.p.generation
        async with self.locks.setdefault(bid, asyncio.Lock()):
            self.p.check(generation)
            channel = next((c for c in self.channels() if c["id"] == bid and c["state"] == "active"), None)
            if not channel or self.p.store.load().state != "ready":
                raise ValueError()
            reason = check_target(self.p.context, channel)
            if reason:
                self.reason(channel, reason)
                return "unavailable"
            try:
                async with asyncio.timeout(30):
                    result = await self.p.context.send_message(channel["target"], self.p.chain("Dot · 渠道测试"))
            except Exception:
                result = None
            self.p.check(generation)
            self.reason(channel, None if result is True else "failed" if result is False else "unknown")
            return "sent_called" if result is True else "failed_frozen" if result is False else "uncertain"

    async def manual(self, item_id, delete=False, *, manual_only=False):
        if type(item_id) is not int:
            raise ValueError()
        row = self.db.rows("SELECT q.* FROM inbox_items i JOIN outbound_queue q ON i.outbound_id=q.id "
                           "JOIN channel_bindings c ON c.id=q.binding_id AND c.generation=q.generation "
                           "AND c.account_id=q.account_id AND c.room_id=q.room_id AND c.state!='retired' "
                           "WHERE i.id=? AND q.account_id=? AND q.room_id=? AND q.expires>? "
                           "AND q.state IN ('manual','uncertain')", (item_id, *self.scope(), self.p.clock())).fetchone()
        if not row or (manual_only and row["state"] != "manual"):
            raise ValueError()
        if delete:
            with self.db.transaction():
                self.sql("UPDATE outbound_queue SET state='deleted',body=NULL,media=NULL WHERE id=?", (row["id"],))
                self.sql("DELETE FROM inbox_items WHERE id=?", (item_id,))
            return "deleted"
        generation = self.p.generation
        async with self.locks.setdefault(row["binding_id"], asyncio.Lock()):
            return await self.deliver(row, generation)

    async def deliver(self, row, generation):
        self.p.check(generation)
        current = self.p.store.load()
        if current.state != "ready":
            return "unavailable"
        channel = self.db.rows("SELECT * FROM channel_bindings WHERE id=? AND generation=? AND account_id=? "
                               "AND room_id=? AND state='active'",
                               (row["binding_id"], row["generation"], *self.scope())).fetchone()
        if not channel or (row["account_id"], row["room_id"]) != self.scope() or row["body"] is None:
            raise ValueError()
        if row["is_self"] and not self.full(channel):
            return "unavailable"
        try:
            reason = check_target(self.p.context, channel)
        except Exception:
            reason = "unknown"
        if reason:
            self.reason(channel, reason)
            if reason == "drift":
                self.sql("UPDATE outbound_queue SET state='failed_frozen' WHERE id=?", (row["id"],))
            return "failed_frozen" if reason == "drift" else "unavailable"
        attachments = []
        if row["media"]:
            try:
                attachments = await media.outgoing(self.p, channel, row["media"])
            except Exception:
                self.p.check(generation)
                self.reason(channel, "media")
                with self.db.transaction():
                    for part in list(self.db.rows("SELECT * FROM outbound_queue WHERE binding_id=? AND "
                            "message_id=? AND state='pending'", (channel["id"], row["message_id"]))):
                        self.shelve(part, "manual")
                return "manual"
            self.p.check(generation)
            reason = check_target(self.p.context, channel)
            if reason:
                self.reason(channel, reason)
                return "unavailable"
        if not self.sql("UPDATE outbound_queue SET state='sending' WHERE id=? AND state=? AND expires>?",
                        (row["id"], row["state"], self.p.clock())).rowcount:
            return "unavailable"
        try:
            with self.p.outgoing_chain(row["body"], attachments) as chain:
                async with asyncio.timeout(30):
                    result = await self.p.context.send_message(channel["target"], chain)
        except Exception:
            result = None
        self.p.check(generation)
        with self.db.transaction():
            if result is True:
                self.sql("UPDATE outbound_queue SET state='sent_called',body=NULL,media=NULL WHERE id=?", (row["id"],))
                self.sql("DELETE FROM inbox_items WHERE outbound_id=?", (row["id"],))
                self.reason(channel, None)
                return "sent_called"
            if result is False:
                self.reason(channel, "failed")
                if not row["segment"]:
                    self.sql("UPDATE outbound_queue SET state='failed_frozen' WHERE id=?", (row["id"],))
                    return "failed_frozen"
            else:
                self.reason(channel, "unknown")
            self.uncertain(row)
            return "uncertain"

    async def drain(self, channel, generation):
        bid = channel["id"]
        async with self.locks.setdefault(bid, asyncio.Lock()):
            self.p.check(generation)
            rows = list(self.db.rows("SELECT * FROM outbound_queue WHERE binding_id=? AND generation=? "
                                     "AND state='pending' ORDER BY created,id", (bid, channel["generation"])))
            now = self.p.clock()
            cutoff = now - channel["catchup_hours"]*3600
            latest = list(dict.fromkeys(r["message_id"] for r in rows if r["created"] >= cutoff
                                        and r["expires"] > now))[-channel["catchup_count"]:]
            with self.db.transaction():
                for row in rows:
                    if row["message_id"] not in latest:
                        self.shelve(row, "manual")
            for row in rows:
                if row["message_id"] in latest:
                    if await self.deliver(row, generation) != "sent_called":
                        break
            else:
                # A commit may have woken the dispatcher while this channel was busy.
                if rows and self.sql("SELECT 1 FROM outbound_queue WHERE binding_id=? AND state='pending' AND id>?",
                                     (bid, max(r["id"] for r in rows))).fetchone():
                    self.wake.set()

    async def run(self, generation):
        running = {}
        if self.sql("SELECT 1 FROM source_reviews WHERE account_id=? AND room_id=? AND verification IS NULL",
                    self.scope()).fetchone():
            self.review_event.set()
        async with asyncio.TaskGroup() as workers:
            workers.create_task(self.review(generation))
            while True:
                self.wake.clear()
                self.p.check(generation)
                for channel in self.channels():
                    bid = channel["id"]
                    if channel["state"] == "active" and (bid not in running or running[bid].done()):
                        running[bid] = workers.create_task(self.drain(channel, generation))
                try:
                    await asyncio.wait_for(self.wake.wait(), 10)
                except TimeoutError:
                    pass
