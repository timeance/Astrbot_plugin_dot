import asyncio
import json
import logging
import re

from .errors import AccessChallengeError, ProtocolError, TemporarilyUnavailableError
from .client import objects
from .proxy import validate

TOPIC = "calpico-chatgpt-messaging"


async def socket_frames(url, command, *, proxy_url=""):
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus, WebSocketException

    class Direct(connect):
        def process_redirect(self, exc):
            return exc

    logger = logging.Logger("dot.private", logging.CRITICAL + 1)
    try:
        async with Direct(url, proxy=validate(proxy_url) or None, logger=logger, max_size=8388608) as ws:
            await ws.send(command)
            while True:
                yield await asyncio.wait_for(ws.recv(), 90)
    except InvalidStatus as exc:
        if exc.response.status_code == 403:
            raise AccessChallengeError() from None
        raise ProtocolError() from None
    except (OSError, WebSocketException):
        raise TemporarilyUnavailableError() from None


class DotLive:
    def __init__(self, client, frames=socket_frames, sleep=asyncio.sleep):
        self.client, self.frames, self.sleep = client, frames, sleep

    async def listen(self, cursor, commit):
        room = self.client.bound()
        command = json.dumps([
            {"id": 1, "command": {"type": "connect", "presence": {"type": "presence", "state": "background"}}},
            {"id": 2, "command": {"type": "subscribe", "topic_id": TOPIC}}])
        delay = 1
        while True:
            try:
                data = await self.client.call("GET", "/celsius/ws/user", room.account)
                url = data.get("websocket_url")
                if not isinstance(url, str) or not re.fullmatch(
                        r"wss://ws\.chatgpt\.com/p\d+/ws/user/[A-Za-z0-9._~-]+(?:\?[^#\s\\]*)?", url):
                    raise ProtocolError()
                async for raw in self.frames(url, command):
                    try:
                        rows = objects(json.loads(raw))
                    except (ValueError, TypeError):
                        raise ProtocolError() from None
                    if any(self.trigger(row, room.room_id) for row in rows):
                        updates = await self.client.incremental(cursor)
                        cursor = commit(cursor, updates)
                        delay = 1
            except AccessChallengeError:
                self.client.store.protocol.challenge()
            except TemporarilyUnavailableError:
                pass
            await self.sleep(delay)
            delay = min(60, delay * 2)

    @staticmethod
    def trigger(row, room_id):
        reply = row.get("reply")
        if row.get("id") == 2 and isinstance(reply, dict):
            return reply.get("type") == "subscribe" and reply.get("topic_id") == TOPIC
        if row.get("type") != "message" or row.get("topic_id") != TOPIC:
            return False
        event = row.get("payload")
        payload = event.get("payload") if isinstance(event, dict) else None
        if not isinstance(payload, dict):
            return False
        room = payload.get("room")
        return (room.get("id") if isinstance(room, dict) else payload.get("room_id")) == room_id
