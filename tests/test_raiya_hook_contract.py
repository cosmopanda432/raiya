"""`raiya-hook` 契約 v1 のテスト (Issue #62・pi 拡張設計書 §2)。

`tests/fixtures/raiya_hook_contract_v1/` の `<verb>__<case>.stdin.json` / `.expect.json` の対を、
一時 state_dir で `python -m raiya.hooks.raiya_hook <verb>` を別プロセスで起動して照合する。
stdin 5 件 (recall__normal / recall__unknown_field / recall__version2 / record__demoted / record__normal) は
raiya-pi 側のコピーと**バイト一致**でなければならない (拡張が文字列で比べる)。変えない。

expect = {exit, outcome, writes, stdout_keys, env?, prelude?}。`writes` は raiya.db を sqlite3 で直接
数えた差分: ledger = ledger 行数が増えた / life = meta `alaya.life` が増えた / manas = manas_log 行数が増えた /
sessions = `sessions/<session_id>.json` が新しくできた。観測した集合が expect と**一致**することを見る
(何も書かない case の「書かない」も確かめる)。exit 2 は `raiya.db` を作らず、hooks.log は state dir が既にあるときだけ 1 行 (無ければ state dir も作らない)。
実 LLM・実ネットワークは使わない (RAIYA_LLM_CMD は exit 1 / 固定 JSON を返す sh)。
"""
import ast
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "fixtures", "raiya_hook_contract_v1")
HOOK_PATH = os.path.join(REPO_ROOT, "raiya", "hooks", "raiya_hook.py")


def _cases():
    names = sorted(f[: -len(".stdin.json")] for f in os.listdir(FIXTURE_DIR) if f.endswith(".stdin.json"))
    return names


def _read_bytes(name, kind):
    with open(os.path.join(FIXTURE_DIR, "{}.{}.json".format(name, kind)), "rb") as f:
        return f.read()


class _HookTestCase(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.state)
        self.fail_llm = self._write_llm("fail_llm.sh", "#!/bin/sh\ncat > /dev/null\nexit 1\n")

    def _write_llm(self, name, body):
        path = os.path.join(self.root, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    def _env(self, llm=None, extra=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("RAIYA_")}
        env["RAIYA_CONFIG"] = ""
        env["RAIYA_STATE_DIR"] = self.state
        env["RAIYA_BACKEND"] = "command"
        env["RAIYA_LLM_CMD"] = llm or self.fail_llm
        env["PYTHONPATH"] = REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        env.update(extra or {})
        return env

    def _run(self, verb, stdin, llm=None, env_extra=None, env=None):
        if isinstance(stdin, (dict, list)):
            stdin = json.dumps(stdin, ensure_ascii=False, separators=(",", ":"))
        if isinstance(stdin, str):
            stdin = stdin.encode("utf-8")
        return subprocess.run(
            [sys.executable, "-m", "raiya.hooks.raiya_hook", verb], input=stdin, capture_output=True,
            env=env if env is not None else self._env(llm, env_extra), cwd=self.root, timeout=60,
        )

    def _out(self, result):
        self.assertEqual(result.stderr, b"", msg=result.stderr)
        text = result.stdout.decode("utf-8")
        self.assertEqual(len(text.splitlines()), 1, msg=text)
        return json.loads(text)

    # --- 観測 (sqlite3 で raiya.db を直接読む。raiya の API を通さない) ---
    def _db_path(self):
        return os.path.join(self.state, "raiya.db")

    def _snapshot(self, session_id=None):
        snap = {"ledger": 0, "life": 0, "manas": 0, "sessions": False}
        if session_id is not None:
            snap["sessions"] = os.path.exists(os.path.join(self.state, "sessions", session_id + ".json"))
        if os.path.exists(self._db_path()):
            con = sqlite3.connect("file:{}?mode=ro".format(self._db_path()), uri=True)
            try:
                snap["ledger"] = con.execute("SELECT count(*) FROM ledger").fetchone()[0]
                snap["manas"] = con.execute("SELECT count(*) FROM manas_log").fetchone()[0]
                row = con.execute("SELECT value FROM meta WHERE key = 'alaya.life'").fetchone()
                snap["life"] = int(row[0]) if row else 0
            finally:
                con.close()
        return snap

    def _ledger_bodies(self):
        con = sqlite3.connect("file:{}?mode=ro".format(self._db_path()), uri=True)
        try:
            return [json.loads(r[0]) for r in con.execute("SELECT body FROM ledger ORDER BY seq")]
        finally:
            con.close()

    def _hooks_log_lines(self):
        path = os.path.join(self.state, "hooks.log")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return f.read().splitlines()

    def _record(self, **fields):
        payload = {"contract_version": 1, "session_id": "s1", "cwd": "/work", "user_text": "hello",
                   "assistant_text": "answer"}
        payload.update(fields)
        return payload


class TestFixtureContract(_HookTestCase):
    def test_every_stdin_has_an_expect_and_vice_versa(self):
        stdins = {f[: -len(".stdin.json")] for f in os.listdir(FIXTURE_DIR) if f.endswith(".stdin.json")}
        expects = {f[: -len(".expect.json")] for f in os.listdir(FIXTURE_DIR) if f.endswith(".expect.json")}
        others = [f for f in os.listdir(FIXTURE_DIR) if not f.endswith((".stdin.json", ".expect.json"))]
        self.assertEqual(stdins, expects)
        self.assertEqual(others, [])
        self.assertGreaterEqual(len(stdins), 10)

    def test_stdin_files_are_compact_json_without_trailing_newline(self):
        for name in _cases():
            with self.subTest(name=name):
                raw = _read_bytes(name, "stdin").decode("utf-8")
                obj = json.loads(raw)
                self.assertEqual(raw, json.dumps(obj, ensure_ascii=False, separators=(",", ":")))

    def _run_case(self, name):
        verb = name.split("__")[0]
        expect = json.loads(_read_bytes(name, "expect"))
        for pre in expect.get("prelude", []):
            pre_result = self._run(pre.split("__")[0], _read_bytes(pre, "stdin"))
            self.assertEqual(pre_result.returncode, 0, msg=pre_result.stderr)
        stdin = _read_bytes(name, "stdin")
        session_id = json.loads(stdin).get("session_id")
        before = self._snapshot(session_id)
        lines_before = len(self._hooks_log_lines())
        result = self._run(verb, stdin, env_extra=expect.get("env"))
        after = self._snapshot(session_id)

        self.assertEqual(result.returncode, expect["exit"], msg=result.stderr)
        out = self._out(result)
        self.assertEqual(out["contract_version"], 1)
        self.assertEqual(out["outcome"], expect["outcome"])
        self.assertEqual(sorted(out), expect["stdout_keys"])
        observed = set()
        if after["ledger"] > before["ledger"]:
            observed.add("ledger")
        if after["life"] > before["life"]:
            observed.add("life")
        if after["manas"] > before["manas"]:
            observed.add("manas")
        if after["sessions"] and not before["sessions"]:
            observed.add("sessions")
        self.assertEqual(sorted(observed), sorted(expect["writes"]))
        if expect["exit"] == 2:
            self.assertFalse(os.path.exists(self._db_path()), "exit 2 は raiya.db を作らない")
            self.assertFalse(os.path.exists(os.path.join(self.state, "sessions")))
            self.assertEqual(len(self._hooks_log_lines()) - lines_before, 1)
            self.assertEqual(len(self._hooks_log_lines()), 1)
            self.assertIn(expect["outcome"], self._hooks_log_lines()[0])
        return out

    def test_every_fixture_case(self):
        for name in _cases():
            with self.subTest(name=name):
                # 1 case ごとに空の state_dir (subTest の間で使い回さない)
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                self._run_case(name)

    def test_compact_fixture_semantics(self):
        expected = {
            "compact__ok": lambda o: (self.assertEqual(o["keep"], [1, 2, 3]), self.assertNotEqual(o["narrative"], "")),
            "compact__empty_window": lambda o: (self.assertEqual(o["narrative"], ""), self.assertEqual(o["keep"], [])),
            "compact__unknown_ids": lambda o: (self.assertEqual(o["unknown_ids"], [101, 102]),
                                               self.assertEqual(o["narrative"], "")),
            "compact__private_prompt": lambda o: self.assertEqual(o["keep"], [1, 2, 3]),
        }
        for name, check in expected.items():
            with self.subTest(name=name):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                check(self._run_case(name))

    def test_recall_normal_reports_context_turns_and_life_begun(self):
        out = self._run_case("recall__normal")
        self.assertEqual(out["context_turns"], 5)
        self.assertIs(out["life_begun"], True)
        self.assertEqual(out["life"], 1)
        self.assertEqual(out["narrative"], "")
        self.assertEqual((out["seeds"], out["index"], out["resume"], out["warnings"]), ([], [], None, []))

    def test_second_session_start_does_not_advance_life(self):
        first = self._run("recall", _read_bytes("recall__normal", "stdin"))
        second = self._run("recall", _read_bytes("recall__second_session_start", "stdin"))
        a, b = self._out(first), self._out(second)
        self.assertIs(a["life_begun"], True)
        self.assertIs(b["life_begun"], False)
        self.assertEqual(a["life"], b["life"])
        with open(os.path.join(self.state, "sessions", "sess.json"), encoding="utf-8") as f:
            self.assertEqual(list(json.load(f)), ["ts"])  # 印は {"ts"} だけ (prompt / recent は持たない)

    def test_record_tool_refs_land_in_the_ledger_row_body(self):
        out = self._run_case("record__tool_refs")
        self.assertEqual(out["outcome"], "ok")
        rows = self._ledger_bodies()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tool_refs"], [
            {"kind": "file", "path": "/work/a.py", "line_start": 1, "line_end": 10}, {"kind": "command", "name": "pytest"},
        ])

    def test_record_without_tool_refs_writes_no_key(self):
        self._run_case("record__normal")
        self.assertNotIn("tool_refs", self._ledger_bodies()[0])

    def test_record_demoted_row_has_empty_grounding(self):
        out = self._run_case("record__demoted")
        self.assertIs(out["demoted"], True)
        row = self._ledger_bodies()[0]
        self.assertEqual(row["grounding_text"], "")
        self.assertEqual(row["user_text"], "nope")

    def test_record_paste_keeps_paste_in_record_but_not_in_grounding(self):
        self._run_case("record__paste")
        row = self._ledger_bodies()[0]
        self.assertIn("some pasted log text", row["user_text"])
        self.assertNotIn("some pasted log text", row["grounding_text"])

    def test_cwd_that_does_not_exist_is_accepted(self):
        # resolve_project は存在しない絶対 path でも realpath を返す (git 外 = cwd 自身)。null になるのは
        # cwd が無い・非 str・相対のときだけ。
        out = self._out(self._run("recall", _read_bytes("recall__normal", "stdin")))
        self.assertEqual(out["project"], "/work")
        no_cwd = self._out(self._run("recall", {"contract_version": 1, "prompt": "hello"}))
        self.assertIsNone(no_cwd["project"])
        relative = self._out(self._run("record", self._record(cwd="rel/dir")))
        self.assertIsNone(relative["project"])


class TestRefusals(_HookTestCase):
    def _refused(self, verb, stdin, code, field):
        result = self._run(verb, stdin)
        self.assertEqual(result.returncode, 2, msg=result.stdout)
        out = self._out(result)
        self.assertEqual(out, {"contract_version": 1, "outcome": "refused:" + code, "field": field})
        self.assertFalse(os.path.exists(self._db_path()))
        self.assertEqual(len(self._hooks_log_lines()), 1)
        self.assertIn("refused:" + code, self._hooks_log_lines()[0])

    def test_refusal_creates_nothing_when_state_dir_is_absent(self):
        missing = os.path.join(self.root, "not", "yet", "state")
        cases = (("bogus", b"{}", "verb", None),
                 ("recall", b'{"contract_version":1,"session_id":"s","cwd":"/w","prompt":"p","zzz":1}', "field", "zzz"),
                 ("recall", b'{"contract_version":2}', "version", "contract_version"),
                 ("recall", b"not json", "stdin", None),
                 ("recall", b'{"contract_version":1,"prompt":3}', "type", "prompt"))
        for verb, stdin, code, _field in cases:
            with self.subTest(verb=verb, code=code):
                result = self._run(verb, stdin, env_extra={"RAIYA_STATE_DIR": missing})
                self.assertEqual(result.returncode, 2, msg=result.stdout)
                self.assertEqual(self._out(result)["outcome"], "refused:" + code)
                self.assertFalse(os.path.exists(os.path.join(self.root, "not")))

    def test_refusal_when_state_dir_is_a_file(self):
        path = os.path.join(self.root, "state_is_file")
        with open(path, "wb") as f:
            f.write(b"keep me")
        result = self._run("bogus", b"{}", env_extra={"RAIYA_STATE_DIR": path})
        self.assertEqual(result.returncode, 2, msg=result.stdout)
        self.assertEqual(self._out(result)["outcome"], "refused:verb")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"keep me")
        self.assertEqual(os.path.getsize(path), 7)

    def test_version_flag_in_empty_cwd_creates_no_default_state_dir(self):
        cwd = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, cwd, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("RAIYA_")}
        env["RAIYA_CONFIG"] = ""
        env["PYTHONPATH"] = REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run([sys.executable, "-m", "raiya.hooks.raiya_hook", "--version"], input=b"",
                                capture_output=True, env=env, cwd=cwd, timeout=60)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self._out(result)["outcome"], "refused:verb")
        self.assertEqual(os.listdir(cwd), [])

    def test_stdin_that_is_not_a_json_object(self):
        for stdin in (b"", b"not json", b"[1]", b"3", b'"x"', b"null", b"\xff\xfe"):
            with self.subTest(stdin=stdin):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                self._refused("recall", stdin, "stdin", None)

    def test_version_missing_wrong_or_not_an_int(self):
        for version in ({}, {"contract_version": 0}, {"contract_version": 2}, {"contract_version": True},
                        {"contract_version": 1.0}, {"contract_version": "1"}, {"contract_version": None}):
            with self.subTest(version=version):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                payload = dict(version, prompt="hello")
                self._refused("recall", payload, "version", "contract_version")

    def test_unknown_field_per_verb(self):
        cases = [("recall", {"contract_version": 1, "prompt": "hello", "user_text": "x"}, "user_text"),
                 ("record", self._record(prompt="x"), "prompt"),
                 ("consolidate", {"contract_version": 1, "cwd": "/work"}, "cwd"),
                 ("session_end", {"contract_version": 1, "reason": "exit"}, "reason")]
        for verb, payload, field in cases:
            with self.subTest(verb=verb):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                self._refused(verb, payload, "field", field)

    def test_version_is_checked_before_unknown_fields_and_types(self):
        self._refused("recall", {"contract_version": 2, "extra": 1, "prompt": 3}, "version", "contract_version")

    def test_unknown_field_is_checked_before_types(self):
        self._refused("recall", {"contract_version": 1, "extra": 1, "prompt": 3}, "field", "extra")

    def test_type_violations(self):
        recall = {"contract_version": 1, "prompt": "hello"}
        cases = [
            ("recall", {"contract_version": 1}, "prompt"),
            ("recall", dict(recall, prompt=3), "prompt"),
            ("recall", dict(recall, session_id=3), "session_id"),
            ("recall", dict(recall, cwd=["/work"]), "cwd"),
            ("recall", dict(recall, context="x"), "context"),
            ("recall", dict(recall, context=["a", 1]), "context"),
            ("recall", dict(recall, session_start="true"), "session_start"),
            ("recall", dict(recall, session_start=None), "session_start"),
            ("record", self._record(user_text=None), "user_text"),
            ("record", {k: v for k, v in self._record().items() if k != "assistant_text"}, "assistant_text"),
            ("record", self._record(grounding_text=None), "grounding_text"),
            ("record", self._record(grounding_text="evidence"), "grounding_text"),
            ("record", self._record(tool_refs="x"), "tool_refs"),
            ("consolidate", {"contract_version": 1, "session_id": 3}, "session_id"),
        ]
        for verb, payload, field in cases:
            with self.subTest(verb=verb, field=field, payload=payload):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                self._refused(verb, payload, "type", field)

    def test_tool_refs_limits(self):
        ok_file = {"kind": "file", "path": "/a"}
        bad = {
            "too_many": [ok_file] * 65,
            "relative": [{"kind": "file", "path": "a/b"}],
            "empty_path": [{"kind": "file", "path": ""}],
            "long_path": [{"kind": "file", "path": "/" + "a" * 4096}],
            "multibyte_long_path": [{"kind": "file", "path": "/" + "あ" * 1366}],  # 4099 bytes
            "start_zero": [{"kind": "file", "path": "/a", "line_start": 0}],
            "end_before_start": [{"kind": "file", "path": "/a", "line_start": 5, "line_end": 2}],
            "end_zero": [{"kind": "file", "path": "/a", "line_end": 0}],
            "start_bool": [{"kind": "file", "path": "/a", "line_start": True}],
            "start_str": [{"kind": "file", "path": "/a", "line_start": "1"}],
            "lines_key": [{"kind": "file", "path": "/a", "lines": [1, 2]}],
            "unknown_key": [{"kind": "file", "path": "/a", "mode": "r"}],
            "unknown_kind": [{"kind": "url", "name": "x"}],
            "not_a_dict": ["/a"],
            "long_name": [{"kind": "command", "name": "n" * 257}],
            "empty_name": [{"kind": "command", "name": ""}],
            "name_not_str": [{"kind": "command", "name": 3}],
            "command_with_path": [{"kind": "command", "name": "ls", "path": "/a"}],
        }
        for label, refs in bad.items():
            with self.subTest(label=label):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                self._refused("record", self._record(tool_refs=refs), "type", "tool_refs")

    def test_tool_refs_accepted_edges(self):
        good = [{"kind": "file", "path": "/" + "a" * 4095}, {"kind": "file", "path": "/a", "line_start": 3, "line_end": 3},
                {"kind": "file", "path": "/a", "line_start": 7}, {"kind": "file", "path": "/a", "line_end": 9},
                {"kind": "command", "name": "n" * 256}] + [{"kind": "file", "path": "/a"}] * 59
        self.assertEqual(len(good), 64)
        out = self._out(self._run("record", self._record(tool_refs=good)))
        self.assertEqual(out["outcome"], "ok")
        self.assertEqual(self._ledger_bodies()[0]["tool_refs"], good)
        empty = self._out(self._run("record", self._record(tool_refs=[], user_text="hello again")))
        self.assertEqual(empty["outcome"], "ok")
        self.assertEqual(self._ledger_bodies()[1]["tool_refs"], [])

    def test_unknown_verb_and_missing_verb(self):
        for argv in (["bogus"], ["stop"], []):
            with self.subTest(argv=argv):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                result = subprocess.run([sys.executable, "-m", "raiya.hooks.raiya_hook"] + argv,
                                        input=b'{"contract_version":1}', capture_output=True, env=self._env(),
                                        cwd=self.root, timeout=60)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(self._out(result), {"contract_version": 1, "outcome": "refused:verb", "field": None})
                self.assertFalse(os.path.exists(self._db_path()))
                self.assertEqual(len(self._hooks_log_lines()), 1)

    def test_hooks_log_does_not_carry_conversation_text(self):
        secret = "SECRET_PROMPT_TEXT"
        self._refused("recall", {"contract_version": 1, "prompt": 3, "session_id": "s-" + secret}, "type", "prompt")
        self._run("record", self._record(user_text=secret + " question", assistant_text="SECRET_ANSWER"))
        text = "\n".join(self._hooks_log_lines())
        self.assertNotIn("SECRET_ANSWER", text)
        self.assertNotIn(secret + " question", text)


class TestExit0Paths(_HookTestCase):
    def test_guard_env_skips_before_reading_stdin_and_writes_nothing(self):
        for key, value in (("RAIYA_HOOK_ACTIVE", "1"), ("RAIYA_HOOKS", "0")):
            for verb in ("recall", "record", "consolidate", "session_end"):
                with self.subTest(key=key, verb=verb):
                    result = self._run(verb, b"this is not json", env_extra={key: value})
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(self._out(result), {"contract_version": 1, "outcome": "skip:guard"})
                    self.assertEqual(os.listdir(self.state), [])

    def test_legacy_state_is_skipped_and_nothing_is_written(self):
        with open(os.path.join(self.state, "alaya.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        result = self._run("record", self._record())
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"contract_version": 1, "outcome": "skip:legacy_state"})
        self.assertEqual(result.stderr.decode("utf-8").count("\n"), 1)  # stderr は人が読む 1 行だけ
        self.assertEqual(sorted(os.listdir(self.state)), ["alaya.json"])

    def test_state_dir_lost_is_skipped_and_nothing_is_written(self):
        bad = os.path.join(self.root, "config.yaml")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("state_dir: [unclosed\n  : :\n")
        env = self._env()
        del env["RAIYA_STATE_DIR"]
        env["RAIYA_CONFIG"] = bad
        result = self._run("record", self._record(), env=env)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(json.loads(result.stdout), {"contract_version": 1, "outcome": "skip:state_dir_lost"})
        self.assertEqual(os.listdir(self.root).count("state"), 1)
        self.assertEqual(os.listdir(self.state), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "raiya.db")))

    def test_unreadable_db_is_fail_with_class_name_and_exit_0(self):
        with open(self._db_path(), "wb") as f:
            f.write(b"this is not a sqlite database" * 100)
        for verb, stdin in (("recall", {"contract_version": 1, "prompt": "hello"}), ("record", self._record()),
                            ("consolidate", {"contract_version": 1})):
            with self.subTest(verb=verb):
                result = self._run(verb, stdin)
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                self.assertEqual(self._out(result), {"contract_version": 1, "outcome": "fail:StateUnreadable"})
        self.assertIn("状態DB 読めず category=", self._hooks_log_lines()[0])

    def test_unsafe_session_id_does_not_begin_a_life(self):
        for sid in ("a/b", "..", "", None):
            with self.subTest(sid=sid):
                out = self._out(self._run("recall", {"contract_version": 1, "session_id": sid, "prompt": "hello",
                                                     "session_start": True}))
                self.assertIs(out["life_begun"], False)
                self.assertEqual(out["life"], 0)
        self.assertFalse(os.path.exists(os.path.join(self.state, "sessions")))

    def test_control_char_session_id_does_not_begin_a_life(self):
        for sid in ("bad\nid", "bad\rid", "x\u001b[31mid", "a\u0000b", "a\u007fb"):
            with self.subTest(sid=sid):
                out = self._out(self._run("recall", {"contract_version": 1, "session_id": sid, "prompt": "hello",
                                                     "session_start": True}))
                self.assertIs(out["life_begun"], False)
                self.assertEqual(out["life"], 0)
        self.assertFalse(os.path.exists(os.path.join(self.state, "sessions")))

    def test_non_ascii_printable_session_id_is_still_accepted(self):
        out = self._out(self._run("recall", {"contract_version": 1, "session_id": "セッション-1",
                                             "prompt": "hello", "session_start": True}))
        self.assertIs(out["life_begun"], True)
        self.assertTrue(self._snapshot("セッション-1")["sessions"])

    def test_skippable_recall_still_begins_the_life_and_writes_the_mark(self):
        out = self._out(self._run("recall", {"contract_version": 1, "session_id": "s9", "prompt": "/help",
                                             "session_start": True}))
        self.assertEqual(out, {"contract_version": 1, "outcome": "skip:skippable_prompt"})
        self.assertEqual(self._snapshot("s9")["life"], 1)
        self.assertTrue(self._snapshot("s9")["sessions"])

    def test_record_skips(self):
        cases = {
            "skip:skippable_user": self._record(user_text="/clear"),
            "skip:empty_assistant": self._record(assistant_text="  <private>p</private>  "),
            "skip:skippable_after_strip": self._record(
                user_text='<pasted_content id="1">only a paste</pasted_content id="1">'),
        }
        for outcome, payload in cases.items():
            with self.subTest(outcome=outcome):
                out = self._out(self._run("record", payload))
                self.assertEqual(out, {"contract_version": 1, "outcome": outcome})
        self.assertEqual(self._snapshot()["ledger"], 0)

    def test_record_reports_consolidate_due_at_threshold(self):
        outs = [self._out(self._run("record", self._record(user_text="question {}".format(i)))) for i in range(5)]
        self.assertEqual([o["pending"] for o in outs], [1, 2, 3, 4, 5])
        self.assertEqual([o["consolidate_due"] for o in outs], [False] * 4 + [True])
        self.assertEqual([o["ledger_id"] for o in outs], [1, 2, 3, 4, 5])
        self.assertIn("session=s1 ledger_id=1 pending=1", self._hooks_log_lines()[0])

    def test_truncation_is_logged_and_applied(self):
        out = self._out(self._run("record", self._record(user_text="a" * 9000)))
        self.assertEqual(out["outcome"], "ok")
        self.assertIn("切り詰めました", "\n".join(self._hooks_log_lines()))
        self.assertIn("<elided", self._ledger_bodies()[0]["user_text"])


class TestRecallContextReachesEngine(_HookTestCase):
    def test_context_passed_to_engine_recall_is_stripped_filtered_and_last_five(self):
        from unittest import mock
        from raiya.hooks import raiya_hook
        context = ["<private>hidden</private>", "/skip", "<system-reminder>x</system-reminder>",
                   'keep0 <pasted_content id="1">PASTEBODY</pasted_content id="1">',
                   '<pasted_content id="2">only paste</pasted_content id="2">']
        context += ["turn {}".format(i) for i in range(7)]
        engine = mock.Mock()
        engine.life = 1
        engine.recall.return_value = {"narrative": "", "seeds": [], "index": [], "resume": None,
                                      "alaya_warning": None, "manas_warning": None}
        args = {"session_id": "s1", "cwd": None, "prompt": "hello <private>PRIV</private>there",
                "context": context, "session_start": False}
        with mock.patch.object(raiya_hook, "MemoryEngine", return_value=engine):
            out = raiya_hook._do_recall(args, self.state)
        self.assertEqual(out["outcome"], "ok")
        (prompt,), kwargs = engine.recall.call_args
        self.assertNotIn("PRIV", prompt)
        self.assertEqual(kwargs["context"], ["turn {}".format(i) for i in range(2, 7)])
        # 5 件より少ないときは、private / 貼り付け / skippable が落ちた残りが全部入る
        args["context"] = context[:5] + ["turn A"]
        with mock.patch.object(raiya_hook, "MemoryEngine", return_value=engine):
            raiya_hook._do_recall(args, self.state)
        ctx = engine.recall.call_args[1]["context"]
        self.assertEqual(ctx, ["keep0", "turn A"])
        self.assertTrue(all("hidden" not in c and "PASTEBODY" not in c and "only paste" not in c for c in ctx))


    def test_lone_surrogate_only_context_element_is_dropped_on_the_raw_value(self):
        from unittest import mock
        from raiya.hooks import raiya_hook
        engine = mock.Mock()
        engine.life = 1
        engine.recall.return_value = {"narrative": "", "seeds": [], "index": [], "resume": None,
                                      "alaya_warning": None, "manas_warning": None}
        payload = (b'{"contract_version":1,"session_id":"s1","prompt":"hello there",'
                   b'"context":["\\ud83d","turn A"]}')
        args = raiya_hook._validate("recall", json.loads(payload))
        with mock.patch.object(raiya_hook, "MemoryEngine", return_value=engine):
            raiya_hook._do_recall(args, self.state)
        self.assertEqual(engine.recall.call_args[1]["context"], ["turn A"])


class TestLifeSurvivesMarkLoss(_HookTestCase):
    """#13: raiya-hook の実効の session_start は「stdin が true・session_id が使える・DB に記帳が無い」。
    印 (`sessions/<id>.json`) の書き込みの失敗・刈り込みは、生の数に効かない。"""

    def setUp(self):
        super().setUp()
        from unittest import mock
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _do(self, sid):
        from raiya.hooks import raiya_hook
        args = {"session_id": sid, "cwd": None, "prompt": "猫が好きです。よろしく", "context": [], "session_start": True}
        return raiya_hook._do_recall(args, self.state)

    def _life(self):
        from raiya.engine import MemoryEngine
        return MemoryEngine(state_dir=self.state, new_life=False).life

    def test_mark_write_failure_does_not_begin_life_on_each_session_start(self):
        from unittest import mock
        from tests.test_hooks_claude_code import _selective_open_failure
        lives, begun = [], []
        with mock.patch("builtins.open", side_effect=_selective_open_failure(os.path.join(self.state, "sessions"))):
            for _ in range(3):
                out = self._do("sessC")
                begun.append(out["life_begun"])
                lives.append(self._life())
        self.assertEqual(lives, [1, 1, 1])
        self.assertEqual(begun, [True, False, False])

    def test_pruned_mark_does_not_begin_a_second_life(self):
        sessions = os.path.join(self.state, "sessions")
        self._do("s00")
        os.utime(os.path.join(sessions, "s00.json"), (1, 1))
        for i in range(1, 51):
            self._do("s%02d" % i)
        self.assertFalse(os.path.exists(os.path.join(sessions, "s00.json")))
        self.assertEqual(self._life(), 51)
        out = self._do("s00")
        self.assertIs(out["life_begun"], False)
        self.assertEqual(self._life(), 51)

    def test_state_unreadable_from_begin_is_fail_and_exit_0(self):
        # begin_life_for_session が StateUnreadable("busy") を出す (T_FAIL=1 の子プロセスだけ patch)。
        code = (
            "import os, sys\n"
            "from raiya import storage\n"
            "from raiya.engine import MemoryEngine\n"
            "if os.environ.get('T_FAIL'):\n"
            "    def f(self, sid, project=None):\n"
            "        raise storage.StateUnreadable('busy', 'SENTINEL_BODY_本文')\n"
            "    MemoryEngine.begin_life_for_session = f\n"
            "from raiya.hooks import raiya_hook\n"
            "raiya_hook.main(['recall'])\n"
        )
        stdin = json.dumps({"contract_version": 1, "session_id": "sF", "prompt": "hello",
                            "session_start": True}).encode("utf-8")

        def run(fail):
            return subprocess.run([sys.executable, "-c", code], input=stdin, capture_output=True, cwd=self.root,
                                  env=self._env(extra={"T_FAIL": "1"} if fail else None), timeout=60)

        first = run(True)
        self.assertEqual(first.returncode, 0, msg=first.stderr)
        self.assertEqual(self._out(first), {"contract_version": 1, "outcome": "fail:StateUnreadable"})
        self.assertEqual(self._hooks_log_lines().__len__(), 1)
        self.assertIn("状態DB 読めず category=busy", self._hooks_log_lines()[0])
        self.assertNotIn("SENTINEL_BODY", "\n".join(self._hooks_log_lines()))
        self.assertEqual(self._snapshot("sF"), {"ledger": 0, "life": 0, "manas": 0, "sessions": False})
        second = run(False)
        self.assertEqual(second.returncode, 0, msg=second.stderr)
        out = self._out(second)
        self.assertIs(out["life_begun"], True)
        self.assertEqual(self._snapshot("sF")["life"], 1)


class TestSurrogatesAndLogging(_HookTestCase):
    def test_surrogate_session_id_with_type_error_is_exit_2_with_one_log_line(self):
        result = self._run("recall", b'{"contract_version":1,"session_id":"a\\ud800","prompt":3}')
        self.assertEqual(result.returncode, 2, msg=result.stdout)
        self.assertEqual(self._out(result)["outcome"], "refused:type")
        self.assertEqual(len(self._hooks_log_lines()), 1)
        self.assertFalse(os.path.exists(self._db_path()))

    def test_surrogate_unknown_key_is_exit_2_with_one_log_line(self):
        result = self._run("recall", b'{"contract_version":1,"prompt":"hi","x\\ud800":1}')
        self.assertEqual(result.returncode, 2, msg=result.stdout)
        self.assertEqual(self._out(result)["outcome"], "refused:field")
        self.assertEqual(len(self._hooks_log_lines()), 1)
        self.assertFalse(os.path.exists(self._db_path()))

    def test_record_with_surrogate_session_id_is_ok_and_logged(self):
        result = self._run("record", b'{"contract_version":1,"session_id":"a\\ud800","user_text":"hello",'
                                     b'"assistant_text":"answer"}')
        self.assertEqual(result.returncode, 0, msg=result.stdout)
        self.assertEqual(self._out(result)["outcome"], "ok")
        self.assertEqual(self._snapshot()["ledger"], 1)
        self.assertEqual(len(self._hooks_log_lines()), 1)
        self.assertIn("ledger_id=1", self._hooks_log_lines()[0])

    def test_hooks_log_has_no_raw_control_chars_for_refusal_and_record(self):
        sid = "x\r\u001b[31mFAKE\nforged line"
        self._run("record", {"contract_version": 1, "session_id": sid, "cwd": "/w", "user_text": 3,
                             "assistant_text": "a"})  # refusal path
        self._run("record", self._record(session_id=sid))  # ok path
        self._run("record", self._record(session_id=sid, user_text="/clear"))  # skip path
        with open(os.path.join(self.state, "hooks.log"), "rb") as f:
            raw = f.read()
        for bad in (b"\r", b"\x1b", b"\x00"):
            self.assertNotIn(bad, raw)
        lines = self._hooks_log_lines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertIn("session=None", line)
            self.assertNotIn("FAKE", line)
        self.assertEqual(self._snapshot()["ledger"], 1)  # ledger still gets the id as-is

    def test_long_session_id_is_cut_in_every_log_line(self):
        sid = "S" * 300
        self._run("record", self._record(session_id=sid))
        self._run("record", self._record(session_id=sid, user_text="/clear"))
        self._run("recall", {"contract_version": 1, "session_id": sid, "prompt": 3})
        lines = self._hooks_log_lines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertNotIn("S" * 65, line)
        self.assertIn("skip:skippable_user", lines[1])
        self.assertNotIn("skip: skip:", lines[1])


class TestUnencodableStrings(_HookTestCase):
    def test_surrogates_in_any_string_field_never_fail(self):
        raw = (b'{"contract_version":1,"session_id":"s1","cwd":"/w\\ud800","user_text":"hello \\ud83d",'
               b'"assistant_text":"answer \\ud83d"}')
        out = self._out(self._run("record", raw))
        self.assertEqual(out["outcome"], "ok")
        self.assertEqual(self._snapshot()["ledger"], 1)
        row = self._ledger_bodies()[0]
        self.assertEqual(row["assistant_text"], "answer \\ud83d")
        recall = (b'{"contract_version":1,"session_id":"s2","cwd":"/w\\ud800","prompt":"hello \\ud83d",'
                  b'"context":["ctx \\ud83d"],"session_start":true}')
        self.assertEqual(self._out(self._run("recall", recall))["outcome"], "ok")

    def test_lone_surrogate_only_user_text_and_prompt_are_skippable_on_the_raw_value(self):
        # 裁定 (2026-10-27): skippable は _clean 前の生の値で判定する (生は 1 字 = 短い)。
        # _clean 後の `\\ud83d` (6 字) で判定すると記録されてしまう。
        raw = b'{"contract_version":1,"session_id":"s1","user_text":"\\ud83d","assistant_text":"answer"}'
        result = self._run("record", raw)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._out(result)["outcome"], "skip:skippable_user")
        self.assertEqual(self._snapshot()["ledger"], 0)
        # 生の判定が最初: assistant が空でも skip:skippable_user (skip:empty_assistant ではない)
        raw = b'{"contract_version":1,"session_id":"s1","user_text":"\\ud83d","assistant_text":""}'
        self.assertEqual(self._out(self._run("record", raw))["outcome"], "skip:skippable_user")
        self.assertEqual(self._snapshot()["ledger"], 0)
        recall = b'{"contract_version":1,"session_id":"s2","prompt":"\\ud83d"}'
        result = self._run("recall", recall)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._out(result)["outcome"], "skip:skippable_prompt")

    def test_private_only_plus_lone_surrogate_is_skipped_like_stop_path(self):
        # 生の値で段ごとに判定する: strip_private 後は "\ud83d" 1 字 (短い)。_clean 後 (6 字) で判定すると記録される。
        from raiya.hooks.core import prepare_record
        self.assertEqual(prepare_record("<private>secret</private>\ud83d", "answer").skip,
                         "skip:skippable_after_strip")
        raw = (b'{"contract_version":1,"session_id":"s1","user_text":"<private>secret</private>\\ud83d",'
               b'"assistant_text":"answer"}')
        result = self._run("record", raw)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._out(result)["outcome"], "skip:skippable_after_strip")
        self.assertEqual(self._snapshot()["ledger"], 0)

    def test_recall_private_only_plus_lone_surrogate_prompt_is_skippable(self):
        recall = b'{"contract_version":1,"session_id":"s2","prompt":"<private>secret</private>\\ud83d"}'
        result = self._run("recall", recall)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._out(result)["outcome"], "skip:skippable_prompt")

    def test_context_private_only_plus_lone_surrogate_is_dropped(self):
        from unittest import mock
        from raiya.hooks import raiya_hook
        engine = mock.Mock()
        engine.life = 1
        engine.recall.return_value = {"narrative": "", "seeds": [], "index": [], "resume": None,
                                      "alaya_warning": None, "manas_warning": None}
        payload = (b'{"contract_version":1,"session_id":"s1","prompt":"hello there",'
                   b'"context":["<private>x</private>\\ud83d","turn A"]}')
        args = raiya_hook._validate("recall", json.loads(payload))
        with mock.patch.object(raiya_hook, "MemoryEngine", return_value=engine):
            raiya_hook._do_recall(args, self.state)
        self.assertEqual(engine.recall.call_args[1]["context"], ["turn A"])

    def test_record_lone_surrogates_respect_truncate_limit(self):
        from raiya.hooks.core import TRUNCATE_LIMIT
        body = "x" * 20 + "\\ud83d" * 9000
        raw = ('{"contract_version":1,"session_id":"s1","user_text":"' + body + '","assistant_text":"' + body
               + '"}').encode("ascii")
        result = self._run("record", raw)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._out(result)["outcome"], "ok")
        row = self._ledger_bodies()[0]
        for key in ("user_text", "assistant_text", "grounding_text"):
            text = row[key]
            self.assertLessEqual(len(text), TRUNCATE_LIMIT + 60, key)
            text.encode("utf-8")  # 孤立サロゲートが残っていない
            self.assertIn("elided", text, key)

    def test_record_lone_surrogate_in_assistant_only_is_recorded_clean(self):
        raw = b'{"contract_version":1,"session_id":"s1","user_text":"hello there","assistant_text":"answer \\udc00"}'
        self.assertEqual(self._out(self._run("record", raw))["outcome"], "ok")
        row = self._ledger_bodies()[0]
        self.assertTrue(row["assistant_text"].endswith("\\udc00"), row["assistant_text"])

    def test_debug_log_session_id_is_the_safe_value_or_none(self):
        from raiya import debuglog
        with open(os.path.join(self.state, "debug"), "w") as f:
            f.write("1")
        raw = b'{"contract_version":1,"session_id":"s\\ud83d1","user_text":"hello there","assistant_text":"answer"}'
        self.assertEqual(self._out(self._run("record", raw))["outcome"], "ok")
        record = [e for e in debuglog.read_events(self.state) if e.get("event") == "record"][0]
        # debug-log spec: session_id は _safe_session_id 後の値。`s\\ud83d1` は不可 -> None / ok False
        self.assertIsNone(record["session_id"])
        self.assertIs(record["session_id_ok"], False)
        raw = b'{"contract_version":1,"session_id":"s1","user_text":"hello there","assistant_text":"answer"}'
        self.assertEqual(self._out(self._run("record", raw))["outcome"], "ok")
        record = [e for e in debuglog.read_events(self.state) if e.get("event") == "record"][-1]
        self.assertEqual(record["session_id"], "s1")
        self.assertIs(record["session_id_ok"], True)

    def test_surrogate_in_command_name_is_refused(self):
        raw = (b'{"contract_version":1,"user_text":"hello","assistant_text":"a",'
               b'"tool_refs":[{"kind":"command","name":"ls\\ud800"}]}')
        result = self._run("record", raw)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self._out(result)["field"], "tool_refs")
        self.assertEqual(len(self._hooks_log_lines()), 1)
        self.assertFalse(os.path.exists(self._db_path()))

    def test_refusal_with_stdout_closed_is_still_exit_2_with_one_log_line(self):
        cmd = "exec '{}' -m raiya.hooks.raiya_hook recall >&-".format(sys.executable)
        result = subprocess.run(["sh", "-c", cmd], input=b'{"contract_version":1,"prompt":3}',
                                stderr=subprocess.PIPE, env=self._env(), cwd=self.root, timeout=60)
        self.assertEqual(result.returncode, 2, msg=result.stderr)
        self.assertEqual(len(self._hooks_log_lines()), 1)
        self.assertIn("refused:type", self._hooks_log_lines()[0])
        self.assertFalse(os.path.exists(self._db_path()))


class TestPrepareRecordOrder(_HookTestCase):
    def test_private_only_user_is_skippable_after_strip_for_raiya_hook(self):
        out = self._out(self._run("record", self._record(user_text="<private>x</private>")))
        self.assertEqual(out, {"contract_version": 1, "outcome": "skip:skippable_after_strip"})

    def test_empty_assistant_wins_over_after_strip_when_user_is_private_only(self):
        out = self._out(self._run("record", self._record(user_text="<private>x</private>", assistant_text="")))
        self.assertEqual(out["outcome"], "skip:empty_assistant")

    def test_claude_code_stop_uses_the_same_order(self):
        from raiya.hooks import claude_code
        for answer, expected in (("answer", "skip:skippable_after_strip"), ("", "skip:empty_assistant")):
            with self.subTest(answer=answer):
                transcript = os.path.join(self.root, "t.jsonl")
                with open(transcript, "w", encoding="utf-8") as f:
                    f.write(json.dumps({"type": "user", "message": {"content": "<private>x</private>"}}) + "\n")
                payload = {"session_id": "cc-" + expected[5:], "transcript_path": transcript,
                           "last_assistant_message": answer}
                self.assertEqual(claude_code.cmd_stop(payload, self.state), expected)
        self.assertFalse(os.path.exists(self._db_path()))


class TestDebugLogEvents(_HookTestCase):
    def test_level1_recall_and_record_events_carry_no_conversation_text(self):
        from raiya import debuglog
        with open(os.path.join(self.state, "debug"), "w") as f:
            f.write("1")
        secret = "SECRETWORDXYZ"
        self._out(self._run("recall", {"contract_version": 1, "session_id": "d1", "cwd": "/work",
                                       "prompt": "hello " + secret, "context": ["ctx " + secret],
                                       "session_start": True}))
        self._out(self._run("record", self._record(session_id="d1", user_text="question " + secret,
                                                   assistant_text="answer " + secret)))
        events = debuglog.read_events(self.state)
        names = [e.get("event") for e in events]
        self.assertEqual(names, ["recall", "hook_end", "record", "hook_end"], msg=events)
        recall, record = events[0], events[2]
        self.assertEqual(recall["context_n"], 1)
        self.assertIs(recall["life_begun"], True)
        self.assertEqual(recall["session_id"], "d1")
        self.assertEqual(record["ledger_id"], 1)
        self.assertEqual(record["user_len"], len("question " + secret))
        with open(os.path.join(self.state, "debug.log"), encoding="utf-8") as f:
            self.assertNotIn(secret, f.read())
        with open(os.path.join(self.state, "hooks.log"), encoding="utf-8") as f:
            self.assertNotIn(secret, f.read())

    def test_level2_adds_text(self):
        from raiya import debuglog
        with open(os.path.join(self.state, "debug"), "w") as f:
            f.write("2")
        self._run("record", self._record(user_text="question LEVEL2TEXT"))
        record = [e for e in debuglog.read_events(self.state) if e.get("event") == "record"][0]
        self.assertIn("LEVEL2TEXT", record["user_text"])

    def test_level0_writes_no_debug_log(self):
        self._run("recall", {"contract_version": 1, "prompt": "hello"})
        self.assertFalse(os.path.exists(os.path.join(self.state, "debug.log")))


class TestConsolidateVerbs(_HookTestCase):
    def _fixed_llm(self, proposals):
        body = "#!/bin/sh\ncat > /dev/null\ncat <<'EOF'\n{}\nEOF\n".format(json.dumps(proposals, ensure_ascii=False))
        return self._write_llm("fixed_llm.sh", body)

    def test_consolidate_sets_recursion_guard_env_for_the_llm_child(self):
        marker = os.path.join(self.root, "child_env.txt")
        llm = self._write_llm(
            "env_llm.sh", "#!/bin/sh\ncat > /dev/null\necho \"$RAIYA_HOOK_ACTIVE\" > '{}'\necho '[]'\n".format(marker))
        self._run("record", self._record())
        for verb in ("consolidate", "session_end"):
            if os.path.exists(marker):
                os.remove(marker)
            self._run("record", self._record(user_text="another question for " + verb))
            out = self._out(self._run(verb, {"contract_version": 1, "session_id": "s1"}, llm=llm))
            self.assertEqual(out["outcome"], "ok", msg=out)
            self.assertGreaterEqual(out["window"], 1)
            with open(marker, encoding="utf-8") as f:
                self.assertEqual(f.read().strip(), "1")

    def test_consolidate_result_shape_and_hooks_log_line(self):
        llm = self._fixed_llm([])
        self._run("record", self._record())
        out = self._out(self._run("consolidate", {"contract_version": 1, "session_id": "s1"}, llm=llm))
        self.assertEqual(out["outcome"], "ok")
        self.assertEqual(out["window"], 1)
        self.assertEqual(out["window_sessions"], 1)
        self.assertEqual(out["counts"], {key: 0 for key in (
            "圓成實", "依他起", "遍計所執", "reject", "supersede", "取り下げ照合", "双子照合")})
        self.assertIn("session=s1 consolidate window=1 sessions=1 proposals=0", self._hooks_log_lines()[-1])
        # 窓は消費済み: 次は空窓
        again = self._out(self._run("session_end", {"contract_version": 1}, llm=llm))
        self.assertEqual((again["outcome"], again["window"], again["window_sessions"]), ("ok", 0, 0))

    def test_consolidate_counts_a_planted_seed(self):
        self._run("record", self._record(user_text="我々は deploy に blue-green を使う", assistant_text="了解"))
        proposal = [{"content": "deploy は blue-green", "conditions": ["deploy"], "polarity": "無記", "kind": "決定",
                     "evidence": {"source": "user", "span": "deploy に blue-green を使う"}}]
        out = self._out(self._run("consolidate", {"contract_version": 1, "session_id": "s1"},
                                  llm=self._fixed_llm(proposal)))
        self.assertEqual(out["outcome"], "ok")
        self.assertEqual(out["counts"]["圓成實"], 1)
        self.assertEqual(set(out["counts"]), {
            "圓成實", "依他起", "遍計所執", "reject", "supersede", "取り下げ照合", "双子照合"})

    def test_llm_failure_is_fail_class_with_exit_0_and_hooks_log_line(self):
        self._run("record", self._record())
        result = self._run("consolidate", {"contract_version": 1, "session_id": "s1"})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._out(result), {"contract_version": 1, "outcome": "fail:BackendError"})
        self.assertIn("consolidate失敗: BackendError", self._hooks_log_lines()[-1])
        self.assertEqual(self._snapshot()["ledger"], 1)  # 窓は消費されない (従来どおり)

    BAD_SID = "x\r\u001b[31mFAKE"

    def _assert_log_clean(self):
        with open(os.path.join(self.state, "hooks.log"), "rb") as f:
            raw = f.read()
        for bad in (b"\r", b"\x1b", b"FAKE"):
            self.assertNotIn(bad, raw)

    def test_control_char_session_id_failure_line_shows_session_none(self):
        for verb in ("consolidate", "session_end"):
            with self.subTest(verb=verb):
                self._run("record", self._record(session_id=self.BAD_SID, user_text="question for " + verb))
                result = self._run(verb, {"contract_version": 1, "session_id": self.BAD_SID})
                self.assertEqual(result.returncode, 0)
                self.assertEqual(self._out(result)["outcome"], "fail:BackendError")
                self.assertIn("session=None consolidate失敗", self._hooks_log_lines()[-1])
        self._assert_log_clean()

    def test_control_char_session_id_window_line_shows_session_none(self):
        llm = self._fixed_llm([])
        for verb in ("consolidate", "session_end"):
            with self.subTest(verb=verb):
                self._run("record", self._record(session_id=self.BAD_SID, user_text="question for " + verb))
                result = self._run(verb, {"contract_version": 1, "session_id": self.BAD_SID}, llm=llm)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(self._out(result)["outcome"], "ok")
                self.assertIn("session=None consolidate window=1", self._hooks_log_lines()[-1])
        self._assert_log_clean()


class TestCompactVerb(_HookTestCase):
    """`compact` (契約 v1.1・設計書 §2.5.1 / §2.10)。読むだけの動詞。"""

    PRELUDE = ("record__normal", "record__paste", "record__tool_refs")

    def _prelude(self):
        for name in self.PRELUDE:
            r = self._run("record", _read_bytes(name, "stdin"))
            self.assertEqual(r.returncode, 0, msg=r.stderr)

    def _compact(self, **fields):
        payload = {"contract_version": 1, "session_id": "s1", "cwd": self.root, "window_ledger_ids": [1, 2, 3],
                   "prompt": "hello"}
        payload.update(fields)
        return self._run("compact", payload)

    def _tree_digest(self):
        import hashlib
        digest = {}
        for dirpath, _, files in os.walk(self.state):
            for f in files:
                if f in ("hooks.log", ".lock"):  # 件数だけの 1 行ログと flock の印。記憶 (raiya.db ほか) は不変であること
                    continue
                path = os.path.join(dirpath, f)
                with open(path, "rb") as fh:
                    digest[os.path.relpath(path, self.state)] = hashlib.sha256(fh.read()).hexdigest()
        return digest

    def test_control_char_session_id_log_line_shows_session_none(self):
        self._prelude()
        result = self._compact(session_id="x\r\u001b[31mFAKE")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._out(result)["outcome"], "ok")
        self.assertIn("session=None compact", self._hooks_log_lines()[-1])
        with open(os.path.join(self.state, "hooks.log"), "rb") as f:
            raw = f.read()
        for bad in (b"\r", b"\x1b", b"FAKE"):
            self.assertNotIn(bad, raw)

    def test_verb_set_equals_fixture_prefixes(self):
        from raiya.hooks import raiya_hook
        prefixes = {n.split("__")[0] for n in _cases() if n.split("__")[0] != "bogus"}
        self.assertEqual(set(raiya_hook.VERBS), prefixes)
        self.assertEqual(set(raiya_hook.ALLOWED_FIELDS), set(raiya_hook.VERBS))

    def test_ok_shape_and_no_turns_or_seeds(self):
        self._prelude()
        result = self._compact()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        out = self._out(result)
        self.assertEqual(out["outcome"], "ok")
        self.assertEqual(sorted(out), sorted([
            "contract_version", "outcome", "keep", "elided", "unknown_ids", "narrative", "cut", "chars",
            "budget_chars", "window_sessions", "project", "warnings"]))
        self.assertEqual(out["keep"], [1, 2, 3])
        self.assertTrue(out["narrative"])
        self.assertEqual(out["chars"], len(out["narrative"]))
        self.assertIsNone(out["budget_chars"])
        self.assertEqual(out["warnings"], [])
        self.assertEqual(out["unknown_ids"], [])
        self.assertEqual(out["window_sessions"], 1)

    def test_compact_is_read_only_state_dir_sha256_unchanged(self):
        self._prelude()
        before = self._tree_digest()
        for fields in ({}, {"window_ledger_ids": [1, 2, 3, 99], "budget_chars": 50},
                       {"prompt": "<private>x</private>"}, {"window_ledger_ids": []}):
            out = self._out(self._compact(**fields))
            self.assertEqual(out["outcome"], "ok")
        self.assertEqual(self._tree_digest(), before)
        self.assertFalse(os.path.exists(os.path.join(self.state, "sessions")))
        self.assertIn("raiya.db", before)

    def test_empty_window_unknown_ids_and_dedup(self):
        self._prelude()
        out = self._out(self._compact(window_ledger_ids=[]))
        self.assertEqual((out["narrative"], out["keep"], out["chars"]), ("", [], 0))
        out = self._out(self._compact(window_ledger_ids=[7, 8]))
        self.assertEqual((out["narrative"], out["unknown_ids"]), ("", [7, 8]))
        a = self._out(self._compact(window_ledger_ids=[3, 1, 2, 2, 1]))
        b = self._out(self._compact(window_ledger_ids=[1, 2, 3]))
        self.assertEqual(a, b)

    def test_window_cap_counts_before_dedup(self):
        self._prelude()
        at_cap = self._compact(window_ledger_ids=[1] * 1000)
        self.assertEqual(at_cap.returncode, 0, msg=at_cap.stderr)
        self.assertEqual(self._out(at_cap)["keep"], [1])
        over = self._compact(window_ledger_ids=[1] * 1001)
        self.assertEqual(over.returncode, 2)
        out = self._out(over)
        self.assertEqual((out["outcome"], out["field"]), ("refused:type", "window_ledger_ids"))

    def test_refusals(self):
        base = {"contract_version": 1, "session_id": "s1", "cwd": "/w", "window_ledger_ids": [1], "prompt": "p"}
        cases = [
            ("window_ledger_ids", "field", lambda d: d.pop("window_ledger_ids")),
            ("prompt", "field", lambda d: d.pop("prompt")),
            ("window_ledger_ids", "type", lambda d: d.update(window_ledger_ids=None)),
            ("window_ledger_ids", "type", lambda d: d.update(window_ledger_ids="1")),
            ("window_ledger_ids", "type", lambda d: d.update(window_ledger_ids=[1, True])),
            ("window_ledger_ids", "type", lambda d: d.update(window_ledger_ids=[1, "2"])),
            ("window_ledger_ids", "type", lambda d: d.update(window_ledger_ids=[1.0])),
            ("window_ledger_ids", "type", lambda d: d.update(window_ledger_ids=[None])),
            ("prompt", "type", lambda d: d.update(prompt=None)),
            ("prompt", "type", lambda d: d.update(prompt=5)),
            ("budget_chars", "type", lambda d: d.update(budget_chars=None)),
            ("budget_chars", "type", lambda d: d.update(budget_chars=True)),
            ("budget_chars", "type", lambda d: d.update(budget_chars=1.5)),
            ("budget_chars", "type", lambda d: d.update(budget_chars="9")),
            ("budget_chars", "type", lambda d: d.update(budget_chars=-1)),
            ("session_id", "type", lambda d: d.update(session_id=3)),
            ("cwd", "type", lambda d: d.update(cwd=3)),
            ("extra", "field", lambda d: d.update(extra=1)),
            ("contract_version", "version", lambda d: d.update(contract_version=2)),
        ]
        for field, code, mutate in cases:
            with self.subTest(field=field, code=code):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                payload = dict(base)
                mutate(payload)
                result = self._compact_raw(payload)
                self.assertEqual(result.returncode, 2, msg=payload)
                out = self._out(result)
                self.assertEqual((out["outcome"], out["field"]), ("refused:" + code, field))
                self.assertFalse(os.path.exists(self._db_path()))
                self.assertEqual(len(self._hooks_log_lines()), 1)

    def _compact_raw(self, payload):
        return self._run("compact", payload)

    def test_budget_chars_zero_and_positive_are_accepted(self):
        self._prelude()
        for budget in (0, 10, 10 ** 6):
            with self.subTest(budget=budget):
                out = self._out(self._compact(budget_chars=budget))
                self.assertEqual((out["outcome"], out["budget_chars"]), ("ok", budget))

    def test_skippable_and_private_only_and_empty_prompt_are_not_skipped(self):
        self._prelude()
        for prompt in ("/help", "", "<private>secret</private>", "\ud83d"):
            with self.subTest(prompt=prompt):
                stdin = json.dumps({"contract_version": 1, "window_ledger_ids": [1, 2, 3], "prompt": prompt})
                out = self._out(self._run("compact", stdin))
                self.assertEqual(out["outcome"], "ok")
                self.assertEqual(out["keep"], [1, 2, 3])

    def test_private_text_never_reaches_logs(self):
        self._prelude()
        self._out(self._compact(prompt="<private>TOPSECRET</private> VISIBLEWORDXYZ"))
        for path in (os.path.join(self.state, "hooks.log"), os.path.join(self.state, "debug.log")):
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    body = f.read()
                self.assertNotIn("TOPSECRET", body)
                self.assertNotIn("VISIBLEWORDXYZ", body)
        line = [l for l in self._hooks_log_lines() if " compact " in l][-1]
        self.assertRegex(line, r"session=s1 compact window=3 keep=3 elided=0 unknown=0 chars=\d+$")

    def test_debug_log_compact_event_has_counts_only_even_at_level_2(self):
        self._prelude()
        with open(os.path.join(self.state, "debug"), "w", encoding="utf-8") as f:
            f.write("2")
        self._out(self._compact(prompt="PROMPTMARKER"))
        with open(os.path.join(self.state, "debug.log"), encoding="utf-8") as f:
            body = f.read()
        events = [json.loads(l) for l in body.splitlines()]
        compact = [e for e in events if e.get("event") == "compact"]
        self.assertEqual(len(compact), 1, msg=body)
        for key in ("window_n", "keep", "elided", "unknown", "chars"):
            self.assertIn(key, compact[0])
        self.assertNotIn("PROMPTMARKER", body)
        self.assertNotIn("narrative", compact[0])

    def test_skip_responses_carry_only_version_and_outcome(self):
        out = self._out(self._run("compact", {"contract_version": 1, "window_ledger_ids": [], "prompt": "p"},
                                  env_extra={"RAIYA_HOOKS": "0"}))
        self.assertEqual(out, {"contract_version": 1, "outcome": "skip:guard"})
        self.assertFalse(os.path.exists(self._db_path()))

    def test_legacy_state_is_skipped(self):
        with open(os.path.join(self.state, "alaya.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        result = self._compact()
        self.assertEqual(result.returncode, 0)
        out = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(out, {"contract_version": 1, "outcome": "skip:legacy_state"})
        self.assertFalse(os.path.exists(self._db_path()))

    def test_unreadable_db_is_fail_not_skip(self):
        with open(self._db_path(), "wb") as f:
            f.write(b"not a sqlite database at all" * 10)
        out = self._out(self._compact())
        self.assertEqual(out, {"contract_version": 1, "outcome": "fail:StateUnreadable"})

    def test_lone_surrogate_in_old_ledger_row_is_normalized_and_chars_reset(self):
        from raiya.snapshot import write_state
        from tests._state_fixture import add_ledger_body
        shutil.rmtree(self.state)
        write_state(self.state, {})
        # 古い行: 本文は JSON の `\\ud83d` escape として DB に入っている (読むと孤立サロゲートの str)
        body = json.dumps({"id": 1, "life": 0, "session_id": "old", "user_text": "u\ud83dx",
                           "assistant_text": "a\ude00y"})
        add_ledger_body(self.state, body, row_id=1)
        result = self._compact(window_ledger_ids=[1])
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        raw = result.stdout.decode("ascii")  # ensure_ascii の出力 (孤立サロゲートの生の escape は残らない)
        out = json.loads(raw)
        self.assertEqual(out["outcome"], "ok")
        self.assertIn("\\ud83d", out["narrative"])
        self.assertIn("\\ude00", out["narrative"])
        self.assertNotIn("\ud83d", raw.replace("\\ud83d", ""))
        out["narrative"].encode("utf-8")  # 符号化できる
        self.assertEqual(out["chars"], len(out["narrative"]))

    def test_elided_lines_are_normalized(self):
        from raiya.snapshot import write_state
        from tests._state_fixture import add_ledger_body
        shutil.rmtree(self.state)
        rows = [{"id": i, "life": 0, "session_id": "old", "user_text": "u\ud83d" + str(i),
                 "assistant_text": "a" + str(i)} for i in range(1, 12)]
        write_state(self.state, {})
        for r in rows:
            add_ledger_body(self.state, json.dumps(r), row_id=r["id"])
        out = self._out(self._compact(window_ledger_ids=list(range(1, 12))))
        self.assertTrue(out["elided"], msg=out)
        for e in out["elided"]:
            self.assertEqual(sorted(e), ["from", "line", "n", "to"])
            e["line"].encode("utf-8")
        out["narrative"].encode("utf-8")
        self.assertEqual(out["chars"], len(out["narrative"]))


class TestObserveVerb(_HookTestCase):
    """`observe` (契約 v1 のまま・raiya-hook v1.2。設計書 2026-12-21-pi-observe-verb-design §7.1)。
    bash の呼び出し 1 回 = `ObservedTurn` 1 つにして `engine.imprint` を 1 回呼ぶだけの動詞。台帳は書かない。"""

    EXISTING_FIXTURE_SHA256 = {
    "bogus__verb.expect.json": "7fb609026fc49f6cb87c24e17d8fe79d2896f343acf7d1f2491d9080b31b35a8",
    "bogus__verb.stdin.json": "73841f9ef432a6cf941f4e73034c0614573c14063b93b87c08ce10d109779d06",
    "compact__bad_budget.expect.json": "0b1bd0ee8e25618217b8d16a3d3f0f11837c29f7faff681542b0a76d5945930f",
    "compact__bad_budget.stdin.json": "52925ff04eb2eff23ffdf2c8bc220c366387f917bd537304fefdcc9f6878a91d",
    "compact__bad_ids.expect.json": "0b1bd0ee8e25618217b8d16a3d3f0f11837c29f7faff681542b0a76d5945930f",
    "compact__bad_ids.stdin.json": "9875512aa1cc8c34ee985c1f68418bfb519d741c7a5007e94830138fdd99b1f2",
    "compact__empty_prompt.expect.json": "8e7a913a1e14f67b67df8ddda58f01d47624fc2646ad9a68f47eeff4172e322a",
    "compact__empty_prompt.stdin.json": "e54ae318b1b19659f7a7f15496e63a01c21f012d9571828ac15217b3066a1911",
    "compact__empty_window.expect.json": "acba0a720345634a628b95519fd3d9cc930060d939e7e9cf3833af79c1c4e29d",
    "compact__empty_window.stdin.json": "a6b7c267eb6cf1bdc0f910a3f4347dcd8c6fe7a9e23a05ad7cd1611a8396a501",
    "compact__guard.expect.json": "fc0fa5e15c019918c3af0833a9855ef7f4de462b3017686601ab6811ba75e88a",
    "compact__guard.stdin.json": "a7f42bb90bfed0469cdc83e2587ee3878160285d91ac5d8326b946e9f353e1e4",
    "compact__missing_ids.expect.json": "d2876e57bb6d69e7c66ec9557fb632cc7f344c829892bf37b245db45675ca6f6",
    "compact__missing_ids.stdin.json": "139efd5331105e550fc0a41068d67cd1ceed28a370126028fedfc4a8fb69838c",
    "compact__missing_prompt.expect.json": "d2876e57bb6d69e7c66ec9557fb632cc7f344c829892bf37b245db45675ca6f6",
    "compact__missing_prompt.stdin.json": "69e4410d820e9a4f48e80c91b4205a2132ddb8c1a4cc31042e12b90b63673dd0",
    "compact__ok.expect.json": "8e7a913a1e14f67b67df8ddda58f01d47624fc2646ad9a68f47eeff4172e322a",
    "compact__ok.stdin.json": "a7f42bb90bfed0469cdc83e2587ee3878160285d91ac5d8326b946e9f353e1e4",
    "compact__private_prompt.expect.json": "8e7a913a1e14f67b67df8ddda58f01d47624fc2646ad9a68f47eeff4172e322a",
    "compact__private_prompt.stdin.json": "18dbfc259dfc8651ba2b67432a8a51dea96a6c62f86db2d0c127269d4b989188",
    "compact__skippable_prompt.expect.json": "8e7a913a1e14f67b67df8ddda58f01d47624fc2646ad9a68f47eeff4172e322a",
    "compact__skippable_prompt.stdin.json": "0ea91f77151408e2f9c22693fd067fa3828b6acc7cd49793e5a5791f4134c6ce",
    "compact__too_many_ids.expect.json": "0b1bd0ee8e25618217b8d16a3d3f0f11837c29f7faff681542b0a76d5945930f",
    "compact__too_many_ids.stdin.json": "0a01c8ee2f806f6b89669489a9e45685a34495bda2b6fd42a898ecace940f662",
    "compact__unknown_field.expect.json": "d2876e57bb6d69e7c66ec9557fb632cc7f344c829892bf37b245db45675ca6f6",
    "compact__unknown_field.stdin.json": "9eab84c5b8e078b64563c2b456bce9f65243d858a46ad5a97f05178d08b5b525",
    "compact__unknown_ids.expect.json": "acba0a720345634a628b95519fd3d9cc930060d939e7e9cf3833af79c1c4e29d",
    "compact__unknown_ids.stdin.json": "f7227af236927bdf1898ce9811eabd430a61fe80eff32eb2aee09ef186b2ecbb",
    "compact__version2.expect.json": "9045a9739dccd68ada249d23ca227c28b0af684635ec4966d9d118d4ae456eab",
    "compact__version2.stdin.json": "49271edc7b7603dd345711b4ce4b471f96d905cdc7307a77f64627734a0910db",
    "consolidate__empty.expect.json": "510abd136807a49f1fe6cc4bb235f67267979f05b2841c2f240b0ab41784fd32",
    "consolidate__empty.stdin.json": "73841f9ef432a6cf941f4e73034c0614573c14063b93b87c08ce10d109779d06",
    "recall__guard.expect.json": "fc0fa5e15c019918c3af0833a9855ef7f4de462b3017686601ab6811ba75e88a",
    "recall__guard.stdin.json": "50f6d769daa06c35ebfbab22085281b32cf59246b10536935bc6404902884edd",
    "recall__normal.expect.json": "154a8a215529b59cf53d439bde6cd7013ebb6a3167367a15a4824b3be8271240",
    "recall__normal.stdin.json": "50f6d769daa06c35ebfbab22085281b32cf59246b10536935bc6404902884edd",
    "recall__second_session_start.expect.json": "007f8253331175f04683130b2f52b699972d73733e92c16c7c3a186f1a4a9fcd",
    "recall__second_session_start.stdin.json": "f8a7d0292e4cb4448ed9b704bc9f823b6882648cab7d8661372d23ac86165e7e",
    "recall__skippable.expect.json": "03b5e6b4039bb44fc812e23a29acb072eeec80be4b17dc29c15c1b52fb37cd9e",
    "recall__skippable.stdin.json": "867bdc277c1d02933c3c05b993628ed455725420a89b7182fa3c077f9e5eb000",
    "recall__unknown_field.expect.json": "d2876e57bb6d69e7c66ec9557fb632cc7f344c829892bf37b245db45675ca6f6",
    "recall__unknown_field.stdin.json": "8d541a6740bc6d169228edfa3e8b65e62923d5ac89e21b753353745b2de98c85",
    "recall__version2.expect.json": "9045a9739dccd68ada249d23ca227c28b0af684635ec4966d9d118d4ae456eab",
    "recall__version2.stdin.json": "91ed19d6d57612b4fbd576ff9832f7211498e49e4c5d693abd3870988964a1fc",
    "record__demoted.expect.json": "b4b20673f8dcccf65e7d32eb64c239394599357e1c014a0d345d727a544a9150",
    "record__demoted.stdin.json": "bc68573e37a908505ee33da4a5772acbe06dfc6c0a65018c960bc41b36b9071b",
    "record__grounding_nonempty.expect.json": "0b1bd0ee8e25618217b8d16a3d3f0f11837c29f7faff681542b0a76d5945930f",
    "record__grounding_nonempty.stdin.json": "8f46a2d5234bc015903613ca658342cea25e9144eba8b470f299d369246c8592",
    "record__harness_tag.expect.json": "66471cf80aea139bce7c3059ca019f548ee7cc95ab294731b446b377696a37bc",
    "record__harness_tag.stdin.json": "1a856efcc204b4b3b653779cd38253f7c644ec5b019ab83eb6a05c5a2bd13bde",
    "record__normal.expect.json": "b4b20673f8dcccf65e7d32eb64c239394599357e1c014a0d345d727a544a9150",
    "record__normal.stdin.json": "d9726469f309337c6f96351ca24d39b4f6cadce08692fe604519ad8fa4862d81",
    "record__paste.expect.json": "b4b20673f8dcccf65e7d32eb64c239394599357e1c014a0d345d727a544a9150",
    "record__paste.stdin.json": "1422955f61e9622bb866087525a6f8ec1c26bacfd9e2a0187dcb249f3249b66c",
    "record__private_only.expect.json": "183c3d0741a2b4610fc6247330aad33971c68171335abee05a7ee278eb7bf059",
    "record__private_only.stdin.json": "3d88b55ae05570e478049327cc5689bc6c3fa4a92b7bcc182d1872ee308b1419",
    "record__tool_refs_bad.expect.json": "0b1bd0ee8e25618217b8d16a3d3f0f11837c29f7faff681542b0a76d5945930f",
    "record__tool_refs_bad.stdin.json": "4f8ba8491daefa043b3fe4e3176ea05b1c829a2452302a986d474ec5ba52961e",
    "record__tool_refs.expect.json": "b4b20673f8dcccf65e7d32eb64c239394599357e1c014a0d345d727a544a9150",
    "record__tool_refs.stdin.json": "e11d726b8b20a2dfa4caa75b22bba51a8f10538684fbac93ecb142642722591d",
    "session_end__empty.expect.json": "510abd136807a49f1fe6cc4bb235f67267979f05b2841c2f240b0ab41784fd32",
    "session_end__empty.stdin.json": "73841f9ef432a6cf941f4e73034c0614573c14063b93b87c08ce10d109779d06",
    }

    def _observe(self, observations=None, proposals=None, **fields):
        payload = json.loads(_read_bytes("observe__ok", "stdin"))
        if observations is not None:
            payload["observations"] = observations
        if proposals is not None:
            payload["proposals"] = proposals
        payload.update(fields)
        return self._run("observe", payload)

    def _obs(self, command="pytest tests/test_parse.py", output="1 failed: test_parse - KeyError: 'x'",
             is_error=True):
        return {"tool": "bash", "command": command, "output": output, "is_error": is_error}

    def _prop(self, spans=("pytest tests/test_parse.py", "KeyError: 'x'"), content="pytest tests/test_parse.py → KeyError: 'x'",
              conditions=("test_parse", "pytest")):
        return {"kind": "試行", "content": content, "conditions": list(conditions),
                "evidence": [{"span": s} for s in spans]}

    def _engine(self):
        from raiya.engine import MemoryEngine
        return MemoryEngine(state_dir=self.state, new_life=False)

    def _seeds(self):
        return self._engine().alaya.list_seeds()

    def _imprint_log(self):
        return self._engine().alaya.list_imprint_log()

    def test_ok_plants_one_trial_and_writes_no_ledger_row(self):
        result = self._observe()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        out = self._out(result)
        seeds = self._seeds()
        self.assertEqual(len(seeds), 1, msg=seeds)
        seed = seeds[0]
        self.assertEqual(out["outcome"], "ok")
        self.assertEqual(out["project"], "/work")
        self.assertEqual(out["planted"], 1)
        self.assertEqual(out["results"], [{"decision": "依他起", "kind": "試行", "seed_id": seed["id"], "is_new": True}])
        self.assertEqual((seed["kind"], seed["sansho"], seed["strength"]), ("試行", "依他起", 1))
        self.assertIs(seed["evidences"][1]["observed"], True)
        self.assertEqual(seed["evidences"][1]["turn"]["observation_ref"], "tool=bash is_error=true")
        self.assertEqual(self._ledger_bodies(), [])
        self.assertNotIn("sansho", out)
        self.assertEqual(seed["evidences"][0]["turn"]["assistant_text"], "pytest tests/test_parse.py")

    def test_debug_output_chars_is_the_length_of_the_bounded_output(self):
        with open(os.path.join(self.state, "debug"), "w", encoding="utf-8") as f:
            f.write("1")
        output = "1 failed: test_parse - KeyError: 'x'"
        self._out(self._observe(observations=[self._obs(output=output), self._obs(output="abc")]))
        with open(os.path.join(self.state, "debug.log"), encoding="utf-8") as f:
            events = [json.loads(l) for l in f.read().splitlines()]
        (observe,) = [e for e in events if e.get("event") == "observe"]
        self.assertEqual(observe["output_chars"], len(output) + 3)

    def test_is_error_false_is_written_into_the_observation_ref(self):
        self._out(self._observe(observations=[self._obs(is_error=False)]))
        self.assertEqual(self._seeds()[0]["evidences"][1]["turn"]["observation_ref"], "tool=bash is_error=false")

    def test_private_is_stripped_before_truncation(self):
        output = "<private>SECRET" + "a" * 9000 + "</private>\nKeyError: 'x'"
        out = self._out(self._observe(observations=[self._obs(output=output)]))
        self.assertEqual(out["planted"], 1, msg=out)
        seed = self._seeds()[0]
        texts = [seed["evidences"][1]["turn"]["observation_text"], json.dumps(self._imprint_log()[-1], ensure_ascii=False)]
        for text in texts:
            self.assertNotIn("SECRET", text)
            self.assertNotIn("<private>", text)
        self.assertIn("KeyError: 'x'", seed["evidences"][1]["turn"]["observation_text"])

    def test_private_block_whose_close_tag_would_be_elided_is_still_stripped(self):
        # 切ってから除くと、閉じの印が省かれた中ほどに落ちて塊が閉じなくなり (閉じの無い塊は残る)、秘密が頭に残る。除いてから切る。
        output = "<private>SECRET" + "a" * 9000 + "</private>" + "b" * 9000 + "\nKeyError: 'x'"
        out = self._out(self._observe(observations=[self._obs(output=output)]))
        self.assertEqual(out["planted"], 1, msg=out)
        text = self._seeds()[0]["evidences"][1]["turn"]["observation_text"]
        self.assertNotIn("SECRET", text)
        self.assertNotIn("<private>", text)
        self.assertNotIn("SECRET", json.dumps(self._imprint_log()[-1], ensure_ascii=False))

    def test_private_in_the_command_is_stripped_too(self):
        out = self._out(self._observe(observations=[self._obs(command="<private>TOPSECRET</private>pytest tests/test_parse.py")]))
        self.assertEqual(out["planted"], 1, msg=out)
        self.assertNotIn("TOPSECRET", json.dumps(self._imprint_log()[-1], ensure_ascii=False))

    def test_long_output_keeps_head_and_tail_and_cuts_the_middle(self):
        output = "H" * 5000 + "MIDDLE" + "T" * 5000 + "\nKeyError: 'x'"
        proposals = [self._prop(), self._prop(spans=("pytest tests/test_parse.py", "MIDDLE"), content="pytest → MIDDLE")]
        out = self._out(self._observe(observations=[self._obs(output=output)], proposals=proposals))
        self.assertEqual([r["decision"] for r in out["results"]], ["依他起", "遍計所執"])
        self.assertEqual(out["planted"], 1)
        text = self._seeds()[0]["evidences"][1]["turn"]["observation_text"]
        self.assertLessEqual(len(text), 8000)
        self.assertIn("\ufffc", text)
        self.assertRegex(self._hooks_log_lines()[-1], r" observe observations=1 truncated=1 ")

    def test_bound_observation_never_exceeds_the_type_limit(self):
        from raiya.hooks import raiya_hook
        for n in (8000, 8001, 1_000_000, 6_000_000):
            with self.subTest(n=n):
                text, truncated = raiya_hook._bound_observation("x" * n)
                self.assertLessEqual(len(text), 8000)
                self.assertEqual(truncated, n != 8000)
        self.assertEqual(raiya_hook._bound_observation("short"), ("short", False))

    def test_refusals(self):
        def drop(key):
            return lambda p: p.pop(key)

        def obs0(**kw):
            return lambda p: p["observations"][0].update(kw)

        def prop0(**kw):
            return lambda p: p["proposals"][0].update(kw)

        cases = (
            ("no observations", drop("observations"), "field", "observations"),
            ("empty observations", lambda p: p.update(observations=[]), "type", "observations"),
            ("17 observations", lambda p: p.update(observations=[self._obs()] * 17), "type", "observations"),
            ("is_error str", obs0(is_error="yes"), "type", "observations"),
            ("empty command", obs0(command=""), "type", "observations"),
            ("command too long", obs0(command="c" * 8001), "type", "observations"),
            ("output too long", obs0(output="o" * 1_000_001), "type", "observations"),
            ("extra key", obs0(exit_code=1), "type", "observations"),
            ("tool read", obs0(tool="read"), "type", "observations"),
            ("observations null", lambda p: p.update(observations=None), "type", "observations"),
            ("no proposals", drop("proposals"), "field", "proposals"),
            ("empty proposals", lambda p: p.update(proposals=[]), "type", "proposals"),
            ("9 proposals", lambda p: p.update(proposals=[self._prop()] * 9), "type", "proposals"),
            ("kind 回避策", prop0(kind="回避策"), "type", "proposals"),
            ("action key", prop0(action="new"), "type", "proposals"),
            ("polarity key", prop0(polarity="+"), "type", "proposals"),
            ("sansho key", prop0(sansho="x"), "type", "proposals"),
            ("evidence source", prop0(evidence=[{"span": "x", "source": "user"}]), "type", "proposals"),
            ("empty conditions", prop0(conditions=[]), "type", "proposals"),
            ("empty content", prop0(content=""), "type", "proposals"),
            ("empty span", prop0(evidence=[{"span": ""}]), "type", "proposals"),
            ("9 conditions", prop0(conditions=["c%d" % i for i in range(9)]), "type", "proposals"),
            ("condition 257 chars", prop0(conditions=["c" * 257]), "type", "proposals"),
            ("9 evidence", prop0(evidence=[{"span": "s%d" % i} for i in range(9)]), "type", "proposals"),
            ("content 2001 chars", prop0(content="c" * 2001), "type", "proposals"),
            ("span 2001 chars", prop0(evidence=[{"span": "s" * 2001}]), "type", "proposals"),
            ("is_error missing", lambda p: p["observations"][0].pop("is_error"), "type", "observations"),
            ("tool missing", lambda p: p["observations"][0].pop("tool"), "type", "observations"),
            ("command missing", lambda p: p["observations"][0].pop("command"), "type", "observations"),
            ("output missing", lambda p: p["observations"][0].pop("output"), "type", "observations"),
            ("proposal kind missing", lambda p: p["proposals"][0].pop("kind"), "type", "proposals"),
            ("proposal content missing", lambda p: p["proposals"][0].pop("content"), "type", "proposals"),
            ("proposal conditions missing", lambda p: p["proposals"][0].pop("conditions"), "type", "proposals"),
            ("proposal evidence missing", lambda p: p["proposals"][0].pop("evidence"), "type", "proposals"),
            ("proposals null", lambda p: p.update(proposals=None), "type", "proposals"),
            ("session_id int", lambda p: p.update(session_id=3), "type", "session_id"),
            ("cwd int", lambda p: p.update(cwd=3), "type", "cwd"),
        )
        for label, mutate, code, field in cases:
            with self.subTest(label):
                shutil.rmtree(self.state)
                os.makedirs(self.state)
                payload = json.loads(_read_bytes("observe__ok", "stdin"))
                mutate(payload)
                result = self._run("observe", payload)
                self.assertEqual(result.returncode, 2, msg=result.stderr)
                self.assertEqual(self._out(result),
                                 {"contract_version": 1, "outcome": "refused:" + code, "field": field})
                self.assertFalse(os.path.exists(self._db_path()))

    def test_type_checks_run_in_the_order_session_id_cwd_observations_proposals(self):
        payload = json.loads(_read_bytes("observe__ok", "stdin"))
        payload.update(session_id=1, cwd=1, observations=[], proposals=[])
        steps = (("session_id", {}), ("cwd", {"session_id": "s"}), ("observations", {"session_id": "s", "cwd": None}),
                 ("proposals", {"session_id": "s", "cwd": None, "observations": [self._obs()]}))
        for field, fixes in steps:
            with self.subTest(field):
                p = dict(payload)
                p.update(fixes)
                self.assertEqual(self._out(self._run("observe", p))["field"], field)

    def test_no_project_plants_nothing_and_logs_one_line(self):
        result = self._observe(cwd=None)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._out(result), {"contract_version": 1, "outcome": "skip:no_project"})
        self.assertTrue(self._hooks_log_lines()[-1].endswith(" session=sess observe skip:no_project"),
                        msg=self._hooks_log_lines())
        self.assertEqual(self._seeds(), [])
        self.assertEqual(self._imprint_log(), [])

    def test_hooks_log_carries_counts_only(self):
        out = self._out(self._observe(observations=[self._obs(output="BODYTEXT KeyError: 'x'")],
                                      proposals=[self._prop(content="BODYTEXT pytest tests/test_parse.py → KeyError: 'x'")]))
        self.assertEqual(out["planted"], 1)
        for line in self._hooks_log_lines():
            self.assertNotIn("BODYTEXT", line)
            self.assertNotIn("KeyError", line)
        self.assertTrue(self._hooks_log_lines()[-1].endswith(
            "session=sess observe observations=1 truncated=0 proposals=1 planted=1 遍計所執=0 reject=0"),
            msg=self._hooks_log_lines())

    def test_hooks_log_counts_quarantine(self):
        self._out(self._observe(proposals=[self._prop(spans=("pytest tests/test_parse.py", "KeyErrar: 'x'"))]))
        self.assertTrue(self._hooks_log_lines()[-1].endswith(
            "observations=1 truncated=0 proposals=1 planted=0 遍計所執=1 reject=0"), msg=self._hooks_log_lines())

    def test_hooks_log_counts_reject(self):
        out = self._out(self._observe(proposals=[self._prop(conditions=("zzzqqq",))]))
        self.assertEqual(out["results"][0]["decision"], "reject")
        self.assertTrue(self._hooks_log_lines()[-1].endswith(
            "observations=1 truncated=0 proposals=1 planted=0 遍計所執=0 reject=1"), msg=self._hooks_log_lines())

    def test_limits_are_inclusive(self):
        # 契約 §7.1 の上限ちょうど: 観測 16・提案 8・command 8000・output 1,000,000・縁 8 x 256・根拠 8・content / span 2000。
        # 縁と行いの根拠は command に、2000 字の span は output の頭に置く (output は 8000 字に収められ、頭が残る)。
        span = "S" * 2000
        edges = ["e%03d" % i + "E" * 252 for i in range(8)]
        self.assertEqual([len(e) for e in edges], [256] * 8)
        command = " ".join(edges)
        command += "p" * (8000 - len(command))
        output = span + " " + "O" * (1_000_000 - 2001)
        self.assertEqual((len(command), len(output)), (8000, 1_000_000))
        prop = self._prop(content="K" * 2000, conditions=edges, spans=[span] + edges[:7])
        self.assertEqual((len(prop["evidence"]), len(prop["content"]), len(prop["conditions"])), (8, 2000, 8))
        out = self._out(self._observe(observations=[self._obs(command=command, output=output)] + [self._obs()] * 15,
                                      proposals=[prop] + [self._prop()] * 7))
        self.assertEqual(out["outcome"], "ok", msg=out)
        self.assertEqual(len(out["results"]), 8)
        self.assertEqual(out["results"][0]["decision"], "依他起", msg=out)

    def test_lone_surrogate_in_content_conditions_and_span_is_cleaned(self):
        # output は別に守られている (test_lone_surrogate_in_output_is_cleaned)。ここは content / conditions / span の _clean。
        mark = "LONESURROGATE"
        payload = json.loads(_read_bytes("observe__ok", "stdin"))
        payload["observations"][0]["output"] = "1 failed: test_parse - KeyError: 'x'"
        payload["proposals"] = [self._prop(spans=("pytest tests/test_parse.py", "KeyError: 'x'"),
                                           content="pytest " + mark + " KeyError: 'x'",
                                           conditions=("test_parse", "pytest" + mark))]
        payload["proposals"][0]["evidence"][1]["span"] = "KeyError: 'x'" + mark
        payload["observations"][0]["output"] += mark
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(mark, "\\ud83d")
        self.assertEqual(raw.count("\\ud83d"), 4)
        result = self._run("observe", raw)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self._out(result)["outcome"], "ok")
        (seed,) = self._seeds()
        self.assertIn("\\ud83d", seed["content"])

    def test_debug_level_two_has_no_body(self):
        with open(os.path.join(self.state, "debug"), "w", encoding="utf-8") as f:
            f.write("2")
        self._out(self._observe(observations=[self._obs(output="BODYTEXT KeyError: 'x'")],
                                proposals=[self._prop(content="BODYTEXT pytest tests/test_parse.py → KeyError: 'x'")]))
        with open(os.path.join(self.state, "debug.log"), encoding="utf-8") as f:
            body = f.read()
        events = [json.loads(l) for l in body.splitlines()]
        observe = [e for e in events if e.get("event") == "observe"]
        self.assertEqual(len(observe), 1, msg=body)
        self.assertEqual((observe[0]["observations_n"], observe[0]["proposals_n"], observe[0]["planted"]), (1, 1, 1))
        self.assertEqual((observe[0]["project"], observe[0]["cwd_project"]), ("/work", "/work"))
        self.assertNotIn("BODYTEXT", body)
        self.assertNotIn("pytest tests/test_parse.py", body)
        for key in ("user_text", "grounding_text", "assistant_text", "prompt", "prompt_raw", "context", "narrative"):
            self.assertNotIn(key, observe[0])

    def test_lone_surrogate_in_output_is_cleaned(self):
        payload = json.loads(_read_bytes("observe__ok", "stdin"))
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(
            "1 failed: test_parse - KeyError: 'x'", "1 failed \\ud83d KeyError: 'x'")
        result = self._run("observe", raw)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(self._out(result)["outcome"], "ok")
        self.assertIn("\\ud83d", self._seeds()[0]["evidences"][1]["turn"]["observation_text"])

    def test_misquoted_span_is_quarantined_not_planted(self):
        out = self._out(self._observe(proposals=[self._prop(spans=("pytest tests/test_parse.py", "KeyErrar: 'x'"))]))
        self.assertEqual([r["decision"] for r in out["results"]], ["遍計所執"])
        self.assertEqual(out["planted"], 0)
        self.assertEqual(self._seeds(), [])
        self.assertEqual(len(self._engine().alaya.list_quarantine()), 1)

    def test_act_echoed_in_output_falls_to_disposition(self):
        # 設計書 §11.2-6・§15.1: 出力がコマンドの字を繰り返す (set -x・make のエコー) と、行いの span が観測の側にも当たり、
        # 対が立たず 性向 に下がる。門の規則 (TRIAL_NEEDS_PAIR) は変えない。
        from raiya import alaya
        out = self._out(self._observe(observations=[
            self._obs(output="+ pytest tests/test_parse.py\n1 failed: test_parse - KeyError: 'x'")]))
        (seed,) = self._seeds()
        self.assertEqual(seed["kind"], "性向")
        self.assertEqual([(r["decision"], r["kind"], r["is_new"]) for r in out["results"]], [("依他起", "性向", True)])
        self.assertIn(alaya.TRIAL_NEEDS_PAIR, self._imprint_log()[-1]["reason"])

    def test_act_echoed_in_an_earlier_calls_output_falls_to_disposition(self):
        # 前の呼び出しの出力に同じコマンドの字が在る場合も、span は先の往復で見つかって観測の側に数えられる (§15.1)。
        out = self._out(self._observe(observations=[
            self._obs(command="cat run.sh", output="pytest tests/test_parse.py", is_error=False), self._obs()]))
        (seed,) = self._seeds()
        self.assertEqual(seed["kind"], "性向")
        self.assertEqual(out["results"][0]["kind"], "性向")

    def test_existing_fixtures_are_unchanged(self):
        import hashlib
        present = {f for f in os.listdir(FIXTURE_DIR) if not f.startswith("observe__")}
        self.assertEqual(present, set(self.EXISTING_FIXTURE_SHA256))
        for name, digest in self.EXISTING_FIXTURE_SHA256.items():
            with open(os.path.join(FIXTURE_DIR, name), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest, msg=name)


class TestNoBackendImport(unittest.TestCase):
    def test_raiya_hook_source_does_not_import_backend_anywhere(self):
        with open(HOOK_PATH, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertFalse(any(a.name == "backend" or a.name.endswith(".backend") for a in node.names))
            elif isinstance(node, ast.ImportFrom):
                self.assertFalse(node.module == "backend" or (node.module or "").endswith(".backend"))
                self.assertFalse(any(a.name == "backend" for a in node.names))

    def test_backend_is_not_loaded_after_recall_record_and_compact(self):
        root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("RAIYA_")}
        env.update(RAIYA_CONFIG="", RAIYA_STATE_DIR=os.path.join(root, "state"),
                   PYTHONPATH=REPO_ROOT + os.pathsep + env.get("PYTHONPATH", ""))
        code = (
            "import io, runpy, sys\n"
            "sys.argv = ['raiya-hook', sys.argv[1]]\n"
            "class _In:\n"
            "    buffer = io.BytesIO(open(%r, 'rb').read())\n"
            "sys.stdin = _In()\n"
            "try:\n"
            "    runpy.run_module('raiya.hooks.raiya_hook', run_name='__main__')\n"
            "except SystemExit as e:\n"
            "    print('exit', e.code, file=sys.stderr)\n"
            "print('BACKEND_LOADED' if 'raiya.backend' in sys.modules else 'BACKEND_ABSENT')\n"
        )
        # compact は同じ state_dir に 3 往復を記録した後の ok case (窓が空だと rows_by_ids / 発芽の前に返るため)
        for verb, name in (("recall", "recall__normal"), ("record", "record__normal"), ("record", "record__paste"),
                           ("record", "record__tool_refs"), ("compact", "compact__ok"),
                           ("observe", "observe__ok")):
            with self.subTest(verb=verb, name=name):
                path = os.path.join(FIXTURE_DIR, name + ".stdin.json")
                result = subprocess.run([sys.executable, "-c", code % path, verb], capture_output=True, text=True,
                                        env=env, cwd=root, timeout=60)
                self.assertEqual(result.stderr.strip(), "exit 0", msg=result.stderr)
                lines = result.stdout.splitlines()
                self.assertEqual(json.loads(lines[0])["outcome"], "ok")
                self.assertEqual(lines[1], "BACKEND_ABSENT")


class TestEngineToolRefs(unittest.TestCase):
    def test_record_turn_writes_tool_refs_only_when_given(self):
        from raiya.engine import MemoryEngine
        root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        engine = MemoryEngine(state_dir=root, new_life=False)
        engine.record_turn("hello", "answer")
        engine.record_turn("hello", "answer", tool_refs=[])
        engine.record_turn("hello", "answer", tool_refs=[{"kind": "command", "name": "ls"}])
        engine.record_turn("hello", "answer", tool_refs="not a list")
        rows = engine.ledger.rows_by_ids([1, 2, 3, 4])
        got = [("tool_refs" in rows[i], rows[i].get("tool_refs")) for i in (1, 2, 3, 4)]
        self.assertEqual(got, [(False, None), (True, []), (True, [{"kind": "command", "name": "ls"}]),
                               (False, None)])


if __name__ == "__main__":
    unittest.main()
