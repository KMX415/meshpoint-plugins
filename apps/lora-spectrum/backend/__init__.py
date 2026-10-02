"""LoRa spectrum plugin -- entry point.

Meshpoint's plugin loader imports this module and calls ``register(reg)`` when
``plugins.lora-spectrum.enabled: true`` is set in config. Imports are deferred into
``register()`` so the stdlib-only modules (``bands``, ``sweep``, ``history``,
``settings``) can be imported for their own tests without FastAPI or Meshpoint.
"""

from __future__ import annotations


def register(reg) -> None:
    from .routes import init_routes, router
    from .service import SpectrumService

    def build(context):
        storage = getattr(context.config, "storage", None)
        return SpectrumService(
            reg.config,
            getattr(reg, "radio_region", "US"),
            getattr(storage, "database_path", None),
        )

    reg.add_router(router)
    reg.add_service("lora-spectrum", build, lambda service, context: init_routes(service))
