import os, random, sys, unittest
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.calculations.monitoring import compute_monitoring
from app.calculations.timeutil import datetime_to_ms
from oracle import oracle

BASE = datetime(2026, 10, 3, 6, 15, 0)


class HandComputed(unittest.TestCase):
    """Expected values worked out by hand from the specification (not produced by either implementation)."""

    def check(self, vit_min, los_min, iv, exp, timely, missing, compliant):
        adm = BASE
        dis = adm + timedelta(minutes=los_min)
        vit = [adm + timedelta(minutes=m) for m in vit_min]
        want = dict(expected=exp, timely=timely, missing_late=missing, compliant=compliant)
        o = oracle(adm, dis, vit, iv)
        r = compute_monitoring(datetime_to_ms(adm), datetime_to_ms(dis), [datetime_to_ms(v) for v in vit], iv)
        for k, v in want.items():
            self.assertEqual(o[k], v, "oracle " + k)
            self.assertEqual(getattr(r, k), v, "engine " + k)

    def test_spec_examples(self):
        self.check([], 600, 120, 5, 0, 5, False)                               # Critical 10h, nothing recorded
        self.check([120, 240, 360, 480, 600], 600, 120, 5, 5, 0, True)         # perfectly on the boundary
        self.check([100, 200, 300, 400, 500], 600, 120, 5, 5, 0, True)
        self.check([100, 200, 300, 400], 600, 120, 5, 4, 1, False)             # 4 timely of 5 (final gap 200 late)
        self.check([100, 200, 340, 440, 540], 600, 120, 5, 4, 1, False)        # one 140-minute gap
        self.check([60], 200, 240, 0, 1, 0, True)                              # Non-Critical, 200 min: nothing due
        self.check([0, 60], 130, 120, 1, 1, 0, True)                           # admission-time record never timely
        self.check([30, 200, 400], 400, 120, 3, 1, 2, False)                   # 170- and 200-min gaps each swallow one due time
        self.check([100, 500], 560, 120, 4, 1, 3, False)                       # 400-min gap swallows three due times
        self.check([240], 480, 240, 2, 1, 1, False)                            # final gap 240 ok, but only 1 timely of 2


class RandomAgainstOracle(unittest.TestCase):
    def test_random_visits_agree_field_by_field(self):
        rnd = random.Random(20261026)
        n_bad = 0
        for case in range(6000):
            iv = rnd.choice([120, 240])
            los_min = rnd.choice([rnd.randint(0, 40 * 60), rnd.randint(0, 6) * iv, rnd.randint(0, 6) * iv + rnd.choice([-1, 0, 1])])
            adm = BASE + timedelta(seconds=rnd.randint(0, 86400 * 20))
            dis = adm + timedelta(seconds=max(0, los_min * 60 + rnd.choice([0, 0, 1, -1, 59])))
            vit = []
            for _ in range(rnd.randint(0, 14)):
                kind = rnd.random()
                if kind < 0.45:
                    t = adm + timedelta(seconds=rnd.randint(0, int((dis - adm).total_seconds()) + 1))
                elif kind < 0.7 and vit:
                    t = rnd.choice(vit) + timedelta(minutes=rnd.choice([iv, iv, iv + 1 / 60.0, iv - 1 / 60.0, 0]))   # boundary hunting
                elif kind < 0.8:
                    t = adm
                elif kind < 0.9:
                    t = adm - timedelta(minutes=rnd.randint(1, 90))
                else:
                    t = dis + timedelta(minutes=rnd.randint(0, 90))
                vit.append(t)
            o = oracle(adm, dis, vit, iv)
            r = compute_monitoring(datetime_to_ms(adm), datetime_to_ms(dis), [datetime_to_ms(v) for v in vit], iv)
            got = dict(expected=r.expected, actual=r.actual, timely=r.timely, missing_late=r.missing_late,
                       compliant=r.compliant, late_intervals=r.late_intervals)
            if got != o:
                n_bad += 1
                self.fail("case %d differs: engine=%s oracle=%s adm=%s dis=%s vit=%s" % (case, got, o, adm, dis, sorted(vit)))
        self.assertEqual(n_bad, 0)


if __name__ == "__main__":
    unittest.main()
