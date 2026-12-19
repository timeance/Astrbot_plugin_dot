import asyncio
import json

import httpx
import pytest

from conftest import message, rooms, tokens
from dot.client import DotClient, parse_message, parse_room
from dot.errors import AccountDriftError, OutcomeUnknownError, ProtocolError
from dot.live import DotLive, TOPIC
from dot.models import DotAttachment, SyncCursor
from dot.transport import BASE, HttpxDotTransport, TOKEN

pytestmark = pytest.mark.asyncio


async def selected(store, network):
    await store.authorize(tokens(), 0, lambda: True)
    network.responses.append(rooms())
    client = DotClient(store)
    await client.select("r")
    return client


async def test_members_not_role_and_identity(store, network):
    client = await selected(store, network)
    room = client.bound()
    assert parse_message(room, message(sender="bot")).sender.is_dot
    assert not parse_message(room, dict(message(), role="assistant")).sender.is_dot
    for row in (message(sender="stranger"), dict(message(), room_id="other")):
        with pytest.raises(ProtocolError):
            parse_message(room, row)
    bad = rooms()["items"][0]
    bad["messaging_room_preview"]["members"].append({"account_user_id": "third"})
    with pytest.raises(ProtocolError):
        parse_room(room.account, bad)
    network.responses.append(dict(rooms(), workspace_id="drift"))
    with pytest.raises(AccountDriftError):
        await client.list_rooms()


async def test_submit_and_readonly_lookup(store, network):
    client = await selected(store, network)
    network.responses.extend([message(), httpx.ReadTimeout("lost"), {"items": [message()]},
                              {"items": []}, {"items": [message(), message("m2", time=2)]}])
    result = await client.submit("private-body", "req", [DotAttachment("f", "image/png", 20)], "parent")
    assert result.message_id == "m"
    method, url, options = network.calls[-1]
    assert method == "POST" and url == BASE + "/messaging/rooms/r/messages"
    body = options["json"]
    assert body["request_id"] == body["idempotency_token"] == "req"
    assert body["reply_to"] == {"message_id": "parent"}
    assert body["content"]["attachments"] == [{"type": "file", "file_id": "f"}]
    with pytest.raises(OutcomeUnknownError):
        await client.submit("lost", "req2")
    assert (await client.lookup_by_request_id("req")).message_id == "m"
    assert await client.lookup_by_request_id("req2") is None
    with pytest.raises(ProtocolError):
        await client.lookup_by_request_id("req")
    assert [x[0] for x in network.calls[3:]] == ["GET"] * 3


async def test_incremental_pagination_and_gap(store, network):
    client = await selected(store, network)
    network.responses.extend([{"items": [message("c", time=3), message("b", time=2)], "has_more": True},
                              {"items": [message("a")]}, {"items": []}])
    assert [m.message_id for m in await client.incremental(SyncCursor("r", "a"))] == ["b", "c"]
    assert network.calls[-1][2]["params"]["before"] == "b"
    with pytest.raises(ProtocolError):
        await client.incremental(SyncCursor("r", "missing"))


async def test_live_reconnect_reconciles_and_filters(store, network):
    client = await selected(store, network)
    ws = {"websocket_url": "wss://ws.chatgpt.com/p0/ws/user/u?secret=hidden"}
    network.responses.extend([ws, {"items": [message("a")]}, ws,
                              {"items": [message("a"), message("b", time=2)]}])
    commits = []

    async def frames(url, command):
        assert json.loads(command)[1]["command"]["topic_id"] == TOPIC
        yield json.dumps([{"type": "message", "topic_id": TOPIC,
                           "payload": {"payload": {"room_id": "other"}}}])
        yield json.dumps([{"id": 2, "reply": {"type": "subscribe", "topic_id": TOPIC}}])

    async def sleep(delay):
        if len(commits) == 2:
            raise asyncio.CancelledError()

    def commit(cursor, updates):
        commits.append([m.message_id for m in updates])
        return SyncCursor("r", updates[-1].message_id)

    with pytest.raises(asyncio.CancelledError):
        await DotLive(client, frames, sleep).listen(SyncCursor("r"), commit)
    assert commits == [["a"], ["b"]]
    network.responses.append({"websocket_url": "wss://ws.chatgpt.com.evil/p1/ws/user/u"})
    with pytest.raises(ProtocolError):
        await DotLive(client, frames, sleep).listen(SyncCursor("r"), commit)


async def test_attachment_limits_before_submission(store, network):
    client = await selected(store, network)
    for file in (DotAttachment("f", "image/png", 0), DotAttachment("f", "image/png", 10485761),
                 DotAttachment("f", "text/html", 1), DotAttachment("../escape", "image/png", 1)):
        with pytest.raises(ProtocolError):
            await client.submit("unsafe", "id", [file])
    with pytest.raises(ProtocolError):
        DotAttachment("f", "image/png", 8).validate(limit=7)
    with pytest.raises(ProtocolError):
        DotAttachment("f", "image/png", 8).validate(allowed={"text/plain"})
    assert len(network.calls) == 1


async def test_native_transport_host_cookie_redirect_boundary(monkeypatch):
    captured = []

    async def mock(self, request):
        captured.append(request)
        return httpx.Response(302, headers={"Location": "https://other.invalid/"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", mock)
    network = HttpxDotTransport()
    try:
        for url in ("http://chatgpt.com/backend-api/tbo", BASE + "/../escape",
                    "https://chatgpt.com@other.invalid/backend-api/tbo",
                    "https://127.0.0.1/backend-api/x", BASE + "/tbo?token=x", BASE + "/x%2fy"):
            with pytest.raises(ProtocolError):
                await network.request("GET", url)
        with pytest.raises(ProtocolError):
            await network.request("POST", TOKEN, headers={"Authorization": "secret"})
        network.http.cookies.set("cookie", "secret")
        assert (await network.request("GET", BASE + "/tbo")).status_code == 302
        assert len(captured) == 1 and "cookie" not in captured[0].headers
    finally:
        await network.aclose()


async def test_structured_boundary_no_retry(store, network):
    client = await selected(store, network)
    network.responses.extend([{"request_fingerprint": "synthetic"}, httpx.ReadTimeout("lost")])
    item = await client.interaction("mid")
    with pytest.raises(OutcomeUnknownError):
        await client.submit_interaction(item, {"action": "decline"})
    assert network.calls[-1][1].endswith("/messages/mid/elicitation/response")
    assert network.calls[-1][2]["json"]["request_fingerprint"] == "synthetic"
    assert len(network.calls) == 3
