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

    def test_identity_hmac_id_token_lifecycle(self):
        import os
        import time
        from receptionBridge import assemble_avatar_prompt

        orig_key = os.environ.get("IDENTITY_SIGNING_KEY")
        test_key = "test_identity_signing_key_hmac_sha256_isolated_998877"
        try:
            # Sin IDENTITY_SIGNING_KEY -> fail-closed (no emite ni valida)
            os.environ.pop("IDENTITY_SIGNING_KEY", None)
            sess_sofia = {
                "subject_id": "341",
                "role": "tutor",
                "display_name": "Sofía Rodríguez",
                "pets": [{"nombre": "Luna"}]
            }
            self.assertIsNone(sessionSecurity.issue_identity_id_token(sess_sofia))

            # Con IDENTITY_SIGNING_KEY distinta de SECRET_KEY y TEAMILY_MARGARETTE_SERVER_KEY
            os.environ["IDENTITY_SIGNING_KEY"] = test_key
            now_ts = int(time.time())
            tok = sessionSecurity.issue_identity_id_token(sess_sofia, ttl_seconds=999, now_epoch=now_ts)
            self.assertIsNotNone(tok)
            self.assertEqual(tok.count("."), 1)

            # 1. Validación positiva (Sofía + Luna, TTL clamped <= 120s)
            ok, payload, reason = sessionSecurity.verify_identity_id_token(tok, now_epoch=now_ts + 10)
            self.assertTrue(ok)
            self.assertEqual(reason, "ok")
            self.assertEqual(payload["sub"], "341")
            self.assertEqual(payload["role"], "cliente")
            self.assertEqual(payload["display_name"], "Sofía Rodríguez")
            self.assertEqual(payload["pets"], ["Luna"])
            self.assertLessEqual(payload["exp"] - payload["iat"], 120)

            # 2. Negativo: firma alterada en un carácter -> anónimo
            p_b64, s_b64 = tok.split(".", 1)
            bad_char = "A" if s_b64[-1] != "A" else "B"
            tampered_tok = f"{p_b64}.{s_b64[:-1]}{bad_char}"
            ok_bad, pay_bad, r_bad = sessionSecurity.verify_identity_id_token(tampered_tok, now_epoch=now_ts + 10)
            self.assertFalse(ok_bad)
            self.assertIsNone(pay_bad)
            self.assertEqual(r_bad, "invalid_signature")

            # 3. Negativo: token vencido (> 120 s) -> anónimo
            ok_exp, pay_exp, r_exp = sessionSecurity.verify_identity_id_token(tok, now_epoch=now_ts + 125)
            self.assertFalse(ok_exp)
            self.assertIsNone(pay_exp)
            self.assertEqual(r_exp, "expired")

            # 4. Negativo: sin id_token -> anónimo
            ok_none, pay_none, r_none = sessionSecurity.verify_identity_id_token(None)
            self.assertFalse(ok_none)
            self.assertIsNone(pay_none)
            self.assertEqual(r_none, "missing")

            # 5. Cuerpo enviado a Margarette: solo id_token, sin nombre, cargo, mascota, URL ni clave
            body = assemble_avatar_prompt(
                role="tutor",
                subject_id="341",
                user_message="Buenos días",
                trusted_session=sess_sofia,
                id_token=tok
            )
            self.assertIn(f"id_token: {tok}", body)
            for forbidden in ["Sofía", "Luna", "<FICHA_STAFF>", "<FICHA_TUTOR>", "https://", test_key]:
                self.assertNotIn(forbidden, body)
        finally:
            if orig_key is not None:
                os.environ["IDENTITY_SIGNING_KEY"] = orig_key
            else:
                os.environ.pop("IDENTITY_SIGNING_KEY", None)

if __name__ == "__main__":
    unittest.main()
