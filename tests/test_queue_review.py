from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from youtube_mcp.config import Refused
from youtube_mcp.server import catalog
from youtube_mcp.tools.queue_review import Source, recovery, review

NOW = datetime(2030, 1, 1, tzinfo=UTC)
A = "2030-01-02T03:00:00.000Z"
B = "2030-01-03T03:00:00.000Z"
CHANNEL = "UC" + "a" * 22
FIRST = Source(CHANNEL, "a" * 11, "version-a", A, "owner_reviewed_production")
SECOND = Source(CHANNEL, "b" * 11, "version-b", B, "owner_reviewed_production")


def row(source=FIRST):
    return dict(
        id=source.video,
        etag=source.etag,
        snippet=dict(channelId=source.channel, title="Fixture"),
        status=dict(
            uploadStatus="processed",
            license="youtube",
            privacyStatus="private",
            publishAt=source.scheduled,
            embeddable=True,
            publicStatsViewable=False,
            selfDeclaredMadeForKids=False,
        ),
    )


def test_swap_recovery():
    rows = [row(SECOND), row()]
    plan = review(CHANNEL, "swap", (FIRST, SECOND), rows, NOW, NOW)
    assert [c.target for c in plan.changes] == [B, A]
    assert recovery(plan, rows, NOW) == "held"
    rows[0].update(etag="changed-b")
    rows[0]["status"]["publishAt"] = A
    assert recovery(plan, rows, NOW) == "partial_recovery"
    rows[1].update(etag="changed-a")
    rows[1]["status"]["publishAt"] = B
    assert recovery(plan, rows, NOW) == "target_observed"
    rows[1]["status"]["embeddable"] = False
    assert recovery(plan, rows, NOW) == "held"
    assert recovery(plan, rows[:1], NOW) == "held"


@pytest.mark.parametrize("action", ["trash", "post_now", "reschedule"])
def test_single(action, profile):
    assert action not in catalog(profile)
    data = row()
    plan = review(
        CHANNEL, action, (FIRST,), [data], NOW, NOW, target=B if action == "reschedule" else None
    )
    assert recovery(plan, [data], NOW) == "held"
    data["etag"] = "changed"
    data["status"].pop("publishAt")
    if action == "post_now":
        assert plan.changes[0].privacy == "public"
        data["status"]["privacyStatus"] = "public"
    if action == "reschedule":
        data["status"]["publishAt"] = B
    assert recovery(plan, [data], NOW) == (
        "studio_confirmation_required" if action == "trash" else "target_observed"
    )
    data["snippet"]["title"] = "unexpected"
    assert recovery(plan, [data], NOW) == "held"


@pytest.mark.parametrize(
    "target",
    [A, "2030-01-01T00:01:00.000Z", "2020-01-01T00:00:00.000Z", "2030-01-02T03:00:00", None],
)
def test_bad_target(target):
    with pytest.raises(Refused):
        review(CHANNEL, "reschedule", (FIRST,), [row()], NOW, NOW, target=target)


@pytest.mark.parametrize(
    "change",
    [
        dict(provenance="test"),
        dict(provenance="sample"),
        dict(channel="UC" + "b" * 22),
        dict(etag="*"),
        dict(etag="stale"),
        dict(scheduled=B),
    ],
)
def test_wrong_source(change):
    with pytest.raises(Refused):
        review(CHANNEL, "post_now", (replace(FIRST, **change),), [row()], NOW, NOW)


@pytest.mark.parametrize(
    "change",
    [
        dict(uploadStatus="uploaded"),
        dict(privacyStatus="unlisted"),
        dict(publishAt=None),
        dict(embeddable=0),
    ],
)
def test_unverified(change):
    data = row()
    data["status"].update(change)
    with pytest.raises(Refused):
        review(CHANNEL, "trash", (FIRST,), [data], NOW, NOW)


def test_disabled_and_conflicts():
    with pytest.raises(Refused):
        review(CHANNEL, "delete", (FIRST,), [row()], NOW, NOW)
    with pytest.raises(Refused):
        review(CHANNEL, "swap", (FIRST, FIRST), [row(), row()], NOW, NOW)
    with pytest.raises(Refused):
        review(CHANNEL, "post_now", (FIRST,), [row()], NOW, NOW + timedelta(minutes=2))
    wrong = row()
    wrong["snippet"]["channelId"] = "UC" + "b" * 22
    with pytest.raises(Refused):
        review(CHANNEL, "post_now", (FIRST,), [wrong], NOW, NOW)
