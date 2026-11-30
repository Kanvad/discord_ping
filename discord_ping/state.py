"""Persistent JSON state store for seen release IDs."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from discord_ping.feeds import ReleaseEntry


class StateStore:
    """Loads and atomically persists seen Atom entry IDs per feed URL."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, dict[str, object]] = {"feeds": {}}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        raw = self.path.read_text(encoding="utf-8").strip()
        if not raw:
            return
        loaded = json.loads(raw)
        if isinstance(loaded, dict) and isinstance(loaded.get("feeds"), dict):
            self._data = loaded

    @property
    def feeds(self) -> dict[str, dict[str, object]]:
        feeds_map = self._data.setdefault("feeds", {})
        if not isinstance(feeds_map, dict):
            feeds_map = {}
            self._data["feeds"] = feeds_map
        return feeds_map

    def is_tracked(self, feed_url: str) -> bool:
        return feed_url in self.feeds

    def get_seen_ids(self, feed_url: str) -> set[str]:
        record = self.feeds.get(feed_url)
        if not isinstance(record, dict):
            return set()
        seen_ids = record.get("seen_ids")
        if not isinstance(seen_ids, list):
            return set()
        return {str(item) for item in seen_ids}

    def record_entries(
        self,
        feed_url: str,
        repo: str,
        entries: list[ReleaseEntry],
        max_keep: int = 100,
    ) -> None:
        """Record current feed entries (newest-first) while retaining prior seen IDs."""
        existing_record = self.feeds.get(feed_url)
        previous_ids: list[str] = []
        if isinstance(existing_record, dict) and isinstance(
            existing_record.get("seen_ids"), list
        ):
            previous_ids = [str(item) for item in existing_record["seen_ids"]]

        merged: list[str] = []
        seen_set: set[str] = set()
        for entry_id in [e.entry_id for e in entries] + previous_ids:
            if entry_id not in seen_set:
                seen_set.add(entry_id)
                merged.append(entry_id)
            if len(merged) >= max_keep:
                break

        latest_title = entries[0].title if entries else ""
        if not latest_title and isinstance(existing_record, dict):
            latest_title = str(existing_record.get("latest_title", ""))

        self.feeds[feed_url] = {
            "repo": repo,
            "seen_ids": merged,
            "last_checked": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "latest_title": latest_title,
        }

    def save(self) -> None:
        """Atomically write state JSON to disk."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, indent=2, ensure_ascii=False) + "\n"
        fd, tmp_path = tempfile.mkstemp(
            dir=str(self.path.parent),
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_path, self.path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
