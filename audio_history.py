"""Bounded archive of successfully generated audio."""

import re
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from .breeze_client import MIME_TYPES

MAX_ITEMS = 50
MAX_BYTES = 256 * 1024 * 1024
ENTRY_NAME = re.compile(
    r"(?P<timestamp>[0-9]{19})\.[a-f0-9]{32}\."
    r"(?P<source>preview|command|tool)\.(?P<voice_id>[A-Za-z0-9_-]{1,128})\."
    rf"(?P<part>[1-3])-(?P<parts>[1-3])\.(?P<format>{'|'.join(MIME_TYPES)})"
)


class AudioHistory:
    def __init__(
        self, directory: Path, *, max_items: int = MAX_ITEMS, max_bytes: int = MAX_BYTES
    ):
        self.directory = directory
        self.max_items = max_items
        self.max_bytes = max_bytes
        self.write_lock = threading.Lock()

    def entries(self) -> list[dict]:
        if not self.directory.is_dir():
            return []
        entries = []
        for path in sorted(self.directory.iterdir(), reverse=True):
            match = ENTRY_NAME.fullmatch(path.name)
            if not match or path.is_symlink() or not path.is_file():
                continue
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                continue
            entries.append(
                {
                    "id": path.name,
                    "created_at": int(match["timestamp"]) // 1_000_000,
                    "source": match["source"],
                    "voice_id": match["voice_id"],
                    "part": int(match["part"]),
                    "parts": int(match["parts"]),
                    "format": match["format"],
                    "size": size,
                }
            )
        return entries

    def save(
        self,
        audio: bytes,
        source: str,
        voice_id: str,
        output: str,
        part: int,
        parts: int,
    ) -> None:
        name = f"{time.time_ns()}.{uuid4().hex}.{source}.{voice_id}.{part}-{parts}.{output}"
        if not ENTRY_NAME.fullmatch(name):
            raise ValueError("Invalid audio history metadata")
        with self.write_lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.directory) as work:
                staged = Path(work) / name
                staged.write_bytes(audio)
                staged.replace(self.directory / name)
            self._prune()

    def prune(self) -> None:
        with self.write_lock:
            self._prune()

    def _prune(self) -> None:
        size = 0
        for index, entry in enumerate(self.entries(), start=1):
            size += entry["size"]
            if index > self.max_items or size > self.max_bytes:
                (self.directory / entry["id"]).unlink(missing_ok=True)

    def read(self, item_id: str) -> tuple[bytes, str]:
        match = ENTRY_NAME.fullmatch(item_id)
        if match is None:
            raise FileNotFoundError
        path = self.directory / item_id
        with self.write_lock:
            if path.is_symlink() or not path.is_file():
                raise FileNotFoundError
            return path.read_bytes(), MIME_TYPES[match["format"]]
