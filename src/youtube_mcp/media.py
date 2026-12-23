"""Only flat, completed files under a trusted staging directory can be sent."""

import hashlib
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from youtube_mcp.config import require

CHUNK = 8 * 1024 * 1024
NAME = r"[a-zA-Z0-9][a-zA-Z0-9_ -]{0,119}"
IMAGES = {".jpg": ("image/jpeg", b"\xff\xd8\xff"), ".png": ("image/png", b"\x89PNG\r\n\x1a\n")}


@dataclass
class Media:
    stream: BinaryIO
    size: int
    digest: str
    chunks: list[bytes]
    mime: str

    def blocks(self) -> Iterator[bytes]:
        self.stream.seek(0)
        for digest in self.chunks:
            block = self.stream.read(CHUNK)
            require(hashlib.sha256(block).digest() == digest, "Media changed since approval")
            yield block


@contextmanager
def opened(root: Path, name: str, *, image: bool = False) -> Iterator[Media]:
    suffix = r"\.(jpg|png)" if image else r"\.mp4"
    require(re.fullmatch(NAME + suffix, name), "Invalid staging filename")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        size = info.st_size
        require(12 <= size if not image else size >= 4)
        require(size <= (2 * 1024**2 if image else 256 * 1024**3), "Invalid file size")
        mime, magic = IMAGES[Path(name).suffix] if image else ("video/mp4", b"ftyp")
        header = stream.read(12)
        require((header if image else header[4:]).startswith(magic), "Unexpected file type")
        stream.seek(0)
        total = hashlib.sha256()
        chunks = []
        for offset in range(0, size, CHUNK):
            block = stream.read(CHUNK)
            require(len(block) == min(CHUNK, size - offset))
            total.update(block)
            chunks.append(hashlib.sha256(block).digest())
        yield Media(stream, size, total.hexdigest(), chunks, mime)
