import json
import sqlite3

import httpx
import pytest

from tests import test_standing_policy
from tests.standing_policy import digest
from tests.test_fresh import case
from youtube_mcp import jobs, server, standing
from youtube_mcp.config import Refused


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "long_final",
        "expired_final",
        "long_lost",
        "expired_start",
        "lost",
        "disabled",
        "old",
        "held",
        "stop",
        "collision",
        "manual",
        "stale",
        "slow",
        "missing",
    ],
)
def test_live_boundary_synthetic(profile, monkeypatch, fault):
    if fault in ("long_final", "expired_final", "long_lost"):
        monkeypatch.setattr("youtube_mcp.media.CHUNK", 24)
    p, api, r, args, calls, clock = case(profile, monkeypatch, failure=fault)
    monkeypatch.setattr(server, "YouTube", lambda *args: api)
    lab = test_standing_policy.TestStanding()
    lab.setUp()
    lab.doCleanups()
    start = clock[0] - 100 if fault != "old" else clock[0]
    lab.lease.update(start=start, end=start + 86400, jobs=[r.job_id])
    lid = digest(lab.lease)
    for proof in (lab.claim, lab.census):
        proof.update(lease=lid, job=r.job_id, media=args["sha256"], slot=args["publish_at"])
    lab.claim["issued"] = clock[0]
    lab.census.update(checked=clock[0], held=fault == "held")
    pins = dict(
        profiles={ch: [v.hex() for v in k] for ch, k in lab.pins.items()}, active=lid, since=start
    )
    if fault != "missing":
        path = p.secrets / "standing.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(pins))
    if fault != "disabled":
        monkeypatch.setenv("YT_STANDING_CHANNEL", p.channel)
    if fault == "stop":
        sig = lab.sign(0, "stop", dict(channel=p.channel, lease=lid, event="stop"))
        server.dispatch(p, "stop_standing", dict(lease=lid, signature=sig.hex()))
    if fault == "stale":
        clock[0] += 31
    if fault == "manual":
        jobs.approve(p, r.job_id)
    if fault == "collision":
        with standing.database(p) as db:
            db.execute("INSERT INTO attempts VALUES(?)", ("fresh-slot:" + args["publish_at"],))
    data = dict(lease=lab.lease, claim=lab.claim, census=lab.census)
    data["signatures"] = {
        role: lab.sign(i, role, obj).hex() for i, (role, obj) in enumerate(data.items())
    }

    def submit():
        return server.dispatch(p, "execute_standing", dict(**r.model_dump(), proof=data))

    if fault == "expired_start":
        upload = api.upload

        def delayed(*a, **kw):
            clock[0] += 31
            return upload(*a, **kw)

        monkeypatch.setattr(api, "upload", delayed)
    if fault in ("ok", "long_final"):
        assert submit()["state"] == "scheduled_processing_unverified"
    else:
        with pytest.raises((Refused, httpx.ReadTimeout, FileNotFoundError, sqlite3.IntegrityError)):
            submit()
    if fault in ("ok", "lost", "slow", "long_final", "expired_final", "long_lost", "expired_start"):
        assert submit()["state"] == (
            "scheduled_processing_unverified" if fault in ("ok", "long_final") else "check_studio"
        )
        assert calls.count("POST") == (0 if fault == "expired_start" else 1)
        if fault in ("long_final", "expired_final", "long_lost"):
            assert calls.count("PUT") == (1 if fault == "expired_final" else 2)
    else:
        assert "POST" not in calls
        assert jobs.status(p, r.job_id)["state"] == ("approved" if fault == "manual" else "preview")
