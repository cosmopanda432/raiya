"""#27: project はセッションの生を始めるときに 1 度決め、`session_lives` の行に記す。

全部の口 (claude_code の recall・stop、raiya_hook の recall・record・compact) が `MemoryEngine.project_for_session` を通した値を使い、
cwd が途中で動いても変わらない。記帳が無い・`project` の欄が無い・値が str でないときは、その瞬間の cwd の値 (今までの挙動)。
state は自作の tmp だけ。
"""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import debuglog  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from raiya.hooks import claude_code, raiya_hook  # noqa: E402
from tests._state_fixture import ledger_rows, mutate, table_bodies  # noqa: E402

PROMPT = "認証の方針についてあとで相談したいです"


class _Base(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.state)
        self.a = self._repo("A")
        self.b = self._repo("B")

    def _repo(self, name):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, ".git"))
        return path

    def _session_rows(self):
        try:
            return [json.loads(b) for b in table_bodies(self.state, "session_lives", order="session_id")]
        except sqlite3.OperationalError:  # 表は最初に書くときに作る
            return []

    def _ledger_projects(self, session_id):
        return [r.get("project") for r in ledger_rows(self.state) if r.get("session_id") == session_id]

    def _project_for_session_calls(self):
        """`project_for_session` の呼び出しの数を数える patch (実物を呼ぶ)。"""
        real = MemoryEngine.project_for_session
        calls = []

        def spy(engine, *args, **kwargs):
            calls.append(args)
            return real(engine, *args, **kwargs)

        patcher = mock.patch.object(MemoryEngine, "project_for_session", spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def _recall_projects(self):
        """engine.recall に渡った project を集める patch (実物を呼ぶ)。"""
        real = MemoryEngine.recall
        seen = []

        def spy(engine, *args, **kwargs):
            seen.append(kwargs.get("project"))
            return real(engine, *args, **kwargs)

        patcher = mock.patch.object(MemoryEngine, "recall", spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen


class TestClaudeCodeEntry(_Base):
    def _recall(self, sid, cwd, prompt=PROMPT):
        with contextlib.redirect_stdout(io.StringIO()):
            return claude_code.cmd_recall({"prompt": prompt, "session_id": sid, "cwd": cwd}, self.state, 1)

    def _recall_level(self, sid, cwd, prompt, level):
        with contextlib.redirect_stdout(io.StringIO()):
            return claude_code.cmd_recall({"prompt": prompt, "session_id": sid, "cwd": cwd}, self.state, level)

    def _stop(self, sid, cwd, text="承知しました。認証の件ですね"):
        return claude_code.cmd_stop({"session_id": sid, "last_assistant_message": text, "cwd": cwd}, self.state, 1)

    def _events(self, name):
        return [e for e in debuglog.read_events(self.state) if e["event"] == name]

    def test_later_recall_and_stop_use_the_project_the_life_began_in(self):
        seen = self._recall_projects()
        self._recall("s1", self.a)
        self._recall("s1", self.b, "二つ目の相談です。続きをお願いします")
        self._stop("s1", self.b)
        self.assertEqual(seen, [self.a, self.a])
        self.assertEqual(self._ledger_projects("s1"), [self.a])
        recalls, stops = self._events("recall"), self._events("stop")
        self.assertEqual([(e["project"], e["cwd_project"]) for e in recalls], [(self.a, self.a), (self.a, self.b)])
        self.assertEqual([(e["project"], e["cwd_project"]) for e in stops], [(self.a, self.b)])

    def test_three_turns_with_a_moving_cwd_leave_one_project_in_the_ledger(self):
        for i, cwd in enumerate((self.a, self.b, self.a, self.b)[:3]):
            self._recall("s1", cwd, "{}回目の相談です。続きをお願いします".format(i))
            self._stop("s1", cwd)
        self.assertEqual(self._ledger_projects("s1"), [self.a, self.a, self.a])

    def test_skipped_first_prompt_still_fixes_the_project(self):
        seen = self._recall_projects()
        self._recall("s1", self.a, "/clear")
        self.assertEqual(len(self._session_rows()), 1)
        self._recall("s1", self.b)
        self._stop("s1", self.b)
        self.assertEqual(seen, [self.a])
        self.assertEqual(self._ledger_projects("s1"), [self.a])
        skip = self._events("recall")[0]
        self.assertEqual((skip["skippable"], skip["project"], skip["cwd_project"]), (True, self.a, self.a))

    def test_no_row_gives_the_cwd_project_and_none_start_is_not_pinned_to_global(self):
        # 生の記帳が無いまま stop が来る (行が無い) → その瞬間の cwd。
        with mock.patch.object(MemoryEngine, "begin_life_for_session", return_value=False):
            self._recall("s0", self.a)
        self.assertEqual(self._session_rows(), [])
        self._stop("s0", self.b)
        self.assertEqual(self._ledger_projects("s0"), [self.b])
        # cwd の無い最初の recall (記された値が None) → 後の往復は cwd で決まる。
        self._recall("s1", None)
        self.assertIsNone(self._session_rows()[-1]["project"])
        self._stop("s1", self.b)
        self.assertEqual(self._ledger_projects("s1"), [self.b])

    def test_second_begin_for_the_same_session_changes_neither_row_nor_project(self):
        self._recall("s1", self.a)
        before = self._session_rows()
        self._recall("s1", self.b, "二つ目の相談です。続きをお願いします")
        self.assertEqual(self._session_rows(), before)
        self.assertEqual(before[0]["project"], self.a)

    def test_skip_debug_records_session_project_and_moved_cwd(self):
        self._recall("s1", self.a)
        self._recall("s1", self.b, "/clear")
        skip = self._events("recall")[-1]
        self.assertEqual((skip["skippable"], skip["project"], skip["cwd_project"]), (True, self.a, self.b))

    def test_level0_skippable_recall_opens_no_extra_read_section(self):
        calls = self._project_for_session_calls()
        self._recall_level("s1", self.a, "/clear", 0)
        self.assertEqual(calls, [])
        self.assertEqual(len(self._session_rows()), 1)  # 生は skip の前に始まる
        self._recall_level("s1", self.b, PROMPT, 0)  # skip でない往復は 1 回だけ通す
        self.assertEqual(len(calls), 1)
        self._recall_level("s1", self.b, "/clear", 1)  # debug がある skip の往復も 1 回
        self.assertEqual(len(calls), 2)

    def test_session_row_body_records_the_project(self):
        self._recall("s1", self.a)
        self.assertEqual(set(self._session_rows()[0]), {"session_id", "life", "ts", "project"})


class TestRaiyaHookEntry(_Base):
    def _recall(self, sid, cwd, prompt=PROMPT, dbg=None):
        args = {"session_id": sid, "prompt": prompt, "context": [], "session_start": True, "cwd": cwd}
        return raiya_hook._do_recall(args, self.state, dbg)

    def _record(self, sid, cwd, dbg=None):
        args = {"session_id": sid, "cwd": cwd, "user_text": PROMPT, "assistant_text": "承知しました", "demoted": False}
        return raiya_hook._do_record(args, self.state, dbg)

    def _compact(self, sid, cwd, ids, dbg=None):
        args = {"session_id": sid, "cwd": cwd, "window_ledger_ids": ids, "prompt": PROMPT, "budget_chars": None}
        return raiya_hook._do_compact(args, self.state, dbg)

    def _observe(self, sid, cwd, dbg=None):
        args = {"session_id": sid, "cwd": cwd,
                "observations": [{"tool": "bash", "command": "ls out", "output": "out.csv", "is_error": False}],
                "proposals": [{"kind": "試行", "content": "ls out → out.csv", "conditions": ["out.csv"],
                               "evidence": [{"span": "ls out"}, {"span": "out.csv"}]}]}
        return raiya_hook._do_observe(args, self.state, dbg)

    def test_observe_uses_the_project_the_life_began_in(self):
        self._recall("s1", self.a)
        dbg = {}
        out = self._observe("s1", self.b, dbg=dbg)
        self.assertEqual(out["project"], self.a)
        self.assertEqual((dbg["project"], dbg["cwd_project"]), (self.a, self.b))
        self.assertEqual(out["planted"], 1, msg=out)
        seeds = MemoryEngine(self.state, new_life=False).alaya.list_seeds()
        self.assertEqual([(s["kind"], s["project"]) for s in seeds], [("試行", self.a)])

    def test_recall_record_and_compact_use_the_project_the_life_began_in(self):
        seen = self._recall_projects()
        d0, d1, d2, d3 = {}, {}, {}, {}
        out0 = self._recall("s1", self.a, dbg=d0)
        out1 = self._recall("s1", self.b, "二つ目の相談です。続きをお願いします", dbg=d1)
        rec = self._record("s1", self.b, dbg=d2)
        seen_compact = []
        real = MemoryEngine.compact

        def spy(engine, *args, **kwargs):
            seen_compact.append(kwargs.get("project"))
            return real(engine, *args, **kwargs)

        with mock.patch.object(MemoryEngine, "compact", spy):
            out3 = self._compact("s1", self.b, [rec["ledger_id"]], dbg=d3)
        self.assertEqual(seen, [self.a, self.a])
        self.assertEqual(seen_compact, [self.a])
        self.assertEqual(self._ledger_projects("s1"), [self.a])
        self.assertEqual((out0["project"], out1["project"], rec["project"], out3["project"]), (self.a,) * 4)
        for dbg, cwd in ((d0, self.a), (d1, self.b), (d2, self.b), (d3, self.b)):
            self.assertEqual((dbg["project"], dbg["cwd_project"]), (self.a, cwd))

    def test_three_records_with_a_moving_cwd_leave_one_project_in_the_ledger(self):
        self._recall("s1", self.a)
        for cwd in (self.b, self.a, self.b):
            self._record("s1", cwd)
        self.assertEqual(self._ledger_projects("s1"), [self.a, self.a, self.a])

    def test_skipped_first_prompt_still_fixes_the_project(self):
        d = {}
        self._recall("s1", self.a, "/clear", dbg=d)
        self.assertEqual((d["skippable"], d["project"], d["cwd_project"]), (True, self.a, self.a))
        out = self._recall("s1", self.b)
        self.assertEqual(out["project"], self.a)
        self._record("s1", self.b)
        self.assertEqual(self._ledger_projects("s1"), [self.a])

    def test_no_begin_no_row_gives_the_cwd_project(self):
        # 呼び手が session_start を立てない: 行は無く、往復は cwd で決まる (今までの挙動)。
        rec = self._record("s1", self.b)
        self.assertEqual(rec["project"], self.b)
        self.assertEqual(self._ledger_projects("s1"), [self.b])
        self.assertEqual(self._session_rows(), [])

    def test_debug_events_carry_project_and_cwd_project(self):
        import time
        for verb in ("recall", "record", "compact"):
            raiya_hook._emit_verb_event(self.state, 1, verb, {"session_id": "s1"},
                                        {"t0": time.monotonic(), "project": self.a, "cwd_project": self.b})
        events = debuglog.read_events(self.state)
        self.assertEqual([(e["event"], e["project"], e["cwd_project"]) for e in events],
                         [(v, self.a, self.b) for v in ("recall", "record", "compact")])

    def test_level0_skippable_recall_opens_no_extra_read_section(self):
        calls = self._project_for_session_calls()
        self._recall("s1", self.a, "/clear", dbg=None)
        self.assertEqual(calls, [])
        self.assertEqual(len(self._session_rows()), 1)  # 生は skip の前に始まる
        self._recall("s1", self.b, PROMPT, dbg=None)  # skip でない往復は 1 回だけ通す
        self.assertEqual(len(calls), 1)
        self._recall("s1", self.b, "/clear", dbg={})  # debug がある skip の往復も 1 回
        self.assertEqual(len(calls), 2)

    def test_skip_debug_records_session_project_and_moved_cwd(self):
        self._recall("s1", self.a)
        d = {}
        self._recall("s1", self.b, "/clear", dbg=d)
        self.assertEqual((d["skippable"], d["project"], d["cwd_project"]), (True, self.a, self.b))

    def test_none_start_is_not_pinned_to_global(self):
        self._recall("s1", None)
        self.assertIsNone(self._session_rows()[0]["project"])
        self.assertEqual(self._record("s1", self.b)["project"], self.b)
        self.assertEqual(self._ledger_projects("s1"), [self.b])


class TestProjectForSession(_Base):
    def engine(self):
        return MemoryEngine(self.state, new_life=False)

    def test_three_unrecorded_shapes_return_the_cwd_project(self):
        e = self.engine()
        # 行が無い (表も無い)。
        self.assertEqual(e.project_for_session("nope", self.b), self.b)
        # 行に project の欄が無い (変更の前の行) / 記された値が None / str でない。
        e.begin_life_for_session("none-start", None)
        mutate(self.state, lambda c: c.execute(
            "INSERT INTO session_lives(session_id, body) VALUES ('old', ?)",
            (json.dumps({"session_id": "old", "life": 1, "ts": "t"}),)))
        mutate(self.state, lambda c: c.execute(
            "INSERT INTO session_lives(session_id, body) VALUES ('num', ?)",
            (json.dumps({"session_id": "num", "life": 1, "ts": "t", "project": 5}),)))
        mutate(self.state, lambda c: c.execute("INSERT INTO session_lives(session_id, body) VALUES ('bad', '{')"))
        for sid in ("old", "none-start", "num", "bad"):
            with self.subTest(session=sid):
                self.assertEqual(e.project_for_session(sid, self.b), self.b)
                self.assertIsNone(e.project_for_session(sid, None))
        for bad in (None, "", 3):
            with self.subTest(bad=bad):
                self.assertEqual(e.project_for_session(bad, self.b), self.b)

    def test_recorded_project_wins_over_the_cwd_project(self):
        e = self.engine()
        e.begin_life_for_session("s1", self.a)
        self.assertEqual(e.project_for_session("s1", self.b), self.a)
        self.assertEqual(e.project_for_session("s1", None), self.a)
        # 別の engine (別のプロセスの形) からも同じ。
        self.assertEqual(self.engine().project_for_session("s1", self.b), self.a)

    def test_session_project_reads_pending_buffer_inside_the_write_section(self):
        e = self.engine()

        def op():
            e.alaya.begin_life_for_session("s1", "t", self.a)
            e.alaya.begin_life_for_session("s2", "t", None)
            return e.alaya.session_project("s1", self.b), e.alaya.session_project("s2", self.b)

        self.assertEqual(e._locked(op, grant="life"), (self.a, self.b))

    def test_non_dict_body_returns_the_cwd_project(self):
        e = self.engine()
        e.begin_life_for_session("seed-table", None)  # 表を作る
        for sid, body in (("list", "[]"), ("str", '"x"'), ("num", "5"), ("null", "null")):
            mutate(self.state, lambda c, sid=sid, body=body: c.execute(
                "INSERT INTO session_lives(session_id, body) VALUES (?, ?)", (sid, body)))
            with self.subTest(body=body):
                self.assertEqual(e.project_for_session(sid, self.b), self.b)

    def test_second_begin_keeps_row_and_project(self):
        e = self.engine()
        self.assertIs(e.begin_life_for_session("s1", self.a), True)
        before = self._session_rows()
        self.assertIs(e.begin_life_for_session("s1", self.b), False)
        self.assertEqual(self._session_rows(), before)
        self.assertEqual(e.project_for_session("s1", self.b), self.a)

    def test_session_began_default_is_still_a_bool(self):
        e = self.engine()
        e.begin_life_for_session("s1", self.a)
        self.assertIs(e._read_locked(lambda: e.alaya.session_began("s1")), True)
        self.assertIs(e._read_locked(lambda: e.alaya.session_began("s2")), False)


if __name__ == "__main__":
    unittest.main()
