"""scripts/manual_effort_bench.py のドライラン (監査 F3・F4 の測定スクリプト)。

本物の API は呼ばない。小さな合成の DB (自作の tmp) で、窓が固定で取れること・水準ごとに同じ窓 (同じプロンプト) が
使われ effort が設定の経路で渡ること・受領書に本文が載らないこと・元の DB に書かないことを確かめる。
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts")))

import manual_effort_bench as bench  # noqa: E402
from raiya import backend, config  # noqa: E402
from raiya.engine import CONSOLIDATE_MAX_TOKENS, CONSOLIDATE_WINDOW_MAX, MemoryEngine  # noqa: E402
from raiya.hooks.core import CONSOLIDATE_EVERY  # noqa: E402

TURNS = 45
CONSOLIDATED = 40  # 41〜45 は未統合 (窓に入ってはならない)
SECRET = "SECRETBODY"


def _digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class _Case(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})  # 本物の ~/.config を読ませない
        patcher.start()
        self.addCleanup(patcher.stop)
        config._reset()
        self.addCleanup(config._reset)
        # スクリプトが作る tmp (複製の置き場) を自作の dir の中に閉じ込めて、後始末を観る。
        self.scratch = os.path.join(self.root, "scratch")
        os.makedirs(self.scratch)
        patcher = mock.patch.object(tempfile, "tempdir", self.scratch)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.prod = os.path.join(self.root, "prod")
        self.build_state(self.prod)
        self.db = os.path.join(self.prod, "raiya.db")
        self.out = os.path.join(self.root, "out", "receipt.json")

    @staticmethod
    def build_state(state_dir):
        engine = MemoryEngine(state_dir=state_dir, new_life=False)
        for i in range(1, TURNS + 1):
            engine.record_turn(
                "TOK{:02d} {} ユーザーの発言 {}".format(i, SECRET, i),
                "アシスタントの返答 {} {}".format(SECRET, i),
                session_id="s1",
            )
        engine._locked(lambda: engine.ledger.mark_consolidated(CONSOLIDATED), with_ledger=True, grant="imprint")

    def run_main(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = bench.main(["--state-db", self.db, "--out", self.out, *extra])
        return rc, out.getvalue(), err.getvalue()

    def receipt(self):
        with open(self.out, encoding="utf-8") as f:
            return json.load(f)


class TestDryRun(_Case):
    def test_same_window_is_used_for_every_level_and_effort_goes_through_config(self):
        seen = []
        original = bench._fake_call_llm

        def spy(prompt, max_tokens=1024, purpose=None, usage=None, schema=None):
            seen.append({"prompt": prompt, "effort": config.get().values.get("llm.effort"),
                         "max_tokens": max_tokens, "purpose": purpose})
            return original(prompt, max_tokens, purpose, usage)

        with mock.patch.object(bench, "_fake_call_llm", spy):
            rc, _, _ = self.run_main("--dry-run", "--windows", "3", "--levels", "default,low,high")
        self.assertEqual(rc, 0)
        self.assertEqual(len(seen), 9)
        by_window = [seen[i:i + 3] for i in range(0, 9, 3)]
        for index, group in enumerate(by_window):
            # 奇数番の窓では水準の順を逆にする (effort は呼び出しの時点の設定から読む)
            expected = [None, "low", "high"] if index % 2 == 0 else ["high", "low", None]
            self.assertEqual([c["effort"] for c in group], expected)
            self.assertEqual(len({c["prompt"] for c in group}), 1)  # 水準が違っても同じプロンプト
        self.assertEqual(len({g[0]["prompt"] for g in by_window}), 3)  # 窓どうしは別
        self.assertTrue(all(c["max_tokens"] == CONSOLIDATE_MAX_TOKENS and c["purpose"] == "propose" for c in seen))
        receipt = self.receipt()
        self.assertEqual([r["window"] for r in receipt["runs"]][::3], [w["id"] for w in receipt["windows"]])
        self.assertEqual([r["level"] for r in receipt["runs"][:6]], ["default", "low", "high", "high", "low", "default"])

    def test_windows_are_fixed_consolidated_and_default_to_the_production_interval(self):
        self.run_main("--dry-run", "--windows", "3")
        first = self.receipt()["windows"]
        self.run_main("--dry-run", "--windows", "3")
        self.assertEqual(self.receipt()["windows"], first)  # 乱数なし: 同じ入力なら同じ窓
        self.assertEqual(len(first), 3)
        for w in first:
            self.assertEqual(w["n_turns"], CONSOLIDATE_EVERY)  # 既定は本番の統合の間隔 (5 往復)
            self.assertLessEqual(w["last_id"], CONSOLIDATED)  # 未統合の往復は取らない
        self.assertEqual(first[0]["first_id"], 1)
        self.assertEqual(self.receipt()["window_turns"], CONSOLIDATE_EVERY)
        self.assertEqual(CONSOLIDATE_EVERY, 5)

    def test_window_turns_option_sets_the_size_and_is_recorded(self):
        for size in (3, CONSOLIDATE_WINDOW_MAX):
            rc, _, _ = self.run_main("--dry-run", "--windows", "99", "--window-turns", str(size))
            self.assertEqual(rc, 0)
            receipt = self.receipt()
            self.assertEqual(receipt["window_turns"], size)
            self.assertTrue(all(w["n_turns"] == size for w in receipt["windows"][:-1]))
            self.assertTrue(all(w["n_turns"] <= size and w["last_id"] <= CONSOLIDATED for w in receipt["windows"]))
        for bad in ("0", str(CONSOLIDATE_WINDOW_MAX + 1)):
            rc, _, err = self.run_main("--dry-run", "--window-turns", bad)
            self.assertEqual(rc, 2, bad)
            self.assertIn("--window-turns", err)

    def _run_with_real_config(self, text, extra_env=None):
        """本物の設定 (text) を RAIYA_CONFIG に置いて --dry-run を走らせる。戻り値: call_llm の時点の設定の組のリスト (本物の設定が変わっていないことも確かめる)。
        時計は 1 秒ずつ進む偽にして、llm_ms を 1000 にする (0 のままでは比の分母が決まらない)。"""
        real_cfg = os.path.join(self.root, "real_config.yaml")
        with open(real_cfg, "w", encoding="utf-8") as f:
            f.write(text)
        before = _digest(real_cfg)
        original = bench._fake_call_llm
        seen = []
        ticks = iter(range(0, 1000))
        clock = mock.Mock(monotonic=lambda: float(next(ticks)))

        def spy(prompt, max_tokens=1024, purpose=None, usage=None, schema=None):
            values = config.get().values
            seen.append((values.get("llm.backend"), values.get("llm.model"), values.get("llm.timeout_sec"),
                         values.get("llm.effort")))
            return original(prompt, max_tokens, purpose, usage)

        env = {"RAIYA_CONFIG": real_cfg}
        env.update(extra_env or {})
        with mock.patch.dict(os.environ, env), mock.patch.object(bench, "_fake_call_llm", spy), \
                mock.patch.object(bench, "time", clock):
            rc, _, _ = self.run_main("--dry-run", "--windows", "1", "--levels", "default,low")
            self.assertEqual(os.environ["RAIYA_CONFIG"], real_cfg)
        self.assertEqual(rc, 0)
        self.assertEqual(_digest(real_cfg), before)  # 本物の設定は読むだけ
        return seen

    def test_tmp_config_carries_the_real_anthropic_model_and_timeout(self):
        seen = self._run_with_real_config(
            "version: 1\nllm:\n  backend: anthropic-api\n  model: my-model\n  timeout_sec: 7\n")
        self.assertEqual(seen, [("anthropic-api", "my-model", 7, None), ("anthropic-api", "my-model", 7, "low")])
        receipt = self.receipt()
        self.assertEqual((receipt["model"], receipt["timeout_sec"]), ("my-model", 7))
        self.assertEqual([r["llm_ms"] for r in receipt["runs"]], [1000, 1000])
        self.assertEqual(receipt["summary"]["default"]["max_ratio_to_timeout"], round(1000 / 7000, 4))

    def test_tmp_config_does_not_carry_a_model_of_another_backend_but_keeps_the_timeout(self):
        # 本物の backend が openai-api: その model (gpt の名前) を anthropic-api へ写さない。env の RAIYA_MODEL も効かせない。
        seen = self._run_with_real_config(
            "version: 1\nllm:\n  backend: openai-api\n  model: gpt-x\n  timeout_sec: 7\n",
            extra_env={"RAIYA_MODEL": "gpt-from-env"})
        self.assertEqual(seen, [("anthropic-api", None, 7, None), ("anthropic-api", None, 7, "low")])
        receipt = self.receipt()
        self.assertEqual((receipt["model"], receipt["timeout_sec"]), (backend.DEFAULT_ANTHROPIC_API_MODEL, 7))
        self.assertEqual(receipt["summary"]["default"]["max_ratio_to_timeout"], round(1000 / 7000, 4))

    def test_without_a_real_config_the_defaults_are_recorded(self):
        self.run_main("--dry-run", "--windows", "1")
        receipt = self.receipt()
        self.assertEqual(receipt["timeout_sec"], backend.REQUEST_TIMEOUT_SEC)
        self.assertEqual(receipt["model"], backend.DEFAULT_ANTHROPIC_API_MODEL)

    def test_prompt_is_the_one_consolidate_builds(self):
        # 同じ台帳の窓 (往復 1〜10) を engine.consolidate が組むプロンプトと、測定スクリプトが組むものを突き合わせる。
        fresh = os.path.join(self.root, "fresh")
        engine = MemoryEngine(state_dir=fresh, new_life=False)
        for i in range(1, TURNS + 1):
            engine.record_turn("TOK{:02d} {} ユーザーの発言 {}".format(i, SECRET, i),
                               "アシスタントの返答 {} {}".format(SECRET, i), session_id="s1")
        expected = []
        with mock.patch.object(backend, "call_llm", lambda prompt, **kw: expected.append(prompt) or "[]"):
            self.assertEqual(engine.consolidate()["window"], list(range(1, 11)))
        seen = {}

        def spy(prompt, max_tokens=1024, purpose=None, usage=None, schema=None):
            seen.setdefault(prompt, None)
            return "[]"

        with mock.patch.object(bench, "_fake_call_llm", spy):
            self.run_main("--dry-run", "--windows", "99", "--levels", "default",
                          "--window-turns", str(CONSOLIDATE_WINDOW_MAX))
        self.assertEqual(len(expected), 1)
        self.assertIn(expected[0], seen)  # 往復 1〜10 の窓のプロンプトが一字一句同じ
        self.assertEqual(len(seen), CONSOLIDATED // CONSOLIDATE_WINDOW_MAX)

    def _scenario(self, condition_sets, users=None, assistants=None, projects=None, tag=""):
        """種子を植えた台帳 A (往復 1〜10 を fake LLM の提案で統合。condition_sets の 1 組ごとに 1 本、根拠は往復 1, 2, ... の発話そのもの) と、その複製 B (往復 40 まで統合済みの印だけ付ける)。
        戻り値: A の consolidate が往復 11〜20 について組んだプロンプト (B に対し測定スクリプトが組むものと比べる)。
        users / assistants = {往復の番号: 発話} でその往復の発話を差し替える。projects = {往復の番号: project}。
        植える提案の根拠 (span) は、偶数番は往復 n+1 の利用者の発話そのもの、奇数番は往復 n+1 のアシスタントの発話そのもの。"""
        users = users or {}
        assistants = assistants or {}
        projects = projects or {}
        state_a = os.path.join(self.root, "state_a" + tag)
        engine = MemoryEngine(state_dir=state_a, new_life=False)
        for i in range(1, TURNS + 1):
            user = users.get(i, "TOK{:02d} {} ユーザーの発言 {}".format(i, SECRET, i))
            engine.record_turn(user, assistants.get(i, "アシスタントの返答 {} {}".format(SECRET, i)), session_id="s1",
                               project=projects.get(i))

        def evidence(n):
            # 偶数番は利用者の発話 (圓成實)、奇数番はアシスタントの発話 (依他起): 同じ kind で class が違えば併合されず、別々の種子になる
            if n % 2 == 0:
                return {"source": "user", "span": users.get(n + 1, "TOK{:02d} {} ユーザーの発言 {}".format(n + 1, SECRET, n + 1))}
            return {"source": "assistant", "span": assistants.get(n + 1, "アシスタントの返答 {} {}".format(SECRET, n + 1))}

        contents = ["植えた種子: フック再入の回避", "別件の記録 xyz 設定の置き場"]
        planted = json.dumps([{
            "action": "new", "target_id": None, "content": contents[n], "conditions": conditions,
            "polarity": "無記",
            "evidence": [evidence(n)],
        } for n, conditions in enumerate(condition_sets)], ensure_ascii=False)
        with mock.patch.object(backend, "call_llm", lambda prompt, **kw: planted):
            first = engine.consolidate()
        self.assertEqual(first["window"], list(range(1, 11)))
        self.assertEqual(len(first["decisions"]), len(condition_sets))
        self.assertTrue(all(d["seed"] is not None and d["is_new"] for d in first["decisions"]))  # 種子が植わった
        state_b = os.path.join(self.root, "state_b" + tag)
        shutil.copytree(state_a, state_b)
        self.db = os.path.join(state_b, "raiya.db")
        engine_b = MemoryEngine(state_dir=state_b, new_life=False)
        engine_b._locked(lambda: engine_b.ledger.mark_consolidated(CONSOLIDATED), with_ledger=True, grant="imprint")
        expected = []
        with mock.patch.object(backend, "call_llm", lambda prompt, **kw: expected.append(prompt) or "[]"):
            self.assertEqual(engine.consolidate()["window"], list(range(11, 21)))
        return expected[0]

    def _bench_prompts(self):
        seen = {}

        def spy(prompt, max_tokens=1024, purpose=None, usage=None, schema=None):
            seen.setdefault(prompt, None)
            return "[]"

        with mock.patch.object(bench, "_fake_call_llm", spy):
            rc, _, err = self.run_main("--dry-run", "--windows", "99", "--levels", "default",
                          "--window-turns", str(CONSOLIDATE_WINDOW_MAX))
        self.assertEqual(rc, 0, err)
        return seen

    def test_prompt_matches_consolidate_with_seeded_index(self):
        pair = ["SECRETBODY", "ユーザーの発言"]
        expected = self._scenario([pair, pair + ["アシスタントの返答"]])
        # 索引 (related・groups) が空でない場面であること
        self.assertNotIn("【既存の記録: この台帳の語に触れたもの】\n(無し)", expected)
        self.assertNotIn("【既存の記録の群 (見出し)】\n(無し)", expected)
        self.assertIn("植えた種子", expected)
        self.assertIn(expected, self._bench_prompts())

    def test_prompt_matches_consolidate_with_truncated_turn(self):
        # 縁の語 MIDDLEWORD は往復 15 の発話の「切り詰めで省かれる中間」にだけ在る (種子の根拠の往復 1 にも要る)。
        # 索引の照合が切り詰め後の本文で行われなければ、スクリプトの索引にだけ種子が現れてプロンプトが食い違う。
        users = {1: "TOK01 {} ユーザーの発言 1 MIDDLEWORD MIDDLEWORD2".format(SECRET),
                 15: "X" * 1500 + " MIDDLEWORD MIDDLEWORD2 " + "Y" * 1500}
        expected = self._scenario([["MIDDLEWORD", "MIDDLEWORD2"]], users=users)
        self.assertIn("<elided", expected)
        self.assertNotIn("MIDDLEWORD", expected)  # 省かれた中間も縁の語も、プロンプトには出ない
        self.assertIn("【既存の記録: この台帳の語に触れたもの】\n(無し)", expected)  # 切り詰め後の本文には縁が無い
        self.assertIn(expected, self._bench_prompts())

    def test_prompt_matches_consolidate_with_assistant_only_index(self):
        # 縁の語 (ASTWORD1・ASTWORD2) は往復 11〜20 ではアシスタントの発話にだけ在る (種子の根拠は往復 1 の利用者の発話)。
        words = ["ASTWORD1", "ASTWORD2"]
        seed_user = "TOK01 {} ユーザーの発言 1 ASTWORD1 ASTWORD2".format(SECRET)
        # (a) アシスタントの発話の本文にある → 索引に種子が載る (アシスタント側の本文が索引の照合に渡らなければ食い違う)
        shown = self._scenario([words], users={1: seed_user}, tag="_a",
                               assistants={12: "返答 ASTWORD1 と ASTWORD2 を使った"})
        self.assertIn("植えた種子", shown)
        self.assertIn(shown, self._bench_prompts())
        # (b) 切り詰めの上限を超える発話の、省かれる中間にだけある → 索引に載らない (切り詰め後の本文で照合しなければ食い違う)
        hidden = self._scenario([words], users={1: seed_user}, tag="_b",
                                assistants={15: "X" * 1500 + " ASTWORD1 ASTWORD2 " + "Y" * 1500})
        self.assertIn("<elided", hidden)
        self.assertNotIn("植えた種子", hidden)
        self.assertIn(hidden, self._bench_prompts())

    def test_prompt_matches_consolidate_with_project_scoped_index(self):
        # 往復 1 は project a・往復 2 は project b。それぞれの往復を根拠にした種子が、各 project に植わる。
        # 往復 11〜20 は project a: 索引に載るのは project a の種子だけ (project の集合を窓から取らなければ食い違う)。
        pair = ["SECRETBODY", "ユーザーの発言"]
        projects = {i: "/proj/a" for i in range(11, 21)}
        projects.update({1: "/proj/a", 2: "/proj/b"})
        expected = self._scenario([pair, pair], projects=projects)
        self.assertIn("植えた種子", expected)  # project a の種子は載る
        self.assertNotIn("別件の記録", expected)  # project b の種子は載らない (project の違いで索引の中身が変わる)
        self.assertIn("(project: /proj/a)", expected)
        self.assertIn(expected, self._bench_prompts())

    def test_receipt_carries_no_conversation_text(self):
        rc, _, _ = self.run_main("--dry-run", "--windows", "2", "--levels", "default,low")
        self.assertEqual(rc, 0)
        with open(self.out, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn(SECRET, text)
        self.assertNotIn("TOK0", text)
        self.assertNotIn("ユーザーの発言", text)
        receipt = self.receipt()
        self.assertEqual(len(receipt["runs"]), 4)
        for run in receipt["runs"]:
            self.assertEqual(set(run) - {"error"}, {"window", "level", "structured", "llm_ms", "usage", "raw_len",
                                                   "unparseable", "proposals", "sansho", "off_enum"})
        self.assertTrue(all(r["usage"]["input_tokens"] > 0 and r["usage"]["output_tokens"] > 0 for r in receipt["runs"]))
        self.assertTrue(receipt["dry_run"])
        self.assertTrue(receipt["complete"])
        self.assertTrue(all(w["prompt_len"] > 0 and "prompt" not in w for w in receipt["windows"]))

    def test_source_db_is_not_written_and_scratch_is_removed(self):
        before = {n: _digest(os.path.join(self.prod, n)) for n in os.listdir(self.prod)}
        rc, _, _ = self.run_main("--dry-run", "--windows", "2")
        self.assertEqual(rc, 0)
        self.assertEqual({n: _digest(os.path.join(self.prod, n)) for n in os.listdir(self.prod)}, before)
        self.assertEqual(os.listdir(self.scratch), [])  # 複製・tmp の設定は消えている

    def test_out_inside_the_state_dir_is_refused(self):
        self.out = os.path.join(self.prod, "receipt.json")
        rc, _, err = self.run_main("--dry-run")
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(self.out))
        self.assertIn("state dir", err)

    def test_env_and_config_cache_are_restored(self):
        with mock.patch.dict(os.environ, {"RAIYA_BACKEND": "command", "RAIYA_CONFIG": ""}):
            self.run_main("--dry-run", "--windows", "1")
            self.assertEqual(os.environ["RAIYA_BACKEND"], "command")
            self.assertEqual(os.environ["RAIYA_CONFIG"], "")
            self.assertEqual(config.get().values, {})


class TestStructuredArms(_Case):
    """--structured off,on と --windows-from (設計書 2026-12-05-structured-outputs-design.md T4)。本物の API は呼ばない。"""

    def write_receipt(self, windows):
        path = os.path.join(self.root, "x72.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"windows": [{"first_id": a, "last_id": b} for a, b in windows]}, f)
        return path

    def open_engine(self):
        return MemoryEngine(state_dir=self.prod, new_life=False)

    def test_windows_from_receipt_reproduces_the_ids(self):
        path = self.write_receipt([(1, 5), (11, 15), (21, 25)])
        windows, total = bench.windows_from_receipt(self.open_engine(), path, 25)
        self.assertEqual(total, 3)
        self.assertEqual([[t.id for t in w["turns"]] for w in windows],
                         [[1, 2, 3, 4, 5], [11, 12, 13, 14, 15], [21, 22, 23, 24, 25]])
        self.assertTrue(all("view" in w for w in windows))

    def test_windows_from_with_windows_takes_the_first_n(self):
        path = self.write_receipt([(1, 5), (11, 15), (21, 25)])
        rc, _, err = self.run_main("--dry-run", "--windows", "1", "--windows-from", path)
        self.assertEqual(rc, 0, err)
        receipt = self.receipt()
        self.assertEqual([(w["first_id"], w["last_id"]) for w in receipt["windows"]], [(1, 5)])
        self.assertEqual(receipt["windows_from"], path)
        self.assertEqual(receipt["windows_available"], 3)
        rc, _, err = self.run_main("--dry-run", "--windows-from", path)  # 既定の 25 は受領書の全部
        self.assertEqual(rc, 0, err)
        self.assertEqual([(w["first_id"], w["last_id"]) for w in self.receipt()["windows"]],
                         [(1, 5), (11, 15), (21, 25)])

    def test_windows_from_rejects_ids_beyond_consolidated(self):
        engine = self.open_engine()
        for windows in ([(41, 45)], [(1, 5), (38, 42)], [(0, 4)], [(5, 1)]):
            with self.subTest(windows=windows):
                with self.assertRaises(bench.BenchError):
                    bench.windows_from_receipt(engine, self.write_receipt(windows), 25)
        rc, _, err = self.run_main("--dry-run", "--windows-from", self.write_receipt([(41, 45)]))
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(self.out))

    def test_windows_from_rejects_a_malformed_receipt(self):
        path = os.path.join(self.root, "bad.json")
        for text in ("not json", "[]", '{"windows": []}', '{"windows": [{"first_id": "1", "last_id": 5}]}'):
            with self.subTest(text=text):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                with self.assertRaises(bench.BenchError):
                    bench.windows_from_receipt(self.open_engine(), path, 25)

    def test_windows_from_rejects_a_gap_in_the_ledger(self):
        engine = self.open_engine()
        real = engine.ledger.turns_by_ids
        # 統合済みの範囲 (1〜5) から 1 行を欠かした台帳を返させる
        short = lambda ids: [t for t in real(ids) if t.id != 3]
        path = self.write_receipt([(1, 5)])
        with mock.patch.object(engine.ledger, "turns_by_ids", short):
            with self.assertRaises(bench.BenchError) as cm:
                bench.windows_from_receipt(engine, path, 25)
        self.assertIn("揃っていません", str(cm.exception))

    def test_windows_from_records_no_window_turns_option(self):
        path = self.write_receipt([(1, 3), (11, 13)])
        rc, _, err = self.run_main("--dry-run", "--windows-from", path, "--window-turns", "7")
        self.assertEqual(rc, 0, err)
        receipt = self.receipt()
        self.assertIsNone(receipt["window_turns"])  # 窓の大きさは受領書から取る (--window-turns は使わない)
        self.assertEqual([w["n_turns"] for w in receipt["windows"]], [3, 3])

    def test_windows_from_missing_file_is_refused(self):
        rc, _, err = self.run_main("--dry-run", "--windows-from", os.path.join(self.root, "nope.json"))
        self.assertEqual(rc, 2)
        self.assertIn("--windows-from", err)

    def test_structured_arm_writes_the_key_to_tmp_config(self):
        cfg_path = os.path.join(self.root, "tmp_config.yaml")
        env = bench._Env(cfg_path)
        with env:
            env.use_level("default", True)
            with open(cfg_path, encoding="utf-8") as f:
                self.assertIn("  structured_outputs: true\n", f.read())
            self.assertIs(backend._resolve(config.get()).structured_outputs, True)
            env.use_level("default", False)
            with open(cfg_path, encoding="utf-8") as f:
                self.assertNotIn("structured_outputs", f.read())
            self.assertIs(backend._resolve(config.get()).structured_outputs, False)
            env.use_level("low")
            self.assertIs(backend._resolve(config.get()).structured_outputs, False)

    def test_parse_arms(self):
        self.assertEqual(bench.parse_arms("off,on"), ["off", "on"])
        self.assertEqual(bench.parse_arms("on"), ["on"])
        for bad in ("", "on,on", "maybe", "off,"):
            with self.subTest(bad=bad):
                with self.assertRaises(bench.BenchError):
                    bench.parse_arms(bad)
        rc, _, err = self.run_main("--dry-run", "--structured", "on,on")
        self.assertEqual(rc, 2)
        self.assertIn("--structured", err)

    def test_cells_alternate_order_on_odd_windows(self):
        used = []

        def call_llm(prompt, max_tokens=1024, purpose=None, usage=None, schema=None):
            return "[]"

        windows = [{"id": "a", "prompt": "p", "turns": []}, {"id": "b", "prompt": "p", "turns": []}]
        env = mock.Mock()
        env.use_level = lambda level, structured=False: used.append(structured)
        runs = []
        bench.run_bench(windows, ["default"], env, call_llm, runs, arms=["off", "on"])
        self.assertEqual([r["structured"] for r in runs], [False, True, True, False])
        self.assertEqual([r["window"] for r in runs], ["a", "a", "b", "b"])
        self.assertEqual(used, [False, True, True, False])  # 呼ぶ前に、その組の設定へ切り替えている

    def test_bench_passes_the_same_schema_as_engine(self):
        from raiya.engine import _consolidation_schema
        seen = []
        original = bench._fake_call_llm

        def spy(prompt, max_tokens=1024, purpose=None, usage=None, schema=None):
            seen.append(schema)
            return original(prompt, max_tokens, purpose, usage)

        with mock.patch.object(bench, "_fake_call_llm", spy):
            rc, _, err = self.run_main("--dry-run", "--windows", "2", "--levels", "default")
        self.assertEqual(rc, 0, err)
        self.assertEqual(seen, [_consolidation_schema()] * 2)

    def test_off_enum_counts_values_outside_the_constants(self):
        from raiya.ledger import LedgerTurn
        turns = [LedgerTurn(user_text="ユーザーはタブ幅を4にすると言った", assistant_text="返答", id=1)]
        good = {"kind": "決定", "action": "new", "target_id": None, "content": "c", "conditions": ["タブ幅"],
                "polarity": "無記", "evidence": [{"source": "user", "span": "タブ幅を4にする"}]}
        raw = json.dumps({"proposals": [
            good,
            dict(good, action="Reinforce", evidence=[{"source": "User", "span": "タブ幅を4にする"}]),  # 外れ 2
            {"content": "kind の欄が無い", "conditions": ["タブ幅"], "evidence": [{"source": "user", "span": "x"}]},  # 数えない
        ]}, ensure_ascii=False)
        self.assertEqual(bench.analyse(raw, turns)["off_enum"], 2)
        bad_kind = json.dumps([dict(good, kind="メモ", polarity="良い")], ensure_ascii=False)
        self.assertEqual(bench.analyse(bad_kind, turns)["off_enum"], 2)
        self.assertEqual(bench.analyse(json.dumps([good], ensure_ascii=False), turns)["off_enum"], 0)
        self.assertEqual(bench.analyse("配列ではない", turns)["off_enum"], 0)

    def test_dry_run_on_arm_returns_wrapped_and_parses(self):
        rc, _, err = self.run_main("--dry-run", "--windows", "2", "--structured", "off,on", "--levels", "default")
        self.assertEqual(rc, 0, err)
        receipt = self.receipt()
        self.assertEqual(receipt["structured"], ["off", "on"])
        self.assertIsNone(receipt["windows_from"])
        self.assertEqual(sorted(receipt["summary"]), ["default/off", "default/on"])
        off, on = receipt["summary"]["default/off"], receipt["summary"]["default/on"]
        self.assertEqual((off["unparseable"], on["unparseable"]), (0, 0))
        self.assertEqual(off["proposals_total"], on["proposals_total"])
        self.assertGreater(off["proposals_total"], 0)
        self.assertEqual((off["off_enum_total"], on["off_enum_total"]), (0, 0))
        by_window = {}
        for r in receipt["runs"]:
            by_window.setdefault(r["window"], {})[r["structured"]] = r["raw_len"]
        for window, lens in by_window.items():
            self.assertGreater(lens[True], lens[False], window)  # on は {"proposals": [...]} に包まれて返る

    def test_single_arm_summary_keys_are_unchanged(self):
        runs = [{"window": "w", "level": level, "llm_ms": 1000, "usage": None} for level in ("default", "low")]
        s = bench.summarize(runs, ["default", "low"], 60)
        self.assertEqual(sorted(s), ["default", "low"])
        self.assertEqual(s["default"]["off_enum_total"], 0)
        s = bench.summarize(runs, ["default", "low"], 60, arms=["on"])
        self.assertEqual(sorted(s), ["default", "low"])

    def test_two_arm_summary_splits_by_structured_and_sums_off_enum(self):
        def run(structured, off_enum):
            return {"window": "w", "level": "default", "structured": structured, "llm_ms": 1000, "usage": None,
                    "off_enum": off_enum}

        runs = [run(False, 1), run(True, 2), run(True, 3)]
        s = bench.summarize(runs, ["default"], 60, arms=["off", "on"])
        self.assertEqual((s["default/off"]["calls"], s["default/off"]["off_enum_total"]), (1, 1))
        self.assertEqual((s["default/on"]["calls"], s["default/on"]["off_enum_total"]), (2, 5))

    def test_plan_counts_the_arms_and_calls_nothing(self):
        with mock.patch.object(backend, "call_llm", side_effect=AssertionError("API を呼んではいけない")):
            rc, out, _ = self.run_main("--windows", "2", "--structured", "off,on")
        self.assertEqual(rc, 0)
        self.assertIn("呼び出し 8 回", out)  # 2 窓 x 既定 2 水準 x 2 群
        self.assertFalse(os.path.exists(self.out))


class TestNoYes(_Case):
    def test_without_yes_it_prints_the_plan_and_calls_nothing(self):
        with mock.patch.object(backend, "call_llm", side_effect=AssertionError("API を呼んではいけない")) as real, \
                mock.patch.object(bench, "_fake_call_llm", side_effect=AssertionError("呼んではいけない")):
            rc, out, _ = self.run_main("--windows", "3")
        self.assertEqual(rc, 0)
        real.assert_not_called()
        self.assertIn("呼び出し 6 回", out)  # 3 窓 x 既定 2 水準
        self.assertIn("入力の見込み", out)
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(os.listdir(self.scratch), [])

    def test_yes_without_key_stops_before_calling(self):
        with mock.patch.dict(os.environ, {}, clear=False) as env, \
                mock.patch.object(backend, "call_llm", side_effect=AssertionError("呼んではいけない")):
            env.pop("ANTHROPIC_API_KEY", None)
            rc, _, err = self.run_main("--yes", "--windows", "1")
        self.assertEqual(rc, 2)
        self.assertIn("ANTHROPIC_API_KEY", err)

    def test_bad_levels_are_refused(self):
        for levels in ("default,ultra", "", "low,low"):
            with self.subTest(levels=levels):
                rc, _, _ = self.run_main("--dry-run", "--levels", levels)
                self.assertEqual(rc, 2)


class TestRunAndSummary(unittest.TestCase):
    def setUp(self):
        self.window = {"id": "1-2", "prompt": "p", "turns": []}

    def _env(self):
        env = mock.Mock()
        env.use_level = mock.Mock()
        return env

    def test_backend_error_is_recorded_without_its_detail(self):
        calls = []

        def call_llm(prompt, max_tokens=1024, purpose=None, usage=None, schema=None):
            calls.append(1)
            usage.update(input_tokens=7)
            if len(calls) == 1:
                raise backend.BackendError("anthropic-api が応答を辞退しました", detail="DETAILBODY", retryable=False)
            return "これは配列ではない"

        runs = []
        bench.run_bench([self.window], ["default", "low"], self._env(), call_llm, runs)
        self.assertEqual(runs[0]["error"], {"reason": "anthropic-api が応答を辞退しました", "detail_len": 10,
                                            "retryable": False})
        self.assertEqual(runs[0]["usage"], {"input_tokens": 7})
        self.assertNotIn("DETAILBODY", json.dumps(runs, ensure_ascii=False))
        self.assertTrue(runs[1]["unparseable"])
        self.assertIsNone(runs[1]["proposals"])
        self.assertNotIn("error", runs[1])

    def test_analyse_counts_proposals_and_sansho_from_the_gate(self):
        from raiya.ledger import LedgerTurn
        turns = [LedgerTurn(user_text="ユーザーはタブ幅を4にすると言った", assistant_text="アシスタントは flock を提案した", id=1)]

        def item(span, source):
            return {"action": "new", "target_id": None, "content": "c", "conditions": ["タブ幅"], "polarity": "無記",
                    "evidence": [{"source": source, "span": span}]}

        raw = json.dumps([item("タブ幅を4にする", "user"), item("flock を提案した", "assistant"), item("どこにも無い文", "user")],
                         ensure_ascii=False)
        result = bench.analyse(raw, turns)
        self.assertEqual(result, {"unparseable": False, "proposals": 3,
                                  "sansho": {"圓成實": 1, "依他起": 1, "遍計所執": 1}, "off_enum": 0})
        self.assertEqual(bench.analyse("[]", turns), {"unparseable": False, "proposals": 0, "sansho": {}, "off_enum": 0})
        self.assertEqual(bench.analyse("配列ではない", turns), {"unparseable": True, "proposals": None, "sansho": {}, "off_enum": 0})

    def test_analyse_gate_cut_quote_is_quarantined(self):
        from raiya.ledger import GATE_CUT_CHAR, LedgerTurn
        user = "前半の文{}後半の文".format(GATE_CUT_CHAR)
        turns = [LedgerTurn(user_text=user, assistant_text="返答", id=1)]
        quoted = {"action": "new", "target_id": None, "content": "c", "conditions": ["前半の文"], "polarity": "無記",
                  "evidence": [{"source": "user", "span": user}]}
        plain = dict(quoted, evidence=[{"source": "user", "span": "前半の文"}])
        # 区切りの字を含む提案は、本文を空にした窓で判定する = 必ず遍計所執 (本文に在っても接地させない)
        self.assertEqual(bench.analyse(json.dumps([quoted], ensure_ascii=False), turns)["sansho"], {"遍計所執": 1})
        self.assertEqual(bench.analyse(json.dumps([plain], ensure_ascii=False), turns)["sansho"], {"圓成實": 1})

    def test_summary_numbers(self):
        def run(level, ms, out=None, inp=None, error=False, unparseable=False, sansho=None, proposals=None):
            r = {"window": "w", "level": level, "llm_ms": ms,
                 "usage": {"output_tokens": out, "input_tokens": inp} if out is not None else None}
            if error:
                r["error"] = {"reason": "x", "detail_len": 0, "retryable": True}
            if unparseable:
                r["unparseable"] = True
            r["sansho"] = sansho or {}
            r["proposals"] = proposals
            return r

        runs = [
            run("default", 1000, 10, 100, proposals=2, sansho={"圓成實": 1, "依他起": 1}),
            run("default", 3000, 30, 100, unparseable=True),
            run("default", 2000, 20, 100, proposals=1, sansho={"遍計所執": 1}),
            run("default", 4000, error=True),
            run("low", 500, 5, 50, proposals=1, sansho={"圓成實": 1}),
            run("low", 30000, 6, 50, proposals=0, sansho={}),
        ]
        s = bench.summarize(runs, ["default", "low"], 60)
        d, low = s["default"], s["low"]
        self.assertEqual((d["calls"], d["failures"], d["unparseable"]), (4, 1, 1))
        self.assertEqual((d["llm_ms_median"], d["llm_ms_p90"], d["llm_ms_max"]), (2500, 4000, 4000))
        self.assertEqual((d["output_tokens_median"], d["output_tokens_total"], d["input_tokens_total"]), (20, 60, 300))
        self.assertEqual(d["sansho"], {"圓成實": 1, "依他起": 1, "遍計所執": 1})
        self.assertEqual(d["proposals_total"], 3)
        self.assertEqual(round(d["max_ratio_to_timeout"], 4), round(4 / 60, 4))
        self.assertEqual((low["llm_ms_median"], low["llm_ms_max"], low["max_ratio_to_timeout"]), (15250, 30000, 0.5))
        self.assertEqual((low["output_tokens_total"], low["input_tokens_total"]), (11, 100))

    def test_percentile_is_nearest_rank(self):
        self.assertEqual(bench.percentile(list(range(1, 11)), 90), 9)
        self.assertEqual(bench.percentile([5], 90), 5)
        self.assertIsNone(bench.percentile([], 90))


if __name__ == "__main__":
    unittest.main()
