"""Receiver settings validation for the LoRa spectrum plugin (stdlib only)."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from .bands import DEFAULT_REGION, band_for


@dataclass(frozen=True)
class SpectrumSettings:
    region: str = DEFAULT_REGION
    interval_s: float = 1.0      # time for one full pass over the band
    gain_db: float = 0.0         # 0 = automatic gain
    bin_khz: float = 25.0
    threshold_db: float = 10.0   # excess over baseline that counts as activity
    ppm: int = 0                 # dongle crystal correction passed to rtl_power -p

    def as_dict(self) -> dict:
        return asdict(self)


_LIMITS = {
    "interval_s": (0.5, 60.0),
    "gain_db": (0.0, 50.0),
    "bin_khz": (10.0, 100.0),
    "threshold_db": (3.0, 30.0),
    "ppm": (-100.0, 100.0),
}


def _number(name: str, value) -> float:
    if isinstance(value, bool):
        raise ValueError("%s must be a number" % name)
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number" % name) from None
    low, high = _LIMITS[name]
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError("%s must be between %g and %g" % (name, low, high))
    return number


def build_settings(base: SpectrumSettings, overrides: dict) -> SpectrumSettings:
    """Return *base* updated with the non-None *overrides*, validating everything."""
    values = base.as_dict()
    for key, value in overrides.items():
        if value is not None and key in values:
            values[key] = value
    band_for(values["region"])
    for name in _LIMITS:
        values[name] = _number(name, values[name])
    values["ppm"] = int(round(values["ppm"]))    # rtl_power takes whole ppm
    return SpectrumSettings(**values)
