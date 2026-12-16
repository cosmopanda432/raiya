"""Issue #23 T2: 台帳の欄 `prior_assistant_text` を読む側 (ゲートの窓の写し・統合の指示文・出所の探索)
(spec docs/superpowers/specs/2026-12-15-ledger-gap-design.md §4.3・§6 S2・S3・S6・§10 T2)。

LLM は呼ばない (`raiya.backend.call_llm` は mock)。テストは自分で作った `tempfile.mkdtemp` だけを消す。
"""
import dataclasses
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

os.environ["RAIYA_CONFIG"] = ""

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import engine, sansho  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from raiya.ledger import GATE_CUT, LedgerTurn, gate_text  # noqa: E402
from tests.test_correct_cli import P, _Case, _seed  # noqa: E402,F401

PRIOR = "検索は方式 B を推奨します。"
COND = ["方式 B"]


def _turn(prior, user="別の話をします", assistant="了解です", ledger_id=1, project="/proj/prior"):
    return LedgerTurn(
        user_text=user, assistant_text=assistant, id=ledger_id, project=project, prior_assistant_text=prior
    )


def _proposal(span, source="assistant", conds=COND):
    return {"content": "c", "conditions": list(conds), "polarity": "無記", "kind": "決定",
            "evidence": [{"source": source, "span": span}]}


class TestPriorGate(unittest.TestCase):
    def test_span_in_prior_grounds_as_etaki(self):
        result = sansho.evaluate_proposal(_proposal(PRIOR), engine._gate_window([_turn(PRIOR)]))
        self.assertEqual(result["decision"], "依他起")
        self.assertEqual(result["spans"][0]["turn_index"], 0)
        bare = sansho.evaluate_proposal(_proposal(PRIOR), engine._gate_window([_turn(None)]))
        self.assertEqual(bare["decision"], "遍計所執")

    def test_user_source_span_in_prior_is_not_enjojitsu(self):
        # S2: 欄は assistant の側にだけ継ぐ。source を user と言っても、欄の字は 圓成實 にならない
        result = sansho.evaluate_proposal(_proposal(PRIOR, source="user"), engine._gate_window([_turn(PRIOR)]))
        self.assertEqual(result["sansho"], "依他起")

    def test_user_text_of_gate_copy_ignores_prior(self):
        with_prior = engine._gate_window([_turn(PRIOR, user="本文 <elided 5 chars> 続き")])[0]
        without = engine._gate_window([_turn(None, user="本文 <elided 5 chars> 続き")])[0]
        self.assertEqual(with_prior.user_text, without.user_text)
        self.assertEqual(with_prior.grounding_text, without.grounding_text)

    def test_gate_copy_shape(self):
        copy = engine._gate_window([_turn(PRIOR)])[0]
        self.assertEqual(copy.assistant_text, PRIOR + GATE_CUT + "了解です")
        self.assertEqual(copy.prior_assistant_text, PRIOR)

    ELIDED_PRIOR = "前半の推奨 <elided 5 chars> 後半の推奨"

    def _check_elided_copy(self, copy):
        # 欄に切り詰めの印が在るとき: 写しの欄と assistant の頭は gate_text(欄)、
        # 印をまたぐ欄の全文の span は接地しない (S6)
        fixed = gate_text(self.ELIDED_PRIOR)
        self.assertNotEqual(fixed, self.ELIDED_PRIOR)
        self.assertEqual(copy.prior_assistant_text, fixed)
        self.assertEqual(copy.assistant_text, fixed + GATE_CUT + gate_text("了解です"))
        result = sansho.evaluate_proposal(_proposal(self.ELIDED_PRIOR, conds=["推奨"]), [copy])
        self.assertEqual(result["decision"], "遍計所執")

    def test_gate_copy_shape_with_elided_prior(self):
        self._check_elided_copy(engine._gate_window([_turn(self.ELIDED_PRIOR)])[0])

    def test_imprint_gate_copy_shape_with_elided_prior(self):
        self._check_elided_copy(engine._imprint_gate_turn(_turn(self.ELIDED_PRIOR)))

    def test_span_cannot_straddle_prior_and_own(self):
        window = engine._gate_window([_turn(PRIOR, assistant="了解です。次へ進みます")])
        tail, head = PRIOR[-4:], "了解です。"[:4]
        # 欄の末尾だけ・assistant の先頭だけなら、それぞれ接地する (継ぎ方が働いている)
        self.assertEqual(sansho.evaluate_proposal(_proposal(tail), window)["decision"], "依他起")
        self.assertEqual(sansho.evaluate_proposal(_proposal(head), window)["decision"], "依他起")
        # 境を跨ぐ span は接地しない (S6)
        straddle = sansho.evaluate_proposal(_proposal(tail + head), window)
        self.assertEqual(straddle["decision"], "遍計所執")

    def test_gate_cut_quote_blanks_prior(self):
        eng = MemoryEngine(state_dir=self._tmp())
        turn = _turn(PRIOR)
        ok, cut = eng.imprint([turn], [_proposal(PRIOR), _proposal(PRIOR, conds=["方式 B", "x￼y"])])
        self.assertEqual(ok["decision"], "依他起")
        self.assertEqual(cut["decision"], "遍計所執")

    def test_blank_window_also_blanks_prior(self):
        # T1 検収からの持ち越し: 本文を空にした窓は欄も空にする
        blank = engine._blank_window([_turn(PRIOR), sansho.Turn(user_text="u", assistant_text="a")])
        self.assertIsNone(blank[0].prior_assistant_text)
        self.assertEqual((blank[0].user_text, blank[0].assistant_text), ("", ""))
        self.assertEqual((blank[1].user_text, blank[1].assistant_text), ("", ""))

    def test_condition_only_in_prior_grounds(self):
        # S2 の「成り立たないこと」: 縁は欄でも接地する。span は user の逐語だけ
        user = "保存先は SQLite にします"
        prior = "候補は Zeta 方式を推奨します。"
        turn = _turn(prior, user=user, assistant="了解です")
        grounded = sansho.evaluate_proposal(_proposal(user, source="user", conds=["Zeta"]), engine._gate_window([turn]))
        self.assertEqual(grounded["decision"], "圓成實")
        bare = sansho.evaluate_proposal(
            _proposal(user, source="user", conds=["Zeta"]), engine._gate_window([dataclasses.replace(turn, prior_assistant_text=None)])
        )
        self.assertEqual(bare["decision"], "reject")

    def test_gate_copy_without_prior_is_unchanged(self):
        # S3: 欄の無い往復の写しは今の式と等しい (欄 None・空白だけ・plain 属性なしの往復も)
        window = [
            LedgerTurn(user_text="u1 <elided 3 chars> x", assistant_text="a1 <elided 4 chars> y", id=1, project="/p"),
            LedgerTurn(user_text="u2 貼り付け込み", assistant_text="a2", id=2, grounding_text="u2", prior_assistant_text=None),
            LedgerTurn(user_text="u3", assistant_text="a3", id=3, prior_assistant_text="   "),
        ]
        expected = [
            dataclasses.replace(t, user_text=gate_text(engine._grounding(t)), assistant_text=gate_text(t.assistant_text))
            for t in window
        ]
        self.assertEqual(engine._gate_window(window), expected)

    def test_imprint_gate_turn_strips_private_in_prior(self):
        turn = _turn("前<private>秘</private>後", assistant="了解 <private>機密</private>です")
        copy = engine._imprint_gate_turn(turn)
        self.assertEqual(copy.prior_assistant_text, "前後")
        self.assertEqual(copy.assistant_text, "前後" + GATE_CUT + "了解 です")
        self.assertNotIn("秘", copy.assistant_text + copy.prior_assistant_text)

    def test_imprint_gate_turn_private_only_prior_is_dropped(self):
        copy = engine._imprint_gate_turn(_turn("<private>秘</private>"))
        self.assertIsNone(copy.prior_assistant_text)
        self.assertEqual(copy.assistant_text, "了解です")

    def test_imprint_gate_turn_without_prior_is_unchanged(self):
        plain = sansho.Turn(user_text="u <elided 2 chars> v", assistant_text="a")
        copy = engine._imprint_gate_turn(plain)
        self.assertEqual((copy.user_text, copy.assistant_text), (gate_text("u <elided 2 chars> v"), "a"))
        none_prior = engine._imprint_gate_turn(_turn(None))
        self.assertEqual(none_prior.assistant_text, "了解です")
        self.assertIsNone(none_prior.prior_assistant_text)

    def test_imprint_gate_turn_whitespace_after_private_is_dropped(self):
        # private を除くと空白だけになる欄は付けない (継ぎ目も足さない)
        # strip_private は除いたあと前後の空白も落とすので、空白だけが残る場合を差し替えで作る
        with mock.patch.object(engine, "strip_private", side_effect=lambda t: "  " if "<private>" in t else t) as sp:
            copy = engine._imprint_gate_turn(_turn("<private>秘</private>  "))
            bare = engine._imprint_gate_turn(_turn(None))
        self.assertTrue(any("<private>" in c.args[0] for c in sp.call_args_list))
        self.assertIsNone(copy.prior_assistant_text)
        self.assertEqual(copy.assistant_text, bare.assistant_text)
        self.assertNotIn(GATE_CUT, copy.assistant_text)

    def test_prior_of_non_str_is_empty(self):
        self.assertEqual(engine._prior_of(_turn(123)), "")
        self.assertEqual(engine._prior_of(_turn(["a"])), "")

    def _tmp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d


class TestReplaceSeedSeesPrior(_Case):
    def test_replace_seed_window_sees_prior(self):
        eng = self.engine()
        prior = "設計書の置き場は docs/zzz に移す案を推奨します。"
        rec = eng.record_turn("では進めてください", "了解", session_id="s", project=P, prior_assistant_text=prior)
        out = eng.replace_seed(
            2, "太郎", "古い", [], ["古い引用"],
            {"content": "設計書は docs/zzz に移す", "conditions": ["docs/zzz"], "kind": "所在", "spans": [prior]},
            window_ledger_ids=[rec["ledger_id"]],
        )
        self.assertTrue(out["replacement"]["is_new"])
        self.assertEqual(self.load_seeds()[out["replacement"]["seed_id"]]["sansho"], "依他起")


def _prompt_view():
    return {
        "related": [{"id": 3, "kind": "所在", "sansho": "圓成實", "content": "設計書は docs にある", "conditions": ["docs"]}],
        "related_total": 1, "groups": [], "groups_total": 0,
    }


# 実装の前 (772805c) の `_build_consolidate_prompt` の出力。定数 3 つ (KIND_GUIDE・SCOPE_GUIDE・KIND_JSON_FIELD) だけ
# 印に置き換えて写した。それ以外の字は 772805c の出力のまま。
_BEFORE_TEMPLATE = (
    '以下は最近の会話の台帳 (往復ごと) と、既に記憶している記録のうちこの台帳の語に触れたもの・記録の群の見出しです。\n'
    '台帳から、コーディングの続きで忘れて困るものを記録として 0〜5個抽出してください。@@KIND_GUIDE@@\n'
    '@@SCOPE_GUIDE@@\n'
    '【既存の記録: この台帳の語に触れたもの】\n'
    '#3 [所在] [圓成實] 設計書は docs にある | 縁: docs\n'
    '\n'
    '【既存の記録の群 (見出し)】\n'
    '(無し)\n'
    '\n'
    '【台帳】\n'
    '--- 往復 1 (project: /p/a) ---\n'
    'ユーザー: 検索は方式 B にします\n'
    'アシスタント: 了解です。実装します\n'
    '\n'
    '--- 往復 2 (project: (無し)) ---\n'
    'ユーザー: 次は docs を直して\n'
    'アシスタント: 直しました\n'
    '\n'
    '次のJSON配列形式のみを出力してください(説明文やコードフェンスは不要です):\n'
    '[{@@KIND_JSON_FIELD@@"action": "new または reinforce または supersede", "target_id": 既存記録の番号または null, "content": "一文で記録を要約", "conditions": ["話題語1", "話題語2"], "polarity": "善または不善または無記", "evidence": [{"source": "user または assistant", "span": "台帳からの逐語引用"}]}]\n'
    '規則:\n'
    '- evidence.span は台帳のユーザー発言・アシスタント発言から一言一句そのまま引用してください(要約や言い換えは不可)。裏付けが無い記録は出力しないでください。ユーザー発言からの引用を優先してください。\n'
    '- ユーザー発言だけで記録の内容が裏付けられるときは、アシスタントの言い直し(同じ内容の復唱・要約)を evidence に加えないでください。アシスタント発言の引用は、ユーザー発言に無い内容を裏付けるときだけにしてください。\n'
    '- conditions(縁)は台帳のユーザー発言・アシスタント発言に逐語で現れる語を 1〜3 個(縁が本文に無ければその記録は出さない)。縁には主題語 (対象の固有名・ファイル名・機能名) を選び、「方針」「作業」のような一般語は避けてください。\n'
    '- 既存の記録が再確認されたら action を reinforce にし target_id を付けてください。既存の記録が古くなった・矛盾したら action を supersede にし target_id と置き換える内容を書いてください。それ以外は new です。\n'
    '- target_id は上に # で示した記録の番号だけです (群の代表の番号を含む)。群そのものは target にできません。\n'
    '- 身分(圓成實・依他起・遍計所執)はこちらで判定するため出力しないでください。\n'
    '- 記録が無ければ空配列 [] を返してください。'
)


class TestPriorPrompt(unittest.TestCase):
    def test_prompt_without_prior_is_byte_identical(self):
        window = [
            LedgerTurn(user_text="検索は方式 B にします", assistant_text="了解です。実装します", id=1, project="/p/a"),
            LedgerTurn(user_text="次は docs を直して", assistant_text="直しました", id=2, prior_assistant_text=None),
        ]
        expected = (
            _BEFORE_TEMPLATE.replace("@@KIND_GUIDE@@", engine.KIND_GUIDE)
            .replace("@@SCOPE_GUIDE@@", engine.SCOPE_GUIDE)
            .replace("@@KIND_JSON_FIELD@@", engine.KIND_JSON_FIELD)
        )
        self.assertEqual(engine._build_consolidate_prompt(window, _prompt_view()), expected)

    def test_prompt_shows_prior_line_and_rule_once(self):
        window = [
            LedgerTurn(user_text="u1", assistant_text="a1", id=1),
            LedgerTurn(user_text="u2", assistant_text="a2", id=2, prior_assistant_text=PRIOR),
            LedgerTurn(user_text="u3", assistant_text="a3", id=3),
        ]
        prompt = engine._build_consolidate_prompt(window, _prompt_view())
        lines = prompt.split("\n")
        prior_lines = [i for i, line in enumerate(lines) if line.startswith(engine.PRIOR_ASSISTANT_LABEL + ": ")]
        self.assertEqual(len(prior_lines), 1)
        self.assertEqual(lines[prior_lines[0]], "直前のアシスタント: " + PRIOR)
        self.assertEqual(lines[prior_lines[0] - 1], "--- 往復 2 (project: (無し)) ---")
        self.assertEqual(lines[prior_lines[0] + 1], "ユーザー: u2")
        self.assertEqual(prompt.count(engine.PRIOR_ASSISTANT_RULE), 1)
        self.assertIn("規則:\n" + engine.PRIOR_ASSISTANT_RULE + "- evidence.span は", prompt)

    def test_prompt_constants(self):
        self.assertEqual(engine.PRIOR_ASSISTANT_LABEL, "直前のアシスタント")
        self.assertEqual(
            engine.PRIOR_ASSISTANT_RULE,
            "- 「直前のアシスタント」は、その往復のユーザー発言の前にアシスタントが出した発言です"
            " (ユーザーはそれに答えています)。引用するときの source は assistant です。"
            "ユーザー発言として引用しないでください。\n",
        )

    def test_prompt_prior_is_truncated(self):
        prior = "あ" * 1500 + "い" * 1500
        prompt = engine._build_consolidate_prompt(
            [LedgerTurn(user_text="u", assistant_text="a", id=1, prior_assistant_text=prior)], _prompt_view()
        )
        line = [x for x in prompt.split("\n") if x.startswith("直前のアシスタント: ")]
        self.assertEqual(len(line), 1)
        self.assertEqual(prompt.count("<elided 1000 chars>"), 1)
        self.assertIn("あ" * 1000, prompt)
        self.assertNotIn("あ" * 1001, prompt)

    def test_view_texts_include_prior(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        eng = MemoryEngine(state_dir=tmp)
        eng.imprint(
            [sansho.Turn(user_text="保存先は ~/Zeta にある", assistant_text="")],
            [{"content": "保存先は ~/Zeta", "conditions": ["Zeta"], "polarity": "無記", "kind": "所在",
              "evidence": [{"source": "user", "span": "保存先は ~/Zeta にある"}]}],
            project="/proj/prior",
        )
        seed = eng.alaya.list_seeds()[0]
        eng.record_turn("では進めてください", "了解です", session_id="s", project="/proj/prior",
                        prior_assistant_text="保存先は Zeta 方式を推奨します。")
        with mock.patch("raiya.backend.call_llm", return_value="[]") as call:
            eng.consolidate()
        self.assertIn("#{} [所在] [圓成實] 保存先は ~/Zeta".format(seed["id"]), call.call_args.args[0])

    def test_view_texts_prior_elided_middle_not_selected(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        eng = MemoryEngine(state_dir=tmp)
        for word in ("Headword", "Midword"):
            eng.imprint(
                [sansho.Turn(user_text="保存先は ~/{} にある".format(word), assistant_text="")],
                [{"content": "保存先は ~/{}".format(word), "conditions": [word], "polarity": "無記",
                  "kind": "所在",
                  "evidence": [{"source": "user", "span": "保存先は ~/{} にある".format(word)}]}],
                project="/proj/prior",
            )
        ids = {}
        for s in eng.alaya.list_seeds():
            for word in ("Headword", "Midword"):
                if word in s["content"]:
                    ids[word] = s["id"]
        self.assertEqual(sorted(ids), ["Headword", "Midword"])
        n = engine.CONSOLIDATE_TURN_CHARS * 2
        eng.record_turn("では進めてください", "了解です", session_id="s", project="/proj/prior",
                        prior_assistant_text="Headword " + "あ" * n + " Midword " + "い" * n)
        with mock.patch("raiya.backend.call_llm", return_value="[]") as call:
            eng.consolidate()
        prompt = call.call_args.args[0]
        self.assertIn("#{} [所在]".format(ids["Headword"]), prompt)
        self.assertNotIn("#{} [所在]".format(ids["Midword"]), prompt)


class TestPriorProvenance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.eng = MemoryEngine(state_dir=self.tmp)

    def _plant(self, assistant, span):
        rec = self.eng.record_turn("では進めてください", assistant, session_id="s", project="/proj/prior",
                                   prior_assistant_text=PRIOR)
        window = engine._gate_window(self.eng.ledger.turns_by_ids([rec["ledger_id"]]))
        result = self.eng.imprint(window, [_proposal(span)])[0]
        self.assertEqual(result["decision"], "依他起")
        return result["seed"]["id"]

    def test_provenance_finds_span_in_prior(self):
        sid = self._plant("了解です", PRIOR)
        ev = self.eng.seed_provenance(sid)["evidences"][0]
        self.assertEqual(ev["body_field"], "prior_assistant_text")
        self.assertTrue(ev["found"])
        self.assertEqual(ev["excerpt"]["span"], sansho._n(PRIOR))
        self.assertIsNone(ev["problem"])

    def test_provenance_prefers_assistant_text_when_span_is_in_both(self):
        sid = self._plant("前の案どおり、" + PRIOR, PRIOR)
        ev = self.eng.seed_provenance(sid)["evidences"][0]
        self.assertEqual(ev["body_field"], "assistant_text")
        self.assertTrue(ev["found"])

    def test_provenance_span_in_neither_stays_assistant_text_and_not_found(self):
        rec = self.eng.record_turn("では進めてください", "了解です", session_id="s", prior_assistant_text=PRIOR)
        rows = self.eng.ledger.rows_by_ids([rec["ledger_id"]])
        ev = engine._provenance_evidence(
            {"source": "assistant", "span": "どこにも無い字", "ledger_id": rec["ledger_id"]}, rows
        )
        self.assertEqual(ev["body_field"], "assistant_text")
        self.assertFalse(ev["found"])

    def test_provenance_user_source_never_reads_prior(self):
        rec = self.eng.record_turn("では進めてください", "了解", session_id="s", prior_assistant_text=PRIOR)
        rows = self.eng.ledger.rows_by_ids([rec["ledger_id"]])
        ev = engine._provenance_evidence({"source": "user", "span": PRIOR, "ledger_id": rec["ledger_id"]}, rows)
        self.assertEqual(ev["body_field"], "grounding_text")
        self.assertFalse(ev["found"])

    def test_provenance_non_str_prior_is_ignored(self):
        rows = {1: {"session_id": "s", "project": "/p", "ts": 0, "assistant_text": "了解です",
                    "prior_assistant_text": ["a"]}}
        ev = engine._provenance_evidence({"source": "assistant", "span": "どこにも無い字", "ledger_id": 1}, rows)
        self.assertEqual(ev["body_field"], "assistant_text")
        self.assertIs(ev["found"], False)


class TestGateCopyBodyElidedWithPrior(unittest.TestCase):
    """欄が在るとき、写しの本文 (assistant の側) の切り詰めの印も gate_text で GATE_CUT になる (S6)。"""

    BODY = "本文の前半 <elided 5 chars> 後半"

    def _check(self, copy):
        self.assertNotEqual(gate_text(self.BODY), self.BODY)
        self.assertEqual(copy.assistant_text, gate_text(PRIOR) + GATE_CUT + gate_text(self.BODY))
        whole = sansho.evaluate_proposal(_proposal(self.BODY, conds=["前半"]), [copy])
        self.assertEqual(whole["decision"], "遍計所執")
        # 対照: 印をまたがない span は接地する (倒れる理由は span が印をまたぐこと)
        part = sansho.evaluate_proposal(_proposal("本文の前半", conds=["前半"]), [copy])
        self.assertEqual(part["decision"], "依他起")

    def test_gate_copy_body_elided_with_prior(self):
        self._check(engine._gate_window([_turn(PRIOR, assistant=self.BODY)])[0])

    def test_imprint_gate_copy_body_elided_with_prior(self):
        self._check(engine._imprint_gate_turn(_turn(PRIOR, assistant=self.BODY)))


class TestApprovalSplitRule(unittest.TestCase):
    """Issue #22 R8 (spec 2026-12-15-statement-unit-design §「R8 の設計」): 窓に承認の往復 (`alaya._approval_row(user_text, [])` が真) が
    1 つ以上在るときだけ、統合の指示文の「規則:」に `APPROVAL_SPLIT_RULE` を 1 項足す。欄の規則 (`PRIOR_ASSISTANT_RULE`) の次。
    承認の無い窓の指示文は 1 字も変わらない (上の `test_prompt_without_prior_is_byte_identical` が固定)。"""

    SPLIT = (
        "- ユーザーの 1 つの承認が複数の裁定をまとめて採ったときは、裁定を 1 つずつ別々の 決定 として書いてください。"
        "上の既存の記録の値を替える裁定があれば、それを最優先で選び、action を supersede にし target_id を付けてください。"
        "「N 問とも推奨どおり」のように、採った中身を書かない 決定 は出力しないでください。\n"
    )

    @staticmethod
    def _expected_without_rule(second_user):
        """772805c の出力の写し (_BEFORE_TEMPLATE) の 2 往復目のユーザー発言だけ替えたもの。"""
        return (
            _BEFORE_TEMPLATE.replace("ユーザー: 次は docs を直して", "ユーザー: " + second_user)
            .replace("@@KIND_GUIDE@@", engine.KIND_GUIDE)
            .replace("@@SCOPE_GUIDE@@", engine.SCOPE_GUIDE)
            .replace("@@KIND_JSON_FIELD@@", engine.KIND_JSON_FIELD)
        )

    def _window(self, second_user):
        return [
            LedgerTurn(user_text="検索は方式 B にします", assistant_text="了解です。実装します", id=1, project="/p/a"),
            LedgerTurn(user_text=second_user, assistant_text="直しました", id=2, prior_assistant_text=None),
        ]

    def test_constant(self):
        self.assertEqual(engine.APPROVAL_SPLIT_RULE, self.SPLIT)

    def test_rule_shown_once_when_window_has_approval(self):
        prompt = engine._build_consolidate_prompt(self._window("推奨でGO"), _prompt_view())
        self.assertEqual(prompt.count(engine.APPROVAL_SPLIT_RULE), 1)
        self.assertIn("規則:\n" + engine.APPROVAL_SPLIT_RULE + "- evidence.span は", prompt)

    def test_rule_is_the_only_difference(self):
        for user in ("推奨でGO", "推奨でOK", "GO"):
            with self.subTest(user=user):
                expected = self._expected_without_rule(user).replace(
                    "規則:\n", "規則:\n" + self.SPLIT, 1)
                self.assertEqual(engine._build_consolidate_prompt(self._window(user), _prompt_view()), expected)
                self.assertEqual(
                    engine._build_consolidate_prompt(self._window(user), _prompt_view()).replace(self.SPLIT, "", 1),
                    self._expected_without_rule(user))

    def test_rule_absent_when_no_approval(self):
        for user in ("次は docs を直して", "ok", "どっちでもok", "推奨でgook"):
            with self.subTest(user=user):
                prompt = engine._build_consolidate_prompt(self._window(user), _prompt_view())
                self.assertNotIn(engine.APPROVAL_SPLIT_RULE, prompt)
                self.assertEqual(prompt, self._expected_without_rule(user))

    def test_rule_after_prior_rule(self):
        window = self._window("推奨でOK")
        window[0] = dataclasses.replace(window[0], prior_assistant_text=PRIOR)
        prompt = engine._build_consolidate_prompt(window, _prompt_view())
        self.assertEqual(prompt.count(engine.PRIOR_ASSISTANT_RULE), 1)
        self.assertEqual(prompt.count(engine.APPROVAL_SPLIT_RULE), 1)
        self.assertIn(
            "規則:\n" + engine.PRIOR_ASSISTANT_RULE + engine.APPROVAL_SPLIT_RULE + "- evidence.span は", prompt)

    def test_approval_in_later_turn_of_window_counts(self):
        window = self._window("次は docs を直して") + [
            LedgerTurn(user_text="推奨どおりok", assistant_text="a", id=3, prior_assistant_text=None)]
        prompt = engine._build_consolidate_prompt(window, _prompt_view())
        self.assertEqual(prompt.count(engine.APPROVAL_SPLIT_RULE), 1)

    def test_rule_shown_for_approval_with_other_sentence(self):
        # 承認の文 + 別の文の往復: `_approval_row` は真、`_is_approval_text` (往復全体) は偽
        prompt = engine._build_consolidate_prompt(self._window("推奨どおり。次は docs を直して"), _prompt_view())
        self.assertEqual(prompt.count(engine.APPROVAL_SPLIT_RULE), 1)

    def test_rule_shown_when_residual_has_ascii(self):
        # 縁を渡すと偽になる形 (残りの文「xを直して」が縁 x を含む)。縁は渡さない
        prompt = engine._build_consolidate_prompt(self._window("推奨でGO。xを直して"), _prompt_view())
        self.assertEqual(prompt.count(engine.APPROVAL_SPLIT_RULE), 1)

    def test_approval_in_first_turn_only(self):
        window = [
            LedgerTurn(user_text="推奨でGO", assistant_text="a", id=1),
            LedgerTurn(user_text="次は docs を直して", assistant_text="b", id=2),
            LedgerTurn(user_text="検索は方式 B にします", assistant_text="c", id=3),
        ]
        prompt = engine._build_consolidate_prompt(window, _prompt_view())
        self.assertEqual(prompt.count(engine.APPROVAL_SPLIT_RULE), 1)

    def test_non_str_user_text_does_not_raise(self):
        window = self._window("次は docs を直して")
        window[1] = dataclasses.replace(window[1], user_text=None)
        prompt = engine._build_consolidate_prompt(window, _prompt_view())
        self.assertNotIn(engine.APPROVAL_SPLIT_RULE, prompt)
        window.append(LedgerTurn(user_text="推奨でGO", assistant_text="a", id=3))
        prompt = engine._build_consolidate_prompt(window, _prompt_view())
        self.assertEqual(prompt.count(engine.APPROVAL_SPLIT_RULE), 1)


if __name__ == "__main__":
    unittest.main()
