"""
core/audio_preprocess.py — Non-Destructive Audio Preprocessing, Bounded PCM Ring Buffer &
Torch-Free Silero VAD ONNX Engine for NIMO.

Designed strictly for CPU-only Windows 11 (Python 3.14, Intel UHD 620, 8.46 GB RAM):
  - Gentle Adaptive Soft-AGC + tanh soft-knee limiter (preserves consonant clarity for
    soft, fast, slow, deep/husky voices & Tamil-accented English without hard clipping!)
  - Fixed-size 30s 16 kHz int16 PCM ring buffer (~960 KB RAM, zero duplicate mic stream!)
  - Pure onnxruntime Silero VAD v4/v5 auto-detector (~2 MB RAM, ~1 ms/chunk, 1 thread)
  - Graceful fallback when silero_vad.onnx is absent or unavailable
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

_BASE_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_VAD_PATH = _BASE_DIR / "config" / "models" / "silero_vad.onnx"


class AdaptiveSoftAGC:
    """Gentle, consonant-safe Adaptive Soft-AGC with soft-knee tanh limiting."""

    def __init__(
        self,
        *,
        target_rms: float = 2200.0,
        noise_gate_rms: float = 75.0,
        min_gain: float = 0.65,
        max_gain: float = 6.0,
        attack: float = 0.28,
        release: float = 0.04,
        knee_start: float = 22000.0,
        ceiling: float = 31800.0,
    ) -> None:
        self.target_rms = float(target_rms)
        self.noise_gate_rms = float(noise_gate_rms)
        self.min_gain = float(min_gain)
        self.max_gain = float(max_gain)
        self.attack = float(attack)
        self.release = float(release)
        self.knee_start = float(knee_start)
        self.ceiling = float(ceiling)
        self._env_gain: float = 1.0
        self._noise_floor: float = 40.0

    def reset(self) -> None:
        self._env_gain = 1.0
        self._noise_floor = 40.0

    def process(self, samples: Any, base_gain: float = 2.5, *, enabled: bool = True) -> np.ndarray:
        x = np.asarray(samples, dtype=np.float32)
        if x.size == 0:
            return np.asarray(samples, dtype=np.int16)

        x = x - float(np.mean(x))
        b_gain = max(0.5, min(8.0, float(base_gain)))

        if not enabled:
            return np.clip(x * b_gain, -32768.0, 32767.0).astype(np.int16)

        rms = float(np.sqrt(np.mean(x * x)) + 1e-6)
        peak = float(np.max(np.abs(x)) + 1e-6)

        if rms < max(self.noise_gate_rms * 1.4, self._noise_floor * 2.2):
            self._noise_floor = 0.96 * self._noise_floor + 0.04 * rms

        speech_thresh = max(self.noise_gate_rms, self._noise_floor * 2.4)
        if rms >= speech_thresh:
            desired = self.target_rms / rms
            peak_cap = 26500.0 / peak
            desired = max(self.min_gain, min(self.max_gain, desired, peak_cap))
            desired = min(self.max_gain, max(self.min_gain, 0.72 * desired + 0.28 * min(self.max_gain, b_gain)))
        elif rms < self.noise_gate_rms * 0.8:
            # Attenuate pure room/fan noise below noise gate instead of boosting it by base_gain
            desired = self.min_gain
        else:
            desired = 1.0

        if desired < self._env_gain:
            coeff = self.attack
        elif self._env_gain < 1.0 and desired >= 1.0:
            # Snap quickly back to unity on speech onset after idle noise attenuation
            coeff = min(0.24, self.attack)
        else:
            coeff = self.release
        self._env_gain = self._env_gain + coeff * (desired - self._env_gain)
        y = x * self._env_gain

        abs_y = np.abs(y)
        over = abs_y > self.knee_start
        if np.any(over):
            headroom = max(1.0, self.ceiling - self.knee_start)
            excess = (abs_y[over] - self.knee_start) / headroom
            y[over] = np.sign(y[over]) * (self.knee_start + headroom * np.tanh(excess))

        return np.clip(y, -32768.0, 32767.0).astype(np.int16)

    @property
    def current_gain(self) -> float:
        return round(self._env_gain, 3)

    @property
    def noise_floor(self) -> float:
        return round(self._noise_floor, 1)


class PCMRingBuffer:
    """Thread-safe bounded circular buffer for 16 kHz mono int16 PCM (~960 KB for 30s)."""

    def __init__(self, max_seconds: float = 30.0, sample_rate: int = 16000) -> None:
        self.sample_rate = int(sample_rate)
        self.capacity = max(self.sample_rate, int(round(max_seconds * self.sample_rate)))
        self._buf = np.zeros(self.capacity, dtype=np.int16)
        self._write_idx: int = 0
        self._total_written: int = 0
        self._last_write_t: float = 0.0
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._buf.fill(0)
            self._write_idx = 0
            self._total_written = 0
            self._last_write_t = 0.0

    def append(self, samples: Any, now: Optional[float] = None) -> None:
        arr = np.asarray(samples, dtype=np.int16).reshape(-1)
        n = arr.size
        if n == 0:
            return
        ts = time.monotonic() if now is None else now
        with self._lock:
            if n >= self.capacity:
                np.copyto(self._buf, arr[-self.capacity:])
                self._write_idx = 0
            else:
                end = self._write_idx + n
                if end <= self.capacity:
                    self._buf[self._write_idx:end] = arr
                    self._write_idx = 0 if end == self.capacity else end
                else:
                    first = self.capacity - self._write_idx
                    self._buf[self._write_idx:] = arr[:first]
                    rem = n - first
                    self._buf[:rem] = arr[first:]
                    self._write_idx = rem
            self._total_written += n
            self._last_write_t = ts

    def get_last(self, seconds: float) -> np.ndarray:
        req = max(0, int(round(float(seconds) * self.sample_rate)))
        if req == 0:
            return np.zeros(0, dtype=np.int16)
        with self._lock:
            avail = min(self._total_written, self.capacity)
            take = min(req, avail)
            if take == 0:
                return np.zeros(0, dtype=np.int16)
            start = (self._write_idx - take) % self.capacity
            if start < self._write_idx:
                return self._buf[start:self._write_idx].copy()
            return np.concatenate((self._buf[start:], self._buf[:self._write_idx])).copy()

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            avail_s = min(self._total_written, self.capacity) / self.sample_rate
            return {
                "sample_rate": self.sample_rate,
                "capacity_s": self.capacity / self.sample_rate,
                "buffered_s": round(avail_s, 2),
                "bytes": int(self._buf.nbytes),
                "last_write_age_s": round(time.monotonic() - self._last_write_t, 2) if self._last_write_t > 0 else None,
            }


class SileroVADONNX:
    """Torch-free Silero VAD ONNX wrapper (auto-supports v4 h/c and v5 state graphs)."""

    def __init__(self, model_path: Optional[Path | str] = None, sample_rate: int = 16000) -> None:
        self.sample_rate = int(sample_rate)
        if self.sample_rate not in (8000, 16000):
            raise ValueError("Silero VAD supports 8000 or 16000 Hz only.")
        self.chunk_samples = 512 if self.sample_rate == 16000 else 256
        self.model_path = Path(model_path) if model_path else _DEFAULT_VAD_PATH
        self._sess = None
        self._input_names: set[str] = set()
        self._is_v5: bool = False
        self._state: Optional[np.ndarray] = None
        self._h: Optional[np.ndarray] = None
        self._c: Optional[np.ndarray] = None
        self._context: np.ndarray = np.zeros(64 if self.sample_rate == 16000 else 32, dtype=np.float32)
        self._sr_arr = np.array(self.sample_rate, dtype=np.int64)
        self._load_error: str = ""
        self._lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.model_path.exists():
            self._load_error = f"Model not found: {self.model_path}"
            return
        try:
            import onnxruntime as ort
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            opts.log_severity_level = 3
            self._sess = ort.InferenceSession(
                str(self.model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            self._input_names = {inp.name for inp in self._sess.get_inputs()}
            self._is_v5 = "state" in self._input_names
            self.reset_states()
        except Exception as exc:
            self._sess = None
            self._load_error = str(exc)

    @property
    def available(self) -> bool:
        return self._sess is not None

    @property
    def load_error(self) -> str:
        return self._load_error

    def reset_states(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._h = np.zeros((2, 1, 64), dtype=np.float32)
        self._c = np.zeros((2, 1, 64), dtype=np.float32)
        ctx_len = 64 if self.sample_rate == 16000 else 32
        self._context = np.zeros(ctx_len, dtype=np.float32)

    def _infer_chunk(self, chunk_f32: np.ndarray) -> float:
        if self._sess is None:
            return 0.0
        x = chunk_f32.reshape(-1)
        if x.size != self.chunk_samples:
            padded = np.zeros(self.chunk_samples, dtype=np.float32)
            take = min(x.size, self.chunk_samples)
            padded[:take] = x[:take]
            x = padded

        if self._is_v5:
            x_ctx = np.concatenate((self._context, x), axis=0)[None, :].astype(np.float32, copy=False)
            self._context = x[-self._context.size:].copy()
            out, self._state = self._sess.run(
                None,
                {"input": x_ctx, "state": self._state, "sr": self._sr_arr},
            )
            return float(np.asarray(out).reshape(-1)[0])

        out, self._h, self._c = self._sess.run(
            None,
            {"input": x[None, :].astype(np.float32, copy=False), "sr": self._sr_arr, "h": self._h, "c": self._c},
        )
        return float(np.asarray(out).reshape(-1)[0])

    def prob_int16(self, pcm_int16: Any) -> float:
        if self._sess is None:
            return 0.0
        arr = np.asarray(pcm_int16, dtype=np.float32).reshape(-1) / 32768.0
        if arr.size == 0:
            return 0.0
        max_p = 0.0
        with self._lock:
            for pos in range(0, arr.size, self.chunk_samples):
                sub = arr[pos:pos + self.chunk_samples]
                if sub.size < self.chunk_samples // 2 and pos > 0:
                    break
                p = self._infer_chunk(sub)
                if p > max_p:
                    max_p = p
        return max_p

    def extract_last_speech_segment(
        self,
        pcm_int16: np.ndarray,
        *,
        threshold: float = 0.42,
        min_speech_ms: int = 160,
        pad_ms: int = 240,
        merge_gap_ms: int = 650,
    ) -> tuple[np.ndarray, dict[str, Any]]:
        arr = np.asarray(pcm_int16, dtype=np.int16).reshape(-1)
        if arr.size == 0:
            return arr, {"method": "empty", "duration_s": 0.0, "speech_prob_max": 0.0, "found": False}

        chunk = self.chunk_samples
        pad = int(round(pad_ms * self.sample_rate / 1000.0))
        min_chunks = max(1, int(round(min_speech_ms * self.sample_rate / (1000.0 * chunk))))
        merge_chunks = max(1, int(round(merge_gap_ms * self.sample_rate / (1000.0 * chunk))))

        probs: list[float] = []
        method = "silero_onnx"
        if self._sess is not None:
            f32 = arr.astype(np.float32) / 32768.0
            with self._lock:
                self.reset_states()
                for pos in range(0, f32.size, chunk):
                    sub = f32[pos:pos + chunk]
                    if sub.size == 0:
                        break
                    probs.append(self._infer_chunk(sub))
        else:
            method = "rms_fallback"
            for pos in range(0, arr.size, chunk):
                sub = arr[pos:pos + chunk].astype(np.float32)
                rms = float(np.sqrt(np.mean(sub * sub)) + 1e-6)
                probs.append(min(1.0, max(0.0, (rms - 90.0) / 800.0)))

        active = [i for i, p in enumerate(probs) if p >= threshold]
        if not active:
            return np.zeros(0, dtype=np.int16), {
                "method": method,
                "duration_s": 0.0,
                "speech_prob_max": round(max(probs, default=0.0), 3),
                "found": False,
            }

        groups: list[list[int]] = [[active[0]]]
        for idx in active[1:]:
            if (idx - groups[-1][-1]) <= merge_chunks:
                groups[-1].append(idx)
            else:
                groups.append([idx])

        valid_groups = [g for g in groups if len(g) >= min_chunks]
        chosen = valid_groups[-1] if valid_groups else groups[-1]
        s_idx = max(0, chosen[0] * chunk - pad)
        e_idx = min(arr.size, (chosen[-1] + 1) * chunk + pad)
        seg = arr[s_idx:e_idx].copy()
        return seg, {
            "method": method,
            "found": True,
            "start_s": round(s_idx / self.sample_rate, 2),
            "end_s": round(e_idx / self.sample_rate, 2),
            "duration_s": round(seg.size / self.sample_rate, 2),
            "speech_prob_max": round(max(probs[i] for i in chosen), 3),
            "segments_detected": len(valid_groups),
        }
