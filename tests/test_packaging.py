import json
import re
import shutil
import subprocess
import sys
from pathlib import PurePosixPath
from zipfile import ZipFile

import pytest
import yaml

from routing.channels import SUPPORTED
from scripts.build_zip import FILES, NAME, ROOT, VERSION, build


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "checkout"
    for name in FILES:
        (root / name).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / name, root / name)
    return root


def test_distribution(tree):
    package = build(tree)
    original = package.read_bytes()
    for name in (".git/config", ".venv/bin/python", "dot/__pycache__/x.pyc", ".pytest_cache/x",
                 "dist/old.zip", "tests/media.jpg", "scripts/dev.py", "pytest.ini", "ruff.toml",
                 "private/credentials.json", "private/proxy_url", "data.db", "dot.sqlite-wal",
                 "dot/test_client.py", "views/dot/debug.js", "x.lock", ".env", "docs/.draft"):
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("NOT_FOR_DISTRIBUTION")
    assert build(tree).read_bytes() == original
    assert package.name == f"{NAME}-{VERSION}.zip"
    with ZipFile(package) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == [f"{NAME}/{name}" for name in sorted(FILES)]
        for name in archive.namelist():
            path = PurePosixPath(name)
            assert not path.is_absolute() and ".." not in path.parts and not re.search(r"[:\\]", name)
            raw = archive.read(name)
            if name.endswith(".png"):
                assert raw.startswith(b"\x89PNG\r\n\x1a\n"), name
                continue
            data = raw.decode()
            assert not re.search(r"NOT_FOR_DISTRIBUTION|private-body|FakeDot|MockTransport|"
                                 r"(?i:[a-z]:[\\/](?:Users|Codex)|/home/|/Users/|/mnt/)|"
                                 r"-----BEGIN .*PRIVATE KEY|://[^/\s:]+:[^/\s@]+@", data), name

        def read(name):
            return archive.read(f"{NAME}/{name}").decode()

        meta = yaml.safe_load(read("metadata.yaml"))
        assert meta["name"] == NAME and meta["version"] == VERSION
        assert meta["category"] == "integration" and meta["short_desc"] and "Dot" in meta["tags"]
        assert set(meta["support_platforms"]) == set(SUPPORTED) == {
            "weixin_oc", "aiocqhttp", "qq_official", "qq_official_webhook", "lark"
        }
        assert meta["links"]["issues"] == meta["repo"] + "/issues"
        assert meta["views"] == [dict(name="dot", title="Openai Dot", target="plugin_page")]
        schema = json.loads(read("_conf_schema.json"))
        assert set(schema) == {"relay_enabled"} and schema["relay_enabled"]["default"] is False
        assert schema["relay_enabled"]["type"] == "bool"
        assert read("requirements.txt").splitlines() == ["httpx[socks]>=0.28.0,<1", "websockets>=15,<17",
                                                       "python-socks[asyncio]>=2.5,<3"]
        for resource in ("app.js", "style.css"):
            assert resource in read("views/dot/index.html") and read("views/dot/" + resource)
        for doc in ("README.md", "README_EN.md", "USER_TEST.md", "docs/PROTOCOL_MATRIX.md", "docs/THIRD_PARTY.md"):
            assert read(doc).strip()
        assert "Apache License" in read("LICENSE")
        third = read("docs/THIRD_PARTY.md")
        for block in (third.split("## wechat2dot LICENSE")[1].split("##")[0], third.split("```text")[1].split("```")[0]):
            assert block.strip() in read("NOTICE")
        assert "e850872bb861e8e4242b2b99117597e8c2bbe052" in read("NOTICE")
        assert "AGPL-3.0" in read("NOTICE")
    (tree / "LICENSE").unlink()
    with pytest.raises(FileNotFoundError):
        build(tree)
    assert package.read_bytes() == original


@pytest.mark.parametrize("upgrade", [False, True])
def test_extracted_plugin(tree, tmp_path, upgrade):
    install = tmp_path / "plugins"
    with ZipFile(build(tree)) as archive:
        archive.extractall(install)
    # Isolate imports from pytest's already loaded modules and the source checkout.
    probe = '''
import sys, asyncio, sqlite3, shutil
from pathlib import Path
from types import SimpleNamespace

# Windows creates a loopback socket pair during event loop construction.
runner = asyncio.Runner()
runner.get_loop()
attempts = []
def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        attempts.append(event)
        raise RuntimeError("network disabled")
sys.addaudithook(offline)
sys.path.insert(0, str(Path.cwd()))
from astrbot_plugin_dot.main import DotPlugin
from astrbot_plugin_dot.storage.db import V1
from astrbot_plugin_dot.dot.transport import HttpxDotTransport
assert Path(sys.modules[DotPlugin.__module__].__file__).resolve() == Path.cwd() / "astrbot_plugin_dot/main.py"
root = Path.cwd().parent / "data/astrbot_plugin_dot"
root.mkdir(parents=True)
if sys.argv[1] == "True":
    db = sqlite3.connect(root / "dot.sqlite")
    db.executescript(V1)
    db.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY)")
    db.execute("INSERT INTO schema_migrations VALUES(1)")
    db.execute("INSERT INTO kv_meta VALUES('marker','preserved')")
    db.commit()
    db.close()
async def check():
    for iteration in range(2):
        routes = {}
        host = SimpleNamespace(register_web_api=lambda path, fn, *rest: routes.update({path:fn}))
        plugin = DotPlugin(host, {"relay_enabled":False}, root=root)
        await plugin.initialize()
        assert plugin.accepting and not plugin.ready and not plugin.tasks
        assert isinstance(plugin.network, HttpxDotTransport) and not plugin.network.http.is_closed
        assert "/astrbot_plugin_dot/status" in routes
        db = plugin.db
        assert db.conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall() == [(1,), (2,), (3,), (4,)]
        if iteration or sys.argv[1] == "True":
            assert db.meta("marker") == "preserved"
        db.put("marker", "preserved")
        await plugin.terminate()
        assert plugin.cleanup.cancelled() and not plugin.accepting and plugin.lease is None
        assert plugin.network.http.is_closed
        try:
            db.conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            pass
        else:
            raise AssertionError("open database")
with runner:
    runner.run(check())
assert not attempts and (root / "dot.sqlite").exists()
assert root.resolve() == Path.cwd().parent / "data/astrbot_plugin_dot"
assert (Path.cwd() / "astrbot_plugin_dot").resolve().parent == Path.cwd()
shutil.rmtree(root)
shutil.rmtree(Path.cwd() / "astrbot_plugin_dot")
assert not root.exists() and not list(Path.cwd().iterdir())
'''
    subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(upgrade)], cwd=install, check=True, timeout=45)
