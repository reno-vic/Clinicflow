# Clinicflow

Clinicflow is a REST API for a five-doctor clinic. It shows patients the available 30-minute slots for a doctor and lets them book, cancel, or reschedule an appointment.

**[Try the live API in Swagger UI](https://44.196.65.89/docs)** · [GitHub Actions](https://github.com/reno-vic/Clinicflow/actions/workflows/ci.yml)

Use synthetic data only. The AWS demo is scheduled for deletion on **19 January 2027 at 19:56 Nairobi time**.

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
- Versioned SQL initializes the database on startup. An advisory lock serializes migration execution across instances. The deployment uses EC2 for the API, private RDS for PostgreSQL, and GitHub Actions for PR tests and deployment from `main`.

### Decisions and trade-offs

- The clinic operates in `Africa/Nairobi`. An availability date is a Nairobi calendar date. Booking timestamps include an explicit UTC offset, and PostgreSQL stores the corresponding instant. A slot can be booked exactly one hour from the current time. Availability applies the same cutoff and reflects bookings at the time of the query. The booking response decides whether a slot was claimed.
- A reschedule moves the same appointment to another slot with the same doctor and patient. Requesting its existing slot returns a conflict. A cancellation can be recorded after the scheduled start. The upcoming list includes future active appointments, including those already within the one-hour booking window.
- The four required booking endpoints and the bonus patient list make up the business API. Reviewers can run the whole booking flow in Swagger UI. The seeded roster and working hours provide the inputs for availability.
- Weekly hours are seeded and read-only through the API. The demo models one continuous shift per doctor per day and has no schedule exceptions, holidays, or split shifts. Booking starts are aligned to the shift opening, and a full slot must fit before closing.
- This is a public assessment demo with synthetic records. The API assumes a trusted caller and accepts a patient ID. Production use requires patient authentication, resource-level authorization, and a policy for personal data in cancellation reasons.
- PostgreSQL adds a service to run locally, but gives us transactional updates and a single concurrency guarantee for all API replicas. Generating slots on request keeps recurring hours compact for five doctors. Connection pooling and indexes support more doctors and traffic without materializing future slots.

## Section 2 · Running and testing the API

### Run locally

Run `docker compose up --build` from the repository root. Docker Compose starts the API and PostgreSQL with local credentials. No AWS account or `.env` file is needed. Open Swagger UI at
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

1. In Swagger, call `GET /doctors/{doctor_id}/availability` with doctor `2` and a future weekday in `YYYY-MM-DD` format. Pick a date with two slots comfortably more than one hour away so you have time to complete the walkthrough.
2. Copy a returned `start_at` into `POST /appointments` with `doctor_id: 2` and `patient_id: 1`. The API returns `201` and the appointment ID. Appointment timestamps are returned in UTC.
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

## Section 3 · Deployment and CI/CD

[GitHub Actions](.github/workflows/ci.yml) runs Ruff, the PostgreSQL integration tests, a Docker build and infrastructure checks on every pull request. The test job must pass before merging into `main`.

A merge into `main` runs the checks again. On success, GitHub Actions uses temporary AWS credentials through OIDC, pushes the image to Amazon ECR and deploys it to EC2 through Systems Manager. The deployment verifies [the public health endpoint](https://44.196.65.89/health), which queries PostgreSQL on private Amazon RDS.

The [AWS setup guide](infra/aws/README.md) covers provisioning and automatic deletion. Running the demo locally does not require provisioning any cloud resources.

## Section 4 · AI reflection

1. **How I used AI.** I used AI to compare ways of modelling doctor availability, document the design, implement the API and tests, and set up AWS and GitHub Actions. I also used it to review the assessment requirements and help draft this reflection.
2. **A suggestion that improved the design.** I asked what would happen if several people requested “an unoccupied slot at the exact same time, and exact millisecond”. The explanation helped me distinguish the time a request arrives from the appointment start. A partial unique index on the doctor and scheduled start lets PostgreSQL enforce one active booking per slot. The [concurrency test](tests/test_booking.py) sends three simultaneous requests and checks for one `201` and two `409` responses.
3. **An error I caught.** I saw `AssumeRoleWithWebIdentity` fail in the deployment logs even though the tests had passed. The AI-generated AWS trust policy assumed GitHub identified the repository by name alone. With AI assistance, I checked the repository’s OIDC settings and found that GitHub included numeric owner and repository IDs too. We corrected the policy to match the exact identity for `main` and verified the [successful deployment](https://github.com/reno-vic/Clinicflow/actions/runs/52573292615).
4. **Decisions I made independently.** Submitter to supply two real decisions and why they trusted their own judgment.
