"""#13: 「この session で生を始めたか」を raiya.db の追記専用の表 `session_lives` に記す。

調べることと生を進めることは 1 つの書く区間 (1 回の COMMIT) の中で起きる。表は最初に書くときに作る。
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import storage  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from raiya.manas import ManasStore  # noqa: E402
from tests._state_fixture import db_path, mutate, ro, table_bodies  # noqa: E402


def _tables(state_dir):
    with ro(state_dir) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _db_life(state_dir):
    return MemoryEngine(state_dir, new_life=False).life


class TestBeginLifeForSession(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)

    def engine(self):
        return MemoryEngine(self.tmpdir, new_life=False)

    def test_begins_once_per_session_id(self):
        e = self.engine()
        self.assertIs(e.begin_life_for_session("s1"), True)
        self.assertIs(e.begin_life_for_session("s1"), False)
        self.assertEqual(_db_life(self.tmpdir), 1)

    def test_two_engines_alternating_on_one_session_begin_once(self):
        e1, e2 = self.engine(), self.engine()
        results = [e1.begin_life_for_session("s1"), e2.begin_life_for_session("s1"),
                   e1.begin_life_for_session("s1"), e2.begin_life_for_session("s1")]
        self.assertEqual(results, [True, False, False, False])
        self.assertEqual(_db_life(self.tmpdir), 1)

    def test_stale_precheck_is_rechecked_inside_the_write_section(self):
        # 先の照会 (読む区間) の後に別の書き手が同じ session を始めた競合: 書く区間の照会し直しが止める。
        e1, e2 = self.engine(), self.engine()
        self.assertIs(e1.begin_life_for_session("s1"), True)
        with mock.patch.object(e2, "_read_locked", return_value=False):
            self.assertIs(e2.begin_life_for_session("s1"), False)
        self.assertEqual(_db_life(self.tmpdir), 1)

    def test_each_new_session_id_begins_one_life(self):
        e = self.engine()
        for sid in ("s1", "s2", "s3"):
            e.begin_life_for_session(sid)
        self.assertEqual(_db_life(self.tmpdir), 3)
        self.assertEqual(e.life, 3)

    def test_row_body_and_table_are_created_lazily(self):
        e = self.engine()
        self.assertEqual(_tables(self.tmpdir), set(storage.REQUIRED_TABLES))
        e.begin_life_for_session("s1")
        self.assertEqual(_tables(self.tmpdir), set(storage.REQUIRED_TABLES) | {"session_lives"})
        bodies = table_bodies(self.tmpdir, "session_lives", order="session_id")
        self.assertEqual(len(bodies), 1)
        body = json.loads(bodies[0])
        self.assertEqual(set(body), {"session_id", "life", "ts", "project"})
        self.assertEqual(body["session_id"], "s1")
        self.assertEqual(body["life"], 1)

    def test_rows_are_append_only(self):
        self.engine().begin_life_for_session("s1")
        conn = sqlite3.connect(db_path(self.tmpdir), isolation_level=None)
        self.addCleanup(conn.close)
        for sql in ("UPDATE session_lives SET body='x'", "DELETE FROM session_lives"):
            with self.subTest(sql=sql):
                with self.assertRaises(sqlite3.IntegrityError) as cm:
                    conn.execute(sql)
                self.assertIn("append-only", str(cm.exception))

    def test_failed_commit_writes_neither_life_nor_row(self):
        e = self.engine()

        def boom(conn, store, grant):
            raise sqlite3.OperationalError("boom")

        with mock.patch.dict(storage._FLUSHERS, {ManasStore: boom}):
            with self.assertRaises(storage.StateUnreadable):
                e.begin_life_for_session("s1")
        self.assertEqual(_db_life(self.tmpdir), 0)
        self.assertNotIn("session_lives", _tables(self.tmpdir))

    def test_other_verbs_and_lookups_do_not_create_the_table(self):
        e = self.engine()
        e.audit()
        e.inspect_seeds()
        e.recall("猫")
        e.record_turn("猫が好きです", "そうですか")
        self.assertIs(e._read_locked(lambda: e.alaya.session_began("s1")), False)
        self.assertEqual(_tables(self.tmpdir), set(storage.REQUIRED_TABLES))

    def test_invalid_session_id_raises_and_writes_nothing(self):
        e = self.engine()
        for bad in ("", None, 1):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    e.begin_life_for_session(bad)
        self.assertEqual(_db_life(self.tmpdir), 0)
        self.assertEqual(_tables(self.tmpdir), set(storage.REQUIRED_TABLES))

    def test_unreadable_row_body_counts_as_present(self):
        e = self.engine()
        e.begin_life_for_session("s1")
        mutate(self.tmpdir, lambda c: c.execute("INSERT INTO session_lives(session_id, body) VALUES ('s2', '{')"))
        self.assertIs(e.begin_life_for_session("s2"), False)
        self.assertEqual(_db_life(self.tmpdir), 1)

    def test_non_ascii_session_id_round_trips(self):
        e = self.engine()
        self.assertIs(e.begin_life_for_session("セッション-1"), True)
        self.assertIs(e.begin_life_for_session("セッション-1"), False)


if __name__ == "__main__":
    unittest.main()
