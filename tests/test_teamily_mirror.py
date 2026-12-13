import os
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from teamily_mirror import TeamilyMirrorMiddleware, mirror_router, mirror_service


class _MockTeamilyHandler(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        self.received.append({
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "mirror_hdr": self.headers.get("X-MP-Mirror"),
            "body": json.loads(body) if body else {},
        })
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    def log_message(self, format, *args):
        pass


class TestTeamilyMirror(unittest.TestCase):
    def setUp(self):
        self._env_backup = {
            k: os.environ.get(k)
            for k in (
                "TEAMILY_MIRROR_ENABLED",
                "TEAMILY_MIRROR_DRY_RUN",
                "TEAMILY_MIRROR_ENDPOINT",
                "TEAMILY_MIRROR_PATHS",
                "TEAMILY_MIRROR_TIMEOUT",
                "TEAMILY_SERVER_KEY",
                "TEAMILY_MIRROR_SERVER_KEY",
            )
        }
        mirror_service.reset_for_tests()
        _MockTeamilyHandler.received = []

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
        mirror_service.reset_for_tests()

    def test_01_disabled_by_default_zero_activity(self):
        os.environ.pop("TEAMILY_MIRROR_ENABLED", None)
        r = self.client.post("/api/v1/leia/chat", json={"message": "hola"})
        self.assertEqual(r.status_code, 200)
        h = self.client.get("/api/v1/teamily/mirror/health").json()
        self.assertFalse(h["config"]["enabled"])
        self.assertTrue(h["config"]["dry_run"])
        self.assertEqual(h["stats"]["enqueued"], 0)
        self.assertEqual(h["stats"]["sent"], 0)
        self.assertEqual(h["stats"]["dry_run"], 0)
        # Por defecto NO observa /api/v1/teamily/agent-chat (Comité Volturi intocable)
        self.assertEqual(h["config"]["paths"], ["/api/v1/leia/chat"])

    def test_02_dry_run_logs_without_sending(self):
        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "1"
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_test_dummy"
        r = self.client.post("/api/v1/leia/chat", json={"message": "Hola Dry Run", "message_id": "MSG-DRY-1"})
        self.assertEqual(r.status_code, 200)
        mirror_service.wait_drained()
        h = self.client.get("/api/v1/teamily/mirror/health").json()
        self.assertEqual(h["stats"]["enqueued"], 2)
        self.assertEqual(h["stats"]["dry_run"], 2)
        self.assertEqual(h["stats"]["sent"], 0)

    def test_03_normal_turn_mirrors_two_messages_and_dedupes(self):
        from unittest.mock import patch

        received = []

        class _FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self):
                return b'{"status":"ok"}'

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
        os.environ["TEAMILY_MIRROR_ENDPOINT"] = "https://teamily.ai/v1/messages"
        os.environ["TEAMILY_SERVER_KEY"] = "tmly_sk_test_live"

        with patch("teamily_mirror.urllib.request.urlopen", side_effect=_fake_urlopen):
            # 1) Turno normal -> 2 envíos (user + assistant)
            r1 = self.client.post("/api/v1/leia/chat", json={"message": "Mi perra Nala", "message_id": "MSG-DUP-1"})
            self.assertEqual(r1.status_code, 200)
            mirror_service.wait_drained()
            self.assertEqual(len(received), 2)
            roles = [m["body"]["metadata"]["mirror_role"] for m in received]
            self.assertEqual(roles, ["user", "assistant"])
            self.assertEqual(received[0]["mirror_hdr"], "1")
            self.assertEqual(received[0]["body"]["recipient_user_id"], "9000408632300095")
            self.assertEqual(received[0]["auth"], "Bearer tmly_sk_test_live")

            # 2) Mismo message_id repetido (middleware y client hook) -> NO duplica
            r2 = self.client.post("/api/v1/leia/chat", json={"message": "Mi perra Nala", "message_id": "MSG-DUP-1"})
            self.assertEqual(r2.status_code, 200)
            r_hook = self.client.post(
                "/api/v1/teamily/mirror/turn",
                json={"userText": "Mi perra Nala", "data": {"message_id": "MSG-DUP-1", "reply": "Hola desde Leia."}},
            )
            self.assertEqual(r_hook.status_code, 200)
            mirror_service.wait_drained()
            self.assertEqual(len(received), 2)
            h = self.client.get("/api/v1/teamily/mirror/health").json()
            self.assertEqual(h["stats"]["sent"], 2)
            self.assertGreaterEqual(h["stats"]["deduped"], 4)

    def test_04_anti_loop_header_and_volturi_isolation(self):
        os.environ["TEAMILY_MIRROR_ENABLED"] = "1"
        os.environ["TEAMILY_MIRROR_DRY_RUN"] = "1"

        # x-mp-mirror: 1 debe ignorarse
        r_loop = self.client.post(
            "/api/v1/leia/chat",
            headers={"x-mp-mirror": "1"},
            json={"message": "eco bucle", "message_id": "MSG-LOOP-1"},
        )
        self.assertEqual(r_loop.status_code, 200)

        # Ruta del Comité Volturi (/api/v1/teamily/agent-chat) NO es interceptada por defecto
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
        self.assertEqual(h["stats"]["failed"], 2)


if __name__ == "__main__":
    unittest.main()
