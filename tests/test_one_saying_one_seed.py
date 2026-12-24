"""一つの言から一つの種 段 2「植える規則と群」(spec 2026-12-23-one-saying-one-seed-impl §3・§4・§5・§7・§9)。

強化と類似併合は既に在る種子を書き換えず、新しい種子を植える (似ていれば `same_as` で組)。alaya.imprint を直に呼ぶ (LLM なし)。
テストが消すのは `tempfile.mkdtemp` で自作した tmp だけ。
"""
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest

os.environ["RAIYA_CONFIG"] = ""
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from raiya import alaya, correct_cli, manas  # noqa: E402
from raiya.engine import MemoryEngine  # noqa: E402
from raiya.ledger import LedgerTurn  # noqa: E402
from raiya.sansho import ObservedTurn, Turn  # noqa: E402
from raiya.snapshot import write_state  # noqa: E402
from tests._state_fixture import clear_state, ro  # noqa: E402
from tests.test_request_span_echo import ECHO1, EX1, REQ1, _Base  # noqa: E402
from tests.test_same_as import PROJ, _ev, _seed, _store  # noqa: E402

TEXT = "キャッシュは Redis で行く。"
CONDS = ["Redis", "キャッシュ"]
CONTENT = "キャッシュは Redis"
OTHER = "監視の画面は当面こちらで持ち、置き場は後で考える"   # CONTENT と本文が似ない
WITHDRAWN = {"by": "人", "reason": "r"}
RECORD_KEYS = ("user_span_match", "echo_match", "settled_match", "twin_match")


def _cache(i=1, **extra):
    extra.setdefault("content", CONTENT)
    extra.setdefault("span", TEXT)
    return _seed(i, CONDS, **extra)


def _imprint(store, user=TEXT, asst="了解", content=CONTENT, conds=None, kind="決定", evidence=None, project=PROJ,
             turn=None, imprint_kw=None, **extra):
    proposal = {"content": content, "conditions": list(CONDS if conds is None else conds), "polarity": "無記", "kind": kind,
                "evidence": evidence or [{"source": "user", "span": user}]}
    proposal.update(extra)
    window = turn or LedgerTurn(user_text=user, assistant_text=asst, project=project)
    return store.imprint(window, proposal, **(imprint_kw or {}))


def _assistant_only(store, span=TEXT, content=CONTENT, **kw):
    """利用者の言が無い (assistant の span だけの) 提案。"""
    return _imprint(store, user="どうする？", asst=span, content=content,
                    evidence=[{"source": "assistant", "span": span}], **kw)


def _by_id(store):
    return {s["id"]: s for s in store.state["seeds"]}


def _view(store):
    return {s["id"]: s for s in alaya.current_seeds(store.state["seeds"])}


class TestNamedReinforce(unittest.TestCase):
    """§3: 名指しの強化は相手を書き換えず、新しい種子を植える。似ていれば組。"""

    def test_similar_named_reinforce_plants_a_member_and_returns_the_group(self):
        store = _store([_cache(strength=2)])
        before = copy.deepcopy(store.state["seeds"][0])
        r = _imprint(store, action="reinforce", target_id=1)
        self.assertEqual(store.state["seeds"][0], before)   # 相手は 1 字も変わらない
        new = store.state["seeds"][1]
        self.assertEqual((new["id"], new["same_as"], new["strength"]), (2, 1, 1))
        self.assertNotIn("same_as_echo", new)
        self.assertEqual((r["is_new"], r["reinforced"], r["same_as"]), (True, True, 1))
        self.assertNotIn("same_as_echo", r)
        self.assertEqual((r["seed"]["id"], r["seed"]["strength"]), (2, 3))   # 返すのは組の写し (強さは和)
        self.assertEqual(list(_view(store)), [2])
        self.assertEqual(store.list_imprint_log()[-1]["seed_id"], 2)

    def test_named_reinforce_with_different_content_keeps_both_and_the_old_strength(self):
        # Issue #31: 縁が同じで中身の違う決定
        store = _store([_cache(strength=2)])
        r = _imprint(store, content=OTHER, action="reinforce", target_id=1)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertNotIn("reinforced", r)
        self.assertNotIn("same_as", store.state["seeds"][1])
        self.assertEqual([(s["content"], s["strength"]) for s in alaya.current_seeds(store.state["seeds"])],
                         [(CONTENT, 2), (OTHER, 1)])

    def test_estimate_reinforcing_a_verbatim_does_not_stand_in_front_of_it(self):
        said = "キャッシュは Memcached ではなく Redis で行く。"   # 却下の印 = 依他起 でも圓成實の相手を強められる形
        store = _store([_cache(strength=2)])
        r = _imprint(store, user=said, asst="キャッシュは Redis にします。", content="キャッシュは Redis です",
                     evidence=[{"source": "user", "span": said}, {"source": "assistant", "span": "キャッシュは Redis にします。"}],
                     action="reinforce", target_id=1)
        self.assertEqual((r["sansho"], r["same_as"]), ("依他起", 1), r["reason"])
        self.assertEqual((r["seed"]["id"], r["seed"]["content"], r["seed"]["strength"]), (1, CONTENT, 3))
        self.assertNotIn("一部推定", manas._render_index_line(_view(store)[1]))   # §9.9

    def test_value_conflict_named_reinforce_is_not_grouped(self):
        said = "検査ログの保持は 60日 にする。"
        store = _store([_seed(1, ["検査ログ", "保持", "30日"], content="検査ログの保持は 30日 にする", span="検査ログの保持は 30日 にする。")])
        r = _imprint(store, user=said, content="検査ログの保持は 60日 にする", conds=["検査ログ", "保持", "60日"], action="reinforce",
                     target_id=1)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertIn("値の食い違い", r["reason"])   # 縁の共有は足りている。止めるのは値の食い違い
        self.assertNotIn("same_as", store.state["seeds"][1])

    def test_grouped_seed_survives_a_database_round_trip(self):
        tmp = tempfile.mkdtemp(prefix="oneseed_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        clear_state(tmp)
        write_state(tmp, {"seeds": [_cache(strength=2)], "alaya_meta": {"life": 3}})
        proposal = {"content": CONTENT, "conditions": CONDS, "polarity": "無記", "kind": "決定", "action": "reinforce",
                    "target_id": 1, "evidence": [{"source": "user", "span": TEXT}]}
        r = MemoryEngine(state_dir=tmp, new_life=False).imprint(
            [Turn(user_text=TEXT, assistant_text="了解")], [dict(proposal)], project=PROJ)[0]
        with ro(tmp) as conn:
            rows = [json.loads(b) for (b,) in conn.execute("SELECT body FROM seeds ORDER BY pos")]
        self.assertEqual([(s["id"], s["strength"], s.get("same_as")) for s in rows], [(1, 2, None), (2, 1, 1)])
        again = MemoryEngine(state_dir=tmp, new_life=False).imprint(
            [Turn(user_text=TEXT, assistant_text="了解")], [dict(proposal, target_id=2)], project=PROJ)[0]
        self.assertEqual((r["seed"]["strength"], again["seed"]["strength"], again["seed"]["id"]), (3, 4, 3))


class TestUnnamedProposal(unittest.TestCase):
    """§3・§9.2: 名指しなしの類似併合はしない。取り下げ照合と双子照合の門だけ残る。"""

    def test_similar_unnamed_proposal_does_not_touch_the_existing_seed(self):
        store = _store([_cache(strength=2)])
        before = copy.deepcopy(store.state["seeds"][0])
        r = _imprint(store)
        self.assertTrue(r["is_new"], r["reason"])
        self.assertNotIn("reinforced", r)
        self.assertEqual(store.state["seeds"][0], before)
        self.assertNotIn("same_as", store.state["seeds"][1])

    def test_closer_live_seed_keeps_the_gate_from_stopping(self):
        far = _seed(1, ["予定"], content="キャッシュは Redis に保存", withdrawn=WITHDRAWN)
        store = _store([far, _cache(2)])
        r = _imprint(store)
        self.assertNotIn("withdrawn_match", r, r["reason"])
        self.assertTrue(r["is_new"], r["reason"])

    def test_reinforce_of_a_withdrawn_back_member_takes_the_withdrawal_gate(self):
        store = _store([_cache(1, withdrawn=WITHDRAWN), _cache(2, same_as=1)])
        r = _imprint(store, action="reinforce", target_id=1)
        self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", 1), r["reason"])
        self.assertEqual(len(store.state["seeds"]), 2)

    def test_human_replacement_is_never_grouped(self):
        store = _store([_cache()])
        r = _imprint(store, action="reinforce", target_id=1, imprint_kw={"replacement_for": 99})
        self.assertTrue(r["is_new"], r["reason"])
        self.assertNotIn("same_as", r)
        self.assertNotIn("same_as", store.state["seeds"][1])


class TestRecordOnlySplit(unittest.TestCase):
    """§3 の 1〜3・§9.4: 記録のみに当たった提案の分かれ方。"""

    def assert_passed(self, r, seed_id):
        for key in RECORD_KEYS:
            self.assertNotIn(key, r, r["reason"])
        self.assertIn("似ていないので記録のみにしない (#{})".format(seed_id), r["reason"])
        self.assertTrue(r["is_new"], r["reason"])

    def test_assistant_only_and_unlike_is_planted(self):
        store = _store([_cache(strength=2)])
        r = _imprint(store, user="どうする？", asst="監視の画面の置き場の話です。Redis のキャッシュは別件。", content=OTHER,
                     evidence=[{"source": "assistant", "span": "監視の画面の置き場の話です。"}], action="reinforce", target_id=1)
        self.assert_passed(r, 1)
        self.assertEqual(store.state["seeds"][0]["strength"], 2)
        self.assertNotIn("same_as", store.state["seeds"][1])
        self.assertEqual(store.list_imprint_log()[-1]["seed_id"], 2)

    def test_assistant_only_and_like_stays_record_only(self):
        store = _store([_cache()])
        # 答えの引用は相手の本文の字を含まない = 本文が似ることだけで記録のみになる
        r = _imprint(store, user="どうする？", asst="件の話です。Redis のキャッシュ。",
                     evidence=[{"source": "assistant", "span": "件の話です。"}], action="reinforce", target_id=1)
        self.assertEqual((r.get("user_span_match"), r["seed"]), (1, None), r["reason"])
        self.assertEqual(len(store.state["seeds"]), 1)

    def test_assistant_only_quoting_half_of_the_partner_stays_record_only(self):
        # 本文は似ないが、答えの引用が相手の本文の字の半分以上を含む
        store = _store([_cache()])
        r = _assistant_only(store, content=OTHER, action="reinforce", target_id=1)
        self.assertEqual(r.get("user_span_match"), 1, r["reason"])
        self.assertEqual(len(store.state["seeds"]), 1)


class TestSettledReadsTheRepresentative(unittest.TestCase):
    """§7: 「既に決まった事」の照合 (SC') は組の代表の本文だけを見る。"""

    def run_said(self, content):
        said = "キャッシュは Memcached ではなく Redis で行く。"
        store = _store([_cache(1, content=OTHER), _cache(2, same_as=1)])
        return _imprint(store, user=said, asst=content, content=content,
                        evidence=[{"source": "user", "span": said}, {"source": "assistant", "span": content}])

    def test_back_member_content_is_not_a_settled_match(self):
        r = self.run_said(OTHER)
        self.assertNotIn("記録のみ", r["reason"], r["reason"])
        self.assertNotIn("same_as", r)
        self.assertTrue(r["is_new"], r["reason"])

    def test_representative_content_is_a_settled_match(self):
        r = self.run_said(CONTENT)
        self.assertIn("同じ内容の 依他起 の提案", r["reason"])


class TestRequestEchoGroup(_Base):
    """§3 の 2・§9.3: 利用者の言が在り似ている復唱は組にして、強さは足さない。"""

    def _echo(self, sid, **kw):
        return self._run(REQ1, ECHO1, self._prop(REQ1, ECHO1, ["検査用のログ", "30日"], content=EX1["content"],
                                                 sid=sid, **kw), sid=sid)

    def test_request_echo_with_user_words_is_grouped_without_strength(self):
        r = self._echo(self.sid)
        self.assertEqual((r["is_new"], r["reinforced"], r["same_as"], r["same_as_echo"]), (True, False, self.sid, True), r["reason"])
        for key in RECORD_KEYS:
            self.assertNotIn(key, r)
        new = self.store.get_by_ids([r["seed"]["id"]])
        self.assertEqual(r["seed"]["strength"], 2)
        self.assertEqual(len(alaya.current_seeds(self.store.state["seeds"])), 1)
        self.assertNotEqual(new, [])
        self.assertIs(self.store.state["seeds"][-1]["same_as_echo"], True)
        self.assertEqual(self.strength(), 2)

    def test_repeating_inject_and_echo_never_raises_the_strength(self):
        sid = self.sid
        for _ in range(3):
            r = self._echo(sid)
            self.assertIs(r["same_as_echo"], True, r["reason"])
            self.assertEqual([s["strength"] for s in alaya.current_seeds(self.store.state["seeds"])], [2])
            sid = self.store.state["seeds"][-1]["id"]   # 次は植えたばかりの復唱が注入される


class TestApprovalEcho(_Base):
    """承認の対は利用者の言。値が同じなら組 (強さは足さない)、値が食い違えば組にしない (§9.1)。"""

    def _approve(self, value):
        rec = "**推奨: 案2（検査用のログは{}）**".format(value)
        window = [LedgerTurn(user_text="保存期間をもう一度", assistant_text=rec, id=4, project="/proj"),
                  LedgerTurn(user_text="GO", assistant_text="了解", id=5, project="/proj")]
        return self.store.imprint(
            window,
            {"content": "検査用ログの保存期間は{}を採用。".format(value), "conditions": ["検査用のログ", value], "polarity": "無記",
             "kind": "決定", "action": "reinforce", "target_id": self.sid,
             "evidence": [{"source": "assistant", "span": rec}, {"source": "user", "span": "GO"}]},
            injected_by_turn={0: {self.sid}, 1: {self.sid}}, session_by_turn=["s3", "s3"])

    def test_same_value_is_grouped_as_echo(self):
        r = self._approve("30日")
        self.assertEqual((r.get("same_as"), r.get("same_as_echo")), (self.sid, True), r["reason"])
        self.assertEqual([s["strength"] for s in alaya.current_seeds(self.store.state["seeds"])], [2])

    def test_changed_value_keeps_the_old_one_visible(self):
        r = self._approve("60日")
        self.assertTrue(r["is_new"], r["reason"])
        self.assertNotIn("same_as", r)
        self.assertNotIn("echo_match", r)
        self.assertEqual(len(alaya.current_seeds(self.store.state["seeds"])), 2)


class TestEchoGroupConditions(unittest.TestCase):
    """§9.1・§9.3: 復唱の組も、相手と種類・project が同じときだけ。"""

    SAID = "前に決めたことを全部確認して。"
    ANSWER = "設定ファイルは config/ に置く、と決めています。"

    def run_echo(self, kind, project=PROJ):
        conds = ["設定ファイル", "config"]
        store = _store([_seed(1, conds, kind="所在", content="設定ファイルは config/ に置く", span="設定ファイルは config/ に置く。")])
        r = _imprint(store, user=self.SAID, asst=self.ANSWER, content="設定ファイルは config/ に置く", conds=conds, kind=kind,
                     project=project,
                     evidence=[{"source": "user", "span": self.SAID}, {"source": "assistant", "span": self.ANSWER}],
                     imprint_kw={"injected_by_turn": {0: {1}}})
        return r, store

    def test_same_kind_and_project_is_grouped_and_others_stay_record_only(self):
        r, _ = self.run_echo("所在")
        self.assertEqual((r.get("same_as"), r.get("same_as_echo")), (1, True), r["reason"])
        for kind, project in (("性向", PROJ), ("所在", "/other")):   # §9.13
            r, store = self.run_echo(kind, project)
            self.assertEqual((r.get("echo_match"), r["seed"], r["is_new"]), (1, None, None), (kind, project, r["reason"]))
            self.assertEqual([(s["id"], s["strength"]) for s in store.state["seeds"]], [(1, 1)], (kind, project))

    def test_partial_replace_target_is_not_grouped(self):
        conds = ["SQLite", "Slack"]
        said, answer = "それで頼む。", "保存は SQLite、通知は Slack で行きます。"
        rep_ev = [_ev(2, "保存は SQLite にする。"), _ev(3, "通知は Slack にする。")]
        store = _store([_seed(1, conds, kind="性向", sansho="依他起", content="保存は SQLite、通知は Slack", evidences=rep_ev)])
        r = _imprint(store, user=said, asst=answer, content="保存は SQLite、通知は Slack", conds=conds, kind="性向",
                     evidence=[{"source": "user", "span": said}, {"source": "assistant", "span": answer}],
                     action="supersede", target_id=1, imprint_kw={"injected_by_turn": {0: {1}}})
        self.assertIn("部分交代", r["reason"])
        self.assertTrue(r["is_new"], r["reason"])
        self.assertNotIn("same_as", r)


class TestReadAsAnotherKindEcho(_Base):
    """§9.13: 本文は似るのに種類が違って組にできない復唱は記録のみ。注入 → 問い → 復唱を繰り返しても種子は増えない。"""

    def test_repeating_inject_question_and_echo_plants_nothing(self):
        user, asst = "検査用のログの保存期間は30日だっけ？", "はい、検査用のログの保存期間は30日です。"
        for n in range(3):
            r = self._run(user, asst, self._prop(user, asst, ["検査用のログ", "30日"], content="検査用ログの保存期間は30日。"),
                          sid=self.sid)
            self.assertEqual((r["kind"], r.get("echo_match"), r["seed"]), ("性向", self.sid, None), (n, r["reason"]))
        self.assertEqual([(s["id"], s["strength"]) for s in self.store.state["seeds"]], [(self.sid, 2)])

    def echo(self, subject, conds, content=None):
        """S (検査用のログ・30日) に似た本文の問いと答えの復唱。"""
        user, asst = "{}は30日だっけ？".format(subject), "はい、{}は30日です。".format(subject)
        r = self._run(user, asst, self._prop(user, asst, conds, content=content or "{}は30日。".format(subject)))
        self.assertEqual(r["kind"], "性向", r["reason"])
        return r

    def assert_planted(self, r):
        self.assertTrue(r["is_new"], r["reason"])
        self.assertNotIn("echo_match", r)
        self.assertIn("組にできないので", r["reason"])
        self.assertEqual(len(self.store.state["seeds"]), 2)

    def test_one_condition_the_partner_does_not_have_is_planted(self):
        # 別の版の決定は、文が似ていても別の事
        self.assert_planted(self.echo("版 6cf1b62 の検査用のログの保存期間", ["検査用のログ", "30日", "6cf1b62"],
                                      content="検査用ログの保存期間は30日を採用 (6cf1b62)。"))

    def test_another_numbered_item_is_planted(self):
        self.assert_planted(self.echo("T7 の検査用のログの保存期間", ["検査用のログ", "30日", "T7"],
                                      content="検査用ログの保存期間は30日を採用 (T7)。"))

    def test_condition_only_in_the_partners_content_is_record_only(self):
        self.assertNotIn("採用", self.store.state["seeds"][0]["conditions"])
        r = self.echo("検査用のログの保存期間の採用", ["検査用のログ", "30日", "採用"])
        self.assertEqual((r.get("echo_match"), r["seed"]), (self.sid, None), r["reason"])

    def test_condition_match_is_folded_and_needs_at_least_one(self):
        partner = {"conditions": ["API Gateway"], "content": "窓口は ｖ２ を使う"}
        self.assertTrue(alaya._conditions_within(partner, ["api", "V2"]))
        self.assertFalse(alaya._conditions_within(partner, ["api", "v3"]))
        self.assertFalse(alaya._conditions_within(partner, []))


class TestPreviousSayingInGroup(unittest.TestCase):
    """§9.12: 値の替わった置き換えの歴を持つ員が代表でなくても、「前の言」は組の写しに残る。"""

    OLD = "検査用のログの保存期間は30日にする。"
    NEW = "検査用のログの保存期間は60日にする。"
    AGAIN = "検査用のログの保存期間は60日で確定にする。"
    CONDS = ["検査用のログ", "保存期間"]

    def turn(self, store, said, content, n, asst="了解", evidence=None, **extra):
        store.state["life"] = n
        return _imprint(store, content=content, conds=self.CONDS, turn=LedgerTurn(user_text=said, assistant_text=asst, id=n, project=PROJ),
                        evidence=evidence or [{"source": "user", "span": said}], **extra)

    def replaced(self, old_extra=None):
        store = _store([_seed(9, content="無関係")])
        first = self.turn(store, self.OLD, "検査用ログの保存期間は30日", 1, asst="30日ですね。",
                          evidence=[{"source": "user", "span": self.OLD}] + (old_extra or []))
        sid = first["seed"]["id"]
        r = self.turn(store, self.NEW, "検査用ログの保存期間は60日", 2, action="supersede", target_id=sid)
        self.assertTrue(r["superseded"], r["reason"])
        return store, sid

    def join(self, store, sid, n=3, said=None, content="検査用ログの保存期間は60日"):
        r = self.turn(store, said or self.AGAIN, content, n, action="reinforce", target_id=sid)
        self.assertEqual(r.get("same_as"), sid, r["reason"])
        return r["seed"]["id"]

    def test_named_reinforce_keeps_the_previous_saying(self):
        store, sid = self.replaced()
        alone = manas._previous_saying(_by_id(store)[sid])
        self.assertIn("30日", alone)
        rep = self.join(store, sid)
        self.assertNotEqual(rep, sid)
        before = copy.deepcopy(store.state["seeds"])
        view = _view(store)[rep]
        self.assertEqual(manas._previous_saying(view), alone)
        self.assertNotIn("60日", manas._previous_saying(view))   # 員の今の言は前の言でない
        self.assertEqual(view["strength"], 2)                    # 前の世代の根拠は数えない
        self.assertEqual([e["span"] for e in alaya.current_generation_evidences(view)], [self.NEW, self.AGAIN])
        self.assertEqual(store.state["seeds"], before)           # 行は変えない

    def test_representative_with_its_own_history_keeps_its_own(self):
        store, sid = self.replaced()
        rep = self.join(store, sid)
        r = self.turn(store, "検査用のログの保存期間は90日にする。", "検査用ログの保存期間は90日", 4, action="supersede", target_id=rep)
        self.assertTrue(r["superseded"], r["reason"])
        said = manas._previous_saying(_view(store)[rep])
        self.assertIn(self.AGAIN, said)
        self.assertNotIn("30日", said)

    def test_verbatim_group_leaves_out_the_owners_assistant_evidences(self):
        store, sid = self.replaced(old_extra=[{"source": "assistant", "span": "30日ですね。"}])
        rep = self.join(store, sid)
        view = _view(store)[rep]
        self.assertEqual([e["source"] for e in view["evidences"]], ["user", "user", "user"])
        self.assertEqual(view["history"][-1]["evidences_before"], 1)   # 前の世代の境はずれない
        self.assertEqual([e["span"] for e in alaya.current_generation_evidences(view)], [self.NEW, self.AGAIN])
        self.assertIn(self.OLD, manas._previous_saying(view))
        self.assertNotIn("一部推定", manas._render_index_line(view))

    def test_lent_approval_keeps_the_summary_of_the_approved_plan(self):
        # 前の世代が承認の対なら、assistant の根拠を除いた写しでも「承認した案の要約」は歴の持ち主と同じに出る
        store = _store([_seed(9, content="無関係")])
        rec = "**推奨: 案2（検査用のログの保存期間は30日）**"
        store.state["life"] = 1
        first = store.imprint(
            [LedgerTurn(user_text="保存期間は？", assistant_text=rec, id=1, project=PROJ),
             LedgerTurn(user_text="GO", assistant_text="了解", id=2, project=PROJ)],
            {"content": "検査用ログの保存期間は30日を採用", "conditions": self.CONDS, "polarity": "無記", "kind": "決定",
             "evidence": [{"source": "assistant", "span": rec}, {"source": "user", "span": "GO"}]},
            injected_by_turn={}, session_by_turn=["s", "s"])
        sid = first["seed"]["id"]
        r = self.turn(store, self.NEW, "検査用ログの保存期間は60日", 3, action="supersede", target_id=sid)
        self.assertTrue(r["superseded"], r["reason"])
        alone = manas._previous_saying(_by_id(store)[sid])
        self.assertIn("承認した案の要約", alone)
        r = self.turn(store, self.AGAIN, "検査用ログの保存期間は60日", 4, action="reinforce", target_id=sid)
        rep = r["seed"]["id"]
        view = _view(store)[rep]
        # 写しの中だけの印は公開の出力に出ない
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        write_state(tmp, {"seeds": store.state["seeds"], "alaya_meta": {"life": 4}})
        engine = MemoryEngine(state_dir=tmp, new_life=False)
        recalled = engine.recall("検査用のログの保存期間", project=PROJ)
        self.assertIn("承認した案の要約", recalled["narrative"])
        public = [r, recalled, engine.inspect_seeds(), store.consolidation_view([PROJ], [self.AGAIN]),
                  store.index(project=PROJ)]
        self.assertNotIn("lent_previous", json.dumps(public, ensure_ascii=False, default=repr))
        self.assertEqual(manas._previous_saying(view), alone)
        self.assertNotIn("一部推定", manas._render_index_line(view))

    def old_rows(self, *history, **owner):
        """`seeds_before` の無い旧い歴 (または手で組んだ歴) を持つ #1 と、後の員 #2。"""
        owner_row = _seed(1, self.CONDS, content="保存期間は60日", evidences=[_ev(1, self.OLD), _ev(2, self.NEW, life=2)],
                          history=list(history), **owner)
        member = _seed(2, self.CONDS, content="保存期間は60日", evidences=[_ev(3, self.AGAIN, life=3)], same_as=1)
        return [owner_row, member]

    def sup(self, life, **extra):
        return dict({"life": life, "content": "保存期間は30日", "conditions": self.CONDS, "sansho": "圓成實", "reason": "superseded"}, **extra)

    def test_old_history_without_boundary_is_lent(self):
        view = {s["id"]: s for s in alaya.current_seeds(self.old_rows(self.sup(2, evidences_before=1)))}[2]
        self.assertEqual(manas._previous_saying(view), "・前の言 (往復 1): " + self.OLD)

    def two_owners(self, third=False):
        """#1・#2 がどちらも `seeds_before` の無い旧い歴を持つ (`third` なら歴の無い #3 が代表)。"""
        rows = self.old_rows(self.sup(2, evidences_before=1))
        rows[1].update(evidences=[_ev(3, self.AGAIN, life=3), _ev(4, self.AGAIN, life=5)], history=[self.sup(4, evidences_before=1)])
        if third:
            rows.append(_seed(3, self.CONDS, content="保存期間は60日", evidences=[_ev(5, self.NEW, life=6)], same_as=1))
        return {s["id"]: s for s in alaya.current_seeds(rows)}

    def test_representative_with_history_does_not_borrow(self):
        self.assertEqual(manas._previous_saying(self.two_owners()[2]), "・前の言 (往復 3): " + self.AGAIN)

    def test_old_histories_lend_the_largest_id(self):
        self.assertEqual(manas._previous_saying(self.two_owners(third=True)[3]), "・前の言 (往復 3): " + self.AGAIN)

    def test_later_same_claim_entry_does_not_pull_member_words(self):
        rows = self.old_rows(self.sup(2, evidences_before=1, seeds_before=2), self.sup(5))
        view = {s["id"]: s for s in alaya.current_seeds(rows)}[2]
        self.assertEqual(manas._previous_saying(view), "・前の言 (往復 1): " + self.OLD)

    def test_withdrawn_owner_lends_nothing(self):
        rows = self.old_rows(self.sup(2, evidences_before=1, seeds_before=2), withdrawn=WITHDRAWN)
        view = {s["id"]: s for s in alaya.current_seeds(rows)}[2]
        self.assertEqual(manas._previous_saying(view), "")


GATE_L = "ログは毎晩まとめて圧縮する"
GATE_W = "ログは毎晩まとめて削除する"
GATE_CONDS = ["ログ", "毎晩"]
CHECK = "前に決めたことを全部確認して。"


class TestEchoDoesNotStandInFront(_Base):
    """§9.15: 復唱の員 (`same_as_echo` で値の替わった置き換えの歴を持たない員) は代表にせず、根拠も写しに入れない。"""

    def echo(self):
        r = self._run(REQ1, ECHO1, self._prop(REQ1, ECHO1, ["検査用のログ", "30日"], sid=self.sid))
        self.assertIs(r.get("same_as_echo"), True, r["reason"])
        return r

    def test_user_supersede_of_an_echo_representative_counts(self):
        self.echo()
        said = "検査用のログの保存期間は30日ではなく60日にする。"
        project = self.store.get_by_ids([self.sid])[0]["project"]
        kwargs = dict(content="検査用ログの保存期間は60日を採用。", conds=["検査用のログ", "60日"], store=self.store)
        r = _imprint(user=said, action="supersede", target_id=self.sid,
                     turn=LedgerTurn(user_text=said, assistant_text="了解", id=8, project=project), **kwargs)
        self.assertTrue(r["superseded"], r["reason"])
        view = _view(self.store)[r["seed"]["id"]]
        self.assertEqual((view["content"], view["strength"]), ("検査用ログの保存期間は60日を採用。", 1))
        self.store.state["life"] += 1
        self.assertIn(view["id"], [g["id"] for g in self.store.germinate("検査用のログ 60日", project=view["project"])])
        again = _imprint(turn=LedgerTurn(user_text=said, assistant_text="了解", id=9, project=view["project"]),
                         action="reinforce", target_id=view["id"], user=said, **kwargs)
        self.assertEqual(again["seed"]["strength"], 2, again["reason"])

    def test_echo_words_are_not_shown_as_the_saying(self):
        self.echo()
        view = _view(self.store)
        self.assertEqual(list(view), [self.sid])
        self.assertNotIn("復唱して", manas._render_index_line(view[self.sid]))
        self.assertNotIn(REQ1, [e["span"] for e in view[self.sid]["evidences"]])

    def test_later_plain_member_does_not_replace_the_representatives_words(self):
        # 復唱でない後の員 (依他起・混在) が付いても、圓成實 の代表の行の逐語は代表自身の言のまま
        own, said = "ログは毎晩まとめて圧縮すると決めた。", "ログは毎晩まとめて圧縮して、削除は却下する。"
        store = _store([_seed(1, GATE_CONDS, content=GATE_L, span=own)])
        r = _imprint(store, content=GATE_L + "ことにする", conds=GATE_CONDS, action="reinforce", target_id=1,
                     turn=LedgerTurn(user_text=said, assistant_text=GATE_L + "。", id=7, project=PROJ),
                     evidence=[{"source": "user", "span": said}, {"source": "assistant", "span": GATE_L + "。"}])
        self.assertEqual((r.get("same_as"), r.get("same_as_echo"), r["sansho"]), (1, None, "依他起"), r["reason"])
        view = _view(store)[1]
        self.assertIn(said, [e["span"] for e in view["evidences"]])
        line = manas._render_index_line(view)
        self.assertIn(own, line)
        self.assertNotIn(said, line)

    def test_echo_of_the_replaced_value_does_not_stand_in_front(self):
        for kind in ("所在", "性向"):
            conds = ["設定ファイル", "config"]
            old, new = "設定ファイルは config/old.yaml に置く", "設定ファイルは config/new.yaml に置く"
            store = _store([_seed(9, content="無関係")])
            first = _imprint(store, user="どこだっけ", asst=old + "。", content=old, conds=conds, kind=kind,
                             evidence=[{"source": "assistant", "span": old + "。"}])
            sid = first["seed"]["id"]
            r = _imprint(store, user="変えた？", asst=new + "。", content=new, conds=conds, kind=kind,
                         evidence=[{"source": "assistant", "span": new + "。"}], action="supersede", target_id=sid)
            self.assertTrue(r["superseded"], r["reason"])
            before = _view(store)[sid]
            echo = _imprint(store, user=CHECK, asst=old + "。", content=old, conds=conds, kind=kind,
                            evidence=[{"source": "user", "span": CHECK}, {"source": "assistant", "span": old + "。"}],
                            imprint_kw={"injected_by_turn": {0: {sid}}})
            self.assertIs(echo.get("same_as_echo"), True, (kind, echo["reason"]))
            view = _view(store)
            self.assertNotIn(store.state["seeds"][-1]["id"], view, kind)   # 復唱で植わった員 (返り値の seed は組の写し)
            self.assertEqual((view[sid]["content"], view[sid]["strength"]), (new, before["strength"]), kind)

    def test_marked_member_with_a_value_history_counts_and_can_stand_in_front(self):
        history = [{"life": 2, "content": "旧", "conditions": GATE_CONDS, "sansho": "圓成實", "reason": "superseded",
                    "evidences_before": 0, "seeds_before": 2}]
        rows = [_seed(1, GATE_CONDS, content=GATE_L),
                _seed(2, GATE_CONDS, content=GATE_L, same_as=1, same_as_echo=True, history=history)]
        view = {s["id"]: s for s in alaya.current_seeds(rows)}
        self.assertEqual((list(view), view[2]["strength"]), ([2], 1))
        store = _store(rows)
        said = GATE_L + "。"
        r = _imprint(store, user=said, content=GATE_L, conds=GATE_CONDS, action="reinforce", target_id=2,
                     turn=LedgerTurn(user_text=said, assistant_text="了解", id=7, project=PROJ))
        self.assertEqual((r["seed"]["id"], r["seed"]["strength"]), (3, 2), r["reason"])


class TestNamedPathIsGated(unittest.TestCase):
    """§9.16: 名指しの強化の腕も、植える前に取り下げ中の種子と本文で照らす。"""

    def store(self, back_member):
        """L (名指す相手・生きている) と取り下げ中の W。`back_member` なら W は L の組の後ろの員。"""
        if back_member:
            rows = [_seed(1, GATE_CONDS, content=GATE_W, kind="性向"), _seed(2, GATE_CONDS, content=GATE_L, kind="性向", same_as=1)]
            live, gone = 2, 1
        else:
            rows = [_seed(1, GATE_CONDS, content=GATE_L, kind="性向"), _seed(2, GATE_CONDS, content=GATE_W, kind="性向")]
            live, gone = 1, 2
        store = _store(rows)
        store.withdraw(gone, WITHDRAWN)
        return store, live, gone

    def propose(self, store, live, user_states_it, content=GATE_W, conds=GATE_CONDS, **kw):
        said = content + "。"
        source = "user" if user_states_it else "assistant"
        return _imprint(store, user=said if user_states_it else "どうなってる", asst=said, content=content, conds=conds, kind="性向",
                        evidence=[{"source": source, "span": said}], action="reinforce", target_id=live, **kw)

    def test_named_reinforce_with_withdrawn_content_is_gated(self):
        for back in (False, True):
            for states in (False, True):
                store, live, gone = self.store(back)
                if not states:   # 答えだけの提案と同じ class の相手・取り下げ
                    for seed in store.state["seeds"]:
                        seed["sansho"] = "依他起"
                r = self.propose(store, live, states)
                self.assertEqual((r["decision"], r.get("withdrawn_match"), r["seed"]), ("取り下げ照合", gone, None),
                                 (back, states, r["reason"]))
                self.assertEqual(len(store.state["seeds"]), 2)

    def test_echo_group_with_withdrawn_content_is_gated(self):
        for back in (False, True):
            store, live, gone = self.store(back)
            for seed in store.state["seeds"]:
                seed["sansho"] = "依他起"
            r = _imprint(store, user=CHECK, asst=GATE_W + "。", content=GATE_W, conds=GATE_CONDS, kind="性向",
                         evidence=[{"source": "user", "span": CHECK}, {"source": "assistant", "span": GATE_W + "。"}],
                         action="reinforce", target_id=live, imprint_kw={"injected_by_turn": {0: {live}}})
            self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", gone), (back, r["reason"]))
            self.assertEqual(len(store.state["seeds"]), 2)

    def test_withdrawn_seed_alike_only_in_conditions_does_not_stop(self):
        store, live, _ = self.store(False)
        store.state["seeds"][1]["content"] = "監視の通知先は Slack に固定"
        r = self.propose(store, live, True, content=GATE_L)
        self.assertEqual((r.get("same_as"), r.get("is_new")), (live, True), r["reason"])

    def test_withdrawn_seed_below_the_threshold_does_not_stop(self):
        store, live, _ = self.store(False)
        near = "ログの削除は週末に手で行う"
        sims = [alaya._jaccard(alaya._content_ngrams(near), alaya._content_ngrams(t)) for t in (GATE_L, GATE_W)]
        self.assertTrue(sims[0] < sims[1] < alaya.MERGE_SIMILARITY_THRESHOLD, sims)
        r = self.propose(store, live, True, content=near)
        self.assertNotIn("withdrawn_match", r)
        self.assertIs(r.get("is_new"), True, r["reason"])

    def test_live_seed_closer_in_content_lets_it_be_planted(self):
        store, live, _ = self.store(False)
        r = self.propose(store, live, True, content=GATE_L)
        self.assertEqual((r.get("same_as"), r.get("is_new")), (live, True), r["reason"])
        self.assertNotIn("withdrawn_match", r)


class TestNamedGateScope(unittest.TestCase):
    """§9.16 の照らす範囲: 利用者の言が無い提案は、同じ project の取り下げ中の種子を三性・種類を問わず照らす。言が在る提案は同じ三性・種類だけ。"""

    OTHERS = (("三性", "性向", "圓成實", "依他起"), ("種類", "決定", "依他起", "圓成實"))   # (違う所, W の種類, 答えだけの場面の W の三性, 言の在る場面の W の三性)

    def run_case(self, w_kind, w_sansho, user_states_it, target=1, extra=(), content=GATE_W, project=PROJ):
        rows = [_seed(1, GATE_CONDS, content=GATE_L, kind="性向", sansho="圓成實" if user_states_it else "依他起"),
                _seed(2, GATE_CONDS, content=GATE_W, kind=w_kind, sansho=w_sansho, project=project)] + list(extra)
        store = _store(rows)
        store.withdraw(2, WITHDRAWN)
        said = content + "。"
        r = _imprint(store, user=said if user_states_it else "どうなってる", asst=said, content=content, conds=GATE_CONDS,
                     kind="性向", evidence=[{"source": "user" if user_states_it else "assistant", "span": said}],
                     action="reinforce", target_id=target)
        return r, store

    def test_answer_only_is_stopped_across_sansho_and_kind(self):
        for label, kind, sansho_w, _ in self.OTHERS:
            r, store = self.run_case(kind, sansho_w, False)
            self.assertEqual((r["decision"], r.get("withdrawn_match"), r["seed"]), ("取り下げ照合", 2, None), (label, r["reason"]))
            self.assertEqual(len(store.state["seeds"]), 2, label)

    def test_answer_only_naming_the_withdrawn_seed_of_another_sansho_is_stopped(self):
        r, store = self.run_case("性向", "圓成實", False, target=2)
        self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", 2), r["reason"])
        self.assertEqual(len(store.state["seeds"]), 2)

    def test_stated_by_the_user_is_planted_across_sansho_and_kind(self):
        for label, kind, _, sansho_w in self.OTHERS:
            r, _store_ = self.run_case(kind, sansho_w, True)
            self.assertNotIn("withdrawn_match", r, label)
            self.assertIs(r.get("is_new"), True, (label, r["reason"]))

    def test_live_seed_of_another_kind_closer_in_content_lets_it_be_planted(self):
        near = GATE_W + "ことを保つ"
        extra = [_seed(3, GATE_CONDS, content=near, kind="所在")]
        r, _ = self.run_case("性向", "圓成實", False, extra=list(extra), content=near)
        self.assertNotIn("withdrawn_match", r)
        self.assertIs(r.get("is_new"), True, r["reason"])
        # 同じ三性・種類の取り下げ中の種子は、名指しを当てにせず進んだ先の類似の門で、名指しなしと同じに止まる (§9.16)
        r, _ = self.run_case("性向", "依他起", False, extra=list(extra), content=near)
        self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", 2), r["reason"])

    def test_withdrawn_and_superseded_seed_is_still_not_consulted(self):
        rows = [_seed(1, GATE_CONDS, content=GATE_L, kind="性向", sansho="依他起"),
                _seed(2, GATE_CONDS, content=GATE_W, superseded_by=9, withdrawn=WITHDRAWN)]
        r = _imprint(_store(rows), user="どうなってる", asst=GATE_W + "。", content=GATE_W, conds=GATE_CONDS, kind="性向",
                     evidence=[{"source": "assistant", "span": GATE_W + "。"}], action="reinforce", target_id=1)
        self.assertNotIn("withdrawn_match", r)
        self.assertIs(r.get("is_new"), True, r["reason"])

    def test_withdrawal_in_another_project_does_not_stop(self):
        r, _ = self.run_case("性向", "圓成實", False, project="/other")
        self.assertNotIn("withdrawn_match", r)
        self.assertIs(r.get("is_new"), True, r["reason"])


class TestNamedGateUserStatedContent(unittest.TestCase):
    """§9.16: 照らす範囲は「利用者が中身を言ったか」で分ける。依頼の言・問いだけの提案は言っていない側。"""

    ANSWER = GATE_W + "。"

    def run_case(self, said, w_sansho="圓成實", w_kind="性向", kind="性向", window=None, evidence=None, target=1, **kw):
        store = _store([_seed(1, GATE_CONDS, content=GATE_L, kind="性向", sansho="依他起"),
                        _seed(2, GATE_CONDS, content=GATE_W, kind=w_kind, sansho=w_sansho)])
        store.withdraw(2, WITHDRAWN)
        r = _imprint(store, content=GATE_W, conds=GATE_CONDS, kind=kind, action="reinforce", target_id=target,
                     turn=window or LedgerTurn(user_text=said, assistant_text=self.ANSWER, id=7, project=PROJ),
                     evidence=evidence or [{"source": "user", "span": said}, {"source": "assistant", "span": self.ANSWER}], **kw)
        return r, store

    def assert_stopped(self, r, store, label):
        self.assertEqual((r["decision"], r.get("withdrawn_match"), r["seed"]), ("取り下げ照合", 2, None), (label, r["reason"]))
        self.assertEqual(len(store.state["seeds"]), 2, label)

    def test_request_words_alone_are_stopped(self):
        for injected in (None, {0: {1}}):
            r, store = self.run_case(CHECK, imprint_kw={"injected_by_turn": injected})
            self.assert_stopped(r, store, injected)

    def test_question_words_are_stopped(self):
        said = "ログは毎晩まとめて削除するんだったっけ？"
        for target in (1, 2):   # 名指した相手が取り下げ中でも同じ
            r, store = self.run_case(said, target=target)
            self.assert_stopped(r, store, target)

    def test_content_stated_in_the_users_words_is_planted(self):
        for target in (1, 2):
            said = "ログは毎晩まとめて削除する。"
            r, _ = self.run_case(said, w_sansho="依他起", target=target, evidence=[{"source": "user", "span": said}])
            self.assertNotIn("withdrawn_match", r, (target, r["reason"]))
            self.assertIs(r.get("is_new"), True, r["reason"])

    def test_observed_workaround_without_user_words_is_stopped(self):
        # 観測の窓の 回避策 は利用者の span が無い = 種類が 回避策 でも言っていない側
        conds = ["foo", "pip install"]
        gone = "foo の pip install は失敗した。原因は版 2.0 が配布に無いこと"
        store = _store([_seed(1, conds, content="foo は版を固定して入れる", kind="回避策", sansho="依他起"),
                        _seed(2, conds, content=gone, kind="回避策")])
        store.withdraw(2, WITHDRAWN)
        act, res = "pip install foo==2.0", "No matching distribution found"
        turn = ObservedTurn("", act + " を試した", "ERROR: " + res + " for foo==2.0", project=PROJ)
        r = store.imprint([turn], {"content": gone, "conditions": conds, "polarity": "無記", "kind": "回避策",
                                   "action": "reinforce", "target_id": 1,
                                   "evidence": [{"source": "assistant", "span": act}, {"source": "assistant", "span": res}]})
        self.assertEqual((r["kind"], r["decision"], r.get("withdrawn_match")), ("回避策", "取り下げ照合", 2), r["reason"])
        self.assertEqual(len(store.state["seeds"]), 2)

    def test_approved_again_by_the_approval_pair_is_planted(self):
        rec = "**推奨: 案2（ログは毎晩まとめて削除する）**"
        for w_kind, w_sansho in (("性向", "圓成實"), ("性向", "依他起")):   # W の種類が違う・三性が違う
            window = [LedgerTurn(user_text="どうする？", assistant_text=rec, id=7, project=PROJ),
                      LedgerTurn(user_text="推奨でGO", assistant_text="了解", id=8, project=PROJ)]
            r, _ = self.run_case(None, w_sansho=w_sansho, w_kind=w_kind, kind="決定", window=window,
                                 evidence=[{"source": "assistant", "span": rec}, {"source": "user", "span": "推奨でGO"}],
                                 imprint_kw={"injected_by_turn": {}, "session_by_turn": ["s", "s"]})
            self.assertEqual((r["kind"], r["sansho"]), ("決定", "依他起"), r["reason"])
            self.assertNotIn("withdrawn_match", r, (w_sansho, r["reason"]))
            self.assertIs(r.get("is_new"), True, r["reason"])


class TestNamingReturnsNoMoreThanNotNaming(unittest.TestCase):
    """§9.16 の原則: 名指しは、名指しなしより多くを戻さない。同じ提案を名指しあり・なしで出して、読む列に出る本文を比べる。"""

    def run_both(self, said, kind="性向", w_kind="性向", w_sansho="圓成實", l_sansho="依他起", gone=GATE_W,
                 window=None, evidence=None, imprint_kw=None):
        out = {}
        for named in (True, False):
            store = _store([_seed(1, GATE_CONDS, content=GATE_L, kind=kind, sansho=l_sansho),
                            _seed(2, GATE_CONDS, content=gone, kind=w_kind, sansho=w_sansho)])
            store.withdraw(2, WITHDRAWN)
            answer = gone + "。"
            turns = window or [LedgerTurn(user_text=said, assistant_text=answer, id=7, project=PROJ)]
            extra = {"action": "reinforce", "target_id": 1} if named else {}
            r = store.imprint(turns, dict({"content": gone, "conditions": GATE_CONDS, "polarity": "無記", "kind": kind,
                                           "evidence": evidence or [{"source": "user", "span": said},
                                                                    {"source": "assistant", "span": answer}]}, **extra),
                              **(imprint_kw or {}))
            shown = {x["content"] for x in alaya.current_seeds(store.state["seeds"]) if not x.get("withdrawn")}
            out[named] = (shown, r)
        return out

    def assert_no_more(self, out, label, gone=GATE_W):
        named, unnamed = out[True], out[False]
        self.assertIn(GATE_L, named[0], (label, named[1]["reason"]))   # 生きた L は読む列に残る
        self.assertLessEqual(gone in named[0], gone in unnamed[0], (label, named[1]["reason"]))

    def test_request_and_correction_words_with_named_target(self):
        cause = "ログは容量が原因なので毎晩まとめて削除する"
        request, back = "ログの毎晩の件を全部確認して。", "違うので、元に戻してください。"
        for w_kind, w_sansho in (("性向", "圓成實"), ("決定", "圓成實"), ("決定", "依他起"), ("性向", "依他起")):
            for kind in ("決定", "性向"):
                if (w_kind, w_sansho) == (kind, "依他起"):
                    continue   # 同じ三性・種類は、狭い範囲の取り下げ照合が止める
                self.assert_no_more(self.run_both(request, kind=kind, w_kind=w_kind, w_sansho=w_sansho), (kind, w_kind, w_sansho))
            answer = cause + "。"
            window = [LedgerTurn(user_text="どうする？", assistant_text=answer, id=7, project=PROJ),
                      LedgerTurn(user_text=back, assistant_text="了解", id=8, project=PROJ)]
            self.assert_no_more(self.run_both(None, kind="回避策", w_kind=w_kind, w_sansho=w_sansho, gone=cause, window=window,
                                              evidence=[{"source": "assistant", "span": answer}, {"source": "user", "span": back}],
                                              imprint_kw={"injected_by_turn": {}, "session_by_turn": ["s", "s"]}),
                                ("回避策", w_kind, w_sansho), gone=cause)

    def test_named_arm_is_not_trusted_and_says_so(self):
        out = self.run_both("ログの毎晩の件を全部確認して。")
        r = out[True][1]
        self.assertIn("名指し #1 は当てにしない", r["reason"])
        self.assertEqual((r.get("is_new"), r.get("same_as")), (True, None), r["reason"])
        self.assertEqual(out[True][0], out[False][0])   # 名指しなしと同じ (別の種子として植わる = 受け入れた限界)

    def test_missing_target_is_not_distrusted(self):
        out = self.run_both("ログの毎晩の件を全部確認して。", imprint_kw=None)
        store = _store([_seed(1, GATE_CONDS, content=GATE_L, kind="性向", sansho="依他起"),
                        _seed(2, GATE_CONDS, content=GATE_W, kind="性向", sansho="圓成實")])
        store.withdraw(2, WITHDRAWN)
        turn = LedgerTurn(user_text="ログの毎晩の件を全部確認して。", assistant_text=GATE_W + "。", id=7, project=PROJ)
        r = store.imprint([turn], {"content": GATE_W, "conditions": GATE_CONDS, "polarity": "無記", "kind": "性向",
                                   "action": "reinforce", "target_id": 99,
                                   "evidence": [{"source": "user", "span": turn.user_text},
                                                {"source": "assistant", "span": turn.assistant_text}]})
        self.assertNotIn("当てにしない", r["reason"])
        self.assertEqual(r.get("is_new"), out[False][1].get("is_new"), r["reason"])

    def test_echo_rule_does_not_group_with_the_distrusted_target(self):
        rec = "**推奨: 案2（ログは毎晩まとめて削除する）**"
        window = [LedgerTurn(user_text="どうする？", assistant_text=rec, id=7, project=PROJ),
                  LedgerTurn(user_text="推奨でGO", assistant_text="了解", id=8, project=PROJ)]
        out = self.run_both(None, kind="決定", w_sansho="圓成實", window=window,
                            evidence=[{"source": "assistant", "span": rec}, {"source": "user", "span": "推奨でGO"}],
                            imprint_kw={"injected_by_turn": {0: {1}, 1: {1}}, "session_by_turn": ["s", "s"]})
        self.assertIs(out[False][1].get("same_as_echo"), True, out[False][1]["reason"])   # 名指しなしは復唱の組
        r = out[True][1]
        self.assertEqual((r.get("echo_match"), r["seed"], r.get("same_as")), (1, None, None), r["reason"])
        self.assert_no_more(out, "承認の対")


class TestNamedTargetIsTheOnlyRival(unittest.TestCase):
    """§9.16: 名指しを当てにするかは、取り下げ中の種子と名指された相手だけの本文の似かたで決める (再検収の中 1・中 3)。"""

    def rows(self, z_content, l_sansho="依他起", w_sansho="圓成實"):
        store = _store([_seed(1, GATE_CONDS, content=GATE_L, kind="性向", sansho=l_sansho),
                        _seed(2, GATE_CONDS, content=GATE_W, kind="性向", sansho=w_sansho),
                        _seed(3, GATE_CONDS, content=z_content, kind="所在", sansho="圓成實")])
        store.withdraw(2, WITHDRAWN)
        return store

    def test_unrelated_live_seed_does_not_restore_trust_in_the_named_target(self):
        for z in (GATE_W, GATE_W + "よ"):   # Z は W と同文・提案に W より近い
            for stated in (True, False):
                with self.subTest(z=z, stated=stated):
                    store = self.rows(z, l_sansho="圓成實" if stated else "依他起", w_sansho="依他起" if stated else "圓成實")
                    said = z + "、のがいい。"
                    r = _imprint(store, user=said if stated else "どうなってる", asst=said, content=z, conds=GATE_CONDS, kind="性向",
                                 evidence=[{"source": "user" if stated else "assistant", "span": said}],
                                 action="reinforce", target_id=1)
                    self.assertIn("名指し #1 は当てにしない", r["reason"])
                    self.assertIsNone(r.get("same_as"), r["reason"])
                    self.assertIn(GATE_L, {x["content"] for x in alaya.current_seeds(store.state["seeds"])})

    def test_stated_named_reinforce_is_gated_in_the_same_scope(self):
        store = self.rows(GATE_W, l_sansho="圓成實")
        said = GATE_W + "のがいい。"
        r = _imprint(store, user=said, content=GATE_W, conds=GATE_CONDS, kind="性向", action="reinforce", target_id=1)
        self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", 2), r["reason"])
        self.assertEqual(len(store.state["seeds"]), 3)

    def test_gate_ties(self):
        """名指しの門で取り下げ中と名指された相手の本文の似かたが同じなら、止めず、名指しも当てにする。"""
        for stated in (True, False):
            with self.subTest(stated=stated):
                sansho = "圓成實" if stated else "依他起"
                store = _store([_seed(1, GATE_CONDS, content=GATE_W, kind="性向", sansho=sansho),
                                _seed(2, GATE_CONDS, content=GATE_W, kind="性向", sansho=sansho)])
                store.withdraw(2, WITHDRAWN)
                said = GATE_W + "のがいい。"
                r = _imprint(store, user=said if stated else "どうなってる", asst=said, content=GATE_W, conds=GATE_CONDS, kind="性向",
                             evidence=[{"source": "user" if stated else "assistant", "span": said}],
                             action="reinforce", target_id=1)
                self.assertNotEqual(r["decision"], "取り下げ照合", r["reason"])
                self.assertNotIn("当てにしない", r["reason"])


class TestUnnamedGateComparesContent(unittest.TestCase):
    """§9.17: 門の最良は本文の似かたで比べる。"""

    def test_tie_with_a_different_live_seed_still_gates_withdrawn_content(self):
        store = _store([_seed(1, GATE_CONDS, content=GATE_L), _seed(2, GATE_CONDS, content=GATE_W)])
        store.withdraw(2, WITHDRAWN)
        r = _imprint(store, user=GATE_W + "。", content=GATE_W, conds=GATE_CONDS)
        self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", 2), r["reason"])
        self.assertEqual(len(store.state["seeds"]), 2)

    # 生きた L とも取り下げ中の W とも本文は似ない決定
    DECIDED = "設定ファイルの置き場は config の下に集める"
    W_TEXT = "設定の保存は週に一度まとめて行う"
    L_TEXT = "画面の配色は暗い方を既定にする"

    def decide(self, rows, content=None):
        store = _store(rows)
        for row in rows:
            if row["content"] == self.W_TEXT:
                store.withdraw(row["id"], WITHDRAWN)
        said = (content or self.DECIDED) + "、別案ではなくこれで行く。設定 保存"
        return _imprint(store, user=said, content=content or self.DECIDED, conds=["設定", "保存"])

    def test_condition_only_withdrawn_seed_does_not_stop_a_new_decision(self):
        w = lambda i, conds: _seed(i, conds, content=self.W_TEXT)
        live = lambda i, conds: _seed(i, conds, content=self.L_TEXT)
        near, far = ["設定", "保存"], ["設定", "保存", "期限"]   # 提案の縁との Jaccard 1.0 と 0.67
        r = self.decide([live(1, near), w(2, far)])
        self.assertEqual((r["decision"] != "取り下げ照合", r.get("is_new")), (True, True), r["reason"])
        for label, rows in (("生きた候補が無い", [w(2, far)]), ("縁の似かたでも取り下げ中が勝つ", [live(1, far), w(2, near)])):
            with self.subTest(label):
                r = self.decide(rows)
                self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", 2), r["reason"])

    def test_gate_ties(self):
        """本文の似かたが同点なら、縁と本文の大きい方が勝つ (倉庫の順より先)。"""
        near, far = ["ログ", "毎晩"], ["ログ", "毎晩", "圧縮"]
        content = GATE_W + "方針"
        for withdrawn_conds, live_conds, stopped in ((near, far, True), (far, near, False)):
            with self.subTest(stopped=stopped):
                order = [(1, live_conds), (2, withdrawn_conds)] if stopped else [(2, withdrawn_conds), (1, live_conds)]
                store = _store([_seed(i, conds, content=GATE_W) for i, conds in order])
                store.withdraw(2, WITHDRAWN)
                said = content + "、別案ではなくこれで行く。"
                r = _imprint(store, user=said, content=content, conds=near)
                self.assertEqual(r["decision"] == "取り下げ照合", stopped, r["reason"])


class TestGateEdges(unittest.TestCase):
    """§9.16・§9.17 の細い条件: 門番どうしは本文の近い方、名指しの門は本文の似かたが閾値ちょうどでも止める。"""

    def test_gate_between_withdrawn_and_twin_shadow_picks_closer_content(self):
        content = GATE_L + "方針だ"
        few, many = GATE_CONDS, GATE_CONDS + ["甲", "乙", "丙", "丁"]   # 提案の縁との Jaccard 1.0 と 0.33
        near, far = GATE_L, "画面の配色は暗い方を既定にする"
        for closer, decision, reported in (("W", "取り下げ照合", "withdrawn_match"), ("H", "双子照合", "twin_match")):
            with self.subTest(closer=closer):
                hidden = _seed(2, many if closer == "H" else few, content=near if closer == "H" else far,
                               kind="性向", sansho="依他起")
                gone = _seed(3, many if closer == "W" else few, content=near if closer == "W" else far,
                             kind="性向", sansho="依他起")
                shade = _seed(1, GATE_CONDS, content="別の事の種子", kind="性向")   # H を双子として隠す 圓成實
                store = _store([shade, hidden, gone])
                store.withdraw(3, WITHDRAWN)
                r = _assistant_only(store, span=content + "。", content=content, conds=GATE_CONDS, kind="性向")
                self.assertEqual((r["decision"], r.get(reported)), (decision, 3 if closer == "W" else 2), r["reason"])

    def test_named_gate_at_exact_threshold(self):
        content = "ログは毎晩まとめて"
        gone = content + "圧縮して保管する"
        self.assertEqual(alaya._jaccard(alaya._content_ngrams(content), alaya._content_ngrams(gone)), 0.5)
        store = _store([_seed(1, GATE_CONDS, content="画面の配色は暗い方を既定にする", kind="性向", sansho="依他起"),
                        _seed(2, GATE_CONDS, content=gone, kind="性向")])
        store.withdraw(2, WITHDRAWN)
        r = _assistant_only(store, span=content + "。", content=content, conds=GATE_CONDS, kind="性向",
                            action="reinforce", target_id=1)
        self.assertEqual((r["decision"], r.get("withdrawn_match")), ("取り下げ照合", 2), r["reason"])
        self.assertEqual(len(store.state["seeds"]), 2)


class TestTwinSplit(unittest.TestCase):
    """§3: 双子照合は組にしない。利用者の言が在る・似ていないときは次の段へ進む。"""

    SAID = "キャッシュは Redis の予定だ。"

    def pair(self, content="キャッシュは Redis の予定", **extra):
        return _store([_cache(1, **extra), _cache(8, sansho="依他起", content=content, span=self.SAID, **extra)])

    def test_user_words_and_like_content_is_planted_without_grouping(self):
        store = self.pair()
        r = _imprint(store, asst=self.SAID, content="キャッシュは Redis の予定",
                     evidence=[{"source": "user", "span": TEXT}, {"source": "assistant", "span": self.SAID}])
        self.assertTrue(r["is_new"], r["reason"])
        self.assertEqual(r["decision"], "依他起")
        self.assertNotIn("twin_match", r)
        self.assertNotIn("same_as", r)
        self.assertEqual(store.list_imprint_log()[-1]["decision"], "依他起")

    def test_assistant_only_and_unlike_is_planted(self):
        store = self.pair("キャッシュは Redis に寄せる方向で当面は進める予定だが詳細は未定", kind="性向")
        r = _assistant_only(store, span="Redis のキャッシュ", content=OTHER, kind="性向")
        self.assertTrue(r["is_new"], r["reason"])
        self.assertNotIn("twin_match", r)

    def test_assistant_only_and_like_twin_stays_record_only(self):
        store = self.pair(kind="性向")
        r = _assistant_only(store, span=self.SAID, content="キャッシュは Redis の予定", kind="性向")
        self.assertEqual((r["decision"], r.get("twin_match")), ("双子照合", 8), r["reason"])
        self.assertEqual(len(store.state["seeds"]), 2)


class TestSupersedeBoundary(unittest.TestCase):
    """§2・§9.7: 値が替わる置き換えは `seeds_before` を書き、前の員は強さに入らない。"""

    def test_boundary_written_by_imprint_drops_the_earlier_members(self):
        store = _store([_cache(1, strength=4), _cache(2, same_as=1, strength=2)])
        r = _imprint(store, content="キャッシュは Redis に変える", action="supersede", target_id=2)
        self.assertTrue(r["superseded"], r["reason"])
        self.assertEqual(_by_id(store)[2]["history"][-1]["seeds_before"], 3)
        self.assertEqual(_view(store)[2]["strength"], 1)
        _imprint(store, content="キャッシュは Redis に変える", action="reinforce", target_id=2)
        self.assertEqual([(s["id"], s["strength"]) for s in alaya.current_seeds(store.state["seeds"])], [(3, 2)])

    def test_supersede_of_a_persisted_group_passes_the_save_checks(self):
        tmp = tempfile.mkdtemp(prefix="oneseed_")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        clear_state(tmp)
        write_state(tmp, {"seeds": [_cache(1, strength=4), _cache(2, same_as=1, strength=2)], "alaya_meta": {"life": 3}})
        said = "キャッシュは Redis に変える。"
        r = MemoryEngine(state_dir=tmp, new_life=False).imprint(
            [Turn(user_text=said, assistant_text="了解")],
            [{"content": "キャッシュは Redis に変える", "conditions": CONDS, "polarity": "無記", "kind": "決定", "action": "supersede",
              "target_id": 1, "evidence": [{"source": "user", "span": said}]}], project=PROJ)[0]
        self.assertTrue(r["superseded"], r["reason"])
        with ro(tmp) as conn:
            rows = [json.loads(b) for (b,) in conn.execute("SELECT body FROM seeds ORDER BY pos")]
        self.assertEqual([(s["id"], s["strength"], s.get("same_as")) for s in rows], [(1, 4, None), (2, 1, 1)])
        self.assertEqual(rows[1]["history"][-1]["seeds_before"], 3)
        self.assertEqual([(s["id"], s["strength"]) for s in alaya.current_seeds(rows)], [(2, 1)])

    def test_same_claim_writes_no_boundary(self):
        store = _store([_cache(1, strength=2)])
        r = _imprint(store, action="supersede", target_id=1)
        self.assertTrue(r["superseded"], r["reason"])
        self.assertNotIn("seeds_before", store.state["seeds"][0]["history"][-1])


class TestGroupCopyEvidences(unittest.TestCase):
    """§9.9: 組の代表が 圓成實 のとき、ほかの員の assistant の根拠は写しに入れない。"""

    def view(self, sansho_class):
        rep = _seed(2, sansho=sansho_class, same_as=1,
                    evidences=[_ev(20, "代表の言"), _ev(21, "代表の答え", "assistant")])
        member = _seed(1, sansho="依他起", evidences=[_ev(10, "員の言"), _ev(11, "員の答え", "assistant")])
        return {s["id"]: s for s in alaya.current_seeds([member, rep])}[2]

    def test_member_assistant_evidences_are_left_out_of_a_verbatim_group(self):
        view = self.view("圓成實")
        self.assertEqual([e["ledger_id"] for e in view["evidences"]], [10, 20, 21])
        self.assertEqual(view["strength"], 2)

    def test_estimate_group_keeps_all_evidences(self):
        self.assertEqual([e["ledger_id"] for e in self.view("依他起")["evidences"]], [10, 11, 20, 21])


class TestGroupByLikeContent(unittest.TestCase):
    """§4・§9.8: 群は、見出しの種子と本文が似る員だけを畳む。"""

    AB = ["甲", "乙"]

    def test_unlike_member_stands_alone_and_is_not_counted(self):
        seeds = [_seed(1, self.AB, content=CONTENT), _seed(2, self.AB, content=CONTENT + " で"), _seed(3, self.AB, content=OTHER)]
        groups = alaya.seed_groups(seeds)
        self.assertEqual([(g["size"], sorted(g["member_ids"])) for g in groups], [(2, [1, 2])])

    def test_one_member_left_is_no_group(self):
        seeds = [_seed(1, self.AB, content=CONTENT), _seed(2, self.AB, content=OTHER)]
        self.assertEqual(alaya.seed_groups(seeds), [])

    def test_like_members_sharing_nothing_directly_still_name_a_group(self):
        # #1 と #3 は本文が似るが縁は共有せず、似ない #2 を介してだけ繋がる
        seeds = [_seed(1, ["甲", "乙"], content=CONTENT), _seed(2, ["甲", "乙", "丙", "丁"], content=OTHER),
                 _seed(3, ["丙", "丁"], content=CONTENT)]
        groups = alaya.seed_groups(seeds)
        self.assertEqual([sorted(g["member_ids"]) for g in groups], [[1, 3]])
        self.assertIn(groups[0]["label"], ["甲", "乙", "丙", "丁"])


class TestCorrectCliLabel(unittest.TestCase):
    """§9.6: 置き換えの文は `is_new` を先に見る。"""

    def test_new_is_named_first(self):
        self.assertEqual(correct_cli._replacement_label({"is_new": True, "reinforced": True}), "新規")


if __name__ == "__main__":
    unittest.main()
