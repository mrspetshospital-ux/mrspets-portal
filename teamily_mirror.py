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

_TERMINAL_RUN_STATUSES = frozenset({
    "completed",
    "succeeded",
    "done",
    "failed",
    "error",
    "cancelled",
    "canceled",
})

_NON_TERMINAL_RUN_STATUSES = frozenset({
    "",
    "running",
    "queued",
    "pending",
    "in_progress",
    "started",
    "processing",
})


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


def _extract_run_id(data: Any) -> Optional[str]:
    if not isinstance(data, dict):
        return None
    for k in ("run_id", "runId"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    for container in ("data", "result"):
        inner = data.get(container)
        if isinstance(inner, dict):
            for k in ("run_id", "runId"):
                v = inner.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
    return None


def _extract_poll_url(data: Any, run_id: Optional[str] = None) -> Optional[str]:
    if isinstance(data, dict):
        for k in ("poll_url", "pollUrl"):
            v = data.get(k)
            if isinstance(v, str) and v.strip().startswith(("http://", "https://")):
                return v.strip()
        for container in ("data", "result"):
            inner = data.get(container)
            if isinstance(inner, dict):
                for k in ("poll_url", "pollUrl"):
                    v = inner.get(k)
                    if isinstance(v, str) and v.strip().startswith(("http://", "https://")):
                        return v.strip()
    if run_id:
        return f"https://teamily.ai/v1/runs/{run_id}"
    return None


def _extract_run_status(data: Any) -> Optional[str]:
    if not isinstance(data, dict):
        return None
    v = data.get("status")
    if isinstance(v, str) and v.strip():
        return v.strip().lower()
    for container in ("data", "result"):
        inner = data.get(container)
        if isinstance(inner, dict) and isinstance(inner.get("status"), str) and inner["status"].strip():
            return inner["status"].strip().lower()
    return None


def _extract_server_msg_id(data: Any, run_id: Optional[str] = None) -> Optional[str]:
    """Extrae el serverMsgID real devuelto por Teamily sin confundirlo con run_id."""
    if not isinstance(data, dict):
        return None
    explicit_keys = ("serverMsgID", "server_msg_id", "serverMsgId", "msg_id", "message_id")
    for k in explicit_keys:
        v = data.get(k)
        if isinstance(v, str) and v.strip() and v.strip() != run_id:
            return v.strip()
    for container in ("output", "data", "result", "message", "delivery", "group_message"):
        inner = data.get(container)
        if isinstance(inner, dict):
            for k in explicit_keys + ("id",):
                v = inner.get(k)
                if isinstance(v, str) and v.strip() and v.strip() != run_id:
                    return v.strip()
    msgs = data.get("messages")
    if isinstance(msgs, list):
        for m in reversed(msgs):
            if isinstance(m, dict):
                for k in explicit_keys + ("id",):
                    v = m.get(k)
                    if isinstance(v, str) and v.strip() and v.strip() != run_id:
                        return v.strip()
    top_id = data.get("id")
    if isinstance(top_id, str) and top_id.strip() and top_id.strip() != run_id:
        return top_id.strip()
    return None


def _extract_output_text(data: Any) -> Optional[str]:
    """Extrae el output.text final publicado por el agente en Teamily."""
    if not isinstance(data, dict):
        return None
    output_val = data.get("output")
    if isinstance(output_val, dict):
        for k in ("text", "content", "message", "reply"):
            v = output_val.get(k)
            if isinstance(v, str) and v.strip():
                return _sanitize_value(v.strip())
    elif isinstance(output_val, str) and output_val.strip():
        return _sanitize_value(output_val.strip())

    for container in ("data", "result"):
        inner = data.get(container)
        if isinstance(inner, dict):
            nested = _extract_output_text(inner)
            if nested:
                return nested

    for k in ("output_text", "response", "reply", "content", "text", "answer"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            return _sanitize_value(v.strip())
        if isinstance(v, dict):
            for sub in ("text", "content", "message"):
                sv = v.get(sub)
                if isinstance(sv, str) and sv.strip():
                    return _sanitize_value(sv.strip())

    msgs = data.get("messages")
    if isinstance(msgs, list):
        for m in reversed(msgs):
            if not isinstance(m, dict):
                continue
            if str(m.get("role") or "").lower() in ("user", "human"):
                continue
            for sub in ("text", "content"):
                sv = m.get(sub)
                if isinstance(sv, str) and sv.strip():
                    return _sanitize_value(sv.strip())
    return None


# =====================================================================
# PERSISTENCIA ADITIVA EN BASE DE DATOS (Hueco A: teamily_mirror_log)
# Soporta PostgreSQL (Render staging) y SQLite (local/tests) vía db.py.
# =====================================================================
_db_lock = threading.Lock()
_mirror_table_ready = False
_db_override_path: Optional[str] = None


def configure_mirror_db_path_for_tests(sqlite_path: Optional[str]) -> None:
    """Permite aislar SQLite en pruebas unitarias sin afectar la BD real."""
    global _db_override_path, _mirror_table_ready
    with _db_lock:
        _db_override_path = sqlite_path
        _mirror_table_ready = False


def _open_mirror_db_conn():
    """Devuelve tupla (conn, is_postgres, should_close_manual)."""
    if _db_override_path:
        import sqlite3
        conn = sqlite3.connect(_db_override_path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn, False, True
    import db as _app_db
    return _app_db, bool(getattr(_app_db, "IS_POSTGRES", False)), False


def _ensure_mirror_log_table() -> bool:
    """Crea la tabla aditiva teamily_mirror_log si no existe (Postgres y SQLite)."""
    global _mirror_table_ready
    with _db_lock:
        if _mirror_table_ready:
            return True
        try:
            conn_or_mod, is_pg, is_raw = _open_mirror_db_conn()
            pk_def = "BIGSERIAL PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
            ddl = f"""
            CREATE TABLE IF NOT EXISTS teamily_mirror_log (
                id {pk_def},
                message_id TEXT,
                mode TEXT NOT NULL,
                endpoint TEXT,
                group_id TEXT,
                agent_id TEXT,
                recipient_user_id TEXT,
                role TEXT,
                thread_id TEXT,
                session_id TEXT,
                texto_sanitizado TEXT,
                http_status INTEGER,
                run_id TEXT,
                server_msg_id TEXT,
                run_status TEXT,
                output_text TEXT,
                response_body TEXT,
                payload_json TEXT,
                recorded_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
            if is_raw:
                try:
                    conn_or_mod.execute(ddl)
                finally:
                    conn_or_mod.close()
            else:
                with conn_or_mod.get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute(ddl)
                    cur.close()
            _mirror_table_ready = True
            return True
        except Exception as e:
            log.warning("[teamily_mirror] No se pudo inicializar tabla teamily_mirror_log: %s", e)
            return False


def _db_insert_log_entry(entry: Dict[str, Any]) -> Optional[int]:
    if not _ensure_mirror_log_table():
        return None
    try:
        conn_or_mod, is_pg, is_raw = _open_mirror_db_conn()
        resp_body_val = entry.get("response_body")
        resp_body_json = (
            json.dumps(resp_body_val, ensure_ascii=False)
            if resp_body_val is not None
            else None
        )
        payload_json = json.dumps(entry.get("payload") or {}, ensure_ascii=False)
        params = (
            entry.get("message_id"),
            entry.get("mode") or "live",
            entry.get("endpoint"),
            entry.get("group_id"),
            entry.get("agent_id"),
            entry.get("recipient_user_id"),
            entry.get("role"),
            entry.get("thread_id"),
            entry.get("session_id"),
            entry.get("texto_sanitizado"),
            entry.get("http_status"),
            entry.get("run_id"),
            entry.get("server_msg_id"),
            entry.get("run_status"),
            entry.get("output_text"),
            resp_body_json,
            payload_json,
            entry.get("recorded_at"),
            entry.get("updated_at") or entry.get("recorded_at"),
        )
        cols = (
            "message_id, mode, endpoint, group_id, agent_id, recipient_user_id, role, "
            "thread_id, session_id, texto_sanitizado, http_status, run_id, server_msg_id, "
            "run_status, output_text, response_body, payload_json, recorded_at, updated_at"
        )
        if is_pg:
            sql = f"INSERT INTO teamily_mirror_log ({cols}) VALUES ({','.join(['%s'] * 19)}) RETURNING id"
            with conn_or_mod.get_conn() as conn:
                cur = conn.cursor()
                cur.execute(sql, params)
                row = cur.fetchone()
                cur.close()
                if row:
                    return int(row["id"] if isinstance(row, dict) else row[0])
                return None
        else:
            sql = f"INSERT INTO teamily_mirror_log ({cols}) VALUES ({','.join(['?'] * 19)})"
            if is_raw:
                try:
                    cur = conn_or_mod.execute(sql, params)
                    return int(cur.lastrowid) if cur.lastrowid is not None else None
                finally:
                    conn_or_mod.close()
            else:
                with conn_or_mod.get_conn() as conn:
                    cur = conn.cursor()
                    cur.execute(sql, params)
                    rid = cur.lastrowid
                    cur.close()
                    return int(rid) if rid is not None else None
    except Exception as e:
        log.warning("[teamily_mirror] Error persistiendo turno en teamily_mirror_log: %s", e)
        return None


def _db_update_log_entry(
    row_id: Optional[int],
    *,
    run_status: Optional[str] = None,
    server_msg_id: Optional[str] = None,
    output_text: Optional[str] = None,
    response_body: Optional[Any] = None,
    http_status: Optional[int] = None,
    updated_at: Optional[str] = None,
) -> bool:
    if row_id is None or not _ensure_mirror_log_table():
        return False
    try:
        conn_or_mod, is_pg, is_raw = _open_mirror_db_conn()
        ph = "%s" if is_pg else "?"
        ts_upd = updated_at or datetime.now(timezone.utc).isoformat()
        resp_body_json = (
            json.dumps(_sanitize_value(response_body), ensure_ascii=False)
            if response_body is not None
            else None
        )
        sets = ["updated_at = " + ph]
        vals: List[Any] = [ts_upd]
        if run_status is not None:
            sets.append("run_status = " + ph)
            vals.append(run_status)
        if server_msg_id is not None:
            sets.append("server_msg_id = " + ph)
            vals.append(_sanitize_value(server_msg_id))
        if output_text is not None:
            sets.append("output_text = " + ph)
            vals.append(_sanitize_value(output_text))
        if resp_body_json is not None:
            sets.append("response_body = " + ph)
            vals.append(resp_body_json)
        if http_status is not None:
            sets.append("http_status = " + ph)
            vals.append(int(http_status))
        vals.append(int(row_id))
        sql = f"UPDATE teamily_mirror_log SET {', '.join(sets)} WHERE id = {ph}"
        if is_raw:
            try:
                conn_or_mod.execute(sql, tuple(vals))
            finally:
                conn_or_mod.close()
        else:
            with conn_or_mod.get_conn() as conn:
                cur = conn.cursor()
                cur.execute(sql, tuple(vals))
                cur.close()
        return True
    except Exception as e:
        log.warning("[teamily_mirror] Error actualizando fila %s en teamily_mirror_log: %s", row_id, e)
        return False


def _row_to_sanitized_entry(r: Dict[str, Any]) -> Dict[str, Any]:
    resp_parsed: Any = None
    raw_rb = r.get("response_body")
    if isinstance(raw_rb, str) and raw_rb.strip():
        try:
            resp_parsed = _sanitize_value(json.loads(raw_rb))
        except Exception:
            resp_parsed = _sanitize_value(raw_rb)
    elif raw_rb is not None:
        resp_parsed = _sanitize_value(raw_rb)

    payload_parsed: Dict[str, Any] = {}
    raw_pl = r.get("payload_json")
    if isinstance(raw_pl, str) and raw_pl.strip():
        try:
            parsed_pl = json.loads(raw_pl)
            if isinstance(parsed_pl, dict):
                payload_parsed = _sanitize_value(parsed_pl)
        except Exception:
            payload_parsed = {}

    server_msg_id = r.get("server_msg_id")
    entry: Dict[str, Any] = {
        "id": r.get("id"),
        "mode": r.get("mode"),
        "recorded_at": r.get("recorded_at"),
        "updated_at": r.get("updated_at"),
        "endpoint": r.get("endpoint"),
        "headers": "<omitidas por seguridad>",
        "group_id": r.get("group_id"),
        "agent_id": r.get("agent_id"),
        "recipient_user_id": r.get("recipient_user_id"),
        "message_id": r.get("message_id"),
        "role": r.get("role"),
        "thread_id": r.get("thread_id"),
        "session_id": r.get("session_id"),
        "texto_sanitizado": _sanitize_value(r.get("texto_sanitizado") or ""),
        "http_status": r.get("http_status"),
        "run_id": r.get("run_id"),
        "server_msg_id": server_msg_id,
        "serverMsgID": server_msg_id,
        "run_status": r.get("run_status"),
        "output_text": _sanitize_value(r.get("output_text")) if r.get("output_text") is not None else None,
        "response_body": resp_parsed,
        "payload": payload_parsed,
    }
    return entry


def _db_fetch_recent_entries(limit: int = 10) -> Optional[List[Dict[str, Any]]]:
    if not _ensure_mirror_log_table():
        return None
    lim = max(1, min(int(limit or 10), 100))
    try:
        conn_or_mod, is_pg, is_raw = _open_mirror_db_conn()
        ph = "%s" if is_pg else "?"
        sql = f"SELECT * FROM teamily_mirror_log ORDER BY id DESC LIMIT {ph}"
        rows: List[Dict[str, Any]] = []
        if is_raw:
            try:
                cur = conn_or_mod.execute(sql, (lim,))
                rows = [dict(x) for x in cur.fetchall()]
            finally:
                conn_or_mod.close()
        else:
            with conn_or_mod.get_conn() as conn:
                cur = conn.cursor()
                cur.execute(sql, (lim,))
                rows = [dict(x) for x in cur.fetchall()]
                cur.close()
        rows.reverse()
        return [_row_to_sanitized_entry(r) for r in rows]
    except Exception as e:
        log.warning("[teamily_mirror] Error leyendo teamily_mirror_log: %s", e)
        return None


def _db_fetch_summary() -> Optional[Dict[str, Any]]:
    if not _ensure_mirror_log_table():
        return None
    try:
        conn_or_mod, is_pg, is_raw = _open_mirror_db_conn()
        sql = (
            "SELECT COUNT(*) AS total_records, "
            "SUM(CASE WHEN mode = 'live' THEN 1 ELSE 0 END) AS live_count, "
            "SUM(CASE WHEN mode = 'live_failed' THEN 1 ELSE 0 END) AS live_failed_count, "
            "SUM(CASE WHEN mode = 'dry_run' THEN 1 ELSE 0 END) AS dry_run_count, "
            "MAX(recorded_at) AS last_recorded_at "
            "FROM teamily_mirror_log"
        )
        row: Optional[Dict[str, Any]] = None
        if is_raw:
            try:
                cur = conn_or_mod.execute(sql)
                r = cur.fetchone()
                row = dict(r) if r else None
            finally:
                conn_or_mod.close()
        else:
            with conn_or_mod.get_conn() as conn:
                cur = conn.cursor()
                cur.execute(sql)
                r = cur.fetchone()
                row = dict(r) if r else None
                cur.close()
        if not row:
            return {"total_records": 0, "live_count": 0, "live_failed_count": 0, "dry_run_count": 0, "last_recorded_at": None}
        return {
            "total_records": int(row.get("total_records") or 0),
            "live_count": int(row.get("live_count") or 0),
            "live_failed_count": int(row.get("live_failed_count") or 0),
            "dry_run_count": int(row.get("dry_run_count") or 0),
            "last_recorded_at": row.get("last_recorded_at"),
        }
    except Exception as e:
        log.warning("[teamily_mirror] Error leyendo resumen de teamily_mirror_log: %s", e)
        return None


def _db_clear_for_tests() -> None:
    if not _ensure_mirror_log_table():
        return
    try:
        conn_or_mod, _, is_raw = _open_mirror_db_conn()
        if is_raw:
            try:
                conn_or_mod.execute("DELETE FROM teamily_mirror_log")
            finally:
                conn_or_mod.close()
        else:
            with conn_or_mod.get_conn() as conn:
                cur = conn.cursor()
                cur.execute("DELETE FROM teamily_mirror_log")
                cur.close()
    except Exception:
        pass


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
        self._pollers: List[threading.Thread] = []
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

    def reset_for_tests(self, clear_db: bool = True) -> None:
        """Limpia cola, caché de dedupe y contadores (solo para pruebas unitarias)."""
        self.wait_drained(timeout=2.0)
        with self._lock:
            self._dedupe.clear()
            self._last_records.clear()
            self._pollers = [t for t in self._pollers if t.is_alive()]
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
        if clear_db:
            _db_clear_for_tests()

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
    ) -> Tuple[Optional[int], Dict[str, Any]]:
        ts_now = datetime.now(timezone.utc).isoformat()
        sanitized_payload = _sanitize_value(payload)
        sanitized_resp = _sanitize_value(response_body) if response_body is not None else None
        meta = sanitized_payload.get("metadata") if isinstance(sanitized_payload.get("metadata"), dict) else {}
        cfg_now = get_mirror_config()

        raw_text_sent = (
            sanitized_payload.get("input")
            or sanitized_payload.get("content")
            or sanitized_payload.get("text")
            or sanitized_payload.get("message")
            or ""
        )
        run_id = _extract_run_id(sanitized_resp)
        server_msg_id = _extract_server_msg_id(sanitized_resp, run_id=run_id)
        run_status = _extract_run_status(sanitized_resp)
        output_text = _extract_output_text(sanitized_resp)

        entry: Dict[str, Any] = {
            "mode": mode,
            "recorded_at": ts_now,
            "updated_at": ts_now,
            "endpoint": endpoint,
            "headers": "<omitidas por seguridad>",
            "group_id": sanitized_payload.get("group_id"),
            "agent_id": meta.get("agent_id") or cfg_now.get("agent_id"),
            "recipient_user_id": meta.get("recipient_user_id") or cfg_now.get("recipient_id"),
            "message_id": item.get("message_id"),
            "role": item.get("role"),
            "thread_id": item.get("thread_id"),
            "session_id": item.get("session_id"),
            "texto_sanitizado": _sanitize_value(str(raw_text_sent)),
            "run_id": run_id,
            "server_msg_id": server_msg_id,
            "serverMsgID": server_msg_id,
            "run_status": run_status,
            "output_text": output_text,
            "payload": sanitized_payload,
        }
        if http_status is not None:
            entry["http_status"] = int(http_status)
        if sanitized_resp is not None:
            entry["response_body"] = sanitized_resp

        row_id = _db_insert_log_entry(entry)
        if row_id is not None:
            entry["id"] = row_id

        with self._lock:
            self._last_records.append(entry)
        return row_id, entry

    def _update_recorded_entry(
        self,
        *,
        row_id: Optional[int],
        message_id: Optional[str],
        run_id: Optional[str],
        run_status: Optional[str],
        server_msg_id: Optional[str],
        output_text: Optional[str],
        response_body: Optional[Any],
        http_status: Optional[int] = None,
    ) -> None:
        ts_upd = datetime.now(timezone.utc).isoformat()
        sanitized_resp = _sanitize_value(response_body) if response_body is not None else None
        sanitized_out = _sanitize_value(output_text) if output_text is not None else None
        sanitized_mid = _sanitize_value(server_msg_id) if server_msg_id is not None else None

        _db_update_log_entry(
            row_id,
            run_status=run_status,
            server_msg_id=sanitized_mid,
            output_text=sanitized_out,
            response_body=sanitized_resp,
            http_status=http_status,
            updated_at=ts_upd,
        )

        with self._lock:
            for rec in reversed(self._last_records):
                match = (
                    (row_id is not None and rec.get("id") == row_id)
                    or (run_id and rec.get("run_id") == run_id)
                    or (message_id and rec.get("message_id") == message_id)
                )
                if match:
                    rec["updated_at"] = ts_upd
                    if run_status is not None:
                        rec["run_status"] = run_status
                    if sanitized_mid is not None:
                        rec["server_msg_id"] = sanitized_mid
                        rec["serverMsgID"] = sanitized_mid
                    if sanitized_out is not None:
                        rec["output_text"] = sanitized_out
                    if sanitized_resp is not None:
                        rec["response_body"] = sanitized_resp
                    if http_status is not None:
                        rec["http_status"] = int(http_status)
                    break

    def _spawn_run_poller(
        self,
        *,
        row_id: Optional[int],
        message_id: Optional[str],
        run_id: str,
        poll_url: str,
        key_val: str,
    ) -> None:
        t = threading.Thread(
            target=self._poll_run_completion,
            kwargs={
                "row_id": row_id,
                "message_id": message_id,
                "run_id": run_id,
                "poll_url": poll_url,
                "key_val": key_val,
            },
            name=f"teamily-mirror-poll-{run_id[:8]}",
            daemon=True,
        )
        with self._lock:
            self._pollers = [p for p in self._pollers if p.is_alive()]
            self._pollers.append(t)
        t.start()

    def _poll_run_completion(
        self,
        *,
        row_id: Optional[int],
        message_id: Optional[str],
        run_id: str,
        poll_url: str,
        key_val: str,
    ) -> None:
        """
        Hueco B: sondea poll_url en segundo plano hasta que el run termine,
        capturando serverMsgID real, output.text completo y estado final del run.
        """
        poll_interval = _env_float("TEAMILY_MIRROR_POLL_INTERVAL", 2.0, minimum=0.01)
        poll_timeout = _env_float("TEAMILY_MIRROR_POLL_TIMEOUT", 90.0, minimum=0.5)
        req_timeout = _env_float("TEAMILY_MIRROR_TIMEOUT", 12.0, minimum=0.5)
        deadline = time.time() + poll_timeout
        headers = {
            "Authorization": f"Bearer {key_val}",
            "Accept": "application/json",
            "X-MP-Mirror": "1",
        }
        ctx = ssl.create_default_context()

        last_status: Optional[str] = "running"
        last_server_msg_id: Optional[str] = None
        last_output_text: Optional[str] = None
        last_body: Optional[Any] = None
        last_http: Optional[int] = None

        while time.time() < deadline:
            time.sleep(min(poll_interval, max(0.01, deadline - time.time())))
            try:
                p_req = urllib.request.Request(poll_url, headers=headers, method="GET")
                with urllib.request.urlopen(p_req, timeout=min(req_timeout, 15.0), context=ctx) as p_resp:
                    p_raw = p_resp.read()
                    last_http = getattr(p_resp, "status", 200)
                    p_parsed = self._parse_body_snippet(p_raw, limit=16384)
            except urllib.error.HTTPError as he:
                err_raw = b""
                try:
                    err_raw = he.read() or b""
                except Exception:
                    pass
                err_parsed = self._parse_body_snippet(err_raw)
                log.warning("[teamily_mirror] Error HTTP %s sondeando %s: %s", he.code, poll_url, err_parsed)
                self._update_recorded_entry(
                    row_id=row_id,
                    message_id=message_id,
                    run_id=run_id,
                    run_status="poll_error",
                    server_msg_id=last_server_msg_id,
                    output_text=last_output_text,
                    response_body=err_parsed if err_parsed else {"poll_error": f"HTTP {he.code}"},
                    http_status=he.code,
                )
                return
            except Exception as e:
                log.warning("[teamily_mirror] Error sondeando %s: %s", poll_url, e)
                self._update_recorded_entry(
                    row_id=row_id,
                    message_id=message_id,
                    run_id=run_id,
                    run_status="poll_error",
                    server_msg_id=last_server_msg_id,
                    output_text=last_output_text,
                    response_body={"poll_error": _sanitize_value(f"{type(e).__name__}: {str(e)[:200]}")},
                )
                return

            last_body = p_parsed
            st = _extract_run_status(p_parsed)
            if st:
                last_status = st
            smid = _extract_server_msg_id(p_parsed, run_id=run_id)
            if smid:
                last_server_msg_id = smid
            otxt = _extract_output_text(p_parsed)
            if otxt:
                last_output_text = otxt

            if (last_status in _TERMINAL_RUN_STATUSES) or (
                last_output_text and last_server_msg_id and last_status not in _NON_TERMINAL_RUN_STATUSES
            ):
                self._update_recorded_entry(
                    row_id=row_id,
                    message_id=message_id,
                    run_id=run_id,
                    run_status=last_status or "completed",
                    server_msg_id=last_server_msg_id,
                    output_text=last_output_text,
                    response_body=last_body,
                    http_status=last_http,
                )
                return

        self._update_recorded_entry(
            row_id=row_id,
            message_id=message_id,
            run_id=run_id,
            run_status=last_status if last_status in _TERMINAL_RUN_STATUSES else "timeout",
            server_msg_id=last_server_msg_id,
            output_text=last_output_text,
            response_body=last_body,
            http_status=last_http,
        )

    @staticmethod
    def _parse_body_snippet(raw_bytes: bytes, limit: int = 8000) -> Any:
        txt = (raw_bytes or b"").decode("utf-8", errors="replace").strip()
        if not txt:
            return ""
        try:
            parsed = json.loads(txt)
            return _sanitize_value(parsed)
        except Exception:
            if len(txt) > limit:
                txt = txt[:limit] + "...[truncado]"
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
                row_id, recorded = self._record_sanitized_entry(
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

                # Hueco B: si Teamily devuelve run_id en ejecución (HTTP 202 / running),
                # sondear poll_url en segundo plano para capturar serverMsgID real y output.text final.
                run_id = recorded.get("run_id")
                run_status = str(recorded.get("run_status") or "").strip().lower()
                poll_url = _extract_poll_url(resp_parsed, run_id=run_id)
                if run_id and poll_url and (resp_code == 202 or run_status in _NON_TERMINAL_RUN_STATUSES):
                    self._spawn_run_poller(
                        row_id=row_id,
                        message_id=item.get("message_id"),
                        run_id=run_id,
                        poll_url=poll_url,
                        key_val=key_val,
                    )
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
        """Espera a que la cola y los sondeadores de poll_url terminen (útil en tests locales)."""
        deadline = time.time() + timeout
        while self._queue.unfinished_tasks > 0 and time.time() < deadline:
            time.sleep(0.02)
        while time.time() < deadline:
            with self._lock:
                alive = [t for t in self._pollers if t.is_alive()]
                self._pollers = alive
            if not alive:
                break
            time.sleep(0.02)

    def health(self) -> Dict[str, Any]:
        cfg = get_mirror_config()
        with self._lock:
            stats_copy = dict(self._stats)
        out: Dict[str, Any] = {
            "status": "ok",
            "config": cfg,
            "queue_size": self._queue.qsize(),
            "worker_alive": bool(self._worker and self._worker.is_alive()),
            "stats": stats_copy,
        }
        persisted_summary = _db_fetch_summary()
        if persisted_summary is not None:
            out["persisted"] = persisted_summary
        return out

    def get_last_payload(self, limit: int = 10) -> Dict[str, Any]:
        """
        Devuelve el último payload sanitizado (sin cabeceras ni secretos) y el historial reciente.
        Lee desde teamily_mirror_log (persistido en BD, sobrevive reinicios de Render) y cae a memoria
        únicamente si la BD no estuviera disponible.
        """
        cfg = get_mirror_config()
        lim = max(1, min(int(limit or 10), 100))
        db_records = _db_fetch_recent_entries(limit=lim)
        with self._lock:
            mem_records = copy.deepcopy(list(self._last_records))
            stats_copy = dict(self._stats)

        if db_records is not None and (len(db_records) > 0 or len(mem_records) == 0):
            records = db_records
            source_used = "database"
        else:
            records = mem_records[-lim:]
            source_used = "memory"

        persisted_summary = _db_fetch_summary()
        return {
            "status": "ok",
            "enabled": cfg["enabled"],
            "dry_run": cfg["dry_run"],
            "source": source_used,
            "count": len(records),
            "last": records[-1] if records else None,
            "recent": records,
            "persisted": persisted_summary,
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
def teamily_mirror_last(request: Request, limit: int = 10, _staff=Depends(_require_mirror_staff)):
    """
    Devuelve el último payload sanitizado registrado por el espejo (solo personal de staff autenticado).
    Persiste en teamily_mirror_log y sobrevive reinicios de Render.
    - Sin cookie válida -> 401
    - Sesión de cliente (no staff) -> 403
    - Sesión de staff válida -> 200 con headers: "<omitidas por seguridad>" y cero secretos.
    """
    return mirror_service.get_last_payload(limit=limit)


@mirror_router.get("/api/v1/teamily/mirror/history")
def teamily_mirror_history(request: Request, limit: int = 25, _staff=Depends(_require_mirror_staff)):
    """
    Devuelve el histórico persistido en teamily_mirror_log (solo personal de staff autenticado).
    - Sin cookie válida -> 401
    - Sesión de cliente (no staff) -> 403
    - Sesión de staff válida -> 200 con registros sanitizados (headers omitidas, cero secretos).
    """
    return mirror_service.get_last_payload(limit=limit)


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
