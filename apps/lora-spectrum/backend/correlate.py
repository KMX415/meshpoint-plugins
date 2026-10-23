"""Match dongle bursts to concentrator packets and estimate the dongle's ppm error (stdlib only).

The concentrator decodes a packet on a known channel; the dongle may also see it as a burst.
Pairing the two gives (a) a measured detection rate against RSSI and (b) the dongle's frequency
error, because a crystal error is a fixed fraction of the carrier frequency.

Meshpoint hands plugins only each packet's nominal channel frequency, bandwidth, SF, RSSI, SNR
and host arrival time. So matching uses the nominal channel and time, and the ppm estimate
relies on many packets from different transmitters averaging out their own errors.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from statistics import median
from typing import Optional

RSSI_BIN_DB = 5
MIN_PPM_SAMPLES = 20
MIN_REFERENCED_SAMPLES = 10
# The HAL's per-packet offset is receiver-relative: channel centre minus transmitter, so a positive
# value means the transmitter is BELOW the centre and the transmitter's true frequency is
# nominal - offset. Measured 2026-10-11 with the Heltec transmitting at known shifts: reported
# offset versus true shift has slope -1.001 (+5 kHz reads -4489 Hz, -5 kHz reads +5516 Hz).
FREQ_OFFSET_SIGN = -1
MAX_PPM_SAMPLES = 500
# A frequency error larger than this cannot be a crystal (dongle plus transmitter) and is a
# noise burst paired with the wrong packet, so it is kept out of the ppm estimate. It does not
# affect hit counting.
MAX_PLAUSIBLE_PPM = 30.0
MAX_RECORDS = 2000
HIT_WIDTH_RATIO = (0.2, 3.0)    # burst width / packet bandwidth that can be the same signal
PPM_WIDTH_RATIO = (0.7, 1.3)    # tighter: only near-complete bursts give a trustworthy centre


@dataclass(frozen=True)
class PacketObs:
    t: float
    freq_hz: float
    bw_hz: float
    rssi: Optional[float] = None
    snr: Optional[float] = None
    sf: int = 0
    freq_offset_hz: Optional[float] = None    # concentrator's measured transmitter offset
    protocol: Optional[str] = None            # "meshtastic" / "meshcore" as the concentrator decoded it


@dataclass(frozen=True)
class BurstObs:
    t: float
    freq_hz: float          # sub-bin centroid when available
    width_hz: float
    snr_db: float = 0.0
    profile: tuple = ()
    profile_lo_hz: float = 0.0
    bin_hz: float = 0.0
    mid_hz: float = 0.0
    core_width_hz: float = 0.0
    accepted: bool = False    # passed the strong, channel-sized burst filter (calibrate mode)


def rssi_bin(rssi: Optional[float]) -> Optional[int]:
    """Lower edge of the RSSI bin, or ``None`` when the packet carried no RSSI."""
    if rssi is None:
        return None
    return int(rssi // RSSI_BIN_DB) * RSSI_BIN_DB


def plausible_offset(freq_hz: float, offset_hz: float) -> bool:
    """True if *offset_hz* at *freq_hz* is small enough to be crystal error."""
    return freq_hz > 0 and abs(offset_hz) / freq_hz * 1e6 <= MAX_PLAUSIBLE_PPM


def width_ratio(packet: PacketObs, burst: BurstObs) -> float:
    return burst.width_hz / packet.bw_hz if packet.bw_hz > 0 else 0.0


def overlaps(packet: PacketObs, burst: BurstObs, slack_hz: float) -> bool:
    """True if the burst's span touches the packet's channel, allowing *slack_hz* of dongle error."""
    reach = packet.bw_hz / 2 + burst.width_hz / 2 + slack_hz
    return abs(burst.freq_hz - packet.freq_hz) <= reach


class Correlator:
    """Pairs packets with bursts and keeps detection and ppm statistics.

    A packet is settled ``settle_s`` after it arrives, so a burst reported a little later (the
    sweep assembles its row after the packet's time) can still match. ``time_tol_s`` is how far
    apart in time a burst and packet may be; it should be about one sweep period.
    """

    def __init__(self, time_tol_s: float = 2.0, slack_hz: float = 40_000.0, settle_s: float = 3.0) -> None:
        self.time_tol_s = time_tol_s
        self.slack_hz = slack_hz
        self.settle_s = settle_s
        self._packets: "deque[PacketObs]" = deque()
        self._bursts: "deque[BurstObs]" = deque()
        self._claimed: set = set()
        self._opportunities: dict = {}
        self._hits: dict = {}
        self._offsets: "deque[tuple]" = deque(maxlen=MAX_PPM_SAMPLES)
        self._ref_offsets: "deque[tuple]" = deque(maxlen=MAX_PPM_SAMPLES)
        self._records: "deque[dict]" = deque(maxlen=MAX_RECORDS)
        self._matches: list = []
        self.settled = 0
        self.channel_samples = 0
        # Sweep mode estimates ppm from packet matches; calibrate mode from channel bursts.
        self.ppm_from_matches = True

    def add_packet(self, packet: PacketObs) -> None:
        self._packets.append(packet)

    def add_burst(self, burst: BurstObs) -> None:
        self._bursts.append(burst)

    def settle(self, now: float) -> None:
        """Decide hit or miss for every packet old enough to have had its burst reported."""
        while self._packets and now - self._packets[0].t >= self.settle_s:
            packet = self._packets.popleft()
            self._settle_one(packet)
        horizon = now - self.settle_s - 2 * self.time_tol_s
        while self._bursts and self._bursts[0].t < horizon:
            self._claimed.discard(id(self._bursts.popleft()))

    def _fits(self, packet: PacketObs, burst: BurstObs) -> bool:
        return (
            abs(burst.t - packet.t) <= self.time_tol_s
            and HIT_WIDTH_RATIO[0] <= width_ratio(packet, burst) <= HIT_WIDTH_RATIO[1]
            and overlaps(packet, burst, self.slack_hz)
        )

    @staticmethod
    def _claim_key(packet: PacketObs, burst: BurstObs) -> tuple:
        """Smaller wins: closest in time (to 0.1 s), then the stronger packet."""
        return (round(abs(burst.t - packet.t), 1), -(packet.rssi if packet.rssi is not None else -200.0))

    def _has_better_claimant(self, packet: PacketObs, burst: BurstObs) -> bool:
        """True if a packet not yet settled fits *burst* better than *packet* does.

        A weak relay copy often arrives seconds before the strong copy that actually produced
        the burst; settling in arrival order would hand the burst to the weak one.
        """
        mine = self._claim_key(packet, burst)
        return any(self._fits(other, burst) and self._claim_key(other, burst) < mine
                   for other in self._packets)

    def _settle_one(self, packet: PacketObs) -> None:
        best = None
        for burst in self._bursts:
            if id(burst) in self._claimed or not self._fits(packet, burst):
                continue
            if self._has_better_claimant(packet, burst):
                continue
            ratio = width_ratio(packet, burst)
            # Closest centre wins, but a burst far from the packet's width pays a penalty.
            score = abs(burst.freq_hz - packet.freq_hz) + abs(math.log(ratio)) * packet.bw_hz
            if best is None or score < best[0]:
                best = (score, burst)
        key = rssi_bin(packet.rssi)
        self.settled += 1
        self._opportunities[key] = self._opportunities.get(key, 0) + 1
        record = {"t": round(packet.t, 3), "f": int(packet.freq_hz), "bw": int(packet.bw_hz),
                  "rssi": packet.rssi, "snr": packet.snr, "hit": best is not None}
        if best is not None:
            burst = best[1]
            self._matches.append((packet, burst))
            self._claimed.add(id(burst))
            self._hits[key] = self._hits.get(key, 0) + 1
            record.update({"bf": int(burst.freq_hz), "bwid": int(burst.width_hz),
                           "df": int(burst.freq_hz - packet.freq_hz), "dt": round(burst.t - packet.t, 2),
                           "bsnr": round(burst.snr_db, 1)})
            if burst.profile:
                record.update({"prof": list(burst.profile), "plo": int(burst.profile_lo_hz),
                               "pbin": int(burst.bin_hz)})
            if burst.mid_hz:
                record.update({"mid": int(burst.mid_hz), "core": int(burst.core_width_hz)})
            if packet.freq_offset_hz is not None:
                record["foff"] = int(packet.freq_offset_hz)
                if burst.accepted and burst.mid_hz:
                    # The dongle's reading of the transmitter, minus where the concentrator says
                    # the transmitter really was: the transmitter's own error drops out.
                    truth = packet.freq_hz + FREQ_OFFSET_SIGN * packet.freq_offset_hz
                    error = burst.mid_hz - truth
                    record["ref"] = int(error)
                    if plausible_offset(packet.freq_hz, error):
                        self._ref_offsets.append((packet.freq_hz, error))
            offset = burst.freq_hz - packet.freq_hz
            if (self.ppm_from_matches and PPM_WIDTH_RATIO[0] <= width_ratio(packet, burst) <= PPM_WIDTH_RATIO[1]
                    and plausible_offset(packet.freq_hz, offset)):
                self._offsets.append((packet.freq_hz, offset))
        self._records.append(record)

    def add_channel_sample(self, t: float, nominal_hz: float, measured_hz: float, snr_db: float,
                           core_width_hz: float) -> None:
        """Record a strong burst on the channel's nominal frequency as one offset sample.

        The dongle sees it with or without a decoded packet; many senders' own crystal errors
        average out in the median, leaving the dongle's error.
        """
        self.channel_samples += 1
        if plausible_offset(nominal_hz, measured_hz - nominal_hz):
            self._offsets.append((nominal_hz, measured_hz - nominal_hz))
        self._records.append({
            "kind": "channel", "t": round(t, 3), "f": int(nominal_hz), "off": int(measured_hz - nominal_hz),
            "snr": round(snr_db, 1), "core": int(core_width_hz),
        })

    def note_burst(self, t: float, nominal_hz: float, em_mid_hz: float, centroid_hz: float, snr_db: float,
                   width_hz: float, core_width_hz: float, accepted: bool) -> None:
        """Diagnostic: every burst the detector reported on the channel, accepted or not."""
        self._records.append({
            "kind": "burst", "t": round(t, 3), "mid": int(em_mid_hz), "cent": int(centroid_hz),
            "off": int(em_mid_hz - nominal_hz) if em_mid_hz else None, "snr": round(snr_db, 1),
            "w": int(width_hz), "core": int(core_width_hz), "ok": accepted,
        })

    def drain_matches(self) -> list:
        """``(packet, burst)`` pairs matched since the last call, for labelling the burst's channel."""
        out, self._matches = self._matches, []
        return out

    def drain_records(self) -> list:
        """Per-packet outcomes since the last call (for the diagnostic file)."""
        out = list(self._records)
        self._records.clear()
        return out

    @property
    def seen(self) -> int:
        """Settled packets that a burst matched."""
        return sum(self._hits.values())

    def detection_curve(self) -> list:
        """Rows ``{rssi_from, packets, seen, rate}``, weakest first; ``rssi_from`` None = no RSSI."""
        rows = []
        for key in sorted(self._opportunities, key=lambda k: (k is None, k if k is not None else 0)):
            total = self._opportunities[key]
            seen = self._hits.get(key, 0)
            rows.append({"rssi_from": key, "packets": total, "seen": seen, "rate": round(seen / total, 3)})
        return rows

    @staticmethod
    def _robust_ppm(samples, minimum: int) -> dict:
        n = len(samples)
        if n < minimum:
            return {"ppm": None, "spread_ppm": None, "n": n}
        values = [offset / freq * 1e6 for freq, offset in samples]
        centre = median(values)
        mad = median(abs(v - centre) for v in values)
        keep = [v for v in values if abs(v - centre) <= 3 * 1.4826 * mad] if mad > 0 else values
        return {"ppm": round(median(keep), 2), "spread_ppm": round(1.4826 * mad, 2), "n": n}

    def ppm_estimate(self) -> dict:
        """Dongle frequency error in ppm; ``ppm`` is None until there are enough samples.

        Positive means the dongle reports frequencies high; subtract it to correct. With enough
        packets whose offset the concentrator measured, the estimate is *referenced* to the
        concentrator and excludes the transmitters' own crystal errors. Otherwise it falls back to
        the *raw* estimate, which includes them. ``raw_ppm`` is always reported for comparison.
        """
        raw = self._robust_ppm(self._offsets, MIN_PPM_SAMPLES)
        ref = self._robust_ppm(self._ref_offsets, MIN_REFERENCED_SAMPLES)
        if ref["ppm"] is not None:
            chosen, source = ref, "referenced"
        else:
            chosen, source = raw, "raw"
        return {**chosen, "source": source, "raw_ppm": raw["ppm"],
                "referenced_n": len(self._ref_offsets)}
