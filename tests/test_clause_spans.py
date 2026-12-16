"""`alaya._clause_spans` (整理 1 段目 F・挙動不変) の pin。文を句に切る純関数: 区切りの字は引数、桁区切りの `,` は切らない、
区切りの後の空白は飛ばす、空の句は作らない。LLM も tmp も使わない。"""
import os
import sys
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)

from raiya import alaya  # noqa: E402


def _cut(text, seps):
    return [text[a:b] for a, b in alaya._clause_spans(text, 0, len(text), seps)]


class TestClauseSpans(unittest.TestCase):
    def test_two_separator_sets(self):
        text = "甲、乙,丙・丁"
        self.assertEqual(_cut(text, "、,"), ["甲", "乙", "丙・丁"])
        self.assertEqual(_cut(text, "、,・"), ["甲", "乙", "丙", "丁"])

    def test_digit_group_comma_is_not_a_cut(self):
        self.assertEqual(_cut("1,000件、2,500件", "、,"), ["1,000件", "2,500件"])
        # 片側だけ数字・両側が数字でない `,` は切る
        self.assertEqual(_cut("a,1", "、,"), ["a", "1"])
        self.assertEqual(_cut("1,a", "、,"), ["1", "a"])

    def test_digit_comma_at_range_edge_is_cut(self):
        # 区間 [lo, hi) の端では隣を見ない (i > lo ∧ i + 1 < hi)。区間の外の数字は数えない
        text = "1,2"
        self.assertEqual([text[a:b] for a, b in alaya._clause_spans(text, 1, 3, "、,")], ["2"])
        self.assertEqual([text[a:b] for a, b in alaya._clause_spans(text, 0, 2, "、,")], ["1"])

    def test_whitespace_after_separator_is_skipped(self):
        self.assertEqual(_cut("甲、  乙, \t丙", "、,"), ["甲", "乙", "丙"])
        text = "甲、  乙"
        self.assertEqual(alaya._clause_spans(text, 0, len(text), "、,"), [(0, 1), (4, 5)])

    def test_edges_and_empty_clauses(self):
        self.assertEqual(_cut("、甲、", "、,"), ["甲"])
        self.assertEqual(_cut("甲、、乙", "、,"), ["甲", "乙"])
        self.assertEqual(_cut("、、", "、,"), [])
        self.assertEqual(_cut("甲乙", "、,"), ["甲乙"])
        self.assertEqual(alaya._clause_spans("", 0, 0, "、,"), [])

    def test_range_offsets(self):
        text = "前。甲、乙。後"
        self.assertEqual(alaya._clause_spans(text, 2, 6, "、,"), [(2, 3), (4, 6)])


if __name__ == "__main__":
    unittest.main()
