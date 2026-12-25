"""Authenticated staging only. Caller holds the profile lock."""

import base64
import hashlib
import os
import secrets
import stat
import time
from pathlib import Path

from pydantic import Field

from youtube_mcp.api import Json
from youtube_mcp.config import Profile, require
from youtube_mcp.media import opened
from youtube_mcp.tools.publishing import Input
from youtube_mcp.utils.quota import database

BLOCK = 32768
LIMIT = 8 * 1024**3
ROOT = Path("/intake")
HEX = "^[a-f0-9]{64}$"


class Begin(Input):
    channel: str
    sha256: str = Field(pattern=HEX)
    length: int = Field(ge=12, le=2 * 1024**3)


class Finish(Begin):
    ticket: str = Field(pattern=HEX)


BULK = 4 * 1024**2


class Binary(Finish):
    offset: int = Field(ge=0)
    checksum: str = Field(pattern=HEX)
    data: bytes = Field(min_length=1, max_length=BULK)


class Chunk(Finish):
    offset: int = Field(ge=0)
    data: str = Field(min_length=1, max_length=43692)
    checksum: str = Field(pattern=HEX)


def enabled(p: Profile) -> bool:
    return p.mode == "stage" and os.getenv("YT_INTAKE_CHANNEL") == p.channel


def handle(p: Profile, r: Begin) -> Json:
    require(enabled(p) and r.channel == p.channel)
    require(ROOT.resolve(strict=True) == ROOT and ROOT.samefile(p.media))
    info = ROOT.stat()
    require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)
    final = ROOT / f"release-{r.sha256}.mp4"
    with database(p) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS intake(sha TEXT PRIMARY KEY,ticket TEXT UNIQUE,length INTEGER,sealed INTEGER)"
        )
        row = db.execute(
            "SELECT ticket,length,sealed FROM intake WHERE sha=?", (r.sha256,)
        ).fetchone()
        if row is None:
            require(type(r) is Begin and not os.path.lexists(final))
            count, total = db.execute(
                "SELECT count(*),coalesce(sum(length),0) FROM intake"
            ).fetchone()
            require(count < 128 and total + r.length <= LIMIT)
            ticket = secrets.token_hex(32)
            db.execute("INSERT INTO intake VALUES(?,?,?,0)", (r.sha256, ticket, r.length))
            sealed = False
        else:
            ticket, length, sealed = row
            require(length == r.length)
    if isinstance(r, Finish):
        require(secrets.compare_digest(ticket, r.ticket))
    tmp = ROOT / ("." + ticket + ".part")
    if sealed:
        require(not isinstance(r, Binary))
        meta = final.lstat()
        with opened(p.media, final.name) as verified:
            require(verified.digest == r.sha256)
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_size == r.length)
        return dict(
            state="sealed", file=final.name, sha256=r.sha256, length=r.length, channel=p.channel
        )
    require(not os.path.lexists(final))
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if not os.path.lexists(tmp):
        require(type(r) is Begin)
        flags |= os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(tmp, flags, 0o600), "r+b", buffering=0) as f:
        meta = os.fstat(f.fileno())
        require(
            stat.S_ISREG(meta.st_mode)
            and meta.st_nlink == 1
            and meta.st_uid == os.geteuid()
            and meta.st_size <= r.length
        )
        size = meta.st_size
        if isinstance(r, (Chunk, Binary)):
            width = BULK if isinstance(r, Binary) else BLOCK
            block = r.data if isinstance(r, Binary) else base64.b64decode(r.data, validate=True)
            require(
                r.offset <= size
                and r.offset % BLOCK == 0
                and len(block) == min(width, r.length - r.offset)
                and len(block) > 0
            )
            require(hashlib.sha256(block).hexdigest() == r.checksum)
            if r.offset == 0:
                require(block[4:8] == b"ftyp")
            f.seek(r.offset)
            if r.offset < size:
                require(f.read(len(block)) == block)
            else:
                require(f.write(block) == len(block))
                os.fsync(f.fileno())
                size += len(block)
        elif isinstance(r, Finish):
            require(size == r.length and hashlib.file_digest(f, "sha256").hexdigest() == r.sha256)
            require(os.path.samestat(tmp.lstat(), meta))
            os.fchmod(f.fileno(), 0o400)
            os.fsync(f.fileno())
            os.link(tmp, final, follow_symlinks=False)
            tmp.unlink()
            directory = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            with database(p) as db:
                db.execute("UPDATE intake SET sealed=1 WHERE ticket=?", (ticket,))
                db.execute(
                    "CREATE TABLE IF NOT EXISTS intake_seals(sha TEXT PRIMARY KEY, at_s INTEGER)"
                )
                db.execute("INSERT INTO intake_seals VALUES(?,?)", (r.sha256, int(time.time())))
            return dict(
                state="sealed", file=final.name, sha256=r.sha256, length=size, channel=p.channel
            )
        return dict(state="receiving", ticket=ticket, offset=size, channel=p.channel)


def read_sealed(p: Profile, r: Begin, offset: int) -> bytes:
    require(enabled(p) and p.channel == r.channel == os.getenv("YT_SEALED_READ_CHANNEL"))
    require(0 <= offset < r.length <= 128 * 1024**2 and offset % BULK == 0)
    require(ROOT.resolve(strict=True) == ROOT and ROOT.samefile(p.media))
    info = ROOT.stat()
    require(info.st_uid == os.geteuid() and not info.st_mode & 0o077)
    with database(p) as db:
        require(
            db.execute(
                "SELECT 1 FROM intake WHERE sha=? AND length=? AND sealed=1", (r.sha256, r.length)
            ).fetchone()
        )
    with opened(p.media, f"release-{r.sha256}.mp4") as media:
        meta = os.fstat(media.stream.fileno())
        require(meta.st_uid == os.geteuid() and stat.S_IMODE(meta.st_mode) == 0o400)
        require(media.size == r.length and media.digest == r.sha256)
        for block in media.blocks():
            if offset < len(block):
                return block[offset : offset + BULK]
            offset -= len(block)
    raise ValueError("Invalid offset")
