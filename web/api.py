import asyncio
import hashlib
import json
from pathlib import Path

from .auth import NAME as NAME, authorize

if "." in __package__:
    from ..dot.client import DotClient
    from ..dot.proxy import masked
    from ..dot.errors import DotError, ERRORS
    from ..routing.pairing import mask
    from ..sync.relay import DEFAULTS, RISK
else:
    from dot.client import DotClient
    from dot.proxy import masked
    from dot.errors import DotError, ERRORS
    from routing.pairing import mask
    from sync.relay import DEFAULTS, RISK


ROUTES = {"status": "GET", "diagnostics": "GET", "relay": "POST", "device/start": "POST",
          "device/poll": "POST", "device/cancel": "POST", "rooms": "POST", "select": "POST",
          "pair/start": "POST", "pair/confirm": "POST", "pair/cancel": "POST", "channels": "GET",
          "pause": "POST", "resume": "POST", "inbox": "GET", "inbox/resend": "POST",
          "inbox/delete": "POST", "switch": "POST", "channels/update": "POST",
          "sync": "POST", "proxy": "POST", "interactions":"GET","interactions/refresh":"POST",
          "channels/remove":"POST", "channels/test":"POST", "defaults":"POST",
          "inbox/batch":"POST", "logout":"POST", "theme": "POST"}
FIELDS = {"relay": {"relay_enabled"}, "select": {"room_id"}, "pair/start": {"platform_id"},
          "channels/update": {"id", "settings"}, "sync": {"sync_mode"}, "proxy": {"proxy_url"}, "theme": {"theme"},
          "interactions/refresh":{"code"},"channels/remove":{"id","confirm"},
          "channels/test":{"id","confirm"}, "defaults":{"settings","confirm"},
          "inbox/batch":{"action","ids","confirm"}, "logout":{"session","confirm"},
          "pair/confirm": {"id", "review"}, "pair/cancel": {"id"}, "inbox/delete": {"id"},
          "inbox/resend": {"id", "confirm_duplicate"}, "switch": {"room_id", "previous_room", "confirm"}}
CODES = {*ERRORS, "instance_busy", "internal_error", "save_failed"}


def session_id(current, binding):
    if not current:
        return None
    scope = [current.account.account_id, current.account.workspace_id, current.credential_version, binding]
    return hashlib.sha256(json.dumps(scope).encode()).hexdigest()


class Management:
    def __init__(self, plugin):
        self.plugin = plugin
        self.lock = asyncio.Lock()

    async def dispatch(self, request, endpoint):
        p = self.plugin
        if not p.accepting or endpoint not in ROUTES:
            return 503, {"error": "unavailable"}
        task = asyncio.current_task()
        p.handlers.add(task)
        try:
            dashboard = p.context.get_config().get("dashboard", {})
            status = authorize(request, dashboard, endpoint, ROUTES[endpoint] == "POST")
            if status != 200:
                return status, {"error": "denied"}
            if endpoint == "status":
                current, binding = p.store.load(), p.db.binding()
                last = p.db.meta("last_sync:" + p.cursor_key(binding)) if binding else None
                pending = p.db.conn.execute("SELECT count(*) FROM outbound_queue WHERE account_id=? AND room_id=? "
                                            "AND state NOT IN ('sent_called','deleted','expired','frozen')",
                                            p.sync.scope()).fetchone()[0] if binding else 0
                return 200, {"relay_enabled": p.enabled, "listening": p.ready,
                             "theme": p.db.meta("view_theme") or "host",
                             "channel_count": len(p.sync.channels()) if binding else 0,
                             "account": mask(current.account.account_id) if current else None,
                             "session": session_id(current, binding), "defaults": p.sync.defaults(),
                             "last_sync": int(last) if last else None, "now": int(p.clock()),
                             "room_name": p.db.meta("room_name") if binding else None,
                             "proxy_url": masked(p.proxy_url), "sync_mode": p.db.meta("sync_mode") or "assistant_only",
                             "paused": p.db.meta("paused") == "1", "pending": pending,
                             "frozen_count": int(p.db.meta("frozen_count") or 0),
                             "confirm_required": p.db.meta("confirm_required") == "1",
                             "device": p.login.status()["state"],
                             "credential": current.state if current else "missing",
                             "room_id": binding[2] if binding else None,
                             "blocked": p.store.protocol.blocked}
            if endpoint == "channels":
                return 200, p.pair.describe()
            if endpoint=="interactions":
                return 200, {"items":p.sync.interactions.pending()}
            if endpoint == "inbox":
                reviews = [dict(r) for r in p.db.rows("SELECT message_id,state,verification FROM source_reviews WHERE "
                           "account_id=? AND room_id=?", p.sync.scope())] if p.db.binding() else []
                return 200, {"items": p.sync.inbox(), "warning": RISK, "reviews": reviews}
            if endpoint == "diagnostics":
                rows = p.db.conn.execute("SELECT created,code FROM diagnostic_events ORDER BY id DESC LIMIT 100")
                return 200, {"events": [{"time": t, "code": code} for t, code in rows
                                        if type(t) is int and code in CODES]}
            body = await request.json(default=None)
            expected = FIELDS.get(endpoint, set())
            if endpoint == "pair/confirm" and isinstance(body, dict) and body.get("enable_relay") is True:
                expected = expected | {"enable_relay"}
            if not isinstance(body, dict) or body.keys() != expected:
                return 400, {"error": "invalid_request"}
            if endpoint == "device/cancel":
                return 200, p.login.cancel()
            async with self.lock:
                return await self.write(endpoint, body)
        except DotError as exc:
            p.record(exc.code)
            return 409, {"error": exc.code}
        except ValueError:
            return 409, {"error": "invalid_or_stale"}
        except Exception:
            p.record("internal_error")
            return 500, {"error": "internal_error"}
        finally:
            p.handlers.discard(task)

    async def write(self, endpoint, body):
        p = self.plugin
        if endpoint == "theme":
            if body["theme"] not in ("host", "dark", "light"):
                raise ValueError()
            p.db.put("view_theme", body["theme"])
            return 200, body
        if endpoint == "defaults":
            settings = body["settings"]
            if body["confirm"] is not True or not isinstance(settings, dict) or not settings.keys() <= DEFAULTS.keys():
                raise ValueError()
            await p.sync.configure(None, settings)
            return 200, p.sync.defaults()
        if endpoint == "channels/test":
            if body["confirm"] is not True:
                raise ValueError()
            return 200, {"state": await p.sync.test_channel(body["id"])}
        if endpoint == "inbox/batch":
            ids, action = body["ids"], body["action"]
            if (body["confirm"] is not True or action not in ("resend", "delete")
                    or not isinstance(ids, list) or not 1 <= len(ids) <= 50
                    or any(type(i) is not int for i in ids) or len(set(ids)) != len(ids)
                    or (action == "resend" and not p.ready)):
                raise ValueError()
            eligible = {row["id"] for row in p.sync.inbox() if row["state"] == "manual"}
            if not eligible.issuperset(ids):
                raise ValueError()
            results = []
            for item in ids:
                try:
                    state = await p.sync.manual(item, action == "delete", manual_only=True)
                except ValueError:
                    state = "unavailable"
                results.append({"id": item, "state": state})
            return 200, {"results": results}
        if endpoint == "logout":
            current, binding = p.store.load(), p.db.binding()
            if not current or body["confirm"] is not True or body["session"] != session_id(current, binding):
                raise ValueError()
            result = await self.relay(False)
            if result[0] != 200:
                return result
            p.login.cancel()
            async with p.store.lock.held():
                if current != p.store.load() or binding != p.db.binding():
                    raise ValueError()
                with p.db.transaction() as db:
                    if binding:
                        p.sync.switch()
                    db.execute("DELETE FROM pairing_challenges")
                    db.execute("DELETE FROM account_bindings")
                    p.db.put("room_name", "")
                    p.db.put("paused", "0")
                p.store.path.unlink()
            return 200, {"state": "signed_out"}
        if endpoint=="interactions/refresh":
            return 200,await p.sync.interactions.refresh(body["code"],p.generation)
        if endpoint=="channels/remove":
            if body["confirm"] is not True or type(body["id"]) is not int:
                raise ValueError()
            c=next((c for c in p.sync.channels() if c["id"]==body["id"]),None)
            if not c:
                raise ValueError()
            await p.pause()
            try:
                with p.db.transaction():
                    count=p.sync.retire(c)
                    if not p.sync.channels():
                        p.db.put("confirm_required","1")
                return 200,{"frozen_count":count}
            finally:
                p.resume()
        if endpoint == "proxy":
            return 200, {"proxy_url": await p.set_proxy(body["proxy_url"])}
        if endpoint == "sync":
            await p.sync.configure(None, body)
            return 200, body
        if endpoint == "channels/update":
            if type(body["id"]) is not int:
                raise ValueError()
            await p.sync.configure(body["id"], body["settings"])
            return 200, p.pair.describe()
        if endpoint == "pair/start":
            return 200, p.pair.start(body["platform_id"])
        if endpoint == "pair/confirm":
            enable = body.get("enable_relay") is True
            result = await p.pair.confirm(body["id"], body["review"], enable_relay=enable)
            if not enable:
                return 200, result
            if not p.enabled:
                code, relay = await self.relay(True)
                if code != 200:
                    # Pairing already committed and consumed the one-time review.
                    result["relay_error"] = relay["error"]
            return 200, {**result, "relay_enabled": p.enabled}
        if endpoint == "pair/cancel":
            if type(body["id"]) is not int or not p.db.conn.execute(
                    "DELETE FROM pairing_challenges WHERE id=?", (body["id"],)).rowcount:
                raise ValueError()
            return 200, {"state": "cancelled"}
        if endpoint == "pause":
            p.db.put("paused", "1")
            await p.pause()
            return 200, {"paused": True}
        if endpoint == "resume":
            if not p.enabled or p.db.meta("confirm_required") == "1" or p.store.protocol.blocked:
                raise ValueError()
            p.db.put("paused", "0")
            p.resume()
            return 200, {"paused": False}
        if endpoint in ("inbox/resend", "inbox/delete"):
            if endpoint == "inbox/resend" and (body["confirm_duplicate"] is not True or not p.ready):
                raise ValueError()
            result = await p.sync.manual(body["id"], endpoint == "inbox/delete")
            return 200, {"state": result}
        if endpoint == "relay":
            return await self.relay(body["relay_enabled"])
        if endpoint == "device/start":
            return 200, await p.login.start()
        client = DotClient(p.store)
        if endpoint in ("rooms", "device/poll"):
            login = endpoint == "device/poll"
            result = await p.login.poll() if login else {}
            if login:
                if result["state"] != "authorized":
                    return 200, result
                if p.db.binding():
                    p.resume()
                    return 200, result
            try:
                rooms, info = await client.discover_rooms()
            except DotError as exc:
                if not login:
                    raise
                p.record(exc.code)
                return 200, {**result, "room_error": exc.code}
            if login and len(rooms) == info["total"] == 1 and not info["primary"] and not info["has_more"]:
                room = rooms[0]
                binding = (room.account.account_id, room.account.workspace_id, room.room_id, room.dot_id)
                with p.db.transaction() as db:
                    db.execute("INSERT INTO account_bindings VALUES(1,?,?,?,?)", binding)
                    p.db.put("room_name", room.name)
                p.resume()
                return 200, {**result, "room_id": room.room_id, "room_name": room.name}
            return 200, {**result, "discovery": info,
                         "rooms": [{"id": r.room_id, "name": r.name} for r in rooms]}
        if endpoint not in ("select", "switch"):
            return 404, {"error": "unknown"}
        room = await client.select(body["room_id"])
        binding = (room.account.account_id, room.account.workspace_id, room.room_id, room.dot_id)
        old = p.db.binding()
        switching = old and old != binding
        if switching and (endpoint != "switch" or body["confirm"] is not True
                          or body["previous_room"] != old[2] or old[:2] != binding[:2]):
            return 409, {"error": "binding_conflict"}
        if endpoint == "switch" and not switching:
            raise ValueError()
        await p.pause()
        frozen = 0
        with p.db.transaction() as db:
            if old != p.db.binding():
                raise ValueError()
            if switching:
                frozen = p.sync.switch()
                p.db.put("paused", "1")
            db.execute("INSERT OR REPLACE INTO account_bindings VALUES(1,?,?,?,?)", binding)
            p.db.put("room_name", room.name)
        p.resume()
        return 200, {"room_id": room.room_id, "frozen_count": frozen}

    async def relay(self, value):
        p = self.plugin
        if type(value) is not bool:
            return 400, {"error": "invalid_switch"}
        if value and (not p.db.binding() or not p.store.load() or p.db.meta("confirm_required") == "1"):
            return 409, {"error": "not_bound"}
        await p.pause()
        p.enabled = False
        p.config["relay_enabled"] = value
        try:
            saved = await p.config.save_config_async()
            if saved is False:
                committed = json.loads(Path(p.config.config_path).read_bytes())["relay_enabled"]
                if type(committed) is not bool:
                    raise ValueError()
                p.config["relay_enabled"] = p.enabled = committed
                p.resume()
                return 409, {"error": "save_conflict", "relay_enabled": committed}
            if saved is not True or p.config.get("relay_enabled") is not value:
                raise ValueError()
        except (Exception, asyncio.CancelledError) as exc:
            p.config["relay_enabled"] = False
            p.record("save_failed")
            if isinstance(exc, asyncio.CancelledError):
                raise
            return 500, {"error": "save_failed", "relay_enabled": False}
        p.enabled = value
        p.resume()
        return 200, {"relay_enabled": value}
