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
        radio = getattr(context.config, "radio", None)
        freq_mhz = getattr(radio, "frequency_mhz", None)
        bw_khz = getattr(radio, "bandwidth_khz", None)
        channel = None
        if isinstance(freq_mhz, (int, float)) and isinstance(bw_khz, (int, float)) and freq_mhz > 0 and bw_khz > 0:
            channel = (float(freq_mhz) * 1e6, float(bw_khz) * 1e3)
        return SpectrumService(
            reg.config,
            getattr(reg, "radio_region", "US"),
            getattr(storage, "database_path", None),
            radio=channel,
        )

    reg.add_router(router)
    def wire(service, context):
        init_routes(service)
        service.attach_pipeline(getattr(context, "pipeline", None))

    reg.add_service("lora-spectrum", build, wire)
