"""
KAKU — Ultra-Fast Text-to-Speech Engine (Piper TTS)
Sub-60ms offline natural voice generation using Piper's in-memory ONNX neural voice.
"""

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from math import gcd

import numpy as np

logger = logging.getLogger("KakuTTS")

_TARGET_SAMPLE_RATE = 16000


class PiperTTSEngine:
    def __init__(
        self,
        model_path: str = "models/en_US-lessac-medium.onnx",
        speed: float = 1.08,
    ):
        self.model_path = model_path
        self.speed = speed
        self._voice = None
        self._native_sample_rate = 22050
        self._synth_lock = threading.Lock()
        self._load_voice()

    def _load_voice(self):
        """Loads English PiperVoice ONNX model into memory once for <60ms synthesis."""
        if not os.path.exists(self.model_path):
            logger.warning("⚠️ Piper model not found at %s. Will use fallback TTS.", self.model_path)
            return
        try:
            from piper.voice import PiperVoice
            self._voice = PiperVoice.load(self.model_path)
            self._native_sample_rate = getattr(self._voice.config, "sample_rate", 22050) or 22050
            logger.info("✅ PiperVoice loaded in-memory (%s, %d Hz).", os.path.basename(self.model_path), self._native_sample_rate)
        except Exception as e:
            logger.warning("⚠️ In-memory PiperVoice load failed (%s). Will try CLI/SAPI fallback.", e)
            self._voice = None

    def _resample_to_16khz(self, pcm_int16: np.ndarray, src_rate: int) -> bytes:
        """Resamples int16 mono PCM from Piper's native rate (e.g. 22050 Hz) to 16000 Hz."""
        if pcm_int16.size == 0:
            return b""
        if src_rate == _TARGET_SAMPLE_RATE:
            return pcm_int16.astype(np.int16).tobytes()
        try:
            from scipy.signal import resample_poly
            g = gcd(src_rate, _TARGET_SAMPLE_RATE)
            up = _TARGET_SAMPLE_RATE // g
            down = src_rate // g
            resampled = resample_poly(pcm_int16.astype(np.float32), up, down)
            resampled = np.clip(resampled, -32768, 32767).astype(np.int16)
            return resampled.tobytes()
        except Exception:
            target_len = int(len(pcm_int16) * _TARGET_SAMPLE_RATE / src_rate)
            x_old = np.linspace(0, 1, len(pcm_int16), endpoint=False)
            x_new = np.linspace(0, 1, target_len, endpoint=False)
            resampled = np.interp(x_new, x_old, pcm_int16.astype(np.float32))
            return np.clip(resampled, -32768, 32767).astype(np.int16).tobytes()

    def _find_piper_cli(self) -> str | None:
        venv_piper = os.path.join(os.path.dirname(sys.executable), "piper.exe")
        if os.path.isfile(venv_piper):
            return venv_piper
        return shutil.which("piper")

    def synthesize_to_pcm(self, text: str) -> bytes:
        """Synthesizes English text into 16kHz 16-bit mono PCM bytes using Piper TTS."""
        if not text or not text.strip():
            return b""

        # 1. Preferred ultra-fast path: In-memory PiperVoice (serialized for ONNX safety)
        if self._voice is not None:
            try:
                from piper.voice import SynthesisConfig
                length_scale = 1.0 / max(0.5, min(2.0, self.speed))
                syn_cfg = SynthesisConfig(length_scale=length_scale)
                with self._synth_lock:
                    chunks = [chunk.audio_int16_array for chunk in self._voice.synthesize(text, syn_config=syn_cfg)]
                if chunks:
                    combined = np.concatenate(chunks)
                    return self._resample_to_16khz(combined, self._native_sample_rate)
            except Exception as e:
                logger.warning("⚠️ In-memory Piper synthesis failed (%s). Trying CLI fallback.", e)

        # 2. Piper CLI subprocess fallback
        piper_cli = self._find_piper_cli()
        if piper_cli and os.path.exists(self.model_path):
            try:
                process = subprocess.Popen(
                    [piper_cli, "--model", self.model_path, "--output-raw"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                raw_pcm, _ = process.communicate(input=text.encode("utf-8"), timeout=15)
                if raw_pcm:
                    pcm_arr = np.frombuffer(raw_pcm, dtype=np.int16)
                    return self._resample_to_16khz(pcm_arr, self._native_sample_rate)
            except Exception as e:
                logger.warning("Piper CLI synthesis failed: %s. Falling back to SAPI.", e)

        # 3. Fallback for Windows local test before downloading Piper models
        return self._fallback_windows_speech(text)

    def _fallback_windows_speech(self, text: str) -> bytes:
        """Thread-safe temp-file fallback synthesis using pyttsx3/SAPI with automatic cleanup."""
        temp_path = ""
        try:
            import pyttsx3
            engine = pyttsx3.init()
            engine.setProperty("rate", 185)
            os.makedirs("temp", exist_ok=True)
            fd, temp_path = tempfile.mkstemp(prefix="kaku_tts_", suffix=".wav", dir="temp")
            os.close(fd)
            engine.save_to_file(text, temp_path)
            engine.runAndWait()

            with wave.open(temp_path, "rb") as wf:
                return wf.readframes(wf.getnframes())
        except Exception:
            logger.info("[Mock TTS] Speech output generated for: '%s'", text)
            return b""
        finally:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
