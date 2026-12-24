"""承認の対 (T1)・描画 (T3)・③ の関わり (spec 2026-12-23-index-relevance-design で T4 の例外は消した)
(spec docs/superpowers/specs/2026-11-27-ratified-decision-design.md §3.3〜§3.5・§5)。

LLM は呼ばない。テストは自分で作った `tempfile.mkdtemp` だけを作り、それだけを消す。
"""
import copy
import random
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

os.environ["RAIYA_CONFIG"] = ""

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import alaya, markers, sansho  # noqa: E402
from raiya.alaya import APPROVAL_PAIR_NOTE  # noqa: E402
from raiya import manas  # noqa: E402
from raiya import engine  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from tests._same_as import assert_echo_group  # noqa: E402
from raiya.ledger import GATE_CUT, LedgerTurn, gate_text  # noqa: E402
from tests._state_fixture import alaya_store_at  # noqa: E402
from tests.test_index_reach import _naive, _rand_text  # noqa: E402

PROJ = "/proj/approval"
COND = ["SQLite", "案3"]
RECOMMEND = "推奨: 案3 で SQLite を使う。"


def _turn(user, assistant="", ledger_id=0):
    return LedgerTurn(user_text=user, assistant_text=assistant, id=ledger_id, project=PROJ)


def _proposal(evidence, conds=COND, kind="決定", content="案3 で SQLite を使う", **kw):
    p = {
        "content": content, "conditions": list(conds), "polarity": "無記", "kind": kind,
        "evidence": [{"source": s, "span": sp} for s, sp in evidence],
    }
    p.update(kw)
    return p


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)
        self.store = self._store()

    def _store(self):
        d = tempfile.mkdtemp(dir=self.tmpdir)
        store = alaya_store_at(os.path.join(d, "alaya.json"), os.path.join(d, "imprint_log.json"))
        store.begin_new_life()
        return store

    def prev_window(self, go="推奨でGO", rec=RECOMMEND):
        return [_turn("どうしますか", rec, 1), _turn(go, "了解です", 2)]

    def prev_evidence(self, go="推奨でGO", rec=RECOMMEND):
        return [("assistant", rec), ("user", go)]


class TestApprovalPair(_Base):
    def test_prev_row_pair_plants_decision(self):
        r = self.store.imprint(self.prev_window(), _proposal(self.prev_evidence()))
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(r["seed"]["sansho"], "依他起")
        self.assertEqual(r["seed"]["strength"], 2)
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_same_row_restatement_pair_strength_one(self):
        window = [_turn("どうしますか", RECOMMEND, 1), _turn("GO", "案3 の SQLite で実装しました", 2)]
        r = self.store.imprint(window, _proposal([("assistant", "案3 の SQLite で実装しました"), ("user", "GO")]))
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(r["seed"]["strength"], 1)

    def test_same_row_new_statement_is_not_pair(self):
        window = [_turn("どうしますか", RECOMMEND, 1), _turn("GO", "次は Redis を推奨します", 2)]
        r = self.store.imprint(
            window, _proposal([("assistant", "次は Redis を推奨します"), ("user", "GO")], conds=["Redis"], content="Redis を使う"))
        self.assertEqual(r["kind"], "性向")

    def test_later_go_preferred_over_earlier(self):
        window = [_turn("GO", RECOMMEND, 1), _turn("GO", "", 2)]
        r = self.store.imprint(window, _proposal([("assistant", RECOMMEND), ("user", "GO")]))
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(r["seed"]["strength"], 2)
        user_ev = [e for e in r["seed"]["evidences"] if e["source"] == "user"]
        self.assertEqual([e["ledger_id"] for e in user_ev], [2])

    def test_approval_span_repointed_to_pair_row(self):
        window = [_turn("GO", "別件の話です", 1), _turn("何を決めますか", RECOMMEND, 2), _turn("GO", "", 3)]
        r = self.store.imprint(window, _proposal([("assistant", RECOMMEND), ("user", "GO")]))
        self.assertEqual(r["kind"], "決定")
        user_ev = [e for e in r["seed"]["evidences"] if e["source"] == "user"]
        self.assertEqual([e["ledger_id"] for e in user_ev], [3])
        self.assertEqual(r["seed"]["strength"], 2)
        self.assertEqual(r["spans"][1]["turn_index"], 2)

    def test_no_approval_span_cited_stays_disposition(self):
        r = self.store.imprint(self.prev_window(), _proposal([("assistant", RECOMMEND)]))
        self.assertEqual(r["kind"], "性向")

    def test_long_turn_is_not_approval(self):
        go = "GO。ただし後で案3を詳しく検討して結果を共有してください"
        self.assertGreater(len(go), 25)
        r = self.store.imprint(self.prev_window(go=go), _proposal([("assistant", RECOMMEND), ("user", "GO")]))
        self.assertEqual(r["kind"], "性向")

    def test_question_only_turn_is_not_approval(self):
        r = self.store.imprint(self.prev_window(go="GO でいい？"), _proposal([("assistant", RECOMMEND), ("user", "GO")]))
        self.assertEqual(r["kind"], "性向")

    def test_correction_turn_is_not_approval(self):
        go = "GO ただしやめてください"
        r = self.store.imprint(self.prev_window(go=go), _proposal([("assistant", RECOMMEND), ("user", go)]))
        self.assertEqual(r["kind"], "性向")

    def test_english_go_phrase_is_not_approval(self):
        for go in ("no go", "go back"):
            store = self._store()
            r = store.imprint(self.prev_window(go=go), _proposal([("assistant", RECOMMEND), ("user", go)]))
            self.assertEqual(r["kind"], "性向", go)

    def test_ascii_word_with_go_is_not_approval(self):
        r = self.store.imprint(
            self.prev_window(go="shipper GO"), _proposal([("assistant", RECOMMEND), ("user", "shipper GO")]))
        self.assertEqual(r["kind"], "性向")

    def test_other_session_next_turn_is_not_pair(self):
        # X2b/X1 が先に拒むので、ここは「座の違う承認が 決定 にならない」ことの全体の確認だけ。
        # `_approval_pair` の座の条件そのものは test_approval_pair_seat_condition_directly と test_other_session_between_is_not_pair が固定する。
        r = self.store.imprint(
            self.prev_window(), _proposal(self.prev_evidence()), session_by_turn=["s", "t"])
        self.assertNotEqual(r.get("kind"), "決定")
        self.assertEqual([s for s in self.store.list_seeds() if s.get("kind") == "決定"], [])

    def test_other_session_between_is_not_pair(self):
        # 座 t の GO が間に挟まっても、座 s の次の往復 (承認でない) とは対にならない
        window = [_turn("どうしますか", RECOMMEND, 1), _turn("GO", "", 2), _turn("別件です", "", 3), _turn("GO", "", 4)]
        r = self.store.imprint(
            window, _proposal(self.prev_evidence(go="GO")), session_by_turn=["s", "t", "s", "s"])
        self.assertNotEqual(r.get("kind"), "決定")

    # 2b (同じ往復の assistant の言い直し + すぐ前の往復に縁) の「前の往復」は、同じ座の往復から取る (座が交互に並ぶ窓)。
    RESTATE = "案3 の SQLite で実装しました"

    def _restate_window(self, same_seat_assistant, other_seat_assistant):
        return [
            _turn("どうしますか", same_seat_assistant, 1),
            _turn("別件です", other_seat_assistant, 2),
            _turn("GO", self.RESTATE, 3),
        ]

    def test_restatement_pair_takes_previous_turn_from_same_seat(self):
        # 同じ座 s の前の往復に縁が在り、間の座 t の行に縁が無い → 対が立つ
        window = self._restate_window(RECOMMEND, "別件の話です")
        r = self.store.imprint(
            window, _proposal([("assistant", self.RESTATE), ("user", "GO")]), session_by_turn=["s", "t", "s"])
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])
        self.assertEqual(r["seed"]["strength"], 1)

    def test_restatement_pair_ignores_other_seat_previous_row(self):
        # 同じ座 s の前の往復に縁が無く、間の座 t の行に縁が在る → 対は立たない
        window = self._restate_window("別件の話です", RECOMMEND)
        r = self.store.imprint(
            window, _proposal([("assistant", self.RESTATE), ("user", "GO")]), session_by_turn=["s", "t", "s"])
        self.assertEqual(r["kind"], "性向")
        self.assertNotIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_assistant_span_with_condition_only_in_question_is_pair(self):
        # 題の規則 (spec 2026-12-16-topic-rule-design §2): 縁が引用の問いの文にだけ在っても、引用した文に在る題として数える (旧: 性向)
        window = [_turn("どうしますか", "案3でよいですか？", 1), _turn("GO", "", 2)]
        r = self.store.imprint(window, _proposal([("assistant", "案3でよいですか？"), ("user", "GO")], conds=["案3"]))
        self.assertEqual(r["kind"], "決定")

    def test_declared_disposition_not_promoted_by_pair(self):
        r = self.store.imprint(self.prev_window(), _proposal(self.prev_evidence(), kind="性向"))
        self.assertEqual(r["kind"], "性向")

    def test_pair_decision_threshold_stays_two(self):
        window = [_turn("どうしますか", RECOMMEND, 1), _turn("GO", "案3 の SQLite で実装しました", 2)]
        r = self.store.imprint(window, _proposal([("assistant", "案3 の SQLite で実装しました"), ("user", "GO")]))
        self.assertEqual(r["seed"]["strength"], 1)
        fired = self.store.germinate("SQLite と案3 の件", project=PROJ)
        self.assertEqual(fired, [])

    def test_pair_decision_cannot_cross_supersede(self):
        span = "案3 で SQLite にした。"
        z = self.store.imprint([_turn(span, "", 1)], _proposal([("user", span)], content="既に決めた案3"))["seed"]
        self.assertEqual((z["kind"], z["sansho"]), ("決定", "圓成實"))
        r = self.store.imprint(
            self.prev_window(), _proposal(self.prev_evidence(), content="案3 を採る SQLite", action="supersede", target_id=z["id"]))
        self.assertEqual(r["kind"], "決定")
        self.assertTrue(r["is_new"])
        self.assertFalse(r.get("superseded"))
        self.assertIsNone(self.store.get_by_ids([z["id"]])[0]["superseded_by"])

    def _plant_injected(self):
        span = "案3 で SQLite にした。"
        return self.store.imprint([_turn(span, "", 1)], _proposal([("user", span)], content="既に決めた案3"))["seed"]

    def test_ec2_applies_to_pair_decision(self):
        x = self._plant_injected()
        before = len(self.store.list_seeds())
        r = self.store.imprint(
            self.prev_window(), _proposal(self.prev_evidence(), content="既に決めた案3 で行く"), injected_by_turn={0: {x["id"]}})
        self.assertEqual(r["kind"], "決定")
        # 承認の対は利用者の言が在るので復唱の組になり、強さは足さない (spec 2026-12-23-one-saying-one-seed-impl §3 の 2)
        assert_echo_group(self, self.store, r, x["id"], x["strength"])
        self.assertIn("EC2'", r["reason"])
        self.assertEqual(len(alaya.current_seeds(self.store.list_seeds())), before)

    def test_r_blocks_reinforce_by_pair_on_injected_seed(self):
        y = self.store.imprint(self.prev_window(), _proposal(self.prev_evidence()))["seed"]
        self.assertEqual(y["kind"], "決定")
        window = [_turn("続き", RECOMMEND, 10), _turn("GO", "", 11)]
        r = self.store.imprint(
            window, _proposal([("assistant", RECOMMEND), ("user", "GO")], action="reinforce", target_id=y["id"]),
            injected_by_turn={0: {y["id"]}})
        assert_echo_group(self, self.store, r, y["id"], y["strength"])
        self.assertIn("R: ", r["reason"])

    def test_reinforce_by_pair_on_uninjected_seed_still_strengthens(self):
        y = self.store.imprint(self.prev_window(), _proposal(self.prev_evidence()))["seed"]
        window = [_turn("続き", RECOMMEND, 10), _turn("GO", "", 11)]
        r = self.store.imprint(
            window, _proposal([("assistant", RECOMMEND), ("user", "GO")], action="reinforce", target_id=y["id"]),
            injected_by_turn={0: set()})
        self.assertTrue(r.get("reinforced"))
        self.assertEqual(r["same_as"], y["id"], r["reason"])
        self.assertNotIn("same_as_echo", r)
        self.assertGreater(r["seed"]["strength"], y["strength"])

    def test_plant_precheck_agrees_with_imprint_on_repointed_project(self):
        # 窓の最初の GO は project A、対の往復 (推奨 + GO) は project B。imprint は承認の span を対の往復へ付け替えてから project を判定するので、
        # precheck も同じ付け替えをしないと「project 跨ぎ」で拒んで食い違う。
        def row(user, assistant, ledger_id, project):
            return LedgerTurn(user_text=user, assistant_text=assistant, id=ledger_id, project=project)

        window = [row("GO", "別件の話です", 1, "/proj/A"), row("どうしますか", RECOMMEND, 2, "/proj/B"), row("GO", "", 3, "/proj/B")]
        proposal = _proposal([("assistant", RECOMMEND), ("user", "GO")])
        r = self.store.imprint(window, proposal, replacement_for=99)
        self.assertTrue(r["is_new"])
        self.assertEqual(r["seed"]["project"], "/proj/B")
        self.assertIsNone(alaya.plant_precheck(window, proposal))

    def test_plant_precheck_agrees_with_imprint_when_not_pair(self):
        window = self.prev_window(go="shipper GO")
        proposal = _proposal(self.prev_evidence(go="shipper GO"))
        r = self._store().imprint(window, proposal, replacement_for=99)
        self.assertEqual(r["kind"], "性向")
        self.assertEqual(alaya.plant_precheck(window, proposal) is None, bool(r["is_new"]))

    def test_approval_markers_role(self):
        self.assertEqual(markers.union("approval"), ("推奨で", "推奨どおり", "go"))
        self.assertEqual(markers.MARKERS["ja"]["approval"], ("推奨で", "推奨どおり"))
        self.assertEqual(markers.MARKERS["en"]["approval"], ("go",))

    def test_fullwidth_go_counts_as_approval(self):
        r = self.store.imprint(self.prev_window(go="ＧＯ"), _proposal(self.prev_evidence(go="ＧＯ")))
        self.assertEqual(r["kind"], "決定")

    def test_japanese_scope_words_with_go_count(self):
        go = "実装GO"
        r = self.store.imprint(self.prev_window(go=go), _proposal(self.prev_evidence(go=go)))
        self.assertEqual(r["kind"], "決定")

    def test_go_language_short_turn_counts(self):
        # 既知の限界: 推奨の直後の「Goで書いて」は承認として当たる
        go = "Goで書いて"
        r = self.store.imprint(self.prev_window(go=go), _proposal(self.prev_evidence(go=go)))
        self.assertEqual(r["kind"], "決定")

    def test_approval_two_turns_later_not_pair(self):
        window = [_turn("どうしますか", RECOMMEND, 1), _turn("なぜですか", "理由です", 2), _turn("GO", "", 3)]
        r = self.store.imprint(window, _proposal(self.prev_evidence(go="GO")))
        self.assertEqual(r["kind"], "性向")

    def test_approval_pair_seat_condition_directly(self):
        window = [_turn("どうしますか", RECOMMEND, 1), _turn("推奨でGO", "了解です", 2)]
        spans = [
            {"span": RECOMMEND, "sansho": "依他起", "turn_index": 0},
            {"span": "推奨でGO", "sansho": "圓成實", "turn_index": 1},
        ]
        self.assertEqual(alaya._approval_pair(spans, COND, window, ["s", "s"]), (1, 1))
        self.assertEqual(alaya._approval_pair(spans, COND, window, None), (1, 1))
        self.assertIsNone(alaya._approval_pair(spans, COND, window, ["s", "t"]))
        self.assertIsNone(alaya._approval_pair(spans, COND, window, [None, "t"]))

    def test_is_approval_text_basics(self):
        for ok in ("GO", "Go", "ＧＯ", "推奨でGO", "推奨どおり"):
            self.assertTrue(alaya._is_approval_text(ok), ok)
        for ng in ("", "goal で", "no go", "shipper GO", "OK"):
            self.assertFalse(alaya._is_approval_text(ng), ng)


def _seed(kind, sansho_class, evidences, content="案3 で SQLite を使う", conds=("データベース", "案3"), strength=1):
    return {
        "id": 7, "kind": kind, "sansho": sansho_class, "content": content, "conditions": list(conds), "strength": strength,
        "project": PROJ, "superseded_by": None, "history": [],
        "evidences": [dict(e, life=1) for e in evidences],
    }


def _ev(source, span, ledger_id):
    return {"source": source, "span": span, "ledger_id": ledger_id}


class TestApprovalPairRendering(_Base):
    def planted(self):
        return self.store.imprint(self.prev_window(), _proposal(self.prev_evidence()))["seed"]

    def test_pair_decision_line_heads_content(self):
        seed = self.planted()
        line = manas._render_seed_line(seed)
        self.assertTrue(line.startswith("- 決定(承認): "), line)
        self.assertIn("承認: 推奨でGO", line)
        self.assertIn("案3 で SQLite を使う", line)
        self.assertIn("一部推定", line)
        self.assertNotIn("要約:", line)

    def test_pair_decision_index_line(self):
        line = manas._render_index_line(self.planted())
        self.assertTrue(line.startswith("- 決定(承認): "), line)
        self.assertIn("承認: 推奨でGO", line)
        self.assertIn("案3 で SQLite を使う", line)
        self.assertNotIn("要約:", line)

    def test_pair_decision_no_summaryless_form(self):
        base, nosum, parts = manas._seed_line_parts(self.planted())
        self.assertIsNone(nosum)
        self.assertEqual(parts[:2], ("決定(承認)", "内容"))
        self.assertEqual(parts[2], len("案3 で SQLite を使う"))

    def test_pair_decision_name_only_form(self):
        seed = self.planted()
        name = manas._seed_line_forms(seed)[2]
        self.assertTrue(name.startswith("- 決定(承認): #%d (内容 %d 字・" % (seed["id"], len("案3 で SQLite を使う"))), name)
        self.assertIn("・一部推定", name)
        self.assertNotIn("一部問い", name)

    def test_user_scoped_approval_not_relabeled(self):
        seed = _seed("決定", "依他起", [_ev("assistant", "#148 の方針は候補 (a) です。", 4), _ev("user", "#148 は候補 (a) で GO", 5)])
        self.assertFalse(alaya.approval_only(seed))
        self.assertFalse(manas._render_seed_line(seed).startswith("- 決定(承認)"))

    def test_enjoujitsu_decision_with_go_not_relabeled(self):
        seed = _seed("決定", "圓成實", [_ev("assistant", "実装してよいですか。", 4), _ev("user", "実装GO", 5)])
        self.assertFalse(alaya.approval_only(seed))
        self.assertFalse(manas._render_seed_line(seed).startswith("- 決定(承認)"))

    def test_enjoujitsu_decision_with_assistant_go_evidence_not_relabeled(self):
        seed = _seed("決定", "圓成實", [
            _ev("assistant", "再点火してよければ GO をください。", 1), _ev("user", "GO", 2), _ev("user", "本番の再点火\nGO", 3)])
        self.assertFalse(alaya.approval_only(seed))
        self.assertFalse(manas._render_seed_line(seed).startswith("- 決定(承認)"))
        self.assertFalse(manas._render_index_line(seed).startswith("- 決定(承認)"))

    def test_other_user_span_with_content_not_relabeled(self):
        seed = _seed("決定", "依他起", [
            _ev("user", "AGENTS.mdを整理してファイルを分けて", 1638), _ev("assistant", "整理します。", 1638), _ev("user", "GO", 1636)])
        self.assertFalse(alaya.approval_only(seed))
        self.assertFalse(manas._render_seed_line(seed).startswith("- 決定(承認)"))

    def test_approval_only_requires_decision_kind_and_assistant_evidence(self):
        pair = [_ev("assistant", RECOMMEND, 1), _ev("user", "推奨でGO", 2)]
        self.assertTrue(alaya.approval_only(_seed("決定", "依他起", pair)))
        self.assertFalse(alaya.approval_only(_seed("性向", "依他起", pair)))
        self.assertFalse(alaya.approval_only(_seed("決定", "依他起", [_ev("user", "推奨でGO", 2)])))
        self.assertFalse(alaya.approval_only(_seed("決定", "依他起", [_ev("assistant", RECOMMEND, 1)])))


PAIR = {
    "kind": "決定", "sansho": "依他起", "conditions": ["データベース", "案3"],
    "evidences": [
        {"source": "assistant", "span": "推奨: 案3 で SQLite を使う。", "ledger_id": 1},
        {"source": "user", "span": "推奨でGO", "ledger_id": 2},
    ],
}
SQLITE_RUNS = alaya._input_runs("SQLite の件")


class TestApprovalPairRelevance(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="apprel_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.eng = MemoryEngine(state_dir=self.tmp)

    def test_pair_seed_relevance_counts_conditions_not_assistant_span(self):
        self.assertEqual(SQLITE_RUNS, {"sqlite"})
        self.assertEqual(alaya._index_relevance(PAIR, SQLITE_RUNS), 0)
        self.assertEqual(alaya._index_relevance(PAIR, {"データベース"}), 6)

    def test_non_pair_decision_ignores_assistant_span(self):
        seed = copy.deepcopy(PAIR)
        seed["evidences"][1]["span"] = "Redis にする"
        self.assertEqual(alaya._index_relevance(seed, SQLITE_RUNS), 0)

    def test_disposition_with_pair_evidence_ignores_assistant_span(self):
        seed = copy.deepcopy(PAIR)
        seed["kind"] = "性向"
        self.assertEqual(alaya._index_relevance(seed, SQLITE_RUNS), 0)

    def test_enjoujitsu_with_assistant_go_evidence_ignores_assistant_span(self):
        seed = copy.deepcopy(PAIR)
        seed["sansho"] = "圓成實"
        self.assertEqual(alaya._index_relevance(seed, SQLITE_RUNS), 0)

    def test_pair_seed_relevance_matches_naive_over_user_and_conditions(self):
        rng = random.Random(1127)
        pool = [chr(c) for c in range(0x4e00, 0x4e00 + 12)] + list("アイウエKafkaabc01/") + ["々"]
        for _ in range(300):
            runs = alaya._input_runs(_rand_text(rng, rng.randint(5, 60), pool))
            seed = {"kind": "決定", "sansho": "依他起", "conditions": [_rand_text(rng, rng.randint(1, 8), pool)], "evidences": [
                {"source": "user", "span": "GO"},
                {"source": "assistant", "span": _rand_text(rng, rng.randint(5, 80), pool)},
            ]}
            self.assertEqual(alaya._index_relevance(seed, runs), _naive(seed, runs))

    # --- store 経由 (explain_recall) ---
    def _plant(self, user, assistant, conds, content, kind="決定"):
        turn = LedgerTurn(user_text=user, assistant_text=assistant, id=0, project=PROJ)
        ev = [{"source": "user", "span": user}]
        if assistant:
            ev.append({"source": "assistant", "span": assistant})
        r = self.eng.imprint([turn], [{"content": content, "conditions": conds, "polarity": "無記", "kind": kind, "evidence": ev}])
        self.assertTrue(r[0].get("is_new"), r)
        return r[0]["seed"]

    def _store_with_pair(self, assistant="推奨: 案3 で SQLite を使う。データベースは SQLite。", go="推奨でGO"):
        self.enj = [
            self._plant("メッセージキュー は語%02d にする" % i, "", ["語%02d" % i], "キューは語%02d" % i)["id"] for i in range(1, 11)
        ]
        w = [LedgerTurn(user_text="どうしますか", assistant_text=assistant, id=1, project=PROJ),
             LedgerTurn(user_text=go, assistant_text="了解", id=2, project=PROJ)]
        r = self.eng.imprint(w, [{"content": "案3 で SQLite を使う", "conditions": ["データベース", "案3"], "polarity": "無記",
                                  "kind": "決定", "evidence": [{"source": "assistant", "span": assistant}, {"source": "user", "span": go}]}])
        seed = r[0]["seed"]
        self.assertEqual((seed["kind"], seed["sansho"], seed["strength"]), ("決定", "依他起", 2), r[0])
        self.pair_id = seed["id"]

    def _index_ids(self, text):
        r = self.eng.explain_recall(text, project=PROJ)
        return [x["id"] if isinstance(x, dict) else x for x in r["index"]], r

    def test_pair_seed_reaches_index_over_unrelated_enjoujitsu(self):
        self._store_with_pair()
        ids, r = self._index_ids("データ の件")   # 縁「データベース」の一部 (縁そのものだと発芽して ① に出る)
        self.assertEqual(ids[0], self.pair_id)
        self.assertEqual(r["seeds"], [])
        ids, _ = self._index_ids("SQLite の件")   # assistant の span にしか無い語では届かない
        self.assertNotIn(self.pair_id, ids)

    def test_unrelated_input_keeps_enjoujitsu_first(self):
        self._store_with_pair()
        ids, r = self._index_ids("メッセージキュー の件")
        self.assertEqual(ids[0], self.enj[-1])   # 関わりが同じ 圓成實 は後に植わったものが先
        self.assertNotIn(self.pair_id, ids)
        self.assertEqual(r["seeds"], [])

    def test_general_word_in_assistant_span_does_not_lift_pair_seed(self):
        # assistant の span は読まないので、そこの一般語では承認の対の種子が関わりの正の種子を抜かない
        enj = self._plant("ファイル は A方式 にする", "", ["A方式"], "ファイルは A方式")["id"]
        self._plant("メッセージキュー は語01 にする", "", ["語01"], "キューは語01")
        w = [LedgerTurn(user_text="どうしますか", assistant_text="推奨: ファイルの修正は案3 で行う。データベース更新も含む。", id=1, project=PROJ),
             LedgerTurn(user_text="GO", assistant_text="了解", id=2, project=PROJ)]
        r = self.eng.imprint(w, [{"content": "案3 で行う", "conditions": ["データベース", "案3"], "polarity": "無記", "kind": "決定",
                                  "evidence": [{"source": "assistant", "span": "推奨: ファイルの修正は案3 で行う。データベース更新も含む。"},
                                               {"source": "user", "span": "GO"}]}])
        pair = r[0]["seed"]
        self.assertEqual(pair["sansho"], "依他起")
        ids, _ = self._index_ids("ファイル を修正")
        self.assertLess(ids.index(enj), ids.index(pair["id"]))


class TestApprovalNegation(_Base):
    """T5 (spec 2026-11-27-ratified-decision-design §7): 短い否定・却下を承認にしない (N1・N3)・縁を言い直す承認は承認の対の種子にしない ((a))。"""

    def test_reject_marker_turn_is_not_approval(self):
        for text in ("推奨でなく案3", "推奨ではなく案2"):
            self.assertFalse(alaya._is_approval_text(text), text)

    def test_negation_after_approval_word_is_not_approval(self):
        for text in ("推奨では進めない", "推奨でない", "推奨どおりではない", "まだGOしない", "GOしないで", "GOじゃない",
                     "GOはまだ", "やっぱりGOしない", "GOしません"):
            with self.subTest(text=text):
                self.assertFalse(alaya._is_approval_text(text))

    def test_negation_before_approval_word_kept(self):
        self.assertTrue(alaya._is_approval_text("問題ないのでGO"))

    def test_polite_tail_kept(self):
        for text in ("推奨で進めて", "推奨でお願いします", "GOです", "推奨どおりで"):
            with self.subTest(text=text):
                self.assertTrue(alaya._is_approval_text(text))

    def test_negation_after_go_drops_benign_tail(self):
        # 受け入れる取りこぼし
        self.assertFalse(alaya._is_approval_text("GO、問題ない"))

    def test_negation_outside_table_still_counts(self):
        # 受け入れる誤当たり (既知の限界。語表に無い否定)
        self.assertTrue(alaya._is_approval_text("GOは見送り"))

    def test_approval_tail(self):
        self.assertEqual(alaya._approval_tail("まだGOしない"), "しない")
        self.assertEqual(alaya._approval_tail("推奨でGO"), "")
        self.assertEqual(alaya._approval_tail("関係なし"), "")

    def test_negated_go_not_planted_as_pair(self):
        r = self.store.imprint(
            self.prev_window(go="まだGOしない"), _proposal(self.prev_evidence(go="まだGOしない")))
        self.assertEqual(r["kind"], "性向")

    def test_go_with_question_sentence_pairs(self):
        r = self.store.imprint(
            self.prev_window(go="GO。案2は？"), _proposal([("assistant", RECOMMEND), ("user", "GO")]))
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(r["sansho"], "依他起")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_restated_decision_not_approval_only(self):
        window = [_turn("どうしますか", RECOMMEND, 1), _turn("案3でGO", "了解です", 2)]
        r = self.store.imprint(window, _proposal([("assistant", RECOMMEND), ("user", "案3でGO")]))
        seed = r["seed"]
        self.assertEqual((seed["kind"], seed["sansho"]), ("決定", "依他起"))
        self.assertNotIn(APPROVAL_PAIR_NOTE, r["reason"])
        self.assertFalse(alaya.approval_only(seed))
        self.assertFalse(manas._render_seed_line(seed).startswith("- 決定(承認)"))
        self.assertEqual(alaya._index_relevance(seed, {"推奨"}), 0)   # 推奨は assistant の span にだけ在る
        self.assertEqual(alaya._index_relevance(seed, {"sqlite"}), 6)   # 縁は読む

    def test_rejection_turn_not_rendered_as_approval(self):
        seed = _seed("決定", "依他起", [_ev("assistant", "推奨: 案2 で Redis を使う。", 1), _ev("user", "推奨でなく案3", 2)],
                     conds=("案3",))
        self.assertFalse(alaya.approval_only(seed))

    def test_condition_inside_approval_word_not_counted(self):
        seed = copy.deepcopy(PAIR)
        seed["conditions"] = ["推奨", "SQLite"]
        self.assertTrue(alaya.approval_only(seed))

    def test_approval_negation_role(self):
        self.assertEqual(
            markers.union("approval_negation"),
            ("ない", "ません", "まだ", "待って", "待て", "保留", "やめ", "止め", "だめ", "ダメ"))
        self.assertEqual(markers.MARKERS["en"]["approval_negation"], ())


class TestApprovalSentenceUnit(_Base):
    """Issue #22 T1 (spec 2026-12-15-policy-change-design §4.1・§8): 承認を文の単位で判定する。
    往復全体は 25 字を超えても、承認の文があり、それ以外の文 (残余) が縁・訂正/却下/好みの印・否定の語を持たなければ対が立つ。"""

    GO = "推奨でGO。"
    OTHER = "別件で、ドキュメントのREADMEの章立てを見直してください。"

    def _pair(self, user_text):
        window = [_turn("どうしますか", RECOMMEND, 1), _turn(user_text, "了解です", 2)]
        spans = [
            {"span": RECOMMEND, "sansho": "依他起", "turn_index": 0},
            {"span": "推奨でGO", "sansho": "圓成實", "turn_index": 1},
        ]
        return alaya._approval_pair(spans, COND, window, None)

    def _imprint(self, user_text):
        return self.store.imprint(
            self.prev_window(go=user_text), _proposal([("assistant", RECOMMEND), ("user", "推奨でGO")]))

    def test_approval_sentence_plus_unrelated_instruction_pairs(self):
        text = self.GO + self.OTHER
        self.assertGreater(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
        self.assertFalse(alaya._is_approval_text(text))
        self.assertEqual(self._pair(text), (1, 1))
        r = self._imprint(text)
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_approval_sentence_second_pairs(self):
        text = self.OTHER + self.GO
        self.assertEqual(self._pair(text), (1, 1))
        r = self._imprint(text)
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_remainder_with_condition_is_not_approval(self):
        # g1: 提案の縁 (大文字小文字は問わない) に触れる残余は、利用者が自分の言で述べた事
        for rest in ("別件で、案3の章立てを見直してください。", "別件で、sqlite の章立てを見直してください。"):
            with self.subTest(rest=rest):
                text = self.GO + rest
                self.assertGreater(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
                self.assertIsNone(self._pair(text))
                self.assertEqual(self._imprint(text)["kind"], "性向")

    def test_remainder_with_correction_marker_is_not_approval(self):
        text = self.GO + "別件で、ドキュメントの章立てを元に戻してください。"
        self.assertGreater(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
        self.assertTrue(alaya._has_marker(text, alaya.USER_CORRECTION_MARKERS))
        self.assertIsNone(self._pair(text))
        self.assertEqual(self._imprint(text)["kind"], "性向")

    def test_remainder_with_reject_marker_is_not_approval(self):
        text = self.GO + "別件で、ドキュメントは章立てではなく表で書いてください。"
        self.assertGreater(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
        self.assertTrue(alaya._has_marker(text, alaya.DECISION_REJECT_MARKERS))
        self.assertIsNone(self._pair(text))
        self.assertEqual(self._imprint(text)["kind"], "性向")

    def test_remainder_with_preference_marker_is_not_approval(self):
        text = self.GO + "別件で、ドキュメントの章立てを見直してほしいです。"
        self.assertGreater(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
        self.assertTrue(alaya._has_marker(text, alaya.PREFERENCE_SUFFIXES))
        self.assertIsNone(self._pair(text))
        self.assertEqual(self._imprint(text)["kind"], "性向")

    def test_remainder_with_negation_marker_is_not_approval(self):
        # g3: 訂正・却下・好みの印は無く、否定の語だけがある
        text = self.GO + "別件で、ドキュメントの章立てはまだ見直しの途中です。"
        self.assertGreater(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
        for table in (alaya.USER_CORRECTION_MARKERS, alaya.DECISION_REJECT_MARKERS, alaya.PREFERENCE_SUFFIXES):
            self.assertFalse(alaya._has_marker(text, table))
        self.assertIsNone(self._pair(text))
        self.assertEqual(self._imprint(text)["kind"], "性向")

    def test_approval_sentence_with_condition_is_not_remainder(self):
        # 承認の文は残余に入れない: 縁を含む承認の文 (案3でGO) があっても、残余 (OTHER) だけで g1〜g4 を見る
        text = self.GO + "案3でGO。" + self.OTHER
        self.assertTrue(alaya._is_approval_text("案3でGO"))
        self.assertEqual(self._pair(text), (1, 1))
        self.assertEqual(self._imprint(text)["kind"], "決定")

    def test_remainder_with_ascii_negation_is_not_approval(self):
        # g4: 英語の打ち消し (no go / go back) は否定の語表に無いので、承認の語の再出で倒す
        for rest in ("no go", "go back"):
            with self.subTest(rest=rest):
                text = self.GO + rest
                self.assertLessEqual(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
                self.assertIsNone(self._pair(text))
                self.assertEqual(self._imprint(text)["kind"], "性向")

    def test_remainder_with_other_ascii_words_still_pairs(self):
        # g4 は承認の語の再出だけを見る。google・ongoing・push は倒さない
        for rest in ("push して。", "googleのongoingな件。"):
            with self.subTest(rest=rest):
                self.assertEqual(self._pair(self.GO + rest), (1, 1))

    def test_remainder_not_yet_still_pairs_known_limit(self):
        # 既知の限界 (設計書 2026-12-15-policy-change-design §5): 否定の語表は日本語だけで、g4 は承認の語の再出だけを見る
        for rest in ("not yet", "wait", "let's not do it", "hold off on that", "cancel that", "stop"):
            with self.subTest(rest=rest):
                self.assertEqual(self._pair(self.GO + rest), (1, 1))

    def test_approval_sentence_that_is_a_question_is_not_approval(self):
        text = "推奨でGO？" + self.OTHER
        self.assertGreater(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
        self.assertIsNone(self._pair(text))
        self.assertEqual(self._imprint(text)["kind"], "性向")

    def test_single_long_approval_sentence_is_not_approval(self):
        text = "推奨でGOですあとで章立ての件も含めて詳しく検討して結果を共有してください"
        self.assertGreater(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
        self.assertEqual(len(alaya._sentence_pieces(text)[1]), 1)
        self.assertNotIn("、", text)
        self.assertIsNone(self._pair(text))
        self.assertEqual(self._imprint(text)["kind"], "性向")

    def test_comma_joined_approval_clause_pairs_like_period_joined(self):
        # Issue #25 乙: 「、」でも句に切るので、「、」で続けた形は「。」で切った形と同じ扱い (#22 T1 の時点では承認でなかった)
        comma = "推奨でGOです、あとで章立ての件も含めて詳しく検討して結果を共有してください"
        period = comma.replace("、", "。")
        self.assertGreater(len(comma), alaya.APPROVAL_TURN_MAX_CHARS)
        self.assertEqual(len(alaya._sentence_pieces(comma)[1]), 1)
        self.assertEqual(len(alaya._sentence_pieces(period)[1]), 2)
        self.assertEqual(self._pair(comma), (1, 1))
        self.assertEqual(self._pair(comma), self._pair(period))
        r = self._imprint(comma)
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])
        self.assertEqual(self._imprint(period)["kind"], "決定")

    def test_whole_turn_approval_still_pairs_even_if_sentence_rule_would_not(self):
        # P1: 残りの全体が承認なら今までどおり真。残余が縁を含む (g1 で倒れる形) でも全体の枝が先に立つ
        text = "推奨でGO。案3で。"
        self.assertLessEqual(len(text), alaya.APPROVAL_TURN_MAX_CHARS)
        self.assertTrue(alaya._is_approval_text(text))
        self.assertEqual(self._pair(text), (1, 1))
        r = self._imprint(text)
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])


class TestPriorAssistantPair(_Base):
    """Issue #23 T3 (spec 2026-12-15-ledger-gap-design §4.3・§10 T3): 台帳の欄 `prior_assistant_text` を読む承認の対。
    窓は `LedgerTurn` を `engine._gate_window` に通した写し (欄は assistant の側に GATE_CUT を挟んで継がれる)。候補の順は 2a → c0 → 2b。
    LLM は呼ばない。"""

    OTHER = "別件で、ドキュメントのREADMEの章立てを見直してください。"
    REWORDED = "案3 の SQLite で実装しました"

    def _row(self, user, assistant="了解です", prior=None, ledger_id=1):
        return LedgerTurn(user_text=user, assistant_text=assistant, id=ledger_id, project=PROJ, prior_assistant_text=prior)

    def _gate(self, rows):
        return engine._gate_window(rows)

    def _spans(self, rows, evidence, conds=COND):
        gate = self._gate(rows)
        d = sansho.evaluate_proposal(_proposal(evidence, conds=conds), gate)
        return d, gate

    def _pair(self, rows, evidence, conds=COND):
        d, gate = self._spans(rows, evidence, conds)
        return alaya._approval_pair(d["spans"], d["grounded_conditions"], gate, None)

    def _imprint(self, rows, evidence, **kw):
        return self.store.imprint(self._gate(rows), _proposal(evidence), **kw)

    def test_span_in_prior_pairs_with_same_row(self):
        rows = [self._row("推奨でGO", "了解です", prior=RECOMMEND)]
        evidence = [("assistant", RECOMMEND), ("user", "推奨でGO")]
        self.assertEqual(self._pair(rows, evidence), (1, 0))
        r = self._imprint(rows, evidence)
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])
        self.assertEqual(r["seed"]["sansho"], "依他起")
        self.assertEqual(r["seed"]["strength"], 1)
        # 欄を外した同じ窓では、推奨の span がどこにも接地しない
        bare = [self._row("推奨でGO", "了解です", prior=None)]
        self.assertNotEqual(self._imprint(bare, evidence)["decision"], "依他起")

    def test_origin_shape(self):
        # 発端 (seq 1614・1615 の形): 欄に推奨、利用者は承認の文 + 別の指示の文、assistant は縁を含む言い直し
        prior = "推奨は案3 の SQLite です。"
        rows = [self._row("推奨どおり。" + self.OTHER, self.REWORDED, prior=prior)]
        evidence = [("assistant", self.REWORDED), ("user", "推奨どおり")]
        self.assertEqual(self._pair(rows, evidence), (1, 0))
        bare = [self._row("推奨どおり。" + self.OTHER, self.REWORDED, prior=None)]
        self.assertIsNone(self._pair(bare, evidence))

    def test_restatement_does_not_fall_back_when_prior_lacks_condition(self):
        evidence = [("assistant", self.REWORDED), ("user", "GO")]
        rows = [self._row("どうしますか", RECOMMEND, ledger_id=1), self._row("GO", self.REWORDED, prior="別の報告です", ledger_id=2)]
        self.assertIsNone(self._pair(rows, evidence))
        rows[1] = self._row("GO", self.REWORDED, prior=None, ledger_id=2)
        self.assertEqual(self._pair(rows, evidence), (1, 1))

    def test_next_row_with_prior_blocks_2a(self):
        evidence = [("assistant", RECOMMEND), ("user", "GO")]
        rows = [self._row("どうしますか", RECOMMEND, ledger_id=1), self._row("GO", "了解です", prior="別の報告です", ledger_id=2)]
        self.assertIsNone(self._pair(rows, evidence))
        rows[1] = self._row("GO", "了解です", prior=None, ledger_id=2)
        self.assertEqual(self._pair(rows, evidence), (1, 1))

    def test_next_row_without_prior_still_pairs_2a_when_span_is_in_own(self):
        # 推奨の行 i に欄 (縁なし) が在っても、span が i の自分の言に在り、次の行 j に欄が無ければ今の 2a で立つ
        evidence = [("assistant", RECOMMEND), ("user", "GO")]
        rows = [self._row("どうしますか", RECOMMEND, prior="別の報告です", ledger_id=1), self._row("GO", "了解です", ledger_id=2)]
        self.assertEqual(self._pair(rows, evidence), (1, 1))

    def test_prior_span_does_not_pair_with_later_row(self):
        # 欄の span は同じ行の承認 (c0) だけで立つ。次の行の承認 (2a) は、span が i の自分の言に在るときだけ
        evidence = [("assistant", RECOMMEND), ("user", "GO")]
        rows = [self._row("どうしますか", "了解です", prior=RECOMMEND, ledger_id=1), self._row("GO", "了解です", ledger_id=2)]
        self.assertIsNone(self._pair(rows, evidence))

    def test_previous_row_own_text_only(self):
        # 2b のすぐ前の言は前の行の自分の言 (own) だけで、その行の欄へは遡らない
        evidence = [("assistant", self.REWORDED), ("user", "GO")]
        rows = [self._row("どうしますか", "別件です", prior=RECOMMEND, ledger_id=1), self._row("GO", self.REWORDED, ledger_id=2)]
        self.assertIsNone(self._pair(rows, evidence))
        rows[0] = self._row("どうしますか", RECOMMEND, ledger_id=1)
        self.assertEqual(self._pair(rows, evidence), (1, 1))

    def test_question_form_recommendation_in_prior(self):
        prior = "案3 で SQLite を使う方式でよいですか？"
        evidence = [("assistant", prior), ("user", "推奨でGO")]
        self.assertEqual(self._pair([self._row("推奨でGO", prior=prior)], evidence), (1, 0))   # 題の規則 (2026-12-16): 問いの文の題も数える (旧: None)
        statement = "案3 で SQLite を使う方式を推奨します。"
        self.assertEqual(self._pair([self._row("推奨でGO", prior=statement)], [("assistant", statement), ("user", "推奨でGO")]), (1, 0))

    def test_order_2a_before_c0(self):
        # 欄と自分の言が同じ推奨を含み、次の行も承認: 今の 2a (次の行) を先に取る。c0 (同じ行) が先なら 0 になる
        evidence = [("assistant", RECOMMEND), ("user", "GO")]
        rows = [self._row("GO", RECOMMEND, prior=RECOMMEND, ledger_id=1), self._row("GO", "了解です", ledger_id=2)]
        self.assertEqual(self._pair(rows, evidence), (1, 1))

    def test_windows_without_prior_unchanged(self):
        # S3: 欄の無い往復の窓 (欄 None・空・空白だけ・plain の写し) は、今の式と同じ戻りを返す
        evidence = [("assistant", RECOMMEND), ("user", "推奨でGO")]
        for prior in (None, "", "  "):
            with self.subTest(prior=prior):
                rows = [self._row("どうしますか", RECOMMEND, prior=prior, ledger_id=1), self._row("推奨でGO", "了解です", prior=prior, ledger_id=2)]
                self.assertEqual(self._pair(rows, evidence), (1, 1))
        same = [self._row("GO", self.REWORDED, ledger_id=2)]
        window = [self._row("どうしますか", RECOMMEND, ledger_id=1)] + same
        d, gate = self._spans(window, [("assistant", self.REWORDED), ("user", "GO")])
        self.assertEqual(alaya._approval_pair(d["spans"], d["grounded_conditions"], gate), (1, 1))
        plain = [sansho.Turn(user_text=t.user_text, assistant_text=t.assistant_text) for t in gate]
        self.assertEqual(alaya._approval_pair(d["spans"], d["grounded_conditions"], plain), (1, 1))

    def test_assistant_parts(self):
        row = self._gate([self._row("u", "本文です", prior="欄の推奨です。")])[0]
        self.assertEqual(alaya._assistant_parts(row), (gate_text("欄の推奨です。"), GATE_CUT + gate_text("本文です")))
        bare = self._gate([self._row("u", "本文です")])[0]
        self.assertEqual(alaya._assistant_parts(bare), ("", "本文です"))
        self.assertEqual(alaya._assistant_parts(sansho.Turn(user_text="u", assistant_text="本文です")), ("", "本文です"))
        # 写しが欄で始まらない往復は、全体が own
        odd = LedgerTurn(user_text="u", assistant_text="別の本文", id=1, project=PROJ, prior_assistant_text="欄")
        self.assertEqual(alaya._assistant_parts(odd), ("欄", "別の本文"))
        blank = LedgerTurn(user_text="u", assistant_text="  本文", id=1, project=PROJ, prior_assistant_text="  ")
        self.assertEqual(alaya._assistant_parts(blank), ("", "  本文"))

    def test_echo_rule_still_applies_to_prior_pair(self):
        # 穴 7 の今の挙動の固定: 欄の推奨の span が注入済みの種子の復唱なら、対の 決定 も強さに数えない (今の対と同じ)
        x = self._plant_injected()
        before = len(self.store.list_seeds())
        rows = [self._row("推奨でGO", "了解です", prior=RECOMMEND)]
        proposal = _proposal([("assistant", RECOMMEND), ("user", "推奨でGO")], content="既に決めた案3 で行く")
        r = self.store.imprint(self._gate(rows), proposal, injected_by_turn={0: {x["id"]}})
        self.assertEqual(r["kind"], "決定")
        assert_echo_group(self, self.store, r, x["id"], x["strength"])
        self.assertIn("EC2'", r["reason"])
        self.assertEqual(len(alaya.current_seeds(self.store.list_seeds())), before)

    def _plant_injected(self):
        span = "案3 で SQLite にした。"
        return self.store.imprint([_turn(span, "", 1)], _proposal([("user", span)], content="既に決めた案3"))["seed"]

    def test_known_limit_new_recommendation_after_approval_with_prior(self):
        # E6 (今の挙動の固定): 承認の往復の assistant が、欄と同じ縁を含む新しい選択肢を述べ、提案がそれを引いても対が立つ
        new_option = "Redis も案3 の SQLite と併用する選択肢があります"
        rows = [self._row("推奨でGO", new_option, prior=RECOMMEND)]
        self.assertEqual(self._pair(rows, [("assistant", new_option), ("user", "推奨でGO")]), (1, 0))

    def test_prior_trailing_space_span_does_not_pair(self):
        # 欄の写しの末尾の空白つきの span は、欄にも own にも在らず (改行に掛かる)、2b の in_own が偽で対にならない
        rows = [self._row("推奨でGO", "了解です", prior="推奨は案3 の SQLite")]
        evidence = [("assistant", "推奨は案3 の SQLite "), ("user", "推奨でGO")]
        cond = ["SQLite", "案3"]
        d, gate = self._spans(rows, evidence, cond)
        sp = [s for s in d["spans"] if s.get("sansho") != "圓成實"]
        self.assertEqual([s["sansho"] for s in sp], ["依他起"])
        self.assertIsNone(alaya._approval_pair(d["spans"], d["grounded_conditions"], gate, None))

    def test_2a_seat_skips_other_seat_prior_row(self):
        # 2a の「j の欄が空」は座で選んだ later を見る: 間の別の座の行の欄は関係しない
        evidence = [("assistant", RECOMMEND), ("user", "GO")]
        rows = [
            self._row("どうしますか", RECOMMEND, ledger_id=1),
            self._row("x", "了解です", prior="別の報告", ledger_id=2),
            self._row("GO", "了解です", ledger_id=3),
        ]
        d, gate = self._spans(rows, evidence)
        pair = lambda seats: alaya._approval_pair(d["spans"], d["grounded_conditions"], gate, seats)
        self.assertEqual(pair(["a", "b", "a"]), (1, 2))
        self.assertIsNone(pair(["a", "a", "a"]))
        # row1 の user が承認の語のとき: row1 に別の報告の欄が在れば 2a は立たず (c0・2b も立たない)、欄を外せば立つ
        approving = [
            self._row("どうしますか", RECOMMEND, ledger_id=1),
            self._row("GO", "了解です", prior="別の報告", ledger_id=2),
            self._row("GO", "了解です", ledger_id=3),
        ]
        d, gate = self._spans(approving, evidence)
        self.assertIsNone(alaya._approval_pair(d["spans"], d["grounded_conditions"], gate, ["a", "a", "a"]))
        approving[1] = self._row("GO", "了解です", ledger_id=2)
        d, gate = self._spans(approving, evidence)
        self.assertEqual(alaya._approval_pair(d["spans"], d["grounded_conditions"], gate, ["a", "a", "a"]), (1, 1))

    def test_c0_with_sentence_unit_approval(self):
        # 欄の推奨 + 承認の文 + 別の指示の文: 同じ行 (c0) で立つ。残りが承認を限る・否定する形では立たない
        rows = [self._row("推奨どおり。" + self.OTHER, prior=RECOMMEND)]
        evidence = [("assistant", RECOMMEND), ("user", "推奨どおり")]
        self.assertEqual(self._pair(rows, evidence), (1, 0))
        for user in (
            "推奨どおり。案3 の件は来週もう一度みんなで話し合いましょうね。",
            "推奨どおり。いや、やっぱり違う方向で考え直してほしいと思っています。",
            "推奨どおり。と言いたいところですが、まだ承認しないでおきます。ごめんなさい。",
            "推奨どおり。no go, go back to the previous plan please now ok",
        ):
            with self.subTest(user=user):
                self.assertIsNone(self._pair([self._row(user, prior=RECOMMEND)], evidence))

    def test_span_in_both_prior_and_own_next_not_approval_pairs_same_row(self):
        # 欄と own に同じ推奨があり、次の行が承認でない: c0 と 2b のどちらでも同じ行に付く (次の行が承認でないので次の候補へ進む)
        evidence = [("assistant", RECOMMEND), ("user", "GO")]
        rows = [
            self._row("GO", RECOMMEND, prior=RECOMMEND, ledger_id=1),
            self._row("どうしますか", "了解です", ledger_id=2),
        ]
        self.assertEqual(self._pair(rows, evidence), (1, 0))

    def test_approval_pair_in_own_without_prior_direct_span(self):
        # S3 の枝 (`not prior_i or`): 欄なしの往復では in_own は常に真。turn_index が span を含まない往復を指す手作りの span で固定する
        rows = [self._row("どうしますか", "了解です", ledger_id=1), self._row("GO", "了解です", ledger_id=2)]
        gate = self._gate(rows)
        spans = [
            {"span": RECOMMEND, "sansho": "依他起", "turn_index": 0},
            {"span": "GO", "sansho": "圓成實", "turn_index": 1},
        ]
        self.assertEqual(alaya._approval_pair(spans, COND, gate, None), (1, 1))

    def test_assistant_parts_non_str_prior(self):
        turn = LedgerTurn(user_text="u", assistant_text="本文", id=1, project=PROJ, prior_assistant_text=123)
        self.assertEqual(alaya._assistant_parts(turn), ("", "本文"))

    def test_2b_prior_condition_casefold(self):
        # 2b の「すぐ前の言」が欄のとき、縁 (casefold 済み) との比べは欄の側も casefold する
        prior = "推奨は SQLite です。"
        assistant = "SQLite で実装しました"
        rows = [self._row("GO", assistant, prior=prior)]
        evidence = [("assistant", assistant), ("user", "GO")]
        d, gate = self._spans(rows, evidence, ["SQLite"])
        self.assertEqual(alaya._approval_pair(d["spans"], d["grounded_conditions"], gate, None), (1, 0))


class TestApprovalCompanion(_Base):
    """Issue #22 R7 (spec 2026-12-15-statement-unit-design §9「R7 の仕様」): 「推奨でOK」「推奨どおりok」を承認の文と見なす。
    単独の「ok」は承認にしない。役 approval_companion の語は、ASCII でない承認の語と一緒のときだけ ASCII の英字の残りの検査から除く。"""

    TRUE_TEXTS = ("推奨でOK", "推奨でok", "推奨でＯＫ", "推奨どおりok", "推奨でOK。", "問 1〜6 は推奨どおりok", "他は推奨でok", "推奨でok ok", "推奨でok、ok")
    FALSE_TEXTS = ("OK", "ok", "どっちでもok", "GO ok", "推奨でbook", "推奨でgook", "推奨でokay", "推奨でok1", "推奨で1ok", "推奨でOKではない", "推奨でOK build")

    def test_role_and_tables(self):
        self.assertIn("approval_companion", markers.ROLES)
        self.assertEqual(markers.MARKERS["en"]["approval_companion"], ("ok",))
        self.assertEqual(markers.MARKERS["ja"]["approval_companion"], ())
        self.assertEqual(alaya.APPROVAL_COMPANION_MARKERS, ("ok",))
        self.assertEqual(alaya.APPROVAL_MARKERS, ("推奨で", "推奨どおり", "go"))   # 承認の語の表は変えない

    def test_is_approval_text_true(self):
        for t in self.TRUE_TEXTS:
            with self.subTest(t=t):
                self.assertTrue(alaya._is_approval_text(t))

    def test_is_approval_text_false(self):
        for t in self.FALSE_TEXTS:
            with self.subTest(t=t):
                self.assertFalse(alaya._is_approval_text(t))

    def test_existing_true_stays_true(self):
        for t in ("GO", "go", "推奨でGO", "推奨どおり", "推奨で", "推奨でGO。"):
            with self.subTest(t=t):
                self.assertTrue(alaya._is_approval_text(t))

    def test_approval_row_with_go_sentence(self):
        self.assertTrue(alaya._approval_row("推奨でok\nGO", ["sqlite", "案3"]))
        self.assertFalse(alaya._approval_row("ok", ["sqlite", "案3"]))

    def test_pair_decision_with_ok(self):
        for go in ("推奨でOK", "推奨どおりok"):
            with self.subTest(go=go):
                store = self._store()
                r = store.imprint(self.prev_window(go=go), _proposal(self.prev_evidence(go=go)))
                self.assertEqual(r["kind"], "決定")
                self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_bare_ok_stays_disposition(self):
        r = self.store.imprint(self.prev_window(go="ok"), _proposal(self.prev_evidence(go="ok")))
        self.assertEqual(r["kind"], "性向")
        self.assertNotIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_approval_only_with_ok_span(self):
        seed = copy.deepcopy(PAIR)
        seed["evidences"][1]["span"] = "推奨でOK"
        self.assertTrue(alaya.approval_only(seed))

    def test_approval_only_condition_ok_not_restated(self):
        seed = copy.deepcopy(PAIR)
        seed["evidences"][1]["span"] = "推奨でOK"
        seed["conditions"] = ["OK"]
        self.assertTrue(alaya.approval_only(seed))

    def test_restates_still_true_for_real_condition(self):
        self.assertTrue(alaya._approval_span_restates("推奨でOK SQLite", ["SQLite"]))
        self.assertFalse(alaya._approval_span_restates("推奨でOK", ["OK"]))

    def test_strip_approval_words_joins_by_default(self):
        self.assertEqual(alaya._strip_approval_words("移行推奨で実装"), "移行実装")


class TestListedApproval(_Base):
    """Issue #25 (spec 2026-12-16-listed-approval-design §2・§7): 並べて承認した往復。往復の判定と利用者の引用の検査が同じ
    `_approval_text_with_rest` を使い (甲)、承認の文を「、」でも句に切る (乙)。会話の本文は入れず、作例だけ。"""

    LIST_GO = "AとBを並べる、両方GO"   # 英字の句 + 承認の句
    FIVE_GO = "設計・実装・テスト・文書・検収の5つを並べ、5つともGO"   # 25 字を超える。句ごとの上限
    ISSUE_GO = "推奨でGO、raiya-pi #15も閉じて"
    TRUE_TURNS = (LIST_GO, FIVE_GO, ISSUE_GO)
    FALSE_TEXTS = (
        "no go", "go back", "shipper GO", "push以外、全部GO", "3つとも推奨でよければ、まとめてxで直す",
        "設計とpush、保留", "xはやらない、BはGO",
    )

    def _pair_for(self, user_text, span=None):
        window = [_turn("どうしますか", RECOMMEND, 1), _turn(user_text, "了解です", 2)]
        return self.store.imprint(
            window, _proposal([("assistant", RECOMMEND), ("user", span if span is not None else user_text)]))

    def test_row_true_for_listed_forms(self):
        self.assertGreater(len(self.FIVE_GO), alaya.APPROVAL_TURN_MAX_CHARS)
        for t in self.TRUE_TURNS:
            with self.subTest(t=t):
                self.assertTrue(alaya._approval_row(t, []))
                self.assertTrue(alaya._approval_text_with_rest(t, []))

    def test_row_false_forms_stay_false(self):
        for t in self.FALSE_TEXTS:
            with self.subTest(t=t):
                self.assertFalse(alaya._approval_row(t, []))

    def test_condition_character_in_any_clause_blocks(self):
        for w in alaya.APPROVAL_CONDITION_MARKERS:
            with self.subTest(w=w):
                self.assertFalse(alaya._approval_row("AとBを並べる%s、両方GO" % w, []))
        self.assertEqual(alaya.APPROVAL_CONDITION_MARKERS, ("なら", "れば", "だけ", "のみ", "以外", "除"))
        self.assertEqual(markers.MARKERS["en"]["approval_condition"], ())

    def test_condition_in_question_sentence_is_not_counted(self):
        self.assertTrue(alaya._approval_row("AとBを並べる、両方GO。進めるなら？", []))

    def test_condition_found_in_remainder_blocks_row_and_quote(self):
        # g1: 縁が承認でない句に在れば、往復も引用も偽 (縁なしなら真)
        text = "AとBを並べる、docsを直して、両方GO"
        self.assertTrue(alaya._approval_row(text, []))
        self.assertTrue(alaya._approval_text_with_rest(text, []))
        self.assertFalse(alaya._approval_row(text, ["docs"]))
        self.assertFalse(alaya._approval_text_with_rest(text, ["docs"]))
        r = self._pair_for(text)
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])
        store = self._store()
        window = [_turn("どうしますか", RECOMMEND, 1), _turn(text, "了解です", 2)]
        r = store.imprint(window, _proposal([("assistant", RECOMMEND), ("user", text)], conds=["SQLite", "docs"]))
        self.assertNotIn(APPROVAL_PAIR_NOTE, r["reason"])   # 縁 docs が残りの句に在るので対は立たない

    def test_existing_true_stays_true(self):
        for t in ("GO", "推奨でGO", "推奨でOK", "A\nGO", "推奨でGO。別件で、READMEの章立てを見直してください。"):
            with self.subTest(t=t):
                self.assertTrue(alaya._approval_row(t, []))

    def test_quote_of_listed_form_pairs_with_newline(self):
        # 甲: 往復は承認でも、引用の「A 改行 GO」は今まで `_is_approval_text` で偽だった
        self.assertFalse(alaya._is_approval_text("A\nGO"))
        r = self._pair_for("A\nGO")
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_quote_of_comma_listed_form_pairs(self):
        # 乙: 「、」で並べた形の引用も
        r = self._pair_for(self.LIST_GO)
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_false_quotes_do_not_pair(self):
        for t in self.FALSE_TEXTS:
            with self.subTest(t=t):
                store = self._store()
                window = [_turn("どうしますか", RECOMMEND, 1), _turn(t, "了解です", 2)]
                r = store.imprint(window, _proposal([("assistant", RECOMMEND), ("user", t)]))
                self.assertEqual(r["kind"], "性向")

    def test_approval_only_with_listed_quote(self):
        seed = copy.deepcopy(PAIR)
        seed["evidences"][1]["span"] = "A\nGO"
        self.assertTrue(alaya.approval_only(seed))
        seed["evidences"][1]["span"] = self.LIST_GO
        self.assertTrue(alaya.approval_only(seed))

    def test_approval_only_false_when_listed_quote_restates_condition(self):
        seed = copy.deepcopy(PAIR)
        seed["evidences"][1]["span"] = "A\n案3 GO"
        self.assertFalse(alaya.approval_only(seed))   # 縁「案3」を言い直している
        seed["evidences"][1]["span"] = "A\nGO"
        seed["conditions"] = ["データベース", "案3", "A"]
        self.assertFalse(alaya.approval_only(seed))   # 残りの文が縁「A」を含む (g1・縁は種子の conditions)

    def test_quote_go_question_still_pairs(self):
        # Q2: 引用の検査は `_is_approval_text(span)` を先に残す。「GO?」だけの span は疑の文として `_approval_text_with_rest` では偽だが、0fbb069 と同じく対が立つ
        self.assertTrue(alaya._is_approval_text("GO?"))
        self.assertFalse(alaya._approval_text_with_rest("GO?", []))
        self.assertTrue(alaya._approval_row("GO?\nGO", []))
        r = self._pair_for("GO?\nGO", span="GO?")
        self.assertEqual(r["kind"], "決定")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_approval_only_true_for_go_question_span(self):
        seed = copy.deepcopy(PAIR)
        seed["evidences"][1]["span"] = "GO?"
        self.assertTrue(alaya.approval_only(seed))

    def test_later_listed_approval_row_repoints_pair(self):
        # 今の挙動の固定 (最後の扱いは利用者の裁定)。後ろの往復「Aはやらず、GO」が新しく承認の往復になり、「前の往復の推奨の形」として先に当たるので、
        # 言い直しの形 (2 往復目・強度 1) ではなく 3 往復目の承認と対になる (強度 2・user の ledger_id 3)。「。」で書いた形は 0fbb069 でも同じ結果。
        restate = "案3 の SQLite で実装しました"
        for third in ("Aはやらず、GO", "Aはやらず。GO"):
            with self.subTest(third=third):
                store = self._store()
                window = [_turn("どうしますか", RECOMMEND, 1), _turn("GO", restate, 2), _turn(third, "", 3)]
                r = store.imprint(window, _proposal([("assistant", restate), ("user", "GO")]))
                self.assertEqual(r["kind"], "決定")
                self.assertEqual(r["seed"]["strength"], 2)
                self.assertEqual([e["ledger_id"] for e in r["seed"]["evidences"] if e["source"] == "user"], [3])

    def test_long_body_is_linear(self):
        # 往復ごとに呼ばれる。長い本文 (句 2 万) でも 2 乗にならない
        import time
        text = "、".join(["設計とpush"] * 20000) + "、両方GO"
        t0 = time.perf_counter()
        alaya._approval_row(text, [])
        self.assertLess(time.perf_counter() - t0, 5.0)


def _old_approval_pair(spans, conditions, window, session_by_turn=None):
    """基点 53c690f の `_approval_pair` の写し (`turn_index` の往復だけを見る)。乱数の比較の基準。"""
    turns = window if isinstance(window, (list, tuple)) else ()
    size = len(turns)
    if not size or not isinstance(spans, (list, tuple)):
        return None
    conds = alaya._folded_conds(conditions)
    if not conds:
        return None
    seats = alaya._seats_of(turns, session_by_turn)

    def project_of(index):
        project = getattr(turns[index], "project", None)
        return project if isinstance(project, str) else None

    user_rows = {}

    def user_row_is_approval(j):
        if j not in user_rows:
            user_rows[j] = alaya._approval_row(getattr(turns[j], "user_text", None), conds)
        return user_rows[j]

    for sp in spans:
        if not isinstance(sp, dict) or sp.get("sansho") == "圓成實":
            continue
        i = sp.get("turn_index")
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < size:
            continue
        raw = alaya._span_text(sp) or ""
        if not alaya._topic_in_quote_or_body(sp, conds, turns, seats):
            continue
        prior_i, own_i = alaya._assistant_parts(turns[i])
        norm = sansho._n(raw)
        in_prior = bool(prior_i) and norm in sansho._n(prior_i)
        in_own = not prior_i or norm in sansho._n(own_i)
        candidates = []
        later = next((j for j in range(i + 1, size) if seats[j] == seats[i]), None)
        if later is not None and in_own and not alaya._assistant_parts(turns[later])[0]:
            candidates.append(later)
        if in_prior:
            candidates.append(i)
        earlier = next((p for p in range(i - 1, -1, -1) if seats[p] == seats[i]), None)
        if in_own and (prior_i or earlier is not None):
            before = prior_i or alaya._assistant_parts(turns[earlier])[1]
            if any(c in sansho._n(before).casefold() for c in conds):
                candidates.append(i)
        for j in candidates:
            if project_of(i) != project_of(j) or not user_row_is_approval(j):
                continue
            for pos, u in enumerate(spans):
                if not isinstance(u, dict) or u.get("sansho") != "圓成實":
                    continue
                u_span = alaya._span_text(u) or ""
                if (alaya._is_approval_text(u_span) or alaya._approval_text_with_rest(u_span, conds)) and sansho.classify_sansho(
                    u_span, turns[j].user_text, turns[j].assistant_text
                ) == "圓成實":
                    return pos, j
    return None


class TestApprovalPairLaterOccurrence(_Base):
    """spec 2026-12-24-approval-pair-occurrence-design: assistant の引用が在る往復を `turn_index` の 1 つでなくすべて見る。"""

    PLAIN = "推奨: そのまま。"
    A = "推奨: 案3 の SQLite A。"
    B = "推奨: 案3 の SQLite B。"

    def _row(self, user, assistant="了解です", prior=None, ledger_id=1, project=PROJ):
        return LedgerTurn(user_text=user, assistant_text=assistant, id=ledger_id, project=project, prior_assistant_text=prior)

    def _imprint(self, rows, evidence, **kw):
        return self._store().imprint(engine._gate_window(rows), _proposal(evidence), **kw)

    def _pair(self, rows, evidence, seats=None):
        gate = engine._gate_window(rows)
        d = sansho.evaluate_proposal(_proposal(evidence), gate)
        return alaya._approval_pair(d["spans"], d["grounded_conditions"], gate, seats)

    def _ids(self, result):
        return [(e["source"], e["span"], e["ledger_id"]) for e in result["seed"]["evidences"]]

    def test_later_prior_occurrence_pairs_and_repoints_both_spans(self):
        rows = [
            self._row("どうしますか", RECOMMEND, ledger_id=1),
            self._row("推奨でGO", prior=RECOMMEND, ledger_id=2),
        ]
        r = self._imprint(rows, [("assistant", RECOMMEND), ("user", "推奨でGO")])
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(r["seed"]["sansho"], "依他起")
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])
        self.assertEqual(self._ids(r), [("assistant", RECOMMEND, 2), ("user", "推奨でGO", 2)])
        self.assertEqual(r["seed"]["strength"], 1)
        self.assertEqual([s["turn_index"] for s in r["spans"]], [1, 1])

    def test_fixed_phrase_pairs_on_the_only_row_with_the_topic(self):
        rows = [
            self._row("どうしますか", self.PLAIN, ledger_id=1),
            self._row("別件です", self.PLAIN, ledger_id=2),
            self._row("推奨でGO", prior="案3 の SQLite にします。" + self.PLAIN, ledger_id=3),
        ]
        r = self._imprint(rows, [("assistant", self.PLAIN), ("user", "推奨でGO")])
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(self._ids(r), [("assistant", self.PLAIN, 3), ("user", "推奨でGO", 3)])
        self.assertEqual(r["seed"]["strength"], 1)

    def test_first_later_occurrence_in_window_order(self):
        rows = [
            self._row("どうしますか", RECOMMEND, ledger_id=1),
            self._row("別件です", ledger_id=2),
            self._row("推奨でGO", prior=RECOMMEND, ledger_id=3),
            self._row("推奨でGO", prior=RECOMMEND, ledger_id=4),
        ]
        r = self._imprint(rows, [("assistant", RECOMMEND), ("user", "推奨でGO")])
        self.assertEqual(self._ids(r), [("assistant", RECOMMEND, 3), ("user", "推奨でGO", 3)])

    def _split_rows(self, other_project=PROJ):
        # 往復 0 の承認の語は、前の往復が無いので引用と対にならない (座・project の外の往復の承認だけが残る)
        return [
            self._row("推奨でGO", RECOMMEND, ledger_id=1),
            self._row("別件です", ledger_id=2),
            self._row("推奨でGO", prior=RECOMMEND, ledger_id=3, project=other_project),
        ]

    def test_occurrence_in_other_seat_does_not_pair(self):
        evidence = [("assistant", RECOMMEND), ("user", "推奨でGO")]
        r = self._imprint(self._split_rows(), evidence, session_by_turn=["s", "s", "t"])
        self.assertEqual(r["kind"], "性向")
        self.assertIsNone(self._pair(self._split_rows(), evidence, ["s", "s", "t"]))
        # 同じ座なら立つ
        self.assertEqual(self._pair(self._split_rows(), evidence, ["s", "s", "s"]), (1, 2))

    def test_occurrence_in_other_project_does_not_pair(self):
        evidence = [("assistant", RECOMMEND), ("user", "推奨でGO")]
        r = self._imprint(self._split_rows("/proj/other"), evidence)
        self.assertEqual(r["kind"], "性向")
        self.assertIsNone(self._pair(self._split_rows("/proj/other"), evidence))
        self.assertEqual(self._pair(self._split_rows(), evidence), (1, 2))

    def test_repoint_stays_in_the_seat_of_the_pair(self):
        # 付け替えも座を見る: 座を渡さないと、別の座 t の往復 2 (欄の引用 + 承認) へ付け替わる
        rows = [
            self._row("どうしますか", RECOMMEND, ledger_id=1),
            self._row("推奨でGO", prior=RECOMMEND, ledger_id=2),
            self._row("別件です", ledger_id=3),
            self._row("推奨でGO", prior=RECOMMEND, ledger_id=4),
        ]
        r = self._imprint(rows, [("assistant", RECOMMEND), ("user", "推奨でGO")], session_by_turn=["s", "t", "s", "s"])
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(self._ids(r), [("assistant", RECOMMEND, 4), ("user", "推奨でGO", 4)])

    def test_repoint_of_turn_index_pair_stays_in_the_seat(self):
        # turn_index で立つ対: 利用者の span は間の座 t の往復 2 でなく、座 s の往復 3 を指す
        rows = [
            self._row("どうしますか", RECOMMEND, ledger_id=1),
            self._row("推奨でGO", ledger_id=2),
            self._row("推奨でGO", ledger_id=3),
        ]
        r = self._imprint(rows, [("assistant", RECOMMEND), ("user", "推奨でGO")], session_by_turn=["s", "t", "s"])
        self.assertEqual(r["kind"], "決定")
        self.assertEqual(self._ids(r), [("assistant", RECOMMEND, 1), ("user", "推奨でGO", 3)])

    def test_turn_index_pair_wins_over_later_occurrence(self):
        rows = [
            self._row("どうしますか", RECOMMEND, ledger_id=1),
            self._row("推奨でGO", ledger_id=2),
            self._row("推奨でGO", prior=RECOMMEND, ledger_id=3),
        ]
        evidence = [("assistant", RECOMMEND), ("user", "推奨でGO")]
        r = self._imprint(rows, evidence)
        self.assertEqual(self._ids(r), [("assistant", RECOMMEND, 1), ("user", "推奨でGO", 2)])
        self.assertEqual(r["seed"]["strength"], 2)
        # turn_index の往復で立たなくすると、後の出現で立つ
        rows[1] = self._row("別件です", ledger_id=2)
        r = self._imprint(rows, evidence)
        self.assertEqual(self._ids(r), [("assistant", RECOMMEND, 3), ("user", "推奨でGO", 3)])

    def test_second_span_at_turn_index_wins_over_first_span_later(self):
        rows = [
            self._row("どうしますか", self.A, ledger_id=1),
            self._row("別件です", self.B, ledger_id=2),
            self._row("推奨でGO", ledger_id=3),
            self._row("推奨でGO", prior=self.A, ledger_id=4),
        ]
        evidence = [("assistant", self.A), ("assistant", self.B), ("user", "推奨でGO")]
        self.assertEqual(self._pair(rows, evidence), (2, 2))
        r = self._imprint(rows, evidence)
        self.assertEqual(self._ids(r), [("assistant", self.A, 1), ("assistant", self.B, 2), ("user", "推奨でGO", 3)])
        # 2 本目が無ければ 1 本目が後の出現で立つ
        self.assertEqual(self._pair(rows, [("assistant", self.A), ("user", "推奨でGO")]), (1, 3))

    def test_later_occurrence_still_needs_topic(self):
        evidence = [("assistant", self.PLAIN), ("user", "推奨でGO")]
        rows = [
            self._row("推奨でGO", self.PLAIN, ledger_id=1),
            self._row("案3 の SQLite の話です", ledger_id=2),
            self._row("推奨でGO", prior=self.PLAIN, ledger_id=3),
        ]
        self.assertIsNone(self._pair(rows, evidence))
        self.assertEqual(self._imprint(rows, evidence)["kind"], "性向")
        rows[2] = self._row("推奨でGO", prior="案3 の SQLite です。" + self.PLAIN, ledger_id=3)
        self.assertEqual(self._pair(rows, evidence), (1, 2))

    def test_later_occurrence_still_needs_approval(self):
        evidence = [("assistant", RECOMMEND), ("user", "推奨でGO")]
        rows = self._split_rows()
        rows[2] = self._row("推奨でGO でいい？", prior=RECOMMEND, ledger_id=3)
        self.assertIsNone(self._pair(rows, evidence))
        self.assertEqual(self._imprint(rows, evidence)["kind"], "性向")
        rows[2] = self._row("推奨でGO", prior=RECOMMEND, ledger_id=3)
        self.assertEqual(self._pair(rows, evidence), (1, 2))

    def test_plant_precheck_repoints_both_spans_like_imprint(self):
        rows = [
            self._row("どうしますか", RECOMMEND, ledger_id=1),
            self._row("推奨でGO", prior=RECOMMEND, ledger_id=2),
        ]
        gate = engine._gate_window(rows)
        proposal = _proposal([("assistant", RECOMMEND), ("user", "推奨でGO")])
        seen = []
        real = alaya._window_project

        def spy(window, turn_indexes):
            seen.append(set(turn_indexes))
            return real(window, turn_indexes)

        with mock.patch.object(alaya, "_window_project", spy):
            self.assertIsNone(alaya.plant_precheck(gate, proposal))
            self.assertEqual(seen, [{1}])
            del seen[:]
            self.assertEqual(self.store.imprint(gate, proposal)["kind"], "決定")
            self.assertEqual(seen[0], {1})

    def test_random_against_old_implementation(self):
        rng = random.Random(22)
        quotes = [self.A, self.PLAIN]
        bodies = ["了解です", self.A, self.PLAIN, "案3 の SQLite の件。" + self.PLAIN, self.A + self.PLAIN]
        users = ["推奨でGO", "推奨でGO", "GO", "どうしますか", "別件です", "推奨でGO でいい？"]
        same = new_only = 0
        for n in range(6000):
            rows = [
                self._row(
                    rng.choice(users), rng.choice(bodies),
                    prior=rng.choice([None, None, rng.choice(bodies)]), ledger_id=k + 1,
                    project=rng.choice([PROJ, PROJ, PROJ, "/proj/other"]),
                )
                for k in range(rng.randint(2, 5))
            ]
            seats = rng.choice([None, [rng.choice("sssst") for _ in rows]])
            evidence = [("assistant", q) for q in rng.sample(quotes, rng.randint(1, 2))]
            evidence.append(("user", rng.choice(["推奨でGO", "GO"])))
            gate = engine._gate_window(rows)
            d = sansho.evaluate_proposal(_proposal(evidence), gate)
            spans, conds = d.get("spans") or [], d.get("grounded_conditions") or []
            old = _old_approval_pair(spans, conds, gate, seats)
            new = alaya._approval_pair(spans, conds, gate, seats)
            if old is not None:
                same += 1
                self.assertEqual(new, old, n)
                continue
            if new is None:
                continue
            new_only += 1
            pos, row, a_pos, a_row = alaya._approval_pair_sites(spans, conds, gate, seats)
            self.assertEqual((pos, row), new, n)
            seat_of = alaya._seats_of(gate, seats)
            i = spans[a_pos]["turn_index"]
            self.assertNotEqual(a_row, i, n)
            # 引用がその往復に在り、今の条件をその往復で全部満たす
            text = spans[a_pos]["span"]
            self.assertEqual(sansho.classify_sansho(text, gate[a_row].user_text, gate[a_row].assistant_text), "依他起", n)
            moved = dict(spans[a_pos], turn_index=a_row)
            self.assertEqual(_old_approval_pair([moved, spans[pos]], conds, gate, seats), (1, row), n)
            # 対の 2 本は、もとの往復と同じ座・同じ project
            self.assertEqual({seat_of[i]}, {seat_of[a_row], seat_of[row]}, n)
            self.assertEqual({gate[i].project}, {gate[a_row].project, gate[row].project}, n)
            # span の順 -> 窓の順で最初に立つ出現
            for p, sp in enumerate(spans[: a_pos + 1]):
                if sp["sansho"] != "依他起":   # 接地しない span は turn_index が無い
                    continue
                at = sp["turn_index"]
                for m in range(a_row if p == a_pos else len(gate)):
                    if m == at or seat_of[m] != seat_of[at] or gate[m].project != gate[at].project:
                        continue
                    if sansho.classify_sansho(sp["span"], gate[m].user_text, gate[m].assistant_text) != "依他起":
                        continue
                    earlier = [dict(sp, turn_index=m)] + [u for u in spans if u["sansho"] == "圓成實"]
                    self.assertIsNone(_old_approval_pair(earlier, conds, gate, seats), (n, p, m))
        self.assertGreaterEqual(same, 50)
        self.assertGreaterEqual(new_only, 50)


if __name__ == "__main__":
    unittest.main()
