"""Stress / load: many fans at once, concurrent brain workers, saves and HTTP traffic."""
import json
import random
import threading
import time
import urllib.request

from conftest import Convo, fan_msg


def smart_llm(system, user):
    """A fake brain that answers each fan with a unique line (so repeat checks pass)."""
    # (echoing the fan text would hit real guardrails, e.g. fan #420 -> "420" is a blocked drug word)
    words = random.sample(["mmm", "baby", "so", "hot", "wet", "now", "tell", "me", "more", "dear", "hehe", "love"], 6)
    return json.dumps({"action": "reply", "messages": [" ".join(words) + " 😈"], "heat": 6})


def test_500_fans_concurrently(env):
    env.llm.fn = smart_llm
    env.brain.pool._max_workers = 8
    p = env.c.profile("p1")
    errors = []

    def fan_worker(i):
        try:
            items = []
            for t in ("hey", "show me your tits", "you're so hot"):
                it = fan_msg(f"{t} #{i}")
                items.insert(0, it)
                env.c.on_new(p, f"fan{i}", list(items), [it])
        except Exception as e:  # pragma: no cover
            errors.append(e)

    def saver():
        for _ in range(30):
            env.c.save()
            time.sleep(0.005)

    threads = [threading.Thread(target=fan_worker, args=(i,)) for i in range(500)] + [threading.Thread(target=saver)]
    t0 = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(env.c.state["inbox"]) == 500
    # merged: three messages per fan in one inbox item
    assert env.c.state["inbox"]["p1:fan7"]["incoming"].count("#7") == 3
    rounds = 0
    while env.c.state["inbox"] and rounds < 200:
        env.brain.tick(wait=True)
        rounds += 1
    assert env.c.state["inbox"] == {}
    assert sum(1 for f in env.c.pstate("p1")["fans"].values() if f.get("turns")) == 500
    env.c.save()
    json.load(open(env.m.STATE_PATH))
    assert time.time() - t0 < 60


def test_same_fan_never_processed_twice_at_once(env):
    seen, lock, overlap = set(), threading.Lock(), []

    def slow_llm(system, user):
        key = "f1"
        with lock:
            if key in seen:
                overlap.append(1)
            seen.add(key)
        time.sleep(0.05)
        with lock:
            seen.discard(key)
        return json.dumps({"action": "reply", "messages": [f"hi {random.random()}"]})
    env.llm.fn = slow_llm
    Convo(env).fan("hey")
    ts = [threading.Thread(target=env.brain.tick) for _ in range(10)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    time.sleep(0.3)
    assert not overlap and len(env.llm.calls) == 1


def test_http_server_under_load(env):
    from http.server import ThreadingHTTPServer
    env.m.C = env.c
    srv = env.m.Server(("127.0.0.1", 0), env.m.H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    for i in range(50):
        Convo(env, f"h{i}").fan(f"hello {i}")
    fails = []

    def get(path):
        try:
            with urllib.request.urlopen(base + path, timeout=10) as r:
                json.loads(r.read())
                if r.status != 200:
                    fails.append(r.status)
        except Exception as e:
            fails.append(str(e))

    def post(i):
        body = json.dumps({"profile_id": "p1", "fan_id": f"h{i}", "messages": [f"hey you {i} 😘"]}).encode()
        req = urllib.request.Request(base + "/api/reply", data=body, method="POST", headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                if not json.loads(r.read()).get("ok"):
                    fails.append("reply not ok")
        except Exception as e:
            fails.append(str(e))

    jobs = [threading.Thread(target=get, args=(p,)) for p in ["/api/status", "/api/inbox?ui=1", "/api/config", "/api/fans?profile_id=p1"] * 50]
    jobs += [threading.Thread(target=post, args=(i,)) for i in range(50)]
    t0 = time.time()
    for j in jobs:
        j.start()
    for j in jobs:
        j.join()
    srv.shutdown()
    assert not fails, fails[:5]
    assert env.c.state["inbox"] == {}
    assert time.time() - t0 < 30


def test_guardrails_throughput():
    import guardrails as g
    texts = ["show me your tits", "i'm 34 from texas", "let's meet up", "i lost my job", "hey babe how are you"] * 2000
    t0 = time.time()
    for t in texts:
        g.check_incoming(t)
    assert time.time() - t0 < 10
