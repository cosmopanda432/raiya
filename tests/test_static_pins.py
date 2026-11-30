"""静的な固定 (AST): formal-verification-e1 §1 の 7a と 2c。raiya/ のコードは読むだけで、何も実行しない。

- 7a: hooks と MCP サーバの `MemoryEngine(...)` の構築は、すべて `new_life=False` を明示する (engine の既定は True)。
- 2c: `strength` を書く式は、(ファイル, 囲む関数, 式の形) の組で数えて完全一致を固定する。許可は 3 か所:
  `AlayaStore.imprint._reinforce` の `+=` (reinforce の加算)・`AlayaStore.imprint` の `=` (supersede の数え直し)・
  `AlayaStore.imprint` の dict リテラル (新規植え付け)。代入・`del`・`pop`・`setdefault`・`update`・`dict(strength=)`・`setattr` を見る。
"""
import ast
import os
import sys
import unittest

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


if __name__ == "__main__":
    unittest.main()
