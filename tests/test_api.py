"""FastAPI route & UI asset smoke tests using TestClient (no live Ollama required)."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from brain.modes.mode_manager import ModeManager
import bridge.server as bridge_server


class _FakeLLM:
    active_model = "llama3.2:3b"
    embed_model = "nomic-embed-text:v1.5"

    async def get_available_models(self):
        return ["llama3.2:3b", "gemma4:e4b", "deepseek-r1:8b", "qwen2.5-coder:7b", "qwen3.5:9b", "nomic-embed-text:v1.5"]


class _FakeAgent:
    def __init__(self):
        self.mode_manager = ModeManager(memory_manager=None, default_mode=1)
        self.llm = _FakeLLM()
        self.pending_clarification = None
        self.last_options = []
        self.last_sources = []
        self.last_thinking = ""

    def _active_model_routing(self):
        m = self.mode_manager.current
        return m.primary_model, m.fallback_models, (m.think_mode == "on")


class TestBridgeAPI(unittest.TestCase):
    def setUp(self):
        self._orig_agent = bridge_server.agent
        bridge_server.agent = _FakeAgent()
        self.client = TestClient(bridge_server.app)

    def tearDown(self):
        bridge_server.agent = self._orig_agent

    def test_dashboard_and_modular_assets_served(self):
        r_html = self.client.get("/")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn("/static/css/tokens.css", r_html.text)
        self.assertIn("/static/css/layout.css", r_html.text)
        self.assertIn("/static/css/components.css", r_html.text)
        self.assertIn("/static/css/markdown.css", r_html.text)
        self.assertIn("/static/js/app.js", r_html.text)

        for css in ("tokens.css", "layout.css", "components.css", "markdown.css"):
            self.assertEqual(self.client.get(f"/static/css/{css}").status_code, 200)
        for js in ("icons.js", "markdown.js", "threads.js", "model_picker.js", "inspector.js", "app.js"):
            self.assertEqual(self.client.get(f"/static/js/{js}").status_code, 200)

    def test_health_and_modes_endpoints(self):
        h = self.client.get("/health")
        self.assertEqual(h.status_code, 200)
        data = h.json()
        self.assertEqual(data["status"], "online")
        self.assertTrue(data["agent_ready"])
        self.assertGreater(data["build_mtime"], 0)

        modes = self.client.get("/api/modes")
        self.assertEqual(modes.status_code, 200)
        self.assertEqual(len(modes.json()["modes"]), 4)

        models_r = self.client.get("/api/models")
        self.assertEqual(models_r.status_code, 200)
        m_data = models_r.json()
        self.assertEqual(len(m_data["chat_models"]), 5)
        self.assertEqual(len(m_data["background_models"]), 1)

        with patch.object(bridge_server, "_schedule_model_transition"):
            set_r = self.client.post("/api/modes/model", json={"mode": 2, "model": "qwen2.5-coder:7b"})
            self.assertEqual(set_r.status_code, 200)
            self.assertEqual(set_r.json()["effective_model"], "qwen2.5-coder:7b")
            reset_r = self.client.post("/api/modes/model", json={"mode": 2, "model": ""})
            self.assertEqual(reset_r.status_code, 200)
            self.assertEqual(reset_r.json()["effective_model"], "llama3.2:3b")

    def test_mode1_capability_gates_return_403(self):
        self.assertEqual(self.client.get("/api/tools/apps").status_code, 403)
        self.assertEqual(self.client.get("/api/studio/files").status_code, 403)
        self.assertEqual(self.client.post("/api/study/search", json={"query": "test"}).status_code, 403)
        self.assertEqual(
            self.client.post("/api/multimodal/analyze", json={"media_b64": "AAAA"}).status_code,
            403,
        )

    def test_audio_stop_endpoint(self):
        with patch.object(bridge_server.audio_pipeline, "interrupt_speaking", return_value=True):
            r = self.client.post("/api/audio/stop")
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json()["stopped"])

    def test_security_headers_and_request_validation(self):
        r = self.client.get("/health")
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r.headers.get("x-frame-options"), "DENY")
        self.assertEqual(r.headers.get("referrer-policy"), "no-referrer")
        self.assertTrue(bool(r.headers.get("x-request-id")))
        self.assertTrue(bool(r.headers.get("x-response-time-ms")))

        # Strict Pydantic validation guards
        self.assertEqual(self.client.post("/api/chat", json={"message": ""}).status_code, 422)
        self.assertEqual(self.client.post("/api/modes/select", json={"mode": 9}).status_code, 422)
        self.assertEqual(self.client.post("/api/modes/select", json={"mode": 0}).status_code, 422)
        self.assertEqual(self.client.post("/api/study/search", json={"query": ""}).status_code, 422)

    def test_studio_read_returns_raw_content_without_header_corruption(self):
        import os
        import tempfile
        from brain.tools.project_studio import ProjectStudio

        with tempfile.TemporaryDirectory() as td:
            sample = os.path.join(td, "clean.py")
            with open(sample, "w", encoding="utf-8") as f:
                f.write("print('exact')\n")
            bridge_server.agent.mode_manager.set_mode(2)
            bridge_server.agent.studio = ProjectStudio()

            ls = self.client.get(f"/api/studio/files?path={td}")
            self.assertEqual(ls.status_code, 200)
            self.assertIn("parent", ls.json())

            rd = self.client.get(f"/api/studio/read?path={sample}")
            self.assertEqual(rd.status_code, 200)
            self.assertEqual(rd.json()["content"], "print('exact')\n")
            self.assertFalse(rd.json()["content"].startswith("File:"))

            self.assertEqual(self.client.get(f"/api/studio/read?path={os.path.join(td, 'missing.py')}").status_code, 404)
            self.assertEqual(self.client.get(r"/api/studio/read?path=C:\Windows\System32\drivers\etc\hosts").status_code, 403)

            # Git-aware unified diff endpoint
            df = self.client.post("/api/studio/diff", json={"path": sample, "content": "print('updated')\n"})
            self.assertEqual(df.status_code, 200)
            self.assertTrue(df.json()["has_changes"])
            self.assertEqual(df.json()["added"], 1)
            self.assertEqual(df.json()["removed"], 1)
            self.assertIn("-print('exact')", df.json()["diff"])
            self.assertIn("+print('updated')", df.json()["diff"])
            df_same = self.client.post("/api/studio/diff", json={"path": sample, "content": "print('exact')\n"})
            self.assertEqual(df_same.status_code, 200)
            self.assertFalse(df_same.json()["has_changes"])
            self.assertEqual(self.client.post("/api/studio/diff", json={"path": "x\x00.py", "content": ""}).status_code, 400)

    def test_sse_stream_and_sessions_and_speak_gate(self):
        import os
        import tempfile
        from brain.memory.memory_manager import MemoryManager

        tmp = tempfile.TemporaryDirectory()
        try:
            mem = MemoryManager(db_path=os.path.join(tmp.name, "api.sqlite"))
            bridge_server.agent.memory = mem

            async def _fake_stream(text, attachment_context="", response_style="balanced"):
                yield {"type": "token", "text": "Hello "}
                yield {"type": "token", "text": "world"}
                yield {
                    "type": "done", "text": "Hello world", "options": [], "sources": [],
                    "thinking": "", "model": "llama3.2:3b",
                    "session_id": mem.current_session_id, "latency_ms": 12.0,
                }

            bridge_server.agent.stream_tokens_ui = _fake_stream

            # SSE token stream
            r = self.client.post("/api/chat/stream", json={"message": "hi", "response_style": "concise"})
            self.assertEqual(r.status_code, 200)
            self.assertIn("text/event-stream", r.headers.get("content-type", ""))
            self.assertIn("event: token", r.text)
            self.assertIn("Hello world", r.text)

            # Threads CRUD + Pin + Export
            mem.add_message("user", "Test thread")
            sid = mem.current_session_id
            self.assertEqual(self.client.get("/api/sessions").status_code, 200)
            pin_r = self.client.post(f"/api/sessions/{sid}/pin")
            self.assertEqual(pin_r.status_code, 200)
            self.assertTrue(pin_r.json()["pinned"])
            self.assertEqual(self.client.patch(f"/api/sessions/{sid}", json={"title": "Renamed"}).status_code, 200)
            exp = self.client.get(f"/api/sessions/{sid}/export")
            self.assertEqual(exp.status_code, 200)
            self.assertIn("Test thread", exp.text)
            self.assertEqual(self.client.post("/api/sessions/new").status_code, 200)
            self.assertEqual(self.client.delete(f"/api/sessions/{sid}").status_code, 200)

            # Read-aloud blocked in Mode 1
            self.assertEqual(self.client.post("/api/audio/speak", json={"text": "hello"}).status_code, 403)

            # Saved Memories CRUD + internal key protection
            add_f = self.client.post("/api/memory/facts", json={"key": "Goal", "value": "Master AI/ML"})
            self.assertEqual(add_f.status_code, 200)
            self.assertTrue(any(f["key"] == "goal" and f["value"] == "Master AI/ML" for f in add_f.json()["facts"]))
            self.assertEqual(self.client.post("/api/memory/facts", json={"key": "active_mode", "value": "4"}).status_code, 400)
            self.assertEqual(self.client.delete("/api/memory/facts/mode_model_overrides").status_code, 400)
            self.assertEqual(self.client.get("/api/memory/facts").status_code, 200)
            self.assertEqual(self.client.delete("/api/memory/facts/goal").status_code, 200)
        finally:
            tmp.cleanup()

    def test_all_39_routes_registered(self):
        from fastapi.routing import APIRoute, APIWebSocketRoute

        expected = {
            ("GET", "/"),
            ("GET", "/dashboard"),
            ("GET", "/favicon.ico"),
            ("GET", "/health"),
            ("GET", "/api/status"),
            ("GET", "/api/modes"),
            ("POST", "/api/modes/select"),
            ("GET", "/api/models"),
            ("POST", "/api/modes/model"),
            ("GET", "/api/session-stats"),
            ("POST", "/api/chat"),
            ("POST", "/api/chat/stream"),
            ("POST", "/api/chat/clear"),
            ("POST", "/api/audio/speak"),
            ("POST", "/api/audio/stop"),
            ("GET", "/api/sessions"),
            ("POST", "/api/sessions/new"),
            ("GET", "/api/sessions/{session_id}"),
            ("PATCH", "/api/sessions/{session_id}"),
            ("POST", "/api/sessions/{session_id}/pin"),
            ("DELETE", "/api/sessions/{session_id}"),
            ("GET", "/api/sessions/{session_id}/export"),
            ("GET", "/api/vitals"),
            ("POST", "/api/vitals/heal"),
            ("POST", "/api/vitals/adaptive-routing"),
            ("POST", "/api/vitals/vad"),
            ("POST", "/api/vitals/study-cache"),
            ("GET", "/api/vitals/wake-word"),
            ("POST", "/api/vitals/wake-word"),
            ("GET", "/api/telemetry"),
            ("POST", "/api/multimodal/analyze"),
            ("POST", "/api/memory/index"),
            ("GET", "/api/memory/study-sources"),
            ("DELETE", "/api/memory/study-sources"),
            ("GET", "/api/memory/facts"),
            ("POST", "/api/memory/facts"),
            ("DELETE", "/api/memory/facts/{key}"),
            ("GET", "/api/memory/usage-nudges"),
            ("POST", "/api/memory/usage-nudges/dismiss"),
            ("POST", "/api/memory/usage-nudges/reset"),
            ("GET", "/api/goals/brief"),
            ("GET", "/api/goals/portfolio"),
            ("GET", "/api/goals/calendar"),
            ("POST", "/api/goals/calendar/folder"),
            ("GET", "/api/goals/reminders/status"),
            ("POST", "/api/goals/reminders/toggle"),
            ("GET", "/api/goals"),
            ("POST", "/api/goals"),
            ("PATCH", "/api/goals/{goal_id}"),
            ("DELETE", "/api/goals/{goal_id}"),
            ("GET", "/api/plans"),
            ("POST", "/api/plans"),
            ("PATCH", "/api/plans/{plan_id}"),
            ("POST", "/api/plans/{plan_id}/approve"),
            ("POST", "/api/plans/{plan_id}/step"),
            ("POST", "/api/plans/{plan_id}/cancel"),
            ("DELETE", "/api/plans/{plan_id}"),
            ("POST", "/api/study/search"),
            ("POST", "/api/study/quiz-generate"),
            ("GET", "/api/study/weak-areas"),
            ("GET", "/api/study/quiz-log"),
            ("POST", "/api/study/quiz-log"),
            ("DELETE", "/api/study/quiz-log/{attempt_id}"),
            ("GET", "/api/study/dsa"),
            ("POST", "/api/study/dsa"),
            ("DELETE", "/api/study/dsa/{log_id}"),
            ("POST", "/api/study/summarize-paper"),
            ("POST", "/api/study/interview/question"),
            ("POST", "/api/study/interview/evaluate"),
            ("GET", "/api/study/interviews"),
            ("DELETE", "/api/study/interviews/{interview_id}"),
            ("GET", "/api/tools/apps"),
            ("GET", "/api/studio/files"),
            ("GET", "/api/studio/read"),
            ("POST", "/api/studio/diff"),
            ("POST", "/api/studio/save"),
            ("POST", "/api/studio/scaffold"),
            ("WS", "/ws/audio"),
            ("WS", "/ws/events"),
        }
        def _iter_routes(routes):
            for r in routes:
                orig = getattr(r, "original_router", None)
                if orig is not None:
                    yield from _iter_routes(orig.routes)
                else:
                    yield r

        actual = set()
        for r in _iter_routes(bridge_server.app.routes):
            if isinstance(r, APIRoute):
                for m in r.methods:
                    if m not in ("HEAD", "OPTIONS"):
                        actual.add((m, r.path))
            elif isinstance(r, APIWebSocketRoute):
                actual.add(("WS", r.path))
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 79)


if __name__ == "__main__":
    unittest.main()
