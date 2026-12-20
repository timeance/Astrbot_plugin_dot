"""Build a reproducible install archive from an explicit distribution manifest."""

from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
NAME = "astrbot_plugin_dot"
VERSION = "0.1.0"
FILES = (
    "LICENSE", "NOTICE", "README.md", "README_EN.md", "USER_TEST.md", "logo.png",
    "metadata.yaml", "_conf_schema.json", "requirements.txt", "main.py",
    "docs/PROTOCOL_MATRIX.md", "docs/THIRD_PARTY.md",
    "docs/images/architecture.svg", "docs/images/sync-flow.svg", "docs/images/interactions.svg",
    "views/dot/index.html", "views/dot/app.js", "views/dot/style.css",
    "dot/__init__.py", "dot/auth.py", "dot/client.py", "dot/credentials.py",
    "dot/errors.py", "dot/forms.py", "dot/live.py", "dot/models.py", "dot/proxy.py",
    "dot/transport.py", "routing/__init__.py", "routing/channels.py", "routing/media.py",
    "routing/pairing.py", "storage/__init__.py", "storage/db.py", "sync/__init__.py",
    "sync/interactions.py", "sync/relay.py", "web/__init__.py", "web/api.py", "web/auth.py",
)


def build(root=ROOT):
    root = root.resolve(strict=True)
    dist = root / "dist"
    if dist.is_symlink() or dist.is_junction():
        raise ValueError("invalid output directory")
    dist.mkdir(exist_ok=True)
    target = dist / f"{NAME}-{VERSION}.zip"
    with NamedTemporaryFile(dir=dist, delete=False) as stream:
        temp = Path(stream.name)
    try:
        with ZipFile(temp, "w") as archive:
            for name in sorted(FILES):
                path = root / name
                if path.resolve(strict=True) != path or not path.is_file():
                    raise ValueError(f"invalid distribution source: {name}")
                info = ZipInfo(f"{NAME}/{name}")  # fixed timestamp, independent of checkout
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                raw = path.read_bytes()
                content = raw if path.suffix.lower() == ".png" else raw.replace(b"\r\n", b"\n")
                archive.writestr(info, content, compress_type=ZIP_DEFLATED, compresslevel=9)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    package = build()
    print(package, sha256(package.read_bytes()).hexdigest())
