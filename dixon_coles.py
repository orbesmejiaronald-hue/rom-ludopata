import json
import math
import os
import re
import unicodedata
from datetime import datetime
from typing import Optional

import numpy as np
from scipy.optimize import brentq, minimize


def calculate_tau(x: int, y: int, lmbda: float, mu: float, rho: float) -> float:
    """
    Factor de corrección de Dixon-Coles para marcadores con baja anotación.
    Garantiza que el valor de retorno sea estrictamente positivo.
    """
    if x == 0 and y == 0:
        val = 1.0 - lmbda * mu * rho
    elif x == 1 and y == 0:
        val = 1.0 + mu * rho
    elif x == 0 and y == 1:
        val = 1.0 + lmbda * rho
    elif x == 1 and y == 1:
        val = 1.0 - rho
    else:
        val = 1.0
    return max(1e-8, val)


def d_ln_tau_d_lambda(x: int, y: int, lmbda: float, mu: float, rho: float) -> float:
    tau = calculate_tau(x, y, lmbda, mu, rho)
    if tau < 1e-6:
        tau = 1e-6
    if x == 0 and y == 0:
        return -mu * rho / tau
    elif x == 0 and y == 1:
        return rho / tau
    else:
        return 0.0


def d_ln_tau_d_mu(x: int, y: int, lmbda: float, mu: float, rho: float) -> float:
    tau = calculate_tau(x, y, lmbda, mu, rho)
    if tau < 1e-6:
        tau = 1e-6
    if x == 0 and y == 0:
        return -lmbda * rho / tau
    elif x == 1 and y == 0:
        return rho / tau
    else:
        return 0.0


def d_ln_tau_d_rho(x: int, y: int, lmbda: float, mu: float, rho: float) -> float:
    tau = calculate_tau(x, y, lmbda, mu, rho)
    if tau < 1e-6:
        tau = 1e-6
    if x == 0 and y == 0:
        return -lmbda * mu / tau
    elif x == 1 and y == 0:
        return mu / tau
    elif x == 0 and y == 1:
        return lmbda / tau
    elif x == 1 and y == 1:
        return -1.0 / tau
    else:
        return 0.0


def log_poisson(k: int, lmbda: float) -> float:
    if lmbda <= 0:
        return -100.0
    return -lmbda + k * math.log(lmbda) - math.lgamma(k + 1)


def power_devig(odds_h: float, odds_d: float, odds_a: float) -> tuple[float, float, float]:
    """Elimina el margen de la casa usando el método Power para corregir el favorite-longshot bias."""
    inv = (1.0 / float(odds_h), 1.0 / float(odds_d), 1.0 / float(odds_a))
    total = sum(inv)
    if total <= 1.0 + 1e-9:
        return (inv[0] / total, inv[1] / total, inv[2] / total)
    try:
        alpha = brentq(lambda a: (inv[0] ** a) + (inv[1] ** a) + (inv[2] ** a) - 1.0, 0.01, 5.0)
        p = (inv[0] ** alpha, inv[1] ** alpha, inv[2] ** alpha)
        s = p[0] + p[1] + p[2]
        return (p[0] / s, p[1] / s, p[2] / s)
    except Exception:
        return (inv[0] / total, inv[1] / total, inv[2] / total)


def american_to_decimal(moneyline) -> Optional[float]:
    """Convierte cuota americana (+150, -120, 'EVEN') o decimal a cuota decimal (>1.0)."""
    if moneyline is None:
        return None
    if isinstance(moneyline, str):
        s = moneyline.strip().upper()
        if not s:
            return None
        if s in ("EVEN", "EV", "PK"):
            return 2.0
        try:
            val = float(s)
        except ValueError:
            return None
    elif isinstance(moneyline, (int, float)):
        val = float(moneyline)
    else:
        return None

    if math.isnan(val) or math.isinf(val) or val == 0:
        return None
    if val >= 100.0:
        return round(1.0 + val / 100.0, 4)
    if val <= -100.0:
        return round(1.0 + 100.0 / abs(val), 4)
    if 1.01 < val < 100.0:
        return round(val, 4)
    return None


def apply_temperature(probs: tuple[float, float, float], temperature: float = 1.0) -> tuple[float, float, float]:
    """Aplica escalado de temperatura en espacio logarítmico y renormaliza a suma 1.0."""
    t = max(0.2, float(temperature))
    if abs(t - 1.0) < 1e-9:
        s = probs[0] + probs[1] + probs[2]
        return (probs[0] / s, probs[1] / s, probs[2] / s) if s > 0 else (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)
    inv_t = 1.0 / t
    raw = (
        max(probs[0], 1e-12) ** inv_t,
        max(probs[1], 1e-12) ** inv_t,
        max(probs[2], 1e-12) ** inv_t,
    )
    s = raw[0] + raw[1] + raw[2]
    return (raw[0] / s, raw[1] / s, raw[2] / s)


def blend_probabilities(
    p_model: tuple[float, float, float],
    p_market: tuple[float, float, float],
    weight_model: float = 0.05,
) -> tuple[float, float, float]:
    """Combina probabilidades en espacio log-lineal (geometric pooling)."""
    w_m = min(max(float(weight_model), 0.0), 1.0)
    w_k = 1.0 - w_m
    raw = (
        (max(p_model[0], 1e-12) ** w_m) * (max(p_market[0], 1e-12) ** w_k),
        (max(p_model[1], 1e-12) ** w_m) * (max(p_market[1], 1e-12) ** w_k),
        (max(p_model[2], 1e-12) ** w_m) * (max(p_market[2], 1e-12) ** w_k),
    )
    s = raw[0] + raw[1] + raw[2]
    return (raw[0] / s, raw[1] / s, raw[2] / s)


def compute_dixon_coles_matrix(lmbda: float, mu_away: float, rho: float, max_goals: int = 10) -> np.ndarray:
    """Calcula la matriz normalizada de marcadores (max_goals x max_goals) con corrección tau."""
    lam = max(1e-6, float(lmbda))
    mu_a = max(1e-6, float(mu_away))
    g = np.arange(max_goals)
    fact = np.array([math.factorial(k) for k in g], dtype=np.float64)
    px = np.exp(-lam) * (lam ** g) / fact
    py = np.exp(-mu_a) * (mu_a ** g) / fact
    mat = np.outer(px, py)
    mat[0, 0] *= max(1e-8, 1.0 - lam * mu_a * rho)
    mat[0, 1] *= max(1e-8, 1.0 + lam * rho)
    mat[1, 0] *= max(1e-8, 1.0 + mu_a * rho)
    mat[1, 1] *= max(1e-8, 1.0 - rho)
    total = float(np.sum(mat))
    if total > 0.0:
        mat /= total
    return mat


class DixonColesModel:
    """Modelo Dixon-Coles ajustado por Máxima Verosimilitud Ponderada (L-BFGS-B + L2)."""

    EXACT_MAPPINGS = {
        "manchester united": "man united",
        "man utd": "man united",
        "manchester city": "man city",
        "man city": "man city",
        "athletic club": "athletic bilbao",
        "athletic": "athletic bilbao",
        "ath bilbao": "athletic bilbao",
        "bilbao": "athletic bilbao",
        "ath madrid": "atletico madrid",
        "atletico": "atletico madrid",
        "atletico madrid": "atletico madrid",
        "atletico de madrid": "atletico madrid",
        "celta": "celta vigo",
        "celta vigo": "celta vigo",
        "real betis": "real betis",
        "betis": "real betis",
        "espanol": "espanyol",
        "espanyol": "espanyol",
        "depor": "deportivo",
        "real madrid": "real madrid",
        "real sociedad": "real sociedad",
        "sociedad": "real sociedad",
        "rayo": "rayo vallecano",
        "vallecano": "rayo vallecano",
        "rayo vallecano": "rayo vallecano",
        "sheffield utd": "sheffield united",
        "sheffield united": "sheffield united",
        "tottenham hotspur": "tottenham",
        "spurs": "tottenham",
        "west ham united": "west ham",
        "wolverhampton": "wolves",
        "wolverhampton wanderers": "wolves",
        "paris saint germain": "paris sg",
        "psg": "paris sg",
        "inter milan": "inter",
        "internazionale": "inter",
        "ac milan": "milan",
        "bayern munich": "bayern munich",
        "fc bayern munich": "bayern munich",
    }

    def __init__(self, phi: float = 0.0019, l2_reg: float = 0.75, temperature: float = 1.0, w_sot: float = 0.50):
        self.phi = float(phi)
        self.l2_reg = float(l2_reg)
        self.temperature = float(temperature)
        self.w_sot = float(w_sot)
        self.attacks: dict[str, float] = {}
        self.defenses: dict[str, float] = {}
        self.mu: float = 0.1
        self.home_adv_log: float = 0.25
        self.home_advantage: float = math.exp(self.home_adv_log)
        self.rho: float = -0.05
        self.default_attack: float = 0.0
        self.default_defense: float = 0.0
        self.teams: list[str] = []
        self.converged: bool = False

    def normalize_team(self, name: str) -> str:
        """Normaliza el nombre de un equipo sin colisiones por subcadenas."""
        if not name:
            return ""
        s = name.lower().strip()
        s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
        s = re.sub(r"[^\w\s]", " ", s)
        s = re.sub(r"\b(fc|cf|club|cd|ud|sd|de|the)\b", " ", s)
        s = re.sub(r"\s+", " ", s).strip()
        return self.EXACT_MAPPINGS.get(s, s)

    def fit(
        self,
        matches: list,
        learning_rate: float = 0.15,
        iterations: int = 150,
        phi: Optional[float] = None,
        l2_reg: Optional[float] = None,
        prev_model: Optional["DixonColesModel"] = None,
        reference_date: Optional[datetime] = None,
    ):
        """Calibra el modelo Dixon-Coles mediante MLE ponderado en el tiempo con L-BFGS-B."""
        if not matches:
            return

        phi_val = self.phi if phi is None else float(phi)
        l2_val = self.l2_reg if l2_reg is None else float(l2_reg)
        ref_dt = reference_date or datetime.now()

        parsed_matches = []
        teams_set = set()
        tot_hg = tot_ag = tot_hst = tot_ast = 0.0
        for m in matches:
            if m.get("home_goals") is None or m.get("away_goals") is None:
                continue
            h_norm = self.normalize_team(m.get("home", ""))
            a_norm = self.normalize_team(m.get("away", ""))
            if not h_norm or not a_norm:
                continue

            days_ago = float(m.get("days_ago", 0.0))
            if m.get("date"):
                try:
                    dt = datetime.strptime(m["date"], "%Y-%m-%d")
                    days_ago = max(0.0, float((ref_dt - dt).days))
                except ValueError:
                    pass

            hg_val = int(m["home_goals"])
            ag_val = int(m["away_goals"])
            hst_val = m.get("home_shots_target")
            ast_val = m.get("away_shots_target")
            hs_val = m.get("home_shots")
            as_val = m.get("away_shots")
            xh = xa = None
            if hst_val is not None and ast_val is not None:
                if hs_val is not None and as_val is not None:
                    xh = 0.85 * float(hst_val) + 0.15 * float(hs_val)
                    xa = 0.85 * float(ast_val) + 0.15 * float(as_val)
                else:
                    xh = float(hst_val)
                    xa = float(ast_val)
                tot_hg += hg_val
                tot_ag += ag_val
                tot_hst += xh
                tot_ast += xa

            parsed_matches.append(
                {
                    "home": h_norm,
                    "away": a_norm,
                    "home_goals": hg_val,
                    "away_goals": ag_val,
                    "hst": xh,
                    "ast": xa,
                    "days_ago": max(0.0, days_ago),
                }
            )
            teams_set.add(h_norm)
            teams_set.add(a_norm)

        if not parsed_matches:
            return

        recent_matches = [m for m in parsed_matches if m["days_ago"] <= 730.0]
        if len(recent_matches) >= 20:
            parsed_matches = recent_matches
            teams_set = {m["home"] for m in parsed_matches} | {m["away"] for m in parsed_matches}

        rate_h = (tot_hg / tot_hst) if tot_hst > 10.0 else 0.30
        rate_a = (tot_ag / tot_ast) if tot_ast > 10.0 else 0.30
        w_sot = self.w_sot

        self.teams = sorted(teams_set)
        n_teams = len(self.teams)
        team_to_idx = {t: i for i, t in enumerate(self.teams)}
        n_matches = len(parsed_matches)

        h_idx = np.empty(n_matches, dtype=np.int64)
        a_idx = np.empty(n_matches, dtype=np.int64)
        hg = np.empty(n_matches, dtype=np.int64)
        ag = np.empty(n_matches, dtype=np.int64)
        yh = np.empty(n_matches, dtype=np.float64)
        ya = np.empty(n_matches, dtype=np.float64)
        weights = np.empty(n_matches, dtype=np.float64)

        for i, m in enumerate(parsed_matches):
            h_idx[i] = team_to_idx[m["home"]]
            a_idx[i] = team_to_idx[m["away"]]
            hg[i] = m["home_goals"]
            ag[i] = m["away_goals"]
            if w_sot > 0.0 and m["hst"] is not None and m["ast"] is not None:
                yh[i] = (1.0 - w_sot) * m["home_goals"] + w_sot * (m["hst"] * rate_h)
                ya[i] = (1.0 - w_sot) * m["away_goals"] + w_sot * (m["ast"] * rate_a)
            else:
                yh[i] = float(m["home_goals"])
                ya[i] = float(m["away_goals"])
            d = m["days_ago"]
            weights[i] = 0.6 * math.exp(-0.0012 * d) + 0.4 * math.exp(-0.008 * d)

        log_fact_hg = np.array([math.lgamma(g + 1) for g in hg], dtype=np.float64)
        log_fact_ag = np.array([math.lgamma(g + 1) for g in ag], dtype=np.float64)

        mask_00 = (hg == 0) & (ag == 0)
        mask_01 = (hg == 0) & (ag == 1)
        mask_10 = (hg == 1) & (ag == 0)
        mask_11 = (hg == 1) & (ag == 1)

        x0 = np.zeros(2 * n_teams + 3, dtype=np.float64)
        if prev_model is not None and prev_model.teams:
            for t, idx in team_to_idx.items():
                x0[idx] = prev_model.attacks.get(t, prev_model.default_attack)
                x0[n_teams + idx] = prev_model.defenses.get(t, prev_model.default_defense)
            x0[2 * n_teams] = prev_model.mu
            x0[2 * n_teams + 1] = prev_model.home_adv_log
            x0[2 * n_teams + 2] = prev_model.rho
        else:
            mean_ag = max(float(np.average(ag, weights=weights)), 0.3)
            mean_hg = max(float(np.average(hg, weights=weights)), 0.3)
            x0[2 * n_teams] = math.log(mean_ag)
            x0[2 * n_teams + 1] = math.log(mean_hg / mean_ag)
            x0[2 * n_teams + 2] = -0.05

        bounds = [(-3.0, 3.0)] * (2 * n_teams) + [(-2.0, 2.0), (-1.0, 1.5), (-0.35, 0.35)]
        max_iter = max(200, int(iterations))

        def neg_log_lik_and_grad(params: np.ndarray) -> tuple[float, np.ndarray]:
            att = params[:n_teams]
            deff = params[n_teams : 2 * n_teams]
            mu = params[2 * n_teams]
            h_adv = params[2 * n_teams + 1]
            rho = params[2 * n_teams + 2]

            eta_h = np.clip(mu + h_adv + att[h_idx] + deff[a_idx], -10.0, 5.0)
            eta_a = np.clip(mu + att[a_idx] + deff[h_idx], -10.0, 5.0)
            lam = np.exp(eta_h)
            mu_a = np.exp(eta_a)

            tau = np.ones(n_matches, dtype=np.float64)
            dtau_dlam = np.zeros(n_matches, dtype=np.float64)
            dtau_dmua = np.zeros(n_matches, dtype=np.float64)
            dtau_drho = np.zeros(n_matches, dtype=np.float64)

            if np.any(mask_00):
                tau[mask_00] = 1.0 - lam[mask_00] * mu_a[mask_00] * rho
                dtau_dlam[mask_00] = -mu_a[mask_00] * rho
                dtau_dmua[mask_00] = -lam[mask_00] * rho
                dtau_drho[mask_00] = -lam[mask_00] * mu_a[mask_00]
            if np.any(mask_01):
                tau[mask_01] = 1.0 + lam[mask_01] * rho
                dtau_dlam[mask_01] = rho
                dtau_drho[mask_01] = lam[mask_01]
            if np.any(mask_10):
                tau[mask_10] = 1.0 + mu_a[mask_10] * rho
                dtau_dmua[mask_10] = rho
                dtau_drho[mask_10] = mu_a[mask_10]
            if np.any(mask_11):
                tau[mask_11] = 1.0 - rho
                dtau_drho[mask_11] = -1.0

            if np.any(tau <= 1e-8):
                grad_bad = np.zeros_like(params)
                grad_bad[2 * n_teams + 2] = 1e4 * np.sign(rho if rho != 0 else 1.0)
                return 1e12, grad_bad

            log_lik = weights * (
                np.log(tau)
                + yh * eta_h - lam - log_fact_hg
                + ya * eta_a - mu_a - log_fact_ag
            )

            d_eta_h = weights * (yh - lam + (dtau_dlam * lam) / tau)
            d_eta_a = weights * (ya - mu_a + (dtau_dmua * mu_a) / tau)
            d_rho = np.sum(weights * (dtau_drho / tau))

            mean_att = np.mean(att)
            mean_def = np.mean(deff)
            penalty = (
                1e3 * (mean_att ** 2)
                + 1e3 * (mean_def ** 2)
                + 0.5 * l2_val * (np.sum(att ** 2) + np.sum(deff ** 2))
            )
            nll = -float(np.sum(log_lik)) + float(penalty)

            grad = np.zeros_like(params)
            g_att = -np.bincount(h_idx, weights=d_eta_h, minlength=n_teams) - np.bincount(
                a_idx, weights=d_eta_a, minlength=n_teams
            )
            g_def = -np.bincount(a_idx, weights=d_eta_h, minlength=n_teams) - np.bincount(
                h_idx, weights=d_eta_a, minlength=n_teams
            )

            g_att += (2e3 / n_teams) * mean_att + l2_val * att
            g_def += (2e3 / n_teams) * mean_def + l2_val * deff

            grad[:n_teams] = g_att
            grad[n_teams : 2 * n_teams] = g_def
            grad[2 * n_teams] = -float(np.sum(d_eta_h) + np.sum(d_eta_a))
            grad[2 * n_teams + 1] = -float(np.sum(d_eta_h))
            grad[2 * n_teams + 2] = -float(d_rho)
            return nll, grad

        res = minimize(
            neg_log_lik_and_grad,
            x0,
            method="L-BFGS-B",
            jac=True,
            bounds=bounds,
            options={"maxiter": max_iter, "ftol": 1e-9, "gtol": 1e-6},
        )

        params = res.x
        att = params[:n_teams]
        deff = params[n_teams : 2 * n_teams]
        att_mean = float(np.mean(att))
        def_mean = float(np.mean(deff))
        att = att - att_mean
        deff = deff - def_mean

        self.mu = float(params[2 * n_teams]) + att_mean + def_mean
        self.home_adv_log = float(params[2 * n_teams + 1])
        self.home_advantage = math.exp(self.home_adv_log)
        self.rho = float(params[2 * n_teams + 2])
        self.attacks = {t: float(att[i]) for i, t in enumerate(self.teams)}
        self.defenses = {t: float(deff[i]) for i, t in enumerate(self.teams)}
        self.default_attack = float(np.percentile(att, 25))
        self.default_defense = float(np.percentile(deff, 75))
        self.converged = bool(res.success)

    def predict_probabilities(
        self,
        home: str,
        away: str,
        neutral_venue: bool = False,
        temperature: Optional[float] = None,
    ) -> dict:
        """Retorna las probabilidades calibradas del partido y mercados derivados."""
        home_norm = self.normalize_team(home)
        away_norm = self.normalize_team(away)

        known_home = home_norm in self.attacks
        known_away = away_norm in self.attacks

        att_h = self.attacks.get(home_norm, self.default_attack)
        def_h = self.defenses.get(home_norm, self.default_defense)
        att_a = self.attacks.get(away_norm, self.default_attack)
        def_a = self.defenses.get(away_norm, self.default_defense)

        h_adv = 0.0 if neutral_venue else self.home_adv_log
        lmbda = math.exp(min(max(self.mu + h_adv + att_h + def_a, -10.0), 5.0))
        mu_a = math.exp(min(max(self.mu + att_a + def_h, -10.0), 5.0))

        mat = compute_dixon_coles_matrix(lmbda, mu_a, self.rho, max_goals=10)

        raw_h = float(np.sum(np.tril(mat, k=-1)))
        raw_d = float(np.sum(np.diag(mat)))
        raw_a = float(np.sum(np.triu(mat, k=1)))
        s_raw = raw_h + raw_d + raw_a
        if s_raw > 0:
            raw_probs = (raw_h / s_raw, raw_d / s_raw, raw_a / s_raw)
        else:
            raw_probs = (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)

        t_val = self.temperature if temperature is None else float(temperature)
        cal_probs = apply_temperature(raw_probs, t_val)

        max_goals = mat.shape[0]
        over_0_5 = 0.0
        over_1_5 = 0.0
        over_2_5 = 0.0
        over_3_5 = 0.0
        btts = 0.0
        cs_home = 0.0
        cs_away = 0.0
        scores_list = []

        for x in range(max_goals):
            for y in range(max_goals):
                p = float(mat[x, y])
                tot_goals = x + y
                if tot_goals > 0.5:
                    over_0_5 += p
                if tot_goals > 1.5:
                    over_1_5 += p
                if tot_goals > 2.5:
                    over_2_5 += p
                if tot_goals > 3.5:
                    over_3_5 += p
                if x >= 1 and y >= 1:
                    btts += p
                if y == 0:
                    cs_home += p
                if x == 0:
                    cs_away += p
                scores_list.append((f"{x}-{y}", p * 100.0))

        scores_list.sort(key=lambda s: s[1], reverse=True)
        top_scores = [{"score": s[0], "prob": round(s[1], 2)} for s in scores_list[:5]]

        return {
            "home_lambda": lmbda,
            "away_lambda": mu_a,
            "home_win_probability": cal_probs[0] * 100.0,
            "draw_probability": cal_probs[1] * 100.0,
            "away_win_probability": cal_probs[2] * 100.0,
            "raw_home_win_probability": raw_probs[0] * 100.0,
            "raw_draw_probability": raw_probs[1] * 100.0,
            "raw_away_win_probability": raw_probs[2] * 100.0,
            "over_0_5_probability": over_0_5 * 100.0,
            "over_1_5_probability": over_1_5 * 100.0,
            "over_2_5_probability": over_2_5 * 100.0,
            "over_3_5_probability": over_3_5 * 100.0,
            "btts_probability": btts * 100.0,
            "clean_sheet_home_probability": cs_home * 100.0,
            "clean_sheet_away_probability": cs_away * 100.0,
            "top_scores": top_scores,
            "matrix": [[float(v) for v in row] for row in mat[:8, :8]],
            "rho": self.rho,
            "mu": self.mu,
            "home_advantage": self.home_advantage,
            "temperature": t_val,
            "known_home": known_home,
            "known_away": known_away,
        }


class SecondaryPoissonModel:
    """Modelo Poisson L2 por fuerza de generación y concesión para Córners y Tarjetas."""

    def __init__(self, phi: float = 0.0019, l2_reg: float = 5.0):
        self.phi = float(phi)
        self.l2_reg = float(l2_reg)
        self.mu: float = 1.5
        self.home_adv: float = 0.1
        self.att: dict[str, float] = {}
        self.con: dict[str, float] = {}

    def fit(self, rows: list[tuple[str, str, float, float, float]]) -> None:
        if len(rows) < 20:
            return
        teams = sorted({r[0] for r in rows} | {r[1] for r in rows})
        nt = len(teams)
        t2i = {t: i for i, t in enumerate(teams)}
        hi = np.array([t2i[r[0]] for r in rows], dtype=np.int64)
        ai = np.array([t2i[r[1]] for r in rows], dtype=np.int64)
        yh = np.array([r[2] for r in rows], dtype=np.float64)
        ya = np.array([r[3] for r in rows], dtype=np.float64)
        w = np.array([math.exp(-self.phi * max(0.0, r[4])) for r in rows], dtype=np.float64)

        x0 = np.zeros(2 * nt + 2, dtype=np.float64)
        mh = max(float(np.average(yh, weights=w)), 0.5)
        ma = max(float(np.average(ya, weights=w)), 0.5)
        x0[2 * nt] = math.log(ma)
        x0[2 * nt + 1] = math.log(mh / ma)
        l2 = self.l2_reg

        def nll_grad(p: np.ndarray) -> tuple[float, np.ndarray]:
            att, con = p[:nt], p[nt : 2 * nt]
            mu, hadv = p[2 * nt], p[2 * nt + 1]
            eh = np.clip(mu + hadv + att[hi] + con[ai], -5.0, 5.0)
            ea = np.clip(mu + att[ai] + con[hi], -5.0, 5.0)
            lh, la = np.exp(eh), np.exp(ea)
            ll = w * (yh * eh - lh + ya * ea - la)
            deh, dea = w * (yh - lh), w * (ya - la)
            ma_m, mc_m = np.mean(att), np.mean(con)
            pen = 1e3 * (ma_m ** 2 + mc_m ** 2) + 0.5 * l2 * (np.sum(att ** 2) + np.sum(con ** 2))
            g = np.zeros_like(p)
            g[:nt] = -np.bincount(hi, weights=deh, minlength=nt) - np.bincount(ai, weights=dea, minlength=nt) + (2e3 / nt) * ma_m + l2 * att
            g[nt : 2 * nt] = -np.bincount(ai, weights=deh, minlength=nt) - np.bincount(hi, weights=dea, minlength=nt) + (2e3 / nt) * mc_m + l2 * con
            g[2 * nt] = -float(np.sum(deh) + np.sum(dea))
            g[2 * nt + 1] = -float(np.sum(deh))
            return -float(np.sum(ll)) + float(pen), g

        bnds = [(-2.0, 2.0)] * (2 * nt) + [(-1.0, 3.0), (-1.0, 1.5)]
        res = minimize(nll_grad, x0, method="L-BFGS-B", jac=True, bounds=bnds, options={"maxiter": 150})
        p = res.x
        att, con = p[:nt], p[nt : 2 * nt]
        am, cm = float(np.mean(att)), float(np.mean(con))
        att -= am
        con -= cm
        self.mu = float(p[2 * nt]) + am + cm
        self.home_adv = float(p[2 * nt + 1])
        self.att = {t: float(att[i]) for i, t in enumerate(teams)}
        self.con = {t: float(con[i]) for i, t in enumerate(teams)}

    def predict(self, home_norm: str, away_norm: str) -> tuple[float, float]:
        lh = math.exp(max(-3.0, min(4.0, self.mu + self.home_adv + self.att.get(home_norm, 0.0) + self.con.get(away_norm, 0.0))))
        la = math.exp(max(-3.0, min(4.0, self.mu + self.att.get(away_norm, 0.0) + self.con.get(home_norm, 0.0))))
        return lh, la


class LeagueModelManager:
    """Gestiona modelos Dixon-Coles MLE aislados por liga y estadísticas secundarias históricas."""

    def __init__(self, data_path: str = "historical_results.json", phi: float = 0.0019, l2_reg: float = 0.75):
        self.data_path = data_path
        self.phi = phi
        self.l2_reg = l2_reg
        self._mtime: Optional[float] = None
        self._matches_by_div: dict[str, list[dict]] = {}
        self._team_div_last_date: dict[str, dict[str, str]] = {}
        self._team_div_count: dict[tuple[str, str], int] = {}
        self._models: dict[str, DixonColesModel] = {}
        self._sec_models: dict[str, tuple[Optional[SecondaryPoissonModel], Optional[SecondaryPoissonModel]]] = {}
        self._normalizer = DixonColesModel()

    def _ensure_loaded(self) -> None:
        if not os.path.exists(self.data_path):
            return
        mtime = os.path.getmtime(self.data_path)
        if self._mtime is not None and mtime == self._mtime:
            return

        with open(self.data_path, "r", encoding="utf-8") as f:
            raw_matches = json.load(f)

        self._matches_by_div.clear()
        self._team_div_last_date.clear()
        self._team_div_count.clear()
        self._models.clear()
        self._sec_models.clear()

        for m in raw_matches:
            div = m.get("div")
            if not div:
                continue
            self._matches_by_div.setdefault(div, []).append(m)
            dt_str = m.get("date", "")
            for side in ("home", "away"):
                t_norm = self._normalizer.normalize_team(m.get(side, ""))
                if not t_norm:
                    continue
                self._team_div_count[(t_norm, div)] = self._team_div_count.get((t_norm, div), 0) + 1
                prev_dt = self._team_div_last_date.setdefault(t_norm, {}).get(div, "")
                if dt_str > prev_dt:
                    self._team_div_last_date[t_norm][div] = dt_str

        self._mtime = mtime

    def detect_division(self, local_team: str, visitor_team: str) -> Optional[str]:
        self._ensure_loaded()
        loc_norm = self._normalizer.normalize_team(local_team)
        vis_norm = self._normalizer.normalize_team(visitor_team)
        divs_loc = self._team_div_last_date.get(loc_norm, {})
        divs_vis = self._team_div_last_date.get(vis_norm, {})
        common = set(divs_loc.keys()) & set(divs_vis.keys())
        if not common:
            return None

        def rank_key(div: str):
            is_club = 1 if div not in ("INT", "UNL") else 0
            latest = max(divs_loc.get(div, ""), divs_vis.get(div, ""))
            cnt = self._team_div_count.get((loc_norm, div), 0) + self._team_div_count.get((vis_norm, div), 0)
            return (is_club, latest, cnt)

        return max(common, key=rank_key)

    def get_model(self, div: str) -> Optional[DixonColesModel]:
        self._ensure_loaded()
        if div in self._models:
            return self._models[div]
        div_matches = self._matches_by_div.get(div)
        if not div_matches:
            return None
        model = DixonColesModel(phi=self.phi, l2_reg=self.l2_reg, temperature=1.0)
        model.fit(div_matches)
        self._models[div] = model
        return model

    def _get_secondary_models(self, div: str) -> tuple[Optional[SecondaryPoissonModel], Optional[SecondaryPoissonModel]]:
        if div in self._sec_models:
            return self._sec_models[div]
        div_matches = self._matches_by_div.get(div, [])
        ref_dt = datetime.now()
        c_rows, k_rows = [], []
        for m in div_matches:
            h_n = self._normalizer.normalize_team(m.get("home", ""))
            a_n = self._normalizer.normalize_team(m.get("away", ""))
            if not h_n or not a_n:
                continue
            da = 0.0
            if m.get("date"):
                try:
                    da = max(0.0, float((ref_dt - datetime.strptime(m["date"], "%Y-%m-%d")).days))
                except ValueError:
                    pass
            if da > 730.0:
                continue
            hc, ac = m.get("home_corners"), m.get("away_corners")
            if hc is not None and ac is not None:
                c_rows.append((h_n, a_n, float(hc), float(ac), da))
            if m.get("home_yellows") is not None and m.get("away_yellows") is not None:
                hk = float((m.get("home_yellows") or 0) + (m.get("home_reds") or 0))
                ak = float((m.get("away_yellows") or 0) + (m.get("away_reds") or 0))
                k_rows.append((h_n, a_n, hk, ak, da))

        c_mod = SecondaryPoissonModel(phi=self.phi, l2_reg=5.0) if len(c_rows) >= 30 else None
        if c_mod:
            c_mod.fit(c_rows)
        k_mod = SecondaryPoissonModel(phi=self.phi, l2_reg=25.0) if len(k_rows) >= 30 else None
        if k_mod:
            k_mod.fit(k_rows)
        self._sec_models[div] = (c_mod, k_mod)
        return c_mod, k_mod

    def get_team_secondary_stats(self, div: str, local_team: str, visitor_team: str) -> Optional[dict]:
        """Retorna proyección ataque/defensa de córners y tarjetas si la liga tiene datos reales."""
        self._ensure_loaded()
        div_matches = self._matches_by_div.get(div, [])
        if not div_matches:
            return None

        hc_vals = [m.get("home_corners") for m in div_matches if m.get("home_corners") is not None]
        hy_vals = [m.get("home_yellows") for m in div_matches if m.get("home_yellows") is not None]
        if len(set(hc_vals)) <= 1 and len(set(hy_vals)) <= 1:
            return None

        loc_norm = self._normalizer.normalize_team(local_team)
        vis_norm = self._normalizer.normalize_team(visitor_team)
        c_mod, k_mod = self._get_secondary_models(div)
        if c_mod and k_mod and loc_norm in c_mod.att and vis_norm in c_mod.att:
            lc, vc = c_mod.predict(loc_norm, vis_norm)
            lk, ak = k_mod.predict(loc_norm, vis_norm)
            return {
                "local_corners_mean": round(lc, 2),
                "visitor_corners_mean": round(vc, 2),
                "cards_mean": round(lk + ak, 2),
                "sample_corners_local": self._team_div_count.get((loc_norm, div), 0),
                "sample_corners_visitor": self._team_div_count.get((vis_norm, div), 0),
                "model": "secondary_poisson_att_def",
            }

        ordered = sorted(div_matches, key=lambda m: m.get("date", ""))

        loc_corners, vis_corners, loc_cards, vis_cards = [], [], [], []
        for m in ordered:
            h_n = self._normalizer.normalize_team(m.get("home", ""))
            a_n = self._normalizer.normalize_team(m.get("away", ""))
            hc = m.get("home_corners")
            ac = m.get("away_corners")
            cards_total = (
                (m.get("home_yellows") or 0)
                + (m.get("away_yellows") or 0)
                + (m.get("home_reds") or 0)
                + (m.get("away_reds") or 0)
            )
            if h_n == loc_norm:
                if hc is not None:
                    loc_corners.append(float(hc))
                loc_cards.append(float(cards_total))
            elif a_n == loc_norm:
                if ac is not None:
                    loc_corners.append(float(ac))
                loc_cards.append(float(cards_total))

            if h_n == vis_norm:
                if hc is not None:
                    vis_corners.append(float(hc))
                vis_cards.append(float(cards_total))
            elif a_n == vis_norm:
                if ac is not None:
                    vis_corners.append(float(ac))
                vis_cards.append(float(cards_total))

        loc_c_recent = loc_corners[-20:]
        vis_c_recent = vis_corners[-20:]
        cards_recent = loc_cards[-20:] + vis_cards[-20:]
        if not loc_c_recent or not vis_c_recent or not cards_recent:
            return None

        return {
            "local_corners_mean": round(sum(loc_c_recent) / len(loc_c_recent), 2),
            "visitor_corners_mean": round(sum(vis_c_recent) / len(vis_c_recent), 2),
            "cards_mean": round(sum(cards_recent) / len(cards_recent), 2),
            "sample_corners_local": len(loc_c_recent),
            "sample_corners_visitor": len(vis_c_recent),
        }

    def predict_match(
        self,
        local_team: str,
        visitor_team: str,
        neutral_venue: bool = False,
        market_odds: Optional[tuple[float, float, float]] = None,
        weight_model: float = 0.05,
    ) -> dict:
        self._ensure_loaded()
        div = self.detect_division(local_team, visitor_team)
        if not div:
            return {"found": False, "division": None}

        model = self.get_model(div)
        if model is None:
            return {"found": False, "division": div}

        pred = model.predict_probabilities(local_team, visitor_team, neutral_venue=neutral_venue)
        loc_norm = model.normalize_team(local_team)
        vis_norm = model.normalize_team(visitor_team)
        n_loc = self._team_div_count.get((loc_norm, div), 0)
        n_vis = self._team_div_count.get((vis_norm, div), 0)

        p_mod = (
            pred["home_win_probability"] / 100.0,
            pred["draw_probability"] / 100.0,
            pred["away_win_probability"] / 100.0,
        )

        market_probs = None
        blended = p_mod
        if market_odds and all(o is not None and float(o) > 1.01 for o in market_odds):
            market_probs = power_devig(float(market_odds[0]), float(market_odds[1]), float(market_odds[2]))
            blended = blend_probabilities(p_mod, market_probs, weight_model=weight_model)

        if pred["known_home"] and pred["known_away"] and min(n_loc, n_vis) >= 15:
            confidence = "Alta"
        elif pred["known_home"] and pred["known_away"] and min(n_loc, n_vis) >= 6:
            confidence = "Media"
        else:
            confidence = "Baja"

        secondary = self.get_team_secondary_stats(div, local_team, visitor_team)

        return {
            "found": True,
            "division": div,
            "prediction": pred,
            "market_probs": market_probs,
            "blended_1x2": blended,
            "confidence_level": confidence,
            "sample_matches_home": n_loc,
            "sample_matches_away": n_vis,
            "secondary_stats": secondary,
        }


_DEFAULT_MANAGER: Optional[LeagueModelManager] = None


def get_league_manager(path: str = "historical_results.json") -> LeagueModelManager:
    global _DEFAULT_MANAGER
    if _DEFAULT_MANAGER is None or _DEFAULT_MANAGER.data_path != path:
        _DEFAULT_MANAGER = LeagueModelManager(data_path=path)
    return _DEFAULT_MANAGER
