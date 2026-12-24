"""
KAKU — Low-Latency Bridge Server (FastAPI + WebSockets)
Lean HTTP/WS gateway connecting Mission Control UI and the local audio daemon
to KakuAgent. Delegates state management, audio VAD/barge-in, and media helpers
to `bridge.state`, `bridge.audio_pipeline`, and `bridge.media`.
"""

from __future__ import annotations

import asyncio
import base64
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
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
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
from brain.tools.project_studio import PROJECTS_ROOT
from bridge.audio_pipeline import AudioPipeline
from bridge.media import index_workspace_notes, normalize_audio_to_wav_b64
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


@asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    global agent, _agent_error, pipeline_task, watchdog_task, _agent_retry_task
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
    try:
        yield
    finally:
        for t in (pipeline_task, watchdog_task, _agent_retry_task):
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


class SessionRenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)


class ModeSelectRequest(BaseModel):
    mode: int = Field(..., ge=1, le=4)


class ModeModelRequest(BaseModel):
    mode: int = Field(..., ge=1, le=4)
    model: str = Field(default="", max_length=120)


class MultimodalAnalyzeRequest(BaseModel):
    media_b64: str = Field(..., min_length=1, max_length=16_500_000)
    media_type: str = Field(default="image", max_length=16)
    filename: str = Field(default="", max_length=255)
    prompt: str = Field(
        default="Inspect this input thoroughly and present your executive findings.",
        max_length=4000,
    )
    speak: bool = False


class MemoryIndexRequest(BaseModel):
    path: str = Field(default="", max_length=512)


class MemoryFactRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    value: str = Field(..., min_length=1, max_length=400)


class StudySearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=400)


class StudioScaffoldRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    template: str = Field(default="ml_pipeline", max_length=40)


class StudioSaveRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=512)
    content: str = Field(..., max_length=500000)
    overwrite: bool = True


class StudioDiffRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=512)
    content: str = Field(..., max_length=500000)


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
    try:
        effective = agent.mode_manager.set_mode_model(req.mode, req.model)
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


@app.get("/api/session-stats")
async def api_session_stats():
    return {
        "total_turns": metrics.total_turns_processed,
        "uptime_seconds": metrics.uptime_seconds(),
        "avg_response_ms": metrics.avg_response_ms(),
    }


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


@app.get("/api/sessions")
async def api_list_sessions():
    if not agent:
        return {"ok": True, "active_session_id": "", "sessions": []}
    return {
        "ok": True,
        "active_session_id": agent.memory.current_session_id,
        "sessions": agent.memory.list_sessions(limit=30),
    }


@app.post("/api/sessions/new")
async def api_new_session():
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    agent.pending_clarification = None
    agent.last_options = []
    agent.last_sources = []
    agent.last_thinking = ""
    sid = agent.memory.start_fresh_session()
    return {"ok": True, "session_id": sid, "sessions": agent.memory.list_sessions(limit=30)}


@app.get("/api/sessions/{session_id}")
async def api_get_session(session_id: str):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if not agent.memory.switch_session(session_id):
        return JSONResponse(status_code=404, content={"ok": False, "error": "Session not found."})
    agent.pending_clarification = None
    agent.last_options = []
    return {
        "ok": True,
        "session_id": session_id,
        "messages": agent.memory.get_session_messages(session_id),
    }


@app.patch("/api/sessions/{session_id}")
async def api_rename_session(session_id: str, req: SessionRenameRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok = agent.memory.rename_session(session_id, req.title)
    if not ok:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Session not found."})
    return {"ok": True, "sessions": agent.memory.list_sessions(limit=30)}


@app.post("/api/sessions/{session_id}/pin")
async def api_toggle_pin_session(session_id: str):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    pinned = agent.memory.toggle_pin_session(session_id)
    if pinned is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Session not found."})
    return {"ok": True, "pinned": pinned, "sessions": agent.memory.list_sessions(limit=30)}


@app.delete("/api/sessions/{session_id}")
async def api_delete_session(session_id: str):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    agent.memory.delete_session(session_id)
    return {
        "ok": True,
        "active_session_id": agent.memory.current_session_id,
        "sessions": agent.memory.list_sessions(limit=30),
    }


@app.get("/api/sessions/{session_id}/export")
async def api_export_session(session_id: str):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    import re as _re
    safe_id = _re.sub(r"[^a-zA-Z0-9_-]", "", session_id)[:12] or "session"
    md = agent.memory.export_session_markdown(session_id)
    return PlainTextResponse(
        content=md,
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="kaku-{safe_id}.md"'},
    )


@app.post("/api/chat/clear")
async def api_chat_clear():
    if agent:
        agent.pending_clarification = None
        agent.last_options = []
        agent.last_sources = []
        agent.last_thinking = ""
        agent.memory.start_fresh_session()
    return {"ok": True}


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
# Mode-Specific Workspace Endpoints (Modes 3..9)
# ---------------------------------------------------------------------------

@app.post("/api/multimodal/analyze")
async def api_multimodal_analyze(req: MultimodalAnalyzeRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if rate_limiter.is_limited(client_ip):
        return JSONResponse(status_code=429, content={"ok": False, "error": "Rate limit exceeded."})
    denied = _require_capability("multimodal")
    if denied:
        return denied

    raw_b64 = (req.media_b64 or "").strip()
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    if not raw_b64:
        return JSONResponse(status_code=400, content={"ok": False, "error": "No media payload provided."})

    try:
        raw_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid base64 media payload."})

    if len(raw_bytes) > 12 * 1024 * 1024:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Media file exceeds the 12 MB limit."})

    media_type = (req.media_type or "image").strip().lower()
    ext = os.path.splitext(req.filename or "")[1]
    try:
        if media_type == "audio":
            clean_b64 = await asyncio.to_thread(normalize_audio_to_wav_b64, raw_bytes, ext or "wav")
        else:
            clean_b64 = base64.b64encode(raw_bytes).decode("ascii")
    except Exception as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    start_ts = time.time()
    label = req.filename.strip() or f"uploaded {media_type}"
    reply = await agent.analyze_media(clean_b64, req.prompt, media_label=label)
    elapsed_ms = (time.time() - start_ts) * 1000.0

    if req.speak and agent.mode_manager.can_use_speaker() and manager.active_audio_sockets:
        tts_pcm = await asyncio.to_thread(agent.synthesize_safe, reply)
        if tts_pcm:
            audio_pipeline.extend_ignore_window(len(tts_pcm) / 32000.0)
            await manager.send_audio_to_clients(tts_pcm)

    active_model = agent.llm.active_model or agent._active_model_routing()[0]
    await manager.broadcast_event({
        "event": "response",
        "text": reply,
        "options": [],
        "sources": [],
        "thinking": str(getattr(agent, "last_thinking", "") or ""),
        "model": active_model,
        "source": "multimodal",
    })
    return {
        "ok": True,
        "reply": reply,
        "thinking": str(getattr(agent, "last_thinking", "") or ""),
        "model": active_model,
        "latency_ms": round(elapsed_ms, 1),
    }


@app.post("/api/memory/index")
async def api_memory_index(req: MemoryIndexRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if rate_limiter.is_limited(client_ip):
        return JSONResponse(status_code=429, content={"ok": False, "error": "Rate limit exceeded."})
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if agent.mode_manager.active_mode_id not in (2, 3, 4):
        return JSONResponse(
            status_code=403,
            content={"ok": False, "error": "Semantic note indexing is unavailable in current mode."},
        )
    status_code, ok, detail = await index_workspace_notes(agent, req.path)
    if not ok:
        return JSONResponse(status_code=status_code, content={"ok": False, "error": detail})
    return {
        "ok": True,
        "indexed_chunks": int(detail),
        "embedding_model": agent.llm.embed_model,
    }


@app.get("/api/memory/facts")
async def api_list_memory_facts():
    if not agent:
        return {"ok": True, "facts": []}
    return {"ok": True, "facts": agent.memory.list_user_facts()}


@app.post("/api/memory/facts")
async def api_add_memory_fact(req: MemoryFactRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    import re as _re
    key = _re.sub(r"[^a-z0-9_]+", "_", req.key.strip().lower()).strip("_")[:48]
    if not key or key in ("active_mode", "mode_model_overrides"):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Reserved or invalid memory key."})
    agent.memory.set_preference(key, req.value.strip())
    return {"ok": True, "facts": agent.memory.list_user_facts()}


@app.delete("/api/memory/facts/{key}")
async def api_delete_memory_fact(key: str):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if key in ("active_mode", "mode_model_overrides"):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Cannot delete internal key."})
    deleted = agent.memory.delete_preference(key)
    if not deleted:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Memory fact not found."})
    return {"ok": True, "facts": agent.memory.list_user_facts()}


@app.post("/api/study/search")
async def api_study_search(req: StudySearchRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if rate_limiter.is_limited(client_ip):
        return JSONResponse(status_code=429, content={"ok": False, "error": "Rate limit exceeded."})
    denied = _require_capability("internet")
    if denied:
        return denied
    res = await agent.study.search_and_gather(req.query)
    return {"ok": True, "query": res.get("query"), "sources": res.get("sources", [])}


@app.get("/api/tools/apps")
async def api_tools_apps():
    denied = _require_capability("apps")
    if denied:
        return denied
    running = await asyncio.to_thread(agent.tools.list_running_apps)
    agent.tools._indexer._ensure_cache()
    return {
        "ok": True,
        "indexed_count": len(agent.tools._indexer._apps_cache),
        "running": running,
    }


@app.get("/api/studio/files")
async def api_studio_files(path: str = ""):
    denied = _require_capability("files")
    if denied:
        return denied
    if "\x00" in (path or ""):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    target = agent.studio.resolve_path(path) if path.strip() else PROJECTS_ROOT
    if not agent.studio._is_safe_path(target):
        return JSONResponse(status_code=403, content={"ok": False, "error": "System directory access blocked."})
    os.makedirs(PROJECTS_ROOT, exist_ok=True)
    if not os.path.isdir(target):
        return {"ok": True, "path": target, "parent": os.path.dirname(target), "entries": []}

    entries = []
    for name in sorted(os.listdir(target), key=lambda n: (not os.path.isdir(os.path.join(target, n)), n.lower()))[:80]:
        full = os.path.join(target, name)
        if not agent.studio._is_safe_path(full):
            continue
        is_dir = os.path.isdir(full)
        try:
            size_kb = 0.0 if is_dir else round(os.path.getsize(full) / 1024.0, 1)
        except OSError:
            size_kb = 0.0
        entries.append({
            "name": name,
            "path": full,
            "is_dir": is_dir,
            "size_kb": size_kb,
        })
    parent_dir = os.path.dirname(os.path.abspath(target))
    can_up = os.path.abspath(target) != os.path.abspath(parent_dir) and agent.studio._is_safe_path(parent_dir)
    return {"ok": True, "path": target, "parent": parent_dir if can_up else "", "entries": entries}


@app.get("/api/studio/read")
async def api_studio_read(path: str):
    """Returns raw file content (without CLI header prefixes) so editor saves stay exact."""
    denied = _require_capability("files")
    if denied:
        return denied
    if "\x00" in (path or ""):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    target = agent.studio.resolve_path(path)
    if not agent.studio._is_safe_path(target):
        return JSONResponse(status_code=403, content={"ok": False, "error": "System or credential path blocked."})
    if not os.path.isfile(target):
        return JSONResponse(status_code=404, content={"ok": False, "error": f"File not found: {target}"})
    max_chars = 120000
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read(max_chars + 1)
        truncated = len(raw) > max_chars
        return {
            "ok": True,
            "path": target,
            "content": raw[:max_chars],
            "truncated": truncated,
        }
    except Exception as exc:
        logger.error("Studio read error for %s: %s", target, exc)
        return JSONResponse(status_code=500, content={"ok": False, "error": "Could not read the requested file."})


@app.post("/api/studio/diff")
async def api_studio_diff(req: StudioDiffRequest):
    """Returns a unified diff comparing on-disk file vs proposed editor content (plus git status)."""
    import difflib
    denied = _require_capability("files")
    if denied:
        return denied
    if "\x00" in (req.path or ""):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    target = agent.studio.resolve_path(req.path)
    if not agent.studio._is_safe_path(target):
        return JSONResponse(status_code=403, content={"ok": False, "error": "System or credential path blocked."})
    if os.path.isfile(target):
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                disk_text = f.read(500000)
        except Exception as exc:
            logger.error("Diff read failed for %s: %s", target, exc)
            return JSONResponse(status_code=500, content={"ok": False, "error": "Could not read file for diff."})
    else:
        disk_text = ""

    diff_lines = list(
        difflib.unified_diff(
            disk_text.splitlines(),
            (req.content or "").splitlines(),
            fromfile=f"disk/{os.path.basename(target)}",
            tofile=f"proposed/{os.path.basename(target)}",
            lineterm="",
        )
    )
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))

    git_state = "untracked"
    parent_dir = os.path.dirname(target)
    if os.path.isdir(parent_dir):
        try:
            proc = subprocess.run(
                ["git", "status", "--porcelain", "--", target],
                cwd=parent_dir,
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                out = proc.stdout.strip()
                git_state = out[:2].strip() if out else "clean"
            else:
                git_state = "no_git"
        except Exception:
            git_state = "no_git"

    return {
        "ok": True,
        "path": target,
        "has_changes": bool(diff_lines),
        "added": added,
        "removed": removed,
        "git_state": git_state,
        "diff": "\n".join(diff_lines[:400]),
    }


@app.post("/api/studio/save")
async def api_studio_save(req: StudioSaveRequest):
    denied = _require_capability("file_write")
    if denied:
        return denied
    if "\x00" in (req.path or ""):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    status, msg = agent.studio.write_project_file(req.path, req.content, overwrite=req.overwrite)
    if status == "blocked":
        return JSONResponse(status_code=403, content={"ok": False, "error": msg})
    return {"ok": status == "written", "status": status, "message": msg}


@app.post("/api/studio/scaffold")
async def api_studio_scaffold(req: StudioScaffoldRequest):
    denied = _require_capability("file_write")
    if denied:
        return denied
    msg = agent.studio.scaffold_aiml_project(req.name, req.template)
    return {"ok": True, "message": msg}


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
