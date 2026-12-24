"""FastAPI router for semantic note indexing and persistent user memory facts."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.memory.memory_manager import INTERNAL_PREF_KEYS
from bridge.media import index_workspace_notes

router = APIRouter()

_INTERNAL_FACT_KEYS = INTERNAL_PREF_KEYS


class MemoryIndexRequest(BaseModel):
    path: str = Field(default="", max_length=512)


class MemoryFactRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    value: str = Field(..., min_length=1, max_length=400)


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
