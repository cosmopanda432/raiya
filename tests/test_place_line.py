"""Issue #20 (spec 2026-12-24-place-line-only-place §10): 推定の 所在 と混在の 所在 の見出しは場所だけを描く。
相対 path も場所として抜き出し、場所の字に含まれない縁を ` [a・b]` で添える。LLM は使わない。tmp は自作のものだけを消す。"""
import os
import random
import re
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya.engine import MemoryEngine  # noqa: E402
from raiya.inspect_cli import _seed_head_lines  # noqa: E402
from raiya.manas import _is_free_neighbour, _places, _render_index_line, _render_seed_line, _seed_line_forms  # noqa: E402
from raiya.snapshot import write_state  # noqa: E402


def _seed(content, conditions=(), sansho="依他起", kind="所在", evidences=None):
    return {"id": 1, "content": content, "kind": kind, "strength": 1, "sansho": sansho,
            "conditions": list(conditions),
            "evidences": [{"source": "assistant", "span": "a"}] if evidences is None else evidences}


def _user(span):
    return [{"source": "user", "span": span}]


class _PlaceCase(unittest.TestCase):
    def assertPlace(self, content, place):
        """推定の 所在 の ①・③ が `place` だけを描く。"""
        seed = _seed(content)
        self.assertEqual(_render_seed_line(seed), "- 所在(推定): {}(強度1)".format(place), content)
        self.assertEqual(_render_index_line(seed), "- 所在(推定): {} (強度1)".format(place), content)

    def assertContent(self, content):
        """場所が 1 つも無ければ本文を描く。"""
        self.assertPlace(content, content)


class TestRule1Words(_PlaceCase):
    """§10 切り出し 1: 語の区切りと、絶対 path・URL と重なる語。"""

    def test_delimiters_cut_words(self):
        # 区切りとして切れることを、境の規則 (§10 切り出し 7) が許す字の置き方で確かめる
        for mark in (" ", "、", "。", "，", "・", ",", ";", ":", "|", "（", "）", "「", "」", "`", "\"", "'", "【", "】", "“", "”"):
            self.assertPlace("前" + mark + "docs/a.md" + mark + "後", "docs/a.md")
        for opening, closing in (("(", ")"), ("[", "]"), ("<", ">")):
            self.assertPlace("前" + opening + "docs/a.md" + closing + "後", "docs/a.md")
        for mark in (">", "?"):
            self.assertPlace("docs/a.md" + mark + "後", "docs/a.md")

    def test_delimiters_not_allowed_as_neighbour(self):
        for mark in ("<", "[", "*", "$"):   # 語の後ろ
            self.assertContent("docs/a.md" + mark + "後")
        for mark in (")", "]", ">", "*", "?", "$"):   # 語の前
            self.assertContent("前" + mark + "docs/a.md を見た")

    def test_slash_inside_url_is_not_taken(self):
        self.assertPlace("https://example.com/docs/a.md を見た", "https://example.com/docs/a.md")
        self.assertPlace("詳しくはhttps://example.com/x/y.md", "https://example.com/x/y.md")
        # 語の区切り (`;`) で URL の中が別の語になっても、URL の範囲と重なる語は見ない
        self.assertPlace("https://example.com/q?n=1;docs/b.md", "https://example.com/q?n=1;docs/b.md")

    def test_word_overlapping_absolute_path_is_not_taken_twice(self):
        self.assertPlace("設定は/srv/app/conf/a.toml", "/srv/app/conf/a.toml")
        self.assertPlace("~/notes/a.md を見た", "~/notes/a.md")

    def test_home_glob_is_not_a_relative_path(self):
        self.assertContent("~/notes/*.md を消した")

    def test_absolute_path_found_after_same_text_inside_relative_path(self):
        self.assertPlace("docs/x/y.md と /x/y.md", "docs/x/y.md・/x/y.md")

    def test_host_path_does_not_take_position(self):
        # `host:` の後ろの同じ字は絶対 path の位置にしない (順は 2 度目の出現で決まる)
        self.assertPlace("host:/x/y.md と docs/a.md と /x/y.md", "docs/a.md・/x/y.md")


class TestRule2Locator(_PlaceCase):
    """§10 切り出し 2: 區切りの語 (数字だけの区画は除く)。"""

    def test_numeric_segments_are_not_places(self):
        self.assertContent("比率は 1/2 と決めた")
        self.assertContent("2026/11/08に決めた")
        self.assertContent("1/2/ の件")

    def test_word_without_slash_is_not_a_place(self):
        self.assertContent("a.md に書いた")


class TestRule3Head(_PlaceCase):
    """§10 切り出し 3: 先頭の区画は、ひらがなの後ろの ASCII から始める。"""

    def test_particle_before_ascii_is_dropped(self):
        self.assertPlace("設計書はdocs/a.md", "docs/a.md")
        self.assertPlace("置き場はこのtests/に置く", "tests/")
        self.assertPlace("これは.claude/skillsにある", ".claude/skills")

    def test_japanese_head_without_ascii_is_kept(self):
        self.assertPlace("メモ/a.md を参照", "メモ/a.md")
        self.assertPlace("置き場/a.md を参照", "置き場/a.md")   # ひらがなの後ろが ASCII でなければ先頭は切らない

    def test_head_ending_with_hiragana_is_not_taken(self):
        self.assertContent("まとめ/a.md を参照")
        self.assertContent("置き場は/tmp/")
        self.assertContent("これは/tmp/ の下")

    def test_repeated_absolute_path_with_particle(self):
        self.assertPlace("設定は/srv/app/a.toml と、変更は/srv/app/a.toml", "/srv/app/a.toml")

    def test_absolute_glob_with_particle(self):
        self.assertContent("設定は/srv/app/*.toml に在る")


class TestRule4Tail(_PlaceCase):
    """§10 切り出し 4: 末尾の区画は、拡張子まで / 先頭の ASCII の連まで / 最後の `/` まで。"""

    def test_extension_cuts_trailing_japanese_and_keeps_japanese_name(self):
        self.assertPlace("docs/設計書/和名_2026.md", "docs/設計書/和名_2026.md")
        self.assertPlace("docs/設計書/和名_2026.mdに書いた", "docs/設計書/和名_2026.md")
        self.assertPlace("docs/a.md.bakを残した", "docs/a.md.bak")
        self.assertPlace("see docs/a.md.", "docs/a.md")

    def test_no_extension_takes_leading_ascii(self):
        self.assertPlace("docs/design/memoに置く", "docs/design/memo")
        self.assertPlace("see src/pkg/mod.", "src/pkg/mod")

    def test_no_extension_no_ascii_cuts_at_last_slash(self):
        self.assertPlace("tests/に置く", "tests/")
        self.assertPlace("tests/fixtures/配下", "tests/fixtures/")


    def test_extension_followed_by_dash_or_underscore(self):
        self.assertPlace("src/foo.test-utils.ts を参照", "src/foo.test-utils.ts")
        self.assertPlace("config/app.prod_v2.yaml を参照", "config/app.prod_v2.yaml")
        self.assertPlace("docs/file.name.with-dash.json を参照", "docs/file.name.with-dash.json")
        # 拡張子が無くなり `/` も 1 つ: 欠けた path を描かず本文
        self.assertContent("state/raiya.db-wal を消した")
        self.assertContent("docs/a.md-old を残した")

    def test_leading_run_keeps_path_chars(self):
        self.assertPlace("src/x/a+b を参照", "src/x/a+b")
        self.assertPlace("src/x/lib@2に置く", "src/x/lib@2")
        self.assertPlace("src/x/a%20b~1 を参照", "src/x/a%20b~1")


class TestRule7Continuation(_PlaceCase):
    """§10 切り出し 7: 変数・glob・差し込みの続き (すぐ前の字が `$` `*` `?` `>` `}`) は拾わない。"""

    def test_dollar_variable_path(self):
        self.assertContent("$HOME/docs/a.md に在る")

    def test_glob_and_placeholder_continuations(self):
        self.assertContent("foo*bar/x/y.md を見た")
        self.assertContent("a?b/x/y.md を見た")
        self.assertContent("<name>x/docs/a.md に置く")
        self.assertContent("${ROOT}x/docs/a.md に置く")


class TestRule8CutWord(_PlaceCase):
    """§10 切り出し 3 の先読みと 8: glob・変数・差し込みで切れた語は拾わない。"""

    def test_word_cut_by_following_glob_or_variable(self):
        for content in ("src/x/test_*.py", "docs/specs/2026-12-24-*", "src/x/foo_${N}.py", "src/x/foo_$N.py",
                        "docs/x/r{1,2}.json", "docs/x/a<n>.md", "docs/x/v?.md", "docs/x/log[0-9].txt"):
            self.assertContent(content + " を見た")
        # 拡張子が在っても、許す字でなければ拾わない (`?` は後ろの条件つきの字)
        self.assertPlace("docs/x/a.md?", "docs/x/a.md")
        for mark in ("*", "{", "$", "<", "["):
            self.assertContent("docs/x/a.md" + mark)
        # `/` で終わる場所 (在る場所) は拾う
        self.assertPlace("tests/fixtures/*.json", "tests/fixtures/")
        self.assertPlace("docs/x/{a,b}", "docs/x/")

    def test_particle_before_at_or_plus(self):
        self.assertPlace("型は@types/node/index.d.ts を参照", "@types/node/index.d.ts")
        self.assertPlace("設定は+x/a/b.md を参照", "+x/a/b.md")
        self.assertPlace("一時は%TEMP/a/b.md を参照", "%TEMP/a/b.md")


class TestRule7Boundary(_PlaceCase):
    """§10 切り出し 7 (境の規則): 整えた場所の前後の字が、許す字のときだけ拾う。"""

    def test_cut_or_joined_forms_are_not_drawn(self):
        for content in ("src/x/a#b", "src/x/a&b", "src/x/a(1).md", "src/x/a)b", "src/x/a]b", "x/docs/it's.md",
                        "x/docs/café", "x/docs/a→b", "src/x/app.test*", "src/x/foo.d[12].ts", "f(1)x/docs/a.md",
                        "a,b/x/y.md", "user@host:src/x/a.py"):
            self.assertContent(content + " を見た")

    def test_allowed_neighbours_are_drawn(self):
        self.assertPlace("(docs/a.md)", "docs/a.md")
        self.assertPlace("`docs/x/y/`", "docs/x/y/")
        self.assertPlace("`src/x/y`", "src/x/y")
        self.assertPlace('"docs/a.md"', "docs/a.md")
        self.assertPlace("docs/a.md(未 commit)", "docs/a.md")
        self.assertPlace("見る:docs/a.md", "docs/a.md")
        self.assertPlace("docs/x/y/に置く", "docs/x/y/")
        self.assertPlace("tests/fixtures/*.json", "tests/fixtures/")   # `/` で終わる場所は後ろを見ない
        self.assertPlace("<docs/a.md>", "docs/a.md")
        # 拡張子が在れば `,` `;` `:` `|` の後ろは 1 つ後を問わない
        for mark in (",", ";", ":", "|"):
            self.assertPlace("docs/a.md" + mark + "12", "docs/a.md")

    def test_fullwidth_marks_are_allowed_on_both_sides(self):
        for mark in "、。，．「」『』（）【】〔〕《》〈〉“”‘’：；！？・":
            self.assertPlace("v" + mark + "src/x/mod" + mark + "v", "src/x/mod")

    def test_dropped_head_shifts_boundary(self):
        # 境は先頭を落とした後の位置で見る (語の前の `$` ではなく、直前のひらがな)
        self.assertPlace("$設定はdocs/a.md を見た", "docs/a.md")

    def test_halfwidth_kana_neighbour(self):
        self.assertPlace("docs/x/yﾃｽﾄ", "docs/x/y")

    def test_sentence_period(self):
        self.assertPlace("see docs/a.md.", "docs/a.md")
        self.assertPlace("see src/pkg/mod.", "src/pkg/mod")
        self.assertPlace("see src/pkg/mod. 次", "src/pkg/mod")
        # 1 つ後が path の字なら拾わない
        self.assertContent("see docs/a.md...")
        self.assertContent("see src/pkg/mod...")

    def test_condition_on_the_character_one_further(self):
        # 前: 許すのは、その 1 つ前が path の字でないときだけ
        for mark in ("(", "[", '"', "'", "`", "<", ",", ";", ":", "|"):
            self.assertPlace("見 " + mark + "docs/a.md を見た", "docs/a.md")
            self.assertContent("v" + mark + "docs/a.md を見た")
        # 後ろ: 拡張子が無ければ、その 1 つ後が path の字でないときだけ
        for mark in (")", "]", '"', "'", "`", ">", ",", ";", ":", "|", "?", "!"):
            self.assertPlace("src/x/mod" + mark + " を見た", "src/x/mod")
            self.assertContent("src/x/mod" + mark + "v を見た")

    def test_property_every_drawn_relative_path_is_bounded(self):
        rng = random.Random(20)
        atoms = ["docs", "a", "x1", "設計", "は", "に", "/", "/", "/", "/", ".md", ".py", ".", "-", "_", " ",
                 "é", "…", "→", "、", "(", ")", "[", "]", "{", "}", "<", ">", "#", "&", "*", "?", "$", "!", "=",
                 ",", ";", ":", "|", "'", '"', "`", "^", "%", "@", "+", "~", "\\"]
        checked = 0
        for _ in range(4000):
            raw = "".join(rng.choice(atoms) for _ in range(rng.randint(3, 9)))
            for place in _places(raw):
                if place.startswith(("/", "~/", "http")):
                    continue
                checked += 1
                starts = [m.start() for m in re.finditer("(?=" + re.escape(place) + ")", raw)]
                self.assertTrue(any(_naive_bounded(raw, i, place) for i in starts), (raw, place))
        self.assertGreater(checked, 100)


_PATH = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-+@%~/")
_WIDE = set("、。，．｡､「」『』｢｣（）［］｛｝【】〔〕《》〈〉“”‘’＜＞・･；：！？")


def _naive_bounded(raw, i, place):
    """§10 の 7 を実装と別に素朴に書いたもの。"""
    def free(ch):
        return ch == "" or ch.isspace() or ch in _WIDE or bool(re.match("[ぁ-ゟ゠-ヿ㐀-䶿一-鿿\uf900-\ufaff々ｦ-ﾟ]", ch))

    def char(k):
        return raw[k] if 0 <= k < len(raw) else ""

    before, before2 = char(i - 1), char(i - 2)
    if not (free(before) or (before in tuple('(["\'`<,;:|') and before2 not in _PATH)):
        return False
    if place.endswith("/"):
        return True
    j = i + len(place)
    after, after2 = char(j), char(j + 1)
    extension = re.search(r"\.[A-Za-z][A-Za-z0-9]{0,5}$", place.rsplit("/", 1)[1])
    if free(after) or (extension and after in tuple(",;:|(")):
        return True
    return after in tuple(')]"\'`>,;:|?!.') and after2 not in _PATH


class TestRule5Accept(_PlaceCase):
    """§10 切り出し 5: `/` で終わる・`.` で始まる・拡張子が在る・`/` が 2 つ以上 のどれか (ASCII の字が要る)。"""

    def test_each_condition(self):
        self.assertPlace("tests/ に置く", "tests/")
        self.assertPlace(".claude/skills に置く", ".claude/skills")
        self.assertPlace("./run に置く", "./run")
        self.assertPlace("docs/a.md に書いた", "docs/a.md")
        self.assertPlace("src/pkg/mod に置く", "src/pkg/mod")

    def test_none_of_conditions_is_not_a_place(self):
        self.assertContent("origin/main に push した")
        self.assertContent("T4/T7a は済")
        self.assertContent("and/or の話")

    def test_no_ascii_letter_is_not_a_place(self):
        self.assertContent("設計書/和名/ の下")

    def test_ascii_enumeration_is_read_as_place_accepted_limit(self):
        self.assertPlace("add/edit/delete の 3 つ", "add/edit/delete")


class TestRule6Join(_PlaceCase):
    """§10 切り出し 6: 出現順・重複除去・「・」連結。"""

    def test_order_and_dedup_across_three_sorts(self):
        self.assertPlace("docs/a.md と /srv/app/b.py と https://ex.com/c と docs/a.md と /srv/app/b.py",
                         "docs/a.md・/srv/app/b.py・https://ex.com/c")

    def test_status_phrase_is_not_drawn(self):
        seed = _seed("設計書は docs/specs/x.md に書いた (未 commit・まだ push していない)")
        for line in (_render_seed_line(seed), _render_index_line(seed)):
            self.assertIn("docs/specs/x.md", line)
            self.assertNotIn("未 commit", line)
            self.assertNotIn("push", line)


class TestAfterKanji(_PlaceCase):
    """Issue #32 (spec 2026-12-24-path-after-kanji-design §3・§7 の 1・2)。"""

    def test_japanese_relative_path_is_drawn_as_written(self):
        tmp = tempfile.mkdtemp(prefix="raiya_place_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)   # 自作の tmp だけ
        os.makedirs(os.path.join(tmp, "docs", "設計書", "証拠", "x1", "y1"))
        self.assertPlace("docs/設計書/証拠/x1/y1/ にある", "docs/設計書/証拠/x1/y1/")
        self.assertPlace("倶舎論/T1558/a.txt を読んだ", "倶舎論/T1558/a.txt")

    def test_real_path_position_is_the_later_occurrence(self):
        self.assertEqual(_places("証拠/x1/y1 と /x1/y1"), ["証拠/x1/y1", "/x1/y1"])
        self.assertEqual(_places("証拠/x1/y1 と docs/a.md と /x1/y1"), ["証拠/x1/y1", "docs/a.md", "/x1/y1"])

    def test_position_skips_occurrences_extraction_does_not_take(self):
        # 拒む字の後ろ・`…` (抽出は `...` に替えて読む) の後ろの出現は、絶対 path の位置にしない
        self.assertEqual(_places("$/x/y と docs/a.md と /x/y"), ["docs/a.md", "/x/y"])
        self.assertEqual(_places("\u2026/x/y と docs/a.md と /x/y"), ["\u2026/x/y", "docs/a.md", "/x/y"])


class TestJapaneseNeighbourRange(_PlaceCase):
    """§10 切り出し 7: 互換漢字の範囲は U+F900〜U+FAFF (ハングルなどは日本語の字でない)。"""

    def test_range_ends(self):
        for ch in ("\ud55c", "\ua000", "\uf8ff"):
            self.assertFalse(_is_free_neighbour(ch), hex(ord(ch)))
        for ch in ("\uf900", "\ufaff", "\u9fff"):
            self.assertTrue(_is_free_neighbour(ch), hex(ord(ch)))

    def test_hangul_after_relative_path_is_not_a_boundary(self):
        self.assertContent("docs/a.md\ud55c を見た")
        self.assertContent("src/x/mod\ud55c を見た")


class TestCutAtKanji(_PlaceCase):
    """Issue #34 (spec 2026-12-24-path-cut-at-kanji-design §8 の 3・4): 縮めた path を描き、残りを別の場所にしない。"""

    def test_shortened_path_is_drawn_without_the_rest(self):
        for text in ("/srv/data/29_\u5831\u544a.md に書いた", "/srv/data/29_\u5831\u544a/x.md に書いた"):
            self.assertPlace(text, "/srv/data/")
            self.assertEqual(_places(text), ["/srv/data/"], text)

    def test_condition_tag_carries_the_file_name(self):
        seed = _seed("/srv/data/29_\u5831\u544a.md に書いた", conditions=["29_\u5831\u544a.md", "data"])
        self.assertEqual(_render_seed_line(seed), "- 所在(推定): /srv/data/ [29_\u5831\u544a.md](強度1)")
        self.assertEqual(_render_index_line(seed), "- 所在(推定): /srv/data/ [29_\u5831\u544a.md] (強度1)")

    def test_two_paths_in_the_same_folder(self):
        self.assertPlace("/srv/data/29_\u5831\u544a.md と /srv/data/30_\u5831\u544a.md", "/srv/data/")
        self.assertPlace("/srv/data/29_\u5831\u544a.md と /srv/data/x.md", "/srv/data/・/srv/data/x.md")
        self.assertPlace("控えは/srv/data/29_\u5831\u544a.md、写しは/srv/data/30_\u5831\u544a.md", "/srv/data/")


class TestConditionTag(unittest.TestCase):
    """§10 縁の札。"""

    def test_only_conditions_not_in_place_are_added_in_order(self):
        seed = _seed("docs/specs/x.md に書いた", conditions=["台帳", "specs", "設計書"])
        self.assertEqual(_render_seed_line(seed), "- 所在(推定): docs/specs/x.md [台帳・設計書](強度1)")
        self.assertEqual(_render_index_line(seed), "- 所在(推定): docs/specs/x.md [台帳・設計書] (強度1)")

    def test_containment_ignores_case_and_width(self):
        seed = _seed("docs/README.md に在る", conditions=["readme", "ＤＯＣＳ"])
        self.assertEqual(_render_seed_line(seed), "- 所在(推定): docs/README.md(強度1)")

    def test_absolute_path_line_gets_tag_too(self):
        seed = _seed("/srv/app/a.py は見つからなかった", conditions=["設定"])
        self.assertEqual(_render_seed_line(seed), "- 所在(推定): /srv/app/a.py [設定](強度1)")

    def test_condition_whitespace_is_collapsed_and_duplicates_once(self):
        seed = _seed("docs/a.md", conditions=["設定\nの置き場", "設定\nの置き場", "  "])
        self.assertEqual(_render_seed_line(seed), "- 所在(推定): docs/a.md [設定 の置き場](強度1)")

    def test_content_fallback_line_has_no_tag(self):
        seed = _seed("どこかに在る", conditions=["台帳"])
        self.assertEqual(_render_seed_line(seed), "- 所在(推定): どこかに在る(強度1)")
        self.assertEqual(_render_index_line(seed), "- 所在(推定): どこかに在る (強度1)")

    def test_mixed_heading_takes_relative_path_and_tag(self):
        seed = _seed("設計書はdocs/a.mdに書いた (未 commit)", conditions=["設計書", "a.md"],
                     evidences=_user("設計書の場所"))
        self.assertEqual(_render_seed_line(seed), "- 所在: docs/a.md [設計書](強度1・逐語: 設計書の場所)")
        self.assertEqual(_render_index_line(seed), "- 所在: docs/a.md [設計書] (強度1・逐語: 設計書の場所)")

    def test_mixed_heading_content_fallback_has_no_tag(self):
        seed = _seed("どこかに在る", conditions=["台帳"], evidences=_user("場所"))
        self.assertEqual(_render_seed_line(seed), "- 所在: どこかに在る(強度1・逐語: 場所)")

    def test_name_only_form_counts_drawn_chars_with_tag(self):
        seed = _seed("docs/a.md に書いた", conditions=["台帳"])
        body = "docs/a.md [台帳]"
        self.assertEqual(_seed_line_forms(seed)[2],
                         "- 所在(推定): #1 (内容 {} 字・容量で省略・強度1)".format(len(body)))

    def test_inspect_head_uses_same_line(self):
        seed = _seed("docs/a.md に書いた", conditions=["台帳"])
        self.assertEqual(_seed_head_lines(seed)[1], "    - 所在(推定): docs/a.md [台帳](強度1)")


class TestUnchanged(unittest.TestCase):
    """§10 変えないもの。"""

    CONTENT = "docs/a.md に書いた"

    def test_grounded_place_and_other_kinds_keep_content(self):
        grounded = _seed(self.CONTENT, conditions=["台帳"], sansho="圓成實", evidences=[])
        self.assertEqual(_render_seed_line(grounded), "- 所在: docs/a.md に書いた(強度1)")
        legacy = _seed(self.CONTENT, conditions=["台帳"], sansho=None, evidences=[])
        self.assertEqual(_render_seed_line(legacy), "- 所在: docs/a.md に書いた(強度1)")
        for kind in ("決定", "性向", "回避策"):
            seed = _seed(self.CONTENT, conditions=["台帳"], kind=kind)
            self.assertEqual(_render_seed_line(seed), "- {}(推定): docs/a.md に書いた(強度1)".format(kind))
            self.assertEqual(_render_index_line(seed), "- {}(推定): docs/a.md に書いた (強度1)".format(kind))


class TestRecallAndExplain(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_recall_draws_place_and_matches_explain(self):
        seed = dict(_seed("設計書はdocs/specs/x.mdに書いた (未 commit)", conditions=["配置"],
                          evidences=[{"source": "assistant", "span": "書いた"}]),
                    polarity="善", history=[], planted_at=1, last_fired=None, fire_count=0, miss_streak=0)
        state = os.path.join(self.tmpdir, "state")
        write_state(state, {"seeds": [seed], "alaya_meta": {"life": 1}})
        engine = MemoryEngine(state_dir=state, new_life=False)
        for prompt in ("全く別の話題です", "配置"):
            recalled = engine.recall(prompt)
            self.assertIn("- 所在(推定): docs/specs/x.md [配置]", recalled["narrative"])
            self.assertNotIn("未 commit", recalled["narrative"])
            self.assertEqual(engine.explain_recall(prompt)["narrative"], recalled["narrative"])


class TestLinearTime(unittest.TestCase):
    def test_many_words_and_urls(self):
        content = " ".join("https://ex.com/p{0} docs/f{0}.md".format(i) for i in range(20000))
        content += " " + "a" * 100000 + "/b.md"
        start = time.perf_counter()
        line = _render_seed_line(_seed(content))
        self.assertLess(time.perf_counter() - start, 3.0)
        self.assertIn("docs/f19999.md", line)


    def test_many_conditions(self):
        conditions = ["縁{:05d}".format(i) for i in range(64000)]
        seed = _seed("docs/a.md に書いた", conditions=conditions)
        start = time.perf_counter()
        line = _render_seed_line(seed)
        self.assertLess(time.perf_counter() - start, 3.0)
        self.assertIn("縁63999]", line)


if __name__ == "__main__":
    unittest.main()
