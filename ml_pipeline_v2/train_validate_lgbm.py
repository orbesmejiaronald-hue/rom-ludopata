"""
Entrenamiento y validación temporal estricta (Train / Val / Test cronológico)
de modelos secundarios LightGBM para Córners y Tarjetas en paralelo al núcleo Dixon-Coles.
"""

from __future__ import annotations

import json
import pickle
import time
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
from sklearn.metrics import mean_absolute_error, root_mean_squared_error

from feature_builder import build_walkforward_dataset

BASE_DIR = Path(__file__).resolve().parent
MODELS_DIR = BASE_DIR / "models"
REPORTS_DIR = BASE_DIR / "reports"


def _eval_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, float]:
    rmse = float(root_mean_squared_error(y_true, y_pred))
    mae = float(mean_absolute_error(y_true, y_pred))
    bias = float(np.mean(y_pred - y_true))
    return {"rmse": round(rmse, 4), "mae": round(mae, 4), "bias": round(bias, 4)}


def _train_and_eval_target(
    name: str,
    X: np.ndarray,
    y: np.ndarray,
    pois_base: np.ndarray,
    feature_names: list[str],
    train_idx: slice,
    val_idx: slice,
    test_idx: slice,
    meta_test: list[dict[str, Any]],
) -> tuple[lgb.LGBMRegressor, dict[str, Any]]:
    X_tr, y_tr = X[train_idx], y[train_idx]
    X_va, y_va = X[val_idx], y[val_idx]
    X_te, y_te = X[test_idx], y[test_idx]
    pois_va = pois_base[val_idx]
    pois_te = pois_base[test_idx]

    model = lgb.LGBMRegressor(
        objective="regression",
        n_estimators=800,
        learning_rate=0.025,
        num_leaves=23,
        max_depth=5,
        min_child_samples=60,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.8,
        reg_alpha=1.0,
        reg_lambda=5.0,
        random_state=42,
        n_jobs=-1,
        verbose=-1,
    )

    model.fit(
        X_tr,
        y_tr,
        eval_set=[(X_va, y_va)],
        callbacks=[lgb.early_stopping(stopping_rounds=50, verbose=False)],
    )

    pred_va = model.predict(X_va)
    pred_te = model.predict(X_te)

    # Buscar peso óptimo de mezcla (LGBM vs SecondaryPoisson) SOLO en Validación
    best_alpha = 1.0
    best_val_rmse = float("inf")
    for alpha in np.linspace(0.0, 1.0, 21):
        blend_va = alpha * pred_va + (1.0 - alpha) * pois_va
        r = float(root_mean_squared_error(y_va, blend_va))
        if r < best_val_rmse:
            best_val_rmse = r
            best_alpha = float(round(alpha, 2))

    blend_te = best_alpha * pred_te + (1.0 - best_alpha) * pois_te

    # Métricas en Test fuera de muestra
    m_pois = _eval_metrics(y_te, pois_te)
    m_lgbm = _eval_metrics(y_te, pred_te)
    m_blend = _eval_metrics(y_te, blend_te)

    # Subconjunto con historial granular ESPN
    espn_mask = np.array([bool(m.get("has_espn_history")) for m in meta_test], dtype=bool)
    espn_sub = {}
    if int(np.sum(espn_mask)) >= 20:
        espn_sub = {
            "n_matches": int(np.sum(espn_mask)),
            "poisson_only": _eval_metrics(y_te[espn_mask], pois_te[espn_mask]),
            "lgbm_only": _eval_metrics(y_te[espn_mask], pred_te[espn_mask]),
            "hybrid_blend": _eval_metrics(y_te[espn_mask], blend_te[espn_mask]),
        }

    # Importancia de variables (gain)
    gains = model.booster_.feature_importance(importance_type="gain")
    top_feats = sorted(
        [(feature_names[i], round(float(gains[i]), 1)) for i in range(len(feature_names))],
        key=lambda kv: kv[1],
        reverse=True,
    )[:12]

    # Auditoría de errores por liga (top 5 ligas con más partidos en test)
    by_div: dict[str, list[int]] = {}
    for idx_m, m in enumerate(meta_test):
        by_div.setdefault(m["div"], []).append(idx_m)
    div_audit = {}
    for div, idxs in sorted(by_div.items(), key=lambda kv: len(kv[1]), reverse=True)[:8]:
        arr = np.array(idxs, dtype=np.int64)
        div_audit[div] = {
            "n": len(idxs),
            "poisson_rmse": round(float(root_mean_squared_error(y_te[arr], pois_te[arr])), 4),
            "hybrid_rmse": round(float(root_mean_squared_error(y_te[arr], blend_te[arr])), 4),
        }

    report = {
        "target": name,
        "best_iteration": int(model.best_iteration_ or model.n_estimators),
        "best_blend_alpha_lgbm": best_alpha,
        "test_n": int(len(y_te)),
        "test_metrics": {
            "secondary_poisson_baseline": m_pois,
            "lgbm_only": m_lgbm,
            "hybrid_blend": m_blend,
            "rmse_delta_vs_poisson": round(m_blend["rmse"] - m_pois["rmse"], 4),
            "mae_delta_vs_poisson": round(m_blend["mae"] - m_pois["mae"], 4),
        },
        "espn_granular_subset": espn_sub,
        "top_12_features_gain": top_feats,
        "league_audit_top8": div_audit,
    }
    return model, report


def run_training_pipeline() -> dict[str, Any]:
    t0 = time.time()
    ds = build_walkforward_dataset()
    X = ds["X"]
    feature_names = ds["feature_names"]
    y_corners = ds["y_corners"]
    y_cards = ds["y_cards"]
    pois_corners = ds["pois_corners"]
    pois_cards = ds["pois_cards"]
    meta = ds["meta"]

    n = len(X)
    i_tr = int(n * 0.75)
    i_va = int(n * 0.85)
    train_idx = slice(0, i_tr)
    val_idx = slice(i_tr, i_va)
    test_idx = slice(i_va, n)
    meta_test = meta[test_idx]

    corners_model, corners_rep = _train_and_eval_target(
        "total_corners",
        X,
        y_corners,
        pois_corners,
        feature_names,
        train_idx,
        val_idx,
        test_idx,
        meta_test,
    )
    cards_model, cards_rep = _train_and_eval_target(
        "total_cards",
        X,
        y_cards,
        pois_cards,
        feature_names,
        train_idx,
        val_idx,
        test_idx,
        meta_test,
    )

    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    artifact = {
        "corners_model": corners_model,
        "cards_model": cards_model,
        "corners_alpha": corners_rep["best_blend_alpha_lgbm"],
        "cards_alpha": cards_rep["best_blend_alpha_lgbm"],
        "feature_names": feature_names,
    }
    with (MODELS_DIR / "secondary_lgbm_bundle.pkl").open("wb") as f:
        pickle.dump(artifact, f)

    full_report = {
        "dataset_stats": ds["stats"],
        "splits": {
            "train_n": i_tr,
            "val_n": i_va - i_tr,
            "test_n": n - i_va,
            "train_date_range": [meta[0]["date"], meta[i_tr - 1]["date"]],
            "val_date_range": [meta[i_tr]["date"], meta[i_va - 1]["date"]],
            "test_date_range": [meta[i_va]["date"], meta[-1]["date"]],
        },
        "corners": corners_rep,
        "cards": cards_rep,
        "elapsed_sec": round(time.time() - t0, 2),
    }
    with (REPORTS_DIR / "validation_report.json").open("w", encoding="utf-8") as f:
        json.dump(full_report, f, indent=2, ensure_ascii=False)

    return full_report


if __name__ == "__main__":
    rep = run_training_pipeline()
    print(json.dumps(rep, indent=2, ensure_ascii=False))
