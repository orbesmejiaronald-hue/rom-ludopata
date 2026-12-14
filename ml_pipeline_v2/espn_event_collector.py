"""
Colector paralelo de eventos granulares desde la API pública de ESPN.
Módulo independiente en ml_pipeline_v2/ — NO modifica el núcleo Dixon-Coles.
"""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_JSONL = DATA_DIR / "espn_granular_events.jsonl"

DEFAULT_LEAGUES = {
    "eng.1": "E0",
    "esp.1": "SP1",
    "ita.1": "I1",
    "ger.1": "D1",
    "fra.1": "F1",
    "por.1": "P1",
    "ned.1": "N1",
    "mex.1": "MEX",
}

STAT_KEYS = [
    "foulsCommitted",
    "yellowCards",
    "redCards",
    "offsides",
    "wonCorners",
    "saves",
    "possessionPct",
    "totalShots",
    "shotsOnTarget",
    "shotPct",
    "accuratePasses",
    "totalPasses",
    "passPct",
    "accurateCrosses",
    "totalCrosses",
    "crossPct",
    "totalLongBalls",
    "accurateLongBalls",
    "blockedShots",
    "effectiveTackles",
    "totalTackles",
    "tacklePct",
    "interceptions",
    "effectiveClearance",
    "totalClearance",
]


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(str(val).replace("%", "").strip())
    except (ValueError, TypeError):
        return default


def fetch_league_calendar(
    league_slug: str, session: requests.Session, anchor_date: str | None = None
) -> list[str]:
    """Obtiene fechas únicas YYYYMMDD del calendario de la temporada en ESPN."""
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league_slug}/scoreboard"
    if anchor_date:
        url += f"?dates={anchor_date}"
    resp = session.get(url, timeout=12)
    resp.raise_for_status()
    data = resp.json()
    leagues = data.get("leagues") or []
    if not leagues:
        return []
    cal = leagues[0].get("calendar") or []
    dates: list[str] = []
    seen: set[str] = set()
    now_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    for item in cal:
        # Formato esperado: '2026-08-21T07:00Z'
        if isinstance(item, str) and len(item) >= 10:
            ymd = item[:10].replace("-", "")
            if ymd <= now_str and ymd not in seen:
                seen.add(ymd)
                dates.append(ymd)
    return sorted(dates)


def fetch_completed_events_for_date(
    league_slug: str, ymd: str, session: requests.Session
) -> list[dict[str, str]]:
    """Lista eventos finalizados para una fecha YYYYMMDD y liga."""
    url = (
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league_slug}/scoreboard"
        f"?dates={ymd}"
    )
    resp = session.get(url, timeout=12)
    if resp.status_code != 200:
        return []
    data = resp.json()
    out: list[dict[str, str]] = []
    for ev in data.get("events") or []:
        status_type = (ev.get("status") or {}).get("type") or {}
        if not status_type.get("completed"):
            continue
        eid = str(ev.get("id") or "").strip()
        if not eid:
            continue
        date_iso = str(ev.get("date") or "")[:10]
        out.append({"event_id": eid, "date": date_iso, "league_slug": league_slug})
    return out


def _extract_team_stats(team_box: dict[str, Any]) -> dict[str, float]:
    stats_map: dict[str, float] = {}
    for item in team_box.get("statistics") or []:
        name = item.get("name")
        if name in STAT_KEYS:
            stats_map[name] = _safe_float(item.get("displayValue"), 0.0)
    return stats_map


def fetch_event_granular_summary(
    league_slug: str, div_code: str, event_id: str, session: requests.Session
) -> dict[str, Any] | None:
    """Descarga y valida el summary granular (boxscore + árbitro + keyEvents) de un partido."""
    url = (
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league_slug}/summary"
        f"?event={event_id}"
    )
    resp = session.get(url, timeout=12)
    if resp.status_code != 200:
        return None
    data = resp.json()

    header = data.get("header") or {}
    comps = header.get("competitions") or []
    if not comps:
        return None
    comp = comps[0]
    competitors = comp.get("competitors") or []
    if len(competitors) != 2:
        return None

    home_comp = next((c for c in competitors if c.get("homeAway") == "home"), None)
    away_comp = next((c for c in competitors if c.get("homeAway") == "away"), None)
    if not home_comp or not away_comp:
        return None

    home_team = (home_comp.get("team") or {}).get("displayName", "").strip()
    away_team = (away_comp.get("team") or {}).get("displayName", "").strip()
    if not home_team or not away_team:
        return None

    home_goals = int(_safe_float(home_comp.get("score"), -1))
    away_goals = int(_safe_float(away_comp.get("score"), -1))
    if home_goals < 0 or away_goals < 0:
        return None

    date_iso = str(comp.get("date") or header.get("competitions", [{}])[0].get("date") or "")[:10]
    if not date_iso:
        return None

    # Boxscore por equipo
    box_teams = (data.get("boxscore") or {}).get("teams") or []
    home_stats: dict[str, float] = {}
    away_stats: dict[str, float] = {}
    for tb in box_teams:
        tid = str((tb.get("team") or {}).get("id") or "")
        if tid == str((home_comp.get("team") or {}).get("id") or ""):
            home_stats = _extract_team_stats(tb)
        elif tid == str((away_comp.get("team") or {}).get("id") or ""):
            away_stats = _extract_team_stats(tb)

    if not home_stats or not away_stats:
        return None

    # Árbitro principal
    officials = (data.get("gameInfo") or {}).get("officials") or []
    referee = ""
    if officials:
        referee = str(officials[0].get("displayName") or "").strip()

    # Conteo de eventos clave (tarjetas y goles por mitad si están disponibles)
    key_events = data.get("keyEvents") or []
    first_half_cards = 0
    second_half_cards = 0
    for ke in key_events:
        etype = str((ke.get("type") or {}).get("text") or "").lower()
        if "card" in etype:
            clock = _safe_float(((ke.get("clock") or {}).get("value")), 0.0)
            if clock <= 2700:  # 45 min en segundos
                first_half_cards += 1
            else:
                second_half_cards += 1

    return {
        "event_id": event_id,
        "league_slug": league_slug,
        "div": div_code,
        "date": date_iso,
        "home": home_team,
        "away": away_team,
        "home_goals": home_goals,
        "away_goals": away_goals,
        "referee": referee,
        "home_stats": home_stats,
        "away_stats": away_stats,
        "key_events_count": len(key_events),
        "first_half_cards": first_half_cards,
        "second_half_cards": second_half_cards,
    }


def load_existing_event_ids(jsonl_path: Path = OUTPUT_JSONL) -> set[str]:
    if not jsonl_path.exists():
        return set()
    ids: set[str] = set()
    with jsonl_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                eid = str(rec.get("event_id") or "")
                if eid:
                    ids.add(eid)
            except json.JSONDecodeError:
                continue
    return ids


def collect_granular_events(
    leagues: dict[str, str] | None = None,
    max_dates_per_league: int = 35,
    max_workers: int = 8,
    jsonl_path: Path = OUTPUT_JSONL,
) -> dict[str, Any]:
    """
    Recolecta eventos granulares en paralelo sin duplicar registros existentes.
    Devuelve métricas de auditoría de recolección.
    """
    t0 = time.time()
    leagues = leagues or DEFAULT_LEAGUES
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    seen_ids = load_existing_event_ids(jsonl_path)

    session = requests.Session()
    session.headers.update({"User-Agent": "ROMSport-Collector/2.0"})

    candidate_events: list[tuple[str, str, str]] = []
    seen_candidates: set[str] = set()
    errors: list[str] = []

    for slug, div_code in leagues.items():
        try:
            dates = fetch_league_calendar(slug, session)
            # Tomar las fechas más recientes completadas hasta max_dates_per_league
            target_dates = dates[-max_dates_per_league:] if max_dates_per_league > 0 else dates
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {
                    pool.submit(fetch_completed_events_for_date, slug, ymd, session): ymd
                    for ymd in target_dates
                }
                for fut in as_completed(futs):
                    try:
                        for ev in fut.result():
                            eid = ev["event_id"]
                            if eid not in seen_ids and eid not in seen_candidates:
                                seen_candidates.add(eid)
                                candidate_events.append((slug, div_code, eid))
                    except Exception as exc:
                        errors.append(f"date_err:{slug}:{exc}")
        except Exception as exc:
            errors.append(f"cal_err:{slug}:{exc}")

    saved = 0
    skipped_invalid = 0
    if candidate_events:
        with jsonl_path.open("a", encoding="utf-8") as f_out:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {
                    pool.submit(fetch_event_granular_summary, slug, div_code, eid, session): eid
                    for slug, div_code, eid in candidate_events
                }
                for fut in as_completed(futs):
                    try:
                        rec = fut.result()
                        if rec is None:
                            skipped_invalid += 1
                            continue
                        f_out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        saved += 1
                    except Exception as exc:
                        errors.append(f"sum_err:{exc}")

    return {
        "existing_before": len(seen_ids),
        "new_candidates": len(candidate_events),
        "saved": saved,
        "skipped_invalid": skipped_invalid,
        "total_now": len(seen_ids) + saved,
        "errors_count": len(errors),
        "sample_errors": errors[:5],
        "elapsed_sec": round(time.time() - t0, 2),
        "output_path": str(jsonl_path),
    }


if __name__ == "__main__":
    summary = collect_granular_events(max_dates_per_league=30, max_workers=8)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
