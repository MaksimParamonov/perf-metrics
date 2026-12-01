-- Schema version 5: hourly rollups, the long-term tier.
-- One row per (series, hour); kept PM_HOURLY_RETENTION_DAYS, raw rows only PM_RAW_RETENTION_DAYS.
-- No key, like `metrics`: rebuilt per touched hours on ingest (app/ingest/rollup.py).
CREATE TABLE metrics_hourly (
    series_id    INTEGER NOT NULL,
    hour         TIMESTAMP NOT NULL,            -- start of the hour, array local time
    v_avg        DOUBLE NOT NULL,
    v_min        DOUBLE NOT NULL,
    v_max        DOUBLE NOT NULL,
    n            INTEGER NOT NULL               -- raw samples in the hour
);

-- Backfill from the raw data already loaded.
INSERT INTO metrics_hourly
SELECT series_id, date_trunc('hour', ts), avg(value), min(value), max(value), count(*)
FROM metrics GROUP BY ALL;
