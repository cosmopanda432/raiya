"""`AlayaStore.imprint` の身分 (sansho) はゲート (`sansho.evaluate_proposal`) の出力からだけ来る -- 挙動の側の検査。

整理 2 段目 (docs/superpowers/specs/2026-12-16-imprint-split-design.md §4) で、`imprint` を段に分けたため、
tests/test_static_pins.py の `test_imprints_sansho_class_is_the_gates_decision_and_nothing_else` は 1 つの関数の中の数えでは閉じなくなった
(値が関数の間を渡る)。そこで検査を 2 つ対にした: 静的な lint (その test。禁止形の網で証明ではない) と、この挙動のテスト。

この挙動のテスト (自作の場面だけ。本番の記録は使わない・LLM は呼ばない):
1. どの呼び出しでも、書かれた種子・隔離・結果・記録行の身分が、その呼び出しの最後のゲートの出力と等しい
   (別の座の貼り合わせで判定し直したときは、判定し直した方の出力)。
2. 提案の自称の `sansho`・`source` の欄 (提案の最上位と、evidence の各項) を変えても、結果・種子・隔離・記録行 (提案の写しを除く) は変わらない。
テストが消すのは自作の `tempfile.mkdtemp` だけ。

場面は 2 通り: 手で書いた `SCENES` (各段の門に 1 つずつ当たる) と、乱数の場面 3000 件 (tests/_imprint_scenes.py。bench の網 3 の写し) の全部。
"""
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

os.environ["RAIYA_CONFIG"] = ""

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from collections import Counter  # noqa: E402

from raiya import sansho  # noqa: E402
from raiya.alaya import _ImprintJudge, _ImprintRecord, _Reading  # noqa: E402
from raiya.ledger import LedgerTurn  # noqa: E402
from tests import _imprint_scenes  # noqa: E402
from tests._state_fixture import alaya_store_at  # noqa: E402

T = sansho.Turn

# 結果の鍵のうち、判定の名の代わりに入る「記録のみ」の判定。
_RECORD_ONLY_DECISIONS = ("reject", "双子照合", "取り下げ照合")


def _prop(evidence, content="公開は来月", conds=("公開",), kind="性向", **kw):
    p = {
        "content": content, "conditions": list(conds), "polarity": "無記", "kind": kind,
        "evidence": [{"source": s, "span": sp} for s, sp in evidence],
    }
    p.update(kw)
    return p


# --- 場面 (自作)。`imprint(window, proposal, **kw)` が 1 回の呼び出し。ここの文は作例で、本番の記録ではない ---
def _scene_narrow_to_user_seat(store, imprint):
    # 座 x の user の言と座 y の assistant の言: 貼り合わせは依他起、座を絞ると 圓成實 に判定し直される (2 回目のゲートの出力が最後)。
    window = [T("公開は来月にする", ""), T("別の話", "公開時期は E-1 です")]
    imprint(window, _prop([("user", "公開は来月にする"), ("assistant", "公開時期は E-1 です")]), session_by_turn=["x", "y"])


def _scene_narrow_then_reject(store, imprint):
    window = [T("猫が好き", ""), T("犬が好き", "")]
    imprint(window, _prop([("user", "猫が好き"), ("user", "犬が好き")], content="猫と犬", conds=("猫", "犬")), session_by_turn=["a", "b"])


def _scene_user_new(store, imprint):
    imprint([T("公開は来月にする", "")], _prop([("user", "公開は来月にする")]))


def _scene_assistant_only_new(store, imprint):
    imprint([T("別の話", "公開時期は E-1 です")], _prop([("assistant", "公開時期は E-1 です")]))


def _scene_quarantine(store, imprint):
    imprint([T("公開は来月にする", "")], _prop([("user", "この言は往復に無い")]))


def _scene_reject_ungrounded_condition(store, imprint):
    imprint([T("公開は来月にする", "")], _prop([("user", "公開は来月にする")], conds=("窓に無い縁",)))


def _scene_reinforce(store, imprint):
    first = imprint([T("公開は来月にする", "")], _prop([("user", "公開は来月にする")]))
    imprint([T("公開は来月にする", "")], _prop([("user", "公開は来月にする")], action="reinforce", target_id=first["seed"]["id"]))


def _scene_supersede(store, imprint):
    first = imprint([T("公開は来月にする", "")], _prop([("user", "公開は来月にする")]))
    imprint([T("公開は再来月にする", "")],
            _prop([("user", "公開は再来月にする")], content="公開は再来月", action="supersede", target_id=first["seed"]["id"]))


def _scene_user_span_seed_then_assistant_only(store, imprint):
    # D: user の逐語を持つ種子を assistant だけの提案は強められない (記録のみ。身分は提案のもの = 依他起)。
    first = imprint([T("公開は来月にする", "")], _prop([("user", "公開は来月にする")]))
    imprint([T("別の話", "公開は来月にする予定です")],
            _prop([("assistant", "公開は来月にする予定です")], action="reinforce", target_id=first["seed"]["id"]))


def _scene_merge_similar(store, imprint):
    # 類似の門 (段 9): 同じ内容の 2 回目の new は、最良が生きた種子なので併合せず次の段へ進む。
    imprint([T("猫は外に出す", "")], _prop([("user", "猫は外に出す")], content="猫は外に出す", conds=("猫", "外")))
    imprint([T("猫は外に出す", "")], _prop([("user", "猫は外に出す")], content="猫は外に出す", conds=("猫", "外")))


def _scene_twin_match(store, imprint):
    # 双子照合 (#78): 依他起の種子 H が、縁を 2 語共有する圓成實 E に隠された後、H と同じ提案が来ると積まず記録のみ (身分は提案のゲートの出力 = 依他起)。
    imprint([T("別の話", "公開は来月にする予定です 来月")], _prop([("assistant", "公開は来月にする予定です 来月")], content="公開は来月", conds=("公開", "来月")))
    imprint([T("公開は来月にする 来月", "")], _prop([("user", "公開は来月にする 来月")], content="公開は来月に決めた", conds=("公開", "来月")))
    imprint([T("別の話", "公開は来月にする予定です 来月")], _prop([("assistant", "公開は来月にする予定です 来月")], content="公開は来月", conds=("公開", "来月")))


def _scene_horizontal_supersede(store, imprint):
    # 横断 supersede (段 7): 置き換えた種子が、縁を 2 語以上共有する別の種子に superseded_by を立てる。
    a = imprint([T("猫は外に出す 犬は中", "")], _prop([("user", "猫は外に出す 犬は中")], content="aaaaaaaaaa", conds=("猫", "外")))
    imprint([T("鳥は外に出す 犬は中", "")], _prop([("user", "鳥は外に出す 犬は中")], content="zzzzzzzzzz", conds=("犬", "中")))
    imprint([T("猫は外に出す 犬は中", "")],
            _prop([("user", "猫は外に出す 犬は中")], content="qqqqqqqqqq", conds=("猫", "外", "犬", "中"), action="supersede", target_id=a["seed"]["id"]))


def _scene_observed_place(store, imprint):
    # 観測の窓 (O0〜O4): span が観測の本文に在れば 依他起 (観測の印つき) で植わる。身分は提案の自称でなくゲートの出力。
    window = [sansho.ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv", observation_ref="argv=[ls] exit=0")]
    imprint(window, _prop([("assistant", "/tmp/x/out.csv")], content="出力は /tmp/x/out.csv にある", conds=("out.csv", "出力"), kind="所在"))


def _scene_observed_without_observed_span(store, imprint):
    # 観測の窓 O1: span が assistant の本文にだけ在る提案は却下 (記録のみ)。
    window = [sansho.ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv")]
    imprint(window, _prop([("assistant", "出力を書いた")], content="出力は書いた", conds=("出力",), kind="所在"))


_APPROVAL_PROJ = "/proj/gate"


def _ledger_turn(user, assistant, i):
    return LedgerTurn(user_text=user, assistant_text=assistant, id=i, project=_APPROVAL_PROJ)


def _scene_approval_pair(store, imprint):
    # T1: 承認の対 (assistant の推奨 + user の GO)。span の往復が付け替わっても身分はゲートの判定のまま。
    rec = "推奨: 案3 で SQLite を使う。"
    window = [_ledger_turn("どうしますか", rec, 1), _ledger_turn("推奨でGO", "了解です", 2)]
    imprint(window, _prop([("assistant", rec), ("user", "推奨でGO")], content="案3 で SQLite を使う", conds=("SQLite", "案3"), kind="決定"))


_P = "/proj/gate"


def _lt(user, assistant, i, project=_P):
    return LedgerTurn(user_text=user, assistant_text=assistant, id=i, project=project)


_SC_S1 = "キャッシュは Memcached に決めた。単純なキー値用途だから。"
_SC_CONTENT = "キャッシュに Memcached を採用（単純なキー値用途のため）"
_SC_CONDS = ("キャッシュ", "Memcached")
_SC_ANSWER = "キャッシュには Memcached を使います。理由は単純なキー値用途だからです。"
_SC_REQUEST = "キャッシュに何を使うか、理由も含めて教えて。"


def _plant_user_topic(imprint):
    """生きた 圓成實 の種子 E (user の逐語だけ)。次の呼び出しの前に呼び手が begin_new_life する。"""
    r = imprint([_lt(_SC_S1, "了解", 1)], _prop([("user", _SC_S1)], content=_SC_CONTENT, conds=_SC_CONDS, kind="決定"))
    return r["seed"]["id"]


def _scene_settled_match(store, imprint):
    # SC' (段 10): 生きた 圓成實 E と content が同じ 依他起 の提案 (依頼文と答え) は、植えず記録のみ (settled_match)。
    sid = _plant_user_topic(imprint)
    store.begin_new_life()
    imprint([_lt(_SC_REQUEST, _SC_ANSWER, 2)],
            _prop([("user", _SC_REQUEST), ("assistant", _SC_ANSWER)], content=_SC_CONTENT, conds=_SC_CONDS, kind="決定", action="reinforce", target_id=sid))


_EC_SPAN = "設定ファイルは config/ に置く。配置はそこ。"
_EC_ASSIST = "確認: 設定ファイルは config に置くのではなく別の場所の話です"


def _scene_echo_match(store, imprint, extra_seed=False):
    # EC2' (段 11): 注入済みの種子の復唱 (縁を 1 語共有・target_id が指す)。記録のみ (echo_match)。
    first = imprint([_lt(_EC_SPAN, "", 1)], _prop([("user", _EC_SPAN)], content="設定ファイルは config/ に置く", conds=("設定ファイル", "config", "配置"), kind="所在"))
    sid = first["seed"]["id"]
    injected = {0: {sid}}
    conds = ("設定ファイル", "config")
    assist = _EC_ASSIST
    if extra_seed:
        # 提案と縁を 2 語ずつ共有する、注入済みの別の種子をもう 1 つ (縁が 1 語しか重ならないので併合されない)。2 つとも当たるとき id の小さい方が echo_match になる。
        span2 = "設定ファイルは docs/ の別の置き場に移す。"
        second = imprint([_lt(span2, "", 2)], _prop([("user", span2)], content="設定ファイルは別の置き場に移す", conds=("設定ファイル", "別の置き場"), kind="所在"))
        injected = {0: {sid, second["seed"]["id"]}}
        conds = ("設定ファイル", "config", "別の置き場")
        assist = "確認: 設定ファイルは config に置くのではなく別の置き場の話です"
    imprint([_lt("前に決めたことを全部確認して。", assist, 3)],
            _prop([("user", "前に決めたことを全部確認して。"), ("assistant", assist)], content="設定ファイルを config に置く", conds=conds, kind="所在"),
            injected_by_turn=injected)


def _scene_echo_match_two_injected(store, imprint):
    _scene_echo_match(store, imprint, extra_seed=True)


_REQ = "使う python の版について、いまの決定を復唱して。"
_REQ_ECHO = "python は 3.11 を採用、という決定です。"
_REQ_REC = "**推奨: 案2（python 3.11）**"
_REQ_CONDS = ("python", "3.11")
_REQ_CONTENT = "python は 3.11 を採用。"


def _plant_approval(imprint):
    r = imprint([_lt("使う python の版を決めたい", "3 案あります。" + _REQ_REC, 1), _lt("GO", "了解", 2)],
                _prop([("assistant", _REQ_REC), ("user", "GO")], content=_REQ_CONTENT, conds=_REQ_CONDS, kind="決定"),
                injected_by_turn={}, session_by_turn=["s1", "s1"])
    return r["seed"]["id"]


def _scene_request_echo_new(store, imprint):
    # R'-new (段 12): 注入済みの承認の対の種子 (依他起) の、依頼文 (user の言) と復唱 (assistant の言) だけの new の提案は、植えず記録のみ。
    sid = _plant_approval(imprint)
    store.begin_new_life()
    imprint([_lt(_REQ, _REQ_ECHO, 4), _lt("GO", "了解しました", 5)],
            _prop([("user", _REQ), ("assistant", _REQ_ECHO)], content=_REQ_CONTENT, conds=("python", "決定"), kind="決定", action="new"),
            injected_by_turn={0: {sid}}, session_by_turn=["s3", "s3"])


def _scene_withdrawn_match(store, imprint):
    # 取り下げ照合: 取り下げた種子と同じ提案は植えず記録のみ (withdrawn_match)。
    sid = _plant_user_topic(imprint)
    store.withdraw(sid, {"by": "検査", "at": "2026-12-20T00:00:00", "reason": "誤り", "ledger_ids": [], "spans": [], "life": 1, "replaced_by": None})
    store.begin_new_life()
    imprint([_lt(_SC_S1, "了解", 5)], _prop([("user", _SC_S1)], content=_SC_CONTENT, conds=_SC_CONDS, kind="決定"))


def _scene_resume_point_special(store, imprint):
    # 再開点の特則 (段 6): 同 project の既存の 再開点 があれば、action が new でも既存を target にした supersede に読み替える。
    imprint([_lt("次 = 古事記を読む", "了解", 1)], _prop([("user", "次 = 古事記を読む")], content="次 = 古事記を読む。", conds=("古事記",), kind="再開点"))
    store.begin_new_life()
    imprint([_lt("次 = 設計書の見直し", "了解", 4)], _prop([("user", "次 = 設計書の見直し")], content="次 = 設計書の見直し。", conds=("設計書",), kind="再開点", action="new"))


SCENES = (
    _scene_narrow_to_user_seat,
    _scene_narrow_then_reject,
    _scene_user_new,
    _scene_assistant_only_new,
    _scene_quarantine,
    _scene_reject_ungrounded_condition,
    _scene_reinforce,
    _scene_supersede,
    _scene_user_span_seed_then_assistant_only,
    _scene_approval_pair,
    _scene_merge_similar,
    _scene_twin_match,
    _scene_horizontal_supersede,
    _scene_settled_match,
    _scene_echo_match,
    _scene_request_echo_new,
    _scene_withdrawn_match,
    _scene_resume_point_special,
    _scene_echo_match_two_injected,
    _scene_observed_place,
    _scene_observed_without_observed_span,
)


def _tamper(proposal, claimed_class, claimed_source):
    """提案の自称の欄を替えた写し (最上位の sansho・source と、evidence の各項の source)。span (引用) は変えない。"""
    p = copy.deepcopy(proposal)
    p["sansho"] = claimed_class
    p["source"] = claimed_source
    for item in p["evidence"]:
        item["source"] = claimed_source
    return p


class TestImprintSanshoComesFromTheGate(unittest.TestCase):
    def _run(self, scene, claim=None):
        """場面を新しい store で走らせる。各呼び出しの (結果, その呼び出しのゲートの出力の列) と store を返す。claim = (身分, source) なら提案の自称を替える。"""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        store = alaya_store_at(os.path.join(d, "alaya.json"))
        store.begin_new_life()
        calls = []
        gates = []
        real = sansho.evaluate_proposal

        def spy(proposal, turns):
            out = real(proposal, turns)
            gates.append(out)
            return out

        def imprint(window, proposal, **kw):
            if claim is not None:
                proposal = _tamper(proposal, *claim)
            del gates[:]
            with mock.patch.object(sansho, "evaluate_proposal", spy):
                result = store.imprint(window, proposal, **kw)
            calls.append((result, list(gates)))
            return result

        scene(store, imprint)
        return store, calls

    def test_written_sansho_equals_the_last_gate_output_in_every_scene(self):
        seen = set()
        for scene in SCENES:
            with self.subTest(scene=scene.__name__):
                store, calls = self._run(scene)
                self.assertTrue(calls)
                log = store.list_imprint_log()
                self.assertEqual(len(log), len(calls))
                for (result, gates), row in zip(calls, log):
                    self.assertIn(len(gates), (1, 2))
                    last = gates[-1]
                    seen.add(result["decision"])
                    self.assertEqual(result["sansho"], last["sansho"])
                    if result["decision"] != last["decision"]:
                        self.assertIn(result["decision"], _RECORD_ONLY_DECISIONS)
                    self.assertEqual(row["decision"], result["decision"])
                    if result["seed"] is not None:
                        # 組の写しの身分は代表のもの。書いた行 (記録行の seed_id) の身分が、この呼び出しのゲートの出力
                        written = row["seed_id"] if "same_as" in result else result["seed"]["id"]
                        stored = {s["id"]: s for s in store.list_seeds()}[written]
                        self.assertEqual(stored["sansho"], last["decision"])
                        if "same_as" not in result:
                            self.assertEqual(result["seed"]["sansho"], last["decision"])
                    if "quarantine_entry" in result:
                        self.assertEqual(result["quarantine_entry"]["sansho"], last["decision"])
                        self.assertEqual(last["decision"], "遍計所執")
                # 書かれた種子の身分は、それを書いた呼び出しの最後のゲートの出力 (最後の呼び出しが種子を書いたとき)。
                result, gates = calls[-1]
                if result["seed"] is not None:
                    written = log[-1]["seed_id"] if "same_as" in result else result["seed"]["id"]
                    live = [s for s in store.list_seeds() if s["id"] == written]
                    self.assertEqual([s["sansho"] for s in live], [gates[-1]["decision"]])
                for entry in store.state["quarantine"]:
                    self.assertEqual(entry["sansho"], "遍計所執")
        # 場面が分かれ道を通っていること (全部が同じ結果だと、等しいことは何も決めない)。
        self.assertGreaterEqual(len(seen), 3, seen)

    def test_narrowing_scene_writes_the_regated_class(self):
        # 2 回ゲートを通る場面で、最後 (判定し直し) の出力が 圓成實 に変わり、結果・種子・記録行がそれに従うことを個別に固定する。
        store, calls = self._run(_scene_narrow_to_user_seat)
        (result, gates), = calls
        self.assertEqual([g["decision"] for g in gates], ["依他起", "圓成實"])
        self.assertEqual((result["decision"], result["sansho"]), ("圓成實", "圓成實"))
        self.assertEqual([s["sansho"] for s in store.list_seeds()], ["圓成實"])
        self.assertEqual(store.list_imprint_log()[-1]["decision"], "圓成實")

    def _observed(self, store, calls):
        """自称の欄を替えても変わってはいけない観測 (提案の写しと、span に残る自称の source を除く)。"""
        results = []
        for result, _gates in calls:
            r = copy.deepcopy(result)
            for sp in r.get("spans", []):
                sp.pop("source", None)
            results.append(r)
        rows = [{k: v for k, v in row.items() if k != "proposal"} for row in store.list_imprint_log()]
        return {"results": results, "seeds": store.list_seeds(), "quarantine": copy.deepcopy(store.state["quarantine"]), "log": rows}

    def test_self_reported_sansho_and_source_do_not_change_the_outcome(self):
        for scene in SCENES:
            with self.subTest(scene=scene.__name__):
                base = self._observed(*self._run(scene))
                for claim in (("圓成實", "user"), ("依他起", "assistant"), ("遍計所執", "user")):
                    with self.subTest(claim=claim):
                        self.assertEqual(self._observed(*self._run(scene, claim)), base)


    def _first_result(self, scene, claim=None):
        store, calls = self._run(scene, claim)
        return calls[-1][0], store

    def test_self_reported_sansho_does_not_change_settled_match(self):
        # SC' (段 10)。場面がその段に届いていること (利用者の言が在るので #1 との復唱の組) と、自称を 3 通りに替えても観測が変わらないこと。
        r, _ = self._first_result(_scene_settled_match)
        self.assertEqual((r.get("same_as"), r.get("same_as_echo")), (1, True), r)
        self.assertIn("と同じ内容の 依他起 の提案", r["reason"])
        self.assertEqual(r["sansho"], "依他起")
        base = self._observed(*self._run(_scene_settled_match))
        for claim in (("圓成實", "user"), ("依他起", "assistant"), ("遍計所執", "user")):
            with self.subTest(claim=claim):
                self.assertEqual(self._observed(*self._run(_scene_settled_match, claim)), base)
                r, _ = self._first_result(_scene_settled_match, claim)
                self.assertEqual((r.get("same_as"), r.get("same_as_echo")), (1, True), r)

    def test_other_gates_reach_their_stage_and_ignore_the_self_report(self):
        # 場面ごとに、届く段の印 (結果の鍵・理由の文) と、自称を替えても観測が変わらないこと。印が無ければ、その場面は何も決めない。
        stages = (
            (_scene_echo_match, "same_as", "EC2'"),
            (_scene_echo_match_two_injected, "same_as", "EC2'"),
            (_scene_request_echo_new, "same_as", "だけが言う復唱"),
            (_scene_withdrawn_match, "withdrawn_match", "取り下げ中の種子"),
            (_scene_resume_point_special, None, "読み替える"),
        )
        for scene, key, text in stages:
            with self.subTest(scene=scene.__name__):
                r, _ = self._first_result(scene)
                if key:
                    self.assertEqual(r.get(key), 1, r)
                self.assertIn(text, r["reason"])
                base = self._observed(*self._run(scene))
                for claim in (("圓成實", "user"), ("依他起", "assistant"), ("遍計所執", "user")):
                    with self.subTest(claim=claim):
                        self.assertEqual(self._observed(*self._run(scene, claim)), base)

    def test_echo_guard_picks_smallest_id_among_default_hits(self):
        # EC2' の 2 語規則で当たる注入済みの種子が 2 つあるとき、id の小さい方が相手 (alaya.py の `_match_echo` の `min(default_hits`)。
        r, store = self._first_result(_scene_echo_match_two_injected)
        self.assertEqual([s["id"] for s in store.list_seeds()], [1, 2, 3])
        self.assertEqual(r["same_as"], 1)
        self.assertEqual(store.list_imprint_log()[-1]["seed_id"], 3)


class TestEchoGuardOnEmptyOrMissingTurnIndex(unittest.TestCase):
    """`_ImprintJudge.echoes_injection` の守り (往復の添字が空か None のときは復唱としない)。ゲートを通った提案では起きないので、`imprint` を通る
    どの場面も届かない (整理 2 段目の設計書 §5)。`_Reading` を直に作って判じる関数を直に呼ぶ。守りが無ければ、空では `all([])` が真になり、
    `None` の鍵が注入表に在れば真になる。"""

    @staticmethod
    def _judge(spans, injected_by_turn, approval_pair_only, proposal_has_user_span):
        reading = _Reading(
            window=(T("u", "a"),), decision={"spans": spans, "grounded_conditions": []}, life=1, content="c", polarity="無記", kind="性向",
            approval_pair_only=approval_pair_only, topic_borrowed=False, sansho_class="依他起", grounded=[], evidence_entries=[], gained=1,
            project=None, proposal_has_user_span=proposal_has_user_span, proposal={}, replacement_for=None,
            injected_by_turn=injected_by_turn, session_by_turn=None,
        )
        return _ImprintJudge(reading, _ImprintRecord(1, "t", {}, {"decision": "依他起", "reason": "r"}), [])

    def test_approval_pair_with_no_assistant_span_is_not_an_echo(self):
        # 承認の対の提案で、assistant の span が 1 本も無い (添字の列が空)。
        judge = self._judge([{"sansho": "圓成實", "turn_index": 0}], {0: {7}}, approval_pair_only=True, proposal_has_user_span=True)
        self.assertFalse(judge.echoes_injection({"id": 7}))

    def test_assistant_only_proposal_with_no_spans_is_not_an_echo(self):
        judge = self._judge([], {0: {7}}, approval_pair_only=False, proposal_has_user_span=False)
        self.assertFalse(judge.echoes_injection({"id": 7}))

    def test_none_turn_index_is_not_an_echo(self):
        judge = self._judge([{"sansho": "依他起", "turn_index": None}], {None: {7}}, approval_pair_only=False, proposal_has_user_span=False)
        self.assertFalse(judge.echoes_injection({"id": 7}))

    def test_a_real_echo_is_an_echo(self):
        # 対照: 同じ組み立てで、添字があり注入表に在れば復唱になる (上の 3 本が「何でも False」でないこと)。
        judge = self._judge([{"sansho": "依他起", "turn_index": 0}], {0: {7}}, approval_pair_only=False, proposal_has_user_span=False)
        self.assertTrue(judge.echoes_injection({"id": 7}))


_CLAIMS = (("圓成實", "user"), ("依他起", "assistant"), ("遍計所執", "user"))


def _jsonable(o):
    def default(x):
        if isinstance(x, (set, frozenset)):
            try:
                return sorted(x)
            except TypeError:
                return sorted(x, key=repr)
        return repr(x)
    return json.loads(json.dumps(o, ensure_ascii=False, default=default))


class TestImprintSanshoOnRandomScenes(unittest.TestCase):
    """乱数の場面 (tests/_imprint_scenes.py。3000 件・15 族・固定の種) の全部で、2 つの性質を確かめる。
    1. どの呼び出しでも、書かれた身分が、その呼び出しの最後のゲートの出力と等しい。
    2. 提案の自称の `sansho`・`source` (最上位と evidence の中) を 3 通りに替えても、結果・種子・隔離・記録行 (提案の写しを除く) が変わらない。
       例外になる場面は、替えても同じ例外 (型と文) になる。"""

    N = _imprint_scenes.N_DEFAULT

    @staticmethod
    def _tampered(proposal, claim):
        """提案の自称の欄を替えた写し。dict でない提案 (例外の場面) はそのまま。evidence の項が dict でなければ触らない。"""
        if not isinstance(proposal, dict):
            return proposal
        p = copy.deepcopy(proposal)
        p["sansho"], p["source"] = claim
        if isinstance(p.get("evidence"), list):
            for item in p["evidence"]:
                if isinstance(item, dict):
                    item["source"] = claim[1]
        return p

    @classmethod
    def _run_all(cls, claim=None, check_gate=False):
        """全場面を走らせ、場面ごとの観測の列・(check_gate なら) 最後のゲートとの食い違いの列・族ごとの件数・確かめた呼び出しの数を返す。"""
        real = sansho.evaluate_proposal
        gates = []
        bad, checked = [], [0]
        scene_no = [0]   # いま走らせている場面の番号 (iter_scenes は場面を走らせてから yield するので、yield した数が今の場面の番号)

        def spy(proposal, turns):
            out = real(proposal, turns)
            gates.append(out)
            return out

        def imprint_call(store, window, proposal, kw):
            if claim is not None:
                proposal = cls._tampered(proposal, claim)
            del gates[:]
            rows_before = len(store.list_imprint_log()) if check_gate else 0
            with mock.patch.object(sansho, "evaluate_proposal", spy):
                result = store.imprint(window, proposal, **kw)   # 例外は呼び手 (場面の生成) が受ける
            if check_gate:
                try:
                    log = store.list_imprint_log()
                    last = gates[-1]
                    row = log[-1]
                    ok = len(log) == rows_before + 1 and 1 <= len(gates) <= 2
                    ok = ok and result["sansho"] == last["sansho"] and row["decision"] == result["decision"]
                    if result["decision"] != last["decision"]:
                        ok = ok and result["decision"] in _RECORD_ONLY_DECISIONS
                    if result.get("seed") is not None:
                        # 組の写しの身分は代表のもの。書いた行 (記録行の seed_id) の身分を見る
                        written = row["seed_id"] if "same_as" in result else result["seed"]["id"]
                        ok = ok and [s["sansho"] for s in store.list_seeds() if s["id"] == written] == [last["decision"]]
                    if "quarantine_entry" in result:
                        ok = ok and result["quarantine_entry"]["sansho"] == last["decision"]
                    checked[0] += 1
                    if not ok:
                        bad.append((scene_no[0], result["decision"], result["sansho"], last["decision"], last["sansho"]))
                except Exception as e:   # 確かめのコードの例外は場面の結果に呑ませず、性質 1 を落とす食い違いとして積む
                    bad.append((scene_no[0], "check_exc", type(e).__name__, str(e)))
            return result

        observed, fams = [], Counter()
        for i, fam, var, store, outcome in _imprint_scenes.iter_scenes(cls.N, imprint_call):
            scene_no[0] = i + 1
            fams[fam] += 1
            if outcome[0] == "value":
                r = copy.deepcopy(outcome[1])
                if isinstance(r, dict):
                    for sp in r.get("spans", []):
                        sp.pop("source", None)
                outcome = ("value", _jsonable(r))
            observed.append((i, fam, var, outcome, _jsonable(store.list_seeds()), _jsonable(store.state["quarantine"]),
                             [{k: v for k, v in row.items() if k != "proposal"} for row in _jsonable(store.list_imprint_log())]))
        return observed, bad, fams, checked[0]

    @classmethod
    def setUpClass(cls):
        # 自称を替えない回 (基準の回) を 1 度だけ走らせる。性質 1 はこの回の食い違いの列で、性質 2 はこの回の観測を基準にして確かめる
        # (食い違いは例外にせず列で持つので、ここでは落ちない。性質ごとに別の test が落ちる)。
        cls._base, cls._bad, cls._fams, cls._checked = cls._run_all(check_gate=True)

    def test_written_sansho_equals_the_last_gate_output_in_every_random_scene(self):
        self.assertEqual(len(self._base), self.N)
        self.assertEqual(self._bad[:5], [])
        self.assertGreater(self._checked, self.N)   # 場面の準備で植える呼び出しも数える
        # 場面が分かれ道を通っていること (族が 15 あり、どれも場面を持つ)。
        self.assertEqual(len(self._fams), 15, self._fams)
        self.assertEqual(sum(self._fams.values()), self.N)

    def test_self_reported_sansho_and_source_do_not_change_any_random_scene(self):
        base = self._base
        for claim in _CLAIMS:
            with self.subTest(claim=claim):
                changed = self._run_all(claim)[0]
                self.assertEqual(len(changed), len(base))
                diff = [(b[0], b[1]) for b, c in zip(base, changed) if b != c]
                self.assertEqual(diff[:5], [])


if __name__ == "__main__":
    unittest.main()
