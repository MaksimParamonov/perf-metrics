"""Application settings, read from environment variables (prefix PM_) or a .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PM_", env_file=".env", extra="ignore")

    data_dir: Path = Path("data")
    db_path: Path | None = None
    raw_retention_days: int = 14
    hourly_retention_days: int = 365
    # Hours between automatic cleanups (also run at startup); 0 = only on demand.
    cleanup_interval_hours: int = 24
    max_upload_mb: int = 2048
    # DuckDB memory limit (e.g. 8GB, 512MB); beyond it DuckDB spills to disk. Empty = DuckDB's
    # default (80% of RAM), which a large Export Tool 1 ingest can use up.
    duckdb_memory_limit: str = "8GB"
    max_extract_mb: int = 8192
    max_archive_entries: int = 20000
    # Comma-separated category folder names that ingest skips entirely (Export Tool 2).
    skip_categories: str = "LU"
    # Export Tool 1 categories not imported by default; an upload can
    # include some of them (upload form "Include LU", CLI --include LU).
    et1_skip_categories: str = "LU,PhyLDEV,PhyProcDetail,RCLU,URLU,RCLDEV,URLDEV"
    # Metrics with more objects than this get the object picker (paging, sorting, Select top N).
    topn_threshold: int = 10
    # Default visible metrics per category; e.g. a mounted ConfigMap in a cluster.
    metrics_config: Path = Path(__file__).resolve().parent.parent / "config" / "metrics.yaml"
    # Default warning/alert lines per metric.
    thresholds_config: Path = Path(__file__).resolve().parent.parent / "config" / "thresholds.yaml"
    host: str = "127.0.0.1"
    port: int = 8000

    @property
    def db_file(self) -> Path:
        return self.db_path or self.data_dir / "metrics.duckdb"

    @property
    def incoming_dir(self) -> Path:
        return self.data_dir / "incoming"

    @property
    def skipped_categories(self) -> frozenset[str]:
        return parse_categories(self.skip_categories)

    @property
    def et1_skipped_categories(self) -> frozenset[str]:
        return parse_categories(self.et1_skip_categories)


def parse_categories(value: str | None) -> frozenset[str]:
    """'LU, PG' → {'LU', 'PG'}; empty → no categories."""
    return frozenset(c.strip() for c in (value or "").split(",") if c.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
