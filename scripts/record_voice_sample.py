#!/usr/bin/env python3
"""
KAKU — Reference Voice Sample Recorder
Records an 8-second clean voice sample from the laptop microphone and saves it
to models/voice_clone/user_voice.wav for zero-shot voice cloning.
"""

import os
import sys
import wave
import numpy as np
import sounddevice as sd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(ROOT_DIR, "models", "voice_clone", "user_voice.wav")


def record_voice_sample(out_path: str = DEFAULT_OUT, duration_s: float = 8.0, sample_rate: int = 24000) -> str:
    """Records microphone audio, trims leading/trailing silence, normalizes, and writes mono WAV."""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    frames = int(duration_s * sample_rate)
    audio = sd.rec(frames, samplerate=sample_rate, channels=1, dtype="int16")
    sd.wait()

    samples = audio.reshape(-1).astype(np.float32) / 32768.0
    # Trim very quiet silence (< 1.5% peak) while preserving at least 5.6s for Chatterbox Turbo
    min_samples = int(5.6 * sample_rate)
    abs_s = np.abs(samples)
    active = np.where(abs_s > 0.015)[0]
    if active.size > sample_rate // 2:
        pad = int(0.15 * sample_rate)
        start = max(0, int(active[0]) - pad)
        end = min(len(samples), int(active[-1]) + pad)
        if (end - start) >= min_samples:
            samples = samples[start:end]

    # Normalize to -1 dBFS for clean voice cloning conditioning
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    if peak > 1e-4:
        samples = samples * (0.88 / peak)

    pcm_int16 = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_int16.tobytes())

    return out_path


if __name__ == "__main__":
    print("=" * 64)
    print("  KAKU — PERSONAL VOICE CLONE RECORDER (8 seconds)")
    print("=" * 64)
    print("Read this clearly when recording starts:")
    print('  "Hey Kaku, systems are online. Open my workspace and tell me the time."')
    input("\nPress Enter to start 8-second recording...")
    print("[*] Recording NOW...")
    saved = record_voice_sample()
    print(f"[OK] Saved your voice sample to: {saved}")

