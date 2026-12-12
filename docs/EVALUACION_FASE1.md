# Evaluación Temporal Fase 1 — ROM SPORT

**Fecha:** 2026-12-01  
**Script:** `evaluation.py` (clase `DixonColesMLE` con intercepto de liga, ajuste L-BFGS-B, validación walk-forward estricta `date < fecha_partido`, reentrenamiento cada 7 días, ventana de 730 días, sin modificar archivos de producción).  
**Reporte completo:** `evaluation_report.json`

---

## 1. Ajuste del parámetro de decaimiento temporal (`phi`)

Evaluado en `SP1` (LaLiga, 741 partidos fuera de muestra tras 35 % de calentamiento):

| `phi` | Log-loss | RPS | Tiempo (s) |
|---:|---:|---:|---:|
| `0.0` | `0.98793` | `0.20193` | 1.80 |
| `0.001` | `0.98653` | `0.20134` | 1.85 |
| **`0.0019`** | **`0.98625`** | **`0.20109`** | 1.85 |
| `0.003` | `0.98683` | `0.20106` | 2.01 |

Se seleccionó `phi = 0.0019` (vida media aproximada de 365 días) por obtener la menor `log_loss` en `SP1`.

---

## 2. Resumen global (Modelo vs Mercado Bet365 vs Blend 50/50)

### 2.1 Total bruto (26 divisiones ≥ 300 partidos, `N = 18,320`)

| Fuente | Log-loss | Brier | RPS | Accuracy | Apuestas (`edge ≥ 5%`) | Yield plano |
|---|---:|---:|---:|---:|---:|---:|
| Modelo (`DixonColesMLE`) | `1.0336` | — | `0.2106` | `49.4%` | 11,799 | `-7.40%` |
| Mercado (`Bet365` sin margen) | `1.0019` | — | `0.2048` | — | — | — |
| Blend 50/50 (log-space) | `1.0044` | — | `0.2047` | — | 6,345 | `-6.30%` |

*(Los valores Brier por división y globales están en `evaluation_report.json`.)*

### 2.2 Ligas limpias con cuotas reales (23 divisiones, `N = 16,131`)

Al auditar los resultados se detectaron tres anomalías en `historical_results.json` que distorsionan el agregado bruto:
1. **`INT` y `UNL`** tienen cuotas constantes ficticias `(2.0, 3.2, 3.0)` en los partidos revisados (generando yields artificiales de `+37.03%` y `+32.44%` y RPS de mercado `0.2307` y `0.2384`).
2. **`RSA`** contiene los mismos partidos y cuotas que **`USA`** (MLS; 1,026 partidos evaluados con métricas idénticas).

Excluyendo `INT`, `UNL` y la duplicada `RSA`, los resultados reales en las **23 ligas de clubes con cuotas reales** (`N = 16,131`) son:

| Fuente | Log-loss | Brier | RPS | Accuracy | Apuestas (`edge ≥ 5%`) | Ganancia (u) | Yield plano |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Modelo (`DixonColesMLE`)** | `1.0268` | `0.6135` | `0.2105` | `49.07%` | 10,099 | `-1,163.79` | **`-11.52%`** |
| **Mercado (`Bet365` sin margen)** | **`0.9963`** | **`0.5951`** | **`0.2023`** | **`50.90%`** | — | — | — |
| **Blend 50/50 (log-space)** | `1.0053` | `0.6009` | `0.2049` | `50.37%` | 5,088 | `-704.91` | **`-13.85%`** |

---

## 3. Top 5 ligas europeas (detalle)

| Liga | `N` | Mod LL | Mkt LL | Bld LL | Mod RPS | Mkt RPS | Bld RPS | Mod Acc | Mod Yield (`N`) | Bld Yield (`N`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `E0` (Premier) | 741 | `1.0168` | `1.0003` | `1.0028` | `0.2070` | `0.2028` | `0.2037` | `49.3%` | `+9.58%` (490) | `+0.61%` (255) |
| `SP1` (LaLiga) | 741 | `0.9862` | `0.9559` | `0.9661` | `0.2011` | `0.1929` | `0.1958` | `51.8%` | `-18.04%` (470) | `-23.19%` (233) |
| `I1` (Serie A) | 741 | `0.9888` | `0.9638` | `0.9713` | `0.1981` | `0.1896` | `0.1925` | `52.8%` | `-3.12%` (495) | `-7.09%` (261) |
| `D1` (Bundesliga) | 597 | `1.0217` | `0.9713` | `0.9909` | `0.2071` | `0.1963` | `0.2007` | `51.8%` | `-26.39%` (398) | `-26.34%` (209) |
| `F1` (Ligue 1) | 597 | `1.0044` | `0.9692` | `0.9815` | `0.2110` | `0.2019` | `0.2053` | `53.9%` | `-5.19%` (401) | `-0.12%` (221) |

*(Nota sobre `backtest_summary.json`: el archivo histórico previo reportaba `+14.39%` de yield en `SP1` y partidos inconsistentes como cuatro encuentros de Almería como local en tres días; no refleja los datos actuales ni una validación temporal realista.)*

---

## 4. Calibración de probabilidad local (`P(Home)`) — 18,320 partidos

| Rango `P(H)` | `N` (Modelo) | Media pred. Modelo | Frec. real Modelo | `N` (Mercado) | Media pred. Mercado | Frec. real Mercado |
|---|---:|---:|---:|---:|---:|---:|
| `0.0–0.1` | 511 | `4.98%` | `19.18%` | 113 | `8.30%` | `9.73%` |
| `0.1–0.2` | 1,172 | `15.54%` | `21.25%` | 841 | `15.95%` | `11.77%` |
| `0.2–0.3` | 2,314 | `25.56%` | `28.26%` | 2,034 | `25.69%` | `23.75%` |
| `0.3–0.4` | 3,922 | `35.30%` | `37.53%` | 3,961 | `35.29%` | `34.81%` |
| `0.4–0.5` | 4,280 | `44.89%` | `45.00%` | 5,708 | `44.61%` | `45.01%` |
| `0.5–0.6` | 2,926 | `54.68%` | `52.77%` | 3,200 | `54.61%` | `55.75%` |
| `0.6–0.7` | 1,774 | `64.44%` | `62.91%` | 1,561 | `64.40%` | `68.29%` |
| `0.7–0.8` | 849 | `74.52%` | `69.73%` | 687 | `74.30%` | `77.29%` |
| `0.8–0.9` | 368 | `84.28%` | `81.25%` | 213 | `83.30%` | `90.14%` |
| `0.9–1.0` | 204 | `95.16%` | `81.37%` | 2 | `91.17%` | `100.00%` |

**Diagnóstico de calibración:**
- El modelo Dixon-Coles MLE **sobreestima las colas** (cuando predice `<10%` gana `19.18%`; cuando predice `>90%` gana `81.37%`), síntoma clásico de falta de *shrinkage* (regularización más fuerte en `att`/`def` o calibración de temperatura/Platt).
- En la zona central (`0.4–0.5`), el modelo está bien calibrado (`44.89%` vs `45.00%`).
- El mercado muestra el patrón inverso (*favorite-longshot bias*) al quitar el margen proporcionalmente en lugar de usar método Shin/Power.

---

## 5. Conclusión y siguientes pasos

1. **¿Supera el modelo al mercado?** **No.** El mercado Bet365 sin margen supera al `DixonColesMLE` puro en las 23 ligas limpias tanto en `log_loss` (`0.9963` vs `1.0268`), `Brier` (`0.5951` vs `0.6135`), `RPS` (`0.2023` vs `0.2105`) como en `accuracy` (`50.90%` vs `49.07%`). Apostar mecánicamente contra Bet365 con el modelo puro arroja `-11.52%` de yield.
2. **Por qué es valioso haber medido esto:** Confirma que el `+14.39%` de `backtest_summary.json` no era real, establece una línea base honesta (`RPS = 0.2105`) y muestra exactamente dónde se pierde precisión: sobreconfianza en extremos y ausencia de señales fuera de los goles pasados (xG, lesiones, forma reciente, descanso).
3. **Propuesta Fase 2 (Analítica):**
   - Limpiar `historical_results.json` (`RSA` duplicada, `INT`/`UNL` con cuotas sintéticas).
   - Llevar `DixonColesMLE` (por liga + regularización/calibración de temperatura ajustada por CV) a producción (`dixon_coles.py` y `simulation_engine.py`), sustituyendo el descenso de gradiente manual y el ajuste global mezclado.
   - Incorporar **anclaje/blend calibrado con mercado** (`weight_model` óptimo o regresión logística sobre `logit(p_model)` y `logit(p_market)`) y señales de xG / bajas reales.
4. **Propuesta Fase 3 (Visual):**
   - Añadir en `templates/index.html` mapa de calor de marcadores (matriz 8×8/10×10), barras comparativas Modelo vs Mercado, badges de confianza y pestaña de rendimiento real con curvas de calibración y banca.

