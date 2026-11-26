"""
KAKU — 5+1 Operational Mode Manager & Privacy Guard
Enforces strict per-mode hardware, file, application, and web-permission boundaries.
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
    allow_autopilot: bool
    allow_robotics: bool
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
        allow_autopilot=False,
        allow_robotics=False,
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
        allow_autopilot=False,
        allow_robotics=False,
    ),
    3: ModeSpec(
        id=3,
        key="app_operator",
        name="Mode 3: App Operator",
        short_name="App Control",
        badge="M3 • APPS",
        rarity="standard",
        description="Voice & text chat plus opening and closing applications you specify, volume, and media control.",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=False,
        allow_apps=True,
        allow_files=False,
        allow_autopilot=False,
        allow_robotics=False,
    ),
    4: ModeSpec(
        id=4,
        key="cse_aiml_studio",
        name="Mode 4: CSE AI/ML Mentor & Project Studio",
        short_name="AIML & Files",
        badge="M4 • STUDIO",
        rarity="standard",
        description="Full file & project access plus BTech CSE (AI/ML) coding, project scaffolding, and learning mentorship.",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=False,
        allow_apps=True,
        allow_files=True,
        allow_autopilot=False,
        allow_robotics=False,
    ),
    5: ModeSpec(
        id=5,
        key="autopilot",
        name="Mode 5: Auto-Pilot (Minimum Usage)",
        short_name="Auto-Pilot",
        badge="M5 • AUTOPILOT",
        rarity="minimum_usage",
        description="Autonomous PC & project execution when you're busy. Still asks permission for important or web actions.",
        allow_mic=True,
        allow_speaker=True,
        allow_camera=False,
        allow_apps=True,
        allow_files=True,
        allow_autopilot=True,
        allow_robotics=False,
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
        allow_autopilot=True,
        allow_robotics=True,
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
            raise ValueError(f"Invalid mode {mode_id}. Valid modes are 1 through 6.")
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

    def check_capability(self, capability: str) -> Tuple[bool, str]:
        """Checks whether *capability* is permitted under the active mode."""
        m = self.current
        mapping = {
            "mic": (m.allow_mic, f"Microphone access is disabled in {m.name}. Switch to Mode 2 or higher."),
            "speaker": (m.allow_speaker, f"Speaker output is disabled in {m.name}. Switch to Mode 2 or higher."),
            "camera": (m.allow_camera, "Camera access is only permitted in Mode 6 (KAKU The Knight)."),
            "apps": (m.allow_apps, f"Opening/closing apps and PC controls are blocked in {m.name}. Switch to Mode 3 or higher."),
            "files": (m.allow_files, f"File and project access is blocked in {m.name}. Switch to Mode 4 (CSE AI/ML Studio) or Mode 5 (Auto-Pilot)."),
            "autopilot": (m.allow_autopilot, "Autonomous multi-step PC execution is only enabled in Mode 5 (Auto-Pilot)."),
            "robotics": (m.allow_robotics, "Robotics hardware controls require Mode 6 (KAKU The Knight)."),
        }
        if capability not in mapping:
            return (False, f"Unknown capability '{capability}'.")
        return mapping[capability]

    def list_modes_payload(self) -> Dict[str, object]:
        return {
            "active_mode": self.current.to_dict(),
            "modes": [MODE_SPECS[i].to_dict() for i in sorted(MODE_SPECS)],
            "privacy_rules": {
                "require_web_permission": True,
                "forbid_data_upload": True,
            },
        }
