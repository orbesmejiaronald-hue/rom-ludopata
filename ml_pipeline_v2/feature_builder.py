"""
Constructor de características temporales sin fuga de datos (Zero-Leakage Walk-Forward)
para Córners y Tarjetas, combinando:
1. Histórico completo de partidos (historical_results.json)
2. Eventos granulares de ESPN (espn_granular_events.jsonl): centros, tiros bloqueados,
   posesión, faltas cometidas, entradas, despejes y árbitro.
3. Baseline de SecondaryPoissonModel (solo lectura de dixon_coles.py).
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dixon_coles import DixonColesModel, SecondaryPoissonModel, power_devig  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_HIST_PATH = ROOT_DIR / "historical_results.json"
DEFAULT_ESPN_PATH = DATA_DIR / "espn_granular_events.jsonl"
DEFAULT_CSV_ENRICH_PATH = DATA_DIR / "csv_enrichment.jsonl"

_NORM = DixonColesModel()


def norm_team(name: str) -> str:
    return _NORM.normalize_team(name or "")


def _parse_date(date_str: str) -> datetime:
    return datetime.strptime(date_str[:10], "%Y-%m-%d")


def load_espn_index(espn_path: Path = DEFAULT_ESPN_PATH) -> tuple[dict[tuple[str, str, str, str], dict], list[dict]]:
    """Carga eventos granulares de ESPN y construye índice por (div, date, home_norm, away_norm)."""
    if not espn_path.exists():
        return {}, []
    idx: dict[tuple[str, str, str, str], dict] = {}
    records: list[dict] = []
    with espn_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            div = str(rec.get("div") or "")
            d_str = str(rec.get("date") or "")[:10]
            h_n = norm_team(rec.get("home", ""))
            a_n = norm_team(rec.get("away", ""))
            if not (div and d_str and h_n and a_n):
                continue
            records.append(rec)
            # Indexar fecha exacta y +-1 día por diferencias de zona horaria UTC vs local
            dt = _parse_date(d_str)
            for delta in (0, -1, 1):
                d_alt = (dt + timedelta(days=delta)).strftime("%Y-%m-%d")
                idx[(div, d_alt, h_n, a_n)] = rec
    return idx, records


def load_csv_enrichment_index(csv_path: Path = DEFAULT_CSV_ENRICH_PATH) -> dict[tuple[str, str, str, str], dict]:
    """Carga enriquecimiento histórico de football-data.co.uk (faltas HF/AF y árbitro)."""
    if not csv_path.exists():
        return {}
    idx: dict[tuple[str, str, str, str], dict] = {}
    with csv_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            div = str(rec.get("div") or "")
            d_str = str(rec.get("date") or "")[:10]
            h_n = str(rec.get("home_norm") or "")
            a_n = str(rec.get("away_norm") or "")
            if div and d_str and h_n and a_n:
                idx[(div, d_str, h_n, a_n)] = rec
    return idx


def _safe_num(val: Any, default: float = np.nan) -> float:
    if val is None:
        return default
    try:
        v = float(val)
        return v if math.isfinite(v) else default
    except (ValueError, TypeError):
        return default


def _mean_last(dq: deque[float], k: int, fallback: float) -> float:
    if not dq:
        return fallback
    vals = list(dq)[-k:]
    valid = [v for v in vals if math.isfinite(v)]
    return float(sum(valid) / len(valid)) if valid else fallback


def _ema_last(dq: deque[float], alpha: float, fallback: float) -> float:
    if not dq:
        return fallback
    val = None
    for x in dq:
        if not math.isfinite(x):
            continue
        val = x if val is None else (alpha * x + (1.0 - alpha) * val)
    return float(val) if val is not None else fallback


class TeamRollingState:
    """Mantiene colas históricas estrictamente previas al día actual."""

    def __init__(self, maxlen: int = 20):
        self.corners_for: deque[float] = deque(maxlen=maxlen)
        self.corners_against: deque[float] = deque(maxlen=maxlen)
        self.home_corners_for: deque[float] = deque(maxlen=maxlen)
        self.away_corners_for: deque[float] = deque(maxlen=maxlen)

        self.cards_for: deque[float] = deque(maxlen=maxlen)
        self.cards_against: deque[float] = deque(maxlen=maxlen)
        self.home_cards_for: deque[float] = deque(maxlen=maxlen)
        self.away_cards_for: deque[float] = deque(maxlen=maxlen)

        self.shots_for: deque[float] = deque(maxlen=maxlen)
        self.shots_against: deque[float] = deque(maxlen=maxlen)
        self.sot_for: deque[float] = deque(maxlen=maxlen)
        self.sot_against: deque[float] = deque(maxlen=maxlen)

        # Métricas granulares ESPN
        self.crosses_for: deque[float] = deque(maxlen=maxlen)
        self.acc_crosses_for: deque[float] = deque(maxlen=maxlen)
        self.blocked_shots_for: deque[float] = deque(maxlen=maxlen)
        self.possession_pct: deque[float] = deque(maxlen=maxlen)
        self.fouls_committed: deque[float] = deque(maxlen=maxlen)
        self.fouls_drawn: deque[float] = deque(maxlen=maxlen)
        self.tackles: deque[float] = deque(maxlen=maxlen)
        self.interceptions: deque[float] = deque(maxlen=maxlen)
        self.clearances: deque[float] = deque(maxlen=maxlen)


def build_walkforward_dataset(
    hist_path: Path = DEFAULT_HIST_PATH,
    espn_path: Path = DEFAULT_ESPN_PATH,
    csv_enrich_path: Path = DEFAULT_CSV_ENRICH_PATH,
    min_team_matches: int = 5,
    refit_interval_days: int = 30,
) -> dict[str, Any]:
    """
    Construye matriz de features X y targets (total_corners, total_cards) en estricto
    orden cronológico agrupado por fecha (cero fuga intra-día y cero fuga futura).
    Incluye predicción baseline walk-forward de SecondaryPoissonModel por liga.
    """
    with hist_path.open("r", encoding="utf-8") as f:
        raw_hist = json.load(f)

    # Auditar ligas con valores sintéticos constantes (ej. siempre 5-4 córners o 2-2 amarillas)
    div_corner_pairs: dict[str, set[tuple[Any, Any]]] = defaultdict(set)
    div_card_pairs: dict[str, set[tuple[Any, Any]]] = defaultdict(set)
    for m in raw_hist:
        d = str(m.get("div") or "")
        if d:
            div_corner_pairs[d].add((m.get("home_corners"), m.get("away_corners")))
            div_card_pairs[d].add((m.get("home_yellows"), m.get("away_yellows")))
    valid_hist_divs = {
        d for d in div_corner_pairs
        if len(div_corner_pairs[d]) > 5 and len(div_card_pairs[d]) > 5
    }

    espn_idx, espn_records = load_espn_index(espn_path)
    csv_idx = load_csv_enrichment_index(csv_enrich_path)

    # Normalizar y unir registros históricos + eventos ESPN que no estén en historical_results
    merged: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str, str]] = set()
    espn_matched_count = 0
    csv_matched_count = 0

    for m in raw_hist:
        div = str(m.get("div") or "")
        if div not in valid_hist_divs:
            continue
        d_str = str(m.get("date") or "")[:10]
        h_raw = str(m.get("home") or "")
        a_raw = str(m.get("away") or "")
        h_n = norm_team(h_raw)
        a_n = norm_team(a_raw)
        if not (div and d_str and h_n and a_n):
            continue

        hc = _safe_num(m.get("home_corners"))
        ac = _safe_num(m.get("away_corners"))
        hy = _safe_num(m.get("home_yellows"))
        ay = _safe_num(m.get("away_yellows"))
        hr = _safe_num(m.get("home_reds"), 0.0)
        ar = _safe_num(m.get("away_reds"), 0.0)
        if not (math.isfinite(hc) and math.isfinite(ac) and math.isfinite(hy) and math.isfinite(ay)):
            continue

        espn_rec = espn_idx.get((div, d_str, h_n, a_n))
        if espn_rec is not None:
            espn_matched_count += 1
        csv_rec = csv_idx.get((div, d_str, h_n, a_n))
        if csv_rec is not None:
            csv_matched_count += 1

        ref_name = ""
        if espn_rec and espn_rec.get("referee"):
            ref_name = str(espn_rec.get("referee")).strip()
        elif csv_rec and csv_rec.get("referee"):
            ref_name = str(csv_rec.get("referee")).strip()

        row = {
            "div": div,
            "date": d_str,
            "dt": _parse_date(d_str),
            "home_norm": h_n,
            "away_norm": a_n,
            "home_corners": hc,
            "away_corners": ac,
            "home_cards": hy + hr,
            "away_cards": ay + ar,
            "home_shots": _safe_num(m.get("home_shots")),
            "away_shots": _safe_num(m.get("away_shots")),
            "home_sot": _safe_num(m.get("home_shots_target")),
            "away_sot": _safe_num(m.get("away_shots_target")),
            "b365_home": _safe_num(m.get("b365_home")),
            "b365_draw": _safe_num(m.get("b365_draw")),
            "b365_away": _safe_num(m.get("b365_away")),
            "referee": ref_name,
            "csv_rec": csv_rec,
            "espn": espn_rec,
        }
        merged.append(row)
        seen_keys.add((div, d_str, h_n, a_n))

    # Añadir partidos nuevos de ESPN que aún no estén en historical_results.json
    espn_added_count = 0
    for rec in espn_records:
        div = str(rec.get("div") or "")
        d_str = str(rec.get("date") or "")[:10]
        h_n = norm_team(rec.get("home", ""))
        a_n = norm_team(rec.get("away", ""))
        if not (div and d_str and h_n and a_n):
            continue
        dt = _parse_date(d_str)
        already = any(
            ((div, (dt + timedelta(days=d)).strftime("%Y-%m-%d"), h_n, a_n) in seen_keys)
            for d in (0, -1, 1)
        )
        if already:
            continue
        hs = rec.get("home_stats") or {}
        as_ = rec.get("away_stats") or {}
        hc = _safe_num(hs.get("wonCorners"))
        ac = _safe_num(as_.get("wonCorners"))
        h_cards = _safe_num(hs.get("yellowCards"), 0.0) + _safe_num(hs.get("redCards"), 0.0)
        a_cards = _safe_num(as_.get("yellowCards"), 0.0) + _safe_num(as_.get("redCards"), 0.0)
        if not (math.isfinite(hc) and math.isfinite(ac)):
            continue
        merged.append(
            {
                "div": div,
                "date": d_str,
                "dt": dt,
                "home_norm": h_n,
                "away_norm": a_n,
                "home_corners": hc,
                "away_corners": ac,
                "home_cards": h_cards,
                "away_cards": a_cards,
                "home_shots": _safe_num(hs.get("totalShots")),
                "away_shots": _safe_num(as_.get("totalShots")),
                "home_sot": _safe_num(hs.get("shotsOnTarget")),
                "away_sot": _safe_num(as_.get("shotsOnTarget")),
                "b365_home": np.nan,
                "b365_draw": np.nan,
                "b365_away": np.nan,
                "referee": str(rec.get("referee") or "").strip(),
                "csv_rec": None,
                "espn": rec,
            }
        )
        seen_keys.add((div, d_str, h_n, a_n))
        espn_added_count += 1

    # Añadir temporadas históricas extra (ej. 2020-2023) desde csv_enrichment.jsonl
    csv_added_count = 0
    for (div, d_str, h_n, a_n), rec in csv_idx.items():
        if (div, d_str, h_n, a_n) in seen_keys:
            continue
        hc = _safe_num(rec.get("home_corners"))
        ac = _safe_num(rec.get("away_corners"))
        hy = _safe_num(rec.get("home_yellows"))
        ay = _safe_num(rec.get("away_yellows"))
        hr = _safe_num(rec.get("home_reds"), 0.0)
        ar = _safe_num(rec.get("away_reds"), 0.0)
        if not (math.isfinite(hc) and math.isfinite(ac) and math.isfinite(hy) and math.isfinite(ay)):
            continue
        merged.append(
            {
                "div": div,
                "date": d_str,
                "dt": _parse_date(d_str),
                "home_norm": h_n,
                "away_norm": a_n,
                "home_corners": hc,
                "away_corners": ac,
                "home_cards": hy + hr,
                "away_cards": ay + ar,
                "home_shots": _safe_num(rec.get("home_shots")),
                "away_shots": _safe_num(rec.get("away_shots")),
                "home_sot": _safe_num(rec.get("home_sot")),
                "away_sot": _safe_num(rec.get("away_sot")),
                "b365_home": _safe_num(rec.get("b365_home")),
                "b365_draw": _safe_num(rec.get("b365_draw")),
                "b365_away": _safe_num(rec.get("b365_away")),
                "referee": str(rec.get("referee") or "").strip(),
                "csv_rec": rec,
                "espn": None,
            }
        )
        seen_keys.add((div, d_str, h_n, a_n))
        csv_added_count += 1

    # Orden estrictamente cronológico
    merged.sort(key=lambda r: (r["date"], r["div"], r["home_norm"], r["away_norm"]))

    team_states: dict[tuple[str, str], TeamRollingState] = defaultdict(TeamRollingState)
    ref_cards_hist: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=30))
    league_corners_hist: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=400))
    league_cards_hist: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=400))

    # Estado para SecondaryPoissonModel walk-forward por liga
    league_past_corners_rows: dict[str, list[tuple[str, str, float, float, datetime]]] = defaultdict(list)
    league_past_cards_rows: dict[str, list[tuple[str, str, float, float, datetime]]] = defaultdict(list)
    league_last_refit: dict[str, datetime] = {}
    league_poisson_corners: dict[str, SecondaryPoissonModel] = {}
    league_poisson_cards: dict[str, SecondaryPoissonModel] = {}

    feature_rows: list[list[float]] = []
    meta_rows: list[dict[str, Any]] = []
    y_corners_list: list[float] = []
    y_cards_list: list[float] = []
    base_poisson_corners: list[float] = []
    base_poisson_cards: list[float] = []

    # Agrupar por fecha exacta para evitar fuga intra-día
    i = 0
    n_total = len(merged)
    while i < n_total:
        cur_date = merged[i]["date"]
        cur_dt = merged[i]["dt"]
        j = i
        while j < n_total and merged[j]["date"] == cur_date:
            j += 1
        day_batch = merged[i:j]

        # Reentrenar SecondaryPoissonModel periódicamente solo con partidos < cur_dt
        divs_today = {m["div"] for m in day_batch}
        for div in divs_today:
            last_ref = league_last_refit.get(div)
            past_c = league_past_corners_rows[div]
            if len(past_c) >= 60 and (last_ref is None or (cur_dt - last_ref).days >= refit_interval_days):
                mc = SecondaryPoissonModel(phi=0.0019, l2_reg=5.0)
                rows_c = [(h, a, hc, ac, float((cur_dt - dt0).days)) for (h, a, hc, ac, dt0) in past_c[-900:]]
                mc.fit(rows_c)
                league_poisson_corners[div] = mc

                mk = SecondaryPoissonModel(phi=0.0019, l2_reg=25.0)
                past_k = league_past_cards_rows[div]
                rows_k = [(h, a, hk, ak, float((cur_dt - dt0).days)) for (h, a, hk, ak, dt0) in past_k[-900:]]
                mk.fit(rows_k)
                league_poisson_cards[div] = mk
                league_last_refit[div] = cur_dt

        # 1. Extraer features para todos los partidos del día usando SOLO estado previo
        for m in day_batch:
            div = m["div"]
            h_n = m["home_norm"]
            a_n = m["away_norm"]
            hs = team_states[(div, h_n)]
            as_ = team_states[(div, a_n)]

            if len(hs.corners_for) >= min_team_matches and len(as_.corners_for) >= min_team_matches:
                lg_c_mean = _mean_last(league_corners_hist[div], 400, 9.8)
                lg_k_mean = _mean_last(league_cards_hist[div], 400, 4.2)
                half_c = lg_c_mean / 2.0
                half_k = lg_k_mean / 2.0

                # Probabilidades de mercado pre-partido (si existen)
                bh, bd, ba = m["b365_home"], m["b365_draw"], m["b365_away"]
                if math.isfinite(bh) and math.isfinite(bd) and math.isfinite(ba) and bh > 1.01 and bd > 1.01 and ba > 1.01:
                    ph, pd_, pa = power_devig(bh, bd, ba)
                    fav_gap = abs(ph - pa)
                    home_dom = ph - pa
                else:
                    ph, pd_, pa = 0.44, 0.27, 0.29
                    fav_gap = 0.15
                    home_dom = 0.15

                # Baseline SecondaryPoissonModel
                mc = league_poisson_corners.get(div)
                if mc is not None:
                    pc_h, pc_a = mc.predict(h_n, a_n)
                    pois_c_tot = pc_h + pc_a
                else:
                    pc_h, pc_a = half_c, half_c
                    pois_c_tot = lg_c_mean

                mk = league_poisson_cards.get(div)
                if mk is not None:
                    pk_h, pk_a = mk.predict(h_n, a_n)
                    pois_k_tot = pk_h + pk_a
                else:
                    pk_h, pk_a = half_k, half_k
                    pois_k_tot = lg_k_mean

                # Árbitro (estrictamente previo)
                ref_name = str(m.get("referee") or "").strip()
                ref_hist = ref_cards_hist.get(ref_name) if ref_name else None
                ref_avg = _mean_last(ref_hist, 25, lg_k_mean) if ref_hist else lg_k_mean
                ref_n = float(len(ref_hist)) if ref_hist else 0.0

                feats = [
                    # Contexto liga & mercado (0..5)
                    lg_c_mean,
                    lg_k_mean,
                    ph,
                    pd_,
                    pa,
                    fav_gap,
                    home_dom,
                    # Baseline Poisson (7..12)
                    pc_h,
                    pc_a,
                    pois_c_tot,
                    pk_h,
                    pk_a,
                    pois_k_tot,
                    # Córners rolling (13..22)
                    _mean_last(hs.corners_for, 5, half_c),
                    _mean_last(hs.corners_for, 10, half_c),
                    _ema_last(hs.corners_for, 0.25, half_c),
                    _mean_last(hs.corners_against, 10, half_c),
                    _mean_last(hs.home_corners_for, 5, half_c),
                    _mean_last(as_.corners_for, 5, half_c),
                    _mean_last(as_.corners_for, 10, half_c),
                    _ema_last(as_.corners_for, 0.25, half_c),
                    _mean_last(as_.corners_against, 10, half_c),
                    _mean_last(as_.away_corners_for, 5, half_c),
                    # Tiros & SoT rolling (23..30)
                    _mean_last(hs.shots_for, 8, 12.0),
                    _mean_last(hs.shots_against, 8, 12.0),
                    _mean_last(hs.sot_for, 8, 4.2),
                    _mean_last(hs.sot_against, 8, 4.2),
                    _mean_last(as_.shots_for, 8, 11.0),
                    _mean_last(as_.shots_against, 8, 12.0),
                    _mean_last(as_.sot_for, 8, 3.8),
                    _mean_last(as_.sot_against, 8, 4.2),
                    # Tarjetas rolling (31..38)
                    _mean_last(hs.cards_for, 5, half_k),
                    _mean_last(hs.cards_for, 10, half_k),
                    _ema_last(hs.cards_for, 0.25, half_k),
                    _mean_last(hs.cards_against, 10, half_k),
                    _mean_last(as_.cards_for, 5, half_k),
                    _mean_last(as_.cards_for, 10, half_k),
                    _ema_last(as_.cards_for, 0.25, half_k),
                    _mean_last(as_.cards_against, 10, half_k),
                    # Granular ESPN rolling (39..51) - NaN nativo para LightGBM cuando no hay historial ESPN
                    _mean_last(hs.crosses_for, 8, np.nan),
                    _mean_last(as_.crosses_for, 8, np.nan),
                    _mean_last(hs.blocked_shots_for, 8, np.nan),
                    _mean_last(as_.blocked_shots_for, 8, np.nan),
                    _mean_last(hs.possession_pct, 8, np.nan),
                    _mean_last(as_.possession_pct, 8, np.nan),
                    _mean_last(hs.clearances, 8, np.nan),
                    _mean_last(as_.clearances, 8, np.nan),
                    _mean_last(hs.fouls_committed, 8, np.nan),
                    _mean_last(as_.fouls_committed, 8, np.nan),
                    _mean_last(hs.fouls_drawn, 8, np.nan),
                    _mean_last(as_.fouls_drawn, 8, np.nan),
                    _mean_last(hs.tackles, 8, np.nan),
                    _mean_last(as_.tackles, 8, np.nan),
                    # Árbitro (51..52)
                    ref_avg,
                    ref_n,
                ]

                feature_rows.append(feats)
                y_corners_list.append(m["home_corners"] + m["away_corners"])
                y_cards_list.append(m["home_cards"] + m["away_cards"])
                base_poisson_corners.append(pois_c_tot)
                base_poisson_cards.append(pois_k_tot)
                meta_rows.append(
                    {
                        "div": div,
                        "date": cur_date,
                        "home": h_n,
                        "away": a_n,
                        "has_espn_history": math.isfinite(feats[39]),
                    }
                )

        # 2. Actualizar colas históricas con los partidos del día DESPUÉS de extraer features
        for m in day_batch:
            div = m["div"]
            h_n = m["home_norm"]
            a_n = m["away_norm"]
            hs = team_states[(div, h_n)]
            as_ = team_states[(div, a_n)]

            hc, ac = m["home_corners"], m["away_corners"]
            hk, ak = m["home_cards"], m["away_cards"]

            hs.corners_for.append(hc)
            hs.corners_against.append(ac)
            hs.home_corners_for.append(hc)
            as_.corners_for.append(ac)
            as_.corners_against.append(hc)
            as_.away_corners_for.append(ac)

            hs.cards_for.append(hk)
            hs.cards_against.append(ak)
            hs.home_cards_for.append(hk)
            as_.cards_for.append(ak)
            as_.cards_against.append(hk)
            as_.away_cards_for.append(ak)

            if math.isfinite(m["home_shots"]) and math.isfinite(m["away_shots"]):
                hs.shots_for.append(m["home_shots"])
                hs.shots_against.append(m["away_shots"])
                as_.shots_for.append(m["away_shots"])
                as_.shots_against.append(m["home_shots"])
            if math.isfinite(m["home_sot"]) and math.isfinite(m["away_sot"]):
                hs.sot_for.append(m["home_sot"])
                hs.sot_against.append(m["away_sot"])
                as_.sot_for.append(m["away_sot"])
                as_.sot_against.append(m["home_sot"])

            espn_rec = m["espn"]
            csv_rec = m.get("csv_rec")
            hf_val = np.nan
            af_val = np.nan
            if espn_rec:
                ehs = espn_rec.get("home_stats") or {}
                eas = espn_rec.get("away_stats") or {}
                hs.crosses_for.append(_safe_num(ehs.get("totalCrosses")))
                as_.crosses_for.append(_safe_num(eas.get("totalCrosses")))
                hs.blocked_shots_for.append(_safe_num(ehs.get("blockedShots")))
                as_.blocked_shots_for.append(_safe_num(eas.get("blockedShots")))
                hs.possession_pct.append(_safe_num(ehs.get("possessionPct")))
                as_.possession_pct.append(_safe_num(eas.get("possessionPct")))
                hs.clearances.append(_safe_num(ehs.get("effectiveClearance")))
                as_.clearances.append(_safe_num(eas.get("effectiveClearance")))
                hf_val = _safe_num(ehs.get("foulsCommitted"))
                af_val = _safe_num(eas.get("foulsCommitted"))
                hs.tackles.append(_safe_num(ehs.get("totalTackles")))
                as_.tackles.append(_safe_num(eas.get("totalTackles")))
            elif csv_rec:
                hf_val = _safe_num(csv_rec.get("home_fouls"))
                af_val = _safe_num(csv_rec.get("away_fouls"))

            if math.isfinite(hf_val) and math.isfinite(af_val):
                hs.fouls_committed.append(hf_val)
                as_.fouls_committed.append(af_val)
                hs.fouls_drawn.append(af_val)
                as_.fouls_drawn.append(hf_val)

            ref_name = str(m.get("referee") or "").strip()
            if ref_name:
                ref_cards_hist[ref_name].append(hk + ak)

            league_corners_hist[div].append(hc + ac)
            league_cards_hist[div].append(hk + ak)
            league_past_corners_rows[div].append((h_n, a_n, hc, ac, cur_dt))
            league_past_cards_rows[div].append((h_n, a_n, hk, ak, cur_dt))

        i = j

    feature_names = [
        "lg_c_mean", "lg_k_mean", "mkt_ph", "mkt_pd", "mkt_pa", "mkt_fav_gap", "mkt_home_dom",
        "pois_c_home", "pois_c_away", "pois_c_tot", "pois_k_home", "pois_k_away", "pois_k_tot",
        "h_c_for_5", "h_c_for_10", "h_c_for_ema", "h_c_ag_10", "h_c_home_5",
        "a_c_for_5", "a_c_for_10", "a_c_for_ema", "a_c_ag_10", "a_c_away_5",
        "h_sh_for_8", "h_sh_ag_8", "h_sot_for_8", "h_sot_ag_8",
        "a_sh_for_8", "a_sh_ag_8", "a_sot_for_8", "a_sot_ag_8",
        "h_k_for_5", "h_k_for_10", "h_k_for_ema", "h_k_ag_10",
        "a_k_for_5", "a_k_for_10", "a_k_for_ema", "a_k_ag_10",
        "h_crosses_8", "a_crosses_8", "h_blocked_8", "a_blocked_8",
        "h_poss_8", "a_poss_8", "h_clear_8", "a_clear_8",
        "h_fouls_8", "a_fouls_8", "h_fouls_drawn_8", "a_fouls_drawn_8", "h_tackles_8", "a_tackles_8",
        "ref_avg_cards", "ref_n",
    ]

    return {
        "X": np.array(feature_rows, dtype=np.float32),
        "feature_names": feature_names,
        "y_corners": np.array(y_corners_list, dtype=np.float32),
        "y_cards": np.array(y_cards_list, dtype=np.float32),
        "pois_corners": np.array(base_poisson_corners, dtype=np.float32),
        "pois_cards": np.array(base_poisson_cards, dtype=np.float32),
        "meta": meta_rows,
        "stats": {
            "total_input_matches": len(merged),
            "usable_walkforward_rows": len(feature_rows),
            "espn_matched_hist": espn_matched_count,
            "espn_added_new": espn_added_count,
            "csv_matched_hist": csv_matched_count,
            "csv_added_extra": csv_added_count,
        },
        "latest_state": {
            "team_states": dict(team_states),
            "ref_cards_hist": dict(ref_cards_hist),
            "league_corners_hist": dict(league_corners_hist),
            "league_cards_hist": dict(league_cards_hist),
        },
    }
