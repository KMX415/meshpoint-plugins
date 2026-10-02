"""Sweep parsing and burst detection for the LoRa spectrum plugin (stdlib only).

``rtl_power`` prints one CSV line per tuning hop::

    date, time, hz_low, hz_high, hz_step, samples, dB, dB, ...

``SweepAssembler`` stitches the hops of one pass into a single row on a fixed
frequency grid. ``BurstDetector`` compares each row to a slow per-bin baseline and
reports contiguous excess-power spans ("emissions"). It does not identify the
protocol; a span is only energy above the baseline.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median

FLOOR_DB = -120.0
MIN_COVERAGE = 0.5


@dataclass(frozen=True)
class Hop:
    lo_hz: float
    hi_hz: float
    step_hz: float
    powers: tuple


@dataclass(frozen=True)
class Emission:
    center_hz: float
    width_hz: float
    peak_db: float
    snr_db: float
    new: bool


def parse_rtl_power_line(line: str):
    """Parse one rtl_power CSV line into a ``Hop``; ``None`` if it is not one."""
    parts = [p.strip() for p in line.strip().split(",")]
    if len(parts) < 7:
        return None
    try:
        lo, hi, step = float(parts[2]), float(parts[3]), float(parts[4])
    except ValueError:
        return None
    if not (math.isfinite(lo) and math.isfinite(hi) and math.isfinite(step)):
        return None
    if step <= 0 or hi <= lo:
        return None
    powers = []
    for text in parts[6:]:
        try:
            value = float(text)
        except ValueError:
            value = FLOOR_DB
        powers.append(value if math.isfinite(value) else FLOOR_DB)
    return Hop(lo, hi, step, tuple(powers)) if powers else None


class SweepAssembler:
    """Merge hops into full-band rows on a grid of *bin_hz* wide bins.

    A new sweep is detected when a hop starts at or below the previous hop's start
    frequency (rtl_power always walks upward). The completed row is returned when
    that happens; a row covering less than ``MIN_COVERAGE`` of the band is dropped.
    """

    def __init__(self, band_lo_hz: float, band_hi_hz: float, bin_hz: float) -> None:
        if bin_hz <= 0 or band_hi_hz <= band_lo_hz:
            raise ValueError("Invalid sweep band")
        self.band_lo_hz = band_lo_hz
        self.bin_hz = bin_hz
        self.n_bins = max(1, round((band_hi_hz - band_lo_hz) / bin_hz))
        self._row = [None] * self.n_bins
        self._last_lo = None

    def add(self, hop: Hop):
        done = None
        if self._last_lo is not None and hop.lo_hz <= self._last_lo:
            done = self._finish()
        self._last_lo = hop.lo_hz
        for k, power in enumerate(hop.powers):
            freq = hop.lo_hz + (k + 0.5) * hop.step_hz
            idx = int((freq - self.band_lo_hz) // self.bin_hz)
            if 0 <= idx < self.n_bins:
                current = self._row[idx]
                self._row[idx] = power if current is None else max(current, power)
        return done

    def _finish(self):
        row, self._row = self._row, [None] * self.n_bins
        seen = [v for v in row if v is not None]
        if len(seen) < MIN_COVERAGE * self.n_bins:
            return None
        fill = median(seen)
        return [fill if v is None else v for v in row]


class BurstDetector:
    """Detect spans of excess power relative to a slow per-bin baseline.

    The baseline follows only inactive bins, so bursts are not absorbed. A bin that
    stays active for ``persist_sweeps`` sweeps (a steady carrier, not a burst) is
    folded into the baseline.
    """

    def __init__(
        self,
        n_bins: int,
        bin_hz: float,
        band_lo_hz: float,
        threshold_db: float = 10.0,
        alpha: float = 0.02,
        min_width_hz: float = 50_000.0,
        persist_sweeps: int = 30,
    ) -> None:
        self.n_bins = n_bins
        self.bin_hz = bin_hz
        self.band_lo_hz = band_lo_hz
        self.threshold_db = threshold_db
        self.alpha = alpha
        self.min_width_hz = min_width_hz
        self.persist_sweeps = persist_sweeps
        self._baseline = None
        self._run = [0] * n_bins
        self._prev_active = [False] * n_bins

    def process(self, row):
        """Return ``(emissions, noise_floor_db)`` for one assembled row."""
        if len(row) != self.n_bins:
            raise ValueError("Row length does not match the detector grid")
        floor = median(row)
        if self._baseline is None:
            self._baseline = list(row)
            return [], floor

        base = self._baseline
        active = [row[i] - base[i] >= self.threshold_db for i in range(self.n_bins)]
        emissions = self._spans(row, base, active)

        for i in range(self.n_bins):
            if active[i]:
                self._run[i] += 1
                if self._run[i] > self.persist_sweeps:
                    base[i] = row[i]
            else:
                self._run[i] = 0
                base[i] += self.alpha * (row[i] - base[i])
        self._prev_active = active
        return emissions, floor

    def _spans(self, row, base, active):
        n = self.n_bins
        found = []
        i = 0
        while i < n:
            if not active[i]:
                i += 1
                continue
            start = end = i
            j = i + 1
            while j < n:
                if active[j]:
                    end = j
                    j += 1
                elif j + 1 < n and active[j + 1]:
                    j += 1
                else:
                    break
            i = end + 1
            width = (end - start + 1) * self.bin_hz
            if width < self.min_width_hz:
                continue
            window = range(start, end + 1)
            lo = max(0, start - 1)
            hi = min(n, end + 2)
            found.append(Emission(
                center_hz=self.band_lo_hz + (start + end + 1) / 2 * self.bin_hz,
                width_hz=width,
                peak_db=max(row[k] for k in window),
                snr_db=max(row[k] - base[k] for k in window),
                new=not any(self._prev_active[k] for k in range(lo, hi)),
            ))
        return found


def downsample_max(row, columns: int):
    """Max-pool *row* to at most *columns* integer dB values (keeps short bursts)."""
    n = len(row)
    if columns <= 0:
        raise ValueError("columns must be positive")
    if n <= columns:
        return [int(round(v)) for v in row]
    out = []
    for c in range(columns):
        lo = c * n // columns
        hi = max(lo + 1, (c + 1) * n // columns)
        out.append(int(round(max(row[lo:hi]))))
    return out
