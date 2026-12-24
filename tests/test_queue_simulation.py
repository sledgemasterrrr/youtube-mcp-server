import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from tests.queue_simulation import Intent, digest, execute, setup
from tests.test_queue_review import CHANNEL, FIRST, NOW, SECOND, B, review, row


class Crash(BaseException):
    pass


class Fake:
    def __init__(self, sources):
        self.rows = [row(s) for s in sources]
        self.calls = []
        self.fail = 0
        self.error = ""
        self.after_read = lambda: None

    def snapshot(self):
        self.after_read()
        return CHANNEL, deepcopy(self.rows)

    def replace_status(self, video, if_match, status, guard):
        guard()
        self.calls.append((video, if_match, status))
        current = next(r for r in self.rows if r["id"] == video)
        assert current["etag"] == if_match
        assert "containsSyntheticMedia" not in status
        current["etag"] += "2"
        current["status"].pop("publishAt")
        current["status"].update(status)
        echo = dict(
            id=video,
            etag=current["etag"],
            status={**current["status"], "containsSyntheticMedia": True},
        )
        if len(self.calls) == self.fail:
            if self.error == "crash":
                raise Crash
            if self.error == "lost":
                raise TimeoutError
            if self.error == "echo":
                echo["status"]["containsSyntheticMedia"] = False
            if self.error == "missing":
                echo["status"].pop("containsSyntheticMedia")
            if self.error == "id":
                echo["id"] = "z" * 11
            if self.error == "metadata":
                current["snippet"]["title"] = "changed"
        return echo


def issue(path, intent, nonce="fixture", purpose=None, expires=None):
    # Fixture authority is independent of execute. No issuance method on the executor.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO decisions VALUES (?,?,?,?,?)",
            (
                nonce,
                digest(intent),
                purpose or intent.plan.action,
                NOW.isoformat(),
                (expires or intent.plan.expires).isoformat(),
            ),
        )


def case(tmp_path, action="reschedule", purpose=None, expires=None):
    path = tmp_path / "simulation.sqlite"
    setup(path)
    sources = (FIRST, SECOND) if action == "swap" else (FIRST,)
    fake = Fake(sources)
    intent = Intent(
        review(
            CHANNEL,
            action,
            sources,
            fake.rows,
            NOW,
            NOW,
            target=B if action == "reschedule" else None,
        ),
        (True,) * len(sources),
    )
    issue(path, intent, purpose=purpose, expires=expires)
    return path, intent, fake


def run(path, intent, fake, nonce="fixture", clock=lambda: NOW):
    return execute(path, intent, nonce, fake, clock)


@pytest.mark.parametrize("action", ["post_now", "reschedule", "swap"])
def test_success_once(tmp_path, action):
    path, intent, fake = case(tmp_path, action, "PUBLIC NOW" if action == "post_now" else None)
    assert run(path, intent, fake) == "confirmed"
    assert run(path, intent, fake) == "refused"
    assert len(fake.calls) == len(intent.plan.changes)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(receipt) FROM legs").fetchone()[0] == len(fake.calls)
    if action == "post_now":
        assert fake.calls[0][2]["privacyStatus"] == "public" and "publishAt" not in fake.calls[0][2]


@pytest.mark.parametrize("leg", [1, 2])
@pytest.mark.parametrize("error", ["lost", "crash", "missing", "echo", "metadata", "id"])
def test_ambiguous_never_repeat(tmp_path, leg, error):
    path, intent, fake = case(tmp_path, "swap")
    fake.fail, fake.error = leg, error
    expected = "held" if leg == 1 else "partial_recovery"
    if error == "crash":
        with pytest.raises(Crash):
            run(path, intent, fake)
    else:
        assert run(path, intent, fake) == expected
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT state FROM attempts").fetchone() == (expected,)
        assert db.execute("SELECT count(*), count(receipt) FROM legs").fetchone() == (leg, leg - 1)
    assert run(path, intent, fake) == "refused"
    assert len(fake.calls) == leg


def test_concurrent(tmp_path):
    args = case(tmp_path)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: run(*args), range(4)))
    assert sorted(results) == ["confirmed"] + ["refused"] * 3
    assert len(args[2].calls) == 1


def test_exact_and_stale(tmp_path):
    path, intent, fake = case(tmp_path)
    assert run(path, replace(intent, disclosures=(False,)), fake) == "refused"
    assert run(path, intent, fake, clock=lambda: intent.plan.expires) == "refused"
    assert run(path, intent, fake, "unknown") == "refused"
    fake.rows[0]["etag"] = "stale"
    assert run(path, intent, fake) == "held"
    assert not fake.calls


@pytest.mark.parametrize("action", ["post_now", "trash"])
def test_no_implicit_release_or_trash(tmp_path, action):
    args = case(tmp_path, action)
    assert run(*args) == "refused"
    assert not args[2].calls


def test_expiry_during_read(tmp_path):
    path, intent, fake = case(tmp_path, expires=NOW + timedelta(seconds=10))
    times = [NOW]
    fake.after_read = lambda: times.append(NOW + timedelta(seconds=11))
    assert run(path, intent, fake, clock=lambda: times[-1]) == "held"
    assert not fake.calls


def test_sample_and_conflicting_slot(tmp_path):
    path, intent, fake = case(tmp_path)
    change = intent.plan.changes[0]
    bad = replace(change, source=replace(FIRST, provenance="test"))
    sample = replace(intent, plan=replace(intent.plan, changes=(bad,)))
    issue(path, sample, "bad")
    assert run(path, sample, fake, "bad") == "refused"
    fake.rows.append(row(SECOND))
    assert run(path, intent, fake) == "held"
    other = replace(
        intent,
        plan=replace(intent.plan, changes=(replace(change, target="2030-01-05T00:00:00.000Z"),)),
    )
    issue(path, other, "new")
    assert run(path, other, fake, "new") == "refused"
    assert not fake.calls


def test_expired_slot_even_with_fresh_decision(tmp_path):
    path, intent, fake = case(tmp_path)
    expired = replace(intent.plan.changes[0], target="2029-12-31T23:59:00.000Z")
    invalid = replace(intent, plan=replace(intent.plan, changes=(expired,)))
    issue(path, invalid, "expired")
    assert run(path, invalid, fake, "expired") == "refused"
    assert not fake.calls


def test_bad_second_leg_blocks_first(tmp_path):
    path, intent, fake = case(tmp_path, "swap")
    fake.rows[1]["status"]["unknownField"] = True
    plan = review(CHANNEL, "swap", (FIRST, SECOND), fake.rows, NOW, NOW)
    invalid = replace(intent, plan=plan)
    issue(path, invalid, "unexpected")
    assert run(path, invalid, fake, "unexpected") == "held"
    assert not fake.calls


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "post_now",
        "swap",
        "scope",
        "wrong_identity",
        "low_budget",
        "foreign",
        "unquoted",
        "conflict",
        "timeout",
        "redirect",
        "lost_disclosure",
        "drift",
        "partial",
        "unreviewed",
        "delete",
        "upload",
        "missing",
    ],
)
def test_conditional_protocol(tmp_path, profile, fault):
    import json

    import httpx

    from tests.queue_simulation import conditional_edit
    from youtube_mcp.config import Refused

    action = (
        "swap"
        if fault in {"swap", "partial", "low_budget"}
        else "post_now"
        if fault == "post_now"
        else "reschedule"
    )
    sources = tuple(
        replace(s, etag=s.etag if fault == "unquoted" else f'"{s.etag}"')
        for s in ((FIRST, SECOND) if action == "swap" else (FIRST,))
    )
    fake = Fake(sources)
    plan = review(
        CHANNEL, action, sources, fake.rows, NOW, NOW, target=B if action == "reschedule" else None
    )
    path = tmp_path / "ledger.sqlite"
    setup(path)
    intent = Intent(plan, (True,) * len(sources))
    issue(path, intent, purpose="PUBLIC NOW" if action == "post_now" else action)
    p = replace(profile, analytics=False, mode="stage" if fault == "scope" else "schedule")
    if fault == "low_budget":
        p = replace(p, units=80)
    writes = []
    reads = []

    def http(request):
        assert request.url.host == "youtube.googleapis.com"
        assert request.headers["authorization"].startswith("Bearer ")
        if request.method == "GET":
            reads.append(request.url.path)
            if request.url.path == "/youtube/v3/channels":
                assert request.url.params["mine"] == "true"
                return httpx.Response(
                    200, json={"items": [{"id": "other" if fault == "wrong_identity" else CHANNEL}]}
                )
            assert request.url.path == "/youtube/v3/videos"
            assert request.url.params["part"] == "snippet,status"
            rows = deepcopy(fake.rows)
            if fault == "foreign":
                rows[0]["snippet"]["channelId"] = "other"
            if writes and fault == "drift":
                rows[0]["status"]["embeddable"] = False
            return httpx.Response(200, json={"items": rows})
        writes.append(request.method)
        assert request.method == "PUT" and request.url.path == "/youtube/v3/videos"
        assert dict(request.url.params) == {"part": "status"}
        payload = json.loads(request.content)
        assert set(payload) == {"id", "status"}
        current = next(v for v in fake.rows if v["id"] == payload["id"])
        assert request.headers["If-Match"] == current["etag"]
        assert "containsSyntheticMedia" not in payload["status"]
        assert payload["status"]["publicStatsViewable"] is False
        assert payload["status"]["embeddable"] is True
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM legs WHERE receipt IS NULL").fetchone() == (1,)
        if fault == "conflict" or (fault == "partial" and len(writes) == 2):
            return httpx.Response(412)
        if fault == "redirect":
            return httpx.Response(307, headers={"Location": "https://example.invalid/"})
        current["etag"] = '"next-version"'
        current["status"].pop("publishAt")
        current["status"].update(payload["status"])
        if fault == "timeout":
            raise httpx.ReadTimeout("synthetic")
        echo = deepcopy(current)
        if fault != "lost_disclosure":
            echo["status"]["containsSyntheticMedia"] = True
        return httpx.Response(200, json=echo)

    if fault in {"delete", "upload"}:
        intent = replace(intent, plan=replace(plan, action=fault))
    if fault == "unreviewed":
        intent = replace(intent, disclosures=(False,))

    def invoke():
        return conditional_edit(
            path,
            intent,
            "fixture",
            p,
            httpx.MockTransport(http),
            lambda: None if fault == "missing" else tuple(s.video for s in sources),
            lambda: NOW,
        )

    if fault in {"scope", "delete", "upload"}:
        with pytest.raises(Refused):
            invoke()
        assert not reads and not writes
        return
    expected = {
        "ok": "confirmed",
        "post_now": "confirmed",
        "swap": "confirmed",
        "partial": "partial_recovery",
        "unreviewed": "refused",
    }.get(fault, "held")
    assert invoke() == expected
    before = len(reads)
    assert invoke() == "refused"
    assert len(reads) == before
    assert len(writes) == (
        0
        if fault in {"low_budget", "wrong_identity", "foreign", "unquoted", "missing", "unreviewed"}
        else len(sources)
    )
