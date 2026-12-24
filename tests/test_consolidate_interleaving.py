"""形式検証 E3: consolidate の 2 つの区間と他の書き手の交互 (E1 3d) を、有界の全数で確かめる。

設計書: 2026-11-30-formal-verification-e3-design.md。期待の出所は 2 つ。
  1. 仕様の文から書いた抽象モデル (`model_run`)。engine を import せず、engine の条件式を写さない。
  2. DB から直に数えた述語 (どの往復も 0 回か 1 回だけ熏習され、熏習済みの集合はちょうど 1..カーソル)。
"""
import fcntl
import itertools
import json
import math
import os
import re
import shutil
import tempfile
import threading
import unittest
from collections import Counter, namedtuple
from unittest import mock

import raiya.engine as engine_module
from raiya import alaya  # noqa: E402
from raiya.engine import MemoryEngine
from raiya.sansho import Turn
from tests import _state_fixture as sf

PROPOSAL_JSON = (
    '[{"content":"x","conditions":["x"],"kind":"性向","polarity":"無記",'
    '"evidence":[{"source":"user","span":"u"}]}]'
)
# X 組の consolidate の偽の応答 (設計書 §11.4)。content・縁が種子 G と同じで、span は往復 1 の user 本文そのもの = G へ reinforce される。
PROPOSAL_G_JSON = (
    '[{"content":"紅茶が好き","conditions":["紅茶"],"kind":"所在","polarity":"善","action":"reinforce","target_id":1,'
    '"evidence":[{"source":"user","span":"紅茶をよく飲みます p/"}]}]'
)
UNPARSEABLE = '[{"content": "x", "evidence": [{"span": "'
WINDOW_HEADING = re.compile(r"^--- 往復 (\d+) \(project: ", re.M)

# 設計書 §4 の 4 欄に `windows` (書き手ごとに 1 刻みめで持った窓。プロンプトの窓との突き合わせ用) を足した。
ModelTrace = namedtuple("ModelTrace", "states labels committed drained windows")
EngineTrace = namedtuple(
    "EngineTrace",
    "states labels committed prompts drained errors effects lock_failures llm_calls alive drain_ok ids final",
)


def schedules(n_consolidate, n_record, n_other=0, fold_symmetry=True):
    """名前 C1..Cn (各 2 回)・R (n_record 回)・X (n_other 回) の多重集合の順列 (重複なし・sorted)。
    fold_symmetry なら C の最初の出現が C1 < C2 < ... の順のものだけ (C どうしは同じ働きなので畳める)。"""
    counts = {"C%d" % i: 2 for i in range(1, n_consolidate + 1)}
    if n_record:
        counts["R"] = n_record
    if n_other:
        counts["X"] = n_other
    total = sum(counts.values())
    found = []

    def place(prefix, left):
        if len(prefix) == total:
            found.append(tuple(prefix))
            return
        for name in sorted(left):
            if left[name]:
                left[name] -= 1
                prefix.append(name)
                place(prefix, left)
                prefix.pop()
                left[name] += 1

    place([], dict(counts))
    if fold_symmetry:
        def in_order(sched):
            firsts = []
            for name in sched:
                if name.startswith("C") and name not in firsts:
                    firsts.append(name)
            return firsts == sorted(firsts)

        found = [s for s in found if in_order(s)]
    return sorted(found)


def model_run(n0, limit, schedule, outcomes, rule="spec"):
    """抽象モデル (設計書 §3.2)。仕様の文 (consolidated-memory-design §7 / echo-reinforce-design の 重なった往復を
    二度熏習しない) から書いた規則で、engine を使わない。状態は (N, c, 書き手ごとに持っている窓)。
      R: N += 1。 X: 台帳とカーソルには触れない。
      C の 1 刻みめ: c == N なら札 empty で終わる。そうでなければ窓 = (c+1 .. min(N, c+limit)) を持つ。
      C の 2 刻みめ (窓を持つとき): 応答 U -> unparseable / E -> raised (どちらも状態を変えない)。
        c >= 窓の末尾 -> already_consolidated。c >= 窓の先頭 -> partial_overlap。それ以外 -> 札 None、窓を熏習して c = 窓の末尾。
      窓を持たない (empty で終わった) 書き手の 2 刻みめは何もしない。
      抜けきり: c < N の間、窓 (c+1 .. min(N, c+limit)) を熏習して c を進める。
    `rule` は T1 の変種のためだけ: no_partial (partial を外す) / mark_last (c = N にする) / window_from_c (窓を c から始める)。
    """
    n = n0
    c = 0
    held = {}
    states = []
    labels = {}
    committed = []
    windows = {}
    for idx, name in enumerate(schedule):
        if name == "R":
            n += 1
        elif name != "X":
            if name not in held:
                if c == n:
                    labels[name] = "empty"
                    held[name] = None
                    windows[name] = None
                else:
                    held[name] = (c + 1, min(n, c + limit))
                    windows[name] = tuple(range(c + 1, min(n, c + limit) + 1))
            else:
                w = held[name]
                if w is not None:
                    held[name] = None
                    out = outcomes[name]
                    if out == "U":
                        labels[name] = "unparseable"
                    elif out == "E":
                        labels[name] = "raised"
                    elif c >= w[1]:
                        labels[name] = "already_consolidated"
                    elif c >= w[0] and rule != "no_partial":
                        labels[name] = "partial_overlap"
                    else:
                        labels[name] = None
                        first = w[0]
                        if rule == "window_from_c" and c >= 1:
                            first = c
                        committed.append((idx, tuple(range(first, w[1] + 1))))
                        c = n if rule == "mark_last" else w[1]
        states.append((n, c))
    drained = []
    while c < n:
        end = min(n, c + limit)
        drained.append(tuple(range(c + 1, end + 1)))
        c = end
    return ModelTrace(states, labels, committed, drained, windows)


def model_violations(trace, n0):
    """P2 (カーソルは減らず最後の id を超えない)・P3 (熏習した窓をつないだ列 = [1..c]。重なり無し・欠け無し)・
    P4 (抜けきりの後、熏習した列 = [1..N])。"""
    out = []
    prev_c = 0
    done = []
    ci = 0
    for step, (n, c) in enumerate(trace.states):
        while ci < len(trace.committed) and trace.committed[ci][0] <= step:
            done.extend(trace.committed[ci][1])
            ci += 1
        if c < prev_c:
            out.append("P2: カーソルが減った (step %d: %d -> %d)" % (step, prev_c, c))
        if c > n:
            out.append("P2: カーソルが最後の id を超えた (step %d: c=%d N=%d)" % (step, c, n))
        if done != list(range(1, c + 1)):
            out.append("P3: step %d で熏習した列 %r が [1..%d] でない" % (step, done, c))
        prev_c = c
    last_n = trace.states[-1][0] if trace.states else n0
    flat = done + [i for w in trace.drained for i in w]
    if flat != list(range(1, last_n + 1)):
        out.append("P4: 抜けきりの後の熏習した列 %r が [1..%d] でない" % (flat, last_n))
    return out


class _FakeLlmError(Exception):
    """応答 E (偽の LLM が出す例外)。"""


BATON_TIMEOUT = 5  # 秒。過ぎたら hang でなく失敗にする。


def _lock_is_free(state_dir):
    """`.lock` を別の fd で非ブロックに取れるか (flock は open file description ごとなので、同じプロセスでもぶつかる)。"""
    fh = open(os.path.join(state_dir, ".lock"), "a+")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return True
    finally:
        fh.close()


def _observe(state_dir):
    """DB を mode=ro で直に読む: (次の id, カーソル, 台帳の id の列, 台帳の往復を熏習した imprint_log の行の ledger_ids の列)。"""
    with sf.ro(state_dir) as conn:
        def meta(key, default):
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

        next_id = meta("ledger.next_id", 1)
        upto = meta("ledger.consolidated_upto", 0)
        ids = [r[0] for r in conn.execute("SELECT id FROM ledger ORDER BY seq")]
        rows = []
        for (body,) in conn.execute("SELECT body FROM imprint_log ORDER BY seq"):
            turn = json.loads(body).get("turn", {})
            if "ledger_ids" in turn:
                rows.append(tuple(turn["ledger_ids"]))
    return next_id, upto, ids, rows


def _effects(state_dir):
    """X の効果の述語 (P7) の観測: 生・種子の id と観測欄・alaya.next_id・manas_log の行数・session_lives。"""
    with sf.ro(state_dir) as conn:
        def meta(key):
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else None

        seeds = []
        bodies = [json.loads(body) for (body,) in conn.execute("SELECT body FROM seeds ORDER BY pos")]
        # 「紅茶が好き」の種子ごとの evidences の (span, ledger_id, life) の列 (P7')。名指しの強化は組になるので、組は 1 つに数える
        g_evidences = [[(e.get("span"), e.get("ledger_id"), e.get("life"))
                        for e in seed.get("evidences", []) if isinstance(e, dict)]
                       for seed in alaya.current_seeds(bodies) if seed.get("content") == "紅茶が好き"]
        for seed in bodies:
            seeds.append((seed.get("id"), seed.get("content"), seed.get("fire_count", 0),
                          seed.get("last_fired"), seed.get("miss_streak", 0)))
        manas_rows = conn.execute("SELECT COUNT(*) FROM manas_log").fetchone()[0]
        sessions = [r[0] for r in conn.execute("SELECT session_id FROM session_lives ORDER BY session_id")] \
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='session_lives'").fetchone() else []
        return {"life": meta("alaya.life"), "next_id": meta("alaya.next_id"), "seeds": seeds,
                "manas_rows": manas_rows, "sessions": sessions, "g_evidences": g_evidences}


class _Actor:
    """consolidate を 1 つの thread で走らせ、偽の call_llm の中で止める書き手 (C1.. の 1 人)。"""

    def __init__(self, name, engine, outcome):
        self.name = name
        self.engine = engine
        self.outcome = outcome
        self.signal = threading.Event()   # 止まった (parked) か終わった (done) のとき立つ
        self.go = threading.Event()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._main, name="e3-" + name, daemon=True)
        self.started = False
        self.result = None
        self.exc = None
        self.prompt_ids = None
        self.called = 0

    def _main(self):
        try:
            self.result = self.engine.consolidate()
        except BaseException as e:  # noqa: BLE001 -- 例外は並びの終わりに照合する
            self.exc = e
        finally:
            self.done.set()
            self.signal.set()

    def start(self):
        self.started = True
        self.thread.start()


_OTHER_PROPOSAL = {
    "content": "紅茶が好き", "conditions": ["紅茶"], "polarity": "善", "kind": "所在", "action": "reinforce", "target_id": 1,
    "evidence": {"source": "user", "span": "紅茶を毎朝いれます p/"},
}
_OTHER_WRITERS = {
    "imprint": lambda e: e.imprint(Turn(user_text="紅茶を毎朝いれます p/", assistant_text=""), [dict(_OTHER_PROPOSAL)]),
    "recall": lambda e: e.recall("紅茶の話"),
    "begin_new_life": lambda e: e.begin_new_life(),
    "begin_life_for_session": lambda e: e.begin_life_for_session("sX"),
}
_SEED_G = {
    "content": "紅茶が好き", "conditions": ["紅茶"], "polarity": "善", "kind": "所在",
    "evidence": {"source": "user", "span": "紅茶が好きです p/"},
}


FIRST_TEXT_G = "紅茶をよく飲みます p/"  # X 組の往復 1 の本文 (P_G の span はこれにだけ接地する)


def _make_base(parent, n0, with_seed=False, first_text=None):
    """n0 行の台帳を持つ初めの DB を 1 つ作り、その `raiya.db` の path を返す。with_seed なら種子 G (紅茶が好き) も植える。"""
    d = tempfile.mkdtemp(dir=parent)
    eng = MemoryEngine(state_dir=d, new_life=False)
    for i in range(1, n0 + 1):
        eng.record_turn(first_text if (i == 1 and first_text is not None) else "u%d" % i, "a")
    if with_seed:
        eng.imprint(Turn(user_text="紅茶が好きです p/", assistant_text=""), [dict(_SEED_G)])
    return os.path.join(d, "raiya.db")


class _Run:
    """1 並びぶんの実行。偽の call_llm・書き手の thread・観測を持つ。"""

    def __init__(self, state_dir, outcomes, proposal_json=PROPOSAL_JSON):
        self.state_dir = state_dir
        self.outcomes = outcomes
        self.proposal_json = proposal_json
        self.by_thread = {}
        self.lock_failures = []
        self.main_calls = 0

    def fake(self, prompt, *args, **kwargs):
        actor = self.by_thread.get(threading.current_thread())
        if actor is None:  # 主 thread (抜けきり): すぐに提案を返す
            self.main_calls += 1
            if not _lock_is_free(self.state_dir):
                self.lock_failures.append("D")
                raise AssertionError("call_llm が lock の中で呼ばれた (D)")
            return self.proposal_json
        actor.called += 1
        actor.prompt_ids = [int(i) for i in WINDOW_HEADING.findall(prompt)]
        if not _lock_is_free(self.state_dir):
            self.lock_failures.append(actor.name)
            raise AssertionError("call_llm が lock の中で呼ばれた (%s)" % actor.name)
        actor.signal.set()  # parked
        if not actor.go.wait(BATON_TIMEOUT):
            raise RuntimeError("baton timeout")
        if actor.outcome == "E":
            raise _FakeLlmError("E")
        return UNPARSEABLE if actor.outcome == "U" else self.proposal_json

    def execute(self, schedule, other, limit):
        sd = self.state_dir
        errors = []
        engines = {n: MemoryEngine(state_dir=sd, new_life=False) for n in set(schedule) | {"D"}}
        actors = {}
        for n in sorted(set(schedule)):
            if n.startswith("C"):
                actors[n] = _Actor(n, engines[n], self.outcomes[n])
                self.by_thread[actors[n].thread] = actors[n]
        states, committed, drained = [], [], []
        effects = {"s1": []}
        seen = len(_observe(sd)[3])
        record_n = 0
        aborted = False
        drain_ok = False
        _, _, ids, _ = _observe(sd)
        final = None
        try:
            started = set()
            for step, name in enumerate(schedule):
                if name.startswith("C"):
                    actor = actors[name]
                    if name not in started:
                        started.add(name)
                        before = sf.table_digest(sd) if other is not None else None
                        actor.signal.clear()
                        actor.start()
                        if not actor.signal.wait(BATON_TIMEOUT):
                            errors.append("timeout: %s の 1 刻みめ (step %d)" % (name, step))
                            aborted = True
                            break
                        actor.signal.clear()
                        if other is not None:
                            effects["s1"].append(before == sf.table_digest(sd))
                    elif not actor.done.is_set():
                        actor.go.set()
                        if not actor.signal.wait(BATON_TIMEOUT):
                            errors.append("timeout: %s の 2 刻みめ (step %d)" % (name, step))
                            aborted = True
                            break
                        actor.signal.clear()
                else:
                    if not _lock_is_free(sd):
                        errors.append("lock: 止めてある書き手が lock を持っている (step %d, %s)" % (step, name))
                        aborted = True
                        break
                    if name == "R":
                        record_n += 1
                        engines["R"].record_turn("r%d" % record_n, "a")
                    else:
                        if "before" not in effects:
                            effects["before"] = _effects(sd)
                        _OTHER_WRITERS[other](engines["X"])
                        effects["after"] = _effects(sd)
                if name == "C1" and schedule[:step + 1].count("C1") == 2:
                    effects["c1_life"] = _effects(sd)["life"]  # C1 の 2 つめの区間の刻みの直後に DB から読んだ life
                next_id, upto, ids, rows = _observe(sd)
                states.append((next_id - 1, upto))
                committed.extend((step, r) for r in rows[seen:])
                seen = len(rows)
            if not aborted:
                limit_calls = int(math.ceil(max(len(ids), 1) / float(limit))) + 2
                for _ in range(limit_calls):
                    try:
                        res = engines["D"].consolidate()
                    except BaseException as e:  # noqa: BLE001
                        errors.append("drain: %s" % type(e).__name__)
                        break
                    if res["skipped"] == "empty":
                        drain_ok = True
                        break
                    _, _, ids, rows = _observe(sd)
                    drained.extend(r for r in rows[seen:])
                    seen = len(rows)
        finally:
            for actor in actors.values():
                actor.go.set()
            alive = []
            for actor in actors.values():
                if actor.started:
                    actor.thread.join(BATON_TIMEOUT)
                    if actor.thread.is_alive():
                        alive.append(actor.name)
        next_id, upto, ids, _ = _observe(sd)
        final = (next_id - 1, upto)  # 抜けきりの後 (DB から直に)
        labels = {}
        prompts = {}
        calls = self.main_calls
        for name, actor in actors.items():
            calls += actor.called
            prompts[name] = tuple(actor.prompt_ids) if actor.prompt_ids is not None else None
            if isinstance(actor.exc, _FakeLlmError):
                labels[name] = "raised"
            elif actor.exc is not None:
                errors.append("%s: %s: %s" % (name, type(actor.exc).__name__, actor.exc))
            elif actor.result is not None:
                labels[name] = actor.result["skipped"]
        effects["final"] = _effects(sd)
        return EngineTrace(states, labels, committed, prompts, drained, errors, effects,
                           list(self.lock_failures), calls, alive, drain_ok, list(ids), final)


def run_engine(base_db, parent, limit, schedule, outcomes, other=None, proposal_json=PROPOSAL_JSON):
    """実物の `MemoryEngine` を 1 並び走らせる (設計書 §3.3)。偽の call_llm の中のバトンで consolidate を区間の境で止める。"""
    sd = tempfile.mkdtemp(dir=parent)
    try:
        shutil.copy(base_db, os.path.join(sd, "raiya.db"))
        run = _Run(sd, outcomes, proposal_json)
        with mock.patch.dict(os.environ, {"RAIYA_BACKEND": "command"}), \
                mock.patch.object(engine_module, "CONSOLIDATE_WINDOW_MAX", limit), \
                mock.patch("raiya.backend.call_llm", side_effect=run.fake):
            os.environ.pop("RAIYA_LLM_CMD", None)
            return run.execute(schedule, other, limit)
    finally:
        shutil.rmtree(sd, ignore_errors=True)


def _baton_broke(engine):
    """バトンの待ち切れ・lock の持ち越し。続けると並びごとに 5 秒以上待つので、setUpClass は最初の 1 件で止める (hang でなく失敗で終わる)。"""
    return [e for e in engine.errors if e.startswith(("timeout:", "lock:"))]


def mismatches(model, engine):
    """実物の 1 並びを抽象モデルと照らす (P1〜P6・P9)。外れの文のリスト。"""
    out = []
    if engine.errors:
        out.append("書き手の例外・待ち切れ: %r" % (engine.errors,))
    if engine.alive:
        out.append("終わらなかった thread: %r" % (engine.alive,))
    if engine.lock_failures:
        out.append("P9: call_llm が lock の中で呼ばれた: %r" % (engine.lock_failures,))
    if engine.states != model.states:
        at = next((i for i, (a, b) in enumerate(zip(engine.states, model.states)) if a != b),
                  min(len(engine.states), len(model.states)))
        out.append("P1/P2 刻み %d の (N, c): 実物 %r / モデル %r" % (
            at, engine.states[at:at + 1], model.states[at:at + 1]))
    last_n = engine.states[-1][0] if engine.states else None
    if last_n is not None and engine.ids != list(range(1, last_n + 1)):
        out.append("P1: 台帳の id が 1..%d でない: %r" % (last_n, engine.ids))
    if engine.labels != model.labels:
        out.append("P5 札: 実物 %r / モデル %r" % (engine.labels, model.labels))
    if engine.committed != model.committed:
        out.append("P3 熏習した窓: 実物 %r / モデル %r" % (engine.committed, model.committed))
    if engine.drained != model.drained:
        out.append("P4 抜けきりの窓: 実物 %r / モデル %r" % (engine.drained, model.drained))
    if not engine.drain_ok:
        out.append("P4: 抜けきりが empty に着かなかった")
    for name, window in model.windows.items():
        got = engine.prompts.get(name)
        if window is None:
            if got is not None:
                out.append("%s: 窓が無いのに LLM を呼んだ: %r" % (name, got))
        elif not got:
            out.append("%s: プロンプトから窓が 1 つも取れなかった (見出しの形) / LLM が呼ばれなかった" % name)
        elif got != window:
            out.append("%s: プロンプトの窓 %r / モデルの窓 %r" % (name, got, window))
    return out


WIDE_OUTCOMES = ("P", "U", "E")


class TestSpecModel(unittest.TestCase):
    def test_schedule_counts(self):
        self.assertEqual(len(schedules(2, 2)), 45)
        self.assertEqual(len(schedules(2, 2, fold_symmetry=False)), 90)
        self.assertEqual(len(schedules(2, 1, fold_symmetry=False)), 30)
        self.assertEqual(len(schedules(1, 1, 1)), 12)
        self.assertEqual(len(schedules(3, 3)), 1260)

    def test_model_keeps_exactly_once_on_the_wide_bound(self):
        labels = Counter()
        runs = 0
        bad = []
        scheds = schedules(3, 3)
        for n0, limit in itertools.product((0, 1, 2, 3), (1, 2, 10)):
            for outs in itertools.product(WIDE_OUTCOMES, repeat=3):
                outcomes = {"C1": outs[0], "C2": outs[1], "C3": outs[2]}
                for sched in scheds:
                    trace = model_run(n0, limit, sched, outcomes)
                    runs += 1
                    labels.update(trace.labels.values())
                    v = model_violations(trace, n0)
                    if v and len(bad) < 5:
                        bad.append((n0, limit, sched, outcomes, v))
        self.assertEqual(bad, [])
        self.assertEqual(runs, 408240)
        self.assertEqual(dict(labels), {
            None: 292251, "already_consolidated": 63068, "empty": 141171,
            "unparseable": 361183, "raised": 361183, "partial_overlap": 5864,
        })

    def test_core_label_counts(self):
        labels = Counter()
        for n0, limit in itertools.product((0, 1, 2), (2, 10)):
            for sched in schedules(2, 2):
                trace = model_run(n0, limit, sched, {"C1": "P", "C2": "P"})
                labels.update(trace.labels.values())
        self.assertEqual(dict(labels), {
            None: 284, "already_consolidated": 124, "empty": 116, "partial_overlap": 16,
        })

    def test_broken_rules_are_caught_by_the_model_predicates(self):
        scheds = schedules(3, 3)
        for rule in ("no_partial", "mark_last", "window_from_c"):
            found = 0
            for n0, limit in itertools.product((0, 1, 2, 3), (1, 2, 10)):
                for sched in scheds:
                    trace = model_run(n0, limit, sched, {"C1": "P", "C2": "P", "C3": "P"}, rule=rule)
                    if model_violations(trace, n0):
                        found += 1
            self.assertGreater(found, 0, rule)


CORE_LABELS = {None: 284, "already_consolidated": 124, "empty": 116, "partial_overlap": 16}


class _EngineCase(unittest.TestCase):
    """実物の組に共通の隔離 (設計書 §3.5)。tmp は mkdtemp の戻り値だけを消す。cwd は変えない。"""

    @classmethod
    def _prepare(cls):
        # 安全網: patch が外れても backend は BackendError で止まり、外へ呼びに出ない (RAIYA_LLM_CMD を消す)。
        cls._env = mock.patch.dict(os.environ, {"RAIYA_BACKEND": "command"})
        cls._env.start()
        os.environ.pop("RAIYA_LLM_CMD", None)
        cls.base = os.path.realpath(tempfile.mkdtemp())

    @classmethod
    def tearDownClass(cls):
        cls._release()

    @classmethod
    def _release(cls):
        if getattr(cls, "_env", None) is not None:
            cls._env.stop()
            cls._env = None
        if getattr(cls, "base", None):
            shutil.rmtree(cls.base, ignore_errors=True)


class TestEngineMatchesModel(_EngineCase):
    @classmethod
    def setUpClass(cls):
        cls._env = None
        try:
            cls._prepare()
            cls.bases = {n0: _make_base(cls.base, n0) for n0 in (0, 1, 2)}
            cls.rows = []
            for n0, limit in itertools.product((0, 1, 2), (2, 10)):
                for sched in schedules(2, 2):
                    outcomes = {"C1": "P", "C2": "P"}
                    model = model_run(n0, limit, sched, outcomes)
                    engine = run_engine(cls.bases[n0], cls.base, limit, sched, outcomes)
                    if _baton_broke(engine):
                        raise RuntimeError("バトンが壊れた: %r %r" % ((n0, limit, sched), engine.errors))
                    cls.rows.append(((n0, limit, sched), model, engine))
        except BaseException:
            cls._release()
            raise

    def test_run_count_and_every_label_appears(self):
        self.assertEqual(len(self.rows), 270)
        labels = Counter()
        for _, _, engine in self.rows:
            labels.update(engine.labels.values())
        self.assertEqual(dict(labels), CORE_LABELS)

    def test_every_step_matches_the_model(self):
        bad = []
        for key, model, engine in self.rows:
            found = mismatches(model, engine)
            if found:
                bad.append((key, found))
        self.assertEqual(bad[:20], [], "外れ %d 並び。先頭 20 件" % len(bad))

    def test_db_imprints_each_turn_at_most_once_and_exactly_up_to_the_cursor(self):
        bad = []
        for key, _, engine in self.rows:
            for step, (n, c) in enumerate(engine.states):
                flat = [i for at, ids in engine.committed if at <= step for i in ids]
                if flat != list(range(1, c + 1)):
                    bad.append((key, step, flat, c))
        self.assertEqual(bad[:20], [])

    def test_drain_reaches_the_last_turn(self):
        bad = []
        for key, _, engine in self.rows:
            n, c = engine.final  # 抜けきりの後に DB から直に読んだ (最後の id, カーソル)
            flat = [i for _, ids in engine.committed for i in ids] + [i for w in engine.drained for i in w]
            if not engine.drain_ok or c != n or n != len(engine.ids) or flat != list(range(1, n + 1)):
                bad.append((key, engine.drain_ok, flat, engine.final, engine.ids))
        self.assertEqual(bad[:20], [])

    def test_llm_is_called_outside_the_lock(self):
        bad = []
        for key, model, engine in self.rows:
            held = sum(1 for w in model.windows.values() if w is not None)
            expected = held + len(model.drained)
            if engine.lock_failures or engine.llm_calls != expected:
                bad.append((key, engine.lock_failures, engine.llm_calls, expected))
        self.assertEqual(bad[:20], [])

    def test_no_worker_errors_and_threads_end(self):
        bad = [(key, engine.errors, engine.alive) for key, _, engine in self.rows if engine.errors or engine.alive]
        self.assertEqual(bad[:20], [])


class TestFailedConsolidateWritesNothing(_EngineCase):
    """U 組: C1 (P)・C2 (U か E)・R x 1、n0 = 1、L = 10、対称を畳まない 30 並び x 2。"""

    @classmethod
    def setUpClass(cls):
        cls._env = None
        try:
            cls._prepare()
            base_db = _make_base(cls.base, 1)
            cls.rows = []
            for sched in schedules(2, 1, fold_symmetry=False):
                for outcome in ("U", "E"):
                    outcomes = {"C1": "P", "C2": outcome}
                    model = model_run(1, 10, sched, outcomes)
                    engine = run_engine(base_db, cls.base, 10, sched, outcomes)
                    if _baton_broke(engine):
                        raise RuntimeError("バトンが壊れた: %r %r" % ((sched, outcome), engine.errors))
                    cls.rows.append(((sched, outcome), model, engine))
        except BaseException:
            cls._release()
            raise

    def test_run_count(self):
        self.assertEqual(len(self.rows), 60)

    def test_unparseable_or_raising_consolidate_is_as_if_absent(self):
        bad = []
        labels = Counter()
        for (sched, outcome), model, engine in self.rows:
            found = mismatches(model, engine)
            if found:
                bad.append(((sched, outcome), found))
            # C2 の 2 刻みめの刻みでは、台帳の往復を熏習した行 (imprint_log) が増えない。
            second = [i for i, n in enumerate(sched) if n == "C2"][1]
            if any(at == second for at, _ in engine.committed):
                bad.append(((sched, outcome), "C2 の 2 刻みめで imprint_log が増えた"))
            c2 = engine.labels.get("C2")
            labels[c2] += 1
            if c2 not in ("unparseable", "raised", "empty"):
                bad.append(((sched, outcome), "C2 の札 %r" % (c2,)))
        self.assertEqual(bad[:20], [])
        # 窓を持った C2 は、U なら unparseable・E なら例外 (raised)。窓が無ければ empty。どれも出る (列挙が黙って縮まない)。
        self.assertGreater(labels["unparseable"], 0)
        self.assertGreater(labels["raised"], 0)
        self.assertGreater(labels["empty"], 0)


class TestOtherWritersSurviveTheGap(_EngineCase):
    """X 組 (設計書 §11.4 の P_G): C1 (P_G)・R x 1・X x 1 の 12 並び x X 4 種、n0 = 1、L = 10。
    初めの DB は、往復 1 =「紅茶をよく飲みます p/」と、種子 G (紅茶が好き)。C1 の 2 つめの区間は G へ名指しの強化をする (G の組の種子を書く。spec 2026-12-23-one-saying-one-seed-impl §3)。"""

    @classmethod
    def setUpClass(cls):
        cls._env = None
        try:
            cls._prepare()
            cls.base_db = _make_base(cls.base, 1, with_seed=True, first_text=FIRST_TEXT_G)
            cls.rows = []
            for other in sorted(_OTHER_WRITERS):
                for sched in schedules(1, 1, 1):
                    outcomes = {"C1": "P"}
                    model = model_run(1, 10, sched, outcomes)
                    engine = run_engine(cls.base_db, cls.base, 10, sched, outcomes, other=other,
                                        proposal_json=PROPOSAL_G_JSON)
                    if _baton_broke(engine):
                        raise RuntimeError("バトンが壊れた: %r %r" % ((other, sched), engine.errors))
                    cls.rows.append(((other, sched), model, engine))
        except BaseException:
            cls._release()
            raise

    def test_consolidate_reinforces_g_when_run_alone(self):
        # 前提: X を呼ばずに C1 (P_G) を直列で 1 回走らせると、G の組になる (新しい種子にならない・reject されない・記録のみにならない)。
        engine = run_engine(self.base_db, self.base, 10, ("C1", "C1"), {"C1": "P"}, proposal_json=PROPOSAL_G_JSON)
        self.assertEqual(engine.errors, [])
        self.assertIsNone(engine.labels["C1"])
        final = engine.effects["final"]
        self.assertEqual(len(final["g_evidences"]), 1, "「紅茶が好き」の種子が 1 つでない: %r" % (final["seeds"],))
        grounded = [e for e in final["g_evidences"][0] if e[1] == 1]
        self.assertEqual(len(grounded), 1, "G の evidences に ledger_id 1 が 1 つ無い: %r" % (final["g_evidences"],))
        self.assertEqual(engine.committed, [(1, (1,))])  # imprint_log が熏習した窓 1 つにつき 1 行増える

    def test_run_count(self):
        self.assertEqual(len(self.rows), 48)

    def test_the_runs_match_the_model_too(self):
        bad = [(key, mismatches(model, engine)) for key, model, engine in self.rows if mismatches(model, engine)]
        self.assertEqual(bad[:20], [])

    @staticmethod
    def _fire_count(effects):
        return [fc for (_, content, fc, _, _) in effects["seeds"] if content == "紅茶が好き"]

    def test_effects_of_the_other_writer_survive(self):
        # P7' (設計書 §11.4): C1 の 2 つめの区間が G の組の種子を書く。間に入った X の効果が、その古い読みで上書きされない。
        bad = []
        for (other, sched), _, engine in self.rows:
            before, after, final = engine.effects["before"], engine.effects["after"], engine.effects["final"]
            key = (other, sched)
            g = final["g_evidences"]
            # (a) 「紅茶が好き」はちょうど 1 組 (G の組になり、分かれていない)。
            if len(g) != 1:
                bad.append((key, "(a) 「紅茶が好き」の種子が %d 個" % len(g)))
                continue
            # (b) ledger_id 1 の evidence はちょうど 1 つ (consolidate は 1 回だけ G を熏習した)。
            grounded = [e for e in g[0] if e[1] == 1]
            if len(grounded) != 1:
                bad.append((key, "(b) ledger_id 1 の evidence が %d 個" % len(grounded)))
                continue
            # (c) その life は、C1 の 2 つめの区間の直後に DB から読んだ life に等しい (区間の入口で読み直した life を書く)。
            if grounded[0][2] != engine.effects["c1_life"]:
                bad.append((key, "(c) evidence の life %r / C1 の後の life %r" % (grounded[0][2], engine.effects["c1_life"])))
            # X の効果は、consolidate の 2 つめの区間・抜けきりの後も、X の直後のまま残る。
            for k in ("life", "manas_rows", "sessions"):
                if after[k] != final[k]:
                    bad.append((key, "%s が X の後で変わった: %r -> %r" % (k, after[k], final[k])))
            # C1 の 2 つめの区間も組の種子を植えるので next_id は進みうる。戻らず、X の種子が残ること
            lost = {row[0] for row in after["seeds"]} - {row[0] for row in final["seeds"]}
            if final["next_id"] < after["next_id"] or lost:
                bad.append((key, "next_id %r -> %r / 消えた種子 %r" % (after["next_id"], final["next_id"], sorted(lost))))
            if other == "imprint":
                spans = [e[0] for e in g[0] if e[0] == "紅茶を毎朝いれます p/"]
                if len(spans) != 1:
                    bad.append((key, "imprint の evidence (紅茶を毎朝いれます p/) が %d 個" % len(spans)))
            elif other == "recall":
                if final["manas_rows"] != before["manas_rows"] + 1:
                    bad.append((key, "manas_log の行数 %r -> %r" % (before["manas_rows"], final["manas_rows"])))
                if sum(self._fire_count(final)) != 1 or sum(self._fire_count(before)) != 0:   # 観測欄は組の代表の 1 件に書かれる
                    bad.append((key, "G の fire_count %r -> %r" % (self._fire_count(before), self._fire_count(final))))
            elif other == "begin_new_life":
                if final["life"] != before["life"] + 1:
                    bad.append((key, "life %r -> %r" % (before["life"], final["life"])))
            elif other == "begin_life_for_session":
                if final["life"] != before["life"] + 1 or "sX" not in final["sessions"]:
                    bad.append((key, "life %r -> %r / sessions %r" % (
                        before["life"], final["life"], final["sessions"])))
        self.assertEqual(bad[:20], [])

    def test_seed_ids_are_unique_and_below_next_id(self):
        # X の組は C1 と imprint の書き手が組の種子を植える。終わりの DB で id が重ならず next_id がその上にあることを見る。
        bad = []
        for key, _, engine in self.rows:
            final = engine.effects["final"]
            ids = [i for (i, _, _, _, _) in final["seeds"]]
            if len(ids) != len(set(ids)) or not ids or final["next_id"] <= max(ids):
                bad.append((key, ids, final["next_id"]))
        self.assertEqual(bad[:20], [])

    def test_first_consolidate_section_writes_nothing(self):
        bad = [key for key, _, engine in self.rows if engine.effects["s1"] != [True]]
        self.assertEqual(bad[:20], [])


if __name__ == "__main__":
    unittest.main()
