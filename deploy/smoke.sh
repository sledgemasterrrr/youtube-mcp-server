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
