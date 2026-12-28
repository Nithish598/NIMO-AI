"""
core/voice_manager.py — Centralized Single Voice Identity & Speech Queue for ULTRON.

Architecture:
    User Voice Selection (config/api_keys.json + ELEVENLABS_API_KEY env var)
              │
              ▼
    get_active_voice_profile()   ← single source of truth (backend, Voice ID, language)
              │
              ▼
    UnifiedVoiceManager          ← single serialized FIFO queue, dedupe, interrupt, lip-sync hooks
       ├── Primary: ElevenLabs Streaming TTS (exact configured Voice ID NVKYqXqaAutNSnFBtuk6)
       │            → real-time 24 kHz PCM → Kawaii lip-sync + EchoGuard + speakers
       │            → retries SAME Voice ID on transient errors; NEVER falls back to
       │              EdgeTTS, Windows SAPI5, pyttsx3, or another voice!
       └── Legacy non-ElevenLabs mode (only if tts_backend != 'elevenlabs'):
            Gemini Live / EdgeTTS single voice (still zero SAPI5 fallback)
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional


@dataclass(frozen=True)
class VoiceProfile:
    voice_name: str          # Configured profile key (e.g. "Leda (Kawaii)", "Ultron")
    label: str               # Human label from VOICE_OPTIONS
    gender: str              # "male" | "female"
    live_voice: str          # Gemini Live prebuilt voice name (unused when ElevenLabs is primary)
    edge_voice: str          # Legacy EdgeTTS voice (unused when ElevenLabs is primary)
    rate: str                # Configured speech rate (e.g. "+0%", "+15%")
    pitch: str               # Configured pitch offset (e.g. "+0Hz")
    warp_enabled: bool       # Legacy DSP warp (ALWAYS False for ElevenLabs & female/Kawaii voices)
    warp_intensity: float    # 0.0 – 1.0
    language: str            # Active response language key: ta | en | hi | te
    tts_backend: str = "gemini_tts"
    gemini_tts_voice_id: str = "voice_mznpkpibx47j"
    gemini_tts_model_id: str = "models/gemini-3.8-flash-tts"
    elevenlabs_voice_id: str = "NVKYqXqaAutNSnFBtuk6"
    elevenlabs_model_id: str = "eleven_multilingual_v2"


@dataclass
class _SpeechJob:
    text: str
    language: Optional[str] = None
    voice_override: Optional[str] = None
    rate_override: Optional[str] = None
    on_level: Optional[Callable[[float], None]] = None
    on_pcm_chunk: Optional[Callable] = None
    on_done: Optional[Callable[[bool], None]] = None
    on_unavailable: Optional[Callable[[str, str], None]] = None
    force_local_engine: bool = False
    keep_task: bool = False
    done_event: threading.Event = field(default_factory=threading.Event)
    succeeded: bool = False


_FEMALE_MARKERS = (
    "aria", "jenny", "swara", "pallavi", "shruti", "neerja",
    "sobhana", "sapna", "tanishaa", "aarohi", "dhwani", "nanami", "sunhi", "xiaoxiao",
    "female", "friday", "nova", "kawaii",
    "leda", "zephyr", "kore", "aoede", "callirrhoe", "autonoe", "despina",
    "erinome", "laomedeia", "achernar", "gacrux", "pulcherrima", "vindemiatrix", "sulafat",
)

_MALE_GEMINI_LIVE_VOICES = {
    "charon", "puck", "fenrir", "orus", "enceladus", "iapetus", "umbriel",
    "algieba", "algenib", "rasalgethi", "alnilam", "schedar", "achird",
    "zubenelgenubi", "sadachbia", "sadaltager",
}


def is_female_voice(voice_name_or_code: str) -> bool:
    v = (voice_name_or_code or "").strip().lower()
    if not v:
        return False
    if v in _MALE_GEMINI_LIVE_VOICES:
        return False
    try:
        from memory.config_manager import VOICE_OPTIONS, normalize_voice_name
        norm = normalize_voice_name(voice_name_or_code)
        if v == norm.lower() or voice_name_or_code.strip() in VOICE_OPTIONS:
            return str(VOICE_OPTIONS[norm].get("gender", "")).lower() == "female"
    except Exception:
        pass
    return any(m in v for m in _FEMALE_MARKERS)


def get_active_voice_profile(
    voice_override: Optional[str] = None,
    language_override: Optional[str] = None,
    rate_override: Optional[str] = None,
) -> VoiceProfile:
    """Resolve the single authoritative voice profile from config & environment."""
    from memory.config_manager import (
        VOICE_OPTIONS,
        DEFAULT_VOICE,
        get_voice,
        get_edge_voice,
        get_live_voice,
        get_voice_rate,
        get_voice_pitch,
        get_ultron_voice_warp,
        get_voice_warp_intensity,
        get_response_language,
        normalize_response_language,
        get_tts_backend,
        get_gemini_tts_voice_id,
        get_gemini_tts_model_id,
        get_elevenlabs_voice_id,
        get_elevenlabs_model_id,
    )

    backend = get_tts_backend()
    gm_voice_id = get_gemini_tts_voice_id()
    gm_model_id = get_gemini_tts_model_id()
    el_voice_id = get_elevenlabs_voice_id()
    el_model_id = get_elevenlabs_model_id()

    vname = (voice_override or get_voice() or DEFAULT_VOICE).strip()
    if vname not in VOICE_OPTIONS:
        vname = get_voice() or DEFAULT_VOICE
    entry = VOICE_OPTIONS.get(vname, VOICE_OPTIONS[DEFAULT_VOICE])

    lang = normalize_response_language(language_override) or get_response_language() or "ta"
    female = is_female_voice(vname) or is_female_voice(entry.get("edge_voice", ""))
    gender = "female" if female else "male"

    # Never apply Ultron's legacy metallic male warp to Gemini Voice Design, ElevenLabs, or Female/Kawaii voices!
    warp_on = (backend not in ("gemini_tts", "elevenlabs")) and bool(get_ultron_voice_warp()) and (not female)
    warp_int = float(get_voice_warp_intensity()) if warp_on else 0.0

    base_pitch = get_voice_pitch(vname) if not voice_override else entry.get("pitch", "+0Hz")
    if female and base_pitch.startswith("-"):
        base_pitch = "+0Hz"

    if backend == "gemini_tts":
        label = f"Gemini Design 2 ({gm_voice_id})"
    elif backend == "elevenlabs":
        label = f"ElevenLabs ({el_voice_id})"
    else:
        label = str(entry.get("label", vname))

    return VoiceProfile(
        voice_name=vname,
        label=label,
        gender=gender,
        live_voice=get_live_voice(vname),
        edge_voice=get_edge_voice(vname),
        rate=(rate_override or get_voice_rate() or "+0%"),
        pitch=base_pitch,
        warp_enabled=warp_on,
        warp_intensity=warp_int,
        language=lang,
        tts_backend=backend,
        gemini_tts_voice_id=gm_voice_id,
        gemini_tts_model_id=gm_model_id,
        elevenlabs_voice_id=el_voice_id,
        elevenlabs_model_id=el_model_id,
    )


class UnifiedVoiceManager:
    """Singleton centralized TTS & speech queue manager for ALL Ultron audio output."""

    def __init__(self) -> None:
        self._queue: queue.Queue[_SpeechJob] = queue.Queue()
        self._lock = threading.Lock()
        self._worker_started = False
        self._speaking = False
        self._stop_flag = threading.Event()
        self._last_text = ""
        self._last_ts = 0.0
        self._dedupe_window_s = 2.5

        # Optional Gemini Live speaker hook (used ONLY when tts_backend != 'elevenlabs')
        self._live_speaker: Optional[Callable[[str], bool]] = None
        # Optional UI text logger callback for error / unavailable reporting
        self._text_fallback_logger: Optional[Callable[[str], None]] = None

        # Global lip-sync / speaking-state / audio-level hooks wired by main.py
        self._on_speech_start: Optional[Callable[[bool], None]] = None
        self._on_speech_done: Optional[Callable[[], None]] = None
        self._on_pcm_chunk: Optional[Callable] = None
        self._on_level: Optional[Callable[[float], None]] = None
        self._on_text_start: Optional[Callable[[str], None]] = None

        # Reusable Gemini Voice Design & ElevenLabs engines
        self._gemini_tts_engine = None
        self._gemini_tts_key_tuple: tuple[str, str] = ("", "")
        self._elevenlabs_engine = None
        self._elevenlabs_key_tuple: tuple[str, str] = ("", "")
        self._batch_active = False
        self._preview_gen = 0
        self._preview_stop = threading.Event()
        self._preview_thread: Optional[threading.Thread] = None

        # Diagnostics (verified by tests & debugging)
        self.last_engine: str = ""
        self.last_voice: str = ""
        self.last_gender: str = ""
        self.last_error: str = ""
        self.last_metrics: dict = {}
        self.recent_events: list[dict] = []

    def _ensure_worker(self) -> None:
        with self._lock:
            if not self._worker_started:
                t = threading.Thread(
                    target=self._worker_loop,
                    name="UltronVoiceManager",
                    daemon=True,
                )
                t.start()
                self._worker_started = True

    def register_live_speaker(self, callback: Optional[Callable[[str], bool]]) -> None:
        """Register (or clear) the active Gemini Live session speech callback."""
        with self._lock:
            self._live_speaker = callback

    def register_text_logger(self, callback: Optional[Callable[[str], None]]) -> None:
        with self._lock:
            self._text_fallback_logger = callback

    def register_audio_hooks(
        self,
        *,
        on_start: Optional[Callable[[bool], None]] = None,
        on_done: Optional[Callable[[], None]] = None,
        on_pcm_chunk: Optional[Callable] = None,
        on_level: Optional[Callable[[float], None]] = None,
        on_text_start: Optional[Callable[[str], None]] = None,
    ) -> None:
        """Wire HUD speaking state, Kawaii lip-sync PCM stream, and EchoGuard once from main.py."""
        with self._lock:
            self._on_speech_start = on_start
            self._on_speech_done = on_done
            self._on_pcm_chunk = on_pcm_chunk
            self._on_level = on_level
            self._on_text_start = on_text_start

    def _get_gemini_tts_engine(self, voice_id: str, model_id: str):
        from core.tts import GeminiCustomTTSEngine
        key_tuple = (voice_id, model_id)
        with self._lock:
            if self._gemini_tts_engine is None or self._gemini_tts_key_tuple != key_tuple:
                self._gemini_tts_engine = GeminiCustomTTSEngine(
                    voice_id=voice_id,
                    model_id=model_id,
                )
                self._gemini_tts_key_tuple = key_tuple
            return self._gemini_tts_engine

    def _get_elevenlabs_engine(self, voice_id: str, model_id: str):
        from core.tts import ElevenLabsTTSEngine
        key_tuple = (voice_id, model_id)
        with self._lock:
            if self._elevenlabs_engine is None or self._elevenlabs_key_tuple != key_tuple:
                self._elevenlabs_engine = ElevenLabsTTSEngine(
                    voice_id=voice_id,
                    model_id=model_id,
                )
                self._elevenlabs_key_tuple = key_tuple
            return self._elevenlabs_engine

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    def is_idle(self) -> bool:
        return (not self._speaking) and self._queue.empty()

    def _record_event(self, engine: str, voice: str, gender: str, text: str, ok: bool, err: str = "") -> None:
        self.last_engine = engine
        self.last_voice = voice
        self.last_gender = gender
        self.last_error = err
        with self._lock:
            self.recent_events.append({
                "ts": time.time(),
                "engine": engine,
                "voice": voice,
                "gender": gender,
                "text": text[:100],
                "ok": ok,
                "error": err,
            })
            if len(self.recent_events) > 50:
                self.recent_events = self.recent_events[-50:]

    def clear_queue(self) -> int:
        cleared = 0
        while True:
            try:
                job = self._queue.get_nowait()
                job.done_event.set()
                cleared += 1
            except queue.Empty:
                break
        return cleared

    def interrupt(self) -> None:
        """Stop current TTS playback immediately (<50 ms) and discard queued speech."""
        self._stop_flag.set()
        self.clear_queue()
        with self._lock:
            gm = self._gemini_tts_engine
            el = self._elevenlabs_engine
            on_lvl = self._on_level
            was_batch = self._batch_active
            self._batch_active = False
            on_done = self._on_speech_done
        self.stop_preview()
        if gm is not None:
            try:
                gm.cancel()
            except Exception:
                pass
        if el is not None:
            try:
                el.cancel()
            except Exception:
                pass
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass
        self._speaking = False
        if on_lvl is not None:
            try:
                on_lvl(0.0)
            except Exception:
                pass
        if was_batch and on_done is not None:
            try:
                on_done()
            except Exception:
                pass

    def _is_duplicate(self, text: str) -> bool:
        norm = " ".join((text or "").lower().split())
        if not norm:
            return True
        now = time.time()
        with self._lock:
            if norm == self._last_text and (now - self._last_ts) < self._dedupe_window_s:
                return True
            self._last_text = norm
            self._last_ts = now
            return False

    def enqueue(
        self,
        text: str,
        *,
        language: Optional[str] = None,
        voice_override: Optional[str] = None,
        rate_override: Optional[str] = None,
        on_level: Optional[Callable[[float], None]] = None,
        on_pcm_chunk: Optional[Callable] = None,
        on_done: Optional[Callable[[bool], None]] = None,
        on_unavailable: Optional[Callable[[str, str], None]] = None,
        force_local_engine: bool = False,
        keep_task: bool = False,
        allow_duplicate: bool = False,
    ) -> Optional[_SpeechJob]:
        """Queue speech through the single centralized voice identity."""
        clean = (text or "").strip()
        if not clean:
            return None
        if not allow_duplicate and self._is_duplicate(clean):
            print(f"[VoiceManager] Skipped duplicate announcement: {clean[:60]!r}")
            return None

        prof = get_active_voice_profile(
            voice_override=voice_override,
            language_override=language,
            rate_override=rate_override,
        )

        # In legacy Gemini Live mode (ONLY when neither Gemini Voice Design nor ElevenLabs is primary)
        if prof.tts_backend not in ("gemini_tts", "elevenlabs") and not voice_override:
            with self._lock:
                live_cb = self._live_speaker
            if live_cb is not None:
                try:
                    if live_cb(clean):
                        self._record_event("gemini_live", prof.live_voice, prof.gender, clean, True)
                        if on_done:
                            on_done(True)
                        return None
                except Exception as e:
                    print(f"[VoiceManager] Live speaker hook failed: {e}")

        self._ensure_worker()
        self._stop_flag.clear()
        job = _SpeechJob(
            text=clean,
            language=language,
            voice_override=voice_override,
            rate_override=rate_override,
            on_level=on_level,
            on_pcm_chunk=on_pcm_chunk,
            on_done=on_done,
            on_unavailable=on_unavailable,
            force_local_engine=force_local_engine,
            keep_task=keep_task,
        )
        self._queue.put(job)
        return job

    def speak_blocking(
        self,
        text: str,
        *,
        language: Optional[str] = None,
        voice_override: Optional[str] = None,
        rate_override: Optional[str] = None,
        on_level: Optional[Callable[[float], None]] = None,
        on_pcm_chunk: Optional[Callable] = None,
        on_unavailable: Optional[Callable[[str, str], None]] = None,
        force_local_engine: bool = False,
        keep_task: bool = False,
        allow_duplicate: bool = True,
        timeout: float = 60.0,
    ) -> bool:
        """Speak synchronously via the serialized FIFO queue (never overlaps)."""
        job = self.enqueue(
            text,
            language=language,
            voice_override=voice_override,
            rate_override=rate_override,
            on_level=on_level,
            on_pcm_chunk=on_pcm_chunk,
            on_unavailable=on_unavailable,
            force_local_engine=force_local_engine,
            keep_task=keep_task,
            allow_duplicate=allow_duplicate,
        )
        if job is None:
            return self.last_engine in ("gemini_tts", "elevenlabs", "gemini_live")
        job.done_event.wait(timeout=timeout)
        return job.succeeded

    def stop_preview(self) -> None:
        """Cleanly cancel any in-flight Gemini Live voice preview without touching active voice."""
        self._preview_gen += 1
        self._preview_stop.set()
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass

    def speak_gemini_live_preview(
        self,
        voice_name: str,
        text: str,
        *,
        on_status: Optional[Callable[[str, bool], None]] = None,
    ) -> None:
        """Play a real Gemini Live voice sample WITHOUT changing the active saved voice."""
        from memory.config_manager import (
            get_gemini_key,
            get_live_voice,
            get_output_device,
            get_response_language_info,
            normalize_voice_name,
        )

        self.stop_preview()
        norm_key = normalize_voice_name(voice_name)
        live_voice = get_live_voice(norm_key)
        self._preview_gen += 1
        my_gen = self._preview_gen
        self._preview_stop.clear()

        def _notify(msg: str, ok: bool = True) -> None:
            if on_status:
                try:
                    on_status(msg, ok)
                except Exception:
                    pass

        def _worker() -> None:
            import asyncio
            import sounddevice as sd

            api_key = (get_gemini_key() or "").strip()
            if not api_key:
                _notify("Preview failed: Gemini API key missing.", False)
                return

            _notify(f"Previewing {live_voice}…", True)

            async def _run_once() -> tuple[bool, str]:
                from google import genai
                from google.genai import types
                from core import audio_devices

                try:
                    import main as _main_mod
                    model_id = getattr(_main_mod, "LIVE_MODEL", "models/gemini-3.1-flash-live-preview")
                except Exception:
                    model_id = "models/gemini-3.1-flash-live-preview"

                lang_code = get_response_language_info().get("code", "ta-IN")
                cfg = types.LiveConnectConfig(
                    response_modalities=["AUDIO"],
                    system_instruction=(
                        "You are playing a brief voice preview sample. "
                        "Read ONLY the requested sample sentence naturally in the requested language, "
                        "with no extra commentary or prefixes."
                    ),
                    speech_config=types.SpeechConfig(
                        language_code=lang_code,
                        voice_config=types.VoiceConfig(
                            prebuilt_voice_config=types.PrebuiltVoiceConfig(
                                voice_name=live_voice
                            )
                        ),
                    ),
                )

                client = genai.Client(api_key=api_key, http_options={"api_version": "v1alpha"})
                pcm_chunks: list[bytes] = []
                async with client.aio.live.connect(model=model_id, config=cfg) as sess:
                    if my_gen != self._preview_gen or self._preview_stop.is_set():
                        return False, "Cancelled"
                    await sess.send_client_content(
                        turns={"role": "user", "parts": [{"text": f"Say exactly: {text}"}]},
                        turn_complete=True,
                    )
                    async for resp in sess.receive():
                        if my_gen != self._preview_gen or self._preview_stop.is_set():
                            return False, "Cancelled"
                        if resp.data:
                            pcm_chunks.append(resp.data)
                        sc = getattr(resp, "server_content", None)
                        if sc and getattr(sc, "turn_complete", False):
                            break
                        if sum(len(c) for c in pcm_chunks) >= 24000 * 2 * 8:
                            break

                if not pcm_chunks:
                    return False, f"No audio returned for voice '{live_voice}'."
                if my_gen != self._preview_gen or self._preview_stop.is_set():
                    return False, "Cancelled"

                raw = b"".join(pcm_chunks)
                out_dev = audio_devices.resolve(get_output_device(), "output")
                try:
                    with sd.RawOutputStream(
                        samplerate=24000,
                        channels=1,
                        dtype="int16",
                        blocksize=1024,
                        device=out_dev,
                    ) as st:
                        step = 4800
                        for pos in range(0, len(raw), step):
                            if my_gen != self._preview_gen or self._preview_stop.is_set():
                                return False, "Cancelled"
                            st.write(raw[pos : pos + step])
                except Exception as play_err:
                    return False, f"Speaker playback error: {play_err}"
                return True, f"Preview complete ({live_voice})"

            loop = asyncio.new_event_loop()
            try:
                ok, msg = loop.run_until_complete(asyncio.wait_for(_run_once(), timeout=22.0))
                if my_gen == self._preview_gen:
                    self._record_event("gemini_live_preview", live_voice, "female" if is_female_voice(live_voice) else "male", text, ok, "" if ok else msg)
                    _notify(msg, ok)
            except asyncio.TimeoutError:
                if my_gen == self._preview_gen:
                    _notify(f"Preview timed out for {live_voice}.", False)
            except Exception as exc:
                if my_gen == self._preview_gen:
                    _notify(f"Preview failed ({live_voice}): {str(exc)[:80]}", False)
            finally:
                try:
                    loop.close()
                except Exception:
                    pass

        t = threading.Thread(target=_worker, name=f"VoicePreview-{live_voice}", daemon=True)
        self._preview_thread = t
        t.start()

    def speak_preview(self, voice_name: str, text: str, rate: Optional[str] = None, on_status: Optional[Callable[[str, bool], None]] = None) -> None:
        """Preview speech in the requested Gemini Live voice WITHOUT changing active voice."""
        self.speak_gemini_live_preview(voice_name, text, on_status=on_status)

    def _notify_batch_start(self, keep_task: bool) -> None:
        with self._lock:
            if self._batch_active:
                return
            self._batch_active = True
            cb = self._on_speech_start
        if cb is not None:
            try:
                cb(keep_task)
            except Exception:
                pass

    def _notify_batch_done_if_empty(self) -> None:
        if not self._queue.empty() and not self._stop_flag.is_set():
            return
        with self._lock:
            if not self._batch_active:
                return
            self._batch_active = False
            cb = self._on_speech_done
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _worker_loop(self) -> None:
        while True:
            job = self._queue.get()
            if self._stop_flag.is_set():
                job.done_event.set()
                self._notify_batch_done_if_empty()
                continue
            try:
                prof = get_active_voice_profile(
                    voice_override=job.voice_override,
                    language_override=job.language,
                    rate_override=job.rate_override,
                )
                if prof.tts_backend == "gemini_tts":
                    job.succeeded = self._execute_gemini_tts(job, prof)
                elif prof.tts_backend == "elevenlabs":
                    job.succeeded = self._execute_elevenlabs_tts(job, prof)
                else:
                    job.succeeded = self._execute_local_tts(job, prof)
            except Exception as e:
                print(f"[VoiceManager] Worker error: {e}")
                job.succeeded = False
            finally:
                self._speaking = False
                if job.on_done:
                    try:
                        job.on_done(job.succeeded)
                    except Exception:
                        pass
                job.done_event.set()
                self._notify_batch_done_if_empty()

    def _execute_gemini_tts(self, job: _SpeechJob, prof: VoiceProfile) -> bool:
        """Synthesize & stream using the EXACT configured Gemini Voice Design ID (voice_mznpkpibx47j).

        Uses models/gemini-3.8-flash-tts (with same-voice fallback to models/gemini-3.8-flash-lite-tts).
        STRICT RULE: Never silently falls back to EdgeTTS, SAPI5, pyttsx3, or a different voice!
        """
        from core.tts import GeminiTTSError

        engine = self._get_gemini_tts_engine(prof.gemini_tts_voice_id, prof.gemini_tts_model_id)
        with self._lock:
            global_pcm = self._on_pcm_chunk
            global_lvl = self._on_level
            global_txt = self._on_text_start

        pcm_cb = job.on_pcm_chunk or global_pcm
        lvl_cb = job.on_level or global_lvl

        speech_started_flag = [False]

        def _on_first_audible() -> None:
            if speech_started_flag[0] or self._stop_flag.is_set():
                return
            speech_started_flag[0] = True
            self._notify_batch_start(job.keep_task)
            if global_txt is not None:
                try:
                    global_txt(job.text)
                except Exception:
                    pass

        self._speaking = True
        last_err = ""
        for attempt in range(1, 3):
            if self._stop_flag.is_set():
                return False
            try:
                ok = engine.speak(
                    job.text,
                    on_level=lvl_cb,
                    on_pcm_chunk=pcm_cb,
                    on_first_audio=_on_first_audible,
                    apply_warp=False,
                    warp_intensity=0.0,
                )
                self.last_metrics = dict(getattr(engine, "last_metrics", {}) or {})
                if ok:
                    if not speech_started_flag[0]:
                        _on_first_audible()
                    self._record_event(
                        "gemini_tts",
                        prof.gemini_tts_voice_id,
                        prof.gender,
                        job.text,
                        True,
                    )
                    return True
                if self._stop_flag.is_set():
                    return False
                last_err = f"Gemini TTS playback stopped early for Voice ID '{prof.gemini_tts_voice_id}'"
                break
            except GeminiTTSError as err:
                if self._stop_flag.is_set():
                    return False
                last_err = str(err)
                print(f"[VoiceManager] Gemini TTS error (attempt {attempt}, code={err.code}): {last_err}")
                if not err.retryable or attempt >= 2 or self._stop_flag.is_set():
                    break
                delay = err.retry_after if err.retry_after > 0 else 1.0
                time.sleep(min(3.0, delay))
            except Exception as exc:
                if self._stop_flag.is_set():
                    return False
                last_err = f"Gemini TTS unexpected failure for Voice ID '{prof.gemini_tts_voice_id}': {exc}"
                print(f"[VoiceManager] {last_err}")
                if attempt >= 2 or self._stop_flag.is_set():
                    break
                time.sleep(0.8)

        # Failed after same-voice attempts → clear diagnostic, ZERO fallback to another TTS voice!
        self._record_event(
            "gemini_tts",
            prof.gemini_tts_voice_id,
            prof.gender,
            job.text,
            False,
            err=last_err,
        )
        if job.on_unavailable:
            try:
                job.on_unavailable(job.text, last_err)
            except Exception:
                pass
        with self._lock:
            tlog = self._text_fallback_logger
        if tlog:
            try:
                tlog(f"SYS: Gemini Design 2 voice ({prof.gemini_tts_voice_id}) — {last_err}")
            except Exception:
                pass
        return False

    def _execute_elevenlabs_tts(self, job: _SpeechJob, prof: VoiceProfile) -> bool:
        """Synthesize & stream using the EXACT configured ElevenLabs Voice ID.

        STRICT RULE: Never silently falls back to EdgeTTS, SAPI5, pyttsx3, or Gemini Live voice!
        """
        from core.tts import ElevenLabsError

        engine = self._get_elevenlabs_engine(prof.elevenlabs_voice_id, prof.elevenlabs_model_id)
        with self._lock:
            global_pcm = self._on_pcm_chunk
            global_lvl = self._on_level
            global_txt = self._on_text_start

        pcm_cb = job.on_pcm_chunk or global_pcm
        lvl_cb = job.on_level or global_lvl

        speech_started_flag = [False]

        def _on_first_audible() -> None:
            if speech_started_flag[0] or self._stop_flag.is_set():
                return
            speech_started_flag[0] = True
            self._notify_batch_start(job.keep_task)
            if global_txt is not None:
                try:
                    global_txt(job.text)
                except Exception:
                    pass

        self._speaking = True
        last_err = ""
        for attempt in range(1, 4):
            if self._stop_flag.is_set():
                return False
            try:
                try:
                    ok = engine.speak(
                        job.text,
                        on_level=lvl_cb,
                        on_pcm_chunk=pcm_cb,
                        on_first_audio=_on_first_audible,
                        apply_warp=False,
                        warp_intensity=0.0,
                    )
                except TypeError:
                    _on_first_audible()
                    ok = engine.speak(
                        job.text,
                        on_level=lvl_cb,
                        on_pcm_chunk=pcm_cb,
                        apply_warp=False,
                        warp_intensity=0.0,
                    )
                self.last_metrics = dict(getattr(engine, "last_metrics", {}) or {})
                if ok:
                    if not speech_started_flag[0]:
                        _on_first_audible()
                    self._record_event(
                        "elevenlabs",
                        prof.elevenlabs_voice_id,
                        prof.gender,
                        job.text,
                        True,
                    )
                    return True
                # Interrupted mid-flight — do not treat as an error or retry
                if self._stop_flag.is_set():
                    return False
                last_err = f"ElevenLabs playback stopped early for Voice ID '{prof.elevenlabs_voice_id}'"
                break
            except ElevenLabsError as err:
                if self._stop_flag.is_set():
                    return False
                last_err = str(err)
                print(f"[VoiceManager] ElevenLabs error (attempt {attempt}, code={err.code}): {last_err}")
                if not err.retryable or attempt >= 3 or self._stop_flag.is_set():
                    break
                delay = err.retry_after if err.retry_after > 0 else (0.45 * attempt)
                time.sleep(min(3.0, delay))
            except Exception as exc:
                if self._stop_flag.is_set():
                    return False
                last_err = f"ElevenLabs unexpected failure for Voice ID '{prof.elevenlabs_voice_id}': {exc}"
                print(f"[VoiceManager] {last_err}")
                if attempt >= 3 or self._stop_flag.is_set():
                    break
                time.sleep(0.45 * attempt)

        # Failed after bounded same-voice retries → log clear error, ZERO fallback to another TTS!
        self._record_event(
            "elevenlabs",
            prof.elevenlabs_voice_id,
            prof.gender,
            job.text,
            False,
            err=last_err,
        )
        if job.on_unavailable:
            try:
                job.on_unavailable(job.text, last_err)
            except Exception:
                pass
        with self._lock:
            tlog = self._text_fallback_logger
        if tlog:
            try:
                tlog(f"SYS: ElevenLabs voice error ({prof.elevenlabs_voice_id}) — {last_err}")
            except Exception:
                pass
        return False

    def _execute_local_tts(self, job: _SpeechJob, prof: VoiceProfile) -> bool:
        """Legacy non-ElevenLabs EdgeTTS path (only used when tts_backend != 'elevenlabs').
        STRICT RULE: Never falls back to pyttsx3 / Windows SAPI5 / another voice!
        """
        with self._lock:
            if self._live_speaker is not None and not job.voice_override:
                print(f"[VoiceManager] Blocked local EdgeTTS while Gemini Live is active: {job.text[:60]!r}")
                return False

        from core.tts import EdgeTTSEngine, resolve_voice_for_text

        resolved_voice = resolve_voice_for_text(job.text, prof.edge_voice, active_lang=prof.language)
        engine = EdgeTTSEngine(
            voice=resolved_voice,
            rate=prof.rate,
            pitch=prof.pitch,
            language=prof.language,
            allow_sapi_fallback=False,
        )

        self._speaking = True
        self._notify_batch_start(job.keep_task)
        last_err = ""
        for attempt in range(1, 4):
            if self._stop_flag.is_set():
                return False
            try:
                ok = engine.speak(
                    job.text,
                    on_level=job.on_level or self._on_level,
                    apply_warp=prof.warp_enabled,
                    warp_intensity=prof.warp_intensity,
                )
                if ok is not False:
                    self._record_event("edgetts", resolved_voice, prof.gender, job.text, True)
                    return True
                last_err = f"EdgeTTS returned no audio on attempt {attempt} for voice '{resolved_voice}'"
            except Exception as e:
                last_err = f"EdgeTTS attempt {attempt} failed for '{resolved_voice}': {e}"
            print(f"[VoiceManager] {last_err}")
            if attempt < 3:
                time.sleep(0.35 * attempt)

        self._record_event("edgetts", resolved_voice, prof.gender, job.text, False, err=last_err)
        if job.on_unavailable:
            try:
                job.on_unavailable(job.text, last_err)
            except Exception:
                pass
        with self._lock:
            tlog = self._text_fallback_logger
        if tlog:
            try:
                tlog(f"SYS: Voice temporarily unavailable ({resolved_voice}) — showing text only.")
            except Exception:
                pass
        return False


_MANAGER = UnifiedVoiceManager()


def get_voice_manager() -> UnifiedVoiceManager:
    return _MANAGER
