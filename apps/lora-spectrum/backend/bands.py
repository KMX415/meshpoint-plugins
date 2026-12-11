"""Region band table for the LoRa spectrum sweep (stdlib only).

Keys and edges match Meshpoint's ``_REGION_BAND_LIMITS_HZ`` in
``src/hal/concentrator_config.py`` so a unit sweeps the same allocation its
concentrator is configured for. The RTL-SDR can only look at ~2.4 MHz at a time,
so wider allocations are swept in hops; see ``sweep.py``.
"""

from __future__ import annotations

REGION_BANDS: dict[str, dict] = {
    "US": {"name": "US 915", "lo_hz": 902_000_000, "hi_hz": 928_000_000},
    "EU_868": {"name": "EU 868", "lo_hz": 863_000_000, "hi_hz": 870_000_000},
    "ANZ": {"name": "Australia/NZ", "lo_hz": 915_000_000, "hi_hz": 928_000_000},
    "IN": {"name": "India 865", "lo_hz": 865_000_000, "hi_hz": 867_000_000},
    "KR": {"name": "Korea 920", "lo_hz": 920_000_000, "hi_hz": 923_000_000},
    "SG_923": {"name": "Singapore 923", "lo_hz": 917_000_000, "hi_hz": 925_000_000},
}

DEFAULT_REGION = "US"


def band_for(region: str) -> dict:
    """Return the band entry for *region* or raise ``ValueError``."""
    try:
        return REGION_BANDS[region]
    except (KeyError, TypeError):
        raise ValueError(
            "Unsupported region: %r (choose one of %s)" % (region, ", ".join(REGION_BANDS))
        ) from None


def band_list() -> list[dict]:
    return [
        {"region": key, "name": band["name"], "lo_hz": band["lo_hz"], "hi_hz": band["hi_hz"]}
        for key, band in REGION_BANDS.items()
    ]
