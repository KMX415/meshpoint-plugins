"""Long-running record of frequencies where activity was seen (stdlib only)."""

from __future__ import annotations

import json

MAX_ENTRIES = 2000


class ChannelHistory:
    """Aggregate emissions by region and frequency bucket.

    ``protocol`` stays ``"unknown"`` until protocol identification exists; this
    stage only knows that energy appeared there.
    """

    def __init__(self, resolution_hz: float = 25_000.0, max_entries: int = MAX_ENTRIES) -> None:
        self.resolution_hz = resolution_hz
        self.max_entries = max_entries
        self._entries: dict[tuple, dict] = {}

    def record(self, region: str, center_hz: float, width_hz: float, peak_db: float, ts: float) -> None:
        bucket = round(center_hz / self.resolution_hz)
        key = (region, bucket)
        entry = self._entries.get(key)
        if entry is None:
            entry = {
                "region": region,
                "freq_hz": int(bucket * self.resolution_hz),
                "count": 0,
                "first_seen": ts,
                "last_seen": ts,
                "max_peak_db": peak_db,
                "max_width_hz": width_hz,
                "protocol": "unknown",
            }
            self._entries[key] = entry
        entry["count"] += 1
        entry["last_seen"] = ts
        entry["max_peak_db"] = max(entry["max_peak_db"], peak_db)
        entry["max_width_hz"] = max(entry["max_width_hz"], width_hz)
        if len(self._entries) > self.max_entries:
            oldest = min(self._entries, key=lambda k: self._entries[k]["last_seen"])
            del self._entries[oldest]

    def clear(self) -> None:
        self._entries.clear()

    def as_list(self) -> list[dict]:
        return sorted(self._entries.values(), key=lambda e: e["last_seen"], reverse=True)

    def dumps(self) -> str:
        return json.dumps({"version": 1, "entries": self.as_list()}, separators=(",", ":"))

    def loads(self, text: str) -> None:
        """Replace contents from ``dumps()`` output; ignore anything malformed."""
        self._entries.clear()
        try:
            data = json.loads(text)
            entries = data["entries"] if data.get("version") == 1 else []
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        for raw in entries[: self.max_entries]:
            try:
                region = str(raw["region"])
                freq = int(raw["freq_hz"])
                entry = {
                    "region": region,
                    "freq_hz": freq,
                    "count": int(raw["count"]),
                    "first_seen": float(raw["first_seen"]),
                    "last_seen": float(raw["last_seen"]),
                    "max_peak_db": float(raw["max_peak_db"]),
                    "max_width_hz": float(raw["max_width_hz"]),
                    "protocol": str(raw.get("protocol", "unknown"))[:32],
                }
            except (KeyError, TypeError, ValueError):
                continue
            self._entries[(region, round(freq / self.resolution_hz))] = entry
