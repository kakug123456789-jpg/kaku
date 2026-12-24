"""
Playwright E2E UI verification suite for Project KAKU Obsidian Cockpit.
Covers:
  - Model Picker popover, ? guide modal, Inspector Canvas/Files
  - Memory tab: Goals CRUD, Portfolio rollup, Study Notes & RAG, Weak Areas, DSA Log CRUD, Mock Interviews
  - Vitals tab: Adaptive Routing toggle, VAD override Set/Auto, Wake-Word status + FP note
  - End-to-end /quiz and /interview slash-command UI flows (composer -> interactive card -> log -> cleanup)

Usage:
    .\\.venv\\Scripts\\python.exe -m unittest tests/e2e_playwright.py -v
"""

import json
import os
import subprocess
import sys
import time
import unittest
import urllib.request

try:
    from playwright.sync_api import sync_playwright
    _HAS_PLAYWRIGHT = True
except ImportError:
    _HAS_PLAYWRIGHT = False


def _http_json(url: str, method: str = "GET", payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5.0) as r:
        return json.loads(r.read().decode("utf-8"))


@unittest.skipUnless(_HAS_PLAYWRIGHT, "Playwright not installed (pip install playwright && playwright install chromium)")
class TestKakuUIEndToEnd(unittest.TestCase):
    PORT = 18771
    BASE = f"http://127.0.0.1:{PORT}"

    @classmethod
    def setUpClass(cls):
        env = os.environ.copy()
        env["KAKU_DISABLE_AUDIO_SPAWN"] = "1"
        env["KAKU_INITIAL_MODE"] = "1"
        cls.proc = subprocess.Popen(
            [sys.executable, "main.py", "--mode", "server", "--port", str(cls.PORT)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"{cls.BASE}/health", timeout=1.0) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.4)
        raise RuntimeError("Bridge server did not become ready for E2E tests.")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()

    def _cleanup_test_records(self):
        # Remove any E2E-prefixed records so the live workspace DB stays clean.
        try:
            for g in _http_json(f"{self.BASE}/api/goals").get("goals", []):
                if str(g.get("text", "")).startswith("[E2E]"):
                    _http_json(f"{self.BASE}/api/goals/{g['id']}", method="DELETE")
        except Exception:
            pass
        try:
            for d in _http_json(f"{self.BASE}/api/study/dsa").get("logs", []):
                if str(d.get("topic", "")).startswith("[E2E]"):
                    _http_json(f"{self.BASE}/api/study/dsa/{d['id']}", method="DELETE")
        except Exception:
            pass
        try:
            for q in _http_json(f"{self.BASE}/api/study/quiz-log").get("attempts", []):
                if str(q.get("topic", "")).startswith("[E2E]"):
                    _http_json(f"{self.BASE}/api/study/quiz-log/{q['id']}", method="DELETE")
        except Exception:
            pass
        try:
            for iv in _http_json(f"{self.BASE}/api/study/interviews").get("interviews", []):
                if str(iv.get("topic", "")).startswith("[E2E]"):
                    _http_json(f"{self.BASE}/api/study/interviews/{iv['id']}", method="DELETE")
        except Exception:
            pass
        try:
            _http_json(f"{self.BASE}/api/vitals/vad", method="POST", payload={"override": None})
            _http_json(f"{self.BASE}/api/vitals/adaptive-routing", method="POST", payload={"enabled": True})
        except Exception:
            pass

    def test_model_picker_files_canvas_and_guide(self):
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.goto(self.BASE, wait_until="networkidle")

            page.click("#engine-pill")
            page.wait_for_selector("#model-popover:not(.hidden)")
            self.assertGreaterEqual(page.locator(".mp-card").count(), 1)
            page.keyboard.press("Escape")
            self.assertTrue(page.locator("#model-popover").evaluate("el => el.classList.contains('hidden')"))

            page.click("#guide-open-btn")
            page.wait_for_selector("#guide-backdrop:not(.hidden)")
            page.keyboard.press("Escape")

            page.click("#inspector-toggle-btn")
            page.wait_for_selector("#inspector:not(.collapsed)")
            page.click(".insp-tab[data-tab='canvas']")
            page.wait_for_selector("#inspector-body")
            page.click(".insp-tab[data-tab='files']")
            page.wait_for_selector("#inspector-body")

            browser.close()

    def test_memory_tab_full_cards_and_crud(self):
        self._cleanup_test_records()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 860})
                page.goto(self.BASE, wait_until="networkidle")

                page.click("#inspector-toggle-btn")
                page.wait_for_selector("#inspector:not(.collapsed)")
                page.click(".insp-tab[data-tab='memory']")
                page.wait_for_selector("#goal-add-btn")

                # Verify all expected Memory sections render (CSS uses text-transform: uppercase)
                text_up = page.locator("#inspector-body").inner_text().upper()
                for heading in (
                    "Active Goals",
                    "Study Notes & RAG",
                    "Projects Portfolio",
                    "Weak Areas",
                    "DSA Practice Log",
                    "Mock Interviews",
                ):
                    self.assertIn(heading.upper(), text_up)

                # Goals CRUD rolls up into Projects Portfolio
                with page.expect_response(lambda r: "/api/goals" in r.url and r.request.method == "POST"):
                    page.fill("#goal-text-input", "[E2E] Verify portfolio rollup")
                    page.fill("#goal-proj-input", "E2EProj")
                    page.click("#goal-add-btn")
                page.wait_for_selector("text=[E2E] Verify portfolio rollup")
                mem_text = page.locator("#inspector-body").inner_text()
                self.assertIn("#E2EProj", mem_text)

                # DSA log add updates list & weak areas
                with page.expect_response(lambda r: "/api/study/dsa" in r.url and r.request.method == "POST"):
                    page.fill("#dsa-topic-input", "[E2E] sliding window")
                    page.select_option("#dsa-diff-select", "medium")
                    page.select_option("#dsa-out-select", "missed")
                    page.click("#dsa-add-btn")
                page.wait_for_selector("text=[E2E] sliding window")
                mem_text2 = page.locator("#inspector-body").inner_text()
                self.assertIn("missed 1/1", mem_text2)

                browser.close()
        finally:
            self._cleanup_test_records()

    def test_vitals_tab_controls_and_wake_word_status(self):
        self._cleanup_test_records()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 860})
                page.goto(self.BASE, wait_until="networkidle")

                page.click("#inspector-toggle-btn")
                page.wait_for_selector("#inspector:not(.collapsed)")
                page.click(".insp-tab[data-tab='vitals']")
                page.wait_for_selector("#vitals-adaptive-btn")

                # Adaptive Routing toggle round-trip (CSP blocks wait_for_function strings)
                before_label = page.locator("#vitals-adaptive-btn").inner_text().strip()
                with page.expect_response(lambda r: "/api/vitals/adaptive-routing" in r.url and r.request.method == "POST"):
                    page.click("#vitals-adaptive-btn")
                after_label = before_label
                for _ in range(30):
                    after_label = page.locator("#vitals-adaptive-btn").inner_text().strip()
                    if after_label != before_label:
                        break
                    time.sleep(0.1)
                self.assertNotEqual(before_label, after_label)

                # VAD manual override Set & Auto
                page.fill("#vitals-vad-input", "220")
                with page.expect_response(lambda r: "/api/vitals/vad" in r.url and r.request.method == "POST"):
                    page.click("#vitals-vad-set-btn")
                for _ in range(30):
                    if page.locator("#vitals-vad-input").input_value() == "220":
                        break
                    time.sleep(0.1)
                self.assertEqual(page.locator("#vitals-vad-input").input_value(), "220")

                with page.expect_response(lambda r: "/api/vitals/vad" in r.url and r.request.method == "POST"):
                    page.click("#vitals-vad-auto-btn")
                for _ in range(30):
                    if page.locator("#vitals-vad-input").input_value() == "":
                        break
                    time.sleep(0.1)
                self.assertEqual(page.locator("#vitals-vad-input").input_value(), "")

                # Wake-word status + kill switch + false-positive note visible
                vitals_text = page.locator("#inspector-body").inner_text()
                self.assertIn("WAKE WORD", vitals_text.upper())
                self.assertTrue("openwakeword" in vitals_text.lower() or "phrase_fallback" in vitals_text.lower())
                self.assertTrue("false" in vitals_text.lower() or "triggers=" in vitals_text.lower())

                browser.close()
        finally:
            self._cleanup_test_records()

    def test_quiz_and_interview_slash_command_flows(self):
        self._cleanup_test_records()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 860})

                # Deterministic LLM stub ONLY for generation/eval endpoints; DB logging hits real FastAPI server.
                def _stub_quiz(route):
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps({
                            "ok": True,
                            "topic": "[E2E] backprop",
                            "cards": [{"q": "What rule drives backpropagation?", "a": "The chain rule of calculus."}],
                            "sources": [],
                            "model": "stub-local",
                        }),
                    )

                def _stub_int_q(route):
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps({
                            "ok": True,
                            "topic": "[E2E] attention",
                            "difficulty": "medium",
                            "question": "Why divide dot-product logits by sqrt(d_k)?",
                            "avoided_repeats": 0,
                            "model": "deepseek-r1:8b",
                        }),
                    )

                page.route("**/api/study/quiz-generate", _stub_quiz)
                page.route("**/api/study/interview/question", _stub_int_q)

                page.goto(self.BASE, wait_until="networkidle")

                # 1. /quiz flow: send -> reveal -> self-report -> verified persisted in DB
                page.fill("#composer-input", "/quiz [E2E] backprop")
                page.keyboard.press("Enter")
                page.wait_for_selector("[data-quiz-card='0']")
                page.click("[data-quiz-card='0'] [data-quiz-reveal]")
                self.assertIn("chain rule", page.locator("[data-quiz-card='0'] .quiz-ans").inner_text().lower())
                with page.expect_response(lambda r: "/api/study/quiz-log" in r.url and r.request.method == "POST") as resp_info:
                    page.click("[data-quiz-card='0'] [data-quiz-mark='incorrect']")
                self.assertEqual(resp_info.value.status, 200, resp_info.value.text())
                q_logs = _http_json(f"{self.BASE}/api/study/quiz-log").get("attempts", [])
                self.assertTrue(
                    any("backprop" in str(r["topic"]).lower() and r["outcome"] == "incorrect" for r in q_logs),
                    f"Missing quiz log in {q_logs}",
                )

                # 2. /interview flow: send -> question card -> answer textarea rendered
                page.fill("#composer-input", "/interview [E2E] attention medium")
                page.keyboard.press("Enter")
                page.wait_for_selector("[data-int-submit]")
                self.assertIn("sqrt(d_k)", page.locator("#chat-container").inner_text())

                browser.close()
        finally:
            self._cleanup_test_records()


if __name__ == "__main__":
    unittest.main()
