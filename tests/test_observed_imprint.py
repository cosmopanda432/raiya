"""観測の窓 (`ObservedTurn` を含む窓) の門の規則 O0・O1・O2・O4 と engine の口 (設計書 2026-12-14-loop-seed-entry-design §5.3・§5.4・§9 T2・§14)。

テストが消すのは `tempfile.mkdtemp` で自作した tmp だけ。engine は `MemoryEngine(state_dir=<自作の tmp>, new_life=False)` で組む。
理由は `" / "` でつながるので、定数は `assertIn` で比べる。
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


def _prop(spans, content, conds, kind="所在", **kw):
    p = {
        "content": content, "conditions": list(conds), "polarity": "無記", "kind": kind, "action": "new",
        "evidence": [{"source": "assistant", "span": s} for s in spans],
    }
    p.update(kw)
    return p


class _EngineCase(unittest.TestCase):
    def new_engine(self):
        tmp = tempfile.mkdtemp(prefix="obsimp_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return MemoryEngine(state_dir=tmp, new_life=False), tmp

    def setUp(self):
        self.eng, self.tmp = self.new_engine()

    def seeds(self, eng=None):
        return (eng or self.eng).alaya.list_seeds()

    def imprint_one(self, turns, proposal, project=PROJ, eng=None):
        return (eng or self.eng).imprint(turns, [proposal], project=project)[0]


class TestObservedImprint(_EngineCase):
    def test_observed_place_plants_tashiki_with_mark(self):
        turn = ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv")
        r = self.imprint_one([turn], _prop(["/tmp/x/out.csv"], "出力は /tmp/x/out.csv にある", ["out.csv", "出力"]))
        self.assertEqual(r["decision"], "依他起", r)
        (seed,) = self.seeds()
        self.assertEqual(seed["evidences"][0]["source"], "assistant")
        self.assertIs(seed["evidences"][0]["observed"], True)
        self.assertEqual(seed["project"], PROJ)
        self.assertEqual(seed["strength"], 1)
        self.assertEqual(seed["kind"], "所在")

    def test_proposal_without_observed_span_rejected(self):
        turn = ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv")
        before = len(self.seeds())
        r = self.imprint_one([turn], _prop(["出力を書いた"], "出力は書いた", ["出力"]))
        self.assertEqual(r["decision"], "reject")
        self.assertIn(alaya.OBSERVATION_SPAN_REQUIRED, r["reason"])
        self.assertEqual(len(self.seeds()), before)

    def test_blank_observation_rejects_every_proposal(self):
        turn = ObservedTurn("", "出力を書いた", " ")
        r = self.imprint_one([turn], _prop(["出力を書いた"], "出力は書いた", ["出力"]))
        self.assertEqual(r["decision"], "reject")
        self.assertIn(alaya.OBSERVATION_SPAN_REQUIRED, r["reason"])
        self.assertEqual(self.seeds(), [])

    def test_resume_point_from_observed_window_rejected(self):
        human = _prop(["次 = 古事記を読む"], "次 = 古事記を読む。", ["古事記"], kind="再開点")
        human["evidence"] = [{"source": "user", "span": "次 = 古事記を読む"}]
        first = self.imprint_one([Turn("次 = 古事記を読む", "了解")], human)
        self.assertEqual(first["decision"], "圓成實", first)
        content_before = [s["content"] for s in self.seeds()]
        turn = ObservedTurn("", "検査を流した", "NEXT: 設計書の見直し")
        r = self.imprint_one([turn], _prop(["NEXT: 設計書の見直し"], "次 = 設計書の見直し。", ["設計書"], kind="再開点"))
        self.assertEqual(r["decision"], "reject")
        self.assertIn(alaya.OBSERVED_NO_RESUME, r["reason"])
        self.assertEqual([s["content"] for s in self.seeds()], content_before)

    def test_decision_falls_to_disposition(self):
        turn = ObservedTurn("", "検査を流した", "採用: Redis")
        r = self.imprint_one([turn], _prop(["採用: Redis"], "キャッシュは Redis を採用。", ["Redis"], kind="決定"))
        self.assertEqual(r["decision"], "依他起", r)
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向")
        self.assertIs(seed["evidences"][0]["observed"], True)

    def test_strength_counts_observed_turns_only(self):
        turns = [
            ObservedTurn("", "A を走らせた", "r0"),
            ObservedTurn("", "b", "r1 out.csv"),
        ]
        prop = _prop(["A を走らせた", "out.csv"], "出力は out.csv", ["out.csv", "走らせた"])
        self.imprint_one(turns, prop)
        (seed,) = self.seeds()
        self.assertEqual(seed["strength"], 1)  # 観測の span の往復は 1 だけ (行いの span の往復は数えない)

        eng2, _ = self.new_engine()
        turns2 = [
            ObservedTurn("", "A を走らせた", "r0 out.tsv"),
            ObservedTurn("", "b", "r1 out.csv"),
        ]
        prop2 = _prop(["out.tsv", "out.csv"], "出力は out.csv と out.tsv", ["out.csv", "out.tsv"])
        self.imprint_one(turns2, prop2, eng=eng2)
        (seed2,) = self.seeds(eng2)
        self.assertEqual(seed2["strength"], 2)

    def test_session_by_turn_with_observed_window_raises(self):
        store = alaya.AlayaStore()
        turn = ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv")
        with self.assertRaises(TypeError):
            store.imprint([turn], _prop(["/tmp/x/out.csv"], "c", ["out.csv"]), session_by_turn=["a"])
        self.assertEqual(store.list_imprint_log(), [])

    def test_private_removed_from_observation(self):
        turn = ObservedTurn("", "検査を流した", "a <private>secret</private> b")
        r = self.imprint_one([turn], _prop(["secret"], "秘密", ["secret"]))
        self.assertEqual(r["sansho"], "遍計所執")
        self.assertEqual(self.seeds(), [])

    def test_gate_cut_proposal_is_henge_in_observed_window(self):
        # 切り詰めの印 `<elided N chars>` は観測の本文でも GATE_CUT (U+FFFC を挟む) に置き換わる。本人の本文に在る U+FFFC も同じ扱い。
        for observation in ("head <elided 5 chars> tail", "head \ufffc tail"):
            with self.subTest(observation=observation):
                eng, _ = self.new_engine()
                turn = ObservedTurn("", "検査を流した", observation)
                r = self.imprint_one([turn], _prop(["head \ufffc tail"], "切れた出力", ["head"]), eng=eng)
                self.assertEqual(r["sansho"], "遍計所執")
                self.assertEqual(self.seeds(eng), [])

    def test_gate_cut_applied_to_observation_text(self):
        # 提案の span に U+FFFC が無くても、観測の本文には gate_text が当たる (印を跨ぐ span は逐語として接地しない)
        observation = "head <elided 5 chars> tail"
        for span in (observation, "<elided 5 chars>"):
            with self.subTest(span=span):
                eng, _ = self.new_engine()
                turn = ObservedTurn("", "検査を流した", observation)
                r = self.imprint_one([turn], _prop([span], "切れた出力", ["head"]), eng=eng)
                self.assertEqual(r["sansho"], "遍計所執", r)
                self.assertEqual(self.seeds(eng), [])
        r = self.imprint_one([ObservedTurn("", "検査を流した", observation)], _prop(["tail"], "出力の末尾", ["tail"]))
        self.assertEqual(r["decision"], "依他起", r)
        (seed,) = self.seeds()
        self.assertEqual(seed["evidences"][0]["turn"]["observation_text"], "head \n\ufffc\n tail")

    def test_observed_turn_own_project_is_kept(self):
        turn = ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv", project="/own")
        r = self.imprint_one([turn], _prop(["/tmp/x/out.csv"], "出力は /tmp/x/out.csv にある", ["out.csv", "出力"]), project=PROJ)
        self.assertEqual(r["decision"], "依他起", r)
        (seed,) = self.seeds()
        self.assertEqual(seed["project"], "/own")

    def test_observed_multi_turn_imprint_log_keeps_observation(self):
        turns = [
            ObservedTurn("", "A を走らせた", "a <private>x</private>out.csv", observation_ref="ref0"),
            ObservedTurn("", "B を走らせた", "b head <elided 5 chars> tail", observation_ref="ref1"),
        ]
        r = self.imprint_one(turns, _prop(["out.csv"], "出力は out.csv", ["out.csv"]))
        self.assertEqual(r["decision"], "依他起", r)
        logged = self.eng.alaya.list_imprint_log()[-1]["turn"]["turns"]
        self.assertEqual(len(logged), 2)
        self.assertEqual([t["observation_text"] for t in logged], ["a out.csv", "b head \n\ufffc\n tail"])
        self.assertEqual([t["observation_ref"] for t in logged], ["ref0", "ref1"])

    def test_observed_snapshot_keeps_observation(self):
        turn = ObservedTurn("", "検査を流した", "wrote <private>secret</private>/tmp/x/out.csv", observation_ref="argv=[ls] exit=0")
        r = self.imprint_one([turn], _prop(["/tmp/x/out.csv"], "出力は out.csv にある", ["out.csv"]))
        self.assertEqual(r["decision"], "依他起", r)
        (seed,) = self.seeds()
        snap = seed["evidences"][0]["turn"]
        self.assertEqual(snap["observation_text"], "wrote /tmp/x/out.csv")
        self.assertEqual(snap["observation_ref"], "argv=[ls] exit=0")
        last = self.eng.alaya.list_imprint_log()[-1]["turn"]
        self.assertEqual(last["observation_text"], "wrote /tmp/x/out.csv")
        self.assertEqual(last["observation_ref"], "argv=[ls] exit=0")
        # 保存して開き直した後も、鍵が残る (flush の照合で外れない)
        reopened = MemoryEngine(state_dir=self.tmp, new_life=False)
        (seed2,) = self.seeds(reopened)
        self.assertIs(seed2["evidences"][0]["observed"], True)
        self.assertEqual(seed2["evidences"][0]["turn"]["observation_text"], "wrote /tmp/x/out.csv")
        self.assertEqual(reopened.alaya.list_imprint_log()[-1]["turn"]["observation_ref"], "argv=[ls] exit=0")

    def test_inspect_finds_observed_span(self):
        turn = ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv")
        r = self.imprint_one([turn], _prop(["/tmp/x/out.csv"], "出力は out.csv にある", ["out.csv"]))
        prov = self.eng.seed_provenance(r["seed"]["id"])
        ev = prov["evidences"][0]
        self.assertIs(ev["found"], True, ev)
        self.assertEqual(ev["body_field"], "turn.observation_text")

    def test_same_content_as_user_place_not_merged_upward(self):
        user = _prop(["/tmp/x/out.csv"], "出力は /tmp/x/out.csv にある", ["out.csv", "出力"])
        user["evidence"] = [{"source": "user", "span": "/tmp/x/out.csv"}]
        first = self.imprint_one([Turn("出力は /tmp/x/out.csv にある", "了解")], user)
        self.assertEqual(first["decision"], "圓成實", first)
        before = [s for s in self.seeds() if s["id"] == first["seed"]["id"]][0]
        strength, sansho_class = before["strength"], before["sansho"]
        turn = ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv")
        r = self.imprint_one([turn], _prop(["/tmp/x/out.csv"], "出力は /tmp/x/out.csv にある", ["out.csv", "出力"]))
        self.assertEqual(r["decision"], "依他起", r)
        after = [s for s in self.seeds() if s["id"] == first["seed"]["id"]][0]
        self.assertEqual((after["strength"], after["sansho"]), (strength, sansho_class))
        planted = [s for s in self.seeds() if s["id"] != first["seed"]["id"]]
        self.assertEqual(len(planted), 1)
        self.assertIs(planted[0]["evidences"][0]["observed"], True)

    def test_attribute_only_turn_is_not_an_observed_window(self):
        class Duck(Turn):
            observation_text = "wrote /tmp/x/out.csv"

        self.assertFalse(alaya._is_observed_window([Duck("", "a")]))
        self.assertFalse(alaya._is_observed_window([Turn("u", "a")]))
        self.assertTrue(alaya._is_observed_window([ObservedTurn("", "a", "o")]))


if __name__ == "__main__":
    unittest.main()
