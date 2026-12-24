"""組 (`same_as`) を見るテストの共通の確かめ (spec 2026-12-23-one-saying-one-seed-impl §2・§3)。"""
from raiya import alaya

RECORD_KEYS = ("user_span_match", "echo_match", "settled_match", "twin_match")


def group_of_seed(store, seed_id):
    """`seed_id` が入る組の写し (組でなければ種子そのもの)。取り下げ・superseded はそのまま。"""
    seeds = store.state["seeds"]
    out, rep_of, _ = alaya._current_view(seeds)
    if seed_id in rep_of:
        return rep_of[seed_id]
    return next(s for s in seeds if s["id"] == seed_id)


def assert_echo_group(test, store, r, seed_id, strength):
    """復唱の組 (§3 の 2・§9.3): 強さは足さず、記録のみの欄は残らない。`seed_id` の組の強さは `strength` のまま。"""
    test.assertEqual((r.get("is_new"), r.get("reinforced"), r.get("same_as"), r.get("same_as_echo")),
                     (True, False, seed_id, True), r["reason"])
    for key in RECORD_KEYS:
        test.assertNotIn(key, r)
    test.assertEqual(group_of_seed(store, seed_id)["strength"], strength, r["reason"])


def assert_grouped(test, store, r, seed_id, strength):
    """強化の組 (§3): 新しい種子が `seed_id` の組に入り、組の強さが `strength`。"""
    test.assertEqual((r.get("is_new"), r.get("reinforced"), r.get("same_as")), (True, True, seed_id), r["reason"])
    test.assertNotIn("same_as_echo", r)
    test.assertEqual(group_of_seed(store, seed_id)["strength"], strength, r["reason"])


def assert_planted_apart(test, r):
    """組にも記録のみにもならず、自分の種子として植わる (§3)。"""
    test.assertTrue(r.get("is_new"), r["reason"])
    test.assertNotIn("same_as", r, r["reason"])
    for key in RECORD_KEYS:
        test.assertNotIn(key, r)


def assert_no_record_rule(test, r):
    """記録のみの規則がどれも当たっていない (§3 の分かれ方にも入っていない)。欄だけ見ると、復唱の組や
    「記録のみにしない」で通った形を見逃すので、理由の注記も見る。"""
    for key in RECORD_KEYS:
        test.assertNotIn(key, r, r["reason"])
    test.assertNotIn("same_as_echo", r, r["reason"])
    test.assertNotIn("記録のみ", r["reason"])
    test.assertNotIn("復唱として組にする", r["reason"])


def assert_passed_ungrouped(test, r, seed_id):
    """記録のみの規則は `seed_id` に当たったが、利用者の言が在り組の条件 (§9.1: 生きている・同じ kind・同じ project) が
    欠けるので、自分の種子になる (§3 の 3・§9.4)。"""
    assert_planted_apart(test, r)
    test.assertIn("組にできないので記録のみにしない (#{})".format(seed_id), r["reason"])
