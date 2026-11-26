"""
KAKU — Real-Time Speech-to-Text Engine (Faster-Whisper + Silero VAD)
Sub-400ms offline transcription of audio streams.
"""

import logging
import os
import numpy as np

logger = logging.getLogger("KakuSTT")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DEFAULT_DOWNLOAD_ROOT = os.path.join(_ROOT_DIR, "models", "whisper")


class FasterWhisperEngine:
    def __init__(self, model_size: str = "base.en", device: str = "auto", compute_type: str = "auto"):
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.download_root = _DEFAULT_DOWNLOAD_ROOT
        self.model = None
        self.active_device = None

    def _create_model(self, device: str, compute_type: str):
        from faster_whisper import WhisperModel
        os.makedirs(self.download_root, exist_ok=True)
        cached_dir = os.path.join(
            self.download_root, f"models--Systran--faster-whisper-{self.model_size}"
        )
        local_only = os.path.isdir(cached_dir)
        logger.info(
            "Loading Faster-Whisper model [%s] (device=%s, compute=%s, local_only=%s)...",
            self.model_size, device, compute_type, local_only
        )
        model = WhisperModel(
            self.model_size,
            device=device,
            compute_type=compute_type,
            download_root=self.download_root,
            local_files_only=local_only,
        )
        self.active_device = device
        return model

    def load_model(self):
        """Loads Faster-Whisper model into memory with automatic CPU fallback if CUDA DLLs are missing."""
        try:
            self.model = self._create_model(self.device, self.compute_type)
            logger.info("✅ Faster-Whisper model loaded successfully.")
        except ImportError:
            logger.error("'faster-whisper' is not installed. Please run: pip install faster-whisper")
        except Exception as e:
            if self.device != "cpu":
                logger.warning("⚠️ Faster-Whisper load failed on '%s' (%s). Falling back to CPU (int8)...", self.device, e)
                try:
                    self.model = self._create_model("cpu", "int8")
                    logger.info("✅ Faster-Whisper model loaded on CPU fallback.")
                    return
                except Exception as cpu_err:
                    logger.error("❌ Faster-Whisper CPU fallback also failed: %s", cpu_err)
            else:
                logger.error("Failed to load Faster-Whisper model: %s", e)

    def _run_transcribe(self, audio_np: np.ndarray) -> str:
        segments, _info = self.model.transcribe(
            audio_np,
            beam_size=1,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=400),
        )
        return " ".join(segment.text for segment in segments).strip()

    def transcribe_audio_bytes(self, audio_data: bytes, sample_rate: int = 16000) -> str:
        """Transcribes raw 16-bit PCM bytes into text."""
        if not audio_data:
            return ""

        if not self.model:
            self.load_model()
            if not self.model:
                return ""

        # Convert raw PCM int16 to normalized float32
        audio_np = np.frombuffer(audio_data, dtype=np.int16).astype(np.float32) / 32768.0

        try:
            return self._run_transcribe(audio_np)
        except Exception as e:
            err_msg = str(e).lower()
            # Handle lazy CUDA DLL failures (e.g., missing cublas64_12.dll / cudnn) on first transcribe
            if self.active_device != "cpu" and any(k in err_msg for k in ("cublas", "cudnn", "cuda", "dll")):
                logger.warning("⚠️ CUDA inference error (%s). Switching Faster-Whisper to CPU (int8)...", e)
                try:
                    self.model = self._create_model("cpu", "int8")
                    return self._run_transcribe(audio_np)
                except Exception as cpu_err:
                    logger.error("❌ STT CPU fallback transcription error: %s", cpu_err)
                    return ""
            logger.error("STT transcription error: %s", e)
            return ""
