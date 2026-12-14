"""
stageCatalog.py — Catálogo canónico de etapas operativas por área (Fase 1, aditivo)
====================================================================================
Centraliza en el backend la relación entre el índice numérico (`stepIndex`, 0-based)
y la etapa operativa correspondiente de cada área (`grooming`, `clinica`, `hotel`, `tienda`),
alineado con `static/js/adminEngine.js`.

Reglas de diseño (Fase 1):
- 100% aditivo: preserva `stepIndex` para compatibilidad con el frontend existente.
- Separa estrictamente las escalas por área (una etapa de clínica NUNCA se interpreta como grooming).
- Distingue explícitamente etapa del circuito (`stage_*`) de puesto físico (`workstation`).
- Declara honestamente que `stage_target_min` es tiempo estándar estimado del catálogo, no duración medida.
- Si un índice no existe en el catálogo del área, marca `mapped=False` ("Sin mapeo") sin inventar equivalencias.
"""

from typing import Any, Dict, List, Optional

STAGE_CATALOG_VERSION = "2026.12.14-f1"

STAGE_CATALOG: Dict[str, List[Dict[str, Any]]] = {
    "grooming": [
        {
            "step_index": 0,
            "stage_order": 1,
            "stage_code": "RESERVA",
            "stage_name": "Reserva Confirmada",
            "target_min": 15,
            "service_state": "waiting",
            "requires_check": False,
        },
        {
            "step_index": 1,
            "stage_order": 2,
            "stage_code": "RECIBIDO",
            "stage_name": "Recibido / Admisión",
            "target_min": 5,
            "service_state": "waiting",
            "requires_check": False,
        },
        {
            "step_index": 2,
            "stage_order": 3,
            "stage_code": "REVISION_DERMICA",
            "stage_name": "Revisión Dérmica (Vision AI)",
            "target_min": 8,
            "service_state": "in_service",
            "requires_check": True,
        },
        {
            "step_index": 3,
            "stage_order": 4,
            "stage_code": "BANO_SPA",
            "stage_name": "Baño Spa Hipoalergénico",
            "target_min": 15,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 4,
            "stage_order": 5,
            "stage_code": "SECADO",
            "stage_name": "Secado / Deslanado",
            "target_min": 12,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 5,
            "stage_order": 6,
            "stage_code": "CORTE_GROOMING",
            "stage_name": "Corte Grooming & Hidratación de Pulpejos",
            "target_min": 20,
            "service_state": "in_service",
            "requires_check": True,
        },
        {
            "step_index": 6,
            "stage_order": 7,
            "stage_code": "LISTO_QC",
            "stage_name": "Listo / Control de Calidad",
            "target_min": 5,
            "service_state": "ready",
            "requires_check": True,
        },
        {
            "step_index": 7,
            "stage_order": 8,
            "stage_code": "ENTREGADO",
            "stage_name": "Entregado & Salida",
            "target_min": 5,
            "service_state": "completed",
            "requires_check": False,
        },
    ],
    "clinica": [
        {
            "step_index": 0,
            "stage_order": 1,
            "stage_code": "RESERVA_CLINICA",
            "stage_name": "Reserva Confirmada",
            "target_min": 15,
            "service_state": "waiting",
            "requires_check": False,
        },
        {
            "step_index": 1,
            "stage_order": 2,
            "stage_code": "ADMISION_CLINICA",
            "stage_name": "Recibido / Admisión",
            "target_min": 10,
            "service_state": "waiting",
            "requires_check": False,
        },
        {
            "step_index": 2,
            "stage_order": 3,
            "stage_code": "TRIAJE_MEDICO",
            "stage_name": "Triaje Médico & Evaluación",
            "target_min": 20,
            "service_state": "in_service",
            "requires_check": True,
        },
        {
            "step_index": 3,
            "stage_order": 4,
            "stage_code": "CONSULTA_DIAGNOSTICO",
            "stage_name": "Consulta & Diagnóstico",
            "target_min": 30,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 4,
            "stage_order": 5,
            "stage_code": "EXAMENES_ESPECIALIZADOS",
            "stage_name": "Diagnóstico Especializado & Exámenes",
            "target_min": 45,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 5,
            "stage_order": 6,
            "stage_code": "HOSPITALIZACION_UVI",
            "stage_name": "Hospitalización / UVI",
            "target_min": 60,
            "service_state": "in_service",
            "requires_check": True,
        },
        {
            "step_index": 6,
            "stage_order": 7,
            "stage_code": "ALTA_MEDICA",
            "stage_name": "Culminación de Examen / Alta Médica",
            "target_min": 15,
            "service_state": "ready",
            "requires_check": True,
        },
        {
            "step_index": 7,
            "stage_order": 8,
            "stage_code": "ENTREGADO_CLINICA",
            "stage_name": "Dado de Alta / Entregado a Tutor",
            "target_min": 5,
            "service_state": "completed",
            "requires_check": False,
        },
    ],
    "hotel": [
        {
            "step_index": 0,
            "stage_order": 1,
            "stage_code": "RESERVA_HOTEL",
            "stage_name": "Reserva Confirmada",
            "target_min": 15,
            "service_state": "waiting",
            "requires_check": False,
        },
        {
            "step_index": 1,
            "stage_order": 2,
            "stage_code": "CHECKIN_HOTEL",
            "stage_name": "Check-in / Admisión Hotel",
            "target_min": 10,
            "service_state": "waiting",
            "requires_check": False,
        },
        {
            "step_index": 2,
            "stage_order": 3,
            "stage_code": "ASIGNACION_SUITE",
            "stage_name": "Asignación Suite Bioclimática",
            "target_min": 10,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 3,
            "stage_order": 4,
            "stage_code": "ALIMENTACION_RECREACION",
            "stage_name": "Alimentación & Recreación",
            "target_min": 30,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 4,
            "stage_order": 5,
            "stage_code": "PASEO_VIP",
            "stage_name": "Paseo VIP",
            "target_min": 20,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 5,
            "stage_order": 6,
            "stage_code": "CHECKOUT_HOTEL",
            "stage_name": "Check-out / Entregado",
            "target_min": 10,
            "service_state": "completed",
            "requires_check": False,
        },
    ],
    "tienda": [
        {
            "step_index": 0,
            "stage_order": 1,
            "stage_code": "ATENCION_BOUTIQUE",
            "stage_name": "Atención Boutique / Selección",
            "target_min": 10,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 1,
            "stage_order": 2,
            "stage_code": "ASESORIA_NUTRICIONAL",
            "stage_name": "Asesoramiento Nutricional VIP",
            "target_min": 15,
            "service_state": "in_service",
            "requires_check": False,
        },
        {
            "step_index": 2,
            "stage_order": 3,
            "stage_code": "FACTURACION_EMPAQUE",
            "stage_name": "Facturación & Empaque",
            "target_min": 5,
            "service_state": "ready",
            "requires_check": False,
        },
        {
            "step_index": 3,
            "stage_order": 4,
            "stage_code": "ENTREGADO_TIENDA",
            "stage_name": "Entregado / Despachado",
            "target_min": 5,
            "service_state": "completed",
            "requires_check": False,
        },
    ],
}

AREA_DISPLAY_NAMES: Dict[str, str] = {
    "grooming": "Grooming",
    "clinica": "Clínica",
    "hotel": "Hotel",
    "tienda": "Tienda",
}

SERVICE_STATE_LABELS_ES: Dict[str, str] = {
    "waiting": "en espera",
    "in_service": "en atención",
    "ready": "listo para retiro/alta",
    "completed": "entregado",
    "unknown": "sin mapeo",
}


def normalize_area(area: Optional[str]) -> str:
    raw = str(area or "").strip().lower()
    if raw in ("clinica", "clínica", "veterinaria", "consulta", "medica", "médica"):
        return "clinica"
    if raw in ("hotel", "hospedaje", "guarderia", "guardería"):
        return "hotel"
    if raw in ("tienda", "boutique", "store", "farmacia"):
        return "tienda"
    if raw in ("grooming", "estetica", "estética", "spa", "bano", "baño"):
        return "grooming"
    return raw or "grooming"


def resolve_stage(area: Optional[str], step_index: Any) -> Dict[str, Any]:
    """
    Resuelve la etapa operativa canónica para (area, step_index).
    Si el índice es inválido o fuera de rango, devuelve mapped=False ("Sin mapeo")
    sin inventar equivalencias ni mezclar áreas.
    """
    norm_area = normalize_area(area)
    stages = STAGE_CATALOG.get(norm_area)
    area_label = AREA_DISPLAY_NAMES.get(norm_area, norm_area.title())

    idx: Optional[int] = None
    if step_index is not None and str(step_index).strip() != "":
        try:
            idx = int(step_index)
        except (TypeError, ValueError):
            idx = None

    if stages and idx is not None and 0 <= idx < len(stages):
        st = stages[idx]
        total = len(stages)
        state = st["service_state"]
        state_es = SERVICE_STATE_LABELS_ES.get(state, state)
        return {
            "stage_mapped": True,
            "stage_area": norm_area,
            "stage_area_label": area_label,
            "stage_index": idx,
            "stage_order": st["stage_order"],
            "stage_total": total,
            "stage_code": st["stage_code"],
            "stage_name": st["stage_name"],
            "stage_target_min": st["target_min"],
            "stage_requires_check": bool(st.get("requires_check", False)),
            "service_state": state,
            "service_state_label": state_es,
            "stage_label_full": f"Etapa {st['stage_order']}/{total}: {st['stage_name']} ({area_label} · {state_es})",
        }

    total = len(stages) if stages else 0
    return {
        "stage_mapped": False,
        "stage_area": norm_area,
        "stage_area_label": area_label,
        "stage_index": idx,
        "stage_order": (idx + 1) if idx is not None else None,
        "stage_total": total,
        "stage_code": "UNMAPPED",
        "stage_name": "Sin mapeo",
        "stage_target_min": None,
        "stage_requires_check": False,
        "service_state": "unknown",
        "service_state_label": "sin mapeo",
        "stage_label_full": f"Sin mapeo (área={area_label}, stepIndex={step_index})",
    }


def enrich_pet_status_record(pet: Dict[str, Any]) -> Dict[str, Any]:
    """
    Devuelve una copia del registro de `pet-status` enriquecida ADITIVAMENTE con
    los metadatos de etapa del área correspondiente, preservando `stepIndex` y
    todos los campos originales sin alterarlos.
    """
    if not isinstance(pet, dict):
        return pet
    out = dict(pet)
    raw_idx = out.get("stepIndex")
    if raw_idx is None:
        raw_idx = out.get("step_index")
    stage_meta = resolve_stage(out.get("area"), raw_idx)
    out.update(stage_meta)
    return out


def get_catalog_payload() -> Dict[str, Any]:
    return {
        "status": "success",
        "version": STAGE_CATALOG_VERSION,
        "scale_note": (
            "Las etapas (stage_order / step_index) corresponden al circuito operativo de cada área "
            "(grooming, clinica, hotel, tienda) y NO equivalen a puestos físicos de trabajo (workstation). "
            "target_min representa tiempo estándar estimado del protocolo, no duración real medida."
        ),
        "areas": {
            area: {
                "area": area,
                "label": AREA_DISPLAY_NAMES.get(area, area.title()),
                "total_stages": len(stages),
                "stages": stages,
            }
            for area, stages in STAGE_CATALOG.items()
        },
    }
