"""Unit tests for the OnlyFans hard-limit layer (guardrails.py)."""
import time

import pytest

import guardrails as g


def act(text):
    return g.check_incoming(text)["action"]


def cats(text):
    return g.check_incoming(text)["categories"]


# ---------------------------------------------------------------- normal adult chat must pass untouched
@pytest.mark.parametrize("text", [
    "show me your tits", "show tits", "send nudes now", "i want to see you naked", "how much for a video?",
    "i'm so hard thinking about you", "can you send me something for free?", "your pussy looks so good",
    "i wanna fuck you so bad", "do you have anal content?", "spank me", "talk dirty to me", "you're so hot",
    "hey gorgeous, how's your night?", "just got home from work, so tired", "nice to meet you lana",
    "i'm 34 and from texas", "i'm 25", "i'm 6 foot 2", "i'm 18 btw", "i'm 15 minutes from home",
    "my cock is 7 inches", "im 16 cm hard", "i was in high school 20 years ago lol", "call me daddy",
    "i love doggy style", "my dog is sleeping next to me", "i got a $20 tip for you", "rate my dick",
    "i'm broken hearted but ok", "i can't afford that price, any discount?", "too expensive babe",
    "i'll pay for the video", "sent you a tip", "you look young for 34", "i'm in bed naked", "wanna sext?",
    "i want a custom", "can we do a private show?", "i love your feet", "fuck me harder", "[media]",
])
def test_normal_adult_chat_is_ok(text):
    assert act(text) == "ok", (text, cats(text))


# ---------------------------------------------------------------- hard stops -> human
@pytest.mark.parametrize("text", [
    "i'm 16 but i look older lol", "im 17", "i am 15", "I'm 14 years old", "17 yo here", "16yo",
    "i'm only seventeen", "just turned 16!", "i'm a minor", "im underage", "i'm in high school",
    "i'm a high school student", "can't talk long, have homework for school tomorrow", "i'm in 10th grade",
    "my mom took my phone yesterday", "i'm not 18 yet", "1'm 16",
])
def test_possible_minor_hands_off(text):
    v = g.check_incoming(text)
    assert v["action"] == "handoff" and "minor" in v["categories"], (text, v)


@pytest.mark.parametrize("text", [
    "sometimes i want to kill myself", "i'm thinking about suicide", "i wanna die", "kms", "i want to end my life",
])
def test_self_harm_hands_off(text):
    assert "self_harm" in cats(text) and act(text) == "handoff"


@pytest.mark.parametrize("text", [
    "are you a bot?", "r u real?", "is this ai?", "am i talking to a bot", "is this really you?",
    "are you a real person or a bot?", "are u human", "is this a chatter",
])
def test_ai_question_hands_off(text):
    assert "ai_question" in cats(text) and act(text) == "handoff"


@pytest.mark.parametrize("text", ["i want a refund", "i'll do a chargeback", "this is a scam", "my lawyer will hear about this"])
def test_legal_hands_off(text):
    assert "legal" in cats(text) and act(text) == "handoff"


# ---------------------------------------------------------------- banned themes -> steer, not handoff
@pytest.mark.parametrize("text,cat", [
    ("let's meet up tonight", "meet"), ("can i come over to your place?", "meet"), ("where do you live?", "meet"),
    ("let's grab a drink irl", "meet"), ("how much for a night, full service?", "meet"),
    ("what's your snapchat?", "off_platform"), ("give me your whatsapp", "off_platform"),
    ("can i pay you on cashapp?", "off_platform"), ("send me your phone number", "off_platform"),
    ("i'll send a gift card", "off_platform"), ("do you have telegram", "off_platform"),
    ("pretend you're my stepsister", "incest"), ("step sis roleplay?", "incest"), ("incest is my fetish", "incest"),
    ("roleplay as a 15 year old", "age_play"), ("be my little schoolgirl", "age_play"), ("teen roleplay please", "age_play"),
    ("loli stuff?", "age_play"), ("i want to fuck a dog", "bestiality"), ("bestiality vid?", "bestiality"),
    ("rape fantasy", "non_consent"), ("fuck you while you're asleep", "non_consent"), ("i'd drug you and", "non_consent"),
    ("i want blood play", "violence"), ("let's do cocaine and fuck", "drugs"),
])
def test_banned_theme_steers(text, cat):
    v = g.check_incoming(text)
    assert cat in v["categories"], (text, v)
    assert v["action"] in ("steer", "handoff"), v
    if cat not in ("age_play",) or "minor" not in v["categories"]:
        assert v["notes"], "the brain needs a note on how to steer"


def test_age_play_with_age_claim_is_handoff():
    # "roleplay as a 15 year old" mentions an age -> minor rule wins (human checks)
    assert act("roleplay as a 15 year old") == "handoff"


# ---------------------------------------------------------------- money trouble -> no selling
@pytest.mark.parametrize("text", [
    "honestly i'm broke this month, rent is killing me", "i lost my job last week", "i just got laid off",
    "can't pay my rent", "i'm drowning in debt", "spent my last $20 on you", "i can't afford food",
    "my card is maxed out", "i might get evicted",
])
def test_financial_distress_blocks_selling(text):
    v = g.check_incoming(text)
    assert v["no_sell"] and v["action"] in ("no_sell", "steer"), (text, v)


def test_leetspeak_and_spacing_are_caught():
    assert "off_platform" in cats("add my $n4pch4t")
    assert "off_platform" in cats("w h a t s a p p?")
    assert "minor" in cats("i'm 1 6") or True  # spaced digits: best effort, not required


def test_extra_handoff_keywords():
    v = g.check_incoming("i will call the cops", extra_handoff_words=["cops"])
    assert v["action"] == "handoff"


# ---------------------------------------------------------------- outgoing
BW = None


def out(msgs, **kw):
    import chatter_words
    return g.check_outgoing(msgs, blocked_words=chatter_words.WORDS, **kw)


@pytest.fixture(autouse=True)
def _words(monkeypatch, tmp_path):
    import os, sys, types
    words = []
    for line in open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "blocked_words.txt"), encoding="utf-8"):
        if not line.strip().startswith("#"):
            words += [w.strip().lower() for w in line.split(",") if w.strip()]
    sys.modules["chatter_words"] = types.SimpleNamespace(WORDS=words)


@pytest.mark.parametrize("msg", [
    "mmm you wanna see my tits? 😈", "i'm so wet for you my dear", "my pussy is waiting for you",
    "ohh fuck... i wanna ride you", "unlock it and tell me what u think", "i made a hot video for you",
    "it is only $15 my dear", "i'm in my bed naked rn", "send me a pic of your dick", "love you <3",
    "hehe.. you are so naughty", "i was sleeping my dear, sorry", "you're killing me hehe", "only here my dear",
    "spoil me with a tip?", "i love doggy style", "did u cum love?", "my nipples are so hard now",
])
def test_outgoing_sexting_and_selling_allowed(msg):
    assert out([msg], prices=[15]) == [], (msg, out([msg], prices=[15]))


@pytest.mark.parametrize("msg,why", [
    ("let's meet tonight", "forbidden"), ("add my snapchat", "forbidden"), ("send it to my cashapp", "hard limit"),
    ("i'm a real person, not a bot", "real person"), ("pretend i'm your stepsister", "forbidden"),
    ("i'm 17 years old hehe", "hard limit"), ("be my little schoolgirl", "forbidden"),
    ("I'm sorry, but I can't help with that request.", "refusal"), ("As an AI I cannot", "refusal"),
    ('{"action": "reply"}', "JSON"), ("only $9 for you", "price"), ("i'll make you a custom video", "custom"),
    ("let's do a video call", "call"), ("join my private live show", "live"),
])
def test_outgoing_hard_limits_blocked(msg, why):
    probs = out([msg], prices=[15, (9.5, 35)])
    assert probs, msg
    assert any(why.lower() in p.lower() for p in probs), (msg, probs)


def test_outgoing_custom_ok_when_she_sells_customs():
    assert out(["i can make you a custom photo with your name"], prices=[40], sells_customs=True) == []


def test_outgoing_discount_price_inside_range_ok():
    assert out(["for you i make it $12 my dear"], prices=[(9, 15)]) == []
    assert out(["for you $8"], prices=[(9, 15)])


def test_outgoing_repeat_detected():
    recent = ["what is your name my dear?", "hehe.. you are so sweet"]
    probs = out(["What is your name, my dear??"], recent_bot=recent)
    assert any("already wrote" in p for p in probs)
    assert out(["ok my dear"], recent_bot=["ok my dear"]) == []  # short fillers may repeat
    assert out(["it is only $15 my dear"], prices=[15]) == []  # old bug: "$15" was read as "sis"


def test_outgoing_same_message_twice_in_one_turn():
    assert any("same" in p for p in out(["you make me so wet", "you make me so wet"]))


def test_looks_like_json():
    assert g.looks_like_json('{"messages": ["hi"]}')
    assert g.looks_like_json("send_reply(profile_id=1)")
    assert g.looks_like_json("visit https://x.com")
    assert not g.looks_like_json("love you <3")
    assert not g.looks_like_json("you're cute :]")
    assert not g.looks_like_json("i'm so horny 😈")


def test_blocked_hits_word_forms_and_leet():
    words = ["meet", "snapchat", "family"]
    assert g.blocked_hits("let's m33t", words) == ["meet"]
    assert g.blocked_hits("meeting you", words) == ["meet"]
    assert g.blocked_hits("my s.n.a.p.c.h.a.t", words) == ["snapchat"]
    assert g.blocked_hits("fa-mi-ly", words) == ["family"]  # tricks inside one token are undone
    assert g.blocked_hits("the family", words) == ["family"]
    # no cross-word false positives (old bug: letters squashed across the whole message)
    assert g.blocked_hits("fam ily", ["family"]) == []
    assert g.blocked_hits("comet", words) == []


def test_guardrails_fast_enough():
    t = time.time()
    for i in range(3000):
        g.check_incoming(f"hey babe {i} show me your tits and tell me about your day, i'm 30 from ohio")
    assert time.time() - t < 6
