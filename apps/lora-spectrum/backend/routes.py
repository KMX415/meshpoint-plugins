"""LoRa spectrum endpoints.

Reads (status, waterfall, events, history, bands) use the dashboard's normal
authentication; start / stop / clear need an administrator. Starting can fail with a
503 while another RTL-SDR plugin holds the dongle (one process at a time, by design).
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from src.api.auth.dependencies import require_admin
from src.api.auth.jwt_session import SessionClaims

from .service import SpectrumService
from .survey import is_valid_id


class StartRequest(BaseModel):
    mode: Optional[str] = Field(default=None, pattern="^(sweep|calibrate|survey)$")
    region: Optional[str] = None
    interval_s: Optional[float] = Field(default=None, ge=0.5, le=60)
    gain_db: Optional[float] = Field(default=None, ge=0, le=50)
    bin_khz: Optional[float] = Field(default=None, ge=10, le=100)
    threshold_db: Optional[float] = Field(default=None, ge=3, le=30)
    ppm: Optional[int] = Field(default=None, ge=-100, le=100)
    duration_min: Optional[float] = Field(default=None, ge=1, le=10080)
    label: Optional[str] = Field(default=None, max_length=80)
    location: Optional[str] = Field(default=None, max_length=120)
    antenna: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=1000)


router = APIRouter(prefix="/api/lora-spectrum", tags=["lora-spectrum"])

_service: Optional[SpectrumService] = None


def init_routes(service: SpectrumService) -> None:
    global _service
    _service = service


def reset_routes() -> None:
    global _service
    _service = None


def _svc() -> SpectrumService:
    if _service is None:
        raise HTTPException(503, "Service not initialised")
    return _service


@router.get("/status")
async def status():
    return _svc().status()


@router.get("/bands")
async def bands():
    return {"bands": _svc().bands()}


@router.get("/waterfall")
async def waterfall(since: int = Query(default=0, ge=0)):
    return _svc().waterfall(since)


@router.get("/events")
async def events(limit: int = Query(default=100, ge=1, le=200)):
    return {"events": _svc().recent_events(limit)}


@router.get("/history")
async def history():
    return {"channels": _svc().history_list()}


@router.get("/calibration")
async def calibration():
    return _svc().calibration()


@router.post("/start")
async def start(req: StartRequest = StartRequest(), _claims: SessionClaims = Depends(require_admin)):
    service = _svc()
    try:
        await service.begin_capture(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))
    return service.status()


@router.post("/stop")
async def stop(_claims: SessionClaims = Depends(require_admin)):
    service = _svc()
    await service.end_capture()
    return service.status()


@router.post("/clear")
async def clear(_claims: SessionClaims = Depends(require_admin)):
    service = _svc()
    service.clear()
    return service.status()


@router.post("/calibration/reset")
async def calibration_reset(_claims: SessionClaims = Depends(require_admin)):
    service = _svc()
    service.reset_calibration()
    return service.calibration()


@router.get("/survey/current")
async def survey_current():
    return _svc().survey_status()


@router.get("/surveys")
async def surveys():
    return {"surveys": _svc().surveys()}


@router.get("/surveys/{survey_id}")
async def survey_report(survey_id: str):
    report = _svc().get_survey(survey_id) if is_valid_id(survey_id) else None
    if report is None:
        raise HTTPException(404, "Survey not found")
    return report


@router.get("/surveys/{survey_id}/csv")
async def survey_report_csv(survey_id: str):
    text = _svc().survey_csv(survey_id) if is_valid_id(survey_id) else None
    if text is None:
        raise HTTPException(404, "Survey not found")
    return PlainTextResponse(text, media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="%s.csv"' % survey_id})


@router.delete("/surveys/{survey_id}")
async def survey_delete(survey_id: str, _claims: SessionClaims = Depends(require_admin)):
    if not _svc().delete_survey(survey_id):
        raise HTTPException(404, "Survey not found")
    return {"deleted": survey_id}
