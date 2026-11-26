#!/usr/bin/env python3
"""
KAKU — Desktop Icon Mode Selector Launcher (Tkinter Cyber-Dark UI)
Presents all 5+1 operational modes when clicking the Desktop KAKU icon.
No mode or hardware node activates until the user explicitly selects a mode.
"""

import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox
import urllib.request

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from brain.modes.mode_manager import MODE_SPECS

ICON_PATH = os.path.join(ROOT_DIR, "assets", "kaku_icon.ico")
PYTHONW_EXE = os.path.join(ROOT_DIR, ".venv", "Scripts", "pythonw.exe")
PYTHON_EXE = os.path.join(ROOT_DIR, ".venv", "Scripts", "python.exe")


def _http_json(url: str, data: dict | None = None, timeout: float = 2.0):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _ensure_ollama():
    try:
        _http_json("http://127.0.0.1:11434/api/tags", timeout=1.2)
        return
    except Exception:
        pass
    ollama_exe = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")
    if os.path.isfile(ollama_exe):
        subprocess.Popen(
            [ollama_exe, "serve"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


def _stop_pc_audio_node():
    """Stops any running PC audio daemon when Mode 1 (Text-Only Lockdown) is selected."""
    ps_cmd = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -like '*--mode laptop*' -or $_.CommandLine -like '*audio_node.py*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _launch_for_mode(mode_id: int, status_cb):
    py_bin = PYTHONW_EXE if os.path.isfile(PYTHONW_EXE) else PYTHON_EXE
    create_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    status_cb(f"Starting Mode {mode_id}: Checking local Ollama core...")
    _ensure_ollama()

    # Check if Bridge Server is already running
    server_up = False
    try:
        h = _http_json("http://127.0.0.1:8765/health", timeout=1.2)
        server_up = h.get("status") == "online"
    except Exception:
        server_up = False

    if not server_up:
        status_cb(f"Starting KAKU Bridge Server in Mode {mode_id}...")
        env = os.environ.copy()
        env["KAKU_INITIAL_MODE"] = str(mode_id)
        subprocess.Popen(
            [py_bin, os.path.join(ROOT_DIR, "main.py"), "--mode", "server"],
            cwd=ROOT_DIR,
            env=env,
            creationflags=create_flags,
        )
        for _ in range(36):
            time.sleep(0.5)
            try:
                h = _http_json("http://127.0.0.1:8765/health", timeout=1.2)
                if h.get("status") == "online" and h.get("agent_ready"):
                    server_up = True
                    break
            except Exception:
                pass

    # Apply the exact chosen mode on the live server
    status_cb(f"Activating {MODE_SPECS[mode_id].name}...")
    try:
        _http_json("http://127.0.0.1:8765/api/modes/select", data={"mode": mode_id}, timeout=5.0)
    except Exception as e:
        raise RuntimeError(f"Could not activate Mode {mode_id} on Bridge Server: {e}")

    # Mode 1 physically blocks mic/speaker; Modes 2..6 connect PC Audio Node
    if mode_id == 1:
        status_cb("Enforcing Mode 1 hardware lockdown (mic/speaker disabled)...")
        _stop_pc_audio_node()
    else:
        status_cb("Starting PC Audio Node (microphone & speakers)...")
        subprocess.Popen(
            [py_bin, os.path.join(ROOT_DIR, "main.py"), "--mode", "laptop", "--host", "127.0.0.1", "--port", "8765"],
            cwd=ROOT_DIR,
            creationflags=create_flags,
        )

    # Open Mission Control in standalone app window
    status_cb("Opening KAKU Mission Control...")
    edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    url = "http://127.0.0.1:8765/"
    if os.path.isfile(edge):
        subprocess.Popen([edge, f"--app={url}"])
    elif os.path.isfile(chrome):
        subprocess.Popen([chrome, f"--app={url}"])
    else:
        os.startfile(url)


class KakuModeLauncherApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("KAKU — Select Operational Mode")
        self.root.configure(bg="#0a0d14")
        self.root.resizable(False, False)
        if os.path.isfile(ICON_PATH):
            try:
                self.root.iconbitmap(ICON_PATH)
            except Exception:
                pass

        width, height = 740, 620
        sx = (self.root.winfo_screenwidth() - width) // 2
        sy = max(20, (self.root.winfo_screenheight() - height) // 2)
        self.root.geometry(f"{width}x{height}+{sx}+{sy}")

        self._busy = False
        self._buttons = []
        self._build_ui()

    def _build_ui(self):
        header = tk.Frame(self.root, bg="#101624", highlightbackground="#00d2ff", highlightthickness=1)
        header.pack(fill="x", padx=18, pady=(16, 10))

        tk.Label(
            header, text="KAKU  •  CHOOSE OPERATIONAL MODE",
            font=("Segoe UI", 15, "bold"), fg="#00d2ff", bg="#101624"
        ).pack(anchor="w", padx=16, pady=(12, 2))

        tk.Label(
            header,
            text="Select a mode below to activate KAKU. Global Privacy Rule: Web access ALWAYS asks permission & zero data is uploaded.",
            font=("Segoe UI", 9), fg="#94a3b8", bg="#101624"
        ).pack(anchor="w", padx=16, pady=(0, 12))

        grid = tk.Frame(self.root, bg="#0a0d14")
        grid.pack(fill="both", expand=True, padx=18, pady=4)

        accent_map = {
            1: "#94a3b8",
            2: "#00d2ff",
            3: "#3a86ff",
            4: "#00f59b",
            5: "#ffb703",
            6: "#ff3366",
        }

        for mode_id in range(1, 7):
            spec = MODE_SPECS[mode_id]
            accent = accent_map[mode_id]
            card = tk.Frame(grid, bg="#101624", highlightbackground="#1e293b", highlightthickness=1)
            card.pack(fill="x", pady=5)

            left = tk.Frame(card, bg="#101624")
            left.pack(side="left", fill="both", expand=True, padx=14, pady=10)

            rarity_tag = ""
            if spec.rarity == "minimum_usage":
                rarity_tag = "  [MINIMUM USAGE]"
            elif spec.rarity == "extremely_rare":
                rarity_tag = "  [EXTREMELY RARE • FUTURE ROBOTICS]"

            tk.Label(
                left, text=f"{spec.name}{rarity_tag}",
                font=("Segoe UI", 10, "bold"), fg=accent, bg="#101624", anchor="w"
            ).pack(fill="x")

            tk.Label(
                left, text=spec.description,
                font=("Segoe UI", 8), fg="#cbd5e1", bg="#101624", anchor="w", justify="left", wraplength=510
            ).pack(fill="x", pady=(2, 0))

            btn = tk.Button(
                card,
                text=f"Activate M{mode_id}",
                command=lambda m=mode_id: self._on_select(m),
                font=("Segoe UI", 9, "bold"),
                bg=accent,
                fg="#060911",
                activebackground="#ffffff",
                relief="flat",
                cursor="hand2",
                width=13,
                pady=7,
            )
            btn.pack(side="right", padx=14, pady=10)
            self._buttons.append(btn)

        self.status_var = tk.StringVar(value="Standing by — choose a mode to launch KAKU.")
        tk.Label(
            self.root, textvariable=self.status_var,
            font=("Consolas", 9), fg="#00d2ff", bg="#0a0d14", anchor="w"
        ).pack(fill="x", padx=20, pady=(6, 14))

    def _on_select(self, mode_id: int):
        if self._busy:
            return
        if mode_id == 5:
            ok = messagebox.askyesno(
                "Confirm Auto-Pilot Mode (Mode 5)",
                "Mode 5 (Auto-Pilot) grants full autonomous PC & project execution access (intended for minimum usage).\n\n"
                "KAKU will still ask permission for web access and important/destructive actions.\n\nActivate Mode 5?",
            )
            if not ok:
                return
        elif mode_id == 6:
            ok = messagebox.askyesno(
                "Confirm KAKU The Knight (Mode 6)",
                "Mode 6 (KAKU The Knight) is an extremely rare experimental mode reserved for future robotics hardware.\n\n"
                "Activate Mode 6 in Safety-Interlocked Standby?",
            )
            if not ok:
                return

        self._busy = True
        for b in self._buttons:
            b.configure(state="disabled")

        def worker():
            try:
                _launch_for_mode(mode_id, lambda msg: self.root.after(0, self.status_var.set, msg))
                self.root.after(200, self.root.destroy)
            except Exception as err:
                def on_err():
                    self._busy = False
                    for b in self._buttons:
                        b.configure(state="normal")
                    self.status_var.set(f"Error: {err}")
                    messagebox.showerror("KAKU Launch Error", str(err))
                self.root.after(0, on_err)

        threading.Thread(target=worker, daemon=True).start()


def main():
    root = tk.Tk()
    KakuModeLauncherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
