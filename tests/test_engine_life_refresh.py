"""#14: 区間の中で書く life は読み直した DB の値、`engine.life` は区間ごとに更新する。

長命のエンジン (MCP サーバ) が構築された後に hooks が生を進めても、manas_log・introspections の行は
その区間で読み直した life で書かれる。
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
from tests._state_fixture import table_bodies  # noqa: E402


class TestLifeIsReadPerSection(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)
        self.hook = MemoryEngine(self.tmpdir, new_life=False)
        self.hook.begin_new_life()
        self.mcp = MemoryEngine(self.tmpdir, new_life=False)
        self.hook.begin_new_life()
        self.hook.begin_new_life()

    def test_record_introspection_writes_the_db_life_not_the_construction_life(self):
        self.mcp.record_introspection("r")
        rows = [json.loads(b) for b in table_bodies(self.tmpdir, "introspections")]
        self.assertEqual(rows[-1]["life"], 3)

    def test_recall_manas_log_row_has_the_db_life(self):
        self.mcp.recall("猫")
        rows = [json.loads(b) for b in table_bodies(self.tmpdir, "manas_log")]
        self.assertEqual(rows[-1]["life"], 3)

    def test_engine_life_follows_the_last_section_including_read_verbs(self):
        self.assertEqual(self.mcp.life, 1)
        self.mcp.audit()
        self.assertEqual(self.mcp.life, 3)

    def test_failed_op_leaves_life_attribute_unchanged(self):
        self.mcp.audit()
        self.assertEqual(self.mcp.life, 3)
        self.hook.begin_new_life()  # DB の life = 4
        with self.assertRaises(ZeroDivisionError):
            self.mcp._locked(lambda: (self.mcp.alaya.begin_new_life(), 1 / 0), grant="life")
        self.assertEqual(self.mcp.life, 3)
        self.assertEqual(MemoryEngine(self.tmpdir, new_life=False).life, 4)

    def test_commit_failure_leaves_life_attribute_unchanged(self):
        # op は成功するが flush で失敗 (ROLLBACK)。_discard を無効にして、メモリの state に op の結果 (life 5) が
        # 残っていても、属性は COMMIT の成功後にだけ更新される (with の中で代入すると 5 になる)。
        self.mcp.audit()
        self.assertEqual(self.mcp.life, 3)
        self.hook.begin_new_life()  # DB の life = 4

        def boom(conn, store, grant):
            raise sqlite3.OperationalError("boom")

        with mock.patch.dict(storage._FLUSHERS, {ManasStore: boom}), \
                mock.patch.object(self.mcp._backend, "_discard"):
            with self.assertRaises(storage.StateUnreadable):
                self.mcp.begin_new_life()
        self.assertEqual(self.mcp.life, 3)
        self.assertEqual(MemoryEngine(self.tmpdir, new_life=False).life, 4)


if __name__ == "__main__":
    unittest.main()
