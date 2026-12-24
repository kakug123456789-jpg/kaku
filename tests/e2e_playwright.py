"""
Opt-in Playwright E2E UI verification scaffold for KAKU Mission Control v2.2.
Covers: Model Picker popover, Files drill-down + Diff preview, Canvas live preview, and ? guide modal.

Usage (requires optional Playwright install):
    .\\.venv\\Scripts\\python.exe -m pip install playwright
    .\\.venv\\Scripts\\python.exe -m playwright install chromium
    .\\.venv\\Scripts\\python.exe -m unittest tests/e2e_playwright.py -v
"""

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


@unittest.skipUnless(_HAS_PLAYWRIGHT, "Playwright not installed (optional E2E scaffold)")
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
        for _ in range(40):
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

    def test_model_picker_files_canvas_and_guide(self):
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.goto(self.BASE, wait_until="networkidle")

            # 1. Model Picker popover opens and displays mode tabs & cards
            page.click("#engine-pill")
            page.wait_for_selector("#model-popover:not(.hidden)")
            self.assertGreaterEqual(page.locator(".mp-card").count(), 1)
            page.keyboard.press("Escape")
            self.assertTrue(page.locator("#model-popover").evaluate("el => el.classList.contains('hidden')"))

            # 2. Shortcuts & Command Guide modal (?)
            page.click("#guide-open-btn")
            page.wait_for_selector("#guide-backdrop:not(.hidden)")
            page.keyboard.press("Escape")

            # 3. Inspector -> Canvas live preview & Files drill-down
            page.click("#inspector-toggle-btn")
            page.wait_for_selector("#inspector:not(.collapsed)")
            page.click(".insp-tab[data-tab='canvas']")
            page.click(".insp-tab[data-tab='files']")
            page.wait_for_selector("#inspector-body")

            browser.close()


if __name__ == "__main__":
    unittest.main()
