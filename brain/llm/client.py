"""
KAKU — Multi-Model Ollama Inference & Embedding Client
Orchestrates seamless GPU model transitions, specialized mode routing,
DeepSeek/Gemma thinking separation, Gemma 4 multimodal vision/audio, and semantic embeddings.
"""

import asyncio
import json
import logging
import time
from typing import AsyncGenerator, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

import httpx

logger = logging.getLogger("KakuLLM")

_LLM_REQUEST_TIMEOUT = 45.0
_RETRY_DELAY = 2.0

_MODEL_PREFERENCE_ORDER = [
    "llama3.2:3b",
    "llama3.2",
    "qwen2.5-coder:7b",
    "gemma4:e4b",
    "qwen3.5:9b",
    "deepseek-r1:8b",
]


_HEAVY_IDLE_TAGS = ("gemma4", "deepseek-r1", "qwen3.5")
_ESTIMATED_MODEL_GB = {
    "llama3.2:3b": 2.0,
    "qwen2.5-coder:7b": 4.7,
    "deepseek-r1:8b": 5.2,
    "gemma4:e4b": 6.6,
    "qwen3.5:9b": 6.6,
}


class OllamaClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "llama3.2:3b",
        embed_model: str = "nomic-embed-text:v1.5",
        idle_unload_minutes: Optional[int] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.embed_model = embed_model
        self.active_model: Optional[str] = None
        self._loaded_heavy_model: Optional[str] = None
        self.last_model_used_at: float = 0.0
        env_idle = __import__("os").environ.get("KAKU_IDLE_UNLOAD_MINUTES", "")
        if idle_unload_minutes is not None:
            self.idle_unload_minutes = max(1, int(idle_unload_minutes))
        elif env_idle.isdigit():
            self.idle_unload_minutes = max(1, int(env_idle))
        else:
            self.idle_unload_minutes = 15
        self.last_idle_unload_model: str = ""
        self.last_idle_unload_at: float = 0.0
        self.idle_unload_count: int = 0
        self._tags_cache: List[str] = []
        self._tags_cache_ts: float = 0.0
        self._transition_lock = asyncio.Lock()
        self._transition_seq: int = 0
        self.transition_state: str = "idle"  # idle | switching | ready | error
        # Lightweight circuit breaker ("immune reflex") against hung/dead Ollama loops
        self._cb_failures: int = 0
        self._cb_open_until: float = 0.0
        self._cb_threshold: int = 3
        self._cb_cooldown_s: float = 15.0
        # Active RAM guard: downshifts heavy models (>4GB) when free RAM is critically low
        self._min_free_ram_gb: float = float(__import__("os").environ.get("KAKU_MIN_FREE_RAM_GB", "1.4"))
        self.last_ram_downgrade_note: str = ""
        # Loop-aware keep-alive HTTP connection pool (eliminates per-call TCP setup)
        self._client: Optional[httpx.AsyncClient] = None
        self._client_loop: Optional[asyncio.AbstractEventLoop] = None

    def _get_client(self) -> httpx.AsyncClient:
        """Returns a shared keep-alive AsyncClient bound to the current event loop."""
        loop = asyncio.get_running_loop()
        if self._client is None or self._client.is_closed or self._client_loop is not loop:
            self._client = httpx.AsyncClient(
                limits=httpx.Limits(max_keepalive_connections=6, max_connections=12),
            )
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        """Cleanly closes the pooled HTTP client."""
        if self._client is not None and not self._client.is_closed:
            try:
                await self._client.aclose()
            except Exception:
                pass
        self._client = None
        self._client_loop = None

    def circuit_state(self) -> str:
        if self._cb_failures >= self._cb_threshold:
            if time.time() < self._cb_open_until:
                return "open"
            return "half-open"
        return "closed"

    def _record_success(self) -> None:
        self._cb_failures = 0
        self._cb_open_until = 0.0

    def _record_failure(self) -> None:
        self._cb_failures += 1
        if self._cb_failures >= self._cb_threshold:
            self._cb_open_until = time.time() + self._cb_cooldown_s
            logger.warning("LLM circuit breaker opened for %.0fs after %d failures.", self._cb_cooldown_s, self._cb_failures)

    @staticmethod
    def _is_heavy_idle_candidate(model_name: Optional[str]) -> bool:
        low = (model_name or "").lower()
        return any(tag in low for tag in _HEAVY_IDLE_TAGS)

    async def unload_if_idle(self, now: Optional[float] = None) -> Optional[str]:
        """Proactively unloads heavy models (gemma4, deepseek-r1, qwen3.5) after idle timeout."""
        cur = self._loaded_heavy_model
        if not cur or not self._is_heavy_idle_candidate(cur):
            return None
        if self.last_model_used_at <= 0:
            return None
        ref_now = time.time() if now is None else float(now)
        idle_s = ref_now - self.last_model_used_at
        if idle_s < self.idle_unload_minutes * 60:
            return None
        await self.unload_model(cur)
        self.last_idle_unload_model = cur
        self.last_idle_unload_at = ref_now
        self.idle_unload_count += 1
        logger.info("🧹 Idle-unloaded heavy model '%s' after %.1f min idle.", cur, idle_s / 60.0)
        return cur

    def get_idle_status(self) -> Dict[str, object]:
        now = time.time()
        idle_s = round(max(0.0, now - self.last_model_used_at), 1) if self.last_model_used_at > 0 else None
        return {
            "loaded_model": self._loaded_heavy_model or "",
            "is_heavy": self._is_heavy_idle_candidate(self._loaded_heavy_model),
            "idle_unload_minutes": self.idle_unload_minutes,
            "last_used_at": self.last_model_used_at or None,
            "idle_seconds": idle_s,
            "last_unloaded_model": self.last_idle_unload_model,
            "last_unloaded_at": self.last_idle_unload_at or None,
            "unload_count": self.idle_unload_count,
        }

    def reset_circuit(self) -> None:
        self._cb_failures = 0
        self._cb_open_until = 0.0

    async def get_available_models(self, force_refresh: bool = False) -> List[str]:
        """Returns list of installed Ollama model names (cached 30s to eliminate per-turn overhead)."""
        now = time.time()
        if not force_refresh and self._tags_cache and (now - self._tags_cache_ts) < 30.0:
            return self._tags_cache
        url = f"{self.base_url}/api/tags"
        try:
            client = self._get_client()
            response = await client.get(url, timeout=5.0)
            response.raise_for_status()
            data = response.json()
            models = [m.get("name") for m in data.get("models", []) if m.get("name")]
            self._tags_cache = models
            self._tags_cache_ts = now
            return models
        except Exception:
            return []

    async def resolve_model(
        self,
        preferred: Optional[str] = None,
        fallbacks: Sequence[str] = (),
    ) -> str:
        """
        Resolves the highest-priority installed Ollama model for the requested role.
        Matches exact tag first, then substring fallbacks so KAKU degrades gracefully.
        """
        available = await self.get_available_models()
        candidates: List[str] = []
        if preferred:
            candidates.append(preferred)
        for fb in fallbacks:
            if fb and fb not in candidates:
                candidates.append(fb)
        if self.model not in candidates:
            candidates.append(self.model)
        for fb in _MODEL_PREFERENCE_ORDER:
            if fb not in candidates:
                candidates.append(fb)

        if not available:
            chosen = preferred or self.model
            self.active_model = chosen
            return chosen

        for cand in candidates:
            if cand in available:
                self.active_model = cand
                return cand
        for cand in candidates:
            low = cand.lower()
            for inst in available:
                if low in inst.lower():
                    self.active_model = inst
                    return inst

        self.active_model = available[0]
        return self.active_model

    async def check_health(self) -> bool:
        """Pings the Ollama /api/tags endpoint and returns True if reachable."""
        url = f"{self.base_url}/api/tags"
        try:
            client = self._get_client()
            response = await client.get(url, timeout=5.0)
            response.raise_for_status()
            return True
        except Exception as e:
            logger.warning("🩺 Ollama health check failed: %s", e)
            return False

    async def unload_model(self, model_name: str) -> None:
        """Evicts a heavy LLM from GPU VRAM immediately (`keep_alive: 0`) for smooth mode switching."""
        if not model_name or model_name == self.embed_model:
            return
        try:
            client = self._get_client()
            await client.post(
                f"{self.base_url}/api/chat",
                json={"model": model_name, "keep_alive": 0},
                timeout=8.0,
            )
            if self._loaded_heavy_model == model_name:
                self._loaded_heavy_model = None
            logger.info("🧹 Released GPU VRAM from '%s'.", model_name)
        except Exception as e:
            logger.debug("Unload skipped for %s (%s)", model_name, e)

    async def warmup(
        self,
        preferred: Optional[str] = None,
        fallbacks: Sequence[str] = (),
        keep_alive: str = "15m",
    ) -> bool:
        """Pre-loads the target mode's LLM into GPU memory cleanly."""
        target_model = await self.resolve_model(preferred=preferred, fallbacks=fallbacks)
        url = f"{self.base_url}/api/chat"
        payload: Dict[str, object] = {
            "model": target_model,
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
            "keep_alive": keep_alive,
            "options": {"num_predict": 1, "num_ctx": 2048},
        }
        if any(tag in target_model.lower() for tag in ("qwen3", "gemma4", "deepseek-r1")):
            payload["think"] = False
        try:
            client = self._get_client()
            r = await client.post(url, json=payload, timeout=75.0)
            r.raise_for_status()
            self._loaded_heavy_model = target_model
            self.active_model = target_model
            self.last_model_used_at = time.time()
            self.transition_state = "ready"
            logger.info("🔥 Ollama model '%s' warmed up in GPU memory.", target_model)
            return True
        except Exception as e:
            self.transition_state = "error"
            logger.warning("⚠️ Ollama warmup failed for '%s' (%s).", target_model, e)
            return False

    async def warmup_embeddings(self) -> bool:
        """Pre-loads tiny nomic-embed-text:v1.5 vector engine for instant semantic recall."""
        available = await self.get_available_models()
        if available and self.embed_model not in available:
            return False
        try:
            client = self._get_client()
            r = await client.post(
                f"{self.base_url}/api/embed",
                json={"model": self.embed_model, "input": "warmup", "keep_alive": "30m"},
                timeout=30.0,
            )
            r.raise_for_status()
            logger.info("🧬 Semantic embedding engine '%s' ready.", self.embed_model)
            return True
        except Exception as e:
            logger.debug("Embedding warmup skipped (%s)", e)
            return False

    async def transition_to_model(
        self,
        preferred: str,
        fallbacks: Sequence[str] = (),
        on_status: Optional[Callable[[str, str], Awaitable[None]]] = None,
    ) -> str:
        """
        Debounced smooth VRAM handoff when switching modes:
        evicts the previous heavy model (preserving 8GB VRAM headroom) and pre-warms the new one.
        """
        self._transition_seq += 1
        my_seq = self._transition_seq
        target = await self.resolve_model(preferred=preferred, fallbacks=fallbacks)

        if target == self._loaded_heavy_model and self.transition_state == "ready":
            if on_status:
                await on_status(target, "ready")
            return target

        self.transition_state = "switching"
        if on_status:
            await on_status(target, "switching")

        async with self._transition_lock:
            if my_seq != self._transition_seq:
                return self.active_model or target

            # Re-resolve in case target changed
            target = await self.resolve_model(preferred=preferred, fallbacks=fallbacks)
            prev = self._loaded_heavy_model
            if prev and prev != target:
                await self.unload_model(prev)

            if my_seq != self._transition_seq:
                return self.active_model or target

            ok = await self.warmup(preferred=target, keep_alive="15m")
            if my_seq == self._transition_seq and on_status:
                await on_status(target, "ready" if ok else "error")

        return target

    @staticmethod
    def _supports_think_toggle(model_name: str) -> bool:
        low = model_name.lower()
        return any(tag in low for tag in ("qwen3", "gemma4", "deepseek-r1"))

    @staticmethod
    def _extract_think_and_content(raw_content: str, raw_thinking: str = "") -> Tuple[str, str]:
        """Separates inline <think>...</think> tags if Ollama didn't already split them."""
        thinking = (raw_thinking or "").strip()
        content = raw_content or ""
        if "<think>" in content and "</think>" in content:
            start = content.find("<think>")
            end = content.find("</think>", start)
            extracted = content[start + 7:end].strip()
            if extracted and not thinking:
                thinking = extracted
            content = (content[:start] + content[end + 8:]).strip()
        return content.strip(), thinking

    @staticmethod
    def _available_ram_gb() -> float:
        try:
            import psutil
            return round(psutil.virtual_memory().available / (1024 ** 3), 2)
        except Exception:
            return 99.0

    def preflight_ram_check(self, target_model: str, min_margin_gb: Optional[float] = None) -> Dict[str, object]:
        """
        Checks live available host RAM before loading any model heavier than llama3.2:3b.
        Returns specific numbers so the UI can warn and let the user proceed or fall back.
        """
        model = (target_model or "").strip()
        free_gb = self._available_ram_gb()
        heavy_tags = ("gemma4", "qwen3.5", "deepseek-r1", "qwen2.5-coder")
        is_heavy = any(tag in model.lower() for tag in heavy_tags)
        margin_gb = round(
            float(min_margin_gb) if min_margin_gb is not None else max(2.4, self._min_free_ram_gb + 1.0),
            2,
        )
        est_gb = _ESTIMATED_MODEL_GB.get(model, 5.0 if is_heavy else 2.0)
        if not is_heavy or free_gb >= margin_gb:
            return {
                "ok": True,
                "warning": False,
                "model": model,
                "estimated_size_gb": est_gb,
                "free_gb": free_gb,
                "required_margin_gb": margin_gb,
                "fallback_model": "llama3.2:3b",
                "message": "",
            }
        return {
            "ok": False,
            "warning": True,
            "model": model,
            "estimated_size_gb": est_gb,
            "free_gb": free_gb,
            "required_margin_gb": margin_gb,
            "fallback_model": "llama3.2:3b",
            "message": (
                f"Low RAM warning: only {free_gb:.2f} GB free (recommended margin: {margin_gb:.2f} GB) "
                f"before loading {model} (~{est_gb:.1f} GB). Proceed anyway or fall back to llama3.2:3b?"
            ),
        }

    def _apply_ram_guard(self, target_model: str, available: Sequence[str] = ()) -> str:
        """Auto-downgrades heavy (>4 GB) models to llama3.2:3b under critical host RAM pressure."""
        self.last_ram_downgrade_note = ""
        heavy_tags = ("gemma4", "qwen3.5", "deepseek-r1", "qwen2.5-coder")
        if not any(tag in (target_model or "").lower() for tag in heavy_tags):
            return target_model
        free_gb = self._available_ram_gb()
        if free_gb < self._min_free_ram_gb:
            fallback = "llama3.2:3b"
            if not available or fallback in available:
                self.last_ram_downgrade_note = (
                    f"RAM pressure ({free_gb:.2f} GB free < {self._min_free_ram_gb:.1f} GB); "
                    f"auto-downgraded '{target_model}' -> '{fallback}'."
                )
                logger.warning("⚠️ %s", self.last_ram_downgrade_note)
                return fallback
        return target_model

    async def _post_chat_full(
        self,
        target_model: str,
        messages: List[Dict[str, object]],
        temperature: float,
        max_tokens: int,
        timeout_s: float = _LLM_REQUEST_TIMEOUT,
        keep_alive: str = "15m",
        think: Optional[bool] = None,
    ) -> Tuple[str, str]:
        """Posts a chat payload and returns (content, thinking)."""
        if self.circuit_state() == "open":
            return ("My neural core is briefly cooling down after repeated errors. Please try again in a few seconds.", "")
        if self._loaded_heavy_model and self._loaded_heavy_model != target_model:
            await self.unload_model(self._loaded_heavy_model)

        url = f"{self.base_url}/api/chat"
        payload: Dict[str, object] = {
            "model": target_model,
            "messages": messages,
            "stream": False,
            "keep_alive": keep_alive,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": 3072,
            },
        }
        if think is not None and self._supports_think_toggle(target_model):
            payload["think"] = think

        last_error: Optional[Exception] = None
        client = self._get_client()
        for attempt in range(2):
            try:
                response = await client.post(url, json=payload, timeout=timeout_s)
                response.raise_for_status()
                data = response.json()
                self._loaded_heavy_model = target_model
                self.active_model = target_model
                self.last_model_used_at = time.time()
                self._record_success()
                msg = data.get("message", {}) or {}
                content, thinking = self._extract_think_and_content(
                    msg.get("content", ""),
                    msg.get("thinking", ""),
                )
                if not content and thinking:
                    content = thinking
                return content, thinking
            except httpx.ConnectError as e:
                last_error = e
                if attempt == 0:
                    logger.warning("⚠️ Ollama connection failed (attempt 1/2). Retrying in %ds...", int(_RETRY_DELAY))
                    await asyncio.sleep(_RETRY_DELAY)
                    continue
            except httpx.TimeoutException as e:
                self._record_failure()
                logger.error("⏱️ Ollama request timed out after %ds: %s", int(timeout_s), e)
                return ("My neural core is taking longer than expected. Please try again.", "")
            except httpx.HTTPStatusError as e:
                last_error = e
                status_code = e.response.status_code if e.response is not None else 0
                if attempt == 0 and status_code >= 500:
                    logger.warning(
                        "⚠️ Ollama HTTP %d for '%s' (attempt 1/2). Releasing embed VRAM and retrying...",
                        status_code, target_model,
                    )
                    if self.embed_model and self.embed_model != target_model:
                        await self.unload_model(self.embed_model)
                    await asyncio.sleep(0.8)
                    continue
                self._record_failure()
                logger.error("❌ Ollama HTTP error: %s", e)
                return ("I am currently unable to reach my local neural core. Please ensure Ollama is running.", "")
            except httpx.HTTPError as e:
                self._record_failure()
                logger.error("❌ Ollama HTTP error: %s", e)
                return ("I am currently unable to reach my local neural core. Please ensure Ollama is running.", "")

        self._record_failure()
        logger.error("❌ Ollama connection failed after retry: %s", last_error)
        return ("I am currently unable to reach my local neural core. Please ensure Ollama is running.", "")

    async def generate_response(
        self,
        messages: List[Dict[str, object]],
        temperature: float = 0.55,
        max_tokens: int = 360,
        preferred_model: Optional[str] = None,
        fallbacks: Sequence[str] = (),
        think: Optional[bool] = False,
        timeout_s: float = _LLM_REQUEST_TIMEOUT,
    ) -> str:
        """Resolves best model and falls back cleanly if the primary engine fails or host RAM is critical."""
        target_model = await self.resolve_model(preferred=preferred_model, fallbacks=fallbacks)
        target_model = self._apply_ram_guard(target_model, self._tags_cache)
        content, _thinking = await self._post_chat_full(
            target_model,
            list(messages),
            temperature,
            max_tokens,
            timeout_s=timeout_s,
            think=think,
        )
        if "unable to reach" in content.lower() and self.circuit_state() != "open":
            for fb in fallbacks:
                if fb != target_model:
                    logger.info("Falling back from '%s' to '%s' for resilience.", target_model, fb)
                    fb_content, _ = await self._post_chat_full(
                        fb, list(messages), temperature, max_tokens, timeout_s=timeout_s, think=False
                    )
                    if "unable to reach" not in fb_content.lower():
                        return fb_content
        return content

    async def generate_reasoning_response(
        self,
        messages: List[Dict[str, object]],
        temperature: float = 0.45,
        max_tokens: int = 1400,
        preferred_model: Optional[str] = None,
        fallbacks: Sequence[str] = (),
    ) -> Tuple[str, str]:
        """Runs chain-of-thought reasoning (Mode 3 Scholar auto-route) returning (final_answer, thinking_trace)."""
        target_model = await self.resolve_model(preferred=preferred_model, fallbacks=fallbacks)
        return await self._post_chat_full(
            target_model,
            list(messages),
            temperature,
            max_tokens,
            timeout_s=90.0,
            think=True,
        )

    async def generate_multimodal_response(
        self,
        messages: List[Dict[str, object]],
        media_b64_list: Sequence[str],
        preferred_model: Optional[str] = "gemma4:e4b",
        fallbacks: Sequence[str] = ("qwen3.5:9b",),
        temperature: float = 0.35,
        max_tokens: int = 520,
    ) -> str:
        """Sends image(s) or WAV audio clip(s) to Gemma 4 E4B inside Ollama's multimodal `images` array."""
        target_model = await self.resolve_model(preferred=preferred_model, fallbacks=fallbacks)
        payload_msgs = [dict(m) for m in messages]
        attached = False
        for i in range(len(payload_msgs) - 1, -1, -1):
            if payload_msgs[i].get("role") == "user":
                payload_msgs[i] = {**payload_msgs[i], "images": list(media_b64_list)}
                attached = True
                break
        if not attached:
            payload_msgs.append({"role": "user", "content": "Analyze this media.", "images": list(media_b64_list)})

        content, _thinking = await self._post_chat_full(
            target_model,
            payload_msgs,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_s=90.0,
            think=False,
        )
        return content

    async def stream_response(
        self,
        messages: List[Dict[str, object]],
        temperature: float = 0.55,
        max_tokens: int = 320,
        preferred_model: Optional[str] = None,
        fallbacks: Sequence[str] = (),
        think: Optional[bool] = False,
    ) -> AsyncGenerator[str, None]:
        """Streams content tokens from the resolved local model with circuit-breaker & RAM-pressure protection."""
        if self.circuit_state() == "open":
            yield "My neural core is briefly cooling down after repeated errors. Please try again in a few seconds."
            return

        url = f"{self.base_url}/api/chat"
        target_model = await self.resolve_model(preferred=preferred_model, fallbacks=fallbacks)
        target_model = self._apply_ram_guard(target_model, self._tags_cache)
        if self._loaded_heavy_model and self._loaded_heavy_model != target_model:
            await self.unload_model(self._loaded_heavy_model)

        payload: Dict[str, object] = {
            "model": target_model,
            "messages": messages,
            "stream": True,
            "keep_alive": "15m",
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": 3072,
            },
        }
        if think is not None and self._supports_think_toggle(target_model):
            payload["think"] = think

        client = self._get_client()
        for attempt in range(2):
            yielded_any = False
            try:
                async with client.stream("POST", url, json=payload, timeout=60.0) as response:
                    response.raise_for_status()
                    self._loaded_heavy_model = target_model
                    self.active_model = target_model
                    self.last_model_used_at = time.time()
                    async for line in response.aiter_lines():
                        if line:
                            chunk = json.loads(line)
                            msg = chunk.get("message", {}) or {}
                            content = msg.get("content", "")
                            if content:
                                yielded_any = True
                                yield content
                self._record_success()
                return
            except httpx.HTTPStatusError as e:
                status_code = e.response.status_code if e.response is not None else 0
                if attempt == 0 and not yielded_any and status_code >= 500:
                    logger.warning(
                        "⚠️ Streaming Ollama HTTP %d for '%s' (attempt 1/2). Releasing embed VRAM and retrying...",
                        status_code, target_model,
                    )
                    if self.embed_model and self.embed_model != target_model:
                        await self.unload_model(self.embed_model)
                    await asyncio.sleep(0.8)
                    continue
                self._record_failure()
                raise
            except (httpx.HTTPError, json.JSONDecodeError):
                self._record_failure()
                raise

    async def embed_text(self, text: str) -> Optional[List[float]]:
        """Generates a 768-D semantic vector using nomic-embed-text:v1.5."""
        clean = (text or "").strip()
        if not clean:
            return None
        try:
            client = self._get_client()
            r = await client.post(
                f"{self.base_url}/api/embed",
                json={"model": self.embed_model, "input": clean[:4000], "keep_alive": "30m"},
                timeout=15.0,
            )
            r.raise_for_status()
            embs = r.json().get("embeddings", [])
            if embs and isinstance(embs[0], list):
                return [float(x) for x in embs[0]]
        except Exception as e:
            logger.debug("Semantic embed skipped (%s)", e)
        return None
