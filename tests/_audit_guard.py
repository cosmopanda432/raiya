"""テストのプロセスの audit hook (形式検証 9a、設計書 2026-12-03-formal-verification-9a-audit-design.md)。

そのプロセスの `tempfile.mkdtemp` の dir (tmp の真の配下) と `tempfile.mkstemp` のファイルの外を
消す・rename で上書きする・切り詰める操作は、`DeletionOutsideOwnTmp` で拒む。stdlib だけ。
"""

from __future__ import annotations

import atexit
import contextlib
import os
import sys
import tempfile
import threading

GUARDED_EVENTS = frozenset({"os.remove", "os.rmdir", "shutil.rmtree", "os.rename", "os.truncate", "open"})
OWNERSHIP_EVENTS = frozenset({"tempfile.mkdtemp", "tempfile.mkstemp"})
# path -> 出所。項を足すなら出所を人が確かめる (rmtree の ALLOWLIST と同じ作法)。
EXTRA_ALLOWED: "dict[str, str]" = {}
UNRESOLVED = "<unresolved>"


def fd_path(fd):
    try:
        return os.readlink("/proc/self/fd/%d" % fd)
    except OSError:
        return None


def _as_str(path):
    if isinstance(path, bytes):
        return os.fsdecode(path)
    return os.fspath(path)


def _joined(path, dir_fd, getcwd, fd_path):
    """相対なら dir_fd か cwd に繋いだ normpath。解けなければ None。getcwd は相対で dir_fd 無しのときだけ呼ぶ。"""
    p = _as_str(path)
    if not os.path.isabs(p):
        if dir_fd is not None and dir_fd != -1:
            base = fd_path(dir_fd)
            if base is None:
                return None
        else:
            base = getcwd()
        p = os.path.join(base, p)
    return os.path.normpath(p)


def entry_path(path, dir_fd, *, getcwd=os.getcwd, fd_path=fd_path):
    """削除・rename の対象の path。link そのものを指すので、親の dir だけ realpath して最後の名を繋ぐ。"""
    p = _joined(path, dir_fd, getcwd, fd_path)
    if p is None:
        return None
    parent, name = os.path.split(p)
    if not name:
        return p
    return os.path.join(os.path.realpath(parent), name)


def target_path(path, dir_fd, *, getcwd=os.getcwd, fd_path=fd_path):
    """書く・切り詰める対象の path。link の行き先まで辿る。int なら fd の指す先。"""
    if isinstance(path, int):
        p = fd_path(path)
        return None if p is None else os.path.realpath(p)
    p = _joined(path, dir_fd, getcwd, fd_path)
    return None if p is None else os.path.realpath(p)


def _arg(args, i, default):
    return args[i] if len(args) > i else default


def paths_to_check(event, args, *, getcwd=os.getcwd, fd_path=fd_path):
    """event が名指す (役, path) の list。解けない path は UNRESOLVED。"""

    def entry(role, path, dir_fd):
        p = entry_path(path, dir_fd, getcwd=getcwd, fd_path=fd_path)
        return (role, UNRESOLVED if p is None else p)

    if event in ("os.remove", "os.rmdir"):
        return [entry(event, args[0], _arg(args, 1, -1))]
    if event == "shutil.rmtree":
        dir_fd = _arg(args, 1, None)
        return [entry(event, args[0], -1 if dir_fd is None else dir_fd)]
    if event == "os.rename":
        return [
            entry("os.rename:src", args[0], _arg(args, 2, -1)),
            entry("os.rename:dst", args[1], _arg(args, 3, -1)),
        ]
    if event == "os.truncate":
        p = target_path(args[0], -1, getcwd=getcwd, fd_path=fd_path)
        return [("os.truncate", UNRESOLVED if p is None else p)]
    if event == "open":
        target = args[0]
        flags = _arg(args, 2, None)
        if target is None or isinstance(target, int):
            return []
        if not isinstance(flags, int) or not flags & os.O_TRUNC:
            return []
        p = target_path(target, -1, getcwd=getcwd, fd_path=fd_path)
        if p is None:
            return [("open:overwrite", UNRESOLVED)]
        if os.path.isdir(p):
            return []  # NamedTemporaryFile の opener は dir を名指す
        if p == "/dev" or p.startswith("/dev/"):
            return []
        return [("open:overwrite", p)]
    return []


class OwnTmp:
    """このプロセスが作った tmp の dir (配下全部) と tmp のファイル。tmp_root は realpath で渡す。"""

    def __init__(self, tmp_root):
        self._root = tmp_root.rstrip("/") or "/"
        self._dirs = set()
        self._files = set()

    def _under_root(self, p):
        return p.startswith(self._root + "/") if self._root != "/" else (p != "/" and p.startswith("/"))

    def note(self, event, args, *, getcwd=os.getcwd):
        if event == "tempfile.mkdtemp":
            p = target_path(args[0], -1, getcwd=getcwd)
            if p is not None and self._under_root(p):
                self._dirs.add(p)
        elif event == "tempfile.mkstemp":
            p = entry_path(args[0], -1, getcwd=getcwd)
            if p is not None and self._under_root(p):
                self._files.add(p)

    def covers(self, path):
        if path in self._files:
            return True
        p = path
        while True:
            if p in self._dirs or p in EXTRA_ALLOWED:
                return True
            parent = os.path.dirname(p)
            if parent == p:
                return False
            p = parent


def refused_paths(event, args, own, *, getcwd=os.getcwd, fd_path=fd_path):
    return [
        (role, p)
        for role, p in paths_to_check(event, args, getcwd=getcwd, fd_path=fd_path)
        if p == UNRESOLVED or not own.covers(p)
    ]


# --- 立てる・拒む・記録 (T2) と終わりの検査 (T3) ---

BACKSTOP_EXIT_CODE = 1
_PREFIX = "raiya tests audit guard: "


class DeletionOutsideOwnTmp(BaseException):
    """自作の tmp の外を消す・上書きする操作。BaseException なので except OSError・except Exception を抜ける。args = (役, path)。"""


_own = None
_installed = False
_refusals = []  # (役, path, thread の名)
_expect = threading.local()


def can_install(proc_fd_dir="/proc/self/fd"):
    return os.path.isdir(proc_fd_dir)


def installed():
    return _installed


def refusals():
    return list(_refusals)


@contextlib.contextmanager
def expected_refusals():
    """この thread で拒んだ (役, path) を、記録にも stderr にも出さず、yield した list に積む。"""
    seen = []
    previous = getattr(_expect, "seen", None)
    _expect.seen = seen
    try:
        yield seen
    finally:
        _expect.seen = previous


def _emit(line):
    try:
        sys.stderr.write(line + "\n")
    except Exception:
        pass


def _hook(event, args):
    if event in OWNERSHIP_EVENTS:
        try:
            _own.note(event, args)
        except Exception:
            pass
        return
    if event not in GUARDED_EVENTS:
        return
    try:
        bad = refused_paths(event, args, _own)
    except Exception as exc:
        bad = [(event, "<guard-error:%s>" % type(exc).__name__)]
    if not bad:
        return
    role, path = bad[0]
    seen = getattr(_expect, "seen", None)
    if seen is not None:
        seen.append((role, path))
    else:
        _refusals.append((role, path, threading.current_thread().name))
        _emit(_PREFIX + "refused %s %s" % (role, path))
    raise DeletionOutsideOwnTmp(role, path)


def _backstop():
    if not _refusals:
        return
    for role, path, thread_name in list(_refusals):
        _emit(_PREFIX + "refused %s %s (thread %s)" % (role, path, thread_name))
    _emit(_PREFIX + "%d unexpected refusal(s); failing the run" % len(_refusals))
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(BACKSTOP_EXIT_CODE)


def install():
    """audit hook を立てる。2 度目からは何もしない。立っていれば True。"""
    global _own, _installed
    if _installed:
        return True
    if not can_install():
        _emit("raiya tests: audit guard not installed (no /proc/self/fd)")
        return False
    sys.dont_write_bytecode = True
    _own = OwnTmp(os.path.realpath(tempfile.gettempdir()))
    sys.addaudithook(_hook)
    atexit.register(_backstop)
    _installed = True
    return True
