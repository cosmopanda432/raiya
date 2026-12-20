"""`AlayaStore.imprint` の段 `_ImprintJudge.record_only_d_r_rreq` (整理 1 段目 B・挙動不変) の順序の pin。
明示 reinforce の腕と類似併合の腕のどちらでも、D (user span 0 本の提案は user の逐語を持つ種子を強めない) が R (注入済みの種子の復唱) より先に効く:
D と R の両方に当たる種子では記録の鍵は `user_span_match` で `echo_match` ではない。D に当たらない種子 (user の逐語が無い) では R が効く。
R と R' は排他 (R は user span 0 本か承認の対、R' は user span ありで承認の対でない) なので、両方に当たる種子は作れない。
LLM は使わない。テストが消すのは自作 tmp だけ。"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ["RAIYA_CONFIG"] = ""

from raiya import storage  # noqa: E402
from raiya.ledger import LedgerTurn  # noqa: E402

P = "/proj"
USER = "検査用のログの保存期間は30日にする。"
ASST = "検査用のログの保存期間は30日が推奨です。"
CONTENT = "検査用ログの保存期間は30日を採用。"
CONDS = ["検査用のログ", "30日"]


def _turn(user, asst, i):
    return LedgerTurn(user_text=user, assistant_text=asst, id=i, project=P)


def _prop(spans, **kw):
    p = {"content": CONTENT, "conditions": list(CONDS), "polarity": "無記", "kind": "性向",
         "evidence": [{"source": s, "span": t} for s, t in spans]}
    p.update(kw)
    return p


class TestRecordOnlyOrder(unittest.TestCase):
    def _store_with(self, with_user_span):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        store = storage.open_alaya(tmp)
        store.begin_new_life()
        spans = ([("user", USER)] if with_user_span else []) + [("assistant", ASST)]
        window = [_turn(USER if with_user_span else "検査", ASST, 1)]
        r = store.imprint(window, _prop(spans, action="new"))
        self.assertEqual((r["kind"], r["sansho"]), ("性向", "依他起"), r["reason"])
        store.begin_new_life()
        return store, r["seed"]["id"]

    def _assistant_only(self, store, sid, arm, injected):
        extra = {"action": "reinforce", "target_id": sid} if arm == "explicit" else {}
        return store.imprint([_turn("検査", ASST, 2)], _prop([("assistant", ASST)], **extra),
                             injected_by_turn=({0: {sid}} if injected else None))

    def test_d_and_r_both_hit_d_wins_in_both_arms(self):
        for arm in ("explicit", "merge"):
            with self.subTest(arm=arm):
                store, sid = self._store_with(with_user_span=True)
                r = self._assistant_only(store, sid, arm, injected=True)   # D も R も当たる
                self.assertEqual(r.get("user_span_match"), sid, r["reason"])
                self.assertNotIn("echo_match", r)
                self.assertIsNone(r["seed"])
                self.assertEqual(store.get_by_ids([sid])[0]["strength"], 1)
                self.assertEqual(store.list_imprint_log()[-1]["seed_id"], sid)

    def test_r_alone_hits_echo_match_in_both_arms(self):
        for arm in ("explicit", "merge"):
            with self.subTest(arm=arm):
                store, sid = self._store_with(with_user_span=False)   # D は当たらない (user の逐語なし)
                r = self._assistant_only(store, sid, arm, injected=True)
                self.assertEqual(r.get("echo_match"), sid, r["reason"])
                self.assertNotIn("user_span_match", r)
                self.assertEqual(store.get_by_ids([sid])[0]["strength"], 1)

    def test_no_injection_no_user_span_reinforces_in_both_arms(self):
        for arm in ("explicit", "merge"):
            with self.subTest(arm=arm):
                store, sid = self._store_with(with_user_span=False)
                r = self._assistant_only(store, sid, arm, injected=False)   # D・R・R' とも当たらない
                self.assertTrue(r.get("reinforced"), r["reason"])
                self.assertNotIn("echo_match", r)
                self.assertNotIn("user_span_match", r)
                self.assertEqual(store.get_by_ids([sid])[0]["strength"], 2)


if __name__ == "__main__":
    unittest.main()
