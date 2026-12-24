"""
KAKU — Autonomic Vitals, Homeostasis & Self-Healing Engine
Monitors every internal organ (Brain, GPU VRAM, Ears/Watchdog, Voice, SQLite Memory,
System Resources) and executes safe, non-destructive self-healing repairs.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("KakuVitals")

_GPU_CACHE_TTL = 15.0
_MEM_HEALTH_CACHE_TTL = 30.0
_gpu_cache: Dict[str, Any] = {"ts": 0.0, "data": None}
_mem_health_cache: Dict[str, Any] = {"ts": 0.0, "data": None, "db_path": ""}


def invalidate_vitals_cache() -> None:
    """Clears cached organ probes so the next vitals check reads fresh hardware/DB state."""
    _gpu_cache["ts"] = 0.0
    _gpu_cache["data"] = None
    _mem_health_cache["ts"] = 0.0
    _mem_health_cache["data"] = None
    _mem_health_cache["db_path"] = ""


def _probe_gpu_vram(force_refresh: bool = False) -> Dict[str, Any]:
    """Non-blocking best-effort NVIDIA VRAM probe via nvidia-smi (cached 15s, silent window)."""
    now = time.time()
    if not force_refresh and _gpu_cache["data"] is not None and (now - _gpu_cache["ts"]) < _GPU_CACHE_TTL:
        return _gpu_cache["data"]
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=2.5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0 or not res.stdout.strip():
            result: Dict[str, Any] = {"available": False}
        else:
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            if len(parts) < 4:
                result = {"available": False}
            else:
                used_mb, total_mb, util_pct = float(parts[1]), float(parts[2]), float(parts[3])
                result = {
                    "available": True,
                    "name": parts[0],
                    "used_mb": round(used_mb),
                    "total_mb": round(total_mb),
                    "free_mb": round(max(0.0, total_mb - used_mb)),
                    "used_pct": round((used_mb / total_mb) * 100.0, 1) if total_mb > 0 else 0.0,
                    "util_pct": round(util_pct, 1),
                }
    except Exception:
        result = {"available": False}
    _gpu_cache["ts"] = now
    _gpu_cache["data"] = result
    return result


def _probe_system_resources(root_dir: str) -> Dict[str, Any]:
    cpu_pct, ram_pct, ram_free_gb, disk_free_gb = 0.0, 0.0, 0.0, 0.0
    try:
        import psutil
        cpu_pct = float(psutil.cpu_percent(interval=None))
        vm = psutil.virtual_memory()
        ram_pct = float(vm.percent)
        ram_free_gb = round(vm.available / (1024 ** 3), 2)
    except Exception:
        pass
    try:
        usage = shutil.disk_usage(root_dir)
        disk_free_gb = round(usage.free / (1024 ** 3), 1)
    except Exception:
        pass
    return {
        "cpu_pct": round(cpu_pct, 1),
        "ram_pct": round(ram_pct, 1),
        "ram_free_gb": ram_free_gb,
        "disk_free_gb": disk_free_gb,
    }


async def collect_vitals(
    agent: Optional[Any],
    manager: Any,
    audio_pipeline: Any,
    metrics: Any,
    root_dir: str,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """Computes an honest, live 0–100 internal health score across all KAKU organs."""
    score = 100
    issues: List[str] = []

    # 1. Brain (Ollama + Circuit Breaker + Adaptive Routing)
    llm_ok = False
    cb_state = "closed"
    active_model = ""
    adaptive_routing_on = True
    routing_decision: Dict[str, Any] = {}
    if agent:
        try:
            llm_ok = await agent.llm.check_health()
        except Exception:
            llm_ok = False
        cb_state = agent.llm.circuit_state() if hasattr(agent.llm, "circuit_state") else "closed"
        active_model = agent.llm.active_model or agent._active_model_routing()[0]
        if hasattr(agent, "adaptive_routing_enabled"):
            adaptive_routing_on = bool(agent.adaptive_routing_enabled())
        routing_decision = dict(getattr(agent, "last_routing_decision", {}) or {})
    if not agent:
        score -= 40
        issues.append("Agent core not initialized")
    elif not llm_ok:
        score -= 30
        issues.append("Ollama neural core unreachable")
    if cb_state == "open":
        score -= 15
        issues.append("LLM circuit breaker open (cooling down)")

    # 2. GPU VRAM (TTL cached 15s to avoid spawning nvidia-smi repeatedly)
    gpu = await asyncio.to_thread(_probe_gpu_vram, force_refresh)
    if not gpu.get("available"):
        gpu = {
            **gpu,
            "cpu_fallback_note": "No NVIDIA GPU detected — running STT/LLM on CPU (expect higher latency).",
        }
        issues.append(gpu["cpu_fallback_note"])
    elif gpu.get("used_pct", 0) >= 94:
        score -= 8
        issues.append("GPU VRAM pressure high (>94%)")

    # 3. Ears & Watchdog
    audio_nodes = len(manager.active_audio_sockets)
    stt_ready = bool(agent and agent.stt is not None and agent.stt.model is not None)
    stt_device = getattr(agent.stt, "active_device", "unloaded") if agent else "unloaded"
    turn_age_s = audio_pipeline.current_turn_age_s() if hasattr(audio_pipeline, "current_turn_age_s") else 0.0
    if turn_age_s > 60:
        score -= 10
        issues.append(f"Speech turn running unusually long ({int(turn_age_s)}s)")
    if agent and agent.mode_manager.can_use_mic() and audio_nodes == 0:
        score -= 12
        issues.append("Voice mode active but audio node disconnected")

    # 4. Voice (Piper TTS)
    tts_ready = bool(
        agent and agent.tts is not None and (agent.tts._voice is not None or os.path.exists(agent.tts.model_path))
    )
    if agent and not tts_ready:
        score -= 10
        issues.append("Piper TTS voice unavailable")

    # 5. Memory (SQLite WAL Integrity, TTL cached 30s)
    mem_health = {"ok": False, "journal_mode": "unknown", "integrity": "unavailable", "semantic_vectors": 0}
    if agent:
        now = time.time()
        db_path = getattr(agent.memory, "db_path", "")
        if (
            not force_refresh
            and _mem_health_cache["data"] is not None
            and _mem_health_cache["db_path"] == db_path
            and (now - _mem_health_cache["ts"]) < _MEM_HEALTH_CACHE_TTL
        ):
            mem_health = _mem_health_cache["data"]
        else:
            try:
                mem_health = await asyncio.to_thread(agent.memory.health_check)
                _mem_health_cache["ts"] = now
                _mem_health_cache["data"] = mem_health
                _mem_health_cache["db_path"] = db_path
            except Exception as exc:
                mem_health = {"ok": False, "journal_mode": "unknown", "integrity": str(exc), "semantic_vectors": 0}
    if not mem_health.get("ok"):
        score -= 20
        issues.append("SQLite memory integrity warning")

    # 6. Host Resources
    resources = await asyncio.to_thread(_probe_system_resources, root_dir)
    if resources["ram_pct"] >= 92:
        score -= 8
        free_note = f" ({resources['ram_free_gb']} GB free — prefer llama3.2:3b)" if resources.get("ram_free_gb") else ""
        issues.append(f"System RAM usage high (>92%){free_note}")
    if resources["disk_free_gb"] > 0 and resources["disk_free_gb"] < 2.0:
        score -= 10
        issues.append("Low disk space (<2 GB free)")

    score = max(0, min(100, int(score)))
    status = "healthy" if score >= 80 else ("degraded" if score >= 50 else "critical")

    return {
        "score": score,
        "status": status,
        "issues": issues,
        "uptime_seconds": metrics.uptime_seconds(),
        "avg_response_ms": metrics.avg_response_ms(),
        "total_turns": metrics.total_turns_processed,
        "organs": {
            "brain": {
                "ok": llm_ok,
                "model": active_model,
                "circuit_breaker": cb_state,
                "adaptive_routing_enabled": adaptive_routing_on,
                "routing": routing_decision,
                "idle_unload": (
                    agent.llm.get_idle_status()
                    if agent and hasattr(agent.llm, "get_idle_status")
                    else {}
                ),
            },
            "gpu": gpu,
            "ears": {
                "ok": stt_ready or not (agent and agent.mode_manager.can_use_mic()),
                "audio_nodes": audio_nodes,
                "stt_loaded": stt_ready,
                "stt_device": stt_device or "standby",
                "turn_age_s": round(turn_age_s, 1),
                "watchdog_recoveries": getattr(audio_pipeline, "watchdog_recoveries", 0),
                "vad": audio_pipeline.get_vad_status() if hasattr(audio_pipeline, "get_vad_status") else {},
            },
            "voice": {"ok": tts_ready, "backend": "WASAPI / MME"},
            "memory": mem_health,
            "resources": resources,
            "study_cache": (
                agent.study.get_cache_stats()
                if agent and hasattr(agent, "study") and hasattr(agent.study, "get_cache_stats")
                else {}
            ),
        },
    }


async def run_self_heal(
    agent: Optional[Any],
    audio_pipeline: Any,
    metrics: Any,
    root_dir: str,
) -> Dict[str, Any]:
    """Performs safe, non-destructive self-healing across KAKU's internal subsystems."""
    actions: List[str] = []

    # 1. Release wedged speech turn lock if active too long
    age = audio_pipeline.current_turn_age_s() if hasattr(audio_pipeline, "current_turn_age_s") else 0.0
    if audio_pipeline.turn_in_progress and age > 20.0:
        await audio_pipeline.interrupt_speaking("self_heal")
        actions.append(f"Released stalled speech lock ({int(age)}s)")
    else:
        actions.append("Speech pipeline lock healthy")

    if not agent:
        return {"ok": False, "actions": actions + ["Agent core not ready yet"]}

    # 2. Reset LLM circuit breaker & refresh installed model catalog
    if hasattr(agent.llm, "reset_circuit"):
        agent.llm.reset_circuit()
    models = await agent.llm.get_available_models(force_refresh=True)
    metrics.status_cache["ts"] = 0.0
    actions.append(f"Reset LLM circuit breaker ({len(models)} models discovered)")

    # 3. SQLite WAL checkpoint, optimize & rolling online backup
    try:
        opt_ok = await asyncio.to_thread(agent.memory.optimize_and_check)
        backup_dir = os.path.join(root_dir, "data", "backups")
        backup_path = await asyncio.to_thread(agent.memory.backup_database, backup_dir, 3)
        b_name = os.path.basename(backup_path) if backup_path else "skipped"
        actions.append(f"Memory optimized (ok={opt_ok}) & backed up ({b_name})")
    except Exception as exc:
        actions.append(f"Memory repair warning: {exc}")

    # 4. Refresh laptop app/file index & reclaim unused Python objects
    import gc
    collected = gc.collect()
    actions.append(f"Reclaimed {collected} unreferenced memory objects")
    try:
        msg = await asyncio.to_thread(agent.tools.refresh_index)
        actions.append(msg)
    except Exception as exc:
        actions.append(f"Index refresh warning: {exc}")

    invalidate_vitals_cache()
    return {"ok": True, "actions": actions}
