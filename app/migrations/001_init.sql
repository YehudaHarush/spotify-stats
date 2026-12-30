-- All timestamps are timestamptz (stored as UTC). Local time is computed only when displaying.

CREATE TABLE artists (
    artist_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    name_key    text NOT NULL UNIQUE,          -- normalised name, used for matching and search
    spotify_id  text,
    image_url   text,
    image_large_url text,
    enriched_at timestamptz                    -- last time a picture was requested
);

CREATE TABLE albums (
    album_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    artist_id   bigint NOT NULL REFERENCES artists,
    name        text NOT NULL,
    name_key    text NOT NULL,
    spotify_id  text,
    cover_url   text,
    cover_large_url text,
    UNIQUE (artist_id, name_key)
);

-- One row per song. The same song released as a single and on an album is one track
-- with several Spotify URIs.
CREATE TABLE tracks (
    track_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    artist_id   bigint NOT NULL REFERENCES artists,
    title       text NOT NULL,
    title_key   text NOT NULL,
    UNIQUE (artist_id, title_key)
);

CREATE TABLE track_uris (
    track_uri   text PRIMARY KEY CHECK (track_uri LIKE 'spotify:track:%'),
    track_id    bigint NOT NULL REFERENCES tracks,
    album_id    bigint NOT NULL REFERENCES albums,
    duration_ms integer,                       -- known only for tracks seen through the API
    enriched_at timestamptz                    -- last time artwork was requested for this URI
);
CREATE INDEX ON track_uris (track_id);
CREATE INDEX ON track_uris (album_id);

CREATE TABLE imports (
    import_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    imported_at   timestamptz NOT NULL DEFAULT now(),
    file_names    text[] NOT NULL,
    rows_read     integer NOT NULL,
    rows_inserted integer NOT NULL,
    rows_duplicate integer NOT NULL,
    rows_skipped  jsonb NOT NULL,              -- reason -> count
    api_rows_replaced integer NOT NULL
);

-- Periods for which an export is authoritative. API rows are not kept inside them.
CREATE TABLE import_ranges (
    import_id    bigint NOT NULL REFERENCES imports ON DELETE CASCADE,
    covered_from timestamptz NOT NULL,
    covered_to   timestamptz NOT NULL,
    CHECK (covered_from <= covered_to)
);
CREATE INDEX ON import_ranges (covered_from, covered_to);

CREATE TABLE sync_runs (
    sync_run_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trigger      text NOT NULL CHECK (trigger IN ('schedule', 'manual', 'cli')),
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    rows_fetched integer,
    rows_new     integer,
    gap_from     timestamptz,                  -- set when plays may be missing in (gap_from, gap_to)
    gap_to       timestamptz,
    error        text
);
CREATE INDEX ON sync_runs (started_at DESC);

CREATE TABLE plays (
    play_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    played_at    timestamptz NOT NULL,
    track_uri    text NOT NULL REFERENCES track_uris,
    ms_played    integer NOT NULL CHECK (ms_played >= 0),
    source       text NOT NULL CHECK (source IN ('export', 'api')),
    is_estimated boolean NOT NULL,             -- true when ms_played is just the track duration
    is_stream    boolean GENERATED ALWAYS AS (ms_played >= 30000) STORED,
    import_id    bigint REFERENCES imports,
    sync_run_id  bigint REFERENCES sync_runs,
    CHECK (is_estimated = (source = 'api'))
);
CREATE UNIQUE INDEX plays_export_uq ON plays (played_at, track_uri, ms_played) WHERE source = 'export';
CREATE UNIQUE INDEX plays_api_uq    ON plays (played_at, track_uri)            WHERE source = 'api';
CREATE INDEX plays_track_idx ON plays (track_uri, played_at);
CREATE INDEX plays_time_idx  ON plays (played_at);

-- A single row: this is a one-person app.
CREATE TABLE spotify_auth (
    only_row          boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    spotify_user_id   text NOT NULL,
    refresh_token_enc bytea,                   -- Fernet ciphertext, never the plain token
    authorized_at     timestamptz NOT NULL,
    expires_at        timestamptz NOT NULL,
    status            text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'expired', 'disconnected')),
    last_notice_days  integer                  -- expiry reminder already sent at this threshold
);

CREATE VIEW v_plays AS
SELECT p.play_id, p.played_at, p.ms_played, p.is_stream, p.is_estimated, p.source,
       u.track_uri, u.track_id, u.album_id, t.artist_id
FROM plays p
JOIN track_uris u USING (track_uri)
JOIN tracks t USING (track_id);
