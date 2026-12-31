CREATE TABLE backup_runs (
    backup_run_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    status        text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    file_name     text,
    file_bytes    bigint,
    plays         integer,
    error         text
);
