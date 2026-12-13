"""
Control de acceso por dispositivo para ROM SPORT (máximo N dispositivos, bloqueo y estado en vivo).
Usa SQLite local (o PostgreSQL si DATABASE_URL está configurada y psycopg está disponible)
y soporta semilla inicial por variable de entorno ALLOWED_DEVICES.
"""

import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone

MAX_DEVICES = int(os.environ.get("MAX_DEVICES", "3"))
ONLINE_WINDOW_SEC = 90
DB_PATH = os.environ.get("ACCESS_DB_PATH", "device_access.db")

_LOCK = threading.Lock()


def _utc_now() -> int:
    return int(time.time())


def _fmt_iso(ts: int | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


class DeviceAccessManager:
    def __init__(self, db_path: str = DB_PATH, max_devices: int = MAX_DEVICES):
        self.db_path = db_path
        self.max_devices = max(1, int(max_devices))
        self._init_db()
        self._seed_from_env()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with _LOCK, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    alias TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    ip TEXT NOT NULL DEFAULT '',
                    blocked INTEGER NOT NULL DEFAULT 0,
                    kicked INTEGER NOT NULL DEFAULT 0,
                    first_seen INTEGER NOT NULL,
                    last_seen INTEGER NOT NULL
                )
                """
            )
            try:
                conn.execute("ALTER TABLE devices ADD COLUMN kicked INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError:
                pass
            conn.commit()

    def _seed_from_env(self) -> None:
        """Permite pre-autorizar IDs desde ALLOWED_DEVICES (csv o JSON) ante reinicios de Render."""
        raw = os.environ.get("ALLOWED_DEVICES", "").strip()
        if not raw:
            return
        ids = []
        if raw.startswith("["):
            try:
                ids = [str(x).strip() for x in json.loads(raw) if str(x).strip()]
            except Exception:
                ids = []
        else:
            ids = [x.strip() for x in raw.split(",") if x.strip()]
        now = _utc_now()
        with _LOCK, self._connect() as conn:
            for dev_id in ids[: self.max_devices]:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO devices (device_id, alias, model, ip, blocked, first_seen, last_seen)
                    VALUES (?, ?, ?, ?, 0, ?, ?)
                    """,
                    (dev_id, "Pre-autorizado", "Env", "", now, 0),
                )
            conn.commit()

    def authorize_or_register(
        self, device_id: str, model: str = "", ip: str = "", enforce_cap: bool = True
    ) -> tuple[bool, str, dict | None]:
        """
        Verifica si device_id tiene acceso.
        - Si existe y blocked=1 -> deniega SIEMPRE.
        - Si existe y blocked=0 -> actualiza last_seen/ip/model y permite.
        - Si no existe y enforce_cap=True y count >= max_devices -> deniega.
        - Si no existe y hay cupo (o enforce_cap=False) -> registra y permite.
        """
        dev_id = (device_id or "").strip()[:128]
        if not dev_id:
            return False, "Dispositivo no identificado. Abre la app desde el APK oficial de ROM SPORT.", None

        now = _utc_now()
        clean_model = (model or "").strip()[:80]
        clean_ip = (ip or "").strip()[:64]

        with _LOCK, self._connect() as conn:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (dev_id,)).fetchone()
            if row is not None:
                if row["blocked"]:
                    return False, "Tu acceso ha sido bloqueado por el administrador.", dict(row)
                if row["kicked"]:
                    conn.execute("UPDATE devices SET kicked = 0 WHERE device_id = ?", (dev_id,))
                    conn.commit()
                    return False, "Has sido expulsado de la sesión por el administrador.", dict(row)
                conn.execute(
                    """
                    UPDATE devices
                    SET last_seen = ?,
                        ip = CASE WHEN ? != '' THEN ? ELSE ip END,
                        model = CASE WHEN ? != '' THEN ? ELSE model END
                    WHERE device_id = ?
                    """,
                    (now, clean_ip, clean_ip, clean_model, clean_model, dev_id),
                )
                conn.commit()
                updated = conn.execute("SELECT * FROM devices WHERE device_id = ?", (dev_id,)).fetchone()
                return True, "OK", dict(updated)

            count = conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
            if enforce_cap and count >= self.max_devices:
                return (
                    False,
                    f"Límite alcanzado: solo se permiten {self.max_devices} dispositivos autorizados en ROM SPORT.",
                    None,
                )

            alias = f"Usuario {count + 1}"
            conn.execute(
                """
                INSERT INTO devices (device_id, alias, model, ip, blocked, first_seen, last_seen)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (dev_id, alias, clean_model, clean_ip, now, now),
            )
            conn.commit()
            created = conn.execute("SELECT * FROM devices WHERE device_id = ?", (dev_id,)).fetchone()
            return True, "OK", dict(created)

    def find_web_device(self, ip: str, model: str) -> str | None:
        """Reutiliza el ID de navegador existente para la misma IP y modelo evitando duplicados."""
        clean_ip = (ip or "").strip()[:64]
        clean_model = (model or "").strip()[:80]
        if not clean_ip:
            return None
        with _LOCK, self._connect() as conn:
            row = conn.execute(
                """
                SELECT device_id FROM devices
                WHERE device_id LIKE 'web-%' AND ip = ? AND model = ?
                ORDER BY last_seen DESC LIMIT 1
                """,
                (clean_ip, clean_model),
            ).fetchone()
            return row["device_id"] if row else None

    def touch(self, device_id: str, ip: str = "") -> tuple[bool, str]:
        dev_id = (device_id or "").strip()[:128]
        if not dev_id:
            return False, "missing"
        now = _utc_now()
        with _LOCK, self._connect() as conn:
            row = conn.execute("SELECT blocked, kicked FROM devices WHERE device_id = ?", (dev_id,)).fetchone()
            if row is None:
                return False, "missing"
            if row["blocked"]:
                return False, "blocked"
            if row["kicked"]:
                conn.execute("UPDATE devices SET kicked = 0, last_seen = 0 WHERE device_id = ?", (dev_id,))
                conn.commit()
                return False, "kicked"
            conn.execute(
                "UPDATE devices SET last_seen = ?, ip = CASE WHEN ? != '' THEN ? ELSE ip END WHERE device_id = ?",
                (now, ip, ip, dev_id),
            )
            conn.commit()
            return True, "ok"

    def kick_device(self, device_id: str) -> bool:
        with _LOCK, self._connect() as conn:
            cur = conn.execute(
                "UPDATE devices SET kicked = 1, last_seen = 0 WHERE device_id = ?",
                (device_id,),
            )
            conn.commit()
            return cur.rowcount > 0

    def cleanup_disconnected(self) -> int:
        now = _utc_now()
        cutoff = now - ONLINE_WINDOW_SEC
        with _LOCK, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM devices WHERE blocked = 0 AND last_seen < ?",
                (cutoff,),
            )
            conn.commit()
            return cur.rowcount

    def list_devices(self) -> list[dict]:
        now = _utc_now()
        with _LOCK, self._connect() as conn:
            rows = conn.execute("SELECT * FROM devices ORDER BY first_seen ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            last_seen = int(d.get("last_seen") or 0)
            is_online = bool(not d["blocked"] and last_seen > 0 and (now - last_seen) <= ONLINE_WINDOW_SEC)
            d["online"] = is_online
            d["seconds_ago"] = (now - last_seen) if last_seen > 0 else None
            d["first_seen_str"] = _fmt_iso(d.get("first_seen"))
            d["last_seen_str"] = _fmt_iso(last_seen)
            out.append(d)
        return out

    def set_blocked(self, device_id: str, blocked: bool) -> bool:
        with _LOCK, self._connect() as conn:
            cur = conn.execute(
                "UPDATE devices SET blocked = ? WHERE device_id = ?",
                (1 if blocked else 0, device_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def rename_device(self, device_id: str, alias: str) -> bool:
        clean = (alias or "").strip()[:40]
        if not clean:
            return False
        with _LOCK, self._connect() as conn:
            cur = conn.execute("UPDATE devices SET alias = ? WHERE device_id = ?", (clean, device_id))
            conn.commit()
            return cur.rowcount > 0

    def delete_device(self, device_id: str) -> bool:
        with _LOCK, self._connect() as conn:
            cur = conn.execute("DELETE FROM devices WHERE device_id = ?", (device_id,))
            conn.commit()
            return cur.rowcount > 0
