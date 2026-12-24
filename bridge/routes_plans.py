"""FastAPI router for resumable Builder mode task plans (plan -> confirm -> execute)."""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from brain.agent.planner import TaskPlanner

router = APIRouter()


class PlanCreateRequest(BaseModel):
    request_text: str = Field(..., min_length=1, max_length=1000)
    steps: Optional[List[str]] = None


class PlanEditRequest(BaseModel):
    steps: List[str] = Field(..., min_length=1, max_length=12)


def _srv():
    import bridge.server as srv
    return srv


def _get_planner(srv) -> Optional[TaskPlanner]:
    agent = srv.agent
    if not agent or not getattr(agent, "memory", None):
        return None
    if not hasattr(agent, "planner") or agent.planner is None:
        agent.planner = TaskPlanner(agent.memory)
    return agent.planner


@router.get("/api/plans")
async def api_list_plans():
    planner = _get_planner(_srv())
    if not planner:
        return {"ok": True, "plans": []}
    return {"ok": True, "plans": planner.list_plans()}


@router.post("/api/plans")
async def api_create_plan(req: PlanCreateRequest):
    srv = _srv()
    planner = _get_planner(srv)
    if not planner:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    try:
        mode_id = srv.agent.mode_manager.active_mode_id if srv.agent else 4
        plan = planner.create_plan(req.request_text, steps=req.steps, mode_id=mode_id)
        return {"ok": True, "plan": plan, "plans": planner.list_plans()}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@router.patch("/api/plans/{plan_id}")
async def api_edit_plan(plan_id: str, req: PlanEditRequest):
    planner = _get_planner(_srv())
    if not planner:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    try:
        plan = planner.update_plan_steps(plan_id, req.steps)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    if not plan:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Plan not found."})
    return {"ok": True, "plan": plan}


@router.post("/api/plans/{plan_id}/approve")
async def api_approve_plan(plan_id: str):
    planner = _get_planner(_srv())
    if not planner:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    try:
        plan = planner.approve_plan(plan_id)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    if not plan:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Plan not found."})
    return {"ok": True, "plan": plan}


@router.post("/api/plans/{plan_id}/step")
async def api_execute_next_plan_step(plan_id: str):
    """Advances the next pending step in an approved/running/paused plan (one step at a time)."""
    srv = _srv()
    planner = _get_planner(srv)
    if not planner:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    denied = srv._require_capability("autopilot")
    if denied:
        return denied
    plan = planner.get_plan(plan_id)
    if not plan:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Plan not found."})
    if plan["status"] not in ("approved", "running", "paused"):
        return JSONResponse(status_code=400, content={"ok": False, "error": f"Plan must be approved first (status: {plan['status']})."})
    idx = int(plan["current_step"])
    steps = list(plan["steps"])
    if idx >= len(steps):
        return {"ok": True, "plan": plan, "message": "All steps already completed."}
    step_title = str(steps[idx].get("title") or "")
    try:
        out = await srv.agent.handle_user_input(f"Execute ONLY this single step of the approved plan: {step_title}")
        updated = planner.record_step_result(plan_id, idx, step_status="done", output=str(out))
        return {"ok": True, "plan": updated, "step_index": idx, "output": str(out)}
    except Exception as exc:
        updated = planner.record_step_result(plan_id, idx, step_status="failed", output=str(exc))
        return JSONResponse(status_code=500, content={"ok": False, "plan": updated, "error": str(exc)})


@router.post("/api/plans/{plan_id}/cancel")
async def api_cancel_plan(plan_id: str):
    planner = _get_planner(_srv())
    if not planner:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    plan = planner.cancel_plan(plan_id)
    if not plan:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Plan not found."})
    return {"ok": True, "plan": plan}


@router.delete("/api/plans/{plan_id}")
async def api_delete_plan(plan_id: str):
    planner = _get_planner(_srv())
    if not planner:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if not planner.delete_plan(plan_id):
        return JSONResponse(status_code=404, content={"ok": False, "error": "Plan not found."})
    return {"ok": True}
