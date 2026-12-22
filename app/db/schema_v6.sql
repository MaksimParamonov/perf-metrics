-- Schema version 6: two export formats.
-- `source` ('et2' = Export Tool 2, 'et1' = Export Tool 1) is part of the identity of a series, a
-- catalog entry and a visibility override; `metrics` and `metrics_hourly` inherit it via series_id.
-- Sampling is kept per series: ET1 files of one export have different intervals (1 and 15 min).
-- Everything that existed before this version came from ET2.

-- series: same ids (metrics and metrics_hourly reference them), new key.
CREATE TABLE series_v6 (
    id           INTEGER PRIMARY KEY DEFAULT nextval('series_id_seq'),
    array_id     INTEGER NOT NULL,
    source       VARCHAR NOT NULL DEFAULT 'et2',
    category     VARCHAR NOT NULL,
    subcategory  VARCHAR NOT NULL DEFAULT '',
    metric       VARCHAR NOT NULL,
    object_id    VARCHAR NOT NULL,
    interval_sec INTEGER,                       -- sampling of this series; smallest seen wins
    UNIQUE (array_id, source, category, subcategory, metric, object_id)
);
INSERT INTO series_v6 (id, array_id, source, category, subcategory, metric, object_id, interval_sec)
SELECT s.id, s.array_id, 'et2', s.category, s.subcategory, s.metric, s.object_id,
       (SELECT min(u.interval_sec) FROM uploads u WHERE u.array_id = s.array_id)
FROM series s;
DROP TABLE series;
ALTER TABLE series_v6 RENAME TO series;

-- uploads: format of the file (while queued: the requested one, NULL = auto) and the categories
-- this upload imports although the settings skip them (comma-separated, e.g. 'LU').
ALTER TABLE uploads ADD COLUMN source VARCHAR;
UPDATE uploads SET source = 'et2';
ALTER TABLE uploads ADD COLUMN include_categories VARCHAR;

-- metric_catalog: keyed by source (ET1 and ET2 have their own unit rules).
CREATE TABLE metric_catalog_v6 (
    source       VARCHAR NOT NULL DEFAULT 'et2',
    category     VARCHAR NOT NULL,
    metric       VARCHAR NOT NULL,
    unit         VARCHAR,                       -- display unit
    source_unit  VARCHAR,                       -- unit of the stored values
    factor       DOUBLE NOT NULL DEFAULT 1,
    PRIMARY KEY (source, category, metric)
);
INSERT INTO metric_catalog_v6 SELECT 'et2', category, metric, unit, source_unit, factor
FROM metric_catalog;
DROP TABLE metric_catalog;
ALTER TABLE metric_catalog_v6 RENAME TO metric_catalog;

-- metric_visibility: keyed by source.
CREATE TABLE metric_visibility_v6 (
    source       VARCHAR NOT NULL DEFAULT 'et2',
    category     VARCHAR NOT NULL,
    subcategory  VARCHAR NOT NULL DEFAULT '',
    metric       VARCHAR NOT NULL,
    visible      BOOLEAN NOT NULL,
    PRIMARY KEY (source, category, subcategory, metric)
);
INSERT INTO metric_visibility_v6 SELECT 'et2', category, subcategory, metric, visible
FROM metric_visibility;
DROP TABLE metric_visibility;
ALTER TABLE metric_visibility_v6 RENAME TO metric_visibility;
