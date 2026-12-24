"""形式検証 R7 (2c): 持続層の種子の値の向き (弱めない・消さない・履歴を残す) を、唯一の保存点 flush_alaya で書く前に確かめる。
spec: docs/superpowers/specs/2026-12-03-formal-verification-r7-2c-design.md §5・§6 (T1・T2)。LLM は使わない。
テストは自作の tempfile.mkdtemp だけを消す。
"""
import copy
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import backend as backend_mod  # noqa: E402
from raiya import storage  # noqa: E402
from raiya.alaya import AlayaStore  # noqa: E402
from raiya.sansho import Turn  # noqa: E402
from tests._state_fixture import table_digest  # noqa: E402
from tests.test_inspect import P, _seed  # noqa: E402
from tests.test_section_grants import SECRET, _after, _EngineCase  # noqa: E402

_ALL = frozenset({"history", "strength", "content", "conditions", "sansho", "polarity",
                  "superseded_by", "withdrawn", "evidences", "same_as", "same_as_echo"})


class TestDirectionFields(unittest.TestCase):
    def test_direction_fields_are_the_table(self):
        self.assertEqual(storage.SEED_DIRECTION_FIELDS, _ALL)

    def test_checked_grants_are_derived_from_the_grant_table(self):
        got = {g for g in storage.SECTION_GRANTS if storage.direction_checked(g)}
        self.assertEqual(got, {"imprint", "withdraw", "replace"})
        self.assertIs(storage.direction_checked(None), False)

    def test_unchecked_grants_cannot_change_a_direction_field(self):
        for name in ("unchanged", "life", "observe"):
            self.assertFalse(storage.SECTION_GRANTS[name]["seed_fields"] & storage.SEED_DIRECTION_FIELDS, name)


def _old():
    return {
        "id": 1, "content": "旧い本文", "strength": 3, "conditions": ["猫", "犬"], "polarity": "無記",
        "sansho": "圓成實", "kind": "決定", "project": "p", "superseded_by": None,
        "evidences": [{"life": 1, "source": "user", "span": "a"}, {"life": 1, "source": "user", "span": "b"}],
        "history": [{"life": 1, "content": "もっと旧い", "conditions": ["猫"], "sansho": "圓成實",
                     "polarity": "無記", "reason": "superseded", "strength": 1}],
        "withdrawn": None, "planted_at": 1, "last_fired": None, "fire_count": 0, "miss_streak": 0,
    }


def _entry(old, reason="superseded", **extra):
    e = {"life": 1, "content": old.get("content", ""), "conditions": list(old.get("conditions", [])),
         "sansho": old.get("sansho"), "polarity": old.get("polarity"), "reason": reason}
    e.update(extra)
    return e


def _check(old, new):
    return storage.seed_direction_violations(storage._canon(old), new)


class TestSeedDirectionViolations(unittest.TestCase):
    def setUp(self):
        self.old = _old()
        self.new = copy.deepcopy(self.old)

    def check(self):
        return _check(self.old, self.new)

    def test_unchanged_seed_is_clean(self):
        self.assertEqual(self.check(), frozenset())

    def test_strength_up_without_history_is_clean(self):
        self.old["strength"] = 2
        self.new["strength"] = 5
        self.assertEqual(self.check(), frozenset())

    def test_strength_down_without_superseded_entry_is_strength(self):
        self.new["strength"] = 1
        self.assertEqual(self.check(), frozenset({"strength"}))

    def test_strength_down_with_superseded_entry_holding_old_is_clean(self):
        self.new["strength"] = 1
        self.new["history"].append(_entry(self.old, strength=3))
        self.assertEqual(self.check(), frozenset())

    def test_entry_strength_above_old_is_clean(self):
        self.new["strength"] = 1
        self.new["history"].append(_entry(self.old, strength=5))
        self.assertEqual(self.check(), frozenset())

    def test_entry_strength_below_old_is_strength(self):
        self.new["strength"] = 1
        self.new["history"].append(_entry(self.old, strength=2))
        self.assertEqual(self.check(), frozenset({"strength"}))

    def test_strength_to_bool_or_str_is_strength(self):
        self.new["strength"] = True
        self.assertEqual(self.check(), frozenset({"strength"}))
        self.new["strength"] = "3"
        self.assertEqual(self.check(), frozenset({"strength"}))

    def test_content_change_without_entry_is_content(self):
        self.new["content"] = "新しい本文"
        self.assertEqual(self.check(), frozenset({"content"}))

    def test_content_change_with_entry_of_other_value_is_content(self):
        self.new["content"] = "新しい本文"
        e = _entry(self.old, strength=3)
        e["content"] = "ほかの値"
        self.new["history"].append(e)
        self.assertEqual(self.check(), frozenset({"content"}))

    def test_supersede_shape_is_clean(self):
        self.new["history"].append(_entry(self.old, strength=3))
        self.new.update(content="新", conditions=["魚"], sansho="依他起", polarity="善", strength=1)
        self.assertEqual(self.check(), frozenset())

    def test_first_superseded_entry_is_the_base(self):
        first = _entry(self.old, strength=3)
        mid = {"life": 1, "content": "途中", "conditions": ["鳥"], "sansho": "依他起", "polarity": "善",
               "reason": "superseded", "strength": 1}
        self.new["history"] += [first, mid]
        self.new.update(content="最終", conditions=["牛"], sansho="遍計所執", polarity="悪", strength=1)
        self.assertEqual(self.check(), frozenset())
        self.new["history"][-2:] = [mid, first]
        self.assertEqual(self.check(), frozenset({"content", "conditions", "sansho", "polarity", "strength"}))

    def test_history_entry_removed_is_history(self):
        self.new["history"].pop()
        self.assertEqual(self.check(), frozenset({"history"}))

    def test_history_entry_rewritten_is_history(self):
        self.new["history"][0]["content"] = "書き換え"
        self.assertEqual(self.check(), frozenset({"history"}))

    def test_history_not_a_list_is_history(self):
        self.new["history"] = {}
        self.assertEqual(self.check(), frozenset({"history"}))

    def test_withdrawn_with_entry_is_clean(self):
        self.new["withdrawn"] = {"by": "u"}
        self.new["history"].append(_entry(self.old, "withdrawn", withdrawn={"by": "u"}))
        self.assertEqual(self.check(), frozenset())

    def test_withdrawn_without_entry_is_withdrawn(self):
        self.new["withdrawn"] = {"by": "u"}
        self.assertEqual(self.check(), frozenset({"withdrawn"}))

    def test_superseded_by_set_once_with_entry_is_clean(self):
        self.new["superseded_by"] = 7
        self.new["history"].append(_entry(self.old, "superseded_by", superseded_by=7))
        self.assertEqual(self.check(), frozenset())

    def test_superseded_by_cleared_is_superseded_by(self):
        self.old["superseded_by"] = 7
        self.new["superseded_by"] = None
        self.new["history"].append(_entry(self.old, "superseded_by", superseded_by=None))
        self.assertEqual(self.check(), frozenset({"superseded_by"}))
        del self.new["superseded_by"]
        self.assertEqual(self.check(), frozenset({"superseded_by"}))

    def test_superseded_by_set_without_entry_is_superseded_by(self):
        self.new["superseded_by"] = 7
        self.assertEqual(self.check(), frozenset({"superseded_by"}))

    def test_superseded_by_entry_for_other_id_is_superseded_by(self):
        self.new["superseded_by"] = 7
        self.new["history"].append(_entry(self.old, "superseded_by", superseded_by=8))
        self.assertEqual(self.check(), frozenset({"superseded_by"}))

    def test_entry_strength_not_a_number_is_strength(self):
        self.new["strength"] = 1
        self.new["history"].append(_entry(self.old))  # strength の鍵が無い
        self.assertEqual(self.check(), frozenset({"strength"}))
        self.new["history"][-1]["strength"] = "5"
        self.assertEqual(self.check(), frozenset({"strength"}))

    def test_absent_old_conditions_uses_history_default(self):
        del self.old["conditions"]
        self.new["conditions"] = ["魚"]
        self.new["history"].append({"life": 1, "content": "旧い本文", "conditions": [], "sansho": "圓成實",
                                    "polarity": "無記", "reason": "superseded", "strength": 3})
        self.assertEqual(self.check(), frozenset())

    def test_evidences_truncated_is_evidences(self):
        self.new["evidences"].pop()
        self.assertEqual(self.check(), frozenset({"evidences"}))
        self.new = copy.deepcopy(self.old)
        self.new["evidences"].append({"life": 2, "source": "user", "span": "c"})
        self.assertEqual(self.check(), frozenset())

    def test_absent_old_content_uses_history_default(self):
        del self.old["content"]
        self.new["content"] = "新"
        self.new["history"].append({"life": 1, "content": "", "conditions": ["猫", "犬"], "sansho": "圓成實",
                                    "polarity": "無記", "reason": "superseded", "strength": 3})
        self.assertEqual(self.check(), frozenset())

    def test_names_only_no_values(self):
        self.new.update(content="x", strength=True, history={}, withdrawn={"a": 1}, evidences=[])
        got = self.check()
        self.assertTrue(got)
        self.assertLessEqual(got, storage.SEED_DIRECTION_FIELDS)


_PREFIX = "持続層を弱める書き (2c、grant={})"
_TURN = Turn(user_text="キャッシュは Redis で行く。", assistant_text="了解")
_NEW = {"content": "キャッシュは Redis", "conditions": ["Redis", "キャッシュ"], "polarity": "無記", "kind": "決定",
        "evidence": [{"source": "user", "span": "キャッシュは Redis で行く。"}]}
_SPAN_BASIS = "古い引用"
_STRENGTH = 7341  # 文言の 2c・id=1・pos= と紛れない数。減らした後の数 (_STRENGTH - 1) も文言に出ない


def _base_seeds():
    return [_seed(1, ["猫", "犬"], kind="決定", project=P, content=SECRET, strength=_STRENGTH),
            _seed(2, ["魚", "鳥"], kind="決定", project=P)]


class _DirCase(_EngineCase):
    def assertWeakens(self, call, grant, name):
        """call() が 2c の RuntimeError で止まり、何も書かれず、文言に本文・strength の数が入っていない。"""
        before = table_digest(self.state)
        with self.assertRaises(RuntimeError) as cm:
            call()
        msg = str(cm.exception)
        self.assertTrue(msg.startswith(_PREFIX.format(grant)), msg)
        self.assertIn(name, msg)
        self.assertNotIn(SECRET, msg)
        self.assertNotIn(str(_STRENGTH), msg)
        self.assertNotIn(str(_STRENGTH - 1), msg)
        self.assertEqual(table_digest(self.state), before)
        return msg

    def imprint_call(self, seeds):
        eng = self.engine(seeds)
        return lambda: eng.imprint(_TURN, [dict(_NEW)], project=P)

    def proposal(self, content, conds, action, target, span, pol="無記"):
        return {"content": content, "conditions": conds, "polarity": pol, "kind": "決定", "action": action,
                "target_id": target, "evidence": [{"source": "user", "span": span}]}


class TestFlushRefusesWeakening(_DirCase):
    def test_imprint_that_lowers_strength_without_history_raises(self):
        seeds = _base_seeds()

        def mutate(store):
            store.state["seeds"][0]["strength"] -= 1

        call = self.imprint_call(seeds)
        with _after(AlayaStore, "imprint", mutate):
            self.assertWeakens(call, "imprint", "strength")

    def test_imprint_that_changes_content_without_history_raises(self):
        def mutate(store):
            store.state["seeds"][0]["content"] += "x"

        call = self.imprint_call(None)
        with _after(AlayaStore, "imprint", mutate):
            self.assertWeakens(call, "imprint", "content")

    def test_imprint_that_drops_a_history_entry_raises(self):
        seeds = _base_seeds()
        seeds[0]["history"] = [{"life": 1, "content": "前", "conditions": [], "sansho": "圓成實",
                                "polarity": "無記", "reason": "superseded", "strength": 1}]

        def mutate(store):
            store.state["seeds"][0]["history"].pop()

        call = self.imprint_call(seeds)
        with _after(AlayaStore, "imprint", mutate):
            self.assertWeakens(call, "imprint", "history")

    def test_imprint_that_truncates_evidences_raises(self):
        seeds = _base_seeds()
        seeds[0]["evidences"] = [{"life": 1, "source": "user", "span": "a", "ledger_id": None}]

        def mutate(store):
            store.state["seeds"][0]["evidences"].pop()

        call = self.imprint_call(seeds)
        with _after(AlayaStore, "imprint", mutate):
            self.assertWeakens(call, "imprint", "evidences")

    def test_imprint_that_clears_superseded_by_raises(self):
        seeds = _base_seeds()
        seeds[0]["superseded_by"] = 2

        def mutate(store):
            store.state["seeds"][0]["superseded_by"] = None

        call = self.imprint_call(seeds)
        with _after(AlayaStore, "imprint", mutate):
            self.assertWeakens(call, "imprint", "superseded_by")

    def test_withdraw_without_history_entry_raises(self):
        seeds = _base_seeds()
        seeds[0]["evidences"] = [{"life": 1, "source": "user", "span": _SPAN_BASIS, "ledger_id": None}]
        eng = self.engine(seeds)

        def mutate(store):
            store.state["seeds"][0]["history"].pop()

        with _after(AlayaStore, "withdraw", mutate):
            self.assertWeakens(lambda: eng.withdraw_seed(1, "太郎", "誤り", spans=[_SPAN_BASIS]), "withdraw", "withdrawn")

    def test_violation_names_pos_when_id_is_not_int(self):
        seeds = _base_seeds()
        seeds[0]["id"] = "x"

        def mutate(store):
            store.state["seeds"][0]["strength"] -= 1

        call = self.imprint_call(seeds)
        with _after(AlayaStore, "imprint", mutate):
            self.assertWeakens(call, "imprint", "pos=")

    def test_grant_violation_wins_over_direction(self):
        # R1'' (observe は向きの照合を受けない) の振る舞いの固定。R7 のコードを 1 か所壊しても落ちない。
        # 2c と R1'' の順を決めるのは、次の test_grant_violation_wins_over_direction_in_a_checked_section。
        eng = self.engine()

        def mutate(store):
            store.state["seeds"][0]["content"] += "x"

        with _after(AlayaStore, "_circle_verdicts", mutate):
            before = table_digest(self.state)
            with self.assertRaises(RuntimeError) as cm:
                eng.recall("猫 犬", project=P)
        self.assertIn("区間の書く権利の外 (grant=observe)", str(cm.exception))
        self.assertNotIn("持続層を弱める書き", str(cm.exception))
        self.assertEqual(table_digest(self.state), before)

    def test_grant_violation_wins_over_direction_in_a_checked_section(self):
        # imprint は向きの照合を受ける区間。観測欄 (権利の外) と strength の減りを同時に入れると、先に R1'' の文言で止まる。
        seeds = _base_seeds()
        seeds[0]["strength"] = 3

        def mutate(store):
            store.state["seeds"][0]["last_fired"] = 1
            store.state["seeds"][0]["strength"] -= 1

        call = self.imprint_call(seeds)
        before = table_digest(self.state)
        with _after(AlayaStore, "imprint", mutate):
            with self.assertRaises(RuntimeError) as cm:
                call()
        self.assertIn("区間の書く権利の外 (grant=imprint)", str(cm.exception))
        self.assertNotIn("持続層を弱める書き", str(cm.exception))
        self.assertEqual(table_digest(self.state), before)


class TestLegitimateWritesStillPass(_DirCase):
    def redis_seed(self, strength=3):
        return _seed(1, ["Redis", "キャッシュ"], kind="決定", project=P, strength=strength, content="キャッシュは Redis")

    def stored(self, seed_id=1):
        return [s for s in self.seed_bodies() if s["id"] == seed_id][0]

    def test_supersede_that_restarts_strength_passes(self):
        eng = self.engine([self.redis_seed()])
        eng.imprint(_TURN, [self.proposal("キャッシュは Memcached", ["Memcached", "キャッシュ"], "supersede", 1,
                                          "キャッシュは Redis で行く。", "善")], project=P)
        row = self.stored()
        self.assertLess(row["strength"], 3)
        self.assertEqual(row["history"][-1]["strength"], 3)
        self.assertEqual(row["history"][-1]["content"], "キャッシュは Redis")

    def test_reinforce_then_supersede_in_one_section_passes(self):
        eng = self.engine([self.redis_seed()])
        turn = Turn(user_text="キャッシュは Redis で行く。本当に Redis で行く。", assistant_text="了解")
        out = eng.imprint(turn, [
            self.proposal("キャッシュは Redis", ["Redis", "キャッシュ"], "reinforce", 1, "本当に Redis で行く。"),
            self.proposal("キャッシュは Memcached", ["Memcached", "キャッシュ"], "supersede", 1,
                          "キャッシュは Redis で行く。", "善"),
        ], project=P)
        self.assertTrue(out[0].get("reinforced"), out[0])
        self.assertTrue(out[1].get("superseded"), out[1])
        # 強化は相手を書き換えず組の種子 #2 を足す。後ろの員 #1 を指す置き換えは代表 #2 を書き換え、境を残す
        # (spec 2026-12-23-one-saying-one-seed-impl §3・§9.7)
        self.assertEqual(self.stored()["strength"], 3)
        self.assertEqual(self.stored()["history"], [])
        row = self.stored(2)
        self.assertEqual(row["same_as"], 1)
        self.assertEqual(row["history"][-1]["seeds_before"], 3)
        self.assertEqual(row["strength"], 1)

    def test_two_supersedes_in_one_section_pass(self):
        eng = self.engine([self.redis_seed()])
        turn = Turn(user_text="キャッシュは Redis で行く。キャッシュは Memcached に変える。キャッシュは Valkey に変える。",
                    assistant_text="了解")
        out = eng.imprint(turn, [
            self.proposal("キャッシュは Memcached", ["Memcached", "キャッシュ"], "supersede", 1,
                          "キャッシュは Memcached に変える。", "善"),
            self.proposal("キャッシュは Valkey", ["Valkey", "キャッシュ"], "supersede", 1,
                          "キャッシュは Valkey に変える。", "善"),
        ], project=P)
        self.assertTrue(out[0].get("superseded"), out[0])
        self.assertTrue(out[1].get("superseded"), out[1])
        row = self.stored()
        entries = [h for h in row["history"] if h["reason"] == "superseded"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["content"], "キャッシュは Redis")
        self.assertEqual(row["content"], "キャッシュは Valkey")

    def _replace_args(self):
        return dict(proposal={"content": "設計書は docs/new にある", "conditions": ["docs/new"], "kind": "所在",
                              "spans": ["設計書は docs/new にある"]}, window_ledger_ids=[1])

    def _replace_engine(self):
        seeds = _base_seeds()
        seeds[0]["evidences"] = [{"life": 1, "source": "user", "span": _SPAN_BASIS, "ledger_id": None}]
        eng = self.engine(seeds)
        eng.record_turn("設計書は docs/new にある", "了解", session_id="s", project=P)
        return eng

    def test_replace_seed_passes(self):
        eng = self._replace_engine()
        out = eng.replace_seed(1, "太郎", "古い", [], [_SPAN_BASIS], **self._replace_args())
        new_id = out["replacement"]["seed_id"]
        last = [h for h in self.stored()["history"] if h["reason"] == "withdrawn"][-1]
        self.assertEqual(last["withdrawn"]["replaced_by"], new_id)

    def test_withdraw_then_restore_passes(self):
        seeds = _base_seeds()
        seeds[0]["evidences"] = [{"life": 1, "source": "user", "span": _SPAN_BASIS, "ledger_id": None}]
        eng = self.engine(seeds)
        eng.withdraw_seed(1, "太郎", "誤り", spans=[_SPAN_BASIS])
        eng.restore_seed(1, "太郎", "戻す")
        row = self.stored()
        self.assertIsNone(row["withdrawn"])
        self.assertEqual([h["reason"] for h in row["history"]], ["withdrawn", "restored"])

    def test_horizontal_supersede_passes(self):
        eng = self.engine([
            _seed(1, ["Redis", "キャッシュ", "高速"], kind="決定", project=P),
            _seed(2, ["Redis", "キャッシュ", "遅延"], kind="決定", project=P),
        ])
        eng.record_turn("キャッシュは Redis に決めた。", "了解", project=P)
        raw = json.dumps([{
            "content": "キャッシュは Redis", "conditions": ["Redis", "キャッシュ"], "polarity": "無記", "kind": "決定",
            "action": "supersede", "target_id": 1,
            "evidence": [{"source": "user", "span": "キャッシュは Redis に決めた。"}]}], ensure_ascii=False)
        with mock.patch.object(backend_mod, "call_llm", return_value=raw):
            result = eng.consolidate()
        self.assertIsNone(result["skipped"], result)
        self.assertEqual(self.stored(2)["superseded_by"], 1)

    def test_standalone_commit_is_not_checked_for_direction(self):
        self.engine([self.redis_seed()])
        store = storage.open_alaya(self.state)
        store.state["seeds"][0]["strength"] = 1
        store.commit()
        self.assertEqual(self.stored()["strength"], 1)

    def test_life_section_changes_miss_streak_without_direction_check(self):
        seeds = _base_seeds()
        seeds[0]["miss_streak"] = 4
        eng = self.engine(seeds)
        before = self.seed_bodies()[0]["miss_streak"]
        with mock.patch.object(storage, "seed_direction_violations", side_effect=AssertionError("ran")):
            self.assertTrue(eng.begin_life_for_session("s1"))
        self.assertNotEqual(self.seed_bodies()[0]["miss_streak"], before)

    def test_recall_and_life_do_not_run_the_direction_check(self):
        eng = self.engine()
        with mock.patch.object(storage, "seed_direction_violations", side_effect=AssertionError("ran")):
            eng.recall("猫 犬", project=P)
            self.assertTrue(eng.begin_life_for_session("s1"))


if __name__ == "__main__":
    unittest.main()
