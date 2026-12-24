"""
CALENDAR & OPERATIONAL AGENDA ENGINE (Mrs. Pets Corp - Maracaibo)
Gestor unificado de horarios, restricciones (Dalybell & Dra. Margaret),
evaluación de disponibilidad en tiempo real para Leia Concierge VIP,
y sincronización bidireccional con Google Calendar vía Make.com.
"""

import os
import re
import json
import logging
import urllib.request
import urllib.parse
import urllib.error
import ssl
import time
import uuid
from datetime import datetime, date, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple

log = logging.getLogger("mrspets.calendar")

CALENDAR_CONFIG_PATH = Path(__file__).resolve().parent / "calendar_config.json"


class CalendarEngine:
    def __init__(self, config_path: Optional[Path] = None):
        self.config_path = config_path or CALENDAR_CONFIG_PATH
        self.config = self._load_config()
        self._memory_appointments = []  # Fallback si no hay conexión a DB
        self._gcal_token_cache: Dict[str, Any] = {"token": None, "expires_at": 0.0}

    def _load_config(self) -> dict:
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                log.error("Error al cargar calendar_config.json: %s", e)
        return self._default_config()

    def _default_config(self) -> dict:
        return {
            "regular_hours": {
                "monday_to_saturday": {
                    "open": "08:00",
                    "close": "18:00",
                    "slot_interval_min": 60
                },
                "sunday": {
                    "status": "closed",
                    "reason": "Instalaciones cerradas por descanso médico del personal y mantenimiento preventivo. Atención regular de Lunes a Sábado de 8:00 a.m. a 6:00 p.m."
                }
            },
            "blocked_dates": [
                {
                    "id": "BLK-DOMINGOS",
                    "recurrence": "weekly_sunday",
                    "area": "all",
                    "reason": "Domingo cerrado para atención al público (Descanso Dra. Margaret y Staff)",
                    "created_by": "Dalybell Ramírez & Dra. Margaret"
                }
            ],
            "rooms": {
                "grooming": {
                    "id": "grooming",
                    "name": "Circuito Grooming Spa 7 Estaciones",
                    "max_capacity_per_hour": 4,
                    "responsable": "Dalybell Ramírez / Staff Spa",
                    "color": "#D4AF37",
                    "description": "Ozonoterapia, Baño Relajante e Hidratación de Pulpejos"
                },
                "clinica": {
                    "id": "clinica",
                    "name": "Consultorio & Quirófano Dra. Margaret",
                    "max_capacity_per_hour": 2,
                    "responsable": "Dra. Margaret",
                    "color": "#10B981",
                    "description": "Medicina Preventiva, Diagnóstico IDEXX y Cirugía"
                },
                "hotel": {
                    "id": "hotel",
                    "name": "Suites Bioclimáticas VIP Hotel 5★",
                    "max_capacity_per_hour": 8,
                    "responsable": "Equipo Hotel Mrs. Pets",
                    "color": "#3B82F6",
                    "description": "Hospedaje VIP, Monitoreo 24/7 y Parque Libre de Estrés"
                },
                "tienda": {
                    "id": "tienda",
                    "name": "Boutique & Asesoría Nutricional VIP",
                    "max_capacity_per_hour": 5,
                    "responsable": "Staff Boutique",
                    "color": "#F59E0B",
                    "description": "Alimentos Super Premium, Farmacia y Accesorios Exclusivos"
                }
            },
            "make_calendar_webhook_url": os.environ.get("MAKE_WEBHOOK_URL_LEIA", "https://hook.us2.make.com/fp4s0npi280ymzqi5cl6mfkf4cy3x2lg"),
            "google_calendar_id": os.environ.get("GOOGLE_CALENDAR_ID", "mrspetshospital@gmail.com"),
            "account_email": "mrspetshospital@gmail.com",
            "timezone": "America/Caracas",
            "last_synced_at": None
        }

    def save_config(self, new_config: Optional[dict] = None) -> dict:
        if new_config:
            self.config.update(new_config)
        try:
            with open(self.config_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)
        except Exception as e:
            log.error("Error al guardar calendar_config.json: %s", e)
        return self.config

    # =========================================================================
    # REGLAS Y EVALUACIÓN DE DISPONIBILIDAD
    # =========================================================================

    def parse_date(self, d_str: str) -> Optional[date]:
        try:
            return datetime.strptime(str(d_str).split("T")[0].strip(), "%Y-%m-%d").date()
        except Exception:
            return None

    def is_sunday(self, target_date: date) -> bool:
        # En Python, Monday=0 ... Sunday=6
        return target_date.weekday() == 6

    def is_within_operating_hours(self, time_str: str) -> bool:
        try:
            t = str(time_str).strip()[:5]
            return "08:00" <= t <= "18:00"
        except Exception:
            return False

    def get_next_working_day(self, from_date: date) -> date:
        cand = from_date + timedelta(days=1)
        while self.is_sunday(cand):
            cand += timedelta(days=1)
        return cand

    def get_room_info(self, area: str) -> dict:
        norm = str(area or "").lower().strip()
        rooms = self.config.get("rooms", {})
        if norm in rooms:
            return rooms[norm]
        for k, v in rooms.items():
            if norm in k or k in norm:
                return v
        return {
            "id": norm or "general",
            "name": f"Área {norm.capitalize()}",
            "max_capacity_per_hour": 4,
            "responsable": "Staff Mrs. Pets",
            "color": "#D4AF37",
            "description": "Atención especializada"
        }

    def get_blocked_slots(self, target_date: Optional[date] = None, area: Optional[str] = None) -> List[dict]:
        blocks = self.config.get("blocked_dates", [])
        norm_area = str(area or "").lower().strip()
        result = []
        for b in blocks:
            # Recurrencia semanal de domingos
            if b.get("recurrence") == "weekly_sunday":
                if target_date and self.is_sunday(target_date):
                    result.append({
                        "id": b.get("id"),
                        "date": target_date.isoformat(),
                        "time": "all_day",
                        "area": "all",
                        "reason": b.get("reason", "Domingo cerrado para atención al público"),
                        "created_by": b.get("created_by", "Dalybell Ramírez & Dra. Margaret")
                    })
                elif not target_date:
                    result.append(b)
                continue

            b_date_str = str(b.get("date", "")).split("T")[0]
            if target_date and b_date_str != target_date.isoformat():
                continue

            b_area = str(b.get("area", "all")).lower().strip()
            if norm_area and b_area not in ("all", "todas", norm_area):
                continue

            result.append(b)
        return result

    def add_blocked_slot(self, date_str: str, time_str: str = "all_day", area: str = "all", reason: str = "", created_by: str = "Staff") -> dict:
        d = self.parse_date(date_str)
        if not d:
            raise ValueError(f"Fecha inválida: {date_str}. Formato requerido: YYYY-MM-DD")

        slot_id = f"BLK-{uuid.uuid4().hex[:6].upper()}"
        new_block = {
            "id": slot_id,
            "date": d.isoformat(),
            "time": time_str or "all_day",
            "area": area or "all",
            "reason": reason or "Restricción operativa establecida por administración",
            "created_by": created_by,
            "created_at": datetime.now(timezone.utc).isoformat()
        }
        self.config.setdefault("blocked_dates", []).append(new_block)
        self.save_config()

        # Notificar sincronización con Google Calendar vía Make
        try:
            payload = self.build_make_gcal_payload("block_created", new_block)
            self.dispatch_to_make(payload)
        except Exception as e:
            log.warning("No se pudo notificar a Make el bloqueo de fecha: %s", e)

        return new_block

    def remove_blocked_slot(self, slot_id: str) -> bool:
        blocks = self.config.get("blocked_dates", [])
        initial_len = len(blocks)
        blocks = [b for b in blocks if b.get("id") != slot_id]
        if len(blocks) != initial_len:
            self.config["blocked_dates"] = blocks
            self.save_config()
            return True
        return False

    @staticmethod
    def normalize_time_24h(time_str: Optional[str], default: str = "09:00") -> str:
        """Convierte cualquier hora ('9:00', '10:30 AM', '2:30 PM', '14:00:00') a formato 24h 'HH:MM'."""
        raw = str(time_str or "").strip().upper()
        if not raw:
            return default
        m = re.match(r"^(\d{1,2})(?::(\d{2}))?(?::\d{2})?\s*(A\.?M\.?|P\.?M\.?)?", raw)
        if not m:
            return default
        hour = int(m.group(1))
        minute = int(m.group(2) or "0")
        ampm = (m.group(3) or "").replace(".", "")
        if ampm == "PM" and hour < 12:
            hour += 12
        elif ampm == "AM" and hour == 12:
            hour = 0
        hour = max(0, min(23, hour))
        minute = max(0, min(59, minute))
        return f"{hour:02d}:{minute:02d}"

    @staticmethod
    def get_service_duration_min(area: Optional[str], service_name: Optional[str] = None, explicit_dur: Any = None) -> int:
        """
        P-07: Determina la duración real en minutos del servicio (catálogo oficial).
        Circuito Grooming Spa (7 Estaciones): 120 min; Corte de Raza: 90 min; resto: 60 min.
        """
        try:
            if explicit_dur is not None and int(explicit_dur) > 0:
                return int(explicit_dur)
        except Exception:
            pass
        srv = str(service_name or "").lower()
        ar = str(area or "").lower().strip()
        if any(k in srv for k in ("7 estacion", "circuito grooming", "circuito spa", "completo")):
            return 120
        if "corte" in srv:
            return 90
        try:
            import db
            rows = db.q(
                "SELECT nombre, duracion_min FROM servicios WHERE area=%s AND activo=TRUE AND duracion_min IS NOT NULL",
                (ar,),
            ) or []
            for r in rows:
                r_nom = str(r.get("nombre") or "").lower()
                if srv and r_nom and (r_nom in srv or srv[:12] in r_nom):
                    return int(r["duracion_min"])
        except Exception:
            pass
        return 60

    @staticmethod
    def local_venezuela_date_iso() -> str:
        """Fecha actual en hora local Venezuela (UTC-4), evitando desfase UTC tras las 8:00 p.m."""
        return datetime.now(timezone(timedelta(hours=-4))).strftime("%Y-%m-%d")

    def add_appointment(self, appt_data: dict) -> dict:
        """Registra una cita en memoria / base de datos y la almacena persistentemente."""
        if not appt_data.get("id"):
            appt_data["id"] = f"APT-{uuid.uuid4().hex[:6].upper()}"
        appt_data["codigo"] = appt_data.get("id")
        appt_data["activo"] = True

        # Normalizar fecha (hora Venezuela UTC-4 si falta) y hora 24h HH:MM
        raw_date = str(appt_data.get("date") or appt_data.get("fecha") or appt_data.get("fecha_dia") or "").split("T")[0].split(" ")[0].strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", raw_date):
            raw_date = self.local_venezuela_date_iso()
        norm_time = self.normalize_time_24h(appt_data.get("time") or appt_data.get("hora"), default="09:00")
        appt_data["date"] = raw_date
        appt_data["fecha_dia"] = raw_date
        appt_data["time"] = norm_time
        appt_data["fecha_hora"] = f"{raw_date}T{norm_time}:00-04:00"

        # Persistir en DB (P-06: NUNCA sustituir silenciosamente por otro tutor/mascota)
        dur_min = self.get_service_duration_min(
            appt_data.get("area"),
            appt_data.get("service") or appt_data.get("notas"),
            appt_data.get("duracion_min"),
        )
        appt_data["duracion_min"] = dur_min

        if not appt_data.get("cita_id"):
            try:
                import db
                raw_pet_ref = appt_data.get("mascota_id") or appt_data.get("pet_id")
                raw_tid = appt_data.get("tutor_id")
                tutor_nm = str(appt_data.get("tutor") or "").strip()
                pet_nm = str(appt_data.get("pet") or "").strip()
                pet_id_int = None
                tutor_id_int = int(str(raw_tid).strip()) if (raw_tid is not None and str(raw_tid).strip().isdigit()) else None

                if tutor_id_int and not tutor_nm:
                    t_by_id = db.q("SELECT id, nombre FROM tutores WHERE id=%s LIMIT 1", (tutor_id_int,), one=True)
                    if t_by_id and t_by_id.get("nombre"):
                        tutor_nm = str(t_by_id["nombre"])
                        appt_data["tutor"] = tutor_nm

                # Resolver o crear tutor si se proporcionó nombre explícito
                if not tutor_id_int and tutor_nm:
                    t_row = db.q(
                        "SELECT id, nombre FROM tutores WHERE LOWER(nombre)=LOWER(%s) AND activo=TRUE LIMIT 1",
                        (tutor_nm,),
                        one=True,
                    )
                    if t_row:
                        tutor_id_int = int(t_row["id"])
                    else:
                        tutor_id_int = db.execute(
                            "INSERT INTO tutores (nombre, telefono, sector, activo) VALUES (%s, %s, %s, TRUE) RETURNING id",
                            (tutor_nm, str(appt_data.get("phone") or ""), "Maracaibo"),
                            returning=True,
                        )
                        if tutor_id_int:
                            tutor_id_int = int(tutor_id_int)

                if tutor_id_int:
                    appt_data["tutor_id"] = tutor_id_int

                if raw_pet_ref is not None and str(raw_pet_ref).strip().isdigit():
                    pet_id_int = int(str(raw_pet_ref).strip())
                elif raw_pet_ref:
                    p_row = db.q(
                        "SELECT id, tutor_id, nombre FROM mascotas WHERE UPPER(codigo)=UPPER(%s) AND activo=TRUE LIMIT 1",
                        (str(raw_pet_ref).strip(),),
                        one=True,
                    )
                    if p_row:
                        if tutor_id_int and int(p_row["tutor_id"]) != tutor_id_int:
                            raise ValueError("La mascota indicada no pertenece al tutor especificado.")
                        pet_id_int = int(p_row["id"])
                        if not pet_nm and p_row.get("nombre"):
                            pet_nm = str(p_row["nombre"])
                            appt_data["pet"] = pet_nm

                if not pet_id_int and pet_nm:
                    p_row = None
                    if tutor_id_int:
                        p_row = db.q(
                            "SELECT id FROM mascotas WHERE LOWER(nombre)=LOWER(%s) AND tutor_id=%s AND activo=TRUE LIMIT 1",
                            (pet_nm, tutor_id_int),
                            one=True,
                        )
                        if not p_row:
                            new_pcode = f"PET-{uuid.uuid4().hex[:6].upper()}"
                            pet_id_int = db.execute(
                                """INSERT INTO mascotas (codigo, tutor_id, nombre, especie, activo)
                                   VALUES (%s, %s, %s, %s, TRUE) RETURNING id""",
                                (new_pcode, tutor_id_int, pet_nm, "Perro"),
                                returning=True,
                            )
                            if pet_id_int:
                                pet_id_int = int(pet_id_int)
                    else:
                        p_row = db.q(
                            "SELECT id FROM mascotas WHERE LOWER(nombre)=LOWER(%s) AND activo=TRUE LIMIT 1",
                            (pet_nm,),
                            one=True,
                        )
                    if p_row and not pet_id_int:
                        pet_id_int = int(p_row["id"])

                if pet_id_int and tutor_id_int:
                    chk_m = db.q("SELECT tutor_id, nombre FROM mascotas WHERE id=%s", (pet_id_int,), one=True)
                    if chk_m and int(chk_m["tutor_id"]) != tutor_id_int:
                        raise ValueError("La mascota indicada no pertenece al tutor especificado.")
                    if chk_m and not pet_nm and chk_m.get("nombre"):
                        appt_data["pet"] = str(chk_m["nombre"])

                if pet_id_int:
                    appt_data["mascota_id"] = pet_id_int
                    fecha_hora = f"{raw_date} {norm_time}:00-04:00"
                    raw_status = str(appt_data.get("estado") or appt_data.get("status") or "").lower()
                    estado_val = "confirmada" if ("confirm" in raw_status or "aprobad" in raw_status) else "pendiente"
                    area_val = str(appt_data.get("area") or "grooming").strip().lower()
                    notas_val = f"{appt_data.get('pet') or 'Mascota'} - {appt_data.get('tutor') or 'Tutor'} ({appt_data.get('service') or area_val})"
                    existing = db.q("SELECT id FROM citas WHERE codigo=%s LIMIT 1", (appt_data["codigo"],), one=True)
                    if existing:
                        db.execute(
                            "UPDATE citas SET mascota_id=%s, area=%s, fecha_hora=%s, duracion_min=%s, estado=%s, notas=%s, activo=TRUE WHERE id=%s",
                            (pet_id_int, area_val, fecha_hora, dur_min, estado_val, notas_val, existing["id"]),
                        )
                        appt_data["cita_id"] = existing["id"]
                    else:
                        new_cid = db.execute(
                            """INSERT INTO citas (codigo, mascota_id, area, fecha_hora, duracion_min, estado, notas, activo)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE) RETURNING id""",
                            (appt_data["codigo"], pet_id_int, area_val, fecha_hora, dur_min, estado_val, notas_val),
                            returning=True,
                        )
                        appt_data["cita_id"] = new_cid
            except ValueError:
                raise
            except Exception as _e_add:
                log.warning("No se pudo persistir cita en DB desde calendarEngine: %s", _e_add)

        # Evitar duplicados por id/codigo en memoria (solo después de pasar validaciones)
        self._memory_appointments = [a for a in self._memory_appointments if a.get("id") != appt_data["id"] and a.get("codigo") != appt_data["codigo"]]
        self._memory_appointments.append(appt_data)

        # Sincronización DIRECTA con Google Calendar API v3 (sin pasar por Make.com)
        try:
            direct_res = self.sync_appointment_to_google_calendar(appt_data, event_type="create_appointment")
            appt_data["google_calendar_sync"] = direct_res
        except Exception as _e_gcal:
            log.warning("Error sincronizando directamente con Google Calendar: %s", _e_gcal)

        # Respaldo opcional vía Make.com solo si se definió MAKE_WEBHOOK_URL_LEIA explícitamente
        if os.environ.get("MAKE_WEBHOOK_URL_LEIA"):
            try:
                gcal_payload = self.build_make_gcal_payload("create_appointment", appt_data)
                self.dispatch_to_make(gcal_payload)
            except Exception:
                pass

        return appt_data

    def get_appointments_for_date(self, target_date: date, area: Optional[str] = None) -> List[dict]:
        """Obtiene citas activas (confirmadas/pendientes/en_proceso) de la BD (Postgres o SQLite) + memoria."""
        d_str = target_date.isoformat()
        vzla_tz = timezone(timedelta(hours=-4))
        db_rows: List[dict] = []
        try:
            import db
            if getattr(db, "IS_POSTGRES", False):
                sql = "SELECT * FROM citas WHERE activo=TRUE AND estado IN ('pendiente','confirmada','en_proceso') AND fecha_dia = %s"
                params: List[Any] = [d_str]
                if area:
                    sql += " AND area = %s"
                    params.append(area)
                db_rows = db.q(sql, tuple(params)) or []
            else:
                sql = "SELECT * FROM citas WHERE activo=TRUE AND estado IN ('pendiente','confirmada','en_proceso')"
                params = []
                if area:
                    sql += " AND area = %s"
                    params.append(area)
                raw_rows = db.q(sql, tuple(params)) or []
                for r in raw_rows:
                    fh = r.get("fecha_hora")
                    if isinstance(fh, datetime):
                        r_d = (fh.astimezone(vzla_tz) if fh.tzinfo is not None else fh).strftime("%Y-%m-%d")
                    else:
                        r_d = str(fh or "").split("T")[0].split(" ")[0][:10]
                    if r_d == d_str:
                        db_rows.append(r)
        except Exception:
            db_rows = []

        # Combinar citas en memoria que no estén ya en BD (evitando duplicados por código)
        combined = list(db_rows)
        seen_codes = {str(r.get("codigo") or r.get("id") or "") for r in combined}
        for a in self._memory_appointments:
            if a.get("activo") is False or str(a.get("estado") or "").lower() in ("cancelada", "no_asistio"):
                continue
            a_date = str(a.get("fecha_dia") or a.get("date") or "").split("T")[0]
            if a_date == d_str:
                if not area or a.get("area") == area:
                    a_code = str(a.get("codigo") or a.get("id") or "")
                    if not a_code or a_code not in seen_codes:
                        combined.append(a)
        return combined

    def check_availability(self, date_str: str, time_str: Optional[str] = None, area: str = "grooming") -> dict:
        """
        Evalúa disponibilidad integral:
        1. ¿Es fecha válida?
        2. ¿Es domingo? -> CERRADO con explicación y propuesta de próximo día hábil.
        3. ¿Está dentro del horario de 08:00 a 18:00?
        4. ¿Hay restricciones / bloqueos de la Dra. Margaret o Dalybell?
        5. ¿Hay cupo en la sala según aforo máximo?
        6. Devuelve lista de slots libres recomendados.
        """
        d = self.parse_date(date_str)
        if not d:
            today = date.today()
            d = today

        norm_area = str(area or "grooming").lower().strip()
        room = self.get_room_info(norm_area)
        max_cap = room.get("max_capacity_per_hour", 4)

        # 1. Regla inmutable: DOMINGOS CERRADOS
        if self.is_sunday(d):
            next_day = self.get_next_working_day(d)
            return {
                "available": False,
                "is_sunday": True,
                "date": d.isoformat(),
                "area": norm_area,
                "room_name": room.get("name"),
                "reason": "Nuestras instalaciones permanecen cerradas los días domingos para descanso de nuestro equipo médico y spa. Atendemos de Lunes a Sábado de 8:00 a.m. a 6:00 p.m. estrictamente.",
                "suggested_date": next_day.isoformat(),
                "suggested_message": f"Los domingos descansamos, pero con todo gusto podemos recibir a su consentido el próximo {self._format_day_name(next_day)} {next_day.strftime('%d/%m')} a partir de las 8:00 a.m.",
                "slots_available": [],
                "slots": [],
            }

        # 2. Verificar bloqueos de fecha completa
        blocks = self.get_blocked_slots(d, norm_area)
        all_day_block = next((b for b in blocks if str(b.get("time", "")).lower() in ("all_day", "all", "")), None)
        if all_day_block:
            next_day = self.get_next_working_day(d)
            return {
                "available": False,
                "is_blocked": True,
                "date": d.isoformat(),
                "area": norm_area,
                "room_name": room.get("name"),
                "reason": f"Fecha no disponible por restricción médica/operativa: {all_day_block.get('reason')}",
                "suggested_date": next_day.isoformat(),
                "slots_available": [],
                "slots": [],
            }

        # 3. Generar franjas estándar entre 08:00 y 17:00 (cierre estricto a las 18:00)
        standard_slots = ["08:00", "09:00", "10:00", "11:00", "12:00", "13:00", "14:00", "15:00", "16:00", "17:00"]
        existing_appts = self.get_appointments_for_date(d, norm_area)

        # P-05 & P-07: Calcular solapes reales usando duracion_min de cada cita (ej. 120 min ocupa 2 franjas)
        vzla_tz = timezone(timedelta(hours=-4))
        occupied_intervals: List[Tuple[int, int]] = []
        slot_counts: Dict[str, int] = {}
        for a in existing_appts:
            fh_val = a.get("fecha_hora")
            if isinstance(fh_val, datetime):
                dt_local = fh_val.astimezone(vzla_tz) if fh_val.tzinfo is not None else fh_val
                raw_time = dt_local.strftime("%H:%M")
            else:
                raw_s = str(fh_val or a.get("time") or "08:00").strip()
                parsed_t = None
                if "T" in raw_s or ("-" in raw_s[:10] and ":" in raw_s):
                    try:
                        p_dt = datetime.fromisoformat(raw_s.replace("Z", "+00:00"))
                        p_dt = p_dt.astimezone(vzla_tz) if p_dt.tzinfo is not None else p_dt
                        parsed_t = p_dt.strftime("%H:%M")
                    except Exception:
                        parsed_t = None
                if parsed_t:
                    raw_time = parsed_t
                elif "T" in raw_s:
                    raw_time = raw_s.split("T")[1][:5]
                elif " " in raw_s:
                    raw_time = raw_s.split(" ")[1][:5]
                else:
                    raw_time = raw_s[:5]
            norm_t = self.normalize_time_24h(raw_time, default="08:00")
            try:
                s_h, s_m = map(int, norm_t.split(":"))
            except Exception:
                s_h, s_m = 8, 0
            start_min = s_h * 60 + s_m
            dur_min = self.get_service_duration_min(norm_area, a.get("notas") or a.get("service"), a.get("duracion_min"))
            end_min = start_min + dur_min
            occupied_intervals.append((start_min, end_min))
            # Contar todas las franjas estándar solapadas
            for s in standard_slots:
                sh, sm = map(int, s.split(":"))
                slot_start = sh * 60 + sm
                slot_end = slot_start + 60
                if start_min < slot_end and slot_start < end_min:
                    slot_counts[s] = slot_counts.get(s, 0) + 1

        # Franjas bloqueadas parcialmente por horas
        blocked_hours = set()
        for b in blocks:
            b_time = str(b.get("time", "")).strip()[:5]
            if b_time and b_time != "all_d":
                blocked_hours.add(b_time)

        available_slots = []
        slots_detail = []
        for s in standard_slots:
            if s in blocked_hours:
                continue
            # P-05: Excluir todo slot que solape con una cita existente en la misma área y fecha
            if slot_counts.get(s, 0) > 0:
                continue
            available_slots.append(s)
            slots_detail.append({
                "hora": s,
                "disponible": True,
                "cupos_libres": max(0, max_cap - slot_counts.get(s, 0)),
            })

        # 4. Si se solicitó una hora específica
        if time_str:
            target_time = self.normalize_time_24h(time_str, default="00:00")
            try:
                th, tm = map(int, target_time.split(":"))
            except Exception:
                th, tm = 0, 0
            req_start = th * 60 + tm
            req_end = req_start + 60
            if req_start < 8 * 60 or req_end > 18 * 60:
                return {
                    "available": False,
                    "date": d.isoformat(),
                    "time": target_time,
                    "area": norm_area,
                    "reason": "La hora solicitada está fuera de nuestro horario de atención (Lunes a Sábado de 8:00 a.m. a 6:00 p.m. estrictamente).",
                    "slots_available": available_slots,
                    "slots": slots_detail,
                }
            if target_time in blocked_hours:
                return {
                    "available": False,
                    "date": d.isoformat(),
                    "time": target_time,
                    "area": norm_area,
                    "reason": f"La hora {target_time} se encuentra bloqueada por personal médico/administrativo.",
                    "slots_available": available_slots,
                    "slots": slots_detail,
                }
            concurrent_overlap = sum(1 for st, en in occupied_intervals if st < req_end and req_start < en)
            if concurrent_overlap >= max_cap or slot_counts.get(target_time, 0) >= max_cap:
                return {
                    "available": False,
                    "date": d.isoformat(),
                    "time": target_time,
                    "area": norm_area,
                    "reason": f"Horario {target_time} ya ocupado en {room.get('name')} para la fecha {d.isoformat()}.",
                    "slots_available": available_slots,
                    "slots": slots_detail,
                }
            return {
                "available": True,
                "date": d.isoformat(),
                "time": target_time,
                "area": norm_area,
                "room_name": room.get("name"),
                "responsable": room.get("responsable"),
                "slots_available": available_slots,
                "slots": slots_detail,
            }

        return {
            "available": len(available_slots) > 0,
            "date": d.isoformat(),
            "area": norm_area,
            "room_name": room.get("name"),
            "responsable": room.get("responsable"),
            "slots_available": available_slots,
            "slots": slots_detail,
            "reason": "Turnos disponibles encontrados." if available_slots else "No quedan cupos disponibles para este día."
        }

    def _format_day_name(self, d: date) -> str:
        dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
        return dias[d.weekday()]

    # =========================================================================
    # DIRECT GOOGLE CALENDAR API v3 (SIN MAKE.COM) + MAKE FALLBACK OPCIONAL
    # =========================================================================

    def _get_google_calendar_token(self) -> Tuple[Optional[str], Optional[str]]:
        """
        Obtiene un access_token OAuth2 para Google Calendar API v3 (scope calendar.events)
        firmando un JWT RS256 con la Service Account configurada en entorno:
        GOOGLE_CALENDAR_SERVICE_ACCOUNT_JSON (o respaldo GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON).
        """
        now_ts = time.time()
        if self._gcal_token_cache.get("token") and now_ts < float(self._gcal_token_cache.get("expires_at") or 0):
            return str(self._gcal_token_cache["token"]), None

        sa_json = (
            os.environ.get("GOOGLE_CALENDAR_SERVICE_ACCOUNT_JSON", "").strip()
            or os.environ.get("GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON", "").strip()
        )
        sa_file = (
            os.environ.get("GOOGLE_CALENDAR_SERVICE_ACCOUNT_FILE", "").strip()
            or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
        )
        if not sa_json and sa_file and os.path.exists(sa_file):
            try:
                with open(sa_file, "r", encoding="utf-8") as f:
                    sa_json = f.read().strip()
            except Exception as e:
                return None, f"No se pudo leer archivo de credenciales Google Calendar: {e}"

        if not sa_json:
            return None, "GOOGLE_CALENDAR_SERVICE_ACCOUNT_JSON no configurada en Render."

        # Limpiar posibles comillas exteriores o saltos literales al pegar en Render
        cleaned_sa = sa_json.strip()
        if (cleaned_sa.startswith("'") and cleaned_sa.endswith("'")) or (cleaned_sa.startswith('"') and cleaned_sa.endswith('"') and not cleaned_sa.startswith('{"')):
            cleaned_sa = cleaned_sa[1:-1].strip()

        creds = None
        try:
            parsed_json = json.loads(cleaned_sa, strict=False)
            if isinstance(parsed_json, dict):
                creds = parsed_json
        except Exception as e_json:
            # Respaldo: aceptar formato tabla copiado desde el visor del navegador (key<TAB>"value"),
            # tanto multilínea como colapsado en una sola línea por el campo de Render.
            kv_parsed: Dict[str, Any] = {}
            for m in re.finditer(r'\b([a-zA-Z0-9_]+)[ \t]+(?::[ \t]*)?"((?:[^"\\]|\\.)*)"', cleaned_sa):
                k = m.group(1).strip()
                raw_v = m.group(2)
                try:
                    kv_parsed[k] = json.loads(f'"{raw_v}"', strict=False)
                except Exception:
                    kv_parsed[k] = raw_v.replace("\\n", "\n")
            if kv_parsed.get("client_email") and kv_parsed.get("private_key"):
                creds = kv_parsed
            else:
                return None, f"JSON de Service Account inválido en Render (revisa que empiece en {{ y termine en }}): {e_json}"

        client_email = str(creds.get("client_email") or "").strip()
        private_key = str(creds.get("private_key") or "").replace("\\n", "\n").strip()
        # Si Render convirtió saltos de línea del PEM en espacios, reconstruir cabecera/cuerpo/pie PEM válidos
        if "-----BEGIN PRIVATE KEY-----" in private_key and "-----END PRIVATE KEY-----" in private_key:
            pem_body = private_key.split("-----BEGIN PRIVATE KEY-----", 1)[1].split("-----END PRIVATE KEY-----", 1)[0]
            pem_clean = re.sub(r"\s+", "", pem_body)
            pem_lines = [pem_clean[i:i + 64] for i in range(0, len(pem_clean), 64)]
            private_key = "-----BEGIN PRIVATE KEY-----\n" + "\n".join(pem_lines) + "\n-----END PRIVATE KEY-----\n"
        token_uri = creds.get("token_uri", "https://oauth2.googleapis.com/token")
        if not client_email or not private_key:
            return None, "Credenciales de Service Account incompletas (falta client_email o private_key)."

        try:
            import jwt
        except ImportError:
            return None, "PyJWT[crypto] no instalado."

        try:
            iat = int(now_ts)
            payload = {
                "iss": client_email,
                "sub": client_email,
                "aud": token_uri,
                "iat": iat,
                "exp": iat + 3600,
                "scope": "https://www.googleapis.com/auth/calendar.events",
            }
            signed_jwt = jwt.encode(payload, private_key, algorithm="RS256")
            if isinstance(signed_jwt, bytes):
                signed_jwt = signed_jwt.decode("utf-8")
            form_data = urllib.parse.urlencode({
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": signed_jwt,
            }).encode("utf-8")
            req = urllib.request.Request(
                token_uri,
                data=form_data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                tok_body = json.loads(resp.read().decode("utf-8"))
            access_token = tok_body.get("access_token")
            if not access_token:
                return None, f"Google OAuth2 no devolvió access_token: {tok_body}"
            self._gcal_token_cache = {"token": access_token, "expires_at": now_ts + 3000.0}
            return access_token, None
        except Exception as e:
            return None, f"Error autenticando Service Account con Google Calendar: {e}"

    def sync_appointment_to_google_calendar(self, item_data: dict, event_type: str = "create_appointment") -> dict:
        """
        Crea o actualiza (upsert idempotente por mrs_pets_code) un evento DIRECTAMENTE
        en Google Calendar API v3 (sin pasar por Make.com).
        """
        token, err = self._get_google_calendar_token()
        cal_id = (
            os.environ.get("GOOGLE_CALENDAR_ID", "").strip()
            or self.config.get("google_calendar_id")
            or "mrspetshospital@gmail.com"
        )
        if not token:
            return {
                "success": False,
                "configured": False,
                "calendar_id": cal_id,
                "reason": err or "Service Account no configurada",
            }

        payload = self.build_make_gcal_payload(event_type, item_data)
        gcal_event = dict(payload.get("google_calendar_event") or {})
        code = str((payload.get("appointment") or {}).get("id") or item_data.get("codigo") or item_data.get("id") or "")
        estado_low = str(item_data.get("estado") or item_data.get("status") or "").lower()
        is_confirmed = (event_type == "appointment_approved" or "confirm" in estado_low or "aprobad" in estado_low)
        prefix = "✅" if is_confirmed else "⏳"
        if gcal_event.get("summary") and not str(gcal_event["summary"]).startswith(("✅", "⏳")):
            gcal_event["summary"] = f"{prefix} {gcal_event['summary']}"

        cal_encoded = urllib.parse.quote(cal_id, safe="")
        base_url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_encoded}/events"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }

        # 1. Buscar evento existente por mrs_pets_code para hacer PATCH idempotente (evita duplicados al aprobar)
        existing_event_id = None
        if code:
            try:
                q_prop = urllib.parse.quote(f"mrs_pets_code={code}", safe="")
                find_req = urllib.request.Request(
                    f"{base_url}?privateExtendedProperty={q_prop}&singleEvents=true&maxResults=1",
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    method="GET",
                )
                with urllib.request.urlopen(find_req, timeout=10) as f_resp:
                    f_data = json.loads(f_resp.read().decode("utf-8"))
                    items = f_data.get("items") or []
                    if items and items[0].get("id"):
                        existing_event_id = str(items[0]["id"])
            except Exception as _e_find:
                log.debug("Lookup previo en Google Calendar omitido: %s", _e_find)

        # 2. Crear (POST) o actualizar (PATCH) directamente en Google Calendar API v3
        try:
            target_url = f"{base_url}/{urllib.parse.quote(existing_event_id, safe='')}" if existing_event_id else base_url
            method = "PATCH" if existing_event_id else "POST"
            req = urllib.request.Request(
                target_url,
                data=json.dumps(gcal_event, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method=method,
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
            self.config["last_synced_at"] = datetime.now(timezone.utc).isoformat()
            self.save_config()
            return {
                "success": True,
                "configured": True,
                "action": "updated" if existing_event_id else "created",
                "calendar_id": cal_id,
                "event_id": resp_data.get("id"),
                "html_link": resp_data.get("htmlLink"),
            }
        except urllib.error.HTTPError as he:
            err_body = ""
            try:
                err_body = he.read().decode("utf-8", errors="ignore")[:300]
            except Exception:
                pass
            log.warning("Google Calendar API HTTP %s: %s", he.code, err_body)
            return {
                "success": False,
                "configured": True,
                "calendar_id": cal_id,
                "http_status": he.code,
                "reason": f"Google Calendar API HTTP {he.code}: {err_body}",
            }
        except Exception as e:
            log.warning("Error llamando a Google Calendar API: %s", e)
            return {
                "success": False,
                "configured": True,
                "calendar_id": cal_id,
                "reason": str(e),
            }

    def get_google_calendar_id(self) -> str:
        return (
            os.environ.get("GOOGLE_CALENDAR_ID", "").strip()
            or str((self.config or {}).get("google_calendar_id") or "").strip()
            or "mrspetshospital@gmail.com"
        )

    def delete_appointment_from_google_calendar(self, codigo: str) -> dict:
        """
        Elimina de Google Calendar (API v3) cualquier evento vinculado a mrs_pets_code=codigo.
        Usado al borrar lógicamente (DELETE /api/citas) o desactivar citas temporales/canceladas.
        """
        code = str(codigo or "").strip()
        cal_id = self.get_google_calendar_id()
        if not code:
            return {"success": False, "deleted_count": 0, "reason": "Código vacío"}

        token, err = self._get_google_calendar_token()
        if err or not token:
            return {
                "success": False,
                "configured": False,
                "deleted_count": 0,
                "calendar_id": cal_id,
                "reason": err or "Sin token de Google Calendar",
            }

        cal_encoded = urllib.parse.quote(cal_id, safe="")
        base_url = f"https://www.googleapis.com/calendar/v3/calendars/{cal_encoded}/events"
        deleted_ids: List[str] = []
        try:
            q_prop = urllib.parse.quote(f"mrs_pets_code={code}", safe="")
            find_req = urllib.request.Request(
                f"{base_url}?privateExtendedProperty={q_prop}&singleEvents=true&maxResults=10",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                method="GET",
            )
            with urllib.request.urlopen(find_req, timeout=10) as f_resp:
                f_data = json.loads(f_resp.read().decode("utf-8"))
                items = f_data.get("items") or []
            for it in items:
                ev_id = str(it.get("id") or "").strip()
                if not ev_id:
                    continue
                del_req = urllib.request.Request(
                    f"{base_url}/{urllib.parse.quote(ev_id, safe='')}",
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    method="DELETE",
                )
                try:
                    with urllib.request.urlopen(del_req, timeout=10):
                        deleted_ids.append(ev_id)
                except urllib.error.HTTPError as dhe:
                    if dhe.code in (404, 410):
                        deleted_ids.append(ev_id)
                    else:
                        log.warning("Google Calendar DELETE HTTP %s para %s: %s", dhe.code, code, dhe)
            return {
                "success": True,
                "configured": True,
                "calendar_id": cal_id,
                "codigo": code,
                "deleted_count": len(deleted_ids),
                "deleted_event_ids": deleted_ids,
            }
        except Exception as e:
            log.warning("Error eliminando evento '%s' en Google Calendar: %s", code, e)
            return {
                "success": False,
                "configured": True,
                "calendar_id": cal_id,
                "codigo": code,
                "deleted_count": len(deleted_ids),
                "reason": str(e),
            }

    def delete_from_google_calendar(self, codigo: str) -> dict:
        return self.delete_appointment_from_google_calendar(codigo)

    def build_make_gcal_payload(self, event_type: str, item_data: dict) -> dict:
        """
        Construye el payload estructurado de Google Calendar para Make.com.
        Acepta citas o bloqueos de agenda y mapea el formato estándar de Google Calendar API.
        """
        area = item_data.get("area", "grooming")
        room = self.get_room_info(area)
        d_str = str(item_data.get("date") or item_data.get("fecha_dia") or date.today().isoformat()).split("T")[0]
        t_str = str(item_data.get("time") or item_data.get("fecha_hora") or "09:00")
        if "T" in t_str:
            t_str = t_str.split("T")[1][:5]
        elif " " in t_str:
            t_str = t_str.split(" ")[1][:5]
        else:
            t_str = t_str[:5]

        duration_min = int(item_data.get("duracion_min", 60))
        start_iso = f"{d_str}T{t_str}:00-04:00"

        # Calcular fin
        try:
            start_dt = datetime.strptime(f"{d_str} {t_str}", "%Y-%m-%d %H:%M")
            end_dt = start_dt + timedelta(minutes=duration_min)
            end_iso = f"{end_dt.strftime('%Y-%m-%d')}T{end_dt.strftime('%H:%M')}:00-04:00"
        except Exception:
            end_iso = f"{d_str}T10:00:00-04:00"

        pet_name = item_data.get("pet") or item_data.get("mascota_nombre") or "Consentido VIP"
        tutor_name = item_data.get("tutor") or item_data.get("tutor_nombre") or "Tutor VIP"
        service = item_data.get("service") or item_data.get("servicio_nombre") or room.get("name")
        code = item_data.get("codigo") or item_data.get("id") or f"APT-{uuid.uuid4().hex[:4].upper()}"

        summary = f"🐾 [{room.get('name')}] {pet_name} — Tutor: {tutor_name} ({code})"
        description = (
            f"📅 Cita Agendada vía Mrs. Pets Omnichannel & Leia Concierge VIP\n"
            f"• Sala / Servicio: {room.get('name')} ({service})\n"
            f"• Mascota: {pet_name}\n"
            f"• Tutor: {tutor_name}\n"
            f"• Responsable Asignado: {room.get('responsable')}\n"
            f"• Notas / Indicaciones: {item_data.get('notas', 'Atención protocolo Silent Luxury')}\n"
            f"• Código de Control: {code}"
        )

        return {
            "event": event_type,
            "source": "mrs_pets_calendar_engine",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "calendar_id": self.config.get("google_calendar_id", "mrspetshospital@gmail.com"),
            "account_email": self.config.get("account_email", "mrspetshospital@gmail.com"),
            "timezone": self.config.get("timezone", "America/Caracas"),
            "sala": {
                "id": room.get("id"),
                "name": room.get("name"),
                "responsable": room.get("responsable")
            },
            "appointment": {
                "id": code,
                "pet": pet_name,
                "tutor": tutor_name,
                "service": service,
                "area": area,
                "date": d_str,
                "time": t_str,
                "duration_min": duration_min
            },
            "google_calendar_event": {
                "summary": summary,
                "description": description,
                "location": "Mrs. Pets Corp — Avenida 2 El Milagro, Maracaibo, Zulia",
                "start": {
                    "dateTime": start_iso,
                    "timeZone": "America/Caracas"
                },
                "end": {
                    "dateTime": end_iso,
                    "timeZone": "America/Caracas"
                },
                "colorId": "10" if area == "grooming" else ("2" if area == "clinica" else "9"),
                "extendedProperties": {
                    "private": {
                        "mrs_pets_code": str(code),
                        "mrs_pets_area": str(area)
                    }
                }
            }
        }

    def dispatch_to_make(self, payload: dict, custom_url: Optional[str] = None) -> dict:
        url = custom_url or self.config.get("make_calendar_webhook_url") or os.environ.get("MAKE_WEBHOOK_URL_LEIA")
        if not url:
            return {"success": False, "reason": "No webhook URL configured"}

        ctx_ssl = ssl.create_default_context()
        ctx_ssl.check_hostname = False
        ctx_ssl.verify_mode = ssl.CERT_NONE

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST"
        )
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, context=ctx_ssl, timeout=6) as resp:
                resp_body = resp.read().decode("utf-8")
                dt = int((time.time() - t0) * 1000)
                self.config["last_synced_at"] = datetime.now(timezone.utc).isoformat()
                self.save_config()
                return {
                    "success": True,
                    "http_status": resp.status,
                    "latency_ms": dt,
                    "response": resp_body[:200]
                }
        except Exception as e:
            dt = int((time.time() - t0) * 1000)
            log.warning("Fallo despacho a Make Webhook (%s): %s", url, e)
            return {
                "success": False,
                "latency_ms": dt,
                "reason": str(e)
            }

    # =========================================================================
    # ICALENDAR (.ICS) FEED GENERATOR
    # =========================================================================

    def generate_ical_feed(self, days_ahead: int = 30) -> str:
        """
        Genera feed iCal estándar (RFC 5545) para suscripción directa desde
        Google Calendar, Apple Calendar u Outlook.
        """
        now = datetime.now(timezone.utc)
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Mrs Pets Corp//Silent Luxury Calendar Engine v1.0//ES",
            "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH",
            "X-WR-CALNAME:Mrs. Pets — Agenda Operativa & Turnos",
            "X-WR-TIMEZONE:America/Caracas",
            "X-WR-CALDESC:Sincronización de citas y restricciones médicas de Mrs. Pets Corp"
        ]

        # Agregar citas (normalizadas a hora Venezuela UTC-4)
        vzla_tz = timezone(timedelta(hours=-4))
        today = datetime.now(vzla_tz).date()
        for i in range(-7, days_ahead):
            curr_date = today + timedelta(days=i)
            appts = self.get_appointments_for_date(curr_date)
            for a in appts:
                code = a.get("codigo") or a.get("id") or "APT"
                d_str = curr_date.strftime("%Y%m%d")
                fh_val = a.get("fecha_hora")
                if isinstance(fh_val, datetime):
                    dt_v = fh_val.astimezone(vzla_tz) if fh_val.tzinfo is not None else fh_val
                    d_str = dt_v.strftime("%Y%m%d")
                    t_str = dt_v.strftime("%H%M")
                else:
                    raw_t = str(fh_val or a.get("time") or "09:00").strip()
                    t_str = self.normalize_time_24h(
                        raw_t.split("T", 1)[1][:5] if "T" in raw_t else (raw_t.split(" ", 1)[1][:5] if " " in raw_t else raw_t)
                    ).replace(":", "")

                pet = a.get("mascota_nombre") or a.get("pet") or "Consentido"
                tutor = a.get("tutor_nombre") or a.get("tutor") or "Tutor VIP"
                area = a.get("area", "grooming")
                room = self.get_room_info(area)

                lines.extend([
                    "BEGIN:VEVENT",
                    f"UID:mrspets-{code}-{curr_date.isoformat()}@mrspets.com",
                    f"DTSTAMP:{now.strftime('%Y%m%dT%H%M%SZ')}",
                    f"DTSTART:{d_str}T{t_str}00",
                    f"DTEND:{d_str}T{int(t_str[:2])+1:02d}{t_str[2:]}00",
                    f"SUMMARY:🐾 [{room.get('name')}] {pet} ({tutor})",
                    f"DESCRIPTION:Turno {code} - Mascota: {pet} - Tutor: {tutor} - Responsable: {room.get('responsable')}",
                    "LOCATION:Mrs. Pets Corp - Avenida 2 El Milagro, Maracaibo",
                    "STATUS:CONFIRMED",
                    "END:VEVENT"
                ])

        # Agregar bloqueos
        blocks = self.config.get("blocked_dates", [])
        for b in blocks:
            if b.get("recurrence") == "weekly_sunday":
                continue
            b_date_str = str(b.get("date", "")).replace("-", "")
            if not b_date_str:
                continue
            lines.extend([
                "BEGIN:VEVENT",
                f"UID:block-{b.get('id', 'blk')}@mrspets.com",
                f"DTSTAMP:{now.strftime('%Y%m%dT%H%M%SZ')}",
                f"DTSTART;VALUE=DATE:{b_date_str}",
                f"SUMMARY:⛔ [RESTRICCIÓN] {b.get('reason', 'Bloqueado por Staff')}",
                f"DESCRIPTION:Restricción configurada por {b.get('created_by', 'Dra. Margaret / Dalybell')}",
                "LOCATION:Mrs. Pets Corp",
                "STATUS:CONFIRMED",
                "END:VEVENT"
            ])

        lines.append("END:VCALENDAR")
        return "\r\n".join(lines)

    # =========================================================================
    # CONTEXTO EN TIEMPO REAL PARA INFERENCIA DE LEIA CONCIERGE (GEMINI)
    # =========================================================================

    def get_leia_context_summary(self, target_date: Optional[date] = None, target_area: Optional[str] = "grooming") -> str:
        """
        Genera bloque de conocimiento en tiempo real para inyectar en el system prompt
        de Gemini cuando el usuario pregunte por reservas, disponibilidad o citas.
        """
        today = date.today()
        eval_date = target_date or today
        area = target_area or "grooming"
        room = self.get_room_info(area)

        avail = self.check_availability(eval_date.isoformat(), area=area)
        tomorrow = today + timedelta(days=1)
        avail_tomorrow = self.check_availability(tomorrow.isoformat(), area=area)

        slots_today_str = ", ".join(avail.get("slots_available", [])) if avail.get("slots_available") else "Sin turnos libres"
        slots_tomorrow_str = ", ".join(avail_tomorrow.get("slots_available", [])) if avail_tomorrow.get("slots_available") else "Sin turnos libres"

        return (
            f"\n[AGENDA Y DISPONIBILIDAD EN TIEMPO REAL - MRS. PETS CORP]\n"
            f"• Fecha Actual del Sistema: {today.strftime('%Y-%m-%d')} ({self._format_day_name(today)}).\n"
            f"• Horario de Operaciones: Lunes a Sábado de 08:00 AM a 06:00 PM (18:00) estrictamente.\n"
            f"• REGLA INMUTABLE DE DOMINGOS: Domingos CERRADO para atención regular (descanso médico y de instalaciones de la Dra. Margaret y Dalybell). Si un cliente solicita cita un domingo, explícale con extrema amabilidad y elegancia que los domingos descansamos y ofrécele inmediatamente el sábado o lunes.\n"
            f"• Sala consultada: {room.get('name')} (Responsable: {room.get('responsable')}).\n"
            f"• Disponibilidad Hoy ({today.strftime('%d/%m')}): {slots_today_str}.\n"
            f"• Disponibilidad Mañana ({tomorrow.strftime('%d/%m')}): {slots_tomorrow_str}.\n"
            f"• Sincronización Google Calendar: Activa vía Make.com. Toda reserva confirmada se agenda de inmediato en el calendario de la clínica.\n"
            f"• INSTRUCCIÓN: Si el cliente desea agendar, pregúntale el nombre de su consentido y el servicio deseado, indícale las horas disponibles arriba y confirma su turno con la calidez del Lujo Silencioso.\n"
        )


# Singleton
calendar_engine = CalendarEngine()
