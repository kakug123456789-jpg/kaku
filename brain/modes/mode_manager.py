"""
KAKU — Operational Mode Manager & Privacy Guard (Modes 1–7)
Enforces strict per-mode hardware, file access, file modification, study internet, and safety boundaries.
"""

from dataclasses import asdict, dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class ModeSpec:
    id: int
    key: str
    name: str
    short_name: str
    badge: str
    rarity: str
    description: str
    allow_mic: bool
    allow_speaker: bool
    allow_camera: bool
    allow_apps: bool
    allow_files: bool
    allow_file_write: bool = False
    allow_autopilot: bool = False
    allow_robotics: bool = False
    allow_internet: bool = False
    require_web_permission: bool = True
    forbid_data_upload: bool = True

    def to_dict(self) -> Dict[str, object]:
        return asdict(self)


MODE_SPECS: Dict[int, ModeSpec] = {
    1: ModeSpec(
        id=1,
        key="text_only",
        name="Mode 1: Text-Only Lockdown",
        short_name="Text Only",
        badge="M1 • LOCKDOWN",
        rarity="standard",
        description="Text chat only. Microphone, speaker, camera, apps, files, and PC controls are strictly blocked.",
        allow_mic=False,
        allow_speaker=False,
        allow_camera=False,
        allow_apps=False,
        allow_files=False,
    ),
    2: ModeSpec(
        id=2,
        key="voice_chat",
        name="Mode 2: Voice Conversation",
        short_name="Voice Chat",
        badge="M2 • VOICE",
        rarity="standard",
        description="Two-way voice conversation (mic + speaker) and Q&A. No app, file, or system control.",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=False,
        allow_apps=False,
        allow_files=False,
    ),
    3: ModeSpec(
        id=3,
        key="app_operator",
        name="Mode 3: App & File Operator",
        short_name="Apps & Files",
        badge="M3 • OPERATOR",
        rarity="standard",
        description="Voice & text chat, opening/closing apps, volume/media, and full read/browse access to local files and folders.",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=False,
        allow_apps=True,
        allow_files=True,
        allow_file_write=False,
    ),
    4: ModeSpec(
        id=4,
        key="cse_aiml_studio",
        name="Mode 4: CSE AI/ML Mentor & File Studio",
        short_name="Studio & Edit",
        badge="M4 • STUDIO",
        rarity="standard",
        description="Full file access PLUS creating, editing, and modifying project files, scaffolding CSE AI/ML apps, and coding mentorship.",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=False,
        allow_apps=True,
        allow_files=True,
        allow_file_write=True,
    ),
    5: ModeSpec(
        id=5,
        key="autopilot",
        name="Mode 5: Auto-Pilot Task Executor",
        short_name="Auto-Pilot",
        badge="M5 • AUTOPILOT",
        rarity="minimum_usage",
        description="Autonomous multi-step task completion across files and PC tools. Only pauses to ask permission and explain why if an action is risky or unacceptable.",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=False,
        allow_apps=True,
        allow_files=True,
        allow_file_write=True,
        allow_autopilot=True,
    ),
    6: ModeSpec(
        id=6,
        key="kaku_the_knight",
        name="Mode 6: KAKU The Knight",
        short_name="KAKU The Knight",
        badge="M6 • KNIGHT",
        rarity="extremely_rare",
        description="Reserved for physical robotics suit integration (sensors, actuators, telemetry, E-STOP interlock).",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=True,
        allow_apps=True,
        allow_files=True,
        allow_file_write=True,
        allow_autopilot=True,
        allow_robotics=True,
    ),
    7: ModeSpec(
        id=7,
        key="study_mode",
        name="Mode 7: Study Mode (Internet Tutor)",
        short_name="Study Mode",
        badge="M7 • STUDY",
        rarity="study",
        description="Focused study companion with live internet research, concept explanations, quizzes, and read access to local notes and code.",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=False,
        allow_apps=True,
        allow_files=True,
        allow_file_write=False,
        allow_autopilot=False,
        allow_internet=True,
        require_web_permission=False,
    ),
}


class ModeManager:
    """Manages active KAKU mode, persistence, and capability checks."""

    def __init__(self, memory_manager=None, default_mode: int = 1):
        self.memory = memory_manager
        self.active_mode_id: int = default_mode
        if self.memory is not None:
            saved = self.memory.get_preference("active_mode")
            if saved and saved.isdigit() and int(saved) in MODE_SPECS:
                self.active_mode_id = int(saved)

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

    def check_capability(self, capability: str) -> Tuple[bool, str]:
        """Checks whether *capability* is permitted under the active mode."""
        m = self.current
        mapping = {
            "mic": (m.allow_mic, f"Microphone access is disabled in {m.name}. Switch to Mode 2 or higher."),
            "speaker": (m.allow_speaker, f"Speaker output is disabled in {m.name}. Switch to Mode 2 or higher."),
            "camera": (m.allow_camera, "Camera access is only permitted in Mode 6 (KAKU The Knight)."),
            "apps": (m.allow_apps, f"Opening/closing apps and PC controls are blocked in {m.name}. Switch to Mode 3 or higher."),
            "files": (m.allow_files, f"File access is blocked in {m.name}. Switch to Mode 3 (App & File Operator) or higher."),
            "file_write": (m.allow_file_write, f"Creating or modifying files is blocked in {m.name}. Switch to Mode 4 (CSE AI/ML Studio) or Mode 5 (Auto-Pilot)."),
            "autopilot": (m.allow_autopilot, "Autonomous multi-step PC execution is only enabled in Mode 5 (Auto-Pilot)."),
            "robotics": (m.allow_robotics, "Robotics hardware controls require Mode 6 (KAKU The Knight)."),
            "internet": (m.allow_internet, f"Direct internet study research is only active in Mode 7 (Study Mode). Ask me to switch to Study Mode, or request a web search."),
        }
        if capability not in mapping:
            return (False, f"Unknown capability '{capability}'.")
        return mapping[capability]

    def list_modes_payload(self) -> Dict[str, object]:
        return {
            "active_mode": self.current.to_dict(),
            "modes": [MODE_SPECS[i].to_dict() for i in sorted(MODE_SPECS)],
            "privacy_rules": {
                "require_web_permission": self.current.require_web_permission,
                "forbid_data_upload": self.current.forbid_data_upload,
            },
        }
