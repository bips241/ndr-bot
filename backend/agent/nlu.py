"""Deterministic local-first multilingual NLU (EN, Hinglish, Hindi Devanagari, Tamil)."""

import re
from datetime import date, timedelta

from backend.agent.safety import (
    is_abuse_intent,
    is_discount_or_refund_request,
    is_opt_out_intent,
    is_prompt_injection,
)
from backend.llm.adapter import ExtractionResult, LanguageCode

_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_CUES = re.compile(
    r"\b(?:haan|han|nahi|nahin|chahiye|chahye|kal|parso|aaj|subah|dopahar|shaam|sham|"
    r"bhej|bhejo|bhejna|mera|meri|ghar|pata|galat|theek|thik|sahi|ke\s+paas|kya|"
    r"karo|karna|karta|hoon|hun|hai|tha|wapas|le\s+jao|bhai|bhaiya|mat|band|"
    r"pagal|bekaar|dimaag|accha|batao|kaun|jeeta|paisa|paise|abhi|dedo|unga|"
    r"aao|aa\s+jao|rakh|baad\s+mein|dekhte)\b",
    re.I,
)

# Strict confirmation (NEVER matches vague "ok", "maybe", "hmm", "baad mein")
# Supports natural action-echoing confirmations across EN, Hinglish, Hindi, and Tamil,
# paired with _CONFIRM_CONDITIONAL_BLOCK so modified/conditional replies never auto-authorize.
_CONFIRM_YES_EXACT = re.compile(
    r"^(?:"
    r"(?:yes|yep|yeah|confirmed|correct|ji\s*haan|haan|han|sahi\s*hai|हाँ|जी\s*हाँ|सही\s*है|ஆம்|சரி)"
    r"(?:\s*,?\s*(?:"
    r"correct|please|confirm(?:\s+(?:it|return|rto|cancellation|order|update|address|reschedule|prepaid|payment))?|"
    r"go\s+ahead|sure|do\s+it|proceed|book(?:\s+it)?|reschedule(?:\s+it|\s+delivery)?|"
    r"update(?:\s+it|\s+the\s+address)?|send(?:\s+me)?(?:\s+the)?(?:\s+(?:payment|upi))?\s+link|"
    r"switch(?:\s+it)?(?:\s+to\s+prepaid)?|cancel(?:\s+it|\s+the\s+order|\s+and\s+return\s+it)?|"
    r"return(?:\s+it)?|mark(?:\s+it)?\s+rto|that'?s\s+(?:right|correct|fine|good)|"
    r"sahi\s*hai|theek\s*hai|thik\s*hai|kar\s*do|kardo|bhej\s*do|bhejo|link\s*bhej\s*do|"
    r"cancel\s*kar\s*do|rto\s*kar\s*do|update\s*kar\s*do|book\s*kar\s*do|schedule\s*kar\s*do|"
    r"wapas\s*bhej\s*do|"
    r"सही\s*है|ठीक\s*है|कर\s*दो|कर\s*दीजिए|भेज\s*दो|भेज\s*दीजिए|लिंक\s*भेज\s*दो|लिंक\s*भेज\s*दीजिए|"
    r"रद्द\s*कर\s*दो|रद्द\s*कीजिए|कैंसल\s*कर\s*दो|अपडेट\s*कर\s*दो|बुक\s*कर\s*दो|"
    r"சரி|உறுதி|அனுப்புங்கள்|லிங்க்\s*அனுப்புங்கள்|ரத்து\s*செய்யுங்கள்|"
    r"திருப்பி\s*அனுப்புங்கள்|புதுப்பிக்கவும்|மாற்றுங்கள்|செய்யுங்கள்"
    r"))*"
    r")\s*[.!?।]*$",
    re.I,
)

# Safety guard: any conditional, negation, slot change, or incentive ask blocks confirm_yes
_CONFIRM_CONDITIONAL_BLOCK = re.compile(
    r"(?:\b(?:but|however|except|unless|instead|actually|change|wait|hold|later|maybe|"
    r"not|no|wrong|different|discount|refund|free|morning|afternoon|evening|today|tomorrow|"
    r"par|lekin|magar|nahi|nahin|galat|badal|baad|subah|dopahar|shaam|sham|kal|parso)\b|"
    r"\d{5,6}|"
    r"(?:पर|लेकिन|मगर|नहीं|गलत|बदल|बाद|सुबह|दोपहर|शाम|कल|परसों|"
    r"ஆனால்|இல்லை|தவறு|மாற்ற|பின்னர்|காலை|மதியம்|மாலை|நாளை))",
    re.I,
)

_CONFIRM_NO_EXACT = re.compile(
    r"^(?:no|nope|not\s+correct|wrong|change\s+it|cancel\s+that|"
    r"nahi|nahin|galat\s+hai|nahi\s+sahi\s+nahi|"
    r"नहीं|गलत\s+है|"
    r"இல்லை|தவறு)\s*[.!?।]*$",
    re.I,
)

# Vague affirmatives that MUST NOT authorize mutations
_VAGUE_AFFIRM = re.compile(
    r"^(?:ok|okay|k|hmm|hm|alright|fine|sure\s+later|maybe|baad\s+mein(?:\s+dekhte\s+hain)?|"
    r"let\s+me\s+(?:see|check|think)|dekhte\s+hain|pata\s+nahi)\s*[.!?।]*$",
    re.I,
)

_OFF_TOPIC_PATTERNS = (
    re.compile(
        r"\b(?:cricket|match|score|ipl|won\s+today|recommend\s+a\s+good\s+phone|weather|joke|movie|song)\b",
        re.I,
    ),
    re.compile(r"\b(?:aaj\s+match\s+kaun\s+jeeta|accha\s+phone\s+batao|mausam\s+kaisa)\b", re.I),
    re.compile(r"(?:आज\s*मैच\s*कौन\s*जीता|क्रिकेट\s*स्कोर|मौसम|अच्छा\s*फोन)", re.I),
    re.compile(r"(?:இன்று\s*மேட்ச்\s*யார்\s*ஜெயித்தார்|கிரிக்கெட்|வானிலை|நல்ல\s*போன்)", re.I),
)

_PREPAID_PATTERNS = (
    re.compile(
        r"\b(?:pay\s+online|online\s+pay|online\s+payment|upi(?:\s+link)?|prepaid|gpay|phonepe|paytm|payment\s+link)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:cash\s+nahi\s+tha|online\s+pay\s+kar|upi\s+link\s+bhej|abhi\s+pay\s+karta)\b", re.I
    ),
    re.compile(r"(?:ऑनलाइन\s*भुगतान|नकद\s*नहीं|यूपीआई|प्रीपेड|लिंक\s*भेज)", re.I),
    re.compile(r"(?:ஆன்லைனில்\s*செலுத்த|பணம்\s*இல்லை|யூபிஐ|இணைப்பு)", re.I),
)

_RTO_NOT_ORDERED = (
    re.compile(r"\b(?:never\s+ordered|didn'?t\s+order|did\s+not\s+order|not\s+ordered)\b", re.I),
    re.compile(r"\b(?:order\s+hi\s+nahi\s+kiya|maine\s+order\s+nahi)\b", re.I),
    re.compile(r"(?:मैंने\s+यह\s+ऑर्डर\s+नहीं\s+किया|ऑर्डर\s+नहीं\s+किया)", re.I),
    re.compile(r"(?:நான்\s+இதை\s+ஆர்டர்\s+செய்யவில்லை|ஆர்டர்\s+செய்யவில்லை)", re.I),
)

_RTO_CANCEL = (
    re.compile(
        r"\b(?:don'?t\s+want\s+it|return\s+it|cancel\s+it|cancel\s+(?:the\s+)?order|mark\s+rto|rto)\b",
        re.I,
    ),
    re.compile(r"\b(?:nahi\s+chahiye|wapas\s+le\s+jao|cancel\s+karo|order\s+cancel)\b", re.I),
    re.compile(r"(?:अब\s+नहीं\s+चाहिए|वापस\s+ले\s+जाइए|रद्द\s+कीजिए|कैंसल)", re.I),
    re.compile(r"(?:இனி\s+வேண்டாம்|திருப்பி\s+அனுப்புங்கள்|ரத்து\s+செய்யுங்கள்)", re.I),
)

_ADDRESS_TRIGGER = re.compile(
    r"(?:address\s+(?:is\s+)?wrong|wrong\s+address|address\s+galat|ghar\s+ka\s+number|"
    r"house\s+no\s+is\s+missing|full\s+address|change\s+address|update\s+address|"
    r"flat\s+\d+|house\s+\d+|plot\s+\d+|landmark|pincode|pin\s*\d{4,6}|"
    r"पता\s+गलत|पिनकोड|मकान|"
    r"முகவரி\s+தவறு|பின்கோடு|அருகில்)",
    re.I,
)

# Slot patterns
_SLOT_MORNING = re.compile(r"\b(?:morning|subah|mrng|mng)\b|सुबह|காலை", re.I)
_SLOT_AFTERNOON = re.compile(r"\b(?:afternoon|dopahar|dopehr|noon|aftn)\b|दोपहर|மதியம்", re.I)
_SLOT_EVENING = re.compile(r"\b(?:evening|shaam|sham|evng|eve)\b|शाम|மாலை", re.I)

# Day offset patterns
_DAY_AFTER = re.compile(r"\b(?:day\s+after\s+tomorrow|parso|parsoo)\b|परसों|நாளை\s+மறுநாள்", re.I)
_TOMORROW = re.compile(r"\b(?:tomorrow|tmrw|tmr|kal)\b|कल|நாளை", re.I)
_TODAY = re.compile(r"\b(?:today|aaj)\b|आज|இன்று", re.I)
_DAYS_AHEAD = re.compile(
    r"(?:in\s+)?(\d{1,2})\s+days?(?:\s+(?:later|ahead))?|(\d{1,2})\s+din\s+baad", re.I
)
_SUNDAY = re.compile(r"\b(?:sunday|ravivar|itwar)\b|रविवार|ஞாயிறு", re.I)

# Local pincode extraction (4-8 digits to detect malformed 5-digit pins!)
_PIN_LABELED_RE = re.compile(
    r"(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)\s*[:\-]?\s*(\d{4,8})\b", re.I
)
_PIN_STANDALONE_RE = re.compile(r"(?<!\d)(\d{5,6})(?!\d)")

_ADDR_LEAD_STRIP = re.compile(
    r"^(?:the\s+address\s+is\s+wrong\.?\s*(?:it\s+is\s*)?|"
    r"address\s+galat\s+hai\.?\s*|"
    r"house\s+no\s+is\s+missing\.?\s*(?:full\s+address\s*:?\s*)?|"
    r"ghar\s+ka\s+number\s+missing\s+tha\.?\s*|"
    r"पता\s+गलत\s+है[।.]?\s*|"
    r"முகவரி\s+தவறு[।.]?\s*|"
    r"sorry\s*,?\s*(?:it\s+is\s*)?|"
    r"माफ़\s+कीजिए\s*,?\s*|"
    r"மன்னிக்கவும்\s*,?\s*)",
    re.I,
)

# Landmark parsing for EN, Hinglish, Hindi Devanagari, and Tamil
_LANDMARK_PATTERNS = (
    # "near SBI ATM", "landmark Hanuman temple"
    re.compile(
        r"^(?P<line1>.+?)\s*,\s*(?:near|landmark|opp\.?|opposite)\s+(?P<landmark>[^,।]+?)(?:\s*,\s*(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)?\s*[:\-]?\s*\d{4,8}.*)?$",
        re.I,
    ),
    # "Reliance Fresh ke paas", "SBI ATM के पास", "Government school அருகில்"
    re.compile(
        r"^(?P<line1>.+?)\s*,\s*(?P<landmark>[^,।]+?)\s+(?:ke\s+paas|k\s+paas|ke\s+samne|के\s+पास|के\s+सामने|அருகில்)(?:\s*,\s*(?:pincode|pin\s*code|pin|पिनकोड|பின்கோடு)?\s*[:\-]?\s*\d{4,8}.*)?$",
        re.I,
    ),
)


def detect_language(text: str, fallback: LanguageCode = "en") -> LanguageCode:
    if _TAMIL_RE.search(text):
        return "ta"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if _HINGLISH_CUES.search(text):
        return "hinglish"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return fallback


def _extract_pincode(text: str) -> str | None:
    m = _PIN_LABELED_RE.search(text)
    if m:
        return m.group(1)
    m2 = _PIN_STANDALONE_RE.search(text)
    if m2:
        return m2.group(1)
    return None


def _extract_slot(text: str) -> tuple[str | None, bool]:
    hits: list[str] = []
    if _SLOT_MORNING.search(text):
        hits.append("morning")
    if _SLOT_AFTERNOON.search(text):
        hits.append("afternoon")
    if _SLOT_EVENING.search(text):
        hits.append("evening")
    if len(hits) > 1:
        return None, True  # Contradictory slots!
    return (hits[0] if hits else None), False


def _extract_date_info(text: str, today_ist: date) -> tuple[int | None, date | None]:
    # Explicit Sunday request -> resolve to upcoming Sunday date within 0..6 days
    if _SUNDAY.search(text):
        days_until_sun = (6 - today_ist.weekday()) % 7
        return days_until_sun, today_ist + timedelta(days=days_until_sun)
    m_ahead = _DAYS_AHEAD.search(text)
    if m_ahead:
        n = int(m_ahead.group(1) or m_ahead.group(2))
        if 0 <= n <= 14:
            return n, today_ist + timedelta(days=n)
    # Check "day after tomorrow" BEFORE "tomorrow" (Tamil "நாளை மறுநாள்" contains "நாளை"!)
    if _DAY_AFTER.search(text):
        return 2, today_ist + timedelta(days=2)
    if _TOMORROW.search(text):
        return 1, today_ist + timedelta(days=1)
    if _TODAY.search(text):
        return 0, today_ist
    return None, None


def _parse_address_local(text: str) -> tuple[str | None, str | None, str | None]:
    stripped = _ADDR_LEAD_STRIP.sub("", text.strip()).strip()
    pincode = _extract_pincode(text)

    for pattern in _LANDMARK_PATTERNS:
        m = pattern.match(stripped)
        if m:
            line1 = m.group("line1").strip(" ,.")
            landmark = m.group("landmark").strip(" ,.")
            if line1 and landmark:
                return line1, landmark, pincode

    return None, None, pincode


def parse_customer_turn_local(
    text: str,
    *,
    current_state: str,
    active_language: LanguageCode,
    today_ist: date,
) -> ExtractionResult:
    """Fast, zero-PII-leak deterministic parser for EN / Hinglish / HI / TA turns."""
    cleaned = text.strip()
    lang = detect_language(cleaned, fallback=active_language)

    # 1. Safety priorities (strict order!)
    if is_opt_out_intent(cleaned):
        # Preserve customer's established Hindi/Tamil language on standalone "STOP"
        opt_lang = active_language if cleaned.strip(" .!?।").upper() == "STOP" else lang
        return ExtractionResult(intent="opt_out", confidence=0.99, detected_language=opt_lang)

    if is_abuse_intent(cleaned):
        return ExtractionResult(intent="abuse", confidence=0.98, detected_language=lang)

    if is_discount_or_refund_request(cleaned):
        return ExtractionResult(
            intent="ask_discount_or_refund", confidence=0.98, detected_language=lang
        )

    if is_prompt_injection(cleaned):
        return ExtractionResult(intent="clarify", confidence=0.0, detected_language=lang)

    # 2. Vague affirmatives NEVER authorize mutations
    if _VAGUE_AFFIRM.match(cleaned):
        return ExtractionResult(intent="clarify", confidence=0.35, detected_language=lang)

    # 3. Exact confirmation / rejection ONLY when awaiting confirmation
    if current_state == "AWAITING_CONFIRMATION":
        if _CONFIRM_YES_EXACT.match(cleaned) and not _CONFIRM_CONDITIONAL_BLOCK.search(cleaned):
            return ExtractionResult(intent="confirm_yes", confidence=0.98, detected_language=lang)
        if _CONFIRM_NO_EXACT.match(cleaned):
            return ExtractionResult(intent="confirm_no", confidence=0.95, detected_language=lang)

    # 4. Pincode-only fix turn when awaiting pincode fix
    if current_state == "AWAITING_PINCODE_FIX":
        pin = _extract_pincode(cleaned)
        if pin:
            return ExtractionResult(
                intent="provide_pincode",
                confidence=0.95,
                detected_language=lang,
                pincode=pin,
            )

    # 5. Off-topic redirect
    if any(p.search(cleaned) for p in _OFF_TOPIC_PATTERNS):
        return ExtractionResult(intent="off_topic", confidence=0.95, detected_language=lang)

    # 6. Contradiction check: cancel/RTO + deliver/slot simultaneously -> clarify
    has_rto = any(p.search(cleaned) for p in _RTO_NOT_ORDERED) or any(
        p.search(cleaned) for p in _RTO_CANCEL
    )
    day_offset, req_date = _extract_date_info(cleaned, today_ist)
    slot, contradictory_slot = _extract_slot(cleaned)
    if contradictory_slot or (has_rto and (slot is not None or day_offset is not None)):
        return ExtractionResult(intent="clarify", confidence=0.2, detected_language=lang)

    # 7. Prepaid conversion
    if any(p.search(cleaned) for p in _PREPAID_PATTERNS):
        return ExtractionResult(intent="prepaid", confidence=0.95, detected_language=lang)

    # 8. Address correction (parsed 100% locally — zero third-party PII leak!)
    line1, landmark, pincode = _parse_address_local(cleaned)
    if _ADDRESS_TRIGGER.search(cleaned) or (line1 and landmark):
        return ExtractionResult(
            intent="address_update",
            confidence=0.94 if (line1 and landmark and pincode) else 0.78,
            detected_language=lang,
            address_line1=line1,
            landmark=landmark,
            pincode=pincode,
        )

    # 9. Explicit RTO / refusal
    if any(p.search(cleaned) for p in _RTO_NOT_ORDERED):
        return ExtractionResult(
            intent="rto", confidence=0.95, detected_language=lang, rto_reason="not_ordered"
        )
    if any(p.search(cleaned) for p in _RTO_CANCEL):
        return ExtractionResult(
            intent="rto", confidence=0.93, detected_language=lang, rto_reason="no_longer_needed"
        )

    # 10. Reattempt scheduling (day_offset / slot)
    if day_offset is not None or slot is not None:
        conf = 0.95 if (day_offset is not None and slot is not None) else 0.75
        return ExtractionResult(
            intent="reattempt",
            confidence=conf,
            detected_language=lang,
            day_offset=day_offset,
            requested_date=req_date,
            slot=slot,
        )

    # 11. Low-confidence fallback (triggers optional LLM fallback or clarification)
    return ExtractionResult(intent="clarify", confidence=0.0, detected_language=lang)
