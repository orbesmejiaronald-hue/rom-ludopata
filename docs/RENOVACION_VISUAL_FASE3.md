# Renovación Visual y UX Fase 3 — ROM SPORT

**Fecha:** 2026-12-01  
**Archivos modificados:** `templates/index.html`, `app.py`, `live_data_provider.py`, `test_phase2_analytics.py`

---

## 1. Mejoras de Backend para UI

- **`live_data_provider.py` (`get_today_matches`):** extracción segura de `home_logo`, `away_logo`, `home_form` y `away_form` en cada partido del marcador diario.
- **`app.py` (`GET /api/quick-predict`):** endpoint sub-segundo que consulta `LeagueModelManager` y `_run_monte_carlo_simulation` (Dixon-Coles MLE + Binomial Negativa) con soporte opcional de cuotas `odds_h`, `odds_d`, `odds_a` para calcular en vivo Power de-vigging, `+EV`, Kelly fraccional (`0.15x`, tope `2%`) y las 4 cápsulas de decisión junto con la matriz `8×8`.

---

## 2. Renovación Visual en `templates/index.html`

- **Navegación móvil de 4 vistas:** `Terminal` | `Rendimiento` | `Historial` | `Chat IA`.
- **Terminal (`view-terminal`):**
  - Carrusel con esqueletos de carga, escudos de equipos (con monograma de respaldo ante error de carga), hora local con `Intl.DateTimeFormat` y chips de forma reciente (`W`/`D`/`L`).
  - Fila opcional de cuotas 1X2 del mercado y botón **Vista Rápida MLE (<1s)** además del **Análisis Completo IA** vía SSE.
  - Cabecera de partido con liga, **Badge de Confianza** (`Alta`/`Media`/`Baja` + tamaño de muestra `n_local/n_vis`) y fuente de probabilidades.
  - **Comparativa 1X2 Modelo vs Mercado + Semáforo de Valor** (`🟢 +EV`, `🟡 Neutro`, `🔴 Sin Valor`) y barras de mercados secundarios (`BTTS`, `Over 2.5 Goles`, `Over 9.5 Córners`, `Over 4.5 Tarjetas`).
  - **Mapa de Calor de Marcadores** interactivo con selector **`6×6` / `8×8`**, pico resaltado y Top 5 marcadores probables.
  - Subpestañas accesibles (`Escenarios Estocásticos (10)` / `Reporte Ejecutivo`) y corrección de claves de escenario (`simulacion_id`, `escenario`, `goles_local`, `goles_visitante`).
- **Rendimiento (`view-rendimiento`):** conectado a `GET /api/evaluation` con 4 tarjetas KPI (`16,131` partidos, Log-Loss, RPS, ECE), dos gráficas Chart.js (`Curva de Calibración P(Local)` y `RPS por Liga`), nota transparente de resultados y tabla responsiva de las 23 divisiones (apilada en tarjetas en móvil con `@container`).
- **Historial (`view-historial`) y Chat IA (`view-chat`):** conectados a `/api/history` (con carga directa a la Terminal) y `/api/chat` (streaming SSE + `marked.parse()`).
- **Accesibilidad y rendimiento:** viewport con zoom habilitado, `tabular-nums`, transiciones respetando `prefers-reduced-motion: no-preference`, `role="tablist"`/`aria-selected` e indicador por borde en pestañas.

---

## 3. Verificación realizada

- **Compilación y sintaxis:** `py_compile` en `app.py`, `live_data_provider.py`, `test_phase2_analytics.py` (`exit 0`) y `node --check` sobre el `<script>` de `templates/index.html` (`JS_CHECK_EXIT: 0`).
- **Pruebas unitarias e integración (`test_dixon_coles.py` y `test_phase2_analytics.py`):** PASS completo incluyendo `GET /`, `GET /api/evaluation` y `GET /api/quick-predict` (`Real Madrid` vs `Barcelona` con cuotas `1.90/3.80/3.75`).
- **Auditoría visual en Chrome:** bloqueada porque Chrome no tenía habilitado el puerto de depuración remota (`127.0.0.1:9222` / `DevToolsActivePort` inexistente); queda pendiente abrir la app con depuración remota activa para captura visual en vivo.

