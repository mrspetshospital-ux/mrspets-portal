#!/usr/bin/env python3
"""
Pruebas de la Bitácora Auditada de Turnos del Avatar (Bloque D de la Lista de Verificación)
Verifica que cada turno del avatar quede registrado con correlation_id, timestamps,
latencia, endpoints y estados, sin exposición de secretos.
"""

import os
import sys
import unittest
from starlette.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from server import app
import sessionSecurity

class TestAvatarTurnAudit(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        sessionSecurity.init_security_schema()

    def test_record_turn_lifecycle_and_bitacora(self):
        corr_id = "MSP-TEST-CORR-12345"
        session_id = "sess_test_turn_audit"
        sender = "Tester"
        user_input = "Prueba de ciclo de vida de turno"
        endpoint = "https://teamily.ai/v1/agents/margarette-gerente-de-planta/responses"

        # 1. Pre-call
        ok_pre = sessionSecurity.record_turn_pre_call(
            correlation_id=corr_id,
            session_id=session_id,
            sender=sender,
            user_input=user_input,
            endpoint_engine=endpoint
        )
        self.assertTrue(ok_pre)

        # 2. Check intermediate status in bitacora
        bitacora = sessionSecurity.get_audit_bitacora(limit=10)
        found = [r for r in bitacora if r["correlation_id"] == corr_id]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["delivery_status"], "en_curso")
        self.assertEqual(found[0]["user_input"], user_input)
        self.assertIn("T", found[0]["timestamp_utc"])
        self.assertIn("T", found[0]["expires_at"])

        # 3. Post-call
        ok_post = sessionSecurity.record_turn_post_call(
            correlation_id=corr_id,
            agent_reply="Respuesta de prueba del agente",
            delivery_status="completado",
            error_code=None,
            latency_ms=123.45
        )
        self.assertTrue(ok_post)

        # 4. Check updated status in bitacora
        bitacora_after = sessionSecurity.get_audit_bitacora(limit=10)
        found_after = [r for r in bitacora_after if r["correlation_id"] == corr_id][0]
        self.assertEqual(found_after["delivery_status"], "completado")
        self.assertEqual(found_after["agent_reply"], "Respuesta de prueba del agente")
        self.assertAlmostEqual(found_after["latency_ms"], 123.45, places=2)

    def test_api_bitacora_endpoint_and_security(self):
        # A3: Sin credenciales debe devolver 401
        resp_unauth = self.client.get("/api/v1/avatar/bitacora?limit=5")
        self.assertEqual(resp_unauth.status_code, 401)

        # Con JWT de staff emitido por el servidor debe devolver 200
        staff_jwt = sessionSecurity.create_avatar_jwt(subject_id="staff_harryt", role="staff_admin")
        resp = self.client.get(
            "/api/v1/avatar/bitacora?limit=5",
            headers={"Authorization": f"Bearer {staff_jwt}"}
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data.get("status"), "success")
        self.assertIn("bitacora", data)
        self.assertIsInstance(data["bitacora"], list)

        # Verificar que ningún item contiene tokens o credenciales
        raw_text = resp.text
        self.assertNotIn("tmly_sk_", raw_text)
        self.assertNotIn("authorization", raw_text.lower())
        self.assertNotIn("bearer", raw_text.lower())

    def test_verify_turn_zero_trust_lifecycle(self):
        import hashlib
        # A1: Token inexistente devuelve 404 con JSON propio {"verified": false}
        r_inv = self.client.get("/api/v1/avatar/verify-turn/prueba-invalida")
        self.assertEqual(r_inv.status_code, 404)
        self.assertEqual(r_inv.json().get("verified"), False)

        # B1: Emisión de 192 bits (48 chars hex) con issued_at
        sess = {"subject_id": "16", "role": "tutor", "display_name": "Sofía Rodríguez", "pets": [{"nombre": "Luna"}]}
        msg = "la rosa es blanca"
        tp = sessionSecurity.issue_turn_proof(sess, msg, ttl_seconds=60)
        self.assertIsNotNone(tp)
        self.assertEqual(len(tp["turn_proof_id"]), 48)
        self.assertEqual(tp["bits"], 192)
        self.assertEqual(tp["msg_sha256"], hashlib.sha256(msg.encode("utf-8")).hexdigest())

        # Cláusula 6.1 (Corrección 1): rechazar ?message= en URL query string (fuga en logs)
        r_qs = self.client.get(f"/api/v1/avatar/verify-turn/{tp['turn_proof_id']}?message=la+rosa+es+blanca")
        self.assertEqual(r_qs.status_code, 400)
        self.assertEqual(r_qs.json().get("reason"), "message_must_be_in_post_body")

        # B4: Token válido pero otro mensaje en POST body -> 403 verified: false
        r_mismatch = self.client.post(
            "/api/v1/avatar/verify-turn",
            json={"turn_proof_id": tp["turn_proof_id"], "message": "otro mensaje"}
        )
        self.assertEqual(r_mismatch.status_code, 403)
        self.assertEqual(r_mismatch.json().get("verified"), False)

        # B2: Primer consumo vía POST JSON con mensaje exacto -> 200 verified: true
        r_ok = self.client.post(
            "/api/v1/avatar/verify-turn",
            json={"turn_proof_id": tp["turn_proof_id"], "message": msg}
        )
        self.assertEqual(r_ok.status_code, 200)
        body_ok = r_ok.json()
        self.assertTrue(body_ok.get("verified"))
        self.assertEqual(body_ok.get("display_name"), "Sofía Rodríguez")
        self.assertEqual(body_ok.get("msg_sha256"), tp["msg_sha256"])

        # B2: Segundo consumo del mismo token vía POST -> 404 verified: false
        r_reuse = self.client.post(
            "/api/v1/avatar/verify-turn",
            json={"turn_proof_id": tp["turn_proof_id"], "message": msg}
        )
        self.assertEqual(r_reuse.status_code, 404)
        self.assertEqual(r_reuse.json().get("verified"), False)

        # B3: Caducidad (TTL vencido) -> 404 verified: false
        tp_exp = sessionSecurity.issue_turn_proof(sess, msg, ttl_seconds=-1)
        r_exp = self.client.get(f"/api/v1/avatar/verify-turn/{tp_exp['turn_proof_id']}")
        self.assertEqual(r_exp.status_code, 404)
        self.assertEqual(r_exp.json().get("verified"), False)

if __name__ == "__main__":
    unittest.main()
