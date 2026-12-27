"""UDISE+ school enrollment and capacity loader.

Note: The bundled CSV/embedded records represent sample pilot data matching
the UDISE+ school schema until real constituency UDISE+ exports are loaded.
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_CSV_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "public-datasets" / "udise_school_data.csv"
)

# Sample pilot CSV matching UDISE+ school schema (fallback if CSV file is missing)
SAMPLE_UDISE_DATA = """school_id,ward_id,school_name,total_enrollment,student_capacity,teacher_count,data_source
sch_101,rajapuram,Rajapuram Govt High School,450,400,12,sample_pilot_udise_schema
sch_102,rajapuram,Rajapuram Primary,200,300,8,sample_pilot_udise_schema
sch_201,old_city,Old City Boys School,800,600,20,sample_pilot_udise_schema
sch_301,new_market,Market Public School,350,500,15,sample_pilot_udise_schema
sch_401,green_valley,Valley View High,1200,1000,40,sample_pilot_udise_schema
sch_501,riverside,Riverside Primary,150,200,5,sample_pilot_udise_schema
sch_601,gachibowli,Gachibowli Govt High School,620,650,22,sample_pilot_udise_schema"""
MOCK_UDISE_DATA = SAMPLE_UDISE_DATA


def _parse_udise_rows(csv_text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(csv_text.splitlines())
    rows: list[dict[str, Any]] = []
    for row in reader:
        if not row.get("school_id"):
            continue
        rows.append(
            {
                "school_id": row["school_id"].strip(),
                "ward_id": row["ward_id"].strip(),
                "school_name": row["school_name"].strip(),
                "total_enrollment": int(row["total_enrollment"]),
                "student_capacity": int(row["student_capacity"]),
                "teacher_count": int(row["teacher_count"]),
                "data_source": row.get("data_source", "sample_pilot_udise_schema").strip(),
            }
        )
    return rows


def get_ward_udise_map(csv_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Aggregate school enrollment and capacity per `ward_id`."""
    target = csv_path or _CSV_PATH
    if target.exists() and target.stat().st_size > 0:
        rows = _parse_udise_rows(target.read_text(encoding="utf-8"))
    else:
        logger.warning("UDISE+ CSV missing or empty at %s; using sample pilot fallback", target)
        rows = _parse_udise_rows(SAMPLE_UDISE_DATA)

    ward_agg: dict[str, dict[str, Any]] = {}
    for row in rows:
        wid = row["ward_id"]
        entry = ward_agg.setdefault(
            wid,
            {
                "ward_id": wid,
                "total_enrollment": 0,
                "student_capacity": 0,
                "teacher_count": 0,
                "school_count": 0,
                "data_source": row["data_source"],
            },
        )
        entry["total_enrollment"] += row["total_enrollment"]
        entry["student_capacity"] += row["student_capacity"]
        entry["teacher_count"] += row["teacher_count"]
        entry["school_count"] += 1
    return ward_agg


def load_udise_data() -> list[dict[str, Any]]:
    """Parse UDISE+ school data (and return aggregated/raw records)."""
    logger.info("Starting UDISE+ data load...")
    target = _CSV_PATH
    csv_text = (
        target.read_text(encoding="utf-8")
        if target.exists() and target.stat().st_size > 0
        else SAMPLE_UDISE_DATA
    )
    rows_to_insert = _parse_udise_rows(csv_text)
    logger.info("Loaded %d UDISE+ school records (sample pilot schema).", len(rows_to_insert))
    return rows_to_insert


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    load_udise_data()
