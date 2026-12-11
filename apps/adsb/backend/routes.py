"""ADS-B (air traffic, dump1090) endpoints: start / stop / status.

See ``listener.py`` for the listener class, and ``src/audio/sdr_registry.py``
for why starting this can fail with a 503 while another RTL-SDR listener is
active (only one process can hold the dongle at a time; manual stop
required by design).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import StrictBool, BaseModel, Field

from src.api.audit import AuditLogWriter
from src.api.audit.dependencies import get_audit_writer
from src.api.auth.dependencies import require_admin
from src.api.auth.jwt_session import SessionClaims

from .listener import AdsbListener

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/adsb", tags=["adsb"])

_listener: Optional[AdsbListener] = None
_saved_metric: Optional[bool] = None   # last units written to local.yaml this run
_start_lock = asyncio.Lock()


class StartRequest(BaseModel):
    metric: bool = Field(
        default=True,
        description="Pass dump1090's --metric flag (meters/km/h instead of feet/knots)",
    )


def init_routes(listener: AdsbListener) -> None:
    global _listener, _saved_metric, _start_lock
    _listener = listener
    _saved_metric = None   # unknown until the first successful Start saves it
    _start_lock = asyncio.Lock()


def reset_routes() -> None:
    global _listener, _saved_metric
    _listener = None
    _saved_metric = None


@router.get("/status")
async def status():
    if _listener is None:
        raise HTTPException(503, "Listener not initialised")
    return _listener.poll()


@router.post("/start")
async def start(
    req: StartRequest = StartRequest(),
    _claims: SessionClaims = Depends(require_admin),
):
    if _listener is None:
        raise HTTPException(503, "Listener not initialised")
    global _saved_metric
    # One Start at a time, so what is saved is what the receiver is really running:
    # a second dashboard's Start waits, finds the first one's process up, and
    # records that process's units rather than its own request.
    async with _start_lock:
        try:
            await _listener.start(metric=req.metric)
        except RuntimeError as exc:
            raise HTTPException(503, str(exc))
        state = _listener.status()
        if state["running"] and state["metric"] != _saved_metric:
            # Remember the units so the checkbox and the next Start use them again.
            # A failed save must not fail a start that already succeeded, and is
            # retried by the next Start.
            try:
                _persist_setting("metric", state["metric"])
                _saved_metric = state["metric"]
            except Exception:
                logger.warning("Could not save the ADS-B metric preference", exc_info=True)
    return state


@router.post("/stop")
async def stop(_claims: SessionClaims = Depends(require_admin)):
    if _listener is None:
        raise HTTPException(503, "Listener not initialised")
    await _listener.stop()
    return _listener.status()


class KeepRunningRequest(BaseModel):
    keep_running: StrictBool


def _persist_setting(key: str, value: bool) -> None:
    """Save plugins.adsb.<key> to local.yaml, merged into whatever that
    section holds on disk right now (save_section_to_yaml only merges one
    level deep, so writing {"adsb": {"keep_running": ...}} alone would
    drop "enabled" and the plugin's other keys)."""
    import yaml

    from src.config import _get_local_yaml_path, save_section_to_yaml

    current: dict = {}
    path = _get_local_yaml_path()
    if path.exists():
        with open(path) as fh:
            data = yaml.safe_load(fh) or {}
        section = data.get("plugins")
        if isinstance(section, dict) and isinstance(section.get("adsb"), dict):
            current = dict(section["adsb"])
    current[key] = bool(value)
    save_section_to_yaml("plugins", {"adsb": current})


def _persist_keep_running(value: bool) -> None:
    _persist_setting("keep_running", value)


@router.put("/keep-running")
async def set_keep_running(
    req: KeepRunningRequest,
    _claims: SessionClaims = Depends(require_admin),
    audit: AuditLogWriter = Depends(get_audit_writer),
):
    """Toggle "keep running" (no idle auto-stop) from the tab: saved to
    local.yaml and applied to the running listener straight away."""
    if _listener is None:
        raise HTTPException(503, "Listener not initialised")
    with audit.timed_action(
        user=_claims.subject,
        action="config.plugin_update",
        params={"plugin_id": "adsb", "keep_running": req.keep_running},
    ):
        try:
            _persist_keep_running(req.keep_running)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
    _listener.set_keep_running(req.keep_running)
    return _listener.status()
