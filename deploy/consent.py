"""First consent only. No TCP listener outside the container's loopback namespace."""

import json
import logging
import os
import socket
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path

from youtube_mcp import auth
from youtube_mcp.config import Profile, require

PORT = 8765


def relay(listener: socket.socket) -> None:
    # A single Google redirect. Never log the request line, code or response.
    try:
        with listener.accept()[0] as peer:
            peer.settimeout(10)
            request = bytearray()
            while b"\r\n\r\n" not in request:
                block = peer.recv(4096)
                require(block and len(request) + len(block) <= 32768)
                request.extend(block)
            headers = request.split(b"\r\n\r\n", 1)[0].split(b"\r\n")
            require(
                headers[0].startswith(b"GET /?")
                and b"host: 127.0.0.1:8765" in [h.lower() for h in headers[1:]]
            )
            with socket.socket() as server:
                server.settimeout(15)
                server.connect(("127.0.0.1", PORT))
                # Drop all forwarded headers, including any cookies.
                server.sendall(
                    headers[0] + b"\r\nHost: 127.0.0.1:8765\r\nConnection: close\r\n\r\n"
                )
                while chunk := server.recv(4096):
                    peer.sendall(chunk)
    except Exception:
        return


def install(path: Path, data: dict[str, object]) -> None:
    # Publish a complete file without replacing an existing grant or following links.
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / "new"
        auth.save(tmp, data)
        os.link(tmp, path)
        tmp.unlink()
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def onboard(target: Profile, raw: bytes, callback: Path) -> None:
    require(target.mode == "stage" and target.analytics and 0 < len(raw) <= 32768)
    require(not os.path.lexists(target.state / "oauth.json"))
    with closing(
        sqlite3.connect((target.state / "publisher.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        require(
            db.execute("SELECT channel FROM binding WHERE id=1").fetchone() == (target.channel,)
        )
    with target.exclusive(), tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name in ("state", "secrets", "media"):
            (root / name).mkdir(mode=0o700)
        stage = Profile(
            target.channel, root / "state", root / "media", root / "secrets", "stage", True
        )
        auth.save(stage.secrets / "desktop.json", json.loads(raw))
        config = auth.desktop(stage)
        existing = target.secrets / "desktop.json"
        if os.path.lexists(existing):
            require(auth.desktop(target) == config)
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(callback))
            try:
                listener.listen(1)
                listener.settimeout(190)
                threading.Thread(target=relay, args=(listener,), daemon=True).start()
                auth.provision(stage, forwarded=True)
            finally:
                callback.unlink(missing_ok=True)
        record = auth.load(stage)
        if not os.path.lexists(existing):
            install(existing, {"installed": config})
        require(auth.desktop(target) == config)
        install(target.state / "oauth.json", record)


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        require(os.geteuid() == 10001 and os.getegid() == 10001)
        onboard(Profile.load(), sys.stdin.buffer.read(32769), Path("/handoff/callback.sock"))
    except Exception:
        sys.exit(
            "Consent failed. Check stopped profile, ID, file ownership, scopes and SSH forwarding. No automatic retry."
        )
    print("Verified channel and scopes. Initial grant installed. Runtime remains stopped.")
