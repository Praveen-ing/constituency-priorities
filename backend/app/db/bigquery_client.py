"""
BigQuery client — singleton + typed query helpers.

In LOCAL / DEV mode (when GCP credentials or project ID are not configured),
this module automatically falls back to an in-memory SQLite database so the
entire backend API works perfectly without any cloud setup.

The fallback is activated when:
  - `gcp_project` is the default placeholder ("constituency-priorities") AND
    no valid GOOGLE_APPLICATION_CREDENTIALS env var is set, OR
  - any BigQuery operation raises an exception.

Run `python -m app.db.seed_local_db` once to populate the SQLite DB with
realistic demo data.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# SQLite fallback — used when BigQuery is not configured
# ---------------------------------------------------------------------------
_DB_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "data", "local_dev.sqlite3")

def _get_sqlite_conn() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(_DB_PATH), exist_ok=True)
    conn = sqlite3.connect(_DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def _ensure_sqlite_schema() -> None:
    conn = _get_sqlite_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS submissions (
            id TEXT PRIMARY KEY,
            media_type TEXT,
            content TEXT,
            original_language TEXT DEFAULT 'en',
            source TEXT DEFAULT 'web',
            theme TEXT,
            ward_id TEXT,
            urgency_score REAL DEFAULT 0.5,
            sentiment_score REAL DEFAULT 0.0,
            quality_score REAL,
            quality_suggestions TEXT,
            is_anonymous INTEGER DEFAULT 0,
            created_at TEXT,
            processed INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS themes (
            theme_id TEXT PRIMARY KEY,
            label TEXT,
            submission_count INTEGER DEFAULT 0,
            mean_urgency REAL DEFAULT 0.5
        );
        CREATE TABLE IF NOT EXISTS priorities (
            priority_id TEXT PRIMARY KEY,
            theme_id TEXT,
            ward_id TEXT,
            gap_score REAL,
            citizen_volume_norm REAL,
            urgency_norm REAL,
            data_deficit_norm REAL,
            population_norm REAL,
            justification TEXT,
            rank INTEGER,
            submission_count INTEGER DEFAULT 0,
            elapsed_ms INTEGER DEFAULT 0,
            accelerated INTEGER DEFAULT 0,
            computed_at TEXT
        );
    """)
    
    try:
        conn.execute("ALTER TABLE submissions ADD COLUMN is_emergency INTEGER DEFAULT 0")
        conn.execute("ALTER TABLE submissions ADD COLUMN emergency_type TEXT")
    except sqlite3.OperationalError:
        pass # Columns probably already exist
        
    try:
        conn.execute("ALTER TABLE submissions ADD COLUMN user_id TEXT")
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute("ALTER TABLE submissions ADD COLUMN is_duplicate INTEGER DEFAULT 0")
        conn.execute("ALTER TABLE submissions ADD COLUMN duplicate_of TEXT")
    except sqlite3.OperationalError:
        pass

    conn.commit()
    conn.close()

_ensure_sqlite_schema()

# ---------------------------------------------------------------------------
# Detect whether we should use BigQuery or SQLite
# ---------------------------------------------------------------------------
def _use_bigquery() -> bool:
    """Return True only if real GCP credentials appear to be available."""
    creds = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    gcp_project = os.environ.get("GCP_PROJECT", "")
    # Use BigQuery only if both credentials file and project are explicitly set
    if creds and os.path.exists(creds) and gcp_project:
        return True
    return False


@lru_cache(maxsize=1)
def get_bq_client():
    if not _use_bigquery():
        return None
    from google.cloud import bigquery
    from app.config import get_settings
    settings = get_settings()
    return bigquery.Client(project=settings.gcp_project)


def _table(name: str) -> str:
    from app.config import get_settings
    settings = get_settings()
    return f"{settings.gcp_project}.{settings.bq_dataset}.{name}"


# ---------------------------------------------------------------------------
# Public API — delegates to BigQuery or SQLite transparently
# ---------------------------------------------------------------------------

def insert_submission(row: dict[str, Any]) -> str:
    """Insert a submission row and return its ID."""
    row.setdefault("id", str(uuid.uuid4()))
    row.setdefault("created_at", datetime.now(timezone.utc).isoformat())

    if _use_bigquery():
        try:
            client = get_bq_client()
            from google.cloud import bigquery
            errors = client.insert_rows_json(_table("submissions"), [row])
            if errors:
                logger.error("BQ insert errors: %s", errors)
            return row["id"]
        except Exception as e:
            logger.warning("BigQuery insert failed, using SQLite: %s", e)

    # SQLite fallback
    conn = _get_sqlite_conn()
    content_val = row.get("content") or row.get("translated_text") or row.get("original_content") or ""
    urgency_val = row.get("urgency_score")
    if urgency_val is None:
        urgency_val = row.get("urgency")
    if urgency_val is None:
        urgency_val = 0.5
    conn.execute(
        """INSERT OR REPLACE INTO submissions
           (id, media_type, content, original_language, source, theme, ward_id,
            urgency_score, sentiment_score, quality_score, quality_suggestions,
            is_anonymous, created_at, is_emergency, emergency_type, user_id,
            is_duplicate, duplicate_of)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            row.get("id"), row.get("media_type", "text"), content_val,
            row.get("original_language", "en"), row.get("source", "web"),
            row.get("theme"), row.get("ward_id"),
            float(urgency_val), row.get("sentiment_score", 0.0),
            row.get("quality_score"),
            json.dumps(row.get("quality_suggestions")) if row.get("quality_suggestions") else None,
            1 if row.get("is_anonymous") else 0, row.get("created_at"),
            1 if row.get("is_emergency") else 0, row.get("emergency_type"),
            row.get("user_id"),
            1 if row.get("is_duplicate") else 0, row.get("duplicate_of"),
        )
    )
    conn.commit()
    conn.close()
    logger.info("Submission %s saved to SQLite", row["id"])
    return row["id"]


def get_submissions(
    theme: str | None = None,
    ward_id: str | None = None,
    limit: int = 100,
    is_emergency: bool | None = None,
    user_id: str | None = None,
) -> list[dict]:
    if _use_bigquery():
        try:
            client = get_bq_client()
            from google.cloud import bigquery
            where_clauses, params = [], []
            if theme:
                where_clauses.append("theme = @theme")
                params.append(bigquery.ScalarQueryParameter("theme", "STRING", theme))
            if ward_id:
                where_clauses.append("ward_id = @ward_id")
                params.append(bigquery.ScalarQueryParameter("ward_id", "STRING", ward_id))
            if is_emergency is not None:
                where_clauses.append("is_emergency = @is_emergency")
                params.append(bigquery.ScalarQueryParameter("is_emergency", "BOOL", is_emergency))
            if user_id:
                where_clauses.append("user_id = @user_id")
                params.append(bigquery.ScalarQueryParameter("user_id", "STRING", user_id))
            where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
            query = f"SELECT * FROM `{_table('submissions')}` {where_sql} ORDER BY created_at DESC LIMIT @limit"
            params.append(bigquery.ScalarQueryParameter("limit", "INT64", limit))
            job = client.query(query, job_config=bigquery.QueryJobConfig(query_parameters=params))
            return [dict(row) for row in job.result()]
        except Exception as e:
            logger.warning("BigQuery get_submissions failed, using SQLite: %s", e)

    # SQLite fallback
    conn = _get_sqlite_conn()
    wheres, vals = [], []
    if theme:
        wheres.append("theme = ?")
        vals.append(theme)
    if ward_id:
        wheres.append("ward_id = ?")
        vals.append(ward_id)
    if is_emergency is not None:
        wheres.append("is_emergency = ?")
        vals.append(1 if is_emergency else 0)
    if user_id:
        wheres.append("user_id = ?")
        vals.append(user_id)
    where_sql = f"WHERE {' AND '.join(wheres)}" if wheres else ""
    vals.append(limit)
    rows = conn.execute(f"SELECT * FROM submissions {where_sql} ORDER BY created_at DESC LIMIT ?", vals).fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_submission(submission_id: str) -> dict | None:
    if _use_bigquery():
        # Fallback for now if BQ is enabled, though for hackathon mostly SQLite is used
        return None
        
    conn = _get_sqlite_conn()
    row = conn.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_priorities(constituency: str | None = None, limit: int = 20) -> list[dict]:
    if _use_bigquery():
        try:
            client = get_bq_client()
            from google.cloud import bigquery
            query = f"""
                SELECT p.*, t.label as theme_label
                FROM `{_table("priorities")}` p
                LEFT JOIN `{_table("themes")}` t ON p.theme_id = t.theme_id
                ORDER BY p.gap_score DESC LIMIT @limit
            """
            params = [bigquery.ScalarQueryParameter("limit", "INT64", limit)]
            job = client.query(query, job_config=bigquery.QueryJobConfig(query_parameters=params))
            return [dict(row) for row in job.result()]
        except Exception as e:
            logger.warning("BigQuery get_priorities failed, using SQLite: %s", e)

    # SQLite fallback
    conn = _get_sqlite_conn()
    rows = conn.execute("""
        SELECT p.*, COALESCE(t.label, p.theme_id) as theme_label
        FROM priorities p
        LEFT JOIN themes t ON p.theme_id = t.theme_id
        ORDER BY p.gap_score DESC LIMIT ?
    """, (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def upsert_priority(row: dict[str, Any]) -> None:
    explicit_id = row.get("priority_id")
    row.setdefault("computed_at", datetime.now(timezone.utc).isoformat())

    if _use_bigquery():
        try:
            row.setdefault("priority_id", str(uuid.uuid4()))
            client = get_bq_client()
            from google.cloud import bigquery
            errors = client.insert_rows_json(_table("priorities"), [row])
            if errors:
                logger.error("BQ priority insert errors: %s", errors)
            return
        except Exception as e:
            logger.warning("BigQuery upsert_priority failed, using SQLite: %s", e)

    # SQLite fallback — reuse existing priority_id for (theme_id, ward_id) to avoid duplicates
    conn = _get_sqlite_conn()
    if not explicit_id and row.get("theme_id") and row.get("ward_id"):
        existing = conn.execute(
            "SELECT priority_id FROM priorities WHERE theme_id = ? AND ward_id = ?",
            (row["theme_id"], row["ward_id"]),
        ).fetchone()
        if existing:
            row["priority_id"] = existing["priority_id"]
        else:
            row["priority_id"] = f"{row['theme_id']}__{row['ward_id']}"
    else:
        row.setdefault("priority_id", str(uuid.uuid4()))

    conn.execute(
        """INSERT OR REPLACE INTO priorities
           (priority_id, theme_id, ward_id, gap_score, citizen_volume_norm,
            urgency_norm, data_deficit_norm, population_norm, justification,
            rank, submission_count, elapsed_ms, accelerated, computed_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            row.get("priority_id"), row.get("theme_id"), row.get("ward_id"),
            row.get("gap_score", 0.0), row.get("citizen_volume_norm", 0.0),
            row.get("urgency_norm", 0.0), row.get("data_deficit_norm", 0.0),
            row.get("population_norm", 0.0), row.get("justification", ""),
            row.get("rank", 99), row.get("submission_count", 0),
            row.get("elapsed_ms", 0), 1 if row.get("accelerated") else 0,
            row.get("computed_at"),
        )
    )
    conn.commit()
    conn.close()


def replace_priorities(rows: list[dict[str, Any]]) -> None:
    """Replace the active ranked priorities table atomically in SQLite (or insert in BigQuery)."""
    if not rows:
        return
    if _use_bigquery():
        for row in rows:
            upsert_priority(row)
        return

    conn = _get_sqlite_conn()
    conn.execute("DELETE FROM priorities")
    now = datetime.now(timezone.utc).isoformat()
    for row in rows:
        pid = row.get("priority_id") or f"{row.get('theme_id')}__{row.get('ward_id')}"
        conn.execute(
            """INSERT OR REPLACE INTO priorities
               (priority_id, theme_id, ward_id, gap_score, citizen_volume_norm,
                urgency_norm, data_deficit_norm, population_norm, justification,
                rank, submission_count, elapsed_ms, accelerated, computed_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                pid, row.get("theme_id"), row.get("ward_id"),
                row.get("gap_score", 0.0), row.get("citizen_volume_norm", 0.0),
                row.get("urgency_norm", 0.0), row.get("data_deficit_norm", 0.0),
                row.get("population_norm", 0.0), row.get("justification", ""),
                row.get("rank", 99), row.get("submission_count", 0),
                row.get("elapsed_ms", 0), 1 if row.get("accelerated") else 0,
                row.get("computed_at", now),
            ),
        )
    conn.commit()
    conn.close()


def get_ward_theme_stats() -> list[dict]:
    """Aggregate citizen submissions per (theme, ward_id) pair for Gap Score calculation."""
    if _use_bigquery():
        try:
            client = get_bq_client()
            query = f"""
                SELECT theme,
                       COALESCE(ward_id, 'unknown') AS ward_id,
                       CAST(ROUND(SUM(CASE WHEN is_duplicate = TRUE THEN 0.3 ELSE 1.0 END)) AS INT64) AS submission_count,
                       COUNT(*) AS raw_count,
                       AVG(COALESCE(urgency_score, 0.5)) AS mean_urgency
                FROM `{_table("submissions")}`
                WHERE theme IS NOT NULL
                GROUP BY theme, ward_id
                ORDER BY submission_count DESC
            """
            job = client.query(query)
            return [dict(row) for row in job.result()]
        except Exception as e:
            logger.warning("BigQuery get_ward_theme_stats failed, using SQLite: %s", e)

    conn = _get_sqlite_conn()
    rows = conn.execute(
        """
        SELECT theme,
               COALESCE(ward_id, 'unknown') AS ward_id,
               MAX(1, CAST(ROUND(SUM(CASE WHEN is_duplicate = 1 THEN 0.3 ELSE 1.0 END)) AS INTEGER)) AS submission_count,
               COUNT(*) AS raw_count,
               AVG(COALESCE(urgency_score, 0.5)) AS mean_urgency
        FROM submissions
        WHERE theme IS NOT NULL AND TRIM(theme) != ''
        GROUP BY theme, COALESCE(ward_id, 'unknown')
        ORDER BY submission_count DESC
        """
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_theme_stats() -> list[dict]:
    if _use_bigquery():
        try:
            client = get_bq_client()
            query = f"""
                SELECT theme,
                       CAST(SUM(CASE WHEN is_duplicate = TRUE THEN 0.3 ELSE 1.0 END) AS INT64) as submission_count,
                       COUNT(*) as raw_count,
                       SUM(CASE WHEN is_duplicate = TRUE THEN 1 ELSE 0 END) as duplicate_count,
                       AVG(urgency_score) as mean_urgency,
                       ARRAY_AGG(DISTINCT ward_id IGNORE NULLS LIMIT 5) as ward_ids
                FROM `{_table("submissions")}`
                WHERE theme IS NOT NULL
                GROUP BY theme ORDER BY submission_count DESC
            """
            job = client.query(query)
            return [dict(row) for row in job.result()]
        except Exception as e:
            logger.warning("BigQuery get_theme_stats failed, using SQLite: %s", e)

    # SQLite fallback
    conn = _get_sqlite_conn()
    rows = conn.execute("""
        SELECT theme, 
               CAST(SUM(CASE WHEN is_duplicate = 1 THEN 0.3 ELSE 1.0 END) AS INTEGER) as submission_count,
               COUNT(*) as raw_count,
               SUM(CASE WHEN is_duplicate = 1 THEN 1 ELSE 0 END) as duplicate_count,
               AVG(urgency_score) as mean_urgency
        FROM submissions WHERE theme IS NOT NULL
        GROUP BY theme ORDER BY submission_count DESC
    """).fetchall()
    # Fetch wards per theme
    result = []
    for r in rows:
        d = dict(r)
        ward_rows = conn.execute(
            "SELECT DISTINCT ward_id FROM submissions WHERE theme=? AND ward_id IS NOT NULL LIMIT 5",
            (d["theme"],)
        ).fetchall()
        d["ward_ids"] = [w["ward_id"] for w in ward_rows]
        result.append(d)
    conn.close()
    return result
