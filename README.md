# Clinicflow

Clinicflow is a REST API for a five-doctor clinic. It shows patients the available 30-minute slots for a doctor and lets them book, cancel, or reschedule an appointment.

## Section 1 · System design

### Models

| Model | What it stores |
| --- | --- |
| Doctor | An ID, display name, and specialty. |
| Working hours | One recurring interval per doctor and weekday. The interval is stored as local minutes from midnight and divided into 30-minute slots from its opening time. |
| Patient | An ID and display name. The demo seeds three synthetic patients. |
| Appointment | A UUID, doctor, patient, start time, creation time, and optional cancellation time and reason. An appointment is active while its cancellation time is empty. Its end time is derived from its 30-minute duration. |

### Components

- FastAPI exposes the REST API and interactive OpenAPI documentation. The HTTP layer validates request shape and maps booking errors to HTTP responses. The booking service applies the same slot rules to creation and rescheduling.
- PostgreSQL stores schedules and appointments. A partial unique index on doctor ID and scheduled appointment start applies only to active appointments. When two requests claim the same slot, PostgreSQL coordinates their writes. If one transaction commits, the other receives a conflict even if both requests arrived in the same millisecond or reached different API instances. If the first transaction rolls back, the other can claim the slot.
- Rescheduling locks the appointment row and updates its start time in a single transaction. If the new slot is taken, rolling back leaves the original booking intact. Cancelling records the reason and time in a single guarded update, which releases the slot while preserving history. An index supports upcoming appointments ordered by start time for a patient.
- Versioned SQL initializes the database on startup. An advisory lock serializes migration execution across instances. The deployment plan uses Render for the application and PostgreSQL and GitHub Actions for PR tests and deployments from merges into `main`.

### Decisions and trade-offs

- The clinic operates in `Africa/Nairobi`. An availability date is a Nairobi calendar date. Booking timestamps include an explicit UTC offset, and PostgreSQL stores the corresponding instant. A slot can be booked exactly one hour from the current time. Availability applies the same cutoff and reflects bookings at the time of the query. The booking response decides whether a slot was claimed.
- A reschedule moves the same appointment to another slot with the same doctor and patient. Requesting its existing slot returns a conflict. A cancellation can be recorded after the scheduled start. The upcoming list includes future active appointments, including those already within the one-hour booking window.
- The four required booking endpoints and the bonus patient list make up the business API. Reviewers can run the whole booking flow in Swagger UI. The seeded roster and working hours provide the inputs for availability.
- Weekly hours are seeded and read-only through the API. The demo models one continuous shift per doctor per day and has no schedule exceptions, holidays, or split shifts. Booking starts are aligned to the shift opening, and a full slot must fit before closing.
- This is a public assessment demo with synthetic records. The API assumes a trusted caller and accepts a patient ID. Production use requires patient authentication, resource-level authorization, and a policy for personal data in cancellation reasons.
- PostgreSQL adds a service to run locally, but gives us transactional updates and a single concurrency guarantee for all API replicas. Generating slots on request keeps recurring hours compact for five doctors. Connection pooling and indexes support more doctors and traffic without materializing future slots.

## Run locally

With Docker Compose, run `docker compose up --build`. Open Swagger UI at
[localhost:8000/docs](http://localhost:8000/docs). On first startup, the API applies
its SQL migration and seeds the demo records. The Compose database uses a named volume.

For a native Python setup, install Python 3.13, create a PostgreSQL 17 database,
and set `DATABASE_URL` to its connection string. The database role must be able to
create tables and indexes. Then run the following from the repository root.

```sh
python -m venv .venv
# Activate .venv for your shell before installing dependencies.
python -m pip install -r requirements.txt
python -m uvicorn clinicflow.api:app --reload
```

### Try the demo

All five doctors work Monday to Friday. Hours are in Nairobi time. Use patient
ID `1`, `2`, or `3`.

| Doctor ID | Doctor | Hours |
| --- | --- | --- |
| 1 | Dr. Amina Otieno | 09:00–12:00 |
| 2 | Dr. Brian Kimani | 09:00–17:00 |
| 3 | Dr. Celia Wanjiku | 08:15–12:15 |
| 4 | Dr. David Mwangi | 13:00–17:00 |
| 5 | Dr. Esther Njeri | 08:00–15:00 |

1. In Swagger, call `GET /doctors/{doctor_id}/availability` with doctor `1` and a future weekday in `YYYY-MM-DD` format. Pick a date with two slots comfortably more than one hour away so you have time to complete the walkthrough.
2. Copy a returned `start_at` into `POST /appointments` with `doctor_id: 1` and `patient_id: 1`. The API returns `201` and the appointment ID. Appointment timestamps are returned in UTC.
3. Call `GET /patients/1/appointments` to find the booking. Call availability again to see that its original slot is occupied.
4. Call `PATCH /appointments/{appointment_id}/reschedule` with a different available `start_at`. The original slot is released. The appointment keeps its ID, doctor, and patient.
5. Call `PATCH /appointments/{appointment_id}/cancel` with `{"reason":"Demo cancellation"}`. Verify that the new slot was released and that the patient list no longer includes the appointment.

Released slots appear in availability while their start is at least one hour away.

The API returns `404` for missing records, `422` for invalid inputs or slot times, and
`409` when the requested change conflicts with a booking or appointment state.

### Run the tests

Install the development dependencies, set `TEST_DATABASE_URL` to a reachable
PostgreSQL 17 database, and run the suite. The test role needs permission to create
and drop schemas. The suite creates its own temporary schema. If the Compose database
is running, the local test connection string is
`postgresql://clinicflow:clinicflow@localhost:55432/clinicflow`.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q -W error
```

## Deployment and CI/CD

**Public application URL** — pending the first Render deployment.

GitHub Actions runs lint, formatting, PostgreSQL integration tests, and a Docker
build for every PR and for commits that land on `main`. Render's Blueprint
configures a Docker web service, a managed PostgreSQL database reachable on
Render's private network, and a readiness check at `/health`.

Connect the GitHub repository to a Render Blueprint on `main`. Enable branch
protection on `main` with pull requests required and the **PostgreSQL integration
tests** check required. Render's **After CI Checks Pass** setting deploys the
merged commit after the `main` checks pass. After provisioning, open the
assigned public URL, verify `/health` and the Swagger demo, and record the URL here.
The Blueprint uses a free PostgreSQL instance for the assessment. Check the
instance's expiry date in Render before submitting. [Render deployment settings](https://render.com/docs/deploys) · [Render free-instance limits](https://render.com/docs/free)

## AI reflection

The first three answers below are a draft based on this project's work. The final
answer needs the submitter's own examples.

1. **Where AI was used.** AI helped interpret the brief, compare ways of modeling availability, draft the design, implement and test the API, and prepare the deployment configuration and documentation.
2. **Where a suggestion helped.** When I asked what would happen if people requested “an unoccupied slot at the exact same time, and exact millisecond,” AI clarified that the database arbitrates the doctor and scheduled start regardless of request arrival time. The concurrent test checks that one of three requests gets `201` and the other two get `409`.
3. **Where the output was incomplete.** The first AI-generated test dependency list used `httpx`. The first test run surfaced a deprecation warning from Starlette's test client. We changed the test dependency to `httpx2` and reran the suite with warnings treated as errors.
4. **Decisions I made independently.** Submitter to supply two real decisions and why they trusted their own judgment.
