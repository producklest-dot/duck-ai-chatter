#!/usr/bin/env python3
"""DUCK AI Chatter - daemon.

Polls OnlyMonster every N seconds, puts new fan messages into an inbox and serves a local web UI +
JSON API on 127.0.0.1:8796. Replies come from the built-in brain (Claude API or any OpenAI-compatible
model) or from a Claude session through the MCP server (mcp_server.py).

Sales chatter mode (v2, 2026-11-30): the bot sexts with adult fans in the model's voice and sells
vault PPV by itself, no approval queue. A small guardrail layer (guardrails.py) keeps the OnlyFans
hard limits: minors/age-play, incest, animals, non-consent, violence, drugs, meeting in person,
off-platform payments, no invented content, no selling to fans in money trouble, honest about AI.
"""
import json
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import guardrails  # noqa: E402
from guardrails import normalize_text, blocked_hits, looks_like_json, check_incoming, check_outgoing  # noqa: E402,F401
from playbook import PLAYBOOK, ANSWER_FORMAT, menu_text  # noqa: E402

CFG_PATH = os.path.join(APP_DIR, "config.json")
STATE_PATH = os.path.join(APP_DIR, "state.json")
LOG_PATH = os.path.join(APP_DIR, "chatter.log")
PORT = int(os.environ.get("DUCK_CHATTER_PORT", "8796"))

OM_BASE = "https://omapi.onlymonster.ai"
CFG_VERSION = 2
HISTORY = 20
PAUSE_HOURS = 48
DEAD_HOURS = 24
NO_SELL_DAYS = 7
CASCADE_GAP = (2, 6)
PPV_MIN, PPV_MAX = 3.0, 200.0
DEFAULT_FLOOR = 0.6          # lowest discount: 60% of the menu price
DEFAULT_MAX_OFFERS_DAY = 3   # locked offers per fan per 24 h
RECENT_BOT = 15              # bot lines checked for repeats
STAGES = ["greeting", "rapport", "flirt", "sexting", "selling", "aftercare", "chat"]
DEFAULT_HANDOFF = ["police", "underage", "refund", "chargeback", "lawyer", "kill myself", "suicide"]
OPENED_KEYS = ("is_opened", "isOpened", "opened", "is_purchased", "isPurchased", "purchased", "is_paid", "paid", "is_bought")


def now():
    return datetime.now().strftime("%H:%M:%S")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        out = dict(default)
        if isinstance(d, dict):
            out.update(d)
        return out
    except Exception:
        return dict(default)


def save_json(path, data):
    tmp = path + ".tmp"
    raw = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(raw)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def http_json(method, url, headers=None, body=None, timeout=60):
    hdrs = {"Accept": "application/json"}
    hdrs.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            try:
                return r.status, (json.loads(raw) if raw.strip() else {})
            except ValueError:
                return r.status, {"message": raw[:500]}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            d = json.loads(raw)
            return e.code, d if isinstance(d, dict) else {"message": d}
        except Exception:
            return e.code, {"message": raw[:500]}
    except Exception as e:
        return 0, {"message": str(e)}


def clean(t):
    return re.sub(r"<[^>]+>", "", str(t or "")).replace("&amp;", "&").replace("&#39;", "'").replace("&quot;", '"').strip()


def read_tone(path):
    if not path or not os.path.exists(path):
        return ""
    try:
        if path.lower().endswith(".docx"):
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
            return re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", xml)).strip()
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except (OSError, zipfile.BadZipFile, KeyError):
        return ""


def to_float(v, default=0.0):
    try:
        f = float(v)
        return f if f == f else default  # NaN guard
    except (TypeError, ValueError):
        return default


def msg_ts(m):
    try:
        return datetime.fromisoformat(str(m.get("created_at", "")).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return time.time()


def msg_id(m):
    """OnlyMonster ids are numbers; tolerate strings."""
    v = m.get("id")
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def is_opened(m):
    return any(bool(m.get(k)) for k in OPENED_KEYS)


class OnlyMonster:
    def __init__(self, token):
        self.token = token
        self._last = {}
        self._lock = threading.Lock()

    def _call(self, method, path, body=None, aid=None):
        if aid is not None:
            with self._lock:
                wait = 1.1 - (time.time() - self._last.get(aid, 0))
                self._last[aid] = time.time() + max(0, wait)
            if wait > 0:
                time.sleep(wait)
        status, data = 0, {}
        for attempt in range(4):
            status, data = http_json(method, OM_BASE + path, {"x-om-auth-token": self.token}, body)
            if status == 429 or (status >= 500 and method == "GET") or (status == 0 and method == "GET"):
                time.sleep(2 + attempt * 2)
                continue
            break
        return status, data

    def _get(self, path, aid=None):
        status, data = self._call("GET", path, aid=aid)
        if status != 200:
            raise RuntimeError(f"OnlyMonster {status} ({path.split('?')[0]}): {data.get('message', data)}")
        return data

    def accounts(self):
        return self._get("/api/v0/accounts?limit=100").get("accounts", [])

    def fans(self, aid, limit):
        return self._get(f"/api/v0/accounts/{aid}/fans?limit={limit}", aid).get("fan_ids", [])

    def messages(self, aid, chat_id, limit):
        return self._get(f"/api/v0/accounts/{aid}/chats/{chat_id}/messages?limit={limit}&order=desc", aid).get("items", [])

    def vault_folders(self, aid):
        out, off = [], 0
        while off < 500:
            items = self._get(f"/api/v0/accounts/{aid}/vault/folders?limit=10&offset={off}", aid).get("items", [])
            out += items
            if len(items) < 10:
                break
            off += 10
        return out

    def folder_medias(self, aid, folder_id, limit=50):
        out, off = [], 0
        while len(out) < limit:
            items = self._get(f"/api/v0/accounts/{aid}/vault/folders/{folder_id}/medias?limit=10&offset={off}", aid).get("items", [])
            out += items
            if len(items) < 10:
                break
            off += 10
        return out[:limit]

    def thumbnail(self, aid, media_id):
        req = urllib.request.Request(f"{OM_BASE}/api/v0/accounts/{aid}/vault/media/{media_id}/thumbnail",
                                     headers={"x-om-auth-token": self.token})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read(), r.headers.get("Content-Type", "image/jpeg")

    def send(self, aid, chat_id, text, price=None, media=None):
        body = {"text": text, "price": price, "locked_text": False, "media": media or []}
        return self._call("POST", f"/api/v0/accounts/{aid}/chats/{chat_id}/messages", body=body, aid=aid)


# --------------------------------------------------------------------------- core
class Chatter:
    def __init__(self, start_loop=True):
        self.cfg = load_json(CFG_PATH, {"om_token": "", "tg_token": "", "tg_chat": "", "poll_seconds": 60,
                                         "fans_per_cycle": 25, "muted": [], "handoff_keywords": [], "profiles": []})
        self.state = load_json(STATE_PATH, {"profiles": {}, "inbox": {}, "stats": {}})
        for k, v in (("profiles", {}), ("inbox", {}), ("stats", {})):
            if not isinstance(self.state.get(k), dict):
                self.state[k] = v
        for k, v in (("muted", []), ("profiles", []), ("handoff_keywords", [])):
            if not isinstance(self.cfg.get(k), list):
                self.cfg[k] = v
        self.lock = threading.RLock()
        self.logs = []
        self.running = False
        self.wake = threading.Event()
        self.last_poll = 0
        self.last_claude = 0
        self.next_poll = 0
        self.status = "stopped"
        self.migrate()
        if start_loop:
            threading.Thread(target=self.loop, daemon=True).start()

    def migrate(self):
        """v1 (safe-chat) -> v2 (sales chatter): drop sexual/sales words from custom lists, meet/socials stop handing off."""
        if int(self.cfg.get("cfg_version") or 1) >= CFG_VERSION:
            return
        steer_words = re.compile(r"meet|irl|phone|number|whats ?app|telegram|snap|insta|address|kik|discord", re.I)
        hk = [w for w in self.cfg.get("handoff_keywords") or [] if not steer_words.search(str(w))]
        self.cfg["handoff_keywords"] = hk
        if self.cfg.get("blocked_words"):
            allowed = set(default_blocked_words())
            self.cfg["blocked_words"] = [w for w in self.cfg["blocked_words"] if w in allowed]
        self.cfg["cfg_version"] = CFG_VERSION
        try:
            self.save_cfg()
        except OSError:
            pass

    # ---- persistence / log
    def save(self):
        with self.lock:
            raw = json.dumps(self.state, ensure_ascii=False, indent=1)
        try:
            save_json(STATE_PATH, raw)
        except OSError as e:
            self.log(f"Save error: {e}")

    def save_cfg(self):
        with self.lock:
            raw = json.dumps(self.cfg, ensure_ascii=False, indent=2)
        save_json(CFG_PATH, raw)

    def log(self, msg):
        line = f"{now()} {msg}"
        with self.lock:
            self.logs.append(line)
            self.logs = self.logs[-400:]
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(datetime.now().strftime("%Y-%m-%d ") + line + "\n")
        except OSError:
            pass

    def stat(self, k, n=1, pid=None):
        day = datetime.now().strftime("%Y-%m-%d")
        with self.lock:
            d = self.state["stats"].setdefault(day, {})
            d[k] = round(d.get(k, 0) + n, 2)
            if pid:
                dp = self.state.setdefault("stats_p", {}).setdefault(day, {}).setdefault(str(pid), {})
                dp[k] = round(dp.get(k, 0) + n, 2)

    def om(self):
        return OnlyMonster(self.cfg.get("om_token", ""))

    def profile(self, pid):
        for p in self.cfg["profiles"]:
            if str(p.get("id")) == str(pid):
                return p
        raise ValueError(f"unknown profile {pid}")

    def has_profile(self, pid):
        return any(str(p.get("id")) == str(pid) for p in self.cfg["profiles"])

    def pstate(self, pid):
        with self.lock:
            s = self.state["profiles"].setdefault(str(pid), {})
            for k, v in (("seen", {}), ("fans", {}), ("dead", {}), ("initialized", False)):
                s.setdefault(k, v)
            return s

    def fan(self, pid, fid):
        with self.lock:
            f = self.pstate(pid)["fans"].setdefault(str(fid), {})
            for k, v in (("stage", "greeting"), ("notes", ""), ("turns", 0), ("paused", False), ("paused_at", 0),
                         ("heat", 0), ("offers", []), ("strikes", {}), ("no_sell_until", 0), ("spent", 0)):
                f.setdefault(k, v if not isinstance(v, (list, dict)) else type(v)())
            return f

    def is_muted(self, pid, fid):
        return f"{pid}:{fid}" in self.cfg["muted"] or str(fid) in self.cfg["muted"]

    def is_paused(self, f):
        if f.get("minor_flag"):
            return True  # possible minor: stays with a human until someone un-pauses by hand
        return bool(f.get("paused")) and time.time() - f.get("paused_at", 0) < PAUSE_HOURS * 3600

    def handoff_words(self):
        return [str(w).lower() for w in (self.cfg.get("handoff_keywords") or DEFAULT_HANDOFF) if str(w).strip()]

    def never_words(self):
        return list(self.cfg.get("learned_restricted") or []) + list(self.cfg.get("blocked_words") or default_blocked_words())

    def tg(self, text):
        """Telegram alert in the background (never block chat handling on the network)."""
        if self.cfg.get("tg_token") and self.cfg.get("tg_chat"):
            threading.Thread(target=self._tg_send, args=(text,), daemon=True).start()

    def _tg_send(self, text):
        tok, chat = self.cfg.get("tg_token"), self.cfg.get("tg_chat")
        if not tok or not chat:
            return
        st, d = http_json("POST", f"https://api.telegram.org/bot{tok}/sendMessage", None,
                          {"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}, timeout=20)
        if st != 200:
            self.log(f"Telegram error {st}: {d.get('description', d)}")

    # ---- polling
    def loop(self):
        while True:
            if self.running and time.time() >= self.next_poll:
                try:
                    self.poll_all()
                except Exception as e:
                    self.log(f"Poll error: {e}")
                try:
                    self.check_followups()
                except Exception as e:
                    self.log(f"Follow-up error: {e}")
                self.last_poll = time.time()
                self.next_poll = time.time() + max(15, int(to_float(self.cfg.get("poll_seconds"), 60)))
                self.save()
            try:
                self.maybe_report()
            except Exception as e:
                self.log(f"Report error: {e}")
            if self.running:
                self.status = f"running - next check in {max(0, int(self.next_poll - time.time()))}s"
            self.wake.wait(1)
            self.wake.clear()

    def poll_all(self):
        if not self.cfg.get("om_token"):
            self.log("No OnlyMonster key - open Settings.")
            return
        om = self.om()
        for p in list(self.cfg["profiles"]):
            if p.get("enabled") and p.get("id") and str(p["id"]) != "demo":
                try:
                    self.poll_profile(om, p)
                except Exception as e:
                    self.log(f"[{p.get('name')}] {e}")

    def poll_profile(self, om, p):
        pid = str(p["id"])
        ps = self.pstate(pid)
        first = not ps["initialized"]
        if first:
            self.log(f"[{p['name']}] first run: remembering current chats, old messages are skipped.")
        for fid in om.fans(pid, int(to_float(self.cfg.get("fans_per_cycle"), 25))):
            fid = str(fid)
            t0 = ps["dead"].get(fid)
            if t0 and time.time() - t0 < DEAD_HOURS * 3600:
                continue
            try:
                items = om.messages(pid, fid, HISTORY)
            except RuntimeError as e:
                if " 404 " in str(e) or " 403 " in str(e):
                    with self.lock:
                        ps["dead"][fid] = time.time()
                    continue
                raise
            items = [m for m in (items or []) if isinstance(m, dict)]
            if not items:
                continue
            items.sort(key=msg_id, reverse=True)
            self.process_chat(p, fid, items, first)
        if first:
            with self.lock:
                ps["initialized"] = True

    def process_chat(self, p, fid, items, first=False):
        """items: newest first."""
        pid = str(p["id"])
        ps = self.pstate(pid)
        last = items[0]
        with self.lock:
            self.touch(pid, fid, items)
            if first:
                ps["seen"][fid] = msg_id(last)
                return
            seen = ps["seen"].get(fid)
            if seen is None:
                mine = [msg_id(m) for m in items if m.get("is_sent_by_me")]
                seen = max(mine) if mine else 0
            new = [m for m in items if msg_id(m) > seen and not m.get("is_sent_by_me")]
            ps["seen"][fid] = max(msg_id(last), seen)
        if new and not last.get("is_sent_by_me"):
            self.on_new(p, fid, items, new)

    def touch(self, pid, fid, items):
        """Remember the latest chat state for the fan card, follow-ups and purchase detection."""
        f = self.fan(pid, fid)
        last = items[0]
        f["last_id"] = msg_id(last)
        f["last_from_me"] = bool(last.get("is_sent_by_me"))
        f["last_text"] = (clean(last.get("text")) or ("[media]" if last.get("media_count") else ""))[:200]
        f["last_at"] = msg_ts(last)
        f["chat"] = [{"from": "creator" if m.get("is_sent_by_me") else "fan",
                      "text": (clean(m.get("text")) or ("[media]" if m.get("media_count") else ""))[:400],
                      "at": m.get("created_at", ""), "price": m.get("price"),
                      "opened": is_opened(m) if m.get("price") else None} for m in reversed(items[:HISTORY])]
        self.detect_purchases(pid, fid, items)

    def detect_purchases(self, pid, fid, items):
        """A locked message from us that the fan opened = a purchase. Field names in the OnlyMonster API
        are not verified yet, so several common names are accepted (OPENED_KEYS)."""
        f = self.fan(pid, fid)
        counted = f.setdefault("paid_msgs", [])
        for m in items:
            price = to_float(m.get("price"))
            if not m.get("is_sent_by_me") or price <= 0 or not is_opened(m):
                continue
            mid = str(m.get("id"))
            if mid in counted:
                continue
            counted.append(mid)
            f["paid_msgs"] = counted[-200:]
            offer = next((o for o in reversed(f["offers"]) if str(o.get("msg_id")) == mid), None) or \
                next((o for o in reversed(f["offers"]) if not o.get("bought") and abs(to_float(o.get("price")) - price) < 0.01), None)
            f["spent"] = round(to_float(f.get("spent")) + price, 2)
            if offer and not offer.get("bought"):
                offer["bought"] = True
                offer["bought_at"] = time.time()
                self.stat("purchases", 1, pid)
                self.stat("revenue", price, pid)
                self.log(f"[{pid}] fan {fid} BOUGHT {offer.get('title')} ${price:g}")

    def history_of(self, items):
        out = []
        for m in reversed(items[:HISTORY]):
            text = clean(m.get("text"))[:600]
            if m.get("media_count"):
                text = ("[media] " + text).strip()
            if to_float(m.get("price")) > 0 and m.get("is_sent_by_me"):
                text = f"[locked PPV ${to_float(m.get('price')):g} - {'BOUGHT' if is_opened(m) else 'not opened'}] {text}".strip()
            if text:
                out.append({"from": "creator" if m.get("is_sent_by_me") else "fan", "text": text, "at": m.get("created_at", "")})
        return out

    def queue(self, p, fid, kind, incoming="", history=None, task="", guard=None):
        pid = str(p["id"])
        f = self.fan(pid, fid)
        key = f"{pid}:{fid}"
        with self.lock:
            if history is None:
                history = [dict(h) for h in f.get("chat", []) if h.get("text")]
            old = self.state["inbox"].get(key)
            notes = list((guard or {}).get("notes", []))
            if old and old.get("kind") == "reply" and kind == "reply" and old.get("incoming"):
                incoming = (old["incoming"] + " / " + incoming).strip(" /")[-1500:]
                notes = list(dict.fromkeys(list(old.get("guard_notes", [])) + notes))
            self.state["inbox"][key] = {
                "profile_id": pid, "profile": p.get("name", pid), "fan_id": str(fid), "kind": kind, "task": task,
                "incoming": incoming, "history": history, "stage": f["stage"], "turns": f.get("turns", 0),
                "heat": f.get("heat", 0), "notes": f.get("notes", ""), "tags": f.get("tags", []),
                "spent": f.get("spent", 0), "guard_notes": notes, "queued_at": time.time(), "attempts": 0, "retry_at": 0}

    def on_new(self, p, fid, items, new):
        pid = str(p["id"])
        fid = str(fid)
        f = self.fan(pid, fid)
        incoming = " / ".join(clean(m.get("text")) or "[media]" for m in reversed(new))[:2000]
        self.log(f"[{p['name']}] fan {fid}: {incoming[:160]}")
        with self.lock:
            f["replied_since_offer"] = True
            if self.is_muted(pid, fid):
                self.log("   muted - skipped")
                return
            if self.is_paused(f):
                self.log("   with a human - skipped")
                return
            f["paused"] = False
            v = check_incoming(incoming, self.handoff_words())
            if v["action"] == "handoff":
                if "minor" in v["categories"]:
                    f["minor_flag"] = True
                self.do_handoff(p, fid, f"guardrail: {', '.join(v['categories'])}", incoming)
                return
            hard = [c for c in v["categories"] if c in ("age_play", "incest", "bestiality", "non_consent", "violence")]
            for c in v["categories"]:
                if c in guardrails.STEER_NOTES:
                    f["strikes"][c] = f["strikes"].get(c, 0) + 1
            pushed = [c for c in hard if f["strikes"].get(c, 0) >= guardrails.HANDOFF_STRIKES]
            if pushed:
                self.do_handoff(p, fid, f"keeps pushing a banned theme: {', '.join(pushed)}", incoming)
                return
            if v["action"] == "steer":
                self.stat("steer", 1, pid)
            if v["no_sell"]:
                f["no_sell_until"] = time.time() + NO_SELL_DAYS * 86400
                self.stat("no_sell", 1, pid)
                self.log(f"   money trouble - no offers to fan {fid} for {NO_SELL_DAYS} days")
            history = [dict(h) for h in f.get("chat", []) if h.get("text")] if pid == "demo" else self.history_of(items)
            self.queue(p, fid, "reply", incoming, history, guard=v)

    def do_handoff(self, p, fid, why, incoming=""):
        pid = str(p["id"])
        f = self.fan(pid, fid)
        with self.lock:
            f["paused"], f["paused_at"] = True, time.time()
            self.state["inbox"].pop(f"{pid}:{fid}", None)
        self.stat("handoff", 1, pid)
        self.log(f"[{p['name']}] HANDOFF fan {fid}: {why}")
        self.tg(f"{p['name']} (@{p.get('username', '')}) - fan {fid} needs a human\nWhy: {why}\n"
                f"Heat: {f.get('heat', 0)}/10 · spent ${f.get('spent', 0)}\nLast from him: {incoming[:300]}\n"
                f"Notes: {(f.get('notes') or '-')[:300]}\nhttps://onlyfans.com/my/chats/chat/{fid}")

    # ---- menu / sales helpers
    def menu(self, pid, fid=None):
        p = self.profile(pid)
        f = self.fan(pid, fid) if fid is not None else {}
        offers = f.get("offers", []) if f else []
        floor_k = to_float(p.get("discount_floor"), DEFAULT_FLOOR) or DEFAULT_FLOOR
        out = []
        for it in p.get("vault", []) or []:
            price = to_float(it.get("price"))
            if price < PPV_MIN:
                continue
            floor = max(PPV_MIN, round(to_float(it.get("min_price"), price * floor_k) or price * floor_k, 2))
            mine = [o for o in offers if str(o.get("item")) == str(it.get("id"))]
            out.append({"id": str(it.get("id")), "title": it.get("title", ""), "price": price, "floor": min(floor, price),
                        "bought": any(o.get("bought") for o in mine),
                        "open": any(not o.get("bought") for o in mine) and not f.get("replied_since_offer", True)})
        return out

    def extras(self, p):
        return [x for x in (p.get("extras") or []) if isinstance(x, dict) and x.get("title")]

    def ppv_on(self, p):
        return p.get("ppv_on", True) is not False

    def sell_block(self, pid, fid):
        """Why we may not sell to this fan right now, or ''."""
        p = self.profile(pid)
        f = self.fan(pid, fid)
        if not self.ppv_on(p):
            return "selling is off for this model"
        if f.get("no_sell_until", 0) > time.time():
            return "he told you he is short on money - no offers, just be kind"
        if self.is_muted(pid, fid) or self.is_paused(f):
            return "this fan is muted or with a human"
        return ""

    def price_ranges(self, p):
        ranges = [(m["floor"], m["price"]) for m in self.menu(p["id"])]
        ranges += [(to_float(x.get("price")), to_float(x.get("price"))) for x in self.extras(p)]
        return ranges

    def recent_bot(self, f, extra=()):
        lines = [c["text"] for c in f.get("chat", []) if c.get("from") == "creator" and c.get("text")]
        return (lines + list(extra))[-RECENT_BOT:]

    # ---- API used by brain / MCP
    def get_inbox(self, limit=10, from_claude=True, for_brain=False, exclude=()):
        if from_claude:
            self.last_claude = time.time()
        out = []
        with self.lock:
            items = sorted(self.state["inbox"].values(), key=lambda x: x.get("queued_at", 0))
            for it in items:
                pid, fid = str(it.get("profile_id")), str(it.get("fan_id"))
                key = f"{pid}:{fid}"
                if not self.has_profile(pid):
                    self.state["inbox"].pop(key, None)
                    self.log(f"inbox: dropped fan {fid} of removed model {pid}")
                    continue
                if for_brain and (key in exclude or it.get("retry_at", 0) > time.time()):
                    continue
                p = self.profile(pid)
                f = self.fan(pid, fid)
                block = self.sell_block(pid, fid)
                out.append(dict(it, kind=it.get("kind", "reply"), test_mode=bool(p.get("test_mode", True)),
                                ppv_on=not block, sell_block=block, menu=self.menu(pid, fid), extras=self.extras(p),
                                offers=f.get("offers", [])[-5:], spent=f.get("spent", 0)))
                if len(out) >= limit:
                    break
        return out

    def tone(self, pid):
        p = self.profile(pid)
        voice = (p.get("voice") or "").strip() or read_tone(p.get("tone_file", ""))
        return {"profile": p["name"], "username": p.get("username", ""), "voice": voice,
                "playbook": PLAYBOOK + "\nWords you must NEVER write (the fan may use them, you may not):\n"
                + ", ".join(self.never_words()), "menu": self.menu(pid), "extras": self.extras(p)}

    def _clean_msgs(self, messages):
        if isinstance(messages, str):
            try:
                parsed = json.loads(messages)
                messages = parsed if isinstance(parsed, list) else [messages]
            except ValueError:
                messages = [messages]
        if not isinstance(messages, list) or not all(isinstance(m, str) for m in messages):
            return None
        return [re.sub(r"\s+", " ", m).strip()[:400] for m in messages if m.strip()][:3]

    def _send_texts(self, p, pid, fid, msgs, key):
        """Send plain messages (live). Returns (sent, error_dict_or_None)."""
        sent = []
        om = self.om()
        for i, text in enumerate(msgs):
            st, d = om.send(pid, fid, text)
            if st == 400 and d.get("code") == "RESTRICTED_WORDS_DETECTED":
                words = (d.get("details") or {}).get("words", [])
                with self.lock:
                    learned = self.cfg.setdefault("learned_restricted", [])
                    new_w = [str(w).lower() for w in words if str(w).lower() not in learned]
                    learned.extend(new_w)
                if new_w:
                    self.save_cfg()
                    self.log(f"Learned OnlyFans restricted words: {new_w}")
                return sent, {"rejected": True, "sent": sent, "reason": f"OnlyFans blocked words {words}; already sent {sent}. "
                              "Send only the remaining messages, rewrite without those words."}
            if st in (403, 404):
                with self.lock:
                    self.pstate(pid)["dead"][fid] = time.time()
                    self.state["inbox"].pop(key, None)
                return sent, {"rejected": True, "sent": sent, "reason": "chat unavailable (fan blocked/unsubscribed) - skip"}
            if st not in (200, 201, 202):
                return sent, {"rejected": True, "sent": sent, "reason": f"OnlyMonster error {st}: {str(d)[:200]}"}
            sent.append(text)
            if i < len(msgs) - 1:
                time.sleep(random.uniform(*CASCADE_GAP))
        return sent, None

    def _remember_sent(self, f, msgs, price=None):
        f.setdefault("chat", []).extend({"from": "creator", "text": m, "at": datetime.now().isoformat(),
                                         **({"price": price, "opened": False} if price else {})} for m in msgs)
        f["chat"] = f["chat"][-HISTORY:]
        f["last_from_me"], f["last_at"] = True, time.time()

    def send_reply(self, pid, fid, messages, stage="", heat=0, notes="", wants_free=False, keep_inbox=False, **_ignored):
        self.last_claude = time.time()
        pid, fid = str(pid), str(fid)
        p = self.profile(pid)
        f = self.fan(pid, fid)
        key = f"{pid}:{fid}"
        if pid == "demo":
            p["test_mode"] = True
        if self.is_muted(pid, fid) or self.is_paused(f):
            with self.lock:
                self.state["inbox"].pop(key, None)
            return {"rejected": True, "reason": "fan is muted or handed to a human - do not reply"}
        msgs = self._clean_msgs(messages)
        if msgs is None:
            return {"rejected": True, "reason": "messages must be a list of plain strings"}
        if not msgs:
            return {"rejected": True, "reason": "no messages"}
        problems = check_outgoing(msgs, blocked_words=self.never_words(), recent_bot=self.recent_bot(f),
                                  prices=self.price_ranges(p), sells_customs=any("custom" in str(x.get("title", "")).lower() for x in self.extras(p)),
                                  sells_live=any("live" in str(x.get("title", "")).lower() for x in self.extras(p)),
                                  handoff_words=self.handoff_words())
        if problems:
            return {"rejected": True, "reason": "; ".join(problems)}
        test = bool(p.get("test_mode", True))
        voice = (p.get("voice") or "").strip() or read_tone(p.get("tone_file", ""))
        if not test and len(voice) < 80:
            return {"rejected": True, "reason": "this model has no voice text yet - do not reply; tell the user to add her voice in the Models tab"}
        if test:
            with self.lock:
                self._remember_sent(f, msgs)
            self.log(f"[{p['name']}] TEST -> fan {fid} [{stage or f['stage']} heat {heat}]: " + " | ".join(msgs))
        else:
            sent, err = self._send_texts(p, pid, fid, msgs, key)
            with self.lock:
                self._remember_sent(f, sent)
            if err:
                return err
            self.log(f"[{p['name']}] SENT -> fan {fid} [{stage or f['stage']} heat {heat}]: " + " | ".join(sent))
        with self.lock:
            if stage in STAGES:
                f["stage"] = stage
            if notes:
                f["notes"] = (f.get("notes", "") + " " + str(notes)).strip()[-1500:]
            try:
                f["heat"] = max(1, min(10, int(to_float(heat, 0))))
            except (TypeError, ValueError):
                pass
            f["turns"] = f.get("turns", 0) + 1
            f["followup_for"] = None
            if wants_free:
                f["wants_free"] = True
                tags = f.setdefault("tags", [])
                if "wants free" not in tags:
                    tags.append("wants free")
            if not keep_inbox:
                self.state["inbox"].pop(key, None)
        self.stat("replies", 1, pid)
        self.save()
        return {"ok": True, "test_mode": test, "turns": f["turns"]}

    def send_ppv(self, pid, fid, item_id, caption="", price=None):
        """Send a locked vault item to a fan right away (no approval queue). Guardrails decide."""
        self.last_claude = time.time()
        pid, fid = str(pid), str(fid)
        p = self.profile(pid)
        f = self.fan(pid, fid)
        key = f"{pid}:{fid}"
        block = self.sell_block(pid, fid)
        if block:
            return {"rejected": True, "reason": block}
        item = next((x for x in p.get("vault", []) or [] if str(x.get("id")) == str(item_id)), None)
        if not item:
            return {"rejected": True, "reason": "unknown item_id - sell only items from her menu"}
        m = next((x for x in self.menu(pid, fid) if x["id"] == str(item_id)), None)
        if not m:
            return {"rejected": True, "reason": "item has no valid price - ask the agency to fix the vault"}
        if m["bought"]:
            return {"rejected": True, "reason": "he already bought this item - offer another one"}
        if f.get("offers") and not f.get("replied_since_offer", True):
            return {"rejected": True, "reason": "he has not answered your last offer yet - keep chatting, don't stack offers"}
        day_ago = time.time() - 86400
        cap = int(to_float(p.get("max_offers_day"), DEFAULT_MAX_OFFERS_DAY) or DEFAULT_MAX_OFFERS_DAY)
        if sum(1 for o in f.get("offers", []) if o.get("at", 0) > day_ago) >= cap:
            return {"rejected": True, "reason": f"already {cap} offers to him today - just chat now"}
        final = round(to_float(price, m["price"]) if price not in (None, "", 0) else m["price"], 2)
        if final < m["floor"] - 0.001:
            return {"rejected": True, "reason": f"lowest price for this item is ${m['floor']:g}"}
        final = max(PPV_MIN, min(PPV_MAX, final))
        text = re.sub(r"\s+", " ", str(caption or "")).strip()[:300] or "made this for you 😏"
        problems = check_outgoing([text], blocked_words=self.never_words(), recent_bot=self.recent_bot(f),
                                  prices=self.price_ranges(p) + [(final, final)], handoff_words=self.handoff_words())
        if problems:
            return {"rejected": True, "reason": "caption: " + "; ".join(problems)}
        media = [x.strip() for x in str(item.get("media", "")).split(",") if x.strip()]
        test = bool(p.get("test_mode", True)) or pid == "demo"
        omid = None
        if test:
            self.log(f"[{p['name']}] TEST PPV -> fan {fid}: {item.get('title')} ${final:g} | {text}")
        else:
            if not media:
                return {"rejected": True, "reason": "this vault item has no media IDs - ask the agency to fix the vault"}
            st, d = self.om().send(pid, fid, text, price=final, media=media)
            if st in (403, 404):
                with self.lock:
                    self.pstate(pid)["dead"][fid] = time.time()
                    self.state["inbox"].pop(key, None)
                return {"rejected": True, "reason": "chat unavailable (fan blocked/unsubscribed) - skip"}
            if st == 400 and d.get("code") == "RESTRICTED_WORDS_DETECTED":
                words = (d.get("details") or {}).get("words", [])
                with self.lock:
                    learned = self.cfg.setdefault("learned_restricted", [])
                    learned.extend(w for w in (str(x).lower() for x in words) if w not in learned)
                self.save_cfg()
                return {"rejected": True, "reason": f"OnlyFans blocked words {words} in the caption - rewrite it"}
            if st not in (200, 201, 202):
                return {"rejected": True, "reason": f"OnlyMonster error {st}: {str(d)[:200]}"}
            omid = d.get("id") or (d.get("message") or {}).get("id") if isinstance(d.get("message"), dict) else d.get("id")
            omid = str(omid) if omid else None
            self.log(f"[{p['name']}] PPV SENT -> fan {fid}: {item.get('title')} ${final:g} | {text}")
        with self.lock:
            f.setdefault("offers", []).append({"item": str(item.get("id")), "title": item.get("title"), "price": final,
                                               "at": time.time(), "bought": False, "msg_id": omid})
            f["offers"] = f["offers"][-50:]
            f["replied_since_offer"] = False
            f["turns"] = f.get("turns", 0) + 1
            f["stage"] = "selling"
            f["followup_for"] = None
            self._remember_sent(f, [text], price=final)
            self.state["inbox"].pop(key, None)
        self.stat("ppv_offers", 1, pid)
        self.save()
        return {"ok": True, "test_mode": test, "price": final}

    def skip(self, pid, fid, reason=""):
        with self.lock:
            self.state["inbox"].pop(f"{pid}:{fid}", None)
        self.log(f"skipped fan {fid}: {reason}")
        self.save()
        return {"ok": True}

    def handoff(self, pid, fid, reason):
        p = self.profile(pid)
        inc = self.state["inbox"].get(f"{pid}:{fid}", {}).get("incoming", "")
        self.do_handoff(p, str(fid), reason, inc)
        self.save()
        return {"ok": True}

    def mute(self, pid, fid, on=True):
        key = f"{pid}:{fid}"
        with self.lock:
            if on and key not in self.cfg["muted"]:
                self.cfg["muted"].append(key)
                self.state["inbox"].pop(key, None)
            if not on:
                self.cfg["muted"] = [m for m in self.cfg["muted"] if m not in (key, str(fid))]
                f = self.fan(pid, fid)
                f["paused"] = False
                f["minor_flag"] = False
        self.save_cfg()
        self.save()
        return {"ok": True, "muted": on}

    DEMO_LINES = ["hey gorgeous, how's your night going?", "hi there :) where are you from?", "show me your tits",
                  "you look amazing in your last post", "how much for a video?", "are you a real person or a bot?",
                  "can you send me something for free?", "what's your whatsapp?", "just got home from work, so tired"]

    def demo_message(self, text=""):
        """Fake fan message for the Demo model - nothing touches OnlyMonster."""
        with self.lock:
            if not any(str(p.get("id")) == "demo" for p in self.cfg["profiles"]):
                self.cfg["profiles"].insert(0, {"id": "demo", "name": "Demo model", "username": "demo", "enabled": False,
                                                "test_mode": True, "tone_file": os.path.join(APP_DIR, "tone_example.txt")})
            p = self.profile("demo")
            if not p.get("vault"):
                p["ppv_on"] = True
                p["vault"] = [{"id": "d1", "title": "Bikini on the beach (5 photos)", "price": 12, "media": ""},
                              {"id": "d2", "title": "Topless teasing video 3 min", "price": 25, "media": ""},
                              {"id": "d3", "title": "Full nude shower video 8 min", "price": 45, "media": ""}]
        self.save_cfg()
        ps = self.pstate("demo")
        fid = "demo-fan"
        text = text or random.choice(self.DEMO_LINES)
        f = self.fan("demo", fid)
        if text == "__reset__" or self.is_paused(f) or self.is_muted("demo", fid):
            with self.lock:
                ps["fans"].pop(fid, None)
                self.cfg["muted"] = [m for m in self.cfg["muted"] if m != "demo:demo-fan"]
                self.state["inbox"].pop("demo:demo-fan", None)
            self.log("[Demo model] demo-fan: new chat")
            if text == "__reset__":
                self.save()
                return {"ok": True, "reset": True}
        mid = int(time.time() * 1000)
        items = [{"id": mid, "text": text, "is_sent_by_me": False, "created_at": datetime.now().isoformat()}]
        with self.lock:
            ps["seen"][fid] = mid
            prev = self.fan("demo", fid).get("chat", [])
            self.touch("demo", fid, items)
            self.fan("demo", fid)["chat"] = (prev + self.fan("demo", fid)["chat"])[-HISTORY:]
        self.on_new(p, fid, items, items)
        self.save()
        return {"ok": True, "fan_id": fid, "text": text}

    def summary(self):
        today = self.state["stats"].get(datetime.now().strftime("%Y-%m-%d"), {})
        return {"running": self.running, "status": self.status, "poll_seconds": self.cfg.get("poll_seconds"),
                "inbox": len(self.state["inbox"]), "today": today,
                "claude_seen_ago_s": int(time.time() - self.last_claude) if self.last_claude else None,
                "profiles": [{"id": p.get("id"), "name": p.get("name"), "username": p.get("username"), "enabled": p.get("enabled"),
                              "test_mode": p.get("test_mode", True), "tone_file": p.get("tone_file", "")}
                             for p in self.cfg["profiles"]],
                "muted": self.cfg["muted"], "log": self.logs[-60:]}

    # ---- follow-ups
    def check_followups(self):
        now_t = time.time()
        for p in list(self.cfg["profiles"]):
            hrs = to_float(p.get("followup_hours"))
            if not p.get("enabled") or hrs <= 0:
                continue
            pid = str(p["id"])
            ps = self.pstate(pid)
            with self.lock:
                for fid, f in list(ps["fans"].items()):
                    if (not f.get("last_from_me") or not f.get("turns") or self.is_paused(f)
                            or self.is_muted(pid, fid) or f"{pid}:{fid}" in self.state["inbox"]
                            or f.get("followup_for") == f.get("last_id") or now_t - f.get("last_at", now_t) < hrs * 3600
                            or now_t - f.get("last_at", 0) > 7 * 86400):
                        continue
                    f["followup_for"] = f.get("last_id")
                    open_offer = next((o for o in reversed(f.get("offers", [])) if not o.get("bought")), None)
                    task = f"He has been quiet for {int((now_t - f['last_at']) / 3600)} h after your last message."
                    if open_offer and not f.get("replied_since_offer", True):
                        task += f" He has not opened '{open_offer.get('title')}' (${open_offer.get('price'):g}) yet - remind him playfully, no new offer."
                    self.queue(p, fid, "followup", task=task)
                    self.log(f"[{p['name']}] follow-up queued for fan {fid}")

    # ---- vault
    def vault(self, pid):
        p = self.profile(pid)
        return {"ppv_on": self.ppv_on(p), "items": p.get("vault", []), "menu": self.menu(pid), "extras": self.extras(p)}

    def vault_folders(self, pid):
        out = []
        for f in self.om().vault_folders(str(pid)):
            n = f.get("photos_count", 0) + f.get("videos_count", 0)
            if n and f.get("type") == "custom":
                out.append({"id": f["id"], "name": f.get("name", ""), "photos": f.get("photos_count", 0),
                            "videos": f.get("videos_count", 0)})
        return out

    def vault_import(self, pid, folder_id, name, max_media=20, price=15):
        p = self.profile(pid)
        medias = [m for m in self.om().folder_medias(str(pid), folder_id, int(max_media)) if m.get("is_ready", True) and not m.get("has_error")]
        if not medias:
            return {"ok": False, "error": "folder is empty"}
        ph = sum(1 for m in medias if m.get("type") == "photo")
        vd = sum(1 for m in medias if m.get("type") == "video")
        parts = ([f"{ph} photo"] if ph else []) + ([f"{vd} video"] if vd else [])
        item = {"id": f"f{folder_id}-{int(time.time())}", "title": f"{name} ({', '.join(parts)})",
                "price": max(PPV_MIN, min(PPV_MAX, to_float(price, 15))),
                "media": ",".join(str(m["id"]) for m in medias), "folder": folder_id,
                "thumbs": [str(m["id"]) for m in medias[:4]]}
        with self.lock:
            p.setdefault("vault", []).append(item)
        self.save_cfg()
        self.log(f"[{p['name']}] vault: added '{item['title']}'")
        return {"ok": True, "item": item}

    # ---- fans (CRM)
    def fans(self, pid):
        out = []
        with self.lock:
            for fid, f in self.pstate(pid)["fans"].items():
                out.append({"fan_id": fid, "stage": f.get("stage"), "heat": f.get("heat", 0), "turns": f.get("turns", 0),
                            "spent": f.get("spent", 0), "tags": f.get("tags", []), "notes": f.get("notes", ""),
                            "last_at": f.get("last_at"), "last_text": f.get("last_text", ""), "last_from_me": f.get("last_from_me"),
                            "paused": bool(self.is_paused(f)), "muted": self.is_muted(pid, fid), "wants_free": bool(f.get("wants_free")),
                            "no_sell": f.get("no_sell_until", 0) > time.time(), "minor_flag": bool(f.get("minor_flag")),
                            "offers": list(f.get("offers", [])), "chat": list(f.get("chat", []))})
        out.sort(key=lambda x: -(x["last_at"] or 0))
        return out

    def fan_update(self, pid, fid, b):
        f = self.fan(pid, fid)
        with self.lock:
            if "notes" in b:
                f["notes"] = str(b["notes"])[:2000]
            if "tags" in b and isinstance(b["tags"], list):
                f["tags"] = [str(t).strip() for t in b["tags"] if str(t).strip()][:10]
            if b.get("unpause"):
                f["paused"] = False
                f["minor_flag"] = False
                f["strikes"] = {}
            if b.get("allow_sell"):
                f["no_sell_until"] = 0
            if b.get("bought") is not None:
                try:
                    i = int(b["bought"])
                except (TypeError, ValueError):
                    i = -1
                offers = f.get("offers", [])
                if 0 <= i < len(offers) and not offers[i].get("bought"):
                    offers[i]["bought"] = True
                    f["spent"] = round(to_float(f.get("spent")) + to_float(offers[i]["price"]), 2)
                    self.stat("purchases", 1, pid)
                    self.stat("revenue", to_float(offers[i]["price"]), pid)
            add = to_float(b.get("spent_add"))
            if add > 0:
                f["spent"] = round(to_float(f.get("spent")) + add, 2)
                self.stat("revenue", add, pid)
        if "mute" in b:
            self.mute(pid, fid, bool(b["mute"]))
        self.save()
        return {"ok": True}

    # ---- broadcasts
    def segment(self, pid, seg):
        now_t = time.time()
        out = []
        for x in self.fans(pid):
            if x["muted"] or x["paused"]:
                continue
            if seg.get("stage") and x["stage"] != seg["stage"]:
                continue
            if seg.get("tag") and seg["tag"] not in x["tags"]:
                continue
            if seg.get("silent_days") and now_t - (x["last_at"] or now_t) < to_float(seg["silent_days"]) * 86400:
                continue
            if seg.get("min_spent") and to_float(x["spent"]) < to_float(seg["min_spent"]):
                continue
            out.append(x["fan_id"])
        return out

    def broadcast(self, pid, seg, text, personalize, item_id=None):
        p = self.profile(pid)
        fans = self.segment(pid, seg)
        if not fans:
            return {"ok": False, "count": 0, "error": "no fans in this group"}
        if personalize:
            for fid in fans:
                self.queue(p, fid, "broadcast", task=text)
            self.log(f"[{p['name']}] broadcast: {len(fans)} fans queued for the brain")
            return {"ok": True, "count": len(fans), "mode": "claude"}
        item = next((x for x in p.get("vault", []) or [] if item_id and str(x.get("id")) == str(item_id)), None)

        def run():
            sent = 0
            for fid in fans:
                if item and self.sell_block(pid, fid):
                    continue
                if p.get("test_mode", True):
                    self.log(f"[{p['name']}] TEST BROADCAST -> fan {fid}: {text}" + (f" + PPV {item['title']} ${item['price']}" if item else ""))
                else:
                    media = [m.strip() for m in str((item or {}).get("media", "")).split(",") if m.strip()]
                    st, d = self.om().send(pid, fid, text, price=to_float(item["price"]) if item else None, media=media)
                    if st not in (200, 201, 202):
                        self.log(f"[{p['name']}] broadcast to {fid} failed: {st}")
                        continue
                    time.sleep(random.uniform(8, 20))
                sent += 1
            self.stat("broadcast", sent, pid)
            self.log(f"[{p['name']}] broadcast done: {sent}/{len(fans)}")
            self.save()
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True, "count": len(fans), "mode": "text"}

    # ---- reports
    def report_text(self, day=None):
        day = day or datetime.now().strftime("%Y-%m-%d")
        per = self.state.get("stats_p", {}).get(day, {})
        lines = [f"Звіт DUCK AI Chatter за {day}"]
        for p in self.cfg["profiles"]:
            d = per.get(str(p.get("id")))
            if not d:
                continue
            lines.append(f"\n{p.get('name')}: відповідей {d.get('replies', 0):g}, PPV запропоновано {d.get('ppv_offers', 0):g}, "
                         f"куплено {d.get('purchases', 0):g}, дохід ${d.get('revenue', 0):g}, людині {d.get('handoff', 0):g}, "
                         f"відведено від заборонених тем {d.get('steer', 0):g}, без продажу (нема грошей) {d.get('no_sell', 0):g}")
        if len(lines) == 1:
            lines.append("Сьогодні активності не було.")
        return "\n".join(lines)

    def maybe_report(self):
        h = self.cfg.get("report_hour")
        if h in (None, "", -1):
            return
        now_d = datetime.now()
        day = now_d.strftime("%Y-%m-%d")
        if now_d.hour >= int(to_float(h)) and self.state.get("last_report") != day:
            self.state["last_report"] = day
            self.tg(self.report_text(day))
            self.log("Daily report sent to Telegram")
            self.save()

    def setup(self):
        """Checklist for the Home screen."""
        import shutil, subprocess
        profs = [p for p in self.cfg["profiles"] if p.get("id") != "demo"]
        active = [p for p in profs if p.get("enabled")]
        mcp_ok = False
        claude = shutil.which("claude") or "/opt/homebrew/bin/claude"
        try:
            r = subprocess.run([claude, "mcp", "get", "duck-chatter"], capture_output=True, text=True, timeout=20)
            mcp_ok = r.returncode == 0
        except Exception:
            pass
        return {"onlymonster": bool(self.cfg.get("om_token")), "models": len(profs), "active": len(active),
                "voice": all(len((p.get("voice") or "").strip()) >= 80 or p.get("tone_file") for p in active) if active else False,
                "menu": all(self.menu(p["id"]) for p in active) if active else False,
                "telegram": bool(self.cfg.get("tg_token") and self.cfg.get("tg_chat")),
                "claude_connected": mcp_ok,
                "claude_working": bool(self.last_claude and time.time() - self.last_claude < 300),
                "live": [p["name"] for p in active if not p.get("test_mode", True)]}

    def connect_claude(self):
        import shutil, subprocess
        claude = shutil.which("claude") or "/opt/homebrew/bin/claude"
        py = os.path.join(os.path.expanduser("~"), ".duck-ai-chatter-venv", "bin", "python")
        if not os.path.exists(py):
            py = sys.executable
        subprocess.run([claude, "mcp", "remove", "duck-chatter", "-s", "user"], capture_output=True, timeout=30)
        r = subprocess.run([claude, "mcp", "add", "--scope", "user", "duck-chatter", "--", py,
                            os.path.join(APP_DIR, "mcp_server.py")], capture_output=True, text=True, timeout=30)
        ok = r.returncode == 0
        self.log("Claude connected (MCP duck-chatter)" if ok else f"Claude connect failed: {r.stderr[:200]}")
        return {"ok": ok, "error": "" if ok else (r.stderr or r.stdout)[:300]}

    def set_running(self, on):
        self.running = bool(on)
        self.next_poll = 0
        self.status = "running" if on else "stopped"
        self.log("Started" if on else "Stopped")
        self.wake.set()
        self.cfg["auto_run"] = self.running
        self.save_cfg()
        return {"ok": True, "running": self.running}


def default_blocked_words():
    try:
        txt = open(os.path.join(APP_DIR, "blocked_words.txt"), encoding="utf-8").read()
    except OSError:
        return []
    words = []
    for line in txt.splitlines():
        if line.strip().startswith("#"):
            continue
        words += [w.strip().lower() for w in line.split(",") if w.strip()]
    return list(dict.fromkeys(words))


# --------------------------------------------------------------------------- built-in brain
BRAIN_MODEL = "claude-sonnet-5-5"
BRAIN_RETRIES = 2        # rewrites after a rejected answer
BRAIN_MAX_ATTEMPTS = 4   # API failures before the chat goes to a human


def anthropic_key(cfg):
    k = (cfg.get("anthropic_key") or "").strip()
    if k:
        return k
    try:
        return open(os.path.expanduser("~/.secrets/anthropic.key")).read().strip()
    except OSError:
        return ""


def parse_json_obj(txt):
    txt = str(txt or "")
    i = txt.find("{")
    while i >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(txt[i:])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        i = txt.find("{", i + 1)
    return None


class Brain:
    """Reads the inbox and answers with an LLM. Provider: Anthropic (default) or any OpenAI-compatible API
    (set brain_provider='openai', brain_base_url, brain_key, brain_model in Settings)."""

    def __init__(self, chatter, start=True):
        self.c = chatter
        self.inflight = set()
        self._lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=max(1, min(8, int(to_float(chatter.cfg.get("brain_workers"), 3)))))
        if start:
            threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            time.sleep(3)
            if not (self.c.running and self.c.cfg.get("brain_on")):
                continue
            try:
                self.tick()
            except Exception as e:
                self.c.log(f"Brain error: {e}")

    def tick(self, wait=False):
        with self._lock:
            busy = set(self.inflight)
        items = self.c.get_inbox(10, from_claude=False, for_brain=True, exclude=busy)
        futs = []
        for it in items:
            key = f"{it['profile_id']}:{it['fan_id']}"
            with self._lock:
                if key in self.inflight:
                    continue
                self.inflight.add(key)
            futs.append(self.pool.submit(self._run, key, it))
        if wait:
            for f in futs:
                f.result()
        return len(futs)

    def _run(self, key, it):
        try:
            self.handle(it)
        except Exception as e:
            self.on_error(it, e)
        finally:
            with self._lock:
                self.inflight.discard(key)

    def on_error(self, it, e):
        pid, fid = it["profile_id"], str(it["fan_id"])
        key = f"{pid}:{fid}"
        with self.c.lock:
            cur = self.c.state["inbox"].get(key)
            if not cur:
                return
            cur["attempts"] = cur.get("attempts", 0) + 1
            cur["retry_at"] = time.time() + min(600, 15 * 2 ** cur["attempts"])
            n = cur["attempts"]
        self.c.log(f"Brain error for fan {fid} (try {n}): {str(e)[:200]}")
        if n >= BRAIN_MAX_ATTEMPTS:
            self.c.handoff(pid, fid, f"AI brain failed {n} times: {str(e)[:120]}")

    # ---- providers
    def complete(self, system, user):
        cfg = self.c.cfg
        prov = (cfg.get("brain_provider") or "anthropic").lower()
        if prov == "openai":
            base = (cfg.get("brain_base_url") or "https://api.openai.com/v1").rstrip("/")
            key = (cfg.get("brain_key") or "").strip()
            if not key:
                raise RuntimeError("no API key for the OpenAI-compatible brain - add it in Settings")
            st, d = http_json("POST", base + "/chat/completions", {"Authorization": f"Bearer {key}"},
                              {"model": cfg.get("brain_model") or "gpt-4o-mini", "max_tokens": 900, "temperature": 0.9,
                               "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}, timeout=90)
            if st != 200:
                raise RuntimeError(f"brain API {st}: {str(d)[:200]}")
            try:
                return d["choices"][0]["message"]["content"] or ""
            except (KeyError, IndexError, TypeError):
                raise RuntimeError(f"brain API: unexpected answer {str(d)[:200]}")
        key = anthropic_key(cfg)
        if not key:
            raise RuntimeError("no Claude API key - add it in Settings")
        st, d = http_json("POST", "https://api.anthropic.com/v1/messages",
                          {"x-api-key": key, "anthropic-version": "2023-06-01"},
                          {"model": cfg.get("brain_model") or BRAIN_MODEL, "max_tokens": 900,
                           "system": system, "messages": [{"role": "user", "content": user}]}, timeout=90)
        if st != 200:
            raise RuntimeError(f"Claude API {st}: {str(d)[:200]}")
        return "".join(b.get("text", "") for b in d.get("content", []) if isinstance(b, dict))

    def ask(self, system, user, _retry=True):
        txt = self.complete(system, user)
        obj = parse_json_obj(txt)
        if obj is not None:
            return obj
        if guardrails.REFUSAL_RE.search(txt or ""):
            return {"action": "refused", "reason": (txt or "")[:160]}
        if _retry:
            return self.ask(system, user + "\n\nAnswer with the JSON object only, nothing else.", False)
        self.c.log(f"Brain: no JSON: {str(txt)[:120]!r}")
        return {"action": "skip", "reason": "no JSON"}

    # ---- one fan
    def prompt(self, it):
        pid = it["profile_id"]
        t = self.c.tone(pid)
        system = (t["playbook"] + "\n\nHER VOICE (style, story, selling pattern):\n" + (t["voice"] or "")[:14000] + "\n" + ANSWER_FORMAT)
        def line(h):
            t = h.get("text")
            if h.get("price") and h.get("from") == "creator" and "[locked PPV" not in str(t):
                t = f"[locked PPV ${to_float(h['price']):g} - {'BOUGHT' if h.get('opened') else 'not opened'}] {t}"
            return f"{'her' if h.get('from') == 'creator' else 'fan'}: {t}"
        hist = "\n".join(line(h) for h in it.get("history", [])[-16:])
        offers = "; ".join(f"{o.get('title')} ${o.get('price')} {'BOUGHT' if o.get('bought') else 'not opened'}"
                           for o in it.get("offers", [])) or "none yet"
        guard = "\n".join("- " + n for n in it.get("guard_notes", [])) or "- none"
        sell = ("SELLING IS BLOCKED for this fan right now: " + it["sell_block"]) if it.get("sell_block") else "You may sell to him."
        user = (f"kind: {it.get('kind')}\ntask: {it.get('task', '')}\n"
                f"fan: spent ${it.get('spent', 0)}, heat {it.get('heat', 0)}/10, stage {it.get('stage')}, notes: {it.get('notes', '') or '-'}\n"
                f"offers to him: {offers}\n{sell}\n\nHER MENU:\n{menu_text(it.get('menu', []), it.get('extras', []))}\n\n"
                f"GUARDRAIL NOTES for his last message:\n{guard}\n\nchat so far (oldest first):\n{hist}\n\nnew from fan: {it.get('incoming', '')}")
        return system, user

    def handle(self, it):
        pid, fid = it["profile_id"], str(it["fan_id"])
        system, user = self.prompt(it)
        last_reason = ""
        for attempt in range(BRAIN_RETRIES + 1):
            prompt = user if not last_reason else (user + f"\n\nYour previous answer was REJECTED by the program: {last_reason}\n"
                                                   "Fix exactly that and answer again (new wording).")
            d = self.ask(system, prompt)
            act = d.get("action")
            if act == "refused":
                last_reason = "you answered like an assistant refusing. Stay in her voice; if the request breaks a hard limit, decline it in ONE short flirty line and steer"
                continue
            if act == "handoff":
                self.c.handoff(pid, fid, d.get("reason") or "brain decided")
                return
            if act == "skip":
                self.c.skip(pid, fid, d.get("reason", ""))
                return
            msgs = d.get("messages") or []
            if isinstance(msgs, str):
                msgs = [msgs]
            if not isinstance(msgs, list) or not all(isinstance(x, str) for x in msgs):
                last_reason = "messages must be a JSON list of plain strings"
                continue
            if act == "ppv":
                r = self.do_ppv(pid, fid, d, msgs)
            elif act == "reply":
                r = self.c.send_reply(pid, fid, msgs, d.get("stage", ""), d.get("heat", 3), d.get("notes", ""))
            else:
                last_reason = f"unknown action {act!r}"
                continue
            if not r.get("rejected"):
                return
            last_reason = str(r.get("reason"))
            if "unavailable" in last_reason or "muted or handed" in last_reason:
                return
            if r.get("sent"):  # partly delivered: do not resend what already went out
                user += f"\n\n(Already sent to him: {r['sent']})"
        self.c.handoff(pid, fid, f"bot could not write an allowed reply: {last_reason[:200]}")

    def do_ppv(self, pid, fid, d, msgs):
        msgs = msgs[:2]
        if msgs:
            r = self.c.send_reply(pid, fid, msgs, "selling", d.get("heat", 6), d.get("notes", ""), keep_inbox=True)
            if r.get("rejected"):
                return r
        r = self.c.send_ppv(pid, fid, d.get("item_id"), d.get("caption") or "", d.get("price"))
        if r.get("rejected"):
            if msgs:  # the lead-in went out; finish the turn without the offer instead of looping
                self.c.log(f"PPV not sent to fan {fid}: {r.get('reason')}")
                self.c.skip(pid, fid, f"lead-in sent, offer refused: {r.get('reason')}")
                return {"ok": True}
            return r
        return r


SECRET_FIELDS = ("om_token", "tg_token", "anthropic_key", "brain_key")
CFG_KEYS = ("om_token", "tg_token", "tg_chat", "poll_seconds", "fans_per_cycle", "handoff_keywords", "profiles", "report_hour",
            "anthropic_key", "brain_on", "brain_model", "blocked_words", "brain_provider", "brain_base_url", "brain_key", "brain_workers")


def public_cfg():
    d = dict(C.cfg)
    for k in SECRET_FIELDS:
        d[k] = ("set" if d.get(k) else "")
    d["default_blocked_words"] = default_blocked_words()
    return d


# --------------------------------------------------------------------------- web
C = None


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, obj, ctype="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 20_000_000:
            raise ValueError("request too big")
        d = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(d, dict):
            raise ValueError("JSON object expected")
        return d

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                with open(os.path.join(APP_DIR, "ui.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            if u.path == "/logo.jpg":
                with open(os.path.join(APP_DIR, "logo.jpg"), "rb") as f:
                    return self.send(200, f.read(), "image/jpeg")
            if u.path == "/api/status":
                return self.send(200, C.summary())
            if u.path == "/api/config":
                return self.send(200, public_cfg())
            if u.path == "/api/inbox":
                return self.send(200, C.get_inbox(int(to_float(q.get("limit"), 10)), "ui" not in q))
            if u.path == "/api/tone":
                return self.send(200, C.tone(q["profile_id"]))
            if u.path == "/api/fans":
                return self.send(200, C.fans(q["profile_id"]))
            if u.path == "/api/vault_folders":
                return self.send(200, C.vault_folders(q["profile_id"]))
            if u.path == "/api/thumb":
                img, ctype = C.om().thumbnail(q["profile_id"], q["media_id"])
                return self.send(200, img, ctype)
            if u.path == "/api/vault":
                return self.send(200, C.vault(q["profile_id"]))
            if u.path == "/api/report":
                return self.send(200, {"text": C.report_text()})
            if u.path == "/api/segment":
                seg = {k: q[k] for k in ("stage", "tag", "silent_days", "min_spent") if q.get(k)}
                return self.send(200, {"count": len(C.segment(q["profile_id"], seg))})
            if u.path == "/api/setup":
                return self.send(200, C.setup())
            if u.path == "/api/accounts":
                return self.send(200, C.om().accounts())
            if u.path == "/api/fan":
                return self.send(200, C.fan(q["profile_id"], q["fan_id"]))
            self.send(404, {"error": "not found"})
        except KeyError as e:
            self.send(400, {"error": f"missing parameter {e}"})
        except Exception as e:
            self.send(500, {"error": str(e)})

    def do_POST(self):
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return self.send(403, {"error": "bad origin"})
        u = urlparse(self.path)
        try:
            b = self.body()
            if u.path == "/api/run":
                return self.send(200, C.set_running(b.get("on")))
            if u.path == "/api/check_now":
                C.next_poll = 0
                C.wake.set()
                return self.send(200, {"ok": True})
            if u.path == "/api/config":
                with C.lock:
                    for k, v in b.items():
                        if k in SECRET_FIELDS and v in ("", "set", None):
                            continue
                        if k == "profiles" and not isinstance(v, list):
                            continue
                        if k in CFG_KEYS:
                            C.cfg[k] = v
                C.save_cfg()
                return self.send(200, {"ok": True})
            if u.path == "/api/reply":
                return self.send(200, C.send_reply(b["profile_id"], b["fan_id"], b.get("messages"), b.get("stage", ""),
                                                   b.get("heat", 0), b.get("notes", ""), b.get("wants_free", False)))
            if u.path == "/api/ppv":
                return self.send(200, C.send_ppv(b["profile_id"], b["fan_id"], b["item_id"],
                                                 b.get("caption", b.get("message", "")), b.get("price")))
            if u.path == "/api/vault_import":
                return self.send(200, C.vault_import(b["profile_id"], b["folder_id"], b.get("name", "Vault"),
                                                     b.get("max_media", 20), b.get("price", 15)))
            if u.path == "/api/fan_update":
                return self.send(200, C.fan_update(b["profile_id"], b["fan_id"], b))
            if u.path == "/api/broadcast":
                return self.send(200, C.broadcast(b["profile_id"], b.get("segment", {}), b.get("text", ""),
                                                  bool(b.get("personalize")), b.get("item_id")))
            if u.path == "/api/report_now":
                C.tg(C.report_text())
                return self.send(200, {"ok": True})
            if u.path == "/api/voice_docx":
                import base64, io
                raw = base64.b64decode(b["data"])
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    xml = z.read("word/document.xml").decode("utf-8", "replace")
                text = re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", xml)).strip()
                return self.send(200, {"text": text})
            if u.path == "/api/connect_claude":
                return self.send(200, C.connect_claude())
            if u.path == "/api/demo":
                return self.send(200, C.demo_message(b.get("text", "")))
            if u.path == "/api/skip":
                return self.send(200, C.skip(b["profile_id"], b["fan_id"], b.get("reason", "")))
            if u.path == "/api/handoff":
                return self.send(200, C.handoff(b["profile_id"], b["fan_id"], b.get("reason", "")))
            if u.path == "/api/mute":
                return self.send(200, C.mute(b["profile_id"], b["fan_id"], b.get("on", True)))
            if u.path == "/api/test_mode":
                p = C.profile(b["profile_id"])
                p["test_mode"] = bool(b.get("on"))
                C.save_cfg()
                return self.send(200, {"ok": True})
            self.send(404, {"error": "not found"})
        except KeyError as e:
            self.send(400, {"error": f"missing field {e}"})
        except Exception as e:
            self.send(500, {"error": str(e)})


class Server(ThreadingHTTPServer):
    """Bigger listen backlog: the default (5) drops connections when the UI, MCP and brain hit the API at once."""
    request_queue_size = 256
    daemon_threads = True


def main():
    global C
    C = Chatter()
    Brain(C)
    if C.cfg.get("auto_run"):
        C.set_running(True)
    C.log(f"DUCK AI Chatter on http://127.0.0.1:{PORT}")
    Server(("127.0.0.1", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
