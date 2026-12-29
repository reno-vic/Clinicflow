from datetime import datetime, timedelta

from clinicflow.api import utc_now


def request_example(operation):
    return operation["requestBody"]["content"]["application/json"]["schema"][
        "examples"
    ][0]


def response_example(operation, status="200"):
    return operation["responses"][status]["content"]["application/json"]["example"]


def test_swagger_walkthrough(client):
    paths = client.get("/openapi.json").json()["paths"]
    availability = paths["/doctors/{doctor_id}/availability"]["get"]
    book = paths["/appointments"]["post"]
    move = paths["/appointments/{appointment_id}/reschedule"]["patch"]
    cancel = paths["/appointments/{appointment_id}/cancel"]["patch"]
    upcoming = paths["/patients/{patient_id}/appointments"]["get"]

    params = {p["name"]: p["schema"]["examples"][0] for p in availability["parameters"]}
    booking = request_example(book)
    start = datetime.fromisoformat(booking["start_at"])
    client.app.dependency_overrides[utc_now] = lambda: start - timedelta(days=1)
    assert params["doctor_id"] == booking["doctor_id"]
    result = client.get(
        f"/doctors/{params['doctor_id']}/availability", params={"date": params["date"]}
    ).json()
    sample = response_example(availability)
    assert sample["slots"] == result["slots"][:2]
    assert sample["date"] == params["date"]
    assert sample["doctor_id"] == params["doctor_id"]

    created = client.post("/appointments", json=booking)
    assert created.status_code == 201
    booked = created.json()
    expected = response_example(book, "201")
    assert booked == {
        **expected,
        "id": booked["id"],
        "created_at": booked["created_at"],
    }
    assert response_example(upcoming) == [expected]
    assert client.get(f"/patients/{booking['patient_id']}/appointments").json() == [
        booked
    ]
    conflict = client.post("/appointments", json=booking)
    assert conflict.status_code == 409
    assert conflict.json() == response_example(book, "409")

    path = f"/appointments/{booked['id']}"
    moved = client.patch(f"{path}/reschedule", json=request_example(move)).json()
    assert moved == {
        **response_example(move),
        "id": booked["id"],
        "created_at": booked["created_at"],
    }
    cancelled = client.patch(f"{path}/cancel", json=request_example(cancel)).json()
    assert cancelled["cancelled_at"]
    assert cancelled == {
        **response_example(cancel),
        "id": booked["id"],
        "created_at": booked["created_at"],
        "cancelled_at": cancelled["cancelled_at"],
    }
