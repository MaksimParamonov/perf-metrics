-- Schema version 4: threshold lines and port link speeds.

-- UI changes on top of config/thresholds.yaml, global for all arrays. removed = a file rule
-- switched off in the UI. category may be '*', metric may be a glob ('*Response_Time').
CREATE TABLE threshold_overrides (
    category     VARCHAR NOT NULL,
    metric       VARCHAR NOT NULL,
    warning      DOUBLE,
    alert        DOUBLE,
    direction    VARCHAR NOT NULL DEFAULT 'above',  -- above | below
    removed      BOOLEAN NOT NULL DEFAULT false,
    PRIMARY KEY (category, metric)
);

-- Per-array defaults for the Port bandwidth line. Speeds in Gb/s; NULL = no line.
CREATE TABLE array_port_settings (
    array_id             INTEGER PRIMARY KEY,
    default_type         VARCHAR NOT NULL DEFAULT 'FC',  -- FC | iSCSI
    fc_gbps              DOUBLE,
    iscsi_gbps           DOUBLE,
    iscsi_mbps_per_gbps  DOUBLE NOT NULL DEFAULT 100,
    warn_pct             DOUBLE NOT NULL DEFAULT 80      -- 0 = no warning line
);

-- Exceptions per port: speed and/or type; NULL falls back to the array default.
CREATE TABLE port_speed_overrides (
    array_id     INTEGER NOT NULL,
    port_id      VARCHAR NOT NULL,
    speed_gbps   DOUBLE,
    port_type    VARCHAR,
    PRIMARY KEY (array_id, port_id)
);
