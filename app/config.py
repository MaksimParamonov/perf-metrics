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
    max_extract_mb: int = 8192
    max_archive_entries: int = 20000
    # Comma-separated category folder names that ingest skips entirely.
    skip_categories: str = "LU"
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
        return frozenset(c.strip() for c in self.skip_categories.split(",") if c.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
