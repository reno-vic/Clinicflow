import os
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Path, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from psycopg import OperationalError
from psycopg_pool import PoolTimeout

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
PositiveId = Annotated[int, Path(ge=1, le=MAX_ID)]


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
        description="Booking API for a five-doctor clinic. Use synthetic demo data.",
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

    @app.get("/health", tags=["Operations"])
    def health(service: Service) -> dict[str, str]:
        with service.pool.connection() as connection:
            connection.execute("SELECT 1")
        return {"status": "ok"}

    @app.get(
        "/doctors/{doctor_id}/availability",
        tags=["Availability"],
        responses={404: {"description": "Doctor not found"}},
    )
    def availability(
        doctor_id: PositiveId,
        day: Annotated[date, Query(alias="date", description="Date in Africa/Nairobi")],
        service: Service,
        now: Now,
    ) -> Availability:
        return service.availability(doctor_id, day, now)

    @app.post(
        "/appointments",
        status_code=201,
        tags=["Appointments"],
        responses={
            404: {"description": "Doctor or patient not found"},
            409: {"description": "Slot taken"},
        },
    )
    def book(body: BookingRequest, service: Service, now: Now) -> Appointment:
        return service.book(body.doctor_id, body.patient_id, body.start_at, now)

    @app.patch(
        "/appointments/{appointment_id}/cancel",
        tags=["Appointments"],
        responses={
            404: {"description": "Appointment not found"},
            409: {"description": "Already cancelled"},
        },
    )
    def cancel(
        appointment_id: UUID, body: CancellationRequest, service: Service
    ) -> Appointment:
        return service.cancel(appointment_id, body.reason)

    @app.patch(
        "/appointments/{appointment_id}/reschedule",
        tags=["Appointments"],
        responses={
            404: {"description": "Appointment not found"},
            409: {"description": "Slot taken, unchanged or appointment cancelled"},
        },
    )
    def reschedule(
        appointment_id: UUID, body: AppointmentRequest, service: Service, now: Now
    ) -> Appointment:
        return service.reschedule(appointment_id, body.start_at, now)

    @app.get(
        "/patients/{patient_id}/appointments",
        tags=["Appointments"],
        responses={404: {"description": "Patient not found"}},
    )
    def upcoming(
        patient_id: PositiveId, service: Service, now: Now
    ) -> list[Appointment]:
        return service.upcoming(patient_id, now)

    return app


app = create_app()
