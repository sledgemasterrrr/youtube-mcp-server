import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from tests.test_management import fixture
from youtube_mcp import qualification as q
from youtube_mcp.config import Refused
from youtube_mcp.server import catalog
from youtube_mcp.tools.queue_review import preserved


@pytest.fixture
def lab(profile, monkeypatch):
    p, pin, item = fixture(profile)
    item["snippet"]["title"] = q.TITLE
    pin = replace(pin, preserved_digest=preserved(item, p.channel, pin.video))
    dbpath = p.state / "publisher.sqlite"
    with closing(sqlite3.connect(dbpath)) as db, db:
        db.execute("CREATE TABLE binding(id,channel)")
        db.execute("INSERT INTO binding VALUES(1,?)", (p.channel,))
    lab = SimpleNamespace(
        p=p,
        pin=pin,
        item=item,
        db=dbpath,
        now=1000,
        fault="",
        writes=0,
        answers=[pin.video, q.PHRASE],
    )
    tty = SimpleNamespace(isatty=lambda: True, fileno=lambda: 1)
    monkeypatch.setattr(q, "sys", SimpleNamespace(stdin=tty, stdout=tty))
    monkeypatch.setattr(q.os, "ttyname", lambda fd: "fixture")
    monkeypatch.setattr(q, "time", SimpleNamespace(time=lambda: lab.now))
    monkeypatch.setattr("builtins.input", lambda prompt: lab.answers.pop(0))

    def send(req):
        assert req.url.host == "youtube.googleapis.com" and req.url.scheme == "https"
        assert "authorization" not in req.headers
        if req.method == "GET":
            if req.url.path.endswith("/channels"):
                return httpx.Response(200, json={"items": [{"id": p.channel}]})
            assert req.url.params["id"] == pin.video
            return httpx.Response(200, json={"items": [item]})
        lab.writes += 1
        assert req.method == "PUT" and req.url.path == "/youtube/v3/videos"
        assert dict(req.url.params) == {"part": "status"} and req.headers["If-Match"] == pin.etag
        assert state(lab) == "held_offline"
        assert json.loads(req.content) == {
            "id": pin.video,
            "status": {
                "privacyStatus": "private",
                "license": "youtube",
                "publicStatsViewable": False,
                "selfDeclaredMadeForKids": False,
                "embeddable": False,
            },
        }
        if lab.fault == "redirect":
            return httpx.Response(307, headers={"location": "https://example.invalid"})
        if lab.fault == "conflict":
            return httpx.Response(412)
        item["status"]["embeddable"] = False
        item["etag"] = '"updated"'
        if lab.fault == "lost":
            raise httpx.ReadTimeout("fixture")
        if lab.fault == "drift":
            item["snippet"]["title"] = "changed"
        if lab.fault == "crash":
            raise SystemExit
        return httpx.Response(
            200,
            json={
                **item,
                "status": {**item["status"], "containsSyntheticMedia": lab.fault != "disclosure"},
            },
        )

    lab.transport = httpx.MockTransport(send)
    return lab


def state(lab):
    with closing(sqlite3.connect(lab.db)) as db:
        return db.execute("SELECT state FROM offline_private_decision").fetchone()[0]


def approve(lab):
    return q.operator_decision(lab.p, lab.pin, lab.transport, disclosure=True, enabled=True)


def run(lab, nonce):
    return q.rehearse(lab.p, lab.pin, lab.transport, nonce, disclosure=True, enabled=True)


@pytest.mark.parametrize(
    "fault", ["", "redirect", "conflict", "lost", "drift", "disclosure", "crash"]
)
def test_atomic_edit(lab, fault):
    lab.fault = fault
    nonce = approve(lab)
    before = json.loads(json.dumps(lab.item))
    expected = "held_offline" if fault else "verified_offline"
    if fault == "crash":
        with pytest.raises(SystemExit):
            run(lab, nonce)
    else:
        assert run(lab, nonce) == expected
    assert state(lab) == expected
    lab.item.update(before)
    with pytest.raises(Refused):
        run(lab, nonce)
    assert lab.writes == 1


def test_concurrent(lab):
    nonce = approve(lab)

    def attempt(_):
        try:
            return run(lab, nonce)
        except Refused:
            return "blocked"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["blocked", "verified_offline"]
    assert lab.writes == 1


@pytest.mark.parametrize(
    "fault",
    [
        "terminal",
        "phrase",
        "id",
        "stage",
        "public",
        "scheduled",
        "title",
        "binding",
        "disabled",
        "network",
    ],
)
def test_rejection(lab, fault):
    if fault == "terminal":
        q.sys.stdin.isatty = lambda: False
    if fault == "phrase":
        lab.answers[1] = "yes"
    if fault == "id":
        lab.answers[0] = "other"
    if fault == "stage":
        lab.p = replace(lab.p, mode="stage")
    if fault == "public":
        lab.item["status"]["privacyStatus"] = "public"
    if fault == "scheduled":
        lab.item["status"]["publishAt"] = "2099-01-01T00:00:00Z"
    if fault == "title":
        lab.item["snippet"]["title"] = "Production"
    if fault == "binding":
        with closing(sqlite3.connect(lab.db)) as db, db:
            db.execute("UPDATE binding SET channel='other'")
    if fault == "network":
        lab.transport = httpx.BaseTransport()
    with pytest.raises(Refused):
        q.operator_decision(
            lab.p, lab.pin, lab.transport, disclosure=True, enabled=fault != "disabled"
        )
    assert lab.writes == 0
    assert "rehearse" not in catalog(lab.p)


def test_expiry_tamper_and_repeat(lab):
    nonce = approve(lab)
    lab.answers = [lab.pin.video, q.PHRASE]
    with pytest.raises(Refused):
        approve(lab)
    with pytest.raises(Refused):
        run(lab, "incorrect")
    with pytest.raises(Refused):
        q.rehearse(lab.p, lab.pin, lab.transport, nonce, disclosure=False, enabled=True)
    lab.now += 120
    with pytest.raises(Refused):
        run(lab, nonce)
    assert lab.writes == 0


def test_reject_populated_candidate(lab):
    (lab.p.state / "management-grant.json").write_text("{}")
    with pytest.raises(Refused):
        approve(lab)
    assert len(lab.answers) == 2 and not lab.writes
