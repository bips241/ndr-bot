"""Swappable outbound voice provider interface (Browser Web Speech simulator by default)."""

import uuid
from dataclasses import dataclass
from typing import Protocol

from backend.llm.adapter import LanguageCode

_BCP47_MAP: dict[LanguageCode, str] = {
    "en": "en-IN",
    "hinglish": "en-IN",
    "hi": "hi-IN",
    "ta": "ta-IN",
}


def language_to_bcp47(lang: LanguageCode) -> str:
    """Map internal language code to Web Speech API BCP-47 locale."""
    return _BCP47_MAP.get(lang, "en-IN")


@dataclass(frozen=True)
class VoiceCallSession:
    call_id: str
    provider: str
    bcp47_lang: str
    greeting_text: str


class VoiceProvider(Protocol):
    """Replaceable outbound voice adapter (swap for Twilio/Exotel/Vobiz in production)."""

    provider_name: str

    def start_session(self, *, lang: LanguageCode, greeting_text: str) -> VoiceCallSession: ...


class BrowserVoiceSimulatorProvider:
    """Client-side Web Speech API (STT/TTS) simulator; zero PSTN credentials required."""

    provider_name = "browser_web_speech_sim"

    def start_session(self, *, lang: LanguageCode, greeting_text: str) -> VoiceCallSession:
        return VoiceCallSession(
            call_id=f"vsim_{uuid.uuid4().hex[:12]}",
            provider=self.provider_name,
            bcp47_lang=language_to_bcp47(lang),
            greeting_text=greeting_text,
        )
