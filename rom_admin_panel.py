#!/usr/bin/env python3
"""
ROM SPORT — Panel de Control de Escritorio (Linux)
Monitorea en vivo los dispositivos conectados al servidor Render y permite
renombrar, bloquear/desbloquear o eliminar sesiones al instante.
"""

import json
import os
import threading
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
from tkinter import messagebox, simpledialog, ttk

DEFAULT_SERVER = "https://rom-ludopata.onrender.com"
CONFIG_PATH = os.path.expanduser("~/.rom_sport_admin.json")


class RomAdminApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("ROM SPORT · Control de Conectados y Bloqueos")
        self.root.geometry("920x560")
        self.root.minsize(760, 460)
        self.root.configure(bg="#0B0E14")

        self.server_url = tk.StringVar(value=DEFAULT_SERVER)
        self.admin_key = tk.StringVar(value="")
        self.remember_key = tk.BooleanVar(value=True)
        self.status_text = tk.StringVar(value="Ingresa tu ADMIN_KEY y pulsa Conectar.")
        self.kpi_slots = tk.StringVar(value="0 / 3")
        self.kpi_online = tk.StringVar(value="0")
        self.kpi_blocked = tk.StringVar(value="0")

        self.devices: list[dict] = []
        self._auto_job = None

        self._load_config()
        self._build_styles()
        self._build_ui()

        if self.admin_key.get().strip():
            self.refresh_devices()

    def _load_config(self) -> None:
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                if cfg.get("server_url"):
                    self.server_url.set(cfg["server_url"])
                if cfg.get("admin_key"):
                    self.admin_key.set(cfg["admin_key"])
            except Exception:
                pass

    def _save_config(self) -> None:
        if not self.remember_key.get():
            if os.path.exists(CONFIG_PATH):
                try:
                    os.unlink(CONFIG_PATH)
                except OSError:
                    pass
            return
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(
                    {"server_url": self.server_url.get().strip(), "admin_key": self.admin_key.get().strip()},
                    f,
                )
            os.chmod(CONFIG_PATH, 0o600)
        except Exception:
            pass

    def _build_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview", background="#11141C", foreground="#F1F5F9", fieldbackground="#11141C", rowheight=30, font=("Sans", 10))
        style.configure("Treeview.Heading", background="#1A1F2B", foreground="#94A3B8", font=("Sans", 9, "bold"))
        style.map("Treeview", background=[("selected", "#1E293B")], foreground=[("selected", "#10B981")])

    def _build_ui(self) -> None:
        bg = "#0B0E14"
        card = "#11141C"
        fg = "#F1F5F9"
        muted = "#94A3B8"

        # Top connection bar
        top = tk.Frame(self.root, bg=card, padx=14, pady=10, highlightthickness=1, highlightbackground="#1E2535")
        top.pack(fill="x", padx=14, pady=(14, 8))

        tk.Label(top, text="Servidor:", bg=card, fg=muted, font=("Sans", 9, "bold")).grid(row=0, column=0, sticky="w")
        tk.Entry(top, textvariable=self.server_url, bg="#1A1F2B", fg=fg, insertbackground=fg, relief="flat", width=34).grid(row=0, column=1, padx=(6, 14), ipady=4)

        tk.Label(top, text="ADMIN_KEY:", bg=card, fg=muted, font=("Sans", 9, "bold")).grid(row=0, column=2, sticky="w")
        tk.Entry(top, textvariable=self.admin_key, show="*", bg="#1A1F2B", fg=fg, insertbackground=fg, relief="flat", width=20).grid(row=0, column=3, padx=(6, 10), ipady=4)

        tk.Checkbutton(
            top, text="Recordar", variable=self.remember_key, bg=card, fg=muted, selectcolor="#1A1F2B", activebackground=card, activeforeground=fg
        ).grid(row=0, column=4, padx=(0, 10))

        tk.Button(
            top, text="Conectar / Actualizar", command=self.refresh_devices, bg="#10B981", fg="#041A10", relief="flat", font=("Sans", 9, "bold"), padx=12, pady=5, cursor="hand2"
        ).grid(row=0, column=5)

        # KPI strip
        kpis = tk.Frame(self.root, bg=bg)
        kpis.pack(fill="x", padx=14, pady=4)
        for idx, (label, var, color) in enumerate([
            ("REGISTRADOS", self.kpi_slots, "#F1F5F9"),
            ("EN LÍNEA AHORA", self.kpi_online, "#10B981"),
            ("BLOQUEADOS", self.kpi_blocked, "#EF4444"),
        ]):
            box = tk.Frame(kpis, bg=card, padx=14, pady=10, highlightthickness=1, highlightbackground="#1E2535")
            box.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 6, 0))
            kpis.columnconfigure(idx, weight=1)
            tk.Label(box, text=label, bg=card, fg=muted, font=("Sans", 8, "bold")).pack(anchor="w")
            tk.Label(box, textvariable=var, bg=card, fg=color, font=("Monospace", 16, "bold")).pack(anchor="w", pady=(2, 0))

        # Treeview table
        table_frame = tk.Frame(self.root, bg=card, highlightthickness=1, highlightbackground="#1E2535")
        table_frame.pack(fill="both", expand=True, padx=14, pady=8)

        cols = ("alias", "estado", "modelo", "ip", "ultimo", "id")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="browse")
        for col, title, w in [
            ("alias", "Usuario / Alias", 150),
            ("estado", "Estado", 130),
            ("modelo", "Dispositivo", 170),
            ("ip", "IP", 120),
            ("ultimo", "Último Acceso", 145),
            ("id", "ID Dispositivo", 150),
        ]:
            self.tree.heading(col, text=title)
            self.tree.column(col, width=w, anchor="w")

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        # Action bar
        actions = tk.Frame(self.root, bg=bg)
        actions.pack(fill="x", padx=14, pady=(2, 12))

        tk.Button(actions, text="⚡ Expulsar", command=self.kick_selected, bg="#38BDF8", fg="#041A24", relief="flat", font=("Sans", 9, "bold"), padx=12, pady=6, cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(actions, text="🚫 Bloquear / Desbloquear", command=self.toggle_block_selected, bg="#F59E0B", fg="#111", relief="flat", font=("Sans", 9, "bold"), padx=12, pady=6, cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(actions, text="✏️ Renombrar", command=self.rename_selected, bg="#1A1F2B", fg=fg, relief="flat", font=("Sans", 9, "bold"), padx=12, pady=6, cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(actions, text="🗑️ Eliminar", command=self.delete_selected, bg="#EF4444", fg="#FFF", relief="flat", font=("Sans", 9, "bold"), padx=12, pady=6, cursor="hand2").pack(side="left", padx=(0, 8))
        tk.Button(actions, text="🧹 Limpiar", command=self.cleanup_disconnected, bg="#1E293B", fg=muted, relief="flat", font=("Sans", 9, "bold"), padx=10, pady=6, cursor="hand2").pack(side="left")

        tk.Label(actions, textvariable=self.status_text, bg=bg, fg=muted, font=("Sans", 9)).pack(side="right")

    def _api_request(self, path: str, method: str = "GET", body: dict | None = None) -> dict:
        base = self.server_url.get().strip().rstrip("/")
        key = self.admin_key.get().strip()
        if not key:
            raise ValueError("Debes ingresar la clave ADMIN_KEY.")
        url = f"{base}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"X-Admin-Key": key, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def refresh_devices(self) -> None:
        if self._auto_job is not None:
            self.root.after_cancel(self._auto_job)
            self._auto_job = None

        self.status_text.set("Consultando servidor...")

        def worker():
            try:
                data = self._api_request("/api/admin/devices")
                self.root.after(0, lambda: self._on_devices_loaded(data))
            except urllib.error.HTTPError as e:
                msg = "Clave ADMIN_KEY incorrecta (401)." if e.code == 401 else f"Error HTTP {e.code}"
                self.root.after(0, lambda m=msg: self.status_text.set(m))
            except Exception as e:
                self.root.after(0, lambda err=str(e): self.status_text.set(f"Error: {err[:60]}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_devices_loaded(self, data: dict) -> None:
        self._save_config()
        self.devices = data.get("devices", [])
        max_dev = data.get("max_devices", 3)
        online_cnt = sum(1 for d in self.devices if d.get("online"))
        blocked_cnt = sum(1 for d in self.devices if d.get("blocked"))

        self.kpi_slots.set(f"{len(self.devices)} / {max_dev}")
        self.kpi_online.set(str(online_cnt))
        self.kpi_blocked.set(str(blocked_cnt))

        selected_id = self._get_selected_device_id()
        for row in self.tree.get_children():
            self.tree.delete(row)

        for d in self.devices:
            estado = "🔴 Bloqueado" if d.get("blocked") else ("🟢 En línea" if d.get("online") else "⚪ Desconectado")
            iid = d["device_id"]
            self.tree.insert("", "end", iid=iid, values=(
                d.get("alias") or "Sin nombre",
                estado,
                d.get("model") or "-",
                d.get("ip") or "-",
                d.get("last_seen_str") or "-",
                iid,
            ))
        if selected_id and self.tree.exists(selected_id):
            self.tree.selection_set(selected_id)

        self.status_text.set(f"Actualizado ({len(self.devices)} dispositivos)")
        self._auto_job = self.root.after(10000, self.refresh_devices)

    def _get_selected_device_id(self) -> str | None:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def kick_selected(self) -> None:
        dev_id = self._get_selected_device_id()
        if not dev_id:
            messagebox.showinfo("ROM SPORT", "Selecciona un dispositivo de la lista.")
            return
        enc_id = urllib.parse.quote(dev_id, safe="")

        def worker():
            try:
                self._api_request(f"/api/admin/devices/{enc_id}/kick", method="POST")
                self.root.after(0, self.refresh_devices)
            except Exception as e:
                self.root.after(0, lambda err=str(e): messagebox.showerror("Error", err))

        threading.Thread(target=worker, daemon=True).start()

    def cleanup_disconnected(self) -> None:
        def worker():
            try:
                self._api_request("/api/admin/devices/cleanup", method="POST")
                self.root.after(0, self.refresh_devices)
            except Exception as e:
                self.root.after(0, lambda err=str(e): messagebox.showerror("Error", err))

        threading.Thread(target=worker, daemon=True).start()

    def toggle_block_selected(self) -> None:
        dev_id = self._get_selected_device_id()
        if not dev_id:
            messagebox.showinfo("ROM SPORT", "Selecciona un dispositivo de la lista.")
            return
        dev = next((d for d in self.devices if d["device_id"] == dev_id), None)
        if not dev:
            return
        new_state = not bool(dev.get("blocked"))
        enc_id = urllib.parse.quote(dev_id, safe="")

        def worker():
            try:
                self._api_request(f"/api/admin/devices/{enc_id}/block", method="POST", body={"blocked": new_state})
                self.root.after(0, self.refresh_devices)
            except Exception as e:
                self.root.after(0, lambda err=str(e): messagebox.showerror("Error", err))

        threading.Thread(target=worker, daemon=True).start()

    def rename_selected(self) -> None:
        dev_id = self._get_selected_device_id()
        if not dev_id:
            messagebox.showinfo("ROM SPORT", "Selecciona un dispositivo de la lista.")
            return
        alias = simpledialog.askstring("Renombrar dispositivo", "Nuevo nombre (ej. Mi Teléfono, Amigo 1):", parent=self.root)
        if not alias or not alias.strip():
            return
        enc_id = urllib.parse.quote(dev_id, safe="")

        def worker():
            try:
                self._api_request(f"/api/admin/devices/{enc_id}/rename", method="POST", body={"alias": alias.strip()})
                self.root.after(0, self.refresh_devices)
            except Exception as e:
                self.root.after(0, lambda err=str(e): messagebox.showerror("Error", err))

        threading.Thread(target=worker, daemon=True).start()

    def delete_selected(self) -> None:
        dev_id = self._get_selected_device_id()
        if not dev_id:
            messagebox.showinfo("ROM SPORT", "Selecciona un dispositivo de la lista.")
            return
        if not messagebox.askyesno("Confirmar", "¿Eliminar este dispositivo del registro?"):
            return
        enc_id = urllib.parse.quote(dev_id, safe="")

        def worker():
            try:
                self._api_request(f"/api/admin/devices/{enc_id}", method="DELETE")
                self.root.after(0, self.refresh_devices)
            except Exception as e:
                self.root.after(0, lambda err=str(e): messagebox.showerror("Error", err))

        threading.Thread(target=worker, daemon=True).start()


if __name__ == "__main__":
    root = tk.Tk()
    app = RomAdminApp(root)
    root.mainloop()
