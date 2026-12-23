"""Initial consent and explicit offline grant maintenance. No TCP listener outside the container's loopback namespace."""

import json
import logging
import os
import socket
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import httpx

from youtube_mcp import auth
from youtube_mcp.api import YouTube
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


def grant(stage: Profile, callback: Path) -> None:
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(callback))
        try:
            listener.listen(1)
            listener.settimeout(190)
            threading.Thread(target=relay, args=(listener,), daemon=True).start()
            auth.provision(stage, forwarded=True)
        finally:
            callback.unlink(missing_ok=True)


def rotate(target: Profile, action: str, callback: Path, vault: Path) -> None:
    require(target.mode in {"stage", "schedule"} and target.analytics)
    require(action in {"renew", "upgrade", "restore"})
    require(action != "upgrade" or target.mode == "stage")
    require(vault.resolve(strict=True) == vault and vault.is_dir())
    require(vault.stat().st_uid == os.geteuid() and not vault.stat().st_mode & 0o077)
    backup = vault / "oauth.json"
    active = target.state / "oauth.json"
    require(active.is_file() and not active.is_symlink())
    with (
        target.exclusive(),
        closing(
            sqlite3.connect((target.state / "publisher.sqlite").as_uri() + "?mode=ro", uri=True)
        ) as db,
    ):
        require(
            db.execute("SELECT channel FROM binding WHERE id=1").fetchone() == (target.channel,)
        )
        require(
            not db.execute(
                "SELECT 1 FROM jobs WHERE state IN ('approved','check_studio')"
            ).fetchone()
        )
        if action == "restore":
            from youtube_mcp.config import secret

            active_scopes = json.loads(secret(active))["scopes"]
            if active_scopes == auth.scopes(replace(target, mode="schedule")):
                target = replace(target, mode="schedule")
        old = auth.load(target)
        mode = "schedule" if action == "upgrade" else target.mode
        if action == "restore":
            require(not os.path.lexists(vault / "before-restore.json"))
            saved = json.loads(secret(backup))
            mode = (
                "stage"
                if saved["scopes"] == auth.scopes(replace(target, mode="stage"))
                else "schedule"
            )
            require(mode == target.mode or target.mode == "schedule")
            saved = auth.load(replace(target, state=vault, mode=mode))
        else:
            require(not os.path.lexists(backup))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("state", "media", "secrets"):
                (root / name).mkdir(mode=0o700)
            candidate = Profile(
                target.channel, root / "state", root / "media", root / "secrets", mode, True
            )
            auth.save(candidate.secrets / "desktop.json", {"installed": auth.desktop(target)})
            if action == "restore":
                auth.save(candidate.state / "oauth.json", saved)
            else:
                grant(candidate, callback)
            # Prove the refresh grant independently of the short-lived login token.
            record = auth.load(candidate)
            record.pop("access_token", None)
            record.pop("expires", None)
            auth.save(candidate.state / "oauth.json", record)
            with httpx.Client(trust_env=False, timeout=30) as http:
                YouTube(candidate, http).verify()
            verified = auth.load(candidate)
            require(auth.load(target) == old)
            install(vault / "before-restore.json" if action == "restore" else backup, old)
            auth.save(active, verified)
            require(auth.load(replace(target, mode=mode)) == verified)
            print(f"Verified and installed. Required mode: {mode}. Runtime remains stopped.")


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
        grant(stage, callback)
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
        if len(sys.argv) == 2:
            rotate(Profile.load(), sys.argv[1], Path("/handoff/callback.sock"), Path("/rollback"))
            sys.exit(0)
        require(len(sys.argv) == 1)
        onboard(Profile.load(), sys.stdin.buffer.read(32769), Path("/handoff/callback.sock"))
    except Exception:
        sys.exit(
            "Consent failed. Check stopped profile, ID, file ownership, scopes and SSH forwarding. No automatic retry."
        )
    print("Verified channel and scopes. Initial grant installed. Runtime remains stopped.")
