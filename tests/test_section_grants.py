"""形式検証 R1'' (4c・4f): 書く区間ごとの書く権利 (grant) を、唯一の保存点 flush_alaya で照合する。
spec: docs/superpowers/specs/2026-12-03-formal-verification-r1pp-design.md §5・§6 (T1・T2)。LLM は使わない。
テストは自作の tempfile.mkdtemp だけを消す。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import backend as backend_mod  # noqa: E402
from raiya import storage  # noqa: E402
from raiya.alaya import AlayaStore  # noqa: E402
from raiya.engine import INJECT_DISPOSITIONS_ENV, MemoryEngine  # noqa: E402
from raiya.ledger import LedgerStore  # noqa: E402
from raiya.manas import ManasStore  # noqa: E402
from raiya.sansho import Turn  # noqa: E402
from raiya.snapshot import write_state  # noqa: E402
from tests._state_fixture import edit_seeds, meta_value, table_bodies, table_digest  # noqa: E402
from tests.test_inspect import P, _seed, _write_state  # noqa: E402

_OBS = frozenset({"last_fired", "fire_count", "miss_streak"})
_IMPRINT = frozenset({"strength", "evidences", "history", "content", "conditions", "polarity", "sansho", "superseded_by"})
_CORRECT = frozenset({"withdrawn", "history"})


class TestGrantTable(unittest.TestCase):
    def test_grant_table_is_the_invariant_4_table(self):
        self.assertEqual(storage.SECTION_GRANTS, {
            "unchanged": {"seed_fields": frozenset(), "new_seeds": False, "alaya_meta": frozenset()},
            "life": {"seed_fields": frozenset({"miss_streak"}), "new_seeds": False, "alaya_meta": frozenset({"life"})},
            "observe": {"seed_fields": _OBS, "new_seeds": False, "alaya_meta": frozenset()},
            "imprint": {"seed_fields": _IMPRINT, "new_seeds": True,
                        "alaya_meta": frozenset({"next_id", "next_quarantine_id"})},
            "withdraw": {"seed_fields": _CORRECT, "new_seeds": False, "alaya_meta": frozenset()},
            "replace": {"seed_fields": _IMPRINT | {"withdrawn"}, "new_seeds": True,
                        "alaya_meta": frozenset({"next_id", "next_quarantine_id"})},
        })

    def test_observation_fields_are_the_three_that_recall_writes(self):
        self.assertEqual(storage.SEED_OBSERVATION_FIELDS, frozenset({"last_fired", "fire_count", "miss_streak"}))

    def test_identity_fields_are_in_no_grant(self):
        for name, grant in storage.SECTION_GRANTS.items():
            self.assertFalse(grant["seed_fields"] & {"id", "kind", "project", "planted_at"}, name)
            self.assertNotIn("extra", grant["alaya_meta"], name)


class TestSeedFieldsOutsideGrant(unittest.TestCase):
    @staticmethod
    def _check(old, new, allowed):
        return storage.seed_fields_outside_grant(storage._canon(old), new, storage._canon(new), allowed)

    def test_only_an_allowed_change_is_clean(self):
        old = {"id": 1, "strength": 2, "last_fired": None}
        new = {"id": 1, "strength": 2, "last_fired": 3}
        self.assertEqual(self._check(old, new, storage.SEED_OBSERVATION_FIELDS), frozenset())

    def test_allowed_only_change_takes_the_fast_path(self):
        # 許された欄だけが変わったときは、probe の差し替えで済む速い道 (json.loads 1 回・_canon 1 回)。
        # 遅い道 (旧い本文をもう一度読み、欄ごとに _canon) に落ちると N=10000 で約 333 ms (設計 §1.4)。
        old = {"id": 1, "strength": 2, "history": [], "last_fired": None, "fire_count": 0}
        new = {"id": 1, "strength": 2, "history": [], "last_fired": 3, "fire_count": 1}
        old_text, new_text = storage._canon(old), storage._canon(new)
        loads, canon = storage.json.loads, storage._canon
        with mock.patch.object(storage.json, "loads", wraps=loads) as m_loads, \
                mock.patch.object(storage, "_canon", wraps=canon) as m_canon:
            got = storage.seed_fields_outside_grant(old_text, new, new_text, storage.SEED_OBSERVATION_FIELDS)
        self.assertEqual(got, frozenset())
        self.assertEqual(m_loads.call_count, 1)
        self.assertEqual(m_canon.call_count, 1)

    def test_removing_an_allowed_key_takes_the_fast_path(self):
        old, new = {"id": 1, "last_fired": 2}, {"id": 1}
        old_text, new_text = storage._canon(old), storage._canon(new)
        loads, canon = storage.json.loads, storage._canon
        with mock.patch.object(storage.json, "loads", wraps=loads) as m_loads, \
                mock.patch.object(storage, "_canon", wraps=canon) as m_canon:
            got = storage.seed_fields_outside_grant(old_text, new, new_text, storage.SEED_OBSERVATION_FIELDS)
        self.assertEqual(got, frozenset())
        self.assertEqual(m_loads.call_count, 1)
        self.assertEqual(m_canon.call_count, 1)

    def test_int_to_float_beside_an_allowed_change_is_strength(self):
        old = {"id": 1, "strength": 1, "last_fired": None}
        new = {"id": 1, "strength": 1.0, "last_fired": 3}
        self.assertEqual(self._check(old, new, storage.SEED_OBSERVATION_FIELDS), frozenset({"strength"}))

    def test_int_to_bool_is_a_change(self):
        old = {"id": 1, "strength": 1}
        new = {"id": 1, "strength": True}
        self.assertEqual(self._check(old, new, storage.SEED_OBSERVATION_FIELDS), frozenset({"strength"}))

    def test_nested_change_in_history_is_history(self):
        old = {"id": 1, "history": [{"content": "a"}], "last_fired": None}
        new = {"id": 1, "history": [{"content": "b"}], "last_fired": 1}
        self.assertEqual(self._check(old, new, storage.SEED_OBSERVATION_FIELDS), frozenset({"history"}))

    def test_added_key_and_removed_key_are_named(self):
        old = {"id": 1, "evidences": [], "last_fired": None}
        new = {"id": 1, "group": "g", "last_fired": None}
        self.assertEqual(self._check(old, new, storage.SEED_OBSERVATION_FIELDS), frozenset({"group", "evidences"}))

    def test_removing_an_allowed_key_is_clean(self):
        old = {"id": 1, "last_fired": 2}
        new = {"id": 1}
        self.assertEqual(self._check(old, new, storage.SEED_OBSERVATION_FIELDS), frozenset())

    def test_id_change_is_named(self):
        old = {"id": 1, "strength": 1}
        new = {"id": 2, "strength": 1}
        self.assertEqual(self._check(old, new, storage.SEED_IMPRINT_FIELDS), frozenset({"id"}))


class TestAlayaMetaChanges(unittest.TestCase):
    @staticmethod
    def _state_and_meta():
        state = {"life": 1, "next_id": 5, "seeds": [], "quarantine": [], "next_quarantine_id": 2}
        meta = {
            "alaya.life": storage._dumps(1), "alaya.next_id": storage._dumps(5),
            "alaya.next_quarantine_id": storage._dumps(2), "alaya.extra": storage._dumps({}),
        }
        return state, meta

    def test_unchanged_meta_is_empty(self):
        state, meta = self._state_and_meta()
        self.assertEqual(storage.alaya_meta_changes(state, meta), frozenset())

    def test_meta_changes_name_life_and_extra(self):
        state, meta = self._state_and_meta()
        state["life"] += 1
        state["groups"] = []
        self.assertEqual(storage.alaya_meta_changes(state, meta), frozenset({"life", "extra"}))

    def test_meta_changes_name_the_two_counters(self):
        state, meta = self._state_and_meta()
        state["next_id"] += 1
        state["next_quarantine_id"] += 1
        self.assertEqual(storage.alaya_meta_changes(state, meta), frozenset({"next_id", "next_quarantine_id"}))


SECRET = "ひみつの本文"


def _after(cls, name, mutate):
    """`cls.name` を、元を呼んだ後に `mutate(self)` で種子や state を書き換える包みにする (派生の誤りの入れ方)。"""
    original = getattr(cls, name)

    def side_effect(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        mutate(self)
        return result

    return mock.patch.object(cls, name, autospec=True, side_effect=side_effect)


class _EngineCase(unittest.TestCase):
    """自作の mkdtemp に state を置く。消すのはその mkdtemp だけ。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="raiya_grants_")
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)
        self.state = os.path.join(self.tmpdir, "state")
        env = {k: v for k, v in os.environ.items() if k != INJECT_DISPOSITIONS_ENV}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def engine(self, seeds=None):
        if seeds is None:
            seeds = [_seed(1, ["猫", "犬"], kind="決定", project=P, content=SECRET),
                     _seed(2, ["魚", "鳥"], kind="決定", project=P)]
        _write_state(self.state, seeds)
        return MemoryEngine(state_dir=self.state, new_life=False)

    def seed_bodies(self):
        return [json.loads(b) for b in table_bodies(self.state, "seeds", order="pos")]

    def assertRefuses(self, call, grant, *needles):
        """call() が RuntimeError で止まり、何も書かれず、文言に本文・欄の値が入っていない。"""
        before = table_digest(self.state)
        with self.assertRaises(RuntimeError) as cm:
            call()
        msg = str(cm.exception)
        self.assertIn("区間の書く権利の外 (grant={})".format(grant), msg)
        for needle in needles:
            self.assertIn(needle, msg)
        self.assertNotIn(SECRET, msg)
        self.assertEqual(table_digest(self.state), before)
        return msg


class TestSectionsRefuseWritesOutsideTheirGrant(_EngineCase):
    # --- 違反で止まる (何も書かない) ---
    def test_recall_whose_derivation_changes_content_raises_and_writes_nothing(self):
        eng = self.engine()

        def mutate(store):
            store.state["seeds"][0]["content"] += "x"

        with _after(AlayaStore, "_circle_verdicts", mutate):
            self.assertRefuses(lambda: eng.recall("猫 犬", project=P), "observe", "content")

    def test_record_turn_that_changes_a_seed_raises_and_writes_nothing(self):
        eng = self.engine()

        def mutate(_ledger):
            eng.alaya.state["seeds"][0]["strength"] += 1

        with _after(LedgerStore, "append", mutate):
            self.assertRefuses(lambda: eng.record_turn("こんにちは", "はい", project=P), "unchanged", "strength")

    def test_consolidate_read_section_that_changes_a_seed_raises_before_the_llm(self):
        eng = self.engine()
        eng.record_turn("猫が好き", "了解", project=P)

        def mutate(store):
            store.state["seeds"][0]["history"].append({"event": "x"})

        with _after(AlayaStore, "consolidation_view", mutate), \
                mock.patch.object(backend_mod, "call_llm", return_value="[]") as llm:
            self.assertRefuses(lambda: eng.consolidate(), "unchanged", "history")
        self.assertEqual(llm.call_count, 0)

    def test_recall_that_appends_a_seed_raises(self):
        eng = self.engine()

        def mutate(store):
            store.state["seeds"].append(dict(store.state["seeds"][0], id=999))

        with _after(AlayaStore, "_circle_verdicts", mutate):
            self.assertRefuses(lambda: eng.recall("猫 犬", project=P), "observe", "新しい種子")

    def test_recall_that_reorders_seeds_raises_on_id(self):
        eng = self.engine()

        def mutate(store):
            store.state["seeds"].reverse()

        with _after(AlayaStore, "_circle_verdicts", mutate):
            self.assertRefuses(lambda: eng.recall("猫 犬", project=P), "observe", "id")

    def test_derivation_kept_on_alaya_state_raises(self):
        eng = self.engine()

        def mutate(store):
            store.state["groups"] = [1]

        with _after(AlayaStore, "_circle_verdicts", mutate):
            self.assertRefuses(lambda: eng.recall("猫 犬", project=P), "observe", "extra")

    def test_derivation_kept_on_manas_state_raises(self):
        eng = self.engine()

        def mutate(store):
            store.state["cache"] = 1

        with _after(ManasStore, "inject_composed", mutate):
            self.assertRefuses(lambda: eng.recall("猫 犬", project=P), "observe", "manas.extra")

    def test_imprint_that_writes_an_observation_field_raises(self):
        eng = self.engine()
        turn = Turn(user_text="キャッシュは Redis で行く。", assistant_text="了解")
        proposal = {"content": "キャッシュは Redis", "conditions": ["Redis", "キャッシュ"], "polarity": "無記",
                    "kind": "決定", "evidence": [{"source": "user", "span": "キャッシュは Redis で行く。"}]}

        def mutate(store):
            # 足す種子の中身は照合しない (設計 §5.2 の 3) ので、書くのは区間の入口からある種子 (先頭)。
            store.state["seeds"][0]["last_fired"] = 1

        with _after(AlayaStore, "imprint", mutate):
            self.assertRefuses(lambda: eng.imprint(turn, [proposal], project=P), "imprint", "last_fired")

    def test_violation_message_uses_pos_when_id_is_not_int(self):
        eng = self.engine()
        edit_seeds(self.state, lambda seeds: seeds[0].update(id="x"))

        def mutate(store):
            store.state["seeds"][0]["content"] += "x"

        with _after(AlayaStore, "_circle_verdicts", mutate):
            self.assertRefuses(lambda: eng.recall("猫 犬", project=P), "observe", "pos=", "content")

    # --- grant の渡し方 ---
    def test_write_section_without_grant_is_a_type_error(self):
        eng = self.engine()
        before = table_digest(self.state)
        with self.assertRaises(TypeError):
            with eng._backend.section(write=True):
                pass
        self.assertEqual(table_digest(self.state), before)

    def test_unknown_grant_is_a_value_error(self):
        eng = self.engine()
        before = table_digest(self.state)
        with self.assertRaises(ValueError):
            with eng._backend.section(write=True, grant="everything"):
                pass
        self.assertEqual(table_digest(self.state), before)

    def test_read_section_with_grant_is_a_value_error(self):
        eng = self.engine()
        before = table_digest(self.state)
        with self.assertRaises(ValueError):
            with eng._backend.section(write=False, grant="unchanged"):
                pass
        self.assertEqual(table_digest(self.state), before)

    # --- 止まらない (表が正当な書きを止めていない) ---
    def test_recall_still_writes_observation_fields(self):
        eng = self.engine()
        before = self.seed_bodies()[0]["fire_count"]
        eng.recall("猫 犬", project=P)
        self.assertEqual(self.seed_bodies()[0]["fire_count"], before + 1)

    def test_supersede_still_writes_polarity(self):
        eng = self.engine()
        first = eng.imprint(Turn(user_text="キャッシュは Redis で行く。", assistant_text="了解"), [{
            "content": "キャッシュは Redis", "conditions": ["Redis", "キャッシュ"], "polarity": "無記", "kind": "決定",
            "evidence": [{"source": "user", "span": "キャッシュは Redis で行く。"}]}], project=P)
        sid = first[0]["seed"]["id"]
        eng.imprint(Turn(user_text="キャッシュは Memcached に変える。", assistant_text="了解"), [{
            "content": "キャッシュは Memcached", "conditions": ["Memcached", "キャッシュ"], "polarity": "善",
            "kind": "決定", "action": "supersede", "target_id": sid,
            "evidence": [{"source": "user", "span": "キャッシュは Memcached に変える。"}]}], project=P)
        row = [s for s in self.seed_bodies() if s["id"] == sid][0]
        self.assertEqual(row["polarity"], "善")

    def test_standalone_commit_is_not_checked(self):
        self.engine()
        store = storage.open_alaya(self.state)
        store.state["seeds"][0]["content"] = "別の本文"
        store.commit()
        self.assertEqual(self.seed_bodies()[0]["content"], "別の本文")

    def test_legacy_seed_without_fire_count_can_fire(self):
        eng = self.engine()
        edit_seeds(self.state, lambda seeds: seeds[0].pop("fire_count"))
        self.assertNotIn("fire_count", self.seed_bodies()[0])
        eng.recall("猫 犬", project=P)
        self.assertEqual(self.seed_bodies()[0]["fire_count"], 1)

    def test_alaya_extra_with_a_known_key_does_not_block_recall(self):
        # meta alaya.extra に既知の鍵 (life) がある旧い DB。ローダは extra から既知の鍵を除くので、HEAD では recall が通り
        # 次の書き込みで DB の extra が {"foo": 1} に直る。照合の基準が絞る前の文字列だと毎回止まる。
        seeds = [_seed(1, ["猫", "犬"], kind="決定", project=P)]
        os.makedirs(self.state)
        write_state(self.state, {"seeds": seeds, "alaya_meta": {"life": 3}, "alaya_extra": {"life": 9, "foo": 1}})
        eng = MemoryEngine(state_dir=self.state, new_life=False)
        eng.recall("猫 犬", project=P)
        eng.recall("猫 犬", project=P)
        self.assertEqual(meta_value(self.state, "alaya.extra"), {"foo": 1})

    def test_manas_extra_with_a_known_key_does_not_block_recall(self):
        seeds = [_seed(1, ["猫", "犬"], kind="決定", project=P)]
        os.makedirs(self.state)
        write_state(self.state, {"seeds": seeds, "alaya_meta": {"life": 3}, "manas_extra": {"log": []}})
        eng = MemoryEngine(state_dir=self.state, new_life=False)
        eng.recall("猫 犬", project=P)
        self.assertEqual(meta_value(self.state, "manas.extra"), {})

    def test_horizontal_supersede_in_consolidate_passes(self):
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
        by_id = {s["id"]: s for s in self.seed_bodies()}
        self.assertEqual(by_id[2]["superseded_by"], 1)


if __name__ == "__main__":
    unittest.main()
