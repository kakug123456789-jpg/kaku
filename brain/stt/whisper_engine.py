"""
KAKU — Real-Time Speech-to-Text Engine (Faster-Whisper + Silero VAD)
Sub-400ms offline transcription of audio streams.
"""

import logging
import os
from typing import Tuple
import numpy as np

logger = logging.getLogger("KakuSTT")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DEFAULT_DOWNLOAD_ROOT = os.path.join(_ROOT_DIR, "models", "whisper")
_CT2_CUDA_LIB_DIR = os.path.join(_ROOT_DIR, ".venv", "Lib", "site-packages", "ctranslate2")

# Common Whisper hallucinations on brief background noise / mic clicks
_HALLUCINATION_PHRASES = {
    "thank you", "thank you.", "thanks for watching", "thanks for watching.",
    "you", "bye", "bye.", "goodbye", "subtitles by", "mbc", ".", "...",
}


def _register_cuda_dlls():
    """Registers local cuBLAS DLLs inside ctranslate2's package dir so GPU inference works cleanly."""
    candidate_dirs = [_CT2_CUDA_LIB_DIR]
    try:
        import ctranslate2
        pkg_dir = os.path.dirname(os.path.abspath(ctranslate2.__file__))
        if pkg_dir not in candidate_dirs:
            candidate_dirs.insert(0, pkg_dir)
    except Exception:
        pass
    for dll_dir in candidate_dirs:
        if os.path.isdir(dll_dir):
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(dll_dir)
                except Exception:
                    pass
            cur_path = os.environ.get("PATH", "")
            if dll_dir not in cur_path:
                os.environ["PATH"] = dll_dir + os.pathsep + cur_path


class FasterWhisperEngine:
    def __init__(
        self,
        model_size: str = "base.en",
        device: str = "auto",
        compute_type: str = "float16",
        beam_size: int = 1,
        vad_min_silence_ms: int = 180,
    ):
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.beam_size = int(beam_size)
        self.vad_min_silence_ms = int(vad_min_silence_ms)
        self.download_root = _DEFAULT_DOWNLOAD_ROOT
        self.model = None
        self.active_device = None

    def _create_model(self, device: str, compute_type: str):
        _register_cuda_dlls()
        from faster_whisper import WhisperModel
        os.makedirs(self.download_root, exist_ok=True)
        cached_dir = os.path.join(
            self.download_root, f"models--Systran--faster-whisper-{self.model_size}"
        )
        local_only = os.path.isdir(cached_dir)
        resolved_compute = "int8" if device == "cpu" and compute_type in ("auto", "float16") else compute_type
        logger.info(
            "Loading Faster-Whisper model [%s] (device=%s, compute=%s, local_only=%s)...",
            self.model_size, device, resolved_compute, local_only
        )
        model = WhisperModel(
            self.model_size,
            device=device,
            compute_type=resolved_compute,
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

    def warmup(self):
        """Runs a tiny silent inference pass so CUDA/cuBLAS JIT compiles during startup."""
        if not self.model:
            self.load_model()
        if not self.model:
            return
        try:
            silent = np.zeros(8000, dtype=np.float32)
            segs, _ = self.model.transcribe(silent, language="en", beam_size=1, vad_filter=False)
            list(segs)
            logger.info("🔥 Faster-Whisper (%s, %s) warmed up.", self.model_size, self.active_device)
        except Exception as e:
            logger.debug("STT warmup skipped: %s", e)

    def _run_transcribe(self, audio_np: np.ndarray) -> Tuple[str, str]:
        segments, info = self.model.transcribe(
            audio_np,
            language="en",
            beam_size=self.beam_size,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=self.vad_min_silence_ms, speech_pad_ms=50),
            condition_on_previous_text=False,
        )
        kept = []
        for seg in segments:
            no_speech = getattr(seg, "no_speech_prob", 0.0) or 0.0
            avg_lp = getattr(seg, "avg_logprob", 0.0) or 0.0
            if no_speech > 0.72 and avg_lp < -1.0:
                continue
            txt = (seg.text or "").strip()
            if txt:
                kept.append(txt)
        text = " ".join(kept).strip()
        if text.lower().strip(" .!?,") in _HALLUCINATION_PHRASES or len(text.strip(" .!?,")) <= 1:
            return ("", "en")
        lang = getattr(info, "language", "en") or "en"
        return (text, lang)

    def transcribe_with_meta(self, audio_data: bytes, sample_rate: int = 16000) -> Tuple[str, str]:
        """Transcribes raw 16-bit PCM bytes and returns (text, detected_language)."""
        if not audio_data:
            return ("", "en")

        if not self.model:
            self.load_model()
            if not self.model:
                return ("", "en")

        audio_np = np.frombuffer(audio_data, dtype=np.int16).astype(np.float32) / 32768.0

        try:
            return self._run_transcribe(audio_np)
        except Exception as e:
            err_msg = str(e).lower()
            if self.active_device != "cpu" and any(k in err_msg for k in ("cublas", "cudnn", "cuda", "dll")):
                logger.warning("⚠️ CUDA inference error (%s). Switching Faster-Whisper to CPU (int8)...", e)
                try:
                    self.model = self._create_model("cpu", "int8")
                    return self._run_transcribe(audio_np)
                except Exception as cpu_err:
                    logger.error("❌ STT CPU fallback transcription error: %s", cpu_err)
                    return ("", "en")
            logger.error("STT transcription error: %s", e)
            return ("", "en")

    def transcribe_audio_bytes(self, audio_data: bytes, sample_rate: int = 16000) -> str:
        """Transcribes raw 16-bit PCM bytes into text."""
        text, _ = self.transcribe_with_meta(audio_data, sample_rate=sample_rate)
        return text
