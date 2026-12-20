import asyncio
import inspect
import json
import sqlite3
from pathlib import Path

import pytest
import pytest_asyncio
import yaml

import main
from conftest import Context, Network, message, request, rooms, tokens
from dot.errors import ProtocolError
from dot.transport import HttpxDotTransport
from storage.db import Database
from web.auth import PREFIXES

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def plugin(tmp_path, config, network):
    p = main.DotPlugin(Context(), config, root=tmp_path, network=network)
    await p.initialize()
    yield p
    await p.terminate()


async def test_import_metadata_and_native_lifecycle(config, tmp_path):
    assert "__del__" not in vars(main.DotPlugin)
    for name in ("initialize", "terminate"):
        assert inspect.iscoroutinefunction(vars(main.DotPlugin)[name])
    schema = json.loads(Path("_conf_schema.json").read_bytes())
    assert list(schema) == ["relay_enabled"] and schema["relay_enabled"]["default"] is False
    assert yaml.safe_load(Path("metadata.yaml").read_bytes())["views"][0]["name"] == "dot"
    page = Path("views/dot/index.html").read_text(encoding="utf8")
    assert "AstrBotPluginView" in page and "innerHTML" not in page and "window.open" not in page
    p = main.DotPlugin(Context(), config, root=tmp_path)
    await p.initialize()
    assert isinstance(p.network, HttpxDotTransport) and not p.tasks
    assert set(p.context.routes) == {"/astrbot_plugin_dot/" + s for s in main.api.ROUTES}
    assert (await p.management.dispatch(request("rooms", {}), "rooms"))[1]["error"] == "reauth_required"
    await p.terminate()
    assert p.network.http.is_closed and not p.accepting
    with pytest.raises(sqlite3.ProgrammingError):
        p.db.binding()


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_t01_both_registered_routes(plugin, monkeypatch, prefix):
    monkeypatch.setattr(main, "json_response", lambda data, **kw: (200, data), raising=False)
    monkeypatch.setattr(main, "error_response", lambda error, status_code: (status_code, error), raising=False)
    for endpoint in main.api.ROUTES:
        handler = plugin.context.routes["/astrbot_plugin_dot/" + endpoint]
        for user in (None, "", " ", "api_key:plugin", "api_key:root", "someone"):
            req = request(endpoint, user=user, prefix=prefix)
            monkeypatch.setattr(main, "request", req, raising=False)
            assert (await handler())[0] == 403
        req = request(endpoint, prefix=prefix)
        monkeypatch.setattr(main, "request", req)
        assert (await handler())[0] == (200 if main.api.ROUTES[endpoint] == "GET" else 405)
    for case in ("foreign", "missing", "scheme", "site", "type", "plugin", "path"):
        req = request("device/start", {}, prefix=prefix)
        if case == "foreign":
            req.headers["Origin"] = "http://evil.example"
        elif case == "missing":
            req.headers.pop("Origin")
        elif case == "scheme":
            req.headers["Origin"] = "https://localhost:6185"
        elif case == "site":
            req.headers["Sec-Fetch-Site"] = "cross-site"
        elif case == "type":
            req.content_type = "text/plain"
        elif case == "plugin":
            req.plugin_name = "other"
        else:
            req.path = "/unverified"
        assert (await plugin.management.dispatch(req, "device/start"))[0] in (403, 415)
    assert not plugin.network.calls
    plugin.network.responses.append({"user_code": "VISIBLE", "device_auth_id": "HIDDEN"})
    code, result = await plugin.management.dispatch(request("device/start", {}, prefix=prefix), "device/start")
    assert code == 200 and "HIDDEN" not in json.dumps(result)
    assert (await plugin.management.dispatch(request("device/cancel", {}, prefix=prefix), "device/cancel"))[1] == {"state": "cancelled"}
    assert not plugin.enabled and not plugin.db.binding()

    # Reverse-proxied HTTPS Dashboard writes succeed with X-Forwarded-* or explicit same-origin Bearer
    proxied = request("device/cancel", {}, prefix=prefix)
    proxied.headers.update({"Host": "127.0.0.1:6185", "X-Forwarded-Proto": "https",
                            "X-Forwarded-Host": "bot.example.com", "Origin": "https://bot.example.com"})
    assert (await plugin.management.dispatch(proxied, "device/cancel"))[0] == 200
    bare_proxy = request("device/cancel", {}, prefix=prefix)
    bare_proxy.headers.update({"Host": "127.0.0.1:6185", "Origin": "https://bot.example.com",
                               "Referer": "https://bot.example.com/extensions",
                               "Sec-Fetch-Site": "same-origin", "Authorization": "Bearer jwt-token"})
    assert (await plugin.management.dispatch(bare_proxy, "device/cancel"))[0] == 200
    # Cross-site or null origin is still rejected even with Bearer Authorization
    for bad_headers in (
        {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example", "Authorization": "Bearer jwt-token"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "null", "Authorization": "Bearer jwt-token"},
    ):
        bad = request("device/cancel", {}, prefix=prefix)
        bad.headers.update(bad_headers)
        assert (await plugin.management.dispatch(bad, "device/cancel"))[0] == 403


@pytest.mark.parametrize("prefix", PREFIXES)
async def test_t01_config_commit_conflict_exception(plugin, config, prefix):
    req = request("relay", {"relay_enabled": False}, prefix=prefix)
    assert await plugin.management.dispatch(req, "relay") == (200, {"relay_enabled": False})
    assert json.loads(config.config_path.read_bytes()) == {"relay_enabled": False}
    config.config_path.write_text('{"relay_enabled":true}')
    config.saved = False
    status, result = await plugin.management.dispatch(req, "relay")
    assert status == 409 and plugin.enabled and config["relay_enabled"] and result["relay_enabled"]
    config.saved = OSError("secret")
    status, result = await plugin.management.dispatch(req, "relay")
    assert status == 500 and not plugin.enabled and "secret" not in str(result)


async def test_t15_diagnostics_and_room_scope(plugin, network, caplog):
    await plugin.store.authorize(tokens(), 0, lambda: True)
    network.responses.extend([rooms(), rooms(), rooms()])
    send = plugin.management.dispatch
    assert (await send(request("rooms", {}), "rooms"))[1]["rooms"][0]["id"] == "r"
    assert (await send(request("select", {"room_id": "other"}), "select"))[0] == 409
    assert not plugin.db.binding()
    assert (await send(request("select", {"room_id": "r"}), "select"))[0] == 200
    assert plugin.db.binding() == ("a", "w", "r", "dot")
    private = "token device_code cookie private-body qr-code 二维码 ?secret=1"
    network.responses.append(OSError(private))
    assert (await send(request("rooms", {}), "rooms"))[0] == 409
    plugin.record(private)
    plugin.db.conn.execute("INSERT INTO diagnostic_events(code) VALUES(?)", (private,))
    status, result = await send(request("diagnostics"), "diagnostics")
    assert status == 200 and result["events"][0]["code"] == "temporarily_unavailable"
    for secret in private.split() + ["secret1", "signature1"]:
        assert secret not in json.dumps(result, ensure_ascii=False) + caplog.text


async def test_reload_fences_and_close_order(tmp_path, config):
    config["relay_enabled"] = True
    active = set()
    entered = asyncio.Event()

    async def frames(url, command):
        active.add(asyncio.current_task())
        entered.set()
        try:
            await asyncio.Event().wait()
            yield "[]"
        finally:
            active.remove(asyncio.current_task())

    p = main.DotPlugin(Context(), config, root=tmp_path, network=Network(), frames=frames)
    await p.initialize()
    await p.store.authorize(tokens(), 0, lambda: True)
    p.db.conn.execute("INSERT INTO account_bindings VALUES(1,'a','w','r','dot')")
    p.network.responses.extend([rooms(), {"items": []}, {"items": [message()]},
                                {"websocket_url": "wss://ws.chatgpt.com/p1/ws/user/u"}])
    p.resume()
    for _ in range(3):
        await asyncio.wait_for(entered.wait(), 2)
        entered.clear()
        assert len(active) == 1
        other = main.DotPlugin(Context(), config, root=tmp_path, network=Network(), frames=frames)
        await other.initialize()
        assert not other.generation and other.waiter and not other.network.calls
        old, generation = p.client, p.generation
        await p.terminate()
        assert not active and p.network.closed and not p.lease
        with pytest.raises(ProtocolError):
            p.check(generation)
        p.store.clock = lambda: 10**12
        with pytest.raises(ProtocolError):
            await old.submit("stale", "stale-id")
        assert not any(call[0] == "POST" for call in p.network.calls)
        assert other.db.conn.execute("SELECT COUNT(*) FROM room_messages").fetchone() == (1,)
        other.network.responses.extend([rooms(), {"items": [message()]},
                                        {"websocket_url": "wss://ws.chatgpt.com/p1/ws/user/u"}])
        await asyncio.wait_for(entered.wait(), 2)
        assert generation != other.generation
        p = other
    await asyncio.wait_for(entered.wait(), 2)
    await p.terminate()
    assert not active


async def test_migration_wal_and_rollback(tmp_path):
    path = tmp_path / "test.sqlite"
    db = Database(path)
    assert db.conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    with pytest.raises(ValueError):
        with db.transaction() as conn:
            conn.execute("INSERT INTO kv_meta VALUES('x','1')")
            raise ValueError()
    db.close()
    db = Database(path)
    assert not db.conn.execute("SELECT * FROM kv_meta").fetchall()
    assert db.conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall() == [(1,), (2,), (3,), (4,)]
    db.close()


async def test_theme_is_validated_and_restored(plugin):
    send = plugin.management.dispatch
    assert (await send(request("status"), "status"))[1]["theme"] == "host"
    for mode in ("light", "dark", "host"):
        assert (await send(request("theme", {"theme": mode}), "theme"))[0] == 200
        assert (await send(request("theme", {"theme": "unknown"}), "theme"))[0] == 409
        assert (await send(request("theme", {"theme": "dark"}, "other"), "theme"))[0] == 403
        assert (await send(request("status"), "status"))[1]["theme"] == mode


def primary_responses():
    return [{"items": []},
            {"selection": {"available": True, "thread_id": "t", "aeon_id": "dot", "messaging_room_id": "r"}},
            {"status": "active", "id": "dot", "active_root_thread_id": "t", "messaging_room_id": "r",
             "display_name": "Primary"},
            {"type": "DM", "app_source": "chatgpt:messaging", "id": "r", "aeon_id": "dot",
             "members": [{"account_user_id": "me"}, {"account_user_id": "bot", "aeon_id": "dot"}]}]


async def test_empty_list_primary_requires_confirmation_and_revalidation(plugin, network):
    await plugin.store.authorize(tokens(), 0, lambda: True)
    send = plugin.management.dispatch
    plugin.login.state = "authorized"
    network.responses.extend(primary_responses())
    status, result = await send(request("device/poll", {}), "device/poll")
    assert status == 200 and result["discovery"]["primary"] and not plugin.db.binding()
    assert result["rooms"] == [{"id": "r", "name": "Primary"}]
    assert [url.split("/backend-api")[1] for _, url, _ in network.calls] == [
        "/tbo", "/tbo/primary", "/tbo/by-thread/t", "/messaging/rooms/r"]
    bad = primary_responses()
    bad[-1]["members"][1]["aeon_id"] = "other"
    network.responses.extend(bad)
    assert (await send(request("select", {"room_id": "r"}), "select"))[0] == 409
    assert not plugin.db.binding()
    network.responses.extend(primary_responses())
    assert (await send(request("select", {"room_id": "r"}), "select"))[0] == 200
    assert plugin.db.binding() == ("a", "w", "r", "dot")


async def test_login_skips_bad_rows_but_never_guesses_or_swallows_errors(plugin, network):
    await plugin.store.authorize(tokens(), 0, lambda: True)
    plugin.login.state = "authorized"
    send = plugin.management.dispatch
    row = rooms()["items"][0]
    network.responses.extend([
        {"items": [row, dict(row, id="other", messaging_room_id="r2")]},
        {"items": [None, {"id": "hidden"}, {"messaging_room_id": "bad"}, row]},
        {"items": [row], "has_more": True},
        {"items": [row, {"workspace_id": "wrong"}]},
        OSError("private-body"), {"items": []}, {"selection": None}])
    for count in (2, 1, 1):
        _, result = await send(request("device/poll", {}), "device/poll")
        assert len(result["rooms"]) == count and not plugin.db.binding()
        if result["discovery"]["total"] == 4:
            assert result["discovery"]["invalid"] == 2 and result["discovery"]["missing_room"] == 1
    for error in ("account_drift", "temporarily_unavailable"):
        assert (await send(request("device/poll", {}), "device/poll"))[1] == {
            "state": "authorized", "room_error": error}
        assert (await send(request("diagnostics"), "diagnostics"))[1]["events"][0]["code"] == error
    assert (await send(request("rooms", {}), "rooms"))[1]["rooms"] == []
    assert not plugin.db.binding()


async def test_webui_login_select_enable_disable(plugin, network, config):
    now = [10]
    plugin.login.clock = lambda: now[0]
    connected = asyncio.Event()

    async def frames(url, command):
        connected.set()
        await asyncio.Event().wait()
        yield "[]"

    plugin.frames = frames
    network.responses.extend([{"user_code": "SHORT", "device_auth_id": "hidden"},
                              {"authorization_code": "a", "code_verifier": "b"}, tokens(),
                              rooms(), rooms(), rooms(), {"items": []}, {"items": []},
                              {"websocket_url": "wss://ws.chatgpt.com/p1/ws/user/u"}])

    async def post(path, **data):
        status, result = await plugin.management.dispatch(request(path, data), path)
        assert status == 200
        return result

    assert (await post("device/start"))["user_code"] == "SHORT"
    now[0] += 10
    assert (await post("device/poll"))["state"] == "authorized"
    assert not plugin.enabled and plugin.db.binding() == ("a", "w", "r", "dot")
    await post("select", room_id="r")
    assert not plugin.tasks
    await post("relay", relay_enabled=True)
    await asyncio.wait_for(connected.wait(), 2)
    assert plugin.generation and json.loads(config.config_path.read_bytes()) == {"relay_enabled": True}
    await post("relay", relay_enabled=False)
    assert not plugin.generation and not plugin.lease and not plugin.enabled
    assert not network.responses
