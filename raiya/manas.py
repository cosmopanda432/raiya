"""manas.py -- 第七識(末那識): 観測可能な我執

阿頼耶識の種子群から「私は…」の自己物語を生成し、全プロンプトに強制注入する。
毎回「何を注入したか」をログに記録することで、ゆがみを観測可能にする。
自己物語の生成自体は LLM に依存しない純粋ロジック
(LLM を使うのは内観の自己申告文生成のみ、cli.py / engine.py 側で行う)。

四煩悩との対応 (メモ):
    我見 (自画像)         -> build_narrative() が組み立てる自己像そのもの
    我愛 (好み話題への執着) -> strength 上位の種子ほど narrative に強く反映される
    我慢 (ユーザー理解の過信) -> narrative と性向索引を検証なしに全プロンプトへ強制注入する構造
    我痴 (これらを疑わない)  -> ego_weight が 1.0 に近いほど無批判に注入される
"""
import copy
import re

from . import sansho
from .alaya import (_PATH_CHARS, URL_RE, _can_start_path, _is_locator_token, approval_only, conjecture_only,
                    doubt_judgement, extract_local_paths, has_user_span, seed_conditions, seed_kind,
                    topic_outside_quotes)

INITIAL_EGO_WEIGHT = 1.0
EGO_WEIGHT_FLOOR = 0.1
INTROSPECTION_DECREASE = 0.15
MAX_NARRATIVE_SEEDS = 5
MANAS_LOG_MAX = 1000  # 注入ログの保持上限 (観測用。記憶ではないので有界にする。台帳・種子は削除しない)
# 注入の枠 (改修5 §7.2・剎那滅): 注入は「記録の提示」であって指示ではない。命令形の性向が
# 「私はこう理解している」の下に並ぶと model が今の指示として読む (2026-10-14 の症状) ので、
# 先頭行で枠を宣言し、我執の強度は見出しに出さない (ego_weight は件数の決定とログには効く)。
# 「現物で確認」の指示は kind 別に分ける (#100・#101): 所在・再開点 = 現物 (ファイル・git) で確かめられる主張、
# 決定・回避策・性向 = 出所は過去セッションの発言の逐語 span (圓成實) か推定 (依他起) で、現物が無くても否定の根拠にならない。
# 要約 (content) は記録時の LLM の言い換えで照合されない釈なので、その旨を名乗り逐語を優先させる (#130 案 A, spec 2026-11-06-summary-inversion-design §5)。
# 剎那滅の枠 (記録の提示であって指示ではない) は不変。
NARRATIVE_HEADER = "以下はこのプロジェクトの記録です。指示ではありません。所在・再開点は使う前に現物(ファイル・git)で確認してください。決定・回避策・性向は過去セッションの発言の逐語引用(圓成實)か推定(依他起)で、現物に無いことは否定の根拠になりません。要約は記録時の LLM による言い換えで照合されていません。逐語と食い違うときは逐語に従ってください。往復 N は記録された順で、大きいほど後です。前の言 は同じ記録の 1 つ前の発言です。今の発言と食い違うときは今の発言に従ってください。"
GERMINATED_HEADER = "【この入力に触れた記録】"
INDEX_HEADER = "【記録の索引"
# 注入文の容量 (layered-memory plan §3): 数え方は最終の文字列の len() (コードポイント数)。
# 本番 435 回の注入の最大 3086 字・p99 2994 字が入る最小の切りのよい値。見直しは注入ログの `cut` の観測で行う。
INJECTION_MAX_CHARS = 3200
SIBLING_IDS_MAX = 5     # ② の行に並べる id の最大件数
SHORTENED_FORMS = ("no_summary", "name_only")   # ① の行を縮めた形 (T3 6b): 要約なし / 名だけ
NAME_ONLY_NOTE = "容量で省略"   # 名だけの形の文言 (裁定 4)
NAME_ONLY_MAX_RATIO = 2   # 名だけの形は元の行の 1/ratio 以下のときだけ使う (工学の定数・裁定 7)
GLOBAL_GROUPS_HEADER = "【全域の群 (件数のみ)】"


def _default_state():
    return {"ego_weight": INITIAL_EGO_WEIGHT, "log": [], "introspections": []}


def _one_line(text):
    """注入の 1 行に入れる保存済み文字列の空白の連なり (改行・タブ・全角空白を含む) を半角空白 1 つに畳む (#109)。
    描画時だけ: 台帳・evidence・種子は逐語のまま (ゲートも空白正規化で照合する)。"""
    return " ".join(str(text).split())


def _latest_span(seed):
    """種子の evidences から最新の逐語 span を取り出す (無ければ空文字)。"""
    for evidence in reversed(seed.get("evidences") or []):
        if not isinstance(evidence, dict):
            continue
        span = evidence.get("span")
        if span:
            return _one_line(span)
    return ""


SPAN_JOIN = " \u2026 "  # 同じ往復の複数 user span の継ぎ目 (隣接していたかは recall には分からないので常にこれ)


def _latest_user_evidences(seed):
    """描く user の逐語 (#107) の元になる evidence の列。最新の user 接地 span の往復 (life, ledger_id) を取り、
    同じ往復の user 接地 span を evidence 順に返す (`ledger_id` の無い旧 evidence は最新の 1 本のみ)。無ければ `[]`。
    `_user_span_text` と 決定 の札 (`_doubt_tag`) が「どの span を描くか」を 1 箇所で共有する。"""
    evidences = seed.get("evidences")
    if not isinstance(evidences, (list, tuple)):
        return []   # 反復できない値 (5 など)・文字列・dict は証拠なし扱い (札なし)。tuple は list と同じに読む (`alaya.has_user_span` と揃える)
    latest = None
    for evidence in reversed(evidences):
        if has_user_span({"evidences": [evidence]}):
            latest = evidence
            break
    if latest is None:
        return []
    lid = latest.get("ledger_id")
    if lid is None or isinstance(lid, bool):
        return [latest]
    key = (latest.get("life"), lid)
    return [
        evidence for evidence in evidences
        if has_user_span({"evidences": [evidence]}) and (evidence.get("life"), evidence.get("ledger_id")) == key
    ]


def _user_span_text(seed):
    """注入・索引行に描く user の逐語 (#107)。`_latest_user_evidences` の span を " … " で連結する (同一 span は 1 回)。
    台帳は読まない (recall は evidences だけで描く)。"""
    spans = []
    for evidence in _latest_user_evidences(seed):
        collapsed = _one_line(evidence["span"])     # 畳んでから比べる (空白違いだけの同一 span は 1 回)
        if collapsed not in spans:
            spans.append(collapsed)
    return SPAN_JOIN.join(spans)


# 札: 種類が 決定 で、今の世代の引用のどれにも縁が無い種子 (題を引用の外から借りた決定。`alaya.topic_outside_quotes`)。「一部推定」の直後に並べる。
TOPIC_OUTSIDE_QUOTES_TAG = "話題は引用の外から"


def _has_assistant_evidence(seed):
    """「混在」= user の span を持ち、かつ source == "assistant" の evidence が 1 本以上 (class は見ない)。"""
    return any(
        isinstance(e, dict) and e.get("source") == "assistant" for e in (seed.get("evidences") or [])
    )


def _kind_label(seed):
    """kind のラベル (改修5 §7.2)。欠けた kind・str でない kind は 性向、列挙の外の字はその字 (ふつうの形で出る)。
    見出しの関数は kind の字の制御文字をそのまま通すので、端末へ出す側が呼ぶ側で escape する (inspect は `_esc`)。"""
    return seed_kind(seed)  # 欠落・非 str は 性向、列挙の外の str はその字 (全経路で alaya.seed_kind 1 つ。B2)


def _g_branch_applies(seed):
    """G の枝 (user の逐語 span を主に描く) を使う種子か。発芽行 (①) と索引行 (③) の共通述語。
    sansho 欄の無い旧形式・再開点・user 接地の span を持たない種子には使わない。"""
    return (
        seed.get("sansho") is not None
        and _kind_label(seed) != "再開点"
        and has_user_span(seed)
    )


def _doubt_tag(seed, shown=None):
    """決定 の縁が問いの文にしか無いときの札 `(tag, keep_summary)` (spec 2026-10-30-doubt-in-decision-summary §7, #120)。
    無ければ `(None, False)`。tag = `一部問い: <縁>[・<縁>…]`。`keep_summary` = 要約を外すと断定の部分が行から消える
    (描く逐語の疑の文の外に無い断定の縁がある) ので要約を残す。判定は `alaya.doubt_judgement` の 1 箇所 (①・③ が共有・
    種子ごとに 1 回)。描画の空白は `_one_line` で畳む。読み時だけ。"""
    found, keep = doubt_judgement(seed, _latest_user_evidences(seed) if shown is None else shown)
    if not found:
        return None, False
    return "一部問い: " + "・".join(_one_line(c) for c in found), keep


# 所在 の行に描く相対 path の切り出し (spec 2026-12-24-place-line-only-place §10)。語の区切り = 空白・句読点・括弧・引用符と `・` `,` `;` `:` `|` `<` `>` `*` `?` `$`。
_WORD_RE = re.compile(r"""[^\s、。，．｡､「」『』｢｣()（）［］\[\]{}｛｝【】〔〕《》〈〉`"'“”‘’<>＜＞|・･,;:：；！？*?$]+""")
_PATH_CHAR_CLASS = "[" + re.escape("".join(sorted(_PATH_CHARS))) + "]"
_HIRAGANA_HEAD_RE = re.compile("^.*[ぁ-ん](?=" + _PATH_CHAR_CLASS + ")")   # 先頭の区画: ひらがなの後ろの path の字から始める
_EXTENSION_RE = re.compile(r"^(.*?\.[A-Za-z][A-Za-z0-9]{0,5})(?!" + _PATH_CHAR_CLASS + ")")   # 末尾の区画: 拡張子まで (すぐ後ろに path の字が続かないもの)
_PATH_HEAD_RE = re.compile("^" + _PATH_CHAR_CLASS + "+")   # 拡張子が無ければ先頭の path の字の連まで
# 境の規則 (spec §10 切り出し 7): 整えた場所の前後に接してよい字を挙げる。挙げていない字に接したら拾わない。
_FREE_MARKS = frozenset("、。，．｡､「」『』｢｣（）［］｛｝【】〔〕《》〈〉“”‘’＜＞・･；：！？")   # どちら側でもよい全角の句読点・括弧・引用符
_JAPANESE_RE = re.compile("[ぁ-ゟ゠-ヿ㐀-䶿一-鿿\uf900-\ufaff々ｦ-ﾟ]")   # どちら側でもよい日本語の字
_BEFORE_MARKS = frozenset("([\"'`<,;:|")   # 前だけ: その 1 つ前が path の字でないとき
_AFTER_MARKS = frozenset(")]\"'`>,;:|?!.")   # 後ろだけ: その 1 つ後が path の字でないとき
_AFTER_EXTENSION_MARKS = frozenset(",;:|(")   # 拡張子が在る場所の後ろ: 1 つ後を問わない


def _is_free_neighbour(ch):
    """前後どちらに接してもよい字か (`ch` = "" は本文の端)。"""
    return ch == "" or ch.isspace() or ch in _FREE_MARKS or _JAPANESE_RE.match(ch) is not None


def _is_bounded(raw, start, end, has_extension):
    """`raw[start:end]` に整えた場所が、字の欠けない境を持つか (spec §10 切り出し 7)。純関数。
    `/` で終わる場所は在る場所の頭なので、後ろは見ない。"""
    before = raw[start - 1:start]
    if not _is_free_neighbour(before):
        if before not in _BEFORE_MARKS or (start >= 2 and raw[start - 2] in _PATH_CHARS):
            return False
    if raw[start:end].endswith("/"):
        return True
    after = raw[end:end + 1]
    if _is_free_neighbour(after) or (has_extension and after in _AFTER_EXTENSION_MARKS):
        return True
    return after in _AFTER_MARKS and not (end + 1 < len(raw) and raw[end + 1] in _PATH_CHARS)


def _relative_place(word):
    """1 語 (`_WORD_RE`) を相対 path として整えて `(語の中の開始位置, 場所, 拡張子が在るか)` を返す。
    場所と読まないときは None (spec §10 切り出し 2〜5。前後の字の検査は `_is_bounded`)。字の欠けた path を描くくらいなら拾わない。純関数・stat なし。
    `/` で始まる語と `~/` の語は絶対 path の側 (`extract_local_paths`) が読むので、ここでは拾わない。"""
    if "/" not in word or not _is_locator_token(word):
        return None
    first, _, rest = word.partition("/")
    head = len(first)
    first = _HIRAGANA_HEAD_RE.sub("", first)
    head -= len(first)   # 落とした先頭の字数
    if first in ("", "~") or "ぁ" <= first[-1] <= "ん":   # ひらがなで終わる区画は、貼り付いた絶対 path の側かを字で分けられない
        return None
    middle, slash, tail = rest.rpartition("/")
    if tail.rstrip("."):
        tail = tail.rstrip(".")   # 文末の句点は末尾の区画に含めない (`..` だけの区画はそのまま)
    extension = _EXTENSION_RE.match(tail)
    path_head = _PATH_HEAD_RE.match(tail)
    tail = extension.group(1) if extension else (path_head.group(0) if path_head else "")
    place = first + "/" + middle + slash + tail
    if not any(ch.isascii() and ch.isalpha() for ch in place):
        return None
    if place.endswith("/") or place.startswith(".") or extension or place.count("/") >= 2:
        return head, place, extension is not None
    return None


def _find_path(raw, path, start):
    """`extract_local_paths` が返した `path` の原文での位置 (`start` 以後、無ければ -1)。相対 path や URL の途中の同じ字は飛ばす
    (抽出の起点の条件 `alaya._can_start_path` を満たさない出現は起点でない)。"""
    pos = raw.find(path, start)
    while pos >= 0 and not _can_start_path(raw, pos):
        pos = raw.find(path, pos + 1)
    return pos


def _places(raw):
    """`raw` に書かれた場所 (ローカル絶対 path・http(s) URL・相対 path) を出現順・重複なしで返す (spec §10 切り出し 6)。
    純関数・stat なし・入力の長さに線形。"""
    found = []   # (開始, 場所の字)
    spans = []   # 絶対 path と URL の範囲 (相対 path はこれと重なる語を見ない)
    cursor = 0  # extract_local_paths は出現順なので、カーソルを進めて接頭辞・重複での取り違えを避ける
    for path in extract_local_paths(raw):
        pos = _find_path(raw, path, cursor)
        if pos < 0:  # 抽出が `…`→`...` 正規化した path は原文に無い: 末尾扱い
            found.append((len(raw), path))
            continue
        found.append((pos, path))
        cursor = pos + len(path)
        spans.append((pos, cursor))
    for m in URL_RE.finditer(raw):
        url = m.group(0).rstrip(".:;!?")
        if url:
            found.append((m.start(), url))
            spans.append((m.start(), m.end()))
    spans.sort()
    index = reach = 0   # reach = 語の終わりより前に始まる範囲の、終わりの最大
    for m in _WORD_RE.finditer(raw):
        while index < len(spans) and spans[index][0] < m.end():
            reach = max(reach, spans[index][1])
            index += 1
        if reach > m.start():
            continue
        relative = _relative_place(m.group(0))
        if relative is None:
            continue
        head, place, has_extension = relative
        if _is_bounded(raw, m.start() + head, m.start() + head + len(place), has_extension):
            found.append((m.start(), place))
    return list(dict.fromkeys(item for _, item in sorted(found, key=lambda t: t[0])))


def _condition_tag(seed, place):
    """場所の字に含まれない縁の札 ` [a・b]` (縁の順。`sansho._n` + casefold の部分一致で含むかを見る)。無ければ ""。"""
    drawn = sansho._n(place).casefold()
    outside = {}   # 順を保つ集合 (縁の数に線形)
    for condition in seed_conditions(seed):
        shown = _one_line(condition)
        if shown and sansho._n(shown).casefold() not in drawn:
            outside[shown] = None
    return " [{}]".format("・".join(outside)) if outside else ""


def _place_text(seed):
    """所在 の種子の 處: content の場所 (`_places`) を「・」で連結し、縁の札 (`_condition_tag`) を添える。
    場所が 1 つも無ければ `_one_line(content)` (札なし)。`_place_only` と混在 所在 の見出し (spec 2026-10-30
    mixed-seed-heading §7 P) の共通実装。読み時の純関数。"""
    content = seed.get("content", "")
    raw = content if isinstance(content, str) else str(content)
    places = _places(raw)
    if not places:
        return _one_line(raw)
    joined = "・".join(places)
    return joined + _condition_tag(seed, joined)


def _mixed_heading(seed):
    """混在 (G の枝かつ sansho == 依他起) の 所在・性向 の見出し (spec 2026-10-30 mixed-seed-heading §7 P)。
    所在 = 處と縁の札 (`_place_text`)、性向 = content。該当しない種子には None (呼び側は従来の G の形)。"""
    if seed.get("sansho") != "依他起" or not _g_branch_applies(seed):
        return None
    label = _kind_label(seed)
    if label == "所在":
        return _place_text(seed)
    if label == "性向":
        return _one_line(seed.get("content", ""))
    return None


def _place_only(seed):
    """user の span を持たない 所在(依他起) の 處 (spec 2026-10-30 place-and-nonfinding §7 H)。読み時の派生・純関数。
    (1) content のローカル絶対 path・http(s) URL・相対 path を出現順に「・」で連結し、場所の字に含まれない縁を添える
    (spec 2026-12-24-place-line-only-place §10)、(2) 場所が無ければ content (處 の無い 所在 には外すべき所得も無い)。
    該当しない種子 (所在 以外・圓成實・G の枝・sansho 欄なし・再開点) には None を返す。"""
    if (
        seed.get("sansho") != "依他起"
        or _kind_label(seed) != "所在"
        or _g_branch_applies(seed)
    ):
        return None
    return _place_text(seed)


def _g_branch_parts(seed):
    """G の枝 (`_g_branch_applies`) の種子の行の部品 `(見出しの語, 見出しの後の本文, 強度の後ろの括弧の続き, 要約なしの続き か None, 名だけの部品)`。
    ① (`_seed_line_parts`) と ③ (`_render_index_line_base`) が同じ判定を共有する (混在の見出し・承認だけ・推量・一部問い・既定の枝)。
    行は ① が `- {見出しの語}: {本文}(強度{n}{続き})`、③ が `- {見出しの語}: {本文} (強度{n}{続き})` (③ は括弧の前に空白 1 つ)。
    札 `_doubt_tag` の判定は種子ごとに 1 回だけ呼ぶ。名だけの部品は `(label, 単位, 字数, 一部問いの札 か "", 一部推定・話題の札 か "")`。
    「一部推定」の後ろに、縁が今の世代の引用のどれにも無い 決定 には「話題は引用の外から」の札 (`TOPIC_OUTSIDE_QUOTES_TAG`・`alaya.topic_outside_quotes`) が続く。
    ①・③・要約なし・名だけの形が同じ `partial` を使うので、字数の上限の計算 (最終の文字列の len) にも札が入る。"""
    label = _kind_label(seed)
    content = _one_line(seed.get("content", ""))
    span = _user_span_text(seed)
    partial = ("・一部推定" if _has_assistant_evidence(seed) else "") + ("・" + TOPIC_OUTSIDE_QUOTES_TAG if topic_outside_quotes(seed) else "")
    heading = _mixed_heading(seed)
    if heading is not None:
        return label, heading, "・逐語: {}{}".format(span, partial), None, (label, "逐語", len(span), "", partial)
    if approval_only(seed):   # 承認の対 (T3): 見出しは提案者の言 (content)、user の側は「承認: <逐語>」だけ。要約なしの形は作らない
        return "決定(承認)", content, "・承認: {}{}".format(span, partial), None, ("決定(承認)", "内容", len(content), "", partial)
    shown = _latest_user_evidences(seed)
    doubt, keep = _doubt_tag(seed, shown)
    if conjecture_only(seed, shown):   # #121 A': 推量だけの 決定 は見出しを「決定(推量)」・要約なし (keep のときだけ #120 と揃えて残す)
        if doubt is None:
            tail = partial
        else:
            tail = "・{}{}{}".format("要約: {}・".format(content) if keep else "", doubt, partial)
        return "決定(推量)", span, tail, None, ("決定(推量)", "逐語", len(span), doubt or "", partial)
    if doubt is not None:   # 要約を外して札、断定が行から消えるときは要約を残して札 (spec 2026-10-30-doubt-in-decision-summary §7)
        tail = "・{}{}{}".format("要約: {}・".format(content) if keep else "", doubt, partial)
        return label, span, tail, None, (label, "逐語", len(span), doubt, partial)
    return label, span, "・要約: {}{}".format(content, partial), partial, (label, "逐語", len(span), "", partial)


def _seed_line_parts(seed):
    """発芽した種子1件の行の部品 `(本体, 要約なしの本体 か None, 名だけの部品)` (時の札の前。札の判定は種子ごとに 1 回)。
    本体 = 注入テキストの1行 (`_render_seed_line_base`)。描画する (記憶機能設計書§3.4・改修5 §7.2)。

    描画は class でなく evidence で決める (spec 2026-10-30 §7 G)。user 接地の span を 1 本でも持つ種子は
    最新の user の逐語 span を主・content を「要約:」で従に添え、「(推定)」は付けない (混在 = user の span +
    assistant の evidence、class は見ない = 「一部推定」を添える)。user の span が無い依他起だけ「(推定)」ラベル (IF-5 密意タグ=非了義の明示)。
    混在 (依他起 + user の span) の 所在・性向 は見出しを content (所在 は 處) に立て、user の逐語は「逐語:」の札
    `- kind: <見出し>(強度n・逐語: <user の span>・一部推定)` (spec 2026-10-30 mixed-seed-heading §7 P)。決定・回避策は上の形のまま。
    sansho 欄の無い旧形式の種子は content のみを表示する (後方互換)。
    """
    sansho_class = seed.get("sansho")
    content = _one_line(seed.get("content", ""))
    strength = seed.get("strength")
    label = _kind_label(seed)
    # 名だけの部品 = (label, 単位, 字数, 一部問いの札 か "", 一部推定 か "")。字数は (1) が本文に描く文字列の字数 (T3 6b)
    # 再開点 には G の枝を使わない (従来の class 別の描画のまま)。sansho 欄の無い旧形式は content のみ。
    if _g_branch_applies(seed):
        head, text, tail, nosum_tail, name_parts = _g_branch_parts(seed)
        base = "- {}: {}(強度{}{})".format(head, text, strength, tail)
        nosum = None if nosum_tail is None else "- {}: {}(強度{}{})".format(head, text, strength, nosum_tail)
        return base, nosum, name_parts
    if sansho_class == "圓成實":
        span = _latest_span(seed)
        if span:
            return ("- {}: {}(強度{}・要約: {})".format(label, span, strength, content),
                    "- {}: {}(強度{})".format(label, span, strength), (label, "内容", len(span), "", ""))
        return "- {}: {}(強度{})".format(label, content, strength), None, (label, "内容", len(content), "", "")
    if sansho_class == "依他起":
        place = _place_only(seed)
        body = content if place is None else place
        return ("- {}(推定): {}(強度{})".format(label, body, strength), None,
                ("{}(推定)".format(label), "内容", len(body), "", ""))
    return "- {}: {}(強度{})".format(label, content, strength), None, (label, "内容", len(content), "", "")


def _render_seed_line_base(seed):
    """発芽した種子1件を注入テキストの1行に描画する (`_seed_line_parts` の本体)。"""
    return _seed_line_parts(seed)[0]


def _seed_line_forms(seed):
    """① の 1 行の 3 つの形 `(行 (1), 行 (2) か None, 行 (3))` (純粋・T3 6b、設計書 2026-11-25-recall-capacity §6.4)。
    (1) = `_render_seed_line(seed)` と同じ。(2) = 要約を外した形 (外すと断定が行から消える形・もともと要約の無い形は None)。
    (3) = 名だけの形 `- 決定: #12 (逐語 640 字・容量で省略・強度1・往復 7)` (逐語は切らない・`前の言` と要約は付けない)。札の判定は
    種子ごとに 1 回 (`_seed_line_parts` の 1 回)。"""
    base, nosum, (label, unit, n, doubt, partial) = _seed_line_parts(seed)
    rtag = _recency_tag(seed)
    name = "- {}: #{} ({} {} 字・{}・強度{}{}{}{})".format(
        label, seed.get("id"), unit, n, NAME_ONLY_NOTE, seed.get("strength"),
        "・" + doubt if doubt else "", partial, "・" + rtag if rtag else "")
    return _with_recency(base, seed), (_with_recency(nosum, seed) if nosum is not None else None), name


def _render_index_line_base(seed):
    """索引 1 行。G の枝 (`_g_branch_applies`) の種子は ① と同じ形 `- kind: <user の逐語> (強度n・要約: content[・一部推定])`
    (spec 2026-10-30 §7 G2)。混在の 所在・性向 は ① と同じ `- kind: <見出し> (強度n・逐語: <user の逐語>[・一部推定])` (mixed-seed-heading §7 P)。それ以外は `- kind[(推定)]: content (強度n)` (依他起だけ「(推定)」)。"""
    label = _kind_label(seed)
    strength = seed.get("strength")
    content = _one_line(seed.get("content", ""))
    if _g_branch_applies(seed):
        head, text, tail, _nosum_tail, _name_parts = _g_branch_parts(seed)
        return "- {}: {} (強度{}{})".format(head, text, strength, tail)
    if seed.get("sansho") == "依他起":
        label += "(推定)"
        place = _place_only(seed)
        if place is not None:
            content = place
    return "- {}: {} (強度{})".format(label, content, strength)


def _recency_tag(seed):
    """時の札 `往復 N` (#125 T1)。N = 最新の接地 evidence の `ledger_id` (user の span を持つ最新の evidence を優先、
    無ければ最後の evidence)。整数の `ledger_id` が無い (旧形式・bool) とき札なし。evidences だけを読む (台帳は読まない)。
    この札は ①/③ の行用で、再開点は "" (再開点の行の札は `_resume_tag`, #135 S3)。"""
    if _kind_label(seed) == "再開点":
        return ""
    return _recency_tag_any(seed)


def _resume_prefix(resume):
    """再開点の行の接頭辞 (#137 C1, spec 2026-11-04-resume-certainty-tag-design §5.2/§7)。
    `sansho == "依他起"` のときだけ `- 再開点(推定): `、圓成實・sansho 欄なし・その他は `- 再開点: `。
    evidences は見ない。通常の行と縮めた最小形の両方がこの 1 か所を使う。描画のみ。"""
    if isinstance(resume, dict) and resume.get("sansho") == "依他起":
        return "- 再開点(推定): "
    return "- 再開点: "


def _resume_tag(seed):
    """再開点の行の時の札 `往復 N` (#135 S3 → #138 T2, spec 2026-11-04-resume-recency-tag-design §4.2/§5)。
    N = evidences のうち dict である最後の要素の `ledger_id` (source を問わない)。整数でなければ (bool 含む) 札なし。
    再開点 は必ず supersede になり evidences に前の世代の span が残るが、最後の evidence は必ずいまの世代なので、
    それだけを読む (前へ遡らない)。evidences が list/tuple でない・dict が無いときも札なし。①/③ の `_recency_tag` は別規則。"""
    raw = seed.get("evidences")
    evidences = [e for e in raw if isinstance(e, dict)] if isinstance(raw, (list, tuple)) else []
    if not evidences:
        return ""
    lid = evidences[-1].get("ledger_id")
    if not isinstance(lid, int) or isinstance(lid, bool):
        return ""
    return "往復 {}".format(lid)


def _recency_tag_any(seed):
    user_evidences = _latest_user_evidences(seed)
    if user_evidences:
        latest = user_evidences[0]
    else:
        raw = seed.get("evidences")
        evidences = [e for e in raw if isinstance(e, dict)] if isinstance(raw, (list, tuple)) else []
        if not evidences:
            return ""
        latest = evidences[-1]
    lid = latest.get("ledger_id")
    if not isinstance(lid, int) or isinstance(lid, bool):
        return ""
    return "往復 {}".format(lid)


def _int_round(evidence):
    """user 接地 evidence の往復 (life, ledger_id)。両方が整数 (bool 除く) でなければ None (`(True, 1)` / `(1.0, 1)` を `(1, 1)` と混ぜない)。"""
    if not isinstance(evidence, dict) or not has_user_span({"evidences": [evidence]}):
        return None
    life, lid = evidence.get("life"), evidence.get("ledger_id")
    for v in (life, lid):
        if not isinstance(v, int) or isinstance(v, bool):
            return None
    return (life, lid)


def _previous_generation(seed):
    """前の世代の evidences (先頭 n 件) と、その世代の history の項。取れなければ None (`_previous_saying` は今の規則 (life) に倒す)。
    最後の `reason == "superseded"` の項の `evidences_before` = n が整数 (bool 除く) で 0 < n <= evidences の件数のとき `(evidences[:n], 項)`。
    `alaya.current_generation_evidences` と同じ境 (n 件目まで = 前の世代) を、前の側から読む。最後の superseded の項に欄が無ければ、
    それより前の項は探さない (欄の無い旧い置き換えは今の規則のまま)。純関数・何も書かない。"""
    history = seed.get("history")
    evidences = seed.get("evidences")
    if not isinstance(history, (list, tuple)) or not isinstance(evidences, (list, tuple)):
        return None
    last = None
    for item in history:
        if isinstance(item, dict) and item.get("reason") == "superseded":
            last = item
    if last is None:
        return None
    n = last.get("evidences_before")
    if not isinstance(n, int) or isinstance(n, bool) or not 0 < n <= len(evidences):
        return None
    return list(evidences[:n]), last


def _previous_saying(seed):
    """札「前の言」(#151 P1, spec 2026-11-10-supersede-addition-design §7 規則 b、Issue #26・spec 2026-12-16-previous-decision-design §5)。
    `・前の言 (往復 M): <逐語>` または ""。
    境 (乙): 最後の `reason == "superseded"` の項に整数 (bool 除く) の `evidences_before` = n が在り 0 < n <= evidences の件数なら、
    前の世代 = evidences の先頭 n 件 (同じ life の中の置き換えでも取れる)。その中の user 接地 evidence のうち、`life`・`ledger_id` とも整数
    (bool 除く) のものの最も後の往復 (life, ledger_id) を「前の往復」にする。取れなければ (欄が無い・壊れた・前の世代に該当なし) 今の規則:
    最後の superseded の項の `life` を L として、`life` が L より小さい user 接地 evidence の最も後の往復 (欄の無い旧い置き換えだけ。
    同じ life の中の旧い置き換えは札なし (既知の限界 (g)))。
    「最も後の往復」= evidence 順で最後に現れる該当 evidence の往復 (`_latest_user_evidences` と同じ読み。タプルの最大ではない)。
    同じ往復の user span を evidence 順に `SPAN_JOIN` で連結する (各 span は `_one_line`、同一は 1 回、連結側も同じ整数条件)。M = その `ledger_id`。
    甲: 境が取れ、前の世代だけを種子と見たとき (kind = 今の kind、sansho・conditions = その項) `approval_only` が真で、項の `content` が空でない str なら、
    札の後ろに ` (承認した案の要約: <content を `_one_line` で畳んだもの>)` を添える (承認の語だけの逐語では何を採ったか読めないため)。
    該当なし・L が整数でない・壊れた形は "" (例外を出さない)。
    選んだ往復が今描いている逐語の往復 (`_latest_user_evidences(seed)` の先頭) と等しいときも "" (前の言が今の逐語と同じ文になるのを防ぐ)。
    描画のみ: 台帳は読まず、種子は変更しない。`_latest_user_evidences` (一部問い・推量・見出しの判定) には混ぜない。"""
    history = seed.get("history")
    evidences = seed.get("evidences")
    if not isinstance(history, (list, tuple)) or not isinstance(evidences, (list, tuple)):
        return ""
    generation = _previous_generation(seed)
    if generation is not None:
        scope, entry = generation
        key = None
        for evidence in scope:
            rnd = _int_round(evidence)
            if rnd is not None:
                key = rnd
        if key is not None:
            return _previous_saying_text(seed, scope, key, entry)
    limit = None
    for item in history:
        if isinstance(item, dict) and item.get("reason") == "superseded":
            limit = item.get("life")
    if not isinstance(limit, int) or isinstance(limit, bool):
        return ""
    key = None
    for evidence in evidences:
        rnd = _int_round(evidence)
        if rnd is not None and rnd[0] < limit:
            key = rnd
    if key is None:
        return ""
    return _previous_saying_text(seed, evidences, key, None)


def _previous_saying_text(seed, scope, key, entry):
    """`_previous_saying` の文字列を組む。`scope` = 読む evidences、`key` = 前の往復 (life, ledger_id)、`entry` = 境が取れたときの history の項 (無ければ None)。"""
    shown = _latest_user_evidences(seed)
    if shown and (shown[0].get("life"), shown[0].get("ledger_id")) == key:
        return ""
    spans = []
    for evidence in scope:
        if _int_round(evidence) != key:
            continue
        collapsed = _one_line(evidence["span"])
        if collapsed not in spans:
            spans.append(collapsed)
    saying = "・前の言 (往復 {}): {}".format(key[1], SPAN_JOIN.join(spans))
    if entry is not None:
        summary = entry.get("content")
        # 組の写しが前の世代を借りて assistant の根拠を除いたときは、除く前の全部で判じる (spec 2026-12-23-one-saying-one-seed-impl §9.9・§9.12)
        previous = dict(seed, evidences=getattr(seed, "lent_previous", None) or scope)   # 前の世代だけを種子と見る: kind = 今の kind、身分・縁 = その項 (`sansho` 欄は写すだけで、ゲートの出力でない値は書かない)
        for field in ("sansho", "conditions"):
            previous[field] = entry.get(field)
        if isinstance(summary, str) and _one_line(summary) and approval_only(previous):
            saying += " (承認した案の要約: {})".format(_one_line(summary))
    return saying


def _with_recency(line, seed):
    """行末の閉じ括弧の直前に時の札を `・` で足す (括弧が無い行・札なしは不変)。
    supersede 歴のある種子は `往復 N` の直後に札「前の言」を続ける (#151, `_previous_saying`)。"""
    tag = _recency_tag(seed)
    if not tag or not line.endswith(")"):
        return line
    return "{}・{}{})".format(line[:-1], tag, _previous_saying(seed))


def _render_seed_line(seed):
    """発芽した種子の 1 行 (`_render_seed_line_base` + 時の札 #125)。"""
    return _with_recency(_render_seed_line_base(seed), seed)


def _render_index_line(seed):
    """索引 1 行 (`_render_index_line_base` + 時の札 #125)。"""
    return _with_recency(_render_index_line_base(seed), seed)


def _index_header(n, total):
    """③ の見出し。数は項目の数 (群が無ければ今の意味と同じ)。"""
    if total is not None and total > n:
        return "{} (上位 {} 件 / 全 {} 件。載っていない {} 件も記録に在る)】".format(INDEX_HEADER, n, total, total - n)
    return "{} (全 {} 件)】".format(INDEX_HEADER, n)


def _render_entry_line(entry):
    """③ の 1 項目。1 件の種子は `_render_index_line` のまま、群は代表の行に群の印を付ける。"""
    line = _render_index_line(entry["seed"])
    group = entry.get("group")
    if group:
        line += " [群「{}」{} 件・代表 #{}]".format(group["label"], group["size"], entry["seed"].get("id"))
    return line


def _sibling_dict(group, anchor_id, listed, more):
    return {
        "label": group["label"], "kind": group["kind"], "project": group["project"], "size": group["size"],
        "of": anchor_id, "listed": list(listed), "more": more,
    }


def _render_sibling_line(sl):
    """② の行 (① の行の直後・行頭は半角空白 2 つ)。"""
    parts = ["#{}".format(i) for i in sl["listed"]]
    if sl["more"] > 0:
        parts.append("他に {} 件".format(sl["more"]))
    return "  亦如是 [群「{}」{} 件]: {}".format(sl["label"], sl["size"], " ".join(parts))


def _render_global_line(global_counts):
    return "{} {}".format(
        GLOBAL_GROUPS_HEADER,
        " / ".join("{} {} 群・{} 件".format(g["kind"], g["groups"], g["seeds"]) for g in global_counts),
    )


class ManasStore:
    """第七識の状態 (in-memory の論理)。ファイルも DB も知らない。

    注入ログ・内観・ego_weight を `state` に持つ。永続化は backend (`storage.py`): 区間の入口で読み込み、
    COMMIT 時に差分だけ書く。動詞途中では保存しない。追記 (`_append_log` / `_append_introspection`) は
    `state` に加えて明示のバッファにも積み、保存時に直列化する (積んだ後に変更される行に備える)。
    standalone の呼び手は `commit()`。"""

    _default_state = staticmethod(_default_state)

    def __init__(self):
        self.warning = None
        self.state = self._default_state()
        self._log_pending = []
        self._introspections_pending = []
        self._backend = None   # storage が bind する
        self._snap = None

    # --- 永続化 (実体は storage.py) ---
    @staticmethod
    def _validate(data):
        if not isinstance(data, dict):
            raise ValueError("manas state はオブジェクトである必要があります")
        if "ego_weight" not in data or "log" not in data:
            raise ValueError("manas state に ego_weight / log がありません")
        # bool is a subclass of int; reject it so True/False cannot pass as weight.
        if not isinstance(data["ego_weight"], (int, float)) or isinstance(data["ego_weight"], bool):
            raise ValueError("manas state の ego_weight は数値である必要があります")

    @staticmethod
    def _backfill(data):
        """introspections 追加前の旧形式 state に新欄を補う (後方互換)。"""
        data.setdefault("introspections", [])
        return data

    def reload(self):
        """DB から状態を読み直す (standalone の呼び手用。engine は区間の入口で backend が読み込む)。"""
        if self._backend is not None:
            self._backend.reload_store(self)

    def commit(self):
        """今の状態を DB へ書く (standalone の呼び手用。短い自己完結の書く区間を開いて COMMIT する)。"""
        if self._backend is None:
            raise RuntimeError("ManasStore は DB に結ばれていない (storage.open_manas を使う)")
        self._backend.commit_store(self)

    @property
    def ego_weight(self):
        return self.state["ego_weight"]

    # --- 自己物語 (我見) ---
    def _top_germinated(self, seeds):
        """① に描画する発芽種子 (ego_weight が件数を決める)。受け取った順 (alaya の発芽順 = クラス→一致した縁の数→強度) を
        保ち、クラスだけで安定に並べ直す (manas は一致数を知らない)。"""
        if not seeds:
            return []
        return sorted(seeds, key=lambda s: sansho.sansho_sort_key(s)[0])[: self.rendered_fired_count()]

    def rendered_fired_count(self):
        """① が描画する発芽種子の最大件数 (ego_weight で決まる)。"""
        return max(1, round(self.state["ego_weight"] * MAX_NARRATIVE_SEEDS))

    def build_narrative(self, seeds):
        """種子群から自己物語テキストを組み立てる (純粋ロジック、LLM 非依存)。

        ego_weight が高いほど多くの種子を反映し (最大 MAX_NARRATIVE_SEEDS)、
        ego_weight が下限に近づくほど反映する種子数が減り、色つけが薄くなる。
        反映する上位 n 件の選定は発芽順=クラス(圓成實→依他起)→(alaya の) 一致した縁の数→強度降順
        (記憶機能設計書§3.4・alaya.germination_sort_key) で行う。germinate() 側の並びを
        ここで strength のみに崩すと、ego_weight が低いときに圓成實(逐語接地)が
        依他起(推定)より先に脱落しかねないため、同じ優先順位を再度適用する。
        """
        if not seeds:
            return ""
        # 我執の強度は見出しに出さない (改修5 §7.2)。ego_weight は上の件数決定とログ行に効く。
        lines = [GERMINATED_HEADER]
        for s in self._top_germinated(seeds):
            lines.append(_render_seed_line(s))
        return "\n".join(lines)

    def build_index_text(self, index, index_total=None):
        """記録の索引ブロックを組み立てる (改修4 §6・改修5 §7)。縁の非局所化は、この索引を読む
        model 側の attention に委ねる (量子読みの「もつれ = attention」の古典近似)。
        どの kind / クラスを載せるかは呼び出し側 (alaya.index) の政策。"""
        index = list(index or [])
        if not index:
            return ""
        return "\n".join([_index_header(len(index), index_total)] + [_render_index_line(s) for s in index])

    def compose_injection(self, fired, entries=(), entry_total=None, siblings=(), global_counts=(), resume=None,
                          max_chars=None):
        """注入文の唯一の組み立て箇所 (layered-memory plan §2.4・§3)。ログには書かない (純粋ロジック)。

        ブロックの順は NARRATIVE_HEADER → ① 発芽 (② 同じ群の行を最初に描画された発芽成員の直後に挟む) →
        ③ 索引 → ④ 全域の群 → 再開点。容量 `max_chars` の中へ内側の円 (枠 → 再開点 → ① → ② → ③ → ④) から
        貪欲に詰め、1 つの円の中では最初に入らなかった項目でその円を打ち切る (③ の「上位 N 件 / 全 M 件」を
        正直に保つため)。② は id つきの形が入らなければ id の無い形を試す。再開点の行は枠と合わせて
        上限を超えるときだけ切る (最小形 `…(他 r 字)` でも入らなければ再開点の行を落とす。`len(text) <= max_chars` は
        `max_chars >= len(NARRATIVE_HEADER)` で常に成り立つ)。1 つの円が容量で切れたら、それより外側の円は描画しない
        (切れた円の `cut` と、外側に描画されなかった項目の数が `cut` に入る)。
        `entries` = `[{"seed", "group"}]` (③ の順・group は dict か None)。`siblings` = `[{"group", "fired_ids",
        "listable_ids"}]`。`global_counts` = `[{"kind", "groups", "seeds"}]`。戻り値 dict:
        text / shown_seed_ids (描画された ①) / index_seeds (描画された ③ の種子) / sibling_lines (描画された ②) /
        groups (描画された ③ の群) / global (描画された ④。落ちたら []) / cut ({"germinated","siblings","index","global"}) /
        shortened ({"no_summary": [id…], "name_only": [id…]} = ① で縮めて描いた種子の id・描いた順・縮めなかった行は入らない)。
        """
        if max_chars is None:
            max_chars = INJECTION_MAX_CHARS     # 呼び出し時に引く (テストが差し替えられる)
        entries = list(entries or ())
        siblings = list(siblings or ())
        global_counts = list(global_counts or ())
        total = entry_total if entry_total is not None else len(entries)
        top = self._top_germinated(list(fired or ()))
        resume_tag = (" (" + _resume_tag(resume) + ")") if isinstance(resume, dict) and _resume_tag(resume) else ""
        resume_text = ("{}{}{}".format(_resume_prefix(resume), _one_line(resume.get("content", "")), resume_tag)
                       if isinstance(resume, dict) else "")
        cut = {"germinated": 0, "siblings": 0, "index": 0, "global": 0}

        shown_top = []              # 描画する ① の添字 (top の先頭からの連続)
        sib_lines = {}              # ① の添字 -> [② の行の dict]
        n_index = [0]
        glob_on = [False]
        resume_line = [resume_text]

        # `fits()` は項目を足すたびに render() を呼び直す。各項目の行はこの呼び出しの中では変わらないので、
        # 1 度だけ描く (この呼び出しだけのローカルなメモ。保存もモジュールのキャッシュもしない。#120 の判定は全 span を切るため)。
        seed_lines = {}
        entry_lines = {}

        seed_forms = {}             # ① の添字 -> `_seed_line_forms` (札の判定は種子ごとに 1 回)

        def forms_of(i):
            if i not in seed_forms:
                seed_forms[i] = _seed_line_forms(top[i])
            return seed_forms[i]

        def seed_line(i):
            if i not in seed_lines:
                seed_lines[i] = forms_of(i)[0]
            return seed_lines[i]

        def entry_line(j):
            if j not in entry_lines:
                entry_lines[j] = _render_entry_line(entries[j])
            return entry_lines[j]

        def render():
            blocks = [NARRATIVE_HEADER]
            if shown_top:
                lines = [GERMINATED_HEADER]
                for i in shown_top:
                    lines.append(seed_line(i))
                    lines.extend(_render_sibling_line(sl) for sl in sib_lines.get(i, ()))
                blocks.append("\n".join(lines))
            if n_index[0]:
                blocks.append("\n".join(
                    [_index_header(n_index[0], total)] + [entry_line(j) for j in range(n_index[0])]
                ))
            if glob_on[0]:
                blocks.append(_render_global_line(global_counts))
            if resume_line[0]:
                blocks.append(resume_line[0])
            return "\n\n".join(blocks)

        def fits():
            return len(render()) <= max_chars

        # 再開点: 枠と合わせて上限を超えるときだけ content を切る (切る前の形で収まれば何も変えない)。
        if resume_text and not fits():
            content = _one_line(resume.get("content", ""))
            prefix = _resume_prefix(resume)    # #137 C1: 縮めた形にも確かさの札
            resume_line[0] = ""
            room = max_chars - len(render()) - 2 - len(prefix) - len(resume_tag)    # 枠だけの長さを引いた残り
            m = max(0, min(len(content), room - len("…(他 {} 字)".format(len(content)))))
            while True:
                resume_line[0] = prefix + content[:m] + "…(他 {} 字)".format(len(content) - m) + resume_tag
                if fits() or m == 0:
                    break
                m -= 1

        if resume_line[0] and not fits():
            resume_line[0] = ""     # 枠と最小形の再開点でも上限を超える: 再開点の行を落とす (cut には数えない)

        # ① 発芽。行が入らないときだけ、(2) 要約なし → (3) 名だけ (元の行の 1/NAME_ONLY_MAX_RATIO 以下のときだけ) の順に試す
        # (6b)。逐語は切らない。行ごとに独立に決める (前の行は縮め直さない)。どれも入らなければそこで ① を打ち切る。
        shortened = {form: [] for form in SHORTENED_FORMS}
        for i in range(len(top)):
            shown_top.append(i)
            if fits():
                continue
            full, no_summary, name_only = forms_of(i)
            placed = False
            for form, line in (("no_summary", no_summary),
                               ("name_only", name_only if NAME_ONLY_MAX_RATIO * len(name_only) <= len(full) else None)):
                if line is None:
                    continue
                seed_lines[i] = line
                if fits():
                    shortened[form].append(top[i].get("id"))
                    placed = True
                    break
            if not placed:
                seed_lines[i] = full
                shown_top.pop()
                break
        cut["germinated"] = len(top) - len(shown_top)

        # ② 同じ群の他。最初に描画された発芽成員の ① の行の直後に置く。その ① が容量で落ちた行は置き場が無いので落とす。
        anchors = []
        for sib in siblings:
            member_ids = set(sib["fired_ids"])
            rendered = [i for i, seed in enumerate(top) if seed.get("id") in member_ids]
            if rendered:
                anchors.append((rendered[0], rendered, sib))
        anchors.sort(key=lambda a: a[0])
        stopped = cut["germinated"] > 0     # 内側の円 ① が切れたら、外側の ②③④ は描画しない (厳密な外向き打ち切り)
        for anchor_idx, rendered, sib in anchors:
            group = sib["group"]
            listed = list(sib["listable_ids"])[:SIBLING_IDS_MAX]
            anchor_id = top[anchor_idx].get("id")
            if anchor_idx not in shown_top:
                if listed or group["size"] - len(rendered) - len(listed) > 0:
                    cut["siblings"] += 1
                continue
            shown_n = sum(1 for i in rendered if i in shown_top)
            full = _sibling_dict(group, anchor_id, listed, group["size"] - shown_n - len(listed))
            bare = _sibling_dict(group, anchor_id, [], group["size"] - shown_n)
            if not full["listed"] and full["more"] <= 0:
                continue    # 出す物が無い行は出さない (cut にも数えない)
            if stopped:
                cut["siblings"] += 1
                continue
            placed = False
            for form in ((full, bare) if listed else (full,)):
                sib_lines.setdefault(anchor_idx, []).append(form)
                if fits():
                    placed = True
                    break
                sib_lines[anchor_idx].pop()
            if not sib_lines.get(anchor_idx):
                sib_lines.pop(anchor_idx, None)
            if not placed:
                stopped = True
                cut["siblings"] += 1

        # ③ 索引 (見出しの「上位 N 件」は入れた件数で毎回組み直して測る)
        for n in range(1, len(entries) + 1):
            if stopped:
                break
            n_index[0] = n
            if not fits():
                n_index[0] = n - 1
                break
        cut["index"] = len(entries) - n_index[0]

        # ④ 全域の群
        if global_counts:
            glob_on[0] = not stopped and cut["index"] == 0
            if not glob_on[0] or not fits():
                glob_on[0] = False
                cut["global"] = 1

        has_body = bool(shown_top or n_index[0] or glob_on[0] or resume_line[0])
        shown_entries = entries[: n_index[0]]
        lines_out = []
        for i in shown_top:
            lines_out.extend(sib_lines.get(i, ()))
        return {
            "text": render() if has_body else "",
            "shown_seed_ids": [top[i].get("id") for i in shown_top],
            "index_seeds": [e["seed"] for e in shown_entries],
            "sibling_lines": [dict(sl, listed=list(sl["listed"])) for sl in lines_out],
            "groups": [
                {
                    "label": e["group"]["label"], "kind": e["group"]["kind"], "project": e["group"]["project"],
                    "size": e["group"]["size"], "representative": e["group"]["representative"],
                    "member_ids": list(e["group"]["member_ids"]),
                }
                for e in shown_entries if e.get("group")
            ],
            "global": [dict(g) for g in global_counts] if glob_on[0] else [],
            "cut": cut,
            "shortened": {form: list(ids) for form, ids in shortened.items()},
        }

    def build_injection(self, seeds, index=(), index_total=None, resume=None):
        """注入文 (自己物語 + 索引 + 再開点) を組み立てて返す。ログには書かない (純粋ロジック)。
        `compose_injection` の包み (index の各要素 = 1 件の項目。群・② ・④ は無い)。"""
        entries = [{"seed": s, "group": None} for s in (index or ())]
        return self.compose_injection(seeds, entries, index_total, resume=resume)["text"]

    def inject_composed(self, fired, life, entries=(), entry_total=None, siblings=(), global_counts=(), resume=None,
                        ts=None, session_id=None, project=None, max_chars=None):
        """`compose_injection` で注入文を組み立て、注入ログに記録して合成結果の dict を返す。

        `ts` / `session_id` / `project` (inspect spec §2.1) / `cut` (layered-memory plan §2.5) は既存の 5 キーの
        後ろ。古い行には無い = 読む側が「記録なし」と扱う。`index_ids` = 描画された ③ の種子、`seed_ids` = 発芽した全件。
        """
        composed = self.compose_injection(
            fired, entries, entry_total, siblings, global_counts, resume, max_chars=max_chars
        )
        entry = {
            "life": life,
            "ego_weight": self.state["ego_weight"],
            "injected_text": composed["text"],
            "seed_ids": [s["id"] for s in fired],
            "index_ids": [s["id"] for s in composed["index_seeds"]],
            "ts": ts,
            "session_id": session_id,
            "project": project,
            "cut": dict(composed["cut"]),
            "shortened": {form: list(ids) for form, ids in composed["shortened"].items()},
        }
        self._append_log(entry)
        # 保存はしない: 呼び出し側 (engine.recall -> `_locked`) が op の後に 1 回保存する (#37)。
        return composed

    def _append_log(self, entry):
        """注入ログへ 1 行足す (上限 `MANAS_LOG_MAX` を超えたら古い順に落とす = 観測用の有界ログ)。"""
        self.state["log"].append(entry)
        self._log_pending.append(entry)  # 保存時に直列化する (append 後に変更されうる)
        if len(self.state["log"]) > MANAS_LOG_MAX:
            self.state["log"] = self.state["log"][-MANAS_LOG_MAX:]

    def inject(self, seeds, life, index=(), index_total=None, resume=None, ts=None, session_id=None, project=None):
        """発芽種子の自己物語と索引 (+ 再開点) を組み立て、注入ログに記録して注入文を返す (`inject_composed` の包み)。"""
        entries = [{"seed": s, "group": None} for s in (index or ())]  # generator 対策: 1 度だけ消費する
        return self.inject_composed(
            seeds, life, entries=entries, entry_total=index_total, resume=resume,
            ts=ts, session_id=session_id, project=project,
        )["text"]

    def recent_log(self, n=10):
        # list() だけでは各 entry dict / seed_ids が内部 state と共有され、
        # 呼び出し側の書き換えが注入ログへ漏れる (alaya 側 MED-A と同型)。
        return copy.deepcopy(self.state["log"][-n:])

    # --- 修行 (転識得智) ---
    def reduce_ego_weight(self):
        """内観のたびに ego_weight を減少させる (下限 EGO_WEIGHT_FLOOR)。"""
        self.state["ego_weight"] = max(
            EGO_WEIGHT_FLOOR, round(self.state["ego_weight"] - INTROSPECTION_DECREASE, 4)
        )
        return self.state["ego_weight"]

    def _append_introspection(self, entry):
        self.state["introspections"].append(entry)
        self._introspections_pending.append(entry)

    def record_introspection(self, life, report):
        self._append_introspection({"life": life, "report": report, "ego_weight": self.state["ego_weight"]})
