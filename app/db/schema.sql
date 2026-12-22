-- Schema version 1. Applied by app/db/migrations.py.
-- No foreign keys: DuckDB restricts deletes on referenced rows; integrity is kept by the services.

CREATE SEQUENCE arrays_id_seq;
CREATE TABLE arrays (
    id           INTEGER PRIMARY KEY DEFAULT nextval('arrays_id_seq'),
    serial       VARCHAR NOT NULL UNIQUE,
    model        VARCHAR,
    name         VARCHAR,                       -- user-defined display name
    created_at   TIMESTAMP DEFAULT current_timestamp
);

CREATE SEQUENCE batches_id_seq;
CREATE TABLE batches (
    id           INTEGER PRIMARY KEY DEFAULT nextval('batches_id_seq'),
    created_at   TIMESTAMP DEFAULT current_timestamp,
    files_total  INTEGER NOT NULL
);

CREATE SEQUENCE uploads_id_seq;
CREATE TABLE uploads (
    id           INTEGER PRIMARY KEY DEFAULT nextval('uploads_id_seq'),
    batch_id     INTEGER,
    array_id     INTEGER,
    filename     VARCHAR NOT NULL,
    sha256       VARCHAR NOT NULL,
    size_bytes   BIGINT,
    period_from  TIMESTAMP,
    period_to    TIMESTAMP,
    interval_sec INTEGER,
    status       VARCHAR NOT NULL,              -- queued|processing|done|partial|failed|skipped|needs_array
    points       BIGINT DEFAULT 0,
    error        VARCHAR,
    created_at   TIMESTAMP DEFAULT current_timestamp,
    finished_at  TIMESTAMP
);

CREATE TABLE upload_warnings (
    upload_id    INTEGER NOT NULL,
    path         VARCHAR,
    message      VARCHAR NOT NULL
);

-- Metric catalog: one row per (category, metric), unit inferred from the name.
CREATE TABLE metric_catalog (
    category     VARCHAR NOT NULL,
    metric       VARCHAR NOT NULL,
    unit         VARCHAR,
    PRIMARY KEY (category, metric)
);

-- Series dictionary: one row per (array, category, subcategory, metric, object).
-- Small (tens of thousands of rows), so the unique index is cheap.
CREATE SEQUENCE series_id_seq;
CREATE TABLE series (
    id           INTEGER PRIMARY KEY DEFAULT nextval('series_id_seq'),
    array_id     INTEGER NOT NULL,
    category     VARCHAR NOT NULL,
    subcategory  VARCHAR NOT NULL DEFAULT '',
    metric       VARCHAR NOT NULL,
    object_id    VARCHAR NOT NULL,
    UNIQUE (array_id, category, subcategory, metric, object_id)
);

-- Raw samples. Hundreds of millions of rows: deliberately no index.
-- Dedup is done by replacing time ranges per series on ingest (app/ingest/loader.py).
CREATE TABLE metrics (
    series_id    INTEGER NOT NULL,
    ts           TIMESTAMP NOT NULL,            -- array local time, as in the source
    value        DOUBLE NOT NULL
);
