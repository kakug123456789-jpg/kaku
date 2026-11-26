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
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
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
_recording_voice_sample: bool = False

# ---------------------------------------------------------------------------
# Rate limiter — simple in-memory sliding-window per IP
# ---------------------------------------------------------------------------
_RATE_LIMIT_MAX_REQUESTS = 10      # max requests per window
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
# Speech Turn Handler
# ---------------------------------------------------------------------------

async def handle_speech_turn(audio_bytes: bytes):
    """Processes an accumulated turn of speech through STT, Agent reasoning, and TTS."""
    global _total_turns_processed
    if not agent:
        return
    turn_start = time.time()
    try:
        # Step 1: STT Transcription (safe — returns "" on failure or Mode 1 lockdown)
        if not agent.mode_manager.can_use_mic():
            return
        user_text = await asyncio.to_thread(agent.transcribe_safe, audio_bytes)
        if not user_text.strip():
            logger.info("Audio segment analyzed; no distinct speech transcribed.")
            return

        logger.info("🎙️ Transcribed user speech: '%s'", user_text)
        await manager.broadcast_event({"event": "transcription", "text": user_text})

        # Step 2: Agent Cognition & Tool Dispatch
        prev_mode = agent.mode_manager.active_mode_id
        reply_text = await agent.handle_user_input(user_text)
        options = list(getattr(agent, "last_options", []) or [])
        logger.info("🤖 Agent response: '%s'", reply_text)
        await manager.broadcast_event({
            "event": "response",
            "text": reply_text,
            "options": options,
            "source": "voice",
        })
        if agent.mode_manager.active_mode_id != prev_mode:
            await _notify_mode_changed()

        # Step 3: Speech Synthesis (TTS) & Audio Output Streaming (blocked in Mode 1)
        if agent.mode_manager.can_use_speaker():
            tts_pcm = await asyncio.to_thread(agent.synthesize_safe, reply_text)
            if tts_pcm:
                logger.info("🔊 Streaming %d bytes synthesized audio to PC audio node...", len(tts_pcm))
                await manager.send_audio_to_clients(tts_pcm)

        elapsed_ms = (time.time() - turn_start) * 1000.0
        _response_latencies_ms.append(elapsed_ms)
        _total_turns_processed += 1
        logger.info("⚡ Speech turn completed in %.0f ms", elapsed_ms)
    except Exception as e:
        logger.error("Error processing speech turn: %s", e)


# ---------------------------------------------------------------------------
# Audio Pipeline Worker — adaptive VAD, buffer cap, timeout, error recovery
# ---------------------------------------------------------------------------

_MAX_BUFFER_SIZE = 5 * 1024 * 1024    # 5 MB maximum buffer to prevent memory blowup
_MAX_SPEECH_DURATION_S = 30.0          # Force-process if speech accumulates for >30s
_BASE_SPEECH_THRESHOLD = 500.0         # Baseline RMS threshold for 16-bit PCM voice detection
_MAX_ADAPTIVE_THRESHOLD = 2500.0       # Upper clamp so loud rooms don't deafen VAD


async def audio_pipeline_worker():
    """
    Continuous background loop that drains incoming PCM chunks from the tablet,
    applies adaptive Voice Activity Detection (RMS threshold + silence detection),
    and initiates conversational speech turns.
    """
    logger.info("⚡ Audio pipeline processing worker initiated.")
    speech_buffer = bytearray()
    silence_chunks = 0
    is_speaking = False
    speech_start_time: Optional[float] = None
    ambient_rms_window: deque[float] = deque(maxlen=50)

    MAX_SILENCE_CHUNKS = 8       # ~512ms silence before concluding speech turn
    MIN_SPEECH_BYTES = 16000     # ~0.5s minimum valid audio (16kHz 16-bit mono)

    while True:
        try:
            chunk = await manager.audio_in_queue.get()
            if _recording_voice_sample or (agent and not agent.mode_manager.can_use_mic()):
                speech_buffer.clear()
                silence_chunks = 0
                is_speaking = False
                speech_start_time = None
                continue
            if not chunk or len(chunk) < 2:
                continue

            samples = np.frombuffer(chunk, dtype=np.int16)
            if len(samples) == 0:
                continue
            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))

            # Adaptive speech threshold based on rolling ambient noise floor
            if ambient_rms_window:
                ambient_avg = sum(ambient_rms_window) / len(ambient_rms_window)
                speech_threshold = min(_MAX_ADAPTIVE_THRESHOLD, max(_BASE_SPEECH_THRESHOLD, ambient_avg * 2.2))
            else:
                speech_threshold = _BASE_SPEECH_THRESHOLD

            if rms > speech_threshold:
                if not is_speaking:
                    is_speaking = True
                    speech_start_time = time.time()
                    logger.info("🎙️ Speech detected (RMS: %.1f > %.1f). Accumulating...", rms, speech_threshold)
                    await manager.broadcast_event({"event": "speech_start", "rms": rms})
                speech_buffer.extend(chunk)
                silence_chunks = 0
            elif is_speaking:
                speech_buffer.extend(chunk)
                silence_chunks += 1
            else:
                ambient_rms_window.append(rms)

            # --- Guard: Maximum buffer size cap (5 MB) ---
            if is_speaking and len(speech_buffer) > _MAX_BUFFER_SIZE:
                logger.warning("⚠️ Speech buffer exceeded %d MB cap. Force-processing.", _MAX_BUFFER_SIZE // (1024 * 1024))
                await manager.broadcast_event({"event": "speech_end", "bytes": len(speech_buffer), "reason": "buffer_cap"})
                if len(speech_buffer) >= MIN_SPEECH_BYTES and agent:
                    asyncio.create_task(handle_speech_turn(bytes(speech_buffer)))
                speech_buffer.clear()
                silence_chunks = 0
                is_speaking = False
                speech_start_time = None
                continue

            # --- Guard: Maximum speech duration timeout (30s) ---
            if is_speaking and speech_start_time and (time.time() - speech_start_time) > _MAX_SPEECH_DURATION_S:
                logger.warning("⏱️ Speech accumulating for >%ds without silence break. Force-processing.", int(_MAX_SPEECH_DURATION_S))
                await manager.broadcast_event({"event": "speech_end", "bytes": len(speech_buffer), "reason": "timeout"})
                if len(speech_buffer) >= MIN_SPEECH_BYTES and agent:
                    asyncio.create_task(handle_speech_turn(bytes(speech_buffer)))
                speech_buffer.clear()
                silence_chunks = 0
                is_speaking = False
                speech_start_time = None
                continue

            # --- Normal end-of-speech detection ---
            if is_speaking and silence_chunks >= MAX_SILENCE_CHUNKS:
                logger.info("🛑 End of speech turn detected (%d bytes). Dispatching...", len(speech_buffer))
                await manager.broadcast_event({"event": "speech_end", "bytes": len(speech_buffer)})

                if len(speech_buffer) >= MIN_SPEECH_BYTES and agent:
                    asyncio.create_task(handle_speech_turn(bytes(speech_buffer)))

                speech_buffer.clear()
                silence_chunks = 0
                is_speaking = False
                speech_start_time = None

        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("💥 Audio pipeline worker error: %s. Resetting state.", e)
            speech_buffer.clear()
            silence_chunks = 0
            is_speaking = False
            speech_start_time = None
            await asyncio.sleep(0.05)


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
        await asyncio.to_thread(agent.stt.load_model)
    except Exception as e:
        logger.warning("⚠️ STT pre-load warning: %s", e)
    try:
        await agent.llm.warmup()
    except Exception as e:
        logger.warning("⚠️ LLM warmup warning: %s", e)
    try:
        await asyncio.to_thread(agent.tts.warmup_voice_clone)
    except Exception as e:
        logger.warning("⚠️ Voice clone warmup warning: %s", e)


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
        try:
            agent.tts.clone_client.close()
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


@app.get("/api/status")
async def api_status():
    """Returns a comprehensive server & agent status object."""
    stt_loaded = False
    tts_available = False
    llm_reachable = False
    llm_model = None
    memory_stats = None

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
        try:
            llm_reachable = await agent.llm.check_health()
            if llm_reachable:
                llm_model = await agent.llm.resolve_model()
            else:
                llm_model = agent.llm.model
        except Exception:
            pass
        try:
            memory_stats = agent.memory.get_stats()
        except Exception:
            pass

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
    """Starts PC audio daemon for Modes 2..6 or stops it for Mode 1 Lockdown."""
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
            content={"error": "Rate limit exceeded. Maximum 10 requests per minute."}
        )

    if not agent:
        return {"reply": "Neural core is currently initializing. Please stand by."}

    start_ts = time.time()
    prev_mode = agent.mode_manager.active_mode_id
    reply = await agent.handle_user_input(req.message)
    options = list(getattr(agent, "last_options", []) or [])
    elapsed_ms = (time.time() - start_ts) * 1000.0
    _response_latencies_ms.append(elapsed_ms)
    _total_turns_processed += 1

    if agent.mode_manager.active_mode_id != prev_mode:
        await _notify_mode_changed()

    if req.speak and agent.mode_manager.can_use_speaker() and manager.active_audio_sockets:
        tts_pcm = await asyncio.to_thread(agent.synthesize_safe, reply)
        if tts_pcm:
            await manager.send_audio_to_clients(tts_pcm)

    await manager.broadcast_event({
        "event": "response",
        "text": reply,
        "options": options,
        "source": "api",
    })
    return {"reply": reply, "options": options, "latency_ms": round(elapsed_ms, 1)}


@app.get("/api/telemetry")
async def api_telemetry():
    cpu = 0
    ram = 0
    ram_total_gb = 0.0
    battery = "Desktop"
    try:
        import psutil
        cpu = psutil.cpu_percent()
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
# Mode-Specific Workspace Endpoints (Modes 3, 4, 5, 6)
# ---------------------------------------------------------------------------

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


@app.post("/api/studio/scaffold")
async def api_studio_scaffold(req: StudioScaffoldRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok, err = agent.mode_manager.check_capability("files")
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
# Voice Cloning Endpoints (Record / Upload / Toggle / Test)
# ---------------------------------------------------------------------------

class VoiceUploadRequest(BaseModel):
    filename: str
    audio_b64: str


class VoiceToggleRequest(BaseModel):
    mode: str  # "cloned" or "piper"


class VoiceTestRequest(BaseModel):
    text: str = "Hello, my voice is now calibrated and cloned to match yours."


@app.get("/api/voice-clone/status")
async def voice_clone_status():
    if not agent:
        return {"engine_installed": False, "has_sample": False, "active_mode": "piper"}
    return agent.tts.get_voice_status()


@app.post("/api/voice-clone/record")
async def voice_clone_record():
    """Records 8 seconds from the laptop microphone, saves user_voice.wav, and activates cloned voice."""
    global _recording_voice_sample
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready yet."})
    if not agent.mode_manager.can_use_mic():
        return JSONResponse(status_code=403, content={"ok": False, "error": "Microphone access is blocked in Mode 1 (Text-Only Lockdown)."})

    from scripts.record_voice_sample import record_voice_sample
    _recording_voice_sample = True
    try:
        saved_path = await asyncio.to_thread(record_voice_sample, agent.tts.sample_path, 8.0, 24000)
    except Exception as e:
        return JSONResponse(status_code=500, content={"ok": False, "error": f"Recording failed: {e}"})
    finally:
        _recording_voice_sample = False

    res = agent.tts.set_voice_mode("cloned")
    # Warm up model in background
    asyncio.create_task(asyncio.to_thread(agent.tts.warmup_voice_clone))
    return {"ok": True, "saved_path": saved_path, **agent.tts.get_voice_status(), "switch_result": res}


@app.post("/api/voice-clone/upload")
async def voice_clone_upload(req: VoiceUploadRequest):
    """Accepts any base64-encoded audio clip, converts to 24kHz mono WAV via FFmpeg, and activates cloned voice."""
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready yet."})
    import base64
    import shutil
    import subprocess
    import tempfile

    raw_bytes = base64.b64decode(req.audio_b64)
    ext = os.path.splitext(req.filename or "clip.wav")[1] or ".wav"
    os.makedirs(os.path.dirname(agent.tts.sample_path), exist_ok=True)

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        candidate = r"D:\ffmpeg-7.1.1-essentials_build\ffmpeg-7.1.1-essentials_build\bin\ffmpeg.exe"
        if os.path.isfile(candidate):
            ffmpeg_bin = candidate

    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf:
        tf.write(raw_bytes)
        tmp_in = tf.name

    try:
        if ffmpeg_bin:
            subprocess.run(
                [ffmpeg_bin, "-y", "-i", tmp_in, "-ac", "1", "-ar", "24000", "-t", "15", agent.tts.sample_path],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif ext.lower() == ".wav":
            with open(agent.tts.sample_path, "wb") as out_f:
                out_f.write(raw_bytes)
        else:
            return JSONResponse(status_code=400, content={"ok": False, "error": "FFmpeg not found to convert non-WAV audio."})
    finally:
        if os.path.exists(tmp_in):
            os.remove(tmp_in)

    res = agent.tts.set_voice_mode("cloned")
    asyncio.create_task(asyncio.to_thread(agent.tts.warmup_voice_clone))
    return {"ok": True, **agent.tts.get_voice_status(), "switch_result": res}


@app.post("/api/voice-clone/toggle")
async def voice_clone_toggle(req: VoiceToggleRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready yet."})
    return agent.tts.set_voice_mode(req.mode)


@app.post("/api/voice-clone/test")
async def voice_clone_test(req: VoiceTestRequest):
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready yet."})
    if not agent.mode_manager.can_use_speaker():
        return JSONResponse(status_code=403, content={"ok": False, "error": "Speaker output is blocked in Mode 1 (Text-Only Lockdown)."})
    pcm = await asyncio.to_thread(agent.synthesize_safe, req.text)
    if pcm and manager.active_audio_sockets:
        await manager.send_audio_to_clients(pcm)
        return {"ok": True, "bytes": len(pcm), **agent.tts.get_voice_status()}
    if pcm:
        # Play locally on host speaker if no audio node is connected
        try:
            import sounddevice as sd
            arr = np.frombuffer(pcm, dtype=np.int16)
            await asyncio.to_thread(lambda: sd.play(arr, samplerate=16000, blocking=True))
        except Exception:
            pass
        return {"ok": True, "bytes": len(pcm), **agent.tts.get_voice_status()}
    return {"ok": False, "error": "TTS synthesis returned empty audio."}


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
