from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    computed_field,
    field_validator,
)

SLOT_DURATION = timedelta(minutes=30)
BOOKING_LEAD_TIME = timedelta(hours=1)
MAX_ID = 2_147_483_647


def require_iso_timestamp(value: object) -> object:
    if isinstance(value, str) and ("T" in value or "t" in value):
        return value
    raise ValueError("Use an ISO 8601 date and time with an explicit UTC offset.")


AppointmentTimestamp = Annotated[AwareDatetime, BeforeValidator(require_iso_timestamp)]
DemoId = Annotated[int, Field(strict=True, ge=1, le=MAX_ID)]


class AppointmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_at: AppointmentTimestamp


class BookingRequest(AppointmentRequest):
    doctor_id: DemoId
    patient_id: DemoId


class CancellationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]

    @field_validator("reason")
    @classmethod
    def reject_null_character(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("The reason must not contain a null character.")
        return value


class Slot(BaseModel):
    start_at: datetime
    end_at: datetime


class Availability(BaseModel):
    doctor_id: int
    date: date
    timezone: Literal["Africa/Nairobi"] = "Africa/Nairobi"
    slots: list[Slot]


class Appointment(BaseModel):
    id: UUID
    doctor_id: int
    patient_id: int
    start_at: datetime
    created_at: datetime
    cancelled_at: datetime | None
    cancellation_reason: str | None

    @computed_field
    @property
    def end_at(self) -> datetime:
        return self.start_at + SLOT_DURATION

    @computed_field
    @property
    def status(self) -> Literal["booked", "cancelled"]:
        return "booked" if self.cancelled_at is None else "cancelled"


def appointment_from_row(row: dict) -> Appointment:
    for field in ("start_at", "created_at", "cancelled_at"):
        value = row[field]
        if value is not None:
            row[field] = value.astimezone(UTC)
    return Appointment.model_validate(row)
