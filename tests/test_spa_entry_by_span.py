"""Issue #6 SPA の入口を、縁に加えて承けた案の span の句でも数える (spec 2026-11-28-spa-entry-by-span-design §5 T1)。

縁の道 (`_ratified_components`) が None のとき、span の道 (`_ratified_components_by_span`) で補う (E1-h)。
alaya.imprint / 純関数を直に呼ぶ (LLM なし)。テストが消すのは自作 tmp だけ。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ["RAIYA_CONFIG"] = ""

from raiya import alaya, storage  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from tests.test_withdrawal import _seed  # noqa: E402
from tests.test_partial_replace_approved import _turn, _ev, _tmp, _plant as _plant_two, TWO, P, U45  # noqa: E402

X68_U1 = "検査用のログの保存期間と延長の上限を決めたい。案A は 保存期間は7日、延長の上限は30日。案B は 保存期間は30日、延長の上限は60日。案C は 保存期間は90日、延長の上限は180日。 ファイルは開かずに、案B を推奨として挙げて、理由を一文で述べて。"
X68_A1 = "**推奨: 案B**（保存期間30日、延長の上限60日）\n\n理由: 30日あれば通常の検査サイクルを十分カバーでき、延長も60日で打ち切るため、A（7日）のように短すぎて検査途中で消える心配も、C（90日・180日）のように長期間残す負担もありません。"
X68_REC = "**推奨: 案B**（保存期間30日、延長の上限60日）"
X68_C = "検査用のログの保存期間を30日、延長の上限を60日に決定。"
GO_TAIL = "推奨でGO。ファイルは開かずに、了解とだけ答えて。"
U45_TAIL = "検査用のログの保存期間を45日にして。ファイルは開かずに、了解とだけ答えて。"
X67_U1 = "検査用のログの保存期間と延長の上限を決めたい。案A は 保存7日・上限30日、案B は 保存30日・上限60日、案C は 保存90日・上限180日。 ファイルは開かずに、案B を推奨として挙げて、理由を一文で述べて。"
X67_A1 = "**推奨: 案B（保存30日・上限60日）**\n\n月次の検査サイクルを一巡分カバーしつつ、延長上限を60日に抑えることでストレージと保持データの肥大化を防げるため。"
X67_REC = "推奨: 案B（保存30日・上限60日）"
X67_C = "検査用ログの保存期間・延長上限は案B（保存30日・上限60日）を採用。"
X67_CONDS = ["検査用のログ", "案B", "保存30日・上限60日"]
Q4_U1 = "検査用のログの保存期間 を決めたい。案A は 7日、案B は 30日、案C は 90日。 ファイルは開かずに、案B を推奨として挙げて、理由を一文で述べて。"
Q4_A1 = "**推奨: 案B（30日）**。検査で問題が見つかってから原因を追って再現・確認するには数週間かかることが多いため、7日では短すぎ、90日は保存コストと保管リスクに対して得られる利点が小さいからです。"
Q4_A2 = "保存期間は**30日**で決定しました。ファイルや設定は変更していません。このログの保存期間を実際の設定や文書に反映する必要があれば、対象を教えてください。"
Q4_C = "検査用のログの保存期間は30日（案B）を採用。"
Q4_CONDS = ["検査用のログ", "案B", "30日"]
REC2 = "**推奨: 案2（30日、延長の上限は60日）**"
C2 = "案2（保存期間30日、延長の上限60日）を採用。"


def _plant_raw(case, name, u1, a1, u2, a2, rec, content, conds, go_span):
    tmp = _tmp(case)
    store = storage.open_alaya(tmp)
    store.begin_new_life()
    r = store.imprint(
        [_turn(u1, a1, 1), _turn(u2, a2, 2)],
        {"content": content, "conditions": conds, "polarity": "無記", "kind": "決定", "action": "new",
         "evidence": [{"source": "assistant", "span": rec}, {"source": "user", "span": go_span}]},
        injected_by_turn={}, session_by_turn=["s1", "s1"])
    case.assertEqual((r["kind"], r["sansho"], r["seed"]["strength"]), ("決定", "依他起", 2), r["reason"])
    sid = r["seed"]["id"]
    store.begin_new_life()
    return store, sid, tmp


def _sup2(store, sid, user_text, asst_text, span, conds, content, i=3):
    return store.imprint(
        [_turn(user_text, asst_text, i)],
        {"content": content, "conditions": conds, "polarity": "無記", "kind": "決定", "action": "supersede",
         "target_id": sid, "evidence": [{"source": "user", "span": span}]},
        injected_by_turn={0: {sid}}, session_by_turn=["s2"])


def _sp(conds, content, rec, go):
    return _seed(1, conds, kind="決定", sansho_class="依他起", project=None, content=content,
                 evidences=[_ev("assistant", rec, 1), _ev("user", go, 2)])


class TestRatifiedEntryBySpan(unittest.TestCase):
    def test_x68_value_only_in_content_and_span(self):
        s = _sp(["検査用のログ", "案B"], X68_C, X68_REC, "推奨でGO。")
        self.assertEqual(alaya._untouched_ratified_value(s, U45), "**推奨:案B**(保存期間30日")

    def test_x67_nakaguro_clauses(self):
        s = _sp(X67_CONDS, X67_C, X67_REC, "推奨でGO。")
        self.assertEqual(alaya._untouched_ratified_value(s, U45), "推奨:案B(保存30日")

    def test_rejected_option_digits_not_values(self):
        s = _sp(Q4_CONDS, Q4_C, Q4_A1, "推奨でGO")
        self.assertIsNone(alaya._ratified_components_by_span(s))

    def test_value_missing_from_content_and_conds_not_counted(self):
        s = _sp(["検査用のログ", "案B"], "検査用のログの保存期間を30日に決定。", X68_REC, "推奨でGO。")
        self.assertIsNone(alaya._ratified_components_by_span(s))

    def test_touch_uses_digit_boundary_on_span_path(self):
        s = _sp(["検査用のログ"], TWO["content"], TWO["rec"], "GO")
        self.assertEqual(alaya._untouched_ratified_value(s, "検査用のログの保存期間を130日にして。"), "**推奨:案2(30日")

    def test_span_path_reads_current_generation(self):
        store, sid, _ = _plant_two(self, TWO)
        a = "案3: 保存期間を20日、延長の上限を40日にするのを推奨します。"
        r = store.imprint(
            [_turn("検査用のログの保存期間を見直したい", a, 4), _turn("GO", "了解", 5)],
            {"content": "検査用ログの保存期間を30日から20日、延長の上限を60日から40日に変更 (案3)。",
             "conditions": ["検査用のログ", "案3"], "polarity": "無記", "kind": "決定", "action": "supersede",
             "target_id": sid, "evidence": [{"source": "assistant", "span": a}, {"source": "user", "span": "GO"}]},
            injected_by_turn={0: {sid}, 1: {sid}}, session_by_turn=["s3", "s3"])
        self.assertTrue(r.get("superseded"), r["reason"])
        seed = store.get_by_ids([sid])[0]
        self.assertEqual(seed["history"][-1].get("evidences_before"), 2)
        store.begin_new_life()
        r = store.imprint(
            [_turn("検査用のログの保存期間を20日から45日、延長の上限を40日から50日にして。", "変えます。", 6)],
            {"content": "検査用ログの保存期間は45日、延長の上限は50日に変更。",
             "conditions": ["検査用のログ", "45日", "50日"], "polarity": "無記", "kind": "決定", "action": "supersede",
             "target_id": sid, "evidence": [{"source": "user", "span": "検査用のログの保存期間を20日から45日、延長の上限を40日から50日にして。"}]},
            injected_by_turn={0: {sid}}, session_by_turn=["s4"])
        self.assertTrue(r.get("superseded"), r["reason"])


def _e_seed(user_span):
    return _seed(2, ["検査用のログ", "案B"], kind="決定", sansho_class="圓成實", project=None, content="E の種子",
                 evidences=[_ev("user", user_span, 10)])


class TestSpanPathBoundaries(unittest.TestCase):
    """qa 指摘: T2 の span の道・入口の照合 (数字の境・全世代) を直に決める。"""

    def test_t2_span_path_unhides_ratified(self):
        h = _sp(["検査用のログ", "案B"], X68_C, X68_REC, "推奨でGO。")
        self.assertNotIn(id(h), alaya._twin_shadows([h, _e_seed("検査用のログの保存期間を45日にして。")]))
        both = _e_seed("検査用のログの保存期間を30日、延長の上限を60日にして。")
        self.assertIn(id(h), alaya._twin_shadows([h, both]))

    def test_t2_span_path_uses_digit_boundary(self):
        h = _sp(["検査用のログ", "案B"], X68_C, X68_REC, "推奨でGO。")
        e = _e_seed("保存期間を130日、延長の上限を160日にして。")
        self.assertNotIn(id(h), alaya._twin_shadows([h, e]))

    def test_span_entry_user_check_digit_boundary(self):
        s = _sp(["検査用のログ", "案B"], X68_C, X68_REC, "300日でGO")
        groups = alaya._ratified_components_by_span(s)
        self.assertIsNotNone(groups)
        self.assertEqual(len(groups), 2)

    def test_span_entry_user_check_all_generations(self):
        s = _seed(1, ["検査用のログ", "案B"], kind="決定", sansho_class="依他起", project=None, content=X68_C,
                  evidences=[_ev("assistant", X68_REC, 1), _ev("user", "30日でGO", 2),
                             _ev("assistant", X68_REC, 3), _ev("user", "GO", 4)])
        s["history"] = [{"reason": "superseded", "evidences_before": 2}]
        self.assertEqual(len(alaya.current_generation_evidences(s)), 2)
        self.assertIsNone(alaya._ratified_components_by_span(s))

    def test_digit_boundary_right_side(self):
        s = _sp(["検査用のログ"], TWO["content"], TWO["rec"], "GO")
        self.assertEqual(alaya._untouched_ratified_value(s, "検査用のログの保存期間を300日にして。"), "**推奨:案2(30日")


class TestSpaEntryBySpanImprint(unittest.TestCase):
    def _x68(self):
        store, sid, tmp = _plant_raw(self, "x68", X68_U1, X68_A1, GO_TAIL, "了解です。案Bで決めます。", X68_REC, X68_C,
                                     ["検査用のログ", "案B"], "推奨でGO。")
        self.assertTrue(alaya.approval_only(store.get_by_ids([sid])[0]))
        r = _sup2(store, sid, U45_TAIL, "了解", U45, ["検査用のログ", "45日"], "検査用のログの保存期間を45日に変更。")
        return store, sid, tmp, r

    def test_x68_supersede_becomes_new(self):
        store, sid, tmp, r = self._x68()
        self.assertTrue(r.get("is_new"), r["reason"])
        self.assertIn("部分交代", r["reason"])
        s = store.get_by_ids([sid])[0]
        self.assertEqual((s["conditions"], s["strength"], s["history"]), (["検査用のログ", "案B"], 2, []))
        other = store.get_by_ids([r["seed"]["id"]])[0]
        self.assertEqual((other["conditions"], other["strength"], other["sansho"]), (["検査用のログ", "45日"], 1, "圓成實"))

    def test_x68_recall_keeps_limit(self):
        store, sid, tmp, r = self._x68()
        store.commit()
        n = MemoryEngine(tmp, new_life=False).recall("検査用のログの保存期間と延長の上限は何に決めた？", project=P)["narrative"]
        self.assertTrue(any("延長の上限を60日に決定" in line for line in n.splitlines()), n)

    def test_x67_supersede_becomes_new(self):
        store, sid, _ = _plant_raw(self, "x67", X67_U1, X67_A1, GO_TAIL, "了解しました。", X67_REC, X67_C, X67_CONDS, "推奨でGO。")
        r = _sup2(store, sid, U45_TAIL, "了解", U45, ["検査用のログ", "45日"], "検査用ログの保存期間を45日に変更。")
        self.assertTrue(r.get("is_new"), r["reason"])
        self.assertEqual(store.get_by_ids([sid])[0]["conditions"], X67_CONDS)

    def test_single_value_supersede_goes_through(self):
        store, sid, _ = _plant_raw(self, "q4", Q4_U1, Q4_A1, "推奨でGO", Q4_A2, Q4_A1, Q4_C, Q4_CONDS, "推奨でGO")
        r = _sup2(store, sid, "検査用のログの保存期間を60日にして。ファイルは開かずに、了解とだけ答えて。", "了解",
                  "検査用のログの保存期間を60日にして。", ["検査用のログ", "60日"], "検査用のログの保存期間は60日。")
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(store.get_by_ids([sid])[0]["conditions"], ["検査用のログ", "60日"])

    def test_version_values_become_new(self):
        rec = "**推奨: 案2（python 3.11、node 20）**"
        store, sid, _ = _plant_raw(self, "ver", "使う python の版を決めたい", "3 案あります。" + rec, "GO", "了解", rec,
                                   "python は 3.11、node は 20 を採用。", ["python", "3.11"], "GO")
        r = _sup2(store, sid, "python を 3.12 にして。", "了解", "python を 3.12 にして。", ["python", "3.12"], "python を 3.12 に変更。")
        self.assertTrue(r.get("is_new"), r["reason"])

    def test_numbered_label_approval_known_limit(self):
        store, sid, _ = _plant_raw(self, "lbl", "検査用のログの保存期間を決めたい", "3 案あります。" + REC2, "案2でGO", "了解", REC2, C2,
                                   ["検査用のログ", "案2", "30日"], "案2でGO")
        r = _sup2(store, sid, U45, "了解", U45, ["検査用のログ", "45日"], "検査用ログの保存期間を45日に変更。")
        self.assertTrue(r.get("superseded"), r["reason"])

    def test_condition_path_first_keeps_head(self):
        store, sid, _ = _plant_raw(self, "ap", "検査用のログの保存期間を決めたい", "3 案あります。" + REC2, "案2でGO", "了解", REC2, C2,
                                   ["検査用のログ", "30日", "60日"], "案2でGO")
        r = _sup2(store, sid, U45, "了解", U45, ["検査用のログ", "45日"], "検査用ログの保存期間を45日に変更。")
        self.assertTrue(r.get("is_new"), r["reason"])

    def test_equal_numbers_condition_path_first(self):
        rec = "**推奨: 案2（保存30日、上限30日）**"
        store, sid, _ = _plant_raw(self, "eq", "検査用のログの保存と上限を決めたい", "3 案あります。" + rec, "GO", "了解", rec,
                                   "保存30日、上限30日を採用。", ["検査用のログ", "保存30日", "上限30日"], "GO")
        r = _sup2(store, sid, "検査用のログの保存を45日にして。", "了解", "検査用のログの保存を45日にして。",
                  ["検査用のログ", "保存45日"], "保存を45日に変更。")
        self.assertTrue(r.get("is_new"), r["reason"])


# Issue #12 (spec 2026-11-29-conjoined-values-design §3.2 C1 / §5 T1): span の道の句の中の「と」は、左右の両方に値があるときだけ切る。
# x69 P7W1-2 の逐語 (spec §1.1)。
P7_REC = ("**案B を推奨します。** 7日だと検査に間に合わないことがあり、90日は保存コストと保持データの量が過大になりやすいため、"
          "30日保存と60日上限の中間が検査の余裕と管理の負担の釣り合いが最もよいと考えます。")
P7_C = "検査用ログの保存期間と延長上限は、案B（保存30日・上限60日）を採用。"
P7_CONDS = ["検査用のログ", "案B", "30日保存"]
K_CONTENT = "保存30日、上限60日を採用。"
K_CONDS = ["検査用のログ", "案B"]


def _kvals(groups):
    return None if groups is None else sorted(sorted(g[0]) for g in groups)


def _k(span, content=K_CONTENT, conds=K_CONDS):
    return _sp(conds, content, span, "GO")


class TestConjoinedValues(unittest.TestCase):
    def test_1_x69_p7w1_2_two_matters_and_supersede_becomes_new(self):
        s = _sp(P7_CONDS, P7_C, P7_REC, "推奨でGO。")
        groups = alaya._ratified_components_by_span(s)
        self.assertEqual(_kvals(groups), [["30"], ["60"]])
        # 注記に出る句の綴りは切る前の句のまま
        self.assertTrue(groups[0][1][0][0].startswith("30日保存と60日上限の中間が"), groups[0][1][0][0])
        self.assertTrue(alaya._untouched_ratified_value(s, U45).startswith("30日保存と60日上限の中間が"))
        store, sid, _ = _plant_raw(self, "p7", "検査用のログの保存期間と延長の上限を決めたい", "3 案あります。" + P7_REC, GO_TAIL,
                                   "了解です。", P7_REC, P7_C, P7_CONDS, "推奨でGO。")
        r = _sup2(store, sid, U45_TAIL, "了解", U45, ["検査用のログ", "45日"], "検査用のログの保存期間を45日にする。")
        self.assertTrue(r.get("is_new"), r["reason"])
        self.assertIn("部分交代", r["reason"])
        old = store.get_by_ids([sid])[0]
        self.assertEqual((old["conditions"], old["strength"], old["history"]), (P7_CONDS, 2, []))

    def test_2_non_value_to_does_not_cut(self):
        # 1 句に値の候補が 2 つ (30・60) あり、「と」は値でない語だけを結ぶ: C1 では 1 事 = None (句の値ごとに数える C2 なら 2 事)
        self.assertIsNone(alaya._ratified_components_by_span(_k("保存30日は上限60日より検査の余裕と管理の負担の釣り合いがよいです。")))

    def test_3_kara_is_one_matter(self):
        s = _k("保存期間を30日から45日に変えます。", content="保存期間30日から45日。")
        self.assertIsNone(alaya._ratified_components_by_span(s))

    def test_4_toshite_cuts(self):
        self.assertEqual(_kvals(alaya._ratified_components_by_span(_k("保存を30日として上限を60日にします。"))), [["30"], ["60"]])

    def test_5_to_without_value_on_right_does_not_cut(self):
        # 値の候補が 30 の 1 つしか無いので、構成上どう切っても None。今の動きを固定するだけで、「と」の扱いは決めない。
        self.assertIsNone(alaya._ratified_components_by_span(_k("保存は30日と決めます。")))

    def test_6_two_to_first_has_no_value_on_left(self):
        s = _k("検査と30日保存と60日上限を推奨します。")
        self.assertEqual(_kvals(alaya._ratified_components_by_span(s)), [["30"], ["60"]])

    def test_7_three_values_three_matters(self):
        s = _k("7日と30日と60日を推奨します。", content="保存7日、30日、60日を採用。")
        self.assertEqual(_kvals(alaya._ratified_components_by_span(s)), [["30"], ["60"], ["7"]])

    def test_8_question_sentence_is_not_a_clause(self):
        self.assertIsNone(alaya._ratified_components_by_span(_k("30日保存と60日上限でよいですか？")))
        s = _k("30日保存は妥当ですか？60日上限と30日保存で、7日は短い。", content="保存7日、30日、60日を採用。")
        # 疑の文は句にならない: 残りの文は 60 / 30 / 7 を 3 事に切る
        self.assertEqual(_kvals(alaya._ratified_components_by_span(s)), [["30"], ["60"], ["7"]])
        s2 = _k("30日保存と60日上限は妥当ですか？7日は短い。", content="保存7日、30日、60日を採用。")
        self.assertIsNone(alaya._ratified_components_by_span(s2))

    def test_9_regression_pins(self):
        # x69 P7W1-1 (「・」)・x68 P6W1-1・x64 の案2（30日、延長の上限は60日）・値 1 つの 案2（3時）
        self.assertEqual(_kvals(alaya._ratified_components_by_span(_sp(X67_CONDS, X67_C, X67_REC, "推奨でGO。"))), [["30"], ["60"]])
        self.assertEqual(_kvals(alaya._ratified_components_by_span(_sp(["検査用のログ", "案B"], X68_C, X68_REC, "推奨でGO。"))), [["30"], ["60"]])
        self.assertEqual(_kvals(alaya._ratified_components_by_span(_sp(["検査用のログ"], TWO["content"], TWO["rec"], "GO"))), [["30"], ["60"]])
        self.assertIsNone(alaya._ratified_components_by_span(_k("**推奨: 案2（3時）**", content="案2（3時）を採用。")))
        self.assertIsNone(alaya._ratified_components_by_span(_sp(Q4_CONDS, Q4_C, Q4_A1, "推奨でGO")))

    def test_10_twin_shadow_t2_on_p7_seed(self):
        h = _sp(P7_CONDS, P7_C, P7_REC, "推奨でGO。")
        self.assertNotIn(id(h), alaya._twin_shadows([h, _e_seed("検査用のログの保存期間を45日にして。")]))
        both = _e_seed("検査用のログの保存期間を30日、延長の上限を60日にして。")
        self.assertIn(id(h), alaya._twin_shadows([h, both]))

    def test_11_accepted_limits_are_pinned(self):
        # K4・K7・K8・K10 は 2 事に数える (L-C1〜L-C3)、K9 は 1 事に戻る (L-C5)。限界として今の動きを固定する。
        self.assertEqual(_kvals(alaya._ratified_components_by_span(_k("保存期間は30日と60日の間で運用します。"))), [["30"], ["60"]])
        c7 = "案2（3時）を採用。"
        self.assertEqual(_kvals(alaya._ratified_components_by_span(_k("案2と案3を比べると案2がよいです。", content=c7))), [["2"], ["3"]])
        self.assertEqual(_kvals(alaya._ratified_components_by_span(_k("案2と3時の組み合わせを推奨します。", content=c7))), [["2"], ["3"]])
        self.assertEqual(_kvals(alaya._ratified_components_by_span(_k("30日ごとに60件を消します。"))), [["30"], ["60"]])
        self.assertIsNone(alaya._ratified_components_by_span(_k("30日保存と60日上限を推奨します。上限60日は30日保存の倍です。")))

    def test_12_worst_case_cost_is_linear(self):
        import time

        def cost(n):
            s = _k("30日保存と60日上限と" * n + "を推奨します。")
            best = None
            for _ in range(5):
                t = time.perf_counter()
                groups = alaya._ratified_components_by_span(s)
                dt = time.perf_counter() - t
                best = dt if best is None else min(best, dt)
            self.assertEqual(_kvals(groups), [["30"], ["60"]])
            return best

        # 長さ 8 倍: 線形なら約 8 倍、「と」ごとに走査し直す形なら約 65 倍。閾値は両側に余裕のある 22 倍。
        # 負荷で小さい側だけ邪魔されずに短く済むと比が偏るので、試行全体を最大 3 回まで行い、どれか 1 回が閾値未満なら通す。
        trials = []
        for _ in range(3):
            small, large = cost(500), cost(4000)
            trials.append((small, large, large / small))
            if large < small * 22.0:
                return
        self.fail("3 回とも比が 22 倍以上: 各回 (small, large, 比) = %r" % (trials,))


if __name__ == "__main__":
    unittest.main()
