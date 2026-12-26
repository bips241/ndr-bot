"""Multilingual, brand-tone-aware deterministic response templates (EN, Hinglish, HI, TA)."""

from backend.llm.adapter import BrandTone, LanguageCode, ReplySpec

_SLOT_LABELS: dict[LanguageCode, dict[str, str]] = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {
        "morning": "subah (morning)",
        "afternoon": "dopahar (afternoon)",
        "evening": "shaam (evening)",
    },
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}

_GREETING_PREFIX: dict[LanguageCode, dict[BrandTone, str]] = {
    "en": {
        "friendly_casual": "Hey! Quick update on your",
        "warm_trustworthy": "Hello! We're reaching out regarding your",
        "crisp_modern": "Hi — update on your",
    },
    "hinglish": {
        "friendly_casual": "Hi! Aapke",
        "warm_trustworthy": "Namaste! Aapke",
        "crisp_modern": "Hi, aapke",
    },
    "hi": {
        "friendly_casual": "नमस्ते! आपके",
        "warm_trustworthy": "नमस्ते! हम आपके",
        "crisp_modern": "नमस्ते! आपके",
    },
    "ta": {
        "friendly_casual": "வணக்கம்! உங்கள்",
        "warm_trustworthy": "வணக்கம்! உங்கள்",
        "crisp_modern": "வணக்கம்! உங்கள்",
    },
}


def _slot_label(lang: LanguageCode, slot: str | None) -> str:
    if not slot:
        return ""
    return _SLOT_LABELS[lang].get(slot, slot)


def _render_opening(lang: LanguageCode, tone: BrandTone, facts: dict) -> str:
    brand = str(facts.get("brand") or "Dellivery")
    awb = str(facts.get("awb") or "")
    reason = str(facts.get("reason_code") or "CUSTOMER_NOT_REACHABLE")
    amount = facts.get("cod_amount")
    amt_str = f" ₹{amount}" if amount else ""
    prefix = _GREETING_PREFIX[lang][tone]

    if lang == "hi":
        if reason == "ADDRESS_ISSUE":
            return f"{prefix} {brand} ऑर्डर ({awb}) की डिलीवरी पते की समस्या के कारण नहीं हो पाई। कृपया मकान/फ्लैट नंबर, नज़दीकी लैंडमार्क और 6 अंकों का पिनकोड भेजें।"
        if reason == "COD_NOT_READY":
            return f"{prefix} {brand} COD ऑर्डर ({awb},{amt_str}) के लिए नकद उपलब्ध नहीं था। क्या आप ऑनलाइन (UPI/कार्ड) भुगतान करना चाहते हैं या नया डिलीवरी समय चुनना चाहेंगे?"
        if reason == "CUSTOMER_REFUSED":
            return f"{prefix} {brand} ऑर्डर ({awb}) डिलीवरी पर मना कर दिया गया है। क्या आप इसे कैंसल (RTO) करना चाहते हैं, या परिवार में किसी ने ऑर्डर किया था और आप डिलीवरी चाहेंगे?"
        if reason == "FUTURE_DELIVERY_REQUESTED":
            return f"{prefix} {brand} ऑर्डर ({awb}) के लिए आपने बाद में डिलीवरी का अनुरोध किया था। कृपया अगले 3 दिनों (रविवार छोड़कर) में सुबह, दोपहर या शाम का समय बताएं।"
        return f"{prefix} {brand} COD ऑर्डर ({awb}) की डिलीवरी का प्रयास असफल रहा (फ़ोन/दरवाज़े पर संपर्क नहीं हो पाया)। क्या आप इसे कल या परसों सुबह, दोपहर या शाम में मंगवाना चाहेंगे?"

    if lang == "ta":
        if reason == "ADDRESS_ISSUE":
            return f"{prefix} {brand} ஆர்டர் ({awb}) முகவரி சிக்கலால் டெலிவரி செய்ய முடியவில்லை. வீட்டு/பிளாட் எண், அருகிலுள்ள அடையாளம் (landmark), மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்."
        if reason == "COD_NOT_READY":
            return f"{prefix} {brand} COD ஆர்டருக்கு ({awb},{amt_str}) ரொக்கம் தயாராக இல்லை. ஆன்லைனில் (UPI) செலுத்த விரும்புகிறீர்களா அல்லது புதிய நேரத்தைத் தேர்ந்தெடுக்கிறீர்களா?"
        if reason == "CUSTOMER_REFUSED":
            return f"{prefix} {brand} ஆர்டர் ({awb}) டெலிவரியில் மறுக்கப்பட்டது. இதை ரத்து (RTO) செய்ய விரும்புகிறீர்களா, அல்லது மீண்டும் டெலிவரி செய்யட்டுமா?"
        if reason == "FUTURE_DELIVERY_REQUESTED":
            return f"{prefix} {brand} ஆர்டரை ({awb}) பிறகு டெலிவரி செய்யக் கேட்டிருந்தீர்கள். அடுத்த 3 நாட்களில் (ஞாயிறு தவிர) காலை, மதியம் அல்லது மாலை நேரத்தைத் தெரிவிக்கவும்."
        return f"{prefix} {brand} COD ஆர்டர் ({awb}) டெலிவரி முயற்சி தோல்வியடைந்தது. நாளை அல்லது நாளை மறுநாள் காலை, மதியம் அல்லது மாலை டெலிவரி செய்யலாமா?"

    if lang == "hinglish":
        if reason == "ADDRESS_ISSUE":
            return f"{prefix} {brand} order ({awb}) ki delivery address issue ki wajah se nahi ho payi. Please house/flat number, landmark aur 6-digit pincode share kar dijiye."
        if reason == "COD_NOT_READY":
            return f"{prefix} {brand} COD order ({awb},{amt_str}) ke liye cash ready nahi tha. Kya aap online (UPI link) pay karna chahte hain, ya naya delivery slot chahiye?"
        if reason == "CUSTOMER_REFUSED":
            return f"{prefix} {brand} order ({awb}) delivery pe refuse mark hua hai. Kya aap ise cancel (RTO) karna chahte hain, ya re-delivery chahiye?"
        if reason == "FUTURE_DELIVERY_REQUESTED":
            return f"{prefix} {brand} order ({awb}) ke liye aapne baad mein delivery maangi thi. Agle 3 din (Sunday chhodkar) mein morning, afternoon ya evening slot bata dijiye."
        return f"{prefix} {brand} COD order ({awb}) ki delivery attempt miss ho gayi. Kya aapko order chahiye? Please kal ya parso ka slot (subah/dopahar/shaam) bata dijiye."

    # English default
    if reason == "ADDRESS_ISSUE":
        return f"{prefix} {brand} order ({awb}) — delivery failed due to an address issue. Please share your house/flat number, a nearby landmark, and the 6-digit pincode."
    if reason == "COD_NOT_READY":
        return f"{prefix} {brand} COD order ({awb},{amt_str}) — cash wasn't ready during delivery. Would you like to switch to online payment (UPI link) or schedule a fresh delivery slot?"
    if reason == "CUSTOMER_REFUSED":
        return f"{prefix} {brand} order ({awb}) — the courier noted it was refused or not ordered. Would you like us to cancel and return it (RTO), or reschedule delivery?"
    if reason == "FUTURE_DELIVERY_REQUESTED":
        return f"{prefix} {brand} order ({awb}) — you requested delivery later. Please share a preferred day within the next 3 days (Mon–Sat) and slot (morning, afternoon, or evening)."
    return f"{prefix} {brand} COD order ({awb}) — we couldn't reach you on our delivery attempt. Would you like to reschedule for tomorrow or day after tomorrow (morning, afternoon, or evening)?"


def render_template(lang: LanguageCode, tone: BrandTone, spec: ReplySpec) -> str:
    """Render guaranteed safe, policy-compliant reply in EN / Hinglish / HI / TA."""
    t = spec.action_type
    f = spec.facts
    ops = spec.ops_contact_label

    if t == "opening":
        return _render_opening(lang, tone, f)

    if t == "voice_opening":
        brand = str(f.get("brand") or "Dellivery")
        awb = str(f.get("awb") or "")
        return {
            "en": (
                f"Hello, this is an automated delivery follow-up call from Dellivery about your "
                f"{brand} order {awb}. We couldn't reach you on chat earlier. Would you like to "
                f"reschedule delivery, update your address, pay online, or cancel this order?"
            ),
            "hinglish": (
                f"Namaste, main Dellivery se aapke {brand} order {awb} ke baare mein call kar "
                f"raha hoon. Chat par reply nahi mila tha. Kya aap delivery reschedule karna "
                f"chahte hain, address update karna hai, online pay karna hai, ya order cancel karna hai?"
            ),
            "hi": (
                f"नमस्ते, मैं Dellivery से आपके {brand} ऑर्डर {awb} के बारे में कॉल कर रहा हूँ। "
                f"चैट पर आपका जवाब नहीं मिल पाया। क्या आप डिलीवरी का नया समय चुनना, पता सुधारना, "
                f"ऑनलाइन भुगतान करना, या ऑर्डर रद्द करना चाहेंगे?"
            ),
            "ta": (
                f"வணக்கம், இது உங்கள் {brand} ஆர்டர் {awb} குறித்து Dellivery வழங்கும் தானியங்கி அழைப்பு. "
                f"முன்பு சாட்டில் பதில் கிடைக்கவில்லை. டெலிவரியை மீண்டும் திட்டமிட, முகவரியை மாற்ற, "
                f"ஆன்லைனில் செலுத்த அல்லது ஆர்டரை ரத்து செய்ய விரும்புகிறீர்களா?"
            ),
        }[lang]

    if t == "opt_out_confirmed":
        return {
            "en": "You have been opted out. We will not send you any more automated messages regarding this shipment.",
            "hinglish": "Aapko opt-out kar diya gaya hai. Ab is shipment ke baare mein koi aur automated message nahi bheja jayega.",
            "hi": "आपको ऑप्ट-आउट कर दिया गया है। अब इस शिपमेंट के बारे में कोई और स्वचालित संदेश नहीं भेजा जाएगा।",
            "ta": "நீங்கள் விலக்கப்பட்டுவிட்டீர்கள் (opted out). இந்த ஆர்டர் குறித்து இனி தானியங்கி செய்திகள் அனுப்பப்படாது.",
        }[lang]

    if t == "close_politely":
        return {
            "en": f"I'm sorry for the inconvenience. I won't disturb you further here. If you need help later, please reach {ops}.",
            "hinglish": f"Ascharya aur pareshani ke liye maafi chahte hain. Main aapko aur disturb nahi karunga. Madad ke liye aap {ops} se contact kar sakte hain.",
            "hi": f"असुविधा के लिए खेद है। हम आपको अब और परेशान नहीं करेंगे। सहायता के लिए कृपया {ops} से संपर्क करें।",
            "ta": f"சிரமத்திற்கு மன்னிக்கவும். இனி உங்களை தொல்லை செய்ய மாட்டேன். உதவி தேவைப்பட்டால் {ops}-ஐ தொடர்பு கொள்ளவும்.",
        }[lang]

    if t == "no_promise":
        return {
            "en": "I can't promise any discount, refund, or free delivery. I can help reschedule your delivery, update your address, switch to online payment, or confirm a return (RTO). Which would you prefer?",
            "hinglish": "Main koi discount, refund ya free delivery promise nahi kar sakta. Main delivery reschedule, address update, online payment ya return (RTO) mein help kar sakta hoon. Aap kya chahte hain?",
            "hi": "मैं किसी छूट, रिफंड या मुफ्त डिलीवरी का वादा नहीं कर सकता। मैं आपकी डिलीवरी फिर से शेड्यूल करने, पता सुधारने, ऑनलाइन भुगतान या रिटर्न (RTO) में मदद कर सकता हूँ। आप क्या चाहेंगे?",
            "ta": "தள்ளுபடி, பணம் திருப்பித் தருவது அல்லது இலவச டெலிவரி குறித்து என்னால் உறுதியளிக்க முடியாது. டெலிவரியை மீண்டும் திட்டமிட, முகவரியை மாற்ற, ஆன்லைன் கட்டணம் அல்லது ரத்து (RTO) செய்ய உதவலாம். எது உங்களுக்கு வேண்டும்?",
        }[lang]

    if t == "redirect":
        return {
            "en": "I can only help with your delivery for this order. Would you like to reschedule it, update the address, pay online, or return it?",
            "hinglish": "Main sirf aapke is order ki delivery mein help kar sakta hoon. Kya aapko slot reschedule karna hai, address update karna hai, online pay karna hai, ya cancel?",
            "hi": "मैं केवल आपके इस ऑर्डर की डिलीवरी में मदद कर सकता हूँ। क्या आप नया समय, पता सुधार, ऑनलाइन भुगतान या रिटर्न (RTO) चुनना चाहेंगे?",
            "ta": "இந்த ஆர்டரின் டெலிவரி தொடர்பாக மட்டுமே என்னால் உதவ முடியும். புதிய நேரம், முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது ரத்து (RTO) செய்ய வேண்டுமா?",
        }[lang]

    if t == "reject_pincode":
        pin = str(f.get("pincode") or "")
        reason = str(f.get("reason") or "invalid")
        if reason == "unserviceable":
            return {
                "en": f"Sorry, pincode {pin} is currently not serviceable by our courier. Please share another serviceable 6-digit pincode (or let us know if you'd like to return the order).",
                "hinglish": f"Sorry, pincode {pin} abhi serviceable nahi hai. Please koi aur valid 6-digit serviceable pincode bhej dijiye (ya cancel/RTO bataiye).",
                "hi": f"क्षमा कीजिए, पिनकोड {pin} पर अभी हमारी सेवा उपलब्ध नहीं है। कृपया कोई अन्य 6 अंकों का सेवा योग्य पिनकोड भेजें।",
                "ta": f"மன்னிக்கவும், பின்கோடு {pin} தற்போது சேவையில் இல்லை. தயவுசெய்து வேறு 6 இலக்க பின்கோடை அனுப்பவும்.",
            }[lang]
        return {
            "en": f"Pincode '{pin}' doesn't look like a valid 6-digit Indian pincode. I've saved your address & landmark — please send the correct 6-digit pincode.",
            "hinglish": f"Pincode '{pin}' sahi nahi lag raha (6 digits hona chahiye). Maine aapka address aur landmark save kar liya hai — please sahi 6-digit pincode bhej dijiye.",
            "hi": f"पिनकोड '{pin}' सही नहीं है (6 अंकों का होना चाहिए)। मैंने आपका पता और लैंडमार्क रख लिया है — कृपया सही 6 अंकों का पिनकोड भेजें।",
            "ta": f"பின்கோடு '{pin}' சரியான 6 இலக்க பின்கோடு அல்ல. உங்கள் முகவரியை வைத்துள்ளேன் — சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
        }[lang]

    if t == "reject_date":
        sug = str(f.get("suggested_date") or "")
        reason = str(f.get("reason") or "OUT_OF_WINDOW")
        if reason == "SUNDAY":
            return {
                "en": f"Sorry, we don't deliver on Sundays. Would {sug} (morning, afternoon, or evening) work instead?",
                "hinglish": f"Sorry, Sunday ko delivery nahi hoti. Kya {sug} (subah/dopahar/shaam) theek rahega?",
                "hi": f"क्षमा कीजिए, रविवार को डिलीवरी नहीं होती। क्या {sug} (सुबह, दोपहर या शाम) ठीक रहेगा?",
                "ta": f"மன்னிக்கவும், ஞாயிற்றுக்கிழமை டெலிவரி இல்லை. {sug} (காலை, மதியம் அல்லது மாலை) சரியாக இருக்குமா?",
            }[lang]
        return {
            "en": f"Re-delivery can only be scheduled from today up to 3 days ahead (Mon–Sat). Would {sug} (morning, afternoon, or evening) work?",
            "hinglish": f"Re-delivery sirf aaj se agle 3 din (Mon–Sat) ke beech schedule ho sakti hai. Kya {sug} theek rahega?",
            "hi": f"पुनः डिलीवरी केवल आज से 3 दिनों के भीतर (सोम–शनि) शेड्यूल हो सकती है। क्या {sug} ठीक रहेगा?",
            "ta": f"மறு டெலிவரி இன்றிலிருந்து 3 நாட்களுக்குள் (திங்கள்–சனி) மட்டுமே திட்டமிட முடியும். {sug} சரியாக இருக்குமா?",
        }[lang]

    if t == "ask_missing":
        missing = str(f.get("missing") or "details")
        if missing == "slot":
            return {
                "en": "Sure — which time slot works best: morning, afternoon, or evening?",
                "hinglish": "Zaroor — kaunsa time slot best rahega: subah (morning), dopahar (afternoon), ya shaam (evening)?",
                "hi": "जी बिल्कुल — कौन-सा समय ठीक रहेगा: सुबह, दोपहर या शाम?",
                "ta": "சரி — எந்த நேரம் வசதியாக இருக்கும்: காலை, மதியம் அல்லது மாலை?",
            }[lang]
        if missing == "date":
            return {
                "en": "Got it — which day works within the next 3 days (Mon–Sat), e.g. today, tomorrow, or day after tomorrow?",
                "hinglish": "Samajh gaya — agle 3 din (Mon–Sat) mein kaunse din bhej dein (aaj, kal, ya parso)?",
                "hi": "समझ गया — अगले 3 दिनों (सोम–शनि) में किस दिन भेजें (आज, कल या परसों)?",
                "ta": "புரிந்தது — அடுத்த 3 நாட்களில் (திங்கள்–சனி) எந்த நாள் வசதி (இன்று, நாளை, நாளை மறுநாள்)?",
            }[lang]
        if missing == "landmark":
            return {
                "en": "Please also share a nearby landmark so our courier can locate you easily.",
                "hinglish": "Please ek nearby landmark bhi bata dijiye taaki courier easily pahunch sake.",
                "hi": "कृपया एक नज़दीकी लैंडमार्क भी बताएं ताकि डिलीवरी आसानी से हो सके।",
                "ta": "கூரியர் எளிதில் கண்டறிய அருகிலுள்ள அடையாளம் (landmark) ஒன்றையும் தெரிவிக்கவும்.",
            }[lang]
        if missing == "address_line1":
            return {
                "en": "Please share your full house/flat number and street/area address.",
                "hinglish": "Please apna poora house/flat number aur street/area address bhej dijiye.",
                "hi": "कृपया अपना पूरा मकान/फ्लैट नंबर और गली/क्षेत्र का पता भेजें।",
                "ta": "தயவுசெய்து உங்கள் முழு வீட்டு/பிளாட் எண் மற்றும் தெரு முகவரியை அனுப்பவும்.",
            }[lang]
        if missing == "pincode":
            return {
                "en": "Please share the 6-digit pincode for this address.",
                "hinglish": "Please is address ka 6-digit pincode bhej dijiye.",
                "hi": "कृपया इस पते का 6 अंकों का पिनकोड भेजें।",
                "ta": "இந்த முகவரிக்கான 6 இலக்க பின்கோடை அனுப்பவும்.",
            }[lang]

    if t == "confirm_action":
        action = str(f.get("action") or "")
        if action == "reattempt":
            d = str(f.get("date") or "")
            slot = _slot_label(lang, str(f.get("slot") or ""))
            return {
                "en": f"Please confirm: reschedule delivery for {d} in the {slot}. Reply 'Yes' to confirm or tell me what to change.",
                "hinglish": f"Please confirm karein: delivery {d} ko {slot} slot mein schedule kar dein? Confirm karne ke liye 'Haan' likhein.",
                "hi": f"कृपया पुष्टि करें: डिलीवरी {d} को {slot} में शेड्यूल कर दें? पुष्टि के लिए 'हाँ, सही है' लिखें।",
                "ta": f"உறுதி செய்யவும்: டெலிவரியை {d} அன்று {slot} நேரத்திற்கு மாற்றட்டுமா? உறுதிப்படுத்த 'ஆம், சரி' என்று அனுப்பவும்.",
            }[lang]
        if action == "address_update":
            line1 = str(f.get("line1") or "")
            landmark = str(f.get("landmark") or "")
            pin = str(f.get("pincode") or "")
            return {
                "en": f"Please confirm your updated address: {line1}, near {landmark}, pincode {pin}. Reply 'Yes' to save it.",
                "hinglish": f"Please apna updated address confirm karein: {line1}, landmark {landmark}, pincode {pin}. Save karne ke liye 'Haan sahi hai' likhein.",
                "hi": f"कृपया नया पता पुष्टि करें: {line1}, लैंडमार्क {landmark}, पिनकोड {pin}। सेव करने के लिए 'हाँ, सही है' लिखें।",
                "ta": f"புதிய முகவரியை உறுதி செய்யவும்: {line1}, அருகில் {landmark}, பின்கோடு {pin}. சேமிக்க 'ஆம், சரி' என்று அனுப்பவும்.",
            }[lang]
        if action == "prepaid":
            return {
                "en": "Please confirm: switch this COD order to prepaid online payment so we can send your payment link? Reply 'Yes' to confirm.",
                "hinglish": "Please confirm karein: is COD order ko online prepaid payment pe switch karein taaki payment link bhej sakein? 'Haan sahi hai' likhein.",
                "hi": "कृपया पुष्टि करें: इस COD ऑर्डर को ऑनलाइन प्रीपेड भुगतान में बदल दें ताकि भुगतान लिंक भेजा जा सके? 'हाँ, सही है' लिखें।",
                "ta": "உறுதி செய்யவும்: இந்த COD ஆர்டரை ஆன்லைன் கட்டணமாக (prepaid) மாற்றி கட்டண இணைப்பை அனுப்பவா? 'ஆம், சரி' என்று அனுப்பவும்.",
            }[lang]
        if action == "rto":
            return {
                "en": "Please confirm: cancel this order and return it to the sender (RTO)? Reply 'Yes' to confirm.",
                "hinglish": "Please confirm karein: is order ko cancel karke wapas bhej dein (RTO)? Confirm karne ke liye 'Haan sahi hai' likhein.",
                "hi": "कृपया पुष्टि करें: क्या इस ऑर्डर को रद्द करके वापस भेज दें (RTO)? 'हाँ, सही है' लिखें।",
                "ta": "உறுதி செய்யவும்: இந்த ஆர்டரை ரத்து செய்து திருப்பி அனுப்பவா (RTO)? 'ஆம், சரி' என்று அனுப்பவும்.",
            }[lang]

    if t == "resolved":
        action = str(f.get("action") or "")
        if action == "reattempt":
            d = str(f.get("date") or "")
            slot = _slot_label(lang, str(f.get("slot") or ""))
            return {
                "en": f"Done! Your delivery is rescheduled for {d} ({slot}). Thank you!",
                "hinglish": f"Ho gaya! Aapki delivery {d} ({slot}) ke liye reschedule ho gayi hai. Dhanyavaad!",
                "hi": f"हो गया! आपकी डिलीवरी {d} ({slot}) के लिए शेड्यूल कर दी गई है। धन्यवाद!",
                "ta": f"முடிந்தது! உங்கள் டெலிவரி {d} ({slot}) அன்று மீண்டும் திட்டமிடப்பட்டுள்ளது. நன்றி!",
            }[lang]
        if action == "address_update":
            pin = str(f.get("pincode") or "")
            extra = (
                {
                    "en": " If you'd also like a specific delivery slot (morning/afternoon/evening, Mon–Sat), let me know.",
                    "hinglish": " Agar koi specific delivery slot (subah/dopahar/shaam, Mon–Sat) chahiye toh bata dijiye.",
                    "hi": " यदि आप कोई विशेष समय (सुबह/दोपहर/शाम, सोम–शनि) चुनना चाहें तो बताएं।",
                    "ta": " குறிப்பிட்ட நேரம் (காலை/மதியம்/மாலை, திங்கள்–சனி) வேண்டுமானால் தெரிவிக்கவும்.",
                }[lang]
                if spec.offer_optional_slot
                else ""
            )
            base = {
                "en": f"Done! Your updated address (pincode {pin}) has been saved in our system.",
                "hinglish": f"Ho gaya! Aapka updated address (pincode {pin}) save ho gaya hai.",
                "hi": f"हो गया! आपका नया पता (पिनकोड {pin}) सेव कर दिया गया है।",
                "ta": f"முடிந்தது! உங்கள் புதிய முகவரி (பின்கோடு {pin}) சேமிக்கப்பட்டது.",
            }[lang]
            return base + extra
        if action == "prepaid":
            link = str(f.get("payment_link") or "")
            link_part = f" {link}" if link else ""
            return {
                "en": f"Done! Your order is now set to prepaid pending. Please complete payment using the link:{link_part}",
                "hinglish": f"Ho gaya! Aapka order online prepaid pe switch ho gaya hai. Is link se pay kar dijiye:{link_part}",
                "hi": f"हो गया! आपका ऑर्डर प्रीपेड भुगतान के लिए अपडेट हो गया है। कृपया इस लिंक से भुगतान करें:{link_part}",
                "ta": f"முடிந்தது! உங்கள் ஆர்டர் ஆன்லைன் கட்டணத்திற்கு மாற்றப்பட்டுள்ளது. இந்த இணைப்பில் செலுத்தவும்:{link_part}",
            }[lang]
        if action == "rto":
            return {
                "en": "Done! We have confirmed cancellation and return (RTO) for this shipment. Thank you.",
                "hinglish": "Ho gaya! Is order ka cancel / return (RTO) confirm ho gaya hai. Dhanyavaad.",
                "hi": "हो गया! इस ऑर्डर का रद्दीकरण / रिटर्न (RTO) कन्फ़र्म हो गया है। धन्यवाद।",
                "ta": "முடிந்தது! இந்த ஆர்டர் ரத்து செய்யப்பட்டு திருப்பி அனுப்ப (RTO) உறுதி செய்யப்பட்டுள்ளது. நன்றி.",
            }[lang]

    if t == "reminder":
        return {
            "en": "Friendly reminder: we're still waiting to hear from you so we can save your delivery. Please reply with your preferred option — this is our only reminder.",
            "hinglish": "Gentle reminder: aapke order ki delivery bachane ke liye aapka reply pending hai. Please bata dijiye kya karna hai — yeh humara aakhiri reminder hai.",
            "hi": "अनुस्मारक: आपकी डिलीवरी तय करने के लिए हम आपके उत्तर की प्रतीक्षा कर रहे हैं। यह हमारा एकमात्र अनुस्मारक है।",
            "ta": "நினைவூட்டல்: உங்கள் டெலிவரியை உறுதிப்படுத்த உங்கள் பதிலுக்காகக் காத்திருக்கிறோம். இது எங்கள் ஒரே நினைவூட்டல் ஆகும்.",
        }[lang]

    if t == "action_disallowed":
        return {
            "en": "Sorry, that option isn't available for this brand's order. Please choose another option like rescheduling delivery, updating the address, or return (RTO).",
            "hinglish": "Sorry, is brand ke order pe yeh option available nahi hai. Please re-delivery, address update ya cancel (RTO) mein se choose karein.",
            "hi": "क्षमा कीजिए, इस ब्रांड के ऑर्डर के लिए यह विकल्प उपलब्ध नहीं है। कृपया पुनः डिलीवरी, पता सुधार या रिटर्न चुनें।",
            "ta": "மன்னிக்கவும், இந்த பிராண்ட் ஆர்டருக்கு அந்த விருப்பம் இல்லை. மறு டெலிவரி, முகவரி மாற்றம் அல்லது ரத்து (RTO) என்பதைத் தேர்ந்தெடுக்கவும்.",
        }[lang]

    if t == "writeback_failed":
        return {
            "en": f"We couldn't verify the update with our transport system right now, so nothing has been finalized yet. Our team ({ops}) will review and confirm shortly.",
            "hinglish": f"Abhi hum transport system pe update verify nahi kar paaye, isliye confirm nahi bol rahe. Humari team ({ops}) jaldi check karke update karegi.",
            "hi": f"हम अभी ट्रांसपोर्ट सिस्टम पर अपडेट की पुष्टि नहीं कर पाए हैं। हमारी टीम ({ops}) जल्द ही इसकी जांच करके सूचित करेगी।",
            "ta": f"தற்போது எங்கள் போக்குவரத்து அமைப்பில் புதுப்பிப்பை உறுதி செய்ய முடியவில்லை. எங்கள் குழு ({ops}) விரைவில் சரிபார்த்து தெரிவிக்கும்.",
        }[lang]

    # clarify fallback
    return {
        "en": "Sorry, I didn't catch that clearly. Would you like to reschedule delivery (day + morning/afternoon/evening), update your address (with landmark & pincode), pay online, or cancel (RTO)?",
        "hinglish": "Sorry, clearly samajh nahi aaya. Kya aap delivery reschedule (day + slot), address update (landmark + pincode), online pay, ya cancel (RTO) karna chahte hain?",
        "hi": "क्षमा कीजिए, मुझे स्पष्ट रूप से समझ नहीं आया। क्या आप डिलीवरी का नया समय, पता सुधार (लैंडमार्क व पिनकोड सहित), ऑनलाइन भुगतान या रिटर्न (RTO) चाहेंगे?",
        "ta": "மன்னிக்கவும், தெளிவாகப் புரியவில்லை. டெலிவரியை மீண்டும் திட்டமிட, முகவரியை மாற்ற (அடையாளம் + பின்கோடு), ஆன்லைன் கட்டணம் அல்லது ரத்து (RTO) செய்ய வேண்டுமா?",
    }[lang]
