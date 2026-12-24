"""FastAPI router for workspace studio files, git diff, scaffold, apps, study search, and multimodal analysis."""

from __future__ import annotations

import asyncio
import base64
import difflib
import logging
import os
import subprocess
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.tools.project_studio import PROJECTS_ROOT
from bridge.media import normalize_audio_to_wav_b64

logger = logging.getLogger("KakuBridge")
router = APIRouter()


class MultimodalAnalyzeRequest(BaseModel):
    media_b64: str = Field(..., min_length=1, max_length=16_500_000)
    media_type: str = Field(default="image", max_length=16)
    filename: str = Field(default="", max_length=255)
    prompt: str = Field(
        default="Inspect this input thoroughly and present your executive findings.",
        max_length=4000,
    )
    speak: bool = False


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


def _srv():
    import bridge.server as srv
    return srv


@router.post("/api/multimodal/analyze")
async def api_multimodal_analyze(req: MultimodalAnalyzeRequest, request: Request):
    srv = _srv()
    client_ip = request.client.host if request.client else "unknown"
    if srv.rate_limiter.is_limited(client_ip):
        return JSONResponse(status_code=429, content={"ok": False, "error": "Rate limit exceeded."})
    denied = srv._require_capability("multimodal")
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

    agent = srv.agent
    start_ts = time.time()
    label = req.filename.strip() or f"uploaded {media_type}"
    reply = await agent.analyze_media(clean_b64, req.prompt, media_label=label)
    elapsed_ms = (time.time() - start_ts) * 1000.0

    if req.speak and agent.mode_manager.can_use_speaker() and srv.manager.active_audio_sockets:
        tts_pcm = await asyncio.to_thread(agent.synthesize_safe, reply)
        if tts_pcm:
            srv.audio_pipeline.extend_ignore_window(len(tts_pcm) / 32000.0)
            await srv.manager.send_audio_to_clients(tts_pcm)

    active_model = agent.llm.active_model or agent._active_model_routing()[0]
    await srv.manager.broadcast_event({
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


@router.post("/api/study/search")
async def api_study_search(req: StudySearchRequest, request: Request):
    srv = _srv()
    client_ip = request.client.host if request.client else "unknown"
    if srv.rate_limiter.is_limited(client_ip):
        return JSONResponse(status_code=429, content={"ok": False, "error": "Rate limit exceeded."})
    denied = srv._require_capability("internet")
    if denied:
        return denied
    res = await srv.agent.study.search_and_gather(req.query)
    return {"ok": True, "query": res.get("query"), "sources": res.get("sources", [])}


@router.get("/api/tools/apps")
async def api_tools_apps():
    srv = _srv()
    denied = srv._require_capability("apps")
    if denied:
        return denied
    running = await asyncio.to_thread(srv.agent.tools.list_running_apps)
    srv.agent.tools._indexer._ensure_cache()
    return {
        "ok": True,
        "indexed_count": len(srv.agent.tools._indexer._apps_cache),
        "running": running,
    }


@router.get("/api/studio/files")
async def api_studio_files(path: str = ""):
    srv = _srv()
    denied = srv._require_capability("files")
    if denied:
        return denied
    if "\x00" in (path or ""):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    studio = srv.agent.studio
    target = studio.resolve_path(path) if path.strip() else PROJECTS_ROOT
    if not studio._is_safe_path(target):
        return JSONResponse(status_code=403, content={"ok": False, "error": "System directory access blocked."})
    os.makedirs(PROJECTS_ROOT, exist_ok=True)
    if not os.path.isdir(target):
        return {"ok": True, "path": target, "parent": os.path.dirname(target), "entries": []}

    entries = []
    for name in sorted(os.listdir(target), key=lambda n: (not os.path.isdir(os.path.join(target, n)), n.lower()))[:80]:
        full = os.path.join(target, name)
        if not studio._is_safe_path(full):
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
    can_up = os.path.abspath(target) != os.path.abspath(parent_dir) and studio._is_safe_path(parent_dir)
    return {"ok": True, "path": target, "parent": parent_dir if can_up else "", "entries": entries}


@router.get("/api/studio/read")
async def api_studio_read(path: str):
    """Returns raw file content (without CLI header prefixes) so editor saves stay exact."""
    srv = _srv()
    denied = srv._require_capability("files")
    if denied:
        return denied
    if "\x00" in (path or ""):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    studio = srv.agent.studio
    target = studio.resolve_path(path)
    if not studio._is_safe_path(target):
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


@router.post("/api/studio/diff")
async def api_studio_diff(req: StudioDiffRequest):
    """Returns a unified diff comparing on-disk file vs proposed editor content (plus git status)."""
    srv = _srv()
    denied = srv._require_capability("files")
    if denied:
        return denied
    if "\x00" in (req.path or ""):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    studio = srv.agent.studio
    target = studio.resolve_path(req.path)
    if not studio._is_safe_path(target):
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


@router.post("/api/studio/save")
async def api_studio_save(req: StudioSaveRequest):
    srv = _srv()
    denied = srv._require_capability("file_write")
    if denied:
        return denied
    if "\x00" in (req.path or ""):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    status, msg = srv.agent.studio.write_project_file(req.path, req.content, overwrite=req.overwrite)
    if status == "blocked":
        return JSONResponse(status_code=403, content={"ok": False, "error": msg})
    return {"ok": status == "written", "status": status, "message": msg}


@router.post("/api/studio/scaffold")
async def api_studio_scaffold(req: StudioScaffoldRequest):
    srv = _srv()
    denied = srv._require_capability("file_write")
    if denied:
        return denied
    msg = srv.agent.studio.scaffold_aiml_project(req.name, req.template)
    return {"ok": True, "message": msg}
