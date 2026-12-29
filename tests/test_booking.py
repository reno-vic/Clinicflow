from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from uuid import uuid4

import pytest

from clinicflow.api import utc_now

MONDAY = "2027-01-04"
TEN = f"{MONDAY}T10:00:00+03:00"
TEN_THIRTY = f"{MONDAY}T10:30:00+03:00"
ELEVEN = f"{MONDAY}T11:00:00+03:00"


def book(client, start_at=TEN, patient_id=1, doctor_id=1):
    return client.post(
        "/appointments",
        json={"doctor_id": doctor_id, "patient_id": patient_id, "start_at": start_at},
    )


def slots(client, day=MONDAY, doctor_id=1):
    response = client.get(f"/doctors/{doctor_id}/availability", params={"date": day})
    assert response.status_code == 200
    assert response.json()["timezone"] == "Africa/Nairobi"
    return [slot["start_at"] for slot in response.json()["slots"]]


def test_slots_reflect_schedule_bookings_and_cutoff(client):
    assert slots(client) == [TEN, TEN_THIRTY, ELEVEN, f"{MONDAY}T11:30:00+03:00"]
    assert slots(client, "2027-01-03") == []
    assert slots(client, "2027-01-10") == []
    assert slots(client, doctor_id=3)[0] == f"{MONDAY}T10:15:00+03:00"

    response = book(client)
    assert response.status_code == 201
    appointment = response.json()
    assert appointment["status"] == "booked"
    assert appointment["start_at"] == f"{MONDAY}T07:00:00Z"
    assert appointment["end_at"] == f"{MONDAY}T07:30:00Z"
    assert TEN not in slots(client)
    assert TEN in slots(client, doctor_id=2)


@pytest.mark.parametrize(
    ("start_at", "message"),
    [
        (f"{MONDAY}T08:30:00+03:00", "past"),
        (f"{MONDAY}T09:30:00+03:00", "at least one hour"),
        (f"{MONDAY}T10:15:00+03:00", "slot grid"),
        (f"{MONDAY}T12:00:00+03:00", "slot grid"),
        (f"{MONDAY}T10:00:00.001+03:00", "slot grid"),
        ("2027-01-10T10:00:00+03:00", "slot grid"),
        (f"{MONDAY}T10:00:00", "timezone"),
        (1_799_046_000, "ISO 8601"),
    ],
)
def test_rejects_invalid_starts(client, start_at, message):
    response = book(client, start_at)
    assert response.status_code == 422
    assert message in response.text


def test_exactly_one_hour_is_allowed(client):
    assert TEN in slots(client)
    assert book(client, TEN).status_code == 201


def test_same_slot_conflicts_across_offsets_but_different_doctors_can_book(client):
    assert book(client).status_code == 201
    response = book(client, f"{MONDAY}T07:00:00Z", patient_id=2)
    assert response.status_code == 409
    assert response.json() == {"detail": "This slot is already booked."}
    assert book(client, TEN, doctor_id=2).status_code == 201


def test_simultaneous_claims_have_one_winner(client):
    barrier = Barrier(3, timeout=5)

    def claim(patient_id):
        barrier.wait()
        return book(client, patient_id=patient_id)

    with ThreadPoolExecutor(max_workers=3) as executor:
        responses = list(executor.map(claim, (1, 2, 3)))

    assert sorted(response.status_code for response in responses) == [201, 409, 409]
    assert TEN not in slots(client)
    patient_lists = [
        client.get(f"/patients/{patient_id}/appointments").json()
        for patient_id in (1, 2, 3)
    ]
    assert sum(len(appointments) for appointments in patient_lists) == 1


def test_cancellation_frees_the_slot_and_persists_the_reason(client):
    original_id = book(client).json()["id"]
    path = f"/appointments/{original_id}/cancel"
    assert client.patch(path, json={"reason": "   "}).status_code == 422
    assert client.patch(path, json={"reason": "Null\x00character"}).status_code == 422
    result = client.patch(path, json={"reason": "  Schedule changed  "})
    assert result.status_code == 200
    assert result.json()["status"] == "cancelled"
    assert result.json()["cancellation_reason"] == "Schedule changed"
    assert result.json()["cancelled_at"] is not None
    assert client.patch(path, json={"reason": "Different reason"}).status_code == 409
    assert TEN in slots(client)
    replacement = book(client, patient_id=2)
    assert replacement.status_code == 201
    assert replacement.json()["id"] != original_id


def test_reschedule_is_atomic_and_keeps_doctor_and_patient(client):
    original = book(client).json()
    assert book(client, TEN_THIRTY, patient_id=2).status_code == 201
    path = f"/appointments/{original['id']}/reschedule"

    assert client.patch(path, json={"start_at": TEN}).status_code == 409
    assert client.patch(path, json={"start_at": TEN_THIRTY}).status_code == 409
    assert (
        client.patch(path, json={"start_at": f"{MONDAY}T09:30:00+03:00"}).status_code
        == 422
    )
    assert (
        client.patch(path, json={"start_at": ELEVEN, "doctor_id": 2}).status_code == 422
    )
    assert TEN not in slots(client)
    assert client.get("/patients/1/appointments").json() == [original]

    response = client.patch(path, json={"start_at": ELEVEN})
    assert response.status_code == 200
    moved = response.json()
    for field in ("id", "doctor_id", "patient_id", "created_at"):
        assert moved[field] == original[field]
    assert moved["start_at"] == f"{MONDAY}T08:00:00Z"
    assert TEN in slots(client)
    assert ELEVEN not in slots(client)


def test_cancelled_appointment_cannot_be_rescheduled(client):
    appointment_id = book(client).json()["id"]
    client.patch(
        f"/appointments/{appointment_id}/cancel", json={"reason": "Plans changed"}
    )
    response = client.patch(
        f"/appointments/{appointment_id}/reschedule", json={"start_at": ELEVEN}
    )
    assert response.status_code == 409
    assert ELEVEN in slots(client)


def test_upcoming_ignores_past_and_cancelled_and_sorts_by_start(client):
    latest = book(client, ELEVEN).json()["id"]
    book(client, TEN)
    sooner = book(client, TEN_THIRTY).json()["id"]
    book(client, TEN, patient_id=2, doctor_id=2)
    cancelled = book(client, f"{MONDAY}T11:30:00+03:00").json()["id"]
    client.patch(f"/appointments/{cancelled}/cancel", json={"reason": "Plans changed"})
    client.app.dependency_overrides[utc_now] = lambda: datetime(
        2027, 1, 4, 7, 5, tzinfo=UTC
    )

    response = client.get("/patients/1/appointments")
    assert response.status_code == 200
    assert [appointment["id"] for appointment in response.json()] == [sooner, latest]
    assert client.get("/patients/3/appointments").json() == []


def test_unknown_resources_and_health(client):
    unknown = uuid4()
    assert client.get("/health").json() == {"status": "ok"}
    assert book(client, doctor_id=99).status_code == 404
    assert book(client, patient_id=99).status_code == 404
    assert (
        client.get("/doctors/99/availability", params={"date": MONDAY}).status_code
        == 404
    )
    assert client.get("/patients/99/appointments").status_code == 404
    assert (
        client.patch(
            f"/appointments/{unknown}/cancel", json={"reason": "Changed"}
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/appointments/{unknown}/reschedule", json={"start_at": TEN}
        ).status_code
        == 404
    )
