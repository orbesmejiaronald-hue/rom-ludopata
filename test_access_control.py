"""Pruebas del control de acceso de máximo 3 dispositivos, bloqueos y heartbeat."""
import os
import tempfile
import unittest

os.environ["DEVICE_AUTH_ENABLED"] = "true"
os.environ["DEVICE_AUTH_LOCAL"] = "true"
os.environ["ADMIN_KEY"] = "test-admin-secret"
_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["ACCESS_DB_PATH"] = _tmp_db.name

import app as rom_app
from access_control import DeviceAccessManager


class AccessControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rom_app._access_mgr = DeviceAccessManager(db_path=_tmp_db.name, max_devices=3)
        cls.client = rom_app.app.test_client()

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(_tmp_db.name)
        except OSError:
            pass

    def test_01_health_always_open(self):
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)

    def test_02_three_devices_limit_and_fourth_blocked(self):
        for i in range(1, 4):
            res = self.client.get("/", headers={"X-Device-Id": f"dev-{i}", "X-Device-Model": f"Phone {i}"})
            self.assertEqual(res.status_code, 200, f"Device {i} should be allowed")

        res4 = self.client.get("/", headers={"X-Device-Id": "dev-4", "X-Device-Model": "Phone 4"})
        self.assertEqual(res4.status_code, 403)

        fresh_client = rom_app.app.test_client()
        res_no_id = fresh_client.get("/api/evaluation")
        self.assertEqual(res_no_id.status_code, 403)

    def test_03_admin_list_block_rename_and_delete(self):
        res_unauth = self.client.get("/api/admin/devices")
        self.assertEqual(res_unauth.status_code, 401)

        headers = {"X-Admin-Key": "test-admin-secret"}
        res_list = self.client.get("/api/admin/devices", headers=headers)
        self.assertEqual(res_list.status_code, 200)
        data = res_list.get_json()
        self.assertEqual(len(data["devices"]), 3)
        self.assertTrue(all(d["online"] for d in data["devices"]))

        # Bloquear dev-2
        res_blk = self.client.post("/api/admin/devices/dev-2/block", json={"blocked": True}, headers=headers)
        self.assertEqual(res_blk.status_code, 200)
        self.assertEqual(self.client.get("/", headers={"X-Device-Id": "dev-2"}).status_code, 403)

        # Desbloquear dev-2
        self.client.post("/api/admin/devices/dev-2/block", json={"blocked": False}, headers=headers)
        self.assertEqual(self.client.get("/", headers={"X-Device-Id": "dev-2"}).status_code, 200)

        # Expulsar dev-1: el siguiente heartbeat devuelve 403 kicked y luego puede volver a conectar
        res_kick = self.client.post("/api/admin/devices/dev-1/kick", headers=headers)
        self.assertEqual(res_kick.status_code, 200)
        res_hb = self.client.get("/api/heartbeat", headers={"X-Device-Id": "dev-1"})
        self.assertEqual(res_hb.status_code, 403)
        self.assertEqual(res_hb.get_json()["status"], "kicked")
        self.assertEqual(self.client.get("/", headers={"X-Device-Id": "dev-1"}).status_code, 200)

        # Eliminar dev-3 libera cupo para dev-4
        self.client.delete("/api/admin/devices/dev-3", headers=headers)
        self.assertEqual(self.client.get("/", headers={"X-Device-Id": "dev-4"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
