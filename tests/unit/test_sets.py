import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from datetime import timedelta
from helpers import *
from app.calculations.sets import EventRecord, compute_set_compliance
from app.models.setschema import SetSchema

MIN = 60_000
ADM = 4_000_000_000_000


def ev(i, minute, sets=None, counts=None):
    return EventRecord("E%d" % i, ADM + minute * MIN, set_ids=sets or [], set_counts=counts or [], rows=1, source_ref="r%d" % i)


def sids(ev_no, n):
    return ["S%d-%d" % (ev_no, k) for k in range(n)]


class SetModelA(unittest.TestCase):
    def test_five_sets_every_event(self):
        events = [ev(i, 100 * i, sids(i, 5)) for i in range(1, 6)]
        r = compute_set_compliance("A", ADM, ADM + 600 * MIN, 120, events, 5)
        self.assertTrue(r.set_complete)
        self.assertTrue(r.overall_compliant)
        self.assertEqual(r.complete_events, 5)

    def test_one_event_with_four_sets_fails_whole_visit(self):
        events = [ev(i, 100 * i, sids(i, 4 if i == 3 else 5)) for i in range(1, 6)]
        r = compute_set_compliance("A", ADM, ADM + 600 * MIN, 120, events, 5)
        self.assertFalse(r.set_complete)
        self.assertFalse(r.overall_compliant)
        self.assertEqual((r.complete_events, r.incomplete_events), (4, 1))
        self.assertEqual(r.obligations[2].verified_sets, 4)

    def test_missing_required_event_stays_visible(self):
        events = [ev(i, 100 * i, sids(i, 5)) for i in range(1, 5)]            # 4 of 5 events
        r = compute_set_compliance("A", ADM, ADM + 600 * MIN, 120, events, 5)
        self.assertEqual(len(r.obligations), 5)
        self.assertEqual(r.obligations[4].timing, "Missing")
        self.assertEqual(r.obligations[4].verified_sets, 0)
        self.assertEqual(r.missing_events, 1)
        self.assertFalse(r.overall_compliant)

    def test_duplicate_set_ids_not_counted_twice(self):
        events = [ev(1, 100, ["A", "A", "A", "A", "A"])]                      # five rows, one distinct set
        r = compute_set_compliance("A", ADM, ADM + 130 * MIN, 120, events, 5)
        self.assertEqual(r.obligations[0].verified_sets, 1)
        events = [ev(1, 100, sids(1, 5)), ev(2, 220, sids(1, 5))]             # ids reused by a second event
        r = compute_set_compliance("A", ADM, ADM + 250 * MIN, 120, events, 5)
        self.assertEqual(r.obligations[1].verified_sets, 0)
        self.assertEqual(r.issues["duplicate_set_identifier"], 5)

    def test_multiple_component_rows_of_one_event_do_not_inflate(self):
        # 5 component rows (different vital signs) of ONE set must be 1 set, not 5 sets
        events = [ev(1, 100, ["S1"] * 5)]
        r = compute_set_compliance("A", ADM, ADM + 130 * MIN, 120, events, 5)
        self.assertEqual(r.obligations[0].verified_sets, 1)
        self.assertFalse(r.set_complete)

    def test_missing_set_identifiers_not_counted(self):
        events = [ev(1, 100, ["", "", "S1", "S2", "S3"])]
        r = compute_set_compliance("A", ADM, ADM + 130 * MIN, 120, events, 5)
        self.assertEqual(r.obligations[0].verified_sets, 3)
        self.assertEqual(r.issues["set_rows_missing_identifier"], 2)

    def test_zero_expected_events_vacuously_complete(self):
        r = compute_set_compliance("A", ADM, ADM + 60 * MIN, 120, [], 5)
        self.assertEqual((r.set_complete, r.overall_compliant, len(r.obligations)), (True, True, 0))

    def test_complete_sets_but_late_timing_is_not_overall_compliant(self):
        events = [ev(1, 130, sids(1, 5)), ev(2, 245, sids(2, 5))]            # first gap 130 > 120
        r = compute_set_compliance("A", ADM, ADM + 250 * MIN, 120, events, 5)
        self.assertTrue(r.set_complete)
        self.assertFalse(r.monitoring.compliant)
        self.assertFalse(r.overall_compliant)


class SetModelB(unittest.TestCase):
    def test_authoritative_counts(self):
        r = compute_set_compliance("B", ADM, ADM + 130 * MIN, 120, [ev(1, 100, counts=[5.0, 5.0])], 5)
        self.assertEqual(r.obligations[0].verified_sets, 5)

    def test_negative_or_conflicting_counts_invalid(self):
        r = compute_set_compliance("B", ADM, ADM + 130 * MIN, 120, [ev(1, 100, counts=[-1.0])], 5)
        self.assertEqual((r.obligations[0].verified_sets, r.issues["invalid_set_count"]), (0, 1))
        r = compute_set_compliance("B", ADM, ADM + 130 * MIN, 120, [ev(1, 100, counts=[5.0, 4.0])], 5)
        self.assertEqual(r.issues["conflicting_set_count"], 1)

    def test_component_row_count_is_not_a_set_count(self):
        # 5 rows without a count column => no authoritative count => 0 verified, flagged
        r = compute_set_compliance("B", ADM, ADM + 130 * MIN, 120, [EventRecord("E1", ADM + 100 * MIN, rows=5)], 5)
        self.assertEqual(r.obligations[0].verified_sets, 0)
        self.assertEqual(r.issues["event_without_set_count"], 1)


class SchemaPipeline(unittest.TestCase):
    def _rows(self, n_sets):
        rows = []
        adm = T0
        dis = adm + timedelta(minutes=130)
        for k in range(n_sets):
            rows.append(rec(adm=adm, vital=adm + timedelta(minutes=100), dis=dis, EventID="EV1", SetID="S%d" % k))
        return rows

    def test_schema_requires_approval_and_valid_model(self):
        self.assertTrue(SetSchema("Z", "").validate())
        self.assertTrue(SetSchema("A", "EventID", "SetID").validate())          # no approved_by
        self.assertFalse(SetSchema("A", "EventID", "SetID", approved_by="Clinical lead").validate())

    def test_pipeline_model_a_from_workbook(self):
        sch = SetSchema("A", "EventID", "SetID", approved_by="Test")
        an, _, _ = analyze([("Raw", self._rows(5), "visible")], set_schema=sch, extra_headers=("EventID", "SetID"))
        self.assertEqual(an.set_status, "calculated")
        self.assertTrue(one(an).set_result.overall_compliant)
        an, _, _ = analyze([("Raw", self._rows(4), "visible")], set_schema=sch, extra_headers=("EventID", "SetID"))
        self.assertFalse(one(an).set_result.overall_compliant)
        self.assertTrue(an.reconciled)

    def test_missing_schema_means_unavailable_not_zero(self):
        an, _, _ = analyze([("Raw", self._rows(5), "visible")], extra_headers=("EventID", "SetID"))
        self.assertEqual(an.set_status, "unavailable")
        self.assertIsNone(one(an).set_result)

    def test_full_report_with_set_data(self):
        from app.services.generate import generate
        import tempfile
        sch = SetSchema("A", "EventID", "SetID", approved_by="Test")
        d = tempfile.mkdtemp(); src = os.path.join(d, "in.xlsx"); out = os.path.join(d, "o.xlsx")
        make_workbook(src, [("Raw", self._rows(5) + self._rows(3)[:0], "visible")], extra_headers=("EventID", "SetID"))
        res = generate(src, out, 2026, 10, work_dir=d, set_schema=sch)
        self.assertEqual(res.status, "completed", res.message)
        self.assertTrue(all(ok for _n, ok, _d in res.verification))

    def test_schema_column_missing_in_workbook_marks_unavailable(self):
        from app.services.generate import generate
        import tempfile
        sch = SetSchema("A", "NoSuchEvent", "SetID", approved_by="Test")
        d = tempfile.mkdtemp(); src = os.path.join(d, "in.xlsx"); out = os.path.join(d, "o.xlsx")
        make_workbook(src, [("Raw", self._rows(5), "visible")], extra_headers=("EventID", "SetID"))
        res = generate(src, out, 2026, 10, work_dir=d, set_schema=sch)
        self.assertEqual(res.status, "partial")
        self.assertIn("NoSuchEvent", " ".join(res.warnings))


if __name__ == "__main__":
    unittest.main()
