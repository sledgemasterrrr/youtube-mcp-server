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

    def replace_status(self, video, if_match, status):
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
