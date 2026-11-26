"""
KAKU — Local LLM Client (Ollama / llama.cpp)
Zero-cloud, high-throughput inference engine connector.
"""

import asyncio
import httpx
import logging
from typing import AsyncGenerator, Dict, List, Optional

logger = logging.getLogger("KakuLLM")

# Timeout for a single LLM request (seconds)
_LLM_REQUEST_TIMEOUT = 30.0
# Delay before retrying a failed connection (seconds)
_RETRY_DELAY = 2.0

# Preferred fallback order if the configured model is not pulled yet
_MODEL_PREFERENCE_ORDER = [
    "llama3.2:3b",
    "llama3.2",
    "qwen2.5",
    "mistral",
    "qwen3",
    "deepseek",
]


class OllamaClient:
    def __init__(self, base_url: str = "http://127.0.0.1:11434", model: str = "llama3.2:3b"):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.active_model: Optional[str] = None

    async def get_available_models(self) -> List[str]:
        """Returns list of installed Ollama model names, or empty list if unreachable."""
        url = f"{self.base_url}/api/tags"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(url)
                response.raise_for_status()
                data = response.json()
                return [m.get("name") for m in data.get("models", []) if m.get("name")]
        except Exception:
            return []

    async def resolve_model(self) -> str:
        """
        Ensures an installed Ollama model is selected.
        Uses configured self.model if available; otherwise falls back to best installed model.
        """
        available = await self.get_available_models()
        if not available:
            return self.model

        if self.model in available:
            self.active_model = self.model
            return self.model

        for pref in _MODEL_PREFERENCE_ORDER:
            for m in available:
                if pref in m.lower():
                    if self.active_model != m:
                        logger.warning(
                            "⚠️ Configured model '%s' not installed. Auto-selected '%s' from Ollama.",
                            self.model, m
                        )
                    self.active_model = m
                    return m

        self.active_model = available[0]
        logger.warning("⚠️ Configured model '%s' not installed. Falling back to '%s'.", self.model, self.active_model)
        return self.active_model

    async def check_health(self) -> bool:
        """Pings the Ollama /api/tags endpoint and returns True if reachable."""
        url = f"{self.base_url}/api/tags"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(url)
                response.raise_for_status()
                logger.debug("🩺 Ollama health check passed.")
                return True
        except Exception as e:
            logger.warning("🩺 Ollama health check failed: %s", e)
            return False

    async def warmup(self) -> bool:
        """Pre-loads the active model into Ollama memory so the first voice turn is fast."""
        target_model = await self.resolve_model()
        url = f"{self.base_url}/api/chat"
        payload: Dict[str, object] = {
            "model": target_model,
            "messages": [{"role": "user", "content": "hi"}],
            "stream": False,
            "keep_alive": "30m",
            "options": {"num_predict": 1},
        }
        if any(tag in target_model.lower() for tag in ("qwen3", "deepseek-r1")):
            payload["think"] = False
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                r = await client.post(url, json=payload)
                r.raise_for_status()
            logger.info("🔥 Ollama model '%s' warmed up in memory.", target_model)
            return True
        except Exception as e:
            logger.warning("⚠️ Ollama warmup failed (%s).", e)
            return False

    async def generate_response(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.6,
        max_tokens: int = 300
    ) -> str:
        """Sends chat history to local Ollama and returns complete response text.
        Retries once on connection error after a 2-second delay."""
        url = f"{self.base_url}/api/chat"
        target_model = await self.resolve_model()
        payload: Dict[str, object] = {
            "model": target_model,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens
            }
        }
        # Disable chain-of-thought thinking tokens on thinking models for low-latency voice output
        if any(tag in target_model.lower() for tag in ("qwen3", "deepseek-r1")):
            payload["think"] = False

        last_error: Optional[Exception] = None
        for attempt in range(2):  # Try up to 2 times (initial + 1 retry)
            async with httpx.AsyncClient(timeout=_LLM_REQUEST_TIMEOUT) as client:
                try:
                    response = await client.post(url, json=payload)
                    response.raise_for_status()
                    data = response.json()
                    return data.get("message", {}).get("content", "").strip()
                except httpx.ConnectError as e:
                    last_error = e
                    if attempt == 0:
                        logger.warning("⚠️ Ollama connection failed (attempt 1/2). Retrying in %ds...", int(_RETRY_DELAY))
                        await asyncio.sleep(_RETRY_DELAY)
                        continue
                except httpx.TimeoutException as e:
                    logger.error("⏱️ Ollama request timed out after %ds: %s", int(_LLM_REQUEST_TIMEOUT), e)
                    return "My neural core is taking longer than expected. Please try again."
                except httpx.HTTPError as e:
                    logger.error("❌ Ollama HTTP error: %s", e)
                    return "I am currently unable to reach my local neural core. Please ensure Ollama is running."

        # Exhausted retries on connection error
        logger.error("❌ Ollama connection failed after retry: %s", last_error)
        return "I am currently unable to reach my local neural core. Please ensure Ollama is running."

    async def stream_response(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.6
    ) -> AsyncGenerator[str, None]:
        """Streams tokens from local Ollama for low-latency voice synthesis pipelining."""
        url = f"{self.base_url}/api/chat"
        target_model = await self.resolve_model()
        payload: Dict[str, object] = {
            "model": target_model,
            "messages": messages,
            "stream": True,
            "options": {"temperature": temperature}
        }
        if any(tag in target_model.lower() for tag in ("qwen3", "deepseek-r1")):
            payload["think"] = False

        async with httpx.AsyncClient(timeout=60.0) as client:
            async with client.stream("POST", url, json=payload) as response:
                async for line in response.aiter_lines():
                    if line:
                        import json
                        chunk = json.loads(line)
                        content = chunk.get("message", {}).get("content", "")
                        if content:
                            yield content
