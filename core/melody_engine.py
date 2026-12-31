# ULTRON — Intelligent AI Desktop Assistant
# Author: Nithish (https://github.com/Nithish598/astra)
# Copyright (c) 2026 Nithish. Original ULTRON module.
"""
core/melody_engine.py — Non-Interrupting Singing Listening Mode, FFT-YIN Pitch Tracker,
Honest Lyric Confidence Gate, Copyright Guard & Repeat Performance Engine for ULTRON.

Additive & zero duplicate mic stream:
  - Reuses the single shared 16 kHz PCMRingBuffer & Silero VAD ONNX inside
    core.hybrid_voice_engine.get_hybrid_voice_engine().
  - During Singing Mode capture, ULTRON pauses forwarding mic PCM to Gemini Live so
    short musical breaths never trigger mid-song interruptions.
  - Generous musical-pause tolerance: pauses < 2.5 s enter PAUSE_GRACE and continue
    recording; >= 3.0 s continuous silence after singing completes the turn cleanly.
  - Bounded safety guards: 12.0 s no-singing timeout & 35.0 s max capture (~1.12 MB).
  - Pure NumPy FFT-accelerated YIN pitch tracking (80-1100 Hz) — CPU-only, zero GPU needed.
  - Honest lyric & capability reporting: NEVER invents missing lyrics, NEVER fabricates
    pitch/rhythm quality grades, and flags copyrighted lyrics cleanly.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
import re
import threading
import time
from typing import Any, Optional

import numpy as np
from scipy.signal import medfilt

from core.singing_engine import NoteEvent, check_song_copyright, get_singing_engine


class MelodyState(str, Enum):
    IDLE = "IDLE"
    ARMING_AFTER_ACK = "ARMING_AFTER_ACK"
    LISTENING = "LISTENING"
    LISTENING_FOR_SINGING = "LISTENING_FOR_SINGING"
    RECORDING = "RECORDING"
    CAPTURING_SINGING = "CAPTURING_SINGING"
    PAUSE_GRACE = "PAUSE_GRACE"
    SEGMENT_COMPLETE = "SEGMENT_COMPLETE"
    ANALYZING = "ANALYZING"
    MELODY_RECONSTRUCTION = "MELODY_RECONSTRUCTION"
    GENERATING_AUDIO = "GENERATING_AUDIO"
    RESPONDING = "RESPONDING"
    PLAYING = "PLAYING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    ERROR = "ERROR"


@dataclass
class DetectedNote:
    midi: Optional[int]  # None = rest
    freq_hz: float
    start_s: float
    duration_s: float
    confidence: float
    uncertain: bool = False
    phrase_break: bool = False


@dataclass
class MelodyAnalysis:
    ok: bool
    duration_s: float
    estimated_bpm: float
    voiced_ratio: float
    notes: list[DetectedNote] = field(default_factory=list)
    uncertain_notes: list[dict[str, Any]] = field(default_factory=list)
    phrase_count: int = 1
    avg_confidence: float = 0.0
    latency_ms: float = 0.0
    sung_lyrics: str = ""
    lyrics_source: str = ""
    lyrics_confidence: float = 0.0
    low_confidence_lyrics: bool = False
    copyright_flagged: bool = False
    copyright_note: str = ""
    warning: str = ""
    error: str = ""

    def to_note_events(self) -> list[NoteEvent]:
        beat_s = 60.0 / max(45.0, min(190.0, self.estimated_bpm))
        events: list[NoteEvent] = []
        for n in self.notes:
            beats = max(0.12, round(n.duration_s / beat_s, 3))
            events.append(
                NoteEvent(
                    midi=n.midi,
                    duration_beats=beats,
                    velocity=0.85 if not n.uncertain else 0.55,
                    confidence=n.confidence,
                )
            )
        return events


_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

_SINGING_LISTEN_PATTERNS = re.compile(
    r"\b(?:"
    r"listen\s+to\s+me\s+sing(?:ing)?|"
    r"i(?:'ll|\s+will)\s+sing\s+(?:first|now)|"
    r"repeat\s+my\s+(?:singing|song|melody)|"
    r"sing\s+along\s+with\s+me|"
    r"listen\s+until\s+i\s+finish|"
    r"tell\s+me\s+how\s+my\s+singing\s+sounds|"
    r"rate\s+my\s+singing|"
    r"after\s+i\s+sing|"
    r"naan\s+paaduren|naa\s+paaduren|ennoda\s+paatt[aeu]|paattu\s+paaduren|naan\s+paadi\s+mudich"
    r")\b",
    re.IGNORECASE,
)

_SINGING_FEEDBACK_PATTERNS = re.compile(
    r"\b(?:how\s+(?:did|does)\s+my\s+singing\s+sound|tell\s+me\s+how\s+my\s+singing|feedback\s+on\s+my\s+singing|rate\s+my\s+singing|eppadi\s+paadinen)\b",
    re.IGNORECASE,
)


def parse_singing_intent(text: str) -> Optional[dict[str, Any]]:
    """Deterministically recognize Singing Listening Mode requests (English, Tamil, Tanglish)."""
    raw = (text or "").strip()
    if not raw or len(raw) > 220:
        return None
    if not _SINGING_LISTEN_PATTERNS.search(raw) and not (
        ("பாடுறேன்" in raw or "பாடட்டுமா" in raw or "என் பாட்டு" in raw)
        and ("கேளு" in raw or "கேட்டு" in raw or "திரும்ப" in raw)
    ):
        return None
    feedback = bool(_SINGING_FEEDBACK_PATTERNS.search(raw))
    return {
        "action": "listen_start",
        "feedback_requested": feedback,
    }


def _midi_to_note_name(midi: int) -> str:
    m = int(round(midi))
    return f"{_NOTE_NAMES[m % 12]}{(m // 12) - 1}"


def _build_melody_contour(notes: list[DetectedNote], max_items: int = 48) -> tuple[str, str]:
    seq_names: list[str] = []
    contour: list[str] = []
    prev_midi: Optional[int] = None
    count = 0
    for n in notes:
        if count >= max_items:
            break
        if n.midi is None:
            if n.phrase_break and seq_names and seq_names[-1] != "|":
                seq_names.append("|")
                contour.append("|")
            continue
        nm = _midi_to_note_name(n.midi)
        seq_names.append(nm)
        if prev_midi is None:
            contour.append(nm)
        else:
            diff = int(n.midi) - int(prev_midi)
            if diff == 0:
                contour.append("=")
            elif diff > 0:
                contour.append(f"↑{diff}")
            else:
                contour.append(f"↓{abs(diff)}")
        prev_midi = int(n.midi)
        count += 1
    return " ".join(seq_names), " ".join(contour)


def _transcribe_sung_lyrics(
    pcm_int16: np.ndarray,
    *,
    sample_rate: int = 16000,
    language: str = "ta",
    min_confidence: float = 0.45,
) -> tuple[str, str, float, str]:
    """Best-effort local Whisper transcription with strict anti-hallucination confidence gate.

    Returns `(text, source, confidence, rejected_reason)`.
    Never invents missing words when confidence is low.
    """
    try:
        from core.hybrid_voice_engine import get_hybrid_voice_engine, is_hallucinated_transcript
        from memory.config_manager import get_whisper_model_preference
        hv = get_hybrid_voice_engine()
        pref = get_whisper_model_preference()
        wh = hv.whisper.transcribe_pcm16(
            pcm_int16,
            sample_rate=sample_rate,
            language=(language or "ta").strip().lower(),
            preferred_model=pref,
        )
        if not wh.ok:
            return "", "", 0.0, str(wh.rejected_reason or wh.error or "transcription_unavailable")
        txt = wh.text.strip()
        conf = float(getattr(wh, "confidence", 0.0) or 0.0)
        if not txt:
            return "", f"whisper:{wh.model_name}", conf, "empty_transcript"
        if is_hallucinated_transcript(txt):
            return "", f"whisper:{wh.model_name}", conf, "hallucination_loop_rejected"
        if conf < float(min_confidence):
            return "", f"whisper:{wh.model_name}", conf, f"low_confidence ({conf:.2f} < {min_confidence:.2f})"
        return txt, f"whisper:{wh.model_name}", conf, ""
    except Exception as exc:
        return "", "", 0.0, str(exc)


def _hz_to_midi(hz: float) -> float:
    return 69.0 + 12.0 * math.log2(max(1.0, hz) / 440.0)


def yin_pitch_track(
    pcm_f32: np.ndarray,
    *,
    sample_rate: int = 16000,
    fmin: float = 80.0,
    fmax: float = 1100.0,
    frame_len: int = 1024,
    hop_len: int = 256,
    threshold: float = 0.16,
    energy_gate_rms: float = 0.012,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """FFT-accelerated YIN pitch detector returning (freqs_hz, confidences, times_s)."""
    x = np.asarray(pcm_f32, dtype=np.float64).reshape(-1)
    if x.size < frame_len:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)

    tau_min = max(2, int(sample_rate / float(fmax)))
    tau_max = min(frame_len - 2, int(sample_rate / float(fmin)))
    if tau_max <= tau_min + 2:
        raise ValueError("Invalid YIN frequency bounds for sample_rate/frame_len.")

    n_frames = 1 + (x.size - frame_len) // hop_len
    n_fft = 1 << int(math.ceil(math.log2(frame_len * 2)))
    freqs = np.zeros(n_frames, dtype=np.float64)
    confs = np.zeros(n_frames, dtype=np.float64)
    times = (np.arange(n_frames, dtype=np.float64) * hop_len + frame_len * 0.5) / float(sample_rate)

    for i in range(n_frames):
        s = i * hop_len
        fr = x[s:s + frame_len]
        rms = float(np.sqrt(np.mean(fr * fr)))
        if rms < energy_gate_rms:
            continue

        fr = fr - float(np.mean(fr))
        f_w = np.fft.rfft(fr, n=n_fft)
        acf = np.fft.irfft(f_w * np.conj(f_w), n=n_fft)[:tau_max + 2]
        sq = fr * fr
        csum = np.empty(frame_len + 1, dtype=np.float64)
        csum[0] = 0.0
        np.cumsum(sq, out=csum[1:])
        taus = np.arange(0, tau_max + 2)
        e0 = csum[frame_len - taus]
        e1 = csum[frame_len] - csum[taus]
        d = np.maximum(0.0, e0 + e1 - 2.0 * acf)

        cmndf = np.ones_like(d)
        running = np.cumsum(d[1:])
        denom = np.where(running > 1e-12, running, 1e-12)
        cmndf[1:] = d[1:] * np.arange(1, d.size) / denom

        tau = -1
        seg = cmndf[tau_min:tau_max + 1]
        below = np.flatnonzero(seg < threshold)
        if below.size > 0:
            t_idx = int(below[0]) + tau_min
            while t_idx + 1 <= tau_max and cmndf[t_idx + 1] < cmndf[t_idx]:
                t_idx += 1
            tau = t_idx
        else:
            t_best = int(np.argmin(seg)) + tau_min
            if cmndf[t_best] < 0.35:
                tau = t_best

        if tau <= 0:
            continue

        t_refined = float(tau)
        if 1 <= tau < cmndf.size - 1:
            s0, s1, s2 = cmndf[tau - 1], cmndf[tau], cmndf[tau + 1]
            den = (s0 - 2.0 * s1 + s2)
            if abs(den) > 1e-12:
                delta = 0.5 * (s0 - s2) / den
                if -1.0 <= delta <= 1.0:
                    t_refined = float(tau) + delta

        hz = float(sample_rate) / max(1e-6, t_refined)
        if fmin <= hz <= fmax:
            freqs[i] = hz
            confs[i] = max(0.0, min(1.0, 1.0 - float(cmndf[tau])))

    return freqs, confs, times


def analyze_melody(
    pcm_int16: np.ndarray,
    *,
    sample_rate: int = 16000,
    min_note_s: float = 0.08,
    min_rest_s: float = 0.14,
    phrase_rest_s: float = 0.40,
    max_notes: int = 128,
) -> MelodyAnalysis:
    t0 = time.perf_counter()
    arr = np.asarray(pcm_int16, dtype=np.int16).reshape(-1)
    if arr.size < int(sample_rate * 0.25):
        return MelodyAnalysis(
            ok=False,
            duration_s=round(arr.size / float(sample_rate), 2),
            estimated_bpm=100.0,
            voiced_ratio=0.0,
            error="Recording too short (<0.25s). Please sing for at least a second.",
        )

    x = arr.astype(np.float64) / 32768.0
    peak = float(np.max(np.abs(x)))
    if peak < 0.015:
        return MelodyAnalysis(
            ok=False,
            duration_s=round(arr.size / float(sample_rate), 2),
            estimated_bpm=100.0,
            voiced_ratio=0.0,
            error="Audio level too quiet — please sing a bit closer to the microphone.",
        )
    if peak < 0.45:
        x = x * min(6.0, 0.55 / peak)

    hop_len = 256
    frame_len = 1024
    freqs, confs, times = yin_pitch_track(x, sample_rate=sample_rate, frame_len=frame_len, hop_len=hop_len)
    if freqs.size == 0:
        return MelodyAnalysis(ok=False, duration_s=0.0, estimated_bpm=100.0, voiced_ratio=0.0, error="Insufficient audio frames.")

    frame_dt = hop_len / float(sample_rate)
    voiced = freqs > 0.0
    voiced_idx = np.flatnonzero(voiced)
    if voiced_idx.size < 4:
        return MelodyAnalysis(
            ok=False,
            duration_s=round(arr.size / float(sample_rate), 2),
            estimated_bpm=100.0,
            voiced_ratio=0.0,
            error="No clear melodic pitch detected — try humming or singing steadily.",
        )

    first_v, last_v = int(voiced_idx[0]), int(voiced_idx[-1])
    freqs = freqs[first_v:last_v + 1]
    confs = confs[first_v:last_v + 1]
    times = times[first_v:last_v + 1] - times[first_v]
    voiced = freqs > 0.0

    midis = np.full(freqs.size, np.nan, dtype=np.float64)
    for i in range(freqs.size):
        if voiced[i]:
            midis[i] = _hz_to_midi(freqs[i])
    valid_m = np.flatnonzero(np.isfinite(midis))
    if valid_m.size >= 5:
        midis[valid_m] = medfilt(midis[valid_m], kernel_size=5)

    notes: list[DetectedNote] = []
    uncertain_list: list[dict[str, Any]] = []
    i = 0
    n_tot = midis.size
    phrase_count = 1

    while i < n_tot and len(notes) < max_notes:
        if not np.isfinite(midis[i]):
            j = i + 1
            while j < n_tot and not np.isfinite(midis[j]):
                j += 1
            dur = (j - i) * frame_dt
            if dur >= min_rest_s:
                pbreak = dur >= phrase_rest_s
                if pbreak:
                    phrase_count += 1
                notes.append(
                    DetectedNote(
                        midi=None,
                        freq_hz=0.0,
                        start_s=round(float(times[i]), 3),
                        duration_s=round(dur, 3),
                        confidence=1.0,
                        phrase_break=pbreak,
                    )
                )
            i = j
            continue

        start_i = i
        j = i + 1
        anchor = float(midis[i])
        while j < n_tot and np.isfinite(midis[j]):
            if abs(float(midis[j]) - anchor) <= 0.65:
                win = midis[max(start_i, j - 6):j + 1]
                anchor = float(np.median(win))
                j += 1
            else:
                break

        dur = (j - start_i) * frame_dt
        if dur >= min_note_s:
            seg_m = midis[start_i:j]
            seg_c = confs[start_i:j]
            med_m = float(np.median(seg_m))
            q_midi = int(round(med_m))
            spread = float(np.std(seg_m))
            avg_c = float(np.mean(seg_c))
            is_unc = (avg_c < 0.60) or (spread > 0.85)
            dn = DetectedNote(
                midi=q_midi,
                freq_hz=round(440.0 * (2.0 ** ((q_midi - 69.0) / 12.0)), 2),
                start_s=round(float(times[start_i]), 3),
                duration_s=round(dur, 3),
                confidence=round(avg_c, 3),
                uncertain=is_unc,
            )
            notes.append(dn)
            if is_unc:
                uncertain_list.append({
                    "index": len(notes) - 1,
                    "start_s": dn.start_s,
                    "duration_s": dn.duration_s,
                    "midi_candidate": q_midi,
                    "confidence": dn.confidence,
                    "spread_semitones": round(spread, 2),
                })
        i = j

    pitched = [n for n in notes if n.midi is not None]
    if not pitched:
        return MelodyAnalysis(
            ok=False,
            duration_s=round(float(n_tot * frame_dt), 2),
            estimated_bpm=100.0,
            voiced_ratio=round(float(np.mean(voiced)), 3),
            error="Could not isolate stable musical notes from the recording.",
        )

    durs = np.array([n.duration_s for n in pitched], dtype=np.float64)
    med_dur = float(np.median(durs))
    est_bpm = max(58.0, min(176.0, round(60.0 / max(0.32, min(1.10, med_dur)), 1)))
    avg_conf = round(sum(n.confidence for n in pitched) / len(pitched), 3)
    lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    warn = ""
    if uncertain_list:
        warn = (
            f"{len(uncertain_list)} of {len(pitched)} detected notes have lower pitch confidence — "
            "this melody summary is approximate."
        )

    return MelodyAnalysis(
        ok=True,
        duration_s=round(float(n_tot * frame_dt), 2),
        estimated_bpm=est_bpm,
        voiced_ratio=round(float(np.mean(voiced)), 3),
        notes=notes,
        uncertain_notes=uncertain_list,
        phrase_count=phrase_count,
        avg_confidence=avg_conf,
        latency_ms=lat_ms,
        warning=warn,
    )


class MelodyListeningManager:
    """Single-slot non-interrupting Singing Mode coordinator (zero duplicate mic!)."""

    MAX_CAPTURE_SECONDS = 35.0
    NO_SINGING_TIMEOUT_S = 12.0
    PAUSE_GRACE_S = 2.5
    END_SILENCE_S = 3.0
    MIN_ONSET_S = 0.25
    MIN_SINGING_S = 0.80
    VAD_THRESHOLD = 0.42
    RMS_THRESHOLD = 0.014

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = MelodyState.IDLE
        self._session_id: int = 0
        self._last_processed_session_id: int = -1
        self._listen_started_at: float = 0.0
        self._listen_start_written: int = 0
        self._language: str = "ta"
        self._feedback_requested: bool = False
        self._mode: str = "repeat_or_respond"

        # Dedicated bounded capture buffer for non-interrupting Singing Mode (max ~1.12 MB @ 16 kHz)
        self._capture_sr: int = 16000
        self._capture_chunks: list[np.ndarray] = []
        self._capture_samples: int = 0
        self._capture_onset_s: float = 0.0
        self._voiced_s: float = 0.0
        self._silence_s: float = 0.0
        self._armed_at: float = 0.0
        self._ack_speech_seen: bool = False
        self._has_onset: bool = False
        self._capture_ready_pcm: Optional[np.ndarray] = None

        self._last_analysis: Optional[MelodyAnalysis] = None
        self._last_error: str = ""

    @property
    def state(self) -> MelodyState:
        with self._lock:
            return self._state

    def is_awaiting_ack(self) -> bool:
        with self._lock:
            return self._state == MelodyState.ARMING_AFTER_ACK

    def note_ack_speaking(self) -> None:
        """Record that ULTRON's spoken acknowledgement actually started playing."""
        with self._lock:
            if self._state == MelodyState.ARMING_AFTER_ACK:
                self._ack_speech_seen = True

    def ready_to_arm(
        self,
        *,
        speaking: bool,
        tail_active: bool,
        tool_busy: bool,
        server_turn_active: bool,
        now: Optional[float] = None,
    ) -> bool:
        """True only after acknowledgement finishes speaking (or silent fallback timeout)."""
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            if self._state != MelodyState.ARMING_AFTER_ACK or speaking or tail_active:
                return False
            if self._ack_speech_seen:
                return True
            return (not tool_busy) and (not server_turn_active) and ((t - self._listen_started_at) >= 2.5)

    def has_pending_capture(self) -> bool:
        """True when a captured singing buffer is ready to finalize."""
        with self._lock:
            if self._capture_ready_pcm is not None:
                return True
            return (
                self._state in (
                    MelodyState.CAPTURING_SINGING,
                    MelodyState.PAUSE_GRACE,
                    MelodyState.SEGMENT_COMPLETE,
                )
                and self._capture_samples >= int(self._capture_sr * 0.40)
            )

    def is_capturing_singing(self) -> bool:
        with self._lock:
            return self._state in (
                MelodyState.LISTENING_FOR_SINGING,
                MelodyState.CAPTURING_SINGING,
                MelodyState.PAUSE_GRACE,
            )

    def start_listening(
        self,
        *,
        mode: str = "repeat_or_respond",
        language: str = "ta",
        feedback_requested: bool = False,
        await_ack: bool = False,
    ) -> dict[str, Any]:
        """Begin Singing Mode listening without capturing ULTRON's own spoken acknowledgement."""
        from core.hybrid_voice_engine import get_hybrid_voice_engine
        ring = get_hybrid_voice_engine().ring_buffer
        with ring._lock:
            written = int(ring._total_written)
        now = time.monotonic()
        with self._lock:
            self._session_id += 1
            sid = self._session_id
            self._mode = str(mode or "repeat_or_respond")
            self._language = str(language or "ta").strip().lower()
            self._feedback_requested = bool(feedback_requested)
            self._listen_started_at = now
            self._listen_start_written = written
            self._capture_chunks.clear()
            self._capture_samples = 0
            self._capture_onset_s = 0.0
            self._voiced_s = 0.0
            self._silence_s = 0.0
            self._has_onset = False
            self._capture_ready_pcm = None
            self._armed_at = now if not await_ack else 0.0
            self._ack_speech_seen = False
            self._state = MelodyState.ARMING_AFTER_ACK if await_ack else MelodyState.LISTENING_FOR_SINGING
            self._last_error = ""
        return {
            "ok": True,
            "session_id": sid,
            "state": self.state.value,
            "feedback_requested": self._feedback_requested,
            "pause_tolerance_s": self.END_SILENCE_S,
            "max_duration_s": self.MAX_CAPTURE_SECONDS,
            "message": (
                "I'm listening — go ahead and sing your melody! Take natural pauses; "
                "I'll wait until you finish (or pause for 3 seconds)."
            ),
        }

    def arm_capture_now(self, now: Optional[float] = None) -> bool:
        """Called once ULTRON's spoken acknowledgement ends and echo tail clears."""
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            if self._state != MelodyState.ARMING_AFTER_ACK:
                return False
            self._capture_chunks.clear()
            self._capture_samples = 0
            self._capture_onset_s = 0.0
            self._voiced_s = 0.0
            self._silence_s = 0.0
            self._has_onset = False
            self._capture_ready_pcm = None
            self._armed_at = t
            self._state = MelodyState.LISTENING_FOR_SINGING
            return True

    def feed_live_audio_block(
        self,
        pcm_int16: Any,
        *,
        sample_rate: int = 16000,
        vad_prob: Optional[float] = None,
        rms: Optional[float] = None,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """Feed one live mic PCM block during non-interrupting Singing Mode capture."""
        arr = np.asarray(pcm_int16, dtype=np.int16).reshape(-1)
        if arr.size == 0:
            return {"finished": False, "state": self.state.value}

        sr = int(sample_rate)
        dt = arr.size / float(sr)
        if rms is None:
            f32 = arr.astype(np.float32) / 32768.0
            rms_v = float(np.sqrt(np.mean(f32 * f32))) if f32.size else 0.0
        else:
            rms_v = float(rms)

        # Combine Silero VAD probability & RMS energy so sustained singing stays voiced
        is_voiced = (rms_v >= self.RMS_THRESHOLD) and (
            vad_prob is None or float(vad_prob) >= self.VAD_THRESHOLD or rms_v >= (self.RMS_THRESHOLD * 2.2)
        )
        t = time.monotonic() if now is None else float(now)

        with self._lock:
            if self._state not in (
                MelodyState.LISTENING_FOR_SINGING,
                MelodyState.CAPTURING_SINGING,
                MelodyState.PAUSE_GRACE,
            ):
                return {"finished": False, "state": self._state.value}

            self._capture_sr = sr
            if self._armed_at <= 0.0:
                self._armed_at = t

            max_samples = int(self.MAX_CAPTURE_SECONDS * sr)

            if not self._has_onset:
                if is_voiced:
                    self._capture_onset_s += dt
                    self._capture_chunks.append(arr.copy())
                    self._capture_samples += arr.size
                    if self._capture_onset_s >= self.MIN_ONSET_S:
                        self._has_onset = True
                        self._voiced_s = self._capture_onset_s
                        self._silence_s = 0.0
                        self._state = MelodyState.CAPTURING_SINGING
                else:
                    # Keep brief rolling pre-roll (~0.3s) so first syllable isn't clipped
                    self._capture_onset_s = 0.0
                    if self._capture_samples > int(0.30 * sr):
                        self._capture_chunks.pop(0)
                        self._capture_samples = sum(c.size for c in self._capture_chunks)
                    self._capture_chunks.append(arr.copy())
                    self._capture_samples += arr.size
                    if (t - self._armed_at) >= self.NO_SINGING_TIMEOUT_S:
                        self._state = MelodyState.ERROR
                        self._last_error = "No singing detected before timeout."
                        self._capture_chunks.clear()
                        self._capture_samples = 0
                        return {
                            "finished": True,
                            "reason": "timeout_no_audio",
                            "session_id": self._session_id,
                            "state": self._state.value,
                        }
                return {"finished": False, "state": self._state.value, "voiced_s": round(self._voiced_s, 2)}

            # Active capture with generous musical-pause tolerance!
            self._capture_chunks.append(arr.copy())
            self._capture_samples += arr.size

            if is_voiced:
                self._voiced_s += dt
                self._silence_s = 0.0
                self._state = MelodyState.CAPTURING_SINGING
            else:
                self._silence_s += dt
                if self._silence_s < self.END_SILENCE_S:
                    self._state = MelodyState.PAUSE_GRACE

            if self._capture_samples >= max_samples:
                self._capture_ready_pcm = np.concatenate(self._capture_chunks)[:max_samples]
                self._capture_chunks.clear()
                self._capture_samples = 0
                self._state = MelodyState.SEGMENT_COMPLETE
                return {
                    "finished": True,
                    "reason": "max_duration",
                    "session_id": self._session_id,
                    "state": self._state.value,
                    "voiced_s": round(self._voiced_s, 2),
                }

            if self._silence_s >= self.END_SILENCE_S and self._voiced_s >= self.MIN_SINGING_S:
                self._capture_ready_pcm = np.concatenate(self._capture_chunks)
                self._capture_chunks.clear()
                self._capture_samples = 0
                self._state = MelodyState.SEGMENT_COMPLETE
                return {
                    "finished": True,
                    "reason": "end_of_singing",
                    "session_id": self._session_id,
                    "state": self._state.value,
                    "voiced_s": round(self._voiced_s, 2),
                }

            return {
                "finished": False,
                "state": self._state.value,
                "voiced_s": round(self._voiced_s, 2),
                "silence_s": round(self._silence_s, 2),
            }

    def finalize_captured_session(
        self,
        *,
        tempo_scale: float = 1.0,
        language: Optional[str] = None,
        transcribe_lyrics: bool = True,
    ) -> dict[str, Any]:
        """Consume the captured non-interrupting buffer once and run honest analysis."""
        with self._lock:
            if self._capture_ready_pcm is None:
                if self._capture_chunks:
                    pcm = np.concatenate(self._capture_chunks)
                    self._capture_chunks.clear()
                    self._capture_samples = 0
                else:
                    return {
                        "ok": False,
                        "state": self._state.value,
                        "error": self._last_error or "No singing audio was captured. Please try again.",
                    }
            else:
                pcm = self._capture_ready_pcm
                self._capture_ready_pcm = None
            sr = self._capture_sr
            lang = (language or self._language or "ta").strip().lower()
            feedback_req = self._feedback_requested

        res = self.analyze_and_repeat(
            audio_pcm16=pcm,
            sample_rate=sr,
            tempo_scale=tempo_scale,
            language=lang,
            transcribe_lyrics=transcribe_lyrics,
            play_audio=False,
        )
        res["feedback_requested"] = feedback_req
        return res

    def analyze_and_repeat(
        self,
        *,
        audio_pcm16: Optional[np.ndarray] = None,
        sample_rate: int = 16000,
        tempo_scale: float = 1.0,
        lookback_s: float = 28.0,
        language: str = "ta",
        transcribe_lyrics: bool = True,
        play_audio: bool = False,
        wait: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            sid = self._session_id
            feedback_req = self._feedback_requested
            if audio_pcm16 is None and sid == 0:
                return {"ok": False, "state": MelodyState.IDLE.value, "error": "Start listening first ('listen to my singing')."}
            if audio_pcm16 is None and sid == self._last_processed_session_id:
                return {
                    "ok": False,
                    "state": self._state.value,
                    "error": "This singing segment was already processed. Use 'repeat' to replay it or start listening again.",
                }
            # Prefer dedicated captured buffer if present
            if audio_pcm16 is None and self._capture_ready_pcm is not None:
                pcm_src = self._capture_ready_pcm
                self._capture_ready_pcm = None
                sr_src = self._capture_sr
            else:
                pcm_src = audio_pcm16
                sr_src = int(sample_rate)
            self._state = MelodyState.SEGMENT_COMPLETE
            start_written = self._listen_start_written
            started_at = self._listen_started_at

        if pcm_src is None:
            from core.hybrid_voice_engine import get_hybrid_voice_engine
            ring = get_hybrid_voice_engine().ring_buffer
            with ring._lock:
                total_now = int(ring._total_written)
            delta = max(0, total_now - start_written)
            max_req = int(min(float(lookback_s), self.MAX_CAPTURE_SECONDS) * ring.sample_rate)
            take = min(delta, ring.capacity, max_req)
            if take < int(ring.sample_rate * 0.25):
                elapsed = time.monotonic() - started_at if started_at else 0.0
                with self._lock:
                    self._state = MelodyState.ERROR
                    self._last_error = "No new singing audio captured."
                return {
                    "ok": False,
                    "state": MelodyState.ERROR.value,
                    "elapsed_s": round(elapsed, 2),
                    "error": "No new audio was captured from the microphone after listening started.",
                }
            pcm = ring.get_last(take / float(ring.sample_rate))
            sr = ring.sample_rate
        else:
            pcm = np.asarray(pcm_src, dtype=np.int16).reshape(-1)
            sr = sr_src

        with self._lock:
            self._state = MelodyState.ANALYZING
        analysis = analyze_melody(pcm, sample_rate=sr)

        if not analysis.ok:
            with self._lock:
                self._state = MelodyState.ERROR
                self._last_error = analysis.error
                if audio_pcm16 is None:
                    self._last_processed_session_id = sid
            return {"ok": False, "state": MelodyState.ERROR.value, "error": analysis.error}

        sung_lyrics = ""
        lyrics_source = ""
        lyrics_conf = 0.0
        lyrics_rej = ""
        low_conf_lyrics = False
        if transcribe_lyrics:
            sung_lyrics, lyrics_source, lyrics_conf, lyrics_rej = _transcribe_sung_lyrics(
                pcm, sample_rate=sr, language=language, min_confidence=0.45
            )
            if not sung_lyrics or analysis.voiced_ratio < 0.12:
                low_conf_lyrics = True

        # Copyright check on decoded lyrics so complete © lyrics are NEVER reproduced!
        copyright_flagged = False
        copyright_note = ""
        if sung_lyrics:
            chk = check_song_copyright(sung_lyrics)
            if chk.get("status") == "copyrighted":
                copyright_flagged = True
                copyright_note = str(chk.get("message") or "Detected copyrighted song content.")

        analysis.sung_lyrics = sung_lyrics
        analysis.lyrics_source = lyrics_source
        analysis.lyrics_confidence = round(lyrics_conf, 3)
        analysis.low_confidence_lyrics = low_conf_lyrics
        analysis.copyright_flagged = copyright_flagged
        analysis.copyright_note = copyright_note

        with self._lock:
            self._state = MelodyState.MELODY_RECONSTRUCTION
            self._last_analysis = analysis
            if audio_pcm16 is None:
                self._last_processed_session_id = sid

        events = analysis.to_note_events()
        with self._lock:
            self._state = MelodyState.GENERATING_AUDIO
        res = get_singing_engine().play_notes(
            events,
            bpm=analysis.estimated_bpm,
            tempo_scale=tempo_scale,
            title="Your Repeated Melody",
            play_audio=play_audio,
            wait=wait,
        )
        with self._lock:
            self._state = MelodyState.PLAYING if play_audio and not wait else MelodyState.COMPLETED

        note_seq, pitch_contour = _build_melody_contour(analysis.notes)
        eff_bpm = round(analysis.estimated_bpm * float(tempo_scale), 1)
        tempo_hint = "slow" if tempo_scale < 0.9 else ("fast" if tempo_scale > 1.1 else "normal")

        return {
            "ok": True,
            "state": self.state.value,
            "background_music": False,
            "harmonic_melody_playback": bool(play_audio),
            "duration_s": analysis.duration_s,
            "voiced_ratio": analysis.voiced_ratio,
            "estimated_bpm": analysis.estimated_bpm,
            "effective_bpm": eff_bpm,
            "tempo_scale": tempo_scale,
            "tempo_hint": tempo_hint,
            "note_count": len([n for n in analysis.notes if n.midi is not None]),
            "rest_count": len([n for n in analysis.notes if n.midi is None]),
            "phrase_count": analysis.phrase_count,
            "note_sequence": note_seq,
            "pitch_contour": pitch_contour,
            "sung_lyrics": sung_lyrics,
            "lyrics_source": lyrics_source,
            "lyrics_confidence": round(lyrics_conf, 3),
            "lyrics_rejected_reason": lyrics_rej,
            "low_confidence_lyrics": low_conf_lyrics,
            "copyright_flagged": copyright_flagged,
            "copyright_note": copyright_note,
            "feedback_requested": feedback_req,
            "avg_confidence": analysis.avg_confidence,
            "uncertain_count": len(analysis.uncertain_notes),
            "uncertain_notes": analysis.uncertain_notes[:8],
            "analysis_latency_ms": analysis.latency_ms,
            "warning": analysis.warning,
            "playback": res,
        }

    def repeat_last(self, *, tempo_scale: float = 1.0, play_audio: bool = False, wait: bool = False) -> dict[str, Any]:
        with self._lock:
            an = self._last_analysis
        if an is None or not an.ok:
            return {"ok": False, "error": "No previous sung melody stored. Say 'listen to my singing' first."}
        events = an.to_note_events()
        res = get_singing_engine().play_notes(
            events,
            bpm=an.estimated_bpm,
            tempo_scale=tempo_scale,
            title="Your Repeated Melody",
            play_audio=play_audio,
            wait=wait,
        )
        with self._lock:
            self._state = MelodyState.PLAYING if play_audio and not wait else MelodyState.COMPLETED
        note_seq, pitch_contour = _build_melody_contour(an.notes)
        eff_bpm = round(an.estimated_bpm * float(tempo_scale), 1)
        tempo_hint = "slow" if tempo_scale < 0.9 else ("fast" if tempo_scale > 1.1 else "normal")
        return {
            "ok": True,
            "state": self.state.value,
            "background_music": False,
            "harmonic_melody_playback": bool(play_audio),
            "duration_s": an.duration_s,
            "estimated_bpm": an.estimated_bpm,
            "effective_bpm": eff_bpm,
            "tempo_scale": tempo_scale,
            "tempo_hint": tempo_hint,
            "note_count": len([n for n in an.notes if n.midi is not None]),
            "phrase_count": an.phrase_count,
            "note_sequence": note_seq,
            "pitch_contour": pitch_contour,
            "sung_lyrics": an.sung_lyrics,
            "lyrics_source": an.lyrics_source,
            "lyrics_confidence": an.lyrics_confidence,
            "low_confidence_lyrics": an.low_confidence_lyrics,
            "copyright_flagged": an.copyright_flagged,
            "copyright_note": an.copyright_note,
            "uncertain_count": len(an.uncertain_notes),
            "warning": an.warning,
            "playback": res,
        }

    def cancel(self) -> dict[str, Any]:
        get_singing_engine().stop()
        with self._lock:
            self._state = MelodyState.CANCELLED
            self._listen_started_at = 0.0
            self._armed_at = 0.0
            self._ack_speech_seen = False
            self._capture_chunks.clear()
            self._capture_samples = 0
            self._capture_ready_pcm = None
        return {"ok": True, "state": MelodyState.CANCELLED.value}

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            an = self._last_analysis
            return {
                "state": self._state.value,
                "session_id": self._session_id,
                "is_capturing": self._state in (
                    MelodyState.LISTENING_FOR_SINGING,
                    MelodyState.CAPTURING_SINGING,
                    MelodyState.PAUSE_GRACE,
                ),
                "has_last_melody": an is not None and an.ok,
                "last_note_count": len([n for n in an.notes if n.midi is not None]) if an else 0,
                "last_bpm": an.estimated_bpm if an else None,
                "last_error": self._last_error,
            }


_MELODY_SINGLETON: Optional[MelodyListeningManager] = None
_MELODY_LOCK = threading.Lock()


def get_melody_engine() -> MelodyListeningManager:
    global _MELODY_SINGLETON
    if _MELODY_SINGLETON is None:
        with _MELODY_LOCK:
            if _MELODY_SINGLETON is None:
                _MELODY_SINGLETON = MelodyListeningManager()
    return _MELODY_SINGLETON
