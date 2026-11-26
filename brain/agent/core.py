"""
KAKU — Core Agent & Autonomous Reasoning Loop
Orchestrates 5+1 operational modes, strict web-permission & zero-upload privacy rules,
wake-word detection, STT/TTS, interactive disambiguation, BTech CSE (AI/ML) studio tools,
Mode 5 Auto-Pilot execution, and Mode 6 KAKU The Knight robotics suit standby.
"""

import asyncio
import difflib
import logging
import os
import re
import webbrowser
import yaml
from typing import Any, Dict, List, Optional

from brain.llm.client import OllamaClient
from brain.modes.mode_manager import MODE_SPECS, ModeManager
from brain.modes.robotics_suit import RoboticsSuitController
from brain.stt.whisper_engine import FasterWhisperEngine
from brain.tts.tts_engine import PiperTTSEngine
from brain.tools.laptop_indexer import LaptopItem
from brain.tools.project_studio import ProjectStudio
from brain.tools.system_tools import SystemTools
from brain.memory.memory_manager import MemoryManager
from brain.wake_word.detector import WakeWordDetector

logger = logging.getLogger("KakuAgent")

_NAME_PATTERNS = [
    re.compile(r"\bmy name is\s+([A-Za-z]+(?:\s+[A-Za-z]+)?)", re.IGNORECASE),
    re.compile(r"\bcall me\s+([A-Za-z]+(?:\s+[A-Za-z]+)?)", re.IGNORECASE),
    re.compile(r"\bi(?:'| a)?m\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b"),
]

_NON_NAME_WORDS = {
    "fine", "good", "great", "okay", "ok", "ready", "sorry", "sure",
    "here", "back", "done", "testing", "kaku", "jarvis", "tired", "busy",
}

_ORDINAL_MAP = {
    "1": 0, "one": 0, "first": 0, "1st": 0,
    "2": 1, "two": 1, "second": 1, "2nd": 1,
    "3": 2, "three": 2, "third": 2, "3rd": 2,
    "4": 3, "four": 3, "fourth": 3, "4th": 3,
    "5": 4, "five": 4, "fifth": 4, "5th": 4,
    "6": 5, "six": 5, "sixth": 5, "6th": 5,
}

_AFFIRMATIVE_WORDS = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "allow", "do it", "please", "go ahead", "confirm"}
_NEGATIVE_WORDS = {"no", "nope", "nah", "cancel", "stop", "deny", "never mind", "nevermind", "none", "skip"}

_ACTION_TAG_RE = re.compile(r"\[ACTION:\s*([a-zA-Z_]+)(?:\s*\|\s*([^\]]+))?\]")


class KakuAgent:
    def __init__(self, config_path: str = "config/default_config.yaml", initial_mode: Optional[int] = None):
        self.config = self._load_config(config_path)

        llm_cfg = self.config.get("llm", {})
        self.llm = OllamaClient(
            base_url=llm_cfg.get("base_url", "http://127.0.0.1:11434"),
            model=llm_cfg.get("model", "llama3.2:3b")
        )
        self.llm_temperature = llm_cfg.get("temperature", 0.6)
        self.llm_max_tokens = llm_cfg.get("max_tokens", 350)
        self.system_prompt = llm_cfg.get(
            "system_prompt",
            "You are Kaku, a witty, concise, loyal AI assistant inspired by Jarvis."
        )

        stt_cfg = self.config.get("stt", {})
        self.stt = FasterWhisperEngine(
            model_size=stt_cfg.get("model_size", "base.en"),
            device=stt_cfg.get("device", "cpu"),
            compute_type=stt_cfg.get("compute_type", "int8")
        )

        tts_cfg = self.config.get("tts", {})
        self.tts = PiperTTSEngine(
            model_path=tts_cfg.get("model_path", "models/en_US-lessac-medium.onnx"),
            speed=tts_cfg.get("speed", 1.05)
        )

        mem_cfg = self.config.get("memory", {})
        self.history_window = mem_cfg.get("history_window_turns", 8)
        self.memory = MemoryManager(
            db_path=mem_cfg.get("db_path", "data/kaku_memory.sqlite")
        )
        self.tools = SystemTools()
        self.studio = ProjectStudio()
        self.robotics = RoboticsSuitController()
        self.mode_manager = ModeManager(memory_manager=self.memory, default_mode=1)

        env_mode = os.environ.get("KAKU_INITIAL_MODE")
        chosen_mode = initial_mode if initial_mode is not None else (int(env_mode) if env_mode and env_mode.isdigit() else None)
        if chosen_mode in MODE_SPECS:
            self.mode_manager.set_mode(chosen_mode)

        ww_cfg = self.config.get("wake_word", {})
        self.wake_word = WakeWordDetector(
            model_name=ww_cfg.get("model_name", "hey_kaku"),
            threshold=ww_cfg.get("threshold", 0.5)
        )

        self.pending_clarification: Optional[Dict[str, Any]] = None
        self.last_options: List[str] = []

    def _load_config(self, path: str) -> dict:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        except Exception as e:
            logger.warning("Could not load config at %s (%s). Using defaults.", path, e)
            return {}

    def _detect_and_store_name(self, text: str) -> Optional[str]:
        for pattern in _NAME_PATTERNS:
            match = pattern.search(text)
            if match:
                name = match.group(1).strip()
                first_word = name.split()[0].lower()
                if len(name) >= 2 and first_word not in _NON_NAME_WORDS:
                    self.memory.set_user_name(name)
                    logger.info("👤 Detected user name: %s", name)
                    return name
        return None

    def _personalized_address(self, fallback: str = "sir") -> str:
        name = self.memory.get_user_name()
        return name if name else fallback

    def transcribe_safe(self, audio_bytes: bytes) -> str:
        """Safely transcribes audio bytes; blocked in Mode 1 (Text-Only Lockdown)."""
        if not self.mode_manager.can_use_mic():
            return ""
        try:
            return self.stt.transcribe_audio_bytes(audio_bytes)
        except Exception as e:
            logger.error("❌ STT transcription failed safely: %s", e)
            return ""

    def synthesize_safe(self, text: str) -> bytes:
        """Safely synthesizes speech to PCM bytes; blocked in Mode 1 (Text-Only Lockdown)."""
        if not self.mode_manager.can_use_speaker():
            return b""
        try:
            return self.tts.synthesize_to_pcm(text)
        except Exception as e:
            logger.error("❌ TTS synthesis failed safely: %s", e)
            return b""

    def _build_mode_system_prompt(self) -> str:
        """Constructs mode-aware instructions + strict web & privacy rules."""
        m = self.mode_manager.current
        privacy = (
            "\n\n[Global Security & Privacy Policy]\n"
            "- NEVER upload, transmit, or exfiltrate any local files, personal data, or PC info to the web.\n"
            "- NEVER access the web without asking explicit user permission first.\n"
            f"- Current active mode: {m.name} ({m.badge}). {m.description}\n"
        )

        if m.id == 1:
            return (
                self.system_prompt + privacy +
                "- STRICT LOCKDOWN: You have ZERO access to mic, speaker, camera, apps, files, or PC tools. Reply in concise text only."
            )
        if m.id == 2:
            return (
                self.system_prompt + privacy +
                "- VOICE CHAT ONLY: You can converse by voice and teach/answer questions. You cannot open/close apps or access files."
            )
        if m.id == 3:
            return (
                self.system_prompt + privacy +
                "- APP OPERATOR: When asked to open/close apps or adjust volume/media, emit:\n"
                "  [ACTION: open | <app name>]\n  [ACTION: close | <app name>]\n"
                "  [ACTION: volume | <0-100>]\n  [ACTION: media | <play_pause|next|prev>]\n"
                "  [ACTION: web | <query>] (always triggers permission prompt first)."
            )
        if m.id == 4:
            return (
                self.system_prompt + privacy +
                "- BTECH CSE (AI/ML) MENTOR & PROJECT STUDIO: The user is a BTech CSE AI/ML student. "
                "Help them learn CS/AI/ML concepts clearly (intuition + math/code + quick quiz checks) AND help build projects using local files.\n"
                "Available action tags (emit ONE tag cleanly when executing a file/app action):\n"
                "  [ACTION: scaffold_project | <project_name> | <ml_pipeline|pytorch_dl|fastapi_ai|dsa_practice|python>]\n"
                "  [ACTION: list_dir | <optional path>]\n"
                "  [ACTION: read_file | <path>]\n"
                "  [ACTION: find | <file query>]\n"
                "  [ACTION: open | <app, folder, or file>]\n"
                "  [ACTION: close | <app>]\n"
                "  [ACTION: web | <query>]"
            )
        if m.id == 5:
            return (
                self.system_prompt + privacy +
                "- AUTO-PILOT MODE: You can autonomously build projects, write files, and run local verification commands step-by-step.\n"
                "Available action tags (emit ONE tag at a time; you will receive [TOOL RESULT] to continue until done):\n"
                "  [ACTION: scaffold_project | <project_name> | <ml_pipeline|pytorch_dl|fastapi_ai|dsa_practice|python>]\n"
                "  [ACTION: write_file | <relative_or_full_path> | <file content>]\n"
                "  [ACTION: read_file | <path>]\n"
                "  [ACTION: list_dir | <path>]\n"
                "  [ACTION: run_cmd | <local command>]\n"
                "  [ACTION: open | <app/file/folder>]\n"
                "  [ACTION: close | <app>]\n"
                "  [ACTION: web | <query>]\n"
                "Once all steps are finished, summarize cleanly without an [ACTION:] tag."
            )
        # Mode 6
        return (
            self.system_prompt + privacy +
            "- KAKU THE KNIGHT MODE (STANDBY): You are operating as the KAKU The Knight robotics suit AI interface. "
            "Hardware bus is currently in safety-interlocked standby."
        )

    def _request_web_permission(self, target_desc: str, *, url: Optional[str] = None, query: Optional[str] = None, site: str = "google") -> str:
        """Gates EVERY web request behind explicit user approval."""
        if self.mode_manager.current.id == 1:
            return "Web access is disabled in Mode 1 (Text-Only Lockdown). Switch to Mode 2 or higher if you want to request web access."
        self.pending_clarification = {
            "type": "confirm_web",
            "url": url,
            "query": query,
            "site": site,
            "target_desc": target_desc,
        }
        self.last_options = ["Yes, allow web access", "Cancel"]
        return (
            f"Web Access Permission Required: May I {target_desc}? "
            f"Strict privacy is enforced—no local files or personal data will be uploaded. Say 'Yes' to allow or 'Cancel'."
        )

    def _open_item_with_web_gate(self, item: LaptopItem) -> str:
        if item.kind == "web":
            return self._request_web_permission(f"open {item.name} ({item.target}) in your browser", url=item.target)
        if not self.mode_manager.current.allow_files and item.kind in ("file", "folder"):
            return f"'{item.name}' is a {item.kind}. Switch to Mode 4 (CSE AI/ML Studio) or Mode 5 (Auto-Pilot) to open files and folders."
        return self.tools.open_item(item)

    def _open_with_clarification(self, query: str) -> str:
        allowed, err = self.mode_manager.check_capability("apps")
        if not allowed:
            return err

        allow_files = self.mode_manager.current.allow_files
        result = self.tools.resolve_and_open(query, allow_files=allow_files)
        status = result["status"]
        options: List[LaptopItem] = result.get("options", [])

        if status == "needs_web_permission":
            return self._request_web_permission(
                f"open {result['web_target']} in your browser",
                url=result["web_target"],
            )

        if status in ("opened", "blocked_files"):
            self.pending_clarification = None
            self.last_options = []
            return result["reply"]

        if status == "ambiguous" and options:
            self.pending_clarification = {
                "type": "disambiguate_open",
                "query": query,
                "candidates": options,
            }
            self.last_options = [f"{i}. {opt.name}" for i, opt in enumerate(options, 1)] + ["Cancel"]
            return result["reply"]

        self.pending_clarification = {
            "type": "not_found_fallback",
            "query": query,
        }
        self.last_options = [f"Ask permission to Google {query}", "Cancel"]
        return result["reply"]

    def _resolve_pending_clarification(self, user_lower: str, cleaned_text: str) -> Optional[str]:
        pending = self.pending_clarification
        if not pending:
            return None

        words = set(re.findall(r"[a-z0-9]+", user_lower))
        if user_lower in _NEGATIVE_WORDS or words & {"cancel", "nevermind", "abort", "nope", "deny"}:
            self.pending_clarification = None
            self.last_options = []
            return "Alright, cancelled."

        ptype = pending["type"]

        if ptype == "confirm_web":
            if user_lower in _AFFIRMATIVE_WORDS or words & {"yes", "yeah", "allow", "sure", "confirm", "open", "search"}:
                self.pending_clarification = None
                self.last_options = []
                if pending.get("url"):
                    webbrowser.open(pending["url"])
                    return f"Permission granted. Opening {pending['url']} in your browser."
                return self.tools.web_search(pending["query"] or "", site=pending.get("site", "google"))
            if len(words) >= 4:
                self.pending_clarification = None
                self.last_options = []
                return None
            return "Please say 'Yes' to allow web access or 'Cancel'."

        if ptype == "confirm_mode_switch":
            target_mode = pending["mode_id"]
            if user_lower in _AFFIRMATIVE_WORDS or words & {"yes", "yeah", "allow", "sure", "confirm", "activate"}:
                self.pending_clarification = None
                self.last_options = []
                spec = self.mode_manager.set_mode(target_mode)
                return f"Activated {spec.name}. {spec.description}"
            self.pending_clarification = None
            self.last_options = []
            return f"Kept {self.mode_manager.current.name}."

        if ptype == "confirm_overwrite":
            if user_lower in _AFFIRMATIVE_WORDS or words & {"yes", "yeah", "overwrite", "confirm"}:
                self.pending_clarification = None
                self.last_options = []
                _st, msg = self.studio.write_project_file(pending["path"], pending["content"], overwrite=True)
                return msg
            self.pending_clarification = None
            self.last_options = []
            return "Cancelled file overwrite."

        if ptype == "confirm_run_cmd":
            if user_lower in _AFFIRMATIVE_WORDS or words & {"yes", "yeah", "allow", "confirm", "run"}:
                cmd = pending["cmd"]
                self.pending_clarification = None
                self.last_options = []
                return self.studio.run_project_command.__wrapped__(cmd) if hasattr(self.studio.run_project_command, "__wrapped__") else self._run_approved_cmd(cmd)
            self.pending_clarification = None
            self.last_options = []
            return "Command execution cancelled."

        if any(user_lower.startswith(p) for p in ("open ", "launch ", "start ", "what time", "system status", "set volume", "lock ", "find ", "switch to mode", "mode ")):
            self.pending_clarification = None
            self.last_options = []
            return None

        if ptype == "disambiguate_open":
            candidates: List[LaptopItem] = pending["candidates"]

            if "last" in words:
                chosen = candidates[-1]
                self.pending_clarification = None
                self.last_options = []
                return self._open_item_with_web_gate(chosen)

            for token in re.findall(r"[a-z0-9]+", user_lower):
                if token in _ORDINAL_MAP:
                    idx = _ORDINAL_MAP[token]
                    if 0 <= idx < len(candidates):
                        chosen = candidates[idx]
                        self.pending_clarification = None
                        self.last_options = []
                        return self._open_item_with_web_gate(chosen)

            best_idx = -1
            best_score = 0.0
            for idx, cand in enumerate(candidates):
                cand_low = cand.name.lower()
                score = 0.95 if (user_lower in cand_low or cand_low in user_lower) else difflib.SequenceMatcher(None, user_lower, cand_low).ratio()
                if score > best_score:
                    best_score = score
                    best_idx = idx

            if best_idx >= 0 and best_score >= 0.45:
                chosen = candidates[best_idx]
                self.pending_clarification = None
                self.last_options = []
                return self._open_item_with_web_gate(chosen)

            if len(words) >= 4 or pending.get("reprompted"):
                self.pending_clarification = None
                self.last_options = []
                return None

            pending["reprompted"] = True
            opt_str = ", ".join(f"{i}. {c.name}" for i, c in enumerate(candidates, 1))
            return f"Sorry, I didn't catch which one you wanted. Please pick 1 to {len(candidates)} ({opt_str}), or say cancel."

        if ptype == "not_found_fallback":
            query = pending["query"]
            if "youtube" in words:
                self.pending_clarification = None
                return self._request_web_permission(f"search YouTube for '{query}'", query=query, site="youtube")
            if user_lower in _AFFIRMATIVE_WORDS or words & {"yes", "yeah", "google", "search", "web", "browser"}:
                self.pending_clarification = None
                return self._request_web_permission(f"search Google for '{query}'", query=query, site="google")
            self.pending_clarification = None
            self.last_options = []
            return self._open_with_clarification(cleaned_text)

        if ptype == "confirm_close":
            target = pending["target"]
            self.pending_clarification = None
            self.last_options = []
            if user_lower in _AFFIRMATIVE_WORDS or words & {"yes", "yeah", "sure", "confirm", "close"}:
                return self.tools.close_app(target)
            return f"Okay, leaving {target} open."

        if ptype == "confirm_sleep":
            self.pending_clarification = None
            self.last_options = []
            if user_lower in _AFFIRMATIVE_WORDS or words & {"yes", "yeah", "sure", "confirm", "sleep"}:
                return self.tools.sleep_pc()
            return "Sleep cancelled."

        return None

    def _run_approved_cmd(self, cmd: str) -> str:
        import subprocess
        from brain.tools.project_studio import PROJECTS_ROOT
        os.makedirs(PROJECTS_ROOT, exist_ok=True)
        try:
            proc = subprocess.run(cmd, shell=True, cwd=PROJECTS_ROOT, capture_output=True, text=True, timeout=60)
            return f"Approved command exited with {proc.returncode}:\n{(proc.stdout + proc.stderr)[:1200]}"
        except Exception as e:
            return f"Command failed: {e}"

    def _execute_action_tag(self, verb: str, raw_arg: str) -> str:
        v = verb.lower().strip()
        parts = [p.strip() for p in (raw_arg or "").split("|")]
        arg = parts[0] if parts else ""

        if v == "open" and arg:
            return self._open_with_clarification(arg)
        if v == "find" and arg:
            ok, err = self.mode_manager.check_capability("files")
            if not ok:
                return err
            hits = self.tools.find_files(arg)
            if not hits:
                return f"I searched your folders for '{arg}' and found no matching files."
            self.pending_clarification = {"type": "disambiguate_open", "query": arg, "candidates": hits[:4]}
            self.last_options = [f"{i}. {h.name}" for i, h in enumerate(hits[:4], 1)] + ["Cancel"]
            listing = ", ".join(f"{i}. {h.name} ({h.subtitle})" for i, h in enumerate(hits[:4], 1))
            return f"I found: {listing}. Which one should I open?"
        if v == "list_dir":
            ok, err = self.mode_manager.check_capability("files")
            return self.studio.list_directory(arg) if ok else err
        if v == "read_file" and arg:
            ok, err = self.mode_manager.check_capability("files")
            return self.studio.read_local_file(arg) if ok else err
        if v == "scaffold_project" and arg:
            ok, err = self.mode_manager.check_capability("files")
            if not ok:
                return err
            tpl = parts[1] if len(parts) > 1 else "ml_pipeline"
            return self.studio.scaffold_aiml_project(arg, tpl)
        if v == "write_file" and len(parts) >= 2:
            ok, err = self.mode_manager.check_capability("files")
            if not ok:
                return err
            file_path, content = parts[0], "|".join(parts[1:])
            st, msg = self.studio.write_project_file(file_path, content, overwrite=False)
            if st == "exists":
                self.pending_clarification = {"type": "confirm_overwrite", "path": file_path, "content": content}
                self.last_options = ["Yes, overwrite", "Cancel"]
            return msg
        if v == "run_cmd" and arg:
            ok, err = self.mode_manager.check_capability("autopilot")
            if not ok:
                return err
            safety, reason = self.studio.check_command_safety(arg)
            if safety == "needs_permission":
                self.pending_clarification = {"type": "confirm_run_cmd", "cmd": arg}
                self.last_options = ["Yes, run command", "Cancel"]
                return reason
            return self.studio.run_project_command(arg)
        if v == "web" and arg:
            return self._request_web_permission(f"search Google for '{arg}'", query=arg, site="google")
        if v == "youtube" and arg:
            return self._request_web_permission(f"search YouTube for '{arg}'", query=arg, site="youtube")
        if v == "close" and arg:
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                return err
            self.pending_clarification = {"type": "confirm_close", "target": arg}
            self.last_options = [f"Yes, close {arg}", "Cancel"]
            return f"Are you sure you want me to close {arg}?"
        if v == "volume":
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                return err
            try:
                return self.tools.set_volume(int(re.search(r"\d+", arg).group(0)))
            except Exception:
                return "Please specify a volume level between 0 and 100."
        if v == "media":
            ok, err = self.mode_manager.check_capability("apps")
            return self.tools.media_control(arg or "play_pause") if ok else err
        if v == "screenshot":
            ok, err = self.mode_manager.check_capability("apps")
            return self.tools.take_screenshot() if ok else err
        if v == "running_apps":
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                return err
            apps = self.tools.list_running_apps()
            if not apps:
                return "No visible application windows are currently open."
            names = ", ".join(dict.fromkeys(app["name"] for app in apps[:8]))
            return f"Currently open apps: {names}."
        return ""

    def _handle_mode_commands(self, user_lower: str) -> Optional[str]:
        if any(p in user_lower for p in ("what mode", "current mode", "active mode", "list modes", "show modes")):
            cur = self.mode_manager.current
            summary = "; ".join(f"Mode {i}: {MODE_SPECS[i].short_name}" for i in range(1, 7))
            return f"Currently in {cur.name}. {cur.description} Available modes: {summary}."

        m_match = re.search(r"(?:switch(?:\s+to)?|activate|enable|set|enter)\s+mode\s*([1-6])", user_lower)
        if not m_match:
            m_match = re.fullmatch(r"mode\s*([1-6])", user_lower)
        if m_match:
            target = int(m_match.group(1))
            if target in (5, 6) and target != self.mode_manager.active_mode_id:
                spec = MODE_SPECS[target]
                self.pending_clarification = {"type": "confirm_mode_switch", "mode_id": target}
                self.last_options = [f"Yes, activate Mode {target}", "Cancel"]
                note = "minimum usage" if target == 5 else "extremely rare robotics suit mode"
                return f"Confirm Mode Switch: {spec.name} is for {note}. Activate it?"
            spec = self.mode_manager.set_mode(target)
            return f"Switched to {spec.name}. {spec.description}"
        return None

    async def handle_user_input(self, user_text: str) -> str:
        raw_text = user_text.strip()
        cleaned_text = self.wake_word.strip_wake_phrase(raw_text)
        user_lower = cleaned_text.lower().strip()
        logger.info("[Mode %d] Processed query: '%s' (raw: '%s')", self.mode_manager.active_mode_id, cleaned_text, raw_text)

        if not user_lower:
            return f"At your service, {self._personalized_address()}."

        self._detect_and_store_name(cleaned_text)

        # 0. Pending interactive clarification (web permission, disambiguation, mode confirmation)
        if self.pending_clarification is not None:
            clarified_reply = self._resolve_pending_clarification(user_lower, cleaned_text)
            if clarified_reply is not None:
                self.memory.add_message("user", raw_text)
                self.memory.add_message("assistant", clarified_reply)
                return clarified_reply

        self.last_options = []

        # 1. Mode Inspection / Switching
        mode_reply = self._handle_mode_commands(user_lower)
        if mode_reply is not None:
            self.memory.add_message("user", raw_text)
            self.memory.add_message("assistant", mode_reply)
            return mode_reply

        reply: Optional[str] = None

        # 2. Safe Info / Mode-Gated Direct Tools
        if "what time is it" in user_lower or "current time" in user_lower or user_lower == "time":
            reply = self.tools.get_local_time()

        elif any(k in user_lower for k in ("suit status", "robotics status", "e-stop", "estop")):
            ok, err = self.mode_manager.check_capability("robotics")
            if not ok:
                reply = err
            elif "e-stop" in user_lower or "estop" in user_lower:
                reply = self.robotics.engage_estop()
            else:
                reply = self.robotics.summary_text()

        elif "lock my pc" in user_lower or "lock screen" in user_lower or "lock workstation" in user_lower or "lock laptop" in user_lower:
            ok, err = self.mode_manager.check_capability("apps")
            reply = self.tools.lock_pc() if ok else err

        elif user_lower in ("sleep", "sleep laptop", "sleep pc", "put laptop to sleep"):
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                reply = err
            else:
                self.pending_clarification = {"type": "confirm_sleep"}
                self.last_options = ["Yes, sleep", "Cancel"]
                reply = "Are you sure you want me to put this laptop to sleep?"

        elif any(k in user_lower for k in ["system status", "pc metrics", "system metrics", "battery status", "laptop status"]):
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                reply = err
            else:
                metrics = self.tools.get_system_metrics()
                reply = f"CPU is at {metrics.get('cpu_usage')}, RAM is at {metrics.get('ram_usage')}, battery: {metrics.get('battery')}."

        elif any(k in user_lower for k in ["refresh apps", "rescan laptop", "refresh index", "scan apps"]):
            ok, err = self.mode_manager.check_capability("apps")
            reply = self.tools.refresh_index() if ok else err

        elif any(k in user_lower for k in ["use my voice", "switch to my voice", "cloned voice"]):
            ok, err = self.mode_manager.check_capability("speaker")
            if not ok:
                reply = err
            else:
                res = self.tts.set_voice_mode("cloned")
                reply = "Switched to your cloned voice." if res.get("ok") else res.get("error", "Could not switch voice.")

        elif any(k in user_lower for k in ["default voice", "switch to piper", "normal voice"]):
            ok, err = self.mode_manager.check_capability("speaker")
            if not ok:
                reply = err
            else:
                self.tts.set_voice_mode("piper")
                reply = "Switched back to the default Piper voice."

        elif any(k in user_lower for k in ["clone my voice", "record my voice", "sound like me"]):
            ok, err = self.mode_manager.check_capability("mic")
            if not ok:
                reply = err
            else:
                status = self.tts.get_voice_status()
                if status["has_sample"] and status["engine_installed"]:
                    self.tts.set_voice_mode("cloned")
                    reply = "Your voice sample is already loaded and active!"
                else:
                    reply = "Click 'Record My Voice (8s)' or upload an audio clip in the Voice Identity panel on the dashboard."

        elif any(k in user_lower for k in ["what is running", "what's running", "running apps", "open windows", "list open apps"]):
            reply = self._execute_action_tag("running_apps", "")

        elif "screenshot" in user_lower or "capture screen" in user_lower:
            reply = self._execute_action_tag("screenshot", "")

        elif any(k in user_lower for k in ["pause music", "pause video", "play music", "resume music", "play pause"]) or user_lower in ("pause", "play", "resume"):
            reply = self._execute_action_tag("media", "play_pause")

        elif any(k in user_lower for k in ["next song", "next track", "skip song", "skip track"]):
            reply = self._execute_action_tag("media", "next")

        elif any(k in user_lower for k in ["previous song", "previous track", "prev track"]):
            reply = self._execute_action_tag("media", "prev")

        elif "volume" in user_lower or "mute" in user_lower or "unmute" in user_lower:
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                reply = err
            elif "unmute" in user_lower:
                reply = self.tools.set_volume(50)
            elif "mute" in user_lower:
                reply = self.tools.set_volume(0)
            elif any(k in user_lower for k in ["volume up", "increase volume", "turn up", "louder"]):
                reply = self.tools.adjust_volume(10)
            elif any(k in user_lower for k in ["volume down", "decrease volume", "turn down", "quieter", "lower volume"]):
                reply = self.tools.adjust_volume(-10)
            else:
                vol_match = re.search(r"(\d{1,3})", user_lower)
                if vol_match:
                    reply = self.tools.set_volume(int(vol_match.group(1)))

        # Web search requests -> ALWAYS ask permission first
        if reply is None:
            yt_match = re.match(r"^(?:play|search youtube for)\s+(.+?)(?:\s+on youtube)?$", user_lower)
            if yt_match and ("youtube" in user_lower or user_lower.startswith("play ")):
                reply = self._request_web_permission(f"search YouTube for '{yt_match.group(1)}'", query=yt_match.group(1), site="youtube")

        if reply is None:
            web_match = re.match(r"^(?:search google for|google|search web for|browse)\s+(.+)$", user_lower)
            if web_match:
                reply = self._request_web_permission(f"search Google for '{web_match.group(1)}'", query=web_match.group(1), site="google")

        # Mode 4/5 File & Project Studio shortcuts
        if reply is None and (user_lower.startswith("list files") or user_lower.startswith("show files") or user_lower == "my projects"):
            arg = cleaned_text.split(None, 2)[2] if len(cleaned_text.split(None, 2)) > 2 else ""
            reply = self._execute_action_tag("list_dir", arg)

        if reply is None:
            for prefix in ("read file ", "show file ", "inspect file "):
                if user_lower.startswith(prefix):
                    reply = self._execute_action_tag("read_file", cleaned_text[len(prefix):].strip())
                    break

        if reply is None:
            proj_match = re.match(r"^(?:create|scaffold|make|new)\s+(?:an?\s+)?(?:(ml|ai|aiml|pytorch|deep learning|fastapi|dsa|python)\s+)?project\s+(?:called\s+|named\s+)?(.+)$", user_lower)
            if proj_match:
                tpl = (proj_match.group(1) or "ml_pipeline").strip()
                pname = proj_match.group(2).strip()
                reply = self._execute_action_tag("scaffold_project", f"{pname} | {tpl}")

        if reply is None:
            for prefix in ("find file ", "find ", "search my laptop for ", "search laptop for ", "where is "):
                if user_lower.startswith(prefix):
                    q = cleaned_text[len(prefix):].strip()
                    if q:
                        reply = self._execute_action_tag("find", q)
                        break

        if reply is None:
            for prefix in ("close ", "quit ", "exit "):
                if user_lower.startswith(prefix):
                    target = cleaned_text[len(prefix):].strip()
                    if target:
                        reply = self._execute_action_tag("close", target)
                        break

        if reply is None:
            for prefix in ("open ", "launch ", "start ", "run "):
                if user_lower.startswith(prefix):
                    target = cleaned_text[len(prefix):].strip()
                    if target:
                        reply = self._open_with_clarification(target)
                        break

        if reply is not None:
            self.memory.add_message("user", raw_text)
            self.memory.add_message("assistant", reply)
            return reply

        # 3. LLM Reasoning Path (+ Multi-Step Auto-Pilot loop in Mode 5)
        messages = self.memory.build_context_messages(
            system_prompt=self._build_mode_system_prompt(),
            limit=self.history_window
        )
        messages.append({"role": "user", "content": cleaned_text})

        max_steps = 4 if self.mode_manager.current.allow_autopilot else 1
        final_reply = ""

        for step in range(max_steps):
            try:
                llm_out = await asyncio.wait_for(
                    self.llm.generate_response(
                        messages,
                        temperature=self.llm_temperature,
                        max_tokens=self.llm_max_tokens,
                    ),
                    timeout=35.0,
                )
            except asyncio.TimeoutError:
                logger.error("⏱️ LLM reasoning timed out.")
                final_reply = "My neural core is taking longer than expected. Please try again."
                break
            except Exception as e:
                logger.error("❌ LLM reasoning failed: %s", e)
                final_reply = "I encountered an internal error while reasoning. Please try again."
                break

            action_match = _ACTION_TAG_RE.search(llm_out)
            if not action_match:
                final_reply = llm_out
                break

            executed = self._execute_action_tag(action_match.group(1), action_match.group(2) or "")
            # Pause immediately if the tool triggered a permission or clarification prompt
            if self.pending_clarification is not None or not self.mode_manager.current.allow_autopilot:
                final_reply = executed if executed else llm_out
                break

            # Feed tool observation back to Mode 5 Auto-Pilot for next step
            messages.append({"role": "assistant", "content": llm_out})
            messages.append({"role": "user", "content": f"[TOOL RESULT]\n{executed}\nContinue or provide a concise final summary."})
            final_reply = executed

        self.memory.add_message("user", raw_text)
        self.memory.add_message("assistant", final_reply)
        return final_reply

    async def process_audio_turn(self, pcm_bytes: bytes) -> bytes:
        user_text = self.transcribe_safe(pcm_bytes)
        if not user_text:
            return b""
        reply_text = await self.handle_user_input(user_text)
        return self.synthesize_safe(reply_text)
