"""
KAKU — Wake-Word Detection Engine
Listens for 'Hey Kaku' or 'Kaku' trigger to activate active listening.
Supports openWakeWord with ultra-fast fallback matching.
"""

import logging
import re
import numpy as np
from typing import Optional

logger = logging.getLogger("KakuWakeWord")


_WAKE_TRIGGERS = [
    "hey kaku,", "hey kaku", "he kaku", "hey kaaku", "ok kaku", "okay kaku",
    "kaku,", "kaku",
    "hey caku,", "hey caku", "caku,", "caku", "hey cuckoo", "cuckoo",
    "hey goku,", "hey goku", "goku,", "goku", "hey coco", "coco",
]
_WAKE_WORD_RE = re.compile(
    r"\b(?:" + "|".join(sorted({re.escape(t.rstrip(",")) for t in _WAKE_TRIGGERS}, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


class WakeWordDetector:
    def __init__(self, model_name: str = "hey_kaku", threshold: float = 0.5, enabled: bool = False):
        self.model_name = model_name
        self.threshold = threshold
        # Explicit opt-in only: never silently always-on.
        self.enabled = bool(enabled)
        self.oww_model = None
        self.oww_installed = False
        self.onnxruntime_installed = False
        self.load_error: Optional[str] = None
        self._init_engine()

    def _init_engine(self):
        try:
            import onnxruntime  # noqa: F401
            self.onnxruntime_installed = True
        except ImportError:
            self.onnxruntime_installed = False

        try:
            from openwakeword.model import Model
            self.oww_installed = True
            logger.info("Initializing openWakeWord engine (model=%s)...", self.model_name)
            self.oww_model = Model(wakeword_models=[self.model_name], inference_framework="onnx")
            logger.info("✅ openWakeWord engine initialized successfully.")
        except ImportError:
            self.oww_installed = False
            self.load_error = "openwakeword package not installed (onnxruntime ready)" if self.onnxruntime_installed else "openwakeword and onnxruntime not installed"
            logger.info("ℹ️ 'openwakeword' not installed. Running phrase verification fallback when opted in.")
        except Exception as e:
            self.load_error = str(e)
            logger.warning("Could not load openWakeWord model (%s). Fallback active.", e)

    def set_enabled(self, enabled: bool) -> bool:
        self.enabled = bool(enabled)
        return self.enabled

    def get_status(self) -> dict:
        engine = "openwakeword" if self.oww_model is not None else "phrase_fallback"
        if engine == "openwakeword":
            note = f"Neural wake-word engine ready ({self.model_name})."
        elif self.load_error:
            note = f"Neural wake-word unavailable ({self.load_error}); using phrase trigger fallback only."
        else:
            note = "Using phrase trigger fallback."
        return {
            "enabled": self.enabled,
            "engine": engine,
            "model_name": self.model_name,
            "model_loaded": self.oww_model is not None,
            "openwakeword_installed": self.oww_installed,
            "onnxruntime_installed": self.onnxruntime_installed,
            "kill_switch": "Ctrl+Shift+M",
            "note": note,
        }

    def process_chunk(self, pcm_chunk: bytes) -> bool:
        """
        Processes a 16kHz 16-bit mono PCM chunk (typically 1024 or 1280 samples).
        Returns True only when explicitly enabled AND wake word is detected.
        """
        if not self.enabled:
            return False
        if self.oww_model:
            try:
                audio_data = np.frombuffer(pcm_chunk, dtype=np.int16)
                prediction = self.oww_model.predict(audio_data)
                for mdl, score in prediction.items():
                    if score >= self.threshold:
                        logger.info("⚡ Wake word triggered: %s (score: %.2f)", mdl, score)
                        return True
            except Exception as e:
                logger.error("Error running wake word inference: %s", e)
        return False

    def verify_wake_phrase(self, text: str) -> bool:
        """
        Word-boundary text verification to detect wake-word trigger without substring false positives.
        e.g., 'hey kaku what time is it' -> True, 'coconut' -> False
        """
        cleaned = (text or "").strip()
        return bool(_WAKE_WORD_RE.search(cleaned))

    def strip_wake_phrase(self, text: str) -> str:
        """Strips the trigger word from the transcribed sentence."""
        cleaned = text.strip()
        lower = cleaned.lower()
        for t in _WAKE_TRIGGERS:
            if lower.startswith(t):
                return cleaned[len(t):].lstrip(" ,.:;!?")
        return cleaned
