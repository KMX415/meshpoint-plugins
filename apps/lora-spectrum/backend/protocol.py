"""Protocol evidence for the LoRa spectrum plugin (stdlib only).

An ``rtl_power`` sweep gives power against frequency, nothing more. It cannot decode, and the
width it measures is a poor guide to LoRa bandwidth (a chirp crosses its channel during the
integration, so a 250 kHz packet usually measures well under 250 kHz). So the evidence used here is:

* a packet decoded by the concentrator on that channel (``confirmed``);
* the channel's frequency matching a known plan: a Meshtastic default slot, a published MeshCore
  preset, the US915 LoRaWAN uplink grid, or any slot on a Meshtastic grid;
* a width too large to be LoRa at all (``wideband``).

A frequency match is a *guess* at best: with grids spaced 125-250 kHz and a tolerance of
about 10 kHz, a random signal lands on one of them a good share of the time. Each guess states that
chance. ``fsk``, ``802.15.4g`` and "other LoRa" need IQ capture or a decode and are not assigned here.

Channel plans, checked on 2026-10-22:

* Meshtastic: firmware ``src/mesh/RadioInterface.cpp`` and ``MeshRadio.h``. Slot ``n`` of a
  ``bw`` kHz grid sits at ``start + bw/2000 + n*bw/1000`` MHz, there are ``round(span/(bw/1000))``
  slots, and a default-named channel uses slot ``djb2(preset name) % slots``.
* LoRaWAN US915 uplink: 125 kHz channels at 902.3 + 0.2 n MHz (n = 0..63) and 500 kHz channels at
  903.0 + 1.6 n MHz (n = 0..7), as listed by The Things Network's frequency plans.
* MeshCore: the US preset in the project FAQ (910.525 MHz, SF7, BW 62.5 kHz) and the AU and NZ
  presets in ``docs/radio_presets.md``. Presets are community suggestions; any frequency is legal.
"""

from __future__ import annotations

from statistics import median
from typing import Optional

LABELS = ("meshtastic", "meshcore", "lorawan", "wideband", "unknown")
CONFIDENCE = ("guess", "likely", "confirmed")

DEFAULT_TOL_HZ = 10_000.0
LEGACY_TOL_HZ = 15_000.0        # entries saved before mean frequency was tracked (bucket centre only)
WIDEBAND_HZ = 700_000.0         # wider than the widest LoRa channel (500 kHz) with room for skirts
MIN_WIDEBAND_SAMPLES = 3

# Meshtastic regions the plugin can sweep, with the firmware's band edges (MHz).
_MESHTASTIC_BANDS = {
    "US": (902.0, 928.0),
    "ANZ": (915.0, 928.0),
    "EU_868": (869.4, 869.65),
    "IN": (865.0, 867.0),
    "KR": (920.0, 923.0),
    "SG_923": (917.0, 925.0),
}
# Bandwidth (kHz) of each standard preset, keyed by the name a default channel carries
# (``getModemPresetDisplayName``); a default channel hashes this name to pick its slot.
_PRESETS = {
    "LongFast": 250.0, "LongSlow": 125.0, "LongMod": 125.0, "LongTurbo": 500.0,
    "MediumFast": 250.0, "MediumSlow": 250.0, "MediumTurbo": 500.0,
    "ShortFast": 250.0, "ShortSlow": 250.0, "ShortTurbo": 500.0,
}
_GRID_BWS_KHZ = (125.0, 250.0, 500.0)

_MESHCORE_PRESETS = {
    "US": ((910.525, 62.5, "US/Canada narrow"),),
    "ANZ": ((916.575, 62.5, "Australia narrow"), (917.375, 62.5, "New Zealand narrow")),
}
_LORAWAN_REGIONS = ("US",)


def djb2(text: str) -> int:
    """The firmware's string hash (djb2, 32-bit)."""
    value = 5381
    for byte in text.encode("utf-8"):
        value = (value * 33 + byte) & 0xFFFFFFFF
    return value


def _slots(region: str, bw_khz: float) -> Optional[tuple]:
    """``(first_centre_hz, slot_width_hz, count)`` for a Meshtastic grid, or None."""
    band = _MESHTASTIC_BANDS.get(region)
    if band is None:
        return None
    width_mhz = bw_khz / 1000.0
    count = round((band[1] - band[0]) / width_mhz)
    if count < 1:
        return None
    return ((band[0] + bw_khz / 2000.0) * 1e6, width_mhz * 1e6, count)


SURVEY_SLOT_KHZ = 250.0
MIN_SURVEY_SLOTS = 4


def survey_slots(region: str) -> Optional[tuple]:
    """``(first_centre_hz, slot_width_hz, count)`` of the 250 kHz Meshtastic grid a survey tallies per
    slot, or None when the region has too few slots (EU 868) for a per-slot report to mean much."""
    grid = _slots(region, SURVEY_SLOT_KHZ)
    return grid if grid and grid[2] >= MIN_SURVEY_SLOTS else None


def plan_groups(region: str) -> list:
    """Channel-plan groups to tally in a survey: ``[(name, [(centre_hz, bandwidth_hz), ...]), ...]``.

    The same groups as the US915 survey kit: the LoRaWAN US915 uplink sub-bands, 500 kHz uplink and
    downlink/beacon channels, Meshtastic's LongFast default slot and the published MeshCore presets.
    Channels outside the swept band are dropped by the accumulator.
    """
    out = []
    if region in _LORAWAN_REGIONS:
        for sb in range(8):
            out.append(("LoRaWAN uplink 125 kHz, sub-band %d" % (sb + 1),
                        [((902.3 + 0.2 * (8 * sb + k)) * 1e6, 125e3) for k in range(8)]))
        out.append(("LoRaWAN uplink 500 kHz", [((903.0 + 1.6 * n) * 1e6, 500e3) for n in range(8)]))
        out.append(("LoRaWAN downlink / beacon 500 kHz", [((923.3 + 0.6 * n) * 1e6, 500e3) for n in range(8)]))
    for name, centre, bw, slot in meshtastic_default_slots(region):
        if name == "LongFast":
            out.append(("Meshtastic LongFast default slot (%.3f MHz)" % (centre / 1e6), [(centre, bw * 1e3)]))
    for freq_mhz, bw, name in _MESHCORE_PRESETS.get(region, ()):
        out.append(("MeshCore %s preset (%.3f MHz)" % (name, freq_mhz), [(freq_mhz * 1e6, bw * 1e3)]))
    return out


def meshtastic_default_slots(region: str) -> list:
    """Default-channel slots per preset: ``(name, centre_hz, bw_khz, slot_number)`` (1-based)."""
    out = []
    for name, bw in _PRESETS.items():
        grid = _slots(region, bw)
        if grid is None:
            continue
        first, width, count = grid
        slot = djb2(name) % count
        out.append((name, first + slot * width, bw, slot + 1))
    return out


def _nearest_slot(region: str, bw_khz: float, freq_hz: float):
    """``(distance_hz, centre_hz, slot_number, spacing_hz)`` of the closest slot, or None."""
    grid = _slots(region, bw_khz)
    if grid is None:
        return None
    first, width, count = grid
    index = min(count - 1, max(0, round((freq_hz - first) / width)))
    centre = first + index * width
    return abs(freq_hz - centre), centre, index + 1, width


def _lorawan_candidates(freq_hz: float) -> list:
    """Nearest US915 uplink channel on each grid: ``(distance, centre, channel, spacing, bw_khz)``."""
    out = []
    for first, step, count, first_channel, bw in ((902.3e6, 0.2e6, 64, 0, 125.0), (903.0e6, 1.6e6, 8, 64, 500.0)):
        index = min(count - 1, max(0, round((freq_hz - first) / step)))
        centre = first + index * step
        out.append((abs(freq_hz - centre), centre, first_channel + index, step, bw))
    return out


def _chance(tol_hz: float, spacing_hz: float) -> float:
    """Probability that a random frequency lies within *tol_hz* of some slot of a grid."""
    return min(1.0, 2.0 * tol_hz / spacing_hz)


def candidates(region: str, freq_hz: float, tol_hz: float = DEFAULT_TOL_HZ) -> list:
    """Every plan entry within *tol_hz* of *freq_hz*, best first.

    Each is a dict ``{label, rank, distance_hz, text, chance}``. ``rank`` 2 = a specific default
    slot or published preset (strong), 1 = a grid position (weak).
    """
    found = []
    for name, centre, bw, slot in meshtastic_default_slots(region):
        d = abs(freq_hz - centre)
        if d <= tol_hz:
            found.append({"label": "meshtastic", "rank": 2, "distance_hz": d, "chance": None,
                          "text": "default %s slot %d (%.3f MHz, %g kHz)" % (name, slot, centre / 1e6, bw)})
    for freq_mhz, bw, name in _MESHCORE_PRESETS.get(region, ()):
        d = abs(freq_hz - freq_mhz * 1e6)
        if d <= tol_hz:
            found.append({"label": "meshcore", "rank": 2, "distance_hz": d, "chance": None,
                          "text": "MeshCore %s preset (%.3f MHz, %g kHz)" % (name, freq_mhz, bw)})
    for bw in _GRID_BWS_KHZ:
        near = _nearest_slot(region, bw, freq_hz)
        if near and near[0] <= tol_hz:
            found.append({"label": "meshtastic", "rank": 1, "distance_hz": near[0],
                          "chance": _chance(tol_hz, near[3]),
                          "text": "Meshtastic %g kHz grid, slot %d (%.3f MHz)" % (bw, near[2], near[1] / 1e6)})
    if region in _LORAWAN_REGIONS:
        for d, centre, channel, step, bw in _lorawan_candidates(freq_hz):
            if d <= tol_hz:
                found.append({"label": "lorawan", "rank": 1, "distance_hz": d, "chance": _chance(tol_hz, step),
                              "text": "LoRaWAN US915 %g kHz uplink channel %d (%.3f MHz)" % (bw, channel, centre / 1e6)})
    found.sort(key=lambda c: (-c["rank"], c["distance_hz"]))
    return found


def classify(region: str, freq_hz: Optional[float], *, widths_hz=(), confirmed: Optional[dict] = None,
             legacy: bool = False, known: Optional[tuple] = None) -> dict:
    """Best label for one channel: ``{label, confidence, evidence, candidates}``.

    *freq_hz* is the channel's mean (ppm-corrected) burst frequency, *widths_hz* the recent
    burst widths, *confirmed* a map of protocol name to the number of concentrator-decoded packets
    seen on the channel, *legacy* marks a frequency known only to its bucket, and *known* is the
    concentrator's own channel as ``(centre_hz, bandwidth_hz, label, decoded_count)``: a burst
    inside it is the same signal, even when sweep noise puts it in a neighbouring bucket.
    """
    evidence = []
    confirmed = {k: v for k, v in (confirmed or {}).items() if v and k in LABELS}
    if confirmed:
        label = max(confirmed, key=confirmed.get)
        evidence.append("the concentrator decoded %d %s packet%s on this channel"
                        % (confirmed[label], label, "" if confirmed[label] == 1 else "s"))
        others = {k: v for k, v in confirmed.items() if k != label}
        if others:
            evidence.append("also decoded: " + ", ".join("%d %s" % (v, k) for k, v in sorted(others.items())))
        return {"label": label, "confidence": "confirmed", "evidence": evidence, "candidates": []}

    widths = [w for w in widths_hz if w and w > 0]
    if len(widths) >= MIN_WIDEBAND_SAMPLES and median(widths) >= WIDEBAND_HZ:
        return {"label": "wideband", "confidence": "likely", "candidates": [],
                "evidence": ["median burst width %d kHz is wider than any LoRa channel (500 kHz max), "
                             "so this is probably interference or a wideband source" % (median(widths) / 1000)]}

    if freq_hz is None:
        return {"label": "unknown", "confidence": "guess", "evidence": ["no frequency recorded"], "candidates": []}

    if known is not None:
        centre, bandwidth, label, count = known
        if abs(freq_hz - centre) <= bandwidth / 2 + (LEGACY_TOL_HZ if legacy else DEFAULT_TOL_HZ):
            return {"label": label, "confidence": "likely", "candidates": [], "evidence": [
                "inside the concentrator's channel (%.3f MHz, %g kHz wide), where it decoded %d %s packet%s"
                % (centre / 1e6, bandwidth / 1000, count, label, "" if count == 1 else "s")]}

    tol = LEGACY_TOL_HZ if legacy else DEFAULT_TOL_HZ
    found = candidates(region, freq_hz, tol)
    if not found:
        return {"label": "unknown", "confidence": "guess", "candidates": [],
                "evidence": ["%.3f MHz is not on a known Meshtastic, MeshCore or LoRaWAN channel" % (freq_hz / 1e6)]}
    best = found[0]
    rivals = sorted({c["label"] for c in found if c["rank"] == best["rank"] and c["label"] != best["label"]})
    for c in found[:4]:
        note = "" if c["chance"] is None else (
            "; about %d%% of random frequencies would also fit" % round(c["chance"] * 100))
        evidence.append("%s, %.1f kHz away%s" % (c["text"], c["distance_hz"] / 1000.0, note))
    if best["rank"] == 2 and not rivals and not legacy:
        confidence = "likely"
    else:
        confidence = "guess"
        if rivals:
            evidence.append("ambiguous: also fits " + ", ".join(rivals))
    return {"label": best["label"], "confidence": confidence, "evidence": evidence, "candidates": found[:4]}
