"""
KAKU — System Automation Tools
Full Windows laptop control: smart app/file/folder launcher, volume & media controls,
running process inspection/closing, screenshots, web search, power state, and metrics.
"""

import ctypes
import ctypes.wintypes as wt
import datetime
import json
import logging
import os
import shlex
import subprocess
import urllib.parse
import webbrowser
from typing import Any, Dict, List, Optional

from brain.tools.laptop_indexer import LaptopIndexer, LaptopItem

logger = logging.getLogger("KakuTools")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_win_user32 = ctypes.WinDLL("user32")
_win_user32.EnumWindows.argtypes = [_WNDENUMPROC, wt.LPARAM]
_win_user32.EnumWindows.restype = wt.BOOL
_win_user32.IsWindowVisible.argtypes = [wt.HWND]
_win_user32.IsWindowVisible.restype = wt.BOOL
_win_user32.GetWindowTextLengthW.argtypes = [wt.HWND]
_win_user32.GetWindowTextLengthW.restype = wt.INT
_win_user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, wt.INT]
_win_user32.GetWindowTextW.restype = wt.INT
_win_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_win_user32.GetWindowThreadProcessId.restype = wt.DWORD
_win_user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_win_user32.PostMessageW.restype = wt.BOOL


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
                if not str(item.target or "").lower().startswith(("http://", "https://")):
                    return f"Refused to open non-HTTP URL for {item.name}."
                webbrowser.open(item.target)
                return f"Opening {item.name} in your browser."
            if item.target.startswith("shell:AppsFolder\\"):
                subprocess.Popen(["explorer.exe", item.target], creationflags=_NO_WINDOW)
                return f"Opening {item.name}."
            if item.target.startswith("ms-settings:") or os.path.exists(item.target):
                os.startfile(item.target)
                return f"Opening {item.name}."
            parts = shlex.split(item.target, posix=False)
            if not parts:
                return f"Could not launch {item.name}: empty target."
            subprocess.Popen(parts, shell=False, creationflags=_NO_WINDOW)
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
        # Direct filesystem path check (Mode 3+ file access)
        if os.path.exists(cleaned):
            if not allow_files:
                return {
                    "status": "blocked_files",
                    "reply": "Opening local files and folders is blocked in your current mode. Switch to Mode 2 (Assistant) or higher.",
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
                    "reply": f"'{chosen.name}' is a {chosen.kind}, and file/folder access is disabled in this mode. Switch to Mode 2 or higher.",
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
                        "reply": "That matches files/folders, which require Mode 2 or higher.",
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
        """Captures the laptop screen silently and saves a PNG screenshot."""
        out_dir = os.path.join(os.path.expanduser("~"), "Pictures", "Kaku Screenshots")
        if not os.path.isdir(os.path.dirname(out_dir)):
            out_dir = os.path.join(_ROOT_DIR, "temp", "screenshots")
        os.makedirs(out_dir, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = os.path.join(out_dir, f"kaku_screenshot_{ts}.png")
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab(all_screens=True)
            img.save(out_path, format="PNG")
            return f"Screenshot saved to {out_path}."
        except Exception:
            pass
        safe_out_ps = out_path.replace("'", "''")
        ps_cmd = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
            "$b = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height; "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); "
            f"$bmp.Save('{safe_out_ps}', [System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose()"
        )
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                check=True,
                timeout=10,
                creationflags=_NO_WINDOW,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return f"Screenshot saved to {out_path}."
        except Exception as e:
            return f"Failed to capture screenshot: {e}"

    @staticmethod
    def list_running_apps() -> List[Dict[str, str]]:
        """Returns open desktop applications with visible window titles via Win32 EnumWindows (0ms, zero console popup)."""
        try:
            import psutil
            apps: List[Dict[str, str]] = []
            seen_pids: set = set()
            proc_cache: Dict[int, str] = {}

            @_WNDENUMPROC
            def _enum_cb(hwnd, _lparam):
                if not _win_user32.IsWindowVisible(hwnd):
                    return True
                length = _win_user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                _win_user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()
                if not title:
                    return True
                pid = wt.DWORD(0)
                _win_user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pid_val = int(pid.value)
                if pid_val <= 0 or pid_val in seen_pids:
                    return True
                seen_pids.add(pid_val)
                name = proc_cache.get(pid_val)
                if name is None:
                    try:
                        name = os.path.splitext(psutil.Process(pid_val).name())[0]
                    except Exception:
                        name = "app"
                    proc_cache[pid_val] = name
                apps.append({"name": name, "pid": str(pid_val), "title": title})
                return True

            _win_user32.EnumWindows(_enum_cb, 0)
            return apps
        except Exception:
            return []

    @classmethod
    def close_app(cls, process_name: str) -> str:
        """Closes a running Windows application gracefully via WM_CLOSE while protecting OS and KAKU."""
        clean = process_name.strip().lower()
        protected = {"explorer", "dwm", "csrss", "wininit", "winlogon", "lsass", "services", "system", "kaku"}
        if not clean or clean in protected:
            return f"Refused to close protected process '{process_name}'."
        try:
            import psutil
            WM_CLOSE = 0x0010
            self_pid = os.getpid()
            matched_pids: set = set()

            for proc in psutil.process_iter(["pid", "name"]):
                if proc.info["pid"] == self_pid:
                    continue
                pname = (proc.info.get("name") or "").lower()
                stem = os.path.splitext(pname)[0]
                if stem == clean or pname == clean:
                    matched_pids.add(proc.info["pid"])

            closed_pids: set = set()

            @_WNDENUMPROC
            def _enum_close(hwnd, _lparam):
                if not _win_user32.IsWindowVisible(hwnd):
                    return True
                pid = wt.DWORD(0)
                _win_user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                pid_val = int(pid.value)
                if pid_val == self_pid:
                    return True
                if pid_val in matched_pids:
                    closed_pids.add(pid_val)
                    _win_user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                elif not matched_pids and len(clean) >= 4:
                    length = _win_user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        _win_user32.GetWindowTextW(hwnd, buf, length + 1)
                        title = buf.value.lower()
                        if clean in title and "kaku" not in title:
                            closed_pids.add(pid_val)
                            _win_user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                return True

            _win_user32.EnumWindows(_enum_close, 0)
            if not closed_pids:
                return f"No running window found matching {process_name}."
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
        """Locks the Windows workstation directly via Win32."""
        try:
            ctypes.windll.user32.LockWorkStation()
            return "Host workstation locked."
        except Exception as e:
            return f"Failed to lock workstation: {e}"

    @staticmethod
    def sleep_pc() -> str:
        """Puts the Windows laptop to sleep cleanly without spawning a console."""
        try:
            ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
            return "Putting the laptop to sleep."
        except Exception as e:
            return f"Failed to sleep workstation: {e}"
