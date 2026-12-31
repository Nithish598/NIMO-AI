"""
core/hybrid_voice_engine.py — On-Demand Silero VAD + Faster-Whisper + Soft-AGC Engine.

Focused strictly on voice clarity, speech segmentation, Tamil-vs-Hindi drift protection,
and optional on-demand local re-transcription (NO email dictation — emails stay completely
on ULTRON's existing Gmail / Gemini Live pipeline!).

Hardened against the hallucinations seen during live testing:
  - Explicit language lock ('ta' or 'en'; never unguided auto-detect guessing 'te'!)
  - repetition_penalty=1.15, no_speech_threshold=0.6, compression_ratio_threshold=2.2
  - Rejects repetitive single-character/token hallucination loops (e.g. "N N N N...")
  - RAM-aware auto selection: 'small' when free RAM >= 1.2 GB, 'base' when 0.50..1.2 GB,
    graceful skip when < 0.50 GB; auto-unloads after 60s idle.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import gc
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

from core.audio_preprocess import AdaptiveSoftAGC, PCMRingBuffer, SileroVADONNX
from core.voice_turn_buffer import classify_multilingual_utterance

_BASE_DIR = Path(__file__).resolve().parent.parent
_LOG_PATH = _BASE_DIR / "memory" / "voice_intelligence.log"

_WHISPER_PROMPT_TA = "தமிழ் மற்றும் ஆங்கிலம் கலந்த உரையாடல். வணக்கம், சொல்லுங்க, open Chrome, open ChatGPT."
_WHISPER_PROMPT_EN = "Clear English or Tanglish commands such as Open Chrome, Open ChatGPT, Search for AI courses, Notepad open pannu."

# Detects hallucination loops like "N N N N N N N N" or "भीभीभीभीभीभी"
_REPEAT_CHAR_RE = re.compile(r"(.{1,4})\1{6,}")
_REPEAT_TOK_RE = re.compile(r"\b(\S+)(?:\s+\1){5,}\b", re.IGNORECASE)


def _log_event(event: str, **fields: Any) -> None:
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > 524_288:
            txt = _LOG_PATH.read_text(encoding="utf-8", errors="ignore")
            _LOG_PATH.write_text(txt[-131_072:], encoding="utf-8")
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "event": event, **fields}
        with _LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def is_hallucinated_transcript(text: str) -> bool:
    """Reject obvious Whisper repetition loops (e.g. 'N N N N N N...')."""
    s = (text or "").strip()
    if not s:
        return False
    if _REPEAT_CHAR_RE.search(s.replace(" ", "")):
        return True
    if _REPEAT_TOK_RE.search(s):
        return True
    toks = s.split()
    if len(toks) >= 10 and len(set(t.lower() for t in toks)) <= 2:
        return True
    return False


def select_whisper_model_for_ram(preferred: str = "auto", min_small_free_gb: float = 1.2) -> tuple[Optional[str], float, str]:
    try:
        import psutil
        avail_gb = psutil.virtual_memory().available / (1024 ** 3)
    except Exception:
        avail_gb = 1.0

    pref = (preferred or "auto").strip().lower()
    if pref in ("tiny", "base", "small"):
        if pref == "small" and avail_gb < 0.85:
            return "base", round(avail_gb, 2), f"RAM tight ({avail_gb:.2f} GB free) — downgraded small -> base"
        return pref, round(avail_gb, 2), f"explicit={pref}"

    if avail_gb < 0.50:
        return None, round(avail_gb, 2), f"Insufficient free RAM ({avail_gb:.2f} GB) for local Whisper"
    if avail_gb >= min_small_free_gb:
        return "small", round(avail_gb, 2), f"free_ram={avail_gb:.2f} GB >= {min_small_free_gb:.1f} GB -> small (int8)"
    return "base", round(avail_gb, 2), f"free_ram={avail_gb:.2f} GB < {min_small_free_gb:.1f} GB -> base (int8)"


def protect_tamil_and_script(text: str, active_lang: str = "ta") -> dict[str, Any]:
    """Detect false Tamil->Hindi (Devanagari) drift without translating or modifying text."""
    s = (text or "").strip()
    if not s:
        return {"text": s, "suspect_hindi_drift": False, "profile": {}}
    prof = classify_multilingual_utterance(s, preferred_lang=active_lang)
    dev_n = int(prof.get("devanagari_chars", 0))
    ta_n = int(prof.get("tamil_chars", 0))
    drift = (active_lang == "ta" and dev_n > 0 and ta_n == 0)
    return {
        "text": s,
        "suspect_hindi_drift": drift,
        "profile": prof,
        "reason": "Devanagari emitted while active language is Tamil (ta-IN)" if drift else "",
    }


def _levenshtein(seq_a: list[str], seq_b: list[str]) -> int:
    if seq_a == seq_b:
        return 0
    if not seq_a:
        return len(seq_b)
    if not seq_b:
        return len(seq_a)
    prev = list(range(len(seq_b) + 1))
    for i, ca in enumerate(seq_a, start=1):
        cur = [i] + [0] * len(seq_b)
        for j, cb in enumerate(seq_b, start=1):
            cost = 0 if ca == cb else 1
            cur[j] = min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost)
        prev = cur
    return prev[-1]


def compute_wer(reference: str, hypothesis: str) -> float:
    ref_w = (reference or "").lower().strip().split()
    hyp_w = (hypothesis or "").lower().strip().split()
    if not ref_w:
        return 0.0 if not hyp_w else 1.0
    return round(_levenshtein(ref_w, hyp_w) / len(ref_w), 4)


def compute_cer(reference: str, hypothesis: str) -> float:
    ref_c = list((reference or "").lower().strip())
    hyp_c = list((hypothesis or "").lower().strip())
    if not ref_c:
        return 0.0 if not hyp_c else 1.0
    return round(_levenshtein(ref_c, hyp_c) / len(ref_c), 4)


@dataclass
class WhisperHypothesis:
    ok: bool
    text: str = ""
    language: str = ""
    language_prob: float = 0.0
    avg_logprob: float = -1.0
    confidence: float = 0.0
    model_name: str = ""
    latency_ms: float = 0.0
    rejected_reason: str = ""
    error: str = ""


class OnDemandWhisperEngine:
    """Lazy-loading, RAM-aware, anti-hallucination Faster-Whisper int8 CPU engine."""

    def __init__(self, *, idle_unload_s: float = 60.0, cpu_threads: int = 2) -> None:
        self.idle_unload_s = float(idle_unload_s)
        self.cpu_threads = int(max(1, min(4, cpu_threads)))
        self._model = None
        self._loaded_name: str = ""
        self._last_used: float = 0.0
        self._timer: Optional[threading.Timer] = None
        self._lock = threading.Lock()
        self._load_error: str = ""

    @property
    def loaded_model(self) -> str:
        return self._loaded_name

    def _schedule_unload(self) -> None:
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None
        if self.idle_unload_s <= 0 or self._model is None:
            return
        t = threading.Timer(self.idle_unload_s, self._idle_unload_check)
        t.daemon = True
        t.name = "WhisperIdleUnload"
        self._timer = t
        t.start()

    def _idle_unload_check(self) -> None:
        with self._lock:
            if self._model is None:
                return
            idle_s = time.monotonic() - self._last_used
            if idle_s >= self.idle_unload_s - 0.5:
                self._unload_locked("idle_timeout")
            else:
                self._schedule_unload()

    def _unload_locked(self, reason: str = "manual") -> None:
        if self._timer is not None:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None
        if self._model is not None:
            old = self._loaded_name
            self._model = None
            self._loaded_name = ""
            gc.collect()
            _log_event("whisper_unload", model=old, reason=reason)

    def unload(self, reason: str = "manual") -> None:
        with self._lock:
            self._unload_locked(reason)

    def _ensure_loaded_locked(self, preferred: str = "auto") -> tuple[bool, str]:
        chosen, avail_gb, reason = select_whisper_model_for_ram(preferred)
        if chosen is None:
            self._load_error = reason
            _log_event("whisper_skip_low_ram", free_gb=avail_gb, reason=reason)
            return False, reason
        if self._model is not None and self._loaded_name == chosen:
            return True, reason
        if self._model is not None:
            self._unload_locked(f"switch_to_{chosen}")

        try:
            from faster_whisper import WhisperModel
            t0 = time.perf_counter()
            self._model = WhisperModel(
                chosen,
                device="cpu",
                compute_type="int8",
                cpu_threads=self.cpu_threads,
                num_workers=1,
            )
            self._loaded_name = chosen
            self._load_error = ""
            load_ms = (time.perf_counter() - t0) * 1000.0
            _log_event("whisper_loaded", model=chosen, free_gb=avail_gb, load_ms=round(load_ms, 1), reason=reason)
            return True, reason
        except Exception as exc:
            self._model = None
            self._loaded_name = ""
            self._load_error = str(exc)
            _log_event("whisper_load_error", model=chosen, error=str(exc))
            return False, str(exc)

    def transcribe_pcm16(
        self,
        pcm_int16: np.ndarray,
        *,
        sample_rate: int = 16000,
        language: str = "ta",
        preferred_model: str = "auto",
    ) -> WhisperHypothesis:
        arr = np.asarray(pcm_int16, dtype=np.int16).reshape(-1)
        if arr.size < int(sample_rate * 0.20):
            return WhisperHypothesis(ok=False, error="Audio segment too short (<200ms).")

        lang = (language or "ta").strip().lower()
        if lang not in ("ta", "en", "hi"):
            lang = "ta"

        f32 = arr.astype(np.float32) / 32768.0
        with self._lock:
            ok, info_msg = self._ensure_loaded_locked(preferred_model)
            if not ok or self._model is None:
                return WhisperHypothesis(ok=False, error=info_msg)
            model = self._model
            model_name = self._loaded_name
            self._last_used = time.monotonic()

            t0 = time.perf_counter()
            try:
                prompt = _WHISPER_PROMPT_TA if lang == "ta" else _WHISPER_PROMPT_EN
                segs, info = model.transcribe(
                    f32,
                    language=lang,  # explicit lock prevents Tamil -> Telugu/Hindi guessing!
                    task="transcribe",
                    beam_size=1,
                    best_of=1,
                    temperature=0.0,
                    condition_on_previous_text=False,
                    repetition_penalty=1.15,
                    compression_ratio_threshold=2.2,
                    no_speech_threshold=0.6,
                    vad_filter=False,  # Silero VAD ONNX already isolated speech
                    initial_prompt=prompt,
                )
                text_parts: list[str] = []
                logprobs: list[float] = []
                for s in segs:
                    if float(getattr(s, "no_speech_prob", 0.0)) > 0.65:
                        continue
                    st = (s.text or "").strip()
                    if st:
                        text_parts.append(st)
                    lp = getattr(s, "avg_logprob", None)
                    if lp is not None:
                        logprobs.append(float(lp))
                lat_ms = (time.perf_counter() - t0) * 1000.0
                avg_lp = sum(logprobs) / len(logprobs) if logprobs else -1.0
                conf = max(0.0, min(1.0, float(np.exp(avg_lp)))) if logprobs else 0.0
                full_txt = " ".join(text_parts).strip()
                self._last_used = time.monotonic()
                self._schedule_unload()

                if is_hallucinated_transcript(full_txt):
                    _log_event("whisper_rejected_hallucination", model=model_name, lang=lang, sample=full_txt[:80])
                    return WhisperHypothesis(
                        ok=False,
                        model_name=model_name,
                        language=lang,
                        latency_ms=round(lat_ms, 1),
                        rejected_reason="hallucination_loop",
                        error="Rejected repetitive Whisper output.",
                    )

                _log_event(
                    "whisper_transcribe",
                    model=model_name,
                    lang=lang,
                    conf=round(conf, 3),
                    lat_ms=round(lat_ms, 1),
                    chars=len(full_txt),
                )
                return WhisperHypothesis(
                    ok=bool(full_txt),
                    text=full_txt,
                    language=str(getattr(info, "language", lang)),
                    language_prob=round(float(getattr(info, "language_probability", 1.0)), 3),
                    avg_logprob=round(avg_lp, 3),
                    confidence=round(conf, 3),
                    model_name=model_name,
                    latency_ms=round(lat_ms, 1),
                    error="" if full_txt else "No speech decoded.",
                )
            except Exception as exc:
                self._last_used = time.monotonic()
                self._schedule_unload()
                _log_event("whisper_transcribe_error", model=model_name, error=str(exc))
                return WhisperHypothesis(ok=False, model_name=model_name, error=str(exc))


class HybridVoiceEngine:
    """Single coordinator for Soft-AGC, 30s PCM ring buffer, Silero VAD ONNX & on-demand Whisper."""

    def __init__(self, sample_rate: int = 16000) -> None:
        self.sample_rate = int(sample_rate)
        self.agc = AdaptiveSoftAGC()
        self.ring_buffer = PCMRingBuffer(max_seconds=30.0, sample_rate=self.sample_rate)
        self.vad = SileroVADONNX(sample_rate=self.sample_rate)
        self.whisper = OnDemandWhisperEngine(idle_unload_s=60.0, cpu_threads=2)
        self._last_live_transcript: str = ""
        self._last_transcript_ts: float = 0.0
        self._lock = threading.Lock()

    def process_mic_block(self, samples: Any, base_gain: float = 2.5, *, agc_enabled: bool = True) -> np.ndarray:
        proc = self.agc.process(samples, base_gain=base_gain, enabled=agc_enabled)
        self.ring_buffer.append(proc)
        return proc

    def note_live_transcript(self, text: str) -> dict[str, Any]:
        from memory.config_manager import get_response_language
        active_lang = get_response_language() or "ta"
        guard = protect_tamil_and_script(text, active_lang=active_lang)
        with self._lock:
            self._last_live_transcript = (text or "").strip()
            self._last_transcript_ts = time.monotonic()
        if guard["suspect_hindi_drift"]:
            _log_event("hindi_drift_detected", active_lang=active_lang, sample=text[:80])
        return guard

    def recheck_speech(
        self,
        *,
        live_transcript: str = "",
        lookback_s: float = 8.0,
        language_hint: str = "ta",
    ) -> dict[str, Any]:
        from memory.config_manager import get_whisper_model_preference
        with self._lock:
            primary = (live_transcript or self._last_live_transcript or "").strip()
        raw_pcm = self.ring_buffer.get_last(lookback_s)
        seg_pcm, vad_meta = self.vad.extract_last_speech_segment(raw_pcm)
        if not vad_meta.get("found") or seg_pcm.size < int(self.sample_rate * 0.20):
            return {"ok": False, "error": "No recent speech segment detected by Silero VAD.", "vad": vad_meta}
        wh = self.whisper.transcribe_pcm16(
            seg_pcm,
            sample_rate=self.sample_rate,
            language=language_hint,
            preferred_model=get_whisper_model_preference(),
        )
        return {
            "ok": wh.ok,
            "primary_text": primary,
            "whisper_text": wh.text,
            "language": wh.language,
            "confidence": wh.confidence,
            "model": wh.model_name,
            "latency_ms": wh.latency_ms,
            "rejected_reason": wh.rejected_reason,
            "vad": vad_meta,
            "error": wh.error,
        }

    def get_status(self) -> dict[str, Any]:
        from memory.config_manager import get_whisper_model_preference
        _, avail_gb, ram_note = select_whisper_model_for_ram(get_whisper_model_preference())
        return {
            "silero_vad_available": self.vad.available,
            "silero_vad_error": self.vad.load_error,
            "whisper_loaded_model": self.whisper.loaded_model or "unloaded (on-demand)",
            "ram_free_gb": avail_gb,
            "ram_policy": ram_note,
            "agc_gain": self.agc.current_gain,
            "agc_noise_floor": self.agc.noise_floor,
            "ring_buffer": self.ring_buffer.get_stats(),
        }

    def shutdown(self) -> None:
        self.whisper.unload("shutdown")
        self.ring_buffer.clear()


_ENGINE_SINGLETON: Optional[HybridVoiceEngine] = None
_ENGINE_LOCK = threading.Lock()


def get_hybrid_voice_engine() -> HybridVoiceEngine:
    global _ENGINE_SINGLETON
    if _ENGINE_SINGLETON is None:
        with _ENGINE_LOCK:
            if _ENGINE_SINGLETON is None:
                _ENGINE_SINGLETON = HybridVoiceEngine(sample_rate=16000)
    return _ENGINE_SINGLETON
