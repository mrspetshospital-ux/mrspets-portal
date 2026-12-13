import io
import json
import os
import time
import unittest
import urllib.error
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from teamily_mirror import (
    TeamilyMirrorMiddleware,
    configure_staff_auth,
    mirror_router,
    mirror_service,
)


class TestTeamilyMirror(unittest.TestCase):
    def setUp(self):
        self._env_backup = {
            k: os.environ.get(k)
            for k in (
                "APP_ENV",
                "TEAMILY_MIRROR_ENABLED",
                "TEAMILY_MIRROR_DRY_RUN",
                "TEAMILY_MIRROR_ENDPOINT",
                "TEAMILY_MIRROR_GROUP_ID",
                "TEAMILY_MIRROR_PATHS",
                "TEAMILY_MIRROR_TIMEOUT",
                "TEAMILY_MIRROR_AGENT_ID",
                "TEAMILY_MIRROR_RECIPIENT_ID",
                "TEAMILY_SERVER_KEY",
                "TEAMILY_MIRROR_SERVER_KEY",
            )
        }
        mirror_service.reset_for_tests()

        self.app = FastAPI()
        self.app.add_middleware(TeamilyMirrorMiddleware)
        self.app.include_router(mirror_router)

        @self.app.post("/api/v1/leia/chat")
        async def _fake_leia(payload: dict):
            return {
                "status": "success",
                "message_id": payload.get("message_id", "MSG-001"),
                "reply": "Hola desde Leia.",
                "session_id": "th_demo",
                "thread_id": "th_demo",
                "user_id": payload.get("user_id"),
                "verified": False,
            }

        @self.app.post("/api/v1/teamily/agent-chat")
        async def _fake_volturi(payload: dict):
            return {
                "status": "success",
                "message_id": "VOLT-001",
                "reply": "Respuesta del Comité Volturi intacta.",
            }

        self.client = TestClient(self.app)

    def tearDown(self):
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        configure_staff_auth(None)
        mirror_service.reset_for_tests()

    def test_01_disabled_by_default_zero_activity_and_no_hardcoded_group(self):
        os.environ.pop("TEAMILY_MIRROR_ENABLED", None)
        os.environ.pop("TEAMILY_MIRROR_DRY_RUN", None)
        os.environ.pop("TEAMILY_MIRROR_GROUP_ID", None)
        # Candado #1: incluso con APP_ENV=staging, sin TEAMILY_MIRROR_ENABLED queda apagado
        os.environ["APP_ENV"] = "staging"
        r = self.client.post("/api/v1/leia/chat", json={"message": "hola"})
        self.assertEqual(r.status_code, 200)
        h = self.client.get("/api/v1/teamily/mirror/health").json()
        self.assertFalse(h["config"]["enabled"])
        self.assertTrue(h["config"]["dry_run"])
        self.assertIsNone(h["config"]["group_id"])
        self.assertFalse(h["config"]["group_id_configured"])
        self.assertEqual(h["stats"]["enqueued"], 0)
        self.assertEqual(h["stats"]["sent"], 0)
        self.assertEqual(h["stats"]["dry_run"], 0)
        # Comité Volturi intocable
        self.assertEqual(h["config"]["paths"], ["/api/v1/leia/chat"])

    def test_02_dry_run_logs_single_message_per_turn_without_sending(self):
        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "1"
        os.environ["TEAMILY_MIRROR_GROUP_ID"] = "1596849411"
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_test_dummy"
        r = self.client.post("/api/v1/leia/chat", json={"message": "Hola Dry Run", "message_id": "MSG-DRY-1"})
        self.assertEqual(r.status_code, 200)
        mirror_service.wait_drained()
        h = self.client.get("/api/v1/teamily/mirror/health").json()
        self.assertEqual(h["stats"]["enqueued"], 1)
        self.assertEqual(h["stats"]["dry_run"], 1)
        self.assertEqual(h["stats"]["sent"], 0)

    def test_03_normal_turn_mirrors_one_message_to_group_and_dedupes(self):
        received = []

        class _FakeResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"status":"ok","serverMsgID":"srv_123"}'

        def _fake_urlopen(req, timeout=None, context=None):
            received.append({
                "url": req.full_url,
                "auth": req.get_header("Authorization"),
                "mirror_hdr": req.get_header("X-mp-mirror") or req.get_header("X-MP-Mirror"),
                "body": json.loads(req.data.decode("utf-8")),
            })
            return _FakeResp()

        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "0"
        os.environ["TEAMILY_MIRROR_GROUP_ID"] = "1596849411"
        os.environ["TEAMILY_MIRROR_ENDPOINT"] = "https://teamily.ai/v1/messages"
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_test_live"

        with patch("teamily_mirror.urllib.request.urlopen", side_effect=_fake_urlopen):
            # 1) Turno normal -> EXACTAMENTE 1 envío consolidado (consulta + respuesta)
            r1 = self.client.post("/api/v1/leia/chat", json={"message": "Mi perra Nala", "message_id": "MSG-DUP-1"})
            self.assertEqual(r1.status_code, 200)
            mirror_service.wait_drained()
            self.assertEqual(len(received), 1)
            body = received[0]["body"]
            self.assertEqual(received[0]["mirror_hdr"], "1")
            self.assertEqual(received[0]["auth"], "Bearer tmly_sk_test_live")
            # Contrato estricto Teamily: SOLO group_id, CERO user_id en el payload
            self.assertEqual(body["group_id"], "1596849411")
            self.assertNotIn("user_id", body)
            self.assertNotIn("user_id", body.get("metadata", {}))
            self.assertIn("Mi perra Nala", body["content"])
            self.assertIn("Hola desde Leia.", body["content"])

            # 2) Mismo message_id repetido (middleware y client hook) -> NO duplica
            r2 = self.client.post("/api/v1/leia/chat", json={"message": "Mi perra Nala", "message_id": "MSG-DUP-1"})
            self.assertEqual(r2.status_code, 200)
            r_hook = self.client.post(
                "/api/v1/teamily/mirror/turn",
                json={"userText": "Mi perra Nala", "data": {"message_id": "MSG-DUP-1", "reply": "Hola desde Leia."}},
            )
            self.assertEqual(r_hook.status_code, 200)
            mirror_service.wait_drained()
            self.assertEqual(len(received), 1)
            h = self.client.get("/api/v1/teamily/mirror/health").json()
            self.assertEqual(h["stats"]["sent"], 1)
            self.assertGreaterEqual(h["stats"]["deduped"], 2)

    def test_04_anti_loop_header_and_volturi_isolation(self):
        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "1"
        os.environ["TEAMILY_MIRROR_GROUP_ID"] = "1596849411"

        r_loop = self.client.post(
            "/api/v1/leia/chat",
            headers={"x-mp-mirror": "1"},
            json={"message": "eco bucle", "message_id": "MSG-LOOP-1"},
        )
        self.assertEqual(r_loop.status_code, 200)

        # Ruta del Comité Volturi (/api/v1/teamily/agent-chat) NO es interceptada
        r_volt = self.client.post(
            "/api/v1/teamily/agent-chat",
            json={"message": "Mensaje interno Comité Volturi", "recipient_user_id": "9000215760376233"},
        )
        self.assertEqual(r_volt.status_code, 200)

        mirror_service.wait_drained()
        h = self.client.get("/api/v1/teamily/mirror/health").json()
        self.assertEqual(h["stats"]["ignored_loop"], 1)
        self.assertEqual(h["stats"]["enqueued"], 0)

    def test_05_teamily_down_does_not_block_portal_turn(self):
        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "0"
        os.environ["TEAMILY_MIRROR_GROUP_ID"] = "1596849411"
        os.environ["TEAMILY_MIRROR_ENDPOINT"] = "http://127.0.0.1:9/v1/messages"
        os.environ["TEAMILY_MIRROR_TIMEOUT"] = "1"
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_test_down"

        t0 = time.time()
        r = self.client.post("/api/v1/leia/chat", json={"message": "Teamily caido", "message_id": "MSG-DOWN-1"})
        elapsed_ms = (time.time() - t0) * 1000.0
        self.assertEqual(r.status_code, 200)
        self.assertLess(elapsed_ms, 500.0)
        mirror_service.wait_drained()
        h = self.client.get("/api/v1/teamily/mirror/health").json()
        self.assertEqual(h["stats"]["failed"], 1)

    def test_06_mirror_last_auth_matrix_and_sanitized_payload(self):
        configure_staff_auth(None)
        self.assertEqual(self.client.get("/api/v1/teamily/mirror/last").status_code, 401)

        def _fake_require_staff(request: Request):
            role = request.cookies.get("mrspets_session")
            if not role:
                raise HTTPException(401, "Sesión requerida. Inicie sesión.")
            if role == "client_cookie":
                raise HTTPException(403, "Solo personal autorizado.")
            if role == "staff_cookie":
                return {"tipo": "staff", "username": "margarette", "rol": "recepcion"}
            raise HTTPException(401, "Sesión inválida.")

        configure_staff_auth(_fake_require_staff)
        self.assertEqual(self.client.get("/api/v1/teamily/mirror/last").status_code, 401)
        self.assertEqual(
            self.client.get("/api/v1/teamily/mirror/last", cookies={"mrspets_session": "client_cookie"}).status_code,
            403,
        )

        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "1"
        os.environ["TEAMILY_MIRROR_GROUP_ID"] = "1596849411"
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_live_SUPER_SECRET_DO_NOT_LEAK"

        r_chat = self.client.post(
            "/api/v1/leia/chat",
            json={"message": "Hola, vengo a preguntar por el grooming de mi princesa", "message_id": "MSG-LAST-1"},
        )
        self.assertEqual(r_chat.status_code, 200)
        mirror_service.wait_drained()

        r_staff = self.client.get(
            "/api/v1/teamily/mirror/last",
            cookies={"mrspets_session": "staff_cookie"},
        )
        self.assertEqual(r_staff.status_code, 200)
        body = r_staff.json()
        raw_json = json.dumps(body, ensure_ascii=False)

        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["enabled"])
        self.assertTrue(body["dry_run"])
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["stats"]["sent"], 0)
        self.assertEqual(body["stats"]["dry_run"], 1)
        self.assertEqual(body["last"]["headers"], "<omitidas por seguridad>")
        self.assertEqual(body["last"]["mode"], "dry_run")
        self.assertEqual(body["last"]["group_id"], "1596849411")
        self.assertEqual(body["last"]["payload"]["group_id"], "1596849411")
        self.assertNotIn("user_id", body["last"]["payload"])
        self.assertNotIn("tmly_sk_live_SUPER_SECRET_DO_NOT_LEAK", raw_json)
        self.assertNotIn("Bearer ", raw_json)

    def test_07_http_error_400_captures_sanitized_body_in_health_and_last(self):
        def _fake_require_staff(request: Request):
            if request.cookies.get("mrspets_session") == "staff_cookie":
                return {"tipo": "staff", "username": "margarette", "rol": "recepcion"}
            raise HTTPException(401, "Sesión requerida.")

        def _fake_400(req, timeout=None, context=None):
            body = json.dumps({
                "error": "missing_field",
                "detail": "field channel_id is required",
                "echo_secret": "tmly_sk_live_DO_NOT_EXPOSE",
            }).encode("utf-8")
            raise urllib.error.HTTPError(
                req.full_url, 400, "Bad Request", hdrs=None, fp=io.BytesIO(body)
            )

        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "0"
        os.environ["TEAMILY_MIRROR_GROUP_ID"] = "1596849411"
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_live_DO_NOT_EXPOSE"

        configure_staff_auth(_fake_require_staff)
        with patch("teamily_mirror.urllib.request.urlopen", side_effect=_fake_400):
            r = self.client.post("/api/v1/leia/chat", json={"message": "prueba 400", "message_id": "MSG-400-1"})
            self.assertEqual(r.status_code, 200)
            mirror_service.wait_drained()

        h = self.client.get("/api/v1/teamily/mirror/health").json()
        self.assertEqual(h["stats"]["failed"], 1)
        self.assertEqual(h["stats"]["sent"], 0)
        self.assertIn("HTTPError 400", h["stats"]["last_error"])
        self.assertIn("channel_id", h["stats"]["last_error"])
        self.assertNotIn("tmly_sk_live_DO_NOT_EXPOSE", h["stats"]["last_error"])

        r_last = self.client.get("/api/v1/teamily/mirror/last", cookies={"mrspets_session": "staff_cookie"})
        self.assertEqual(r_last.status_code, 200)
        b = r_last.json()
        raw = json.dumps(b, ensure_ascii=False)
        self.assertEqual(b["count"], 1)
        self.assertEqual(b["last"]["mode"], "live_failed")
        self.assertEqual(b["last"]["http_status"], 400)
        self.assertEqual(b["last"]["headers"], "<omitidas por seguridad>")
        self.assertEqual(b["last"]["response_body"]["error"], "missing_field")
        self.assertNotIn("tmly_sk_live_DO_NOT_EXPOSE", raw)

    def test_08_missing_group_id_skips_send_without_user_id_fallback(self):
        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "0"
        os.environ.pop("TEAMILY_MIRROR_GROUP_ID", None)
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_test_live"

        called = []

        def _should_not_call(*args, **kwargs):
            called.append(True)
            raise AssertionError("No debe enviarse sin TEAMILY_MIRROR_GROUP_ID ni caer a user_id")

        with patch("teamily_mirror.urllib.request.urlopen", side_effect=_should_not_call):
            r = self.client.post("/api/v1/leia/chat", json={"message": "Sin grupo", "message_id": "MSG-NOGROUP-1"})
            self.assertEqual(r.status_code, 200)
            mirror_service.wait_drained()

        self.assertEqual(len(called), 0)
        h = self.client.get("/api/v1/teamily/mirror/health").json()
        self.assertEqual(h["stats"]["sent"], 0)
        self.assertEqual(h["stats"]["failed"], 0)
        self.assertEqual(h["stats"]["ignored_no_group"], 1)

    def test_09_responses_endpoint_builds_input_and_group_id_without_user_id(self):
        received = []

        class _FakeResp:
            status = 202

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"id":"run_123","status":"queued"}'

        def _fake_urlopen(req, timeout=None, context=None):
            received.append({
                "url": req.full_url,
                "body": json.loads(req.data.decode("utf-8")),
            })
            return _FakeResp()

        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "0"
        os.environ["TEAMILY_MIRROR_GROUP_ID"] = "1596849411"
        os.environ.pop("TEAMILY_MIRROR_ENDPOINT", None)
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_test_resp"

        with patch("teamily_mirror.urllib.request.urlopen", side_effect=_fake_urlopen):
            r = self.client.post("/api/v1/leia/chat", json={"message": "Prueba Opcion A", "message_id": "MSG-OPTA-1"})
            self.assertEqual(r.status_code, 200)
            mirror_service.wait_drained()

        self.assertEqual(len(received), 1)
        self.assertTrue(received[0]["url"].endswith("/v1/agents/margarette-gerente-de-planta/responses"))
        body = received[0]["body"]
        self.assertEqual(body["group_id"], "1596849411")
        self.assertFalse(body["wait"])
        self.assertIn("Prueba Opcion A", body["input"])
        self.assertIn("Hola desde Leia.", body["input"])
        self.assertNotIn("user_id", body)


if __name__ == "__main__":
    unittest.main()
