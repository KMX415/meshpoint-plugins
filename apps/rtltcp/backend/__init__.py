"""rtl_tcp plugin -- entry point.

Meshpoint's plugin loader imports this module and calls ``register(reg)`` when
``plugins.rtltcp.enabled: true`` is set. Imports are deferred so ``backend.listener``
(stdlib only) can be tested without FastAPI.
"""

from __future__ import annotations


def register(reg) -> None:
    from .listener import RtlTcpListener
    from .routes import init_routes, router

    cfg = reg.config
    reg.add_router(router)
    reg.add_listener("rtltcp", lambda: RtlTcpListener.from_config(cfg), init_routes)
