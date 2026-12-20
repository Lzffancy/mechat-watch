import unittest

from mechat_watch.ability import (
    ANCHORS, AXES, MIN_FULL, RUBRIC_VERSION, WEIGHTS, interp, score_athlete,
)


def runner(**kw):
    base = {"n": 20, "weeks": 10, "span_weeks": 10, "wk_avg": 30.0, "km": 300.0, "max_dist": 30.0,
            "long": 4, "hard_pace_med": 300.0, "pace_best": 270.0, "eff_med": 0.02, "eff_n": 8,
            "cad_med": 180, "cad180": 60, "hard_pct": 20}
    base.update(kw)
    return base


class AbilityTest(unittest.TestCase):
    def test_weights_sum_to_one(self):
        self.assertAlmostEqual(sum(WEIGHTS.values()), 1.0)
        self.assertEqual([k for k, _, _ in AXES], list(WEIGHTS.keys()))

    def test_interp_boundaries(self):
        self.assertEqual(interp(None, ANCHORS["volume"]), None)
        self.assertEqual(interp(0, ANCHORS["volume"]), 0)
        self.assertEqual(interp(50, ANCHORS["volume"]), 100)
        self.assertEqual(interp(999, ANCHORS["volume"]), 100)
        self.assertEqual(interp(20, ANCHORS["volume"]), 60)
        self.assertAlmostEqual(interp(25, ANCHORS["volume"]), 70)

    def test_full_profile_scores(self):
        r = score_athlete(runner())
        self.assertEqual(r["level"], "完整")
        self.assertEqual(r["rubric_version"], RUBRIC_VERSION)
        self.assertIsNotNone(r["composite"])
        self.assertEqual(len(r["axes"]), 7)
        for a in r["axes"]:
            self.assertIsNotNone(a["score"], a)
            self.assertTrue(0 <= a["score"] <= 100)
        by = {a["key"]: a for a in r["axes"]}
        self.assertEqual(by["volume"]["score"], 78.0)
        self.assertEqual(by["speed"]["score"], 76.0)
        self.assertEqual(by["efficiency"]["score"], 85.0)
        self.assertEqual(by["technique"]["score"], round(0.7 * 80 + 0.3 * 80, 1))
        self.assertEqual(by["structure"]["score"], round(0.6 * 100 + 0.4 * 93, 1))

    def test_missing_axis_renormalizes_weight(self):
        r = score_athlete(runner(eff_n=0, eff_med=None, cad_med=None, cad180=None))
        by = {a["key"]: a for a in r["axes"]}
        self.assertIsNone(by["efficiency"]["score"])
        self.assertIsNone(by["technique"]["score"])
        self.assertIsNotNone(r["composite"])
        self.assertAlmostEqual(r["available_weight"], round(1 - WEIGHTS["efficiency"] - WEIGHTS["technique"], 2))
        self.assertIn("有氧效率", r["missing"])

    def test_low_sample_has_no_composite(self):
        r = score_athlete(runner(n=MIN_FULL - 1))
        self.assertIsNone(r["composite"])
        self.assertEqual(r["level"], "参考")
        r5 = score_athlete(runner(n=4))
        self.assertIsNone(r5["composite"])
        self.assertEqual(r5["level"], "样本不足")

    def test_structure_sweet_spot(self):
        hi = score_athlete(runner(hard_pct=20, long=4))
        too_much = score_athlete(runner(hard_pct=50, long=0))
        none_hard = score_athlete(runner(hard_pct=0, long=0))
        shy = [a for a in hi["axes"] if a["key"] == "structure"][0]["score"]
        tm = [a for a in too_much["axes"] if a["key"] == "structure"][0]["score"]
        nh = [a for a in none_hard["axes"] if a["key"] == "structure"][0]["score"]
        self.assertGreater(shy, tm)
        self.assertGreater(tm, nh)

    def test_speed_falls_back_to_best_pace(self):
        r = score_athlete(runner(hard_pace_med=None, pace_best=270.0))
        sp = [a for a in r["axes"] if a["key"] == "speed"][0]
        self.assertEqual(sp["score"], 84.0)
        self.assertIn("最快单次配速", sp["raw"])

    def test_no_distance_no_endurance(self):
        r = score_athlete(runner(max_dist=None, long=0))
        ed = [a for a in r["axes"] if a["key"] == "endurance"][0]
        self.assertIsNone(ed["score"])


if __name__ == "__main__":
    unittest.main()
