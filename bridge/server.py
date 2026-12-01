"""
KAKU — Low-Latency Bridge Server (FastAPI + WebSockets)
Connects the PC audio daemon (microphone & speakers) and Mission Control UI
to the KAKU AI reasoning engine ("The Brain").
"""

import asyncio
import logging
import os
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Set, Optional

import numpy as np
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Ensure pythonw.exe (stdout/stderr None) and Windows consoles work cleanly
if sys.stdout is None or sys.stderr is None:
    _log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "temp")
    os.makedirs(_log_dir, exist_ok=True)
    _log_f = open(os.path.join(_log_dir, "kaku_server.log"), "a", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = _log_f
    if sys.stderr is None:
        sys.stderr = _log_f

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [BridgeServer] %(message)s",
    datefmt="%H:%M:%S"
)
logger = logging.getLogger("KakuBridge")

app = FastAPI(title="Kaku Bridge Server", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Server-wide state & latency metrics
# ---------------------------------------------------------------------------
_server_start_time: float = time.time()
_total_turns_processed: int = 0
_response_latencies_ms: deque[float] = deque(maxlen=50)

# ---------------------------------------------------------------------------
# Rate limiter — simple in-memory sliding-window per IP
# ---------------------------------------------------------------------------
_RATE_LIMIT_MAX_REQUESTS = 40      # max requests per window
_RATE_LIMIT_WINDOW_SECONDS = 60    # window size in seconds
_rate_limit_store: dict[str, list[float]] = defaultdict(list)


def _is_rate_limited(ip: str) -> bool:
    """Returns True if *ip* has exceeded the per-minute request quota."""
    now = time.time()
    timestamps = _rate_limit_store[ip]
    _rate_limit_store[ip] = [t for t in timestamps if now - t < _RATE_LIMIT_WINDOW_SECONDS]
    if len(_rate_limit_store[ip]) >= _RATE_LIMIT_MAX_REQUESTS:
        return True
    _rate_limit_store[ip].append(now)
    return False


# ---------------------------------------------------------------------------
# WebSocket Connection Manager
# ---------------------------------------------------------------------------

_WS_PING_INTERVAL = 20   # seconds between pings
_WS_PING_TIMEOUT = 10    # seconds to wait for pong before disconnect


class ConnectionManager:
    def __init__(self):
        self.active_audio_sockets: Set[WebSocket] = set()
        self.active_event_sockets: Set[WebSocket] = set()
        self.audio_in_queue: asyncio.Queue = asyncio.Queue()

    async def connect_audio(self, websocket: WebSocket):
        await websocket.accept()
        self.active_audio_sockets.add(websocket)
        logger.info("⚡ Audio node connected. Total audio nodes: %d", len(self.active_audio_sockets))

    def disconnect_audio(self, websocket: WebSocket):
        self.active_audio_sockets.discard(websocket)
        logger.info("❌ Audio node disconnected. Total audio nodes: %d", len(self.active_audio_sockets))

    async def connect_event(self, websocket: WebSocket):
        await websocket.accept()
        self.active_event_sockets.add(websocket)
        logger.info("📡 Event node connected. Total event nodes: %d", len(self.active_event_sockets))

    def disconnect_event(self, websocket: WebSocket):
        self.active_event_sockets.discard(websocket)

    async def broadcast_event(self, message: dict):
        payload = dict(message)
        payload.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        for ws in list(self.active_event_sockets):
            try:
                await ws.send_json(payload)
            except Exception:
                self.disconnect_event(ws)

    async def send_audio_to_clients(self, audio_bytes: bytes):
        """Sends synthesized speech (TTS) bytes out to all connected audio nodes."""
        for ws in list(self.active_audio_sockets):
            try:
                await ws.send_bytes(audio_bytes)
            except Exception:
                self.disconnect_audio(ws)

    async def send_audio_control(self, control: dict):
        """Sends JSON mode-control frames to connected audio nodes."""
        import json
        txt = json.dumps(control)
        for ws in list(self.active_audio_sockets):
            try:
                await ws.send_text(txt)
            except Exception:
                self.disconnect_audio(ws)


from brain.agent.core import KakuAgent

manager = ConnectionManager()
agent: Optional[KakuAgent] = None
_agent_error: Optional[str] = None
pipeline_task: Optional[asyncio.Task] = None
_agent_retry_task: Optional[asyncio.Task] = None


# ---------------------------------------------------------------------------
# Graceful agent recovery — retry initialization every 30s
# ---------------------------------------------------------------------------

async def _agent_retry_loop():
    """Background loop that retries KakuAgent initialization every 30 seconds."""
    global agent, _agent_error
    while agent is None:
        await asyncio.sleep(30)
        try:
            logger.info("🔄 Retrying KakuAgent initialization...")
            agent = KakuAgent()
            _agent_error = None
            logger.info("✅ KakuAgent successfully initialized on retry.")
            return
        except Exception as e:
            _agent_error = str(e)
            logger.warning("⚠️ KakuAgent retry failed: %s. Will retry in 30s.", e)


# ---------------------------------------------------------------------------
# Speech Turn Handler (Single-Flight + Echo Gate)
# ---------------------------------------------------------------------------

_turn_in_progress: bool = False
_ignore_audio_until: float = 0.0


async def handle_speech_turn(audio_bytes: bytes):
    """Processes an accumulated speech turn with streaming LLM -> sentence TTS pipelining."""
    global _total_turns_processed, _turn_in_progress, _ignore_audio_until
    if not agent or _turn_in_progress:
        return
    _turn_in_progress = True
    turn_start = time.time()
    try:
        if not agent.mode_manager.can_use_mic():
            return
        user_text = await asyncio.to_thread(agent.transcribe_safe, audio_bytes)
        if not user_text.strip():
            logger.info("Audio segment analyzed; no distinct speech transcribed.")
            return

        stt_ms = (time.time() - turn_start) * 1000.0
        logger.info("🎙️ Transcribed (%.0fms): '%s'", stt_ms, user_text)
        await manager.broadcast_event({"event": "transcription", "text": user_text})

        prev_mode = agent.mode_manager.active_mode_id
        reply_text = ""
        options = []
        sources = []
        first_audio_sent = False
        can_speak = agent.mode_manager.can_use_speaker()

        async for item in agent.stream_user_input(user_text):
            if item.get("type") == "chunk":
                chunk_txt = item.get("text", "").strip()
                if chunk_txt and can_speak:
                    tts_pcm = await asyncio.to_thread(agent.synthesize_safe, chunk_txt)
                    if tts_pcm:
                        dur_s = len(tts_pcm) / 32000.0
                        _ignore_audio_until = max(_ignore_audio_until, time.time()) + dur_s + 0.25
                        if not first_audio_sent:
                            first_audio_sent = True
                            logger.info("⚡ First TTS audio streamed in %.0f ms (%d bytes).", (time.time() - turn_start) * 1000.0, len(tts_pcm))
                        await manager.send_audio_to_clients(tts_pcm)
            elif item.get("type") == "done":
                reply_text = item.get("text", "")
                options = list(item.get("options") or [])
                sources = list(item.get("sources") or [])

        if agent.mode_manager.active_mode_id != prev_mode:
            await _notify_mode_changed()

        logger.info("🤖 Agent response: '%s'", reply_text)
        await manager.broadcast_event({
            "event": "response",
            "text": reply_text,
            "options": options,
            "sources": sources,
            "source": "voice",
        })

        elapsed_ms = (time.time() - turn_start) * 1000.0
        _response_latencies_ms.append(elapsed_ms)
        _total_turns_processed += 1
        logger.info("⚡ Speech turn completed in %.0f ms", elapsed_ms)
    except Exception as e:
        logger.error("Error processing speech turn: %s", e)
    finally:
        # Flush any buffered echo frames captured while thinking/speaking
        while not manager.audio_in_queue.empty():
            try:
                manager.audio_in_queue.get_nowait()
            except Exception:
                break
        _turn_in_progress = False


# ---------------------------------------------------------------------------
# Audio Pipeline Worker — low-latency adaptive VAD, buffer cap, timeout
# ---------------------------------------------------------------------------

_MAX_BUFFER_SIZE = 5 * 1024 * 1024    # 5 MB maximum buffer to prevent memory blowup
_MAX_SPEECH_DURATION_S = 30.0          # Force-process if speech accumulates for >30s
_BASE_SPEECH_THRESHOLD = 460.0         # Baseline RMS threshold for 16-bit PCM voice detection
_MAX_ADAPTIVE_THRESHOLD = 2200.0       # Upper clamp so loud rooms don't deafen VAD


async def audio_pipeline_worker():
    """
    Continuous low-latency loop that drains incoming 16kHz PCM chunks,
    applies adaptive Voice Activity Detection, and dispatches speech turns fast.
    """
    logger.info("⚡ Audio pipeline processing worker initiated (low-latency mode).")
    speech_buffer = bytearray()
    silence_bytes = 0
    is_speaking = False
    speech_start_time: Optional[float] = None
    ambient_rms_window: deque[float] = deque(maxlen=40)

    MAX_SILENCE_BYTES = 6400     # ~200ms silence at 16kHz 16-bit mono for snappy English turn-taking
    MIN_SPEECH_BYTES = 9600      # ~300ms minimum valid audio

    while True:
        try:
            chunk = await manager.audio_in_queue.get()
            if (
                _turn_in_progress
                or time.time() < _ignore_audio_until
                or (agent and not agent.mode_manager.can_use_mic())
            ):
                speech_buffer.clear()
                silence_bytes = 0
                is_speaking = False
                speech_start_time = None
                continue
            if not chunk or len(chunk) < 2:
                continue

            samples = np.frombuffer(chunk, dtype=np.int16)
            if len(samples) == 0:
                continue
            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))

            if ambient_rms_window:
                ambient_avg = sum(ambient_rms_window) / len(ambient_rms_window)
                speech_threshold = min(_MAX_ADAPTIVE_THRESHOLD, max(_BASE_SPEECH_THRESHOLD, ambient_avg * 2.1))
            else:
                speech_threshold = _BASE_SPEECH_THRESHOLD

            if rms > speech_threshold:
                if not is_speaking:
                    is_speaking = True
                    speech_start_time = time.time()
                    logger.info("🎙️ Speech detected (RMS: %.1f > %.1f). Accumulating...", rms, speech_threshold)
                    await manager.broadcast_event({"event": "speech_start", "rms": rms})
                speech_buffer.extend(chunk)
                silence_bytes = 0
            elif is_speaking:
                speech_buffer.extend(chunk)
                silence_bytes += len(chunk)
            else:
                ambient_rms_window.append(rms)

            if is_speaking and len(speech_buffer) > _MAX_BUFFER_SIZE:
                logger.warning("⚠️ Speech buffer exceeded %d MB cap. Force-processing.", _MAX_BUFFER_SIZE // (1024 * 1024))
                await manager.broadcast_event({"event": "speech_end", "bytes": len(speech_buffer), "reason": "buffer_cap"})
                if len(speech_buffer) >= MIN_SPEECH_BYTES and agent:
                    asyncio.create_task(handle_speech_turn(bytes(speech_buffer)))
                speech_buffer.clear()
                silence_bytes = 0
                is_speaking = False
                speech_start_time = None
                continue

            if is_speaking and speech_start_time and (time.time() - speech_start_time) > _MAX_SPEECH_DURATION_S:
                logger.warning("⏱️ Speech accumulating for >%ds without silence break. Force-processing.", int(_MAX_SPEECH_DURATION_S))
                await manager.broadcast_event({"event": "speech_end", "bytes": len(speech_buffer), "reason": "timeout"})
                if len(speech_buffer) >= MIN_SPEECH_BYTES and agent:
                    asyncio.create_task(handle_speech_turn(bytes(speech_buffer)))
                speech_buffer.clear()
                silence_bytes = 0
                is_speaking = False
                speech_start_time = None
                continue

            if is_speaking and silence_bytes >= MAX_SILENCE_BYTES:
                logger.info("🛑 End of speech turn detected (%d bytes). Dispatching...", len(speech_buffer))
                await manager.broadcast_event({"event": "speech_end", "bytes": len(speech_buffer)})

                if len(speech_buffer) >= MIN_SPEECH_BYTES and agent:
                    asyncio.create_task(handle_speech_turn(bytes(speech_buffer)))

                speech_buffer.clear()
                silence_bytes = 0
                is_speaking = False
                speech_start_time = None

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("💥 Audio pipeline worker error: %s. Resetting state.", e)
            speech_buffer.clear()
            silence_bytes = 0
            is_speaking = False
            speech_start_time = None
            await asyncio.sleep(0.03)


# ---------------------------------------------------------------------------
# Lifecycle Events
# ---------------------------------------------------------------------------

async def _warmup_agent():
    """Pre-loads STT, laptop app index, and local Ollama model in the background."""
    if not agent:
        return
    try:
        await asyncio.to_thread(agent.tools.refresh_index)
    except Exception as e:
        logger.warning("⚠️ Laptop index pre-load warning: %s", e)
    try:
        await asyncio.to_thread(agent.stt.warmup)
    except Exception as e:
        logger.warning("⚠️ STT pre-load warning: %s", e)
    try:
        await agent.llm.warmup()
    except Exception as e:
        logger.warning("⚠️ LLM warmup warning: %s", e)


@app.on_event("startup")
async def startup_event():
    global agent, _agent_error, pipeline_task, _agent_retry_task, _server_start_time
    _server_start_time = time.time()
    try:
        agent = KakuAgent()
        _agent_error = None
        logger.info("✅ KakuAgent successfully initialized.")
        asyncio.create_task(_warmup_agent())
    except Exception as e:
        _agent_error = str(e)
        logger.warning("⚠️ Could not initialize KakuAgent on startup (%s). Starting retry loop.", e)
        _agent_retry_task = asyncio.create_task(_agent_retry_loop())
    pipeline_task = asyncio.create_task(audio_pipeline_worker())


@app.on_event("shutdown")
async def shutdown_event():
    global pipeline_task, _agent_retry_task
    if pipeline_task:
        pipeline_task.cancel()
    if _agent_retry_task:
        _agent_retry_task.cancel()
    if agent:
        try:
            agent.memory.end_session()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Static files & web dashboard
# ---------------------------------------------------------------------------

WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
if os.path.exists(WEB_DIR):
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


class ChatRequest(BaseModel):
    message: str
    speak: bool = False


@app.get("/")
@app.get("/dashboard")
async def serve_dashboard():
    index_path = os.path.join(WEB_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"message": "KAKU Bridge Server Online. Web dashboard not found."}


@app.get("/health")
async def health_check():
    return {
        "status": "online",
        "audio_nodes_connected": len(manager.active_audio_sockets),
        "event_nodes_connected": len(manager.active_event_sockets),
        "agent_ready": agent is not None
    }


_STATUS_CACHE_TTL = 10.0
_status_cache: dict = {"ts": 0.0, "llm_reachable": False, "llm_model": None, "memory_stats": None}


@app.get("/api/status")
async def api_status():
    """Returns a comprehensive server & agent status object (cached 10s for zero UI polling lag)."""
    stt_loaded = False
    tts_available = False
    llm_reachable = _status_cache["llm_reachable"]
    llm_model = _status_cache["llm_model"]
    memory_stats = _status_cache["memory_stats"]

    if agent:
        try:
            stt_loaded = agent.stt is not None
        except Exception:
            pass
        try:
            tts_available = agent.tts is not None and (
                agent.tts._voice is not None or os.path.exists(agent.tts.model_path)
            )
        except Exception:
            pass
        now = time.time()
        if (now - _status_cache["ts"]) >= _STATUS_CACHE_TTL or memory_stats is None:
            try:
                llm_reachable = await agent.llm.check_health()
                llm_model = await agent.llm.resolve_model() if llm_reachable else agent.llm.model
            except Exception:
                pass
            try:
                memory_stats = agent.memory.get_stats()
            except Exception:
                pass
            _status_cache.update({
                "ts": now,
                "llm_reachable": llm_reachable,
                "llm_model": llm_model,
                "memory_stats": memory_stats,
            })

    uptime = time.time() - _server_start_time

    return {
        "server": "online",
        "agent_ready": agent is not None,
        "agent_error": _agent_error,
        "stt_loaded": stt_loaded,
        "llm_reachable": llm_reachable,
        "llm_model": llm_model,
        "tts_available": tts_available,
        "uptime_seconds": round(uptime, 1),
        "total_turns_processed": _total_turns_processed,
        "audio_nodes": len(manager.active_audio_sockets),
        "event_nodes": len(manager.active_event_sockets),
        "memory_stats": memory_stats,
        "active_mode": agent.mode_manager.current.to_dict() if agent else None,
    }


async def _sync_pc_audio_node(mode_id: int):
    """Starts PC audio daemon for Modes 2..7 or stops it for Mode 1 Lockdown."""
    if os.environ.get("KAKU_DISABLE_AUDIO_SPAWN") == "1":
        return
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if mode_id == 1:
        def _stop():
            import subprocess
            ps_cmd = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.CommandLine -like '*--mode laptop*' -or $_.CommandLine -like '*audio_node.py*' } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        await asyncio.to_thread(_stop)
    elif len(manager.active_audio_sockets) == 0:
        import subprocess
        py_bin = os.path.join(root_dir, ".venv", "Scripts", "pythonw.exe")
        if not os.path.isfile(py_bin):
            py_bin = sys.executable
        subprocess.Popen(
            [py_bin, os.path.join(root_dir, "main.py"), "--mode", "laptop", "--host", "127.0.0.1", "--port", "8765"],
            cwd=root_dir,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


async def _notify_mode_changed():
    """Broadcasts mode change to Dashboard UI and hardware audio nodes."""
    if not agent:
        return
    mode_dict = agent.mode_manager.current.to_dict()
    await manager.broadcast_event({"event": "mode_changed", "mode": mode_dict})
    await manager.send_audio_control({
        "type": "mode_control",
        "mode_id": mode_dict["id"],
        "allow_mic": mode_dict["allow_mic"],
        "allow_speaker": mode_dict["allow_speaker"],
    })
    await _sync_pc_audio_node(mode_dict["id"])


class ModeSelectRequest(BaseModel):
    mode: int


@app.get("/api/modes")
async def api_list_modes():
    if not agent:
        from brain.modes.mode_manager import MODE_SPECS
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
        await _notify_mode_changed()
        logger.info("🎛️ Mode switched to %s", spec.name)
        return {"ok": True, **agent.mode_manager.list_modes_payload()}
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})


@app.get("/api/session-stats")
async def api_session_stats():
    """Returns session turn counts, uptime, and average end-to-end latency."""
    uptime = time.time() - _server_start_time
    avg_ms = (
        round(sum(_response_latencies_ms) / len(_response_latencies_ms), 1)
        if _response_latencies_ms
        else 0.0
    )
    return {
        "total_turns": _total_turns_processed,
        "uptime_seconds": round(uptime, 1),
        "avg_response_ms": avg_ms,
    }


@app.post("/api/chat")
async def api_chat(req: ChatRequest, request: Request):
    global _total_turns_processed
    client_ip = request.client.host if request.client else "unknown"
    if _is_rate_limited(client_ip):
        logger.warning("🚫 Rate limit exceeded for IP: %s", client_ip)
        return JSONResponse(
            status_code=429,
            content={"error": "Rate limit exceeded. Maximum 40 requests per minute."}
        )

    if not agent:
        return {"reply": "Neural core is currently initializing. Please stand by."}

    start_ts = time.time()
    prev_mode = agent.mode_manager.active_mode_id
    reply = await agent.handle_user_input(req.message)
    options = list(getattr(agent, "last_options", []) or [])
    sources = list(getattr(agent, "last_sources", []) or [])
    elapsed_ms = (time.time() - start_ts) * 1000.0
    _response_latencies_ms.append(elapsed_ms)
    _total_turns_processed += 1

    if agent.mode_manager.active_mode_id != prev_mode:
        await _notify_mode_changed()

    if req.speak and agent.mode_manager.can_use_speaker() and manager.active_audio_sockets:
        tts_pcm = await asyncio.to_thread(agent.synthesize_safe, reply)
        if tts_pcm:
            global _ignore_audio_until
            _ignore_audio_until = max(_ignore_audio_until, time.time()) + (len(tts_pcm) / 32000.0) + 0.25
            await manager.send_audio_to_clients(tts_pcm)

    await manager.broadcast_event({
        "event": "response",
        "text": reply,
        "options": options,
        "sources": sources,
        "source": "api",
    })
    return {"reply": reply, "options": options, "sources": sources, "latency_ms": round(elapsed_ms, 1)}


@app.post("/api/chat/clear")
async def api_chat_clear():
    if agent:
        agent.pending_clarification = None
        agent.last_options = []
        agent.last_sources = []
        agent.memory.start_fresh_session()
    return {"ok": True}


@app.get("/api/telemetry")
async def api_telemetry():
    cpu = 0
    ram = 0
    ram_total_gb = 0.0
    battery = "Desktop"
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
        "event_nodes_connected": len(manager.active_event_sockets)
    }


# ---------------------------------------------------------------------------
# Mode-Specific Workspace Endpoints (Modes 3, 4, 5, 6, 7)
# ---------------------------------------------------------------------------

class StudySearchRequest(BaseModel):
    query: str


@app.post("/api/study/search")
async def api_study_search(req: StudySearchRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("internet")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    res = await agent.study.search_and_gather(req.query)
    return {"ok": True, "query": res.get("query"), "sources": res.get("sources", [])}


@app.get("/api/tools/apps")
async def api_tools_apps():
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("apps")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    running = await asyncio.to_thread(agent.tools.list_running_apps)
    agent.tools._indexer._ensure_cache()
    return {
        "ok": True,
        "indexed_count": len(agent.tools._indexer._apps_cache),
        "running": running,
    }


class StudioScaffoldRequest(BaseModel):
    name: str
    template: str = "ml_pipeline"


class StudioSaveRequest(BaseModel):
    path: str
    content: str
    overwrite: bool = True


@app.get("/api/studio/files")
async def api_studio_files(path: str = ""):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("files")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})

    from brain.tools.project_studio import PROJECTS_ROOT
    target = agent.studio.resolve_path(path) if path.strip() else PROJECTS_ROOT
    if not agent.studio._is_safe_path(target):
        return JSONResponse(status_code=403, content={"ok": False, "error": "System directory access blocked."})
    os.makedirs(PROJECTS_ROOT, exist_ok=True)
    if not os.path.isdir(target):
        return {"ok": True, "path": target, "entries": []}

    entries = []
    for name in sorted(os.listdir(target))[:50]:
        full = os.path.join(target, name)
        is_dir = os.path.isdir(full)
        entries.append({
            "name": name,
            "path": full,
            "is_dir": is_dir,
            "size_kb": 0.0 if is_dir else round(os.path.getsize(full) / 1024.0, 1),
        })
    return {"ok": True, "path": target, "entries": entries}


@app.get("/api/studio/read")
async def api_studio_read(path: str):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("files")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    content = agent.studio.read_local_file(path, max_chars=4000)
    return {"ok": True, "path": path, "content": content}


@app.post("/api/studio/save")
async def api_studio_save(req: StudioSaveRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("file_write")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    status, msg = agent.studio.write_project_file(req.path, req.content, overwrite=req.overwrite)
    if status == "blocked":
        return JSONResponse(status_code=403, content={"ok": False, "error": msg})
    return {"ok": status == "written", "status": status, "message": msg}


@app.post("/api/studio/scaffold")
async def api_studio_scaffold(req: StudioScaffoldRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("file_write")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    msg = agent.studio.scaffold_aiml_project(req.name, req.template)
    return {"ok": True, "message": msg}


@app.get("/api/robotics/status")
async def api_robotics_status():
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("robotics")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    return {"ok": True, **agent.robotics.get_status()}


@app.post("/api/robotics/estop")
async def api_robotics_estop():
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("robotics")
    if not ok:
        return JSONResponse(status_code=403, content={"ok": False, "error": err})
    msg = agent.robotics.engage_estop()
    return {"ok": True, "message": msg, **agent.robotics.get_status()}


# ---------------------------------------------------------------------------
# WebSocket endpoints — with ping/pong keepalive
# ---------------------------------------------------------------------------

@app.websocket("/ws/audio")
async def websocket_audio_endpoint(websocket: WebSocket):
    await manager.connect_audio(websocket)
    if agent:
        try:
            import json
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
                    timeout=_WS_PING_INTERVAL + _WS_PING_TIMEOUT
                )
                if not agent or agent.mode_manager.can_use_mic():
                    await manager.audio_in_queue.put(data)
            except asyncio.TimeoutError:
                try:
                    await asyncio.wait_for(websocket.send_bytes(b""), timeout=_WS_PING_TIMEOUT)
                except Exception:
                    logger.warning("⏱️ Audio WebSocket keepalive timeout. Disconnecting.")
                    break
    except WebSocketDisconnect:
        manager.disconnect_audio(websocket)
    except Exception as e:
        logger.error("Audio WebSocket error: %s", e)
        manager.disconnect_audio(websocket)


@app.websocket("/ws/events")
async def websocket_events_endpoint(websocket: WebSocket):
    await manager.connect_event(websocket)
    try:
        while True:
            try:
                msg = await asyncio.wait_for(
                    websocket.receive_json(),
                    timeout=_WS_PING_INTERVAL + _WS_PING_TIMEOUT
                )
                if msg.get("event") == "pong":
                    continue
                logger.info("Received event: %s", msg)
                await manager.broadcast_event(msg)
            except asyncio.TimeoutError:
                try:
                    await asyncio.wait_for(
                        websocket.send_json({"event": "ping"}),
                        timeout=_WS_PING_TIMEOUT
                    )
                except Exception:
                    logger.warning("⏱️ Event WebSocket keepalive timeout. Disconnecting.")
                    break
    except WebSocketDisconnect:
        manager.disconnect_event(websocket)
    except Exception as e:
        logger.error("Event WebSocket error: %s", e)
        manager.disconnect_event(websocket)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("bridge.server:app", host="0.0.0.0", port=8765, reload=False)
