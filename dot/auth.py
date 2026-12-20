import asyncio
import time

from .errors import ProtocolError, RequestExpiredError
from .transport import CLIENT_ID, DEVICE, ISSUER, TOKEN, Protocol


class DeviceAuth:
    def __init__(self, store, clock=time.time):
        self.store, self.clock = store, clock
        self.lock = asyncio.Lock()
        self.epoch = 0
        self._finish("idle")

    def _finish(self, state):
        self.epoch += 1
        self.state = state
        self._device = self._code = None

    def status(self):
        if self.state == "pending" and self.clock() >= self.deadline:
            self._finish("expired")
        return {"state": self.state}

    def cancel(self):
        self._finish("cancelled")
        return self.status()

    async def start(self):
        async with self.lock:
            self._finish("failed")
            epoch = self.epoch
            current = self.store.load()
            self.version = current.credential_version if current else 0
            # Only an explicit Dashboard login may start a fresh authorization
            # while the old business session remains frozen.
            self.flow = Protocol(self.store.protocol.transport)
            self.flow.on_challenge = self.store.protocol.challenge
            body = await self.flow.call("POST", DEVICE + "usercode", json={"client_id": CLIENT_ID})
            if epoch != self.epoch:
                return self.status()
            code, device = body.get("user_code"), body.get("device_auth_id")
            if not all(isinstance(v, str) and v.strip() for v in (code, device)):
                raise ProtocolError()
            try:
                self.interval = max(3, int(body.get("interval", 5)))
                ttl = min(900, int(body.get("expires_in", 900)))
            except (TypeError, ValueError, OverflowError):
                raise ProtocolError() from None
            if ttl <= 0:
                self._finish("expired")
                return self.status()
            self.deadline = self.clock() + ttl
            self.next_poll = self.clock() + self.interval
            self._code, self._device, self.state = code, device, "pending"
            return {**self.status(), "user_code": code, "expires_in": ttl,
                    "verification_url": ISSUER + "/codex/device"}

    async def poll(self):
        async with self.lock:
            epoch = self.epoch

            def valid():
                return self.status()["state"] == "pending" and epoch == self.epoch

            if not valid() or self.clock() < self.next_poll:
                return self.status()
            self.next_poll = self.clock() + self.interval
            try:
                body = await self.flow.call("POST", DEVICE + "token", json={
                    "device_auth_id": self._device, "user_code": self._code})
                if body is None or not valid():
                    return self.status()
                if not all(isinstance(body.get(k), str) and body[k]
                           for k in ("authorization_code", "code_verifier")):
                    raise ProtocolError()
                tokens = await self.flow.call("POST", TOKEN, data={
                    "grant_type": "authorization_code", "client_id": CLIENT_ID,
                    "redirect_uri": ISSUER + "/deviceauth/callback",
                    "code": body["authorization_code"], "code_verifier": body["code_verifier"]})
                if valid():
                    await self.store.authorize(tokens, self.version, valid)
                    self._finish("authorized")
            except RequestExpiredError:
                if valid():
                    self._finish("expired")
            except BaseException:
                if valid():
                    self._finish("failed")
                raise
            return self.status()
