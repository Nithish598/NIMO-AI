"""
core/melody_engine.py — User Singing Listening Mode, FFT-YIN Pitch Tracker,
Melody Reconstruction & Repeat Performance Engine for ULTRON.

Additive & zero duplicate mic stream:
  - Reuses the single shared 16 kHz PCMRingBuffer & Silero VAD ONNX inside
    core.hybrid_voice_engine.get_hybrid_voice_engine().
  - Pure NumPy FFT-accelerated YIN pitch tracking (80–1100 Hz, CMNDF + parabolic
    interpolation, median smoothing) — zero PyTorch / TensorFlow / CREPE / Basic Pitch!
  - Full state machine:
      IDLE -> LISTENING -> RECORDING -> SEGMENT_COMPLETE -> ANALYZING
           -> MELODY_RECONSTRUCTION -> GENERATING_AUDIO -> PLAYING
           -> COMPLETED | CANCELLED | ERROR
  - Strictly tracks session ID so the same recording is NEVER processed twice.
  - Flags uncertain / low-confidence notes honestly instead of silently inventing pitches.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
import threading
import time
from typing import Any, Optional

import numpy as np
from scipy.signal import medfilt

from core.singing_engine import NoteEvent, get_singing_engine


class MelodyState(str, Enum):
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    RECORDING = "RECORDING"
    SEGMENT_COMPLETE = "SEGMENT_COMPLETE"
    ANALYZING = "ANALYZING"
    MELODY_RECONSTRUCTION = "MELODY_RECONSTRUCTION"
    GENERATING_AUDIO = "GENERATING_AUDIO"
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


def _midi_to_note_name(midi: int) -> str:
    m = int(round(midi))
    return f"{_NOTE_NAMES[m % 12]}{(m // 12) - 1}"


def _build_melody_contour(notes: list[DetectedNote], max_items: int = 48) -> tuple[str, str]:
    """Build compact human-readable note names and relative pitch contour for voice sing-back."""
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


def _transcribe_sung_lyrics(pcm_int16: np.ndarray, *, sample_rate: int = 16000, language: str = "ta") -> tuple[str, str]:
    """Best-effort local Whisper transcription of the captured singing PCM segment (no duplicate mic)."""
    try:
        from core.hybrid_voice_engine import get_hybrid_voice_engine
        from memory.config_manager import get_whisper_model_preference
        hv = get_hybrid_voice_engine()
        pref = get_whisper_model_preference()
        wh = hv.whisper.transcribe_pcm16(
            pcm_int16,
            sample_rate=sample_rate,
            language=(language or "ta").strip().lower(),
            preferred_model=pref,
        )
        if wh.ok and wh.text.strip():
            return wh.text.strip(), f"whisper:{wh.model_name}"
    except Exception:
        pass
    return "", ""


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

        # Remove DC offset per frame for clean autocorrelation
        fr = fr - float(np.mean(fr))
        # Difference function d(tau) via FFT: r(0) + r_shift(0) - 2*autocorr(tau)
        # Standard exact YIN windowed energy + cross term via FFT
        w = fr
        f_w = np.fft.rfft(w, n=n_fft)
        acf = np.fft.irfft(f_w * np.conj(f_w), n=n_fft)[:tau_max + 2]
        sq = w * w
        csum = np.empty(frame_len + 1, dtype=np.float64)
        csum[0] = 0.0
        np.cumsum(sq, out=csum[1:])
        taus = np.arange(0, tau_max + 2)
        e0 = csum[frame_len - taus]
        e1 = csum[frame_len] - csum[taus]
        d = np.maximum(0.0, e0 + e1 - 2.0 * acf)

        # Cumulative mean normalized difference function (CMNDF)
        cmndf = np.ones_like(d)
        running = np.cumsum(d[1:])
        denom = np.where(running > 1e-12, running, 1e-12)
        cmndf[1:] = d[1:] * np.arange(1, d.size) / denom

        # Absolute threshold first local minimum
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

        # Parabolic interpolation around cmndf[tau]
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
    """Analyze a recorded singing PCM16 buffer into notes, rests, BPM, phrases & confidence."""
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
    # Gentle normalization for soft singing without blowing up silence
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

    # Trim leading/trailing unvoiced margins
    first_v, last_v = int(voiced_idx[0]), int(voiced_idx[-1])
    freqs = freqs[first_v:last_v + 1]
    confs = confs[first_v:last_v + 1]
    times = times[first_v:last_v + 1] - times[first_v]
    voiced = freqs > 0.0

    # Convert voiced frames to continuous MIDI and median-smooth octave blips
    midis = np.full(freqs.size, np.nan, dtype=np.float64)
    for i in range(freqs.size):
        if voiced[i]:
            midis[i] = _hz_to_midi(freqs[i])
    valid_m = np.flatnonzero(np.isfinite(midis))
    if valid_m.size >= 5:
        smoothed_vals = medfilt(midis[valid_m], kernel_size=5)
        midis[valid_m] = smoothed_vals

    # Segment into notes & rests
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

        # Grow contiguous note while pitch stays within +/- 0.65 semitone of running median
        start_i = i
        j = i + 1
        anchor = float(midis[i])
        while j < n_tot and np.isfinite(midis[j]):
            if abs(float(midis[j]) - anchor) <= 0.65:
                # Slowly track anchor using median of recent frames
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

    # Estimate BPM from median pitched note duration (assuming ~0.5..1 beat per note)
    durs = np.array([n.duration_s for n in pitched], dtype=np.float64)
    med_dur = float(np.median(durs))
    est_bpm = 60.0 / max(0.32, min(1.10, med_dur))
    est_bpm = max(58.0, min(176.0, round(est_bpm, 1)))
    avg_conf = round(sum(n.confidence for n in pitched) / len(pitched), 3)
    lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    warn = ""
    if uncertain_list:
        warn = (
            f"{len(uncertain_list)} of {len(pitched)} detected notes have lower pitch confidence — "
            "this reconstruction is approximate. You can ask me to listen again to refine unclear parts."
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
    """Single-slot coordinator reusing ULTRON's shared PCMRingBuffer (zero duplicate mic!)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = MelodyState.IDLE
        self._session_id: int = 0
        self._last_processed_session_id: int = -1
        self._listen_started_at: float = 0.0
        self._listen_start_written: int = 0
        self._last_analysis: Optional[MelodyAnalysis] = None
        self._last_error: str = ""

    @property
    def state(self) -> MelodyState:
        with self._lock:
            return self._state

    def start_listening(self) -> dict[str, Any]:
        """Begin capturing ONLY new audio from the existing shared microphone ring buffer."""
        from core.hybrid_voice_engine import get_hybrid_voice_engine
        ring = get_hybrid_voice_engine().ring_buffer
        with ring._lock:
            written = int(ring._total_written)
        with self._lock:
            self._session_id += 1
            sid = self._session_id
            self._listen_started_at = time.monotonic()
            self._listen_start_written = written
            self._state = MelodyState.RECORDING
            self._last_error = ""
        return {
            "ok": True,
            "session_id": sid,
            "state": MelodyState.RECORDING.value,
            "message": "Sure! Go ahead and sing your melody — I am listening. Say 'repeat my song' when you finish.",
        }

    def analyze_and_repeat(
        self,
        *,
        audio_pcm16: Optional[np.ndarray] = None,
        sample_rate: int = 16000,
        tempo_scale: float = 1.0,
        lookback_s: float = 18.0,
        language: str = "ta",
        transcribe_lyrics: bool = True,
        play_audio: bool = False,
        wait: bool = False,
    ) -> dict[str, Any]:
        """Capture the newly sung segment once, analyze pitch/rhythm/pauses & lyrics, and prepare a cappella repeat."""
        with self._lock:
            sid = self._session_id
            if audio_pcm16 is None and sid == 0:
                return {"ok": False, "state": MelodyState.IDLE.value, "error": "Start listening first ('listen to my singing')."}
            if audio_pcm16 is None and sid == self._last_processed_session_id:
                return {
                    "ok": False,
                    "state": self._state.value,
                    "error": "This singing segment was already processed. Use 'repeat' to replay it or start listening again.",
                }
            self._state = MelodyState.SEGMENT_COMPLETE
            start_written = self._listen_start_written
            started_at = self._listen_started_at

        if audio_pcm16 is None:
            from core.hybrid_voice_engine import get_hybrid_voice_engine
            hv = get_hybrid_voice_engine()
            ring = hv.ring_buffer
            with ring._lock:
                total_now = int(ring._total_written)
            delta = max(0, total_now - start_written)
            max_req = int(min(float(lookback_s), 28.0) * ring.sample_rate)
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
            pcm = np.asarray(audio_pcm16, dtype=np.int16).reshape(-1)
            sr = int(sample_rate)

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
        if transcribe_lyrics:
            sung_lyrics, lyrics_source = _transcribe_sung_lyrics(pcm, sample_rate=sr, language=language)
        analysis.sung_lyrics = sung_lyrics
        analysis.lyrics_source = lyrics_source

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
            "background_music": bool(play_audio),
            "duration_s": analysis.duration_s,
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
            "background_music": bool(play_audio),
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
            "uncertain_count": len(an.uncertain_notes),
            "warning": an.warning,
            "playback": res,
        }

    def cancel(self) -> dict[str, Any]:
        get_singing_engine().stop()
        with self._lock:
            self._state = MelodyState.CANCELLED
            self._listen_started_at = 0.0
        return {"ok": True, "state": MelodyState.CANCELLED.value}

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            an = self._last_analysis
            return {
                "state": self._state.value,
                "session_id": self._session_id,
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
