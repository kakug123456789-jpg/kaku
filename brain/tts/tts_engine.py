"""
KAKU — Ultra-Fast Text-to-Speech Engine (Piper TTS + Zero-Shot Voice Cloning)
Sub-250ms offline natural voice generation, with optional Chatterbox CUDA voice cloning
when a personal reference recording (models/voice_clone/user_voice.wav) is provided.
"""

import base64
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import wave
from math import gcd
from typing import Dict, Optional

import numpy as np

logger = logging.getLogger("KakuTTS")

_TARGET_SAMPLE_RATE = 16000
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_VOICE_VENV_PY = os.path.join(_ROOT_DIR, ".venv_voice", "Scripts", "python.exe")
_VOICE_WORKER_PATH = os.path.join(_ROOT_DIR, "brain", "tts", "voice_clone_worker.py")
_DEFAULT_SAMPLE_PATH = os.path.join(_ROOT_DIR, "models", "voice_clone", "user_voice.wav")
_MODE_FLAG_PATH = os.path.join(_ROOT_DIR, "models", "voice_clone", "mode.txt")


class VoiceCloneClient:
    """Manages the persistent .venv_voice Chatterbox CUDA subprocess."""

    def __init__(self):
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._ready = False

    def is_ready(self) -> bool:
        return self._ready and self._proc is not None and self._proc.poll() is None

    @staticmethod
    def is_installed() -> bool:
        return os.path.isfile(_VOICE_VENV_PY) and os.path.isfile(_VOICE_WORKER_PATH)

    def _ensure_worker(self) -> bool:
        if not self.is_installed():
            return False
        if self._proc is not None and self._proc.poll() is None:
            return True
        try:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["HF_HUB_DISABLE_XET"] = "1"
            self._proc = subprocess.Popen(
                [_VOICE_VENV_PY, _VOICE_WORKER_PATH],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
                cwd=_ROOT_DIR,
                env=env,
            )
            threading.Thread(
                target=self._drain_stderr,
                args=(self._proc.stderr,),
                daemon=True,
            ).start()
            logger.info("🗣️ Started VoiceCloneWorker subprocess.")
            return True
        except Exception as e:
            logger.warning("⚠️ Could not start VoiceCloneWorker: %s", e)
            self._proc = None
            return False

    @staticmethod
    def _drain_stderr(pipe):
        try:
            for line in pipe:
                txt = line.strip()
                if txt:
                    logger.debug("[VoiceCloneWorker] %s", txt)
        except Exception:
            pass

    def ping(self, ref_wav: Optional[str] = None) -> Optional[Dict[str, object]]:
        with self._lock:
            if not self._ensure_worker():
                return None
            try:
                assert self._proc and self._proc.stdin and self._proc.stdout
                payload: Dict[str, object] = {"cmd": "ping"}
                if ref_wav and os.path.isfile(ref_wav):
                    payload["ref_wav"] = ref_wav
                self._proc.stdin.write(json.dumps(payload) + "\n")
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
                if not line:
                    return None
                data = json.loads(line)
                if data.get("ok"):
                    self._ready = True
                    return data
                return None
            except Exception as e:
                logger.warning("⚠️ VoiceCloneWorker ping failed: %s", e)
                self.close()
                return None

    def synthesize(self, text: str, ref_wav: str) -> bytes:
        with self._lock:
            if not self._ensure_worker():
                return b""
            try:
                assert self._proc and self._proc.stdin and self._proc.stdout
                req = {"cmd": "synthesize", "text": text, "ref_wav": ref_wav}
                self._proc.stdin.write(json.dumps(req) + "\n")
                self._proc.stdin.flush()
                line = self._proc.stdout.readline()
                if not line:
                    raise RuntimeError("VoiceCloneWorker closed stdout unexpectedly.")
                resp = json.loads(line)
                if not resp.get("ok"):
                    raise RuntimeError(resp.get("error", "Unknown voice clone error"))
                return base64.b64decode(resp["pcm_b64"])
            except Exception as e:
                logger.warning("⚠️ VoiceClone synthesis failed (%s). Falling back to Piper.", e)
                self.close()
                return b""

    def close(self):
        self._ready = False
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
            except Exception:
                pass
            self._proc = None


class PiperTTSEngine:
    def __init__(self, model_path: str = "models/en_US-lessac-medium.onnx", speed: float = 1.05):
        self.model_path = model_path
        self.speed = speed
        self._voice = None
        self._native_sample_rate = 22050
        self.sample_path = _DEFAULT_SAMPLE_PATH
        self.clone_client = VoiceCloneClient()
        self.use_cloned_voice = self._read_initial_mode()
        self._load_voice()

    def _read_initial_mode(self) -> bool:
        if os.path.isfile(_MODE_FLAG_PATH):
            try:
                with open(_MODE_FLAG_PATH, "r", encoding="utf-8") as f:
                    return f.read().strip().lower() == "cloned"
            except Exception:
                pass
        return os.path.isfile(self.sample_path) and self.clone_client.is_installed()

    def set_voice_mode(self, mode: str) -> Dict[str, object]:
        """Switches between 'cloned' (user's voice) and 'piper' (default voice)."""
        want_cloned = mode.lower().strip() in ("cloned", "clone", "mine", "user")
        if want_cloned:
            if not self.clone_client.is_installed():
                return {"ok": False, "error": "Voice cloning engine (.venv_voice) is not installed yet."}
            if not os.path.isfile(self.sample_path):
                return {"ok": False, "error": "No voice sample recorded yet. Record or upload a short clip first."}
        self.use_cloned_voice = want_cloned
        os.makedirs(os.path.dirname(_MODE_FLAG_PATH), exist_ok=True)
        with open(_MODE_FLAG_PATH, "w", encoding="utf-8") as f:
            f.write("cloned" if want_cloned else "piper")
        return {"ok": True, **self.get_voice_status()}

    def get_voice_status(self) -> Dict[str, object]:
        has_sample = os.path.isfile(self.sample_path)
        installed = self.clone_client.is_installed()
        active = bool(self.use_cloned_voice and has_sample and installed)
        return {
            "engine_installed": installed,
            "has_sample": has_sample,
            "active_mode": "cloned" if active else "piper",
            "sample_path": self.sample_path if has_sample else None,
        }

    def warmup_voice_clone(self):
        """Pre-loads the voice clone model & user voice conditioning onto GPU."""
        if self.use_cloned_voice and os.path.isfile(self.sample_path) and self.clone_client.is_installed():
            info = self.clone_client.ping(ref_wav=self.sample_path)
            if info:
                logger.info("🔥 Cloned voice engine ready: %s", info)

    def _load_voice(self):
        """Loads PiperVoice ONNX model into memory once for sub-100ms synthesis."""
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
        """
        Synthesizes text into 16kHz 16-bit mono PCM bytes.
        Uses the user's cloned voice when enabled & available, otherwise Piper TTS.
        """
        if not text or not text.strip():
            return b""

        # 0. Cloned voice path (only if model is warmed up on GPU; otherwise fall back to Piper without stalling)
        if self.use_cloned_voice and os.path.isfile(self.sample_path) and self.clone_client.is_ready():
            cloned_pcm = self.clone_client.synthesize(text, self.sample_path)
            if cloned_pcm:
                return cloned_pcm

        # 1. Preferred fast path: In-memory PiperVoice
        if self._voice is not None:
            try:
                from piper.voice import SynthesisConfig
                length_scale = 1.0 / max(0.5, min(2.0, self.speed))
                syn_cfg = SynthesisConfig(length_scale=length_scale)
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
                    stderr=subprocess.DEVNULL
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
        """Simple memory-buffered fallback synthesis using pyttsx3 or SAPI."""
        try:
            import pyttsx3
            engine = pyttsx3.init()
            engine.setProperty("rate", 185)
            temp_path = os.path.join("temp", "speech_temp.wav")
            os.makedirs("temp", exist_ok=True)
            engine.save_to_file(text, temp_path)
            engine.runAndWait()

            with wave.open(temp_path, "rb") as wf:
                return wf.readframes(wf.getnframes())
        except Exception:
            logger.info("[Mock TTS] Speech output generated for: '%s'", text)
            return b""
