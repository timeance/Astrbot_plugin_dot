import re
import asyncio
import logging
from contextlib import contextmanager
from typing import Protocol as TransportProtocol
from urllib.parse import urlsplit

import httpx
from .proxy import validate

from .errors import (AccessChallengeError, OutcomeUnknownError, ProtocolError,
                     ReauthRequiredError, RequestExpiredError,
                     TemporarilyUnavailableError, WorkspaceSuspendedError)

ISSUER = "https://auth.openai.com"
BASE = "https://chatgpt.com/backend-api"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
TOKEN = ISSUER + "/oauth/token"
DEVICE = ISSUER + "/api/accounts/deviceauth/"


@contextmanager
def private_traces():
    # httpcore's SOCKS debug trace includes raw proxy auth; HTTP traces can include cookies.
    owner = asyncio.current_task()

    def other_task(record):
        try:
            return asyncio.current_task() is not owner
        except RuntimeError:
            return True

    loggers = [logging.getLogger(name) for name in ("httpcore.socks", "httpcore.http11",
               "httpcore.proxy", "httpcore.connection", "httpx")]
    for logger in loggers:
        logger.addFilter(other_task)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(other_task)


class DotTransport(TransportProtocol):
    async def request(self, method: str, url: str, **kwargs) -> httpx.Response: ...
    async def fetch(self, url: str, limit: int, *, qq: bool = False) -> bytes: ...
    async def aclose(self) -> None: ...


class HttpxDotTransport:
    def __init__(self, proxy_url=""):
        self.proxy_url = validate(proxy_url)
        self.http = httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=25,
                                      proxy=self.proxy_url or None)

    async def request(self, method, url, **kwargs):
        try:
            target = urlsplit(url)
        except ValueError:
            raise ProtocolError() from None
        if (method not in ("GET", "POST") or target.query or target.fragment
                or not re.fullmatch(r"https://[a-z.]+/[a-zA-Z0-9_./~-]+", url)
                or any(x in (".", "..", "") for x in target.path.split("/")[1:])):
            raise ProtocolError()
        if url in (TOKEN, DEVICE + "usercode", DEVICE + "token"):
            if method != "POST" or "headers" in kwargs or "files" in kwargs:
                raise ProtocolError()
        elif not url.startswith(BASE + "/") or "data" in kwargs:
            raise ProtocolError()
        if kwargs.keys() - {"params", "headers", "data", "json", "files"}:
            raise ProtocolError()
        request = self.http.build_request(method, url, **kwargs)
        request.headers.pop("cookie", None)
        with private_traces():
            return await self.http.send(request)

    async def fetch(self, url, limit, *, qq=False):
        # Signed URLs never go through the authenticated or request-logging client.
        if not isinstance(url, str) or not re.fullmatch(r"https://[a-z0-9.-]+/[^#\\\s]+", url):
            raise ProtocolError()
        host = urlsplit(url).hostname
        trusted = (host in {"multimedia.nt.qq.com.cn", "gchat.qpic.cn", "c2cpicdw.qpic.cn"}
                   or host.endswith(".file.qq.com")) if qq else host.endswith(".oaiusercontent.com")
        if not trusted or not 0 < limit <= 10*1024*1024:
            raise ProtocolError()
        async with httpx.AsyncHTTPTransport(trust_env=False, proxy=self.proxy_url or None) as transport:
            req = httpx.Request("GET", url, headers={"Accept-Encoding": "identity"},
                                extensions={"timeout": httpx.Timeout(20).as_dict()})
            with private_traces():
                response = await transport.handle_async_request(req)
            try:
                if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                    raise ProtocolError()
                data = bytearray()
                async for chunk in response.aiter_raw():
                    if len(data)+len(chunk) > limit:
                        raise ProtocolError()
                    data.extend(chunk)
                return bytes(data)
            finally:
                await response.aclose()

    async def aclose(self):
        await self.http.aclose()


class Protocol:
    """One error and challenge gate shared by login, refresh and room calls."""

    def __init__(self, transport: DotTransport):
        self.transport = transport
        self.blocked = False
        self.on_challenge = None

    def challenge(self):
        self.blocked = True
        if self.on_challenge:
            self.on_challenge()
        raise AccessChallengeError()

    async def call(self, method, url, **kwargs):
        if self.blocked:
            raise AccessChallengeError()
        try:
            r = await self.transport.request(method, url, **kwargs)
        except (httpx.HTTPError, OSError, TimeoutError):
            raise (OutcomeUnknownError() if method == "POST" else TemporarilyUnavailableError()) from None
        if (r.headers.get("cf-mitigated") == "challenge"
                or "text/html" in r.headers.get("content-type", "").lower()
                or r.content.lstrip().startswith(b"<")):
            self.challenge()
        try:
            body = r.json()
        except (ValueError, UnicodeError):
            body = None
        if not isinstance(body, dict):
            raise (OutcomeUnknownError() if method == "POST" else ProtocolError())
        error = body.get("error", body.get("code") if not r.is_success else None)
        if isinstance(error, dict):
            error = error.get("code") or error.get("type")
        if error in ("challenge_required", "access_challenge", "captcha_required"):
            self.challenge()
        if error in ("workspace_suspended", "workspace_deactivated", "account_deactivated"):
            raise WorkspaceSuspendedError()
        if error in ("invalid_grant", "refresh_token_expired", "refresh_token_reused",
                     "refresh_token_invalidated", "invalid_token"):
            raise ReauthRequiredError()
        if error in ("expired_token", "request_expired") or r.status_code == 410:
            raise RequestExpiredError()
        if url == DEVICE + "token" and r.status_code in (403, 404) and error in (None, "authorization_pending"):
            return None
        if not r.is_success or "error" in body:
            if method == "POST" and (r.status_code >= 500 or r.is_success):
                raise OutcomeUnknownError()
            raise TemporarilyUnavailableError()
        return body
