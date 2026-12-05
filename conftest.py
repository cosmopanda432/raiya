"""pytest のときだけ読まれる (unittest は読まない)。scripts/test/all.sh の pytest-xdist 用。

tests/_audit_guard.py の終わりの検査は atexit の os._exit(1) だが、xdist の worker で起きても
controller の終了コードは変わらない。そこで、各テストの終わりに、最後に報告した件数 (`_reported`) より後に
増えた拒みがあればそのテストを失敗にする (そのテストの中に限らず、前のテストの後・setUpClass・tearDownClass・
module の import・thread で起きた分も含む)。worker の失敗はテストの report として controller に届く。
拾えないのは、worker の最後のテストの後に起きた拒みと、テストを 1 本も走らせない worker の中の拒みだけ。

置き場が repo 直下なのは、tests/ の下に置くと controller も tests の package を import して guard が立ち、
pytest 自身の basetemp の掃除 (pytest-current の link の unlink) が拒まれるため。tests の import は fixture の中でする。
"""

import pytest

_reported = 0  # ここまでの拒みの件数を報告した。次のテストの終わりで、それより後に増えた分 (setUpClass・tearDownClass・import・thread) も失敗にする。


@pytest.fixture(autouse=True)
def _fail_on_unexpected_audit_refusal():
    from tests import _audit_guard

    global _reported
    yield
    refusals = _audit_guard.refusals()
    new = refusals[_reported:]
    _reported = len(refusals)
    if new:
        raise AssertionError(
            "raiya tests audit guard: %d unexpected refusal(s) since the last report: %s"
            % (len(new), ", ".join("%s %s (thread %s)" % r for r in new))
        )
