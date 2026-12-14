import hmac
import json
import os
import queue
import threading
import uuid
from flask import Flask, Response, g, request, send_from_directory, render_template

app = Flask(__name__, static_folder="static", template_folder="templates")

# Crear carpetas estáticas y de plantillas si no existen
os.makedirs(os.path.join(app.root_path, "templates"), exist_ok=True)
os.makedirs(os.path.join(app.root_path, "static"), exist_ok=True)

# ── MEJORA C: Singletons del coordinator, live provider y control de acceso ────
from agent_coordinator import AgentCoordinator
from access_control import DeviceAccessManager
from live_data_provider import LiveDataProvider, LEAGUES
_coordinator = AgentCoordinator()
_access_mgr = DeviceAccessManager()
_live_provider = LiveDataProvider()
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")

_session_lock = threading.Lock()
_session_queues: dict[str, list[queue.Queue]] = {}

def _notify_device(device_id: str, status: str) -> None:
    with _session_lock:
        queues = list(_session_queues.get(device_id, []))
    for q in queues:
        try:
            q.put_nowait(status)
        except Exception:
            pass
# ─────────────────────────────────────────────────────────────────────────────

def _is_admin_authorized() -> bool:
    key = os.environ.get("ADMIN_KEY", "") or ADMIN_KEY
    if not key:
        return False
    provided = request.headers.get("X-Admin-Key") or request.args.get("key") or ""
    return hmac.compare_digest(str(provided), str(key))

@app.before_request
def enforce_device_access():
    if request.method == "OPTIONS":
        return None
    path = request.path or "/"
    if path in ("/health", "/admin", "/api/heartbeat", "/api/session-stream", "/service-worker.js", "/manifest.json") or path.startswith("/static/") or path.startswith("/api/admin/"):
        return None

    enforce_cap = os.environ.get("DEVICE_AUTH_ENABLED", "false").lower() == "true"

    # En pruebas locales sin cabecera X-Device-Id ni entorno Render, no bloquear test_client()
    is_local_test = (
        not os.environ.get("RENDER")
        and os.environ.get("DEVICE_AUTH_LOCAL", "false").lower() != "true"
        and (request.remote_addr in ("127.0.0.1", "::1", None))
        and not request.headers.get("X-Device-Id")
        and not request.cookies.get("rom_device_id")
    )
    if is_local_test:
        return None

    model = request.headers.get("X-Device-Model", "").strip()
    if not model:
        ua = request.headers.get("User-Agent", "")
        model = "WebView / Navegador" if ua else "Desconocido"
    ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or "")

    dev_id = (
        request.headers.get("X-Device-Id")
        or request.cookies.get("rom_device_id")
        or request.args.get("device_id")
        or ""
    ).strip()
    if not dev_id and not enforce_cap:
        if path != "/":
            return None
        existing = _access_mgr.find_web_device(ip=ip, model=model)
        if existing:
            dev_id = existing
        else:
            dev_id = f"web-{uuid.uuid4().hex[:12]}"
        g.new_web_device_id = dev_id

    ok, reason, _ = _access_mgr.authorize_or_register(dev_id, model=model, ip=ip, enforce_cap=enforce_cap)
    if not ok:
        if path.startswith("/api/"):
            return Response(
                json.dumps({"status": "forbidden", "message": reason}, ensure_ascii=False),
                status=403,
                mimetype="application/json",
            )
        html = f"""<!DOCTYPE html><html lang="es"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>Acceso Restringido · ROM SPORT</title>
        <style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#07080B;color:#F1F5F9;font-family:system-ui,sans-serif;padding:24px;}}
        .box{{max-width:420px;background:#11141C;border:1px solid rgba(239,68,68,.35);border-radius:12px;padding:22px;text-align:center;}}
        h1{{font-size:18px;margin-bottom:10px;color:#EF4444;}}p{{font-size:14px;color:#94A3B8;line-height:1.5;}}</style></head>
        <body><div class="box"><h1>Acceso Restringido</h1><p>{reason}</p></div></body></html>"""
        return Response(html, status=403, mimetype="text/html")

    g.authorized_device_id = dev_id
    return None

# ── MEJORA D: Cabeceras CORS globales + Cookie de dispositivo ─────────────────
@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Device-Id, X-Device-Model, X-Admin-Key"
    dev_id = getattr(g, "authorized_device_id", None)
    if dev_id and (request.headers.get("X-Device-Id") or getattr(g, "new_web_device_id", None)):
        response.set_cookie("rom_device_id", dev_id, max_age=365 * 86400, httponly=True, samesite="Lax")
    return response
# ─────────────────────────────────────────────────────────────────────────────

@app.route("/health")
def health():
    return Response(json.dumps({"status": "ok"}), mimetype="application/json")

@app.route("/api/heartbeat")
def heartbeat():
    dev_id = (request.headers.get("X-Device-Id") or request.cookies.get("rom_device_id") or "").strip()
    ip = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or "")
    if dev_id:
        allowed, reason = _access_mgr.touch(dev_id, ip=ip)
        if not allowed and reason in ("blocked", "kicked"):
            resp = Response(json.dumps({"status": reason}), status=403, mimetype="application/json")
            if reason == "kicked":
                resp.delete_cookie("rom_device_id")
            return resp
    return Response(json.dumps({"status": "ok"}), mimetype="application/json")

@app.route("/api/session-stream")
def session_stream():
    dev_id = (request.headers.get("X-Device-Id") or request.cookies.get("rom_device_id") or "").strip()
    if not dev_id:
        return Response("data: {\"status\":\"ok\"}\n\n", mimetype="text/event-stream")

    q: queue.Queue = queue.Queue()
    with _session_lock:
        _session_queues.setdefault(dev_id, []).append(q)

    def stream():
        try:
            allowed, reason = _access_mgr.touch(dev_id)
            if not allowed and reason in ("blocked", "kicked"):
                yield f"data: {json.dumps({'status': reason})}\n\n"
                return
            yield "data: {\"status\":\"connected\"}\n\n"
            while True:
                try:
                    ev_status = q.get(timeout=25)
                    yield f"data: {json.dumps({'status': ev_status})}\n\n"
                    if ev_status in ("blocked", "kicked"):
                        return
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            with _session_lock:
                lst = _session_queues.get(dev_id, [])
                if q in lst:
                    lst.remove(q)
                if not lst and dev_id in _session_queues:
                    _session_queues.pop(dev_id, None)

    resp = Response(stream(), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp

@app.route("/admin")
def admin_page():
    return render_template("admin.html")

@app.route("/api/admin/devices")
def admin_list_devices():
    if not _is_admin_authorized():
        return Response(json.dumps({"error": "No autorizado"}), status=401, mimetype="application/json")
    return Response(
        json.dumps({"max_devices": _access_mgr.max_devices, "devices": _access_mgr.list_devices()}, ensure_ascii=False),
        mimetype="application/json",
    )

@app.route("/api/admin/devices/<path:device_id>/block", methods=["POST"])
def admin_block_device(device_id):
    if not _is_admin_authorized():
        return Response(json.dumps({"error": "No autorizado"}), status=401, mimetype="application/json")
    data = request.get_json(silent=True) or {}
    blocked = bool(data.get("blocked", True))
    ok = _access_mgr.set_blocked(device_id, blocked)
    if ok and blocked:
        _notify_device(device_id, "blocked")
    return Response(json.dumps({"ok": ok}), status=(200 if ok else 404), mimetype="application/json")

@app.route("/api/admin/devices/<path:device_id>/rename", methods=["POST"])
def admin_rename_device(device_id):
    if not _is_admin_authorized():
        return Response(json.dumps({"error": "No autorizado"}), status=401, mimetype="application/json")
    data = request.get_json(silent=True) or {}
    ok = _access_mgr.rename_device(device_id, str(data.get("alias", "")))
    return Response(json.dumps({"ok": ok}), status=(200 if ok else 400), mimetype="application/json")

@app.route("/api/admin/devices/<path:device_id>/kick", methods=["POST"])
def admin_kick_device(device_id):
    if not _is_admin_authorized():
        return Response(json.dumps({"error": "No autorizado"}), status=401, mimetype="application/json")
    ok = _access_mgr.kick_device(device_id)
    if ok:
        _notify_device(device_id, "kicked")
    return Response(json.dumps({"ok": ok}), status=(200 if ok else 404), mimetype="application/json")

@app.route("/api/admin/devices/cleanup", methods=["POST"])
def admin_cleanup_devices():
    if not _is_admin_authorized():
        return Response(json.dumps({"error": "No autorizado"}), status=401, mimetype="application/json")
    removed = _access_mgr.cleanup_disconnected()
    return Response(json.dumps({"ok": True, "removed": removed}), mimetype="application/json")

@app.route("/api/admin/devices/<path:device_id>", methods=["DELETE"])
def admin_delete_device(device_id):
    if not _is_admin_authorized():
        return Response(json.dumps({"error": "No autorizado"}), status=401, mimetype="application/json")
    ok = _access_mgr.delete_device(device_id)
    return Response(json.dumps({"ok": ok}), status=(200 if ok else 404), mimetype="application/json")

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/service-worker.js")
def service_worker():
    return send_from_directory(app.static_folder, "service-worker.js")

@app.route("/manifest.json")
def manifest():
    return send_from_directory(app.static_folder, "manifest.json")

@app.route("/api/analyze")
def analyze():
    local = request.args.get("local", "").strip()
    visitor = request.args.get("visitor", "").strip()
    neutral = request.args.get("neutral", "false").strip().lower() == "true"

    if not local or not visitor:
        return Response(
            "data: " + json.dumps({"status": "error", "message": "Equipos no provistos."}) + "\n\n",
            mimetype="text/event-stream"
        )

    def generate():
        try:
            generator = _coordinator.run_full_analysis_generator(local, visitor, neutral_venue_override=neutral)
            for event in generator:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception as e:
            import traceback
            traceback.print_exc()
            yield f"data: {json.dumps({'status': 'error', 'message': f'Error en el análisis: {str(e)}'}, ensure_ascii=False)}\n\n"

    response = Response(generate(), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response

@app.route("/api/chat", methods=["GET", "POST"])
def chat():
    # Soporta GET con params para EventSource y POST JSON
    message = request.args.get("message", "").strip()
    history_raw = request.args.get("history", "").strip()
    history = []

    if not message and request.method == "POST":
        data = request.get_json(silent=True)
        if isinstance(data, dict):
            value = data.get("message", "")
            if isinstance(value, str):
                message = value.strip()
            if isinstance(data.get("history"), list):
                history = data.get("history", [])[-6:]
    elif history_raw:
        try:
            parsed_hist = json.loads(history_raw)
            if isinstance(parsed_hist, list):
                history = parsed_hist[-6:]
        except Exception:
            history = []

    if not message:
        return Response(
            "data: " + json.dumps({"status": "error", "message": "Mensaje vacío."}) + "\n\n",
            mimetype="text/event-stream"
        )

    def generate_chat():
        try:
            # 1. Decidir si requiere búsqueda en internet
            search_prompt = f"""
            Analiza el mensaje del usuario para un chat de apuestas y pronósticos deportivos:
            "{message}"
            
            Determina si responder a este mensaje requiere buscar información actualizada en tiempo real en internet (como alineaciones, resultados recientes, cuotas, árbitros, etc.).
            - Si requiere búsqueda, responde ÚNICAMENTE con los términos de búsqueda óptimos en inglés o español (máximo 5-6 palabras).
            - Si no requiere búsqueda (ej. saludos, preguntas generales sobre apuestas, explicaciones de conceptos o sobre el funcionamiento de la app), responde con la palabra 'NO_SEARCH'.
            
            Respuesta:
            """
            
            search_query = _coordinator.gemini_client.generate_content(search_prompt).strip()
            
            context = ""
            if "NO_SEARCH" not in search_query and len(search_query) > 2:
                yield f"data: {json.dumps({'status': 'searching', 'message': f'Buscando en internet: {search_query}...'}, ensure_ascii=False)}\n\n"
                search_results = _coordinator.collector.search_duckduckgo(search_query, max_results=5)
                if search_results:
                    context = "Información obtenida de internet en tiempo real:\n"
                    for res in search_results:
                        context += f"- Enlace: {res['url']}\n  Contenido: {res['snippet']}\n"
                    yield f"data: {json.dumps({'status': 'context_found', 'message': 'Analizando información recopilada...'}, ensure_ascii=False)}\n\n"
                else:
                    yield f"data: {json.dumps({'status': 'no_results', 'message': 'No se encontraron resultados en internet, respondiendo con conocimiento interno...'}, ensure_ascii=False)}\n\n"
            
            history_block = ""
            if history:
                lines = []
                for turn in history:
                    if isinstance(turn, dict):
                        role = "Usuario" if turn.get("role") == "user" else "SBIE"
                        txt = str(turn.get("text", ""))[:400]
                        if txt:
                            lines.append(f"{role}: {txt}")
                if lines:
                    history_block = "Historial reciente de la conversación:\n" + "\n".join(lines) + "\n\n"

            system_instruction = """
            Eres SBIE (Sports Betting Intelligence Engine) integrado en ROM SPORT 2.1 (Terminal Cuantitativa).
            Motor interno verificado de ROM SPORT 2.1: Dixon-Coles MLE aislado por liga con señal compuesta de tiros (HST/AST + HS/AS), decaimiento temporal dual, Binomial Negativa para córners/tarjetas, Power de-vigging y Kelly fraccional 0.15x (tope 2%). Evaluación walk-forward sobre 16,145 partidos en 23 ligas: Log-Loss 1.01614, RPS 0.20832.
            No eres un tipster ni haces apuestas impulsivas. Si te proveen contexto de internet en tiempo real, úsalo rigurosamente; si falta información, admítelo. Nunca inventes estadísticas, lesiones ni cuotas. Prohibido usar 'apuesta segura' o 'ganador garantizado'. Responde en español en Markdown limpio.
            """
            
            prompt = f"""
            {history_block}Mensaje actual del usuario: {message}
            
            {context}
            
            Responde al usuario en español usando formato Markdown limpio.
            """
            
            yield f"data: {json.dumps({'status': 'generating'}, ensure_ascii=False)}\n\n"
            
            stream_gen = _coordinator.gemini_client.generate_content_stream(prompt, system_instruction=system_instruction)
            for chunk in stream_gen:
                yield f"data: {json.dumps({'status': 'chunk', 'text': chunk}, ensure_ascii=False)}\n\n"
            
            yield f"data: {json.dumps({'status': 'done'}, ensure_ascii=False)}\n\n"
            
        except Exception as e:
            yield f"data: {json.dumps({'status': 'error', 'message': f'Error en el chat: {str(e)}'}, ensure_ascii=False)}\n\n"

    response = Response(generate_chat(), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Accel-Buffering"] = "no"
    return response

@app.route("/api/matches/today")
def matches_today():
    try:
        league = request.args.get("league", "ita.1").strip()
        matches = _live_provider.get_today_matches(league)
        return Response(json.dumps({
            "status": "success",
            "league": league,
            "league_name": LEAGUES.get(league, {}).get("name", league),
            "count": len(matches),
            "matches": matches
        }, ensure_ascii=False), mimetype="application/json")
    except Exception as e:
        return Response(json.dumps({"status": "error", "message": str(e)}), status=500, mimetype="application/json")

@app.route("/api/matches/featured")
def matches_featured():
    try:
        featured = _live_provider.get_featured_matches(limit=5)
        return Response(json.dumps({"status": "success", "count": len(featured), "matches": featured}, ensure_ascii=False), mimetype="application/json")
    except Exception as e:
        return Response(json.dumps({"status": "error", "message": str(e)}), status=500, mimetype="application/json")


@app.route("/api/search-matches")
def search_matches_route():
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return Response(json.dumps({"status": "success", "live_matches": [], "historical_teams": []}, ensure_ascii=False), mimetype="application/json")
    try:
        live_matches = _live_provider.search_matches(q, limit=12)
        from dixon_coles import get_league_manager
        mgr = get_league_manager()
        mgr._ensure_loaded()
        q_low = q.lower()
        teams_found = set()
        for div_rows in mgr._matches_by_div.values():
            for row in div_rows:
                for key in ("home", "away"):
                    name = str(row.get(key) or "")
                    if q_low in name.lower():
                        teams_found.add(name)
                if len(teams_found) >= 25:
                    break
            if len(teams_found) >= 25:
                break
        return Response(
            json.dumps(
                {
                    "status": "success",
                    "live_matches": live_matches,
                    "historical_teams": sorted(teams_found)[:12],
                },
                ensure_ascii=False,
            ),
            mimetype="application/json",
        )
    except Exception as e:
        return Response(json.dumps({"status": "error", "message": str(e)}), status=500, mimetype="application/json")

@app.route("/api/history")
def history():
    try:
        import os
        history_path = "historical_simulations.json"
        if os.path.exists(history_path):
            with open(history_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if not isinstance(data, list):
                    data = []
            return Response(json.dumps({"status": "success", "count": len(data), "history": data}, ensure_ascii=False), mimetype="application/json")
        return Response(json.dumps({"status": "success", "count": 0, "history": []}), mimetype="application/json")
    except Exception as e:
        return Response(json.dumps({"status": "error", "message": str(e)}), status=500, mimetype="application/json")

@app.route("/api/backtest")
def backtest():
    try:
        with open("backtest_summary.json", "r", encoding="utf-8") as f:
            data = json.load(f)
        return Response(json.dumps(data, ensure_ascii=False), mimetype="application/json")
    except Exception as e:
        return Response(json.dumps({"error": str(e)}), status=500, mimetype="application/json")

@app.route("/api/evaluation")
def evaluation_metrics():
    try:
        import os
        path = "evaluation_report_phase2.json" if os.path.exists("evaluation_report_phase2.json") else "evaluation_report.json"
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return Response(json.dumps(data, ensure_ascii=False), mimetype="application/json")
    except Exception as e:
        return Response(json.dumps({"error": str(e)}), status=500, mimetype="application/json")


def _run_quick_predict_core(local: str, visitor: str, neutral: bool = False, market_odds=None) -> dict:
    from dixon_coles import american_to_decimal, get_league_manager, power_devig

    ref_text = ""
    odds_source = "mercado_usuario" if market_odds else "cuota_justa_mle"
    if market_odds is None:
        try:
            live_m = _live_provider.find_match_by_teams(local, visitor)
            if live_m:
                ref_text = str(live_m.get("referee") or "")
                lo = live_m.get("odds") or {}
                oh = lo.get("home_decimal") or american_to_decimal(lo.get("home_moneyline"))
                od = lo.get("draw_decimal") or american_to_decimal(lo.get("draw_moneyline"))
                oa = lo.get("away_decimal") or american_to_decimal(lo.get("away_moneyline"))
                if oh and od and oa and float(oh) > 1.01 and float(od) > 1.01 and float(oa) > 1.01:
                    market_odds = (float(oh), float(od), float(oa))
                    odds_source = "mercado_vivo_espn"
        except Exception:
            pass

    mgr = get_league_manager()
    res = mgr.predict_match(
        local,
        visitor,
        neutral_venue=neutral,
        market_odds=market_odds,
        weight_model=0.05,
    )
    if not res.get("found"):
        return {
            "status": "not_found",
            "local": local,
            "visitor": visitor,
            "message": "Equipos no encontrados juntos en una liga histórica. Usa Análisis Completo con IA.",
        }

    pred = res["prediction"]
    sec = res.get("secondary_stats") or {}
    lc = sec.get("local_corners_mean", 5.0)
    vc = sec.get("visitor_corners_mean", 4.0)
    cm = sec.get("cards_mean", 4.0)
    sec_source = "secondary_poisson"

    try:
        from ml_pipeline_v2.secondary_predictor import predict_secondary_markets

        lgbm_sec = predict_secondary_markets(
            division=res.get("division", ""),
            home_team=local,
            away_team=visitor,
            sec_stats=sec,
            live_odds=market_odds,
            referee_text=ref_text,
        )
        if lgbm_sec:
            lc = lgbm_sec["local_corners_mean"]
            vc = lgbm_sec["visitor_corners_mean"]
            cm = lgbm_sec["cards_mean"]
            sec_source = lgbm_sec.get("source", "lgbm_hybrid")
    except Exception:
        pass

    mc_stats = _coordinator.sim_engine._run_monte_carlo_simulation(
        pred["home_lambda"],
        pred["away_lambda"],
        lc,
        vc,
        cm,
        fouls_mean=24.0,
        rho=pred.get("rho", 0.0),
        temperature=pred.get("temperature", 1.0),
        market_probs=res.get("market_probs"),
        weight_model=0.05,
    )
    mc_stats["league_div"] = res.get("division")
    mc_stats["confidence_level"] = res.get("confidence_level", "Media")
    mc_stats["sample_matches_home"] = res.get("sample_matches_home", 0)
    mc_stats["sample_matches_away"] = res.get("sample_matches_away", 0)

    p_loc = mc_stats["probabilidad_victoria_local"]
    p_emp = mc_stats["probabilidad_empate"]
    p_vis = mc_stats["probabilidad_victoria_visitante"]

    c_loc = round(100.0 / p_loc, 2) if p_loc > 2 else 25.0
    c_emp = round(100.0 / p_emp, 2) if p_emp > 2 else 25.0
    c_vis = round(100.0 / p_vis, 2) if p_vis > 2 else 25.0

    def _calc_ev(prob_pct, cuota, fraction=0.15, max_stake=2.0):
        p = float(prob_pct) / 100.0
        q = 1.0 - p
        b = float(cuota) - 1.0
        if b <= 0.001 or p <= 0.001:
            return {"ev_percent": 0.0, "stake_sugerido_pct": 0.0, "hay_valor": False, "categoria": "Sin Valor"}
        ev = (p * b - q) * 100.0
        full_kelly = max(0.0, (b * p - q) / b)
        stake = min(max_stake, round(full_kelly * fraction * 100.0, 2))
        cat = "Valor Alto (+EV)" if ev >= 5.0 else ("Valor Moderado (+EV)" if ev > 1.5 else "Cuota Ajustada / Trampa")
        return {
            "ev_percent": round(ev, 2),
            "cuota_mercado": round(cuota, 2),
            "cuota_justa": round(1.0 / p, 2) if p > 0 else 99.0,
            "stake_sugerido_pct": stake,
            "hay_valor": ev > 1.5,
            "categoria": cat,
        }

    mkt_loc, mkt_emp, mkt_vis = market_odds if market_odds else (c_loc, c_emp, c_vis)
    p_pwr = power_devig(mkt_loc, mkt_emp, mkt_vis) if market_odds else (p_loc / 100.0, p_emp / 100.0, p_vis / 100.0)
    analisis_ev = {
        "local_1": _calc_ev(mc_stats["probabilidad_modelo_puro_local"], mkt_loc),
        "empate_X": _calc_ev(mc_stats["probabilidad_modelo_puro_empate"], mkt_emp),
        "visitante_2": _calc_ev(mc_stats["probabilidad_modelo_puro_visitante"], mkt_vis),
    }

    best_key, best_data = max(analisis_ev.items(), key=lambda kv: kv[1]["ev_percent"])
    best_ev = best_data["ev_percent"]
    if market_odds and best_ev >= 2.0:
        pick_name = local if best_key == "local_1" else (visitor if best_key == "visitante_2" else "Empate")
        cap_1x2 = {
            "tipo": "VALOR_ENCONTRADO",
            "pick": pick_name,
            "ev_percent": best_ev,
            "cuota_mercado": best_data["cuota_mercado"],
            "stake_kelly_sugerido": best_data["stake_sugerido_pct"],
            "justificacion": f"Modelo MLE estima cuota justa {best_data['cuota_justa']} frente a {best_data['cuota_mercado']} del mercado (+{best_ev:.1f}% EV).",
        }
    else:
        fav = local if p_loc >= p_vis else visitor
        fav_p = max(p_loc, p_vis)
        cap_1x2 = {
            "tipo": "SIN_VALOR_GANADOR",
            "pick": f"Doble Oportunidad ({fav} o Empate)",
            "ev_percent": best_ev if market_odds else 0.0,
            "cuota_mercado": mkt_loc if p_loc >= p_vis else mkt_vis,
            "stake_kelly_sugerido": 0.0,
            "justificacion": (
                f"{fav} lidera con {fav_p:.1f}% tras el ajuste. Sin +EV claro frente a las cuotas ingresadas."
                if market_odds
                else f"{fav} lidera con {fav_p:.1f}% según Dixon-Coles MLE ({res['division']}). Ingresa cuotas 1X2 para detectar +EV."
            ),
        }

    p_o15 = mc_stats["probabilidad_over_1_5"]
    p_o25 = mc_stats["probabilidad_over_2_5"]
    lam_tot = mc_stats["promedio_goles_local"] + mc_stats["promedio_goles_visitante"]
    if p_o15 >= 75.0:
        pick_g, prob_g = "Más de 1.5 Goles", p_o15
    elif p_o25 >= 55.0:
        pick_g, prob_g = "Más de 2.5 Goles", p_o25
    else:
        pick_g, prob_g = "Menos de 2.5 Goles", 100.0 - p_o25

    p_corn = mc_stats["probabilidad_over_8_5_corners"]
    tot_corn = lc + vc
    p_cards = mc_stats["probabilidad_over_3_5_cards"]

    capsulas = {
        "ganador_1x2": cap_1x2,
        "goles": {
            "pick": pick_g,
            "probabilidad": round(prob_g, 1),
            "goles_esperados_combinados": round(lam_tot, 2),
            "justificacion": f"xG combinado {lam_tot:.2f} goles (L {mc_stats['promedio_goles_local']:.2f} | V {mc_stats['promedio_goles_visitante']:.2f}).",
        },
        "corners": {
            "pick": "Más de 8.5 Córners" if p_corn >= 55.0 else "Menos de 10.5 Córners",
            "probabilidad": round(p_corn if p_corn >= 55.0 else (100.0 - mc_stats["probabilidad_over_10_5_corners"]), 1),
            "promedio_esperado": round(tot_corn, 1),
            "justificacion": f"Proyección {tot_corn:.1f} córners ({sec_source}, NegBin k=6.0)." if sec else "Media base de liga (sin datos históricos de córners).",
        },
        "disciplina_arbitro": {
            "pick": "Más de 3.5 Tarjetas" if p_cards >= 55.0 else "Menos de 4.5 Tarjetas",
            "probabilidad": round(p_cards if p_cards >= 55.0 else (100.0 - mc_stats["probabilidad_over_4_5_cards"]), 1),
            "arbitro": "Vista Rápida MLE",
            "perfil_arbitral": "Híbrido LGBM" if sec_source == "lgbm_hybrid" else ("Media Histórica Liga" if sec else "Referencia Estándar"),
            "promedio_tarjetas": round(cm, 1),
            "justificacion": f"Proyección disciplinaria de {cm:.1f} tarjetas ({sec_source}, NegBin k=4.5).",
        },
    }

    return {
        "status": "success",
        "mode": "quick_mle",
        "secondary_source": sec_source,
        "local": local,
        "visitor": visitor,
        "division": res.get("division"),
        "confidence_level": res.get("confidence_level", "Media"),
        "sample_matches_home": res.get("sample_matches_home", 0),
        "sample_matches_away": res.get("sample_matches_away", 0),
        "market_analysis": {
            "estadisticas_simuladas": {
                "probabilidad_local_porcentaje": p_loc,
                "probabilidad_empate_porcentaje": p_emp,
                "probabilidad_visitante_porcentaje": p_vis,
                "probabilidad_modelo_puro_local": mc_stats["probabilidad_modelo_puro_local"],
                "probabilidad_modelo_puro_empate": mc_stats["probabilidad_modelo_puro_empate"],
                "probabilidad_modelo_puro_visitante": mc_stats["probabilidad_modelo_puro_visitante"],
                "probabilidad_over_1_5_porcentaje": p_o15,
                "probabilidad_over_2_5_porcentaje": p_o25,
                "probabilidad_over_3_5_goles_porcentaje": mc_stats["probabilidad_over_3_5"],
                "probabilidad_btts": mc_stats["probabilidad_btts"],
                "probabilidad_over_8_5_corners_porcentaje": mc_stats["probabilidad_over_8_5_corners"],
                "probabilidad_over_9_5_corners_porcentaje": mc_stats["probabilidad_over_9_5_corners"],
                "probabilidad_over_10_5_corners_porcentaje": mc_stats["probabilidad_over_10_5_corners"],
                "probabilidad_over_3_5_tarjetas_porcentaje": mc_stats["probabilidad_over_3_5_cards"],
                "probabilidad_over_4_5_tarjetas_porcentaje": mc_stats["probabilidad_over_4_5_cards"],
                "probabilidad_over_5_5_tarjetas_porcentaje": mc_stats["probabilidad_over_5_5_cards"],
                "promedio_goles_local": mc_stats["promedio_goles_local"],
                "promedio_goles_visitante": mc_stats["promedio_goles_visitante"],
                "promedio_tiros_esquina_local": lc,
                "promedio_tiros_esquina_visitante": vc,
                "promedio_tarjetas_amarillas": cm,
                "marcadores_probables": mc_stats["marcadores_probables"],
                "matriz_marcadores": mc_stats["matriz_marcadores"],
                "fuente_probabilidades": mc_stats["fuente_probabilidades"],
                "league_div": res.get("division"),
                "confidence_level": res.get("confidence_level", "Media"),
                "sample_matches_home": res.get("sample_matches_home", 0),
                "sample_matches_away": res.get("sample_matches_away", 0),
                **(
                    {
                        "probabilidad_mercado_local": mc_stats["probabilidad_mercado_local"],
                        "probabilidad_mercado_empate": mc_stats["probabilidad_mercado_empate"],
                        "probabilidad_mercado_visitante": mc_stats["probabilidad_mercado_visitante"],
                    }
                    if "probabilidad_mercado_local" in mc_stats
                    else {}
                ),
            },
            "datos_mercado": {
                "cuota_local_estimada": mkt_loc,
                "cuota_empate_estimada": mkt_emp,
                "cuota_visitante_estimada": mkt_vis,
                "fuente_cuotas": odds_source,
                "probabilidades_mercado_sin_margen": {
                    "local": round(p_pwr[0] * 100.0, 2),
                    "empate": round(p_pwr[1] * 100.0, 2),
                    "visitante": round(p_pwr[2] * 100.0, 2),
                },
                "analisis_cuantitativo_ev": analisis_ev,
            },
        },
        "capsulas_pronostico": capsulas,
    }


@app.route("/api/quick-predict")
def quick_predict():
    local = request.args.get("local", "").strip()
    visitor = request.args.get("visitor", "").strip()
    neutral = request.args.get("neutral", "false").strip().lower() == "true"

    if not local or not visitor:
        return Response(
            json.dumps({"status": "error", "message": "Debes ingresar equipo local y visitante."}, ensure_ascii=False),
            status=400,
            mimetype="application/json",
        )

    def _parse_odd(key):
        val = request.args.get(key, "").strip()
        if not val:
            return None
        try:
            f = float(val)
            return f if f > 1.01 else None
        except ValueError:
            return None

    oh, od, oa = _parse_odd("odds_h"), _parse_odd("odds_d"), _parse_odd("odds_a")
    market_odds = (oh, od, oa) if (oh and od and oa) else None

    try:
        payload = _run_quick_predict_core(local, visitor, neutral=neutral, market_odds=market_odds)
        return Response(json.dumps(payload, ensure_ascii=False), mimetype="application/json")
    except Exception as e:
        return Response(json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False), status=500, mimetype="application/json")


@app.route("/api/batch-predict", methods=["POST"])
def batch_predict():
    body = request.get_json(silent=True) or {}
    items = body.get("matches") or []
    if not isinstance(items, list) or not items:
        return Response(
            json.dumps({"status": "error", "message": "Envía al menos un partido en 'matches'."}, ensure_ascii=False),
            status=400,
            mimetype="application/json",
        )
    items = items[:15]

    from concurrent.futures import ThreadPoolExecutor

    def _eval_one(item):
        loc = str(item.get("local") or "").strip()
        vis = str(item.get("visitor") or "").strip()
        neu = bool(item.get("neutral", False))
        if not loc or not vis:
            return {"status": "error", "local": loc, "visitor": vis, "message": "Falta equipo local o visitante."}
        try:
            oh = float(item["odds_h"]) if item.get("odds_h") else None
            od = float(item["odds_d"]) if item.get("odds_d") else None
            oa = float(item["odds_a"]) if item.get("odds_a") else None
            mkt = (oh, od, oa) if (oh and od and oa and oh > 1.01 and od > 1.01 and oa > 1.01) else None
        except (ValueError, TypeError):
            mkt = None
        try:
            return _run_quick_predict_core(loc, vis, neutral=neu, market_odds=mkt)
        except Exception as exc:
            return {"status": "error", "local": loc, "visitor": vis, "message": str(exc)}

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_eval_one, items))

    return Response(
        json.dumps({"status": "success", "count": len(results), "results": results}, ensure_ascii=False),
        mimetype="application/json",
    )

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
