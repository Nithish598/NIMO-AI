"""
Text-to-Speech engines for ULTRON.
Maintained by Nithish (https://github.com/Nithish598/astra).

EdgeTTS     – free Microsoft TTS (internet required, no API key)
Kokoro      – fully offline neural TTS (~330 MB model)
ElevenLabs  – cloud API (API key required, best quality)
"""
from __future__ import annotations

import asyncio
import os
import queue as _queue
import re
import threading
import time
from typing import Callable, Optional

import numpy as np
import sounddevice as sd



# USE_TF=0 stops transformers from importing TensorFlow (saves 4-8 s startup).
# Do NOT set USE_TORCH or USE_JAX explicitly — forcing those values breaks
# transformers' lazy-loader on certain versions, causing AutoModel and other
# classes to vanish from the public namespace.  Auto-detection is reliable.
os.environ.setdefault("USE_TF",                 "0")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


# ---------------------------------------------------------------------------
# Audio playback helpers
# ---------------------------------------------------------------------------

def _to_numpy(samples) -> np.ndarray:
    """Convert samples to float32 numpy array.

    Handles both numpy arrays and PyTorch tensors (Kokoro >= 0.9).

    PyTorch built against numpy 1.x raises RuntimeError('Numpy is not available')
    when numpy 2.x is installed.  The .tolist() fallback always works regardless
    of PyTorch / numpy version pairing.
    """
    if hasattr(samples, "detach"):                  # PyTorch tensor
        t = samples.detach().cpu().float()
        try:
            return t.numpy()                        # fast path (compatible versions)
        except RuntimeError:
            # PyTorch/numpy version mismatch — convert via Python list (always safe)
            return np.asarray(t.tolist(), dtype=np.float32)
    return np.asarray(samples, dtype=np.float32)


def _compress_silence(
    arr: np.ndarray,
    sample_rate: int    = 24_000,
    max_silence_ms: int = 500,    # cap punctuation pauses — keeps natural rhythm
    threshold: float    = 0.003,  # RMS below this = silence; lower = less clipping
) -> np.ndarray:
    """
    Shorten Kokoro's very long punctuation pauses (1-2 s → ≤500 ms).
    Conservative settings preserve natural prosody; only trims extreme pauses.
    """
    max_samp  = int(max_silence_ms * sample_rate / 1000)
    frame_len = 240                   # ~10 ms at 24 kHz
    out: list[np.ndarray] = []
    silent_acc = 0

    for i in range(0, len(arr), frame_len):
        chunk = arr[i : i + frame_len]
        if np.sqrt(np.mean(chunk ** 2) + 1e-12) < threshold:
            silent_acc += len(chunk)
            if silent_acc <= max_samp:
                out.append(chunk)
        else:
            silent_acc = 0
            out.append(chunk)

    return np.concatenate(out) if out else arr


def _play_np(samples, sample_rate: int, is_first: bool = True, is_last: bool = True) -> None:
    """Play float32 mono (or stereo) audio via sounddevice.
    Accepts numpy arrays or PyTorch tensors.
    """
    arr = _to_numpy(samples)
    if arr.size == 0:
        return
    parts = []
    if is_first:
        parts.append(np.zeros(int(0.26 * sample_rate), dtype=arr.dtype))
    parts.append(arr)
    if is_last:
        parts.append(np.zeros(int(0.16 * sample_rate), dtype=arr.dtype))
    if len(parts) > 1:
        arr = np.concatenate(parts)
    sd.play(arr, sample_rate)
    sd.wait()


# ── ULTRON Robotic Voice Warp DSP ────────────────────────────────────────────

def apply_ultron_voice_warp(
    audio: np.ndarray,
    sr: int = 24000,
    intensity: float = 0.50,
) -> np.ndarray:
    """
    Applies optional ULTRON robotic voice modulation:
      1. Dual-stage metallic comb filters (8.5ms and 13.5ms delay with phase inversion)
         simulating the internal reflections of a vibranium vocal chassis.
      2. Sub-octave harmonic underlay: deepens fundamental frequencies (60Hz - 110Hz).
      3. Warm soft-knee analog saturation (tanh) introducing subtle mechanical rasp.
      4. Balanced wet/dry mixing preserving 100% speech intelligibility in both English & Hindi.
    """
    if audio.size == 0:
        return audio

    dry = audio.astype(np.float32)

    # 1. Primary Metallic Comb (8.5 ms delay - vocal tract reflection)
    d1 = int(0.0085 * sr)
    comb1 = np.zeros_like(dry)
    if len(dry) > d1:
        comb1[d1:] = dry[:-d1] * 0.38

    # 2. Secondary Out-of-Phase Comb (13.2 ms delay - chassis shell reflection)
    d2 = int(0.0132 * sr)
    comb2 = np.zeros_like(dry)
    if len(dry) > d2:
        comb2[d2:] = -dry[:-d2] * 0.24

    # 3. Sub-harmonic Octave Underlay (synthesizes deep vibranium sub-bass)
    half_wave = np.clip(dry, 0, None)
    step = max(2, int(sr / 350))
    if len(half_wave) > step:
        sub_env = np.convolve(half_wave, np.ones(step) / step, mode="same")
    else:
        sub_env = half_wave
    sub_octave = np.sin(np.pi * np.cumsum(sub_env) / sr * 90.0) * 0.16

    # 4. Soft Saturation / Mechanical Grit
    wet = dry + comb1 + comb2 + sub_octave
    saturated = np.tanh(wet * 1.30) / 1.30

    # 5. Blend Dry + Wet based on intensity
    result = (1.0 - intensity) * dry + intensity * saturated

    # Prevent digital clipping with headroom
    peak = np.max(np.abs(result))
    if peak > 1e-4:
        result = result / peak * 0.90

    return result.astype(np.float32)


def _play_audio_bytes(
    audio_bytes: bytes,
    on_level: Optional[Callable[[float], None]] = None,
    apply_warp: Optional[bool] = None,
    warp_intensity: Optional[float] = None,
) -> None:
    """Decode MP3/WAV/OGG bytes and play via sounddevice (uses miniaudio)."""
    import miniaudio
    decoded = miniaudio.decode(
        audio_bytes,
        output_format=miniaudio.SampleFormat.FLOAT32,
        nchannels=1,
    )
    samples = np.array(decoded.samples, dtype=np.float32)

    # Apply cinematic Ultron movie voice warp ONLY when enabled AND NOT a female voice!
    try:
        from memory.config_manager import get_ultron_voice_warp, get_voice_warp_intensity, get_voice
        use_warp = apply_warp if apply_warp is not None else (
            get_ultron_voice_warp() and not _is_female_persona(get_voice())
        )
        if use_warp:
            intensity = float(warp_intensity) if warp_intensity is not None else float(get_voice_warp_intensity())
            samples = apply_ultron_voice_warp(samples, decoded.sample_rate, intensity=intensity)
    except Exception:
        pass

    # Anti-clipping pre-roll & post-roll silence buffer:
    # On Windows WASAPI / PortAudio, physical hardware DACs, audio amplifiers,
    # and Bluetooth headsets take ~150-250ms to un-mute and wake from standby.
    # Prepending 260ms of silence guarantees the hardware is fully awake before
    # the first syllable (e.g., "Hello") plays, preventing skipped first words.
    sr = decoded.sample_rate
    preroll = np.zeros(int(0.26 * sr), dtype=np.float32)
    postroll = np.zeros(int(0.16 * sr), dtype=np.float32)
    samples = np.concatenate([preroll, samples, postroll])

    device = None
    try:
        from memory.config_manager import get_output_device
        from core import audio_devices
        out_name = get_output_device()
        device = audio_devices.resolve(out_name, "output")
    except Exception:
        pass

    if on_level is None:
        try:
            sd.play(samples, decoded.sample_rate, device=device)
            sd.wait()
            return
        except Exception:
            sd.play(samples, decoded.sample_rate)
            sd.wait()
            return

    idx = 0
    total = len(samples)
    done_event = threading.Event()

    def callback(outdata, frames, time_info, status):
        nonlocal idx
        rem = total - idx
        if rem <= 0:
            outdata.fill(0)
            done_event.set()
            return
        take = min(frames, rem)
        chunk = samples[idx : idx + take]
        if take < frames:
            outdata[:take, 0] = chunk
            outdata[take:, 0] = 0
            done_event.set()
        else:
            outdata[:, 0] = chunk
        idx += take
        rms = float(np.sqrt(np.mean(chunk ** 2))) if take > 0 else 0.0
        lvl = min(1.0, max(0.0, rms * 4.0))
        try:
            on_level(lvl)
        except Exception:
            pass

    try:
        with sd.OutputStream(
            samplerate=decoded.sample_rate,
            channels=1,
            dtype="float32",
            blocksize=1024,
            callback=callback,
            device=device,
        ):
            done_event.wait()
    except Exception:
        try:
            sd.play(samples, decoded.sample_rate, device=device)
            sd.wait()
        except Exception:
            sd.play(samples, decoded.sample_rate)
            sd.wait()
    finally:
        try:
            on_level(0.0)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Text Normalisation & Sentence Chunking
# ---------------------------------------------------------------------------

def _clean_tts_text(text: str) -> str:
    """Strip markdown formatting, code snippets, URLs, emojis, and noisy symbols before synthesis."""
    if not text:
        return ""
    # Strip markdown code blocks
    text = re.sub(r"```[\s\S]*?```", "", text)
    # Unwrap inline code `code` -> code
    text = re.sub(r"`([^`]+)`", r"\1", text)
    # Convert markdown links [Label](url) -> Label
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)
    # Strip bare URLs
    text = re.sub(r"https?://\S+", "", text)
    # Strip markdown symbols like *, _, #, >, ~, |
    text = re.sub(r"[*_~#>|]", "", text)
    # Clean bullet glyphs
    text = re.sub(r"[\u2022\u25cf\u25cb\u25aa\u25ab\u25b6\u25c0]", " ", text)
    # Strip emojis and pictographs that cause TTS synthesis delays or mispronunciations
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text)
    text = re.sub(r"[\u2600-\u27bf]", "", text)
    text = re.sub(r"[\ufe00-\ufe0f]", "", text)
    # Strip assistant persona prefix if echoed by LLM (e.g. "Ultron: ...", "Assistant: ...")
    text = re.sub(r"^(?:ultron|jarvis|assistant|system)\s*:\s*", "", text, flags=re.IGNORECASE)
    # Strip leading quotes, colons, dashes, ellipses, or punctuation that cause TTS stutter
    text = re.sub(r"^[\"\'“”‘’`:—\-\s\.\,\;]+", "", text)
    # Strip trailing quotes or formatting
    text = re.sub(r"[\"\'“”‘’`\s]+$", "", text)
    # Normalize whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _split_speech_chunks(text: str, max_chars: int = 180) -> list[str]:
    """Break text into natural, sentence-aligned chunks for fast, zero-timeout synthesis.
    Preserves Tamil, Devanagari, and Telugu Unicode clusters."""
    if len(text) <= max_chars:
        return [text]
    # Split on English + Indic sentence terminators (. ! ? । ॥)
    raw_parts = re.split(r"(?<=[.!?।॥])\s+", text)
    chunks: list[str] = []
    curr = ""
    for part in raw_parts:
        part = part.strip()
        if not part:
            continue
        if len(part) > max_chars:
            # Break long Indic/English sentences cleanly at word boundaries
            sub_words = part.split(" ")
            for w in sub_words:
                if not w:
                    continue
                if len(curr) + len(w) + 1 <= max_chars:
                    curr = f"{curr} {w}".strip() if curr else w
                else:
                    if curr:
                        chunks.append(curr)
                    curr = w
        elif len(curr) + len(part) + 1 <= max_chars:
            curr = f"{curr} {part}".strip() if curr else part
        else:
            if curr:
                chunks.append(curr)
            curr = part
    if curr:
        chunks.append(curr)
    return chunks


# ---------------------------------------------------------------------------
# Engines
# ---------------------------------------------------------------------------

class Pyttsx3TTSEngine:
    """Offline Windows SAPI5 TTS engine."""

    def __init__(self, voice_id: Optional[str] = None, rate: int = 190):
        self.voice_id = voice_id
        self.rate = rate

    def speak(self, text: str) -> None:
        clean = _clean_tts_text(text)
        if not clean:
            return
        import pyttsx3
        engine = pyttsx3.init()
        target_voice = self.voice_id
        if not target_voice:
            try:
                from memory.config_manager import get_voice
                v_name = get_voice().lower()
                is_female = v_name in ("friday", "nova", "kore", "aoede", "leda", "leda (kawaii)", "zephyr", "achird", "callirrhoe")
                for v in engine.getProperty("voices"):
                    vl = v.name.lower()
                    if is_female and any(k in vl for k in ("zira", "hazel", "eva", "female")):
                        target_voice = v.id
                        break
                    elif not is_female and any(k in vl for k in ("david", "george", "mark", "male")):
                        target_voice = v.id
                        break
            except Exception:
                pass

        if target_voice:
            try:
                engine.setProperty("voice", target_voice)
            except Exception:
                pass
        try:
            engine.setProperty("rate", self.rate)
        except Exception:
            pass

        # Try offline DSP warp path via temporary audio render
        import tempfile
        import time as _t_mod
        from pathlib import Path
        temp_wav = Path(tempfile.gettempdir()) / f"ultron_dsp_{os.getpid()}_{_t_mod.time_ns()}.wav"
        rendered = False
        try:
            engine.save_to_file(clean, str(temp_wav))
            engine.runAndWait()
            try:
                engine.stop()
            except Exception:
                pass

            if temp_wav.exists() and temp_wav.stat().st_size > 44:
                import miniaudio
                decoded = miniaudio.decode_file(
                    str(temp_wav),
                    output_format=miniaudio.SampleFormat.FLOAT32,
                    nchannels=1,
                )
                samples = np.array(decoded.samples, dtype=np.float32)

                # Apply ULTRON robotic voice warp
                try:
                    from memory.config_manager import get_ultron_voice_warp, get_voice_warp_intensity
                    if get_ultron_voice_warp():
                        intensity = get_voice_warp_intensity()
                        samples = apply_ultron_voice_warp(samples, decoded.sample_rate, intensity=intensity)
                except Exception:
                    pass

                _play_np(samples, decoded.sample_rate)
                rendered = True
        except Exception:
            rendered = False
        finally:
            try:
                if temp_wav.exists():
                    temp_wav.unlink(missing_ok=True)
            except Exception:
                pass

        if not rendered:
            # Direct fallback path
            try:
                engine.say(clean)
                engine.runAndWait()
                engine.stop()
            except Exception:
                pass


# ── Dynamic Language-Aware Neural Voice Routing ─────────────────────────────

def is_tamil_content(text: str) -> bool:
    """Detects Tamil Unicode script (U+0B80 to U+0BFF)."""
    return bool(text and re.search(r"[\u0B80-\u0BFF]", text))


def is_telugu_content(text: str) -> bool:
    """Detects Telugu Unicode script (U+0C00 to U+0C7F)."""
    return bool(text and re.search(r"[\u0C00-\u0C7F]", text))


def is_hindi_content(text: str) -> bool:
    """Detects Devanagari script or conversational Hindi / Hinglish phrasing (never Tanglish)."""
    if not text:
        return False
    # Tamil or Telugu scripts take absolute precedence — never mistake for Hindi
    if is_tamil_content(text) or is_telugu_content(text):
        return False
    # 1. Devanagari Unicode block (U+0900 to U+097F)
    if re.search(r"[\u0900-\u097F]", text):
        return True
    # 2. Conversational Hindi / Hinglish vocabulary markers
    hinglish_markers = {
        "haan", "nahi", "nahin", "kya", "kaise", "kaisa", "kaisi", "karenge",
        "karna", "karo", "kijiye", "kariye", "theek", "thik", "accha", "achha",
        "bataiye", "batao", "hum", "aap", "mera", "meri", "mere", "aapka", "aapki",
        "namaste", "namaskar", "shukriya", "dhanyawad", "alvida", "kholo", "chalu",
        "band", "roko", "aaj", "kal", "abhi", "zaroor", "bolo", "boliye", "kripya",
        "sunao", "suno", "madad", "chahiye", "raha", "rahe", "rahi", "hoga", "hogi"
    }
    words = set(re.findall(r"\b[a-zA-Z]+\b", text.lower()))
    return len(words.intersection(hinglish_markers)) >= 2


def _is_female_persona(voice_hint: str) -> bool:
    try:
        from memory.config_manager import get_voice
        v_cfg = get_voice().lower()
    except Exception:
        v_cfg = ""
    combined = f"{voice_hint or ''} {v_cfg}".lower()
    return any(f in combined for f in (
        "aria", "jenny", "swara", "pallavi", "shruti", "neerja",
        "female", "kore", "aoede", "friday", "nova",
        "leda", "zephyr", "achird", "callirrhoe", "kawaii",
    ))


def resolve_voice_for_text(
    text: str,
    default_voice: str,
    active_lang: Optional[str] = None,
) -> str:
    """Strictly routes text to the matching neural voice for the active response language.
    Never routes Tamil to Japanese/Hindi/Telugu/English fallback voices."""
    try:
        from memory.config_manager import (
            get_response_language,
            normalize_response_language,
        )
        lang_code = normalize_response_language(active_lang) or get_response_language()
    except Exception:
        lang_code = "ta"

    female = _is_female_persona(default_voice)

    # 1. Explicit Unicode script match in text ensures Tamil/Telugu/Devanagari never fail on English voice
    if is_tamil_content(text):
        return "ta-IN-PallaviNeural" if female else "ta-IN-ValluvarNeural"
    if is_telugu_content(text):
        return "te-IN-ShrutiNeural" if female else "te-IN-MohanNeural"
    if re.search(r"[\u0900-\u097F]", text or ""):
        return "hi-IN-SwaraNeural" if female else "hi-IN-MadhurNeural"

    # 2. Enforce active response language lock (never let default en-US voice hijack Tamil)
    if lang_code == "ta":
        return "ta-IN-PallaviNeural" if female else "ta-IN-ValluvarNeural"
    if lang_code == "hi":
        return "hi-IN-SwaraNeural" if female else "hi-IN-MadhurNeural"
    if lang_code == "te":
        return "te-IN-ShrutiNeural" if female else "te-IN-MohanNeural"

    # English ('en')
    if default_voice and default_voice.lower().startswith("en-"):
        return default_voice
    return "en-US-AriaNeural" if female else "en-US-AndrewNeural"


def _find_matching_sapi_voice(lang_code: str) -> Optional[str]:
    """Find a local Windows SAPI5 voice matching lang_code, or None if unavailable.
    Never returns an English/other-language voice when non-English is required."""
    try:
        import pyttsx3
        engine = pyttsx3.init()
        patterns = {
            "ta": ("tamil", "ta-in", "ta_in", "valluvar", "pallavi"),
            "hi": ("hindi", "hi-in", "hi_in", "kalpana", "hemant", "madhur", "swara"),
            "te": ("telugu", "te-in", "te_in", "chitra", "mohan", "shruti"),
            "en": ("english", "en-us", "en-in", "en-gb", "david", "zira", "mark", "hazel", "heera", "ravi"),
        }.get(lang_code, ())
        for v in engine.getProperty("voices"):
            desc = f"{getattr(v, 'name', '')} {getattr(v, 'id', '')}".lower()
            if any(p in desc for p in patterns):
                return v.id
    except Exception:
        pass
    return None


class EdgeTTSEngine:
    """Microsoft EdgeTTS – free, high-fidelity neural voices with strict language lock."""

    def __init__(
        self,
        voice: Optional[str] = None,
        rate: Optional[str] = None,
        pitch: Optional[str] = None,
        language: Optional[str] = None,
        allow_sapi_fallback: bool = False,
    ):
        self._voice = voice
        self._rate = rate
        self._pitch = pitch
        self._language = language
        self._allow_sapi_fallback = bool(allow_sapi_fallback)

    @property
    def voice(self) -> str:
        from memory.config_manager import get_edge_voice
        return self._voice or get_edge_voice()

    @property
    def rate(self) -> str:
        from memory.config_manager import get_voice_rate
        return self._rate or get_voice_rate() or "+15%"

    @property
    def pitch(self) -> str:
        try:
            from memory.config_manager import get_voice_pitch
            return self._pitch or get_voice_pitch(self.voice) or "-18Hz"
        except Exception:
            return self._pitch or "-18Hz"

    async def _synth_chunk(self, text: str, voice: str, rate: str, pitch: str = "-12Hz") -> bytes:
        import edge_tts
        for attempt in range(2):
            try:
                comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
                buf = bytearray()
                async for chunk in comm.stream():
                    if chunk["type"] == "audio":
                        buf.extend(chunk["data"])
                if buf:
                    return bytes(buf)
            except Exception as e:
                if attempt == 0:
                    await asyncio.sleep(0.3)
                    continue
                raise e
        return b""

    def speak(
        self,
        text: str,
        on_level: Optional[Callable[[float], None]] = None,
        apply_warp: Optional[bool] = None,
        warp_intensity: Optional[float] = None,
    ) -> bool:
        clean = _clean_tts_text(text)
        if not clean:
            return True

        try:
            from memory.config_manager import get_response_language, normalize_response_language
            active_lang = normalize_response_language(self._language) or get_response_language()
        except Exception:
            active_lang = "ta"

        active_voice = self.voice
        active_rate = self.rate
        active_pitch = self.pitch
        chunks = _split_speech_chunks(clean, max_chars=180)

        # Concurrently synthesize chunks with Semaphore(3)
        async def _synthesize_all() -> list[bytes]:
            sem = asyncio.Semaphore(3)
            async def _safe_synth(c: str) -> bytes:
                async with sem:
                    try:
                        chunk_voice = resolve_voice_for_text(c, active_voice, active_lang=active_lang)
                        cv_lower = chunk_voice.lower()
                        # Keep gender-consistent pitch locked to profile (never warp female voices)
                        if _is_female_persona(chunk_voice):
                            chunk_pitch = "+0Hz"
                        else:
                            chunk_pitch = active_pitch
                            if "ta-in" in cv_lower or "te-in" in cv_lower:
                                # Preserve natural Tamil/Telugu articulation with consistent deep tone
                                chunk_pitch = "-12Hz" if active_pitch.startswith("-") else active_pitch
                        return await asyncio.wait_for(
                            self._synth_chunk(c, chunk_voice, active_rate, chunk_pitch),
                            timeout=25.0
                        )
                    except Exception as ce:
                        print(f"[TTS] EdgeTTS chunk synthesis error: {ce}")
                        return b""
            return await asyncio.gather(*[_safe_synth(c) for c in chunks])

        loop = asyncio.new_event_loop()
        try:
            audio_chunks = loop.run_until_complete(_synthesize_all())
        finally:
            loop.close()

        # Combine all successful chunks into one stream for gapless playback
        combined = b"".join(b for b in audio_chunks if b)
        if combined:
            try:
                _play_audio_bytes(
                    combined,
                    on_level=on_level,
                    apply_warp=apply_warp,
                    warp_intensity=warp_intensity,
                )
                return True
            except Exception as pe:
                print(f"[TTS] Playback error: {pe}")
                return False

        # STRICT SINGLE-VOICE RULE: Never silently fall back to robotic Windows SAPI5 / pyttsx3!
        if self._allow_sapi_fallback:
            matching_sapi = _find_matching_sapi_voice(active_lang)
            if matching_sapi:
                print(f"[TTS] Legacy SAPI5 fallback explicitly enabled for '{active_lang}'.")
                try:
                    Pyttsx3TTSEngine(voice_id=matching_sapi, rate=190).speak(clean)
                    return True
                except Exception as e2:
                    print(f"[TTS] pyttsx3 fallback error: {e2}")

        print(
            f"[TTS] EdgeTTS voice '{active_voice}' unavailable for '{active_lang}'. "
            f"Refusing to switch to a secondary voice — displaying text only."
        )
        return False


# ---------------------------------------------------------------------------
# Kokoro import helper — auto-upgrades on version-mismatch errors
# ---------------------------------------------------------------------------

# Errors that indicate the installed kokoro uses old transformers classes
# (AlbertModel, AutoModel) that are no longer exported at the top level.
_KOKORO_COMPAT_ERRORS = ("AlbertModel", "AutoModel", "cannot import name")


def _import_kokoro_pipeline():
    """Import KPipeline, auto-upgrading kokoro if a version mismatch is found.

    Old kokoro (<0.9) imports AlbertModel / AutoModel from transformers.
    Newer transformers versions no longer export these at the top level,
    causing an ImportError.  kokoro>=0.9 removed these dependencies.

    When the error is detected we:
      1. Upgrade kokoro to >=0.9 via pip (silent, background)
      2. Flush stale kokoro entries from sys.modules
      3. Re-import — this time it should succeed
    """
    import sys

    def _try_import():
        from kokoro import KPipeline  # noqa: PLC0415
        return KPipeline

    try:
        return _try_import()
    except Exception as first_err:
        err_msg = str(first_err)
        if not any(marker in err_msg for marker in _KOKORO_COMPAT_ERRORS):
            # Unrelated error (kokoro not installed, etc.)
            raise RuntimeError(
                f"Kokoro import failed: {first_err}\n"
                "Run: pip install kokoro>=0.9 soundfile"
            ) from first_err

        # ── Version mismatch: upgrade kokoro silently and retry ──────────
        print("[TTS] Kokoro/transformers version mismatch detected — upgrading kokoro…")
        import subprocess
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "kokoro>=0.9",
             "--upgrade", "--quiet", "--disable-pip-version-check"],
            capture_output=True,
        )
        if result.returncode != 0:
            stderr = result.stderr.decode(errors="replace").strip()
            raise RuntimeError(
                f"Kokoro auto-upgrade failed: {stderr[:200]}\n"
                "Run manually: pip install kokoro>=0.9 soundfile"
            ) from first_err

        # Flush any stale kokoro submodules from the import cache
        stale = [k for k in sys.modules if k == "kokoro" or k.startswith("kokoro.")]
        for key in stale:
            del sys.modules[key]

        print("[TTS] Kokoro upgraded — retrying import…")
        try:
            return _try_import()
        except Exception as retry_err:
            raise RuntimeError(
                f"Kokoro still broken after upgrade: {retry_err}\n"
                "Run manually: pip install --upgrade kokoro transformers"
            ) from retry_err


# Kokoro voice prefix → KPipeline lang_code mapping
_KOKORO_LANG_CODES = {
    "a": "a",   # American English  (af_*, am_*)
    "b": "b",   # British English   (bf_*, bm_*)
    "j": "j",   # Japanese          (jf_*, jm_*)
    "z": "z",   # Mandarin Chinese  (zf_*, zm_*)
    "s": "s",   # Spanish           (sf_*, sm_*)
    "f": "f",   # French            (ff_*, fm_*)
    "h": "h",   # Hindi             (hf_*, hm_*)
    "i": "i",   # Italian           (if_*, im_*)
    "p": "p",   # Brazilian Portuguese
    "r": "r",   # Russian           (rf_*, rm_*)
    "e": "e",   # German            (ef_*, em_*)
}


class KokoroTTSEngine:
    """Fully offline Kokoro neural TTS.

    Model (~330 MB) is downloaded from HuggingFace on first use,
    then cached locally — subsequent starts load from disk.

    Warmup strategy: _init() runs synchronously in the background
    _do_tts() thread (not the UI thread).  After the pipeline loads,
    a dummy inference compiles the PyTorch JIT graph immediately so
    the first real speak() call has zero compilation overhead.
    """

    def __init__(self, voice: str = "af_heart", speed: float = 1.0):
        self.voice     = voice
        self.speed     = speed
        self._pipeline = None
        self._lock     = threading.Lock()
        self._init()   # blocking, but called from background thread

    @property
    def _lang_code(self) -> str:
        prefix = self.voice[0].lower() if self.voice else "a"
        return _KOKORO_LANG_CODES.get(prefix, "a")

    def _init(self) -> None:
        if self._pipeline is not None:
            return

        lang = self._lang_code

        # Prefer GPU — Kokoro on CUDA is ~10x faster than CPU.
        try:
            import torch
            device = "cuda" if torch.cuda.is_available() else "cpu"
            if device == "cpu":
                import os as _os
                n_threads = max(1, min(4, (_os.cpu_count() or 4) // 2))
                try:
                    torch.set_num_threads(n_threads)
                    torch.set_num_interop_threads(2)
                except RuntimeError:
                    pass
                print(
                    f"[TTS] Kokoro on CPU — for faster speech install CUDA PyTorch:\n"
                    "      pip install torch --index-url https://download.pytorch.org/whl/cu118"
                )
        except Exception:
            device = "cpu"

        print(f"[TTS] Kokoro — loading (lang='{lang}', device='{device}')…")

        KPipeline = _import_kokoro_pipeline()

        def _create_pipeline():
            try:
                return KPipeline(lang_code=lang, device=device)
            except TypeError:
                return KPipeline(lang_code=lang)   # older build — no device param

        try:
            self._pipeline = _create_pipeline()
        except Exception as _first_err:
            # Offline flag set but model not cached yet → clear flags and download once.
            # Keywords cover multiple huggingface_hub error message variants across versions.
            _e = str(_first_err).lower()
            _offline_keywords = (
                "offline", "not found", "cache", "localentry",
                "does not exist", "outgoing", "local_files_only",
            )
            if any(k in _e for k in _offline_keywords):
                print("[TTS] Kokoro model not in local cache — downloading (one-time, internet required)…")
                os.environ.pop("HF_HUB_OFFLINE",      None)
                os.environ.pop("TRANSFORMERS_OFFLINE", None)
                os.environ.pop("HF_DATASETS_OFFLINE",  None)
                try:
                    self._pipeline = _create_pipeline()
                except Exception as _dl_err:
                    raise RuntimeError(
                        f"Kokoro model download failed.\n"
                        f"Internet access is required the first time to download the voice model (~330 MB).\n"
                        f"After the first download it runs fully offline.\n"
                        f"Tip: Switch to EdgeTTS (free, no download) in the Configure panel if offline.\n"
                        f"Details: {_dl_err}"
                    ) from _dl_err
            else:
                raise

        print("[TTS] Kokoro compiling (first-time only)…")
        # Warmup: compiles PyTorch JIT graph so first real speak() call is instant.
        try:
            for _ in self._pipeline("hello", voice=self.voice, speed=self.speed):
                pass
            print("[TTS] Kokoro ready.")
        except Exception as e:
            print(f"[TTS] Kokoro warmup warning: {e}")

    def speak(self, text: str) -> None:
        clean = _clean_tts_text(text)
        if not clean:
            return
        with self._lock:
            if self._pipeline is None:
                self._init()

        # ── Concurrent synthesise + playback ────────────────────────────────
        # Kokoro generates audio chunks lazily.  Without threading, we:
        #   synthesise chunk N → play N → synthesise N+1 → play N+1 …
        # With a producer/consumer pair, chunk N+1 synthesises WHILE chunk N
        # plays, cutting perceived latency by the playback duration of all but
        # the last chunk (typically 1-3 s on multi-sentence responses).
        audio_q: "_queue.Queue[np.ndarray | None]" = _queue.Queue(maxsize=4)
        synth_error: list[Exception] = []

        def _synth():
            try:
                for _, _, audio in self._pipeline(clean, voice=self.voice, speed=self.speed):
                    if audio is not None:
                        arr = _to_numpy(audio)
                        arr = _compress_silence(arr)
                        if arr.size > 0:
                            audio_q.put(arr)          # blocks if player is slow (backpressure)
            except Exception as exc:
                synth_error.append(exc)
            finally:
                audio_q.put(None)                     # sentinel → player exits

        synth_thread = threading.Thread(target=_synth, daemon=True)
        synth_thread.start()

        # Player runs in this thread so sd.wait() doesn't block the synth thread.
        is_first = True
        while True:
            arr = audio_q.get()
            if arr is None:
                break
            _play_np(arr, 24000, is_first=is_first, is_last=False)
            is_first = False

        synth_thread.join()

        if synth_error:
            raise synth_error[0]


class ElevenLabsError(RuntimeError):
    """Classified ElevenLabs API or playback failure (never exposes API keys)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        code: str = "elevenlabs_error",
        retryable: bool = False,
        retry_after: float = 0.0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


def _sanitize_secret(msg: str, secret: str) -> str:
    text = str(msg or "")
    if secret and len(secret) >= 6:
        text = text.replace(secret, "***REDACTED***")
    return text


def _resolve_tts_output_device():
    try:
        from memory.config_manager import get_output_device
        from core import audio_devices
        out_name = get_output_device()
        return audio_devices.resolve(out_name, "output")
    except Exception:
        return None


def _invoke_pcm_callback(
    cb: Optional[Callable],
    pcm: Optional[np.ndarray],
    sr: int,
    audible_at: float,
) -> None:
    """Invoke on_pcm_chunk with (pcm, sr, audible_at) or legacy (pcm, sr)."""
    if cb is None:
        return
    try:
        cb(pcm, sr, audible_at)
    except TypeError:
        if pcm is not None:
            try:
                cb(pcm, sr)
            except Exception:
                pass
    except Exception:
        pass


class _RealtimePCMPlayer:
    """Callback-driven 24 kHz mono PCM output player with hardware DAC timestamp sync.

    Plays the unmodified ElevenLabs 24 kHz int16 PCM stream through PortAudio in exact
    20.0 ms (480-sample = _VIS_HOP) blocks at ~60 ms hardware latency. Every block
    computes its exact speaker presentation timestamp `time.time() + (outputBufferDacTime - currentTime)`
    and hands it off via a lock-free SimpleQueue so lip-sync stays locked 1:1 with audible
    speech without drift, cursor resets, or audio alteration.
    """

    SAMPLE_RATE = 24000
    BLOCK_SAMPLES = 480        # 20.0 ms per block (exact match to _VIS_HOP = 480)
    START_JITTER_BYTES = 1920  # 40 ms jitter buffer before opening speakers
    TARGET_LATENCY_S = 0.06    # ~60 ms hardware DAC buffer

    def __init__(
        self,
        *,
        device=None,
        on_pcm_chunk: Optional[Callable] = None,
        on_level: Optional[Callable[[float], None]] = None,
        on_first_audio: Optional[Callable[[], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self._device = device
        self._on_pcm_chunk = on_pcm_chunk
        self._on_level = on_level
        self._on_first_audio = on_first_audio
        self._cancel = cancel_event or threading.Event()

        self._lock = threading.Lock()
        self._buf = bytearray()
        self._eof = False
        self._started = False
        self._first_audio_fired = False
        self._tail_blocks_left = 3   # 60 ms post-drain ensures final audible sample exits DAC
        self._drained = threading.Event()
        self._stream: Optional[sd.OutputStream] = None

        self._dispatch_q: _queue.SimpleQueue = _queue.SimpleQueue()
        self._dispatch_thread = threading.Thread(
            target=self._dispatch_loop,
            name="UltronLipSyncDispatch",
            daemon=True,
        )
        self._dispatch_thread.start()

        self.dac_delay_ms: float = 0.0
        self.total_samples_played: int = 0
        self.total_blocks: int = 0

    def _dispatch_loop(self) -> None:
        while True:
            item = self._dispatch_q.get()
            if item is None:
                break
            pcm, sr, audible_at = item
            if self._cancel.is_set() and pcm is not None:
                continue
            _invoke_pcm_callback(self._on_pcm_chunk, pcm, sr, audible_at)
            # Only push immediate level when no DAC-timestamped viseme consumer is attached;
            # when on_pcm_chunk is active, HudCanvas._step() derives _live_amp directly from
            # the DAC-timestamped viseme schedule at exact audible_at (preventing 60 ms early mouth open).
            if self._on_level is not None and (self._on_pcm_chunk is None or pcm is None or pcm.size == 0):
                try:
                    if pcm is None or pcm.size == 0:
                        self._on_level(0.0)
                    else:
                        f = pcm.astype(np.float32) / 32768.0
                        rms = float(np.sqrt(np.mean(f * f)))
                        self._on_level(min(1.0, max(0.0, rms * 4.5)))
                except Exception:
                    pass

    def _audio_cb(self, outdata, frames, time_info, status) -> None:
        need_bytes = frames * 2
        try:
            dac_delay = float(time_info.outputBufferDacTime - time_info.currentTime)
            if not (0.0 <= dac_delay <= 0.40):
                dac_delay = self.TARGET_LATENCY_S
        except Exception:
            dac_delay = self.TARGET_LATENCY_S

        audible_at = time.time() + dac_delay
        self.dac_delay_ms = dac_delay * 1000.0

        if self._cancel.is_set():
            outdata.fill(0)
            self._drained.set()
            return

        chunk_b = b""
        done_now = False
        with self._lock:
            avail = len(self._buf)
            if avail >= need_bytes:
                chunk_b = bytes(self._buf[:need_bytes])
                del self._buf[:need_bytes]
            elif avail > 0 and self._eof:
                chunk_b = bytes(self._buf) + b"\x00" * (need_bytes - avail)
                self._buf.clear()
            elif avail == 0 and self._eof:
                if self._tail_blocks_left > 0:
                    self._tail_blocks_left -= 1
                else:
                    done_now = True

        if chunk_b:
            pcm = np.frombuffer(chunk_b, dtype=np.int16)
            outdata[:, 0] = pcm
            self.total_samples_played += pcm.size
            self.total_blocks += 1
            self._dispatch_q.put((pcm.copy(), self.SAMPLE_RATE, audible_at))
        else:
            outdata.fill(0)
            if done_now:
                self._dispatch_q.put((None, self.SAMPLE_RATE, audible_at))
                self._drained.set()
            else:
                self._dispatch_q.put((np.zeros(frames, dtype=np.int16), self.SAMPLE_RATE, audible_at))

    def _open_stream(self) -> None:
        if self._started or self._cancel.is_set():
            return
        self._started = True

        def _create(dev):
            st = sd.OutputStream(
                samplerate=self.SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=self.BLOCK_SAMPLES,
                latency=self.TARGET_LATENCY_S,
                device=dev,
                callback=self._audio_cb,
            )
            st.start()
            return st

        try:
            self._stream = _create(self._device)
        except Exception as first_err:
            if self._device is None:
                raise ElevenLabsError(
                    f"Audio playback device error: {first_err}",
                    code="playback_device_error",
                    retryable=False,
                ) from first_err
            try:
                self._stream = _create(None)
            except Exception as second_err:
                raise ElevenLabsError(
                    f"Audio playback device error: {second_err}",
                    code="playback_device_error",
                    retryable=False,
                ) from second_err

    def push(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes or self._cancel.is_set():
            return
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable <= 0:
            return
        data = pcm_bytes[:usable]

        if not self._first_audio_fired:
            self._first_audio_fired = True
            if self._on_first_audio is not None:
                try:
                    self._on_first_audio()
                except Exception:
                    pass

        should_start = False
        with self._lock:
            self._buf.extend(data)
            if not self._started and len(self._buf) >= self.START_JITTER_BYTES:
                should_start = True

        if should_start:
            self._open_stream()

    def finish_and_wait(self) -> bool:
        with self._lock:
            self._eof = True
            has_audio = len(self._buf) > 0
            already_started = self._started

        if not already_started and has_audio and not self._cancel.is_set():
            self._open_stream()

        if self._started:
            while not self._drained.is_set() and not self._cancel.is_set():
                self._drained.wait(timeout=0.02)

        return not self._cancel.is_set()

    def abort(self) -> None:
        with self._lock:
            self._buf.clear()
            self._eof = True
        self._drained.set()
        st = self._stream
        if st is not None:
            try:
                st.abort()
            except Exception:
                pass

    def close(self) -> None:
        st = self._stream
        self._stream = None
        if st is not None:
            try:
                if self._cancel.is_set():
                    st.abort()
                else:
                    st.stop()
            except Exception:
                pass
            try:
                st.close()
            except Exception:
                pass
        self._dispatch_q.put(None)
        try:
            self._dispatch_thread.join(timeout=0.4)
        except Exception:
            pass
        if self._on_level is not None:
            try:
                self._on_level(0.0)
            except Exception:
                pass


class ElevenLabsTTSEngine:
    """Official ElevenLabs streaming TTS engine with real-time 24 kHz DAC-synced lip-sync."""

    API_BASE = "https://api.elevenlabs.io/v1"
    PCM_SAMPLE_RATE = 24000
    _NET_CHUNK_BYTES = 1920   # 40 ms network reads for responsive streaming

    def __init__(
        self,
        api_key: Optional[str] = None,
        voice_id: Optional[str] = None,
        model_id: Optional[str] = None,
        voice_settings: Optional[dict] = None,
        output_format: Optional[str] = None,
    ):
        self._explicit_api_key = (api_key or "").strip()
        self._explicit_voice_id = (voice_id or "").strip()
        self._explicit_model_id = (model_id or "").strip()
        self._explicit_voice_settings = dict(voice_settings) if isinstance(voice_settings, dict) else None
        self._preferred_format = (output_format or "pcm_24000").strip()
        self._cancel_event = threading.Event()
        self._state_lock = threading.Lock()
        self._active_resp = None
        self._active_player: Optional[_RealtimePCMPlayer] = None
        self._http = None
        self.last_metrics: dict = {}

    @property
    def api_key(self) -> str:
        if self._explicit_api_key:
            return self._explicit_api_key
        from memory.config_manager import get_elevenlabs_api_key
        return get_elevenlabs_api_key()

    @property
    def voice_id(self) -> str:
        if self._explicit_voice_id:
            return self._explicit_voice_id
        from memory.config_manager import get_elevenlabs_voice_id
        return get_elevenlabs_voice_id()

    @property
    def model_id(self) -> str:
        if self._explicit_model_id:
            return self._explicit_model_id
        from memory.config_manager import get_elevenlabs_model_id
        return get_elevenlabs_model_id()

    @property
    def voice_settings(self) -> dict:
        if self._explicit_voice_settings is not None:
            return dict(self._explicit_voice_settings)
        from memory.config_manager import get_elevenlabs_voice_settings
        return get_elevenlabs_voice_settings()

    def _get_session(self):
        with self._state_lock:
            if self._http is None:
                import requests
                from requests.adapters import HTTPAdapter
                sess = requests.Session()
                adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4)
                sess.mount("https://", adapter)
                self._http = sess
            return self._http

    def _require_api_key(self) -> str:
        key = self.api_key
        if not key:
            raise ElevenLabsError(
                "ElevenLabs API key is not configured. Set the ELEVENLABS_API_KEY environment variable.",
                code="missing_api_key",
                retryable=False,
            )
        return key

    def cancel(self) -> None:
        """Immediately abort active ElevenLabs HTTP streaming and hardware audio playback."""
        self._cancel_event.set()
        with self._state_lock:
            resp = self._active_resp
            player = self._active_player
        if player is not None:
            try:
                player.abort()
            except Exception:
                pass
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        try:
            sd.stop()
        except Exception:
            pass

    def _classify_http_error(self, resp, key: str) -> ElevenLabsError:
        status = int(getattr(resp, "status_code", 0) or 0)
        detail_status = ""
        detail_msg = ""
        try:
            body = resp.json()
            detail = body.get("detail", body) if isinstance(body, dict) else body
            if isinstance(detail, dict):
                detail_status = str(detail.get("status", "") or "").lower()
                detail_msg = str(detail.get("message", "") or "")
            elif isinstance(detail, str):
                detail_msg = detail
        except Exception:
            try:
                detail_msg = (resp.text or "")[:240]
            except Exception:
                detail_msg = ""

        detail_msg = _sanitize_secret(detail_msg, key).strip()
        low = f"{detail_status} {detail_msg}".lower()
        retry_after = 0.0
        try:
            ra = resp.headers.get("Retry-After")
            if ra:
                retry_after = max(0.0, min(10.0, float(ra)))
        except Exception:
            pass

        if status == 401 or "invalid_api_key" in low or "unauthorized" in low:
            return ElevenLabsError(
                f"ElevenLabs authentication failed (HTTP 401): {detail_msg or 'check ELEVENLABS_API_KEY'}.",
                status_code=401,
                code="auth_failed",
                retryable=False,
            )
        if status in (400, 403) and any(
            tok in low for tok in ("output_format", "pcm_", "subscription", "tier", "plan", "not allowed")
        ):
            return ElevenLabsError(
                f"ElevenLabs format restricted on current plan (HTTP {status}): {detail_msg}",
                status_code=status,
                code="output_format_not_allowed",
                retryable=False,
            )
        if status == 404 or "voice_not_found" in low:
            return ElevenLabsError(
                f"ElevenLabs Voice ID '{self.voice_id}' was not found (HTTP 404): {detail_msg}",
                status_code=404,
                code="voice_not_found",
                retryable=False,
            )
        if "quota_exceeded" in low or "exceeds your quota" in low or "insufficient" in low:
            return ElevenLabsError(
                f"ElevenLabs character quota exceeded (HTTP {status}): {detail_msg}",
                status_code=status,
                code="quota_exceeded",
                retryable=False,
            )
        if status == 429 or "rate_limit" in low or "too_many_concurrent" in low:
            return ElevenLabsError(
                f"ElevenLabs rate limit reached (HTTP 429): {detail_msg or 'too many requests'}.",
                status_code=429,
                code="rate_limited",
                retryable=True,
                retry_after=retry_after or 1.0,
            )
        if status >= 500:
            return ElevenLabsError(
                f"ElevenLabs server error (HTTP {status}): {detail_msg or 'temporary upstream failure'}.",
                status_code=status,
                code="server_error",
                retryable=True,
                retry_after=retry_after or 0.6,
            )
        return ElevenLabsError(
            f"ElevenLabs API error (HTTP {status}): {detail_msg or 'request failed'}.",
            status_code=status,
            code=detail_status or f"http_{status}",
            retryable=False,
        )

    def verify_voice(self, timeout: float = 10.0) -> dict:
        """Verify that the configured Voice ID exists and is accessible with ELEVENLABS_API_KEY."""
        import requests
        key = self._require_api_key()
        vid = self.voice_id
        try:
            resp = self._get_session().get(
                f"{self.API_BASE}/voices/{vid}",
                headers={"xi-api-key": key, "Accept": "application/json"},
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise ElevenLabsError(
                f"ElevenLabs network error while verifying voice '{vid}': {_sanitize_secret(str(exc), key)}",
                code="network_error",
                retryable=True,
            ) from exc
        if resp.status_code != 200:
            raise self._classify_http_error(resp, key)
        data = resp.json()
        return {
            "voice_id": data.get("voice_id", vid),
            "name": data.get("name", ""),
            "category": data.get("category", ""),
            "labels": data.get("labels", {}) or {},
            "settings": data.get("settings", {}) or {},
        }

    def _build_payload(
        self,
        text: str,
        previous_text: str = "",
        next_text: str = "",
    ) -> dict:
        payload = {
            "text": text,
            "model_id": self.model_id,
            "voice_settings": self.voice_settings,
        }
        if previous_text:
            payload["previous_text"] = previous_text[-200:]
        if next_text:
            payload["next_text"] = next_text[:200]
        return payload

    def _stream_chunk_pcm(
        self,
        chunk_text: str,
        previous_text: str,
        next_text: str,
        player: _RealtimePCMPlayer,
        t0: float,
        ttfb_holder: list[float],
    ) -> bool:
        import requests
        key = self._require_api_key()
        vid = self.voice_id
        url = f"{self.API_BASE}/text-to-speech/{vid}/stream"
        headers = {
            "xi-api-key": key,
            "Content-Type": "application/json",
            "Accept": "application/octet-stream",
        }
        params = {"output_format": "pcm_24000", "optimize_streaming_latency": 2}
        payload = self._build_payload(chunk_text, previous_text=previous_text, next_text=next_text)

        try:
            resp = self._get_session().post(
                url,
                params=params,
                json=payload,
                headers=headers,
                stream=True,
                timeout=(8, 30),
            )
        except requests.Timeout as exc:
            raise ElevenLabsError(
                "ElevenLabs request timed out — check internet connection.",
                code="timeout",
                retryable=True,
            ) from exc
        except requests.RequestException as exc:
            raise ElevenLabsError(
                f"ElevenLabs network error: {_sanitize_secret(str(exc), key)}",
                code="network_error",
                retryable=True,
            ) from exc

        with self._state_lock:
            self._active_resp = resp

        got_audio = False
        odd_rem = b""
        try:
            if resp.status_code != 200:
                raise self._classify_http_error(resp, key)

            try:
                for raw in resp.iter_content(chunk_size=self._NET_CHUNK_BYTES):
                    if self._cancel_event.is_set():
                        return False
                    if not raw:
                        continue
                    if ttfb_holder[0] < 0.0:
                        ttfb_holder[0] = (time.perf_counter() - t0) * 1000.0
                    buf = odd_rem + raw
                    usable = len(buf) - (len(buf) % 2)
                    odd_rem = buf[usable:]
                    if usable > 0:
                        got_audio = True
                        player.push(buf[:usable])
            except ElevenLabsError:
                raise
            except Exception as stream_err:
                if self._cancel_event.is_set():
                    return False
                raise ElevenLabsError(
                    f"ElevenLabs stream interrupted: {_sanitize_secret(str(stream_err), key)}",
                    code="stream_error",
                    retryable=True,
                ) from stream_err
        finally:
            try:
                resp.close()
            except Exception:
                pass
            with self._state_lock:
                if self._active_resp is resp:
                    self._active_resp = None

        if not got_audio and not self._cancel_event.is_set():
            raise ElevenLabsError(
                f"ElevenLabs returned an empty audio stream for Voice ID '{vid}'.",
                code="empty_audio",
                retryable=True,
            )
        return not self._cancel_event.is_set()

    def _stream_chunk_mp3(
        self,
        chunk_text: str,
        previous_text: str,
        next_text: str,
        player: _RealtimePCMPlayer,
        t0: float,
        ttfb_holder: list[float],
    ) -> bool:
        import miniaudio
        import requests

        key = self._require_api_key()
        vid = self.voice_id
        url = f"{self.API_BASE}/text-to-speech/{vid}/stream"
        headers = {
            "xi-api-key": key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        params = {"output_format": "mp3_44100_128", "optimize_streaming_latency": 2}
        payload = self._build_payload(chunk_text, previous_text=previous_text, next_text=next_text)

        try:
            resp = self._get_session().post(
                url,
                params=params,
                json=payload,
                headers=headers,
                stream=True,
                timeout=(8, 30),
            )
        except requests.Timeout as exc:
            raise ElevenLabsError(
                "ElevenLabs request timed out — check internet connection.",
                code="timeout",
                retryable=True,
            ) from exc
        except requests.RequestException as exc:
            raise ElevenLabsError(
                f"ElevenLabs network error: {_sanitize_secret(str(exc), key)}",
                code="network_error",
                retryable=True,
            ) from exc

        with self._state_lock:
            self._active_resp = resp

        mp3_buf = bytearray()
        try:
            if resp.status_code != 200:
                raise self._classify_http_error(resp, key)
            try:
                for part in resp.iter_content(chunk_size=16384):
                    if self._cancel_event.is_set():
                        return False
                    if part:
                        if ttfb_holder[0] < 0.0:
                            ttfb_holder[0] = (time.perf_counter() - t0) * 1000.0
                        mp3_buf.extend(part)
            except Exception as stream_err:
                if self._cancel_event.is_set():
                    return False
                raise ElevenLabsError(
                    f"ElevenLabs MP3 stream interrupted: {_sanitize_secret(str(stream_err), key)}",
                    code="stream_error",
                    retryable=True,
                ) from stream_err
        finally:
            try:
                resp.close()
            except Exception:
                pass
            with self._state_lock:
                if self._active_resp is resp:
                    self._active_resp = None

        if self._cancel_event.is_set():
            return False
        if not mp3_buf:
            raise ElevenLabsError(
                f"ElevenLabs returned empty MP3 audio for Voice ID '{vid}'.",
                code="empty_audio",
                retryable=True,
            )

        try:
            decoded = miniaudio.decode(
                bytes(mp3_buf),
                output_format=miniaudio.SampleFormat.SIGNED16,
                nchannels=1,
                sample_rate=self.PCM_SAMPLE_RATE,
            )
            pcm_bytes = np.asarray(decoded.samples, dtype=np.int16).tobytes()
        except Exception as dec_err:
            raise ElevenLabsError(
                f"Failed to decode ElevenLabs MP3 audio: {dec_err}",
                code="decode_error",
                retryable=False,
            ) from dec_err

        player.push(pcm_bytes)
        return not self._cancel_event.is_set()

    def synthesize_mp3(self, text: str) -> bytes:
        """Synthesize MP3 bytes using the exact configured ElevenLabs Voice ID (for remote dashboard)."""
        import requests
        clean = _clean_tts_text(text)
        if not clean:
            return b""
        key = self._require_api_key()
        vid = self.voice_id
        url = f"{self.API_BASE}/text-to-speech/{vid}/stream"
        headers = {
            "xi-api-key": key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        try:
            resp = self._get_session().post(
                url,
                params={"output_format": "mp3_44100_128"},
                json=self._build_payload(clean[:1200]),
                headers=headers,
                timeout=(8, 30),
            )
        except requests.RequestException as exc:
            raise ElevenLabsError(
                f"ElevenLabs network error: {_sanitize_secret(str(exc), key)}",
                code="network_error",
                retryable=True,
            ) from exc
        if resp.status_code != 200:
            raise self._classify_http_error(resp, key)
        return resp.content

    def speak(
        self,
        text: str,
        on_level: Optional[Callable[[float], None]] = None,
        on_pcm_chunk: Optional[Callable] = None,
        on_first_audio: Optional[Callable[[], None]] = None,
        apply_warp: Optional[bool] = None,
        warp_intensity: Optional[float] = None,
    ) -> bool:
        """Stream and play speech using the exact ElevenLabs Voice ID with real-time DAC lip-sync.

        Preserves exact ElevenLabs voice settings and audio samples verbatim (no DSP/speed changes).
        """
        _ = (apply_warp, warp_intensity)
        self._cancel_event.clear()
        clean = _clean_tts_text(text)
        if not clean:
            return True

        self._require_api_key()

        t0 = time.perf_counter()
        ttfb_holder = [-1.0]
        chunks = _split_speech_chunks(clean, max_chars=260)
        device = _resolve_tts_output_device()
        player = _RealtimePCMPlayer(
            device=device,
            on_pcm_chunk=on_pcm_chunk,
            on_level=on_level,
            on_first_audio=on_first_audio,
            cancel_event=self._cancel_event,
        )
        with self._state_lock:
            self._active_player = player

        completed = True
        try:
            for idx, chunk in enumerate(chunks):
                if self._cancel_event.is_set():
                    completed = False
                    break
                prev_txt = chunks[idx - 1] if idx > 0 else ""
                next_txt = chunks[idx + 1] if idx + 1 < len(chunks) else ""

                if self._preferred_format.startswith("pcm_"):
                    try:
                        ok = self._stream_chunk_pcm(chunk, prev_txt, next_txt, player, t0, ttfb_holder)
                    except ElevenLabsError as err:
                        if err.code == "output_format_not_allowed":
                            print(
                                f"[TTS] ElevenLabs plan prefers MP3 over pcm_24000 — "
                                f"switching stream format to mp3_44100_128 for Voice ID '{self.voice_id}'."
                            )
                            self._preferred_format = "mp3_44100_128"
                            ok = self._stream_chunk_mp3(chunk, prev_txt, next_txt, player, t0, ttfb_holder)
                        else:
                            raise
                else:
                    ok = self._stream_chunk_mp3(chunk, prev_txt, next_txt, player, t0, ttfb_holder)

                if not ok:
                    completed = False
                    break

            if completed and not self._cancel_event.is_set():
                completed = player.finish_and_wait()
        finally:
            player.close()
            with self._state_lock:
                if self._active_player is player:
                    self._active_player = None

        self.last_metrics = {
            "voice_id": self.voice_id,
            "model_id": self.model_id,
            "ttfb_ms": round(ttfb_holder[0], 1) if ttfb_holder[0] >= 0 else -1.0,
            "dac_delay_ms": round(player.dac_delay_ms, 1),
            "audio_s": round(player.total_samples_played / float(self.PCM_SAMPLE_RATE), 3),
            "blocks": player.total_blocks,
            "wall_s": round(time.perf_counter() - t0, 3),
        }
        return completed


class GeminiTTSError(RuntimeError):
    """Classified Gemini Custom Voice TTS API or playback failure (never exposes API keys)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        code: str = "gemini_tts_error",
        retryable: bool = False,
        retry_after: float = 0.0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


def _extract_pcm24_from_audio_payload(raw: bytes) -> bytes:
    """Convert Gemini TTS audio payload (raw 24 kHz int16 PCM or WAV container) to raw 24 kHz int16 PCM."""
    if not raw:
        return b""
    if raw[:4] == b"RIFF":
        import io
        import wave
        with wave.open(io.BytesIO(raw), "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            frames = wf.readframes(wf.getnframes())
        if ch == 1 and sw == 2 and sr == 24000:
            return frames
        arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1)
        if sr != 24000 and arr.size > 1:
            new_len = max(1, int(round(arr.size * 24000.0 / float(sr))))
            arr = np.interp(
                np.linspace(0.0, arr.size - 1, new_len),
                np.arange(arr.size, dtype=np.float32),
                arr,
            )
        return np.clip(arr, -32768.0, 32767.0).astype(np.int16).tobytes()
    usable = len(raw) - (len(raw) % 2)
    return raw[:usable]


class GeminiCustomTTSEngine:
    """Official Gemini Voice Design TTS engine (Design 2: voice_mznpkpibx47j) with 24 kHz DAC-synced lip-sync.

    Uses models/gemini-3.8-flash-tts as primary and transparently falls back ONLY to
    models/gemini-3.8-flash-lite-tts with the EXACT SAME voice_id on 429/503 — never switching
    to another voice or robotic local TTS!
    """

    PCM_SAMPLE_RATE = 24000

    def __init__(
        self,
        api_key: Optional[str] = None,
        voice_id: Optional[str] = None,
        model_id: Optional[str] = None,
        fallback_model_id: Optional[str] = None,
    ) -> None:
        self._explicit_api_key = (api_key or "").strip()
        self._explicit_voice_id = (voice_id or "").strip()
        self._explicit_model_id = (model_id or "").strip()
        self._explicit_fallback_model_id = (fallback_model_id or "").strip()
        self._cancel_event = threading.Event()
        self._state_lock = threading.Lock()
        self._active_player: Optional[_RealtimePCMPlayer] = None
        self._client = None
        self._client_key = ""
        self.last_metrics: dict = {}

    @property
    def api_key(self) -> str:
        if self._explicit_api_key:
            return self._explicit_api_key
        from memory.config_manager import get_gemini_key
        return (get_gemini_key() or "").strip()

    @property
    def voice_id(self) -> str:
        if self._explicit_voice_id:
            return self._explicit_voice_id
        from memory.config_manager import get_gemini_tts_voice_id
        return get_gemini_tts_voice_id()

    @property
    def model_id(self) -> str:
        if self._explicit_model_id:
            return self._explicit_model_id
        from memory.config_manager import get_gemini_tts_model_id
        return get_gemini_tts_model_id()

    @property
    def fallback_model_id(self) -> str:
        if self._explicit_fallback_model_id:
            return self._explicit_fallback_model_id
        from memory.config_manager import get_gemini_tts_fallback_model_id
        return get_gemini_tts_fallback_model_id()

    def _require_api_key(self) -> str:
        key = self.api_key
        if not key:
            raise GeminiTTSError(
                "Gemini API key is not configured in ULTRON.",
                code="missing_api_key",
                retryable=False,
            )
        return key

    def _get_client(self):
        key = self._require_api_key()
        with self._state_lock:
            if self._client is None or self._client_key != key:
                from google import genai
                self._client = genai.Client(api_key=key, http_options={"api_version": "v1beta"})
                self._client_key = key
            return self._client

    def cancel(self) -> None:
        """Immediately abort active Gemini TTS hardware audio playback (<20 ms)."""
        self._cancel_event.set()
        with self._state_lock:
            player = self._active_player
        if player is not None:
            try:
                player.abort()
            except Exception:
                pass
        try:
            sd.stop()
        except Exception:
            pass

    def _classify_error(self, exc: Exception, key: str, model_used: str) -> GeminiTTSError:
        msg = _sanitize_secret(str(exc), key).strip()
        low = msg.lower()
        if "401" in low or "api_key_invalid" in low or "unauthenticated" in low:
            return GeminiTTSError(
                f"Gemini authentication failed (HTTP 401): {msg[:200]}",
                status_code=401,
                code="auth_failed",
                retryable=False,
            )
        if "404" in low or "not_found" in low or "voice was not found" in low:
            return GeminiTTSError(
                f"Gemini Voice ID '{self.voice_id}' was not found on this project (HTTP 404).",
                status_code=404,
                code="voice_not_found",
                retryable=False,
            )
        if "403" in low or "permission_denied" in low:
            return GeminiTTSError(
                f"Gemini Voice Design permission denied (HTTP 403): {msg[:220]}",
                status_code=403,
                code="permission_denied",
                retryable=False,
            )
        if "429" in low or "resource_exhausted" in low or "quota" in low:
            is_daily = ("perday" in low) or ("requests per day" in low) or ("day limit" in low)
            return GeminiTTSError(
                f"Gemini TTS daily quota reached on {model_used} (Voice '{self.voice_id}' — resets daily)."
                if is_daily
                else f"Gemini TTS rate limit reached on {model_used} (HTTP 429).",
                status_code=429,
                code="quota_exceeded" if is_daily else "rate_limited",
                retryable=not is_daily,
                retry_after=0.0 if is_daily else 1.5,
            )
        if "503" in low or "unavailable" in low or "500" in low or "internal" in low:
            return GeminiTTSError(
                f"Gemini TTS temporarily unavailable on {model_used} (high demand).",
                status_code=503,
                code="server_error",
                retryable=True,
                retry_after=1.0,
            )
        return GeminiTTSError(
            f"Gemini TTS error on {model_used}: {msg[:220]}",
            code="gemini_tts_error",
            retryable=False,
        )

    def verify_voice(self, timeout: float = 10.0) -> dict:
        """Verify that Voice ID (voice_mznpkpibx47j) exists on the configured Gemini project (0 synthesis quota)."""
        import requests
        key = self._require_api_key()
        vid = self.voice_id
        try:
            resp = requests.get(
                f"https://generativelanguage.googleapis.com/v1beta/voices/{vid}",
                headers={"x-goog-api-key": key, "Accept": "application/json"},
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise GeminiTTSError(
                f"Network error verifying Gemini voice '{vid}': {_sanitize_secret(str(exc), key)}",
                code="network_error",
                retryable=True,
            ) from exc
        if resp.status_code != 200:
            raise self._classify_error(RuntimeError(f"HTTP {resp.status_code}: {resp.text[:240]}"), key, "voices")
        data = resp.json()
        return {
            "voice_id": data.get("id", vid),
            "display_name": data.get("display_name", ""),
            "model": data.get("model", ""),
            "type": data.get("type", ""),
            "language_code": data.get("language_code", ""),
            "expire_time": data.get("expire_time", ""),
        }

    def synthesize_pcm24(self, text: str) -> tuple[bytes, str, float]:
        """Synthesize 24 kHz signed 16-bit mono PCM using the exact configured Gemini Voice ID.

        Tries primary model (gemini-3.8-flash-tts) first; on 429/503 transparently tries
        the same-voice fallback model (gemini-3.8-flash-lite-tts). Never changes voice identity.
        """
        from google.genai import types
        key = self._require_api_key()
        client = self._get_client()
        vid = self.voice_id

        models_to_try = [self.model_id]
        fb = self.fallback_model_id
        if fb and fb != self.model_id:
            models_to_try.append(fb)

        last_err: Optional[GeminiTTSError] = None
        for mid in models_to_try:
            if self._cancel_event.is_set():
                return b"", mid, 0.0
            t0 = time.perf_counter()
            try:
                resp = client.models.generate_content(
                    model=mid,
                    contents=text,
                    config=types.GenerateContentConfig(
                        response_modalities=["AUDIO"],
                        speech_config=types.SpeechConfig(
                            voice_config=types.VoiceConfig(voice=vid)
                        ),
                    ),
                )
                dt_ms = (time.perf_counter() - t0) * 1000.0
                raw = b""
                for cand in getattr(resp, "candidates", []) or []:
                    for part in getattr(getattr(cand, "content", None), "parts", []) or []:
                        idata = getattr(part, "inline_data", None)
                        if idata and getattr(idata, "data", None):
                            raw = idata.data
                pcm = _extract_pcm24_from_audio_payload(raw)
                if not pcm:
                    raise GeminiTTSError(
                        f"Gemini TTS returned empty audio for Voice ID '{vid}' on {mid}.",
                        code="empty_audio",
                        retryable=True,
                    )
                return pcm, mid, dt_ms
            except GeminiTTSError as ge:
                last_err = ge
                if ge.code in ("auth_failed", "voice_not_found", "permission_denied"):
                    raise
                continue
            except Exception as exc:
                ge = self._classify_error(exc, key, mid)
                last_err = ge
                if ge.code in ("auth_failed", "voice_not_found", "permission_denied"):
                    raise ge from exc
                continue

        if last_err is not None:
            raise last_err
        raise GeminiTTSError(f"Gemini TTS synthesis failed for Voice ID '{vid}'.", code="gemini_tts_error")

    def synthesize_wav(self, text: str) -> bytes:
        """Synthesize a 24 kHz mono WAV buffer using the exact configured Gemini Voice ID (for dashboard)."""
        import io
        import wave
        clean = _clean_tts_text(text)
        if not clean:
            return b""
        pcm, _, _ = self.synthesize_pcm24(clean[:900])
        if not pcm:
            return b""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.PCM_SAMPLE_RATE)
            wf.writeframes(pcm)
        return buf.getvalue()

    def _play_pcm_bytes(
        self,
        pcm_bytes: bytes,
        *,
        on_level: Optional[Callable[[float], None]] = None,
        on_pcm_chunk: Optional[Callable] = None,
        on_first_audio: Optional[Callable[[], None]] = None,
        t0: Optional[float] = None,
        ttfb_ms: float = 0.0,
        model_used: str = "",
    ) -> bool:
        """Play 24 kHz signed 16-bit mono PCM through the exact hardware DAC-synced _RealtimePCMPlayer."""
        if not pcm_bytes:
            return True
        start_t = t0 if t0 is not None else time.perf_counter()
        device = _resolve_tts_output_device()
        player = _RealtimePCMPlayer(
            device=device,
            on_pcm_chunk=on_pcm_chunk,
            on_level=on_level,
            on_first_audio=on_first_audio,
            cancel_event=self._cancel_event,
        )
        with self._state_lock:
            self._active_player = player

        completed = True
        try:
            step = 1920  # 40 ms blocks for smooth scheduling and instant cancellation
            for offset in range(0, len(pcm_bytes), step):
                if self._cancel_event.is_set():
                    completed = False
                    break
                player.push(pcm_bytes[offset : offset + step])
            if completed and not self._cancel_event.is_set():
                completed = player.finish_and_wait()
        finally:
            player.close()
            with self._state_lock:
                if self._active_player is player:
                    self._active_player = None

        self.last_metrics = {
            "voice_id": self.voice_id,
            "model_id": model_used or self.model_id,
            "ttfb_ms": round(ttfb_ms, 1),
            "dac_delay_ms": round(player.dac_delay_ms, 1),
            "audio_s": round(player.total_samples_played / float(self.PCM_SAMPLE_RATE), 3),
            "blocks": player.total_blocks,
            "wall_s": round(time.perf_counter() - start_t, 3),
        }
        return completed

    def speak(
        self,
        text: str,
        on_level: Optional[Callable[[float], None]] = None,
        on_pcm_chunk: Optional[Callable] = None,
        on_first_audio: Optional[Callable[[], None]] = None,
        apply_warp: Optional[bool] = None,
        warp_intensity: Optional[float] = None,
    ) -> bool:
        """Synthesize and play speech using Gemini Voice Design 2 with exact 24 kHz DAC lip-sync."""
        _ = (apply_warp, warp_intensity)
        self._cancel_event.clear()
        clean = _clean_tts_text(text)
        if not clean:
            return True

        self._require_api_key()
        t0 = time.perf_counter()
        # Use larger request chunks (900 chars) so normal replies consume 1 single Gemini TTS request
        chunks = _split_speech_chunks(clean, max_chars=900)

        device = _resolve_tts_output_device()
        player = _RealtimePCMPlayer(
            device=device,
            on_pcm_chunk=on_pcm_chunk,
            on_level=on_level,
            on_first_audio=on_first_audio,
            cancel_event=self._cancel_event,
        )
        with self._state_lock:
            self._active_player = player

        completed = True
        first_ttfb = -1.0
        last_model = self.model_id
        try:
            for chunk in chunks:
                if self._cancel_event.is_set():
                    completed = False
                    break
                pcm, model_used, dt_ms = self.synthesize_pcm24(chunk)
                last_model = model_used
                if first_ttfb < 0.0:
                    first_ttfb = dt_ms
                if self._cancel_event.is_set():
                    completed = False
                    break
                step = 1920
                for offset in range(0, len(pcm), step):
                    if self._cancel_event.is_set():
                        completed = False
                        break
                    player.push(pcm[offset : offset + step])
                if not completed:
                    break

            if completed and not self._cancel_event.is_set():
                completed = player.finish_and_wait()
        finally:
            player.close()
            with self._state_lock:
                if self._active_player is player:
                    self._active_player = None

        self.last_metrics = {
            "voice_id": self.voice_id,
            "model_id": last_model,
            "ttfb_ms": round(first_ttfb, 1) if first_ttfb >= 0 else -1.0,
            "dac_delay_ms": round(player.dac_delay_ms, 1),
            "audio_s": round(player.total_samples_played / float(self.PCM_SAMPLE_RATE), 3),
            "blocks": player.total_blocks,
            "wall_s": round(time.perf_counter() - t0, 3),
        }
        return completed


# ---------------------------------------------------------------------------
# Thread-safe player wrapper
# ---------------------------------------------------------------------------

class TTSPlayer:
    """
    Wraps any *Engine. Exposes a blocking speak() method
    meant to be called from a dedicated background thread.
    """

    def __init__(self, engine):
        self._engine  = engine
        self._playing = False
        self._lock    = threading.Lock()

    @property
    def is_playing(self) -> bool:
        return self._playing

    def speak(
        self,
        text:     str,
        on_start: Optional[Callable] = None,
        on_done:  Optional[Callable] = None,
        on_level: Optional[Callable] = None,
    ) -> None:
        """Synthesise and play text. BLOCKING – call from a dedicated thread."""
        try:
            with self._lock:
                self._playing = True
            if on_start:
                on_start()
            if on_level is not None:
                try:
                    self._engine.speak(text, on_level=on_level)
                except TypeError:
                    self._engine.speak(text)
            else:
                self._engine.speak(text)
        except Exception as e:
            print(f"[TTS] Error: {e}")
        finally:
            with self._lock:
                self._playing = False
            if on_done:
                on_done()

    def stop(self) -> None:
        if hasattr(self._engine, "cancel"):
            try:
                self._engine.cancel()
            except Exception:
                pass
        sd.stop()
        with self._lock:
            self._playing = False


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def create_tts_player(config: Optional[dict] = None) -> TTSPlayer:
    from memory.config_manager import (
        load_api_keys,
        get_tts_backend,
        get_gemini_key,
        get_gemini_tts_voice_id,
        get_gemini_tts_model_id,
        get_gemini_tts_fallback_model_id,
        get_elevenlabs_api_key,
        get_elevenlabs_voice_id,
        get_elevenlabs_model_id,
        get_elevenlabs_voice_settings,
    )
    stored = load_api_keys()
    cfg = dict(stored)
    if config:
        cfg.update(config)

    engine_name = (cfg.get("tts_engine") or get_tts_backend() or "gemini_tts").lower()
    voice = cfg.get("tts_voice", None)
    rate  = cfg.get("tts_rate", None)
    pitch = cfg.get("tts_pitch", None)
    lang  = cfg.get("response_language", None)

    if engine_name == "gemini_tts":
        api_key  = (cfg.get("gemini_api_key") or get_gemini_key() or "").strip()
        voice_id = (cfg.get("gemini_tts_voice_id") or get_gemini_tts_voice_id()).strip()
        model_id = (cfg.get("gemini_tts_model_id") or get_gemini_tts_model_id()).strip()
        fb_id    = (cfg.get("gemini_tts_fallback_model_id") or get_gemini_tts_fallback_model_id()).strip()
        engine   = GeminiCustomTTSEngine(
            api_key=api_key or None,
            voice_id=voice_id,
            model_id=model_id,
            fallback_model_id=fb_id,
        )
    elif engine_name == "elevenlabs":
        api_key  = (cfg.get("elevenlabs_api_key") or get_elevenlabs_api_key()).strip()
        voice_id = (cfg.get("elevenlabs_voice_id") or get_elevenlabs_voice_id()).strip()
        model_id = (cfg.get("elevenlabs_model_id") or get_elevenlabs_model_id()).strip()
        engine   = ElevenLabsTTSEngine(
            api_key=api_key or None,
            voice_id=voice_id,
            model_id=model_id,
            voice_settings=get_elevenlabs_voice_settings(),
        )
    elif engine_name == "kokoro":
        v      = voice or "af_heart"
        speed  = float(cfg.get("tts_speed", 1.15))
        engine = KokoroTTSEngine(voice=v, speed=speed)
    elif engine_name in ("pyttsx3", "sapi5"):
        engine   = Pyttsx3TTSEngine(voice_id=voice, rate=190)
    else:   # edgetts
        engine = EdgeTTSEngine(voice=voice, rate=rate, pitch=pitch, language=lang)
    return TTSPlayer(engine)
