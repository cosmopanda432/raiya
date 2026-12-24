"""Issue #6 SPA / T2 の決定論 pin (spec 2026-11-28-partial-replace-approved-design §5)。

値を言わずに承けた決定 (承認の対の種子など) の部分交代を supersede でなく new に倒し (SPA)、
user だけの新しい決定が旧い種子を値ごと隠さない (T2)。alaya.imprint を直に呼ぶ (LLM なし)。
テストが消すのは自作 tmp だけ。
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ["RAIYA_CONFIG"] = ""

from raiya import alaya, sansho  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from tests._same_as import assert_grouped, assert_planted_apart, group_of_seed  # noqa: E402
from raiya.ledger import LedgerTurn  # noqa: E402
from tests._state_fixture import alaya_store_at  # noqa: E402
from tests.test_withdrawal import _seed, _write_state  # noqa: E402

P = "/proj"

EX1 = dict(before="検査用のログの保存期間を決めたい", rec="**推奨: 案2（30日）**",
           content="検査用ログの保存期間は30日を採用。", conds=["検査用のログ", "30日"])
TWO = dict(before="検査用のログの保存期間を決めたい", rec="**推奨: 案2（30日、延長の上限は60日）**",
           content="検査用ログの保存期間は30日、延長の上限は60日を採用。", conds=["検査用のログ", "30日", "60日"])
NOD = dict(before="DB とキャッシュを決めたい", rec="**推奨: 案2（DB は SQLite、キャッシュは Redis）**",
           content="DB は SQLite、キャッシュは Redis を採用。", conds=["SQLite", "Redis"])
REC = TWO["rec"]

U45 = "検査用のログの保存期間を45日にして。"
A45 = "検査用のログの保存期間を30日から45日に変えます。"
K45 = "検査用ログの保存期間を30日から45日に変更。"
CONDS45 = ["検査用のログ", "45日"]
CONDS_TWO = ["検査用のログ", "30日", "60日"]


def _turn(user, asst, i):
    return LedgerTurn(user_text=user, assistant_text=asst, id=i, project=P)


def _ev(source, span, n):
    return {"life": 1, "source": source, "span": span, "ledger_id": n}


def _tmp(case):
    tmp = tempfile.mkdtemp()
    case.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
    return tmp


def _plant(case, ex):
    """S を承認の対で植える (決定 / 依他起 / 強度 2)。次の life を始めて (store, sid, tmpdir) を返す。"""
    tmp = _tmp(case)
    store = alaya_store_at(os.path.join(tmp, "alaya.json"), os.path.join(tmp, "imprint_log.json"))
    store.begin_new_life()
    w1 = [_turn(ex["before"], "3 案あります。" + ex["rec"], 1), _turn("GO", "了解", 2)]
    r1 = store.imprint(
        w1,
        {"content": ex["content"], "conditions": ex["conds"], "polarity": "無記", "kind": "決定", "action": "new",
         "evidence": [{"source": "assistant", "span": ex["rec"]}, {"source": "user", "span": "GO"}]},
        injected_by_turn={}, session_by_turn=["s1", "s1"])
    case.assertEqual((r1["kind"], r1["sansho"], r1["seed"]["strength"]), ("決定", "依他起", 2), r1["reason"])
    sid = r1["seed"]["id"]
    case.assertTrue(alaya.approval_only(store.get_by_ids([sid])[0]))
    store.begin_new_life()
    return store, sid, tmp


def _sup(store, sid, user, asst, conds, content, action="supersede", user_only=False, i=4):
    evidence = [{"source": "user", "span": user}]
    if not user_only:
        evidence.append({"source": "assistant", "span": asst})
    p = {"content": content, "conditions": list(conds), "polarity": "無記", "kind": "決定", "action": action,
         "evidence": evidence}
    if action != "new":
        p["target_id"] = sid
    return store.imprint([_turn(user, asst, i)], p, injected_by_turn={0: {sid}}, session_by_turn=["s3"])


def _tseed(conds, assistant=REC, user="GO", kind="決定", sansho_class="依他起", extra=None):
    evidences = [_ev("assistant", assistant, 1), _ev("user", user, 2)]
    evidences += extra or []
    return _seed(1, conds, kind=kind, sansho_class=sansho_class, project=None, evidences=evidences)


class TestUntouchedRatifiedValue(unittest.TestCase):
    def test_two_values_untouched_returns_first_clause(self):
        self.assertEqual(alaya._untouched_ratified_value(_tseed(CONDS_TWO), "検査用のログの保存期間を45日にして。"),
                         "**推奨:案2(30日")

    def test_named_value_leaves_other(self):
        self.assertEqual(alaya._untouched_ratified_value(_tseed(CONDS_TWO), "検査用のログの保存期間を30日から45日にして。"),
                         "延長の上限は60日)**")

    def test_both_named_is_none(self):
        self.assertIsNone(alaya._untouched_ratified_value(_tseed(CONDS_TWO), "30日から45日、延長の上限を60日から90日に"))

    def test_single_value_is_none(self):
        s = _tseed(["検査用のログ", "30日"], assistant="**推奨: 案2（30日）**")
        self.assertIsNone(alaya._untouched_ratified_value(s, "検査用のログの保存期間を45日にして。"))

    def test_values_in_one_clause_is_none(self):
        s = _tseed(CONDS_TWO, assistant="保存期間は30日〜60日で可変")
        self.assertIsNone(alaya._untouched_ratified_value(s, "検査用のログの保存期間を45日にして。"))

    def test_user_said_value_is_none(self):
        s = _tseed(CONDS_TWO, user="30日でGO")
        self.assertIsNone(alaya._untouched_ratified_value(s, "検査用のログの保存期間を45日にして。"))

    def test_not_decision_or_not_etaki_is_none(self):
        for label, s in (("性向", _tseed(CONDS_TWO, kind="性向")), ("圓成實", _tseed(CONDS_TWO, sansho_class="圓成實"))):
            with self.subTest(label):
                self.assertIsNone(alaya._untouched_ratified_value(s, "検査用のログの保存期間を45日にして。"))

    def test_question_sentence_is_not_a_clause(self):
        s = _tseed(CONDS_TWO, assistant="30日でいいですか？延長の上限は60日。")
        self.assertIsNone(alaya._untouched_ratified_value(s, "検査用のログの保存期間を45日にして。"))

    def test_thousands_separator_not_split(self):
        s = _tseed(["ログ", "1,000件", "2,000件"], assistant="上限は1,000件、警告は2,000件")
        self.assertEqual(alaya._untouched_ratified_value(s, "上限を500件に"), "上限は1,000件")

    def test_touched_text_not_called_when_one_component(self):
        def boom():
            self.fail("touched_text を呼んではならない")
        s = _tseed(["検査用のログ", "30日"], assistant="**推奨: 案2（30日）**")
        self.assertIsNone(alaya._untouched_ratified_value(s, boom))

    def test_touched_text_called_once(self):
        calls = []

        def counting():
            calls.append(1)
            return "検査用のログの保存期間を45日にして。"
        alaya._untouched_ratified_value(_tseed(CONDS_TWO), counting)
        self.assertEqual(len(calls), 1)


class TestPartialReplaceApproved(unittest.TestCase):
    def setUp(self):
        self.store, self.sid, _tmpdir = _plant(self, TWO)

    def _s(self, sid=None, store=None):
        return (store or self.store).get_by_ids([sid or self.sid])[0]

    def _assert_s_unchanged(self, store=None, sid=None):
        s = self._s(sid, store)
        self.assertEqual(s["conditions"], CONDS_TWO)
        self.assertEqual(s["content"], TWO["content"])
        self.assertEqual(s["strength"], 2)
        self.assertEqual(s["history"], [])
        self.assertTrue(alaya.approval_only(s))

    def test_issue6_supersede_becomes_new(self):  # C1
        r = _sup(self.store, self.sid, U45, A45, CONDS45, K45)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertIn("部分交代", r["reason"])
        self._assert_s_unchanged()
        seeds = self.store.list_seeds()
        self.assertEqual(len(seeds), 2)
        new = [s for s in seeds if s["id"] != self.sid][0]
        self.assertEqual(new["conditions"], CONDS45)
        self.assertEqual(new["strength"], 1)

    def test_new_and_reinforce_unchanged(self):  # C1 new / reinforce
        """action new / reinforce は SPA の外 (supersede の腕だけ): S は不変で提案は new になる。
        固定のテスト (HEAD でも通る): SPA の壊しでは落ちない。縁の共有を緩める壊し (`_shares_condition` の need を 1 に) だけでも
        類似度が足りず落ちない (測定済み)。何を決めるかは「SPA は supersede の腕の外へ漏れていない」ことの回帰の見張りだけ。"""
        for action in ("new", "reinforce"):
            with self.subTest(action):
                store, sid, _ = _plant(self, TWO)
                r = _sup(store, sid, U45, A45, CONDS45, K45, action=action)
                self.assertTrue(r["is_new"], r["reason"])
                self._assert_s_unchanged(store, sid)

    def test_named_old_value_becomes_new(self):  # C2
        r = _sup(self.store, self.sid, "検査用のログの保存期間を30日から45日にして。", A45,
                 ["検査用のログ", "30日", "45日"], K45)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertIn("延長の上限は60日", r["reason"])
        self._assert_s_unchanged()

    def test_both_replaced_unnamed_becomes_new_known_limit(self):  # C3 (L2)
        r = _sup(self.store, self.sid, "検査用のログの保存期間を45日、延長の上限を90日にして。",
                 "保存期間を45日、延長の上限を90日に変えます。", ["検査用のログ", "45日", "90日"],
                 "検査用ログの保存期間は45日、延長の上限は90日に変更。")
        self.assertTrue(r["is_new"], r["reason"])

    def test_both_named_goes_through(self):  # C4
        r = _sup(self.store, self.sid, "検査用のログの保存期間を30日から45日、延長の上限を60日から90日にして。", "変えます。",
                 ["検査用のログ", "45日", "90日"], "検査用ログの保存期間は45日、延長の上限は90日に変更。")
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(self._s()["conditions"], ["検査用のログ", "45日", "90日"])

    def test_single_value_goes_through(self):  # C5
        store, sid, _ = _plant(self, EX1)
        r = _sup(store, sid, U45, A45, CONDS45, K45)
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(self._s(sid, store)["conditions"], CONDS45)

    def test_user_only_proposal_becomes_new(self):  # C6
        r = _sup(self.store, self.sid, U45, "了解", CONDS45, "検査用ログの保存期間を45日に変更。", user_only=True)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertEqual(r["sansho"], "圓成實")

    def test_non_digit_values_go_through_known_limit(self):  # C7 (L1)
        store, sid, _ = _plant(self, NOD)
        r = _sup(store, sid, "キャッシュは Memcached にして。", "キャッシュを Redis から Memcached に変えます。",
                 ["Memcached"], "キャッシュは Memcached に変更。")
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(self._s(sid, store)["conditions"], ["Memcached"])

    def test_assistant_restated_value_becomes_new(self):  # C9 (問い 4)
        r = _sup(self.store, self.sid, U45, "保存期間を45日にします。延長の上限は60日のままです。",
                 ["検査用のログ", "45日", "60日"], "検査用ログの保存期間を45日に変更 (延長の上限は60日のまま)。")
        self.assertTrue(r["is_new"], r["reason"])
        self._assert_s_unchanged()
        new = [s for s in self.store.list_seeds() if s["id"] != self.sid][0]
        self.assertEqual(new["conditions"], ["検査用のログ", "45日", "60日"])

    def test_assistant_restated_all_old_values_becomes_new(self):  # C9 の拡張 (M4 を決める: 旧い値を全部 assistant が言い直す)
        r = _sup(self.store, self.sid, U45, "保存期間を30日から45日に変えます。延長の上限は60日のままです。",
                 ["検査用のログ", "30日", "45日", "60日"], "検査用ログの保存期間を30日から45日に変更 (延長の上限は60日のまま)。")
        self.assertTrue(r["is_new"], r["reason"])
        self._assert_s_unchanged()

    def test_approval_pair_proposal_keeps_full_replace(self):  # P1・P1b
        cases = (
            ("P1", "保存期間を30日から45日に変えるのを推奨します。", CONDS45, CONDS45),
            ("P1b", "保存期間を45日、延長の上限は60日のままにするのを推奨します。",
             ["検査用のログ", "45日", "60日"], ["検査用のログ", "45日", "60日"]),
        )
        for label, a, conds, expect in cases:
            with self.subTest(label):
                store, sid, _ = _plant(self, TWO)
                window = [_turn("検査用のログの保存期間を見直したい", a, 4), _turn("GO", "了解", 5)]
                r = store.imprint(
                    window,
                    {"content": "検査用ログの保存期間を45日に変更。", "conditions": list(conds), "polarity": "無記",
                     "kind": "決定", "action": "supersede", "target_id": sid,
                     "evidence": [{"source": "assistant", "span": a}, {"source": "user", "span": "GO"}]},
                    injected_by_turn={0: {sid}, 1: {sid}}, session_by_turn=["s3", "s3"])
                self.assertTrue(r.get("superseded"), r["reason"])
                self.assertIsNone(r.get("echo_match"))
                self.assertEqual(self._s(sid, store)["conditions"], expect)

    def test_topic_only_user_span_seed_becomes_new(self):  # G1
        tmp = _tmp(self)
        store = alaya_store_at(os.path.join(tmp, "alaya.json"))
        store.begin_new_life()
        user, asst = "検査用のログの保存期間を決めて。", "検査用のログは保存期間を30日、延長の上限を60日にします。"
        r1 = store.imprint(
            [_turn(user, asst, 1)],
            {"content": "検査用ログの保存期間は30日、延長の上限は60日。", "conditions": CONDS_TWO, "polarity": "無記",
             "kind": "決定", "action": "new",
             "evidence": [{"source": "user", "span": user}, {"source": "assistant", "span": asst}]},
            injected_by_turn={}, session_by_turn=["s1"])
        sid = r1["seed"]["id"]
        seed = store.get_by_ids([sid])[0]
        self.assertEqual((seed["kind"], seed["sansho"]), ("決定", "依他起"), r1["reason"])
        self.assertFalse(alaya.approval_only(seed))
        store.begin_new_life()
        r = _sup(store, sid, U45, A45, CONDS45, K45)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertEqual(store.get_by_ids([sid])[0]["conditions"], CONDS_TWO)

    def test_merged_topic_only_seed_becomes_new(self):  # G2
        user, asst = "検査用のログの保存期間を決めて。", "検査用のログの保存期間は30日です。"
        r1 = self.store.imprint(
            [_turn(user, asst, 3)],
            {"content": TWO["content"], "conditions": ["検査用のログ", "30日", "保存期間"], "polarity": "無記",
             "kind": "決定", "action": "reinforce", "target_id": self.sid,
             "evidence": [{"source": "user", "span": user}, {"source": "assistant", "span": asst}]},
            injected_by_turn={}, session_by_turn=["s2"])
        self.assertEqual(r1["same_as"], self.sid, r1["reason"])   # 強化は組になり、組の根拠に利用者の題の言が入る
        self.assertFalse(alaya.approval_only(r1["seed"]))
        r = _sup(self.store, self.sid, "検査用のログの保存期間を30日から45日にして。", "保存期間を30日から45日に変えます。",
                 ["検査用のログ", "30日", "45日"], K45, i=5)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertEqual(self._s()["conditions"], CONDS_TWO)

    def test_two_steps_keep_each_value(self):  # 2 歩
        self.assertTrue(_sup(self.store, self.sid, U45, A45, CONDS45, K45)["is_new"])
        r = _sup(self.store, self.sid, "検査用のログの延長の上限を90日にして。", "延長の上限を60日から90日に変えます。",
                 ["検査用のログ", "90日"], "検査用ログの延長の上限を60日から90日に変更。", i=6)
        self.assertTrue(r["is_new"], r["reason"])
        seeds = sorted(self.store.list_seeds(), key=lambda s: s["id"])
        self.assertEqual([s["conditions"] for s in seeds],
                         [CONDS_TWO, CONDS45, ["検査用のログ", "90日"]])

    def test_horizontal_does_not_hide_approved_seed(self):  # H1
        d = _tmp(self)
        s1 = _seed(1, CONDS_TWO, kind="決定", sansho_class="依他起", strength=2, project=None, content=TWO["content"],
                   evidences=[_ev("assistant", REC, 1), _ev("user", "GO", 2)])
        s2 = _seed(2, ["検査用のログ", "30日"], kind="決定", sansho_class="依他起", strength=2, project=None,
                   content="検査用ログの保存期間は30日。",
                   evidences=[_ev("user", "検査用のログの保存期間は30日にして。", 3),
                              _ev("assistant", "検査用のログの保存期間は30日です。", 3)])
        _write_state(d, [s1, s2])
        store = alaya_store_at(os.path.join(d, "alaya.json"))
        user, asst = "検査用のログの保存期間を30日から45日にして。", "保存期間を30日から45日に変えます。"
        r = store.imprint(
            sansho.Turn(user_text=user, assistant_text=asst),
            {"content": K45, "conditions": ["検査用のログ", "30日", "45日"], "polarity": "無記", "kind": "決定",
             "action": "supersede", "target_id": 2,
             "evidence": [{"source": "user", "span": user}, {"source": "assistant", "span": asst}]})
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(r["also_superseded"], [])
        self.assertIsNone(store.get_by_ids([1])[0]["superseded_by"])
        self.assertIn("横断 supersede 見送り: #1", r["reason"])

    def test_partial_fallback_does_not_merge_into_target(self):
        _sup(self.store, self.sid, U45, A45, CONDS45, K45)
        s = self._s()
        self.assertEqual(s["strength"], 2)
        self.assertEqual(len(s["evidences"]), 2)


class TestTwinShadowRatified(unittest.TestCase):
    def _case(self, user, conds):
        store, sid, tmp = _plant(self, TWO)
        r = store.imprint(
            [_turn(user, "了解", 4)],
            {"content": "変更。", "conditions": list(conds), "polarity": "無記", "kind": "決定", "action": "new",
             "evidence": [{"source": "user", "span": user}]},
            injected_by_turn={0: {sid}}, session_by_turn=["s3"])
        self.assertEqual(r["sansho"], "圓成實", r["reason"])
        store.commit()
        return store, sid, tmp

    @staticmethod
    def _live(store, sid):
        """`_twin_shadows` の鍵 `id(seed)` は state 内のオブジェクトの id (get_by_ids は写しを返す)。"""
        return [s for s in store.state["seeds"] if s["id"] == sid][0]

    def _narrative(self, tmp):
        return MemoryEngine(tmp, new_life=False).recall("検査用のログの保存期間と延長の上限は？", project=P)["narrative"]

    def test_user_only_new_value_does_not_hide_approved_seed(self):  # C8
        store, sid, tmp = self._case("検査用のログの保存期間を30日から45日にして。", ["検査用のログ", "30日", "45日"])
        self.assertNotIn(id(self._live(store, sid)), alaya._twin_shadows(store.state["seeds"]))
        self.assertTrue(any("60日を採用" in line for line in self._narrative(tmp).splitlines()))

    def _propose_after_c8(self, action, with_user):
        """C8 の state (user だけの 圓成實 E が S と縁 2 語を共有する) に、S に類似する 依他起 の再提案を imprint する。"""
        store, sid, tmp = self._case("検査用のログの保存期間を30日から45日にして。", ["検査用のログ", "30日", "45日"])
        asst = "検査用のログの保存期間は30日、延長の上限は60日です。"
        user = "検査用のログの保存期間を決めて。" if with_user else "検査用のログの保存期間を教えて"
        evidence = ([{"source": "user", "span": user}] if with_user else []) + [{"source": "assistant", "span": asst}]
        p = {"content": TWO["content"], "conditions": CONDS_TWO, "polarity": "無記", "kind": "決定", "action": action,
             "evidence": evidence}
        if action != "new":
            p["target_id"] = sid
        r = store.imprint([_turn(user, asst, 6)], p, injected_by_turn={}, session_by_turn=["s4"])
        return r, store, sid

    def test_imprint_twin_match_after_t2(self):
        """T2 で影から外れた S への 依他起 の再提案 (測定: HEAD は user の span ありだと twin_match で記録のみ・S 不変、
        今は名指しの強化なら S と組 (和 3)、名指しなしは併合せず別の種子 (spec 2026-12-23-one-saying-one-seed-impl §9.2)。assistant だけの提案は HEAD も今も別の種子 #3 を植える)。"""
        for action in ("new", "reinforce"):
            with self.subTest(action, user_span=True):
                r, store, sid = self._propose_after_c8(action, True)
                self.assertIsNone(r.get("twin_match"), r["reason"])
                if action == "reinforce":
                    assert_grouped(self, store, r, sid, 3)
                    self.assertEqual(len(group_of_seed(store, sid)["evidences"]), 4)
                else:
                    assert_planted_apart(self, r)
                s = store.get_by_ids([sid])[0]
                self.assertEqual((s["strength"], len(s["evidences"])), (2, 2))
            with self.subTest(action, user_span=False):
                r, store, sid = self._propose_after_c8(action, False)
                self.assertTrue(r["is_new"], r["reason"])
                s = store.get_by_ids([sid])[0]
                self.assertEqual((s["strength"], len(s["evidences"])), (2, 2))

    def test_user_only_naming_all_values_still_hides(self):  # C8b
        store, sid, tmp = self._case("検査用のログの保存期間を30日から45日、延長の上限を60日から90日にして。",
                                     ["検査用のログ", "30日", "45日", "60日", "90日"])
        self.assertIn(id(self._live(store, sid)), alaya._twin_shadows(store.state["seeds"]))
        self.assertFalse(any("60日を採用" in line for line in self._narrative(tmp).splitlines()))


class TestTwinShadowCutsOnce(unittest.TestCase):
    def _count(self, n_e, repeats=1):
        """n_e 本の user だけの 圓成實 E に対する `_twin_shadows` で、H の assistant の span への `_sentence_pieces` の呼び出し数。"""
        h = _seed(1, CONDS_TWO, kind="決定", sansho_class="依他起", project=None, evidences=[_ev("assistant", REC, 1 + i) for i in range(repeats)] + [_ev("user", "GO", 99)])
        seeds = [h]
        for i in range(n_e):
            seeds.append(_seed(2 + i, ["検査用のログ", "30日", "45日"], kind="決定", sansho_class="圓成實", project=None,
                               evidences=[_ev("user", "検査用のログの保存期間を30日から45日にして。", 10 + i)]))
        calls = []
        real = alaya._sentence_pieces

        def counting(text):
            calls.append(text)
            return real(text)

        with mock.patch.object(alaya, "_sentence_pieces", counting):
            shadows = alaya._twin_shadows(seeds)
        self.assertNotIn(id(h), shadows)   # E は H の事 (60日) を残すので隠さない
        return sum(1 for t in calls if t == REC)

    def test_twin_shadows_cuts_h_once_per_seed(self):
        self.assertEqual(self._count(1), 1)
        self.assertEqual(self._count(20), 1)

    def test_repeated_identical_span_cut_once(self):
        """強化で積もる同じ span は 1 度だけ切る (費用が evidences の件数に比例しない)。"""
        self.assertEqual(self._count(3, repeats=5), 1)


class TestTwinSaidOfE(unittest.TestCase):
    """T2 の said(E) の規定 (設計書 §3.3): 疑の文を除いた残りで、user の span だけから作る。"""

    @staticmethod
    def _e(evidences):
        return _seed(2, ["検査用のログ", "30日", "45日"], kind="決定", sansho_class="圓成實", project=None, evidences=evidences)

    def test_twin_said_ignores_question_sentence(self):
        h = _tseed(CONDS_TWO)
        e = self._e([_ev("user", "検査用のログの保存期間を30日から45日にして。延長の上限は60日のままでいい？", 10)])
        self.assertNotIn(id(h), alaya._twin_shadows([h, e]))   # 問いで 60日 に触れただけでは H を隠さない

    def test_twin_said_reads_user_spans_only(self):
        h = _tseed(CONDS_TWO)
        e = self._e([_ev("assistant", "延長の上限は60日のままです。", 10), _ev("user", "検査用のログの保存期間を30日から45日にして。", 10)])
        self.assertNotIn(id(h), alaya._twin_shadows([h, e]))   # assistant の言は E の「言」に数えない

    def test_span_without_value_not_cut(self):
        h = _tseed(CONDS_TWO, extra=[_ev("assistant", "了解です。", 3)])
        e = self._e([_ev("user", "検査用のログの保存期間を30日から45日にして。", 10)])
        calls = []
        real = alaya._sentence_pieces

        def counting(text):
            calls.append(text)
            return real(text)

        with mock.patch.object(alaya, "_sentence_pieces", counting):
            alaya._twin_shadows([h, e])
        self.assertIn(REC, calls)                  # 値を言う span は切る (数える形が効いている)
        self.assertEqual(calls.count("了解です。"), 0)


if __name__ == "__main__":
    unittest.main()
