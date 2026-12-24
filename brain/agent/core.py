"""
KAKU — Core Multi-Model Agent & Autonomous Orchestration Engine
Lean orchestrator delegating typed configuration to `config.settings`,
prompt/hygiene helpers to `brain.agent.prompts`, and action routing/safety gates
to `brain.agent.actions`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

from brain.agent.actions import ActionRouter
from brain.agent.planner import TaskPlanner
from brain.agent.prompts import (
    ACTION_TAG_RE,
    INLINE_SPLIT_RE,
    SENTENCE_SPLIT_RE,
    build_mode_system_prompt,
    build_multimodal_system_prompt,
    effective_max_tokens,
    extract_action_tag,
    is_deep_reasoning_query,
    is_error_reply,
    sanitize_reply,
    to_speech_text,
)
from brain.llm.catalog import classify_query_complexity
from brain.llm.client import OllamaClient
from brain.memory.goals import GoalsStore
from brain.memory.practice import PracticeStore
from brain.memory.memory_manager import MemoryManager
from brain.modes.mode_manager import MODE_SPECS, ModeManager
from brain.stt.whisper_engine import FasterWhisperEngine
from brain.tools.project_studio import ProjectStudio
from brain.tools.study_research import StudyResearcher
from brain.tools.system_tools import SystemTools
from brain.tts.tts_engine import PiperTTSEngine
from brain.wake_word.detector import WakeWordDetector
from config.settings import KakuSettings, load_settings

logger = logging.getLogger("KakuAgent")


class KakuAgent:
    """Multi-model cognitive orchestrator routing Modes 1–4 over local Ollama models."""

    def __init__(
        self,
        config_path: str = "config/default_config.yaml",
        initial_mode: Optional[int] = None,
    ):
        self.settings: KakuSettings = load_settings(config_path)
        self.config: dict = self.settings.model_dump()

        llm_cfg = self.settings.llm
        self.llm = OllamaClient(
            base_url=llm_cfg.base_url,
            model=llm_cfg.model,
            embed_model=llm_cfg.embed_model,
            idle_unload_minutes=llm_cfg.idle_unload_minutes,
        )
        self.llm_temperature = llm_cfg.temperature
        self.llm_max_tokens = llm_cfg.max_tokens
        self.system_prompt = llm_cfg.system_prompt

        stt_cfg = self.settings.stt
        self.stt = FasterWhisperEngine(
            model_size=stt_cfg.model_size,
            device=stt_cfg.device,
            compute_type=stt_cfg.compute_type,
            beam_size=stt_cfg.beam_size,
            vad_min_silence_ms=stt_cfg.vad_parameters.min_silence_duration_ms,
        )

        tts_cfg = self.settings.tts
        self.tts = PiperTTSEngine(
            model_path=tts_cfg.model_path,
            speed=tts_cfg.speed,
        )

        mem_cfg = self.settings.memory
        self.history_window = mem_cfg.history_window_turns
        self.memory = MemoryManager(
            db_path=mem_cfg.db_path,
            rag_cosine_weight=mem_cfg.rag_cosine_weight,
            rag_recency_weight=mem_cfg.rag_recency_weight,
            rag_keyword_weight=mem_cfg.rag_keyword_weight,
            rag_recency_half_life_days=mem_cfg.rag_recency_half_life_days,
        )
        self.goals = GoalsStore(self.memory)
        self.planner = TaskPlanner(self.memory)
        self.practice = PracticeStore(self.memory)

        self.tools = SystemTools()
        self.studio = ProjectStudio()
        self.study = StudyResearcher()
        self.mode_manager = ModeManager(memory_manager=self.memory, default_mode=1)

        env_mode = os.environ.get("KAKU_INITIAL_MODE")
        chosen_mode = (
            initial_mode
            if initial_mode is not None
            else (int(env_mode) if env_mode and env_mode.isdigit() else None)
        )
        if chosen_mode in MODE_SPECS:
            self.mode_manager.set_mode(chosen_mode)

        ww_cfg = self.settings.wake_word
        self.wake_word = WakeWordDetector(
            model_name=ww_cfg.model_name,
            threshold=ww_cfg.threshold,
        )

        self.pending_clarification: Optional[Dict[str, Any]] = None
        self.last_options: List[str] = []
        self.last_sources: List[Dict[str, str]] = []
        self.last_thinking: str = ""
        self.last_routing_decision: Dict[str, Any] = {
            "tier": "normal",
            "score": 0,
            "reasons": ["initial"],
            "base_model": self.mode_manager.current.primary_model,
            "selected_model": self.mode_manager.current.primary_model,
            "think": self.mode_manager.current.think_mode == "on",
            "source": "static_default",
        }
        self.actions = ActionRouter(self)

    def _personalized_address(self, fallback: str = "sir") -> str:
        return self.memory.get_user_name() or fallback

    # Backward-compatible static delegates
    _sanitize_reply = staticmethod(sanitize_reply)
    _to_speech_text = staticmethod(to_speech_text)

    def adaptive_routing_enabled(self) -> bool:
        """True unless disabled via KAKU_ADAPTIVE_ROUTING=0 or SQLite preference 'adaptive_routing'='off'."""
        env = (os.environ.get("KAKU_ADAPTIVE_ROUTING") or "").strip().lower()
        if env in ("0", "false", "off", "no"):
            return False
        if self.memory is not None:
            try:
                pref = (self.memory.get_preference("adaptive_routing") or "").strip().lower()
                if pref in ("0", "false", "off", "no"):
                    return False
            except Exception:
                pass
        return True

    def set_adaptive_routing(self, enabled: bool) -> bool:
        """Persists user override for adaptive complexity routing."""
        if self.memory is not None:
            self.memory.set_preference("adaptive_routing", "on" if enabled else "off")
        return self.adaptive_routing_enabled()

    def _current_conversation_depth(self) -> int:
        if self.memory is None:
            return 0
        try:
            sid = getattr(self.memory, "current_session_id", None)
            if not sid:
                return 0
            return len(self.memory.get_recent_history(limit=24, session_id=sid))
        except Exception:
            return 0

    def _record_routing_decision(
        self,
        *,
        base_model: str,
        selected_model: str,
        think: bool,
        source: str,
        classification: Optional[Dict[str, Any]] = None,
    ) -> None:
        info = classification or {"tier": "normal", "score": 0, "reasons": [source]}
        self.last_routing_decision = {
            "tier": str(info.get("tier") or "normal"),
            "score": int(info.get("score") or 0),
            "reasons": list(info.get("reasons") or [source]),
            "base_model": base_model,
            "selected_model": selected_model,
            "think": bool(think),
            "source": source,
        }

    def _active_model_routing(self, query_text: str = "") -> Tuple[str, Tuple[str, ...], bool]:
        """Returns (primary_model, fallback_models, think_enabled), honoring user overrides and adaptive complexity routing."""
        m = self.mode_manager.current
        override = self.mode_manager.get_model_override(m.id) if hasattr(self.mode_manager, "get_model_override") else None
        if override:
            fallbacks = tuple(fb for fb in (m.primary_model, *m.fallback_models) if fb and fb != override)
            think_on = ("deepseek-r1" in override.lower()) or (
                m.think_mode == "on"
            ) or (
                m.think_mode == "auto" and bool(query_text) and is_deep_reasoning_query(query_text) and "qwen3" in override.lower()
            )
            if query_text:
                self._record_routing_decision(
                    base_model=m.primary_model,
                    selected_model=override,
                    think=think_on,
                    source="user_override",
                )
            return override, fallbacks, think_on

        if not query_text:
            return m.primary_model, m.fallback_models, (m.think_mode == "on")

        if not self.adaptive_routing_enabled():
            # Preserve existing Mode 3 auto deepseek-r1 heuristic when adaptive routing is disabled
            if m.think_mode == "auto" and is_deep_reasoning_query(query_text):
                self._record_routing_decision(
                    base_model=m.primary_model,
                    selected_model="deepseek-r1:8b",
                    think=True,
                    source="adaptive_disabled",
                )
                return "deepseek-r1:8b", ("qwen3.5:9b", "gemma4:e4b", "llama3.2:3b"), True
            think_on = (m.think_mode == "on")
            self._record_routing_decision(
                base_model=m.primary_model,
                selected_model=m.primary_model,
                think=think_on,
                source="adaptive_disabled",
            )
            return m.primary_model, m.fallback_models, think_on

        # Preserve explicit Mode 3 deep reasoning trigger first
        if m.think_mode == "auto" and is_deep_reasoning_query(query_text):
            cls = classify_query_complexity(query_text, self._current_conversation_depth())
            self._record_routing_decision(
                base_model=m.primary_model,
                selected_model="deepseek-r1:8b",
                think=True,
                source="adaptive",
                classification={**cls, "tier": "hard", "reasons": list(dict.fromkeys([*cls["reasons"], "deep_reasoning_keyword"]))},
            )
            return "deepseek-r1:8b", ("qwen3.5:9b", "gemma4:e4b", "llama3.2:3b"), True

        cls = classify_query_complexity(query_text, self._current_conversation_depth())
        rec_model = cls.get("recommended_model")
        if rec_model:
            fallbacks = tuple(fb for fb in (m.primary_model, *m.fallback_models) if fb and fb != rec_model)
            think_on = bool(cls.get("think")) or (m.think_mode == "on" and rec_model != "llama3.2:3b")
            self._record_routing_decision(
                base_model=m.primary_model,
                selected_model=str(rec_model),
                think=think_on,
                source="adaptive",
                classification=cls,
            )
            return str(rec_model), fallbacks, think_on

        think_on = (m.think_mode == "on")
        self._record_routing_decision(
            base_model=m.primary_model,
            selected_model=m.primary_model,
            think=think_on,
            source="static_default",
            classification=cls,
        )
        return m.primary_model, m.fallback_models, think_on

    def _effective_max_tokens(self, deep_reasoning: bool = False) -> int:
        return effective_max_tokens(self.mode_manager.active_mode_id, self.llm_max_tokens, deep_reasoning=deep_reasoning)

    def _build_mode_system_prompt(self, extra_context: str = "", response_style: str = "balanced") -> str:
        return build_mode_system_prompt(
            self.system_prompt, self.mode_manager.current, extra_context, response_style=response_style
        )

    def transcribe_safe(
        self,
        audio_bytes: bytes,
        prompt_hint: Optional[str] = None,
        fast_mode: bool = False,
    ) -> str:
        """Safely transcribes audio bytes; blocked in Mode 1 (Sovereign Lockdown)."""
        if not self.mode_manager.can_use_mic():
            return ""
        try:
            return self.stt.transcribe_audio_bytes(
                audio_bytes, prompt_hint=prompt_hint, fast_mode=fast_mode
            )
        except Exception as exc:
            logger.error("STT transcription failed safely: %s", exc)
            return ""

    def synthesize_safe(self, text: str) -> bytes:
        """Safely synthesizes clean spoken English PCM; blocked in Mode 1."""
        if not self.mode_manager.can_use_speaker():
            return b""
        spoken = to_speech_text(text)
        if not spoken:
            return b""
        try:
            return self.tts.synthesize_to_pcm(spoken)
        except Exception as exc:
            logger.error("TTS synthesis failed safely: %s", exc)
            return b""

    async def _retrieve_semantic_context(self, query: str) -> str:
        """Uses nomic-embed-text:v1.5 to recall semantically related notes and prior context."""
        if self.mode_manager.active_mode_id not in (3, 4) or len(query.strip()) < 8:
            return ""
        try:
            q_vec = await self.llm.embed_text(query)
            if not q_vec:
                return ""
            hits = self.memory.search_semantic(q_vec, top_k=3, min_score=0.46, query_text=query)
            if not hits:
                return ""
            lines = ["[NEURAL SEMANTIC RECALL]"]
            for h in hits:
                lines.append(f"- ({h['source_type']}:{h['source_ref']}, score={h['score']}): {h['content'][:320]}")
            return "\n".join(lines)
        except Exception:
            return ""

    async def _embed_turn_async(self, user_text: str, reply_text: str) -> None:
        try:
            combined = f"User: {user_text[:400]}\nKAKU: {reply_text[:600]}"
            vec = await self.llm.embed_text(combined)
            if vec:
                ref = f"turn_{hash(combined) & 0xffffffff}"
                self.memory.store_embedding("chat", ref, combined, vec)
        except Exception:
            pass

    def _schedule_turn_embedding(self, user_text: str, reply_text: str) -> None:
        if len(user_text.strip()) < 6 or not reply_text.strip():
            return
        try:
            asyncio.create_task(self._embed_turn_async(user_text, reply_text))
        except Exception:
            pass

    async def analyze_media(
        self,
        media_b64: str,
        prompt: str = "Analyze this media carefully and explain all important details.",
        media_label: str = "uploaded media",
    ) -> str:
        """Runs on-demand Gemma 4 E4B multimodal vision/audio analysis (Mode 3)."""
        ok, err = self.mode_manager.check_capability("multimodal")
        if not ok:
            return err

        m = self.mode_manager.current
        sys_prompt = build_multimodal_system_prompt(self.system_prompt, m)
        messages: List[Dict[str, object]] = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": f"Attached media ({media_label}): {prompt.strip()}"},
        ]
        reply = await self.llm.generate_multimodal_response(
            messages,
            media_b64_list=[media_b64],
            preferred_model=m.primary_model,
            fallbacks=m.fallback_models,
            temperature=0.35,
            max_tokens=self._effective_max_tokens(),
        )
        return sanitize_reply(reply)

    def _execute_action_tag(self, verb: str, raw_arg: str) -> str:
        return self.actions.execute_action_tag(verb, raw_arg)

    def _record_turn(self, raw_text: str, cleaned_text: str, reply: str, embed: bool = False) -> None:
        self.memory.add_message("user", raw_text)
        self.memory.add_message("assistant", reply)
        if embed:
            self._schedule_turn_embedding(cleaned_text, reply)

    async def _prepare_turn_context(self, cleaned_text: str) -> str:
        """Gathers Study Mode live web research and nomic-embed-text semantic recall concurrently."""
        tasks = [
            self.study.search_and_gather(cleaned_text)
            if self.mode_manager.current.allow_internet and self.study.should_auto_research(cleaned_text)
            else asyncio.sleep(0, result=None),
            self._retrieve_semantic_context(cleaned_text)
            if self.mode_manager.active_mode_id in (3, 4)
            else asyncio.sleep(0, result=""),
        ]
        study_res, semantic_ctx = await asyncio.gather(*tasks, return_exceptions=True)
        blocks: List[str] = []
        if isinstance(study_res, dict) and study_res:
            self.last_sources = list(study_res.get("sources") or [])
            ctx_str = str(study_res.get("context") or "").strip()
            if ctx_str:
                blocks.append(ctx_str)
        if isinstance(semantic_ctx, str) and semantic_ctx.strip():
            blocks.append(semantic_ctx.strip())
        return "\n\n".join(blocks)

    @staticmethod
    def _unwrap_stop_stop(text: str) -> Tuple[bool, str]:
        return FasterWhisperEngine.is_stop_stop(text)

    def _preprocess_turn(self, user_text: str) -> Tuple[str, str, str, bool]:
        """Normalizes raw input, checks STOP STOP prefix, and resets per-turn caches."""
        raw_text = user_text.strip()
        cleaned_text = self.wake_word.strip_wake_phrase(raw_text)
        is_stop, trailing = self._unwrap_stop_stop(cleaned_text)
        stop_only = False
        if is_stop:
            if not trailing:
                stop_only = True
            else:
                cleaned_text = trailing
        self.last_sources = []
        self.last_thinking = ""
        return raw_text, cleaned_text, cleaned_text.lower().strip(), stop_only

    async def stream_tokens_ui(
        self,
        user_text: str,
        attachment_context: str = "",
        response_style: str = "balanced",
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        True token-by-token streaming turn processor for the Mission Control UI (SSE).
        Streams live tokens instantly while supporting attachments, Study citations,
        DeepSeek-R1 Reasoning Traces, action tags, and persistent session IDs.
        """
        import time as _time
        t0 = _time.time()
        raw_text, cleaned_text, user_lower, stop_only = self._preprocess_turn(user_text)
        primary_model, fallbacks, think_on = self._active_model_routing()
        sid = self.memory.current_session_id

        if stop_only:
            yield {
                "type": "done", "text": "Stopped. Listening.", "options": [],
                "sources": [], "thinking": "", "model": primary_model,
                "session_id": sid, "latency_ms": 0.0,
            }
            return

        if not user_lower and not attachment_context:
            greet = f"At your service, {self._personalized_address()}."
            yield {"type": "token", "text": greet}
            yield {
                "type": "done", "text": greet, "options": [], "sources": [],
                "thinking": "", "model": primary_model, "session_id": sid,
                "latency_ms": round((_time.time() - t0) * 1000.0, 1),
            }
            return

        effective_query = cleaned_text or "Analyze the attached document."
        primary_model, fallbacks, think_on = self._active_model_routing(effective_query)
        self.actions.detect_and_store_name(effective_query)

        if self.pending_clarification is not None and not attachment_context:
            clarified = self.actions.resolve_pending_clarification(user_lower)
            if clarified is not None:
                self._record_turn(raw_text, effective_query, clarified)
                yield {"type": "token", "text": clarified}
                yield {
                    "type": "done", "text": clarified, "options": list(self.last_options),
                    "sources": [], "thinking": "", "model": primary_model,
                    "session_id": sid, "latency_ms": round((_time.time() - t0) * 1000.0, 1),
                }
                return

        self.last_options = []

        if not attachment_context:
            mode_reply = self.actions.handle_mode_commands(user_lower)
            if mode_reply is not None:
                self._record_turn(raw_text, effective_query, mode_reply)
                new_model, _, _ = self._active_model_routing()
                yield {"type": "token", "text": mode_reply}
                yield {
                    "type": "done", "text": mode_reply, "options": list(self.last_options),
                    "sources": [], "thinking": "", "model": new_model,
                    "session_id": sid, "latency_ms": round((_time.time() - t0) * 1000.0, 1),
                }
                return

            fast_reply = await self.actions.try_fast_command(user_lower, effective_query)
            if fast_reply is not None:
                self._record_turn(raw_text, effective_query, fast_reply)
                yield {"type": "token", "text": fast_reply}
                yield {
                    "type": "done", "text": fast_reply, "options": list(self.last_options),
                    "sources": [], "thinking": "", "model": primary_model,
                    "session_id": sid, "latency_ms": round((_time.time() - t0) * 1000.0, 1),
                }
                return

        extra_ctx = await self._prepare_turn_context(effective_query)
        if self.last_sources:
            yield {"type": "sources", "sources": list(self.last_sources)}

        user_prompt = effective_query
        if attachment_context.strip():
            user_prompt = f"{attachment_context.strip()}\n\nUser request:\n{effective_query}"

        messages = self.memory.build_context_messages(
            system_prompt=self._build_mode_system_prompt(extra_context=extra_ctx, response_style=response_style),
            limit=self.history_window,
        )
        messages.append({"role": "user", "content": user_prompt})
        max_toks = self._effective_max_tokens(deep_reasoning=think_on)

        if not self.mode_manager.current.allow_autopilot and not think_on:
            parts: List[str] = []
            holding_action = False
            pending_buf = ""
            try:
                async for tok in self.llm.stream_response(
                    messages,
                    temperature=self.llm_temperature,
                    max_tokens=max_toks,
                    preferred_model=primary_model,
                    fallbacks=fallbacks,
                    think=False,
                ):
                    if holding_action:
                        pending_buf += tok
                        if "]" in pending_buf:
                            parts.append(pending_buf)
                            pending_buf = ""
                            holding_action = False
                        continue
                    if not parts and tok.lstrip().startswith("["):
                        holding_action = True
                        pending_buf = tok
                        continue
                    if "[ACTION:" in tok:
                        holding_action = True
                        pending_buf = tok
                        continue
                    parts.append(tok)
                    yield {"type": "token", "text": tok}
            except Exception as exc:
                logger.error("UI streaming LLM failed: %s", exc)
                fallback = "I am currently unable to reach my local neural core."
                yield {"type": "token", "text": fallback}
                yield {
                    "type": "done", "text": fallback, "options": [],
                    "sources": list(self.last_sources), "thinking": "",
                    "model": primary_model, "session_id": sid,
                    "latency_ms": round((_time.time() - t0) * 1000.0, 1),
                }
                return

            if pending_buf:
                parts.append(pending_buf)
            combined_raw = "".join(parts).strip()
            action = extract_action_tag(combined_raw)
            if action:
                executed = await self.actions.execute_async_action(action[0], action[1], effective_query)
                final_reply = sanitize_reply(executed if executed else ACTION_TAG_RE.sub("", combined_raw))
                self._record_turn(raw_text, effective_query, final_reply)
                yield {"type": "replace", "text": final_reply}
            else:
                final_reply = sanitize_reply(combined_raw) or "Ready."
                if not is_error_reply(final_reply):
                    self._record_turn(raw_text, effective_query, final_reply, embed=True)

            yield {
                "type": "done", "text": final_reply,
                "options": list(self.last_options), "sources": list(self.last_sources),
                "thinking": "", "model": self.llm.active_model or primary_model,
                "session_id": sid, "latency_ms": round((_time.time() - t0) * 1000.0, 1),
            }
            return

        # Mode 3 DeepSeek-R1 auto-reasoning OR Mode 4 Builder Auto-Pilot Sentinel
        final_reply = sanitize_reply(
            await self._run_llm_reasoning_loop(messages, effective_query, max_tokens=max_toks, query_text=effective_query)
        )
        if self.last_thinking:
            yield {"type": "thinking", "text": self.last_thinking}
        if final_reply:
            yield {"type": "token", "text": final_reply}
        if not is_error_reply(final_reply):
            self._record_turn(raw_text, effective_query, final_reply, embed=True)
        yield {
            "type": "done", "text": final_reply,
            "options": list(self.last_options), "sources": list(self.last_sources),
            "thinking": self.last_thinking, "model": self.llm.active_model or primary_model,
            "session_id": sid, "latency_ms": round((_time.time() - t0) * 1000.0, 1),
        }

    async def stream_user_input(
        self,
        user_text: str,
        response_style: str = "balanced",
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """Low-latency streaming turn processor across all 4 progressive modes."""
        raw_text, cleaned_text, user_lower, stop_only = self._preprocess_turn(user_text)
        primary_model, fallbacks, think_on = self._active_model_routing(cleaned_text)

        if stop_only:
            yield {
                "type": "done", "text": "Stopped. Listening.", "lang": "english",
                "options": [], "sources": [], "thinking": "", "model": primary_model,
            }
            return

        logger.info("[Mode %d | %s] Query: '%s'", self.mode_manager.active_mode_id, primary_model, cleaned_text)

        if not user_lower:
            greet = f"At your service, {self._personalized_address()}."
            yield {"type": "chunk", "text": greet, "lang": "english"}
            yield {
                "type": "done", "text": greet, "lang": "english",
                "options": [], "sources": [], "thinking": "", "model": primary_model,
            }
            return

        self.actions.detect_and_store_name(cleaned_text)

        # 0. Pending interactive clarification
        if self.pending_clarification is not None:
            clarified = self.actions.resolve_pending_clarification(user_lower)
            if clarified is not None:
                self._record_turn(raw_text, cleaned_text, clarified)
                yield {"type": "chunk", "text": clarified, "lang": "english"}
                yield {
                    "type": "done", "text": clarified, "lang": "english",
                    "options": list(self.last_options), "sources": [], "thinking": "", "model": primary_model,
                }
                return

        self.last_options = []

        # 1. Mode commands
        mode_reply = self.actions.handle_mode_commands(user_lower)
        if mode_reply is not None:
            self._record_turn(raw_text, cleaned_text, mode_reply)
            new_model, _, _ = self._active_model_routing()
            yield {"type": "chunk", "text": mode_reply, "lang": "english"}
            yield {
                "type": "done", "text": mode_reply, "lang": "english",
                "options": list(self.last_options), "sources": [], "thinking": "", "model": new_model,
            }
            return

        # 2. Fast deterministic tools
        fast_reply = await self.actions.try_fast_command(user_lower, cleaned_text)
        if fast_reply is not None:
            self._record_turn(raw_text, cleaned_text, fast_reply)
            for part in SENTENCE_SPLIT_RE.split(fast_reply):
                p = part.strip()
                if p:
                    yield {"type": "chunk", "text": p, "lang": "english"}
            yield {
                "type": "done", "text": fast_reply, "lang": "english",
                "options": list(self.last_options), "sources": [], "thinking": "", "model": primary_model,
            }
            return

        # 3. Context enrichment + specialist model call
        extra_ctx = await self._prepare_turn_context(cleaned_text)
        messages = self.memory.build_context_messages(
            system_prompt=self._build_mode_system_prompt(extra_context=extra_ctx, response_style=response_style),
            limit=self.history_window,
        )
        messages.append({"role": "user", "content": cleaned_text})
        max_toks = self._effective_max_tokens(deep_reasoning=think_on)

        if not self.mode_manager.current.allow_autopilot and not think_on:
            buf = ""
            full_chunks: List[str] = []
            holding_action = False
            try:
                async for tok in self.llm.stream_response(
                    messages,
                    temperature=self.llm_temperature,
                    max_tokens=max_toks,
                    preferred_model=primary_model,
                    fallbacks=fallbacks,
                    think=False,
                ):
                    buf += tok
                    if "[ACTION:" in buf or (buf.lstrip().startswith("[") and "]" not in buf):
                        holding_action = True
                        continue
                    if holding_action and "]" in buf:
                        break
                    m_split = INLINE_SPLIT_RE.search(buf)
                    if m_split and m_split.end() >= 18:
                        sentence = sanitize_reply(buf[:m_split.start() + 1])
                        buf = buf[m_split.end():]
                        if sentence:
                            full_chunks.append(sentence)
                            yield {"type": "chunk", "text": sentence, "lang": "english"}
            except Exception as exc:
                logger.error("Streaming LLM failed: %s", exc)
                fallback = "I am currently unable to reach my local neural core."
                yield {"type": "chunk", "text": fallback, "lang": "english"}
                yield {
                    "type": "done", "text": fallback, "lang": "english",
                    "options": [], "sources": list(self.last_sources), "thinking": "", "model": primary_model,
                }
                return

            combined_raw = (" ".join(full_chunks) + " " + buf).strip()
            action = extract_action_tag(combined_raw)
            if action:
                executed = await self.actions.execute_async_action(action[0], action[1], cleaned_text)
                final_reply = sanitize_reply(executed if executed else ACTION_TAG_RE.sub("", combined_raw))
                self._record_turn(raw_text, cleaned_text, final_reply)
                yield {"type": "chunk", "text": final_reply, "lang": "english"}
                yield {
                    "type": "done", "text": final_reply, "lang": "english",
                    "options": list(self.last_options), "sources": list(self.last_sources),
                    "thinking": "", "model": self.llm.active_model or primary_model,
                }
                return

            rem = sanitize_reply(buf)
            if rem:
                full_chunks.append(rem)
                yield {"type": "chunk", "text": rem, "lang": "english"}
            final_reply = " ".join(full_chunks).strip() or "Ready."
            if not is_error_reply(final_reply):
                self._record_turn(raw_text, cleaned_text, final_reply, embed=True)
            yield {
                "type": "done", "text": final_reply, "lang": "english",
                "options": list(self.last_options), "sources": list(self.last_sources),
                "thinking": "", "model": self.llm.active_model or primary_model,
            }
            return

        # Mode 3 DeepSeek-R1 auto-reasoning OR Mode 4 Builder Auto-Pilot Sentinel
        final_reply = sanitize_reply(
            await self._run_llm_reasoning_loop(messages, cleaned_text, max_tokens=max_toks, query_text=cleaned_text)
        ) or "Completed the requested step."
        if not is_error_reply(final_reply):
            self._record_turn(raw_text, cleaned_text, final_reply, embed=True)
        for part in SENTENCE_SPLIT_RE.split(final_reply):
            p = part.strip()
            if p:
                yield {"type": "chunk", "text": p, "lang": "english"}
        yield {
            "type": "done", "text": final_reply, "lang": "english",
            "options": list(self.last_options), "sources": list(self.last_sources),
            "thinking": self.last_thinking, "model": self.llm.active_model or primary_model,
        }

    async def _run_llm_reasoning_loop(
        self,
        messages: List[Dict[str, object]],
        fallback_prompt: str = "",
        max_tokens: Optional[int] = None,
        query_text: str = "",
    ) -> str:
        max_steps = 8 if self.mode_manager.current.allow_autopilot else 1
        primary_model, fallbacks, think_on = self._active_model_routing(query_text or fallback_prompt)
        eff_tokens = max_tokens or self._effective_max_tokens(deep_reasoning=think_on)
        final_reply = ""
        last_action_sig: Optional[Tuple[str, str]] = None

        for _step in range(max_steps):
            try:
                if think_on:
                    llm_out, thinking = await asyncio.wait_for(
                        self.llm.generate_reasoning_response(
                            messages,
                            temperature=0.45,
                            max_tokens=eff_tokens,
                            preferred_model=primary_model,
                            fallbacks=fallbacks,
                        ),
                        timeout=95.0,
                    )
                    if thinking:
                        self.last_thinking = thinking
                else:
                    llm_out = await asyncio.wait_for(
                        self.llm.generate_response(
                            messages,
                            temperature=self.llm_temperature,
                            max_tokens=eff_tokens,
                            preferred_model=primary_model,
                            fallbacks=fallbacks,
                            think=False,
                        ),
                        timeout=55.0,
                    )
            except asyncio.TimeoutError:
                logger.error("LLM reasoning timed out.")
                final_reply = "My neural core is taking longer than expected. Please try again."
                break
            except Exception as exc:
                logger.error("LLM reasoning failed: %s", exc)
                final_reply = "I encountered an internal error while reasoning. Please try again."
                break

            action = extract_action_tag(llm_out)
            if not action:
                final_reply = llm_out
                break

            action_sig = (action[0], action[1])
            if action_sig == last_action_sig and self.mode_manager.current.allow_autopilot:
                logger.warning("Auto-Pilot loop breaker stopped repeated action: %s", action_sig)
                final_reply = final_reply or "Paused to avoid repeating the same action. Please let me know how you'd like to proceed."
                break
            last_action_sig = action_sig

            try:
                executed = await self.actions.execute_async_action(action[0], action[1], fallback_prompt)
            except Exception as exc:
                logger.error("Action '%s' failed safely: %s", action[0], exc)
                executed = f"Error executing {action[0]}: {exc}"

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
                    "or give a clear executive summary if the task is complete."
                ),
            })
            final_reply = executed

        return final_reply

    async def handle_user_input(self, user_text: str, response_style: str = "balanced") -> str:
        raw_text, cleaned_text, user_lower, stop_only = self._preprocess_turn(user_text)
        if stop_only:
            return "Stopped. Listening."

        primary_model, _, _ = self._active_model_routing()
        logger.info("[Mode %d | %s] Processed query: '%s'", self.mode_manager.active_mode_id, primary_model, cleaned_text)

        if not user_lower:
            return f"At your service, {self._personalized_address()}."

        self.actions.detect_and_store_name(cleaned_text)

        if self.pending_clarification is not None:
            clarified = self.actions.resolve_pending_clarification(user_lower)
            if clarified is not None:
                self._record_turn(raw_text, cleaned_text, clarified)
                return clarified

        self.last_options = []

        mode_reply = self.actions.handle_mode_commands(user_lower)
        if mode_reply is not None:
            self._record_turn(raw_text, cleaned_text, mode_reply)
            return mode_reply

        reply = await self.actions.try_fast_command(user_lower, cleaned_text)
        if reply is not None:
            self._record_turn(raw_text, cleaned_text, reply)
            return reply

        extra_ctx = await self._prepare_turn_context(cleaned_text)
        messages = self.memory.build_context_messages(
            system_prompt=self._build_mode_system_prompt(extra_context=extra_ctx, response_style=response_style),
            limit=self.history_window,
        )
        messages.append({"role": "user", "content": cleaned_text})

        final_reply = sanitize_reply(
            await self._run_llm_reasoning_loop(messages, cleaned_text, query_text=cleaned_text)
        ) or "Completed the requested step."
        if not is_error_reply(final_reply):
            self._record_turn(raw_text, cleaned_text, final_reply, embed=True)
        return final_reply

    async def process_audio_turn(self, pcm_bytes: bytes) -> bytes:
        user_text = self.transcribe_safe(pcm_bytes)
        if not user_text:
            return b""
        reply_text = await self.handle_user_input(user_text)
        return self.synthesize_safe(reply_text)
