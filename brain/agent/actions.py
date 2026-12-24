"""
KAKU — Safety-Gated Action Router & Deterministic Command Engine
Handles interactive clarifications, web permission gates, mode transitions,
workstation tools, and Project Studio file/command execution on behalf of KakuAgent.
"""

from __future__ import annotations

import base64
import difflib
import logging
import os
import re
import subprocess
import webbrowser
from typing import TYPE_CHECKING, List, Optional

from brain.agent.planner import TaskPlanner, is_multistep_builder_request
from brain.llm.catalog import describe_model
from brain.memory.date_parse import parse_due_date
from brain.memory.goals import GoalsStore, build_combined_briefing, detect_goal_intent
from brain.memory.practice import PracticeStore, parse_dsa_log_command
from brain.modes.mode_manager import MODE_SPECS
from brain.tools.laptop_indexer import LaptopItem
from brain.tools.project_studio import PROJECTS_ROOT

if TYPE_CHECKING:
    from brain.agent.core import KakuAgent

logger = logging.getLogger("KakuActions")

NAME_PATTERNS = [
    re.compile(r"\bmy name is\s+([A-Za-z]+(?:\s+[A-Za-z]+)?)", re.IGNORECASE),
    re.compile(r"\bcall me\s+([A-Za-z]+(?:\s+[A-Za-z]+)?)", re.IGNORECASE),
    re.compile(r"\bi(?:'| a)?m\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\b"),
]

NON_NAME_WORDS = {
    "fine", "good", "great", "okay", "ok", "ready", "sorry", "sure",
    "here", "back", "done", "testing", "kaku", "jarvis", "tired", "busy",
}

ORDINAL_MAP = {
    "1": 0, "one": 0, "first": 0, "1st": 0,
    "2": 1, "two": 1, "second": 1, "2nd": 1,
    "3": 2, "three": 2, "third": 2, "3rd": 2,
    "4": 3, "four": 3, "fourth": 3, "4th": 3,
    "5": 4, "five": 4, "fifth": 4, "5th": 4,
    "6": 5, "six": 5, "sixth": 5, "6th": 5,
}

AFFIRMATIVE_WORDS = {
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay",
    "allow", "do it", "please", "go ahead", "confirm",
}
NEGATIVE_WORDS = {
    "no", "nope", "nah", "cancel", "stop", "deny",
    "never mind", "nevermind", "none", "skip",
}

_NEW_INTENT_PREFIXES = (
    "open ", "launch ", "start ", "what time", "system status",
    "set volume", "lock ", "find ", "switch to mode", "mode ", "study mode",
)

_CHAIN_SPLIT_RE = re.compile(r"(?:,\s*then\s+|\s+and\s+then\s+)", re.IGNORECASE)
_CHAIN_WRITE_RE = re.compile(r"\b(write|save|edit|modify|delete|remove|overwrite|rename|run|exec|scaffold|create)\b", re.IGNORECASE)
_CHAIN_SAFE_START_RE = re.compile(r"^(?:open|launch|find|show|system status|time|what time)\b", re.IGNORECASE)


def split_action_chain(text: str) -> List[str]:
    """Splits explicit ', then ' / ' and then ' action chains (2..4 short steps)."""
    raw = (text or "").strip().rstrip(".!")
    parts = [p.strip() for p in _CHAIN_SPLIT_RE.split(raw) if p.strip()]
    if 2 <= len(parts) <= 4 and _CHAIN_SAFE_START_RE.match(parts[0]):
        return parts
    return []


class ActionRouter:
    """Executes deterministic tools, permission gates, and action tags for a KakuAgent."""

    def __init__(self, agent: "KakuAgent"):
        self.agent = agent

    def _clear_pending(self) -> None:
        self.agent.pending_clarification = None
        self.agent.last_options = []

    def detect_and_store_name(self, text: str) -> Optional[str]:
        for pattern in NAME_PATTERNS:
            match = pattern.search(text)
            if match:
                name = match.group(1).strip()
                first_word = name.split()[0].lower()
                if len(name) >= 2 and first_word not in NON_NAME_WORDS:
                    self.agent.memory.set_user_name(name)
                    logger.info("Detected user name: %s", name)
                    return name
        return None

    def request_web_permission(
        self,
        target_desc: str,
        *,
        url: Optional[str] = None,
        query: Optional[str] = None,
        site: str = "google",
    ) -> str:
        """Gates external browser launches behind explicit user authorization."""
        if self.agent.mode_manager.current.id == 1:
            return "External web requests are disabled in Mode 1 (Lockdown). Switch to Mode 3 (Scholar) or Mode 2 (Assistant)."
        self.agent.pending_clarification = {
            "type": "confirm_web",
            "url": url,
            "query": query,
            "site": site,
            "target_desc": target_desc,
        }
        self.agent.last_options = ["Yes, allow web access", "Cancel"]
        return (
            f"Web Access Permission Required: May I {target_desc}? "
            "Strict privacy is enforced—no local files or personal data will be uploaded. Say 'Yes' to allow or 'Cancel'."
        )

    def open_item_with_web_gate(self, item: LaptopItem) -> str:
        if item.kind == "web":
            return self.request_web_permission(
                f"open {item.name} ({item.target}) in your browser",
                url=item.target,
            )
        if not self.agent.mode_manager.current.allow_files and item.kind in ("file", "folder"):
            return f"'{item.name}' is a {item.kind}. Switch to Mode 2 (Assistant) or higher to open files and folders."
        return self.agent.tools.open_item(item)

    def open_with_clarification(self, query: str) -> str:
        allowed, err = self.agent.mode_manager.check_capability("apps")
        if not allowed:
            return err

        allow_files = self.agent.mode_manager.current.allow_files
        result = self.agent.tools.resolve_and_open(query, allow_files=allow_files)
        status = result["status"]
        options: List[LaptopItem] = result.get("options", [])

        if status == "needs_web_permission":
            return self.request_web_permission(
                f"open {result['web_target']} in your browser",
                url=result["web_target"],
            )

        if status in ("opened", "blocked_files"):
            self._clear_pending()
            return result["reply"]

        if status == "ambiguous" and options:
            self.agent.pending_clarification = {
                "type": "disambiguate_open",
                "query": query,
                "candidates": options,
            }
            self.agent.last_options = [f"{i}. {opt.name}" for i, opt in enumerate(options, 1)] + ["Cancel"]
            return result["reply"]

        self.agent.pending_clarification = {
            "type": "not_found_fallback",
            "query": query,
        }
        self.agent.last_options = [f"Ask permission to Google {query}", "Cancel"]
        return result["reply"]

    def resolve_pending_clarification(self, user_lower: str) -> Optional[str]:
        pending = self.agent.pending_clarification
        if not pending:
            return None

        words = set(re.findall(r"[a-z0-9]+", user_lower))
        is_yes = user_lower in AFFIRMATIVE_WORDS or bool(words & {"yes", "yeah", "yep", "allow", "sure", "confirm"})
        is_no = user_lower in NEGATIVE_WORDS or bool(words & {"cancel", "nevermind", "abort", "nope", "deny"})

        if is_no:
            self._clear_pending()
            return "Alright, cancelled."

        ptype = pending["type"]

        if ptype == "confirm_web":
            self._clear_pending()
            if is_yes or bool(words & {"open", "search"}):
                url = str(pending.get("url") or "").strip()
                if url:
                    if not url.lower().startswith(("http://", "https://")):
                        return "Refused to open a non-HTTP URL for security."
                    webbrowser.open(url)
                    return f"Permission granted. Opening {url} in your browser."
                return self.agent.tools.web_search(pending["query"] or "", site=pending.get("site", "google"))
            return None

        if ptype == "confirm_mode_switch":
            target_mode = pending["mode_id"]
            self._clear_pending()
            if is_yes or "activate" in words:
                spec = self.agent.mode_manager.set_mode(target_mode)
                return f"Activated {spec.name}. {spec.description}"
            return None

        if ptype == "confirm_overwrite":
            self._clear_pending()
            if is_yes or "overwrite" in words:
                ok, err = self.agent.mode_manager.check_capability("file_write")
                if not ok:
                    return err
                _st, msg = self.agent.studio.write_project_file(
                    pending["path"], pending["content"], overwrite=True
                )
                return msg
            return None

        if ptype == "confirm_run_cmd":
            cmd = pending["cmd"]
            self._clear_pending()
            if is_yes or "run" in words:
                ok, err = self.agent.mode_manager.check_capability("autopilot")
                if not ok:
                    return err
                return self.run_approved_cmd(cmd)
            return None

        if any(user_lower.startswith(p) for p in _NEW_INTENT_PREFIXES):
            self._clear_pending()
            return None

        if ptype == "disambiguate_open":
            candidates: List[LaptopItem] = pending["candidates"]

            if "last" in words:
                chosen = candidates[-1]
                self._clear_pending()
                return self.open_item_with_web_gate(chosen)

            for token in re.findall(r"[a-z0-9]+", user_lower):
                if token in ORDINAL_MAP:
                    idx = ORDINAL_MAP[token]
                    if 0 <= idx < len(candidates):
                        chosen = candidates[idx]
                        self._clear_pending()
                        return self.open_item_with_web_gate(chosen)

            best_idx = -1
            best_score = 0.0
            for idx, cand in enumerate(candidates):
                cand_low = cand.name.lower()
                score = (
                    0.95
                    if (user_lower in cand_low or cand_low in user_lower)
                    else difflib.SequenceMatcher(None, user_lower, cand_low).ratio()
                )
                if score > best_score:
                    best_score = score
                    best_idx = idx

            if best_idx >= 0 and best_score >= 0.55:
                chosen = candidates[best_idx]
                self._clear_pending()
                return self.open_item_with_web_gate(chosen)

            self._clear_pending()
            return None

        if ptype == "not_found_fallback":
            query = pending["query"]
            self._clear_pending()
            if "youtube" in words:
                return self.request_web_permission(
                    f"search YouTube for '{query}'", query=query, site="youtube"
                )
            if is_yes or bool(words & {"google", "search", "web", "browser"}):
                return self.request_web_permission(
                    f"search Google for '{query}'", query=query, site="google"
                )
            return None

        if ptype == "confirm_close":
            target = pending["target"]
            self._clear_pending()
            if is_yes or "close" in words:
                ok, err = self.agent.mode_manager.check_capability("apps")
                if not ok:
                    return err
                return self.agent.tools.close_app(target)
            return None

        if ptype == "confirm_sleep":
            self._clear_pending()
            if is_yes or "sleep" in words:
                return self.agent.tools.sleep_pc()
            return None

        if ptype == "confirm_goal":
            self._clear_pending()
            if is_yes or "add" in words or "save" in words or "track" in words:
                store = getattr(self.agent, "goals", None) or GoalsStore(self.agent.memory)
                self.agent.goals = store
                g = store.add_goal(
                    pending["text"],
                    due_at=pending.get("due_at"),
                    linked_project=pending.get("linked_project") or None,
                )
                extra = f" (project: {g['linked_project']})" if g.get("linked_project") else ""
                due_note = f", due {g['due_at']}" if g.get("due_at") else ""
                return f"Goal saved: '{g['text']}'{extra}{due_note}."
            return None

        if ptype == "clarify_goal_due":
            if "no due" in user_lower or "skip" in user_lower:
                due_at = None
            else:
                parsed = parse_due_date(user_lower)
                if parsed["status"] == "ambiguous":
                    return parsed["clarify"]
                due_at = parsed["due_at"]
                if not due_at:
                    return "Please specify a clear time like 'at 5pm', 'in 2 hours', 'tomorrow at 9am', or say 'no due date'."
            self.agent.pending_clarification = {
                "type": "confirm_goal",
                "text": pending["text"],
                "linked_project": pending.get("linked_project") or "",
                "due_at": due_at,
            }
            self.agent.last_options = ["Yes, add goal", "Cancel"]
            due_hint = f" (due {due_at.replace('T', ' ')[:16]} UTC)" if due_at else ""
            return f"Add '{pending['text']}'{due_hint} as a goal? (y/n)"

        if ptype == "confirm_plan":
            planner = getattr(self.agent, "planner", None) or TaskPlanner(self.agent.memory)
            self.agent.planner = planner
            plan_id = pending["plan_id"]
            self._clear_pending()
            if is_yes or "approve" in words or "start" in words:
                plan = planner.approve_plan(plan_id)
                if not plan:
                    return "Plan no longer exists."
                return (
                    f"Plan `{plan_id}` approved. Open **Inspector → Memory → Plans** to run/resume one step at a time, "
                    f"or say `run next step` for step {plan['current_step'] + 1}."
                )
            return None

        return None

    @staticmethod
    def run_approved_cmd(cmd: str) -> str:
        os.makedirs(PROJECTS_ROOT, exist_ok=True)
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=PROJECTS_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return f"Approved command exited with {proc.returncode}:\n{(proc.stdout + proc.stderr)[:1200]}"
        except Exception as exc:
            return f"Command failed: {exc}"

    def execute_action_chain(self, steps: List[str]) -> str:
        """
        Executes a short sequence of safe actions strictly within the active mode's
        capability matrix. Stops and requests confirmation on any write/delete/run step.
        """
        mm = self.agent.mode_manager
        results: List[str] = []
        last_file_hint = ""
        for idx, raw_step in enumerate(steps, 1):
            step = raw_step.strip()
            low = step.lower()
            if _CHAIN_WRITE_RE.search(low):
                self.agent.pending_clarification = None
                results.append(
                    f"Step {idx} paused ('{step}'): write/delete/execute actions require explicit confirmation."
                )
                break
            if "canvas" in low:
                ok, err = mm.check_capability("files")
                if not ok:
                    results.append(f"Step {idx} blocked: {err}")
                    break
                target_label = last_file_hint or "selected file"
                results.append(f"Step {idx}: Ready to open {target_label} in Canvas (click Canvas in Inspector → Files).")
                continue
            if low in ("time", "what time", "what time is it"):
                results.append(f"Step {idx}: {self.agent.tools.get_local_time()}")
                continue
            if "system status" in low:
                ok, err = mm.check_capability("apps")
                if not ok:
                    results.append(f"Step {idx} blocked: {err}")
                    break
                metrics = self.agent.tools.get_system_metrics()
                results.append(f"Step {idx}: CPU {metrics.get('cpu_usage')}, RAM {metrics.get('ram_usage')}.")
                continue
            m_find = re.match(r"^find\s+(?:file\s+)?(.+)$", step, re.IGNORECASE)
            if m_find:
                ok, err = mm.check_capability("files")
                if not ok:
                    results.append(f"Step {idx} blocked: {err}")
                    break
                q = m_find.group(1).strip()
                last_file_hint = q
                hits = self.agent.tools.find_files(q)
                results.append(
                    f"Step {idx}: Found {len(hits)} match(es) for '{q}'."
                    if hits
                    else f"Step {idx}: No matches found for '{q}'."
                )
                continue
            m_open = re.match(r"^(?:open|launch)\s+(?:file\s+)?(.+)$", step, re.IGNORECASE)
            if m_open:
                target = m_open.group(1).strip()
                if "file " in low:
                    ok, err = mm.check_capability("files")
                    if not ok:
                        results.append(f"Step {idx} blocked: {err}")
                        break
                    last_file_hint = target
                    results.append(f"Step {idx}: Opened file lookup for '{target}'.")
                else:
                    ok, err = mm.check_capability("apps")
                    if not ok:
                        results.append(f"Step {idx} blocked: {err}")
                        break
                    msg = self.open_with_clarification(target)
                    results.append(f"Step {idx}: {msg}")
                    if self.agent.pending_clarification is not None:
                        break
                continue
            results.append(f"Step {idx}: Skipped unsupported chain action '{step}'.")
        return "\n".join(results)

    def execute_action_tag(self, verb: str, raw_arg: str) -> str:
        v = verb.lower().strip()
        parts = [p.strip() for p in (raw_arg or "").split("|")]
        arg = parts[0] if parts else ""
        mm = self.agent.mode_manager

        if v == "open" and arg:
            return self.open_with_clarification(arg)
        if v == "find" and arg:
            ok, err = mm.check_capability("files")
            if not ok:
                return err
            hits = self.agent.tools.find_files(arg)
            if not hits:
                return f"I searched your folders for '{arg}' and found no matching files."
            self.agent.pending_clarification = {
                "type": "disambiguate_open",
                "query": arg,
                "candidates": hits[:4],
            }
            self.agent.last_options = [f"{i}. {h.name}" for i, h in enumerate(hits[:4], 1)] + ["Cancel"]
            listing = ", ".join(f"{i}. {h.name} ({h.subtitle})" for i, h in enumerate(hits[:4], 1))
            return f"I found: {listing}. Which one should I open?"
        if v == "list_dir":
            ok, err = mm.check_capability("files")
            return self.agent.studio.list_directory(arg) if ok else err
        if v == "read_file" and arg:
            ok, err = mm.check_capability("files")
            return self.agent.studio.read_local_file(arg) if ok else err
        if v == "scaffold_project" and arg:
            ok, err = mm.check_capability("file_write")
            if not ok:
                return err
            tpl = parts[1] if len(parts) > 1 else "ml_pipeline"
            return self.agent.studio.scaffold_aiml_project(arg, tpl)
        if v == "write_file" and len(parts) >= 2:
            ok, err = mm.check_capability("file_write")
            if not ok:
                return err
            file_path, content = parts[0], "|".join(parts[1:])
            st, msg = self.agent.studio.write_project_file(file_path, content, overwrite=False)
            if st == "exists":
                self.agent.pending_clarification = {
                    "type": "confirm_overwrite",
                    "path": file_path,
                    "content": content,
                }
                self.agent.last_options = ["Yes, overwrite", "Cancel"]
            return msg
        if v == "edit_file" and len(parts) >= 3:
            ok, err = mm.check_capability("file_write")
            if not ok:
                return err
            file_path, old_txt, new_txt = parts[0], parts[1], "|".join(parts[2:])
            _st, msg = self.agent.studio.edit_project_file(file_path, old_txt, new_txt)
            return msg
        if v == "run_cmd" and arg:
            ok, err = mm.check_capability("autopilot")
            if not ok:
                return err
            safety, reason = self.agent.studio.check_command_safety(arg)
            if safety == "blocked":
                self._clear_pending()
                return f"Task Paused — {reason} I have stopped here and did not run this command."
            if safety == "needs_permission":
                self.agent.pending_clarification = {"type": "confirm_run_cmd", "cmd": arg}
                self.agent.last_options = ["Yes, run command", "Cancel"]
                return reason
            return self.agent.studio.run_project_command(arg)
        if v == "web" and arg:
            return self.request_web_permission(f"search Google for '{arg}'", query=arg, site="google")
        if v == "youtube" and arg:
            return self.request_web_permission(f"search YouTube for '{arg}'", query=arg, site="youtube")
        if v == "close" and arg:
            ok, err = mm.check_capability("apps")
            if not ok:
                return err
            self.agent.pending_clarification = {"type": "confirm_close", "target": arg}
            self.agent.last_options = [f"Yes, close {arg}", "Cancel"]
            return f"Are you sure you want me to close {arg}?"
        if v == "volume":
            ok, err = mm.check_capability("apps")
            if not ok:
                return err
            try:
                vol_match = re.search(r"\d+", arg)
                if not vol_match:
                    raise ValueError("No numeric volume found")
                return self.agent.tools.set_volume(int(vol_match.group(0)))
            except Exception:
                return "Please specify a volume level between 0 and 100."
        if v == "media":
            ok, err = mm.check_capability("apps")
            return self.agent.tools.media_control(arg or "play_pause") if ok else err
        if v == "screenshot":
            ok, err = mm.check_capability("apps")
            return self.agent.tools.take_screenshot() if ok else err
        if v == "running_apps":
            ok, err = mm.check_capability("apps")
            if not ok:
                return err
            apps = self.agent.tools.list_running_apps()
            if not apps:
                return "No visible application windows are currently open."
            names = ", ".join(dict.fromkeys(app["name"] for app in apps[:8]))
            return f"Currently open apps: {names}."
        return ""

    async def execute_async_action(self, verb: str, raw_arg: str, fallback_prompt: str) -> str:
        """Executes actions requiring async multimodal inspection, falling back to sync tools."""
        v = verb.lower().strip()
        if v == "inspect_media":
            ok, err = self.agent.mode_manager.check_capability("multimodal")
            if not ok:
                return err
            parts = [p.strip() for p in (raw_arg or "").split("|")]
            media_path = parts[0] if parts else ""
            question = "|".join(parts[1:]).strip() if len(parts) > 1 else fallback_prompt
            resolved = self.agent.studio.resolve_path(media_path)
            if not self.agent.studio._is_safe_path(resolved):
                return "Access to Windows system directories is restricted."
            if not os.path.isfile(resolved):
                return f"Media file not found: {resolved}"
            try:
                with open(resolved, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
                return await self.agent.analyze_media(
                    b64, prompt=question, media_label=os.path.basename(resolved)
                )
            except Exception as exc:
                return f"Failed to inspect media file: {exc}"
        return self.execute_action_tag(verb, raw_arg)

    def handle_mode_commands(self, user_lower: str) -> Optional[str]:
        mm = self.agent.mode_manager
        if any(p in user_lower for p in ("what mode", "current mode", "active mode", "list modes", "show modes")):
            cur = mm.current
            eff = mm.get_model_for_mode(cur.id)
            summary = "; ".join(f"Mode {i}: {MODE_SPECS[i].short_name}" for i in sorted(MODE_SPECS))
            return f"Currently in {cur.name} (Engine: {eff}). {cur.description} Available modes: {summary}."

        # Hands-free per-mode model switching (e.g. 'use deepseek', 'switch model to qwen coder', 'reset model')
        if user_lower in ("reset model", "default model", "use default model", "reset mode model"):
            eff = mm.set_mode_model(mm.active_mode_id, "")
            info = describe_model(eff)
            return f"Reset Mode {mm.active_mode_id} ({mm.current.short_name}) back to default model {eff}. {info.get('how_it_helps', '')}"

        model_match = re.match(
            r"^(?:switch|change|set)\s+(?:the\s+)?model\s+(?:to\s+)?(.+)$|^use\s+(llama|gemma|deepseek|qwen[\s\-]?(?:2\.5[\s\-]?coder|coder|3\.5|35)?)(?:\s+model)?$",
            user_lower,
        )
        if model_match:
            raw_m = (model_match.group(1) or model_match.group(2) or "").strip()
            alias_map = (
                ("coder", "qwen2.5-coder:7b"),
                ("qwen2.5", "qwen2.5-coder:7b"),
                ("deepseek", "deepseek-r1:8b"),
                ("r1", "deepseek-r1:8b"),
                ("gemma", "gemma4:e4b"),
                ("llama", "llama3.2:3b"),
                ("qwen3.5", "qwen3.5:9b"),
                ("qwen 3.5", "qwen3.5:9b"),
                ("qwen", "qwen3.5:9b"),
            )
            chosen_m = next((target_m for key, target_m in alias_map if key in raw_m), None)
            if chosen_m:
                eff = mm.set_mode_model(mm.active_mode_id, chosen_m)
                info = describe_model(eff)
                return (
                    f"Switched Mode {mm.active_mode_id} ({mm.current.short_name}) to {eff} "
                    f"({info.get('role', 'Local LLM')}). {info.get('how_it_helps', '')}"
                )

        target: Optional[int] = None
        if any(p in user_lower for p in (
            "lockdown mode", "silent mode", "text only mode", "switch to lockdown",
        )):
            target = 1
        elif any(p in user_lower for p in (
            "assistant mode", "voice mode", "operator mode", "switch to assistant", "switch to voice",
        )):
            target = 2
        elif any(p in user_lower for p in (
            "study mode", "scholar mode", "switch to study", "enable study", "start study", "enter study",
            "multimodal mode", "perception mode", "gemma mode", "vision lab", "audio lab", "switch to multimodal",
            "reasoning mode", "oracle mode", "deep reasoning", "deepseek mode", "switch to reasoning", "switch to scholar",
        )):
            target = 3
        elif any(p in user_lower for p in (
            "builder mode", "code studio", "coding mode", "engineering mode", "switch to builder",
            "autopilot mode", "auto-pilot mode", "sentinel mode", "switch to autopilot",
        )):
            target = 4
        else:
            m_match = re.search(r"(?:switch(?:\s+to)?|activate|enable|set|enter)\s+mode\s*([1-4])", user_lower)
            if not m_match:
                m_match = re.fullmatch(r"mode\s*([1-4])", user_lower)
            if m_match:
                target = int(m_match.group(1))

        if target is not None:
            if target == 4 and target != mm.active_mode_id:
                spec = MODE_SPECS[target]
                self.agent.pending_clarification = {"type": "confirm_mode_switch", "mode_id": target}
                self.agent.last_options = ["Yes, activate Mode 4", "Cancel"]
                return f"Confirm Mode Switch: {spec.name} enables file editing and safety-gated autonomous execution. Activate it?"
            self._clear_pending()
            spec = mm.set_mode(target)
            return f"Switched to {spec.name} (Engine: {spec.primary_model}). {spec.description}"
        return None

    async def try_fast_command(self, user_lower: str, cleaned_text: str) -> Optional[str]:
        """Handles instant deterministic tools & English shortcuts before calling the LLM."""
        mm = self.agent.mode_manager

        if any(p in user_lower for p in ("what time is it", "current time")) or user_lower == "time":
            return self.agent.tools.get_local_time()

        goal_intent = detect_goal_intent(cleaned_text)
        if goal_intent:
            parsed_due = parse_due_date(cleaned_text)
            if parsed_due["status"] == "ambiguous":
                self.agent.pending_clarification = {
                    "type": "clarify_goal_due",
                    "text": goal_intent["text"],
                    "linked_project": goal_intent["linked_project"],
                }
                self.agent.last_options = ["No due date", "Tomorrow at 9am", "Cancel"]
                return f"{parsed_due['clarify']} (For goal: '{goal_intent['text']}')"
            due_at = parsed_due["due_at"]
            self.agent.pending_clarification = {
                "type": "confirm_goal",
                "text": goal_intent["text"],
                "linked_project": goal_intent["linked_project"],
                "due_at": due_at,
            }
            self.agent.last_options = ["Yes, add goal", "Cancel"]
            proj_hint = f" [project: {goal_intent['linked_project']}]" if goal_intent["linked_project"] else ""
            due_hint = f" (due {due_at.replace('T', ' ')[:16]} UTC)" if due_at else ""
            return f"Add '{goal_intent['text']}'{proj_hint}{due_hint} as a goal? (y/n)"

        rem_match = re.match(r"^(?:remember\s+that|remember:|save\s+(?:a\s+)?memory:?)\s+(.+)$", cleaned_text, re.IGNORECASE)
        if rem_match:
            fact = rem_match.group(1).strip().rstrip(".")
            if len(fact) >= 3:
                if "=" in fact:
                    k, v = fact.split("=", 1)
                    key = re.sub(r"[^a-z0-9_]+", "_", k.strip().lower()).strip("_")[:40] or "note"
                    val = v.strip()[:300]
                else:
                    slug = re.sub(r"[^a-z0-9]+", "_", fact.lower()).strip("_")[:28] or "fact"
                    key = f"note_{slug}"
                    val = fact[:300]
                self.agent.memory.set_preference(key, val)
                return f"Remembered: {val}"

        if any(k in user_lower for k in ("lock my pc", "lock screen", "lock workstation", "lock laptop", "laptop lock", "pc lock")):
            ok, err = mm.check_capability("apps")
            return self.agent.tools.lock_pc() if ok else err

        if user_lower in ("sleep", "sleep laptop", "sleep pc", "put laptop to sleep"):
            ok, err = mm.check_capability("apps")
            if not ok:
                return err
            self.agent.pending_clarification = {"type": "confirm_sleep"}
            self.agent.last_options = ["Yes, sleep", "Cancel"]
            return "Are you sure you want me to put this workstation to sleep? Saying yes will suspend your active session."

        if any(k in user_lower for k in ("system status", "pc metrics", "system metrics", "battery status", "laptop status")):
            ok, err = mm.check_capability("apps")
            if not ok:
                return err
            metrics = self.agent.tools.get_system_metrics()
            return f"CPU is at {metrics.get('cpu_usage')}, RAM is at {metrics.get('ram_usage')}, battery: {metrics.get('battery')}."

        if any(k in user_lower for k in ("refresh apps", "rescan laptop", "refresh index", "scan apps")):
            ok, err = mm.check_capability("apps")
            return self.agent.tools.refresh_index() if ok else err

        stripped_brief = user_lower.rstrip(" .!?")
        if stripped_brief in (
            "brief",
            "/brief",
            "brief me",
            "give me my briefing",
            "my briefing",
            "goals brief",
            "show goals brief",
            "daily brief",
            "read my brief",
        ):
            store = getattr(self.agent, "goals", None) or GoalsStore(self.agent.memory)
            self.agent.goals = store
            return (
                build_combined_briefing(self.agent.memory, store)
                or "No overdue, upcoming, or stale goals or calendar events right now."
            )

        if user_lower in ("/weak-areas", "weak areas", "weak-areas", "show weak areas"):
            practice = getattr(self.agent, "practice", None) or PracticeStore(self.agent.memory)
            self.agent.practice = practice
            return practice.format_weak_areas_text()

        dsa_entry = parse_dsa_log_command(cleaned_text)
        if dsa_entry:
            practice = getattr(self.agent, "practice", None) or PracticeStore(self.agent.memory)
            self.agent.practice = practice
            rec = practice.log_dsa(**dsa_entry)
            return f"Logged DSA practice: **{rec['topic']}** ({rec['difficulty']}, {rec['outcome']}). View in Inspector → Memory or run `/weak-areas`."

        # Sequential action chains within active mode permissions (never bypasses write/delete gates)
        chain_steps = split_action_chain(cleaned_text)
        if chain_steps and not (mm.current.allow_autopilot and is_multistep_builder_request(cleaned_text)):
            return self.execute_action_chain(chain_steps)

        # Mode 4 (Builder): Propose editable, resumable plan -> confirm -> execute before editing files
        if mm.current.allow_autopilot and is_multistep_builder_request(cleaned_text):
            planner = getattr(self.agent, "planner", None) or TaskPlanner(self.agent.memory)
            self.agent.planner = planner
            plan = planner.create_plan(cleaned_text, mode_id=mm.active_mode_id)
            self.agent.pending_clarification = {"type": "confirm_plan", "plan_id": plan["id"]}
            self.agent.last_options = ["Approve plan", "Cancel"]
            return TaskPlanner.format_plan_markdown(plan)

        if any(k in user_lower for k in ("new topic", "clear chat", "reset chat", "forget previous")):
            self._clear_pending()
            self.agent.last_sources = []
            self.agent.last_thinking = ""
            self.agent.memory.start_fresh_session()
            return "Context cleared cleanly. How may I assist you next?"

        if any(k in user_lower for k in ("what is running", "what's running", "running apps", "open windows", "list open apps")):
            return self.execute_action_tag("running_apps", "")

        if "screenshot" in user_lower or "capture screen" in user_lower:
            return self.execute_action_tag("screenshot", "")

        if any(k in user_lower for k in ("pause music", "pause video", "play music", "resume music", "play pause")) or user_lower in ("pause", "play", "resume"):
            return self.execute_action_tag("media", "play_pause")

        if any(k in user_lower for k in ("next song", "next track", "skip song", "skip track")):
            return self.execute_action_tag("media", "next")

        if any(k in user_lower for k in ("previous song", "previous track", "prev track")):
            return self.execute_action_tag("media", "prev")

        if any(k in user_lower for k in ("volume", "mute", "unmute")):
            ok, err = mm.check_capability("apps")
            if not ok:
                return err
            if "unmute" in user_lower:
                return self.agent.tools.set_volume(50)
            if "mute" in user_lower:
                return self.agent.tools.set_volume(0)
            if any(k in user_lower for k in ("volume up", "increase volume", "turn up", "louder")):
                return self.agent.tools.adjust_volume(10)
            if any(k in user_lower for k in ("volume down", "decrease volume", "turn down", "quieter", "lower volume")):
                return self.agent.tools.adjust_volume(-10)
            vol_match = re.search(r"(\d{1,3})", user_lower)
            if vol_match:
                return self.agent.tools.set_volume(int(vol_match.group(1)))

        yt_match = re.match(r"^(?:play|search youtube for)\s+(.+?)(?:\s+on youtube)?$", user_lower)
        if yt_match and ("youtube" in user_lower or user_lower.startswith("play ")):
            return self.request_web_permission(
                f"search YouTube for '{yt_match.group(1)}'",
                query=yt_match.group(1),
                site="youtube",
            )

        if not mm.current.allow_internet:
            web_match = re.match(r"^(?:search google for|google|search web for|browse)\s+(.+)$", user_lower)
            if web_match:
                return self.request_web_permission(
                    f"search Google for '{web_match.group(1)}'",
                    query=web_match.group(1),
                    site="google",
                )

        if user_lower.startswith("list files") or user_lower.startswith("show files") or user_lower == "my projects":
            arg = cleaned_text.split(None, 2)[2] if len(cleaned_text.split(None, 2)) > 2 else ""
            return self.execute_action_tag("list_dir", arg)

        for prefix in ("read file ", "show file ", "inspect file "):
            if user_lower.startswith(prefix):
                return self.execute_action_tag("read_file", cleaned_text[len(prefix):].strip())

        proj_match = re.match(
            r"^(?:create|scaffold|make|new)\s+(?:an?\s+)?(?:(ml|ai|aiml|pytorch|deep learning|fastapi|dsa|python)\s+)?project\s+(?:called\s+|named\s+)?(.+)$",
            user_lower,
        )
        if proj_match:
            tpl = (proj_match.group(1) or "ml_pipeline").strip()
            pname = proj_match.group(2).strip()
            return self.execute_action_tag("scaffold_project", f"{pname} | {tpl}")

        for prefix in ("find file ", "find ", "search my laptop for ", "search laptop for ", "where is "):
            if user_lower.startswith(prefix):
                q = cleaned_text[len(prefix):].strip()
                if q:
                    return self.execute_action_tag("find", q)

        for prefix in ("close ", "quit ", "exit "):
            if user_lower.startswith(prefix):
                target = cleaned_text[len(prefix):].strip()
                if target:
                    return self.execute_action_tag("close", target)

        conversational_starts = (
            "start a conversation", "start a voice", "start a session", "start a chat",
            "start chatting", "start talking", "start listening", "start speaking",
            "open up", "run me through", "run through", "launch into",
        )
        if not any(user_lower.startswith(cs) for cs in conversational_starts):
            for prefix in ("open ", "launch ", "start ", "run "):
                if user_lower.startswith(prefix):
                    target = cleaned_text[len(prefix):].strip()
                    if target:
                        return self.open_with_clarification(target)

        return None
