import asyncio
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from conftest import Context, Network, message, request, rooms, tokens
from dot.client import parse_message
from dot.live import TOPIC
from dot.models import SyncCursor
from main import DotPlugin
from storage.db import Database, V1
from sync.relay import DAY, CHUNK
from web.auth import PREFIXES

pytestmark = pytest.mark.asyncio
OWNER = "person-3456"
PLATFORM = "wx1"
NOW = 1800000000


class WeChat(Context):
    def __init__(self):
        super().__init__()
        self.instances = {pid: SimpleNamespace(meta=lambda pid=pid: SimpleNamespace(id=pid, name="weixin_oc"),
                          account_id="bot-account", _context_tokens={OWNER: "private-cookie"})
                          for pid in (PLATFORM, "wx2")}
        self.sent = []
        self.results = []

    def get_platform_inst(self, pid):
        return self.instances.get(pid)

    async def send_message(self, target, chain):
        self.sent.append((target, chain.text))
        result = self.results.pop(0) if self.results else True
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return await result()
        return result


class Event:
    def __init__(self, text="hello", mid="source", sender=OWNER, platform=PLATFORM,
                 group="", target=None, kind=1):
        self.platform, self.sender, self.group = platform, sender, group
        self.unified_msg_origin = target or f"{platform}:FriendMessage:{sender}"
        self.message_obj = SimpleNamespace(message_str=text, message_id=mid,
            sender=SimpleNamespace(user_id=sender), raw_message={"message_type": kind,
            "message_id": mid, "from_user_id": sender})
        self.stopped = False
        self.replies = []

    def is_private_chat(self):
        return not self.group

    def get_group_id(self):
        return self.group

    def get_platform_id(self):
        return self.platform

    def get_sender_id(self):
        return self.sender

    def get_self_id(self):
        return self.platform

    def stop_event(self):
        self.stopped = True

    async def send(self, chain):
        self.replies.append(chain.text)


def reply(mid, text=None, age=0, **kw):
    row = message(str(mid), "bot", None, NOW-age)
    row["content"]["text"] = text or str(mid)
    return dict(row, **kw)


async def wait_for(test):
    async with asyncio.timeout(3):
        while not test():
            await asyncio.sleep(.005)


class App:
    def __init__(self, root, config):
        self.root, self.config = root, config
        self.context = WeChat()
        self.now = NOW
        self.frames = asyncio.Queue()
        self.opened = asyncio.Event()

    async def stream(self, url, command):
        self.opened.set()
        while True:
            yield await self.frames.get()

    async def init(self, responses=()):
        self.net = Network()
        self.net.responses.extend(responses)
        self.opened.clear()
        self.p = DotPlugin(self.context, self.config, root=self.root, network=self.net,
                           frames=self.stream, clock=lambda: self.now)
        await self.p.initialize()
        self.sql = self.p.db.conn.execute

    async def api(self, path, status=200, **body):
        data = None if path in ("status", "channels", "inbox", "diagnostics","interactions") else body
        actual, result = await self.p.management.dispatch(request(path, data), path)
        assert actual == status, result
        return result

    async def pair(self, history=(), boundary=(), platform=PLATFORM):
        start = await self.api("pair/start", platform_id=platform)
        await self.p.on_private(Event(start["command"], platform=platform))
        review = (await self.api("channels"))["challenge"]
        self.net.responses.extend([rooms(), {"items": list(history)}, {"items": [*history, *boundary]}])
        return await self.api("pair/confirm", id=start["id"], review=review["review"])

    def startup(self, history=(), lookups=()):
        return [rooms(), *lookups, {"items": list(history)},
                {"websocket_url": "wss://ws.chatgpt.com/p1/ws/user/synthetic"}]

    async def enable(self, history=()):
        self.opened.clear()
        self.net.responses.extend(self.startup(history))
        await self.api("relay", relay_enabled=True)
        await asyncio.wait_for(self.opened.wait(), 2)

    async def restart(self, history=(), lookups=()):
        await self.p.terminate()
        await self.init(self.startup(history, lookups))
        await asyncio.wait_for(self.opened.wait(), 2)

    def states(self):
        return [row[0] for row in self.sql("SELECT state FROM outbound_queue ORDER BY id")]

    def commit(self, *rows):
        key = self.p.cursor_key(self.p.db.binding())
        cursor = SyncCursor("r", self.p.db.meta(key) or None)
        return self.p.sync.commit(key, cursor, [parse_message(self.p.client.bound(), row) for row in rows])

    async def notify(self, rows):
        self.net.responses.append({"items": rows})
        await self.frames.put(json.dumps([{"id": 2, "reply": {"type": "subscribe", "topic_id": TOPIC}}]))
        await wait_for(lambda: not self.net.responses)


@pytest_asyncio.fixture
async def app(tmp_path, config):
    app = App(tmp_path, config)
    await app.init()
    await app.p.store.authorize(tokens(), 0, lambda: True)
    app.net.responses.append(rooms())
    await app.api("select", room_id="r")
    yield app
    await app.p.terminate()


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_t01_pair_and_manual_write_guards(app, prefix):
    for endpoint in ("pair/start", "pair/confirm", "pair/cancel", "pause", "resume", "switch",
                     "inbox/resend", "inbox/delete"):
        req = request(endpoint, {}, prefix=prefix)
        req.headers["Origin"] = "https://other.invalid"
        assert (await app.p.management.dispatch(req, endpoint))[0] == 403
    await app.api("pair/start", 400, platform_id="wx1", target="forged")
    challenge = await app.api("pair/start", platform_id="wx1")
    await app.api("pair/cancel", id=challenge["id"])
    await app.p.on_private(Event(challenge["command"]))
    assert (await app.api("channels")) == {"channels": [], "challenge": None, "platforms": []}


async def test_t02_challenge_scope_ttl_review_and_single_owner(app):
    start = await app.api("pair/start", platform_id=PLATFORM)
    assert start["command"].split()[-1] not in str(app.sql("SELECT * FROM pairing_challenges").fetchall())
    for event in (Event(start["command"], platform="wx2"), Event(start["command"], group="group"),
                  Event(start["command"], target="wx1:FriendMessage:other")):
        await app.p.on_private(event)
    assert (await app.api("channels"))["challenge"]["state"] == "open"
    app.now += 301
    await app.p.on_private(Event(start["command"]))
    assert (await app.api("channels"))["challenge"] is None
    await app.pair()
    assert not app.p.enabled and not app.p.generation
    start = await app.api("pair/start", platform_id=PLATFORM)
    await app.p.on_private(Event(start["command"], sender="other-user"))
    view = await app.api("channels")
    assert OWNER not in str(view) and "other-user" not in str(view)
    await app.api("pair/confirm", 409, id=start["id"], review="forged")
    await app.api("pair/confirm", 409, id=start["id"], review=view["challenge"]["review"])
    assert app.p.sync.channels()[0]["sender_id"] == OWNER


async def reviewed_pair(app, platform=PLATFORM):
    start = await app.api("pair/start", platform_id=platform)
    await app.p.on_private(Event(start["command"], platform=platform))
    challenge = (await app.api("channels"))["challenge"]
    return {"id": start["id"], "review": challenge["review"], "enable_relay": True}


@pytest.mark.parametrize("initial", ["off", "running", "paused"])
async def test_confirm_and_enable_relay(app, initial):
    if initial != "off":
        await app.pair()
        await app.enable()
        if initial == "paused":
            await app.api("pause")
    body = await reviewed_pair(app, "wx2")
    generation = app.p.generation
    await app.api("pair/confirm", 400, **dict(body, enable_relay=1))
    await app.api("pair/confirm", 409, **dict(body, review="forged"))
    assert app.p.generation == generation
    app.opened.clear()
    app.net.responses.extend([rooms(), {"items": []}, {"items": []}, *app.startup()])
    result = await app.api("pair/confirm", **body)
    assert result["relay_enabled"] and "relay_error" not in result
    await asyncio.wait_for(app.opened.wait(), 2)
    assert json.loads(app.config.config_path.read_bytes())["relay_enabled"] is True
    status = await app.api("status")
    assert status["listening"] and not status["paused"]
    assert status["channel_count"] == (1 if initial == "off" else 2)
    assert not app.net.responses
    current = app.p.generation
    await app.api("pair/confirm", 409, **body)
    assert app.p.generation == current and current != generation


async def test_confirm_failure_restores_existing_listener(app):
    await app.pair()
    await app.enable()
    body = await reviewed_pair(app, "wx2")
    app.opened.clear()
    app.net.responses.extend([OSError("offline"), *app.startup()])
    await app.api("pair/confirm", 409, **body)
    await asyncio.wait_for(app.opened.wait(), 2)
    assert app.p.ready and app.p.enabled
    assert [c["platform_id"] for c in app.p.sync.channels()] == [PLATFORM]
    assert (await app.api("channels"))["challenge"]["review"] == body["review"]


async def test_confirm_reports_saved_binding_when_relay_save_fails(app):
    body = await reviewed_pair(app)
    app.net.responses.extend([rooms(), {"items": []}, {"items": []}])
    app.config.saved = OSError("read-only")
    result = await app.api("pair/confirm", **body)
    assert result["relay_error"] == "save_failed" and not result["relay_enabled"]
    assert not app.p.generation and not app.p.enabled
    view = await app.api("channels")
    assert view["challenge"] is None and view["channels"][0]["id"] == result["binding_id"]


async def test_t02_identity_and_command_isolation(app):
    await app.pair()
    await app.enable()
    for event in (Event(platform="wx2"), Event(sender="stranger"), Event(group="g"), Event(kind=2),
                  Event(sender=PLATFORM), Event(sender=""), Event(platform=""), Event(sender=123)):
        await app.p.on_private(event)
        assert not event.stopped
    for name in ("status", "inbox", "attach", "cancel-attach", "help", "login secret"):
        event = Event("/dot " + name)
        await app.p.on_private(event)
        assert event.stopped and event.replies
    event = Event(mid="")
    await app.p.on_private(event)
    assert event.stopped and event.replies
    event = Event(target="wx1:FriendMessage:somebody-else")
    await app.p.on_private(event)
    assert event.stopped and app.p.sync.channels()[0]["state"] == "frozen"
    assert not any(x[0] == "POST" for x in app.net.calls)
    assert app.p.sync.channels()[0]["sender_id"] == OWNER


async def test_t05_t15_full_path_and_no_secrets(app, caplog):
    await app.pair()
    await app.enable()
    secret = "token device_code cookie private-body"
    event = Event(secret)

    async def accept():
        assert event.stopped
        payload = app.net.calls[-1][2]["json"]
        assert payload["content"]["text"] == secret
        rid, state = app.sql("SELECT request_id,state FROM request_mappings").fetchone()
        assert rid == payload["request_id"] and state == "sending"
        return httpx.Response(200, json=message("local", "me", rid, NOW))

    app.net.responses.append(accept)
    await app.p.on_private(event)
    await app.p.on_private(Event(secret))
    assert len([x for x in app.net.calls if x[0] == "POST"]) == 1
    rid, state = app.sql("SELECT request_id,state FROM request_mappings").fetchone()
    assert state == "linked"
    prompt = reply("approval")
    prompt["content"]["elicitation"] = {"request_id":"abc", "params":{"message":"redacted"}}
    await app.notify([message("local", "me", rid, NOW), message("desktop", "me", None, NOW),
                      reply("deleted", deleted_at=NOW),
                      reply("progress", kind="progress"), reply("start", kind="task_started"),
                      reply("finish", kind="task_completed"), reply("answer", status="completed"),
                      reply("alert", kind="proactive"), prompt,
                      reply("stream", status="streaming")])
    await wait_for(lambda: len(app.context.sent) == 3)
    assert [v for _, v in app.context.sent] == ["answer", "alert", "Dot 有待处理的请求，请到 ChatGPT 核实并操作。"]
    await app.notify([reply("approval", kind="elicitation", status="open"), reply("stream", status="final")])
    await wait_for(lambda: len(app.context.sent) == 4)
    assert app.context.sent[-1] == (f"wx1:FriendMessage:{OWNER}", "stream")
    exported = json.dumps(await app.api("diagnostics")) + caplog.text + app.config.config_path.read_text()
    assert not any(x in exported for x in secret.split()+["private-cookie", "secret1"])


@pytest.mark.parametrize("hit", [True, False])
async def test_t09a_lost_response_restart_dedup(app, hit):
    await app.pair()
    await app.enable()

    async def lookup():
        rid = app.net.calls[-2][2]["json"]["request_id"]
        return httpx.Response(200, json={"items": [message("found", rid=rid)] if hit else []})

    app.net.responses.extend([httpx.ReadTimeout("lost"), lookup, httpx.ConnectError("offline"), {"items": []}])
    for mid in ("a", "a", "b"):
        await app.p.on_private(Event("identical", mid))
    rows = app.sql("SELECT request_id,state FROM request_mappings ORDER BY rowid").fetchall()
    assert len(rows) == 2 and rows[0][0] != rows[1][0]
    assert rows[0][1] == ("linked" if hit else "uncertain")
    assert [r[0] for r in app.net.calls[-4:]] == ["POST", "GET", "POST", "GET"]
    app.sql("UPDATE request_mappings SET state='sending' WHERE source_id='b'")
    history = {"items": [message("b", rid=rows[1][0])]}
    await app.restart(lookups=[history] * (1 if hit else 2))
    if not hit:
        assert app.sql("SELECT state FROM request_mappings WHERE source_id='a'").fetchone() == ("uncertain",)
    await app.p.on_private(Event("identical", "b"))
    assert app.sql("SELECT state FROM request_mappings WHERE source_id='b'").fetchone()[0] == "linked"
    assert all(call[0] == "GET" for call in app.net.calls)


async def test_t07_first_boundary_restart_and_transaction_rollback(app):
    old, new = reply("old", age=5), reply("new")
    await app.pair([old], [new])
    await app.enable([old, new])
    await wait_for(lambda: app.states() == ["sent_called"])
    assert [v for _, v in app.context.sent] == ["new"]
    app.sql("CREATE TRIGGER fail_queue BEFORE INSERT ON outbound_queue BEGIN SELECT RAISE(ABORT,'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        app.commit(reply("broken"))
    assert not app.sql("SELECT 1 FROM room_messages WHERE message_id='broken'").fetchone()
    assert app.p.db.meta(app.p.cursor_key(app.p.db.binding())) == "new"
    app.sql("DROP TRIGGER fail_queue")
    for _ in range(3):
        await app.restart([new, reply("later")])
    await wait_for(lambda: app.states() == ["sent_called"]*2)
    assert [v for _, v in app.context.sent] == ["new", "later"]


@pytest.mark.parametrize("result,state", [(True,"sent_called"), (False,"failed_frozen"),
                         (TimeoutError(), "uncertain"), (OSError("private-cookie"), "uncertain")])
async def test_t09b_result_classes(app, result, state):
    await app.pair()
    app.context.results.append(result)
    await app.enable([reply("m")])
    await wait_for(lambda: app.states() == [state])
    assert bool((await app.api("inbox"))["items"]) == (state == "uncertain")
    await app.restart([reply("m")])
    assert len(app.context.sent) == 1


async def test_t09b_confirmation_lost_after_platform_call(app):
    await app.pair()
    await app.enable()
    app.sql("CREATE TRIGGER lost BEFORE UPDATE ON outbound_queue WHEN NEW.state='sent_called' "
            "BEGIN SELECT RAISE(ABORT,'lost commit'); END")
    app.commit(reply("m"))
    await wait_for(lambda: len(app.context.sent) == 1 and not app.p.generation)
    assert app.states() == ["sending"]
    app.sql("DROP TRIGGER lost")
    await app.restart([reply("m")])
    assert app.states() == ["uncertain"] and len(app.context.sent) == 1
    inbox = await app.api("inbox")
    assert "重复" in inbox["warning"]
    item = inbox["items"][0]["id"]
    await app.api("inbox/resend", 409, id=item, confirm_duplicate=False)
    assert len(app.context.sent) == 1
    await app.api("inbox/resend", id=item, confirm_duplicate=True)
    assert len(app.context.sent) == 2 and app.states() == ["sent_called"]
    await app.api("inbox/resend", 409, id=item, confirm_duplicate=True)
    assert not any(x[0] == "POST" for x in app.net.calls)


async def test_t09b_partial_and_manual_reauth(app):
    await app.pair()
    app.context.results.extend([True, TimeoutError()])
    await app.enable([reply("m", "A"*CHUNK+"B"*CHUNK+"C")])
    await wait_for(lambda: app.states() == ["sent_called","uncertain","manual"])
    items = (await app.api("inbox"))["items"]
    await app.api("inbox/delete", id=items[1]["id"])
    app.context.instances[PLATFORM].account_id = "another-account"
    result = await app.api("inbox/resend", id=items[0]["id"], confirm_duplicate=True)
    assert result["state"] == "failed_frozen" and len(app.context.sent) == 2


@pytest.mark.parametrize("reason,hint", [("context","请在微信私聊中发一条消息，再尝试接收"),
                         ("login","请在 AstrBot 平台页重新扫码"), ("unknown","暂时无法投递，查看诊断")])
async def test_t08_verified_evidence_recovery(app, reason, hint):
    await app.pair()
    inst = app.context.instances[PLATFORM]
    inst._context_tokens = {}
    if reason != "context":
        inst.account_id = None
        inst._last_inbound_error = "ret=1, errcode=-14, errmsg=expired" if reason == "login" else "offline -14"
    await app.enable([reply("wait")])
    await wait_for(lambda: app.p.sync.channels()[0]["reason"] == reason)
    assert (await app.api("channels"))["channels"][0]["hint"] == hint
    assert not app.context.sent and app.states() == ["pending"]
    inst.account_id = "bot-account"
    inst._context_tokens = {OWNER: "private"}
    await app.p.on_private(Event("/dot status"))
    await wait_for(lambda: app.states() == ["sent_called"])


async def test_t08_newest_twenty_and_expiry(app):
    await app.pair()
    batch = [reply("old", age=DAY+1), reply("expired", kind="approval", status="open", expires_at=NOW-1)]
    batch += [reply(i, age=25-i) for i in range(25)]
    await app.enable(batch)
    await wait_for(lambda: len(app.context.sent) == 20)
    assert [text for _, text in app.context.sent] == [str(i) for i in range(5,25)]
    assert len((await app.api("inbox"))["items"]) == 6
    app.sql("INSERT INTO attachments(account_id,room_id,message_id,file_id) VALUES('a','r','old','file')")
    app.now += DAY*7
    app.p.sync.expire()
    assert (await app.api("inbox"))["items"] == []
    for table in ("room_messages", "outbound_queue"):
        assert not app.sql(f"SELECT body FROM {table} WHERE body IS NOT NULL").fetchall()
    assert not app.sql("SELECT * FROM attachments").fetchall()


async def test_t14_pause_resume_switch_and_isolation(app):
    await app.pair()
    app.context.instances[PLATFORM]._context_tokens.clear()
    await app.enable([reply("wait")])
    await wait_for(lambda: app.states() == ["pending"])
    await app.api("pause")
    assert not app.p.lease and not app.p.ready
    app.net.responses.extend(app.startup([reply("wait")]))
    await app.api("resume")
    await wait_for(lambda: app.p.ready and not app.net.responses)
    app.sql("INSERT INTO attachment_waits VALUES(1,1,?)", (NOW+60,))
    app.sql("INSERT INTO interactions(account_id,room_id,binding_id,state) VALUES('a','r',1,'open')")
    other = rooms()
    other["items"][0].update(id="dot2", messaging_room_id="r2")
    app.net.responses.append(other)
    result = await app.api("switch", room_id="r2", previous_room="r", confirm=True)
    assert result["frozen_count"] == 1 and app.states() == ["frozen"]
    assert not app.sql("SELECT * FROM attachment_waits").fetchall()
    assert app.sql("SELECT state FROM interactions").fetchone() == ("expired",)
    assert not app.p.ready and not app.context.sent and not app.p.sync.channels()
    await app.api("resume", 409)
    assert (await app.api("inbox"))["items"] == []


async def test_v1_migration_preserves_data(tmp_path):
    path = tmp_path/"legacy.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(V1)
    conn.executescript("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY);"
                       "INSERT INTO schema_migrations VALUES(1);INSERT INTO kv_meta VALUES('cursor','old');")
    conn.close()
    db = Database(path)
    assert db.meta("cursor") == "old"
    db.close()


async def test_t02_t07_second_channel_starts_at_own_boundary(app):
    await app.pair()
    await app.pair([reply("before")], [reply("after")], platform="wx2")
    await app.enable([reply("before"), reply("after")])
    await wait_for(lambda: len(app.context.sent) == 3)
    assert [t for dest,t in app.context.sent if dest.startswith("wx1:")] == ["before", "after"]
    assert [t for dest,t in app.context.sent if dest.startswith("wx2:")] == ["after"]
    assert app.sql("SELECT count(*) FROM channel_cursors WHERE message_id='after'").fetchone() == (2,)


async def test_t07_failed_first_delta_does_not_bind(app):
    app.sql("CREATE TRIGGER blocked BEFORE INSERT ON outbound_queue BEGIN SELECT RAISE(ABORT,'fail'); END")
    start = await app.api("pair/start", platform_id=PLATFORM)
    await app.p.on_private(Event(start["command"]))
    review = (await app.api("channels"))["challenge"]["review"]
    app.net.responses.extend([rooms(), {"items": []}, {"items": [reply("new")]}])
    await app.api("pair/confirm", 500, id=start["id"], review=review)
    assert not app.p.sync.channels() and app.p.pair.current()["state"] == "review"
    assert app.p.db.meta(app.p.cursor_key(app.p.db.binding())) is None


async def test_t09b_invalid_preflight_and_binding_generation(app):
    await app.pair()
    app.sql("UPDATE channel_bindings SET target='wx1:GroupMessage:unsafe'")
    await app.enable([reply("m")])
    await wait_for(lambda: app.states() == ["failed_frozen"])
    assert not app.context.sent and app.p.sync.channels()[0]["state"] == "frozen"


async def test_t08_expiry_during_pause_without_read_side_effect(app):
    await app.pair()
    await app.enable([reply("old", age=2*DAY)])
    await wait_for(lambda: app.states() == ["manual"])
    await app.api("pause")
    app.now += 6*DAY
    assert not (await app.api("inbox"))["items"] and app.states() == ["manual"]
    app.p.cleanup.cancel()
    app.p.prune()
    assert app.states() == ["expired"]
    assert app.sql("SELECT body FROM room_messages").fetchone() == (None,)
