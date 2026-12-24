"""
KAKU Bridge — Connection Manager, Rate Limiter & Runtime State
Encapsulates WebSocket registries, sliding-window IP throttling, latency metrics,
and build-mtime tracking used for stale-server auto-recycling.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Dict, List, Set

from fastapi import WebSocket

logger = logging.getLogger("KakuBridge")

WS_PING_INTERVAL = 20
WS_PING_TIMEOUT = 10
STATUS_CACHE_TTL = 10.0


class SlidingWindowRateLimiter:
    """In-memory per-IP sliding-window request limiter."""

    def __init__(self, max_requests: int = 40, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._store: Dict[str, List[float]] = defaultdict(list)

    def is_limited(self, ip: str) -> bool:
        now = time.time()
        if len(self._store) > 512:
            stale_ips = [k for k, v in self._store.items() if not v or (now - v[-1]) >= self.window_seconds]
            for k in stale_ips:
                self._store.pop(k, None)
        kept = [t for t in self._store[ip] if now - t < self.window_seconds]
        if len(kept) >= self.max_requests:
            self._store[ip] = kept
            return True
        kept.append(now)
        self._store[ip] = kept
        return False


class ConnectionManager:
    """Tracks active audio and event WebSockets and manages broadcast delivery."""

    def __init__(self):
        self.active_audio_sockets: Set[WebSocket] = set()
        self.active_event_sockets: Set[WebSocket] = set()
        self.audio_in_queue: asyncio.Queue = asyncio.Queue()

    async def connect_audio(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_audio_sockets.add(websocket)
        logger.info("Audio node connected. Total audio nodes: %d", len(self.active_audio_sockets))

    def disconnect_audio(self, websocket: WebSocket) -> None:
        self.active_audio_sockets.discard(websocket)
        logger.info("Audio node disconnected. Total audio nodes: %d", len(self.active_audio_sockets))

    async def connect_event(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_event_sockets.add(websocket)
        logger.info("Event node connected. Total event nodes: %d", len(self.active_event_sockets))

    def disconnect_event(self, websocket: WebSocket) -> None:
        self.active_event_sockets.discard(websocket)

    async def broadcast_event(self, message: dict) -> None:
        payload = dict(message)
        payload.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        for ws in list(self.active_event_sockets):
            try:
                await ws.send_json(payload)
            except Exception:
                self.disconnect_event(ws)

    async def send_audio_to_clients(self, audio_bytes: bytes) -> None:
        """Sends synthesized speech (TTS) bytes to all connected audio nodes."""
        for ws in list(self.active_audio_sockets):
            try:
                await ws.send_bytes(audio_bytes)
            except Exception:
                self.disconnect_audio(ws)

    async def send_audio_control(self, control: dict) -> None:
        """Sends JSON mode/stop control frames to all connected audio nodes."""
        txt = json.dumps(control)
        for ws in list(self.active_audio_sockets):
            try:
                await ws.send_text(txt)
            except Exception:
                self.disconnect_audio(ws)

    def drain_audio_queue(self) -> None:
        while not self.audio_in_queue.empty():
            try:
                self.audio_in_queue.get_nowait()
            except Exception:
                break


class BridgeMetrics:
    """Tracks server uptime, turn counts, rolling response latency, and cached status."""

    def __init__(self):
        self.server_start_time: float = time.time()
        self.total_turns_processed: int = 0
        self.response_latencies_ms: deque[float] = deque(maxlen=50)
        self.status_cache: dict = {
            "ts": 0.0,
            "llm_reachable": False,
            "llm_model": None,
            "memory_stats": None,
        }
        self.model_transition_state: dict = {
            "state": "ready",
            "model": "",
            "target_model": "",
        }
        self.manual_mode_selected: bool = False

    def record_turn(self, elapsed_ms: float) -> None:
        self.response_latencies_ms.append(elapsed_ms)
        self.total_turns_processed += 1

    def avg_response_ms(self) -> float:
        if not self.response_latencies_ms:
            return 0.0
        return round(sum(self.response_latencies_ms) / len(self.response_latencies_ms), 1)

    def uptime_seconds(self) -> float:
        return round(time.time() - self.server_start_time, 1)


def compute_code_build_mtime(root_dir: str) -> float:
    """Computes newest source mtime across core server, brain, tool, and audio modules."""
    paths: List[str] = []
    for folder in (
        os.path.join(root_dir, "bridge"),
        os.path.join(root_dir, "brain", "agent"),
        os.path.join(root_dir, "brain", "tools"),
    ):
        if os.path.isdir(folder):
            for entry in os.listdir(folder):
                if entry.endswith(".py"):
                    paths.append(os.path.join(folder, entry))
    paths.extend([
        os.path.join(root_dir, "brain", "llm", "client.py"),
        os.path.join(root_dir, "brain", "memory", "memory_manager.py"),
        os.path.join(root_dir, "brain", "stt", "whisper_engine.py"),
        os.path.join(root_dir, "brain", "tts", "tts_engine.py"),
        os.path.join(root_dir, "brain", "modes", "mode_manager.py"),
        os.path.join(root_dir, "laptop", "audio_node.py"),
        os.path.join(root_dir, "config", "settings.py"),
    ])
    return max((os.path.getmtime(p) for p in paths if os.path.isfile(p)), default=0.0)
