CREATE TABLE doctors (
    id integer PRIMARY KEY,
    name text NOT NULL,
    specialty text NOT NULL
);

CREATE TABLE patients (
    id integer PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE working_hours (
    doctor_id integer NOT NULL REFERENCES doctors (id),
    weekday integer NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    opens_minute integer NOT NULL CHECK (opens_minute >= 0),
    closes_minute integer NOT NULL CHECK (closes_minute <= 1440),
    CHECK (closes_minute - opens_minute >= 30),
    PRIMARY KEY (doctor_id, weekday)
);

CREATE TABLE appointments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    doctor_id integer NOT NULL REFERENCES doctors (id),
    patient_id integer NOT NULL REFERENCES patients (id),
    start_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    cancelled_at timestamptz,
    cancellation_reason text,
    CHECK ((cancelled_at IS NULL) = (cancellation_reason IS NULL)),
    CHECK (char_length(btrim(cancellation_reason)) BETWEEN 1 AND 500)
);

CREATE UNIQUE INDEX appointments_active_doctor_start
    ON appointments (doctor_id, start_at)
    WHERE cancelled_at IS NULL;

CREATE INDEX appointments_active_patient_start
    ON appointments (patient_id, start_at, id)
    WHERE cancelled_at IS NULL;

INSERT INTO doctors (id, name, specialty) VALUES
    (1, 'Dr. Amina Otieno', 'Family Medicine'),
    (2, 'Dr. Brian Kimani', 'General Practice'),
    (3, 'Dr. Celia Wanjiku', 'Paediatrics'),
    (4, 'Dr. David Mwangi', 'Internal Medicine'),
    (5, 'Dr. Esther Njeri', 'Family Medicine');

INSERT INTO patients (id, name) VALUES
    (1, 'Demo Patient One'),
    (2, 'Demo Patient Two'),
    (3, 'Demo Patient Three');

INSERT INTO working_hours (doctor_id, weekday, opens_minute, closes_minute)
SELECT doctor_id, weekday, opens_minute, closes_minute
FROM (VALUES
    (1, 540, 720),
    (2, 540, 1020),
    (3, 495, 735),
    (4, 780, 1020),
    (5, 480, 900)
) AS shifts (doctor_id, opens_minute, closes_minute)
CROSS JOIN generate_series(0, 4) AS weekdays (weekday);
