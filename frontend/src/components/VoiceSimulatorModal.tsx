import { useEffect, useRef, useState } from 'react';
import { Mic, MicOff, PhoneOff, Send, Volume2, VolumeX, X } from 'lucide-react';
import { opsApi } from '../api';

type SpeechRecognitionLike = {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  start: () => void;
  stop: () => void;
  onresult: ((ev: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
};

type CallEntry = {
  role: 'agent' | 'customer' | 'system';
  text: string;
};

interface VoiceSimulatorModalProps {
  token: string;
  conversationId: string;
  awb: string;
  operatorName: string;
  initialCallId: string;
  bcp47Lang: string;
  language: string;
  initialState: string;
  initialGreeting: string;
  onClose: () => void;
}

function getSpeechRecognitionCtor(): (new () => SpeechRecognitionLike) | null {
  const w = window as unknown as {
    SpeechRecognition?: new () => SpeechRecognitionLike;
    webkitSpeechRecognition?: new () => SpeechRecognitionLike;
  };
  return w.SpeechRecognition || w.webkitSpeechRecognition || null;
}

export function VoiceSimulatorModal({
  token,
  conversationId,
  awb,
  operatorName,
  initialCallId,
  bcp47Lang,
  language,
  initialState,
  initialGreeting,
  onClose,
}: VoiceSimulatorModalProps) {
  const [entries, setEntries] = useState<CallEntry[]>([
    { role: 'agent', text: initialGreeting },
  ]);
  const [callState, setCallState] = useState(initialState);
  const [inputText, setInputText] = useState('');
  const [busy, setBusy] = useState(false);
  const [muted, setMuted] = useState(false);
  const [listening, setListening] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [ended, setEnded] = useState(false);
  const recRef = useRef<SpeechRecognitionLike | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const sttSupported = typeof window !== 'undefined' && getSpeechRecognitionCtor() !== null;
  const ttsSupported = typeof window !== 'undefined' && 'speechSynthesis' in window;

  const speak = (text: string) => {
    if (muted || !ttsSupported || !text.trim()) return;
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = bcp47Lang;
      utter.rate = 0.98;
      window.speechSynthesis.speak(utter);
    } catch {
      // Browser may block autoplay audio without user gesture; transcript remains visible
    }
  };

  useEffect(() => {
    speak(initialGreeting);
    return () => {
      try {
        window.speechSynthesis?.cancel();
      } catch {
        // ignore
      }
      recRef.current?.stop();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (ended) return;
    const t = window.setInterval(() => setElapsedSec((s) => s + 1), 1000);
    return () => window.clearInterval(t);
  }, [ended]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [entries]);

  const sendUtterance = async (utterance: string) => {
    const cleaned = utterance.trim();
    if (!cleaned || busy || ended) return;
    setBusy(true);
    setErrorMsg(null);
    setInputText('');
    setEntries((prev) => [...prev, { role: 'customer', text: cleaned }]);
    try {
      const res = await opsApi.sendVoiceTurn(token, conversationId, cleaned, operatorName);
      setCallState(res.state);
      const replies = res.messages.map((m) => m.text).filter(Boolean);
      if (replies.length > 0) {
        setEntries((prev) => [...prev, ...replies.map((text) => ({ role: 'agent' as const, text }))]);
        speak(replies.join(' '));
      }
      if (['RESOLVED', 'OPTED_OUT', 'CLOSED_ABUSE', 'HUMAN_TAKEOVER'].includes(res.state)) {
        setEntries((prev) => [
          ...prev,
          { role: 'system', text: `Call reached state: ${res.state}` },
        ]);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to process voice turn');
    } finally {
      setBusy(false);
    }
  };

  const toggleMic = () => {
    if (listening) {
      recRef.current?.stop();
      setListening(false);
      return;
    }
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      setErrorMsg('Browser speech recognition is unavailable — use the text input below.');
      return;
    }
    setErrorMsg(null);
    const rec = new Ctor();
    rec.lang = bcp47Lang;
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    rec.onresult = (ev) => {
      const transcript = ev.results?.[0]?.[0]?.transcript || '';
      if (transcript.trim()) {
        void sendUtterance(transcript);
      }
    };
    rec.onerror = (ev) => {
      setErrorMsg(`Mic error: ${ev.error || 'unknown'}. You can type instead.`);
      setListening(false);
    };
    rec.onend = () => setListening(false);
    recRef.current = rec;
    setListening(true);
    rec.start();
  };

  const handleHangUp = async () => {
    if (!ended) {
      setEnded(true);
      try {
        window.speechSynthesis?.cancel();
      } catch {
        // ignore
      }
      recRef.current?.stop();
      setListening(false);
      try {
        await opsApi.endVoiceCall(
          token,
          conversationId,
          operatorName,
          ['RESOLVED', 'OPTED_OUT', 'CLOSED_ABUSE'].includes(callState)
            ? `ended_${callState.toLowerCase()}`
            : 'hangup'
        );
      } catch {
        // best-effort timeline close event
      }
    }
    onClose();
  };

  const mins = String(Math.floor(elapsedSec / 60)).padStart(2, '0');
  const secs = String(elapsedSec % 60).padStart(2, '0');

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-900/60 flex items-center justify-center p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="voice-sim-title"
    >
      <div className="w-full max-w-lg bg-white border border-slate-300 rounded-lg shadow-xl overflow-hidden flex flex-col max-h-[85vh]">
        <div className="px-4 py-3 bg-slate-900 text-white flex items-center justify-between">
          <div>
            <h2 id="voice-sim-title" className="text-sm font-bold flex items-center gap-2">
              <span className="inline-block w-2 h-2 rounded-full bg-emerald-400 animate-pulse" />
              Outbound Voice Simulator · {awb}
            </h2>
            <p className="text-[11px] text-slate-300">
              Web Speech STT/TTS ({bcp47Lang} · {language.toUpperCase()}) · Call {initialCallId} ·{' '}
              {mins}:{secs}
            </p>
          </div>
          <button
            onClick={handleHangUp}
            aria-label="Close voice simulator"
            className="p-1 rounded hover:bg-slate-700"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="px-4 py-1.5 bg-amber-50 border-b border-amber-200 text-[11px] text-amber-900 flex items-center justify-between">
          <span>
            Simulator mode (PSTN adapter swappable). Uses production orchestrator &amp; real TMS
            write-back.
          </span>
          <span className="font-mono font-semibold">{callState}</span>
        </div>

        <div className="flex-1 overflow-y-auto p-3 space-y-2 bg-slate-50 min-h-[220px]">
          {entries.map((entry, idx) => (
            <div
              key={idx}
              className={`flex ${
                entry.role === 'customer'
                  ? 'justify-start'
                  : entry.role === 'system'
                  ? 'justify-center'
                  : 'justify-end'
              }`}
            >
              {entry.role === 'system' ? (
                <div className="text-[10px] px-2 py-0.5 rounded bg-slate-200 text-slate-700 font-medium">
                  {entry.text}
                </div>
              ) : (
                <div
                  className={`max-w-[85%] rounded-lg px-3 py-2 text-xs border ${
                    entry.role === 'customer'
                      ? 'bg-white border-slate-200 text-slate-900'
                      : 'bg-emerald-50 border-emerald-200 text-slate-900'
                  }`}
                >
                  <div className="text-[10px] font-semibold opacity-70 uppercase mb-0.5">
                    {entry.role === 'customer' ? 'Customer (Voice)' : 'AI Agent (TTS)'}
                  </div>
                  <div className="whitespace-pre-wrap leading-relaxed">{entry.text}</div>
                </div>
              )}
            </div>
          ))}
          <div ref={bottomRef} />
        </div>

        {errorMsg && (
          <div className="px-3 py-1.5 bg-red-50 border-t border-red-200 text-[11px] text-red-700">
            {errorMsg}
          </div>
        )}

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void sendUtterance(inputText);
          }}
          className="p-3 bg-white border-t border-slate-200 space-y-2"
        >
          <div className="flex gap-2">
            <input
              id="voice-sim-input"
              name="voice_utterance"
              aria-label="Simulated spoken customer reply"
              type="text"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              disabled={busy || ended}
              placeholder={
                sttSupported
                  ? 'Click Mic to speak, or type customer reply...'
                  : 'Type customer reply (STT not supported in this browser)...'
              }
              className="flex-1 px-3 py-1.5 text-xs border border-slate-300 rounded"
            />
            <button
              type="submit"
              disabled={busy || ended || !inputText.trim()}
              className="px-3 py-1.5 text-xs font-semibold rounded bg-slate-900 text-white disabled:bg-slate-300 flex items-center gap-1"
            >
              <Send className="w-3.5 h-3.5" /> Send
            </button>
          </div>
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={toggleMic}
                disabled={busy || ended}
                className={`px-2.5 py-1.5 text-xs font-semibold rounded flex items-center gap-1 ${
                  listening
                    ? 'bg-red-600 text-white hover:bg-red-700'
                    : 'bg-indigo-600 text-white hover:bg-indigo-700 disabled:bg-slate-300'
                }`}
              >
                {listening ? <MicOff className="w-3.5 h-3.5" /> : <Mic className="w-3.5 h-3.5" />}
                {listening ? 'Listening...' : 'Speak'}
              </button>
              <button
                type="button"
                onClick={() => {
                  const next = !muted;
                  setMuted(next);
                  if (next) {
                    try {
                      window.speechSynthesis?.cancel();
                    } catch {
                      // ignore
                    }
                  }
                }}
                className="px-2 py-1.5 text-xs rounded border border-slate-300 bg-white hover:bg-slate-50 flex items-center gap-1"
                title={muted ? 'Unmute agent voice' : 'Mute agent voice'}
              >
                {muted ? <VolumeX className="w-3.5 h-3.5" /> : <Volume2 className="w-3.5 h-3.5" />}
                {muted ? 'Muted' : 'Audio On'}
              </button>
            </div>
            <button
              type="button"
              onClick={handleHangUp}
              className="px-3 py-1.5 text-xs font-semibold rounded bg-red-600 text-white hover:bg-red-700 flex items-center gap-1"
            >
              <PhoneOff className="w-3.5 h-3.5" /> End Call
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
