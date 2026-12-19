import asyncio
import base64
import json
import socket
from collections import deque
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from dot.credentials import CredentialStore
from dot.transport import Protocol


@pytest_asyncio.fixture(autouse=True)
async def offline(monkeypatch):
    attempts = []

    def reject(*args, **kwargs):
        attempts.append(True)
        pytest.fail("external network attempt")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, reject)
    monkeypatch.setattr(socket, "getaddrinfo", reject)
    monkeypatch.setattr(socket, "create_connection", reject)
    monkeypatch.setattr(asyncio.BaseEventLoop, "create_connection", reject)
    yield
    assert not attempts


class Network:
    def __init__(self):
        self.responses = deque()
        self.calls = []
        self.closed = False

    async def request(self, method, url, **options):
        assert not self.closed
        self.calls.append((method, url, options))
        await asyncio.sleep(0)
        result = self.responses.popleft()
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return await result()
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json=result)

    async def aclose(self):
        self.closed = True


def tokens(n=1, account="a", workspace="w"):
    claims = {"https://api.openai.com/auth": {"chatgpt_account_id": account,
              "workspace_id": workspace, "chatgpt_user_id": "me"}}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return {"access_token": f"private.{payload}.signature{n}", "refresh_token": f"secret{n}"}


def rooms():
    return {"items": [{"id": "dot", "messaging_room_id": "r", "messaging_room_preview": {
        "members": [{"account_user_id": "me"}, {"account_user_id": "bot", "aeon_id": "agent"}]}}]}


def message(mid="m", sender="me", rid="req", time=1):
    return {"id": mid, "account_user_id": sender, "role": "user", "request_id": rid,
            "content": {"text": "private-body"}, "created_at": time}


class Config(dict):
    saved = True

    async def save_config_async(self):
        if isinstance(self.saved, Exception):
            raise self.saved
        if self.saved:
            self.config_path.write_text(json.dumps(self))
        return self.saved


class Context:
    def __init__(self):
        self.routes = {}

    def register_web_api(self, path, handler, methods, desc):
        self.routes[path] = handler

    def get_config(self):
        return {"dashboard": {"username": "admin"}}


def request(endpoint, body=None, user="admin", prefix="/api/v1/plugins/extensions/"):
    async def read(default):
        return body
    return SimpleNamespace(username=user, path=prefix + "astrbot_plugin_dot/" + endpoint,
                           plugin_name="astrbot_plugin_dot", json=read,
                           method="GET" if body is None else "POST",
                           headers={"Host": "localhost:6185", "Origin": "http://localhost:6185"},
                           content_type="application/json")


@pytest.fixture
def network():
    return Network()


@pytest.fixture
def store(tmp_path, network):
    return CredentialStore(tmp_path, Protocol(network), lambda: 100)


@pytest.fixture
def config(tmp_path):
    c = Config(relay_enabled=False)
    c.config_path = tmp_path / "config.json"
    return c
