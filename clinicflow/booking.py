from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.errors import DeadlockDetected, UniqueViolation
from psycopg.rows import DictRow
from psycopg_pool import ConnectionPool

from .models import (
    BOOKING_LEAD_TIME,
    SLOT_DURATION,
    Appointment,
    Availability,
    Slot,
    appointment_from_row,
)

CLINIC_ZONE = ZoneInfo("Africa/Nairobi")
SLOT_MINUTES = int(SLOT_DURATION / timedelta(minutes=1))
SLOT_INDEX = "appointments_active_doctor_start"


class BookingError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def scheduled_starts(
    connection: Connection[DictRow], doctor_id: int, day: date
) -> list[datetime]:
    hours = connection.execute(
        """
        SELECT opens_minute, closes_minute FROM working_hours
        WHERE doctor_id = %s AND weekday = %s
        """,
        (doctor_id, day.weekday()),
    ).fetchone()
    if hours is None:
        return []

    midnight = datetime.combine(day, time.min, tzinfo=CLINIC_ZONE)
    return [
        midnight + timedelta(minutes=minute)
        for minute in range(
            hours["opens_minute"],
            hours["closes_minute"] - SLOT_MINUTES + 1,
            SLOT_MINUTES,
        )
    ]


def validate_slot(
    connection: Connection[DictRow], doctor_id: int, start_at: datetime, now: datetime
) -> None:
    try:
        local_start = start_at.astimezone(CLINIC_ZONE)
    except OverflowError as error:
        raise BookingError(422, "The appointment start is out of range.") from error

    if local_start < now:
        raise BookingError(422, "The appointment start is in the past.")
    if local_start < now + BOOKING_LEAD_TIME:
        raise BookingError(422, "Book at least one hour before the appointment start.")
    if local_start not in scheduled_starts(connection, doctor_id, local_start.date()):
        raise BookingError(
            422, "The start must be on the doctor's working-hours slot grid."
        )


def require_doctor(connection: Connection[DictRow], doctor_id: int) -> None:
    if (
        connection.execute(
            "SELECT 1 FROM doctors WHERE id = %s", (doctor_id,)
        ).fetchone()
        is None
    ):
        raise BookingError(404, "Doctor not found.")


def require_patient(connection: Connection[DictRow], patient_id: int) -> None:
    if (
        connection.execute(
            "SELECT 1 FROM patients WHERE id = %s", (patient_id,)
        ).fetchone()
        is None
    ):
        raise BookingError(404, "Patient not found.")


class BookingService:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def availability(self, doctor_id: int, day: date, now: datetime) -> Availability:
        with self.pool.connection() as connection:
            require_doctor(connection, doctor_id)
            earliest = now + BOOKING_LEAD_TIME
            starts = [
                start
                for start in scheduled_starts(connection, doctor_id, day)
                if start >= earliest
            ]
            occupied = set()
            if starts:
                occupied = {
                    row["start_at"]
                    for row in connection.execute(
                        """
                        SELECT start_at FROM appointments
                        WHERE doctor_id = %s AND cancelled_at IS NULL
                          AND start_at BETWEEN %s AND %s
                        """,
                        (doctor_id, starts[0], starts[-1]),
                    )
                }
            return Availability(
                doctor_id=doctor_id,
                date=day,
                slots=[
                    Slot(start_at=start, end_at=start + SLOT_DURATION)
                    for start in starts
                    if start not in occupied
                ],
            )

    def book(
        self, doctor_id: int, patient_id: int, start_at: datetime, now: datetime
    ) -> Appointment:
        try:
            with self.pool.connection() as connection:
                require_doctor(connection, doctor_id)
                require_patient(connection, patient_id)
                validate_slot(connection, doctor_id, start_at, now)
                row = connection.execute(
                    """
                    INSERT INTO appointments (doctor_id, patient_id, start_at)
                    VALUES (%s, %s, %s)
                    RETURNING *
                    """,
                    (doctor_id, patient_id, start_at),
                ).fetchone()
                return appointment_from_row(row)
        except UniqueViolation as error:
            if error.diag.constraint_name == SLOT_INDEX:
                raise BookingError(409, "This slot is already booked.") from error
            raise

    def cancel(self, appointment_id: UUID, reason: str) -> Appointment:
        with self.pool.connection() as connection:
            row = connection.execute(
                """
                UPDATE appointments
                SET cancelled_at = statement_timestamp(), cancellation_reason = %s
                WHERE id = %s AND cancelled_at IS NULL
                RETURNING *
                """,
                (reason, appointment_id),
            ).fetchone()
            if row is not None:
                return appointment_from_row(row)
            if (
                connection.execute(
                    "SELECT 1 FROM appointments WHERE id = %s", (appointment_id,)
                ).fetchone()
                is None
            ):
                raise BookingError(404, "Appointment not found.")
            raise BookingError(409, "This appointment is already cancelled.")

    def reschedule(
        self, appointment_id: UUID, start_at: datetime, now: datetime
    ) -> Appointment:
        try:
            with self.pool.connection() as connection:
                row = connection.execute(
                    "SELECT * FROM appointments WHERE id = %s FOR UPDATE",
                    (appointment_id,),
                ).fetchone()
                if row is None:
                    raise BookingError(404, "Appointment not found.")
                if row["cancelled_at"] is not None:
                    raise BookingError(
                        409, "A cancelled appointment cannot be rescheduled."
                    )
                if row["start_at"] == start_at:
                    raise BookingError(
                        409, "The appointment already has this start time."
                    )

                validate_slot(connection, row["doctor_id"], start_at, now)
                updated = connection.execute(
                    "UPDATE appointments SET start_at = %s WHERE id = %s RETURNING *",
                    (start_at, appointment_id),
                ).fetchone()
                return appointment_from_row(updated)
        except DeadlockDetected as error:
            raise BookingError(
                409, "A concurrent change prevented the move. Try again."
            ) from error
        except UniqueViolation as error:
            if error.diag.constraint_name == SLOT_INDEX:
                raise BookingError(409, "This slot is already booked.") from error
            raise

    def upcoming(self, patient_id: int, now: datetime) -> list[Appointment]:
        with self.pool.connection() as connection:
            require_patient(connection, patient_id)
            rows = connection.execute(
                """
                SELECT * FROM appointments
                WHERE patient_id = %s AND cancelled_at IS NULL AND start_at > %s
                ORDER BY start_at, id
                """,
                (patient_id, now),
            )
            return [appointment_from_row(row) for row in rows]
