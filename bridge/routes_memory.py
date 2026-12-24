"""FastAPI router for semantic note indexing and persistent user memory facts."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.memory.memory_manager import INTERNAL_PREF_KEYS
from brain.modes.mode_manager import MODE_SPECS
from bridge.media import index_workspace_notes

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
    status_code, ok, detail = await index_workspace_notes(agent, req.path)
    if not ok:
        return JSONResponse(status_code=status_code, content={"ok": False, "error": detail})
    return {
        "ok": True,
        "indexed_chunks": int(detail),
        "embedding_model": agent.llm.embed_model,
    }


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
