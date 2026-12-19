import asyncio
import json
import subprocess
import sys

import httpx
import pytest

from conftest import tokens
from dot.auth import DeviceAuth
from dot.credentials import CredentialStore
from dot.errors import (AccessChallengeError, AccountDriftError, DotError, OutcomeUnknownError,
                        ProtocolError, ReauthRequiredError, TemporarilyUnavailableError,
                        WorkspaceSuspendedError)
from dot.transport import BASE, TOKEN

pytestmark = pytest.mark.asyncio


async def test_t15_refresh_single_flight_and_os_lock(store, tmp_path, network):
    second = CredentialStore(tmp_path, store.protocol, lambda: 100)
    old = await store.authorize(tokens(), 0, lambda: True)
    network.responses.append(tokens(2))
    results = await asyncio.gather(store.refresh(old), second.refresh(old), store.refresh(old))
    assert len(network.calls) == 1 and network.calls[0][1] == TOKEN
    assert all(r.credential_version == 2 and r.refresh_token == "secret2" for r in results)
    assert await second.refresh(old) == results[0]
    with pytest.raises(ProtocolError):
        await store.authorize(tokens(3), 1, lambda: True)
    assert store.load() == results[0]
    async with store.lock.held():
        code = ("from dot.credentials import FileLock,Path;import sys;"
                "assert not FileLock(Path(sys.argv[1])).acquire()")
        subprocess.run([sys.executable, "-c", code, str(store.lock.path)], check=True)


@pytest.mark.parametrize("response,error", [
    (httpx.Response(403, text="<html>challenge</html>"), AccessChallengeError),
    (httpx.Response(403, json={"error": "unknown"}), TemporarilyUnavailableError),
    (httpx.Response(401, json={"error": "unknown"}), TemporarilyUnavailableError),
    (httpx.Response(400, json={"error": {"code": "invalid_grant"}}), ReauthRequiredError),
    (httpx.Response(403, json={"error": "workspace_suspended"}), WorkspaceSuspendedError),
    (tokens(2, "other"), AccountDriftError),
    (tokens(2, workspace="other"), AccountDriftError),
    (httpx.ConnectError("cookie=leak"), OutcomeUnknownError),
    (httpx.ReadTimeout("device_code=leak"), OutcomeUnknownError),
    ({"access_token": "not-a-token"}, ProtocolError),
])
async def test_t15_errors(store, network, response, error):
    old = await store.authorize(tokens(), 0, lambda: True)
    network.responses.append(response)
    with pytest.raises(error):
        await store.refresh(old)
    assert store.load().state == error.code
    assert store.load().refresh_token == old.refresh_token
    with pytest.raises(error):
        await store.access()
    if error is AccessChallengeError:
        with pytest.raises(error):
            await store.protocol.call("GET", BASE + "/tbo")
    assert len(network.calls) == 1


async def test_t15_interrupted_refresh_on_restart(store, tmp_path, network):
    old = await store.authorize(tokens(), 0, lambda: True)
    network.responses.append(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await store.refresh(old)
    reopened = CredentialStore(tmp_path, store.protocol)
    with pytest.raises(OutcomeUnknownError):
        await reopened.refresh(old)
    assert len(network.calls) == 1 and reopened.load().refresh_token == "secret1"


async def test_device_expire_cancel_reissue_and_authorize(store, network):
    now = [100]
    auth = DeviceAuth(store, lambda: now[0])
    start = {"user_code": "USER", "device_auth_id": "secret-device", "expires_in": 30}
    network.responses.extend([start, start, start, httpx.Response(403, json={}),
                              {"authorization_code": "one", "code_verifier": "two"}, tokens()])
    assert auth.status()["state"] == "idle"
    assert "secret-device" not in json.dumps(await auth.start())
    assert (await auth.poll()) == {"state": "pending"} and len(network.calls) == 1
    now[0] += 30
    assert await auth.poll() == {"state": "expired"} and auth._code is None
    await auth.start()
    assert auth.cancel() == {"state": "cancelled"} and not store.load()
    await auth.start()
    now[0] += 5
    assert await auth.poll() == {"state": "pending"}
    now[0] += 5
    assert await auth.poll() == {"state": "authorized"}
    assert store.load().credential_version == 1 and auth._device is None
    network.responses.append({})
    with pytest.raises(DotError):
        await auth.start()
    assert auth.status()["state"] == "failed" and store.load().state == "ready"


async def test_cancel_in_flight(store, network):
    now = [0]
    auth = DeviceAuth(store, lambda: now[0])
    gate = asyncio.Event()

    async def late():
        await gate.wait()
        return httpx.Response(200, json={"authorization_code": "one", "code_verifier": "two"})

    network.responses.extend([{"user_code": "USER", "device_auth_id": "secret"}, late])
    await auth.start()
    now[0] = 10
    task = asyncio.create_task(auth.poll())
    await asyncio.sleep(0)
    auth.cancel()
    gate.set()
    assert await task == {"state": "cancelled"} and not store.load()


async def test_challenge_survives_restart_until_manual_login(store, tmp_path, network):
    from dot.client import DotClient
    from dot.transport import Protocol

    await store.authorize(tokens(), 0, lambda: True)
    network.responses.append(httpx.Response(403, headers={"cf-mitigated": "challenge"}))
    with pytest.raises(AccessChallengeError):
        await DotClient(store).list_rooms()
    new = CredentialStore(tmp_path, Protocol(network), lambda: 100)
    with pytest.raises(AccessChallengeError):
        await DotClient(new).list_rooms()
    assert len(network.calls) == 1 and new.load().credential_version == 1
    now = [100]
    auth = DeviceAuth(new, lambda: now[0])
    network.responses.extend([{"user_code": "user", "device_auth_id": "device"},
                              {"authorization_code": "one", "code_verifier": "two"}, tokens(2)])
    await auth.start()
    assert new.protocol.blocked
    now[0] += 10
    assert await auth.poll() == {"state": "authorized"}
    assert not new.protocol.blocked and not new.challenge.exists()


async def test_t15_failed_atomic_replace_preserves_uncertainty(store, network, monkeypatch):
    import os

    old = await store.authorize(tokens(), 0, lambda: True)
    network.responses.append(tokens(2))
    replace = os.replace

    def fail_after_exchange(src, dst):
        if network.calls:
            raise PermissionError()
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_after_exchange)
        with pytest.raises(PermissionError):
            await store.refresh(old)
    assert store.load().state == "outcome_unknown"
    assert store.load().refresh_token == "secret1"
    with pytest.raises(OutcomeUnknownError):
        await store.refresh(old)
    assert len(network.calls) == 1
    assert {f.name for f in store.path.parent.iterdir()} == {"credentials.json", "refresh.lock"}
