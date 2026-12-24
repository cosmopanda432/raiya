"""発芽閾値 §8 を現行の世代で見る (Issue #10) の pin。

設計書 2026-11-28-threshold-generation-design.md §3.2・§1.4 (c-val の列)・§5 T1。
LLM は使わない。テストは `_TmpCase` の自作 tempfile.mkdtemp だけを作り、それだけを消す。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ["RAIYA_CONFIG"] = ""

from raiya import alaya, sansho  # noqa: E402
from tests._same_as import group_of_seed  # noqa: E402
from raiya.alaya import GERMINATION_REASON_STRENGTH  # noqa: E402
from tests.test_twin_match import _etaki, _user  # noqa: E402
from tests.test_withdrawal import _TmpCase, _seed  # noqa: E402

C = ["猫"]


def _prop(content, spans, action="new", target=None, kind="決定"):
    proposal = {"content": content, "conditions": C, "polarity": "無記", "kind": kind,
                "evidence": [{"source": s, "span": t} for s, t in spans], "action": action}
    if target is not None:
        proposal["target_id"] = target
    return proposal


STEPS = [
    (sansho.Turn(user_text="MySQL ではなく SQLite にした 猫", assistant_text=""),
     _prop("DB は SQLite にした", [("user", "MySQL ではなく SQLite にした 猫")])),
    (sansho.Turn(user_text="SQLite ではなく MySQL にした 猫", assistant_text="了解しました"),
     _prop("DB は MySQL にした",
           [("user", "SQLite ではなく MySQL にした 猫"), ("assistant", "了解しました")], "supersede", 1)),
    (sansho.Turn(user_text="DB は Postgres にした 猫", assistant_text="了解しました"),
     _prop("DB は Postgres にした",
           [("user", "DB は Postgres にした 猫"), ("assistant", "了解しました")], "supersede", 1)),
]

EV = [{"source": "user", "span": "a"}, {"source": "assistant", "span": "b"}, {"source": "user", "span": "c"}]


def sup(**kw):
    return {"life": 3, "reason": "superseded", "content": "x", **kw}


class TestCurrentGenerationEvidences(unittest.TestCase):
    def test_no_history_reads_all(self):
        self.assertEqual(alaya.current_generation_evidences({"evidences": EV, "history": []}), EV)

    def test_slice_from_last_keyed_entry(self):
        r = alaya.current_generation_evidences(
            {"evidences": EV, "history": [sup(evidences_before=0), sup(evidences_before=1)]})
        self.assertEqual(r, EV[1:])
        self.assertIs(r[0], EV[1])

    def test_keyless_superseded_after_keyed_is_skipped(self):
        r = alaya.current_generation_evidences(
            {"evidences": EV, "history": [sup(evidences_before=2), sup()]})
        self.assertEqual(r, EV[2:])

    def test_legacy_rows_without_key_read_all(self):
        self.assertEqual(alaya.current_generation_evidences({"evidences": EV, "history": [sup(), sup()]}), EV)

    def test_invalid_key_values_read_all(self):
        for bad in (True, -1, 4, "1", None, 1.0):
            with self.subTest(bad=bad):
                r = alaya.current_generation_evidences(
                    {"evidences": EV, "history": [sup(evidences_before=1), sup(evidences_before=bad)]})
                self.assertEqual(r, EV)

    def test_other_reasons_ignored(self):
        h = [{"life": 3, "reason": "withdrawn", "evidences_before": 2},
             {"life": 3, "reason": "superseded_by", "evidences_before": 2}]
        self.assertEqual(alaya.current_generation_evidences({"evidences": EV, "history": h}), EV)

    def test_non_list_evidences_is_empty(self):
        for bad in (None, {"a": 1}, "abc", 5):
            with self.subTest(bad=bad):
                self.assertEqual(
                    alaya.current_generation_evidences({"evidences": bad, "history": [sup(evidences_before=0)]}), [])

    def test_boundary_at_end_is_empty(self):
        self.assertEqual(alaya.current_generation_evidences({"evidences": EV, "history": [sup(evidences_before=3)]}), [])


class TestThresholdGeneration(_TmpCase):
    def _verdict(self, store, text, seed_id=1):
        for seed, fired, reason, _m in store._germination_verdicts(text, project=None):
            if seed["id"] == seed_id:
                return fired, reason
        self.fail("seed not in verdicts")

    def _seed1(self, store):
        return store.get_by_ids([1])[0]

    def _run(self, store, n):
        results = []
        for turn, proposal in STEPS[:n]:
            results.append(store.imprint([turn], dict(proposal)))
        return results

    def test_issue10_unmarked_supersede_restores_threshold_two(self):
        store = self.store([])
        self._run(store, 2)
        seed = self._seed1(store)
        self.assertEqual(store._threshold(seed), 1)
        self.assertEqual(self._verdict(store, "猫"), (True, None))
        self.assertEqual(seed["history"][-1]["evidences_before"], 1)
        turn, proposal = STEPS[2]
        r = store.imprint([turn], dict(proposal))
        self.assertTrue(r["superseded"])
        seed = self._seed1(store)
        self.assertEqual(seed["strength"], 1)
        self.assertEqual([h.get("evidences_before") for h in seed["history"]], [1, 3])
        self.assertEqual(store._threshold(seed), 2)
        self.assertEqual(self._verdict(store, "猫"), (False, GERMINATION_REASON_STRENGTH))

    def test_explain_recall_reports_strength_after_boundary(self):
        store = self.store([])
        self._run(store, 3)
        store.commit()
        res = self.engine().explain_recall("猫", project=None)
        self.assertEqual({e["id"]: e["reason"] for e in res["germination_rejected"]}[1], GERMINATION_REASON_STRENGTH)
        self.assertNotIn(1, [e["id"] for e in res["germinated"]])

    def test_new_life_supersede_also_restores_threshold_two(self):
        store = self.store([])
        self._run(store, 2)
        store.begin_new_life()
        turn, proposal = STEPS[2]
        store.imprint([turn], dict(proposal))
        seed = self._seed1(store)
        self.assertEqual(store._threshold(seed), 2)
        self.assertEqual(self._verdict(store, "猫"), (False, GERMINATION_REASON_STRENGTH))

    def test_marked_reinforce_after_boundary_lowers_again(self):
        store = self.store([])
        self._run(store, 3)
        turn = sansho.Turn(user_text="MySQL ではなく Postgres にした 猫", assistant_text="了解しました")
        proposal = _prop("DB は Postgres にした",
                         [("user", "MySQL ではなく Postgres にした 猫"), ("assistant", "了解しました")],
                         "reinforce", 1)
        store.imprint([turn], proposal)
        seed = group_of_seed(store, 1)   # 強化は組になり、強さは和
        self.assertEqual(seed["strength"], 2)
        self.assertEqual(store._threshold(seed), 1)
        self.assertEqual(self._verdict(store, "猫", seed["id"]), (True, None))

    def test_same_claim_keeps_generation(self):
        store = self.store([])
        self._run(store, 2)
        turn = sansho.Turn(user_text="DB は MySQL にした 猫", assistant_text="了解しました")
        proposal = _prop("DB は MySQL にした",
                         [("user", "DB は MySQL にした 猫"), ("assistant", "了解しました")], "supersede", 1)
        r = store.imprint([turn], proposal)
        self.assertTrue(r["superseded"])
        seed = self._seed1(store)
        self.assertNotIn("evidences_before", seed["history"][-1])
        self.assertEqual(seed["history"][-1]["strength"], 1)
        self.assertEqual(seed["strength"], 1)
        self.assertEqual(store._threshold(seed), 1)
        self.assertEqual(self._verdict(store, "猫"), (True, None))

    def test_punctuation_rephrase_restores_threshold_two(self):
        store = self.store([])
        t1 = sansho.Turn(user_text="MySQL ではなく SQLite にした 猫", assistant_text="SQLite にしました 猫")
        p1 = _prop("DB は SQLite にした",
                   [("user", "MySQL ではなく SQLite にした 猫"), ("assistant", "SQLite にしました 猫")])
        store.imprint([t1], p1)
        seed = self._seed1(store)
        self.assertEqual(seed["sansho"], "依他起")
        self.assertEqual(seed["strength"], 1)
        self.assertEqual(store._threshold(seed), 1)
        self.assertEqual(self._verdict(store, "猫"), (True, None))
        t2 = sansho.Turn(user_text="DB は SQLite にした 猫", assistant_text="SQLite のままです 猫")
        p2 = _prop("DB は SQLite にした。",
                   [("user", "DB は SQLite にした 猫"), ("assistant", "SQLite のままです 猫")], "supersede", 1)
        r = store.imprint([t2], p2)
        self.assertTrue(r["superseded"])
        seed = self._seed1(store)
        self.assertEqual(seed["history"][-1]["evidences_before"], 2)
        self.assertEqual(store._threshold(seed), 2)
        self.assertEqual(self._verdict(store, "猫"), (False, GERMINATION_REASON_STRENGTH))

    def test_boundary_ignores_proposal_self_report(self):
        # 境は種子の evidences の件数と _same_claim だけで決まる。提案の自称 (sansho・evidences_before) は読まない。
        store = self.store([])
        self._run(store, 2)
        turn, proposal = STEPS[2]
        proposal = dict(proposal, sansho="圓成實", evidences_before=0)
        store.imprint([turn], proposal)
        seed = self._seed1(store)
        self.assertEqual([h.get("evidences_before") for h in seed["history"]], [1, 3])
        self.assertEqual(store._threshold(seed), 2)

    def test_legacy_history_without_key_keeps_threshold_one(self):
        ev = [{"life": 1, "source": "user", "span": "MySQL ではなく SQLite にした 猫", "ledger_id": None,
               "turn": {"user_text": "MySQL ではなく SQLite にした 猫", "assistant_text": ""}}]
        seed = _seed(1, C, kind="決定", sansho_class="依他起", strength=1, project=None,
                     content="DB は Postgres にした", evidences=ev)
        seed["history"] = [{"life": 1, "content": "DB は SQLite にした", "conditions": ["猫"], "sansho": "圓成實",
                            "polarity": "無記", "reason": "superseded"}]
        store = self.store([seed])
        self.assertEqual(store._threshold(self._seed1(store)), 1)
        self.assertEqual(self._verdict(store, "猫"), (True, None))

    def test_resume_point_supersede_writes_boundary(self):
        store = self.store([_seed(1, ["猫", "犬"], kind="再開点", sansho_class="依他起", strength=5, project=None,
                                  content="猫の続き")])
        t, p = _etaki(content="犬の続き", kind="再開点")
        r = store.imprint(t, p)
        self.assertTrue(r["superseded"])
        self.assertEqual(self._seed1(store)["history"][-1]["evidences_before"], 0)

    def test_horizontal_supersede_writes_no_boundary(self):
        store = self.store([_seed(1, ["猫", "犬"], strength=1, project=None, content="猫が好き"),
                            _seed(2, ["猫", "犬"], strength=4, project=None, content="猫犬")])
        t, p = _user(content="犬が好き", action="supersede", target_id=1)
        store.imprint(t, p)
        s2 = store.get_by_ids([2])[0]
        self.assertEqual(s2["superseded_by"], 1)
        self.assertNotIn("evidences_before", s2["history"][-1])
        self.assertEqual(self._seed1(store)["history"][-1]["evidences_before"], 0)


if __name__ == "__main__":
    unittest.main()
