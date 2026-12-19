import asyncio
import hashlib
import json
import time
import tempfile
from contextlib import contextmanager
from pathlib import Path
from functools import partial
from uuid import uuid4

try:
    from astrbot.api.star import Star
    from astrbot.api.event import AstrMessageEvent, MessageChain, filter
    from astrbot.api.message_components import File, Image
    from astrbot.api.util import get_astrbot_plugin_data_path
    from astrbot.api.web import request, json_response, error_response
except ModuleNotFoundError as exc:
    if exc.name != "astrbot":
        raise

    class Star:
        def __init__(self, context):
            self.context = context

    class filter:
        class EventMessageType:
            PRIVATE_MESSAGE = "private"

        @staticmethod
        def event_message_type(*args, **kwargs):
            def register(handler):
                handler.priority = kwargs["priority"]
                return handler
            return register

    AstrMessageEvent = object
    File = Image = None

    class MessageChain:
        def message(self, text):
            self.text = text
            return self

    def get_astrbot_plugin_data_path():
        raise RuntimeError("offline initialization requires an explicit data directory")

if __package__:
    from .dot import auth, client, credentials, errors, live, models, transport, proxy, forms
    from .storage.db import Database
    from .web import api
    from .routing import channels, pairing, media
    from .sync.relay import Relay
else:
    from dot import auth, client, credentials, errors, live, models, transport, proxy, forms
    from storage.db import Database
    from web import api
    from routing import channels, pairing, media
    from sync.relay import Relay


class DotPlugin(Star):
    def __init__(self, context, config, *, root=None, network=None, frames=None, clock=time.time):
        super().__init__(context)
        self.context, self.config = context, config
        self.root = Path(root) if root else Path(get_astrbot_plugin_data_path()) / api.NAME
        self.network = network
        self.proxy_file = self.root / "private" / "proxy_url"
        self.proxy_url = ""
        self.frames = frames
        self.clock = clock
        self.ready = False
        self.accepting = False
        self.enabled = config.get("relay_enabled") is True
        self.generation = self.lease = self.client = self.db = None
        self.tasks = set()
        self.waiter = None
        self.cleanup = None
        self.handlers = set()
        self.management = api.Management(self)

    async def initialize(self):
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            if self.network is None:
                credentials.private_directory(self.proxy_file.parent)
                self.proxy_url = proxy.read(self.proxy_file)
                self.network = transport.HttpxDotTransport(self.proxy_url)
            self.store = credentials.CredentialStore(self.root, transport.Protocol(self.network))
            self.login = auth.DeviceAuth(self.store)
            self.db = Database(self.root / "dot.sqlite")
            self.sync = Relay(self)
            self.pair = pairing.Pairing(self)
            self.sync.expire()
            self.prune_media()
            self.accepting = True
            self.cleanup = asyncio.get_running_loop().call_later(60, self.prune)
            for endpoint, method in api.ROUTES.items():
                self.context.register_web_api(f"/{api.NAME}/{endpoint}", self.handler(endpoint),
                                              [method], "Dot " + endpoint)
            self.resume()
        except BaseException:
            await self.terminate()
            raise

    def handler(self, endpoint):
        async def handle():
            status, data = await self.management.dispatch(request, endpoint)
            if status != 200:
                return error_response(data["error"], status_code=status)
            return json_response(data, headers={"Cache-Control": "no-store"})
        return handle

    def prune(self):
        if self.accepting:
            try:
                self.sync.expire()
                self.prune_media()
            except Exception:
                self.record("internal_error")
            finally:
                self.cleanup = asyncio.get_running_loop().call_later(60, self.prune)

    def prune_media(self):
        for path in self.proxy_file.parent.glob("dot-media-*"):
            if (path.suffix in (".txt", ".pdf") and not path.is_symlink()
                    and path.is_file() and path.stat().st_mtime <= self.clock()-600):
                path.unlink(missing_ok=True)

    def check(self, generation):
        if (not self.accepting or not self.enabled or not self.lease or not self.lease.handle
                or not generation or self.generation != generation):
            raise errors.ProtocolError()
        current = self.store.load()
        if (not current or current.state not in ("ready", "outcome_unknown") or self.store.protocol.blocked
                or self.store.challenge.exists() or self.db.binding() != self.active_binding
                or (current.account.account_id, current.account.workspace_id) != self.active_binding[:2]):
            raise errors.AccountDriftError()

    @staticmethod
    def chain(text):
        return MessageChain().message(text)

    @contextmanager
    def outgoing_chain(self, text, attachments):
        chain = self.chain(text)
        paths = []
        try:
            for ext, data in attachments:
                if Image is None:
                    chain.attachments = attachments
                    break
                if ext in (".jpg", ".png"):
                    chain.chain.append(Image.fromBytes(data))
                else:
                    with tempfile.NamedTemporaryFile(dir=self.proxy_file.parent, prefix="dot-media-",
                                                     suffix=ext, delete=False) as stream:
                        paths.append(Path(stream.name))
                        stream.write(data)
                    chain.chain.append(File(name="attachment"+ext, file=stream.name))
            yield chain
        finally:
            for path in paths:
                path.unlink(missing_ok=True)

    @staticmethod
    def cursor_key(binding):
        return hashlib.sha256(json.dumps([binding[0], binding[2]]).encode()).hexdigest()

    async def latest(self, binding):
        probe = client.DotClient(self.store)
        room = await probe.select(binding[2])
        if (room.account.account_id, room.account.workspace_id, room.dot_id) != (*binding[:2], binding[3]):
            raise errors.AccountDriftError()
        key = self.cursor_key(binding)
        previous = self.db.meta(key)
        if previous is not None and self.sync.channels():
            cursor = models.SyncCursor(room.room_id, previous or None)
            cursor = self.sync.commit(key, cursor, await probe.incremental(cursor))
        else:
            cursor = models.SyncCursor(room.room_id)
            async for page in probe.pages():
                cursor = models.SyncCursor(room.room_id, page[-1].message_id)
                break
        return cursor, await probe.incremental(cursor)

    def resume(self):
        binding = self.db.binding()
        if (not self.enabled or not binding or self.generation or not self.accepting
                or self.waiter or self.store.protocol.blocked or self.db.meta("paused") == "1"
                or self.db.meta("confirm_required") == "1"):
            return
        key = self.cursor_key(binding)
        lease = credentials.FileLock(self.root / (key + ".lock"))
        if not lease.acquire():
            self.record("instance_busy")
            self.waiter = asyncio.create_task(self.wait_for_reload(binding, lease, key))
            self.tasks.add(self.waiter)
            self.waiter.add_done_callback(self.tasks.discard)
            return
        self.start_listener(binding, lease, key)

    async def wait_for_reload(self, binding, lease, key):
        try:
            while self.accepting and self.enabled and not self.store.protocol.blocked:
                await asyncio.sleep(.1)
                if self.db.binding() != binding or not self.accepting or not self.enabled:
                    return
                if lease.acquire():
                    self.start_listener(binding, lease, key)
                    return
        finally:
            self.waiter = None

    def start_listener(self, binding, lease, key):
        self.active_binding = binding
        self.lease = lease
        generation = self.generation = uuid4().hex
        self.client = client.DotClient(self.store, lambda: self.check(generation))
        task = asyncio.create_task(self.listen(binding, generation, key))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def listen(self, binding, generation, key):
        try:
            current = self.store.load()
            if not current or (current.account.account_id, current.account.workspace_id) != binding[:2]:
                raise errors.AccountDriftError()
            room = await self.client.select(binding[2])
            if room.dot_id != binding[3]:
                raise errors.AccountDriftError()
            row = self.db.meta(key)
            cursor = models.SyncCursor(room.room_id, row or None)

            def commit(previous, updates):
                self.check(generation)
                return self.sync.commit(key, previous, updates)

            if row is None:
                async for page in self.client.pages():
                    cursor = models.SyncCursor(room.room_id, page[-1].message_id)
                    break
                self.db.put(key, cursor.message_id or "")
            self.sync.expire()
            await self.sync.recover(generation)
            cursor = commit(cursor, await self.client.incremental(cursor))
            listener = live.DotLive(self.client, self.frames or partial(live.socket_frames, proxy_url=self.proxy_url))
            self.ready = True
            async with asyncio.TaskGroup() as group:
                group.create_task(self.sync.run(generation))
                group.create_task(listener.listen(cursor, commit))
        except errors.DotError as exc:
            self.record(exc.code)
        except Exception:
            self.record("internal_error")
        finally:
            if self.generation == generation:
                self.ready = False
                self.generation = None
                self.release()

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE, priority=10000)
    async def on_private(self, event: AstrMessageEvent):
        if not self.accepting:
            return
        identity = channels.identity(event, self.context)
        if not identity:
            return
        platform, sender = identity
        inst = channels.adapter(self.context, platform)
        try:
            text = media.text_of(event.message_obj, inst.meta().name == "aiocqhttp")
        except (KeyError, TypeError, AttributeError):
            return
        if not isinstance(text, str):
            return
        parts = text.split()
        command = bool(parts and parts[0].lower() == "/dot")
        channel = self.db.rows("SELECT * FROM channel_bindings WHERE platform_id=? AND sender_id=? "
                               "AND state!='retired'", identity).fetchone()
        if command and parts[1:2] != ["pair"] and (not channel or channel["mode"] == "prefix"):
            return
        waiting = None
        control = None
        if command and len(parts)>1 and parts[1].lower() in forms.COMMANDS:
            control=text.split(maxsplit=1)[1]
        if not command:
            if not channel:
                return
            body = channels.match(channel, text)
            if channel["mode"]=="prefix" and body and body.split() and body.split()[0].lower() in forms.COMMANDS:
                control=body.lstrip()
                command=True
            elif channel["mode"] == "prefix" and body is not None and body.strip() in (
                    "status", "help", "inbox", "attach", "cancel-attach"):
                command, parts = True, ["/dot", body.strip()]
            else:
                if not self.enabled:
                    return
                components = getattr(event.message_obj, "message", ()) or ()
                if media.files(components) and not any(media.kind(x) == "reply" for x in components):
                    waiting = self.db.conn.execute("SELECT expires FROM attachment_waits WHERE binding_id=? "
                        "AND generation=? AND expires>?", (channel["id"], channel["generation"], self.clock())).fetchone()
                if body is None and not waiting:
                    return
                text = body if body is not None else ""
        event.stop_event()
        try:
            target = event.unified_msg_origin
            if command and len(parts) == 3 and parts[1] == "pair":
                if inst and self.pair.receive(platform, sender, target, channels.bot_id(inst), parts[2]):
                    await event.send(self.chain("请在管理页核对并确认绑定。"))
                return
            if not channel or channel["state"] != "active" or not inst:
                return
            if (not channels.owned(platform, sender, target) or channels.bot_id(inst) != channel["bot_account"]
                    or inst.meta().name != channel["adapter"]
                    or (channel["account_id"], channel["room_id"]) != self.sync.scope()):
                self.sync.reason(channel, "drift")
                return
            if target != channel["target"]:
                self.db.conn.execute("UPDATE channel_bindings SET target=? WHERE id=?", (target, channel["id"]))
            self.sync.wake.set()
            if control is not None:
                if not self.ready or media.files(getattr(event.message_obj,"message",()) or ()):
                    return
                task=asyncio.create_task(self.sync.interactions.command(channel,control,self.generation))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
                notice=await asyncio.shield(task)
                if self.accepting and self.ready and channels.check_target(self.context,channel) is None:
                    await event.send(self.chain(notice))
                return
            if command:
                action = parts[1] if len(parts) == 2 else "help"
                await event.send(self.chain(self.local_command(channel, action)))
                return
            if not self.ready:
                return
            source = channels.source_id(event.message_obj)
            if not source:
                await event.send(self.chain("缺少稳定消息编号，未提交到 Dot。"))
                return
            task = asyncio.create_task(self.sync.inbound(channel, source, text, self.generation,
                                                         event.message_obj, waiting))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            await asyncio.shield(task)
        except media.Rejected as exc:
            await event.send(self.chain(str(exc)))
        except errors.DotError as exc:
            self.record(exc.code)
        except Exception:
            self.record("internal_error")

    def local_command(self, channel, action):
        if action == "status":
            return "Dot 监听中" if self.ready else "Dot 未监听"
        if action == "inbox":
            count = sum(item["platform_id"] == channel["platform_id"] for item in self.sync.inbox())
            return f"收件箱：{count} 条，请在管理页核对。"
        if action == "attach":
            self.db.conn.execute("INSERT OR REPLACE INTO attachment_waits VALUES(?,?,?)",
                                 (channel["id"], channel["generation"], self.clock()+60))
            return "请在 60 秒内发送一次附件。"
        if action == "cancel-attach":
            self.db.conn.execute("DELETE FROM attachment_waits WHERE binding_id=?", (channel["id"],))
            return "已取消附件等待。"
        prefix = "/dot" if channel["mode"] == "direct" else json.loads(channel["prefixes"])[0]
        return prefix + " status | inbox | attach | cancel-attach | help"

    def record(self, code):
        if code in api.CODES:
            self.db.conn.execute("INSERT INTO diagnostic_events(code) VALUES(?)", (code,))

    def release(self):
        if self.lease:
            self.lease.release()
            self.lease = None

    async def set_proxy(self, value):
        value = proxy.validate(value)
        if value != self.proxy_url:
            if not isinstance(self.network, transport.HttpxDotTransport):
                raise ValueError()
            replacement = transport.HttpxDotTransport(value)
            try:
                await self.pause()
                proxy.save(self.proxy_file, value)
            except BaseException:
                await replacement.aclose()
                self.resume()
                raise
            old = self.network
            self.login.cancel()
            self.network = self.store.protocol.transport = replacement
            self.proxy_url = value
            try:
                await old.aclose()
            finally:
                self.resume()
        return proxy.masked(self.proxy_url)

    async def pause(self):
        self.sync.interactions.confirmations.clear()
        self.ready = False
        self.generation = None
        tasks = tuple(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.waiter = None
        if self.accepting:
            self.release()

    async def terminate(self):
        self.accepting = False
        if self.cleanup:
            self.cleanup.cancel()
        self.ready = False
        self.generation = None
        if hasattr(self, "login"):
            self.login.cancel()
        pending = tuple(self.handlers | self.tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        try:
            if self.network is not None:
                await self.network.aclose()
        finally:
            try:
                if self.db:
                    self.db.close()
            finally:
                self.release()
