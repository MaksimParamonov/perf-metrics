-- Schema version 2: metric_catalog keeps the source unit and a display factor.
-- display value = stored value × factor; `unit` is the display unit.
-- Rows are re-synced from app/ingest/units.py at startup, so the copy below only needs the keys.
CREATE TABLE metric_catalog_v2 (
    category     VARCHAR NOT NULL,
    metric       VARCHAR NOT NULL,
    unit         VARCHAR,                       -- display unit
    source_unit  VARCHAR,                       -- unit of the stored values
    factor       DOUBLE NOT NULL DEFAULT 1,
    PRIMARY KEY (category, metric)
);
INSERT INTO metric_catalog_v2 (category, metric, unit, source_unit)
    SELECT category, metric, unit, unit FROM metric_catalog;
DROP TABLE metric_catalog;
ALTER TABLE metric_catalog_v2 RENAME TO metric_catalog;
