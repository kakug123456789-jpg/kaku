"""FastAPI router for persistent cross-session goals CRUD and concise briefings."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.memory.calendar_ics import format_upcoming_calendar_brief, load_upcoming_ics_events
from brain.memory.goals import VALID_GOAL_STATUSES

router = APIRouter()


class GoalCreateRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=240)
    status: str = Field(default="open", max_length=20)
    due_at: Optional[str] = Field(default=None, max_length=64)
    linked_project: Optional[str] = Field(default=None, max_length=80)


class GoalUpdateRequest(BaseModel):
    text: Optional[str] = Field(default=None, max_length=240)
    status: Optional[str] = Field(default=None, max_length=20)
    due_at: Optional[str] = Field(default=None, max_length=64)
    linked_project: Optional[str] = Field(default=None, max_length=80)
    clear_due: bool = False


class ReminderToggleRequest(BaseModel):
    enabled: bool


class CalendarFolderRequest(BaseModel):
    path: str = Field(default="", max_length=512)


def _srv():
    import bridge.server as srv
    return srv


def _get_store(srv):
    agent = srv.agent
    if not agent or not getattr(agent, "memory", None):
        return None
    if not hasattr(agent, "goals") or agent.goals is None:
        from brain.memory.goals import GoalsStore
        agent.goals = GoalsStore(agent.memory)
    return agent.goals


@router.get("/api/goals/brief")
async def api_goals_brief(stale_days: int = 7):
    srv = _srv()
    store = _get_store(srv)
    if not store:
        return {"ok": True, "brief": ""}
    parts = []
    g_brief = store.build_briefing(stale_days=max(1, min(90, int(stale_days))))
    if g_brief:
        parts.append(g_brief)
    agent = srv.agent
    if agent and getattr(agent, "memory", None):
        ics_dir = agent.memory.get_preference("calendar_ics_dir") or ""
        if ics_dir:
            cal_line = format_upcoming_calendar_brief(load_upcoming_ics_events(ics_dir, days_ahead=7))
            if cal_line:
                parts.append(cal_line)
    return {"ok": True, "brief": "\n".join(parts)}


@router.get("/api/goals/calendar")
async def api_get_calendar_events(days_ahead: int = 7):
    agent = _srv().agent
    if not agent or not getattr(agent, "memory", None):
        return {"ok": True, "folder": "", "events": []}
    folder = agent.memory.get_preference("calendar_ics_dir") or ""
    events = load_upcoming_ics_events(folder, days_ahead=days_ahead) if folder else []
    return {
        "ok": True,
        "folder": folder,
        "events": events,
        "note": "Read-only local .ics import (no live cloud sync).",
    }


@router.post("/api/goals/calendar/folder")
async def api_set_calendar_folder(req: CalendarFolderRequest):
    srv = _srv()
    agent = srv.agent
    if not agent or not getattr(agent, "memory", None):
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    clean = (req.path or "").strip()
    if "\x00" in clean:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid path."})
    if not clean:
        agent.memory.delete_preference("calendar_ics_dir")
        return {"ok": True, "folder": "", "events": []}
    import os
    if hasattr(agent, "studio") and agent.studio and not agent.studio._is_safe_path(clean):
        return JSONResponse(status_code=403, content={"ok": False, "error": "System or credential directory blocked."})
    if not os.path.isdir(clean):
        return JSONResponse(status_code=404, content={"ok": False, "error": f"Folder not found: {clean}"})
    agent.memory.set_preference("calendar_ics_dir", clean)
    return {"ok": True, "folder": clean, "events": load_upcoming_ics_events(clean, days_ahead=7)}


@router.get("/api/goals/portfolio")
async def api_goals_portfolio():
    store = _get_store(_srv())
    if not store:
        return {"ok": True, "projects": []}
    return {"ok": True, "projects": store.project_portfolio_summary()}


@router.get("/api/goals/reminders/status")
async def api_reminders_status():
    return {"ok": True, **_srv().reminder_scheduler.status()}


@router.post("/api/goals/reminders/toggle")
async def api_reminders_toggle(req: ReminderToggleRequest):
    srv = _srv()
    srv.reminder_scheduler.set_enabled(req.enabled)
    return {"ok": True, **srv.reminder_scheduler.status()}


@router.get("/api/goals")
async def api_list_goals(status: str = ""):
    store = _get_store(_srv())
    if not store:
        return {"ok": True, "goals": []}
    statuses = tuple(s.strip() for s in status.split(",") if s.strip() in VALID_GOAL_STATUSES) if status else None
    return {"ok": True, "goals": store.list_goals(statuses=statuses)}


@router.post("/api/goals")
async def api_create_goal(req: GoalCreateRequest):
    store = _get_store(_srv())
    if not store:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    try:
        goal = store.add_goal(
            req.text,
            status=req.status,
            due_at=req.due_at,
            linked_project=req.linked_project,
        )
        return {"ok": True, "goal": goal, "goals": store.list_goals()}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@router.patch("/api/goals/{goal_id}")
async def api_update_goal(goal_id: str, req: GoalUpdateRequest):
    store = _get_store(_srv())
    if not store:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    try:
        updated = store.update_goal(
            goal_id,
            text=req.text,
            status=req.status,
            due_at=req.due_at,
            linked_project=req.linked_project,
            clear_due=req.clear_due,
        )
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    if not updated:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Goal not found."})
    return {"ok": True, "goal": updated, "goals": store.list_goals()}


@router.delete("/api/goals/{goal_id}")
async def api_delete_goal(goal_id: str):
    store = _get_store(_srv())
    if not store:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if not store.delete_goal(goal_id):
        return JSONResponse(status_code=404, content={"ok": False, "error": "Goal not found."})
    return {"ok": True, "goals": store.list_goals()}
