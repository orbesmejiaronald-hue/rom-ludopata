"""
Puente de inferencia en vivo para mercados secundarios (Córners y Tarjetas)
usando LightGBM + SecondaryPoissonModel sin alterar el núcleo Dixon-Coles (1X2/Goles).
"""

from __future__ import annotations

import math
import pickle
import re
import sys
from pathlib import Path
from typing import Any

import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from dixon_coles import power_devig  # noqa: E402
from ml_pipeline_v2.feature_builder import _ema_last, _mean_last, norm_team  # noqa: E402

MODELS_DIR = Path(__file__).resolve().parent / "models"
BUNDLE_PATH = MODELS_DIR / "secondary_lgbm_bundle.pkl"
STATE_PATH = MODELS_DIR / "rolling_inference_state.pkl"

_CACHE: dict[str, Any] = {"loaded": False, "bundle": None, "state": None}


def export_rolling_state(state_path: Path = STATE_PATH) -> Path:
    """Genera y guarda el snapshot ligero (solo tipos nativos Python) para inferencia rápida."""
    from ml_pipeline_v2.feature_builder import build_walkforward_dataset

    ds = build_walkforward_dataset()
    raw_state = ds["latest_state"]
    plain_state = {
        "team_states": {
            k: {attr: list(dq) for attr, dq in vars(st).items()}
            for k, st in raw_state["team_states"].items()
        },
        "ref_cards_hist": {k: list(dq) for k, dq in raw_state["ref_cards_hist"].items()},
        "league_corners_hist": {k: list(dq) for k, dq in raw_state["league_corners_hist"].items()},
        "league_cards_hist": {k: list(dq) for k, dq in raw_state["league_cards_hist"].items()},
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.open("wb") as f:
        pickle.dump(plain_state, f)
    return state_path


def _ensure_loaded() -> bool:
    if _CACHE["loaded"]:
        return _CACHE["bundle"] is not None and _CACHE["state"] is not None
    _CACHE["loaded"] = True
    if not BUNDLE_PATH.exists():
        return False
    if not STATE_PATH.exists():
        try:
            export_rolling_state(STATE_PATH)
        except Exception:
            return False
    try:
        with BUNDLE_PATH.open("rb") as f:
            _CACHE["bundle"] = pickle.load(f)
        with STATE_PATH.open("rb") as f:
            _CACHE["state"] = pickle.load(f)
        return True
    except Exception:
        _CACHE["bundle"] = None
        _CACHE["state"] = None
        return False


def _match_referee_hist(referee_text: str, ref_cards_hist: dict[str, Any]):
    """Busca el historial del árbitro por coincidencia exacta o apellido dentro del texto."""
    if not referee_text or not ref_cards_hist:
        return None
    low = referee_text.lower()
    # 1. Coincidencia exacta o contenida de nombre completo
    for rname, dq in ref_cards_hist.items():
        if rname and rname.lower() in low:
            return dq
    # 2. Coincidencia por apellido (>= 4 chars) si viene en formato "A Taylor" o "Anthony Taylor"
    tokens = [t for t in re.findall(r"[a-zA-Z]{4,}", low) if t not in {"arbitro", "referee", "principal", "confirmed"}]
    for rname, dq in ref_cards_hist.items():
        parts = [p.lower() for p in re.findall(r"[a-zA-Z]{4,}", rname or "")]
        if parts and parts[-1] in tokens:
            return dq
    return None


def predict_secondary_markets(
    division: str,
    home_team: str,
    away_team: str,
    sec_stats: dict[str, float] | None,
    live_odds: tuple[float, float, float] | None = None,
    referee_text: str = "",
) -> dict[str, Any] | None:
    """
    Calcula Córners (local/visitante) y Tarjetas Totales combinando LightGBM + SecondaryPoisson.
    Devuelve None si faltan datos suficientes para hacer fallback limpio al Poisson base.
    """
    if not sec_stats or not division:
        return None
    if not _ensure_loaded():
        return None

    bundle = _CACHE["bundle"]
    state = _CACHE["state"]
    team_states = state.get("team_states") or {}

    h_n = norm_team(home_team)
    a_n = norm_team(away_team)
    hs = team_states.get((division, h_n))
    as_ = team_states.get((division, a_n))
    if hs is None or as_ is None:
        return None
    if len(hs.get("corners_for", [])) < 5 or len(as_.get("corners_for", [])) < 5:
        return None

    lg_c_hist = state.get("league_corners_hist", {}).get(division)
    lg_k_hist = state.get("league_cards_hist", {}).get(division)
    lg_c_mean = _mean_last(lg_c_hist, 400, 9.8) if lg_c_hist else 9.8
    lg_k_mean = _mean_last(lg_k_hist, 400, 4.2) if lg_k_hist else 4.2
    half_c = lg_c_mean / 2.0
    half_k = lg_k_mean / 2.0

    if live_odds and len(live_odds) == 3 and all(o and o > 1.01 for o in live_odds):
        ph, pd_, pa = power_devig(*live_odds)
        fav_gap = abs(ph - pa)
        home_dom = ph - pa
    else:
        ph, pd_, pa = 0.44, 0.27, 0.29
        fav_gap = 0.15
        home_dom = 0.15

    pc_h = float(sec_stats.get("local_corners_mean", half_c))
    pc_a = float(sec_stats.get("visitor_corners_mean", half_c))
    pois_c_tot = max(1.0, pc_h + pc_a)

    pois_k_tot = max(0.5, float(sec_stats.get("cards_mean", lg_k_mean)))
    pk_h = pois_k_tot * 0.48
    pk_a = pois_k_tot * 0.52

    ref_hist = _match_referee_hist(referee_text, state.get("ref_cards_hist") or {})
    ref_avg = _mean_last(ref_hist, 25, lg_k_mean) if ref_hist else lg_k_mean
    ref_n = float(len(ref_hist)) if ref_hist else 0.0

    feats = [
        lg_c_mean, lg_k_mean, ph, pd_, pa, fav_gap, home_dom,
        pc_h, pc_a, pois_c_tot, pk_h, pk_a, pois_k_tot,
        _mean_last(hs["corners_for"], 5, half_c),
        _mean_last(hs["corners_for"], 10, half_c),
        _ema_last(hs["corners_for"], 0.25, half_c),
        _mean_last(hs["corners_against"], 10, half_c),
        _mean_last(hs["home_corners_for"], 5, half_c),
        _mean_last(as_["corners_for"], 5, half_c),
        _mean_last(as_["corners_for"], 10, half_c),
        _ema_last(as_["corners_for"], 0.25, half_c),
        _mean_last(as_["corners_against"], 10, half_c),
        _mean_last(as_["away_corners_for"], 5, half_c),
        _mean_last(hs["shots_for"], 8, 12.0),
        _mean_last(hs["shots_against"], 8, 12.0),
        _mean_last(hs["sot_for"], 8, 4.2),
        _mean_last(hs["sot_against"], 8, 4.2),
        _mean_last(as_["shots_for"], 8, 11.0),
        _mean_last(as_["shots_against"], 8, 12.0),
        _mean_last(as_["sot_for"], 8, 3.8),
        _mean_last(as_["sot_against"], 8, 4.2),
        _mean_last(hs["cards_for"], 5, half_k),
        _mean_last(hs["cards_for"], 10, half_k),
        _ema_last(hs["cards_for"], 0.25, half_k),
        _mean_last(hs["cards_against"], 10, half_k),
        _mean_last(as_["cards_for"], 5, half_k),
        _mean_last(as_["cards_for"], 10, half_k),
        _ema_last(as_["cards_for"], 0.25, half_k),
        _mean_last(as_["cards_against"], 10, half_k),
        _mean_last(hs["crosses_for"], 8, np.nan),
        _mean_last(as_["crosses_for"], 8, np.nan),
        _mean_last(hs["blocked_shots_for"], 8, np.nan),
        _mean_last(as_["blocked_shots_for"], 8, np.nan),
        _mean_last(hs["possession_pct"], 8, np.nan),
        _mean_last(as_["possession_pct"], 8, np.nan),
        _mean_last(hs["clearances"], 8, np.nan),
        _mean_last(as_["clearances"], 8, np.nan),
        _mean_last(hs["fouls_committed"], 8, np.nan),
        _mean_last(as_["fouls_committed"], 8, np.nan),
        _mean_last(hs["fouls_drawn"], 8, np.nan),
        _mean_last(as_["fouls_drawn"], 8, np.nan),
        _mean_last(hs["tackles"], 8, np.nan),
        _mean_last(as_["tackles"], 8, np.nan),
        ref_avg,
        ref_n,
    ]

    X = np.array([feats], dtype=np.float32)
    lgbm_c = float(bundle["corners_model"].predict(X)[0])
    lgbm_k = float(bundle["cards_model"].predict(X)[0])

    c_alpha = float(bundle.get("corners_alpha", 0.70))
    k_alpha = float(bundle.get("cards_alpha", 1.0))

    total_corners = max(2.0, min(18.0, c_alpha * lgbm_c + (1.0 - c_alpha) * pois_c_tot))
    total_cards = max(1.0, min(10.0, k_alpha * lgbm_k + (1.0 - k_alpha) * pois_k_tot))

    ratio_h = max(0.25, min(0.75, pc_h / pois_c_tot))
    return {
        "local_corners_mean": round(total_corners * ratio_h, 2),
        "visitor_corners_mean": round(total_corners * (1.0 - ratio_h), 2),
        "cards_mean": round(total_cards, 2),
        "ref_matched_n": int(ref_n),
        "source": "lgbm_hybrid",
    }
