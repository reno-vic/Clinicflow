import os
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Body, Depends, FastAPI, Path, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from psycopg import OperationalError
from psycopg_pool import PoolTimeout

from . import docs
from .booking import BookingError, BookingService
from .db import database_pool, migrate
from .models import (
    MAX_ID,
    Appointment,
    AppointmentRequest,
    Availability,
    BookingRequest,
    CancellationRequest,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def booking_service(request: Request) -> BookingService:
    return request.app.state.booking


Service = Annotated[BookingService, Depends(booking_service)]
Now = Annotated[datetime, Depends(utc_now)]
DoctorId = Annotated[
    int, Path(ge=1, le=MAX_ID, description="Demo doctor ID (1–5).", examples=[2])
]
PatientId = Annotated[
    int, Path(ge=1, le=MAX_ID, description="Demo patient ID (1–3).", examples=[1])
]
AppointmentId = Annotated[
    UUID, Path(description="Paste the UUID returned when you booked the appointment.")
]


def create_app(database_url: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        url = database_url or os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError("Set DATABASE_URL to a PostgreSQL connection string.")
        with database_pool(url) as pool:
            pool.wait(timeout=15)
            migrate(pool)
            app.state.booking = BookingService(pool)
            yield

    app = FastAPI(
        title="Clinicflow",
        version="1.0.0",
        description=docs.INTRO,
        openapi_tags=[
            {"name": tag} for tag in ("Availability", "Appointments", "Operations")
        ],
        responses={
            503: docs.error("Database unavailable", "Database temporarily unavailable.")
        },
        lifespan=lifespan,
    )

    @app.exception_handler(BookingError)
    async def booking_error(_request: Request, error: BookingError) -> JSONResponse:
        return JSONResponse({"detail": error.detail}, status_code=error.status_code)

    @app.exception_handler(OperationalError)
    @app.exception_handler(PoolTimeout)
    async def database_error(_request: Request, _error: Exception) -> JSONResponse:
        return JSONResponse(
            {"detail": "Database temporarily unavailable."}, status_code=503
        )

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return RedirectResponse("/docs")

    @app.get(
        "/health",
        tags=["Operations"],
        summary="Check API and database connectivity",
        responses={200: docs.response("PostgreSQL responded", {"status": "ok"})},
    )
    def health(service: Service) -> dict[str, str]:
        """Run a read-only PostgreSQL query to verify the API can reach the database."""
        with service.pool.connection() as connection:
            connection.execute("SELECT 1")
        return {"status": "ok"}

    @app.get(
        "/doctors/{doctor_id}/availability",
        tags=["Availability"],
        summary="Find an available 30-minute slot",
        responses={
            200: docs.response("Available slots in Nairobi time", docs.AVAILABILITY),
            404: docs.error("Unknown doctor ID", "Doctor not found."),
            422: docs.invalid_id(
                "doctor_id", "Invalid doctor ID or date. Use YYYY-MM-DD."
            ),
        },
    )
    def availability(
        doctor_id: DoctorId,
        day: Annotated[
            date,
            Query(
                alias="date",
                description="Nairobi calendar date (YYYY-MM-DD). Choose a future weekday.",
                examples=[docs.DAY.isoformat()],
            ),
        ],
        service: Service,
        now: Now,
    ) -> Availability:
        """Each slot starts at least one hour from now. Exactly one hour is allowed.
        An empty `slots` list means the doctor is off or no eligible slots remain.

        Copy a `start_at` value, including `+03:00`, to book or reschedule.
        Checking availability does not reserve the slot.
        """
        return service.availability(doctor_id, day, now)

    @app.post(
        "/appointments",
        status_code=201,
        tags=["Appointments"],
        summary="Book an appointment",
        response_description="Appointment booked",
        responses={
            404: docs.error("Unknown doctor or patient ID", "Patient not found."),
            409: docs.error(
                "Slot taken. Check availability again.", "This slot is already booked."
            ),
            422: docs.INVALID_SLOT,
        },
    )
    def book(
        body: Annotated[BookingRequest, Body(examples=[docs.BOOKING])],
        service: Service,
        now: Now,
    ) -> Appointment:
        """Use a **doctor ID** (1–5), a **patient ID** (1–3), and an available
        `start_at` with a UTC offset. The start must match the doctor's schedule
        and be at least one hour away. The API calculates the end time.

        Save the returned `id` for changes. If two patients request the same slot,
        only one booking succeeds.
        """
        return service.book(body.doctor_id, body.patient_id, body.start_at, now)

    @app.patch(
        "/appointments/{appointment_id}/reschedule",
        tags=["Appointments"],
        summary="Move an appointment with the same doctor",
        response_description="Appointment moved",
        responses={
            404: docs.error("Unknown appointment ID", "Appointment not found."),
            409: docs.error(
                "Slot taken or unchanged, appointment cancelled, or concurrent change.",
                "This slot is already booked.",
            ),
            422: docs.INVALID_SLOT,
        },
    )
    def reschedule(
        appointment_id: AppointmentId,
        body: Annotated[AppointmentRequest, Body(examples=[docs.MOVE])],
        service: Service,
        now: Now,
    ) -> Appointment:
        """Send only a different `start_at` from the same doctor's availability.
        Include the UTC offset and allow at least one hour's notice.

        The appointment ID, doctor and patient stay the same. If the new slot
        is taken, the original booking stays in place.
        """
        return service.reschedule(appointment_id, body.start_at, now)

    @app.patch(
        "/appointments/{appointment_id}/cancel",
        tags=["Appointments"],
        summary="Cancel an appointment and release its slot",
        response_description="Cancellation recorded",
        responses={
            404: docs.error("Unknown appointment ID", "Appointment not found."),
            409: docs.error(
                "Already cancelled", "This appointment is already cancelled."
            ),
            422: docs.INVALID_CANCELLATION,
        },
    )
    def cancel(
        appointment_id: AppointmentId,
        body: Annotated[CancellationRequest, Body(examples=[docs.CANCEL])],
        service: Service,
    ) -> Appointment:
        """Give a reason of 1–500 characters after trimming whitespace.
        Avoid personal information. The API keeps the reason and cancellation time.

        The appointment disappears from the upcoming list. Its slot reappears
        in availability if it still starts at least one hour from now.
        """
        return service.cancel(appointment_id, body.reason)

    @app.get(
        "/patients/{patient_id}/appointments",
        tags=["Appointments"],
        summary="List a patient's upcoming appointments",
        response_description="Upcoming appointments, earliest first",
        responses={
            404: docs.error("Unknown patient ID", "Patient not found."),
            422: docs.invalid_id(
                "patient_id", "Use a positive integer for the patient ID."
            ),
        },
    )
    def upcoming(
        patient_id: PatientId, service: Service, now: Now
    ) -> list[Appointment]:
        """See active future appointments in UTC, including those starting in
        less than one hour. A patient with no upcoming bookings receives `[]`.
        """
        return service.upcoming(patient_id, now)

    docs.add_appointment_examples(app.openapi())
    return app


app = create_app()
