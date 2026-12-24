# 使い方 (ライブラリ / CLI / MCP サーバ)

[README に戻る](../README.md)

## 3つの使い方 (記憶機能設計書§4.1)

### 1. ライブラリとして

```python
from raiya import MemoryEngine
from raiya.sansho import Turn

engine = MemoryEngine(state_dir="./my_state")  # 省略時は RAIYA_STATE_DIR か "./state"

# 想起: text (+直近の文脈窓) -> 発芽した種子 + 記録の索引 + 末那識の注入文 (決定論)
recalled = engine.recall("コーヒーについて教えて", context=["さっきの話の続き"])
print(recalled["seeds"], recalled["index"], recalled["narrative"])

# 熏習: 往復本文 + 提案(evidence 付き) -> 決定リスト (決定論。三性ゲートで判定)
turn = Turn(user_text="私はコーヒーが好きです", assistant_text="いいですね")
proposals = [
    {
        "content": "コーヒーが好き",
        "conditions": ["コーヒー"],
        "polarity": "善",
        "evidence": {"source": "user", "span": "私はコーヒーが好きです"},
    },
]
decisions = engine.imprint(turn, proposals)  # [{"decision": "圓成實", ...}]

# 観測つきの往復: ハーネスが自分で走らせたコマンドの出力を、第三の本文として渡す (user の発話は無い)
from raiya.sansho import ObservedTurn

observed = ObservedTurn("", "pytest tests/test_parse.py を走らせた", "1 failed: test_parse - KeyError: 'x'")
trial = [
    {
        "content": "pytest tests/test_parse.py → KeyError: 'x' で落ちる",
        "conditions": ["test_parse", "pytest"],
        "polarity": "無記",
        "kind": "試行",
        "evidence": [  # 行い (assistant の本文) と結果 (観測の本文) の 2 本
            {"source": "assistant", "span": "pytest tests/test_parse.py"},
            {"source": "assistant", "span": "KeyError: 'x'"},
        ],
    },
]
decisions = engine.imprint([observed], trial, project="/path/to/repo")  # [{"decision": "依他起", "kind": "試行", ...}]

# 記帳: 往復を追記専用の台帳へ (決定論・LLM 不使用)。統合の材料になる
recorded = engine.record_turn("私はコーヒーが好きです", "いいですね")  # {"ledger_id": 1, "pending": 1}

# 監査: クラス別件数・quarantine 保持/累計・台帳の進捗・imprint_log 末尾 (決定論)
report = engine.audit()

# LLM で提案を生成したい場合のみ (CLI モード専用・backend への依存はこのメソッドの
# 呼び出し時に遅延 import される)
proposals = engine.propose(turn)

# 統合: 台帳の未統合の窓 + 窓の語に触れる既存の記録 (最大 50 件) + 群の見出し (最大 20 群)
#       -> 5 kind の提案 -> 三性ゲート -> 保存 (target_id は種子の # id だけ。群は target にならない)
# (LLM を使う2つ目の動詞。窓が空なら backend を import すらしない)
result = engine.consolidate()  # {"window": [1, 2, ...], "proposals": [...], "decisions": [...], "skipped": None}
```

facade (`raiya.engine.MemoryEngine`) の中核の動詞は次の9つ (記憶機能設計書§4.2・改修4 §7)。
`propose` と `consolidate` 以外はすべて決定論で、LLM (`backend.py`) に一切依存しない。

| 動詞 | 入力 | 出力 | LLM |
|---|---|---|---|
| `recall(text, context=None, project=None, session_start=False, session_id=None)` | 文字列 + 文脈窓 (文字列リスト) + project (`None` は全域の種子だけ) + 最初の想起か | `{"seeds": [...], "narrative": str, "index": [...], "resume": ..., "circles": {...}, "alaya_warning": str\|None, "manas_warning": str\|None}` (`resume` = 再開点。`circles` = `siblings`/`groups`/`global` は各円の項目のリスト、`cut`/`chars`/`max_chars` は容量で落とした件数・字数・上限の数値、`shortened` は ① で縮めて描いた種子の id = `no_summary` (要約を外した) / `name_only` (名だけ)) | 不使用 |
| `imprint(turns, proposals, project=None)` | `Turn` または `Turn` の列 (`ObservedTurn` の列も受ける。下記[「観測の窓」](#観測の窓-観測つきの往復)) + 提案リスト | 決定リスト (`decision` = 圓成實/依他起/遍計所執/reject/取り下げ照合/双子照合。欄は下記[「imprint の決定」](#imprint-の決定)) | 不使用 |
| `record_turn(user_text, assistant_text, session_id=None, grounding_text=None, project=None, tool_refs=None, prior_assistant_text=None)` | 往復本文 | `{"ledger_id": int, "pending": int}` | 不使用 |
| `consolidate(notes=None, debug=None)` | なし (台帳の未統合窓を読む) | `{"window": [台帳id], "window_sessions": int, "proposals": [...], "decisions": [...], "skipped": None/"empty"/"already_consolidated"/"partial_overlap"/"unparseable"}` | **使用** (CLI/hooks 専用) |
| `propose(turn, notes=None)` | `Turn` | 提案リスト (evidence 付き) | **使用** (CLI モード専用) |
| `introspect_material()` | なし | `{"manas_log": [...], "germinated_history": [...], "alaya_warning", "manas_warning"}` (読むだけ・#71) | 不使用 |
| `record_introspection(report)` | 自己申告文 | `{"ego_weight": float}` | 不使用 |
| `compact(window_ledger_ids, text, project=None, budget_chars=None)` | 窓の台帳 id のリスト + 今の発話 + project + 容量 (`None` = 上限なし) | `{"keep": [台帳id], "elided": [{"from","to","n","line"}], "unknown_ids": [...], "narrative": str, "turns": [...], "seeds": [...], "cut": {"germinated","resume","recent"}, "chars", "budget_chars", "window_sessions", "ledger_warning", "alaya_warning"}` (読むだけ・要約は作らず逐語を残す。MCP には出ない) | 不使用 |
| `audit()` | なし | `{"life", "seed_count", "class_counts", "kind_counts", "project_counts", "superseded_count", "withdrawn_count", "quarantine_retained", "quarantine_total", "ledger": {"turns", "consolidated_upto", "pending"}, "basis_counts", "log_check", "ledger_warning", "imprint_log_warning", "alaya_warning", "manas_warning", "history_total", "imprint_log_tail"}` | 不使用 |

上の9つに加え、人間だけが使う訂正の動詞 `withdraw_seed` / `replace_seed` / `restore_seed`
(種子の取り下げ・置換・復帰。`raiya-correct` 経由で、MCP には出さない) と、読むだけの観測の動詞
`inspect_seeds` / `injection_log` / `seed_provenance` / `explain_recall` (`raiya-inspect` 用。
何も書かない) がある。

#### imprint の決定

`imprint` の戻り値 (と `consolidate` の `decisions`) の 1 件ごとに、植わったかは次の欄で読む。

- **植わった** (`is_new: true`): 組でなければ (`same_as` が無ければ) `seed` は新しい種子。`action: "reinforce"` で
  植わったときも相手の種子は書き換わらない (再開点 は下の「置き換え」)。
- **組になった** (`is_new: true` と `reinforced: true` の両方・`same_as` = 相手の種子の id): 相手と `content` が似て
  同じ kind・project だったので、同じ事として読む。`seed` は組の代表の写しで `strength` は組の和。代表は三性の強い方
  (同じなら新しい方) なので、`seed["id"]` は今植えた種子の id とは限らない。
- **復唱の組** (`is_new: true`・`reinforced: false`・`same_as`・`same_as_echo: true`): 植わるが強さは増えない。
  `seed` は組の代表の写し。
- **置き換え** (`is_new: false`・`superseded: true`): 名指しの `supersede` と 再開点 の置き換え (同じ project に生きた
  再開点 が在れば `action` を問わない)。`seed` は置き換えた行の写しで、`strength` はその行だけの数 (組の和ではない)。
- **植わらなかった** (`is_new: null`・`seed: null`): 記録のみ (`user_span_match` / `echo_match` / `settled_match`) と
  `取り下げ照合` (`withdrawn_match`)・`双子照合` (`twin_match`)。欄の値は当たった種子の id。却下 (`reject`) と
  `遍計所執` も `is_new: null`・`seed: null`。

`reinforced` の欄があるのは組のときだけ。組と強さの和の読み方は [state](state.md) の「一つの言から一つの種」。

#### 観測の窓 (観測つきの往復)

呼び手 (ハーネス・自分のループ) が自分で走らせたコマンドの出力などを、往復の第三の本文として
`imprint` に渡す入口。型は `raiya.sansho.ObservedTurn` (`raiya` の直下からは export していない)。
user の発話は無い。観測の本文は呼び手が組むもので、raiya はコマンドを走らせず、本文が本当にその
出力かも確かめない (それは呼び手の責任)。

- **型の欄**: `ObservedTurn(user_text, assistant_text, observation_text="", observation_ref="", project=None)`
  の 5 欄。`user_text` は空文字でなければならず、空でなければ `ValueError`。`observation_text` は
  8000 字まで (`OBSERVATION_MAX_CHARS`。超えると `ValueError`。切るのは呼び手)。`observation_text` /
  `observation_ref` が `str` でない、`project` が `str` でも `None` でもないときは `TypeError`。
  `observation_ref` は在処の記録で、判定は読まない。`project` を持つ往復は `imprint(project=…)` の引数で
  上書きされない (欄が `None` のときだけ引数で埋める)。`Turn` と `ObservedTurn` を 1 つの窓に混ぜると
  `TypeError` (人の span と観測の span の貼り合わせを防ぐため)。
- **門の規則** (どれも決定論。判定に提案の自称は読まれない):
  - 観測の本文にだけ在る span は 依他起 で、圓成實 にはならない (user の本文が空なので)。
  - 接地した提案でも、span のどれも観測の本文に逐語で無ければ却下する。観測の本文が空だと、接地した提案は全部却下になる。
  - 再開点 は植えない (却下)。決定 は形を担う user の span が無いので 性向 に下がる。
  - 回避策 と 試行 は「行い → 結果」の対が要る。結果 = その span が見つかった往復の観測の本文にも在る span、
    行い = assistant の本文にだけ在る span (その往復の観測の本文には無い)。span は窓の先頭から順に往復を見て、最初に見つかった往復で
    判定する。行いの往復が結果の往復より後でなく、互いの字が他方に含まれないこと。対が無ければ 性向 として受理される。
    回避策 の原因の印の要件は人の窓と同じ。
    出力がコマンドの字を繰り返す形 (`$ pytest a.py` の次に出力が続く等) だと、行いに取ったつもりの span が観測の本文にも
    在って結果に数えられ、対が立たず 性向 に下がる。行いの span は、観測の本文に現れない字で取る。
  - 強度は、観測の span が接地した別々の往復の数で数える。行いの span の往復や span の本数は数えない。
    観測の窓の種子は 依他起 なので、発芽は強度 2 から (圓成實 は 1)。
  - `<private>…</private>` は観測の本文からも除かれ、`<elided N chars>` は引用も跨ぎもできない印に置き換わる
    (貼り付けブロックの除去は user の根拠だけの規則)。
- **種類ごとの窓** (現物は `raiya.alaya.KINDS` の `windows` 欄):

| 種類 | 人の窓 | 観測の窓 |
|---|---|---|
| 決定 | 植わる | 植わる (形を担う user の span が無いので 性向 に下がる) |
| 回避策 | 植わる | 植わる (対が要る) |
| 所在 | 植わる | 植わる |
| 再開点 | 植わる | 植わらない |
| 性向 | 植わる | 植わる |
| 試行 | 植わらない | 植わる (対が要る) |

- **試行 の見え方**: 索引に `(推定)` 付きで載る (上限 10 件。全体の上限 30 件に空きがあるときだけ)。発芽は強度 2 から。
  名指しの無い提案は、同じ内容でも別の種子になる (取り下げ中の種子に似るときは植わらない)。同じ試行を強めるには `action: "reinforce"` と `target_id` で種子を
  名指しする。通った名指し (縁を共有し、下の守りに当たらないもの) は相手を書き換えず新しい種子を植え、`content` が似ていれば組にして強さを足して読む
  ([state](state.md) の「一つの言から一つの種」)。似ていなければ別の種子のまま。
  結果が変わったときも `target_id` を名指しした `supersede` で、同じ id の `content` が書き換わり、前の値は
  `history` に残る。替わるのは名指しした種子 (組なら代表) だけで、縁を共有する別の 試行 は隠れない。人の窓の指示文・スキーマには 試行 は出ない
  (LLM に提案させる 5 種類のまま)。`audit()` の `kind_counts` には 試行 の鍵が出る (種子が 0 件でも `0` で在る)。
  `raiya-inspect show --kind 試行` で絞れる。`raiya-correct replace --new-kind` で選べるのは人の窓の 5 種類で、
  試行 は選べない。
- **既存の種子を名指しするときの守り**: 観測の窓から `target_id` で既存の種子を名指ししても、人の窓と同じ守りが窓に関係なく
  効く。圓成實 の種子への `supersede` は越境として new に倒れ (`supersede 不可: 依他起は圓成實を置換できない(越境)`)、
  user の逐語を持つ種子への `reinforce` は、target が同じ project・同じ kind で superseded でも取り下げ中でもなければ、
  `content` が似るか、行いの側の引用 (観測の本文の span を含む assistant 側の span) が相手の `content` の字 (2-gram) の
  半分以上を含むとき「記録のみ」になって何も植わらない。それ以外は新しい提案として扱い、先の判定に当たらなければ
  別の種子が植わる (組にはならない)。
  圓成實 の種子で target の project か kind が違うときなどは `reinforce 不可: クラスが一致しない(越境)ため new として扱う` で、
  同じく新しい提案になる。
  また、名指しの `reinforce` は、取り下げ中の種子と `content` が似る (閾値以上で、生きた種子のどれよりも近い) なら、
  その種子の三性・kind を問わず (同じ project)、`取り下げ照合` になり植わらない。
  観測の窓の提案は 依他起 なので、user が言った種子 (圓成實) を観測で書き換えたり強めたりはできない。
- **今の入口**: 観測の窓を作れるのは、`MemoryEngine.imprint` を直に呼ぶライブラリの呼び手と、`raiya-hook observe`
  (bash の呼び出し 1 回 = 観測の往復 1 つにして `imprint` を 1 回呼ぶ。[API](api.md)) の 2 つ。Claude Code の hooks・
  `raiya-hook` のほかの動詞 (`recall` / `record` / `consolidate` / `session_end` / `compact`)・MCP の
  `memory_imprint`・`raiya-cli` は観測の窓を作らない。観測の往復は台帳に入らない (往復の写しは種子の
  `evidences` と `imprint_log` に残る。[state](state.md))。`raiya-hook observe` の提案は 試行 だけを受ける。
  また新しい種子の提案だけを受け、`action` (`reinforce`・`supersede`) と `target_id` は受けない
  (上の「試行 の見え方」の名指しの手は、`MemoryEngine.imprint` を直に呼ぶ呼び手のもの)。
  出力がコマンドの字を繰り返す形 (`set -x`・make のエコー) では、行いの字が観測の側にも当たって対が立たず、
  試行 でなく 性向 に下がる。

### 2. CLI として

```bash
python3 -m raiya.cli
# または (pip install -e . 後)
raiya-cli
```

対話コマンド: `/種子`(種子倉庫一覧) `/透視`(直前応答の内部状態) `/内観`(自己監査+
ego_weight 減少) `/終`(終了。阿頼耶識は残る)。

CLI の熏習は**一往復の `propose()`** のままである (台帳を統合する `consolidate()` を呼ぶのは
hooks だけ。設計 §9)。改修5 からは `propose()` も統合と同じ 5 kind (決定/回避策/所在/再開点/
性向) の説明 (`engine.KIND_GUIDE`) で記録を出し、CLI は起動時 cwd の git トップを `project` と
して `recall(project=…, session_start=最初の往復)` と `imprint(project=…)` に渡す (hooks の stdin
`cwd`・MCP stdio の `os.getcwd()` と同じ `resolve_project`)。したがって CLI で対話しても注入
される索引は kind 別・project 別に絞られ、性向は `RAIYA_INJECT_DISPOSITIONS=1` の時だけ出る
(hooks と同じ挙動)。hooks 経由の「台帳を統合した記録」と CLI 経由の「一往復の記録」は同じ倉庫に
同居する -- 分けたければ常用する `RAIYA_STATE_DIR` と CLI で試す `RAIYA_STATE_DIR` を分けるとよい。

### 3. MCP サーバとして (記憶機能設計書§4.3)

公式 MCP Python SDK (`mcp` 2.x) 上の標準実装。stdio と Streamable HTTP の両 transport で
同じツール群を公開する。

```bash
pip install -e ".[mcp]"

# stdio (既定): Claude Code 等がサブプロセスとして起動する
raiya-mcp-server                      # または python3 -m raiya.mcp_server

# Streamable HTTP: 常駐させて複数クライアント/別プロセスから接続する
raiya-mcp-server --transport http     # http://127.0.0.1:8765/mcp (--host / --port で変更)
```

ブラウザで読むだけ見たいときは `raiya-inspect serve` (127.0.0.1:8766・GET のみ・状態は書かない (空の `.lock` が無ければ作られるだけ)。
`show`/`injected`/`why`/`explain` と同じ文面を表示。MCP の 8765 とは別ポート。`project` を空にすると /show は全プロジェクト、/explain は serve を起動したプロセスの cwd 扱いで、全域だけは `global=1`)。

initialize/initialized のハンドシェイク・`protocolVersion` の交渉・`ping`・`tools/list`・
`tools/call`・JSON-RPC のエラー形・Streamable HTTP の HTTP 層はすべて SDK が処理する。

`memory_recall` / `memory_imprint` は任意引数 `project` (git の最上位の絶対パス) を取る (改修5 §4.2)。
省略時、stdio はサーバを起動した cwd から `resolve_project` した値を既定にし、HTTP は無し = 全域
(`project=null`) の種子のみを返す (§12.3: 絞り込み無しにはしない)。`memory_imprint` の提案は任意の
`kind` を持てる (欄が無ければ 性向)。
`memory_imprint` は `Turn` だけを受ける (`turn` は `user_text` と `assistant_text`) ので、観測の窓だけの 試行 は植えられない
(人の窓の提案に 試行 を付けると却下される。接地した提案の場合で、接地しない提案は他の種類と同じく 遍計所執 として隔離に入る)。
`turn` に `user_text`・`assistant_text` 以外の欄 (たとえば `observation_text`) を入れても、エラーにならず無視される
(観測の窓にはならない。その欄にだけ在る span は接地しない)。
`raiya/mcp_server.py` が持つのはツール定義 (`TOOLS`)・ツール名から `MemoryEngine` の動詞への
ディスパッチ・transport の起動だけで、一般的な MCP クライアント (Claude Code / Claude Desktop /
Cursor / Codex CLI / 公式 `mcp` クライアント等) がそのまま接続できる。ツール実行時のエラー
(未知のツール名等) は JSON-RPC error ではなく `isError: true` の結果として返す。

**サーバ内に LLM を置かない** -- `mcp_server.py` は `backend` モジュールを一切 import しない
(`tests/test_mcp_server.py` の `TestMcpServerDoesNotImportBackend` が AST 静的解析と実行時
`sys.modules` 確認の両方で pin している)。LLM で `evidence` 付きの提案を作るのはホスト側
(Claude Code 等) の仕事で、このサーバは `memory_imprint` で**検収だけ**する。
`memory_imprint` の往復本文 (`turn`) は呼び出し側の自己申告なので、接地の確かさは呼び出し側の
誠実さまでしか保証しない。それでも台帳と同じ規則は当てる: `<private>` と貼り付けブロックの中は
根拠にならず、`<elided N chars>` は引用も跨ぎもできず、U+FFFC を含む提案は遍計所執になる。

**生 (life) はここでは進めない**: stdio/HTTP どちらもエンジンを `MemoryEngine(new_life=False)`
で構築する。生の管理は hooks の `recall` (Claude Code セッションの最初のプロンプト) に
一本化している (下記[「Claude Code hooks」](hooks.md)節参照)。理由: Claude Code セッションごとの
サーバ起動+`claude mcp list` 等の health check (initialize だけで終了する起動) のたびに生を
進めていた旧実装では、hooks の「1生=1セッション」と二重計上され、当時あった枯死 (連続
不発芽での減衰・削除) が実質2倍速で走る事故が本番で起きた。枯死は改修4 で撤去したので
生の二重計上で種子が消えることはもう無いが、`planted_at`/`miss_streak` と末那識の注入ログ
は今も生を単位に数えるため、意味論は保つ。hooks を使わない運用では MCP 経由では生が
進まなくなるが、`memory_audit` で現在の life を観測できれば足りる。

HTTP transport の注意:

- stateless (セッション id を持たない)。state はすべて `RAIYA_STATE_DIR` のディスク上にあり、
  動詞ごとに flock+再読込するので、複数クライアントが同時に叩いても直前の書込を取りこぼさない
  (下記[「多重書き手対策」](state.md)節)。サーバを再起動してもクライアント側の登録はそのまま使える。
- 既定は `127.0.0.1` にバインドし、localhost のときは SDK の DNS リバインディング保護が
  自動で有効になる。認証は持たないので、`--host 0.0.0.0` 等で LAN/外部に公開する場合は
  前段 (リバースプロキシ等) で保護すること。
- 1 リクエストの上限は両 transport 共通で `MAX_REQUEST_BYTES` (4 MiB)。stdio は引数の UTF-8 バイト数が
  超えると `isError` (上限を示す日本語の文) で拒否し、HTTP は本文が超えるとハンドラの前に SDK が
  `413 Request Entity Too Large` で弾く (transport 層の応答なので `isError` にはならない。HTTP は JSON-RPC の
  封筒の分だけ閾値が数百バイト低い)。
- `RAIYA_STATE_DIR` はサーバ起動時の環境変数で与える (stdio ではクライアント側の env 設定)。
  起動ログ (uvicorn) は stderr に出る。

tools: `memory_recall` / `memory_imprint` / `memory_audit` / `memory_introspect_material` /
`memory_record_introspection` (引数の形は `raiya/mcp_server.py` の `TOOLS` を参照)。5つの
ツール名と必須引数は改修4 でも変えていない。`memory_recall` には任意の `context`
(直近のプロンプト等の文脈窓・文字列配列) を足せる。境界で型を正す (配列でなければ空配列
として扱い、文字列でない要素は落とす) ため、壊れた `context` でツール呼び出しが失敗する
ことはない。
`memory_imprint` の `arguments` は次の形:

```json
{
  "turn": {"user_text": "...", "assistant_text": "..."},
  "proposals": [
    {
      "content": "...",
      "conditions": ["..."],
      "polarity": "善 or 不善 or 無記",
      "evidence": {"source": "user or assistant", "span": "本文からの逐語引用"}
    }
  ]
}
```

#### Claude Code への登録例

```bash
# stdio: venv の console script を直接指定する (RAIYA_STATE_DIR は -e で渡す)
claude mcp add raiya -e RAIYA_STATE_DIR=$HOME/.raiya -- <clone>/.venv/bin/raiya-mcp-server

# HTTP: 別途 `RAIYA_STATE_DIR=$HOME/.raiya raiya-mcp-server --transport http` を常駐させておく
claude mcp add --transport http raiya http://127.0.0.1:8765/mcp
```
