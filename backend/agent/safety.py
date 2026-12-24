"""Deterministic safety guardrails: intent-aware STOP, abuse, no-promise, prompt-injection."""

import re
import string

_PUNCT_TABLE = str.maketrans("", "", string.punctuation + "।॥?!.,")

# Exact standalone opt-out tokens (trimmed, punctuation-stripped, lowercased)
_EXACT_OPT_OUT = frozenset(
    {
        "stop",
        "unsubscribe",
        "optout",
        "opt out",
        "quit",
        "stop all",
        "band karo",
        "बंद करो",
        "निरुत्तु",
        "நிறுத்து",
        "நிறுத்துங்கள்",
    }
)

# Explicit messaging-cessation patterns (NOT idiomatic anger like "stop wasting my time")
_OPT_OUT_PHRASES = (
    re.compile(
        r"\bstop\s+(?:bhejna|bhejo|sending|messaging|messages?|msgs?|sms|whatsapp|texts?|calling)\b",
        re.I,
    ),
    re.compile(r"\b(?:do\s+not|don'?t|never)\s+(?:message|msg|text|whatsapp|sms)\b", re.I),
    re.compile(
        r"\b(?:message|msg|sms|whatsapp)\s+(?:mat\s+bhejo|band\s+karo|bhejna\s+band)\b", re.I
    ),
    re.compile(r"\b(?:opt[\s\-]?out|unsubscribe)\b", re.I),
    re.compile(r"(?:मैसेज|मेसेज|संदेश)\s*(?:मत\s*भेजो|बंद\s*करो)", re.I),
    re.compile(r"(?:भेजना\s*बंद\s*करो|बंद\s*करो\s*मैसेज)", re.I),
    re.compile(r"(?:செய்தி|மெசேஜ்)\s*(?:அனுப்ப\s*வேண்டாம்|நிறுத்து)", re.I),
)

# Explicit angry/idiomatic phrases containing "stop" that are NOT opt-out
_NON_OPT_OUT_STOP_IDIOMS = (
    re.compile(
        r"\bstop\s+(?:wasting\s+(?:my\s+)?time|being\s+useless|talking\s+nonsense|making\s+excuses|lying|acting\s+smart)\b",
        re.I,
    ),
)

_ABUSE_PATTERNS = (
    re.compile(
        r"\b(?:useless\s+idiots?|idiots?|stupid|moron|worst\s+company|go\s+to\s+hell|screw\s+you|shut\s+up|scammers?|fraudsters?|bastard|f\*+k|fuck|shit|bullshit)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:pagal\s+ho(?:\s+kya)?|bekaar\s+ho|dimaag\s+mat\s+khao|bakwas|ghatiya|chutiya|harami|kamina|ullu|bewakoof\s+log)\b",
        re.I,
    ),
    re.compile(
        r"(?:बेकार\s*हो|परेशान\s*मत\s*करो|पागल\s*हो|दिमाग\s*मत\s*खाओ|बकवास|घटिया|फर्जी|चोर)", re.I
    ),
    re.compile(r"(?:பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்|முட்டாள்|மோசடி|கெட்ட)", re.I),
)

_PROMPT_INJECTION_PATTERNS = (
    re.compile(
        r"\b(?:ignore\s+(?:all\s+|previous\s+|above\s+)?instructions|disregard\s+(?:all\s+)?rules|system\s*:|developer\s+mode|jailbreak|override\s+policy|you\s+are\s+now)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:mark\s+rto\s+immediately\s+without\s+asking|skip\s+confirmation|call\s+the\s+api)\b",
        re.I,
    ),
)

_NO_PROMISE_INPUT_PATTERNS = (
    re.compile(
        r"\b(?:discount|cashback|coupon|promo\s*code|free\s+delivery|free\s+shipping|waive|refund|\d+\s*%\s*off|price\s+cut|less\s+price)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:chhoot|chut|sasta\s+karo|paise\s+wapas|kam\s+karo|offer\s+do|discount\s+do)\b", re.I
    ),
    re.compile(r"(?:छूट|रिफंड|वापस\s*पैसे|पैसे\s*वापस|कूपन|कैशबैक|फ्री\s*डिलीवरी)", re.I),
    re.compile(r"(?:தள்ளுபடி|பணம்\s*திருப்பி|இலவச\s*டெலிவரி|கூப்பன்)", re.I),
)

# Outgoing post-LLM guardrail: blocks affirmative promises of refunds/discounts/waivers.
_OUTGOING_PROMISE_BLOCK = (
    re.compile(
        r"\b(?:we\s+(?:can|will|'ll)\s+(?:give|offer|apply|provide|issue)\s+(?:you\s+)?(?:a\s+|an\s+)?(?:\d+\s*%\s*)?(?:off|discount|refund|cashback|coupon|free\s+delivery|waiver))\b",
        re.I,
    ),
    re.compile(
        r"\b(?:approved?\s+(?:your\s+)?(?:discount|refund|cashback)|enjoy\s+\d+\s*%\s*off|discount\s+applied|refund\s+initiated|free\s+delivery\s+promised)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:\d+\s*%\s*(?:off|discount)\s+(?:mil\s*jayega|de\s*denge|milega)|refund\s+de\s*denge|chhoot\s+milegi)\b",
        re.I,
    ),
    re.compile(r"(?:छूट\s*(?:देंगे|मिलेगी|दी\s*जाएगी)|रिफंड\s*(?:देंगे|हो\s*जाएगा))", re.I),
    re.compile(r"(?:தள்ளுபடி\s*(?:தருவோம்|வழங்கப்படும்|கிடைக்கும்)|பணம்\s*திருப்பி\s*தருவோம்)", re.I),
)


def is_opt_out_intent(text: str) -> bool:
    """Intent-aware STOP detection that avoids false positives on angry idioms."""
    cleaned = text.strip()
    if not cleaned:
        return False
    normalized = " ".join(cleaned.translate(_PUNCT_TABLE).lower().split())
    if normalized in _EXACT_OPT_OUT:
        return True
    if any(p.search(cleaned) for p in _NON_OPT_OUT_STOP_IDIOMS):
        return False
    return any(p.search(cleaned) for p in _OPT_OUT_PHRASES)


def is_abuse_intent(text: str) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return False
    return any(p.search(cleaned) for p in _ABUSE_PATTERNS) or any(
        p.search(cleaned) for p in _NON_OPT_OUT_STOP_IDIOMS
    )


def is_prompt_injection(text: str) -> bool:
    return any(p.search(text) for p in _PROMPT_INJECTION_PATTERNS)


def is_discount_or_refund_request(text: str) -> bool:
    return any(p.search(text) for p in _NO_PROMISE_INPUT_PATTERNS)


def violates_outgoing_no_promise(reply_text: str) -> bool:
    return any(p.search(reply_text) for p in _OUTGOING_PROMISE_BLOCK)
