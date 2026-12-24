"""種子の種類 (kind) の表 `KINDS` (A1・挙動不変) の pin。
spec: MyDocuments/raiya/docs/superpowers/specs/2026-12-14-seed-kind-registry-design.md §5・§6・§11 A1。LLM は使わない。

前半 (TestHeadIdentity) は HEAD a602e92 の今の振る舞いの写しで、表の有無に依らず通る。
後半 (TestKindTable) は表 `KINDS`・導く眺め・`kind_spec`・`form_rule` の口を確かめる。
テストが消すのは `tempfile.mkdtemp()` で自作した dir だけ (`addCleanup(shutil.rmtree, tmp)`)。
"""
import ast
import collections
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)

from raiya import alaya, engine, mcp_server  # noqa: E402
from raiya.sansho import ObservedTurn, Turn  # noqa: E402

# HEAD a602e92 の engine.KIND_GUIDE の字 (一字も変えない。x75・x76 が測った字)。
HEAD_KIND_GUIDE = (
    "記録の種類 (kind) は次の 5 つです:\n"
    "- 決定: 採用したもの (片側だけの決定も 決定)。content には採用側を書き、却下側はユーザーが述べたときだけ"
    "添える (例:「A を採用」「A を採用 (B は却下: 理由)」)。ユーザーが言っていない却下側を作文しない。"
    "却下側を述べた発話があれば evidence の span に逐語で含める。"
    "ユーザーが短い承認 (「GO」「推奨でGO」など) でアシスタントの推奨を採ったときは、推奨を述べたアシスタントの発言と承認のユーザー発言を、"
    "別々の span として evidence に逐語で含める。"
    "このとき conditions(縁) には、採った案の名か値 (推奨の発言に逐語で現れる語) を 1 つ以上入れ、content には何についての決定か (題) も書く。"
    "ユーザーが既存の 決定 の値を替えると言ったときは、conditions(縁) に新しい値 (ユーザー発言に逐語で現れる語) を入れ、"
    "題の語も 1 つ以上残し、content には題と新しい値を書く。\n"
    "- 回避策: ハマった症状 → 原因 → 回避 (原因を必ず書く)。ユーザーが訂正した発話と、"
    "それより前の対象の行為を述べた発話を、別々の span として evidence に逐語で含める"
    "(無ければ 性向 として扱われる)。ユーザー自身が原因と回避を述べた発話は、その 1 本を span に含めてよい。\n"
    "- 所在: 何がどこにあるか (リポジトリの外にある・探しにくいもの)。\n"
    "- 再開点: 中断時点と次の一手。\n"
    "- 性向: 持続する好み・方針。\n"
)

HEAD_KIND_JSON_FIELD = '"kind": "決定 または 回避策 または 所在 または 再開点 または 性向", '

HEAD_SCHEMA = {
    "type": "object",
    "properties": {
        "proposals": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["決定", "回避策", "所在", "再開点", "性向"]},
                    "action": {"type": "string", "enum": ["new", "reinforce", "supersede"]},
                    "target_id": {"type": ["integer", "null"]},
                    "content": {"type": "string"},
                    "conditions": {"type": "array", "items": {"type": "string"}},
                    "polarity": {"type": "string", "enum": ["善", "不善", "無記"]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string", "enum": ["user", "assistant"]},
                                "span": {"type": "string"},
                            },
                            "required": ["source", "span"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["kind", "action", "target_id", "content", "conditions", "polarity", "evidence"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["proposals"],
    "additionalProperties": False,
}

NAMES = ("決定", "回避策", "所在", "再開点", "性向")
BOTH = ("圓成實", "依他起")
HUMAN_AND_OBSERVED = frozenset({"human", "observed"})


def _head_guides():
    """HEAD_KIND_GUIDE の "- {name}: " の後ろ (行末の改行の前) を kind ごとに取る。"""
    out = {}
    for line in HEAD_KIND_GUIDE.splitlines()[1:]:
        name, text = line[2:].split(": ", 1)
        out[name] = text
    return out


class TestHeadIdentity(unittest.TestCase):
    """今の振る舞いの写し (A1 の前に書き、HEAD で通ることを先に見た)。"""

    def test_kind_guide_is_byte_identical(self):
        self.assertEqual(engine.KIND_GUIDE, HEAD_KIND_GUIDE)

    def test_kind_json_field_is_byte_identical(self):
        self.assertEqual(engine.KIND_JSON_FIELD, HEAD_KIND_JSON_FIELD)

    def test_schema_is_identical(self):
        self.assertEqual(engine._consolidation_schema(), HEAD_SCHEMA)

    def test_derived_tables_are_identical(self):
        self.assertEqual(alaya.VALID_KINDS, NAMES + ("試行",))
        self.assertEqual(alaya.INDEX_KIND_LIMITS, {"決定": 10, "回避策": 10, "所在": 10, "再開点": 0, "性向": 0, "試行": 10})
        self.assertEqual(
            alaya.INJECTION_INDEX_CLASSES_BY_KIND,
            {"決定": BOTH, "回避策": BOTH, "所在": BOTH, "再開点": BOTH, "性向": ("圓成實",), "試行": BOTH},
        )
        self.assertEqual(alaya.DISPOSITION_GERMINATION_CONDITIONS, 2)
        self.assertEqual([alaya._needed_conditions(k) for k in alaya.VALID_KINDS], [1, 1, 1, 1, 2, 1])
        self.assertEqual(alaya._needed_conditions("試行"), 1)
        self.assertEqual(alaya._needed_conditions("x"), 1)

    def test_mcp_description_lists_the_guided_kinds(self):
        tool = [t for t in mcp_server.TOOLS if t.get("name") == "memory_imprint"][0]
        self.assertIn("kind (決定/回避策/所在/再開点/性向・任意)", tool["description"])

    def test_unhashable_kind_is_not_a_member(self):
        kind, note = alaya._resolve_kind({"kind": ["決定"], "content": "x"}, (), ())
        self.assertIsNone(kind)
        self.assertIn("VALID_KINDS", note)


class TestKindTable(unittest.TestCase):
    """表 `KINDS`・導く眺め・`kind_spec`・`form_rule` の口 (A1)。"""

    def test_table_rows_are_the_spec_table(self):
        from raiya.alaya import KINDS, KindSpec

        self.assertEqual(
            KindSpec._fields,
            (
                "name", "guide", "index_limit", "index_classes", "germination_conditions", "user_form",
                "user_span_form", "settled_match", "echo_new_guard", "similarity_merge", "horizontal_supersede",
                "form_rule", "windows",
            ),
        )
        rows = [
            (k.name, k.index_limit, k.index_classes, k.germination_conditions, k.user_form, k.user_span_form,
             k.settled_match, k.echo_new_guard, k.similarity_merge, k.horizontal_supersede,
             k.form_rule, k.windows)
            for k in KINDS
        ]
        self.assertEqual(
            rows,
            [
                ("決定", 10, BOTH, 1, True, False, True, True, True, True, None, HUMAN_AND_OBSERVED),
                ("回避策", 10, BOTH, 1, True, False, True, True, True, True, None, HUMAN_AND_OBSERVED),
                ("所在", 10, BOTH, 1, False, True, False, False, True, True, None, HUMAN_AND_OBSERVED),
                ("再開点", 0, BOTH, 1, False, False, False, False, True, True, None, frozenset({"human"})),
                ("性向", 0, ("圓成實",), 2, False, True, True, False, True, True, None, HUMAN_AND_OBSERVED),
                ("試行", 10, BOTH, 1, False, False, False, False, False, False, alaya._trial_form_note, frozenset({"observed"})),
            ],
        )
        guides = _head_guides()
        self.assertEqual({k.name: k.guide for k in KINDS}, {**guides, "試行": None})
        self.assertTrue(all(type(k) is KindSpec for k in KINDS))
        self.assertIs(type(KINDS), tuple)

    def test_membership_sets(self):
        for name, expected in (
            ("GUIDED_KINDS", NAMES),
            ("USER_FORM_KINDS", ("決定", "回避策")),
            ("USER_SPAN_FORM_KINDS", ("所在", "性向")),
            ("SETTLED_MATCH_KINDS", ("決定", "回避策", "性向")),
            ("ECHO_NEW_GUARD_KINDS", ("決定", "回避策")),
            ("SIMILARITY_MERGE_KINDS", NAMES),
        ):
            value = getattr(alaya, name)
            self.assertIs(type(value), tuple, name)
            self.assertEqual(value, expected, name)
        self.assertEqual(alaya.SIMILARITY_MERGE_KINDS, NAMES)
        self.assertEqual(alaya.GUIDED_KINDS, NAMES)

    def test_membership_tests_do_not_raise_on_unhashable(self):
        # 今の `kind in ("所在", "性向")` は hash できない値でも False。tuple のまま (frozenset にしない)。
        for name in ("USER_FORM_KINDS", "USER_SPAN_FORM_KINDS", "SETTLED_MATCH_KINDS",
                     "ECHO_NEW_GUARD_KINDS", "SIMILARITY_MERGE_KINDS", "GUIDED_KINDS"):
            self.assertFalse(["決定"] in getattr(alaya, name), name)

    def test_mcp_description_matches_guided_kinds(self):
        tool = [t for t in mcp_server.TOOLS if t.get("name") == "memory_imprint"][0]
        self.assertIn("kind ({}・任意)".format("/".join(alaya.GUIDED_KINDS)), tool["description"])

    def test_kind_spec_lookup(self):
        from raiya.alaya import kind_spec

        self.assertEqual(kind_spec("決定").name, "決定")
        self.assertEqual(kind_spec("性向").germination_conditions, 2)
        self.assertIsNone(kind_spec("無い"))
        self.assertIsNone(kind_spec(["決定"]))
        self.assertIsNone(kind_spec(None))

    def test_kindspec_requires_every_field(self):
        from raiya.alaya import KindSpec

        full = dict(
            name="仮種", guide=None, index_limit=0, index_classes=("圓成實",), germination_conditions=1,
            user_form=False, user_span_form=False, settled_match=False, echo_new_guard=False,
            similarity_merge=False, horizontal_supersede=True, form_rule=None, windows=HUMAN_AND_OBSERVED,
        )
        KindSpec(**full)
        for field in full:
            partial = {k: v for k, v in full.items() if k != field}
            with self.assertRaises(TypeError, msg=field):
                KindSpec(**partial)

    def _fake(self, rule):
        from raiya.alaya import KindSpec

        return KindSpec(
            name="仮種", guide=None, index_limit=0, index_classes=("圓成實",), germination_conditions=1,
            user_form=False, user_span_form=False, settled_match=False, echo_new_guard=False,
            similarity_merge=False, horizontal_supersede=True, form_rule=rule, windows=HUMAN_AND_OBSERVED,
        )

    def test_form_rule_hook_demotes_a_fake_kind(self):
        calls = []

        def rule(spans, window):
            calls.append((spans, window))
            return "仮種 の形が無い"

        spans, window = ["s"], ["w"]
        with mock.patch.object(alaya, "KINDS", alaya.KINDS + (self._fake(rule),)):
            got = alaya._resolve_kind({"kind": "仮種", "content": "x"}, spans, (), window)
        self.assertEqual(got, ("性向", "仮種 の形が無い"))
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0][0], spans)
        self.assertIs(calls[0][1], window)

    def test_form_rule_returning_none_keeps_the_fake_kind(self):
        with mock.patch.object(alaya, "KINDS", alaya.KINDS + (self._fake(lambda spans, window: None),)):
            got = alaya._resolve_kind({"kind": "仮種", "content": "x"}, (), ())
        self.assertEqual(got, ("仮種", None))

    def test_existing_kinds_have_no_form_rule_effect(self):
        # 5 つの行は form_rule が None。表に無い kind は今までどおり却下。
        with mock.patch.object(alaya, "KINDS", alaya.KINDS + (self._fake(lambda s, w: "x"),)):
            kind, note = alaya._resolve_kind({"kind": "所在", "content": "x"}, (), ())
            self.assertEqual((kind, note), ("所在", None))
        kind, note = alaya._resolve_kind({"kind": "仮種", "content": "x"}, (), ())
        self.assertIsNone(kind)
        self.assertIn("VALID_KINDS", note)

    def test_one_row_adds_a_kind(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        dst = os.path.join(tmp, "raiya")
        shutil.copytree(os.path.join(REPO_ROOT, "raiya"), dst, ignore=shutil.ignore_patterns("__pycache__"))
        path = os.path.join(dst, "alaya.py")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        end = None
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "KINDS" for t in node.targets):
                end = node.value.end_lineno
        self.assertIsNotNone(end, "KINDS の代入が見つからない")
        lines = source.split("\n")
        self.assertEqual(lines[end - 1].strip(), ")")
        row = (
            'KindSpec(name="仮種", guide="仮の説明。", index_limit=1, index_classes=("圓成實", "依他起"), '
            "germination_conditions=1, user_form=False, user_span_form=False, settled_match=False, "
            "echo_new_guard=False, similarity_merge=True, horizontal_supersede=True, form_rule=None, windows=frozenset({'human', 'observed'})),"
        )
        lines.insert(end - 1, row)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        state = os.path.join(tmp, "state")
        os.mkdir(state)
        code = "\n".join([
            "import os, sys, json",
            "sys.path.insert(0, %r)" % tmp,
            "os.environ['RAIYA_CONFIG'] = ''",
            "from raiya import alaya, engine, sansho",
            "out = {}",
            "out['last'] = alaya.VALID_KINDS[-1]",
            "out['limit'] = alaya.INDEX_KIND_LIMITS['仮種']",
            "out['six'] = '次の 6 つです' in engine.KIND_GUIDE",
            "out['guide'] = '- 仮種: 仮の説明。' in engine.KIND_GUIDE",
            "out['field'] = '仮種' in engine.KIND_JSON_FIELD",
            "out['enum'] = engine._consolidation_schema()['properties']['proposals']['items']['properties']['kind']['enum']",
            "out['valid'] = list(alaya.VALID_KINDS[:5])",
            "out['limits'] = alaya.INDEX_KIND_LIMITS",
            "out['classes'] = {k: list(v) for k, v in alaya.INJECTION_INDEX_CLASSES_BY_KIND.items()}",
            "out['needed'] = [alaya._needed_conditions(k) for k in alaya.VALID_KINDS]",
            "eng = engine.MemoryEngine(state_dir=%r, new_life=False)" % state,
            "prop = {'kind': '仮種', 'action': 'new', 'content': '仮種 の話', 'conditions': ['仮種'], 'polarity': '無記',",
            "        'evidence': [{'source': 'user', 'span': '仮種 の話'}]}",
            "res = eng.imprint([sansho.Turn(user_text='仮種 の話 /tmp/a', assistant_text='')], [prop], project='/tmp/a')",
            "out['decision'] = res[0].get('decision')",
            "planted = eng.inspect_seeds()",
            "out['seed_kinds'] = [s['kind'] for s in planted]",
            "out['seed_ids'] = [s['id'] for s in planted]",
            # 縁に当たる問いは発芽して ① (seeds) に出て、当たらない問いは索引 (③) に出る (発芽した種子は索引から外れる)。
            "hit = eng.recall('仮種', project='/tmp/a')",
            "out['hit_seed_ids'] = [s['id'] for s in hit['seeds']]",
            "out['hit_index_ids'] = [i['id'] if isinstance(i, dict) else i for i in hit['index']]",
            "miss = eng.recall('無関係な話', project='/tmp/a')",
            "out['miss_seed_ids'] = [s['id'] for s in miss['seeds']]",
            "out['miss_index_ids'] = [i['id'] if isinstance(i, dict) else i for i in miss['index']]",
            "print(json.dumps(out, ensure_ascii=False))",
        ])
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(out["last"], "仮種")
        self.assertEqual(out["limit"], 1)
        self.assertTrue(out["six"])
        self.assertTrue(out["guide"])
        self.assertTrue(out["field"])
        self.assertEqual(out["enum"], list(NAMES) + ["仮種"])
        # 既存の 5 つの導出は HEAD の写しと等しい (6 つ目が足されるだけ)。
        self.assertEqual(out["valid"], list(NAMES))
        self.assertEqual(out["limits"], {"決定": 10, "回避策": 10, "所在": 10, "再開点": 0, "性向": 0, "試行": 10, "仮種": 1})
        self.assertEqual(
            out["classes"],
            {"決定": list(BOTH), "回避策": list(BOTH), "所在": list(BOTH), "再開点": list(BOTH),
             "性向": ["圓成實"], "試行": list(BOTH), "仮種": list(BOTH)},
        )
        self.assertEqual(out["needed"], [1, 1, 1, 1, 2, 1, 1])
        self.assertEqual(out["decision"], "圓成實")
        self.assertEqual(out["seed_kinds"], ["仮種"])
        seed_id = out["seed_ids"][0]
        self.assertEqual(out["hit_seed_ids"], [seed_id])
        self.assertEqual(out["hit_index_ids"], [])
        self.assertEqual(out["miss_seed_ids"], [])
        self.assertEqual(out["miss_index_ids"], [seed_id])

    def test_form_rule_runs_before_preference_suffix_demotion(self):
        # §5.4: 種類だけの門の関数は、好みの文末による 性向 への下げより前に効く (note は form_rule の文)。
        suffix = "してほしい"
        content = "仮種 を確認" + suffix
        self.assertTrue(alaya._has_preference_suffix(content))
        with mock.patch.object(alaya, "KINDS", alaya.KINDS + (self._fake(lambda spans, window: "仮種 の形が無い"),)):
            got = alaya._resolve_kind({"kind": "仮種", "content": content}, (), ())
        self.assertEqual(got, ("性向", "仮種 の形が無い"))
        # 形の関数が None なら、好みの文末の note で 性向 に下がる (順を確かめる対照)。
        with mock.patch.object(alaya, "KINDS", alaya.KINDS + (self._fake(lambda spans, window: None),)):
            kind, note = alaya._resolve_kind({"kind": "仮種", "content": content}, (), ())
        self.assertEqual(kind, "性向")
        self.assertIn("の文末が好みの形のため 性向 として受理", note)

    def test_similarity_merge_false_row_leaves_live_seeds_out_of_the_gate(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        dst = os.path.join(tmp, "raiya")
        shutil.copytree(os.path.join(REPO_ROOT, "raiya"), dst, ignore=shutil.ignore_patterns("__pycache__"))
        path = os.path.join(dst, "alaya.py")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        end = None
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "KINDS" for t in node.targets):
                end = node.value.end_lineno
        self.assertIsNotNone(end, "KINDS の代入が見つからない")
        lines = source.split("\n")
        self.assertEqual(lines[end - 1].strip(), ")")
        for name, merge in (("仮種B", False), ("仮種A", True)):
            lines.insert(
                end - 1,
                'KindSpec(name="%s", guide=None, index_limit=1, index_classes=("圓成實", "依他起"), '
                "germination_conditions=1, user_form=False, user_span_form=False, settled_match=False, "
                "echo_new_guard=False, similarity_merge=%s, horizontal_supersede=True, form_rule=None, windows=frozenset({'human', 'observed'}))," % (name, merge),
            )
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        state = os.path.join(tmp, "state")
        os.mkdir(state)
        code = "\n".join([
            "import os, sys, json",
            "sys.path.insert(0, %r)" % tmp,
            "os.environ['RAIYA_CONFIG'] = ''",
            "from raiya import alaya, engine, sansho",
            "eng = engine.MemoryEngine(state_dir=%r, new_life=False)" % state,
            "def plant(kind, n):",
            "    prop = {'kind': kind, 'action': 'new', 'content': kind + ' の件', 'conditions': [kind], 'polarity': '無記',",
            "            'evidence': [{'source': 'user', 'span': kind + ' の件'}]}",
            "    turn = sansho.Turn(user_text='%s の件 %d 回目 /tmp/a' % (kind, n), assistant_text='')",
            "    r = eng.imprint([turn], [prop], project='/tmp/a')[0]",
            "    seed = r['seed'] or {}",
            "    return {'decision': r['decision'], 'is_new': r['is_new'], 'withdrawn_match': r.get('withdrawn_match'), 'same_as': r.get('same_as'),",
            "            'id': seed.get('id'), 'strength': seed.get('strength')}",
            "out = {}",
            "out['a1'] = plant('仮種A', 1)",
            "out['a2'] = plant('仮種A', 2)",
            "out['b1'] = plant('仮種B', 1)",
            "out['b2'] = plant('仮種B', 2)",
            "out['seeds'] = [[s['id'], s['kind'], s['strength']] for s in eng.inspect_seeds()]",
            "eng.withdraw_seed(out['a2']['id'], '太郎', '誤り', spans=['仮種A の件'])",
            "out['a3'] = plant('仮種A', 3)",
            "eng.withdraw_seed(out['b2']['id'], '太郎', '誤り', spans=['仮種B の件'])",
            "out['b3'] = plant('仮種B', 3)",
            "out['seeds_after'] = [[s['id'], s['kind']] for s in eng.inspect_seeds()]",
            "print(json.dumps(out, ensure_ascii=False))",
        ])
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        # どちらの行も併合しない (spec 2026-12-23-one-saying-one-seed-impl §3)。2 回目も新しい種子になり、組にもならない。
        self.assertTrue(out["a1"]["is_new"])
        self.assertTrue(out["a2"]["is_new"])
        self.assertIsNone(out["a2"]["same_as"])
        self.assertEqual(out["a2"]["strength"], 1)
        # similarity_merge が真の行: 生きた種子も門の候補に入るので、同点の生きた #1 が取り下げた #2 より先に当たり、門に当たらない。
        self.assertIsNone(out["a3"]["withdrawn_match"])
        self.assertTrue(out["a3"]["is_new"])
        self.assertTrue(out["b1"]["is_new"])
        self.assertTrue(out["b2"]["is_new"])
        self.assertNotEqual(out["b2"]["id"], out["b1"]["id"])
        self.assertEqual(out["b2"]["strength"], 1)
        self.assertEqual(sorted(s[1] for s in out["seeds"]), ["仮種A", "仮種A", "仮種B", "仮種B"])
        # 偽の行でも、取り下げ照合の門番は効く: 取り下げた種子と同趣旨の提案は植わらない。
        self.assertEqual(out["b3"]["decision"], "取り下げ照合")
        self.assertEqual(out["b3"]["withdrawn_match"], out["b2"]["id"])   # 生きた b1 は候補に入らない
        self.assertIsNone(out["b3"]["id"])
        self.assertEqual(sorted(s[1] for s in out["seeds_after"]), ["仮種A", "仮種A", "仮種B"])   # 取り下げた #2・#4 は出ない


class TestKindWindows(unittest.TestCase):
    """種類の表の `windows` 欄 (C1): 植えてよい窓。人の窓は今までどおり、観測の窓だけを欄で絞る。"""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_human_kinds_drops_an_observed_only_row(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        dst = os.path.join(tmp, "raiya")
        shutil.copytree(os.path.join(REPO_ROOT, "raiya"), dst, ignore=shutil.ignore_patterns("__pycache__"))
        path = os.path.join(dst, "alaya.py")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        end = None
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "KINDS" for t in node.targets):
                end = node.value.end_lineno
        self.assertIsNotNone(end, "KINDS の代入が見つからない")
        lines = source.split("\n")
        self.assertEqual(lines[end - 1].strip(), ")")
        row = (
            'KindSpec(name="仮種", guide=None, index_limit=0, index_classes=("圓成實",), '
            "germination_conditions=1, user_form=False, user_span_form=False, settled_match=False, "
            "echo_new_guard=False, similarity_merge=False, horizontal_supersede=True, form_rule=None, windows=frozenset({'observed'})),"
        )
        lines.insert(end - 1, row)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        code = "\n".join([
            "import os, sys, json",
            "sys.path.insert(0, %r)" % tmp,
            "os.environ['RAIYA_CONFIG'] = ''",
            "from raiya import alaya, correct_cli",
            "out = {'in_kinds': [k.name for k in alaya.KINDS], 'human': list(alaya.HUMAN_KINDS)}",
            "parser = correct_cli._build_parser()",
            "sub = [a for a in parser._actions if hasattr(a, 'choices') and isinstance(a.choices, dict)][0]",
            "act = [a for a in sub.choices['replace']._actions if '--new-kind' in a.option_strings][0]",
            "out['choices'] = list(act.choices)",
            "print(json.dumps(out, ensure_ascii=False))",
        ])
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertIn("仮種", out["in_kinds"])
        self.assertEqual(out["human"], list(NAMES))
        self.assertEqual(out["choices"], list(NAMES))

    def _fake_only_observed(self, name="仮種", rule=None):
        from raiya.alaya import KindSpec

        return KindSpec(
            name=name, guide=None, index_limit=0, index_classes=("圓成實",), germination_conditions=1,
            user_form=False, user_span_form=False, settled_match=False, echo_new_guard=False,
            similarity_merge=False, horizontal_supersede=True, form_rule=rule, windows=frozenset({"observed"}),
        )

    def _engine(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        return engine.MemoryEngine(state_dir=tmp, new_life=False)

    def test_windows_of_the_five(self):
        got = {k.name: k.windows for k in alaya.KINDS}
        self.assertEqual(
            got,
            {"決定": HUMAN_AND_OBSERVED, "回避策": HUMAN_AND_OBSERVED, "所在": HUMAN_AND_OBSERVED,
             "再開点": frozenset({"human"}), "性向": HUMAN_AND_OBSERVED, "試行": frozenset({"observed"})},
        )
        for k in alaya.KINDS:
            self.assertIs(type(k.windows), frozenset, k.name)

    def test_guided_kinds_are_human_kinds(self):
        for k in alaya.KINDS:
            if k.guide is not None:
                self.assertIn("human", k.windows, k.name)
        for name in alaya.GUIDED_KINDS:
            self.assertIn(name, alaya.HUMAN_KINDS)
        self.assertIs(type(alaya.HUMAN_KINDS), tuple)
        self.assertEqual(alaya.HUMAN_KINDS, NAMES)

    def test_refusal_text_and_window_names(self):
        self.assertEqual(alaya.WINDOW_HUMAN, "human")
        self.assertEqual(alaya.WINDOW_OBSERVED, "observed")
        self.assertEqual(alaya.KIND_WINDOW_REFUSED.format("再開点", "観測の往復"), "kind 再開点 は観測の往復の窓では植えない")
        self.assertEqual(alaya.OBSERVED_NO_RESUME, alaya.KIND_WINDOW_REFUSED.format("再開点", "観測の往復"))
        obs = [ObservedTurn("", "a", "b")]
        self.assertEqual(alaya._kind_window_refusal("再開点", obs), alaya.OBSERVED_NO_RESUME)
        self.assertIsNone(alaya._kind_window_refusal("再開点", [Turn("x", "")]))
        for name in NAMES:
            self.assertIsNone(alaya._kind_window_refusal(name, [Turn("x", "")]), name)
        for name in ("決定", "回避策", "所在", "性向"):
            self.assertIsNone(alaya._kind_window_refusal(name, obs), name)
        with mock.patch.object(alaya, "KINDS", alaya.KINDS + (self._fake_only_observed(),)):
            self.assertEqual(
                alaya._kind_window_refusal("仮種", [Turn("x", "")]),
                alaya.KIND_WINDOW_REFUSED.format("仮種", "人との往復"),
            )
            self.assertIsNone(alaya._kind_window_refusal("仮種", obs))

    def test_fake_observed_only_kind_refused_in_human_window(self):
        eng = self._engine()
        prop = {"kind": "仮種", "action": "new", "content": "仮種 の話", "conditions": ["仮種"], "polarity": "無記",
                "evidence": [{"source": "user", "span": "仮種 の話"}]}
        with mock.patch.object(alaya, "KINDS", alaya.KINDS + (self._fake_only_observed(),)):
            before = len(eng.alaya.list_seeds())
            r = eng.imprint([Turn("仮種 の話 /tmp/a", "")], [prop], project="/tmp/proj")[0]
            self.assertEqual(r["decision"], "reject", r)
            self.assertIn(alaya.KIND_WINDOW_REFUSED.format("仮種", "人との往復"), r["reason"])
            self.assertEqual(len(eng.alaya.list_seeds()), before)

    def test_unknown_kind_still_gets_valid_kinds_reason(self):
        human = [Turn("x", "")]
        self.assertIsNone(alaya._kind_window_refusal("無い", human))
        self.assertIsNone(alaya._kind_window_refusal(["決定"], human))
        self.assertIsNone(alaya._kind_window_refusal(["決定"], [ObservedTurn("", "a", "b")]))
        eng = self._engine()
        prop = {"kind": "無い", "action": "new", "content": "x の話", "conditions": ["x"], "polarity": "無記",
                "evidence": [{"source": "user", "span": "x の話"}]}
        r = eng.imprint([Turn("x の話 /tmp/a", "")], [prop], project="/tmp/proj")[0]
        self.assertEqual(r["decision"], "reject", r)
        self.assertIn("VALID_KINDS", r["reason"])

    def test_missing_kind_is_read_as_the_default_kind(self):
        # kind が None (欄なし) は DEFAULT_KIND の行で見る: 表で 性向 の窓を絞れば、欄なしの提案も同じ窓で却下になる。
        rows = tuple(
            k._replace(windows=frozenset({"human"})) if k.name == alaya.DEFAULT_KIND else k for k in alaya.KINDS
        )
        obs = [ObservedTurn("", "a", "b")]
        self.assertIsNone(alaya._kind_window_refusal(None, obs))
        with mock.patch.object(alaya, "KINDS", rows):
            self.assertEqual(
                alaya._kind_window_refusal(None, obs), alaya.KIND_WINDOW_REFUSED.format(alaya.DEFAULT_KIND, "観測の往復")
            )
            self.assertIsNone(alaya._kind_window_refusal(None, [Turn("x", "")]))

    def test_resume_point_refused_in_observed_window(self):
        eng = self._engine()
        turn = ObservedTurn("", "検査を流した", "NEXT: 設計書の見直し")
        prop = {"kind": "再開点", "action": "new", "content": "次 = 設計書の見直し。", "conditions": ["設計書"],
                "polarity": "無記", "evidence": [{"source": "assistant", "span": "NEXT: 設計書の見直し"}]}
        r = eng.imprint([turn], [prop], project="/tmp/proj")[0]
        self.assertEqual(r["decision"], "reject", r)
        self.assertIn(alaya.OBSERVED_NO_RESUME, r["reason"])
        self.assertEqual(eng.alaya.list_seeds(), [])

    def test_raw_kind_is_checked_before_it_is_read_as_another_kind(self):
        # 好みの文末の 再開点 は、読み替えると 性向 になって植わる。観測の窓では、読み替えの前の字で却下する。
        eng = self._engine()
        turn = ObservedTurn("", "検査を流した", "NEXT: 設計書の見直し")
        content = "次 = 設計書の見直しをしてほしい。"
        self.assertTrue(alaya._has_preference_suffix(content))
        prop = {"kind": "再開点", "action": "new", "content": content, "conditions": ["設計書"],
                "polarity": "無記", "evidence": [{"source": "assistant", "span": "NEXT: 設計書の見直し"}]}
        r = eng.imprint([turn], [prop], project="/tmp/proj")[0]
        self.assertEqual(r["decision"], "reject", r)
        self.assertIn(alaya.OBSERVED_NO_RESUME, r["reason"])
        self.assertEqual(eng.alaya.list_seeds(), [])

    def test_read_as_kind_is_checked_after_the_reading(self):
        # 生の kind (仮種) は観測の窓で許されるが、形の関数で 性向 に下がる。表で 性向 を人の窓だけにすれば、読み替えた後の kind で却下になる。
        eng = self._engine()
        from raiya.alaya import KindSpec

        fake = KindSpec(
            name="仮種", guide=None, index_limit=0, index_classes=("圓成實",), germination_conditions=1,
            user_form=False, user_span_form=False, settled_match=False, echo_new_guard=False,
            similarity_merge=False, horizontal_supersede=True, form_rule=lambda spans, window: "仮種 の形が無い", windows=HUMAN_AND_OBSERVED,
        )
        rows = tuple(
            k._replace(windows=frozenset({"human"})) if k.name == alaya.DEFAULT_KIND else k for k in alaya.KINDS
        ) + (fake,)
        turn = ObservedTurn("", "検査を流した", "wrote /tmp/x/out.csv")
        prop = {"kind": "仮種", "action": "new", "content": "出力は /tmp/x/out.csv", "conditions": ["out.csv"],
                "polarity": "無記", "evidence": [{"source": "assistant", "span": "/tmp/x/out.csv"}]}
        with mock.patch.object(alaya, "KINDS", rows):
            r = eng.imprint([turn], [prop], project="/tmp/proj")[0]
        self.assertEqual(r["decision"], "reject", r)
        self.assertIn(alaya.KIND_WINDOW_REFUSED.format(alaya.DEFAULT_KIND, "観測の往復"), r["reason"])
        self.assertEqual(eng.alaya.list_seeds(), [])

    def test_plant_precheck_refuses_a_kind_the_human_window_does_not_allow(self):
        window = [Turn("仮種 の話 /tmp/a", "")]
        prop = {"kind": "仮種", "action": "new", "content": "仮種 の話", "conditions": ["仮種"], "polarity": "無記",
                "evidence": [{"source": "user", "span": "仮種 の話"}]}
        with mock.patch.object(alaya, "KINDS", alaya.KINDS + (self._fake_only_observed(),)):
            reason = alaya.plant_precheck(window, prop)
        self.assertEqual(reason, alaya.KIND_WINDOW_REFUSED.format("仮種", "人との往復"))
        # 人の窓で許す種類は、これまでどおり None (植わる)。
        ok = dict(prop, kind="所在")
        self.assertIsNone(alaya.plant_precheck(window, ok))

    def test_correct_cli_choices_are_human_kinds(self):
        from raiya import correct_cli

        parser = correct_cli._build_parser()
        sub = [a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction"][0]
        replace = sub.choices["replace"]
        action = [a for a in replace._actions if "--new-kind" in a.option_strings][0]
        self.assertEqual(tuple(action.choices), alaya.HUMAN_KINDS)
        self.assertEqual(tuple(action.choices), NAMES)


# 表 EXPECTED_KIND_LITERAL_SITES: 今の raiya/ の関数の中にある、kind の字 (VALID_KINDS のどれかと等しい str 定数) の所。
# 行は (ファイル, 囲む関数の名, 字, 回数, 注)。注の「§5.5 ○○」は設計書 §5.5 の表の行 (種類) と中身の分け。
# 新しい普通の種類は、ここに行を増やさないのが正しい。行が増える・減る・回数が変わるときは、この表を見て直す。
# この lint が見ない所 (表に無いのは数え落としではない):
#   - 関数の外 (モジュール直下・クラスの本体直下) の lambda や内包の中の字。`KINDS` の行に書く form_rule の lambda もここ。
#   - `DEFAULT_KIND` などの名を通した比べ。§5.5 の 性向 の行のうち、上げ・注入しない既定・注入するときの上限の 3 件は
#     名で書かれているので、ここには出ない (alaya.py の DEFAULT_KIND を使う所)。
_KIND_LITERAL_SITE_ROWS = (
    # --- 決定 (§5.5 決定: 値の食い違い・部分交代・承認の対・疑・推量) ---
    ("alaya.py", "form_in_user_evidence", "決定", 1, "§5.5 決定: 印の表 (form_in_user_evidence)"),
    ("alaya.py", "form_in_user_evidence.holds", "決定", 1, "§5.5 決定: 疑の文 (form_in_user_evidence の内側)"),
    ("alaya.py", "topic_outside_quotes", "決定", 1, "§5.5 決定: 札 話題は引用の外から"),
    ("alaya.py", "_value_carriers", "決定", 1, "§5.5 決定: 値の食い違い (_value_carriers)"),
    ("alaya.py", "_twin_shadows", "決定", 1, "§5.5 決定: 双子の影 (_twin_shadows)"),
    ("alaya.py", "_ratified_components", "決定", 1, "§5.5 決定: 承認の対 (SPA)"),
    ("alaya.py", "_ratified_components_by_span", "決定", 1, "§5.5 決定: 承認の対 (SPA)"),
    ("alaya.py", "doubt_judgement", "決定", 1, "§5.5 決定: 疑"),
    ("alaya.py", "conjecture_only", "決定", 1, "§5.5 決定: 推量"),
    ("alaya.py", "approval_only", "決定", 1, "§5.5 決定: 承認の対"),
    ("alaya.py", "_resolve_kind", "決定", 1, "§5.5 決定: 決定 の形と承認の対"),
    ("alaya.py", "_promote_disposition", "決定", 2, "§5.5 決定: 性向 からの上げ"),
    ("alaya.py", "_match_echo", "決定", 1, "§5.5 決定: 承認の対の項"),
    ("alaya.py", "vd_of", "決定", 1, "§5.5 決定: 値の食い違い (VD)"),
    # --- 回避策 (§5.5 回避策: 原因 → 回避) ---
    ("alaya.py", "form_in_user_evidence", "回避策", 1, "§5.5 回避策: form_in_user_evidence"),
    ("alaya.py", "_resolve_kind", "回避策", 2, "§5.5 回避策: 原因の印と対"),
    ("alaya.py", "_promote_disposition", "回避策", 1, "§5.5 回避策: 自述の入口"),
    # --- 所在 (§5.5 所在: 在処の形と休眠) ---
    ("alaya.py", "form_in_user_spans_for_kind", "所在", 2, "§5.5 所在: path・URL・区切りの語"),
    ("alaya.py", "_absent_local_paths", "所在", 1, "§5.5 所在: 休眠"),
    ("alaya.py", "_form_rejection", "所在", 1, "§5.5 所在: 理由の文の選び"),
    ("manas.py", "_mixed_heading", "所在", 1, "§5.5 所在: 處の見出し (manas)"),
    ("manas.py", "_place_only", "所在", 1, "§5.5 所在: 處の見出し (manas)"),
    # --- 性向 (§5.5 性向: 既定の種類) ---
    ("alaya.py", "form_in_user_spans_for_kind", "性向", 1, "§5.5 性向: 好みの印"),
    ("manas.py", "_mixed_heading", "性向", 1, "§5.5 性向: 混在の見出し (manas の _mixed_heading)"),
    # --- 再開点 (§5.5 再開点: 同じ project に 1 件、置き換えで入れ替わる) ---
    ("alaya.py", "_live_resume_point", "再開点", 1, "§5.5 再開点: _live_resume_point"),
    ("alaya.py", "plant_precheck", "再開点", 1, "§5.5 再開点: plant_precheck"),
    ("alaya.py", "_germination_verdicts", "再開点", 1, "§5.5 再開点: 発芽しない"),
    ("alaya.py", "resume_point", "再開点", 1, "§5.5 再開点: resume_point"),
    ("alaya.py", "_form_rejection", "再開点", 1, "§5.5 再開点: RP2b"),
    ("alaya.py", "_twin_applies", "再開点", 1, "§5.5 再開点: §3.2 (ii) の否定 (双子照合)"),
    ("alaya.py", "_choose_target", "再開点", 1, "§5.5 再開点: 1 件の特則"),
    ("alaya.py", "_supersede_target", "再開点", 3, "§5.5 再開点: §3.2 (ii) の否定 (supersede の守り 3)"),
    ("alaya.py", "_supersede_siblings", "再開点", 1, "§5.5 再開点: §3.2 (ii) の否定 (横断の部分交代)"),
    ("alaya.py", "_reinforce_target", "再開点", 1, "§5.5 再開点: §3.2 (ii) の否定 (D)"),
    ("alaya.py", "_withdrawn_gate_applies", "再開点", 1, "§5.5 再開点: §3.2 (ii) の否定 (取り下げ照合)"),
    ("alaya.py", "echoes_injection", "再開点", 1, "§5.5 再開点: §3.2 (ii) の否定 (R)"),
    ("alaya.py", "request_echo", "再開点", 1, "§5.5 再開点: §3.2 (ii) の否定 (R')"),
    ("manas.py", "_recency_tag", "再開点", 1, "§5.5 再開点: 時の札 (manas)"),
    ("manas.py", "_g_branch_applies", "再開点", 1, "§5.5 再開点: §3.2 (ii) の否定 (G の枝。§5.6 にも)"),
)
EXPECTED_KIND_LITERAL_SITES = collections.Counter()
for _file, _func, _lit, _n, _note in _KIND_LITERAL_SITE_ROWS:
    EXPECTED_KIND_LITERAL_SITES[(_file, _func, _lit)] += _n


def _kind_literal_sites_src(src, names):
    """src の関数の中にある、値が names のどれかと等しい str 定数 (ast.Constant) を数える lint。
    鍵は (囲む関数の名 (入れ子は . でつなぐ。クラスの名は含めない), 字)、値は回数。
    数えない: 関数の本体の最初の式の文 (docstring)、関数の外 (モジュール直下・クラスの本体直下)、字を含むだけの文字列。
    関数の既定の引数と decorator は、その関数の外で評価されるので外側の名で数える。"""
    out = collections.Counter()

    def visit(node, stack):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for outer in node.decorator_list + node.args.defaults + [d for d in node.args.kw_defaults if d is not None]:
                visit(outer, stack)
            inner = stack + [node.name]
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                body = body[1:]
            for stmt in body:
                visit(stmt, inner)
            return
        if stack and isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in names:
            out[(".".join(stack), node.value)] += 1
        for child in ast.iter_child_nodes(node):
            visit(child, stack)

    visit(ast.parse(src), [])
    return out


def _repo_py_files():
    """raiya/*.py と raiya/hooks/*.py (深い dir は無い)。相対 path の並び。"""
    out = []
    for sub in ("raiya", os.path.join("raiya", "hooks")):
        d = os.path.join(REPO_ROOT, sub)
        for name in sorted(os.listdir(d)):
            if name.endswith(".py"):
                out.append(os.path.join(sub, name))
    return out


class TestKindLiteralSites(unittest.TestCase):
    """関数の中の kind の字 (等しい str 定数) の所の数え。lint で、ここに無い字が増えると落ちる。"""

    def test_kind_literal_sites_are_exactly_these(self):
        found = collections.Counter()
        for rel in _repo_py_files():
            with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as f:
                src = f.read()
            base = rel[len("raiya" + os.sep):].replace(os.sep, "/")
            for (func, lit), n in _kind_literal_sites_src(src, alaya.VALID_KINDS).items():
                found[(base, func, lit)] += n
        # 差の鍵 (ファイル・関数・字) が切れずに出るように、2 方向に分けて比べる。
        self.assertEqual(dict(found - EXPECTED_KIND_LITERAL_SITES), {}, "現物にあって表に無い (または多い) 鍵")
        self.assertEqual(dict(EXPECTED_KIND_LITERAL_SITES - found), {}, "表にあって現物に無い (または少ない) 鍵")

    def test_detector_on_small_examples(self):
        names = ("決定", "回避策")
        count = _kind_literal_sites_src
        self.assertEqual(count('def f(k):\n    return k == "決定"\n', names), collections.Counter({("f", "決定"): 1}))
        # docstring だけの関数は数えない。
        self.assertEqual(count('def f():\n    "決定"\n', names), collections.Counter())
        self.assertEqual(count('def f():\n    """回避策"""\n    return 1\n', names), collections.Counter())
        # docstring の後の式は数える (最初の式だけが docstring)。
        self.assertEqual(count('def f():\n    "決定"\n    "決定"\n', names), collections.Counter({("f", "決定"): 1}))
        # 字を含むだけの文字列は数えない。
        self.assertEqual(count('def f():\n    return "決定 として受理"\n', names), collections.Counter())
        # モジュール直下は数えない。
        self.assertEqual(count('K = "決定"\ndef f():\n    return 1\n', names), collections.Counter())
        # names に無い字は数えない。
        self.assertEqual(count('def f(k):\n    return k == "性向"\n', names), collections.Counter())
        # 回数と、字ごとの鍵。
        self.assertEqual(
            count('def f(k):\n    return k == "決定" or k == "決定" or k == "回避策"\n', names),
            collections.Counter({("f", "決定"): 2, ("f", "回避策"): 1}),
        )
        # 入れ子の関数は . でつなぐ。外側の本体は外側の名、内側の本体は内側の名。
        src = 'def f():\n    def g():\n        return "決定"\n    return "回避策"\n'
        self.assertEqual(count(src, names), collections.Counter({("f.g", "決定"): 1, ("f", "回避策"): 1}))
        # メソッドの鍵はクラスの名を含めない。
        src = 'class C:\n    def m(self):\n        return "決定"\n'
        self.assertEqual(count(src, names), collections.Counter({("m", "決定"): 1}))
        # 内側の関数の docstring も数えない。
        src = 'def f():\n    def g():\n        "決定"\n    return g\n'
        self.assertEqual(count(src, names), collections.Counter())
        # 既定の引数は、その関数の外で評価される。モジュール直下なら数えず、関数の中なら外側の名で数える。
        self.assertEqual(count('def f(k="決定"):\n    return k\n', names), collections.Counter())
        src = 'def f():\n    def g(k="決定"):\n        return k\n    return g\n'
        self.assertEqual(count(src, names), collections.Counter({("f", "決定"): 1}))
        # decorator も、その関数の外で評価されるので外側の名で数える。
        src = 'def f():\n    @d("決定")\n    def g():\n        return 1\n    return g\n'
        self.assertEqual(count(src, names), collections.Counter({("f", "決定"): 1}))


UNKNOWN_KIND = "未来の種"


def _unknown_kind_seed(**over):
    seed = {
        "id": 1, "kind": UNKNOWN_KIND, "sansho": "依他起", "strength": 3, "content": "猫は外に出す",
        "conditions": ["猫", "外"], "polarity": "無記", "project": None, "superseded_by": None,
        "evidences": [{"source": "assistant", "span": "猫は外に出す", "turn": 0}], "history": [],
        "planted_at": 1, "last_fired": None, "fire_count": 0, "miss_streak": 0,
    }
    seed.update(over)
    return seed


class TestUnknownKindIsInert(unittest.TestCase):
    """B2: 列挙の外の kind の種子は、その字のまま読まれ、発芽・索引・統合の眺め・併合・強化・supersede に関わらない。
    欠けた kind・str でない kind は今までどおり 性向 (E8)。spec §7.3・§7.5・§11 B2。"""

    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = os.path.join(tmp, "state")
        os.makedirs(self.state)

    def _fresh_engine(self, seeds):
        """場面ごとに自作の tmp (mkdtemp + addCleanup) に state を書いて engine を作る。"""
        from raiya.snapshot import write_state

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        state = os.path.join(tmp, "state")
        os.makedirs(state)
        write_state(state, {"seeds": seeds, "alaya_meta": {"life": 3}})
        return engine.MemoryEngine(state_dir=state, new_life=False)

    def _engine(self, seeds=None):
        from raiya.snapshot import write_state

        write_state(self.state, {"seeds": seeds if seeds is not None else [_unknown_kind_seed()],
                                 "alaya_meta": {"life": 3}})
        return engine.MemoryEngine(state_dir=self.state, new_life=False)

    @staticmethod
    def _pair(kind):
        # 群は本文が似る員だけを畳むので、2 件の本文は似せる
        return [_unknown_kind_seed(kind=kind), _unknown_kind_seed(id=2, kind=kind, content="猫は外に出すよ")]

    def _seed(self, eng, seed_id=1):
        return [s for s in eng.inspect_seeds() if s["id"] == seed_id][0]

    def _disposition_proposal(self, action, target_id=None):
        return {"kind": "性向", "action": action, "target_id": target_id, "content": "猫は外に出す",
                "conditions": ["猫", "外"], "polarity": "無記",
                "evidence": [{"source": "assistant", "span": "猫は外に出す"}]}

    def _imprint(self, eng, proposal):
        from raiya import sansho

        return eng.imprint([sansho.Turn(user_text="猫の話", assistant_text="猫は外に出す")], [proposal], project=None)

    def test_seed_kind_reads_the_unknown_name_as_it_is(self):
        self.assertEqual(alaya.seed_kind({"kind": UNKNOWN_KIND}), UNKNOWN_KIND)
        self.assertEqual(alaya.seed_kind({"kind": "決定"}), "決定")

    def test_unknown_kind_does_not_germinate(self):
        eng = self._engine()
        self.assertEqual([s["id"] for s in eng.recall("猫 外", project=None)["seeds"]], [])
        explained = eng.explain_recall("猫 外", project=None)
        self.assertEqual([s["id"] for s in explained["germinated"]], [])
        rejected = [r for r in explained["germination_rejected"] if r["id"] == 1]
        self.assertEqual(len(rejected), 1)
        self.assertIn(alaya.GERMINATION_REASON_UNKNOWN_KIND, rejected[0]["reason"])
        self.assertEqual(alaya.GERMINATION_REASON_UNKNOWN_KIND, "未知の kind")
        self.assertEqual(rejected[0]["kind"], UNKNOWN_KIND)

    def test_unknown_kind_does_not_germinate_when_dispositions_are_injected(self):
        eng = self._engine()
        with mock.patch.dict(os.environ, {engine.INJECT_DISPOSITIONS_ENV: "1"}):
            self.assertEqual([s["id"] for s in eng.recall("猫 外", project=None)["seeds"]], [])
            rejected = [r for r in eng.explain_recall("猫 外", project=None)["germination_rejected"] if r["id"] == 1]
        self.assertIn(alaya.GERMINATION_REASON_UNKNOWN_KIND, rejected[0]["reason"])

    def test_unknown_kind_is_not_in_inject_or_consolidate_index(self):
        eng = self._engine()
        for env in ({}, {engine.INJECT_DISPOSITIONS_ENV: "1"}):
            with mock.patch.dict(os.environ, env):
                self.assertNotIn(1, [i["id"] for i in eng.recall("無関係な話", project=None)["index"]])
        verdicts = {id_: (ok, reason) for (seed, ok, reason) in eng.alaya._index_verdicts(None, "consolidate")
                    for id_ in [seed["id"]]}
        self.assertEqual(alaya.INDEX_REASON_UNKNOWN_KIND, "未知の kind")
        self.assertFalse(verdicts[1][0])
        self.assertIn(alaya.INDEX_REASON_UNKNOWN_KIND, verdicts[1][1])
        injected = {id_: (ok, reason) for (seed, ok, reason) in eng.alaya._index_verdicts(None, "inject")
                    for id_ in [seed["id"]]}
        self.assertFalse(injected[1][0])
        self.assertEqual(injected[1][1], alaya.INDEX_REASON_KIND_ZERO)

    def test_unknown_kind_is_not_in_consolidation_view(self):
        # 縁に当たる文でも related に出ず、群にも入らない (同じ字の 2 件は、対照の 決定 なら 1 群になる)。
        eng = self._engine(self._pair(UNKNOWN_KIND))
        view = eng.alaya.consolidation_view({None}, ["猫 外"])
        self.assertEqual(view["related"], [])
        self.assertEqual(view["related_total"], 0)
        self.assertEqual(view["groups"], [])
        self.assertEqual(view["groups_total"], 0)

    def test_known_kind_with_same_text_is_in_consolidation_view(self):
        # 対照: 同じ種子で kind だけ 決定 なら眺めに出る (上の除外が kind の字によることを示す)。
        eng = self._engine(self._pair("決定"))
        view = eng.alaya.consolidation_view({None}, ["猫 外"])
        self.assertEqual([s["id"] for s in view["related"]], [1, 2])
        self.assertEqual(view["groups_total"], 1)

    def test_disposition_proposal_never_merges_into_unknown_kind(self):
        eng = self._engine()
        before = self._seed(eng)
        self.assertEqual((before["strength"], len(before["evidences"])), (3, 1))
        # new: 同じ content・縁でも併合・強化されず、新しい種子が立つ。
        self._imprint(eng, self._disposition_proposal("new"))
        after = self._seed(eng)
        self.assertEqual((after["strength"], len(after["evidences"])), (3, 1))
        self.assertEqual(len(eng.inspect_seeds()), 2)
        self.assertEqual(self._seed(eng, 2)["kind"], "性向")

    def test_reinforce_proposal_never_touches_unknown_kind(self):
        eng = self._engine()
        self._imprint(eng, self._disposition_proposal("reinforce", 1))
        after = self._seed(eng)
        self.assertEqual((after["strength"], len(after["evidences"])), (3, 1))
        self.assertEqual(len(eng.inspect_seeds()), 2)

    def test_supersede_proposal_never_touches_unknown_kind(self):
        eng = self._engine()
        self._imprint(eng, self._disposition_proposal("supersede", 1))
        after = self._seed(eng)
        self.assertIsNone(after["superseded_by"])
        self.assertEqual((after["strength"], len(after["evidences"]), after["history"]), (3, 1, []))
        self.assertEqual(len(eng.inspect_seeds()), 2)

    def test_cross_supersede_never_reaches_unknown_kind(self):
        # 横断の supersede (同じ縁 2 語を共有する別の種子) の候補にも、列挙の外の kind は入らない。
        # 対照: 同じ種子が 性向 なら also_superseded に入る。
        for kind, expected in (("性向", [1]), (UNKNOWN_KIND, [])):
            with self.subTest(kind=kind):
                other = _unknown_kind_seed(id=2, kind="性向", content="猫は庭にいる")
                eng = self._fresh_engine([_unknown_kind_seed(kind=kind), other])
                proposal = self._disposition_proposal("supersede", 2)
                proposal.update(content="猫は外に出さない", evidence=[{"source": "assistant", "span": "猫は外に出さない"}])
                from raiya import sansho

                result = eng.imprint([sansho.Turn(user_text="猫の話", assistant_text="猫は外に出さない")], [proposal],
                                     project=None)
                self.assertEqual(result[0]["also_superseded"], expected)
                by_id = {s["id"]: s for s in eng.alaya.list_seeds()}
                self.assertEqual(by_id[1]["superseded_by"] is not None, bool(expected))
                self.assertEqual(by_id[1]["kind"], kind)

    def test_settled_match_never_uses_unknown_kind(self):
        # SC' (同 kind・同 project の 圓成實 と content 同一なら記録のみ) の相手にも、列挙の外の kind は入らない。
        # 対照: 同じ種子が 性向 なら記録のみ (新しい種子は立たない)。
        for kind, planted in (("性向", 1), (UNKNOWN_KIND, 2)):
            with self.subTest(kind=kind):
                eng = self._fresh_engine([_unknown_kind_seed(kind=kind, sansho="圓成實")])
                self._imprint(eng, self._disposition_proposal("new"))
                self.assertEqual(len(eng.alaya.list_seeds()), planted)
                self.assertEqual(self._seed(eng)["strength"], 3)

    def test_unknown_kind_global_group_is_not_counted(self):
        # recall の circles["global"] (④ の全域の群の件数) は、列挙の外の kind の群を数えない。対照: 決定 なら数える。
        for kind, expected in (("決定", [{"kind": "決定", "groups": 1, "seeds": 2}]), (UNKNOWN_KIND, [])):
            with self.subTest(kind=kind):
                seeds = [dict(s, sansho="圓成實") for s in self._pair(kind)]
                eng = self._fresh_engine(seeds)
                self.assertEqual(eng.recall("無関係な話", project="/p")["circles"]["global"], expected)

    def test_withdrawn_unknown_kind_does_not_block(self):
        # 取り下げ照合 (取り下げ中の種子と同じ content の提案は植えず記録のみ) の相手にも、列挙の外の kind は入らない。
        # 対照: 同じ種子が 性向 なら withdrawn_match == 1。
        record = {"by": "太郎", "at": "2026-12-14T00:00:00", "reason": "誤り", "ledger_ids": [], "spans": [],
                  "life": 1, "replaced_by": None}
        for kind, matched, count in (("性向", 1, 1), (UNKNOWN_KIND, None, 2)):
            with self.subTest(kind=kind):
                eng = self._fresh_engine([_unknown_kind_seed(kind=kind, withdrawn=dict(record))])
                result = self._imprint(eng, self._disposition_proposal("new"))
                self.assertEqual(result[0].get("withdrawn_match"), matched)
                self.assertEqual(len(eng.alaya.list_seeds()), count)

    def test_unknown_kind_forms_its_own_group(self):
        # 群は (kind, project) ごとに組む: 列挙の外の kind の種子は 性向 の種子と同じ群に入らない。
        # 対照: 両方 性向 なら同じ群。
        for kinds, grouped in (((UNKNOWN_KIND, "性向"), False), (("性向", "性向"), True)):
            with self.subTest(kinds=kinds):
                seeds = [_unknown_kind_seed(kind=kinds[0], sansho="圓成實"),
                         _unknown_kind_seed(id=2, kind=kinds[1], content="猫は外に出すよ", sansho="圓成實")]
                eng = self._fresh_engine(seeds)
                groups, by_seed = alaya._seed_groups_by_seed(eng.alaya.list_seeds())
                self.assertEqual([sorted(g["member_ids"]) for g in groups], [[1, 2]] if grouped else [])
                if not grouped:
                    self.assertEqual(by_seed, {})
                    self.assertIsNone(eng.alaya.group_of(1))
                    self.assertIsNone(eng.alaya.group_of(2))

    def test_missing_kind_still_reads_as_disposition(self):
        no_kind = _unknown_kind_seed()
        del no_kind["kind"]
        self.assertEqual(alaya.seed_kind(no_kind), "性向")
        self.assertEqual(alaya.seed_kind(_unknown_kind_seed(kind=3)), "性向")
        self.assertEqual(alaya.seed_kind(_unknown_kind_seed(kind=["決定"])), "性向")
        self.assertEqual(alaya.seed_kind(_unknown_kind_seed(kind=None)), "性向")
        eng = self._engine([no_kind, _unknown_kind_seed(id=2, kind=3)])
        counts = eng.audit()["kind_counts"]
        self.assertEqual(counts["性向"], 2)

    def test_audit_counts_unknown_kind_under_its_name(self):
        eng = self._engine()
        counts = eng.audit()["kind_counts"]
        self.assertEqual(counts[UNKNOWN_KIND], 1)
        self.assertEqual(counts["性向"], 0)
        for name in NAMES:
            self.assertIn(name, counts)
        self.assertEqual(sum(counts.values()), 1)

    def test_consolidate_prompt_never_shows_unknown_kind(self):
        # #102: 手で組んだ眺め (列挙の外の kind を含む) を渡しても、LLM に届く行は 性向 になる。
        bad = {"id": 7, "kind": UNKNOWN_KIND, "sansho": "圓成實", "content": "x", "conditions": ["x"]}
        view = {"related": [bad], "related_total": 1,
                "groups": [{"representative": 7, "rep": bad, "kind": UNKNOWN_KIND, "label": "x", "size": 2,
                            "project": None}],
                "groups_total": 1}
        prompt = engine._build_consolidate_prompt([], view)
        self.assertNotIn(UNKNOWN_KIND, prompt)
        self.assertEqual(prompt.count("#7 [性向] [圓成實] x"), 2)


from tests._same_as import assert_echo_group, assert_no_record_rule  # noqa: E402
from tests import test_request_span_echo as _rse  # noqa: E402


class TestRequestEchoNewNeverUsesUnknownKind(_rse._Base):
    """R'-new (依頼文の復唱の二重植え止め) の相手にも、列挙の外の kind の種子は入らない (B2)。
    足場は tests/test_request_span_echo.py の EX2。対照: 同じ種子が 決定 なら echo_match == sid。"""

    def _run_new(self, kind):
        store, sid = self._plant(_rse.EX2)
        if kind != "決定":
            seed = [s for s in store.state["seeds"] if s["id"] == sid][0]
            seed["kind"] = kind
        p = self._prop(_rse.REQ2, _rse.ECHO2, ["夜間バッチ", "実行時刻"],
                       content=_rse.EX2["content"], action="new")
        return self._run(_rse.REQ2, _rse.ECHO2, p, store=store, sid=sid), store, sid

    def test_known_kind_is_the_echo_target(self):
        r, store, sid = self._run_new("決定")
        assert_echo_group(self, store, r, sid, 2)

    def test_unknown_kind_is_not_the_echo_target(self):
        r, store, sid = self._run_new(UNKNOWN_KIND)
        assert_no_record_rule(self, r)
        self.assertTrue(r["is_new"])
        self.assertEqual(len(store.list_seeds()), 2)


from raiya.ledger import LedgerTurn  # noqa: E402
from tests._state_fixture import alaya_store_at  # noqa: E402
from tests.test_withdrawal import _seed as _wd_seed, _write_state as _wd_write_state  # noqa: E402


class TestUnknownKindOnTheAlayaLayer(unittest.TestCase):
    """B2 の裁定 (2026-12-14): EC2'・双子の影・空の字は「今の挙動のまま」。その挙動を固定する (alaya を直に呼ぶ)。"""

    SPAN = "設定は config.yaml に置く"

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"RAIYA_CONFIG": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _store(self, seeds):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        state = os.path.join(tmp, "state")
        _wd_write_state(state, seeds, life=1)
        return alaya_store_at(os.path.join(state, "alaya.json"), os.path.join(state, "imprint_log.json"))

    def test_ec2_echo_with_unknown_kind_injected(self):
        # EC2' (注入済みの種子を assistant だけが言い直した提案は植えず記録のみ) は、相手の kind を見ない。
        # 未知の kind でも 決定 (提案の kind と違う) でも EC2' を通り、echo_match == 1・植わらない・種子は不変。
        # 性向 (提案と同じ kind) も同じ: 名指しなしは併合しないので併合の経路の R は通らない (spec 2026-12-23-one-saying-one-seed-impl §9.2)。
        for kind, note in ((UNKNOWN_KIND, alaya._EC2_NOTE), ("決定", alaya._EC2_NOTE), ("性向", alaya._EC2_NOTE)):
            with self.subTest(kind=kind):
                seed = _wd_seed(1, ["配置", "場所"], kind=kind, content=self.SPAN, project=None,
                                sansho_class="依他起", strength=2,
                                evidences=[{"source": "assistant", "span": self.SPAN}])
                store = self._store([seed])
                before = copy.deepcopy(store.get_by_ids([1])[0])
                win = [LedgerTurn(user_text="質問", assistant_text=self.SPAN + " 配置 場所", id=0, project=None)]
                proposal = {"content": self.SPAN, "conditions": ["配置", "場所"], "polarity": "無記", "kind": "性向",
                            "evidence": [{"source": "assistant", "span": self.SPAN}]}
                r = store.imprint(win, proposal, injected_by_turn={0: {1}})
                self.assertEqual(r.get("echo_match"), 1, r)
                self.assertIn(note.format(1), r["reason"])
                self.assertEqual(len(store.list_seeds()), 1)
                self.assertEqual(store.get_by_ids([1])[0], before)

    def test_unknown_kind_does_not_shadow_disposition_twin(self):
        # 双子の影 (同 kind の圓成實 E が同じ縁を共有する依他起 H を隠す): 列挙の外の kind の E は 性向 の H を隠さない。
        # 対照: E も 性向 なら H は E に隠される。
        for e_kind, shadowed in ((UNKNOWN_KIND, False), ("性向", True)):
            with self.subTest(e_kind=e_kind):
                e = _wd_seed(1, ["配置", "場所"], kind=e_kind, content=self.SPAN, project=None)
                h = _wd_seed(2, ["配置", "場所"], kind="性向", content=self.SPAN, project=None,
                             sansho_class="依他起", strength=2)
                shadows = alaya._twin_shadows([e, h])
                self.assertEqual(shadows, {id(h): 1} if shadowed else {})

    def test_empty_string_kind_is_an_unknown_kind(self):
        # `""` は str なので列挙の外の字として読む (発芽しない)。欠けた kind・None・str でない kind は 性向 のまま
        # (test_missing_kind_still_reads_as_disposition)。境は「str かどうか」。
        self.assertEqual(alaya.seed_kind({"kind": ""}), "")
        self.assertEqual(alaya.seed_kind({}), "性向")
        self.assertEqual(alaya.seed_kind({"kind": None}), "性向")
        self.assertEqual(alaya.seed_kind({"kind": 0}), "性向")
        seed = _wd_seed(1, ["猫", "外"], kind="", content="猫は外に出す", project=None, sansho_class="依他起", strength=3)
        store = self._store([seed])
        verdicts = {v[0]["id"]: v for v in store._germination_verdicts("猫 外", project=None)}
        self.assertFalse(verdicts[1][1])
        self.assertEqual(verdicts[1][2], alaya.GERMINATION_REASON_UNKNOWN_KIND)


if __name__ == "__main__":
    unittest.main()
