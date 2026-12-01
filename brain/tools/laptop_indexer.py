"""
KAKU — Laptop App, File & Folder Discovery Indexer
Discovers installed Windows apps (Win32 + UWP via Get-StartApps), Start Menu/Desktop
shortcuts, system settings, and user files with fuzzy disambiguation support.
"""

import difflib
import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

logger = logging.getLogger("KakuIndexer")

# How long to cache the installed apps list before refreshing automatically (seconds)
_APP_CACHE_TTL = 300.0


@dataclass
class LaptopItem:
    name: str
    kind: str        # "app", "folder", "file", "setting", "web"
    target: str      # AppID, file path, ms-settings URI, or URL
    subtitle: str = ""


@dataclass
class MatchCandidate:
    item: LaptopItem
    score: float


_SYSTEM_SETTINGS: List[Tuple[str, str, str]] = [
    ("Windows Settings", "ms-settings:", "System Settings"),
    ("Wi-Fi Settings", "ms-settings:network-wifi", "Network & Internet"),
    ("Bluetooth Settings", "ms-settings:bluetooth", "Devices"),
    ("Display Settings", "ms-settings:display", "Screen & Brightness"),
    ("Sound Settings", "ms-settings:sound", "Audio Devices"),
    ("Battery Settings", "ms-settings:batterysaver", "Power & Battery"),
    ("Task Manager", "taskmgr.exe", "Process Monitor"),
    ("Control Panel", "control.exe", "Classic Control Panel"),
    ("Device Manager", "devmgmt.msc", "Hardware Devices"),
    ("Command Prompt", "cmd.exe", "CMD Terminal"),
    ("PowerShell", "powershell.exe", "Windows PowerShell"),
    ("Paint", "mspaint.exe", "Microsoft Paint"),
    ("Snipping Tool", "snippingtool.exe", "Screen Capture"),
    ("Notepad", "notepad.exe", "Text Editor"),
    ("Calculator", "calc.exe", "Windows Calculator"),
    ("File Explorer", "explorer.exe", "Windows Explorer"),
]

_COMMON_SITES: List[Tuple[str, str, str]] = [
    ("YouTube", "https://www.youtube.com", "Video Platform"),
    ("Google", "https://www.google.com", "Web Search"),
    ("Gmail", "https://mail.google.com", "Email"),
    ("GitHub", "https://github.com", "Code Repositories"),
    ("WhatsApp Web", "https://web.whatsapp.com", "Messaging"),
    ("Google Maps", "https://maps.google.com", "Navigation"),
]

_ALIASES = {
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "code": "visual studio code",
    "browser": "microsoft edge",
    "edge": "microsoft edge",
    "chrome": "google chrome",
    "terminal": "windows terminal",
    "wt": "windows terminal",
    "calc": "calculator",
    "files": "file explorer",
    "explorer": "file explorer",
    "task manager": "task manager",
    "settings": "windows settings",
    "wifi": "wi-fi settings",
    "mail": "gmail",
}

_SEARCH_SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    "$RECYCLE.BIN", "System Volume Information", "AppData", "Windows",
}


class LaptopIndexer:
    """Indexes installed apps, folders, settings, and user files on the Windows laptop."""

    def __init__(self):
        self._apps_cache: List[LaptopItem] = []
        self._last_refresh: float = 0.0

    def refresh(self) -> int:
        """Rebuilds the app, shortcut, folder, and setting index."""
        items: List[LaptopItem] = []
        seen_keys = set()

        def _add(item: LaptopItem):
            key = (item.name.lower(), item.kind, item.target.lower())
            if key not in seen_keys:
                seen_keys.add(key)
                items.append(item)

        # 1. Windows Start Apps (UWP + Win32 shortcuts registered in Start)
        for name, app_id in self._query_start_apps():
            _add(LaptopItem(name=name, kind="app", target=f"shell:AppsFolder\\{app_id}", subtitle="Installed App"))

        # 2. Start Menu & Desktop .lnk / .url shortcuts
        user_profile = os.environ.get("USERPROFILE", os.path.expanduser("~"))
        shortcut_dirs = [
            os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(user_profile, "Desktop"),
            os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "Desktop"),
        ]
        for base_dir in shortcut_dirs:
            if not base_dir or not os.path.isdir(base_dir):
                continue
            for root, _dirs, files in os.walk(base_dir):
                for fn in files:
                    low = fn.lower()
                    if low.endswith((".lnk", ".url")) and "uninstall" not in low:
                        clean_name = os.path.splitext(fn)[0]
                        _add(LaptopItem(
                            name=clean_name,
                            kind="app",
                            target=os.path.join(root, fn),
                            subtitle="Shortcut",
                        ))

        # 3. User Folders & Drives
        for folder_name in ("Desktop", "Downloads", "Documents", "Pictures", "Videos", "Music"):
            folder_path = os.path.join(user_profile, folder_name)
            if os.path.isdir(folder_path):
                _add(LaptopItem(name=folder_name, kind="folder", target=folder_path, subtitle="User Folder"))
        _add(LaptopItem(name="Home Folder", kind="folder", target=user_profile, subtitle="User Profile"))

        for drive in ("C:\\", "D:\\", "E:\\"):
            if os.path.isdir(drive):
                _add(LaptopItem(name=f"{drive[0]} Drive", kind="folder", target=drive, subtitle="Local Drive"))

        # 4. System Settings & Utilities
        for name, target, sub in _SYSTEM_SETTINGS:
            _add(LaptopItem(name=name, kind="setting", target=target, subtitle=sub))

        # 5. Common Web Shortcuts
        for name, url, sub in _COMMON_SITES:
            _add(LaptopItem(name=name, kind="web", target=url, subtitle=sub))

        self._apps_cache = items
        self._last_refresh = time.time()
        logger.info("🗂️ Laptop index refreshed: %d launchable items.", len(items))
        return len(items)

    def _ensure_cache(self):
        if not self._apps_cache or (time.time() - self._last_refresh) > _APP_CACHE_TTL:
            self.refresh()

    @staticmethod
    def _query_start_apps() -> List[Tuple[str, str]]:
        """Queries Windows Start Apps via PowerShell Get-StartApps."""
        ps_cmd = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).strip()
            if not out:
                return []
            data = json.loads(out)
            if isinstance(data, dict):
                data = [data]
            results: List[Tuple[str, str]] = []
            for entry in data:
                name = (entry.get("Name") or "").strip()
                app_id = (entry.get("AppID") or "").strip()
                if name and app_id and "uninstall" not in name.lower():
                    results.append((name, app_id))
            return results
        except Exception as e:
            logger.warning("⚠️ Get-StartApps failed (%s). Using shortcut fallback.", e)
            return []

    def search_user_files(self, query: str, max_depth: int = 3, max_results: int = 8) -> List[LaptopItem]:
        """Searches user folders (Desktop, Downloads, Documents, etc.) and workspace for files/folders."""
        q = query.strip().lower()
        if not q:
            return []

        user_profile = os.environ.get("USERPROFILE", os.path.expanduser("~"))
        search_roots = [
            os.path.join(user_profile, "Desktop"),
            os.path.join(user_profile, "Downloads"),
            os.path.join(user_profile, "Documents"),
            os.path.join(user_profile, "Pictures"),
            os.path.join(user_profile, "Videos"),
            os.path.join(user_profile, "Music"),
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        ]

        hits: List[Tuple[float, LaptopItem]] = []
        seen_paths = set()
        tokens = [t for t in q.split() if t]

        for root_dir in search_roots:
            if not os.path.isdir(root_dir):
                continue
            base_depth = root_dir.rstrip("\\/").count(os.sep)
            for cur_root, dirs, files in os.walk(root_dir):
                cur_depth = cur_root.rstrip("\\/").count(os.sep) - base_depth
                dirs[:] = [d for d in dirs if d not in _SEARCH_SKIP_DIRS and not d.startswith(".")]
                if cur_depth >= max_depth:
                    dirs[:] = []

                for entry_name, kind in ([(d, "folder") for d in dirs] + [(f, "file") for f in files]):
                    full_path = os.path.join(cur_root, entry_name)
                    norm_path = full_path.lower()
                    if norm_path in seen_paths:
                        continue
                    stem = os.path.splitext(entry_name)[0].lower()
                    full_low = entry_name.lower()
                    if q in full_low or all(t in full_low for t in tokens):
                        seen_paths.add(norm_path)
                        score = 0.95 if stem == q else (0.85 if full_low.startswith(q) else 0.72)
                        parent_label = os.path.basename(cur_root) or cur_root
                        hits.append((score, LaptopItem(
                            name=entry_name,
                            kind=kind,
                            target=full_path,
                            subtitle=f"In {parent_label}",
                        )))
                        if len(hits) >= 40:
                            break
                if len(hits) >= 40:
                    break

        hits.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _score, item in hits[:max_results]]

    @staticmethod
    def _score_name(query: str, candidate_name: str) -> float:
        q = query.lower().strip()
        c = candidate_name.lower().strip()
        if not q or not c:
            return 0.0
        if q == c:
            return 1.0

        q_tokens = q.split()
        c_tokens = c.split()

        if c.startswith(q):
            return 0.92
        if q in c_tokens:
            return 0.88
        if q in c:
            return 0.80
        if len(q_tokens) > 1 and all(any(t in ct for ct in c_tokens) for t in q_tokens):
            return 0.83

        # Fuzzy sequence similarity
        ratio = difflib.SequenceMatcher(None, q, c).ratio()
        best_token_ratio = max((difflib.SequenceMatcher(None, q, ct).ratio() for ct in c_tokens), default=0.0)
        return max(ratio, best_token_ratio * 0.92)

    def find_matches(self, raw_query: str, include_files: bool = True, limit: int = 6) -> List[MatchCandidate]:
        """Finds ranked matches across installed apps, folders, settings, sites, and user files."""
        self._ensure_cache()
        cleaned = raw_query.strip().strip("\"'.,!?")
        for article in ("the ", "my ", "a ", "an "):
            if cleaned.lower().startswith(article):
                cleaned = cleaned[len(article):].strip()
                break
        if not cleaned:
            return []

        expanded = _ALIASES.get(cleaned.lower(), cleaned)
        queries = [cleaned.lower()]
        if expanded.lower() != cleaned.lower():
            queries.append(expanded.lower())

        scored: List[MatchCandidate] = []
        seen_names = set()

        for item in self._apps_cache:
            best = max(self._score_name(q, item.name) for q in queries)
            # Slight preference for apps/folders/settings over web links on ties
            if item.kind == "web":
                best -= 0.03
            if best >= 0.52:
                dedup_key = (item.name.lower(), item.kind)
                if dedup_key not in seen_names:
                    seen_names.add(dedup_key)
                    scored.append(MatchCandidate(item=item, score=best))

        # Search user files/folders if requested (e.g., "open resume", "open kaku")
        if include_files:
            file_hits = self.search_user_files(cleaned, max_depth=3, max_results=5)
            for f_item in file_hits:
                score = self._score_name(cleaned, os.path.splitext(f_item.name)[0])
                if score < 0.72:
                    score = 0.72
                dedup_key = (f_item.name.lower(), f_item.kind, f_item.target.lower())
                if dedup_key not in seen_names:
                    seen_names.add(dedup_key)
                    scored.append(MatchCandidate(item=f_item, score=score))

        scored.sort(key=lambda m: m.score, reverse=True)

        # Deduplicate near-identical names (e.g. StartApps + .lnk shortcut pointing to same app)
        unique: List[MatchCandidate] = []
        seen_display = set()
        for m in scored:
            norm = (m.item.name.lower(), m.item.kind)
            if norm not in seen_display:
                seen_display.add(norm)
                unique.append(m)
            if len(unique) >= limit:
                break
        return unique

    def resolve_open(self, query: str, allow_files: bool = True) -> Tuple[str, List[LaptopItem]]:
        """
        Resolves an open request into:
          ("exact", [winner])
          ("ambiguous", [option1, option2, ...])
          ("not_found", [])
        """
        candidates = self.find_matches(query, include_files=allow_files, limit=5)
        if not candidates:
            return ("not_found", [])

        top = candidates[0]
        if len(candidates) == 1:
            if top.score >= 0.62:
                return ("exact", [top.item])
            return ("ambiguous", [top.item])

        second = candidates[1]
        # Exact/unambiguous winner: exact match or clearly separated from runner-up
        if top.score >= 0.95 and second.score < 0.92:
            return ("exact", [top.item])
        if top.score >= 0.82 and (top.score - second.score) >= 0.14:
            return ("exact", [top.item])

        # Multiple plausible options -> return top 4 for interactive clarification
        plausible = [c.item for c in candidates if c.score >= max(0.55, top.score - 0.18)][:4]
        if len(plausible) == 1 and top.score >= 0.68:
            return ("exact", plausible)
        return ("ambiguous", plausible if plausible else [c.item for c in candidates[:3]])

