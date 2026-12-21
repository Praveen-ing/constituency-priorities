# Data Sources & Verification Status

| Dataset | File / Loader | Status | Notes |
|---|---|---|---|
| Census 2011 / 2021 Schema | `data/public-datasets/census_ward_data.csv`, `backend/app/data/census_loader.py` | **Sample pilot data** (6 wards) | Matches `census_wards` schema; used for `population_norm`, `water_deficit`, and `sanitation_deficit`. Replace with official Census ward CSV for deployment. |
| UDISE+ Schema | `data/public-datasets/udise_school_data.csv`, `backend/app/data/udise_loader.py` | **Sample pilot data** (7 schools) | Matches `udise_schools` schema; aggregated per ward for `education_deficit`. Replace with official UDISE+ export for deployment. |
| NFHS-5 (2019-21) | — | **Pending** | NFHS-5 publishes district-level rather than ward-level tables; `health` currently falls back to `generic_deficit(mean_urgency)` until authentic ward/PHC capacity data is supplied. |
| District Dev Plans | `data/public-datasets/devplan_lineitems.csv`, `backend/app/data/devplan_loader.py` | **Placeholder (empty)** | Not yet populated or wired into scoring. |
| 5M Benchmark Dataset | `backend/app/data/generate_massive_dataset.py` -> `backend/data/submissions_5m.parquet` | **Synthetic benchmark only** | 5,000,000 synthetic rows used strictly for reproducible CPU/GPU benchmarking. |
