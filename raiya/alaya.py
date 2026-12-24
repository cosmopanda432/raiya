"""alaya.py -- 第八識(阿頼耶識): 種子倉庫

LLM に一切依存しない純粋ロジック。種子の発芽・熏習を管理する。
種子は削除も減衰もされない (KUN-3 恒隨轉。枯死は改修4 で撤去)。miss_streak は観測用。
永続化は sqlite (`storage.py` の backend が持つ。`AlayaStore()` は引数なしで作り、読み書きの区間は backend の `section()` が決める)。

種子スキーマ (記憶機能設計書 §3.1):
    id           連番
    content      傾向・記憶の一文。LLM の要約。強化は相手を書き換えない。書き換わるのは
                 supersede のときだけで、旧値は history に残る (改修4 §5)
    strength     熏習強度 (植えた熏習で接地した往復の数。強化は新しい種子になり、組の強さは読むときに足す。ただし supersede で値が替わるときは
                 今回の接地分から数え直す (旧い強度は history の superseded の項の `strength`)。
                 同じ記 (`_same_claim`) の supersede は変えない。各 span は
                 sansho.classify_span_in_window が返す 1 往復に帰属する -- 同じ span が
                 窓内の複数の往復に現れても 1 往復ぶんにしかならない。同じ往復から何本
                 span を引いても +1。1 往復の提案は常に +1)
    conditions   縁 = 発芽条件の話題語リスト (往復本文に実在が確認された語のみ)
    polarity     善 / 不善 / 無記 (改修5 で reinforce の条件からは外れた。表示用に残す)
    kind         決定 / 回避策 / 所在 / 再開点 / 性向 (改修5 §3)。提案が自己申告するが、形の
                 検査 (`_resolve_kind`・§4.3) で読み替え/却下される。欄の無い提案は 性向
    project      種子が属する project (改修5 §4.2)。接地した往復の project 集合が 1 種類なら
                 それ、全て None なら None (全域)、2 種類以上なら却下 (project 跨ぎ)
    superseded_by 横断 supersede (改修5 §5.2) で隠された種子が指す新しい種子の id。None が通常。
                 立っても削除も減衰もしない: 注入索引・発芽・併合候補・target から外れるだけ
                 表の欄 `horizontal_supersede` が偽の kind (試行) には立たない
    withdrawn    人間が取り下げた記録 {by, at, reason, ledger_ids, spans, life, replaced_by}。None が通常。
                 キーが無い旧種子は None と読む (移行なし)。立つと発芽・索引・併合・target から外れるだけ
                 (削除も減衰もしない)。history に reason="withdrawn" (record 全体を埋め込む) / "restored"
    sansho       圓成實 / 依他起 のいずれか。熏習時に sansho.py が決定論で確定する。併合/
                 reinforce では不変 (依他起は圓成實を強化しない=昇格は無い。越境禁止は典拠なしの運用規則)。
                 supersede で content ごと置換されるときだけ提案のクラスに従う (圓成實は
                 何でも置換でき、依他起は依他起しか置換できない=越境禁止。ただし 再開点 だけは
                 例外で、クラスを問わず既存を置換する=改修5 §12.2 改訂・WM-3)。遍計所執は
                 seeds に構造的に入らず quarantine へ
    evidences    [{life, source: "user"|"assistant", span, ledger_id}] の追記専用リスト。
                 source は三性判定から導出する (提案の自称は読まない=EXE-15)。ledger_id が
                 None (台帳に無い往復) のときだけ turn スナップショットを併せ持つ
    history      [{life, content, conditions, sansho, polarity, reason}] の追記専用リスト。
                 supersede で置換される直前の旧値を積む (改修4 §5)。reason="superseded" の項は
                 任意キー `strength` = 置き換える直前の強度を持つ (無い項は「記録なし」と読む)。
                 値が替わる superseded の項はさらに任意キー `evidences_before` = その時点の evidences の件数
                 (閾値 §8 の世代の境。無い項は「記録なし」= 全 evidences を読む)
    planted_at   植えられた生 (life) 番号
    last_fired   最後に発芽した生番号 (未発芽なら None)
    fire_count   発芽回数
    miss_streak  連続不発芽の生の数 (観測用。枯死判定には使わない)

quarantine (遍計所執=非接地の観測用倉庫。germinate の対象外。§3.4):
    id / content / conditions / polarity / sansho(常に"遍計所執") / life / reason

imprint_log (熏習の決定を1提案=1行で記帳する追記専用ログ。§3.3 手順5・KUN-1 剎那滅):
    {life, turn, proposal, decision, reason, seed_id}
    seed_id は決定が書き込んだ種子 (reject / 遍計所執 は None。inspect spec §2.2 より前の行には無い)
    turn 欄は熏習した窓の形で 3 通り (plain Turn 1 件=従来のスナップショット / 全て台帳の
    往復={"ledger_ids": [...]} / それ以外={"turns": [スナップショット...]})

imprint_log は seeds・quarantine と同じ sqlite の `imprint_log` 表に追記する (`storage.py` の backend が持つ。JSON ファイルへの別ファイル分離は
sqlite への移行 (#38) で無くなった)。`AlayaStore()` は引数なしで作る (パスは取らない)。
"""
import bisect
import collections
import copy
import functools
import itertools
import operator
import os
import re
import typing
import unicodedata

from . import markers, sansho

# --- 定数 (ここを変更すれば挙動を調整できる) ---
# 発芽閾値 (改修4 §5): ユーザーが逐語そう言った圓成實は 1 件でも発芽する。アシスタント
# 発話にのみ接地した依他起 (推定) は 2 件の裏付けを待つ (遅延発火)。未分類は安全側の 2。
GERMINATION_THRESHOLD_BY_CLASS = {"圓成實": 1, "依他起": 2}
GERMINATION_THRESHOLD_UNCLASSIFIED = 2
GERMINATION_MAX = 5         # 1 往復で発芽させる種子の最大数
INDEX_MAX = 30              # 想起時に注入する性向索引の上限件数 (改修4 §6)
# 索引注入の allowlist。依他起を常時載せる自己強化ループを閉じる。統合の索引は別 consumer。
INJECTION_INDEX_CLASSES = ("圓成實",)
QUARANTINE_MAX = 10         # quarantine(遍計所執の観測用倉庫)の保持上限 (記憶機能設計書§3.4
                             # 「上限付き」)。超過時は古い順に落とす。総件数は
                             # next_quarantine_id-1 が append-only な連番のため常に導出可能
                             # (evict しても id は巻き戻らない=audit 用の別カウンタは不要)。
VALID_POLARITIES = ("善", "不善", "無記")
# --- 改修5 (プロジェクト記憶): kind・形の検査・索引の上限 ---
DEFAULT_KIND = "性向"            # kind 欄の無い提案 (MCP memory_imprint / CLI propose) の扱い
DISPOSITION_GERMINATION_CONDITIONS = 2   # 性向の発芽に要る縁の一致語数 (§6.2。弱い種子は条件を厳しく)


class KindSpec(typing.NamedTuple):
    """種子の種類 (kind) 1 つ分の性質。欄に既定値は置かない (書き忘れは import で TypeError)。
    spec 2026-12-14-seed-kind-registry-design §5.1。"""
    name: str                                    # kind の名 (種子・提案の "kind" の値)
    guide: typing.Optional[str]                  # 人の窓の指示文 (engine.KIND_GUIDE) の 1 項の本文。None = LLM に出さない
    index_limit: int                             # 注入索引の上限 (INDEX_KIND_LIMITS)
    index_classes: typing.Tuple[str, ...]        # 注入索引に載せるクラス (INJECTION_INDEX_CLASSES_BY_KIND)
    germination_conditions: int                  # 発芽に要る縁の一致語数 (_needed_conditions)
    user_form: bool                              # user の span が形を担えば閾値を 1 に下げ、越境 E を許す
    user_span_form: bool                         # 圓成實 の形を form_in_user_spans_for_kind で見る (L)・EC2' の対象
    settled_match: bool                          # SC' の対象
    echo_new_guard: bool                         # R'-new の対象
    similarity_merge: bool                       # 類似の門の候補に生きた種子も入れるか (併合はしない。真なら、近い生きた種子が取り下げ中の種子を隠す)
    horizontal_supersede: bool                   # 横断 supersede で縁を共有する他の種子を隠すか (偽なら名指した種子だけが替わる)
    form_rule: typing.Optional[typing.Callable]  # 種類だけの門の関数 (grounded_spans, window) -> Optional[str]。None = 無し
    windows: typing.FrozenSet[str]               # 植えてよい窓 (WINDOW_HUMAN = 人との往復・WINDOW_OBSERVED = 観測の往復)


def _trial_form_note(grounded_spans, window):
    """試行 の形 (設計書 2026-12-14-seed-kind-registry-design §8.4 の 3)。行い → 結果 の対 (`_observed_pair`) が無ければ 性向 への注記。
    窓の検査は表の `windows` が先に済ませる (この関数は窓を読まない)。"""
    if _observed_pair(grounded_spans):
        return None
    return TRIAL_NEEDS_PAIR


# 記憶の単位 (spec §3.2)。並びは索引の並び順にもなる (kind → クラス → 強度降順)。
# 可熏性: 新しい kind はこの表への 1 行で足せる (種類は宣言でだけ足す。実行のときに作らせない)。
KINDS = (
    KindSpec(
        name="決定",
        guide=(
            "採用したもの (片側だけの決定も 決定)。content には採用側を書き、却下側はユーザーが述べたときだけ"
            "添える (例:「A を採用」「A を採用 (B は却下: 理由)」)。ユーザーが言っていない却下側を作文しない。"
            "却下側を述べた発話があれば evidence の span に逐語で含める。"
            "ユーザーが短い承認 (「GO」「推奨でGO」など) でアシスタントの推奨を採ったときは、推奨を述べたアシスタントの発言と承認のユーザー発言を、"
            "別々の span として evidence に逐語で含める。"
            "このとき conditions(縁) には、採った案の名か値 (推奨の発言に逐語で現れる語) を 1 つ以上入れ、content には何についての決定か (題) も書く。"
            "ユーザーが既存の 決定 の値を替えると言ったときは、conditions(縁) に新しい値 (ユーザー発言に逐語で現れる語) を入れ、"
            "題の語も 1 つ以上残し、content には題と新しい値を書く。"
        ),
        index_limit=10, index_classes=("圓成實", "依他起"), germination_conditions=1,
        user_form=True, user_span_form=False, settled_match=True, echo_new_guard=True,
        similarity_merge=True, horizontal_supersede=True, form_rule=None,
        windows=frozenset({"human", "observed"}),
    ),
    KindSpec(
        name="回避策",
        guide=(
            "ハマった症状 → 原因 → 回避 (原因を必ず書く)。ユーザーが訂正した発話と、"
            "それより前の対象の行為を述べた発話を、別々の span として evidence に逐語で含める"
            "(無ければ 性向 として扱われる)。ユーザー自身が原因と回避を述べた発話は、その 1 本を span に含めてよい。"
        ),
        index_limit=10, index_classes=("圓成實", "依他起"), germination_conditions=1,
        user_form=True, user_span_form=False, settled_match=True, echo_new_guard=True,
        similarity_merge=True, horizontal_supersede=True, form_rule=None,
        windows=frozenset({"human", "observed"}),
    ),
    KindSpec(
        name="所在", guide="何がどこにあるか (リポジトリの外にある・探しにくいもの)。",
        index_limit=10, index_classes=("圓成實", "依他起"), germination_conditions=1,
        user_form=False, user_span_form=True, settled_match=False, echo_new_guard=False,
        similarity_merge=True, horizontal_supersede=True, form_rule=None,
        windows=frozenset({"human", "observed"}),
    ),
    KindSpec(
        name="再開点", guide="中断時点と次の一手。",
        index_limit=0, index_classes=("圓成實", "依他起"), germination_conditions=1,
        user_form=False, user_span_form=False, settled_match=False, echo_new_guard=False,
        similarity_merge=True, horizontal_supersede=True, form_rule=None,
        windows=frozenset({"human"}),
    ),
    KindSpec(
        name="性向", guide="持続する好み・方針。",
        index_limit=0, index_classes=INJECTION_INDEX_CLASSES,
        germination_conditions=DISPOSITION_GERMINATION_CONDITIONS,
        user_form=False, user_span_form=True, settled_match=True, echo_new_guard=False,
        similarity_merge=True, horizontal_supersede=True, form_rule=None,
        windows=frozenset({"human", "observed"}),
    ),
    KindSpec(
        name="試行", guide=None,
        index_limit=10, index_classes=("圓成實", "依他起"), germination_conditions=1,
        user_form=False, user_span_form=False, settled_match=False, echo_new_guard=False,
        similarity_merge=False, horizontal_supersede=False, form_rule=_trial_form_note,
        windows=frozenset({"observed"}),
    ),
)


def kind_spec(name):
    """`KINDS` を前から探す。無ければ None (name が str でなくても None)。呼ぶたびに `KINDS` を読む。"""
    for spec in KINDS:
        if spec.name == name:
            return spec
    return None


# 窓の名 (`KindSpec.windows` の要素) と、その窓を理由の文で言う名 (組の組。dict にしない)。
WINDOW_HUMAN = "human"
WINDOW_OBSERVED = "observed"
WINDOW_NAMES = ((WINDOW_HUMAN, "人との往復"), (WINDOW_OBSERVED, "観測の往復"))
KIND_WINDOW_REFUSED = "kind {} は{}の窓では植えない"

# 表から導く眺め (名前は今までどおり)。所属の集合は tuple (list など hash できない値でも `in` が False を返す)。
VALID_KINDS = tuple(k.name for k in KINDS)
GUIDED_KINDS = tuple(k.name for k in KINDS if k.guide is not None)   # 人の窓の指示文・スキーマの enum に出す kind
USER_FORM_KINDS = tuple(k.name for k in KINDS if k.user_form)
USER_SPAN_FORM_KINDS = tuple(k.name for k in KINDS if k.user_span_form)
SETTLED_MATCH_KINDS = tuple(k.name for k in KINDS if k.settled_match)
ECHO_NEW_GUARD_KINDS = tuple(k.name for k in KINDS if k.echo_new_guard)
SIMILARITY_MERGE_KINDS = tuple(k.name for k in KINDS if k.similarity_merge)
HORIZONTAL_SUPERSEDE_KINDS = tuple(k.name for k in KINDS if k.horizontal_supersede)
HUMAN_KINDS = tuple(k.name for k in KINDS if WINDOW_HUMAN in k.windows)   # 人との往復の窓で植えてよい kind (raiya-correct の --new-kind の選択肢)
# 形の検査 (spec §4.3): 価値の判定も LLM に任せず、決定論の文字列検査で切る。
# 決定 の形 (却下側の印 or 断定の形) の検査は `_resolve_kind`。却下側の印は「必須」ではなく (i) の一方
# (旧「両側必須」§11.6 は 2026-10-30-decision-without-rejection §7 U で改訂)。全言語の和集合 (marker-table spec)
DECISION_REJECT_MARKERS = markers.union("decision_reject")
WORKAROUND_CAUSE_MARKERS = markers.union("workaround_cause")   # 回避策 は原因が要る
PREFERENCE_SUFFIXES = markers.union("preference_suffix")   # 好みの形 (付録 A)
USER_CORRECTION_MARKERS = markers.union("user_correction")   # 回避策 の入口: ユーザーの逐語の訂正
WORKAROUND_AVOID_MARKERS = markers.union("workaround_avoid")   # 回避策 の自述の入口: 回避の言い切り (W1・#134)
SELF_STATED_CAUSE_MARKERS = markers.union("self_stated_cause")   # 自述の入口の原因の印 (「原因」だけ・W1 案 B)
HEARSAY_MARKERS = markers.union("hearsay")   # 再開点 の伝聞の言 (RH2・#129)
CONJECTURE_MARKERS = markers.union("conjecture")   # 決定 の描画で「決定(推量)」にする推量の印 (文末一致・描画のみ・#121 A')
DECISION_ASSERT_MARKERS = markers.union("decision_assert")   # 性向 の申告を 決定 へ上げる断定の印 (文末一致・#117)
DECISION_ASSERT_IN_SENTENCE_MARKERS = markers.union("decision_assert_in_sentence")   # 同・問いでない文の中のどこかに在れば立つ対の役 (R3b・2026-11-26)
APPROVAL_MARKERS = markers.union("approval")   # 承認の対: user の短い承認の語 (T1・spec 2026-11-27-ratified-decision-design §3.3)
APPROVAL_NEGATION_MARKERS = markers.union("approval_negation")   # 承認の語の後ろにあれば承認にしない否定の語 (T5・spec §7.2 N3)
APPROVAL_COMPANION_MARKERS = markers.union("approval_companion")   # ASCII でない承認の語と一緒のときだけ承認の文に添えられる語 (「推奨でOK」・Issue #22 R7)
APPROVAL_CONDITION_MARKERS = markers.union("approval_condition")   # 「、」で切った承認の句に在れば並べた承認と読まない条件・限定の字 (Issue #25)
HOLD_MARKERS = markers.union("hold")   # 引用に在れば題を引用の外から借りない保留の語 (題の規則・spec 2026-12-16-topic-rule-design §7.5 の 1)
APPROVAL_TURN_MAX_CHARS = 25   # 短い承認の往復の字数の上限 (工学の定数・測定書 §2.2。原典は決めない)
CONJECTURE_IN_SENTENCE_MARKERS = markers.union("conjecture_in_sentence")   # 推量の印の文中一致の対の役 (R3b・描画のみ)
# 注入索引の kind 別上限 (spec §6.3)。人の窓の種類 (GUIDED_KINDS) の上限の和が 30 = INDEX_MAX、観測の窓だけの
# 種類 (試行) は並びの末尾で残りの枠を使う。再開点は索引に入れずセッション先頭で
# 1 件だけ出す (`resume_point`)。性向は既定で注入しない (§7・§11.2)。
INDEX_KIND_LIMITS = {k.name: k.index_limit for k in KINDS}
# 注入索引に載せるクラス (kind 別・§12.5): 決定系はアシスタントが文にすることが多く依他起に
# なるので載せる (「(推定)」は user の span を持たない種子だけ)。性向は従来どおり圓成實のみ (改修4 で塞いだ自己強化ループは
# 性向で起きた)。
INJECTION_INDEX_CLASSES_BY_KIND = {k.name: k.index_classes for k in KINDS}
# 落選理由 (観測 `raiya-inspect explain` 用・inspect spec §1.4)。判定は `_germination_verdicts` /
# `_index_verdicts` の 1 か所だけで行い、ここはその理由の表示文字列。
GERMINATION_REASON_SUPERSEDED = "superseded"
GERMINATION_REASON_WITHDRAWN = "取り下げ中"
GERMINATION_REASON_PROJECT = "project 違い"
GERMINATION_REASON_STRENGTH = "強度不足"
GERMINATION_REASON_RESUME = "再開点は発芽しない"
GERMINATION_REASON_UNKNOWN_KIND = "未知の kind"
GERMINATION_REASON_DISPOSITION = "性向は既定で除外"
GERMINATION_REASON_CONDITIONS = "縁の一致が足りない ({}/{})"
GERMINATION_REASON_TWIN = "圓成實の双子 #{} がある"
GERMINATION_REASON_DORMANT = "休眠 (所在の path がこの機械に無い: {})"
GERMINATION_REASON_MAX = "発芽の上限で落ちた"
INDEX_REASON_SUPERSEDED = "superseded"
INDEX_REASON_WITHDRAWN = "取り下げ中"
INDEX_REASON_PROJECT = "project 違い"
INDEX_REASON_KIND_ZERO = "kind の上限 0"
INDEX_REASON_UNKNOWN_KIND = "未知の kind"
INDEX_REASON_CLASS = "class が注入不可"
INDEX_REASON_TWIN = "圓成實の双子 #{} がある"
INDEX_REASON_DORMANT = "休眠 (所在の path がこの機械に無い: {})"
INDEX_REASON_MAX = "索引の上限で落ちた"
# 層化 (layered-memory plan §2.3): 同心円の外側は内側を繰り返さない・群は代表 1 件に畳む。
INDEX_REASON_FIRED = "発芽した (① に出る)"
INDEX_REASON_GLOBAL_GROUP = "全域の群「{}」は件数だけ (④)"
INDEX_REASON_GROUP_FIRED = "群「{}」は発芽した #{} の ② に出る"
INDEX_REASON_GROUP_MEMBER = "群「{}」の成員 (代表 #{})"
HORIZONTAL_SUPERSEDE_SHARED_CONDITIONS = 2  # 横断 supersede に要る縁の共有語数 (§11.4 / §12.1)
# 併合・明示 reinforce に要る縁の共有語数の上限 (#104 再試験 x9_3s の裁定 2026-10-30)。実際の要求数は
# min(これ, 小さい側の縁の数)。双子照合 (#78) / 横断 supersede と同じ 2 語基準。ストップワード表は持たない。
MERGE_SHARED_CONDITIONS = HORIZONTAL_SUPERSEDE_SHARED_CONDITIONS
VALID_ACTIONS = ("new", "reinforce", "supersede")  # 提案の action (改修4 §5)
# 併合(同趣旨)判定の類似度閾値 (記憶機能設計書 §3.5・裁定枠d: 初期値0.5。波2の fixture で
# 較正済み。以後は定数として凍結し、判断で動かさない)。
MERGE_SIMILARITY_THRESHOLD = 0.5
ECHO_QUOTE_COVERAGE = 0.5  # 利用者の言の無い復唱: 答えの引用が相手の本文の字をこの割合以上含めば記録のみ (一つの言から一つの種 §3)
_D_NOTE = "user の逐語を持つ種子 #{} に assistant だけの提案が一致: 記録のみ、強度は変えない"
_EC2_NOTE = "EC2': user の span が無いか (疑の文を除いた残りが) 形を担わず、assistant の span は注入済み #{} の復唱 (縁共有) のため記録のみ、強度は変えない"
_EC2_TARGET_NOTE = "EC2': user の span が無いか (疑の文を除いた残りが) 形を担わず、assistant の span は注入済みの target_id #{} の復唱 (縁共有 1 語) のため記録のみ、強度は変えない"
_SC_NOTE = "圓成實 の種子 #{} と同じ内容の 依他起 の提案: 記録のみ、別に植えない"
_R_REQ_NOTE = "R': 注入済みの種子 #{} の値の縁 ({}) は assistant の span にだけ在り、user の span は値を言っていない: 記録のみ、強度は変えない"
# 記録のみをやめて次の段へ進むときの注記 (spec 2026-12-23-one-saying-one-seed-impl §9.4)
_PASS_UNLIKE_NOTE = "似ていないので記録のみにしない (#{})"
_PASS_UNGROUPED_NOTE = "組にできないので記録のみにしない (#{})"
_R_REQ_NEW_NOTE = "R': 注入済みの種子 #{} の値の縁 ({}) を assistant の span だけが言う復唱: 記録のみ、別に植えない"
_R_NOTE = "R: 同 session で注入済みの種子 #{} を assistant だけが言い直した提案: 記録のみ、強度は変えない"
_VD_NOTE = "値の食い違い: 種子 #{} の値の縁 ({}) と提案の値の縁 ({}) が食い違うため、この種子には併合・強めをしない"


def _default_state():
    return {
        "life": 0,
        "next_id": 1,
        "seeds": [],
        "quarantine": [],
        "next_quarantine_id": 1,
    }


def _default_imprint_log_state():
    return {"imprint_log": []}


def _ledger_id(turn):
    """往復が指す台帳の行 id。台帳に無い往復なら None (alaya は ledger を import しない)。

    `LedgerTurn` の既定値 `id=0` は「まだ台帳に記録されていない」を意味する (台帳の id は
    next_id=1 始まりで 0 を配らない) ため None に倒す -- 存在し得ない行を指させず、
    スナップショットを保持する側に倒す。
    """
    return getattr(turn, "id", None) or None


def seed_kind(seed):
    """種子の kind。欄が無い・str でなければ 性向 (fail-soft の読み方。移行はしない=E8)。
    列挙の外の字は、その字を返す (新しい版が足した種類を、古い規則で 性向 と読み替えて併合・強化しないため)。"""
    kind = seed.get("kind")
    return kind if isinstance(kind, str) else DEFAULT_KIND


def has_user_span(seed):
    """種子が user 接地の span (evidence の source == "user" = 判定から導出した値) を 1 本でも持つか。
    `source` 欄の無い旧形式の evidence は user の span と数えない。注入の「(推定)」ラベルの唯一の根拠
    (spec 2026-10-30 §7 G・manas / inspect が共有)。"""
    return any(
        _is_user_span_evidence(e) for e in (seed.get("evidences") or [])
    )


def form_in_user_evidence(kind, evidences):
    """決定・回避策 の形を担う印が user の span (evidence の source == "user") にあるか。純関数。
    spec 2026-10-30-absent-response-seeding §8: 発芽閾値 (`_threshold`) と imprint の越境判定 E が共有する
    唯一の述語。決定 = 却下側の印 (DECISION_REJECT_MARKERS)、回避策 = 入口 (USER_CORRECTION_MARKERS) だけを
    見る (対の判定に要る turn_index は evidence に無い)。`source` 欄の無い旧 evidence・空の span は数えない。
    他の kind は偽。印の照合は `sansho._n` で正規化した span に当てる。発芽閾値には現行の世代
    (`current_generation_evidences`) を渡す。
    H8 (spec 2026-11-27-reject-marker-outside-doubt §8 T2): 決定 の却下の印は、span から疑の文を除いた残りに当てる
    (窓なし = span 自身を `_sentence_pieces` で切る。`doubt_judgement` と同じ切り方。recall は ledger を読まない)。
    順: ① 印が無ければ偽 (切らない)、② 疑の字が無ければ真 (切らない)、③ 切って残りに印があれば真。
    回避策 の訂正の印は span 全体のまま。"""
    if kind == "決定":
        table = DECISION_REJECT_MARKERS
    elif kind == "回避策":
        table = USER_CORRECTION_MARKERS
    else:
        return False

    def holds(span):
        n = sansho._n(span)
        if not _has_marker(n, table):
            return False
        if kind != "決定" or not _may_have_question(span):
            return True
        n, pieces = _sentence_pieces(span)
        return _has_marker(_remainder_from_offset(n, n, pieces, 0), table)

    return any(
        isinstance(e, dict) and e.get("source") == "user" and isinstance(e.get("span"), str) and bool(e.get("span"))
        and holds(e["span"])
        for e in (evidences or [])
    )


def current_generation_evidences(seed):
    """発芽閾値 §8 が読む「現行の世代」の evidences。純関数・何も書かない (spec 2026-11-28-threshold-generation-design §3.2)。
    history を後ろから見て、`reason == "superseded"` で任意キー `evidences_before` (値が替わる supersede が
    積んだ時点の evidences の件数) を持つ最初の項の件数より後を返す。キーの無い項は飛ばす。
    値が int でない・bool・負・件数より大きいときは全 evidences に倒す (前の項は探さない)。
    項が無ければ全 evidences。evidences が list/tuple でなければ []。種子の欄だけを読み、提案の自称は読まない。"""
    evidences = seed.get("evidences")
    if not isinstance(evidences, (list, tuple)):
        return []
    history = seed.get("history")
    if isinstance(history, (list, tuple)):
        for entry in reversed(history):
            if not isinstance(entry, dict) or entry.get("reason") != "superseded" or "evidences_before" not in entry:
                continue
            n = entry["evidences_before"]
            if isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= len(evidences):
                return list(evidences[n:])
            return list(evidences)
    return list(evidences)


def topic_outside_quotes(seed):
    """札「話題は引用の外から」(spec 2026-12-16-topic-rule-design §7.5 の 5、字は 2026-12-24-topic-in-same-utterance-design §3) を付ける種子か。純関数・何も書かない (読み時の派生)。
    種類が 決定 で、今の世代の引用 (`current_generation_evidences` の span。source は問わない) のどれにも、種子の縁が 1 語も無い (`sansho._n` + casefold の部分一致・
    引用は問いの部分も含む) とき真。縁が無い (空白だけを含む) 種子・今の世代に引用が 1 本も無い種子は偽 (材料が無いのを「縁が無い」と数えない)。種子の欄だけを読み、提案の自称は読まない。"""
    if not isinstance(seed, dict) or seed_kind(seed) != "決定":
        return False
    conds = _folded_conds(seed_conditions(seed))
    quotes = [
        sansho._n(e["span"]).casefold() for e in current_generation_evidences(seed)
        if isinstance(e, dict) and isinstance(e.get("span"), str) and e["span"].strip()
    ]
    if not conds or not quotes:
        return False
    return not any(c in q for q in quotes for c in conds)


# 所在 の形に使う URL (manas._place_text と共有する唯一の正規表現)。
URL_RE = re.compile(r"https?://[^\s<>\"'「」()（）、。,\]}…]+")

RESUME_HEARSAY_RECORD_ONLY = "再開点: 伝聞の言だけの提案は 再開点 を置き換えない"
RESUME_NEEDS_FORM_IN_USER_SPAN = "圓成實 の 再開点 は user の逐語に問いでない文と縁が要る"
APPROVAL_PAIR_NOTE = "決定 の形: 承認の対 (assistant の推奨 + user の短い承認)"
TOPIC_BORROWED_NOTE = "決定 の形: 題を借りた (user の引用の問いでない部分に縁が無く、引用の問いの部分・同じ発言の本文・その言が答えている本文のどれかに縁が在る)"
PROMOTION_NOTE = "性向 の申告に断定の印: 決定 として受理"
SELF_STATED_WORKAROUND_NOTE = "性向 の申告に 原因 → 回避 の形 (user の逐語): 回避策 として受理"
PLACE_NEEDS_FORM_IN_USER_SPAN = "圓成實 の 所在 は user の逐語に path か URL が要る"
DISPOSITION_NEEDS_FORM_IN_USER_SPAN = "圓成實 の 性向 は user の逐語に好みの印か縁が要る"
CONDITION_FROM_OTHER_SESSION = "縁が span と別の座 (session) の往復にしか接地していないため、別々の座の言を貼り合わせた提案は植えない"
OBSERVATION_SPAN_REQUIRED = "観測の窓: span のどれも観測の本文に逐語一致しないため却下"
OBSERVED_NO_RESUME = "kind 再開点 は観測の往復の窓では植えない"   # = KIND_WINDOW_REFUSED.format("再開点", "観測の往復") (等しさは tests/test_kind_registry.py が見る)
OBSERVED_WORKAROUND_NEEDS_PAIR = "観測の窓の 回避策 は assistant の span (行い) と観測の span (結果) の対が要る: 性向 として受理"
TRIAL_NEEDS_PAIR = "試行 は assistant の span (行い) と観測の span (結果) の対が要る: 性向 として受理"


def _is_locator_token(tok):
    """區切りの語 (spec 2026-11-08-place-form-path-only-design §7 (i')): 空白で区切った 1 語が `/` を含み、
    `/` だけでなく、`/` で分けた区画の全てが「数字だけか空」ではないもの。`tests/`・`docs/x.md`・`./a`・`and/or`・
    `tests/に置く`・`猫が好き/` は真、`release_meeting.md`・`alaya.py`・`2026/11/08`・`1/2`・`/` は偽。純関数。
    `sansho._n` は CJK 隣接の空白を詰めるので日付・分数にも日本語が貼り付く (`2026/11/08に決めた`・`比率は1/2`)。
    区画の「数字だけ」は、その区画の ASCII の字が 1 字以上あって全て数字のものとして読む (貼り付いた日本語は無視。
    ASCII の字が 1 字も無い区画 `猫が好き` は数字だけではない)。"""
    if not isinstance(tok, str) or "/" not in tok:
        return False
    return not all(seg == "" or _numeric_segment(seg) for seg in tok.split("/"))


def _numeric_segment(seg):
    ascii_part = "".join(ch for ch in seg if ord(ch) < 128)
    return ascii_part.isdigit()


def form_in_user_spans_for_kind(kind, user_spans, conditions):
    """圓成實 の 所在・性向 が「形を担う user の span」を持つか (spec 2026-10-30-question-as-evidence §7 L)。純関数。
    注意: `form_in_user_evidence` (決定・回避策 用) とは別物。あちらは evidence (source == "user") を入力にするが、
    こちらは imprint がゲート判定 (decision["spans"] の sansho == "圓成實") から選んだ user 接地の span の文字列の列
    (`user_spans`) と、提案の縁 `conditions` (decision["grounded_conditions"]) を入力にする。
    所在 = span の 1 本以上にローカル絶対 path か http(s) URL、または 區切りの語 (`_is_locator_token`、#149; 縁 1 語は形にしない)。性向 = span の 1 本以上に好みの印
    (`PREFERENCE_SUFFIXES`、および 回避策 の入口と認めた訂正の印 `USER_CORRECTION_MARKERS` = 回避策 から落ちた 性向 でも user が形を担う) か縁の 1 語以上 (`sansho._n` で正規化、casefold で大文字小文字は無視)。他の kind は真 (対象外)。"""
    user_spans = user_spans if isinstance(user_spans, (list, tuple)) else []
    conditions = conditions if isinstance(conditions, (list, tuple)) else []
    if kind not in USER_SPAN_FORM_KINDS:
        return True
    spans = [sansho._n(x) for x in user_spans if isinstance(x, str) and x]
    if kind == "所在" and any(extract_local_paths(t) or URL_RE.search(t) for t in spans):
        return True
    if kind == "所在":
        return any(_is_locator_token(w) for t in spans for w in t.split())
    if kind == "性向" and any(
        _has_marker(t, PREFERENCE_SUFFIXES) or _has_marker(t, USER_CORRECTION_MARKERS) for t in spans
    ):
        return True
    conds = [sansho._n(c).casefold() for c in conditions if isinstance(c, str)]
    conds = [c for c in conds if c.strip()]   # 空白だけの縁はどの span にも一致させない
    return any(c in t.casefold() for t in spans for c in conds)


def seed_conditions(seed):
    """種子の縁 (str のみ)。欄が list でない (null / 数 / str / dict) 場合は []、list 内の非 str は
    落とす (fail-soft の読み方。保存値は書き換えない=E8)。str を渡すと 1 文字ずつ縁になるため、
    保存された縁を読む箇所は必ずここを通す。"""
    value = seed.get("conditions")
    return [c for c in value if isinstance(c, str)] if isinstance(value, list) else []


def _seed_project(seed):
    project = seed.get("project")
    return project if isinstance(project, str) else None


def is_superseded(seed):
    return seed.get("superseded_by") is not None


def is_withdrawn(seed):
    """人間が取り下げた種子 (欄 `withdrawn` が None でない)。キーが無い旧種子は None と読む (移行なし)。"""
    return seed.get("withdrawn") is not None


def is_live(seed):
    """生きた種子 = superseded でも取り下げ中でもない。"""
    return not is_superseded(seed) and not is_withdrawn(seed)


def _group_rounds(evidences):
    """根拠の列が指す往復 (整数の `ledger_id`)。"""
    return {e["ledger_id"] for e in evidences if isinstance(e, dict) and _is_int(e.get("ledger_id"))}


def _seeds_before(seed):
    """種子の history の、値が替わった `superseded` の項が持つ境 `seeds_before` の最大 (無ければ None)。"""
    history = seed.get("history")
    if not isinstance(history, (list, tuple)):
        return None
    found = [
        e["seeds_before"] for e in history
        if isinstance(e, dict) and e.get("reason") == "superseded" and _is_int(e.get("seeds_before"))
    ]
    return max(found) if found else None


def _within_boundary(members):
    """組の置き換えの境 (`seeds_before` の最大) 以後の員と、境の持ち主 (境が無ければ全員)。代表の候補と「数える員」が共有する。"""
    bounds = [(m, _seeds_before(m)) for m in members]
    bound = max((b for _, b in bounds if b is not None), default=None)
    if bound is None:
        return members
    return [m for m, b in bounds if m["id"] >= bound or b == bound]


def _is_value_entry(entry):
    """history の項が、値の替わった置き換え (`evidences_before` を持つ `superseded`) か。"""
    return isinstance(entry, dict) and entry.get("reason") == "superseded" and "evidences_before" in entry


def _has_value_history(seed):
    history = seed.get("history")
    return isinstance(history, (list, tuple)) and any(_is_value_entry(e) for e in history)


def _is_echo_member(seed):
    """復唱の員: `same_as_echo` が真で、値の替わった置き換えの歴を持たない員 (spec 2026-12-23-one-saying-one-seed-impl §9.15)。
    後で値が替わった (歴を持つ) 種子は、印が残っていてもふつうの員。欄は書き換えない。"""
    return seed.get("same_as_echo") is True and not _has_value_history(seed)


def _history_owner(members, rep):
    """§9.12: 代表に値の替わった置き換えの歴が無いとき、歴を貸す員 (境の持ち主。`seeds_before` の無い旧い歴だけなら id の最も大きいもの)。
    取り下げ中の員は貸さない (取り下げた言を「前の言」に出さない)。無ければ None。"""
    if _has_value_history(rep):
        return None
    found = [m for m in members if m is not rep and not is_withdrawn(m) and _has_value_history(m)]
    return max(found, key=lambda m: (_seeds_before(m) or 0, m["id"]), default=None)


class _LentView(dict):
    """前の世代を借りて assistant の根拠を除いた写し。除く前の全部は属性 `lent_previous` に持つ (承認した案の要約を添えるかの判定
    `manas._previous_saying_text` だけが読む)。属性なので dict の項を読む公開の出力 (返り値・JSON) には出ない。"""


def _lent_history(owner, verbatim):
    """`owner` から写しへ貸す `(前の世代の根拠, history, 除く前の全部か None)`。`verbatim` (代表が 圓成實) なら根拠から assistant の分を除き (§9.9)、境の項の `evidences_before` を残った件数に合わせる。境の項より後の、値の替わらない置き換えの項は落とす
    (「前の言」がその `life` を境に読むと、ほかの員の今の言を拾う)。どれも写しの中だけで、行は変えない。"""
    stored = owner.get("evidences")
    stored = list(stored) if isinstance(stored, (list, tuple)) else []
    whole = stored[:len(stored) - len(current_generation_evidences(owner))]
    previous = [e for e in whole if not (verbatim and isinstance(e, dict) and e.get("source") == "assistant")]
    history = list(owner["history"])
    last = max(i for i, entry in enumerate(history) if _is_value_entry(entry))
    later = [e for e in history[last + 1:] if not (isinstance(e, dict) and e.get("reason") == "superseded")]
    entry = dict(history[last], evidences_before=len(previous))
    return previous, history[:last] + [entry] + later, whole if len(previous) < len(whole) else None


def _group_copy(members, rep):
    """組の代表の写し。`members` は id の順の、境の内の員 (`_within_boundary`。`rep` はその 1 つ)。浅い写しで、変える欄 (strength・evidences) だけ新しい物にする。
    代表が 圓成實 のとき、代表でない員の assistant の根拠は写しに入れない (利用者の言だけの記に、後ろの員のせいで「一部推定」が付かないように。
    spec 2026-12-23-one-saying-one-seed-impl §9.9。代表自身の根拠はそのまま・強さと往復の数えには影響しない)。
    数える員 = 代表と、取り下げ中・superseded でない員。
    世代の読みは `current_generation_evidences`。evidences = 代表の前の世代 → 代表でない員の今の世代 (id の順) → 代表の今の世代
    (代表の history の `evidences_before` の位置はそのまま効く)。往復の重なりも今の世代だけで見る。
    代表に値の替わった置き換えの歴が無く員に在るときは、history と前の世代の根拠をその員から借りる (§9.12・`_history_owner`。
    前の世代の根拠は強さにも閾値にも数えない = 今の世代の外)。"""
    counted = [m for m in members if m is rep or is_live(m)]
    stored = rep.get("evidences")
    stored = list(stored) if isinstance(stored, (list, tuple)) else []
    current = current_generation_evidences(rep)
    verbatim = rep.get("sansho") == "圓成實"
    strength = 0
    rounds = set()
    others = []
    for member in counted:
        if _is_echo_member(member):
            continue   # 復唱の員は強さにも根拠にも入れない (往復も「数えた」にしない)。代表の根拠は `stored` から入る (§9.15)
        own_evidences = current_generation_evidences(member)
        if member is not rep:
            others.extend(
                e for e in own_evidences if not (verbatim and isinstance(e, dict) and e.get("source") == "assistant")
            )
        own = _group_rounds(own_evidences)
        strength += max(member["strength"] - len(own & rounds), 0)
        rounds |= own
    view = dict(rep)
    view["strength"] = strength
    view["evidences"] = stored[:len(stored) - len(current)] + others + current
    history = rep.get("history")
    owner = _history_owner(members, rep)
    if owner is not None:
        previous, view["history"], whole = _lent_history(owner, verbatim)
        view["evidences"] = previous + view["evidences"]
        if whole is not None:
            view = _LentView(view)
            view.lent_previous = whole
    elif isinstance(history, (list, tuple)):
        # history は元のまま。ただし件数より大きい壊れた `evidences_before` は、根拠が増える写しでは範囲に入ってしまうので、
        # 範囲外の値 (-1) に置いて「全部が今の世代」の読みを保つ。
        view["history"] = [
            dict(entry, evidences_before=-1)
            if isinstance(entry, dict) and entry.get("reason") == "superseded"
            and _is_int(entry.get("evidences_before")) and entry["evidences_before"] > len(stored)
            else entry
            for entry in history
        ]
    return view


def _current_view(seeds):
    """`current_seeds` の本体。`(読む列, {員の id: 代表の写し}, {id(写し): 元の代表の dict})`。組が無ければ `(seeds, {}, {})`。"""
    if not any("same_as" in seed for seed in seeds):
        return seeds, {}, {}   # 速い道
    index = {}
    for i, seed in enumerate(seeds):
        if _is_int(seed.get("id")):
            index.setdefault(seed["id"], i)
    parent = list(range(len(seeds)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, seed in enumerate(seeds):
        target = seed.get("same_as")
        # 無い id・自分・整数でない値 (bool を含む) は無いものとして扱う。id が整数でない種子は組に入れない。
        if not _is_int(target) or not _is_int(seed.get("id")) or target == seed["id"] or target not in index:
            continue
        a, b = find(i), find(index[target])
        if a != b:
            parent[a] = b
    components = {}
    for i in range(len(seeds)):
        components.setdefault(find(i), []).append(i)
    copies = {}     # 代表の位置 -> 写し
    hidden = set()  # 代表でない員の位置
    rep_of = {}
    originals = {}
    for positions in components.values():
        if len(positions) < 2:
            continue
        positions = sorted(positions, key=lambda i: seeds[i]["id"])
        members = [seeds[i] for i in positions]
        eligible = _within_boundary(members)
        # 代表 = 境の内の員のうち三性の強い方、同じなら id が大きい方 (分類の無い種子は最弱)。復唱でない員が在れば復唱の員は選ばない
        # (置き換えた前の値を復唱しただけで、前の値が今の値として戻らないように。§9.15)。
        rep_seed = min([m for m in eligible if not _is_echo_member(m)] or eligible,
                       key=lambda m: (sansho.sansho_sort_key(m)[0], -m["id"]))
        rep_pos = next(i for i in positions if seeds[i] is rep_seed)
        view = _group_copy(eligible, rep_seed)
        copies[rep_pos] = view
        hidden |= {i for i in positions if i != rep_pos}
        originals[id(view)] = seeds[rep_pos]
        for member in members:
            rep_of[member["id"]] = view
    out = [copies.get(i, seed) for i, seed in enumerate(seeds) if i not in hidden]
    return out, rep_of, originals


def current_seeds(seeds):
    """`same_as` で繋がる組を代表 1 件にして返す読み (spec 2026-12-23-one-saying-one-seed-impl §2)。純関数・何も書かない。

    組でない種子は元の dict そのもの・元の並び (組が 1 つも無ければ `seeds` そのもの)。組は代表の位置に代表の写しを置き、
    ほかの員は返さない。組の状態は代表の状態 (取り下げ中・superseded の欄は写しに残る)。数える員は、置き換えの境 (`seeds_before`) の内の、
    代表と取り下げ中・superseded でない員。写しの strength は数える員の和 (同じ往復は 1 度だけ・復唱の員 `_is_echo_member` は 0 で根拠も入れない)、evidences は
    代表の前の世代 → 代表でない員の今の世代 (id の順) → 代表の今の世代 (代表が 圓成實 なら員の assistant の根拠は除く)。
    書く処理は写しに書かない。"""
    return _current_view(seeds)[0]


class WithdrawalRefused(Exception):
    """取り下げ / 復帰の拒否。メッセージは stderr 向けの日本語文。state は書き換えない。"""


def _history_entry(seed, life, reason, **extra):
    # 履歴は忠実に写す: list は複製、欄が無ければ [] (従来どおり)、壊れた非 list は
    # 深いコピーを生のまま残す (反復しない)
    stored = seed.get("conditions", [])
    stored = list(stored) if isinstance(stored, list) else copy.deepcopy(stored)
    entry = {
        "life": life,
        "content": seed.get("content", ""),
        "conditions": stored,
        "sansho": seed.get("sansho"),
        "polarity": seed.get("polarity"),
        "reason": reason,
    }
    entry.update(extra)
    return entry


def withdrawal_basis_problem(seed, ledger_ids, spans):
    """取り下げの根拠が種子の evidences に属すかの所属検査 (宣言の真偽は判定しない)。純関数。

    戻り値 `(problem | None, matched_spans)`。problem は最初の問題の日本語文。matched_spans は
    一致した台帳外 evidence の保存済み span (引数の文字列ではなく記録)。"""
    evidences = [e for e in (seed.get("evidences") or []) if isinstance(e, dict)]
    in_ledger = {e.get("ledger_id") for e in evidences if _is_int(e.get("ledger_id"))}
    off_ledger = [
        e for e in evidences
        if not _is_int(e.get("ledger_id")) and isinstance(e.get("span"), str) and e.get("span")
    ]
    if not in_ledger and not off_ledger:
        return "種子 #{} には名指せる根拠が無い".format(seed.get("id")), []
    if not ledger_ids and not spans:
        return "根拠が無い (--ledger-id か --span が要る)", []
    for lid in ledger_ids:
        if not _is_int(lid) or lid not in in_ledger:
            return "台帳 #{} は種子 #{} の根拠に無い".format(lid, seed.get("id")), []
    matched = []
    for span in spans:
        hit = None
        if isinstance(span, str):
            for e in off_ledger:
                stored = e.get("span")
                if isinstance(stored, str) and sansho._n(span) == sansho._n(stored):
                    hit = stored
                    break
        if hit is None:
            return "span は種子 #{} の台帳外の根拠に無い".format(seed.get("id")), []
        if hit not in matched:
            matched.append(hit)
    if in_ledger and not ledger_ids:
        return "種子 #{} は台帳の根拠を持つので --ledger-id が要る".format(seed.get("id")), []
    return None, matched


def _live_resume_point(seeds, project, exclude_id=None):
    """同 project の生きた 再開点 のうち id 最大の 1 件 (再開点 の特則・imprint と precheck で共有)。"""
    existing = None
    for seed in seeds:
        if exclude_id is not None and seed.get("id") == exclude_id:
            continue
        if _seed_kind(seed) == "再開点" and _seed_project(seed) == project and is_live(seed):
            if existing is None or seed["id"] > existing["id"]:
                existing = seed
    return existing


RESUME_NEW_ENJOUJITSU_ONLY = "再開点 の新規は 圓成實 のみ"


def plant_precheck(window, proposal, seeds=None, exclude_id=None):
    """提案が `imprint` で植わる (新規 / 再開点の置換) かの事前検査。純関数・何も書かない。

    `imprint` と同じ規則だけを同じ順に再利用する (新しい規則は足さない): 三性ゲート
    (`sansho.evaluate_proposal`) -> 窓の検査 (生の kind を `_kind_window_refusal` で見る・`_resolve_kind` の前)
    -> kind の形の検査 (`_resolve_kind`) -> project (`_window_project`)
    -> (`seeds` が渡されたとき) 再開点 の新規は 圓成實 のみ (#101 B)。
    `seeds` = 現在の種子の列 (読むだけ)。`exclude_id` = この呼び出しの直後に取り下げる種子 id
    (取り下げ後の状態で判定するため生きた種子から除く)。`seeds` が None なら B は検査しない (状態を見ない)。
    題の借用 (`TOPIC_BORROWED_NOTE`) も `_resolve_kind` が見る (人の置き換えの窓には `session_by_turn` が無く、`imprint` も渡さないので、両者の判定は同じ)。
    RP2b (#115) は写さない: この関数は人の置き換え (`replacement_for`) からしか呼ばれず、imprint 側が人の置き換えを除外するため
    (写すと「precheck が None ⇔ imprint が植える」が崩れる)。L も写さない。`_resolve_kind` は `allow_promotion=False` (imprint も置き換えでは昇格しない)。
    窓の検査は生の kind だけを見て、読み替えた後の kind は見ない (imprint は見る)。人の窓で許さない種類へ読み替わる行を表に足すときは、ここにも後の検査を足す。
    植わるなら None、植わらないなら理由の日本語文。窓は呼び出し側がゲート用に整えたもの。"""
    window = sansho.as_window(window)
    decision = sansho.evaluate_proposal(proposal, window)
    if decision["decision"] == "reject":
        return decision["reason"]
    if decision["decision"] == "遍計所執":
        return "遍計所執 (接地しない提案): {}".format(decision["reason"])
    refusal = _kind_window_refusal(proposal.get("kind") if isinstance(proposal, dict) else None, window)
    if refusal is not None:
        return refusal
    kind, kind_note = _resolve_kind(proposal, decision["spans"], decision["grounded_conditions"], window, allow_promotion=False)
    if kind is None:
        return kind_note
    spans = decision["spans"]
    if kind_note == APPROVAL_PAIR_NOTE:
        # imprint と同じ: 対の span 2 本を対の往復へ付け替えてから project を判定する (付け替えないと窓の最初の GO の project で判定が食い違う)
        spans = _repoint_approval_pair(spans, decision["grounded_conditions"], window)
    indexes = {s["turn_index"] for s in spans}
    status, value = _window_project(window, indexes)
    if status == "reject":
        return value
    if (
        seeds is not None
        and kind == "再開点"
        and decision["decision"] != "圓成實"
        and _live_resume_point(seeds, value, exclude_id) is None
    ):
        return RESUME_NEW_ENJOUJITSU_ONLY
    return None


def project_matches(seed, project):
    """発芽・索引の第一条件 (待眾緣・§6.2): 全域 (None) の種子は常に真。`project` が集合なら
    そのどれかに属すれば真 (統合窓は複数 project が混ざりうる・§4.2)。"""
    seed_project = _seed_project(seed)
    if seed_project is None:
        return True
    if isinstance(project, (set, frozenset, list, tuple)):
        return seed_project in project
    return seed_project == project


# 旧名 (alaya 内部と既存の呼び出し元のため残す)。他モジュールは公開名を使う。
_seed_kind = seed_kind
_is_superseded = is_superseded
_project_matches = project_matches


def _marker_fold(text):
    """印の照合のための畳み (比べるときだけ・保存も `sansho._n` も変えない。spec 2026-11-26-en-marker-table-design §4.2 R1a):
    casefold のあと、U+2018・U+2019 を `'` に替える。ほかの引用符は畳まない (§9 の 7)。"""
    return (text or "").casefold().replace("‘", "'").replace("’", "'")


def _marker_left_ok(folded, m, i):
    """R2b: 印 m (畳み済み) の最初の字が ASCII 英数字なら、位置 i の直前が ASCII 英数字でないこと。記号・非 ASCII・本文の端は境。"""
    return not (i > 0 and m and m[0] in _ASCII_WORD_CHARS and folded[i - 1] in _ASCII_WORD_CHARS)


def _has_marker(text, marker_list):
    """text に marker_list のどれかが含まれるか。両側を `_marker_fold` して比べる (比較のためだけ)。
    印の最初・最後の字が ASCII 英数字なら、その側に語の境を要する (R2b)。ja の印は端が ASCII 英数字でないので部分一致のまま。"""
    folded = _marker_fold(text)
    for marker in marker_list:
        m = _marker_fold(marker)
        i = folded.find(m)
        while i >= 0:
            j = i + len(m)
            if _marker_left_ok(folded, m, i) and not (
                m and j < len(folded) and m[-1] in _ASCII_WORD_CHARS and folded[j] in _ASCII_WORD_CHARS
            ):
                return True
            i = folded.find(m, i + 1)
    return False


def _ends_with_marker(text, marker_list):
    """text の末尾が marker_list のどれかで終わるか。`_has_marker` と同じ畳み。印の最初の字が ASCII 英数字なら左の境も要る (右は本文の端)。"""
    folded = _marker_fold(text)
    for marker in marker_list:
        m = _marker_fold(marker)
        if folded.endswith(m) and _marker_left_ok(folded, m, len(folded) - len(m)):
            return True
    return False


def _has_preference_suffix(content):
    body = (content or "").strip().rstrip("。.")
    return _ends_with_marker(body, PREFERENCE_SUFFIXES)


def _vd_texts_from_spans(spans):
    """VD (#3, spec 2026-11-28-value-conflict-merge-design §3.4): span ごとに `_sentence_pieces` を 1 回だけ呼び、
    `(said の照合形の列, user の照合形の列, 問いでない文の照合形の列)` を作る。said = 疑の文を除いた残り (window なし)、user = span 全文、
    問いでない文 = `_vd_core` の (b) が見る単位。純関数・何も書かない。"""
    said, user, units = [], [], []
    for span in spans:
        n, pieces = _sentence_pieces(span)
        said.append(_remainder_from_offset(n, n, pieces, 0).casefold())
        user.append(n.casefold())
        units.extend(n[lo:hi].casefold() for lo, hi, question in pieces if not question)
    return said, user, units


def _value_carriers(seeds):
    """T2 (#5): 値の食い違いを運ぶ向きつきの対 `{(y の id, x の id)}`。carrier(y, x) = y が 決定 で user の span を持ち、
    `_vd_core(x の縁, y の縁, y の user の span)` が非空 (y が x に対して食い違う値を言う)。生きた 決定 (id が int) だけ。
    読むときの派生・純関数で何も書かない (ledger は読まず span だけで切る)。計算の順は §3.4: 数字を含む縁を持たない種子は x にも y にもせず、
    (project, 縁の 2 語の組) が同じ種子だけを候補にし、C が空になる対は飛ばし、y の span の文切りは種子ごとに 1 度だけ。"""
    pre = {}
    owners = {}
    for seed in seeds:
        sid = seed.get("id")
        if not (is_live(seed) and _seed_kind(seed) == "決定" and _is_int(sid)):
            continue
        conds = _vd_conds(seed_conditions(seed))
        if not conds[1]:
            continue
        pre[sid] = (seed, conds)
        project = _seed_project(seed)
        for pair in itertools.combinations(sorted({c for c in seed_conditions(seed) if c}), 2):
            owners.setdefault((project, pair), set()).add(sid)
    pairs = set()
    for ids in owners.values():
        for y in ids:
            for x in ids:
                if x != y:
                    pairs.add((y, x))
    texts = {}
    carriers = set()
    for y, x in sorted(pairs):
        y_keys = pre[y][1][1]
        if all(key in pre[x][1][0] for _spelling, key, _folded in y_keys):
            continue   # C が空
        if y not in texts:
            user_spans = [
                e["span"] for e in pre[y][0].get("evidences") or []
                if has_user_span({"evidences": [e]}) and isinstance(e.get("span"), str)
            ]
            texts[y] = _vd_texts_from_spans(user_spans) if user_spans else None
        if texts[y] is not None and _vd_core(pre[x][1], pre[y][1], texts[y]):
            carriers.add((y, x))
    return carriers


def _twin_shadows(seeds, carriers_of=None):
    """依他起の双子の判定 (twin-seed-index spec §2.2/§2.3)。戻り値 `{id(H): E の seed id}`。

    H = 生きている依他起、E = 生きている圓成實で、同 kind ∧ 同 project ∧ 縁 (str・重複除去・完全一致) を
    `HORIZONTAL_SUPERSEDE_SHARED_CONDITIONS` 語以上共有するもの。H を隠す E のうち id 最小を返す。
    値を言っていない 決定 の H は、E の user の言 (疑の文を除いた残り) が H の値の事を 1 つ残すなら E に隠されない (T2 #6、SPA の述語)。
    純粋関数 (種子に何も書かない)。(kind, project) ごとの縁の転置表で数え、総当たりはしない。
    sansho 欄の無い種子は E にも H にもならない。"""
    buckets = {}
    for seed in seeds:
        if seed.get("sansho") != "圓成實" or not is_live(seed):
            continue
        table = buckets.setdefault((_seed_kind(seed), _seed_project(seed)), {})
        for cond in set(seed_conditions(seed)):
            table.setdefault(cond, []).append(seed["id"])
    shadows = {}
    if not buckets:
        return shadows
    enjoujitsu = {s["id"]: s for s in seeds if s.get("sansho") == "圓成實" and is_live(s)}   # T2 (#6): E を id から引く表

    said_cache = {}

    def said_of(e_id):
        """E の user の言 (全世代の user の span ごとの疑の文を除いた残り)。E ごとに 1 度だけ作る。ledger は読まない。"""
        if e_id not in said_cache:
            said_cache[e_id] = "\n".join(
                _non_question_remainder(e["span"]) for e in enjoujitsu[e_id].get("evidences") or [] if _is_user_span_evidence(e)
            )
        return said_cache[e_id]

    carriers = None   # T2 (#5): 値の食い違いを運ぶ H は E に隠されない。必要になったときだけ 1 度計算する
    for seed in seeds:
        if seed.get("sansho") != "依他起" or not is_live(seed):
            continue
        table = buckets.get((_seed_kind(seed), _seed_project(seed)))
        if not table:
            continue
        counts = {}
        for cond in set(seed_conditions(seed)):
            for e_id in table.get(cond, ()):
                if e_id != seed.get("id"):
                    counts[e_id] = counts.get(e_id, 0) + 1
        hits = [e_id for e_id, n in counts.items() if n >= HORIZONTAL_SUPERSEDE_SHARED_CONDITIONS]
        if hits and _seed_kind(seed) == "決定":
            if carriers is None:
                carriers = carriers_of() if carriers_of is not None else _value_carriers(seeds)
            hits = [e_id for e_id in hits if (seed.get("id"), e_id) not in carriers]
            # T2 (#6, spec 2026-11-28-partial-replace-approved-design §3.3): H が値を言っていない決定で、E の user の言が
            # H の値の事を 1 つ残す (SPA の述語) なら E は H を隠さない。読むときの派生・何も書かない。
            if hits:
                sg = _spa_groups(seed)   # H の句切りは H ごとに 1 度だけ (E の数に依らない)
                if sg is not None:
                    hits = [e_id for e_id in hits if _first_untouched_component(sg[0], said_of(e_id), by_span=sg[1]) is None]
        if hits:
            shadows[id(seed)] = min(hits)
    return shadows


def _seed_groups_by_seed(seeds, carriers_of=None):
    """群の計算本体 (layered-memory plan §1)。戻り値 `(groups, {id(seed): group_index})`。純粋関数・何も書かない。

    `is_live` の種子だけが対象。bucket = (kind, project) (全域は独立)。辺 = 相異なる縁 (str・空でない) を
    `HORIZONTAL_SUPERSEDE_SHARED_CONDITIONS` 語以上、完全一致で共有すること (casefold / `sansho._n` / 部分一致は使わない)。
    「2 語以上共有」は「同じ縁のペアを持つ」と同値なので、ペア鍵の union-find で O(Σ C(k,2)) で連結を取る。
    連結のうち畳むのは、見出し (`_index_sort_key` の先頭 = `representative`) と本文が似る員だけで、似ない員は群に入らない
    (spec 2026-12-23-one-saying-one-seed-impl §4・§9.8)。残りが 1 件だけの連結は群として返さない。"""
    # id が int でない種子 (bool 含む) は成員にしない (member_ids を None 混じりにしない)。
    live = [s for s in seeds if is_live(s) and _is_int(s.get("id"))]
    # T2 (#5): 値の食い違いを運ぶ種子 (carrier(y, x) の y) は群の計算から外す (単独で並ぶ)
    carrier_ids = {y for y, _x in (carriers_of() if carriers_of is not None else _value_carriers(live))}
    if carrier_ids:
        live = [s for s in live if s.get("id") not in carrier_ids]
    parent = list(range(len(live)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    conds_of = []
    holders = {}
    bucket_members = {}
    for i, seed in enumerate(live):
        conds = sorted({c for c in seed_conditions(seed) if c})
        conds_of.append(conds)
        bucket = (_seed_kind(seed), _seed_project(seed))
        bucket_members.setdefault(bucket, []).append(i)
        for pair in itertools.combinations(conds, 2):
            key = (bucket, pair)
            j = holders.setdefault(key, i)
            if j != i:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)

    components = {}
    for i in range(len(live)):
        components.setdefault(find(i), []).append(i)
    # 群 = (bucket, 成員の live index の列)。成員は _index_sort_key の安定ソート。
    raw = []
    for members in components.values():
        if len(members) < 2:
            continue
        members = sorted(members, key=lambda i: _index_sort_key(live[i]))
        # 本文の比較は縁で群の候補になった組だけ。見出しの n-gram は 1 度だけ作る。
        head = _content_ngrams(live[members[0]].get("content"))
        members = members[:1] + [
            i for i in members[1:]
            if _jaccard(head, _content_ngrams(live[i].get("content"))) >= MERGE_SIMILARITY_THRESHOLD
        ]
        if len(members) >= 2:
            raw.append(members)
    raw.sort(key=lambda m: (_index_sort_key(live[m[0]]), m[0]))

    # 不共の判定用: bucket ごとに、縁 -> その縁を持つ群 (size >= 2) の番号の集合
    cond_groups = {}
    for gi, members in enumerate(raw):
        seed = live[members[0]]
        bucket = (_seed_kind(seed), _seed_project(seed))
        table = cond_groups.setdefault(bucket, {})
        for i in members:
            for c in conds_of[i]:
                table.setdefault(c, set()).add(gi)

    groups = []
    by_seed = {}
    for gi, members in enumerate(raw):
        rep = live[members[0]]
        bucket = (_seed_kind(rep), _seed_project(rep))
        counts = {}
        for i in members:
            for c in conds_of[i]:
                counts[c] = counts.get(c, 0) + 1
        candidates = [c for c, n in counts.items() if n >= 2]
        table = cond_groups[bucket]
        unique = [c for c in candidates if table[c] == {gi}]
        pool = unique or candidates or list(counts)   # 似ない員を除くと、2 件以上が持つ縁が残らないことがある
        label = min(pool, key=lambda c: (-counts[c], sansho._n(c), c))
        groups.append({
            "label": label,
            "kind": bucket[0],
            "project": bucket[1],
            "member_ids": [live[i].get("id") for i in members],
            "representative": rep.get("id"),
            "size": len(members),
        })
        for i in members:
            by_seed[id(live[i])] = gi
    return groups, by_seed


def seed_groups(seeds):
    """群 (層化設計書 B1)。純関数・何も書かない。戻り値 list[dict] (群の並び = 代表の _index_sort_key → 配列順)。

    各 dict: label / kind / project / member_ids (_index_sort_key の安定ソート) / representative (= member_ids[0]) / size。
    1 件だけのものは返さない。`is_live` でない種子は成員にならない。"""
    return _seed_groups_by_seed(seeds)[0]


_PATH_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-+@%~/")
_PATH_REJECT_CHARS = frozenset("*?[]{}$\\<>\ufffc")
_DOTS_ONLY = re.compile(r"\.+\Z")
_WORD_BEFORE_SLASH_RE = re.compile("[ァ-ヺー-ヿ々㐀-䶿一-鿿\uf900-\ufaffｦ-ﾟ]")   # 漢字・カタカナ (直後の `/` は相対 path の途中)
_WORD_AFTER_PATH_RE = _WORD_BEFORE_SLASH_RE   # 同じ字で path が切れたら最後の `/` まで (テストが始まりと終わりの条件を別々に外すための別名)


def _can_start_path(text, i):
    """`text[i]` (`/` か `~`) を絶対 path の始まりとしてよい前の字か (spec 2026-12-24-path-after-kanji §7 の 1)。純関数。
    直前が path の字・`:`・拒む字・`…` (抽出は `...` に替えて読む) なら不可。`/` は直前が漢字・カタカナでも不可
    (`~/` にはこの条件を当てない)。`extract_local_paths` と `manas._find_path` が共有する。"""
    if i == 0:
        return True
    prev = text[i - 1]
    if prev in _PATH_CHARS or prev == ":" or prev == "\u2026" or prev in _PATH_REJECT_CHARS:
        return False
    return not (text[i] == "/" and _WORD_BEFORE_SLASH_RE.match(prev))


def extract_local_paths(text):
    """所在の content からローカル絶対 path を抽出する (dormancy spec §4.1)。純粋関数・stat なし・`~` 未展開。

    書かれたとおりの文字列を、出現順・重複除去の tuple で返す。URL / `host:/path` / 相対 path /
    glob・変数・`<elided …>` と接する path / 途中が省略された path は対象外 (照合不能 = 休眠させない)。

    漢字・カタカナの直後の `/` は相対 path の途中とみなして始点にしない (#32, spec 2026-12-24-path-after-kanji §3)。
    漢字・カタカナで path の字の連が切れたら、最後の `/` まで (その `/` を含む) に縮め、点の区画と区画の数の検査は
    縮めた path に当てる (#34, spec 2026-12-24-path-cut-at-kanji-design §4・§8)。照合は確かなフォルダまで。

    限界 (path-cut-at-kanji §6): フォルダが在ってファイルだけが無い path は休眠にならない。`/srv/app/raiya配下` は
    `/srv/app/`、`/srv/29_報告.md` は区画が 1 つになり拾わない。ひらがなを含むファイル名は今も途中で切れる。

    限界 (§5): `その後/data/home/x` のように漢字の直後に貼り付いた本物の絶対 path は拾わない。
    `まとめ/a/b` のようにひらがなで終わる区画の後ろは絶対 path と読む (望ましい動きではないが、
    `設定は/srv/…` と字で分けられない)。"""
    return _scan_local_paths(text)[0]


def _scan_local_paths(text):
    """`extract_local_paths` の本体。`(path の tuple, 切れた path を捨てたか)` を 1 回の走査で返す。
    2 つ目は、漢字・カタカナで切れた path が縮めた後の検査 (点の区画・区画の数) で落ちたときに真
    (spec 2026-12-24-path-cut-at-kanji-design §10)。"""
    if not isinstance(text, str):
        return (), False
    text = text.replace("\u2026", "...")
    n = len(text)
    out = []
    dropped_cut = False
    i = 0
    while i < n:
        ch = text[i]
        anchor = False
        if ch == "/":
            anchor = i + 1 < n and text[i + 1] in _PATH_CHARS and text[i + 1] != "/"
        elif ch == "~" and text.startswith("~/", i):
            anchor = i + 2 < n and text[i + 2] in _PATH_CHARS and text[i + 2] != "/"
        if not (anchor and _can_start_path(text, i)):
            i += 1
            continue
        j = i
        while j < n and text[j] in _PATH_CHARS:
            j += 1
        path = text[i:j]
        i = j
        if j < n and text[j] in _PATH_REJECT_CHARS:
            continue
        cut = j < n and _WORD_AFTER_PATH_RE.match(text[j]) is not None
        if cut:
            path = path[: path.rfind("/") + 1]  # 名の途中で切れた: 落とした字は読み直さない (i は連の終わり)
        comps = path.split("/")
        last = max((k for k, c in enumerate(comps) if c), default=None)
        if last is None:
            dropped_cut = dropped_cut or cut
            continue
        c = comps[last]
        if len(c) >= 3 and _DOTS_ONLY.match(c):
            path = path[: len("/".join(comps[:last]))]  # 原文の接頭辞に切る
        elif c.endswith(".") and not _DOTS_ONLY.match(c) and not c.endswith("..") and last == len(comps) - 1:
            path = path[:-1]  # 文末の句点 (path が `/` で終わるときは取らない)
        comps = path.split("/")
        if any(c and (_DOTS_ONLY.match(c) or c.endswith("..") or "..." in c) for c in comps):
            dropped_cut = dropped_cut or cut
            continue
        if len([c for c in comps if c]) < 2:
            dropped_cut = dropped_cut or cut
            continue
        if path not in out:
            out.append(path)
    return tuple(out), dropped_cut


def _absent_local_paths(seed):
    """休眠の判定 (dormancy spec §4.2)。所在の content に書かれたローカル絶対 path が**全部**この機械に無いとき
    照合した path の組 (書かれたとおり) を返し、それ以外は `()`。純粋 (種子に何も書かない・キャッシュなし)。
    「無い」は stat の FileNotFoundError / NotADirectoryError だけ。他の OSError・ValueError は「ある」(判定不能)。
    漢字・カタカナで切れた path を捨てた content も判定不能 (spec 2026-12-24-path-cut-at-kanji-design §10。
    捨てた 1 本が在るかもしれないので、残りだけで「全部無い」と言わない)。"""
    if _seed_kind(seed) != "所在":
        return ()
    content = seed.get("content")
    if not isinstance(content, str):
        return ()
    paths, dropped_cut = _scan_local_paths(content)
    if dropped_cut or not paths:
        return ()
    for path in paths:
        target = path
        if path.startswith("~/"):
            try:
                target = os.path.expanduser(path)
            except Exception:
                return ()
            if target.startswith("~") or not os.path.isabs(target):
                return ()
        try:
            os.stat(target)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            return ()
        return ()
    return tuple(paths)


def _span_text(item):
    """span 項目 (str か `evaluate_proposal` の span dict) の本文。それ以外は None。"""
    if isinstance(item, str):
        return item
    if isinstance(item, dict) and isinstance(item.get("span"), str):
        return item["span"]
    return None


def _has_avoid_final(remainder):
    """W1 案 B: remainder (疑の文を除いた残り) を文に切り、問いでない文のどれかの文末 (末尾の 。.!！」 空白 を外して casefold) が
    `WORKAROUND_AVOID_MARKERS` で終わるか (`_has_decision_assert_final` と同じ方式。「回避できますよね」「…ますけど」「…ますように」を通さない)。"""
    n, pieces = _sentence_pieces(remainder)
    for lo, hi, question in pieces:
        if question:
            continue
        sentence = n[lo:hi].rstrip("。.!！」 ")
        if _ends_with_marker(sentence, WORKAROUND_AVOID_MARKERS):
            return True
    return False


def _self_stated_workaround(grounded_spans, window=None):
    """W1 (#134・spec 2026-11-04-self-stated-workaround-design §5.2/§7): 利用者が自分で述べた「原因 → 回避」の形。純関数。
    span が 1 本以上あり全 span が dict で 圓成實 (str・依他起 が 1 本でもあれば偽 = §9a 裁定 B)。そのうえ 1 本の span の
    疑の文を除いた残り (`_span_remainders_fn(window)` の 1 片 = 同じ往復の同じ span の残り全体) に 原因の印 (`SELF_STATED_CAUSE_MARKERS` = 「原因」だけ) と、問いでない文の文末一致の回避の印 (`_has_avoid_final`) の両方があり、
    好みの印が無いとき真。印は 圓成實 の span (`sansho._n` 済み) にだけ当てる。content・source・kind の申告は読まない。"""
    spans = list(grounded_spans or ())
    if not spans or not all(isinstance(sp, dict) and sp.get("sansho") == "圓成實" for sp in spans):
        return False
    remainders_of = _span_remainders_fn(window)
    for sp in spans:
        for r in remainders_of(sp):
            if (_has_marker(r, SELF_STATED_CAUSE_MARKERS) and _has_avoid_final(r)
                    and not _has_marker(r, PREFERENCE_SUFFIXES)):
                return True
    return False


def _observed_pair(grounded_spans):
    """観測の窓の「行い → 結果」の対 (入口書 §5.3 の O3 の 4 条件)。純関数。回避策 と 試行 が使う。
    行い X = 判定が 依他起 で `observed` が真でない span、結果 Y = `observed` が真の span。X・Y の正規化した字が互いに含まず、
    X の往復 <= Y の往復 (どちらも int) の対があれば True。読むのはゲートの出力だけ (content・source・kind の自己申告は読まない)。"""
    acts = []
    results = []
    for item in grounded_spans:
        text = _span_text(item)
        if text is None or not isinstance(item, dict):
            continue
        entry = (sansho._n(text), item.get("turn_index"))
        if item.get("observed"):
            results.append(entry)
        elif item.get("sansho") == "依他起":
            acts.append(entry)
    for x_text, x_idx in acts:
        for y_text, y_idx in results:
            if x_text == y_text or x_text in y_text or y_text in x_text:
                continue
            if isinstance(x_idx, int) and isinstance(y_idx, int) and x_idx <= y_idx:
                return True
    return False


def _workaround_form_note(span_results, window=None):
    """回避策 の形 (入口 = ユーザーの逐語の訂正・対 = 行為 X → 結果 Y)。純関数。
    spec 2026-10-29-workaround-entry-and-pair-design §1・§2。満たせば None、満たさなければ 性向 への注記。
    印は 圓成實 と判定された span (`sansho._n` 済み) にだけ当てる。content・evidence の source 欄・kind の
    自己申告は読まない。span の判定 (`sansho` 欄) が無い項目 (str) は 圓成實 と見なさない。
    #134 W1: 入口は「訂正の入口 (対つき) **または** 自述の形 (`_self_stated_workaround`・`window` = ゲートの窓)」。自述の形を満たせば None。
    O3 (設計書 2026-12-14-loop-seed-entry-design §5.3): 観測の窓 (`_is_observed_window`) では、入口は対だけ (自述の形・訂正の入口は見ない)。
    行い X = 判定が 依他起 で `observed` が真でない span、結果 Y = `observed` が真の span。X・Y の正規化した字が互いに含まず、
    X の往復 <= Y の往復 (どちらも int) の対があれば None、無ければ `OBSERVED_WORKAROUND_NEEDS_PAIR`。読むのはゲートの出力だけ。"""
    if window is not None and _is_observed_window(window):
        if _observed_pair(span_results):
            return None
        return OBSERVED_WORKAROUND_NEEDS_PAIR
    if _self_stated_workaround(span_results, window):
        return None
    items = []   # (正規化した span, 判定, turn_index) 重複は畳む
    seen = set()
    for item in span_results:
        text = _span_text(item)
        if text is None or not isinstance(item, dict):
            continue
        norm = sansho._n(text)
        key = (norm, item.get("sansho"), item.get("turn_index"))
        if key in seen:
            continue
        seen.add(key)
        items.append(key)
    corrections = [
        it for it in items if it[1] == "圓成實" and _has_marker(it[0], USER_CORRECTION_MARKERS)
    ]
    if not corrections:
        return "回避策 にユーザーの訂正の印が無いため 性向 として受理"
    for y_text, _y_cls, y_idx in corrections:
        for x_text, x_cls, x_idx in items:
            if x_text == y_text or x_text in y_text or y_text in x_text:
                continue
            if not isinstance(x_idx, int) or not isinstance(y_idx, int):
                continue
            if x_cls == "圓成實" and x_idx <= y_idx:
                return None
            if x_cls == "依他起" and x_idx < y_idx:
                return None
    return "回避策 が 行為 → 結果 の対 (別の span 2 本) を持たないため 性向 として受理"


# 疑の文 (spec 2026-10-30-decision-without-rejection §7「疑の文の除外」): user の本文を文に分ける規則。
# NFKC の後 (！→!・．→.・｡→。) の文字で書く (全角の ？ だけは NFKC の前に別の字へ置き換える)。語表ではなく句読点の形だけ。
_SENTENCE_LINE_BREAKS = "\n\r\v\f\x85\u2028\u2029"
_FULLWIDTH_QUESTION = "\ufdd0"   # 全角の ？ (U+FF1F) の NFKC 前の置き場 (非文字。NFKC は動かさない)
_SENTENCE_END_RUN = "。.!?" + _FULLWIDTH_QUESTION   # 終端の連なり (「?!」「…?」) に含める字
_SENTENCE_CLOSERS = "」』）)]】〕〉》}\"'\u201d\u2019\u203a\u00bb"   # 終端の後ろの閉じ括弧・引用符 (「…か？」」)
_MID_TOKEN_FOLLOWERS = "=&_-/"   # 半角「?」の左が空白でない ASCII で、直後がこれ (または ASCII 英数字、または英数字が続く「.」) なら語の途中の「?」


_FULLWIDTH_TABLE = {0xFF1F: _FULLWIDTH_QUESTION}
# `text.translate(_FULLWIDTH_TABLE)` に NFKC をかけたとき `?` か `_FULLWIDTH_QUESTION` を生む字の全部 (Unicode の全符号位置で確かめた 8 字。
# 札の判定の近道だけが読む。tests/test_recall_long_input_cost.py が全符号位置と突き合わせる)。
_QUESTION_SOURCE_CHARS = frozenset("?\u2047\u2048\u2049\ufdd0\ufe16\ufe56\uff1f")


def _may_have_question(text):
    """`text` が疑の文を持ちうるか (純粋)。`_QUESTION_SOURCE_CHARS` の字を 1 つも含まなければ `_sentence_pieces` に疑の文は無い。"""
    return not _QUESTION_SOURCE_CHARS.isdisjoint(text)


def _may_hold_conjecture(n_folded):
    """`sansho._n(span).casefold()` が推量の印を含みうるか (純粋)。文末一致の印 (`CONJECTURE_MARKERS`) と文中一致の印
    (`CONJECTURE_IN_SENTENCE_MARKERS`) の両方を見る。印 (casefold 済み) のどれも部分文字列でなければ、
    文末が推量の印で終わる文も、文中に推量の印を持つ文も無い (`str.casefold` は字ごとの写像)。空の印があれば常に真 (`endswith("")` が真になるため)。"""
    markers_ = CONJECTURE_MARKERS + CONJECTURE_IN_SENTENCE_MARKERS
    if not markers_:
        return False
    n_folded = n_folded.replace("\u2018", "'").replace("\u2019", "'")   # `_marker_fold` と同じ畳み (casefold は済み)
    return any(_marker_fold(m) in n_folded for m in markers_)


def _is_ascii_alnum(c):
    return c.isascii() and c.isalnum()


def _is_mid_token_question(s, i):
    """s[i] (半角の「?」) が語の途中か: 左が空白でない ASCII で、かつ直後が ASCII 英数字か `=&_-/`、または英数字が
    続く「.」 (`https://x.io/?b=1`・`foo()?.bar`)。左が CJK・空白なら語の途中でない (`どう?OK`)。
    `?.` `?...` の「.」は英数字が続かないので語の途中でない。"""
    if i == 0 or not "!" <= s[i - 1] <= "~" or i + 1 >= len(s):
        return False
    nxt = s[i + 1]
    if _is_ascii_alnum(nxt) or nxt in _MID_TOKEN_FOLLOWERS:
        return True
    return nxt == "." and i + 2 < len(s) and _is_ascii_alnum(s[i + 2])


def _sentence_pieces(text):
    """text を文に分ける。戻り値 `(n, pieces)`: `n = sansho._n(text)` (ゲートが照合する正規化済みの本文)、
    `pieces` = `[(start, end, is_question)]` (`n` の添字。文と文の間の空白は含まない)。純関数・線形 1 回走査。

    `sansho._n` は空白 (改行を含む) を 1 個に畳み CJK 隣接の空白を消すので、改行の情報は `_n` の後には無い。
    よって切るのは `_n` の前: NFKC のあと (改行はまだ在る) 1 回の走査で文末を決め、各文を `_n` にかけて
    `n` の添字に直す。文末 = 「。」「!」「?」と、後ろが空白か本文の終わりの「.」 (`config.yaml`・`v1.2` は
    切らない)、改行。「?」は元が全角でも半角でも文末だが、**元が半角** の「?」は左が空白でない ASCII で、かつ直後が
    ASCII 英数字・`=&_-/`・英数字が続く「.」のとき語の途中 (`https://x.io/a?b=1`・`foo?.bar`) で文末でない。
    全角の「？」は NFKC の前に別の字へ置き換えて持ち越し、常に文末とする (`どう？OK`・`する？Redis は…`・`？…`)。
    左が CJK の半角「?」 (`どう?OK`) も文末。終端の直後に続く終端・閉じ括弧・引用符は同じ文に入れる
    (「…か？」」・`か？！`・`!?`・`?...`)。is_question = 文末の記号列に「?」(全角含む) を含む。"""
    n = sansho._n(text)
    s = unicodedata.normalize("NFKC", (text or "").translate(_FULLWIDTH_TABLE))
    size = len(s)
    bounds = []   # (core_start, core_end, is_question) — core は前後の空白を含まない
    start = 0     # 現在の文の始まり (空白を含みうる)
    i = 0

    def close(end, question):
        core_start = start
        while core_start < end and s[core_start].isspace():
            core_start += 1
        core_end = end
        while core_end > core_start and s[core_end - 1].isspace():
            core_end -= 1
        if core_start < core_end:
            bounds.append((core_start, core_end, question))

    while i < size:
        c = s[i]
        if c in _SENTENCE_LINE_BREAKS:
            close(i, False)
            start = i + 1
            i += 1
        elif (
            c in "。!" or c == _FULLWIDTH_QUESTION
            or (c == "." and (i + 1 == size or s[i + 1].isspace()))
            or (c == "?" and not _is_mid_token_question(s, i))
        ):
            question = c in ("?", _FULLWIDTH_QUESTION)
            j = i + 1
            while j < size and (s[j] in _SENTENCE_END_RUN or s[j] in _SENTENCE_CLOSERS):
                question = question or s[j] in ("?", _FULLWIDTH_QUESTION)
                j += 1
            close(j, question)
            start = j
            i = j
        else:
            i += 1
    close(size, False)

    # 文ごとに `_n` をかけて `n` の添字へ。文の間の空白は、前後どちらかが CJK なら `_n` が消す。
    pieces = []
    pos = 0
    prev_end = 0
    prev_char = "a"   # 先頭・末尾の空白は前後が非 CJK として扱う (`_n` と同じ)
    for core_start, core_end, question in bounds + [(size, size, False)]:
        gap = s[prev_end:core_start]
        nxt = s[core_start] if core_start < size else "a"
        if gap and sansho._CJK_ADJACENT_WS_RE.sub("", prev_char + " " + nxt) != prev_char + nxt:
            pos += 1   # 空白が 1 個残る
        if core_start == core_end:
            break
        length = len(sansho._n(s[core_start:core_end].replace(_FULLWIDTH_QUESTION, "?")))
        pieces.append((pos, pos + length, question))
        pos += length
        prev_end = core_end
        prev_char = s[core_end - 1]
    return n, pieces


def _remainder_from_offset(n_span, n, pieces, offset):
    """`n` の `offset` から始まる span (`n_span`) から 疑の文を除いた残り。疑の文に当たらなければ `n_span`
    そのまま。残りが無ければ ""。部分は "\n" でつなぐ (縁が除いた文を跨いで一致しない)。"""
    end = offset + len(n_span)
    kept = []
    dropped = False
    for lo, hi, question in pieces:
        if hi <= offset:
            continue
        if lo >= end:
            break
        if question:
            dropped = True
        else:
            kept.append(n[max(lo, offset):min(hi, end)])
    return "\n".join(kept) if dropped else n_span


def _folded_conds(conditions):
    """縁を `sansho._n` + casefold に畳んだ list (str 以外・空白だけの縁は落とす。list/tuple でなければ [])。"""
    conds = [sansho._n(c).casefold() for c in (conditions if isinstance(conditions, (list, tuple)) else []) if isinstance(c, str)]
    return [c for c in conds if c.strip()]


def _seats_of(window, session_by_turn=None):
    """窓と同じ順の座の列 (`_approval_pair` の座・題の本文の座が共有する)。`session_by_turn` が無い・長さが窓と合わないときは
    全往復が 1 つの座 (None)。str 以外の座は None の 1 つの座。純関数。"""
    size = len(window) if isinstance(window, (list, tuple)) else 0
    if session_by_turn is not None and len(session_by_turn) == size:
        return [st if isinstance(st, str) else None for st in session_by_turn]
    return [None] * size


def _turn_project(turn):
    """往復の project (str でなければ None。`_approval_pair`・`_window_project` と同じ比べ方)。"""
    project = getattr(turn, "project", None)
    return project if isinstance(project, str) else None


def _answered_body(sp, window, seats):
    """span `sp` (`evaluate_proposal` の span dict) が答えている本文 (正規化前の str。無ければ "")。純関数。
    assistant の span (圓成實 でない) は、その引用が在る同じ本文: 欄 `prior_assistant_text` (`_assistant_parts` の 1 つめ) に在ればそれ、でなければ往復の自分の本文。
    user の span (圓成實) は、その往復の前の本文 (`_assistant_parts` の 1 つめ)、無ければ同じ座 (`seats`) の直前の往復の自分の本文
    (それより前の往復・別の座の往復・別 project の往復は読まない。直前の往復が別 project なら、さらに前へは探さず "")。
    `turn_index` が使えない (無い・bool・範囲外) ときは ""。"""
    turns = window if isinstance(window, (list, tuple)) else ()
    i = sp.get("turn_index") if isinstance(sp, dict) else None
    if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(turns):
        return ""
    prior, own = _assistant_parts(turns[i])
    if sp.get("sansho") == "圓成實":
        if prior:
            return prior
        earlier = next((p for p in range(i - 1, -1, -1) if seats[p] == seats[i]), None)
        if earlier is None or _turn_project(turns[earlier]) != _turn_project(turns[i]):
            return ""   # 同じ座の直前の往復が別 project なら、さらに前へは探さず借りない (承認の対と同じ project の比べ方)
        return _assistant_parts(turns[earlier])[1]
    if prior and sansho._n(_span_text(sp) or "") in sansho._n(prior):
        return prior
    return own


# 除いた文の跡の区切り: `sansho._n` は空白を詰めるので、空白でない字 (ゲートの区切りの字 U+FFFC = `ledger.GATE_CUT_CHAR`) を挟む
_SENTENCE_CUT = "\n\ufffc\n"


def _same_utterance_text(sp, window):
    """user の span (圓成實) `sp` が接地した往復 (`turn_index`) の user の本文の全文 (同じ発言の、引用の外の行も含む。正規化前の str)。
    同じ発言を読む往復はこの関数で選ぶ: 題の側 (`_same_utterance_body`) はここから好みの文を除き、値の側 (VD・`_topic_bodies`) は全文のまま読む
    (spec 2026-12-24-topic-in-same-utterance-design §10 の 1)。借りられる引用かは呼び手が `_cannot_borrow_topic` で見る。
    圓成實 でない span (承認の対の推奨の側)、`turn_index` が使えない (無い・bool・範囲外)、窓が無い、`user_text` が str でないときは ""。純関数。"""
    if not isinstance(sp, dict) or sp.get("sansho") != "圓成實":
        return ""
    turns = window if isinstance(window, (list, tuple)) else ()
    i = sp.get("turn_index")
    if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(turns):
        return ""
    text = getattr(turns[i], "user_text", None)
    return text if isinstance(text, str) else ""


def _same_utterance_body(sp, window):
    """題の出所にする同じ発言の本文: `_same_utterance_text` から好みの印の在る文を除いた残り
    (spec 2026-12-24-topic-in-same-utterance-design §9 の 1: 好みの文は題の出所にしない)。除く文が無ければ全文そのもの、在れば残りの文
    (`_sentence_pieces` の正規化済みの綴り) を `GATE_CUT` と同じ区切りでつなぐ (除いた文の前後がつながって縁が現れないように)。
    限界 (§10 の 2): 文の単位で除くので、好みの印と縁が別の「文」に切れると (見出しと箇条・文の途中の改行・`e.g.`)、縁の在る側は残る。純関数。"""
    text = _same_utterance_text(sp, window)
    n, pieces = _sentence_pieces(text)
    kept = [n[lo:hi] for lo, hi, _q in pieces if not _has_marker(n[lo:hi], PREFERENCE_SUFFIXES)]
    return text if len(kept) == len(pieces) else _SENTENCE_CUT.join(kept)


def _topic_in_quote_or_body(sp, conds, window, seats):
    """題の規則 (spec 2026-12-16-topic-rule-design §2、2026-12-24-topic-in-same-utterance-design §3): 縁 `conds` (`_folded_conds` 済み) の 1 語以上が、span `sp` の引用した文 (問いの部分も含む)、
    同じ発言の本文 (`_same_utterance_body`。user の span だけ・好みの文を除く)、またはその言が答えている本文 (`_answered_body`) に在れば真。照合は `sansho._n` + casefold の部分一致。縁が空なら偽。
    決定の形の 2 つの判定 (利用者の断定の形 `_decision_form_how`・承認の対 `_approval_pair`) が、題を見るのにこの 1 つを使う。純関数。"""
    if not conds:
        return False
    quote = sansho._n(_span_text(sp) or "").casefold()
    if any(c in quote for c in conds):
        return True
    for text in (_same_utterance_body(sp, window), _answered_body(sp, window, seats)):
        body = sansho._n(text).casefold()
        if any(c in body for c in conds):
            return True
    return False


def _cannot_borrow_topic(sp, window):
    """span `sp` の利用者の言が題を引用の外から借りられない言か (spec §7.5 の 1・§7.6 の 1)。純関数。
    引用に承認の語 (`APPROVAL_MARKERS`)・「ok」(`APPROVAL_COMPANION_MARKERS`)・保留 (`HOLD_MARKERS`) のどれかを含めば真。
    加えて、その引用が接地した往復 (`turn_index`) の user の本文の全体に、保留が在るか、承認の語を含むのに承認と読めない文 (`_is_approval_text` が偽) が 1 つでも在れば真
    (往復の後半だけを引いた「もう少し考える」が、前半の「まだGOしない」を飛ばして題を借りるのを止める)。往復の「ok」だけでは止めない。
    これらは承認の判定だけで見る (「no go」「go back」「push以外、全部GO」を題の借用から決定にしない)。`turn_index` が使えなければ引用だけを見る。"""
    n = sansho._n(_span_text(sp) or "")
    if _has_marker(n, APPROVAL_MARKERS) or _has_marker(n, APPROVAL_COMPANION_MARKERS) or _has_marker(n, HOLD_MARKERS):
        return True
    turns = window if isinstance(window, (list, tuple)) else ()
    i = sp.get("turn_index") if isinstance(sp, dict) else None
    if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < len(turns):
        return False
    text = getattr(turns[i], "user_text", None)
    if not isinstance(text, str):
        return False
    whole, pieces = _sentence_pieces(text)
    if _has_marker(whole, HOLD_MARKERS):
        return True
    return any(
        _has_marker(whole[lo:hi], APPROVAL_MARKERS) and not _is_approval_text(whole[lo:hi]) for lo, hi, _q in pieces
    )


def _decision_form_how(grounded_spans, conditions, window=None, session_by_turn=None):
    """決定 の形 (spec 2026-10-30-decision-without-rejection §7 U と「疑の文の除外」、題の規則 2026-12-16-topic-rule-design §2・§7.5)。純関数。
    戻り値 "direct" (利用者の言に直に在る形) / "borrowed" (題を借りた形) / None (どちらでもない)。
    圓成實 と判定された span だけを見る (判定の無い str・圓成實 でない dict は数えない)。
    "direct": (i) その span の 1 本以上の疑の文を除いた残り (下の (ii) と同じ残り) に却下側の印がある (H8 2026-11-27: 疑の文の中の却下の印は数えない)、または
    (ii) 1 本以上が 提案の縁 `conditions` の 1 語以上を **疑の文を除いた残り** に含み、かつ同じ残りに好みの印が無い (断定の形)。残りが空なら (ii) は成り立たない。
    語の途中の **半角** 「?」(`https://x.io/a?b=1`・`foo?.bar`) は文末でなく、全角の「？」は常に文末。
    "borrowed" ("direct" が無いときだけ): 証は今のまま (残りが空でなく、残りに好みの印が無い) で、題だけを `_topic_in_quote_or_body` に求める
    (縁が引用した文の問いの部分、同じ発言の本文、またはその言が答えている本文に在る)。承認の語・「ok」・保留を引用に含む言、または引用が接地した往復の user の本文に保留・
    承認と読めない承認の語の文が在る言は題を借りない (`_cannot_borrow_topic`・§7.6 の 1。その言は引用そのものの問いでない部分に縁が在れば "direct" のまま)。
    言が答えている本文は、同じ project の往復に限る (`_answered_body`・§7.6 の 3)。
    `window` = ゲートが判定した窓 (`sansho.as_window` 済み。本文は `user_text` だけを残りの判定に読む = assistant の本文に現れても残りには数えない。
    題の本文は、同じ往復の user の本文の好みの文を除いた残り (`_same_utterance_body`) と、答えている本文 (assistant の本文) も読む)。残りを読む往復は span が接地した往復 (span dict の `turn_index`) と **同じ project** のもの
    (`_window_project` と同じ比べ方: str でなければ None。別 project の発話では救わない = 同依)。`turn_index` が
    使えない (無い・bool・範囲外) ときは窓の全往復。その往復の中で span 全体が疑の文の外に出ていれば、span 全体で
    判定する (問いの後で確定した「SQLite で行く？」→「やはり SQLite で行く」を落とさない)。無ければ往復ごとに
    最初の出現で残りを取り、どれかで (ii) が立てばよい。往復ごとに本文を 1 回だけ切る (線形)。`window` が窓でない・
    読める往復のどの user の本文にも span が見つからないときは、span 自身 (改行を残した生の span) を文に分ける。
    照合は `sansho._n` で正規化した span に当て、縁は `sansho._n` + casefold (`form_in_user_spans_for_kind` と同じ)。
    `session_by_turn` = 窓と同じ順の座 (題の本文の座。無い・長さが合わないときは全往復が 1 つの座)。"""
    conds = _folded_conds(conditions)

    def holds(remainder):
        folded = remainder.casefold()
        return any(c in folded for c in conds) and not _has_marker(remainder, PREFERENCE_SUFFIXES)

    remainders_of = _span_remainders_fn(window)
    candidates = []
    for sp in grounded_spans:
        if not (isinstance(sp, dict) and sp.get("sansho") == "圓成實"):
            continue
        remainders = remainders_of(sp)   # span ごとに 1 回だけ (往復ごとの本文の切りはキャッシュ済み)
        if any(_has_marker(r, DECISION_REJECT_MARKERS) for r in remainders):
            return "direct"
        if any(holds(r) for r in remainders):
            return "direct"
        candidates.append((sp, remainders))
    turns = window if isinstance(window, (list, tuple)) else ()
    seats = None
    for sp, remainders in candidates:
        if _cannot_borrow_topic(sp, turns):
            continue
        if not any(r.strip() and not _has_marker(r, PREFERENCE_SUFFIXES) for r in remainders):
            continue
        if seats is None:
            seats = _seats_of(turns, session_by_turn)
        if _topic_in_quote_or_body(sp, conds, turns, seats):
            return "borrowed"
    return None


def _decision_form_in_grounded_spans(grounded_spans, conditions, window=None, session_by_turn=None):
    """決定 の形が (直に言った形か、題を借りた形で) 在るか。`_decision_form_how` が None でないとき真。純関数。規則は `_decision_form_how` の docstring のとおり。"""
    return _decision_form_how(grounded_spans, conditions, window, session_by_turn) is not None


def _topic_bodies(spans, window, session_by_turn=None, user_side=True):
    """値の食い違い (VD) の「言った」側に足す、題を見た本文の list (重複は 1 つ)。`user_side` が真 (題を借りた決定) なら
    圓成實 の span のうち題を借りられるもの (`_cannot_borrow_topic` が偽) の、同じ発言の全文 (`_same_utterance_text`。好みの文も含む = 値を言ったかは題と別の問い・
    spec 2026-12-24-topic-in-same-utterance-design §10 の 1) と答えている本文 (`_answered_body`)、
    偽 (承認の対) なら assistant の span (圓成實 でない) の答えている本文。純関数。
    呼び手 (`_ImprintJudge.vd_of`) は、旧い種子の値の縁の鍵がすべて新しい縁の鍵に在るときはこの本文を読まない (§7.6 の 2)。"""
    turns = window if isinstance(window, (list, tuple)) else ()
    seats = _seats_of(turns, session_by_turn)
    bodies = []
    for sp in spans or ():
        if not isinstance(sp, dict) or (sp.get("sansho") == "圓成實") != user_side:
            continue
        if user_side and _cannot_borrow_topic(sp, turns):
            continue
        for body in (_same_utterance_text(sp, turns), _answered_body(sp, turns, seats)):
            if body.strip() and body not in bodies:
                bodies.append(body)
    return bodies


def _is_approval_text(text):
    """承認の語の短い往復か (spec 2026-11-27-ratified-decision-design §3.3・T1/T3 と ③ の関わり (`_without_approval`) が共有)。`n = sansho._n(text).strip()` が、
    空でなく・`APPROVAL_TURN_MAX_CHARS` 字以下で・承認の語を含み・訂正の印も好みの印も含まず、承認の語を取り除いた残りに
    ASCII の英字が無いとき真 (`go back`・`no go`・「shipper GO」を外す)。本文に ASCII でない承認の語が在るときだけ、相伴語 (「ok」・
    `APPROVAL_COMPANION_MARKERS`) を残りの検査から除く (「推奨でOK」は真、単独の「ok」「推奨でgook」「推奨でOK build」は偽。Issue #22 R7・`_strip_approval_words`)。純関数。"""
    n = sansho._n(text if isinstance(text, str) else "").strip()
    if not n or len(n) > APPROVAL_TURN_MAX_CHARS:
        return False
    if not _has_marker(n, APPROVAL_MARKERS):
        return False
    if _has_marker(n, USER_CORRECTION_MARKERS) or _has_marker(n, PREFERENCE_SUFFIXES):
        return False
    if _has_marker(n, DECISION_REJECT_MARKERS):   # N1: 却下の印のある往復は承認でない
        return False
    if _has_marker(_approval_tail(n), APPROVAL_NEGATION_MARKERS):   # N3: 最後の承認の語より後ろの否定
        return False
    rest = _strip_approval_words(n)
    return not any("a" <= c <= "z" for c in rest)


def _strip_approval_words(n, sep=""):
    """正規化済みの本文 `n` を `_marker_fold` し、承認の語を取り除いた残りを返す (`_is_approval_text`・`_approval_span_restates`・`_without_approval` が共有)。
    本文に ASCII でない承認の語 (「推奨で」「推奨どおり」) が在るときだけ、先に **元の本文の上で** 相伴語 (`APPROVAL_COMPANION_MARKERS`・「ok」) を
    ASCII の語の境つきで取り除く (Issue #22 R7)。承認の語を先に取り除くと「推奨でgook」の「ok」が境を得てしまうので、この順にする。
    取り除いた所には `sep` を置く (既定の "" は前後がつながる = 承認の判定の形。連なりを取る `_without_approval` は区切りを渡す)。"""
    rest = _marker_fold(n)
    approvals = [_marker_fold(m) for m in APPROVAL_MARKERS]
    if any(not m.isascii() for m in approvals if m and m in rest):
        cut = []
        for c in APPROVAL_COMPANION_MARKERS:
            fc = _marker_fold(c)
            i = rest.find(fc) if fc else -1
            while i >= 0:
                j = i + len(fc)
                if _marker_left_ok(rest, fc, i) and not (
                    j < len(rest) and fc[-1] in _ASCII_WORD_CHARS and rest[j] in _ASCII_WORD_CHARS
                ):
                    cut.append((i, j))
                i = rest.find(fc, i + 1)
        for i, j in sorted(cut, reverse=True):
            rest = rest[:i] + sep + rest[j:]
    for m in approvals:
        rest = rest.replace(m, sep)
    return rest


def _approval_tail(n):
    """正規化済みの本文 `n` の、最後に当たる承認の語 (始まりが最も後ろのもの) より後ろの部分 (`_marker_fold` 済み)。承認の語が無ければ ""。
    語の境は見ない (境の要る ASCII の `go` が語の一部で当たる形は、`_is_approval_text` の ASCII の英字の残りの検査で偽になる)。"""
    folded = _marker_fold(n)
    best_start = -1
    best_end = 0
    for m in APPROVAL_MARKERS:
        fm = _marker_fold(m)
        i = folded.rfind(fm) if fm else -1
        if i > best_start:
            best_start, best_end = i, i + len(fm)
    return folded[best_end:] if best_start >= 0 else ""


def _non_question_remainder(text):
    """text を文に切り (窓なし)、疑の文を除いた残りを "\n" でつないだもの (正規化済み)。"""
    n, pieces = _sentence_pieces(text)
    return "\n".join(n[lo:hi] for lo, hi, question in pieces if not question)


def _approval_rest_ok(rest, conds):
    """承認の文・句を除いた残り `rest` (承認でない文・句をつないだもの) が、承認の語に並べて読める形か。g1 縁 (`conds` は正規化・casefold 済み)・
    g2 訂正・却下・好みの印・g3 承認の否定の語・g4 承認の語 のどれも含まないとき真。純関数。"""
    folded = rest.casefold()
    if any(c in folded for c in conds):
        return False
    if (_has_marker(rest, USER_CORRECTION_MARKERS) or _has_marker(rest, DECISION_REJECT_MARKERS)
            or _has_marker(rest, PREFERENCE_SUFFIXES)):
        return False
    if _has_marker(rest, APPROVAL_NEGATION_MARKERS):
        return False
    return not _has_marker(rest, APPROVAL_MARKERS)   # g4: 承認の文の外で承認の語に再び触れる (「no go」「go back」) は倒す


def _approval_text_with_rest(text, conds):
    """往復の user の本文・引用の `text` が承認か (Issue #22 T1・spec 2026-12-15-policy-change-design §4.1、Issue #25・spec 2026-12-16-listed-approval-design §2)。
    `conds` = 正規化・casefold 済みの縁 (往復では提案の縁、`approval_only` では種子の縁)。往復の判定 (`_approval_row`)・対の利用者の span の検査・
    `approval_only` が同じものを使う。本文を文に切り、疑の文を除く。次のどちらかで真。
    1 段目 (先に見る): (1) 残りの全体が `_is_approval_text`。(2) 残りの文のうち 1 つ以上が単独で `_is_approval_text` で、承認でない文をつないだもの (残余) が
    `_approval_rest_ok` (g1 縁・g2 訂正/却下/好み・g3 否定・g4 承認の語のどれにも当たらない)。
    2 段目 (「、」を含む文があるときだけ): 残りの文をさらに「、」で句に切り、(a) 1 つ以上の句が単独で `_is_approval_text`、(b) どの句にも条件・限定の字
    (`APPROVAL_CONDITION_MARKERS`) が無く、(c) 承認でない句をつないだ残余が `_approval_rest_ok` のとき真。上限 `APPROVAL_TURN_MAX_CHARS` は句ごとに効く。
    1 段目が真なら必ず真 (今の判定が真のものは偽にならない)。計算量は本文の長さに線形 (文・句ごとに 1 回ずつ)。純関数。"""
    if not isinstance(text, str):
        return False
    n, pieces = _sentence_pieces(text)
    kept = [n[lo:hi] for lo, hi, question in pieces if not question]
    if _is_approval_text("\n".join(kept)):
        return True
    approvals = [_is_approval_text(s) for s in kept]
    if any(approvals) and _approval_rest_ok("\n".join(s for s, ok in zip(kept, approvals) if not ok), conds):
        return True
    if not any("、" in s for s in kept):
        return False
    clauses = [c.strip() for s in kept for c in s.split("、") if c.strip()]
    clause_ok = [_is_approval_text(c) for c in clauses]
    if not any(clause_ok):
        return False
    if any(_has_marker(c, APPROVAL_CONDITION_MARKERS) for c in clauses):
        return False
    return _approval_rest_ok("\n".join(c for c, ok in zip(clauses, clause_ok) if not ok), conds)


def _approval_row(text, conds):
    """往復の user の本文 `text` が承認の往復か (`_approval_text_with_rest` と同じ判定。往復の側の名)。純関数。"""
    return _approval_text_with_rest(text, conds)


def _assistant_parts(turn):
    """往復の assistant の本文を `(prior, own)` に分ける (Issue #23 T3・spec 2026-12-15-ledger-gap-design §4.3)。
    `prior` = 台帳の欄 `prior_assistant_text` (空でない str。無ければ "")。`own` = `assistant_text` が `prior` で始まるならその後ろ
    (ゲートの窓の写しは欄を GATE_CUT を挟んで前に継ぐ)、そうでなければ `assistant_text` の全体。純関数。"""
    assistant = getattr(turn, "assistant_text", "") or ""
    prior = getattr(turn, "prior_assistant_text", None)
    if not isinstance(prior, str) or not prior.strip():
        return "", assistant
    if assistant.startswith(prior):
        return prior, assistant[len(prior):]
    return prior, assistant


def _approval_pair(spans, conditions, window, session_by_turn=None):
    """承認の対 (spec §3.3): 戻り値 `(span_pos, row)` か None。`span_pos` は利用者の承認の span の位置、`row` は承認の往復。
    中身は `_approval_pair_sites` (assistant の側の位置と往復も返す) の前 2 つ。純関数・何も書かない。"""
    sites = _approval_pair_sites(spans, conditions, window, session_by_turn)
    return None if sites is None else sites[:2]


def _repoint_approval_pair(spans, conditions, window, session_by_turn=None):
    """承認の対の span 2 本 (利用者の承認・assistant の推奨) の `turn_index` を、対になった往復へ付け替えた列を返す (対が無ければ `spans` のまま)。
    ゲートの `turn_index` は最初に接地した往復なので、付け替えないと project の判定・根拠の `ledger_id`・強度が対の外の往復を指す。
    `_read_proposal` と `plant_precheck` が同じものを使う。元の列と dict は変えない。純関数。"""
    sites = _approval_pair_sites(spans, conditions, window, session_by_turn)
    if sites is None:
        return spans
    pos, row, assistant_pos, assistant_row = sites
    repointed = list(spans)
    repointed[pos] = dict(repointed[pos], turn_index=row)
    repointed[assistant_pos] = dict(repointed[assistant_pos], turn_index=assistant_row)
    return repointed


def _approval_pair_sites(spans, conditions, window, session_by_turn=None):
    """承認の対の在りか: 戻り値 `(span_pos, row, assistant_pos, assistant_row)` か None。`spans` は `evaluate_proposal` の span dict の列、`conditions` は
    ゲートの接地した縁。assistant の推奨の span (圓成實 でない span) が題を持ち (縁が、引用した文 (問いの部分も含む) か、その引用が在る同じ本文に在る。
    `_topic_in_quote_or_body`・spec 2026-12-16-topic-rule-design §2)、それに続く同じ座の最初の往復
    (前の往復の推奨の形。先に見る)、または同じ往復 (前の同じ座の往復の assistant の本文に縁がある言い直しの形) の user の本文が
    承認 (`_approval_row`: 短い承認の往復全体、または承認の文 + 縁・訂正・却下・好み・否定の印・承認の語を持たない別の文、または「、」で切った句 (Issue #25)) で、その往復で接地する
    user の span が承認 (`_is_approval_text`、または縁つきの `_approval_text_with_rest`。Issue #25) であり、2 つの往復の project が同じとき当たる。
    assistant の span の往復 (`assistant_row`) は、まず全 span を `turn_index` の往復だけで見る。どれも立たないときに限り、span の順に、同じ引用が在る
    (三性が 依他起) 残りの往復を窓の順に見る (`turn_index` の往復と同じ座・同じ project のものに限る。最初に立った対を採る。
    spec 2026-12-24-approval-pair-occurrence-design §2)。
    座は `session_by_turn` (str 以外は None の 1 つの座。None なら全往復が 1 つの座)。純関数・何も書かない。"""
    turns = window if isinstance(window, (list, tuple)) else ()
    size = len(turns)
    if not size or not isinstance(spans, (list, tuple)):
        return None
    conds = _folded_conds(conditions)
    if not conds:
        return None
    seats = _seats_of(turns, session_by_turn)

    def project_of(index):
        project = getattr(turns[index], "project", None)
        return project if isinstance(project, str) else None

    user_rows = {}

    def user_row_is_approval(j):
        if j not in user_rows:
            user_rows[j] = _approval_row(getattr(turns[j], "user_text", None), conds)
        return user_rows[j]

    def pair_at(sp, i):
        """assistant の span `sp` の往復を `i` としたときの対 `(span_pos, row)` か None。"""
        raw = _span_text(sp) or ""
        # 題: 引用 (問いの部分も含む) か同じ本文に縁が在る (spec 2026-12-16-topic-rule-design §2)
        if not _topic_in_quote_or_body(dict(sp, turn_index=i), conds, turns, seats):
            return None
        prior_i, own_i = _assistant_parts(turns[i])
        norm = sansho._n(raw)
        in_prior = bool(prior_i) and norm in sansho._n(prior_i)
        in_own = not prior_i or norm in sansho._n(own_i)
        candidates = []
        later = next((j for j in range(i + 1, size) if seats[j] == seats[i]), None)
        if later is not None and in_own and not _assistant_parts(turns[later])[0]:
            candidates.append(later)
        if in_prior:
            candidates.append(i)
        earlier = next((p for p in range(i - 1, -1, -1) if seats[p] == seats[i]), None)
        if in_own and (prior_i or earlier is not None):
            before = prior_i or _assistant_parts(turns[earlier])[1]
            if any(c in sansho._n(before).casefold() for c in conds):
                candidates.append(i)
        for j in candidates:
            if project_of(i) != project_of(j) or not user_row_is_approval(j):
                continue
            for pos, u in enumerate(spans):
                if not isinstance(u, dict) or u.get("sansho") != "圓成實":
                    continue
                u_span = _span_text(u) or ""
                if (_is_approval_text(u_span) or _approval_text_with_rest(u_span, conds)) and sansho.classify_sansho(
                    u_span, turns[j].user_text, turns[j].assistant_text
                ) == "圓成實":
                    return pos, j
        return None

    assistant_spans = []   # (位置, span, turn_index)
    for a_pos, sp in enumerate(spans):
        if not isinstance(sp, dict) or sp.get("sansho") == "圓成實":
            continue
        i = sp.get("turn_index")
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < size:
            continue
        assistant_spans.append((a_pos, sp, i))

    for a_pos, sp, i in assistant_spans:
        found = pair_at(sp, i)
        if found is not None:
            return found + (a_pos, i)
    for a_pos, sp, i in assistant_spans:
        raw = _span_text(sp) or ""
        for m in range(size):
            if m == i or seats[m] != seats[i] or project_of(m) != project_of(i):
                continue
            if sansho.classify_sansho(raw, turns[m].user_text, turns[m].assistant_text) != "依他起":
                continue
            found = pair_at(sp, m)
            if found is not None:
                return found + (a_pos, m)
    return None


def _span_remainders_fn(window=None):
    """圓成實 の span 1 本の「疑の文を除いた残り」を返す関数を作る (`_decision_form_in_grounded_spans` から切り出し、
    #117 の 決定_assert と #115 の 再開点 の形が同じ切り方を共有する)。戻り値 `remainders_of(sp)` = 残り (正規化済み・
    casefold 前) の list。規則は `_decision_form_in_grounded_spans` の docstring のとおり: span が接地した往復と同じ project の
    user の本文で span 全体が疑の文の外に出ていれば `[n_span]`、無ければ往復ごとに最初の出現の残り、どの本文にも見つからなければ
    span 自身 (生の span) を文に分けた残り 1 本。往復ごとに本文を 1 回だけ切る (関数ごとのキャッシュ)。純関数。"""
    turns = window if isinstance(window, (list, tuple)) else ()

    def project_of(index):
        project = getattr(turns[index], "project", None)
        return project if isinstance(project, str) else None

    parsed = {}   # 往復の添字 -> (n, pieces, kept)。user の本文が str でなければ None

    def parse(index):
        if index not in parsed:
            text = getattr(turns[index], "user_text", None)
            if isinstance(text, str):
                n, pieces = _sentence_pieces(text)
                parsed[index] = (n, pieces, "\n".join(n[lo:hi] for lo, hi, q in pieces if not q))
            else:
                parsed[index] = None
        return parsed[index]

    def remainders_of(sp):
        raw = _span_text(sp) or ""
        n_span = sansho._n(raw)
        indexes = range(len(turns))
        at = sp.get("turn_index") if isinstance(sp, dict) else None
        if isinstance(at, int) and not isinstance(at, bool) and 0 <= at < len(turns):
            same = project_of(at)
            indexes = [i for i in indexes if project_of(i) == same]
        found = False
        remainders = []
        if n_span.strip():
            for index in indexes:
                entry = parse(index)
                if entry is None:
                    continue
                n, pieces, kept = entry
                offset = n.find(n_span)
                if offset < 0:
                    continue
                found = True
                if n_span in kept:
                    return [n_span]
                remainders.append(_remainder_from_offset(n_span, n, pieces, offset))
        if found:
            return remainders
        n, pieces = _sentence_pieces(raw)
        return [_remainder_from_offset(n, n, pieces, 0)]

    return remainders_of


def _resume_form_in_user_spans(grounded_spans, conditions, window=None):
    """#115 (RP2b): 圓成實 の 再開点 が「問いでない文と縁」を user の逐語に持つか。純関数。圓成實 と判定された span の
    どれか 1 本について、疑の文を除いた残り (`_span_remainders_fn`・窓つき) が空でなく、提案の縁 `conditions` の 1 語以上を含む
    (`sansho._n` + casefold・空白だけの縁は数えない)。好みの印は除かない (「次は X したい」は正当な 再開点)。"""
    conds = [sansho._n(c).casefold() for c in (conditions if isinstance(conditions, (list, tuple)) else []) if isinstance(c, str)]
    conds = [c for c in conds if c.strip()]
    remainders_of = _span_remainders_fn(window)
    for sp in grounded_spans or ():
        if not (isinstance(sp, dict) and sp.get("sansho") == "圓成實"):
            continue
        for r in remainders_of(sp):
            folded = r.casefold()
            if folded.strip() and any(c in folded for c in conds):
                return True
    return False


_FIXED_PHRASE_BEFORE_NISHITA = tuple("気目耳口手")


def _has_decision_assert_final(remainder):
    """#117 (KP2b): remainder (疑の文を除いた残り) を文に切り、どれかの文末 (末尾の 。.!！」 と空白を外して casefold) が
    `decision_assert` の印で終わるか。印は文末一致 (「にした」⊂「にしたほうがいい」「にしたら」を通さない)。問いの文は数えない。
    R3b (2026-11-26): 問いでない文の中のどこかに `DECISION_ASSERT_IN_SENTENCE_MARKERS` の印 (語の境つき) が在っても真。"""
    n, pieces = _sentence_pieces(remainder)
    for lo, hi, question in pieces:
        if question:
            continue
        sentence = _marker_fold(n[lo:hi].rstrip("。.!！」 "))
        for m in DECISION_ASSERT_MARKERS:
            m = _marker_fold(m)
            if not _ends_with_marker(sentence, (m,)):
                continue
            # 慣用句 (気にした・目にした・耳にした・口にした・手にした、〜にしました も同じ) は決定でない
            if m in ("にした", "にしました") and sentence[-len(m) - 1:-len(m)] in _FIXED_PHRASE_BEFORE_NISHITA:
                continue
            return True
        if _has_marker(sentence, DECISION_ASSERT_IN_SENTENCE_MARKERS):
            return True
    return False


def _clause_spans(n, lo, hi, seps):
    """文 `n[lo:hi]` を句に切った `[(始め, 終わり)]` (純関数)。区切りは `seps` の字 (「、,」か「、,・」)。数字に挟まれた `,` (桁区切り) は切らない。
    区切りの後の空白は句の先頭から飛ばす。空の句は作らない。核による句の戻し・「と」での切り方は呼び手が行う。"""
    parts, start = [], lo
    for i in range(lo, hi):
        if n[i] in seps and not (n[i] == "," and i > lo and i + 1 < hi and n[i - 1].isdigit() and n[i + 1].isdigit()):
            if i > start:
                parts.append((start, i))
            start = i + 1
            while start < hi and n[start].isspace():
                start += 1
    if hi > start:
        parts.append((start, hi))
    return parts


def _untouched_user_sentence(seed, new_conds, touched_text):
    """部分交代の門 SP1'' (#122, spec 2026-11-02-partial-supersede-design §5/§7)。旧い種子 `seed` の記のうち、新しい言が
    触れていないものの最初の 1 文 (`sansho._n` 済みの原文の綴り) を返す。無ければ None。純関数・何も書かない。
    `touched_text` は str か、呼ぶと str を返す関数 (門が効きえないときは呼ばない = 窓を読まない)。
    読むのは `source == "user"` の span (`has_user_span` と同じ見方。assistant の span は読まない)。各 span を
    `_sentence_pieces` で文に切り (`window` なし = `doubt_judgement` と同じ)、疑の文は記でないので除く。残る文のうち旧の縁
    (`seed_conditions`) を 1 語以上含む文が「この種子の記」。記の単位は文でなく **事**: 記を担う各文が含む旧縁の集合が語を共有する文を
    連結した成分を 1 つの群にする (強化で重なった同文・部分集合の言い直しは同じ群)。
    VC (spec §10): 各文をさらに「、」「,」(数字に挟まれた `,` = 桁区切りは除く) で句に切り、核 (旧縁のうち 新の縁 `new_conds` にも `touched_text` にも無いもの = 値) を
    1 語も含まない句は同じ文の前の句 (先頭なら次の句) に戻す。記・成分・触れられたの判定は句を単位に同じ。値を 2 つ持つ 1 文だけが割れる。
    `touched_text` は成分 1 つかつ記の文に「、」「,」が無いとき (句に切る余地が無いとき) は呼ばない。
    既知の限界: 「と」で結ぶ 1 句 2 事 (a')、1 事を読点で分け新が題にも旧値にも触れない言い換えは止める (e) (assistant の echo は触れたに数えない、U §10.1)。呼び出し側は `grounded` を窓の user 本文で接地した縁に絞って `new_conds` に渡す (U)。群が 2 つ以上のときだけ門が効く (一括の種子。1 つの記の値交代は常に「遍」)。
    文が「触れられた」= 新の縁 `new_conds` を含むか、旧の縁のうち新しい言の本文 `touched_text` (新提案の圓成實 span の疑の文を
    除いた残り) にも現れる語を含む。**群の全文が触れられていない群** があれば全体は交代できない (餘如前)。
    旧に user の文が無ければ None (門は通す)。照合は `sansho._n` + casefold、空白だけの縁は数えない。"""
    old = []
    for c in seed_conditions(seed):
        folded = sansho._n(c).casefold()
        if folded.strip() and folded not in old:
            old.append(folded)
    def collect(core):
        """記を担う文 (原文の綴り, casefold, その文が含む旧縁の集合)。core が None なら文のまま、あれば VC (spec §10):
        文を「、」「,」で句に切り、核を 1 語も含まない句は同じ文の前の句 (先頭なら次の句) に戻す。"""
        found = []
        for evidence in seed.get("evidences") or []:
            if not has_user_span({"evidences": [evidence]}):
                continue
            n, pieces = _sentence_pieces(evidence["span"])
            for lo, hi, question in pieces:
                if question:
                    continue
                parts = [[lo, hi]]
                if core is not None:
                    parts = [list(part) for part in _clause_spans(n, lo, hi, "、,")]
                    merged = []
                    for part in parts:
                        if merged and not any(w in n[part[0]:part[1]].casefold() for w in core):
                            merged[-1][1] = part[1]
                        else:
                            merged.append(part)
                    if len(merged) > 1 and not any(w in n[merged[0][0]:merged[0][1]].casefold() for w in core):
                        merged[1][0] = merged[0][0]
                        merged.pop(0)
                    parts = merged
                for a, b in parts:
                    sent = n[a:b].casefold()
                    key = {w for w in old if w in sent}
                    if key:
                        found.append((n[a:b], sent, key))
        return found

    def components(found):
        # 事 = 縁を共有して連結した成分 (部分集合の言い直しは同じ成分。縁を 1 文で両方言うと 1 成分になる = 既知の限界)
        groups = []   # [縁の和集合, [(原文の綴り, casefold)]]
        for text, sent, key in found:
            joined = [g for g in groups if g[0] & key]
            merged = [set(key), [(text, sent)]]
            for g in joined:
                merged[0] |= g[0]
                merged[1] = g[1] + merged[1]
                groups.remove(g)
            groups.append(merged)
        return groups

    sentences = collect(None)
    if len(components(sentences)) < 2 and not any("、" in sent or "," in sent for _t, sent, _k in sentences):
        return None   # 事が 1 つで句に切る余地も無い: 改めるのは常に「遍」(全体の交代)。門は一括の記にだけ効く (窓を読まない)
    if callable(touched_text):
        touched_text = touched_text()
    touched_text = (touched_text or "").casefold()
    new = [f for f in (sansho._n(c).casefold() for c in new_conds if isinstance(c, str)) if f.strip()]
    old_in_new = [w for w in old if w in touched_text]
    # VC: 核 = 新の縁にも新しい言にも触れられていない旧縁 (値)。題・理由の句は値の句に付き、値を 2 つ持つ文だけが割れる
    core = [w for w in old if w not in new and w not in old_in_new]
    groups = components(collect(core))
    if len(groups) < 2:
        return None
    for _words, members in groups:
        if not any(any(w in sent for w in new) or any(w in sent for w in old_in_new) for _text, sent in members):
            return members[0][0]
    return None


_VD_DIGIT = re.compile(r"[0-9]")
# SPA の span の道の値の語 (spec 2026-11-28-spa-entry-by-span-design §3.2): `sansho._n` 後の ASCII 数字の連。数字に挟まれた `.` `,` は連に含める。
_SPA_VALUE = re.compile(r"(?<![0-9])[0-9]+(?:[.,][0-9]+)*(?![0-9])")


def _spa_value_in(value, text):
    """値の語 `value` が `text` に、前後に数字の無い位置で現れるか (数字の境。部分一致ではない)。"""
    return re.search(r"(?<![0-9])" + re.escape(value) + r"(?![0-9])", text) is not None


def _ratified_components(seed):
    """SPA の (a) 段 (入口の判定・句切り・成分連結)。戻り値は成分 `[[値の和集合, [(原文の綴り, casefold)]]]` (2 つ以上のときだけ) か None。
    窓も新しい言も読まない純関数。`_twin_shadows` は H ごとに 1 度だけ作って覚える (recall の費用)。
    入口 (どれかが偽なら None): kind 決定 ∧ 依他起 ∧ user の span がある ∧ 値の縁が 2 つ以上 ∧ どの user の span (全文) も値を言っていない。
    縁の道。None のときは `_spa_groups` が span の道 (`_ratified_components_by_span`) で補う。"""
    if _seed_kind(seed) != "決定" or seed.get("sansho") != "依他起" or not has_user_span(seed):
        return None
    values = []
    for c in seed_conditions(seed):
        if isinstance(c, str) and _cond_key(c) and _VD_DIGIT.search(_cond_key(c)):
            folded = sansho._n(c).casefold()
            if folded not in values:
                values.append(folded)
    if len(values) < 2:
        return None
    evidences = seed.get("evidences") or []
    for evidence in evidences:
        if _is_user_span_evidence(evidence):
            said = sansho._n(evidence["span"]).casefold()
            if any(v in said for v in values):
                return None
    groups = []   # [値の和集合, [(原文の綴り, casefold)]]
    seen = set()   # 同じ span の繰り返し (強化で積もる) は 1 度だけ切る (判定は変わらない。注記に出る句は初出順の成分になる)
    for evidence in evidences:
        if not (isinstance(evidence, dict) and evidence.get("source") == "assistant"
                and isinstance(evidence.get("span"), str) and evidence.get("span")):
            continue
        if evidence["span"] in seen:
            continue
        seen.add(evidence["span"])
        folded_span = sansho._n(evidence["span"]).casefold()
        if not any(v in folded_span for v in values):
            continue   # 値を 1 つも言わない span は句の鍵が空 = 成分に寄与しない (切らない)
        n, pieces = _sentence_pieces(evidence["span"])
        for lo, hi, question in pieces:
            if question:
                continue
            for a, b in _clause_spans(n, lo, hi, "、,"):
                clause = n[a:b].casefold()
                key = {v for v in values if v in clause}
                if not key:
                    continue
                merged = [set(key), [(n[a:b], clause)]]
                for g in [g for g in groups if g[0] & key]:
                    merged[0] |= g[0]
                    merged[1] = g[1] + merged[1]
                    groups.remove(g)
                groups.append(merged)
    return groups if len(groups) >= 2 else None


def _ratified_components_by_span(seed):
    """SPA の span の道 (spec 2026-11-28-spa-entry-by-span-design §3.2)。縁が値を言わない種子を、承けた案の span の句から数える。
    戻り値は縁の道と同じ形 `[[値の和集合, [(原文の綴り, casefold)]]]` (2 つ以上のときだけ) か None。何も書かない純関数。
    値 = `_SPA_VALUE` (ASCII 数字の連) のうち種子の content か縁に現れるもの (content は数を減らす絞りだけ)。
    句は「、」「,」「・」で切る (桁区切りの `,` は除く)。読む assistant の span は現行の世代だけ。照合は数字の境。
    句の中の「と」は、直前の切り目からその「と」までの片と、その「と」より後ろの残りの両方に値の候補があるときだけ切る
    (Issue #12 C1、spec 2026-11-29-conjoined-values-design §3.2)。結ぶ語は「と」1 字だけ。値の位置は句ごとに 1 度だけ取り、
    「と」ごとの判定は位置の比較 (「と」の判定の費用は句の長さに比例。値の異なりの数については従来どおり)。注記の句の綴りは切る前のまま。限界は同 spec §6 L-C1〜L-C6
    (`30日と60日の間`・`案2と3時`・`30日ごとに60件` は 2 事、2 値を言い直す文が続くと 1 事に戻る、「と」以外の結ぶ語は切らない)。
    入口の user の検査は全世代 (全 user の span が値のどれかを言っていれば None)。提案の自称は読まない。"""
    if _seed_kind(seed) != "決定" or seed.get("sansho") != "依他起" or not has_user_span(seed):
        return None
    texts = []
    if isinstance(seed.get("content"), str):
        texts.append(sansho._n(seed["content"]).casefold())
    for c in seed_conditions(seed):
        if isinstance(c, str):
            texts.append(sansho._n(c).casefold())
    allowed = set(_SPA_VALUE.findall("\n".join(texts)))
    if len(allowed) < 2:
        return None
    groups = []   # [値の和集合, [(原文の綴り, casefold)]]
    seen = set()
    for evidence in current_generation_evidences(seed):
        if not (isinstance(evidence, dict) and evidence.get("source") == "assistant"
                and isinstance(evidence.get("span"), str) and evidence.get("span")):
            continue
        if evidence["span"] in seen:
            continue
        seen.add(evidence["span"])
        if not (set(_SPA_VALUE.findall(sansho._n(evidence["span"]).casefold())) & allowed):
            continue   # 値を 1 つも言わない span は切らない
        n, pieces = _sentence_pieces(evidence["span"])
        for lo, hi, question in pieces:
            if question:
                continue
            for a, b in _clause_spans(n, lo, hi, "、,・"):
                clause = n[a:b].casefold()
                # 値の候補の位置は句ごとに 1 度だけ取る。「と」ごとの判定は位置の比較 (bisect) だけ (§3.2、費用は句の長さに比例)。
                hits = [(m.start(), m.group()) for m in _SPA_VALUE.finditer(clause) if m.group() in allowed]
                if not hits:
                    continue
                starts = [h[0] for h in hits]
                cuts = [0]   # 片の始まり。「と」の後ろ (j + 1) を足していく
                j = clause.find("と")
                while j >= 0:
                    i = bisect.bisect_left(starts, cuts[-1])
                    if i < len(starts) and starts[i] < j and bisect.bisect_right(starts, j) < len(starts):
                        cuts.append(j + 1)   # 左の片と右の残りの両方に値があるときだけ切る
                    j = clause.find("と", j + 1)
                ends = [c - 1 for c in cuts[1:]] + [len(clause)]   # 片の終わり (切った「と」の位置)
                local = []   # 句の中で値を共有する片を 1 つの事にまとめる (句ごとに 1 度だけ全体へ足す)
                for lo_c, end_c in zip(cuts, ends):
                    lo_i = bisect.bisect_left(starts, lo_c)
                    hi_i = bisect.bisect_left(starts, end_c)
                    key = {hits[x][1] for x in range(lo_i, hi_i)}
                    if not key:
                        continue
                    for g in [g for g in local if g & key]:
                        key |= g
                        local.remove(g)
                    local.append(key)
                for key in local:
                    merged = [set(key), [(n[a:b], clause)]]
                    for g in [g for g in groups if g[0] & key]:
                        merged[0] |= g[0]
                        merged[1] = g[1] + merged[1]
                        groups.remove(g)
                    groups.append(merged)
    if len(groups) < 2:
        return None
    values = set().union(*(g[0] for g in groups))
    for evidence in seed.get("evidences") or []:
        if _is_user_span_evidence(evidence):
            said = sansho._n(evidence["span"]).casefold()
            if any(_spa_value_in(v, said) for v in values):
                return None
    return groups


def _spa_groups(seed):
    """SPA の入口の引く順。縁の道が成分を返せば `(成分, False)`、None なら span の道で `(成分, True)`、どちらも None なら None。"""
    g = _ratified_components(seed)
    if g is not None:
        return g, False
    g = _ratified_components_by_span(seed)
    if g is not None:
        return g, True
    return None


def _untouched_ratified_value(seed, touched_text):
    """SPA (#6, spec 2026-11-28-partial-replace-approved-design §3.2)。user が値を言っていない 依他起 の 決定 (承認の対の種子など) の
    部分交代の門。値 = 数字を含む縁 (`_VD_DIGIT`)。旧い種子の assistant の span (全世代) を文・句 (「、」「,」、桁区切りの `,` は除く) に切り、
    値の縁を共有する句の成分が 2 つ以上あり、新しい言 `touched_text` (str か、呼ぶと str を返す関数。成分が 2 つ未満なら呼ばない) が
    名指さない値の成分があれば、その最初の句の `sansho._n` 済みの綴りを返す。無ければ None。純関数・何も書かない。
    入口 (どれかが偽なら None): kind 決定 ∧ 依他起 ∧ user の span がある ∧ 値の縁が 2 つ以上 ∧ どの user の span (全文) も値を言っていない。
    疑の文は句にしない。提案の自称は読まない。照合は `sansho._n` + casefold の部分一致。
    入口は縁の道 (上) を先に引き、None のときだけ span の道 (`_ratified_components_by_span`、数字の境で照合) で補う (spec 2026-11-28-spa-entry-by-span-design)。"""
    sg = _spa_groups(seed)
    if sg is None:
        return None
    return _first_untouched_component(sg[0], touched_text, by_span=sg[1])


def _first_untouched_component(groups, touched_text, by_span=False):
    """SPA の (b) 段: (a) の成分のうち、`touched_text` が値を名指さない最初の成分の最初の句。groups が None なら None。
    `by_span` が真 (span の道の成分) なら数字の境で照合し、偽なら部分一致。"""
    if groups is None:
        return None
    if callable(touched_text):
        touched_text = touched_text()
    touched = (touched_text or "").casefold()
    for words, members in groups:
        if by_span:
            named = any(_spa_value_in(w, touched) for w in words)
        else:
            named = any(w in touched for w in words)
        if not named:
            return members[0][0]
    return None


def _vd_conds(conds):
    """VD の縁の前計算 (#3)。戻り値 `(鍵の集合, [(保存の綴り, 鍵, 照合形)])`。後者は鍵が ASCII 数字を含む縁だけ (縁の順)。
    鍵 = `_cond_key`、照合形 = `sansho._n` + casefold。str でない縁・鍵が空の縁は除く。"""
    keys = set()
    digits = []
    for c in conds if isinstance(conds, (list, tuple)) else ():
        if not isinstance(c, str):
            continue
        key = _cond_key(c)
        if not key:
            continue
        keys.add(key)
        if _VD_DIGIT.search(key):
            digits.append((c, key, sansho._n(c).casefold()))
    return keys, digits


def _vd_texts(said_texts, user_texts):
    """VD の本文の前計算 (#3)。戻り値 `(said の照合形の列, user の照合形の列, said を 1 つずつ文に切った問いでない文の照合形の列)`。"""
    said, user, units = [], [], []
    for t in said_texts:
        n, pieces = _sentence_pieces(t)
        said.append(sansho._n(t).casefold())
        units.extend(n[lo:hi].casefold() for lo, hi, question in pieces if not question)
    for t in user_texts:
        user.append(sansho._n(t).casefold())
    return said, user, units


def _vd_core(old, new, texts):
    """VD の本体 (#3, spec 2026-11-28-value-conflict-merge-design §3.2)。`old` / `new` = `_vd_conds` の戻り値、`texts` = `_vd_texts` の戻り値。
    C = 新の縁のうち 鍵が旧の鍵に無く・数字を含み・said に在るもの。O = 旧の縁のうち数字を含むもの。どちらかが空なら []。
    (a') 旧の数字の縁 (O) のどれかを user の本文が言っていなければ C 全体 (黙った交代)。
    (b) そうでなければ、問いでない文のうち O の縁が C の縁より前に出る文 (「旧 から 新」の向き) があれば、その C (名指しの交代)。
    純関数で何も書かない。`_value_divergence` の戻り値は C の保存の綴り (新の縁の順)。"""
    old_keys, old_digits = old
    new_keys, new_digits = new
    said, user, units = texts
    if not old_digits or not new_digits:
        return []
    cands = []
    seen = set()
    for spelling, key, folded in new_digits:
        if key in old_keys or key in seen:
            continue
        if any(folded in t for t in said):
            seen.add(key)
            cands.append((spelling, key, folded))
    if not cands:
        return []
    if any(not any(o_folded in t for t in user) for _s, _k, o_folded in old_digits):
        return [c[0] for c in cands]
    hit = []
    for spelling, key, folded in cands:
        for u in units:
            j = u.rfind(folded)
            if j < 0:
                continue
            if any(0 <= u.find(o_folded) < j for _s, o_key, o_folded in old_digits if o_key != key):
                hit.append(spelling)
                break
    return hit


def _value_divergence(old_conds, new_conds, said_texts, user_texts):
    """VD (#3): 旧い種子の縁 `old_conds` と提案の縁 `new_conds` の値 (数字を含む縁) の食い違い。当たった新の縁の列 (無ければ [])。
    `said_texts` = 提案の 圓成實 の span の疑の文を除いた残り、`user_texts` = 同じ span の逐語。判定は `_vd_core`。純関数。"""
    return _vd_core(_vd_conds(old_conds), _vd_conds(new_conds), _vd_texts(said_texts, user_texts))


def doubt_judgement(seed, shown=()):
    """決定 の種子の縁を、user の全 span の疑の文で分ける。戻り値 `(only, keep_summary)`。
    spec 2026-10-30-doubt-in-decision-summary §7 (#120)。読み時の派生・純関数で、何も書かない (不変条件 2・4)。
    `manas` の ①・③ が札「一部問い」を立てる唯一の根拠 (`seed_kind(seed)` が 決定 で user の span を持つ種子だけ)。
    読むのは種子の **全** user span (`has_user_span` と同じ見方の `source == "user"`。assistant の span は読まない)。
    各 span に `_sentence_pieces` を当て、疑の文 (文末の記号列に ？/? を含む文) と、それを除いた残りに分ける
    (`_remainder_from_offset(n, n, pieces, 0)`。`window` を使わない = `recall` は ledger を読まない。種子ごとに 1 回だけ回す)。
    照合は `sansho._n` + casefold (`_decision_form_in_grounded_spans` と同じ)。空白だけの縁は数えず、綴り違いだけの
    重複した縁は最初の 1 つだけ数える。
    - `only` (D) = 問いのみの縁: どれかの user span の **疑の文** に現れ (文を跨いだ一致は数えない)、かつ どの user span の
      残りにも現れない縁。`conditions` の順・seed の綴り。LLM が `?` を切った span では疑の文が無いので立たない (既知の限界)。
    - S = 問いのみでない縁: どれかの user span の残りに現れる縁 (どの span にも現れない縁は入れない)。
    - `keep_summary` = D があり、かつ S のうち **描く逐語 `shown`** (user の evidence の list。manas が描く最新の接地往復の
      span) の残りに現れない縁が 1 語以上ある。要約を外すと断定の部分が行から消えるときだけ True (§7 追補)。
      `shown` は同じ `seed["evidences"]` の項目 (同一の object) で渡す。
    近道: どの user span にも疑の字 (`_QUESTION_SOURCE_CHARS`) が無ければ文に切らず `([], False)` を返す (値は同じ。全文の規律は保つ)。"""
    if not isinstance(seed, dict) or seed_kind(seed) != "決定" or not has_user_span(seed):
        return [], False
    conditions = seed.get("conditions")
    if not isinstance(conditions, (list, tuple)):
        return [], False
    user_evidences = [e for e in seed.get("evidences") or [] if has_user_span({"evidences": [e]})]
    if not any(_may_have_question(e["span"]) for e in user_evidences):
        return [], False   # 全 user span に疑の字が 1 つも無い = 疑の文が無い (近道。1 本でも在れば下で全 span を切る)
    shown_ids = {id(e) for e in shown or ()}
    questions = []       # 各 user span の疑の文 (正規化済み・casefold。文は "\n" でつなぐ = 縁が文を跨いで一致しない)
    remainders = []      # 各 user span の疑の文を除いた残り (casefold)
    shown_remainders = []
    for evidence in user_evidences:
        n, pieces = _sentence_pieces(evidence["span"])
        questions.append("\n".join(n[lo:hi] for lo, hi, question in pieces if question).casefold())
        remainder = _remainder_from_offset(n, n, pieces, 0).casefold()
        remainders.append(remainder)
        if id(evidence) in shown_ids:
            shown_remainders.append(remainder)
    only = []
    outside_shown = False   # S の縁で、描く逐語の疑の文の外に無いものがあるか
    seen = set()
    for condition in conditions:
        if not isinstance(condition, str):
            continue
        folded = sansho._n(condition).casefold()
        if not folded.strip() or folded in seen:
            continue
        seen.add(folded)
        if any(folded in text for text in remainders):
            if not any(folded in text for text in shown_remainders):
                outside_shown = True
        elif any(folded in text for text in questions):
            only.append(condition)
    return only, bool(only) and outside_shown


def conjecture_only(seed, shown=()):
    """#121 A' (spec 2026-11-07-tentative-preference-design §7): 決定 の描く逐語 `shown` (user の evidence の列) が推量だけか。
    読み時の派生・純関数 (ledger を読まない・何も書かない)。各 span を `_sentence_pieces` で文に切り、疑の文を除く。
    (a) 文末 (末尾の 。.!！」 と空白を外して casefold) が推量の印で終わる文が 1 つ以上あり、
    (b) 縁 (`sansho._n` + casefold) を含み推量の印で終わらない文が 1 つも無いとき真。kind が 決定 以外は False。
    近道: 推量の印がどの逐語の `sansho._n(..).casefold()` にも部分文字列として無ければ、文に切らず False (値は同じ)。"""
    if not isinstance(seed, dict) or seed_kind(seed) != "決定":
        return False
    conditions = seed.get("conditions")
    folded = []
    if isinstance(conditions, (list, tuple)):
        for c in conditions:
            if isinstance(c, str):
                f = sansho._n(c).casefold()
                if f.strip():
                    folded.append(f)
    spans = [e for e in shown or () if isinstance(e, dict) and isinstance(e.get("span"), str)]
    if not any(_may_hold_conjecture(sansho._n(e["span"]).casefold()) for e in spans):
        return False   # 推量の印がどの逐語にも無い (近道。在れば下で全文を切る)
    conjectured = False
    for evidence in spans:
        n, pieces = _sentence_pieces(evidence["span"])
        for lo, hi, question in pieces:
            if question:
                continue
            sentence = n[lo:hi].rstrip("。.!！」 ")
            if _ends_with_marker(sentence, CONJECTURE_MARKERS) or _has_marker(sentence, CONJECTURE_IN_SENTENCE_MARKERS):
                conjectured = True
            elif any(f in sentence.casefold() for f in folded):
                return False
    return conjectured


def _approval_span_restates(span, conditions):
    """承認の span が種子の縁を言い直しているか (T5 (a)・spec §7.1)。span の疑の文を除いた残りから承認の語を取り除いた後に、縁
    (`sansho._n` + casefold・空白だけは除く) が部分一致すれば真。承認の語を先に取り除くのは、縁が承認の語の一部 (縁「推奨」と span「推奨でGO」) の場合のため。
    取り除き方は `_is_approval_text` と同じ (`_strip_approval_words`。相伴語「ok」も一緒に除くので、縁「OK」の種子で「推奨でOK」を言い直しと読まない・R7)。"""
    conds = [sansho._n(c).casefold() for c in (conditions if isinstance(conditions, (list, tuple)) else []) if isinstance(c, str)]
    conds = [c for c in conds if c.strip()]
    if not conds:
        return False
    rest = _strip_approval_words(_non_question_remainder(span if isinstance(span, str) else ""))
    return any(c in rest for c in conds)


def approval_only(seed):
    """承認の対の 決定 の種子か (spec 2026-11-27-ratified-decision-design §3.5・T3 の描画が使う)。読み時の派生・純関数 (evidences だけを読み、何も書かない)。
    kind が 決定 で、sansho が 依他起 で (圓成實 は対象外 = 受領書の fixture #36 の形)、source == "assistant" で span が空でない str の evidence があり、
    種子の全 user span (`_is_user_span_evidence`) が 1 本以上あって、どれも承認で (`_is_approval_text` か `_approval_text_with_rest` (縁 = 種子の縁)・Issue #25)、かつ種子の縁を言い直していない (`_approval_span_restates`・T5 (a)) とき真。
    承認の対は言い直しの無い許可だけを受けるので、中身のある user の span を 1 本でも持つ種子は偽。"""
    if not isinstance(seed, dict) or seed_kind(seed) != "決定" or seed.get("sansho") != "依他起":
        return False
    evidences = seed.get("evidences")
    if not isinstance(evidences, (list, tuple)):
        return False
    conds = [sansho._n(c).casefold() for c in (seed.get("conditions") if isinstance(seed.get("conditions"), (list, tuple)) else []) if isinstance(c, str)]
    conds = [c for c in conds if c.strip()]   # `_approval_pair` と同じ形 (正規化・casefold・空白だけは除く)
    assistant = False
    users = False
    for e in evidences:
        if _is_user_span_evidence(e):
            if not (_is_approval_text(e["span"]) or _approval_text_with_rest(e["span"], conds)) or _approval_span_restates(e["span"], seed.get("conditions")):
                return False
            users = True
        elif isinstance(e, dict) and e.get("source") == "assistant" and isinstance(e.get("span"), str) and e["span"]:
            assistant = True
    return assistant and users


_ASCII_RUN = re.compile(r"[0-9a-z]+")


def _ascii_runs(text):
    """`sansho._n` + casefold した text の ASCII 英数字の極大の連なり (`[0-9a-z]+`) の集合 (R' e6・e7、spec 2026-11-27-request-span-reinforce-design §8.2)。
    連どうしは一致で比べる (`3` と `30` は別)。str でなければ空。"""
    if not isinstance(text, str):
        return set()
    return set(_ASCII_RUN.findall(sansho._n(text).casefold()))


# `_RUN_FIND` (recall の道。変えない) の 2 つ目の組と同じ字の範囲 (カタカナ・長音・々・漢字)。`_mask_conditions` の非 ASCII の境に使う。
_MASK_WIDE_CHAR = re.compile(r"[ァ-ヺー-ヿ々㐀-䶿一-鿿]")


def _mask_conditions(text_n, keys_n):
    """R' e6 (spec 2026-11-27-request-span-reinforce-design §8.11.3): 正規化済みの本文 text_n の中の、縁 (正規化済み) の出現を同じ長さの空白に置き換えた文字列。
    出現は塗る前の text_n で決める (縁の順に依らない)。縁が別の名の一部としてしか現れない箇所は塗らない = 縁の最初・最後の字が ASCII 英数字なら外側の隣が
    ASCII 英数字でないこと、非 ASCII の組 (`_MASK_WIDE_CHAR`) の字なら外側の隣がその組の字でないこと。純関数。"""
    out = list(text_n)
    for k in keys_n:
        if not k:
            continue
        start = 0
        while True:
            i = text_n.find(k, start)
            if i < 0:
                break
            j = i + len(k)
            ok = True
            if _ASCII_RUN.match(k[0]) and i > 0 and _ASCII_RUN.match(text_n[i - 1]):
                ok = False
            if _ASCII_RUN.match(k[-1]) and j < len(text_n) and _ASCII_RUN.match(text_n[j]):
                ok = False
            if _MASK_WIDE_CHAR.match(k[0]) and i > 0 and _MASK_WIDE_CHAR.match(text_n[i - 1]):
                ok = False
            if _MASK_WIDE_CHAR.match(k[-1]) and j < len(text_n) and _MASK_WIDE_CHAR.match(text_n[j]):
                ok = False
            if ok:
                for q in range(i, j):
                    out[q] = " "
            start = i + 1
    return "".join(out)


def _injected_echo_values(seed, spans, grounded, window=None, content=None):
    """R' (Issue #1, spec 2026-11-27-request-span-reinforce-design §3.3・§8.2) の述語 E' の純関数部 (e2〜e8。注入 e1 は呼び手が見る)。
    種子 S の保存された縁 K、user の span の疑の文を除いた残り U、assistant の span A (すべて `sansho._n` + casefold、部分一致) で、
    e2 K が空でなく、どの縁も U か A に在る (span 全体が S を言う) / e3 V = A に在って U に無い縁が空でない (値は assistant の言だけ) /
    e4 ゲートの接地した縁がどれも K か A に在る (利用者の言が S にも答えにも無い縁を持ち込まない) /
    e7 V のどの縁も ASCII の連を 1 つ以上持つ (持たない縁があれば値の交代を見分けられないので止めない) /
    e6 利用者の span の全文 (疑の文も含む) と assistant の span の全文から、それぞれ S の縁 (数字だけの縁を除く、§8.13) の出現を塗って (`_mask_conditions`) 残った ASCII の連が、
    両側に共通して在る (在れば S の縁の外で 2 人が同じことを言った = 利用者は新しいことを言っている。連の引き算はしない・S の content・evidences は読まない、§8.11) /
    e8 数字を含む S の縁が U に在る (利用者が値 (や数字つきの題) を言っている。縁に 2 つの値を持つ種子の値の交代を止めない、§8.12) /
    e5 V のどの縁も content (植える内容) に部分一致で在る (値を替える提案を止めない。content が str でなければ偽)。
    立たなければ []、立てば V (S の縁の保存の綴り・種子の順)。何も書かない。"""
    def fold(text):
        return sansho._n(text).casefold()

    keys = [(c, fold(c)) for c in seed_conditions(seed)]
    keys = [(c, k) for c, k in keys if k.strip()]
    if not keys:
        return []
    remainders_of = _span_remainders_fn(window)
    user_texts = []
    asst_texts = []
    for sp in spans or ():
        text = _span_text(sp)
        if text is None:
            continue
        if isinstance(sp, dict) and sp.get("sansho") == "圓成實":
            user_texts.extend(r.casefold() for r in remainders_of(sp))
        else:
            asst_texts.append(fold(text))
    if not all(any(k in t for t in user_texts + asst_texts) for _, k in keys):
        return []
    values = [c for c, k in keys if any(k in t for t in asst_texts) and not any(k in t for t in user_texts)]
    if not values:
        return []
    own = {k for _, k in keys}
    for g in grounded or ():
        if not isinstance(g, str):
            continue
        gk = fold(g)
        if gk.strip() and gk not in own and not any(gk in t for t in asst_texts):
            return []
    # e7
    if not all(_ascii_runs(c) for c in values):
        return []
    # e6 (§8.11.3): 両側の全文 (疑の文を除かない) から S の縁の出現を塗り、残った ASCII の連が両側に共通して在れば止めない。
    # 数字だけの縁 (`3`・`000`) は塗らない (§8.13 裁定 (a)): 塗ると、新しい値が縁の区切られた並びだけで書ける形 (縁 [3, 3.11] に「3.3」) が消える。
    keys_n = [k for _, k in keys if not re.fullmatch(r"[0-9]+", k.strip())]
    user_runs = set()
    asst_runs = set()
    for sp in spans or ():
        text = _span_text(sp)
        if text is None:
            continue
        runs = set(_ASCII_RUN.findall(_mask_conditions(fold(text), keys_n)))   # 塗った後に正規化をかけ直さない (空白が消えて連が繋がるため)
        if isinstance(sp, dict) and sp.get("sansho") == "圓成實":
            user_runs |= runs
        else:
            asst_runs |= runs
    if user_runs & asst_runs:
        return []
    # e8 (§8.12): 数字を含む S の縁が U に在れば止めない
    if any(re.search(r"[0-9]", k) and any(k in t for t in user_texts) for _, k in keys):
        return []
    # e5
    if not isinstance(content, str):
        return []
    folded_content = sansho._n(content).strip().casefold()
    if not all(sansho._n(c).casefold() in folded_content for c in values):
        return []
    return values


def doubt_only_conditions(seed):
    """`doubt_judgement(seed)[0]`: 決定 の縁のうち問いの文にしか無いもの (conditions の順・seed の綴り、無ければ `[]`)。"""
    return doubt_judgement(seed)[0]


def _span_seats(span_result, window, seats):
    """ゲートが付けた class でこの span が接地するすべての往復の座の集合 (#145)。`classify_sansho` と同じ照合。"""
    return frozenset(
        seats[i]
        for i, t in enumerate(window)
        if sansho.classify_sansho(span_result["span"], t.user_text, t.assistant_text) == span_result["sansho"]
    )


def _main_seat(span_results, window, seats):
    """X2b の主の座: user (圓成實) の span が接地した最も後の往復の座、無ければ span が接地した最も後の往復の座。"""
    users = [r for r in span_results if r["sansho"] == "圓成實"]
    pool = users or span_results
    latest = max(
        i
        for r in pool
        for i, t in enumerate(window)
        if sansho.classify_sansho(r["span"], t.user_text, t.assistant_text) == r["sansho"]
    )
    return seats[latest]


def _resolve_kind(proposal, grounded_spans=(), conditions=(), window=None, allow_promotion=True, session_by_turn=None):
    """形の検査 (spec §4.3)。戻り値 (kind, note): kind が None なら却下 (note が理由)。
    note は読み替えが起きたときの注記 (無ければ None)。`sansho.py` には触れない。
    決定 は 圓成實 と判定された span (`grounded_spans`・`sansho._n` 済みで照合) に (i) 却下側の印、または
    (ii) 断定の形 (提案の縁 `conditions` の 1 語以上を含み、好みの印を含まない span) を要求する。(ii) は span の
    **疑の文** (窓の user の本文を文に分けたとき文末の記号列に ？/? を含む文) を除いた残りで判定する (spec 同 §7「疑の文の
    除外」。(i) も同じ残りに当てる = H8 spec 2026-11-27-reject-marker-outside-doubt)。content の却下側の印は要らない (旧「両側必須」§11.6 / twin-seed-index spec §3.2 / 2026-10-30 spec §7 H は
    2026-10-30-decision-without-rejection §7 U で改訂)。どちらも無ければ 性向。content の好みの印の検査は残る。
    どちらも無くても、承認の対 (`_approval_pair`・note = `APPROVAL_PAIR_NOTE`) か、題を借りた形 (`_decision_form_how` の "borrowed"・note = `TOPIC_BORROWED_NOTE`) が
    在れば 決定 のまま (題の規則・spec 2026-12-16-topic-rule-design・2026-12-24-topic-in-same-utterance-design: 縁が引用の問いの部分、同じ発言の本文、またはその言が答えている本文に在り、残りは空でなく好みの印が無い。
    承認の語・「ok」・保留を引用に含む言は借りない。引用が接地した往復の user の本文全体も見る = §7.6 の 1。前の本文は同じ project の往復に限る = §7.6 の 3。詳細は `_decision_form_how`)。
判定の順は 直 → 承認の対 → 借りた形で、`session_by_turn` は題の本文と承認の対の座。
    既定 `grounded_spans=()` は「圓成實 の引用なし」= 決定 は 性向 に落ちる。判定の無い str 項目は 圓成實 と見なさない。
    `conditions` の既定 `()` は (ii) が成り立たない (= 却下側の印だけが頼り)。呼び出し側は
    `decision["grounded_conditions"]` を渡す。`window` = ゲートが判定した窓 (呼び出し側は評価に使った窓をそのまま
    渡す)。span が接地した往復と同じ project の user の本文のどれかで疑の文の外に出る span は (ii) を満たしうる (別 project の本文は読まない。詳細は `_decision_form_how`)。既定 None は span 自身を文に分ける。
    `grounded_spans` の要素は str か `evaluate_proposal` の span dict (`span`/`sansho`/`turn_index`)。
    回避策 の形の検査 (`_workaround_form_note`) は dict の 判定 を要するので、str だけだと 性向 に落ちる。
    #117: 申告が 性向 (欄の字面。欄なし・落とした 決定/回避策 は対象外) で `allow_promotion` なら `_promote_disposition`
    (人の置き換え `replacement_for` / `plant_precheck` は False)。"""
    raw = proposal.get("kind") if isinstance(proposal, dict) else None
    if raw is None:
        return DEFAULT_KIND, None
    if kind_spec(raw) is None:
        return None, "kind {!r} は VALID_KINDS に無いため却下".format(raw)
    content = proposal.get("content") or ""
    form_note = None
    if raw == "決定":
        # 順は 直に言った形 → 承認の対 → 題を借りた形 (直・対の注記は変えない)
        how = _decision_form_how(grounded_spans, conditions, window, session_by_turn)
        if how != "direct":
            if _approval_pair(grounded_spans, conditions, window, session_by_turn) is not None:
                form_note = APPROVAL_PAIR_NOTE
            elif how == "borrowed":
                form_note = TOPIC_BORROWED_NOTE
            else:
                return DEFAULT_KIND, "決定 に 圓成實 の引用の却下側の印も断定の形も無いため 性向 として受理"
    if raw == "回避策" and not _has_marker(content, WORKAROUND_CAUSE_MARKERS):
        return DEFAULT_KIND, "回避策 に原因の印が無いため 性向 として受理"
    if raw == "回避策":
        form_note = _workaround_form_note(grounded_spans, window)
        if form_note:
            return DEFAULT_KIND, form_note
    spec = kind_spec(raw)
    if spec.form_rule is not None:
        rule_note = spec.form_rule(grounded_spans, window)
        if isinstance(rule_note, str):
            return DEFAULT_KIND, rule_note
    if raw != DEFAULT_KIND and _has_preference_suffix(content):
        return DEFAULT_KIND, "{} の文末が好みの形のため 性向 として受理".format(raw)
    if raw == DEFAULT_KIND and allow_promotion:
        return _promote_disposition(content, grounded_spans, conditions, window)
    return raw, form_note


def _promote_disposition(content, grounded_spans, conditions, window):
    """#117 (KP2a+b + KP6): 申告が 性向 (kind 欄の字面) のときだけ。全 span が 圓成實 (str は数えない・空は不可) で、
    content の文末が好みの形でなく、(a) 圓成實 の span の疑の文を除いた残りに却下側の印 (H8。好みの印の守りは span 全体)、または (b) 1 本の残り (疑の文を除く) に縁があり好みの印が
    無い (= 決定 の存続条件 (ii)) うえ文末に `decision_assert` の印 → 決定 に昇格 (昇格 ⊆ 決定 の存続)。
    印が無く (ii) の縁の条件だけ成り立つときは kind を変えず注記だけ (KP6・頻度を数える)。"""
    spans = list(grounded_spans or ())
    if not spans or not all(isinstance(sp, dict) and sp.get("sansho") == "圓成實" for sp in spans):
        return DEFAULT_KIND, None
    if _has_preference_suffix(content):
        return DEFAULT_KIND, None
    if _self_stated_workaround(spans, window):   # W1 (#134): KP (決定 への上げ) より先。content の原因の印は見ない
        return "回避策", SELF_STATED_WORKAROUND_NOTE
    conds = [sansho._n(c).casefold() for c in (conditions if isinstance(conditions, (list, tuple)) else []) if isinstance(c, str)]
    conds = [c for c in conds if c.strip()]
    remainders_of = _span_remainders_fn(window)
    form = False
    for sp in spans:
        n_span = sansho._n(_span_text(sp) or "")
        if _has_marker(n_span, USER_CORRECTION_MARKERS):
            continue   # 訂正の印のある span は 決定 へ上げない (spec §5.2・(a)(b) とも)
        # (a) は 決定 の (i) と同じ、疑の文を除いた残りの却下の印 (H8)。ただし昇格は申告の上げなので、同じ span (全体) に
        # 好みの印があれば上げない (e1 #5「採らない」+「使いたい」・spec §5.2。決定 の存続より狭い = 昇格 ⊆ 存続)。
        remainders = remainders_of(sp)
        if any(_has_marker(r, DECISION_REJECT_MARKERS) for r in remainders) and not _has_marker(n_span, PREFERENCE_SUFFIXES):
            return "決定", PROMOTION_NOTE
        for r in remainders:
            folded = r.casefold()
            if any(c in folded for c in conds) and not _has_marker(r, PREFERENCE_SUFFIXES):
                form = True
                if _has_decision_assert_final(r):
                    return "決定", PROMOTION_NOTE
    if form:
        return DEFAULT_KIND, "性向 の申告に 決定 の形あり (読み替えない)"
    return DEFAULT_KIND, None


def _window_project(window, turn_indexes):
    """接地した往復の project 集合から種子の project を決める (spec §4.2)。
    戻り値 ("ok", project) か ("reject", reason)。"""
    projects = {getattr(window[i], "project", None) for i in turn_indexes}
    projects = {p if isinstance(p, str) else None for p in projects}
    if len(projects) > 1:
        return "reject", "project 跨ぎ ({} 種類) のため却下".format(len(projects))
    return "ok", next(iter(projects)) if projects else None


def _kind_rank(kind):
    try:
        return VALID_KINDS.index(kind)
    except ValueError:
        return len(VALID_KINDS)


def _index_sort_key(seed):
    """索引の並び = kind → クラス → 強度降順 (spec §6.3)。"""
    return (_kind_rank(_seed_kind(seed)),) + sansho.sansho_sort_key(seed)


_RUN_FIND = re.compile(r"[0-9a-z_\-./]+|[\u30a1-\u30fa\u30fc-\u30ff\u3005\u3400-\u4dbf\u4e00-\u9fff]+")


def _run_groups(text):
    """`sansho._n(..).lower()` した本文から、ASCII の組 `[0-9a-z_./-]+` と非 ASCII の組 (カタカナ (中黒 ・ U+30FB と ゠ U+30A0 は区切り)・々・CJK 拡張 A・漢字)
    の最長一致を別々に取り出した list (字の種類の境でも切る。両端の strip 前)。"""
    return _RUN_FIND.findall(sansho._n(text).lower())


_RUN_INNER_SEPARATORS = "_-./"   # ASCII の組 (`_RUN_FIND` の `[0-9a-z_\-./]`) のうち ASCII 英数字でない字 (= 片の中の語頭の境)
_SCAN_CHARS_PER_OP = 256   # 片を `in` で走査する費用の単位 (256 字 = Python の 1 手。実測 289〜540 字)。語頭から引く枝との比較にだけ使う
_RUN_SEP_CLASS = "[" + re.escape(_RUN_INNER_SEPARATORS) + "]"   # `_RUN_INNER_SEPARATORS` から作る (片方だけ変えてずれないように)
_RUN_SEP_RE = re.compile(_RUN_SEP_CLASS)
_RUN_SEP_SPLIT = re.compile(_RUN_SEP_CLASS + "+")


_ASCII_WORD_RUN = re.compile(r"[0-9a-z]+")   # 片の中の英数字の語 (位置つき)


class _RunIndex(typing.NamedTuple):
    """入力の連なり (`_input_runs`) の索引 (1 回の想起の中だけの局所の値・保存しない、不変条件 4)。鍵は片から部分文字列を引くための
    必要条件で、当たりかどうかは最後に `runs` の集合か今と同じ走査で決める (設計書 2026-11-25-long-input-recall-cost §4.1)。"""
    runs: frozenset
    lengths: tuple         # 連なりの長さの異なり (昇順)
    plain: frozenset       # 区切りを含まない ASCII の連なり
    plain_lengths: dict    # 先頭 3 字 -> 長さの昇順
    sep: frozenset         # 区切り入りの ASCII の連なり
    sep_lengths: dict      # 最初の語 -> 長さの昇順
    wide: frozenset        # 非 ASCII の連なり
    wide_lengths: dict     # 先頭 2 字 -> 長さの昇順


def _run_index(runs):
    """`runs` (`_input_runs` の集合) から `_RunIndex` を作る (純粋)。
    前提: `runs` は `_input_runs` の出力であること (ASCII の連なりは 3 字以上で最初の字が ASCII 英数字、数字だけでない・
    非 ASCII の連なりは 2 字以上)。鍵 (区切りなしは先頭 3 字、区切り入りは最初の語 (先頭が ASCII 英数字であることが前提)、
    非 ASCII は先頭 2 字) はこの前提で切るので、手で作った `runs` を渡すと、`_index_relevance` の値が素朴な定義
    (連なりごとに、ASCII なら `_ascii_run_at_word_start`、非 ASCII なら部分文字列として、span の片へ当てる = `_index_relevance` の
    現前の規則) と分かれうる。例: 2 字の `ab` は、鍵が先頭 3 字なので片 `abc` の鍵 `abc` に当たらず分かれる (長さの前提)。
    `/` から始まる `/ab/cd` は、最初の語が空文字列 `""` になり、片の語 (英数字の並び) の鍵に空文字列は決して無いので当たらず分かれる
    (先頭の前提)。実行時には検査しない (呼び手は `_input_runs` を渡す)。"""
    plain, sep, wide = set(), set(), set()
    plain_lengths, sep_lengths, wide_lengths = {}, {}, {}
    for r in runs:
        if ord(r[0]) >= 128:
            wide.add(r)
            wide_lengths.setdefault(r[:2], set()).add(len(r))
            continue
        if _RUN_SEP_RE.search(r):
            sep.add(r)
            sep_lengths.setdefault(_RUN_SEP_SPLIT.split(r, 1)[0], set()).add(len(r))
        else:
            plain.add(r)
            plain_lengths.setdefault(r[:3], set()).add(len(r))
    return _RunIndex(
        runs=frozenset(runs),
        lengths=tuple(sorted({len(r) for r in runs})),
        plain=frozenset(plain),
        plain_lengths={k: tuple(sorted(v)) for k, v in plain_lengths.items()},
        sep=frozenset(sep),
        sep_lengths={k: tuple(sorted(v)) for k, v in sep_lengths.items()},
        wide=frozenset(wide),
        wide_lengths={k: tuple(sorted(v)) for k, v in wide_lengths.items()},
    )


def _ascii_run_at_word_start(run, piece):
    """ASCII の連なり `run` (`_input_runs` の ASCII の連なり = 最初の字は ASCII 英数字・3 字以上) が、ASCII の片 `piece`
    (`_run_groups` の ASCII の組) の位置 0 か `_RUN_INNER_SEPARATORS` の字の直後に現れるとき真 (純粋・正規表現なし)。
    この前提の下で `_occurs_as_word(run, piece)` と同じ値 (語頭の境だけ・T2、設計書 2026-11-25-recall-capacity §6.2)。"""
    if piece.startswith(run):
        return True
    return any((sep + run) in piece for sep in _RUN_INNER_SEPARATORS)


def _input_runs(text):
    """入力の「連なり」の集合 (純粋)。`_run_groups` の各組の両端の `-./_` を落とし、空は捨て、ASCII の組は 3 字以上かつ
    数字だけでないもの、非 ASCII の組は 2 字以上のものだけ残す。str でなければ空集合 (index-reach spec §7、#106)。"""
    runs = set()
    if not isinstance(text, str):
        return runs
    for group in _run_groups(text):
        if ord(group[0]) < 128:
            group = group.strip("-./_")
            if len(group) >= 3 and not group.isdigit():
                runs.add(group)
        elif len(group) >= 2:
            runs.add(group)
    return runs


def _is_user_span_evidence(evidence):
    """user 接地の span (`source == "user"` で span が空でない str の dict)。`has_user_span` と共有する述語。"""
    return (
        isinstance(evidence, dict) and evidence.get("source") == "user"
        and isinstance(evidence.get("span"), str) and bool(evidence.get("span"))
    )


def _without_approval(text):
    """③ の関わりで測る本文: 承認だけの言 (`_is_approval_text`) なら承認の語を除いた残り、それ以外は text のまま (str でないものもそのまま)。
    入力と種子の user の span の両側に当てる (spec 2026-12-23-index-relevance-design R1)。純関数。
    除いた所には「。」を置き、前後の語が 1 つの連なりにならないようにする (空白や改行は `sansho._n` が CJK の字の隣で落とすので使えない)。"""
    return _strip_approval_words(sansho._n(text), sep="。") if _is_approval_text(text) else text


def _index_relevance(seed, runs, lengths=None, index=None):
    """索引の「今の入力との関わり」(純粋・大きいほど関わる)。`runs` (= `_input_runs`) のうち、種子の user の span
    (`_is_user_span_evidence`。承認だけの言は `_without_approval` の残り) か縁 (`seed_conditions`) のどれかに「現前」するものの
    字数の和 (同じ連なりは 1 回。spec 2026-12-23-index-relevance-design R1)。現前 =
    非 ASCII の連なりは部分文字列として在ること、ASCII の連なりは本文の片の語頭 (片の先頭か `-./_` の直後) に在ること
    (8d・T2。`_occurs_as_word` と同じ規則で、右は見ない)。assistant の span と content は読まない。kind・クラスによる例外は無い。`runs` が空なら 0。
    `index` は呼び手が 1 回の想起で 1 度だけ `_run_index(runs)` で作って渡す (`runs` は `_input_runs` の出力であること。`_run_index` の前提)。
    None なら呼び出しごとに作り直す (遅い。種子の数だけ索引を作るので、直接呼びやテスト向け)。
    計算量: 入力の連なりは 1 回の想起で 1 度だけ `_RunIndex` にし (`index`、None なら `runs` から作る。`lengths` は互換のため受けるが読まない)、
    本文 (span と縁) を入力と同じ切り方で組に分けて、ASCII の片は語の鍵 (区切りを含まない連なりは語の先頭 3 字、区切り入りの連なりは最初の語) ごとの
    長さで引くか、費用の安いときだけ連なりごとに片を走査する (費用は片の長さ込みで比べる)。非 ASCII の片は先頭 2 字の鍵ごとの長さで引くか、費用の安いときだけ
    連なりごとに片を走査する。"""
    if not runs:
        return 0
    evidences = seed.get("evidences")
    if not isinstance(evidences, (list, tuple)):
        evidences = ()
    texts = [_without_approval(e["span"]) for e in evidences if _is_user_span_evidence(e)]
    texts += seed_conditions(seed)
    if index is None:
        index = _run_index(runs)
    lengths = index.lengths
    hit = set()
    for text in texts:
        for piece in _run_groups(text):
            n = len(piece)
            if not lengths or lengths[0] > n or len(hit) >= len(runs):
                continue
            if ord(piece[0]) < 128:
                scan_unit = 4 * (1 + n // _SCAN_CHARS_PER_OP)   # 連なり 1 本ぶん (`_ascii_run_at_word_start` は片を 4 回走査する)
                has_sep = _RUN_SEP_RE.search(piece) is not None
                parts = _RUN_SEP_SPLIT.split(piece) if has_sep else [piece]
                toks = set(parts)
                # 区切りを含まない連なり = 片の語の先頭部分。語ごとに鍵 (先頭 3 字) の長さで引くか、連なりごとに片を調べるかの安い方
                if index.plain:
                    if len(index.plain) * scan_unit <= len(toks):
                        hit.update([r for r in index.plain if r not in hit and _ascii_run_at_word_start(r, piece)])
                    else:
                        for tok in toks:
                            for size in index.plain_lengths.get(tok[:3], ()):
                                if size > len(tok):
                                    break
                                sub = tok[:size]
                                if sub in index.plain:
                                    hit.add(sub)
                if not has_sep or not index.sep:
                    continue
                # 区切りを内に含む連なり (src/app など): 最初の語が片の語に在るものだけが当たりうる。
                # 語頭の位置から引くか、連なりごとに片全体を調べるかの安い方
                keys = toks.intersection(index.sep_lengths)
                if not keys:
                    continue
                counts = collections.Counter(parts)
                enum_cost = sum(counts[k] * len(index.sep_lengths[k]) for k in keys)
                if len(index.sep) * scan_unit <= enum_cost:
                    hit.update([r for r in index.sep if r not in hit and _ascii_run_at_word_start(r, piece)])
                    continue
                for m in _ASCII_WORD_RUN.finditer(piece):
                    key = m.group()
                    if key not in keys:
                        continue
                    i = m.start()
                    for size in index.sep_lengths[key]:
                        if i + size > n:
                            break
                        sub = piece[i:i + size]
                        if sub in index.sep:
                            hit.add(sub)
                continue
            # 非 ASCII の連なりは部分文字列として在れば当たる (先頭 2 字は連なりの先頭 2 字と等しい)。
            # 位置ごとに鍵 (先頭 2 字) の長さで引くか、連なりごとに片を走査するかの安い方
            if not index.wide:
                continue
            if len(index.wide) * (1 + n // _SCAN_CHARS_PER_OP) <= n:
                hit.update([r for r in index.wide if r not in hit and r in piece])
                continue
            for i in range(n - 1):
                for size in index.wide_lengths.get(piece[i:i + 2], ()):
                    if i + size > n:
                        break
                    sub = piece[i:i + size]
                    if sub in index.wide:
                        hit.add(sub)
    return sum(len(r) for r in hit)


def _is_int(value):
    # ledger._is_int と同じ意味 (int かつ bool でない)。alaya は ledger を import しない。
    return isinstance(value, int) and not isinstance(value, bool)


_ASCII_WORD_CHARS = frozenset("0123456789abcdefghijklmnopqrstuvwxyz")
SHORT_CONDITION_MAX_CHARS = 2  # この字数以下の縁は語末の境も要する (工学の定数。設計書 2026-11-25-recall-capacity §4.1 案 8d)


@functools.lru_cache(maxsize=4096)
def _word_pattern(key):
    left = "(?<![0-9a-z])" if key[0] in _ASCII_WORD_CHARS else ""
    right = "(?![0-9a-z])" if len(key) <= SHORT_CONDITION_MAX_CHARS and key[-1] in _ASCII_WORD_CHARS else ""
    return re.compile(left + re.escape(key) + right)


def _occurs_as_word(key, text_n):
    """縁 `key` (`sansho._n(..).lower()` 済み) が本文 `text_n` に「現前」するか (純粋・案 8d)。部分一致のうえ、
    key が ASCII 英数字で始まるなら当たる位置の直前が ASCII 英数字でないこと (語頭の境)、2 字以下で ASCII
    英数字で終わるなら直後も ASCII 英数字でないこと (語末の境) を要する。記号・非 ASCII の字・本文の端は境。
    3 字以上の前方一致 (git → github) は当たる (既知の限界)。言語は見ない (字の種類だけ)。"""
    if not key or key not in text_n:
        return False
    return _word_pattern(key).search(text_n) is not None


def _matched_conditions(seed, texts_n, memo=None):
    """発芽の縁の照合 (純粋)。`texts_n` は `sansho._n(..).lower()` 済みの本文の列。一致した縁の語を
    重複も数えて返す (一致数の数え方は改修5 から不変)。照合は `_occurs_as_word` (語の途中は当たらない)。
    `memo` (dict) を渡すと、同じ `texts_n` に対する縁ごとの結果を覚える (1 回の照合のパスの中だけ・
    呼び側が作って捨てる。本文は保持しない)。種子が縁を共有するとき、本文の走査は異なる縁ごとに 1 回で済む。"""
    out = []
    for cond in seed_conditions(seed):
        if not cond:
            continue
        if memo is None:
            hit = any(_occurs_as_word(sansho._n(cond).lower(), t) for t in texts_n)
        else:
            hit = memo.get(cond)
            if hit is None:
                hit = memo[cond] = any(_occurs_as_word(sansho._n(cond).lower(), t) for t in texts_n)
        if hit:
            out.append(cond)
    return out


def _needed_conditions(kind):
    """発芽に要る縁の一致語数 (性向 2 語・それ以外 1 語)。"""
    spec = kind_spec(kind)
    return 1 if spec is None else spec.germination_conditions


def germination_sort_key(seed, matched):
    """① の発芽順のキー (純粋・T4、設計書 2026-11-25-recall-capacity §6.3): class → 一致した縁の異なり語の数 (多いほど先、
    照合の鍵と同じ `sansho._n(..).lower()` で数える = 重複した縁は 1) → 強度降順。同点は呼び手の安定ソートで倉庫の順。
    `sansho.sansho_sort_key` は変えない (③ の並びなど他の場所が使う)。"""
    n = len({sansho._n(c).lower() for c in matched})
    return (sansho.sansho_sort_key(seed)[0], -n, -seed.get("strength", 0))


class _ImprintRecord:
    """`AlayaStore.imprint` 1 回分の記 = imprint_log に足す行 `log_entry` と戻り値 `result` (整理 2 段目)。

    記録は判定の前に足す (KUN-1): `append_imprint_log` に渡した `log_entry` を、後の段が同じ dict のまま書き足す
    (写しにすると理由が記録に残らない)。種子は書かない。種子・隔離を書くのは `AlayaStore` の段だけ。
    理由の文は `note` で足す (`log_entry["reason"]` と `result["reason"]` は同じ文字列)。"""

    def __init__(self, life, turn, proposal, decision):
        self.log_entry = {
            "life": life,
            "turn": turn,
            "proposal": copy.deepcopy(proposal),
            "decision": decision["decision"],
            "reason": decision["reason"],
            # 決定が指す種子の id (inspect spec §2.2)。植えた (名指しの強化・復唱の組を含む) = 新しい id、supersede =
            # 置き換えた種子の id (横断で隠した種子は入れない)、記録のみ・取り下げ照合・双子照合 = 当たった種子の id。
            # reject と 遍計所執 は None のまま。古い行には欄が無い (書き換えない)。
            "seed_id": None,
        }
        self.result = dict(decision)
        self.result["seed"] = None
        self.result["is_new"] = None

    def note(self, text):
        self.log_entry["reason"] = self.log_entry["reason"] + " / " + text
        self.result["reason"] = self.log_entry["reason"]

    def reject(self, text):
        self.log_entry["decision"] = "reject"
        self.result["decision"] = "reject"
        self.note(text)
        return self.result

    def regate(self, decision):
        """座の貼り合わせの後の判定し直し (X2b): 新しい判定を記録行と結果に写す (理由は置き換わる)。"""
        self.log_entry["decision"] = self.result["decision"] = decision["decision"]
        self.result["sansho"] = decision["sansho"]
        self.result["spans"] = decision["spans"]
        self.result["grounded_conditions"] = decision["grounded_conditions"]
        self.log_entry["reason"] = self.result["reason"] = decision["reason"]

    def record_only(self, seed, note, key):
        self.note(note)
        self.log_entry["seed_id"] = seed["id"]
        self.result["seed"] = None
        self.result["is_new"] = None
        self.result[key] = seed["id"]
        return self.result

    def withdrawn_match(self, w_id, score, sansho_class):
        """取り下げ照合: 取り下げ中の種子 #`w_id` と同趣旨 = 植えず記録だけ残す。"""
        self.note("取り下げ中の種子 #{} と同趣旨 (類似度 {:.2f}) のため植えない".format(w_id, score))
        self.log_entry["decision"] = self.result["decision"] = "取り下げ照合"
        self.log_entry["seed_id"] = w_id
        self.result["sansho"] = sansho_class
        self.result["seed"] = None
        self.result["is_new"] = None
        self.result["withdrawn_match"] = w_id
        return self.result

    def twin_match(self, seed, e_id, sansho_class):
        """双子照合 (#78): 依他起の提案が生きた圓成實 #`e_id` に隠された双子 `seed` (H) へ落ちた = 植えず・強度を変えず記録だけ残す (H は不変)。
        `AlayaStore._on_record_only` が呼ぶ。双子照合の結果 (`decision`・`sansho` など) を書くのはこの記の側。"""
        self.note("生きた圓成實 #{} に隠された双子 #{} への再提案のため積まない".format(e_id, seed["id"]))
        self.log_entry["decision"] = self.result["decision"] = "双子照合"
        self.log_entry["seed_id"] = seed["id"]
        self.result["sansho"] = sansho_class
        self.result["seed"] = None
        self.result["is_new"] = None
        self.result["twin_match"] = seed["id"]
        return self.result


class _Reading(typing.NamedTuple):
    """`_read_proposal` が作る、ゲートを通った提案の読み (整理 2 段目)。作るのは `_read_proposal` の 1 か所だけで、作った後に
    書き換えない。`decision` は別の座の貼り合わせ・承認の付け替えを経た最後のゲートの出力で、`sansho_class` はその `decision["decision"]`。
    `evidence_entries` は種子の `evidences` にそのまま入る (同じ物を指す)。"""
    window: tuple
    decision: dict
    life: int
    content: str
    polarity: str
    kind: str
    approval_pair_only: bool
    topic_borrowed: bool
    sansho_class: str
    grounded: list
    evidence_entries: list
    gained: int
    project: typing.Optional[str]
    proposal_has_user_span: bool
    proposal: dict
    replacement_for: typing.Optional[int]
    injected_by_turn: typing.Optional[dict]
    session_by_turn: typing.Optional[list]


def _content_and_polarity(proposal):
    """提案の content (無ければ空) と polarity (列挙に無ければ 無記)。"""
    content = proposal.get("content") or ""
    polarity = proposal.get("polarity")
    if polarity not in VALID_POLARITIES:
        polarity = "無記"
    return content, polarity


def _narrow_to_shared_seat(window, proposal, decision, rec, session_by_turn):
    """段 2: #145 X2b -> X1 の別の座 (session) の言の貼り合わせ。遍計所執の隔離の後・形の検査の前。
    直した `decision` を返す (効かないときは同じ物)。縁が座の外にあれば却下を `rec` に書いて None。"""
    seats = [s if isinstance(s, str) else None for s in session_by_turn]
    if len(seats) == len(window) and len(set(seats)) > 1:
        span_seats = [_span_seats(r, window, seats) for r in decision["spans"]]
        if not frozenset.intersection(*span_seats):
            main = _main_seat(decision["spans"], window, seats)
            keep = [i for i, st in enumerate(span_seats) if main in st]
            dropped = len(span_seats) - len(keep)
            kept_spans = {id(decision["spans"][i]) for i in keep}
            narrowed = dict(proposal)
            narrowed["evidence"] = [
                {"source": r["source"], "span": r["span"]} for r in decision["spans"] if id(r) in kept_spans
            ]
            decision = sansho.evaluate_proposal(narrowed, window)
            span_seats = [span_seats[i] for i in keep]
            rec.regate(decision)
            rec.note("別の座の span {} 本を外した".format(dropped))
        allowed = frozenset.intersection(*span_seats)
        for cond in decision["grounded_conditions"]:
            if not any(
                seats[i] in allowed and sansho.ground_conditions([cond], t.user_text, t.assistant_text)
                for i, t in enumerate(window)
            ):
                rec.reject(CONDITION_FROM_OTHER_SESSION)
                return None
        # 往復の付け替え: ゲートの turn_index (最初の接地) の座が S の外にある span だけ、S の座で接地する
        # 最初の往復に直す (ledger_id・strength・project が外した座の往復から取られないように)。S の中にある
        # span は turn_index をそのまま (strength を変えない)。
        repointed = []
        for r in decision["spans"]:
            if seats[r["turn_index"]] in allowed:
                repointed.append(r)
                continue
            first = min(
                i
                for i, t in enumerate(window)
                if seats[i] in allowed
                and sansho.classify_sansho(r["span"], t.user_text, t.assistant_text) == r["sansho"]
            )
            repointed.append(dict(r, turn_index=first))
        decision = dict(decision, spans=repointed)
        rec.result["spans"] = repointed
    return decision


def _is_observed_window(window):
    """観測の窓か: 窓に `ObservedTurn` が在る (型で見る。`observation_text` の属性だけを持つ別の型は数えない)。純関数。"""
    return any(isinstance(t, sansho.ObservedTurn) for t in window)


def _kind_window_refusal(kind, window):
    """kind が窓で植えてよい種類か (C1)。植えてよければ None、いけなければ理由の文 (`KIND_WINDOW_REFUSED`)。純関数。
    kind が None (欄なし) は `DEFAULT_KIND` として見る。表に無い kind・str でない kind は None (列挙の外の理由は `_resolve_kind` が言う)。
    窓は `_is_observed_window` が真なら観測の往復、偽なら人との往復。"""
    spec = kind_spec(DEFAULT_KIND if kind is None else kind)
    if spec is None:
        return None
    key = WINDOW_OBSERVED if _is_observed_window(window) else WINDOW_HUMAN
    if key in spec.windows:
        return None
    label = [text for name, text in WINDOW_NAMES if name == key][0]
    return KIND_WINDOW_REFUSED.format(spec.name, label)


def _collect_evidence(window, decision, life, rec):
    """段 4: 接地した span から証拠 (`evidence_entries`)・加算する強度 (`gained`)・project を取る。
    project が往復を跨げば却下を `rec` に書いて None。戻り値は `(evidence_entries, gained, project)`。
    観測の窓 (`_is_observed_window`) では、`observed` の印を持つ span の evidence に `"observed": True` を足し、台帳外の往復の写しに
    観測の本文と在処を足し、強度は `observed` の span が接地した往復の数で数える (O4)。印はゲートの出力 (`decision["spans"]`) だけから読む。"""
    # 提案内の重複 span を畳む。比較は三性ゲートと同じ正規化 (`sansho._n`) 済みの
    # 文字列 + 接地した往復で行う (空白差だけの重複も同じ引用とみなす)。
    evidence_entries = []
    seen_spans = set()
    grounded_turn_indexes = set()
    observed_turn_indexes = set()
    for span_result in decision["spans"]:
        key = (sansho._n(span_result["span"]), span_result["turn_index"])
        if key in seen_spans:
            continue
        seen_spans.add(key)
        grounded_turn_indexes.add(span_result["turn_index"])
        if span_result.get("observed"):
            observed_turn_indexes.add(span_result["turn_index"])
        turn = window[span_result["turn_index"]]
        entry = {
            "life": life,
            # source は判定から導出する。span_result["source"] (提案の自称) は読まない
            # -- 身分は自称できない (EXE-15)。
            "source": "user" if span_result["sansho"] == "圓成實" else "assistant",
            "span": span_result["span"],
            "ledger_id": _ledger_id(turn),
        }
        if span_result.get("observed"):
            entry["observed"] = True
        if entry["ledger_id"] is None:
            entry["turn"] = {"user_text": turn.user_text, "assistant_text": turn.assistant_text}
            if isinstance(turn, sansho.ObservedTurn):
                entry["turn"]["observation_text"] = turn.observation_text
                entry["turn"]["observation_ref"] = turn.observation_ref
        evidence_entries.append(entry)
    # 加算する強度 = 接地した往復の数 (台帳の窓なら「別々の往復で裏付けられた件数」)。
    # span の本数で数えると、同じ一往復から同趣旨の引用を 2 本並べるだけで依他起が
    # 発芽閾値 2 に届いてしまう = 裏付けの厚みを提案側 (LLM) が決められてしまう。
    gained = len(observed_turn_indexes) if _is_observed_window(window) else len(grounded_turn_indexes)

    # 種子の project = 接地した往復の project 集合 (改修5 §4.2)。跨いでいれば却下。
    status, project = _window_project(window, grounded_turn_indexes)
    if status == "reject":
        rec.reject(project)
        return None
    rec.result["project"] = project
    return evidence_entries, gained, project


def _form_rejection(kind, decision, grounded, window, replacement_for):
    """段 5: 形の検査 (L・RP2b)。却下する理由の文か、通るなら None (純関数: 状態も記も触らない)。"""
    # L (spec 2026-10-30-question-as-evidence §7): 圓成實 の 所在・性向 は形を担う user の span が無ければ
    # 記録のみ。入力はゲート判定の span と縁だけ (提案の自称は読まない)。人の置き換えは除外。
    # L' (spec §9): 4 つの形の判定は疑の文を除いた残り (U/RP2b/KP/EC6 と同じ `_span_remainders_fn(window)`) に対して行う。
    if decision["decision"] == "圓成實" and kind in USER_SPAN_FORM_KINDS and replacement_for is None:
        l_remainders_of = _span_remainders_fn(window)
        user_spans = [
            piece
            for sp in decision["spans"]
            if sp.get("sansho") == "圓成實"
            for r in l_remainders_of(sp)
            for piece in r.split("\n")
            if piece.strip()
        ]
        if not form_in_user_spans_for_kind(kind, user_spans, grounded):
            return PLACE_NEEDS_FORM_IN_USER_SPAN if kind == "所在" else DISPOSITION_NEEDS_FORM_IN_USER_SPAN
    # RP2b (#115, spec 2026-10-31-resume-point-and-kind-name-design §7): 圓成實 の 再開点 は user の span の疑の文を除いた
    # 残りに縁が 1 語以上無ければ記録のみ (新規・supersede とも。再開点 の特則より前)。依他起 (assistant の span) は不変。
    if (
        decision["decision"] == "圓成實"
        and kind == "再開点"
        and replacement_for is None
        and not _resume_form_in_user_spans(decision["spans"], grounded, window)
    ):
        return RESUME_NEEDS_FORM_IN_USER_SPAN
    return None


def _read_proposal(window, proposal, decision, life, rec, replacement_for, injected_by_turn, session_by_turn):
    """段 2〜5: ゲートを通った (遍計所執でない) 提案を読む。別の座の貼り合わせ・種類の形と承認の付け替え・証拠と project・形の検査を
    この順に行い、`_Reading` を返す。却下するときは理由を `rec` に書いて None。`_Reading` を作るのはここだけ。"""
    content, polarity = _content_and_polarity(proposal)
    observed_window = _is_observed_window(window)
    # O1: 観測の窓では、span のどれかがゲートの判定で観測の本文に接地 (`observed`) していなければ却下 (提案の自称は読まない)。
    if observed_window and not any(r.get("observed") for r in decision["spans"]):
        rec.reject(OBSERVATION_SPAN_REQUIRED)
        return None
    if session_by_turn is not None and replacement_for is None:
        decision = _narrow_to_shared_seat(window, proposal, decision, rec, session_by_turn)
        if decision is None:
            return None

    # C1: 窓の検査。読み替えの前の字 (生の kind) で見る (読み替えると 性向 になって植わる提案を、観測の窓で通さない)。
    refusal = _kind_window_refusal(proposal.get("kind") if isinstance(proposal, dict) else None, window)
    if refusal is not None:
        rec.reject(refusal)
        return None
    # 形の検査 (改修5 §4.3): kind の読み替え/却下は決定論の文字列検査。身分 (sansho) の判定の後、
    # 接地した提案にだけ効く (列挙に無い kind は却下、決定/回避策/好みの形は 性向 に読み替え)。
    kind, kind_note = _resolve_kind(
        proposal, decision["spans"], decision["grounded_conditions"], window, allow_promotion=(replacement_for is None),
        session_by_turn=session_by_turn,
    )
    if kind is None:
        rec.reject(kind_note)
        return None
    if kind_note:
        rec.note(kind_note)
    # C1: 読み替えた後の kind でも窓を見る (形の関数が別の種類に下げたとき、その種類が窓で許されるか)。
    refusal = _kind_window_refusal(kind, window)
    if refusal is not None:
        rec.reject(refusal)
        return None
    # T1 (承認の対): 承認の span と推奨の span の往復を、対になった往復へ付け替える (ゲートの turn_index は最初に接地した往復なので、
    # 窓に GO や同じ引用が複数あると食い違う。X1 の付け替えと同じ作法)。これで ledger_id・強度・描画の「往復 N」が対の往復を指す。
    approval_pair_only = kind_note == APPROVAL_PAIR_NOTE
    topic_borrowed = kind_note == TOPIC_BORROWED_NOTE   # 題を借りた 決定 (VD・EC2' が承認の対と同じ扱いにする)
    if approval_pair_only:
        # `_resolve_kind` が同じ引数で対を当てたので、付け替えは必ず起きる
        repointed = _repoint_approval_pair(decision["spans"], decision["grounded_conditions"], window, session_by_turn)
        decision = dict(decision, spans=repointed)
        rec.result["spans"] = repointed
    if replacement_for is not None:
        # 人間の置き換え (raiya-correct replace): 由来を理由に残す。B4 の影はこの呼び出しでは飛ばす。
        rec.note("置き換え: 取り下げた #{} の代わり (人間の宣言)".format(replacement_for))
    rec.result["kind"] = kind
    grounded = decision["grounded_conditions"]
    collected = _collect_evidence(window, decision, life, rec)
    if collected is None:
        return None
    evidence_entries, gained, project = collected
    reason = _form_rejection(kind, decision, grounded, window, replacement_for)
    if reason is not None:
        rec.reject(reason)
        return None
    return _Reading(
        window=window,
        decision=decision,
        life=life,
        content=content,
        polarity=polarity,
        kind=kind,
        approval_pair_only=approval_pair_only,
        topic_borrowed=topic_borrowed,
        # 身分はゲートの判定からだけ来る (提案の自称は読まない)。
        sansho_class=decision["decision"],
        grounded=grounded,
        evidence_entries=evidence_entries,
        gained=gained,
        project=project,
        # D / E (#101): 植え付け・置換の権利は user の逐語 span の有無で決める。ゲートの span 判定だけを読む。
        proposal_has_user_span=any(sp.get("sansho") == "圓成實" for sp in decision["spans"]),
        proposal=proposal,
        replacement_for=replacement_for,
        injected_by_turn=injected_by_turn,
        session_by_turn=session_by_turn,
    )


def _user_span_holds_form(reading):
    """圓成實 の span の、疑の文を除いた残りが形を担うか (`form_in_user_spans_for_kind`。所在・性向 以外の kind は常に真)。
    EC2' の (i) (EC6, spec §9) と `_user_stated_content` が共有する。残りは span ごとに窓の user の本文で切り、文ごとに渡す
    (`sansho._n` が CJK 隣接の空白を消すので、連結すると縁が文境を跨いで一致しうる)。"""
    remainders_of = _span_remainders_fn(reading.window)
    user_spans = [
        piece
        for sp in reading.decision["spans"]
        if sp.get("sansho") == "圓成實"
        for r in remainders_of(sp)
        for piece in r.split("\n")
        if piece.strip()
    ]
    return form_in_user_spans_for_kind(reading.kind, user_spans, reading.grounded)


def _user_stated_content(reading):
    """利用者が中身を言った提案か (spec 2026-12-23-one-saying-one-seed-impl §9.16): 利用者の span が在り、かつ (a) 承認の対・題を借りた 決定、
    (b) 決定・回避策 (形は利用者の言が担っている。(a) もここに入る)、(c) 所在・性向 で利用者の span の残りが形を担う、のどれか。
    依頼の言・問いだけの提案は言っていない側。"""
    if not reading.proposal_has_user_span:
        return False
    if reading.kind in USER_FORM_KINDS:
        return True
    return reading.kind in USER_SPAN_FORM_KINDS and _user_span_holds_form(reading)


def _withdrawn_gate_applies(reading):
    """取り下げ照合を引く提案か: 人の置き換えでない ∧ 再開点 でない。"""
    return reading.replacement_for is None and reading.kind != "再開点"


def _twin_applies(reading):
    """双子照合 (#78) を引く提案か: 依他起 ∧ 人の置き換えでない ∧ 再開点 でない。圓成實の提案・人の置き換え (replacement_for)・再開点では引かない。"""
    return reading.sansho_class == "依他起" and reading.replacement_for is None and reading.kind != "再開点"


class _ImprintJudge:
    """`AlayaStore.imprint` 1 回分の、種子を見て判じる道具とその覚え (整理 2 段目)。類似の照合の候補になれるか・組にできるか・越境・双子・復唱・値の食い違い・部分交代の材料。
    種子は書かない (種子・隔離を書くのは `AlayaStore` の段だけ)。理由の文と記録のみの結果は `_ImprintRecord` に書く (双子照合の結果 = `rec.twin_match`)。

    覚えは 2 つ: `_sp_cache` (部分交代・値の食い違いの材料。1 回の imprint で 1 度だけ求める。門が効かないときは窓を読まない) と
    `_vd_cache` (値の食い違いの結果。種子ごとに 1 度だけ。理由の文は判じながら足すので、先に全部求めない)。"""

    def __init__(self, reading, rec, seeds, rep_of=None, originals=None, withdrawn_back=None):
        self.reading = reading
        self.rec = rec
        # `seeds` は `current_seeds` の結果 (1 回の imprint で使い回す)。`rep_of` = 組の員の id -> 代表の写し、
        # `originals` = id(写し) -> 倉庫の元の種子 (書くのは元の方)。
        self.seeds = seeds
        self._rep_of = rep_of or {}
        self._originals = originals or {}
        self._withdrawn_back = withdrawn_back or {}   # id -> 取り下げ中の後ろの員 (倉庫の dict)
        # 双子照合 (#78・spec 2026-10-26-paste-recall-and-twin-reinforce-design.md P5〜P7): 依他起の提案が
        # 生きた圓成實 E に隠された双子 H へ落ちるなら、植えず・強度を変えず記録だけ残す。
        # 影は imprint 1 回につき 1 回だけ読み取り時に導く (書かない)。圓成實の提案・人の置き換え
        # (replacement_for)・再開点では引かない。supersede は積算でないので対象外 (従来どおり通す)。
        self.shadows = _twin_shadows(seeds) if _twin_applies(reading) else {}
        self._sp_cache = {}
        self._vd_cache = {}
        self.distrusted = None   # 段 8 が当てにしなかった名指しの相手 (§9.16。復唱の組の相手にしない)

    def find(self, seed_id):
        """id で読む列の種子を引く (無ければ None・bool は除く)。組の後ろの員の id は代表に読み替える。
        ただし、その員自身が取り下げ中なら読み替えず員を返す (取り下げ照合の道へ。spec 2026-12-23-one-saying-one-seed-impl §3)。"""
        if not isinstance(seed_id, int) or isinstance(seed_id, bool):
            return None
        withdrawn = self._withdrawn_back.get(seed_id)
        if withdrawn is not None:
            return withdrawn
        found = self._rep_of.get(seed_id)
        if found is not None:
            return found
        for seed in self.seeds:
            if seed["id"] == seed_id:
                return seed
        return None

    def merge_candidates(self, store_seeds):
        """類似の照合の候補 `(照合する種子, 当たったときの相手, 門か)` を倉庫の順で返す。門 = 取り下げ照合だけの候補 (spec §2):
        取り下げ中の後ろの員と、代表が取り下げ中の組の後ろの員。相手は、員が取り下げ中ならその員、そうでなければ取り下げ中の代表の写し。
        組が無ければ読む列そのまま。"""
        if not self._rep_of:
            for seed in self.seeds:
                yield seed, seed, False
            return
        shown = {id(self._originals.get(id(seed), seed)): seed for seed in self.seeds}
        for seed in store_seeds:
            if id(seed) in shown:
                yield shown[id(seed)], shown[id(seed)], False
                continue
            representative = self._rep_of.get(seed.get("id"))
            if is_withdrawn(seed):
                yield seed, seed, True
            elif representative is not None and is_withdrawn(representative):
                yield seed, representative, True

    def stored(self, seed):
        """書く先。写し (組の代表) なら倉庫の元の種子、そうでなければそのまま。"""
        return self._originals.get(id(seed), seed)

    def mergeable(self, seed):
        """類似の照合の候補になれるか (改修5 §5.1): 同クラス ∧ 同 kind ∧ 同 project ∧
        superseded でない。取り下げ中かどうかは見ない (B4: 呼び手が最良候補の生死で分岐する)。
        polarity は見ない (LLM が毎回付けるので揺れる)。"""
        r = self.reading
        return (
            seed.get("sansho") == r.sansho_class
            and _seed_kind(seed) == r.kind
            and _seed_project(seed) == r.project
            and not _is_superseded(seed)
        )

    def target_fits(self, seed):
        """target の kind / project が提案と違う、または superseded なら new として扱う
        (他 project の種子を書き換えさせない)。クラスは呼び出し側で別途見る。"""
        r = self.reading
        return (
            _seed_kind(seed) == r.kind
            and _seed_project(seed) == r.project
            and not _is_superseded(seed)
            and not is_withdrawn(seed)
        )

    # D / E (#101 裁定 §6): 植え付け・置換の権利は class の順位でなく user の逐語 span の有無で決める。
    # 判定はゲートの span 判定 (decision["spans"]) だけを読む。提案の自称 (source / sansho 欄) は読まない。
    # (`proposal_has_user_span` は `_read_proposal` が求める。)
    def may_cross(self, seed):
        """E: 依他起の提案が 圓成實 の seed (同 kind は target_fits が見る) に作用してよいか。"""
        r = self.reading
        return (
            r.sansho_class == "依他起"
            and seed.get("sansho") == "圓成實"
            and r.kind in USER_FORM_KINDS
            and form_in_user_evidence(r.kind, r.evidence_entries)
        )

    def holds_user_span(self, seed):
        """D: seed の evidences に user 接地の span (source == "user" = 判定から導出した値) があるか。
        欄の無い古い形式は不明として数えない (モジュール関数 has_user_span に委譲)。"""
        return has_user_span(seed)

    def echoes_injection(self, seed):
        """(EC2' (#119) は新規植え付けの直前に別途、縁の共有で同じ「復唱」を user の span が形を担わない提案にも広げる。)
        R (#105): assistant だけの提案が、その assistant の span が接地した往復と同じ session に
        注入済みの種子を指すか。`injected_by_turn` (往復の添字 -> 注入済み種子 id の集合) は呼び手
        (engine.consolidate) が manas_log から作る。None (MCP imprint 等) なら R は効かない。"""
        r = self.reading
        if r.injected_by_turn is None or r.replacement_for is not None or r.kind == "再開点":
            return False
        if r.approval_pair_only:
            # T1: 承認の対の提案は user の span (承認) を持つが、中身は assistant の言。復唱の判定は assistant の span の往復だけで行う
            # (GO を足場に、注入 → 復唱 → 強化の環が戻るのを止める)。
            indexes = [sp.get("turn_index") for sp in r.decision["spans"] if sp.get("sansho") != "圓成實"]
        elif r.proposal_has_user_span:
            return False
        else:
            indexes = [sp.get("turn_index") for sp in r.decision["spans"]]
        if not indexes or any(i is None for i in indexes):
            return False
        return all(seed["id"] in r.injected_by_turn.get(i, ()) for i in indexes)

    def request_echo(self, seed):
        """R' (Issue #1): user の span を持つ (承認の対でない) 提案が、assistant の span が接地した往復のすべてで注入済みの種子 S の
        復唱か。S の値 (assistant の span にだけ在る縁) を返す (空 = 当たらない)。判定の本体は `_injected_echo_values`。"""
        r = self.reading
        if (
            r.injected_by_turn is None
            or r.replacement_for is not None
            or r.kind == "再開点"
            or r.approval_pair_only
            or not r.proposal_has_user_span
        ):
            return []
        indexes = [sp.get("turn_index") for sp in r.decision["spans"] if sp.get("sansho") != "圓成實"]
        if not indexes or any(i is None for i in indexes):
            return []
        if not all(seed["id"] in r.injected_by_turn.get(i, ()) for i in indexes):
            return []
        return _injected_echo_values(seed, r.decision["spans"], r.grounded, r.window, r.content)

    def d_r_rreq(self, seed):
        """D → R → R' の「記録のみ」の並び (明示 reinforce の腕が使う。順は 取り下げ照合 → 双子照合 → D → R → R')。
        当たれば `(理由の文, 結果の欄の名)`、どれも当たらなければ None (記録は書かない = 呼び手の `_on_record_only` が分ける)。
        D: user span 0 本の提案は user の逐語を持つ種子を強められない
        (人の置き換えは除く。類似度・縁の共有は見ない)。R (#105): 同 session で注入済みの種子の復唱。R' (Issue #1): 依頼文の復唱。"""
        r = self.reading
        if r.replacement_for is None and not r.proposal_has_user_span and self.holds_user_span(seed):
            return _D_NOTE.format(seed["id"]), "user_span_match"
        if self.echoes_injection(seed):
            return _R_NOTE.format(seed["id"]), "echo_match"
        v = self.request_echo(seed)
        if v:
            return _R_REQ_NOTE.format(seed["id"], "・".join(v)), "echo_match"
        return None

    def sp_touched_text(self):
        """SP1'' の「新しい言の本文」: 圓成實 の span ごとの疑の文を除いた残りの連結 (EC2'/RP2b/KP と同じ切り方)。"""
        if "v" not in self._sp_cache:
            r = self.reading
            remainders_of = _span_remainders_fn(r.window)
            self._sp_cache["v"] = "\n".join(
                rr for sp in r.decision["spans"] if sp.get("sansho") == "圓成實" for rr in remainders_of(sp)
            )
        return self._sp_cache["v"]

    def sp_user_grounded(self):
        """U (#122 §10.1): 門に渡す新の縁 = ゲートの grounded のうち窓の user 本文で接地したものだけ
        (`sansho.ground_conditions_in_window` の user 側だけ = assistant 本文を空にして同じ照合)。"""
        if "u" not in self._sp_cache:
            r = self.reading
            self._sp_cache["u"] = [
                c for c in r.grounded if any(sansho.ground_conditions([c], t.user_text, "") for t in r.window)
            ]
        return self._sp_cache["u"]

    def vd_of(self, seed):
        """VD (#3, spec 2026-11-28-value-conflict-merge-design §3.3): 決定 の提案 (人の置き換えを除く) の値の縁が旧い種子 `seed` の値の縁と食い違うか。
        食い違う新の縁の列 (空 = 食い違わない)。ゲートの span・grounded・種子の縁だけを読み、提案の自称は読まない。1 回の imprint で種子ごとに 1 度だけ計算する。
        題を借りた決定・承認の対の提案は、題を見た本文 (`_topic_bodies`) も「言った」側に数える (題の規則・spec 2026-12-16-topic-rule-design §7.5 の 2)。
        ただし旧い種子の値の縁の鍵がすべて新しい縁の鍵に在るときは本文を読まない (§7.6 の 2)。直に言った決定は今のまま。"""
        r = self.reading
        if r.kind != "決定" or r.replacement_for is not None:
            return []
        sid = seed.get("id")
        if sid not in self._vd_cache:
            if "vd" not in self._sp_cache:
                remainders_of = _span_remainders_fn(r.window)
                said, user = [], []
                for sp in r.decision["spans"]:
                    if sp.get("sansho") == "圓成實":
                        said.extend(remainders_of(sp))
                        user.append(_span_text(sp) or "")
                bodies = (
                    _topic_bodies(r.decision["spans"], r.window, r.session_by_turn, user_side=r.topic_borrowed)
                    if r.topic_borrowed or r.approval_pair_only else []
                )
                self._sp_cache["vd"] = (_vd_conds(r.grounded), _vd_texts(said, user), _vd_texts(said + bodies, user) if bodies else None)
            new_c, plain_texts, body_texts = self._sp_cache["vd"]
            old_c = _vd_conds(seed_conditions(seed))
            # 題を借りた決定・承認の対: 題を見た本文も「言った」側に数える (spec 2026-12-16-topic-rule-design §7.5 の 2)。user の逐語 (`user`) には足さない。
            # ただし §7.6 の 2: 古い種子の値の縁 (数字を含む縁) の鍵がすべて新しい縁の鍵に在るなら読まない (同じ値の再承認に数字つきの縁が足されただけの併合を妨げない)。
            reads_body = body_texts is not None and any(key not in new_c[0] for _s, key, _f in old_c[1])
            texts = body_texts if reads_body else plain_texts
            found = _vd_core(old_c, new_c, texts)
            self._vd_cache[sid] = found
            if found:
                self.rec.note(_VD_NOTE.format(sid, "・".join(d[0] for d in old_c[1]), "・".join(found)))
        return self._vd_cache[sid]


class AlayaStore:
    """第八識の種子倉庫 (in-memory の論理)。ファイルも DB も知らない。

    永続化 (sqlite の読み書き・差分 flush) は `storage.py` の backend が持つ: 区間の入口で `state` に読み込み、
    COMMIT 時に差分だけ書く。動詞途中では保存しない。追記単位 (`append_imprint_log` / `_append_quarantine`)
    は明示のバッファに積み、保存時に直列化する。imprint_log の既存の行は区間の間だけ backend が注入する
    reader 経由で遅延して読む (recall は読まない)。standalone の呼び手は `commit()`。"""

    _default_state = staticmethod(_default_state)
    _default_imprint_log_state = staticmethod(_default_imprint_log_state)

    def __init__(self):
        self.warning = None
        # imprint_log の読めない行の警告 (読んだ時点で確定する。backend の reader が立てる)。
        self.imprint_log_warning = None
        self.state = self._default_state()
        # 追記バッファ (保存時に直列化する。保存済みの行はここに無い)。
        self._imprint_log_pending = []
        self._quarantine_pending = []
        self._session_lives_pending = []  # begin_life_for_session が積む {"session_id", "life", "ts", "project"} (#13・#27)
        # backend が bind する (storage.py)。
        self._backend = None
        self._imprint_log_reader = None   # callable(n=None, seed_id=None) -> list[dict]。区間の間だけ有効
        self._session_began_reader = None  # callable(session_id, body=False) -> bool (body=True なら行の body の dict か None)。区間の間だけ有効
        self._snap = None

    # --- 永続化 (実体は storage.py) ---
    @staticmethod
    def _validate(data):
        if not isinstance(data, dict):
            raise ValueError("alaya state はオブジェクトである必要があります")
        if "seeds" not in data or not isinstance(data["seeds"], list):
            raise ValueError("alaya state に seeds リストがありません")
        if "next_id" not in data or "life" not in data:
            raise ValueError("alaya state に next_id / life がありません")
        # bool is a subclass of int; reject it so True/False cannot pass as life.
        if not isinstance(data["life"], int) or isinstance(data["life"], bool):
            raise ValueError("alaya state の life は整数である必要があります")
        if not isinstance(data["next_id"], int) or isinstance(data["next_id"], bool):
            raise ValueError("alaya state の next_id は整数である必要があります")
        for seed in data["seeds"]:
            AlayaStore._validate_seed(seed)

    @staticmethod
    def _validate_seed(seed):
        """1 件の種子の形 (行単位の述語。DB の行はこれに落ちたら読み飛ばして数える)。"""
        if not isinstance(seed, dict):
            raise ValueError("alaya state の seeds の要素はオブジェクトである必要があります")
        if "strength" not in seed or not isinstance(seed["strength"], (int, float)) or isinstance(seed["strength"], bool):
            raise ValueError("alaya state の seed.strength は数値である必要があります")

    @staticmethod
    def _backfill_seed(seed):
        """旧形式の種子に新欄を補う (後方互換。読む側の補完で、DB の行は書き換えない)。"""
        seed.setdefault("history", [])
        seed.setdefault("miss_streak", 0)
        seed.setdefault("evidences", [])
        return seed

    @staticmethod
    def _backfill(data):
        """旧形式 state に新欄を補う (後方互換)。種子ごとの history/miss_streak/evidences も補う。"""
        data.setdefault("quarantine", [])
        data.setdefault("next_quarantine_id", 1)
        data.pop("imprint_log", None)  # 別ファイル運用: 同居していた旧データは持ち込まない
        for seed in data["seeds"]:
            AlayaStore._backfill_seed(seed)
        return data

    # --- 永続化 (imprint_log) ---
    @staticmethod
    def _validate_imprint_log(data):
        if not isinstance(data, dict) or not isinstance(data.get("imprint_log"), list):
            raise ValueError("imprint_log state に imprint_log リストがありません")

    def reload(self):
        """DB から状態を読み直す (standalone の呼び手用。engine は区間の入口で backend が読み込む)。"""
        if self._backend is not None:
            self._backend.reload_store(self)

    def commit(self):
        """今の状態と追記バッファを DB へ書く (standalone の呼び手用)。短い自己完結の書く区間を 1 つ開いて
        COMMIT する (engine の動詞の中では呼ばない: 区間の flush が唯一の書き込み点)。"""
        if self._backend is None:
            raise RuntimeError("AlayaStore は DB に結ばれていない (storage.open_alaya を使う)")
        self._backend.commit_store(self)

    # --- 生 (life) 管理 ---
    @property
    def current_life(self):
        return self.state["life"]

    def begin_new_life(self):
        """直前の生の発芽状況から miss_streak を更新し (観測用)、生番号を進める。減衰・削除はしない

        戻り値: 新しい生番号 (int)
        """
        prev_life = self.state["life"]
        if prev_life > 0:
            for seed in self.state["seeds"]:
                # 直前の生に植えられたばかりの種子は判定対象外 (発芽の機会がまだ無かった)
                if seed.get("planted_at", 0) >= prev_life:
                    continue
                if seed.get("last_fired") == prev_life:
                    seed["miss_streak"] = 0
                else:
                    seed["miss_streak"] = seed.get("miss_streak", 0) + 1
        self.state["life"] = prev_life + 1
        return self.state["life"]

    def session_began(self, session_id):
        """この session_id の生が記帳済みか (未保存のバッファを先に、次に DB の `session_lives` を見る)。"""
        if any(e["session_id"] == session_id for e in self._session_lives_pending):
            return True
        if self._session_began_reader is None:
            return False
        return bool(self._session_began_reader(session_id))

    def session_project(self, session_id, cwd_project):
        """この session の生を始めたときに記帳された project (未保存のバッファを先に、次に DB)。

        記帳が無い・body が読めない・`project` の欄が無い・値が str でないときは `cwd_project` をそのまま返す
        (None を全域として固定しない。#27)。
        """
        for e in self._session_lives_pending:
            if e["session_id"] == session_id:
                recorded = e.get("project")
                return recorded if isinstance(recorded, str) else cwd_project
        if self._session_began_reader is None:
            return cwd_project
        row = self._session_began_reader(session_id, body=True)
        if row is None:
            return cwd_project
        recorded = row.get("project")
        return recorded if isinstance(recorded, str) else cwd_project

    def begin_life_for_session(self, session_id, ts, project=None):
        """記帳が無ければ生を進めて記帳を積む (True)。在れば何も変えない (False)。同じ区間の COMMIT で両方が書かれる。

        `project`: 生を始めたときの project (str か None)。記帳の body に残る (#27)。
        """
        if self.session_began(session_id):
            return False
        life = self.begin_new_life()
        self._session_lives_pending.append({"session_id": session_id, "life": life, "ts": ts, "project": project})
        return True

    # --- 発芽 (種子生現行) ---
    def _threshold(self, seed):
        # §8: 依他起 でも 決定・回避策 の形を user の span が担うなら 1 (下げるだけ。class・sansho は不変)。
        # 見るのは現行の世代 (最後の値の交代の後) の evidences だけ (spec 2026-11-28-threshold-generation-design)。
        if (
            seed.get("sansho") == "依他起"
            and seed_kind(seed) in USER_FORM_KINDS
            and form_in_user_evidence(seed_kind(seed), current_generation_evidences(seed))
        ):
            return GERMINATION_THRESHOLD_BY_CLASS["圓成實"]
        return GERMINATION_THRESHOLD_BY_CLASS.get(seed.get("sansho"), GERMINATION_THRESHOLD_UNCLASSIFIED)

    def _germination_verdicts(self, input_text, context_texts=(), project=None, include_dispositions=True, shadows=None,
                              seeds=None):
        """発芽の判定 (`germinate` と観測 `engine.explain_recall` の唯一の判定箇所・inspect spec §3.1)。

        戻り値: `current_seeds` が返す種子ごと (組は代表 1 件) の `(seed, fired, reason, matched_conditions)` のリスト。**状態は変えない**
        (seed は内部 state の dict そのもの、組の代表は写し。呼び出し側が書き換えないこと)。並び = 発芽する種子
        (本番の発芽順 = `germination_sort_key`: クラス→一致した縁の異なり語の数→strength 降順) → 上限で落ちた候補 (同じ順) → それ以外 (倉庫の順)。
        `reason` は発芽したとき None、落ちたときは最初に引っかかった理由 (GERMINATION_REASON_*)。
        判定の順は superseded → 取り下げ → project → 強度 → 再開点 → 性向 → 双子 → 休眠 → 縁 → 上限。どれも独立の条件なので
        順序で発芽の結果は変わらない (理由の表示だけが決まる)。`shadows` は呼び手が計算済みの `_twin_shadows` を渡すとき
        だけ指定する (`_circle_verdicts` が 1 recall で 1 回だけ計算するため。省略時は自分で計算する)。読む種子は `current_seeds` の
        結果で、`seeds` は呼び手が計算済みのそれを渡すとき (`shadows` は `id(seed)` が鍵なので同じ列から作る)。`matched_conditions` は縁の判定まで
        進んだ種子で一致した縁の語 (重複も数える = 一致数の数え方は改修5 から不変)。
        """
        if isinstance(context_texts, str):
            raise TypeError(
                "germinate() の context_texts は文字列の列 (list/tuple) を取ります: str は渡せません"
            )
        texts_n = [sansho._n(t or "").lower() for t in [input_text] + list(context_texts or [])]
        match_memo = {}
        candidates = []
        rejected = []
        if seeds is None:
            seeds = current_seeds(self.state["seeds"])
        if shadows is None:
            shadows = _twin_shadows(seeds)
        for seed in seeds:
            if _is_superseded(seed):
                rejected.append((seed, False, GERMINATION_REASON_SUPERSEDED, []))
                continue
            if is_withdrawn(seed):
                rejected.append((seed, False, GERMINATION_REASON_WITHDRAWN, []))
                continue
            if not _project_matches(seed, project):
                rejected.append((seed, False, GERMINATION_REASON_PROJECT, []))
                continue
            if kind_spec(_seed_kind(seed)) is None:
                rejected.append((seed, False, GERMINATION_REASON_UNKNOWN_KIND, []))
                continue
            if seed["strength"] < self._threshold(seed):
                rejected.append((seed, False, GERMINATION_REASON_STRENGTH, []))
                continue
            kind = _seed_kind(seed)
            if kind == "再開点":
                rejected.append((seed, False, GERMINATION_REASON_RESUME, []))
                continue
            if kind == DEFAULT_KIND and not include_dispositions:
                rejected.append((seed, False, GERMINATION_REASON_DISPOSITION, []))
                continue
            if id(seed) in shadows:
                rejected.append((seed, False, GERMINATION_REASON_TWIN.format(shadows[id(seed)]), []))
                continue
            absent = _absent_local_paths(seed)
            if absent:
                rejected.append((seed, False, GERMINATION_REASON_DORMANT.format(", ".join(absent)), []))
                continue
            needed = _needed_conditions(kind)
            matched = _matched_conditions(seed, texts_n, match_memo)
            if len(matched) >= needed:
                candidates.append((seed, matched))
            else:
                rejected.append(
                    (seed, False, GERMINATION_REASON_CONDITIONS.format(len(matched), needed), matched)
                )
        candidates.sort(key=lambda pair: germination_sort_key(pair[0], pair[1]))
        verdicts = [(seed, True, None, matched) for seed, matched in candidates[:GERMINATION_MAX]]
        verdicts += [(seed, False, GERMINATION_REASON_MAX, matched) for seed, matched in candidates[GERMINATION_MAX:]]
        return verdicts + rejected

    def germinate(self, input_text, context_texts=(), project=None, include_dispositions=True):
        """入力 (と文脈窓) に縁が触れ、クラス別閾値以上の種子を発芽させる (改修4 §5・改修5 §6.2)。

        縁は input_text と context_texts の各要素を**それぞれ**正規化した文字列に照合する
        (連結しない: 連結するとテキスト境界を跨いだ偽の一致が起こる)。閾値は
        GERMINATION_THRESHOLD_BY_CLASS (圓成實 1 / 依他起 2)。発芽順=クラス→一致した縁の異なり語の数 (多いほど先)→strength
        降順 (`germination_sort_key`)、最大 GERMINATION_MAX 件。遍計所執は quarantine にのみ存在し seeds に無い。

        改修5 (kind 別の発芽規則):
          - 第一条件は `project` の一致 (全域 None の種子は常に可)。
          - 決定 / 回避策 / 所在 は縁 1 語の一致。
          - 性向 は縁 DISPOSITION_GERMINATION_CONDITIONS (2) 語の一致。`include_dispositions=False`
            なら発芽させない (engine.recall が RAIYA_INJECT_DISPOSITIONS を読んで決める)。
          - 再開点 はここでは発芽させない (`resume_point` がセッション先頭で 1 件出す)。
          - superseded_by が立った種子・取り下げ中の種子は発芽しない (削除も減衰もしないが表には出ない)。
        """
        fired = [
            seed
            for seed, did_fire, _, _ in self._germination_verdicts(
                input_text, context_texts, project, include_dispositions
            )
            if did_fire
        ]
        self._mark_fired(fired)
        return [copy.deepcopy(s) for s in fired]

    def _mark_fired(self, seeds):
        """発芽した種子の観測欄を更新する (メモリ上だけ: 保存は呼び手の `_locked` の 1 回、standalone なら `commit()`)。"""
        life = self.state["life"]
        for seed in seeds:
            stored = self._stored_seed(seed)
            stored["last_fired"] = life
            stored["fire_count"] = stored.get("fire_count", 0) + 1
            stored["miss_streak"] = 0
            if stored is not seed:   # 組の代表の写しを返す呼び手にも同じ観測欄を見せる
                seed["last_fired"] = life
                seed["fire_count"] = stored["fire_count"]
                seed["miss_streak"] = 0

    def _stored_seed(self, seed):
        """`current_seeds` の写しなら id で引いた元の種子、倉庫の dict そのものならそのまま。"""
        if any(s is seed for s in self.state["seeds"]):
            return seed
        found = self._find_seed(seed.get("id"))
        return seed if found is None else found

    @staticmethod
    def _kind_limits(include_dispositions):
        """注入索引の kind 別上限。`include_dispositions=True` (RAIYA_INJECT_DISPOSITIONS=1 の従来動作)
        では性向の上限を INDEX_MAX にする (全体の limit が効く)。"""
        limits = dict(INDEX_KIND_LIMITS)
        if include_dispositions:
            limits[DEFAULT_KIND] = INDEX_MAX
        return limits

    def _index_candidates(self, project, purpose, include_dispositions=False):
        """索引の候補 (上限適用前・並び替え済み)。superseded・取り下げ中の除外と project 絞り込みは両 purpose 共通。
        inject: kind 別の許可クラス (INJECTION_INDEX_CLASSES_BY_KIND) と kind 別上限 0 の kind を除く。
        consolidate: 全 kind・全クラス (LLM に reinforce/supersede の候補として見せる・§11.2)。"""
        # 判定は `_index_verdicts` だけで行い、ここは候補の集合を元の並び (倉庫の順を安定ソート) で返す。
        seeds = current_seeds(self.state["seeds"])
        picked = {
            id(seed)
            for seed, _, reason in self._index_verdicts(project, purpose, include_dispositions, seeds=seeds)
            if reason in (None, INDEX_REASON_MAX)
        }
        out = [seed for seed in seeds if id(seed) in picked]
        out.sort(key=_index_sort_key)
        return out

    def _index_verdicts(self, project, purpose, include_dispositions=False, limit=INDEX_MAX, fired_ids=frozenset(),
                        seeds=None):
        """索引の判定 (`index` / `seed_count` / `engine.explain_recall` の唯一の判定箇所・inspect spec §3.1)。

        戻り値: `current_seeds` が返す種子ごと (組は代表 1 件) の `(seed, included, reason)` のリスト。**状態は変えない** (seed は内部 state の
        dict そのもの、組の代表は写し)。並び = 載る種子 (本番の索引順) → 上限で落ちた候補 (索引の並び順) → 候補に
        ならなかった種子 (倉庫の順)。`reason` は載るとき None、落ちたときは最初に引っかかった理由
        (INDEX_REASON_*)。候補 (= `seed_count` が数える limit 前の件数) は reason が None か
        INDEX_REASON_MAX のもの。

        `purpose="consolidate"`: superseded → 取り下げ → project → 上限 (全 kind・全クラス・群なし)。
        `purpose="inject"` (layered-memory plan §2.3): superseded → 取り下げ → project → kind 0 → class → 双子 →
        発芽 (`fired_ids` = ① に描画される種子の id。出ない種子は ③ に落ちる) → 群 → 休眠 → 上限。群の段は代表の選び方が休眠に
        依存するので順序に依存する (他の検査は互いに独立で、順序は理由の表示だけを決める)。群の成員は代表 1 件
        (③ の 1 項目) に畳まれ、上限 (kind 別・`limit`) は項目単位で当たる。
        """
        if seeds is None:
            seeds = current_seeds(self.state["seeds"])
        if purpose == "inject":
            return self._inject_index_plan(project, include_dispositions, limit, fired_ids, seeds=seeds)["verdicts"]
        candidates = []
        rejected = []
        for seed in seeds:
            if _is_superseded(seed):
                rejected.append((seed, False, INDEX_REASON_SUPERSEDED))
                continue
            if is_withdrawn(seed):
                rejected.append((seed, False, INDEX_REASON_WITHDRAWN))
                continue
            if not _project_matches(seed, project):
                rejected.append((seed, False, INDEX_REASON_PROJECT))
                continue
            if kind_spec(_seed_kind(seed)) is None:
                rejected.append((seed, False, INDEX_REASON_UNKNOWN_KIND))
                continue
            candidates.append(seed)
        candidates.sort(key=_index_sort_key)
        included = candidates[:limit]
        over = candidates[len(included):]
        verdicts = [(seed, True, None) for seed in included]
        verdicts += [(seed, False, INDEX_REASON_MAX) for seed in over]
        return verdicts + rejected

    @staticmethod
    def _group_members(seeds, by_seed):
        """群の番号 -> 成員の種子 (群の並び = `_index_sort_key` の安定ソート)。"""
        members_of = {}
        for seed in seeds:
            gi = by_seed.get(id(seed))
            if gi is not None:
                members_of.setdefault(gi, []).append(seed)
        for members in members_of.values():
            members.sort(key=_index_sort_key)
        return members_of

    def _inject_index_plan(self, project, include_dispositions, limit, fired_ids, shadows=None, grouping=None,
                          input_text=None, seeds=None):
        """inject 用の索引判定の本体。戻り値 dict: verdicts (`_index_verdicts` の形)・entries (載る項目
        `[(seed, group 番号 or None)]`・③ の順)・total (limit 前の項目数)。状態は変えない。
        `shadows` / `grouping` (= `(groups, by_seed, members_of)`) は `_circle_verdicts` が 1 回だけ計算して渡す。
        `input_text` (今の入力だけ・省略可) があれば、並びは kind → 入力との関わり (`_index_relevance`、多いほど先) →
        クラス → 強度降順 (index-reach spec §7、#106)。None / 連なりが空なら関わりを飛ばした kind → クラス → 強度降順。
        どちらも同点は後に植わったもの (倉庫の順で後ろ) が先 (spec 2026-12-23-index-relevance-design R2)。承認だけの入力は
        承認の語を除いた残りで測る (`_without_approval`)。"""
        if seeds is None:
            seeds = current_seeds(self.state["seeds"])
        limits = self._kind_limits(include_dispositions)
        if shadows is None:
            shadows = _twin_shadows(seeds)
        if grouping is None:
            groups, by_seed = _seed_groups_by_seed([s for s in seeds if _project_matches(s, project)])
            grouping = (groups, by_seed, self._group_members(seeds, by_seed))
        groups, by_seed, members_of = grouping
        pos = {id(seed): i for i, seed in enumerate(seeds)}
        no_enjou = {
            gi for gi, members in members_of.items() if not any(m.get("sansho") == "圓成實" for m in members)
        }
        slots = []          # 種子ごとの [seed, reason or None]。None は後段 (群) で決まる
        slot_of = {}
        reached = {}        # 群番号 -> 双子までの門を通った成員 (群の並び)
        singles = []
        for seed in seeds:
            slot = [seed, None]
            slots.append(slot)
            slot_of[id(seed)] = slot
            if _is_superseded(seed):
                slot[1] = INDEX_REASON_SUPERSEDED
                continue
            if is_withdrawn(seed):
                slot[1] = INDEX_REASON_WITHDRAWN
                continue
            if not _project_matches(seed, project):
                slot[1] = INDEX_REASON_PROJECT
                continue
            kind = _seed_kind(seed)
            if limits.get(kind, 0) <= 0:
                slot[1] = INDEX_REASON_KIND_ZERO
                continue
            if seed.get("sansho") not in INJECTION_INDEX_CLASSES_BY_KIND.get(kind, ()):
                slot[1] = INDEX_REASON_CLASS
                continue
            if id(seed) in shadows:
                slot[1] = INDEX_REASON_TWIN.format(shadows[id(seed)])
                continue
            if _is_int(seed.get("id")) and seed["id"] in fired_ids:
                slot[1] = INDEX_REASON_FIRED
                continue
            gi = by_seed.get(id(seed))
            if gi in no_enjou:
                gi = None   # 生きた圓成實が無い群 (B8) は群として扱わず、成員を 1 件ずつ今の規則で判定する
            if gi is None:
                absent = _absent_local_paths(seed)
                if absent:
                    slot[1] = INDEX_REASON_DORMANT.format(", ".join(absent))
                    continue
                singles.append(seed)
            else:
                reached.setdefault(gi, []).append(seed)
        candidates = [(seed, None) for seed in singles]
        for gi, members in reached.items():
            group = groups[gi]
            label = group["label"]
            all_members = members_of[gi]
            # reached は倉庫の順に溜まるので、代表選び (と B10 の stat 順) は群の並びに直す。
            order = {id(m): i for i, m in enumerate(all_members)}
            members = sorted(members, key=lambda m: order[id(m)])
            fired_members = [m["id"] for m in all_members if m.get("id") in fired_ids]
            if isinstance(project, str) and group["project"] is None:
                for m in members:
                    slot_of[id(m)][1] = INDEX_REASON_GLOBAL_GROUP.format(label)
                continue
            if fired_members:
                for m in members:
                    slot_of[id(m)][1] = INDEX_REASON_GROUP_FIRED.format(label, min(fired_members))
                continue
            rep = None
            for m in members:
                if rep is not None:
                    slot_of[id(m)][1] = INDEX_REASON_GROUP_MEMBER.format(label, rep["id"])
                    continue
                absent = _absent_local_paths(m)
                if absent:
                    slot_of[id(m)][1] = INDEX_REASON_DORMANT.format(", ".join(absent))
                else:
                    rep = m
            if rep is not None:
                candidates.append((rep, gi))
        runs = _input_runs(_without_approval(input_text))
        if runs:
            index = _run_index(runs)   # 1 回だけ作る (この呼び出しの中だけの局所の値。保存しない)
            relevance = {}   # この呼び出しの中だけ (id(seed) → 関わり。保存しない): 並べ替えと over の並べ直しで使い回す

            def order_key(pair):
                seed = pair[0]
                rel = relevance.get(id(seed))
                if rel is None:
                    rel = relevance[id(seed)] = _index_relevance(seed, runs, index=index)
                return (_kind_rank(_seed_kind(seed)), -rel) + sansho.sansho_sort_key(seed)
        else:
            def order_key(pair):
                return _index_sort_key(pair[0])
        candidates.sort(key=lambda pair: (order_key(pair), -pos[id(pair[0])]))   # 同点は後に植わったものが先
        taken = {}
        picked = []
        capped = []
        for pair in candidates:
            kind = _seed_kind(pair[0])
            if taken.get(kind, 0) >= limits.get(kind, 0):
                capped.append(pair)
                continue
            taken[kind] = taken.get(kind, 0) + 1
            picked.append(pair)
        included = picked[:limit]
        over = sorted(picked[len(included):] + capped, key=order_key)   # 安定ソート: 同点は上の並び (新しい順) のまま
        verdicts = [(seed, True, None) for seed, _ in included]
        verdicts += [(seed, False, INDEX_REASON_MAX) for seed, _ in over]
        verdicts += [(slot[0], False, slot[1]) for slot in slots if slot[1] is not None]
        # 理由が付かないまま残る種子は無い (候補は included / over のどちらかに入る)。
        return {"verdicts": verdicts, "entries": included, "total": len(candidates)}

    def _circle_verdicts(self, input_text, context_texts=(), project=None, include_dispositions=True,
                         fired_limit=None):
        """recall / explain_recall の唯一の判定 (layered-memory plan §2.1)。状態は変えない。

        種子の走査・`_twin_shadows`・`_seed_groups_by_seed` を 1 回ずつ行い、`_germination_verdicts` と
        inject 用の `_index_verdicts` (fired_ids つき) を 1 回ずつ呼ぶ。休眠の stat は path ごとに高々 2 回
        (発芽で 1 回・③ の代表選びで 1 回)。戻り値 dict の seed は内部 state の dict そのもの、組の代表は写し (呼び手は書き換えない)。
        `fired_limit` = ① の描画件数 (None なら発芽した全件)。germination / fired_ids (発芽した全件) / index (3 つ組の列) / entries (`[{"seed","group"}]`・③ の順) / entry_total /
        siblings (② の材料) / global_counts (④ の材料。project が str のときだけ)。"""
        seeds = current_seeds(self.state["seeds"])   # 1 回の想起で同じ列を使い回す (双子・群の鍵は id(seed))
        # 値の食い違いを運ぶ対は双子と群の両方が読むので、この想起の中で 1 度だけ作る (要るときだけ・呼び出しをまたいで残さない)。
        # 対は同じ project の 2 種子だけで決まるので、project で絞った列の分は全体の分に含まれる。
        found = []

        def carriers_of():
            if not found:
                found.append(_value_carriers(seeds))
            return found[0]
        shadows = _twin_shadows(seeds, carriers_of)
        germination = self._germination_verdicts(
            input_text, context_texts, project, include_dispositions, shadows=shadows, seeds=seeds
        )
        fired = [seed for seed, did_fire, _, _ in germination if did_fire]
        fired_ids = {seed["id"] for seed in fired if _is_int(seed.get("id"))}
        # ① が実際に描画する発芽種子 (ego_weight が件数 `fired_limit` を決める)。③ の重複除去と ② はこれだけを見る:
        # 発芽したが ① に出ない種子は今までどおり ③ に落ちる (情報を落とさない)。
        rendered = fired if fired_limit is None else fired[:fired_limit]   # fired は既に発芽の順 (manas と同じ集合)
        rendered_ids = {seed["id"] for seed in rendered if _is_int(seed.get("id"))}
        groups, by_seed = _seed_groups_by_seed([s for s in seeds if _project_matches(s, project)], carriers_of)
        members_of = self._group_members(seeds, by_seed)
        plan = self._inject_index_plan(
            project, include_dispositions, INDEX_MAX, rendered_ids, shadows=shadows, grouping=(groups, by_seed, members_of),
            input_text=input_text, seeds=seeds,
        )
        hidden_ids = {seed.get("id") for seed in seeds if id(seed) in shadows}
        siblings = []
        for gi, group in enumerate(groups):
            members = members_of.get(gi, [])
            group_fired = [m["id"] for m in members if m["id"] in rendered_ids]
            if not group_fired or not any(m.get("sansho") == "圓成實" for m in members):
                continue
            siblings.append({
                "group": copy.deepcopy(group),
                "fired_ids": group_fired,
                "listable_ids": [m["id"] for m in members if m["id"] not in rendered_ids and m["id"] not in hidden_ids],
            })
        global_counts = []
        if isinstance(project, str):
            for kind in VALID_KINDS:
                sizes = [g["size"] for g in groups if g["project"] is None and g["kind"] == kind]
                if sizes:
                    global_counts.append({"kind": kind, "groups": len(sizes), "seeds": sum(sizes)})
        return {
            "germination": germination,
            "fired_ids": fired_ids,
            "index": plan["verdicts"],
            "entries": [
                {
                    "seed": seed,
                    # ③ の群の代表 = 休眠を見て選ばれた種子 (構造上の先頭 `group["representative"]` とは違うことがある)
                    "group": dict(copy.deepcopy(groups[gi]), representative=seed.get("id")) if gi is not None else None,
                }
                for seed, gi in plan["entries"]
            ],
            "entry_total": plan["total"],
            "siblings": siblings,
            "global_counts": global_counts,
        }

    def index(self, project=None, purpose="inject", limit=INDEX_MAX, include_dispositions=False):
        """想起/統合の索引 (改修4 §6・改修5 §6.3)。deep copy の list。

        `project`: 現在の project (str)、None (全域の種子のみ)、または統合窓の project 集合。
        全域 (`project=None`) の種子は常に載る。
        `purpose="inject"`: kind ごとの上限 (INDEX_KIND_LIMITS)・kind 別の許可クラス。再開点と
        性向は上限 0 = 載らない。`include_dispositions=True` (従来動作) なら性向 (圓成實) も載る。
        `purpose="consolidate"`: 全 kind・全クラスを `limit` まで。
        順序 = kind → クラス → 強度降順。同点は inject が後に植わったもの先、consolidate が倉庫の順。
        """
        return [
            copy.deepcopy(seed)
            for seed, included, _ in self._index_verdicts(project, purpose, include_dispositions, limit=limit)
            if included
        ]

    def consolidation_view(self, projects, texts, related_max=50, groups_max=20):
        """統合プロンプトの既存記録の入力 (層化 B5・読むだけ・何も書かない)。

        `projects`: 窓の project 集合 (None 含む)。`texts`: プロンプトに載る本文そのもの (呼び手が
        切り詰め済みで渡す)。`related`: 生きた (superseded でも取り下げ中でもない) ∧ project が合う ∧
        一致した縁が `_needed_conditions(kind)` 以上の種子 (発芽と同じ照合。強度・GERMINATION_MAX・
        kind/クラスの門・双子・休眠は使わない)。並びは (kind → 当たった縁の異なり語の数の降順 → クラス → 強度降順)、同点は倉庫の順 (安定ソート)
        で、先頭 `related_max` 件 (既定 50)。異なり語の数え方は `germination_sort_key` と同じ。
        `groups`: 生きた ∧ project が合う種子への `seed_groups` の先頭 `groups_max` 群 (群の並びのまま)。
        各群は群の dict の深いコピーに `rep` (構造上の代表の種子・stat はしない) を足したもの。
        戻り値: {"related", "related_total", "groups", "groups_total"}。深いコピーは返す分だけ。
        """
        texts_n = [sansho._n(t or "").lower() for t in (texts or [])]
        live = [
            s for s in current_seeds(self.state["seeds"])
            if is_live(s) and _project_matches(s, projects) and kind_spec(_seed_kind(s)) is not None
        ]
        match_memo = {}
        related = []
        for s in live:
            matched = _matched_conditions(s, texts_n, match_memo)
            if len(matched) >= _needed_conditions(_seed_kind(s)):
                n = len({sansho._n(c).lower() for c in matched})
                related.append(((_kind_rank(_seed_kind(s)), -n) + sansho.sansho_sort_key(s), s))
        related.sort(key=lambda pair: pair[0])
        related = [s for _, s in related]
        groups, by_seed = _seed_groups_by_seed(live)
        shown_groups = []
        for gi, g in enumerate(groups[:groups_max]):
            row = copy.deepcopy(g)
            # 代表は id でなく同一性で引く (id が重複しても別の種子を混ぜない・`group_of` と同じ)。
            rep = next((s for s in live if by_seed.get(id(s)) == gi and s["id"] == g["representative"]), None)
            row["rep"] = copy.deepcopy(rep)
            shown_groups.append(row)
        return {
            "related": [copy.deepcopy(s) for s in related[:related_max]],
            "related_total": len(related),
            "groups": shown_groups,
            "groups_total": len(groups),
        }

    def resume_point(self, project):
        """同 project (または全域) の、superseded でも取り下げ中でもない 再開点 を 1 件返す (無ければ None)。
        同 project の 再開点 があればその中で id 最大、無ければ全域 (project が str でない) の中で id 最大 (#135 S2)。
        同 project に 1 件の特則 (§5.3) で通常は高々 1 件。imprint の `_live_resume_point` は別 (完全一致)。
        再開点 は組にならない (強化も類似の併合もせず置き換えだけ) ので、`current_seeds` を通さず生の列を読む。"""
        found = None
        found_global = None
        for seed in self.state["seeds"]:
            if _seed_kind(seed) != "再開点" or not is_live(seed):
                continue
            if _seed_project(seed) is None:
                if found_global is None or seed["id"] > found_global["id"]:
                    found_global = seed
                continue
            if _seed_project(seed) != project:
                continue
            if found is None or seed["id"] > found["id"]:
                found = seed
        if found is None:
            found = found_global
        return copy.deepcopy(found) if found is not None else None

    def seed_count(self, project=None, purpose="inject", include_dispositions=False):
        """`index(project, purpose)` の limit 前の該当件数 (ヘッダの「全 M 件」用)。"""
        return len(self._index_candidates(project, purpose, include_dispositions))

    # --- 熏習 (現行熏種子) ---
    @staticmethod
    def _turn_record(window):
        """imprint_log の turn 欄: plain Turn 1 件=従来スナップショット / 全て台帳の往復=ledger_ids /
        それ以外=スナップショットの list。"""
        ids = [_ledger_id(t) for t in window]
        snapshots = []
        for t in window:
            snapshot = {"user_text": t.user_text, "assistant_text": t.assistant_text}
            if isinstance(t, sansho.ObservedTurn):   # 観測の往復は観測の本文と在処も写す (台帳外の往復の evidence の写しと同じ 2 鍵)
                snapshot["observation_text"] = t.observation_text
                snapshot["observation_ref"] = t.observation_ref
            snapshots.append(snapshot)
        if len(window) == 1 and ids[0] is None:
            return snapshots[0]
        if all(i is not None for i in ids):
            return {"ledger_ids": ids}
        return {"turns": snapshots}

    def _find_seed(self, seed_id):
        """target_id で種子を引く (無ければ None)。bool は int の派生型で `True == 1` が
        成り立ち、`target_id: true` が id=1 の種子を書き換えてしまうため明示的に除外する。"""
        if not isinstance(seed_id, int) or isinstance(seed_id, bool):
            return None
        for seed in self.state["seeds"]:
            if seed["id"] == seed_id:
                return seed
        return None

    def group_of(self, seed_id):
        """読み取り専用: `get_by_ids` と同じ種子 (id が最初に一致するもの) を見つけ、その bucket の生きた種子で
        群を計算し、その種子を含む群の deep copy を返す (1 件・生きていない・無ければ None)。
        照合は object の同一性で行い、id の再照合はしない。何も書かない。"""
        if not _is_int(seed_id):
            return None
        target = next((s for s in self.state["seeds"] if s["id"] == seed_id), None)
        if target is None or not is_live(target):
            return None
        bucket = (_seed_kind(target), _seed_project(target))
        peers = [s for s in self.state["seeds"] if is_live(s) and (_seed_kind(s), _seed_project(s)) == bucket]
        groups, by_seed = _seed_groups_by_seed(peers)
        gi = by_seed.get(id(target))
        return copy.deepcopy(groups[gi]) if gi is not None else None

    def withdraw(self, seed_id, record):
        """種子を取り下げる (欄 `withdrawn` を立て history に積む)。record の deep copy を返す。
        **save しない** (呼び元の `_locked` が永続化する)。superseded の種子も取り下げられる。"""
        seed = self._find_seed(seed_id)
        if seed is None:
            raise WithdrawalRefused("種子 #{} は無い".format(seed_id))
        if is_withdrawn(seed):
            raise WithdrawalRefused("種子 #{} は既に取り下げ済み".format(seed_id))
        seed["withdrawn"] = copy.deepcopy(record)
        seed.setdefault("history", []).append(
            _history_entry(seed, self.current_life, "withdrawn", withdrawn=copy.deepcopy(record))
        )
        return copy.deepcopy(record)

    def set_replaced_by(self, seed_id, new_id):
        """置き換えが書いた種子 id を、取り下げ record と最後の withdrawn history 行に立てる。save しない。"""
        seed = self._find_seed(seed_id)
        if seed is None or not is_withdrawn(seed):
            raise WithdrawalRefused("種子 #{} は取り下げられていない".format(seed_id))
        if not isinstance(seed["withdrawn"], dict):
            raise WithdrawalRefused("種子 #{} の取り下げ記録の形が不正".format(seed_id))
        seed["withdrawn"]["replaced_by"] = new_id
        for row in reversed(seed.get("history", [])):
            if isinstance(row, dict) and row.get("reason") == "withdrawn" and isinstance(row.get("withdrawn"), dict):
                row["withdrawn"]["replaced_by"] = new_id
                break

    def restore(self, seed_id, record):
        """取り下げを戻す (欄を None に、history に復帰行)。record の deep copy を返す。save しない。"""
        seed = self._find_seed(seed_id)
        if seed is None:
            raise WithdrawalRefused("種子 #{} は無い".format(seed_id))
        if not is_withdrawn(seed):
            raise WithdrawalRefused("種子 #{} は取り下げられていない".format(seed_id))
        seed["withdrawn"] = None
        seed.setdefault("history", []).append(
            _history_entry(seed, self.current_life, "restored", restored=copy.deepcopy(record))
        )
        return copy.deepcopy(record)

    def imprint(self, turns, proposal, replacement_for=None, injected_by_turn=None, session_by_turn=None):
        """提案を熏習する (記憶機能設計書§3.3〜§3.5・改修4 §5)。

        1. `sansho.evaluate_proposal(proposal, window)` で三性ゲート判定 (窓=Turn または
           Turn の列。それ以外は TypeError = KUN-7)。
        2. 判定を問わず imprint_log へ 1 行追記 (KUN-1)。
        3. 遍計所執 -> quarantine。縁が全滅 -> 却下。
        4. 圓成實/依他起: proposal["action"] に従う。
           - "supersede" + target_id: 提案クラスの rank が target 以下 (圓成實は何でも、
             依他起は依他起のみ=越境禁止) なら、旧値を history に追記して content/conditions/
             polarity/sansho を置換、evidences 追記。strength は今回の接地した往復の数から数え直し
             (旧い強度は history の項の `strength`)。同じ記 (content・縁の鍵の集合・class が同じ) は変えない。
             値が替わるときは history の項に `evidences_before` (今回の分を足す前の evidences の件数 = 閾値 §8 の世代の境) も書く。
             値を言っていない 依他起 の 決定 は assistant の span の句で事を分け、新しい言が名指さない値の事が残れば new に倒す
             (SPA #6、`_untouched_ratified_value`。承認の対の提案は除く。横断 supersede でも同じ門)。
           - "reinforce" + target_id: 同クラス∧同 kind∧同 project∧superseded でない∧取り下げ中でない∧縁を必要語数共有∧
             値が食い違わない なら、相手を書き換えず新しい種子を植える。本文が相手と似れば (2-gram Jaccard >= 閾値) `same_as`
             で組にする (読むときに `current_seeds` が強さを足す。spec 2026-12-23-one-saying-one-seed-impl §3)。
           - 条件を満たさない supersede/reinforce と "new": 新しい種子 (strength = 接地した往復の数)。既存の種子への類似併合はしない
             (取り下げ照合と双子照合の門だけ)。満たさなかった理由は reason に注記する。
           - 記録のみの規則 (D・R・R'・SC'・EC2'・R'-new・双子照合) に当たった提案の分かれ方は `_on_record_only`。
           - supersede が成立したら横断 supersede (改修5 §5.2): 同 project∧同 kind で接地済み縁を
             2 語以上共有する他の種子に superseded_by を立てる (越境は不可)。表の欄 `horizontal_supersede` が偽の
             kind (試行) では隠さない (名指した種子だけが替わる)。
        `session_by_turn` (#145 X1/X2b・既定 None = 効かない): 窓と同じ順の座 (session_id、str 以外は None という
        1 つの座) のリスト。座が 2 つ以上混ざる窓では、span の座の集合の共通部分が空なら主の座の span だけ残して
        判定し直し (X2b)、ゲートが接地させた縁が span の座のどの往復にも無ければ記録のみ (X1)。人の置き換えでは効かない。
        改修5: kind は形の検査 (`_resolve_kind`・§4.3) で読み替え/却下、project は接地した往復から
        (`_window_project`・§4.2。跨げば却下)、再開点 は同 project 1 件の特則 (§5.3)。

        strength は span の本数ではなく**接地した往復の数**で数える (改修4)。同じ往復から
        同趣旨の引用を 2 本挙げれば strength 2 = 依他起でも即発芽、という抜け道を塞ぐため:
        裏付けの厚みを決めるのは提案の書き方ではなく、別々の往復で観測されたかどうか。組の強さは読むときに別々の往復で数える。
        evidences には (重複を除いた) span を全て記録する。
        種子は削除されない。content が変わるのは supersede だけで、旧値は history に残る。

        `replacement_for` (int の取り下げ種子 id・既定 None): 人間の置き換えとして呼ばれたとき、理由に由来の注記を足す。
        規則は変えない。
        imprint は save しない (永続化は呼び元の `_locked` の 1 回だけ。standalone の呼び手は `commit()`)。

        戻り値: {"sansho","decision","grounded_conditions","reason","spans","seed","is_new",
        "kind","project"} (+ 取り下げ照合 時 "withdrawn_match": W の id・seed=None・is_new=None、
        双子照合 時 "twin_match": H の id・seed=None・is_new=None・H は不変 (#78)、
        組になったとき is_new=True・"same_as": 相手 (代表) の id・seed=組の写し (強さは和)・"reinforced": True
        (復唱の組は "reinforced": False と "same_as_echo": True)、
        user span 0 本の提案が user の逐語を持つ種子への明示 reinforce で記録のみのとき "user_span_match": その id・seed=None・is_new=None・種子は不変 (decision は三性のまま、#101 D)、同 session で注入済みの種子への assistant だけの言い直し (R, #105) は "echo_match" で同形、user の span を持つ提案でも、注入済みの 依他起 の種子 S の縁をすべて span が言い、その値 (assistant の span にだけ在る縁) を user の span が言わず持ち込みも無ければ "echo_match" で同形 (R', Issue #1。強める側 = 明示 reinforce、植える側 = 決定・回避策の新規の直前で S と同じ kind・project のとき。どちらも content が値を言い (e5)、利用者と答えが共有する ASCII の連が S に無いものを持たず (e6)、値の縁がどれも ASCII の連を持つ (e7) ときだけ = 値の交代は止めない)、依他起 の提案 (kind 決定・回避策・性向 のみ、所在 は除外 §7.2) が同 kind・同 project の生きた 圓成實 と content 同一 (`sansho._n` + strip + casefold・§7.1) ∧ 縁共有 なら新規の直前に "settled_match" (SC', #152) で同形、+ supersede 時 "superseded": True と "also_superseded": [ids]、
        遍計所執時 "quarantine_entry": 記帳した観測用エントリ。
        却下 (decision "reject") のときは kind/project が無いことがある)。
        """
        window = sansho.as_window(turns)
        # O0: 観測の窓に座を渡さない (座の経路は user・assistant の本文だけで当て直すので観測の span で外れる)。imprint_log に書く前に上げる。
        if session_by_turn is not None and _is_observed_window(window):
            raise TypeError("観測の窓 (ObservedTurn) には session_by_turn を渡せません (座の経路は観測の本文を見ません)")
        decision = sansho.evaluate_proposal(proposal, window)
        life = self.state["life"]
        rec = _ImprintRecord(life, self._turn_record(window), proposal, decision)
        self.append_imprint_log(rec.log_entry)

        if decision["decision"] == "reject":
            return rec.result

        if decision["decision"] == "遍計所執":
            return self._quarantine_proposal(proposal, decision, life, rec)

        seeds, rep_of, originals = _current_view(self.state["seeds"])   # 相手選びと判定はこの列だけを読む
        if rep_of and injected_by_turn is not None:   # 注入済みの id も後ろの員は代表に読み替える
            injected_by_turn = {
                i: {rep_of[x]["id"] if x in rep_of else x for x in ids} for i, ids in injected_by_turn.items()
            }
        reading = _read_proposal(window, proposal, decision, life, rec, replacement_for, injected_by_turn, session_by_turn)
        if reading is None:
            return rec.result
        withdrawn_back = {
            s["id"]: s for s in self.state["seeds"]
            if rep_of and is_withdrawn(s) and s.get("id") in rep_of and originals[id(rep_of[s["id"]])] is not s
        }
        judge = _ImprintJudge(reading, rec, seeds, rep_of, originals, withdrawn_back)
        choice = self._choose_target(reading, rec, judge)   # 段 6
        if choice is None:
            return rec.result
        action, target = choice
        excluded = None   # 段 7 が門で倒した target (段 9・10・12 だけが見る)
        if action == "supersede":
            done, excluded = self._supersede_target(target, reading, rec, judge)   # 段 7
            if done:
                return rec.result
        if action == "reinforce" and self._reinforce_target(target, reading, rec, judge):   # 段 8
            return rec.result
        # 段 9〜12 (順は 取り下げ照合 → 双子照合 → SC' → EC2' → R'-new)。当たれば記録のみ (または復唱の組) で終わる。
        for step in (self._match_similar, self._match_settled, self._match_echo, self._match_request_echo):
            if step(target, excluded, reading, rec, judge):
                return rec.result
        return self._plant_seed(reading, rec)   # 段 13

    def _quarantine_proposal(self, proposal, decision, life, rec):
        """段 1: 遍計所執 (非接地) の提案を隔離に記帳して終わる (改修5 §4.3)。隔離を書く段はここだけ (追記は `_append_quarantine`。種子は書かない)。
        戻り値は `imprint` の戻り値 (`rec.result`)。"""
        content, polarity = _content_and_polarity(proposal)
        # 隔離は形の検査より先 (改修5 §4.3「遍計所執は従来どおり先に quarantine」): 非接地の観測記録を
        # kind の形で失わない。隔離行の kind は自己申告が列挙にあればそれ、無ければ 性向。
        raw_kind = proposal.get("kind")
        entry = {
            "id": self.state["next_quarantine_id"],
            "content": content,
            "conditions": list(decision["grounded_conditions"]),
            "polarity": polarity,
            "sansho": "遍計所執",
            "kind": raw_kind if raw_kind in VALID_KINDS else DEFAULT_KIND,
            "project": None,  # 非接地なので往復に帰属しない
            "life": life,
            "reason": decision["reason"],
        }
        self.state["next_quarantine_id"] += 1
        self._append_quarantine(entry)
        rec.result["quarantine_entry"] = copy.deepcopy(entry)
        rec.result["kind"] = entry["kind"]
        rec.result["project"] = None
        return rec.result

    def _append_quarantine(self, entry):
        """遍計所執の観測記録を 1 行足す (上限超過は古い順に落とす: 記憶機能設計書§3.4「quarantine(上限付き)」)。"""
        self.state["quarantine"].append(entry)
        self._quarantine_pending.append(entry)  # 保存時に直列化する
        if len(self.state["quarantine"]) > QUARANTINE_MAX:
            self.state["quarantine"] = self.state["quarantine"][-QUARANTINE_MAX:]

    def _choose_target(self, reading, rec, judge):
        """段 6: action と target を決める。再開点 の特則 (同 project に 1 件) で action を supersede に読み替える。
        却下するときは理由を `rec` に書いて None、そうでなければ `(action, target)`。種子は書かない。"""
        proposal = reading.proposal
        action = proposal.get("action")
        if action not in VALID_ACTIONS:
            action = "new"
        target = judge.find(proposal.get("target_id"))

        # 再開点 の特則 (改修5 §5.3): 同 project に 1 件。既存があれば action を問わずそれを
        # target にした supersede に読み替える。クラスは問わない: 依他起の再開点が圓成實の再開点を
        # 置換してよい (2026-10-22 に §12.2 の却下を覆した。WM-3 勝義無性=世代交代可能性を保つ。
        # 旧値は history に残る)。他の kind の越境禁止と、クラス跨ぎの併合/reinforce 禁止は残す。
        if reading.kind == "再開点":
            existing = _live_resume_point(judge.seeds, reading.project)
            # B (#101): 既存が無く新規になる 再開点 は 圓成實 (全 span が user 接地) のみ。
            if existing is None and reading.sansho_class != "圓成實":
                rec.reject(RESUME_NEW_ENJOUJITSU_ONLY)
                return None
            # RH2 (#129, spec 2026-11-04-resume-hearsay-design §5.2/§7): user の span が無く、ゲートが接地させた assistant の span の
            # どれかに伝聞の印があれば、既存を置き換えず記録のみ。既存の class・user の span は問わない。人の置き換えは除外。
            if (
                existing is not None
                and not reading.proposal_has_user_span
                and reading.replacement_for is None
                and any(
                    sp.get("sansho") != "圓成實" and _has_marker(sansho._n(sp["span"]), HEARSAY_MARKERS)
                    for sp in reading.decision["spans"]
                )
            ):
                rec.reject(RESUME_HEARSAY_RECORD_ONLY)
                return None
            if existing is not None:
                if action != "supersede" or target is not existing:
                    rec.note("再開点: 同 project の既存 #{} を target にした supersede に読み替える".format(existing["id"]))
                action = "supersede"
                target = existing
        return action, target

    def _supersede_target(self, target, reading, rec, judge):
        """段 7: action が supersede の提案の置き換え。成立すれば種子を書き換え (横断の分は `_supersede_siblings`)、`(True, None)`。
        成立しなければ理由を `rec` に書き、`(False, 外す相手)` を返す (外す相手 = 部分交代の門で倒した target。それ以外は None)。
        種子を書く 2 つの段の 1 つ (もう 1 つは `_plant_seed`)。"""
        kind = reading.kind
        excluded = None
        if target is None:
            rec.note("supersede 不可: target_id {!r} が存在しないため new として扱う".format(reading.proposal.get("target_id")))
        # 未分類 (sansho 欄の無い旧形式種子) は既定 0 = 圓成實と同じ最強ランクに置く。
        # sansho.py の発芽順が未分類を最弱に置くのとは逆向きだが、ここは「誰が誰を
        # 置換してよいか」の判定なので、素性の分からない種子ほど置換されにくい側
        # (依他起では置換できない) に倒すのが fail-closed。
        # 再開点だけは越境を見ない (上の特則で target は同 project の既存 1 件に固定済み)。
        elif (
            kind != "再開点"
            and sansho.SANSHO_RANK[reading.sansho_class] > sansho.SANSHO_RANK.get(target.get("sansho"), 0)
            and not judge.may_cross(target)
        ):
            rec.note("supersede 不可: 依他起は圓成實を置換できない(越境)ため new として扱う")
        elif kind != "再開点" and not reading.proposal_has_user_span and judge.holds_user_span(target):
            rec.note("supersede 不可: user の逐語を持つ種子は assistant だけの提案では置換できない")
        elif is_withdrawn(target):
            rec.note("supersede 不可: target が取り下げ中のため併合候補として扱う")
        elif not judge.target_fits(target):
            rec.note("supersede 不可: target の kind/project が違うか superseded のため new として扱う")
        elif (
            kind != "再開点"
            and reading.replacement_for is None
            and (
                (sp_untouched := _untouched_user_sentence(target, judge.sp_user_grounded(), judge.sp_touched_text)) is not None
                # SPA (#6): 値を言っていない 依他起 の 決定 は assistant の span の句で事を分ける。承認の対の提案は除く (EC2' で記録のみになるため)
                or (not reading.approval_pair_only
                    and (sp_untouched := _untouched_ratified_value(target, judge.sp_touched_text)) is not None)
            )
        ):
            # SP1'' (#122): 旧の user の文に、新しい言が触れていない記が残るなら部分交代 = 全体を置換せず new。
            # U (#122 §10.1) = 改める範囲を定めるのは user の言 (Q-C 導出 3); assistant の復唱 (所覺) は「触れた」に数えない。
            # 倒した提案は target に類似併合しない (新は新規に植える)。他の種子への併合は従来どおり。
            excluded = target
            rec.note("supersede 不可: 旧の記「{}」に新しい言が触れていない(部分交代)ため new として扱う".format(sp_untouched))
        else:
            # 強度 (spec 2026-11-28-supersede-strength-design §3.2): 値が替われば今回の接地分から数え直し、
            # 置き換える直前の強度は history の項に残す。同じ記 (content・縁の鍵の集合・class が同じ) は強度を変えない。
            same = _same_claim(target, reading.content, reading.grounded, reading.sansho_class)
            # 値が替わるときだけ、閾値 §8 の世代の境 (今回の分を足す前の evidences の件数) も残す (spec 2026-11-28-threshold-generation-design §3.2)。
            seed = judge.stored(target)   # 判定は代表 (写し)、書くのは元の種子
            # `seeds_before` = この時点の `next_id`。組では、これより前の員を数えない (spec 2026-12-23-one-saying-one-seed-impl §2・§9.7)。
            hist_extra = {} if same else {
                "evidences_before": len(seed.setdefault("evidences", [])), "seeds_before": self.state["next_id"]}
            seed.setdefault("history", []).append(
                _history_entry(seed, reading.life, "superseded", strength=seed["strength"], **hist_extra))
            seed["content"] = reading.content
            seed["conditions"] = list(reading.grounded)
            seed["polarity"] = reading.polarity
            seed["sansho"] = reading.sansho_class
            if not same:
                seed["strength"] = reading.gained
            seed.setdefault("evidences", []).extend(reading.evidence_entries)
            also = self._supersede_siblings(target, reading, rec, judge)
            rec.log_entry["seed_id"] = seed["id"]
            rec.result["seed"] = copy.deepcopy(seed)
            rec.result["is_new"] = False
            rec.result["superseded"] = True
            rec.result["also_superseded"] = also
            return True, None
        return False, excluded

    def _supersede_siblings(self, target, reading, rec, judge):
        """段 7 の横断 supersede (改修5 §5.2): 同 project ∧ 同 kind ∧ 新しい提案の接地済み縁を
        HORIZONTAL_SUPERSEDE_SHARED_CONDITIONS 語以上共有する他の種子に superseded_by を立てる。語の一致は完全一致
        (部分文字列・大文字小文字の違いは共有に数えない)。越境規則に従う: 依他起の提案は圓成實の種子を隠せない。
        削除も減衰もしない。隠した種子の id の列を返す。`_supersede_target` からだけ呼ぶ (種子を書く段の一部)。
        提案の kind が `HORIZONTAL_SUPERSEDE_KINDS` に無ければ (表の欄 `horizontal_supersede` が偽) 何もせず空の列を返す。"""
        kind = reading.kind
        if kind not in HORIZONTAL_SUPERSEDE_KINDS:
            return []
        also = []
        grounded_set = set(reading.grounded)
        for seed in judge.seeds:
            if seed is target or not is_live(seed):
                continue
            if _seed_kind(seed) != kind or _seed_project(seed) != reading.project:
                continue
            if sansho.SANSHO_RANK[reading.sansho_class] > sansho.SANSHO_RANK.get(seed.get("sansho"), 0):
                continue
            shared = grounded_set & set(seed_conditions(seed))
            if len(shared) < HORIZONTAL_SUPERSEDE_SHARED_CONDITIONS:
                continue
            if kind != "再開点" and reading.replacement_for is None:
                untouched = _untouched_user_sentence(seed, judge.sp_user_grounded(), judge.sp_touched_text)
                if untouched is None and not reading.approval_pair_only:
                    untouched = _untouched_ratified_value(seed, judge.sp_touched_text)   # SPA (#6)
                if untouched is not None:
                    rec.note("横断 supersede 見送り: #{} の記「{}」に新しい言が触れていない(部分交代)".format(seed["id"], untouched))
                    continue
            stored = judge.stored(seed)
            stored.setdefault("history", []).append(
                _history_entry(stored, reading.life, "superseded_by", superseded_by=target["id"])
            )
            stored["superseded_by"] = target["id"]
            also.append(seed["id"])
        if also:
            rec.note("横断 supersede: #{} が {} を隠した".format(target["id"], also))
        return also

    def _groupable(self, partner, reading, judge, excluded, any_place=False):
        """提案の新しい種子を `partner` (読む列の種子) と `same_as` の組にしてよいか (spec 2026-12-23-one-saying-one-seed-impl §9.1・§9.3・§9.5):
        相手が生きていて、種類と project が提案と同じで、本文が似る。人の置き換え・部分交代の門で倒した相手・値の食い違う相手 (VD) とは組にしない。
        `any_place` = 種類と project は見ない (§9.13: 復唱で、そこだけが違って組にできないかを見る)。"""
        return (
            reading.replacement_for is None
            and partner is not excluded
            and is_live(partner)
            and (any_place or (_seed_kind(partner) == reading.kind and _seed_project(partner) == reading.project))
            and _content_similar(partner.get("content"), reading.content)
            and not judge.vd_of(partner)
        )

    def _on_record_only(self, partner, note, key, reading, rec, judge, excluded):
        """記録のみの規則 (D・R・R'・SC'・EC2'・R'-new・双子照合) が相手 `partner` に当たった提案の分かれ方 (spec 2026-12-23-one-saying-one-seed-impl §3):
        利用者の言が無く、相手と本文が似るか答えの引用が相手の本文の半分以上を含む → 記録のみ。利用者の言が在り組にできる →
        復唱の組 (強さは足さない。双子照合は組にしない)。本文は似るのに種類か project が違うために組にできず、接地した縁がすべて相手の縁か
        本文に在る → 記録のみ (§9.13。植えると復唱のたびに行が増える。相手に無い縁を持ち込む提案は植える)。どれでもない → 理由に注記して次の段へ (False)。imprint を終えるなら True。
        記録のみの欄 (`key`) は記録のみにするときだけ書く (§9.4)。双子照合は `key="twin_match"`・`note=None`。"""
        similar = _content_similar(partner.get("content"), reading.content)
        if not reading.proposal_has_user_span:
            if similar or _quotes_partner(partner, reading.evidence_entries):
                if key == "twin_match":
                    rec.twin_match(partner, judge.shadows[id(partner)], reading.sansho_class)
                else:
                    rec.record_only(partner, note, key)
                return True
        elif key != "twin_match" and self._groupable(partner, reading, judge, excluded):
            if partner is judge.distrusted:
                # 当てにしなかった名指しの相手は組の相手にしない。植えると名指しなし (復唱の組に隠れる) より多く出るので、記録のみ (§9.16)。
                rec.record_only(partner, note, key)
                return True
            # どの規則が復唱と見たかを残す (規則の文の「記録のみ」より前)
            rec.note("#{} の復唱として組にする (強さは足さない)。当たった規則: {}".format(partner["id"], note.split("記録のみ")[0].rstrip(": ")))
            self._plant_seed(reading, rec, same_as=partner["id"], echo=True)
            return True
        elif (key != "twin_match" and _conditions_within(partner, reading.grounded)
              and self._groupable(partner, reading, judge, excluded, any_place=True)):
            rec.record_only(partner, note, key)
            return True
        passed = (_PASS_UNGROUPED_NOTE if similar else _PASS_UNLIKE_NOTE).format(partner["id"])
        if passed not in rec.result["reason"]:   # 同じ相手に 2 つの段が当たっても 1 度だけ
            rec.note(passed)
        return False

    def _withdrawn_by_content(self, target, reading, judge, named_only=False):
        """§9.16: 名指しの強化の腕の取り下げ照合。取り下げ中の種子 (組の後ろの員と、代表が取り下げ中の組の員を含む) のうち本文が最も似るものが、
        閾値以上で、比べる生きた種子のどれよりも似るなら `(報じる id, 似かた)`、そうでなければ None。本文だけを見る
        (縁だけが似る取り下げ中の種子では止めない)。取り下げ中の種子は、同じ project の superseded でないものを三性・種類を問わず照らす。
        比べる生きた種子は、同じ範囲の全部 (止める門) か、`named_only` なら名指された `target` だけ (名指しを当てにするかの判定。
        ほかの生きた種子が近いことは、名指された相手と組にしてよい理由にならない)。"""
        own = _content_ngrams(reading.content)
        gone_hit, gone_sim = None, 0.0
        live_sim = _jaccard(own, _content_ngrams(target.get("content"))) if named_only else 0.0
        for seed, hit, gate in judge.merge_candidates(self.state["seeds"]):
            gone = gate or is_withdrawn(seed)
            in_scope = _seed_project(seed) == reading.project and not _is_superseded(seed)
            if not in_scope and not (seed is target and not gone and not _is_superseded(seed)):
                continue
            sim = _jaccard(own, _content_ngrams(seed.get("content")))
            if gone:
                if sim > gone_sim:
                    gone_hit, gone_sim = hit, sim
            elif not named_only:
                live_sim = max(live_sim, sim)
        if gone_hit is None or gone_sim < MERGE_SIMILARITY_THRESHOLD or gone_sim <= live_sim:
            return None
        return gone_hit["id"], gone_sim

    def _reinforce_target(self, target, reading, rec, judge):
        """段 8: action が reinforce の提案の強化。植えた・記録のみにした (= imprint を終える) なら True、new として次の段へ進むなら理由を `rec` に書いて False。
        相手の種子は書き換えない (植えるのは `_plant_seed`)。"""
        proposal = reading.proposal
        kind = reading.kind
        # 植える・組にする・復唱の組にする、のどれよりも先に取り下げ照合 (§9.16)。利用者が中身を言っていない提案は広い範囲で止める。
        # 言った提案を狭い範囲で止めるのは、次の段の類似の門 (`_match_similar`)。
        if _withdrawn_gate_applies(reading):
            if not _user_stated_content(reading):
                gone = self._withdrawn_by_content(target, reading, judge)
                if gone is not None:
                    rec.withdrawn_match(gone[0], gone[1], reading.sansho_class)
                    return True
            # 原則: 名指しは、名指しなしより多くを戻さない (§9.16)。取り下げ中の種子の方が名指された相手より本文で近いなら、名指しを
            # 当てにせず、名指しなしと同じに次の段へ進む。後の段の復唱の規則も、この相手は組の相手にしない (`_on_record_only`)。
            if target is not None and self._withdrawn_by_content(
                    target, reading, judge, named_only=True) is not None:
                judge.distrusted = target
                rec.note("取り下げ中の種子の方が本文で近いので名指し #{} は当てにしない".format(target["id"]))
                return False
        if target is None:
            rec.note("reinforce 不可: target_id {!r} が存在しないため new として扱う".format(proposal.get("target_id")))
        elif target.get("sansho") != reading.sansho_class and not judge.may_cross(target):
            # D は越境判定より先に効く (#105): user span 0 本の提案が user の逐語を持つ種子を指すなら、
            # 越境で new に倒す前に記録のみの分かれ方にかける (出力は併合経路の D と同形)。
            # 取り下げ中・superseded・他 project の target は従来どおり new。双子として隠された H は同 class なのでこの腕に来ない。
            # kind は H で 性向 に読み替わりうるので、target の kind が提案の読み替え後 kind か自称 kind と同じなら対象とする。
            if (
                kind != "再開点"
                and reading.replacement_for is None
                and not reading.proposal_has_user_span
                and judge.holds_user_span(target)
                and _seed_project(target) == reading.project
                and not _is_superseded(target)
                and not is_withdrawn(target)
                and _seed_kind(target) in (kind, proposal.get("kind"))
                and self._on_record_only(
                    target, _D_NOTE.format(target["id"]), "user_span_match", reading, rec, judge, None)
            ):
                return True
            rec.note("reinforce 不可: クラスが一致しない(越境)ため new として扱う")
        elif is_withdrawn(target):
            rec.note("reinforce 不可: target が取り下げ中のため併合候補として扱う")
        elif not judge.target_fits(target):
            rec.note("reinforce 不可: target の kind/project が違うか superseded のため new として扱う")
        else:
            # 順序: 取り下げ (上の腕) → 双子照合 (#78) → D → R。
            if judge.shadows.get(id(target)) is not None:
                return self._on_record_only(target, None, "twin_match", reading, rec, judge, None)
            # D: 同クラスでも越境腕と同じく記録のみの分かれ方 (利用者裁定 2026-10-30)。縁の共有は見ない。
            # R' (Issue #1) は縁の共有より前に置く (値を言わない依頼文は共有 1 語で new に倒れうる)。
            hit = judge.d_r_rreq(target)
            if hit is not None:
                return self._on_record_only(target, hit[0], hit[1], reading, rec, judge, None)
            if not _shares_condition(target, reading.grounded):
                # D / R の後に置く: user の逐語を持つ種子・注入済みの種子への誤 target は記録のみが安全側 (人の裁定)。
                rec.note("reinforce 不可: target と縁を必要語数共有しないため new として扱う")
            elif not judge.vd_of(target):
                # VD (#3): 値の縁が食い違うなら下の return False で類似の照合へ進む。
                if self._groupable(target, reading, judge, None):
                    rec.note("#{} と同じとして組にする".format(target["id"]))
                    self._plant_seed(reading, rec, same_as=target["id"])
                else:
                    rec.note("#{} とは組にしない".format(target["id"]))
                    self._plant_seed(reading, rec)
                return True
        return False

    def _best_similar(self, reading, judge, excluded, shadow_on):
        """段 9 の候補選び: 候補集合から最良 1 件を選ぶ (最良は本文の似かた、同じなら類似度、それも同じなら倉庫の順。§9.17:
        縁が同じというだけの生きた種子が、同文の取り下げ中の種子を隠さない)。ただし取り下げ中の種子・双子の陰 (門番) が生きた種子に本文で
        勝てるのは本文の似かたが閾値以上のときだけで、閾値未満の門番と生きた種子は類似度、同じなら倉庫の順で比べる (縁だけが似る
        取り下げ中の種子が、どちらとも別の新しい提案を止めない)。候補の集め方は (best_any / best_seed の二本立てはやめた: 縁を共有しない生きた種子が
        類似度で勝って、取り下げ中の W を隠すのを防ぐ)。`(最良の種子か None, その類似度)`。種子は書かない。
          生きた (双子に隠されていない) 種子: 類似度 >= 閾値 ∧ 縁を min(2, 小さい側の縁数) 語以上共有 (片側の縁が 0 語なら共有扱い、#104)。
          取り下げ中の種子 (shadow_on。組の後ろの員は `merge_candidates` の門) と双子に隠された H: 類似度 >= 閾値のみ。これらは併合先でなく門番で、
          縁の共有を求めると縁の語の差し替えで人の取り下げ・双子照合を迂回できてしまう (HIGH の再発)。"""
        candidates = []   # (本文の似かた, 類似度, -倉庫の順, 当たったときの相手, 門番か)
        own = _content_ngrams(reading.content)
        for order, (seed, hit, gate) in enumerate(judge.merge_candidates(self.state["seeds"])):
            if (
                not judge.mergeable(seed)
                or ((gate or is_withdrawn(seed)) and not shadow_on)
                # 門で倒した target は生きた種子への類似併合から外す。双子として隠された H は双子照合のために残す。
                or (seed is excluded and judge.shadows.get(id(seed)) is None)
            ):
                continue
            score = _merge_similarity(seed, reading.content, reading.grounded)
            if score < MERGE_SIMILARITY_THRESHOLD:
                continue
            guard = gate or is_withdrawn(seed) or judge.shadows.get(id(seed)) is not None
            if not guard and (
                reading.kind not in SIMILARITY_MERGE_KINDS or not _shares_condition(seed, reading.grounded) or judge.vd_of(seed)
            ):
                continue
            candidates.append((_jaccard(own, _content_ngrams(seed.get("content"))), score, -order, hit, guard))
        live = [c for c in candidates if not c[4]]
        by_content, by_score = (lambda c: c[:3]), (lambda c: c[1:3])
        best_live = max(live, key=by_content, default=None)
        closest = max(live, key=by_score, default=None)
        # 門番は、生きた種子のどれにも勝つときだけ残る (本文が閾値以上なら本文で、未満なら類似度で)。
        guards = [
            c for c in candidates if c[4] and (
                not live
                or (c[0] >= MERGE_SIMILARITY_THRESHOLD and by_content(c) > by_content(best_live))
                or (c[0] < MERGE_SIMILARITY_THRESHOLD and by_score(c) > by_score(closest))
            )
        ]
        best = max(guards, key=by_content, default=best_live)
        best_seed, best_score = (None, 0.0) if best is None else (best[3], best[1])
        return best_seed, best_score

    def _match_similar(self, target, excluded, reading, rec, judge):
        """段 9: 類似の門。同クラス∧同 kind∧同 project∧superseded でない∧類似度>=閾値 の既存種子があっても併合しない
        (spec 2026-12-23-one-saying-one-seed-impl §3・§9.2)。門になるのは、最良の候補が取り下げ中の種子 (取り下げ照合・B4) か
        双子に隠された H (双子照合) のときだけで、最良が生きた種子なら次の段へ進む (False)。候補の選び方は `_best_similar`。
        無効: 人間の置き換え (replacement_for) と 再開点 (取り下げ照合の門)。
        クラス跨ぎの言い直しは止まらない (R5-3 の限界)。ただし 依他起 → 圓成實 の向きで content が同一 (正規化後) のものだけ
        SC' (#152) が新規植え付けの直前で止める (`_match_settled`。越境禁止は不変)。
        最良が W なら 取り下げ照合、H なら 双子照合の分かれ方 (`_on_record_only`)。終わるなら True。"""
        shadow_on = _withdrawn_gate_applies(reading)
        best_seed, best_score = self._best_similar(reading, judge, excluded, shadow_on)
        if best_seed is None:
            return False
        if is_withdrawn(best_seed):  # shadow_on のときだけ候補に入る
            rec.withdrawn_match(best_seed["id"], best_score, reading.sansho_class)
            return True
        if judge.shadows.get(id(best_seed)) is not None:
            return self._on_record_only(best_seed, None, "twin_match", reading, rec, judge, excluded)
        return False

    def _match_settled(self, target, excluded, reading, rec, judge):
        """段 10: SC' (#152, spec 2026-11-10-request-span-crossing-design §7 / §7.1 / §7.2): 新規植え付けの直前。依他起 の提案 (kind は 決定・回避策・性向 のみ = 再開点・所在 を除く。所在 は値が span に在る §7.2。人の置き換えも除く) が、
        同 kind・同 project の生きた 圓成實 E と content が同一 (`sansho._n` + strip + casefold で等しい・空は当たりにしない) ∧ 縁を必要語数共有
        (`_shares_condition`) なら植えず記録のみ (`settled_match` = E の id)。複数なら id 最小。門 SP1'' が new に倒した target は E にしない。
        順は 取り下げ照合 → 双子照合 → D → R → SC' → EC2'。target_id・提案の自称は読まない。類似度は使わない (値を 1 字替えた提案を止めないため、§7.1)。
        記録のみにしたら True。"""
        kind = reading.kind
        content = reading.content
        if reading.sansho_class == "依他起" and reading.replacement_for is None and kind in SETTLED_MATCH_KINDS:
            sc_norm = sansho._n(content).strip().casefold() if isinstance(content, str) else ""
            sc_best = None
            if sc_norm:
                for seed in judge.seeds:
                    if (
                        seed.get("sansho") != "圓成實"
                        or not is_live(seed)
                        or seed is excluded
                        or _seed_kind(seed) != kind
                        or _seed_project(seed) != reading.project
                    ):
                        continue
                    ec = seed.get("content")
                    if not isinstance(ec, str) or sansho._n(ec).strip().casefold() != sc_norm:
                        continue
                    if not _shares_condition(seed, reading.grounded):
                        continue
                    if sc_best is None or seed["id"] < sc_best["id"]:
                        sc_best = seed
            if sc_best is not None:
                return self._on_record_only(
                    sc_best, _SC_NOTE.format(sc_best["id"]), "settled_match", reading, rec, judge, excluded)
        return False

    def _match_echo(self, target, excluded, reading, rec, judge):
        """段 11: EC2' (#119, spec 2026-10-31-resume-point-and-kind-name-design §7, EC6 = §9; EC9 #124): 新規の直前。題を借りた 決定 (`topic_borrowed`) にも承認の対と同じに当てる
        (spec 2026-12-16-topic-rule-design §7.5 の 3。助ける側の span が無い提案は、下の indexes が空なので働かない)。user の span が無い、または user の span がどれも 所在・性向 の
        形を担わず (疑の文を除いた残りで判定。依頼文・問いだけ)、assistant の span が接地した往復に注入済みの種子と縁を共有する (復唱) なら植えず記録のみ。
        順は 取り下げ照合 → 双子照合 → D → R → SC' → EC2'。人の置き換え・injected_by_turn なしでは効かない。user の span 0 本 (assistant だけ) の提案も
        EC9 (#124, spec 2026-11-05-assistant-only-echo-new-design §8) で対象 (形を担う利用者の span が無い = (i) は成り立つ)。縁共有は min(2, 小さい側) のまま (例外 #148 (a): target_id が指す注入済みの種子 (action reinforce / supersede) だけ 1 語)。
        開いたまま = Q2 (往復の前に注入が無い提案は素通り)。記録のみにしたら True。
        `excluded` (段 7 が外す相手) は当たりの判定では見ない (整理 2 段目の設計書 §7。復唱の組の相手にはしない = `_groupable`)。"""
        kind = reading.kind
        proposal = reading.proposal
        injected_by_turn = reading.injected_by_turn
        if (
            injected_by_turn is not None
            and reading.replacement_for is None
            and (kind in USER_SPAN_FORM_KINDS or (kind == "決定" and (reading.approval_pair_only or reading.topic_borrowed)))
        ):
            # T1: 承認の対の 決定 は、承認の span が形を担わないので (i) は真とみなす。題を借りた 決定 も、縁が user の逐語に無いので同じ (§7.5 の 3)。
            # (i) は疑の文を除いた残りで判定する (EC6, spec §9)。
            if reading.approval_pair_only or reading.topic_borrowed or not _user_span_holds_form(reading):
                # 接地した往復 = assistant の span (圓成實 でない span) の往復だけ (spec §5.3/§7「その span が接地した往復」)
                indexes = [sp.get("turn_index") for sp in reading.decision["spans"] if sp.get("sansho") != "圓成實"]
                if indexes and all(i in injected_by_turn for i in indexes):
                    injected_ids = set()
                    for i in indexes:
                        injected_ids.update(injected_by_turn[i])
                    # #148 (a): 提案が target_id で名指した (action reinforce / supersede) 注入済みの種子だけ、要る共有語数を 1 にする。
                    relaxed_id = (
                        target["id"]
                        if target is not None and proposal.get("action") in ("reinforce", "supersede")
                        else None
                    )
                    default_hits = []
                    relaxed_hit = None
                    for sid in injected_ids:
                        seed = judge.find(sid)
                        if seed is None or not is_live(seed):
                            continue
                        if _shares_conditions_strict(seed, reading.grounded):
                            default_hits.append(seed)
                        elif relaxed_id is not None and seed["id"] == relaxed_id and _shares_conditions_strict(seed, reading.grounded, 1):
                            relaxed_hit = seed
                    # 従来の 2 語規則で通る種子を優先 (変種の注記は (a) で初めて通った提案だけを数える、spec §11 観測)。
                    if default_hits:
                        hit = min(default_hits, key=lambda sd: sd["id"])
                        return self._on_record_only(
                            hit, _EC2_NOTE.format(hit["id"]), "echo_match", reading, rec, judge, excluded)
                    if relaxed_hit is not None:
                        return self._on_record_only(
                            relaxed_hit, _EC2_TARGET_NOTE.format(relaxed_hit["id"]), "echo_match", reading, rec, judge, excluded)
        return False

    def _match_request_echo(self, target, excluded, reading, rec, judge):
        """段 12: R'-new (Issue #1, spec 2026-11-27-request-span-reinforce-design §3.4): 新規の直前 (順は 取り下げ照合 → 双子照合 → D → R → R' → SC' → EC2' → R'-new)。
        kind 決定・回避策 (承認の対・人の置き換え・再開点は除く)・user の span あり・injected_by_turn ありの提案が、assistant の span が接地した往復の
        すべてで注入済みの 依他起 の生きた種子 S の復唱 (述語 E': `_injected_echo_values` が空でない。e5 = content が S の値 V をすべて含む、
        e6 = 利用者と答えが共有する ASCII の連に S に無いものが無い、e7 = V の縁がどれも ASCII の連を持つ、を含む §8.2) で、S の kind・project が提案と同じ (§8.5) なら、
        植えず記録のみ (`echo_match`)。縁の共有の規則は使わない (網羅 e2 が代わる)。圓成實 の S は SC' の範囲。複数なら id 最小。記録のみにしたら True。"""
        kind = reading.kind
        content = reading.content
        injected_by_turn = reading.injected_by_turn
        if (
            injected_by_turn is not None
            and reading.replacement_for is None
            and kind in ECHO_NEW_GUARD_KINDS
            and not reading.approval_pair_only
            and reading.proposal_has_user_span
            and isinstance(content, str)
        ):
            rn_indexes = [sp.get("turn_index") for sp in reading.decision["spans"] if sp.get("sansho") != "圓成實"]
            if rn_indexes and all(i in injected_by_turn for i in rn_indexes):
                rn_ids = set(injected_by_turn[rn_indexes[0]])
                for i in rn_indexes[1:]:
                    rn_ids &= set(injected_by_turn[i])
                rn_hit = None
                rn_values = []
                for sid in sorted(rn_ids):
                    seed = judge.find(sid)
                    if (
                        seed is None
                        or not is_live(seed)
                        or seed.get("sansho") != "依他起"
                        or seed is excluded
                        or _seed_kind(seed) != kind
                        or _seed_project(seed) != reading.project
                    ):
                        continue
                    v = _injected_echo_values(seed, reading.decision["spans"], reading.grounded, reading.window, content)
                    if v:
                        rn_hit, rn_values = seed, v
                        break
                if rn_hit is not None:
                    return self._on_record_only(
                        rn_hit, _R_REQ_NEW_NOTE.format(rn_hit["id"], "・".join(rn_values)), "echo_match",
                        reading, rec, judge, excluded)
        return False

    def _plant_seed(self, reading, rec, same_as=None, echo=False):
        """段 13: 提案を新しい種子として植える (どの段にも当たらなかったときと、強化・復唱)。種子を書く 2 つの段の 1 つ (もう 1 つは
        置き換えの段 7)。`same_as` (相手の代表の id) と `echo` (復唱 = 強さに数えない) は植えるときだけ書く (spec 2026-12-23-one-saying-one-seed-impl §1)。
        戻り値は `imprint` の戻り値 (`rec.result`)。組になったときの `seed` は組の写し (強さは和)。"""
        new_seed = {
            "id": self.state["next_id"],
            "content": reading.content,
            "strength": reading.gained,
            "conditions": list(reading.grounded),
            "polarity": reading.polarity,
            "sansho": reading.sansho_class,
            "kind": reading.kind,
            "project": reading.project,
            "superseded_by": None,
            "evidences": reading.evidence_entries,
            "history": [],
            "planted_at": reading.life,
            "last_fired": None,
            "fire_count": 0,
            "miss_streak": 0,
        }
        if same_as is not None:
            new_seed["same_as"] = same_as
            if echo:
                new_seed["same_as_echo"] = True
        self.state["next_id"] += 1
        self.state["seeds"].append(new_seed)
        rec.log_entry["seed_id"] = new_seed["id"]
        rec.result["is_new"] = True
        if same_as is None:
            rec.result["seed"] = copy.deepcopy(new_seed)
            return rec.result
        rec.result["seed"] = copy.deepcopy(_current_view(self.state["seeds"])[1][new_seed["id"]])
        rec.result["reinforced"] = not echo
        rec.result["same_as"] = same_as
        if echo:
            rec.result["same_as_echo"] = True
        return rec.result

    def list_seeds(self):
        """全種子を strength 降順で返す (deep copy のリスト)。"""
        return sorted(
            (copy.deepcopy(s) for s in self.state["seeds"]), key=lambda s: s["strength"], reverse=True
        )

    def get_by_ids(self, ids):
        id_set = set(ids)
        return [copy.deepcopy(s) for s in self.state["seeds"] if s["id"] in id_set]

    def list_quarantine(self):
        """遍計所執(非接地)として記帳された観測用リストを返す (deep copy のリスト)。"""
        return [copy.deepcopy(q) for q in self.state["quarantine"]]

    def quarantine_total(self):
        """quarantine へこれまでに記帳された累計件数。

        保持上限 (QUARANTINE_MAX) による evict とは無関係に増え続ける「累計」で、
        `list_quarantine()` の件数 (= 保持中の件数、上限で頭打ち) とは別の数字。
        next_quarantine_id は append-only な連番でカウンタ列を持たずに導出できる。
        """
        return self.state["next_quarantine_id"] - 1

    def append_imprint_log(self, entry):
        """熏習の決定ログへ 1 行追記する (イベントログ意味論: 追記のみ・削除なし)。

        バッファに積むだけ (保存時に直列化する: `log_entry` は append 後にも `_ImprintRecord.note` / `seed_id` で変わる)。
        保存済みの行は読み込まない (遅延: 読む動詞だけが reader 経由で読む)。呼び出し側の契約は
        「recall は書かない / imprint は提案 1 件につき 1 行足す」だけ。
        """
        self._imprint_log_pending.append(entry)

    def _imprint_log_persisted(self, n=None, seed_id=None):
        """保存済みの imprint_log 行 (古い順の dict のリスト)。bind されていなければ空。"""
        if self._imprint_log_reader is None:
            return []
        return self._imprint_log_reader(n=n, seed_id=seed_id)

    def imprint_log_rows_for_seed(self, seed_id):
        """`seed_id` 欄がこの種子の imprint_log 行 (古い順の deep copy)。欄の無い古い行は結ばない。"""
        rows = self._imprint_log_persisted(seed_id=seed_id) + self._imprint_log_pending
        return [
            copy.deepcopy(row)
            for row in rows
            if isinstance(row, dict) and _is_int(row.get("seed_id")) and row.get("seed_id") == seed_id
        ]

    def list_imprint_log(self, n=None):
        """熏習の決定ログを返す (deep copy のリスト)。n を指定すると直近 n 件。

        各行は turn/proposal という nested dict を持つ。呼び出し側がそれを書き換えても
        内部状態には影響しない (copy.deepcopy で完全に独立したコピーにする)。
        """
        if n is not None and _is_int(n) and n > 0:
            persisted = self._imprint_log_persisted(n=n)
        else:
            persisted = self._imprint_log_persisted()
        log = persisted + self._imprint_log_pending
        if n is not None:
            log = log[-n:]
        return copy.deepcopy(log)


# --- 併合類似度 (記憶機能設計書§3.5): 文字2-gram Jaccard の写し。標準ライブラリのみ ---
def _char_ngrams(text, n=2):
    """文字 n-gram 集合。NFKC 正規化 + 空白除去した文字列を n 文字ずつスライドして集合化する。

    n 未満の長さはそのまま1要素とする。空文字は空集合。
    """
    s = "".join(unicodedata.normalize("NFKC", text or "").split())
    if not s:
        return frozenset()
    if len(s) < n:
        return frozenset({s})
    if n == 2:
        return frozenset(map(operator.add, s, s[1:]))   # 下の式と同じ集合を速く作る (群の判定は想起の中で呼ぶ)
    return frozenset(s[i : i + n] for i in range(len(s) - n + 1))


def _jaccard(a, b):
    """|a∩b| / |a∪b|。両方空集合なら 0.0 (証跡が無いものは似ているとみなさない)。"""
    shared = len(a & b)
    union = len(a) + len(b) - shared   # 和集合は作らずに数える
    if not union:
        return 0.0
    return shared / union


def _content_ngrams(content):
    """種子の本文の文字 n-gram (str でない壊れた値は空 = 何とも似ない)。"""
    return _char_ngrams(content) if isinstance(content, str) else frozenset()


def _content_similar(a, b):
    """本文どうしが似る = 文字2-gram Jaccard が `MERGE_SIMILARITY_THRESHOLD` 以上 (縁は見ない)。組と群の判定 (spec 2026-12-23-one-saying-one-seed-impl §9.1)。"""
    return _jaccard(_content_ngrams(a), _content_ngrams(b)) >= MERGE_SIMILARITY_THRESHOLD


def _conditions_within(partner, grounded):
    """提案の接地した縁 (`grounded`) がすべて相手の縁か本文に在るか (`sansho._n` + casefold の部分一致。縁が 0 本なら False)。
    相手に無い縁を持ち込む提案は別の事 (spec 2026-12-23-one-saying-one-seed-impl §9.13)。純関数。"""
    texts = list(seed_conditions(partner))
    if isinstance(partner.get("content"), str):
        texts.append(partner["content"])
    folded = [sansho._n(t).casefold() for t in texts]
    return bool(grounded) and all(any(sansho._n(c).casefold() in t for t in folded) for c in grounded)


def _quotes_partner(partner, evidence_entries):
    """答えの引用 (source == "assistant" の根拠の span) が、相手の本文の文字2-gram の半分以上を含むか
    (spec 2026-12-23-one-saying-one-seed-impl §3 の 1)。純関数。"""
    own = _content_ngrams(partner.get("content"))
    quoted = frozenset().union(*[_char_ngrams(e["span"]) for e in evidence_entries if e["source"] == "assistant"])
    return bool(own) and len(own & quoted) / len(own) >= ECHO_QUOTE_COVERAGE


def _cond_key(c):
    """#147: 縁の共有判定の鍵。`sansho._n(c).casefold()` の末尾が `/` で長さ 2 以上なら `/` を 1 つ剥がす
    (`/` 単独は剥がさない、`//` は `/` になる)。鍵が空文字なら呼び側は数えない。"""
    k = sansho._n(c).casefold()
    if len(k) >= 2 and k.endswith("/"):
        k = k[:-1]
    return k


def _same_claim(seed, content, conditions, sansho_class):
    """supersede で値が替わっていないか (spec 2026-11-28-supersede-strength-design §3.2)。純関数・何も書かない。
    真 = class が同じ ∧ content が `sansho._n` + strip + casefold で同一 (空は偽) ∧ 縁の鍵 (`_cond_key`、空の鍵は除く) の集合が同じ。
    類似度は使わない (1 字違えば偽)。種子の欄・ゲートの class・提案の content と縁だけを読み、提案の自称は読まない。"""
    if seed.get("sansho") != sansho_class:
        return False
    old = seed.get("content")
    if not isinstance(old, str) or not isinstance(content, str):
        return False
    new_key = sansho._n(content).strip().casefold()
    if not new_key or new_key != sansho._n(old).strip().casefold():
        return False
    a = {k for k in (_cond_key(c) for c in seed_conditions(seed) if isinstance(c, str)) if k}
    b = {k for k in (_cond_key(c) for c in (conditions if isinstance(conditions, list) else []) if isinstance(c, str)) if k}
    return a == b


def _shares_condition(seed, conditions, min_shared=None):
    """#104: 類似の照合と reinforce は縁を min(`MERGE_SHARED_CONDITIONS`, 小さい側の縁の数) 語以上共有する種子にだけ
    (語の正規化は #147 以降 `_cond_key` (下記)・空の鍵は除外)。どちらかの縁が 0 語なら判定材料が
    無いので止めない (従来どおり)。1 語だけの共有 (例: 却下側の "Python") では併合させない (x9_3s)。
    `min_shared` は min(need, len(a), len(b)) の need を `MERGE_SHARED_CONDITIONS` の代わりに置く (EC2' が target_id の種子にだけ渡す、#148 (a))。

    #147: 共有の鍵は `_cond_key` = `sansho._n` + casefold + 末尾の `/` を 1 つ剥がしたもの (`tests/` = `tests`、`Pi` = `pi/`)。
    比較のためだけで、保存値 (種子の conditions・提案の縁・imprint_log) は逐語のまま。部分一致・他の記号の剥がしは使わない
    (`L` と `L'`、`test` と `tests` は別。`L`/`L'` の形検査は別の判定)。群・横断 supersede は完全一致のまま、`_merge_similarity` の縁 Jaccard は従来どおり小文字化のみ。"""
    a = set(k for k in (_cond_key(c) for c in seed_conditions(seed) if isinstance(c, str)) if k)
    b = set(k for k in (_cond_key(c) for c in (conditions if isinstance(conditions, list) else []) if isinstance(c, str)) if k)
    if not a or not b:
        return True
    need = MERGE_SHARED_CONDITIONS if min_shared is None else min_shared
    return len(a & b) >= min(need, len(a), len(b))


def _shares_conditions_strict(seed, conditions, min_shared=None):
    """EC2' (#119): `_shares_condition` と同じ基準 (min(`MERGE_SHARED_CONDITIONS`, 小さい側の縁の数) 語以上) だが、
    どちらかの縁が 0 語なら偽 (判定材料が無いのを「共有」と数えない。併合の「止めない」側の既定とは逆向き)。
    `min_shared` は min(need, len(a), len(b)) の need を `MERGE_SHARED_CONDITIONS` の代わりに置く (EC2' が target_id の種子にだけ渡す、#148 (a))。"""
    if not [c for c in seed_conditions(seed) if c] or not [c for c in (conditions if isinstance(conditions, list) else []) if isinstance(c, str) and c]:
        return False
    return _shares_condition(seed, conditions, min_shared)


def _merge_similarity(seed, content, conditions):
    """併合類似度 (§3.5) = content の文字2-gram Jaccard と縁 Jaccard の max。"""
    char_sim = _jaccard(_char_ngrams(seed.get("content", "")), _char_ngrams(content))
    cond_sim = _jaccard(
        set(c.lower() for c in seed_conditions(seed) if c),
        set(c.lower() for c in (conditions if isinstance(conditions, list) else []) if isinstance(c, str) and c),
    )
    return max(char_sim, cond_sim)
