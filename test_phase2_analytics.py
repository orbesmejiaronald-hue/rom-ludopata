"""Pruebas de verificación de la Fase 2 analítica de ROM SPORT."""

import collections
import json
import time

from app import app
from dixon_coles import (
    DixonColesModel,
    LeagueModelManager,
    american_to_decimal,
    compute_dixon_coles_matrix,
    power_devig,
)
from gemini_client import GeminiClient
from simulation_engine import SimulationEngine


def test_team_normalization_and_data_hygiene():
    with open("historical_results.json", "r", encoding="utf-8") as f:
        data = json.load(f)

    assert sum(1 for m in data if m.get("div") == "RSA") == 0, "Quedan filas duplicadas de RSA"
    assert sum(1 for m in data if m.get("div") in ("INT", "UNL") and m.get("b365_home") is not None) == 0, (
        "Quedan cuotas ficticias en INT/UNL"
    )

    dc = DixonColesModel()
    assert dc.normalize_team("Sheffield United") != dc.normalize_team("Sheffield Weds")
    assert dc.normalize_team("Atletico-MG") != dc.normalize_team("Atletico GO")
    assert dc.normalize_team("Atletico-MG") != dc.normalize_team("Atletico Madrid")
    assert dc.normalize_team("Athletico-PR") != dc.normalize_team("Ath Bilbao")
    assert dc.normalize_team("Sociedad") != dc.normalize_team("Sociedad B")

    by_div = collections.defaultdict(lambda: collections.defaultdict(set))
    for m in data:
        d = m.get("div")
        for side in ("home", "away"):
            raw = m.get(side, "")
            by_div[d][dc.normalize_team(raw)].add(raw)

    intra_collisions = {
        (d, norm): sorted(raws)
        for d, norm_map in by_div.items()
        for norm, raws in norm_map.items()
        if len(raws) > 1
    }
    assert not intra_collisions, f"Colisiones intra-liga detectadas: {intra_collisions}"
    print("[TestPhase2] Higiene de datos y normalización sin colisiones: OK")


def test_league_manager_and_secondary_stats():
    mgr = LeagueModelManager("historical_results.json")
    t0 = time.time()
    res = mgr.predict_match("Real Madrid", "Barcelona", market_odds=(1.90, 3.80, 3.75))
    dt_first = time.time() - t0
    assert res["found"] is True
    assert res["division"] == "SP1", f"Esperado SP1, obtenido {res['division']}"

    t1 = time.time()
    res_cached = mgr.predict_match("Real Madrid", "Atletico Madrid")
    dt_cached = time.time() - t1
    assert res_cached["found"] is True and res_cached["division"] == "SP1"
    assert dt_cached < dt_first or dt_cached < 0.05

    pred = res["prediction"]
    prob_sum = pred["home_win_probability"] + pred["draw_probability"] + pred["away_win_probability"]
    assert abs(prob_sum - 100.0) < 1e-3, f"Suma 1X2 = {prob_sum}"

    mat = compute_dixon_coles_matrix(pred["home_lambda"], pred["away_lambda"], pred["rho"], max_goals=10)
    assert abs(float(mat.sum()) - 1.0) < 1e-6

    sec_sp1 = mgr.get_team_secondary_stats("SP1", "Real Madrid", "Barcelona")
    assert sec_sp1 is not None and sec_sp1["local_corners_mean"] > 0 and sec_sp1["cards_mean"] > 0

    sec_e0 = mgr.get_team_secondary_stats("E0", "Arsenal", "Chelsea")
    assert sec_e0 is not None and sec_e0["local_corners_mean"] > 0

    sec_bra = mgr.get_team_secondary_stats("BRA", "Flamengo RJ", "Palmeiras")
    assert sec_bra is None, "BRA tiene estadísticas secundarias constantes y debe omitirse"

    print(f"[TestPhase2] LeagueModelManager SP1 ({dt_first:.2f}s inicial, {dt_cached:.4f}s caché) y stats secundarias: OK")


def test_power_devig_and_american_odds():
    o_h, o_d, o_a = 1.25, 6.0, 12.0
    inv = (1.0 / o_h, 1.0 / o_d, 1.0 / o_a)
    s_inv = sum(inv)
    p_prop = (inv[0] / s_inv, inv[1] / s_inv, inv[2] / s_inv)
    p_pwr = power_devig(o_h, o_d, o_a)

    assert abs(sum(p_pwr) - 1.0) < 1e-6
    # Power de-vig reduce el sesgo favorite-longshot: asigna más al favorito y menos al underdog extremo
    assert p_pwr[0] > p_prop[0], f"Esperado p_pwr[0]={p_pwr[0]} > p_prop[0]={p_prop[0]}"
    assert p_pwr[2] < p_prop[2], f"Esperado p_pwr[2]={p_pwr[2]} < p_prop[2]={p_prop[2]}"

    assert american_to_decimal("+150") == 2.5
    assert abs(american_to_decimal("-120") - 1.8333) < 1e-3
    assert american_to_decimal("EVEN") == 2.0
    print("[TestPhase2] Power de-vigging y conversión de cuotas americanas: OK")


def test_simulation_engine_and_api():
    eng = SimulationEngine(GeminiClient())
    s1 = eng._run_monte_carlo_simulation(1.8, 1.1, 5.5, 4.0, 4.5, 24.0, rho=-0.06)
    s2 = eng._run_monte_carlo_simulation(1.8, 1.1, 5.5, 4.0, 4.5, 24.0, rho=-0.06)
    assert s1 == s2, "El motor analítico debe ser 100% determinista"

    assert s1["probabilidad_over_8_5_corners"] > s1["probabilidad_over_9_5_corners"] > s1["probabilidad_over_10_5_corners"]
    assert s1["probabilidad_over_3_5_cards"] > s1["probabilidad_over_4_5_cards"] > s1["probabilidad_over_5_5_cards"]
    assert s1["probabilidad_over_21_5_faltas"] > s1["probabilidad_over_25_5_faltas"] > s1["probabilidad_over_29_5_faltas"]
    assert len(s1["matriz_marcadores"]) == 8 and len(s1["matriz_marcadores"][0]) == 8

    s_mkt = eng._run_monte_carlo_simulation(
        1.8, 1.1, 5.5, 4.0, 4.5, 24.0, rho=-0.06, market_probs=(0.50, 0.25, 0.25), weight_model=0.05
    )
    assert s_mkt["fuente_probabilidades"] == "blend_mercado_dixon_coles"
    assert abs(s_mkt["probabilidad_mercado_local"] - 50.0) < 1e-6

    with app.test_client() as client:
        resp = client.get("/api/evaluation")
        assert resp.status_code == 200
        payload = resp.get_json()
        assert "overall" in payload and "model_shrunk" in payload["overall"]

        home_resp = client.get("/")
        assert home_resp.status_code == 200
        html = home_resp.get_data(as_text=True)
        for token in ("heatmap-grid", "view-rendimiento", "view-historial", "view-chat", "btn-quick-predict"):
            assert token in html, f"Falta elemento UI en index.html: {token}"

        qp = client.get("/api/quick-predict?local=Real+Madrid&visitor=Barcelona&odds_h=1.90&odds_d=3.80&odds_a=3.75")
        assert qp.status_code == 200
        qp_json = qp.get_json()
        assert qp_json["status"] == "success"
        assert qp_json["division"] == "SP1"
        mat = qp_json["market_analysis"]["estadisticas_simuladas"]["matriz_marcadores"]
        assert len(mat) == 8 and len(mat[0]) == 8
        assert qp_json["market_analysis"]["datos_mercado"]["fuente_cuotas"] == "mercado_usuario"
        assert "ganador_1x2" in qp_json["capsulas_pronostico"]

        qp_nf = client.get("/api/quick-predict?local=EquipoInexistenteA&visitor=EquipoInexistenteB")
        assert qp_nf.status_code == 200
        assert qp_nf.get_json()["status"] == "not_found"

    print("[TestPhase2] Motor analítico determinista, /api/evaluation, / y /api/quick-predict: OK")


if __name__ == "__main__":
    test_team_normalization_and_data_hygiene()
    test_league_manager_and_secondary_stats()
    test_power_devig_and_american_odds()
    test_simulation_engine_and_api()
    print("[TestPhase2] TODAS LAS VERIFICACIONES PASARON.")

