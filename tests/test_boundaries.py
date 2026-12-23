import os
from dataclasses import replace

import pytest

from youtube_mcp.config import Refused
from youtube_mcp.media import opened


@pytest.mark.parametrize(
    "name", ["/outside/f.mp4", "../f.mp4", "x/f.mp4", "f.mov", ".mp4", "o.mp4\n"]
)
def test_flat_files_only(profile, name):
    with pytest.raises(Refused), opened(profile.media, name):
        pytest.fail()


def test_special_and_replaced_media(profile):
    path = profile.media / "cut.mp4"
    outside = profile.state / "hidden"
    outside.write_bytes(b"1234ftypMP42")
    path.symlink_to(outside)
    with pytest.raises((OSError, Refused)), opened(profile.media, path.name):
        pytest.fail()
    path.unlink()
    path.hardlink_to(outside)
    with pytest.raises(Refused), opened(profile.media, path.name):
        pytest.fail()
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(Refused), opened(profile.media, path.name):
        pytest.fail()
    path.unlink()
    path.write_bytes(b"not mp4")
    with pytest.raises(Refused), opened(profile.media, path.name):
        pytest.fail()
    path.write_bytes(outside.read_bytes())
    with opened(profile.media, path.name) as media:
        path.write_bytes(b"1234ftypFAIL")
        with pytest.raises(Refused):
            next(media.blocks())


def test_wrong_channel_nested_or_weak_permissions(profile):
    with pytest.raises(Refused):
        replace(profile, channel="")
    with pytest.raises(Refused):
        replace(profile, media=profile.state)
    profile.secrets.chmod(0o755)
    with pytest.raises(Refused):
        replace(profile, mode="read")
