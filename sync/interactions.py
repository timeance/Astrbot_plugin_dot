import asyncio
import json
import re
import secrets
from uuid import uuid4

if "." in __package__:
    from ..dot import forms
    from ..dot.client import timestamp
    from ..dot.errors import DotError, ProtocolError
    from ..routing.channels import check_target
else:
    from dot import forms
    from dot.client import timestamp
    from dot.errors import DotError, ProtocolError
    from routing.channels import check_target

INVALID = "编号无效、请求已变更或已处理，请到 ChatGPT 核对。"
UNKNOWN = "决定结果待核实，请到 ChatGPT 查看。不会自动重发。"
GROUP = "account_id=? AND room_id=? AND message_id=?"


class Interactions:
    def __init__(self, relay):
        self.relay, self.p, self.db = relay, relay.p, relay.db
        self.sql = self.db.conn.execute
        self.confirmations = {}
        self.lock = asyncio.Lock()

    @staticmethod
    def actor(channel):
        fields = ("id", "generation", "platform_id", "sender_id", "bot_account", "target", "adapter")
        return forms.digest([channel[k] for k in fields])

    def card(self, msg, c, expiry):
        form = msg.form
        if not form or form.kind != "picker" and not msg.fingerprint or c["state"] != "active":
            return forms.FALLBACK
        scope = self.relay.scope()
        if self.sql(
            "SELECT 1 FROM interactions WHERE account_id=? AND room_id=? AND request_key=? "
            "AND (message_id!=? OR state!='open')",
            (*scope, form.request, msg.message_id),
        ).fetchone():
            return forms.FALLBACK
        code = secrets.token_hex(4)
        while self.sql("SELECT 1 FROM interactions WHERE code=?", (code,)).fetchone():
            code = secrets.token_hex(4)
        prefix = "/dot" if c["mode"] == "direct" else json.loads(c["prefixes"])[0]
        text = form.card(code, prefix, expiry)
        if len(text) > 1500:
            return forms.FALLBACK
        self.sql(
            "INSERT INTO interactions(account_id,room_id,message_id,binding_id,generation,fingerprint,"
            "state,expires,code,request_key,signature,kind,actor_key) VALUES(?,?,?,?,?,?,'open',?,?,?,?,?,?)",
            (
                *scope,
                msg.message_id,
                c["id"],
                c["generation"],
                msg.fingerprint,
                expiry,
                code,
                form.request,
                form.signature,
                form.kind,
                self.actor(c),
            ),
        )
        return text

    def transition(self, mid, state, expected, decision=None):
        ids = (*self.relay.scope(), mid)
        changed = self.sql(
            f"UPDATE interactions SET state=?,decision_id=coalesce(?,decision_id) WHERE {GROUP} AND state=?",
            (state, decision, *ids, expected),
        ).rowcount
        if changed:
            self.sql(
                f"UPDATE outbound_queue SET state='expired',body=NULL,media=NULL WHERE {GROUP} "
                "AND state IN ('pending','manual','uncertain')",
                ids,
            )
        return changed

    def observe(self, msg):
        if msg.selection:
            self.transition(msg.selection[0], "closed", "open")
        row = self.sql(
            f"SELECT signature,fingerprint FROM interactions WHERE {GROUP} AND state='open'",
            (*self.relay.scope(), msg.message_id),
        ).fetchone()
        if row and (
            not msg.form
            or msg.status not in forms.OPEN
            or row != (msg.form.signature, msg.fingerprint)
            or msg.expires is not None
            and msg.expires <= self.p.clock()
        ):
            self.transition(msg.message_id, "closed", "open")

    def pending(self):
        if not self.db.binding():
            return []
        return [
            dict(r)
            for r in self.db.rows(
                "SELECT i.code,i.kind,i.state,i.expires,i.remote_state,c.platform_id FROM interactions i JOIN channel_bindings c "
                "ON c.id=i.binding_id AND c.generation=i.generation AND c.account_id=i.account_id AND c.room_id=i.room_id "
                "WHERE i.account_id=? AND i.room_id=? AND c.state='active' AND i.state IN ('open','uncertain','submitting') "
                "AND i.expires>? ORDER BY i.id",
                (*self.relay.scope(), self.p.clock()),
            )
        ]

    def row(self, code):
        return self.db.rows(
            "SELECT * FROM interactions WHERE code=? AND account_id=? AND room_id=? AND expires>?",
            (code, *self.relay.scope(), self.p.clock()),
        ).fetchone()

    def guard(self, generation, c, row, state):
        self.p.check(generation)
        now = self.row(row["code"])
        current = self.db.rows("SELECT * FROM channel_bindings WHERE id=?", (row["binding_id"],)).fetchone()
        if (
            not now
            or now["state"] != state
            or not current
            or current["state"] != "active"
            or current["generation"] != row["generation"]
            or self.actor(current) != row["actor_key"]
            or any(now[k] != row[k] for k in ("message_id", "request_key", "signature", "fingerprint", "actor_key"))
            or check_target(self.p.context, current)
            or any(
                current[k] != c[k]
                for k in (
                    "id",
                    "platform_id",
                    "sender_id",
                    "target",
                    "bot_account",
                    "account_id",
                    "room_id",
                    "generation",
                    "mode",
                    "prefixes",
                )
            )
            or self.p.client.bound().room_id != row["room_id"]
        ):
            raise ProtocolError()

    async def read(self, row, generation):
        self.p.check(generation)
        mid = row["message_id"]
        if row["kind"] == "picker":
            original = await self.p.client.picker(mid)
            form = original.form if original else None
            expiry = original.expires if original else None
            fp = None
        else:
            original = await self.p.client.interaction(mid)
            form, fp = self.p.client.verify_detail(original)
            detail = original.payload
            expiry = None
            for obj in (detail, detail.get("elicitation")):
                if isinstance(obj, dict) and obj.get("expires_at") is not None:
                    value = timestamp({"created_at": obj["expires_at"]})
                    expiry = min(expiry, value) if expiry is not None else value
        self.p.check(generation)
        if (
            not form
            or form.signature != row["signature"]
            or form.request != row["request_key"]
            or form.kind != row["kind"]
            or fp != row["fingerprint"]
            or expiry is not None
            and expiry <= self.p.clock()
        ):
            return None, None
        return form, original

    async def check_remote(self, row, generation):
        form, _ = await self.read(row, generation)
        # A closed card doesn't tell us who acted or which decision won.
        with self.db.transaction():
            self.sql(
                f"UPDATE interactions SET remote_state=? WHERE {GROUP} AND state IN ('open','uncertain')",
                ("open" if form else "closed_or_changed", *self.relay.scope(), row["message_id"]),
            )
            if not form:
                self.transition(row["message_id"], "closed", "open")
        return bool(form)

    async def refresh(self, code, generation):
        if (
            not isinstance(code, str)
            or not self.p.ready
            or not any(r["code"] == code for r in self.pending())
        ):
            raise ValueError()
        async with self.lock:
            row = self.row(code)
            if not row or row["state"] not in ("open", "uncertain"):
                raise ValueError()
            active = await self.check_remote(row, generation)
            current = self.row(code)
            return {
                "state": current["state"] if current else "expired",
                "respondable": bool(active and current and current["state"] == "open"),
            }

    async def recover(self, generation):
        self.sql(
            "UPDATE interactions SET state='uncertain' WHERE account_id=? AND room_id=? AND state='submitting'",
            self.relay.scope(),
        )
        rows = list(
            self.db.rows(
                "SELECT * FROM interactions WHERE account_id=? AND room_id=? AND state='uncertain' "
                "AND expires>? GROUP BY message_id",
                (*self.relay.scope(), self.p.clock()),
            )
        )
        for row in rows:
            try:
                await self.check_remote(row, generation)
            except DotError as exc:
                self.p.record(exc.code)

    async def command(self, c, text, generation):
        match = re.fullmatch(r"(approve|deny|answer|choose|confirm)\s+([a-f0-9]{8})(?:\s(.*))?", text, re.S)
        if not match or not self.p.ready:
            return INVALID
        verb, code, arg = match.groups()
        arg = arg or ""
        if verb != "answer":
            arg = arg.strip()
        async with self.lock:
            row = self.row(code)
            if not row or row["binding_id"] != c["id"] or row["state"] != "open":
                return INVALID
            try:
                self.guard(generation, c, row, "open")
                confirmed = verb == "confirm"
                if confirmed:
                    nonce, until = self.confirmations.get(code, ("", 0))
                    if until <= self.p.clock() or not arg.isascii() or not secrets.compare_digest(nonce, arg):
                        return INVALID
                    del self.confirmations[code]
                    verb, arg = "approve", "always"
                form, original = await self.read(row, generation)
                self.guard(generation, c, row, "open")
                if confirmed and until <= self.p.clock():
                    return INVALID
                if not form:
                    with self.db.transaction():
                        self.transition(row["message_id"], "closed", "open")
                    return INVALID
                result = form.decision(verb, arg)
                if verb == "approve" and arg == "always" and not confirmed:
                    nonce = secrets.token_hex(4)
                    self.confirmations[code] = (nonce, min(row["expires"], self.p.clock() + 60))
                    prefix = "/dot" if c["mode"] == "direct" else json.loads(c["prefixes"])[0]
                    return f"长期授权将持续生效。确认请在 60 秒内发送：{prefix} confirm {code} {nonce}"
            except (ValueError, DotError):
                return INVALID
            rid = uuid4().hex
            with self.db.transaction():
                self.guard(generation, c, row, "open")
                if not self.transition(row["message_id"], "submitting", "open", rid):
                    return INVALID
            return await self.submit(c, row, form, original, result, rid, generation)

    async def submit(self, c, row, form, original, result, rid, generation):
        def before_send():
            self.guard(generation, c, row, "submitting")

        applied = False
        try:
            if form.kind == "picker":
                applied = await self.p.client.submit_picker(original, result, rid, before_send)
            else:
                response = await self.p.client.submit_interaction(original, result, before_send)
                applied = (
                    response.get("status") == "applied"
                    and response.get("message_id", row["message_id"]) == row["message_id"]
                    and response.get("request_fingerprint", row["fingerprint"]) == row["fingerprint"]
                )
        except DotError as exc:
            self.p.record(exc.code)
        except Exception:
            self.p.record("internal_error")
        # A 401 or challenge can freeze the credential before the POST result is recorded.
        # Fence the local uncertainty write by lease and scope, not credential usability.
        if (
            self.p.generation != generation
            or not self.p.lease
            or not self.p.lease.handle
            or self.db.binding() != self.p.active_binding
        ):
            return UNKNOWN
        with self.db.transaction():
            changed = self.transition(
                row["message_id"], "submitted" if applied else "uncertain", "submitting"
            )
        if applied and changed:
            return "上游已确认本次决定。"
        try:
            await self.check_remote(row, generation)
        except DotError as exc:
            self.p.record(exc.code)
        return UNKNOWN
