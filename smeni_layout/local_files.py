"""Ограниченное чтение обычных файлов пользователя."""

import os
import stat
from pathlib import Path


def read_regular_file(path: Path, limit: int, *, invalid: str) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError(invalid)
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            return source.read(limit + 1)
    finally:
        os.close(descriptor)
