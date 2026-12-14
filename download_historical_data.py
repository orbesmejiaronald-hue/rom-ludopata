import os
import json
import csv
import urllib.parse
from datetime import datetime, timedelta
import requests

def parse_date(date_str):
    for fmt in ('%d/%m/%Y', '%d/%m/%y', '%Y-%m-%d', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            pass
    raise ValueError(f"No se pudo parsear la fecha: {date_str}")

def download_csv(url, timeout=10):
    """
    Descarga un archivo CSV desde una URL y retorna sus líneas.
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36"
    }
    response = requests.get(url, headers=headers, allow_redirects=True, timeout=timeout)
    if response.status_code == 200:
        return response.text
    else:
        raise Exception(f"Código de respuesta {response.status_code}")

def parse_odds(row, keys):
    """Parsea una cuota real > 1.0 desde el CSV; retorna None si no existe o es inválida."""
    for k in keys:
        val = row.get(k)
        if val is not None and str(val).strip() != "":
            try:
                f = float(val)
                if f > 1.0:
                    return f
            except (TypeError, ValueError):
                continue
    return None

def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    output_path = os.path.join(base_dir, "historical_results.json")
    
    # 1. Ligas Europeas por temporadas (1era y 2da división)
    seasons = ["2627", "2526", "2425", "2324"]
    european_leagues = [
        {"div": "SP1", "filename": "SP1.csv", "nombre": "LaLiga (España)"},
        {"div": "SP2", "filename": "SP2.csv", "nombre": "Segunda División (España)"},
        {"div": "E0",  "filename": "E0.csv",  "nombre": "Premier League (Inglaterra)"},
        {"div": "E1",  "filename": "E1.csv",  "nombre": "Championship (Inglaterra 2da)"},
        {"div": "E2",  "filename": "E2.csv",  "nombre": "League One (Inglaterra 3ra)"},
        {"div": "D1",  "filename": "D1.csv",  "nombre": "Bundesliga (Alemania)"},
        {"div": "D2",  "filename": "D2.csv",  "nombre": "2. Bundesliga (Alemania 2da)"},
        {"div": "I1",  "filename": "I1.csv",  "nombre": "Serie A (Italia)"},
        {"div": "I2",  "filename": "I2.csv",  "nombre": "Serie B (Italia 2da)"},
        {"div": "F1",  "filename": "F1.csv",  "nombre": "Ligue 1 (Francia)"},
        {"div": "F2",  "filename": "F2.csv",  "nombre": "Ligue 2 (Francia 2da)"},
        {"div": "P1",  "filename": "P1.csv",  "nombre": "Primeira Liga (Portugal)"},
        {"div": "T1",  "filename": "T1.csv",  "nombre": "Süper Lig (Turquía)"},
        {"div": "N1",  "filename": "N1.csv",  "nombre": "Eredivisie (Países Bajos)"},
        {"div": "B1",  "filename": "B1.csv",  "nombre": "Jupiler Pro League (Bélgica)"},
        {"div": "SC0", "filename": "SC0.csv", "nombre": "Premiership (Escocia)"},
        {"div": "G1",  "filename": "G1.csv",  "nombre": "Super League (Grecia)"}
    ]

    # 2. Ligas de América, África y otras del mundo (Formato archivo continuo /new/)
    world_leagues = [
        {"div": "ARG", "filename": "ARG.csv", "nombre": "Primera División (Argentina)"},
        {"div": "BRA", "filename": "BRA.csv", "nombre": "Brasileirão (Brasil)"},
        {"div": "MEX", "filename": "MEX.csv", "nombre": "Liga MX (México)"},
        {"div": "USA", "filename": "USA.csv", "nombre": "MLS (Estados Unidos)"},
        {"div": "AUT", "filename": "AUT.csv", "nombre": "Bundesliga (Austria)"},
        {"div": "MOR", "filename": "MOR.csv", "nombre": "Botola Pro (Marruecos)"}
    ]
    
    all_matches = []
    seen_matches = set()
    total_leagues_downloaded = 0
    
    print("=" * 70)
    print("🌍 ACTUALIZADOR MULTI-LIGA GLOBAL Y SELECCIONES (ROM SPORT)")
    print("   Fuentes: Football-Data.co.uk & International Results DB")
    print("=" * 70)
    
    # ── A. Procesar Ligas Europeas ───────────────────────────────────────────
    for league in european_leagues:
        div = league["div"]
        filename = league["filename"]
        nombre = league["nombre"]
        league_matches = 0
        
        for season in seasons:
            urls = [
                f"https://www.football-data.co.uk/mmz4281/{season}/{filename}",
                f"https://www.football-data.co.uk/mmz49a1/{season}/{filename}"
            ]
            
            csv_data = None
            for u in urls:
                try:
                    csv_data = download_csv(u, timeout=8)
                    break
                except Exception:
                    continue
                    
            if not csv_data:
                continue

            try:
                reader = csv.DictReader(csv_data.strip().splitlines())
                for row in reader:
                    home = row.get("HomeTeam") or row.get("Home")
                    away = row.get("AwayTeam") or row.get("Away")
                    fthg = row.get("FTHG") or row.get("HG")
                    ftag = row.get("FTAG") or row.get("AG")
                    
                    if not home or not away or fthg is None or ftag is None:
                        continue
                        
                    try:
                        home_goals = int(fthg)
                        away_goals = int(ftag)
                        res = row.get("FTR") or row.get("Res") or ("H" if home_goals > away_goals else "A" if away_goals > home_goals else "D")
                        
                        b365h = parse_odds(row, ("B365H", "AvgH", "PSH"))
                        b365d = parse_odds(row, ("B365D", "AvgD", "PSD"))
                        b365a = parse_odds(row, ("B365A", "AvgA", "PSA"))
                        if not (b365h and b365d and b365a):
                            b365h = b365d = b365a = None
                        
                        hc = int(row.get("HC", 5)) if row.get("HC") else 5
                        ac = int(row.get("AC", 4)) if row.get("AC") else 4
                        hy = int(row.get("HY", 2)) if row.get("HY") else 2
                        ay = int(row.get("AY", 2)) if row.get("AY") else 2
                        hr = int(row.get("HR", 0)) if row.get("HR") else 0
                        ar = int(row.get("AR", 0)) if row.get("AR") else 0
                        hs = int(row["HS"]) if row.get("HS") and str(row["HS"]).strip().isdigit() else None
                        aws = int(row["AS"]) if row.get("AS") and str(row["AS"]).strip().isdigit() else None
                        hst = int(row["HST"]) if row.get("HST") and str(row["HST"]).strip().isdigit() else None
                        ast = int(row["AST"]) if row.get("AST") and str(row["AST"]).strip().isdigit() else None
                        
                        parsed_date = parse_date(row["Date"])
                        date_iso = parsed_date.strftime("%Y-%m-%d")
                        home_clean = home.strip()
                        away_clean = away.strip()
                        match_key = (date_iso, home_clean, away_clean)
                        if match_key in seen_matches:
                            continue
                        seen_matches.add(match_key)
                        
                        all_matches.append({
                            "div": div,
                            "league_name": nombre,
                            "date": date_iso,
                            "home": home_clean,
                            "away": away_clean,
                            "home_goals": home_goals,
                            "away_goals": away_goals,
                            "result": res.strip(),
                            "b365_home": b365h,
                            "b365_draw": b365d,
                            "b365_away": b365a,
                            "home_corners": hc,
                            "away_corners": ac,
                            "home_yellows": hy,
                            "away_yellows": ay,
                            "home_reds": hr,
                            "away_reds": ar,
                            "home_shots": hs,
                            "away_shots": aws,
                            "home_shots_target": hst,
                            "away_shots_target": ast
                        })
                        league_matches += 1
                    except Exception:
                        continue
            except Exception:
                continue
                
        if league_matches > 0:
            print(f"  [OK] {nombre:32} | {league_matches:4d} partidos.")
            total_leagues_downloaded += 1

    # ── B. Procesar Ligas de América / Resto del Mundo ─────────────────────────
    cutoff_date = datetime.now() - timedelta(days=365 * 3) # Últimos 3 años
    
    for league in world_leagues:
        div = league["div"]
        filename = league["filename"]
        nombre = league["nombre"]
        url = f"https://www.football-data.co.uk/new/{filename}"
        league_matches = 0
        
        try:
            csv_data = download_csv(url, timeout=12)
            reader = csv.DictReader(csv_data.strip().splitlines())
            for row in reader:
                home = row.get("Home") or row.get("HomeTeam")
                away = row.get("Away") or row.get("AwayTeam")
                hg = row.get("HG") or row.get("FTHG")
                ag = row.get("AG") or row.get("FTAG")
                date_val = row.get("Date")
                
                if not home or not away or hg is None or ag is None or not date_val:
                    continue
                    
                try:
                    parsed_date = parse_date(date_val)
                    if parsed_date < cutoff_date:
                        continue
                        
                    home_goals = int(hg)
                    away_goals = int(ag)
                    res = row.get("Res") or row.get("FTR") or ("H" if home_goals > away_goals else "A" if away_goals > home_goals else "D")
                    
                    b365h = parse_odds(row, ("AvgCH", "PSCH", "MaxCH"))
                    b365d = parse_odds(row, ("AvgCD", "PSCD", "MaxCD"))
                    b365a = parse_odds(row, ("AvgCA", "PSCA", "MaxCA"))
                    if not (b365h and b365d and b365a):
                        b365h = b365d = b365a = None
                    
                    date_iso = parsed_date.strftime("%Y-%m-%d")
                    home_clean = home.strip()
                    away_clean = away.strip()
                    match_key = (date_iso, home_clean, away_clean)
                    if match_key in seen_matches:
                        continue
                    seen_matches.add(match_key)

                    all_matches.append({
                        "div": div,
                        "league_name": nombre,
                        "date": date_iso,
                        "home": home_clean,
                        "away": away_clean,
                        "home_goals": home_goals,
                        "away_goals": away_goals,
                        "result": res.strip(),
                        "b365_home": b365h,
                        "b365_draw": b365d,
                        "b365_away": b365a,
                        "home_corners": 5,
                        "away_corners": 4,
                        "home_yellows": 2,
                        "away_yellows": 2,
                        "home_reds": 0,
                        "away_reds": 0
                    })
                    league_matches += 1
                except Exception:
                    continue
                    
            if league_matches > 0:
                print(f"  [OK] {nombre:32} | {league_matches:4d} partidos.")
                total_leagues_downloaded += 1
        except Exception as e:
            print(f"  [!] No se pudo cargar {nombre}: {e}")

    # ── C. Procesar Selecciones Nacionales (UEFA Nations League, etc.) ─────────
    int_url = "https://raw.githubusercontent.com/martj42/international_results/master/results.csv"
    try:
        print("  -> Descargando torneos internacionales de selecciones...")
        int_csv = download_csv(int_url, timeout=15)
        int_reader = csv.DictReader(int_csv.strip().splitlines())
        
        target_tournaments = {
            "UEFA Nations League": "UEFA Nations League",
            "FIFA World Cup qualification": "Eliminatorias Mundial",
            "UEFA Euro qualification": "Clasificatorias Eurocopa",
            "CONCACAF Nations League": "CONCACAF Nations League",
            "Copa América": "Copa América"
        }
        
        int_cutoff = datetime.now() - timedelta(days=365 * 4) # Últimos 4 años
        int_counts = {t: 0 for t in target_tournaments}
        
        for row in int_reader:
            tourn = row.get("tournament")
            if tourn not in target_tournaments:
                continue
                
            date_str = row.get("date")
            if not date_str:
                continue
                
            try:
                dt = datetime.strptime(date_str, "%Y-%m-%d")
                if dt < int_cutoff:
                    continue
                    
                home = row.get("home_team")
                away = row.get("away_team")
                h_score = int(row.get("home_score", 0))
                a_score = int(row.get("away_score", 0))
                
                if not home or not away:
                    continue
                    
                res = "H" if h_score > a_score else "A" if a_score > h_score else "D"
                
                date_iso = dt.strftime("%Y-%m-%d")
                home_clean = home.strip()
                away_clean = away.strip()
                match_key = (date_iso, home_clean, away_clean)
                if match_key in seen_matches:
                    continue
                seen_matches.add(match_key)

                all_matches.append({
                    "div": "UNL" if "Nations League" in tourn else "INT",
                    "league_name": target_tournaments[tourn],
                    "date": date_iso,
                    "home": home_clean,
                    "away": away_clean,
                    "home_goals": h_score,
                    "away_goals": a_score,
                    "result": res,
                    "b365_home": None,
                    "b365_draw": None,
                    "b365_away": None,
                    "home_corners": 5,
                    "away_corners": 4,
                    "home_yellows": 2,
                    "away_yellows": 2,
                    "home_reds": 0,
                    "away_reds": 0
                })
                int_counts[tourn] += 1
            except Exception:
                continue
                
        for t, count in int_counts.items():
            if count > 0:
                print(f"  [OK] {target_tournaments[t]:32} | {count:4d} partidos.")
                total_leagues_downloaded += 1
                
    except Exception as e:
        print(f"  [!] No se pudieron cargar selecciones: {e}")

    # ── D. Calcular days_ago relativo a hoy (Decaimiento Dixon-Coles) ─────────
    today = datetime.now()
    for m in all_matches:
        match_date = datetime.strptime(m["date"], "%Y-%m-%d")
        days_ago = (today - match_date).days
        m["days_ago"] = float(max(0, days_ago))
        
    all_matches.sort(key=lambda x: x["date"])
    
    # ── E. Guardar archivo consolidado ─────────────────────────────────────────
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(all_matches, f, ensure_ascii=False, indent=2)
        
    print("=" * 70)
    print(f"🎉 BASE DE DATOS ACTUALIZADA CON ÉXITO:")
    print(f"   Competiciones totales activas: {total_leagues_downloaded}")
    print(f"   Partidos reales guardados: {len(all_matches)}")
    print(f"   Destino: {output_path}")
    print("=" * 70)

if __name__ == "__main__":
    main()
