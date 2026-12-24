import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import receptionBridge as rb  # noqa: E402


def _next_business_day_vzla(days_ahead: int = 1) -> str:
    """Devuelve YYYY-MM-DD de un día hábil futuro (lun-sáb) en Venezuela (UTC-4)."""
    vzla = datetime.now(timezone(timedelta(hours=-4)))
    d = vzla + timedelta(days=days_ahead)
    while d.weekday() == 6:  # domingo cerrado
        d += timedelta(days=1)
    return d.strftime("%Y-%m-%d")


class TestMultiturnBookingAndAntiGhost(unittest.TestCase):
    def setUp(self):
        self.created_cita_ids = []
        self.created_pet_ids = []
        self.created_tutor_ids = []

        # Crear tutor + mascota de prueba aislados en BD local
        self.tutor_id = db.execute(
            """INSERT INTO tutores (nombre, telefono, telefono_norm, sector, activo)
               VALUES (%s, %s, %s, %s, TRUE) RETURNING id""",
            ("Sofía QA Multiturn", "+58 414-9001122", "584149001122", "El Milagro"),
            returning=True,
        )
        self.created_tutor_ids.append(self.tutor_id)

        self.pet_id = db.execute(
            """INSERT INTO mascotas (codigo, tutor_id, nombre, especie, activo)
               VALUES (%s, %s, %s, %s, TRUE) RETURNING id""",
            ("PET-QA99", self.tutor_id, "LunaQA", "Perro"),
            returning=True,
        )
        self.created_pet_ids.append(self.pet_id)

        self.client_info = {
            "found": True,
            "tutor": {
                "id": self.tutor_id,
                "nombre": "Sofía QA Multiturn",
                "telefono": "+58 414-9001122",
            },
            "mascotas": [
                {"id": self.pet_id, "nombre": "LunaQA", "especie": "Perro"},
            ],
            "active_appointments": [],
        }
        self.trusted_client_session = {
            "role": "client",
            "subject_id": f"client_{self.tutor_id}",
            "tutor_id": self.tutor_id,
            "name": "Sofía QA Multiturn",
        }
        self.bcv_cfg = {"rate": 500.0, "bcv_rate": 500.0}

    def tearDown(self):
        for cid in self.created_cita_ids:
            try:
                db.execute("DELETE FROM citas WHERE id=%s", (cid,))
            except Exception:
                pass
        for pid in self.created_pet_ids:
            try:
                db.execute("DELETE FROM citas WHERE mascota_id=%s", (pid,))
                db.execute("DELETE FROM mascotas WHERE id=%s", (pid,))
            except Exception:
                pass
        for tid in self.created_tutor_ids:
            try:
                db.execute("DELETE FROM tutores WHERE id=%s", (tid,))
            except Exception:
                pass

    def test_01_multiturn_booking_persists_real_code(self):
        future_date = _next_business_day_vzla(2)
        conv_mem = [
            {"role": "user", "content": f"Deseo hacer una reserva de baño para Luna el {future_date}"},
            {"role": "assistant", "content": "Con gusto, ¿a qué hora deseas el baño de Luna?"},
        ]
        res = rb.process_and_persist_booking(
            msg="Ok a las 2",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=conv_mem,
        )
        self.assertIsNotNone(res, "Debe persistir reserva multi-turno con hora y contexto previo")
        self.assertNotEqual(res.get("available"), False, f"No debía ser rechazada: {res}")
        codigo = str(res.get("codigo") or "")
        self.assertTrue(codigo.startswith("PEND-RES-"), f"Código debe ser PEND-RES-MMDD-NNN, recibido: {codigo}")
        self.assertFalse(codigo.startswith("PEND-G-"), "Nunca debe emitir códigos viejos PEND-G-*")
        self.assertFalse(codigo.startswith("PS-"), "Nunca debe emitir códigos PS-*")
        self.assertEqual(res.get("area"), "grooming")
        self.assertEqual(res.get("date"), future_date)
        self.assertEqual(res.get("time"), "14:00")
        self.assertEqual(res.get("service"), "Baño Estándar Premium")

        cita_id = res.get("cita_id")
        self.assertIsNotNone(cita_id, "Debe devolver cita_id persistido en BD")
        self.created_cita_ids.append(cita_id)
        row = db.q("SELECT id, codigo, area, estado, duracion_min FROM citas WHERE id=%s", (cita_id,), one=True)
        self.assertIsNotNone(row)
        self.assertEqual(row["codigo"], codigo)
        self.assertEqual(row["estado"], "pendiente")
        self.assertEqual(int(row["duracion_min"]), 60)

    def test_02_generic_assistant_menu_does_not_guess_wrong_area(self):
        future_date = _next_business_day_vzla(3)
        # Usuario NO indicó servicio, asistente listó las 3 áreas (menú)
        conv_mem_menu = [
            {"role": "user", "content": f"Deseo hacer una reserva para el {future_date}"},
            {"role": "assistant", "content": "¿Para cuál área deseas agendar: grooming, consulta veterinaria o hotel?"},
        ]
        res = rb.process_and_persist_booking(
            msg="Ok a las 2",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=conv_mem_menu,
        )
        self.assertIsNone(res, "Un menú con múltiples áreas NO debe inventar ni asumir 'clinica'")

        # En cambio, si el asistente habló únicamente de grooming, sí resuelve grooming
        conv_mem_single = [
            {"role": "user", "content": f"Deseo hacer una reserva para el {future_date}"},
            {"role": "assistant", "content": "Con gusto agendamos el baño de LunaQA. ¿Qué hora prefieres?"},
        ]
        res_ok = rb.process_and_persist_booking(
            msg="Ok a las 3",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=conv_mem_single,
        )
        self.assertIsNotNone(res_ok)
        self.assertEqual(res_ok.get("area"), "grooming")
        self.assertEqual(res_ok.get("time"), "15:00")
        if res_ok.get("cita_id"):
            self.created_cita_ids.append(res_ok["cita_id"])

    def test_03_rejects_past_hour_in_venezuela_without_inserting(self):
        vzla_now = datetime.now(timezone(timedelta(hours=-4)))
        past_dt = vzla_now - timedelta(hours=2)
        past_date = past_dt.strftime("%Y-%m-%d")
        past_time = past_dt.strftime("%H:%M")

        count_before = db.q("SELECT COUNT(*) AS c FROM citas WHERE mascota_id=%s", (self.pet_id,), one=True)["c"]
        res = rb.process_and_persist_booking(
            msg=f"Quiero reservar un baño el {past_date} a las {past_time}",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(res)
        self.assertIs(res.get("available"), False)
        self.assertIn("ya pasó", str(res.get("rejected_reason") or "").lower())
        count_after = db.q("SELECT COUNT(*) AS c FROM citas WHERE mascota_id=%s", (self.pet_id,), one=True)["c"]
        self.assertEqual(count_before, count_after, "No debe insertar ninguna cita cuando la hora ya pasó")

    def test_04_anti_ghost_guardrail_filters_audit_and_converts_utc_to_vzla(self):
        vzla_now = datetime.now(timezone(timedelta(hours=-4)))
        past_utc_iso = (vzla_now - timedelta(hours=4)).astimezone(timezone.utc).isoformat()
        future_utc_iso = (vzla_now + timedelta(days=2)).astimezone(timezone.utc).isoformat()

        # Insertar una cita AUDIT-* real en BD para probar get_client_active_appointments
        audit_id = db.execute(
            """INSERT INTO citas (codigo, mascota_id, area, fecha_hora, duracion_min, estado, notas, activo)
               VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE) RETURNING id""",
            ("AUDIT-QA-999", self.pet_id, "grooming", future_utc_iso, 60, "pendiente", "Auditoría QA"),
            returning=True,
        )
        self.created_cita_ids.append(audit_id)

        fetched = rb.get_client_active_appointments(self.tutor_id)
        fetched_codes = [str(r.get("codigo") or "") for r in fetched]
        self.assertNotIn("AUDIT-QA-999", fetched_codes, "get_client_active_appointments debe excluir AUDIT-*")

        # Verificar conversión ISO UTC -> Venezuela UTC-4 (14:00 UTC == 10:00 VZLA)
        self.assertEqual(rb._format_vzla_datetime("2026-12-14T14:00:00+00:00"), "2026-12-14 10:00")
        self.assertEqual(rb._format_vzla_datetime("2026-12-14T14:00:00Z"), "2026-12-14 10:00")

        # Probar build_portal_live_data_block sin booking_result
        c_info = dict(self.client_info)
        c_info["active_appointments"] = [
            {
                "codigo": "PEND-G-005",
                "mascota_nombre": "LunaQA",
                "area": "grooming",
                "fecha_hora": past_utc_iso,
                "estado": "confirmada",
            },
            {
                "codigo": "PEND-RES-1215-006",
                "mascota_nombre": "LunaQA",
                "area": "grooming",
                "fecha_hora": future_utc_iso,
                "estado": "pendiente",
            },
            {
                "codigo": "AUDIT-TEST-001",
                "mascota_nombre": "LunaQA",
                "area": "grooming",
                "fecha_hora": future_utc_iso,
                "estado": "pendiente",
            },
        ]

        block = rb.build_portal_live_data_block(
            role="client",
            user_message="Dame el número de confirmación de la reserva de las 2",
            trusted_session=self.trusted_client_session,
            client_info=c_info,
            bcv_cfg=self.bcv_cfg,
            booking_result=None,
        )
        self.assertIn("[ESTADO_RESERVA_TURNO: NO_REGISTRADA_AUN]", block)
        self.assertIn("[RESERVAS_ACTIVAS_DEL_CLIENTE_VERIFICADO]:", block)
        self.assertIn("Reloj actual Venezuela (UTC-4):", block)
        self.assertIn("HORA YA PASADA (NO ES UNA NUEVA RESERVA)", block)
        self.assertIn("VIGENTE/FUTURA", block)
        self.assertNotIn("AUDIT-TEST-001", block, "Nunca debe inyectar registros AUDIT-* al cliente")

    def test_05_anonymous_session_cannot_persist_multiturn_booking(self):
        future_date = _next_business_day_vzla(2)
        conv_mem = [
            {"role": "user", "content": f"Deseo hacer una reserva de baño para el {future_date}"},
        ]
        res = rb.process_and_persist_booking(
            msg="Ok a las 2",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=None,
            conversation_memory=conv_mem,
        )
        self.assertIsNone(res, "Sin sesión verificada nunca se debe persistir una reserva")

    def test_06_sanitize_and_ddmm_date_extraction(self):
        cleaned = rb.sanitize_visible_response(
            "[ESTADO_RESERVA_TURNO: NO_REGISTRADA_AUN]\nPor favor confírmame fecha y hora."
        )
        self.assertNotIn("ESTADO_RESERVA_TURNO", cleaned)
        self.assertIn("confírmame fecha y hora", cleaned)

        d, t = rb._extract_requested_date_time("Quiero reservar el 18/12 a las 2")
        vzla_yr = datetime.now(timezone(timedelta(hours=-4))).year
        self.assertEqual(d, f"{vzla_yr}-12-18")
        self.assertEqual(t, "14:00")

    def test_07_real_sofia_multiturn_with_speaker_key_and_confirmation(self):
        future_date = _next_business_day_vzla(1)
        # Formato real exacto de sessionSecurity.get_conversation_memory(): clave 'speaker', NO 'role'
        mem_3turn = [
            {"speaker": "user", "content": f"Para {future_date} grroming y una comids royal canin"},
            {"speaker": "assistant", "content": "Con gusto, ¿cuál servicio de grooming y qué hora deseas?"},
            {"speaker": "user", "content": "7 estaciones"},
            {"speaker": "assistant", "content": f"Perfecto, Circuito Grooming Spa 7 Estaciones para {future_date}. ¿A qué hora?"},
        ]
        res1 = rb.process_and_persist_booking(
            msg="10 am",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=mem_3turn,
        )
        self.assertIsNotNone(res1, "Turno 3 ('10 am') debe heredar fecha del Turno 1 y servicio del Turno 2")
        self.assertNotEqual(res1.get("available"), False, f"No debía rechazarse como hoy: {res1}")
        self.assertEqual(res1.get("date"), future_date)
        self.assertEqual(res1.get("time"), "10:00")
        self.assertEqual(res1.get("area"), "grooming")
        self.assertIn("7 Estaciones", str(res1.get("service") or ""))
        self.assertTrue(str(res1.get("codigo") or "").startswith("PEND-RES-"))
        if res1.get("cita_id"):
            self.created_cita_ids.append(res1["cita_id"])

        # Caso 2: Confirmación ('Si confirmo') heredando fecha y hora de turnos anteriores del mismo usuario
        future_date_2 = _next_business_day_vzla(3)
        mem_confirm = [
            {"speaker": "user", "content": f"Para {future_date_2} 7 estaciones"},
            {"speaker": "assistant", "content": "¿Qué hora prefieres?"},
            {"speaker": "user", "content": "11 am"},
            {"speaker": "assistant", "content": f"¿Me confirma para {future_date_2} a las 11:00 a.m.?"},
        ]
        res2 = rb.process_and_persist_booking(
            msg="Si confirmo",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=mem_confirm,
        )
        self.assertIsNotNone(res2, "'Si confirmo' debe heredar fecha + hora + servicio y crear la cita")
        self.assertNotEqual(res2.get("available"), False)
        self.assertEqual(res2.get("date"), future_date_2)
        self.assertEqual(res2.get("time"), "11:00")
        self.assertTrue(str(res2.get("codigo") or "").startswith("PEND-RES-"))
        if res2.get("cita_id"):
            self.created_cita_ids.append(res2["cita_id"])

    def test_08_no_internal_google_calendar_link_in_client_chat(self):
        future_date = _next_business_day_vzla(4)
        res = rb.process_and_persist_booking(
            msg=f"Quiero reservar baño para el {future_date} a las 10 am",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(res)
        if res.get("cita_id"):
            self.created_cita_ids.append(res["cita_id"])
        conf = str(res.get("confirmation_text") or "")
        self.assertNotIn("calendar.google.com", conf.lower())
        self.assertNotIn("google calendar", conf.lower())
        self.assertNotIn("mrspetshospital@gmail.com", conf.lower())

        dirty_reply = (
            "¡Reserva registrada con código PEND-RES-1226-941!\n\n"
            "📅 Google Calendar: [Enlace directo de Google Calendar (mrspetshospital@gmail.com)]"
            "(https://calendar.google.com/calendar/render?action=TEMPLATE&add=mrspetshospital@gmail.com)\n\n"
            "Te esperamos pronto."
        )
        cleaned = rb.sanitize_visible_response(dirty_reply)
        self.assertIn("PEND-RES-1226-941", cleaned)
        self.assertIn("Te esperamos pronto.", cleaned)
        self.assertNotIn("calendar.google.com", cleaned.lower())
        self.assertNotIn("mrspetshospital@gmail.com", cleaned.lower())

    def test_09_conf_abbreviation_inherits_assistant_proposed_date_and_time(self):
        # Escenario literal ocurrido con Sofía en staging el 23/12:
        # Leia propone sábado 26 de diciembre a las 10:00 a.m. (mencionando también horario 8:00 a.m. a 6:00 p.m. y cita del 24)
        # Sofía responde con abreviatura y typo: "Conf la delm26 pend res 1226_588"
        mem = [
            {"speaker": "user", "content": "📅 Deseo hacer una reserva"},
            {
                "speaker": "avatar",
                "content": (
                    "Con gusto, Sofía. Para registrarla, confírmeme el servicio —el Circuito Grooming Spa (7 Estaciones), "
                    "$25,00 USD— dentro de nuestro horario de 8:00 a.m. a 6:00 p.m. "
                    "¿La dejamos para la princesa Luna el sábado 26 de diciembre a las 10:00 a.m.?"
                ),
            },
            {"speaker": "user", "content": "Yo creo tener dos 24 y 26"},
            {
                "speaker": "avatar",
                "content": (
                    "Sofía, con gusto le aclaro: en este momento tiene una sola reserva confirmada, "
                    "la de la princesa Luna mañana jueves 24 de diciembre a las 10:00 a.m., código #1280. "
                    "La del sábado 26 de diciembre a las 10:00 a.m. en el Circuito Grooming Spa (7 Estaciones) "
                    "quedó anotada como solicitud, pero aún no está asentada en la agenda ni tiene código oficial. "
                    "Si me confirma que desea esa fecha y hora, la registro y le emito su código por este mismo canal."
                ),
            },
        ]
        res = rb.process_and_persist_booking(
            msg="Conf la delm26 pend res 1226_588",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=mem,
        )
        self.assertIsNotNone(res, "'Conf la delm26' debe heredar propuesta del asistente (26 dic 10:00) y crear cita")
        self.assertNotEqual(res.get("available"), False)
        self.assertEqual(res.get("date"), "2026-12-26")
        self.assertEqual(res.get("time"), "10:00", "Debe tomar 10:00 a.m., NO 8:00 a.m. del horario general")
        self.assertEqual(res.get("area"), "grooming")
        self.assertIn("7 Estaciones", str(res.get("service") or ""))
        self.assertEqual(res.get("estado"), "pendiente")
        self.assertTrue(str(res.get("codigo") or "").startswith("PEND-RES-1226-"))
        if res.get("cita_id"):
            self.created_cita_ids.append(res["cita_id"])

    def test_10_bellita_day_26_without_month_and_hoy_es_23_clarification(self):
        # Caso 1 literal de Bellita: "Hola quisiera una cita para la peluqueria para el dia 26 a las 10 am"
        d1, t1 = rb._extract_requested_date_time("Hola quisiera una cita para la peluqueria para el dia 26 a las 10 am")
        self.assertEqual(d1, "2026-12-26")
        self.assertEqual(t1, "10:00")

        # Caso 2 literal de Bellita: "Quiero la cita para el sabado 26 hoy es 23 de diciembre la quiero para el 26 de diciembre 10am"
        d2, t2 = rb._extract_requested_date_time(
            "Quiero la cita para el sabado 26 hoy es 23 de diciembre la quiero para el 26 de diciembre 10am"
        )
        self.assertEqual(d2, "2026-12-26")
        self.assertEqual(t2, "10:00")

        # Persistir el Caso 1 (NO debe rechazarse como hoy 23 a las 9pm!)
        res = rb.process_and_persist_booking(
            msg="Hola quisiera una cita para la peluqueria para el dia 26 a las 10 am",
            client_info=self.client_info,
            body={},
            approval_mode="manual",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(res)
        self.assertNotEqual(res.get("available"), False, f"No debía rechazarse como hoy: {res}")
        self.assertEqual(res.get("date"), "2026-12-26")
        self.assertEqual(res.get("time"), "10:00")
        self.assertEqual(res.get("estado"), "pendiente")
        self.assertTrue(str(res.get("codigo") or "").startswith("PEND-RES-1226-"))
        if res.get("cita_id"):
            self.created_cita_ids.append(res["cita_id"])

        # Verificar que un cliente con 0 citas recibe instrucción explícita anti-cruce (#1280)
        empty_client_info = {
            "tutor": self.client_info["tutor"],
            "mascotas": self.client_info["mascotas"],
            "active_appointments": [],
        }
        blk = rb.build_portal_live_data_block(
            role="client",
            user_message="Cuantas citas tengo registradas?",
            trusted_session=self.trusted_client_session,
            client_info=empty_client_info,
            bcv_cfg=self.bcv_cfg,
            booking_result=None,
        )
        self.assertIn("0 citas previas registradas", blk)
        self.assertIn("PROHIBIDO atribuirle códigos o reservas de otros clientes", blk)

    def test_11_reschedule_booking_keeps_same_code_and_frees_previous_slot(self):
        # 1. Crear reserva inicial el 2026-12-26 a las 10:00
        orig = rb.process_and_persist_booking(
            msg="Quiero una cita de peluquería para el día 26 a las 10 am",
            client_info=self.client_info,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(orig)
        orig_code = orig["codigo"]
        orig_id = orig["cita_id"]
        self.created_cita_ids.append(orig_id)
        self.assertEqual(orig["date"], "2026-12-26")
        self.assertEqual(orig["time"], "10:00")

        # 2. Reprogramar en 1 turno a las 3 pm ("cambiar mi cita de las 10 am para las 3 pm")
        c_info_with_appt = {
            **self.client_info,
            "active_appointments": [
                {
                    "id": orig_id,
                    "codigo": orig_code,
                    "area": "grooming",
                    "fecha_hora": "2026-12-26 10:00:00-04:00",
                    "estado": "confirmada",
                    "notas": "Baño Estándar Premium",
                    "mascota_id": orig.get("pet_id"),
                    "mascota_nombre": "LunaTest",
                }
            ],
        }
        moved = rb.process_and_persist_booking(
            msg="Quiero cambiar mi reserva de las 10 am para las 3 pm",
            client_info=c_info_with_appt,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(moved)
        self.assertTrue(moved.get("rescheduled"), f"Debía marcar rescheduled=True: {moved}")
        self.assertEqual(moved.get("codigo"), orig_code, "Debe conservar EXACTAMENTE el mismo código de reservación")
        self.assertEqual(moved.get("cita_id"), orig_id, "Debe actualizar el mismo registro en BD, no duplicar")
        self.assertEqual(moved.get("previous_time"), "10:00")
        self.assertEqual(moved.get("date"), "2026-12-26")
        self.assertEqual(moved.get("time"), "15:00")

        # Verificar en BD: 1 sola cita con ese código y ahora a las 15:00 VE (10:00 liberado!)
        rows_db = db.q("SELECT id, codigo, fecha_hora FROM citas WHERE codigo=%s AND activo=TRUE", (orig_code,))
        self.assertEqual(len(rows_db), 1)
        self.assertEqual(rb._format_vzla_datetime(rows_db[0]["fecha_hora"]), "2026-12-26 15:00")

        # 3. Reprogramar en 2 turnos ("Quiero cambiar la hora para la tarde" -> "Para las 4 de la tarde")
        mem_2 = [
            {"speaker": "user", "content": "Quiero cambiar la hora de mi reserva del 26 para la tarde"},
            {"speaker": "avatar", "content": "Con gusto, tenemos disponible 2:00, 3:00 y 4:00 p.m. ¿Cuál prefieres?"},
        ]
        moved2 = rb.process_and_persist_booking(
            msg="Para las 4 de la tarde",
            client_info=c_info_with_appt,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=mem_2,
        )
        self.assertIsNotNone(moved2)
        self.assertTrue(moved2.get("rescheduled"))
        self.assertEqual(moved2.get("codigo"), orig_code)
        self.assertEqual(moved2.get("previous_time"), "15:00")
        self.assertEqual(moved2.get("time"), "16:00")

        # Verificar bloque factual de reprogramación sin enlace interno de Google Calendar
        blk = rb.build_portal_live_data_block(
            role="client",
            user_message="Para las 4 de la tarde",
            trusted_session=self.trusted_client_session,
            client_info=c_info_with_appt,
            bcv_cfg=self.bcv_cfg,
            booking_result=moved2,
        )
        self.assertIn("[RESERVA_REPROGRAMADA_EN_PORTAL_Y_CALENDARIO]", blk)
        self.assertIn(orig_code, blk)
        self.assertIn("15:00", blk)
        self.assertIn("16:00", blk)
        self.assertNotIn("calendar.google.com/calendar/render", blk)

    def test_12_cancel_booking_via_avatar_deletes_db_frees_slot_and_ignores_payment_question(self):
        # Crear dos citas: 24 dic 14:00 y 26 dic 10:00
        c24 = rb.process_and_persist_booking(
            msg="Quiero una cita de peluquería para el día 24 a las 2 pm",
            client_info=self.client_info,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        c26 = rb.process_and_persist_booking(
            msg="Quiero una cita de peluquería para el día 26 a las 10 am",
            client_info=self.client_info,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(c24)
        self.assertIsNotNone(c26)
        self.created_cita_ids.extend([c24["cita_id"], c26["cita_id"]])

        c_info_two = {
            **self.client_info,
            "active_appointments": [
                {
                    "id": c24["cita_id"],
                    "codigo": c24["codigo"],
                    "area": "grooming",
                    "fecha_hora": "2026-12-24 14:00:00-04:00",
                    "estado": "confirmada",
                    "step_index": 0,
                    "notas": "Baño Estándar Premium",
                    "mascota_id": c24.get("pet_id"),
                    "mascota_nombre": "LunaTest",
                },
                {
                    "id": c26["cita_id"],
                    "codigo": c26["codigo"],
                    "area": "grooming",
                    "fecha_hora": "2026-12-26 10:00:00-04:00",
                    "estado": "confirmada",
                    "step_index": 0,
                    "notas": "Baño Estándar Premium",
                    "mascota_id": c26.get("pet_id"),
                    "mascota_nombre": "LunaTest",
                },
            ],
        }

        # 1. Pregunta de pago ("¿Cuánto debo cancelar por el servicio?") NO debe cancelar la cita
        pay_res = rb.process_and_persist_booking(
            msg="¿Cuánto debo cancelar por el baño del 26?",
            client_info=c_info_two,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertTrue(pay_res is None or not pay_res.get("cancelled"), "Pregunta de pago no debe cancelar la cita")

        # 2. Frase literal de Bellita: cancelar la del 26 de diciembre a las 10 am
        canc = rb.process_and_persist_booking(
            msg="La reserva que tengo para el dia 26 de diciembre a las 10 am no podre ir ya que nos iremos de viaje puedes cancelarla?",
            client_info=c_info_two,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(canc)
        self.assertTrue(canc.get("cancelled"))
        self.assertEqual(canc.get("codigo"), c26["codigo"])
        self.assertEqual(canc.get("date"), "2026-12-26")
        self.assertEqual(canc.get("time"), "10:00")

        # 3. Verificar en BD: 26 dic quedó activo=FALSE y estado='cancelada'; 24 dic sigue INTACTA!
        r26 = db.q("SELECT estado, activo FROM citas WHERE id=%s", (c26["cita_id"],), one=True)
        r24 = db.q("SELECT estado, activo FROM citas WHERE id=%s", (c24["cita_id"],), one=True)
        self.assertEqual(r26["estado"], "cancelada")
        self.assertFalse(bool(r26["activo"]))
        self.assertEqual(r24["estado"], "confirmada")
        self.assertTrue(bool(r24["activo"]))

        # 4. Bloque factual para Leia sin enlace de Google Calendar
        blk = rb.build_portal_live_data_block(
            role="client",
            user_message="puedes cancelarla?",
            trusted_session=self.trusted_client_session,
            client_info=c_info_two,
            bcv_cfg=self.bcv_cfg,
            booking_result=canc,
        )
        self.assertIn("[RESERVA_CANCELADA_Y_ELIMINADA_EN_PORTAL_Y_CALENDARIO]", blk)
        self.assertIn(c26["codigo"], blk)
        self.assertNotIn("calendar.google.com/calendar/render", blk)

    def test_13_inquiry_or_complaint_never_creates_phantom_booking(self):
        """Consultas o reclamos sobre reservas existentes (ej. 'sigue saliendo el 26 a las 10') NUNCA deben crear una reserva nueva."""
        for phrase in [
            "¿Por qué sigue saliendo la reserva del 26 de diciembre a las 10 am en el calendario?",
            "Revisa la reserva de grooming del 26 a las 10 am por favor",
            "Me llegó el screen pop de cancelación pero sigue apareciendo el 26 a las 10 am",
            "¿Cuáles son mis citas del 26 a las 10?",
        ]:
            res = rb.process_and_persist_booking(
                msg=phrase,
                client_info=self.client_info,
                body={},
                approval_mode="manual",
                bcv_cfg=self.bcv_cfg,
                require_verified_session=True,
                trusted_session=self.trusted_client_session,
                conversation_memory=[],
            )
            self.assertIsNone(res, f"No debía crear reserva fantasma para: {phrase}")

    def test_14_confirmation_adelante_proceder_and_date_correction_to_dec25(self):
        """Confirmaciones 'Proceder' / 'Okay, adelante' deben tomar la fecha/hora propuesta por el asistente (25 dic 11:00) y corregir/reprogramar una cita del 26 dic."""
        # 1. Crear cita existente del 26 dic 11:00
        orig = rb.process_and_persist_booking(
            msg="Quiero reservar Circuito Grooming Spa para el 26 de diciembre a las 11 am",
            client_info=self.client_info,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(orig)
        if orig.get("cita_id"):
            self.created_cita_ids.append(orig["cita_id"])
        self.assertEqual(orig.get("date"), "2026-12-26")

        c_info_with_orig = dict(self.client_info)
        c_info_with_orig["active_appointments"] = [{
            "id": orig["cita_id"],
            "codigo": orig["codigo"],
            "area": "grooming",
            "fecha_hora": "2026-12-26 11:00:00-04:00",
            "estado": "confirmada",
            "notas": "Circuito Grooming Spa (7 Estaciones)",
            "mascota_id": self.pet_id,
            "mascota_nombre": "Luna",
        }]

        # 2. Sofía corrige la fecha a viernes 25 dic 11:00 y en el turno siguiente dice "Proceder"
        conv_mem = [
            {"speaker": "user", "content": "Se equivocó, se solicita para que sea el viernes 25 de diciembre a las 11 de la mañana con Circuito Grooming Spa"},
            {"speaker": "assistant", "content": "Con gusto, Sofía. ¿Deseas proceder a corregir tu cita para el viernes 25 de diciembre a las 11:00 a.m. en Circuito Grooming Spa?"},
        ]
        res = rb.process_and_persist_booking(
            msg="Proceder",
            client_info=c_info_with_orig,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=conv_mem,
        )
        self.assertIsNotNone(res, "'Proceder' debe ejecutar la corrección de fecha a viernes 25 dic 11:00")
        self.assertTrue(res.get("rescheduled"))
        self.assertEqual(res.get("codigo"), orig["codigo"])
        self.assertEqual(res.get("date"), "2026-12-25")
        self.assertEqual(res.get("time"), "11:00")

    def test_15_transfer_to_another_day_same_time_even_with_anular(self):
        """'anular la del 26 y transferirla para el día 25 a la misma hora' debe reprogramar al 25 a la misma hora (11:00), NO cancelar ni fallar por falta de hora numérica."""
        orig = rb.process_and_persist_booking(
            msg="Quiero reservar Circuito Grooming Spa para el 26 de diciembre a las 11 am",
            client_info=self.client_info,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(orig)
        if orig.get("cita_id"):
            self.created_cita_ids.append(orig["cita_id"])

        c_info_with_orig = dict(self.client_info)
        c_info_with_orig["active_appointments"] = [{
            "id": orig["cita_id"],
            "codigo": orig["codigo"],
            "area": "grooming",
            "fecha_hora": "2026-12-26 11:00:00-04:00",
            "estado": "confirmada",
            "notas": "Circuito Grooming Spa (7 Estaciones)",
            "mascota_id": self.pet_id,
            "mascota_nombre": "Luna",
        }]

        res = rb.process_and_persist_booking(
            msg=f"Por favor anula la reservación {orig['codigo'].replace('PEND-', '')} del día 26 y transfiérela para el día 25 a la misma hora",
            client_info=c_info_with_orig,
            body={},
            approval_mode="auto",
            bcv_cfg=self.bcv_cfg,
            require_verified_session=True,
            trusted_session=self.trusted_client_session,
            conversation_memory=[],
        )
        self.assertIsNotNone(res, "Debe ejecutar reprogramación de fecha conservando la misma hora")
        self.assertTrue(res.get("rescheduled"))
        self.assertFalse(res.get("cancelled", False))
        self.assertEqual(res.get("codigo"), orig["codigo"])
        self.assertEqual(res.get("date"), "2026-12-25")
        self.assertEqual(res.get("time"), "11:00")


if __name__ == "__main__":
    unittest.main()
