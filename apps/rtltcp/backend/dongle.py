"""Which RTL-SDR is plugged in, read from sysfs without opening it (another receiver may hold it).

Used to decide whether the dongle has a software-switchable bias tee. Only RTL-SDR Blog dongles
(V3/V4 with Blog firmware strings: manufacturer "RTLSDRBlog", product "Blog V...") are treated as having
one. On other dongles ``rtl_tcp -T`` and ``rtl_biast`` drive GPIO 0, which may be unconnected or wired
to something else, so the plugin leaves it alone. Older Blog V3s that report generic "Realtek" strings
can be declared with ``plugins.rtltcp.bias_tee_capable: true``.

rtl_tcp opens device index 0. With several RTL dongles the index order is libusb's, which sysfs cannot
tell us for certain, so the bias tee counts as present only if every RTL dongle has one.
"""

from __future__ import annotations

import os

SYSFS_USB = "/sys/bus/usb/devices"

# USB vendor:product IDs librtlsdr drives (its known-devices table).
KNOWN_RTL_IDS = frozenset({
    "0bda:2832", "0bda:2838", "0413:6680", "0413:6f0f", "0458:707f", "0ccd:00a9", "0ccd:00b3", "0ccd:00b4",
    "0ccd:00b5", "0ccd:00b7", "0ccd:00b8", "0ccd:00b9", "0ccd:00c0", "0ccd:00c6", "0ccd:00d3", "0ccd:00d7",
    "0ccd:00e0", "1554:5020", "15f4:0131", "15f4:0133", "185b:0620", "185b:0650", "185b:0680", "1b80:d393",
    "1b80:d394", "1b80:d395", "1b80:d397", "1b80:d398", "1b80:d39d", "1b80:d3a4", "1b80:d3a8", "1b80:d3af",
    "1b80:d3b0", "1d19:1101", "1d19:1102", "1d19:1103", "1d19:1104", "1f4d:a803", "1f4d:b803", "1f4d:c803",
    "1f4d:d286", "1f4d:d803",
})


def _read(path: str) -> str:
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def find_dongles(root: str = SYSFS_USB) -> list:
    """RTL-SDR dongles on the USB bus, in bus/device-number order."""
    found = []
    try:
        entries = os.listdir(root)
    except OSError:
        return found
    for name in entries:
        base = os.path.join(root, name)
        usb_id = "%s:%s" % (_read(os.path.join(base, "idVendor")), _read(os.path.join(base, "idProduct")))
        if usb_id not in KNOWN_RTL_IDS:
            continue
        try:
            order = (int(_read(os.path.join(base, "busnum")) or 0), int(_read(os.path.join(base, "devnum")) or 0))
        except ValueError:
            order = (0, 0)
        found.append({"usb_id": usb_id, "manufacturer": _read(os.path.join(base, "manufacturer")),
                      "product": _read(os.path.join(base, "product")), "serial": _read(os.path.join(base, "serial")),
                      "_order": order})
    found.sort(key=lambda d: d["_order"])
    for d in found:
        d.pop("_order")
    return found


def has_switchable_bias_tee(d: dict) -> bool:
    return d.get("manufacturer", "").lower() == "rtlsdrblog" and d.get("product", "").lower().startswith("blog v")


def describe(override: bool = False, root: str = SYSFS_USB) -> dict:
    """``{"found", "count", "name", "bias_tee_capable", "reason"}`` for the dongle rtl_tcp will open."""
    dongles = find_dongles(root)
    if not dongles:
        return {"found": False, "count": 0, "name": "", "bias_tee_capable": bool(override),
                "reason": "declared in plugins.rtltcp.bias_tee_capable" if override else "no RTL-SDR dongle found"}
    first = dongles[0]
    name = " ".join(x for x in (first["manufacturer"], first["product"]) if x) or first["usb_id"]
    if override:
        capable, reason = True, "declared in plugins.rtltcp.bias_tee_capable"
    elif all(has_switchable_bias_tee(d) for d in dongles):
        capable, reason = True, "RTL-SDR Blog dongle"
    elif len(dongles) > 1:
        capable, reason = False, "several RTL-SDR dongles are plugged in and not all are RTL-SDR Blog models"
    else:
        capable, reason = False, "%s has no known software-switchable bias tee" % name
    return {"found": True, "count": len(dongles), "name": name, "bias_tee_capable": capable, "reason": reason}

