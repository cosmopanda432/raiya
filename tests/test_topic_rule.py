"""題の規則: 決定の形の「何についてか」(題) を、引用した文と、その言が答えている本文から取る
(設計書 2026-12-16-topic-rule-design.md §2・§7)。

LLM は呼ばない。テストは自分で作った `tempfile.mkdtemp` だけを作り、それだけを消す。
新しい定数・関数は、テストの本体の中で `alaya.X` として引く (モジュールの先頭で import しない)。
"""
import os
import shutil
import sys
import tempfile
import unittest

os.environ["RAIYA_CONFIG"] = ""

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import alaya, engine, manas, markers, sansho  # noqa: E402
from raiya.alaya import APPROVAL_PAIR_NOTE  # noqa: E402
from raiya.ledger import LedgerTurn  # noqa: E402
from tests._state_fixture import alaya_store_at  # noqa: E402
from tests._same_as import assert_echo_group, assert_no_record_rule, assert_planted_apart  # noqa: E402

PROJ = "/proj/topic"
COND = ["SQLite"]
BODY = "DB には SQLite を使う案があります。"   # 題 (SQLite) を持つ assistant の本文
GO = "それで進める"                              # 題も承認の語も持たない user の言
DB_Q = "どうしますか"
UNRELATED = "別件の答えです。"


def _row(user, assistant="了解です", prior=None, ledger_id=1, project=PROJ):
    return LedgerTurn(user_text=user, assistant_text=assistant, id=ledger_id, project=project, prior_assistant_text=prior)


def _proposal(evidence, conds=COND, kind="決定", content="DB は SQLite を使う", **kw):
    p = {
        "content": content, "conditions": list(conds), "polarity": "無記", "kind": kind,
        "evidence": [{"source": s, "span": sp} for s, sp in evidence],
    }
    p.update(kw)
    return p


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)
        self.store = self._store()

    def _store(self):
        d = tempfile.mkdtemp(dir=self.tmpdir)
        store = alaya_store_at(os.path.join(d, "alaya.json"), os.path.join(d, "imprint_log.json"))
        store.begin_new_life()
        return store

    def imp(self, rows, evidence, store=None, conds=COND, **kw):
        window = engine._gate_window(rows)
        imprint_kw = {k: kw.pop(k) for k in ("session_by_turn", "injected_by_turn", "replacement_for") if k in kw}
        return (store or self.store).imprint(window, _proposal(evidence, conds=conds, **kw), **imprint_kw)

    def resolve(self, rows, evidence, conds=COND, session_by_turn=None):
        """`evaluate_proposal` → `_resolve_kind` だけ (純関数)。戻り値 `(kind, note)`。"""
        gate = engine._gate_window(rows)
        d = sansho.evaluate_proposal(_proposal(evidence, conds=conds), gate)
        return alaya._resolve_kind(
            _proposal(evidence, conds=conds), d["spans"], d["grounded_conditions"], gate, session_by_turn=session_by_turn)

    def borrow_rows(self, user=GO, body=BODY):
        """題を持つ本文の次の往復で、user が `user` を言う窓。"""
        return [_row(DB_Q, body, ledger_id=1), _row(user, "了解です", ledger_id=2)]


class TestTopicFromBody(_Base):
    """題を前の本文から取る (§2 の 2)。"""

    def test_user_only_borrows_previous_own_body(self):
        r = self.imp(self.borrow_rows(), [("user", GO)])
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertEqual(r["seed"]["sansho"], "圓成實")
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        self.assertNotIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_user_only_without_topic_in_body_stays_disposition(self):
        # 縁は窓のどこかに接地するが (最初の user の本文)、直前の assistant の本文には無い
        rows = [_row("SQLite はどうしますか", UNRELATED, ledger_id=1), _row(GO, "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", GO)])
        self.assertEqual(r["kind"], "性向")
        self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        # 対照: 直前の本文に題が在れば決定
        r2 = self.imp(self.borrow_rows(), [("user", GO)], store=self._store())
        self.assertEqual(r2["kind"], "決定")

    def test_prior_assistant_text_is_the_body_when_present(self):
        # 往復の欄 `prior_assistant_text` が在れば、それが答えている本文 (直前の往復の自分の本文より先)
        rows = [_row(DB_Q, BODY, ledger_id=1), _row(GO, "了解です", prior=UNRELATED, ledger_id=2)]
        r = self.imp(rows, [("user", GO)], conds=["SQLite"])
        self.assertEqual(r["kind"], "性向", r["reason"])
        rows = [_row(DB_Q, UNRELATED, ledger_id=1), _row(GO, "了解です", prior=BODY, ledger_id=2)]
        r = self.imp(rows, [("user", GO)], store=self._store())
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])

    def test_body_older_than_the_previous_turn_is_not_read(self):
        rows = [_row(DB_Q, BODY, ledger_id=1), _row("別件です", UNRELATED, ledger_id=2), _row(GO, "了解です", ledger_id=3)]
        r = self.imp(rows, [("user", GO)])
        self.assertEqual(r["kind"], "性向", r["reason"])
        rows[1] = _row("別件です", BODY, ledger_id=2)   # 直前の本文に在れば取る
        r = self.imp(rows, [("user", GO)], store=self._store())
        self.assertEqual(r["kind"], "決定", r["reason"])

    def test_body_of_another_session_is_not_read(self):
        rows = self.borrow_rows()
        self.assertEqual(self.resolve(rows, [("user", GO)], session_by_turn=["s", "s"])[0], "決定")
        self.assertEqual(self.resolve(rows, [("user", GO)], session_by_turn=["s", "t"])[0], "性向")
        self.assertEqual(self.resolve(rows, [("user", GO)], session_by_turn=[None, "t"])[0], "性向")
        # 座の列の長さが窓と合わなければ、全往復が 1 つの座 (`_approval_pair` と同じ扱い)
        self.assertEqual(self.resolve(rows, [("user", GO)], session_by_turn=["s"])[0], "決定")
        self.assertEqual(self.resolve(rows, [("user", GO)], session_by_turn=["s", "t", "t"])[0], "決定")
        self.assertEqual(self.resolve(rows, [("user", GO)], session_by_turn=None)[0], "決定")
        # 間に別の座の往復が挟まるときは、同じ座の直前の往復を取る
        mid = [_row(DB_Q, BODY, ledger_id=1), _row("別件", UNRELATED, ledger_id=2), _row(GO, "了解です", ledger_id=3)]
        self.assertEqual(self.resolve(mid, [("user", GO)], session_by_turn=["s", "t", "s"])[0], "決定")
        self.assertEqual(self.resolve(mid, [("user", GO)], session_by_turn=["s", "s", "s"])[0], "性向")

    def test_quote_question_part_counts_as_topic(self):
        # 引用の問いの部分に題が在り、問いでない部分が空でない
        q = "SQLite にしますか？ " + GO
        rows = [_row(DB_Q, UNRELATED, ledger_id=1), _row(q, "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", q)])
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])

    def test_question_only_quote_is_not_a_decision(self):
        # 証: 問いの文を除いた残りが空なら、題が前の本文に在っても成り立たない
        q = "SQLite にしますか？"
        rows = [_row(DB_Q, BODY, ledger_id=1), _row(q, "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", q)])
        self.assertEqual(r["kind"], "性向", r["reason"])
        self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        # 対照: 問いでない部分が在れば決定
        q2 = q + " " + GO
        rows = [_row(DB_Q, BODY, ledger_id=1), _row(q2, "了解です", ledger_id=2)]
        self.assertEqual(self.imp(rows, [("user", q2)], store=self._store())["kind"], "決定")

    def test_preference_marker_in_remainder_blocks_borrowing(self):
        pref = "それを使ってほしい"
        r = self.imp(self.borrow_rows(user=pref), [("user", pref)])
        self.assertEqual(r["kind"], "性向", r["reason"])
        r2 = self.imp(self.borrow_rows(user="それを使う"), [("user", "それを使う")], store=self._store())
        self.assertEqual(r2["kind"], "決定", r2["reason"])

    def test_user_span_with_assistant_quote_borrows(self):
        r = self.imp(self.borrow_rows(), [("assistant", BODY), ("user", GO)])
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertEqual(r["seed"]["sansho"], "依他起")
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])


class TestApprovalPairTopic(_Base):
    """承認の対で、助ける側の引用の題を、引用 (問いの部分も含む) か同じ本文に求める。"""

    def test_topic_only_in_same_body(self):
        quote = "次は実装を進めます。"
        body = "DB には SQLite を使います。" + quote
        rows = [_row(DB_Q, body, ledger_id=1), _row("推奨でGO", "了解です", ledger_id=2)]
        r = self.imp(rows, [("assistant", quote), ("user", "推奨でGO")])
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])
        self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        # 対照: 題が同じ本文に無く、ほかの往復の本文に在るだけなら対にならない
        rows = [_row("SQLite の件です", UNRELATED, ledger_id=1), _row(DB_Q, quote, ledger_id=2), _row("推奨でGO", "了解です", ledger_id=3)]
        r = self.imp(rows, [("assistant", quote), ("user", "推奨でGO")], store=self._store())
        self.assertEqual(r["kind"], "性向", r["reason"])

    def test_topic_only_in_question_of_quote(self):
        quote = "SQLite でよいですか？"
        rows = [_row(DB_Q, quote, ledger_id=1), _row("推奨でGO", "了解です", ledger_id=2)]
        r = self.imp(rows, [("assistant", quote), ("user", "推奨でGO")])
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_topic_in_prior_body_when_quote_is_in_prior(self):
        quote = "次は実装を進めます。"
        prior = "DB には SQLite を使います。" + quote
        rows = [_row("推奨でGO", "了解です", prior=prior, ledger_id=1)]
        gate = engine._gate_window(rows)
        d = sansho.evaluate_proposal(_proposal([("assistant", quote), ("user", "推奨でGO")]), gate)
        self.assertEqual(alaya._approval_pair(d["spans"], d["grounded_conditions"], gate), (1, 0))


class TestCannotBorrow(_Base):
    """題を借りられない言 (§7.5 の 1): 承認の語・「ok」・「保留」を引用に含む利用者の言。"""

    TEXTS = ("no go", "go back", "まだGOしない", "push以外、全部GO", "shipper GO", "ok", "設計とpush、保留")

    def test_texts_do_not_borrow_but_sibling_does(self):
        # 同じ窓の形・同じ縁で、借りない言は 性向、借りる言 (GO) は 決定。借りる言が決定にならなければ、このテストは何も決めない
        control = self.imp(self.borrow_rows(user=GO), [("user", GO)])
        self.assertEqual(control["kind"], "決定", control["reason"])
        for t in self.TEXTS:
            with self.subTest(t=t):
                r = self.imp(self.borrow_rows(user=t), [("user", t)], store=self._store())
                self.assertEqual(r["kind"], "性向", r["reason"])
                self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])

    def test_hold_role_exists(self):
        self.assertIn("hold", markers.ROLES)
        self.assertEqual(markers.MARKERS["ja"]["hold"], ("保留",))
        self.assertEqual(markers.MARKERS["en"]["hold"], ())
        self.assertEqual(alaya.HOLD_MARKERS, ("保留",))
        # 既存の役の語は変えない (approval_negation の「保留」はそのまま)
        self.assertIn("保留", markers.MARKERS["ja"]["approval_negation"])

    def test_quote_with_topic_in_its_own_remainder_is_still_a_decision(self):
        # 「案3でGO」は今のまま: 引用そのものの問いでない部分に縁が在れば、今までどおり決定 (題の借用ではない)
        for t, cond in (("案3でGO", "案3"), ("SQLite でGO", "SQLite"), ("SQLite で ok", "SQLite"), ("SQLite は保留", "SQLite")):
            with self.subTest(t=t):
                rows = [_row(DB_Q, UNRELATED, ledger_id=1), _row(t, "了解です", ledger_id=2)]
                r = self.imp(rows, [("user", t)], conds=[cond], store=self._store())
                self.assertEqual(r["kind"], "決定", r["reason"])
                self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
                self.assertNotIn(APPROVAL_PAIR_NOTE, r["reason"])

    def test_barred_quote_does_not_borrow_question_part_either(self):
        # 問いの部分の題も借りない (引用そのものの問いでない部分だけ)
        t = "SQLite にしますか？ GO"
        rows = [_row(DB_Q, UNRELATED, ledger_id=1), _row(t, "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", t)], store=self._store())
        self.assertEqual(r["kind"], "性向", r["reason"])
        t2 = "SQLite にしますか？ " + GO
        rows = [_row(DB_Q, UNRELATED, ledger_id=1), _row(t2, "了解です", ledger_id=2)]
        self.assertEqual(self.imp(rows, [("user", t2)], store=self._store())["kind"], "決定")

    def test_word_boundary_for_ok(self):
        # 「ok」は語の境つき (token・book は承認の相伴語でない)
        for t in ("token にする", "book にする"):
            with self.subTest(t=t):
                r = self.imp(self.borrow_rows(user=t), [("user", t)], store=self._store())
                self.assertEqual(r["kind"], "決定", r["reason"])


class TestPureTopicFunction(_Base):
    """決定の形の 2 つの判定が共有する純関数。"""

    def _spans(self, rows, evidence, conds=COND):
        gate = engine._gate_window(rows)
        d = sansho.evaluate_proposal(_proposal(evidence, conds=conds), gate)
        return d, gate

    def test_user_span_reads_previous_body(self):
        d, gate = self._spans(self.borrow_rows(), [("user", GO)])
        sp = d["spans"][0]
        seats = [None, None]
        self.assertTrue(alaya._topic_in_quote_or_body(sp, ["sqlite"], gate, seats))
        self.assertFalse(alaya._topic_in_quote_or_body(sp, ["redis"], gate, seats))
        self.assertFalse(alaya._topic_in_quote_or_body(sp, ["sqlite"], gate, ["s", "t"]))

    def test_assistant_span_reads_its_own_body_not_the_user_text(self):
        quote = "次は実装を進めます。"
        rows = [_row("SQLite の件", "DB には SQLite を使います。" + quote, ledger_id=1), _row("推奨でGO", "了解です", ledger_id=2)]
        d, gate = self._spans(rows, [("assistant", quote), ("user", "推奨でGO")])
        sp = next(s for s in d["spans"] if s["sansho"] != "圓成實")
        self.assertTrue(alaya._topic_in_quote_or_body(sp, ["sqlite"], gate, [None, None]))
        self.assertFalse(alaya._topic_in_quote_or_body(sp, ["go"], gate, [None, None]))

    def test_blank_condition_is_not_topic(self):
        # 空白だけ・空の縁はどの引用・本文にも一致させない (一致させると、題の無い言が決定になる)
        d, gate = self._spans(self.borrow_rows(), [("user", GO)])
        self.assertEqual(alaya._folded_conds([" ", "", "SQLite", 3, "　"]), ["sqlite"])
        self.assertFalse(alaya._topic_in_quote_or_body(d["spans"][0], [], gate, [None, None]))
        self.assertIsNone(alaya._decision_form_how(d["spans"], [" ", ""], gate))
        self.assertEqual(alaya._decision_form_how(d["spans"], [" ", "SQLite"], gate), "borrowed")


class TestTwoJudgmentsShareTopic(_Base):
    """利用者の断定の形 (`_decision_form_in_grounded_spans`) と承認の対 (`_approval_pair`) が、同じ関数で題を見る。"""

    def test_both_judgments_call_the_shared_function(self):
        calls = []
        real = alaya._topic_in_quote_or_body

        def spy(*a, **k):
            calls.append(a[0]["sansho"])
            return real(*a, **k)

        alaya._topic_in_quote_or_body = spy
        try:
            self.resolve(self.borrow_rows(), [("user", GO)])
            self.assertIn("圓成實", calls)
            calls.clear()
            quote = "次は実装を進めます。"
            rows = [_row(DB_Q, "DB には SQLite を使います。" + quote, ledger_id=1), _row("推奨でGO", "了解です", ledger_id=2)]
            self.resolve(rows, [("assistant", quote), ("user", "推奨でGO")])
            self.assertIn("依他起", calls)
        finally:
            alaya._topic_in_quote_or_body = real


class TestValueDivergenceWithBorrowedTopic(_Base):
    """設計書 §7.3 の 2・3 行目: 題を借りた決定・承認の対が、別の値の種子に併合されず別に残る。"""

    OLD = ["検査用のログ", "保存期間", "30日"]
    NEW = ["検査用のログ", "保存期間", "60日"]
    DIRECT30 = "検査用のログの保存期間は30日にした。"
    DIRECT60 = "検査用のログの保存期間を60日にして。"
    ASK = "検査用のログの保存期間を決めたい"
    SAY30 = "検査用のログの保存期間を30日にする案があります。"
    SAY60 = "検査用のログの保存期間を60日にする案があります。"
    REC30 = "**推奨: 案2（保存期間30日）**"
    REC60 = "**推奨: 案2（保存期間60日）**"
    C30 = "検査用ログの保存期間は30日を採用。"
    C60 = "検査用ログの保存期間は60日に変更。"

    def direct(self, store, user, conds, content):
        rows = [_row(self.ASK, "了解です", ledger_id=1), _row(user, "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", user)], store=store, conds=conds, content=content)
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        return r

    def borrowed(self, store, say, conds, content, **kw):
        rows = [_row(self.ASK, say, ledger_id=1), _row(GO, "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", GO)], store=store, conds=conds, content=content, **kw)
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        return r

    def pair(self, store, rec, conds, content):
        rows = [_row(self.ASK, "3 案あります。" + rec, ledger_id=1), _row("推奨でGO", "了解です", ledger_id=2)]
        r = self.imp(rows, [("assistant", rec), ("user", "推奨でGO")], store=store, conds=conds, content=content)
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])
        return r

    def assert_separate(self, first, second, store):
        self.assertTrue(second["is_new"], second["reason"])
        self.assertNotEqual(first["seed"]["id"], second["seed"]["id"])
        self.assertIn("値の食い違い", second["reason"])
        seeds = {s["id"]: s for s in store.list_seeds()}
        self.assertEqual(len(seeds), 2)
        self.assertEqual(seeds[first["seed"]["id"]]["strength"], first["seed"]["strength"])

    def test_direct_then_borrowed(self):
        store = self._store()
        first = self.direct(store, self.DIRECT30, self.OLD, self.C30)
        second = self.borrowed(store, self.SAY60, self.NEW, self.C60)
        self.assert_separate(first, second, store)

    def test_borrowed_then_direct(self):
        store = self._store()
        first = self.borrowed(store, self.SAY30, self.OLD, self.C30)
        second = self.direct(store, self.DIRECT60, self.NEW, self.C60)
        self.assert_separate(first, second, store)

    def test_pair_then_pair(self):
        store = self._store()
        first = self.pair(store, self.REC30, self.OLD, self.C30)
        second = self.pair(store, self.REC60, self.NEW, self.C60)
        self.assert_separate(first, second, store)

    def test_borrowed_then_borrowed(self):
        store = self._store()
        first = self.borrowed(store, self.SAY30, self.OLD, self.C30)
        second = self.borrowed(store, self.SAY60, self.NEW, self.C60)
        self.assert_separate(first, second, store)

    def test_same_value_borrowed_still_merges(self):
        # 値が同じなら食い違わない (名指しの強化は組になる)。VD を広げすぎていない対照
        store = self._store()
        first = self.borrowed(store, self.SAY30, self.OLD, self.C30)
        second = self.borrowed(store, self.SAY30, self.OLD, self.C30, action="reinforce", target_id=first["seed"]["id"])
        self.assertTrue(second.get("reinforced"), second["reason"])
        self.assertEqual(second["same_as"], first["seed"]["id"])
        self.assertNotIn("値の食い違い", second["reason"])

    def test_direct_decision_vd_unchanged(self):
        # 直に言った決定の VD: 本文は読まない。利用者の言が値を言わず、本文だけが新しい値を言っても、直の決定は食い違いにしない
        store = self._store()
        self.direct(store, self.DIRECT30, self.OLD, self.C30)
        rows = [_row(self.ASK, self.SAY60, ledger_id=1), _row("検査用のログの保存期間は決まった。", "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", "検査用のログの保存期間は決まった。")], store=store, conds=self.NEW, content=self.C60)
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        self.assertNotIn("値の食い違い", r["reason"])


class TestSupersedeWithBorrowedTopic(_Base):
    """題を借りた種子を置き換える側・される側 (設計書 §7.3 の 1 行目)。"""

    OLD = ["DB", "SQLite"]
    NEW = ["DB", "Postgres"]

    def _direct(self, store):
        rows = [_row("DB はどうしますか", "了解です", ledger_id=1), _row("DB は SQLite にした", "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", "DB は SQLite にした")], store=store, conds=self.OLD, content="DB は SQLite")
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        return r

    def _borrowed(self, store, say, conds, content, **kw):
        rows = [_row("DB はどうしますか", say, ledger_id=1), _row(GO, "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", GO)], store=store, conds=conds, content=content, **kw)
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        return r

    def test_borrowed_replaces_direct(self):
        store = self._store()
        first = self._direct(store)
        r = self._borrowed(store, "DB は Postgres にする案があります。", self.NEW, "DB は Postgres",
                           action="supersede", target_id=first["seed"]["id"])
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(r["seed"]["id"], first["seed"]["id"])
        self.assertEqual(r["seed"]["content"], "DB は Postgres")

    def test_direct_replaces_borrowed(self):
        store = self._store()
        first = self._borrowed(store, "DB は Postgres にする案があります。", self.NEW, "DB は Postgres")
        rows = [_row("DB はどうしますか", "了解です", ledger_id=1), _row("DB は SQLite にした", "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", "DB は SQLite にした")], store=store, conds=self.OLD, content="DB は SQLite",
                     action="supersede", target_id=first["seed"]["id"])
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(r["seed"]["id"], first["seed"]["id"])
        self.assertEqual(r["seed"]["content"], "DB は SQLite")

    def test_borrowed_replaces_borrowed(self):
        store = self._store()
        first = self._borrowed(store, "DB は SQLite にする案があります。", self.OLD, "DB は SQLite")
        r = self._borrowed(store, "DB は Postgres にする案があります。", self.NEW, "DB は Postgres",
                           action="supersede", target_id=first["seed"]["id"])
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(r["seed"]["content"], "DB は Postgres")
        self.assertEqual(len(r["seed"]["history"]), 1)


class TestEchoGateOnBorrowedTopic(_Base):
    """復唱の門 EC2' を、題を借りた決定にも承認の対と同じに当てる (§7.5 の 3)。"""

    CONDS = ["DB", "SQLite", "軽量", "組み込み", "保存先"]   # S と DB・SQLite を共有し、ほかの縁で S と似すぎない (類似併合に入らない)
    ASSIST = "DB は SQLite を使う案があります。軽量で組み込みの保存先です。"
    S_ASSIST = "案3: DB は SQLite を使う案があります。"   # S は縁「案3」も持つ (R' は S の縁をすべて span が言うときだけ働くので、ここでは EC2' だけが働く)

    def _injected_seed(self):
        """注入済みの依他起の種子 S (決定・縁 案3・DB・SQLite) を植えて id を返す。"""
        rows = [_row("DB はどうしますか", "3 案あります。" + self.S_ASSIST, ledger_id=1), _row("推奨でGO", "了解です", ledger_id=2)]
        r = self.imp(rows, [("assistant", self.S_ASSIST), ("user", "推奨でGO")], conds=["案3", "DB", "SQLite"], content="DB は SQLite を使う")
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.store.begin_new_life()
        return r["seed"]["id"]

    def _borrowed(self, evidence, injected):
        rows = [_row("DB はどうしますか", self.ASSIST, ledger_id=11), _row(GO, "了解です", ledger_id=12)]
        # content は S に似せる (似ていれば復唱の組になり、当たった規則が注記に残る)
        return self.imp(rows, evidence, conds=self.CONDS, content="DB は SQLite を使う", injected_by_turn=injected, session_by_turn=["s", "s"])

    def test_assistant_quote_with_injected_seed_is_recorded_only(self):
        sid = self._injected_seed()
        strength = self.store.get_by_ids([sid])[0]["strength"]
        r = self._borrowed([("assistant", self.ASSIST), ("user", GO)], {0: {sid}})
        assert_echo_group(self, self.store, r, sid, strength)
        self.assertIn("EC2'", r["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        # 対照: 注入されていなければ植わる
        r2 = self._borrowed([("assistant", self.ASSIST), ("user", GO)], {})
        assert_no_record_rule(self, r2)
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r2["reason"])

    def test_without_assistant_quote_the_gate_does_not_act(self):
        sid = self._injected_seed()
        r = self._borrowed([("user", GO)], {0: {sid}, 1: {sid}})
        assert_no_record_rule(self, r)
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        self.assertIsNotNone(r["seed"])


class TestTwinAndRequestEchoOnBorrowedTopic(_Base):
    """双子照合・復唱 (R'・同 session の復唱) が、題を借りた決定にも今までの規則のまま働く。"""

    CONDS = ["DB", "SQLite"]
    ASSIST = "DB は SQLite を使う案があります。"
    CONTENT = "DB は SQLite を使う"

    def _mixed(self, store, injected=None, **kw):
        """題を借りた、user の言 + 助ける側の引用 の提案 (依他起)。"""
        rows = [_row("DB はどうしますか", self.ASSIST, ledger_id=1), _row(GO, "了解です", ledger_id=2)]
        r = self.imp(rows, [("assistant", self.ASSIST), ("user", GO)], store=store, conds=self.CONDS, content=self.CONTENT,
                     injected_by_turn=injected, session_by_turn=["s", "s"], **kw)
        return r

    def test_twin_match_applies_to_borrowed_mixed_proposal(self):
        store = self._store()
        h = self._mixed(store)
        self.assertEqual((h["kind"], h["sansho"]), ("決定", "依他起"), h["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, h["reason"])
        # 同じ縁を言った 圓成實 の決定 E が H を隠す
        rows = [_row("DB はどうしますか", "了解です", ledger_id=11), _row("DB は SQLite にした", "了解です", ledger_id=12)]
        e = self.imp(rows, [("user", "DB は SQLite にした")], store=store, conds=self.CONDS, content="DB は SQLite に決定")
        self.assertEqual((e["kind"], e["sansho"]), ("決定", "圓成實"), e["reason"])
        again = self._mixed(store)
        # 利用者の言が在る双子は植える (組にはしない。H は変わらない)
        assert_planted_apart(self, again)
        self.assertIn("記録のみにしない (#{})".format(h["seed"]["id"]), again["reason"])
        self.assertEqual(store.get_by_ids([h["seed"]["id"]])[0]["strength"], h["seed"]["strength"])

    def test_request_echo_applies_to_borrowed_mixed_proposal(self):
        # R': 注入済みの依他起の種子 S の値 (assistant の span にだけ在る縁) を、user の題を借りた言が言わない復唱は強さに数えない
        store = self._store()
        first = self._mixed(store)
        self.assertEqual(first["kind"], "決定", first["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, first["reason"])
        store.begin_new_life()
        sid = first["seed"]["id"]
        again = self._mixed(store, injected={0: {sid}}, action="reinforce", target_id=sid)   # R' は名指しの腕で働く (§9.2)
        assert_echo_group(self, store, again, sid, first["seed"]["strength"])
        self.assertIn("R':", again["reason"])


class TestPartialQuoteOfBarredTurn(_Base):
    """§7.6 の 1: 引用が往復の一部だけでも、往復に保留・承認と読めない承認の語の文が在れば題を借りない。"""

    STOPPED = (
        ("まだGOしない。もう少し考える", "もう少し考える"),
        ("まだGOしない\nもう少し考える", "もう少し考える"),
        ("push以外、全部GO。残りは後で", "残りは後で"),
        ("push以外、全部GO\n残りは後で", "残りは後で"),
        ("設計は保留。先に進める", "先に進める"),
        ("設計は保留\n先に進める", "先に進める"),
        ("no go. let's think more", "let's think more"),
        ("no go\nlet's think more", "let's think more"),
    )
    PASSING = (
        ("A\nGO", "A"),
        ("案 B\nGO", "案 B"),
        ("移動して\n参照先はリンクでok", "移動して"),
    )

    def test_partial_quote_of_barred_turn_does_not_borrow(self):
        for turn_text, quote in self.STOPPED:
            with self.subTest(turn=turn_text):
                r = self.imp(self.borrow_rows(user=turn_text), [("user", quote)], store=self._store())
                self.assertEqual(r["kind"], "性向", r["reason"])
                self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])

    def test_partial_quote_of_ordinary_turn_still_borrows(self):
        for turn_text, quote in self.PASSING:
            with self.subTest(turn=turn_text):
                r = self.imp(self.borrow_rows(user=turn_text), [("user", quote)], store=self._store())
                self.assertEqual(r["kind"], "決定", r["reason"])
                self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])

    def test_vd_bodies_use_the_same_judgement(self):
        # `_topic_bodies` の借りられるかの判定も同じ関数 (往復に保留が在れば本文を足さない)
        rows = self.borrow_rows(user="設計は保留。先に進める")
        gate = engine._gate_window(rows)
        d = sansho.evaluate_proposal(_proposal([("user", "先に進める")]), gate)
        self.assertEqual(alaya._topic_bodies(d["spans"], gate, None, user_side=True), [])
        rows = self.borrow_rows(user="案 B\nGO")
        gate = engine._gate_window(rows)
        d = sansho.evaluate_proposal(_proposal([("user", "案 B")]), gate)
        self.assertEqual(alaya._topic_bodies(d["spans"], gate, None, user_side=True), [BODY])


class TestOrderPairBeforeBorrowed(_Base):
    def test_pair_note_wins_over_borrowed(self):
        rec = "**推奨: 案2（DB は SQLite）**"
        rows = [_row(DB_Q, "3 案あります。" + rec, ledger_id=1), _row("推奨でGO。" + GO, "了解です", ledger_id=2)]
        evidence = [("assistant", rec), ("user", "推奨でGO"), ("user", GO)]
        kind, note = self.resolve(rows, evidence)
        self.assertEqual((kind, note), ("決定", APPROVAL_PAIR_NOTE))
        # 借りた形も立つ窓であることの対照: 承認の対の検査を外した言い方 (assistant の引用なし) では借りた形
        self.assertEqual(self.resolve(rows, [("user", GO)]), ("決定", alaya.TOPIC_BORROWED_NOTE))
        r = self.imp(rows, evidence)
        self.assertIn(APPROVAL_PAIR_NOTE, r["reason"])
        self.assertNotIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])
        go = next(s for s in r["spans"] if s["span"] == "推奨でGO")
        self.assertEqual(go["turn_index"], 1)


class TestSameValueReapproval(_Base):
    """§7.6 の 2: 同じ値の再承認に数字つきの縁が足されただけなら併合。値の縁が入れ替わったら別に残す。"""

    OLD = ["検査用のログ", "保存期間", "30日"]
    ASK = "検査用のログの保存期間を決めたい"
    SAY = "検査用のログの保存期間を30日にする案があります (案2・Issue #25 の続き、3 本のテストを足します)。"
    REC = "**推奨: 案2（保存期間30日・Issue #25 の続き・3 本）**"
    CONTENT = "検査用ログの保存期間は30日を採用。"

    def borrowed(self, store, conds, **kw):
        rows = [_row(self.ASK, self.SAY, ledger_id=1), _row(GO, "了解です", ledger_id=2)]
        return self.imp(rows, [("user", GO)], store=store, conds=conds, content=self.CONTENT, **kw)

    def pair(self, store, conds, **kw):
        rows = [_row(self.ASK, "3 案あります。" + self.REC, ledger_id=1), _row("推奨でGO", "了解です", ledger_id=2)]
        return self.imp(rows, [("assistant", self.REC), ("user", "推奨でGO")], store=store, conds=conds, content=self.CONTENT, **kw)

    def _check(self, make, expect_note):
        for extra in (["案2"], ["Issue #25"]):
            with self.subTest(extra=extra):
                store = self._store()
                first = make(store, self.OLD)
                self.assertEqual(first["kind"], "決定", first["reason"])
                self.assertIn(expect_note, first["reason"])
                second = make(store, self.OLD + extra, action="reinforce", target_id=first["seed"]["id"])
                self.assertTrue(second.get("reinforced"), second["reason"])
                self.assertEqual(second["same_as"], first["seed"]["id"], second["reason"])
                self.assertNotIn("値の食い違い", second["reason"])
                self.assertEqual(len(alaya.current_seeds(store.list_seeds())), 1)
        with self.subTest(extra="30日が3本に入れ替わる"):
            store = self._store()
            first = make(store, self.OLD)
            second = make(store, ["検査用のログ", "保存期間", "3 本"])
            self.assertTrue(second["is_new"], second["reason"])
            self.assertIn("値の食い違い", second["reason"])
            self.assertEqual(len(store.list_seeds()), 2)
            self.assertEqual(store.get_by_ids([first["seed"]["id"]])[0]["strength"], first["seed"]["strength"])

    def test_same_value_reapproval_with_extra_numeric_condition_merges_borrowed(self):
        self._check(self.borrowed, alaya.TOPIC_BORROWED_NOTE)

    def test_same_value_reapproval_with_extra_numeric_condition_merges_pair(self):
        self._check(self.pair, APPROVAL_PAIR_NOTE)


class TestMoreBorrowScenes(_Base):
    def test_two_facts_decision_partially_revised(self):
        # 設計書 §7.3 の 4 行目: 2 つの事を持つ決定の片方だけを改めると、もう片方も消える (題を直に言った場面でも今の版で同じ)
        store = self._store()
        two = ["検査用のログ", "保存期間", "30日", "延長の上限", "60日"]
        rows = [_row("ログの値を決めたい", "検査用のログの保存期間を30日、延長の上限を60日にする案があります。", ledger_id=1), _row(GO, "了解です", ledger_id=2)]
        first = self.imp(rows, [("user", GO)], store=store, conds=two, content="検査用ログの保存期間は30日、延長の上限は60日")
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, first["reason"])
        rows = [_row("ログの値を決めたい", "検査用のログの保存期間を45日にする案があります。", ledger_id=11), _row(GO, "了解です", ledger_id=12)]
        r = self.imp(rows, [("user", GO)], store=store, conds=["検査用のログ", "保存期間", "45日"],
                     content="検査用ログの保存期間は45日", action="supersede", target_id=first["seed"]["id"])
        self.assertTrue(r.get("superseded"), r["reason"])
        self.assertEqual(r["seed"]["conditions"], ["検査用のログ", "保存期間", "45日"])
        self.assertNotIn("60日", " ".join(r["seed"]["conditions"]))

    def test_later_reply_becomes_decision(self):
        # 設計書 §7.3 の 5 行目: 「それは後で」に、案を採ったという要約が付くと決定として植わる
        rows = [_row(DB_Q, BODY, ledger_id=1), _row("それは後で", "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", "それは後で")], content="DB は SQLite を採用")
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])

    def test_preference_in_summary_blocks_borrowed(self):
        r = self.imp(self.borrow_rows(), [("user", GO)], content="DB は SQLite にしたい")
        self.assertEqual(r["kind"], "性向", r["reason"])
        ok = self.imp(self.borrow_rows(), [("user", GO)], store=self._store(), content="DB は SQLite にする")
        self.assertEqual(ok["kind"], "決定", ok["reason"])

    def test_first_turn_without_prior_does_not_borrow(self):
        rows = [_row("SQLite の件です。" + GO, "了解です", ledger_id=1)]
        r = self.imp(rows, [("user", GO)])
        self.assertEqual(r["kind"], "性向", r["reason"])
        with_prior = [_row("SQLite の件です。" + GO, "了解です", prior=BODY, ledger_id=1)]
        self.assertEqual(self.imp(with_prior, [("user", GO)], store=self._store())["kind"], "決定")

    def test_body_of_another_project_is_not_read(self):
        rows = [_row(DB_Q, BODY, ledger_id=1, project="/proj/other"), _row(GO, "了解です", ledger_id=2)]
        r = self.imp(rows, [("user", GO)])
        self.assertEqual(r["kind"], "性向", r["reason"])
        same = [_row(DB_Q, BODY, ledger_id=1), _row(GO, "了解です", ledger_id=2)]
        self.assertEqual(self.imp(same, [("user", GO)], store=self._store())["kind"], "決定")
        # 直前の往復が別 project なら、さらに前の同 project の往復へは探しにいかない
        far = [_row(DB_Q, BODY, ledger_id=1), _row("別件", UNRELATED, ledger_id=2, project="/proj/other"), _row(GO, "了解です", ledger_id=3)]
        self.assertEqual(self.resolve(far, [("user", GO)])[0], "性向")

    def test_window_head_does_not_wrap_to_last_turn(self):
        # 窓の先頭の往復は前の往復が無い。末尾の往復 (後の往復) の本文へ回り込んで題を借りてはならない
        rows = [_row(GO, "了解です", ledger_id=1), _row("次の件", BODY, ledger_id=2)]
        kind, _note = self.resolve(rows, [("user", GO)])
        self.assertEqual(kind, "性向")


class TestTopicTag(unittest.TestCase):
    """札「話題は前の文から」(§7.5 の 5)。種子の欄だけから求め、描く所の全部で「一部推定」の並びに揃える。"""

    def _seed(self, spans, conds=("DB", "SQLite"), kind="決定", history=None, sansho_class="圓成實", strength=1):
        evidences = []
        for i, (source, span) in enumerate(spans):
            evidences.append({"life": 1, "source": source, "span": span, "ledger_id": 10 + i})
        return {
            "id": 7, "content": "DB は SQLite を使う", "conditions": list(conds), "kind": kind, "sansho": sansho_class,
            "strength": strength, "polarity": "無記", "project": None, "superseded_by": None, "evidences": evidences,
            "history": list(history or []), "planted_at": 1, "last_fired": None, "fire_count": 0, "miss_streak": 0,
        }

    def test_function(self):
        f = alaya.topic_outside_quotes
        self.assertTrue(f(self._seed([("user", GO)])))
        self.assertTrue(f(self._seed([("user", GO), ("assistant", "次へ進めます。")])))
        self.assertFalse(f(self._seed([("user", "DB は SQLite にした")])))
        self.assertFalse(f(self._seed([("user", GO), ("assistant", "SQLite を使います。")])))   # どれか 1 つに縁が在れば付かない
        self.assertFalse(f(self._seed([("user", "sqlite にした")])))                           # casefold
        self.assertFalse(f(self._seed([("user", "SQLite にしますか？ " + GO)])))               # 問いの部分も数える
        self.assertFalse(f(self._seed([("user", GO)], kind="性向")))                           # 種類が決定だけ
        self.assertFalse(f(self._seed([("user", GO)], conds=())))                              # 縁が無い (または空白だけ) なら付けない
        self.assertFalse(f(self._seed([("user", GO)], conds=("  ",))))
        self.assertFalse(f(self._seed([])))                                                    # 引用が無ければ付けない

    def test_current_generation_only(self):
        # 置き換え後の世代の引用だけを見る: 前の世代の引用に縁が在っても、今の世代に無ければ付く
        old = [("user", "DB は SQLite にした")]
        new = [("user", GO)]
        seed = self._seed(old + new, history=[{"reason": "superseded", "evidences_before": 1}])
        self.assertTrue(alaya.topic_outside_quotes(seed))
        seed = self._seed(new + old, history=[{"reason": "superseded", "evidences_before": 1}])
        self.assertFalse(alaya.topic_outside_quotes(seed))

    def test_tag_is_drawn_everywhere_the_partial_tag_is(self):
        seed = self._seed([("user", GO), ("assistant", "次へ進めます。")])
        tag = manas.TOPIC_FROM_PRIOR_TAG
        self.assertEqual(tag, "話題は前の文から")
        line1 = manas._render_seed_line(seed)
        line3 = manas._render_index_line(seed)
        base, nosum, name = manas._seed_line_forms(seed)
        for line in (line1, line3, base, name):
            self.assertIn("・一部推定・" + tag, line)
        self.assertIsNotNone(nosum)
        self.assertIn(tag, nosum)
        self.assertTrue(name.startswith("- 決定: #7 ("), name)
        # 札の無い種子には出ない
        plain = self._seed([("user", "DB は SQLite にした"), ("assistant", "次へ進めます。")])
        for line in (manas._render_seed_line(plain), manas._render_index_line(plain), manas._seed_line_forms(plain)[2]):
            self.assertNotIn(tag, line)

    def test_tag_in_every_branch_that_can_carry_it(self):
        # 承認の対だけの種子 (見出しは content)・推量だけの種子 (「決定(推量)」)・既定の枝。縁が引用のどれにも無いとき、どれも札を持つ (名だけの形も)
        tag = manas.TOPIC_FROM_PRIOR_TAG
        pair = self._seed([("assistant", "次は実装を進めます。"), ("user", "推奨でGO")], sansho_class="依他起")
        self.assertTrue(alaya.approval_only(pair))
        conjecture = self._seed([("user", "それがよいかもしれない")])
        self.assertTrue(alaya.conjecture_only(conjecture, manas._latest_user_evidences(conjecture)))
        for name, seed in (("pair", pair), ("conjecture", conjecture)):
            with self.subTest(branch=name):
                self.assertIn("・" + tag, manas._render_seed_line(seed))
                self.assertIn("・" + tag, manas._render_index_line(seed))
                self.assertIn("・" + tag, manas._seed_line_forms(seed)[2])
        self.assertTrue(manas._render_seed_line(pair).startswith("- 決定(承認): "))
        self.assertTrue(manas._render_seed_line(conjecture).startswith("- 決定(推量): "))

    def test_tag_without_assistant_evidence(self):
        seed = self._seed([("user", GO)])
        self.assertIn("・要約: DB は SQLite を使う・" + manas.TOPIC_FROM_PRIOR_TAG, manas._render_seed_line(seed))
        self.assertIn(manas.TOPIC_FROM_PRIOR_TAG, manas._render_index_line(seed))
        self.assertIn(manas.TOPIC_FROM_PRIOR_TAG, manas._seed_line_forms(seed)[2])

    def test_tag_counts_in_the_length_cap(self):
        # 字数の上限の計算に札の字数が入る: 縁だけが違う (札の有無だけが違う) 2 つの種子で、上限を札の字数のぶん切ると、札つきだけが縮む
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        from tests._state_fixture import manas_store_at
        store = manas_store_at(os.path.join(tmp, "manas.json"))
        tagged = self._seed([("user", "あいうえお")], conds=("kafka",))
        plain = self._seed([("user", "あいうえお")], conds=("あい",))
        tagged["content"] = plain["content"] = "要約" * 20
        self.assertTrue(alaya.topic_outside_quotes(tagged))
        self.assertFalse(alaya.topic_outside_quotes(plain))
        full_plain = store.compose_injection([plain])
        full_tagged = store.compose_injection([tagged])
        self.assertEqual(len(full_tagged["text"]) - len(full_plain["text"]), len("・" + manas.TOPIC_FROM_PRIOR_TAG))
        cap = len(full_plain["text"])
        self.assertEqual(store.compose_injection([plain], max_chars=cap)["shortened"], {"no_summary": [], "name_only": []})
        self.assertEqual(store.compose_injection([tagged], max_chars=cap)["shortened"], {"no_summary": [7], "name_only": []})

    def test_tag_does_not_change_stored_seed(self):
        import copy
        seed = self._seed([("user", GO)])
        before = copy.deepcopy(seed)
        manas._render_seed_line(seed)
        manas._render_index_line(seed)
        manas._seed_line_forms(seed)
        alaya.topic_outside_quotes(seed)
        self.assertEqual(seed, before)


class TestPrecheckAgreesWithImprint(_Base):
    """`plant_precheck` (人の置き換えの事前検査) と `imprint` の判定が食い違わない。"""

    def _both(self, rows, evidence, conds=COND):
        window = engine._gate_window(rows)
        proposal = _proposal(evidence, conds=conds)
        seed_row = _row("別件", "別件です", ledger_id=0)
        self.store.imprint(engine._gate_window([seed_row]), _proposal([("user", "別件")], conds=["別件"], kind="性向", content="別件"))
        problem = alaya.plant_precheck(window, proposal, seeds=self.store.list_seeds())
        r = self.store.imprint(window, proposal, replacement_for=999)
        return problem, r

    def test_borrowed_is_planted_by_both(self):
        problem, r = self._both(self.borrow_rows(), [("user", GO)])
        self.assertIsNone(problem)
        self.assertEqual(r["kind"], "決定", r["reason"])
        self.assertIn(alaya.TOPIC_BORROWED_NOTE, r["reason"])

    def test_barred_text_is_the_same_in_both(self):
        for t in ("ok", "設計とpush、保留", "shipper GO"):
            with self.subTest(t=t):
                self.setUp()
                problem, r = self._both(self.borrow_rows(user=t), [("user", t)])
                self.assertEqual(r["kind"], "性向", r["reason"])
                # 性向 で植わる (事前検査も通す = 同じ kind の解決を使う)
                self.assertIsNone(problem)
        # 同じ形・同じ縁の決定になる言と 性向 になる言を、`_resolve_kind` の引数なしの呼び出し (precheck と同じ) で比べる
        rows = self.borrow_rows()
        gate = engine._gate_window(rows)
        d = sansho.evaluate_proposal(_proposal([("user", GO)]), gate)
        kind, note = alaya._resolve_kind(_proposal([("user", GO)]), d["spans"], d["grounded_conditions"], gate, allow_promotion=False)
        self.assertEqual((kind, note), ("決定", alaya.TOPIC_BORROWED_NOTE))


if __name__ == "__main__":
    unittest.main()
