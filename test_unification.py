"""
Prueba de unificación e invariancia entre Dixon-Coles (1X2/Goles) y LightGBM (Córners/Tarjetas).
Verifica que:
1. 1X2, Doble Oportunidad y Goles permanecen bit a bit idénticos con o sin LightGBM.
2. Córners y Tarjetas reciben el ajuste LightGBM sin NaNs ni errores.
3. Equipos desconocidos hacen fallback limpio sin romper la simulación.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import simulation_engine  # noqa: E402
from simulation_engine import SimulationEngine  # noqa: E402


class _StubGeminiClient:
    def generate_content(self, prompt, system_instruction=None):
        return "{}"


class TestUnification(unittest.TestCase):
    def test_1x2_and_goals_invariance_with_lgbm(self):
        engine = SimulationEngine(gemini_client=_StubGeminiClient())
        ctx = {
            "draftkings_odds": {
                "moneyline": {"home": "-110", "draw": "+260", "away": "+310"}
            },
            "referee": ["Anthony Taylor"],
            "lineups": [],
        }

        # 1. Con LightGBM activo
        sims_lgbm = engine.run_all_simulations("Arsenal", "Chelsea", ctx, {})
        mc_lgbm = sims_lgbm.monte_carlo

        # 2. Con LightGBM desactivado (simulando fallback)
        orig_fn = simulation_engine._lgbm_secondary_predict
        try:
            simulation_engine._lgbm_secondary_predict = None
            sims_pois = engine.run_all_simulations("Arsenal", "Chelsea", ctx, {})
            mc_pois = sims_pois.monte_carlo
        finally:
            simulation_engine._lgbm_secondary_predict = orig_fn

        self.assertIsNotNone(mc_lgbm)
        self.assertIsNotNone(mc_pois)
        self.assertEqual(len(sims_lgbm), 10)

        # Invariancia estricta en 1X2 y Goles
        for k in (
            "probabilidad_victoria_local",
            "probabilidad_empate",
            "probabilidad_victoria_visitante",
            "probabilidad_over_2_5",
            "probabilidad_btts",
            "promedio_goles_local",
            "promedio_goles_visitante",
        ):
            self.assertEqual(mc_lgbm[k], mc_pois[k], f"El campo core {k} no debe cambiar")

        # Mercados secundarios válidos
        for k in (
            "probabilidad_over_9_5_corners",
            "probabilidad_over_4_5_cards",
        ):
            self.assertTrue(0 <= mc_lgbm[k] <= 100.0, f"Fuera de rango: {k}={mc_lgbm[k]}")

        self.assertGreater(mc_lgbm["promedio_corners_local"], 0.5)
        self.assertGreater(mc_lgbm["promedio_corners_visitante"], 0.5)
        self.assertGreater(mc_lgbm["promedio_tarjetas"], 0.5)

    def test_unknown_teams_clean_fallback(self):
        engine = SimulationEngine(gemini_client=_StubGeminiClient())
        sims = engine.run_all_simulations("Equipo Inventado FC", "Club Desconocido SC", {}, {})
        mc = sims.monte_carlo
        self.assertEqual(len(sims), 10)
        self.assertIn("probabilidad_victoria_local", mc)
        self.assertGreater(mc["promedio_tarjetas"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
