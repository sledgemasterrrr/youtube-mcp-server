import sqlite3
import unittest
from datetime import UTC, datetime

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.standing_policy import canonical, digest, init, pause, reserve_fixture


class TestStanding(unittest.TestCase):
    def setUp(self):
        self.keys = {"UC" + x * 22: [Ed25519PrivateKey.generate() for _ in range(3)] for x in "abc"}
        self.pins = {
            ch: [k.public_key().public_bytes_raw() for k in keys] for ch, keys in self.keys.items()
        }
        self.ch = next(iter(self.pins))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        init(self.db)
        self.now = 2000000000
        self.media = "a" * 64
        slot = datetime.fromtimestamp(self.now + 7200, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.plan = dict(
            channel=self.ch,
            action="fresh",
            metadata=dict(
                file="release-" + self.media + ".mp4",
                title="Field report",
                thumbnail=None,
                category_id="28",
                tags=[],
                description="",
                made_for_kids=False,
                synthetic_media=True,
            ),
            video_sha256=self.media,
            privacy="private",
            notify_subscribers=False,
            intent="NEW_PRODUCTION_PUBLIC_RELEASE",
            publish_at=slot,
        )
        self.lease = dict(
            channel=self.ch,
            start=self.now - 100,
            end=self.now + 86400,
            limit=1,
            horizon=86400,
            jobs=[digest(self.plan)],
            purpose="standing-fresh-production-v1",
        )
        link = dict(
            channel=self.ch,
            lease=digest(self.lease),
            job=digest(self.plan),
            media=self.media,
            slot=slot,
            id="b" * 64,
        )
        self.claim = dict(**link, issued=self.now - 10, state="durably_reserved_new_production")
        self.census = dict(
            **link,
            checked=self.now - 5,
            complete=True,
            evidence="c" * 64,
            conflict=False,
            held=False,
            prior_attempt=False,
        )

    def sign(self, i, role, obj):
        return self.keys[self.ch][i].sign(
            b"publisher/standing/v1/" + role.encode() + b"\0" + canonical(obj)
        )

    def attempt(self, **kwargs):
        signatures = {
            r: self.sign(i, r, d)
            for i, (r, d) in enumerate(
                (("lease", self.lease), ("claim", self.claim), ("census", self.census))
            )
        }
        args = dict(
            now=self.now,
            created=self.now - 20,
            local_state="preview",
            media_sha=self.media,
            enabled=True,
        )
        args.update(kwargs)
        return reserve_fixture(
            self.db,
            self.pins,
            self.ch,
            self.plan,
            self.lease,
            self.claim,
            self.census,
            signatures,
            **args,
        )

    def test_once(self):
        self.assertEqual(self.attempt(), "simulation_held")
        with self.assertRaises(ValueError):
            self.attempt()

    def test_pause(self):
        lid = digest(self.lease)
        sig = self.sign(0, "stop", dict(channel=self.ch, lease=lid, event="stop"))
        pause(self.db, self.pins[self.ch][0], self.ch, lid, sig, self.now)
        with self.assertRaises(ValueError):
            self.attempt()

    def test_local(self):
        for change in [
            dict(enabled=False),
            dict(created=self.now - 101),
            dict(now=self.now + 31),
            dict(media_sha="f" * 64),
            dict(local_state="approved"),
            dict(local_state="held"),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.attempt(**change)

    def test_bad_census(self):
        for flag in ("held", "conflict", "prior_attempt", "complete"):
            self.census[flag] = not self.census[flag]
            with self.assertRaises(ValueError):
                self.attempt()
            self.census[flag] = not self.census[flag]

    def test_metadata(self):
        self.plan["metadata"]["title"] = "different"
        with self.assertRaises(ValueError):
            self.attempt()

    def test_foreign_key(self):
        self.pins[self.ch][1] = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        with self.assertRaises(InvalidSignature):
            self.attempt()

    def test_bad_slot(self):
        self.claim["slot"] = "2099-01-01T00:00:00Z"
        with self.assertRaises(ValueError):
            self.attempt()

    def test_stale_or_excessive_lease(self):
        for key, value in (("limit", 11), ("end", self.now), ("horizon", 3600)):
            old = self.lease[key]
            self.lease[key] = value
            self.claim["lease"] = self.census["lease"] = digest(self.lease)
            with self.assertRaises(ValueError):
                self.attempt()
            self.lease[key] = old

    def test_signed_fixture_refused(self):
        self.plan["metadata"]["title"] = "Test card"
        self.lease["jobs"] = [digest(self.plan)]
        self.claim["lease"] = self.census["lease"] = digest(self.lease)
        self.claim["job"] = self.census["job"] = digest(self.plan)
        with self.assertRaises(ValueError):
            self.attempt()


def test_publisher_preview_remains_manual(profile, monkeypatch):
    import pytest

    from tests.test_fresh import case
    from youtube_mcp import jobs
    from youtube_mcp.config import Refused
    from youtube_mcp.tools import fresh

    p, api, request, args, calls, clock = case(profile, monkeypatch)
    row = jobs.status(p, request.job_id)
    assert digest(row["plan"]) == request.job_id
    lab = TestStanding()
    lab.setUp()
    try:
        lab.plan = row["plan"]
        lab.media = args["sha256"]
        lab.now = clock[0] + 20
        lab.lease.update(start=lab.now - 100, end=lab.now + 86400, jobs=[request.job_id])
        for proof in (lab.claim, lab.census):
            proof.update(
                lease=digest(lab.lease),
                job=request.job_id,
                media=lab.media,
                slot=args["publish_at"],
            )
        lab.claim["issued"] = lab.now - 10
        lab.census["checked"] = lab.now - 5
        assert lab.attempt() == "simulation_held"
        assert jobs.status(p, request.job_id) == row
        with pytest.raises(Refused):
            fresh.execute(api, request)
        assert not calls
    finally:
        lab.doCleanups()
