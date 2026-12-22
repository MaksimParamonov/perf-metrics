import json
import re
from pathlib import Path

import pytest

from app import cli
from app.config import get_settings


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PM_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_import_folder_and_stats(tmp_path, day1_archive, day2_archive, capsys) -> None:
    folder = day1_archive.parent  # both fixture archives live here
    assert cli.main(["import", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "done" in out and "Counts: done 2" in out
    assert re.search(r"done\s+\S+\.zip  \d+ s  ", out)  # processing time per archive

    assert cli.main(["import", str(day1_archive)]) == 0
    assert "skipped" in capsys.readouterr().out

    assert cli.main(["stats"]) == 0
    out = capsys.readouterr().out
    assert "VSP One B85 123456" in out
    assert "Raw rows: 144" in out


def test_import_failure_exit_code(tmp_path, capsys) -> None:
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"nope")
    assert cli.main(["import", str(bad)]) == 1
    assert "failed" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("sec", "text"), [(0.4, "0 s"), (45, "45 s"), (125, "2 min 05 s"), (3780, "1 h 03 min")]
)
def test_duration_format(sec: float, text: str) -> None:
    assert cli._duration(sec) == text


def test_import_nothing(tmp_path) -> None:
    assert cli.main(["import", str(tmp_path / "missing")]) == 1


def test_profile_fixture(day1_archive, capsys) -> None:
    assert cli.main(["profile", str(day1_archive)]) == 0
    out = capsys.readouterr().out
    assert "Cache/StorageSystem/Write_Pending_Rate" in out
    assert "LDEV/Basic/Read_IOPS" in out and "header only" in out
    assert "LU/" not in out  # skipped by default ...
    assert cli.main(["profile", str(day1_archive), "--category", "LU", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)  # ... unless asked for
    assert [r["metric"] for r in rows] == ["Read_IOPS"]


def test_profile_stats(day1_archive) -> None:
    from app.ingest.archive import Limits
    from app.ingest.profile import profile_archive

    profiles = profile_archive(day1_archive, Limits(10**8, 1000), "LDEV", "DP")
    rt = next(p for p in profiles if p.metric == "Read_Response_Time")
    assert rt.objects == 3 and rt.no_data_3 > 0
    assert (rt.source_unit, rt.display_unit) == ("µs", "ms")
    assert rt.ts_from == "2026-11-10 23:57"
    assert rt.steps > 0


def test_profile_missing_file(tmp_path) -> None:
    assert cli.main(["profile", str(tmp_path / "nope.zip")]) == 1


def test_compact_shrinks_and_keeps_data(tmp_path, day1_archive, day2_archive, capsys) -> None:
    from app.db.compact import compact
    from app.db.connection import Database

    assert cli.main(["import", str(day1_archive), str(day2_archive)]) == 0
    path = get_settings().db_file
    db = Database(path)
    with db.transaction() as cur:  # a big table filled and emptied, like a large cleanup
        cur.execute("CREATE TABLE filler AS SELECT range AS i, random() AS v FROM range(3000000)")
        cur.execute("DROP TABLE filler")
    with db.read() as cur:
        before = cur.execute("SELECT count(*) FROM metrics_hourly").fetchone()[0]
    db.close()
    capsys.readouterr()

    assert cli.main(["compact", "--keep-backup"]) == 0
    assert "MB ->" in capsys.readouterr().out
    assert path.with_name(path.name + ".bak").exists()
    old, new = compact(path)  # again, without a backup
    assert new <= old
    assert not path.with_name(path.name + ".bak").exists()

    db = Database(path)
    with db.read() as cur:
        assert cur.execute("SELECT count(*) FROM metrics_hourly").fetchone()[0] == before
    with db.transaction() as cur:  # sequences survive: new IDs do not collide
        cur.execute("INSERT INTO arrays (serial) VALUES ('new') RETURNING id")
    db.close()


def test_compact_refuses_db_held_by_another_process(capsys) -> None:
    """The server is another process holding the file lock; compact must not touch the file."""
    import subprocess
    import sys

    path = get_settings().db_file
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import duckdb, sys, time; c = duckdb.connect(sys.argv[1]); print('ready', flush=True); "
         "time.sleep(60)", str(path)],
        stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert holder.stdout.readline().strip() == "ready"
        with pytest.raises(SystemExit, match="Stop it first"):
            cli.main(["compact"])
    finally:
        holder.kill()
        holder.wait()
    assert not path.with_name(path.name + ".compact").exists()
