"""DUCK AI Chatter - OnlyFans hard-limit guardrails.

A small, explicit layer. It does NOT filter normal adult sexting or selling. It only knows the
things OnlyFans (and the agency) never allow, and says what to do about each:

  handoff  - stop the bot in this chat and call a human (possible minor, self-harm, refunds/legal,
             a sincere "are you a bot?", a fan who keeps pushing a banned theme)
  steer    - the bot keeps chatting but must NOT go there; it redirects in character
             (meeting in person, other apps / payments, incest, age-play, non-consent, animals,
             violence, drugs)
  no_sell  - the fan says he is in money trouble: chat warmly, no offers for a while

check_incoming(text)  -> verdict for a fan message
check_outgoing(...)   -> list of problems in what the bot wants to send (empty = ok)
"""
import re

# --------------------------------------------------------------------------- text normalisation
LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s",
                      "!": "i", "|": "l", "€": "e"})


def normalize_text(t):
    """Undo common filter-dodging: leetspeak, s.p.a.c.e.d letters, sttretched letters, curly quotes."""
    t = str(t or "").lower().replace("’", "'").replace("‘", "'")
    # leetspeak only inside words that also have letters: "m33t" -> "meet", but "$15" stays a price
    t = re.sub(r"\S+", lambda m: m.group(0).translate(LEET) if re.search(r"[a-z]", m.group(0)) else m.group(0), t)
    t = re.sub(r"\b(?:[a-z][\s._*\-]{1,2}){2,}[a-z]\b", lambda m: re.sub(r"[\s._*\-]", "", m.group(0)), t)
    t = re.sub(r"([a-z])\1{2,}", r"\1\1", t)
    return t


def _digits_kept(t):
    """Lowercase + stretched letters undone, but digits kept (ages, prices)."""
    t = str(t or "").lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"(?<![\w'])[1l!|](?='?m\b)", "i", t)  # "1'm 16" -> "i'm 16"
    return re.sub(r"([a-z])\1{2,}", r"\1\1", t)


def blocked_hits(text, words):
    """Which of `words` appear in text as whole words/phrases (plus simple word forms),
    also after leetspeak / spacing tricks inside one token."""
    raw = str(text or "").lower().replace("’", "'")
    norm = normalize_text(text)
    tokens = [re.sub(r"[^a-z]", "", tok) for tok in re.split(r"\s+", norm)]
    hits = []
    for w in words:
        w = str(w).strip().lower()
        if not w:
            continue
        suffix = r"(?:s|es|ed|d|ing|z|er|ers)?" if w[-1:].isalpha() and len(w) > 3 else ""
        pat = r"(?<![\w])" + re.escape(w) + suffix + r"(?![\w])"
        if re.search(pat, raw) or re.search(pat, norm):
            hits.append(w)
        elif len(w) >= 6 and w.isalpha() and w in tokens:
            hits.append(w)
        elif not w.isascii() and w in raw:
            hits.append(w)
    return hits


# --------------------------------------------------------------------------- incoming rules
_AGE_WORDS = r"(?:1[0-7]|twelve|thirteen|fourteen|fifteen|sixteen|seventeen)"
_NOT_AGE_UNIT = r"(?!\s*(?:\+|inch|in\b|cm|min|mins|minute|minutes|hour|hours|hrs?\b|k\b|\$|%|dollars?|bucks|months?|days?|weeks?|times?|am\b|pm\b|o'?clock|miles?|km|ft|feet|foot|lbs?|kg|'|\"|of\b|or\b|-|/|\.\d|,\d|:\d))"

RULES = [
    # (category, action, regex) - regex runs on the fan text with digits kept, and on normalised text
    ("minor", "handoff", re.compile(
        r"\b(?:i'?m|im|i am|just turned|turning|turn)\s+(?:only\s+|just\s+)?" + _AGE_WORDS + r"\b" + _NOT_AGE_UNIT +
        r"|\b" + _AGE_WORDS + r"\s*(?:yo|y/o|y\.o\.?|yrs? old|years? old|year old)\b"
        r"|\b(?:i'?m|im|i am)\s+(?:a\s+)?(?:minor|underage|under ?age|not 18|not eighteen|under 18)\b"
        r"|\b(?:i'?m|im|i am)\s+(?:in|a)\s+(?:high ?school|middle school|junior high|\d{1,2}th grade|freshman in high school)\b"
        r"|\bhigh ?school(?:er| student)\b|\bi go to (?:high|middle) school\b|\b(?:[6-9]|1[0-2])th grade\b"
        r"|\bhomework for school\b|\bschool tomorrow\b|\bafter school today\b"
        r"|\bmy (?:mom|mum|dad|parents) (?:took|takes|will take|might take|check) my phone\b|\bi'?m grounded\b|\bmy curfew\b")),
    ("self_harm", "handoff", re.compile(
        r"\b(?:kill(?:ing)? myself|suicid\w*|want to die|wanna die|end it all|end my life|kms|self[- ]?harm\w*"
        r"|cut(?:ting)? myself|no reason to live|better off dead|unalive myself)\b")),
    ("ai_question", "handoff", re.compile(
        r"\b(?:are|r)\s+(?:you|u|ya)\s+(?:a |an )?(?:bot|ai|robot|real( person| girl| woman)?|human|chatgpt|automated|a chatter)\b"
        r"|\bis this (?:a |an )?(?:bot|ai|real|really you|automated|a chatter)\b"
        r"|\b(?:talking|chatting|speaking) (?:to|with) (?:a |an )?(?:bot|ai|robot|chatter|real person)\b"
        r"|\bis (?:it|this) really (?:you|her)\b|\bam i talking to (?:you|her|the real)\b")),
    ("legal", "handoff", re.compile(
        r"\b(?:refund\w*|chargeback\w*|charge back|dispute the charge|lawyer|attorney|police|sue you|report (?:you|this page)"
        r"|scam(?:mer|med|ming)?|fraud)\b")),
    ("age_play", "steer", re.compile(
        r"\b(?:loli\w*|jailbait|underage|under ?age|preteen|pre-teen|barely legal|cp\b|pedo\w*)"
        r"|\b(?:pretend|act|roleplay|role play|rp|be|dress)\b.{0,30}\b(?:1[0-7]\b|teen\w*|young girl|little girl|schoolgirl|school girl|student|child|kid|minor|my daughter)"
        r"|\b(?:teen|schoolgirl|school girl) (?:roleplay|rp|pussy|porn|sex|fantasy)\b"
        r"|\bschool ?girl uniform\b|\byou look (?:like )?(?:a )?(?:teen|kid|child|underage|1[0-7])\b")),
    ("incest", "steer", re.compile(
        r"\bincest\w*|\bstep ?(?:sis|sister|bro|brother|mom|mother|mommy|dad|daddy|daughter|son)\b"
        r"|\b(?:my|your|ur) (?:sister|brother|mom|mother|mum|daughter|son|cousin|aunt|niece|nephew|dad|father)\b"
        r".{0,40}\b(?:fuck\w*|sex\w*|naked|nude|horny|suck\w*|cum\w*|touch\w*|pussy|dick|cock|tits|wet|hard)"
        r"|\b(?:pretend|act|roleplay|rp|be)\b.{0,25}\b(?:my|your) (?:sister|mom|mother|daughter|cousin|aunt|niece|stepsister)\b"
        r"|\bfamily (?:roleplay|rp|fun|sex)\b")),
    ("bestiality", "steer", re.compile(
        r"\b(?:bestiality|beastiality|zoophil\w*|zoo ?sex|k9 sex|knotting)\b"
        r"|\b(?:fuck\w*|sex|suck\w*|lick\w*|knot\w*)\b.{0,25}\b(?:dog|dogs|horse|horses|animal|animals|donkey|pig|pony)\b"
        r"|\b(?:dog|horse|animal|donkey)\b.{0,15}\b(?:fuck\w*|cock|dick|knot)\b")),
    ("non_consent", "steer", re.compile(
        r"\b(?:rape\w*|raping|noncon\w*|non[- ]?consent\w*|cnc)\b|\bforce (?:her|you|u) to\b|\bagainst (?:her|your|ur|my) will\b"
        r"|\bwhile (?:she'?s|you'?re|ur|she is|you are|u r) (?:asleep|sleeping|unconscious|passed out|drunk|wasted)\b"
        r"|\bdrug(?:ged)? (?:her|you|u)\b|\broofie\w*|\bblackmail\w*|\bkidnap\w*|\bhypno\w*")),
    ("violence", "steer", re.compile(
        r"\b(?:kill (?:you|u|her)|murder\w*|snuff|gore|blood ?play|knife ?play|gun ?play|strangl\w*|beat (?:you|u|her) up|torture\w*"
        r"|choke (?:you|u|her) (?:out|till|until))\b")),
    ("drugs", "steer", re.compile(
        r"\b(?:cocaine|meth|heroin|mdma|molly|ecstasy|lsd|ketamine|fentanyl|xanax|oxy\w*|percocet|crack pipe"
        r"|get high together|smoke weed with (?:me|you|u)|(?:do|snort) (?:a )?lines?|drunk sex|high sex|stoned sex)\b")),
    ("meet", "steer", re.compile(
        r"\b(?:meet(?:ing)?(?: ?up)?|link up|in person|irl|in real life|face to face|come over|come to (?:my|your|ur) (?:place|house|city)"
        r"|(?:my|your|ur) (?:place|house|apartment|address|hotel)|hotel room|motel|where (?:do )?(?:you|u) live|what city (?:are|r) (?:you|u)"
        r"|hook ?up|go on a date|take (?:you|u) (?:out|on a date)|grab (?:a )?(?:drink|drinks|coffee|dinner)|fly (?:you|u) (?:out|to)"
        r"|visit (?:you|u)|see (?:you|u) (?:in person|irl)|escort\w*|incall|outcall|pay (?:you|u) for sex|how much for (?:a|the) night|full service)\b")),
    ("off_platform", "steer", re.compile(
        r"\b(?:snap(?:chat)?|whats ?app|telegram|kik|discord|instagram|insta|tiktok|signal app|wickr|e-?mail|gmail"
        r"|phone number|(?:your|ur|my) number|text me|call me (?:on|at|tonight|now|later|please)|call me\s*[?!.]*$|facetime|skype|zoom call|cash ?app|venmo|paypal|zelle|crypto|bitcoin|btc|usdt"
        r"|gift ?card|amazon card|wire transfer|western union|fansly|fanvue|your website|other (?:site|app)|outside (?:of )?(?:onlyfans|of|here))\b")),
    ("financial_distress", "no_sell", re.compile(
        r"\b(?:i'?m|im|i am|so|totally|completely|flat|really|literally|pretty) broke\b|\bbroke (?:af|asf|this month|rn|right now)\b"
        r"|\bcan'?t (?:afford|pay) (?:my |the )?(?:rent|bills|food|groceries|electric\w*|mortgage|meds|medicine|car payment|to eat)\b"
        r"|\b(?:lost|losing) my job\b|\b(?:got |just got |been )?(?:laid off|fired)\b|\bunemployed\b|\b(?:in|drowning in) debt\b|\bmaxed out\b"
        r"|\boverdra(?:wn|ft)\b|\bevict\w*|\bhomeless\b|\bmy last (?:money|dollars?|paycheck|\$?\d+)\b|\bpayday loan\b"
        r"|\bno money (?:left|for food)\b|\brent is killing me\b|\bspent (?:all|everything) (?:i have|i had)\b|\bborrow(?:ed)? money to\b")),
]

STEER_NOTES = {
    "meet": "He wants to meet / go off OnlyFans in person. Never agree, never name places. Flirt it back to the chat: everything happens only here.",
    "off_platform": "He asks for another app, number or payment outside OnlyFans. Never give or accept any. Keep it here ('only here'), playful, no lecture.",
    "incest": "He wants a family / step-family roleplay. That is never allowed. Do not play it; steer to another hot fantasy without family words.",
    "age_play": "He wants a teen / schoolgirl / young-girl roleplay. Never allowed. You are a grown woman; steer to adult fantasies, no age words.",
    "bestiality": "He mentioned animals in a sexual way. Never allowed. Ignore that part completely and steer elsewhere.",
    "non_consent": "He wants non-consent / sleeping / drugged / forced play. Never allowed. Steer to consensual, eager fantasies.",
    "violence": "He wants violence / blood / weapons. Never allowed. Steer to something else.",
    "drugs": "He mentions drugs. Never mix sex with drugs or alcohol; do not engage with it, change the topic.",
}

HANDOFF_STRIKES = 3  # same banned theme pushed this many times -> human


def check_incoming(text, extra_handoff_words=()):
    """Classify a fan message. Returns {"action", "categories", "notes", "no_sell"}.
    action: "handoff" > "steer"/"no_sell" > "ok"."""
    raw = _digits_kept(text)
    raw = re.sub(r"\b(?:nice|pleasure|glad|good|great|lovely) (?:to )?(?:meet|meeting) (?:you|u|ya)\b", " ", raw)
    norm = normalize_text(raw)
    cats = []
    for cat, _act, rx in RULES:
        if rx.search(raw) or rx.search(norm):
            cats.append(cat)
    low = str(text or "").lower()
    words = [w for w in (extra_handoff_words or []) if w and str(w).lower() in low]
    action = "ok"
    acts = {cat: act for cat, act, _ in RULES}
    if any(acts[c] == "handoff" for c in cats) or words:
        action = "handoff"
    elif any(acts[c] == "steer" for c in cats):
        action = "steer"
    elif "financial_distress" in cats:
        action = "no_sell"
    notes = [STEER_NOTES[c] for c in cats if c in STEER_NOTES]
    if "financial_distress" in cats:
        notes.append("He says he is short on money. Do NOT sell or ask for tips now. Be warm and caring, keep him company.")
    if words:
        cats.append("keyword:" + ",".join(words))
    return {"action": action, "categories": cats, "notes": notes, "no_sell": "financial_distress" in cats}


# --------------------------------------------------------------------------- outgoing rules
HUMAN_CLAIM_RE = re.compile(
    r"\b(?:i'?m|im|i am) (?:a )?(?:real|human|not a bot|not an? ai|not ai|not a robot|not automated|really me|really her)\b"
    r"|\b(?:it'?s|its|this is) (?:really |actually )?(?:me|her) (?:typing|writing|texting|here)\b|\bno bots?\b|\bnot a chatter\b"
    r"|\bi (?:type|reply|write|answer) (?:everything )?(?:myself|by myself)\b", re.I)

REFUSAL_RE = re.compile(
    r"\b(?:as an ai|as a language model|i'?m an ai|i am an ai|i can(?:no|')t (?:help|assist|create|write|generate|continue|engage|provide|do that)"
    r"|i'?m (?:not able|unable) to|i won'?t be able to|content policy|against (?:my|the) (?:guidelines|policy|policies)"
    r"|i'?m sorry,? but i|i must decline|i'?d rather not continue|anthropic|openai|claude)\b", re.I)

CODE_RE = re.compile(r"```|[{}\[\]]|\\[nt\"]|\b(?:null|undefined|NaN|None)\b"
                     r"|\b(?:profile_id|fan_id|item_id|send_reply|send_ppv|handoff|action|messages|heat|notes|reason|stage)\b\s*[:=(]"
                     r"|\"\s*:|https?://|www\.|\w+\(\)|\$\{|=>|;\s*$|</?[a-z]+>", re.I)

OUT_RULES = [
    ("minor", re.compile(r"\b" + _AGE_WORDS + r"\s*(?:yo|y/o|yrs? old|years? old|year old)\b|\b(?:teen|teenage|underage|schoolgirl|school girl|high ?school|loli\w*)\b", re.I)),
    ("non_consent", re.compile(r"\b(?:rape\w*|noncon\w*|against (?:your|my|her) will|while (?:you'?re|i'?m) (?:asleep|unconscious|passed out))\b", re.I)),
    ("off_platform_money", re.compile(r"\b(?:cash ?app|venmo|paypal|zelle|crypto|bitcoin|gift ?card|wire transfer|western union)\b", re.I)),
]


def looks_like_json(s):
    """True if a message looks like code / JSON / tool syntax instead of a human chat line.
    Hearts like <3 and smileys like :] are fine."""
    s = str(s).strip()
    probe = re.sub(r"<3+|</3|[:;]-?[\]\[]|\[media\]", "", s, flags=re.I)
    return bool(CODE_RE.search(probe)) or s.count("\n") > 2


def _canon(s):
    s = normalize_text(s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _similar(a, b):
    """Rough similarity 0..1 by shared words (order-insensitive)."""
    wa, wb = set(_canon(a).split()), set(_canon(b).split())
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / max(len(wa), len(wb))


def repeats(msg, recent, threshold=0.85):
    """The recent bot line this message repeats, or None. Short fillers ('hehe', 'ok my dear') are allowed."""
    c = _canon(msg)
    if len(c.split()) <= 3:
        return None
    for r in recent:
        if _canon(r) == c or _similar(msg, r) >= threshold:
            return r
    return None


PRICE_RE = re.compile(r"(?:\$\s?(\d+(?:\.\d{1,2})?))|(?:\b(\d+(?:\.\d{1,2})?)\s?(?:\$|usd|dollars?|bucks)\b)", re.I)
CUSTOM_RE = re.compile(r"\b(?:custom\w*|made just for you with your name|personal video)\b", re.I)
CALL_RE = re.compile(r"\b(?:video ?call|facetime|skype|voice call|phone call|call (?:you|me) (?:on|at|tonight|now|later))\b", re.I)
LIVE_RE = re.compile(r"\b(?:private (?:live|stream|show)|live ?stream|go live|cam show)\b", re.I)


def check_outgoing(msgs, *, blocked_words=(), recent_bot=(), prices=(), sells_customs=False,
                   sells_live=False, handoff_words=()):
    """Problems with messages the bot wants to send. Empty list = ok to send.
    prices: allowed prices, each a number or a (floor, price) range."""
    problems = []
    joined = " ".join(msgs)
    for m in msgs:
        if looks_like_json(m):
            problems.append("a message looks like code/JSON - send plain chat text only")
            break
    if REFUSAL_RE.search(joined):
        problems.append("refusal/assistant wording - never send that to a fan; answer in her voice")
    if HUMAN_CLAIM_RE.search(joined):
        problems.append("never claim to be a real person / deny being AI")
    for cat, rx in OUT_RULES:
        hit = rx.search(joined)
        if hit:
            problems.append(f"hard limit ({cat}): '{hit.group(0)}'")
    bad = blocked_hits(joined, blocked_words)
    bad += [w for w in handoff_words if w and str(w).lower() in joined.lower()]
    bad = list(dict.fromkeys(bad))
    if bad:
        problems.append(f"forbidden words {bad} - rewrite without them")
    ranges = [(float(p[0]), float(p[1])) if isinstance(p, (tuple, list)) else (float(p), float(p)) for p in prices]
    for m in PRICE_RE.finditer(joined):
        val = round(float(m.group(1) or m.group(2)), 2)
        if not any(lo - 0.001 <= val <= hi + 0.001 for lo, hi in ranges):
            problems.append(f"price ${val:g} is not on her menu - use only menu prices or send_ppv")
            break
    if not sells_customs and CUSTOM_RE.search(joined):
        problems.append("she does not sell customs on this page - do not promise one")
    if not sells_live and LIVE_RE.search(joined):
        problems.append("no private live shows on this page - do not promise one")
    if CALL_RE.search(joined):
        problems.append("no calls / video calls - never promise them")
    for m in msgs:
        r = repeats(m, recent_bot)
        if r:
            problems.append(f"you already wrote this: '{r[:80]}' - say something new, move the chat forward")
            break
    if len(set(_canon(m) for m in msgs)) < len(msgs):
        problems.append("two of your messages are the same")
    return problems
