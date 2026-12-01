"""静的な固定 (AST): formal-verification-e1 §1 の 7a と 2c。raiya/ のコードは読むだけで、何も実行しない。

- 7a: hooks と MCP サーバの `MemoryEngine(...)` の構築は、すべて `new_life=False` を明示する (engine の既定は True)。
- 2c: `strength` を書く式は、(ファイル, 囲む関数, 式の形) の組で数えて完全一致を固定する。許可は 3 か所:
  `AlayaStore.imprint._reinforce` の `+=` (reinforce の加算)・`AlayaStore.imprint` の `=` (supersede の数え直し)・
  `AlayaStore.imprint` の dict リテラル (新規植え付け)。代入・`del`・`pop`・`setdefault`・`update`・`dict(strength=)`・`setattr` を見る。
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
    # (ファイル, 囲む関数, 式の形) -> 件数。alaya.py:3097 `seed["strength"] += gained` (reinforce) は imprint の入れ子関数
    # _reinforce、alaya.py:3334 `target["strength"] = gained` (supersede の数え直し) と alaya.py:3598 の新規種子の
    # dict の `"strength": gained` は AlayaStore.imprint。関数の中の別の行・別の形 (`-=`・`del`・`pop` など) は組が変わって落ちる。
    # `_hist(..., strength=...)` (alaya.py:3328) は history の項を作る呼び出しで種子の strength ではないので数えない
    # (見るのは `dict(...)`・`.update(...)`・`.setdefault`・`.pop`・`setattr` だけ)。
    EXPECTED = {
        ("alaya.py", "AlayaStore.imprint._reinforce", "AugAssign:Add"): 1,
        ("alaya.py", "AlayaStore.imprint", "Assign"): 1,
        ("alaya.py", "AlayaStore.imprint", "Dict"): 1,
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

    def test_strength_write_sites_are_exactly_the_three(self):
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
        ("alaya.py", "AlayaStore.imprint", "Assign", "decision['sansho']"): 1,
        ("alaya.py", "AlayaStore.imprint", "Assign", "sansho_class"): 2,
        ("alaya.py", "AlayaStore.imprint", "Dict", "'遍計所執'"): 1,
        ("alaya.py", "AlayaStore.imprint", "Dict", "sansho_class"): 1,
        ("alaya.py", "AlayaStore.imprint._twin_match", "Assign", "sansho_class"): 1,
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
        ('alaya.py', 'AlayaStore.imprint', 'dict(decision)'): 1,
        ('alaya.py', 'AlayaStore.imprint', 'dict(decision, spans=repointed)'): 2,
        ('alaya.py', 'AlayaStore.imprint', 'dict(proposal)'): 1,
        ('alaya.py', 'AlayaStore.imprint', 'dict(r, turn_index=first)'): 1,
        ('alaya.py', 'AlayaStore.imprint', 'dict(repointed[pos], turn_index=row)'): 1,
        ('alaya.py', 'AlayaStore.imprint', 'injected_ids.update(injected_by_turn[i])'): 1,
        ('alaya.py', '_history_entry', 'entry.update(extra)'): 1,
        ('alaya.py', '_index_relevance', 'hit.update([r for r in index.plain if r not in hit and _ascii_run_at_word_start(r, piece)])'): 1,
        ('alaya.py', '_index_relevance', 'hit.update([r for r in index.sep if r not in hit and _ascii_run_at_word_start(r, piece)])'): 1,
        ('alaya.py', '_index_relevance', 'hit.update([r for r in index.wide if r not in hit and r in piece])'): 1,
        ('alaya.py', 'plant_precheck', 'dict(spans[pair[0]], turn_index=pair[1])'): 1,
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

    def test_imprints_sansho_class_is_the_gates_decision_and_nothing_else(self):
        # imprint の `sansho_class` は 1 回だけ `decision["decision"]` から代入され、`decision` はゲート
        # (`sansho.evaluate_proposal`) の出力か、その spans だけを付け替えた写しだけ。
        tree = _tree("alaya.py")
        found = Counter()
        for node, scope in _walk_scoped(tree):
            if scope.split(".")[:2] != ["AlayaStore", "imprint"]:
                continue
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id in ("sansho_class", "decision"):
                        found[(scope, t.id, ast.unparse(node.value))] += 1
                    elif isinstance(t, (ast.Tuple, ast.List)) and any(
                            isinstance(e, ast.Name) and e.id in ("sansho_class", "decision") for e in ast.walk(t)):
                        found[(scope, "destructure", ast.unparse(node.value))] += 1
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign, ast.For, ast.NamedExpr)):
                tgt = node.target
                if any(isinstance(e, ast.Name) and e.id in ("sansho_class", "decision") for e in ast.walk(tgt)):
                    found[(scope, type(node).__name__, "")] += 1
        self.assertEqual(dict(found), {
            ("AlayaStore.imprint", "decision", "sansho.evaluate_proposal(proposal, window)"): 1,
            ("AlayaStore.imprint", "decision", "sansho.evaluate_proposal(narrowed, window)"): 1,
            ("AlayaStore.imprint", "decision", "dict(decision, spans=repointed)"): 2,
            ("AlayaStore.imprint", "sansho_class", "decision['decision']"): 1,
        })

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
        # どの区間も `with_ledger` を渡さない (既定 False = 台帳をロードも flush もしない)。
        self.assertEqual(dict(calls), {
            ("MemoryEngine.recall", "_locked", 1, ()): 1,
            ("MemoryEngine.begin_life_for_session", "_read_locked", 1, ()): 1,
            ("MemoryEngine.begin_life_for_session", "_locked", 1, ()): 1,
            ("MemoryEngine.begin_new_life", "_locked", 1, ()): 1,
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
        self.assertEqual(_call_census("_append_quarantine"), {("alaya.py", "AlayaStore.imprint", "self"): 1})
        self.assertEqual(_call_census("imprint"), {
            ("cli.py", "Agent.imprint_from_turn", "self.engine"): 1,
            ("engine.py", "MemoryEngine.consolidate._write", "self.alaya"): 1,
            ("engine.py", "MemoryEngine.imprint._op", "self.alaya"): 1,
            ("engine.py", "MemoryEngine.replace_seed._op", "self.alaya"): 1,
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
    # `_log(state_dir, message)` は任意の文字列を受ける。何を渡すかは呼ぶ所の書き方に任されているので、hooks の中の 25 か所の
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
        self.assertEqual(sum(calls.values()), 25)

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
        "record_turn": "(self, user_text, assistant_text, session_id=None, grounding_text=None, project=None, tool_refs=None)",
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


if __name__ == "__main__":
    unittest.main()
