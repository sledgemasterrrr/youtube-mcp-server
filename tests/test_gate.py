import subprocess
import sys
from dataclasses import replace
from threading import Barrier, Thread

import httpx
import pytest

from youtube_mcp import auth, jobs, maintenance, server
from youtube_mcp.api import YouTube
from youtube_mcp.config import Refused
from youtube_mcp.utils.quota import database


def test_restart_identity_and_owner_only(profile, monkeypatch):
    p = profile
    jobs.purge(p)
    marker = maintenance.begin(p)
    p = replace(profile)
    assert p.hold() == marker
    assert not any("maintenance" in name for name in server.catalog(p))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(Refused):
        maintenance.operator(p, "maintenance-end")
    with pytest.raises(Refused):
        maintenance.end(p, "old")
    with pytest.raises(Refused):
        maintenance.begin(p)
    with pytest.raises(Refused):
        jobs.approve(p, "0" * 64)
    with pytest.raises(Refused):
        jobs.preview(p, "stage", {})
    with pytest.raises(Refused):
        jobs.claim(p, "0" * 64, "upload:bad")
    monkeypatch.setattr(auth, "load", lambda p: {"expires": 0})
    with pytest.raises(Refused, match="maintenance"):
        server.dispatch(p, "verify_channel", {})
    monkeypatch.setattr(auth, "load", lambda p: {"expires": 2**40, "access_token": "fixture"})

    def read(client, method, url, **kw):
        assert method == "GET" and url.endswith("/channels") and kw["params"]["mine"] == "true"
        return httpx.Response(200, json={"items": [{"id": p.channel}]})

    monkeypatch.setattr(httpx.Client, "request", read)
    assert server.dispatch(p, "verify_channel", {}) == {"verified_channel": p.channel}
    with httpx.Client(trust_env=False) as client, pytest.raises(Refused):
        YouTube(p, client).request("PUT", "https://example.invalid")
    maintenance.end(p, marker)
    assert p.hold() is None
    new = maintenance.begin(p)
    with pytest.raises(Refused):
        maintenance.end(p, marker)
    assert p.hold() == new


def test_all_publish_routes(profile):
    jobs.purge(profile)
    maintenance.begin(profile)
    stage = replace(profile, mode="stage", fresh_channel=profile.channel)
    upload = dict(
        file="example.mp4",
        title="Example",
        category_id="22",
        made_for_kids=False,
        synthetic_media=False,
    )
    job = "a" * 64
    target = "2099-12-01T00:00:00Z"
    for p, name, args in [
        (profile, "preview_upload", upload),
        (profile, "preview_schedule", dict(stage_job_id=job, publish_at=target)),
        (profile, "execute_approved", dict(job_id=job)),
        (
            stage,
            "preview_fresh",
            dict(
                channel=stage.channel,
                sha256=job,
                publish_at=target,
                intent="NEW_PRODUCTION_PUBLIC_RELEASE",
                upload={**upload, "file": f"release-{job}.mp4"},
            ),
        ),
        (
            stage,
            "execute_fresh",
            dict(job_id=job, channel=stage.channel, publish_at=target, confirm="SCHEDULE PUBLIC"),
        ),
    ]:
        with pytest.raises(Refused, match="maintenance"):
            server.dispatch(p, name, args)


@pytest.mark.parametrize(
    "state", ["preview", "approved", "check_studio", "scheduled_processing_unverified", "unknown"]
)
def test_refuse_unresolved(profile, state):
    job = jobs.preview(profile, "stage", {"video_sha256": "a" * 64})["job_id"]
    jobs.progress(profile, job, "a" * 11, state)
    with pytest.raises(Refused):
        maintenance.begin(profile)
    assert profile.hold() is None
    assert jobs.status(profile, job)["state"] == state


def test_orphan_blocks_resume(profile):
    jobs.purge(profile)
    marker = maintenance.begin(profile)
    with database(profile) as db:
        db.execute("INSERT INTO attempts VALUES ('orphan')")
    with pytest.raises(Refused):
        maintenance.end(profile, marker)
    assert profile.hold() == marker


def test_process_crash_and_contention(profile):
    jobs.purge(profile)
    script = """import os,sys
from pathlib import Path
from youtube_mcp.config import Profile
from youtube_mcp.maintenance import begin
p=Profile(sys.argv[1], *map(Path,sys.argv[2:]),mode='schedule')
begin(p)
os._exit(17)
"""
    args = [
        sys.executable,
        "-c",
        script,
        profile.channel,
        profile.state,
        profile.media,
        profile.secrets,
    ]
    with profile.exclusive():
        busy = subprocess.run(args, capture_output=True, timeout=15)
        assert busy.returncode == 1 and b"Profile busy" in busy.stderr
    assert profile.hold() is None
    assert subprocess.run(args, timeout=15).returncode == 17
    with pytest.raises(Refused, match="maintenance"), profile.exclusive():
        pytest.fail()


def test_racing_owners(profile):
    jobs.purge(profile)
    barrier = Barrier(2)
    results = []

    def enter():
        barrier.wait(timeout=5)
        try:
            results.append(maintenance.begin(profile))
        except Refused:
            results.append(None)

    threads = [Thread(target=enter) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert profile.hold() and len(results) == 2 and set(results) == {None, profile.hold()}


def test_crash_invalid_marker(profile, monkeypatch):
    jobs.purge(profile)

    def fail(*args):
        raise OSError

    monkeypatch.setattr(maintenance, "sync_directory", fail)
    with pytest.raises(OSError):
        maintenance.begin(profile)
    assert profile.hold()
    with pytest.raises(Refused), replace(profile, channel="UC" + "b" * 22).exclusive():
        pytest.fail()
    (profile.state / "maintenance.hold").write_bytes(b"")
    with pytest.raises(Refused), profile.exclusive():
        pytest.fail()


def test_settled_ledger_and_profile_isolation(profile):
    p = profile
    sha = "a" * 64
    job = jobs.preview(p, "stage", {"video_sha256": sha})["job_id"]
    jobs.approve(p, job)
    jobs.claim(p, job, "upload:" + sha)
    jobs.progress(p, job, "a" * 11, "staged")
    marker = maintenance.begin(p)
    assert server.dispatch(p, "job_status", {"job_id": job})["state"] == "staged"
    other = p.state.parent / "separate"
    other.mkdir(mode=0o700)
    with replace(p, state=other, channel="UC" + "b" * 22).exclusive():
        pass
    maintenance.end(p, marker)
    with database(p) as db:
        assert db.execute("SELECT fingerprint FROM attempts").fetchall()[0][0] == "upload:" + sha


def test_held_health_requires_bearer(profile):
    import secrets

    from starlette.testclient import TestClient

    jobs.purge(profile)
    marker = maintenance.begin(profile)
    token = secrets.token_hex(32)
    path = profile.secrets / "mcp.token"
    path.write_text(token)
    path.chmod(0o600)
    with TestClient(server.PrivateHTTP(profile, 8000), base_url="http://localhost:8000") as client:
        assert client.get("/health").status_code == 401
        assert (
            client.get("/health", headers={"Authorization": "Bearer " + token}).status_code == 204
        )
    assert profile.hold() == marker
