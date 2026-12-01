# Input format

The app reads the performance export of Hitachi VSP arrays (Export Tool style output). It was built and
checked on exports of a **VSP One B85** with 1-minute sampling. Other models with the same layout should work.

## What to upload

- One `.zip` file per export, covering up to 24 hours. Upload several at once for longer periods.
- Exports may overlap in time. For the overlapping minutes, the newer upload wins, and no points are duplicated.
- Uploading the same file again is detected (by its SHA-256) and skipped.
- Upload order does not matter.

## Archive layout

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

### export_metadata

```
"Serial Number","Product Name","From","To","Sampling"
"123456","VSP One B85","","","1"
```

- **Serial Number** identifies the array; all uploads with the same serial form one history.
- **Product Name** is shown as the model.
- **Sampling** is the interval in minutes. If it is missing, the interval is taken from the data.
- If the serial number is missing, the upload gets the status **Needs array**. Upload it again and choose the
  array in the **Array** field of the upload form.

### Metric files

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

## Units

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

## Limits

| Limit | Default | Setting |
|---|---|---|
| Size of one uploaded file | 2048 MB | `PM_MAX_UPLOAD_MB` |
| Total unpacked size of one archive | 8192 MB | `PM_MAX_EXTRACT_MB` |
| Number of entries in one archive | 20000 | `PM_MAX_ARCHIVE_ENTRIES` |
| Nesting depth (zip in zip) | 2 | fixed |

Archives with absolute paths, `..` in paths, or symlinks are rejected.

For scale: one day of a B85 export is about 150 MB zipped and 1.6 GB of CSV. Without LU and "no data" values,
that is about 16.5 million rows, and loading takes about 20 seconds.
