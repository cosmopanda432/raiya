"""種子の種類 (kind) の表 `KINDS` (A1・挙動不変) の pin。
spec: MyDocuments/raiya/docs/superpowers/specs/2026-12-14-seed-kind-registry-design.md §5・§6・§11 A1。LLM は使わない。

前半 (TestHeadIdentity) は HEAD a602e92 の今の振る舞いの写しで、表の有無に依らず通る。
後半 (TestKindTable) は表 `KINDS`・導く眺め・`kind_spec`・`form_rule` の口を確かめる。
テストが消すのは `tempfile.mkdtemp()` で自作した dir だけ (`addCleanup(shutil.rmtree, tmp)`)。
"""
import ast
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
        self.assertEqual(alaya.VALID_KINDS, NAMES)
        self.assertEqual(alaya.INDEX_KIND_LIMITS, {"決定": 10, "回避策": 10, "所在": 10, "再開点": 0, "性向": 0})
        self.assertEqual(
            alaya.INJECTION_INDEX_CLASSES_BY_KIND,
            {"決定": BOTH, "回避策": BOTH, "所在": BOTH, "再開点": BOTH, "性向": ("圓成實",)},
        )
        self.assertEqual(alaya.DISPOSITION_GERMINATION_CONDITIONS, 2)
        self.assertEqual([alaya._needed_conditions(k) for k in alaya.VALID_KINDS], [1, 1, 1, 1, 2])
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
                "user_span_form", "settled_match", "echo_new_guard", "similarity_merge", "form_rule",
            ),
        )
        rows = [
            (k.name, k.index_limit, k.index_classes, k.germination_conditions, k.user_form, k.user_span_form,
             k.settled_match, k.echo_new_guard, k.similarity_merge, k.form_rule)
            for k in KINDS
        ]
        self.assertEqual(
            rows,
            [
                ("決定", 10, BOTH, 1, True, False, True, True, True, None),
                ("回避策", 10, BOTH, 1, True, False, True, True, True, None),
                ("所在", 10, BOTH, 1, False, True, False, False, True, None),
                ("再開点", 0, BOTH, 1, False, False, False, False, True, None),
                ("性向", 0, ("圓成實",), 2, False, True, True, False, True, None),
            ],
        )
        guides = _head_guides()
        self.assertEqual({k.name: k.guide for k in KINDS}, guides)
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
        self.assertEqual(alaya.SIMILARITY_MERGE_KINDS, alaya.VALID_KINDS)
        self.assertEqual(alaya.GUIDED_KINDS, alaya.VALID_KINDS)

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
            similarity_merge=False, form_rule=None,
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
            similarity_merge=False, form_rule=rule,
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
            "echo_new_guard=False, similarity_merge=True, form_rule=None),"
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
        self.assertEqual(out["limits"], {"決定": 10, "回避策": 10, "所在": 10, "再開点": 0, "性向": 0, "仮種": 1})
        self.assertEqual(
            out["classes"],
            {"決定": list(BOTH), "回避策": list(BOTH), "所在": list(BOTH), "再開点": list(BOTH),
             "性向": ["圓成實"], "仮種": list(BOTH)},
        )
        self.assertEqual(out["needed"], [1, 1, 1, 1, 2, 1])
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

    def test_similarity_merge_false_row_is_not_merged_but_still_guarded(self):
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
                "echo_new_guard=False, similarity_merge=%s, form_rule=None)," % (name, merge),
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
            "    return {'decision': r['decision'], 'is_new': r['is_new'], 'withdrawn_match': r.get('withdrawn_match'),",
            "            'id': seed.get('id'), 'strength': seed.get('strength')}",
            "out = {}",
            "out['a1'] = plant('仮種A', 1)",
            "out['a2'] = plant('仮種A', 2)",
            "out['b1'] = plant('仮種B', 1)",
            "out['b2'] = plant('仮種B', 2)",
            "out['seeds'] = [[s['id'], s['kind'], s['strength']] for s in eng.inspect_seeds()]",
            "eng.withdraw_seed(out['b1']['id'], '太郎', '誤り', spans=['仮種B の件'])",
            "out['b3'] = plant('仮種B', 3)",
            "out['seeds_after'] = [[s['id'], s['kind']] for s in eng.inspect_seeds()]",
            "print(json.dumps(out, ensure_ascii=False))",
        ])
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        # similarity_merge が真の行: 同趣旨の 2 回目は併合され、種子は 1 つで強度が上がる。
        self.assertTrue(out["a1"]["is_new"])
        self.assertFalse(out["a2"]["is_new"])
        self.assertEqual(out["a2"]["id"], out["a1"]["id"])
        self.assertEqual(out["a2"]["strength"], 2)
        # 偽の行: 併合されず、2 回目も新しい種子になる。
        self.assertTrue(out["b1"]["is_new"])
        self.assertTrue(out["b2"]["is_new"])
        self.assertNotEqual(out["b2"]["id"], out["b1"]["id"])
        self.assertEqual(out["b2"]["strength"], 1)
        self.assertEqual(sorted(s[1] for s in out["seeds"]), ["仮種A", "仮種B", "仮種B"])
        # 偽の行でも、取り下げ照合の門番は効く: 取り下げた種子と同趣旨の提案は植わらない。
        self.assertEqual(out["b3"]["decision"], "取り下げ照合")
        self.assertEqual(out["b3"]["withdrawn_match"], out["b1"]["id"])
        self.assertIsNone(out["b3"]["id"])
        self.assertEqual(sorted(s[1] for s in out["seeds_after"]), ["仮種A", "仮種B"])


if __name__ == "__main__":
    unittest.main()
