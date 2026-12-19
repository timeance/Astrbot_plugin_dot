import json
import logging
import asyncio

import httpx
import pytest
from websockets.asyncio import client

from conftest import Context, request, rooms, tokens
from dot import live, proxy
from dot.errors import ProtocolError
from dot.transport import BASE, HttpxDotTransport
from main import DotPlugin

pytestmark = pytest.mark.asyncio


async def test_proxy_reject_invalid():
    for url in (
        None,
        1,
        "http://",
        "http://x",
        "http://-bad:4",
        "http://x:0",
        "http://x:65536",
        "http://a:44/path",
        "http://x:40#secret",
        "http://a:1?url",
        "file://x:1",
        "ftp://a:3",
        "http://a:1\n",
        "http://a:%0D@host:2",
        "socks5://user:p@@x:5",
        "http://a b:2",
        "http://10.1.1.256:8",
        "https://bad\\@x:1",
        "https://[::1]oops:1",
    ):
        with pytest.raises(ValueError):
            proxy.validate(url)
    assert proxy.validate("socks5h://[::1]:1080/") == "socks5h://[::1]:1080"


@pytest.mark.parametrize("scheme", ["http", "https", "socks5", "socks5h"])
async def test_proxy_http_ws_rebuild_persistence_masking(tmp_path, config, monkeypatch, caplog, scheme):
    caplog.set_level(logging.DEBUG)
    http, ws = [], []
    original = httpx.AsyncClient.__init__

    def spy(self, **kwargs):
        http.append(kwargs["proxy"])
        original(self, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", spy)

    class Connect:
        def __init__(self, url, **opts):
            ws.append(opts["proxy"])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def send(self, cmd):
            pass

        async def recv(self):
            return "[]"

    monkeypatch.setattr(client, "connect", Connect)
    value = f"{scheme}://userSECRET:passSECRET@localhost:8899"
    display = f"{scheme}://***@localhost:8899"
    p = DotPlugin(Context(), config, root=tmp_path)
    await p.initialize()
    try:
        old = p.network
        write = p.management.dispatch
        assert (await write(request("proxy", {"proxy_url": value}), "proxy")) == (200, {"proxy_url": display})
        assert old.http.is_closed and p.network is p.store.protocol.transport and http == [None, value]
        assert (await write(request("proxy", {"proxy_url": "invalid"}), "proxy"))[0] == 409
        result = await write(request("status"), "status")
        assert result[1]["proxy_url"] == display
        diagnostics = await write(request("diagnostics"), "diagnostics")
        assert "SECRET" not in json.dumps([result, diagnostics, config]) + caplog.text
        assert not p.db.meta("proxy_url") and "proxy_url" not in config
    finally:
        await p.terminate()
    p = DotPlugin(Context(), config, root=tmp_path)
    await p.initialize()
    try:
        assert p.proxy_url == value == http[-1]
        for expected in (value, None):
            frames = live.socket_frames("wss://ws.chatgpt.com/p1/ws/user/test", "[]", proxy_url=p.proxy_url)
            assert await anext(frames) == "[]"
            await frames.aclose()
            assert ws[-1] == http[-1] == expected
            await p.set_proxy("")
        assert not proxy.read(p.proxy_file)
    finally:
        await p.terminate()


async def test_t10_signed_url_boundary(monkeypatch, caplog):
    captures = []

    async def fetch(self, req):
        captures.append(req)
        return httpx.Response(200, stream=httpx.ByteStream(b"abcd"))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fetch)
    net = HttpxDotTransport()
    try:
        for url in (
            "http://a.oaiusercontent.com/f",
            "https://evil.com/f",
            "https://127.0.0.1/f",
            "https://a.oaiusercontent.com@evil.com/f",
            "https://gchat.qpic.cn/f",
        ):
            with pytest.raises(ProtocolError):
                await net.fetch(url, 4)
        assert not captures
        with pytest.raises(ProtocolError):
            await net.fetch("https://a.oaiusercontent.com/f?sig=SECRET", 3)
        assert await net.fetch("https://gchat.qpic.cn/f?sig=SECRET", 4, qq=True) == b"abcd"
        assert len(captures) == 2 and all(
            "authorization" not in r.headers and "cookie" not in r.headers for r in captures
        )
        assert "SECRET" not in caplog.text
    finally:
        await net.aclose()


async def test_proxy_debug_trace_and_failed_swap(tmp_path, config, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    logger = logging.getLogger("httpcore.socks")
    before = list(logger.filters)

    async def transport(self, req):
        logger.debug("setup_socks5_connection.started auth=(b'userSECRET',b'passSECRET')")
        raise httpx.ConnectError("failure")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    p = DotPlugin(Context(), config, root=tmp_path)
    await p.initialize()
    try:
        await p.set_proxy("socks5://userSECRET:passSECRET@localhost:1080")
        old = p.network
        with pytest.raises(httpx.ConnectError):
            await old.request("GET", BASE + "/tbo")
        assert logger.filters == before

        def fail(path, value):
            raise PermissionError(value)

        monkeypatch.setattr(proxy, "save", fail)
        result = await p.management.dispatch(
            request("proxy", {"proxy_url": "http://x:passSECRET@localhost:80"}), "proxy"
        )
        assert result[0] == 500 and p.network is old and not old.http.is_closed
        assert proxy.read(p.proxy_file) == old.proxy_url
        assert "SECRET" not in caplog.text + str(result)
    finally:
        await p.terminate()


async def test_proxy_running_listener_replaced(tmp_path, config, monkeypatch):
    opened = asyncio.Queue()
    closed = []

    class Connect:
        def __init__(self, url, **kw):
            self.proxy = kw["proxy"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            closed.append(self.proxy)

        async def send(self, cmd):
            opened.put_nowait(self.proxy)

        async def recv(self):
            await asyncio.Event().wait()

    async def respond(self, req):
        assert req.method == "GET"
        if req.url.path.endswith("/tbo"):
            return httpx.Response(200, json=rooms())
        if req.url.path.endswith("/messages"):
            return httpx.Response(200, json={"items": []})
        assert req.url.path.endswith("/celsius/ws/user")
        return httpx.Response(200, json={"websocket_url": "wss://ws.chatgpt.com/p1/ws/user/test"})

    monkeypatch.setattr(client, "connect", Connect)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    p = DotPlugin(Context(), config, root=tmp_path)
    await p.initialize()
    try:
        await p.store.authorize(tokens(), 0, lambda: True)
        p.db.conn.execute("INSERT INTO account_bindings VALUES(1,'a','w','r','dot')")
        await p.management.relay(True)
        assert await asyncio.wait_for(opened.get(), 2) is None
        generation, old = p.generation, p.network
        value = "http://localhost:8899"
        await p.set_proxy(value)
        assert await asyncio.wait_for(opened.get(), 2) == value
        assert closed == [None] and old.http.is_closed and p.ready and p.generation != generation
    finally:
        await p.terminate()
    assert closed == [None, value]
