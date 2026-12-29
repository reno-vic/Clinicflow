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
