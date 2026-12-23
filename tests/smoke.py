"""Exercise installed entry points with three synthetic profiles. No Google credentials."""

import os
import secrets
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import anyio
import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def rpc(method, params):
    return {"jsonrpc": "2.0", "method": method, "id": 1, "params": params}


INIT = rpc(
    "initialize",
    {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "smoke", "version": "1"},
    },
)
DRY = rpc(
    "tools/call",
    {"name": "dry_run_schedule", "arguments": {"publish_at": "2099-04-03T10:30:00-07:00"}},
)
READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def check(result, channel):
    item = result["result"]["structuredContent"]
    assert item == {
        "dry_run": True,
        "channel": channel,
        "privacyStatus": "private",
        "publishAt": "2099-04-03T17:30:00Z",
        "google_calls": 0,
        "ownership_checked": False,
        "release_requested": False,
    }


async def stdio_smoke(entry, env, channel):
    params = StdioServerParameters(command=entry, args=["stdio"], env=env)
    with anyio.fail_after(20):
        async with (
            stdio_client(params) as (reader, writer),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()
            result = await session.call_tool("dry_run_schedule", DRY["params"]["arguments"])
            assert not result.isError
            check({"result": {"structuredContent": result.structuredContent}}, channel)


def exercise(name, root):
    channel = "UC" + name * 22
    env = {
        **os.environ,
        "YT_CHANNEL_ID": channel,
        "YT_MODE": "offline",
        "YT_ANALYTICS": "0",
        "PYTHONPATH": str(root),
    }
    for folder in ("state", "media", "secrets"):
        path = root / folder
        path.mkdir(mode=0o700)
        env["YT_" + folder.upper()] = str(path)
    token = secrets.token_hex(32)
    file = root / "secrets" / "mcp.token"
    file.write_text(token)
    file.chmod(0o600)
    # Independent tripwire in subprocesses, including the installed console script.
    (root / "sitecustomize.py").write_text("""
import sys
from pathlib import Path
def guard(event, args):
    if event=='socket.connect' and isinstance(args[1],tuple) and args[1][0]!='127.0.0.1':
        Path(__file__).with_name('unexpected').touch()
        raise RuntimeError('external network disabled')
sys.addaudithook(guard)
Path(__file__).with_name('armed').touch()
""")
    entry = "youtube-studio-mcp"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    command = [entry, "http", "--port", port]
    if os.getenv("SMOKE_CONTAINER"):
        command.append("--container")
    with subprocess.Popen(
        command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as child:
        try:
            with httpx.Client(base_url="http://127.0.0.1:" + port, trust_env=False, timeout=5) as c:
                for _ in range(200):
                    if child.poll() is not None:
                        raise RuntimeError("Server exited during startup")
                    try:
                        health = c.get("/health")
                        break
                    except httpx.ConnectError:
                        time.sleep(0.1)
                else:
                    raise TimeoutError
                assert health.status_code == 401
                c.headers.update(
                    {
                        "Authorization": "Bearer " + token,
                        "Accept": "application/json, text/event-stream",
                    }
                )
                assert (
                    c.post("/mcp", json=INIT).json()["result"]["serverInfo"]["name"]
                    == "private-youtube"
                )
                assert c.post("/mcp", json=READY).status_code == 202
                listing = c.post("/mcp", json=rpc("tools/list", {})).json()["result"]["tools"]
                assert "execute_approved" not in {t["name"] for t in listing}
                check(c.post("/mcp", json=DRY).json(), channel)
                subprocess.run([entry, "health", "--port", port], env=env, check=True, timeout=15)
        finally:
            child.terminate()
            stdout, stderr = child.communicate(timeout=15)
            assert token.encode() not in stdout + stderr
    anyio.run(stdio_smoke, entry, env, channel)
    assert (root / "armed").exists()
    assert not (root / "unexpected").exists()
    assert not (root / "state" / "oauth.json").exists()
    print(
        f"Profile {name.upper()} | HTTP initialize, list, health, stdio + HTTP dry runs OK | "
        "2099-04-03T17:30:00Z | 0 external connections, 0 writes"
    )


if __name__ == "__main__":
    for name in "abc":
        with tempfile.TemporaryDirectory() as tmp:
            exercise(name, Path(tmp))
