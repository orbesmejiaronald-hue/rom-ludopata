"""
Colector de enriquecimiento histórico desde CSV públicos de football-data.co.uk.
Extrae faltas cometidas (HF/AF) y árbitro (Referee) sin restricciones de tasa,
guardando en ml_pipeline_v2/data/csv_enrichment.jsonl.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dixon_coles import DixonColesModel  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent / "data"
OUTPUT_JSONL = DATA_DIR / "csv_enrichment.jsonl"

SEASONS = ["2021", "2122", "2223", "2324", "2425", "2526", "2627"]
DIVS = [
    "E0", "E1", "E2", "E3", "SC0",
    "D1", "D2", "I1", "I2", "SP1", "SP2",
    "F1", "F2", "N1", "B1", "P1", "T1", "G1",
]

_NORM = DixonColesModel()


def _parse_csv_date(raw: str) -> str | None:
    raw = (raw or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _safe_float(val: Any) -> float | None:
    if val is None or str(val).strip() == "":
        return None
    try:
        return float(str(val).strip())
    except ValueError:
        return None


def _fetch_one_csv(season: str, div: str) -> list[dict[str, Any]]:
    urls = [
        f"https://www.football-data.co.uk/mmz4281/{season}/{div}.csv",
        f"https://www.football-data.co.uk/mmz49a1/{season}/{div}.csv",
    ]
    text = None
    for url in urls:
        try:
            r = requests.get(url, timeout=12)
            if r.status_code == 200 and "HomeTeam" in r.text[:500]:
                text = r.text
                break
        except requests.RequestException:
            continue
    if not text:
        return []

    records: list[dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    for row in reader:
        d_iso = _parse_csv_date(row.get("Date", ""))
        h_raw = (row.get("HomeTeam") or "").strip()
        a_raw = (row.get("AwayTeam") or "").strip()
        if not (d_iso and h_raw and a_raw):
            continue
        hf = _safe_float(row.get("HF"))
        af = _safe_float(row.get("AF"))
        ref = (row.get("Referee") or "").strip()
        hc = _safe_float(row.get("HC"))
        ac = _safe_float(row.get("AC"))
        hy = _safe_float(row.get("HY"))
        ay = _safe_float(row.get("AY"))
        hr = _safe_float(row.get("HR")) or 0.0
        ar = _safe_float(row.get("AR")) or 0.0
        if hf is None and af is None and not ref and hc is None:
            continue
        records.append(
            {
                "div": div,
                "season": season,
                "date": d_iso,
                "home_norm": _NORM.normalize_team(h_raw),
                "away_norm": _NORM.normalize_team(a_raw),
                "home_corners": hc,
                "away_corners": ac,
                "home_yellows": hy,
                "away_yellows": ay,
                "home_reds": hr,
                "away_reds": ar,
                "home_shots": _safe_float(row.get("HS")),
                "away_shots": _safe_float(row.get("AS")),
                "home_sot": _safe_float(row.get("HST")),
                "away_sot": _safe_float(row.get("AST")),
                "b365_home": _safe_float(row.get("B365H")),
                "b365_draw": _safe_float(row.get("B365D")),
                "b365_away": _safe_float(row.get("B365A")),
                "home_fouls": hf,
                "away_fouls": af,
                "referee": ref,
            }
        )
    return records


def collect_csv_enrichment(
    seasons: list[str] | None = None,
    divs: list[str] | None = None,
    output_path: Path = OUTPUT_JSONL,
    max_workers: int = 8,
) -> dict[str, Any]:
    t0 = time.time()
    seasons = seasons or SEASONS
    divs = divs or DIVS
    output_path.parent.mkdir(parents=True, exist_ok=True)

    tasks = [(s, d) for s in seasons for d in divs]
    all_records: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    files_ok = 0

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(_fetch_one_csv, s, d): (s, d) for s, d in tasks}
        for fut in as_completed(futs):
            recs = fut.result()
            if recs:
                files_ok += 1
            for rec in recs:
                key = (rec["div"], rec["date"], rec["home_norm"], rec["away_norm"])
                all_records[key] = rec

    ordered = sorted(all_records.values(), key=lambda r: (r["date"], r["div"], r["home_norm"]))
    with output_path.open("w", encoding="utf-8") as f:
        for rec in ordered:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    with_fouls = sum(1 for r in ordered if r["home_fouls"] is not None and r["away_fouls"] is not None)
    with_ref = sum(1 for r in ordered if r["referee"])

    return {
        "csv_files_ok": files_ok,
        "csv_files_total": len(tasks),
        "unique_matches": len(ordered),
        "with_fouls": with_fouls,
        "with_referee": with_ref,
        "elapsed_sec": round(time.time() - t0, 2),
        "output_path": str(output_path),
    }


if __name__ == "__main__":
    summary = collect_csv_enrichment()
    print(json.dumps(summary, indent=2, ensure_ascii=False))
