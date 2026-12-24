"""休眠 (所在のローカル絶対 path の不在) と同点の並び。LLM は使わない。
spec: docs/superpowers/specs/2026-10-24-dormancy-and-accumulation-design.md §2.2 / §4 / §7。

stat を踏むテストは自作の tmp dir の path だけを使う (実在の path を前提にしない)。
削除するのは自作の tmp だけ (runtime 由来の path・cwd・BASE_DIR は消さない)。
"""
import copy
import errno
import os
import random
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import alaya  # noqa: E402
from raiya.alaya import (  # noqa: E402
    GERMINATION_REASON_DORMANT,
    INDEX_REASON_DORMANT,
    _absent_local_paths,
    extract_local_paths,
    form_in_user_spans_for_kind,
)
from raiya.engine import INJECT_DISPOSITIONS_ENV, MemoryEngine  # noqa: E402
from tests.test_inspect import P, _ids, _seed, _tree_digest, _write_state  # noqa: E402

E, H = "圓成實", "依他起"


class TestExtractLocalPaths(unittest.TestCase):
    def check(self, text, expected):
        got = extract_local_paths(text)
        self.assertEqual(got, tuple(expected), text)
        self.assertTrue(all(p in text for p in got), text)  # 返り値は常に原文の部分文字列

    def test_plain_absolute_path(self):
        self.check("資料は /tmp/raiya-x/doc.md にある。", ["/tmp/raiya-x/doc.md"])

    def test_returns_tuple_and_non_str_is_empty(self):
        self.assertIsInstance(extract_local_paths("/a/b"), tuple)
        self.assertEqual(extract_local_paths(None), ())

    def test_tilde_not_expanded(self):
        self.check("~/x/y", ["~/x/y"])
        self.check("設定は ~/.config/raiya/config.yaml にある", ["~/.config/raiya/config.yaml"])

    def test_u2026_is_three_dots(self):
        self.check("/a/\u2026/b", [])  # 途中の省略
        self.check("/d/e/\u2026", ["/d/e"])

    def test_urls_and_host_paths_are_not_anchors(self):
        for text in ("https://example.com/a/b", "file:///a/b", "C:/a/b", "host:/a/b", "user@host:/a/b"):
            self.check(text, [])

    def test_relative_variable_and_elided_are_not_anchors(self):
        for text in ("docs/x/y", "./a/b", "../a/b", "$HOME/x/y", "<elided 3 chars>/x/y", "\ufffc/x/y"):
            self.check(text, [])

    def test_equals_is_not_a_path_char(self):
        self.check("--out=/x/y", ["/x/y"])

    def test_path_ends_at_non_path_chars(self):
        self.check("`/a/b` と「/c/d」、(/e/f)", ["/a/b", "/c/d", "/e/f"])
        self.check("/a/b,/c/d", ["/a/b", "/c/d"])  # `,` は path 文字でなく、次の `/` は `,` の後なので始点
        self.check("/tmp/xにある", ["/tmp/x"])

    def test_colon_and_hash_cut(self):
        self.check("/tmp/a.py:12", ["/tmp/a.py"])
        self.check("/tmp/a.md#L3", ["/tmp/a.md"])

    def test_reject_char_adjacent_excluded(self):
        for text in ("/a/b/*.py", "/a/b?", "/a/[x]", "/a/{b}", "/a/b$X", "/a/b\\c", "/a/b<c", "/a/b>", "/a/b\ufffc"):
            self.check(text, [])

    def test_trailing_rules(self):
        self.check("/d/e/...", ["/d/e"])  # 末尾の . だけの成分(3 個以上)は落とす
        self.check("raiya.../x/y", [])  # `..` で終わる名前の省略
        self.check("/a/b..", [])
        self.check("置き場所は /srv/data/file.", ["/srv/data/file"])  # 文末の句点
        self.check("/a/.../b", [])  # 途中の省略

    def test_shape_rule(self):
        for text in ("/mcp", "/compact", "/tmp", "~", "/", "~/"):
            self.check(text, [])
        self.check("/tmp/x", ["/tmp/x"])

    def test_double_slash_and_dotdot(self):
        self.check("//x/y", [])
        self.check("/a/b/..", [])
        self.check("/a/./b", [])
        self.check("/a\u2026/b", [])
        self.check("/a.../b", [])
        self.check("/a/b/c.", ["/a/b/c"])
        self.check("/d/e/...", ["/d/e"])
        self.check("/d/e/\u2026", ["/d/e"])

    def test_u2026_mid_component_returns_as_written(self):
        self.check("/a/x\u2026y/b", [])
        self.check("/a/x...y/b", [])
        self.check("/d/e/\u2026", ["/d/e"])
        for text in ("/a/x\u2026y/b", "/a/x...y/b", "/d/e/\u2026", "/d/e/...", "/a\u2026/b", "/a/b/c.",
                     "資料は /tmp/x\u2026 と /tmp/y/z\u2026 と /q/r にある"):
            for path in extract_local_paths(text):
                self.assertIn(path, text)

    def test_trailing_period_before_slash_returns_substring(self):
        self.check("/a/b./", ["/a/b./"])
        self.check("/a/b.//", ["/a/b.//"])
        self.check("/srv/data./ にある", ["/srv/data./"])
        self.check("~/-./", ["~/-./"])
        self.check("/a/b/c.", ["/a/b/c"])
        self.check("/d/e/...//", ["/d/e"])

    def test_fuzz_returns_substrings_without_u2026(self):
        rng = random.Random(20261024)
        alphabet = "/~.a\u2026: #xあ$<>\ufffc-"
        for _ in range(20000):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 14)))
            for path in extract_local_paths(text):
                self.assertIn(path, text)
                self.assertNotIn("\u2026", path)

    def test_multiple_and_dedup_in_order(self):
        self.check("(/a/b) と `~/c/d` と /a/b", ["/a/b", "~/c/d"])

    def test_no_path(self):
        self.check("資料は共有の場所にある。", [])


class TestSlashAfterKanjiOrKatakana(unittest.TestCase):
    """Issue #32 (spec 2026-12-24-path-after-kanji-design §3): 漢字・カタカナの直後の `/` は絶対 path の始まりでない。"""

    def check(self, text, expected):
        self.assertEqual(extract_local_paths(text), tuple(expected), text)

    def test_issue_32_relative_path_with_japanese_segments(self):
        self.check("docs/設計書/証拠/x1/y1/ にある", [])

    def test_no_slash_before_and_katakana_and_iteration_and_halfwidth(self):
        for text in ("倶舎論/T1558/a.txt", "メモ/x1/y1", "フォルダー/x1/y1", "様々/x1/y1", "ﾒﾓ/x1/y1"):
            self.check(text, [])

    def test_every_listed_range_end(self):
        for ch in "ァヺーヿ々㐀䶿一鿿\uf900\ufaffｦﾟ":
            self.check(ch + "/x1/y1", [])

    def test_hiragana_and_delimiters_still_start_a_path(self):
        self.check("設定は/srv/app/a.toml", ["/srv/app/a.toml"])
        self.check("docs/のリンクを/home/x/y", ["/home/x/y"])
        for ch in "ぁゟ・･゠、。（「 한":
            self.check(ch + "/x1/y1", ["/x1/y1"])
        self.check("設定(/e/f)", ["/e/f"])

    def test_tilde_after_kanji_is_still_a_path(self):
        self.check("設定~/.config/a.toml", ["~/.config/a.toml"])
        self.check("メモ~/a/b", ["~/a/b"])

    def test_same_path_first_behind_kanji_then_real(self):
        self.check("証拠/x1/y1 と /x1/y1", ["/x1/y1"])

    def test_limits(self):
        self.check("その後/data/home/x", [])   # 漢字の直後に貼り付いた本物の絶対 path は拾わない
        self.check("まとめ/a/b", ["/a/b"])     # ひらがなの後ろは絶対 path と読む


    def test_form_of_location_with_numeric_segments_after_kanji(self):
        # spec §5 4 つ目: 漢字の区画も数字なら形にならず、数字でない区画を持てば區切りの語で形になる
        for quote in ("2026年/12/24", "3月/12/4", "第3章/1/2"):
            self.assertFalse(form_in_user_spans_for_kind("所在", [quote], []), quote)
        self.assertTrue(form_in_user_spans_for_kind("所在", ["資料/2026/12"], []))


class TestSlashRuleProperties(unittest.TestCase):
    """§7 の 3 の全称の性質。旧 = 足した条件 (漢字・カタカナの正規表現) だけを外した実装。"""

    ATOMS = ["/", "/", "/", "~", "~/", ".", "..", "\u2026", " ", ":", "$", "*", "<", ">", "\ufffc", "-", "#",
             "a", "x1", "漢", "カ", "ー", "々", "ｱ", "は", "・", "、", "゠", "(", "docs",
             "漢/a/b", "カ/x1/y", "は/a/b", " /a/b"]
    FOLLOWED = re.compile("[ァ-ヺー-ヿ々㐀-䶿一-鿿\uf900-\ufaffｦ-ﾟ]/")

    def texts(self):
        rng = random.Random(32)
        for _ in range(20000):
            yield "".join(rng.choice(self.ATOMS) for _ in range(rng.randint(1, 10)))

    def old(self, text):
        with mock.patch.object(alaya, "_WORD_BEFORE_SLASH_RE", re.compile("(?!)")):
            return extract_local_paths(text)

    def test_properties(self):
        same_checked = dropped = returned = 0
        for text in self.texts():
            old, new = self.old(text), extract_local_paths(text)
            if not self.FOLLOWED.search(text):   # (a)
                self.assertEqual(new, old, text)
                same_checked += bool(old)
            self.assertLessEqual(set(new), set(old), text)   # (b)
            dropped += set(new) != set(old)
            replaced = text.replace("\u2026", "...")
            for path in new:   # (c)
                returned += 1
                starts = [m.start() for m in re.finditer("(?=" + re.escape(path) + ")", replaced)]
                self.assertTrue(any(alaya._can_start_path(replaced, i) for i in starts), (text, path))
                self.assertTrue(any(not (path[0] == "/" and self.FOLLOWED.match(replaced[max(i - 1, 0):i + 1]))
                                    for i in starts), (text, path))
        self.assertGreater(min(same_checked, dropped, returned), 50)


class TestPathCutAtKanjiOrKatakana(unittest.TestCase):
    """Issue #34 (spec 2026-12-24-path-cut-at-kanji-design §4・§8): 漢字・カタカナで切れた path は最後の `/` までを読む。"""

    def check(self, text, expected):
        got = extract_local_paths(text)
        self.assertEqual(got, tuple(expected), text)
        self.assertTrue(all(p in text for p in got), text)

    def test_issue_34_cut_in_the_middle_of_a_file_name(self):
        self.check("/srv/data/29_\u5831\u544a.md にある", ["/srv/data/"])

    def test_katakana_long_vowel_iteration_and_halfwidth_cut(self):
        for name in ("x_\u30ab\u30e1\u30e9.md", "x_\u30fc.md", "x_\u3005.md", "x_\uff92\uff93.md"):
            self.check("/srv/data/" + name, ["/srv/data/"])
        self.check("~/a/b_\u5831\u544a.md", ["~/a/"])

    def test_every_listed_range_end_cuts(self):
        for ch in "\u30a1\u30fa\u30fc\u30ff\u3005\u3400\u4dbf\u4e00\u9fff\uf900\ufaff\uff66\uff9f":
            self.check("/srv/data/x" + ch, ["/srv/data/"])

    def test_other_cuts_are_unchanged(self):
        # ひらがな (U+3041・U+309F)・゠ (U+30A0)・・ (U+30FB)・、・空白・括弧・ハングル
        for ch in "\u3041\u309f\u30a0\u30fb\uff65\u3001 (\uff08\ud55c":
            self.check("/srv/app/x" + ch + "a", ["/srv/app/x"])
        self.check("/srv/data/\u5831\u544a/a.md", ["/srv/data/"])

    def test_reject_char_adjacent_is_still_excluded(self):
        for text in ("/srv/data/x*\u5831", "/srv/data/x?\u5831", "/srv/data/x$\u5831", "/srv/data/x\ufffc"):
            self.check(text, [])

    def test_shortened_path_needs_two_components(self):
        self.check("/srv/29_\u5831\u544a.md", [])
        self.check("~/x\u5831", [])
        self.check("/srv\u5831", [])

    def test_dot_rules_apply_to_the_shortened_path(self):
        self.check("/a/b/c..\u5831", ["/a/b/"])
        self.check("/srv/data/file.\u5831", ["/srv/data/"])
        self.check("/a/.../b/c\u5831", [])   # 途中の省略は縮めた後も残る
        self.check("/a/./b/c\u5831", [])

    def test_two_paths_in_the_same_folder(self):
        self.check("/srv/data/29_\u5831\u544a.md と /srv/data/30_\u5831\u544a.md", ["/srv/data/"])
        self.check("/srv/data/29_\u5831\u544a.md と /srv/data/x.md", ["/srv/data/", "/srv/data/x.md"])

    def test_limits_that_are_not_desired_behaviour(self):
        """望ましい動きではない (spec §6)。漢字の語が貼り付くとフォルダまで縮み、ひらがなを含むファイル名は今も途中で切れる。"""
        self.check("/srv/app/raiya\u914d\u4e0b", ["/srv/app/"])
        self.check("/srv/data/29_\u307e\u3068\u3081.md", ["/srv/data/29_"])


    def test_numeric_only_path_cut_at_kanji_is_not_a_place_form(self):
        # spec §6 の最後の項: 縮めて区画の ASCII が数字だけになる語は形にならない。区切りの語を持てば形になる
        for quote in ("/12/24\u7248", " /1/2\u6f22"):
            self.assertFalse(form_in_user_spans_for_kind("所在", [quote], []), quote)
        self.assertTrue(form_in_user_spans_for_kind("所在", ["/srv/29_\u5831\u544a.md"], []))


class TestCutRuleProperties(unittest.TestCase):
    """§8 の 5 の (a)(b)。旧 = 終わりの側の条件だけを外した実装 (= db96067 の動き)。"""

    ATOMS = ["/", "/", "/", "~", "~/", ".", "..", "...", "\u2026", " ", ":", "$", "*", "<", ">", "\ufffc", "-", "_",
             "a", "x1", "\u6f22", "\u30ab", "\u30fc", "\u3005", "\uff71", "\u306f", "\u30fb", "\u3001", "\u30a0", "(",
             "/a/b", " /a/b/", "/a/b\u6f22"]
    CUT = re.compile("[A-Za-z0-9._\\-+@%~/][\u30a1-\u30fa\u30fc-\u30ff\u3005\u3400-\u4dbf\u4e00-\u9fff"
                     "\uf900-\ufaff\uff66-\uff9f]")
    RUN = re.compile("(?=([A-Za-z0-9._\\-+@%~/]+)[\u30a1-\u30fa\u30fc-\u30ff\u3005\u3400-\u4dbf\u4e00-\u9fff"
                     "\uf900-\ufaff\uff66-\uff9f])")

    def texts(self):
        rng = random.Random(34)
        for _ in range(20000):
            yield "".join(rng.choice(self.ATOMS) for _ in range(rng.randint(1, 10)))

    def old(self, text):
        with mock.patch.object(alaya, "_WORD_AFTER_PATH_RE", re.compile("(?!)")):
            return extract_local_paths(text)

    def test_properties(self):
        same_checked = shortened = 0
        for text in self.texts():
            old, new = self.old(text), extract_local_paths(text)
            replaced = text.replace("\u2026", "...")
            if not self.CUT.search(replaced):   # (a)
                self.assertEqual(new, old, text)
                same_checked += bool(old)
            # (b): 旧が返すか、旧の読み (path の字の連) を最後の `/` まで縮めたもの (点の区画の検査はその後に当たる)
            readings = set()
            for m in self.RUN.finditer(replaced):
                cut = m.group(1)[:m.group(1).rfind("/") + 1]
                readings.add(cut)
                readings.add(re.sub(r"/\.{3,}/+\Z", "", cut))   # 末尾の点だけの区画を落とす既存の扱い
                readings.add(re.sub(r"/\.{3,}\Z", "", cut))
            for path in new:
                self.assertTrue(path in old or path in readings, (text, path, old))
                shortened += path not in old
        self.assertGreater(min(same_checked, shortened), 50)


class _TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = os.path.realpath(tempfile.mkdtemp(prefix="raiya_dormancy_"))
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)  # 自作の tmp だけ
        self.state = os.path.join(self.tmpdir, "state")
        env = {k: v for k, v in os.environ.items() if k != INJECT_DISPOSITIONS_ENV}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.loc = os.path.join(self.tmpdir, "loc")
        os.makedirs(self.loc)

    def path(self, name):
        return os.path.join(self.loc, name)

    def touch(self, name):
        p = self.path(name)
        with open(p, "w", encoding="utf-8") as f:
            f.write("x")
        return p

    def loc_seed(self, seed_id, *paths, conds=("資料",), sansho=E, **kw):
        content = "資料は {} にある。".format(" と ".join(paths)) if paths else "資料は共有の場所にある。"
        return _seed(seed_id, list(conds), kind="所在", sansho=sansho, content=content, **kw)

    def engine(self, seeds):
        _write_state(self.state, seeds)
        return MemoryEngine(state_dir=self.state, new_life=False)


class TestAbsentLocalPaths(_TmpCase):
    def test_missing_path_is_dormant_and_reports_paths_as_written(self):
        a, b = self.path("a.md"), self.path("b.md")
        seed = self.loc_seed(1, a, b)
        self.assertEqual(_absent_local_paths(seed), (a, b))

    def test_existing_path_is_not_dormant(self):
        seed = self.loc_seed(1, self.touch("a.md"))
        self.assertEqual(_absent_local_paths(seed), ())

    def test_one_existing_among_several_is_not_dormant(self):
        seed = self.loc_seed(1, self.path("gone.md"), self.touch("here.md"))
        self.assertEqual(_absent_local_paths(seed), ())

    def test_directory_counts_as_present(self):
        seed = self.loc_seed(1, self.loc)
        self.assertEqual(_absent_local_paths(seed), ())

    def test_not_a_directory_is_absent(self):
        f = self.touch("file")
        seed = self.loc_seed(1, f + "/child")
        self.assertEqual(_absent_local_paths(seed), (f + "/child",))

    def test_broken_symlink_is_dormant(self):
        link = self.path("link.md")
        os.symlink(self.path("nowhere.md"), link)
        self.assertEqual(_absent_local_paths(self.loc_seed(1, link)), (link,))

    def test_permission_error_is_not_dormant(self):
        seed = self.loc_seed(1, self.path("a.md"))
        with mock.patch("raiya.alaya.os.stat", side_effect=PermissionError("denied")):
            self.assertEqual(_absent_local_paths(seed), ())

    def test_eloop_and_enametoolong_explicit(self):
        seed = self.loc_seed(1, self.path("a.md"))
        for code in (errno.ELOOP, errno.ENAMETOOLONG):
            with mock.patch("raiya.alaya.os.stat", side_effect=OSError(code, os.strerror(code))):
                self.assertEqual(_absent_local_paths(seed), ())

    def test_absent_path_adjacent_to_fffc_or_elided_is_not_dormant(self):
        gone = self.path("gone.md")
        for content in ("資料は {}\ufffc にある".format(gone), "資料は {}<elided 3 chars> にある".format(gone),
                        "資料は \ufffc{} にある".format(gone), "資料は <elided 3 chars>{} にある".format(gone)):
            seed = _seed(1, ["資料"], kind="所在", content=content)
            self.assertEqual(_absent_local_paths(seed), (), content)

    def test_other_oserror_and_valueerror_are_not_dormant(self):
        seed = self.loc_seed(1, self.path("a.md"))
        for exc in (OSError(40, "loop"), ValueError("embedded null")):
            with mock.patch("raiya.alaya.os.stat", side_effect=exc):
                self.assertEqual(_absent_local_paths(seed), ())

    def test_only_location_kind_and_str_content(self):
        p = self.path("a.md")
        self.assertEqual(_absent_local_paths(_seed(1, ["x"], kind="決定", content="捨てた: " + p)), ())
        no_kind = _seed(1, ["x"], content="x " + p)
        del no_kind["kind"]  # 欄が無ければ 性向 = 対象外
        self.assertEqual(_absent_local_paths(no_kind), ())
        non_str = _seed(1, ["x"], kind="所在")
        non_str["content"] = 5
        self.assertEqual(_absent_local_paths(non_str), ())

    def test_no_path_location_is_not_dormant(self):
        self.assertEqual(_absent_local_paths(self.loc_seed(1)), ())

    def test_home_tilde_expands_with_home(self):
        home = os.path.join(self.tmpdir, "home")
        os.makedirs(home)
        seed = self.loc_seed(1, "~/notes/a.md")
        with mock.patch.dict(os.environ, {"HOME": home}):
            self.assertEqual(_absent_local_paths(seed), ("~/notes/a.md",))
            os.makedirs(os.path.join(home, "notes"))
            with open(os.path.join(home, "notes", "a.md"), "w") as f:
                f.write("x")
            self.assertEqual(_absent_local_paths(seed), ())

    def test_unexpandable_tilde_is_not_dormant(self):
        seed = self.loc_seed(1, "~/notes/a.md")
        with mock.patch("raiya.alaya.os.path.expanduser", return_value="~/notes/a.md"):
            self.assertEqual(_absent_local_paths(seed), ())
        with mock.patch("raiya.alaya.os.path.expanduser", return_value="relative/a.md"):
            self.assertEqual(_absent_local_paths(seed), ())

    def test_one_stat_per_path(self):
        seed = self.loc_seed(1, self.path("a.md"), self.path("b.md"))
        real = os.stat
        calls = []

        def spy(p, *a, **k):
            if isinstance(p, str) and p.startswith(self.loc):
                calls.append(p)
            return real(p, *a, **k)

        with mock.patch("raiya.alaya.os.stat", side_effect=spy):
            _absent_local_paths(seed)
        self.assertEqual(sorted(calls), sorted([self.path("a.md"), self.path("b.md")]))


class TestCutPathDormancy(_TmpCase):
    """Issue #34: 実際のファイルを置いて、休眠・発芽・索引を見る。"""

    def put(self, name):
        p = self.path(name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write("x")
        return p

    def test_issue_34_existing_japanese_file_is_not_dormant(self):
        p = self.put("29_\u5831\u544a.md")
        seed = self.loc_seed(1, p)
        self.assertEqual(_absent_local_paths(seed), ())
        eng = self.engine([seed])
        self.assertEqual(_ids(eng.recall("資料", project=P)["seeds"]), [1])
        self.assertEqual(_ids(eng.recall("無関係", project=P)["index"]), [1])

    def test_missing_folder_is_still_dormant(self):
        seed = self.loc_seed(1, self.path("gone/29_\u5831\u544a.md"))
        self.assertEqual(_absent_local_paths(seed), (self.path("gone") + "/",))
        eng = self.engine([seed])
        self.assertEqual(_ids(eng.recall("資料", project=P)["seeds"]), [])
        self.assertEqual(_ids(eng.recall("無関係", project=P)["index"]), [])

    def test_missing_file_in_existing_folder_is_not_dormant_limit(self):
        """望ましい動きではない (spec §6): フォルダが在れば、ファイルが消えていても休眠にならない。"""
        self.assertEqual(_absent_local_paths(self.loc_seed(1, self.path("29_\u5831\u544a.md"))), ())

    def test_property_existing_written_name_is_never_dormant(self):
        """§8 の 5 の (c)。名はひらがなと区切りの字を含まない。末尾が `.` の名は除く (今の「文末の句点を落とす」規則の側)。"""
        atoms = ["a", "Z", "7", "_", "-", ".", "..", "+", "@", "%", "~", "\u6f22", "\u5831", "\u30ab", "\u30fc",
                 "\u3005", "\uff71", "\u9fff", "\uf900"]
        rng = random.Random(34)
        written = cut = 0
        for n in range(400):
            parts = []
            for _ in range(rng.randint(1, 3)):
                part = "".join(rng.choice(atoms) for _ in range(rng.randint(1, 5)))
                parts.append(part if part.strip(".") else "d" + part)
            if parts[-1].endswith("."):
                parts[-1] += "a"
            p = self.put("n{}/{}".format(n, "/".join(parts)))
            seed = self.loc_seed(1, p)
            self.assertEqual(_absent_local_paths(seed), (), p)
            written += 1
            cut += p not in extract_local_paths(p)
        self.assertEqual(written, 400)
        self.assertGreater(cut, 100)


class TestDroppedCutPath(_TmpCase):
    """spec 2026-12-24-path-cut-at-kanji-design §10: 切れた path を縮めた後の検査で捨てた content は判定不能 (休眠させない)。
    HOME は自作の tmp に差し替える (終わりに戻る)。"""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"HOME": self.loc})
        patcher.start()
        self.addCleanup(patcher.stop)

    def content_seed(self, content):
        return _seed(1, ["資料"], kind="所在", sansho=E, content=content)

    def check_alive(self, content):
        seed = self.content_seed(content)
        self.assertEqual(_absent_local_paths(seed), (), content)
        eng = self.engine([seed])
        self.assertEqual(_ids(eng.recall("資料", project=P)["seeds"]), [1], content)
        self.assertEqual(_ids(eng.recall("無関係", project=P)["index"]), [1], content)

    def test_dropped_one_level_path_with_another_absent_path(self):
        os.makedirs(self.path("app"))
        self.check_alive("~/app\u914d\u4e0b\u306b\u5728\u308b\u3002\u65e7\u306f ~/old/x.md")

    def test_existing_one_level_file_with_another_absent_path(self):
        self.touch("29_\u5831\u544a.md")
        self.check_alive("~/29_\u5831\u544a.md \u3068 ~/old/x.md")

    def test_slash_command_glued_to_kanji_makes_content_undecidable(self):
        """望ましい動きではない (path かどうかを字で分けられない)。spec §10 の末尾: 消すより出し続ける側に倒す。"""
        self.assertEqual(_absent_local_paths(self.content_seed("/compact\u5f8c\u306f ~/old/x.md")), ())

    def test_cut_path_dropped_by_any_later_check_is_undecidable(self):
        gone = self.path("old/x.md")
        for cut in ("/a\u5831", "/data/home\u914d\u4e0b", "/a/.../b/c\u5831", "/tmp/\u5831"):
            self.assertEqual(_absent_local_paths(self.content_seed(cut + " と " + gone)), (), cut)

    def test_dropped_path_that_was_not_cut_is_as_before(self):
        gone = self.path("old/x.md")
        for other in ("/tmp", "/a/b*", "/a/.../b", "/a/x*\u5831"):
            self.assertEqual(_absent_local_paths(self.content_seed(other + " と " + gone)), (gone,), other)

    def test_kept_cut_path_with_both_absent_is_still_dormant(self):
        seed = self.content_seed("~/gone/29_\u5831\u544a.md と ~/old/x.md")
        self.assertEqual(_absent_local_paths(seed), ("~/gone/", "~/old/x.md"))
        eng = self.engine([seed])
        self.assertEqual(_ids(eng.recall("資料", project=P)["seeds"]), [])

    def test_properties_d_and_e(self):
        """(d) 休眠の content は切れた path を捨てていない。(e) 旧 (終わりの条件なし = db96067) で休眠でなく
        書かれた path のどれかが在る content は、新でも休眠でない。"""
        os.makedirs(self.path("app"))
        os.makedirs(self.path("d/e"))
        self.touch("29_\u5831\u544a.md")
        self.touch("d/e/f.md")
        loc = self.loc
        kept = [loc + "/d/e/f.md", loc + "/d/gone.md", loc + "/gone/29_\u5831\u544a.md", loc + "/d/\u5831\u544a.md",
                "~/d/e", "~/d/e\u914d\u4e0b", "~/old/x.md", "/tmp", "/a/b*", "/a/.../b", "\u8cc7\u6599", "docs/a.md"]
        dropped = ["~/app\u914d\u4e0b", "~/29_\u5831\u544a.md", "/data\u914d\u4e0b", "/a/.../b/c\u5831",
                   "~/x\u30ab"]
        rng = random.Random(34)
        dormant = guarded = 0
        for _ in range(3000):
            pieces = [rng.choice(dropped) if rng.random() < 0.15 else rng.choice(kept)
                      for _ in range(rng.randint(1, 4))]
            content = rng.choice([" ", " と ", "\u3002", "、"]).join(pieces)
            seed = self.content_seed(content)
            new = _absent_local_paths(seed)
            if new:
                dormant += 1
                self.assertFalse(set(pieces) & set(dropped), content)   # (d)
            with mock.patch.object(alaya, "_WORD_AFTER_PATH_RE", re.compile("(?!)")):
                old, old_paths = _absent_local_paths(seed), extract_local_paths(content)
            if not old and any(os.path.exists(os.path.expanduser(p)) for p in old_paths):
                self.assertEqual(new, (), content)   # (e)
                guarded += bool(set(pieces) & set(dropped))
        self.assertGreater(min(dormant, guarded), 100)


class TestDormancyInRecall(_TmpCase):
    def test_dormant_seed_leaves_germination_index_and_count(self):
        gone = self.path("gone.md")
        here = self.touch("here.md")
        eng = self.engine([self.loc_seed(1, gone), self.loc_seed(2, here)])
        r = eng.recall("資料", project=P)
        self.assertEqual(_ids(r["seeds"]), [2])
        # 発芽した 2 は ① に出るので ③ の索引には繰り返さない (layered-memory 計画 §2.3 の 発芽 の門)。
        self.assertEqual(_ids(r["index"]), [])
        self.assertEqual(eng.alaya.seed_count(project=P, purpose="inject"), 1)
        r = eng.recall("無関係", project=P)  # 発芽しない問いなら 2 は索引に出て、休眠の 1 は出ない
        self.assertEqual((_ids(r["seeds"]), _ids(r["index"])), ([], [2]))
        self.assertIn("全 1 件", r["narrative"])

    def test_etaki_also_goes_dormant(self):
        eng = self.engine([self.loc_seed(1, self.path("gone.md"), sansho=H, conds=("資料", "資料2"))])
        r = eng.recall("資料 資料2", project=P)
        self.assertEqual((_ids(r["seeds"]), _ids(r["index"])), ([], []))

    def test_explain_shows_reason_and_paths(self):
        gone = self.path("gone.md")
        x = self.engine([self.loc_seed(1, gone)]).explain_recall("資料", project=P)
        self.assertEqual(x["germination_rejected"][0]["reason"], GERMINATION_REASON_DORMANT.format(gone))
        self.assertEqual(x["index_rejected"][0]["reason"], INDEX_REASON_DORMANT.format(gone))

    def test_recall_equals_explain_recall(self):
        seeds = [
            self.loc_seed(1, self.path("gone.md")),
            self.loc_seed(2, self.touch("here.md")),
            self.loc_seed(3),
        ]
        eng = self.engine(seeds)
        x = eng.explain_recall("資料", project=P)
        r = eng.recall("資料", project=P)
        self.assertEqual(_ids(x["seeds"]), _ids(r["seeds"]))
        self.assertEqual(_ids(x["index"]), _ids(r["index"]))
        self.assertEqual(x["narrative"], r["narrative"])

    def test_japanese_relative_path_location_is_not_dormant(self):
        seed = _seed(1, ["資料"], kind="所在", content="docs/設計書/証拠/x1/y1/ にある")
        self.assertEqual(_absent_local_paths(seed), ())
        eng = self.engine([seed])
        self.assertEqual(_ids(eng.recall("資料", project=P)["seeds"]), [1])
        self.assertEqual(_ids(eng.recall("無関係", project=P)["index"]), [1])

    def test_returns_when_path_comes_back(self):
        p = self.path("later.md")
        eng = self.engine([self.loc_seed(1, p)])
        self.assertEqual(_ids(eng.recall("資料", project=P)["seeds"]), [])
        self.touch("later.md")
        r = eng.recall("資料", project=P)
        self.assertEqual((_ids(r["seeds"]), _ids(r["index"])), ([1], []))  # 発芽したので ③ には繰り返さない
        self.assertEqual(_ids(eng.recall("無関係", project=P)["index"]), [1])

    def test_dormant_seeds_do_not_use_index_cap(self):
        gone = [self.loc_seed(i, self.path("g{}.md".format(i))) for i in range(1, 11)]
        alive = [self.loc_seed(i, self.touch("a{}.md".format(i))) for i in range(11, 13)]
        r = self.engine(alive + gone).recall("無関係", project=P)   # 休眠の 10 件は後に植わった側 = 上限を使うなら生きた 2 件が落ちる並び
        self.assertEqual(_ids(r["index"]), [12, 11])

    def test_unfiltered_views(self):
        gone = self.path("gone.md")
        seed = self.loc_seed(1, gone)
        eng = self.engine([seed])
        self.assertEqual(_ids(eng.alaya.index(project=P, purpose="consolidate")), [1])
        self.assertEqual(_ids(eng.inspect_seeds(project=P)), [1])
        self.assertEqual(eng.audit()["kind_counts"].get("所在"), 1)
        self.assertEqual(eng.alaya.resume_point(P), None)
        resume = self.engine([_seed(1, ["x"], kind="再開点", content="続き " + gone)])
        self.assertEqual(resume.alaya.resume_point(P)["id"], 1)

    def test_other_project_location_is_not_stat(self):
        other = self.loc_seed(1, self.path("gone.md"), project="/home/dev/other")
        eng = self.engine([other])
        real = os.stat
        touched = []

        def spy(p, *a, **k):
            if isinstance(p, str) and p.startswith(self.loc):
                touched.append(p)
            return real(p, *a, **k)

        with mock.patch("raiya.alaya.os.stat", side_effect=spy):
            eng.recall("資料", project=P)
        self.assertEqual(touched, [])

    def _stat_spy(self):
        real = os.stat
        touched = []

        def spy(p, *a, **k):
            if isinstance(p, str) and p.startswith(self.loc):
                touched.append(p)
            return real(p, *a, **k)

        return touched, mock.patch("raiya.alaya.os.stat", side_effect=spy)

    def test_non_location_kinds_are_not_stat(self):
        gone = lambda n: self.path(n)  # noqa: E731
        e_conds = ("資料", "資料2")
        seeds = [
            _seed(1, ["資料", "資料2"], kind="性向", content="いつも " + gone("d.md")),
            _seed(2, ["x"], kind="再開点", content="続きは " + gone("r.md")),
            self.loc_seed(3, gone("s.md"), superseded_by=9),
            self.loc_seed(4, conds=e_conds),  # 圓成實 (path 無し = stat しない)
            self.loc_seed(5, gone("h.md"), sansho=H, conds=e_conds),  # 双子に隠れる 依他起
        ]
        for inject in ("0", "1"):
            with mock.patch.dict(os.environ, {INJECT_DISPOSITIONS_ENV: inject}):
                eng = self.engine(seeds)
                touched, patcher = self._stat_spy()
                with patcher:
                    r = eng.recall("資料 資料2", project=P, session_start=True)
                self.assertEqual(touched, [], inject)
                self.assertEqual(r["resume"]["id"], 2)

    def test_two_stats_per_recall(self):
        # 判定は `_circle_verdicts` の 1 回にまとまったので、path ごとに高々 2 回 (発芽で 1 回・③ で 1 回)。
        # 層化の前は germinate / index / seed_count の 3 回だった。
        eng = self.engine([self.loc_seed(1, self.path("gone.md"))])
        touched, patcher = self._stat_spy()
        with patcher:
            eng.recall("資料", project=P)
        self.assertEqual(len(touched), 2)
        touched, patcher = self._stat_spy()
        with patcher:
            eng.explain_recall("資料", project=P)
        self.assertEqual(len(touched), 2)

    def test_dormancy_writes_nothing_to_seeds(self):
        eng = self.engine([self.loc_seed(1, self.path("gone.md"))])
        before = _tree_digest(self.state)
        eng.explain_recall("資料", project=P)
        self.assertEqual(_tree_digest(self.state), before)
        eng.recall("資料", project=P)
        s = eng.inspect_seeds(project=P)[0]
        self.assertIsNone(s["superseded_by"])
        self.assertEqual((s["history"], s["strength"], s["miss_streak"], s["fire_count"]), ([], 1, 0, 0))


class TestVerdictsArePure(_TmpCase):
    def test_verdicts_do_not_change_seeds(self):
        seeds = [
            self.loc_seed(1, self.path("gone.md")),
            self.loc_seed(2, self.touch("here.md")),
            self.loc_seed(3, sansho=H, conds=("資料", "資料2")),
        ]
        eng = self.engine(seeds)
        before = copy.deepcopy(eng.alaya.state["seeds"])
        eng.alaya._germination_verdicts("資料 資料2", (), project=P)
        eng.alaya._index_verdicts(P, "inject")
        eng.alaya._index_verdicts(P, "consolidate")
        _absent_local_paths(eng.alaya.state["seeds"][0])
        self.assertEqual(eng.alaya.state["seeds"], before)


class TestTieOrder(_TmpCase):
    def test_equal_seeds_germinate_oldest_first_and_index_newest_first(self):
        seeds = [self.loc_seed(i, self.touch("t{}.md".format(i))) for i in (1, 2)]
        eng = self.engine(seeds)
        self.assertEqual(_ids(eng.explain_recall("資料", project=P)["seeds"]), [1, 2])
        # 発芽した種子は ③ に出ないので、索引の並びは発芽しない問いで見る。
        self.assertEqual(_ids(eng.recall("無関係", project=P)["index"]), [2, 1])

    def test_supersede_style_content_change_does_not_move_rank(self):
        seeds = [self.loc_seed(i, self.touch("t{}.md".format(i))) for i in (1, 2)]
        seeds[0]["content"] = "資料は {} に移った。".format(self.touch("new.md"))
        r = self.engine(seeds).recall("無関係", project=P)  # 発芽した種子は ③ に出ないので発芽しない問いで見る
        self.assertEqual(_ids(r["index"]), [2, 1])


class TestFixtureContentsHaveNoPaths(unittest.TestCase):
    """決定論の受領書の fixture の content は extract_local_paths が () を返すものに限る (spec §6)。"""

    def test_receipt_harness_proposals(self):
        import receipt_harness

        contents = []

        def walk(obj, depth=0):
            if depth > 4:
                return
            if isinstance(obj, receipt_harness.ScriptedItem):
                contents.append(obj.proposal.get("content"))
            elif isinstance(obj, (tuple, list)):
                for x in obj:
                    walk(x, depth + 1)

        for value in vars(receipt_harness).values():
            walk(value)
        self.assertGreater(len(contents), 10)
        for content in contents:
            self.assertEqual(extract_local_paths(content), (), content)

    def test_recall_fixture_seeds(self):
        import receipt_harness

        seeds, _ = receipt_harness._load_recall_fixture()
        self.assertGreater(len(seeds), 10)
        for seed in seeds:
            self.assertEqual(extract_local_paths(seed.get("content")), (), seed["id"])


if __name__ == "__main__":
    unittest.main()
