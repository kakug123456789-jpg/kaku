"""
KAKU — System Automation Tools
Full Windows laptop control: smart app/file/folder launcher, volume & media controls,
running process inspection/closing, screenshots, web search, power state, and metrics.
"""

import ctypes
import datetime
import json
import logging
import os
import subprocess
import urllib.parse
import webbrowser
from typing import Any, Dict, List, Optional

from brain.tools.laptop_indexer import LaptopIndexer, LaptopItem

logger = logging.getLogger("KakuTools")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SystemTools:
    _indexer = LaptopIndexer()

    @classmethod
    def refresh_index(cls) -> str:
        count = cls._indexer.refresh()
        return f"Laptop index refreshed. I now see {count} apps, folders, and settings."

    @staticmethod
    def get_local_time() -> str:
        """Returns the current formatted date and time."""
        now = datetime.datetime.now()
        return f"Current time is {now.strftime('%I:%M %p')} on {now.strftime('%A, %B %d, %Y')}."

    @staticmethod
    def get_system_metrics() -> Dict[str, Any]:
        """Queries CPU usage, RAM utilization, and battery status."""
        try:
            import psutil
            cpu_pct = psutil.cpu_percent(interval=0.2)
            ram = psutil.virtual_memory()
            battery = psutil.sensors_battery()
            battery_str = f"{battery.percent}% ({'Charging' if battery.power_plugged else 'Discharging'})" if battery else "Desktop (No battery)"

            return {
                "cpu_usage": f"{cpu_pct}%",
                "ram_usage": f"{ram.percent}% (Used: {ram.used / (1024**3):.1f}GB / {ram.total / (1024**3):.1f}GB)",
                "battery": battery_str
            }
        except ImportError:
            return {"status": "psutil library required for real-time telemetry."}

    @staticmethod
    def _with_endpoint_volume(fn):
        import comtypes
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        comtypes.CoInitialize()
        try:
            devices = AudioUtilities.GetSpeakers()
            if hasattr(devices, "EndpointVolume"):
                volume = devices.EndpointVolume
            else:
                interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                volume = cast(interface, POINTER(IAudioEndpointVolume))
            return fn(volume)
        finally:
            comtypes.CoUninitialize()

    @classmethod
    def get_volume(cls) -> int:
        """Returns current master volume (0-100)."""
        return cls._with_endpoint_volume(
            lambda vol: int(round(vol.GetMasterVolumeLevelScalar() * 100))
        )

    @classmethod
    def set_volume(cls, level: int) -> str:
        """Sets the master system volume (0-100)."""
        level = max(0, min(100, level))
        try:
            cls._with_endpoint_volume(
                lambda vol: vol.SetMasterVolumeLevelScalar(level / 100.0, None)
            )
            return f"Master volume set to {level}%."
        except Exception as e:
            return f"Volume control encountered an error: {e}"

    @classmethod
    def adjust_volume(cls, delta: int) -> str:
        """Increases or decreases master volume by delta percent."""
        try:
            current = cls.get_volume()
            target = max(0, min(100, current + delta))
            cls.set_volume(target)
            return f"Master volume adjusted from {current}% to {target}%."
        except Exception as e:
            return f"Volume adjustment failed: {e}"

    @staticmethod
    def media_control(action: str) -> str:
        """Sends Windows hardware media key events (play_pause, next, prev, stop)."""
        vk_map = {
            "play_pause": 0xB3,
            "play": 0xB3,
            "pause": 0xB3,
            "next": 0xB0,
            "previous": 0xB1,
            "prev": 0xB1,
            "stop": 0xB2,
        }
        vk = vk_map.get(action.lower().strip())
        if not vk:
            return f"Unknown media action '{action}'."
        try:
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
            label = action.replace("_", " ").capitalize()
            return f"Media command sent: {label}."
        except Exception as e:
            return f"Media control failed: {e}"

    @classmethod
    def open_item(cls, item: LaptopItem) -> str:
        """Opens an indexed LaptopItem (app, folder, file, setting, or web URL)."""
        try:
            if item.kind == "web":
                webbrowser.open(item.target)
                return f"Opening {item.name} in your browser."
            if item.target.startswith("shell:AppsFolder\\"):
                subprocess.Popen(["explorer.exe", item.target])
                return f"Opening {item.name}."
            if item.target.startswith("ms-settings:") or os.path.exists(item.target):
                os.startfile(item.target)
                return f"Opening {item.name}."
            subprocess.Popen(item.target, shell=True)
            return f"Launching {item.name}."
        except Exception as e:
            logger.error("❌ Failed to open %s (%s): %s", item.name, item.target, e)
            return f"I found {item.name}, but couldn't launch it: {e}"

    @classmethod
    def resolve_and_open(cls, query: str, allow_files: bool = True) -> Dict[str, Any]:
        """
        Smart laptop opener with interactive disambiguation and mode/web safety gates.
        Returns:
          {
            "status": "opened" | "ambiguous" | "needs_web_permission" | "blocked_files" | "not_found",
            "reply": str,
            "options": List[LaptopItem],
            "web_target": Optional[str]
          }
        """
        cleaned = query.strip().strip("\"'.,!?")
        # Direct filesystem path check (Mode 4+ only)
        if os.path.exists(cleaned):
            if not allow_files:
                return {
                    "status": "blocked_files",
                    "reply": "Opening local files and folders is blocked in your current mode. Switch to Mode 4 (CSE AI/ML Studio) or Mode 5 (Auto-Pilot).",
                    "options": [],
                }
            item = LaptopItem(name=os.path.basename(cleaned) or cleaned, kind="folder" if os.path.isdir(cleaned) else "file", target=cleaned)
            return {"status": "opened", "reply": cls.open_item(item), "options": [item]}

        # Direct URL check -> ALWAYS require web permission
        if cleaned.startswith(("http://", "https://")) or (
            "." in cleaned and " " not in cleaned and not os.path.exists(cleaned)
            and any(cleaned.lower().endswith(tld) for tld in (".com", ".org", ".net", ".io", ".dev", ".ai", ".in"))
        ):
            url = cleaned if cleaned.startswith(("http://", "https://")) else f"https://{cleaned}"
            return {
                "status": "needs_web_permission",
                "reply": f"Web Access Permission Required: May I open {url} in your browser? No local data will be uploaded. Say 'Yes' to allow or 'Cancel'.",
                "options": [],
                "web_target": url,
            }

        status, items = cls._indexer.resolve_open(cleaned, allow_files=allow_files)
        if status == "exact" and items:
            chosen = items[0]
            if not allow_files and chosen.kind in ("file", "folder"):
                return {
                    "status": "blocked_files",
                    "reply": f"'{chosen.name}' is a {chosen.kind}, and file/folder access is disabled in this mode. Switch to Mode 4 or Mode 5.",
                    "options": [],
                }
            if chosen.kind == "web":
                return {
                    "status": "needs_web_permission",
                    "reply": f"Web Access Permission Required: May I open {chosen.name} ({chosen.target}) in your browser? No local data will be uploaded. Say 'Yes' to allow or 'Cancel'.",
                    "options": [chosen],
                    "web_target": chosen.target,
                }
            reply = cls.open_item(chosen)
            return {"status": "opened", "reply": reply, "options": items}

        if status == "ambiguous" and items:
            if not allow_files:
                items = [it for it in items if it.kind not in ("file", "folder")]
                if not items:
                    return {
                        "status": "blocked_files",
                        "reply": "That matches files/folders, which require Mode 4 (CSE AI/ML Studio) or Mode 5 (Auto-Pilot).",
                        "options": [],
                    }
            lines = [f"{idx}. {it.name} ({it.kind})" for idx, it in enumerate(items, start=1)]
            options_text = ", ".join(lines)
            reply = (
                f"I found a few matches for '{cleaned}': {options_text}. "
                f"Which one should I open? Say the number or name, or say cancel."
            )
            return {"status": "ambiguous", "reply": reply, "options": items}

        return {
            "status": "not_found",
            "reply": f"I couldn't find anything matching '{cleaned}' on your laptop. Should I ask permission to search Google for '{cleaned}', or give me a more specific name?",
            "options": [],
        }

    @classmethod
    def find_files(cls, query: str) -> List[LaptopItem]:
        """Searches user directories for files/folders matching query."""
        return cls._indexer.search_user_files(query, max_depth=3, max_results=6)

    @staticmethod
    def web_search(query: str, site: str = "google") -> str:
        """Opens a web search on Google or YouTube in the default browser."""
        encoded = urllib.parse.quote_plus(query.strip())
        if site == "youtube":
            url = f"https://www.youtube.com/results?search_query={encoded}"
            webbrowser.open(url)
            return f"Searching YouTube for {query.strip()}."
        url = f"https://www.google.com/search?q={encoded}"
        webbrowser.open(url)
        return f"Searching Google for {query.strip()}."

    @staticmethod
    def take_screenshot() -> str:
        """Captures the laptop screen and saves a PNG screenshot."""
        out_dir = os.path.join(os.path.expanduser("~"), "Pictures", "Kaku Screenshots")
        if not os.path.isdir(os.path.dirname(out_dir)):
            out_dir = os.path.join(_ROOT_DIR, "temp", "screenshots")
        os.makedirs(out_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = os.path.join(out_dir, f"kaku_screenshot_{ts}.png")
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
            "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); "
            f"$bmp.Save('{out_path}', [System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose()"
        )
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=True, timeout=10)
            return f"Screenshot saved to {out_path}."
        except Exception as e:
            return f"Failed to capture screenshot: {e}"

    @staticmethod
    def list_running_apps() -> List[Dict[str, str]]:
        """Returns open desktop applications with visible window titles."""
        ps_cmd = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Get-Process | Where-Object { $_.MainWindowTitle -ne '' } | "
            "Select-Object ProcessName, Id, MainWindowTitle | ConvertTo-Json -Compress"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6,
            ).strip()
            if not out:
                return []
            data = json.loads(out)
            if isinstance(data, dict):
                data = [data]
            return [
                {
                    "name": d.get("ProcessName", ""),
                    "pid": str(d.get("Id", "")),
                    "title": d.get("MainWindowTitle", ""),
                }
                for d in data
            ]
        except Exception:
            return []

    @classmethod
    def close_app(cls, process_name: str) -> str:
        """Closes a running Windows application gracefully by process name."""
        clean = process_name.strip().lower()
        ps_cmd = (
            f"Get-Process | Where-Object {{ $_.ProcessName -ieq '{clean}' -or $_.MainWindowTitle -ilike '*{clean}*' }} | "
            "ForEach-Object { if (-not $_.CloseMainWindow()) { Stop-Process -Id $_.Id -Force } }"
        )
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=True, timeout=6)
            return f"Closed {process_name}."
        except Exception as e:
            return f"Could not close {process_name}: {e}"

    @classmethod
    def launch_app(cls, app_name: str) -> str:
        """Legacy direct wrapper — resolves via smart opener and returns reply string."""
        res = cls.resolve_and_open(app_name)
        return res["reply"]

    @staticmethod
    def lock_pc() -> str:
        """Locks the Windows workstation."""
        try:
            subprocess.run("rundll32.exe user32.dll,LockWorkStation", shell=True)
            return "Host workstation locked."
        except Exception as e:
            return f"Failed to lock workstation: {e}"

    @staticmethod
    def sleep_pc() -> str:
        """Puts the Windows laptop to sleep."""
        try:
            subprocess.run("rundll32.exe powrprof.dll,SetSuspendState 0,1,0", shell=True)
            return "Putting the laptop to sleep."
        except Exception as e:
            return f"Failed to sleep workstation: {e}"
