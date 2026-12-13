#!/usr/bin/env python3
"""
teamily_mirror.py — Espejo unidireccional y asíncrono de turnos del portal (Leia)
hacia la casilla de Margarette en Teamily (Comité Volturi, recipient 9000408632300095).

Garantías de aislamiento y seguridad:
  1. NO modifica la configuración ni las rutas del Comité Volturi (/api/v1/teamily/agent-chat,
     /api/v1/teamily/orchestrate, /api/v1/war-room/*). Por defecto observa ÚNICAMENTE /api/v1/leia/chat.
  2. Se despliega APAGADO por defecto (TEAMILY_MIRROR_ENABLED=false) y en modo simulación
     (TEAMILY_MIRROR_DRY_RUN=true).
  3. Middleware ASGI puro: nunca modifica el status, cabeceras ni cuerpo de la respuesta del portal,
     ni bloquea el turno del usuario (envío en worker daemon en segundo plano).
  4. Anti-bucle estricto (x-mp-mirror: 1) y deduplicación por (message_id, role) con TTL.
  5. Ningún secreto en el código: lee la clave desde el entorno en cada envío.
"""

import copy
import json
import logging
import os
import queue
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request

log = logging.getLogger("mrspets.teamily_mirror")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on", "si")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        val = int(str(os.environ.get(name, default)).strip())
        return max(minimum, val)
    except Exception:
        return default


def _env_float(name: str, default: float, minimum: float = 0.5) -> float:
    try:
        val = float(str(os.environ.get(name, default)).strip())
        return max(minimum, val)
    except Exception:
        return default


def get_mirror_config() -> Dict[str, Any]:
    """Lee configuración viva desde variables de entorno (sin almacenar ni exponer secretos)."""
    raw_paths = os.environ.get("TEAMILY_MIRROR_PATHS", "/api/v1/leia/chat").strip()
    paths = [p.strip().rstrip("/") for p in raw_paths.split(",") if p.strip()]
    if not paths:
        paths = ["/api/v1/leia/chat"]

    key_val, key_source = _resolve_server_key()
    group_id = (os.environ.get("TEAMILY_MIRROR_GROUP_ID") or "").strip()
    return {
        "enabled": _env_bool("TEAMILY_MIRROR_ENABLED", False),
        "dry_run": _env_bool("TEAMILY_MIRROR_DRY_RUN", True),
        "endpoint": os.environ.get(
            "TEAMILY_MIRROR_ENDPOINT",
            "https://teamily.ai/v1/agents/margarette-gerente-de-planta/responses",
        ).strip(),
        "group_id": group_id or None,
        "group_id_configured": bool(group_id),
        "recipient_id": os.environ.get("TEAMILY_MIRROR_RECIPIENT_ID", "9000408632300095").strip(),
        "agent_id": os.environ.get("TEAMILY_MIRROR_AGENT_ID", "da16ab39-324f-426f-a603-0c1e66a214c1").strip(),
        "board_id": os.environ.get("TEAMILY_MIRROR_BOARD_ID", "5803df5a-7127-4d28-b97c-5c840d47cdc7").strip(),
        "agent_slug": os.environ.get("TEAMILY_MIRROR_AGENT_SLUG", "margarette").strip(),
        "timeout": _env_float("TEAMILY_MIRROR_TIMEOUT", 12.0, minimum=0.5),
        "queue_max": _env_int("TEAMILY_MIRROR_QUEUE_MAX", 500, minimum=10),
        "dedupe_ttl": _env_int("TEAMILY_MIRROR_DEDUPE_TTL", 900, minimum=5),
        "paths": paths,
        "server_key_configured": bool(key_val),
        "server_key_source": key_source,
    }


def _resolve_server_key() -> Tuple[str, Optional[str]]:
    """
    Resuelve la clave de servidor desde el entorno sin tocar ni alterar el Comité Volturi.
    Prioridad: TEAMILY_MIRROR_SERVER_KEY -> TEAMILY_SERVER_KEY -> TEAMILY_MARGARETTE_SERVER_KEY.
    """
    for env_name in ("TEAMILY_MIRROR_SERVER_KEY", "TEAMILY_SERVER_KEY", "TEAMILY_MARGARETTE_SERVER_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val, env_name
    return "", None


_SECRET_PATTERNS = (
    re.compile(r"tmly_sk_[A-Za-z0-9_\-\.]+", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9_\-\.=]+", re.IGNORECASE),
)


def _sanitize_value(obj: Any) -> Any:
    """Elimina cualquier patrón de secreto o token antes de exponer payloads de diagnóstico."""
    if isinstance(obj, str):
        out = obj
        for pat in _SECRET_PATTERNS:
            out = pat.sub("<redacted>", out)
        return out
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(s in kl for s in ("authorization", "secret", "password", "token", "api_key", "server_key")):
                cleaned[k] = "<omitido por seguridad>"
            else:
                cleaned[k] = _sanitize_value(v)
        return cleaned
    if isinstance(obj, list):
        return [_sanitize_value(x) for x in obj]
    return copy.deepcopy(obj)


class TeamilyMirrorService:
    """Cola acotada + deduplicación TTL + worker daemon único para espejar turnos sin bloquear."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._dedupe: Dict[str, float] = {}
        self._last_records: Deque[Dict[str, Any]] = deque(maxlen=10)
        self._queue: queue.Queue = queue.Queue(maxsize=_env_int("TEAMILY_MIRROR_QUEUE_MAX", 500, minimum=10))
        self._stats: Dict[str, Any] = {
            "enqueued": 0,
            "sent": 0,
            "dry_run": 0,
            "deduped": 0,
            "dropped": 0,
            "failed": 0,
            "ignored_loop": 0,
            "ignored_no_key": 0,
            "ignored_no_group": 0,
            "last_error": None,
            "last_sent_at": None,
            "last_dry_run_at": None,
        }
        self._worker: Optional[threading.Thread] = None
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._worker_loop,
                    name="teamily-mirror-worker",
                    daemon=True,
                )
                self._worker.start()

    def reset_for_tests(self) -> None:
        """Limpia cola, caché de dedupe y contadores (solo para pruebas unitarias)."""
        with self._lock:
            self._dedupe.clear()
            self._last_records.clear()
            for k in (
                "enqueued",
                "sent",
                "dry_run",
                "deduped",
                "dropped",
                "failed",
                "ignored_loop",
                "ignored_no_key",
                "ignored_no_group",
            ):
                self._stats[k] = 0
            self._stats["last_error"] = None
            self._stats["last_sent_at"] = None
            self._stats["last_dry_run_at"] = None
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                break

    def _is_duplicate(self, message_id: str, role: str, ttl: int) -> bool:
        now = time.time()
        key = f"{message_id}::{role}"
        with self._lock:
            # Limpieza perezosa de entradas expiradas
            if len(self._dedupe) > 2000:
                expired = [k for k, ts in self._dedupe.items() if now - ts > ttl]
                for k in expired:
                    self._dedupe.pop(k, None)
            prev = self._dedupe.get(key)
            if prev is not None and (now - prev) < ttl:
                self._stats["deduped"] += 1
                return True
            self._dedupe[key] = now
            return False

    def record_loop_ignored(self) -> None:
        with self._lock:
            self._stats["ignored_loop"] += 1

    def enqueue_turn(
        self,
        *,
        message_id: str,
        user_text: str,
        assistant_text: str,
        session_id: str = "",
        thread_id: str = "",
        user_id: Optional[str] = None,
        display_name: Optional[str] = None,
        verified: bool = False,
        source: str = "middleware",
    ) -> Dict[str, Any]:
        cfg = get_mirror_config()
        if not cfg["enabled"]:
            return {"accepted": False, "reason": "disabled"}

        self._ensure_worker()
        msg_id = str(message_id or "").strip() or f"MIR-{uuid.uuid4().hex[:12]}"
        ttl = cfg["dedupe_ttl"]
        ts_iso = datetime.now(timezone.utc).isoformat()

        u_txt = str(user_text or "").strip()
        a_txt = str(assistant_text or "").strip()
        if not u_txt and not a_txt:
            return {"accepted": False, "queued": 0, "message_id": msg_id}

        # Un turno del avatar produce EXACTAMENTE UN mensaje consolidado (no dos envíos).
        if self._is_duplicate(msg_id, "turn", ttl):
            return {"accepted": False, "queued": 0, "message_id": msg_id, "reason": "duplicate"}

        item = {
            "message_id": msg_id,
            "role": "turn",
            "user_text": u_txt,
            "assistant_text": a_txt,
            "session_id": str(session_id or ""),
            "thread_id": str(thread_id or ""),
            "user_id": user_id,
            "display_name": display_name,
            "verified": bool(verified),
            "source": source,
            "timestamp": ts_iso,
        }
        try:
            self._queue.put_nowait(item)
            with self._lock:
                self._stats["enqueued"] += 1
            return {"accepted": True, "queued": 1, "message_id": msg_id}
        except queue.Full:
            with self._lock:
                self._stats["dropped"] += 1
            log.warning("[teamily_mirror] Cola llena (%s); turno descartado (%s)", self._queue.maxsize, msg_id)
            return {"accepted": False, "queued": 0, "message_id": msg_id, "reason": "queue_full"}

    def _build_request(self, item: Dict[str, Any], cfg: Dict[str, Any]) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
        """
        Punto único del contrato HTTP hacia Teamily POST /v1/messages.
        - Respeta estrictamente "Name exactly one of user_id or group_id":
          envía SOLO group_id (leído de TEAMILY_MIRROR_GROUP_ID), sin user_id vacío ni null.
        - Consolida consulta + respuesta de Leia en UN SOLO mensaje por turno.
        """
        actor = item.get("display_name") or item.get("user_id") or "Visitante anónimo"
        header_line = f"[ESPEJO PORTAL · {actor} · hilo:{item.get('thread_id') or '-'}]"
        parts = [header_line]
        if item.get("user_text"):
            parts.append(f"👤 Consulta: {item['user_text']}")
        if item.get("assistant_text"):
            parts.append(f"🐾 Leia (Portal): {item['assistant_text']}")
        formatted_text = "\n\n".join(parts)

        endpoint_clean = str(cfg["endpoint"] or "").strip()
        if endpoint_clean.rstrip("/").endswith("/responses"):
            payload: Dict[str, Any] = {
                "input": f"[REGISTRO ESPEJO DEL PORTAL — NO RESPONDER AL CLIENTE, SOLO DEJAR CONSTANCIA EN GRUPO]\n{formatted_text}",
                "group_id": str(cfg["group_id"]),
                "wait": False,
            }
        else:
            payload = {
                "group_id": str(cfg["group_id"]),
                "content": formatted_text,
                "text": formatted_text,
                "message": formatted_text,
                "metadata": {
                    "source": "mrspets_portal_mirror",
                    "origin": item.get("source", "middleware"),
                    "agent_id": cfg["agent_id"],
                    "recipient_user_id": cfg["recipient_id"],
                    "mirror_role": item["role"],
                    "message_id": item["message_id"],
                    "session_id": item.get("session_id"),
                    "thread_id": item.get("thread_id"),
                    "portal_user_id": item.get("user_id"),
                    "verified": item.get("verified", False),
                    "timestamp": item.get("timestamp"),
                },
            }
        key_val, _ = _resolve_server_key()
        headers = {
            "Authorization": f"Bearer {key_val}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "X-MP-Mirror": "1",
        }
        return cfg["endpoint"], headers, payload

    def _record_sanitized_entry(
        self,
        *,
        mode: str,
        endpoint: str,
        item: Dict[str, Any],
        payload: Dict[str, Any],
        http_status: Optional[int] = None,
        response_body: Optional[Any] = None,
    ) -> None:
        ts_now = datetime.now(timezone.utc).isoformat()
        sanitized_payload = _sanitize_value(payload)
        meta = sanitized_payload.get("metadata") if isinstance(sanitized_payload.get("metadata"), dict) else {}
        cfg_now = get_mirror_config()
        entry: Dict[str, Any] = {
            "mode": mode,
            "recorded_at": ts_now,
            "endpoint": endpoint,
            "headers": "<omitidas por seguridad>",
            "group_id": sanitized_payload.get("group_id"),
            "agent_id": meta.get("agent_id") or cfg_now.get("agent_id"),
            "recipient_user_id": meta.get("recipient_user_id") or cfg_now.get("recipient_id"),
            "message_id": item.get("message_id"),
            "role": item.get("role"),
            "payload": sanitized_payload,
        }
        if http_status is not None:
            entry["http_status"] = int(http_status)
        if response_body is not None:
            entry["response_body"] = _sanitize_value(response_body)
        with self._lock:
            self._last_records.append(entry)

    @staticmethod
    def _parse_body_snippet(raw_bytes: bytes, limit: int = 800) -> Any:
        txt = (raw_bytes or b"").decode("utf-8", errors="replace").strip()
        if not txt:
            return ""
        if len(txt) > limit:
            txt = txt[:limit] + "...[truncado]"
        try:
            return _sanitize_value(json.loads(txt))
        except Exception:
            return _sanitize_value(txt)

    def _send(self, item: Dict[str, Any]) -> None:
        cfg = get_mirror_config()
        if not cfg["enabled"]:
            return

        # Requisito estricto: sin TEAMILY_MIRROR_GROUP_ID configurada se omite el envío (sin fallback a user_id).
        if not cfg.get("group_id"):
            with self._lock:
                self._stats["ignored_no_group"] += 1
                self._stats["last_error"] = "Sin TEAMILY_MIRROR_GROUP_ID configurada (envío omitido; sin fallback a user_id)"
            log.warning("[teamily_mirror] Envío omitido (%s): TEAMILY_MIRROR_GROUP_ID ausente o vacía.", item.get("message_id"))
            return

        url, headers, payload = self._build_request(item, cfg)

        if cfg["dry_run"]:
            log.info("[teamily_mirror][DRY_RUN] endpoint=%s payload=%s", url, json.dumps(payload, ensure_ascii=False))
            self._record_sanitized_entry(mode="dry_run", endpoint=url, item=item, payload=payload)
            with self._lock:
                self._stats["dry_run"] += 1
                self._stats["last_dry_run_at"] = datetime.now(timezone.utc).isoformat()
            return

        key_val, _ = _resolve_server_key()
        if not key_val:
            with self._lock:
                self._stats["ignored_no_key"] += 1
                self._stats["last_error"] = "Sin TEAMILY_SERVER_KEY configurada"
            log.warning("[teamily_mirror] Envío omitido: sin TEAMILY_SERVER_KEY en entorno.")
            return

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        ctx = ssl.create_default_context()
        try:
            with urllib.request.urlopen(req, timeout=cfg["timeout"], context=ctx) as resp:
                resp_raw = resp.read()
                resp_code = getattr(resp, "status", 200)
                resp_parsed = self._parse_body_snippet(resp_raw)
                self._record_sanitized_entry(
                    mode="live",
                    endpoint=url,
                    item=item,
                    payload=payload,
                    http_status=resp_code,
                    response_body=resp_parsed,
                )
                with self._lock:
                    self._stats["sent"] += 1
                    self._stats["last_sent_at"] = datetime.now(timezone.utc).isoformat()
        except urllib.error.HTTPError as he:
            err_body_raw = b""
            try:
                err_body_raw = he.read() or b""
            except Exception:
                pass
            err_parsed = self._parse_body_snippet(err_body_raw)
            err_preview = json.dumps(err_parsed, ensure_ascii=False) if isinstance(err_parsed, (dict, list)) else str(err_parsed)
            err_str = f"HTTPError {he.code}: {err_preview[:400]}" if err_preview else f"HTTPError: {str(he)[:200]}"
            self._record_sanitized_entry(
                mode="live_failed",
                endpoint=url,
                item=item,
                payload=payload,
                http_status=he.code,
                response_body=err_parsed,
            )
            with self._lock:
                self._stats["failed"] += 1
                self._stats["last_error"] = err_str
            log.warning("[teamily_mirror] Fallo HTTP enviando turno %s/%s: %s", item.get("message_id"), item.get("role"), err_str)
        except Exception as e:
            err_str = _sanitize_value(f"{type(e).__name__}: {str(e)[:200]}")
            self._record_sanitized_entry(
                mode="live_failed",
                endpoint=url,
                item=item,
                payload=payload,
                response_body=err_str,
            )
            with self._lock:
                self._stats["failed"] += 1
                self._stats["last_error"] = err_str
            log.warning("[teamily_mirror] Fallo enviando turno %s/%s: %s", item.get("message_id"), item.get("role"), err_str)

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                self._send(item)
            except Exception as e:
                log.warning("[teamily_mirror] Error inesperado en worker: %s", e)
            finally:
                self._queue.task_done()

    def wait_drained(self, timeout: float = 3.0) -> None:
        """Espera a que la cola se vacíe (útil en tests locales)."""
        deadline = time.time() + timeout
        while self._queue.unfinished_tasks > 0 and time.time() < deadline:
            time.sleep(0.02)

    def health(self) -> Dict[str, Any]:
        cfg = get_mirror_config()
        with self._lock:
            stats_copy = dict(self._stats)
        return {
            "status": "ok",
            "config": cfg,
            "queue_size": self._queue.qsize(),
            "worker_alive": bool(self._worker and self._worker.is_alive()),
            "stats": stats_copy,
        }

    def get_last_payload(self) -> Dict[str, Any]:
        """Devuelve el último payload sanitizado (sin cabeceras ni secretos) y el historial reciente."""
        cfg = get_mirror_config()
        with self._lock:
            records = copy.deepcopy(list(self._last_records))
            stats_copy = dict(self._stats)
        return {
            "status": "ok",
            "enabled": cfg["enabled"],
            "dry_run": cfg["dry_run"],
            "count": len(records),
            "last": records[-1] if records else None,
            "recent": records,
            "stats": {
                "enqueued": stats_copy["enqueued"],
                "dry_run": stats_copy["dry_run"],
                "sent": stats_copy["sent"],
                "failed": stats_copy["failed"],
                "last_dry_run_at": stats_copy["last_dry_run_at"],
                "last_sent_at": stats_copy["last_sent_at"],
            },
        }


mirror_service = TeamilyMirrorService()


class TeamilyMirrorMiddleware:
    """
    Middleware ASGI puro:
    - Cuando TEAMILY_MIRROR_ENABLED=false: pass-through instantáneo (0 overhead).
    - Solo observa POST sobre las rutas configuradas en TEAMILY_MIRROR_PATHS (por defecto /api/v1/leia/chat).
    - Nunca toca /api/v1/teamily/agent-chat ni ninguna ruta del Comité Volturi salvo que se añada explícitamente.
    - Nunca modifica el status, cabeceras ni cuerpo de la respuesta del portal.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return

        cfg = get_mirror_config()
        if not cfg["enabled"]:
            await self.app(scope, receive, send)
            return

        req_path = str(scope.get("path") or "").rstrip("/")
        if req_path not in cfg["paths"]:
            await self.app(scope, receive, send)
            return

        # Anti-bucle: ignorar peticiones marcadas con x-mp-mirror: 1
        for k_b, v_b in (scope.get("headers") or []):
            if k_b.lower() == b"x-mp-mirror" and v_b.strip() in (b"1", b"true", b"yes"):
                mirror_service.record_loop_ignored()
                await self.app(scope, receive, send)
                return

        # Leer cuerpo de entrada y reenviarlo intacto a la app
        req_chunks: List[bytes] = []
        more = True
        while more:
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body") or b""
                if chunk:
                    req_chunks.append(chunk)
                more = bool(message.get("more_body", False))
            else:
                more = False
        raw_req_body = b"".join(req_chunks)
        body_sent = False

        async def replay_receive():
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": raw_req_body, "more_body": False}
            return {"type": "http.disconnect"}

        resp_status = 0
        resp_chunks: List[bytes] = []

        async def observe_send(message):
            nonlocal resp_status
            mtype = message.get("type")
            if mtype == "http.response.start":
                resp_status = int(message.get("status", 0))
            elif mtype == "http.response.body":
                chunk = message.get("body") or b""
                if chunk:
                    resp_chunks.append(chunk)
                if not message.get("more_body", False) and resp_status == 200:
                    try:
                        self._schedule_mirror(raw_req_body, b"".join(resp_chunks))
                    except Exception as e:
                        log.debug("[teamily_mirror] Error inspeccionando turno: %s", e)
            await send(message)

        await self.app(scope, replay_receive, observe_send)

    @staticmethod
    def _schedule_mirror(raw_req: bytes, raw_resp: bytes) -> None:
        req_json: Dict[str, Any] = {}
        resp_json: Dict[str, Any] = {}
        try:
            if raw_req:
                parsed = json.loads(raw_req.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    req_json = parsed
        except Exception:
            pass
        try:
            if raw_resp:
                parsed = json.loads(raw_resp.decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    resp_json = parsed
        except Exception:
            return

        if resp_json.get("status") != "success":
            return

        user_text = str(
            req_json.get("message")
            or req_json.get("input")
            or req_json.get("prompt")
            or req_json.get("mensaje")
            or ""
        ).strip()
        assistant_text = str(
            resp_json.get("reply")
            or resp_json.get("response_text")
            or resp_json.get("respuesta")
            or ""
        ).strip()
        if not user_text and not assistant_text:
            return

        msg_id = str(
            resp_json.get("message_id")
            or resp_json.get("correlation_id")
            or req_json.get("message_id")
            or f"MIR-{uuid.uuid4().hex[:12]}"
        ).strip()

        mirror_service.enqueue_turn(
            message_id=msg_id,
            user_text=user_text,
            assistant_text=assistant_text,
            session_id=str(resp_json.get("session_id") or req_json.get("sessionId") or ""),
            thread_id=str(resp_json.get("thread_id") or ""),
            user_id=resp_json.get("user_id"),
            display_name=resp_json.get("display_name"),
            verified=bool(resp_json.get("verified")),
            source="middleware",
        )


mirror_router = APIRouter(tags=["teamily-mirror"])

_staff_auth_fn: Optional[Callable[[Request], Any]] = None


def configure_staff_auth(fn: Optional[Callable[[Request], Any]]) -> None:
    """Inyecta el validador de sesión de staff del portal (fail-closed si no se configura)."""
    global _staff_auth_fn
    _staff_auth_fn = fn


def _require_mirror_staff(request: Request):
    if _staff_auth_fn is None:
        raise HTTPException(status_code=401, detail="Sesión requerida. Inicie sesión.")
    return _staff_auth_fn(request)


@mirror_router.get("/api/v1/teamily/mirror/health")
def teamily_mirror_health():
    """Diagnóstico en caliente del espejo (sin exponer secretos ni contenido de conversaciones)."""
    return mirror_service.health()


@mirror_router.get("/api/v1/teamily/mirror/last")
def teamily_mirror_last(request: Request, _staff=Depends(_require_mirror_staff)):
    """
    Devuelve el último payload sanitizado registrado por el espejo (solo personal de staff autenticado).
    - Sin cookie válida -> 401
    - Sesión de cliente (no staff) -> 403
    - Sesión de staff válida -> 200 con headers: "<omitidas por seguridad>" y cero secretos.
    """
    return mirror_service.get_last_payload()


@mirror_router.post("/api/v1/teamily/mirror/turn")
async def teamily_mirror_client_hook(request: Request):
    """
    Endpoint opcional para refuerzo de cliente (teamlyMirrorHook.js).
    Deduplica por (message_id, role) contra el middleware y respeta x-mp-mirror: 1 y TEAMILY_MIRROR_ENABLED.
    """
    if str(request.headers.get("x-mp-mirror") or "").strip().lower() in ("1", "true", "yes"):
        mirror_service.record_loop_ignored()
        return {"status": "ignored", "reason": "loop_header"}

    cfg = get_mirror_config()
    if not cfg["enabled"]:
        return {"status": "disabled", "accepted": False}

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    data = body.get("data") if isinstance(body.get("data"), dict) else body
    user_text = str(body.get("userText") or body.get("user_text") or "").strip()
    assistant_text = str(
        data.get("reply") or data.get("response_text") or body.get("assistant_text") or ""
    ).strip()
    msg_id = str(
        data.get("message_id")
        or data.get("correlation_id")
        or body.get("message_id")
        or f"MIR-{uuid.uuid4().hex[:12]}"
    ).strip()

    res = mirror_service.enqueue_turn(
        message_id=msg_id,
        user_text=user_text,
        assistant_text=assistant_text,
        session_id=str(data.get("session_id") or body.get("sessionId") or ""),
        thread_id=str(data.get("thread_id") or ""),
        user_id=data.get("user_id"),
        display_name=data.get("display_name"),
        verified=bool(data.get("verified")),
        source="client_hook",
    )
    return {"status": "success", **res}
