import fcntl
import json
import sqlite3
from contextlib import closing

import pytest

from deploy.maintenance import FORMAT, IMAGE, REPO, review


@pytest.fixture
def sample(tmp_path):
    slot = tmp_path / "a"
    state = slot / "state"
    mounts = []
    for name in ("state", "media", "secrets"):
        (slot / name).mkdir(parents=True)
        mounts.append(
            dict(Destination="/" + name, Source=str(slot / name), RW=name == "state", Type="bind")
        )
    (state / "publisher.lock").touch()
    channel = "UC" + "a" * 22
    with closing(sqlite3.connect(state / "publisher.sqlite")) as db:
        db.executescript(
            "CREATE TABLE binding(id,channel); CREATE TABLE jobs(id,plan,state,video); CREATE TABLE attempts(fingerprint);"
        )
        db.execute("INSERT INTO binding VALUES (1,?)", (channel,))
        db.commit()
    sha = "a" * 40
    digest = "sha256:" + "b" * 64
    release = dict(
        main=sha,
        head=sha,
        revision=sha,
        summary_digest=digest,
        stable_digest=digest,
        tag_digest=digest,
        protected=True,
        workflow=".github/workflows/checks.yml",
        source="https://github.com/" + REPO,
        repo=REPO,
        branch="main",
        event="push",
        checks="success",
        release="success",
        conclusion="success",
        run=2,
        attempt=1,
        tag=f"{IMAGE}:sha-{sha}-2.1",
    )
    b = dict(
        channel=channel,
        root=str(tmp_path),
        service="profile-a",
        container="c" * 64,
        image_id="sha256:" + "d" * 64,
        config="e" * 64,
    )
    fields = [
        b["container"],
        b["image_id"],
        "private-youtube",
        "profile-a",
        b["config"],
        "running",
        "healthy",
        True,
        False,
        mounts,
    ]

    def runner(cmd):
        assert cmd == ("/usr/bin/docker", "container", "inspect", "--format", FORMAT, "c" * 64)
        assert ".Env" not in FORMAT
        return "\n".join(map(json.dumps, fields))

    return dict(release=release, baseline=b), runner, state, fields


def test_only_review(sample):
    data, run, state, _ = sample
    assert review(data, run) == "OWNER REVIEW ONLY " + IMAGE + "@" + "sha256:" + "b" * 64
    with (state / "publisher.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert review(data, run) == "HOLD"


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("protected", False),
        ("release", "failure"),
        ("source", "other"),
        ("revision", "b" * 40),
        ("tag_digest", "sha256:" + "a" * 64),
        ("attempt", 2),
    ],
)
def test_invalid_evidence(sample, key, bad):
    data, _, _, _ = sample
    data["release"][key] = bad
    assert review(data, pytest.fail) == "HOLD"


@pytest.mark.parametrize(
    ("field", "bad"),
    [(1, "sha256:" + "f" * 64), (3, "profile-c"), (4, "a" * 64), (6, "unhealthy"), (9, [])],
)
def test_drift(sample, field, bad):
    data, run, _, fields = sample
    fields[field] = bad
    assert review(data, run) == "HOLD"
    data["baseline"]["service"] = "other"
    assert review(data, pytest.fail) == "HOLD"


@pytest.mark.parametrize(
    "status", ["approved", "check_studio", "scheduled_processing_unverified", "unexpected", None]
)
def test_pending_or_purged(sample, status):
    import hashlib

    data, run, state, _ = sample
    with closing(sqlite3.connect(state / "publisher.sqlite")) as db:
        plan = json.dumps(
            dict(
                channel=data["baseline"]["channel"],
                action="fresh",
                video_sha256="f" * 64,
                publish_at="target",
            )
        )
        if status:
            db.execute(
                "INSERT INTO jobs VALUES (?,?,?,?)",
                (hashlib.sha256(plan.encode()).hexdigest(), plan, status, "a" * 11),
            )
        db.executemany(
            "INSERT INTO attempts VALUES (?)", [("upload:" + "f" * 64,), ("fresh-slot:target",)]
        )
        db.commit()
    assert review(data, run) == "HOLD"
