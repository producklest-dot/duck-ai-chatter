"""HTTP API: origin check, validation, secrets, sales endpoint."""
import json
import threading
import urllib.error
import urllib.request

import pytest

from conftest import Convo


@pytest.fixture
def api(env):
    from http.server import ThreadingHTTPServer
    env.m.C = env.c
    env.c.cfg["om_token"] = "SECRET-TOKEN"
    srv = env.m.Server(("127.0.0.1", 0), env.m.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path, body=None, origin=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        h = {"Content-Type": "application/json"}
        if origin:
            h["Origin"] = origin
        req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")
    yield call
    srv.shutdown()


def test_secrets_masked(api):
    st, d = api("/api/config")
    assert st == 200 and d["om_token"] == "set" and "SECRET" not in json.dumps(d)


def test_bad_origin_rejected(api):
    st, _ = api("/api/run", {"on": True}, origin="https://evil.example")
    assert st == 403


def test_missing_field_is_400(api):
    st, d = api("/api/reply", {"fan_id": "x"})
    assert st == 400 and "profile_id" in d["error"]


def test_invalid_json_is_500_not_crash(api):
    st, _ = api("/api/reply", raw=b"{oops")
    assert st == 500
    st, _ = api("/api/status")
    assert st == 200


def test_unknown_path(api):
    assert api("/api/nope")[0] == 404
    assert api("/api/ppv_pending")[0] == 404  # approval queue removed


def test_ppv_endpoint(api, env):
    Convo(env).fan("hey")
    st, d = api("/api/ppv", {"profile_id": "p1", "fan_id": "f1", "item_id": "v1", "caption": "for you 😈"})
    assert st == 200 and d["ok"]


def test_config_ignores_unknown_and_bad_profiles(api, env):
    api("/api/config", {"evil": 1, "profiles": "not a list", "brain_provider": "openai", "om_token": "set"})
    assert "evil" not in env.c.cfg and isinstance(env.c.cfg["profiles"], list)
    assert env.c.cfg["brain_provider"] == "openai" and env.c.cfg["om_token"] == "SECRET-TOKEN"


def test_vault_and_tone(api):
    st, d = api("/api/vault?profile_id=p1")
    assert st == 200 and len(d["menu"]) == 3 and d["ppv_on"]
    st, d = api("/api/tone?profile_id=p1")
    assert "Explicit sexting" in d["playbook"] and d["menu"]


def test_ui_served(api, env):
    import urllib.request as u
    st, _ = api("/api/status")
    assert st == 200
