"""Linux owner-review snapshot only. No update, network client or Docker socket mount."""

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

REPO = "sledgemasterrrr/youtube-mcp-server"
IMAGE = "ghcr.io/" + REPO
FIELDS = (
    ".Id",
    ".Image",
    'index .Config.Labels "com.docker.compose.project"',
    'index .Config.Labels "com.docker.compose.service"',
    'index .Config.Labels "com.docker.compose.config-hash"',
    ".State.Status",
    ".State.Health.Status",
    ".HostConfig.ReadonlyRootfs",
    ".HostConfig.Privileged",
    ".Mounts",
)
FORMAT = "\n".join("{{json (" + key + ")}}" for key in FIELDS)


def require(ok):
    if not ok:
        raise ValueError("hold")


def release(r):
    # Independent, trusted operator records. This is consistency checking, not attestation.
    sha, digest = r["main"], r["summary_digest"]
    require(re.fullmatch("[0-9a-f]{40}", sha) and re.fullmatch("sha256:[0-9a-f]{64}", digest))
    require(r["protected"] is True and r["workflow"] == ".github/workflows/checks.yml")
    require(
        r["repo"] == REPO and r["branch"] == "main" and r["event"] in ("push", "workflow_dispatch")
    )
    require(r["checks"] == r["release"] == r["conclusion"] == "success")
    require(r["head"] == r["revision"] == sha and r["source"] == "https://github.com/" + REPO)
    require(all(type(r[k]) is int and r[k] > 0 for k in ("run", "attempt")))
    require(r["tag"] == f"{IMAGE}:sha-{sha}-{r['run']}.{r['attempt']}")
    require(r["tag_digest"] == r["stable_digest"] == digest)
    return IMAGE + "@" + digest


def inspect_local(command):
    return subprocess.run(  # noqa: S603
        command,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"},
    ).stdout


def idle(state, channel):
    lock, db = state / "publisher.lock", state / "publisher.sqlite"
    for path in (lock, db):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    with os.fdopen(os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(os.path.samestat(os.fstat(handle.fileno()), lock.lstat()))
        require(not any(state.glob("publisher.sqlite-*")))
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0)) as con:
            con.execute("PRAGMA trusted_schema=OFF")
            con.execute("BEGIN")
            require(con.execute("PRAGMA journal_mode").fetchone() == ("delete",))
            require(con.execute("SELECT id,channel FROM binding").fetchall() == [(1, channel)])
            keys = set()
            for job, plan, status, video in con.execute("SELECT id,plan,state,video FROM jobs"):
                require(hashlib.sha256(plan.encode()).hexdigest() == job)
                p = json.loads(plan)
                require(p["channel"] == channel and re.fullmatch("[A-Za-z0-9_-]{11}", video))
                require(
                    (p["action"], status)
                    in {
                        ("stage", "staged"),
                        ("fresh", "scheduled_processed"),
                        ("schedule", "scheduled"),
                    }
                )
                if status == "scheduled":
                    keys.add("schedule:" + p["stage_job_id"])
                else:
                    keys.add("upload:" + p["video_sha256"])
                if status == "scheduled_processed":
                    keys.add("fresh-slot:" + p["publish_at"])
            require(keys == {row[0] for row in con.execute("SELECT fingerprint FROM attempts")})


def review(data, run=inspect_local):
    try:
        target = release(data["release"])
        b = data["baseline"]
        service = b["service"]
        require(service in ("profile-a", "profile-b", "profile-c"))
        require(re.fullmatch("UC[A-Za-z0-9_-]{22}", b["channel"]))
        require(all(re.fullmatch("[0-9a-f]{64}", b[k]) for k in ("container", "config")))
        require(re.fullmatch("sha256:[0-9a-f]{64}", b["image_id"]))
        root = Path(b["root"])
        require(root.is_absolute() and root.resolve(strict=True) == root)
        slot = root / service[-1]
        mounts = {
            ("/" + name, str(slot / name), name == "state")
            for name in ("state", "media", "secrets")
        }
        require(all(Path(src).resolve(strict=True) == Path(src) for _, src, _ in mounts))
        command = ("/usr/bin/docker", "container", "inspect", "--format", FORMAT, b["container"])
        result = [json.loads(line) for line in run(command).splitlines()]
        require(
            result[:-1]
            == [
                b["container"],
                b["image_id"],
                "private-youtube",
                service,
                b["config"],
                "running",
                "healthy",
                True,
                False,
            ]
        )
        actual = result[-1]
        require(len(actual) == 3 and all(m["Type"] == "bind" for m in actual))
        require({(m["Destination"], m["Source"], m["RW"]) for m in actual} == mounts)
        idle(slot / "state", b["channel"])
        return "OWNER REVIEW ONLY " + target
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        RuntimeError,
        OSError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ):
        return "HOLD"


if __name__ == "__main__":
    try:
        decision = review(json.load(sys.stdin))
    except (ValueError, OSError, RecursionError):
        decision = "HOLD"
    print(decision)
    sys.exit(int(decision == "HOLD"))
