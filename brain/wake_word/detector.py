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
    def __init__(self, model_name: str = "hey_kaku", threshold: float = 0.5):
        self.model_name = model_name
        self.threshold = threshold
        self.oww_model = None
        self._init_engine()

    def _init_engine(self):
        try:
            from openwakeword.model import Model
            logger.info("Initializing openWakeWord engine (model=%s)...", self.model_name)
            self.oww_model = Model(wakeword_models=[self.model_name], inference_framework="onnx")
            logger.info("✅ openWakeWord engine initialized successfully.")
        except ImportError:
            logger.info("ℹ️ 'openwakeword' not installed. Running in continuous listening mode with phrase verification.")
        except Exception as e:
            logger.warning("Could not load openWakeWord model (%s). Fallback active.", e)

    def process_chunk(self, pcm_chunk: bytes) -> bool:
        """
        Processes a 16kHz 16-bit mono PCM chunk (typically 1024 or 1280 samples).
        Returns True if wake word is detected.
        """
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
