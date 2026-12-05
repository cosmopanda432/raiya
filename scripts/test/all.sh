#!/usr/bin/env bash
# 要るもの: pip install -e ".[dev]" (pytest・pytest-xdist)。テスト自体は unittest のまま (pytest は収集して走らせるだけ)。
# worker の数は RAIYA_TEST_WORKERS (既定 4)。追加の引数はそのまま pytest へ渡る (-x・-k 名前 など)。ただし `tests` を引数の前に固定しているので、path (all.sh tests/test_x.py) では絞れず全体が走る。絞るなら -k を使う。
# tests/_audit_guard.py は worker ごとに立つ (自作の tmp の外を消す操作は並列でも拒まれ、握りつぶしても repo 直下の conftest.py がそのテストを失敗にして終了コード非 0)。
# --dist loadscope: 1 つの class・module は 1 つの worker で走る (test_entry_points の setUpClass が子プロセスで pip install -e するので、class が worker をまたがないように)。
# -p no:cacheprovider: リポジトリに .pytest_cache を書かない。PYTHONDONTWRITEBYTECODE=1: pyc を書かない。
# 時間を測る比較 (受領書・+10% の交互の対など) はここではなく 1 プロセスで走らせる。
set -euo pipefail
cd "$(dirname "$0")/../.."
exec env PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -n "${RAIYA_TEST_WORKERS:-4}" --dist loadscope -p no:cacheprovider -q tests "$@"
