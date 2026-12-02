"""rtl_tcp endpoints: status / start / stop / keep-running / bind.

Changing who can connect (``PUT /bind``) is admin-only, audited, saved to local.yaml as
``plugins.rtltcp.bind``, and refused while the server runs.
"""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StrictBool

from src.api.audit import AuditLogWriter
from src.api.audit.dependencies import get_audit_writer
from src.api.auth.dependencies import require_admin
from src.api.auth.jwt_session import SessionClaims

from .listener import RtlTcpListener

router = APIRouter(prefix="/api/rtltcp", tags=["rtltcp"])

_listener: Optional[RtlTcpListener] = None


def init_routes(listener: RtlTcpListener) -> None:
    global _listener
    _listener = listener


def reset_routes() -> None:
    global _listener
    _listener = None


def _require_listener() -> RtlTcpListener:
    if _listener is None:
        raise HTTPException(503, "Listener not initialised")
    return _listener


@router.get("/status")
async def status():
    return _require_listener().poll()


@router.post("/start")
async def start(_claims: SessionClaims = Depends(require_admin)):
    listener = _require_listener()
    try:
        await listener.start()
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))
    return listener.status()


@router.post("/stop")
async def stop(_claims: SessionClaims = Depends(require_admin)):
    listener = _require_listener()
    await listener.stop()
    return listener.status()


def _persist_setting(key: str, value) -> None:
    """Save ``plugins.rtltcp.<key>`` to local.yaml, merged into what that section holds on disk now
    (save_section_to_yaml merges one level deep only, so the plugin's other keys must be carried)."""
    import yaml

    from src.config import _get_local_yaml_path, save_section_to_yaml

    current: dict = {}
    path = _get_local_yaml_path()
    if path.exists():
        with open(path) as fh:
            data = yaml.safe_load(fh) or {}
        section = data.get("plugins")
        if isinstance(section, dict) and isinstance(section.get("rtltcp"), dict):
            current = dict(section["rtltcp"])
    current[key] = value
    save_section_to_yaml("plugins", {"rtltcp": current})


def _persist_keep_running(value: bool) -> None:
    _persist_setting("keep_running", bool(value))


def _persist_bind(value: str) -> None:
    _persist_setting("bind", value)


class KeepRunningRequest(BaseModel):
    keep_running: StrictBool


@router.put("/keep-running")
async def set_keep_running(
    req: KeepRunningRequest,
    _claims: SessionClaims = Depends(require_admin),
    audit: AuditLogWriter = Depends(get_audit_writer),
):
    listener = _require_listener()
    with audit.timed_action(
        user=_claims.subject,
        action="config.plugin_update",
        params={"plugin_id": "rtltcp", "keep_running": req.keep_running},
    ):
        try:
            _persist_keep_running(req.keep_running)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
    listener.set_keep_running(req.keep_running)
    return listener.status()


class BindRequest(BaseModel):
    bind: Literal["localhost", "tailscale", "all"]


@router.put("/bind")
async def set_bind(
    req: BindRequest,
    _claims: SessionClaims = Depends(require_admin),
    audit: AuditLogWriter = Depends(get_audit_writer),
):
    """Choose who can connect: this device only, the Tailscale network, or the whole local network."""
    listener = _require_listener()
    if listener.running:
        raise HTTPException(409, "Stop the server before changing who can connect")
    with audit.timed_action(
        user=_claims.subject,
        action="config.plugin_update",
        params={"plugin_id": "rtltcp", "bind": req.bind},
    ):
        try:
            _persist_bind(req.bind)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
    listener.set_bind(req.bind)
    return listener.status()
