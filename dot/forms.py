"""Closed subset of room interactions. No inference from plain text or attachments."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .models import ident
from .errors import ProtocolError

OPEN = ("open", "pending", "requires_action")
COMMANDS = {"approve", "deny", "choose", "answer", "confirm"}
FALLBACK = "Dot 有待处理的请求，请到 ChatGPT 核实并操作。"


def require(ok):
    if not ok:
        raise ValueError()


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def label(value, limit=80):
    require(isinstance(value, str) and value.strip() and len(value) <= limit and value.isprintable())
    return value


def keys(obj, allowed):
    require(isinstance(obj, dict) and not obj.keys() - set(allowed.split()))


def bounds(rule, lo, hi, default_min, cap):
    low, high = rule.get(lo, default_min), rule.get(hi, cap)
    require(type(low) is int and type(high) is int and 0 <= low <= high <= cap and high > 0)
    return low, high


def choices(rule):
    keys(rule, "type enum enumNames oneOf anyOf title description default")
    require(rule.get("type", "string") == "string")
    variants = [name for name in ("enum", "oneOf", "anyOf") if name in rule]
    require(len(variants) == 1)
    options = rule[variants[0]]
    require(isinstance(options, list) and 1 <= len(options) <= 12)
    if variants[0] == "enum":
        values, labels = options, rule.get("enumNames", options)
        require(isinstance(labels, list) and len(labels) == len(values))
    else:
        require("enumNames" not in rule)
        values, labels = [], []
        for item in options:
            keys(item, "const title")
            values.append(item["const"])
            labels.append(item.get("title", item["const"]))
    require(all(isinstance(v, str) and v.strip() and len(v) <= 512 for v in values))
    labels = tuple(label(v, 60) for v in labels)
    require(len(set(values)) == len(set(labels)) == len(values))
    return tuple(values), labels


@dataclass(frozen=True)
class Form:
    kind: str
    request: str
    signature: str
    title: str = field(repr=False)
    target: str = field(repr=False)
    name: str = ""
    scopes: tuple = ()
    values: tuple = field(default=(), repr=False)
    labels: tuple = field(default=(), repr=False)
    low: int = 1
    high: int = 1

    def card(self, code, prefix, expires):
        date = datetime.fromtimestamp(expires, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        lines = [f"Dot #{code} · {self.title}", f"目标：{self.target}", "有效至 " + date]
        if self.kind in ("binary", "mcp"):
            lines += [f"{prefix} approve {code}  （仅一次）", f"{prefix} deny {code}  （拒绝）"]
            for scope in self.scopes:
                note = "本会话" if scope == "session" else "长期，需再次确认"
                lines.append(f"{prefix} approve {code} {scope}  （{note}）")
        elif self.kind == "text":
            lines.append(f"{prefix} answer {code} <文本>  （{self.low}–{self.high} 字符）")
        else:
            lines.extend(f"{i}. {v}" for i, v in enumerate(self.labels, 1))
            hint = f"选 {self.low}–{self.high} 项，用逗号分隔" if self.kind == "multi" else "选一项"
            lines.append(f"{prefix} choose {code} <序号>  （{hint}）")
        return "\n".join(lines)

    def decision(self, verb, arg):
        persist = None
        if self.kind in ("binary", "mcp"):
            if verb == "deny" and not arg:
                return {"action": "decline", "content": None, "_meta": None}
            require(verb == "approve" and arg in ("", "once", *self.scopes))
            if arg in self.scopes:
                persist = {"persist": arg}
            content = {self.name: True} if self.name else {}
        elif self.kind == "text":
            require(verb == "answer" and self.low <= len(arg) <= self.high and (not self.low or arg.strip()))
            require(all(c.isprintable() or c in "\r\n\t" for c in arg))
            content = {self.name: arg}
        else:
            require(verb == "choose" and re.fullmatch(r"[1-9][0-9]?(?:,[1-9][0-9]?){0,11}", arg))
            indexes = [int(x) - 1 for x in arg.split(",")]
            require(
                self.low <= len(indexes) <= self.high
                and len(set(indexes)) == len(indexes)
                and max(indexes) < len(self.values)
            )
            if self.kind == "picker":
                return indexes[0]
            values = [self.values[i] for i in indexes]
            content = {self.name: values if self.kind == "multi" else values[0]}
        return {"action": "accept", "content": content, "_meta": persist}


def parse(kind, mid, data):
    try:
        return _parse(kind, mid, data)
    except (ProtocolError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None


def _parse(kind, mid, data):
    if kind == "option_picker":
        keys(data, "options selected")
        selected = data.get("selected")
        require(selected is None or type(selected) is int and selected == -1)
        vals, names = choices({"enum": data["options"]})
        return Form("picker", "picker:" + mid, digest(data), "选择选项", mid, values=vals, labels=names)
    keys(
        data,
        "request_id thread_id turn_id status params expires_at can_respond message_id request_fingerprint",
    )
    require(
        kind == "elicitation"
        and data.get("status", "open") in OPEN
        and data.get("can_respond", True) is True
        and data.get("message_id", mid) == mid
    )
    request = ident(data["request_id"])
    thread = ident(data["thread_id"])
    turn = data.get("turn_id")
    if turn is not None:
        ident(turn)
    p = data["params"]
    keys(p, "threadId turnId serverName mode message requestedSchema _meta")
    require(p["threadId"] == thread and p.get("turnId", turn) == turn and p.get("mode", "form") == "form")
    title = label(p["message"], 240)
    target = label(p.get("serverName", thread), 100)
    schema = p["requestedSchema"]
    keys(schema, "type properties required additionalProperties title description $schema")
    require(schema["type"] == "object" and schema.get("additionalProperties", False) is False)
    props, required = schema["properties"], schema.get("required", [])
    require(isinstance(props, dict) and isinstance(required, list))
    meta = p.get("_meta", {})
    signature = digest([request, thread, turn, p])
    common = ("form:" + request, signature, title, target)
    if meta.get("codex_approval_kind") == "mcp_tool_call":
        keys(
            meta,
            "codex_approval_kind codex_requires_user_input persist reason tool_name tool_params tool_params_display",
        )
        require(not props and not required and meta.get("codex_requires_user_input", False) is False)
        scopes = meta.get("persist", [])
        if isinstance(scopes, str):
            scopes = [scopes]
        require(
            isinstance(scopes, list)
            and all(v in ("session", "always") for v in scopes)
            and len(set(scopes)) == len(scopes)
        )
        return Form("mcp", *common, scopes=tuple(scopes))
    keys(meta, "reason openai/confirmation")
    require(target not in ("browser", "browser-use"))
    if not props:
        require(not required and "openai/confirmation" not in meta)
        return Form("binary", *common)
    require(len(props) == 1)
    name, rule = next(iter(props.items()))
    ident(name)
    require(required in ([], [name]))
    if "openai/confirmation" in meta:
        conf = meta["openai/confirmation"]
        require(conf == {"version": 1, "field": name} and type(conf["version"]) is int and required)
        keys(rule, "type title description default")
        require(rule["type"] == "boolean")
        return Form("binary", *common, name)
    if rule.get("type") == "array":
        keys(rule, "type items minItems maxItems uniqueItems title description")
        require(rule.get("uniqueItems", True) is True)
        vals, names = choices(rule["items"])
        lo, hi = bounds(rule, "minItems", "maxItems", 1, len(vals))
        require(lo > 0)
        return Form("multi", *common, name, values=vals, labels=names, low=lo, high=hi)
    if any(k in rule for k in ("enum", "oneOf", "anyOf")):
        vals, names = choices(rule)
        return Form("single", *common, name, values=vals, labels=names)
    keys(rule, "type minLength maxLength title description")
    require(rule["type"] == "string")
    lo, hi = bounds(rule, "minLength", "maxLength", int(bool(required)), 4096)
    return Form("text", *common, name, low=max(lo, int(bool(required))), high=hi)
