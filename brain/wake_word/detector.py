"""
KAKU — Wake-Word Detection Engine
Listens for 'Hey Kaku' or 'Kaku' trigger to activate active listening.
Supports openWakeWord with ultra-fast fallback matching.
"""

import logging
import os
import re
import numpy as np
from typing import Optional

logger = logging.getLogger("KakuWakeWord")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CUSTOM_HEY_KAKU_PATH = os.path.join(_ROOT_DIR, "models", "hey_kaku.onnx")
_PRETRAINED_FALLBACK_MODEL = "hey_jarvis"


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
        self.active_model_label = ""
        self.oww_installed = False
        self.onnxruntime_installed = False
        self.trigger_count = 0
        self.chunks_processed = 0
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
        except ImportError:
            self.oww_installed = False
            self.load_error = (
                "openwakeword package not installed (onnxruntime ready)"
                if self.onnxruntime_installed
                else "openwakeword and onnxruntime not installed"
            )
            logger.info("ℹ️ 'openwakeword' not installed. Running phrase verification fallback when opted in.")
            return

        # 1. Prefer user-trained models/hey_kaku.onnx if present.
        candidates = []
        if os.path.isfile(_CUSTOM_HEY_KAKU_PATH):
            candidates.append((_CUSTOM_HEY_KAKU_PATH, "hey_kaku (custom ONNX)"))
        if self.model_name and self.model_name != "hey_kaku":
            candidates.append((self.model_name, f"{self.model_name} (ONNX)"))
        # 2. Honest pretrained fallback: openWakeWord does not ship a stock hey_kaku.onnx.
        candidates.append((_PRETRAINED_FALLBACK_MODEL, f"{_PRETRAINED_FALLBACK_MODEL} (pretrained ONNX)"))

        last_err: Optional[str] = None
        for spec, label in candidates:
            try:
                logger.info("Initializing openWakeWord engine (%s)...", label)
                self.oww_model = Model(wakeword_models=[spec], inference_framework="onnx")
                self.active_model_label = label
                self.load_error = None
                logger.info("✅ openWakeWord engine initialized (%s).", label)
                return
            except Exception as e:
                last_err = str(e)
        self.load_error = last_err or "no compatible ONNX wake-word model found"
        logger.warning("Could not load openWakeWord model (%s). Phrase fallback active.", self.load_error)

    def set_enabled(self, enabled: bool) -> bool:
        self.enabled = bool(enabled)
        return self.enabled

    def get_status(self) -> dict:
        engine = "openwakeword" if self.oww_model is not None else "phrase_fallback"
        if engine == "openwakeword":
            if "hey_jarvis" in self.active_model_label:
                note = (
                    f"Real ONNX model loaded ({self.active_model_label}); custom hey_kaku.onnx not present "
                    f"in models/. Place trained weights at models/hey_kaku.onnx to use 'Hey Kaku'."
                )
            else:
                note = f"Real ONNX wake-word engine ready ({self.active_model_label})."
            fp_note = (
                f"threshold={self.threshold:.2f} · triggers={self.trigger_count} "
                f"(openWakeWord stock models target <0.5 false activations/hr in quiet rooms; raise threshold if chatty)"
            )
        elif self.load_error:
            note = f"Neural wake-word unavailable ({self.load_error}); using phrase trigger fallback only."
            fp_note = "Phrase fallback checks word boundaries post-STT (no neural false-positive rate)."
        else:
            note = "Using phrase trigger fallback."
            fp_note = "Phrase fallback checks word boundaries post-STT."
        return {
            "enabled": self.enabled,
            "engine": engine,
            "model_name": self.active_model_label or self.model_name,
            "model_loaded": self.oww_model is not None,
            "openwakeword_installed": self.oww_installed,
            "onnxruntime_installed": self.onnxruntime_installed,
            "custom_hey_kaku_present": os.path.isfile(_CUSTOM_HEY_KAKU_PATH),
            "trigger_count": self.trigger_count,
            "false_positive_note": fp_note,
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
                self.chunks_processed += 1
                prediction = self.oww_model.predict(audio_data)
                for mdl, score in prediction.items():
                    if score >= self.threshold:
                        self.trigger_count += 1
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
