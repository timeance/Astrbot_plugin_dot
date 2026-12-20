import hashlib
import json
import secrets
from contextlib import suppress

from .channels import HINTS, QQ_ADAPTERS, adapter, bot_id, owned, valid


def mask(value):
    return "***" + value[-3:] if value and len(value) > 4 else "***"


def digest(code):
    return hashlib.sha256(code.encode()).hexdigest()


class Pairing:
    def __init__(self, plugin):
        self.p = plugin
        self.db = plugin.db

    def platforms(self):
        try:
            instances = list(self.p.context.platform_manager.get_insts())
        except (AttributeError, TypeError, RuntimeError):
            # Manual pairing still works when the host cannot enumerate adapters.
            return []
        options = []
        for inst in instances:
            # One adapter may still be starting while others are ready.
            with suppress(AttributeError, TypeError, RuntimeError):
                meta = inst.meta()
                if adapter(self.p.context, meta.id) is inst and valid(bot_id(inst)):
                    options.append({"platform_id": meta.id, "adapter": meta.name})
        return options

    def start(self, platform):
        binding = self.db.binding()
        inst = adapter(self.p.context, platform)
        if not binding or not inst or not valid(bot_id(inst)):
            raise ValueError()
        code = secrets.token_hex(8)
        expires = int(self.p.clock()) + 300
        with self.db.transaction() as db:
            db.execute("DELETE FROM pairing_challenges")
            cid = secrets.randbits(52)
            db.execute("INSERT INTO pairing_challenges(id,platform_id,digest,expires,state,"
                       "account_id,room_id,bot_account,adapter) VALUES(?,?,?,?,'open',?,?,?,?)",
                       (cid, platform, digest(code), expires, binding[0], binding[2], bot_id(inst), inst.meta().name))
        return {"id": cid, "command": "/dot pair " + code, "expires": expires}

    def receive(self, platform, sender, target, account, code):
        if not owned(platform, sender, target):
            return False
        return bool(self.db.conn.execute(
            "UPDATE pairing_challenges SET state='review',sender_id=?,target=?,review=?,digest=NULL "
            "WHERE platform_id=? AND bot_account=? AND digest=? AND expires>? AND state='open'",
            (sender, target, secrets.token_hex(16), platform, account, digest(code), self.p.clock())).rowcount)

    def current(self):
        return self.db.rows("SELECT * FROM pairing_challenges WHERE expires>? AND state IN ('open','review')",
                            (self.p.clock(),)).fetchone()

    def describe(self):
        row = self.current()
        challenge = None
        if row:
            challenge = {"id": row["id"], "platform_id": row["platform_id"], "state": row["state"],
                         "sender": mask(row["sender_id"]), "review": row["review"], "expires": row["expires"]}
        channels = [{"id": r["id"], "platform_id": r["platform_id"], "sender": mask(r["sender_id"]),
                     "state": r["state"], "hint": HINTS.get(r["reason"]), "mode": r["mode"],
                     "adapter": r["adapter"], "prefixes": json.loads(r["prefixes"]),
                     "label_self": bool(r["label_self"]), "sync_mode": r["sync_mode"],
                     "catchup_hours": r["catchup_hours"], "catchup_count": r["catchup_count"],
                     "retention_days": r["retention_days"]}
                    for r in (self.p.sync.channels() if self.db.binding() else [])]
        return {"channels": channels, "challenge": challenge, "platforms": self.platforms()}

    async def confirm(self, cid, review, *, enable_relay=False):
        row = self.current()
        if (not row or row["state"] != "review" or type(cid) is not int or cid != row["id"]
                or not isinstance(review, str) or not review.isascii()
                or not secrets.compare_digest(row["review"], review)):
            raise ValueError()
        p = self.p
        if p.waiter or (p.enabled and not enable_relay):
            raise ValueError()
        binding = self.db.binding()
        if not binding or (row["account_id"], row["room_id"]) != (binding[0], binding[2]):
            raise ValueError()
        if self.db.conn.execute("SELECT 1 FROM channel_bindings WHERE platform_id=? AND sender_id!=? "
                                "AND state!='retired'", (row["platform_id"], row["sender_id"])).fetchone():
            raise ValueError()
        # Stop only the listener, not the persisted switch. A failed bind must
        # leave existing channels running unless they were already paused.
        try:
            if p.enabled:
                await p.pause()
            return await self._bind(row, binding, enable_relay)
        finally:
            if p.enabled:
                p.resume()

    async def _bind(self, row, binding, enable_relay):
        p = self.p
        cursor, updates = await p.latest(binding)
        boundary = cursor.message_id
        with self.db.transaction() as db:
            inst = adapter(p.context, row["platform_id"])
            if (not inst or bot_id(inst) != row["bot_account"] or inst.meta().name != row["adapter"] or self.current() != row
                    or binding != self.db.binding() or p.generation or p.waiter or not p.accepting):
                raise ValueError()
            platform, sender = row["platform_id"], row["sender_id"]
            old = self.db.rows("SELECT * FROM channel_bindings WHERE platform_id=? AND state!='retired'",
                               (platform,)).fetchone()
            if old:
                if old["sender_id"] != sender:
                    raise ValueError()
                p.sync.retire(old)
            generation = db.execute("SELECT coalesce(max(generation),0)+1 FROM channel_bindings").fetchone()[0]
            channel = db.execute(
                "INSERT INTO channel_bindings(account_id,room_id,platform_id,sender_id,target,generation,"
                "state,bot_account,adapter,mode) VALUES(?,?,?,?,?,?,'active',?,?,?)",
                (binding[0], binding[2], platform, sender, row["target"], generation, bot_id(inst),
                 row["adapter"], "prefix" if row["adapter"] in QQ_ADAPTERS else "direct")).lastrowid
            db.execute("UPDATE channel_bindings SET label_self=:label_self,catchup_hours=:catchup_hours,"
                       "catchup_count=:catchup_count,retention_days=:retention_days WHERE id=:id",
                       dict(p.sync.defaults(), id=channel))
            db.execute("INSERT INTO channel_cursors VALUES(?,?)", (channel, boundary))
            db.execute("DELETE FROM pairing_challenges")
            if not db.execute("SELECT 1 FROM channel_bindings WHERE state!='retired' AND id!=?", (channel,)).fetchone():
                self.db.put(p.cursor_key(binding), boundary or "")
            self.db.put("confirm_required", "0")
            if enable_relay:
                self.db.put("paused", "0")
            p.sync.commit(p.cursor_key(binding), cursor, updates)
        return {"binding_id": channel, "sender": mask(sender)}
