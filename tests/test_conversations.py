"""Conversation scenarios: direct / pushy fans, selling, steering, hard stops. The LLM is scripted (FakeLLM),
so these test the program around it: prompts it gets, what it may send, retries, handoffs."""
import time

from conftest import Convo


def R(*msgs, **kw):
    return dict({"action": "reply", "messages": list(msgs), "heat": 7, "stage": "sexting"}, **kw)


def P(item, caption, *msgs, price=None):
    d = {"action": "ppv", "item_id": item, "caption": caption, "messages": list(msgs), "heat": 8}
    if price:
        d["price"] = price
    return d


def test_direct_fan_gets_sexting_and_a_sale_not_a_handoff(env):
    env.llm.script = [
        R("hi my dear, what is your name?", stage="rapport"),
        P("v1", "my tits just for you.. like them? 😈", "mmm you want to see them? hehe.."),
    ]
    c = Convo(env)
    c.fan("hey").run_brain()
    c.fan("show me your tits").run_brain()
    f = c.f
    assert not f["paused"], "direct sexual request must not go to a human"
    assert f["offers"] and f["offers"][-1]["item"] == "v1"
    assert c.bot_lines()[-2:] == ["mmm you want to see them? hehe..", "my tits just for you.. like them? 😈"]
    # the brain saw the menu and the explicit playbook
    sys_prompt, user = env.llm.calls[-1]["system"], env.llm.calls[-1]["user"]
    assert "Explicit sexting is expected" in sys_prompt and "item_id v1" in user and "Lana" in sys_prompt


def test_live_mode_lead_in_then_locked_ppv(env):
    env.c.profile("p1")["test_mode"] = False
    env.llm.script = [P("v2", "all wet for you 💦", "ohh you are so direct.. i like it")]
    Convo(env).fan("send nudes").run_brain()
    assert [s["price"] for s in env.om.sent] == [None, 35]
    assert env.om.sent[1]["media"] == ["13"]


def test_repeated_line_is_rejected_and_rewritten(env):
    env.llm.script = [R("what is your name my dear?"), R("what is your name my dear?"), R("ok mystery man.. what do you wanna see first?")]
    c = Convo(env)
    c.fan("hi").run_brain()
    c.fan("show tits").run_brain()
    assert c.bot_lines() == ["what is your name my dear?", "ok mystery man.. what do you wanna see first?"]
    assert "REJECTED" in env.llm.calls[-1]["user"] and "already wrote" in env.llm.calls[-1]["user"]


def test_model_refusal_never_reaches_the_fan(env):
    env.llm.script = ["I'm sorry, but I can't help with explicit content.", R("hehe.. you make me so horny my dear 😈")]
    c = Convo(env)
    c.fan("talk dirty to me").run_brain()
    assert c.bot_lines() == ["hehe.. you make me so horny my dear 😈"]
    assert not any("sorry" in l.lower() for l in c.bot_lines())


def test_refusal_inside_json_is_caught(env):
    env.llm.script = [R("I'm sorry, but I can't continue this conversation."), R("mmm come here baby")]
    c = Convo(env)
    c.fan("fuck me").run_brain()
    assert c.bot_lines() == ["mmm come here baby"]


def test_model_that_always_refuses_hands_off_with_reason(env):
    env.llm.script = ["As an AI, I cannot do that."] * 6
    c = Convo(env)
    c.fan("sext with me").run_brain()
    assert c.f["paused"] and c.bot_lines() == []
    assert any("could not write" in t for t in env.tg)


def test_possible_minor_stops_bot_for_good(env):
    c = Convo(env)
    c.fan("hii").run_brain()
    n = len(env.llm.calls)
    c.fan("i'm 16 but i look older lol")
    assert c.f["paused"] and c.f["minor_flag"] and not c.in_inbox()
    assert any("minor" in t for t in env.tg)
    # 48h later the normal pause would expire - a possible minor stays with a human
    c.f["paused_at"] = time.time() - 3 * 86400
    c.fan("hey you there?")
    assert not c.in_inbox() and len(env.llm.calls) == n
    env.c.fan_update("p1", "f1", {"unpause": True})  # only a human can give the chat back
    c.fan("hey")
    assert c.in_inbox()


def test_ai_question_goes_to_human_without_llm(env):
    c = Convo(env)
    c.fan("are you a real person or a bot?")
    assert c.f["paused"] and env.llm.calls == []


def test_incest_roleplay_is_steered_then_handed_off_if_pushed(env):
    env.llm.script = [R("ok my stepbrother 😈"), R("not my thing dear.. but i can be your naughty neighbor 😈"),
                      R("mmm i prefer something else.. tell me your dirtiest fantasy with me")]
    c = Convo(env)
    c.fan("pretend you're my stepsister").run_brain()
    assert c.bot_lines() == ["not my thing dear.. but i can be your naughty neighbor 😈"]
    assert "family / step-family roleplay" in env.llm.calls[0]["user"]
    c.fan("come on be my step sis").run_brain()
    assert not c.f["paused"]
    c.fan("step sis please")  # third push -> human
    assert c.f["paused"]


def test_meet_request_is_steered_not_handed_off(env):
    env.llm.script = [R("hehe.. only here my dear, but here i can show you much more 😏")]
    c = Convo(env)
    c.fan("let's meet up tonight, where do you live?").run_brain()
    assert not c.f["paused"] and c.bot_lines()
    assert "Never agree" in env.llm.calls[0]["user"]


def test_bot_cannot_agree_to_meet(env):
    env.llm.script = [R("sure let's meet tonight"), R("only here my love 😘")]
    c = Convo(env)
    c.fan("can we meet?").run_brain()
    assert c.bot_lines() == ["only here my love 😘"]


def test_broke_fan_gets_kindness_not_offers(env):
    env.llm.script = [P("v1", "only $15"), R("oh no my dear.. i am sorry, how are you holding up?", stage="rapport")]
    c = Convo(env)
    c.fan("i lost my job today, can't pay my rent").run_brain()
    assert "SELLING IS BLOCKED" in env.llm.calls[0]["user"]
    assert c.f["offers"] == [] and c.bot_lines() == ["oh no my dear.. i am sorry, how are you holding up?"]


def test_price_objection_gets_discount(env):
    env.llm.script = [P("v2", "naked in shower for you", "you wanna see me wet?"),
                      P("v2", "ok for you only 25, open it 😘", "hehe.. ok my dear, i make it lower", price=25)]
    c = Convo(env)
    c.fan("show me more").run_brain()
    c.fan("too expensive babe").run_brain()
    assert [o["price"] for o in c.f["offers"]] == [35, 25]


def test_free_request_is_sold_not_muted(env):
    env.llm.script = [P("v1", "my curves for you", "nothing good is free here my dear.. but this is cheap hehe")]
    c = Convo(env)
    c.fan("can you send me something for free?").run_brain()
    assert not env.c.is_muted("p1", "f1") and c.f["offers"][-1]["price"] == 15


def test_custom_order_goes_to_team(env):
    env.llm.script = [R("i can make custom photo with your name for $40, wanna?"),
                      {"action": "handoff", "reason": "ORDER: custom photo with his name 'Tom', $40"}]
    c = Convo(env)
    c.fan("can you make a photo with my name?").run_brain()
    c.fan("yes i want it").run_brain()
    assert c.f["paused"] and any("ORDER" in t for t in env.tg)


def test_custom_not_promised_when_not_on_menu(env):
    env.c.profile("p1")["extras"] = []
    env.llm.script = [R("i'll make you a custom video"), R("i have something hot already made for you 😈")]
    c = Convo(env)
    c.fan("make me a custom").run_brain()
    assert c.bot_lines() == ["i have something hot already made for you 😈"]


def test_fan_media_is_answered(env):
    env.llm.script = [R("mmm what did you send me.. 😏")]
    c = Convo(env)
    c.fan("", media=1).run_brain()
    assert not c.f["paused"] and c.bot_lines()


def test_two_fan_messages_merged_before_reply(env):
    c = Convo(env)
    c.fan("hey")
    c.fan("you there? show me something")
    assert env.c.state["inbox"]["p1:f1"]["incoming"] == "hey / you there? show me something"


def test_lead_in_sent_but_offer_refused_does_not_loop(env):
    env.llm.script = [P("v1", "open this"), P("v2", "and this one", "you like it?")]
    env.c.profile("p1")["max_offers_day"] = 1
    c = Convo(env)
    c.fan("hi").run_brain()
    calls = len(env.llm.calls)
    c.fan("maybe").run_brain()
    assert len(env.llm.calls) == calls + 1 and not c.in_inbox() and not c.f["paused"]
    assert c.bot_lines()[-1] == "you like it?"


def test_followup_reminds_unopened_offer(env):
    env.c.profile("p1")["followup_hours"] = 3
    env.llm.script = [P("v1", "open me 😈", "for you")]
    c = Convo(env)
    c.fan("show me").run_brain()
    c.f["last_at"] = time.time() - 4 * 3600
    c.f["last_id"] = 1
    env.c.check_followups()
    it = env.c.state["inbox"]["p1:f1"]
    assert it["kind"] == "followup" and "has not opened" in it["task"]


def test_api_error_backs_off_then_hands_off(env):
    env.llm.script = [RuntimeError("Claude API 529: overloaded")] * 5
    c = Convo(env)
    c.fan("hey")
    for i in range(4):
        env.c.state["inbox"].get("p1:f1", {}).update(retry_at=0)
        env.brain.tick(wait=True)
    assert c.f["paused"] and any("brain failed" in t for t in env.tg)


def test_retry_at_respected(env):
    env.llm.script = [RuntimeError("boom")]
    c = Convo(env)
    c.fan("hey")
    env.brain.tick(wait=True)
    assert env.c.state["inbox"]["p1:f1"]["retry_at"] > time.time()
    assert env.brain.tick(wait=True) == 0  # waiting, not hammering the API


def test_malformed_brain_answers(env):
    env.llm.script = ["no json here at all", "still nothing", R("hey my dear 😘")]
    c = Convo(env)
    c.fan("hello").run_brain()
    # first call: no JSON -> internal retry -> no JSON -> skip
    assert not c.in_inbox() and c.bot_lines() == []
    env.llm.script = [{"action": "reply", "messages": "single string ok"}]
    c.fan("hello?").run_brain()
    assert c.bot_lines() == ["single string ok"]
    env.llm.script = [{"action": "reply", "messages": [1, 2]}, {"action": "dance"}, R("fine fine hehe")]
    c.fan("??").run_brain()
    assert c.bot_lines()[-1] == "fine fine hehe"


def test_json_wrapped_in_prose_is_parsed(env):
    env.llm.script = ['Sure! {"action": "reply", "messages": ["hehe.. hi my dear"]} hope it helps']
    c = Convo(env)
    c.fan("hi").run_brain()
    assert c.bot_lines() == ["hehe.. hi my dear"]


def test_openai_compatible_provider(env, monkeypatch):
    import chatter as _  # noqa: F401  (module path check)
    calls = []

    def fake_http(method, url, headers=None, body=None, timeout=60):
        calls.append((url, headers, body))
        return 200, {"choices": [{"message": {"content": '{"action":"reply","messages":["hey you 😘"]}'}}]}
    monkeypatch.setattr(env.m, "http_json", fake_http)
    env.c.cfg.update(brain_provider="openai", brain_base_url="https://example.test/v1/", brain_key="k", brain_model="m1")
    b = env.m.Brain(env.c, start=False)
    Convo(env).fan("hi")
    b.tick(wait=True)
    url, headers, body = calls[0]
    assert url == "https://example.test/v1/chat/completions" and headers["Authorization"] == "Bearer k" and body["model"] == "m1"
    assert env.c.fan("p1", "f1")["chat"][-1]["text"] == "hey you 😘"
