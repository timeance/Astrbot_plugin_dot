import ipaddress
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit


def validate(value):
    if value == "":
        return ""
    if (
        not isinstance(value, str)
        or len(value) > 2048
        or not value.isascii()
        or not value.isprintable()
        or re.search(r"[\s\\?#]|%(?![0-9a-fA-F]{2})", value)
    ):
        raise ValueError()
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
        decoded = unquote(value, errors="strict")
    except ValueError:
        raise ValueError() from None
    if (
        parts.scheme not in ("http", "https", "socks5", "socks5h")
        or not host
        or not port
        or parts.path not in ("", "/")
        or not decoded.isprintable()
        or parts.netloc.count("@") > 1
        or ("@" in parts.netloc and (not parts.username or not parts.password))
        or "%" in host
    ):
        raise ValueError()
    authority = parts.netloc.rsplit("@", 1)[-1].lower()
    if authority != (f"[{host}]:{port}" if ":" in host else f"{host}:{port}"):
        raise ValueError()
    if ":" in host or re.fullmatch(r"[0-9.]+", host):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise ValueError() from None
    elif len(host) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")
    ):
        raise ValueError()
    return parts.scheme + "://" + parts.netloc


def masked(value):
    if not value:
        return ""
    parts = urlsplit(validate(value))
    return parts.scheme + "://" + ("***@" if parts.username else "") + parts.netloc.rsplit("@", 1)[-1]


def read(path):
    if path.is_symlink():
        raise PermissionError()
    try:
        return validate(path.read_text(encoding="ascii"))
    except FileNotFoundError:
        return ""


def save(path, value):
    value = validate(value)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
