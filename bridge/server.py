"""
KAKU — Low-Latency Bridge Server (FastAPI + WebSockets)
Lean HTTP/WS gateway connecting Mission Control UI and the local audio daemon
to KakuAgent. Delegates state management, audio VAD/barge-in, and media helpers
to `bridge.state`, `bridge.audio_pipeline`, and `bridge.media`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# Ensure pythonw.exe (stdout/stderr None) and Windows consoles log safely
if sys.stdout is None or sys.stderr is None:
    _log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "temp")
    os.makedirs(_log_dir, exist_ok=True)
    _log_f = open(os.path.join(_log_dir, "kaku_server.log"), "a", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = _log_f
    if sys.stderr is None:
        sys.stderr = _log_f

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [BridgeServer] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("KakuBridge")

from brain.agent.core import KakuAgent
from brain.llm.catalog import build_models_payload
from brain.modes.mode_manager import MODE_SPECS
from brain.stt.whisper_engine import FasterWhisperEngine
from bridge.audio_pipeline import AudioPipeline
from bridge.reminders import ReminderScheduler
from bridge.routes_goals import router as goals_router
from bridge.routes_memory import router as memory_router
from bridge.routes_plans import router as plans_router
from bridge.routes_sessions import router as sessions_router
from bridge.routes_studio import router as studio_router
from bridge.routes_study import router as study_router
from bridge.vitals import collect_vitals, run_self_heal
from bridge.state import (
    STATUS_CACHE_TTL,
    WS_PING_INTERVAL,
    WS_PING_TIMEOUT,
    BridgeMetrics,
    ConnectionManager,
    SlidingWindowRateLimiter,
    compute_code_build_mtime,
)

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(ROOT_DIR, "web")
_CODE_BUILD_MTIME: float = compute_code_build_mtime(ROOT_DIR)

manager = ConnectionManager()
metrics = BridgeMetrics()
rate_limiter = SlidingWindowRateLimiter(max_requests=40, window_seconds=60)

agent: Optional[KakuAgent] = None
_agent_error: Optional[str] = None
pipeline_task: Optional[asyncio.Task] = None
watchdog_task: Optional[asyncio.Task] = None
reminder_task: Optional[asyncio.Task] = None
idle_unload_task: Optional[asyncio.Task] = None
backup_task: Optional[asyncio.Task] = None
_agent_retry_task: Optional[asyncio.Task] = None
_model_switch_task: Optional[asyncio.Task] = None


async def _broadcast_model_status(model_name: str, state: str) -> None:
    metrics.model_transition_state.update({
        "state": state,
        "model": model_name if state == "ready" else metrics.model_transition_state.get("model", ""),
        "target_model": model_name,
    })
    metrics.status_cache["ts"] = 0.0
    if state == "ready" and model_name:
        metrics.status_cache["llm_model"] = model_name
    mode_id = agent.mode_manager.active_mode_id if agent else 1
    await manager.broadcast_event({
        "event": "model_status",
        "state": state,
        "model": model_name,
        "mode_id": mode_id,
    })


def _schedule_model_transition(debounce_s: float = 0.25) -> None:
    global _model_switch_task
    if not agent:
        return
    preferred, fallbacks, _ = agent._active_model_routing()
    if _model_switch_task and not _model_switch_task.done():
        _model_switch_task.cancel()

    async def _runner() -> None:
        try:
            await asyncio.sleep(debounce_s)
            await agent.llm.transition_to_model(
                preferred=preferred,
                fallbacks=fallbacks,
                on_status=_broadcast_model_status,
            )
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Smooth model transition warning: %s", exc)
            await _broadcast_model_status(preferred, "error")

    _model_switch_task = asyncio.create_task(_runner())


async def _sync_pc_audio_node(mode_id: int) -> None:
    """Starts PC audio daemon for Modes 2..4; gracefully stops it in Mode 1 via psutil."""
    if os.environ.get("KAKU_DISABLE_AUDIO_SPAWN") == "1":
        return
    if mode_id == 1:
        def _stop_psutil() -> None:
            try:
                import psutil
                for proc in psutil.process_iter(["pid", "cmdline"]):
                    cmd = " ".join(proc.info.get("cmdline") or []).lower()
                    if "--mode laptop" in cmd or "audio_node.py" in cmd:
                        proc.terminate()
            except Exception:
                pass
        asyncio.create_task(asyncio.to_thread(_stop_psutil))
    elif len(manager.active_audio_sockets) == 0:
        py_bin = os.path.join(ROOT_DIR, ".venv", "Scripts", "pythonw.exe")
        if not os.path.isfile(py_bin):
            py_bin = sys.executable
        subprocess.Popen(
            [py_bin, os.path.join(ROOT_DIR, "main.py"), "--mode", "laptop", "--host", "127.0.0.1", "--port", "8765"],
            cwd=ROOT_DIR,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


async def _notify_mode_changed() -> None:
    if not agent:
        return
    metrics.manual_mode_selected = True
    mode_dict = agent.mode_manager.mode_to_dict(agent.mode_manager.active_mode_id)
    await manager.broadcast_event({"event": "mode_changed", "mode": mode_dict})
    await manager.send_audio_control({
        "type": "mode_control",
        "mode_id": mode_dict["id"],
        "allow_mic": mode_dict["allow_mic"],
        "allow_speaker": mode_dict["allow_speaker"],
    })
    await _sync_pc_audio_node(mode_dict["id"])
    _schedule_model_transition()


audio_pipeline = AudioPipeline(
    manager=manager,
    metrics=metrics,
    get_agent=lambda: agent,
    on_mode_changed=_notify_mode_changed,
)

reminder_scheduler = ReminderScheduler(
    get_agent=lambda: agent,
    manager=manager,
)


async def _agent_retry_loop() -> None:
    global agent, _agent_error
    while agent is None:
        await asyncio.sleep(30)
        try:
            logger.info("Retrying KakuAgent initialization...")
            agent = KakuAgent()
            _agent_error = None
            logger.info("KakuAgent successfully initialized on retry.")
            return
        except Exception as exc:
            _agent_error = str(exc)
            logger.warning("KakuAgent retry failed: %s. Retrying in 30s.", exc)


async def _warmup_agent() -> None:
    if not agent:
        return
    for label, fn in (
        ("Laptop index", lambda: asyncio.to_thread(agent.tools.refresh_index)),
        ("STT", lambda: asyncio.to_thread(agent.stt.warmup)),
        ("TTS", lambda: asyncio.to_thread(agent.tts.synthesize_to_pcm, "Ready.")),
    ):
        try:
            await fn()
        except Exception as exc:
            logger.warning("%s pre-load warning: %s", label, exc)
    try:
        if not metrics.manual_mode_selected:
            preferred, fallbacks, _ = agent._active_model_routing()
            ok = await agent.llm.warmup(preferred=preferred, fallbacks=fallbacks)
            warm_model = agent.llm.active_model or preferred
            metrics.model_transition_state.update({
                "state": "ready" if ok else "error",
                "model": warm_model,
                "target_model": warm_model,
            })
    except Exception as exc:
        logger.warning("LLM warmup warning: %s", exc)
    try:
        await agent.llm.warmup_embeddings()
    except Exception as exc:
        logger.warning("Embedding warmup warning: %s", exc)


async def _idle_unload_loop(interval_s: float = 60.0) -> None:
    """Periodically evicts idle heavy Ollama models to reclaim host RAM/VRAM proactively."""
    while True:
        await asyncio.sleep(interval_s)
        if agent and hasattr(agent.llm, "unload_if_idle"):
            try:
                await agent.llm.unload_if_idle()
            except Exception as exc:
                logger.debug("Idle-unload tick skipped: %s", exc)


async def _periodic_backup_loop(interval_s: float = 3600.0, max_age_hours: float = 6.0) -> None:
    """Checks hourly and creates a rolling SQLite backup whenever the newest copy is >6h old."""
    backup_dir = os.path.join(ROOT_DIR, "data", "backups")
    while True:
        if agent and getattr(agent, "memory", None) is not None:
            try:
                dest = await asyncio.to_thread(agent.memory.backup_database_if_stale, backup_dir, max_age_hours, 3)
                if dest:
                    logger.info("Scheduled rolling SQLite backup saved: %s", os.path.basename(dest))
            except Exception as exc:
                logger.warning("Scheduled SQLite backup warning: %s", exc)
        await asyncio.sleep(interval_s)


@asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    global agent, _agent_error, pipeline_task, watchdog_task, reminder_task, idle_unload_task, backup_task, _agent_retry_task
    metrics.server_start_time = time.time()
    try:
        agent = await asyncio.to_thread(KakuAgent)
        _agent_error = None
        logger.info("KakuAgent initialized.")
        asyncio.create_task(_warmup_agent())
    except Exception as exc:
        _agent_error = str(exc)
        logger.warning("Could not initialize KakuAgent on startup (%s). Starting retry loop.", exc)
        _agent_retry_task = asyncio.create_task(_agent_retry_loop())
    pipeline_task = asyncio.create_task(audio_pipeline.run_worker())
    watchdog_task = asyncio.create_task(audio_pipeline.run_watchdog())
    reminder_task = asyncio.create_task(reminder_scheduler.run_loop())
    idle_unload_task = asyncio.create_task(_idle_unload_loop())
    backup_task = asyncio.create_task(_periodic_backup_loop())
    try:
        yield
    finally:
        for t in (pipeline_task, watchdog_task, reminder_task, idle_unload_task, backup_task, _agent_retry_task):
            if t:
                t.cancel()
        if agent:
            try:
                await agent.llm.aclose()
            except Exception:
                pass
            try:
                await agent.study.aclose()
            except Exception:
                pass
            try:
                agent.memory.end_session()
            except Exception:
                pass
            try:
                backup_dir = os.path.join(ROOT_DIR, "data", "backups")
                agent.memory.backup_database(backup_dir, max_backups=3)
            except Exception as exc:
                logger.warning("Shutdown SQLite backup skipped: %s", exc)


_LOCAL_ORIGINS = [
    "http://127.0.0.1:8765",
    "http://localhost:8765",
    "http://127.0.0.1:18765",
    "http://localhost:18765",
]

app = FastAPI(title="KAKU Bridge Server", version="2.2.0", lifespan=_app_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_LOCAL_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)


def _is_trusted_ws_origin(websocket: WebSocket) -> bool:
    """Blocks Cross-Site WebSocket Hijacking (CSWSH) from non-local browser origins."""
    origin = (websocket.headers.get("origin") or "").strip().lower()
    if not origin:
        # Native local daemons (e.g. laptop/audio_node.py) do not send browser Origin headers
        return True
    if origin in _LOCAL_ORIGINS:
        return True
    return origin.startswith(("http://127.0.0.1:", "https://127.0.0.1:", "http://localhost:", "https://localhost:"))


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    import uuid as _uuid
    req_id = _uuid.uuid4().hex[:8]
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self' ws://127.0.0.1:* ws://localhost:* "
        "wss://127.0.0.1:* wss://localhost:*; frame-src 'self' about:; base-uri 'none'; "
        "frame-ancestors 'none'; object-src 'none'",
    )
    response.headers["X-Request-ID"] = req_id
    response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.1f}"
    if elapsed_ms > 2500.0 and request.url.path != "/api/chat/stream":
        logger.warning("Slow request [%s] %s %s took %.0fms", req_id, request.method, request.url.path, elapsed_ms)
    return response


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    """Global fault shield: logs internals cleanly and returns structured JSON without crashing."""
    logger.exception("Unhandled error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content={"ok": False, "error": "An internal error occurred. Please retry or run Self-Heal in Vitals."},
    )

if os.path.exists(WEB_DIR):
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

app.include_router(sessions_router)
app.include_router(studio_router)
app.include_router(memory_router)
app.include_router(goals_router)
app.include_router(plans_router)
app.include_router(study_router)


# ---------------------------------------------------------------------------
# Request schemas (strictly validated)
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=16000)
    speak: bool = False
    response_style: str = Field(default="balanced", max_length=24)
    attachment_name: str = Field(default="", max_length=255)
    attachment_text: str = Field(default="", max_length=32000)


class SpeakRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=12000)


class ModeSelectRequest(BaseModel):
    mode: int = Field(..., ge=1, le=4)


class ModeModelRequest(BaseModel):
    mode: int = Field(..., ge=1, le=4)
    model: str = Field(default="", max_length=120)
    force_ram: bool = False


class AdaptiveRoutingRequest(BaseModel):
    enabled: bool


class VadOverrideRequest(BaseModel):
    override: Optional[float] = Field(default=None, ge=45.0, le=1800.0)


class StudyCacheOverrideRequest(BaseModel):
    ttl_s: Optional[float] = Field(default=None, ge=10.0, le=86400.0)


class WakeWordToggleRequest(BaseModel):
    enabled: bool


def _require_capability(capability: str) -> Optional[JSONResponse]:
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability(capability)
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    return None


# ---------------------------------------------------------------------------
# Core UI & System Endpoints
# ---------------------------------------------------------------------------

@app.get("/")
@app.get("/dashboard")
async def serve_dashboard():
    index_path = os.path.join(WEB_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"message": "KAKU Bridge Server Online. Web dashboard not found."}


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return JSONResponse(status_code=204, content=None)


@app.get("/health")
async def health_check():
    return {
        "status": "online",
        "audio_nodes_connected": len(manager.active_audio_sockets),
        "event_nodes_connected": len(manager.active_event_sockets),
        "agent_ready": agent is not None,
        "build_mtime": _CODE_BUILD_MTIME,
    }


@app.get("/api/status")
async def api_status():
    stt_loaded = False
    tts_available = False
    cache = metrics.status_cache
    llm_reachable = cache["llm_reachable"]
    llm_model = cache["llm_model"]
    memory_stats = cache["memory_stats"]

    if agent:
        stt_loaded = agent.stt is not None
        try:
            tts_available = agent.tts is not None and (
                agent.tts._voice is not None or os.path.exists(agent.tts.model_path)
            )
        except Exception:
            pass
        now = time.time()
        preferred, fallbacks, _ = agent._active_model_routing()
        if (now - cache["ts"]) >= STATUS_CACHE_TTL or memory_stats is None:
            try:
                llm_reachable = await agent.llm.check_health()
                llm_model = (
                    await agent.llm.resolve_model(preferred=preferred, fallbacks=fallbacks)
                    if llm_reachable
                    else (agent.llm.active_model or preferred)
                )
            except Exception:
                pass
            try:
                memory_stats = agent.memory.get_stats()
            except Exception:
                pass
            cache.update({
                "ts": now,
                "llm_reachable": llm_reachable,
                "llm_model": llm_model,
                "memory_stats": memory_stats,
            })

    active_mode_dict = agent.mode_manager.current.to_dict() if agent else None
    active_model_name = (agent.llm.active_model or llm_model) if agent else llm_model

    return {
        "server": "online",
        "agent_ready": agent is not None,
        "agent_error": _agent_error,
        "stt_loaded": stt_loaded,
        "llm_reachable": llm_reachable,
        "llm_model": llm_model,
        "active_model": active_model_name,
        "model_role": active_mode_dict.get("model_role", "") if active_mode_dict else "",
        "embedding_model": getattr(agent.llm, "embed_model", "") if agent else "",
        "transition_state": dict(metrics.model_transition_state),
        "tts_available": tts_available,
        "uptime_seconds": metrics.uptime_seconds(),
        "total_turns_processed": metrics.total_turns_processed,
        "audio_nodes": len(manager.active_audio_sockets),
        "event_nodes": len(manager.active_event_sockets),
        "memory_stats": memory_stats,
        "active_mode": active_mode_dict,
    }


@app.get("/api/modes")
async def api_list_modes():
    if not agent:
        return {
            "active_mode": MODE_SPECS[1].to_dict(),
            "modes": [MODE_SPECS[i].to_dict() for i in sorted(MODE_SPECS)],
            "privacy_rules": {"require_web_permission": True, "forbid_data_upload": True},
        }
    return agent.mode_manager.list_modes_payload()


@app.post("/api/modes/select")
async def api_select_mode(req: ModeSelectRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready yet."})
    try:
        spec = agent.mode_manager.set_mode(req.mode)
        agent.pending_clarification = None
        agent.last_options = []
        agent.last_sources = []
        agent.last_thinking = ""
        await _notify_mode_changed()
        logger.info("Mode switched to %s (%s)", spec.name, spec.primary_model)
        return {"ok": True, **agent.mode_manager.list_modes_payload()}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.get("/api/models")
async def api_list_models():
    """Lists installed Ollama models enriched with capability descriptions & per-mode overrides."""
    installed: list[str] = []
    if agent:
        try:
            installed = await agent.llm.get_available_models()
        except Exception:
            installed = []
    grouped = build_models_payload(installed, default_only_fallback=True)
    active_mode = agent.mode_manager.mode_to_dict(agent.mode_manager.active_mode_id) if agent else {
        **MODE_SPECS[1].to_dict(),
        "model_override": "",
        "effective_model": MODE_SPECS[1].primary_model,
    }
    overrides = (
        {str(k): v for k, v in sorted(agent.mode_manager.model_overrides.items())}
        if agent
        else {}
    )
    return {
        "ok": True,
        "installed_live": bool(installed),
        "chat_models": grouped["chat_models"],
        "background_models": grouped["background_models"],
        "active_mode": active_mode,
        "overrides": overrides,
    }


@app.post("/api/modes/model")
async def api_set_mode_model(req: ModeModelRequest):
    """Assigns or resets (empty string) the LLM model used for a specific mode (1..4)."""
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready yet."})
    if req.model.strip() and not req.force_ram and hasattr(agent.llm, "preflight_ram_check"):
        check = agent.llm.preflight_ram_check(req.model.strip())
        if check.get("warning"):
            return {"ok": False, "ram_warning": True, **check}
    try:
        prev_model = agent.mode_manager.get_model_for_mode(req.mode)
        effective = agent.mode_manager.set_mode_model(req.mode, req.model)
        if req.model.strip() and effective != prev_model and getattr(agent, "memory", None) is not None:
            try:
                agent.memory.record_mode_model_switch(req.mode, prev_model, effective)
            except Exception:
                pass
        metrics.status_cache["ts"] = 0.0
        if req.mode == agent.mode_manager.active_mode_id:
            metrics.status_cache["llm_model"] = effective
            await manager.broadcast_event({
                "event": "mode_changed",
                "mode": agent.mode_manager.mode_to_dict(agent.mode_manager.active_mode_id),
            })
            _schedule_model_transition()
        logger.info("Mode %d model updated to '%s'", req.mode, effective)
        return {
            "ok": True,
            "mode": req.mode,
            "effective_model": effective,
            **agent.mode_manager.list_modes_payload(),
        }
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.post("/api/chat")
async def api_chat(req: ChatRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if rate_limiter.is_limited(client_ip):
        logger.warning("Rate limit exceeded for IP: %s", client_ip)
        return JSONResponse(
            status_code=429,
            content={"error": "Rate limit exceeded. Maximum 40 requests per minute."},
        )

    if not agent:
        return {"reply": "Neural core is currently initializing. Please stand by."}

    matched_stop, trailing = FasterWhisperEngine.is_stop_stop(req.message)
    if matched_stop:
        await audio_pipeline.interrupt_speaking("stop_stop")
        if not trailing:
            return {
                "reply": "Stopped speaking. Listening.",
                "options": [],
                "sources": [],
                "thinking": "",
                "model": agent.llm.active_model or "",
                "latency_ms": 0.0,
            }

    start_ts = time.time()
    my_epoch = audio_pipeline.speech_epoch
    prev_mode = agent.mode_manager.active_mode_id
    try:
        reply = await agent.handle_user_input(req.message)
    except Exception as exc:
        logger.exception("Chat handler failed safely: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "reply": "I hit a temporary internal issue. Please try again."},
        )
    options = list(getattr(agent, "last_options", []) or [])
    sources = list(getattr(agent, "last_sources", []) or [])
    thinking = str(getattr(agent, "last_thinking", "") or "")
    active_model = agent.llm.active_model or agent._active_model_routing()[0]
    elapsed_ms = (time.time() - start_ts) * 1000.0
    metrics.record_turn(elapsed_ms)

    if agent.mode_manager.active_mode_id != prev_mode:
        await _notify_mode_changed()

    if req.speak and my_epoch == audio_pipeline.speech_epoch and agent.mode_manager.can_use_speaker() and manager.active_audio_sockets:
        tts_pcm = await asyncio.to_thread(agent.synthesize_safe, reply)
        if tts_pcm and my_epoch == audio_pipeline.speech_epoch:
            audio_pipeline.extend_ignore_window(len(tts_pcm) / 32000.0)
            await manager.send_audio_to_clients(tts_pcm)

    await manager.broadcast_event({
        "event": "response",
        "text": reply,
        "options": options,
        "sources": sources,
        "thinking": thinking,
        "model": active_model,
        "source": "api",
    })
    return {
        "reply": reply,
        "options": options,
        "sources": sources,
        "thinking": thinking,
        "model": active_model,
        "latency_ms": round(elapsed_ms, 1),
    }


@app.post("/api/chat/stream")
async def api_chat_stream(req: ChatRequest, request: Request):
    """True token-by-token SSE streaming chat endpoint (ChatGPT / Claude / Gemini style)."""
    client_ip = request.client.host if request.client else "unknown"
    if rate_limiter.is_limited(client_ip):
        return JSONResponse(status_code=429, content={"error": "Rate limit exceeded."})
    if not agent:
        return JSONResponse(status_code=503, content={"error": "Neural core initializing."})

    matched_stop, trailing = FasterWhisperEngine.is_stop_stop(req.message)
    if matched_stop:
        await audio_pipeline.interrupt_speaking("stop_stop")
        if not trailing:
            async def _stop_gen():
                payload = {"reply": "Stopped speaking. Listening.", "text": "Stopped speaking. Listening.", "options": [], "sources": [], "thinking": "", "model": agent.llm.active_model or "", "latency_ms": 0.0}
                yield f"event: done\ndata: {json.dumps(payload)}\n\n"
            return StreamingResponse(_stop_gen(), media_type="text/event-stream")

    attachment_ctx = ""
    if req.attachment_text.strip():
        label = (req.attachment_name or "attached_file").strip()
        attachment_ctx = f"[ATTACHED DOCUMENT: {label}]\n{req.attachment_text[:24000]}"

    async def _event_stream():
        start_ts = time.time()
        my_epoch = audio_pipeline.speech_epoch
        prev_mode = agent.mode_manager.active_mode_id
        try:
            async for item in agent.stream_tokens_ui(
                req.message,
                attachment_context=attachment_ctx,
                response_style=req.response_style,
            ):
                if await request.is_disconnected():
                    break
                ev_type = item.get("type", "token")
                if ev_type == "done":
                    elapsed_ms = (time.time() - start_ts) * 1000.0
                    metrics.record_turn(elapsed_ms)
                    if agent.mode_manager.active_mode_id != prev_mode:
                        await _notify_mode_changed()
                    reply_txt = str(item.get("text") or "")
                    if req.speak and reply_txt and my_epoch == audio_pipeline.speech_epoch and agent.mode_manager.can_use_speaker() and manager.active_audio_sockets:
                        async def _speak_bg(text_to_say: str, ep: int):
                            tts_pcm = await asyncio.to_thread(agent.synthesize_safe, text_to_say)
                            if tts_pcm and ep == audio_pipeline.speech_epoch:
                                audio_pipeline.extend_ignore_window(len(tts_pcm) / 32000.0)
                                await manager.send_audio_to_clients(tts_pcm)
                        asyncio.create_task(_speak_bg(reply_txt, my_epoch))
                yield f"event: {ev_type}\ndata: {json.dumps(item)}\n\n"
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error("SSE stream error: %s", exc)
            yield f"event: error\ndata: {json.dumps({'error': 'A temporary stream error occurred. Please retry.'})}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/audio/speak")
async def api_audio_speak(req: SpeakRequest):
    """Reads any message aloud on demand via Piper TTS when the active mode allows speakers."""
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("speaker")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    if not manager.active_audio_sockets:
        return JSONResponse(status_code=409, content={"ok": False, "error": "No audio node connected."})
    my_epoch = audio_pipeline.speech_epoch
    tts_pcm = await asyncio.to_thread(agent.synthesize_safe, req.text)
    if tts_pcm and my_epoch == audio_pipeline.speech_epoch:
        audio_pipeline.extend_ignore_window(len(tts_pcm) / 32000.0)
        await manager.send_audio_to_clients(tts_pcm)
    return {"ok": True, "bytes": len(tts_pcm or b"")}


@app.post("/api/audio/stop")
async def api_audio_stop():
    await audio_pipeline.interrupt_speaking("ui_stop")
    return {"ok": True, "stopped": True}


@app.get("/api/vitals")
async def api_vitals():
    """Live autonomic health check across all internal KAKU organs (0–100 score)."""
    return await collect_vitals(agent, manager, audio_pipeline, metrics, ROOT_DIR)


@app.post("/api/vitals/heal")
async def api_vitals_heal():
    """Runs safe non-destructive self-healing, WAL optimization & rolling backup."""
    return await run_self_heal(agent, audio_pipeline, metrics, ROOT_DIR)


@app.post("/api/vitals/adaptive-routing")
async def api_set_adaptive_routing(req: AdaptiveRoutingRequest):
    """Toggles complexity-based adaptive model routing on or off (persisted in SQLite)."""
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if hasattr(agent, "set_adaptive_routing"):
        enabled = agent.set_adaptive_routing(req.enabled)
    else:
        enabled = bool(req.enabled)
    return {"ok": True, "adaptive_routing_enabled": enabled}


@app.post("/api/vitals/vad")
async def api_set_vad_override(req: VadOverrideRequest):
    """Sets or clears (null) a manual mic VAD speech threshold override."""
    audio_pipeline.vad.set_override(req.override)
    return {"ok": True, "vad": audio_pipeline.get_vad_status()}


@app.post("/api/vitals/study-cache")
async def api_set_study_cache_ttl(req: StudyCacheOverrideRequest):
    """Sets or clears (null) a manual Scholar web-research cache TTL override (seconds)."""
    if not agent or not hasattr(agent, "study"):
        return JSONResponse(status_code=503, content={"ok": False, "error": "Study engine not ready."})
    agent.study.set_ttl_override(req.ttl_s)
    return {"ok": True, "study_cache": agent.study.get_cache_stats()}


@app.get("/api/vitals/wake-word")
async def api_get_wake_word_status():
    """Returns honest wake-word activation state (never silently always-on)."""
    if not agent or not getattr(agent, "wake_word", None):
        return {
            "ok": True,
            "enabled": False,
            "engine": "unavailable",
            "model_loaded": False,
            "openwakeword_installed": False,
            "onnxruntime_installed": False,
            "kill_switch": "Ctrl+Shift+M",
            "note": "Agent not ready.",
        }
    return {"ok": True, **agent.wake_word.get_status()}


@app.post("/api/vitals/wake-word")
async def api_set_wake_word(req: WakeWordToggleRequest):
    """Explicit opt-in toggle for wake-word gating (Modes 2/3 only; kill switch always allowed)."""
    if not agent or not getattr(agent, "wake_word", None):
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if req.enabled and agent.mode_manager.active_mode_id not in (2, 3):
        return JSONResponse(
            status_code=403,
            content={"ok": False, "error": "Wake-word activation is opt-in for Mode 2 (Assistant) or Mode 3 (Scholar) only."},
        )
    agent.wake_word.set_enabled(req.enabled)
    if getattr(agent, "memory", None):
        agent.memory.set_preference("wake_word_enabled", "on" if req.enabled else "off")
    return {"ok": True, **agent.wake_word.get_status()}


@app.get("/api/telemetry")
async def api_telemetry():
    cpu, ram, ram_total_gb, battery = 0, 0, 0.0, "Desktop"
    try:
        import psutil
        cpu = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        ram = vm.percent
        ram_total_gb = round(vm.total / (1024 ** 3), 1)
        b = psutil.sensors_battery()
        if b:
            battery = f"{b.percent}% ({'Charging' if b.power_plugged else 'Discharging'})"
    except Exception:
        pass

    return {
        "cpu_percent": cpu,
        "ram_percent": ram,
        "ram_total_gb": ram_total_gb,
        "cpu_cores": os.cpu_count() or 0,
        "battery": battery,
        "audio_nodes_connected": len(manager.active_audio_sockets),
        "event_nodes_connected": len(manager.active_event_sockets),
        "avg_response_ms": metrics.avg_response_ms(),
        "total_turns": metrics.total_turns_processed,
    }


# ---------------------------------------------------------------------------
# WebSocket Endpoints
# ---------------------------------------------------------------------------

@app.websocket("/ws/audio")
async def websocket_audio_endpoint(websocket: WebSocket):
    if not _is_trusted_ws_origin(websocket):
        logger.warning("Blocked untrusted /ws/audio Origin: %s", websocket.headers.get("origin"))
        await websocket.close(code=1008)
        return
    await manager.connect_audio(websocket)
    if agent:
        try:
            m = agent.mode_manager.current
            await websocket.send_text(json.dumps({
                "type": "mode_control",
                "mode_id": m.id,
                "allow_mic": m.allow_mic,
                "allow_speaker": m.allow_speaker,
            }))
        except Exception:
            pass
    try:
        while True:
            try:
                data = await asyncio.wait_for(
                    websocket.receive_bytes(),
                    timeout=WS_PING_INTERVAL + WS_PING_TIMEOUT,
                )
                if not agent or agent.mode_manager.can_use_mic():
                    await manager.audio_in_queue.put(data)
            except asyncio.TimeoutError:
                try:
                    await asyncio.wait_for(websocket.send_bytes(b""), timeout=WS_PING_TIMEOUT)
                except Exception:
                    logger.warning("Audio WebSocket keepalive timeout. Disconnecting.")
                    break
    except WebSocketDisconnect:
        manager.disconnect_audio(websocket)
    except Exception as exc:
        logger.error("Audio WebSocket error: %s", exc)
        manager.disconnect_audio(websocket)


@app.websocket("/ws/events")
async def websocket_events_endpoint(websocket: WebSocket):
    if not _is_trusted_ws_origin(websocket):
        logger.warning("Blocked untrusted /ws/events Origin: %s", websocket.headers.get("origin"))
        await websocket.close(code=1008)
        return
    await manager.connect_event(websocket)
    try:
        while True:
            try:
                msg = await asyncio.wait_for(
                    websocket.receive_json(),
                    timeout=WS_PING_INTERVAL + WS_PING_TIMEOUT,
                )
                if msg.get("event") == "pong":
                    continue
                # Do not blindly reflect arbitrary client JSON to all listeners (prevents event spoofing)
            except asyncio.TimeoutError:
                try:
                    await asyncio.wait_for(
                        websocket.send_json({"event": "ping"}),
                        timeout=WS_PING_TIMEOUT,
                    )
                except Exception:
                    logger.warning("Event WebSocket keepalive timeout. Disconnecting.")
                    break
    except WebSocketDisconnect:
        manager.disconnect_event(websocket)
    except Exception as exc:
        logger.error("Event WebSocket error: %s", exc)
        manager.disconnect_event(websocket)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("bridge.server:app", host="127.0.0.1", port=8765, reload=False)
