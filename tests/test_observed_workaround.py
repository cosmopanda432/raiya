"""観測の窓 (`ObservedTurn` を含む窓) の 回避策 の形 O3 (設計書 2026-12-14-loop-seed-entry-design §5.3・§9 T3・§14.3)。

観測の窓の 回避策 は「assistant の span (行い) → 観測の span (結果)」の対で形を満たす。素の窓は変えない。
テストが消すのは `tempfile.mkdtemp` で自作した tmp だけ。engine は `MemoryEngine(state_dir=<自作の tmp>, new_life=False)` で組む。
理由は `" / "` でつながるので、定数・注記は `assertIn` で比べる。
"""
import os
import shutil
import sys
import tempfile
import unittest

os.environ["RAIYA_CONFIG"] = ""

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import alaya  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from raiya.sansho import ObservedTurn, Turn  # noqa: E402

PROJ = "/tmp/proj"
CONDS = ["foo", "pip install"]
# content の原因の印 (markers の workaround_cause の ja の語 = 「原因」「ため」「→」から「原因」)
CONTENT = "foo の pip install は失敗した。原因は版 2.0 が配布に無いこと"
CONTENT_NO_CAUSE = "foo の pip install は失敗した。版 2.0 が配布に無い"
ACT = "pip install foo==2.0"
RES = "No matching distribution found"


def _turn(version="2.0"):
    return ObservedTurn(
        "", "pip install foo=={} を試した".format(version),
        "ERROR: No matching distribution found for foo=={}".format(version),
    )


def _prop(spans, content=CONTENT, conds=CONDS, kind="回避策", **kw):
    p = {
        "content": content, "conditions": list(conds), "polarity": "無記", "kind": kind, "action": "new",
        "evidence": [{"source": "assistant", "span": s} for s in spans],
    }
    p.update(kw)
    return p


class _EngineCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="obswk_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.eng = MemoryEngine(state_dir=self.tmp, new_life=False)

    def seeds(self):
        return self.eng.alaya.list_seeds()

    def imprint_one(self, turns, proposal, project=PROJ):
        return self.eng.imprint(turns, [proposal], project=project)[0]


class TestObservedWorkaround(_EngineCase):
    def test_observed_pair_admits_workaround(self):
        r = self.imprint_one([_turn()], _prop([ACT, RES]))
        self.assertEqual(r["decision"], "依他起", r)
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "回避策")
        self.assertEqual(seed["sansho"], "依他起")
        self.assertEqual(seed["strength"], 1)

    def test_observed_only_spans_fall_to_disposition(self):
        r = self.imprint_one([_turn()], _prop([RES]))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.OBSERVED_WORKAROUND_NEEDS_PAIR, r["reason"])

    def test_pair_order(self):
        # 行いの往復 (1) が結果の往復 (0) より後: 対にならない
        t0 = ObservedTurn("", "別の作業をした", "ERROR: No matching distribution found for foo==2.0")
        t1 = ObservedTurn("", "pip install foo==2.0 を試した", "ok")
        r = self.imprint_one([t0, t1], _prop([ACT, RES]))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.OBSERVED_WORKAROUND_NEEDS_PAIR, r["reason"])

    def test_cause_marker_still_required(self):
        r = self.imprint_one([_turn()], _prop([ACT, RES], content=CONTENT_NO_CAUSE))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn("回避策 に原因の印が無いため 性向 として受理", r["reason"])

    def test_plain_window_rules_unchanged(self):
        turn = Turn("foo を入れて", "pip install foo==2.0 を試した")
        r = self.imprint_one([turn], _prop([ACT]))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn("回避策 にユーザーの訂正の印が無いため 性向 として受理", r["reason"])
        self.assertNotIn(alaya.OBSERVED_WORKAROUND_NEEDS_PAIR, r["reason"])

    def test_observed_workaround_germinates_after_second_observation(self):
        r1 = self.imprint_one([_turn("2.0")], _prop([ACT, RES]))
        (seed,) = self.seeds()
        self.assertEqual((seed["kind"], seed["strength"]), ("回避策", 1), r1)
        self.assertEqual(self.eng.recall("foo を入れる", project=PROJ)["seeds"], [])
        r2 = self.imprint_one(
            [_turn("2.1")],
            _prop(["pip install foo==2.1", RES], action="reinforce", target_id=seed["id"]),
        )
        self.assertIs(r2["reinforced"], True, r2)
        (seed,) = alaya.current_seeds(self.seeds())   # 強化は組になり、強さは和
        self.assertEqual(seed["strength"], 2)
        rec = self.eng.recall("foo", project=PROJ)
        self.assertEqual([s["id"] for s in rec["seeds"]], [seed["id"]], rec)
        self.assertIn("(推定)", rec["narrative"])

    def test_same_content_as_user_workaround_record_only(self):
        c = "foo の pip install を直接した → 壊れたため元に戻した"
        u = "foo の pip install を直接した。元に戻してください"
        r0 = self.imprint_one(
            [Turn(u, "")],
            {"content": c, "conditions": CONDS, "polarity": "無記", "kind": "回避策", "action": "new",
             "evidence": [{"source": "user", "span": "foo の pip install を直接した"},
                          {"source": "user", "span": "元に戻してください"}]},
        )
        self.assertEqual((r0["seed"]["sansho"], r0["seed"]["kind"]), ("圓成實", "回避策"), r0)
        human_id = r0["seed"]["id"]
        before = len(self.seeds())
        r = self.imprint_one([_turn()], _prop([ACT, RES], content=c))
        self.assertEqual(len(self.seeds()), before, r)
        self.assertEqual(r.get("settled_match"), human_id, r)

    def test_observed_pair_needs_act_span(self):
        # 観測の span だけ 2 本: 観測は行い X に数えない (条件 1)
        turn = ObservedTurn("", "pip install foo==2.0 を試した", "ERROR: No matching distribution found for foo==2.0")
        r = self.imprint_one([turn], _prop(["ERROR:", "No matching distribution"]))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.OBSERVED_WORKAROUND_NEEDS_PAIR, r["reason"])

    def test_observed_pair_act_contained_in_result(self):
        # 行いの字が結果の字に含まれる: 互いに含まない (条件 3) を満たさず対にならない
        t0 = ObservedTurn("", "pip install foo==2.0 を試した", "ok")
        t1 = ObservedTurn("", "もう一度", "ERROR: pip install foo==2.0 failed")
        r = self.imprint_one([t0, t1], _prop([ACT, "ERROR: pip install foo==2.0 failed"]))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.OBSERVED_WORKAROUND_NEEDS_PAIR, r["reason"])

    def test_observed_pair_result_contained_in_act(self):
        # 結果の字が行いの字に含まれる: 条件 3 の逆向き
        turn = ObservedTurn("", "pip install foo==2.0 を試した", "ERROR foo==2.0")
        r = self.imprint_one([turn], _prop([ACT, "foo==2.0"]))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.OBSERVED_WORKAROUND_NEEDS_PAIR, r["reason"])


if __name__ == "__main__":
    unittest.main()
