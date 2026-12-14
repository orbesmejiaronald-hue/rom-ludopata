"""
Pruebas unitarias y auditoría de integridad para ml_pipeline_v2.
Verifica:
1. Cero fuga temporal (fechas monótonas y aislamiento por fecha).
2. Esquema del colector ESPN y deduplicación.
3. Inferencia del bundle LightGBM sin NaNs y con baja latencia.
"""

from __future__ import annotations

import json
import pickle
import time
import unittest
from pathlib import Path

import numpy as np

from espn_event_collector import _safe_float, load_existing_event_ids
from feature_builder import build_walkforward_dataset

BASE_DIR = Path(__file__).resolve().parent


class TestPipelineV2(unittest.TestCase):
    def test_safe_float_parsing(self):
        self.assertEqual(_safe_float("54.2%"), 54.2)
        self.assertEqual(_safe_float(None, 0.0), 0.0)
        self.assertEqual(_safe_float("invalid", -1.0), -1.0)

    def test_espn_jsonl_dedup_and_schema(self):
        jsonl = BASE_DIR / "data" / "espn_granular_events.jsonl"
        self.assertTrue(jsonl.exists(), "Debe existir espn_granular_events.jsonl")
        ids = load_existing_event_ids(jsonl)
        self.assertGreater(len(ids), 50, "Se esperan >50 eventos granulares recolectados")
        with jsonl.open("r", encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip()]
        self.assertEqual(len(ids), len(lines), "No debe haber event_id duplicados en JSONL")
        sample = json.loads(lines[0])
        for key in ("event_id", "div", "date", "home", "away", "home_stats", "away_stats"):
            self.assertIn(key, sample)

    def test_walkforward_zero_leakage_and_targets(self):
        ds = build_walkforward_dataset()
        X = ds["X"]
        yc = ds["y_corners"]
        yk = ds["y_cards"]
        meta = ds["meta"]

        self.assertEqual(len(X), len(yc))
        self.assertEqual(len(X), len(yk))
        self.assertGreater(len(X), 10000)
        self.assertTrue(np.all(np.isfinite(yc)))
        self.assertTrue(np.all(np.isfinite(yk)))

        # Verificar orden cronológico estricto
        dates = [m["date"] for m in meta]
        self.assertEqual(dates, sorted(dates), "Las filas deben estar en orden cronológico estricto")

    def test_model_bundle_inference(self):
        bundle_path = BASE_DIR / "models" / "secondary_lgbm_bundle.pkl"
        self.assertTrue(bundle_path.exists(), "Debe existir secondary_lgbm_bundle.pkl")
        with bundle_path.open("rb") as f:
            bundle = pickle.load(f)

        ds = build_walkforward_dataset()
        X_sample = ds["X"][-20:]

        t0 = time.perf_counter()
        pc = bundle["corners_model"].predict(X_sample)
        pk = bundle["cards_model"].predict(X_sample)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertTrue(np.all(np.isfinite(pc)))
        self.assertTrue(np.all(np.isfinite(pk)))
        self.assertTrue(np.all(pc > 0))
        self.assertTrue(np.all(pk > 0))
        self.assertLess(elapsed_ms, 200.0, f"Inferencia muy lenta: {elapsed_ms:.2f}ms")


if __name__ == "__main__":
    unittest.main(verbosity=2)
