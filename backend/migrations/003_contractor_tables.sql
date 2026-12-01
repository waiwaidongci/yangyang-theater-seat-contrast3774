-- Contractor table issuance (领表): numbered, idempotent, privacy-gated.
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE users
    ADD CONSTRAINT users_role_check
    CHECK (role IN ('analyst', 'reviewer', 'reader', 'contractor'));

CREATE TABLE seat_tables (
    table_no bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    table_code text GENERATED ALWAYS AS ('T-' || lpad(table_no::text, 6, '0')) STORED UNIQUE,
    run_id uuid NOT NULL REFERENCES runs(id),
    actor_id uuid NOT NULL REFERENCES users(id),
    request_key text,
    secrecy_min_zone_size integer NOT NULL CHECK (secrecy_min_zone_size BETWEEN 1 AND 10000),
    application jsonb NOT NULL CHECK (jsonb_typeof(application) = 'object'),
    snapshot jsonb NOT NULL CHECK (jsonb_typeof(snapshot) = 'object'),
    safety jsonb NOT NULL CHECK (jsonb_typeof(safety) = 'object'),
    table_sha256 char(64),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (actor_id, request_key)
);

CREATE INDEX seat_tables_run ON seat_tables (run_id, table_no);
CREATE INDEX seat_tables_actor ON seat_tables (actor_id, table_no DESC);
