"""Atomic JSON files under ``$BDH_DATA_DIR/generac/`` (no secrets ever go here)."""

import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)


def data_dir():
    return Path(os.environ.get("BDH_DATA_DIR", "/data")) / "generac"


class JsonFile:
    """One versioned JSON document: ``load()`` -> dict or None (missing/corrupt/old), ``save(dict)``."""

    def __init__(self, path, version=1, durable=True):
        self.path = Path(path)
        self.version = version
        self.durable = durable  # fsync before the rename (tests turn it off for speed)
        self.corrupt = False
        self._last = None  # the body last written: an unchanged document isn't rewritten

    def load(self):
        self.corrupt = False
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            log.warning("%s unreadable: %s", self.path.name, type(exc).__name__)
            self.corrupt = True
            return None
        try:
            doc = json.loads(raw)
        except ValueError:
            log.warning("%s is corrupt; starting from a baseline", self.path.name)
            self.corrupt = True
            return None
        if not isinstance(doc, dict) or doc.get("v") != self.version or not isinstance(doc.get("data"), dict):
            log.warning("%s has an unknown version; starting from a baseline", self.path.name)
            self.corrupt = True
            return None
        return doc["data"]

    def save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps({"v": self.version, "data": data}, separators=(",", ":"), sort_keys=True)
        if body == self._last and self.path.exists():
            return
        fd, tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
                fh.flush()
                if self.durable:
                    os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            self._last = body
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
