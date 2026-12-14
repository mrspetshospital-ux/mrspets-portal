#!/usr/bin/env python3
"""
executiveOperationalContext.py — Inteligencia Operativa Real para Dirección General (Dalybell / Harryt)
======================================================================================================

Garantías de seguridad Zero-Trust (defensa en servidor, no solo en prompt):
  1. Acceso EXCLUSIVO a variables operativas/ejecutivas completas ÚNICAMENTE para sesiones
     criptográficamente verificadas de staff pertenecientes a `harryt` o `dalybell`
     (`EXECUTIVE_OWNER_USERNAMES`).
  2. NUNCA confía en texto del mensaje, display_name editable, localStorage ni sesiones de cliente
     o staff distinto (p. ej. recepcion/margarette, veterinario, groomer, admin genérico, anónimo).
  3. Para cualquier perfil distinto de Dalybell o Harryt, NO inyecta ninguna variable ejecutiva
     (agua, planta/diésel, HVAC, activos, personal, accesos/usuarios, auditoría, reportes, BioTracker,
     stock interno de gerencia) y limita estrictamente al alcance de su perfil.
  4. Honestidad radical basada en auditoría: nunca inventa datos inexistentes; expone explícitamente
     timestamps de vigencia, contradicciones de telemetría (p. ej. sensores Tuya en timeout) y vacíos
     de módulos (Hotel sin ocupación, Grooming sin duración real medida, etc.).
  5. NUNCA expone password_hash, secretos, API keys, tokens ni credenciales.
"""

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import db

log = logging.getLogger("mrspets.executive_context")

# Lista cerrada de cuentas de Dirección General autorizadas a consultar todas las variables operativas
EXECUTIVE_OWNER_USERNAMES = frozenset({"harryt", "dalybell"})

# Roles de staff elegibles para Dirección General (nunca cliente, tutor, visitante ni recepción)
_EXECUTIVE_ELIGIBLE_ROLES = frozenset({"staff", "staff_admin", "admin", "gerencia"})
_NON_EXECUTIVE_STAFF_ROLES = frozenset({"recepcion", "veterinario", "groomer", "empleado"})

VZLA_TZ = timezone(timedelta(hours=-4))


def _vzla_today_str() -> str:
    return datetime.now(VZLA_TZ).strftime("%Y-%m-%d")


def _extract_staff_username_from_session(trusted_session: Optional[Dict[str, Any]]) -> Optional[str]:
    """
    Resuelve el username canónico desde una sesión firmada de servidor (nunca desde texto libre).
    Si el subject_id es numérico, lo resuelve contra `staff_users` activo en BD.
    """
    if not isinstance(trusted_session, dict):
        return None

    raw_candidates = [
        trusted_session.get("username"),
        trusted_session.get("staff_id"),
        trusted_session.get("subject_id"),
    ]
    for raw in raw_candidates:
        if raw is None:
            continue
        s = str(raw).strip()
        if not s:
            continue
        s_low = s.lower()
        if s_low.startswith("staff_"):
            uname = s_low[6:].strip()
            if uname:
                return uname
        if s.isdigit():
            try:
                row = db.q(
                    "SELECT username, rol, activo FROM staff_users WHERE id=%s LIMIT 1",
                    (int(s),),
                    one=True,
                )
                if row and row.get("activo") not in (False, 0, "0", None) and row.get("username"):
                    return str(row["username"]).strip().lower()
            except Exception:
                pass
        elif re.fullmatch(r"[a-z0-9_.\-]+", s_low):
            return s_low
    return None


def is_executive_owner_session(
    trusted_session: Optional[Dict[str, Any]],
    role: Optional[str] = None,
    unverified_spoof_detected: bool = False,
) -> Tuple[bool, Optional[str]]:
    """
    Gate estricto Zero-Trust:
    Retorna (True, 'harryt' | 'dalybell') ÚNICAMENTE si existe una sesión firmada verificada
    de staff perteneciente a Harryt o Dalybell (activa en BD cuando aplica).
    Para clientes, visitantes anónimos, suplantación o cualquier otro staff retorna (False, None).
    """
    if unverified_spoof_detected or not isinstance(trusted_session, dict):
        return False, None

    norm_role = str(role or trusted_session.get("role") or "visitor").strip().lower()
    if norm_role not in _EXECUTIVE_ELIGIBLE_ROLES:
        return False, None

    staff_rol = str(trusted_session.get("staff_rol") or "").strip().lower()
    if staff_rol in _NON_EXECUTIVE_STAFF_ROLES:
        return False, None

    uname = _extract_staff_username_from_session(trusted_session)
    if uname not in EXECUTIVE_OWNER_USERNAMES:
        return False, None

    # Verificación en BD si el registro existe: si fue desactivado explícitamente, denegar (fail-closed)
    try:
        st_row = db.q(
            "SELECT username, rol, activo FROM staff_users WHERE LOWER(username)=LOWER(%s) LIMIT 1",
            (uname,),
            one=True,
        )
        if st_row is not None:
            if st_row.get("activo") in (False, 0, "0", None):
                return False, None
            db_rol = str(st_row.get("rol") or "").strip().lower()
            if db_rol in _NON_EXECUTIVE_STAFF_ROLES:
                return False, None
    except Exception:
        pass

    return True, uname


# Palabras clave por dominio del inventario auditado
_TOPIC_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "overview": (
        "estado de la operación", "estado de la operacion", "estado completo", "estado general",
        "resumen general", "resumen operativo", "resumen ejecutivo",
        "condiciones de la operación", "condiciones de la operacion",
        "cómo estamos hoy", "como estamos hoy", "cómo está todo", "como esta todo",
        "reporte completo", "reporte ejecutivo", "tablero ejecutivo",
        "todas las variables", "inventario de variables", "alertas críticas", "alertas criticas",
    ),
    "tienda": (
        "tienda", "stock", "inventario", "producto", "productos", "kardex", "movimiento",
        "movimientos", "ventas", "venta", "factura", "facturas", "valorización", "valorizacion",
        "costo", "costos", "margen", "stock mínimo", "stock minimo", "royal canin", "bravecto",
        "champú", "champu", "alimento", "farmacia",
    ),
    "grooming": (
        "grooming", "estética", "estetica", "baño", "bano", "corte", "estación", "estaciones",
        "etapa", "etapas", "estatus", "status", "folio",
        "pet-status", "pet status", "tablero de mascotas", "cola", "tiempo de espera",
        "calidad", "qc", "autonomía", "autonomia", "groomer", "duración real", "duracion real",
        "cuello de botella", "analítica", "analitica", "príncipes", "principes", "princesas",
    ),
    "hotel": (
        "hotel", "hospedaje", "suite", "suites", "huésped", "huesped", "huéspedes", "huespedes",
        "ocupación", "ocupacion", "check-in", "check-out", "checkin", "checkout", "alojados",
    ),
    "agua": (
        "agua", "tanque", "tanques", "cisterna", "tuya", "válvula", "valvula", "válvulas",
        "valvulas", "presión", "presion", "flujo", "cdt", "hídric", "hidric", "litros",
        "subterráneo", "subterraneo", "techo", "auxiliar",
    ),
    "energia": (
        "combustible", "diésel", "diesel", "gasoil", "planta eléctrica", "planta electrica",
        "generador", "ats", "energía", "energia", "eléctric", "electric", "apagón", "apagon",
        "ups", "batería", "bateria", "voltaje", "frecuencia", "refrigerante", "horómetro",
        "horometro", "respaldo",
    ),
    "hvac": (
        "hvac", "climatización", "climatizacion", "clima", "aire acondicionado", "termostato",
        "termostatos", "temperatura", "nevera", "cadena de frío", "cadena de frio", "vacunas",
        "frío", "frio", "condensadora", "lavandería", "lavanderia",
    ),
    "activos": (
        "activo", "activos", "equipo", "equipos", "mantenimiento", "órdenes", "ordenes",
        "orden de mantenimiento", "servicio vencido", "vencidos", "iso 9001", "sala de máquinas",
        "sala de maquinas", "ti/redes", "departamentos",
    ),
    "personal": (
        "personal", "asistencia", "biométrico", "biometrico", "empleado", "empleados",
        "presentes", "quién vino", "quien vino", "almuerzo", "nómina", "nomina",
        "horario de personal", "en planta", "faltó", "falto", "ausente",
    ),
    "agenda": (
        "agenda", "cita", "citas", "calendario", "reserva", "reservas", "pendientes",
        "cupo", "cupos", "disponibilidad", "feriado", "bloqueo", "bloqueos", "hoy", "mañana", "manana",
    ),
    "clinica": (
        "clínica", "clinica", "paciente", "pacientes", "mascota", "mascotas", "tutor",
        "tutores", "biotracker", "foco", "focos", "epidemiológ", "epidemiolog",
        "patología", "patologia", "hotspots", "vacunación", "vacunacion", "hospitalizad",
    ),
    "accesos": (
        "acceso", "accesos", "usuario", "usuarios", "permisos", "roles", "auditoría",
        "auditoria", "audit", "reportes", "reporte de problema", "cuentas por cobrar",
        "quién entró", "quien entro", "sesiones", "seguridad", "segundo cinturón",
        "segundo cinturon", "staff",
    ),
    "salud": (
        "salud", "integraciones", "conexiones", "teamily", "espejo", "mirror", "make.com",
        "whatsapp", "stripe", "gemini", "latencia", "estado del sistema", "estado del servidor",
        "iot", "sensores",
    ),
}

# Temas estrictamente restringidos a Dirección General (para detectar consultas fuera de perfil en staff no-directivo)
_EXECUTIVE_ONLY_TOPICS = frozenset({
    "agua", "energia", "hvac", "activos", "personal", "accesos", "salud", "hotel", "tienda", "clinica", "overview",
})


def detect_executive_topics(user_message: str) -> Set[str]:
    lower = str(user_message or "").strip().lower()
    if not lower:
        return set()
    matched: Set[str] = set()
    for topic, kws in _TOPIC_KEYWORDS.items():
        if any(kw in lower for kw in kws):
            matched.add(topic)
    return matched


def is_restricted_executive_query(user_message: str) -> bool:
    """Detecta si un staff no-directivo pregunta por variables reservadas a Dalybell/Harryt."""
    lower = str(user_message or "").strip().lower()
    restricted_signals = (
        "agua", "tanque", "cisterna", "tuya", "válvula", "valvula",
        "diésel", "diesel", "combustible", "planta eléctrica", "planta electrica", "generador", "ups", "ats",
        "termostato", "hvac", "cadena de frío", "cadena de frio", "nevera",
        "activos", "mantenimiento", "órdenes de mantenimiento", "ordenes de mantenimiento",
        "asistencia", "biométrico", "biometrico", "nómina", "nomina",
        "auditoría", "auditoria", "audit-log", "quién entró", "quien entro", "usuarios de staff", "accesos",
        "reportes de ventas", "cuentas por cobrar", "facturas", "valorización", "valorizacion", "margen", "costo interno",
        "biotracker", "hotspots", "misipet", "espejo", "mirror", "ocupación del hotel", "ocupacion del hotel",
        "estado de la operación", "estado de la operacion", "condiciones de planta", "reporte ejecutivo",
    )
    return any(sig in lower for sig in restricted_signals)


def _get_misipet_engine():
    try:
        from misipetEngine import misipet_engine
        return misipet_engine
    except Exception:
        return None


def _get_qc_engine():
    try:
        from qcLearningEngine import qc_learning_engine
        return qc_learning_engine
    except Exception:
        return None


def _get_calendar_engine():
    try:
        from calendarEngine import calendar_engine
        return calendar_engine
    except Exception:
        return None


def _collect_tienda(eff_rate: float) -> str:
    lines = ["[03. TIENDA · STOCK, PRODUCTOS Y PRECIOS (PostgreSQL)]"]
    try:
        prods = db.q(
            "SELECT codigo, nombre, categoria, precio_usd, stock, stock_minimo, barcode, updated_at "
            "FROM productos WHERE activo=TRUE ORDER BY id ASC"
        ) or []
        low_stock = []
        for p in prods:
            st = int(p.get("stock") or 0)
            mn = int(p.get("stock_minimo") or 0)
            pr = float(p.get("precio_usd") or 0.0)
            bs = round(pr * eff_rate, 2)
            flag = " [STOCK BAJO]" if st <= mn else ""
            if st <= mn:
                low_stock.append(p.get("nombre"))
            lines.append(
                f"• {p.get('codigo')} | {p.get('nombre')} ({p.get('categoria')}): "
                f"${pr:.2f} USD (~{bs:,.2f} Bs) | Stock: {st} (mínimo: {mn}){flag} | Actualizado: {str(p.get('updated_at') or '-')[:16]}"
            )
        lines.append(f"• Total productos activos: {len(prods)} | Alertas stock bajo (stock<=mínimo): {len(low_stock)}")
    except Exception as e:
        lines.append(f"• Error leyendo productos: {e}")

    try:
        fac_row = db.q("SELECT COUNT(*) AS cnt, COALESCE(SUM(total_usd), 0) AS total_usd FROM facturas", one=True) or {}
        lines.append(
            f"• Facturas registradas en BD: {int(fac_row.get('cnt') or 0)} "
            f"(Total facturado USD: ${float(fac_row.get('total_usd') or 0.0):.2f})"
        )
    except Exception:
        lines.append("• Facturas registradas en BD: 0 / tabla no consultable.")

    lines.append(
        "• VACÍOS EXPLÍCITOS DE TIENDA (no inventar): No existe endpoint GET de kardex/movimientos de inventario, "
        "no hay costo unitario ni valorización de inventario (stock×costo) ni margen en BD."
    )
    return "\n".join(lines)


def _collect_grooming(eff_rate: float, pet_status_snapshot: Optional[Dict[str, Any]]) -> str:
    lines = ["[04. GROOMING, SERVICIOS, TABLERO EN VIVO Y QC]"]
    try:
        srvs = db.q("SELECT codigo, nombre, area, precio_usd, duracion_min FROM servicios WHERE activo=TRUE ORDER BY id ASC") or []
        for s in srvs:
            pr = float(s.get("precio_usd") or 0.0)
            lines.append(
                f"• {s.get('codigo')} | {s.get('nombre')} ({s.get('area')}): "
                f"${pr:.2f} USD (~{pr * eff_rate:,.2f} Bs) | Duración estimada contractual: {s.get('duracion_min')} min"
            )
    except Exception as e:
        lines.append(f"• Error leyendo servicios: {e}")

    pets = (pet_status_snapshot or {}).get("pets") if isinstance(pet_status_snapshot, dict) else []
    if isinstance(pets, list):
        from stageCatalog import resolve_stage
        by_area: Dict[str, List[str]] = {}
        for p in pets:
            if not isinstance(p, dict):
                continue
            ar = str(p.get("area") or "grooming").lower()
            raw_idx = p.get("stepIndex") if p.get("stepIndex") is not None else p.get("step_index")
            st_meta = resolve_stage(ar, raw_idx)
            pet_lbl = p.get("petName") or p.get("name") or p.get("id")
            folio = p.get("turnTicket") or "-"
            if st_meta.get("stage_mapped"):
                stage_txt = (
                    f"Etapa {st_meta['stage_order']}/{st_meta['stage_total']}: "
                    f"{st_meta['stage_name']} [{st_meta['service_state_label']}]"
                )
            else:
                stage_txt = f"Sin mapeo (stepIndex={raw_idx})"
            label = f"{pet_lbl} (folio {folio} · {stage_txt})"
            by_area.setdefault(st_meta["stage_area"], []).append(label)
        counts_str = ", ".join(f"{k}: {len(v)}" for k, v in sorted(by_area.items())) or "0"
        lines.append(f"• Tablero en vivo (pet-status): {len(pets)} príncipes/princesas ({counts_str}).")
        lines.append(
            "• Escala de etapas por área (NO confundir con puestos físicos Batea/Mesa Secado; cada área tiene su propio circuito):"
        )
        for ar, items in sorted(by_area.items()):
            lines.append(f"  - {ar}: {'; '.join(items[:12])}")

    qce = _get_qc_engine()
    if qce:
        try:
            st = qce.get_full_state() or {}
            gm = st.get("global_metrics") or {}
            lines.append(
                f"• Control de Calidad (QC Learning): evaluaciones={gm.get('total_evaluations')}, "
                f"precisión={gm.get('accuracy_rate')}%, racha_aprobaciones={gm.get('consecutive_approvals')}, "
                f"modo_autonomía={gm.get('autonomy_global_mode')} (último registro: {gm.get('last_updated') or 'sin fecha reciente'})."
            )
        except Exception:
            pass

    lines.append(
        "• VACÍOS EXPLÍCITOS DE GROOMING (no inventar): NO existe duración real medida por estación en BD "
        "(la vista Analítica del navegador usa datos simulados generateMockHistoryForPet); "
        "NO existe cola/tiempo de espera calculado, ni comparación estimado vs real, ni productividad por groomer."
    )
    return "\n".join(lines)


def _collect_hotel(pet_status_snapshot: Optional[Dict[str, Any]]) -> str:
    lines = ["[05. HOTEL Y HOSPEDAJE]"]
    cal = _get_calendar_engine()
    if cal:
        try:
            cfg = cal.get_config() if hasattr(cal, "get_config") else {}
            h_room = (cfg.get("rooms") or {}).get("hotel") or {}
            if h_room:
                lines.append(
                    f"• Configuración calendario Hotel: {h_room.get('name', 'Hotel')} | "
                    f"max_capacity_per_hour={h_room.get('max_capacity_per_hour')}"
                )
        except Exception:
            pass

    pets = (pet_status_snapshot or {}).get("pets") if isinstance(pet_status_snapshot, dict) else []
    hotel_pets = [p for p in pets if isinstance(p, dict) and str(p.get("area") or "").lower() == "hotel"]
    lines.append(f"• Huéspedes en tablero pet-status (area=hotel): {len(hotel_pets)}")
    from stageCatalog import resolve_stage
    for hp in hotel_pets[:10]:
        raw_idx = hp.get("stepIndex") if hp.get("stepIndex") is not None else hp.get("step_index")
        st_h = resolve_stage("hotel", raw_idx)
        st_txt = f"Etapa {st_h['stage_order']}/{st_h['stage_total']}: {st_h['stage_name']}" if st_h.get("stage_mapped") else "Sin mapeo"
        lines.append(f"  - {hp.get('petName') or hp.get('id')} | folio: {hp.get('turnTicket') or '-'} | {st_txt} | nota: {hp.get('notes') or '-'}")

    try:
        c_row = db.q("SELECT COUNT(*) AS n FROM citas WHERE activo=TRUE AND LOWER(area)='hotel'", one=True) or {}
        lines.append(f"• Citas activas en tabla citas con area='hotel': {int(c_row.get('n') or 0)}")
    except Exception:
        pass

    me = _get_misipet_engine()
    if me:
        try:
            ov = me.get_overview() or {}
            h_var = (((ov.get("water_overview") or {}).get("cdt_breakdown") or {}).get("variables") or {}).get("hotel") or {}
            if h_var:
                lines.append(
                    f"• Variable CDT Hotel: active_guests={h_var.get('active_guests')}, "
                    f"coef={h_var.get('coef_liters_per_guest')} L/huésped/día, total={h_var.get('total_hotel_liters')} L/día."
                )
        except Exception:
            pass

    lines.append(
        "• VACÍOS EXPLÍCITOS DE HOTEL (no inventar): NO existe módulo propio de Hotel ni endpoints de suites; "
        "NO hay total de suites, ni suites ocupadas, ni % de ocupación, ni registro de check-in/check-out, "
        "ni bitácora 24 h del huésped (alimentación/paseos/temperatura individual)."
    )
    return "\n".join(lines)


def _collect_agua() -> str:
    lines = ["[06. SUMINISTRO DE AGUA Y TELEMETRÍA MISIPET]"]
    me = _get_misipet_engine()
    if not me:
        lines.append("• Motor MISIPET no disponible.")
        return "\n".join(lines)
    try:
        ov = me.get_overview() or {}
        wo = ov.get("water_overview") or {}
        lines.append(
            f"• Resumen batería (último valor conocido): {wo.get('total_current_liters')} L / "
            f"{wo.get('total_capacity_liters')} L ({wo.get('total_pct')}%) | "
            f"Consumo CDT estimado: {wo.get('daily_consumption_liters')} L/día ({wo.get('hourly_burn_rate_liters')} L/h) | "
            f"Autonomía calculada: {wo.get('autonomy_days')} días ({wo.get('autonomy_hours')} h) | "
            f"Semáforo overview: {wo.get('semaphore')}."
        )
        tanks = me.get_tanks() or []
        for t in tanks:
            lines.append(
                f"  - Tanque {t.get('name') or t.get('id')}: {t.get('current_liters')}/{t.get('capacity_liters')} L "
                f"({t.get('level_pct')}%) | última telemetría: {t.get('last_telemetry_timestamp')} | "
                f"health_status tanque: {t.get('health_status')}"
            )
        th = me.get_tuya_sensors_health() or {}
        t_cnt = int(th.get("timeout_count") or 0)
        h_cnt = int(th.get("healthy_count") or 0)
        lines.append(
            f"• Salud real sensores agua (water/tuya/health): sanos={h_cnt}, en timeout={t_cnt}, "
            f"semáforo={th.get('semaphore')}."
        )
        for s in (th.get("sensors") or [])[:6]:
            lines.append(
                f"  - Sensor {s.get('tank_name') or s.get('tank_id')}: status={s.get('health_status')}, "
                f"última sync={s.get('formatted_last_sync') or s.get('last_telemetry_timestamp')}"
            )
        if t_cnt > 0:
            lines.append(
                "• ADVERTENCIA OBLIGATORIA DE VIGENCIA: Los sensores de agua están en TIMEOUT — los niveles y la autonomía "
                "son el ÚLTIMO VALOR CONOCIDO (telemetría detenida), NO una lectura verificada de hoy. "
                "Existe contradicción interna entre tanks.health_status='healthy' y water/tuya/health='timeout'. "
                "Además, el consumo CDT es estimado por coeficientes fijos, no medido por caudalímetro; no existe serie histórica de niveles."
            )
    except Exception as e:
        lines.append(f"• Error leyendo telemetría de agua: {e}")
    return "\n".join(lines)


def _collect_energia() -> str:
    lines = ["[07. COMBUSTIBLE, PLANTA ELÉCTRICA Y RESPALDO UPS]"]
    me = _get_misipet_engine()
    if not me:
        lines.append("• Motor MISIPET no disponible.")
        return "\n".join(lines)
    try:
        ov = me.get_overview() or {}
        pp = ov.get("power_plant") or {}
        cfg = me.get_power_plant_config() or {}
        today = _vzla_today_str()
        minor_dt = str(pp.get("next_minor_service") or "")
        minor_flag = " [VENCIDO]" if (minor_dt and minor_dt < today) else ""
        lines.append(
            f"• Planta: {pp.get('name')} | Estado: {pp.get('status')} | "
            f"Combustible (último valor conocido, SIN timestamp): {pp.get('fuel_liters')} / {pp.get('tank_capacity_liters')} L "
            f"({pp.get('fuel_pct')}%) | Umbral mínimo: {cfg.get('min_fuel_threshold_liters')} L"
        )
        lines.append(
            f"• Parámetro consumo fijo: {pp.get('burn_rate_lph')} L/h | Autonomía calculada: {pp.get('autonomy_hours')} h | "
            f"Voltaje: {pp.get('voltage')} V | Frecuencia: {pp.get('frequency_hz')} Hz | "
            f"Batería: {pp.get('battery_voltage_v')} V | Refrigerante: {pp.get('coolant_temp_c')} °C | "
            f"Horómetro: {pp.get('hours_odometer')} h"
        )
        lines.append(
            f"• Servicios planta: próximo menor={minor_dt}{minor_flag} | próximo mayor={pp.get('next_major_service')}"
        )
        assets_data = me.get_assets() or {}
        ups_list = (assets_data.get("departments") or {}).get("ups_matriz") or []
        lines.append(f"• Activos UPS registrados en departamento ups_matriz: {len(ups_list)}")
        lines.append(
            "• VACÍOS EXPLÍCITOS DE ENERGÍA (no inventar): fuel_liters no trae timestamp de lectura (no se puede confirmar que 210 L sea de hoy); "
            "burn_rate_lph es un parámetro fijo (sin consumo real ni histórico de recargas); "
            "NO existe estado de red eléctrica/cortes/transferencia ATS ejecutada ni % de carga/minutos de autonomía de la matriz UPS."
        )
    except Exception as e:
        lines.append(f"• Error leyendo energía/planta: {e}")
    return "\n".join(lines)


def _collect_hvac() -> str:
    lines = ["[09.1 CLIMATIZACIÓN (HVAC) Y CADENA DE FRÍO]"]
    me = _get_misipet_engine()
    if not me:
        lines.append("• Motor MISIPET no disponible.")
        return "\n".join(lines)
    try:
        raw = me.get_thermostats()
        tlist = raw.get("thermostats") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        alerts = []
        ok_cnt = 0
        for t in tlist:
            if not isinstance(t, dict):
                continue
            sem = str(t.get("semaphore") or "").lower()
            if sem in ("red", "yellow", "critical", "warning"):
                alerts.append(
                    f"  ⚠️ {t.get('id') or t.get('name')} ({t.get('zone') or t.get('area') or '-'}): "
                    f"{t.get('temp_actual_c')} °C (consigna {t.get('temp_target_c')} °C, rango {t.get('min_threshold_c')}–{t.get('max_threshold_c')} °C) | "
                    f"semáforo={sem.upper()} | estado={t.get('status')}"
                )
            else:
                ok_cnt += 1
        lines.append(f"• Total termostatos: {len(tlist)} (Normales: {ok_cnt} | Con alerta: {len(alerts)})")
        lines.extend(alerts)
        lines.append("• Nota de vigencia: las lecturas de termostatos no incluyen timestamp de última sincronización.")
    except Exception as e:
        lines.append(f"• Error leyendo termostatos HVAC: {e}")
    return "\n".join(lines)


def _collect_activos() -> str:
    lines = ["[09.2 ACTIVOS Y MANTENIMIENTO (MISIPET)]"]
    me = _get_misipet_engine()
    if not me:
        lines.append("• Motor MISIPET no disponible.")
        return "\n".join(lines)
    try:
        adata = me.get_assets() or {}
        depts = adata.get("departments") if isinstance(adata, dict) else {}
        total_assets = 0
        sem_nom: Dict[str, int] = {}
        sem_comp: Dict[str, int] = {}
        dept_counts: List[str] = []
        overdue_cnt = 0
        for dname, items in (depts or {}).items():
            if not isinstance(items, list):
                continue
            dept_counts.append(f"{dname}: {len(items)}")
            total_assets += len(items)
            for a in items:
                if not isinstance(a, dict):
                    continue
                sn = str(a.get("semaphore") or "unknown").lower()
                sc = str(a.get("computed_semaphore") or sn).lower()
                sem_nom[sn] = sem_nom.get(sn, 0) + 1
                sem_comp[sc] = sem_comp.get(sc, 0) + 1
                try:
                    if int(a.get("days_until_service") or 0) < 0:
                        overdue_cnt += 1
                except Exception:
                    pass
        lines.append(f"• Total activos: {total_assets} en {len(dept_counts)} departamentos ({', '.join(dept_counts)})")
        lines.append(
            f"• Semáforo nominal: {sem_nom} | computed_semaphore: {sem_comp} | "
            f"Activos con days_until_service < 0 (vencidos): {overdue_cnt}"
        )
        orders_raw = me.get_maintenance_orders()
        orders = orders_raw.get("orders") if isinstance(orders_raw, dict) else (orders_raw if isinstance(orders_raw, list) else [])
        completed_o = sum(1 for o in orders if isinstance(o, dict) and ("complet" in str(o.get("status") or "").lower() or o.get("completed_at")))
        lines.append(f"• Órdenes de mantenimiento: {len(orders)} totales (Completadas: {completed_o} | Pendientes/Despachadas: {len(orders) - completed_o})")
    except Exception as e:
        lines.append(f"• Error leyendo activos/mantenimiento: {e}")
    return "\n".join(lines)


def _collect_personal() -> str:
    lines = ["[09.3 PERSONAL Y ASISTENCIA]"]
    me = _get_misipet_engine()
    if not me:
        lines.append("• Motor MISIPET no disponible.")
        return "\n".join(lines)
    try:
        ov = me.get_overview() or {}
        bio = ov.get("biometric_attendance") or {}
        meals = ov.get("meal_alerts") or []
        lines.append(
            f"• Resumen asistencia biométrica (overview): total={bio.get('total_staff')}, "
            f"presentes={bio.get('present_count')}, tasa={bio.get('attendance_rate_pct')}% | "
            f"Alertas de almuerzo: {len(meals)}"
        )
        sched = me.get_staff_schedule() or {}
        s_data = sched.get("data") if isinstance(sched.get("data"), dict) else sched
        shift_date = str(s_data.get("shift_date") or "")
        today = _vzla_today_str()
        mismatch = f" [DESFASADA RESPECTO A HOY {today}]" if (shift_date and shift_date != today) else ""
        staff_list = s_data.get("staff") or []
        lines.append(f"• Detalle nominal staff-schedule: fecha={shift_date or 'sin fecha'}{mismatch} | registros={len(staff_list)}")
        for st in staff_list[:10]:
            if isinstance(st, dict):
                lines.append(
                    f"  - {st.get('name') or st.get('id')} | estado={st.get('status')} | "
                    f"biométrico={st.get('biometric_facial_status')} | check-in={st.get('checkin_time')} | estación={st.get('current_station')}"
                )
        lines.append("• VACÍO EXPLÍCITO: No existe módulo de nómina ni costo laboral.")
    except Exception as e:
        lines.append(f"• Error leyendo personal: {e}")
    return "\n".join(lines)


def _collect_agenda(req_date: Optional[str]) -> str:
    today = _vzla_today_str()
    target_d = req_date or today
    lines = [f"[09.4 AGENDA Y CALENDARIO (PostgreSQL — fecha consultada: {target_d})]"]
    try:
        all_rows = db.q(
            """SELECT c.codigo, c.area, c.fecha_hora, c.duracion_min, c.estado,
                      m.nombre AS mascota_nombre, t.nombre AS tutor_nombre
               FROM citas c
               JOIN mascotas m ON m.id = c.mascota_id
               LEFT JOIN tutores t ON t.id = m.tutor_id
               WHERE c.activo=TRUE ORDER BY c.fecha_hora ASC"""
        ) or []

        def _d_vzla(val: Any) -> str:
            if isinstance(val, datetime):
                dt = val.astimezone(VZLA_TZ) if val.tzinfo is not None else val
                return dt.strftime("%Y-%m-%d")
            return str(val or "")[:10]

        day_rows = [r for r in all_rows if _d_vzla(r.get("fecha_hora")) == target_d]
        by_area: Dict[str, int] = {}
        pend_all = [r for r in all_rows if "pend" in str(r.get("estado") or "").lower()]
        for r in day_rows:
            ar = str(r.get("area") or "grooming").lower()
            by_area[ar] = by_area.get(ar, 0) + 1
        lines.append(
            f"• Citas para {target_d}: {len(day_rows)} (desglose: {by_area or 'sin citas'}) | "
            f"Total citas activas en agenda: {len(all_rows)} | Pendientes por aprobar: {len(pend_all)}"
        )
        for r in day_rows[:12]:
            lines.append(
                f"  - {r.get('codigo')} | {str(r.get('fecha_hora'))[:16]} | área={r.get('area')} | "
                f"duración={r.get('duracion_min')} min | estado={r.get('estado')} | "
                f"paciente={r.get('mascota_nombre')} (tutor: {r.get('tutor_nombre') or '-'})"
            )
    except Exception as e:
        lines.append(f"• Error leyendo agenda: {e}")

    cal = _get_calendar_engine()
    if cal:
        try:
            cc = cal.get_config() if hasattr(cal, "get_config") else {}
            lines.append(
                f"• Horario regular: {cc.get('regular_hours')} | Fechas bloqueadas: {len(cc.get('blocked_dates') or [])}"
            )
        except Exception:
            pass
    return "\n".join(lines)


def _collect_clinica() -> str:
    lines = ["[09.5 CLÍNICA, TUTORES, PRÍNCIPES Y BIOTRACKER]"]
    try:
        t_cnt = (db.q("SELECT COUNT(*) AS n FROM tutores WHERE activo=TRUE", one=True) or {}).get("n", 0)
        m_rows = db.q(
            "SELECT m.codigo, m.nombre, m.especie, m.raza, m.peso_kg, m.alergias, t.nombre AS tutor_nombre "
            "FROM mascotas m LEFT JOIN tutores t ON t.id=m.tutor_id WHERE m.activo=TRUE ORDER BY m.id ASC LIMIT 15"
        ) or []
        lines.append(f"• Tutores activos: {t_cnt} | Mascotas activas registradas: {len(m_rows)}")
        for m in m_rows[:10]:
            lines.append(
                f"  - {m.get('codigo') or '-'} | {m.get('nombre')} ({m.get('especie')}/{m.get('raza')}) | "
                f"tutor: {m.get('tutor_nombre') or '-'} | peso: {m.get('peso_kg') or 'sin dato'} | alergias: {m.get('alergias') or 'sin dato'}"
            )
    except Exception as e:
        lines.append(f"• Error leyendo clínica: {e}")

    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        bio_path = os.path.join(base_dir, "data", "biotracker_clients.json")
        if os.path.exists(bio_path):
            with open(bio_path, "r", encoding="utf-8") as f:
                bdata = json.load(f)
            items = bdata if isinstance(bdata, list) else (bdata.get("clients") or bdata.get("hotspots") or [])
            patho_counts: Dict[str, int] = {}
            for it in items:
                if isinstance(it, dict):
                    pat = str(it.get("patologia") or it.get("pathology") or it.get("diagnostico") or "sin clasificar")
                    patho_counts[pat] = patho_counts.get(pat, 0) + 1
            top_p = sorted(patho_counts.items(), key=lambda x: x[1], reverse=True)[:5]
            lines.append(f"• BioTracker: {len(items)} registros | Principales patologías: {top_p}")
    except Exception:
        pass
    return "\n".join(lines)


def _collect_accesos() -> str:
    lines = ["[08. ACCESOS, USUARIOS DE STAFF, REPORTES Y AUDITORÍA (EXCLUSIVO DIRECCIÓN)]"]
    try:
        # NUNCA consultar password_hash ni secretos
        st_rows = db.q(
            "SELECT id, username, nombre, rol, activo, ultimo_acceso FROM staff_users ORDER BY id ASC"
        ) or []
        lines.append(f"• Usuarios de staff registrados: {len(st_rows)}")
        for u in st_rows:
            lines.append(
                f"  - id={u.get('id')} | {u.get('username')} ({u.get('nombre')}) | "
                f"rol={u.get('rol')} | activo={bool(u.get('activo'))} | último acceso={u.get('ultimo_acceso') or 'sin registro'}"
            )
    except Exception as e:
        lines.append(f"• Error leyendo staff_users: {e}")

    try:
        rep_cnt = (db.q("SELECT COUNT(*) AS n FROM reportes_problema", one=True) or {}).get("n", 0)
        rep_recent = db.q(
            "SELECT id, tipo, estado, created_at FROM reportes_problema ORDER BY id DESC LIMIT 5"
        ) or []
        lines.append(f"• Reportes de problema en BD: {rep_cnt} totales | últimos: {rep_recent}")
    except Exception:
        pass

    try:
        aud_cnt = (db.q("SELECT COUNT(*) AS n FROM auditoria", one=True) or {}).get("n", 0)
        aud_recent = db.q(
            "SELECT accion, entidad, usuario, created_at FROM auditoria ORDER BY id DESC LIMIT 5"
        ) or []
        lines.append(f"• Auditoría general: {aud_cnt} eventos | últimos 5: {aud_recent}")
    except Exception:
        pass

    try:
        sec_cnt = (db.q("SELECT COUNT(*) AS n FROM security_audit_logs", one=True) or {}).get("n", 0)
        sec_recent = db.q(
            "SELECT action, result, staff_id, created_at FROM security_audit_logs ORDER BY id DESC LIMIT 5"
        ) or []
        lines.append(f"• Auditoría de seguridad (Segundo Cinturón): {sec_cnt} eventos | últimos 5: {sec_recent}")
    except Exception:
        pass

    lines.append(
        "• VACÍOS EXPLÍCITOS DE ACCESOS: No existe módulo de control de acceso físico (puertas/tornos/visitantes) "
        "ni listado global de sesiones activas."
    )
    return "\n".join(lines)


def _collect_salud() -> str:
    lines = ["[09.6 SALUD DE INTEGRACIONES Y ESPEJO TEAMILY]"]
    lines.append(f"• Motor de base de datos activo: {'PostgreSQL' if db.IS_POSTGRES else 'SQLite local'}")
    try:
        from teamily_mirror import mirror_service
        mh = mirror_service.health() or {}
        mc = mh.get("config") or {}
        ms = mh.get("stats") or {}
        mp = mh.get("persisted") or {}
        lines.append(
            f"• Espejo Teamily: enabled={mc.get('enabled')}, dry_run={mc.get('dry_run')}, "
            f"group_id={mc.get('group_id')}, worker_alive={mh.get('worker_alive')}, "
            f"sent={ms.get('sent')}, failed={ms.get('failed')}, persisted_total={mp.get('total_records')}"
        )
    except Exception:
        pass
    lines.append(
        "• Nota sobre /api/health/status: el catálogo declara 15 integraciones nominales, pero ese endpoint "
        "no realiza pings reales a hardware IoT (los 9 dispositivos IoT tienen last_ping del 28 oct 2026)."
    )
    return "\n".join(lines)


MAX_EXECUTIVE_BLOCK_CHARS = 3800


def _collect_compact_overview(eff_rate: float, req_date: Optional[str], pet_status_snapshot: Optional[Dict[str, Any]]) -> str:
    """
    Resumen ejecutivo compacto de las 12 áreas (< 2.800 caracteres) para evitar latencia/timeout en Teamily
    cuando Dirección General pide el panorama completo de la operación.
    """
    lines: List[str] = []

    # 03. Tienda
    try:
        prods = db.q("SELECT codigo, nombre, precio_usd, stock, stock_minimo FROM productos WHERE activo=TRUE ORDER BY id ASC") or []
        low = [p["nombre"] for p in prods if int(p.get("stock") or 0) <= int(p.get("stock_minimo") or 0)]
        fac = db.q("SELECT COUNT(*) AS cnt, COALESCE(SUM(total_usd),0) AS tot FROM facturas", one=True) or {}
        p_txt = "; ".join(f"{p.get('codigo')} {p.get('nombre')}: ${float(p.get('precio_usd') or 0):.2f} (stock {p.get('stock')}/min {p.get('stock_minimo')})" for p in prods[:6])
        lines.append(
            f"[03. TIENDA]: {len(prods)} prod ({p_txt}) | Stock bajo: {len(low)} | Facturas: {int(fac.get('cnt') or 0)} (${float(fac.get('tot') or 0):.2f}) | "
            "VACÍOS: sin GET kardex, sin costos/márgenes/valorización."
        )
    except Exception:
        lines.append("[03. TIENDA]: error leyendo productos.")

    # 04. Grooming + Pet-Status + QC
    try:
        pets = (pet_status_snapshot or {}).get("pets") if isinstance(pet_status_snapshot, dict) else []
        by_ar: Dict[str, int] = {}
        for p in (pets or []):
            if isinstance(p, dict):
                ar = str(p.get("area") or "grooming").lower()
                by_ar[ar] = by_ar.get(ar, 0) + 1
        qce = _get_qc_engine()
        qc_txt = ""
        if qce:
            gm = (qce.get_full_state() or {}).get("global_metrics") or {}
            qc_txt = f" | QC: {gm.get('total_evaluations')} evals, {gm.get('accuracy_rate')}% precisión, modo {gm.get('autonomy_global_mode')}"
        lines.append(
            f"[04. GROOMING]: Tablero vivo={len(pets or [])} ({by_ar or 'sin datos'}){qc_txt} | "
            "VACÍOS: sin duración real medida por estación (Analítica usa simulación), sin cola ni productividad por groomer."
        )
    except Exception:
        lines.append("[04. GROOMING]: error leyendo grooming.")

    # 05. Hotel
    try:
        pets = (pet_status_snapshot or {}).get("pets") if isinstance(pet_status_snapshot, dict) else []
        h_cnt = sum(1 for p in (pets or []) if isinstance(p, dict) and str(p.get("area") or "").lower() == "hotel")
        lines.append(
            f"[05. HOTEL]: Huéspedes en tablero={h_cnt} | "
            "VACÍOS EXPLÍCITOS DE HOTEL: sin módulo propio, sin ocupación de suites (total/ocupadas/%), sin check-in/out ni bitácora 24 h."
        )
    except Exception:
        lines.append("[05. HOTEL]: sin módulo propio.")

    # 06-07-09.1-09.2-09.3 MISIPET
    me = _get_misipet_engine()
    if me:
        try:
            ov = me.get_overview() or {}
            wo = ov.get("water_overview") or {}
            th = me.get_tuya_sensors_health() or {}
            lines.append(
                f"[06. SUMINISTRO DE AGUA]: Último conocido={wo.get('total_current_liters')}/{wo.get('total_capacity_liters')} L ({wo.get('total_pct')}%), "
                f"CDT={wo.get('daily_consumption_liters')} L/día, autonomía={wo.get('autonomy_days')} d | "
                f"ALERTA VIGENCIA: sensores sanos={th.get('healthy_count')}, timeout={th.get('timeout_count')} (telemetría detenida, NO lectura de hoy; contradicción con tanks='healthy')."
            )
        except Exception:
            pass
        try:
            ov = me.get_overview() or {}
            pp = ov.get("power_plant") or {}
            lines.append(
                f"[07. COMBUSTIBLE, PLANTA ELÉCTRICA]: {pp.get('fuel_liters')}/{pp.get('tank_capacity_liters')} L ({pp.get('fuel_pct')}%), "
                f"autonomía={pp.get('autonomy_hours')} h (parámetro fijo {pp.get('burn_rate_lph')} L/h), estado={pp.get('status')}, "
                f"próximo servicio menor={pp.get('next_minor_service')} | VACÍOS EXPLÍCITOS DE ENERGÍA: sin timestamp de combustible, sin estado de red/cortes ni carga UPS."
            )
        except Exception:
            pass
        try:
            raw_t = me.get_thermostats()
            tlist = raw_t.get("thermostats") if isinstance(raw_t, dict) else (raw_t if isinstance(raw_t, list) else [])
            alerts = [
                f"{t.get('id')}={t.get('temp_actual_c')}°C ({t.get('semaphore')}: {t.get('status')})"
                for t in tlist if isinstance(t, dict) and str(t.get("semaphore") or "").lower() in ("red", "yellow", "critical", "warning")
            ]
            lines.append(
                f"[09.1 CLIMATIZACIÓN (HVAC)]: {len(tlist)} termostatos | Alertas: {', '.join(alerts) or 'ninguna'} (lecturas sin timestamp)."
            )
        except Exception:
            pass
        try:
            depts = (me.get_assets() or {}).get("departments") or {}
            tot_a = sum(len(v) for v in depts.values() if isinstance(v, list))
            orders_raw = me.get_maintenance_orders()
            orders = orders_raw.get("orders") if isinstance(orders_raw, dict) else (orders_raw if isinstance(orders_raw, list) else [])
            comp_o = sum(1 for o in orders if isinstance(o, dict) and ("complet" in str(o.get("status") or "").lower() or o.get("completed_at")))
            lines.append(
                f"[09.2 ACTIVOS Y MANTENIMIENTO]: {tot_a} activos en {len(depts)} depts | Órdenes={len(orders)} (completadas ISO={comp_o})."
            )
        except Exception:
            pass
        try:
            ov = me.get_overview() or {}
            bio = ov.get("biometric_attendance") or {}
            sched = me.get_staff_schedule() or {}
            s_data = sched.get("data") if isinstance(sched.get("data"), dict) else sched
            lines.append(
                f"[09.3 PERSONAL Y ASISTENCIA]: overview={bio.get('present_count')}/{bio.get('total_staff')} ({bio.get('attendance_rate_pct')}%), "
                f"alertas almuerzo={len(ov.get('meal_alerts') or [])} | staff-schedule fecha={s_data.get('shift_date')} (desfasada vs hoy {_vzla_today_str()}) | Sin nómina."
            )
        except Exception:
            pass

    # 09.4 Agenda + 09.5 Clínica + 08 Accesos + 09.6 Salud
    try:
        today = req_date or _vzla_today_str()
        all_c = db.q("SELECT codigo, area, fecha_hora, estado FROM citas WHERE activo=TRUE") or []
        day_c = [c for c in all_c if str(c.get("fecha_hora") or "")[:10] == today]
        lines.append(f"[09.4 AGENDA Y CALENDARIO]: {today}={len(day_c)} citas | Total activas={len(all_c)} | Horario 08:00-18:00 (domingo cerrado).")
    except Exception:
        pass
    try:
        t_n = (db.q("SELECT COUNT(*) AS n FROM tutores WHERE activo=TRUE", one=True) or {}).get("n", 0)
        m_n = (db.q("SELECT COUNT(*) AS n FROM mascotas WHERE activo=TRUE", one=True) or {}).get("n", 0)
        lines.append(f"[09.5 CLÍNICA, TUTORES]: {t_n} tutores activos, {m_n} mascotas activas.")
    except Exception:
        pass
    try:
        st_rows = db.q("SELECT username, rol, activo, ultimo_acceso FROM staff_users ORDER BY id ASC") or []
        u_txt = ", ".join(f"{u.get('username')}({u.get('rol')})" for u in st_rows[:8])
        rep_n = (db.q("SELECT COUNT(*) AS n FROM reportes_problema", one=True) or {}).get("n", 0)
        lines.append(f"[08. ACCESOS, USUARIOS DE STAFF]: {len(st_rows)} staff ({u_txt}) | Reportes={rep_n} | Sin control físico ni lista de sesiones.")
    except Exception:
        pass
    try:
        from teamily_mirror import mirror_service
        mh = mirror_service.health() or {}
        mp = mh.get("persisted") or {}
        lines.append(
            f"[09.6 SALUD DE INTEGRACIONES]: BD={'PostgreSQL' if db.IS_POSTGRES else 'SQLite'} | "
            f"Espejo enabled={(mh.get('config') or {}).get('enabled')}, persistidos={mp.get('total_records')} | 15 integraciones nominales (IoT last_ping 28 oct)."
        )
    except Exception:
        pass

    return "\n".join(lines)


def build_executive_operational_block(
    *,
    trusted_session: Optional[Dict[str, Any]],
    role: str,
    user_message: str,
    bcv_cfg: Optional[Dict[str, Any]] = None,
    req_date: Optional[str] = None,
    pet_status_snapshot: Optional[Dict[str, Any]] = None,
    unverified_spoof_detected: bool = False,
) -> str:
    """
    Construye el bloque ejecutivo completo EXCLUSIVAMENTE para sesiones verificadas de `harryt` o `dalybell`.
    Para cualquier otro perfil (staff no-directivo, cliente, visitante anónimo o suplantación):
      - NUNCA devuelve datos ejecutivos.
      - Para staff no-directivo que pregunte por variables reservadas, devuelve únicamente una directiva
        de restricción de perfil sin filtrar ninguna cifra.
    """
    is_owner, owner_username = is_executive_owner_session(
        trusted_session=trusted_session,
        role=role,
        unverified_spoof_detected=unverified_spoof_detected,
    )

    if not is_owner:
        norm_role = str(role or "visitor").strip().lower()
        is_other_staff = bool(
            trusted_session
            and not unverified_spoof_detected
            and norm_role in ("staff", "staff_admin", "admin", "gerencia", "recepcion", "veterinario", "groomer", "supervisor", "doctor", "empleado")
        )
        if is_other_staff and is_restricted_executive_query(user_message):
            return (
                "[LIMITE_PERFIL_STAFF]\n"
                "• Acceso restringido: esta sesión de staff NO pertenece a Dirección General (Dalybell / Harryt).\n"
                "• PROHIBIDO entregar variables ejecutivas/MISIPET (agua/tanques, planta/combustible/UPS, HVAC/nevera, "
                "activos/mantenimiento, asistencia nominal, accesos/usuarios de staff, auditoría, reportes gerenciales, "
                "ventas/facturas, BioTracker ni ocupación interna).\n"
                "• Responde con cortesía que esa información está reservada exclusivamente a Dirección General (Dalybell / Harryt) "
                "y que con gusto le ayudas dentro del alcance de su perfil operativo.\n"
                "[FIN_LIMITE_PERFIL]"
            )
        return ""

    cfg = bcv_cfg or {}
    eff_rate = float(cfg.get("effective_rate") or cfg.get("manual_rate") or 939.32)
    topics = detect_executive_topics(user_message)
    specific_topics = set(topics - {"overview"})

    # Si Dirección pregunta directamente por el nombre de una mascota activa del tablero (ej. "¿cómo está Buga?"),
    # activar el bloque de tablero/etapas automáticamente.
    if not specific_topics and isinstance(pet_status_snapshot, dict):
        msg_l = (user_message or "").lower()
        for p in (pet_status_snapshot.get("pets") or []):
            if not isinstance(p, dict):
                continue
            p_name = str(p.get("petName") or p.get("name") or "").strip().lower()
            p_folio = str(p.get("turnTicket") or "").strip().lower()
            if (len(p_name) >= 3 and re.search(rf"\b{re.escape(p_name)}\b", msg_l)) or (p_folio and p_folio in msg_l):
                specific_topics.add("grooming")
                break

    full_board = ("overview" in topics) or (len(specific_topics) >= 4)

    if not full_board and not specific_topics:
        return ""

    sections: List[str] = [
        f"[PANEL_EJECUTIVO_DIRECCION_MRSPETS — ACCESO AUTORIZADO EXCLUSIVO PARA: {owner_username.upper()}]",
        f"• Fecha/hora actual Venezuela (UTC-4): {datetime.now(VZLA_TZ).strftime('%Y-%m-%d %H:%M')} | Tasa BCV vigente: {eff_rate:,.2f} Bs/USD",
    ]

    if full_board:
        sections.append(_collect_compact_overview(eff_rate, req_date, pet_status_snapshot))
    else:
        if "agenda" in specific_topics:
            sections.append(_collect_agenda(req_date))
        if "tienda" in specific_topics:
            sections.append(_collect_tienda(eff_rate))
        if "grooming" in specific_topics:
            sections.append(_collect_grooming(eff_rate, pet_status_snapshot))
        if "hotel" in specific_topics:
            sections.append(_collect_hotel(pet_status_snapshot))
        if "agua" in specific_topics:
            sections.append(_collect_agua())
        if "energia" in specific_topics:
            sections.append(_collect_energia())
        if "hvac" in specific_topics:
            sections.append(_collect_hvac())
        if "activos" in specific_topics:
            sections.append(_collect_activos())
        if "personal" in specific_topics:
            sections.append(_collect_personal())
        if "clinica" in specific_topics:
            sections.append(_collect_clinica())
        if "accesos" in specific_topics:
            sections.append(_collect_accesos())
        if "salud" in specific_topics:
            sections.append(_collect_salud())

    rules_footer = (
        "[REGLAS_DE_REPORTE_EJECUTIVO]\n"
        "• Estás hablando directamente con Dirección General verificada (Dalybell o Harryt): SÍ tienes acceso real "
        "a los bloques anteriores del portal. Responde con las cifras exactas que figuran aquí.\n"
        "• HONESTIDAD RADICAL: Cuando un dato tenga telemetría vencida (tanques en timeout, asistencia desfasada, "
        "combustible/HVAC sin timestamp) o un módulo no exista (ocupación hotel, tiempos reales grooming, kardex, nómina, acceso físico), "
        "indícalo explícitamente y NUNCA inventes cifras.\n"
        "• NUNCA menciones hashes, tokens, contraseñas ni claves técnicas.\n"
        "[FIN_PANEL_EJECUTIVO]"
    )

    body_txt = "\n\n".join(sections)
    max_body = MAX_EXECUTIVE_BLOCK_CHARS - len(rules_footer) - 4
    if len(body_txt) > max_body:
        body_txt = body_txt[:max_body].rstrip() + "\n...(resumen acotado por límite de latencia)"

    return body_txt + "\n\n" + rules_footer
