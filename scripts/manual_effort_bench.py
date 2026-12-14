#!/usr/bin/env python3
"""manual_effort_bench.py -- anthropic-api の effort 水準・structured outputs・指示文の比較測定 (監査 F3・F4・F6・Issue #20。手動)

本番 DB の複製から、統合済みの往復を連続 --window-turns 往復 (既定 CONSOLIDATE_EVERY = 5 = 本番の統合が走る間隔) ずつの窓に切って N 本固定で選び、各窓を
effort の水準ごとに 1 回ずつ、engine.consolidate と同じプロンプトで `backend.call_llm` に投げて記録する。
水準 `default` は effort を送らない (モデルの既定 = claude-haiku-5-5 は medium)。それ以外は
`llm.effort: <水準>` を tmp の設定ファイル (RAIYA_CONFIG) に書いて backend の設定経路から送る。
本物の ~/.config は読まない・書かない。

`--structured off,on` で、各水準を structured outputs の off / on (`llm.structured_outputs: true` を tmp の設定に書き、
engine と同じ `schema=_consolidation_schema()` を渡す) で比べる (既定は `off` = 今までと同じ受領書の形)。
`--windows-from <受領書.json>` は、前の受領書の `windows[].first_id・last_id` と同じ窓を使う
(`--windows N` と一緒なら頭から N 本)。応答の列挙の外の値 (kind・action・polarity・evidence の source) は `off_enum` で数える。

`--scope-guide old,new` で、各窓を指示文 `SCOPE_GUIDE` の「前」(old = 5375455 より前の文 = OLD_SCOPE_GUIDE) と
「今」(new = engine のプロンプトそのまま) で比べる (既定は `new` = 今までと同じ動き)。old のプロンプトは、今のプロンプトの
engine.SCOPE_GUIDE (ちょうど 1 回出る) を OLD_SCOPE_GUIDE に置き換えた文字列 (engine は変えない)。提案の content が作業の進み
(PROGRESS_RE) を含む数を kind ごとに `progress` で数える (受領書に content の文は書かず、数だけ)。
受領書の `windows[].prompt_len` は、`--scope-guide` に関わらず今の指示文 (new) のプロンプトの長さ。

- 本物の API は `--yes` を付けたときだけ呼ぶ。無ければ、回数と見込みの入力の字数だけを出して終わる。
- `--dry-run` は call_llm を偽にする (API も鍵も使わない)。
- DB は書かない: 本番 DB は `mode=ro` で開いて sqlite の backup API で自作の tmp へ複製し、その複製だけを開く。
  複製は終わったら消す。受領書 (--out) は本番の state dir の中には書かない。
- プロンプトは engine の `_prompt_window` と `_build_consolidate_prompt` と `alaya.consolidation_view` で、
  engine.consolidate の読みフェーズと同じに組む (engine は変えない)。索引 (view) は複製の「いまの」種子の状態から
  作る (窓の統合の時点のものではない)。
- 受領書には会話の本文を書かない (記憶機能設計書 §10.3d と同じ)。書くのは窓の id・長さ・水準・時間・usage・
  失敗の reason (detail は長さだけ)・提案の数と三性の内訳。呼び出しは水準を窓ごとに回し、奇数番の窓では順を逆にする (時間の揺れを均す)。
  `llm_ms` は call_llm 1 回ぶん (BackendError の再試行 = F5 の 1 回を含みうる)。

実行: python3 scripts/manual_effort_bench.py --state-db ~/.raiya/raiya.db --out <受領書.json>
       [--windows 25] [--levels default,low] [--structured off,on] [--scope-guide old,new] [--windows-from <受領書.json>] [--dry-run] [--yes]
"""
import argparse
import datetime
import json
import math
import os
import re
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from collections import Counter

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SCRIPTS_DIR)  # リポジトリのルート (scripts/ の親)
for _p in (SCRIPTS_DIR, BASE_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from raiya import backend, config, sansho  # noqa: E402
from raiya import engine as engine_module  # noqa: E402
from raiya.engine import (  # noqa: E402
    CONSOLIDATE_GROUPS_MAX,
    CONSOLIDATE_MAX_TOKENS,
    CONSOLIDATE_RELATED_MAX,
    CONSOLIDATE_WINDOW_MAX,
    EVIDENCE_SOURCES,
    MemoryEngine,
    _blank_window,
    _build_consolidate_prompt,
    _consolidation_schema,
    _extract_json_array,
    _gate_window,
    _grounding,
    _parse_consolidation,
    _prompt_window,
    _quotes_gate_cut,
    _truncate_for_prompt,
)
from raiya.alaya import GUIDED_KINDS, VALID_ACTIONS, VALID_POLARITIES  # noqa: E402
from raiya.hooks.core import CONSOLIDATE_EVERY  # noqa: E402
from raiya.ledger import gate_text  # noqa: E402
from raiya.storage import DB_NAME  # noqa: E402

DEFAULT_WINDOWS = 25
DEFAULT_LEVELS = "default,low"
LEVEL_DEFAULT = "default"
ARMS = ("off", "on")
DEFAULT_ARMS = "off"
GUIDES = ("old", "new")
DEFAULT_GUIDES = "new"
# 5375455 より前の engine.SCOPE_GUIDE と一字一句同じ (old の指示文)。
OLD_SCOPE_GUIDE = (
    "抽出しないもの: コード・git 履歴・設定ファイルの内容など、リポジトリを読めば再取得できる事実。"
    "一回限りの出来事でも、決定・原因・所在のように再取得できないものは抽出してください。\n"
)
# 提案の content が「作業の進み」(コミット・push が済んだか、どの commit まで進んだか) を含むかの判定。
PROGRESS_RE = re.compile(
    r"未 ?コミット|未 ?commit|未 ?push|push 済|コミット済|commit 済|[0-9a-f]{7,40}\s?(?:まで|に push|で push)"
)
SANSHO_CLASSES = ("圓成實", "依他起", "遍計所執")


class BenchError(Exception):
    """入力の誤り・実行できない状態 (main が 1 行で報告して終わる)。"""


def parse_levels(text):
    levels = [x.strip() for x in text.split(",") if x.strip()]
    if not levels:
        raise BenchError("--levels が空です")
    if len(set(levels)) != len(levels):
        raise BenchError("--levels に重複があります")
    for level in levels:
        if level != LEVEL_DEFAULT and level not in config.VALID_EFFORTS:
            raise BenchError("--levels の値が不正です: {} ({} または {})".format(
                level, LEVEL_DEFAULT, " | ".join(config.VALID_EFFORTS)))
    return levels


def parse_arms(text):
    arms = [x.strip() for x in text.split(",")]
    if not text.strip() or not all(arms):
        raise BenchError("--structured が空です")
    if len(set(arms)) != len(arms):
        raise BenchError("--structured に重複があります")
    for arm in arms:
        if arm not in ARMS:
            raise BenchError("--structured の値が不正です: {} ({})".format(arm, " | ".join(ARMS)))
    return arms


def parse_guides(text):
    guides = [x.strip() for x in text.split(",")]
    if not text.strip() or not all(guides):
        raise BenchError("--scope-guide が空です")
    if len(set(guides)) != len(guides):
        raise BenchError("--scope-guide に重複があります")
    for guide in guides:
        if guide not in GUIDES:
            raise BenchError("--scope-guide の値が不正です: {} ({})".format(guide, " | ".join(GUIDES)))
    return guides


def prompt_for_guide(prompt, guide):
    """窓のプロンプト (= engine の今のプロンプト) を指示文 guide (old | new) のものにする。new はそのまま。
    old は prompt の中の engine.SCOPE_GUIDE (ちょうど 1 回) を OLD_SCOPE_GUIDE に置き換える (0 回・2 回以上は BenchError)。"""
    if guide == "new":
        return prompt
    found = prompt.count(engine_module.SCOPE_GUIDE)
    if found != 1:
        raise BenchError("プロンプトに SCOPE_GUIDE が {} 回出ます (1 回のはず)。old の指示文を作れません".format(found))
    return prompt.replace(engine_module.SCOPE_GUIDE, OLD_SCOPE_GUIDE)


def snapshot_db(src_db, dst_state_dir):
    """本番 DB を `mode=ro` で開き、backup API で dst_state_dir/raiya.db へ複製する。本番へは書かない。"""
    src_db = os.path.abspath(src_db)
    if not os.path.isfile(src_db):
        raise BenchError("--state-db が見つかりません: {}".format(src_db))
    src = sqlite3.connect("file:{}?mode=ro".format(src_db), uri=True)
    try:
        dst = sqlite3.connect(os.path.join(dst_state_dir, DB_NAME))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def pick_windows(engine, count, window_turns=CONSOLIDATE_EVERY):
    """複製の統合済みの往復 (id <= consolidated_upto) を連続 window_turns 往復ずつに切り、
    count 本を等間隔で固定して選ぶ (乱数なし)。戻り値: (窓のリスト, 統合済みの窓の総数)。
    窓 = {"turns": [LedgerTurn], "view": consolidation_view}。本文の全部が空の窓は除く。"""

    def _read():
        upto = engine.ledger.consolidated_upto()
        turns = engine.ledger.turns_by_ids(range(1, upto + 1))
        chunks = [turns[i:i + window_turns] for i in range(0, len(turns), window_turns)]
        chunks = [c for c in chunks if any(_grounding(t).strip() or t.assistant_text.strip() for t in c)]
        total = len(chunks)
        if count >= total:
            chosen = chunks
        elif count == 1:
            chosen = [chunks[total // 2]]
        else:
            indexes = sorted({round(i * (total - 1) / (count - 1)) for i in range(count)})
            chosen = [chunks[i] for i in indexes]
        return [_window_with_view(engine, window) for window in chosen], total

    return engine._read_locked(_read, with_ledger=True)


def _window_with_view(engine, window):
    """窓 (LedgerTurn のリスト) に、engine.consolidate の _read と同じ索引 (view) を付ける。_read_locked の中で呼ぶ。"""
    # プロンプトに載る本文 (切り詰め後・切り詰めの印は GATE_CUT) で索引を引く。
    projects = {getattr(t, "project", None) for t in window}
    texts = [gate_text(_truncate_for_prompt(_grounding(t))) for t in window] + [
        gate_text(_truncate_for_prompt(t.assistant_text)) for t in window
    ]
    view = engine.alaya.consolidation_view(
        projects, texts, related_max=CONSOLIDATE_RELATED_MAX, groups_max=CONSOLIDATE_GROUPS_MAX
    )
    return {"turns": window, "view": view}


def windows_from_receipt(engine, path, count):
    """前の受領書の windows[].first_id・last_id と同じ窓を作る (頭から count 本。count が本数以上なら全部)。
    戻り値は pick_windows と同じ形: (窓のリスト, 受領書の窓の本数)。複製の統合済み (consolidated_upto) を超える id や、
    台帳に無い行があれば BenchError。"""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        raise BenchError("--windows-from を読めません: {} ({})".format(path, type(e).__name__))
    entries = doc.get("windows") if isinstance(doc, dict) else None
    if not isinstance(entries, list) or not entries:
        raise BenchError("--windows-from に windows がありません: {}".format(path))
    ranges = []
    for entry in entries:
        first = entry.get("first_id") if isinstance(entry, dict) else None
        last = entry.get("last_id") if isinstance(entry, dict) else None
        ok = all(isinstance(x, int) and not isinstance(x, bool) for x in (first, last))
        if not ok or first < 1 or last < first:
            raise BenchError("--windows-from の窓の id が不正です: {}".format(path))
        ranges.append((first, last))

    def _read():
        upto = engine.ledger.consolidated_upto()
        out = []
        for first, last in ranges[:count]:
            if last > upto:
                raise BenchError("--windows-from の窓 {}-{} は複製の統合済み (id <= {}) の外です".format(first, last, upto))
            turns = engine.ledger.turns_by_ids(range(first, last + 1))
            if len(turns) != last - first + 1:
                raise BenchError("--windows-from の窓 {}-{} の行が台帳に揃っていません".format(first, last))
            out.append(_window_with_view(engine, turns))
        return out, len(ranges)

    return engine._read_locked(_read, with_ledger=True)


def window_record(window):
    turns = window["turns"]
    prompt = _build_consolidate_prompt(_prompt_window(turns), window["view"])
    return {
        "id": "{}-{}".format(turns[0].id, turns[-1].id),
        "first_id": turns[0].id,
        "last_id": turns[-1].id,
        "n_turns": len(turns),
        "turns": turns,  # 実行中だけ使う (受領書には載せない)
        "prompt": prompt,
        "prompt_len": len(prompt),
    }


def count_off_enum(raw):
    """応答の項目のうち、欄が在って値が列挙の外のものを数える (kind・action・polarity・evidence の source)。
    欄が無いものは数えない (欄が無いのは今の規則で受ける形)。読めない応答は 0。"""
    items = _extract_json_array(raw)
    if not isinstance(items, list):
        return 0

    def outside(value, allowed):
        return not (isinstance(value, str) and value in allowed)

    count = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        for key, allowed in (("kind", GUIDED_KINDS), ("action", VALID_ACTIONS), ("polarity", VALID_POLARITIES)):
            if key in item and outside(item[key], allowed):
                count += 1
        evidence = item.get("evidence")
        for ev in evidence if isinstance(evidence, list) else [evidence]:
            if isinstance(ev, dict) and "source" in ev and outside(ev["source"], EVIDENCE_SOURCES):
                count += 1
    return count


def analyse(raw, turns):
    """応答の解析。engine の `_parse_consolidation` + 三性ゲートの判定 (読むだけ・何も書かない)。
    `off_enum` = 列挙の外の値の数 (count_off_enum)。`kinds` = 提案の kind ごとの数 (kind が文字列でない・欠けるものは "?")、
    `progress` = content が PROGRESS_RE に当たる提案の kind ごとの数。content の文は返さない。"""
    proposals = _parse_consolidation(raw)
    if proposals is None:
        return {"unparseable": True, "proposals": None, "sansho": {}, "off_enum": 0, "kinds": {}, "progress": {}}
    gate_window = _gate_window(turns)
    blank = None
    counts = Counter()
    kinds = Counter()
    progress = Counter()
    for p in proposals:
        raw_kind = p.get("kind")
        # 受領書の鍵に LLM の出力の文字列をそのまま入れない: 列挙の外は "other" にまとめる (数は off_enum が数える)。
        kind = ("?" if not isinstance(raw_kind, str)
                else raw_kind if raw_kind in GUIDED_KINDS else "other")
        kinds[kind] += 1
        # 今のパーサ (_parse_consolidation) は content を str() にするので、この検査には届かない。パーサが変わったときの備え。
        if isinstance(p.get("content"), str) and PROGRESS_RE.search(p["content"]):
            progress[kind] += 1
        if _quotes_gate_cut(p):
            blank = blank or _blank_window(turns)
            decision = sansho.evaluate_proposal(p, blank)
        else:
            decision = sansho.evaluate_proposal(p, gate_window)
        counts[decision["sansho"]] += 1
    return {"unparseable": False, "proposals": len(proposals), "sansho": dict(counts), "off_enum": count_off_enum(raw),
            "kinds": dict(kinds), "progress": dict(progress)}


def _write_tmp_config(path, level, model=None, timeout_sec=None, structured=False):
    """tmp の設定。本物の設定の model・timeout_sec を写す (写さないと、本番と違う model・timeout で測ってしまう)。
    JSON の文字列・数は YAML の文字列・数としてそのまま読める。"""
    lines = ["version: 1", "llm:", "  backend: anthropic-api"]
    if model is not None:
        lines.append("  model: {}".format(json.dumps(model)))
    if timeout_sec is not None:
        lines.append("  timeout_sec: {}".format(json.dumps(timeout_sec)))
    if level != LEVEL_DEFAULT:
        lines.append("  effort: {}".format(level))
    if structured:
        lines.append("  structured_outputs: true")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


class _Env:
    """RAIYA_CONFIG を tmp の設定へ向け、backend を anthropic-api に固定する (終わったら戻す)。"""

    KEYS = ("RAIYA_CONFIG", "RAIYA_BACKEND", "RAIYA_MODEL", "RAIYA_PROPOSE_MODEL")

    def __init__(self, cfg_path, model=None, timeout_sec=None):
        self.cfg_path = cfg_path
        self.model = model
        self.timeout_sec = timeout_sec

    def __enter__(self):
        self.saved = {k: os.environ.get(k) for k in self.KEYS}
        os.environ["RAIYA_CONFIG"] = self.cfg_path
        for k in ("RAIYA_BACKEND", "RAIYA_MODEL", "RAIYA_PROPOSE_MODEL"):
            os.environ.pop(k, None)  # tmp の設定 (anthropic-api) を env が覆わないように
        config._reset()
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        config._reset()
        return False

    def use_level(self, level, structured=False):
        _write_tmp_config(self.cfg_path, level, self.model, self.timeout_sec, structured)
        config._reset()


def _fake_call_llm(prompt, max_tokens=1024, purpose=None, usage=None, schema=None):
    """--dry-run の偽。最初の往復のユーザー発話の頭を逐語の span にした提案を 1 本返す。API は呼ばない。
    schema があり、いまの設定 (tmp) の structured_outputs が真なら、structured outputs のように {"proposals": [...]} に包んで返す。"""
    if isinstance(usage, dict):
        usage.clear()
        usage.update(input_tokens=max(1, len(prompt) // 3), output_tokens=50,
                     cache_creation_input_tokens=0, cache_read_input_tokens=0)
    marker = "ユーザー: "
    at = prompt.find(marker)
    span = prompt[at + len(marker): at + len(marker) + 12].split("\n")[0] if at >= 0 else ""
    proposals = [{
        "action": "new", "target_id": None, "content": "dry-run", "conditions": [span], "polarity": "無記",
        "evidence": [{"source": "user", "span": span}],
    }]
    if schema is not None and backend._resolve(config.get()).structured_outputs:
        return json.dumps({"proposals": proposals}, ensure_ascii=False)
    return json.dumps(proposals, ensure_ascii=False)


def percentile(values, p):
    """最近順位法の百分位 (空なら None)。"""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def summarize(runs, levels, timeout_sec, arms=(DEFAULT_ARMS,), guides=(DEFAULT_GUIDES,)):
    """組 (水準 x 群 x 指示文) ごとの集計。arms が 1 つなら鍵は水準の名、2 つ以上なら "{水準}/{群}" (群 = off | on)。
    guides が 2 つ以上なら、末尾に "/{指示文}" (old | new) を足す。"""
    summary = {}
    for level, arm, guide in [(level, arm, guide) for level in levels for arm in arms for guide in guides]:
        mine = [r for r in runs if r["level"] == level and r.get("structured", False) == (arm == "on")
                and r.get("scope_guide", DEFAULT_GUIDES) == guide]
        ms = [r["llm_ms"] for r in mine]
        outs = [r["usage"].get("output_tokens") for r in mine if isinstance(r.get("usage"), dict)]
        outs = [x for x in outs if isinstance(x, int)]
        ins = [r["usage"].get("input_tokens") for r in mine if isinstance(r.get("usage"), dict)]
        ins = [x for x in ins if isinstance(x, int)]
        sansho_total = Counter()
        for r in mine:
            sansho_total.update(r.get("sansho") or {})
        kinds_total = Counter()
        progress_total = Counter()
        for r in mine:
            kinds_total.update(r.get("kinds") or {})
            progress_total.update(r.get("progress") or {})
        key = level if len(arms) == 1 else "{}/{}".format(level, arm)
        if len(guides) > 1:
            key = "{}/{}".format(key, guide)
        summary[key] = {
            "calls": len(mine),
            "llm_ms_basis": "all_calls",
            "llm_ms_median": statistics.median(ms) if ms else None,
            "llm_ms_p90": percentile(ms, 90),
            "llm_ms_max": max(ms) if ms else None,
            "max_ratio_to_timeout": round(max(ms) / (timeout_sec * 1000), 4) if ms else None,
            "output_tokens_median": statistics.median(outs) if outs else None,
            "output_tokens_total": sum(outs),
            "input_tokens_total": sum(ins),
            "failures": sum(1 for r in mine if r.get("error")),
            "unparseable": sum(1 for r in mine if r.get("unparseable")),
            "proposals_total": sum(r["proposals"] for r in mine if isinstance(r.get("proposals"), int)),
            "off_enum_total": sum(r["off_enum"] for r in mine if isinstance(r.get("off_enum"), int)),
            "sansho": {k: sansho_total.get(k, 0) for k in SANSHO_CLASSES},
            "kinds_total": dict(kinds_total),
            "progress_total": dict(progress_total),
            "progress_proposals_total": sum(progress_total.values()),
        }
    return summary


def run_bench(windows, levels, env, call_llm, runs, arms=(DEFAULT_ARMS,), guides=(DEFAULT_GUIDES,)):
    """runs (空のリスト) に 1 回ごとの記録を足していく。途中で止まっても、そこまでの分が呼び元に残る。
    組 = 水準 x 群 x 指示文 (arms: off | on。on は tmp の設定に structured_outputs: true を書く。guides: old | new)。
    指示文のプロンプトは呼び出しの前に全部作る (old が作れない窓があれば、1 回も呼ばずに BenchError)。"""
    cells = [(level, arm, guide) for level in levels for arm in arms for guide in guides]
    prompts = [{guide: prompt_for_guide(w["prompt"], guide) for guide in guides} for w in windows]
    for index, w in enumerate(windows):
        # 窓ごとに組を回し、奇数番の窓では順を逆にする (時間帯の揺れ・先に呼ぶ側の有利を組に偏らせない)。
        for level, arm, guide in (cells if index % 2 == 0 else cells[::-1]):
            structured = arm == "on"
            env.use_level(level, structured)
            usage = {}
            record = {"window": w["id"], "level": level, "structured": structured}
            if len(guides) > 1:
                record["scope_guide"] = guide
            record["kinds"] = {}
            record["progress"] = {}
            started = time.monotonic()
            raw = None
            try:
                raw = call_llm(prompts[index][guide], max_tokens=CONSOLIDATE_MAX_TOKENS, purpose="propose", usage=usage,
                               schema=_consolidation_schema())
            except backend.BackendError as e:
                record["error"] = {"reason": e.reason, "detail_len": len(e.detail), "retryable": e.retryable}
            record["llm_ms"] = int((time.monotonic() - started) * 1000)
            record["usage"] = dict(usage) or None
            if raw is not None:
                record["raw_len"] = len(raw)
                result = analyse(raw, w["turns"])
                record.update(unparseable=result["unparseable"], proposals=result["proposals"], sansho=result["sansho"],
                              off_enum=result["off_enum"], kinds=result["kinds"], progress=result["progress"])
            runs.append(record)


def build_parser():
    ap = argparse.ArgumentParser(description="anthropic-api の effort 水準の比較測定 (監査 F3・F4)")
    ap.add_argument("--state-db", required=True, help="本番の raiya.db (読み取り専用で開き、複製だけを使う)")
    ap.add_argument("--out", required=True, help="受領書 (JSON) の出力先 (本番の state dir の外)")
    ap.add_argument("--windows", type=int, default=DEFAULT_WINDOWS, help="窓の数 (既定 {})".format(DEFAULT_WINDOWS))
    ap.add_argument("--window-turns", type=int, default=CONSOLIDATE_EVERY,
                    help="窓の大きさ (往復の数。既定 {} = 本番の統合の間隔。上限 {})".format(CONSOLIDATE_EVERY, CONSOLIDATE_WINDOW_MAX))
    ap.add_argument("--levels", default=DEFAULT_LEVELS,
                    help="水準 (カンマ区切り。default = effort を送らない。既定 {})".format(DEFAULT_LEVELS))
    ap.add_argument("--structured", default=DEFAULT_ARMS,
                    help="structured outputs の群 (カンマ区切り。off | on。既定 {})".format(DEFAULT_ARMS))
    ap.add_argument("--scope-guide", default=DEFAULT_GUIDES,
                    help="指示文 SCOPE_GUIDE の群 (カンマ区切り。old = 5375455 より前 | new = 今。既定 {})".format(DEFAULT_GUIDES))
    ap.add_argument("--windows-from", default=None, metavar="RECEIPT",
                    help="前の受領書の windows[].first_id・last_id と同じ窓を使う (--windows N と一緒なら頭から N 本)")
    ap.add_argument("--dry-run", action="store_true", help="call_llm を偽にする (API を呼ばない)")
    ap.add_argument("--yes", action="store_true", help="本物の API を呼ぶ (無ければ回数と見込みだけを出して終わる)")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return _main(args)
    except BenchError as e:
        print("エラー: {}".format(e), file=sys.stderr)
        return 2


def _main(args):
    if args.windows < 1:
        raise BenchError("--windows は 1 以上")
    if not 1 <= args.window_turns <= CONSOLIDATE_WINDOW_MAX:
        raise BenchError("--window-turns は 1 以上 {} 以下".format(CONSOLIDATE_WINDOW_MAX))
    levels = parse_levels(args.levels)
    arms = parse_arms(args.structured)
    guides = parse_guides(args.scope_guide)
    src_dir = os.path.dirname(os.path.realpath(args.state_db))
    out_path = os.path.realpath(args.out)
    if os.path.commonpath([src_dir, out_path]) == src_dir:
        raise BenchError("--out は本番の state dir の中に置けません: {}".format(out_path))

    tmp = os.path.realpath(tempfile.mkdtemp(prefix="raiya-effort-bench-"))
    try:  # 複製は自作の tmp。消すのはこの tmp だけ。
        state_dir = os.path.join(tmp, "state")
        os.makedirs(state_dir)
        snapshot_db(args.state_db, state_dir)
        engine = MemoryEngine(state_dir=state_dir, new_life=False)
        if args.windows_from:
            picked, total = windows_from_receipt(engine, args.windows_from, args.windows)
        else:
            picked, total = pick_windows(engine, args.windows, args.window_turns)
        windows = [window_record(w) for w in picked]
        if not windows:
            raise BenchError("統合済みの往復から窓が取れませんでした")

        cells = len(levels) * len(arms) * len(guides)
        calls = len(windows) * cells
        # 指示文ごとの字数 (old が作れない窓があればここで BenchError。呼び出しの前に止める)。
        per_guide = {g: sum(len(prompt_for_guide(w["prompt"], g)) for w in windows) for g in guides}
        prompt_chars = sum(per_guide.values()) // len(guides)
        total_chars = sum(per_guide.values()) * len(levels) * len(arms)
        print("統合済みの窓 {} 本のうち {} 本を使う / 水準 {} / structured {} / 指示文 {} / 呼び出し {} 回".format(
            total, len(windows), ",".join(levels), ",".join(arms), ",".join(guides), calls))
        print("入力の見込み: 窓あたり平均 {} 字、全体 {} 字 (組 {} 回ぶん。トークン数は字数の約 1/2〜1/3。on は形の説明が少し足される)".format(
            prompt_chars // len(windows), total_chars, cells))
        if not args.dry_run and not args.yes:
            print("本物の API は呼びません (--yes で実行 / --dry-run で偽の呼び出し)。")
            return 0
        if not args.dry_run and not os.environ.get("ANTHROPIC_API_KEY"):
            raise BenchError("ANTHROPIC_API_KEY が設定されていません (--yes は本物の API を呼びます)")

        call_llm = _fake_call_llm if args.dry_run else backend.call_llm
        runs = []
        # 本物の設定 (env > ~/.config の設定ファイル > 既定。読むだけ) の model・timeout_sec を tmp の設定へ写す。
        real = backend._resolve(config.get())
        timeout_sec = real.timeout_sec
        # model は本物の backend が anthropic-api のときだけ写す (openai-api の gpt の名前などを anthropic-api へ送ると 400 になる)。
        # そうでなければ anthropic-api の既定のモデル。env の RAIYA_MODEL は外して、tmp の設定だけで決める。timeout_sec は backend に依らず写す。
        model = real.model if real.backend == "anthropic-api" else None
        env = _Env(os.path.join(tmp, "config.yaml"), model=model, timeout_sec=timeout_sec)
        started_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        with env:
            env.use_level(LEVEL_DEFAULT)
            backend_name, model = backend.describe("propose")
            complete = False
            try:
                run_bench(windows, levels, env, call_llm, runs, arms=arms, guides=guides)
                complete = True
            finally:  # 途中で止まっても (Ctrl-C など)、そこまでの分は受領書に残す (課金した呼び出しを失わない)
                receipt = {
                    "kind": "effort_bench",
                    "complete": complete,
                    "generated_at": started_at,
                    "dry_run": bool(args.dry_run),
                    "backend": backend_name,
                    "model": model,
                    "levels": levels,
                    "structured": arms,
                    "scope_guide": guides,
                    "windows_from": args.windows_from,
                    "timeout_sec": timeout_sec,
                    # --windows-from のときは窓の大きさを受領書から取る (--window-turns は使わない) ので null。
                    "window_turns": None if args.windows_from else args.window_turns,
                    "window_max": CONSOLIDATE_WINDOW_MAX,
                    "windows_requested": args.windows,
                    "windows_available": total,
                    "windows": [{k: w[k] for k in ("id", "first_id", "last_id", "n_turns", "prompt_len")} for w in windows],
                    "runs": runs,
                    "summary": summarize(runs, levels, timeout_sec, arms=arms, guides=guides),
                }
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(receipt, f, ensure_ascii=False, indent=2)
                    f.write("\n")
                print("受領書: {}".format(out_path))
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
