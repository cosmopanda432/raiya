"""形式検証 9a: テストのプロセスの audit hook (tests/_audit_guard.py)。

拒まれる側のテストは、存在しない ABSENT の下にしか当てない。消すのは自作の mkdtemp の中だけ。
"""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import _audit_guard

T = os.path.realpath(tempfile.gettempdir())
ABSENT = "/nonexistent-raiya-9a-guard"
W = os.O_WRONLY | os.O_CREAT | os.O_TRUNC


def ROOT():
    return "/"


def _no_getcwd():
    raise AssertionError("getcwd must not be called")


class TestPathsToCheck(unittest.TestCase):
    def test_guarded_and_ownership_events_are_the_spec(self):
        self.assertEqual(
            _audit_guard.GUARDED_EVENTS,
            frozenset({"os.remove", "os.rmdir", "shutil.rmtree", "os.rename", "os.truncate", "open"}),
        )
        self.assertEqual(
            _audit_guard.OWNERSHIP_EVENTS,
            frozenset({"tempfile.mkdtemp", "tempfile.mkstemp"}),
        )

    def test_extra_allowed_is_empty(self):
        self.assertEqual(_audit_guard.EXTRA_ALLOWED, {})

    def test_remove_names_the_link_not_its_target(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        os.symlink("/", os.path.join(d, "link"))
        self.assertEqual(
            _audit_guard.paths_to_check("os.remove", (d + "/link", -1), getcwd=ROOT),
            [("os.remove", os.path.realpath(d) + "/link")],
        )

    def test_open_trunc_names_the_link_target(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        os.symlink(os.path.join(d, "real"), os.path.join(d, "link2"))
        self.assertEqual(
            _audit_guard.paths_to_check("open", (d + "/link2", "w", W), getcwd=ROOT),
            [("open:overwrite", os.path.realpath(d) + "/real")],
        )

    def test_relative_path_joins_cwd_only_when_needed(self):
        self.assertEqual(
            _audit_guard.paths_to_check("os.remove", ("a/b", -1), getcwd=lambda: T + "/w"),
            [("os.remove", T + "/w/a/b")],
        )
        self.assertEqual(
            _audit_guard.paths_to_check("os.remove", (T + "/x", -1), getcwd=_no_getcwd),
            [("os.remove", T + "/x")],
        )

    def test_dir_fd_is_resolved_with_fd_path(self):
        self.assertEqual(
            _audit_guard.paths_to_check("os.remove", ("x", 7), getcwd=ROOT, fd_path={7: T + "/d"}.get),
            [("os.remove", T + "/d/x")],
        )

    def test_unresolvable_dir_fd_is_unresolved(self):
        self.assertEqual(
            _audit_guard.paths_to_check("os.remove", ("x", 7), getcwd=ROOT, fd_path=lambda fd: None),
            [("os.remove", "<unresolved>")],
        )

    def test_rmtree_with_none_or_missing_dir_fd(self):
        for args in ((T + "/d", None), (T + "/d",)):
            self.assertEqual(
                _audit_guard.paths_to_check("shutil.rmtree", args, getcwd=ROOT),
                [("shutil.rmtree", T + "/d")],
            )

    def test_rename_checks_src_and_dst(self):
        self.assertEqual(
            _audit_guard.paths_to_check("os.rename", (T + "/a", ABSENT + "/b", -1, -1), getcwd=ROOT),
            [("os.rename:src", T + "/a"), ("os.rename:dst", ABSENT + "/b")],
        )

    def test_truncate_by_fd_uses_fd_path(self):
        self.assertEqual(
            _audit_guard.paths_to_check("os.truncate", (5, 0), getcwd=ROOT, fd_path={5: T + "/f"}.get),
            [("os.truncate", T + "/f")],
        )

    def test_open_without_trunc_is_not_checked(self):
        for flags in (os.O_WRONLY | os.O_CREAT | os.O_APPEND, os.O_RDONLY):
            self.assertEqual(
                _audit_guard.paths_to_check("open", (ABSENT + "/x", "w", flags), getcwd=ROOT), []
            )

    def test_open_on_an_existing_dir_is_exempt(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        self.assertEqual(
            _audit_guard.paths_to_check(
                "open", (d, "w+", os.O_RDWR | os.O_CREAT | os.O_TRUNC), getcwd=ROOT
            ),
            [],
        )

    def test_open_under_dev_and_fd_or_none_paths_are_exempt(self):
        for target in ("/dev/null", 3, None):
            self.assertEqual(
                _audit_guard.paths_to_check("open", (target, "w", W), getcwd=ROOT), []
            )

    def test_other_events_are_ignored(self):
        self.assertEqual(_audit_guard.paths_to_check("os.listdir", (T,), getcwd=ROOT), [])


class TestOwnTmp(unittest.TestCase):
    def test_mkdtemp_under_tmp_owns_its_subtree(self):
        own = _audit_guard.OwnTmp(T)
        own.note("tempfile.mkdtemp", (T + "/raiya9a_x",), getcwd=ROOT)
        self.assertTrue(own.covers(T + "/raiya9a_x"))
        self.assertTrue(own.covers(T + "/raiya9a_x/state/raiya.db"))
        self.assertFalse(own.covers(T + "/raiya9a_y"))
        self.assertFalse(own.covers(T))

    def test_mkdtemp_outside_tmp_is_not_owned(self):
        own = _audit_guard.OwnTmp(T)
        own.note("tempfile.mkdtemp", (ABSENT + "/d",), getcwd=ROOT)
        self.assertFalse(own.covers(ABSENT + "/d/x"))

    def test_tmp_root_itself_is_not_owned_even_if_named(self):
        own = _audit_guard.OwnTmp(T)
        own.note("tempfile.mkdtemp", (T,), getcwd=ROOT)
        self.assertFalse(own.covers(T + "/z"))

    def test_mkstemp_owns_only_the_file(self):
        own = _audit_guard.OwnTmp(T)
        own.note("tempfile.mkstemp", (T + "/f.log",), getcwd=ROOT)
        self.assertTrue(own.covers(T + "/f.log"))
        self.assertFalse(own.covers(T + "/f.log2"))
        self.assertFalse(own.covers(T + "/f.log/x"))


class TestRefusedPaths(unittest.TestCase):
    def _own(self):
        own = _audit_guard.OwnTmp(T)
        own.note("tempfile.mkdtemp", (T + "/o",), getcwd=ROOT)
        return own

    def test_inside_is_allowed_and_outside_is_refused(self):
        own = self._own()
        self.assertEqual(
            _audit_guard.refused_paths("os.remove", (T + "/o/x", -1), own, getcwd=ROOT), []
        )
        self.assertEqual(
            _audit_guard.refused_paths("os.remove", (ABSENT + "/x", -1), own, getcwd=ROOT),
            [("os.remove", ABSENT + "/x")],
        )

    def test_rename_from_outside_into_own_is_refused_on_src(self):
        own = self._own()
        self.assertEqual(
            _audit_guard.refused_paths(
                "os.rename", (ABSENT + "/x", T + "/o/x", -1, -1), own, getcwd=ROOT
            ),
            [("os.rename:src", ABSENT + "/x")],
        )

    def test_unresolved_is_refused(self):
        own = self._own()
        self.assertEqual(
            _audit_guard.refused_paths(
                "os.remove", ("x", 9), own, getcwd=ROOT, fd_path=lambda fd: None
            ),
            [("os.remove", "<unresolved>")],
        )


@unittest.skipUnless(os.path.isdir("/proc/self/fd"), "audit guard needs /proc/self/fd")
class TestGuardInThisProcess(unittest.TestCase):
    def setUp(self):
        self.assertFalse(os.path.lexists(ABSENT))
        self._refusals_before = len(_audit_guard.refusals()) if hasattr(_audit_guard, "refusals") else 0

    def tearDown(self):
        if hasattr(_audit_guard, "refusals"):
            self.assertEqual(len(_audit_guard.refusals()), self._refusals_before)

    def _tmp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return d

    def test_guard_is_installed_by_the_package_and_bytecode_is_off(self):
        self.assertTrue(_audit_guard.installed())
        self.assertTrue(sys.dont_write_bytecode)
        self.assertTrue(issubclass(_audit_guard.DeletionOutsideOwnTmp, BaseException))
        self.assertFalse(issubclass(_audit_guard.DeletionOutsideOwnTmp, Exception))

    def test_remove_outside_is_refused(self):
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            os.remove(ABSENT + "/x")
        self.assertEqual(seen, [("os.remove", ABSENT + "/x")])

    def test_refusal_passes_through_except_oserror_and_except_exception(self):
        def swallow_oserror():
            try:
                os.remove(ABSENT + "/x")
            except OSError:
                pass

        def swallow_exception():
            try:
                os.remove(ABSENT + "/x")
            except Exception:
                pass

        for fn in (swallow_oserror, swallow_exception):
            with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
                fn()
            self.assertEqual(len(seen), 1)

    def test_rmtree_event_outside_is_refused(self):
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            sys.audit("shutil.rmtree", ABSENT, None)
        self.assertEqual(seen, [("shutil.rmtree", ABSENT)])

    def test_relative_remove_after_chdir_to_root_is_refused(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir("/")
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            os.remove("nonexistent-raiya-9a-guard")
        self.assertEqual(seen, [("os.remove", ABSENT)])

    def test_dir_fd_remove_outside_is_refused(self):
        fd = os.open("/", os.O_RDONLY)
        self.addCleanup(os.close, fd)
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            os.unlink("nonexistent-raiya-9a-guard", dir_fd=fd)
        self.assertEqual(seen, [("os.remove", ABSENT)])

    def test_rename_into_outside_is_refused_and_the_file_stays(self):
        d = self._tmp()
        f = os.path.join(d, "f")
        with open(f, "w") as fh:
            fh.write("x")
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            os.replace(f, ABSENT + "/x")
        self.assertEqual(seen, [("os.rename:dst", ABSENT + "/x")])
        self.assertTrue(os.path.exists(f))

    def test_open_w_and_truncate_outside_are_refused(self):
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            open(ABSENT + "/x", "w")
        self.assertEqual(seen, [("open:overwrite", ABSENT + "/x")])
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            os.truncate(ABSENT + "/x", 0)
        self.assertEqual(seen, [("os.truncate", ABSENT + "/x")])

    def test_rmdir_outside_is_refused(self):
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            os.rmdir(ABSENT + "/x")
        self.assertEqual(seen, [("os.rmdir", ABSENT + "/x")])

    def test_a_judging_error_fails_closed(self):
        # 引数が足りない事象 (判定の中で IndexError) は、通さずに拒む
        with _audit_guard.expected_refusals() as seen, self.assertRaises(_audit_guard.DeletionOutsideOwnTmp):
            sys.audit("os.remove")
        self.assertEqual(seen, [("os.remove", "<guard-error:IndexError>")])

    def test_cannot_install_without_proc_fd(self):
        self.assertFalse(_audit_guard.can_install(ABSENT))
        self.assertTrue(_audit_guard.can_install())

    # 止まらないことのテスト (実装の無いときも通る)
    def test_remove_inside_own_tmp_is_allowed(self):
        d = self._tmp()
        f = os.path.join(d, "f")
        with open(f, "w") as fh:
            fh.write("x")
        os.remove(f)
        self.assertFalse(os.path.lexists(f))

    def test_dir_fd_remove_inside_own_tmp_is_allowed(self):
        d = self._tmp()
        with open(os.path.join(d, "f"), "w") as fh:
            fh.write("x")
        fd = os.open(d, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        os.unlink("f", dir_fd=fd)
        self.assertFalse(os.path.lexists(os.path.join(d, "f")))

    def test_symlink_to_outside_inside_own_tmp_can_be_removed(self):
        d = self._tmp()
        link = os.path.join(d, "link")
        os.symlink("/", link)
        os.remove(link)
        self.assertFalse(os.path.lexists(link))

    def test_named_temporary_file_and_devnull_are_not_refused(self):
        f = tempfile.NamedTemporaryFile(delete=False)
        f.close()
        os.unlink(f.name)
        self.assertFalse(os.path.lexists(f.name))
        open(os.devnull, "w").close()


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CHILD_HEAD = "import sys; sys.path.insert(0, sys.argv[1]); import tests, os, threading, unittest\n"


@unittest.skipUnless(os.path.isdir("/proc/self/fd"), "audit guard needs /proc/self/fd")
class TestBackstopInAChild(unittest.TestCase):
    """子の Python で拒みを起こし、終わりの検査が実行を落とすかを見る。REPO_ROOT は sys.path に入れるだけ。"""

    def _run(self, code, env=None):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        return subprocess.run(
            [sys.executable, "-c", _CHILD_HEAD + code, REPO_ROOT],
            cwd=d,
            env=dict(os.environ) if env is None else env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_refusal_in_a_thread_fails_the_run(self):
        r = self._run(
            "t = threading.Thread(target=os.remove, args=('/nonexistent-raiya-9a-guard/t',))\n"
            "t.start(); t.join()\n"
        )
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("raiya tests audit guard: refused os.remove /nonexistent-raiya-9a-guard/t", r.stderr)
        self.assertIn("raiya tests audit guard: 1 unexpected refusal(s); failing the run", r.stderr)

    def test_refused_line_is_written_at_refusal_time(self):
        r = self._run(
            "try:\n"
            "    os.remove('/nonexistent-raiya-9a-guard/r')\n"
            "except BaseException:\n"
            "    pass\n"
        )
        lines = [l for l in r.stderr.splitlines() if l == "raiya tests audit guard: refused os.remove /nonexistent-raiya-9a-guard/r"]
        self.assertEqual(len(lines), 1, r.stderr)  # (thread …) の付かない、拒んだ時点の行

    def test_swallowed_refusal_fails_the_run(self):
        r = self._run(
            "try:\n"
            "    os.remove('/nonexistent-raiya-9a-guard/s')\n"
            "except BaseException:\n"
            "    pass\n"
        )
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("1 unexpected refusal(s)", r.stderr)

    def test_refusal_in_tear_down_class_stops_the_run_with_the_refused_line(self):
        r = self._run(
            "class C(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def tearDownClass(cls):\n"
            "        os.remove('/nonexistent-raiya-9a-guard/c')\n"
            "    def test_x(self):\n"
            "        pass\n"
            "unittest.main(argv=['x'])\n"
        )
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("raiya tests audit guard: refused os.remove /nonexistent-raiya-9a-guard/c", r.stderr)

    # 止まらないことのテスト (実装の無いときも通る)
    def test_expected_refusal_does_not_fail_the_run(self):
        r = self._run(
            "from tests import _audit_guard as g\n"
            "with g.expected_refusals():\n"
            "    try:\n"
            "        os.remove('/nonexistent-raiya-9a-guard/e')\n"
            "    except g.DeletionOutsideOwnTmp:\n"
            "        pass\n"
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("refused", r.stderr)
        self.assertNotIn("unexpected refusal", r.stderr)

    def test_child_turns_bytecode_off_without_the_env_var(self):
        pycache = os.path.join(REPO_ROOT, "tests", "__pycache__")

        def snapshot():
            if not os.path.isdir(pycache):
                return None
            return {n: os.stat(os.path.join(pycache, n)).st_mtime_ns for n in os.listdir(pycache)}

        before = snapshot()
        prefix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, prefix, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
        env["PYTHONPYCACHEPREFIX"] = prefix  # 子の pyc の書き先を自作の tmp に移す
        r = self._run("print('dwb=%s' % sys.dont_write_bytecode)\n", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("dwb=True", r.stdout)
        self.assertEqual(snapshot(), before)

    def _run_parallel_probe(self, probe_body, expect_in_stdout):
        # 守る印のファイルは親 (このテスト) が作った dir にある。子は作っていないので、子の guard は消す操作を拒む。
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        mark = os.path.join(d, "must_survive.txt")
        with open(mark, "w") as f:
            f.write("mark")
        probe = os.path.join(d, "test_probe.py")
        with open(probe, "w") as f:
            f.write(probe_body % mark)
        # PYTHONPATH で子が tests の package (guard が立つ) を import できる。-p conftest で repo 直下の conftest.py を子に読ませる。
        env = dict(os.environ, PYTHONPATH=REPO_ROOT, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "-n", "2", "-p", "no:cacheprovider", "-p", "conftest", "-q", probe],
            cwd=d,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(expect_in_stdout, r.stdout, r.stdout + r.stderr)  # -p の import 誤りなどの別の理由で落ちたのではない
        self.assertTrue(os.path.exists(mark), r.stdout + r.stderr)

    @unittest.skipUnless(importlib.util.find_spec("xdist"), "pytest-xdist is not installed")
    def test_parallel_run_fails_on_swallowed_refusal(self):
        self._run_parallel_probe(
            "import os, threading\n"
            "from tests import _audit_guard\n"
            "def test_swallow():\n"
            "    assert _audit_guard.installed()\n"
            "    def run():\n"
            "        try:\n"
            "            os.remove(%r)\n"
            "        except BaseException:\n"
            "            pass\n"
            "    t = threading.Thread(target=run); t.start(); t.join()\n"
            "def test_other():\n"
            "    pass\n",
            "1 error",
        )

    @unittest.skipUnless(importlib.util.find_spec("xdist"), "pytest-xdist is not installed")
    def test_parallel_run_fails_on_refusal_in_setupclass(self):
        self._run_parallel_probe(
            "import os, unittest\n"
            "from tests import _audit_guard\n"
            "class C(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def setUpClass(cls):\n"
            "        assert _audit_guard.installed()\n"
            "        try:\n"
            "            os.remove(%r)\n"
            "        except BaseException:\n"
            "            pass\n"
            "    def test_a(self):\n"
            "        pass\n"
            "    def test_b(self):\n"
            "        pass\n",
            "unexpected refusal(s) since the last report",
        )

    def test_clean_child_exits_zero(self):
        r = self._run("")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
