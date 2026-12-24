"""静的な固定 (AST): formal-verification-e1 §1 の 7a と 2c。raiya/ のコードは読むだけで、何も実行しない。

- 7a: hooks と MCP サーバの `MemoryEngine(...)` の構築は、すべて `new_life=False` を明示する (engine の既定は True)。
- 2c: `strength` を書く式は、(ファイル, 囲む関数, 式の形) の組で数えて完全一致を固定する。保存する種子に書く所は 2 か所
  (在る種子への加算は無い: 強化は `same_as` の新しい種子を植える、spec 2026-12-23-one-saying-one-seed-impl §3):
  `AlayaStore._supersede_target` の `=` (supersede の数え直し)・
  `AlayaStore._plant_seed` の dict リテラル (新規植え付け)。代入・`del`・`pop`・`setdefault`・`update`・`dict(strength=)`・`setattr` を見る。
"""
import ast
import functools
import os
import sys
import unittest
from collections import Counter

BASE = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE)

RAIYA = os.path.join(BASE, "raiya")


def _parse(rel):
    with open(os.path.join(RAIYA, rel), "r", encoding="utf-8") as f:
        return ast.parse(f.read())


def _py_files():
    out = []
    for root, _, files in os.walk(RAIYA):
        for name in sorted(files):
            if name.endswith(".py"):
                out.append(os.path.relpath(os.path.join(root, name), RAIYA))
    return sorted(out)


def _walk_scoped(tree):
    """(node, 囲む関数・クラスの名前を . で連ねたもの) を全ノードについて返す。"""
    def visit(node, scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                yield child, ".".join(scope)
                yield from visit(child, scope + [child.name])
            else:
                yield child, ".".join(scope)
                yield from visit(child, scope)
    yield from visit(tree, [])


class TestMemoryEngineConstructionDeclaresNewLifeFalse(unittest.TestCase):
    # hooks (claude_code・raiya_hook・core) と MCP サーバ。CLI (cli.py) は 1 起動 = 1 life で既定のまま (主張の外)。
    FILES = ("hooks/claude_code.py", "hooks/core.py", "hooks/raiya_hook.py", "mcp_server.py")
    MUST_CONSTRUCT = ("hooks/claude_code.py", "hooks/raiya_hook.py", "mcp_server.py")

    @staticmethod
    def _is_engine_ctor(call):
        f = call.func
        return (isinstance(f, ast.Name) and f.id == "MemoryEngine") or (
            isinstance(f, ast.Attribute) and f.attr == "MemoryEngine")

    def test_hooks_dir_is_fully_covered(self):
        on_disk = sorted("hooks/" + n for n in os.listdir(os.path.join(RAIYA, "hooks")) if n.endswith(".py")
                         and n != "__init__.py")
        self.assertEqual(sorted(f for f in self.FILES if f.startswith("hooks/")), on_disk)

    def test_name_memory_engine_appears_only_as_a_checked_call_func(self):
        # 別名 import・`functools.partial(MemoryEngine, ...)`・変数に入れる形は、上の検査を迂回する。
        # 名前 `MemoryEngine` (Name / Attribute) は、検査済みの Call の func の位置にだけ出てよい。
        # 型注釈 (`: MemoryEngine`) と `isinstance(x, MemoryEngine)` もここで落ちる (札は "not a call func")。
        # これらは意図して禁じている。必要になったら、その形をここで許可として足す。
        offenders = []
        for rel in self.FILES:
            tree = _parse(rel)
            ctor_funcs = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call) and self._is_engine_ctor(n)}
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    for a in node.names:
                        if a.name.split(".")[-1] == "MemoryEngine" and a.asname:
                            offenders.append("{}:{} (as {})".format(rel, node.lineno, a.asname))
                elif ((isinstance(node, ast.Name) and node.id == "MemoryEngine")
                      or (isinstance(node, ast.Attribute) and node.attr == "MemoryEngine")):
                    if id(node) not in ctor_funcs:
                        offenders.append("{}:{} (not a call func)".format(rel, node.lineno))
        self.assertEqual(offenders, [])

    def test_every_construction_passes_new_life_false(self):
        offenders, seen = [], {}
        for rel in self.FILES:
            for node, scope in _walk_scoped(_parse(rel)):
                if isinstance(node, ast.Call) and self._is_engine_ctor(node):
                    seen[rel] = seen.get(rel, 0) + 1
                    kws = [k for k in node.keywords if k.arg == "new_life"]
                    ok = (len(kws) == 1 and isinstance(kws[0].value, ast.Constant) and kws[0].value.value is False
                          and not any(k.arg is None for k in node.keywords))
                    if not ok:
                        offenders.append("{}:{} ({})".format(rel, node.lineno, scope))
        self.assertEqual(offenders, [])
        for rel in self.MUST_CONSTRUCT:
            self.assertGreater(seen.get(rel, 0), 0, rel + ": 構築が 1 つも見つからない (検査が空振りしている)")


class TestStrengthIsWrittenOnlyAtAllowedSites(unittest.TestCase):
    # (ファイル, 囲む関数, 式の形) -> 件数。`target["strength"] = reading.gained` (supersede の数え直し) は AlayaStore._supersede_target、新規種子の
    # dict の `"strength": reading.gained` は AlayaStore._plant_seed (整理 2 段目で `imprint` から分けた)。関数の中の別の行・別の形 (`-=`・`del`・`pop` など) は組が変わって落ちる。
    # `_history_entry(..., strength=...)` (`_supersede_target` の history の項) は history の項を作る呼び出しで種子の strength ではないので数えない
    # (見るのは `dict(...)`・`.update(...)`・`.setdefault`・`.pop`・`setattr` だけ)。
    # `_group_copy` の 1 件は、`current_seeds` が返す組の代表の写し (`view`) に組の強さの和を置く所 (spec 2026-12-23-one-saying-one-seed-impl §2)。
    # 保存する種子には書かない (保存行の strength が変わらないことは tests/test_same_as.py が見る)。
    EXPECTED = {
        ("alaya.py", "_group_copy", "Assign"): 1,
        ("alaya.py", "AlayaStore._supersede_target", "Assign"): 1,
        ("alaya.py", "AlayaStore._plant_seed", "Dict"): 1,
    }

    @staticmethod
    def _is_strength_key(node):
        return isinstance(node, ast.Constant) and node.value == "strength"

    def _target_form(self, node, t, out):
        """代入・del の左辺 t (入れ子の tuple も) に strength が在れば、形を out に足す。"""
        stack = [t]
        while stack:
            x = stack.pop()
            if isinstance(x, (ast.Tuple, ast.List)):
                stack.extend(x.elts)
            elif isinstance(x, ast.Starred):
                stack.append(x.value)
            elif (isinstance(x, ast.Subscript) and self._is_strength_key(x.slice)) or (
                    isinstance(x, ast.Attribute) and x.attr == "strength"):
                form = type(node).__name__
                if isinstance(node, ast.AugAssign):
                    form += ":" + type(node.op).__name__
                out.append(form)

    def _strength_writes(self, tree):
        """strength を書く式の (囲む関数, 形, 行) を返す。"""
        out = []
        for node, scope in _walk_scoped(tree):
            forms = []
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    self._target_form(node, t, forms)
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                self._target_form(node, node.target, forms)
            elif isinstance(node, (ast.For, ast.comprehension)):
                self._target_form(node, node.target, forms)
            elif isinstance(node, ast.NamedExpr):
                self._target_form(node, node.target, forms)
            elif isinstance(node, ast.Delete):
                for t in node.targets:
                    self._target_form(node, t, forms)
            elif isinstance(node, ast.Dict):
                if any(k is not None and self._is_strength_key(k) for k in node.keys):
                    forms.append("Dict")
            elif isinstance(node, ast.Call):
                f = node.func
                first = node.args[0] if node.args else None
                second = node.args[1] if len(node.args) > 1 else None
                kw = any(k.arg == "strength" for k in node.keywords)
                if isinstance(f, ast.Attribute):
                    if f.attr in ("setdefault", "__setitem__", "pop") and first is not None and self._is_strength_key(first):
                        forms.append("Call:" + f.attr)
                    elif f.attr == "update" and kw:
                        forms.append("Call:update")
                elif isinstance(f, ast.Name):
                    if f.id == "dict" and kw:
                        forms.append("Call:dict")
                    elif f.id == "setattr" and second is not None and self._is_strength_key(second):
                        forms.append("Call:setattr")
            for form in forms:
                out.append((scope, form, node.lineno))
        return out

    def test_strength_write_sites_are_exactly_these(self):
        from collections import Counter
        found, lines = Counter(), {}
        for rel in _py_files():
            for scope, form, line in self._strength_writes(_parse(rel)):
                key = (rel, scope, form)
                found[key] += 1
                lines.setdefault(key, []).append(line)
        self.assertEqual(dict(found), self.EXPECTED, lines)

    def test_strength_delete_and_pop_are_writes(self):
        # 検出器そのものの確認: 実在しない形を含むソースを渡し、del・pop・update(dict(strength=))・setdefault を拾う。
        src = (
            "def f(seed):\n"
            "    del seed['strength']\n"
            "    seed.pop('strength')\n"
            "    seed.update(dict(strength=0))\n"
            "    seed.setdefault('strength', 1)\n"
            "    seed['strength'] -= 1\n"
            "    _hist(seed, 'x', strength=3)\n"
        )
        forms = sorted(form for _, form, _ in self._strength_writes(ast.parse(src)))
        self.assertEqual(forms, ["AugAssign:Sub", "Call:dict", "Call:pop", "Call:setdefault", "Delete"])


# ---------------------------------------------------------------------------
# E1 残りの静的な固定 (formal-verification-e1 §1 の 1c・3e・4a・4b・4d・4e・5d・6a・6d・8a・10a)。
# 4c・4f は手当てが raiya/ のコードの変更 (flush で書いてよい欄を照合する構造・派生へ deep copy) なので、ここでは固定しない。
# 9a (tests の rmtree の引数の出所) は判定できない呼び出しが残るため、ここには入れていない。
#
# 型は 2c と同じ: (ファイル, 囲む関数, 形 [, 受け手]) -> 件数 の辞書を等号で固定する。新しい呼び出し・書き込み・import が
# 1 つ増えても減っても落ちる。落ちたら、その場所が不変条件に沿うかを人が読んで、辞書を更新する。
# 塞ぐ形と塞がない形 (設計書 §5.2 の裁定 6 の (イ)・(ロ)):
# - 塞ぐ: ストアそのものの別名 (`led = self.ledger`・`m = self.manas`・`stores = [..., self.ledger]`)。受け手の属性
#   (`ledger`・`manas`・`alaya`・`_backend`) と、manas.py の中の `self.state` が
#   「別の属性・呼び出しの受け手でなく、単独で」出る場所を数えて固定するので、別名を作ると数が変わって落ちる。
# - 塞がない (限定): 束縛したメソッドを値として持ち回る形 (`a = self.ledger.append; a(row)`)。`.ledger` は `.append` の受け手なので
#   単独の出現に数えず、`a(row)` は名前 `a` の呼び出しなので `.append(` の census にも入らない。わざと迂回しないと書かない形として
#   限定に置く。塞ぐなら、メソッド名の属性 (`.append` など) が呼び出しの関数位置以外に出ることを禁じる固定を足す (安いが、
#   `map(self.ledger.append, rows)` のような正当な書き方も禁じることになる)。
# ---------------------------------------------------------------------------
_MUTATORS = frozenset(("append", "extend", "insert", "pop", "remove", "clear", "update", "setdefault", "sort", "reverse",
                       "popitem", "add", "discard", "__setitem__", "__delitem__"))


@functools.lru_cache(maxsize=None)
def _tree(rel):
    return _parse(rel)


def _parent_map(tree):
    out = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            out[c] = n
    return out


def _call_census_in(rel, tree, name):
    """`<受け手>.name(...)` と `name(...)` の呼び出しを (ファイル, 囲む関数, 受け手の字面) で数える (名前の呼び出しは受け手 "")。"""
    out = Counter()
    for node, scope in _walk_scoped(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr == name:
                out[(rel, scope, ast.unparse(f.value))] += 1
            elif isinstance(f, ast.Name) and f.id == name:
                out[(rel, scope, "")] += 1
    return out


def _call_census(name):
    out = Counter()
    for rel in _py_files():
        out.update(_call_census_in(rel, _tree(rel), name))
    return dict(out)


def _writes_in(tree, match):
    """match(node) が真のノードのうち、書かれているもの (Store/Del の文脈、または変更の method の受け手) を
    (囲む関数, 形) で数える。"""
    parents = _parent_map(tree)
    out = Counter()
    for node, scope in _walk_scoped(tree):
        if not match(node):
            continue
        p = parents.get(node)
        ctx = getattr(node, "ctx", None)
        if isinstance(ctx, ast.Store):
            form = "Store"
        elif isinstance(ctx, ast.Del):
            form = "Del"
        elif (isinstance(p, ast.Attribute) and p.value is node and p.attr in _MUTATORS
              and isinstance(parents.get(p), ast.Call) and parents[p].func is p):
            form = "Call:" + p.attr
        elif isinstance(p, ast.Subscript) and p.value is node and isinstance(p.ctx, (ast.Store, ast.Del)):
            form = "Subscript" + type(p.ctx).__name__  # `x.meta["k"] = v` / `del x.meta["k"]`
        else:
            continue
        out[(scope, form)] += 1
    return out


def _writes_census(match, files=None):
    out = Counter()
    for rel in (files or _py_files()):
        for (scope, form), n in _writes_in(_tree(rel), match).items():
            out[(rel, scope, form)] += n
    return dict(out)


def _is_key(key):
    return lambda n: isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and n.slice.value == key


def _is_attr(name):
    return lambda n: isinstance(n, ast.Attribute) and n.attr == name


def _bare_attr_census(tree_rel, name):
    """属性 `.name` が「別の属性・呼び出しの受け手でなく」単独で現れる場所 (そのストア・属性自体の別名への代入・リストへの格納・
    引数渡し)。`.name.method` の形 (受け手) は数えないので、束縛したメソッド (`a = self.ledger.append`) の持ち回りは見ない。"""
    out = Counter()
    tree = _tree(tree_rel)
    parents = _parent_map(tree)
    for node, scope in _walk_scoped(tree):
        if isinstance(node, ast.Attribute) and node.attr == name:
            p = parents.get(node)
            if not (isinstance(p, ast.Attribute) and p.value is node):
                out[(tree_rel, scope, type(node.ctx).__name__)] += 1
    return out


def _key_writes(tree, key):
    """辞書の欄 `key` を書く式を (囲む関数, 形, 値の字面) で数える。値の字面まで固定するのは、同じ場所で右辺だけが
    別のもの (提案の自称など) に替わる違反を捉えるため。"""
    out = Counter()

    def add(scope, form, value):
        out[(scope, form, ast.unparse(value) if value is not None else "")] += 1

    def is_key_target(t):
        return ((isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value == key)
                or (isinstance(t, ast.Attribute) and t.attr == key))

    def targets(t):
        stack = [t]
        while stack:
            x = stack.pop()
            if isinstance(x, (ast.Tuple, ast.List)):
                stack.extend(x.elts)
            elif isinstance(x, ast.Starred):
                stack.append(x.value)
            else:
                yield x

    for node, scope in _walk_scoped(tree):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == key:
                    add(scope, "Dict", v)
        elif isinstance(node, ast.Assign):
            for t0 in node.targets:
                for t in targets(t0):
                    if is_key_target(t):
                        add(scope, "Assign", node.value if t is t0 else None)
        elif isinstance(node, ast.AugAssign):
            if is_key_target(node.target):
                add(scope, "AugAssign:" + type(node.op).__name__, node.value)
        elif isinstance(node, ast.AnnAssign):
            if is_key_target(node.target):
                add(scope, "AnnAssign", node.value)
        elif isinstance(node, (ast.For, ast.comprehension, ast.NamedExpr)):
            for t in targets(node.target):
                if is_key_target(t):
                    add(scope, type(node).__name__, None)
        elif isinstance(node, ast.Delete):
            for t0 in node.targets:
                for t in targets(t0):
                    if is_key_target(t):
                        add(scope, "Del", None)
        elif isinstance(node, ast.Call):
            f = node.func
            first = node.args[0] if node.args else None
            second = node.args[1] if len(node.args) > 1 else None
            has_first = isinstance(first, ast.Constant) and first.value == key
            if isinstance(f, ast.Attribute):
                if f.attr == "setdefault" and has_first:
                    add(scope, "Call:setdefault", second)
                elif f.attr in ("pop", "__setitem__", "__delitem__") and has_first:
                    add(scope, "Call:" + f.attr, second)
                elif f.attr == "update":
                    for k in node.keywords:
                        if k.arg == key:
                            add(scope, "Call:update", k.value)
            elif isinstance(f, ast.Name):
                if f.id == "dict":
                    for k in node.keywords:
                        if k.arg == key:
                            add(scope, "Call:dict", k.value)
                elif f.id == "setattr" and isinstance(second, ast.Constant) and second.value == key:
                    add(scope, "Call:setattr", node.args[2] if len(node.args) > 2 else None)
    return out


def _key_writes_census(key):
    out = Counter()
    for rel in _py_files():
        for (scope, form, value), n in _key_writes(_tree(rel), key).items():
            out[(rel, scope, form, value)] += n
    return dict(out)


def _import_names(node):
    """Import / ImportFrom が名指すモジュール・名前を、末尾の部品も含めて返す (`from . import backend` なら backend)。"""
    names = []
    if isinstance(node, ast.Import):
        for a in node.names:
            names.append(a.name)
    elif isinstance(node, ast.ImportFrom):
        if node.module:
            names.append(node.module)
        for a in node.names:
            names.append(a.name)
    return names


def _imports_named(tree, last):
    """末尾の部品が `last` のモジュール・名前を import する文を (囲む関数) で数える (関数の中の遅延 import も)。"""
    out = Counter()
    for node, scope in _walk_scoped(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(n.split(".")[-1] == last for n in _import_names(node)):
                out[scope] += 1
    return out


# --- 1c: sansho 欄の値はゲートの出力からだけ来る -------------------------------------------------
class TestSanshoFieldComesOnlyFromTheGate(unittest.TestCase):
    # `"sansho"` 欄を書く式 (辞書のリテラル・代入・setdefault など) を (ファイル, 囲む関数, 形, 右辺の字面) で数える。
    # 種子・隔離行・結果に書く右辺は `sansho_class` (= ゲートの出力)・`decision["sansho"]`・定数 "遍計所執" だけ。
    # 他の辞書リテラルは、種子の欄を読んで写す表示用 (`seed.get('sansho')`) で、種子を書かない。
    # 右辺の字面まで固定するのは、同じ場所で `proposal.get("sansho")` (提案の自称) に替わる違反を捉えるため。
    EXPECTED = {
        ("alaya.py", "_ImprintRecord.regate", "Assign", "decision['sansho']"): 1,
        ("alaya.py", "AlayaStore._supersede_target", "Assign", "reading.sansho_class"): 1,
        ("alaya.py", "AlayaStore._quarantine_proposal", "Dict", "'遍計所執'"): 1,
        ("alaya.py", "AlayaStore._plant_seed", "Dict", "reading.sansho_class"): 1,
        ("alaya.py", "_ImprintRecord.twin_match", "Assign", "sansho_class"): 1,
        ("alaya.py", "_ImprintRecord.withdrawn_match", "Assign", "sansho_class"): 1,   # 取り下げ照合の結果 (類似の門と名指しの腕が共有)
        ("alaya.py", "_history_entry", "Dict", "seed.get('sansho')"): 1,
        ("engine.py", "MemoryEngine.compact._op", "Dict", "seed.get('sansho')"): 1,
        ("engine.py", "MemoryEngine.replace_seed._op", "Dict",
         "result['sansho'] if 'sansho' in result else result['decision']"): 1,
        ("engine.py", "_seed_summary", "Dict", "seed.get('sansho')"): 1,
        ("hooks/raiya_hook.py", "_do_recall.brief", "Dict", "seed.get('sansho')"): 1,
        ("sansho.py", "evaluate_proposal", "Dict", "'遍計所執'"): 1,
        ("sansho.py", "evaluate_proposal", "Dict", "cls"): 1,
        ("sansho.py", "evaluate_proposal", "Dict", "sansho_class"): 2,
    }

    def test_sansho_write_sites_and_their_right_hand_sides_are_exactly_these(self):
        self.assertEqual(_key_writes_census("sansho"), self.EXPECTED)

    EXPECTED_MERGES = {
        ('alaya.py', 'AlayaStore._circle_verdicts', "dict(copy.deepcopy(groups[gi]), representative=seed.get('id'))"): 1,
        ('alaya.py', 'AlayaStore._kind_limits', 'dict(INDEX_KIND_LIMITS)'): 1,
        ('alaya.py', '_ImprintRecord.__init__', 'dict(decision)'): 1,
        ('alaya.py', '_narrow_to_shared_seat', 'dict(decision, spans=repointed)'): 1,
        ('alaya.py', '_narrow_to_shared_seat', 'dict(proposal)'): 1,
        ('alaya.py', '_narrow_to_shared_seat', 'dict(r, turn_index=first)'): 1,
        ('alaya.py', '_read_proposal', 'dict(decision, spans=repointed)'): 1,
        # 承認の対の付け替え (#22): どれも span の写しの turn_index だけを上書きし、三性 (sansho) には触れない。`_read_proposal` と `plant_precheck` が共有する。
        ('alaya.py', '_approval_pair_sites.pair_at', 'dict(sp, turn_index=i)'): 1,   # 題を後の出現の往復で見るための写し (返さない)
        ('alaya.py', '_repoint_approval_pair', 'dict(repointed[pos], turn_index=row)'): 1,
        ('alaya.py', '_repoint_approval_pair', 'dict(repointed[assistant_pos], turn_index=assistant_row)'): 1,
        ('alaya.py', 'AlayaStore._match_echo', 'injected_ids.update(injected_by_turn[i])'): 1,
        ('alaya.py', '_group_copy', 'dict(entry, evidences_before=-1)'): 1,   # 読む写しの history の項 (same_as の組・壊れた値の読みを保つ)
        ('alaya.py', '_group_copy', 'dict(rep)'): 1,   # 組の代表の写し (rep は倉庫の種子。提案ではない)
        ('alaya.py', '_lent_history', 'dict(history[last], evidences_before=len(previous))'): 1,   # 読む写しの history の項 (組に歴を貸す・§9.12)
        ('alaya.py', '_history_entry', 'entry.update(extra)'): 1,
        ('alaya.py', '_index_relevance', 'hit.update([r for r in index.plain if r not in hit and _ascii_run_at_word_start(r, piece)])'): 1,
        ('alaya.py', '_index_relevance', 'hit.update([r for r in index.sep if r not in hit and _ascii_run_at_word_start(r, piece)])'): 1,
        ('alaya.py', '_index_relevance', 'hit.update([r for r in index.wide if r not in hit and r in piece])'): 1,
        ('engine.py', 'MemoryEngine.explain_recall._op', "dict(_seed_summary(e['seed']), reason=INDEX_REASON_BUDGET)"): 1,
        ('engine.py', 'MemoryEngine.explain_recall._op', 'dict(_seed_summary(s), matched_conditions=list(m))'): 1,
        ('engine.py', 'MemoryEngine.explain_recall._op', 'dict(_seed_summary(s), reason=r)'): 1,
        ('engine.py', 'MemoryEngine.explain_recall._op', 'dict(_seed_summary(s), reason=r, matched_conditions=list(m))'): 1,
        ('engine.py', 'MemoryEngine.introspect_material._op', "germinated_ids.update(e.get('seed_ids', []))"): 1,
        ('engine.py', '_circles', "dict(composed['cut'])"): 1,
    }

    def test_no_dict_unpacking_and_the_non_literal_merges_are_exactly_these(self):
        # `{"sansho": sansho_class, **proposal}` や `dict(proposal)` / `x.update(proposal)` は、固定した右辺の後から欄を上書きできる。
        # alaya.py・engine.py の Dict の `**` 展開は 0 件、引数がリテラルでない `dict(...)`・`.update(...)` は下の表の分だけ。
        unpack, merges = [], Counter()
        for rel in ("alaya.py", "engine.py"):
            for node, scope in _walk_scoped(_tree(rel)):
                if isinstance(node, ast.Dict):
                    unpack.extend((rel, scope, ast.unparse(v)) for k, v in zip(node.keys, node.values) if k is None)
                elif isinstance(node, ast.Call):
                    f = node.func
                    name = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else None)
                    if name in ("dict", "update") and any(not isinstance(a, ast.Dict) for a in node.args):
                        merges[(rel, scope, ast.unparse(node))] += 1
        self.assertEqual(unpack, [])
        self.assertEqual(dict(merges), self.EXPECTED_MERGES)

    def test_merge_detector_sees_unpacking(self):
        tree = ast.parse("def f(p, c):\n    return {'sansho': c, **p}\n")
        self.assertEqual([(s_, ast.unparse(v)) for n, s_ in _walk_scoped(tree) if isinstance(n, ast.Dict)
                          for k, v in zip(n.keys, n.values) if k is None], [("f", "p")])

    # imprint を段に分けた (整理 2 段目) ため、身分 (`sansho_class`) と判定 (`decision`) は関数の間を渡る。1 つの関数の中の代入の数えでは
    # 閉じないので、検査を対にした: この lint (分けた関数の全部での代入・`_Reading` を作る所・提案の自称の欄を読む所の数え) と、
    # tests/test_imprint_sansho_from_gate.py の挙動のテスト (書かれた身分が最後のゲートの出力と等しい・提案の自称を変えても結果が変わらない)。
    # この lint は禁止形の網で、証明ではない (ここに無い形で身分を渡す書き方は捉えない。それは挙動のテストが受ける)。
    # 分けた関数の名 (`_walk_scoped` の scope)。段を分けたら足す。
    IMPRINT_SPLIT_SCOPES = (
        "AlayaStore.imprint", "AlayaStore._quarantine_proposal", "AlayaStore._choose_target", "AlayaStore._supersede_target",
        "AlayaStore._supersede_siblings", "AlayaStore._reinforce_target", "AlayaStore._best_similar",
        "AlayaStore._groupable", "AlayaStore._on_record_only", "AlayaStore._match_similar", "AlayaStore._match_settled", "AlayaStore._match_echo", "AlayaStore._match_request_echo",
        "AlayaStore._plant_seed",
        "_ImprintRecord", "_ImprintJudge", "_twin_applies", "_content_and_polarity",
        "_narrow_to_shared_seat", "_read_proposal", "_repoint_approval_pair", "_collect_evidence", "_form_rejection", "_is_observed_window",
        "_kind_window_refusal", "_current_view", "_group_copy", "_history_owner", "_lent_history", "_is_echo_member", "AlayaStore._withdrawn_by_content", "_withdrawn_gate_applies", "_user_span_holds_form", "_user_stated_content",
    )
    # 提案の写しや提案そのものを指す名 (その `sansho`・`source` の欄は読まない)。属性 `.proposal` (`reading.proposal`) も同じ (`_is_proposal_expr`)。
    PROPOSAL_NAMES = ("proposal", "narrowed")

    @classmethod
    def _is_proposal_expr(cls, node):
        """提案を指す式か: 名 (`proposal`・`narrowed`) か、受け手が何でも属性 `.proposal` (`reading.proposal`・`r.proposal`)。"""
        return (isinstance(node, ast.Name) and node.id in cls.PROPOSAL_NAMES) or (isinstance(node, ast.Attribute) and node.attr == "proposal")

    @classmethod
    def _imprint_gate_lint(cls, tree):
        """分けた関数の全部で: (`sansho_class`・`decision` への代入の (scope, 名, 右辺), `_Reading(...)` を呼ぶ所と `sansho_class` に渡す式,
        `_replace` の属性の数, 提案の `sansho`・`source` の欄を読む所) を返す。"""
        def in_split(scope):
            return any(scope == x or scope.startswith(x + ".") for x in cls.IMPRINT_SPLIT_SCOPES)

        names = ("sansho_class", "decision")
        found, readings, replaces, claim_reads = Counter(), [], 0, []
        for node, scope in _walk_scoped(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_Reading":
                kw = {k.arg: ast.unparse(k.value) for k in node.keywords}
                readings.append((scope, kw.get("sansho_class"), len(node.args), None in kw))
            if not in_split(scope):
                continue
            if isinstance(node, ast.Attribute) and node.attr == "_replace":
                replaces += 1
            if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value in ("sansho", "source") \
                    and cls._is_proposal_expr(node.value):
                claim_reads.append((scope, ast.unparse(node)))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("get", "pop", "setdefault") \
                    and cls._is_proposal_expr(node.func.value) \
                    and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in ("sansho", "source"):
                claim_reads.append((scope, ast.unparse(node)))
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id in names:
                        found[(scope, t.id, ast.unparse(node.value))] += 1
                    elif isinstance(t, (ast.Tuple, ast.List)) and any(
                            isinstance(e, ast.Name) and e.id in names for e in ast.walk(t)):
                        found[(scope, "destructure", ast.unparse(node.value))] += 1
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign, ast.For, ast.NamedExpr)):
                if any(isinstance(e, ast.Name) and e.id in names for e in ast.walk(node.target)):
                    found[(scope, type(node).__name__, "")] += 1
        return dict(found), readings, replaces, claim_reads

    def test_imprints_sansho_class_is_the_gates_decision_and_nothing_else(self):
        # `sansho_class` は `_Reading` の欄としてだけ 1 回 `decision["decision"]` から作られ (`_read_proposal` の 1 か所)、分けた段の関数は
        # `reading.sansho_class`・`reading.decision` を読むだけで代入しない (`imprint` の `decision` の代入はゲートの出力 1 件だけ)。`decision` はゲート (`sansho.evaluate_proposal`) の出力か、その spans だけを付け替えた写しだけ。
        found, readings, replaces, claim_reads = self._imprint_gate_lint(_tree("alaya.py"))
        self.assertEqual(found, {
            ("AlayaStore.imprint", "decision", "sansho.evaluate_proposal(proposal, window)"): 1,
            ("_narrow_to_shared_seat", "decision", "sansho.evaluate_proposal(narrowed, window)"): 1,
            ("_narrow_to_shared_seat", "decision", "dict(decision, spans=repointed)"): 1,
            ("_read_proposal", "decision", "_narrow_to_shared_seat(window, proposal, decision, rec, session_by_turn)"): 1,
            ("_read_proposal", "decision", "dict(decision, spans=repointed)"): 1,
        })
        self.assertEqual(readings, [("_read_proposal", "decision['decision']", 0, False)])
        self.assertEqual(replaces, 0)
        self.assertEqual(claim_reads, [])

    def test_gate_lint_sees_deliberately_broken_forms(self):
        # lint 自身の確認: わざと破った書き方を捉える (捉えなければ上の検査は空振りしている)。
        def lint(src):
            return self._imprint_gate_lint(ast.parse(src))

        def clean(extra):
            return ("def _read_proposal(window, proposal, decision, rec):\n"
                    "    return _Reading(sansho_class=decision['decision'])\n" + extra)

        found, readings, replaces, claims = lint(clean(""))
        self.assertEqual((found, readings, replaces, claims), ({}, [("_read_proposal", "decision['decision']", 0, False)], 0, []))
        # 身分を提案の自称から渡す
        _, readings, _, _ = lint("def _read_proposal(proposal, decision):\n    return _Reading(sansho_class=proposal.get('sansho'))\n")
        self.assertEqual(readings, [("_read_proposal", "proposal.get('sansho')", 0, False)])
        # 読みを作る所が 2 つ・**展開
        _, readings, _, _ = lint(clean("def _form_rejection(d):\n    return _Reading(**d)\n"))
        self.assertEqual(len(readings), 2)
        self.assertEqual(readings[1], ("_form_rejection", None, 0, True))
        # `_replace` で欄を差し替える
        _, _, replaces, _ = lint("def _collect_evidence(r):\n    return r._replace(sansho_class='圓成實')\n")
        self.assertEqual(replaces, 1)
        # 提案の自称の欄を読む (添字・get・分けた関数の入れ子の中)
        _, _, _, claims = lint(
            "def _read_proposal(proposal, narrowed):\n"
            "    a = proposal['sansho']\n"
            "    b = proposal.get('source')\n"
            "    def inner():\n"
            "        return narrowed['source']\n")
        self.assertEqual(sorted(c[1] for c in claims), ["narrowed['source']", "proposal.get('source')", "proposal['sansho']"])
        # 分けた後の段の関数が提案を読む主な形: 属性 `.proposal` 経由 (受け手は何でも)
        _, _, _, claims = lint(
            "def _form_rejection(reading, r):\n"
            "    a = reading.proposal.get('sansho')\n"
            "    b = r.proposal['source']\n"
            "    c = reading.proposal.pop('sansho', None)\n"
            "    d = self.reading.proposal.setdefault('source', 'x')\n"
            "    e = reading.proposal.get('content')\n"
            "    f = reading.decision['source']\n")
        self.assertEqual(sorted(c[1] for c in claims), [
            "r.proposal['source']", "reading.proposal.get('sansho')", "reading.proposal.pop('sansho', None)",
            "self.reading.proposal.setdefault('source', 'x')"])
        # 分けた関数の中の新しい代入 (別の右辺・分解・加算・for・:=)
        found, _, _, _ = lint(
            "def _form_rejection(decision, proposal):\n"
            "    sansho_class = proposal.get('x')\n"
            "    decision, other = proposal, 1\n"
            "    sansho_class += 1\n"
            "    for decision in []:\n"
            "        pass\n"
            "    (decision := proposal)\n")
        self.assertEqual(found, {
            ("_form_rejection", "sansho_class", "proposal.get('x')"): 1,
            ("_form_rejection", "destructure", "(proposal, 1)"): 1,
            ("_form_rejection", "AugAssign", ""): 1,
            ("_form_rejection", "For", ""): 1,
            ("_form_rejection", "NamedExpr", ""): 1,
        })
        # 分けていない関数 (対象の外) の代入は数えない
        found, _, _, _ = lint("def unrelated(proposal):\n    decision = proposal\n")
        self.assertEqual(found, {})

    def test_gate_lint_sees_reads_through_reading_proposal(self):
        # 分けた後の段の関数は提案を `reading.proposal` / `r.proposal` で読む。その経由の自称の読みも数える (受け手が名でなくても)。
        _, _, _, claims = self._imprint_gate_lint(ast.parse(
            "def _form_rejection(reading, r):\n"
            "    a = reading.proposal.get('sansho')\n"
            "    b = r.proposal['source']\n"))
        self.assertEqual(len(claims), 2)
        self.assertEqual([c[0] for c in claims], ["_form_rejection", "_form_rejection"])

    # 分ける前から在った、`imprint` の周りの助け手 (段ではない)。一覧に入れない。
    IMPRINT_PREEXISTING_HELPERS = ("AlayaStore._turn_record", "AlayaStore.append_imprint_log", "AlayaStore._append_quarantine", "AlayaStore._find_seed", "is_withdrawn")

    @classmethod
    def _imprint_scope_report(cls, tree):
        """(alaya.py に定義された名の全部, `AlayaStore.imprint` から `self.<名>` と名で呼ばれる関数・メソッドの閉包) を返す。
        閉包は AlayaStore のメソッドの間だけを辿る (`imprint` が名で呼ぶ module の関数・クラスは、`imprint` の本体から 1 段だけ)。"""
        defined = set()

        def visit(node, prefix):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name = prefix + child.name
                    defined.add(name)
                    visit(child, name + ".")
                else:
                    visit(child, prefix)
        visit(tree, "")
        methods = {n.name: n for c in tree.body if isinstance(c, ast.ClassDef) and c.name == "AlayaStore"
                   for n in c.body if isinstance(n, ast.FunctionDef)}
        modnames = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}

        def refs(fn, module_names):
            out = set()
            for n in ast.walk(fn):
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self" and n.attr in methods:
                    out.add("AlayaStore." + n.attr)
                if module_names and isinstance(n, ast.Name) and n.id in modnames:
                    out.add(n.id)
            return out

        seen, todo = {"AlayaStore.imprint"}, [("AlayaStore.imprint", True)]
        while todo:
            name, module_names = todo.pop()
            for ref in refs(methods[name.split(".", 1)[1]], module_names):
                if ref not in seen:
                    seen.add(ref)
                    if ref.startswith("AlayaStore."):
                        todo.append((ref, False))
        return defined, seen

    def test_imprint_split_scopes_exist_and_cover_callees(self):
        # 一覧の名が全部 alaya.py に在る (名を替えた・消した関数が、黙って lint の外に落ちない) ことと、`imprint` から名で呼ばれる
        # 関数・メソッド (閉包) が全部一覧に在ることを確かめる。分ける前から在る助け手は、上の表に名を挙げて外す。
        defined, reached = self._imprint_scope_report(_tree("alaya.py"))
        self.assertEqual(sorted(x for x in self.IMPRINT_SPLIT_SCOPES if x not in defined), [])
        self.assertEqual(sorted(x for x in reached if x not in self.IMPRINT_SPLIT_SCOPES and x not in self.IMPRINT_PREEXISTING_HELPERS), [])
        self.assertTrue(set(self.IMPRINT_PREEXISTING_HELPERS) <= defined)
        # 閉包が空でないこと (辿れていなければ何も決めない)
        self.assertGreaterEqual(len(reached), 15)

    def test_scope_report_sees_a_missing_name_and_an_uncovered_callee(self):
        # 検出器自身の確認: 無い名は defined に出ず、一覧に無い呼ばれる関数は閉包に出る。
        tree = ast.parse(
            "class AlayaStore:\n"
            "    def imprint(self):\n"
            "        self._a()\n"
            "        return _Rec()\n"
            "    def _a(self):\n"
            "        self._b()\n"
            "    def _b(self):\n"
            "        pass\n"
            "class _Rec:\n"
            "    pass\n")
        defined, reached = self._imprint_scope_report(tree)
        self.assertIn("AlayaStore._a", defined)
        self.assertNotIn("AlayaStore._gone", defined)
        self.assertEqual(sorted(reached), ["AlayaStore._a", "AlayaStore._b", "AlayaStore.imprint", "_Rec"])

    def test_detector_sees_a_self_reported_right_hand_side(self):
        src = (
            "def f(seed, proposal, sansho_class):\n"
            "    seed['sansho'] = proposal.get('sansho')\n"
            "    seed.setdefault('sansho', sansho_class)\n"
            "    seed.update(sansho=sansho_class)\n"
        )
        self.assertEqual(sorted(_key_writes(ast.parse(src), "sansho")), [
            ("f", "Assign", "proposal.get('sansho')"),
            ("f", "Call:setdefault", "sansho_class"),
            ("f", "Call:update", "sansho_class"),
        ])


# --- 3e: recall の経路は台帳を読まず、subprocess も git も使わない --------------------------------
_SPAWN_ROOTS = frozenset(("subprocess", "multiprocessing", "pty", "popen2", "commands", "importlib", "imp"))
_SPAWN_OS = frozenset(("system", "popen", "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
                       "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe",
                       "posix_spawn", "posix_spawnp", "fork", "forkpty", "startfile"))


def _spawn_hits(tree):
    """プロセスを起こす・実行時に import する形を (形, 名前) で返す (import・os.<名>・`__import__`・名前の参照)。"""
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for n in _import_names(node):
                if n.split(".")[0] in _SPAWN_ROOTS:
                    out.append(("import", n))
            if isinstance(node, ast.ImportFrom) and node.module == "os":
                out.extend(("from os import", a.name) for a in node.names if a.name in _SPAWN_OS)
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr in _SPAWN_OS:
                out.append(("os.", node.attr))
            if isinstance(node.value, ast.Name) and node.value.id in _SPAWN_ROOTS:
                out.append(("attr of", node.value.id))
        elif isinstance(node, ast.Name) and node.id == "__import__":
            out.append(("name", node.id))
    return out


class TestRecallPathDoesNotReachTheLedgerOrSpawnProcesses(unittest.TestCase):
    RECALL_PATH_VERBS = ("MemoryEngine.recall", "MemoryEngine.begin_life_for_session", "MemoryEngine.begin_new_life")
    LEDGER_REACH = ("ledger", "_backend", "_ledger_bodies", "_row_reader")

    def test_recall_path_verbs_open_sections_without_the_ledger_and_never_name_it(self):
        tree = _tree("engine.py")
        calls, names = Counter(), []
        for node, scope in _walk_scoped(tree):
            if ".".join(scope.split(".")[:2]) not in self.RECALL_PATH_VERBS:
                continue
            if isinstance(node, ast.Attribute) and node.attr in self.LEDGER_REACH:
                names.append((scope, node.lineno, node.attr))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("_locked", "_read_locked"):
                kws = tuple(k.arg for k in node.keywords)
                calls[(".".join(scope.split(".")[:2]), node.func.attr, len(node.args), kws)] += 1
        self.assertEqual(names, [])
        # どの区間も `with_ledger` を渡さない (既定 False = 台帳をロードも flush もしない)。書く区間は `grant` だけを渡す
        # (R1'' 2026-12-03: 区間の書く権利。どの名かは TestSectionGrantsAreFixed が固定する)。読む区間は何も渡さない。
        self.assertEqual(dict(calls), {
            ("MemoryEngine.recall", "_locked", 1, ("grant",)): 1,
            ("MemoryEngine.begin_life_for_session", "_read_locked", 1, ()): 1,
            ("MemoryEngine.begin_life_for_session", "_locked", 1, ("grant",)): 1,
            ("MemoryEngine.begin_new_life", "_locked", 1, ("grant",)): 1,
        })

    def test_sections_default_to_no_ledger(self):
        defaults = {}
        for node in ast.walk(_tree("engine.py")):
            if isinstance(node, ast.FunctionDef) and node.name in ("_locked", "_read_locked"):
                a = node.args
                names = [x.arg for x in a.args]
                defaults[node.name] = {n: ast.unparse(d) for n, d in zip(names[len(names) - len(a.defaults):], a.defaults)}
        self.assertEqual(defaults, {"_locked": {"with_ledger": "False"}, "_read_locked": {"with_ledger": "False"}})

    def test_stores_reach_the_backend_only_through_reload_and_commit(self):
        # alaya・manas・ledger が `_backend` を触る場所: 代入 (束縛) は __init__、読むのは reload と commit だけで、
        # 呼ぶのは reload_store / commit_store だけ。台帳の行の読み手 (`_ledger_bodies`) は storage だけが結ぶ。
        bare, via = Counter(), Counter()
        for rel in ("alaya.py", "manas.py", "ledger.py"):
            bare.update(_bare_attr_census(rel, "_backend"))
            for node, scope in _walk_scoped(_tree(rel)):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute) and node.value.attr == "_backend":
                    via[(rel, scope, node.attr)] += 1
        expected_bare = {}
        expected_via = {}
        for rel, cls, store_name in (("alaya.py", "AlayaStore", "alaya"), ("manas.py", "ManasStore", "manas"),
                                     ("ledger.py", "LedgerStore", "ledger")):
            expected_bare[(rel, cls + ".__init__", "Store")] = 1
            expected_bare[(rel, cls + ".reload", "Load")] = 1
            expected_bare[(rel, cls + ".commit", "Load")] = 1
            expected_via[(rel, cls + ".reload", "reload_store")] = 1
            expected_via[(rel, cls + ".commit", "commit_store")] = 1
        self.assertEqual(dict(bare), expected_bare)
        self.assertEqual(dict(via), expected_via)
        readers = Counter()
        for rel in _py_files():
            for node, scope in _walk_scoped(_tree(rel)):
                if isinstance(node, ast.Attribute) and node.attr in ("_ledger_bodies", "_row_reader"):
                    readers[(rel, scope, node.attr, type(node.ctx).__name__)] += 1
        self.assertEqual(dict(readers), {
            ("ledger.py", "LedgerStore.__init__", "_row_reader", "Store"): 1,
            ("ledger.py", "LedgerStore._read_body_texts", "_row_reader", "Load"): 2,
            ("storage.py", "SqliteBackend.open_stores", "_row_reader", "Store"): 1,
            ("storage.py", "SqliteBackend.open_stores", "_ledger_bodies", "Load"): 1,
        })

    def test_no_module_but_backend_spawns_a_process_or_imports_dynamically(self):
        hits = {rel: _spawn_hits(_tree(rel)) for rel in _py_files() if rel != "backend.py"}
        self.assertEqual({k: v for k, v in hits.items() if v}, {})
        self.assertTrue(_spawn_hits(_tree("backend.py")), "backend.py に subprocess が無い: 検出器が空振りしている")

    def test_os_and_sys_are_never_aliased(self):
        # 検出は名前 `os` / `sys` の受け手を見るので、`import os as _o` で迂回できる。別名の import と、受け手でなく単独の `os`/`sys` を禁じる。
        found = []
        for rel in _py_files():
            tree = _tree(rel)
            parents = _parent_map(tree)
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    mod = node.module if isinstance(node, ast.ImportFrom) else None
                    for a in node.names:
                        if a.asname and (a.name.split(".")[0] in ("os", "sys", "subprocess") or mod in ("os", "sys")):
                            found.append((rel, node.lineno, "alias"))
                elif isinstance(node, ast.Name) and node.id in ("os", "sys"):
                    p = parents[node]
                    getattr_ok = (isinstance(p, ast.Call) and isinstance(p.func, ast.Name) and p.func.id == "getattr"
                                  and p.args[0] is node and len(p.args) > 1 and isinstance(p.args[1], ast.Constant)
                                  and p.args[1].value not in _SPAWN_OS)  # debuglog の `getattr(os, "O_CLOEXEC", 0)` だけ許す
                    if not (isinstance(p, ast.Attribute) and p.value is node) and not getattr_ok:
                        found.append((rel, node.lineno, "bare " + node.id))
        self.assertEqual(found, [])

    def test_spawn_detector_sees_each_form(self):
        src = ("import subprocess\nfrom os import system\nimport os\nos.popen('x')\n__import__('subprocess')\n"
               "from multiprocessing import Pool\n")
        self.assertEqual(sorted(_spawn_hits(ast.parse(src))), [
            ("from os import", "system"), ("import", "multiprocessing"), ("import", "subprocess"),
            ("name", "__import__"), ("os.", "popen"),
        ])


# --- 4a・4b: 台帳の行を足すのは record_turn、カーソルを進めるのは consolidate ----------------------
META_WRITES = {
    ("ledger.py", "LedgerStore.__init__", "Store"): 1,
    ("ledger.py", "LedgerStore.append", "SubscriptStore"): 1,
    ("ledger.py", "LedgerStore.mark_consolidated", "SubscriptStore"): 1,
    ("storage.py", "load_ledger", "Store"): 1,
}


class TestLedgerWritersAreFixed(unittest.TestCase):
    def test_ledger_rows_are_appended_only_by_record_turn(self):
        # 受け手が `ledger` の `.append(` は record_turn の op の 1 か所だけ。
        calls = {k: v for k, v in _call_census("append").items() if k[2] == "ledger" or k[2].endswith(".ledger")}
        self.assertEqual(calls, {("engine.py", "MemoryEngine.record_turn._op", "self.ledger"): 1})
        # LedgerStore の中から `self.append(...)` で自分に積む形 (例: mark_consolidated から行を足す) も無い。
        self_appends = {k: v for k, v in _call_census("append").items() if k[0] == "ledger.py" and k[2] == "self"}
        self.assertEqual(self_appends, {})
        # 台帳の追記バッファ `_pending_rows` を書く場所 (積むのは LedgerStore.append、空にするのは storage の load と flush)。
        self.assertEqual(_writes_census(_is_attr("_pending_rows")), {
            ("ledger.py", "LedgerStore.__init__", "Store"): 1,
            ("ledger.py", "LedgerStore.append", "Call:append"): 1,
            ("storage.py", "flush_ledger", "Store"): 1,
            ("storage.py", "load_ledger", "Store"): 1,
        })

    def test_the_ledger_store_is_reached_only_as_self_ledger_and_never_aliased_in_engine(self):
        # `.ledger` の受け手は常に `self` (alaya や manas から `_backend.ledger` へ届く形は無い)。
        non_self = []
        bare = Counter()
        for rel in _py_files():
            for node in ast.walk(_tree(rel)):
                if isinstance(node, ast.Attribute) and node.attr == "ledger":
                    if not (isinstance(node.value, ast.Name) and node.value.id == "self"):
                        non_self.append((rel, node.lineno, ast.unparse(node)))
            bare.update(_bare_attr_census(rel, "ledger"))
        self.assertEqual(non_self, [])
        # 受け手でなく単独に現れる場所 (束縛・格納): ここが増えると別名ができている。
        self.assertEqual(dict(bare), {
            ("engine.py", "MemoryEngine.__init__", "Store"): 1,
            ("storage.py", "SqliteBackend.__init__", "Store"): 1,
            ("storage.py", "SqliteBackend.open_stores", "Load"): 2,
            ("storage.py", "SqliteBackend.open_stores", "Store"): 1,
            ("storage.py", "SqliteBackend.section", "Load"): 1,
        })

    def test_the_consolidation_cursor_moves_only_in_consolidate(self):
        self.assertEqual(_call_census("mark_consolidated"), {("engine.py", "MemoryEngine.consolidate._write", "self.ledger"): 1})
        # カーソルの値を書く式: 台帳の meta の置き場 (`meta` 属性への代入) と欄の書き込み。
        self.assertEqual(_writes_census(_is_attr("meta")), META_WRITES)
        # 欄の書き込みはファイルで絞らない (engine.py などの `x.ledger.meta["consolidated_upto"] = 0` も数える)。
        # engine.py の 2 件は、カーソルの値を表示用の辞書に写すだけ。
        self.assertEqual(_key_writes_census("consolidated_upto"), {
            ("engine.py", "MemoryEngine.audit._op", "Dict", "self.ledger.consolidated_upto()"): 1,
            ("engine.py", "MemoryEngine.seed_provenance._op", "Dict", "upto"): 1,
            ("ledger.py", "LedgerStore.mark_consolidated", "Assign", "upto_id"): 1,
            ("ledger.py", "_default_meta", "Dict", "0"): 1,
            ("storage.py", "load_ledger", "Dict", "upto"): 1,
        })


# --- 4d・4e: imprint_log・隔離は imprint 系、manas_log・内観は recall と record_introspection ----------
class TestImprintLogAndManasWritersAreFixed(unittest.TestCase):
    def test_imprint_log_and_quarantine_are_written_only_inside_alaya_imprint(self):
        # AGENTS.md の不変条件 4 のとおり、`alaya.imprint` を呼ぶ動詞は imprint・consolidate・replace_seed (raiya-correct) の 3 つ。
        self.assertEqual(_call_census("append_imprint_log"), {("alaya.py", "AlayaStore.imprint", "self"): 1})
        self.assertEqual(_call_census("_append_quarantine"), {("alaya.py", "AlayaStore._quarantine_proposal", "self"): 1})
        self.assertEqual(_call_census("imprint"), {
            ("cli.py", "Agent.imprint_from_turn", "self.engine"): 1,
            ("engine.py", "MemoryEngine.consolidate._write", "self.alaya"): 1,
            ("engine.py", "MemoryEngine.imprint._op", "self.alaya"): 1,
            ("engine.py", "MemoryEngine.replace_seed._op", "self.alaya"): 1,
            ("hooks/raiya_hook.py", "_do_observe", "engine"): 1,
            ("mcp_server.py", "_handle_tool_call", "engine"): 1,
        })
        self.assertEqual(_writes_census(_is_key("quarantine")), {
            ("alaya.py", "AlayaStore._append_quarantine", "Call:append"): 1,
            ("alaya.py", "AlayaStore._append_quarantine", "Store"): 1,
        })

    def test_imprint_log_buffer_is_written_only_by_append_imprint_log(self):
        # imprint_log の積む先 `_imprint_log_pending` は `append_imprint_log` を通らずに書けるので、積む先も固定する。
        self.assertEqual(_writes_census(_is_attr("_imprint_log_pending")), {
            ("alaya.py", "AlayaStore.__init__", "Store"): 1,
            ("alaya.py", "AlayaStore.append_imprint_log", "Call:append"): 1,
            ("storage.py", "flush_alaya", "Store"): 1,
            ("storage.py", "load_alaya", "Store"): 1,
        })

    def test_quarantine_buffer_is_written_only_by_append_quarantine(self):
        # DB の quarantine の行は `state["quarantine"]` でなく追記バッファ `_quarantine_pending` から INSERT される。
        self.assertEqual(_writes_census(_is_attr("_quarantine_pending")), {
            ("alaya.py", "AlayaStore.__init__", "Store"): 1,
            ("alaya.py", "AlayaStore._append_quarantine", "Call:append"): 1,
            ("storage.py", "flush_alaya", "Store"): 1,
            ("storage.py", "load_alaya", "Store"): 1,
        })

    def test_manas_buffers_are_written_only_by_their_append_methods(self):
        # DB の manas_log・introspections の行は、`state` でなく追記バッファから INSERT される。
        self.assertEqual(_writes_census(_is_attr("_log_pending")), {
            ("manas.py", "ManasStore.__init__", "Store"): 1,
            ("manas.py", "ManasStore._append_log", "Call:append"): 1,
            ("storage.py", "flush_manas", "Store"): 1,
            ("storage.py", "load_manas", "Store"): 1,
        })
        self.assertEqual(_writes_census(_is_attr("_introspections_pending")), {
            ("manas.py", "ManasStore.__init__", "Store"): 1,
            ("manas.py", "ManasStore._append_introspection", "Call:append"): 1,
            ("storage.py", "flush_manas", "Store"): 1,
            ("storage.py", "load_manas", "Store"): 1,
        })

    def test_manas_state_keys_are_exactly_the_known_three(self):
        # manas の state の未知の鍵は、そのまま meta の `manas.extra` に書かれる。新しい鍵を書く所が無いことを固定する。
        from raiya import storage
        self.assertEqual(storage._MANAS_KNOWN, ("ego_weight", "log", "introspections"))
        defaults = [sorted(k.value for k in n.keys) for n, scope in _walk_scoped(_tree("manas.py"))
                    if isinstance(n, ast.Dict) and scope == "_default_state"]
        self.assertEqual(defaults, [["ego_weight", "introspections", "log"]])
        # `state` への書き込み (束縛・欄の代入・setdefault・update): 欄の代入は log と ego_weight だけ。
        writes = {k: v for k, v in _writes_census(_is_attr("state"), files=["manas.py", "storage.py"]).items()
                  if k[0] == "manas.py" or "manas" in k[1]}
        self.assertEqual(writes, {
            ("manas.py", "ManasStore.__init__", "Store"): 1,
            ("manas.py", "ManasStore._append_log", "SubscriptStore"): 1,
            ("manas.py", "ManasStore.reduce_ego_weight", "SubscriptStore"): 1,
            ("storage.py", "load_manas", "Store"): 1,
        })
        # manas ストアの外 (`self.manas.state[...] = ...` など) から state を書く形は無い。
        outside = _writes_census(lambda n: isinstance(n, ast.Attribute) and n.attr == "state"
                                 and ast.unparse(n.value).split(".")[-1] == "manas")
        self.assertEqual(outside, {})
        setdefaults = [(scope, ast.unparse(n)) for n, scope in _walk_scoped(_tree("manas.py"))
                       if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("setdefault", "update")
                       and ast.unparse(n.func.value) in ("data", "state", "self.state")]
        self.assertEqual(setdefaults, [("ManasStore._backfill", "data.setdefault('introspections', [])")])

    def test_manas_state_appears_only_as_a_subscript_or_receiver(self):
        # `state = self.state; state['newkey'] = 1` や `f(self.state)`・`[self.state]` で鍵の固定を迂回できる。manas.py の `self.state` は、
        # 添字の対象 (`self.state[...]`) か属性・method の受け手 (`self.state.get(...)`) の形でだけ出てよく、束縛 (Store) は
        # `__init__` の 1 か所だけ。代入の右辺・引数・リストの要素などの出現は 0 件。
        tree = _tree("manas.py")
        parents = _parent_map(tree)
        offenders, stores = [], []
        for node, scope in _walk_scoped(tree):
            if isinstance(node, ast.Attribute) and node.attr == "state":
                p = parents[node]
                if isinstance(node.ctx, ast.Store):
                    stores.append((scope, node.lineno))
                elif not ((isinstance(p, (ast.Subscript, ast.Attribute)) and p.value is node)):
                    offenders.append((scope, node.lineno, ast.unparse(p)[:60]))
        self.assertEqual(offenders, [])
        self.assertEqual([sc for sc, _ in stores], ["ManasStore.__init__"])

    def test_manas_state_alias_detector_sees_each_form(self):
        for src in ("def f(self):\n    state = self.state\n", "def f(self):\n    g(self.state)\n",
                    "def f(self):\n    x = [self.state]\n", "def f(self):\n    return self.state\n"):
            tree = ast.parse(src)
            parents = _parent_map(tree)
            bad = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr == "state"
                   and not (isinstance(parents[n], (ast.Subscript, ast.Attribute)) and parents[n].value is n)]
            self.assertEqual(len(bad), 1, src)

    @staticmethod
    def _manas_state_offenders(tree):
        # 受け手の字面の末尾が `manas` の `.state` (`self.manas.state` など) で、添字の対象でも属性・method の受け手でもない出現。
        parents = _parent_map(tree)
        out = []
        for node, scope in _walk_scoped(tree):
            if (isinstance(node, ast.Attribute) and node.attr == "state"
                    and ast.unparse(node.value).split(".")[-1] == "manas"):
                p = parents[node]
                if not (isinstance(p, (ast.Subscript, ast.Attribute)) and p.value is node):
                    out.append((scope, node.lineno, ast.unparse(p)[:60]))
        return out

    def test_manas_state_outside_manas_py_appears_only_as_a_subscript_or_receiver(self):
        # engine などで `s = self.manas.state; s['newkey'] = 1` や `f(self.manas.state)`・`[self.manas.state]` と別名にして
        # manas の鍵の固定を迂回できる。受け手が `manas` で終わる `.state` は、全ファイルで添字の対象か受け手の形だけ。
        # (storage.py の load_manas / flush_manas の受け手は `store` で、この字面には当たらない。)
        offenders = []
        for rel in _py_files():
            offenders += [(rel,) + o for o in self._manas_state_offenders(_tree(rel))]
        self.assertEqual(offenders, [])

    def test_manas_state_outside_detector_sees_each_form(self):
        for src in ("def f(self):\n    s = self.manas.state\n", "def f(self):\n    g(self.manas.state)\n",
                    "def f(self):\n    x = [self.manas.state]\n", "def f(m):\n    return m.manas.state\n"):
            self.assertEqual(len(self._manas_state_offenders(ast.parse(src))), 1, src)
        for src in ("def f(self):\n    return self.manas.state['log']\n", "def f(self):\n    return self.manas.state.get('log')\n"):
            self.assertEqual(self._manas_state_offenders(ast.parse(src)), [], src)

    def test_manas_and_alaya_stores_are_never_aliased(self):
        # `m = self.manas; m.state['newkey'] = 1` で manas の書き手の固定を迂回できる。ledger と同じ形で、
        # `.manas`・`.alaya` が受け手でなく単独に出る場所を固定する (束縛・格納)。
        for name, expected in (("manas", {
            ("engine.py", "MemoryEngine.__init__", "Store"): 1,
            ("storage.py", "SqliteBackend.__init__", "Store"): 1,
            ("storage.py", "SqliteBackend.open_stores", "Load"): 2,
            ("storage.py", "SqliteBackend.open_stores", "Store"): 1,
            ("storage.py", "SqliteBackend.section", "Load"): 1,
        }), ("alaya", {
            ("engine.py", "MemoryEngine.__init__", "Store"): 1,
            ("storage.py", "SqliteBackend.__init__", "Store"): 1,
            ("storage.py", "SqliteBackend._read_imprint_log", "Load"): 1,
            ("storage.py", "SqliteBackend.open_stores", "Load"): 2,
            ("storage.py", "SqliteBackend.open_stores", "Store"): 1,
            ("storage.py", "SqliteBackend.section", "Load"): 1,
        })):
            bare = Counter()
            for rel in _py_files():
                bare.update(_bare_attr_census(rel, name))
            self.assertEqual(dict(bare), expected, name)

    def test_correct_verbs_are_called_only_from_correct_cli(self):
        # replace_seed は `alaya.imprint` を通って imprint_log・隔離を書く。人の訂正の入口 (raiya-correct) だけが呼ぶ。
        for verb in ("replace_seed", "withdraw_seed", "restore_seed"):
            self.assertEqual(_call_census(verb), {("correct_cli.py", "main", "engine"): 1}, verb)

    def test_manas_log_introspections_and_ego_weight_are_written_only_by_recall_and_record_introspection(self):
        self.assertEqual(_call_census("inject_composed"), {
            ("engine.py", "MemoryEngine.recall._op", "self.manas"): 1,
            ("manas.py", "ManasStore.inject", "self"): 1,
        })
        # `recall` を呼ぶ形 (他の動詞が `self.recall(...)` で注入ログを書く) は、入口の 4 か所だけ。
        self.assertEqual(_call_census("recall"), {
            ("cli.py", "Agent.cmd_converse", "self.engine"): 1,
            ("hooks/claude_code.py", "_cmd_recall", "engine"): 1,
            ("hooks/raiya_hook.py", "_do_recall", "engine"): 1,
            ("mcp_server.py", "_handle_tool_call", "engine"): 1,
        })
        self.assertEqual(_call_census("inject"), {})  # ManasStore.inject の呼び手は raiya/ に無い
        self.assertEqual(_call_census("reduce_ego_weight"), {("engine.py", "MemoryEngine.record_introspection._op", "self.manas"): 1})
        self.assertEqual(_call_census("record_introspection"), {
            ("cli.py", "Agent.cmd_introspect", "self.engine"): 1,
            ("engine.py", "MemoryEngine.record_introspection._op", "self.manas"): 1,
            ("mcp_server.py", "_handle_tool_call", "engine"): 1,
        })
        self.assertEqual(_call_census("_append_log"), {("manas.py", "ManasStore.inject_composed", "self"): 1})
        self.assertEqual(_call_census("_append_introspection"), {("manas.py", "ManasStore.record_introspection", "self"): 1})
        # 欄そのものを書く式 (state の log / introspections / ego_weight)。
        self.assertEqual(_writes_census(_is_key("ego_weight")), {("manas.py", "ManasStore.reduce_ego_weight", "Store"): 1})
        self.assertEqual(_writes_census(_is_key("log")), {
            ("manas.py", "ManasStore._append_log", "Call:append"): 1,
            ("manas.py", "ManasStore._append_log", "Store"): 1,
        })
        self.assertEqual(_writes_census(_is_key("introspections")),
                         {("manas.py", "ManasStore._append_introspection", "Call:append"): 1})

    def test_writes_detector_sees_calls_on_the_container_and_stores(self):
        src = "def f(s, e):\n    s['q'].append(e)\n    s['q'] = []\n    del s['q']\n    x = s['q']\n"
        self.assertEqual(sorted(_writes_in(ast.parse(src), _is_key("q")).items()),
                         [(("f", "Call:append"), 1), (("f", "Del"), 1), (("f", "Store"), 1)])


# --- 5d: backend を読み込み LLM を呼ぶのは propose と consolidate (と CLI・失敗経路の例外型) だけ ------
class TestLlmCallersAreFixed(unittest.TestCase):
    def test_backend_is_imported_only_at_these_places(self):
        found = {}
        for rel in _py_files():
            c = _imports_named(_tree(rel), "backend")
            if c:
                found[rel] = dict(c)
        # engine は関数の中の遅延 import 2 つ (propose・consolidate)。hooks/core.py は失敗経路で例外型を取るだけ。
        # cli.py は最上位 (CLI だけ。モジュール表の「outside the engine, cli.py calls backend.call_llm directly」)。
        self.assertEqual(found, {
            "cli.py": {"": 1},
            "engine.py": {"MemoryEngine.propose": 1, "MemoryEngine.consolidate": 1},
            "hooks/core.py": {"_exc_summary": 1},
        })

    def test_call_llm_is_named_only_where_an_llm_call_is_allowed(self):
        found = Counter()
        for rel in _py_files():
            for node, scope in _walk_scoped(_tree(rel)):
                if (isinstance(node, ast.Attribute) and node.attr == "call_llm") or (
                        isinstance(node, ast.Name) and node.id == "call_llm"):
                    found[(rel, scope)] += 1
        self.assertEqual(dict(found), {
            ("cli.py", "Agent.cmd_introspect"): 1,
            ("cli.py", "Agent.cmd_converse"): 1,
            ("engine.py", "MemoryEngine.propose"): 1,
            ("engine.py", "MemoryEngine.consolidate"): 1,
        })
        # engine.py の中で名前 `backend` を使うのも、その 2 つの動詞だけ。
        used = Counter()
        for node, scope in _walk_scoped(_tree("engine.py")):
            if isinstance(node, ast.Name) and node.id == "backend":
                used[scope] += 1
        self.assertEqual(dict(used), {"MemoryEngine.propose": 1, "MemoryEngine.consolidate": 2})

    def test_propose_and_consolidate_are_called_only_from_the_allowed_places(self):
        # 他の動詞が `self.propose(...)` / `self.consolidate()` を呼ぶと、LLM を呼ぶ動詞が増える。
        self.assertEqual(_call_census("propose"), {("cli.py", "Agent.imprint_from_turn", "self.engine"): 1})
        self.assertEqual(_call_census("consolidate"), {("hooks/core.py", "_run_consolidation", "engine"): 2})

    def test_backend_import_detector_sees_every_form(self):
        src = ("from . import backend\nfrom .backend import X\nfrom ..backend import Y\nimport raiya.backend\n"
               "def f():\n    from raiya import backend as b\n")
        self.assertEqual(dict(_imports_named(ast.parse(src), "backend")), {"": 4, "f": 1})


# --- 5c: mcp の process が backend を読み込む 4 か所に届く道 (cli・hooks の import、propose / consolidate の別名) ---
_REACH_TARGETS = ("raiya.cli", "raiya.mcp_server", "raiya.hooks")


def _package_of(rel):
    """raiya/ の下の file `rel` が属する package の絶対名 (`hooks/core.py` → `raiya.hooks`、`mcp_server.py` → `raiya`)。"""
    return ".".join(["raiya"] + [p for p in rel.split("/")[:-1]])


def _absolute_import_names(rel, node):
    """Import / ImportFrom が名指す絶対名を返す。相対の import は file の package と level から直す。
    `from M import a` は M と M.a の両方 (`from . import cli` は raiya と raiya.cli)。`import a.b` は a.b。"""
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    base = _package_of(rel).split(".")
    if node.level:
        base = base[:len(base) - (node.level - 1)]
        mod = ".".join(base + ([node.module] if node.module else []))
    else:
        mod = node.module or ""
    names = [mod]
    for a in node.names:
        if a.name != "*":
            names.append(mod + "." + a.name)
    return names


def _reach_imports_src(rel, src):
    """cli・mcp_server・hooks (とその下) を名指す import 文を (ファイル, 囲む関数, 当たった対象) で数える。
    1 文が同じ対象に当たるのは 1 回だけ (`from .core import (a, b)` は raiya.hooks 1 回)。関数・if・try の中の import も数える。"""
    out = Counter()
    for node, scope in _walk_scoped(ast.parse(src)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            hit = {t for n in _absolute_import_names(rel, node) for t in _REACH_TARGETS
                   if n == t or n.startswith(t + ".")}
            for t in hit:
                out[(rel, scope, t)] += 1
    return out


_LLM_VERBS = ("propose", "consolidate")


def _verb_name_outside_call_func_src(rel, src):
    """名前 `propose`・`consolidate` (Name と Attribute) が、呼び出しの関数の位置 (`x.propose(...)` の `func`) の外に出る所を
    (ファイル, 囲む関数, "Name" か "Attribute") で数える。`def` の名前・キーワード引数の名前・文字列は AST の Name / Attribute でないので数えない。"""
    tree = ast.parse(src)
    call_funcs = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    out = Counter()
    for node, scope in _walk_scoped(tree):
        if id(node) in call_funcs:
            continue
        if isinstance(node, ast.Name) and node.id in _LLM_VERBS:
            out[(rel, scope, "Name")] += 1
        elif isinstance(node, ast.Attribute) and node.attr in _LLM_VERBS:
            out[(rel, scope, "Attribute")] += 1
    return out


class TestMcpReachesNoBackendLoaderViaImportsOrAliases(unittest.TestCase):
    # E1 の性質 5c「MCP の 5 tool のどれも backend を import しない」の残りを塞ぐ 2 つ。backend を読み込む 4 か所 (cli.py の最上位・
    # engine の propose / consolidate の中・hooks/core.py の _exc_summary の中) は上の TestLlmCallersAreFixed が全ファイルの等号で固定する。
    # ここは、そこに届く道のうち、閉じた構文で尽きるものを固定する。
    # (F1) raiya/ の全 .py の import 文 (関数・if・try の中も) のうち、`raiya.cli`・`raiya.mcp_server`・`raiya.hooks` (とその下) に当たるものの全数。
    #   これで mcp_server.py や alaya.py の関数の中に `from . import cli` や `from .hooks.core import _exc_summary` を足すと表が変わって落ちる。
    #   hooks の package に入る import は hooks/ の 2 つの `from .core import (…)` だけ (core を名指す import は hooks の外に無い)。
    # (F2) 名前 `propose`・`consolidate` が呼び出しの関数の位置の外に出る所の全数。束縛したメソッドの表 (`{'c': engine.consolidate}`)・
    #   `functools.partial(engine.propose)`・`f = self.consolidate`・クラス本体の `run = consolidate` で LLM を呼ぶ動詞を別の名で呼ぶ形を落とす。
    # 限定 (固定の外。設計の場合分けの (イ) と土台): 名前を文字列で渡して読み込む・引く形 (`importlib`・`__import__`・`exec`・`eval`・`runpy`・
    #   `getattr(engine, "consolidate")`・`vars(MemoryEngine)["consolidate"]`) は見ない (`importlib`・`__import__` の名は別の固定が 0 と縛る)。
    #   土台: mcp の process の入口が `raiya.mcp_server` であること (pyproject の scripts は Python のコードでないので見ない)・
    #   第三者のコードと site の初期化が `raiya.backend` を読み込まないこと・モジュールの読み込みが import 文か文字列で名を渡す呼び出しを通ること。
    #   `from x import propose` のような import の別名 (alias) の名前は AST の Name でないので F2 は数えない (cli・hooks・engine のそれは F1 と、
    #   backend の import の固定が見る)。
    # 限定 (固定の外。QA が 2026-12-01 に見つけた形。名前 `propose`・`consolidate` を Name・Attribute として読まずに動詞に届く):
    #   (X1) tool 名から作る getattr の dispatch (`getattr(engine, name[len("memory_"):], None)`)。ふつうの書き換え (if の連鎖を
    #     tool 名から動詞を引く形に畳む) で出る形で、全テストを通ったまま mcp の process で engine の中の backend の import 文に届くと
    #     QA が確かめた (2026-12-01)。名前が文字列のリテラルでなく client の要求から来るので、上の字面の `getattr(engine, "consolidate")` と別の形。
    #   (X2) `inspect.getmembers(engine, inspect.ismethod)` から名で引く形。
    #   (X3) `match engine: case object(consolidate=c)` (キーワード属性の名は str で、Name でも Attribute でもない)。
    #   (X4) `raiya/__init__.py` の `__all__` に名を書き、新しいファイルの `from raiya import *` から遅延 import する形。
    #   (X5) 登録のデコレータ (モジュールの list や `f.__name__` を鍵にした dict に集める形)。いまは別の固定 (モジュールの可変の束縛・
    #     状態の付着の固定) にたまたま落ちるだけで、F1・F2 が見て落とすのではない。
    # この固定は「見つけた形を数える網」で、backend が mcp の process に読み込まれないことの全称は言わない。
    EXPECTED_REACH_IMPORTS = {
        # hooks/claude_code.py:74 と hooks/raiya_hook.py:33 の `from .core import (…)` (hooks の package の中から core を取る)。
        ("hooks/claude_code.py", "", "raiya.hooks"): 1,
        ("hooks/raiya_hook.py", "", "raiya.hooks"): 1,
    }
    EXPECTED_VERB_NAMES = {
        # backend.py `_model_for` の局所変数 `propose = purpose == "propose"` (151・153・157 行)。LLM を呼ぶ動詞の別名ではない。
        ("backend.py", "_model_for", "Name"): 3,
    }

    def test_reach_import_detector_counts_every_form(self):
        bad = {
            "from . import cli": ("alaya.py", "from . import cli\n"),
            "from .cli import Agent": ("alaya.py", "from .cli import Agent\n"),
            "import raiya.cli as c": ("alaya.py", "import raiya.cli as c\n"),
            "from raiya import cli": ("alaya.py", "from raiya import cli\n"),
            "hooks の中の from .. import cli": ("hooks/core.py", "from .. import cli\n"),
            "from .hooks.core import _exc_summary": ("mcp_server.py", "from .hooks.core import _exc_summary\n"),
            "from .hooks import core": ("mcp_server.py", "from .hooks import core\n"),
            "import raiya.hooks.core": ("mcp_server.py", "import raiya.hooks.core\n"),
            "from . import mcp_server": ("alaya.py", "from . import mcp_server\n"),
            "関数の中の import": ("alaya.py", "def f():\n    from . import cli\n"),
            "except の中の import": ("mcp_server.py",
                                    "try:\n    pass\nexcept Exception as e:\n    from .hooks.core import _exc_summary\n"),
            "hooks の中の from . import x (= raiya.hooks.x)": ("hooks/core.py", "from . import x\n"),
            "hooks の兄弟 from .core import": ("hooks/claude_code.py", "from .core import (a, b)\n"),
        }
        for label, (rel, src) in bad.items():
            with self.subTest(label):
                self.assertEqual(sum(_reach_imports_src(rel, src).values()), 1, label)
        # 絶対名と囲む関数の字面
        with self.subTest("囲む関数の字面 (raiya.cli)"):
            self.assertEqual(_reach_imports_src("mcp_server.py", "def g():\n    from . import cli\n"),
                             Counter({("mcp_server.py", "g", "raiya.cli"): 1}))
        with self.subTest("囲む関数の字面 (raiya.hooks)"):
            self.assertEqual(_reach_imports_src("mcp_server.py", "def g():\n    from .hooks.core import _exc_summary\n"),
                             Counter({("mcp_server.py", "g", "raiya.hooks"): 1}))
        # 1 文が 2 つの対象に当たれば 2 行
        with self.subTest("1 文が 2 つの対象に当たれば 2 行"):
            self.assertEqual(_reach_imports_src("alaya.py", "import raiya.cli, raiya.hooks\n"),
                             Counter({("alaya.py", "", "raiya.cli"): 1, ("alaya.py", "", "raiya.hooks"): 1}))
        good = {
            "from . import config": ("alaya.py", "from . import config\n"),
            "import json": ("alaya.py", "import json\n"),
            "from .config import get": ("alaya.py", "from .config import get\n"),
            "hooks の中の from .. import config": ("hooks/core.py", "from .. import config\n"),
            "import raiya": ("alaya.py", "import raiya\n"),
            "from raiya import engine": ("alaya.py", "from raiya import engine\n"),
            "名前の先頭だけ似る (raiya.client)": ("alaya.py", "import raiya.client\nfrom .client import x\n"),
            "from . import *": ("alaya.py", "from . import *\n"),
        }
        for label, (rel, src) in good.items():
            with self.subTest(label):
                self.assertEqual(sum(_reach_imports_src(rel, src).values()), 0, label)

    def test_reach_imports_in_raiya_match_the_allowed_table(self):
        got = Counter()
        files = _py_files()
        self.assertIn("mcp_server.py", files)
        self.assertIn("hooks/core.py", files)
        for rel in files:
            got += _reach_imports_src(rel, _raiya_src(rel))
        self.assertEqual(dict(got), self.EXPECTED_REACH_IMPORTS)

    def test_verb_name_detector_counts_every_form(self):
        bad = {
            "束縛したメソッドの表": "def f(engine):\n    t = {'c': engine.consolidate}\n",
            "functools.partial": "import functools\ndef f(engine):\n    functools.partial(engine.propose)\n",
            "f = self.consolidate": "class A:\n    def g(self):\n        f = self.consolidate\n",
            "クラス本体の run = consolidate": "class A:\n    def consolidate(self):\n        pass\n    run = consolidate\n",
            "局所変数の Name": "def f():\n    propose = 1\n",
            "return で返す属性": "def f(e):\n    return e.propose\n",
            "呼び出しの func の中の属性": "def f(e):\n    e.propose.__call__()\n",
            "引数に渡す Name": "def f(g, consolidate):\n    g(consolidate)\n",
        }
        for label, src in bad.items():
            with self.subTest(label):
                self.assertEqual(sum(_verb_name_outside_call_func_src("x.py", src).values()), 1, label)
        self.assertEqual(_verb_name_outside_call_func_src("x.py", "def f(e):\n    t = {'c': e.consolidate}\n"),
                         Counter({("x.py", "f", "Attribute"): 1}))
        self.assertEqual(_verb_name_outside_call_func_src("x.py", "class A:\n    def g(self):\n        propose = 1\n"),
                         Counter({("x.py", "A.g", "Name"): 1}))
        good = {
            "属性の呼び出し": "def f(e):\n    e.propose(1)\n    e.consolidate()\n",
            "名前の呼び出し": "def f(propose, consolidate):\n    propose(1)\n    consolidate()\n",
            "def の名前": "class A:\n    def propose(self):\n        pass\n    def consolidate(self):\n        pass\n",
            "キーワード引数の名前": "def f(g):\n    g(propose=1, consolidate=2)\n",
            "文字列": "def f():\n    return 'propose', 'consolidate'\n",
            "別の名前": "def f(e):\n    e.proposed\n    e.reconsolidate\n",
        }
        for label, src in good.items():
            with self.subTest(label):
                self.assertEqual(sum(_verb_name_outside_call_func_src("x.py", src).values()), 0, label)

    def test_verb_names_outside_call_func_in_raiya_match_the_allowed_table(self):
        got = Counter()
        for rel in _py_files():
            got += _verb_name_outside_call_func_src(rel, _raiya_src(rel))
        self.assertEqual(dict(got), self.EXPECTED_VERB_NAMES)


# --- 6a: claude_code の main は Exception を全部受けて何も返さない -----------------------------------
def _main_shape_problems(src):
    """`main` が「_main_impl を 1 つの try で包み、Exception だけを受けて pass」の形から外れている点を返す。"""
    tree = ast.parse(src)
    mains = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"]
    if len(mains) != 1:
        return ["main が 1 つでない"]
    body = list(mains[0].body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    problems = []
    if len(body) != 1 or not isinstance(body[0], ast.Try):
        return ["main の本体が try 1 つでない"]
    t = body[0]
    if [ast.unparse(s) for s in t.body] != ["_main_impl(argv)"]:
        problems.append("try の本体が `_main_impl(argv)` だけでない")
    if len(t.handlers) != 1 or t.handlers[0].type is None or ast.unparse(t.handlers[0].type) != "Exception":
        problems.append("handler が `except Exception` 1 つだけでない")
    elif [type(s).__name__ for s in t.handlers[0].body] != ["Pass"]:
        problems.append("handler の本体が pass だけでない")
    if t.orelse or t.finalbody:
        problems.append("else / finally がある")
    if any(isinstance(n, (ast.Return, ast.Raise)) and getattr(n, "value", getattr(n, "exc", None)) is not None
           for n in ast.walk(mains[0])):
        problems.append("main が値・例外を返す/出す")
    guard = [n for n in tree.body if isinstance(n, ast.If) and ast.unparse(n.test) == "__name__ == '__main__'"]
    if len(guard) != 1 or [ast.unparse(s) for s in guard[0].body] != ["main()"] or guard[0].orelse:
        problems.append("`if __name__ == '__main__'` が `main()` だけでない")
    return problems


class TestClaudeCodeHooksMainSwallowsEveryException(unittest.TestCase):
    # 「常に exit 0」のうち構造で言えるのは「Exception に限り」: BaseException (KeyboardInterrupt・SystemExit)・
    # main に入る前の import の失敗・シグナルや OOM は固定の外 (§5 裁定 4: 広げない)。
    def test_main_has_the_exact_shape(self):
        with open(os.path.join(RAIYA, "hooks/claude_code.py"), "r", encoding="utf-8") as f:
            self.assertEqual(_main_shape_problems(f.read()), [])

    def test_main_impl_is_called_only_from_main_and_nothing_exits_nonzero(self):
        self.assertEqual(_call_census("_main_impl"), {("hooks/claude_code.py", "main", ""): 1})
        for rel in ("hooks/claude_code.py", "hooks/core.py"):
            exits = []
            for node in ast.walk(_tree(rel)):
                if isinstance(node, ast.Attribute) and node.attr in ("exit", "_exit") and isinstance(node.value, ast.Name) \
                        and node.value.id in ("sys", "os"):
                    exits.append((rel, node.lineno, ast.unparse(node)))
                elif isinstance(node, ast.Name) and node.id in ("SystemExit", "exit", "quit"):
                    exits.append((rel, node.lineno, node.id))
            self.assertEqual(exits, [])

    def test_shape_check_rejects_the_violations_it_exists_for(self):
        good = ("def main(argv=None):\n    try:\n        _main_impl(argv)\n    except Exception:\n        pass\n\n"
                "if __name__ == '__main__':\n    main()\n")
        self.assertEqual(_main_shape_problems(good), [])
        self.assertEqual(_main_shape_problems(good.replace("except Exception:", "except BaseException:")),
                         ["handler が `except Exception` 1 つだけでない"])
        self.assertEqual(_main_shape_problems(good.replace("except Exception:", "except:")),
                         ["handler が `except Exception` 1 つだけでない"])
        self.assertEqual(_main_shape_problems(good.replace("pass", "raise")),
                         ["handler の本体が pass だけでない"])
        self.assertEqual(_main_shape_problems(good.replace("main()\n", "sys.exit(main())\n")),
                         ["`if __name__ == '__main__'` が `main()` だけでない"])
        self.assertEqual(_main_shape_problems(good.replace("        pass\n", "        pass\n    finally:\n        pass\n")),
                         ["else / finally がある"])


# --- 6b: raiya_hook の process を終わらせる名は main の最後の `sys.exit(code)` 1 件だけ -------------------
def _is_exit_name_node(node):
    """claude_code.py / core.py の固定と同じ名の集合 (`sys`/`os` の `.exit`/`._exit`、Name の SystemExit/exit/quit)。"""
    if isinstance(node, ast.Attribute) and node.attr in ("exit", "_exit") and isinstance(node.value, ast.Name) \
            and node.value.id in ("sys", "os"):
        return True
    return isinstance(node, ast.Name) and node.id in ("SystemExit", "exit", "quit")


def _raiya_hook_exit_problems(src):
    """exit の名が `main` の最後の文 `sys.exit(code)` 1 件だけで、`code` が `run(argv)` か handler の `code = 0` だけで決まる形から外れた点。"""
    tree = ast.parse(src)
    problems = []
    hits = [n for n in ast.walk(tree) if _is_exit_name_node(n)]
    if len(hits) != 1:
        problems.append("exit の名が 1 件でない ({} 件)".format(len(hits)))
    mains = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"]
    if len(mains) != 1:
        return problems + ["main が 1 つでない"]
    body = list(mains[0].body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    if not body or ast.unparse(body[-1]) != "sys.exit(code)":
        problems.append("main の最後の文が `sys.exit(code)` でない")
    if len(body) != 2 or not isinstance(body[0], ast.Try):
        problems.append("main の本体が try と最後の sys.exit(code) の 2 文でない")
    else:
        t = body[0]
        if [ast.unparse(s) for s in t.body] != ["code = run(argv)"]:
            problems.append("try の本体が `code = run(argv)` だけでない")
        if len(t.handlers) != 1 or t.handlers[0].type is None or ast.unparse(t.handlers[0].type) != "Exception":
            problems.append("handler が `except Exception` 1 つだけでない")
        if t.handlers:
            # handler の本体は「内側の try (`except Exception: pass` だけ・else/finally なし) + `code = 0`」の 2 文。
            # 内側の try の本体 (`_emit(...)`) は中身を縛らない: Exception は内側の handler が受けるので、何を書いても
            # 次の `code = 0` に届く (BaseException は固定の外)。
            hb = t.handlers[0].body
            inner_ok = (len(hb) == 2 and isinstance(hb[0], ast.Try) and len(hb[0].handlers) == 1
                        and hb[0].handlers[0].type is not None
                        and ast.unparse(hb[0].handlers[0].type) == "Exception"
                        and [ast.unparse(x) for x in hb[0].handlers[0].body] == ["pass"]
                        and not hb[0].orelse and not hb[0].finalbody and ast.unparse(hb[1]) == "code = 0")
            if not inner_ok:
                problems.append("handler の本体が「内側の try (except Exception: pass だけ) と `code = 0`」の 2 文でない")
        if t.orelse or t.finalbody:
            problems.append("else / finally がある")
    stores = [n for n in ast.walk(mains[0]) if isinstance(n, ast.Name) and n.id == "code"
              and isinstance(n.ctx, (ast.Store, ast.Del))]
    if len(stores) != 2:
        problems.append("main の中の `code` への代入が 2 つでない ({} 個)".format(len(stores)))
    if any(isinstance(n, ast.ExceptHandler) and n.name == "code" for n in ast.walk(mains[0])):
        problems.append("`except … as code` が `code` を束縛する")
    if any(isinstance(n, (ast.Return, ast.Raise)) for n in ast.walk(mains[0])):
        problems.append("main が return / raise を持つ")
    guard = [n for n in tree.body if isinstance(n, ast.If) and ast.unparse(n.test) == "__name__ == '__main__'"]
    if len(guard) != 1 or [ast.unparse(s) for s in guard[0].body] != ["main()"] or guard[0].orelse:
        problems.append("`if __name__ == '__main__'` が `main()` だけでない")
    return problems


class TestRaiyaHookExitsOnlyAtTheEndOfMain(unittest.TestCase):
    # raiya-hook は exit 2 (契約拒否) を出す。process を終わらせる名は main の最後の `sys.exit(code)` だけで、
    # code は `run(argv)` の返り値か、Exception を受けた handler の `code = 0` のどちらかでしか決まらない (不変条件 6)。
    # BaseException (KeyboardInterrupt・SystemExit)・import の失敗・シグナルは固定の外 (claude_code 側と同じ)。
    # 別名 import (`from sys import exit as bye`・`import sys as s`)・`getattr(sys, 'exit')` も固定の外 (claude_code 側と同じ)。
    def test_exit_name_is_only_the_last_statement_of_main(self):
        with open(os.path.join(RAIYA, "hooks/raiya_hook.py"), "r", encoding="utf-8") as f:
            self.assertEqual(_raiya_hook_exit_problems(f.read()), [])

    GOOD = ("import sys\n\n"
            "def helper():\n    return 0\n\n"
            "def run(argv=None):\n    return 0\n\n"
            "def main(argv=None):\n"
            "    try:\n        code = run(argv)\n"
            "    except Exception as e:  # c\n"
            "        try:\n            helper()\n        except Exception:\n            pass\n"
            "        code = 0\n"
            "    sys.exit(code)\n\n\n"
            "if __name__ == '__main__':\n    main()\n")

    HANDLER_BODY = "handler の本体が「内側の try (except Exception: pass だけ) と `code = 0`」の 2 文でない"
    ONE_HANDLER = "handler が `except Exception` 1 つだけでない"
    ASSIGNS = "main の中の `code` への代入が 2 つでない (3 個)"

    def _mutate(self, old, new):
        self.assertIn(old, self.GOOD)
        return self.GOOD.replace(old, new, 1)

    def test_exit_check_rejects_the_violations_it_exists_for(self):
        self.assertEqual(_raiya_hook_exit_problems(self.GOOD), [])
        # コメントの変更では落ちない
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("# c", "# 別のコメント")), [])
        one = "exit の名が 1 件でない (2 件)"
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("def helper():\n    return 0", "def helper():\n    sys.exit(2)")), [one])
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("def helper():\n    return 0", "def helper():\n    raise SystemExit(2)")), [one])
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("def run(argv=None):\n    return 0", "def run(argv=None):\n    os._exit(2)")), [one])
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("            pass\n", "            sys.exit(2)\n")),
                         [one, self.HANDLER_BODY])
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("    sys.exit(code)\n", "    sys.exit(2)\n")),
                         ["main の最後の文が `sys.exit(code)` でない"])
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("        code = 0\n", "        code = 2\n")),
                         [self.HANDLER_BODY])
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("    sys.exit(code)\n", "    code = 2\n    sys.exit(code)\n")),
                         ["main の本体が try と最後の sys.exit(code) の 2 文でない",
                          "main の中の `code` への代入が 2 つでない (3 個)"])
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("except Exception as e:", "except BaseException as e:")),
                         ["handler が `except Exception` 1 つだけでない"])
        self.assertEqual(_raiya_hook_exit_problems(self._mutate("main()\n", "sys.exit(main())\n")),
                         ["exit の名が 1 件でない (2 件)", "`if __name__ == '__main__'` が `main()` だけでない"])
        inner = "        try:\n            helper()\n        except Exception:\n            pass\n"
        p = _raiya_hook_exit_problems
        self.assertEqual(p(self._mutate("except Exception as e:", "except Exception as code:")),
                         ["`except … as code` が `code` を束縛する"])
        self.assertEqual(p(self._mutate(inner, "        helper()\n")), [self.HANDLER_BODY])
        self.assertEqual(p(self._mutate("        code = 0\n", "        1 / 0\n        code = 0\n")), [self.HANDLER_BODY])
        self.assertEqual(p(self._mutate("def helper():\n    return 0", "def helper():\n    exit(2)")), [one])
        self.assertEqual(p(self._mutate("def helper():\n    return 0", "def helper():\n    quit(2)")), [one])
        self.assertEqual(p(self.GOOD + "\ndef main():\n    pass\n"), ["main が 1 つでない"])
        self.assertEqual(p(self._mutate("code = run(argv)", "code = run(argv) or 2")),
                         ["try の本体が `code = run(argv)` だけでない"])
        self.assertEqual(p(self._mutate("        code = 0\n    sys.exit", "        code = 0\n    except ValueError:\n        pass\n    sys.exit")),
                         [self.ONE_HANDLER])
        self.assertEqual(p(self._mutate("        code = 0\n    sys.exit", "        code = 0\n    finally:\n        pass\n    sys.exit")),
                         ["else / finally がある"])
        self.assertEqual(p(self._mutate("        code = 0\n    sys.exit", "        code = 0\n    else:\n        pass\n    sys.exit")),
                         ["else / finally がある"])
        self.assertEqual(p(self._mutate("except Exception as e:", "except:")), [self.ONE_HANDLER])
        self.assertEqual(p(self._mutate("            pass\n", "            del code\n")), [self.HANDLER_BODY, self.ASSIGNS])
        self.assertEqual(p(self._mutate("            pass\n", "            return\n")),
                         [self.HANDLER_BODY, "main が return / raise を持つ"])
        guard = "`if __name__ == '__main__'` が `main()` だけでない"
        self.assertEqual(p(self.GOOD + "if __name__ == '__main__':\n    main()\n"), [guard])
        self.assertEqual(p(self.GOOD + "else:\n    pass\n"), [guard])
        # 別の条件の if は guard に数えない (判定式を `__name__ == '__main__'` に限る)
        self.assertEqual(p(self.GOOD + "if x:\n    main()\n"), [])
        # main の docstring は本体の形に数えない
        self.assertEqual(p(self._mutate("def main(argv=None):\n", 'def main(argv=None):\n    """doc"""\n')), [])
        # docstring でない式 (`helper()`) は飛ばさない: try より前の文として数える
        self.assertEqual(p(self._mutate("def main(argv=None):\n", "def main(argv=None):\n    helper()\n")),
                         ["main の本体が try と最後の sys.exit(code) の 2 文でない"])
        # 内側の try の本体は縛らないが、raise は main 全体の検査で拾う
        self.assertEqual(p(self._mutate("            helper()\n", "            raise KeyboardInterrupt\n")),
                         ["main が return / raise を持つ"])
        # main の本体の形 (try が無い・handler の本体の文の数・内側の try の handler / else / finally)
        self.assertEqual(p(self._mutate("    try:\n        code = run(argv)\n    except Exception as e:  # c\n" + inner + "        code = 0\n",
                                        "    code = run(argv)\n")),
                         ["main の本体が try と最後の sys.exit(code) の 2 文でない",
                          "main の中の `code` への代入が 2 つでない (1 個)"])
        self.assertEqual(p(self._mutate("        code = 0\n", "")), [self.HANDLER_BODY, "main の中の `code` への代入が 2 つでない (1 個)"])
        self.assertEqual(p(self._mutate("        code = 0\n", "        code = 0\n        helper()\n")), [self.HANDLER_BODY])
        self.assertEqual(p(self._mutate("            pass\n", "            pass\n        except ValueError:\n            pass\n")), [self.HANDLER_BODY])
        self.assertEqual(p(self._mutate("        except Exception:\n            pass\n", "        except:\n            pass\n")), [self.HANDLER_BODY])
        self.assertEqual(p(self._mutate("        except Exception:\n            pass\n", "        except BaseException:\n            pass\n")),
                         [self.HANDLER_BODY])
        self.assertEqual(p(self._mutate("            pass\n", "            pass\n        else:\n            pass\n")), [self.HANDLER_BODY])
        self.assertEqual(p(self._mutate("            pass\n", "            pass\n        finally:\n            pass\n")), [self.HANDLER_BODY])


# --- 6d: hooks.log に書く文面は有界な事実だけ -------------------------------------------------------
class TestHooksLogMessagesAreFixed(unittest.TestCase):
    # `_log(state_dir, message)` は任意の文字列を受ける。何を渡すかは呼ぶ所の書き方に任されているので、hooks の中の 27 か所の
    # 呼び出しの (ファイル, 囲む関数, 文面の型, 差し込む式) を等号で固定する。差し込む式は、会話の本文を持たない値だけ:
    # 例外の要約 (`_exc_summary` = クラス名と長さ)・類別・件数・session id (`_safe_session_id` / `_log_session` を通したもの)・
    # 定数・停止の理由の定型句。この表に無い呼び出し・差し込みが足されたら、本文を書かないか人が読んでから表に足す。
    # 一段深い値 (`parse_notes` の文面・`prep.skip`・`config.summary(cfg)`・`refusal.code`・`recorded[...]`・`counts[...]`) の中身は、
    # この固定では確かめていない (それぞれ別の関数の返り値)。
    EXPECTED_CALLS = {
        ("hooks/claude_code.py", "_claim_session_cache", "'session={} キャッシュに使用済みの印を書けず'", ("_safe_session_id(session_id)",)): 1,
        ("hooks/claude_code.py", "_cmd_stop", "'session={} skip: キャッシュは前の往復で使用済み (この往復の recall が書いていない)'", ("_safe_session_id(session_id)",)): 1,
        ("hooks/claude_code.py", "_cmd_stop", "'session={} ledger_id={} pending={}'", ("_safe_session_id(session_id)", "recorded['ledger_id']", "recorded['pending']")): 1,
        ("hooks/claude_code.py", "_cmd_stop", "'session={} skip: assistant_text が空'", ("_safe_session_id(session_id)",)): 1,
        ("hooks/claude_code.py", "_cmd_stop", "'session={} skip: user_text が空/短い/スラッシュ/harness 注入'", ("_safe_session_id(session_id)",)): 1,
        ("hooks/claude_code.py", "_cmd_stop", "'session={} skip: サブエージェント (agent_id)'", ("_safe_session_id(session_id)",)): 1,
        ("hooks/claude_code.py", "_cmd_stop", "'session={} skip: 貼り付け/private を除いた user_text が空/短い/スラッシュ/harness 注入'", ("_safe_session_id(session_id)",)): 1,
        ("hooks/claude_code.py", "_cmd_stop", "'session={} 本文を{}字で切り詰めました'", ("_safe_session_id(session_id)", "TRUNCATE_LIMIT")): 1,
        ("hooks/claude_code.py", "_main_impl", "'config 不正 ({}) — 有効なキーと env で続行'", ("config.summary(cfg)",)): 1,
        ("hooks/claude_code.py", "_main_impl", "'stdin 解析失敗 ({}): {}'", ("sub", "_exc_summary(e)")): 1,
        ("hooks/claude_code.py", "_main_impl", "'{} 失敗: {}'", ("sub", "_exc_summary(e)")): 1,
        ("hooks/claude_code.py", "_main_impl", "'旧 JSON 版の state (移行しない。脇に退けてから起動)'", ()): 1,
        ("hooks/claude_code.py", "_main_impl", "'状態DB 読めず category={}'", ("e.category",)): 1,
        ("hooks/core.py", "_run_consolidation", "'session={} consolidate失敗: {}'", ("log_sid", "_exc_summary(e)")): 1,
        ("hooks/core.py", "_run_consolidation", "'session={} parse_notes: {}'", ("log_sid", "'; '.join(parse_notes)")): 1,
        ("hooks/core.py", "_run_consolidation", "line", ()): 1,
        ("hooks/raiya_hook.py", "_do_compact", "'session={} compact window={} keep={} elided={} unknown={} chars={}'", ("session_id", "counts['window_n']", "counts['keep']", "counts['elided']", "counts['unknown']", "counts['chars']")): 1,
        ("hooks/raiya_hook.py", "_do_observe", "'session={} observe observations={} truncated={} proposals={} planted={} 遍計所執={} reject={}'", ("session_id", "counts['observations']", "counts['truncated']", "counts['proposals']", "counts['planted']", "counts['遍計所執']", "counts['reject']")): 1,
        ("hooks/raiya_hook.py", "_do_observe", "'session={} observe skip:no_project'", ("session_id",)): 1,
        ("hooks/raiya_hook.py", "_do_record", "'session={} ledger_id={} pending={}'", ("session_id", "recorded['ledger_id']", "recorded['pending']")): 1,
        ("hooks/raiya_hook.py", "_do_record", "'session={} {}'", ("session_id", "prep.skip")): 1,
        ("hooks/raiya_hook.py", "_do_record", "'session={} 本文を{}字で切り詰めました'", ("session_id", "TRUNCATE_LIMIT")): 1,
        ("hooks/raiya_hook.py", "_log_refusal", "'session={} refused:{} field={}'", ("session", "refusal.code", "field")): 1,
        ("hooks/raiya_hook.py", "run", "'config 不正 ({}) — 有効なキーと env で続行'", ("config.summary(cfg)",)): 1,
        ("hooks/raiya_hook.py", "run", "'session={} {} 失敗: {}'", ("session_id", "verb", "_exc_summary(e)")): 1,
        ("hooks/raiya_hook.py", "run", "'旧 JSON 版の state (移行しない。脇に退けてから起動)'", ()): 1,
        ("hooks/raiya_hook.py", "run", "'状態DB 読めず category={}'", ("e.category",)): 1,
    }
    # 差し込みに使う裸の名前が、囲む関数の中でどこから来るか (代入の右辺・引数)。
    EXPECTED_NAME_ORIGINS = {
        ("hooks/claude_code.py", "_cmd_stop", "TRUNCATE_LIMIT"): (),
        ("hooks/claude_code.py", "_main_impl", "sub"): (("Assign", "argv[0] if argv and argv[0] in SUBCOMMANDS else None"),),
        ("hooks/core.py", "_run_consolidation", "line"): (
            ("Assign", "'session={} consolidate window={} sessions={} proposals={} 圓成實={} 依他起={} 遍計所執={} reject={} supersede={}'.format(log_sid, len(result['window']), result.get('window_sessions', 0), len(result['proposals']), counts.get('圓成實', 0), counts.get('依他起', 0), counts.get('遍計所執', 0), counts.get('reject', 0), supersedes)"),
            ("Aug", "' 取り下げ照合={}'.format(counts['取り下げ照合'])"),
            ("Aug", "' 双子照合={}'.format(counts['双子照合'])"),
            ("Aug", "' 記録のみ={}'.format(recorded_only)"),
            ("Aug", "' skipped={}'.format(result['skipped'])"),
        ),
        ("hooks/core.py", "_run_consolidation", "log_sid"): (("Assign", "_safe_session_id(session_id)"),),
        ("hooks/raiya_hook.py", "_do_compact", "session_id"): (("Assign", "_log_session(args['session_id'])"),),
        ("hooks/raiya_hook.py", "_do_observe", "session_id"): (("Assign", "_log_session(args['session_id'])"),),
        ("hooks/raiya_hook.py", "_do_record", "TRUNCATE_LIMIT"): (),
        ("hooks/raiya_hook.py", "_do_record", "session_id"): (("Assign", "_log_session(args['session_id'])"),),
        ("hooks/raiya_hook.py", "_log_refusal", "field"): (("Assign", "refusal.field"), ("Assign", "field[:_LOG_NAME_MAX]")),
        ("hooks/raiya_hook.py", "_log_refusal", "session"): (("Assign", "None"), ("Assign", "_log_session(payload.get('session_id'))")),
        ("hooks/raiya_hook.py", "run", "session_id"): (("Assign", "_log_session(args['session_id'])"),),
        ("hooks/raiya_hook.py", "run", "verb"): (("Assign", "argv[0] if argv else None"),),
    }

    @staticmethod
    def _log_calls():
        calls, names = Counter(), set()
        for rel in _py_files():
            if not rel.startswith("hooks/"):
                continue
            for node, scope in _walk_scoped(_tree(rel)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_log":
                    msg = node.args[1]
                    if (isinstance(msg, ast.Call) and isinstance(msg.func, ast.Attribute) and msg.func.attr == "format"
                            and not msg.keywords and not any(isinstance(a, ast.Starred) for a in msg.args)):
                        tmpl, args = ast.unparse(msg.func.value), tuple(ast.unparse(a) for a in msg.args)
                        names.update((rel, scope, a.id) for a in msg.args if isinstance(a, ast.Name))
                    else:
                        tmpl, args = ast.unparse(msg), ()
                        if isinstance(msg, ast.Name):
                            names.add((rel, scope, msg.id))
                    calls[(rel, scope, tmpl, args)] += 1
        return calls, names

    @staticmethod
    def _name_origins(rel, func, name):
        f = [x for x in _tree(rel).body if isinstance(x, ast.FunctionDef) and x.name == func][0]
        out = []
        if name in [a.arg for a in f.args.args]:
            out.append(("param", ""))
        for n in ast.walk(f):
            if isinstance(n, ast.Assign):
                for tg in n.targets:
                    if isinstance(tg, ast.Name) and tg.id == name:
                        out.append(("Assign", ast.unparse(n.value)))
                    elif not isinstance(tg, ast.Name) and any(isinstance(e, ast.Name) and e.id == name for e in ast.walk(tg)):
                        out.append(("Destructure", ast.unparse(n.value)))
            elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name) and n.target.id == name:
                out.append(("Aug", ast.unparse(n.value)))
            elif isinstance(n, (ast.For, ast.NamedExpr)) and any(isinstance(e, ast.Name) and e.id == name for e in ast.walk(n.target)):
                out.append((type(n).__name__, ""))
        return tuple(out)

    def test_log_calls_are_exactly_these_messages(self):
        calls, _ = self._log_calls()
        self.assertEqual(dict(calls), self.EXPECTED_CALLS)
        self.assertEqual(sum(calls.values()), 27)

    def test_log_is_never_aliased_or_passed_as_a_value(self):
        # `_log` の名前は、定義・import・呼び出しの関数位置にだけ出る (`f = _log` や `map(_log, ...)` で上の表を迂回できない)。
        other = []
        for rel in _py_files():
            tree = _tree(rel)
            parents = _parent_map(tree)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id == "_log":
                    p = parents[node]
                    if not (isinstance(p, ast.Call) and p.func is node):
                        other.append((rel, node.lineno))
                elif isinstance(node, ast.Attribute) and node.attr == "_log":
                    other.append((rel, node.lineno))
                elif isinstance(node, (ast.Import, ast.ImportFrom)) and any(
                        a.asname and a.name == "_log" for a in node.names):
                    other.append((rel, node.lineno))
        self.assertEqual(other, [])

    def test_bare_names_in_log_messages_come_from_the_bounded_sources(self):
        _, names = self._log_calls()
        origins = {(rel, func, name): self._name_origins(rel, func, name) for rel, func, name in names}
        self.assertEqual(origins, self.EXPECTED_NAME_ORIGINS)

    def test_exc_summary_returns_only_class_name_reason_and_lengths(self):
        rets = sorted(ast.unparse(n.value) for f in ast.walk(_tree("hooks/core.py"))
                      if isinstance(f, ast.FunctionDef) and f.name == "_exc_summary"
                      for n in ast.walk(f) if isinstance(n, ast.Return))
        self.assertEqual(rets, [
            "'BackendError: {} (detail_len={})'.format(e.reason, len(e.detail))",
            "'{} (msg_len={})'.format(type(e).__name__, len(str(e)))",
        ])


# --- 8a: 設定ファイルの path は env だけから決まり、YAML を読むのは config.py だけ -------------------
class TestConfigPathComesFromTheEnvironmentOnly(unittest.TestCase):
    @staticmethod
    def _resolve_def():
        return [n for n in _tree("config.py").body if isinstance(n, ast.FunctionDef) and n.name == "_resolve"][0]

    def test_resolve_reads_only_its_environ_argument_and_pure_path_functions(self):
        f = self._resolve_def()
        self.assertEqual([a.arg for a in f.args.args], ["environ"])
        calls = sorted({ast.unparse(n.func) for n in ast.walk(f) if isinstance(n, ast.Call)})
        # cwd に依る関数 (os.getcwd・abspath・realpath・relpath・環境の直読み) は無い。
        self.assertEqual(calls, ["environ.get", "os.path.expanduser", "os.path.isabs", "os.path.join"])
        keys = sorted(ast.unparse(n.args[0]) for n in ast.walk(f)
                      if isinstance(n, ast.Call) and ast.unparse(n.func) == "environ.get")
        self.assertEqual(keys, ["'XDG_CONFIG_HOME'", "CONFIG_ENV"])
        os_attrs = sorted({ast.unparse(n) for n in ast.walk(f) if isinstance(n, ast.Attribute) and ast.unparse(n).startswith("os.")
                           and not isinstance(getattr(n, "ctx", None), ast.Store)} - {"os.path"})
        self.assertEqual(os_attrs, ["os.path.expanduser", "os.path.isabs", "os.path.join"])

    def test_the_path_is_taken_from_resolve_of_os_environ_and_opened_in_one_place(self):
        get_calls = sorted(ast.unparse(n) for f in _tree("config.py").body if isinstance(f, ast.FunctionDef) and f.name == "get"
                           for n in ast.walk(f) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                           and n.func.id in ("_resolve", "load"))
        self.assertEqual(get_calls, ["_resolve(os.environ)",
                                     "load(path, optional=source == SRC_XDG, source=source)"])
        self.assertEqual(_call_census("load")[("config.py", "get", "")], 1)
        self.assertEqual(_call_census("_load"), {("config.py", "load", ""): 1})
        opens = [(scope, ast.unparse(n)) for node, scope in _walk_scoped(_tree("config.py"))
                 for n in [node] if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "open"]
        self.assertEqual(opens, [("_load", "open(path, 'rb')")])

    def test_yaml_is_imported_only_in_config_load_and_nothing_imports_dynamically(self):
        yaml_uses = []
        for rel in _py_files():
            for node, scope in _walk_scoped(_tree(rel)):
                if isinstance(node, (ast.Import, ast.ImportFrom)) and any(n.split(".")[0] == "yaml" for n in _import_names(node)):
                    yaml_uses.append((rel, scope, "import"))
                elif isinstance(node, ast.Name) and node.id in ("yaml", "importlib", "__import__"):
                    yaml_uses.append((rel, scope, "name:" + node.id))
        self.assertEqual(sorted(yaml_uses), [("config.py", "_load", "import"), ("config.py", "_load", "name:yaml")])

    def test_config_path_names_appear_as_string_constants_only_in_config_py(self):
        found = Counter()
        for rel in _py_files():
            tree = _tree(rel)
            docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                    and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
            for node, scope in _walk_scoped(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                    for key in ("config.yaml", "RAIYA_CONFIG", "XDG_CONFIG_HOME"):
                        if key in node.value:
                            found[(rel, scope, key)] += 1
        self.assertEqual(dict(found), {
            ("config.py", "", "RAIYA_CONFIG"): 1,
            ("config.py", "_resolve", "XDG_CONFIG_HOME"): 1,
            ("config.py", "_resolve", "config.yaml"): 1,
        })


# --- 10a: 公開面の今の値を固定する (9 動詞の引数・戻り値の最上位キー・sansho の値) -------------------
class TestPublicSurfaceIsPinned(unittest.TestCase):
    # 引数の名前・順序・既定値は `inspect.signature` の字面で、等号で固定する (足す任意の引数でも落ちる: 凍結の対象なので、
    # 足すなら人が表を更新する)。戻り値の最上位キーは、動詞の op が返す辞書のリテラルのキーを「今あるキーを全部含む」で固定する
    # (キーを足すのは非破壊なので許す。消す・改名は落ちる)。`imprint` と `propose` は list を返す: 型だけで、要素のキーは固定していない。
    SIGNATURES = {
        "recall": "(self, text, context=None, project=None, session_start=False, session_id=None)",
        "imprint": "(self, turns, proposals, project=None)",
        "record_turn": "(self, user_text, assistant_text, session_id=None, grounding_text=None, project=None, tool_refs=None, prior_assistant_text=None)",
        "consolidate": "(self, notes=None, debug=None)",
        "propose": "(self, turn, notes=None)",
        "introspect_material": "(self)",
        "record_introspection": "(self, report)",
        "audit": "(self)",
        "compact": "(self, window_ledger_ids, text, project=None, budget_chars=None)",
    }
    RETURN_KEYS = {
        "recall": {"seeds", "narrative", "index", "resume", "circles", "alaya_warning", "manas_warning"},
        "record_turn": {"ledger_id", "pending"},
        "introspect_material": {"manas_log", "germinated_history", "alaya_warning", "manas_warning"},
        "record_introspection": {"ego_weight"},
        "audit": {"life", "seed_count", "class_counts", "kind_counts", "project_counts", "superseded_count", "withdrawn_count",
                  "quarantine_retained", "quarantine_total", "ledger", "basis_counts", "log_check", "ledger_warning",
                  "history_total", "imprint_log_tail", "imprint_log_warning", "alaya_warning", "manas_warning"},
        "consolidate": {"window", "proposals", "decisions", "skipped", "window_sessions"},
        "compact": {"keep", "elided", "unknown_ids", "narrative", "turns", "seeds", "cut", "chars", "budget_chars",
                    "window_sessions", "ledger_warning", "alaya_warning"},
    }
    N_DICT_RETURNS = {"recall": 1, "record_turn": 1, "introspect_material": 1, "record_introspection": 1, "audit": 1,
                      "consolidate": 5}

    @staticmethod
    def _dict_literals_of(verb):
        """動詞とその入れ子の関数が `return {...}` で返す辞書のリテラルのキー集合 (compact だけは `result = {...}` の組み立て)。"""
        out = []
        for node, scope in _walk_scoped(_tree("engine.py")):
            if ".".join(scope.split(".")[:2]) != "MemoryEngine." + verb:
                continue
            if verb == "compact":
                if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ["result"] and isinstance(node.value, ast.Dict):
                    out.append(frozenset(k.value for k in node.value.keys if isinstance(k, ast.Constant)))
            elif isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
                out.append(frozenset(k.value for k in node.value.keys if isinstance(k, ast.Constant)))
        return out

    def test_the_nine_verbs_signatures_are_exactly_the_frozen_ones(self):
        import inspect
        from raiya.engine import MemoryEngine
        self.assertEqual({v: str(inspect.signature(getattr(MemoryEngine, v))) for v in self.SIGNATURES}, self.SIGNATURES)

    def test_the_verbs_return_dicts_with_at_least_the_frozen_top_level_keys(self):
        for verb, frozen in self.RETURN_KEYS.items():
            lits = self._dict_literals_of(verb)
            self.assertEqual(len(lits), self.N_DICT_RETURNS.get(verb, 1), verb)
            for keys in lits:
                self.assertLessEqual(frozen, keys, verb)

    def test_compact_result_keys_are_never_removed(self):
        # `result = {...}` のリテラルが凍結キーを全部持っても、後から `result.pop("chars")` などで消せば欠ける。
        removals = []
        for node, scope in _walk_scoped(_tree("engine.py")):
            if ".".join(scope.split(".")[:2]) != "MemoryEngine.compact":
                continue
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("pop", "popitem", "clear", "__delitem__")
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "result"):
                removals.append((scope, node.lineno, node.func.attr))
            elif isinstance(node, ast.Delete):
                for t in node.targets:
                    if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == "result":
                        removals.append((scope, node.lineno, "del"))
        self.assertEqual(removals, [])
        # `result` を作り直す形 (DictComp・別の dict への差し替え) を塞ぐ: compact の中の `result` への代入は 1 回だけ。
        assigns = [(scope, type(node).__name__) for node, scope in _walk_scoped(_tree("engine.py"))
                   if ".".join(scope.split(".")[:2]) == "MemoryEngine.compact"
                   and isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign))
                   and any(isinstance(x, ast.Name) and x.id == "result"
                           for x in (node.targets if isinstance(node, ast.Assign) else [node.target]))]
        self.assertEqual(assigns, [("MemoryEngine.compact._op", "Assign")])

    def test_imprint_returns_a_list_and_propose_returns_the_parsed_proposals(self):
        imprint_returns = [ast.unparse(n.value) for node, scope in _walk_scoped(_tree("engine.py"))
                           if ".".join(scope.split(".")[:2]) == "MemoryEngine.imprint"
                           for n in [node] if isinstance(n, ast.Return)]
        self.assertEqual(len(imprint_returns), 2)  # `_op` の list と `return self._locked(_op)`
        self.assertTrue(imprint_returns[0].startswith("[self.alaya.imprint(") and imprint_returns[0].endswith("]"))
        propose_returns = [ast.unparse(n.value) for node, scope in _walk_scoped(_tree("engine.py"))
                           if scope == "MemoryEngine.propose" for n in [node] if isinstance(n, ast.Return)]
        self.assertEqual(propose_returns, ["_parse_proposals(raw, notes=notes)"])

    def test_sansho_values_are_exactly_the_three(self):
        from raiya import sansho
        self.assertEqual(sansho.VALID_SANSHO, ("圓成實", "依他起", "遍計所執"))
        self.assertEqual(sorted(sansho.SANSHO_RANK), sorted(sansho.VALID_SANSHO))


# --- 9a: tests の `rmtree` の引数は、自分が `tempfile.mkdtemp` で作った dir から来る -----------------
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))


def _is_rmtree(f):
    return (isinstance(f, ast.Attribute) and f.attr == "rmtree") or (isinstance(f, ast.Name) and f.id == "rmtree")


def _rmtree_sites(tree):
    """`rmtree(X)` と `addCleanup(rmtree, X, ...)` の (呼び出しのノード, 引数 X, 囲む関数のノードの列, 囲む関数の名前) を返す。
    あわせて、`rmtree` の名前がその 2 つの位置の外に出る場所の行を返す。"""
    sites, stray = [], []
    parents = _parent_map(tree)

    def visit(node, fns, names):
        for ch in ast.iter_child_nodes(node):
            nf, nn = fns, names
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                nn = names + [ch.name]
                if not isinstance(ch, ast.ClassDef):
                    nf = fns + [ch]
            if isinstance(ch, ast.Call):
                f = ch.func
                if _is_rmtree(f):
                    kw = [k.value for k in ch.keywords if k.arg == "path"]
                    # 位置引数 → keyword の `path` の順。どちらも無い (`*args` など) 呼び出しは判定できないものとして落とす。
                    arg = ch.args[0] if ch.args and not isinstance(ch.args[0], ast.Starred) else (
                        kw[0] if kw else ast.Name(id="<no path argument>", ctx=ast.Load()))
                    sites.append((ch, arg, nf, ".".join(nn)))
                elif (isinstance(f, ast.Attribute) and f.attr == "addCleanup" and ch.args
                      and _is_rmtree(ch.args[0])):
                    kw = [k.value for k in ch.keywords if k.arg == "path"]
                    # 第 2 位置引数 → keyword の `path`。どちらも無ければ判定できないものとして落とす。
                    arg = ch.args[1] if len(ch.args) > 1 and not isinstance(ch.args[1], ast.Starred) else (
                        kw[0] if kw else ast.Name(id="<no path argument>", ctx=ast.Load()))
                    sites.append((ch, arg, nf, ".".join(nn)))
            visit(ch, nf, nn)

    visit(tree, [], [])
    for node in ast.walk(tree):
        # `from shutil import rmtree as rm`・`from shutil import *` は名前を替えて迂回できる。
        # (`import shutil as sh` は属性名 `rmtree` が残るので、呼び出しの検出で拾える。)
        if isinstance(node, ast.ImportFrom) and node.module == "shutil" and any(
                a.name == "*" or (a.name == "rmtree" and a.asname) for a in node.names):
            stray.append(node.lineno)
        if _is_rmtree(node) and not (isinstance(node, ast.Name) and isinstance(parents.get(node), ast.Attribute)):
            p = parents.get(node)
            ok = isinstance(p, ast.Call) and (p.func is node or (
                isinstance(p.func, ast.Attribute) and p.func.attr == "addCleanup" and p.args and p.args[0] is node))
            if not ok and not (isinstance(node, ast.Attribute) and isinstance(p, ast.Attribute)):
                stray.append(node.lineno)
    return sites, stray


def _assigned_values(scope_node, key):
    out = []
    for node in ast.walk(scope_node):
        if isinstance(node, ast.Assign):
            out.extend(node.value for t in node.targets if ast.unparse(t) == key)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)) and ast.unparse(node.target) == key:
            # `d += '/..'` のように由来を書き換える。判定できないものに倒す (由来でない式を返す)。
            out.append(ast.Name(id="<augmented>", ctx=ast.Load()))
        elif isinstance(node, ast.With):
            out.extend(it.context_expr for it in node.items
                       if it.optional_vars is not None and ast.unparse(it.optional_vars) == key)
    return out


def _returns_of(tree, name):
    fs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name]
    return fs, [(f, n.value) for f in fs for n in ast.walk(f) if isinstance(n, ast.Return) and n.value is not None]


def _tmp_origin(e, tree, fns, depth=0):
    """e が「`tempfile.mkdtemp` で作った dir」から来る式か。判定の規則 (この規則で判定できない呼び出しは一覧に置く):
    mkdtemp の戻り値 / realpath・abspath・join の第 1 引数が由来 (join の第 2 引数以降は `..` を含まず `/` で始まらない文字列定数だけ) / 同じ関数 (`self.x` と `cls.x` は同じファイル) の
    全部の代入が由来 / 同じファイルの局所関数の戻り値が全部由来 / None。関数の引数は由来にしない。"""
    if depth > 6:
        return False
    if isinstance(e, ast.Constant) and e.value is None:
        return True
    if isinstance(e, ast.Call):
        fn = ast.unparse(e.func)
        if fn == "tempfile.mkdtemp":
            return True
        if fn in ("os.path.realpath", "os.path.abspath") and e.args:
            return _tmp_origin(e.args[0], tree, fns, depth + 1)
        if fn == "os.path.join" and e.args:
            # 第 2 引数以降は、`..` を含まず `/` で始まらない文字列の定数だけ (でなければ由来の外へ出うる)。
            tail_ok = all(isinstance(a, ast.Constant) and isinstance(a.value, str) and ".." not in a.value
                          and not a.value.startswith("/") for a in e.args[1:]) and not e.keywords
            return tail_ok and _tmp_origin(e.args[0], tree, fns, depth + 1)
        if isinstance(e.func, ast.Name):
            fs, rets = _returns_of(tree, e.func.id)
            if fs and rets:
                return all(_tmp_origin(v, tree, [f], depth + 1) for f, v in rets)
        return False
    if isinstance(e, ast.Name):
        for f in reversed(fns):
            vals = _assigned_values(f, e.id)
            if vals:
                return all(_tmp_origin(v, tree, fns, depth + 1) for v in vals)
            if e.id in [a.arg for a in f.args.args]:
                return False
        return False
    if isinstance(e, ast.Attribute):
        vals = _assigned_values(tree, ast.unparse(e))
        return bool(vals) and all(_tmp_origin(v, tree, fns, depth + 1) for v in vals)
    return False


def _undecidable_rmtree_sites(tree):
    sites, stray = _rmtree_sites(tree)
    bad = [(scope, ast.unparse(arg)) for _, arg, fns, scope in sites if not _tmp_origin(arg, tree, fns)]
    return len(sites), bad, stray


class TestRmtreeInTestsRemovesOnlyOwnTmpDirs(unittest.TestCase):
    # 不変条件 9: テストが消すのは自分が作った tmp だけ。tests/ の `rmtree` の引数が mkdtemp 由来であることを AST で確かめる。
    # 判定できない呼び出しは、行番号に依らない鍵 (ファイル, 囲む関数, 引数の字面) の一覧に出所を添えて置く。
    # 一覧そのものを等号で固定する: 項を足すと落ちる (足すなら出所を人が確かめる)。
    ALLOWLIST = {
        ("test_longmemeval_stage1.py", "TestContentRuleReachesSeeds._contents", "tmp"):
            "`engine, tmp, _, _ = lm._build_state(...)` の 2 番目。出所は scripts/longmemeval_stage1.py の `_build_state` が "
            "`tempfile.mkdtemp(prefix=\"raiya_lme_state_\")` で作る dir (tests の中だけでは辿れない)。",
    }

    @staticmethod
    def _scan():
        total, undecided, stray = 0, set(), []
        for root, _, files in os.walk(TESTS_DIR):
            for name in sorted(files):
                if not name.endswith(".py"):
                    continue
                path = os.path.join(root, name)
                with open(path, "r", encoding="utf-8") as f:
                    tree = ast.parse(f.read())
                n, bad, st = _undecidable_rmtree_sites(tree)
                total += n
                rel = os.path.relpath(path, TESTS_DIR)
                undecided.update((rel,) + b for b in bad)
                stray.extend((rel, ln) for ln in st)
        return total, undecided, stray

    def test_every_rmtree_argument_is_mkdtemp_derived_or_on_the_allowlist(self):
        total, undecided, stray = self._scan()
        self.assertGreater(total, 100, "rmtree の呼び出しが見つからない: 検出が空振りしている")
        self.assertEqual(stray, [])  # rmtree の名前が呼び出し位置の外 (別名・引数渡し) に出ない
        self.assertEqual(undecided, set(self.ALLOWLIST))

    def test_rmtree_lint_sees_keyword_and_aliased_calls(self):
        n, bad, stray = _undecidable_rmtree_sites(ast.parse("import shutil, os\nshutil.rmtree(path=os.getcwd())\n"))
        self.assertEqual((n, bad, stray), (1, [("", "os.getcwd()")], []))
        n, bad, stray = _undecidable_rmtree_sites(ast.parse("import shutil\nshutil.rmtree(ignore_errors=True)\n"))
        self.assertEqual((n, len(bad)), (1, 1))
        _, _, stray = _undecidable_rmtree_sites(ast.parse("from shutil import rmtree as rm\nimport os\nrm(os.getcwd())\n"))
        self.assertEqual(stray, [1])
        n, bad, stray = _undecidable_rmtree_sites(ast.parse("import shutil as sh, os\nsh.rmtree(os.getcwd())\n"))
        self.assertEqual((n, bad, stray), (1, [("", "os.getcwd()")], []))
        _, _, stray = _undecidable_rmtree_sites(ast.parse("from shutil import *\nrmtree(1)\n"))
        self.assertEqual(stray, [1])

    def test_rmtree_lint_sees_keyword_path_in_addCleanup(self):
        src = ("import shutil, os\nclass C:\n    def t(self):\n"
               "        self.addCleanup(shutil.rmtree, path=os.getcwd())\n"
               "        self.addCleanup(shutil.rmtree, ignore_errors=True)\n")
        n, bad, stray = _undecidable_rmtree_sites(ast.parse(src))
        self.assertEqual((n, sorted(bad), stray), (2, [("C.t", "<no path argument>"), ("C.t", "os.getcwd()")], []))

    def test_rmtree_lint_rejects_augmented_assignment_and_open_ended_join(self):
        head = "import shutil, os, tempfile\n"
        for body in ("def f():\n    d = tempfile.mkdtemp()\n    d += '/..'\n    shutil.rmtree(d)\n",
                     "def f():\n    d = tempfile.mkdtemp()\n    shutil.rmtree(os.path.join(d, '..'))\n",
                     "def f():\n    d = tempfile.mkdtemp()\n    shutil.rmtree(os.path.join(d, '/home'))\n",
                     "def f(x):\n    d = tempfile.mkdtemp()\n    shutil.rmtree(os.path.join(d, x))\n"):
            n, bad, _ = _undecidable_rmtree_sites(ast.parse(head + body))
            self.assertEqual((n, len(bad)), (1, 1), body)
        n, bad, _ = _undecidable_rmtree_sites(ast.parse(
            head + "def f():\n    d = tempfile.mkdtemp()\n    shutil.rmtree(os.path.join(d, 'state', 'sessions'))\n"))
        self.assertEqual((n, bad), (1, []))

    def test_the_lint_rejects_non_tmp_arguments_and_accepts_derived_ones(self):
        bad_src = ("import shutil, os\n"
                   "def f():\n    if False:\n        shutil.rmtree(os.getcwd())\n"
                   "class C:\n    def setUp(self):\n        self.d = os.getcwd()\n        self.addCleanup(shutil.rmtree, self.d)\n"
                   "def g(p):\n    shutil.rmtree(p)\n"
                   "def h():\n    alias = shutil.rmtree\n")
        n, bad, stray = _undecidable_rmtree_sites(ast.parse(bad_src))
        self.assertEqual((n, sorted(bad)), (3, [("C.setUp", "self.d"), ("f", "os.getcwd()"), ("g", "p")]))
        self.assertEqual(len(stray), 1)
        good_src = ("import shutil, os, tempfile\n"
                    "class C:\n    def setUp(self):\n        self.d = os.path.realpath(tempfile.mkdtemp())\n"
                    "        self.s = os.path.join(self.d, 'state')\n"
                    "        self.addCleanup(shutil.rmtree, self.s)\n        shutil.rmtree(self.d)\n")
        self.assertEqual(_undecidable_rmtree_sites(ast.parse(good_src)), (2, [], []))


# --- 4g・7b: 生を始める口と session_lives の書き手 -----------------------------------------------
class TestLifeBeginnersAreFixed(unittest.TestCase):
    def test_begin_new_life_is_called_only_where_a_life_may_begin(self):
        # hooks (claude_code・raiya_hook) は `begin_new_life` を直接呼ばない: 生を進める入口は engine の `begin_life_for_session` だけ。
        # 残る呼び手は、構築の `new_life=True` の経路 (CLI) と、`begin_life_for_session` の書く区間の中。
        self.assertEqual(_call_census("begin_new_life"), {
            ("alaya.py", "AlayaStore.begin_life_for_session", "self"): 1,
            ("engine.py", "MemoryEngine.__init__._begin", "self.alaya"): 1,
            ("engine.py", "MemoryEngine.begin_new_life._op", "self.alaya"): 1,
        })

    def test_begin_life_for_session_is_called_only_from_the_recall_hooks_and_its_verb(self):
        self.assertEqual(_call_census("begin_life_for_session"), {
            ("engine.py", "MemoryEngine.begin_life_for_session", "self.alaya"): 1,
            ("hooks/claude_code.py", "_cmd_recall", "engine"): 1,
            ("hooks/raiya_hook.py", "_do_recall", "engine"): 1,
        })

    def test_session_lives_buffer_is_written_only_by_begin_life_for_session(self):
        self.assertEqual(_writes_census(_is_attr("_session_lives_pending")), {
            ("alaya.py", "AlayaStore.__init__", "Store"): 1,
            ("alaya.py", "AlayaStore.begin_life_for_session", "Call:append"): 1,
            ("storage.py", "flush_alaya", "Store"): 1,
            ("storage.py", "load_alaya", "Store"): 1,
        })


def _own_nodes(func):
    """関数 func の本体のうち、入れ子の関数 (def。if の中など深さを問わない) の本体の外のノード (lambda の中は含める)。
    入れ子の def を作るときに評価される式 (デコレータ・既定引数・注釈) は、def の外のノードとして含める。"""
    out = []

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = child.args
                evaluated = list(child.decorator_list) + list(a.defaults) + [d for d in a.kw_defaults if d is not None]
                evaluated += [x.annotation for x in a.posonlyargs + a.args + a.kwonlyargs if x.annotation is not None]
                evaluated += [x.annotation for x in (a.vararg, a.kwarg) if x is not None and x.annotation is not None]
                if child.returns is not None:
                    evaluated.append(child.returns)
                for e in evaluated:
                    out.append(e)
                    visit(e)
                continue
            out.append(child)
            visit(child)

    for stmt in func.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visit(ast.Module(body=[stmt], type_ignores=[]))
        else:
            out.append(stmt)
            visit(stmt)
    return out


def _method(tree, cls, name):
    (c,) = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls]
    (f,) = [n for n in c.body if isinstance(n, ast.FunctionDef) and n.name == name]
    return f


def _pos(node):
    return (node.lineno, node.col_offset)


def _end(node):
    return (node.end_lineno, node.end_col_offset)


def _locked_calls(nodes):
    return sorted((n for n in nodes if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and n.func.attr == "_locked" and isinstance(n.func.value, ast.Name) and n.func.value.id == "self"),
                  key=_pos)


class TestConsolidateCarriesOnlyLocalsAcrossSections(unittest.TestCase):
    # E3 (形式検証 R5, 設計書 2026-11-30-formal-verification-e3-design.md §1.1 の前提 (i) (ii)): 交互の全数 (tests/test_consolidate_interleaving.py) が
    # 刻みを「区間の単位」にしてよいのは、区間の外で consolidate が self に触れず、op が self.life を読まないから。それを機械にする。
    # 限定: 迂回の書き方 (getattr(self, ...)・別名の束縛・他のオブジェクト経由) を尽くせない AST の固定。
    # 別名の束縛の一例: 区間の中 (`_read`) で `self.alaya` を局所のリストに入れ、区間の外でそのリストから使う形は検出しない。

    def test_consolidate_touches_self_only_inside_sections(self):
        func = _method(_tree("engine.py"), "MemoryEngine", "consolidate")
        nodes = _own_nodes(func)
        calls = _locked_calls(nodes)
        self.assertEqual(len(calls), 2, "consolidate の _locked の呼び出しが 2 つでない")
        first, second = calls
        refs = [n for n in nodes if isinstance(n, ast.Name) and n.id == "self"]
        between = [_pos(n) for n in refs if _end(first) <= _pos(n) < _pos(second)]
        self.assertEqual(between, [], "2 つの区間の間 (LLM の呼び出しの周り) で self を参照している")
        before = [_pos(n) for n in refs if _pos(n) < _pos(first)]
        self.assertEqual(before, [], "1 つめの区間より前で self を参照している")
        # 2 つめの区間の後に残る self は `self._backend.backup_error` の 2 回だけ (エンジンの属性で DB の状態ではない)。
        parents = _parent_map(func)
        after = [n for n in refs if _end(second) <= _pos(n)]
        self.assertEqual(len(after), 2)
        for n in after:
            a = parents[n]
            b = parents.get(a)
            self.assertTrue(isinstance(a, ast.Attribute) and a.attr == "_backend"
                            and isinstance(b, ast.Attribute) and b.attr == "backup_error", ast.unparse(parents[n]))
        # 区間に渡す関数 (入れ子の def) は `self._locked(<名前>, ...)` の第 1 引数としてだけ使われる (区間の外で呼ばれない)。
        # 入れ子の def は深さを問わず全部集める (if の中の def も)。ちょうど 2 つで、名前も `_read`・`_write`。
        defs = [n for n in ast.walk(func) if n is not func and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.assertEqual(sorted(n.name for n in defs), ["_read", "_write"])
        nested = {n.name for n in defs}
        loads = [n for n in nodes if isinstance(n, ast.Name) and n.id in nested]
        self.assertEqual(sorted(n.id for n in loads), ["_read", "_write"])
        for n in loads:
            call = parents[n]
            self.assertTrue(isinstance(call, ast.Call) and call.args and call.args[0] is n and call in calls,
                            n.id + " が区間の外で使われている")

    def test_no_op_reads_self_life(self):
        # 前提 (ii): op (区間の中の関数) はエンジンの属性 `self.life` を読まない。読むのは `begin_new_life` の `return self.life` だけ。
        # 代入は構築 (2) と、区間を終えた後の `_locked`・`_read_locked` の 1 回ずつ。
        loads, stores = [], Counter()
        for node, scope in _walk_scoped(_tree("engine.py")):
            if isinstance(node, ast.Attribute) and node.attr == "life" and isinstance(node.value, ast.Name) \
                    and node.value.id == "self":
                if isinstance(node.ctx, ast.Load):
                    loads.append(scope)
                else:
                    stores[scope] += 1
        self.assertEqual(loads, ["MemoryEngine.begin_new_life"])
        self.assertEqual(dict(stores), {"MemoryEngine.__init__": 2, "MemoryEngine._locked": 1,
                                        "MemoryEngine._read_locked": 1})


# --- 3d の残り: 区間の数と、区間の外のストアの参照 ----------------------------------------------
_SECTION_VERBS = ("_locked", "_read_locked")
_STORE_ATTRS = ("alaya", "manas", "ledger")
_SECTION_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_self_attr(node, names):
    return (isinstance(node, ast.Attribute) and node.attr in names
            and isinstance(node.value, ast.Name) and node.value.id == "self")


def _engine_methods(src, cls="MemoryEngine"):
    (c,) = [n for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and n.name == cls]
    return [n for n in c.body if isinstance(n, _SECTION_FUNCS)]


def _section_calls(func):
    return [n for n in ast.walk(func) if isinstance(n, ast.Call) and _is_self_attr(n.func, _SECTION_VERBS)]


def _op_arg(call):
    """区間に渡す op: 第 1 引数、無ければキーワード op。"""
    if call.args:
        return call.args[0]
    for k in call.keywords:
        if k.arg == "op":
            return k.value
    return None


def _within(node, inside, parents):
    """node が、inside の入れ子の関数・lambda の本体 (評価が区間の中で起きる所) の中にあるか。
    入れ子の def のデコレータ・既定引数・注釈、lambda の既定引数は、def・lambda を作る側で評価されるので外。"""
    prev, cur = node, parents.get(node)
    while cur is not None:
        if cur in inside:
            body = [cur.body] if isinstance(cur, ast.Lambda) else cur.body
            if any(prev is b for b in body):
                return True
        prev, cur = cur, parents.get(cur)
    return False


def _inside_scopes(func):
    """メソッド func の入れ子の関数・lambda のうち、区間の中でだけ走るもの (と、その親写し)。
    - 区間に渡す lambda (第 1 引数)。
    - 入れ子の def で、名前の Load が全部「区間の第 1 引数」であるもの (op)。
    - 入れ子の def で、名前の Load が 1 つ以上あり、全部が「内側の中での呼び出し」であるもの (補助。固定点まで繰り返す)。
    Load が 0 個の def は内側に数えない。"""
    parents = {}
    for n in ast.walk(func):
        for c in ast.iter_child_nodes(n):
            parents[c] = n
    calls = _section_calls(func)
    op_args = {id(_op_arg(c)) for c in calls if _op_arg(c) is not None}
    inside = {a for a in (_op_arg(c) for c in calls) if isinstance(a, ast.Lambda)}
    defs = [n for n in ast.walk(func) if n is not func and isinstance(n, _SECTION_FUNCS)]
    loads = {}
    for n in ast.walk(func):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            loads.setdefault(n.id, []).append(n)
    names = {d.name for d in defs}
    changed = True
    while changed:
        changed = False
        for name in names:
            group = [d for d in defs if d.name == name]
            if all(d in inside for d in group):
                continue
            ls = loads.get(name, [])
            as_op = bool(ls) and all(id(x) in op_args for x in ls)
            as_helper = bool(ls) and all(
                isinstance(parents.get(x), ast.Call) and parents[x].func is x and _within(parents[x], inside, parents)
                for x in ls)
            if as_op or as_helper:
                inside.update(group)
                changed = True
    return inside, parents


def _section_census_src(src, cls="MemoryEngine"):
    """(メソッド名, 動詞) -> `self.<動詞>(` の呼び出しの数 (入れ子の関数の中は囲むメソッドに数える)。
    呼び出しでない `self.<動詞>` の参照 (値として持ち回る形) は (メソッド名, 動詞 + ":非呼び出し") に数える。"""
    out = Counter()
    for f in _engine_methods(src, cls):
        called = {id(c.func) for c in _section_calls(f)}
        for n in ast.walk(f):
            if _is_self_attr(n, _SECTION_VERBS):
                out[(f.name, n.attr + ("" if id(n) in called else ":非呼び出し"))] += 1
    return dict(out)


def _outside_store_refs_src(src, cls="MemoryEngine"):
    """(メソッド名, 属性) -> 区間の中 (op・内側の補助の本体) の外にある `self.alaya`・`self.manas`・`self.ledger` の数。"""
    out = Counter()
    for f in _engine_methods(src, cls):
        inside, parents = _inside_scopes(f)
        for n in ast.walk(f):
            if _is_self_attr(n, _STORE_ATTRS) and not _within(n, inside, parents):
                out[(f.name, n.attr)] += 1
    return dict(out)


def _helper_call_problems_src(src, helpers, cls="MemoryEngine"):
    """`self.<補助>` の参照のうち、呼び出しでないもの・区間の中の外にある呼び出しを (メソッド名, 補助, 種類) で返す。"""
    out = []
    for f in _engine_methods(src, cls):
        inside, parents = _inside_scopes(f)
        for n in ast.walk(f):
            if _is_self_attr(n, helpers):
                p = parents.get(n)
                if not (isinstance(p, ast.Call) and p.func is n):
                    out.append((f.name, n.attr, "非呼び出し"))
                elif not _within(p, inside, parents):
                    out.append((f.name, n.attr, "区間の外"))
    return sorted(out)


def _self_method_refs_src(src, cls="MemoryEngine"):
    """(呼び手のメソッド名, 呼ばれ手, "呼び出し"|"非呼び出し") -> `self.<cls のメソッド名>` の参照の数 (入れ子の関数の中は囲むメソッドに数える)。"""
    methods = _engine_methods(src, cls)
    names = {m.name for m in methods}
    out = Counter()
    for f in methods:
        parents = {}
        for n in ast.walk(f):
            for c in ast.iter_child_nodes(n):
                parents[c] = n
        for n in ast.walk(f):
            if _is_self_attr(n, names):
                p = parents.get(n)
                out[(f.name, n.attr, "呼び出し" if isinstance(p, ast.Call) and p.func is n else "非呼び出し")] += 1
    return dict(out)


def _self_attr_writes_src(src, cls="MemoryEngine"):
    """(メソッド名, 形) -> `self.<属性>` を書く式の数。形は 属性 (代入・`+=`・`del`・for/with の対象)・属性[] (添字への代入・del)・
    属性.<変更の method>() (_MUTATORS。3 つのストアの属性は除く)・"setattr()" (setattr/delattr の第 1 引数が self)。"""
    out = Counter()
    for f in _engine_methods(src, cls):
        parents = {}
        for n in ast.walk(f):
            for c in ast.iter_child_nodes(n):
                parents[c] = n
        for n in ast.walk(f):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self":
                p = parents.get(n)
                if isinstance(n.ctx, (ast.Store, ast.Del)):
                    out[(f.name, n.attr)] += 1
                elif isinstance(p, ast.Subscript) and p.value is n and isinstance(p.ctx, (ast.Store, ast.Del)):
                    out[(f.name, n.attr + "[]")] += 1
                elif (n.attr not in _STORE_ATTRS and isinstance(p, ast.Attribute) and p.value is n and p.attr in _MUTATORS
                      and isinstance(parents.get(p), ast.Call) and parents[p].func is p):
                    # 3 つのストアの変更の method (`self.ledger.append(` など) は、ストアの書き手の固定 (TestLedgerWritersAreFixed ほか) の仕事。
                    out[(f.name, n.attr + "." + p.attr + "()")] += 1
            elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("setattr", "delattr")
                  and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id == "self"):
                out[(f.name, "setattr()")] += 1
    return dict(out)


def _engine_src():
    with open(os.path.join(RAIYA, "engine.py"), "r", encoding="utf-8") as f:
        return f.read()


class TestSectionsAndStoreReferencesAreFixed(unittest.TestCase):
    # E1 §3 の 10 (3d の残り): 区間 (`_locked`・`_read_locked`) の数と、区間の外でのストアの参照を engine.py で固定する。
    # 新しい動詞・新しい区間・区間の外の参照が足されたら落ちる。人が読んで「なぜ許されるか」を確かめてから表に足す
    # (6d の EXPECTED_CALLS と同じ流儀)。
    # 限定 (固定の外): getattr(self, ...)・別名の束縛 (`s = self; s.alaya`)・他のオブジェクト経由 (`other.alaya`)・engine.py の外
    # (cli.py:138 `engine.alaya.list_seeds()` と inspect_cli.py:294 `engine.alaya.imprint_log_warning` は不変条件 3 に書かれた表示用の既知の例外)。
    # 区間の中で局所に入れたストアの部分 (`seeds = self.alaya.list_seeds()` の戻り) を区間の外で使う形も見ない。
    # op の判定は名前で行う (同じ名前の入れ子の def が 1 メソッドに 2 つ以上あれば、まとめて 1 つの名前として扱う)。
    # 加えて固定する (中 1・2・あわせて): `self.<メソッド>` の参照 (動詞から別の動詞を呼ぶ形を許さない)、`self.<属性>` への書き
    # (区間の値を self の属性に退避しない)、`section`・`lock`・`_locked`・`_read_locked` の呼び手 (全ファイル)。
    # 属性の書きの限定: `vars(self)`・別名経由の書きは見ない (`self.__dict__['k'] = …` の添字の書きは `__dict__[]` として数える)。
    # op の中で作った閉包・生成式を返して外で評価する形も見ない。
    # 型・クラス・ストアの物・モジュールを経由する迂回も固定の外: `MemoryEngine.<動詞>(self)`・`type(self).<動詞>(self)` で動詞を呼ぶ形、
    # engine.py のモジュール関数が engine を受けて動詞を呼ぶ形、クラス属性への代入 (`type(self)._c = …`)、ストアの物への退避
    # (`self.alaya._stash = …`)、モジュールの大域の状態への退避 (`_STASH['s'] = …`)。

    # (メソッド, 動詞) -> 呼び出しの数。0 は載せない。
    EXPECTED_SECTIONS = {
        # 構築: new_life=True なら書く区間 `_begin`、False なら読む区間 `_current` (どちらか一方だけが走る)。
        ("__init__", "_locked"): 1,
        ("__init__", "_read_locked"): 1,
        # 生を進める (hooks 専用)。1 つの書く区間。
        ("begin_new_life", "_locked"): 1,
        # 先に読む区間で照会、在れば終わり、無いときだけ書く区間 (#13。2 区間で、間の値は bool と ts だけ)。
        ("begin_life_for_session", "_read_locked"): 1,
        ("begin_life_for_session", "_locked"): 1,
        # 書く動詞は 1 区間ずつ (不変条件 3: flock → reload → op → 1 回の save)。
        ("recall", "_locked"): 1,
        ("imprint", "_locked"): 1,
        ("record_turn", "_locked"): 1,
        ("record_introspection", "_locked"): 1,
        ("withdraw_seed", "_locked"): 1,
        ("replace_seed", "_locked"): 1,
        ("restore_seed", "_locked"): 1,
        # 読む動詞 (save しない) は 1 区間ずつ。
        ("introspect_material", "_read_locked"): 1,
        ("project_for_session", "_read_locked"): 1,  # #27: session の project を読む (読むだけの区間 1 回)
        ("audit", "_read_locked"): 1,
        ("inspect_seeds", "_read_locked"): 1,
        ("injection_log", "_read_locked"): 1,
        ("imprint_log_rows", "_read_locked"): 1,
        ("seed_provenance", "_read_locked"): 1,
        ("explain_recall", "_read_locked"): 1,
        ("compact", "_read_locked"): 1,
        # consolidate だけが 2 つの書く区間 (`_read` → 区間の外の LLM → `_write`。区間の外は TestConsolidateCarriesOnlyLocalsAcrossSections)。
        ("consolidate", "_locked"): 2,
    }

    # (メソッド, 属性) -> 区間の中の外にある `self.<属性>` の数。
    EXPECTED_OUTSIDE_REFS = {
        # 構築: `with self._backend.lock():` の中の `self.alaya, self.manas, self.ledger = open_stores()` の代入 (区間 `_begin`/`_current` の前)。
        # `_snapshot_warnings` (入れ子の補助) は `_begin`・`_current` の中からだけ呼ばれるので、その本体の参照は内側。
        ("__init__", "alaya"): 1,
        ("__init__", "manas"): 1,
        ("__init__", "ledger"): 1,
        # 区間を終えた後の `self.life = self.alaya.current_life` (#14。区間ごとに life を読み直す)。書く区間・読む区間に 1 つずつ。
        ("_locked", "alaya"): 1,
        ("_read_locked", "alaya"): 1,
        # op の中からだけ呼ぶ補助 (withdraw_seed._op・replace_seed._op の中で呼ばれる。下の test)。
        # alaya 2 = `self.alaya.get_by_ids` (種子の有無の検査) と `self.alaya.current_life` (record の life)。ledger 1 = `self.ledger.rows_by_ids` (台帳の行の検査)。
        # 取り下げ済みの検査は関数 `is_withdrawn`、根拠の検査は関数 `withdrawal_basis_problem` で、ストアの参照ではない。
        ("_withdraw_checked", "alaya"): 2,
        ("_withdraw_checked", "ledger"): 1,
    }
    HELPERS = ("_withdraw_checked",)

    def test_section_calls_per_method_and_verb(self):
        self.assertEqual(_section_census_src(_engine_src()), self.EXPECTED_SECTIONS)

    def test_store_references_outside_sections_are_only_the_allowed_ones(self):
        self.assertEqual(_outside_store_refs_src(_engine_src()), self.EXPECTED_OUTSIDE_REFS)

    def test_the_helper_that_touches_stores_is_called_only_from_inside_ops(self):
        src = _engine_src()
        self.assertEqual(_helper_call_problems_src(src, self.HELPERS), [])
        # 補助は自分では区間を開かない。
        self.assertEqual([k for k in _section_census_src(src) if k[0] in self.HELPERS], [])
        # 区間の外でストアに触れるメソッドは、構築・2 つの区間の枠と補助だけ。
        outside = {m for m, _ in _outside_store_refs_src(src)}
        self.assertEqual(outside, {"__init__", "_locked", "_read_locked"} | set(self.HELPERS))
        # 補助の呼び手は、raiya の全ファイルで 2 つの op の中だけ。
        self.assertEqual(_call_census("_withdraw_checked"), {
            ("engine.py", "MemoryEngine.withdraw_seed._op", "self"): 1,
            ("engine.py", "MemoryEngine.replace_seed._op", "self"): 1,
        })

    # --- 検出器の自己確認 (小さな良い例と悪い例) ---
    GOOD = (
        "class MemoryEngine:\n"
        "    def __init__(self):\n"
        "        with self._backend.lock():\n"
        "            self.alaya = 1\n"
        "    def _locked(self, op):\n"
        "        with self._backend.section():\n"
        "            r = op()\n"
        "        self.life = self.alaya.current_life\n"
        "        return r\n"
        "    def verb(self):\n"
        "        def _op():\n"
        "            return self.alaya.x()\n"
        "        return self._locked(_op)\n"
        "    def helper(self):\n"
        "        return self.ledger.y()\n"
        "    def verb2(self):\n"
        "        def _op():\n"
        "            return self.helper()\n"
        "        return self._locked(_op)\n"
    )
    GOOD_SECTIONS = {("verb", "_locked"): 1, ("verb2", "_locked"): 1}
    GOOD_REFS = {("__init__", "alaya"): 1, ("_locked", "alaya"): 1, ("helper", "ledger"): 1}

    def _mutated(self, old, new):
        self.assertIn(old, self.GOOD)
        return self.GOOD.replace(old, new, 1)

    def test_detectors_pass_the_good_example(self):
        self.assertEqual(_section_census_src(self.GOOD), self.GOOD_SECTIONS)
        self.assertEqual(_outside_store_refs_src(self.GOOD), self.GOOD_REFS)
        self.assertEqual(_helper_call_problems_src(self.GOOD, ("helper",)), [])

    def test_section_census_sees_a_second_section_a_swapped_verb_a_new_method_and_a_bare_reference(self):
        # 区間を 2 つに割る (読む区間 → 区間の外の値 → 書く区間)。
        split = self._mutated("        return self._locked(_op)\n    def helper",
                              "        v = self._read_locked(_op)\n        return self._locked(lambda: v)\n    def helper")
        self.assertEqual(_section_census_src(split), {("verb", "_read_locked"): 1, ("verb", "_locked"): 1, ("verb2", "_locked"): 1})
        # 同じ動詞の 2 つめの区間。
        twice = self._mutated("        return self._locked(_op)\n    def helper",
                              "        self._locked(_op)\n        return self._locked(_op)\n    def helper")
        self.assertEqual(_section_census_src(twice)[("verb", "_locked")], 2)
        # `_read_locked` を `_locked` に替える (動詞の取り違え)。
        swapped = self._mutated("        return self._locked(_op)\n    def helper", "        return self._read_locked(_op)\n    def helper")
        self.assertEqual(_section_census_src(swapped), {("verb", "_read_locked"): 1, ("verb2", "_locked"): 1})
        # 新しいメソッドが区間を開く。
        newm = self.GOOD + "    def fresh(self):\n        return self._locked(lambda: 1)\n"
        self.assertEqual(_section_census_src(newm), {**self.GOOD_SECTIONS, ("fresh", "_locked"): 1})
        # 入れ子の関数の中で開く区間は、囲むメソッドに数える。
        nested = self.GOOD + "    def deep(self):\n        def inner():\n            return self._locked(lambda: 1)\n        return inner\n"
        self.assertEqual(_section_census_src(nested)[("deep", "_locked")], 1)
        # 値として持ち回る形 (呼び出しでない参照) は別の欄に出る。
        bare = self.GOOD + "    def alias(self):\n        f = self._locked\n        return f(lambda: 1)\n"
        self.assertEqual(_section_census_src(bare)[("alias", "_locked:非呼び出し")], 1)
        self.assertNotIn(("alias", "_locked"), _section_census_src(bare))

    def test_outside_refs_see_a_read_after_the_section_and_a_non_op_helper_called_outside(self):
        # 区間の後でストアを読む。
        after = self._mutated("        return self._locked(_op)\n    def helper",
                              "        r = self._locked(_op)\n        return self.alaya.z(r)\n    def helper")
        self.assertEqual(_outside_store_refs_src(after), {**self.GOOD_REFS, ("verb", "alaya"): 1})
        # op でない入れ子の def でストアを読み、区間の外で呼ぶ。
        peek = self.GOOD + ("    def peek(self):\n        def _p():\n            return self.manas.m()\n"
                            "        v = _p()\n        return self._locked(lambda: v)\n")
        self.assertEqual(_outside_store_refs_src(peek)[("peek", "manas")], 1)
        # 区間に渡さない lambda でストアを読む。
        lam = self.GOOD + "    def lam(self):\n        f = lambda: self.alaya.q()\n        return f()\n"
        self.assertEqual(_outside_store_refs_src(lam)[("lam", "alaya")], 1)
        # op の def を区間の外でも直接呼ぶ。
        direct = self._mutated("        return self._locked(_op)\n    def helper", "        _op()\n        return self._locked(_op)\n    def helper")
        self.assertEqual(_outside_store_refs_src(direct)[("verb", "alaya")], 1)
        # 既定引数・デコレータは def を作る側 (区間の外) で評価される。
        dflt = self._mutated("        def _op():\n            return self.alaya.x()\n",
                             "        def _op(a=self.alaya):\n            return a\n")
        self.assertEqual(_outside_store_refs_src(dflt)[("verb", "alaya")], 1)
        # 補助の def が内側の補助だけから呼ばれる鎖 (a は op から、b は a から) は内側、b を区間の外からも呼べば外。
        chain = ("    def chain(self):\n        def _b():\n            return self.manas.m()\n"
                 "        def _a():\n            return _b()\n        def _op():\n            return _a()\n"
                 "        return self._locked(_op)\n")
        self.assertNotIn(("chain", "manas"), _outside_store_refs_src(self.GOOD + chain))
        self.assertEqual(_outside_store_refs_src(self.GOOD + chain.replace("        return self._locked(_op)\n",
                                                                           "        _b()\n        return self._locked(_op)\n"))[("chain", "manas")], 1)
        # 補助の def が op の中で呼ばれず、値として (返す・渡す) 持ち出されれば、区間の外で走りうるので外。
        escape = self.GOOD + ("    def esc(self):\n        def _h():\n            return self.manas.m()\n"
                              "        def _op():\n            return _h\n        return self._locked(_op)\n")
        self.assertEqual(_outside_store_refs_src(escape)[("esc", "manas")], 1)
        # 区間に渡さない def が 1 度も呼ばれなければ、内側には数えない。
        unused = self.GOOD + "    def unused(self):\n        def _u():\n            return self.alaya.u()\n        return 1\n"
        self.assertEqual(_outside_store_refs_src(unused)[("unused", "alaya")], 1)
        # キーワード `op=` で渡す op は op。
        kw = self._mutated("        return self._locked(_op)\n    def helper", "        return self._locked(op=_op)\n    def helper")
        self.assertEqual(_outside_store_refs_src(kw), self.GOOD_REFS)
        # 区間に渡す lambda の中は内側。
        inlam = self.GOOD + "    def inlam(self):\n        return self._locked(lambda: self.alaya.w())\n"
        self.assertEqual(_outside_store_refs_src(inlam), self.GOOD_REFS)
        # (i) self でない受け手 (`other.alaya`) は数えない。
        other = self.GOOD + "    def o(self):\n        return other.alaya.q()\n"
        self.assertEqual(_outside_store_refs_src(other), self.GOOD_REFS)
        # (ii) async def のメソッドも数える (区間の外の参照・区間)。
        asy = self.GOOD + "    async def ar(self):\n        return self.alaya.z()\n"
        self.assertEqual(_outside_store_refs_src(asy)[("ar", "alaya")], 1)
        self.assertEqual(_section_census_src(self.GOOD + "    async def av(self):\n        return self._locked(lambda: 1)\n")[("av", "_locked")], 1)
        # (iii) 区間に渡す lambda の既定引数は lambda を作る側 (区間の外) で評価される。
        dl = self.GOOD + "    def dl(self):\n        return self._locked(lambda a=self.alaya.x(): a)\n"
        self.assertEqual(_outside_store_refs_src(dl)[("dl", "alaya")], 1)
        # (iv) op の中で補助の def を別の関数に渡すだけ (呼ばない) なら、区間の外で走りうるので外。
        fh = self.GOOD + ("    def fh(self):\n        def _h():\n            return self.manas.m()\n"
                          "        def _op():\n            return foo(_h)\n        return self._locked(_op)\n")
        self.assertEqual(_outside_store_refs_src(fh)[("fh", "manas")], 1)

    def test_helper_call_pin_sees_a_call_outside_an_op_and_a_bare_reference(self):
        # 補助を op の外から呼ぶ。
        outer = self.GOOD + "    def bad(self):\n        v = self.helper()\n        return self._locked(lambda: v)\n"
        self.assertEqual(_helper_call_problems_src(outer, ("helper",)), [("bad", "helper", "区間の外")])
        # op でない入れ子の def の中で呼び、その def を区間の外で呼ぶ。
        viadef = self.GOOD + ("    def bad(self):\n        def _h():\n            return self.helper()\n"
                              "        v = _h()\n        return self._locked(lambda: v)\n")
        self.assertEqual(_helper_call_problems_src(viadef, ("helper",)), [("bad", "helper", "区間の外")])
        # 値として持ち回る。
        bare = self.GOOD + "    def bad(self):\n        h = self.helper\n        return self._locked(lambda: h())\n"
        self.assertEqual(_helper_call_problems_src(bare, ("helper",)), [("bad", "helper", "非呼び出し")])
        # 補助が補助から呼ばれる (メソッドどうし) と区間の外。
        chain = self.GOOD + "    def helper2(self):\n        return self.helper()\n"
        self.assertEqual(_helper_call_problems_src(chain, ("helper",)), [("helper2", "helper", "区間の外")])
        # 区間に渡す lambda の中は良い。
        ok = self.GOOD + "    def ok(self):\n        return self._locked(lambda: self.helper())\n"
        self.assertEqual(_helper_call_problems_src(ok, ("helper",)), [])
        # 呼ばずに別の関数へ渡す (op の中でも) 形は非呼び出し。
        arg = self.GOOD + "    def arg(self):\n        return self._locked(lambda: foo(self.helper))\n"
        self.assertEqual(_helper_call_problems_src(arg, ("helper",)), [("arg", "helper", "非呼び出し")])

    # (呼び手, 呼ばれ手, 形) -> `self.<MemoryEngine のメソッド>` の参照の数。区間の行は EXPECTED_SECTIONS と同じ (全部呼び出し)。
    EXPECTED_SELF_METHOD_REFS = {
        **{(m, v, "呼び出し"): n for (m, v), n in EXPECTED_SECTIONS.items()},
        # 宣言・根拠の整形 (`_clean_declaration`・`_clean_basis`。state を読まない静的メソッド) と、取り下げの検査の補助。
        ("withdraw_seed", "_clean_declaration", "呼び出し"): 1,
        ("withdraw_seed", "_clean_basis", "呼び出し"): 1,
        ("withdraw_seed", "_withdraw_checked", "呼び出し"): 1,  # `_op` の中
        ("replace_seed", "_clean_declaration", "呼び出し"): 1,
        ("replace_seed", "_clean_basis", "呼び出し"): 2,  # ledger_ids と window_ledger_ids
        ("replace_seed", "_withdraw_checked", "呼び出し"): 1,  # `_op` の中
        ("restore_seed", "_clean_declaration", "呼び出し"): 1,
    }
    # (メソッド, 形) -> `self.<属性>` を書く式の数。
    EXPECTED_SELF_ATTR_WRITES = {
        # 構築: state_dir・_backend・3 つのストア (lock の中)・警告の一覧 (構築時と入れ子の補助 `_snapshot_warnings` の 2 回)・
        # life (new_life の 2 つの枝のどちらかで 1 回ずつ書く記述が 2 つ)。
        ("__init__", "state_dir"): 1,
        ("__init__", "_backend"): 1,
        ("__init__", "alaya"): 1,
        ("__init__", "manas"): 1,
        ("__init__", "ledger"): 1,
        ("__init__", "warnings"): 2,
        ("__init__", "life"): 2,
        # 区間を終えた後の life の読み直し (#14)。
        ("_locked", "life"): 1,
        ("_read_locked", "life"): 1,
    }

    def test_engine_methods_call_only_these_self_methods(self):
        refs = _self_method_refs_src(_engine_src())
        self.assertEqual(refs, self.EXPECTED_SELF_METHOD_REFS)
        # 動詞から動詞への呼び出し (区間の入れ子・区間の前の読み) は無い: 呼ばれ手は区間の 2 つと整形・検査の補助だけ。
        self.assertEqual({callee for _, callee, _ in refs},
                         {"_locked", "_read_locked", "_clean_declaration", "_clean_basis", "_withdraw_checked"})
        self.assertEqual({form for _, _, form in refs}, {"呼び出し"})

    def test_engine_self_attribute_stores_are_fixed(self):
        # life の書きは test_no_op_reads_self_life も別の角度で固定する (重なる)。ここは属性ぜんぶ。
        self.assertEqual(_self_attr_writes_src(_engine_src()), self.EXPECTED_SELF_ATTR_WRITES)

    def test_sections_are_opened_only_by_the_two_section_methods(self):
        # 区間を開く `backend.section` は `_locked`・`_read_locked` の 1 つずつだけ。`backend.lock` は構築と storage 自身の中だけ。
        # `_locked`・`_read_locked` の呼び手は (囲む関数つきで) EXPECTED_SECTIONS の動詞だけ: engine.py の中のモジュール関数・サブクラスや
        # 別のファイルが区間を開けば落ちる。(recall の 1 区間は TestRecallPathDoesNotReachTheLedgerOrSpawnProcesses も固定する。重ねている。)
        self.assertEqual(_call_census("section"), {
            ("engine.py", "MemoryEngine._locked", "self._backend"): 1,
            ("engine.py", "MemoryEngine._read_locked", "self._backend"): 1,
        })
        self.assertEqual(_call_census("lock"), {
            ("engine.py", "MemoryEngine.__init__", "self._backend"): 1,  # 構築時の open_stores
            ("storage.py", "SqliteBackend.commit_store", "self"): 1,
            ("storage.py", "SqliteBackend.reload_store", "self"): 1,
            ("storage.py", "SqliteBackend.section", "self"): 1,
            ("storage.py", "_open_standalone", "backend"): 1,
        })
        for verb in ("_locked", "_read_locked"):
            self.assertEqual(_call_census(verb), {("engine.py", "MemoryEngine." + m, "self"): n
                                                  for (m, v), n in self.EXPECTED_SECTIONS.items() if v == verb}, verb)

    def test_self_method_ref_and_attribute_write_detectors_on_small_examples(self):
        calls = {("verb", "_locked", "呼び出し"): 1, ("verb2", "_locked", "呼び出し"): 1, ("verb2", "helper", "呼び出し"): 1}
        self.assertEqual(_self_method_refs_src(self.GOOD), calls)
        self.assertEqual(_self_attr_writes_src(self.GOOD), {("__init__", "alaya"): 1, ("_locked", "life"): 1})
        # 区間の中から別の動詞を呼ぶ。
        nest = self._mutated("            return self.alaya.x()\n", "            return self.verb2()\n")
        self.assertEqual(_self_method_refs_src(nest)[("verb", "verb2", "呼び出し")], 1)
        # 区間の前に別の動詞で値を持つ。
        pre = self.GOOD + "    def restore(self):\n        pre = self.verb()\n        return self._locked(lambda: pre)\n"
        self.assertEqual(_self_method_refs_src(pre)[("restore", "verb", "呼び出し")], 1)
        # 呼び出しでない参照・async・入れ子の関数の中 (囲むメソッドに数える)。
        bare = self.GOOD + "    def b(self):\n        f = self.verb\n        return f\n"
        self.assertEqual(_self_method_refs_src(bare)[("b", "verb", "非呼び出し")], 1)
        argv = self.GOOD + "    def c(self):\n        return foo(self.verb)\n"
        self.assertEqual(_self_method_refs_src(argv)[("c", "verb", "非呼び出し")], 1)
        asy = self.GOOD + "    async def a(self):\n        return self.verb()\n"
        self.assertEqual(_self_method_refs_src(asy)[("a", "verb", "呼び出し")], 1)
        inner = self.GOOD + "    def n(self):\n        def i():\n            return self.verb()\n        return i\n"
        self.assertEqual(_self_method_refs_src(inner)[("n", "verb", "呼び出し")], 1)
        # self でない受け手は数えない。
        oth = self.GOOD + "    def o(self):\n        return other.verb()\n"
        self.assertEqual(_self_method_refs_src(oth), calls)
        # 属性への書き: 区間の中の退避・+=・添字・del・変更の method・setattr。読みと self でない受け手は数えない。
        def writes(body):
            return _self_attr_writes_src(self.GOOD + "    def w(self):\n" + body)
        base = {("__init__", "alaya"): 1, ("_locked", "life"): 1}
        self.assertEqual(writes("        self.c = self.alaya.x()\n"), {**base, ("w", "c"): 1})
        self.assertEqual(writes("        def _op():\n            self.c = self.alaya.x()\n        return self._locked(_op)\n"),
                         {**base, ("w", "c"): 1})
        self.assertEqual(writes("        self.n += 1\n"), {**base, ("w", "n"): 1})
        self.assertEqual(writes("        self.d['k'] = 1\n"), {**base, ("w", "d[]"): 1})
        self.assertEqual(writes("        del self.d['k']\n"), {**base, ("w", "d[]"): 1})
        self.assertEqual(writes("        return self.d['k']\n"), base)  # 添字の読みは書きに数えない
        self.assertEqual(writes("        del self.a\n"), {**base, ("w", "a"): 1})
        self.assertEqual(writes("        self.l.append(1)\n"), {**base, ("w", "l.append()"): 1})
        self.assertEqual(writes("        setattr(self, 'a', 1)\n"), {**base, ("w", "setattr()"): 1})
        self.assertEqual(writes("        self.ledger.append(1)\n"), base)  # ストアの変更の method は別の固定の仕事
        self.assertEqual(writes("        delattr(self, 'a')\n"), {**base, ("w", "setattr()"): 1})
        self.assertEqual(writes("        x = self.a\n        other.a = 1\n        other.l.append(1)\n        return self.l.count(1)\n"), base)
        # 書きでない形: 添字の中・setattr の別の受け手・呼ばずに持ち回る変更の method・属性の属性への変更。
        self.assertEqual(writes("        x[self.d] = 1\n        setattr(other, 'a', 1)\n        f = self.l.append\n        self.l.v.append(1)\n        foo(self.l.append)\n"), base)


# --- 3d の残り (V1〜V5): 区間から次の区間へ値が残る置き場が無いこと ------------------------------------
# E1 §3 の 10 (3d): 「複数の書き手が交互に走っても lost update が無い」は、どの区間も入口のロードから始まり、区間から次の区間へ
# 値が残る置き場が無いことに支えられる。engine の側 (区間の数・区間の外のストアの参照・self の属性への書き) は
# TestSectionsAndStoreReferencesAreFixed が固定済み。ここは残りの 5 つ。
#   V1 ストアの属性の集合 / V2 ローダの代入 (最上位・無条件・新しい物) / V3 flush が読む属性 ⊆ ローダが代入する属性 /
#   V4 モジュール・クラス・関数に付く状態の許可の一覧 / V5 `with_ledger` (op が台帳に触れる区間は台帳を読み込む)。
# 判定は「ソース文字列を受けて辞書や問題の一覧を返す純関数」で、実ファイルを見るテストと、小さな良い例・悪い例の自己確認を分ける。
def _raiya_src(rel):
    with open(os.path.join(RAIYA, rel), "r", encoding="utf-8") as f:
        return f.read()


def _top_level_class(tree, cls):
    (c,) = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls]
    return c


def _top_level_func(tree, name):
    (f,) = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    return f


def _full_scope(scope, name):
    return scope + "." + name if scope else name


# --- V1 ---
def _self_attr_writers_in_class_src(src, cls):
    """class cls の中で `self.<属性>` に代入される (Store・Del。`+=`・for/with の対象・組の代入・入れ子の関数の中を含む) 属性 -> それを代入するメソッドの名前 (整列)。"""
    out = {}
    for method in _top_level_class(ast.parse(src), cls).body:
        for n in ast.walk(method):
            if (isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del))
                    and isinstance(n.value, ast.Name) and n.value.id == "self"):
                out.setdefault(n.attr, set()).add(method.name)
    return {k: tuple(sorted(v)) for k, v in out.items()}


def _class_body_bindings_src(src, cls):
    """class cls の本体 (メソッドと docstring を除く) の文の字面の並び。クラス属性の入れ物 (`_cache = {}`) を足せば増える。"""
    out = []
    for st in _top_level_class(ast.parse(src), cls).body:
        if isinstance(st, _SECTION_FUNCS):
            continue
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) and isinstance(st.value.value, str):
            continue
        out.append(ast.unparse(st))
    return out


_STORE_VAR_NAMES = frozenset(("store", "alaya", "manas", "ledger"))


def _is_store_like(base):
    return ((isinstance(base, ast.Name) and base.id in _STORE_VAR_NAMES)
            or (isinstance(base, ast.Attribute) and base.attr in _STORE_VAR_NAMES))


def _foreign_store_attr_writes_src(src, store_attrs):
    """囲む関数 (クラス) -> base が `self` でない属性への代入 (Store・Del) のうちストアの物の字面の並び。
    ストアの物 = 属性名が store_attrs にある、または base が `store`/`alaya`/`manas`/`ledger` の名前か `<何か>.alaya` 等の属性。"""
    out = {}
    for node, scope in _walk_scoped(ast.parse(src)):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            base = node.value
            if isinstance(base, ast.Name) and base.id == "self":
                continue
            if node.attr in store_attrs or _is_store_like(base):
                out.setdefault(scope, []).append(ast.unparse(node))
    return {k: tuple(sorted(v)) for k, v in out.items()}


# --- V2・V3 ---
def _store_param(func):
    return func.args.args[1].arg


def _store_attr_nodes(func, store):
    return [n for n in ast.walk(func) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == store]


def _bare_store_names(func, store, attrs):
    """`store` が `store.<属性>` の base でない形で使われている Name (関数に渡す・別名に束縛する)。"""
    bases = {id(a.value) for a in attrs}
    return [n for n in ast.walk(func) if isinstance(n, ast.Name) and n.id == store and id(n) not in bases]


def _top_level_assigns(func, store):
    """属性 -> (本体の何番目の文か, その文, 対象のノード): 関数の本体の最上位の `store.<属性> = ...` のうち最初のもの。"""
    first = {}
    for i, st in enumerate(func.body):
        if isinstance(st, ast.Assign):
            for t in st.targets:
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == store:
                    first.setdefault(t.attr, (i, st, t))
    return first


def _loader_top_assigned_src(src, func_name):
    func = _top_level_func(ast.parse(src), func_name)
    return set(_top_level_assigns(func, _store_param(func)))


def _loader_problems_src(src, func_name, needed):
    """ローダ func_name の問題の一覧 (種類, 属性)。needed の各属性について:
    missing = 本体の最上位に `store.X = ...` が無い (if・for・try の中だけ・`.clear()`/`.update()` で使い回す形を含む) /
    early = 最初の最上位の代入より前の文 (その文の右辺を含む) に `store.X` の参照がある (代入より前の Load・早い条件つきの代入) /
    shared = 関数の中のすべての `store.X = ...` (深さを問わない。区間の後に残るのは最後の代入の値) の右辺が、ローダの局所・引数でも
    関数の呼び出しの名前でもない名前 (モジュールの共有物) を読む。
    ほかに bare_store = `store` が `store.<属性>` の base でない形で使われている / return = 本体に return がある
    (最上位の代入より前で抜ける道。`raise` は区間ごと中止なので見ない)。"""
    func = _top_level_func(ast.parse(src), func_name)
    store = _store_param(func)
    local_names = {a.arg for a in func.args.args} | {
        n.id for n in ast.walk(func) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    stmt_of = {}
    for i, st in enumerate(func.body):
        for n in ast.walk(st):
            stmt_of[id(n)] = i
    attrs = _store_attr_nodes(func, store)
    first = _top_level_assigns(func, store)
    problems = set()
    for n in _bare_store_names(func, store, attrs):
        problems.add(("bare_store", store))
    if any(isinstance(n, ast.Return) for n in ast.walk(func)):
        problems.add(("return", func_name))
    for attr in needed:
        if attr not in first:
            problems.add(("missing", attr))
            continue
        i, st, target = first[attr]
        if any(a.attr == attr and a is not target and stmt_of[id(a)] <= i for a in attrs):
            problems.add(("early", attr))
    for a in ast.walk(func):
        if not isinstance(a, (ast.Assign, ast.AnnAssign, ast.AugAssign)) or a.value is None:  # 値の無い注釈 (`store.x: int`) は代入でない
            continue
        called = {id(n.func) for n in ast.walk(a.value) if isinstance(n, ast.Call)}
        if any(isinstance(n, ast.Name) and id(n) not in called and n.id not in local_names for n in ast.walk(a.value)):
            for tgt in _flat_targets(a.targets if isinstance(a, ast.Assign) else [a.target]):
                if isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name) and tgt.value.id == store:
                    problems.add(("shared", tgt.attr))
    return sorted(problems)


def _flat_targets(targets):
    """代入の対象の並びを、組・リスト・`*x` を開いて平らにしたもの (`store.a, (store.b, x) = ...` の各要素)。"""
    out = []
    for tg in targets:
        if isinstance(tg, (ast.Tuple, ast.List)):
            out.extend(_flat_targets(tg.elts))
        elif isinstance(tg, ast.Starred):
            out.extend(_flat_targets([tg.value]))
        else:
            out.append(tg)
    return out


def _flush_reads_src(src, func_name):
    """(flush func_name が `store.<属性>` として読む (Load) 属性の集合, `store` が属性の base でない形で使われた数)。"""
    func = _top_level_func(ast.parse(src), func_name)
    store = _store_param(func)
    attrs = _store_attr_nodes(func, store)
    return {a.attr for a in attrs if isinstance(a.ctx, ast.Load)}, len(_bare_store_names(func, store, attrs))


def _method_attr_assign_rhs_src(src, cls, method, attrs):
    """class cls の method の中 (入れ子を含む) の `<何か>.<attrs の属性> = <右辺>` を {対象の字面: 右辺の字面} で。"""
    func = _method(ast.parse(src), cls, method)
    return {ast.unparse(t): ast.unparse(a.value) for a in ast.walk(func) if isinstance(a, ast.Assign)
            for t in a.targets if isinstance(t, ast.Attribute) and t.attr in attrs}


def _dict_literal_map_src(src, name):
    """モジュール直下の `name = {k: v, ...}` を {k の字面: v の字面} で返す。"""
    (d,) = [n.value for n in ast.parse(src).body if isinstance(n, ast.Assign)
            and isinstance(n.targets[0], ast.Name) and n.targets[0].id == name and isinstance(n.value, ast.Dict)]
    return {ast.unparse(k): ast.unparse(v) for k, v in zip(d.keys, d.values)}


_INIT_ONLY = ("__init__",)


class TestStoreAttributesAndLoadersAreFixed(unittest.TestCase):
    # E1 §3 の 10 (3d の残り V1〜V3): 3 つのストアが持つ属性と、その属性が区間の入口 (ローダ) で作り直されること、flush が読む物がそこから来ることを固定する。
    # 限定 (固定の外): `vars(self)`・`setattr`・`getattr`・`self.__dict__[...]` への書き・別名の束縛 (`s = store; s.x = …`)・他のオブジェクト経由は見ない。
    # base の名前が `self` なら、どのファイルのどの関数でも飛ばす (ストアのクラスの外の `def _f(self): self._zz = 1` は見ない)。
    # クラス本体の束縛はストア 3 クラスについて EXPECTED_CLASS_BODY が、全クラスについて TestClassBodiesAndClassListAreFixed が固定する。
    # `SqliteBackend` の属性は TestSqliteBackendAttributesAreFixed が固定する。モジュールの状態は V4 が別に固定する。
    # ローダの「新しい物」は、代入の右辺が読む名前 (局所・引数・関数の呼び出しの名前) だけで判定する: 局所の変数が共有物から作られていれば見ない。
    # ローダが `store.<属性>` を代入する以外の道 (`store.state.update(...)` で値を足す) は、最上位の代入が無いことで落ちる。
    CLASS_FILES = {"AlayaStore": "alaya.py", "ManasStore": "manas.py", "LedgerStore": "ledger.py"}
    LOADERS = {"AlayaStore": "load_alaya", "ManasStore": "load_manas", "LedgerStore": "load_ledger"}
    FLUSHERS = {"AlayaStore": "flush_alaya", "ManasStore": "flush_manas", "LedgerStore": "flush_ledger"}

    # V1: クラスの中で `self.<属性>` に代入される属性と、それを代入するメソッド。ほとんどは `__init__` だけ (= 既定の値を置く)。
    # LedgerStore の `warning`・`_row_warning`・`_rows_scanned` だけ `_read_rows` も代入する: 最初の行走査 (区間につき 1 度。`_rows_scanned` で守る) の
    # 結果を書く。次の区間のローダ (`load_ledger`) が 3 つとも最上位で置き直す (V2)。
    EXPECTED_ATTR_WRITERS = {
        "AlayaStore": {a: _INIT_ONLY for a in ("warning", "imprint_log_warning", "state", "_imprint_log_pending", "_quarantine_pending",
                                          "_session_lives_pending", "_backend", "_imprint_log_reader", "_session_began_reader", "_snap")},
        "ManasStore": {a: _INIT_ONLY for a in ("warning", "state", "_log_pending", "_introspections_pending", "_backend", "_snap")},
        "LedgerStore": {**{a: ("__init__", "_read_rows") for a in ("warning", "_row_warning", "_rows_scanned")},
                        **{a: _INIT_ONLY for a in ("_rejects_warning", "_pending_rows", "meta", "_backend", "_row_reader", "_snap")}},
    }
    EXPECTED_ATTRS = {cls: set(writers) for cls, writers in EXPECTED_ATTR_WRITERS.items()}
    # ローダが代入しない属性: 区間をまたいで残ってよい理由を 1 つずつ。
    # `_backend` = 結ばれた SqliteBackend への参照で、DB の中身を持たない (open_stores が 1 度だけ結ぶ。ストアの `_backend` は区間の外から commit する standalone の道の宛先)。
    # `_imprint_log_reader`・`_session_began_reader`・`_row_reader` = backend の束縛メソッド (`_read_imprint_log`・`session_began`・`_ledger_bodies`)。
    #   呼ばれるたびに区間の接続か新しい読む接続で DB を引き直し、自分では何も持たない (open_stores が 1 度だけ結ぶ)。
    WIRING = {
        "AlayaStore": {"_backend", "_imprint_log_reader", "_session_began_reader"},
        "ManasStore": {"_backend"},
        "LedgerStore": {"_backend", "_row_reader"},
    }
    # open_stores の束縛の右辺 (これ以外は束縛でなくなる)。
    EXPECTED_WIRING_RHS = {
        "store._backend": "self",
        "self.alaya._imprint_log_reader": "self._read_imprint_log",
        "self.alaya._session_began_reader": "self.session_began",
        "self.ledger._row_reader": "self._ledger_bodies",
    }
    # V1: ストアの物への self でない base からの代入。raiya/ の全ファイルで storage.py の中だけ。
    # (ファイル, 囲む関数) -> 字面。理由:
    #  - ローダ 3 つ: 区間の入口で全部を作り直す (V2)。`warning` は 2 回 (None で置いた後、読み飛ばしがあれば文言に置き換える。同じ入口の中)。
    #  - flush 3 つ: 書いたバッファ (`_quarantine_pending` など) を、同じトランザクションで INSERT した後に空にする。COMMIT が失敗すれば `_discard` が読み直す。
    #  - open_stores: 束縛 (WIRING)。
    #  - `_read_imprint_log`: 読めない行があったときの表示用の警告文を書く (種子にも state にも触れない。次の区間のローダが None に戻す)。
    EXPECTED_FOREIGN_WRITES = {
        ("storage.py", "load_alaya"): (
            "store._imprint_log_pending", "store._quarantine_pending", "store._session_lives_pending", "store._snap",
            "store.imprint_log_warning", "store.state", "store.warning", "store.warning"),
        ("storage.py", "load_manas"): (
            "store._introspections_pending", "store._log_pending", "store._snap", "store.state", "store.warning", "store.warning"),
        ("storage.py", "load_ledger"): (
            "store._pending_rows", "store._rejects_warning", "store._row_warning", "store._rows_scanned", "store._snap",
            "store.meta", "store.warning"),
        ("storage.py", "flush_alaya"): ("store._imprint_log_pending", "store._quarantine_pending", "store._session_lives_pending"),
        ("storage.py", "flush_manas"): ("store._introspections_pending", "store._log_pending"),
        ("storage.py", "flush_ledger"): ("store._pending_rows",),
        ("storage.py", "SqliteBackend.open_stores"): (
            "self.alaya._imprint_log_reader", "self.alaya._session_began_reader", "self.ledger._row_reader", "store._backend"),
        ("storage.py", "SqliteBackend._read_imprint_log"): ("self.alaya.imprint_log_warning",),
    }

    # クラス本体の束縛 (メソッド・docstring 以外)。どれも `staticmethod(<同名のモジュール関数>)` で、既定の state・meta・行の整形の純関数を
    # クラスから呼べるようにするだけ (入れ物ではない)。`class AlayaStore: _cache = {}` を足せば落ちる。
    EXPECTED_CLASS_BODY = {
        "AlayaStore": ["_default_state = staticmethod(_default_state)",
                       "_default_imprint_log_state = staticmethod(_default_imprint_log_state)"],
        "ManasStore": ["_default_state = staticmethod(_default_state)"],
        "LedgerStore": ["_normalize_row = staticmethod(_normalize_row)", "_default_meta = staticmethod(_default_meta)"],
    }

    @classmethod
    def _all_attrs(cls):
        return set().union(*cls.EXPECTED_ATTRS.values())

    def test_store_classes_assign_exactly_these_self_attributes_from_exactly_these_methods(self):
        for cls, rel in self.CLASS_FILES.items():
            self.assertEqual(_self_attr_writers_in_class_src(_raiya_src(rel), cls), self.EXPECTED_ATTR_WRITERS[cls], cls)
        # 束縛の許可は V1 の属性の部分集合。
        for cls, wiring in self.WIRING.items():
            self.assertLessEqual(wiring, self.EXPECTED_ATTRS[cls], cls)

    def test_store_class_bodies_bind_only_the_pure_function_wrappers(self):
        for cls, rel in self.CLASS_FILES.items():
            self.assertEqual(_class_body_bindings_src(_raiya_src(rel), cls), self.EXPECTED_CLASS_BODY[cls], cls)

    def test_class_body_detector_on_small_examples(self):
        src = ('class S:\n    "doc"\n    a = {}\n    b: list = []\n    def m(self):\n        pass\n'
               '    @property\n    def p(self):\n        return 1\n    if X:\n        c = 1\n    class In:\n        pass\n'
               'class T:\n    z = 1\nclass U:\n    ...\n    1\n')
        self.assertEqual(_class_body_bindings_src(src, "S"), ["a = {}", "b: list = []", "if X:\n    c = 1", "class In:\n    pass"])
        self.assertEqual(_class_body_bindings_src(src, "T"), ["z = 1"])
        self.assertEqual(_class_body_bindings_src(src, "U"), ["...", "1"])  # str でない定数の式は docstring でない

    def test_store_attributes_are_assigned_from_outside_only_in_storage_py(self):
        found = {}
        for rel in _py_files():
            for scope, targets in _foreign_store_attr_writes_src(_raiya_src(rel), self._all_attrs()).items():
                found[(rel, scope)] = targets
        self.assertEqual(found, self.EXPECTED_FOREIGN_WRITES)

    def test_wiring_attributes_are_bound_once_to_the_backend_and_its_bound_methods(self):
        rhs = _method_attr_assign_rhs_src(_raiya_src("storage.py"), "SqliteBackend", "open_stores",
                                          set().union(*self.WIRING.values()))
        self.assertEqual(rhs, self.EXPECTED_WIRING_RHS)

    def test_loader_and_flusher_tables_map_each_store_class_to_its_own_functions(self):
        src = _raiya_src("storage.py")
        self.assertEqual(_dict_literal_map_src(src, "_LOADERS"), self.LOADERS)
        self.assertEqual(_dict_literal_map_src(src, "_FLUSHERS"), self.FLUSHERS)

    def test_every_loader_assigns_every_non_wiring_attribute_at_top_level_before_any_use(self):
        src = _raiya_src("storage.py")
        for cls, loader in self.LOADERS.items():
            needed = self.EXPECTED_ATTRS[cls] - self.WIRING[cls]
            self.assertEqual(_loader_problems_src(src, loader, needed), [], loader)
            # ローダは必要な属性のほかを最上位で代入しない (足したいなら V1 の表と WIRING / 必要の分け方を見直す)。
            self.assertEqual(_loader_top_assigned_src(src, loader), needed, loader)

    def test_flushers_read_only_what_the_loader_assigns(self):
        src = _raiya_src("storage.py")
        for cls, flusher in self.FLUSHERS.items():
            reads, bare = _flush_reads_src(src, flusher)
            assigned = _loader_top_assigned_src(src, self.LOADERS[cls])
            self.assertEqual(reads - assigned, set(), flusher)
            self.assertEqual(bare, 0, flusher)
            self.assertIn("_snap", reads, flusher)  # 検出器が空を返していないことの足場

    # --- 検出器の自己確認 ---
    V1_SRC = (
        "class S:\n"
        "    def __init__(self):\n"
        "        self.a = 1\n"
        "        self.b, self.c = 1, 2\n"
        "    def m(self):\n"
        "        self.d += 1\n"
        "        del self.e\n"
        "        for self.f in x:\n"
        "            pass\n"
        "        y = self.g\n"
        "        other.h = 1\n"
        "        def inner():\n"
        "            self.i = 1\n"
        "    def n(self):\n"
        "        self.i = 2\n"
        "    x = 1\n"
        "    @property\n"
        "    def p(self):\n"
        "        return self.a\n"
        "class T:\n"
        "    def __init__(self):\n"
        "        self.z = 1\n"
    )

    def test_self_attribute_detector_on_small_examples(self):
        self.assertEqual(_self_attr_writers_in_class_src(self.V1_SRC, "S"), {
            "a": ("__init__",), "b": ("__init__",), "c": ("__init__",), "d": ("m",), "e": ("m",), "f": ("m",), "i": ("m", "n")})
        self.assertEqual(_self_attr_writers_in_class_src(self.V1_SRC, "T"), {"z": ("__init__",)})

    def test_foreign_write_detector_on_small_examples(self):
        src = ("class S:\n    def __init__(self):\n        self.state = 1\n"
               "def f(store, other, engine):\n"
               "    store.state = 1\n"          # 属性名が表にあり、base も store
               "    other.state = 1\n"          # 属性名が表にあるだけ
               "    engine.alaya._stash = 1\n"  # base が `<何か>.alaya` だけ
               "    store._x = 1\n"             # base が store だけ
               "    del other.state\n"          # del も代入
               "    other.free = 1\n"           # ストアの物でない
               "    other.state.append(1)\n"    # 代入でない (別の固定の仕事)
               "    y = store.state\n")         # 読み
        self.assertEqual(_foreign_store_attr_writes_src(src, {"state"}), {
            "f": ("engine.alaya._stash", "other.state", "other.state", "store._x", "store.state")})
        for name in ("store", "alaya", "manas", "ledger"):
            as_name = "def g(%s):\n    %s.zz = 1\n" % (name, name)
            self.assertEqual(_foreign_store_attr_writes_src(as_name, set()), {"g": (name + ".zz",)}, name)
            as_attr = "def g(e):\n    e.%s.zz = 1\n" % name
            self.assertEqual(_foreign_store_attr_writes_src(as_attr, set()), {"g": ("e." + name + ".zz",)}, name)
        self.assertEqual(_foreign_store_attr_writes_src("def g(e):\n    e.foo.zz = 1\n    foo.zz = 1\n", set()), {})

    LOADER_GOOD = (
        "_K = {'a': 1}\n"
        "def _dumps(x):\n    return x\n"
        "def load_x(conn, store, write=True):\n"
        "    rows = []\n"
        "    n = 0\n"
        "    for r in conn:\n"
        "        n += 1\n"
        "    store.state = {'rows': rows, 'n': n}\n"
        "    store.rej = None\n"
        "    store.warning = store.rej\n"
        "    if n:\n"
        "        store.warning = 'w'\n"
        "    store.buf = []\n"
        "    store._snap = {'write': write, 'meta': _dumps(n), 'all': {k: 1 for k in rows}}\n"
    )
    LOADER_NEEDED = {"state", "rej", "warning", "buf", "_snap"}

    def _loader_mutated(self, old, new):
        self.assertIn(old, self.LOADER_GOOD)
        return self.LOADER_GOOD.replace(old, new, 1)

    def test_loader_detector_passes_the_good_example(self):
        self.assertEqual(_loader_problems_src(self.LOADER_GOOD, "load_x", self.LOADER_NEEDED), [])
        self.assertEqual(_loader_top_assigned_src(self.LOADER_GOOD, "load_x"), self.LOADER_NEEDED)

    def test_loader_detector_sees_a_missing_nested_or_reused_assignment(self):
        def problems(src):
            return _loader_problems_src(src, "load_x", self.LOADER_NEEDED)
        # 代入が無い。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "")), [("missing", "buf")])
        # if の中だけ (最上位でない)。try・for・with も同じ最上位でない形。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    if n:\n        store.buf = []\n")),
                         [("missing", "buf")])
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    try:\n        store.buf = []\n    finally:\n        pass\n")),
                         [("missing", "buf")])
        # 前の区間の物を使い回す (`.clear()` + `.update()`)。
        reuse = self._loader_mutated("    store.state = {'rows': rows, 'n': n}\n",
                                     "    store.state.clear()\n    store.state.update({'rows': rows, 'n': n})\n")
        self.assertEqual(problems(reuse), [("missing", "state")])
        # 受け手が store でない最上位の代入・store の属性の属性への代入は、store の属性の代入に数えない。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    other.buf = []\n")), [("missing", "buf")])
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf = []\n    store.state.x = 1\n")), [])
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.state.buf = []\n")), [("missing", "buf")])
        # 最上位の代入が 2 つあれば、最初のものが入口 (その後の読みは良い)。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf = []\n    store.buf.append(1)\n    store.buf = []\n")), [])
        # 組の代入・`+=` は代入に数えない。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf, store.zz = [], 1\n")), [("missing", "buf")])
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf += [1]\n")), [("missing", "buf")])

    def test_loader_detector_sees_a_use_before_the_assignment(self):
        def problems(src):
            return _loader_problems_src(src, "load_x", self.LOADER_NEEDED)
        # 代入の前の文での読み。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf.append(1)\n    store.buf = []\n")),
                         [("early", "buf")])
        # 同じ文の右辺での読み (`store.buf = store.buf`)。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf = store.buf\n")), [("early", "buf")])
        # 代入の前の、条件つきの代入。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    if n:\n        store.buf = [1]\n    store.buf = []\n")),
                         [("early", "buf")])
        # 代入の後の読み・条件つきの再代入は良い (GOOD の `store.rej`・`store.warning`)。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf = []\n    store.buf.append(1)\n")), [])

    def test_loader_detector_sees_a_shared_value_in_a_later_assignment(self):
        # 区間の後に残るのは最後の代入の値: 最初の最上位の代入が良くても、後の (条件つきの) 代入の右辺が共有物なら落ちる。
        bad = self._loader_mutated("        store.warning = 'w'\n", "        store.warning = _K\n")
        self.assertEqual(_loader_problems_src(bad, "load_x", self.LOADER_NEEDED), [("shared", "warning")])
        bad2 = self._loader_mutated("        store.warning = 'w'\n", "        store.warning = _K or 'w'\n")
        self.assertEqual(_loader_problems_src(bad2, "load_x", self.LOADER_NEEDED), [("shared", "warning")])
        # needed に無い属性への代入でも、右辺が共有物なら落ちる。
        extra = self._loader_mutated("    store.buf = []\n", "    store.buf = []\n    store.zz = _K\n")
        self.assertEqual(_loader_problems_src(extra, "load_x", self.LOADER_NEEDED), [("shared", "zz")])
        # 代入の対象が store の属性でない (局所の代入) なら、共有物を読んでも数えない。
        local = self._loader_mutated("    store.buf = []\n", "    store.buf = []\n    tmp = _K\n")
        self.assertEqual(_loader_problems_src(local, "load_x", self.LOADER_NEEDED), [])
        # 別の名前の属性 (`other.zz = _K`)・store の属性の属性 (`store.state.x = _K`。限定: 区間をまたぐ入れ物の中身の書きは見ない) は数えない。
        for other in ("    other.zz = _K\n", "    store.state.x = _K\n", "    store.state['x'] = _K\n", "    store.zz: int\n"):
            ok = self._loader_mutated("    store.buf = []\n", "    store.buf = []\n" + other)
            self.assertEqual(_loader_problems_src(ok, "load_x", self.LOADER_NEEDED), [], other)
        # 代入の形: 組の対象 (入れ子を含む)・`*` つき・注釈つき・`+=`。いずれも store の属性の右辺が共有物なら落ちる。
        for form in ("    store.zz, n2 = _K, 1\n", "    n2, (store.zz, n3) = 1, (_K, 2)\n", "    n2, *store.zz = 1, _K\n",
                     "    [n2, store.zz] = [1, _K]\n", "    store.zz: list = _K\n", "    store.zz += _K\n", "    n2 = store.zz = _K\n"):
            bad = self._loader_mutated("    store.buf = []\n", "    store.buf = []\n" + form)
            self.assertEqual(_loader_problems_src(bad, "load_x", self.LOADER_NEEDED), [("shared", "zz")], form)

    def test_loader_detector_sees_shared_values_a_bare_store_and_an_early_exit(self):
        def problems(src):
            return _loader_problems_src(src, "load_x", self.LOADER_NEEDED)
        # 最上位の代入より前で抜ける道 (return)。raise は中止なので良い。
        self.assertEqual(problems(self._loader_mutated("    store.state = ", "    if not n:\n        return\n    store.state = ")),
                         [("return", "load_x")])
        self.assertEqual(problems(self._loader_mutated("    store.state = ", "    if not n:\n        raise ValueError(n)\n    store.state = ")), [])
        # 右辺がモジュールの共有物。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf = _K\n")), [("shared", "buf")])
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf = [_K]\n")), [("shared", "buf")])
        # `store` を関数に渡す・別名にする。
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf = []\n    helper(store)\n")),
                         [("bare_store", "store")])
        self.assertEqual(problems(self._loader_mutated("    store.buf = []\n", "    store.buf = []\n    s = store\n")),
                         [("bare_store", "store")])

    FLUSH_SRC = (
        "def flush_x(conn, store):\n"
        "    snap = store._snap\n"
        "    for e in store.pending:\n"
        "        conn.execute(e)\n"
        "    store.pending = []\n"
        "    store._tmp = 1\n"
        "    store.meta['n'] += 1\n"
        "    if snap:\n"
        "        x = store.state['a']\n"
    )

    def test_flush_read_detector_on_small_examples(self):
        self.assertEqual(_flush_reads_src(self.FLUSH_SRC, "flush_x"), ({"_snap", "pending", "meta", "state"}, 0))
        self.assertEqual(_flush_reads_src(self.FLUSH_SRC + "        helper(store)\n", "flush_x")[1], 1)
        self.assertEqual(_flush_reads_src(self.FLUSH_SRC + "        g = getattr(store, 'x')\n", "flush_x")[1], 1)

    def test_method_attribute_assignment_detector_on_small_examples(self):
        src = ("class C:\n"
               "    def m(self, x):\n"
               "        x.a = 1\n"
               "        self.b.a = f\n"
               "        self.c = 2\n"
               "        y = 3\n"
               "        self.d.a += 1\n"
               "        def inner():\n"
               "            x.a2 = 9\n"
               "        for z.a in q:\n"
               "            pass\n"
               "    def other(self, x):\n"
               "        x.a = 7\n")
        self.assertEqual(_method_attr_assign_rhs_src(src, "C", "m", {"a", "a2"}), {"x.a": "1", "self.b.a": "f", "x.a2": "9"})
        self.assertEqual(_method_attr_assign_rhs_src(src, "C", "other", {"a"}), {"x.a": "7"})

    def test_dict_literal_map_reads_class_to_function_pairs(self):
        src = "_L = {A: f, B: g}\n_M = {A: h}\nz = 1\n_L.x = 2\ndef w():\n    _L = {Z: z}\n"
        self.assertEqual(_dict_literal_map_src(src, "_L"), {"A": "f", "B": "g"})
        self.assertEqual(_dict_literal_map_src(src, "_M"), {"A": "h"})
        # 同じ名前の、辞書でない代入があっても辞書の代入を取る。
        self.assertEqual(_dict_literal_map_src("_L = None\n_L = {A: f}\n", "_L"), {"A": "f"})


# --- V4 ---
_CACHE_DECORATORS = frozenset(("lru_cache", "cache", "cached_property"))
_MUTABLE_DEFAULT_NODES = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)


def _is_mutable_default(node):
    if isinstance(node, _MUTABLE_DEFAULT_NODES):
        return True
    return isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id == "frozenset")


def _module_level_names(tree):
    """モジュール直下 (def・class・lambda の本体の外。if・try・for の中を含む) で代入される名前。import・def・class の名前は含めない。"""
    names = set()

    def visit(node):
        for c in ast.iter_child_nodes(node):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(c, ast.Name) and isinstance(c.ctx, ast.Store):
                names.add(c.id)
            visit(c)

    visit(tree)
    return names


def _direct_defs(node, prefix):
    """node の中にある def のうち、別の def の中でないもの (class の中の method を含む) を (def, 囲むクラス・関数の名前の連なり) で。"""
    for c in ast.iter_child_nodes(node):
        if isinstance(c, _SECTION_FUNCS):
            yield c, prefix
        elif isinstance(c, ast.ClassDef):
            yield from _direct_defs(c, _full_scope(prefix, c.name))
        else:
            yield from _direct_defs(c, prefix)


def _bound_in_function(fn):
    """def fn が自分の scope で束縛する名前 (引数・Store の Name)。ただし `global` で宣言した名前は除く。"""
    a = fn.args
    names = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
    names |= {x.arg for x in (a.vararg, a.kwarg) if x is not None}
    declared = set()
    for n in _own_nodes(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            names.add(n.id)
        elif isinstance(n, ast.Global):
            declared.update(n.names)
    return names - declared


def _root_name(expr):
    while isinstance(expr, (ast.Attribute, ast.Subscript)):
        expr = expr.value
    return expr.id if isinstance(expr, ast.Name) else None


# `_MUTATORS` (ファイル先頭) に無い、deque・set・OrderedDict の変更の method。
_EXTRA_MUTATORS = frozenset(("appendleft", "popleft", "extendleft", "rotate", "difference_update", "intersection_update",
                             "symmetric_difference_update", "move_to_end"))
# 第 1 引数の入れ物を変える関数 (名前か `<何か>.<名前>`)。`heapq.heappush(_H, x)`・`next(_ids)` (`_ids = itertools.count()`) など。
_MUTATING_FUNCS = frozenset(("heappush", "heappop", "heapify", "heapreplace", "heappushpop", "shuffle", "insort", "insort_left",
                             "insort_right", "setattr", "delattr", "next"))


def _container_write_detail(node, names):
    """node が names (モジュール直下の名前) を根とする入れ物への書きなら、その字面 (添字の書きは `<入れ物>[]`)。"""
    if (isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del))
            and _root_name(node.value) in names):
        return ast.unparse(node.value) + "[]"
    if (isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del))
            and _root_name(node.value) in names):
        return ast.unparse(node)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (_MUTATORS | _EXTRA_MUTATORS)
            and _root_name(node.func.value) in names):
        return ast.unparse(node.func)
    if isinstance(node, ast.Call) and node.args and _root_name(node.args[0]) in names:
        f = node.func
        if (f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None) in _MUTATING_FUNCS:
            return ast.unparse(f) + "(" + ast.unparse(node.args[0]) + ")"
    return None


def _module_level_lambdas(tree):
    """def の外 (モジュール直下・クラス本体) にある lambda (lambda の中の lambda は外側の本体として走る)。"""
    def visit(node):
        for c in ast.iter_child_nodes(node):
            if isinstance(c, _SECTION_FUNCS):
                continue
            if isinstance(c, ast.Lambda):
                yield c
                continue
            yield from visit(c)
    return list(visit(tree))


def _lambda_params(lam):
    a = lam.args
    names = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
    return names | {x.arg for x in (a.vararg, a.kwarg) if x is not None}


def _module_container_writes_src(rel, src):
    """(種類, rel, 関数, 字面) -> 数: 関数の中から、モジュール直下の名前の入れ物 (その関数・外側の関数の局所で隠されていないもの) を書く式 (modwrite)。
    def の外の lambda は関数名 `<lambda>`。"""
    tree = ast.parse(src)
    module_names = _module_level_names(tree)
    out = Counter()

    def scan(fn, prefix, inherited):
        scope = _full_scope(prefix, fn.name)
        local = inherited | _bound_in_function(fn)
        visible = module_names - local
        for n in _own_nodes(fn):
            detail = _container_write_detail(n, visible)
            if detail is not None:
                out[("modwrite", rel, scope, detail)] += 1
        for d, p in _direct_defs(fn, scope):
            scan(d, p, local)

    for d, p in _direct_defs(tree, ""):
        scan(d, p, set())
    for lam in _module_level_lambdas(tree):
        params = _lambda_params(lam)
        for n in ast.walk(lam.body):
            detail = _container_write_detail(n, module_names - params)
            if detail is not None:
                out[("modwrite", rel, "<lambda>", detail)] += 1
    return out


def _state_sites_src(rel, src):
    """(種類, rel, 囲む関数, 字面) -> 数。種類 = global・nonlocal (宣言)、cache (`lru_cache`・`cache`・`cached_property` の decorator)、
    mutdefault (可変の既定引数: list・dict・set のリテラルと内包表記・`frozenset()` 以外の呼び出し)、fnattr (ファイルの中の def の名前への属性の代入)、
    modwrite (関数の中からモジュール直下の名前の入れ物を書く式)。"""
    tree = ast.parse(src)
    def_names = {n.name for n in ast.walk(tree) if isinstance(n, _SECTION_FUNCS)}
    out = Counter()
    decorator_nodes = set()
    for node, scope in _walk_scoped(tree):
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            out[(type(node).__name__.lower(), rel, scope, ", ".join(node.names))] += 1
        elif isinstance(node, _SECTION_FUNCS):
            full = _full_scope(scope, node.name)
            for d in node.decorator_list:
                f = d.func if isinstance(d, ast.Call) else d
                name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
                if name in _CACHE_DECORATORS:
                    out[("cache", rel, full, ast.unparse(f))] += 1
                    decorator_nodes.add(id(f))
            for d in node.args.defaults + node.args.kw_defaults:
                if _is_mutable_default(d):
                    out[("mutdefault", rel, full, ast.unparse(d))] += 1
        elif isinstance(node, ast.Lambda):
            for d in node.args.defaults + node.args.kw_defaults:
                if _is_mutable_default(d):
                    out[("mutdefault", rel, scope, ast.unparse(d))] += 1
        elif (isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del))
              and isinstance(node.value, ast.Name) and node.value.id in def_names):
            out[("fnattr", rel, scope, ast.unparse(node))] += 1
    out.update(_module_container_writes_src(rel, src))
    out.update(_cache_reference_sites_src(rel, tree, decorator_nodes))
    return out


def _cache_reference_sites_src(rel, tree, decorator_nodes):
    """(cacheref, rel, 囲む関数, 字面) -> 数: `functools` の `lru_cache`・`cache`・`cached_property` を decorator の位置以外 (呼び出し・partial の引数・
    `from functools import <名前>` (別名・`*` を含む)・`import functools as <別名>`・別名の base の属性) で使う所。"""
    aliases = {"functools"}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            aliases.update(a.asname for a in n.names if a.name == "functools" and a.asname)
    out = Counter()
    for node, scope in _walk_scoped(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "functools":
            for a in node.names:
                if a.name in _CACHE_DECORATORS or a.name == "*":
                    out[("cacheref", rel, scope, ast.unparse(ast.ImportFrom(module="functools", names=[a], level=0)))] += 1
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "functools" and a.asname:
                    out[("cacheref", rel, scope, "import functools as " + a.asname)] += 1
        elif (isinstance(node, ast.Attribute) and node.attr in _CACHE_DECORATORS and isinstance(node.value, ast.Name)
              and node.value.id in aliases and id(node) not in decorator_nodes):
            out[("cacheref", rel, scope, ast.unparse(node))] += 1
    return out


# `from functools import ...` の名前・別名の束縛でなく、モジュール直下で可変の物に束縛される名前 (リスト・辞書・集合・内包表記・生成式・
# 下の不変の作り手以外の呼び出し・それらを含む `+`・`or`・条件式・組・既に可変とされた名前の別名) をファイルごとに数える。
_IMMUTABLE_CALLS = frozenset(("frozenset", "tuple", "len", "object", "re.compile", "re.escape", "markers.union"))


def _is_mutable_value(e, mutable_names):
    if isinstance(e, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp)):
        return True
    if isinstance(e, ast.Call):
        if (isinstance(e.func, ast.Attribute) and e.func.attr in ("join", "format") and isinstance(e.func.value, ast.Constant)
                and isinstance(e.func.value.value, str)):
            return False  # 文字列リテラルの `join`・`format` (`" / ".join(...)`) は str を返す (`"a b".split()` は list なので可変)
        return ast.unparse(e.func) not in _IMMUTABLE_CALLS
    if isinstance(e, ast.BinOp):
        return _is_mutable_value(e.left, mutable_names) or _is_mutable_value(e.right, mutable_names)
    if isinstance(e, ast.BoolOp):
        return any(_is_mutable_value(v, mutable_names) for v in e.values)
    if isinstance(e, ast.IfExp):
        return _is_mutable_value(e.body, mutable_names) or _is_mutable_value(e.orelse, mutable_names)
    if isinstance(e, ast.Tuple):
        return any(_is_mutable_value(v, mutable_names) for v in e.elts)
    if isinstance(e, ast.Name):
        return e.id in mutable_names
    return False


def _module_mutable_bindings_src(src):
    """モジュール直下 (def・class の本体の外。if・try・for の中を含む) で、可変の値に束縛される名前の並び (出現順)。"""
    found = []

    def visit(node):
        for c in ast.iter_child_nodes(node):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):  # lambda の本体は式だけで文を持たない
                continue
            if isinstance(c, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = c.targets if isinstance(c, ast.Assign) else [c.target]
                if _is_mutable_value(c.value, set(found)):  # 値の無い注釈 (`b: list`) は value が None で偽
                    for tg in targets:
                        found.extend(n.id for n in ast.walk(tg) if isinstance(n, ast.Name))
            visit(c)

    visit(ast.parse(src))
    return found


class TestNoStateAttachedToModulesClassesOrFunctions(unittest.TestCase):
    # E1 §3 の 10 (3d の残り V4): raiya/ の全ファイルで、区間のあいだ・呼び出しのあいだに値を持ち越しうる状態の付け方を数えて許可の表と等号にする。
    # 数えるもの: `global`・`nonlocal` の宣言 / cache の decorator (`lru_cache`・`cache`・`cached_property`) / 関数の中からモジュール直下の名前の入れ物を書く式
    # (添字・属性の代入と del、変更の method 呼び出し。関数・外側の関数の局所 (引数・代入) で隠された名前は除く) / 可変の既定引数 / 関数の属性への代入。
    # 限定 (固定の外): raiya/ の中だけ (標準ライブラリ・yaml の中の状態は見ない)。`vars()`・`globals()['_ZZ'] = …`・`setattr`・getattr・別名の束縛 (`d = _CACHE; d[k] = v`)・
    # 他のオブジェクト経由は見ない。import した名前 (`os.environ[...] = ...`・`storage._x = …`) はここでは数えない (`os.environ` の書きは TestEnvironWritesAreFixed、他のモジュールの属性への書きは TestImportedModuleAttributeWritesAreFixed で別に固定する)。クラス本体の入れ物を `self.<名前>[...]`・`Cls.<名前>[...]` で書く形も数えない。
    # ただしストア 3 クラス (AlayaStore・ManasStore・LedgerStore) のクラス本体の束縛は EXPECTED_CLASS_BODY が固定するので、入れ物を足せばそこで落ちる。
    # ほかのクラス (MemoryEngine を含む) のクラス本体の束縛は、TestClassBodiesAndClassListAreFixed が全クラスで固定する (候補 12 (b))。
    # モジュール直下の可変の束縛は、下の EXPECTED_MODULE_MUTABLES が全ファイルで固定する。
    # 追加で数える: `functools` の cache 系の名前を decorator 以外の位置で使う形 (呼び出し・partial・別名の import・`import *`・別名の base) と、
    #   def の外の lambda の中の書き (関数名 `<lambda>`)。変更の method は `_MUTATORS` に `appendleft` など deque・set・OrderedDict の物を足した物、
    #   第 1 引数の入れ物を変える関数 (`heappush`・`next` など。`_MUTATING_FUNCS`) も数える。
    # 受け手の側 (モジュール直下で可変の物に束縛される名前) は EXPECTED_MODULE_MUTABLES が全ファイルで固定する (書き方を問わない網)。
    # 限定 (追加): factory の閉包のセル (`def make(): c = []; def f(): c.append(1); return f`) は塞がない。呼び出しごとの局所の入れ物を入れ子の関数が書く形が
    #   raiya/ に十数行あり (alaya.py の `_span_remainders_fn` の `parse`・compact.py の `_render` の `_flush` など。2026-12-20 の数え直しで 13 行: `imprint` を段に分けて入れ子の `_note` などが消えた)、関数が呼び出しより長く生きるかは AST では分からない。モジュール直下の可変の束縛を許可表にしたので、
    #   閉包が呼び出しをまたいで持つ状態は factory がモジュール直下で呼ばれて束縛された名前 (`_f = make()` = 作り手の呼び出し) として表に出る。
    # 受け手の側の限定: `X = mod.TABLE` のような属性の別名・`X = TABLE[k]` のような添字の別名・他のオブジェクトの属性経由は見ない。
    #   モジュール直下の walrus (`(_X := [])`)・`for _X in ...`・`with ... as _X` での束縛も受け手の側では見ない (その名前への関数からの書きは modwrite が拾う)。
    # 数える形が足されたら落ちる。人が読んで「なぜ区間をまたいでよいか」を確かめてから表に足す。
    EXPECTED_SITES = {
        # `_word_pattern(key)`: 文字列 1 つを引数に取る純粋なモジュール関数で、コンパイル済みの正規表現を返す (DB・種子・台帳は引数にも戻り値にも入らない)。
        ("cache", "alaya.py", "_word_pattern", "functools.lru_cache"): 1,
        # 設定の 1 プロセス 1 回のメモ化 (config.get)。値は設定 (config.yaml の読み結果) だけで、キーは設定の経路。`_reset` が空にする (テスト用)。ストアの状態ではない。
        ("modwrite", "config.py", "get", "_memo.clear"): 1,
        ("modwrite", "config.py", "get", "_memo[]"): 1,
        ("modwrite", "config.py", "_reset", "_memo.clear"): 1,
        # fcntl が無い環境の警告を 1 プロセスに 1 度だけ出す真偽値 (`lock._warn_once`)。DB の状態でなく、ロックの意味も変えない。
        ("global", "lock.py", "_warn_once", "_warned"): 1,
        # `_cmd_stop` 1 回の呼び出しの中の、transcript を遅延して 1 度だけ読むための局所 (`_transcript`)。プロセスは 1 回の stop で終わり、エンジンの状態でない。
        ("nonlocal", "hooks/claude_code.py", "_cmd_stop._transcript", "transcript_lines"): 1,
    }

    def test_state_attachments_are_exactly_the_allowed_ones(self):
        found = Counter()
        for rel in _py_files():
            found.update(_state_sites_src(rel, _raiya_src(rel)))
        self.assertEqual(dict(found), self.EXPECTED_SITES)

    # 受け手の側の固定 (書き方を問わない網): raiya/ の全ファイルで、モジュール直下で可変の物に束縛される名前。ここに無い入れ物を足せば落ちる。
    # 書く側の検出 (上の modwrite) と二重の網。_memo だけが書かれる (上の modwrite の 3 件)。
    # modwrite が見るのは、同じモジュールの中の関数からの直の書きだけ。他のモジュール経由の書き (`from .x import _T; _T[k] = v`・`mod._T[k] = v`) は
    # TestImportedModuleAttributeWritesAreFixed が数える (2026-12-01 の手直し)。関数が返した表そのものへの呼び手の書き (例: `alaya._kind_limits` は 2026-12-02 (#19) から INDEX_KIND_LIMITS の複製を返す。それまでは偽の枝が定数そのものを返していた) は機械は見ない。表に載せたとき (2026-12-01) に人が grep で読むだけと確かめた。同じく見ない形が 2 つ: 他モジュールの関数の戻り値として渡る覚えた入れ物への書き (`config.get().values[k] = v`)・入れ物を引数で関数に渡して中で書く形 (`_put(_LOADERS, k, v)`) (TestImportedModuleAttributeWritesAreFixed の限定の欄)。
    # 不変の作り手として数えない呼び出し (_IMMUTABLE_CALLS): frozenset・tuple・len・object() (属性を持てない番兵)・re.compile・re.escape (str)・markers.union (tuple を返す)・文字列リテラルの `join`・`format` (`" / ".join(...)`。str)。
    EXPECTED_MODULE_MUTABLES = {
        # `__all__` (公開名の並び。import 時に読まれるだけ)。
        "__init__.py": ["__all__"],
        # 発芽の閾値・索引の上限・注入の許可クラス・全角の疑問符の翻字表 (`str.translate` の引数)。定数の表で、読む (`[...]`・`.get`・`dict(...)`) だけ。
        # `KINDS` は種類の表 (KindSpec の組。INDEX_KIND_LIMITS・INJECTION_INDEX_CLASSES_BY_KIND はここから導く)。並びは定義の順 (この表は順に敏感)。
        "alaya.py": ["GERMINATION_THRESHOLD_BY_CLASS", "KINDS", "INDEX_KIND_LIMITS", "INJECTION_INDEX_CLASSES_BY_KIND", "_FULLWIDTH_TABLE"],
        # `claude -p` の隔離の引数 (`cmd += [...] + LIST` で新しい list に連結するだけ)。
        "backend.py": ["CLAUDE_CLI_PROPOSE_ISOLATION"],
        # 設定のメモ (上の modwrite の 3 件が書く唯一の入れ物)。
        "config.py": ["_memo"],
        # debug.log の回転の上限 (`ROTATE_BYTES[level]` を読むだけ)。
        "debuglog.py": ["ROTATE_BYTES"],
        # compact の理由の文言の表 (読むだけ)。
        "engine.py": ["_COMPACT_REASONS"],
        # inspect の web フォームの定義とコマンドの表 (`.items()`・`[...]`・`in` で読むだけ)。
        "inspect_cli.py": ["_FORMS", "_COMMANDS"],
        # 印の語表 (`union` が読んで新しい tuple を返す)。
        "markers.py": ["MARKERS"],
        # MCP のツール定義 (一覧と検証で読むだけ)。
        "mcp_server.py": ["TOOLS"],
        # 三性の順位 (`[...]`・`.get`・`len` で読むだけ)。
        "sansho.py": ["SANSHO_RANK"],
        # ストアの型 -> ローダ・flush の表 (`[type(store)]` で読むだけ。V1〜V3 が内容を固定する)。
        # 区間の名 -> 書く権利の表 (読むだけ。tests/test_section_grants.py の TestGrantTable が内容を固定する)。
        "storage.py": ["SECTION_GRANTS", "_LOADERS", "_FLUSHERS"],
        # hook の動詞 -> 関数の表と、raiya-hook の動詞ごとの許す欄 (読むだけ)。
        "hooks/claude_code.py": ["SUBCOMMANDS"],
        "hooks/raiya_hook.py": ["ALLOWED_FIELDS"],
    }

    def test_module_level_mutable_bindings_are_exactly_the_allowed_ones(self):
        found = {}
        for rel in _py_files():
            names = _module_mutable_bindings_src(_raiya_src(rel))
            if names:
                found[rel] = names
        self.assertEqual(found, self.EXPECTED_MODULE_MUTABLES)

    # --- 検出器の自己確認 ---
    def _sites(self, src):
        return dict(_state_sites_src("m.py", src))

    def test_global_and_nonlocal_are_counted_with_their_function(self):
        src = ("def f():\n    global G, H\n    G = 1\n"
               "def g():\n    n = 0\n    def h():\n        nonlocal n\n        n = 1\n    return h\n")
        self.assertEqual(self._sites(src), {("global", "m.py", "f", "G, H"): 1, ("nonlocal", "m.py", "g.h", "n"): 1})

    def test_cache_decorators_are_seen_in_every_form_and_a_plain_decorator_is_not(self):
        src = ("import functools\n"
               "@functools.lru_cache(maxsize=1)\ndef a(x):\n    return x\n"
               "@functools.cache\ndef b(x):\n    return x\n"
               "@cache\ndef c(x):\n    return x\n"
               "@lru_cache(maxsize=2)\ndef d(x):\n    return x\n"
               "class K:\n"
               "    @functools.cached_property\n    def e(self):\n        return 1\n"
               "    @property\n    def p(self):\n        return 1\n"
               "    @staticmethod\n    def s():\n        return 1\n")
        self.assertEqual(self._sites(src), {
            ("cache", "m.py", "a", "functools.lru_cache"): 1,
            ("cache", "m.py", "b", "functools.cache"): 1,
            ("cache", "m.py", "c", "cache"): 1,
            ("cache", "m.py", "d", "lru_cache"): 1,
            ("cache", "m.py", "K.e", "functools.cached_property"): 1,
        })
        # decorator が名前・属性・呼び出しでない式 (lambda・添字) でも落ちない。
        self.assertEqual(self._sites("@(lambda f: f)\ndef a():\n    pass\n@registry['k']\ndef b():\n    pass\n"), {})
        # 区間の外の名前 (変数の名前 `cache`・属性 `self.cache`) は decorator でないので数えない。
        self.assertEqual(self._sites("def f(self):\n    cache = {}\n    self.cache = cache\n    return cache\n"), {})

    def test_mutable_defaults_are_seen_for_every_kind_and_immutable_ones_are_not(self):
        src = ("def a(x=[]):\n    pass\n"
               "def b(x={}):\n    pass\n"
               "def c(x={1}):\n    pass\n"
               "def d(x=[i for i in y]):\n    pass\n"
               "def e(x={i: 1 for i in y}):\n    pass\n"
               "def f(x={i for i in y}):\n    pass\n"
               "def g(x=dict()):\n    pass\n"
               "def h(*, x=list()):\n    pass\n"
               "def q(x=collections.deque()):\n    pass\n"
               "class K:\n    def m(self, x=[]):\n        pass\n"
               "u = lambda x=[]: x\n"
               "w = lambda *, x={}: x\n"
               "def ok(a=None, b=(), c=1, d='s', e=frozenset(), f=(1, 2)):\n    pass\n")
        self.assertEqual(self._sites(src), {
            ("mutdefault", "m.py", "a", "[]"): 1,
            ("mutdefault", "m.py", "b", "{}"): 1,
            ("mutdefault", "m.py", "c", "{1}"): 1,
            ("mutdefault", "m.py", "d", "[i for i in y]"): 1,
            ("mutdefault", "m.py", "e", "{i: 1 for i in y}"): 1,
            ("mutdefault", "m.py", "f", "{i for i in y}"): 1,
            ("mutdefault", "m.py", "g", "dict()"): 1,
            ("mutdefault", "m.py", "h", "list()"): 1,
            ("mutdefault", "m.py", "q", "collections.deque()"): 1,
            ("mutdefault", "m.py", "K.m", "[]"): 1,
            ("mutdefault", "m.py", "", "[]"): 1,
            ("mutdefault", "m.py", "", "{}"): 1,
        })

    def test_function_attribute_assignments_are_seen_and_other_objects_are_not(self):
        src = ("def f():\n    pass\n"
               "def g():\n    f.cache = {}\n    del f.old\n    obj.cache = 1\n    obj.inner.cache = 1\n    return f.cache\n")
        self.assertEqual(self._sites(src), {("fnattr", "m.py", "g", "f.cache"): 1, ("fnattr", "m.py", "g", "f.old"): 1})

    def test_module_container_writes_are_seen_in_every_form(self):
        src = ("_C = {}\n_L = []\n_O = None\n"
               "_C['top'] = 1\n"
               "def sub(k, v):\n    _C[k] = v\n"
               "def dele(k):\n    del _C[k]\n"
               "def mut(v):\n    _L.append(v)\n    _C.setdefault(1, 2)\n"
               "def attr():\n    _O.field = 1\n    del _O.other\n"
               "def deep(k):\n    _C[k].append(1)\n    _C.x[k] = 1\n"
               "def aug(k):\n    _C[k] += 1\n"
               "class K:\n    def m(self, v):\n        _L.extend(v)\n")
        self.assertEqual(self._sites(src), {
            ("modwrite", "m.py", "sub", "_C[]"): 1,
            ("modwrite", "m.py", "dele", "_C[]"): 1,
            ("modwrite", "m.py", "mut", "_L.append"): 1,
            ("modwrite", "m.py", "mut", "_C.setdefault"): 1,
            ("modwrite", "m.py", "attr", "_O.field"): 1,
            ("modwrite", "m.py", "attr", "_O.other"): 1,
            ("modwrite", "m.py", "deep", "_C[k].append"): 1,
            ("modwrite", "m.py", "deep", "_C.x[]"): 1,
            ("modwrite", "m.py", "aug", "_C[]"): 1,
            ("modwrite", "m.py", "K.m", "_L.extend"): 1,
        })

    def test_module_container_writes_ignore_reads_locals_imports_and_import_time_code(self):
        src = ("import os\n_C = {}\n_P = os.sep\n"
               "_C['import_time'] = 1\n"
               "def read(k):\n    return _C.get(k), _C[k], len(_C)\n"          # 読み (`get` は変更の method でない)
               "def local():\n    _C = {}\n    _C['x'] = 1\n"                  # 局所の代入で隠れる
               "def param(_C):\n    _C['x'] = 1\n"                             # 引数で隠れる
               "def outer():\n    _C = {}\n    def inner():\n        _C['x'] = 1\n    return inner\n"  # 外側の関数の局所で隠れる
               "def imported():\n    os.environ['X'] = '1'\n"                  # import した名前は数えない
               "def self_attr(self):\n    self.x = 1\n    self.d['k'] = 1\n"  # 受け手が self
               "def call_root(k):\n    make()[k] = 1\n    make().append(1)\n")  # 根が名前でない (呼び出し)
        self.assertEqual(self._sites(src), {})
        # `global` で宣言した名前は隠れない (global の数えと modwrite の両方に出る)。
        decl = "_C = {}\ndef f():\n    global _C\n    _C = {}\n    _C['x'] = 1\n"
        self.assertEqual(self._sites(decl), {("global", "m.py", "f", "_C"): 1, ("modwrite", "m.py", "f", "_C[]"): 1})
        # 引数の種類ごと (位置のみ・キーワードのみ・可変長) に隠れる。
        params = ("_C = {}\ndef a(_C, /):\n    _C[1] = 1\ndef b(*, _C):\n    _C[1] = 1\n"
                  "def c(*_C):\n    _C.append(1)\ndef d(**_C):\n    _C[1] = 1\n")
        self.assertEqual(self._sites(params), {})
        # def・async def・class・lambda の本体で代入された名前は、モジュール直下の名前でない。
        inner = ("def f():\n    _H = {}\nasync def af():\n    _A = {}\nclass K:\n    _K = {}\nu = lambda: (_W := {})\n"
                 "def g():\n    _H[1] = 1\n    _A[1] = 1\n    _K[1] = 1\n    _W[1] = 1\n")
        self.assertEqual(self._sites(inner), {})
        # if の下の def・入れ子の関数の中の書きは、隠されていなければ数える (入れ子の関数の名前は囲む関数からの連なり)。
        deep = ("_C = {}\nif X:\n    def a():\n        _C[1] = 1\n"
                "def outer():\n    def inner():\n        _C[1] = 1\n")
        self.assertEqual(self._sites(deep), {("modwrite", "m.py", "a", "_C[]"): 1, ("modwrite", "m.py", "outer.inner", "_C[]"): 1})
        # 入れ子の関数が自分で束縛した名前も隠れる。
        nested = ("_C = {}\ndef outer():\n    def inner():\n        _C = []\n        _C.append(1)\n    return inner\n")
        self.assertEqual(self._sites(nested), {})

    def test_module_state_is_seen_through_aliases_and_calls(self):
        # functools の cache 系を decorator 以外の位置で使う形。
        src = ("import functools\nimport functools as ft\nimport os as o\nfrom functools import partial\n"
               "from functools import lru_cache as memo, cache, cached_property\nfrom functools import *\nfrom other import cache as c3\n"
               "f = functools.lru_cache(maxsize=1)(f)\n"
               "g = functools.partial(functools.lru_cache, 1)\n"
               "h = ft.cached_property\n"
               "k = other.cache\nk2 = o.cache\nk3 = make().cache\n"
               "@functools.lru_cache(maxsize=2)\ndef d(x):\n    return x\n"
               "def inner():\n    from functools import cache as c2\n")
        self.assertEqual(self._sites(src), {
            ("cacheref", "m.py", "", "import functools as ft"): 1,
            ("cacheref", "m.py", "", "from functools import lru_cache as memo"): 1,
            ("cacheref", "m.py", "", "from functools import cache"): 1,
            ("cacheref", "m.py", "", "from functools import cached_property"): 1,
            ("cacheref", "m.py", "", "from functools import *"): 1,
            ("cacheref", "m.py", "", "functools.lru_cache"): 2,
            ("cacheref", "m.py", "", "ft.cached_property"): 1,
            ("cacheref", "m.py", "inner", "from functools import cache as c2"): 1,
            ("cache", "m.py", "d", "functools.lru_cache"): 1,
        })
        # 変更の method (deque・set・OrderedDict)。
        for m in ("appendleft", "popleft", "extendleft", "rotate", "difference_update", "intersection_update",
                  "symmetric_difference_update", "move_to_end"):
            src = "_D = X()\ndef f():\n    _D.%s(1)\n" % m
            self.assertEqual(self._sites(src), {("modwrite", "m.py", "f", "_D." + m): 1}, m)
        # 第 1 引数の入れ物を変える関数 (名前でも `<何か>.<名前>` でも)。
        for fn in ("heappush", "heappop", "heapify", "heapreplace", "heappushpop", "shuffle", "insort", "insort_left",
                   "insort_right", "setattr", "delattr", "next"):
            self.assertEqual(self._sites("_H = X()\ndef f():\n    %s(_H, 1)\n" % fn),
                             {("modwrite", "m.py", "f", "%s(_H)" % fn): 1}, fn)
            self.assertEqual(self._sites("_H = X()\ndef f():\n    q.%s(_H, 1)\n" % fn),
                             {("modwrite", "m.py", "f", "q.%s(_H)" % fn): 1}, fn)
        # 引数が局所・第 1 引数でない・変えない関数 (`len`) は数えない。
        self.assertEqual(self._sites("_H = X()\ndef f(h):\n    heappush(h, 1)\n    heappush(1, _H)\n    len(_H)\n    heappush()\n"), {})
        # def の外の lambda の中の書き (モジュール直下・クラス本体)。引数で隠れれば数えない。def の中の lambda は関数の分として 1 度だけ。
        src = ("_C = {}\nu = lambda: _C.clear()\nw = lambda _C: _C.clear()\nv = lambda *a, **kw: _C.update(kw)\n"
               "class K:\n    x = lambda self: _C.pop(1)\n"
               "def g():\n    return lambda: _C.clear()\n"
               "p1 = lambda _C, /, a: _C.clear()\np2 = lambda *, _C: _C.clear()\np3 = lambda *_C: _C.clear()\n"
               "p4 = lambda **_C: _C.clear()\n"
               "q = lambda: (lambda: _C.clear())\n")  # lambda の中の lambda の書きは外側の本体として 1 度だけ
        self.assertEqual(self._sites(src), {
            ("modwrite", "m.py", "<lambda>", "_C.clear"): 2,
            ("modwrite", "m.py", "<lambda>", "_C.update"): 1,
            ("modwrite", "m.py", "<lambda>", "_C.pop"): 1,
            ("modwrite", "m.py", "g", "_C.clear"): 1,
        })

    def test_module_level_mutable_bindings_detector_on_small_examples(self):
        def names(src):
            return _module_mutable_bindings_src(src)
        # 可変の値の形ごと。
        for value in ("[]", "{}", "{1}", "[i for i in y]", "{i: 1 for i in y}", "{i for i in y}", "(i for i in y)",
                      "itertools.count()", "collections.deque()", "Foo()", "[1] + X", "X + [1]", "A or []", "[] or A",
                      "{} if c else None", "None if c else {}", "(1, [])", "[1] + [2]"):
            self.assertEqual(names("_X = %s\n" % value), ["_X"], value)
        # 文字列リテラルでも `join`・`format` 以外の method (`split`) と、bytes の `join` は可変の値として数える。
        for value in ("'a b'.split()", "b' '.join(y)", "x.join(y)"):
            self.assertEqual(names("_X = %s\n" % value), ["_X"], value)
        # 不変の値・不変の作り手・文字列リテラルの `join`・`format`。
        for value in ("1", "'s'", "None", "(1, 2)", "frozenset([1])", "tuple([1])", "len(x)", "object()", "re.compile('a')",
                      "re.escape('a')", "markers.union('r')", "' / '.join(y)", "'{}'.format(y)", "'a' + 'b'", "X", "m.TABLE", "A or 1",
                      "1 if c else 2"):
            self.assertEqual(names("_X = %s\n" % value), [], value)
        # 可変の名前の別名 (先に束縛された名前だけ)。
        self.assertEqual(names("_C = {}\n_B = _C\n_A = _N\n"), ["_C", "_B"])
        # 束縛の形: 注釈つき・`+=`・組の代入。値の無い注釈は束縛でない。
        self.assertEqual(names("a: list = []\nb: list\nc = 1\nc += [1]\nd, (e, f) = [], {}\n"), ["a", "c", "d", "e", "f"])
        # 連鎖の代入 (`a = b = []`) は全部の対象を数える。
        self.assertEqual(names("a = b = []\n"), ["a", "b"])
        # 入れ子の位置: if・try・for・with の中は数え、def・class・lambda の中は数えない。
        src = ("if X:\n    a = []\ntry:\n    b = {}\nexcept E:\n    pass\nfor i in y:\n    c = []\nwith w:\n    d = []\n"
               "def f():\n    e = []\nclass K:\n    g = []\nh = lambda: [1]\nasync def af():\n    i = []\n")
        self.assertEqual(names(src), ["a", "b", "c", "d"])


# --- V5 ---
def _with_ledger_of(call):
    """区間の呼び出しの `with_ledger` の値: キーワード、無ければ第 2 位置引数、どちらも無ければ既定の False。定数の真偽値でなければ "?"。"""
    node = call.args[1] if len(call.args) >= 2 else None
    for k in call.keywords:
        if k.arg == "with_ledger":
            node = k.value
    if node is None:
        return False
    return node.value if isinstance(getattr(node, "value", None), bool) else "?"


def _nested_defs(owner):
    return [d for d in ast.walk(owner) if d is not owner and isinstance(d, _SECTION_FUNCS)]


_TOUCH_STEP_LIMIT = 10_000


def _op_touches_ledger(op, method, methods, limit=_TOUCH_STEP_LIMIT):
    """区間の op (lambda か、メソッドの中の入れ子の def の名前) が `self.ledger` に触れるか。
    op の本体 (入れ子の def の本体の外) の参照に加え、そこから名前で触れられる入れ子の def (固定点まで) と、`self.<メソッド>` で触れられる
    同じクラスのメソッドの本体も読む。op の外 (メソッドの本体の残り) は読まない。解けない op は "?"。
    辿る回数が limit を超えたら RuntimeError (互いに呼ぶ補助で `seen` の守りが外れたとき、止まらずに有限の時間で失敗させる)。"""
    if isinstance(op, ast.Lambda):
        work = [(op, method)]
    elif isinstance(op, ast.Name):
        work = [(d, method) for d in _nested_defs(method) if d.name == op.id]
        if not work:
            return "?"
    else:
        return "?"
    seen = set()
    steps = 0
    while work:
        fn, owner = work.pop()
        steps += 1
        if steps > limit:
            raise RuntimeError("op から辿る補助が %d 回を超えた" % limit)
        if id(fn) in seen:
            continue
        seen.add(id(fn))
        nodes = list(ast.walk(fn.body)) if isinstance(fn, ast.Lambda) else _own_nodes(fn)
        for n in nodes:
            if _is_self_attr(n, ("ledger",)):
                return True
            if isinstance(n, ast.Name):
                work.extend((d, owner) for d in _nested_defs(owner) if d.name == n.id)
            elif _is_self_attr(n, methods):
                work.append((methods[n.attr], methods[n.attr]))
    return False


def _section_rows_src(src, cls="MemoryEngine"):
    """(メソッド名, そのメソッドの何番目の区間か) -> (動詞, with_ledger の値, op が台帳に触れるか)。区間の呼び出しごと。"""
    methods = {m.name: m for m in _engine_methods(src, cls)}
    out = {}
    for name, f in methods.items():
        for i, call in enumerate(sorted(_section_calls(f), key=_pos)):
            out[(name, i)] = (call.func.attr, _with_ledger_of(call), _op_touches_ledger(_op_arg(call), f, methods))
    return out


def _grant_of(call):
    """区間の呼び出しの `grant` の値: キーワードが無ければ None (読む区間)。文字列の定数ならその文字列、それ以外 (変数・計算) は "?"。"""
    for k in call.keywords:
        if k.arg == "grant":
            if isinstance(k.value, ast.Constant) and isinstance(k.value.value, str):
                return k.value.value
            return "?"
    return None


def _section_grants_src(src, cls="MemoryEngine"):
    """(メソッド名, そのメソッドの何番目の区間か) -> 区間の `grant` (`_section_rows_src` と同じ鍵)。"""
    methods = {m.name: m for m in _engine_methods(src, cls)}
    out = {}
    for name, f in methods.items():
        for i, call in enumerate(sorted(_section_calls(f), key=_pos)):
            out[(name, i)] = _grant_of(call)
    return out


def _ledger_rule_violations(rows):
    """op が台帳に触れる (か解けない) のに with_ledger が True でない区間。"""
    return sorted(k for k, (_, with_ledger, touches) in rows.items() if touches is not False and with_ledger is not True)


class TestSectionsLoadTheLedgerWhenTheirOpTouchesIt(unittest.TestCase):
    # E1 §3 の 10 (3d の残り V5): `section(with_ledger=False)` は台帳ストアを読み込まない (recall が台帳に触れない予算のため)。
    # だから op が `self.ledger` に触れる区間は `with_ledger=True` でなければ、前の区間の `meta`・追記バッファが残ったまま読み書きする。
    # 区間の呼び出しごと (メソッド単位にしない) に (動詞, with_ledger, op が台帳に触れるか) を取り、表と等号。
    # 限定 (固定の外): op の中の `getattr(self, "ledger")`・op が `self.ledger` を別名に束縛して使う形・op が `self` を他の関数に渡して台帳に触れさせる形・engine.py の外のメソッドは見ない。
    # op の中で名前・`self.<メソッド>` で辿るのは、同じメソッドの入れ子の def と同じクラスのメソッドだけ。
    # 触れる区間 (True 側): record_turn (append・pending_count)・withdraw_seed (補助 `_withdraw_checked` が rows_by_ids)・replace_seed (turns_by_ids と補助)・
    # audit (台帳の件数・未統合・最後の id・警告)・seed_provenance (rows_by_ids・consolidated_upto)・compact (警告・rows_by_ids)・
    # consolidate の 2 区間 (読む区間は窓、書く区間は consolidated_upto と mark_consolidated)。
    # 触れない区間 (False 側): 種子・manas だけ読み書きする動詞と begin 系・読む動詞 (injection_log など)。
    EXPECTED_ROWS = {
        ("__init__", 0): ("_locked", False, False),      # alaya.begin_new_life と警告 (alaya・manas) だけ。台帳の警告は読まない (#17、裁定 B+ 2026-12-02)
        ("__init__", 1): ("_read_locked", False, False), # alaya.current_life と警告 (alaya・manas) だけ (同上)
        ("audit", 0): ("_read_locked", True, True),
        ("begin_life_for_session", 0): ("_read_locked", False, False),  # alaya.session_began だけ (session_lives は台帳でない)
        ("begin_life_for_session", 1): ("_locked", False, False),       # alaya.begin_life_for_session だけ
        ("begin_new_life", 0): ("_locked", False, False),               # alaya.begin_new_life だけ
        ("compact", 0): ("_read_locked", True, True),
        ("consolidate", 0): ("_locked", True, True),
        ("consolidate", 1): ("_locked", True, True),
        ("explain_recall", 0): ("_read_locked", False, False),         # recall と同じく alaya・manas だけ (台帳は読まない)
        ("imprint", 0): ("_locked", False, False),                     # 窓は引数で受ける。alaya.imprint だけ
        ("imprint_log_rows", 0): ("_read_locked", False, False),       # alaya.list_imprint_log だけ
        ("injection_log", 0): ("_read_locked", False, False),          # manas.recent_log だけ
        ("inspect_seeds", 0): ("_read_locked", False, False),          # alaya の一覧だけ
        ("introspect_material", 0): ("_read_locked", False, False),    # alaya・manas だけ
        ("project_for_session", 0): ("_read_locked", False, False),    # alaya.session_project だけ (session_lives は台帳でない。#27)
        ("recall", 0): ("_locked", False, False),                      # 台帳に触れない (同期 hook の予算。TestRecallPath… も固定する)
        ("record_introspection", 0): ("_locked", False, False),        # manas.record_introspection だけ
        ("record_turn", 0): ("_locked", True, True),
        ("replace_seed", 0): ("_locked", True, True),
        ("restore_seed", 0): ("_locked", False, False),                # alaya.restore だけ (台帳の根拠の検査は無い)
        ("seed_provenance", 0): ("_read_locked", True, True),
        ("withdraw_seed", 0): ("_locked", True, True),
    }
    # `__init__` の 2 区間 (`_begin`・`_current`) は台帳を読まない (Issue #17、2026-12-02 に裁定 B+ で閉じた): 入れ子の補助 `_snapshot_warnings` は
    # alaya・manas の警告だけを集め、台帳の警告は `audit()["ledger_warning"]` で見る (raiya-inspect・raiya-correct が起動時に audit を呼んで出す)。
    # 例外の行は無い。op が台帳に触れる区間は全部 with_ledger=True。

    def test_sections_per_call_with_their_with_ledger_and_whether_their_op_touches_the_ledger(self):
        self.assertEqual(_section_rows_src(_engine_src()), self.EXPECTED_ROWS)

    def test_every_op_that_touches_the_ledger_loads_it(self):
        self.assertEqual(_ledger_rule_violations(_section_rows_src(_engine_src())), [])

    # --- 検出器の自己確認 ---
    V5_SRC = (
        "class MemoryEngine:\n"
        "    def _locked(self, op, with_ledger=False):\n"
        "        return op()\n"
        "    def helper(self):\n"
        "        return self.ledger.x()\n"
        "    def rec(self):\n"
        "        def _op():\n"
        "            return self.ledger.a()\n"
        "        return self._locked(_op, with_ledger=True)\n"                 # rec 0: 名前の op・キーワード True
        "    def lam(self):\n"
        "        return self._locked(lambda: self.ledger.a())\n"               # lam 0: lambda・既定
        "    def pos(self):\n"
        "        return self._locked(lambda: self.ledger.a(), True)\n"         # pos 0: 位置引数
        "    def off(self):\n"
        "        return self._locked(lambda: self.alaya.a(), with_ledger=False)\n"  # off 0: 触れない・False
        "    def viahelper(self):\n"
        "        def _h():\n"
        "            return self.ledger.a()\n"
        "        def _op():\n"
        "            return _h()\n"
        "        return self._locked(_op)\n"                                   # viahelper 0: 入れ子の補助
        "    def helper2(self):\n"
        "        def _h():\n"
        "            return self.ledger.a()\n"
        "        return _h()\n"
        "    def viahelper2(self):\n"
        "        return self._locked(lambda: self.helper2())\n"               # viahelper2 0: 補助のメソッドの中の入れ子の def
        "    def viamethod(self):\n"
        "        def _op():\n"
        "            return self.helper()\n"
        "        return self._locked(_op, with_ledger=True)\n"                 # viamethod 0: メソッド
        "    def outside(self):\n"
        "        led = self.ledger\n"
        "        return self._locked(lambda: self.alaya.a())\n"                # outside 0: op の外の参照は数えない
        "    def unused(self):\n"
        "        def _h():\n"
        "            return self.ledger.a()\n"
        "        def _op():\n"
        "            def _inner():\n"
        "                return self.ledger.b()\n"
        "            return len(())\n"
        "        return self._locked(_op)\n"                                   # unused 0: 呼ばれない補助・op の中の呼ばれない def は数えない
        "    def two(self):\n"
        "        a = self._read_locked(lambda: self.alaya.a())\n"
        "        return self._locked(lambda: self.ledger.b(a), with_ledger=True)\n"  # two 0/1: 区間ごと
        "    def dyn(self, flag):\n"
        "        return self._locked(lambda: self.ledger.a(), with_ledger=flag)\n"   # dyn 0: 値が定数でない
        "    def unresolved(self):\n"
        "        return self._locked(self.helper)\n"                           # unresolved 0: op を解けない
        "    def kwop(self):\n"
        "        return self._locked(with_ledger=True, op=lambda: self.ledger.a())\n"   # kwop 0: op がキーワード (with_ledger 以外のキーワードを読み違えない)
        "    def one(self):\n"
        "        return self._locked(lambda: self.ledger.a(), with_ledger=1)\n"   # one 0: 値が真偽値の定数でない
        "    def sel(self):\n"
        "        return self._locked(sel)\n"                                 # sel 0: op の名前が自分のメソッドの名前 (入れ子の def でない)
        "    def noname(self):\n"
        "        return self._locked(_missing)\n"                             # noname 0: op の名前が入れ子の def に無い
        "    def rec1(self):\n"
        "        def _a():\n"
        "            return _b()\n"
        "        def _b():\n"
        "            return _a()\n"
        "        return self._locked(_a)\n"                                    # rec1 0: 互いに呼ぶ補助でも終わる
    )

    def test_section_row_detector_on_small_examples(self):
        rows = _section_rows_src(self.V5_SRC)
        self.assertEqual(rows[("rec", 0)], ("_locked", True, True))
        self.assertEqual(rows[("lam", 0)], ("_locked", False, True))
        self.assertEqual(rows[("pos", 0)], ("_locked", True, True))
        self.assertEqual(rows[("off", 0)], ("_locked", False, False))
        self.assertEqual(rows[("viahelper", 0)], ("_locked", False, True))
        self.assertEqual(rows[("viamethod", 0)], ("_locked", True, True))
        self.assertEqual(rows[("viahelper2", 0)], ("_locked", False, True))
        self.assertEqual(rows[("outside", 0)], ("_locked", False, False))
        self.assertEqual(rows[("unused", 0)], ("_locked", False, False))
        self.assertEqual(rows[("two", 0)], ("_read_locked", False, False))
        self.assertEqual(rows[("two", 1)], ("_locked", True, True))
        self.assertEqual(rows[("dyn", 0)], ("_locked", "?", True))
        self.assertEqual(rows[("unresolved", 0)], ("_locked", False, "?"))
        self.assertEqual(rows[("kwop", 0)], ("_locked", True, True))
        self.assertEqual(rows[("one", 0)], ("_locked", "?", True))
        self.assertEqual(rows[("sel", 0)], ("_locked", False, "?"))
        self.assertEqual(rows[("noname", 0)], ("_locked", False, "?"))
        self.assertEqual(rows[("rec1", 0)], ("_locked", False, False))
        self.assertEqual(len(rows), 18)  # `_locked`・`helper` は区間を開かない

    def test_mutually_recursive_helpers_terminate_within_a_bound(self):
        # `seen` の守りがあれば互いに呼ぶ補助は有限回で終わる (`rec1` は 3 回辿る: _a・_b・_a (2 度目は読み飛ばす))。
        # 守りを外すと上限の RuntimeError で有限の時間で失敗する。上限そのものも、ちょうどの値 (3 は通る・2 は超える) で確かめる。
        methods = {m.name: m for m in _engine_methods(self.V5_SRC)}
        f = methods["rec1"]
        (call,) = _section_calls(f)
        self.assertIs(_op_touches_ledger(_op_arg(call), f, methods), False)
        self.assertIs(_op_touches_ledger(_op_arg(call), f, methods, limit=3), False)
        with self.assertRaises(RuntimeError):
            _op_touches_ledger(_op_arg(call), f, methods, limit=2)

    def test_ledger_rule_flags_a_touch_without_with_ledger_an_unknown_value_and_an_unresolved_op(self):
        rows = _section_rows_src(self.V5_SRC)
        self.assertEqual(_ledger_rule_violations(rows),
                         [("dyn", 0), ("lam", 0), ("noname", 0), ("one", 0), ("sel", 0), ("unresolved", 0), ("viahelper", 0), ("viahelper2", 0)])


class TestSectionGrantsAreFixed(unittest.TestCase):
    # R1'' (形式検証 4c・4f): 書く区間 (`_locked`) は、区間の書く権利の名を文字列の定数で名指す。名と、名の指す権利 (storage.SECTION_GRANTS) は
    # tests/test_section_grants.py の TestGrantTable が固定し、flush_alaya が書く前に照合する。ここは「どの区間がどの名か」を字面で固定する。
    # 区間の呼び出しごと (メソッド単位にしない): `_section_rows_src` と同じ鍵。読む区間 (`_read_locked`) は grant を渡さない (None)。
    # 限定 (固定の外): grant の名を文字列の計算で作る形は "?" で落ちるが、`getattr(self, "_locked")` で区間を開く形は見ない。
    # op の中から `self._backend._conn.execute(...)` で SQL を書く形は固定の外 (E1 冒頭の一般の限定)。
    # standalone の `commit_store` は照合しない (None を渡す)。呼び手は 3 つのストアの `commit()` だけ (tests/test_sections.py が固定)。
    EXPECTED_GRANTS = {
        ("__init__", 0): "life",
        ("__init__", 1): None,
        ("audit", 0): None,
        ("begin_life_for_session", 0): None,
        ("begin_life_for_session", 1): "life",
        ("begin_new_life", 0): "life",
        ("compact", 0): None,
        ("consolidate", 0): "unchanged",
        ("consolidate", 1): "imprint",
        ("explain_recall", 0): None,
        ("imprint", 0): "imprint",
        ("imprint_log_rows", 0): None,
        ("injection_log", 0): None,
        ("inspect_seeds", 0): None,
        ("introspect_material", 0): None,
        ("project_for_session", 0): None,
        ("recall", 0): "observe",
        ("record_introspection", 0): "unchanged",
        ("record_turn", 0): "unchanged",
        ("replace_seed", 0): "replace",
        ("restore_seed", 0): "withdraw",
        ("seed_provenance", 0): None,
        ("withdraw_seed", 0): "withdraw",
    }

    def test_each_write_section_names_its_grant_as_a_literal(self):
        self.assertEqual(_section_grants_src(_engine_src()), self.EXPECTED_GRANTS)

    def test_expected_grants_cover_exactly_the_write_sections(self):
        rows = TestSectionsLoadTheLedgerWhenTheirOpTouchesIt.EXPECTED_ROWS
        write = {k for k, v in rows.items() if v[0] == "_locked"}
        self.assertEqual({k for k, v in self.EXPECTED_GRANTS.items() if v is not None}, write)
        self.assertEqual(set(self.EXPECTED_GRANTS), set(rows))

    def test_grant_names_are_keys_of_the_table(self):
        from raiya import storage
        names = {v for v in self.EXPECTED_GRANTS.values() if v is not None}
        self.assertLessEqual(names, set(storage.SECTION_GRANTS))

    def test_grant_is_forwarded_and_standalone_passes_none(self):
        (locked,) = [m for m in _engine_methods(_engine_src()) if m.name == "_locked"]
        sections = [n for n in ast.walk(locked) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "section"]
        self.assertEqual(len(sections), 1)
        self.assertEqual([(k.arg, ast.unparse(k.value)) for k in sections[0].keywords if k.arg == "grant"], [("grant", "grant")])
        self.assertEqual(ast.unparse(locked.args.kwonlyargs[0]), "grant")
        self.assertIsNone(locked.args.kw_defaults[0])  # 必須のキーワード引数 (付け忘れは TypeError)
        storage_tree = ast.parse(_raiya_src("storage.py"))
        calls = {}
        for node in ast.walk(storage_tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Subscript) \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "_FLUSHERS":
                calls[node.lineno] = node
        self.assertEqual(len(calls), 2)
        by_owner = {}
        for name in ("section", "commit_store"):
            fn = _method(storage_tree, "SqliteBackend", name)
            by_owner[name] = [ast.unparse(c.args[2]) for c in calls.values() if c in set(ast.walk(fn)) and len(c.args) == 3]
        self.assertEqual(by_owner, {"section": ["grant"], "commit_store": ["None"]})

    # --- 検出器の自己確認 ---
    GRANT_SRC = (
        "class MemoryEngine:\n"
        "    def lit(self):\n"
        "        return self._locked(lambda: 1, grant='observe')\n"           # lit 0: リテラル
        "    def lit2(self):\n"
        "        return self._locked(lambda: 1, with_ledger=True, grant='imprint')\n"   # lit2 0: with_ledger と併せても読める
        "    def var(self, g):\n"
        "        return self._locked(lambda: 1, grant=g)\n"                    # var 0: 変数 -> "?"
        "    def calc(self):\n"
        "        return self._locked(lambda: 1, grant='ob' + 'serve')\n"       # calc 0: 計算 -> "?"
        "    def nonstr(self):\n"
        "        return self._locked(lambda: 1, grant=None)\n"                 # nonstr 0: 文字列でない定数 -> "?"
        "    def missing(self):\n"
        "        return self._locked(lambda: 1)\n"                             # missing 0: grant 無し -> None
        "    def read(self):\n"
        "        return self._read_locked(lambda: 1)\n"                        # read 0: 読む区間 -> None
        "    def two(self):\n"
        "        a = self._read_locked(lambda: 1)\n"
        "        return self._locked(lambda: a, grant='life')\n"               # two 0 = None / two 1 = life
    )

    def test_grant_detector_on_small_examples(self):
        got = _section_grants_src(self.GRANT_SRC)
        self.assertEqual(got, {
            ("lit", 0): "observe", ("lit2", 0): "imprint", ("var", 0): "?", ("calc", 0): "?", ("nonstr", 0): "?",
            ("missing", 0): None, ("read", 0): None, ("two", 0): None, ("two", 1): "life",
        })



# --- 候補 12: 区間から次の区間へ値が残りうる置き場の残り 3 つ (a) backend の属性 (b) 全クラスのクラス本体 (c) state dir のファイル ---
# E1 §3 の候補 12。V1〜V5 が固定したのは、ストア 3 クラスの属性・ローダ・モジュール直下の可変の束縛・台帳の読み込みまで。
# architect の確かめ: `SqliteBackend` に `self._seed_cache = {}` を置き、ローダが `store._backend._seed_cache` から引く形は、V1〜V5 のどれも落とさない。
# ここは次の 3 つを塞ぐ。判定は前と同じ流儀 (ソース文字列を受けて辞書・一覧を返す純関数 + 実ファイルのテスト + 良い例・悪い例の自己確認)。
# (a) `SqliteBackend` の属性 / (b) raiya/ の全クラスのクラス本体と、クラスの一覧そのもの / (c) 永続の置き場に触れうる呼び出しと import。
def _chain_hit(expr, names, aliases=None):
    """expr が Attribute・Subscript の連なりで、その途中に attr が names にある Attribute を持てばその attr。連なりの根が別名 (aliases: 名前 -> attr) でも同じ。"""
    while isinstance(expr, (ast.Attribute, ast.Subscript)):
        if isinstance(expr, ast.Attribute) and expr.attr in names:
            return expr.attr
        expr = expr.value
    if aliases and isinstance(expr, ast.Name):
        return aliases.get(expr.id)
    return None


def _container_aliases(tree, names):
    """(囲む関数, 名前) -> attr: `x = <names の属性を含む連なり>` の単純な代入 (関数の中。ほかの形・外側の関数の別名は見ない)。"""
    out = {}
    for node, scope in _walk_scoped(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            hit = _chain_hit(node.value, names)
            if hit is not None:
                out[(scope, node.targets[0].id)] = hit
    return out


def _attr_container_writes_src(rel, src, names):
    """(rel, 囲む関数, 字面) -> 数: attr が names にある入れ物を変える式 (添字・属性の代入と del・`+=`・変更の method・第 1 引数の入れ物を変える関数)。
    根は `<何か>.<name>` の連なり (base が self でも他でも) か、その入れ物を単純に束ねた局所の別名。"""
    tree = ast.parse(src)
    aliases = _container_aliases(tree, names)
    out = Counter()
    for node, scope in _walk_scoped(tree):
        local = {n: a for (s, n), a in aliases.items() if s == scope}
        detail = None
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if _chain_hit(node.value, names, local):
                detail = ast.unparse(node.value) + "[]"
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            if _chain_hit(node.value, names, local):
                detail = ast.unparse(node)
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in (_MUTATORS | _EXTRA_MUTATORS) and _chain_hit(f.value, names, local):
                detail = ast.unparse(f)
            elif node.args and _chain_hit(node.args[0], names, local):
                fname = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
                if fname in _MUTATING_FUNCS:
                    detail = ast.unparse(f) + "(" + ast.unparse(node.args[0]) + ")"
        if detail is not None:
            out[(rel, scope, detail)] += 1
    return out


def _class_container_attrs_src(src, cls):
    """class cls の中の `self.<属性> = <可変の値>` (V4 の `_is_mutable_value`) の属性の集合 (入れ物)。"""
    out = set()
    for n in ast.walk(_top_level_class(ast.parse(src), cls)):
        if isinstance(n, ast.Assign) and _is_mutable_value(n.value, set()):
            out.update(t.attr for t in n.targets if isinstance(t, ast.Attribute)
                       and isinstance(t.value, ast.Name) and t.value.id == "self")
    return out


def _foreign_backend_attr_writes_src(src, backend_attrs):
    """囲む関数 (クラス) -> base が `self` でない属性への代入 (Store・Del) のうち backend の物の字面の並び。
    backend の物 = 属性名が backend_attrs にある、または base が `backend`/`_backend` の名前か `<何か>.backend`/`<何か>._backend` の属性。"""
    out = {}
    for node, scope in _walk_scoped(ast.parse(src)):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            base = node.value
            if isinstance(base, ast.Name) and base.id == "self":
                continue
            backend_base = ((isinstance(base, ast.Name) and base.id in ("backend", "_backend"))
                            or (isinstance(base, ast.Attribute) and base.attr in ("backend", "_backend")))
            if node.attr in backend_attrs or backend_base:
                out.setdefault(scope, []).append(ast.unparse(node))
    return {k: tuple(sorted(v)) for k, v in out.items()}


def _attr_reads_src(src, func_name, attr):
    """モジュール直下の関数 func_name の中の `<何か>.<attr>` (どの ctx でも) の字面の並び。"""
    func = _top_level_func(ast.parse(src), func_name)
    return sorted(ast.unparse(n) for n in ast.walk(func) if isinstance(n, ast.Attribute) and n.attr == attr)


# --- (b) ---
def _class_names_src(src):
    """ファイルの全クラス (入れ子のクラス・関数の中のクラスを含む) の名前を、囲む関数・クラスを . で連ねた形で (整列)。"""
    return sorted(_full_scope(scope, node.name) for node, scope in _walk_scoped(ast.parse(src)) if isinstance(node, ast.ClassDef))


def _class_body_rows_src(src):
    """全クラスのクラス本体の束縛 -> (クラス, 名前, 値の形) の並び (整列)。def・docstring・pass・入れ子のクラスは除く。
    値の形: 代入は右辺の字面、注釈つきは `: <注釈>` (値があれば ` = <値>`)、`+=` は `+= <値>`。
    代入・注釈つき代入・`+=` 以外の文 (if・for・式など) は名前 `<文>`・値の形 = 文の種類 (def・docstring・pass 以外が足されたら表に出る)。
    if・try・for・with の中の束縛も数える。"""
    rows = []

    def body_rows(cls, stmts):
        for st in stmts:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Pass)):
                continue
            if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) and isinstance(st.value.value, str):
                continue
            if isinstance(st, ast.Assign):
                for tg in _flat_targets(st.targets):
                    rows.append((cls, ast.unparse(tg), ast.unparse(st.value)))
            elif isinstance(st, ast.AnnAssign):
                form = ": " + ast.unparse(st.annotation) + (" = " + ast.unparse(st.value) if st.value is not None else "")
                rows.append((cls, ast.unparse(st.target), form))
            elif isinstance(st, ast.AugAssign):
                rows.append((cls, ast.unparse(st.target), "+= " + ast.unparse(st.value)))
            else:
                rows.append((cls, "<文>", type(st).__name__))
                for field in ("body", "orelse", "finalbody"):
                    body_rows(cls, getattr(st, field, []))
                for h in getattr(st, "handlers", []):
                    body_rows(cls, h.body)

    for node, scope in _walk_scoped(ast.parse(src)):
        if isinstance(node, ast.ClassDef):
            body_rows(_full_scope(scope, node.name), node.body)
    return sorted(rows)


def _mutable_class_bindings_src(src):
    """_class_body_rows_src の行のうち、値が可変の物 (V4 の `_is_mutable_value`。注釈だけの行・`<文>` の行は値が無いので除く) の (クラス, 名前) の並び。"""
    out = []
    for node, scope in _walk_scoped(ast.parse(src)):
        if isinstance(node, ast.ClassDef):
            cls = _full_scope(scope, node.name)

            def visit(stmts):
                for st in stmts:
                    if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        continue
                    if isinstance(st, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                        if _is_mutable_value(st.value, set()):   # 値の無い注釈 (`f: int`) は value が None で偽
                            tgts = _flat_targets(st.targets) if isinstance(st, ast.Assign) else [st.target]
                            out.extend((cls, ast.unparse(t)) for t in tgts)
                    else:
                        for field in ("body", "orelse", "finalbody"):
                            visit(getattr(st, field, []))
                        for h in getattr(st, "handlers", []):
                            visit(h.body)
            visit(node.body)
    return sorted(out)


# --- (c) ---
_IO_IMPORT_ROOTS = frozenset(("pickle", "shelve", "dbm", "marshal", "tempfile", "shutil", "sqlite3", "importlib", "pathlib", "io"))
# `open`・`os.open`・`io.open` は下の `_IO_PATH_METHODS` の `open` (最後の名前) が拾うので、ここには置かない。
_IO_EXACT = frozenset(("__import__", "os.fdopen", "sqlite3.connect", "os.replace", "os.rename",
                       "os.remove", "os.unlink", "json.dump", "json.load"))
_IO_PREFIXES = ("pickle.", "shelve.", "dbm.", "marshal.", "tempfile.", "shutil.", "importlib.")
_IO_PATH_METHODS = frozenset(("open", "read_text", "write_text", "read_bytes", "write_bytes"))


def _is_io_name(q):
    return q in _IO_EXACT or q.startswith(_IO_PREFIXES) or q.rsplit(".", 1)[-1] in _IO_PATH_METHODS


def _io_aliases(tree):
    """(`import M as a` の a -> M, `from M import n as a` の a -> M.n) (ファイルのどこの import でも)。"""
    mods, names = {}, {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                mods[a.asname or a.name] = a.name   # 別名の無い import は自分自身への写し (`os` -> `os`)
        elif isinstance(n, ast.ImportFrom) and n.level == 0:   # 相対 import (level > 0) は module が None のこともある
            for a in n.names:
                names[a.asname or a.name] = n.module + "." + a.name
    return mods, names


def _qualified_call_name(func, mods, names):
    """呼び出しの func の字面を、import の別名を元の名前に直して返す。base が名前でない (`Path(x).open`) 連なりは先頭を `?` にする。"""
    parts = []
    e = func
    while isinstance(e, ast.Attribute):
        parts.append(e.attr)
        e = e.value
    if isinstance(e, ast.Name):
        if e.id in names:
            base = names[e.id]
        else:
            base = mods.get(e.id, e.id)
        parts.append(base)
    else:
        parts.append("?")
    return ".".join(reversed(parts))


def _io_mode(call, q):
    """読み/書きの別が字面で分かる呼び出しの、その字面。open 系は mode 引数 (無ければ `-`、定数でなければ `?`)、os.open は flags の字面。ほかは空。"""
    last = q.rsplit(".", 1)[-1]
    if q.startswith(_IO_PREFIXES):
        return ""   # `shelve.open(filename, flag)`・`dbm.open` などは mode 引数でない
    if q == "os.open":
        pos, kw = 1, "flags"
    elif q in ("open", "io.open", "os.fdopen"):
        pos, kw = 1, "mode"
    elif last == "open":
        pos, kw = 0, "mode"   # pathlib 風の `<x>.open(mode)`
    else:
        return ""
    node = call.args[pos] if len(call.args) > pos else None
    for k in call.keywords:
        if k.arg == kw:
            node = k.value
    if node is None:
        return "-"
    if q == "os.open":
        return ast.unparse(node)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else "?"


def _io_sites_src(rel, src):
    """(rel, 囲む関数, 名前, mode) -> 数: 永続の置き場に触れうる呼び出しと、その種類の import。
    呼び出し = `_is_io_name` の名前 (import の別名は元の名前に直す)。import = `_IO_IMPORT_ROOTS` の module の import (別名・`from … import …` を含む) と、
    `from <module> import <名前>` で名前が `_is_io_name` に当たるもの。名前は `import …`・`from … import …` の字面。"""
    tree = ast.parse(src)
    mods, names = _io_aliases(tree)
    out = Counter()
    for node, scope in _walk_scoped(tree):
        if isinstance(node, ast.Call):
            q = _qualified_call_name(node.func, mods, names)
            if _is_io_name(q):
                out[(rel, scope, q, _io_mode(node, q))] += 1
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in _IO_IMPORT_ROOTS:
                    out[(rel, scope, "import " + a.name + (" as " + a.asname if a.asname else ""), "")] += 1
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            for a in node.names:
                if node.module.split(".")[0] in _IO_IMPORT_ROOTS or _is_io_name(node.module + "." + a.name) or (
                        a.name == "*" and node.module in ("os", "json")):
                    out[(rel, scope, "from " + node.module + " import " + a.name + (" as " + a.asname if a.asname else ""), "")] += 1
    return out



# --- (a) SqliteBackend の属性 ---
class TestSqliteBackendAttributesAreFixed(unittest.TestCase):
    # E1 §3 の候補 12 (a): `SqliteBackend` (storage.py) の属性が、区間をまたいで DB の値を持たないこと。architect の確かめ: backend に
    # `self._seed_cache = {}` を置いてローダが `store._backend._seed_cache` から引く形は V1〜V5 では落ちなかった。ここで塞ぐ。
    # 固定するもの: (1) クラスの中で `self.<属性>` に代入される属性と、代入するメソッド (等号。属性ごとに「区間をまたいで DB の値を持たない」理由を書く) /
    # (2) raiya/ の全ファイルで self でない base から backend の属性に代入する所 / (3) ローダ・flush が `store._backend` を読まないこと /
    # (4) backend の入れ物 (dict) の変更の所。
    # 限定 (固定の外): `setattr`・`vars`・`globals()['_ZZ'] = …`・`__dict__`・`getattr`・別名の束縛 (`b = self; b.x = 1`)・他のオブジェクト経由・クラスの外から作る別のクラス・
    #   動的な import (`importlib`・`__import__`) は見ない。(4) の別名は同じ関数の中の `x = <入れ物を含む連なり>` だけ。
    #   (3) はローダ・flush の関数の中だけ (ストアのメソッドの `self._backend.reload_store(self)`・`commit_store` は standalone の呼び手用で V1 の範囲)。
    BACKEND_FILE = "storage.py"
    BACKEND_CLASS = "SqliteBackend"
    LOADERS_AND_FLUSHERS = ("load_alaya", "load_manas", "load_ledger", "flush_alaya", "flush_manas", "flush_ledger")

    # 属性 -> (代入するメソッド, 区間をまたいで DB の値を持たない理由)。
    EXPECTED_ATTRS = {
        "state_dir": (("__init__",), "state dir の path 文字列。コンストラクタの引数を 1 度だけ置く。DB の値ではなく、どの区間でも同じ"),
        "db_path": (("__init__",), "state_dir から作る raiya.db の path (str)。`__init__` で 1 度だけ。DB の値ではない"),
        "alaya": (("__init__", "open_stores"),
                  "AlayaStore への参照 (`__init__` は None、`open_stores` が 1 度だけ作る)。値を持つのは store 側で、区間の入口にローダが作り直す (V2)。参照自体は DB の値でない"),
        "manas": (("__init__", "open_stores"), "ManasStore への参照。alaya と同じ (V2 がローダの作り直しを固定)"),
        "ledger": (("__init__", "open_stores"), "LedgerStore への参照。alaya と同じ (V2 がローダの作り直しを固定)"),
        "_conn": (("__init__", "section"),
                  "区間の sqlite 接続。`section` が開いて置き、例外・終了・finally で None に戻す。区間の外は None (`_reading` はその None を見て一時接続を開く)"),
        "_writing": (("__init__", "section"), "今の区間が書く区間かの印。`section` が入口で置き、finally で False に戻す。DB の値ではない"),
        "_backup_requested": (("__init__", "request_backup", "section"),
                              "「COMMIT の後に .bak を作る」の要求の印。`section` が入口と finally で False に戻し、`request_backup` (consolidate が書く区間の中で呼ぶ) だけが立てる。DB の値ではない"),
        "backup_error": (("__init__", "_backup", "section"),
                         ".bak 作成の失敗の文言 (表示用)。`section` が入口で None に戻し、`_backup` が失敗したときだけ書く。DB の値ではない"),
        "last_read_total_changes": (("__init__", "section"),
                                    "読む区間の終わりの `conn.total_changes` (読む区間が何も書かなかったことの計測。READ_CLOSE_HOOK に渡す)。整数 1 つで、raiya/ のどこからも読まれない (grep)"),
        "timings": (("__init__", "_timing_start"), "直近の区間の load/flush/commit の ms。`section` の入口で `_timing_start` が作り直す。計測だけ"),
        "timing_totals": (("__init__",), "区間の数と ms の累計 (recall_latency_harness 用)。数値だけで DB の内容を持たず、state に戻らない。更新は `_timing_end` (EXPECTED_CONTAINER_WRITES)"),
    }
    # 値が可変に見える属性 (V4 の `_is_mutable_value` が当たる物) と理由。`self._seed_cache = {}` を足せばここと EXPECTED_ATTRS の両方で落ちる。
    EXPECTED_MUTABLE_LOOKING = {
        "alaya": "`AlayaStore()` (作り手の呼び出し)。上の alaya と同じ",
        "manas": "`ManasStore()`。同上",
        "ledger": "`LedgerStore()`。同上",
        "db_path": "`os.path.join(...)` の結果の str (不変)",
        "timings": "dict の入れ物 (計測)。変更の所は EXPECTED_CONTAINER_WRITES",
        "timing_totals": "dict の入れ物 (計測の累計)。変更の所は EXPECTED_CONTAINER_WRITES",
    }
    # (rel, 囲む関数, 字面) -> 数: backend の入れ物 (timings・timing_totals) を変える式。
    EXPECTED_CONTAINER_WRITES = {
        # `_timing_end`: `t = self.timing_totals` の別名 `t` に対する `t["sections"] += 1` と、for の中の `t[k] += self.timings.get(k, 0.0)`。数値の累計 (計測)。
        ("storage.py", "SqliteBackend._timing_end", "t[]"): 2,
        # `section`: `self.timings["load_ms"] = …`・`["flush_ms"] = …`・`["commit_ms"] = …`。区間ごとの計測値を直近の区間の入れ物に書く (入口の `_timing_start` が作り直す)。
        ("storage.py", "SqliteBackend.section", "self.timings[]"): 3,
    }
    CONTAINERS = ("timings", "timing_totals")

    def _src(self):
        return _raiya_src(self.BACKEND_FILE)

    def test_backend_assigns_exactly_these_self_attributes_from_exactly_these_methods(self):
        found = _self_attr_writers_in_class_src(self._src(), self.BACKEND_CLASS)
        self.assertEqual(found, {a: methods for a, (methods, _) in self.EXPECTED_ATTRS.items()})
        for attr, (_, reason) in self.EXPECTED_ATTRS.items():
            self.assertTrue(reason.strip(), attr)

    def test_backend_attributes_that_look_mutable_are_exactly_the_listed_ones(self):
        self.assertEqual(_class_container_attrs_src(self._src(), self.BACKEND_CLASS), set(self.EXPECTED_MUTABLE_LOOKING))
        self.assertLessEqual(set(self.CONTAINERS), set(self.EXPECTED_MUTABLE_LOOKING))

    def test_backend_attributes_are_not_assigned_from_outside_the_class(self):
        attrs = set(self.EXPECTED_ATTRS)
        found = {}
        for rel in _py_files():
            for scope, targets in _foreign_backend_attr_writes_src(_raiya_src(rel), attrs).items():
                found[(rel, scope)] = targets
        # 無い (`store._backend = self` は store の属性で、V1b が固定する)。backend の属性を外から書く所を足せば落ちる。
        self.assertEqual(found, {})

    def test_loaders_and_flushers_do_not_reach_the_backend_through_the_store(self):
        for func in self.LOADERS_AND_FLUSHERS:
            self.assertEqual(_attr_reads_src(self._src(), func, "_backend"), [], func)

    def test_backend_container_writes_are_exactly_the_listed_ones(self):
        found = Counter()
        for rel in _py_files():
            found.update(_attr_container_writes_src(rel, _raiya_src(rel), set(self.CONTAINERS)))
        self.assertEqual(dict(found), self.EXPECTED_CONTAINER_WRITES)

    # --- 自己確認 ---
    def test_chain_hit_and_aliases(self):
        def hit(code, names, aliases=None):
            return _chain_hit(ast.parse(code, mode="eval").body, names, aliases)
        self.assertEqual(hit("self.a", {"a"}), "a")
        self.assertEqual(hit("x.y.a", {"a"}), "a")           # base が self でなくても
        self.assertEqual(hit("self.a['k']", {"a"}), "a")     # 添字をたどる
        self.assertEqual(hit("self.a['k'].z", {"a"}), "a")   # 属性と添字の混ざり
        self.assertEqual(hit("self.a.b", {"b"}), "b")
        self.assertIsNone(hit("self.b", {"a"}))
        self.assertIsNone(hit("a", {"a"}))                   # 名前だけ (属性でない) は当たらない
        self.assertIsNone(hit("f(self.a)", {"a"}))           # 呼び出しの中はたどらない
        self.assertEqual(hit("t['k']", {"a"}, {"t": "a"}), "a")   # 別名の根
        self.assertIsNone(hit("t['k']", {"a"}, {"u": "a"}))
        self.assertIsNone(hit("t['k']", {"a"}))              # 別名の表なし
        self.assertIsNone(hit("f(x).y", {"z"}, {"t": "a"}))  # 連なりの根が名前でない (呼び出し) なら別名は引かない

    def test_container_aliases_are_function_local_single_name_assignments(self):
        src = ("def f(self):\n    t = self.a\n    u = self.b\n    v, w = self.a, 1\n    x = y = self.a\n"
               "class C:\n    def g(self):\n        t = self.a['k']\n        self.s = self.a\n    z = self.a\n")
        # 対象が名前でない (`self.s = self.a`) 代入は別名でない。
        self.assertEqual(_container_aliases(ast.parse(src), {"a"}), {("f", "t"): "a", ("C.g", "t"): "a", ("C", "z"): "a"})

    def test_container_write_detector_on_small_examples(self):
        src = ("class B:\n    def m(self, other):\n"
               "        self.d['k'] = 1\n"             # 添字の代入
               "        del self.d['k']\n"              # del
               "        self.d.x = 1\n"                  # 属性の代入
               "        self.d.clear()\n"                # 変更の method
               "        self.d.appendleft(1)\n"          # 追加の変更の method
               "        heappush(self.d, 1)\n"           # 第 1 引数の入れ物を変える関数
               "        q.next(self.d)\n"                # `<何か>.<関数>` の形
               "        other.d['k'] = 1\n"              # base が self でなくても
               "        t = self.d\n"
               "        t['k'] += 1\n"                   # 別名への `+=`
               "        t.pop(1)\n"
               "        y = self.d['k']\n"               # 読み
               "        self.d.get(1)\n"                 # 変えない method
               "        len(self.d)\n"                   # 変えない関数
               "        self.e['k'] = 1\n"               # 別の属性
               "        self.e.clear()\n"                # 別の属性の変更の method
               "        z = self.d.x\n"                  # 属性の読み
               "        del self.d.x\n"                  # 属性の del
               "        heappush(1, self.d)\n"           # 第 1 引数でない
               "        heappush()\n"                    # 引数なし
               "def top():\n    s = other.d\n    s['k'] = 1\n"
               "def elsewhere():\n    t['k'] = 1\n")        # 別の関数の同じ名前は別名でない
        found = _attr_container_writes_src("m.py", src, {"d"})
        self.assertEqual(dict(found), {
            ("m.py", "B.m", "self.d[]"): 2,
            ("m.py", "B.m", "self.d.x"): 2,
            ("m.py", "B.m", "self.d.clear"): 1,
            ("m.py", "B.m", "self.d.appendleft"): 1,
            ("m.py", "B.m", "heappush(self.d)"): 1,
            ("m.py", "B.m", "q.next(self.d)"): 1,
            ("m.py", "B.m", "other.d[]"): 1,
            ("m.py", "B.m", "t[]"): 1,
            ("m.py", "B.m", "t.pop"): 1,
            ("m.py", "top", "s[]"): 1,
        })

    def test_class_container_attrs_detector(self):
        src = ("class B:\n    def __init__(self, x):\n        self.a = {}\n        self.b = []\n        self.c = x\n        self.d = f()\n"
               "        other.e = []\n        self.k.q = []\n    def m(self):\n        self.g = {1}\n        self.h = (1, [])\n        self.i, self.j = [], 1\n"
               "class C:\n    def __init__(self):\n        self.z = []\n")
        self.assertEqual(_class_container_attrs_src(src, "B"), {"a", "b", "d", "g", "h"})
        self.assertEqual(_class_container_attrs_src(src, "C"), {"z"})

    def test_foreign_backend_write_detector_on_small_examples(self):
        src = ("class S:\n    def __init__(self):\n        self.kind = 1\n"
               "def f(b, engine, store):\n"
               "    b.kind = 1\n"                    # 属性名が表にあるだけ
               "    backend.zz = 1\n"                # base が `backend` の名前
               "    _backend.zz = 1\n"               # base が `_backend` の名前
               "    engine.backend.zz = 1\n"         # base が `<何か>.backend`
               "    store._backend.zz = 1\n"         # base が `<何か>._backend`
               "    del b.kind\n"                    # del も代入
               "    b.free = 1\n"                    # backend の物でない
               "    y = b.kind\n"                    # 読み
               "    b.kind.append(1)\n")             # 代入でない (container の検出の仕事)
        self.assertEqual(_foreign_backend_attr_writes_src(src, {"kind"}), {
            "f": ("_backend.zz", "b.kind", "b.kind", "backend.zz", "engine.backend.zz", "store._backend.zz")})

    def test_attr_reads_detector(self):
        src = ("def load(store):\n    a = store._backend\n    store._backend = 1\n    b = store._backend.x\n    c = store.other\n"
               "def other(store):\n    d = store._backend\n")
        self.assertEqual(_attr_reads_src(src, "load", "_backend"), ["store._backend", "store._backend", "store._backend"])
        self.assertEqual(_attr_reads_src(src, "other", "_backend"), ["store._backend"])
        self.assertEqual(_attr_reads_src(src, "load", "nothing"), [])
        with self.assertRaises(ValueError):   # 関数が無ければ黙って空で通らない
            _attr_reads_src(src, "missing", "_backend")

    def test_missing_backend_class_does_not_pass_silently(self):
        with self.assertRaises(ValueError):
            _self_attr_writers_in_class_src("class A:\n    pass\n", "SqliteBackend")
        with self.assertRaises(ValueError):
            _class_container_attrs_src("class A:\n    pass\n", "SqliteBackend")


# --- (b) 全クラスのクラス本体 ---
class TestClassBodiesAndClassListAreFixed(unittest.TestCase):
    # E1 §3 の候補 12 (b): raiya/ の全ファイルの全クラス (入れ子・関数の中のクラスを含む) の一覧と、そのクラス本体の束縛 (代入・注釈つき代入・`+=`。
    # def・docstring・pass・入れ子のクラスは除く) の等号の表。V1 の `EXPECTED_CLASS_BODY` (ストア 3 クラス) と二重になるのは構わない。
    # 値が可変の物 (V4 の `_is_mutable_value` が当たる物) には「なぜ区間をまたぐ状態にならないか」を 1 行ずつ書く。
    # 新しいクラスが足されれば EXPECTED_CLASSES で落ちる (この表を見直す合図)。
    # 限定 (固定の外): `type(...)` や `NamedTuple(...)`・`namedtuple(...)` の呼び出しで作るクラス・`class` 文の外で作る物 (`types.new_class`)・
    #   メタクラスの `__init_subclass__`・`setattr` は見ない (メソッドの中での `cls.<名前> = …`・`<クラス名>.<名前> = …`・`type(self).<名前> = …`・`self.__class__.<名前> = …` は TestClassAttributeWritesAreFixed が数える)。クラス本体の中の式の文 (`register(...)` など) は
    #   名前 `<文>` の行として数える。
    EXPECTED_CLASSES = [
        ("alaya.py", "AlayaStore"), ("alaya.py", "KindSpec"), ("alaya.py", "WithdrawalRefused"), ("alaya.py", "_ImprintJudge"), ("alaya.py", "_ImprintRecord"), ("alaya.py", "_LentView"), ("alaya.py", "_Reading"), ("alaya.py", "_RunIndex"),
        ("backend.py", "BackendError"), ("backend.py", "Settings"),
        ("cli.py", "Agent"),
        ("config.py", "Config"), ("config.py", "Issue"),
        ("engine.py", "MemoryEngine"),
        ("hooks/core.py", "RecordPrep"),
        ("hooks/raiya_hook.py", "Refusal"),
        ("inspect_cli.py", "_make_handler.Handler"),   # `_make_handler(state_dir)` の呼び出しごとに作られるクラス
        ("ledger.py", "LedgerStore"), ("ledger.py", "LedgerTurn"),
        ("lock.py", "StateLock"),
        ("manas.py", "ManasStore"),
        ("mcp_server.py", "ToolArgumentError"),
        ("sansho.py", "ObservedTurn"), ("sansho.py", "Turn"),
        ("snapshot.py", "StateExists"),
        ("storage.py", "SqliteBackend"), ("storage.py", "StateNeedsMigration"), ("storage.py", "StateUnreadable"),
    ]
    # rel -> [(クラス, 名前, 値の形)]。本体に束縛を持たないクラス (例外 6・StateLock・MemoryEngine・Agent) は出てこない。
    EXPECTED_ROWS = {
        # ストア: `staticmethod(<同名のモジュール関数>)` だけ (V1 の EXPECTED_CLASS_BODY と二重)。_RunIndex: NamedTuple の欄 (注釈だけ。値は呼び出し 1 回の局所)。
        "alaya.py": [
            ("AlayaStore", "_default_imprint_log_state", "staticmethod(_default_imprint_log_state)"),
            ("AlayaStore", "_default_state", "staticmethod(_default_state)"),
            ("_RunIndex", "lengths", ": tuple"), ("_RunIndex", "plain", ": frozenset"), ("_RunIndex", "plain_lengths", ": dict"),
            ("_RunIndex", "runs", ": frozenset"), ("_RunIndex", "sep", ": frozenset"), ("_RunIndex", "sep_lengths", ": dict"),
            ("_RunIndex", "wide", ": frozenset"), ("_RunIndex", "wide_lengths", ": dict"),
            # _Reading: NamedTuple の欄 (注釈だけ)。`imprint` 1 回の読みで、`_read_proposal` が 1 度だけ作る (値は呼び出し 1 回の局所)。
            ("_Reading", "approval_pair_only", ": bool"), ("_Reading", "content", ": str"), ("_Reading", "decision", ": dict"),
            ("_Reading", "evidence_entries", ": list"), ("_Reading", "gained", ": int"), ("_Reading", "grounded", ": list"),
            ("_Reading", "injected_by_turn", ": typing.Optional[dict]"), ("_Reading", "kind", ": str"), ("_Reading", "life", ": int"),
            ("_Reading", "polarity", ": str"), ("_Reading", "project", ": typing.Optional[str]"), ("_Reading", "proposal", ": dict"),
            ("_Reading", "proposal_has_user_span", ": bool"), ("_Reading", "replacement_for", ": typing.Optional[int]"),
            ("_Reading", "sansho_class", ": str"), ("_Reading", "session_by_turn", ": typing.Optional[list]"),
            ("_Reading", "topic_borrowed", ": bool"), ("_Reading", "window", ": tuple"),
            # KindSpec: NamedTuple の欄 (注釈だけ。種類 1 つぶんの性質で、表 `KINDS` の行になる。種類を足しても行は増えない)。
            ("KindSpec", "echo_new_guard", ": bool"), ("KindSpec", "form_rule", ": typing.Optional[typing.Callable]"),
            ("KindSpec", "germination_conditions", ": int"), ("KindSpec", "guide", ": typing.Optional[str]"),
            ("KindSpec", "horizontal_supersede", ": bool"),
            ("KindSpec", "index_classes", ": typing.Tuple[str, ...]"), ("KindSpec", "index_limit", ": int"),
            ("KindSpec", "name", ": str"), ("KindSpec", "settled_match", ": bool"), ("KindSpec", "similarity_merge", ": bool"),
            ("KindSpec", "user_form", ": bool"), ("KindSpec", "user_span_form", ": bool"), ("KindSpec", "windows", ": typing.FrozenSet[str]"),
        ],
        # Settings: NamedTuple の欄 (注釈だけ)。呼び出し 1 回ぶんの設定で、`_settings` が毎回作る。
        "backend.py": [
            ("Settings", "backend", ": str"), ("Settings", "command", ": Optional[str]"), ("Settings", "effort", ": Optional[str]"), ("Settings", "max_completion_tokens", ": int"),
            ("Settings", "model", ": Optional[str]"), ("Settings", "propose_model", ": Optional[str]"), ("Settings", "structured_outputs", ": bool"), ("Settings", "timeout_sec", ": float"),
        ],
        # Config・Issue: NamedTuple の欄。`source` の既定は定数 `SRC_NONE` (str)。
        "config.py": [
            ("Config", "issues", ": Tuple[Issue, ...]"), ("Config", "path", ": Optional[str]"), ("Config", "source", ": str = SRC_NONE"),
            ("Config", "values", ": dict"), ("Config", "whole_file", ": bool"),
            ("Issue", "category", ": str"), ("Issue", "detail", ": str"), ("Issue", "key", ": str"), ("Issue", "line", ": Optional[int]"),
        ],
        # RecordPrep: `__slots__` (欄の名前の tuple。不変)。欄の値は `prepare_record` が呼び出しごとの新しいインスタンスに置く。
        "hooks/core.py": [
            ("RecordPrep", "__slots__", str(("skip", "user_text", "assistant_text", "grounding_text", "user_truncated", "assistant_truncated",
                                             "grounding_truncated", "user_len_after_private", "asst_len_after_private", "grounding_len"))),
        ],
        # Handler: HTTP の動詞の拒否の別名 (`do_X = _not_allowed`)・サーバの名乗り (str)・無通信の timeout (int)。いずれも定数。
        "inspect_cli.py": [
            ("_make_handler.Handler", "do_DELETE", "_not_allowed"), ("_make_handler.Handler", "do_HEAD", "_not_allowed"),
            ("_make_handler.Handler", "do_OPTIONS", "_not_allowed"), ("_make_handler.Handler", "do_PATCH", "_not_allowed"),
            ("_make_handler.Handler", "do_POST", "_not_allowed"), ("_make_handler.Handler", "do_PUT", "_not_allowed"),
            ("_make_handler.Handler", "server_version", "'raiya-inspect'"), ("_make_handler.Handler", "timeout", "10"),
        ],
        # LedgerStore: staticmethod のみ。LedgerTurn: frozen dataclass の欄 (注釈つき・既定は int・None)。値は往復ごとのインスタンスに置かれる。
        "ledger.py": [
            ("LedgerStore", "_default_meta", "staticmethod(_default_meta)"), ("LedgerStore", "_normalize_row", "staticmethod(_normalize_row)"),
            ("LedgerTurn", "grounding_text", ": Optional[str] = None"), ("LedgerTurn", "id", ": int = 0"),
            ("LedgerTurn", "life", ": int = 0"), ("LedgerTurn", "prior_assistant_text", ": Optional[str] = None"),
            ("LedgerTurn", "project", ": Optional[str] = None"),
        ],
        "manas.py": [("ManasStore", "_default_state", "staticmethod(_default_state)")],
        # Turn: frozen dataclass の欄 (注釈だけ)。ObservedTurn: Turn の子で、欄は注釈つき・既定は str・None。
        "sansho.py": [
            ("ObservedTurn", "observation_ref", ": str = ''"), ("ObservedTurn", "observation_text", ": str = ''"),
            ("ObservedTurn", "project", ": Optional[str] = None"),
            ("Turn", "assistant_text", ": str"), ("Turn", "user_text", ": str"),
        ],
        # SqliteBackend.kind: 種類名の定数 (str)。
        "storage.py": [("SqliteBackend", "kind", "'sqlite'")],
    }
    # 値が可変に見える束縛 (V4 の `_is_mutable_value`) -> 区間をまたぐ状態にならない理由。どれも `staticmethod(<関数>)` (呼び出しなので「可変」と判定される)。
    EXPECTED_MUTABLE_LOOKING = {
        ("alaya.py", "AlayaStore", "_default_imprint_log_state"):
            "`staticmethod(<モジュール関数>)`。既定の状態を返す純関数をクラスから呼べるようにする包みで、入れ物ではない (呼ぶたびに新しい物を返す)",
        ("alaya.py", "AlayaStore", "_default_state"): "同上 (呼ぶたびに新しい既定の state を返す)",
        ("ledger.py", "LedgerStore", "_default_meta"): "同上 (呼ぶたびに新しい既定の meta)",
        ("ledger.py", "LedgerStore", "_normalize_row"): "同上 (行を整える純関数。引数を変えず新しい行を返す)",
        ("manas.py", "ManasStore", "_default_state"): "同上 (呼ぶたびに新しい既定の state)",
    }

    def test_class_list_is_exactly_the_expected_one(self):
        found = [(rel, name) for rel in _py_files() for name in _class_names_src(_raiya_src(rel))]
        self.assertEqual(sorted(found), sorted(self.EXPECTED_CLASSES))

    def test_class_body_bindings_are_exactly_the_expected_ones(self):
        found = {}
        for rel in _py_files():
            rows = _class_body_rows_src(_raiya_src(rel))
            if rows:
                found[rel] = rows
        self.assertEqual(found, {rel: sorted(rows) for rel, rows in self.EXPECTED_ROWS.items()})

    def test_mutable_looking_class_bindings_are_exactly_the_listed_ones(self):
        found = {(rel, cls, name) for rel in _py_files() for cls, name in _mutable_class_bindings_src(_raiya_src(rel))}
        self.assertEqual(found, set(self.EXPECTED_MUTABLE_LOOKING))
        for key, reason in self.EXPECTED_MUTABLE_LOOKING.items():
            self.assertTrue(reason.strip(), key)

    def test_store_class_rows_agree_with_the_store_class_table(self):
        # V1 の EXPECTED_CLASS_BODY と二重。どちらかだけ直されたら落ちる。
        for cls, rel in TestStoreAttributesAndLoadersAreFixed.CLASS_FILES.items():
            expected = sorted("%s = %s" % (name, form) for c, name, form in self.EXPECTED_ROWS[rel] if c == cls)
            self.assertEqual(expected, sorted(TestStoreAttributesAndLoadersAreFixed.EXPECTED_CLASS_BODY[cls]), cls)

    # --- 自己確認 ---
    SRC = ('class A:\n    "doc"\n    x = 1\n    a = b = [1]\n    c, (d, e) = 1, (2, 3)\n    mt1, (mt2, mt3) = [], ([], 1)\n    f: int\n    g: list = []\n    x += 2\n'
           '    pass\n    def m(self):\n        mq = []\n    @property\n    def p(self):\n        return 1\n'
           '    async def am(self):\n        aq = []\n    ...\n    register(x)\n    if X:\n        y = {}\n    else:\n        z = []\n'
           '    try:\n        u = 1\n    except E:\n        v = []\n    finally:\n        w = {}\n'
           '    class In:\n        q = 1\n        iq = []\n'
           'def fn():\n    class L:\n        r = 1\n'
           'class N:\n    pass\n')

    def test_class_names_detector(self):
        self.assertEqual(_class_names_src(self.SRC), ["A", "A.In", "N", "fn.L"])
        self.assertEqual(_class_names_src("x = 1\n"), [])

    def test_class_body_rows_detector(self):
        rows = _class_body_rows_src(self.SRC)
        self.assertEqual(rows, sorted([
            ("A", "x", "1"), ("A", "a", "[1]"), ("A", "b", "[1]"), ("A", "c", "(1, (2, 3))"), ("A", "d", "(1, (2, 3))"), ("A", "e", "(1, (2, 3))"),
            ("A", "f", ": int"), ("A", "g", ": list = []"), ("A", "x", "+= 2"),
            ("A", "mt1", "([], ([], 1))"), ("A", "mt2", "([], ([], 1))"), ("A", "mt3", "([], ([], 1))"),
            ("A", "<文>", "Expr"), ("A", "<文>", "Expr"), ("A", "<文>", "If"), ("A", "y", "{}"), ("A", "z", "[]"),
            ("A", "<文>", "Try"), ("A", "u", "1"), ("A", "v", "[]"), ("A", "w", "{}"),
            ("A.In", "q", "1"), ("A.In", "iq", "[]"), ("fn.L", "r", "1"),
        ]))
        # `c, (d, e) = 1, (2, 3)` の値は右辺の字面 (組は括弧つき) のまま (名前ごとに分けない)。
        self.assertEqual(_class_body_rows_src("class A:\n    c, (d, e) = 1, (2, 3)\n"),
                         [("A", "c", "(1, (2, 3))"), ("A", "d", "(1, (2, 3))"), ("A", "e", "(1, (2, 3))")])

    def test_mutable_class_bindings_detector(self):
        # def・async def の中 (`mq`・`aq`) と入れ子のクラスの中 (`A.In` の `iq` は A.In の行) は外側の行に入れない。
        self.assertEqual(_mutable_class_bindings_src(self.SRC), [
            ("A", "a"), ("A", "b"), ("A", "g"), ("A", "mt1"), ("A", "mt2"), ("A", "mt3"), ("A", "v"), ("A", "w"), ("A", "y"), ("A", "z"),
            ("A.In", "iq")])
        src = "class A:\n    a = staticmethod(f)\n    b = (1, 2)\n    c: int\n    d: dict = {}\n    e = frozenset()\n    f += [1]\n"
        self.assertEqual(_mutable_class_bindings_src(src), [("A", "a"), ("A", "d"), ("A", "f")])


# --- (c) state dir のファイルへの触れ方 ---
class TestPersistentFileAccessIsFixed(unittest.TestCase):
    # E1 §3 の候補 12 (c): 利用者の裁定は「固定する」(state dir のファイルを cache に使う形を土台にする裁定でなく、等号で数えて見直す合図にする)。
    # raiya/ の全ファイルで、永続の置き場に触れうる呼び出し (組み込みの `open`・`os.open`・`os.fdopen`・`io.open`・pathlib 風の
    # `.open`/`.read_text`/`.write_text`/`.read_bytes`/`.write_bytes`・`sqlite3.connect`・`pickle.`/`shelve.`/`dbm.`/`marshal.`/`tempfile.`/`shutil.`/`importlib.` の呼び出し・
    # `json.dump`/`json.load`・`os.replace`/`os.rename`/`os.remove`/`os.unlink`・`__import__`) と、その種類の module の import を、
    # (ファイル, 関数, 呼び出しの名前, mode) -> 数 の等号の表にする。mode は読み/書きの別が字面で分かるとき (open 系の mode 引数・os.open の flags の字面。
    # 引数が無ければ `-`、定数でなければ `?`)。表の各行に「何のファイルか」と「なぜ DB の値を区間をまたいで持ち越す cache にならないか」を書く。
    # 限定 (固定の外): 動的な import (`importlib` の呼び出しは数えるが、`getattr(os, "open")`・`eval`・`exec` は見ない)・`os.path.exists`/`os.stat`/`os.listdir`/
    #   `os.makedirs`/`os.fstat` など名前の表にない呼び出し (ファイルの内容を読まない)・`subprocess` (backend.py の LLM 呼び出し)・`sys.stdin`/`sys.stdout`・
    #   `print`・標準ライブラリの中の I/O (`logging` など)・`from x import *` で入る名前 (`os`・`json` 以外)・組み込みの `open` を別の名前に束ねた別名
    #   (`f = open; f(...)`)・同じ名前の局所の関数 (`def open(...)`) は見ない。
    #   値を運ぶ形も見ない: ファイル名・リンクの先・mtime (`os.listdir`・`os.symlink`/`os.readlink`・`os.utime`/`os.stat`)・`os.read`/`os.write` (fd への読み書き)・
    #   `mmap`・`zipfile`・`urlopen('file://…')`・`os.truncate`。
    # 区間の中で走るコード (engine・alaya・manas・ledger・storage) から DB 以外のファイルを読む所: engine.py の `_log_check` (hooks.log の末尾を読む。
    #   `audit()` の `_read_locked` の op から呼ばれ、台帳の最終 id との照合の結果 (str) を返すだけで何も残さない) と、engine.py の `_inject_dispositions`/
    #   `resolve_state_dir` が呼ぶ `config.get()` が config.yaml を読む (`config._memo` に 1 プロセス 1 回覚える。設定の値で、DB の値ではない)。
    #   alaya・manas・ledger は 0 件。storage は raiya.db・.bak・tmp だけ。
    # 行: (数, ファイル, 理由)。
    EXPECTED_IO = {
        ("config.py", "_load", "open", "rb"): (1, "config.yaml (設定ファイル)",
            "設定の値を読むだけ (大きさの上限あり)。結果は `config._memo` に (path, source) 鍵で 1 プロセス 1 回覚える設定で、DB の値ではない。engine は `recall`・`explain_recall` の `_op` の前 (engine.py:277・770) と `resolve_state_dir` で `config.get()` 経由に呼ぶ"),
        ("debuglog.py", "level", "open", "rb"): (1, "<state_dir>/debug (debug のフラグのファイル)",
            "先頭 16 バイトを読んで debug の level (0/1/2) を決めるだけ。値は何も覚えず、DB の値でもない"),
        ("debuglog.py", "read_events", "open", "rb"): (1, "debug.log・debug.log.1",
            "`raiya-inspect debug` が読む表示用の経過ログ。読んだ行を返すだけで state に戻さない (inspect_cli の外から呼ばれない)"),
        ("debuglog.py", "_open_rotating", "os.open", "flags"): (2, "debug.log (flags = O_WRONLY|O_APPEND|O_CREAT…)",
            "書き専用の追記で開く (mode は局所変数 `flags`)。読み返さない。経過ログで DB の値を持たない"),
        ("debuglog.py", "_open_rotating", "os.replace", ""): (1, "debug.log → debug.log.1",
            "サイズ超過のときのログの回転 (書く側だけ)。DB の値でない"),
        ("engine.py", "_log_check", "open", "rb"): (1, "hooks.log (末尾だけ)",
            "【区間の中で DB 以外のファイルを読む所】`audit()` の `_read_locked` の op が呼ぶ。台帳の最終 id との照合の結果 (一致・台帳が先行など) を 1 つの str で返すだけで、"
            "戻り値は audit の出力 (`log_check`) にしか入らず、どのストアにも書かれず、次の区間へ残らない。読み取りの失敗は例外にしない"),
        ("hooks/claude_code.py", "_read_session_cache", "open", "r"): (1, "sessions/<id>.json (prompt・ts・recent のキャッシュ)",
            "hook の層 (区間の外)。`stop` が往復を台帳へ書くときに、recall が置いた prompt を取り出す。キャッシュの中身はその往復の入力と時刻で、DB から読んだ値ではない (recall は台帳を読まない)"),
        ("hooks/claude_code.py", "_read_session_cache", "json.load", ""): (1, "sessions/<id>.json", "同上 (上の open の読み)"),
        ("hooks/claude_code.py", "_read_session_cache_raw", "open", "r"): (1, "sessions/<id>.json",
            "`stop` の使用済みの印 (consumed) の読み (#16)。印は DB の値でない"),
        ("hooks/claude_code.py", "_read_session_cache_raw", "json.load", ""): (1, "sessions/<id>.json", "同上"),
        ("hooks/claude_code.py", "_prune_prior_stashes", "os.remove", ""): (1, "sessions/*.prior",
            "古い置き場を刈る (50 件を超えたら。Issue #23)。消すだけ。DB の値でない"),
        ("hooks/claude_code.py", "_put_prior_stash", "open", "w"): (1, "sessions/<id>.prior ({text, ts})",
            "飛ばした往復の assistant の言を次の stop へ渡す置き場 (Issue #23)。stdin の `last_assistant_message` を `strip_private` した写しで DB の値でない"),
        ("hooks/claude_code.py", "_put_prior_stash", "json.dump", ""): (1, "sessions/<id>.prior", "同上"),
        ("hooks/claude_code.py", "_put_prior_stash", "os.remove", ""): (1, "sessions/<id>.prior",
            "書けなかったときに途中までのファイルを消す (Issue #23)。消すだけ。DB の値でない"),
        ("hooks/claude_code.py", "_take_prior_stash", "json.load", ""): (1, "sessions/<id>.prior", "同上 (次の stop が読む)"),
        ("hooks/claude_code.py", "_take_prior_stash", "open", "r"): (1, "sessions/<id>.prior",
            "次の stop が置き場を読む (Issue #23)。中身は前の往復の stdin の写しで、DB から読んだ値ではない (recall は読まない)"),
        ("hooks/claude_code.py", "_take_prior_stash", "os.remove", ""): (1, "sessions/<id>.prior", "読んだ置き場を消す (壊れていても消す)。DB の値でない"),
        ("hooks/claude_code.py", "_read_transcript", "open", "r"): (1, "Claude Code の transcript (JSONL。raiya の外のファイル)",
            "`stop` が transcript から往復を取り出す読み (読み取り専用)。raiya の DB の値でなく、ホストが書いた会話"),
        ("hooks/claude_code.py", "_write_session_cache", "open", "w"): (1, "sessions/<id>.json",
            "recall が prompt・ts・recent を置く書き (`stop` が読む橋)。入力の写しで DB の値を持たない"),
        ("hooks/claude_code.py", "_write_session_cache", "json.dump", ""): (1, "sessions/<id>.json", "同上"),
        ("hooks/claude_code.py", "_write_session_cache_raw", "open", "w"): (1, "sessions/<id>.json", "使用済みの印を書き足す (#16)。DB の値でない"),
        ("hooks/claude_code.py", "_write_session_cache_raw", "json.dump", ""): (1, "sessions/<id>.json", "同上"),
        ("hooks/core.py", "_log", "open", "a"): (1, "hooks.log",
            "経過ログの追記だけ (書く側)。長さ・分類のみで会話本文を書かない。`audit()` の `_log_check` が末尾を照合に読む以外に読み返さない"),
        ("hooks/core.py", "_prune_sessions", "os.remove", ""): (1, "sessions/*.json",
            "古いキャッシュを刈る (50 件を超えたら)。消すだけ。DB の値でない"),
        ("hooks/core.py", "write_session_mark", "open", "w"): (1, "sessions/<id>.json ({ts} だけの印)",
            "生を進めたことの観測印 (#13 以降、life の判断には使わない)。DB の値でない"),
        ("hooks/core.py", "write_session_mark", "json.dump", ""): (1, "sessions/<id>.json", "同上"),
        ("inspect_cli.py", "", "import io", ""): (1, "(ファイルではない)",
            "`io.StringIO` (メモリ上の文字列の入れ物) のための import (inspect の `explain` が標準出力・標準エラーを集める)。ファイルに触れない"),
        ("lock.py", "StateLock.__enter__", "open", "a+"): (1, ".lock (flock の対象)",
            "flock をかけるためだけに開く。中身を読み書きしない (内容を持たない)。ロック自体は fd に付き、区間が終われば手放す"),
        ("storage.py", "", "import sqlite3", ""): (1, "raiya.db の driver", "DB への唯一の道 (section の中の接続)"),
        ("storage.py", "SqliteBackend._backup", "os.replace", ""): (1, "raiya.db.bak.tmp → raiya.db.bak",
            "consolidate が書く区間の COMMIT の後の複写 (recall 経路では走らない)。書くだけで raiya は .bak を読まない (人の復旧用)"),
        ("storage.py", "SqliteBackend._backup", "os.unlink", ""): (2, "raiya.db.bak.tmp (残骸)", "複写の失敗時・開始時に tmp を消す後始末だけ"),
        ("storage.py", "SqliteBackend._backup", "sqlite3.connect", ""): (1, "raiya.db.bak.tmp (複写先)",
            "`Connection.backup()` の宛先の接続。書く側で、区間の接続 (`_conn`) とは別。.bak は読まれない"),
        ("storage.py", "SqliteBackend._connect", "sqlite3.connect", ""): (2, "raiya.db (rw と ro の 2 通り)",
            "区間の接続 (`section`) か `_reading` の一時接続。`_conn` は区間の終わりに None へ戻る (上の表)。接続は区間の中でだけ持つ"),
        ("storage.py", "_fsync_path", "os.open", "flags"): (1, "raiya.db の tmp・.bak の tmp (O_RDONLY)",
            "fsync のためだけに開く (flags = O_RDONLY。読まない)"),
        ("storage.py", "create_db", "os.replace", ""): (1, "raiya.db.tmp-<pid> → raiya.db", "新しい DB を作るときだけ (状態が無いとき)。書く側"),
        ("storage.py", "create_db", "os.unlink", ""): (3, "raiya.db.tmp-<pid> (残骸)", "作成の失敗・開始時の後始末だけ"),
        ("storage.py", "create_db", "sqlite3.connect", ""): (1, "raiya.db.tmp-<pid>", "新しい DB を tmp に作る接続 (作成時だけ)"),
    }

    def test_persistent_file_access_is_exactly_the_listed_one(self):
        found = Counter()
        for rel in _py_files():
            found.update(_io_sites_src(rel, _raiya_src(rel)))
        self.assertEqual(dict(found), {key: n for key, (n, _, _) in self.EXPECTED_IO.items()})
        for key, (n, kind, reason) in self.EXPECTED_IO.items():
            self.assertTrue(kind.strip() and reason.strip(), key)

    def test_the_stores_read_no_other_file_than_the_database(self):
        # alaya・manas・ledger は何も読まない・書かない。storage は raiya.db 系の名前の物だけ (表の理由で確かめ済み)。
        for rel in ("alaya.py", "manas.py", "ledger.py"):
            self.assertEqual(dict(_io_sites_src(rel, _raiya_src(rel))), {}, rel)

    # --- 自己確認 ---
    def _sites(self, src):
        return dict(_io_sites_src("m.py", src))

    def test_io_names_and_modes_on_small_examples(self):
        exact = {
            "open(p)": ("open", "-"), "open(p, 'rb')": ("open", "rb"), "open(p, mode='w')": ("open", "w"), "open(p, m)": ("open", "?"), "open(p, 1)": ("open", "?"),
            "os.open(p, os.O_RDONLY)": ("os.open", "os.O_RDONLY"), "os.open(p, flags=f)": ("os.open", "f"), "os.open(p)": ("os.open", "-"),
            "os.fdopen(fd, 'a')": ("os.fdopen", "a"), "io.open(p, 'r')": ("io.open", "r"),
            "sqlite3.connect(p)": ("sqlite3.connect", ""), "os.replace(a, b)": ("os.replace", ""), "os.rename(a, b)": ("os.rename", ""),
            "os.remove(a)": ("os.remove", ""), "os.unlink(a)": ("os.unlink", ""), "json.dump(o, f)": ("json.dump", ""),
            "json.load(f)": ("json.load", ""), "__import__('x')": ("__import__", ""),
            "pickle.load(f)": ("pickle.load", ""), "shelve.open(p)": ("shelve.open", ""), "dbm.open(p)": ("dbm.open", ""),
            "marshal.dumps(o)": ("marshal.dumps", ""), "tempfile.mkstemp()": ("tempfile.mkstemp", ""),
            "shutil.copy(a, b)": ("shutil.copy", ""), "shutil.move(a, b)": ("shutil.move", ""), "importlib.import_module(n)": ("importlib.import_module", ""),
            "Path(p).open('w')": ("?.open", "w"), "Path(p).open()": ("?.open", "-"), "p.open(mode=m)": ("p.open", "?"),
            "Path(p).read_text()": ("?.read_text", ""), "p.write_text(s)": ("p.write_text", ""),
            "Path(p).read_bytes()": ("?.read_bytes", ""), "p.write_bytes(b)": ("p.write_bytes", ""),
        }
        for code, (name, mode) in exact.items():
            self.assertEqual(self._sites("def f(p):\n    %s\n" % code), {("m.py", "f", name, mode): 1}, code)

    def test_io_detector_ignores_other_calls_and_counts_scopes(self):
        src = ("def f(p, f2):\n    os.path.join(p)\n    json.loads(p)\n    json.dumps(p)\n    f2.read()\n    f2.write(p)\n    os.stat(p)\n"
               "    os.makedirs(p)\n    print(p)\n    subprocess.run(p)\n    opener(p)\n    x.reopen(p)\n")
        self.assertEqual(self._sites(src), {})
        src = "open(a)\nclass C:\n    def m(self):\n        open(b)\n        def inner():\n            open(c, 'w')\n"
        self.assertEqual(self._sites(src), {("m.py", "", "open", "-"): 1, ("m.py", "C.m", "open", "-"): 1, ("m.py", "C.m.inner", "open", "w"): 1})
        self.assertEqual(self._sites("open(a)\nopen(a)\n"), {("m.py", "", "open", "-"): 2})

    def test_io_aliases_resolve_to_the_original_names(self):
        src = ("import os as o\nimport pickle as pk\nfrom os import replace as r, open as oo\nfrom json import load\nfrom shutil import copy\n"
               "import sqlite3 as sq\n"
               "def f():\n    o.replace(a, b)\n    pk.load(f)\n    r(a, b)\n    oo(p, 0)\n    load(f)\n    copy(a, b)\n    sq.connect(p)\n")
        self.assertEqual(self._sites(src), {
            ("m.py", "", "import pickle as pk", ""): 1, ("m.py", "", "import sqlite3 as sq", ""): 1,
            ("m.py", "", "from os import replace as r", ""): 1, ("m.py", "", "from os import open as oo", ""): 1,
            ("m.py", "", "from json import load", ""): 1, ("m.py", "", "from shutil import copy", ""): 1,
            ("m.py", "f", "os.replace", ""): 2, ("m.py", "f", "pickle.load", ""): 1,
            ("m.py", "f", "os.open", "0"): 1, ("m.py", "f", "json.load", ""): 1, ("m.py", "f", "shutil.copy", ""): 1,
            ("m.py", "f", "sqlite3.connect", ""): 1,
        })

    def test_io_imports_are_counted(self):
        src = ("import pickle\nimport shelve, dbm\nimport marshal\nimport tempfile\nimport shutil\nimport sqlite3\nimport importlib\n"
               "import pathlib\nimport io\nimport os\nimport json\nimport os.path\nimport dbm.dumb\n"
               "from pickle import load\nfrom os import path\nfrom os import *\nfrom json import *\nfrom os import replace\nfrom tempfile import *\n"
               "from . import open\nfrom pathlib import Path\nfrom collections import *\n")
        self.assertEqual(self._sites(src), {
            ("m.py", "", "import pickle", ""): 1, ("m.py", "", "import shelve", ""): 1, ("m.py", "", "import dbm", ""): 1,
            ("m.py", "", "import marshal", ""): 1, ("m.py", "", "import tempfile", ""): 1, ("m.py", "", "import shutil", ""): 1,
            ("m.py", "", "import sqlite3", ""): 1, ("m.py", "", "import importlib", ""): 1, ("m.py", "", "import pathlib", ""): 1,
            ("m.py", "", "import io", ""): 1, ("m.py", "", "import dbm.dumb", ""): 1,
            ("m.py", "", "from pickle import load", ""): 1, ("m.py", "", "from os import *", ""): 1, ("m.py", "", "from json import *", ""): 1,
            ("m.py", "", "from os import replace", ""): 1, ("m.py", "", "from tempfile import *", ""): 1,
            ("m.py", "", "from pathlib import Path", ""): 1,
        })
        # 相対 import (`from .x import …`・`from ..x import …`) は数えず、別名にも使わない。
        self.assertEqual(self._sites("from .tempfile import mkstemp\nfrom ..shutil import copy\ndef f():\n    mkstemp()\n    copy()\n"), {})
        # import は関数の中でも数える (scope つき)。
        self.assertEqual(self._sites("def f():\n    import pickle\n"), {("m.py", "f", "import pickle", ""): 1})

    def test_is_io_name_boundaries(self):
        for q in ("open", "os.open", "x.open", "a.b.read_text", "pickle.dump", "shutil.rmtree", "tempfile.NamedTemporaryFile", "importlib.reload"):
            self.assertTrue(_is_io_name(q), q)
        for q in ("opened", "os.path.join", "pickled.load", "json.loads", "reopen", "mod.shutil2", "x.read", "os.stat"):
            self.assertFalse(_is_io_name(q), q)



# --- 候補 12 の検収の直し: クラスそのものを通した書き・ストアの中身を書く所・backend の右辺・os.environ への書き ---
# QA の再現: storage.py の `_load_stores` で `getattr(SqliteBackend, "_warm", None)` から `store.state["seeds"][:] = warm` と戻し、section の末尾で
# `SqliteBackend._warm = list(st.state["seeds"])` と置くと、前の区間の種子が次の区間のロードの後に戻るのに 134 本すべて通った。
# `SqliteBackend._x = …`・`type(self)._x = …`・`self.__class__._x = …`・`cls._x = …` は、base が `self` でないのに属性名がストアの物でもなく、
# V1b・(a) の外にあった。ここで (1a) クラスを通した書きを全ファイルで、(1b) storage.py がストアの属性の中身を書く所を、等号の表にする。
def _is_classy(base, class_names):
    """base が「クラスそのもの」を指す式か: クラスの名前 (Name)・`<何か>.<クラス名>` (Attribute)・`<何か>.__class__`・`type(<何か>)` の呼び出し・`cls`。"""
    if isinstance(base, ast.Name):
        return base.id in class_names or base.id == "cls"
    if isinstance(base, ast.Attribute):
        return base.attr in class_names or base.attr == "__class__"
    if isinstance(base, ast.Call):
        return isinstance(base.func, ast.Name) and base.func.id == "type"
    return False


def _classy_chain_hit(expr, class_names):
    """expr が Attribute・Subscript の連なりで、その途中に base が「クラスそのもの」の Attribute を持つか (`X._c`・`type(self)._c['k']`)。"""
    while isinstance(expr, (ast.Attribute, ast.Subscript)):
        if isinstance(expr, ast.Attribute) and _is_classy(expr.value, class_names):
            return True
        expr = expr.value
    return False


def _write_detail(node, hit):
    """node が入れ物・属性への書きなら字面 (hit(expr) は「その式の連なりが対象に当たるか」)。書きでなければ None。
    添字の代入・del・`+=` は `<連なり>[]`、属性の代入・del・`+=` は字面そのまま、変更の method 呼び出しは method の字面、
    第 1 引数の入れ物を変える関数は `<関数>(<第 1 引数>)`。"""
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)) and hit(node.value):
        return ast.unparse(node.value) + "[]"
    if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)) and hit(node.value):
        return ast.unparse(node)
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr in (_MUTATORS | _EXTRA_MUTATORS) and hit(f.value):
            return ast.unparse(f)
        if node.args and hit(node.args[0]):
            fname = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
            if fname in _MUTATING_FUNCS:
                return ast.unparse(f) + "(" + ast.unparse(node.args[0]) + ")"
    return None


def _class_attr_writes_src(rel, src, class_names):
    """(rel, 囲む関数, 字面) -> 数: 「クラスそのもの」(`_is_classy`) を base にした属性の代入・del・`+=`、その属性の入れ物の変更。
    直接の属性 (`X._x = 1`・`type(self)._x = 1`) は base が classy、入れ物 (`X._c[k] = v`・`X._c.append(x)`) は連なりの途中が classy。"""
    out = Counter()
    for node, scope in _walk_scoped(ast.parse(src)):
        detail = _write_detail(node, lambda e: _is_classy(e, class_names) or _classy_chain_hit(e, class_names))
        if detail is not None:
            out[(rel, scope, detail)] += 1
    return out


_STORE_BASE_NAMES = frozenset(("store", "st", "alaya", "manas", "ledger"))
_STORE_BASE_ATTRS = frozenset(("alaya", "manas", "ledger"))


def _is_store_ref(base):
    """base がストアを指す式か: 名前 `store`/`st`/`alaya`/`manas`/`ledger`、または `<何か>.alaya`/`.manas`/`.ledger`。"""
    return ((isinstance(base, ast.Name) and base.id in _STORE_BASE_NAMES)
            or (isinstance(base, ast.Attribute) and base.attr in _STORE_BASE_ATTRS))


def _store_chain_hit(expr, aliases=()):
    """expr が Attribute・Subscript の連なりで、その途中にストアを base にした Attribute (ストアの属性。`store.state`) を持つか。
    連なりの根が別名 (aliases: 名前の集合。`x = store.state` の x) でも同じ。"""
    while isinstance(expr, (ast.Attribute, ast.Subscript)):
        if isinstance(expr, ast.Attribute) and _is_store_ref(expr.value):
            return True
        expr = expr.value
    return isinstance(expr, ast.Name) and expr.id in aliases


def _store_contents_writes_src(rel, src):
    """(rel, 囲む関数, 字面) -> 数: ストアの属性の中身を書く式 (`store.state[k] = v`・`store.state["seeds"][:] = …`・del・`+=`・属性の属性の代入・
    変更の method・第 1 引数の入れ物を変える関数)。ストアの属性そのものの代入 (`store.state = …`。V2 の範囲) は数えない。
    `x = store.state`・`a = b = store.state` のように同じ関数の中で名前に束ねた局所の別名への書きも数える (組の代入・for の対象への束ねは見ない)。"""
    tree = ast.parse(src)
    aliases = {}
    for node, scope in _walk_scoped(tree):
        if isinstance(node, ast.Assign) and _store_chain_hit(node.value):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    aliases.setdefault(scope, set()).add(target.id)
    out = Counter()
    for node, scope in _walk_scoped(tree):
        local = aliases.get(scope, set())
        detail = _write_detail(node, lambda e: _store_chain_hit(e, local))
        if detail is not None:
            out[(rel, scope, detail)] += 1
    return out


# --- 指摘 2: backend の属性の代入の右辺 ---
def _class_self_attr_rhs_src(src, cls):
    """class cls のメソッドの中の `self.<属性>` への書きごとの (メソッド, 属性, 右辺の字面) の並び (整列)。右辺 = 代入 (`self.x = v`・`self.x: T = v`) は v の字面、
    `+=` は `+= v`、del は `<del>`、組の代入・for/with の対象など代入の直接の対象でない形は `<他の形>`。"""
    cdef = _top_level_class(ast.parse(src), cls)
    parents = _parent_map(cdef)
    out = []
    for method in cdef.body:
        if not isinstance(method, _SECTION_FUNCS):
            continue
        for n in ast.walk(method):
            if (isinstance(n, ast.Attribute) and isinstance(n.ctx, (ast.Store, ast.Del))
                    and isinstance(n.value, ast.Name) and n.value.id == "self"):
                p = parents[n]
                if isinstance(n.ctx, ast.Del):
                    rhs = "<del>"
                elif isinstance(p, ast.Assign):
                    rhs = ast.unparse(p.value)
                elif isinstance(p, ast.AnnAssign) and p.value is not None:
                    rhs = ast.unparse(p.value)
                elif isinstance(p, ast.AugAssign):
                    rhs = "+= " + ast.unparse(p.value)
                else:
                    rhs = "<他の形>"
                out.append((method.name, n.attr, rhs))
    return sorted(out)


# --- 指摘 4: os.environ への書き ---
_ENVIRON_FUNCS = frozenset(("os.putenv", "os.unsetenv"))


def _environ_writes_src(rel, src):
    """(rel, 囲む関数, 字面) -> 数: `os.environ` への書き (添字の代入・del・`+=`・変更の method・`os.putenv`・`os.unsetenv`)。
    `os.environ` は import の別名 (`import os as o`・`from os import environ`) を元の名前に直して判定する。
    `dict(os.environ)` の写しへの書き (`env = dict(os.environ); env[k] = v`) は `os.environ` 自身ではないので数えない。"""
    tree = ast.parse(src)
    mods, names = _io_aliases(tree)
    out = Counter()

    def is_environ(e):
        return _qualified_call_name(e, mods, names) == "os.environ"

    for node, scope in _walk_scoped(tree):
        detail = None
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)) and is_environ(node.value):
            detail = "os.environ[]"
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in (_MUTATORS | _EXTRA_MUTATORS) and is_environ(f.value):
                detail = "os.environ." + f.attr
            elif _qualified_call_name(f, mods, names) in _ENVIRON_FUNCS:
                detail = _qualified_call_name(f, mods, names)
        if detail is not None:
            out[(rel, scope, detail)] += 1
    return out


# --- 指摘 1a: クラスそのものを通した属性の書き ---
class TestClassAttributeWritesAreFixed(unittest.TestCase):
    # E1 §3 の候補 12 の検収の直し (中)。`SqliteBackend._warm = …`・`type(self)._x = …`・`self.__class__._x = …`・`cls._x = …` は base が self でなく、
    # 属性名もストアの物でないので V1b・(a) の外だった。raiya/ の全ファイルで、base が「クラスそのもの」(raiya/ で定義・import したクラスの名前・
    # `<何か>.<クラス名>`・`type(<何か>)`・`<何か>.__class__`・`cls`) の属性の代入・del・`+=`、その属性の入れ物の変更を数えて、許可の表と等号にする。
    # 許可の表は空: 今 raiya/ にこの書きは 1 つも無い (全ファイルを読んで確かめた)。足すときは理由を書いてここに行を足す。
    # 限定 (固定の外): `setattr(<クラス>, …)`・`getattr(<クラス>, "名前")` で値を読む形 (クラスの項目を文字列で引く)・`<クラス>.__dict__[…]`・`vars(<クラス>)`・
    #   別名の束縛 (`C = SqliteBackend; C._x = 1`)・引数で渡ったクラス (`def f(klass): klass._x = …`)・クラスの外から作る別のクラス・raiya/ の外のクラスの名前 (標準ライブラリ) は見ない。
    EXPECTED = {}
    NAMES = frozenset(("SqliteBackend", "Foo"))

    def _count(self, src):
        return _class_attr_writes_src("x.py", src, self.NAMES)

    def test_class_attribute_writes_from_methods_are_counted(self):
        bad = {
            "SqliteBackend._x = 1": "def f():\n    SqliteBackend._x = 1\n",
            "type(self)._x = 1": "class A:\n    def f(self):\n        type(self)._x = 1\n",
            "self.__class__._x = 1": "class A:\n    def f(self):\n        self.__class__._x = 1\n",
            "cls._x = 1": "class A:\n    @classmethod\n    def f(cls):\n        cls._x = 1\n",
            "del SqliteBackend._x": "def f():\n    del SqliteBackend._x\n",
            "SqliteBackend._x += 1": "def f():\n    SqliteBackend._x += 1\n",
            "SqliteBackend._c[k] = v": "def f(k, v):\n    SqliteBackend._c[k] = v\n",
            "del SqliteBackend._c[k]": "def f(k):\n    del SqliteBackend._c[k]\n",
            "SqliteBackend._c[k].append(x)": "def f(k, x):\n    SqliteBackend._c[k].append(x)\n",
            "SqliteBackend._c[a][b] = 1": "def f(a, b):\n    SqliteBackend._c[a][b] = 1\n",
            "SqliteBackend._c.appendleft(x)": "def f(x):\n    SqliteBackend._c.appendleft(x)\n",
            "type(self)._c.append(x)": "class A:\n    def f(self, x):\n        type(self)._c.append(x)\n",
            "self.__class__._c[k] = v": "class A:\n    def f(self, k, v):\n        self.__class__._c[k] = v\n",
            "mod.SqliteBackend._x = 1": "def f():\n    mod.SqliteBackend._x = 1\n",
            "SqliteBackend._c.update(d)": "def f(d):\n    SqliteBackend._c.update(d)\n",
            "heappush(SqliteBackend._c, 1)": "def f():\n    heappush(SqliteBackend._c, 1)\n",
            "heapq.heappush(SqliteBackend._c, 1)": "def f():\n    heapq.heappush(SqliteBackend._c, 1)\n",
            "next(SqliteBackend._ids)": "def f():\n    next(SqliteBackend._ids)\n",
            "SqliteBackend._c.x[0] = 1": "def f():\n    SqliteBackend._c.x[0] = 1\n",
            "async": "async def f():\n    cls._x = 1\n",
        }
        for label, src in bad.items():
            with self.subTest(label):
                self.assertEqual(sum(self._count(src).values()), 1, label)
        # 区別: 囲む関数の名前と字面が行の鍵に入る
        self.assertEqual(self._count("class A:\n    def f(self):\n        type(self)._x = 1\n"),
                         Counter({("x.py", "A.f", "type(self)._x"): 1}))
        self.assertEqual(self._count("def f(k, v):\n    SqliteBackend._c[k] = v\n"),
                         Counter({("x.py", "f", "SqliteBackend._c[]"): 1}))
        self.assertEqual(self._count("class A:\n    def f(self, x):\n        type(self)._c.append(x)\n"),
                         Counter({("x.py", "A.f", "type(self)._c.append"): 1}))
        good = {
            "self の属性": "class A:\n    def f(self):\n        self._x = 1\n",
            "読み": "def f():\n    return SqliteBackend._x, type(self)._x, cls._x, self.__class__._x\n",
            "クラス名でない名前": "def f():\n    other._x = 1\n    other._c[k] = 1\n",
            "type 以外の呼び出し": "def f():\n    g(self)._x = 1\n",
            "クラスの名前の method 呼び出し": "def f():\n    SqliteBackend.make()\n    cls.make()\n",
            "読みの method": "def f():\n    SqliteBackend._c.get(1)\n",
            "呼び出しの結果を呼ぶ": "def f():\n    g()(SqliteBackend._c)\n",
            "変えない関数": "def f():\n    len(SqliteBackend._c)\n    sorted(SqliteBackend._c)\n",
            "クラスの名前の添字の変更 method": "def f(x):\n    SqliteBackend[0].append(x)\n",
            "別の属性の入れ物": "def f(d):\n    d._x[0] = 1\n",
            "クラスの名前の代入 (束縛)": "SqliteBackend = 1\nFoo = 2\n",
        }
        for label, src in good.items():
            with self.subTest(label):
                self.assertEqual(sum(self._count(src).values()), 0, label)

    def test_class_attribute_writes_in_raiya_match_the_allowed_table(self):
        names = set()
        for rel in _py_files():
            names |= {n.rsplit(".", 1)[-1] for n in _class_names_src(_raiya_src(rel))}
        self.assertIn("SqliteBackend", names)
        self.assertIn("MemoryEngine", names)
        got = Counter()
        for rel in _py_files():
            got += _class_attr_writes_src(rel, _raiya_src(rel), names)
        self.assertEqual(dict(got), self.EXPECTED)


# --- 軽い 1 (再検収): import で束ねたモジュールの属性への書き ---
def _imported_module_names(tree):
    """ファイルのどこかの import が束ねるモジュールの名前の集合: `import x`・`import a.b` (束ねるのは `a`)・`import a.b as x`・
    `from . import x`・`from .. import x as y`・`from raiya import x` (module が無いか `raiya` の from-import は名前がモジュール)。"""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                out.add(a.asname or a.name.split(".")[0])
        elif isinstance(n, ast.ImportFrom) and (n.module is None or n.module == "raiya"):
            for a in n.names:
                out.add(a.asname or a.name)
    return out


def _imported_raiya_names(tree):
    """ファイルのどこかの from-import が束ねる、raiya の中の名前 (モジュールとは限らない: 表・クラス・関数) の集合: 相対の import (`level > 0`) と
    `raiya` / `raiya.*` からの import の名前 (asname があればそれ)。標準ライブラリからの from-import (`from os import environ`) は入れない。"""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and (n.level > 0 or n.module == "raiya" or (n.module or "").startswith("raiya.")):
            for a in n.names:
                out.add(a.asname or a.name)
    return out


def _imported_module_attr_writes_src(rel, src):
    """(rel, 囲む関数, 字面) -> 数: import で束ねたモジュールの名前 (`_imported_module_names`) と、raiya の中から from-import した名前
    (`_imported_raiya_names`) を base にした属性の代入・del・`+=`・その属性の入れ物の変更 (添字・変更の method)・`setattr(<base>, …)`・`delattr(<base>, …)`。
    名前そのものが入れ物のとき (`from .storage import _LOADERS` の `_LOADERS[k] = v`・`T.append(x)`) も数える。"""
    tree = ast.parse(src)
    modnames = _imported_module_names(tree)
    fromnames = _imported_raiya_names(tree)
    mods = modnames | fromnames

    def hit(e):
        if isinstance(e, ast.Name):
            return e.id in mods
        while isinstance(e, (ast.Attribute, ast.Subscript)):
            if isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and e.value.id in mods:
                return True
            e = e.value
        return False

    out = Counter()
    for node, scope in _walk_scoped(tree):
        detail = _write_detail(node, hit)
        if (detail is not None and isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id in modnames
                and detail == ast.unparse(node.func)):
            continue   # `os.remove(p)`・`storage.update(x)`: モジュールの関数の呼び出しで、入れ物の変更 method ではない (モジュールでない from-import した名前の `T.append(x)` は除かない)
        if detail is not None:
            out[(rel, scope, detail)] += 1
    return out


class TestImportedModuleAttributeWritesAreFixed(unittest.TestCase):
    # QA の再検収 (軽い 1): `storage._warm = list(...)` (consolidate の書く側) と `getattr(storage, "_warm")` (recall の戻す側) の組で、種子が区間をこえて運べた。
    # raiya/ の全ファイルで、import で束ねたモジュールの名前 (`import x`・`import a.b as x`・`from . import x`・`from .. import x as y`) と、raiya の中からの from-import
    # (相対の import と `raiya` / `raiya.*` から。`from .storage import _LOADERS [as L]`・`from raiya.alaya import T`) の名前を base にした属性の代入・del・`+=`・
    # その属性の入れ物の変更 (添字の代入・変更の method・第 1 引数の入れ物を変える関数)・`setattr(<base>, …)`・`delattr(<base>, …)` を数え、許可の表と等号にする。
    # from-import した名前そのものが入れ物のとき (`_LOADERS[k] = v`・`T.append(x)`) も数える (`os.remove(p)` のようなモジュールの関数の呼び出しは除くが、from-import した名前の `T.append(x)` は除かない)。
    # 標準ライブラリのモジュール (`os`・`sys`) も数える。`os.environ` の書きは TestEnvironWritesAreFixed と二重に数えるが、ここは字面ごとの行で表に載せる。
    # 数える (検出器で確かめた): `<モジュール>.__dict__[…] = v` と、sys を import したファイルの `sys.modules['a']._w = 1`。
    # 限定 (固定の外): モジュールを別の局所名に束ね直す (`m = storage; m._x = 1`)・sys を import していないファイルの `sys.modules[...]`・`importlib` 経由・標準ライブラリからの
    #   from-import (`from os import environ`。環境は TestEnvironWritesAreFixed が数える)・`getattr(<モジュール>, "名前").append(x)` で入れ物を引いて書く形 (0 件)・`vars(<モジュール>)[…] = v` は見ない。import の名前はファイル全体で 1 つの集合
    #   (関数の局所の変数が同じ名前なら誤って数える側に倒れる)。
    # 限定 (固定の外、検出器で 0 件と確かめた 2026-12-01): (C1) 他モジュールの関数が戻り値として渡す、覚えた入れ物への書き (`config.get().values[k] = v`。`config.get()` は `config._memo` に覚えた同じ `Config` を返し、`.values` は書き換えられる dict)。
    #   (P6) import / from-import した入れ物を引数で関数に渡し、その関数の中で書く形 (`_put(_LOADERS, 'warm', seeds)`、`def _put(t, k, v): t[k] = v`)。いずれも機械は見ず人が読む (TestNoStateAttachedToModulesClassesOrFunctions の「関数が返した表そのもの」の限定と同じ扱い)。
    # この固定は「見つけた形を数える網」で、区間をまたぐ置き場が無いことの全称は言わない (置き場の不在は列挙した形の範囲だけ)。
    # 許可の表: 実ファイルを数えた実数は 1 行 (`os.environ` の再帰ガード)。raiya/ の他のモジュール (`storage`・`config` など) の属性への書きは 0 件。
    EXPECTED = {
        # hooks/raiya_hook.py:387 `os.environ["RAIYA_HOOK_ACTIVE"] = "1"`。TestEnvironWritesAreFixed の同じ 1 行と同じもの (固定の "1"・プロセスごと・DB の値でない)。
        ("hooks/raiya_hook.py", "_do_consolidate", "os.environ[]"): 1,
    }

    def _count(self, src):
        return _imported_module_attr_writes_src("x.py", src)

    def test_imported_module_attribute_writes_are_counted(self):
        bad = {
            "storage._x = 1": "import storage\ndef f():\n    storage._x = 1\n",
            "del storage._x": "import storage\ndef f():\n    del storage._x\n",
            "storage._x += 1": "import storage\ndef f():\n    storage._x += 1\n",
            "storage._x: int = 1": "import storage\ndef f():\n    storage._x: int = 1\n",
            "storage._c[k] = 1": "import storage\ndef f(k):\n    storage._c[k] = 1\n",
            "storage._LOADERS[1] = f": "import storage\ndef f():\n    storage._LOADERS[1] = f\n",
            "del storage._c[k]": "import storage\ndef f(k):\n    del storage._c[k]\n",
            "storage._c.append(1)": "import storage\ndef f():\n    storage._c.append(1)\n",
            "storage._c.appendleft(1)": "import storage\ndef f():\n    storage._c.appendleft(1)\n",
            "storage._c[a].extend(x)": "import storage\ndef f(a, x):\n    storage._c[a].extend(x)\n",
            "setattr(storage, '_x', 1)": "import storage\ndef f():\n    setattr(storage, '_x', 1)\n",
            "delattr(storage, '_x')": "import storage\ndef f():\n    delattr(storage, '_x')\n",
            "from . import storage as s": "from . import storage as s\ndef f():\n    s._x = 1\n",
            "from .. import storage": "from .. import storage\ndef f():\n    storage._x = 1\n",
            "from raiya import storage": "from raiya import storage\ndef f():\n    storage._x = 1\n",
            "import a.b as x": "import a.b as x\ndef f():\n    x._x = 1\n",
            "import a.b": "import a.b\ndef f():\n    a._x = 1\n",
            "from .storage import _LOADERS": "from .storage import _LOADERS\ndef f():\n    _LOADERS['w'] = 1\n",
            "from raiya.alaya import T": "from raiya.alaya import T\ndef f():\n    T.append(1)\n",
            "from .storage import _LOADERS as L": "from .storage import _LOADERS as L\ndef f():\n    L['w'] = 1\n",
            "from-import の op の閉包の中": ("from .storage import _LOADERS\nclass E:\n    def f(self):\n        def _write():\n            _LOADERS['warm'] = list(self.alaya.state['seeds'])\n"
                                         "        return _write\n"),
            "from-import した関数の属性": "from .storage import state_status\ndef f():\n    state_status._x = 1\n",
            "heapq.heappush(storage._c, 1)": "import heapq, storage\ndef f():\n    heapq.heappush(storage._c, 1)\n",
            # `__dict__` の例は `storage._c[k] = 1` と同じ形 (添字の Store の base が `<モジュール>.<属性>`) で、検出器に dunder 専用の分岐は無い。dunder を除く変更 (`e.attr.startswith('__')` で外す) を入れるとこの例だけが落ちる (2026-12-01 確認) = `__dict__` 経由の書きを数え続けることを縛る例。
            "storage.__dict__[k] = 1": "import storage\ndef f():\n    storage.__dict__['_w'] = 1\n",
            "sys.modules[k]._w = 1": "import sys\ndef f():\n    sys.modules['a']._w = 1\n",
            "op の閉包の中": ("from . import storage\nclass E:\n    def f(self):\n        def _write():\n            storage._warm = list(self.alaya.state['seeds'])\n"
                             "        return _write\n"),
            "関数の中の import": "def f():\n    import storage\n    storage._x = 1\n",
            "os.environ[k] = v": "import os\ndef f():\n    os.environ['A'] = '1'\n",
            "async": "import storage\nasync def f():\n    storage._x = 1\n",
        }
        for label, src in bad.items():
            with self.subTest(label):
                self.assertEqual(sum(self._count(src).values()), 1, label)
        self.assertEqual(self._count("import storage\nclass A:\n    def f(self):\n        def g():\n            storage._warm = 1\n"),
                         Counter({("x.py", "A.f.g", "storage._warm"): 1}))
        self.assertEqual(self._count("import storage\ndef f(k):\n    storage._c[k] = 1\n"),
                         Counter({("x.py", "f", "storage._c[]"): 1}))
        self.assertEqual(self._count("import storage\ndef f():\n    setattr(storage, '_x', 1)\n"),
                         Counter({("x.py", "f", "setattr(storage)"): 1}))
        good = {
            "読み": "import storage\ndef f():\n    return storage.X, getattr(storage, '_x'), storage._c['k'], storage._c.get(1)\n",
            "モジュールでない名前への書き": "import storage\ndef f(other):\n    other._x = 1\n    other._c[1] = 2\n    other._c.append(1)\n",
            "モジュールの関数の呼び出し": "import storage\ndef f(x):\n    storage.f()\n    storage.g(x)\n    storage.h(x)._y = 1\n",
            "モジュールの関数が変更 method と同じ名前": "import os, storage\ndef f(p, x):\n    os.remove(p)\n    storage.update(x)\n    storage.pop(x)\n",
            "from . import したモジュールの関数が変更 method と同じ名前": "from . import storage\ndef f(x):\n    storage.update(x)\n    storage.pop(x)\n",
            "from-import した名前の読み・呼び出し": "from .storage import state_status, _LOADERS\nfrom raiya.alaya import T\ndef f(x, k):\n    state_status(x)\n    _LOADERS.get(k)\n    len(T)\n    return _LOADERS[k], T[0]\n",
            "標準ライブラリの from-import (限定)": "from os import environ\ndef f():\n    environ['A'] = '1'\n",
            "getattr で引いた入れ物 (限定)": "import storage\ndef f():\n    getattr(storage, '_c').append(1)\n",
            "モジュールの名前の束縛": "import storage\ndef f():\n    storage = 1\n    y = storage\n",
            "別の局所名への束ね直し (限定)": "import storage\ndef f():\n    m = storage\n    m._x = 1\n",
            "import していない名前": "def f():\n    storage._x = 1\n",
            "self の属性": "import storage\nclass A:\n    def f(self):\n        self._x = 1\n",
        }
        for label, src in good.items():
            with self.subTest(label):
                self.assertEqual(sum(self._count(src).values()), 0, label)

    def test_imported_module_attribute_writes_in_raiya_match_the_allowed_table(self):
        got = Counter()
        files = _py_files()
        self.assertIn("storage.py", files)
        self.assertIn("engine.py", files)
        for rel in files:
            got += _imported_module_attr_writes_src(rel, _raiya_src(rel))
        self.assertEqual(dict(got), self.EXPECTED)


# --- 指摘 1b: storage.py がストアの属性の中身を書く所 ---
class TestStorageWritesStoreContentsOnlyInLoadersAndFlushers(unittest.TestCase):
    # QA の再現: `_load_stores` で `store.state["seeds"][:] = warm` と戻し、`section` で `SqliteBackend._warm = list(...)` と持ち越す形。
    # 前半 (クラスを通した書き) は上の TestClassAttributeWritesAreFixed、後半 (ストアの属性の中身の書き) はここで固定する。
    # 数えるもの: storage.py の中の、base がストア (`store`・`st`・`alaya`・`manas`・`ledger`・`<何か>.alaya`/`.manas`/`.ledger`) の属性の連なりへの添字・属性の
    # 代入・del・`+=`・変更の method 呼び出し・第 1 引数の入れ物を変える関数、同じ関数の中で `x = store.state` と束ねた局所の別名への同じ書き。
    # ストアの属性そのものの代入 (`store.state = …`。ローダの仕事・V2) は数えない。
    # 許可の表は空: flush は `store._snap` の中身 (`snap["texts"]`・`snap["positions"]`・`snap_meta`) を 2 段の別名 (`snap = store._snap; texts = snap["texts"]`) 越しに更新する
    # (`texts[pos] = text`・`positions.append(...)`・`snap_meta[key] = text`。storage.py:493・504-526。同じ区間の差分の基準で、次のローダが作り直す) が、2 段の別名は見ない限定のため表は空。
    # ローダは `store.state` を丸ごと作り直して置く。足すときは (関数, 字面) と理由を書く。
    # `section`・`_load_stores`・`_discard`・`reload_store`・`commit_store` の中は表に書けない (区間を貫く値の置き場になる)。
    # 限定 (固定の外): `getattr(<クラス>, "名前")` でクラスの項目を文字列で引く読み・`setattr(store, …)`・別名の連鎖 (`a = store.state; b = a; b[k] = v`)・
    #   他のファイルから store の中身を書く形 (engine.py の動詞が `self.alaya.state[…]` を書くなど。V1b・V3 の範囲) は見ない。
    EXPECTED = {}
    FORBIDDEN = ("SqliteBackend.section", "SqliteBackend._load_stores", "SqliteBackend._discard",
                 "SqliteBackend.reload_store", "SqliteBackend.commit_store")

    def test_store_contents_writes_are_counted(self):
        bad = {
            "store.state[k] = v": "def f(store):\n    store.state[k] = v\n",
            "store.state['seeds'][:] = w": "def f(store, w):\n    store.state['seeds'][:] = w\n",
            "del store.state[k]": "def f(store):\n    del store.state[k]\n",
            "store.state[k] += 1": "def f(store):\n    store.state[k] += 1\n",
            "store.state.update(d)": "def f(store, d):\n    store.state.update(d)\n",
            "store.state['s'].extend(x)": "def f(store, x):\n    store.state['s'].extend(x)\n",
            "st.state['seeds'].append(x)": "def f(st, x):\n    st.state['seeds'].append(x)\n",
            "self.alaya.state[k] = v": "class A:\n    def f(self):\n        self.alaya.state[k] = v\n",
            "self.manas.log.pop()": "class A:\n    def f(self):\n        self.manas.log.pop()\n",
            "self.ledger.rows[0] = 1": "class A:\n    def f(self):\n        self.ledger.rows[0] = 1\n",
            "store.cache.x = 1": "def f(store):\n    store.cache.x = 1\n",
            "heappush(store.q, 1)": "def f(store):\n    heappush(store.q, 1)\n",
            "別名": "def f(store):\n    s = store.state\n    s['seeds'][:] = []\n",
            "別名の method": "def f(store):\n    s = store.state['seeds']\n    s.extend([1])\n",
            "alaya": "def f(alaya):\n    alaya.state['x'] = 1\n",
            "manas": "def f(manas):\n    manas.log[0] = 1\n",
            "ledger": "def f(ledger):\n    ledger.rows[0] = 1\n",
            "多重代入の別名": "def f(store):\n    a = b = store.state\n    b['x'] = 1\n",
            "多重代入の別名 (最初の代入先)": "def f(store):\n    a = b = store.state\n    a['x'] = 1\n",
            "async": "async def f(store):\n    store.state[1] = 2\n",
        }
        for label, src in bad.items():
            with self.subTest(label):
                self.assertEqual(sum(_store_contents_writes_src("x.py", src).values()), 1, label)
        self.assertEqual(_store_contents_writes_src("x.py", "class A:\n    def f(self, store):\n        store.state[k] = v\n"),
                         Counter({("x.py", "A.f", "store.state[]"): 1}))
        self.assertEqual(_store_contents_writes_src("x.py", "def f(store, x):\n    store.state['s'].extend(x)\n"),
                         Counter({("x.py", "f", "store.state['s'].extend"): 1}))
        self.assertEqual(_store_contents_writes_src("x.py", "def f(store):\n    s = store.state\n    s['a'] = 1\n"),
                         Counter({("x.py", "f", "s[]"): 1}))
        good = {
            "ストアの属性そのものの代入": "def f(store):\n    store.state = {}\n    self.alaya.state = {}\n",
            "ストアの読み": "def f(store):\n    return store.state['seeds'], store.state.get('x'), len(store.state)\n",
            "ストアでない名前": "def f(other, d):\n    other.state[k] = v\n    d['x'] = 1\n",
            "別名でない名前": "def f(store):\n    s = {}\n    s['seeds'] = 1\n    t = store.state['a']\n    t2 = 5\n    t2 += 1\n",
            "別の関数の別名": "def f(store):\n    s = store.state\n\ndef g():\n    s['x'] = 1\n",
            "ストアの method 呼び出し": "def f(store):\n    store.add(1)\n    self.alaya.add(1)\n    store.reset()\n",
            "ストアの添字の変更 method": "def f(store, x):\n    store[0].append(x)\n",
            "組の代入の対象 (別名にしない)": "def f(store):\n    a, b = store.state\n    a['x'] = 1\n",
            "名前から名前への代入": "def f(store, other):\n    u = other\n    u['x'] = 1\n",
            "ローカルの入れ物": "def f():\n    d = {}\n    d['k'] = 1\n    d.update(x)\n",
        }
        for label, src in good.items():
            with self.subTest(label):
                self.assertEqual(sum(_store_contents_writes_src("x.py", src).values()), 0, label)

    def test_storage_writes_store_contents_only_in_loaders_and_flushers(self):
        got = _store_contents_writes_src("storage.py", _raiya_src("storage.py"))
        self.assertEqual(dict(got), self.EXPECTED)
        for (rel, scope, detail) in self.EXPECTED:
            self.assertNotIn(scope, self.FORBIDDEN, (rel, scope, detail))
            self.assertRegex(scope, r"^(load_|flush_)", scope)


# --- 指摘 2: backend の属性の代入の右辺 ---
class TestBackendAttributeRightHandSidesAreFixed(unittest.TestCase):
    # (a) の `EXPECTED_ATTRS` は属性の名前と書くメソッドだけを固定していた。`self.last_read_total_changes = (total, self.alaya.state)` のように右辺を
    # 変えて DB の値を持たせ、`_load_stores` で戻す形が通った。右辺の字面を属性ごと・メソッドごとの全数の表にする (V1 の `EXPECTED_WIRING_RHS` と同じ作り)。
    # 限定 (固定の外): 右辺が呼ぶ関数・参照する名前の中身 (`AlayaStore()` が何を作るか・`conn` が何か) は見ない。組の代入・for/with の対象は `<他の形>` として行にする。
    EXPECTED = [
        # コンストラクタ: 初期値。DB の値は 1 つも入らない (引数の state_dir と固定の既定)。
        ("__init__", "_backup_requested", "False"),
        ("__init__", "_conn", "None"),
        ("__init__", "_writing", "False"),
        ("__init__", "alaya", "None"),
        ("__init__", "backup_error", "None"),
        ("__init__", "db_path", "os.path.join(state_dir, DB_NAME)"),
        ("__init__", "last_read_total_changes", "None"),
        ("__init__", "ledger", "None"),
        ("__init__", "manas", "None"),
        ("__init__", "state_dir", "state_dir"),
        ("__init__", "timing_totals", "{'sections': 0, 'load_ms': 0.0, 'flush_ms': 0.0, 'commit_ms': 0.0}"),
        ("__init__", "timings", "{}"),
        # `_backup`: 失敗の文言 (固定の字面と例外クラス名だけ。DB の値ではない)。
        ("_backup", "backup_error", "'quick_check が ok でないため raiya.db.bak を更新しません'"),
        ("_backup", "backup_error", "'raiya.db.bak の作成に失敗しました ({})'.format(type(e).__name__)"),
        # `_timing_start`: 計測の入れ物の作り直し (数値 0.0 だけ)。
        ("_timing_start", "timings", "{'load_ms': 0.0, 'flush_ms': 0.0, 'commit_ms': 0.0}"),
        # `open_stores`: 空のストアを 1 度作る (値はローダが区間ごとに入れる)。
        ("open_stores", "alaya", "AlayaStore()"),
        ("open_stores", "ledger", "LedgerStore()"),
        ("open_stores", "manas", "ManasStore()"),
        ("request_backup", "_backup_requested", "True"),
        # `section`: 入口・finally での印の戻し (None/False)、接続 `conn` の置き、書く区間の印 `write`、読む区間の `conn.total_changes` (整数 1 つ。`total`)。
        ("section", "_backup_requested", "False"),
        ("section", "_backup_requested", "False"),
        ("section", "_conn", "None"),
        ("section", "_conn", "None"),
        ("section", "_conn", "None"),
        ("section", "_conn", "None"),
        ("section", "_conn", "conn"),
        ("section", "_writing", "False"),
        ("section", "_writing", "write"),
        ("section", "backup_error", "None"),
        ("section", "last_read_total_changes", "total"),
    ]

    def test_backend_attribute_assignments_have_the_listed_right_hand_sides(self):
        got = _class_self_attr_rhs_src(_raiya_src("storage.py"), "SqliteBackend")
        self.assertEqual(got, sorted(self.EXPECTED))
        # 属性の名前の集合は (a) の表と同じ (名前を足すと両方で落ちる)
        self.assertEqual({a for _, a, _ in got}, set(TestSqliteBackendAttributesAreFixed.EXPECTED_ATTRS))

    def test_right_hand_side_reader_sees_every_form(self):
        src = ("class B:\n"
               "    def f(self, t):\n"
               "        self.a = (t, self.alaya.state)\n"
               "        self.b: int = 3\n"
               "        self.c += 1\n"
               "        del self.d\n"
               "        self.e, self.g = 1, 2\n"
               "        for self.h in x:\n"
               "            pass\n"
               "        self.i = self.j = 5\n"
               "        self.m: int\n"
               "        if X:\n"
               "            pass\n"
               "        other.k = 1\n"
               "    async def g(self):\n"
               "        self.l = 1\n"
               "    h = 3\n"
               "    if X:\n"
               "        self.q = 1\n")
        self.assertEqual(_class_self_attr_rhs_src(src, "B"), sorted([
            ("f", "a", "(t, self.alaya.state)"), ("f", "b", "3"), ("f", "c", "+= 1"), ("f", "d", "<del>"),
            ("f", "e", "<他の形>"), ("f", "g", "<他の形>"), ("f", "h", "<他の形>"), ("f", "i", "5"), ("f", "j", "5"), ("f", "m", "<他の形>"),
            ("g", "l", "1")]))
        with self.assertRaises(ValueError):
            _class_self_attr_rhs_src("class C:\n    pass\n", "B")


# --- 指摘 4: os.environ への書き ---
class TestEnvironWritesAreFixed(unittest.TestCase):
    # 環境変数はプロセスの中で区間をこえて生きる。V4 は import した名前を数えないので、`os.environ` への書きは別にここで全ファイルを数えて等号にする。
    # 数えるもの: `os.environ[k] = v`・del・`+=`・`.setdefault`・`.update`・`.pop`・`.popitem`・`.clear` などの変更の method・`os.putenv`・`os.unsetenv`
    # (`import os as o`・`from os import environ` の別名は元の名前に直す)。
    # 数えない: `dict(os.environ)` の写しへの書き (backend.py の `env = dict(os.environ); env[…] = …` は子プロセスに渡す写しで、自分の環境は変わらない)・`os.environ.get`・読み。
    # 限定 (固定の外): `os.environ` を別名に束ねて書く (`e = os.environ; e[k] = v`)・`vars(os)`・`getattr(os, "environ")`・`subprocess` で子が親に影響する形は見ない。
    EXPECTED = {
        # `raiya-hook consolidate` が `engine.consolidate()` の前に再帰ガードを立てる (子の LLM backend が pi 拡張を読み込み本番の state に書くのを止める)。
        # プロセスの寿命の間 1 を保つが、値は固定の "1" でどの区間の DB の値でもない。raiya-hook はコマンドごとに別のプロセス。
        ("hooks/raiya_hook.py", "_do_consolidate", "os.environ[]"): 1,
    }

    def test_environ_writes_are_counted(self):
        bad = {
            "os.environ[k] = v": "import os\ndef f():\n    os.environ['A'] = '1'\n",
            "del os.environ[k]": "import os\ndef f():\n    del os.environ['A']\n",
            "os.environ[k] += s": "import os\ndef f():\n    os.environ['A'] += 'x'\n",
            "move_to_end": "import os\ndef f():\n    os.environ.move_to_end('A')\n",
            "setdefault": "import os\ndef f():\n    os.environ.setdefault('A', '1')\n",
            "update": "import os\ndef f():\n    os.environ.update({'A': '1'})\n",
            "pop": "import os\ndef f():\n    os.environ.pop('A', None)\n",
            "clear": "import os\ndef f():\n    os.environ.clear()\n",
            "putenv": "import os\ndef f():\n    os.putenv('A', '1')\n",
            "unsetenv": "import os\ndef f():\n    os.unsetenv('A')\n",
            "import os as o": "import os as o\ndef f():\n    o.environ['A'] = '1'\n",
            "from os import environ": "from os import environ\ndef f():\n    environ['A'] = '1'\n",
            "from os import putenv": "from os import putenv\ndef f():\n    putenv('A', '1')\n",
            "async": "import os\nasync def f():\n    os.environ['A'] = '1'\n",
        }
        for label, src in bad.items():
            with self.subTest(label):
                self.assertEqual(sum(_environ_writes_src("x.py", src).values()), 1, label)
        self.assertEqual(_environ_writes_src("x.py", "import os\nclass A:\n    def f(self):\n        os.environ.setdefault('A', '1')\n"),
                         Counter({("x.py", "A.f", "os.environ.setdefault"): 1}))
        self.assertEqual(_environ_writes_src("x.py", "import os\ndef f():\n    os.putenv('A', '1')\n"),
                         Counter({("x.py", "f", "os.putenv"): 1}))
        good = {
            "写しへの書き (backend.py の形)": "import os\ndef f():\n    env = dict(os.environ)\n    env['A'] = '1'\n    env.update({'B': '2'})\n",
            "読み": "import os\ndef f():\n    return os.environ.get('A'), os.environ['A'], os.getenv('A'), 'A' in os.environ\n",
            "os でない environ": "def f(cfg):\n    cfg.environ['A'] = '1'\n",
            "別のモジュールの environ": "import foo\ndef f():\n    foo.environ['A'] = '1'\n",
            "os の別の method": "import os\ndef f():\n    os.getcwd()\n    os.environ.copy()\n",
            "辞書の変更": "def f(d):\n    d['A'] = 1\n    d.update(x)\n",
        }
        for label, src in good.items():
            with self.subTest(label):
                self.assertEqual(sum(_environ_writes_src("x.py", src).values()), 0, label)

    def test_environ_writes_in_raiya_match_the_table(self):
        got = Counter()
        for rel in _py_files():
            got += _environ_writes_src(rel, _raiya_src(rel))
        self.assertEqual(dict(got), self.EXPECTED)
        # backend.py は子プロセスの env の写しを書くが、数えない (os.environ 自身の書きではない)
        self.assertIn('env["RAIYA_HOOK_ACTIVE"] = "1"', _raiya_src("backend.py"))
        self.assertEqual(sum(_environ_writes_src("backend.py", _raiya_src("backend.py")).values()), 0)


if __name__ == "__main__":
    unittest.main()
