import os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.validation.schema_mapper import map_headers, normalize_header, source_profile_signature, classify_header
from app.validation.registry import MappingRegistry


def H(*names):
    return {i + 1: n for i, n in enumerate(names)}


BASE = ["VisitNo", "Priority", "Ward_Category", "AdmissionTime", "VitalTime", "DISCHARGE_DATE"]


class LevelA(unittest.TestCase):
    def test_formatting_variants(self):
        for src, canon in [("MRNO", "MRNo"), ("mrno", "MRNo"), ("MR_No", "MRNo"), ("MR No", "MRNo"), ("mr_no", "MRNo"), (" MRNo ", "MRNo"),
                           ("visit_no", "VisitNo"), ("VISITNO", "VisitNo"), ("Visit No", "VisitNo"), ("WARD_CATEGORY", "Ward_Category"),
                           ("ward category", "Ward_Category"), ("vital_time", "VitalTime"), ("Discharge Date", "DISCHARGE_DATE"),
                           ("h_rate", "HRate"), ("HRATE", "HRate"), ("r_rate", "RRate"), ("blood_pressure", "BloodPressure"), ("BLOOD PRESSURE", "BloodPressure"),
                           ("Vital-Time", "VitalTime")]:
            lvl, c, _n = classify_header(src)
            self.assertEqual((lvl, c), ("A", canon), src)

    def test_mrno_vs_MRNO_end_to_end_mapping(self):
        r = map_headers(H("MRNO", *BASE, "ER"))
        self.assertEqual(r.columns["MRNo"], 1)
        self.assertEqual(r.missing_required, [])


class LevelB(unittest.TestCase):
    def test_loc_code_maps_to_ER(self):
        r = map_headers(H("MRNo", "loc_code", *BASE))
        self.assertEqual(r.used_headers["ER"], "loc_code")
        self.assertEqual(r.applied_levels["ER"], "B")
        self.assertFalse(r.collisions)

    def test_both_er_and_loc_code_keeps_both_and_compares(self):
        r = map_headers(H("MRNo", "ER", "loc_code", *BASE))
        self.assertEqual(r.used_headers["ER"], "ER")
        self.assertEqual(r.secondary["ER"][0], "loc_code")           # second column is kept for value comparison
        self.assertEqual([c.kind for c in r.collisions], ["dual_semantic"])

    def test_reviewer_can_pick_loc_code_on_dual_columns(self):
        r = map_headers(H("MRNo", "ER", "loc_code", *BASE), overrides={"ER": "loc_code"})
        self.assertEqual(r.used_headers["ER"], "loc_code")


class LevelC(unittest.TestCase):
    def test_visit_date_never_automatic(self):
        r = map_headers(H("MRNo", "ER", "VISIT_DATE", "VisitNo", "Priority", "Ward_Category", "VitalTime", "DISCHARGE_DATE"))
        self.assertNotIn("AdmissionTime", r.columns)
        self.assertEqual([m.header for m in r.pending_conditional], ["VISIT_DATE"])
        self.assertIn("AdmissionTime", r.missing_required)
        self.assertTrue(r.blocking)

    def test_applied_only_with_approved_profile(self):
        h = H("MRNo", "ER", "VISIT_DATE", "VisitNo", "Priority", "Ward_Category", "VitalTime", "DISCHARGE_DATE")
        r = map_headers(h, approvals={"AdmissionTime": "VISIT_DATE"})
        self.assertEqual(r.columns["AdmissionTime"], 3)
        self.assertFalse(r.pending_conditional)

    def test_revoked_mapping_not_applied(self):
        h = H("MRNo", "ER", "VISIT_DATE", "VisitNo", "Priority", "Ward_Category", "VitalTime", "DISCHARGE_DATE")
        r = map_headers(h, approvals={"AdmissionTime": "VISIT_DATE"}, rejected=[("AdmissionTime", "VISIT_DATE")])
        self.assertNotIn("AdmissionTime", r.columns)


class LevelD(unittest.TestCase):
    def test_unknown_header_listed_with_candidates_never_mapped(self):
        r = map_headers(H("MRNo", "ER", "Patient_MRN", *BASE))
        self.assertEqual([m.header for m in r.unknown], ["Patient_MRN"])
        self.assertTrue(r.unknown[0].suggestions)
        self.assertEqual(r.columns["MRNo"], 1)                       # the exact MRNo column wins; Patient_MRN is not fuzzy-merged

    def test_duplicate_normalised_headers_are_a_blocking_collision(self):
        r = map_headers(H("MRNo", "MR_No", "ER", *BASE))
        self.assertEqual([c.kind for c in r.collisions_blocking], ["duplicate_format"])
        self.assertNotIn("MRNo", r.columns)                          # neither silently chosen
        self.assertIn("MRNo", r.missing_required)

    def test_exact_duplicate_header_collision(self):
        r = map_headers(H("MRNo", "ER", "ER", *BASE))
        self.assertEqual([c.kind for c in r.collisions_blocking], ["dual_exact"])

    def test_collision_resolved_by_reviewer_selection(self):
        r = map_headers(H("MRNo", "MR_No", "ER", *BASE), overrides={"MRNo": "MR_No"})
        self.assertEqual(r.used_headers["MRNo"], "MR_No")
        self.assertFalse(r.collisions_blocking)


class RegistryScope(unittest.TestCase):
    def test_approval_is_profile_scoped_revocable_and_audited(self):
        reg = MappingRegistry(tempfile.mkdtemp())
        sigA = source_profile_signature(["MRNo", "VISIT_DATE"])
        sigB = source_profile_signature(["MRNo", "VISIT_DATE", "Other"])
        reg.approve(sigA, "AdmissionTime", "VISIT_DATE", "Dr A", "LIS reference 12")
        self.assertEqual(reg.approvals_for(sigA)[0], {"AdmissionTime": "VISIT_DATE"})
        self.assertEqual(reg.approvals_for(sigB)[0], {})              # not global: another layout is not trusted
        reg.revoke(sigA, "AdmissionTime", "VISIT_DATE", "Dr B", "wrong column")
        self.assertEqual(reg.approvals_for(sigA)[0], {})
        reg.approve(sigA, "AdmissionTime", "VISIT_DATE", "Dr A", "re-verified")
        self.assertEqual(reg.approvals_for(sigA)[0], {"AdmissionTime": "VISIT_DATE"})
        events = [e["event"] for e in reg.read_audit()]
        self.assertEqual(events, ["mapping_approved", "mapping_revoked", "mapping_approved"])

    def test_approval_requires_reviewer_and_reason(self):
        reg = MappingRegistry(tempfile.mkdtemp())
        with self.assertRaises(ValueError):
            reg.approve("x", "AdmissionTime", "VISIT_DATE", "", "")
        with self.assertRaises(ValueError):
            reg.approve("x", "NotAField", "VISIT_DATE", "Dr A", "reason")

    def test_registry_holds_no_patient_values(self):
        reg = MappingRegistry(tempfile.mkdtemp())
        reg.approve("p", "AdmissionTime", "VISIT_DATE", "Dr A", "ref", validation={"sample_checked": True})
        txt = open(reg.path).read()
        self.assertNotIn("900000001", txt)


if __name__ == "__main__":
    unittest.main()
