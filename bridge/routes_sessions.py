"""FastAPI router for conversation session CRUD, stats, pin, export, and clear."""

from __future__ import annotations

import re

from fastapi import APIRouter
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

router = APIRouter()


class SessionRenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)


def _srv():
    import bridge.server as srv
    return srv


@router.get("/api/session-stats")
async def api_session_stats():
    srv = _srv()
    return {
        "total_turns": srv.metrics.total_turns_processed,
        "uptime_seconds": srv.metrics.uptime_seconds(),
        "avg_response_ms": srv.metrics.avg_response_ms(),
    }


@router.get("/api/sessions")
async def api_list_sessions():
    agent = _srv().agent
    if not agent:
        return {"ok": True, "active_session_id": "", "sessions": []}
    return {
        "ok": True,
        "active_session_id": agent.memory.current_session_id,
        "sessions": agent.memory.list_sessions(limit=30),
    }


@router.post("/api/sessions/new")
async def api_new_session():
    agent = _srv().agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    agent.pending_clarification = None
    agent.last_options = []
    agent.last_sources = []
    agent.last_thinking = ""
    sid = agent.memory.start_fresh_session()
    return {"ok": True, "session_id": sid, "sessions": agent.memory.list_sessions(limit=30)}


@router.get("/api/sessions/{session_id}")
async def api_get_session(session_id: str):
    agent = _srv().agent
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


@router.patch("/api/sessions/{session_id}")
async def api_rename_session(session_id: str, req: SessionRenameRequest):
    agent = _srv().agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    ok = agent.memory.rename_session(session_id, req.title)
    if not ok:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Session not found."})
    return {"ok": True, "sessions": agent.memory.list_sessions(limit=30)}


@router.post("/api/sessions/{session_id}/pin")
async def api_toggle_pin_session(session_id: str):
    agent = _srv().agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    pinned = agent.memory.toggle_pin_session(session_id)
    if pinned is None:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Session not found."})
    return {"ok": True, "pinned": pinned, "sessions": agent.memory.list_sessions(limit=30)}


@router.delete("/api/sessions/{session_id}")
async def api_delete_session(session_id: str):
    agent = _srv().agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    agent.memory.delete_session(session_id)
    return {
        "ok": True,
        "active_session_id": agent.memory.current_session_id,
        "sessions": agent.memory.list_sessions(limit=30),
    }


@router.get("/api/sessions/{session_id}/export")
async def api_export_session(session_id: str):
    agent = _srv().agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", session_id)[:12] or "session"
    md = agent.memory.export_session_markdown(session_id)
    return PlainTextResponse(
        content=md,
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="kaku-{safe_id}.md"'},
    )


@router.post("/api/chat/clear")
async def api_chat_clear():
    agent = _srv().agent
    if agent:
        agent.pending_clarification = None
        agent.last_options = []
        agent.last_sources = []
        agent.last_thinking = ""
        agent.memory.start_fresh_session()
    return {"ok": True}
