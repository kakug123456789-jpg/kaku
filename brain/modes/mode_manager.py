"""
KAKU — 4-Mode Progressive Operational Matrix & Capability Guard
Four clean, non-overlapping capability tiers from air-gapped text to full autonomy:
  M1 Lockdown  — Silent zero-peripheral text console (llama3.2:3b)
  M2 Assistant — Live voice, apps, controls & read-only files (llama3.2:3b)
  M3 Scholar   — Study web research, image/audio vision & DeepSeek-R1 reasoning (gemma4:e4b / deepseek-r1:8b)
  M4 Builder   — Code studio, file edits & safety-gated autopilot (qwen2.5-coder:7b)
"""

import json
from dataclasses import asdict, dataclass
from typing import Dict, Optional, Tuple


@dataclass(frozen=True)
class ModeSpec:
    id: int
    key: str
    name: str
    short_name: str
    badge: str
    rarity: str
    description: str
    primary_model: str
    fallback_models: Tuple[str, ...]
    model_role: str
    think_mode: str = "off"  # "off" | "on" | "auto"
    allow_mic: bool = False
    allow_speaker: bool = False
    allow_camera: bool = False
    allow_apps: bool = False
    allow_files: bool = False
    allow_file_write: bool = False
    allow_autopilot: bool = False
    allow_internet: bool = False
    allow_multimodal: bool = False
    require_web_permission: bool = True
    forbid_data_upload: bool = True

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


MODE_SPECS: Dict[int, ModeSpec] = {
    1: ModeSpec(
        id=1,
        key="lockdown",
        name="Mode 1: Sovereign Text Lockdown",
        short_name="Lockdown",
        badge="M1 • LOCKDOWN",
        rarity="standard",
        description="Silent, zero-peripheral text chat. Microphone, speakers, camera, files, apps, and web remain strictly locked.",
        primary_model="llama3.2:3b",
        fallback_models=("gemma4:e4b", "qwen3.5:9b"),
        model_role="Instant Private Text Core",
        think_mode="off",
        allow_mic=False,
        allow_speaker=False,
    ),
    2: ModeSpec(
        id=2,
        key="assistant",
        name="Mode 2: Voice & Workstation Assistant",
        short_name="Assistant",
        badge="M2 • ASSISTANT",
        rarity="standard",
        description="Low-latency two-way English voice, app launcher, media/power controls, and read-only access to local files and folders.",
        primary_model="llama3.2:3b",
        fallback_models=("qwen2.5-coder:7b", "gemma4:e4b"),
        model_role="Low-Latency Voice & Dispatch Core",
        think_mode="off",
        allow_mic=True,
        allow_speaker=True,
        allow_apps=True,
        allow_files=True,
        allow_file_write=False,
    ),
    3: ModeSpec(
        id=3,
        key="scholar",
        name="Mode 3: Scholar — Study, Vision & Reasoning",
        short_name="Scholar",
        badge="M3 • SCHOLAR",
        rarity="study",
        description="Unified intelligence lab: live web/Wikipedia research, semantic note recall, image/audio analysis (Gemma 4 E4B), and auto DeepSeek-R1 proofs & deep reasoning.",
        primary_model="gemma4:e4b",
        fallback_models=("deepseek-r1:8b", "qwen3.5:9b", "llama3.2:3b"),
        model_role="Study, Multimodal & Reasoning Lab",
        think_mode="auto",
        allow_mic=True,
        allow_speaker=True,
        allow_apps=True,
        allow_files=True,
        allow_file_write=False,
        allow_internet=True,
        allow_multimodal=True,
        require_web_permission=False,
    ),
    4: ModeSpec(
        id=4,
        key="builder",
        name="Mode 4: Builder — Code Studio & Auto-Pilot",
        short_name="Builder",
        badge="M4 • BUILDER",
        rarity="warn",
        description="Full engineering workstation: scaffold and edit code projects, preview artifacts in Canvas, and run multi-step tasks with safety permission pauses.",
        primary_model="qwen2.5-coder:7b",
        fallback_models=("qwen3.5:9b", "gemma4:e4b", "llama3.2:3b"),
        model_role="Autonomous Code & Project Studio",
        think_mode="off",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=True,
        allow_apps=True,
        allow_files=True,
        allow_file_write=True,
        allow_autopilot=True,
    ),
}

# Seamless migration map from previous 8- and 9-mode persisted preferences
_LEGACY_MODE_MAP: Dict[int, int] = {
    1: 1,
    2: 2,
    3: 2,
    4: 3,
    5: 3,
    6: 4,
    7: 4,
    8: 4,
    9: 3,
}


class ModeManager:
    """Manages active KAKU operational mode, persistence, and capability verification."""

    def __init__(self, memory_manager=None, default_mode: int = 1):
        self.memory = memory_manager
        self.active_mode_id: int = default_mode
        self.model_overrides: Dict[int, str] = {}
        if self.memory is not None:
            saved = self.memory.get_preference("active_mode")
            if saved and saved.isdigit():
                parsed = int(saved)
                mapped = _LEGACY_MODE_MAP.get(parsed, default_mode)
                if mapped in MODE_SPECS:
                    self.active_mode_id = mapped
            raw_overrides = self.memory.get_preference("mode_model_overrides")
            if raw_overrides:
                try:
                    parsed_map = json.loads(raw_overrides)
                    if isinstance(parsed_map, dict):
                        for k, v in parsed_map.items():
                            mid = int(k)
                            if mid in MODE_SPECS and isinstance(v, str) and v.strip():
                                self.model_overrides[mid] = v.strip()
                except Exception:
                    self.model_overrides = {}

    def _save_model_overrides(self) -> None:
        if self.memory is not None:
            self.memory.set_preference(
                "mode_model_overrides",
                json.dumps({str(k): v for k, v in sorted(self.model_overrides.items())}),
            )

    def get_model_for_mode(self, mode_id: Optional[int] = None) -> str:
        """Returns the user's chosen model override for *mode_id*, or its default primary_model."""
        mid = self.active_mode_id if mode_id is None else mode_id
        spec = MODE_SPECS[mid]
        return self.model_overrides.get(mid) or spec.primary_model

    def get_model_override(self, mode_id: Optional[int] = None) -> Optional[str]:
        mid = self.active_mode_id if mode_id is None else mode_id
        return self.model_overrides.get(mid)

    def set_mode_model(self, mode_id: int, model_name: str) -> str:
        """Persists a per-mode model override; empty string resets back to the mode default."""
        if mode_id not in MODE_SPECS:
            raise ValueError(f"Invalid mode {mode_id}. Valid modes are 1 through {max(MODE_SPECS)}.")
        clean = (model_name or "").strip()
        if not clean or clean == MODE_SPECS[mode_id].primary_model:
            self.model_overrides.pop(mode_id, None)
        else:
            self.model_overrides[mode_id] = clean
        self._save_model_overrides()
        return self.get_model_for_mode(mode_id)

    def mode_to_dict(self, mode_id: int) -> Dict[str, object]:
        data = MODE_SPECS[mode_id].to_dict()
        override = self.model_overrides.get(mode_id)
        data["model_override"] = override or ""
        data["effective_model"] = override or MODE_SPECS[mode_id].primary_model
        return data

    @property
    def current(self) -> ModeSpec:
        return MODE_SPECS[self.active_mode_id]

    def set_mode(self, mode_id: int) -> ModeSpec:
        if mode_id not in MODE_SPECS:
            raise ValueError(f"Invalid mode {mode_id}. Valid modes are 1 through {max(MODE_SPECS)}.")
        self.active_mode_id = mode_id
        if self.memory is not None:
            self.memory.set_preference("active_mode", str(mode_id))
        return self.current

    def can_use_mic(self) -> bool:
        return self.current.allow_mic

    def can_use_speaker(self) -> bool:
        return self.current.allow_speaker

    def can_use_camera(self) -> bool:
        return self.current.allow_camera

    def can_use_internet(self) -> bool:
        return self.current.allow_internet

    def can_write_files(self) -> bool:
        return self.current.allow_file_write

    def can_use_multimodal(self) -> bool:
        return self.current.allow_multimodal

    def check_capability(self, capability: str) -> Tuple[bool, str]:
        """Checks whether *capability* is permitted under the active mode."""
        m = self.current
        mapping = {
            "mic": (m.allow_mic, f"Microphone access is disabled in {m.name}. Switch to Mode 2 (Assistant) or higher."),
            "speaker": (m.allow_speaker, f"Speaker output is disabled in {m.name}. Switch to Mode 2 (Assistant) or higher."),
            "camera": (m.allow_camera, "Camera access is reserved for Mode 4 (Builder)."),
            "apps": (m.allow_apps, f"Opening/closing apps and PC controls are blocked in {m.name}. Switch to Mode 2 (Assistant) or higher."),
            "files": (m.allow_files, f"File access is blocked in {m.name}. Switch to Mode 2 (Assistant) or higher."),
            "file_write": (m.allow_file_write, f"Creating or modifying files is blocked in {m.name}. Switch to Mode 4 (Builder)."),
            "autopilot": (m.allow_autopilot, "Autonomous multi-step execution is reserved for Mode 4 (Builder)."),
            "internet": (m.allow_internet, "Live academic internet research is dedicated to Mode 3 (Scholar)."),
            "multimodal": (m.allow_multimodal, "On-demand image and audio analysis requires Mode 3 (Scholar)."),
        }
        if capability not in mapping:
            return (False, f"Unknown capability '{capability}'.")
        return mapping[capability]

    def list_modes_payload(self) -> Dict[str, object]:
        return {
            "active_mode": self.mode_to_dict(self.active_mode_id),
            "modes": [self.mode_to_dict(i) for i in sorted(MODE_SPECS)],
            "model_overrides": {str(k): v for k, v in sorted(self.model_overrides.items())},
            "privacy_rules": {
                "require_web_permission": self.current.require_web_permission,
                "forbid_data_upload": self.current.forbid_data_upload,
            },
        }
