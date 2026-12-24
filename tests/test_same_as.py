"""一つの言から一つの種 段 1「欄と読み」: `same_as` の組と `alaya.current_seeds` (spec 2026-12-23-one-saying-one-seed-impl §1・§2・§5)。

欄を書く処理は段 2 なので、ここでは種子の dict に直に入れて作る。LLM なし。テストが消すのは `tempfile.mkdtemp` で自作した tmp だけ。
"""
import contextlib
import copy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

os.environ["RAIYA_CONFIG"] = ""
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import alaya, inspect_cli, manas, storage  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from raiya.ledger import LedgerTurn  # noqa: E402
from raiya.sansho import Turn  # noqa: E402
from raiya.snapshot import write_state  # noqa: E402
from tests._state_fixture import clear_state, ro  # noqa: E402

PROJ = "/p"


def _ev(ledger_id, span="逐語です", source="user", life=1):
    return {"life": life, "source": source, "span": span, "ledger_id": ledger_id}


def _seed(i, conds=None, span=None, sansho="圓成實", strength=1, kind="決定", evidences=None, **extra):
    conds = ["甲%d" % i, "乙%d" % i] if conds is None else conds   # 縁が重なると群に畳まれるので種子ごとに分ける
    if evidences is None:
        evidences = [_ev(i, span or "逐語%d です" % i, "user" if sansho == "圓成實" else "assistant")]
    seed = {"id": i, "content": "種子%d" % i, "strength": strength, "conditions": list(conds),
            "polarity": "無記", "sansho": sansho, "kind": kind, "project": PROJ, "superseded_by": None,
            "evidences": evidences, "history": [], "planted_at": 1, "last_fired": None, "fire_count": 0,
            "miss_streak": 0}
    seed.update(extra)
    return seed


def _by_id(seeds):
    return {s["id"]: s for s in seeds}


def _ids(seeds):
    return [s["id"] for s in seeds]


def _store(seeds, life=3):
    store = alaya.AlayaStore()
    store.state["seeds"] = seeds
    store.state["life"] = life
    store.state["next_id"] = max(s["id"] for s in seeds) + 1
    return store


def _view(seeds):
    return _by_id(alaya.current_seeds(seeds))


class TestCurrentSeeds(unittest.TestCase):
    """純関数 `current_seeds`。"""

    def test_no_group_returns_the_original_dicts_in_order(self):
        seeds = [_seed(2), _seed(1), _seed(3)]
        out = alaya.current_seeds(seeds)
        self.assertEqual(len(out), 3)
        for a, b in zip(out, seeds):
            self.assertIs(a, b)

    def test_ungrouped_seeds_stay_originals_beside_a_group(self):
        seeds = [_seed(1), _seed(2, same_as=1), _seed(3)]
        out = alaya.current_seeds(seeds)
        self.assertEqual(_ids(out), [2, 3])
        self.assertIsNot(out[0], seeds[1])
        self.assertIs(out[1], seeds[2])

    def test_pair_newer_represents_with_summed_strength_and_input_untouched(self):
        seeds = [_seed(1, strength=2), _seed(2, same_as=1)]
        before = copy.deepcopy(seeds)
        out = alaya.current_seeds(seeds)
        self.assertEqual(_ids(out), [2])
        self.assertEqual(out[0]["strength"], 3)
        self.assertEqual(out[0]["content"], "種子2")
        self.assertEqual([e["ledger_id"] for e in out[0]["evidences"]], [1, 2])
        self.assertEqual(seeds, before)

    def test_chain_of_three_is_one_group(self):
        seeds = [_seed(1), _seed(2, same_as=1), _seed(3, same_as=2)]
        out = alaya.current_seeds(seeds)
        self.assertEqual(_ids(out), [3])
        self.assertEqual(out[0]["strength"], 3)

    def test_representative_is_stronger_class_and_placed_at_its_position(self):
        seeds = [_seed(5), _seed(1), _seed(2, sansho="依他起", same_as=1)]
        out = alaya.current_seeds(seeds)
        self.assertEqual(_ids(out), [5, 1])
        self.assertEqual(out[1]["sansho"], "圓成實")

    def test_same_class_larger_id_wins_regardless_of_position(self):
        seeds = [_seed(7, same_as=3), _seed(3)]
        self.assertEqual(_ids(alaya.current_seeds(seeds)), [7])

    def test_evidences_order_is_by_id_with_representative_last(self):
        # 代表が 圓成實 なら員の assistant の根拠は写しに入らないので (§9.9)、員は利用者の根拠で並びを見る
        seeds = [_seed(3, sansho="依他起", same_as=1, evidences=[_ev(3)]), _seed(1),
                 _seed(2, sansho="依他起", same_as=1, evidences=[_ev(2)])]
        rep = _view(seeds)[1]
        self.assertEqual([e["ledger_id"] for e in rep["evidences"]], [2, 3, 1])

    def test_same_round_is_counted_once(self):
        seeds = [
            _seed(1, strength=2, evidences=[_ev(10), _ev(11)]),
            _seed(2, strength=2, same_as=1, evidences=[_ev(11), _ev(12)]),
        ]
        self.assertEqual(_view(seeds)[2]["strength"], 3)

    def test_already_counted_rounds_never_push_a_share_below_zero(self):
        seeds = [
            _seed(1, strength=2, evidences=[_ev(10), _ev(11)]),
            _seed(2, strength=1, same_as=1, evidences=[_ev(10), _ev(11)]),
        ]
        self.assertEqual(_view(seeds)[2]["strength"], 2)

    def test_echo_member_adds_neither_strength_nor_evidence(self):   # spec 2026-12-23-one-saying-one-seed-impl §9.15
        seeds = [_seed(1, strength=2), _seed(2, strength=5, same_as=1, same_as_echo=True), _seed(3, same_as=1)]
        rep = _view(seeds)[3]
        self.assertEqual(rep["strength"], 3)
        self.assertEqual([e["ledger_id"] for e in rep["evidences"]], [1, 3])

    def test_newer_echo_member_is_not_the_representative(self):   # §9.15: 復唱でない員が在れば復唱の員は代表にしない
        seeds = [_seed(1, strength=2), _seed(2, strength=5, same_as=1, same_as_echo=True)]
        self.assertEqual([(i, s["strength"]) for i, s in _view(seeds).items()], [(1, 2)])

    def test_withdrawn_non_representative_is_not_counted(self):
        seeds = [_seed(1, strength=2, withdrawn={"by": "x"}), _seed(2, same_as=1)]
        rep = _view(seeds)[2]
        self.assertEqual(rep["strength"], 1)
        self.assertEqual([e["ledger_id"] for e in rep["evidences"]], [2])

    def test_superseded_non_representative_is_not_counted(self):
        seeds = [_seed(1, strength=2, superseded_by=9), _seed(2, same_as=1)]
        self.assertEqual(_view(seeds)[2]["strength"], 1)

    def test_withdrawn_representative_keeps_its_fields_and_no_old_member_returns(self):
        seeds = [_seed(1), _seed(2, same_as=1, withdrawn={"by": "x"})]
        out = alaya.current_seeds(seeds)
        self.assertEqual(_ids(out), [2])
        self.assertEqual(out[0]["withdrawn"], {"by": "x"})

    def test_superseded_representative_keeps_its_fields(self):
        seeds = [_seed(1), _seed(2, same_as=1, superseded_by=9)]
        out = alaya.current_seeds(seeds)
        self.assertEqual(_ids(out), [2])
        self.assertEqual(out[0]["superseded_by"], 9)

    def test_seeds_before_drops_older_members(self):
        replaced = [{"reason": "superseded", "life": 1, "seeds_before": 3}]
        seeds = [_seed(1, strength=4), _seed(2, same_as=1, strength=2, history=replaced), _seed(3, same_as=2)]
        rep = _view(seeds)[3]
        self.assertEqual(rep["strength"], 3)   # #1 は境より前。境を持つ #2 は数える
        self.assertEqual([e["ledger_id"] for e in rep["evidences"]], [2, 3])

    def test_seeds_before_uses_the_largest_boundary(self):
        def replaced(n):
            return [{"reason": "superseded", "life": 1, "seeds_before": n}]

        seeds = [_seed(1, history=replaced(2)), _seed(2, same_as=1), _seed(3, same_as=1, history=replaced(4)),
                 _seed(4, same_as=1)]
        self.assertEqual(_view(seeds)[4]["strength"], 2)   # #3 (境の持ち主) と #4

    def test_member_before_the_boundary_never_represents(self):
        # 三性の強い #1 でも境より前なら代表にならない。候補は境以後の員と境の持ち主だけ (spec §2)
        replaced = [{"reason": "superseded", "life": 1, "seeds_before": 9}]
        seeds = [_seed(1), _seed(2, sansho="依他起", same_as=1, history=replaced)]
        out = alaya.current_seeds(seeds)
        self.assertEqual(_ids(out), [2])
        self.assertEqual(out[0]["strength"], 1)

    def replaced_rep(self, rep_old_source="user", member_extra=None, **rep_extra):
        """代表 #2 が 1 度置き換えを経た組。代表の根拠 = 往復 20 (前の世代)・21 (今の世代)、員 #1 = 往復 10。"""
        history = [{"reason": "superseded", "life": 2, "evidences_before": 1, "content": "旧", "sansho": "圓成實",
                    "conditions": ["甲2", "乙2"]}]
        rep_ev = [_ev(20, "古い言です", rep_old_source, life=1), _ev(21, "新しい言です", life=2)]
        member = dict({"evidences": [_ev(10, "仲間の言です", life=1)]}, **(member_extra or {}))
        return [_seed(1, **member), _seed(2, same_as=1, evidences=rep_ev, history=history, **rep_extra)]

    def test_evidences_order_keeps_the_representatives_boundary(self):
        seeds = self.replaced_rep()
        history = copy.deepcopy(seeds[1]["history"])
        rep = _view(seeds)[2]
        self.assertEqual([e["ledger_id"] for e in rep["evidences"]], [20, 10, 21])
        self.assertEqual(rep["history"], history)
        self.assertEqual([e["ledger_id"] for e in alaya.current_generation_evidences(rep)], [10, 21])

    def test_previous_saying_is_the_representatives_own(self):
        rep = _view(self.replaced_rep())[2]
        self.assertIn("前の言 (往復 20): 古い言です", manas._previous_saying(rep))

    def test_member_words_never_become_the_previous_saying(self):
        # 実際に起きる形: 値が替わる置き換えは `seeds_before` を持つので、数える員は置き換えより後に植わったもの (life もそれ以降)。
        # 代表の前の世代に user の言が無くても、員の言は「前の言」にならない
        history = [{"reason": "superseded", "life": 2, "seeds_before": 3, "evidences_before": 1}]
        rep_ev = [_ev(20, "古い推定", "assistant", life=1), _ev(21, "新しい言です", life=2)]
        seeds = [_seed(2, evidences=rep_ev, history=history),
                 _seed(3, sansho="依他起", same_as=2, evidences=[_ev(30, "仲間の言です", life=3)])]
        rep = _view(seeds)[2]
        self.assertEqual(manas._previous_saying(rep), "")
        self.assertEqual([e["ledger_id"] for e in rep["evidences"]], [20, 30, 21])

    def test_member_previous_generation_is_left_out(self):
        history = [{"reason": "superseded", "life": 1, "evidences_before": 1}]
        member = {"evidences": [_ev(8, "員の古い言"), _ev(10, "仲間の言です")], "history": history}
        rep = _view(self.replaced_rep(member_extra=member))[2]
        self.assertEqual([e["ledger_id"] for e in rep["evidences"]], [20, 10, 21])

    def test_rounds_are_compared_within_current_generations_only(self):
        def replaced():
            return [{"reason": "superseded", "life": 1, "evidences_before": 1}]

        # 代表の前の世代の往復 5 は、員の往復 5 と重ねて引かない
        seeds = [_seed(1, evidences=[_ev(5)]), _seed(2, same_as=1, evidences=[_ev(5), _ev(6)], history=replaced())]
        self.assertEqual(_view(seeds)[2]["strength"], 2)
        # 員の前の世代の往復 6 は、代表の往復 6 と重ねて引かない
        seeds = [_seed(1, evidences=[_ev(6), _ev(7)], history=replaced()), _seed(2, same_as=1, evidences=[_ev(6)])]
        self.assertEqual(_view(seeds)[2]["strength"], 2)

    def test_member_user_words_count_for_the_threshold_of_a_replaced_representative(self):
        said = "MySQL ではなく Redis"
        history = [{"reason": "superseded", "life": 2, "evidences_before": 1}]
        rep = _seed(2, sansho="依他起", same_as=1, history=history,
                    evidences=[_ev(20, "古い推定", "assistant"), _ev(21, "新しい推定", "assistant")])
        member = _seed(1, sansho="依他起", evidences=[_ev(10, said)])
        store = _store([member, rep])
        view = _view(store.state["seeds"])[2]
        self.assertEqual(store._threshold(view), 1)

    def test_invalid_evidences_before_still_reads_everything_as_current(self):
        for bad in (3, -1, True, "1", None):   # 3 = 代表の件数 (1) より大きい (写しの件数には収まる)
            history = [{"reason": "superseded", "life": 2, "evidences_before": bad}]
            seeds = [_seed(1), _seed(2, same_as=1), _seed(3, same_as=1, history=history)]
            rep = _view(seeds)[3]
            self.assertEqual(len(alaya.current_generation_evidences(rep)), 3, repr(bad))
            self.assertIsNone(manas._previous_generation(rep), repr(bad))
            self.assertEqual(seeds[2]["history"][0]["evidences_before"], bad)

    def test_broken_same_as_is_ignored(self):
        for bad in (99, 2, True, "1", 1.0, None, [1], {"id": 1}):
            seeds = [_seed(1), _seed(2, same_as=bad)]
            out = alaya.current_seeds(seeds)
            self.assertEqual(len(out), 2, repr(bad))
            self.assertIs(out[1], seeds[1], repr(bad))

    def test_member_without_int_id_is_not_grouped(self):
        odd = _seed(2, same_as=1)
        odd["id"] = "x"
        seeds = [_seed(1), odd]
        self.assertEqual(len(alaya.current_seeds(seeds)), 2)

    def test_cycle_is_one_group_without_error(self):
        seeds = [_seed(1, same_as=3), _seed(2, same_as=1), _seed(3, same_as=2)]
        out = alaya.current_seeds(seeds)
        self.assertEqual(_ids(out), [3])
        self.assertEqual(out[0]["strength"], 3)


class TestImprintThroughCurrentSeeds(unittest.TestCase):
    """imprint の相手選び: 写しで判じ、元の種子に書く。"""

    TEXT = "キャッシュは Redis で行く。"
    CONDS = ["Redis", "キャッシュ"]

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sameas_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def engine(self, seeds):
        clear_state(self.tmp)
        write_state(self.tmp, {"seeds": seeds, "alaya_meta": {"life": 3}})
        return MemoryEngine(state_dir=self.tmp, new_life=False)

    def rows(self):
        with ro(self.tmp) as conn:
            return {d["id"]: d for d in (json.loads(b) for (b,) in conn.execute("SELECT body FROM seeds ORDER BY pos"))}

    def pair(self, **rep_extra):
        return [
            _seed(1, self.CONDS, strength=2, content="キャッシュは Redis", span=self.TEXT),
            _seed(2, self.CONDS, content="キャッシュは Redis", span=self.TEXT, same_as=1, **rep_extra),
        ]

    def propose(self, eng, **extra):
        proposal = {"content": "キャッシュは Redis", "conditions": list(self.CONDS), "polarity": "無記", "kind": "決定",
                    "evidence": [{"source": "user", "span": self.TEXT}]}
        proposal.update(extra)
        return eng.imprint([Turn(user_text=self.TEXT, assistant_text="了解")], [proposal], project=PROJ)[0]

    def test_replaced_representative_with_weaker_class_stays_shown(self):
        # 逐語の代表 #1 が推定の提案で置き換わって 依他起 に下がっても、古い員 #2 は代表にならない
        conds = ["保存先", "MySQL"]
        store = _store([
            _seed(1, conds, content="保存先は MySQL で行く", span="保存先は MySQL で行く"),
            _seed(2, conds, sansho="依他起", content="保存先は MySQL の見込み", same_as=1),
        ])
        said, answer = "保存先は MySQL ではなく Redis にする。", "保存先を Redis に切り替えます。"
        proposal = {"content": "保存先は Redis に切り替える", "conditions": ["保存先", "Redis"], "polarity": "無記",
                    "kind": "決定", "action": "supersede", "target_id": 1,
                    "evidence": [{"source": "user", "span": said}, {"source": "assistant", "span": answer}]}
        r = store.imprint(LedgerTurn(user_text=said, assistant_text=answer, project=PROJ), proposal)
        self.assertTrue(r.get("superseded"), r["reason"])
        seeds = store.state["seeds"]
        self.assertEqual(seeds[0]["sansho"], "依他起")
        self.assertEqual(seeds[0]["history"][-1]["seeds_before"], 3)   # 置き換えの時点の next_id (§9.7)
        out = alaya.current_seeds(seeds)
        self.assertEqual([(x["id"], x["content"]) for x in out], [(1, "保存先は Redis に切り替える")])
        # 取り下げると組の全体が出ない
        seeds[0]["withdrawn"] = {"by": "人", "reason": "r"}
        self.assertEqual(_ids(alaya.current_seeds(seeds)), [1])
        self.assertEqual([v[0]["id"] for v in store._germination_verdicts("保存先", project=PROJ) if v[1]], [])
        seeds[0]["withdrawn"] = None
        # 境以後に植わった員は新しい代表になれる
        newer = seeds + [_seed(3, conds, sansho="依他起", content="保存先は Redis の後の言", same_as=1)]
        self.assertEqual(_ids(alaya.current_seeds(newer)), [3])

    def test_settled_match_reads_representative_only(self):
        # 後ろの員 (圓成實) とだけ content が同じ 依他起 の提案は settled_match に当たらず、次の段へ進んで植わる
        content = "キャッシュは Redis"
        said = "キャッシュは Redis の予定だ。"
        store = _store([
            _seed(1, self.CONDS, kind="性向", content=content, span=self.TEXT),
            _seed(2, self.CONDS, kind="性向", content="監視は Grafana で見る", span=self.TEXT, same_as=1),
        ])
        proposal = {"content": content, "conditions": list(self.CONDS), "polarity": "無記", "kind": "性向",
                    "evidence": [{"source": "assistant", "span": said}]}
        r = store.imprint(LedgerTurn(user_text="どうする？", assistant_text=said, project=PROJ), proposal)
        self.assertNotIn("settled_match", r, r["reason"])
        self.assertTrue(r.get("is_new"), r["reason"])

    def test_request_echo_new_skips_excluded_representative(self):
        # 部分交代の門で倒した target が組の代表 (写し) で注入済みでも、R'-new の相手にしない
        conds = ["SQLite", "Slack"]
        rep_ev = [_ev(2, "保存は SQLite にする。"), _ev(3, "通知は Slack にする。")]
        store = _store([
            _seed(1, conds, sansho="依他起", content="前の案"),
            _seed(2, conds, sansho="依他起", content="保存と通知の決め", evidences=rep_ev, same_as=1),
        ])
        said, answer = "前の案ではなくそれで頼む。", "保存は SQLite、通知は Slack で行きます。"
        proposal = {"content": "保存は SQLite、通知は Slack", "conditions": list(conds), "polarity": "無記", "kind": "決定",
                    "action": "supersede", "target_id": 2,
                    "evidence": [{"source": "user", "span": said}, {"source": "assistant", "span": answer}]}
        window = LedgerTurn(user_text=said, assistant_text=answer, project=PROJ)
        r = store.imprint(window, proposal, injected_by_turn={0: {2}})
        self.assertIn("部分交代", r["reason"])
        self.assertNotIn("echo_match", r, r["reason"])
        self.assertTrue(r.get("is_new"), r["reason"])

    def test_reinforce_of_back_member_joins_the_representative(self):
        eng = self.engine(self.pair())
        r = self.propose(eng, action="reinforce", target_id=1)
        self.assertEqual((r["seed"]["id"], r["same_as"]), (3, 2))   # 組の後ろの員を指しても代表に読み替える
        rows = self.rows()
        self.assertEqual((rows[1]["strength"], rows[2]["strength"], rows[3]["same_as"]), (2, 1, 2))
        self.assertEqual(len(rows[1]["evidences"]), 1)
        self.assertEqual(len(rows[2]["evidences"]), 1)

    def test_unnamed_proposal_is_not_merged_into_the_group(self):
        eng = self.engine(self.pair())
        r = self.propose(eng)
        self.assertEqual(r["seed"]["id"], 3)
        rows = self.rows()
        self.assertEqual((rows[1]["strength"], rows[2]["strength"]), (2, 1))
        self.assertNotIn("same_as", rows[3])

    def test_supersede_of_back_member_rewrites_stored_representative_only(self):
        eng = self.engine(self.pair())
        r = self.propose(eng, action="supersede", target_id=1, content="キャッシュは Redis に変える")
        self.assertTrue(r.get("superseded"), r)
        rows = self.rows()
        self.assertEqual(rows[1]["content"], "キャッシュは Redis")
        self.assertEqual(rows[1]["history"], [])
        self.assertIsNone(rows[1]["superseded_by"])
        rep = rows[2]
        self.assertEqual(rep["content"], "キャッシュは Redis に変える")
        self.assertEqual(rep["strength"], 1)
        entry = rep["history"][-1]
        self.assertEqual(entry["strength"], 1)          # 組の和 (3) でなく、この行の強さ
        self.assertEqual(entry["evidences_before"], 1)  # 写しの件数 (2) でなく、この行の件数
        self.assertEqual(len(rep["evidences"]), 2)

    def test_horizontal_supersede_writes_the_stored_representative(self):
        other = _seed(9, self.CONDS, content="キャッシュは Redis を使わない", span=self.TEXT)
        eng = self.engine(self.pair() + [other])
        r = self.propose(eng, action="supersede", target_id=9, content="キャッシュは Redis")
        self.assertEqual(r["also_superseded"], [2])
        rows = self.rows()
        self.assertEqual(rows[2]["superseded_by"], 9)
        self.assertIsNone(rows[1]["superseded_by"])
        self.assertEqual(rows[2]["strength"], 1)
        self.assertEqual(len(rows[2]["evidences"]), 1)

    def check_injected_back_member(self, window_project, note):
        said = "Redis のキャッシュを使う。"
        seeds = [
            _seed(1, self.CONDS, kind="性向", sansho="依他起", content="キャッシュは Redis", span=said),
            _seed(2, self.CONDS, kind="性向", sansho="依他起", content="キャッシュは Redis", span=said, same_as=1),
        ]
        store = _store(seeds)
        proposal = {"content": "キャッシュは Redis", "conditions": list(self.CONDS), "polarity": "無記", "kind": "性向",
                    "evidence": [{"source": "assistant", "span": said}], "action": "reinforce", "target_id": 2}
        window = LedgerTurn(user_text="どうする？", assistant_text=said, project=window_project)
        r = store.imprint(window, proposal, injected_by_turn={0: {1}})
        self.assertEqual(r.get("echo_match"), 2, r)
        self.assertIn(note, r["reason"])
        self.assertEqual([s["strength"] for s in seeds], [1, 1])

    def test_injected_back_member_counts_as_injected_representative_for_r(self):
        self.check_injected_back_member(PROJ, "R: 同 session で注入済みの種子 #2")

    def test_injected_back_member_counts_as_injected_representative_for_ec2(self):
        self.check_injected_back_member(None, "#2")

    def test_twin_shadow_and_target_lookup_use_the_same_view(self):
        # H 自身が組 (#8・#9)。後ろの員 #8 を指す reinforce は代表 #9 に読み替わり、その写しを鍵にした影に当たって双子照合になる
        said = "キャッシュは Redis の予定だ。"
        seeds = [
            _seed(1, self.CONDS, kind="性向", content="キャッシュは Redis", span=self.TEXT),
            _seed(8, self.CONDS, kind="性向", sansho="依他起", content="キャッシュは Redis の予定", span=said),
            _seed(9, self.CONDS, kind="性向", sansho="依他起", content="キャッシュは Redis の予定", span=said, same_as=8),
        ]
        store = _store(seeds)
        proposal = {"content": "キャッシュは Redis の予定", "conditions": list(self.CONDS), "polarity": "無記",
                    "kind": "性向", "evidence": [{"source": "assistant", "span": said}],
                    "action": "reinforce", "target_id": 8}
        window = LedgerTurn(user_text="どうする？", assistant_text=said, project=PROJ)
        r = store.imprint(window, proposal, injected_by_turn=None)
        self.assertEqual(r.get("twin_match"), 9, r)


class TestWithdrawalGateSeesBackMembers(unittest.TestCase):
    """取り下げ照合の門は、取り下げ中の員と、代表が取り下げ中の組の全員も見る (spec §2)。"""

    TEXT = "キャッシュは Redis で行く。"
    CONDS = ["Redis", "キャッシュ"]
    WITHDRAWN = {"by": "人", "reason": "r"}

    def pair(self, member=None, rep=None, rep_content="監視は Grafana で見る", rep_conds=("Grafana", "監視")):
        """員 #1 は提案と同じ言い方、代表 #2 は言い方も縁も違う。"""
        return [
            _seed(1, self.CONDS, span=self.TEXT, **dict({"content": "キャッシュは Redis"}, **(member or {}))),
            _seed(2, list(rep_conds), content=rep_content, same_as=1, **(rep or {})),
        ]

    def imprint(self, seeds, **kwargs):
        store = _store(seeds)
        proposal = {"content": "キャッシュは Redis", "conditions": list(self.CONDS), "polarity": "無記", "kind": "決定",
                    "evidence": [{"source": "user", "span": self.TEXT}]}
        window = LedgerTurn(user_text=self.TEXT, assistant_text="了解", project=PROJ)
        before = copy.deepcopy(seeds)
        r = store.imprint(window, proposal, **kwargs)
        return r, store.state["seeds"], before

    def assert_gated(self, seeds, seed_id):
        r, after, before = self.imprint(seeds)
        self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", seed_id), r["reason"])
        self.assertEqual(after, before)

    def test_withdrawn_back_member_blocks_its_own_wording(self):
        self.assert_gated(self.pair(member={"withdrawn": self.WITHDRAWN}), 1)

    def test_members_of_a_withdrawn_representative_block_and_name_the_representative(self):
        self.assert_gated(self.pair(rep={"withdrawn": self.WITHDRAWN}), 2)

    def test_withdrawn_member_of_a_withdrawn_representative_names_itself(self):
        self.assert_gated(self.pair(member={"withdrawn": self.WITHDRAWN}, rep={"withdrawn": self.WITHDRAWN}), 1)

    def test_tie_with_a_live_representative_goes_by_store_order(self):
        seeds = self.pair(member={"withdrawn": self.WITHDRAWN}, rep_content="キャッシュは Redis", rep_conds=self.CONDS)
        self.assert_gated(seeds, 1)

    def test_closer_live_representative_is_still_the_best_candidate(self):
        seeds = self.pair(member={"withdrawn": self.WITHDRAWN, "content": "キャッシュは Redis に保存する予定", "conditions": ["予定"]},
                          rep_content="キャッシュは Redis", rep_conds=self.CONDS)
        r, _, _ = self.imprint(seeds)
        # 最良が生きた代表なら門に当たらない。併合もしないので自分の種子になる (§9.2)
        self.assertNotIn("withdrawn_match", r)
        self.assertTrue(r.get("is_new"), r["reason"])

    def test_gate_is_off_for_a_human_replacement(self):
        r, after, _ = self.imprint(self.pair(member={"withdrawn": self.WITHDRAWN}), replacement_for=99)
        self.assertTrue(r.get("is_new"), r["reason"])
        self.assertEqual(len(after), 3)

    def test_live_back_member_is_not_a_merge_candidate(self):
        r, after, _ = self.imprint(self.pair())
        self.assertTrue(r.get("is_new"), r["reason"])
        self.assertEqual([x["strength"] for x in after], [1, 1, 1])


class TestReadersUseCurrentSeeds(unittest.TestCase):
    """発芽・索引・群・双子の陰・統合に見せる記録は組の代表だけを読む。"""

    def test_consolidation_view_shows_only_the_representative(self):
        store = _store([_seed(1, ["猫", "犬"]), _seed(2, ["猫", "犬"], same_as=1)])
        view = store.consolidation_view([PROJ], ["猫と犬"])
        self.assertEqual(_ids(view["related"]), [2])
        self.assertEqual(view["groups"], [])

    def test_three_members_show_newest_in_germination_index_and_view(self):
        store = _store([_seed(1, ["猫"]), _seed(2, ["猫"], same_as=1), _seed(3, ["猫"], same_as=2)])
        fired = [v[0] for v in store._germination_verdicts("猫", project=PROJ) if v[1]]
        self.assertEqual(_ids(fired), [3])
        self.assertEqual(fired[0]["strength"], 3)
        self.assertEqual(_ids(store.index(PROJ)), [3])
        self.assertEqual(_ids(store.index(PROJ, purpose="consolidate")), [3])
        self.assertEqual(store.seed_count(PROJ), 1)
        self.assertEqual(_ids(store.consolidation_view([PROJ], ["猫"])["related"]), [3])

    def test_old_member_does_not_form_a_group_or_cast_a_twin_shadow(self):
        # #1 は 2 語を #9 と共有するが、代表 #2 は共有しない = #9 は隠れず、群にもならない
        seeds = [_seed(1, ["猫", "犬"]), _seed(2, ["鳥", "魚"], same_as=1), _seed(9, ["猫", "犬"], sansho="依他起")]
        store = _store(seeds)
        germ = {v[0]["id"]: v for v in store._germination_verdicts("猫と犬", project=PROJ)}
        self.assertNotIn(1, germ)
        self.assertEqual(germ[9][2], alaya.GERMINATION_REASON_STRENGTH)   # 双子 (圓成實 #1) の理由ではない
        verdicts = {s["id"]: r for s, _, r in store._index_verdicts(PROJ, "inject")}
        self.assertIsNone(verdicts[9])
        self.assertEqual(store.consolidation_view([PROJ], ["猫と犬"])["groups"], [])

    def test_estimate_newer_member_does_not_go_before_the_verbatim(self):
        store = _store([
            _seed(1, ["猫"], content="逐語の決定"),
            _seed(2, ["猫"], sansho="依他起", same_as=1, content="推定の決定"),
        ])
        fired = [v[0] for v in store._germination_verdicts("猫", project=PROJ) if v[1]]
        self.assertEqual([(s["id"], s["content"], s["sansho"]) for s in fired], [(1, "逐語の決定", "圓成實")])
        self.assertEqual(_ids(store.index(PROJ)), [1])


class TestEngineRecallWithGroups(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sameas_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def engine(self, seeds):
        clear_state(self.tmp)
        write_state(self.tmp, {"seeds": seeds, "alaya_meta": {"life": 3}})
        return MemoryEngine(state_dir=self.tmp, new_life=False)

    def rows(self):
        with ro(self.tmp) as conn:
            return {d["id"]: d for d in (json.loads(b) for (b,) in conn.execute("SELECT body FROM seeds ORDER BY pos"))}

    def seeds(self, **rep_extra):
        history = [{"reason": "superseded", "life": 1, "content": "昔", "strength": 1, "conditions": ["猫"],
                    "sansho": "圓成實", "evidences_before": 1}]
        return [
            _seed(1, ["猫"], strength=2, evidences=[_ev(1, "猫は一番です")]),
            _seed(2, ["猫"], same_as=1, history=history,
                  evidences=[_ev(2, "猫は二番です"), _ev(3, "猫は三番です")], **rep_extra),
            _seed(3, ["鳥"], same_as=None, evidences=[_ev(4, "鳥は四番です")]),
        ]

    def test_observation_fields_go_to_the_stored_representative_only(self):
        eng = self.engine(self.seeds())
        r = eng.recall("猫", project=PROJ)
        self.assertEqual(_ids(r["seeds"]), [2])
        self.assertEqual(r["seeds"][0]["strength"], 3)
        self.assertEqual((r["seeds"][0]["last_fired"], r["seeds"][0]["fire_count"]), (3, 1))
        rows = self.rows()
        before = _by_id(self.seeds())
        self.assertEqual((rows[2]["last_fired"], rows[2]["fire_count"]), (3, 1))
        self.assertEqual((rows[1]["last_fired"], rows[1]["fire_count"]), (None, 0))
        for i in (1, 2):
            for field in ("strength", "evidences", "history"):
                self.assertEqual(rows[i][field], before[i][field], (i, field))

    def test_germinate_writes_the_stored_representative(self):
        store = _store(self.seeds())
        fired = store.germinate("猫", project=PROJ)
        self.assertEqual(_ids(fired), [2])
        self.assertEqual(fired[0]["fire_count"], 1)
        self.assertEqual(store.state["seeds"][1]["fire_count"], 1)
        self.assertEqual(store.state["seeds"][1]["strength"], 1)
        self.assertEqual(len(store.state["seeds"][1]["evidences"]), 2)

    def test_explain_recall_equals_recall_with_groups(self):
        eng = self.engine(self.seeds() + [_seed(4, ["鳥"], same_as=3)])
        explained = eng.explain_recall("猫と鳥", project=PROJ)
        recalled = eng.recall("猫と鳥", project=PROJ)
        self.assertEqual(_ids(explained["seeds"]), _ids(recalled["seeds"]))
        self.assertEqual(sorted(_ids(recalled["seeds"])), [2, 4])
        self.assertEqual(_ids(explained["index"]), _ids(recalled["index"]))
        self.assertEqual(explained["narrative"], recalled["narrative"])

    def test_withdrawn_representative_hides_the_group_and_restore_brings_it_back(self):
        record = {"by": "人", "at": "2026-12-23T00:00:00+00:00", "reason": "r", "ledger_ids": [], "spans": [], "life": 3}
        eng = self.engine(self.seeds(withdrawn=record))
        r = eng.recall("猫", project=PROJ)
        self.assertEqual((r["seeds"], r["index"]), ([], [self.rows()[3]]))
        eng.restore_seed(2, "人", "戻す")
        self.assertEqual(_ids(eng.recall("猫", project=PROJ)["seeds"]), [2])

    def test_superseded_representative_hides_the_group(self):
        eng = self.engine(self.seeds(superseded_by=3))
        r = eng.recall("猫", project=PROJ)
        self.assertEqual(r["seeds"], [])
        self.assertEqual(_ids(r["index"]), [3])

    def test_recall_casts_twin_shadows_from_the_representative_only(self):
        # #1 は 2 語を #9 と共有するが代表 #2 は共有しない = 想起で #9 は隠れない
        eng = self.engine([_seed(1, ["猫", "犬"]), _seed(2, ["鳥", "魚"], same_as=1), _seed(9, ["猫", "犬"], sansho="依他起")])
        self.assertIn(9, _ids(eng.recall("関係の無い入力", project=PROJ)["index"]))

    def test_public_reads_are_not_grouped(self):
        eng = self.engine(self.seeds())
        self.assertEqual(_ids(eng.inspect_seeds()), [1, 2, 3])
        self.assertEqual(eng.audit()["seed_count"], 3)

    def why(self, seed_id):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(inspect_cli.main(["--state-dir", self.tmp, "why", str(seed_id)]), 0)
        return out.getvalue().split("\n")

    def test_why_shows_same_as_and_echo(self):
        self.engine([_seed(1), _seed(2, same_as=1), _seed(3, same_as=1, same_as_echo=True),
                     _seed(4, same_as=True)])
        self.assertIn("#1 と同じ", self.why(2))
        self.assertIn("#1 の復唱", self.why(3))
        for seed_id in (1, 4):
            self.assertEqual([line for line in self.why(seed_id) if "と同じ" in line or "の復唱" in line], [])


class TestSameAsDirection(unittest.TestCase):
    """`same_as`・`same_as_echo` は既存の行で変わらない (足すのも消すのも不可)。"""

    def violations(self, old, new):
        return storage.seed_direction_violations(storage._canon(old), new)

    def test_add_change_and_remove_are_refused(self):
        for name, value, other in (("same_as", 1, 2), ("same_as_echo", True, False)):
            plain = _seed(3)
            marked = _seed(3, **{name: value})
            self.assertEqual(self.violations(plain, marked), {name}, "add")
            self.assertEqual(self.violations(marked, plain), {name}, "remove")
            self.assertEqual(self.violations(marked, _seed(3, **{name: other})), {name}, "change")
            self.assertEqual(self.violations(marked, copy.deepcopy(marked)), frozenset(), "same")


if __name__ == "__main__":
    unittest.main()
