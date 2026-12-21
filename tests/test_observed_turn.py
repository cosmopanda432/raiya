import ast
import dataclasses
import glob
import os
import sys
import unittest

os.environ["RAIYA_CONFIG"] = ""

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from raiya import sansho  # noqa: E402
from raiya.ledger import LedgerTurn  # noqa: E402
from raiya.sansho import OBSERVATION_MAX_CHARS, ObservedTurn, Turn  # noqa: E402


class TestObservedTurnType(unittest.TestCase):
    def test_rejects_nonempty_user_text(self):
        with self.assertRaises(ValueError):
            ObservedTurn(user_text="x", assistant_text="a", observation_text="o")

    def test_allows_blank_observation_and_replace(self):
        t = ObservedTurn("", "a", "o")
        blank = dataclasses.replace(t, user_text="", assistant_text="", observation_text="")
        self.assertEqual(blank.observation_text, "")

    def test_rejects_too_long_observation(self):
        self.assertEqual(OBSERVATION_MAX_CHARS, 8000)
        ObservedTurn("", "a", "a" * OBSERVATION_MAX_CHARS)
        with self.assertRaises(ValueError):
            ObservedTurn("", "a", "a" * (OBSERVATION_MAX_CHARS + 1))

    def test_rejects_bad_types(self):
        with self.assertRaises(TypeError):
            ObservedTurn("", "a", "o", observation_ref=1)
        with self.assertRaises(TypeError):
            ObservedTurn("", "a", "o", project=1)
        with self.assertRaises(TypeError):
            ObservedTurn("", "a", observation_text=None)


def _proposal(span, conditions, source="user"):
    return {
        "content": "c",
        "conditions": conditions,
        "evidence": [{"source": source, "span": span}],
    }


class TestObservedWindow(unittest.TestCase):
    def test_span_only_in_observation_is_tashiki(self):
        window = [ObservedTurn("", "テストを走らせた", "FAILED test_parse - KeyError: 'x'")]
        r = sansho.evaluate_proposal(_proposal("KeyError: 'x'", ["test_parse"]), window)
        self.assertEqual(r["sansho"], "依他起")
        self.assertIs(r["spans"][0]["observed"], True)

    def test_observed_window_never_enseijitsu(self):
        window = [ObservedTurn("", "FAILED test_parse を見た", "FAILED test_parse - KeyError: 'x'")]
        r = sansho.evaluate_proposal(_proposal("FAILED test_parse", ["test_parse"]), window)
        self.assertEqual(r["sansho"], "依他起")
        self.assertEqual(r["decision"], "依他起")

    def test_observed_judged_at_turn_index(self):
        window = [ObservedTurn("", "X を見た", "o1"), ObservedTurn("", "a2", "結果 X")]
        r = sansho.evaluate_proposal(_proposal("X", ["結果"]), window)
        self.assertEqual(r["spans"][0]["turn_index"], 0)
        self.assertNotIn("observed", r["spans"][0])
        # 対の入力: 往復 0 の assistant に X が無ければ、往復 1 の観測で判定される。
        window = [ObservedTurn("", "見た", "o1"), ObservedTurn("", "a2", "結果 X")]
        r = sansho.evaluate_proposal(_proposal("X", ["結果"]), window)
        self.assertEqual(r["spans"][0]["turn_index"], 1)
        self.assertIs(r["spans"][0]["observed"], True)

    def test_condition_grounded_only_in_observation(self):
        window = [ObservedTurn("", "走らせた", "FAILED test_parse")]
        r = sansho.evaluate_proposal(_proposal("走らせた", ["test_parse"], "assistant"), window)
        self.assertEqual(r["grounded_conditions"], ["test_parse"])

    def test_no_concatenation_across_texts(self):
        window = [ObservedTurn("", "xxab", "cdyy")]
        self.assertEqual(sansho.classify_in_turn("bc", window[0]), "遍計所執")
        self.assertFalse(sansho.observed_in_turn("bc", window[0]))
        r = sansho.evaluate_proposal(_proposal("bc", ["xx"]), window)
        self.assertEqual(r["sansho"], "遍計所執")

    def test_conditions_not_concatenated_across_texts(self):
        window = [ObservedTurn("", "xxab", "cdyy")]
        r = sansho.evaluate_proposal(_proposal("xx", ["bc"], "assistant"), window)
        self.assertEqual(r["grounded_conditions"], [])

    def test_mixed_window_raises(self):
        with self.assertRaises(TypeError):
            sansho.as_window([Turn("u", "a"), ObservedTurn("", "a", "o")])

    def test_mixed_ledger_and_observed_window_raises(self):
        with self.assertRaises(TypeError):
            sansho.as_window([LedgerTurn("u", "a"), ObservedTurn("", "a", "o")])

    def test_plain_turn_spans_have_no_observed_key(self):
        window = [Turn("u 発話 abc", "a 応答 def")]
        r = sansho.evaluate_proposal(_proposal("def", ["abc"], "assistant"), window)
        self.assertNotIn("observed", r["spans"][0])
        self.assertEqual(set(r["spans"][0]), {"source", "span", "sansho", "turn_index"})

    def test_escape_codes_not_stripped(self):
        window = [ObservedTurn("", "走らせた", "\x1b[31mFAILED\x1b[0m test_parse")]
        r = sansho.evaluate_proposal(_proposal("FAILED", ["test_parse"]), window)
        self.assertEqual(r["spans"][0]["sansho"], "依他起")
        r = sansho.evaluate_proposal(_proposal("FAILED test_parse", ["test_parse"]), window)
        self.assertEqual(r["spans"][0]["sansho"], "遍計所執")


@dataclasses.dataclass(frozen=True)
class _AttrTurn(Turn):
    """Turn の子だが ObservedTurn の子ではない。observation_text の欄だけ持つ。"""

    observation_text: str = ""


class TestOnlyObservedTurnIsRead(unittest.TestCase):
    def test_non_observed_subclass_with_attribute_is_not_observed(self):
        t = _AttrTurn(user_text="u", assistant_text="a", observation_text="FAILED test_parse")
        r = sansho.evaluate_proposal(_proposal("FAILED", ["u"]), [t])
        self.assertEqual(r["sansho"], "遍計所執")
        self.assertNotIn("observed", r["spans"][0])
        self.assertIs(sansho.observed_in_turn("FAILED", t), False)
        self.assertEqual(sansho.classify_in_turn("FAILED", t), "遍計所執")

    def test_condition_not_grounded_in_non_observed_attribute(self):
        t = _AttrTurn(user_text="u", assistant_text="走らせた", observation_text="FAILED test_parse")
        r = sansho.evaluate_proposal(_proposal("走らせた", ["test_parse"], "assistant"), [t])
        self.assertEqual(r["grounded_conditions"], [])

    def test_duck_object_is_not_observed(self):
        import types

        obj = types.SimpleNamespace(user_text="", assistant_text="a", observation_text="FAILED")
        self.assertIs(sansho.observed_in_turn("FAILED", obj), False)
        self.assertEqual(sansho.classify_in_turn("FAILED", obj), "遍計所執")


class TestHooksAndMcpDoNotUseObservedTurn(unittest.TestCase):
    def test_observed_turn_not_referenced_by_hooks_or_mcp(self):
        from raiya.sansho import ObservedTurn as imported  # noqa: F401

        paths = sorted(glob.glob(os.path.join(ROOT, "raiya", "hooks", "*.py")))
        paths.append(os.path.join(ROOT, "raiya", "mcp_server.py"))
        self.assertGreater(len(paths), 1)
        for path in paths:
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            count = 0
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id == "ObservedTurn":
                    count += 1
                elif isinstance(node, ast.Attribute) and node.attr == "ObservedTurn":
                    count += 1
                elif isinstance(node, ast.alias) and node.name.split(".")[-1] == "ObservedTurn":
                    count += 1
            self.assertEqual(count, 0, path)


if __name__ == "__main__":
    unittest.main()
