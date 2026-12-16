"""`manas._g_branch_parts` (整理 1 段目 J・挙動不変) の pin。G の枝の 5 つの形 (混在の見出し・承認だけ・推量・一部問い・既定) で、
① (`_seed_line_parts`) と ③ (`_render_index_line_base`) が同じ部品から作られ、字の違いは括弧の前の空白 1 つだけであること、
札 `_doubt_tag` の判定が種子ごとに 1 回であること。LLM も tmp も使わない。"""
import os
import sys
import unittest
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, REPO_ROOT)

from raiya import manas  # noqa: E402


def _ev(source, span, ledger_id=3):
    return {"source": source, "span": span, "life": 1, "ledger_id": ledger_id}


def _seed(**kw):
    d = {"id": 1, "kind": "決定", "content": "Celery を採用", "strength": 2, "sansho": "圓成實",
         "conditions": ["Celery"], "evidences": []}
    d.update(kw)
    return d


CASES = {
    "heading": (
        _seed(kind="性向", sansho="依他起", content="簡潔が好み", conditions=["簡潔"],
              evidences=[_ev("user", "簡潔に書いて"), _ev("assistant", "簡潔に答える")]),
        ("性向", "簡潔が好み", "・逐語: 簡潔に書いて・一部推定", None, ("性向", "逐語", 6, "", "・一部推定")),
    ),
    "approval": (
        _seed(sansho="依他起", evidences=[_ev("assistant", "Celery を採用しましょう。推奨です"), _ev("user", "推奨で")]),
        ("決定(承認)", "Celery を採用", "・承認: 推奨で・一部推定", None, ("決定(承認)", "内容", 10, "", "・一部推定")),
    ),
    "conjecture": (
        _seed(evidences=[_ev("user", "Celery を使うかもしれない。")]),
        ("決定(推量)", "Celery を使うかもしれない。", "", None, ("決定(推量)", "逐語", 17, "", "")),
    ),
    "doubt": (
        _seed(conditions=["Celery", "PostgreSQL"], evidences=[_ev("user", "PostgreSQL を使う。Celery はどう？")]),
        ("決定", "PostgreSQL を使う。Celery はどう？", "・一部問い: Celery", None,
         ("決定", "逐語", 26, "一部問い: Celery", "")),
    ),
    "default": (
        _seed(evidences=[_ev("user", "Celery で行く。"), _ev("assistant", "了解")]),
        ("決定", "Celery で行く。", "・要約: Celery を採用・一部推定", "・一部推定", ("決定", "逐語", 11, "", "・一部推定")),
    ),
}


class TestGBranchParts(unittest.TestCase):
    def test_parts_per_branch(self):
        for name, (seed, expected) in CASES.items():
            with self.subTest(name):
                self.assertEqual(manas._g_branch_parts(seed), expected)

    def test_seed_line_and_index_line_differ_only_by_one_space(self):
        for name, (seed, _expected) in CASES.items():
            with self.subTest(name):
                base, nosum, _name = manas._seed_line_parts(seed)
                index = manas._render_index_line_base(seed)
                self.assertEqual(index, base.replace("(強度", " (強度", 1))
                self.assertNotIn("  (強度", index)
                if nosum is not None:
                    self.assertTrue(nosum.endswith("(強度2・一部推定)"))

    def test_lines_are_pinned(self):
        seed = CASES["default"][0]
        self.assertEqual(manas._seed_line_parts(seed), (
            "- 決定: Celery で行く。(強度2・要約: Celery を採用・一部推定)",
            "- 決定: Celery で行く。(強度2・一部推定)",
            ("決定", "逐語", 11, "", "・一部推定")))
        self.assertEqual(manas._render_index_line_base(seed), "- 決定: Celery で行く。 (強度2・要約: Celery を採用・一部推定)")

    def test_doubt_tag_is_called_once_per_seed(self):
        for name, (seed, _expected) in CASES.items():
            for fn in (manas._seed_line_parts, manas._render_index_line_base):
                with self.subTest(name=name, fn=fn.__name__):
                    with mock.patch.object(manas, "_doubt_tag", wraps=manas._doubt_tag) as spy:
                        fn(seed)
                    self.assertLessEqual(spy.call_count, 1)

    def test_non_g_branch_seed_is_not_touched(self):
        seed = _seed(evidences=[_ev("assistant", "了解")], sansho="依他起")
        self.assertFalse(manas._g_branch_applies(seed))
        self.assertEqual(manas._render_index_line_base(seed), "- 決定(推定): Celery を採用 (強度2)")


if __name__ == "__main__":
    unittest.main()
