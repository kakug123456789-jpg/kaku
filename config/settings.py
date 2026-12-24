"""
KAKU CORE — Typed Configuration Schema (Pydantic v2)
Single validated source of truth for YAML configuration loading across all modules.
"""

from __future__ import annotations

import logging
import os
from typing import List

import yaml
from pydantic import BaseModel, Field

logger = logging.getLogger("KakuConfig")

_DEFAULT_SYSTEM_PROMPT = (
    "You are KAKU, a refined, sovereign personal intelligence inspired by J.A.R.V.I.S. "
    "Respond in poised, lucid, natural English—authoritative yet warm, never robotic, "
    "and free of needless filler. Address the user's latest request with precision."
)


class SystemSettings(BaseModel):
    name: str = "KAKU"
    persona: str = "Measured, articulate, sovereign J.A.R.V.I.S.-caliber executive intelligence"
    debug: bool = False


class NetworkSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    audio_mode: str = "pc_local"
    auth_token: str = "kaku_local_secret"


class AudioSettings(BaseModel):
    sample_rate: int = 16000
    channels: int = 1
    sample_width: int = 2
    chunk_size: int = 1024
    format: str = "int16"


class WakeWordSettings(BaseModel):
    engine: str = "openWakeWord"
    model_name: str = "hey_kaku"
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)


class VADParameters(BaseModel):
    min_silence_duration_ms: int = Field(default=220, ge=50, le=2000)
    speech_pad_ms: int = Field(default=120, ge=0, le=1000)


class STTSettings(BaseModel):
    engine: str = "faster-whisper"
    model_size: str = "small.en"
    device: str = "auto"
    compute_type: str = "int8_float16"
    beam_size: int = Field(default=2, ge=1, le=10)
    vad_filter: bool = True
    vad_parameters: VADParameters = Field(default_factory=VADParameters)


class LLMSettings(BaseModel):
    provider: str = "ollama"
    base_url: str = "http://127.0.0.1:11434"
    model: str = "llama3.2:3b"
    embed_model: str = "nomic-embed-text:v1.5"
    temperature: float = Field(default=0.52, ge=0.0, le=2.0)
    max_tokens: int = Field(default=340, ge=32, le=8192)
    idle_unload_minutes: int = Field(default=15, ge=1, le=240)
    system_prompt: str = _DEFAULT_SYSTEM_PROMPT


class TTSSettings(BaseModel):
    engine: str = "piper"
    model_path: str = "models/en_US-lessac-medium.onnx"
    config_path: str = "models/en_US-lessac-medium.onnx.json"
    speed: float = Field(default=1.08, ge=0.5, le=2.0)
    pitch: float = Field(default=1.0, ge=0.5, le=2.0)


class MemorySettings(BaseModel):
    db_path: str = "data/kaku_memory.sqlite"
    history_window_turns: int = Field(default=8, ge=1, le=50)
    rag_cosine_weight: float = Field(default=0.78, ge=0.0, le=1.0)
    rag_recency_weight: float = Field(default=0.10, ge=0.0, le=1.0)
    rag_keyword_weight: float = Field(default=0.12, ge=0.0, le=1.0)
    rag_recency_half_life_days: float = Field(default=14.0, ge=0.5, le=365.0)


class ToolsSettings(BaseModel):
    enabled: List[str] = Field(default_factory=list)


class KakuSettings(BaseModel):
    system: SystemSettings = Field(default_factory=SystemSettings)
    network: NetworkSettings = Field(default_factory=NetworkSettings)
    audio: AudioSettings = Field(default_factory=AudioSettings)
    wake_word: WakeWordSettings = Field(default_factory=WakeWordSettings)
    stt: STTSettings = Field(default_factory=STTSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    tts: TTSSettings = Field(default_factory=TTSSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    tools: ToolsSettings = Field(default_factory=ToolsSettings)


def load_settings(path: str = "config/default_config.yaml") -> KakuSettings:
    """Loads and validates KAKU YAML configuration, falling back cleanly to typed defaults."""
    if not os.path.isfile(path):
        logger.warning("Config file not found at %s; using validated defaults.", path)
        return KakuSettings()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        if not isinstance(raw, dict):
            logger.warning("Config at %s is not a mapping; using validated defaults.", path)
            return KakuSettings()
        return KakuSettings.model_validate(raw)
    except Exception as exc:
        logger.warning("Failed to validate config at %s (%s); using validated defaults.", path, exc)
        return KakuSettings()
