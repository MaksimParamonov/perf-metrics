# Input format

The app reads the performance exports of Hitachi VSP arrays made by two tools:

- **Export Tool 2 (ET2)**, newer arrays. Built and checked on a **VSP One B85** with 1-minute sampling.
- **Export Tool 1 (ET1)**, older arrays. Built and checked on the **VSP 5000 series** (one-day exports).

Other models with the same layout should work.

## What to upload

- One `.zip` file per export, covering up to 24 hours. Upload several at once for longer periods.
- Exports may overlap in time. For the overlapping minutes, the newer upload wins, and no points are duplicated.
- Uploading the same file again is detected (by its SHA-256) and skipped.
- Upload order does not matter.

## Which tool made the archive

The tool is detected from the archive:

| Signal | Tool |
|---|---|
| `export_metadata.*` or `*.zip.gz` entries | ET2 |
| `<Category>_dat.ZIP` entries or `<Category>_dat/` folders | ET1 |
| otherwise, the first metric file: header `"Date","Time","ID"` / second line `Serial number :` | ET2 / ET1 |

You can also choose the tool in the upload form (**Format**), the API (`format` = `auto`, `et1`, `et2`) or the
CLI (`import --format et1`). A chosen tool that does not match the archive fails the upload; it never falls back to
the other one. An archive with both kinds of data fails with "Archive contains both ET1 and ET2 data; upload them
separately"; an archive with neither lists its top-level entries in the error.

Data of both tools for the same serial number goes to **one array**. In the tree, an array with data from both
tools shows a level **ET2 / ET1** above the categories; the metric sets are not merged (ET1 and ET2 name their
metrics differently). ET1 and ET2 series can share a chart.

## Export Tool 2

### Archive layout

```
<any_name>.zip
└── <any_root_folder>/
    ├── export_metadata.zip        (or export_metadata.csv)
    ├── MPU/Utilization_Rate.zip
    ├── Cache/CLPR/Write_Pending_Rate.zip
    ├── LDEV/DP/Read_IOPS.zip
    ├── Port/Target/Total_Transfer_Rate.zip
    └── ...
```

- Path pattern: `<Category>/[<Subcategory>/]<Metric>.<ext>`. The category is the first folder, the
  subcategory the second one if present, and the metric is the file name.
- Each metric file is a `.zip` (or `.gz`, `.zip.gz`, or a plain `.csv`) holding one CSV. Nested archives are
  detected by their content, not their extension.
- Folder names are not fixed. Categories seen so far: `AccessPath`, `BackendPort`, `Cache`, `LDEV`, `LU`,
  `MPU`, `ParityGroup`, `Port`, `PortError`, `TrueCopy`, `UR`. Any other category folder still loads by the
  same rule, with a warning on the upload.
- `LU` is skipped by default: it is about 60% of all rows and repeats LDEV data. See `PM_SKIP_CATEGORIES`.

#### export_metadata

```
"Serial Number","Product Name","From","To","Sampling"
"123456","VSP One B85","","","1"
```

- **Serial Number** identifies the array; all uploads with the same serial form one history.
- **Product Name** is shown as the model.
- **Sampling** is the interval in minutes. If it is missing, the interval is taken from the data.
- If the serial number is missing, the upload gets the status **Needs array**. Upload it again and choose the
  array in the **Array** field of the upload form.

#### Metric files

```
"Date","Time","ID","Read_IOPS"
"2026/11/10","10:32","00:00:01","0"
"2026/11/10","10:32","00:00:02","5195"
```

- One row per minute and object. `Date` is `YYYY/MM/DD`, `Time` is `HH:MM`, in the array's local time
  (stored as given, no time zone conversion).
- `ID` is the object: an MPU (`MPU-010`), a port (`CL1-A`), an LDEV (`00:00:01`), a CLPR (`MPU-010/00`), and so on.
- **Negative values mean "no data"** (`-1`: not applicable, `-3`: no I/O in the interval). They are not
  stored, so charts show a gap.
- Files with a header and no rows are normal (e.g. replication metrics when replication is not used).
- Files that are not metric CSVs are skipped with a warning. Warnings are shown per upload.

## Export Tool 1

### Archive layout

```
<any_name>.zip
└── <any folders>/
    ├── PhyProc_dat.ZIP          → PhyProc_dat/PHY_Short_MP.csv, PHY_Long_MP.csv
    ├── PhyMPU_dat.ZIP           → PhyMPU_dat/PHY_Short_Cache_Usage_Rate.csv, …_MPU-010.csv, …
    ├── Port_dat.ZIP
    ├── LU_dat.ZIP               (skipped by default)
    ├── LDEVEachOfCU_dat/        a folder of per-metric zips
    │   ├── LDEV_IOPS.ZIP        → LDEV_IOPS/LDEV_IOPS00.csv, LDEV_IOPS01.csv, … (one CSV per CU)
    │   └── …
    └── ...
```

- A category is a `<Category>_dat.ZIP` or a `<Category>_dat/` folder, at any depth. You can upload the whole
  export zipped, a single `<Category>_dat.ZIP`, a zip of extracted `_dat` folders (also nested twice, as Windows
  "Extract all" does), or a single ET1 CSV.
- The category is the `_dat` name without `_dat`; there are no subcategories, except for `PhyProc` (below).
- The metric is the CSV name. All per-CU files of one metric (`LDEV_IOPS00.csv` … `LDEV_IOPSAC.csv`) form one
  metric, `LDEV_IOPS`; the tree shows `LDEVEachOfCU` as **LDEV**.
- Files split per MPU or parity group (`PHY_Short_Cache_Usage_Rate_MPU-010.csv`) join the base file's metric; their
  objects get the suffix as a prefix (`MPU-010/00(CLPR0)`, next to `ALL` from the base file).
- `RemoteCopy.csv` and `UniversalReplicator.csv` have one column per metric for the whole system: each column becomes
  a metric (unit in brackets taken as the unit), object `ALL`.
- Empty `_dat` folders are normal.

### CSV files

```
LDEV_IOPS0A.csv
"Serial number : 12345(VSP 5200, 5600, 5200H, 5600H)"
From : 2026/08/19 08:34
To   : 2026/08/20 08:34
sampling rate : 1

"No.","time","00:0A:00X","00:0A:01X",...
"1","2026/08/19 08:35",-4,-4,...
...
"No.","time","00:0A:80X",...
"1","2026/08/19 08:35",...
```

- **Preamble**: the serial number identifies the array (the same number Export Tool 2 reports, so both land in one
  array); the text in brackets is used as the model only if the array has none yet. The sampling rate (minutes) is
  per file: `PHY_Long_*` files are 15 minutes, the rest 1 minute. A file with another serial than the first one of the
  upload is skipped with a warning.
- **Blocks**: the data is wide (one column per object) and split into blocks of up to 128 objects, each starting
  with a `"No.","time"` header and repeating the whole time axis.
- **Time** is the end of the interval, in the array's local time, stored as given.
- **Negative values mean "no data"** (`-3`, `-4`: not collected yet, about the first hours of each daily export;
  `-5`: object not monitored). They are dropped without warnings, and an object with no value at all is not created.
  So a chain of daily ET1 uploads shows a gap of up to a few hours each morning: that data is not in the export.

### Categories

| Category | Content | Default |
|---|---|---|
| `LDEVEachOfCU` (tree: LDEV) | 27 LDEV metrics: IOPS, response, transfer, hit rates, … | imported |
| `PhyProc` | MP busy %: per core (subcategory `MP`, `MPU-010.MP010-00`) and the mean per MPU (subcategory `MPU`, `MPU-010`) | imported |
| `PhyMPU` | cache usage, write pending (`ALL` and per CLPR), cache allocation, HIE/ISW | imported |
| `Port`, `PG`, `PhyPG` | per port, per parity group | imported |
| `URJNL`, `UniversalReplicator`, `RemoteCopy` | replication per journal and system-wide | imported |
| `LU` | per LU path (very large) | skipped; "Include LU" for one upload |
| `RCLU`, `URLU`, `RCLDEV`, `URLDEV` | replication per volume (very large) | skipped |
| `PhyLDEV` | per parity-group LDEV data of little use | skipped |
| `PhyProcDetail` | text (top consumers per MP), not values | never imported |

Skipped categories are not even unpacked. The list is the setting `PM_ET1_SKIP_CATEGORIES`
(see [configuration](configuration.md)).

## Units

### Export Tool 2

Units are derived from the metric name:

| Name pattern | Unit as shown |
|---|---|
| `*Transfer_Rate`, `*XFR_Rate` | KB/s |
| `*Response_Time` | ms (stored as µs) |
| `*_IOPS`, `*RIOPS` | IOPS |
| `*_Rate` (hit, usage, pending), `Utilization_Rate*` | % |
| `*_Count`, `Differential_Track` | count |
| `*_Size` | MB |
| AccessPath `HIE_ISW_Usage_Rate`, `MPU_HIE_Usage_Rate` | none (values are not %) |

Port `Block_Size` (KB) is computed on the fly as `Total_Transfer_Rate / Total_IOPS`. It is not stored.

TrueCopy and UR (replication) metrics are supported by name. They have not been checked on an export with
replication in use.

### Export Tool 1

| Name pattern | Unit as shown |
|---|---|
| `*_IOPS`, `*_RIO`, `*_Record` | IOPS |
| `*_TransRate`, `*_KBPS`, `*_Transfer` | KB/s |
| `*_Response` | ms (stored as µs) |
| `*_Copy_Response` | ms |
| `*_Hit`, `*_Rate`, `*_Synchronized`, `PHY_*_MP`, `PHY_*_PG`, HIE/ISW | % |
| `*_C2D_Trans`, `*_D2CR_Trans`, `*_D2CS_Trans`, `*_BackTrans` | count/s |
| `*_Journal`, `*_Out_of_Tracks` | count |
| `PHY_Cache_Allocate` | MB |
| system-file columns | the unit in brackets (`(KB/s)`, `(ms)`, `(%)`) |

## Limits

| Limit | Default | Setting |
|---|---|---|
| Size of one uploaded file | 2048 MB | `PM_MAX_UPLOAD_MB` |
| Total unpacked size of one archive | 8192 MB | `PM_MAX_EXTRACT_MB` |
| Number of entries in one archive | 20000 | `PM_MAX_ARCHIVE_ENTRIES` |
| Nesting depth (zip in zip) | 2 | fixed |

Archives with absolute paths, `..` in paths, or symlinks are rejected.

For scale:
- ET2: one day of a mid-size array is about 150 MB zipped and 1.6 GB of CSV, and loading takes about 20 seconds.
- ET1: one day of a large array is about 220 MB zipped and 3.2 GB of CSV (0.6 GB with the default skip list). It
  takes about 0.4 GB in the database, and loading takes 1.5–3 minutes on a fast laptop
  (longer on a slower or busy machine).
