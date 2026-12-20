"""D1-B synthetic wire contracts. Only host and network I/O are substituted."""

import asyncio
import copy
import json

import httpx
import pytest

from conftest import message, request, rooms
from test_channels import bind, qq
from test_relay import Event, NOW, reply, wait_for
from dot.forms import FALLBACK
from dot.transport import BASE

pytest_plugins = ["test_relay"]
pytestmark = pytest.mark.asyncio
MESSAGES = BASE + "/messaging/rooms/r/messages"
OPTIONS = {"type": "string", "enum": ["a", "b", "c"], "enumNames": ["甲", "乙", "丙"]}


def card(kind="binary", mid="ask"):
    row = reply(mid, "secret-body", expires_at=NOW + 600)
    if kind == "picker":
        row["message_metadata"] = {"option_picker": {"options": ["甲", "乙", "丙"], "selected": -1}}
        return row
    meta = {}
    props = {}
    if kind == "binary":
        props["ok"] = {"type": "boolean"}
        meta["openai/confirmation"] = {"version": 1, "field": "ok"}
    if kind == "mcp":
        meta = {"codex_approval_kind": "mcp_tool_call", "persist": ["session", "always"]}
    if kind == "single":
        props["answer"] = copy.deepcopy(OPTIONS)
    if kind == "multi":
        props["answer"] = {
            "type": "array",
            "items": copy.deepcopy(OPTIONS),
            "uniqueItems": True,
            "minItems": 2,
            "maxItems": 2,
        }
    if kind == "text":
        props["answer"] = {"type": "string", "maxLength": 80}
    row["content"]["elicitation"] = {
        "request_id": "req-" + mid,
        "thread_id": "thread",
        "turn_id": "turn",
        "params": {
            "threadId": "thread",
            "turnId": "turn",
            "mode": "form",
            "serverName": "tools",
            "message": "请确认操作",
            "_meta": meta,
            "requestedSchema": {"type": "object", "properties": props, "required": list(props)},
        },
    }
    row["request_fingerprint"] = "fp-" + mid
    return row


def details(row):
    return {
        "can_respond": True,
        "request_fingerprint": "fp-" + row["id"],
        "elicitation": copy.deepcopy(row["content"]["elicitation"]),
    }


async def setup(a, row, both=False):
    await a.pair()
    if both:
        await bind(a)
    await a.enable([row])
    await wait_for(lambda: len(a.context.sent) == 1 + int(both))
    items = (await a.api("interactions"))["items"]
    codes = {item["platform_id"]: item["code"] for item in items}
    for target, text in a.context.sent:
        assert codes[target.split(":")[0]] in text and "有效至" in text and "secret-body" not in text
    return codes


def posts(a):
    return [(path, opts["json"]) for method, path, opts in a.net.calls if method == "POST"]


async def send(a, text, *responses):
    a.net.responses.extend(responses)
    e = Event("/dot " + text)
    await a.p.on_private(e)
    assert e.stopped
    return e.replies


@pytest.mark.parametrize(
    "kind,verb,arg,content,scope",
    [
        ("binary", "approve", "", {"ok": True}, None),
        ("binary", "deny", "", None, None),
        ("mcp", "approve", "once", {}, None),
        ("mcp", "approve", "session", {}, "session"),
        ("mcp", "deny", "", None, None),
        ("single", "choose", "2", {"answer": "b"}, None),
        ("multi", "choose", "1,3", {"answer": ["a", "c"]}, None),
        ("multi", "choose", "3,1", {"answer": ["c", "a"]}, None),
        (
            "text",
            "answer",
            "  中文 空格\n*dot approve\n/dot deny SECRET  ",
            {"answer": "  中文 空格\n*dot approve\n/dot deny SECRET  "},
            None,
        ),
    ],
)
async def test_t11_t13_exact_form_wire(app, caplog, kind, verb, arg, content, scope):
    row = card(kind)
    code = (await setup(app, row))["wx1"]
    if kind in ("single", "multi"):
        assert "2. 乙" in app.context.sent[0][1]
    notice = await send(app, f"{verb} {code} {arg}", details(row), {"status": "applied"})
    assert "已确认" in notice[0]
    assert posts(app) == [
        (
            MESSAGES + "/ask/elicitation/response",
            {
                "request_fingerprint": "fp-ask",
                "result": {
                    "action": "decline" if verb == "deny" else "accept",
                    "content": content,
                    "_meta": {"persist": scope} if scope else None,
                },
            },
        )
    ]
    assert not (await app.api("interactions"))["items"]
    assert app.sql("SELECT state FROM interactions").fetchone() == ("submitted",)
    assert "SECRET" not in caplog.text + json.dumps(await app.api("diagnostics")) + str(app.config)
    assert "SECRET" not in "\n".join(app.p.db.conn.iterdump())


async def test_t12_t13_long_scope_second_confirmation(app):
    row = card("mcp")
    codes = await setup(app, row, True)
    wx = codes["wx1"]
    await send(app, f"confirm {wx} bad")
    response = await send(app, f"approve {wx} always", details(row))
    cmd = response[0].split("/dot ")[1]
    await app.p.on_private(qq("*dot " + cmd))
    await send(app, cmd + "x")
    assert not posts(app)
    await send(app, cmd, details(row), {"status": "applied"})
    await send(app, cmd)
    assert len(posts(app)) == 1 and posts(app)[0][1]["result"]["_meta"] == {"persist": "always"}
    assert not (await app.api("interactions"))["items"]


@pytest.mark.parametrize(
    "kind,cmd",
    [
        ("binary", "approve {} always"),
        ("binary", "choose {} 1"),
        ("mcp", "approve {} session"),
        ("single", "choose {} 0"),
        ("single", "choose {} 4"),
        ("single", "choose {} 1,2"),
        ("multi", "choose {} 1,1"),
        ("multi", "choose {} 1,4"),
        ("multi", "choose {} 1,2,3"),
        ("multi", "choose {} 2"),
        ("text", "answer {}   "),
        ("text", "answer {} " + "长" * 81),
        ("text", "approve {}"),
    ],
)
async def test_t13_invalid_input_zero_posts(app, kind, cmd):
    row = card(kind)
    if kind == "mcp":
        row["content"]["elicitation"]["params"]["_meta"]["persist"] = []
    code = (await setup(app, row))["wx1"]
    await send(app, cmd.format(code), details(row))
    assert not posts(app) and (await app.api("interactions"))["items"][0]["state"] == "open"


@pytest.mark.parametrize(
    "change",
    [
        "processed",
        "fingerprint",
        "thread",
        "turn",
        "request",
        "options",
        "field",
        "association",
        "expired",
        "not_respondable",
    ],
)
async def test_t12_t13_preflight_rejects_changes(app, change):
    row = card({"options": "single", "field": "text", "fingerprint": "mcp"}.get(change, "binary"))
    code = (await setup(app, row))["wx1"]
    fresh = details(row)
    current = fresh["elicitation"]
    props = current["params"]["requestedSchema"]["properties"]
    cmd = "approve " + code
    if change == "processed":
        current["status"] = "processed"
    elif change == "fingerprint":
        fresh["request_fingerprint"] = "changed"
    elif change == "thread":
        current["thread_id"] = current["params"]["threadId"] = "other"
    elif change == "turn":
        current["turn_id"] = "other"
    elif change == "request":
        current["request_id"] = "new"
    elif change == "options":
        props["answer"]["enum"][1] = "other"
        cmd = f"choose {code} 2"
    elif change == "field":
        props["other"] = props.pop("answer")
        current["params"]["requestedSchema"]["required"] = ["other"]
        cmd = f"answer {code} 私密回答"
    elif change == "association":
        fresh["message_id"] = "wrong"
    elif change == "expired":
        fresh["expires_at"] = NOW
    else:
        fresh["can_respond"] = False
    await send(app, cmd, fresh)
    assert not posts(app) and not (await app.api("interactions"))["items"]


@pytest.mark.parametrize("index", [0, 2])
async def test_t13_picker_association_and_index(app, index):
    row = card("picker")
    code = (await setup(app, row))["wx1"]

    async def ack():
        data = posts(app)[0][1]
        return httpx.Response(
            200,
            json=dict(
                message("response", rid=data["request_id"], time=NOW),
                reply_to=data["reply_to"],
                message_metadata=data["message_metadata"],
            ),
        )

    await send(app, f"choose {code} {index + 1}", {"items": [row]}, ack)
    [(path, payload)] = posts(app)
    assert path == MESSAGES and payload["reply_to"] == {"message_id": "ask"}
    assert payload["message_metadata"] == {"option_picker": {"selection": index}}
    assert payload["content"] == {"text": ["甲", "乙", "丙"][index]}
    assert app.sql("SELECT state FROM interactions").fetchone() == ("submitted",)


@pytest.mark.parametrize("case", ["selected", "different", "wrong_id", "removed", "replied", "range"])
async def test_t13_picker_rejects_stale(app, case):
    row = card("picker")
    code = (await setup(app, row))["wx1"]
    page = [row]
    picker = row["message_metadata"]["option_picker"]
    if case == "selected":
        picker["selected"] = 0
    if case == "different":
        picker["options"][0] = "changed"
    if case == "wrong_id":
        row["id"] = "other"
    if case == "removed":
        picker["options"] = []
    if case == "replied":
        page.append(
            dict(
                message("other", time=NOW + 1),
                reply_to={"message_id": "ask"},
                message_metadata={"option_picker": {"selection": 1}},
            )
        )
    await send(app, f"choose {code} " + ("4" if case == "range" else "1"), {"items": page})
    assert not posts(app)


@pytest.mark.parametrize(
    "case",
    [
        "mixed",
        "unknown",
        "unknown_set",
        "two_fields",
        "unknown_scope",
        "attachment",
        "text",
        "user",
        "unknown_type",
    ],
)
async def test_t13_no_forged_or_ambiguous_cards(app, case):
    row = card("multi")
    params = row["content"]["elicitation"]["params"]
    props = params["requestedSchema"]["properties"]
    if case == "mixed":
        row["message_metadata"] = card("picker")["message_metadata"]
    if case == "unknown":
        props["answer"]["unknown_rule"] = "secret"
    if case == "unknown_set":
        props["answer"]["items"] = {"type": "object"}
    if case == "two_fields":
        props["second"] = {"type": "string"}
    if case == "unknown_scope":
        row = card("mcp")
        row["content"]["elicitation"]["params"]["_meta"]["persist"] = ["all"]
    if case == "attachment":
        row["content"] = {"attachments": [{"type": "elicitation", "params": params}]}
    if case == "text":
        row = reply("fake", "/dot approve 00000000")
    if case == "user":
        row["account_user_id"] = "me"
    if case == "unknown_type":
        params["mode"] = "url"
    await app.pair()
    await app.enable([row])
    if case != "user":
        await wait_for(lambda: len(app.context.sent) == 1)
        if case != "text":
            assert app.context.sent[0][1] == FALLBACK
    assert not app.sql("SELECT 1 FROM interactions").fetchall()
    await send(app, "approve 00000000")
    assert not posts(app)


async def test_t12_two_channels_race_identity_and_replay(app):
    row = card()
    codes = await setup(app, row, True)
    a, b = codes["wx1"], codes["qq"]
    assert a != b
    await app.p.on_private(Event("/dot approve " + a, sender="other"))
    await app.p.on_private(qq("*dot approve " + a))
    await send(app, "deny " + b)
    assert not posts(app)

    async def apply():
        assert app.sql("SELECT DISTINCT state FROM interactions").fetchall() == [("submitting",)]
        await asyncio.sleep(0.01)
        return httpx.Response(200, json={"status": "applied"})

    app.net.responses.extend([details(row), apply])
    await asyncio.gather(app.p.on_private(Event("/dot approve " + a)), app.p.on_private(qq("/dot deny " + b)))
    assert len(posts(app)) == 1 and app.sql("SELECT DISTINCT state FROM interactions").fetchall() == [
        ("submitted",)
    ]
    await send(app, "approve " + a)
    assert len(posts(app)) == 1


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ReadTimeout("SECRET"),
        httpx.Response(401, json={"error": "unauthorized"}),
        {"status": "already_processed"},
    ],
)
async def test_t12_unknown_no_replay(app, failure):
    row = card()
    code = (await setup(app, row))["wx1"]
    closed = dict(details(row), can_respond=False)
    notices = await send(app, "deny " + code, details(row), failure, closed)
    assert "待核实" in notices[0] and len(posts(app)) == 1
    assert app.net.calls[-1][0] == "GET"
    await send(app, "approve " + code)
    assert len(posts(app)) == 1
    await app.restart([row], [closed])
    assert (await app.api("interactions"))["items"][0]["state"] == "uncertain"
    assert not posts(app)


async def test_t12_crash_during_submission(app):
    row = card()
    code = (await setup(app, row))["wx1"]
    started = asyncio.Event()

    async def blocked():
        started.set()
        await asyncio.Event().wait()

    app.net.responses.extend([details(row), blocked])
    task = asyncio.create_task(app.p.on_private(Event("/dot approve " + code)))
    await asyncio.wait_for(started.wait(), 2)
    assert len(posts(app)) == 1
    await app.restart([row], [details(row)])
    await asyncio.gather(task, return_exceptions=True)
    assert app.sql("SELECT state FROM interactions").fetchone() == ("uncertain",)
    await send(app, "approve " + code)
    assert not posts(app)


async def test_t12_t14_refresh_expiry_and_unbind(app):
    row = card()
    code = (await setup(app, row))["wx1"]
    req = request("interactions/refresh", {"code": code})
    req.headers["Origin"] = "https://host.invalid"
    assert (await app.p.management.dispatch(req, "interactions/refresh"))[0] == 403
    app.net.responses.append(dict(details(row), can_respond=False))
    assert (await app.api("interactions/refresh", code=code))["state"] == "closed"
    app.commit(card("text", "text"), card("binary", "second"))
    items = (await app.api("interactions"))["items"]
    assert len(items) == 2
    app.now += 601
    await send(app, "answer " + items[0]["code"] + " SECRET")
    await app.api("interactions/refresh", 409, code=items[0]["code"])
    assert not (await app.api("interactions"))["items"]
    row = card("mcp", "new")
    row.update(created_at=app.now, expires_at=app.now + 60)
    app.commit(row)
    code = (await app.api("interactions"))["items"][0]["code"]
    await app.api("channels/remove", id=1, confirm=True)
    await send_unbound(app, code)
    assert not posts(app)


async def send_unbound(app, code):
    await app.p.on_private(Event("/dot approve " + code))
    assert not app.sql("SELECT 1 FROM interactions WHERE state='open'").fetchall()


async def test_t14_switch_and_fingerprint_hydration(app):
    row = card()
    row.pop("request_fingerprint")
    await app.pair()
    await app.enable()
    app.net.responses.extend([{"items": [row]}, details(row)])
    await app.frames.put(
        json.dumps([{"id": 2, "reply": {"type": "subscribe", "topic_id": "calpico-chatgpt-messaging"}}])
    )
    await wait_for(lambda: len(app.context.sent) == 1)
    assert app.sql("SELECT fingerprint FROM interactions").fetchone() == ("fp-ask",)
    other = rooms()
    other["items"][0].update(id="other", messaging_room_id="new")
    app.net.responses.append(other)
    await app.api("switch", room_id="new", previous_room="r", confirm=True)
    assert app.sql("SELECT state FROM interactions").fetchone() == ("expired",)
    assert not posts(app)


async def test_t12_explicit_401_freezes_without_retry(app):
    row = card()
    code = (await setup(app, row))["wx1"]
    notices = await send(
        app, "approve " + code, details(row), httpx.Response(401, json={"error": "invalid_token"})
    )
    assert "待核实" in notices[0]
    assert app.p.store.load().state == "reauth_required"
    assert app.sql("SELECT state FROM interactions").fetchone() == ("uncertain",)
    assert len(posts(app)) == 1
    assert app.net.calls[-1][0] == "POST"


@pytest.mark.parametrize("case", ["actor", "target", "generation", "expiry"])
async def test_t12_recheck_after_await(app, case):
    row = card()
    code = (await setup(app, row))["wx1"]

    async def change():
        if case == "actor":
            app.context.instances["wx1"].account_id = "different"
        if case == "target":
            app.sql("UPDATE channel_bindings SET target='wx1:FriendMessage:different'")
        if case == "generation":
            app.sql("UPDATE channel_bindings SET generation=2")
        if case == "expiry":
            app.now += 601
        return httpx.Response(200, json=details(row))

    await send(app, "approve " + code, change)
    assert not posts(app)


async def test_t13_confirmation_timeout_and_changed_fingerprint(app):
    row = card("mcp")
    code = (await setup(app, row))["wx1"]
    notices = await send(app, "approve " + code + " always", details(row))
    cmd = notices[0].split("/dot ")[1]
    app.now += 61
    await send(app, cmd)
    notices = await send(app, "approve " + code + " always", details(row))
    await send(app, notices[0].split("/dot ")[1], dict(details(row), request_fingerprint="other"))
    assert not posts(app) and not (await app.api("interactions"))["items"]


async def test_t13_qq_answer_raw_command_text(app):
    row = card("text")
    code = (await setup(app, row, True))["qq"]
    raw = " 中文\n*dot approve 12345678\n/dot status  "
    event = qq("/dot answer " + code + " " + raw)
    app.net.responses.extend([details(row), {"status": "applied"}])
    await app.p.on_private(event)
    assert event.stopped and len(posts(app)) == 1
    assert posts(app)[0][1]["result"]["content"] == {"answer": raw}
    assert not app.sql("SELECT 1 FROM request_mappings").fetchall()


async def test_t13_picker_bad_receipt_is_not_success(app):
    row = card("picker")
    code = (await setup(app, row))["wx1"]

    async def wrong():
        rid = posts(app)[0][1]["request_id"]
        return httpx.Response(
            200,
            json=dict(
                message("response", rid=rid, time=NOW),
                reply_to={"message_id": "different"},
                message_metadata={"option_picker": {"selection": 0}},
            ),
        )

    notices = await send(app, "choose " + code + " 1", {"items": [row]}, wrong, {"items": [row]})
    assert "待核实" in notices[0] and len(posts(app)) == 1
    assert (await app.api("interactions"))["items"][0]["state"] == "uncertain"


async def test_t11_t12_duplicate_cards_and_offline_sibling(app):
    row = card()
    await app.pair()
    await bind(app)
    inst = app.context.instances["wx1"]
    inst._context_tokens.clear()
    await app.enable([row])
    await wait_for(lambda: len(app.context.sent) == 1)
    app.commit(row)
    codes = {i["platform_id"]: i["code"] for i in (await app.api("interactions"))["items"]}
    assert len(codes) == 2
    app.net.responses.extend([details(row), {"status": "applied"}])
    await app.p.on_private(qq("*dot deny " + codes["qq"]))
    assert posts(app)[0][1]["result"]["action"] == "decline"
    inst._context_tokens["person-3456"] = "temporary"
    await send(app, "approve " + codes["wx1"])
    assert len(posts(app)) == 1 and sorted(app.states()) == ["expired", "sent_called"]
    assert len(app.context.sent) == 1


async def test_t13_single_oneof_and_web_read_only(app):
    row = card("single")
    schema = row["content"]["elicitation"]["params"]["requestedSchema"]
    schema["properties"]["answer"] = {
        "oneOf": [{"const": "raw1", "title": "甲"}, {"const": "raw2", "title": "乙"}]
    }
    code = (await setup(app, row))["wx1"]
    app.net.responses.append(details(row))
    assert await app.api("interactions/refresh", code=code) == {"state": "open", "respondable": True}
    assert not posts(app)
    await send(app, "choose " + code + " 2", details(row), {"status": "applied"})
    assert posts(app)[0][1]["result"]["content"] == {"answer": "raw2"}


async def test_t12_identity_replacement_cannot_inherit_code(app):
    row = card()
    code = (await setup(app, row))["wx1"]
    app.sql("UPDATE channel_bindings SET sender_id='other',target='wx1:FriendMessage:other'")
    app.context.instances["wx1"]._context_tokens["other"] = "synthetic"
    before = len(app.net.calls)
    await app.p.on_private(Event("/dot approve " + code, sender="other"))
    assert len(app.net.calls) == before and not posts(app)
