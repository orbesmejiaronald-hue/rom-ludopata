# Evaluación y Mejoras Analíticas Fase 2 — ROM SPORT

**Fecha:** 2026-12-01  
**Reporte de benchmark:** `evaluation_report_phase2.json`  
**Pruebas:** `test_dixon_coles.py` y `test_phase2_analytics.py` (ambas en PASS)

---

## 1. Higiene del dataset (`historical_results.json` y `download_historical_data.py`)

- Eliminados **1,578 registros duplicados** bajo `div == "RSA"` que replicaban partidos de `USA` (MLS), pasando de `28,171` a `26,593` partidos.
- Anuladas (`null`) **1,788 cuotas ficticias** `(2.0, 3.2, 3.0)` en `INT` y `UNL` para impedir que contaminen calibraciones o simulaciones de rentabilidad.
- Actualizado `download_historical_data.py` para omitir `RSA`, deduplicar por `(fecha, local, visitante)` y guardar `None` cuando no exista cuota real `> 1.0`.

---

## 2. Ajuste de hiperparámetros (`SP1`, walk-forward, `phi = 0.0019`)

| `l2_reg` | Log-loss (`SP1`) | RPS (`SP1`) | ECE `P(H)` (`SP1`) |
|---:|---:|---:|---:|
| `0.01` | `0.98625` | `0.20109` | `0.04363` |
| `0.25` | `0.98045` | `0.20024` | `0.04117` |
| `0.75` | `0.97859` | `0.19984` | `0.04158` |
| `1.50` | `0.97772` | `0.19958` | `0.04007` |
| **`3.00`** | **`0.97722`** | **`0.19937`** | **`0.03805`** |
| `5.00` | `0.97729` | `0.19933` | `0.04597` |

Se seleccionó `phi = 0.0019` y `l2_reg = 3.0` (`100%` de convergencia en todos los reentrenamientos de las 23 ligas evaluadas).

---

## 3. Comparativa Fase 1 vs Fase 2 (23 ligas limpias, `N = 16,131` partidos)

| Serie | Log-loss | Brier | RPS | Accuracy | ECE `P(H)` | Yield plano (`edge ≥ 5%`) |
|---|---:|---:|---:|---:|---:|---:|
| **Fase 1: Modelo bruto (`l2=0.01, T=1.0`)** | `1.02680` | `0.61350` | `0.21050` | `49.07%` | — | `-11.52%` (10,099) |
| **Fase 2: Modelo con shrinkage (`l2=3.0, T=1.0`)** | **`1.01856`** | **`0.61006`** | **`0.20911`** | **`49.25%`** | **`0.01002`** | — |
| Fase 2: Modelo + Temperatura walk-forward (`T mediana=1.0848`) | `1.01967` | `0.61086` | `0.20948` | `49.25%` | `0.01409` | `-13.83%` (10,050) |
| Fase 1: Mercado Bet365 (de-vig proporcional) | `0.99634` | `0.59511` | `0.20227` | `50.90%` | `0.01303` | — |
| **Fase 2: Mercado Bet365 (Power de-vig)** | **`0.99550`** | **`0.59466`** | **`0.20204`** | **`50.90%`** | **`0.00818`** | — |
| Fase 1: Blend 50/50 (sobre mercado proporcional) | `1.00530` | `0.60090` | `0.20490` | `50.37%` | — | `-13.85%` (5,088) |
| **Fase 2: Blend calibrado (`w_model` medio `0.05`, Power de-vig)** | **`0.99670`** | **`0.59541`** | **`0.20238`** | **`50.77%`** | **`0.00847`** | `-12.33%` (565) |

### Hallazgos empíricos clave
1. **El shrinkage `l2_reg = 3.0` corrige la sobreconfianza en las colas:** reduce el Log-loss en `-0.00824` y lleva el ECE global del modelo a **`1.00%` (`0.01002`)** (bin `0.0–0.1`: `7.60%` predicho vs `11.81%` real; bin `0.8–0.9`: `83.67%` vs `84.79%`), superando incluso al escalado de temperatura por liga (`LL 1.01856` vs `1.01967`, `ECE 0.01002` vs `0.01409`), por lo que en producción se fijó `l2_reg = 3.0` y `temperature = 1.0`.
2. **Power de-vig mejora al mercado proporcional:** reduce el ECE del mercado de `1.30%` a **`0.82%`** y mejora Log-loss, Brier y RPS.
3. **Anclaje realista con mercado:** el peso óptimo medio del modelo puro frente a cuotas Bet365 Power-devigged es `w_model = 0.05` (mediana `0.00`), lo que baja el Log-loss del blend de `1.00530` (50/50) a **`0.99670`**.

---

## 4. Mejoras aplicadas en producción

- **`dixon_coles.py`:** reemplazado el ascenso de gradiente manual por `DixonColesModel` con `scipy.optimize.minimize` (L-BFGS-B + gradiente analítico + `l2_reg = 3.0`), `LeagueModelManager` con entrenamiento aislado por liga (`0.63s` inicial / `0.018s` caché en `SP1`), `power_devig`, `american_to_decimal`, `apply_temperature`, `blend_probabilities`, normalización de equipos sin colisiones por subcadenas (0 colisiones intra-liga en todo el histórico) y extracción de medias reales de córners/tarjetas en ligas con datos reales.
- **`simulation_engine.py` y `agent_coordinator.py`:** cálculo analítico exacto (sin ruido de muestreo Monte Carlo) mediante matriz bivariada Dixon-Coles `10×10` y distribución **Binomial Negativa** (`scipy.stats.nbinom.sf`) para córners (`k=6.0`), tarjetas (`k=4.5`) y faltas (`k=10.0`), más matriz `8×8` lista para mapa de calor en UI.
- **`live_data_provider.py`, `data_collector.py` y `market_analyzer.py`:** captura de `draw_moneyline` y cuotas decimales en vivo aunque aún no salgan alineaciones oficiales; cuando hay cuotas reales 1X2, se usan como referencia autoritativa (Kelly fraccional `0.15x` con tope `2%`) y Power de-vig sin dejar que el LLM invente cuotas ni altere probabilidades.
- **`app.py`:** nuevo endpoint `GET /api/evaluation` para exponer `evaluation_report_phase2.json` al frontend en Fase 3.

