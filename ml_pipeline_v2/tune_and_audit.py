"""
Experimento controlado de afinación de hiperparámetros y objetivos para LightGBM
en ml_pipeline_v2/. Selecciona el mejor candidato ESTRICTAMENTE sobre Validación
(nunca sobre Test) y luego evalúa en el Test intacto (N = 6,609).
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

CANDIDATES = [
    {"name": "baseline_l2_leaves23", "mode": "direct", "objective": "regression", "num_leaves": 23, "max_depth": 5, "min_child_samples": 60, "learning_rate": 0.025, "reg_lambda": 5.0, "colsample_bytree": 0.8},
    {"name": "l2_compact_leaves15", "mode": "direct", "objective": "regression", "num_leaves": 15, "max_depth": 4, "min_child_samples": 100, "learning_rate": 0.02, "reg_lambda": 15.0, "colsample_bytree": 0.75},
    {"name": "l2_deeper_leaves31", "mode": "direct", "objective": "regression", "num_leaves": 31, "max_depth": 6, "min_child_samples": 80, "learning_rate": 0.02, "reg_lambda": 10.0, "colsample_bytree": 0.75},
    {"name": "poisson_leaves15", "mode": "direct", "objective": "poisson", "num_leaves": 15, "max_depth": 4, "min_child_samples": 100, "learning_rate": 0.025, "reg_lambda": 10.0, "colsample_bytree": 0.8},
    {"name": "poisson_leaves23", "mode": "direct", "objective": "poisson", "num_leaves": 23, "max_depth": 5, "min_child_samples": 80, "learning_rate": 0.025, "reg_lambda": 10.0, "colsample_bytree": 0.8},
    {"name": "residual_over_poisson_l2", "mode": "residual", "objective": "regression", "num_leaves": 15, "max_depth": 4, "min_child_samples": 100, "learning_rate": 0.02, "reg_lambda": 15.0, "colsample_bytree": 0.75},
]


def _tune_target(
    target_name: str,
    X: np.ndarray,
    y: np.ndarray,
    pois_base: np.ndarray,
    tr: slice,
    va: slice,
    te: slice,
) -> tuple[dict[str, Any], Any, float]:
    X_tr, y_tr, p_tr = X[tr], y[tr], pois_base[tr]
    X_va, y_va, p_va = X[va], y[va], pois_base[va]
    X_te, y_te, p_te = X[te], y[te], pois_base[te]

    trials: list[dict[str, Any]] = []
    best_cfg = None
    best_model = None
    best_val_rmse = float("inf")
    best_alpha = 1.0

    for cfg in CANDIDATES:
        y_tr_fit = (y_tr - p_tr) if cfg["mode"] == "residual" else y_tr
        y_va_fit = (y_va - p_va) if cfg["mode"] == "residual" else y_va

        model = lgb.LGBMRegressor(
            objective=cfg["objective"],
            n_estimators=1000,
            learning_rate=cfg["learning_rate"],
            num_leaves=cfg["num_leaves"],
            max_depth=cfg["max_depth"],
            min_child_samples=cfg["min_child_samples"],
            subsample=0.8,
            subsample_freq=1,
            colsample_bytree=cfg["colsample_bytree"],
            reg_alpha=1.0,
            reg_lambda=cfg["reg_lambda"],
            random_state=42,
            n_jobs=-1,
            verbose=-1,
        )
        model.fit(
            X_tr,
            y_tr_fit,
            eval_set=[(X_va, y_va_fit)],
            callbacks=[lgb.early_stopping(stopping_rounds=50, verbose=False)],
        )

        raw_va = model.predict(X_va)
        pred_va = (p_va + raw_va) if cfg["mode"] == "residual" else raw_va

        # Mejor alpha en validación
        c_alpha = 1.0
        c_val_rmse = float("inf")
        for alpha in np.linspace(0.0, 1.0, 21):
            bl = alpha * pred_va + (1.0 - alpha) * p_va
            r = float(root_mean_squared_error(y_va, bl))
            if r < c_val_rmse:
                c_val_rmse = r
                c_alpha = float(round(alpha, 2))

        trials.append(
            {
                "name": cfg["name"],
                "mode": cfg["mode"],
                "objective": cfg["objective"],
                "best_iter": int(model.best_iteration_ or model.n_estimators),
                "val_rmse": round(c_val_rmse, 5),
                "alpha": c_alpha,
            }
        )

        if c_val_rmse < best_val_rmse:
            best_val_rmse = c_val_rmse
            best_cfg = cfg
            best_model = model
            best_alpha = c_alpha

    # Evaluar el ganador (elegido solo por Validación) en Test intacto
    raw_te = best_model.predict(X_te)
    pred_te = (p_te + raw_te) if best_cfg["mode"] == "residual" else raw_te
    blend_te = best_alpha * pred_te + (1.0 - best_alpha) * p_te

    pois_rmse = float(root_mean_squared_error(y_te, p_te))
    test_rmse = float(root_mean_squared_error(y_te, blend_te))
    test_mae = float(mean_absolute_error(y_te, blend_te))
    test_bias = float(np.mean(blend_te - y_te))

    return (
        {
            "target": target_name,
            "winner": best_cfg["name"],
            "winner_mode": best_cfg["mode"],
            "winner_objective": best_cfg["objective"],
            "winner_alpha": best_alpha,
            "val_rmse": round(best_val_rmse, 5),
            "test_poisson_rmse": round(pois_rmse, 4),
            "test_tuned_rmse": round(test_rmse, 4),
            "test_tuned_mae": round(test_mae, 4),
            "test_tuned_bias": round(test_bias, 4),
            "test_delta_vs_poisson": round(test_rmse - pois_rmse, 4),
            "all_trials": trials,
        },
        {"model": best_model, "mode": best_cfg["mode"], "alpha": best_alpha},
        test_rmse,
    )


def main() -> None:
    t0 = time.time()
    ds = build_walkforward_dataset()
    X = ds["X"]
    n = len(X)
    tr = slice(0, int(n * 0.75))
    va = slice(int(n * 0.75), int(n * 0.85))
    te = slice(int(n * 0.85), n)

    c_rep, c_art, _ = _tune_target("total_corners", X, ds["y_corners"], ds["pois_corners"], tr, va, te)
    k_rep, k_art, _ = _tune_target("total_cards", X, ds["y_cards"], ds["pois_cards"], tr, va, te)

    out = {
        "corners_tuning": c_rep,
        "cards_tuning": k_rep,
        "elapsed_sec": round(time.time() - t0, 2),
    }
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "tuning_audit.json").write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
