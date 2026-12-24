"""FastAPI router for study flashcards (/quiz), weak-area summaries, and practice logs."""

from __future__ import annotations

import json
import re
from typing import List

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

router = APIRouter()


class QuizGenerateRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=160)
    count: int = Field(default=5, ge=1, le=8)


class QuizLogRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=80)
    question: str = Field(..., min_length=1, max_length=400)
    outcome: str = Field(..., min_length=1, max_length=16)


class DsaLogRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=80)
    difficulty: str = Field(default="medium", max_length=16)
    outcome: str = Field(default="solved", max_length=16)
    note: str = Field(default="", max_length=240)


def _srv():
    import bridge.server as srv
    return srv


def _get_practice(srv):
    agent = srv.agent
    if not agent or not getattr(agent, "memory", None):
        return None
    if not hasattr(agent, "practice") or agent.practice is None:
        from brain.memory.practice import PracticeStore
        agent.practice = PracticeStore(agent.memory)
    return agent.practice


def _parse_cards_json(raw: str, max_cards: int) -> List[dict]:
    txt = (raw or "").strip()
    m = re.search(r"\[[\s\S]*\]", txt)
    if m:
        try:
            arr = json.loads(m.group(0))
            if isinstance(arr, list):
                cards = []
                for item in arr:
                    if isinstance(item, dict) and item.get("q") and item.get("a"):
                        cards.append({"q": str(item["q"]).strip(), "a": str(item["a"]).strip()})
                if cards:
                    return cards[:max_cards]
        except Exception:
            pass
    # Plain-text Q:/A: fallback
    pairs = re.findall(r"(?:Q\d*[:.)]\s*)(.+?)\s*(?:A\d*[:.)]\s*)(.+?)(?=(?:\nQ\d*[:.)]|\Z))", txt, re.S | re.I)
    if pairs:
        return [{"q": q.strip(), "a": a.strip()} for q, a in pairs[:max_cards]]
    return []


@router.post("/api/study/quiz-generate")
async def api_quiz_generate(req: QuizGenerateRequest):
    srv = _srv()
    agent = srv.agent
    if not agent:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    topic = req.topic.strip()
    sources: List[str] = []
    ctx_parts: List[str] = []

    if getattr(agent, "memory", None):
        hits = []
        try:
            if hasattr(agent.llm, "embed_text"):
                vec = await agent.llm.embed_text(topic)
                if vec:
                    hits = agent.memory.search_semantic(vec, top_k=3, min_score=0.35, query_text=topic)
        except Exception:
            hits = []
        if not hits and hasattr(agent.memory, "search_study_keyword"):
            hits = agent.memory.search_study_keyword(topic, limit=3)
        for h in hits:
            ref = str(h.get("source_ref") or h.get("source_type") or "note").split("#", 1)[0]
            if ref not in sources:
                sources.append(ref)
            ctx_parts.append(f"[{ref}] {str(h.get('content') or '')[:500]}")

    context_block = "\n".join(ctx_parts) if ctx_parts else "No indexed local notes matched; use core conceptual knowledge."
    prompt = (
        f"Create exactly {req.count} concise active-recall flashcard questions on '{topic}'.\n"
        f"Ground in these local study notes when relevant:\n{context_block}\n\n"
        f'Respond ONLY with a JSON array of objects like [{{"q":"...","a":"..."}}]. '
        "Keep answers crisp (1-3 sentences)."
    )

    preferred, fallbacks, _ = agent._active_model_routing()
    try:
        raw, used_model = await agent.llm.chat_with_fallback(
            messages=[
                {"role": "system", "content": "You write crisp technical active-recall flashcards. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            preferred_model=preferred,
            fallback_models=fallbacks,
            temperature=0.35,
            num_predict=650,
            think=False,
        )
    except Exception as exc:
        return JSONResponse(status_code=503, content={"ok": False, "error": f"LLM unavailable: {exc}"})

    cards = _parse_cards_json(raw, req.count)
    if not cards:
        return JSONResponse(status_code=502, content={"ok": False, "error": "Could not parse flashcards from model output."})
    return {"ok": True, "topic": topic, "cards": cards, "sources": sources, "model": used_model}


@router.get("/api/study/weak-areas")
async def api_study_weak_areas():
    store = _get_practice(_srv())
    if not store:
        return {"ok": True, "weak_areas": [], "summary": "No practice records yet."}
    return {
        "ok": True,
        "weak_areas": store.get_weak_areas(),
        "summary": store.format_weak_areas_text(),
    }


@router.get("/api/study/quiz-log")
async def api_study_quiz_log(limit: int = 40):
    store = _get_practice(_srv())
    if not store:
        return {"ok": True, "attempts": []}
    return {"ok": True, "attempts": store.list_quiz_attempts(limit=limit)}


@router.post("/api/study/quiz-log")
async def api_study_quiz_log_add(req: QuizLogRequest):
    store = _get_practice(_srv())
    if not store:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    try:
        rec = store.log_quiz_attempt(req.topic, req.question, req.outcome)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    return {"ok": True, "attempt": rec, "weak_areas": store.get_weak_areas()}


@router.delete("/api/study/quiz-log/{attempt_id}")
async def api_study_quiz_log_delete(attempt_id: str):
    store = _get_practice(_srv())
    if not store:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if not store.delete_quiz_attempt(attempt_id):
        return JSONResponse(status_code=404, content={"ok": False, "error": "Quiz record not found."})
    return {"ok": True}


@router.get("/api/study/dsa")
async def api_study_dsa_list(limit: int = 40):
    store = _get_practice(_srv())
    if not store:
        return {"ok": True, "logs": []}
    return {"ok": True, "logs": store.list_dsa_logs(limit=limit)}


@router.post("/api/study/dsa")
async def api_study_dsa_add(req: DsaLogRequest):
    store = _get_practice(_srv())
    if not store:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    try:
        rec = store.log_dsa(req.topic, req.difficulty, req.outcome, req.note)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    return {"ok": True, "log": rec, "weak_areas": store.get_weak_areas()}


@router.delete("/api/study/dsa/{log_id}")
async def api_study_dsa_delete(log_id: str):
    store = _get_practice(_srv())
    if not store:
        return JSONResponse(status_code=503, content={"ok": False, "error": "Agent not ready."})
    if not store.delete_dsa_log(log_id):
        return JSONResponse(status_code=404, content={"ok": False, "error": "DSA log not found."})
    return {"ok": True}
