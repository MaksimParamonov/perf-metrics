# Test fixtures

Synthetic, anonymized data only. Never put real customer exports here (they carry serial numbers).

- `export_day1/`, `export_day2/` — tiny trees in the real export layout, but with plain `.csv` members
  so diffs stay readable. `tests/conftest.py` packs them into the real format at test time:
  each `<Metric>.csv` → `<Metric>.zip`, `export_metadata.csv` → `export_metadata.zip`, whole tree → outer `.zip`.
- Serial `123456`, model `VSP One B85`, 1-minute sampling.
- day1: 2026/11/10 23:57 – 2026/11/11 00:01. day2: 2026/11/11 00:00 – 00:04 (2-minute overlap, different values).
- Contains `-1` (Port/Target CL2-B) and `-3` (LDEV/DP 00:01:FF response time) sentinels, header-only files
  (LDEV/Basic), a category without subcategory (MPU), and LU (skipped by default).

Full-size checks against the real samples in `example/` (git-ignored) live in `tests/test_real_samples.py`, are marked
`@pytest.mark.slow` (excluded by default, run with `uv run pytest -m slow`) and skipped
when the files are absent.

- `export_blocksize/` — serial `654321`, Port/Target and Port/Initiator `Total_Transfer_Rate` + `Total_IOPS` for the
  derived `Block_Size`. CL1-A: 4000/100, 6000/200, 1000/0, 0/0 (IOPS 0 → null; 2-minute bucket 23:58 = 7000/200 = 35,
  not the average of ratios 30). CL2-B: always 1000/10 = 100. CL3-A has transfer only (no derived value).

- `export_replication/` — serial `777777`. TrueCopy (LDEV, LU, StorageSystem) and UR (Journal, LDEV, LU, StorageSystem)
  files with the **real metric names** taken from the header-only files of the B85 exports, but **invented placeholder IDs
  and values** (3 minutes, 1–2 objects, one `-1` per file). The real ID formats and value ranges are unknown until an export
  with replication in use is available. Response times are µs (800–930), rates 40–62, counters 100–202.

- `metric_units.csv` — every metric **name** of the real B85 exports (229, incl. LU and header-only TrueCopy/UR files) with its
  expected source and display unit; no values. `tests/test_units.py` checks the rules against it.
