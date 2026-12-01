"""
KAKU — Core Agent & Autonomous Reasoning Loop
Orchestrates 7 operational modes (Modes 1-6 + Mode 7 Study Mode), file access/editing,
web-permission & zero-upload privacy rules, STT/TTS streaming, and Mode 5 safety guards.
"""

import asyncio
import difflib
import logging
import os
import re
import webbrowser
import yaml
from typing import Any, AsyncGenerator, Dict, List, Optional

from brain.llm.client import OllamaClient
from brain.modes.mode_manager import MODE_SPECS, ModeManager
from brain.modes.robotics_suit import RoboticsSuitController
from brain.stt.whisper_engine import FasterWhisperEngine
from brain.tts.tts_engine import PiperTTSEngine
from brain.tools.laptop_indexer import LaptopItem
from brain.tools.project_studio import ProjectStudio
from brain.tools.study_research import StudyResearcher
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
_SENTENCE_SPLIT_RE = re.compile(r"(?<!\d)(?<=[.!?])\s+|\n+")


class KakuAgent:
    def __init__(self, config_path: str = "config/default_config.yaml", initial_mode: Optional[int] = None):
        self.config = self._load_config(config_path)

        llm_cfg = self.config.get("llm", {})
        self.llm = OllamaClient(
            base_url=llm_cfg.get("base_url", "http://127.0.0.1:11434"),
            model=llm_cfg.get("model", "llama3.2:3b")
        )
        self.llm_temperature = llm_cfg.get("temperature", 0.55)
        self.llm_max_tokens = llm_cfg.get("max_tokens", 320)
        self.system_prompt = llm_cfg.get(
            "system_prompt",
            "You are Kaku, an intelligent, concise, loyal English AI assistant inspired by Jarvis."
        )

        stt_cfg = self.config.get("stt", {})
        vad_params = stt_cfg.get("vad_parameters", {}) or {}
        self.stt = FasterWhisperEngine(
            model_size=stt_cfg.get("model_size", "base.en"),
            device=stt_cfg.get("device", "auto"),
            compute_type=stt_cfg.get("compute_type", "float16"),
            beam_size=stt_cfg.get("beam_size", 1),
            vad_min_silence_ms=vad_params.get("min_silence_duration_ms", 180),
        )

        tts_cfg = self.config.get("tts", {})
        self.tts = PiperTTSEngine(
            model_path=tts_cfg.get("model_path", "models/en_US-lessac-medium.onnx"),
            speed=tts_cfg.get("speed", 1.08),
        )

        mem_cfg = self.config.get("memory", {})
        self.history_window = mem_cfg.get("history_window_turns", 8)
        self.memory = MemoryManager(
            db_path=mem_cfg.get("db_path", "data/kaku_memory.sqlite")
        )
        self.tools = SystemTools()
        self.studio = ProjectStudio()
        self.study = StudyResearcher()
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
        self.last_sources: List[Dict[str, str]] = []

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
        """Safely synthesizes clean spoken English PCM; blocked in Mode 1 (Text-Only Lockdown)."""
        if not self.mode_manager.can_use_speaker():
            return b""
        spoken = self._to_speech_text(text)
        if not spoken:
            return b""
        try:
            return self.tts.synthesize_to_pcm(spoken)
        except Exception as e:
            logger.error("❌ TTS synthesis failed safely: %s", e)
            return b""

    @staticmethod
    def _sanitize_reply(text: str) -> str:
        """Removes stray non-Latin/CJK artifacts while keeping readable text for chat."""
        if not text:
            return ""
        cleaned = re.sub(r"[\u4e00-\u9fff\U00010000-\U0010ffff\u2600-\u27bf]", "", text)
        return re.sub(r"[ \t]{2,}", " ", cleaned).strip()

    @staticmethod
    def _to_speech_text(text: str) -> str:
        """Converts chat text into crisp, natural spoken text for Piper TTS (strips URLs & markdown)."""
        if not text:
            return ""
        spoken = re.sub(r"https?://\S+", "", text)
        spoken = re.sub(r"```[\s\S]*?```", " code snippet shown on dashboard ", spoken)
        spoken = re.sub(r"[*_`#>\[\]]+", " ", spoken)
        spoken = re.sub(r"\s+", " ", spoken).strip()
        return spoken

    def _effective_max_tokens(self) -> int:
        if self.mode_manager.active_mode_id in (4, 5, 7):
            return max(int(self.llm_max_tokens), 520)
        return int(self.llm_max_tokens)

    def _build_mode_system_prompt(self, study_context: str = "") -> str:
        """Constructs mode-aware instructions + strict privacy & conversational quality rules."""
        m = self.mode_manager.current
        web_rule = (
            "- LIVE STUDY INTERNET: Read-only web & Wikipedia search is active for academic research in Study Mode (never upload local files)."
            if m.allow_internet
            else "- NEVER open external websites or search the browser without asking explicit user permission first."
        )
        convo_style = (
            "- STYLE: Teach clearly and thoroughly using intuition, structured steps/examples, and an optional quick check-for-understanding question at the end."
            if m.id in (4, 7)
            else "- STYLE: Speak in crisp, natural conversational English (1-3 direct sentences unless detail is requested). Answer only the latest turn without repeating past answers."
        )
        privacy = (
            "\n\n[Global Security, Privacy & Conversation Policy]\n"
            "- NEVER upload, transmit, or exfiltrate any local files, personal data, or PC info to the web.\n"
            f"{web_rule}\n"
            f"{convo_style}\n"
            "- Avoid robotic filler or emojis. Never wrap normal conversation in action tags.\n"
            f"- Current active mode: {m.name} ({m.badge}). {m.description}\n"
        )

        if m.id == 1:
            return (
                self.system_prompt + privacy +
                "- STRICT LOCKDOWN: Zero access to mic, speaker, camera, apps, files, internet, or PC tools. Reply concisely in text."
            )
        if m.id == 2:
            return (
                self.system_prompt + privacy +
                "- VOICE CONVERSATION: Natural two-way voice Q&A and discussion. You cannot open apps, access files, or run PC commands."
            )
        if m.id == 3:
            return (
                self.system_prompt + privacy +
                "- APP & FILE OPERATOR: You can launch/close apps, adjust volume/media, AND browse, search, open, or read local files and folders (modifying/creating files requires Mode 4).\n"
                "Available action tags (emit ONE tag cleanly when executing a tool):\n"
                "  [ACTION: open | <app, folder, or file>]\n"
                "  [ACTION: close | <app>]\n"
                "  [ACTION: list_dir | <optional path>]\n"
                "  [ACTION: read_file | <path>]\n"
                "  [ACTION: find | <file query>]\n"
                "  [ACTION: volume | <0-100>]\n  [ACTION: media | <play_pause|next|prev>]\n"
                "  [ACTION: web | <query>] (always triggers permission prompt first)."
            )
        if m.id == 4:
            return (
                self.system_prompt + privacy +
                "- CSE AI/ML MENTOR & FILE STUDIO: You can read AND create/edit/modify local files and scaffold BTech CSE (AI/ML) projects.\n"
                "Available action tags (emit ONE tag cleanly when executing a file/app action):\n"
                "  [ACTION: scaffold_project | <project_name> | <ml_pipeline|pytorch_dl|fastapi_ai|dsa_practice|python>]\n"
                "  [ACTION: write_file | <path> | <full content>]\n"
                "  [ACTION: edit_file | <path> | <exact old text> | <new text>]\n"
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
                "- AUTO-PILOT TASK EXECUTOR: When the user gives you a task, execute all safe steps autonomously until complete.\n"
                "- EXCEPTION & SAFETY RULE: If any step is unacceptable, destructive (deleting files/folders, modifying Windows system dirs, shutting down PC), sends local data externally, installs packages, or overwrites existing files, DO NOT run it silently—immediately ask permission and clearly state the exact reason why.\n"
                "Available action tags (emit ONE tag at a time; you will receive [TOOL RESULT] to continue until finished):\n"
                "  [ACTION: scaffold_project | <project_name> | <ml_pipeline|pytorch_dl|fastapi_ai|dsa_practice|python>]\n"
                "  [ACTION: write_file | <path> | <file content>]\n"
                "  [ACTION: edit_file | <path> | <exact old text> | <new text>]\n"
                "  [ACTION: read_file | <path>]\n"
                "  [ACTION: list_dir | <path>]\n"
                "  [ACTION: run_cmd | <local command>]\n"
                "  [ACTION: open | <app/file/folder>]\n"
                "  [ACTION: close | <app>]\n"
                "  [ACTION: web | <query>]\n"
                "Once the task is complete, give a concise summary without any [ACTION:] tag."
            )
        if m.id == 6:
            return (
                self.system_prompt + privacy +
                "- KAKU THE KNIGHT MODE (STANDBY): Robotics suit AI interface with full local tools. Hardware bus is currently in safety-interlocked standby."
            )
        # Mode 7: Study Mode (Internet Tutor)
        study_block = f"\n\n{study_context}\n" if study_context else ""
        return (
            self.system_prompt + privacy +
            "- STUDY MODE (INTERNET-ENABLED ACADEMIC TUTOR): Help the user master coursework, BTech CSE/AI/ML concepts, math, coding, and exams deeply and efficiently.\n"
            "- Use the [LIVE INTERNET STUDY SOURCES] provided below when present so your facts are accurate and up to date. You may also inspect local study files via [ACTION: read_file | <path>] or [ACTION: find | <query>].\n"
            "- Explain concepts step-by-step (Intuition -> Core Mechanism/Formula/Code -> Key Takeaway), and offer a quick practice question when helpful."
            + study_block
        )

    def _request_web_permission(self, target_desc: str, *, url: Optional[str] = None, query: Optional[str] = None, site: str = "google") -> str:
        """Gates browser opening/external web actions behind explicit user approval."""
        if self.mode_manager.current.id == 1:
            return "Web access is disabled in Mode 1 (Text-Only Lockdown). Switch to Mode 7 (Study Mode) or Mode 2+."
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
            return f"'{item.name}' is a {item.kind}. Switch to Mode 3 (App & File Operator) or higher to open files and folders."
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
        is_yes = user_lower in _AFFIRMATIVE_WORDS or bool(words & {"yes", "yeah", "yep", "allow", "sure", "confirm"})
        is_no = user_lower in _NEGATIVE_WORDS or bool(words & {"cancel", "nevermind", "abort", "nope", "deny"})

        if is_no:
            self.pending_clarification = None
            self.last_options = []
            return "Alright, cancelled."

        ptype = pending["type"]

        if ptype == "confirm_web":
            self.pending_clarification = None
            self.last_options = []
            if is_yes or bool(words & {"open", "search"}):
                if pending.get("url"):
                    webbrowser.open(pending["url"])
                    return f"Permission granted. Opening {pending['url']} in your browser."
                return self.tools.web_search(pending["query"] or "", site=pending.get("site", "google"))
            return None

        if ptype == "confirm_mode_switch":
            target_mode = pending["mode_id"]
            self.pending_clarification = None
            self.last_options = []
            if is_yes or "activate" in words:
                spec = self.mode_manager.set_mode(target_mode)
                return f"Activated {spec.name}. {spec.description}"
            return None

        if ptype == "confirm_overwrite":
            self.pending_clarification = None
            self.last_options = []
            if is_yes or "overwrite" in words:
                _st, msg = self.studio.write_project_file(pending["path"], pending["content"], overwrite=True)
                return msg
            return None

        if ptype == "confirm_run_cmd":
            cmd = pending["cmd"]
            self.pending_clarification = None
            self.last_options = []
            if is_yes or "run" in words:
                return self._run_approved_cmd(cmd)
            return None

        if any(user_lower.startswith(p) for p in ("open ", "launch ", "start ", "what time", "system status", "set volume", "lock ", "find ", "switch to mode", "mode ", "study mode")):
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

            if best_idx >= 0 and best_score >= 0.55:
                chosen = candidates[best_idx]
                self.pending_clarification = None
                self.last_options = []
                return self._open_item_with_web_gate(chosen)

            self.pending_clarification = None
            self.last_options = []
            return None

        if ptype == "not_found_fallback":
            query = pending["query"]
            self.pending_clarification = None
            self.last_options = []
            if "youtube" in words:
                return self._request_web_permission(f"search YouTube for '{query}'", query=query, site="youtube")
            if is_yes or bool(words & {"google", "search", "web", "browser"}):
                return self._request_web_permission(f"search Google for '{query}'", query=query, site="google")
            return None

        if ptype == "confirm_close":
            target = pending["target"]
            self.pending_clarification = None
            self.last_options = []
            if is_yes or "close" in words:
                return self.tools.close_app(target)
            return None

        if ptype == "confirm_sleep":
            self.pending_clarification = None
            self.last_options = []
            if is_yes or "sleep" in words:
                return self.tools.sleep_pc()
            return None

        return None

    def _run_approved_cmd(self, cmd: str) -> str:
        import subprocess
        from brain.tools.project_studio import PROJECTS_ROOT
        os.makedirs(PROJECTS_ROOT, exist_ok=True)
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=PROJECTS_ROOT,
                capture_output=True,
                text=True,
                timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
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
            ok, err = self.mode_manager.check_capability("file_write")
            if not ok:
                return err
            tpl = parts[1] if len(parts) > 1 else "ml_pipeline"
            return self.studio.scaffold_aiml_project(arg, tpl)
        if v == "write_file" and len(parts) >= 2:
            ok, err = self.mode_manager.check_capability("file_write")
            if not ok:
                return err
            file_path, content = parts[0], "|".join(parts[1:])
            st, msg = self.studio.write_project_file(file_path, content, overwrite=False)
            if st == "exists":
                self.pending_clarification = {"type": "confirm_overwrite", "path": file_path, "content": content}
                self.last_options = ["Yes, overwrite", "Cancel"]
            return msg
        if v == "edit_file" and len(parts) >= 3:
            ok, err = self.mode_manager.check_capability("file_write")
            if not ok:
                return err
            file_path, old_txt, new_txt = parts[0], parts[1], "|".join(parts[2:])
            _st, msg = self.studio.edit_project_file(file_path, old_txt, new_txt)
            return msg
        if v == "run_cmd" and arg:
            ok, err = self.mode_manager.check_capability("autopilot")
            if not ok:
                return err
            safety, reason = self.studio.check_command_safety(arg)
            if safety == "blocked":
                self.pending_clarification = None
                self.last_options = []
                return f"Task Paused — {reason} I have stopped here and did not run this command."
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
            summary = "; ".join(f"Mode {i}: {MODE_SPECS[i].short_name}" for i in sorted(MODE_SPECS))
            return f"Currently in {cur.name}. {cur.description} Available modes: {summary}."

        target: Optional[int] = None
        if any(p in user_lower for p in ("study mode", "switch to study", "enable study", "start study", "enter study")):
            target = 7
        else:
            m_match = re.search(r"(?:switch(?:\s+to)?|activate|enable|set|enter)\s+mode\s*([1-7])", user_lower)
            if not m_match:
                m_match = re.fullmatch(r"mode\s*([1-7])", user_lower)
            if m_match:
                target = int(m_match.group(1))

        if target is not None:
            if target in (5, 6) and target != self.mode_manager.active_mode_id:
                spec = MODE_SPECS[target]
                self.pending_clarification = {"type": "confirm_mode_switch", "mode_id": target}
                self.last_options = [f"Yes, activate Mode {target}", "Cancel"]
                note = "autonomous execution with safety permission checks" if target == 5 else "extremely rare robotics suit mode"
                return f"Confirm Mode Switch: {spec.name} is for {note}. Activate it?"
            spec = self.mode_manager.set_mode(target)
            return f"Switched to {spec.name}. {spec.description}"
        return None

    async def _try_fast_command(self, user_lower: str, cleaned_text: str) -> Optional[str]:
        """Handles instant deterministic tools & English shortcuts before calling LLM."""
        if any(p in user_lower for p in ("what time is it", "current time")) or user_lower == "time":
            return self.tools.get_local_time()

        if any(k in user_lower for k in ("suit status", "robotics status", "e-stop", "estop")):
            ok, err = self.mode_manager.check_capability("robotics")
            if not ok:
                return err
            if "e-stop" in user_lower or "estop" in user_lower:
                return self.robotics.engage_estop()
            return self.robotics.summary_text()

        if any(k in user_lower for k in ("lock my pc", "lock screen", "lock workstation", "lock laptop", "laptop lock", "pc lock")):
            ok, err = self.mode_manager.check_capability("apps")
            return self.tools.lock_pc() if ok else err

        if user_lower in ("sleep", "sleep laptop", "sleep pc", "put laptop to sleep"):
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                return err
            self.pending_clarification = {"type": "confirm_sleep"}
            self.last_options = ["Yes, sleep", "Cancel"]
            return "Are you sure you want me to put this laptop to sleep? Saying yes will suspend your active session."

        if any(k in user_lower for k in ("system status", "pc metrics", "system metrics", "battery status", "laptop status")):
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                return err
            metrics = self.tools.get_system_metrics()
            return f"CPU is at {metrics.get('cpu_usage')}, RAM is at {metrics.get('ram_usage')}, battery: {metrics.get('battery')}."

        if any(k in user_lower for k in ("refresh apps", "rescan laptop", "refresh index", "scan apps")):
            ok, err = self.mode_manager.check_capability("apps")
            return self.tools.refresh_index() if ok else err

        if any(k in user_lower for k in ("new topic", "clear chat", "reset chat", "forget previous")):
            self.pending_clarification = None
            self.last_options = []
            self.last_sources = []
            self.memory.start_fresh_session()
            return "Cleared our previous context. What would you like to focus on now?"

        if any(k in user_lower for k in ("what is running", "what's running", "running apps", "open windows", "list open apps")):
            return self._execute_action_tag("running_apps", "")

        if "screenshot" in user_lower or "capture screen" in user_lower:
            return self._execute_action_tag("screenshot", "")

        if any(k in user_lower for k in ("pause music", "pause video", "play music", "resume music", "play pause")) or user_lower in ("pause", "play", "resume"):
            return self._execute_action_tag("media", "play_pause")

        if any(k in user_lower for k in ("next song", "next track", "skip song", "skip track")):
            return self._execute_action_tag("media", "next")

        if any(k in user_lower for k in ("previous song", "previous track", "prev track")):
            return self._execute_action_tag("media", "prev")

        if any(k in user_lower for k in ("volume", "mute", "unmute")):
            ok, err = self.mode_manager.check_capability("apps")
            if not ok:
                return err
            if "unmute" in user_lower:
                return self.tools.set_volume(50)
            if "mute" in user_lower:
                return self.tools.set_volume(0)
            if any(k in user_lower for k in ("volume up", "increase volume", "turn up", "louder")):
                return self.tools.adjust_volume(10)
            if any(k in user_lower for k in ("volume down", "decrease volume", "turn down", "quieter", "lower volume")):
                return self.tools.adjust_volume(-10)
            vol_match = re.search(r"(\d{1,3})", user_lower)
            if vol_match:
                return self.tools.set_volume(int(vol_match.group(1)))

        yt_match = re.match(r"^(?:play|search youtube for)\s+(.+?)(?:\s+on youtube)?$", user_lower)
        if yt_match and ("youtube" in user_lower or user_lower.startswith("play ")):
            return self._request_web_permission(f"search YouTube for '{yt_match.group(1)}'", query=yt_match.group(1), site="youtube")

        if not self.mode_manager.current.allow_internet:
            web_match = re.match(r"^(?:search google for|google|search web for|browse)\s+(.+)$", user_lower)
            if web_match:
                return self._request_web_permission(f"search Google for '{web_match.group(1)}'", query=web_match.group(1), site="google")

        if user_lower.startswith("list files") or user_lower.startswith("show files") or user_lower == "my projects":
            arg = cleaned_text.split(None, 2)[2] if len(cleaned_text.split(None, 2)) > 2 else ""
            return self._execute_action_tag("list_dir", arg)

        for prefix in ("read file ", "show file ", "inspect file "):
            if user_lower.startswith(prefix):
                return self._execute_action_tag("read_file", cleaned_text[len(prefix):].strip())

        proj_match = re.match(r"^(?:create|scaffold|make|new)\s+(?:an?\s+)?(?:(ml|ai|aiml|pytorch|deep learning|fastapi|dsa|python)\s+)?project\s+(?:called\s+|named\s+)?(.+)$", user_lower)
        if proj_match:
            tpl = (proj_match.group(1) or "ml_pipeline").strip()
            pname = proj_match.group(2).strip()
            return self._execute_action_tag("scaffold_project", f"{pname} | {tpl}")

        for prefix in ("find file ", "find ", "search my laptop for ", "search laptop for ", "where is "):
            if user_lower.startswith(prefix):
                q = cleaned_text[len(prefix):].strip()
                if q:
                    return self._execute_action_tag("find", q)

        for prefix in ("close ", "quit ", "exit "):
            if user_lower.startswith(prefix):
                target = cleaned_text[len(prefix):].strip()
                if target:
                    return self._execute_action_tag("close", target)

        for prefix in ("open ", "launch ", "start ", "run "):
            if user_lower.startswith(prefix):
                target = cleaned_text[len(prefix):].strip()
                if target:
                    return self._open_with_clarification(target)

        return None

    async def _prepare_study_context(self, cleaned_text: str) -> str:
        """Runs fast live internet research in Mode 7 (Study Mode) and caches sources for UI."""
        if not self.mode_manager.current.allow_internet:
            return ""
        if not self.study.should_auto_research(cleaned_text):
            return ""
        try:
            research = await self.study.search_and_gather(cleaned_text)
            self.last_sources = list(research.get("sources") or [])
            return str(research.get("context") or "")
        except Exception as e:
            logger.warning("⚠️ Study Mode live search failed safely: %s", e)
            return ""

    async def stream_user_input(self, user_text: str) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Low-latency streaming turn processor (English-only).
        Yields {"type": "chunk", "text": ..., "lang": "english"} per sentence as tokens stream,
        followed by {"type": "done", "text": ..., "lang": "english", "options": ..., "sources": ...}.
        """
        raw_text = user_text.strip()
        cleaned_text = self.wake_word.strip_wake_phrase(raw_text)
        user_lower = cleaned_text.lower().strip()
        self.last_sources = []
        logger.info("[Mode %d] Processed query: '%s'", self.mode_manager.active_mode_id, cleaned_text)

        if not user_lower:
            greet = f"At your service, {self._personalized_address()}."
            yield {"type": "chunk", "text": greet, "lang": "english"}
            yield {"type": "done", "text": greet, "lang": "english", "options": [], "sources": []}
            return

        self._detect_and_store_name(cleaned_text)

        # 0. Pending interactive clarification
        if self.pending_clarification is not None:
            clarified_reply = self._resolve_pending_clarification(user_lower, cleaned_text)
            if clarified_reply is not None:
                self.memory.add_message("user", raw_text)
                self.memory.add_message("assistant", clarified_reply)
                yield {"type": "chunk", "text": clarified_reply, "lang": "english"}
                yield {"type": "done", "text": clarified_reply, "lang": "english", "options": list(self.last_options), "sources": []}
                return

        self.last_options = []

        # 1. Mode commands
        mode_reply = self._handle_mode_commands(user_lower)
        if mode_reply is not None:
            self.memory.add_message("user", raw_text)
            self.memory.add_message("assistant", mode_reply)
            yield {"type": "chunk", "text": mode_reply, "lang": "english"}
            yield {"type": "done", "text": mode_reply, "lang": "english", "options": list(self.last_options), "sources": []}
            return

        # 2. Fast deterministic tools
        fast_reply = await self._try_fast_command(user_lower, cleaned_text)
        if fast_reply is not None:
            self.memory.add_message("user", raw_text)
            self.memory.add_message("assistant", fast_reply)
            for part in _SENTENCE_SPLIT_RE.split(fast_reply):
                p = part.strip()
                if p:
                    yield {"type": "chunk", "text": p, "lang": "english"}
            yield {"type": "done", "text": fast_reply, "lang": "english", "options": list(self.last_options), "sources": []}
            return

        # 3. Mode 7 Study Mode live internet grounding + LLM reasoning
        study_ctx = await self._prepare_study_context(cleaned_text)
        messages = self.memory.build_context_messages(
            system_prompt=self._build_mode_system_prompt(study_context=study_ctx),
            limit=self.history_window,
        )
        messages.append({"role": "user", "content": cleaned_text})
        max_toks = self._effective_max_tokens()

        if not self.mode_manager.current.allow_autopilot:
            buf = ""
            full_chunks: List[str] = []
            holding_action = False
            try:
                async for tok in self.llm.stream_response(
                    messages,
                    temperature=self.llm_temperature,
                    max_tokens=max_toks,
                ):
                    buf += tok
                    if "[ACTION:" in buf or (buf.lstrip().startswith("[") and "]" not in buf):
                        holding_action = True
                        continue
                    if holding_action and "]" in buf:
                        break
                    # Avoid splitting numbered list markers like "1. " or "2. "
                    m_split = re.search(r"(?<!\d)([.!?]\s+|\n)", buf)
                    if m_split and m_split.end() >= 18:
                        sentence = self._sanitize_reply(buf[:m_split.start() + 1])
                        buf = buf[m_split.end():]
                        if sentence:
                            full_chunks.append(sentence)
                            yield {"type": "chunk", "text": sentence, "lang": "english"}
            except Exception as e:
                logger.error("❌ Streaming LLM failed: %s", e)
                fallback = "I am currently unable to reach my local neural core."
                yield {"type": "chunk", "text": fallback, "lang": "english"}
                yield {"type": "done", "text": fallback, "lang": "english", "options": [], "sources": list(self.last_sources)}
                return

            combined_raw = (" ".join(full_chunks) + " " + buf).strip()
            action_match = _ACTION_TAG_RE.search(combined_raw)
            if action_match:
                act_verb = action_match.group(1).lower().strip()
                act_arg = (action_match.group(2) or "").strip()
                executed = self._execute_action_tag(act_verb, act_arg)
                final_reply = self._sanitize_reply(executed if executed else _ACTION_TAG_RE.sub("", combined_raw))
                self.memory.add_message("user", raw_text)
                self.memory.add_message("assistant", final_reply)
                yield {"type": "chunk", "text": final_reply, "lang": "english"}
                yield {"type": "done", "text": final_reply, "lang": "english", "options": list(self.last_options), "sources": list(self.last_sources)}
                return

            rem = self._sanitize_reply(buf)
            if rem:
                full_chunks.append(rem)
                yield {"type": "chunk", "text": rem, "lang": "english"}
            final_reply = " ".join(full_chunks).strip() or "Ready."
            if not any(err in final_reply.lower() for err in ("unable to reach", "taking longer than expected", "internal error")):
                self.memory.add_message("user", raw_text)
                self.memory.add_message("assistant", final_reply)
            yield {"type": "done", "text": final_reply, "lang": "english", "options": list(self.last_options), "sources": list(self.last_sources)}
            return

        # Mode 5 / Mode 6 Multi-step Auto-Pilot Task Completion Loop
        final_reply = await self._run_llm_reasoning_loop(messages, max_tokens=max_toks)
        final_reply = self._sanitize_reply(final_reply)
        if not any(err in final_reply.lower() for err in ("unable to reach", "taking longer than expected", "internal error")):
            self.memory.add_message("user", raw_text)
            self.memory.add_message("assistant", final_reply)
        for part in _SENTENCE_SPLIT_RE.split(final_reply):
            p = part.strip()
            if p:
                yield {"type": "chunk", "text": p, "lang": "english"}
        yield {"type": "done", "text": final_reply, "lang": "english", "options": list(self.last_options), "sources": list(self.last_sources)}

    async def _run_llm_reasoning_loop(self, messages: List[Dict[str, str]], max_tokens: Optional[int] = None) -> str:
        max_steps = 8 if self.mode_manager.current.allow_autopilot else 1
        eff_tokens = max_tokens or self._effective_max_tokens()
        final_reply = ""

        for _step in range(max_steps):
            try:
                llm_out = await asyncio.wait_for(
                    self.llm.generate_response(
                        messages,
                        temperature=self.llm_temperature,
                        max_tokens=eff_tokens,
                    ),
                    timeout=45.0,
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

            act_verb = action_match.group(1).lower().strip()
            act_arg = (action_match.group(2) or "").strip()
            executed = self._execute_action_tag(act_verb, act_arg)

            if self.pending_clarification is not None or executed.startswith("Task Paused"):
                final_reply = executed
                break

            if not self.mode_manager.current.allow_autopilot:
                final_reply = executed if executed else llm_out
                break

            messages.append({"role": "assistant", "content": llm_out})
            messages.append({
                "role": "user",
                "content": (
                    f"[TOOL RESULT]\n{executed}\n"
                    "Continue with the next step using ONE [ACTION: ...] tag if more work remains, "
                    "or give a concise final summary if the task is complete."
                ),
            })
            final_reply = executed

        return final_reply

    async def handle_user_input(self, user_text: str) -> str:
        raw_text = user_text.strip()
        cleaned_text = self.wake_word.strip_wake_phrase(raw_text)
        user_lower = cleaned_text.lower().strip()
        self.last_sources = []
        logger.info("[Mode %d] Processed query: '%s' (raw: '%s')", self.mode_manager.active_mode_id, cleaned_text, raw_text)

        if not user_lower:
            return f"At your service, {self._personalized_address()}."

        self._detect_and_store_name(cleaned_text)

        # 0. Pending interactive clarification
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

        # 2. Safe Info / Mode-Gated Direct Tools
        reply = await self._try_fast_command(user_lower, cleaned_text)
        if reply is not None:
            self.memory.add_message("user", raw_text)
            self.memory.add_message("assistant", reply)
            return reply

        # 3. Mode 7 Study Mode live internet grounding + LLM Reasoning Path
        study_ctx = await self._prepare_study_context(cleaned_text)
        messages = self.memory.build_context_messages(
            system_prompt=self._build_mode_system_prompt(study_context=study_ctx),
            limit=self.history_window,
        )
        messages.append({"role": "user", "content": cleaned_text})

        final_reply = await self._run_llm_reasoning_loop(messages, max_tokens=self._effective_max_tokens())
        final_reply = self._sanitize_reply(final_reply)
        if not any(err in final_reply.lower() for err in ("unable to reach", "taking longer than expected", "internal error")):
            self.memory.add_message("user", raw_text)
            self.memory.add_message("assistant", final_reply)
        return final_reply

    async def process_audio_turn(self, pcm_bytes: bytes) -> bytes:
        user_text = self.transcribe_safe(pcm_bytes)
        if not user_text:
            return b""
        reply_text = await self.handle_user_input(user_text)
        return self.synthesize_safe(reply_text)
