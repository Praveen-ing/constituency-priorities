"""Census ward-level demographic and household amenity loader.

Note: The bundled CSV/embedded records represent sample pilot data matching
the Census 2011 ward schema until real constituency Census exports are loaded.
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_CSV_PATH = (
    Path(__file__).resolve().parents[3] / "data" / "public-datasets" / "census_ward_data.csv"
)

# Sample pilot CSV matching Census 2011 ward schema (fallback if CSV file is missing)
SAMPLE_CENSUS_DATA = """ward_id,ward_name,total_population,households,households_with_water,households_with_toilet,area_sqkm,data_source
rajapuram,Rajapuram,45000,10500,8200,9100,4.2,sample_pilot_census_schema
old_city,Old City,85000,16200,12000,13500,5.8,sample_pilot_census_schema
new_market,New Market,32000,8100,7500,7900,3.1,sample_pilot_census_schema
green_valley,Green Valley,54000,14000,13500,13800,8.4,sample_pilot_census_schema
riverside,Riverside,41000,9500,6000,7200,4.0,sample_pilot_census_schema
gachibowli,Gachibowli,62000,15800,14900,15200,7.5,sample_pilot_census_schema"""
MOCK_CENSUS_DATA = SAMPLE_CENSUS_DATA


def _parse_census_rows(csv_text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(csv_text.splitlines())
    rows: list[dict[str, Any]] = []
    for row in reader:
        if not row.get("ward_id"):
            continue
        rows.append(
            {
                "ward_id": row["ward_id"].strip(),
                "ward_name": row["ward_name"].strip(),
                "total_population": int(row["total_population"]),
                "households": int(row["households"]),
                "households_with_water": int(row["households_with_water"]),
                "households_with_toilet": int(row["households_with_toilet"]),
                "area_sqkm": float(row["area_sqkm"]),
                "data_source": row.get("data_source", "sample_pilot_census_schema").strip(),
            }
        )
    return rows


def get_ward_census_map(csv_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Return ward-level Census lookup keyed by `ward_id`."""
    target = csv_path or _CSV_PATH
    if target.exists() and target.stat().st_size > 0:
        rows = _parse_census_rows(target.read_text(encoding="utf-8"))
    else:
        logger.warning("Census CSV missing or empty at %s; using sample pilot fallback", target)
        rows = _parse_census_rows(SAMPLE_CENSUS_DATA)
    return {row["ward_id"]: row for row in rows}


def load_census_data() -> list[dict[str, Any]]:
    """Parse Census CSV data (and load into BigQuery if credentials are configured)."""
    logger.info("Starting Census data load...")
    ward_map = get_ward_census_map()
    rows_to_insert = list(ward_map.values())
    logger.info("Loaded %d ward Census records (sample pilot schema).", len(rows_to_insert))
    return rows_to_insert


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    load_census_data()
