"""Survey accumulation and report storage for the LoRa spectrum plugin (stdlib only).

A survey is a bounded (or manually stopped) sweep run that tallies, per frequency
bucket, how often energy was present. ``SurveyAccumulator`` is fed the assembled sweep
rows; ``SurveyStore`` saves finished reports next to the history file.

Occupancy is a per-sweep snapshot count: a bucket is "active" in a sweep when its peak
power is at least ``threshold_db`` above that sweep's median (the noise floor). It is
not airtime. Wide bands are swept in hops, so a bucket is only looked at once per pass.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import threading
import time
from array import array
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from operator import sub
from pathlib import Path
from statistics import median
from typing import Optional

BUCKET_HZ = 100_000.0
_EVIDENCE_KEEP = 50
# A sweep puts a channel over the threshold now and then by noise alone (a first survey: median duty
# about 0.5%, busiest channel 1.6%), so "active in one sweep" does not mean occupied. A channel counts as
# occupied when its duty reaches the larger of this floor and a multiple of the survey's median duty,
# which is what noise alone gives in that survey.
logger = logging.getLogger(__name__)

MIN_OCCUPIED_DUTY = 0.01
NOISE_MULTIPLE = 3.0
# Activity is judged against each bin's own floor: its median over the surrounding block of sweeps, so slow
# changes in the floor (the day warming up, a gain change) do not count as activity. A trailing block too
# short for a median reuses the last floor (or, with none yet, each sweep's own median).
#
# Scoring a whole block takes seconds on a Pi 4 (about 3.4 s for an hour of 1040-bin sweeps), so it never
# runs on the event loop. The live view scores each sweep once, as it arrives, against a reference floor:
# the last closed block's exact floor, or before there is one, the open block's own floor re-estimated at
# 10, 20, 40 and 80 sweeps of the first block. When a block closes, a worker thread scores it exactly against its own floor
# and that result replaces the block's live tally. The saved report holds only exact block scores.
FLOOR_BLOCK_S = 3600.0
MIN_FLOOR_ROWS = 10
_WARMUP_STEPS = (10, 20, 40, 80)
MAX_SURVEY_MINUTES = 7 * 24 * 60
MAX_SAVED = 50
_REPORT_VERSION = 1
_ID_RE = re.compile(r"^survey-\d{8}T\d{6}Z$")
_FIELD_LIMITS = {"label": 80, "location": 120, "antenna": 120, "notes": 1000}
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class SurveyMeta:
    label: str = ""
    location: str = ""
    antenna: str = ""
    notes: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def occupied_cutoff(duties) -> float:
    """Duty (0-1) a channel must reach to count as occupied."""
    duties = list(duties)
    return max(MIN_OCCUPIED_DUTY, NOISE_MULTIPLE * median(duties)) if duties else MIN_OCCUPIED_DUTY


def build_meta(**fields) -> SurveyMeta:
    """Trim and cap the free-text fields; ``None`` and non-strings become empty."""
    clean = {}
    for name, limit in _FIELD_LIMITS.items():
        value = fields.get(name)
        text = value if isinstance(value, str) else ""
        clean[name] = _CONTROL_RE.sub("", text).strip()[:limit]
    return SurveyMeta(**clean)


def validate_duration(minutes) -> Optional[float]:
    """``None`` means run until stopped; otherwise minutes in 1..MAX_SURVEY_MINUTES."""
    if minutes is None:
        return None
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
        raise ValueError("duration_min must be a number")
    value = float(minutes)
    if not 1.0 <= value <= MAX_SURVEY_MINUTES:
        raise ValueError("duration_min must be between 1 and %d" % MAX_SURVEY_MINUTES)
    return value


def is_valid_id(survey_id: str) -> bool:
    return isinstance(survey_id, str) and bool(_ID_RE.match(survey_id))


def make_id(ts: float) -> str:
    return "survey-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ts))


class SurveyAccumulator:
    """Per-bucket occupancy tally over a run of sweep rows on a fixed grid."""

    def __init__(self, band_lo_hz: float, bin_hz: float, n_bins: int, threshold_db: float,
                 bucket_hz: float = BUCKET_HZ, slots: Optional[tuple] = None, groups=()) -> None:
        """*slots* is ``(first_centre_hz, slot_width_hz, count)``: tally per channel slot instead of
        per *bucket_hz* bucket. Bins outside every slot belong to no channel and are not counted.
        *groups* is ``[(name, [(centre_hz, bandwidth_hz), ...]), ...]``: channel-plan channels tallied on their own."""
        if bin_hz <= 0 or n_bins <= 0 or bucket_hz <= 0:
            raise ValueError("Invalid survey grid")
        self.band_lo_hz = band_lo_hz
        self.bin_hz = bin_hz
        self.n_bins = n_bins
        self.threshold_db = threshold_db
        self.slots = slots
        if slots is None:
            self.bucket_hz = max(bucket_hz, bin_hz)
            self._origin_hz = band_lo_hz
            n_buckets = int(((n_bins - 0.5) * bin_hz) // self.bucket_hz) + 1
        else:
            if slots[1] <= 0 or slots[2] < 1:
                raise ValueError("Invalid survey grid")
            self.bucket_hz = slots[1]
            self._origin_hz = slots[0] - slots[1] / 2.0
            n_buckets = int(slots[2])
        self._n = n_buckets
        self._bucket_of = [self._bucket(band_lo_hz + (i + 0.5) * bin_hz) for i in range(n_bins)]
        # Bins map to buckets in order, so each bucket is one contiguous run of bins: (bucket, lo, hi).
        self._ranges: list = []
        for i, b in enumerate(self._bucket_of):
            if b is None:
                continue
            if self._ranges and self._ranges[-1][0] == b:
                self._ranges[-1][2] = i + 1
            else:
                self._ranges.append([b, i, i + 1])
        self._ranges = [tuple(r) for r in self._ranges]
        # Peak level per bucket does not depend on the floor, so it is tallied once as each sweep arrives.
        self._sum = [0.0] * n_buckets
        self._max = [float("-inf")] * n_buckets
        self._bursts = [0] * n_buckets
        self._freqs: list = [[] for _ in range(n_buckets)]
        self._widths: list = [[] for _ in range(n_buckets)]
        self._confirmed: list = [{} for _ in range(n_buckets)]
        self._group_defs = []
        for name, chans in groups:
            ranges = []
            for centre, bw in chans:
                idx = [i for i in range(n_bins) if abs(band_lo_hz + (i + 0.5) * bin_hz - centre) <= bw / 2.0]
                if idx:
                    ranges.append((float(centre), idx[0], idx[-1] + 1))
            if ranges:
                self._group_defs.append((name, ranges))
        self._done = self._new_tally()
        self._block: list = []              # (t, array of dB) for the block being filled
        self._live = self._new_tally()       # the open block, scored sweep by sweep against _ref_limits
        self._ref_limits: Optional[array] = None
        self._ref_exact = False              # _ref_limits come from a closed block's exact floor
        self._last_floor: Optional[list] = None   # written by the worker only
        self._pending: dict = {}             # closed block seq -> its live tally, until the exact one lands
        self._seq = 0
        self._lock = threading.Lock()
        self._pool: Optional[ThreadPoolExecutor] = None
        self._futures: list = []
        self._finished = False
        self.sweeps = 0
        self._floors: list = []
        self.first_at: Optional[float] = None
        self.last_at: Optional[float] = None

    @property
    def n_buckets(self) -> int:
        return self._n

    def _new_tally(self) -> dict:
        return {"n": 0, "active": [0] * self._n, "g_any": [0] * len(self._group_defs),
                "g_chan": [[0] * len(ranges) for _, ranges in self._group_defs]}

    def add_row(self, row, t: float) -> None:
        if len(row) != self.n_bins:
            raise ValueError("Row length does not match the survey grid")
        if self._block and t - self._block[0][0] >= FLOOR_BLOCK_S:
            self._close_block()
        stored = array("f", row)
        self._block.append((t, stored))
        sums, maxes = self._sum, self._max
        for b, lo, hi in self._ranges:
            peak = max(stored[lo:hi])
            sums[b] += peak
            if peak > maxes[b]:
                maxes[b] = peak
        rows = len(self._block)
        if self._seq == 0 and rows in _WARMUP_STEPS:
            # 10, 20, 40, 80 sweeps: re-estimate the floor from the open block and rescore it (cheap this small).
            self._ref_limits = self._limits(self._floor_of(self._block))
            live = self._new_tally()
            for _, r in self._block:
                self._score_into(live, r, self._ref_limits)
            self._live = live
        else:
            self._score_into(self._live, stored, self._ref_limits)
        self._floors.append(median(row))
        self.sweeps += 1
        if self.first_at is None:
            self.first_at = t
        self.last_at = t

    def _close_block(self) -> None:
        """Hand the open block to the worker for exact scoring; its live tally stands in until then."""
        rows, live, seq = self._block, self._live, self._seq
        self._block, self._live, self._seq = [], self._new_tally(), seq + 1
        with self._lock:
            self._pending[seq] = live
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lora-survey")
        self._futures.append(self._pool.submit(self._score_block, seq, rows))

    def _score_block(self, seq: int, rows: list) -> None:
        """Worker thread: score a closed block against its own floor. One worker, so blocks land in order."""
        floor = self._floor_of(rows) if len(rows) >= MIN_FLOOR_ROWS else self._last_floor
        limits = self._limits(floor) if floor is not None else None
        tally = self._new_tally()
        for _, row in rows:
            self._score_into(tally, row, limits)
        with self._lock:
            self._merge(self._done, tally)
            self._pending.pop(seq, None)
            if len(rows) >= MIN_FLOOR_ROWS:
                self._last_floor = floor
                self._ref_limits, self._ref_exact = limits, True

    def settle(self) -> None:
        """Wait for closed blocks to be scored exactly. A block whose scoring failed keeps its live tally."""
        futures, self._futures = self._futures, []
        for fut in futures:
            try:
                fut.result()
            except Exception:
                logger.exception("lora-spectrum survey block scoring failed; keeping its live tally")

    def finish(self) -> None:
        """Close the open block and wait until every block is scored exactly. Call once, off the event loop."""
        if self._finished:
            return
        self._finished = True
        if self._block:
            self._close_block()
        self.settle()
        if self._pool is not None:
            self._pool.shutdown(wait=False)

    @staticmethod
    def _floor_of(rows: list) -> list:
        return [median(col) for col in zip(*(r for _, r in rows))]

    def _limits(self, floor) -> array:
        thr = self.threshold_db
        return array("f", (f + thr for f in floor))

    def _score_into(self, tally: dict, row, limits: Optional[array]) -> None:
        """Add one sweep to *tally*: a bucket or plan channel is active when any of its bins reaches its limit."""
        if limits is not None:
            over = list(map(sub, row, limits))          # margin over the limit per bin, C-level
        else:
            level = median(row) + self.threshold_db
            over = [v - level for v in row]
        active = tally["active"]
        for b, lo, hi in self._ranges:
            if max(over[lo:hi]) >= 0:
                active[b] += 1
        g_any, g_chan = tally["g_any"], tally["g_chan"]
        for g, (_, chans) in enumerate(self._group_defs):
            any_hot = False
            counts = g_chan[g]
            for c, (_, lo, hi) in enumerate(chans):
                if max(over[lo:hi]) >= 0:
                    counts[c] += 1
                    any_hot = True
            g_any[g] += any_hot
        tally["n"] += 1

    @staticmethod
    def _merge(into: dict, add: dict) -> None:
        into["n"] += add["n"]
        for key in ("active", "g_any"):
            into[key] = [a + b for a, b in zip(into[key], add[key])]
        into["g_chan"] = [[a + b for a, b in zip(x, y)] for x, y in zip(into["g_chan"], add["g_chan"])]

    def _view(self, exact: bool = False) -> dict:
        """Exact scores of closed blocks plus live tallies for the rest. *exact* finishes the survey first."""
        if exact:
            self.finish()
        with self._lock:
            out = self._new_tally()
            self._merge(out, self._done)
            for live in self._pending.values():
                self._merge(out, live)
        if not exact:
            self._merge(out, self._live)
        return out

    def _bucket(self, hz: float) -> Optional[int]:
        b = int((hz - self._origin_hz) // self.bucket_hz)
        return b if 0 <= b < self.n_buckets else None

    def add_burst(self, center_hz: float, freq_hz: Optional[float] = None, width_hz: float = 0.0) -> None:
        """*center_hz* picks the bucket; *freq_hz* (corrected centroid) and *width_hz* feed the protocol guess."""
        b = self._bucket(center_hz)
        if b is None:
            return
        self._bursts[b] += 1
        if freq_hz:
            self._freqs[b] = (self._freqs[b] + [float(freq_hz)])[-_EVIDENCE_KEEP:]
        if width_hz:
            self._widths[b] = (self._widths[b] + [float(width_hz)])[-_EVIDENCE_KEEP:]

    def note_confirmed(self, freq_hz: float, protocol: str) -> None:
        b = self._bucket(freq_hz)
        if b is not None:
            self._confirmed[b][protocol] = self._confirmed[b].get(protocol, 0) + 1

    def evidence(self, b: int) -> dict:
        """What was seen in bucket *b*: median burst frequency and its spread, widths, decoded counts."""
        freqs = sorted(self._freqs[b])
        return {
            "freq_hz": median(freqs) if freqs else None,
            "spread_hz": freqs[-1] - freqs[0] if freqs else 0.0,
            "widths_hz": list(self._widths[b]),
            "confirmed": dict(self._confirmed[b]),
        }

    def channels(self, classify=None, exact: bool = False) -> list:
        """One record per bucket. *classify*, if given, is called as ``classify(evidence_dict)`` and
        its ``label`` / ``confidence`` / ``evidence`` are added as ``protocol`` / ``confidence`` / ``why``."""
        view = self._view(exact)
        out = []
        for b in range(self.n_buckets):
            if view["n"]:
                record = {
                    "freq_hz": int(self._origin_hz + (b + 0.5) * self.bucket_hz),
                    "duty": round(view["active"][b] / view["n"], 4),
                    "active_sweeps": view["active"][b],
                    "bursts": self._bursts[b],
                    "mean_peak_db": round(self._sum[b] / self.sweeps, 1),
                    "max_db": round(self._max[b], 1),
                }
                if self.slots is not None:
                    record["slot"] = b + 1
                if classify is not None:
                    result = classify(self.evidence(b))
                    record.update({"protocol": result["label"], "confidence": result["confidence"],
                                   "why": result["evidence"]})
                out.append(record)
        cutoff = occupied_cutoff(c["duty"] for c in out)
        for record in out:
            record["occupied"] = record["duty"] >= cutoff
        return out

    def groups(self, exact: bool = False) -> list:
        """Channel-plan groups: share of sweeps with any channel of the group active, and the busiest channel.
        Energy only; a group name says where the energy was, not what sent it."""
        view = self._view(exact)
        out = []
        if not view["n"]:
            return out
        for g, (name, ranges) in enumerate(self._group_defs):
            counts = view["g_chan"][g]
            best = max(range(len(ranges)), key=lambda c: counts[c])
            out.append({"name": name, "channels": len(ranges),
                        "occupancy_pct": round(100.0 * view["g_any"][g] / view["n"], 2),
                        "busiest_mhz": round(ranges[best][0] / 1e6, 3),
                        "busiest_pct": round(100.0 * counts[best] / view["n"], 2)})
        return out

    def noise_floor(self) -> dict:
        if not self._floors:
            return {"median_db": None, "min_db": None, "max_db": None}
        return {"median_db": round(median(self._floors), 1),
                "min_db": round(min(self._floors), 1), "max_db": round(max(self._floors), 1)}


def build_report(acc: SurveyAccumulator, *, survey_id: str, meta: SurveyMeta, region: str, band: dict,
                 settings: dict, started_at: float, ended_at: float, requested_s: Optional[float],
                 reason: str, classify=None) -> dict:
    channels = acc.channels(classify, exact=True)
    return {
        "version": _REPORT_VERSION,
        "id": survey_id,
        "meta": meta.as_dict(),
        "region": region,
        "band": {"name": band["name"], "lo_hz": int(band["lo_hz"]), "hi_hz": int(band["hi_hz"])},
        "settings": settings,
        "bucket_hz": int(acc.bucket_hz),
        "grid": "slots" if acc.slots is not None else "buckets",
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_s": round(max(0.0, ended_at - started_at), 1),
        "requested_duration_s": requested_s,
        "stopped_reason": reason,
        "sweeps": acc.sweeps,
        "noise_floor": acc.noise_floor(),
        "active_buckets": sum(1 for c in channels if c["active_sweeps"]),
        "occupied_cutoff": occupied_cutoff(c["duty"] for c in channels),
        "occupied_buckets": sum(1 for c in channels if c["occupied"]),
        "floor": "hourly",
        "groups": acc.groups(exact=True),
        "channels": channels,
    }


def report_csv(report: dict) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["slot", "freq_mhz", "duty_pct", "active_sweeps", "bursts", "mean_peak_db", "max_db",
                     "occupied", "protocol", "confidence"])
    for c in report.get("channels", []):
        writer.writerow([c.get("slot", ""), "%.4f" % (c["freq_hz"] / 1e6), "%.2f" % (c["duty"] * 100), c["active_sweeps"],
                         c["bursts"], c["mean_peak_db"], c["max_db"], "yes" if c.get("occupied") else "no",
                         c.get("protocol", ""), c.get("confidence", "")])
    return out.getvalue()


def summarize(report: dict) -> dict:
    """The small record the saved-surveys list shows."""
    return {
        "id": report["id"], "label": report["meta"]["label"], "region": report["region"],
        "started_at": report["started_at"], "duration_s": report["duration_s"],
        "sweeps": report["sweeps"], "occupied_buckets": report["occupied_buckets"],
        "stopped_reason": report["stopped_reason"],
    }


class SurveyStore:
    """Finished reports as JSON files in one directory; oldest dropped past ``MAX_SAVED``."""

    def __init__(self, directory: Path, max_saved: int = MAX_SAVED) -> None:
        self.directory = Path(directory)
        self.max_saved = max_saved

    def save(self, report: dict) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / (report["id"] + ".json")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(report, separators=(",", ":")), "utf-8")
        tmp.replace(path)
        for old in self._ids()[self.max_saved:]:
            (self.directory / (old + ".json")).unlink(missing_ok=True)

    def _ids(self) -> list:
        """Saved ids, newest first (ids sort by start time)."""
        try:
            names = [p.stem for p in self.directory.glob("survey-*.json")]
        except OSError:
            return []
        return sorted((n for n in names if is_valid_id(n)), reverse=True)

    def list(self) -> list:
        out = []
        for survey_id in self._ids():
            report = self.load(survey_id)
            if report is not None:
                out.append(summarize(report))
        return out

    def load(self, survey_id: str) -> Optional[dict]:
        if not is_valid_id(survey_id):
            return None
        try:
            report = json.loads((self.directory / (survey_id + ".json")).read_text("utf-8"))
            if report.get("version") != _REPORT_VERSION or report.get("id") != survey_id:
                return None
            summarize(report)    # shape check
            return report
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def delete(self, survey_id: str) -> bool:
        if not is_valid_id(survey_id):
            return False
        path = self.directory / (survey_id + ".json")
        try:
            path.unlink()
            return True
        except OSError:
            return False
