import asyncio
import base64
import os
from types import SimpleNamespace as NS

import httpx
import pytest

from conftest import message, rooms
from routing.media import MISSING
from test_relay import Event, NOW, reply, wait_for

pytest_plugins = ["test_relay"]

pytestmark = pytest.mark.asyncio


class Reply(NS):
    pass


class Image(NS):
    pass


class File(NS):
    pass


class Record(NS):
    pass


def image():
    return Image(file="base64://" + base64.b64encode(b"\x89PNG\r\n\x1a\nsample").decode())


def qq(text, mid="11", parts=(), platform="qq", **kw):
    event = Event(text, mid, platform=platform, sender="456", **kw)
    event.message_obj.message = list(parts)
    event.message_obj.raw_message = dict(
        post_type="message",
        message_type="private",
        self_id=123,
        user_id=456,
        message_id=int(mid),
        message=[{"type": "text", "data": {"text": text}}],
    )
    return event


def lark(text, mid="om_001"):
    event = Event(text, mid, platform="fs", sender="ou_00001")
    event.message_obj.raw_message = NS(chat_type="p2p", message_id=mid, chat_id="oc_0009")
    return event


async def bind(a, factory=qq):
    if factory is qq:
        inst = NS(meta=lambda: NS(name="aiocqhttp", id="qq"), bot=NS(_wsr_api_clients={"123": object()}))
    else:
        inst = NS(meta=lambda: NS(name="lark", id="fs"), appid="cli_1", bot_open_id="ou_bot")
    pid = inst.meta().id
    a.context.instances[pid] = inst
    start = await a.api("pair/start", platform_id=pid)
    await a.p.on_private(factory(start["command"]))
    review = (await a.api("channels"))["challenge"]["review"]
    assert review
    a.net.responses.extend([rooms(), {"items": []}, {"items": []}])
    return (await a.api("pair/confirm", id=start["id"], review=review))["binding_id"]


def accept(a, mid="local"):
    async def respond():
        body = a.net.calls[-1][2]["json"]
        return httpx.Response(200, json=message(mid, rid=body["request_id"], time=NOW))

    a.net.responses.append(respond)


async def expand(a, bid=None, history=()):
    a.net.responses.extend([rooms(), {"items": list(history)}, {"items": list(history)}])
    if bid is None:
        await a.api("sync", sync_mode="full")
    else:
        await a.api("channels/update", id=bid, settings={"sync_mode": "full"})


async def test_pairing_lists_only_supported_ready_instances_and_rechecks_on_submit(app):
    instances = app.context.instances
    instances["测试机器人"] = NS(meta=lambda: NS(name="aiocqhttp", id="测试机器人"),
                               bot=NS(_wsr_api_clients={"123": object()}))
    instances["fs"] = NS(meta=lambda: NS(name="lark", id="fs"), appid="private-app-id")
    instances["web"] = NS(meta=lambda: NS(name="webchat", id="web"), account_id="unused")
    instances["offline"] = NS(meta=lambda: NS(name="weixin_oc", id="offline"), account_id=None)
    app.context.platform_manager = NS(get_insts=lambda: [object(), *instances.values()])
    assert (await app.api("channels"))["platforms"] == [
        {"platform_id": "wx1", "adapter": "weixin_oc"},
        {"platform_id": "wx2", "adapter": "weixin_oc"},
        {"platform_id": "测试机器人", "adapter": "aiocqhttp"},
        {"platform_id": "fs", "adapter": "lark"},
    ]
    instances["测试机器人"].bot._wsr_api_clients.clear()
    await app.api("pair/start", 409, platform_id="测试机器人")
    assert not (await app.api("channels"))["challenge"]
    app.context.platform_manager.get_insts = lambda: None
    assert (await app.api("channels"))["platforms"] == []
    assert (await app.api("pair/start", platform_id="wx1"))["command"].startswith("/dot pair ")


async def pair_and_listen(app, platform, factory):
    start = await app.api("pair/start", platform_id=platform)
    await app.p.on_private(factory(start["command"]))
    review = (await app.api("channels"))["challenge"]
    assert review["state"] == "review"
    app.opened.clear()
    app.net.responses.extend([rooms(), {"items": []}, {"items": []}, *app.startup()])
    result = await app.api("pair/confirm", id=start["id"], review=review["review"], enable_relay=True)
    assert result["relay_enabled"]
    await asyncio.wait_for(app.opened.wait(), 2)


async def test_wechat_then_onebot_live_pairing_and_bidirectional_dedup(app):
    wxid, pid = "private-test@im.wechat", "测试助手"
    app.context.instances["wx1"]._context_tokens = {wxid: "private-token"}
    app.context.instances[pid] = NS(meta=lambda: NS(name="aiocqhttp", id=pid),
                                    bot=NS(_wsr_api_clients={"123": object()}))

    def wechat(text):
        event = Event(text, mid="11", sender=wxid)
        event.message_obj.raw_message.update(item_list=[{"type": 1, "text_item": {"text": text}}])
        return event

    def onebot(text):
        return qq(text, platform=pid)

    await pair_and_listen(app, "wx1", wechat)
    await pair_and_listen(app, pid, onebot)
    assert {c["platform_id"]: c["mode"] for c in app.p.sync.channels()} == {"wx1": "direct", pid: "prefix"}
    ignored = onebot("普通消息")
    await app.p.on_private(ignored)
    assert not ignored.stopped
    for factory, text, mid in [(wechat, "微信消息", "wx-msg"), (onebot, "*dot QQ消息", "qq-msg")]:
        accept(app, mid)
        await app.p.on_private(factory(text))
        await app.p.on_private(factory(text))
    assert [opts["json"]["content"]["text"] for method, _, opts in app.net.calls if method == "POST"] == [
        "微信消息", "QQ消息"]
    app.commit(reply("answer"))
    await wait_for(lambda: len(app.context.sent) == 2)
    assert set(app.context.sent) == {(f"wx1:FriendMessage:{wxid}", "answer"), (f"{pid}:FriendMessage:456", "answer")}


@pytest.mark.parametrize("adapter", ["qq_official", "qq_official_webhook"])
async def test_official_qq_c2c(app, adapter):
    inst = NS(meta=lambda: NS(name=adapter, id="official"), appid="10101")
    app.context.instances["official"] = inst
    app.context.platform_manager = NS(get_insts=lambda: [inst])
    assert (await app.api("channels"))["platforms"] == [{"platform_id": "official", "adapter": adapter}]

    def c2c(text):
        event = Event(text, mid="opaque-id", platform="official", sender="opaque-user")
        event.message_obj.raw_message = NS(id="opaque-id", author=NS(user_openid="opaque-user"))
        return event

    await pair_and_listen(app, "official", c2c)
    for override in ({"author": NS(id="guild-user")}, {"author": NS(user_openid="other")},
                     {"group_openid": "group"}, {"id": "different"}):
        event = c2c("*dot ignored")
        vars(event.message_obj.raw_message).update(override)
        await app.p.on_private(event)
        assert not event.stopped
    ordinary = c2c("ordinary")
    await app.p.on_private(ordinary)
    assert not ordinary.stopped
    accept(app)
    await app.p.on_private(c2c("!dot hello"))
    assert app.net.calls[-1][2]["json"]["content"]["text"] == "hello"
    app.commit(reply("answer"))
    await wait_for(lambda: len(app.context.sent) == 1)
    assert app.context.sent == [("official:FriendMessage:opaque-user", "answer")]
    inst.appid = "20202"
    await app.p.on_private(c2c("*dot changed"))
    assert app.p.sync.channels()[0]["state"] == "frozen"


async def test_t02_t03_concurrent_direct_and_unprefixed_quote(app):
    await app.pair()
    await bind(app)
    await app.enable()
    accept(app)
    wx = Event("继续")
    other = qq("继续", parts=[Reply(id=2, chain=[image()])])
    await asyncio.gather(app.p.on_private(wx), app.p.on_private(other))
    assert wx.stopped and not other.stopped
    assert app.sql("SELECT platform_id FROM request_mappings").fetchall() == [("wx1",)]
    for event in [qq("*dot hello", group="g"), qq("*签到"), qq("*dotx"), qq(" *dot 继续")]:
        await app.p.on_private(event)
        assert not event.stopped
    app.context.instances["qq"].bot._wsr_api_clients["789"] = object()
    await app.api("pair/start", 409, platform_id="qq")
    app.commit(reply("answer"))
    await wait_for(lambda: len(app.context.sent) == 1)
    assert app.context.sent[0][0].startswith("wx1:")


async def test_t04_order_conflict_and_reordered_plugins(app):
    bid = await bind(app)
    await app.enable()
    seen = []

    async def dispatch(event, peers):
        for priority, name in sorted(peers, key=lambda pair: -pair[0]):
            if name == "dot":
                await app.p.on_private(event)
            else:
                seen.append(name)
            if event.stopped:
                break

    priority = app.p.on_private.priority
    assert priority == 10000
    peers = [(20000, "high"), (10000, "equal"), (priority, "dot"), (1, "low")]
    accept(app)
    await dispatch(qq("*dot 继续"), peers)
    assert seen == ["high", "equal"]
    assert app.net.calls[-1][2]["json"]["content"]["text"] == "继续"
    peers = [(priority, "dot"), (10000, "equal"), (9000, "high"), (1, "low")]
    seen.clear()
    accept(app, "second")
    await dispatch(qq("!dot   第一行\n  第二行  ", "12"), peers)
    assert not seen and app.net.calls[-1][2]["json"]["content"]["text"] == "  第一行\n  第二行  "
    for text in ("*签到", "*dotx"):
        await dispatch(qq(text), peers)
    assert seen == ["equal", "high", "low"] * 2
    await app.api("channels/update", id=bid, settings={"prefixes": ["!d"]})
    event = qq("*dot hello")
    await app.p.on_private(event)
    assert not event.stopped
    accept(app, "third")
    await app.p.on_private(qq("!d\t继续", "13"))
    assert app.sql("SELECT count(*) FROM request_mappings").fetchone() == (3,)
    for settings in ({"prefixes": [""]}, {"mode": "all"}, {"retention_days": True}, {"target": "other"}):
        await app.api("channels/update", 409, id=bid, settings=settings)


async def test_t05_t11_assistant_broadcast(app):
    await app.pair()
    await bind(app)
    await app.enable()
    accept(app)
    await app.p.on_private(Event())
    (rid,) = app.sql("SELECT request_id FROM request_mappings").fetchone()
    app.commit(
        message("local", rid=rid, time=NOW),
        message("desktop", rid=None, time=NOW),
        reply("progress", kind="progress"),
        reply("delta", status="streaming"),
        reply("approval", kind="approval", status="open"),
        reply("final"),
        reply("other"),
        reply("notice", kind="proactive"),
    )
    await wait_for(lambda: len(app.context.sent) == 8)
    for pid in ("qq", "wx1"):
        assert [v for t, v in app.context.sent if t.startswith(pid + ":")] == [
            "Dot 有待处理的请求，请到 ChatGPT 核实并操作。",
            "final",
            "other",
            "notice",
        ]


async def test_t06_policy_boundary_source_and_identical_text(app):
    wx = (await app.pair())["binding_id"]
    bid = await bind(app)
    old = message("before", rid=None, time=NOW)
    await expand(app, bid, [old])
    await app.api("channels/update", id=bid, settings={"label_self": False})
    await app.enable([old])
    accept(app)
    await app.p.on_private(Event())
    (rid,) = app.sql("SELECT request_id FROM request_mappings").fetchone()
    rows = [old, message("local", rid=rid, time=NOW), message("external", rid=None, time=NOW)]
    app.commit(*rows)
    await wait_for(lambda: len(app.context.sent) == 2)
    assert app.context.sent == [("qq:FriendMessage:456", "private-body")] * 2
    await app.api("relay", relay_enabled=False)
    await expand(app, None, rows)
    await app.enable(rows)
    accept(app, "qqmsg")
    await app.p.on_private(qq("*dot 继续"))
    (rid,) = app.sql("SELECT request_id FROM request_mappings WHERE binding_id=?", (bid,)).fetchone()
    app.commit(message("qqmsg", rid=rid, time=NOW), message("new", rid=None, time=NOW))
    await wait_for(lambda: len(app.context.sent) == 5)
    assert [v for t, v in app.context.sent if t.startswith("wx1:")] == ["[我] private-body"] * 2
    assert app.sql("SELECT count(*) FROM outbound_queue WHERE binding_id=?", (wx,)).fetchone() == (2,)


async def test_t06_t09a_overlap_recheck_conflict_nonblocking(app):
    await app.pair()
    await bind(app)
    await expand(app)
    await app.enable()
    app.net.responses.extend([httpx.ReadTimeout("lost"), {"items": []}])
    await app.p.on_private(Event())
    (rid,) = app.sql("SELECT request_id FROM request_mappings").fetchone()
    gate = asyncio.Event()

    async def lookup():
        await gate.wait()
        return httpx.Response(200, json={"items": [message("maybe", rid=rid, time=NOW)]})

    app.net.responses.append(lookup)
    app.commit(message("maybe", rid=None, time=NOW), reply("later"))
    await wait_for(lambda: len(app.context.sent) == 2)
    assert [v for _, v in app.context.sent] == ["later"] * 2
    assert (await app.api("inbox"))["reviews"] == [
        {"message_id": "maybe", "state": "review", "verification": None}
    ]
    gate.set()
    await wait_for(lambda: len(app.context.sent) == 3)
    assert app.context.sent[-1] == ("qq:FriendMessage:456", "[我] private-body")
    app.net.responses.append({"items": [message("maybe", rid=rid, time=NOW)]})
    app.commit(message("conflict", rid=rid, time=NOW), reply("after"))
    await wait_for(lambda: len(app.context.sent) == 5)
    assert (await app.api("inbox"))["reviews"] == [
        {"message_id": "conflict", "state": "conflict", "verification": "different_id"}
    ]
    assert [v for _, v in app.context.sent[-2:]] == ["after"] * 2
    assert sum(method == "POST" for method, _, _ in app.net.calls) == 1


async def test_t08_t09b_independent_catchup_and_workers(app):
    await app.pair()
    bid = await bind(app)
    await app.api(
        "channels/update", id=bid, settings={"catchup_hours": 1, "catchup_count": 1, "retention_days": 1}
    )
    gate = asyncio.Event()
    send = app.context.send_message

    async def slow(target, chain):
        if target.startswith("qq:"):
            await gate.wait()
        return await send(target, chain)

    app.context.send_message = slow
    await app.enable([reply("old", age=3601), reply("a", age=3), reply("b")])
    await wait_for(lambda: len(app.context.sent) == 3)
    app.commit(reply("c"))
    await wait_for(lambda: len(app.context.sent) == 4)
    gate.set()
    await wait_for(lambda: len(app.context.sent) == 6)
    assert [v for t, v in app.context.sent if t.startswith("qq:")] == ["b", "c"]
    assert [v for t, v in app.context.sent if t.startswith("wx1:")] == ["old", "a", "b", "c"]
    assert [i["body"] for i in (await app.api("inbox"))["items"]] == ["old", "a"]
    app.now += 86401
    app.p.sync.expire()
    assert not (await app.api("inbox"))["items"]


@pytest.mark.parametrize(
    "case", ["ok", "caption", "empty", "missing", "lost", "other", "group", "failed", "dropped"]
)
async def test_t10_qq_reference(app, case):
    await bind(app)
    await app.enable()

    async def get_msg(**kw):
        assert kw == dict(action="get_msg", message_id=9, self_id="123")
        if case == "failed":
            raise TimeoutError()
        return dict(
            message_type="group" if case == "group" else "private",
            message_id=9,
            sender={"user_id": 777 if case == "other" else 456},
            message=[{"type": "image"}],
        )

    app.context.instances["qq"].bot.call_action = get_msg
    part = Reply(id="9", sender_id="456", chain=[] if case == "empty" else [image()])
    if case == "missing":
        part.chain = [NS()]
    e = qq(
        "*dot" if case in ("ok", "lost") else "*dot 描述", parts=[] if case in ("lost", "dropped") else [part]
    )
    if case == "dropped":
        e.message_obj.raw_message["message"].append({"type": "reply", "data": {"id": "9"}})
    if case in ("ok", "caption"):
        app.net.responses.append({"id": "f"})
        accept(app)
    await app.p.on_private(e)
    assert e.stopped
    posts = [x for x in app.net.calls if x[0] == "POST"]
    if case in ("ok", "caption"):
        assert len(posts) == 2 and posts[0][1].endswith("/files")
        assert posts[1][2]["json"]["content"] == {
            "text": "描述" if case == "caption" else "",
            "attachments": [{"type": "file", "file_id": "f"}],
        }
    else:
        assert not posts and e.replies == [MISSING]


async def test_t10_t14_attach_once_expiry_and_cancel(app):
    await bind(app)
    await app.enable()
    for action in ("expire", "cancel", "send"):
        await app.p.on_private(qq("*dot attach"))
        plain = qq("ordinary")
        await app.p.on_private(plain)
        assert not plain.stopped
        if action == "expire":
            app.now += 60
        elif action == "cancel":
            await app.p.on_private(qq("*dot cancel-attach"))
        else:
            app.net.responses.append({"id": "txt"})
            accept(app)
        file = File(name="file.txt", file_="base64://YWJj")
        e = qq("", parts=[file])
        await app.p.on_private(e)
        assert e.stopped == (action == "send")
        again = qq("", "12", parts=[file])
        await app.p.on_private(again)
        assert not again.stopped
    assert app.sql("SELECT count(*) FROM request_mappings").fetchone() == (1,)
    await app.p.on_private(qq("*dot attach"))
    other = rooms()
    other["items"][0].update(id="d2", messaging_room_id="r2")
    app.net.responses.append(other)
    await app.api("switch", room_id="r2", previous_room="r", confirm=True)
    assert not app.sql("SELECT 1 FROM attachment_waits").fetchall()


async def test_t10_limits_voice_and_native_reply(app):
    await app.pair()
    await app.enable()
    inst = app.context.instances["wx1"]
    inst.max_attachment_size = 4
    e = Event("caption")
    e.message_obj.message = [image()]
    await app.p.on_private(e)
    assert "超限" in e.replies[0]
    inst.max_attachment_size = 100
    inst.allowed_mime_types = {"text/plain"}
    await app.p.on_private(e)
    assert len(e.replies) == 2 and not app.sql("SELECT * FROM request_mappings").fetchall()
    voice = Event("", "voice")
    voice.message_obj.message = [Record(text="转写")]
    accept(app)
    await app.p.on_private(voice)
    assert app.net.calls[-1][2]["json"]["content"]["text"] == "转写"
    quote = Event("继续")
    quote.message_obj.message = [Reply(id="voice", chain=[NS(text="private")])]
    accept(app, "next")
    await app.p.on_private(quote)
    payload = app.net.calls[-1][2]["json"]
    assert payload["reply_to"] == {"message_id": "local"} and payload["content"]["text"] == "继续"


@pytest.mark.parametrize("mapped", [False, True])
async def test_t10_lark_string_session_adapter_fallback(app, mapped):
    await bind(app, lark)
    await app.enable()
    accept(app)
    await app.p.on_private(lark("继续"))
    assert app.sql("SELECT sender_id,source_id FROM request_mappings").fetchone() == ("ou_00001", "om_001")
    attempts = []

    async def adapter_send(target, chain):
        assert target == "fs:FriendMessage:ou_00001"
        attempts.append(("open_id", target.split(":")[-1]))
        if mapped:
            attempts.append(("chat_id", "oc_0009"))
            return True
        raise OSError()

    app.context.send_message = adapter_send
    app.commit(reply("result"))
    await wait_for(lambda: app.states() == ["sent_called" if mapped else "uncertain"])
    assert attempts == [("open_id", "ou_00001")] + ([("chat_id", "oc_0009")] if mapped else [])


async def test_t10_outgoing_and_platform_limit(app):
    await app.pair()
    await bind(app)
    await app.enable()
    app.context.instances["qq"].max_attachment_size = 2
    row = reply("file")
    row["content"] = {"text": "", "attachments": [{"file_id": "abc", "mime_type": "text/plain", "size": 3}]}
    app.net.responses.append(
        {"id": "abc", "mime_type": "text/plain", "download_url": "https://a.oaiusercontent.com/f"}
    )

    async def fetch(url, limit):
        assert url.endswith("/f") and limit == 3
        return b"abc"

    app.net.fetch = fetch

    async def send(target, chain):
        assert target.startswith("wx1:") and chain.attachments == [(".txt", b"abc")]
        app.context.sent.append(target)
        return True

    app.context.send_message = send
    app.commit(row)
    await wait_for(lambda: sorted(app.states()) == ["manual", "sent_called"])
    assert len(app.context.sent) == 1
    assert (await app.api("inbox"))["items"][0]["platform_id"] == "qq"
    app.now += 7 * 86400
    app.p.sync.expire()
    assert not app.sql("SELECT 1 FROM outbound_queue WHERE media IS NOT NULL").fetchall()


async def test_t06_unverified_sender_skipped_without_stalling(app):
    await app.pair()
    await expand(app)
    await app.enable()
    await app.notify([message("bad", "stranger", None, NOW - 1), reply("good")])
    await wait_for(lambda: len(app.context.sent) == 1)
    assert app.context.sent[0][1] == "good"
    assert (await app.api("inbox"))["reviews"][0]["message_id"] == "bad"
    assert app.sql("SELECT body FROM room_messages WHERE message_id='bad'").fetchone() == (None,)


async def test_t03_t09a_parallel_submissions(app):
    await app.pair()
    await bind(app)
    await app.enable()
    waiting, release = asyncio.Event(), asyncio.Event()

    async def slow():
        rid = app.net.calls[-1][2]["json"]["request_id"]
        waiting.set()
        await release.wait()
        return httpx.Response(200, json=message("wxmsg", rid=rid, time=NOW))

    app.net.responses.append(slow)
    wx = asyncio.create_task(app.p.on_private(Event("same", "11")))
    await asyncio.wait_for(waiting.wait(), 1)
    accept(app, "qqmsg")
    await asyncio.wait_for(app.p.on_private(qq("*dot same")), 1)
    assert not wx.done()
    release.set()
    await wx
    assert app.sql("SELECT platform_id,message_id FROM request_mappings ORDER BY platform_id").fetchall() == [
        ("qq", "qqmsg"),
        ("wx1", "wxmsg"),
    ]


async def test_t10_metadata_only_voice_and_private_expiry(app):
    await app.pair()
    await app.enable()
    e = Event("[语音]")
    e.message_obj.raw_message["item_list"] = [{"type": 3, "voice_item": {"text": "实际转写"}}]
    accept(app)
    await app.p.on_private(e)
    assert app.net.calls[-1][2]["json"]["content"]["text"] == "实际转写"
    row = reply("meta")
    row["content"]["attachments"] = [{"file_id": "abc"}]
    app.net.responses.append({"mime_type": "text/plain", "download_url": "https://a.oaiusercontent.com/f"})

    async def fetch(url, limit):
        assert limit == 10485760
        return b"abc"

    app.net.fetch = fetch
    app.commit(row)
    await wait_for(lambda: app.states() == ["sent_called"])
    path = app.p.proxy_file.parent / "dot-media-test.txt"
    path.write_bytes(b"temporary")
    os.utime(path, (NOW, NOW))
    app.p.prune_media()
    assert path.exists()
    app.now += 601
    app.p.prune_media()
    assert not path.exists() and app.p.store.load()
