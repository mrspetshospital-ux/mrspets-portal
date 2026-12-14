import os
import sys
import unittest
from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import executiveOperationalContext as eoc  # noqa: E402
import server  # noqa: E402
import stageCatalog as sc  # noqa: E402


class TestStageCatalogPhase1(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(server.app)

    def test_01_stages_catalog_endpoint_returns_all_four_areas(self):
        r = self.client.get("/api/v1/pet-status/stages")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body.get("status"), "success")
        areas = body.get("areas") or {}
        for k in ("grooming", "clinica", "hotel", "tienda"):
            self.assertIn(k, areas)
            self.assertGreater(areas[k]["total_stages"], 0)
        self.assertEqual(areas["grooming"]["total_stages"], 8)
        self.assertEqual(areas["clinica"]["total_stages"], 8)
        self.assertIn("workstation", body.get("scale_note", "").lower())

    def test_02_resolve_stage_separates_grooming_from_clinica_and_marks_unmapped(self):
        buga_3 = sc.resolve_stage("grooming", 3)
        self.assertTrue(buga_3["stage_mapped"])
        self.assertEqual(buga_3["stage_area"], "grooming")
        self.assertEqual(buga_3["stage_order"], 4)
        self.assertEqual(buga_3["stage_code"], "BANO_SPA")
        self.assertIn("Baño Spa", buga_3["stage_name"])
        self.assertEqual(buga_3["service_state"], "in_service")

        buga_4 = sc.resolve_stage("grooming", 4)
        self.assertEqual(buga_4["stage_order"], 5)
        self.assertEqual(buga_4["stage_code"], "SECADO")
        self.assertIn("Secado", buga_4["stage_name"])

        thor_clinica = sc.resolve_stage("clinica", 6)
        self.assertTrue(thor_clinica["stage_mapped"])
        self.assertEqual(thor_clinica["stage_area"], "clinica")
        self.assertEqual(thor_clinica["stage_code"], "ALTA_MEDICA")
        self.assertIn("Alta Médica", thor_clinica["stage_name"])
        self.assertEqual(thor_clinica["service_state"], "ready")

        unmapped = sc.resolve_stage("grooming", 99)
        self.assertFalse(unmapped["stage_mapped"])
        self.assertEqual(unmapped["stage_code"], "UNMAPPED")
        self.assertEqual(unmapped["stage_name"], "Sin mapeo")

    def test_03_pet_status_live_and_poll_enrich_additively_preserving_stepIndex(self):
        with server._live_pet_status_lock:
            backup = dict(server._live_pet_status_cache)
            backup_rev = server._live_pet_status_revision
            server._live_pet_status_cache["QA-BUGA"] = {
                "id": "QA-BUGA",
                "petName": "Buga",
                "area": "grooming",
                "stepIndex": 4,
                "turnTicket": "G-005",
            }
            server._live_pet_status_cache["QA-THOR"] = {
                "id": "QA-THOR",
                "petName": "Thor",
                "area": "clinica",
                "stepIndex": 6,
                "turnTicket": "C-001",
            }
            server._live_pet_status_revision += 1

        try:
            r_live = self.client.get("/api/v1/pet-status/live")
            self.assertEqual(r_live.status_code, 200)
            pets = {p["id"]: p for p in (r_live.json().get("pets") or [])}
            self.assertIn("QA-BUGA", pets)
            self.assertEqual(pets["QA-BUGA"]["stepIndex"], 4)
            self.assertEqual(pets["QA-BUGA"]["stage_code"], "SECADO")
            self.assertEqual(pets["QA-BUGA"]["stage_area"], "grooming")
            self.assertEqual(pets["QA-BUGA"]["service_state"], "in_service")

            self.assertIn("QA-THOR", pets)
            self.assertEqual(pets["QA-THOR"]["stepIndex"], 6)
            self.assertEqual(pets["QA-THOR"]["stage_code"], "ALTA_MEDICA")
            self.assertEqual(pets["QA-THOR"]["stage_area"], "clinica")
            self.assertEqual(pets["QA-THOR"]["service_state"], "ready")

            r_poll = self.client.get(f"/api/v1/pet-status/poll?since={backup_rev}")
            self.assertEqual(r_poll.status_code, 200)
            poll_pets = {p["id"]: p for p in (r_poll.json().get("pets") or [])}
            self.assertEqual(poll_pets["QA-BUGA"]["stage_code"], "SECADO")
        finally:
            with server._live_pet_status_lock:
                server._live_pet_status_cache.clear()
                server._live_pet_status_cache.update(backup)
                server._live_pet_status_revision = backup_rev

    def test_04_executive_context_resolves_named_stages_for_dalybell_and_harryt(self):
        snapshot = {
            "pets": [
                {"id": "PET-109", "petName": "Buga", "area": "grooming", "stepIndex": 4, "turnTicket": "G-005"},
                {"id": "PET-108", "petName": "Thor", "area": "clinica", "stepIndex": 6, "turnTicket": "C-001"},
                {"id": "PET-104", "petName": "Luna", "area": "hotel", "stepIndex": 0, "turnTicket": "H-001"},
            ]
        }
        dalybell_sess = {
            "role": "admin",
            "subject_id": "staff_dalybell",
            "username": "dalybell",
            "name": "Dalybell Ramírez",
        }
        blk = eoc.build_executive_operational_block(
            trusted_session=dalybell_sess,
            role="staff",
            user_message="¿En qué estatus está la princesa Buga?",
            bcv_cfg={"rate": 939.32},
            pet_status_snapshot=snapshot,
        )
        self.assertIn("Buga", blk)
        self.assertIn("Secado / Deslanado", blk)
        self.assertIn("en atención", blk)
        self.assertIn("Thor", blk)
        self.assertIn("Culminación de Examen / Alta Médica", blk)
        self.assertNotIn("est.4", blk)
        self.assertLessEqual(len(blk), eoc.MAX_EXECUTIVE_BLOCK_CHARS)


if __name__ == "__main__":
    unittest.main()
