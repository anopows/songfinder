"""Disk caches for reference features, recognizer landmarks and catalogue metadata."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
from contextlib import suppress
from pathlib import Path

import numpy as np

from .features import FEATURE_VERSION, FPS
from . import budget

META_TTL = 7 * 86400
MAX_META_BYTES = 512 * 1024


class MetadataCache:
    def __init__(self, root):
        self.root = Path(root) / 'meta' if root else None

    def _path(self, key):
        digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        return self.root / (digest + '.json')

    def get(self, key):
        if self.root is None:
            return None
        try:
            with self._path(key).open('rb') as handle:
                stat = os.fstat(handle.fileno())
                if time.time() - stat.st_mtime < META_TTL and stat.st_size <= MAX_META_BYTES:
                    value = json.load(handle)
                    if isinstance(value, list):
                        return value
        except (OSError, ValueError):
            pass
        return None

    def put(self, key, rows):
        if self.root is None:
            return
        tmp = None
        try:
            payload = json.dumps(rows, allow_nan=False).encode()
            if len(payload) > MAX_META_BYTES:
                return
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.root, suffix='.tmp', delete=False) as handle:
                tmp = handle.name
                handle.write(payload)
            os.replace(tmp, self._path(key))
        except (OSError, ValueError, TypeError):
            pass
        finally:
            if tmp:
                with suppress(OSError):
                    Path(tmp).unlink(missing_ok=True)


class FeatureCache:
    def __init__(self, root: str | None):
        self.root = root
        if root:
            os.makedirs(root, exist_ok=True)

    def _path(self, key: str) -> str:
        h = hashlib.sha1(key.encode()).hexdigest()
        return os.path.join(self.root, h[:2], h + ".npz")

    def get(self, key: str):
        if not self.root:
            return None
        path = self._path(key)
        if not os.path.exists(path):
            return None
        try:
            with np.load(path, allow_pickle=False) as z:
                meta = json.loads(str(z["meta"]))
                if meta.get("version") != FEATURE_VERSION:
                    return None
                if time.time()-os.path.getmtime(path)>3600:os.utime(path,None)
                return z["f"].astype(np.float32), meta
        except Exception:
            return None                      # unreadable entry: treat as a miss

    def entries(self):
        """Metadata of every stored recording: the private index."""
        if not self.root:
            return
        for folder, _, files in os.walk(self.root):
            for name in files:
                budget.check()
                if not name.endswith(".npz"):
                    continue
                try:
                    with np.load(os.path.join(folder, name), allow_pickle=False) as z:
                        meta = json.loads(str(z["meta"]))
                except Exception:
                    continue
                if meta.get("version") == FEATURE_VERSION and meta.get("key"):
                    yield meta

    def protect(self, key):
        """Pin a seeded or audio-confirmed reference against cache eviction."""
        if self.root:
            path=Path(self._path(key))
            if path.exists():path.with_suffix('.keep').touch(exist_ok=True)

    def shortlist(self, feats, limit=12):
        if not self.root:return []
        from .retrieval import LandmarkIndex
        try:
            return [m for m in LandmarkIndex(self.root).shortlist(feats, limit)
                    if os.path.isfile(self._path(m['key']))]
        except budget.Expired:
            raise
        except Exception:
            return []  # retrieval is optional; never let it disable verification

    def clip_match(self, feats):
        if not self.root:
            return None
        from .retrieval import ClipLandmarkIndex
        try:
            return ClipLandmarkIndex(self.root).lookup(feats)
        except (OSError, ValueError, KeyError, sqlite3.Error):
            return None

    def remember_clip(self, feats, hit, seconds):
        if not self.root or not hit.title or not hit.artist:
            return
        from .retrieval import ClipLandmarkIndex
        # Associate the lead only with the audio that produced the provider hit.
        start = round(hit.clip_start * FPS)
        end = start + round(seconds * hit.rate * FPS)
        track = {'title': hit.title, 'artist': hit.artist, 'isrc': hit.isrc,
                 'links': list(hit.links or []), 'service': hit.service}
        if hit.url:
            track['links'].append((hit.service, hit.url))
        try:
            ClipLandmarkIndex(self.root).put(feats[:, start:end], track)
        except (OSError, ValueError, sqlite3.Error, budget.Expired):
            pass

    def put(self, key: str, feats: np.ndarray, meta: dict) -> None:
        if not self.root:
            return
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        meta = dict(meta, version=FEATURE_VERSION, key=key)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        os.close(fd)
        try:
            with open(tmp, "wb") as fh:
                np.savez_compressed(fh, f=feats.astype(np.float16), meta=np.array(json.dumps(meta)))
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

        # Index maintenance must not make a successfully cached reference unusable.
        from .retrieval import LandmarkIndex
        try:LandmarkIndex(self.root).put(key, feats, meta)
        except Exception:pass
