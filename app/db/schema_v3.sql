-- Schema version 3: user overrides of metric visibility, on top of config/metrics.yaml.
-- Global (not per array). subcategory = '' for categories without subcategories.
CREATE TABLE metric_visibility (
    category     VARCHAR NOT NULL,
    subcategory  VARCHAR NOT NULL DEFAULT '',
    metric       VARCHAR NOT NULL,
    visible      BOOLEAN NOT NULL,
    PRIMARY KEY (category, subcategory, metric)
);
