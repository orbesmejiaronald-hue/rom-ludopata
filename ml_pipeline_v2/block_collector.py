"""
Colector por 10 bloques cronológicos (de lo más reciente hacia atrás)
para ampliar el histórico granular de ESPN sin duplicados ni pérdida de progreso.
"""

from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

from espn_event_collector import (
    DEFAULT_LEAGUES,
    OUTPUT_JSONL,
    fetch_completed_events_for_date,
    fetch_event_granular_summary,
    fetch_league_calendar,
    load_existing_event_ids,
)

BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "reports"
CHECKPOINT_PATH = REPORTS_DIR / "blocks_checkpoint.json"

TOP4_LEAGUES = {k: DEFAULT_LEAGUES[k] for k in ("eng.1", "esp.1", "ita.1", "ger.1")}
OTHER4_LEAGUES = {k: DEFAULT_LEAGUES[k] for k in ("fra.1", "por.1", "ned.1", "mex.1")}

BLOCKS: list[dict[str, Any]] = [
    {
        "block_id": 1,
        "label": "Temporada 2026-27 (Completa hasta hoy, 8 ligas)",
        "anchor_date": None,
        "date_min": "20260701",
        "date_max": "20261231",
        "leagues": DEFAULT_LEAGUES,
    },
    {
        "block_id": 2,
        "label": "Temporada 2025-26 H2 (Ene-Jun 2026, Top 4 ligas)",
        "anchor_date": "20251001",
        "date_min": "20260101",
        "date_max": "20260630",
        "leagues": TOP4_LEAGUES,
    },
    {
        "block_id": 3,
        "label": "Temporada 2025-26 H2 (Ene-Jun 2026, Fra/Por/Ned/Mex)",
        "anchor_date": "20251001",
        "date_min": "20260101",
        "date_max": "20260630",
        "leagues": OTHER4_LEAGUES,
    },
    {
        "block_id": 4,
        "label": "Temporada 2025-26 H1 (Jul-Dic 2025, Top 4 ligas)",
        "anchor_date": "20251001",
        "date_min": "20250701",
        "date_max": "20251231",
        "leagues": TOP4_LEAGUES,
    },
    {
        "block_id": 5,
        "label": "Temporada 2025-26 H1 (Jul-Dic 2025, Fra/Por/Ned/Mex)",
        "anchor_date": "20251001",
        "date_min": "20250701",
        "date_max": "20251231",
        "leagues": OTHER4_LEAGUES,
    },
    {
        "block_id": 6,
        "label": "Temporada 2024-25 H2 (Ene-Jun 2025, Top 4 ligas)",
        "anchor_date": "20241001",
        "date_min": "20250101",
        "date_max": "20250630",
        "leagues": TOP4_LEAGUES,
    },
    {
        "block_id": 7,
        "label": "Temporada 2024-25 H2 (Ene-Jun 2025, Fra/Por/Ned/Mex)",
        "anchor_date": "20241001",
        "date_min": "20250101",
        "date_max": "20250630",
        "leagues": OTHER4_LEAGUES,
    },
    {
        "block_id": 8,
        "label": "Temporada 2024-25 H1 (Jul-Dic 2024, Top 4 ligas)",
        "anchor_date": "20241001",
        "date_min": "20240701",
        "date_max": "20241231",
        "leagues": TOP4_LEAGUES,
    },
    {
        "block_id": 9,
        "label": "Temporada 2024-25 H1 (Jul-Dic 2024, Fra/Por/Ned/Mex)",
        "anchor_date": "20241001",
        "date_min": "20240701",
        "date_max": "20241231",
        "leagues": OTHER4_LEAGUES,
    },
    {
        "block_id": 10,
        "label": "Temporada 2023-24 H2 (Ene-Jun 2024, Top 4 ligas)",
        "anchor_date": "20231001",
        "date_min": "20240101",
        "date_max": "20240630",
        "leagues": TOP4_LEAGUES,
    },
]


def run_block(
    block: dict[str, Any],
    seen_ids: set[str],
    session: requests.Session,
    max_workers: int = 2,
    request_delay: float = 0.35,
    jsonl_path: Path = OUTPUT_JSONL,
) -> dict[str, Any]:
    t0 = time.time()
    dmin = block["date_min"]
    dmax = block["date_max"]
    anchor = block["anchor_date"]
    leagues: dict[str, str] = block["leagues"]

    candidates: list[tuple[str, str, str]] = []
    seen_cand: set[str] = set()
    errors: list[str] = []
    rate_limited = False

    for slug, div_code in leagues.items():
        if rate_limited:
            break
        try:
            time.sleep(request_delay)
            dates = fetch_league_calendar(slug, session, anchor_date=anchor)
            target_dates = [d for d in dates if dmin <= d <= dmax]
            if not target_dates:
                continue
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {
                    pool.submit(fetch_completed_events_for_date, slug, ymd, session): ymd
                    for ymd in target_dates
                }
                for fut in as_completed(futs):
                    try:
                        for ev in fut.result():
                            eid = ev["event_id"]
                            if eid not in seen_ids and eid not in seen_cand:
                                seen_cand.add(eid)
                                candidates.append((slug, div_code, eid))
                    except Exception as exc:
                        if "403" in str(exc) or "429" in str(exc):
                            rate_limited = True
                        errors.append(f"date_err:{slug}:{exc}")
        except Exception as exc:
            if "403" in str(exc) or "429" in str(exc):
                rate_limited = True
            errors.append(f"cal_err:{slug}:{exc}")

    saved = 0
    skipped = 0
    if candidates and not rate_limited:
        jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        with jsonl_path.open("a", encoding="utf-8") as f_out:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {
                    pool.submit(fetch_event_granular_summary, slug, div_code, eid, session): eid
                    for slug, div_code, eid in candidates
                }
                for fut in as_completed(futs):
                    try:
                        time.sleep(request_delay)
                        rec = fut.result()
                        if rec is None:
                            skipped += 1
                            continue
                        f_out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        seen_ids.add(rec["event_id"])
                        saved += 1
                    except Exception as exc:
                        if "403" in str(exc) or "429" in str(exc):
                            rate_limited = True
                        errors.append(f"sum_err:{exc}")

    return {
        "block_id": block["block_id"],
        "label": block["label"],
        "new_candidates": len(candidates),
        "saved": saved,
        "skipped_invalid": skipped,
        "total_events_now": len(seen_ids),
        "rate_limited": rate_limited,
        "errors_count": len(errors),
        "elapsed_sec": round(time.time() - t0, 2),
    }


def run_blocks(start_block: int = 1, end_block: int = 10, max_workers: int = 2) -> list[dict[str, Any]]:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    seen_ids = load_existing_event_ids(OUTPUT_JSONL)

    checkpoint: dict[str, Any] = {"blocks": {}}
    if CHECKPOINT_PATH.exists():
        try:
            checkpoint = json.loads(CHECKPOINT_PATH.read_text(encoding="utf-8"))
        except Exception:
            checkpoint = {"blocks": {}}

    session = requests.Session()
    session.headers.update({"User-Agent": "ROMSport-BlockCollector/2.0"})

    results: list[dict[str, Any]] = []
    for blk in BLOCKS:
        bid = blk["block_id"]
        if not (start_block <= bid <= end_block):
            continue
        res = run_block(blk, seen_ids, session, max_workers=max_workers)
        results.append(res)
        checkpoint.setdefault("blocks", {})[str(bid)] = res
        checkpoint["total_unique_events"] = len(seen_ids)
        CHECKPOINT_PATH.write_text(json.dumps(checkpoint, indent=2, ensure_ascii=False), encoding="utf-8")
        print(
            f"[Bloque {bid}/10] {res['label']} -> +{res['saved']} guardados "
            f"(total={res['total_events_now']}, errores={res['errors_count']}, {res['elapsed_sec']}s)",
            flush=True,
        )
        if res.get("rate_limited"):
            print("Rate limit (HTTP 403/429) detectado en ESPN; deteniendo lote para respetar enfriamiento.", flush=True)
            break
    return results


if __name__ == "__main__":
    s_b = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    e_b = int(sys.argv[2]) if len(sys.argv) > 2 else 10
    run_blocks(s_b, e_b, max_workers=2)
