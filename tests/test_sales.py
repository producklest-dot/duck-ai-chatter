"""Selling: locked PPV goes out by itself (no approval queue) within the guardrails."""
import time

from conftest import Convo


def first_reply(env, fid="f1", text="hey"):
    c = Convo(env, fid)
    c.fan(text)
    return c


def test_ppv_sent_without_approval_in_live_mode(env):
    p = env.c.profile("p1")
    p["test_mode"] = False
    first_reply(env)
    r = env.c.send_ppv("p1", "f1", "v1", "like my curves? 😈")
    assert r["ok"] and r["price"] == 15
    assert env.om.sent[-1]["price"] == 15 and env.om.sent[-1]["media"] == ["11", "12"]
    assert "ppv_pending" not in env.c.state  # no approval queue any more
    f = env.c.fan("p1", "f1")
    assert f["offers"][-1]["item"] == "v1" and f["stage"] == "selling"
    assert f["offers"][-1]["msg_id"]  # OnlyMonster id kept for purchase matching
    assert env.c.state["stats"][time.strftime("%Y-%m-%d")]["ppv_offers"] == 1


def test_ppv_test_mode_logs_only(env):
    first_reply(env)
    r = env.c.send_ppv("p1", "f1", "v1", "for you")
    assert r["ok"] and r["test_mode"]
    assert env.om.sent == []
    assert any("TEST PPV" in l for l in env.c.logs)


def test_ppv_unknown_item_rejected(env):
    first_reply(env)
    r = env.c.send_ppv("p1", "f1", "nope", "x")
    assert r["rejected"] and "menu" in r["reason"]


def test_discount_down_to_floor_only(env):
    first_reply(env)
    assert env.c.send_ppv("p1", "f1", "v2", "special for you", price=10)["rejected"]  # floor = 60% of 35 = 21
    r = env.c.send_ppv("p1", "f1", "v2", "special for you", price=22)
    assert r["ok"] and r["price"] == 22


def test_no_stacking_unanswered_offers(env):
    c = first_reply(env)
    assert env.c.send_ppv("p1", "f1", "v1", "open me")["ok"]
    r = env.c.send_ppv("p1", "f1", "v2", "and this")
    assert r["rejected"] and "not answered" in r["reason"]
    c.fan("hmm let me think")
    assert env.c.send_ppv("p1", "f1", "v2", "this one is hotter 😈")["ok"]


def test_daily_offer_cap(env):
    c = first_reply(env)
    env.c.profile("p1")["max_offers_day"] = 2
    for item in ("v1", "v2"):
        assert env.c.send_ppv("p1", "f1", item, f"caption {item} for you")["ok"]
        c.fan("nice")
    r = env.c.send_ppv("p1", "f1", "v3", "the best one")
    assert r["rejected"] and "today" in r["reason"]


def test_bought_item_not_resold(env):
    c = first_reply(env)
    env.c.send_ppv("p1", "f1", "v1", "open it")
    env.c.fan_update("p1", "f1", {"bought": 0})
    c.fan("wow loved it")
    r = env.c.send_ppv("p1", "f1", "v1", "again?")
    assert r["rejected"] and "already bought" in r["reason"]
    assert env.c.fan("p1", "f1")["spent"] == 15


def test_financial_distress_blocks_offers_for_a_week(env):
    c = first_reply(env, text="hey")
    c.fan("honestly i'm broke this month, rent is killing me")
    assert c.in_inbox()  # bot still chats with him
    r = env.c.send_ppv("p1", "f1", "v1", "just $15")
    assert r["rejected"] and "short on money" in r["reason"]
    it = env.c.get_inbox(10, False)[0]
    assert it["sell_block"] and not it["ppv_on"]
    # a week later selling is allowed again
    env.c.fan("p1", "f1")["no_sell_until"] = time.time() - 1
    assert env.c.send_ppv("p1", "f1", "v1", "missed you, made this for you")["ok"]


def test_manual_allow_sell(env):
    c = first_reply(env, text="i lost my job")
    env.c.fan_update("p1", "f1", {"allow_sell": True})
    assert env.c.send_ppv("p1", "f1", "v1", "for you my dear")["ok"]


def test_selling_off_switch(env):
    first_reply(env)
    env.c.profile("p1")["ppv_on"] = False
    assert env.c.send_ppv("p1", "f1", "v1", "x")["rejected"]


def test_live_item_without_media_rejected(env):
    p = env.c.profile("p1")
    p["test_mode"] = False
    p["vault"].append({"id": "v9", "title": "empty", "price": 20, "media": ""})
    first_reply(env)
    r = env.c.send_ppv("p1", "f1", "v9", "x for you")
    assert r["rejected"] and "media" in r["reason"]


def test_caption_guardrails(env):
    first_reply(env)
    r = env.c.send_ppv("p1", "f1", "v1", "add my snapchat for more")
    assert r["rejected"] and "caption" in r["reason"]


def test_purchase_detected_from_chat(env):
    p = env.c.profile("p1")
    p["test_mode"] = False
    c = first_reply(env)
    env.c.send_ppv("p1", "f1", "v1", "open me")
    mid = env.om.sent[-1]
    # next poll: OnlyMonster shows our locked message as opened
    from conftest import fan_msg
    locked = fan_msg("open me", me=True, price=15, opened=True)
    locked["id"] = int(env.c.fan("p1", "f1")["offers"][-1]["msg_id"])
    items = [fan_msg("omg so hot"), locked] + c.items
    env.c.process_chat(p, "f1", items)
    f = env.c.fan("p1", "f1")
    assert f["offers"][-1]["bought"] and f["spent"] == 15
    day = time.strftime("%Y-%m-%d")
    assert env.c.state["stats"][day]["revenue"] == 15
    env.c.process_chat(p, "f1", items)  # same poll again: not counted twice
    assert env.c.fan("p1", "f1")["spent"] == 15


def test_menu_marks_bought_and_open(env):
    first_reply(env)
    env.c.send_ppv("p1", "f1", "v1", "open me")
    m = {x["id"]: x for x in env.c.menu("p1", "f1")}
    assert m["v1"]["open"] and not m["v1"]["bought"] and m["v2"]["floor"] == 21


def test_broadcast_with_ppv_skips_broke_fans(env):
    import threading
    first_reply(env, "a", "hi")
    first_reply(env, "b", "i'm broke af")
    env.c.profile("p1")["test_mode"] = True
    r = env.c.broadcast("p1", {}, "new set is out", False, "v1")
    assert r["ok"] and r["count"] == 2
    for t in threading.enumerate():
        if t is not threading.current_thread() and t.daemon:
            t.join(timeout=2)
    logs = [l for l in env.c.logs if "TEST BROADCAST" in l]
    assert any("fan a" in l for l in logs) and not any("fan b" in l for l in logs)
