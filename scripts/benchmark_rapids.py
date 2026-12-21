"""
Reproducible CPU (pandas) vs GPU (NVIDIA RAPIDS cuDF) benchmark for Jan Awaaz Gap Score.

Measures:
- Data loading time (Parquet read) separately from Gap Score computation time
- Warm-up run (excluded from statistics) + repeated timed runs
- Median, min, max, and mean execution times
- Numerical equivalence verification against `gap_score.py`
- Hardware & software environment metadata

Outputs CSV files under `benchmarks/`:
- `benchmarks/rapids_benchmark_runs.csv` (per-run measurements)
- `benchmarks/rapids_benchmark_summary.csv` (median summary + hardware metadata)
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

from app.data.census_loader import get_ward_census_map  # noqa: E402
from app.data.generate_massive_dataset import generate as generate_5m_dataset  # noqa: E402
from app.data.udise_loader import get_ward_udise_map  # noqa: E402
from app.scoring.gap_score import GapScoreInput, batch_compute_and_rank  # noqa: E402
from app.scoring.gap_score_rapids import (  # noqa: E402
    DEFAULT_POPULATION_FALLBACK,
    _build_supply_lookup,
    compute_dataframe_gap_scores,
    is_cudf_gpu_available,
)

DEFAULT_PARQUET = BACKEND_DIR / "data" / "submissions_5m.parquet"
BENCHMARK_DIR = REPO_ROOT / "benchmarks"


def _get_ram_gb() -> float:
    if platform.system() == "Windows":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        mem = MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            return round(mem.ullTotalPhys / (1024 ** 3), 2)
    elif hasattr(os, "sysconf") and "SC_PAGE_SIZE" in os.sysconf_names:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        return round((pages * page_size) / (1024 ** 3), 2)
    return 0.0


def _get_cpu_model() -> str:
    if platform.system() == "Windows":
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"],
                text=True,
                timeout=5,
            ).strip()
            if out:
                return out.splitlines()[0].strip()
        except Exception:
            pass
    return platform.processor() or "Unknown CPU"


def _get_gpu_model() -> str:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            text=True,
            timeout=5,
        ).strip()
        if out:
            return out.splitlines()[0].strip()
    except Exception:
        pass
    if platform.system() == "Windows":
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
                text=True,
                timeout=5,
            ).strip()
            if out:
                return f"No NVIDIA GPU ({', '.join(line.strip() for line in out.splitlines() if line.strip())})"
        except Exception:
            pass
    return "No NVIDIA GPU detected"


def collect_environment_info() -> dict[str, Any]:
    gpu_ok, gpu_info = is_cudf_gpu_available()
    return {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "os": f"{platform.system()} {platform.release()}",
        "cpu_model": _get_cpu_model(),
        "logical_cores": os.cpu_count() or 0,
        "ram_gb": _get_ram_gb(),
        "gpu_model": _get_gpu_model(),
        "python_version": platform.python_version(),
        "pandas_version": pd.__version__,
        "pyarrow_version": pa.__version__,
        "numpy_version": np.__version__,
        "cudf_available": gpu_ok,
        "cudf_version": gpu_info if gpu_ok else "not_available",
    }


def verify_gap_score_equivalence(
    parquet_path: Path,
    rapids_records: list[dict[str, Any]],
    weights: dict[str, float],
) -> tuple[bool, float]:
    """
    Verify that `compute_dataframe_gap_scores` produces mathematically identical
    Gap Scores to `gap_score.batch_compute_and_rank` on the same aggregated inputs.
    """
    df = pd.read_parquet(parquet_path)
    agg = (
        df.groupby(["theme", "ward_id"], observed=True)
        .agg(submission_count=("submission_id", "count"), mean_urgency=("urgency_score", "mean"))
        .reset_index()
    )
    census_map = get_ward_census_map()
    udise_map = get_ward_udise_map()
    pair_deficit, ward_pop, max_pop = _build_supply_lookup(census_map, udise_map)

    inputs: list[tuple[str, str, GapScoreInput]] = []
    for _, row in agg.iterrows():
        t = str(row["theme"])
        w = str(row["ward_id"])
        u = float(row["mean_urgency"])
        deficit = pair_deficit.get((t, w), round(u, 4))
        pop = ward_pop.get(w, DEFAULT_POPULATION_FALLBACK)
        inputs.append(
            (
                t,
                w,
                GapScoreInput(
                    citizen_volume=int(row["submission_count"]),
                    urgency_signal=u,
                    data_deficit=deficit,
                    population_affected=pop,
                    w1=weights["w1"],
                    w2=weights["w2"],
                    w3=weights["w3"],
                    w4=weights["w4"],
                ),
            )
        )

    ref_ranked = batch_compute_and_rank(inputs, max_population=max_pop)
    ref_map = {(t, w): res.gap_score for t, w, res, _ in ref_ranked}

    max_diff = 0.0
    for r in rapids_records:
        key = (str(r["theme"]), str(r["ward_id"]))
        diff = abs(float(r["gap_score"]) - ref_map[key])
        max_diff = max(max_diff, diff)

    return max_diff < 1e-6, max_diff


def _benchmark_engine_on_file(
    parquet_path: Path,
    engine_name: str,
    df_lib: Any,
    weights: dict[str, float],
    warmup_runs: int,
    repeat_runs: int,
    row_count: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    runs: list[dict[str, Any]] = []
    last_records: list[dict[str, Any]] = []

    for idx in range(warmup_runs + repeat_runs):
        is_warmup = idx < warmup_runs
        t0 = time.perf_counter()
        df = df_lib.read_parquet(str(parquet_path))
        t1 = time.perf_counter()
        records = compute_dataframe_gap_scores(df=df, df_lib=df_lib, weights=weights, limit=None)
        t2 = time.perf_counter()

        load_ms = (t1 - t0) * 1000.0
        compute_ms = (t2 - t1) * 1000.0
        total_ms = (t2 - t0) * 1000.0
        last_records = records

        if not is_warmup:
            runs.append(
                {
                    "rows": row_count,
                    "engine": engine_name,
                    "run_index": idx - warmup_runs + 1,
                    "load_ms": round(load_ms, 3),
                    "compute_ms": round(compute_ms, 3),
                    "total_ms": round(total_ms, 3),
                    "groups_scored": len(records),
                }
            )
    return runs, last_records


def _prepare_scale_parquet(full_table: pa.Table, n_rows: int, tmp_dir: Path) -> Path:
    if n_rows >= full_table.num_rows:
        return DEFAULT_PARQUET
    sub_path = tmp_dir / f"submissions_{n_rows}.parquet"
    pq.write_table(full_table.slice(0, n_rows), sub_path, compression="snappy")
    return sub_path


def run_benchmark(
    scales: list[int],
    warmup_runs: int = 1,
    repeat_runs: int = 5,
) -> None:
    if not DEFAULT_PARQUET.exists():
        print(f"5M dataset not found at {DEFAULT_PARQUET}; generating now...")
        generate_5m_dataset()

    env = collect_environment_info()
    weights = {"w1": 0.30, "w2": 0.20, "w3": 0.35, "w4": 0.15}
    BENCHMARK_DIR.mkdir(parents=True, exist_ok=True)

    full_table = pq.read_table(DEFAULT_PARQUET)
    all_runs: list[dict[str, Any]] = []
    summary_rows: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for n_rows in scales:
            scale_path = _prepare_scale_parquet(full_table, n_rows, tmp_dir)
            print(f"\n=== Benchmarking {n_rows:,} rows ({scale_path.name}) ===")

            cpu_runs, cpu_records = _benchmark_engine_on_file(
                parquet_path=scale_path,
                engine_name="cpu_pandas",
                df_lib=pd,
                weights=weights,
                warmup_runs=warmup_runs,
                repeat_runs=repeat_runs,
                row_count=n_rows,
            )
            all_runs.extend(cpu_runs)

            eq_ok, max_diff = verify_gap_score_equivalence(scale_path, cpu_records, weights)
            cpu_load_med = statistics.median(r["load_ms"] for r in cpu_runs)
            cpu_comp_med = statistics.median(r["compute_ms"] for r in cpu_runs)
            cpu_tot_med = statistics.median(r["total_ms"] for r in cpu_runs)

            print(
                f"CPU (pandas) median -> load={cpu_load_med:.2f}ms | "
                f"compute={cpu_comp_med:.2f}ms | total={cpu_tot_med:.2f}ms | "
                f"equiv_with_gap_score={eq_ok} (max_diff={max_diff:.2e})"
            )

            gpu_load_med: float | str = "PENDING_NVIDIA_GPU"
            gpu_comp_med: float | str = "PENDING_NVIDIA_GPU"
            gpu_tot_med: float | str = "PENDING_NVIDIA_GPU"
            compute_speedup: float | str = "PENDING_NVIDIA_GPU"
            total_speedup: float | str = "PENDING_NVIDIA_GPU"
            gpu_equiv: bool | str = "PENDING_NVIDIA_GPU"

            if env["cudf_available"]:
                import cudf  # type: ignore[import-not-found]

                gpu_runs, gpu_records = _benchmark_engine_on_file(
                    parquet_path=scale_path,
                    engine_name="gpu_cudf",
                    df_lib=cudf,
                    weights=weights,
                    warmup_runs=warmup_runs,
                    repeat_runs=repeat_runs,
                    row_count=n_rows,
                )
                all_runs.extend(gpu_runs)
                gpu_load_med = round(statistics.median(r["load_ms"] for r in gpu_runs), 3)
                gpu_comp_med = round(statistics.median(r["compute_ms"] for r in gpu_runs), 3)
                gpu_tot_med = round(statistics.median(r["total_ms"] for r in gpu_runs), 3)
                compute_speedup = round(cpu_comp_med / float(gpu_comp_med), 2)
                total_speedup = round(cpu_tot_med / float(gpu_tot_med), 2)

                cpu_map = {(r["theme"], r["ward_id"]): r["gap_score"] for r in cpu_records}
                gpu_diff = max(
                    abs(float(r["gap_score"]) - float(cpu_map[(r["theme"], r["ward_id"])]))
                    for r in gpu_records
                )
                gpu_equiv = gpu_diff < 1e-6
                print(
                    f"GPU (cuDF) median   -> load={gpu_load_med:.2f}ms | "
                    f"compute={gpu_comp_med:.2f}ms | total={gpu_tot_med:.2f}ms | "
                    f"speedup_compute={compute_speedup}x | gpu_equiv={gpu_equiv}"
                )
            else:
                print("GPU (cuDF)          -> PENDING (no active NVIDIA GPU / RAPIDS cuDF)")

            summary_rows.append(
                {
                    "rows": n_rows,
                    "warmup_runs": warmup_runs,
                    "timed_runs": repeat_runs,
                    "cpu_load_median_ms": round(cpu_load_med, 3),
                    "cpu_compute_median_ms": round(cpu_comp_med, 3),
                    "cpu_total_median_ms": round(cpu_tot_med, 3),
                    "gpu_load_median_ms": gpu_load_med,
                    "gpu_compute_median_ms": gpu_comp_med,
                    "gpu_total_median_ms": gpu_tot_med,
                    "compute_speedup": compute_speedup,
                    "total_speedup": total_speedup,
                    "cpu_gap_score_equiv": eq_ok,
                    "cpu_gpu_equiv": gpu_equiv,
                    **env,
                }
            )

    runs_csv = BENCHMARK_DIR / "rapids_benchmark_runs.csv"
    with open(runs_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_runs[0].keys()))
        writer.writeheader()
        writer.writerows(all_runs)

    summary_csv = BENCHMARK_DIR / "rapids_benchmark_summary.csv"
    with open(summary_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader()
        writer.writerows(summary_rows)

    print(f"\nSaved per-run CSV: {runs_csv}")
    print(f"Saved summary CSV: {summary_csv}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark CPU pandas vs GPU cuDF Gap Score.")
    parser.add_argument(
        "--scales",
        type=int,
        nargs="+",
        default=[100_000, 500_000, 1_000_000, 5_000_000],
        help="Row counts to benchmark.",
    )
    parser.add_argument("--warmup", type=int, default=1, help="Number of warm-up runs.")
    parser.add_argument("--repeats", type=int, default=5, help="Number of timed runs.")
    args = parser.parse_args()
    run_benchmark(scales=args.scales, warmup_runs=args.warmup, repeat_runs=args.repeats)


if __name__ == "__main__":
    main()
