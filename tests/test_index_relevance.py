"""Issue #28: 索引 ③ の関わりは 利用者の言 + 縁、同点は後に植わったものが先 (spec 2026-12-23-index-relevance-design)。

LLM なし。テストが消すのは `tempfile.mkdtemp` で自作した tmp だけ。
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
from raiya.sansho import ObservedTurn  # noqa: E402
from tests.test_trial_kind import _prop  # noqa: E402

PROJ = "/p"


def _seed(i, conds=None, span="逐語です", sansho="圓成實", strength=1, kind="決定", evidences=None):
    conds = ["甲%d" % i, "乙%d" % i] if conds is None else conds   # 縁が重なると群に畳まれるので種子ごとに分ける
    ev = evidences if evidences is not None else [{"life": 1, "source": "user", "span": span, "ledger_id": None}]
    return {"id": i, "content": "種子%d" % i, "strength": strength, "conditions": conds,
            "polarity": "無記", "sansho": sansho, "kind": kind, "project": PROJ, "superseded_by": None, "withdrawn": None,
            "evidences": ev, "history": [], "planted_at": 1, "last_fired": None, "fire_count": 0, "miss_streak": 0}


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="idxrel28_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.eng = MemoryEngine(state_dir=self.tmp, new_life=False)

    def index_ids(self, text):
        r = self.eng.explain_recall(text, project=PROJ)
        return [x["id"] if isinstance(x, dict) else x for x in r["index"]]

    def order(self, seeds, text, **kw):
        """手組みの種子の ③ の並び (in-memory だけ。保存しない)。"""
        self.eng.alaya.state["seeds"] = seeds
        plan = self.eng.alaya._inject_index_plan(PROJ, True, kw.pop("limit", alaya.INDEX_MAX), frozenset(), input_text=text)
        return [s["id"] for s, _ in plan["entries"]]

    def observed(self, action, observation, proposal):
        r = self.eng.imprint([ObservedTurn("", action, observation)], [proposal], project=PROJ)[0]
        self.assertTrue(r.get("is_new"), r)
        self.assertEqual(r["kind"], proposal["kind"], r)
        return r["seed"]["id"]

    def plant_trials(self, n=15):
        ids = []
        for i in range(1, n + 1):
            act = "pytest tests/zeta{:02d}.py".format(i)
            res = "KeyError: 'k{:02d}'".format(i)
            ids.append(self.observed(act + " を走らせた", "1 failed: " + res, _prop(
                spans=(act, res), content="{} は {} で落ちる".format(act, res), conds=["zeta{:02d}".format(i)])))
        return ids


class TestTrialReach(_Base):
    def test_named_condition_puts_that_trial_first(self):
        ids = self.plant_trials()
        for n in (15, 1):
            with self.subTest(n=n):
                got = self.index_ids("zeta{:02d} を直して".format(n))
                self.assertEqual(got[0], ids[n - 1])
                self.assertEqual(len(got), alaya.INDEX_KIND_LIMITS["試行"])

    def test_unnamed_input_lists_the_newest_ten(self):
        ids = self.plant_trials()
        for text in ("別の話です", ""):
            with self.subTest(text=text):
                self.assertEqual(self.index_ids(text), list(reversed(ids))[:10])

    def test_explain_equals_recall(self):
        ids = self.plant_trials()
        text = "zeta03 を直して"
        ex = self.eng.explain_recall(text, project=PROJ)
        rc = self.eng.recall(text, project=PROJ)
        self.assertEqual(ex["index"], rc["index"])
        self.assertEqual(ex["narrative"], rc["narrative"])
        self.assertEqual([s["id"] for s in rc["index"]], [ids[2]] + [i for i in reversed(ids) if i != ids[2]][:9])


class TestPlaceReach(_Base):
    def test_place_without_user_span_is_reached_by_condition(self):
        ids = []
        for i in range(22):   # 狙う 11 件目は、古い 10 件にも新しい 10 件にも入らない
            w = "locw{:02d}".format(i)
            path = os.path.join(self.tmp, w + ".csv")   # path がこの機械に在るときだけ休眠しない
            with open(path, "w"):
                pass
            ids.append(self.observed(w + " を書いた", "wrote " + path, _prop(
                spans=(path,), content="{}は {}".format(w, path), conds=[w], kind="所在")))
        for seed in self.eng.alaya.list_seeds():
            self.assertFalse(alaya.has_user_span(seed), seed)
        got = self.index_ids("locw10 はどこ")
        self.assertEqual(got[0], ids[10])
        self.assertEqual(len(got), alaya.INDEX_KIND_LIMITS["所在"])


class TestApprovalOnlyText(_Base):
    def test_approval_only_input_does_not_lift_a_seed_holding_the_word(self):
        older = _seed(1, ["A01案"], span="推奨設定は A01案 にする")
        newer = _seed(2, ["B02案"], span="B02案 にする")
        self.assertEqual(self.order([older, newer], "推奨でGO"), [2, 1])
        self.assertEqual(self.order([older, newer], "推奨はどれ"), [1, 2])   # 承認だけの言でなければ語は効く

    def test_approval_only_user_span_is_measured_without_approval_words(self):
        approved = _seed(1, ["x01"], span="推奨でGO")
        newer = _seed(2, ["x02"], span="ほかの逐語")
        self.assertEqual(alaya._index_relevance(approved, {"推奨"}), 0)
        self.assertEqual(self.order([approved, newer], "推奨はどれ"), [2, 1])

    def test_remainder_of_approval_only_text_still_counts(self):
        approved = _seed(1, ["x01"], span="推奨どおりでデータベース")
        newer = _seed(2, ["x02"], span="ほかの逐語")
        self.assertTrue(alaya._is_approval_text("推奨どおりでデータベース"))
        self.assertEqual(alaya._index_relevance(approved, {"データベース"}), 6)
        self.assertEqual(self.order([approved, newer], "推奨どおりでデータベース"), [1, 2])


    def test_approval_word_between_runs_does_not_join_them(self):
        older = _seed(1, ["x01"], span="先に実装する")
        newer = _seed(2, ["x02"], span="ほかの逐語")
        for text in ("移行推奨で実装", "移行OK実装推奨で"):   # 承認の語の形と相伴語の形
            with self.subTest(side="input", text=text):
                self.assertTrue(alaya._is_approval_text(text))
                self.assertEqual(alaya._input_runs(alaya._without_approval(text)), {"移行", "実装"})
                self.assertEqual(self.order([older, newer], text), [1, 2])
            with self.subTest(side="span", text=text):
                seed = _seed(3, ["x03"], span=text)
                self.assertEqual(alaya._index_relevance(seed, {"移行実装"}), 0)
                self.assertEqual(alaya._index_relevance(seed, {"移行", "実装"}), 4)
        for text in ("推奨でGO", "推奨でOK"):
            with self.subTest(text=text):
                self.assertEqual(alaya._input_runs(alaya._without_approval(text)), set())


class TestRelevanceSources(_Base):
    PAIR_EVIDENCES = [
        {"source": "assistant", "span": "推奨: 案3 で SQLite を使う。", "ledger_id": 1},
        {"source": "user", "span": "推奨でGO", "ledger_id": 2},
    ]

    def test_approval_pair_is_reached_by_condition_only(self):
        pair = _seed(1, ["データベース", "案3"], sansho="依他起", evidences=self.PAIR_EVIDENCES)
        newer = _seed(2, ["x02"], sansho="依他起", span="ほかの逐語")
        self.assertTrue(alaya.approval_only(pair))
        self.assertEqual(alaya._index_relevance(pair, {"sqlite"}), 0)
        self.assertEqual(alaya._index_relevance(pair, {"データベース"}), 6)
        self.assertEqual(self.order([pair, newer], "SQLite の件"), [2, 1])
        self.assertEqual(self.order([pair, newer], "データベース の件"), [1, 2])

    def test_content_is_not_read_and_each_run_counts_once(self):
        seed = _seed(1, ["メッセージキュー", "kafka"], span="メッセージキュー")
        seed["content"] = "ゼータ題"
        self.assertEqual(alaya._index_relevance(seed, {"メッセージキュー", "kafka", "ゼータ題"}), 8 + 5)

    def test_condition_ascii_run_needs_word_start(self):
        seed = _seed(1, ["xkafka"], span="ほかの逐語")
        self.assertEqual(alaya._index_relevance(seed, {"kafka"}), 0)
        seed["conditions"] = ["src/kafka"]
        self.assertEqual(alaya._index_relevance(seed, {"kafka"}), 5)

    def test_broken_shapes_do_not_raise(self):
        runs = {"メッセージキュー"}
        for conds in (None, 5, "メッセージキュー", {"a": 1}, [None, 1, ["メッセージキュー"]]):
            with self.subTest(conds=conds):
                self.assertEqual(alaya._index_relevance({"conditions": conds, "evidences": 5}, runs), 0)
        for evidences in (None, 5, "s", [None, 1]):
            with self.subTest(evidences=evidences):
                self.assertEqual(
                    alaya._index_relevance({"conditions": ["メッセージキュー", 1], "evidences": evidences}, runs), 8)


class TestTieNewestFirst(_Base):
    def test_equal_seeds_come_out_newest_first(self):
        seeds = [_seed(i) for i in (1, 2, 3)]
        for text in (None, "", "無関係な話"):
            with self.subTest(text=text):
                self.assertEqual(self.order(seeds, text), [3, 2, 1])

    def test_strength_class_and_relevance_come_before_the_tie(self):
        for text in (None, "無関係な話"):
            with self.subTest(text=text):
                self.assertEqual(self.order([_seed(1, strength=2), _seed(2), _seed(3)], text), [1, 3, 2])
                self.assertEqual(self.order([_seed(1), _seed(2, sansho="依他起"), _seed(3, sansho="依他起")], text), [1, 3, 2])
        self.assertEqual(self.order([_seed(1, ["ゼータ題", "乙"]), _seed(2), _seed(3)], "ゼータ題は？"), [1, 3, 2])

    def test_dropped_side_is_newest_first_too(self):
        seeds = [_seed(i) for i in range(1, 13)]
        for text in (None, "無関係な話"):
            with self.subTest(text=text):
                self.eng.alaya.state["seeds"] = seeds
                plan = self.eng.alaya._inject_index_plan(PROJ, True, 2, frozenset(), input_text=text)
                self.assertEqual([s["id"] for s, _ in plan["entries"]], [12, 11])
                over = [s["id"] for s, inc, r in plan["verdicts"] if not inc and r == alaya.INDEX_REASON_MAX]
                self.assertEqual(over, list(range(10, 0, -1)))


class TestOtherOrdersUnchanged(_Base):
    def test_germination_keeps_storage_order(self):
        self.eng.alaya.state["seeds"] = [_seed(i, ["資料", "乙"]) for i in range(1, 8)]
        verdicts = self.eng.alaya._germination_verdicts("資料", project=PROJ)
        self.assertEqual([s["id"] for s, fired, _, _ in verdicts if fired], [1, 2, 3, 4, 5])

    def test_consolidation_orders_keep_storage_order(self):
        self.eng.alaya.state["seeds"] = [_seed(i, ["資料%d" % i]) for i in (1, 2, 3)]
        verdicts = self.eng.alaya._index_verdicts(PROJ, "consolidate")
        self.assertEqual([s["id"] for s, inc, _ in verdicts if inc], [1, 2, 3])
        view = self.eng.alaya.consolidation_view({PROJ}, ["資料1 資料2 資料3"])
        self.assertEqual([s["id"] for s in view["related"]], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
