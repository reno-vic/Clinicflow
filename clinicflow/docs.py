"""OpenAPI examples for a single, synthetic appointment."""

from datetime import datetime, timedelta

from pydantic import BaseModel

from .booking import CLINIC_ZONE

INTRO = """
**Try a booking** with synthetic data only. This public demo is shared.

1. Open **Availability**, select **Try it out**, and check doctor `2` on a future weekday.
2. Copy an available `start_at` into **Book an appointment** with patient `1`.
3. Save the returned `id`. Use it to reschedule, then cancel the appointment you created.

Doctors **1–5** work Monday to Friday. Demo patients have IDs **1–3**.
Availability uses Nairobi time (`+03:00`). Appointments use UTC (`Z`), so
`09:00+03:00` and `06:00Z` refer to the same time.
"""

# Pick a weekday beyond the three-week demo lifetime. Examples never reserve a slot.
TODAY = datetime.now(CLINIC_ZONE).date()
DAY = TODAY + timedelta(weeks=4)
if DAY.weekday() >= 5:
    DAY += timedelta(days=7 - DAY.weekday())

BOOKING = {"doctor_id": 2, "patient_id": 1, "start_at": f"{DAY}T09:00:00+03:00"}
MOVE = {"start_at": f"{DAY}T09:30:00+03:00"}
CANCEL = {"reason": "My schedule changed."}
AVAILABILITY = {
    "doctor_id": 2,
    "date": DAY.isoformat(),
    "timezone": "Africa/Nairobi",
    "slots": [
        {"start_at": BOOKING["start_at"], "end_at": MOVE["start_at"]},
        {"start_at": MOVE["start_at"], "end_at": f"{DAY}T10:00:00+03:00"},
    ],
}
BOOKED = {
    "id": "44f8085b-045a-44ab-88a6-d7a1f750b86a",
    "doctor_id": 2,
    "patient_id": 1,
    "start_at": f"{DAY}T06:00:00Z",
    "end_at": f"{DAY}T06:30:00Z",
    "created_at": f"{TODAY}T12:00:00Z",
    "status": "booked",
    "cancelled_at": None,
    "cancellation_reason": None,
}
MOVED = {**BOOKED, "start_at": BOOKED["end_at"], "end_at": f"{DAY}T07:00:00Z"}
CANCELLED = {
    **MOVED,
    "status": "cancelled",
    "cancelled_at": f"{TODAY}T12:15:00Z",
    "cancellation_reason": CANCEL["reason"],
}


def add_appointment_examples(schema: dict) -> None:
    # FastAPI strips nulls during schema generation. Set the examples afterwards
    # to preserve cancelled_at and cancellation_reason on active appointments.
    for path, method, status, example in (
        ("/appointments", "post", "201", BOOKED),
        ("/appointments/{appointment_id}/reschedule", "patch", "200", MOVED),
        ("/appointments/{appointment_id}/cancel", "patch", "200", CANCELLED),
        ("/patients/{patient_id}/appointments", "get", "200", [BOOKED]),
    ):
        response = schema["paths"][path][method]["responses"][status]
        response["content"]["application/json"]["example"] = example


class ErrorMessage(BaseModel):
    detail: str


class ValidationIssue(BaseModel):
    loc: list[str | int]
    msg: str
    type: str
    input: object = None
    ctx: dict | None = None


class InvalidRequest(BaseModel):
    detail: list[ValidationIssue]


def response(description: str, example: object) -> dict:
    return {
        "description": description,
        "content": {"application/json": {"example": example}},
    }


def error(description: str, detail: str) -> dict:
    return {"model": ErrorMessage, **response(description, {"detail": detail})}


def invalid_id(field: str, description: str) -> dict:
    issue = {
        "type": "greater_than_equal",
        "loc": ["path", field],
        "msg": "Input should be greater than or equal to 1",
        "input": "0",
        "ctx": {"ge": 1},
    }
    return {"model": InvalidRequest, **response(description, {"detail": [issue]})}


INVALID_CANCELLATION = {
    "model": InvalidRequest,
    **response(
        "Invalid appointment UUID or request body. Use a nonblank reason of up to 500 characters.",
        {
            "detail": [
                {
                    "type": "string_too_short",
                    "loc": ["body", "reason"],
                    "msg": "String should have at least 1 character",
                    "input": " ",
                    "ctx": {"min_length": 1},
                }
            ]
        },
    ),
}


INVALID_SLOT = {
    "model": ErrorMessage | InvalidRequest,
    **response(
        "Invalid input, missing UTC offset, less than one hour's notice, "
        "or a start outside the doctor's scheduled slots.",
        {"detail": "Book at least one hour before the appointment start."},
    ),
}
