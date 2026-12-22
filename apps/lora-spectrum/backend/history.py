"""Long-running record of frequencies where activity was seen (stdlib only)."""

from __future__ import annotations

import json
from typing import Optional

MAX_ENTRIES = 2000
MAX_WIDTHS = 15


class ChannelHistory:
    """Aggregate emissions by region and frequency bucket.

    Each entry also keeps what ``protocol.classify`` needs: the sum and count of the
    bursts' corrected frequencies (their mean is finer than the bucket), the last few burst
    widths, and how many concentrator-decoded packets landed there, per protocol. The label
    itself is computed when read, so the rules can change without rewriting saved data.
    """

    def __init__(self, resolution_hz: float = 25_000.0, max_entries: int = MAX_ENTRIES) -> None:
        self.resolution_hz = resolution_hz
        self.max_entries = max_entries
        self._entries: dict[tuple, dict] = {}

    def _entry(self, region: str, bucket: int, ts: float, peak_db: float, width_hz: float) -> dict:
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
                "freq_sum": 0.0,
                "freq_n": 0,
                "widths": [],
                "confirmed": {},
            }
            self._entries[key] = entry
        return entry

    def record(self, region: str, center_hz: float, width_hz: float, peak_db: float, ts: float,
               freq_hz: Optional[float] = None) -> None:
        """*freq_hz* is the burst's best frequency estimate (corrected centroid); bucketing uses *center_hz*."""
        entry = self._entry(region, round(center_hz / self.resolution_hz), ts, peak_db, width_hz)
        if freq_hz:
            entry["freq_sum"] += float(freq_hz)
            entry["freq_n"] += 1
        entry["widths"] = (entry["widths"] + [int(width_hz)])[-MAX_WIDTHS:]
        entry["count"] += 1
        entry["last_seen"] = ts
        entry["max_peak_db"] = max(entry["max_peak_db"], peak_db)
        entry["max_width_hz"] = max(entry["max_width_hz"], width_hz)
        self._trim()

    def _trim(self) -> None:
        if len(self._entries) > self.max_entries:
            oldest = min(self._entries, key=lambda k: self._entries[k]["last_seen"])
            del self._entries[oldest]

    def note_confirmed(self, region: str, freq_hz: float, protocol: str, ts: float) -> None:
        """Count a concentrator-decoded packet against the entry at *freq_hz* (or a neighbouring bucket)."""
        bucket = round(freq_hz / self.resolution_hz)
        near = [(abs(b - bucket), b) for (r, b) in self._entries if r == region and abs(b - bucket) <= 1]
        entry = self._entry(region, min(near)[1] if near else bucket, ts, -120.0, 0.0)
        entry["confirmed"][protocol] = entry["confirmed"].get(protocol, 0) + 1
        entry["last_seen"] = max(entry["last_seen"], ts)
        self._trim()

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
                    "freq_sum": float(raw.get("freq_sum", 0.0)),
                    "freq_n": int(raw.get("freq_n", 0)),
                    "widths": [int(w) for w in raw.get("widths", [])][-MAX_WIDTHS:],
                    "confirmed": {str(k)[:32]: int(v) for k, v in dict(raw.get("confirmed", {})).items()},
                }
            except (KeyError, TypeError, ValueError):
                continue
            self._entries[(region, round(freq / self.resolution_hz))] = entry
