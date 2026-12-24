"""Issue #4 の固定 (spec 2026-11-28-new-value-not-in-conditions-design §5 T1)。

これらは「固定のテスト」: 素の HEAD (指示文を変える前) でも通る。ゲート (alaya) は変えず、
A (KIND_GUIDE の一文) が頼る既存の道 = 縁に新しい値が入れば 決定 として入る道と、
B の残り = 縁に題だけなら記録のみ、を実測どおりに固定する。imprint を直に呼ぶ (LLM なし)。
テストが消すのは自作 tmp だけ。
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ["RAIYA_CONFIG"] = ""

from tests.test_request_span_echo import P, _turn, EX1, API, _Base  # noqa: E402,F401
from tests._state_fixture import alaya_store_at  # noqa: E402
from tests._same_as import assert_passed_ungrouped, assert_planted_apart  # noqa: E402

U60 = "60日に替えよう。"
A60 = "検査用のログの保存期間を30日から60日に変えます。"
K60 = "検査用ログの保存期間を30日から60日に変更。"


class TestNewValueInConditions(_Base):
    def _imp(self, store, sid, user, asst, conds, action, content=K60, ev=None):
        p = {"content": content, "conditions": list(conds), "polarity": "無記", "kind": "決定", "action": action,
             "evidence": ev if ev is not None else [{"source": "user", "span": user}, {"source": "assistant", "span": asst}]}
        if action != "new":
            p["target_id"] = sid
        return store.imprint([_turn(user, asst, 4)], p, injected_by_turn={0: {sid}}, session_by_turn=["s3"])

    def _conds(self, store, sid):
        return store.get_by_ids([sid])[0]["conditions"]

    def test_issue4_shape_does_not_touch_the_partner(self):  # I0 (B の固定)
        for action in ("reinforce", "supersede"):
            with self.subTest(action):
                store, sid = self._plant(EX1)
                r = self._imp(store, sid, U60, A60, ["検査用のログ", "保存期間"], action)
                # 性向 に読み替わり、本文も似ないので組にせず植える。相手は変わらない (spec 2026-12-23-one-saying-one-seed-impl §3・§9.1)
                assert_planted_apart(self, r)
                self.assertIn("似ていないので記録のみにしない (#{})".format(sid), r["reason"])
                self.assertEqual(r["kind"], "性向")
                self.assertEqual(len(store.list_seeds()), 2)
                self.assertEqual(self._conds(store, sid), ["検査用のログ", "30日"])
                self.assertEqual(store.get_by_ids([sid])[0]["strength"], 2)
        store, sid = self._plant(EX1)
        r = self._imp(store, sid, U60, A60, ["検査用のログ", "保存期間"], "new")
        self.assertTrue(r["is_new"])
        self.assertEqual(r["kind"], "性向")

    def test_new_value_in_conditions_supersede_replaces(self):  # A1
        r = self._imp(self.store, self.sid, U60, A60, ["検査用のログ", "60日"], "supersede")
        self.assertTrue(r["superseded"], r["reason"])
        self.assertEqual(r["kind"], "決定")
        s = self.store.get_by_ids([self.sid])[0]
        self.assertEqual(s["conditions"], ["検査用のログ", "60日"])
        self.assertEqual(s["strength"], 1)
        self.assertEqual(len(self.store.list_seeds()), 1)

    def test_new_value_in_conditions_new_and_reinforce_plant_decision(self):  # A1
        for action in ("new", "reinforce"):
            with self.subTest(action):
                store, sid = self._plant(EX1)
                r = self._imp(store, sid, U60, A60, ["検査用のログ", "60日"], action)
                self.assertTrue(r["is_new"], r["reason"])
                self.assertEqual(r["kind"], "決定")
                self.assertEqual(r["sansho"], "依他起")
                s = store.get_by_ids([sid])[0]
                self.assertEqual(s["conditions"], ["検査用のログ", "30日"])
                self.assertEqual(s["strength"], 2)
                self.assertEqual(len(store.list_seeds()), 2)

    def test_ascii_new_value_in_conditions(self):  # API-A1
        user, asst, content = "v3 に替えよう。", "api の版を v2 から v3 に変えます。", "api の版を v2 から v3 に変更。"
        store, sid = self._plant(API)
        r = self._imp(store, sid, user, asst, ["api", "v3"], "supersede", content=content)
        self.assertTrue(r["superseded"], r["reason"])
        self.assertEqual(self._conds(store, sid), ["api", "v3"])
        store, sid = self._plant(API)
        r = self._imp(store, sid, user, asst, ["api", "v3"], "reinforce", content=content)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertEqual(r["kind"], "決定")

    def test_enjoujitsu_target_plants_beside(self):  # U-A1
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        store = alaya_store_at(os.path.join(tmp, "alaya.json"), os.path.join(tmp, "imprint_log.json"))
        store.begin_new_life()
        u = "検査用のログの保存期間は30日にする。"
        r0 = store.imprint([_turn(u, "了解", 1)],
                           {"content": "検査用ログの保存期間は30日。", "conditions": ["検査用のログ", "30日"], "polarity": "無記",
                            "kind": "決定", "action": "new", "evidence": [{"source": "user", "span": u}]},
                           injected_by_turn={}, session_by_turn=["s1"])
        self.assertEqual(r0["sansho"], "圓成實", r0["reason"])
        sid = r0["seed"]["id"]
        store.begin_new_life()
        r = self._imp(store, sid, U60, A60, ["検査用のログ", "60日"], "supersede")
        self.assertTrue(r["is_new"], r["reason"])
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(r["sansho"], "依他起")
        self.assertEqual(self._conds(store, sid), ["検査用のログ", "30日"])
        self.assertEqual(len(store.list_seeds()), 2)
        self.assertIn("越境", r["reason"])

    def test_question_form_unchanged_with_value_in_conditions(self):  # Q1 (#2 の裁定 N の固定)
        user = "検査用のログの保存期間を60日にできる？"
        for action in ("reinforce", "supersede"):
            with self.subTest(action):
                store, sid = self._plant(EX1)
                r = self._imp(store, sid, user, A60, ["検査用のログ", "60日"], action)
                assert_planted_apart(self, r)
                self.assertIn("似ていないので記録のみにしない (#{})".format(sid), r["reason"])
                self.assertEqual(r["kind"], "性向")
                self.assertEqual(self._conds(store, sid), ["検査用のログ", "30日"])
                self.assertEqual(store.get_by_ids([sid])[0]["strength"], 2)

    def test_confirmation_unchanged_with_value_in_conditions(self):  # C1
        user, asst = "検査用のログの保存期間は30日だっけ？", "はい、検査用のログの保存期間は30日です。"
        for action in ("new", "reinforce", "supersede"):
            with self.subTest(action):
                store, sid = self._plant(EX1)
                r = self._imp(store, sid, user, asst, ["検査用のログ", "30日"], action, content="検査用ログの保存期間は30日。")
                self.assertEqual(r["echo_match"], sid)
                self.assertEqual(len(store.list_seeds()), 1)


if __name__ == "__main__":
    unittest.main()
