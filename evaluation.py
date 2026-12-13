"""
Evaluación temporal estricta (walk-forward) para ROM SPORT.
Compara un modelo Dixon-Coles ajustado por MLE (con intercepto de liga)
frente a las probabilidades implícitas sin margen de Bet365 y un blend 50/50.
"""

import argparse
import json
import math
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from scipy.optimize import brentq, minimize, minimize_scalar

OUTCOMES = ("H", "D", "A")
OUTCOME_TO_IDX = {"H": 0, "D": 1, "A": 2}


class DixonColesMLE:
    """Modelo Dixon-Coles ajustado por Máxima Verosimilitud Ponderada en el tiempo."""

    def __init__(self, phi: float = 0.0019, l2_reg: float = 0.01, w_sot: float = 0.50):
        self.phi = phi
        self.l2_reg = l2_reg
        self.w_sot = w_sot
        self.teams: list[str] = []
        self.team_to_idx: dict[str, int] = {}
        self.attacks: dict[str, float] = {}
        self.defenses: dict[str, float] = {}
        self.mu: float = 0.1
        self.home_adv: float = 0.25
        self.rho: float = -0.05
        self.default_attack: float = 0.0
        self.default_defense: float = 0.0
        self.converged: bool = False
        self.n_iter: int = 0

    def fit(self, matches: list[dict], prev_model: "DixonColesMLE | None" = None) -> None:
        if not matches:
            return

        teams_set = set()
        for m in matches:
            teams_set.add(m["home"])
            teams_set.add(m["away"])
        self.teams = sorted(teams_set)
        n_teams = len(self.teams)
        self.team_to_idx = {t: i for i, t in enumerate(self.teams)}

        n_matches = len(matches)
        h_idx = np.empty(n_matches, dtype=np.int64)
        a_idx = np.empty(n_matches, dtype=np.int64)
        hg = np.empty(n_matches, dtype=np.int64)
        ag = np.empty(n_matches, dtype=np.int64)
        yh = np.empty(n_matches, dtype=np.float64)
        ya = np.empty(n_matches, dtype=np.float64)
        weights = np.empty(n_matches, dtype=np.float64)

        tot_hg = tot_ag = tot_hst = tot_ast = 0.0
        for m in matches:
            hst = m.get("home_shots_target")
            ast = m.get("away_shots_target")
            hs = m.get("home_shots")
            aws = m.get("away_shots")
            if hst is not None and ast is not None:
                xh = (0.85 * float(hst) + 0.15 * float(hs)) if (hs is not None and aws is not None) else float(hst)
                xa = (0.85 * float(ast) + 0.15 * float(aws)) if (hs is not None and aws is not None) else float(ast)
                tot_hg += int(m["home_goals"])
                tot_ag += int(m["away_goals"])
                tot_hst += xh
                tot_ast += xa
        rate_h = (tot_hg / tot_hst) if tot_hst > 10.0 else 0.30
        rate_a = (tot_ag / tot_ast) if tot_ast > 10.0 else 0.30
        w_sot = self.w_sot

        for i, m in enumerate(matches):
            h_idx[i] = self.team_to_idx[m["home"]]
            a_idx[i] = self.team_to_idx[m["away"]]
            hg[i] = int(m["home_goals"])
            ag[i] = int(m["away_goals"])
            hst = m.get("home_shots_target")
            ast = m.get("away_shots_target")
            hs = m.get("home_shots")
            aws = m.get("away_shots")
            if w_sot > 0.0 and hst is not None and ast is not None:
                xh = (0.85 * float(hst) + 0.15 * float(hs)) if (hs is not None and aws is not None) else float(hst)
                xa = (0.85 * float(ast) + 0.15 * float(aws)) if (hs is not None and aws is not None) else float(ast)
                yh[i] = (1.0 - w_sot) * hg[i] + w_sot * (xh * rate_h)
                ya[i] = (1.0 - w_sot) * ag[i] + w_sot * (xa * rate_a)
            else:
                yh[i] = float(hg[i])
                ya[i] = float(ag[i])
            days_ago = max(0.0, float(m["days_ago"]))
            weights[i] = 0.6 * math.exp(-0.0012 * days_ago) + 0.4 * math.exp(-0.008 * days_ago)

        log_fact_hg = np.array([math.lgamma(g + 1) for g in hg], dtype=np.float64)
        log_fact_ag = np.array([math.lgamma(g + 1) for g in ag], dtype=np.float64)

        mask_00 = (hg == 0) & (ag == 0)
        mask_01 = (hg == 0) & (ag == 1)
        mask_10 = (hg == 1) & (ag == 0)
        mask_11 = (hg == 1) & (ag == 1)

        # Parámetros: [att_0..att_{T-1}, def_0..def_{T-1}, mu, home_adv, rho]
        x0 = np.zeros(2 * n_teams + 3, dtype=np.float64)
        if prev_model is not None and prev_model.teams:
            for t, idx in self.team_to_idx.items():
                x0[idx] = prev_model.attacks.get(t, prev_model.default_attack)
                x0[n_teams + idx] = prev_model.defenses.get(t, prev_model.default_defense)
            x0[2 * n_teams] = prev_model.mu
            x0[2 * n_teams + 1] = prev_model.home_adv
            x0[2 * n_teams + 2] = prev_model.rho
        else:
            mean_ag = max(float(np.average(ag, weights=weights)), 0.3)
            mean_hg = max(float(np.average(hg, weights=weights)), 0.3)
            x0[2 * n_teams] = math.log(mean_ag)
            x0[2 * n_teams + 1] = math.log(mean_hg / mean_ag)
            x0[2 * n_teams + 2] = -0.05

        bounds = (
            [(-3.0, 3.0)] * (2 * n_teams)
            + [(-2.0, 2.0), (-1.0, 1.5), (-0.35, 0.35)]
        )

        # Regularización L2 para estabilidad y shrinkage de colas
        l2_reg = float(self.l2_reg)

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
                # Fuera del dominio válido de tau; penalizar suavemente sin NaN
                grad_bad = np.zeros_like(params)
                grad_bad[2 * n_teams + 2] = 1e4 * np.sign(rho if rho != 0 else 1.0)
                return 1e12, grad_bad

            log_lik = weights * (
                np.log(tau)
                + yh * eta_h - lam - log_fact_hg
                + ya * eta_a - mu_a - log_fact_ag
            )

            # Gradiente de log_lik respecto a eta_h, eta_a, rho
            d_eta_h = weights * (yh - lam + (dtau_dlam * lam) / tau)
            d_eta_a = weights * (ya - mu_a + (dtau_dmua * mu_a) / tau)
            d_rho = np.sum(weights * (dtau_drho / tau))

            # NLL = -sum(log_lik) + restricciones de identificabilidad + L2 suave
            mean_att = np.mean(att)
            mean_def = np.mean(deff)
            penalty = (
                1e3 * (mean_att ** 2)
                + 1e3 * (mean_def ** 2)
                + 0.5 * l2_reg * (np.sum(att ** 2) + np.sum(deff ** 2))
            )
            nll = -float(np.sum(log_lik)) + float(penalty)

            grad = np.zeros_like(params)
            # Negativo porque minimizamos NLL
            g_att = -np.bincount(h_idx, weights=d_eta_h, minlength=n_teams) - np.bincount(
                a_idx, weights=d_eta_a, minlength=n_teams
            )
            g_def = -np.bincount(a_idx, weights=d_eta_h, minlength=n_teams) - np.bincount(
                h_idx, weights=d_eta_a, minlength=n_teams
            )

            g_att += (2e3 / n_teams) * mean_att + l2_reg * att
            g_def += (2e3 / n_teams) * mean_def + l2_reg * deff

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
            options={"maxiter": 400, "ftol": 1e-9, "gtol": 1e-6},
        )

        params = res.x
        att = params[:n_teams]
        deff = params[n_teams : 2 * n_teams]
        # Recentrar exactamente para eliminar cualquier residuo de penalización
        att_mean = float(np.mean(att))
        def_mean = float(np.mean(deff))
        att = att - att_mean
        deff = deff - def_mean
        mu = float(params[2 * n_teams]) + att_mean + def_mean

        self.attacks = {t: float(att[i]) for i, t in enumerate(self.teams)}
        self.defenses = {t: float(deff[i]) for i, t in enumerate(self.teams)}
        self.mu = mu
        self.home_adv = float(params[2 * n_teams + 1])
        self.rho = float(params[2 * n_teams + 2])
        self.default_attack = float(np.percentile(att, 25))
        self.default_defense = float(np.percentile(deff, 75))
        self.converged = bool(res.success)
        self.n_iter = int(res.nit)

    def predict_probabilities(self, home: str, away: str) -> tuple[float, float, float]:
        att_h = self.attacks.get(home, self.default_attack)
        def_h = self.defenses.get(home, self.default_defense)
        att_a = self.attacks.get(away, self.default_attack)
        def_a = self.defenses.get(away, self.default_defense)

        lam = math.exp(min(max(self.mu + self.home_adv + att_h + def_a, -10.0), 5.0))
        mu_a = math.exp(min(max(self.mu + att_a + def_h, -10.0), 5.0))

        max_goals = 10
        g = np.arange(max_goals)
        fact = np.array([math.factorial(k) for k in g], dtype=np.float64)
        px = np.exp(-lam) * (lam ** g) / fact
        py = np.exp(-mu_a) * (mu_a ** g) / fact
        mat = np.outer(px, py)

        # Ajuste tau en las celdas (0,0), (0,1), (1,0), (1,1)
        mat[0, 0] *= max(1e-9, 1.0 - lam * mu_a * self.rho)
        mat[0, 1] *= max(1e-9, 1.0 + lam * self.rho)
        mat[1, 0] *= max(1e-9, 1.0 + mu_a * self.rho)
        mat[1, 1] *= max(1e-9, 1.0 - self.rho)

        total = float(np.sum(mat))
        if total <= 0.0:
            return (1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0)
        mat /= total

        p_h = float(np.sum(np.tril(mat, k=-1)))
        p_d = float(np.sum(np.diag(mat)))
        p_a = float(np.sum(np.triu(mat, k=1)))
        s = p_h + p_d + p_a
        return (p_h / s, p_d / s, p_a / s)


def market_implied_probs(odds_h: float, odds_d: float, odds_a: float) -> tuple[float, float, float]:
    inv = (1.0 / odds_h, 1.0 / odds_d, 1.0 / odds_a)
    total = inv[0] + inv[1] + inv[2]
    return (inv[0] / total, inv[1] / total, inv[2] / total)


def power_devig(odds_h: float, odds_d: float, odds_a: float) -> tuple[float, float, float]:
    """Elimina el margen de la casa usando el método Power (corrige favorite-longshot bias)."""
    inv = (1.0 / odds_h, 1.0 / odds_d, 1.0 / odds_a)
    if sum(inv) <= 1.0 + 1e-9:
        s = sum(inv)
        return (inv[0] / s, inv[1] / s, inv[2] / s)
    try:
        alpha = brentq(lambda a: (inv[0] ** a) + (inv[1] ** a) + (inv[2] ** a) - 1.0, 0.01, 5.0)
        p = (inv[0] ** alpha, inv[1] ** alpha, inv[2] ** alpha)
        s = p[0] + p[1] + p[2]
        return (p[0] / s, p[1] / s, p[2] / s)
    except Exception:
        return market_implied_probs(odds_h, odds_d, odds_a)


def apply_temperature(probs: tuple[float, float, float], temperature: float) -> tuple[float, float, float]:
    t = max(0.2, float(temperature))
    inv_t = 1.0 / t
    raw = (max(probs[0], 1e-12) ** inv_t, max(probs[1], 1e-12) ** inv_t, max(probs[2], 1e-12) ** inv_t)
    s = raw[0] + raw[1] + raw[2]
    return (raw[0] / s, raw[1] / s, raw[2] / s)


def log_blend_probs(
    p_model: tuple[float, float, float], p_market: tuple[float, float, float], weight_model: float = 0.5
) -> tuple[float, float, float]:
    w_m = weight_model
    w_k = 1.0 - weight_model
    raw = (
        (max(p_model[0], 1e-12) ** w_m) * (max(p_market[0], 1e-12) ** w_k),
        (max(p_model[1], 1e-12) ** w_m) * (max(p_market[1], 1e-12) ** w_k),
        (max(p_model[2], 1e-12) ** w_m) * (max(p_market[2], 1e-12) ** w_k),
    )
    s = raw[0] + raw[1] + raw[2]
    return (raw[0] / s, raw[1] / s, raw[2] / s)


def fit_temperature(oos_preds: list[tuple[float, float, float]], oos_actuals: list[int]) -> float:
    p_arr = np.clip(np.array(oos_preds, dtype=np.float64), 1e-12, 1.0)
    y_idx = np.array(oos_actuals, dtype=np.int64)
    log_p = np.log(p_arr)

    def nll(t: float) -> float:
        scaled = log_p / t
        scaled -= np.max(scaled, axis=1, keepdims=True)
        exp_s = np.exp(scaled)
        probs = exp_s / np.sum(exp_s, axis=1, keepdims=True)
        return -float(np.mean(np.log(np.clip(probs[np.arange(len(y_idx)), y_idx], 1e-15, 1.0))))

    res = minimize_scalar(nll, bounds=(0.5, 3.0), method="bounded")
    return float(res.x) if res.success else 1.0


def fit_blend_weight(
    oos_model_preds: list[tuple[float, float, float]],
    oos_market_preds: list[tuple[float, float, float]],
    oos_actuals: list[int],
) -> float:
    pm = np.clip(np.array(oos_model_preds, dtype=np.float64), 1e-12, 1.0)
    pk = np.clip(np.array(oos_market_preds, dtype=np.float64), 1e-12, 1.0)
    y_idx = np.array(oos_actuals, dtype=np.int64)
    log_pm = np.log(pm)
    log_pk = np.log(pk)

    def nll(w: float) -> float:
        logits = w * log_pm + (1.0 - w) * log_pk
        logits -= np.max(logits, axis=1, keepdims=True)
        exp_l = np.exp(logits)
        probs = exp_l / np.sum(exp_l, axis=1, keepdims=True)
        return -float(np.mean(np.log(np.clip(probs[np.arange(len(y_idx)), y_idx], 1e-15, 1.0))))

    res = minimize_scalar(nll, bounds=(0.0, 1.0), method="bounded")
    return float(res.x) if res.success else 0.2


def compute_ece(preds: list[tuple[float, float, float]], actuals: list[int], n_bins: int = 10) -> float:
    bins = compute_calibration_bins(preds, actuals, n_bins=n_bins)
    n = len(actuals)
    if n == 0:
        return 0.0
    ece = 0.0
    for b in bins:
        if b["count"] > 0 and b["mean_pred"] is not None and b["observed_freq"] is not None:
            ece += (b["count"] / n) * abs(b["mean_pred"] - b["observed_freq"])
    return float(ece)


def compute_metrics(preds: list[tuple[float, float, float]], actuals: list[int]) -> dict:
    n = len(actuals)
    if n == 0:
        return {}
    p_arr = np.clip(np.array(preds, dtype=np.float64), 1e-15, 1.0)
    y_idx = np.array(actuals, dtype=np.int64)
    y_onehot = np.zeros_like(p_arr)
    y_onehot[np.arange(n), y_idx] = 1.0

    log_loss = -float(np.mean(np.log(p_arr[np.arange(n), y_idx])))
    brier = float(np.mean(np.sum((p_arr - y_onehot) ** 2, axis=1)))

    # RPS ordenado (H, D, A): 0.5 * sum_{m=1..2} (CDF_p[m] - CDF_y[m])^2
    cdf_p = np.cumsum(p_arr, axis=1)[:, :2]
    cdf_y = np.cumsum(y_onehot, axis=1)[:, :2]
    rps = float(np.mean(0.5 * np.sum((cdf_p - cdf_y) ** 2, axis=1)))

    acc = float(np.mean(np.argmax(p_arr, axis=1) == y_idx))
    ece = compute_ece(preds, actuals, n_bins=10)
    return {
        "n": n,
        "log_loss": round(log_loss, 5),
        "brier": round(brier, 5),
        "rps": round(rps, 5),
        "accuracy": round(acc, 5),
        "ece": round(ece, 5),
    }


def compute_calibration_bins(
    preds: list[tuple[float, float, float]], actuals: list[int], n_bins: int = 10
) -> list[dict]:
    p_home = np.array([p[0] for p in preds], dtype=np.float64)
    y_home = np.array([1.0 if a == 0 else 0.0 for a in actuals], dtype=np.float64)
    bins = []
    for b in range(n_bins):
        lo = b / n_bins
        hi = (b + 1) / n_bins
        if b == n_bins - 1:
            mask = (p_home >= lo) & (p_home <= hi)
        else:
            mask = (p_home >= lo) & (p_home < hi)
        cnt = int(np.sum(mask))
        if cnt > 0:
            bins.append(
                {
                    "bin": f"{lo:.1f}-{hi:.1f}",
                    "count": cnt,
                    "mean_pred": round(float(np.mean(p_home[mask])), 4),
                    "observed_freq": round(float(np.mean(y_home[mask])), 4),
                }
            )
        else:
            bins.append({"bin": f"{lo:.1f}-{hi:.1f}", "count": 0, "mean_pred": None, "observed_freq": None})
    return bins


def simulate_flat_betting(
    preds: list[tuple[float, float, float]],
    odds_list: list[tuple[float, float, float]],
    actuals: list[int],
    min_edge: float = 0.05,
) -> dict:
    n_bets = 0
    wins = 0
    profit = 0.0
    for p, odds, actual in zip(preds, odds_list, actuals):
        best_idx = -1
        best_edge = min_edge
        for k in range(3):
            edge = p[k] * odds[k] - 1.0
            if edge >= best_edge:
                best_edge = edge
                best_idx = k
        if best_idx >= 0:
            n_bets += 1
            if best_idx == actual:
                wins += 1
                profit += odds[best_idx] - 1.0
            else:
                profit -= 1.0
    yield_pct = (profit / n_bets * 100.0) if n_bets > 0 else 0.0
    win_rate = (wins / n_bets * 100.0) if n_bets > 0 else 0.0
    return {
        "n_bets": n_bets,
        "wins": wins,
        "win_rate_pct": round(win_rate, 2),
        "profit_units": round(profit, 2),
        "yield_pct": round(yield_pct, 2),
    }


def evaluate_division(div_matches: list[dict], phi: float, l2_reg: float = 0.01) -> dict:
    # Ordenar estrictamente por fecha
    ordered = sorted(div_matches, key=lambda m: (m["date"], m["home"], m["away"]))
    parsed_dates = [datetime.strptime(m["date"], "%Y-%m-%d") for m in ordered]

    warmup_idx = int(len(ordered) * 0.35)
    model: DixonColesMLE | None = None
    last_train_date: datetime | None = None
    retrain_count = 0
    converged_count = 0
    current_T = 1.0
    current_w = 0.20

    shrunk_preds: list[tuple[float, float, float]] = []
    cal_preds: list[tuple[float, float, float]] = []
    market_prop_preds: list[tuple[float, float, float]] = []
    market_power_preds: list[tuple[float, float, float]] = []
    blend_cal_preds: list[tuple[float, float, float]] = []
    odds_list: list[tuple[float, float, float]] = []
    actuals: list[int] = []

    for idx in range(warmup_idx, len(ordered)):
        m = ordered[idx]
        curr_date = parsed_dates[idx]

        # Validar campos requeridos para evaluación (cuotas reales > 1.01)
        o_h = m.get("b365_home")
        o_d = m.get("b365_draw")
        o_a = m.get("b365_away")
        res_str = m.get("result")
        if o_h is None or o_d is None or o_a is None or res_str not in OUTCOME_TO_IDX:
            continue
        o_h_f, o_d_f, o_a_f = float(o_h), float(o_d), float(o_a)
        if o_h_f <= 1.01 or o_d_f <= 1.01 or o_a_f <= 1.01:
            continue

        # Reentrenar cada 7 días calendario usando únicamente partidos con date < curr_date
        if model is None or last_train_date is None or (curr_date - last_train_date) >= timedelta(days=7):
            train_data = []
            for j in range(idx):
                pm_date = parsed_dates[j]
                if pm_date >= curr_date:
                    continue
                days_ago = (curr_date - pm_date).days
                if 0 < days_ago <= 730:
                    pm = ordered[j]
                    if pm.get("home_goals") is None or pm.get("away_goals") is None:
                        continue
                    train_data.append(
                        {
                            "home": pm["home"],
                            "away": pm["away"],
                            "home_goals": pm["home_goals"],
                            "away_goals": pm["away_goals"],
                            "home_shots": pm.get("home_shots"),
                            "away_shots": pm.get("away_shots"),
                            "home_shots_target": pm.get("home_shots_target"),
                            "away_shots_target": pm.get("away_shots_target"),
                            "days_ago": float(days_ago),
                        }
                    )
            if len(train_data) < 20:
                continue
            new_model = DixonColesMLE(phi=phi, l2_reg=l2_reg)
            new_model.fit(train_data, prev_model=model)
            model = new_model
            last_train_date = curr_date
            retrain_count += 1
            if model.converged:
                converged_count += 1

            # Ajustar temperatura y peso de blend estrictamente con predicciones OOS pasadas
            if len(actuals) >= 80:
                current_T = fit_temperature(shrunk_preds, actuals)
                past_cal = [apply_temperature(p, current_T) for p in shrunk_preds]
                current_w = fit_blend_weight(past_cal, market_power_preds, actuals)

        p_shrunk = model.predict_probabilities(m["home"], m["away"])
        p_cal = apply_temperature(p_shrunk, current_T)
        p_mkt_prop = market_implied_probs(o_h_f, o_d_f, o_a_f)
        p_mkt_pow = power_devig(o_h_f, o_d_f, o_a_f)
        p_bld = log_blend_probs(p_cal, p_mkt_pow, weight_model=current_w)

        shrunk_preds.append(p_shrunk)
        cal_preds.append(p_cal)
        market_prop_preds.append(p_mkt_prop)
        market_power_preds.append(p_mkt_pow)
        blend_cal_preds.append(p_bld)
        odds_list.append((o_h_f, o_d_f, o_a_f))
        actuals.append(OUTCOME_TO_IDX[res_str])

    return {
        "total_matches": len(ordered),
        "evaluated_matches": len(actuals),
        "retrains": retrain_count,
        "converged": converged_count,
        "last_params": {
            "mu": round(model.mu, 4) if model else None,
            "home_adv": round(model.home_adv, 4) if model else None,
            "rho": round(model.rho, 4) if model else None,
            "temperature": round(current_T, 4),
            "blend_weight_model": round(current_w, 4),
        },
        "model_shrunk": compute_metrics(shrunk_preds, actuals),
        "model_cal": compute_metrics(cal_preds, actuals),
        "market_prop": compute_metrics(market_prop_preds, actuals),
        "market_power": compute_metrics(market_power_preds, actuals),
        "blend_cal": compute_metrics(blend_cal_preds, actuals),
        "betting_shrunk_edge5": simulate_flat_betting(shrunk_preds, odds_list, actuals, min_edge=0.05),
        "betting_cal_edge5": simulate_flat_betting(cal_preds, odds_list, actuals, min_edge=0.05),
        "betting_blend_edge5": simulate_flat_betting(blend_cal_preds, odds_list, actuals, min_edge=0.05),
        "_raw": {
            "shrunk_preds": shrunk_preds,
            "cal_preds": cal_preds,
            "market_prop_preds": market_prop_preds,
            "market_power_preds": market_power_preds,
            "blend_cal_preds": blend_cal_preds,
            "odds_list": odds_list,
            "actuals": actuals,
        },
    }


def tune_phi_and_l2(
    div_matches: list[dict], phi_candidates: list[float], l2_candidates: list[float]
) -> tuple[float, float, list[dict]]:
    results = []
    best_phi = phi_candidates[0]
    best_l2 = l2_candidates[0]
    best_ll = float("inf")
    for phi in phi_candidates:
        for l2 in l2_candidates:
            t0 = time.time()
            ev = evaluate_division(div_matches, phi=phi, l2_reg=l2)
            dt = time.time() - t0
            m = ev["model_shrunk"]
            results.append(
                {
                    "phi": phi,
                    "l2_reg": l2,
                    "log_loss": m["log_loss"],
                    "rps": m["rps"],
                    "ece": m["ece"],
                    "time_s": round(dt, 2),
                }
            )
            if m["log_loss"] < best_ll:
                best_ll = m["log_loss"]
                best_phi = phi
                best_l2 = l2
    return best_phi, best_l2, results


def main():
    parser = argparse.ArgumentParser(description="Evaluación temporal walk-forward para ROM SPORT")
    parser.add_argument("--divs", type=str, default="", help="Lista de divisiones separadas por coma (ej. SP1,E0)")
    parser.add_argument("--quick", action="store_true", help="Evaluar solo top 5 ligas europeas (E0,SP1,I1,D1,F1)")
    parser.add_argument("--data", type=str, default="historical_results.json", help="Ruta al JSON histórico")
    parser.add_argument("--out", type=str, default="evaluation_report_phase2.json", help="Archivo JSON de salida")
    args = parser.parse_args()

    t_start = time.time()
    with open(args.data, "r", encoding="utf-8") as f:
        matches = json.load(f)

    by_div: dict[str, list[dict]] = {}
    for m in matches:
        d = m.get("div")
        if d:
            by_div.setdefault(d, []).append(m)

    eligible_divs = sorted([d for d, lst in by_div.items() if len(lst) >= 300])
    if args.divs:
        wanted = [d.strip() for d in args.divs.split(",") if d.strip()]
        selected_divs = [d for d in wanted if d in by_div and len(by_div[d]) >= 300]
    elif args.quick:
        top5 = ["E0", "SP1", "I1", "D1", "F1"]
        selected_divs = [d for d in top5 if d in by_div]
    else:
        selected_divs = eligible_divs

    if not selected_divs:
        raise SystemExit("No hay divisiones elegibles (>=300 partidos) para evaluar.")

    tune_div = "SP1" if "SP1" in selected_divs else selected_divs[0]
    phi_candidates = [0.0015, 0.0019, 0.0025]
    l2_candidates = [0.01, 0.25, 0.75, 1.5, 3.0, 5.0]
    print(f"[Eval] Grid-search (phi, l2_reg) en {tune_div}...")
    best_phi, best_l2, tuning_table = tune_phi_and_l2(by_div[tune_div], phi_candidates, l2_candidates)
    print(f"[Eval] Mejor en {tune_div}: phi={best_phi}, l2_reg={best_l2}")
    for row in tuning_table:
        if row["phi"] == best_phi:
            print(f"   phi={row['phi']} l2={row['l2_reg']:<4} -> LL={row['log_loss']:.5f} RPS={row['rps']:.5f} ECE={row['ece']:.5f}")

    per_div_report: dict[str, dict] = {}
    all_shrunk, all_cal, all_mkt_prop, all_mkt_pow, all_blend, all_odds, all_actuals = (
        [],
        [],
        [],
        [],
        [],
        [],
        [],
    )
    temps_final, weights_final = [], []

    print("\nDiv   | N    | ShrkLL CalLL  PwrLL  BldLL | CalRPS PwrRPS BldRPS | CalECE | CalYld% (N)  | BldYld% (N)")
    print("-" * 108)

    for div in selected_divs:
        ev = evaluate_division(by_div[div], phi=best_phi, l2_reg=best_l2)
        if ev["evaluated_matches"] == 0:
            print(f"{div:<5} | 0    | (sin cuotas reales válidas, omitida)")
            continue
        raw = ev.pop("_raw")
        per_div_report[div] = ev

        all_shrunk.extend(raw["shrunk_preds"])
        all_cal.extend(raw["cal_preds"])
        all_mkt_prop.extend(raw["market_prop_preds"])
        all_mkt_pow.extend(raw["market_power_preds"])
        all_blend.extend(raw["blend_cal_preds"])
        all_odds.extend(raw["odds_list"])
        all_actuals.extend(raw["actuals"])

        temps_final.append(ev["last_params"]["temperature"])
        weights_final.append(ev["last_params"]["blend_weight_model"])

        ms = ev["model_shrunk"]
        mc = ev["model_cal"]
        kp = ev["market_power"]
        bc = ev["blend_cal"]
        bc_bet = ev["betting_cal_edge5"]
        bb_bet = ev["betting_blend_edge5"]
        print(
            f"{div:<5} | {mc['n']:<4} | {ms['log_loss']:.4f} {mc['log_loss']:.4f} {kp['log_loss']:.4f} {bc['log_loss']:.4f} | "
            f"{mc['rps']:.4f} {kp['rps']:.4f} {bc['rps']:.4f} | {mc['ece']:.4f} | "
            f"{bc_bet['yield_pct']:+6.2f}% ({bc_bet['n_bets']:>3}) | {bb_bet['yield_pct']:+6.2f}% ({bb_bet['n_bets']:>3})"
        )

    overall = {
        "evaluated_matches": len(all_actuals),
        "median_temperature": round(float(np.median(temps_final)), 4) if temps_final else 1.0,
        "mean_temperature": round(float(np.mean(temps_final)), 4) if temps_final else 1.0,
        "median_blend_weight_model": round(float(np.median(weights_final)), 4) if weights_final else 0.2,
        "mean_blend_weight_model": round(float(np.mean(weights_final)), 4) if weights_final else 0.2,
        "model_shrunk": compute_metrics(all_shrunk, all_actuals),
        "model_cal": compute_metrics(all_cal, all_actuals),
        "market_prop": compute_metrics(all_mkt_prop, all_actuals),
        "market_power": compute_metrics(all_mkt_pow, all_actuals),
        "blend_cal": compute_metrics(all_blend, all_actuals),
        "betting_shrunk_edge5": simulate_flat_betting(all_shrunk, all_odds, all_actuals, min_edge=0.05),
        "betting_cal_edge5": simulate_flat_betting(all_cal, all_odds, all_actuals, min_edge=0.05),
        "betting_blend_edge5": simulate_flat_betting(all_blend, all_odds, all_actuals, min_edge=0.05),
        "calibration_home_shrunk": compute_calibration_bins(all_shrunk, all_actuals, n_bins=10),
        "calibration_home_cal": compute_calibration_bins(all_cal, all_actuals, n_bins=10),
        "calibration_home_market_power": compute_calibration_bins(all_mkt_pow, all_actuals, n_bins=10),
        "calibration_home_blend": compute_calibration_bins(all_blend, all_actuals, n_bins=10),
    }

    oms = overall["model_shrunk"]
    omc = overall["model_cal"]
    okp = overall["market_power"]
    obc = overall["blend_cal"]
    ob_cal = overall["betting_cal_edge5"]
    ob_bld = overall["betting_blend_edge5"]
    print("-" * 108)
    print(
        f"TOTAL | {omc['n']:<4} | {oms['log_loss']:.4f} {omc['log_loss']:.4f} {okp['log_loss']:.4f} {obc['log_loss']:.4f} | "
        f"{omc['rps']:.4f} {okp['rps']:.4f} {obc['rps']:.4f} | {omc['ece']:.4f} | "
        f"{ob_cal['yield_pct']:+6.2f}% ({ob_cal['n_bets']:>3}) | {ob_bld['yield_pct']:+6.2f}% ({ob_bld['n_bets']:>3})"
    )
    print(
        f"[Eval] T mediana={overall['median_temperature']:.4f} (media={overall['mean_temperature']:.4f}) | "
        f"w_model mediana={overall['median_blend_weight_model']:.4f} (media={overall['mean_blend_weight_model']:.4f})"
    )

    report = {
        "generated_at": datetime.now().isoformat(),
        "elapsed_seconds": round(time.time() - t_start, 2),
        "divisions_evaluated": sorted(per_div_report.keys()),
        "tuning": {
            "division": tune_div,
            "candidates": tuning_table,
            "selected_phi": best_phi,
            "selected_l2_reg": best_l2,
        },
        "overall": overall,
        "per_division": per_div_report,
    }

    Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[Eval] Reporte guardado en {args.out} ({report['elapsed_seconds']}s)")


if __name__ == "__main__":
    main()

