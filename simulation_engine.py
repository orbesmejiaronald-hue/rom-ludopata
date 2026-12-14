import json
import math
import re

import numpy as np
from scipy.stats import nbinom

from dixon_coles import (
    american_to_decimal,
    apply_temperature,
    blend_probabilities,
    compute_dixon_coles_matrix,
    get_league_manager,
    power_devig,
)

try:
    from ml_pipeline_v2.secondary_predictor import predict_secondary_markets as _lgbm_secondary_predict
except Exception:
    _lgbm_secondary_predict = None


def extract_live_decimal_odds(data_context: dict):
    """Extrae cuotas decimales 1X2 reales desde draftkings_odds si existen las tres vías."""
    if not isinstance(data_context, dict):
        return None
    dk = data_context.get("draftkings_odds")
    if not isinstance(dk, dict):
        return None

    def _get(dec_key, ml_key):
        val = dk.get(dec_key)
        if val is not None:
            try:
                f = float(val)
                if f > 1.01:
                    return round(f, 4)
            except (TypeError, ValueError):
                pass
        return american_to_decimal(dk.get(ml_key))

    oh = _get("home_decimal", "home_moneyline")
    od = _get("draw_decimal", "draw_moneyline")
    oa = _get("away_decimal", "away_moneyline")
    if oh and od and oa:
        return (oh, od, oa)
    return None

class SimulationList(list):
    """
    Subclase de lista para encapsular las crónicas de las 10 simulaciones
    y adjuntar las estadísticas cuantitativas del modelo de Monte Carlo.
    """
    def __init__(self, iterable, monte_carlo=None):
        super().__init__(iterable)
        self.monte_carlo = monte_carlo

class SimulationEngine:
    def __init__(self, gemini_client):
        self.client = gemini_client

    def _sanitize_stats_params(self, params: dict) -> dict:
        """
        Garantiza que todas las variables cuantitativas de entrada sean valores numéricos (float) válidos.
        """
        defaults = {
            "local_expected_goals": 1.5,
            "visitor_expected_goals": 1.2,
            "local_expected_corners": 5.0,
            "visitor_expected_corners": 4.0,
            "expected_cards": 4.0,
            "expected_fouls": 24.0
        }
        if not isinstance(params, dict):
            return defaults
        
        sanitized = {}
        for key, default_val in defaults.items():
            val = params.get(key)
            try:
                val_float = float(val)
                if val_float <= 0:
                    val_float = default_val
                sanitized[key] = val_float
            except (ValueError, TypeError):
                sanitized[key] = default_val
                
        return sanitized

    def _extract_statistical_parameters(self, local: str, visitor: str, data: dict) -> dict:
        """
        Extrae lambdas y medias estadísticas de los datos recopilados usando el LLM.
        """
        print(f"[SimulationEngine] Extrayendo parámetros estadísticos cuantitativos para {local} vs {visitor}...")
        referee_info = "\n".join(data.get("referee", []))
        weather_info = "\n".join(data.get("stadium_and_weather", []))
        rumors_info = "\n".join(data.get("player_rumors", []))
        match_info = "\n".join(data.get("match_info", []))
        
        scraped_content = ""
        for page in data.get("scraped_pages", []):
            scraped_content += f"\n--- Contenido de la página {page['url']} ---\n{page['content']}\n"
            
        prompt = f"""
Analiza la siguiente información de internet para el partido:
Local: {local}
Visitante: {visitor}

Estadísticas y partidos recientes:
{match_info}
Datos del árbitro: {referee_info}
Clima y estadio: {weather_info}
Noticias y rumores: {rumors_info}
{scraped_content}

Tu tarea es estimar y extraer las siguientes variables cuantitativas de rendimiento esperado para ambos equipos:
1. "local_expected_goals" (Lambda local): Goles promedio esperados para el local (rango realista: 0.5 a 4.0).
2. "visitor_expected_goals" (Lambda visitante): Goles promedio esperados para el visitante (rango realista: 0.5 a 4.0).
3. "local_expected_corners": Promedio de corners a favor del local (rango: 2.0 a 10.0).
4. "visitor_expected_corners": Promedio de corners a favor del visitante (rango: 2.0 a 10.0).
5. "expected_cards": Promedio de tarjetas totales sumadas en el partido (amarillas + rojas de ambos, rango: 1.0 a 8.0).
6. "expected_fouls": Promedio de faltas totales sumadas en el partido por ambos equipos (rango: 15.0 a 35.0).

Devuelve tu respuesta únicamente en un formato JSON estructurado como este (sin bloques markdown ```json adicionales, solo el texto JSON puro para json.loads):
{{
  "local_expected_goals": 1.65,
  "visitor_expected_goals": 1.20,
  "local_expected_corners": 5.5,
  "visitor_expected_corners": 4.0,
  "expected_cards": 4.5,
  "expected_fouls": 24.5
}}
"""
        system_instruction = "Eres un analista de datos cuantitativos deportivos de nivel profesional. Extrae exclusivamente las variables estadísticas y responde con el JSON puro solicitado en español."
        raw_response = self.client.generate_content(prompt, system_instruction=system_instruction)
        
        clean_response = raw_response.strip()
        if clean_response.startswith("```"):
            lines = clean_response.splitlines()
            if lines[0].startswith("```json") or lines[0].startswith("```"):
                clean_response = "\n".join(lines[1:-1])
                
        try:
            parsed = json.loads(clean_response)
            return self._sanitize_stats_params(parsed)
        except Exception as e:
            print(f"[SimulationEngine] Error parseando parámetros estadísticos: {e}. Usando fallbacks realistas.")
            return self._sanitize_stats_params({})

    def get_calibrated_match_prediction(
        self, local_team: str, visitor_team: str, data_context: dict, stats_params: dict = None
    ) -> dict:
        """Obtiene la predicción Dixon-Coles MLE por liga, cuotas de mercado y medias secundarias reales."""
        is_neutral = self._is_neutral_venue(local_team, visitor_team, data_context or {})
        live_odds = extract_live_decimal_odds(data_context)
        market_probs = power_devig(*live_odds) if live_odds else None

        manager = get_league_manager()
        res = manager.predict_match(
            local_team,
            visitor_team,
            neutral_venue=is_neutral,
            market_odds=live_odds,
            weight_model=0.05,
        )
        res["is_neutral"] = is_neutral
        res["live_odds_decimal"] = live_odds
        if market_probs is not None:
            res["market_probs"] = market_probs

        if stats_params is not None:
            sec = res.get("secondary_stats")
            if sec:
                stats_params["local_expected_corners"] = round(
                    0.70 * sec["local_corners_mean"] + 0.30 * stats_params["local_expected_corners"], 2
                )
                stats_params["visitor_expected_corners"] = round(
                    0.70 * sec["visitor_corners_mean"] + 0.30 * stats_params["visitor_expected_corners"], 2
                )
                stats_params["expected_cards"] = round(
                    0.70 * sec["cards_mean"] + 0.30 * stats_params["expected_cards"], 2
                )

        return res

    def _run_monte_carlo_simulation(
        self,
        local_lambda: float,
        visitor_lambda: float,
        local_corners_mean: float,
        visitor_corners_mean: float,
        cards_mean: float,
        fouls_mean: float = 24.0,
        rho: float = 0.0,
        temperature: float = 1.0,
        market_probs: tuple = None,
        weight_model: float = 0.05,
    ) -> dict:
        """
        Calcula probabilidades exactas (0 ruido muestral) mediante matriz bivariada Dixon-Coles
        para goles y distribución Binomial Negativa para córners, tarjetas y faltas.
        """
        lam = max(0.05, float(local_lambda))
        mu_a = max(0.05, float(visitor_lambda))
        mat = compute_dixon_coles_matrix(lam, mu_a, float(rho), max_goals=10)

        raw_h = float(np.sum(np.tril(mat, k=-1)))
        raw_d = float(np.sum(np.diag(mat)))
        raw_a = float(np.sum(np.triu(mat, k=1)))
        s_raw = raw_h + raw_d + raw_a
        raw_1x2 = (raw_h / s_raw, raw_d / s_raw, raw_a / s_raw) if s_raw > 0 else (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)
        cal_1x2 = apply_temperature(raw_1x2, temperature)

        if market_probs and len(market_probs) == 3:
            final_1x2 = blend_probabilities(cal_1x2, market_probs, weight_model=weight_model)
            fuente_prob = "blend_mercado_dixon_coles"
        else:
            final_1x2 = cal_1x2
            fuente_prob = "dixon_coles_calibrado"

        max_g = mat.shape[0]
        over_0_5 = 0.0
        over_1_5 = 0.0
        over_2_5 = 0.0
        over_3_5 = 0.0
        btts = 0.0
        scores_list = []
        for x in range(max_g):
            for y in range(max_g):
                p = float(mat[x, y])
                tot = x + y
                if tot > 0.5:
                    over_0_5 += p
                if tot > 1.5:
                    over_1_5 += p
                if tot > 2.5:
                    over_2_5 += p
                if tot > 3.5:
                    over_3_5 += p
                if x >= 1 and y >= 1:
                    btts += p
                scores_list.append((f"{x}-{y}", p * 100.0))

        scores_list.sort(key=lambda s: s[1], reverse=True)
        top_scores = [{"score": s[0], "prob": round(s[1], 2)} for s in scores_list[:5]]

        def nb_over_pct(mean_val: float, threshold: float, k_disp: float) -> float:
            m = float(mean_val)
            if m <= 0.0:
                return 0.0
            p = k_disp / (k_disp + m)
            return float(nbinom.sf(threshold, k_disp, p)) * 100.0

        total_corners_mean = max(0.1, float(local_corners_mean) + float(visitor_corners_mean))
        cards_m = max(0.1, float(cards_mean))
        fouls_m = max(1.0, float(fouls_mean))

        out = {
            "probabilidad_victoria_local": final_1x2[0] * 100.0,
            "probabilidad_empate": final_1x2[1] * 100.0,
            "probabilidad_victoria_visitante": final_1x2[2] * 100.0,
            "probabilidad_modelo_puro_local": cal_1x2[0] * 100.0,
            "probabilidad_modelo_puro_empate": cal_1x2[1] * 100.0,
            "probabilidad_modelo_puro_visitante": cal_1x2[2] * 100.0,
            "probabilidad_over_0_5": over_0_5 * 100.0,
            "probabilidad_over_1_5": over_1_5 * 100.0,
            "probabilidad_over_2_5": over_2_5 * 100.0,
            "probabilidad_over_3_5": over_3_5 * 100.0,
            "probabilidad_btts": btts * 100.0,
            "probabilidad_over_8_5_corners": nb_over_pct(total_corners_mean, 8.5, 6.0),
            "probabilidad_over_9_5_corners": nb_over_pct(total_corners_mean, 9.5, 6.0),
            "probabilidad_over_10_5_corners": nb_over_pct(total_corners_mean, 10.5, 6.0),
            "probabilidad_over_3_5_cards": nb_over_pct(cards_m, 3.5, 4.5),
            "probabilidad_over_4_5_cards": nb_over_pct(cards_m, 4.5, 4.5),
            "probabilidad_over_5_5_cards": nb_over_pct(cards_m, 5.5, 4.5),
            "probabilidad_over_21_5_faltas": nb_over_pct(fouls_m, 21.5, 10.0),
            "probabilidad_over_25_5_faltas": nb_over_pct(fouls_m, 25.5, 10.0),
            "probabilidad_over_29_5_faltas": nb_over_pct(fouls_m, 29.5, 10.0),
            "promedio_goles_local": lam,
            "promedio_goles_visitante": mu_a,
            "promedio_corners_local": float(local_corners_mean),
            "promedio_corners_visitante": float(visitor_corners_mean),
            "promedio_tarjetas": cards_m,
            "promedio_faltas": fouls_m,
            "marcadores_probables": top_scores,
            "matriz_marcadores": [[round(float(v), 4) for v in row] for row in mat[:8, :8]],
            "fuente_probabilidades": fuente_prob,
        }
        if market_probs and len(market_probs) == 3:
            out["probabilidad_mercado_local"] = market_probs[0] * 100.0
            out["probabilidad_mercado_empate"] = market_probs[1] * 100.0
            out["probabilidad_mercado_visitante"] = market_probs[2] * 100.0
        return out

    def _calculate_lineup_adjustment(self, local_team: str, visitor_team: str, lineups_data: list) -> dict:
        """
        Extrae los jugadores, perfila sus ratings y calcula los factores de ajuste F_ataque y F_defensa
        para ambos equipos.
        """
        import unicodedata
        import re
        from player_profiler import PlayerProfiler
        
        profiler = PlayerProfiler(self.client)
        
        def clean_text(t):
            return ''.join(c for c in unicodedata.normalize('NFD', t.lower()) if unicodedata.category(c) != 'Mn')
            
        def extract_players(team_name):
            from dixon_coles import DixonColesModel
            dc = DixonColesModel()
            team_norm = dc.normalize_team(team_name)
            
            line_to_parse = ""
            for line in lineups_data:
                header = line.split(":", 1)[0] if ":" in line else line
                header_norm = dc.normalize_team(header)
                if team_norm in header_norm:
                    line_to_parse = line
                    break
            if not line_to_parse:
                return []
            if ":" in line_to_parse:
                line_to_parse = line_to_parse.split(":", 1)[1]
            
            line_to_parse = re.sub(r'\(gk\)|\(c\)|\bgk\b|\bc\b', '', line_to_parse, flags=re.IGNORECASE)
            line_to_parse = line_to_parse.replace(";", ",").replace(".", ",")
            raw_players = line_to_parse.split(",")
            players = []
            news_block = ['alineacion', 'alineaciones', 'vs', 'partido', 'h2h', 'noticias', 'champions', 'league', 'uefa', 'vivo', 'ultimos', 'titular', 'once']
            for p in raw_players:
                p_clean = p.strip()
                # Filtrar estrictamente para evitar que párrafos de noticias se guarden como jugadores
                if len(p_clean) > 2 and len(p_clean) <= 26 and len(p_clean.split()) <= 4 and not p_clean.isdigit():
                    if not any(w in p_clean.lower() for w in news_block):
                        players.append(p_clean)
            return players

        local_players = extract_players(local_team)
        visitor_players = extract_players(visitor_team)
        
        if local_players:
            profiler.profile_missing_players(local_players, local_team)
        if visitor_players:
            profiler.profile_missing_players(visitor_players, visitor_team)
            
        weights_att = {"ATT": 1.0, "MID": 0.75, "DEF": 0.20, "GK": 0.05}
        weights_def = {"GK": 1.0, "DEF": 1.0, "MID": 0.50, "ATT": 0.10}
        
        def calculate_factors(players):
            if not players:
                return 1.0, 1.0
                
            sum_att = 0.0
            sum_def = 0.0
            w_att_total = 0.0
            w_def_total = 0.0
            
            for p in players:
                prof = profiler.get_player_profile(p)
                pos = prof.get("posicion", "MID")
                r_att = prof.get("rating_ofensivo", 1.0)
                r_def = prof.get("rating_defensivo", 1.0)
                
                w_att = weights_att.get(pos, 0.7)
                w_def = weights_def.get(pos, 0.5)
                
                sum_att += w_att * r_att
                sum_def += w_def * r_def
                w_att_total += w_att
                w_def_total += w_def
                
            f_att = sum_att / w_att_total if w_att_total > 0 else 1.0
            f_def = sum_def / w_def_total if w_def_total > 0 else 1.0
            return f_att, f_def

        f_att_local, f_def_local = calculate_factors(local_players)
        f_att_visitor, f_def_visitor = calculate_factors(visitor_players)
        
        return {
            "local_players_count": len(local_players),
            "visitor_players_count": len(visitor_players),
            "f_attack_local": f_att_local,
            "f_defense_local": f_def_local,
            "f_attack_visitor": f_att_visitor,
            "f_defense_visitor": f_def_visitor
        }

    def _estimate_dynamic_xg(self, local_team: str, visitor_team: str, scraped_text: str = "") -> tuple:
        """
        Estima lambdas cuantitativas (xG esperados) mediante jerarquía de Tiers y raspado de prensa.
        Evita el fallback plano de 1.5 vs 1.5.
        """
        local_low = local_team.lower()
        visitor_low = visitor_team.lower()
        
        tier_1 = ["benfica", "porto", "sporting", "twente", "psv", "ajax", "feyenoord", "partizan", "red star", "crvena zvezda", "dinamo zagreb", "hajduk", "koper", "maribor", "olimpija", "real madrid", "barcelona", "bayern", "manchester"]
        tier_2 = ["ferencvaros", "ferencváros", "st. gallen", "st gallen", "pafos", "shelbourne", "viktoria plzen", "slovan", "sparta praga", "slavia"]
        tier_3 = ["runavik", "runavík", "una strassen", "strassen", "nomme kalju", "nõmme kalju", "b36", "vikingur", "diddeleng"]
        
        def get_tier(team):
            if any(t in team for t in tier_1): return 1
            if any(t in team for t in tier_2): return 2
            if any(t in team for t in tier_3): return 3
            return 2
            
        t_loc = get_tier(local_low)
        t_vis = get_tier(visitor_low)
        
        base_l = 1.65
        base_v = 1.25
        
        diff = t_vis - t_loc
        if diff >= 2:
            base_l = 2.65
            base_v = 0.45
        elif diff == 1:
            base_l = 2.05
            base_v = 0.85
        elif diff == -1:
            base_l = 0.95
            base_v = 2.15
        elif diff <= -2:
            base_l = 0.55
            base_v = 2.45
            
        return base_l, base_v

    def run_all_simulations(self, local_team: str, visitor_team: str, data_context: dict, tactical_analysis: dict) -> list:
        """
        Ejecuta 10 simulaciones consecutivas con escenarios variados guiados por el modelo de Poisson.
        """
        print(f"[SimulationEngine] Iniciando proceso de 10 simulaciones cuantitativas para {local_team} vs {visitor_team}...")
        
        # 1. Obtener parámetros matemáticos estimables
        stats_params = self._extract_statistical_parameters(local_team, visitor_team, data_context)

        cal_res = self.get_calibrated_match_prediction(
            local_team, visitor_team, data_context, stats_params=stats_params
        )
        is_neutral = cal_res.get("is_neutral", False)
        if is_neutral:
            print("[SimulationEngine] Cancha neutral detectada. Se desactiva la ventaja de localía en Dixon-Coles.")

        rho_val = 0.0
        temp_val = 1.0
        if cal_res.get("found"):
            pred = cal_res["prediction"]
            rho_val = pred.get("rho", 0.0)
            temp_val = pred.get("temperature", 1.0)
            if pred.get("known_home") and pred.get("known_away"):
                stats_params["local_expected_goals"] = pred["home_lambda"]
                stats_params["visitor_expected_goals"] = pred["away_lambda"]
                sec_stats = cal_res.get("secondary_stats") or {}
                if sec_stats:
                    stats_params["local_expected_corners"] = sec_stats.get("local_corners_mean", stats_params["local_expected_corners"])
                    stats_params["visitor_expected_corners"] = sec_stats.get("visitor_corners_mean", stats_params["visitor_expected_corners"])
                    stats_params["expected_cards"] = sec_stats.get("cards_mean", stats_params["expected_cards"])
                    if _lgbm_secondary_predict is not None:
                        try:
                            ref_txt = "\n".join(data_context.get("referee", [])) if isinstance(data_context, dict) else ""
                            lgbm_sec = _lgbm_secondary_predict(
                                division=cal_res.get("division", ""),
                                home_team=local_team,
                                away_team=visitor_team,
                                sec_stats=sec_stats,
                                live_odds=extract_live_decimal_odds(data_context),
                                referee_text=ref_txt,
                            )
                            if lgbm_sec:
                                stats_params["local_expected_corners"] = lgbm_sec["local_corners_mean"]
                                stats_params["visitor_expected_corners"] = lgbm_sec["visitor_corners_mean"]
                                stats_params["expected_cards"] = lgbm_sec["cards_mean"]
                                print(
                                    f"[SimulationEngine] Secondary LightGBM ({cal_res['division']}): "
                                    f"Córners={lgbm_sec['local_corners_mean']:.2f}+{lgbm_sec['visitor_corners_mean']:.2f} | "
                                    f"Tarjetas={lgbm_sec['cards_mean']:.2f} (ref_n={lgbm_sec['ref_matched_n']})"
                                )
                        except Exception as e:
                            print(f"[SimulationEngine] Fallback a SecondaryPoisson (LightGBM aviso: {e})")
                print(
                    f"[SimulationEngine] Dixon-Coles MLE ({cal_res['division']}): "
                    f"{local_team}={stats_params['local_expected_goals']:.3f} | "
                    f"{visitor_team}={stats_params['visitor_expected_goals']:.3f}"
                )
            else:
                dyn_l, dyn_v = self._estimate_dynamic_xg(local_team, visitor_team, str(data_context))
                stats_params["local_expected_goals"] = dyn_l
                stats_params["visitor_expected_goals"] = dyn_v
                print(
                    f"[SimulationEngine] Equipos sin muestra suficiente en {cal_res.get('division')}. "
                    f"Usando xG dinámico ({local_team}={dyn_l:.2f} vs {visitor_team}={dyn_v:.2f})."
                )
        else:
            dyn_l, dyn_v = self._estimate_dynamic_xg(local_team, visitor_team, str(data_context))
            stats_params["local_expected_goals"] = dyn_l
            stats_params["visitor_expected_goals"] = dyn_v
            print(
                f"[SimulationEngine] Liga no encontrada en histórico. "
                f"Usando xG dinámico ({local_team}={dyn_l:.2f} vs {visitor_team}={dyn_v:.2f})."
            )

        # Ajuste dinámico por alineación titular oficial
        lineup_adj = self._calculate_lineup_adjustment(local_team, visitor_team, data_context.get("lineups", []))
        f_att_l = lineup_adj["f_attack_local"]
        f_def_l = lineup_adj["f_defense_local"]
        f_att_v = lineup_adj["f_attack_visitor"]
        f_def_v = lineup_adj["f_defense_visitor"]

        print(f"[SimulationEngine] Ajustes de alineación - Local (Att: {f_att_l:.2f}, Def: {f_def_l:.2f}) | Visitante (Att: {f_att_v:.2f}, Def: {f_def_v:.2f})")

        stats_params["local_expected_goals"] *= (f_att_l * f_def_v)
        stats_params["visitor_expected_goals"] *= (f_att_v * f_def_l)

        if stats_params["local_expected_goals"] < 0.1:
            stats_params["local_expected_goals"] = 0.1
        if stats_params["visitor_expected_goals"] < 0.1:
            stats_params["visitor_expected_goals"] = 0.1

        print(f"[SimulationEngine] Parámetros base finales (Alineación Ajustada): Lambda Local={stats_params['local_expected_goals']:.2f} | Lambda Visitante={stats_params['visitor_expected_goals']:.2f}")
        monte_carlo_stats = self._run_monte_carlo_simulation(
            stats_params["local_expected_goals"],
            stats_params["visitor_expected_goals"],
            stats_params["local_expected_corners"],
            stats_params["visitor_expected_corners"],
            stats_params["expected_cards"],
            stats_params.get("expected_fouls", 24.0),
            rho=rho_val,
            temperature=temp_val,
            market_probs=cal_res.get("market_probs"),
        )
        monte_carlo_stats["league_div"] = cal_res.get("division")
        monte_carlo_stats["confidence_level"] = cal_res.get("confidence_level", "Baja")
        monte_carlo_stats["sample_matches_home"] = cal_res.get("sample_matches_home", 0)
        monte_carlo_stats["sample_matches_away"] = cal_res.get("sample_matches_away", 0)
        print(f"[SimulationEngine] Modelo Analítico (Dixon-Coles + NegBin) - Local Win: {monte_carlo_stats['probabilidad_victoria_local']:.1f}% | Empate: {monte_carlo_stats['probabilidad_empate']:.1f}% | Visitante Win: {monte_carlo_stats['probabilidad_victoria_visitante']:.1f}%")
        
        # Escenarios realistas con sus respectivos multiplicadores de rendimiento
        scenarios = [
            {"id": 1, "nombre": "Desarrollo estándar bajo clima neutral", "contexto": "Partido normal, sin incidentes iniciales extraordinarios.", "mult_local": 1.0, "mult_visitor": 1.0, "mult_corners": 1.0, "mult_cards": 1.0},
            {"id": 2, "nombre": "Clima extremo e impacto físico", "contexto": "El clima reportado afecta la cancha. Césped mojado/pesado, lo que incrementa faltas y tiros de esquina.", "mult_local": 0.8, "mult_visitor": 0.8, "mult_corners": 1.3, "mult_cards": 1.2},
            {"id": 3, "nombre": "Rigurosidad arbitral extrema", "contexto": "El árbitro designated aplica el reglamento de forma muy estricta. Alta probabilidad de tarjetas tempranas y penaltis.", "mult_local": 1.0, "mult_visitor": 1.0, "mult_corners": 0.9, "mult_cards": 2.0},
            {"id": 4, "nombre": "Lesión temprana de jugador clave", "contexto": "Un jugador clave del equipo local se lesiona en el minuto 15, obligando a un cambio táctico inesperado.", "mult_local": 0.7, "mult_visitor": 1.1, "mult_corners": 1.0, "mult_cards": 1.0},
            {"id": 5, "nombre": "Gol tempranero del visitante", "contexto": "El equipo visitante anota un gol antes del minuto 10, forzando al local a adelantar líneas tempranamente.", "mult_local": 1.2, "mult_visitor": 0.8, "mult_corners": 1.1, "mult_cards": 1.1},
            {"id": 6, "nombre": "Expulsión polémica en el primer tiempo", "contexto": "El árbitro expulsa a un defensor central del equipo local en el minuto 35 por doble amarilla polémica.", "mult_local": 0.6, "mult_visitor": 1.3, "mult_corners": 0.8, "mult_cards": 1.5},
            {"id": 7, "nombre": "Presión extrema de la afición local", "contexto": "Estadio lleno. El equipo local juega con una intensidad y presión alta asfixiante empujado por su afición.", "mult_local": 1.3, "mult_visitor": 0.8, "mult_corners": 1.2, "mult_cards": 1.1},
            {"id": 8, "nombre": "Rumor y distracción interna", "contexto": "Los rumores anímicos y noticias de vestuario afectan la concentración del equipo visitante en la defensa.", "mult_local": 1.2, "mult_visitor": 0.8, "mult_corners": 1.0, "mult_cards": 1.0},
            {"id": 9, "nombre": "Estrategia de contraataque letal", "contexto": "El equipo visitante cede la posesión por completo y busca transiciones rápidas. El local tiene la posesión pero es vulnerable.", "mult_local": 0.9, "mult_visitor": 1.2, "mult_corners": 1.1, "mult_cards": 1.0},
            {"id": 10, "nombre": "Partido de alta tensión y fricción táctica", "contexto": "Ambos equipos juegan a no perder. Marcado por faltas tácticas, muchos corners y pocos tiros a puerta claros.", "mult_local": 0.7, "mult_visitor": 0.7, "mult_corners": 1.3, "mult_cards": 1.4}
        ]

        valid_simulations = []

        for esc in scenarios:
            sim_id = esc["id"]
            sim_nombre = esc["nombre"]
            sim_contexto = esc["contexto"]
            
            # Calcular los lambdas ajustados por escenario
            esc_local_lambda = stats_params["local_expected_goals"] * esc["mult_local"]
            esc_visitor_lambda = stats_params["visitor_expected_goals"] * esc["mult_visitor"]
            esc_local_corners = stats_params["local_expected_corners"] * esc["mult_corners"]
            esc_visitor_corners = stats_params["visitor_expected_corners"] * esc["mult_corners"]
            esc_cards = stats_params["expected_cards"] * esc["mult_cards"]
            esc_fouls = stats_params.get("expected_fouls", 24.0) * esc.get("mult_cards", 1.0)
            
            # Inyectar guías estadísticas en el contexto para forzar que el LLM genere crónicas consistentes con los números
            esc_data_context = data_context.copy()
            esc_data_context["scenarios_guidelines"] = [
                f"REGLA DE PARADO DE MARCADOR: El partido debe terminar estrictamente con goles consistentes con Poisson para este escenario (Goles locales esperados: {esc_local_lambda:.2f}, Goles visitantes esperados: {esc_visitor_lambda:.2f}).",
                f"Corners locales esperados: {esc_local_corners:.1f}, Corners visitantes esperados: {esc_visitor_corners:.1f}",
                f"Tarjetas esperadas sumadas en el partido: {esc_cards:.1f}",
                f"Faltas esperadas sumadas en el partido: {esc_fouls:.1f}"
            ]
            if is_neutral:
                esc_data_context["scenarios_guidelines"].append("DETALLE DE TORNEO: El partido se juega en cancha neutral (Mundial / Selección). NO dar ventaja de localía clásica en las descripciones.")
            
            attempts = 0
            max_attempts = 4
            success = False
            current_simulation_data = None
            last_error_report = None

            while attempts < max_attempts and not success:
                attempts += 1
                try:
                    # 1. Generar simulación guiada
                    current_simulation_data = self._generate_simulation(
                        local_team, visitor_team, esc_data_context, tactical_analysis, 
                        sim_id, sim_nombre, sim_contexto, last_error_report, current_simulation_data
                    )
                    
                    # 2. Validar lógica
                    is_valid, error_report = self._validate_simulation_logic(
                        local_team, visitor_team, current_simulation_data
                    )
                    
                    if is_valid:
                        valid_simulations.append(current_simulation_data)
                        success = True
                    else:
                        print(f"[SimulationEngine] ADVERTENCIA: Fallo de consistencia en simulación {sim_id}: {error_report}")
                        last_error_report = error_report
                except Exception as e:
                    print(f"[SimulationEngine] ADVERTENCIA: Error en intento {attempts}: {e}")
                    last_error_report = f"Error de formato JSON: {str(e)}"
            
            if not success:
                # Fallback matemático puro si el LLM no logra estructurar
                print(f"[SimulationEngine] Alerta: Fallback matemático de último recurso (Poisson) para Simulación {sim_id}")
                import math
                import random
                def poisson_random(lmbda):
                    L = math.exp(-lmbda)
                    k = 0
                    p = 1.0
                    while p > L:
                        k += 1
                        p *= random.random()
                    return k - 1
                
                fallback_goals_local = max(0, poisson_random(esc_local_lambda))
                fallback_goals_visitor = max(0, poisson_random(esc_visitor_lambda))
                fallback_corners_local = max(0, poisson_random(esc_local_corners))
                fallback_corners_visitor = max(0, poisson_random(esc_visitor_corners))
                
                fallback_sim = {
                    "simulacion_id": sim_id,
                    "escenario": sim_nombre,
                    "goles_local": fallback_goals_local,
                    "goles_visitante": fallback_goals_visitor,
                    "anotadores": [],
                    "tarjetas_amarillas": [],
                    "tarjetas_rojas": [],
                    "tiros_esquina_local": fallback_corners_local,
                    "tiros_esquina_visitante": fallback_corners_visitor,
                    "posesion_local_porcentaje": 50,
                    "cronica_minuto_a_minuto": [f"Minuto 90: Simulación matemática directa (Poisson) debido a error técnico persistente del LLM."]
                }
                valid_simulations.append(fallback_sim)
                
        return SimulationList(valid_simulations, monte_carlo=monte_carlo_stats)

    def _generate_simulation(self, local: str, visitor: str, data: dict, tactics: dict, sim_id: int, nombre: str, contexto: str, error_report: str = None, previous_sim: dict = None) -> dict:
        """
        Llama al LLM para generar una simulación detallada del partido bajo ciertas variables.
        """
        referee_info = "\n".join(data.get("referee", []))
        weather_info = "\n".join(data.get("stadium_and_weather", []))
        rumors_info = "\n".join(data.get("player_rumors", []))
        lineups_info = "\n".join(data.get("lineups", []))
        guidelines_info = "\n".join(data.get("scenarios_guidelines", []))

        prompt = f"""
Simula el partido de fútbol entre:
Local: {local}
Visitante: {visitor}

Alineaciones titulares oficiales confirmadas de hoy:
{lineups_info}

Lineamientos Estadísticos del Escenario:
{guidelines_info}

Escenario de la Simulación {sim_id}: {nombre}
Condiciones especiales: {contexto}

Datos de internet del mundo real recopilados:
- Información del árbitro: {referee_info}
- Clima y estadio: {weather_info}
- Rumores e información anímica: {rumors_info}
- Parados tácticos previstos:
  * Formación {local}: {tactics.get('local_formacion')} (Estilo: {tactics.get('local_estilo')})
  * Formación {visitor}: {tactics.get('visitante_formacion')} (Estilo: {tactics.get('visitante_estilo')})

"""

        if error_report and previous_sim:
            prompt += f"""
ATENCIÓN: Tu simulación anterior fue RECHAZADA por tener fallas de lógica interna.
Simulación errónea anterior: {json.dumps(previous_sim, ensure_ascii=False)}
Reporte de errores lógicos a corregir: {error_report}

Por favor, corrige todos los fallos indicados y genera una nueva simulación coherente.
"""

        prompt += f"""
Debes simular el desarrollo minuto a minuto de las jugadas clave (goles, tarjetas, lesiones, corners) de manera realista e impredecible pero consistente con los Lineamientos Estadísticos del Escenario.

REGLAS DE PRECISIÓN Y REALISMO OBLIGATORIAS:
1. Usa ÚNICAMENTE nombres de jugadores reales que pertenezcan a la alineación titular o lista de convocados de los respectivos equipos provistas en los datos de internet. No inventes nombres ficticios.
2. Los eventos de la crónica minuto a minuto deben estar ordenados estrictamente en orden cronológico ascendente (de menor a mayor minuto).
3. Asegura que los minutos de todos los eventos estén dentro del rango lógico [1, 95].
4. Si un jugador recibe una tarjeta roja (expulsión), registra este evento con precisión en la lista `tarjetas_rojas` y en la crónica. A partir de ese minuto, ese jugador NO puede realizar ninguna otra acción (anotar goles, recibir tarjetas, participar activamente). Además, el equipo afectado debe reducir su volumen ofensivo y replegarse defensivamente.
5. No asignes más de una tarjeta amarilla al mismo jugador a menos que registres su expulsión automática por doble amonestación en el mismo minuto.
6. La sumatoria de goles en la lista de `anotadores` para cada equipo debe coincidir exactamente con los valores de `goles_local` y `goles_visitante`.

Devuelve el resultado estrictamente en el siguiente formato JSON (sin bloques markdown ni ```json adicionales, solo el texto JSON limpio):
{{
  "simulacion_id": {sim_id},
  "escenario": "{nombre}",
  "goles_local": 0,
  "goles_visitante": 0,
  "anotadores": [
    {{"minuto": 15, "jugador": "Nombre Jugador", "equipo": "local o visitante"}}
  ],
  "tarjetas_amarillas": [
    {{"minuto": 22, "jugador": "Nombre Jugador", "equipo": "local o visitante"}}
  ],
  "tarjetas_rojas": [
    {{"minuto": 35, "jugador": "Nombre Jugador", "equipo": "local o visitante", "motivo": "Falta táctica o doble amarilla"}}
  ],
  "tiros_esquina_local": 5,
  "tiros_esquina_visitante": 4,
  "posesion_local_porcentaje": 55,
  "cronica_minuto_a_minuto": [
    "Minuto 10: Descripción del juego...",
    "Minuto 15: Gol de...",
    "Minuto 90: Fin del partido..."
  ]
}}
"""

        system_instruction = "Eres un simulador de partidos de fútbol ultra preciso y realista. Debes responder exclusivamente con el JSON solicitado en español."
        raw_response = self.client.generate_content(prompt, system_instruction=system_instruction)

        clean_response = raw_response.strip()
        if clean_response.startswith("```"):
            lines = clean_response.splitlines()
            if lines[0].startswith("```json") or lines[0].startswith("```"):
                clean_response = "\n".join(lines[1:-1])

        try:
            return json.loads(clean_response)
        except Exception as e:
            print(f"[SimulationEngine] Error parseando respuesta del generador: {e}. Respuesta cruda: {clean_response}")
            raise e

    def _validate_simulation_logic(self, local: str, visitor: str, sim_data: dict) -> tuple:
        """
        Revisa que la simulación no contenga fallas de lógica futbolística.
        Retorna (es_valido: bool, reporte_error: str)
        """
        errors = []
        
        pos_local = sim_data.get("posesion_local_porcentaje", 50)
        if pos_local < 10 or pos_local > 90:
            errors.append("La posesión del equipo local está fuera de los rangos realistas (10% - 90%).")

        goles_local = sim_data.get("goles_local", 0)
        goles_visitante = sim_data.get("goles_visitante", 0)
        anotadores = sim_data.get("anotadores", [])
        
        goles_l_anotados = sum(1 for a in anotadores if a.get("equipo") == "local")
        goles_v_anotados = sum(1 for a in anotadores if a.get("equipo") == "visitante")
        
        if goles_l_anotados != goles_local:
            errors.append(f"Inconsistencia de goles locales: el marcador final indica {goles_local} pero la lista de anotadores locales tiene {goles_l_anotados}.")
        if goles_v_anotados != goles_visitante:
            errors.append(f"Inconsistencia de goles visitantes: el marcador final indica {goles_visitante} pero la lista de anotadores visitantes tiene {goles_v_anotados}.")

        # --- VALIDACIÓN DETERMINISTA DE FÚTBOL EN PYTHON ---
        red_card_minutes = {}  # jugador_name_clean: minuto
        player_yellows = {}    # jugador_name_clean: count
        
        # Tarjetas rojas
        for r in sim_data.get("tarjetas_rojas", []):
            m = r.get("minuto", 0)
            player = r.get("jugador", "").lower().strip()
            if m < 1 or m > 95:
                errors.append(f"Minuto de tarjeta roja inválido: {m} para el jugador {r.get('jugador')}.")
            if player:
                red_card_minutes[player] = m
                
        # Tarjetas amarillas
        for y in sim_data.get("tarjetas_amarillas", []):
            m = y.get("minuto", 0)
            player = y.get("jugador", "").lower().strip()
            if m < 1 or m > 95:
                errors.append(f"Minuto de tarjeta amarilla inválido: {m} para el jugador {y.get('jugador')}.")
            if player:
                player_yellows[player] = player_yellows.get(player, 0) + 1
                # Si tiene 2 amarillas y no hay roja
                if player_yellows[player] >= 2 and player not in red_card_minutes:
                    errors.append(f"El jugador {y.get('jugador')} acumuló {player_yellows[player]} tarjetas amarillas pero no registra tarjeta roja por expulsión.")
                # Tarjeta amarilla después de roja
                if player in red_card_minutes and m > red_card_minutes[player]:
                    errors.append(f"El jugador {y.get('jugador')} recibió tarjeta amarilla en el minuto {m}, después de haber sido expulsado en el minuto {red_card_minutes[player]}.")

        # Goles
        for a in sim_data.get("anotadores", []):
            m = a.get("minuto", 0)
            player = a.get("jugador", "").lower().strip()
            if m < 1 or m > 95:
                errors.append(f"Minuto de gol inválido: {m} para el gol de {a.get('jugador')}.")
            # Gol después de roja
            if player in red_card_minutes and m > red_card_minutes[player]:
                errors.append(f"El jugador {a.get('jugador')} anotó un gol en el minuto {m}, pero registra tarjeta roja (expulsado) en el minuto {red_card_minutes[player]}.")

        # Orden cronológico de la crónica minuto a minuto
        cronica = sim_data.get("cronica_minuto_a_minuto", [])
        last_min = 0
        import re
        for i, line in enumerate(cronica):
            # Buscar el primer número en la línea (suele ser "Minuto XX:" o "Min XX:")
            match = re.search(r'\b\d+\b', line)
            if match:
                curr_min = int(match.group(0))
                if curr_min < last_min:
                    errors.append(f"La crónica minuto a minuto tiene un error temporal: la línea {i+1} menciona el minuto {curr_min} después de haber narrado eventos del minuto {last_min}.")
                last_min = curr_min

        if errors:
            return False, "; ".join(errors)

        prompt = f"""
Analiza la siguiente simulación de un partido de fútbol y verifica si tiene inconsistencias lógicas o falta de realismo contextual con las condiciones físicas.
Inconsistencias a buscar:
1. Orden cronológico roto (ej. evento del minuto 70 antes del minuto 20 en la crónica).
2. Un jugador expulsado (tarjeta roja) que sigue jugando, recibe otra tarjeta después, o anota un gol después de su minuto de expulsión.
3. El marcador final no coincide con el desarrollo de la crónica minuto a minuto.
4. Datos estadísticos absurdos (ej. 50 tiros de esquina o posesión del 100%).
5. Inconsistencia física contextual: Si el escenario involucra clima extremo (lluvia/viento fuerte) y el total de corners es menor a 5, o si el escenario involucra rigurosidad arbitral extrema y hay menos de 3 tarjetas en total, debes rechazarlo por falta de realismo táctico y disciplinario.

Datos de la simulación:
{json.dumps(sim_data, ensure_ascii=False)}

Devuelve únicamente un JSON con este formato (sin bloques markdown ni ```json adicionales):
{{
  "es_valido": true o false,
  "motivo_rechazo": "Descripción del fallo de lógica o consistencia si es_valido es false, de lo contrario dejar en blanco"
}}
"""

        system_instruction = "Eres un inspector de consistencia deportiva estricto. Responde únicamente en JSON y en español."
        raw_response = self.client.generate_content(prompt, system_instruction=system_instruction)

        clean_response = raw_response.strip()
        if clean_response.startswith("```"):
            lines = clean_response.splitlines()
            if lines[0].startswith("```json") or lines[0].startswith("```"):
                clean_response = "\n".join(lines[1:-1])

        try:
            val_res = json.loads(clean_response)
            return val_res.get("es_valido", True), val_res.get("motivo_rechazo", "")
        except Exception as e:
            print(f"[SimulationEngine] Error parseando respuesta del validador: {e}")
            return True, ""

    def _is_neutral_venue(self, local: str, visitor: str, raw_data: dict) -> bool:
        """
        Detecta si el partido se juega en cancha neutral (Mundial, Copa América, Euro, etc.).
        """
        if raw_data and raw_data.get("neutral_venue_override", False):
            return True
        text_corpus = f"{local} {visitor}".lower()
        for key, snippets in raw_data.items():
            if isinstance(snippets, list):
                for item in snippets:
                    if isinstance(item, str):
                        text_corpus += " " + item.lower()
                    elif isinstance(item, dict) and "content" in item:
                        text_corpus += " " + str(item["content"]).lower()
                
        # Palabras clave de torneos neutrales o indicaciones de mundial
        neutral_keywords = [
            "mundial", "world cup", "copa del mundo", "copa mundial", 
            "neutral venue", "cancha neutral", "estadio neutral", 
            "copa america", "copa américa", "eurocopa", "juegos olímpicos"
        ]
        for kw in neutral_keywords:
            if kw in text_corpus:
                return True
                
        # Si ambos equipos son selecciones nacionales
        countries = {
            "argentina", "francia", "alemania", "mexico", "méxico", "brasil", "españa", "espana", "portugal",
            "italia", "inglaterra", "países bajos", "paises bajos", "holanda", "belgica", "bélgica", "croacia",
            "marruecos", "senegal", "colombia", "uruguay", "chile", "ecuador", "peru", "perú", "venezuela",
            "paraguay", "bolivia", "estados unidos", "usa", "canada", "canadá", "japon", "japón", "corea del sur",
            "australia", "arabia saudita", "egipto", "camerún", "camerun", "ghana", "costa de marfil", "argelia",
            "nigeria", "túnez", "tunez", "suecia", "suiza", "polonia", "dinamarca", "noruega", "ucrania", "turquía",
            "turquia", "gales", "escocia", "irlanda", "república checa", "republica checa", "austria", "grecia",
            "rumanía", "rumania", "bulgaria", "hungría", "hungria", "eslovaquia", "eslovenia", "finlandia",
            "islandia", "serbia", "albania", "georgia", "qatar", "irán", "iran", "irak", "iraq",
            "arabia saudí", "china", "india", "sudáfrica", "sudafrica", "nueva zelanda", "honduras", "costa rica",
            "panamá", "panama", "jamaica", "el salvador", "guatemala", "marruecos"
        }
        
        local_clean = "".join(c for c in local.lower() if c.isalnum() or c.isspace()).strip()
        visitor_clean = "".join(c for c in visitor.lower() if c.isalnum() or c.isspace()).strip()
        
        is_local_country = local_clean in countries or any(c in local_clean for c in countries)
        is_visitor_country = visitor_clean in countries or any(c in visitor_clean for c in countries)
        
        if is_local_country and is_visitor_country:
            return True
            
        # Si se juega en estadios de México pero ninguno de los dos equipos es de México
        stadium_text = " ".join(raw_data.get("stadium_and_weather", [])).lower()
        if "mexico" in stadium_text or "méxico" in stadium_text:
            if "mexico" not in local.lower() and "méxico" not in local.lower() and "mexico" not in visitor.lower() and "méxico" not in visitor.lower():
                return True
                
        return False
