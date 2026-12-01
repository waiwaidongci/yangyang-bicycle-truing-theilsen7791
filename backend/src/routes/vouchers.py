"""HTTP routes for gauge calibration and make-up-time vouchers."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header

from src.enums import Role
from src.schemas.vouchers import (
    CalibrationBookInput,
    CalibrationCreate,
    CalibrationItem,
    ClaimOutput,
    CompletedTicketBatch,
    FleetVoucherStatus,
    PostRepairTicketBatch,
    RecomputeSummary,
)
from src.security import current_user, require
from src.services import vouchers


router = APIRouter(prefix="/gauge-vouchers", tags=["Gauge calibration vouchers"])

# Shared dependency callables so tests can override them by identity.
require_analyst = require(Role.ANALYST)


@router.post("/calibrations", response_model=CalibrationItem, status_code=201)
def create_calibration(data: CalibrationCreate, user=Depends(require_analyst)):
    return vouchers.create_calibration(data, user["id"])


@router.get("/calibrations/{calibration_id}", response_model=CalibrationItem)
def calibration_detail(calibration_id: UUID, _user=Depends(current_user)):
    detail = vouchers.calibration_detail(calibration_id)
    detail.pop("latest_cycle_id", None)
    return detail


@router.post("/calibrations/{calibration_id}/readings")
def book_readings(calibration_id: UUID, data: CalibrationBookInput, user=Depends(require_analyst)):
    return vouchers.book_readings(calibration_id, data, user["id"])


@router.post("/completed-tickets")
def load_completed(data: CompletedTicketBatch, user=Depends(require_analyst)):
    return vouchers.load_completed_tickets(data, user["id"])


@router.post("/calibrations/{calibration_id}/post-repair-tickets")
def load_post_repair(calibration_id: UUID, data: PostRepairTicketBatch, user=Depends(require_analyst)):
    return vouchers.load_post_repair_tickets(calibration_id, data, user["id"])


@router.post("/calibrations/{calibration_id}/recompute", response_model=RecomputeSummary, status_code=201)
def recompute(calibration_id: UUID, user=Depends(require_analyst)):
    return vouchers.run_recompute(calibration_id, user["id"])


@router.get("/fleets", response_model=list[FleetVoucherStatus])
def fleet_status(_user=Depends(current_user)):
    return vouchers.fleet_status()


@router.post("/fleets/{fleet_id}/claims", response_model=ClaimOutput, status_code=201)
def claim(
    fleet_id: str,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=96)],
    user=Depends(require_analyst),
):
    return vouchers.claim_voucher(fleet_id, key, user["id"])
