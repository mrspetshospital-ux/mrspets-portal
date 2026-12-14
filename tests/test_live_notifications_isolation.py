import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import server  # noqa: E402
import sessionSecurity  # noqa: E402


class TestLiveNotificationsRoleIsolation(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(server.app)
        server._LIVE_RESERVATIONS_EVENTS.clear()
        self.created_tutor_ids = []

        self.sofia_id = db.execute(
            """INSERT INTO tutores (nombre, telefono, telefono_norm, sector, activo)
               VALUES (%s, %s, %s, %s, TRUE) RETURNING id""",
            ("Sofía QA Notif", "+58 414-9988111", "584149988111", "El Milagro"),
            returning=True,
        )
        self.created_tutor_ids.append(self.sofia_id)

        self.carlos_id = db.execute(
            """INSERT INTO tutores (nombre, telefono, telefono_norm, sector, activo)
               VALUES (%s, %s, %s, %s, TRUE) RETURNING id""",
            ("Carlos QA Notif", "+58 412-5559999", "584125559999", "Bella Vista"),
            returning=True,
        )
        self.created_tutor_ids.append(self.carlos_id)

        self.staff_jwt = sessionSecurity.create_avatar_jwt(subject_id="staff_dalybell", role="staff_admin")
        self.sofia_jwt = sessionSecurity.create_avatar_jwt(subject_id=str(self.sofia_id), role="tutor")
        self.carlos_jwt = sessionSecurity.create_avatar_jwt(subject_id=str(self.carlos_id), role="tutor")

        # También probar cookie real de sesión de cliente (create_session -> mp_session)
        self.sofia_session = sessionSecurity.create_session(
            subject_id=str(self.sofia_id),
            role="client",
            auth_level="client_verified",
            ip="127.0.0.1",
        )
        self.sofia_cookie = (
            self.sofia_session.get("raw_token")
            or self.sofia_session.get("token")
            if isinstance(self.sofia_session, dict)
            else None
        )

    def tearDown(self):
        server._LIVE_RESERVATIONS_EVENTS.clear()
        for tid in self.created_tutor_ids:
            try:
                db.execute("DELETE FROM tutores WHERE id=%s", (tid,))
            except Exception:
                pass

    def test_01_whatsapp_dispatch_does_not_queue_duplicate_ui_event(self):
        # 1. WhatsApp dispatch with notify_ui=False / channel='whatsapp' must NOT queue in UI list
        r1 = self.client.post(
            "/api/v1/notificaciones/reservacion",
            json={
                "type": "RESERVATION_APPROVED",
                "channel": "whatsapp",
                "notify_ui": False,
                "payload": {
                    "codigo": "PEND-RES-1215-777",
                    "tutor": "Sofía QA Notif",
                    "pet": "Luna",
                    "phone": "+58 414-9988111",
                },
            },
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(len(server._LIVE_RESERVATIONS_EVENTS), 0)

        # 2. Two UI broadcasts for the same codigo within 15s deduplicate to 1 event
        r2 = self.client.post(
            "/api/v1/notificaciones/reservacion",
            json={
                "id": "EVT-UI-1",
                "type": "RESERVATION_APPROVED",
                "payload": {
                    "id": "PEND-RES-1215-777",
                    "codigo": "PEND-RES-1215-777",
                    "tutor_id": self.sofia_id,
                    "tutor": "Sofía QA Notif",
                    "pet": "Luna",
                    "phone": "+58 414-9988111",
                },
            },
        )
        r3 = self.client.post(
            "/api/v1/notificaciones/reservacion",
            json={
                "id": "EVT-UI-2",
                "type": "RESERVATION_APPROVED",
                "payload": {
                    "id": "PEND-RES-1215-777",
                    "codigo": "PEND-RES-1215-777",
                    "tutor": "Sofía QA Notif",
                    "pet": "Luna",
                },
            },
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(len(server._LIVE_RESERVATIONS_EVENTS), 1)

    def test_02_recent_notifications_scoped_by_role_and_client(self):
        # Emit RESERVATION_CREATED (staff-only) and RESERVATION_APPROVED (Sofia)
        server._push_live_reservation_event(
            "RESERVATION_CREATED",
            {"codigo": "PEND-RES-1215-888", "tutor": "Sofía QA Notif", "pet": "Luna"},
        )
        server._push_live_reservation_event(
            "RESERVATION_APPROVED",
            {
                "id": "PEND-RES-1215-888",
                "codigo": "PEND-RES-1215-888",
                "tutor_id": self.sofia_id,
                "tutor": "Sofía QA Notif",
                "pet": "Luna",
                "phone": "+58 414-9988111",
            },
        )

        # Anónimo: 0 eventos (cero fuga de PII)
        r_anon = self.client.get("/api/v1/notificaciones/recientes?since=0")
        self.assertEqual(r_anon.status_code, 200)
        d_anon = r_anon.json()
        self.assertEqual(d_anon.get("caller_role"), "anonymous")
        self.assertEqual(len(d_anon.get("events") or []), 0)

        # Sofía (cliente dueño, vía Bearer JWT): recibe SOLO RESERVATION_APPROVED (con _server_scoped=True)
        r_sofia = self.client.get(
            "/api/v1/notificaciones/recientes?since=0",
            headers={"Authorization": f"Bearer {self.sofia_jwt}"},
        )
        self.assertEqual(r_sofia.status_code, 200)
        d_sofia = r_sofia.json()
        self.assertEqual(d_sofia.get("caller_role"), "client")
        evs_sofia = d_sofia.get("events") or []
        self.assertEqual(len(evs_sofia), 1)
        self.assertEqual(evs_sofia[0]["type"], "RESERVATION_APPROVED")
        self.assertTrue(evs_sofia[0].get("_server_scoped"))

        # Sofía (cliente dueño, vía cookie real mp_session del navegador): igual recibe su confirmación
        if self.sofia_cookie:
            c_sofia = TestClient(server.app)
            c_sofia.cookies.set("mp_session", self.sofia_cookie)
            r_sofia_ck = c_sofia.get("/api/v1/notificaciones/recientes?since=0")
            self.assertEqual(r_sofia_ck.status_code, 200)
            d_sofia_ck = r_sofia_ck.json()
            self.assertEqual(d_sofia_ck.get("caller_role"), "client")
            self.assertEqual(len(d_sofia_ck.get("events") or []), 1)
            self.assertEqual(d_sofia_ck["events"][0]["type"], "RESERVATION_APPROVED")

        # Carlos (otro cliente): 0 eventos (aislamiento estricto)
        r_carlos = self.client.get(
            "/api/v1/notificaciones/recientes?since=0",
            headers={"Authorization": f"Bearer {self.carlos_jwt}"},
        )
        self.assertEqual(r_carlos.status_code, 200)
        d_carlos = r_carlos.json()
        self.assertEqual(d_carlos.get("caller_role"), "client")
        self.assertEqual(len(d_carlos.get("events") or []), 0)

        # Dalybell (staff): recibe ambos eventos (sin duplicados)
        r_staff = self.client.get(
            "/api/v1/notificaciones/recientes?since=0",
            headers={"Authorization": f"Bearer {self.staff_jwt}"},
        )
        self.assertEqual(r_staff.status_code, 200)
        d_staff = r_staff.json()
        self.assertEqual(d_staff.get("caller_role"), "staff")
        self.assertEqual(len(d_staff.get("events") or []), 2)

    def test_03_voice_stt_endpoint_accepts_base64_and_rejects_empty(self):
        import base64
        from unittest.mock import patch

        # Audio vacío/muy corto -> 400
        r_empty = self.client.post("/api/v1/voice/stt", json={"audio_base64": "", "mime_type": "audio/webm"})
        self.assertEqual(r_empty.status_code, 400)

        # Audio válido en base64 (simula MediaRecorder iOS audio/mp4) -> 200 con texto transcrito
        fake_audio = base64.b64encode(b"0" * 1024).decode("ascii")
        with patch.object(
            server,
            "_transcribe_audio_bytes_sync",
            return_value={"ok": True, "text": "Hola quiero reservar baño para Luna", "provider": "elevenlabs_scribe"},
        ) as mock_stt:
            r_ok = self.client.post(
                "/api/v1/voice/stt",
                json={"audio_base64": fake_audio, "mime_type": "audio/mp4"},
            )
            self.assertEqual(r_ok.status_code, 200)
            body = r_ok.json()
            self.assertEqual(body.get("status"), "ok")
            self.assertEqual(body.get("text"), "Hola quiero reservar baño para Luna")
            self.assertEqual(body.get("provider"), "elevenlabs_scribe")
            mock_stt.assert_called_once()

    def test_04_client_calendar_events_returns_confirmed_and_excludes_audit_and_others(self):
        # Crear mascota + 1 cita confirmada + 1 cita AUDIT-* para Sofía, y 1 cita para Carlos
        sofia_pet_id = db.execute(
            "INSERT INTO mascotas (codigo, tutor_id, nombre, especie, activo) VALUES (%s, %s, %s, %s, TRUE) RETURNING id",
            ("PET-QA-SOF", self.sofia_id, "LunaNotif", "Perro"),
            returning=True,
        )
        carlos_pet_id = db.execute(
            "INSERT INTO mascotas (codigo, tutor_id, nombre, especie, activo) VALUES (%s, %s, %s, %s, TRUE) RETURNING id",
            ("PET-QA-CAR", self.carlos_id, "FifiNotif", "Perro"),
            returning=True,
        )
        c1 = db.execute(
            """INSERT INTO citas (codigo, mascota_id, area, fecha_hora, duracion_min, estado, notas, activo)
               VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE) RETURNING id""",
            ("PEND-RES-1215-901", sofia_pet_id, "grooming", "2026-12-15 15:00:00-04:00", 60, "confirmada", "Baño Estándar Premium"),
            returning=True,
        )
        c2 = db.execute(
            """INSERT INTO citas (codigo, mascota_id, area, fecha_hora, duracion_min, estado, notas, activo)
               VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE) RETURNING id""",
            ("AUDIT-QA-902", sofia_pet_id, "grooming", "2026-12-16 10:00:00-04:00", 60, "pendiente", "Auditoría QA"),
            returning=True,
        )
        c3 = db.execute(
            """INSERT INTO citas (codigo, mascota_id, area, fecha_hora, duracion_min, estado, notas, activo)
               VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE) RETURNING id""",
            ("PEND-RES-1215-903", carlos_pet_id, "grooming", "2026-12-15 16:00:00-04:00", 60, "confirmada", "Baño Carlos"),
            returning=True,
        )
        try:
            r_sof = self.client.get(
                "/api/v1/calendario/eventos",
                headers={"Authorization": f"Bearer {self.sofia_jwt}"},
            )
            self.assertEqual(r_sof.status_code, 200)
            d_sof = r_sof.json()
            self.assertEqual(d_sof.get("caller_role"), "client")
            codes = [str(x.get("codigo") or "") for x in (d_sof.get("citas") or [])]
            self.assertIn("PEND-RES-1215-901", codes)
            self.assertNotIn("AUDIT-QA-902", codes)
            self.assertNotIn("PEND-RES-1215-903", codes)
        finally:
            for cid in (c1, c2, c3):
                try:
                    db.execute("DELETE FROM citas WHERE id=%s", (cid,))
                except Exception:
                    pass
            for pid in (sofia_pet_id, carlos_pet_id):
                try:
                    db.execute("DELETE FROM mascotas WHERE id=%s", (pid,))
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
