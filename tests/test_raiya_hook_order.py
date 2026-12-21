"""`raiya-hook` の検査の順 (E1 の 6b・形式検証 E2 設計書 2026-11-30-formal-verification-e2-design) を全数で確かめる。

5 verb × 10 bit (G C L V S R F T D K) の組を実入力 (env・ファイル・argv・stdin のバイト列) に起こし、
in-process の `raiya_hook.run` で 1 組 1 回走らせる。期待は `manual/api.md` の段の表 (STAGES) に
「最初に真の段が勝つ」を当てて導く。実装の出力は写さない。
"""
import collections
import io
import itertools
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from raiya import config
from raiya.hooks import raiya_hook

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
API_MD = os.path.join(REPO_ROOT, "manual", "api.md")

VERBS = ("recall", "record", "consolidate", "session_end", "compact", "observe")
BITS = ("G", "C", "L", "V", "S", "R", "F", "T", "D", "K")
BROKEN_CONFIG = "state_dir: [unclosed\n  : :\n"
NEUTRAL_PAYLOAD = {"contract_version": 1, "session_id": "s1"}
BASE_PAYLOAD = {
    "recall": {"contract_version": 1, "session_id": "s1", "cwd": None, "prompt": "hello there"},
    "record": {"contract_version": 1, "session_id": "s1", "cwd": None, "user_text": "hello there",
               "assistant_text": "answer"},
    "consolidate": {"contract_version": 1, "session_id": "s1"},
    "session_end": {"contract_version": 1, "session_id": "s1"},
    "compact": {"contract_version": 1, "session_id": "s1", "cwd": None, "window_ledger_ids": [],
                "prompt": "hello there"},
    "observe": {"contract_version": 1, "session_id": "s1", "cwd": "/work",
                "observations": [{"tool": "bash", "command": "pytest tests/test_parse.py",
                                  "output": "1 failed: test_parse - KeyError: 'x'", "is_error": True}],
                "proposals": [{"kind": "試行", "content": "pytest tests/test_parse.py → KeyError: 'x'",
                               "conditions": ["test_parse", "pytest"],
                               "evidence": [{"span": "pytest tests/test_parse.py"}, {"span": "KeyError: 'x'"}]}]},
}

Stage = collections.namedtuple("Stage", "key label exit outcome field")
# 出所は manual/api.md:22-26 と raiya_hook.py の docstring (6-16 行)。コードの分岐から写さない。
STAGES = (
    Stage("G", "再帰ガード", 0, "skip:guard", None),
    Stage("C", "設定ファイル", 0, "skip:state_dir_lost", None),
    Stage("L", "旧 JSON 版の state", 0, "skip:legacy_state", None),
    Stage("V", "verb", 2, "refused:verb", None),
    Stage("S", "stdin", 2, "refused:stdin", None),
    Stage("R", "版", 2, "refused:version", "contract_version"),
    Stage("F", "未知の欄", 2, "refused:field", "zzz"),
    Stage("T", "型", 2, "refused:type", "session_id"),
)
NO_STDIN_KEYS = ("G", "C", "L", "V")  # stdin を読む前に止まる段

Observation = collections.namedtuple("Observation", "verb bits code stdout stdin_read before after hooks_log")


def vectors():
    return [(verb, bits) for verb in VERBS for bits in itertools.product((0, 1), repeat=len(BITS))]


def _b(bits, key):
    return bits[BITS.index(key)]


def excluded_reason(bits):
    if _b(bits, "L") and not _b(bits, "D"):
        return "L_without_D"  # 旧 state のファイルは dir の中にしか置けない
    if _b(bits, "C") and not _b(bits, "K"):
        return "C_without_K"  # state_dir が失われるのは設定ファイルが不正なときだけ
    return None


def effective(verb, bits):
    bits = list(bits)
    if _b(bits, "S"):  # stdin が object でなければ版・欄・型は無い
        for key in ("R", "F", "T"):
            bits[BITS.index(key)] = 0
    if _b(bits, "V"):  # verb が無ければ ALLOWED_FIELDS も無い。verb の軸も 1 つに畳む
        for key in ("F", "T"):
            bits[BITS.index(key)] = 0
        verb = "bogus"
    return verb, tuple(bits)


def expected(bits, order=STAGES):
    for stage in order:
        if _b(bits, stage.key):
            return stage
    return None


def realize(root, verb, bits, fail_llm):
    state = os.path.join(root, "state")
    if _b(bits, "D"):
        os.makedirs(state)
    if _b(bits, "L"):
        with open(os.path.join(state, "alaya.json"), "w", encoding="utf-8") as f:
            f.write("{}")
    env = {"RAIYA_BACKEND": "command", "RAIYA_LLM_CMD": fail_llm, "RAIYA_CONFIG": ""}
    if _b(bits, "K"):
        cfg_path = os.path.join(root, "config.yaml")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(BROKEN_CONFIG)
        env["RAIYA_CONFIG"] = cfg_path
    if _b(bits, "G"):
        env["RAIYA_HOOK_ACTIVE"] = "1"
    if not _b(bits, "C"):
        env["RAIYA_STATE_DIR"] = state
    if _b(bits, "V"):
        argv = ["bogus"]
        payload = dict(NEUTRAL_PAYLOAD)
    else:
        argv = [verb]
        payload = dict(BASE_PAYLOAD[verb])
    if _b(bits, "S"):
        return argv, b"not json", env
    if _b(bits, "R"):
        payload["contract_version"] = 2
    if _b(bits, "F"):
        payload["zzz"] = 1
    if _b(bits, "T"):
        payload["session_id"] = 3
    return argv, json.dumps(payload).encode("utf-8"), env


def tree(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        for name in dirnames:
            out[os.path.normpath(os.path.join(rel_dir, name))] = ("d",)
        for name in filenames:
            path = os.path.join(dirpath, name)
            key = os.path.normpath(os.path.join(rel_dir, name))
            if name == "hooks.log":
                with open(path, encoding="utf-8", errors="replace") as f:
                    out[key] = ("f", len(f.read().splitlines()))
            else:
                out[key] = ("f", os.path.getsize(path))
    return out


class _Stdin:
    def __init__(self, data):
        self.buffer = io.BytesIO(data)


def observe(root, argv, stdin, env):
    cwd = os.getcwd()
    stdin_obj = _Stdin(stdin)
    out = io.StringIO()
    with mock.patch.dict(os.environ):
        for key in [k for k in os.environ if k.startswith("RAIYA_")]:
            del os.environ[key]
        os.environ.update(env)
        config._reset()
        os.chdir(root)
        try:
            with mock.patch.object(sys, "stdin", stdin_obj), mock.patch.object(sys, "stdout", out), \
                    mock.patch.object(sys, "stderr", io.StringIO()):
                code = raiya_hook.run(argv)
        finally:
            os.chdir(cwd)
            config._reset()
    return code, out.getvalue(), stdin_obj.buffer.tell() > 0


def mismatches(rows, order):
    bad = []
    for row in rows:
        exp = expected(row.bits, order)
        d = _b(row.bits, "D")

        def miss(reason):
            bad.append((row.verb, row.bits, reason))

        try:
            outs = [json.loads(line) for line in row.stdout]
        except ValueError:
            miss("stdout is not JSON lines")
            continue
        if exp is None:
            if row.code != 0:
                miss("exit {} != 0".format(row.code))
            if [o.get("outcome") for o in outs] != ["ok"] or any(o.get("contract_version") != 1 for o in outs):
                miss("stdout {}".format(outs))
            if not row.stdin_read:
                miss("stdin not read")
            if "state/raiya.db" not in row.after:
                miss("no raiya.db")
            if any("refused:" in line for line in row.hooks_log):
                miss("refusal line in hooks.log")
            continue
        want = {"contract_version": 1, "outcome": exp.outcome}
        if exp.exit == 2:
            want["field"] = exp.field
        if row.code != exp.exit:
            miss("exit {} != {} ({})".format(row.code, exp.exit, exp.key))
        if outs != [want]:
            miss("stdout {} != {} ({})".format(outs, want, exp.key))
        if row.stdin_read != (exp.key not in NO_STDIN_KEYS):
            miss("stdin_read {} ({})".format(row.stdin_read, exp.key))
        want_after = dict(row.before)
        if exp.exit == 2 and d:
            old = row.before.get("state/hooks.log", ("f", 0))[1]
            want_after["state/hooks.log"] = ("f", old + 1)
            if not row.hooks_log or exp.outcome not in row.hooks_log[-1]:
                miss("hooks.log last line {}".format(row.hooks_log[-1:]))
        if row.after != want_after:
            miss("tree changed: {}".format(sorted(set(row.after.items()) ^ set(want_after.items()))))
    return bad


class TestRaiyaHookCheckOrder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env_before = {k: v for k, v in os.environ.items() if k.startswith("RAIYA_")}
        cls.cwd_before = os.getcwd()
        cls.base = os.path.realpath(tempfile.mkdtemp())
        try:
            cls.rows = []
            fail_llm = os.path.join(cls.base, "fail_llm.sh")
            with open(fail_llm, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\ncat > /dev/null\nexit 1\n")
            os.chmod(fail_llm, 0o755)
            distinct = collections.OrderedDict()
            for verb, bits in vectors():
                if excluded_reason(bits) is None:
                    distinct.setdefault(effective(verb, bits), None)
            for verb, bits in distinct:
                root = tempfile.mkdtemp(dir=cls.base)
                argv, stdin, env = realize(root, verb, bits, fail_llm)
                before = tree(root)
                code, out, stdin_read = observe(root, argv, stdin, env)
                after = tree(root)
                log_path = os.path.join(root, "state", "hooks.log")
                lines = []
                if os.path.isfile(log_path):
                    with open(log_path, encoding="utf-8", errors="replace") as f:
                        lines = f.read().splitlines()
                cls.rows.append(Observation(verb, bits, code, out.splitlines(), stdin_read, before, after, lines))
        except BaseException:
            # setUpClass が例外で終わると tearDownClass は呼ばれないので、自分で作った cls.base だけをここで消す。
            shutil.rmtree(cls.base, ignore_errors=True)
            raise

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)

    def test_stage_labels_follow_manual_api_order(self):
        with open(API_MD, encoding="utf-8") as f:
            text = f.read()
        start = text.index("検査の順は")
        end = text.index("で、前の段で止まった", start)
        segment = text[start:end]
        pos = -1
        positions = []
        for stage in STAGES:
            found = segment.find(stage.label, pos + 1)
            if found < 0:
                self.fail("label {!r} not found after position {} in the check-order sentence of manual/api.md".format(
                    stage.label, pos))
            pos = found
            positions.append(pos)

    def test_vector_counts(self):
        vs = vectors()
        self.assertEqual(len(vs), 6144)
        reasons = collections.Counter(excluded_reason(bits) for _, bits in vs)
        self.assertEqual(reasons["L_without_D"], 1536)
        self.assertEqual(reasons["C_without_K"], 1152)
        valid = [(v, b) for v, b in vs if excluded_reason(b) is None]
        self.assertEqual(len(vs) - reasons["L_without_D"] - reasons["C_without_K"], 3456)
        self.assertEqual(len(valid), 3456)
        self.assertEqual(len({effective(v, b) for v, b in valid}), 1026)
        self.assertEqual(len(self.rows), 1026)

    def test_undefined_bits_never_change_the_expectation(self):
        for verb, bits in vectors():
            if excluded_reason(bits) is not None:
                continue
            self.assertEqual(expected(bits), expected(effective(verb, bits)[1]), msg=(verb, bits))

    def test_every_row_matches_first_true_stage(self):
        bad = mismatches(self.rows, STAGES)
        self.assertEqual(bad, [], msg=bad[:20])

    def test_swapped_adjacent_stages_are_detected(self):
        for i in range(len(STAGES) - 1):
            order = list(STAGES)
            order[i], order[i + 1] = order[i + 1], order[i]
            found = mismatches(self.rows, tuple(order))
            pair = (STAGES[i].key, STAGES[i + 1].key)
            if pair == ("S", "R"):
                # S=1 のとき R は未定義 (object が無い) なので、2 つが同時に立つ組は無い。順は定義上の依存で、表では示せない。
                self.assertEqual(len(found), 0, msg=pair)
            else:
                self.assertGreaterEqual(len(found), 1, msg=pair)

    def test_env_and_cwd_are_restored_after_the_table(self):
        self.assertEqual({k: v for k, v in os.environ.items() if k.startswith("RAIYA_")}, self.env_before)
        self.assertEqual(os.getcwd(), self.cwd_before)


if __name__ == "__main__":
    unittest.main()
