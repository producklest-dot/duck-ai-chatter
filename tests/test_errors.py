"""Error handling: OnlyMonster failures, bad data, broken files, old configs."""
import json
import time

import pytest

from conftest import Convo, fan_msg, load_chatter


def test_om_retries_429_then_succeeds(env, monkeypatch):
    seq = [(429, {}), (429, {}), (200, {"fan_ids": [1, 2]})]
    monkeypatch.setattr(env.m, "http_json", lambda *a, **k: seq.pop(0))
    monkeypatch.setattr(env.m.time, "sleep", lambda s: None)
    assert env.m.OnlyMonster("t").fans("a", 10) == [1, 2]


def test_om_get_retries_5xx_but_post_does_not_double_send(env, monkeypatch):
    calls = []

    def fake(method, *a, **k):
        calls.append(method)
        return 502, {"message": "bad gateway"}
    monkeypatch.setattr(env.m, "http_json", fake)
    monkeypatch.setattr(env.m.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError):
        env.m.OnlyMonster("t").fans("a", 10)
    assert calls.count("GET") == 4
    calls.clear()
    st, _ = env.m.OnlyMonster("t").send("a", "f", "hi")
    assert st == 502 and calls == ["POST"]


def test_restricted_words_learned_and_partial_send_recorded(env):
    env.c.profile("p1")["test_mode"] = False
    Convo(env).fan("hey")
    env.om.responses = [(200, {"id": 1}), (400, {"code": "RESTRICTED_WORDS_DETECTED", "details": {"words": ["Badword"]}})]
    r = env.c.send_reply("p1", "f1", ["hey my dear", "badword here"])
    assert r["rejected"] and r["sent"] == ["hey my dear"]
    assert "badword" in env.c.cfg["learned_restricted"]
    assert env.c.fan("p1", "f1")["chat"][-1]["text"] == "hey my dear"
    r2 = env.c.send_reply("p1", "f1", ["badword again"])
    assert r2["rejected"] and "badword" in r2["reason"]  # pre-blocked next time


def test_brain_does_not_resend_after_partial_send(env):
    env.c.profile("p1")["test_mode"] = False
    env.om.responses = [(200, {"id": 1}), (400, {"code": "RESTRICTED_WORDS_DETECTED", "details": {"words": ["zzz"]}})]
    env.llm.script = [{"action": "reply", "messages": ["hey my love", "zzz word"]}, {"action": "reply", "messages": ["how was your day?"]}]
    Convo(env).fan("hi").run_brain()
    texts = [s["text"] for s in env.om.sent]
    assert texts.count("hey my love") == 1 and texts[-1] == "how was your day?"
    assert "Already sent to him" in env.llm.calls[-1]["user"]


def test_blocked_fan_marked_dead(env):
    env.c.profile("p1")["test_mode"] = False
    Convo(env).fan("hey")
    env.om.responses = [(403, {"message": "blocked"})]
    r = env.c.send_reply("p1", "f1", ["hi my dear"])
    assert r["rejected"] and "unavailable" in r["reason"]
    assert "f1" in env.c.pstate("p1")["dead"] and "p1:f1" not in env.c.state["inbox"]


def test_om_500_on_send(env):
    env.c.profile("p1")["test_mode"] = False
    Convo(env).fan("hey")
    env.om.responses = [(500, {"message": "oops"})]
    r = env.c.send_reply("p1", "f1", ["hi my dear"])
    assert r["rejected"] and "500" in r["reason"]


def test_poll_marks_dead_chats_and_skips_junk(env):
    p = env.c.profile("p1")
    env.om.fan_list = ["a", "b", "c", 4]
    env.om.chats = {"a": RuntimeError("OnlyMonster 404 (x): gone"), "b": ["junk", None, fan_msg("hi")],
                    "c": [], "4": [dict(fan_msg("yo"), id="77")]}
    env.c.pstate("p1")["initialized"] = True
    env.c.poll_profile(env.om, p)
    assert "a" in env.c.pstate("p1")["dead"]
    assert "p1:b" in env.c.state["inbox"] and "p1:4" in env.c.state["inbox"]


def test_poll_error_is_logged_not_fatal(env):
    env.c.cfg["om_token"] = "x"
    env.om.fans = lambda aid, limit: (_ for _ in ()).throw(RuntimeError("OnlyMonster 500: down"))
    env.c.poll_all()
    assert any("500" in l for l in env.c.logs)


def test_first_poll_does_not_answer_old_messages(env):
    p = env.c.profile("p1")
    env.om.fan_list = ["a"]
    env.om.chats = {"a": [fan_msg("old message")]}
    env.c.poll_profile(env.om, p)
    assert env.c.state["inbox"] == {} and env.c.pstate("p1")["initialized"]
    env.om.chats["a"].insert(0, fan_msg("new one"))
    env.c.poll_profile(env.om, p)
    assert env.c.state["inbox"]["p1:a"]["incoming"] == "new one"


def test_corrupt_files_fall_back_to_defaults(tmp_path):
    m = load_chatter(tmp_path)
    open(m.STATE_PATH, "w").write("{not json")
    open(m.CFG_PATH, "w").write('{"profiles": "oops", "muted": null}')
    c = m.Chatter(start_loop=False)
    assert c.state["inbox"] == {} and c.cfg["profiles"] == [] and c.cfg["muted"] == []


def test_orphan_inbox_item_dropped(env):
    env.c.state["inbox"]["gone:f9"] = {"profile_id": "gone", "fan_id": "f9", "queued_at": 0}
    Convo(env).fan("hey")
    items = env.c.get_inbox(10, False)
    assert [i["fan_id"] for i in items] == ["f1"] and "gone:f9" not in env.c.state["inbox"]


def test_migration_from_safe_chat_config(tmp_path):
    m = load_chatter(tmp_path)
    json.dump({"handoff_keywords": ["meet me", "whatsapp", "phone number", "police", "suicide"],
               "blocked_words": ["tits", "ppv", "meet", "snapchat", "pussy"], "profiles": []}, open(m.CFG_PATH, "w"))
    c = m.Chatter(start_loop=False)
    assert c.cfg["handoff_keywords"] == ["police", "suicide"]
    assert c.cfg["blocked_words"] == ["meet", "snapchat"]
    assert json.load(open(m.CFG_PATH))["cfg_version"] == 2


def test_send_reply_input_validation(env):
    Convo(env).fan("hey")
    assert env.c.send_reply("p1", "f1", [])["rejected"]
    assert env.c.send_reply("p1", "f1", [1, 2])["rejected"]
    assert env.c.send_reply("p1", "f1", '["from", "json string"]')["ok"]
    env.c.mute("p1", "f1", True)
    assert "muted" in env.c.send_reply("p1", "f1", ["hi"])["reason"]


def test_live_without_voice_refused(env):
    p = env.c.profile("p1")
    p["test_mode"], p["voice"] = False, "short"
    Convo(env).fan("hey")
    assert "voice" in env.c.send_reply("p1", "f1", ["hi my dear"])["reason"]
    assert env.om.sent == []


def test_unknown_profile_raises_cleanly(env):
    with pytest.raises(ValueError):
        env.c.send_reply("nope", "f1", ["hi"])


def test_long_and_weird_input(env):
    c = Convo(env)
    c.fan("😈" * 5000 + " show tits " + "a" * 20000)
    assert c.in_inbox() and len(env.c.state["inbox"]["p1:f1"]["incoming"]) <= 2000
    c.fan("\x00\x01 <script>alert(1)</script>")
    assert c.in_inbox()


def test_handoff_when_telegram_missing(env):
    env.c.cfg["tg_token"] = ""
    env.c.handoff("p1", "f1", "test")  # no crash without Telegram
    assert env.c.fan("p1", "f1")["paused"]


def test_state_saved_is_valid_json(env):
    Convo(env).fan("hey")
    env.c.save()
    d = json.load(open(env.m.STATE_PATH))
    assert "p1:f1" in d["inbox"]
