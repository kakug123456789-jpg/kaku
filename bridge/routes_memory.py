"""FastAPI router for semantic note indexing and persistent user memory facts."""

from __future__ import annotations

import json
import os
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.memory.memory_manager import INTERNAL_PREF_KEYS
from brain.memory.study_ingest import pypdf_available
from brain.modes.mode_manager import MODE_SPECS
from bridge.media import index_study_path

router = APIRouter()

_INTERNAL_FACT_KEYS = INTERNAL_PREF_KEYS


class MemoryIndexRequest(BaseModel):
    path: str = Field(default="", max_length=512)


class MemoryFactRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    value: str = Field(..., min_length=1, max_length=400)


class NudgeDismissRequest(BaseModel):
    mode: int = Field(default=1, ge=1, le=4)
    model: str = Field(default="", max_length=120)
    dismiss_key: str = Field(default="", max_length=120)


def _srv():
    import bridge.server as srv
    return srv


class StudySourceDeleteRequest(BaseModel):
    source_type: str = Field(..., min_length=1, max_length=32)
    source: str = Field(..., min_length=1, max_length=512)


@router.post("/api/memory/index")
async def api_memory_index(req: MemoryIndexRequest, request: Request):
    srv = _srv()
    client_ip = request.client.host if request.client else "unknown"
    if srv.rate_limiter.is_limited(client_ip):
        return JSONResponse(status_code=429, content={"ok": False, "error": "Rate limit exceeded."})
    agent = srv.agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if agent.mode_manager.active_mode_id not in (2, 3, 4):
        return JSONResponse(
            status_code=403,
            content={"ok": False, "error": "Semantic note indexing is unavailable in current mode."},
        )
    res = await index_study_path(agent, req.path, source_type="study_note")
    if not res["ok"]:
        return JSONResponse(status_code=int(res["status_code"]), content={"ok": False, "error": res.get("error", "Indexing failed.")})
    target = str(res.get("target") or "")
    if req.path.strip() and target and os.path.isdir(target) and getattr(agent, "memory", None):
        raw_dirs = agent.memory.get_preference("study_indexed_dirs", "[]") or "[]"
        try:
            dirs = json.loads(raw_dirs) if raw_dirs.startswith("[") else []
        except Exception:
            dirs = []
        if target not in dirs:
            dirs = [target] + [d for d in dirs if d != target][:9]
            agent.memory.set_preference("study_indexed_dirs", json.dumps(dirs))
    return {
        "ok": True,
        "indexed_chunks": int(res["indexed_chunks"]),
        "files_indexed": int(res["files_indexed"]),
        "skipped": res.get("skipped", []),
        "pypdf_available": bool(res.get("pypdf_available", False)),
        "embedding_model": agent.llm.embed_model,
    }


@router.get("/api/memory/study-sources")
async def api_list_study_sources():
    agent = _srv().agent
    if not agent or not getattr(agent, "memory", None):
        return {"ok": True, "sources": [], "folders": [], "pypdf_available": pypdf_available()}
    raw_dirs = agent.memory.get_preference("study_indexed_dirs", "[]") or "[]"
    try:
        folders = json.loads(raw_dirs) if raw_dirs.startswith("[") else []
    except Exception:
        folders = []
    return {
        "ok": True,
        "sources": agent.memory.list_indexed_sources(),
        "folders": folders,
        "pypdf_available": pypdf_available(),
    }


@router.delete("/api/memory/study-sources")
async def api_delete_study_source(req: StudySourceDeleteRequest):
    agent = _srv().agent
    if not agent or not getattr(agent, "memory", None):
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    deleted = agent.memory.delete_indexed_source(req.source_type, req.source)
    if deleted <= 0:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Indexed source not found."})
    return {"ok": True, "deleted_chunks": deleted, "sources": agent.memory.list_indexed_sources()}


@router.get("/api/memory/facts")
async def api_list_memory_facts():
    agent = _srv().agent
    if not agent:
        return {"ok": True, "facts": []}
    return {"ok": True, "facts": agent.memory.list_user_facts()}


@router.post("/api/memory/facts")
async def api_add_memory_fact(req: MemoryFactRequest):
    agent = _srv().agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    key = re.sub(r"[^a-z0-9_]+", "_", req.key.strip().lower()).strip("_")[:48]
    if not key or key in _INTERNAL_FACT_KEYS:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Reserved or invalid memory key."})
    agent.memory.set_preference(key, req.value.strip())
    return {"ok": True, "facts": agent.memory.list_user_facts()}


@router.delete("/api/memory/facts/{key}")
async def api_delete_memory_fact(key: str):
    agent = _srv().agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if key in _INTERNAL_FACT_KEYS:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Cannot delete internal key."})
    deleted = agent.memory.delete_preference(key)
    if not deleted:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Memory fact not found."})
    return {"ok": True, "facts": agent.memory.list_user_facts()}


@router.get("/api/memory/usage-nudges")
async def api_get_usage_nudges():
    agent = _srv().agent
    if not agent or not getattr(agent, "memory", None):
        return {"ok": True, "counts": [], "suggestions": [], "goal_nudges": [], "min_switches": 5}
    defaults = {mid: spec.primary_model for mid, spec in MODE_SPECS.items()}
    summary = agent.memory.get_mode_usage_summary(
        current_overrides=getattr(agent.mode_manager, "model_overrides", {}),
        mode_defaults=defaults,
    )
    goal_nudges = []
    if getattr(agent, "goals", None) is not None:
        goal_nudges = agent.memory.get_contextual_goal_nudges(
            mode_id=agent.mode_manager.active_mode_id,
            goals=agent.goals.list_goals(statuses=("open", "in_progress")),
        )
    return {"ok": True, **summary, "goal_nudges": goal_nudges}


@router.post("/api/memory/usage-nudges/dismiss")
async def api_dismiss_usage_nudge(req: NudgeDismissRequest):
    agent = _srv().agent
    if not agent or not getattr(agent, "memory", None):
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if req.dismiss_key.strip():
        agent.memory.dismiss_nudge_key(req.dismiss_key.strip())
    elif req.model.strip():
        agent.memory.dismiss_mode_nudge(req.mode, req.model)
    return {"ok": True}


@router.post("/api/memory/usage-nudges/reset")
async def api_reset_usage_nudges():
    agent = _srv().agent
    if not agent or not getattr(agent, "memory", None):
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    agent.memory.reset_mode_usage()
    return {"ok": True}
