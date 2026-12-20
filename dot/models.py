import re
from dataclasses import dataclass, field

from .errors import ProtocolError


def ident(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._~-]{0,199}", value):
        raise ProtocolError()
    return value


@dataclass(frozen=True)
class Account:
    account_id: str
    workspace_id: str
    user_id: str | None = None


@dataclass(frozen=True)
class RoomMember:
    user_id: str
    is_dot: bool


@dataclass(frozen=True)
class DotRoom:
    account: Account
    dot_id: str
    room_id: str
    name: str
    members: tuple[RoomMember, ...]


@dataclass(frozen=True)
class DotAttachment:
    file_id: str
    mime: str | None
    size: int | None

    def validate(self, limit=10 * 1024 * 1024, allowed=None):
        ident(self.file_id)
        types = {"image/png", "image/jpeg", "text/plain", "application/pdf"}
        if (type(self.size) is not int or not 0 < self.size <= min(limit, 10 * 1024 * 1024)
                or not isinstance(self.mime, str) or self.mime not in types
                or (allowed is not None and self.mime not in allowed)):
            raise ProtocolError()
        return self


@dataclass(frozen=True)
class DotInteraction:
    room_id: str
    message_id: str
    payload: dict = field(repr=False)


@dataclass(frozen=True)
class DotMessage:
    message_id: str
    sender: RoomMember
    text: str = field(repr=False)
    request_id: str | None = None
    status: str = ""
    attachments: tuple[DotAttachment, ...] = ()
    created: float | None = None
    kind: str = "message"
    expires: float | None = None
    form: object | None = field(default=None, repr=False)
    fingerprint: str | None = field(default=None, repr=False)
    selection: tuple | None = None


@dataclass(frozen=True)
class SyncCursor:
    room_id: str
    message_id: str | None = None


@dataclass(frozen=True)
class SubmitResult:
    request_id: str
    message_id: str
