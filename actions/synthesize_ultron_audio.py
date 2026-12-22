
import miniaudio
import numpy as np

def generate_ultron_sfx(sfx_type="repulsor"):
    sample_rate = 44100
    duration = 1.5
    t = np.linspace(0, duration, int(sample_rate * duration))

    if sfx_type == "repulsor":
        # Ion charge whine: rising sine wave
        frequency = np.linspace(100, 3000, len(t))
        audio = np.sin(2 * np.pi * frequency * t) * np.exp(-t * 2)
    elif sfx_type == "bass_drop":
        # Sub-bass earthquake
        audio = np.sin(2 * np.pi * 30 * t) * np.exp(-t * 1)
    else:
        return None

    # Normalise and convert to 16-bit PCM
    audio = (audio * 32767).astype(np.int16)
    return audio.tobytes()

print("Ultron Audio Synthesis Module Synthesised.")
