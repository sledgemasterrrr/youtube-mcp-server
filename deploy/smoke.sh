#!/bin/sh
set -eu
image="$1"
test "$(docker image inspect --format '{{.Config.User}}' "$image")" = '10001:10001'
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777 \
  -v "$PWD/tests/smoke.py:/check.py:ro" -e SMOKE_CONTAINER=1 \
  --entrypoint python "$image" /check.py
docker run --rm --network none --read-only --cap-drop ALL --entrypoint python "$image" -c '
from pathlib import Path
import os
assert os.getuid()==10001
for path in Path("/opt").rglob("*"):
    assert path.name not in {"desktop.json", "oauth.json", "token.json", "mcp.token", ".env", ".git", "client_secret.json"}
    assert path.suffix not in {".sqlite", ".mp4", ".key"}
'

# Exercise the actual isolated broker entry point with no external connectivity.
docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /candidate:rw,noexec,nosuid,nodev,size=2m,uid=10001,gid=10001,mode=0700 \
  --tmpfs /broker:rw,noexec,nosuid,nodev,size=1m,uid=10001,gid=10001,mode=0700 \
  --entrypoint /opt/runtime/bin/python "$image" -IB - <<'PY'
import os, secrets, subprocess, time
from pathlib import Path
import httpx

os.umask(0o077)
channel = "UC" + "X" * 22
for key in ("YT_CHANNEL_ID", "YT_NATIVE_MANAGEMENT_CHANNEL", "YT_NATIVE_BROKER_CHANNEL"):
    os.environ[key] = channel
for name in ("state", "media", "secrets"):
    Path("/candidate", name).mkdir()
for name in ("publisher.lock", "publisher.sqlite", "management-grant.json"):
    Path("/candidate/state", name).write_text("{}")
token = secrets.token_hex(32)
Path("/broker/mcp.token").write_text(token)
proc = subprocess.Popen(["youtube-studio-mcp", "native-broker", "--container"])
try:
    with httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False) as c:
        for _ in range(100):
            assert proc.poll() is None
            try:
                assert c.get("/health").status_code == 401
                break
            except httpx.ConnectError:
                time.sleep(.2)
        subprocess.run(["youtube-studio-mcp", "native-health"], check=True)
        c.headers.update({"Authorization":"Bearer " + token, "Accept":"application/json, text/event-stream"})
        rpc = {"jsonrpc":"2.0", "id":1, "method":"tools/list", "params":{}}
        tools = c.post("/mcp", json=rpc).json()["result"]["tools"]
        assert [t["name"] for t in tools] == ["native_schedule"]
        rpc.update(method="tools/call", params={"name":"native_schedule","arguments":{
            "action":"submit","video":"X"*11,"channel":channel}})
        rejected = c.post("/mcp", json=rpc).json()
        assert "error" in rejected or rejected["result"]["isError"]
    print("Isolated broker RPC smoke passed")
finally:
    proc.terminate()
    proc.wait(timeout=10)
PY
