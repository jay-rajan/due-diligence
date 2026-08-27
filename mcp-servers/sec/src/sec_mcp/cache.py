"""On-disk cache for SEC responses.

The interesting design decision here is that SEC data splits cleanly into two
kinds, and they deserve different policies:

  IMMUTABLE   A filing document, addressed by accession number. Accession
              numbers are never reused and the document never changes, so this
              is cacheable forever. Re-downloading it is pure waste.

  MUTABLE     The ticker->CIK map, a company's submission history. These grow
              over time, so they get a TTL.

Conflating the two is how you end up either hammering SEC for documents you
already have, or serving a filing list that is three weeks stale.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

IMMUTABLE = None  # sentinel: never expires


@dataclass
class CacheEntry:
    body: bytes
    fetched_at: float
    url: str

    @property
    def age_seconds(self) -> float:
        return time.time() - self.fetched_at


class DiskCache:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _paths(self, key: str) -> tuple[Path, Path]:
        digest = hashlib.sha256(key.encode()).hexdigest()
        # Two levels of fan-out: a flat directory with thousands of filings
        # gets unpleasant to inspect and slow on some filesystems.
        d = self.root / digest[:2] / digest[2:4]
        return d / f"{digest}.body", d / f"{digest}.meta.json"

    def get(self, key: str, ttl: float | None) -> CacheEntry | None:
        body_path, meta_path = self._paths(key)
        if not (body_path.is_file() and meta_path.is_file()):
            return None
        try:
            meta = json.loads(meta_path.read_text())
        except (json.JSONDecodeError, OSError):
            return None
        entry = CacheEntry(
            body=body_path.read_bytes(),
            fetched_at=float(meta.get("fetched_at", 0)),
            url=meta.get("url", key),
        )
        if ttl is not IMMUTABLE and entry.age_seconds > ttl:
            return None
        return entry

    def put(self, key: str, body: bytes, url: str) -> None:
        body_path, meta_path = self._paths(key)
        body_path.parent.mkdir(parents=True, exist_ok=True)
        body_path.write_bytes(body)
        meta_path.write_text(json.dumps({"fetched_at": time.time(), "url": url}))

    def clear(self) -> int:
        n = 0
        for p in self.root.rglob("*.body"):
            p.unlink()
            n += 1
        for p in self.root.rglob("*.meta.json"):
            p.unlink()
        return n
