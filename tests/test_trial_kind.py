"""種類「試行」 (観測の窓でだけ植わる種類。設計書 2026-12-14-seed-kind-registry-design §8・§11 C2)。

観測の窓で、assistant の span (行い) と観測の span (結果) の対が逐語で在るときだけ 試行 として植わる。
人の窓の指示文・スキーマ (`GUIDED_KINDS`)・人の窓の kind (`HUMAN_KINDS`)・類似の併合 (`SIMILARITY_MERGE_KINDS`) は 5 種類のまま。
テストが消すのは `tempfile.mkdtemp` で自作した tmp だけ。engine は `MemoryEngine(state_dir=<自作の tmp>, new_life=False)` で組む。
理由は `" / "` でつながるので、定数は `assertIn` で比べる。
"""
import copy
import itertools
import os
import random
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import alaya  # noqa: E402
from raiya.alaya import (  # noqa: E402
    GUIDED_KINDS, HUMAN_KINDS, INDEX_REASON_MAX, KIND_WINDOW_REFUSED, SIMILARITY_MERGE_KINDS, VALID_KINDS,
)
from raiya.engine import MemoryEngine  # noqa: E402
from raiya.sansho import ObservedTurn, Turn  # noqa: E402

PROJ = "/tmp/proj"
CONDS = ["test_parse", "pytest"]
ACT = "pytest tests/test_parse.py"
RES = "KeyError: 'x'"
CONTENT = "pytest tests/test_parse.py → KeyError: 'x' で落ちる"


def _w1():
    return [ObservedTurn("", "pytest tests/test_parse.py を走らせた", "1 failed: test_parse - KeyError: 'x'")]


def _prop(spans=(ACT, RES), content=CONTENT, conds=CONDS, kind="試行", **kw):
    p = {
        "content": content, "conditions": list(conds), "polarity": "無記", "kind": kind, "action": "new",
        "evidence": [{"source": "assistant", "span": s} for s in spans],
    }
    p.update(kw)
    return p


class _EngineCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.mkdtemp(prefix="trial_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.eng = MemoryEngine(state_dir=self.tmp, new_life=False)

    def seeds(self):
        return self.eng.alaya.list_seeds()

    def imprint_one(self, turns, proposal, project=PROJ):
        return self.eng.imprint(turns, [proposal], project=project)[0]

    def plant_first(self):
        r = self.imprint_one(_w1(), _prop())
        (seed,) = self.seeds()
        self.assertEqual((seed["kind"], seed["strength"]), ("試行", 1), r)
        return seed


class TestTrialKind(_EngineCase):
    def test_trial_plants_from_observed_pair(self):
        r = self.imprint_one(_w1(), _prop())
        self.assertEqual(r["decision"], "依他起", r)
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "試行")
        self.assertEqual(seed["sansho"], "依他起")
        self.assertEqual(seed["strength"], 1)
        self.assertIs(seed["evidences"][1]["observed"], True)

    def test_trial_in_human_window_is_refused(self):
        before = len(self.seeds())
        turn = Turn("テストは通った", "pytest tests/test_parse.py を走らせた KeyError: 'x'")
        r = self.imprint_one([turn], _prop())
        self.assertEqual(r["decision"], "reject", r)
        self.assertIn(KIND_WINDOW_REFUSED.format("試行", "人との往復"), r["reason"])
        self.assertEqual(len(self.seeds()), before)

    def test_trial_quarantine_kind_in_human_window(self):
        # 人の窓で非接地 (往復に無い span) の試行の提案は隔離へ。隔離の行の kind は提案が名乗ったまま。
        turn = Turn("テストは通った", "了解")
        r = self.imprint_one([turn], _prop(spans=("往復に無い字 A", "往復に無い字 B")))
        self.assertEqual(r["decision"], "遍計所執", r)
        rows = self.eng.alaya.list_quarantine()
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["kind"], "試行")
        self.assertEqual(self.seeds(), [])

    def test_trial_without_pair_falls_to_disposition(self):
        r = self.imprint_one(_w1(), _prop(spans=(RES,)))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.TRIAL_NEEDS_PAIR, r["reason"])

    def test_trial_pair_order(self):
        # 行いの往復 (1) が結果の往復 (0) より後: 対にならない
        t0 = ObservedTurn("", "別の作業をした", "1 failed: test_parse - KeyError: 'x'")
        t1 = ObservedTurn("", "pytest tests/test_parse.py を走らせた", "ok")
        r = self.imprint_one([t0, t1], _prop())
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.TRIAL_NEEDS_PAIR, r["reason"])

    def test_trial_observation_spans_alone_are_not_a_pair(self):
        # 観測の span だけ 2 本: 観測は行いに数えない
        r = self.imprint_one(_w1(), _prop(spans=("1 failed", RES)))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.TRIAL_NEEDS_PAIR, r["reason"])

    def test_trial_act_contained_in_result_is_not_a_pair(self):
        # 行いの字が結果の字に含まれる (観測の本文に行いが現れると行いが観測にも当たるので、往復を分ける)
        t0 = ObservedTurn("", "pytest tests/test_parse.py を走らせた", "ok")
        t1 = ObservedTurn("", "もう一度", "FAILED pytest tests/test_parse.py - KeyError: 'x'")
        r = self.imprint_one([t0, t1], _prop(spans=(ACT, "pytest tests/test_parse.py - KeyError: 'x'")))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.TRIAL_NEEDS_PAIR, r["reason"])

    def test_trial_result_contained_in_act_is_not_a_pair(self):
        turn = ObservedTurn("", "pytest tests/test_parse.py を走らせた", "KeyError: 'x' in tests/test_parse.py")
        r = self.imprint_one([turn], _prop(spans=("pytest tests/test_parse.py", "tests/test_parse.py")))
        (seed,) = self.seeds()
        self.assertEqual(seed["kind"], "性向", r)
        self.assertIn(alaya.TRIAL_NEEDS_PAIR, r["reason"])

    def test_trial_is_indexed_not_germinated_at_strength_one(self):
        seed = self.plant_first()
        rec = self.eng.recall("test_parse を直す", project=PROJ)
        self.assertEqual([s["id"] for s in rec["index"]], [seed["id"]], rec)
        self.assertEqual(rec["seeds"], [])
        self.assertIn("- 試行(推定): ", rec["narrative"])

    def test_trial_germinates_after_second_observation(self):
        seed = self.plant_first()
        t2 = ObservedTurn("", "pytest tests/test_parse.py -k parse を走らせた", "1 failed: test_parse - KeyError: 'x'")
        r2 = self.imprint_one(
            [t2], _prop(spans=("pytest tests/test_parse.py -k parse", RES), action="reinforce", target_id=seed["id"]),
        )
        self.assertIs(r2["reinforced"], True, r2)
        (seed,) = alaya.current_seeds(self.seeds())   # 強化は組になり、強さは和
        self.assertEqual(seed["strength"], 2)
        rec = self.eng.recall("test_parse", project=PROJ)
        self.assertEqual([s["id"] for s in rec["seeds"]], [seed["id"]], rec)

    def test_opposite_result_as_new_does_not_strengthen_old(self):
        first = self.plant_first()
        n_evidence = len(first["evidences"])
        t2 = ObservedTurn("", "pytest tests/test_parse.py を走らせた", "1 passed")
        r2 = self.imprint_one(
            [t2], _prop(spans=(ACT, "1 passed"), content="pytest tests/test_parse.py → 通る"),
        )
        self.assertEqual(r2["decision"], "依他起", r2)
        seeds = self.seeds()
        self.assertEqual(len(seeds), 2, r2)
        old = [s for s in seeds if s["id"] == first["id"]][0]
        self.assertEqual(old["strength"], 1)
        self.assertEqual(len(old["evidences"]), n_evidence)
        self.assertTrue(all(s.get("superseded_by") is None for s in seeds), seeds)

    def test_later_trial_supersedes_earlier(self):
        # 名指しの supersede は 5 種類と同じ意味: 新しい種子を作らず、同じ id のまま content を書き換え、前の中身は history に残す。
        first = self.plant_first()
        t2 = ObservedTurn("", "pytest tests/test_parse.py を走らせた", "1 passed")
        r2 = self.imprint_one(
            [t2], _prop(spans=(ACT, "1 passed"), content="pytest tests/test_parse.py → 通る",
                        action="supersede", target_id=first["id"]),
        )
        self.assertEqual(r2["seed"]["id"], first["id"], r2)
        self.assertIs(r2["is_new"], False, r2)
        self.assertIs(r2["superseded"], True, r2)
        (seed,) = self.seeds()
        self.assertEqual(seed["id"], first["id"])
        self.assertEqual(seed["content"], "pytest tests/test_parse.py → 通る")
        self.assertEqual(seed["strength"], 1)
        self.assertIsNone(seed["superseded_by"])
        self.assertEqual([h["content"] for h in seed["history"] if h["reason"] == "superseded"], [CONTENT])
        rec = self.eng.recall("test_parse を直す", project=PROJ)
        self.assertEqual([s["id"] for s in rec["index"]], [first["id"]], rec)
        # 索引の項の content と narrative を読む (項の history には前の結果が残るのが正しい)。
        shown = " ".join(s["content"] for s in rec["index"]) + rec["narrative"]
        self.assertNotIn("KeyError: 'x' で落ちる", shown)
        self.assertIn("→ 通る", shown)

    def test_trial_does_not_supersede_decision(self):
        turn = Turn("test_parse の pytest は A を採用し B は却下", "")
        r0 = self.imprint_one([turn], {
            "content": "test_parse の pytest は A を採用し B は却下", "conditions": list(CONDS), "polarity": "無記",
            "kind": "決定", "action": "new",
            "evidence": [{"source": "user", "span": "test_parse の pytest は A を採用し B は却下"}],
        })
        self.assertEqual(r0["decision"], "圓成實", r0)
        (decision,) = self.seeds()
        self.assertEqual(decision["kind"], "決定")
        r = self.imprint_one(_w1(), _prop(action="supersede", target_id=decision["id"]))
        self.assertEqual(r["decision"], "依他起", r)
        by_id = {s["id"]: s for s in self.seeds()}
        self.assertIsNone(by_id[decision["id"]].get("superseded_by"))
        self.assertEqual(len(by_id), 2)
        self.assertEqual(sorted(s["kind"] for s in by_id.values()), ["決定", "試行"])

    def test_trial_kind_is_last_and_prompts_are_unchanged(self):
        from raiya import engine
        self.assertEqual(VALID_KINDS[-1], "試行")
        self.assertEqual(GUIDED_KINDS, ("決定", "回避策", "所在", "再開点", "性向"))
        self.assertEqual(HUMAN_KINDS, ("決定", "回避策", "所在", "再開点", "性向"))
        self.assertNotIn("試行", GUIDED_KINDS)
        self.assertNotIn("試行", HUMAN_KINDS)
        self.assertNotIn("試行", SIMILARITY_MERGE_KINDS)
        self.assertNotIn("試行", engine.KIND_GUIDE)
        self.assertNotIn("試行", engine.KIND_JSON_FIELD)
        self.assertNotIn("試行", repr(engine._consolidation_schema()))

    def test_index_order_of_existing_kinds_unchanged(self):
        words = ["台帳", "設計", "受領", "隔離", "索引", "発芽", "統合", "封印", "翻訳", "監査"]
        for i, w in enumerate(words):
            t = ObservedTurn("", "install w{:02d} を試した".format(i), "ERROR: w{:02d} missing".format(i))
            self.imprint_one([t], _prop(spans=("install w{:02d}".format(i), "ERROR: w{:02d} missing".format(i)),
                                        content="{}の導入は失敗した。原因は {}".format(w, w[::-1]),
                                        conds=["w{:02d}".format(i)], kind="回避策"))
        self.assertEqual(len(self.seeds()), 10)
        self.assertEqual({s["kind"] for s in self.seeds()}, {"回避策"})
        # 決定・所在 を足して 30 件にする (観測の窓の 所在 は依他起、人の窓の 決定 は 圓成實)
        places = ["星図", "暦法", "配線", "宣言", "手順", "分割", "逆引", "写像", "鍵束", "出納"]
        for i, w in enumerate(places):
            path = os.path.join(self.tmp, "f{}.csv".format(i))   # 所在 の path がこの機械に在るときだけ休眠しない
            open(path, "w").close()
            t = ObservedTurn("", "{}を書いた".format(w), "wrote {}".format(path))
            self.imprint_one([t], _prop(spans=(path,), content="{}は {}".format(w, path), conds=[w], kind="所在"))
        decisions = ["採用甲", "採用乙", "採用丙", "採用丁", "採用戊", "採用己", "採用庚", "採用辛", "採用壬", "採用癸"]
        for i, w in enumerate(decisions):
            c = "{} を採用し 別案{} は却下".format(w, i)
            self.imprint_one([Turn(c, "")], {
                "content": c, "conditions": [w], "polarity": "無記", "kind": "決定", "action": "new",
                "evidence": [{"source": "user", "span": c}],
            })
        kinds = [s["kind"] for s in self.seeds()]
        self.assertEqual((kinds.count("決定"), kinds.count("回避策"), kinds.count("所在")), (10, 10, 10), kinds)
        before = [s["id"] for s in self.eng.alaya.index(project=PROJ)]
        self.assertEqual(len(before), 30)
        for i in range(3):
            t = ObservedTurn("", "pytest t{}.py を走らせた".format(i), "1 failed: KeyError: 'k{}'".format(i))
            self.imprint_one([t], _prop(spans=("pytest t{}.py".format(i), "KeyError: 'k{}'".format(i)),
                                        content="試した{}回目は{}で落ちる".format(i, "ABC"[i] * 2),
                                        conds=["t{}.py".format(i)]))
        self.assertEqual(sum(1 for s in self.seeds() if s["kind"] == "試行"), 3)
        after = [s["id"] for s in self.eng.alaya.index(project=PROJ)]
        self.assertEqual(after, before)
        ex = self.eng.explain_recall("無関係な話", project=PROJ)
        dropped = [r for r in ex["index_rejected"] if r["kind"] == "試行"]
        self.assertEqual(len(dropped), 3, ex["index_rejected"])
        self.assertEqual({r["reason"] for r in dropped}, {INDEX_REASON_MAX})

    def test_audit_counts_trial(self):
        self.plant_first()
        self.assertEqual(self.eng.audit()["kind_counts"]["試行"], 1)

    def test_trial_seed_has_no_new_keys(self):
        self.plant_first()
        t = ObservedTurn("", "出力を書いた", "wrote /tmp/x/out.csv")
        self.imprint_one([t], _prop(spans=("/tmp/x/out.csv",), content="出力は /tmp/x/out.csv にある",
                                    conds=["out.csv", "出力"], kind="所在"))
        by_kind = {s["kind"]: s for s in self.seeds()}
        self.assertEqual(set(by_kind), {"試行", "所在"})
        self.assertEqual(set(by_kind["試行"]), set(by_kind["所在"]))


class TestTrialHorizontalSupersedeProcedure(_EngineCase):
    """#29: 試行 の置き換えは、縁を 2 語共有する別の 試行 を隠さない (設計書 2026-12-24-trial-horizontal-supersede-design §4 甲)。"""

    def _plant(self, act, out, ref, action="new", target=None):
        p = _prop(spans=(act, out), content="{} → {}".format(act, out), conds=["parser", "utf8"], action=action)
        if target is not None:
            p["target_id"] = target
        return self.imprint_one([ObservedTurn("", act, out, ref, PROJ)], p)

    def test_issue_procedure_keeps_b_live_and_strengthens_it(self):
        self._plant("parser A --utf8", "error: score 0", "b:1")
        self._plant("parser B --utf8", "error: score 1", "b:2")
        r = self._plant("parser A --utf8", "ok: score 5", "b:3", "supersede", 1)
        self.assertTrue(r["superseded"], r)
        self.assertEqual(r["also_superseded"], [])
        self.assertNotIn("横断", r["reason"])
        a, b = self.seeds()
        self.assertEqual(a["content"], "parser A --utf8 → ok: score 5")
        self.assertIsNone(b["superseded_by"])
        self.assertEqual(b["history"], [])

        r = self._plant("parser B --utf8", "error: score 1", "b:4", "reinforce", 2)
        self.assertEqual(r["same_as"], 2, r)
        self.assertTrue(r["reinforced"], r)
        recalled = self.eng.recall("parser utf8", project=PROJ)
        by_id = {s["id"]: s for s in recalled["seeds"]}
        # 組は代表 1 件 (id 3 = 後に植わった員) で出て、強度は 2。
        self.assertEqual(by_id[3]["strength"], 2, recalled)
        self.assertNotIn(2, by_id)
        (line,) = [x for x in recalled["narrative"].split("\n") if "parser B --utf8" in x]
        self.assertIn("強度2", line)


class TestHorizontalSupersedeUsesTheResolvedKind(_EngineCase):
    """横断 supersede をするかは、申告の kind ではなく読み替えた後の kind で決まる (#29)。"""

    def test_trial_demoted_to_disposition_still_follows_the_disposition_rule(self):
        def plant(n, kind="性向", spans=None, **kw):
            out = "wrote /tmp/x/out{}.csv".format(n)
            act = "run parser --n{}".format(n)
            p = _prop(spans=spans or (act, out), content="{} → {}".format(act, out),
                      conds=["parser", "utf8"], kind=kind, **kw)
            return self.imprint_one([ObservedTurn("", act + " utf8", out, "d:{}".format(n), PROJ)], p)

        plant(1)
        plant(2)
        self.assertEqual([(s["kind"], s["sansho"], s["superseded_by"]) for s in self.seeds()],
                         [("性向", "依他起", None)] * 2)

        # 行いの span が無い (観測の span だけ) 試行 の提案は 性向 に下がる。
        r = plant(3, kind="試行", spans=("wrote /tmp/x/out3.csv",), action="supersede", target_id=1)
        self.assertEqual(r["kind"], "性向", r)
        self.assertIn(alaya.TRIAL_NEEDS_PAIR, r["reason"])
        self.assertTrue(r["superseded"], r)
        self.assertEqual(r["also_superseded"], [2], r)
        self.assertEqual(self.seeds()[1]["superseded_by"], 1)


class TestHorizontalSupersedeKinds(_EngineCase):
    """横断 supersede をするかは表の欄で決まる。全称の性質 (設計書 §8) を全数の組と乱数の場面で反例を探す。"""

    def _sibling_call(self, kind, seeds, grounded, sansho_class, project):
        notes = []
        reading = types.SimpleNamespace(
            kind=kind, grounded=grounded, sansho_class=sansho_class, project=project, life=1,
            replacement_for=None, approval_pair_only=False)
        rec = types.SimpleNamespace(note=notes.append)
        judge = types.SimpleNamespace(
            seeds=seeds, stored=lambda seed: seed, sp_user_grounded=lambda: [], sp_touched_text="")
        target = {"id": 99}
        return self.eng.alaya._supersede_siblings(target, reading, rec, judge), notes

    def _sibling_scenes(self):
        """種子 2 件の全数の組 (種類・project・class・縁・隠れ済み) と、提案の種類・class・project。"""
        seed_shapes = list(itertools.product(
            alaya.VALID_KINDS, (PROJ, "/tmp/other"), ("圓成實", "依他起"), (["a"], ["a", "b"]), (None, 7)))
        rng = random.Random(29)
        for kind, sansho_class, project in itertools.product(
                alaya.VALID_KINDS, ("圓成實", "依他起"), (PROJ, "/tmp/other")):
            # 提案と同じ種類の形はすべて試し、残りは固定の種で混ぜる。
            same_kind = [x for x in seed_shapes if x[0] == kind]
            others = rng.sample(seed_shapes, 40)
            for shape in same_kind + others:
                seeds = [
                    {"id": i + 1, "kind": k, "project": pj, "sansho": sc, "conditions": conds,
                     "superseded_by": hidden, "history": [], "evidences": []}
                    for i, (k, pj, sc, conds, hidden) in enumerate((shape, rng.choice(seed_shapes)))
                ]
                yield kind, seeds, ["a", "b"], sansho_class, project

    def test_only_kinds_with_the_column_hide_and_others_match_the_unconditional_version(self):
        hidden_by_kind = {}
        for kind, seeds, grounded, sansho_class, project in self._sibling_scenes():
            old_seeds = copy.deepcopy(seeds)
            with mock.patch.object(alaya, "HORIZONTAL_SUPERSEDE_KINDS", alaya.VALID_KINDS):
                old, old_notes = self._sibling_call(kind, old_seeds, grounded, sansho_class, project)
            new_seeds = copy.deepcopy(seeds)
            new, new_notes = self._sibling_call(kind, new_seeds, grounded, sansho_class, project)
            scene = (kind, seeds, sansho_class, project)
            if kind == "試行":
                self.assertEqual((new, new_notes, new_seeds), ([], [], seeds), scene)
            else:
                self.assertEqual((new, new_notes, new_seeds), (old, old_notes, old_seeds), scene)
            hidden_by_kind[kind] = hidden_by_kind.get(kind, 0) + len(old)
        # 比べる側が空でないこと (条件を外した版では、どの種類でも隠れる場面がある)。
        self.assertEqual(set(hidden_by_kind), set(alaya.VALID_KINDS))
        self.assertTrue(all(hidden_by_kind.values()), hidden_by_kind)

    def test_trial_proposals_never_hide_an_unnamed_seed(self):
        rng = random.Random(2029)
        words = ["parser", "utf8", "score", "cache"]
        superseded = 0
        for scene in range(60):
            tmp = tempfile.mkdtemp(prefix="trial_h_")
            self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
            eng = MemoryEngine(state_dir=tmp, new_life=False)
            for step in range(6):
                seeds = eng.alaya.list_seeds()
                kind = rng.choice(["試行", "試行", "性向", "所在"])
                act = "run {} --n{}".format(rng.choice(words), step)
                out = "wrote /tmp/x/out{}.csv".format(step)
                proposal = _prop(
                    spans=(act, out), content="{} → {}".format(act, out), conds=rng.sample(words, rng.choice([2, 3])),
                    kind=kind, action=rng.choice(["new", "reinforce", "supersede"]) if seeds else "new")
                if proposal["action"] != "new":
                    proposal["target_id"] = rng.choice(seeds)["id"]
                turn = ObservedTurn("", act + " " + " ".join(proposal["conditions"]), out, "s:{}".format(step), PROJ)
                r = eng.imprint([turn], [proposal], project=PROJ)[0]
                if kind != "試行":
                    continue
                superseded += bool(r.get("superseded"))
                before = {s["id"]: s for s in seeds}
                # 中身が書き換わってよいのは名指した置き換えの 1 件だけ (組の員を名指したら、書くのは同じ組の代表)。
                written = r["seed"]["id"] if r.get("superseded") else None
                if written is not None:
                    group = {i: x.get("same_as") or i for i, x in before.items()}
                    self.assertEqual(group[written], group[proposal["target_id"]], (scene, step, proposal, r))
                for seed in eng.alaya.list_seeds():
                    if seed["id"] in before:
                        self.assertEqual(seed.get("superseded_by"), before[seed["id"]].get("superseded_by"),
                                         (scene, step, proposal, r))
                        if seed["id"] != written:
                            self.assertEqual(seed, before[seed["id"]], (scene, step, proposal, r))
                    else:
                        self.assertIsNone(seed.get("superseded_by"), (scene, step, proposal, r))
        # 名指しの置き換えが実際に起きた場面を通っていること。
        self.assertGreater(superseded, 10)

    def test_horizontal_supersede_kinds_come_from_the_column(self):
        self.assertIs(type(alaya.HORIZONTAL_SUPERSEDE_KINDS), tuple)
        self.assertEqual(alaya.HORIZONTAL_SUPERSEDE_KINDS, ("決定", "回避策", "所在", "再開点", "性向"))
        self.assertEqual({k.name: k.horizontal_supersede for k in alaya.KINDS},
                         {"決定": True, "回避策": True, "所在": True, "再開点": True, "性向": True, "試行": False})


class TestObservedPairDirect(unittest.TestCase):
    def test_observed_pair_ignores_non_dependent_unobserved_span(self):
        result = {"span": "x y", "sansho": "依他起", "turn_index": 0, "observed": True}
        act_other = {"span": "a b c", "sansho": "圓成實", "turn_index": 0}
        act_dep = {"span": "a b c", "sansho": "依他起", "turn_index": 0}
        self.assertFalse(alaya._observed_pair([act_other, result]))
        self.assertTrue(alaya._observed_pair([act_dep, result]))


if __name__ == "__main__":
    unittest.main()
