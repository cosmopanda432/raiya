"""recall_latency_harness.py (休眠と蓄積 設計書 §3.1) を小さい N で回す。LLM は使わない。

自作の tmp に `--out` するだけで、`receipts/recall_latency.json` には触れない (sha256 で確認)。
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import recall_latency_harness as harness  # noqa: E402

REPO_RECEIPT = os.path.join(harness.BASE_DIR, "receipts", "recall_latency.json")


def _quiet_main(argv):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return harness.main(argv)


def _sha(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class TestRecallLatencyHarness(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="raiya_latency_test_")
        self.addCleanup(shutil.rmtree, self.out, ignore_errors=True)

    def test_small_run_writes_expected_shape_and_leaves_repo_receipt(self):
        before = _sha(REPO_RECEIPT)
        _quiet_main(["--out", self.out, "--sizes", "20", "--repeats", "1", "--no-hook"])
        self.assertEqual(_sha(REPO_RECEIPT), before)
        with open(os.path.join(self.out, "recall_latency.json"), encoding="utf-8") as f:
            data = json.load(f)
        for key in ("generated_at", "environment", "params", "budget", "rows",
                    "first_n_exceeding_soft", "first_n_exceeding_hard"):
            self.assertIn(key, data)
        self.assertEqual({r["variant"] for r in data["rows"]}, {"path", "nopath"})
        by = {r["variant"]: r for r in data["rows"]}
        self.assertEqual(by["nopath"]["stat_calls"], 0)
        self.assertGreater(by["path"]["stat_calls"], 0)
        for row in data["rows"]:
            self.assertEqual(row["n"], 20)
            self.assertIsNone(row["hook_ms"])
            self.assertGreater(row["recall_ms"]["median"], 0)
            self.assertGreater(row["db_bytes"], 0)
        self.assertIsNone(data["first_n_exceeding_soft"])
        self.assertEqual(data["budget"]["soft_ms"], 1000)
        self.assertEqual(data["budget"]["hard_ms"], 10000)

    def test_rows_carry_group_stats_and_narrative_len(self):
        _quiet_main(["--out", self.out, "--sizes", "30", "--repeats", "1", "--no-hook"])
        with open(os.path.join(self.out, "recall_latency.json"), encoding="utf-8") as f:
            data = json.load(f)
        for row in data["rows"]:
            gs = row["group_stats"]
            self.assertEqual(sorted(gs), ["group_ms", "groups", "max_size"])
            self.assertIsInstance(gs["groups"], int)
            self.assertIsInstance(gs["max_size"], int)
            self.assertIsInstance(gs["group_ms"], float)
            self.assertGreaterEqual(gs["group_ms"], 0)
            self.assertTrue(gs["groups"] == 0 or gs["max_size"] >= 2)
            self.assertIsInstance(row["narrative_len"], int)
            self.assertGreaterEqual(row["narrative_len"], 0)
            self.assertIsInstance(row["exceeds_group_ms"], bool)
        self.assertIn("group_first_n_exceeding_100ms", data)
        self.assertIsNone(data["group_first_n_exceeding_100ms"])
        self.assertEqual(data["budget"]["group_ms"], 100)
        self.assertIn("group_ms", data["first_n_exceeding_by_variant"])

    def test_environment_has_no_host_or_tmp_path(self):
        _quiet_main(["--out", self.out, "--sizes", "20", "--repeats", "1", "--no-hook"])
        with open(os.path.join(self.out, "recall_latency.json"), encoding="utf-8") as f:
            text = f.read()
        import platform
        if len(platform.node()) > 4:
            self.assertNotIn(platform.node(), text)
        self.assertNotIn(tempfile.gettempdir() + os.sep + "recall_latency_", text)
        self.assertEqual(sorted(json.loads(text)["environment"]),
                         ["cpu_count", "machine", "python", "release", "system"])

    def test_import_and_run_leave_environment_alone(self):
        before = dict(os.environ)
        _quiet_main(["--out", self.out, "--sizes", "20", "--repeats", "1", "--no-hook"])
        self.assertEqual(dict(os.environ), before)

    def test_bad_sizes_exit(self):
        with self.assertRaises(SystemExit):
            _quiet_main(["--out", self.out, "--sizes", "0"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "recall_latency.json")))


HOOK_KEYS = {"median", "max"}
FIRST_KEYS = ("exceeds_soft_first", "exceeds_hard_first")


class TestHookPhases(unittest.TestCase):
    """Issue #15: hook の計測を「最初のプロンプト」と「2 回目以降」に分ける。小さい N・繰り返し 1 回で、receipts/ には触れない。"""

    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="raiya_latency_phase_test_")
        self.addCleanup(shutil.rmtree, self.out, ignore_errors=True)

    def _no_repo_change(self, argv, name):
        repo = os.path.join(harness.BASE_DIR, "receipts", name)
        before = _sha(repo)
        _quiet_main(argv + ["--out", self.out])
        self.assertEqual(_sha(repo), before)
        with open(os.path.join(self.out, name), encoding="utf-8") as f:
            return json.load(f)

    def test_rows_carry_both_phases(self):
        data = self._no_repo_change(["--sizes", "20", "--repeats", "1"], "recall_latency.json")
        for row in data["rows"]:
            for key in ("hook_ms", "hook_first_ms"):
                self.assertEqual(set(row[key]), HOOK_KEYS, key)
                self.assertGreater(row[key]["median"], 0)
                self.assertGreaterEqual(row[key]["max"], row[key]["median"])
            for key in FIRST_KEYS + ("exceeds_soft", "exceeds_hard"):
                self.assertIsInstance(row[key], bool, key)
        for key in ("first_n_exceeding_soft_first", "first_n_exceeding_hard_first"):
            self.assertIn(key, data)
        self.assertEqual(set(data["first_n_exceeding_by_variant"]),
                         {"soft", "hard", "group_ms", "soft_first", "hard_first"})
        self.assertIn("hook_note", data["params"])
        self.assertIn("hook_first_ms", data["params"]["hook_note"])

    def test_no_hook_gives_none_for_first_phase(self):
        data = self._no_repo_change(["--sizes", "20", "--repeats", "1", "--no-hook"], "recall_latency.json")
        for row in data["rows"]:
            self.assertIsNone(row["hook_ms"])
            self.assertIsNone(row["hook_first_ms"])
            for key in FIRST_KEYS + ("exceeds_soft", "exceeds_hard"):
                self.assertIsNone(row[key], key)
        self.assertIsNone(data["first_n_exceeding_soft_first"])
        self.assertIsNone(data["first_n_exceeding_hard_first"])

    def test_logs_rows_carry_both_phases(self):
        args = ["--logs", "--n", "20", "--imprint-sizes", "0", "--manas-sizes", "0", "--combos", "0:0",
                "--quiet-combos", "0:0", "--repeats", "1"]
        data = self._no_repo_change(args, "recall_latency_logs.json")
        self.assertEqual(len(data["rows"]), 2)
        for row in data["rows"]:
            for key in ("hook_ms", "hook_first_ms"):
                self.assertEqual(set(row[key]), HOOK_KEYS, key)
            # --logs の行は exceeds_hard と exceeds_hard_first を持たない (hard は run() の判定だけ)。
            # exceeds_soft_first は measure_case の値のまま入る。
            self.assertNotIn("exceeds_hard", row)
            self.assertNotIn("exceeds_hard_first", row)
            for key in ("exceeds_soft_first", "exceeds_soft"):
                self.assertIsInstance(row[key], bool, key)
            self.assertEqual(row["exceeds_soft_first"], row["hook_first_ms"]["median"] > harness.SOFT_MS)
            self.assertEqual(row["exceeds_soft"], row["hook_ms"]["median"] > harness.SOFT_MS)
        self.assertIn("hook_note", data["params"])

    def test_logs_no_hook_first_is_none_and_soft_falls_back_to_recall(self):
        args = ["--logs", "--n", "20", "--imprint-sizes", "0", "--manas-sizes", "0", "--combos", "0:0",
                "--quiet-combos", "0:0", "--repeats", "1", "--no-hook"]
        data = self._no_repo_change(args, "recall_latency_logs.json")
        for row in data["rows"]:
            self.assertIsNone(row["hook_first_ms"])
            self.assertIsNone(row["exceeds_soft_first"])
            self.assertNotIn("exceeds_hard_first", row)
            self.assertEqual(row["exceeds_soft"], row["recall_ms"]["median"] > harness.SOFT_MS)

    def _case(self):
        """自作 tmp の下に N=20 の case を 1 つ (環境は _isolate_env で切り離し、patch.dict で戻す)。"""
        import raiya.engine
        root = tempfile.mkdtemp(prefix="raiya_latency_phase_case_")
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        harness._isolate_env()
        patcher2 = mock.patch.object(harness, "MemoryEngine", raiya.engine.MemoryEngine, create=True)
        patcher2.start()
        self.addCleanup(patcher2.stop)
        projects = {}
        for name in ("P0", "P1", "P2"):
            d = os.path.join(root, "proj_" + name)
            os.makedirs(d)
            projects[name] = os.path.realpath(d)
        loc_dir = os.path.join(root, "loc")
        os.makedirs(loc_dir)
        return harness._Case(root, 20, "nopath", harness._plan(20), projects, projects["P0"], loc_dir)

    @staticmethod
    def _state(case):
        """(この session の session_lives の行が在るか, 現在の life)。読み取りだけ。"""
        import sqlite3
        from raiya import storage
        from raiya.engine import MemoryEngine
        conn = sqlite3.connect(storage._ro_uri(case.db_path), uri=True)
        try:
            has_table = conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_lives'").fetchone()
            row = has_table and conn.execute("SELECT 1 FROM session_lives WHERE session_id=?",
                                             (harness.HOOK_SESSION_ID,)).fetchone()
        finally:
            conn.close()
        return row is not None, MemoryEngine(state_dir=case.state_dir, new_life=False).life

    def _observe(self, case, phase):
        """_time_hook の中で本物の hook が走るたびに、その前後の _state を記録する。"""
        calls = []
        real = harness._run_hook

        def spy(c):
            before = self._state(c)
            ms = real(c)
            calls.append((before, self._state(c)))
            return ms

        with mock.patch.object(harness, "_run_hook", spy):
            harness._time_hook(case, phase)
        return calls

    def test_first_phase_times_the_run_that_begins_the_life(self):
        case = self._case()
        calls = self._observe(case, "first")
        self.assertEqual(len(calls), 1)  # 計時の 1 回だけ (準備に hook を走らせない)
        (had_before, life_before), (has_after, life_after) = calls[0]
        self.assertFalse(had_before)
        self.assertTrue(has_after)
        self.assertEqual(life_after, life_before + 1)

    def test_later_phase_times_a_run_after_the_life_was_begun(self):
        case = self._case()
        calls = self._observe(case, "later")
        self.assertEqual(len(calls), 2)  # 準備 (計時の外) と計時の 1 回
        (prep_had, prep_life), (prep_has, prep_life_after) = calls[0]
        self.assertFalse(prep_had)
        self.assertTrue(prep_has)
        self.assertEqual(prep_life_after, prep_life + 1)
        (had_before, life_before), (has_after, life_after) = calls[1]
        self.assertTrue(had_before)
        self.assertTrue(has_after)
        self.assertEqual(life_after, life_before)

    def _rows_with_fake_phase_times(self, measure):
        """_time_hook を相ごとの決まった値 (最初 2000 ms・2 回目以降 500 ms) に差し替え、閾値を 1000 に下げて行を作る。"""
        case = self._case()
        fake = lambda c, phase: {"first": 2000.0, "later": 500.0}[phase]  # noqa: E731
        with mock.patch.object(harness, "_time_hook", fake), \
                mock.patch.object(harness, "SOFT_MS", 1000), mock.patch.object(harness, "HARD_MS", 1000):
            return measure(case, 1, True)

    def test_each_key_is_judged_from_its_own_phase(self):
        row = self._rows_with_fake_phase_times(harness.measure_case)
        self.assertEqual(row["hook_first_ms"], {"median": 2000.0, "max": 2000.0})
        self.assertEqual(row["hook_ms"], {"median": 500.0, "max": 500.0})
        self.assertIs(row["exceeds_soft_first"], True)
        self.assertIs(row["exceeds_hard_first"], True)
        self.assertIs(row["exceeds_soft"], False)
        self.assertIs(row["exceeds_hard"], False)

    def test_logs_row_judges_each_key_from_its_own_phase(self):
        row = self._rows_with_fake_phase_times(harness.measure_logs_case)
        self.assertEqual(row["hook_first_ms"]["median"], 2000.0)
        self.assertEqual(row["hook_ms"]["median"], 500.0)
        self.assertIs(row["exceeds_soft_first"], True)
        self.assertIs(row["exceeds_soft"], False)
        self.assertNotIn("exceeds_hard_first", row)

    def test_hook_timing_wait_gets_no_timeout(self):
        """計時の待ちに timeout を渡さない (timeout つきの待ちは 50 ms 刻みで問い合わせ、hook_ms が段に切り上がる)。時間の閾値は使わない。"""
        case = self._case()
        waits = []

        class Spy(subprocess.Popen):
            def wait(self, timeout=None):
                waits.append(("wait", timeout))
                return super().wait(timeout)

            def communicate(self, input=None, timeout=None):
                waits.append(("communicate", timeout))
                return super().communicate(input, timeout)

        def no_run(*a, **k):
            raise AssertionError("subprocess.run は使わない")

        with mock.patch.object(subprocess, "Popen", Spy), mock.patch.object(subprocess, "run", no_run):
            ms = harness._run_hook(case)
        self.assertGreater(ms, 0)
        self.assertTrue(waits)
        for name, timeout in waits:
            self.assertIsNone(timeout, name)

    def test_hook_timing_starts_before_spawn(self):
        """hook_ms の区間は子の起動 (fork/exec) を含む: 計時の最初の perf_counter が Popen の生成より前。時間の閾値は使わない。"""
        case = self._case()
        events = []
        real_counter = harness.time.perf_counter

        def counter():
            events.append("perf_counter")
            return real_counter()

        class Spy(subprocess.Popen):
            def __init__(self, *a, **k):
                events.append("Popen")
                super().__init__(*a, **k)

        with mock.patch.object(harness.time, "perf_counter", counter), mock.patch.object(subprocess, "Popen", Spy):
            harness._run_hook(case)
        self.assertIn("Popen", events)
        self.assertIn("perf_counter", events)
        self.assertLess(events.index("perf_counter"), events.index("Popen"))

    def test_hung_hook_child_is_killed_and_harness_returns(self):
        """固まった子は一定の秒数の後に kill され、harness は戻る (子は自作の無害な sleep)。"""
        case = self._case()
        procs = []

        class Spy(subprocess.Popen):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                procs.append(self)

        with mock.patch.object(harness, "HOOK_ARGV", [sys.executable, "-c", "import time; time.sleep(60)"], create=True), \
                mock.patch.object(harness, "HOOK_KILL_SECONDS", 0.5, create=True), \
                mock.patch.object(subprocess, "Popen", Spy):
            with self.assertRaises(subprocess.TimeoutExpired):
                harness._run_hook(case)
        self.assertEqual(len(procs), 1)
        self.assertIsNotNone(procs[0].returncode)
        self.assertLess(procs[0].returncode, 0)  # signal で終わった

    def test_interrupt_during_wait_kills_child_reaps_it_and_cancels_timer(self):
        """communicate の最中の例外 (KeyboardInterrupt) でも、子は kill・回収され、同じ例外が出て、Timer は cancel される。"""
        import threading
        case = self._case()
        procs = []

        class Spy(subprocess.Popen):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                procs.append(self)

            def communicate(self, input=None, timeout=None):
                raise KeyboardInterrupt

        def reap():
            for p in procs:
                if p.poll() is None:
                    p.kill()
                p.wait()
                if p.stdin:
                    p.stdin.close()

        self.addCleanup(reap)
        with mock.patch.object(harness, "HOOK_ARGV", [sys.executable, "-c", "import time; time.sleep(60)"]), \
                mock.patch.object(subprocess, "Popen", Spy):
            with self.assertRaises(KeyboardInterrupt):
                harness._run_hook(case)
        self.assertEqual(len(procs), 1)
        self.assertIsNotNone(procs[0].returncode)  # 回収済み
        self.assertLess(procs[0].returncode, 0)  # signal で終わった
        timers = [t for t in threading.enumerate() if isinstance(t, threading.Timer)]
        for t in timers:
            t.join(5)  # cancel 済みなら Timer の thread はすぐ終わる (固定の待ちでなく、終わるのを待つ)
        self.assertFalse([t for t in timers if t.is_alive()])

    def test_hook_note_carries_the_kill_seconds_constant(self):
        """HOOK_NOTE の秒数は定数 HOOK_KILL_SECONDS から組む: 定数を替えた版を読み込むと文も替わる。"""
        import types
        with open(harness.__file__, encoding="utf-8") as f:
            src = f.read()
        old = "HOOK_KILL_SECONDS = 120"
        self.assertEqual(src.count(old), 1)
        mod = types.ModuleType("recall_latency_harness_variant")
        mod.__file__ = harness.__file__
        exec(compile(src.replace(old, "HOOK_KILL_SECONDS = 77"), harness.__file__, "exec"), mod.__dict__)
        self.assertIn("77秒", mod.HOOK_NOTE)
        self.assertNotIn("120秒", mod.HOOK_NOTE)
        self.assertIn("{}秒".format(harness.HOOK_KILL_SECONDS), harness.HOOK_NOTE)

    def _run_with_fake_first(self, first_ms):
        """run() を、最初 first_ms・2 回目以降 500 ms の決まった値で回す。soft と hard の閾値は違える。"""
        fake = lambda c, phase: {"first": first_ms, "later": 500.0}[phase]  # noqa: E731
        with mock.patch.object(harness, "_time_hook", fake), \
                mock.patch.object(harness, "SOFT_MS", 1000), mock.patch.object(harness, "HARD_MS", 3000):
            return harness.run([20], 1, True)

    def test_top_level_first_counts_are_judged_from_first_phase(self):
        data = self._run_with_fake_first(2000.0)  # soft (1000) を超え、hard (3000) は超えない
        by = data["first_n_exceeding_by_variant"]
        self.assertEqual(data["first_n_exceeding_soft_first"], 20)
        self.assertEqual(by["soft_first"], {"path": 20, "nopath": 20})
        self.assertIsNone(data["first_n_exceeding_hard_first"])
        self.assertIsNone(data["first_n_exceeding_soft"])
        self.assertIsNone(data["first_n_exceeding_hard"])
        for key in ("soft", "hard", "hard_first"):
            self.assertEqual(by[key], {"path": None, "nopath": None}, key)

    def test_top_level_hard_first_is_judged_from_first_phase(self):
        data = self._run_with_fake_first(4000.0)  # soft・hard の両方を超える
        by = data["first_n_exceeding_by_variant"]
        self.assertEqual(data["first_n_exceeding_hard_first"], 20)
        self.assertEqual(by["hard_first"], {"path": 20, "nopath": 20})
        self.assertEqual(data["first_n_exceeding_soft_first"], 20)
        self.assertIsNone(data["first_n_exceeding_hard"])
        self.assertIsNone(data["first_n_exceeding_soft"])
        self.assertEqual(by["hard"], {"path": None, "nopath": None})
        self.assertEqual(by["soft"], {"path": None, "nopath": None})

    def test_unknown_phase_is_refused(self):
        case = self._case()
        with self.assertRaises(ValueError):
            harness._time_hook(case, "second")


class TestRecallLatencyLogs(unittest.TestCase):
    """--logs (Issue #36/#37 の第一段)。小さい行数で回し、receipts/ には触れない。"""

    ARGS = ["--logs", "--n", "20", "--imprint-sizes", "0,30", "--manas-sizes", "0,10",
            "--combos", "30:10", "--quiet-combos", "30:0", "--repeats", "1", "--no-hook"]

    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="raiya_latency_logs_test_")
        self.addCleanup(shutil.rmtree, self.out, ignore_errors=True)

    def _run(self):
        before = {n: _sha(os.path.join(harness.BASE_DIR, "receipts", n))
                  for n in ("recall_latency.json", "recall_latency_logs.json")}
        _quiet_main(self.ARGS + ["--out", self.out])
        after = {n: _sha(os.path.join(harness.BASE_DIR, "receipts", n)) for n in before}
        self.assertEqual(before, after)
        self.assertFalse(os.path.exists(os.path.join(self.out, "recall_latency.json")))
        with open(os.path.join(self.out, "recall_latency_logs.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_shape_breakdown_and_sizes(self):
        data = self._run()
        for key in ("generated_at", "environment", "params", "budget", "rows"):
            self.assertIn(key, data)
        self.assertEqual([(r["imprint_log_rows"], r["manas_log_rows"]) for r in data["rows"]],
                         [(0, 0), (30, 0), (0, 10), (30, 10), (30, 0)])
        self.assertEqual([r["germinating"] for r in data["rows"]], [True] * 4 + [False])
        keys = {"load_ms", "flush_ms", "commit_ms", "rest_ms", "instrumented_recall_ms", "sections"}
        for row in data["rows"]:
            self.assertEqual(row["n"], 20)
            self.assertIsNone(row["hook_ms"])
            self.assertGreater(row["recall_ms"]["median"], 0)
            self.assertTrue(keys <= set(row["breakdown"]))
            # recall は書く区間を 1 つだけ持つ (読み・差分の書き込み・COMMIT が 1 回ずつ)。
            self.assertEqual(row["breakdown"]["sections"], 1)
            for key in ("load_ms", "flush_ms", "commit_ms"):
                self.assertGreaterEqual(row["breakdown"][key], 0)
            self.assertGreater(row["breakdown"]["commit_ms"], 0)  # synchronous=FULL の COMMIT は必ず時間がかかる
        by = {(r["imprint_log_rows"], r["manas_log_rows"]): r for r in data["rows"][:4]}
        self.assertGreater(by[(30, 0)]["imprint_log_body_bytes"], by[(0, 0)]["imprint_log_body_bytes"])
        self.assertEqual(by[(0, 0)]["imprint_log_body_bytes"], 0)
        self.assertGreater(by[(0, 10)]["manas_log_body_bytes"], 0)
        self.assertEqual(by[(30, 10)]["imprint_log_body_bytes"], by[(30, 0)]["imprint_log_body_bytes"])
        self.assertGreater(by[(30, 10)]["db_bytes"], by[(0, 0)]["db_bytes"])

    def test_environment_clean_and_no_real_state(self):
        before = dict(os.environ)
        data = self._run()
        self.assertEqual(dict(os.environ), before)
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(tempfile.gettempdir() + os.sep + "recall_latency_", text)
        self.assertNotIn(".raiya", text)
        self.assertEqual(sorted(data["environment"]), ["cpu_count", "machine", "python", "release", "system"])

    def test_synthetic_rows_are_deterministic_and_sized(self):
        a = harness.build_imprint_log(40)
        self.assertEqual(a, harness.build_imprint_log(40))
        avg = len(harness._file_json_bytes(a)) / 40
        self.assertTrue(0.8 * harness.IMPRINT_ROW_BYTES < avg < 1.2 * harness.IMPRINT_ROW_BYTES, avg)
        m = harness.build_manas_state(40)
        avg = len(harness._file_json_bytes(m)) / 40
        self.assertTrue(0.8 * harness.MANAS_ROW_BYTES < avg < 1.2 * harness.MANAS_ROW_BYTES, avg)
        self.assertEqual(set(m["log"][0]), {"life", "ego_weight", "injected_text", "seed_ids", "index_ids",
                                            "ts", "session_id", "project"})

    def test_bad_args_exit(self):
        for bad in (["--logs", "--imprint-sizes", "-1"], ["--logs", "--combos", "5"], ["--logs", "--n", "0"],
                    ["--logs", "--sizes", "20"], ["--n", "20"], ["--imprint-sizes", "0"], ["--manas-sizes", "0"],
                    ["--combos", "1:1"], ["--quiet-combos", "1:1"]):
            with self.assertRaises(SystemExit, msg=bad):
                _quiet_main(["--out", self.out, "--no-hook"] + bad)
        for name in ("recall_latency.json", "recall_latency_logs.json"):
            self.assertFalse(os.path.exists(os.path.join(self.out, name)))

    def test_probe_reads_backend_counters_and_patches_nothing(self):
        """計器は保存層の `timing_totals` を引くだけ (sqlite3 化 #38 スライス 3)。raiya の属性は何も差し替えない。"""
        import shutil as _shutil
        from raiya import storage
        from raiya.engine import MemoryEngine
        before = {n: storage.SqliteBackend.__dict__[n] for n in ("section", "lock", "open_stores")}
        copyfile = _shutil.copyfile
        state = tempfile.mkdtemp(prefix="raiya_probe_test_")
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        engine = MemoryEngine(state_dir=os.path.join(state, "s"), new_life=False)
        with harness._Probe(engine) as probe:
            engine.recall("x", project=None)
        self.assertEqual(probe.sections, 1)
        self.assertGreater(probe.ms["commit"], 0)
        self.assertIs(_shutil.copyfile, copyfile)
        for n, orig in before.items():
            self.assertIs(storage.SqliteBackend.__dict__[n], orig, n)


if __name__ == "__main__":
    unittest.main()
