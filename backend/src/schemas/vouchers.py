"""Request and response contracts for gauge calibration vouchers."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CalibrationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    gauge_code: str = Field(min_length=2, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    installed_at: datetime


class CalibrationReadingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    record_key: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    shift_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    old_reading: float = Field(ge=0, le=12)
    new_reading: float = Field(ge=0, le=12)


class CalibrationBookInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    readings: list[CalibrationReadingInput] = Field(min_length=1, max_length=1000)


class CompletedTicketInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    ticket_key: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    fleet_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    shift_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    lateral_mm: float = Field(ge=0, le=12)
    radial_mm: float = Field(ge=0, le=12)
    tension_cv_pct: float = Field(ge=0, le=100)
    deep_rim: int = Field(ge=0, le=1)
    actual_minutes: float = Field(gt=0, le=180)


class PostRepairTicketInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    ticket_key: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    fleet_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    shift_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    lateral_mm_new: float = Field(ge=0, le=12)
    radial_mm: float = Field(ge=0, le=12)
    tension_cv_pct: float = Field(ge=0, le=100)
    deep_rim: int = Field(ge=0, le=1)
    actual_minutes: float = Field(gt=0, le=180)


class CompletedTicketBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tickets: list[CompletedTicketInput] = Field(min_length=1, max_length=5000)


class PostRepairTicketBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tickets: list[PostRepairTicketInput] = Field(min_length=1, max_length=5000)


class CalibrationItem(BaseModel):
    id: UUID
    gauge_code: str
    installed_at: datetime
    status: str
    reading_count: int
    shift_count: int
    created_at: datetime


class FleetVoucherStatus(BaseModel):
    fleet_id: str
    suspended: bool
    suspend_seq: int | None
    latest_cycle_id: UUID | None
    entitled_total: int
    issued_total: int
    claimed_total: int
    overissued_total: int
    claimable_total: int


class RecomputeSummary(BaseModel):
    cycle_id: UUID
    calibration_id: UUID
    cycle_no: int
    status: str
    fold_count: int
    entitlements_minutes: dict[str, int]
    created_at: datetime


class ClaimOutput(BaseModel):
    request_key: str
    fleet_id: str
    minutes: int
    cycle_id: UUID | None
    journal_seq: int
    retried: bool
    basis: dict[str, Any]
    created_at: datetime
