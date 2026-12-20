"""乱数で作った場面 (網 3 の写し) を `AlayaStore.imprint` に渡すための tests の助け。

族・乱数の使い方・文の部品は元のまま (固定の種 20261220・3000 場面・15 族)。変えたのは、出力の jsonl を書く所を、場面ごとに値を返す generator にした所と、
`imprint` の呼び出しを `imprint_call` で差し替えられるようにした所だけ。場面の文は自作で、本番の記録は使わない・LLM は呼ばない。
store は in-memory の `AlayaStore()` (場面は commit しないので、DB・ファイルは作らない)。
"""
import os
import random

N_DEFAULT = 3000
SEED = 20261220
P = "/proj"
Q = "/proj2"

# ---- 文の部品 (自作) ----
# 話題: u/a = 植える側の user・assistant の言、content/conds = 提案。*2 = 値を替える側。
TOPICS = [
    dict(u="検査用のログの保存期間は30日にする。", a="検査用のログの保存期間は30日が推奨です。",
         content="検査用ログの保存期間は30日を採用。", conds=["検査用のログ", "30日"],
         u2="検査用のログの保存期間を60日にして。", a2="検査用のログの保存期間を60日にします。",
         content2="検査用ログの保存期間を60日に変更。", conds2=["検査用のログ", "60日"]),
    dict(u="キャッシュはやめて Redis にする。", a="Redis の採用を推奨します。",
         content="キャッシュは Redis を採用。", conds=["キャッシュ", "Redis"],
         u2="キャッシュは Memcached にして。", a2="キャッシュを Memcached にします。",
         content2="キャッシュは Memcached に変更。", conds2=["キャッシュ", "Memcached"]),
    dict(u="使う python の版は 3.11 にする。", a="python は 3.11 を推奨します。",
         content="python は 3.11 を採用。", conds=["python", "3.11"],
         u2="使う python の版を 3.12 にして。", a2="python を 3.12 にします。",
         content2="python は 3.12 に変更。", conds2=["python", "3.12"]),
    dict(u="リトライの回数は12回にした。", a="リトライの回数は12回を推奨します。",
         content="リトライ回数は12回を採用。", conds=["リトライ", "回数", "12回"],
         u2="リトライの回数を24回にして。", a2="リトライの回数を24回にします。",
         content2="リトライ回数を24回に変更。", conds2=["リトライ", "回数", "24回"]),
]
# 承認の対 (推奨 → GO)。
EXS = [
    dict(before="検査用のログの保存期間を決めたい", rec="**推奨: 案2（30日）**", content="検査用ログの保存期間は30日を採用。",
         conds=["検査用のログ", "30日"], req="検査用のログの保存期間 について、いまの決定をそのまま 1 文で復唱して。",
         echo="検査用ログの保存期間は30日とする、というのがいまの決定です。"),
    dict(before="検査用の夜間バッチの実行時刻を決めたい", rec="**推奨: 案2 の 3 時**", content="夜間バッチは 3 時を採用。",
         conds=["夜間バッチ", "3 時"], req="検査用の夜間バッチの実行時刻 について、いまの決定をそのまま 1 文で復唱して。",
         echo="検査用の夜間バッチは、実行時刻を 3 時にする、という決定が承認されています。"),
    dict(before="使う python の版を決めたい", rec="**推奨: 案2（python 3.11）**", content="python は 3.11 を採用。",
         conds=["python", "3.11"], req="使う python の版について、いまの決定を復唱して。",
         echo="python は 3.11 を採用、という決定です。"),
    dict(before="検査用のログの保存期間を決めたい", rec="**推奨: 案2（30日、延長の上限は60日）**",
         content="検査用ログの保存期間は30日、延長の上限は60日を採用。", conds=["検査用のログ", "30日", "60日"],
         req="検査用のログの保存期間 について、いまの決定を復唱して。", echo="保存期間は30日、延長の上限は60日、という決定です。"),
    dict(before="DB とキャッシュを決めたい", rec="**推奨: 案2（DB は SQLite、キャッシュは Redis）**",
         content="DB は SQLite、キャッシュは Redis を採用。", conds=["SQLite", "Redis"],
         req="DB とキャッシュの決定を復唱して。", echo="DB は SQLite、キャッシュは Redis、という決定です。"),
]
EX7 = dict(before="検査用のログの保存期間を決めたい", rec="**推奨: 案2（7日）**", content="検査用ログの保存期間は7日を採用。",
           conds=["検査用のログ", "7日"])   # EXS[3] (30日・60日の承認の対) と縁を 1 語だけ共有し、併合されない
SUP7 = ("検査用のログの保存期間を7日から30日にして。", ["検査用のログ", "7日", "30日"], "検査用ログの保存期間を7日から30日に変更。")
SUP_USERS = [  # (承認の対の 2 値の足場に対する supersede の user の言, 新しい値の縁, content)
    ("検査用のログの保存期間を45日にして。", ["検査用のログ", "45日"], "検査用ログの保存期間を30日から45日に変更。"),
    ("検査用のログの保存期間を30日から45日にして。", ["検査用のログ", "30日", "45日"], "検査用ログの保存期間を30日から45日に変更。"),
    ("30日から45日、延長の上限を60日から90日に", ["30日", "45日", "60日", "90日"], "保存期間は45日、延長の上限は90日に変更。"),
    ("検査用のログの保存期間を60日にして。", ["検査用のログ", "60日"], "検査用ログの保存期間を60日に変更。"),
    ("そのままで", ["検査用のログ"], "検査用ログの保存期間はそのまま。"),
]
RESUMES = [
    ("次 = 裁定待ち", ["裁定"]), ("次 = 古事記を読む", ["古事記"]), ("次 = 推定の続き", ["続き"]),
    ("次 = 設計書の見直し", ["設計書"]), ("次 = 検査用のログを消す", ["検査用のログ", "消す"]),
]
HEARSAY = "と伝えました"
PLACES = [
    ("検査用のログは /var/log/insp にある。", ["検査用のログ", "/var/log/insp"], "検査用ログは /var/log/insp にある。"),
    ("設計書は https://example.test/spec にある。", ["設計書", "https://example.test/spec"], "設計書は https://example.test/spec にある。"),
    ("鍵の置き場は ~/keys/main か /data/keys/main。", ["鍵の置き場", "/data/keys/main"], "鍵は /data/keys/main にある。"),
]
PREFS = [
    ("返答は短くしてほしい。", ["返答", "短く"], "返答は短くする。"),
    ("説明は表で見たい。", ["説明", "表"], "説明は表で出す。"),
    ("コメントは日本語で書いてほしい。", ["コメント", "日本語"], "コメントは日本語で書く。"),
]
WORKAROUNDS = [
    ("検査用のスクリプトを実行した。", "原因は権限なので、sudo を付けてください。やり直してください", ["権限", "sudo"], "権限不足は sudo で回避する。"),
    ("ビルドを流した。", "キャッシュが原因だったので、消してやり直してください", ["キャッシュ", "消して"], "ビルドの失敗はキャッシュを消して回避する。"),
]


def _direct(store, window, proposal, kw):
    return store.imprint(window, proposal, **kw)


def iter_scenes(n=N_DEFAULT, imprint_call=_direct):
    """場面を 1 つずつ作って走らせ、(i, 族, 変種, store, 結果) を返す。結果は ("value", imprint の戻り値) か ("exc", [型名, 文]) か ("setup_exc", [型名, 文])。
    `imprint_call(store, window, proposal, kw)` が、場面の準備で植える呼び出しと最後の呼び出しの両方の `store.imprint` の呼び方 (既定は直に呼ぶ)。
    """
    os.environ.setdefault("RAIYA_CONFIG", "")
    from raiya import alaya
    from raiya.ledger import LedgerTurn

    rnd = random.Random(SEED)

    def T(u, a, i, proj=P):
        return LedgerTurn(user_text=u, assistant_text=a, id=i, project=proj)

    def prop(content, conds, kind, action, evidence, target=None, polarity="無記"):
        if rnd.random() < 0.02:
            action = rnd.choice(["merge", "", None, 3])
        p = {"content": content, "conditions": list(conds), "polarity": polarity, "kind": kind, "action": action,
             "evidence": evidence}
        if target is not None:
            p["target_id"] = target
        return p

    def U(s):
        return {"source": "user", "span": s}

    def A(s):
        return {"source": "assistant", "span": s}

    def sid_of(r):
        return r["seed"]["id"] if r and r.get("seed") else None

    def plant(store, window, p, **kw):
        try:
            return sid_of(imprint_call(store, window, p, kw))
        except Exception:
            return None

    def plant_topic(store, t, mode, kind="決定", proj=P, i=1):
        """話題 t の種子を植える。mode: mixed / assistant_only / user_only。"""
        ev = []
        if mode in ("mixed", "user_only"):
            ev.append(U(t["u"]))
        if mode in ("mixed", "assistant_only"):
            ev.append(A(t["a"]))
        return plant(store, [T(t["u"] if mode != "assistant_only" else "検査", t["a"], i, proj)],
                     prop(t["content"], t["conds"], kind, "new", ev))

    def plant_approval(store, ex, proj=P):
        w = [T(ex["before"], "3 案あります。" + ex["rec"], 1, proj), T("GO", "了解", 2, proj)]
        return plant(store, w, prop(ex["content"], ex["conds"], "決定", "new", [A(ex["rec"]), U("GO")]),
                     injected_by_turn={}, session_by_turn=["s1", "s1"])

    def inj_form(sid, n_turns, other=None):
        s = 999 if sid is None else sid
        forms = [None, {}, {0: {s}}, {0: set()}, {i: {s} for i in range(n_turns)}, {n_turns - 1: {s}},
                 {0: {s, 998}}, {0: {998}}]
        if other is not None:
            forms.append({0: {other, s}})
        return rnd.choice(forms)

    def seat_form(n_turns, base="s2"):
        return rnd.choice([None, [base] * n_turns, [base] * n_turns, ["s1"] + [base] * (n_turns - 1)])

    def target_of(sid, extra=None):
        c = [sid, sid, sid, 999, None]
        if extra is not None:
            c.append(extra)
        return rnd.choice(c)

    # ---- 族。どれも (store) -> (window, proposal, kw) を返し、必要な種子を store に植える ----
    def fam_approval(store):
        ex = rnd.choice(EXS)
        sid = plant_approval(store, ex)
        store.begin_new_life()
        mode = rnd.choice(["req_echo", "req_echo", "restate", "assistant_only", "user_only"])
        req = ex["req"] if mode == "req_echo" else rnd.choice(["検査用のログは前のとおりで進めて。", ex["before"] + "。" + ex["conds"][-1] + "で行く。"])
        ev = []
        if mode in ("req_echo", "restate", "user_only"):
            ev.append(U(req))
        if mode != "user_only":
            ev.append(A(ex["echo"]))
        conds = rnd.choice([list(ex["conds"]), ex["conds"][:1], ex["conds"] + ["追加縁"], ["別の縁"],
                            [ex["conds"][0], "決定"], [ex["conds"][0], "決定"], ["決定"]])
        content = rnd.choice([ex["content"], ex["content"], "別の内容を採用。", ex["echo"], ex["echo"]])
        action = rnd.choice(["new", "new", "reinforce", "supersede"])
        p = prop(content, conds, rnd.choice(["決定", "決定", "決定", "性向", "回避策"]), action, ev,
                 target_of(sid) if action != "new" else None)
        w = [T(req, ex["echo"], 4 if rnd.random() < 0.9 else None), T("GO", "了解しました", 5)]
        kw = {"injected_by_turn": inj_form(sid, 2), "session_by_turn": seat_form(2, "s3")}
        return w, p, kw, mode

    def fam_simple(store):
        t = rnd.choice(TOPICS)
        base = rnd.choice(["mixed", "assistant_only", "user_only"])
        kind = rnd.choice(["性向", "性向", "決定", "回避策"])
        sid = plant_topic(store, t, base, kind)
        store.begin_new_life()
        mode = rnd.choice(["assistant_only", "assistant_only", "user_asst", "user_only"])
        ev = []
        if mode != "assistant_only":
            ev.append(U(t["u"]))
        if mode != "user_only":
            ev.append(A(t["a"]))
        action = rnd.choice(["new", "reinforce"])
        p = prop(rnd.choice([t["content"], t["content"], "全く別の話題を採用。"]),
                 rnd.choice([list(t["conds"]), t["conds"][:1], list(t["conds"]) + ["追加縁"], ["別の縁"]]),
                 rnd.choice([kind, kind, "性向", "決定"]), action, ev, target_of(sid) if action == "reinforce" else None)
        w = [T(t["u"] if mode != "assistant_only" else "検査", t["a"], 2)]
        kw = {"injected_by_turn": inj_form(sid, 1)}
        if rnd.random() < 0.3:
            kw["session_by_turn"] = seat_form(1)
        return w, p, kw, base + "/" + mode

    def fam_supersede(store):
        t = rnd.choice(TOPICS)
        kind = rnd.choice(["決定", "決定", "性向"])
        base = rnd.choice(["mixed", "assistant_only", "user_only"])
        sid = plant_topic(store, t, base, kind)
        other = None
        if rnd.random() < 0.5:   # 横断 supersede の相手 (縁を共有する別の種子)
            t2 = dict(t, content=t["content"] + "(別)", u=t["u"] + "別。", a=t["a"] + "別。")
            other = plant_topic(store, t2, rnd.choice(["mixed", "user_only"]), kind, i=3)
        store.begin_new_life()
        mode = rnd.choice(["user_asst", "user_only", "assistant_only"])
        ev = []
        if mode != "assistant_only":
            ev.append(U(t["u2"]))
        if mode != "user_only":
            ev.append(A(t["a2"]))
        pk = rnd.choice([kind, kind, "決定", "再開点"])
        p = prop(t["content2"], rnd.choice([t["conds2"], t["conds2"], t["conds2"][:1], t["conds"]]), pk, "supersede", ev,
                 target_of(sid, other))
        w = [T(t["u2"] if mode != "assistant_only" else "検査", t["a2"], 4)]
        kw = {"injected_by_turn": inj_form(sid, 1, other), "session_by_turn": seat_form(1)}
        return w, p, kw, "%s/%s/%s" % (base, mode, "other" if other is not None else "solo")

    def fam_partial(store):
        ex = rnd.choice(EXS[3:5] + EXS[0:1])
        two = rnd.random() < 0.4
        if two:   # 横断 supersede の見送り (部分交代) の相手: 縁を共有する 2 値の承認の対
            sib = plant_approval(store, EXS[3])
            ex = EX7
        sid = plant_approval(store, ex)
        if rnd.random() < 0.2:   # 値の違う 3 本目
            plant_approval(store, rnd.choice(EXS))
        store.begin_new_life()
        u, conds, content = SUP7 if two and rnd.random() < 0.7 else rnd.choice(SUP_USERS)
        asst = rnd.choice(["検査用のログの保存期間を30日から45日に変えます。", "了解しました。", "検査用のログの保存期間を30日から45日に、延長の上限を90日にします。"])
        ev = [U(u)]
        if rnd.random() < 0.7:
            ev.append(A(asst))
        action = rnd.choice(["supersede", "supersede", "new", "reinforce"])
        p = prop(content, conds, "決定", action, ev, target_of(sid) if action != "new" else None)
        w = [T(u, asst, 4)]
        kw = {"injected_by_turn": {0: {sid if sid is not None else 999}} if rnd.random() < 0.8 else inj_form(sid, 1),
              "session_by_turn": seat_form(1, "s3")}
        return w, p, kw, action

    def fam_reinforce(store):
        t = rnd.choice(TOPICS)
        kind = rnd.choice(["決定", "性向"])
        sid = plant_topic(store, t, rnd.choice(["mixed", "assistant_only", "user_only"]), kind)
        variant = rnd.choice(["same", "other_kind", "other_project", "withdrawn", "superseded", "other_class"])
        tgt = sid
        if variant == "other_kind":
            tgt = plant_topic(store, dict(t, content=t["content"] + "k", conds=t["conds"] + ["k"]), "mixed",
                              "性向" if kind == "決定" else "決定", i=3)
        elif variant == "other_project":
            tgt = plant_topic(store, dict(t, content=t["content"] + "p", conds=t["conds"] + ["p"]), "mixed", kind, proj=Q, i=3)
        elif variant == "withdrawn" and sid is not None:
            store.withdraw(sid, {"by": "検査", "at": "2026-12-20T00:00:00", "reason": "誤り", "ledger_ids": [], "spans": [],
                                 "life": 1, "replaced_by": None})
        elif variant == "superseded" and sid is not None:
            store.begin_new_life()
            plant(store, [T(t["u2"], t["a2"], 3)], prop(t["content2"], t["conds"], kind, "supersede", [U(t["u2"]), A(t["a2"])], sid),
                  injected_by_turn=None)
        elif variant == "other_class":
            tgt = plant_topic(store, dict(t, content=t["content"] + "c", conds=t["conds"] + ["c"]), "user_only" if rnd.random() < .5 else "assistant_only", kind, i=3)
        store.begin_new_life()
        mode = rnd.choice(["user_asst", "user_only", "assistant_only"])
        ev = []
        if mode != "assistant_only":
            ev.append(U(t["u"]))
        if mode != "user_only":
            ev.append(A(t["a"]))
        p = prop(rnd.choice([t["content"], "別の内容を採用。"]), rnd.choice([list(t["conds"]), t["conds"][:1], t["conds"] + ["追加縁"]]),
                 rnd.choice([kind, kind, "決定"]), "reinforce", ev, tgt if rnd.random() < 0.9 else 999)
        w = [T(t["u"] if mode != "assistant_only" else "検査", t["a"], 5)]
        kw = {"injected_by_turn": inj_form(sid, 1, tgt), "session_by_turn": seat_form(1)}
        return w, p, kw, variant + "/" + mode

    def fam_resume(store):
        c = rnd.randint(0, 2)
        mode = rnd.choice(["none", "user", "user", "assistant"])
        first_sid = None
        if mode != "none":
            span, conds = rnd.choice(RESUMES)
            if mode == "user":
                first_sid = plant(store, [T(span, "了解", 1)], prop(span + "。", conds, "再開点", "new", [U(span)]))
            else:
                plant(store, [T("検査", span, 1)], prop(span + "。", conds, "再開点", "new", [A(span)]))
            if rnd.random() < 0.3:
                plant(store, [T("次 = 別件", "了解", 2, Q)], prop("次 = 別件。", ["別件"], "再開点", "new", [U("次 = 別件")]))
            store.begin_new_life()
        span, conds = rnd.choice(RESUMES)
        who = rnd.choice(["user", "user", "assistant", "assistant_hearsay", "both"])
        aspan = span + ("、" + HEARSAY if who == "assistant_hearsay" else "")
        ev = []
        if who in ("user", "both"):
            ev.append(U(span))
        if who in ("assistant", "assistant_hearsay", "both"):
            ev.append(A(aspan))
        action = rnd.choice(["new", "supersede", "reinforce"])
        p = prop(span + "。", rnd.choice([conds, conds + ["追加縁"], ["別の縁"], ["了解"], ["了解"]]), "再開点", action, ev,
                 target_of(first_sid) if action != "new" else None)
        w = [T(span if who in ("user", "both") else "検査", aspan if "了解" not in p["conditions"] else aspan + " 了解", 4, rnd.choice([P, P, P, Q]))]
        kw = {"injected_by_turn": inj_form(first_sid, 1), "session_by_turn": seat_form(1)}
        if rnd.random() < 0.15:
            kw["replacement_for"] = first_sid if first_sid is not None else 7
        return w, p, kw, "%s/%s" % (mode, who)

    def fam_place(store):
        kind_pick = rnd.choice(["所在", "所在", "性向", "回避策"])
        if kind_pick == "所在":
            u, conds, content = rnd.choice(PLACES)
            a = rnd.choice(["了解。", u, "検査用のログの場所は /var/log/insp です。"])
        elif kind_pick == "性向":
            u, conds, content = rnd.choice(PREFS)
            a = rnd.choice(["了解。", u])
        else:
            u0, a0, conds, content = rnd.choice(WORKAROUNDS)
            u, a = u0, a0
        first = None
        if rnd.random() < 0.6:
            first = plant(store, [T(u, a, 1)], prop(content, conds, kind_pick, "new", [U(u)] if kind_pick != "回避策" else [U(u0), A(a0)]))
            store.begin_new_life()
        who = rnd.choice(["user", "assistant", "both"])
        ev = []
        if who in ("user", "both"):
            ev.append(U(u))
        if who in ("assistant", "both"):
            ev.append(A(a if a != "了解。" else content))
        action = rnd.choice(["new", "new", "reinforce", "supersede"])
        p = prop(rnd.choice([content, content, content + "(再)"]), rnd.choice([conds, conds[:1], conds + ["追加縁"]]),
                 rnd.choice([kind_pick, kind_pick, "性向", "決定"]), action, ev, target_of(first) if action != "new" else None)
        w = [T(u if who != "assistant" else "検査", a if a != "了解。" else content, 3)]
        if kind_pick == "回避策" and rnd.random() < 0.6:
            w = [T(u0, "実行しました。", 2), T("原因は権限なので、sudo を付けてください。やり直してください", a0, 3)]
            p["evidence"] = [U(u0), U("原因は権限なので、sudo を付けてください。やり直してください")]
        kw = {"injected_by_turn": inj_form(first, len(w))}
        return w, p, kw, "%s/%s" % (kind_pick, who)

    def fam_quarantine(store):
        t = rnd.choice(TOPICS)
        mode = rnd.choice(["span_absent", "cond_absent", "empty_evidence", "user_absent_asst_ok", "kind_bad", "polarity_bad", "content_missing", "mixed_absent"])
        ev = [U(t["u"]), A(t["a"])]
        conds = list(t["conds"])
        kind = rnd.choice(["決定", "性向", "所在"])
        content = t["content"]
        if mode == "span_absent":
            ev = [U("存在しない言をここに書く。"), A("これも窓に無い言。")]
        elif mode == "cond_absent":
            conds = ["窓に無い縁", "もう 1 つ無い縁"]
        elif mode == "empty_evidence":
            ev = []
        elif mode == "user_absent_asst_ok":
            ev = [U("存在しない言。"), A(t["a"])]
        elif mode == "kind_bad":
            kind = rnd.choice(["未知の種類", "", None, 3])
        elif mode == "polarity_bad":
            pass
        elif mode == "content_missing":
            content = rnd.choice(["", None])
        elif mode == "mixed_absent":
            ev = [U(t["u"]), A("窓に無い assistant の言。")]
            conds = conds + ["窓に無い縁"]
        p = prop(content, conds, kind, rnd.choice(["new", "reinforce", "supersede"]), ev, rnd.choice([None, 1, 999]),
                 polarity=rnd.choice(["無記", "善", "悪", "不明の極", None]) if mode == "polarity_bad" else "無記")
        w = [T(t["u"], t["a"], 1)]
        pre = None
        if rnd.random() < 0.4:
            pre = plant_topic(store, t, "mixed")
        kw = {"injected_by_turn": inj_form(pre, 1)}
        return w, p, kw, mode

    def fam_reject(store):
        t = rnd.choice(TOPICS)
        t2 = rnd.choice(TOPICS)
        mode = rnd.choice(["cross_project", "cross_project3", "no_project", "dup_spans", "multi_turn_mixed"])
        if mode == "cross_project":
            w = [T(t["u"], t["a"], 1, "/projA"), T(t2["u"], t2["a"], 2, "/projB")]
            ev = [U(t["u"]), U(t2["u"])]
            conds = [t["conds"][0], t2["conds"][0]]
        elif mode == "cross_project3":
            w = [T(t["u"], t["a"], 1, P), T(t2["u"], t2["a"], 2, P), T("検査", "検査", 3, Q)]
            ev = [U(t["u"]), A(t2["a"])]
            conds = [t["conds"][0], t2["conds"][-1]]
        elif mode == "no_project":
            w = [T(t["u"], t["a"], 1, None)]
            ev = [U(t["u"]), A(t["a"])]
            conds = t["conds"]
        elif mode == "dup_spans":
            w = [T(t["u"], t["a"], 1)]
            ev = [U(t["u"]), U(t["u"] + " "), A(t["a"]), A(t["a"])]
            conds = t["conds"]
        else:
            w = [T(t["u"], t["a"], 1), T(t2["u"], t2["a"], 2)]
            ev = [U(t["u"]), A(t2["a"]), A(t["a"])]
            conds = [t["conds"][0], t2["conds"][-1]]
        pre = plant_topic(store, t, rnd.choice(["mixed", "user_only"])) if rnd.random() < 0.4 else None
        action = rnd.choice(["new", "reinforce"])
        p = prop(t["content"], conds, rnd.choice(["決定", "性向"]), action, ev, target_of(pre) if action != "new" else None)
        kw = {"injected_by_turn": inj_form(pre, len(w)), "session_by_turn": seat_form(len(w))}
        return w, p, kw, mode

    def fam_seats(store):
        t = rnd.choice(TOPICS)
        t2 = rnd.choice(TOPICS)
        mode = rnd.choice(["span_split", "cond_other", "same_seat", "none_seat", "three"])
        w = [T(t["u"], t["a"], 1), T(t2["u"], t2["a"], 2)]
        seats = ["s1", "s2"]
        ev = [U(t["u"]), A(t2["a"])]
        conds = [t["conds"][0], t2["conds"][-1]]
        if mode == "cond_other":
            ev = [U(t["u"]), A(t["a"])]
            conds = [t["conds"][0], t2["conds"][-1]]
        elif mode == "same_seat":
            seats = ["s1", "s1"]
        elif mode == "none_seat":
            seats = [None, "s2"]
        elif mode == "three":
            w = [T(t["u"], t["a"], 1), T(t2["u"], t2["a"], 2), T(t["u2"], t["a2"], 3)]
            seats = rnd.choice([["s1", "s2", "s1"], ["s1", "s2", "s3"], ["s1", "s1", "s2"], [None, None, "s1"]])
            ev = rnd.choice([[U(t["u"]), A(t["a2"]), A(t2["a"])], [U(t["u"]), U(t["u2"])], [A(t["a"]), A(t2["a"]), U(t["u2"])]])
            conds = [t["conds"][0], t["conds2"][-1]]
        pre = plant_topic(store, t, rnd.choice(["mixed", "assistant_only", "user_only"])) if rnd.random() < 0.5 else None
        action = rnd.choice(["new", "new", "reinforce", "supersede"])
        p = prop(t["content"], conds, rnd.choice(["決定", "性向"]), action, ev, target_of(pre) if action != "new" else None)
        kw = {"injected_by_turn": inj_form(pre, len(w)), "session_by_turn": seats if rnd.random() < 0.9 else [1, "s2", "s3"][:len(w)]}
        if rnd.random() < 0.1:
            kw["replacement_for"] = pre if pre is not None else 5
        return w, p, kw, mode

    def fam_repoint(store):
        t = rnd.choice(TOPICS)
        t2 = rnd.choice(TOPICS)
        shared = t["u"]
        w = [T(shared, t["a"], 1), T(shared + " " + t2["u"], t2["a"], 2)]
        seats = rnd.choice([["s1", "s2"], ["s1", "s2"], ["s2", "s1"], ["s1", "s2", ][:2]])
        ev = rnd.choice([[U(shared), U(t2["u"])], [U(shared), U(t2["u"]), A(t2["a"])], [U(t2["u"]), U(shared)]])
        conds = rnd.choice([[t["conds"][0], t2["conds"][-1]], [t2["conds"][-1]], t["conds"]])
        pre = plant_topic(store, t2, rnd.choice(["mixed", "user_only"])) if rnd.random() < 0.3 else None
        action = rnd.choice(["new", "new", "reinforce"])
        p = prop(t2["content"], conds, rnd.choice(["決定", "性向"]), action, ev, target_of(pre) if action != "new" else None)
        kw = {"injected_by_turn": inj_form(pre, 2), "session_by_turn": seats}
        return w, p, kw, "repoint"

    def fam_exc(store):
        t = rnd.choice(TOPICS)
        mode = rnd.choice(["turns_none", "turns_str", "turns_int", "turns_empty", "turns_none_elem", "proposal_none", "proposal_list",
                           "evidence_str", "evidence_bad_elem", "conds_str", "inj_bad", "seats_bad"])
        w = [T(t["u"], t["a"], 1)]
        p = prop(t["content"], t["conds"], "決定", "new", [U(t["u"]), A(t["a"])])
        kw = {}
        if mode == "turns_none":
            w = None
        elif mode == "turns_str":
            w = "窓ではない文字列"
        elif mode == "turns_int":
            w = 5
        elif mode == "turns_empty":
            w = []
        elif mode == "turns_none_elem":
            w = [None]
        elif mode == "proposal_none":
            p = None
        elif mode == "proposal_list":
            p = ["提案", "ではない"]
        elif mode == "evidence_str":
            p["evidence"] = "span の列ではない"
        elif mode == "evidence_bad_elem":
            p["evidence"] = [None, 3, {"source": "user"}, {"span": t["u"]}, U(t["u"])]
        elif mode == "conds_str":
            p["conditions"] = t["conds"][0]
        elif mode == "inj_bad":
            kw["injected_by_turn"] = rnd.choice([[1, 2], "x", {0: 5}, {"a": {1}}])
        elif mode == "seats_bad":
            kw["session_by_turn"] = rnd.choice([5, "ss", [1, 2, 3], [["s"]]])
        return w, p, kw, mode

    def fam_withdrawn(store):
        t = rnd.choice(TOPICS)
        kind = rnd.choice(["決定", "性向"])
        sid = plant_topic(store, t, rnd.choice(["mixed", "assistant_only", "user_only"]), kind)
        if sid is not None:
            store.withdraw(sid, {"by": "検査", "at": "2026-12-20T00:00:00", "reason": "誤り", "ledger_ids": [], "spans": [],
                                 "life": 1, "replaced_by": None})
        live = plant_topic(store, dict(t, content=t["content"] + "別", conds=t["conds"] + ["別縁"]), "mixed", kind, i=3) if rnd.random() < 0.4 else None
        store.begin_new_life()
        mode = rnd.choice(["user_asst", "user_only", "assistant_only"])
        ev = []
        if mode != "assistant_only":
            ev.append(U(t["u"]))
        if mode != "user_only":
            ev.append(A(t["a"]))
        action = rnd.choice(["new", "new", "reinforce", "supersede"])
        p = prop(rnd.choice([t["content"], t["content"] + "。"]), rnd.choice([t["conds"], t["conds"][:1]]), rnd.choice([kind, kind, "決定"]), action, ev,
                 target_of(sid, live) if action != "new" else None)
        w = [T(t["u"] if mode != "assistant_only" else "検査", t["a"], 5)]
        kw = {"injected_by_turn": inj_form(sid, 1, live)}
        if rnd.random() < 0.5:
            kw["replacement_for"] = sid if sid is not None else 5
        return w, p, kw, mode

    def fam_twin(store):
        t = rnd.choice(TOPICS)
        kind = rnd.choice(["決定", "性向"])
        mode = rnd.choice(["twin", "settled", "horizontal", "twin_value"])
        h = plant_topic(store, t, "assistant_only", kind, i=1)
        e = plant_topic(store, t, "user_only" if mode != "twin_value" else "mixed", kind, i=2)
        if mode == "horizontal":
            e2 = plant_topic(store, dict(t, content=t["content"] + "2"), "user_only", kind, i=3)
        store.begin_new_life()
        if mode == "settled":
            ev = [A(t["a"])]
            w = [T("検査", t["a"], 5)]
            tgt = rnd.choice([h, e, None])
            p = prop(t["content"], t["conds"], kind, rnd.choice(["new", "new", "reinforce"]) if tgt is not None else "new", ev, tgt)
        elif mode == "horizontal":
            ev = [U(t["u2"]), A(t["a2"])]
            w = [T(t["u2"], t["a2"], 5)]
            p = prop(t["content2"], t["conds2"] + [t["conds"][0]], kind, "supersede", ev, rnd.choice([h, e]))
        else:
            ev = [A(t["a"])] if rnd.random() < 0.7 else [U(t["u"]), A(t["a"])]
            w = [T(t["u"] if len(ev) == 2 else "検査", t["a"], 5)]
            act = rnd.choice(["new", "reinforce", "supersede"])
            p = prop(rnd.choice([t["content"], t["content2"]]), t["conds"], kind, act, ev, rnd.choice([h, e, None]) if act != "new" else None)
        kw = {"injected_by_turn": inj_form(h, 1, e), "session_by_turn": seat_form(1)}
        return w, p, kw, mode

    def fam_valueconf(store):
        sc = rnd.choice(EXS[0:1] + [dict(before="保存期間を決めたい", rec="**推奨: 案2（保存期間30日）**", content="保存期間は30日を採用。", conds=["保存期間", "30日"])])
        sid = plant_approval(store, sc)
        store.begin_new_life()
        a60 = "検査用のログの保存期間を60日にします。"
        u, asst, conds = rnd.choice([
            ("検査用のログの保存期間を60日にして。", a60, ["検査用のログ", "保存期間", "60日"]),
            ("検査用のログの保存期間は30日ではなく60日にして。", a60, ["検査用のログ", "保存期間", "30日", "60日"]),
            ("検査用のログの保存期間は30日のまま延長の上限を60日にして。", a60, ["検査用のログ", "保存期間", "30日", "60日"]),
            ("そのままで", a60, ["検査用のログ", "60日"]),
            ("検査用のログの保存期間は30日のままにします。", None, ["検査用のログ", "保存期間", "30日"]),
        ])
        ev = [U(u)] + ([A(asst)] if asst else [])
        action = rnd.choice(["new", "reinforce", "supersede"])
        p = prop(rnd.choice(["検査用ログの保存期間を60日に変更。", "検査用ログの保存期間は30日のまま。"]), conds, "決定", action, ev,
                 target_of(sid) if action != "new" else None)
        w = [T(u, asst or "了解", 5)]
        kw = {"injected_by_turn": inj_form(sid, 1)}
        return w, p, kw, action

    FAMS = [
        ("approval", 14, fam_approval), ("simple", 10, fam_simple), ("supersede", 12, fam_supersede),
        ("partial", 8, fam_partial), ("reinforce", 10, fam_reinforce), ("resume", 8, fam_resume),
        ("place", 7, fam_place), ("quarantine", 8, fam_quarantine), ("reject", 5, fam_reject),
        ("seats", 6, fam_seats), ("withdrawn", 6, fam_withdrawn), ("twin", 9, fam_twin), ("valueconf", 5, fam_valueconf),
        ("repoint", 4, fam_repoint), ("exc", 2, fam_exc),
    ]
    names = [f[0] for f in FAMS]
    weights = [f[1] for f in FAMS]

    for i in range(n):
        fam_name, _, fn = rnd.choices(FAMS, weights=weights)[0]
        store = alaya.AlayaStore()   # in-memory (DB に結ばない。場面は commit しない)
        store.begin_new_life()
        try:
            w, p, kw, var = fn(store)
        except Exception as e:   # 道具の誤りは隠さず返す
            yield i, fam_name, None, store, ("setup_exc", [type(e).__name__, str(e)])
            continue
        try:
            outcome = ("value", imprint_call(store, w, p, kw))
        except Exception as e:
            outcome = ("exc", [type(e).__name__, str(e)])
        yield i, fam_name, var, store, outcome
