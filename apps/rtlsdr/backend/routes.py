"""Dongle panel endpoints: status and USB reset."""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.api.audit import AuditLogWriter
from src.api.audit.dependencies import get_audit_writer
from src.api.auth.dependencies import require_admin
from src.api.auth.jwt_session import SessionClaims

from .dongle import DongleManager

router = APIRouter(prefix="/api/rtlsdr", tags=["rtlsdr"])

_manager: Optional[DongleManager] = None


def init_routes(manager: Optional[DongleManager]) -> None:
    global _manager
    _manager = manager


def _require_manager() -> DongleManager:
    if _manager is None:
        raise HTTPException(503, "RTL-SDR service not running")
    return _manager


class ResetRequest(BaseModel):
    dongle: str = Field(min_length=1, max_length=64)


@router.get("/dongle")
async def dongle_status():
    return await asyncio.to_thread(_require_manager().status)


@router.post("/dongle/reset", status_code=202)
async def reset_dongle(
    req: ResetRequest,
    claims: SessionClaims = Depends(require_admin),
    audit: AuditLogWriter = Depends(get_audit_writer),
):
    """Start a reset and return at once; the outcome appears in ``last_reset`` of the status."""
    manager = _require_manager()
    with audit.timed_action(user=claims.subject, action="rtlsdr.dongle_reset", params={"dongle": req.dongle}):
        try:
            manager.begin_reset(req.dongle)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
    return await asyncio.to_thread(manager.status)
