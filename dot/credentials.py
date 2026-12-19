import asyncio
import base64
import csv
import json
import math
import os
import subprocess
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .errors import (ERRORS, AccountDriftError, DotError, OutcomeUnknownError,
                     ProtocolError, ReauthRequiredError)
from .models import Account, ident
from .transport import CLIENT_ID, TOKEN


class FileLock:
    def __init__(self, path):
        self.path = path
        self.handle = None

    def acquire(self):
        if self.handle is not None:
            return False
        handle = self.path.open("a+b")
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            if exc.errno in (11, 13, 36):
                return False
            raise
        self.handle = handle
        return True

    def release(self):
        if self.handle:
            self.handle.close()
            self.handle = None

    @asynccontextmanager
    async def held(self):
        while not self.acquire():
            await asyncio.sleep(.025)
        try:
            yield
        finally:
            self.release()


def private_directory(path):
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise PermissionError()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "nt":
        system = Path(os.environ["SystemRoot"]) / "System32"
        raw = subprocess.check_output([system / "whoami.exe", "/user", "/fo", "csv", "/nh"])
        sid = next(csv.reader(raw.decode("ascii", "replace").splitlines()))[1]
        subprocess.run([system / "icacls.exe", path, "/inheritance:r", "/grant:r",
                        f"*{sid}:(OI)(CI)F"], check=True, capture_output=True)
    else:
        path.chmod(0o700)


@dataclass(frozen=True)
class Credential:
    account: Account
    credential_version: int
    expires: float
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    state: str = "ready"

    def usable(self):
        if self.state != "ready":
            raise ERRORS.get(self.state, OutcomeUnknownError)()
        return self


def decode_tokens(body, version, now):
    access, refresh = body.get("access_token"), body.get("refresh_token")
    if not all(isinstance(s, str) and s.isascii() and s.isprintable() and s.strip()
               for s in (access, refresh)):
        raise ProtocolError()
    try:
        segment = access.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
        auth = claims["https://api.openai.com/auth"]
        aid = ident(auth["chatgpt_account_id"])
        user = auth.get("chatgpt_user_id")
        account = Account(aid, ident(auth.get("workspace_id", aid)), ident(user) if user else None)
        expiry = claims.get("exp", now + body.get("expires_in", 3600))
        if type(expiry) not in (int, float) or not math.isfinite(expiry) or expiry <= now:
            raise ProtocolError()
        return Credential(account, version, expiry, access, refresh)
    except (ValueError, IndexError, KeyError, TypeError, AttributeError, OverflowError):
        raise ProtocolError() from None


class CredentialStore:
    def __init__(self, root, protocol, clock=time.time):
        directory = Path(root) / "private"
        private_directory(directory)
        self.path = directory / "credentials.json"
        self.lock = FileLock(directory / "refresh.lock")
        self.protocol, self.clock = protocol, clock
        self.challenge = directory / "challenge.pause"
        self.protocol.blocked = self.challenge.exists()
        self.protocol.on_challenge = self.mark_challenge

    def mark_challenge(self):
        self.challenge.touch(mode=0o600)

    def load(self):
        if self.path.is_symlink():
            raise PermissionError()
        try:
            data = json.loads(self.path.read_bytes())
            return Credential(account=Account(**data.pop("account")), **data)
        except FileNotFoundError:
            return None
        except (TypeError, ValueError, AttributeError, KeyError):
            raise ProtocolError() from None

    def _save(self, record):
        fd, name = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(asdict(record), stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            if os.name != "nt":
                directory = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            Path(name).unlink(missing_ok=True)

    async def authorize(self, body, expected_version, valid):
        async with self.lock.held():
            old = self.load()
            if (old.credential_version if old else 0) != expected_version or not valid():
                raise ProtocolError()
            new = decode_tokens(body, expected_version + 1, self.clock())
            if old and old.account != new.account:
                raise AccountDriftError()
            self._save(new)
            self.challenge.unlink(missing_ok=True)
            self.protocol.blocked = False
            return new

    async def pause_version(self, record, reason):
        async with self.lock.held():
            if self.load() == record:
                self._save(replace(record, state=reason.code))

    async def access(self, account=None):
        if self.challenge.exists():
            self.protocol.blocked = True
            raise ERRORS["access_challenge"]()
        current = self.load()
        if not current:
            raise ReauthRequiredError()
        if account and current.account != account:
            raise AccountDriftError()
        if current.state == "outcome_unknown" or current.expires <= self.clock() + 60:
            return await self.refresh(current)
        return current.usable()

    async def refresh(self, snapshot):
        async with self.lock.held():
            old = self.load()
            if not old or old.account != snapshot.account:
                raise AccountDriftError()
            old.usable()
            if old.credential_version != snapshot.credential_version:
                return old
            # A crash or cancellation after this point must not replay the grant.
            self._save(replace(old, state="outcome_unknown"))
            try:
                body = await self.protocol.call("POST", TOKEN, data={
                    "grant_type": "refresh_token", "client_id": CLIENT_ID,
                    "refresh_token": old.refresh_token})
                new = decode_tokens(body, old.credential_version + 1, self.clock())
                if new.account != old.account:
                    raise AccountDriftError()
                if new.refresh_token == old.refresh_token:
                    raise OutcomeUnknownError()
            except DotError as exc:
                self._save(replace(old, state=exc.code))
                raise
            self._save(new)
            return new
