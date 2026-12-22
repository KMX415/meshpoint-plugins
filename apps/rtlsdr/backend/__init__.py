"""RTL-SDR plugin -- entry point.

The page itself is declared in plugin.toml ([sidebar]). The backend serves the page's Dongle panel:
which RTL-SDR is plugged in, what is using it, and an admin-only USB reset.
"""

from __future__ import annotations


def register(reg) -> None:
    from .dongle import DongleManager
    from .routes import init_routes, router

    reg.add_router(router)
    reg.add_service("rtlsdr-dongle", lambda _context: DongleManager(), lambda service, _context: init_routes(service))
