"""Shared fixtures: a sandboxed Chatter (temp config/state, no network) + fakes for OnlyMonster and the LLM."""
import importlib.util
import json
import os
import sys
import threading
import time
from datetime import datetime

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

LONG_VOICE = ("Lana, 34, from Ukraine. lowercase, short lines, says 'my dear', 'hehe..', rare emoji 😈😘. "
              "Direct in sexting, sells openly: 'i sell my content here my dear'. ") * 3


def load_chatter(tmp_path):
    spec = importlib.util.spec_from_file_location(f"chatter_t{time.time_ns()}", os.path.join(HERE, "chatter.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.CFG_PATH, m.STATE_PATH, m.LOG_PATH = (str(tmp_path / n) for n in ("config.json", "state.json", "chatter.log"))
    m.CASCADE_GAP = (0, 0)
    return m


class FakeOM:
    """Records sends; scripted responses per call."""

    def __init__(self):
        self.sent = []
        self.responses = []  # list of (status, body) returned in order for send(); default (200, {"id": n})
        self.lock = threading.Lock()
        self.fan_list = []
        self.chats = {}

    def send(self, aid, chat_id, text, price=None, media=None):
        with self.lock:
            self.sent.append({"aid": aid, "fan": chat_id, "text": text, "price": price, "media": media or []})
            if self.responses:
                return self.responses.pop(0)
            return 200, {"id": 9000 + len(self.sent)}

    def fans(self, aid, limit):
        return list(self.fan_list)[:limit]

    def messages(self, aid, chat_id, limit):
        r = self.chats.get(chat_id, [])
        if isinstance(r, Exception):
            raise r
        return list(r)[:limit]


class FakeLLM:
    """Scripted brain: a list of answers (dict -> JSON, str -> raw text, Exception -> raised), or a function(system, user)."""

    def __init__(self, script=None, fn=None):
        self.script = list(script or [])
        self.fn = fn
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, system, user):
        with self.lock:
            self.calls.append({"system": system, "user": user})
            if self.fn:
                a = self.fn(system, user)
            elif self.script:
                a = self.script.pop(0)
            else:
                a = {"action": "skip", "reason": "script empty"}
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, str) else json.dumps(a)


@pytest.fixture
def env(tmp_path):
    m = load_chatter(tmp_path)
    om = FakeOM()
    m.Chatter.om = lambda self: om
    tg = []
    m.Chatter.tg = lambda self, text: tg.append(text)
    c = m.Chatter(start_loop=False)
    c.cfg["profiles"] = [{"id": "p1", "name": "Lana (TEST)", "username": "lana", "enabled": True, "test_mode": True,
                          "voice": LONG_VOICE, "ppv_on": True,
                          "vault": [{"id": "v1", "title": "Topless curves (4 photos)", "price": 15, "media": "11,12"},
                                    {"id": "v2", "title": "Naked shower video 5 min", "price": 35, "media": "13"},
                                    {"id": "v3", "title": "Toy play video 12 min", "price": 60, "media": "14,15"}],
                          "extras": [{"title": "custom photo with your name", "price": 40}]}]
    llm = FakeLLM()
    b = m.Brain(c, start=False)
    b.complete = llm
    return type("Env", (), {"m": m, "c": c, "om": om, "tg": tg, "llm": llm, "brain": b, "tmp": tmp_path})


_mid = [int(time.time() * 1000)]


def fan_msg(text, me=False, price=None, opened=False, media=0):
    _mid[0] += 1
    d = {"id": _mid[0], "text": text, "is_sent_by_me": me, "created_at": datetime.now().isoformat(), "media_count": media}
    if price:
        d["price"] = price
        d["is_opened"] = opened
    return d


class Convo:
    """Drive a chat turn by turn the way the poller does (newest-first items)."""

    def __init__(self, env, fid="f1", pid="p1"):
        self.e, self.fid, self.pid = env, fid, pid
        self.items = []

    def fan(self, text, media=0):
        it = fan_msg(text, media=media)
        self.items.insert(0, it)
        p = self.e.c.profile(self.pid)
        self.e.c.on_new(p, self.fid, list(self.items), [it])
        return self

    def run_brain(self):
        self.e.brain.tick(wait=True)
        # what the bot sent this turn goes into the chat as creator messages
        f = self.e.c.fan(self.pid, self.fid)
        for c in f.get("chat", []):
            if c.get("from") == "creator" and not c.get("_seen"):
                c["_seen"] = True
                self.items.insert(0, fan_msg(c["text"], me=True, price=c.get("price")))
        return self

    @property
    def f(self):
        return self.e.c.fan(self.pid, self.fid)

    def bot_lines(self):
        return [c["text"] for c in self.f.get("chat", []) if c.get("from") == "creator"]

    def in_inbox(self):
        return f"{self.pid}:{self.fid}" in self.e.c.state["inbox"]
