"""
KAKU — Mode 4 Builder Project Studio & Safe File Tools
Empowers BTech CSE (AI/ML) project creation, file inspection, and safe local execution.
"""

import logging
import os
import re
import subprocess
import tempfile
from typing import Dict, List, Tuple

logger = logging.getLogger("KakuStudio")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROJECTS_ROOT = os.path.join(_ROOT_DIR, "projects")

_BLOCKED_SYSTEM_PREFIXES = (
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
)

_SENSITIVE_PATH_PARTS = ("\\.ssh\\", "\\.aws\\", "\\.gnupg\\", "\\credentials\\", "\\google\\chrome\\user data\\", "\\microsoft\\edge\\user data\\")
_SENSITIVE_FILENAMES = (
    ".env", "id_rsa", "id_ed25519", "secrets.json", "service_account.json",
    "credentials.json", ".npmrc", ".pypirc", ".netrc", "login data", "cookies",
)

# Commands blocked in Auto-Pilot without explicit user override / potential data upload
_DANGEROUS_CMD_PATTERNS = (
    re.compile(r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r", re.IGNORECASE),
    re.compile(r"\brmdir\s+/s|\brd\s+/s|\bdel\s+/s|\bformat(?:\.com)?\s+[a-z]:|\bdiskpart\b|\breg\s+(?:delete|add)\b", re.IGNORECASE),
    re.compile(r"\b(?:shutdown|restart-computer|stop-computer|vssadmin|bcdedit)\b", re.IGNORECASE),
    re.compile(r"\bpowershell\b.*(?:-enc\b|-encodedcommand\b)", re.IGNORECASE),
    re.compile(r"\bshutil\.rmtree\b|\bos\.system\s*\(", re.IGNORECASE),
    re.compile(
        r"\b(?:certutil|certreq|bitsadmin|schtasks|net\s+user|icacls|takeown|cipher\s+/w|"
        r"mshta|wmic|rundll32|regsvr32|cscript|wscript|msiexec|sc\s+(?:config|delete))\b",
        re.IGNORECASE,
    ),
)
_EXFIL_CMD_PATTERNS = (
    re.compile(r"\b(?:curl|wget|invoke-webrequest|invoke-restmethod|iwr|irm|scp|sftp|ftp|ssh|nc|netcat)\b", re.IGNORECASE),
)

_TEMPLATES: Dict[str, Dict[str, str]] = {
    "ml_pipeline": {
        "requirements.txt": "numpy>=1.24.0\npandas>=2.0.0\nscikit-learn>=1.4.0\nmatplotlib>=3.8.0\n",
        "README.md": "# {name}\n\nBTech CSE (AI/ML) Machine Learning Pipeline scaffolded by KAKU.\n\n## Run\n```bash\npython main.py\n```\n",
        "main.py": '''"""Baseline Scikit-Learn Classification Pipeline."""
import numpy as np
from sklearn.datasets import load_iris
from sklearn.model_selection import train_test_split
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, classification_report


def main():
    data = load_iris()
    X_train, X_test, y_train, y_test = train_test_split(
        data.data, data.target, test_size=0.2, random_state=42, stratify=data.target
    )
    model = RandomForestClassifier(n_estimators=100, random_state=42)
    model.fit(X_train, y_train)
    preds = model.predict(X_test)
    print(f"Accuracy: {accuracy_score(y_test, preds):.4f}")
    print(classification_report(y_test, preds, target_names=data.target_names))


if __name__ == "__main__":
    main()
''',
    },
    "pytorch_dl": {
        "requirements.txt": "torch>=2.2.0\nnumpy>=1.24.0\n",
        "README.md": "# {name}\n\nPyTorch Deep Learning starter scaffolded by KAKU.\n",
        "main.py": '''"""Minimal PyTorch MLP Training Template."""
import torch
import torch.nn as nn


class SimpleNet(nn.Module):
    def __init__(self, in_dim: int = 8, hidden: int = 32, out_dim: int = 2):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden),
            nn.ReLU(),
            nn.Linear(hidden, out_dim),
        )

    def forward(self, x):
        return self.net(x)


def main():
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = SimpleNet().to(device)
    x = torch.randn(16, 8, device=device)
    y = torch.randint(0, 2, (16,), device=device)
    loss_fn = nn.CrossEntropyLoss()
    opt = torch.optim.Adam(model.parameters(), lr=1e-3)

    for epoch in range(1, 6):
        opt.zero_grad()
        loss = loss_fn(model(x), y)
        loss.backward()
        opt.step()
        print(f"Epoch {epoch}: loss={loss.item():.4f} (device={device})")


if __name__ == "__main__":
    main()
''',
    },
    "fastapi_ai": {
        "requirements.txt": "fastapi>=0.110.0\nuvicorn>=0.28.0\npydantic>=2.0.0\n",
        "README.md": "# {name}\n\nFastAPI AI Microservice scaffolded by KAKU.\n",
        "main.py": '''from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="{name}")


class PredictRequest(BaseModel):
    features: list[float]


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/predict")
def predict(req: PredictRequest):
    score = sum(req.features) / max(1, len(req.features))
    return {"score": round(score, 4), "label": "positive" if score >= 0.5 else "negative"}
''',
    },
    "dsa_practice": {
        "README.md": "# {name}\n\nDSA Practice Workspace scaffolded by KAKU.\n",
        "main.py": '''"""DSA Practice Runner."""
from typing import List


def binary_search(nums: List[int], target: int) -> int:
    lo, hi = 0, len(nums) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if nums[mid] == target:
            return mid
        if nums[mid] < target:
            lo = mid + 1
        else:
            hi = mid - 1
    return -1


if __name__ == "__main__":
    arr = [1, 3, 5, 7, 9, 11]
    print("Index of 7:", binary_search(arr, 7))
''',
    },
    "python": {
        "README.md": "# {name}\n\nPython project scaffolded by KAKU.\n",
        "main.py": '''"""Entry point for {name}."""


def main():
    print("{name} initialized successfully.")


if __name__ == "__main__":
    main()
''',
    },
}


class ProjectStudio:
    """Safe file, project scaffolding, and execution helpers for Modes 4 and 5."""

    @staticmethod
    def _is_safe_path(path: str) -> bool:
        """Resolves symlinks/junctions and blocks Windows system dirs & sensitive credential paths."""
        real_p = os.path.normcase(os.path.realpath(path))
        for prefix in _BLOCKED_SYSTEM_PREFIXES:
            norm_pref = os.path.normcase(prefix)
            if real_p == norm_pref or real_p.startswith(norm_pref + os.sep):
                return False
        padded = real_p + os.sep
        if any(part in padded for part in _SENSITIVE_PATH_PARTS):
            return False
        base = os.path.basename(real_p)
        if base in _SENSITIVE_FILENAMES:
            return False
        return True

    @staticmethod
    def _atomic_write_text(target: str, content: str) -> None:
        """Writes via temp file + atomic os.replace so a crash can never truncate user files."""
        parent = os.path.dirname(os.path.abspath(target)) or PROJECTS_ROOT
        os.makedirs(parent, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".kaku_tmp_", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise

    @classmethod
    def resolve_path(cls, raw_path: str) -> str:
        cleaned = (raw_path or "").replace("\x00", "").strip().strip("\"'")
        if os.path.isabs(cleaned):
            return os.path.abspath(cleaned)
        # Allow relative paths inside PROJECTS_ROOT or workspace
        in_projects = os.path.abspath(os.path.join(PROJECTS_ROOT, cleaned))
        if os.path.exists(in_projects):
            return in_projects
        in_root = os.path.abspath(os.path.join(_ROOT_DIR, cleaned))
        if os.path.exists(in_root):
            return in_root
        return in_projects

    @classmethod
    def list_directory(cls, raw_path: str = "") -> str:
        target = cls.resolve_path(raw_path) if raw_path.strip() else PROJECTS_ROOT
        if not cls._is_safe_path(target):
            return "Access to Windows system directories is restricted for safety."
        if not os.path.exists(target):
            os.makedirs(PROJECTS_ROOT, exist_ok=True)
            if target == PROJECTS_ROOT:
                return f"Projects folder is empty at {PROJECTS_ROOT}."
            return f"Path not found: {target}"
        if os.path.isfile(target):
            size_kb = os.path.getsize(target) / 1024.0
            return f"{os.path.basename(target)} is a file ({size_kb:.1f} KB) at {target}."
        entries = sorted(os.listdir(target))[:25]
        if not entries:
            return f"Directory {target} is empty."
        formatted = []
        for name in entries:
            full = os.path.join(target, name)
            tag = "[DIR]" if os.path.isdir(full) else "[FILE]"
            formatted.append(f"{tag} {name}")
        return f"Contents of {target}: " + ", ".join(formatted)

    @classmethod
    def read_local_file(cls, raw_path: str, max_chars: int = 3500) -> str:
        target = cls.resolve_path(raw_path)
        if not cls._is_safe_path(target):
            return "Access to Windows system directories is restricted."
        if not os.path.isfile(target):
            return f"File not found: {target}"
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                content = f.read(max_chars)
            truncated = os.path.getsize(target) > max_chars
            suffix = "\n... [truncated]" if truncated else ""
            return f"File: {target}\n{content}{suffix}"
        except Exception as e:
            return f"Could not read {target}: {e}"

    @classmethod
    def write_project_file(cls, raw_path: str, content: str, overwrite: bool = False) -> Tuple[str, str]:
        """
        Writes a file inside the projects/workspace area.
        Returns (status, message): status is 'written', 'exists', or 'blocked'.
        """
        target = cls.resolve_path(raw_path)
        if not cls._is_safe_path(target):
            return ("blocked", "Writing into Windows system directories can damage the OS and is not allowed.")
        if os.path.exists(target) and not overwrite:
            return ("exists", f"A file already exists at {target}, so modifying it could overwrite existing work. May I overwrite it?")
        try:
            cls._atomic_write_text(target, content)
            return ("written", f"Saved file at {target}.")
        except Exception as exc:
            logger.error("Atomic write failed for %s: %s", target, exc)
            return ("blocked", f"Could not save file safely at {target}: {exc}")

    @classmethod
    def edit_project_file(cls, raw_path: str, old_text: str, new_text: str) -> Tuple[str, str]:
        """
        Applies a targeted atomic replacement to an existing project/workspace file.
        Returns (status, message): status is 'edited', 'not_found', 'no_match', or 'blocked'.
        """
        if not old_text:
            return ("no_match", "Target snippet to replace cannot be empty.")
        target = cls.resolve_path(raw_path)
        if not cls._is_safe_path(target):
            return ("blocked", "Modifying files inside Windows system or credential paths is not allowed for safety.")
        if not os.path.isfile(target):
            return ("not_found", f"File not found: {target}")
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as f:
                original = f.read()
            if old_text not in original:
                return ("no_match", f"Could not find the target snippet inside {os.path.basename(target)}.")
            updated = original.replace(old_text, new_text, 1)
            cls._atomic_write_text(target, updated)
            return ("edited", f"Updated {target} successfully.")
        except Exception as exc:
            logger.error("Atomic edit failed for %s: %s", target, exc)
            return ("blocked", f"Could not edit file safely at {target}: {exc}")

    @classmethod
    def scaffold_aiml_project(cls, name: str, template: str = "ml_pipeline") -> str:
        """Creates a new CSE AI/ML project directory with starter code."""
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name.strip()).strip("_") or "kaku_aiml_project"
        tpl_key = template.lower().strip()
        if tpl_key not in _TEMPLATES:
            # Infer best template from name/request
            low = (name + " " + template).lower()
            if any(k in low for k in ("torch", "deep", "neural", "cnn", "rnn", "transformer")):
                tpl_key = "pytorch_dl"
            elif any(k in low for k in ("api", "web", "fastapi", "server")):
                tpl_key = "fastapi_ai"
            elif any(k in low for k in ("dsa", "algo", "leetcode", "sort", "tree", "graph")):
                tpl_key = "dsa_practice"
            elif any(k in low for k in ("ml", "ai", "data", "predict", "classif", "regress")):
                tpl_key = "ml_pipeline"
            else:
                tpl_key = "python"

        proj_dir = os.path.join(PROJECTS_ROOT, safe_name)
        if not cls._is_safe_path(proj_dir):
            return "Blocked unsafe project directory path."
        os.makedirs(proj_dir, exist_ok=True)
        files = _TEMPLATES[tpl_key]
        created: List[str] = []
        for rel_name, body in files.items():
            full_path = os.path.join(proj_dir, rel_name)
            if not os.path.exists(full_path):
                with open(full_path, "w", encoding="utf-8") as f:
                    f.write(body.replace("{name}", safe_name))
                created.append(rel_name)

        return f"Created {tpl_key} project '{safe_name}' at {proj_dir} with {', '.join(created) or 'existing files'}."

    @classmethod
    def check_command_safety(cls, cmd: str) -> Tuple[str, str]:
        """
        Classifies a shell command for Mode 4 Builder Auto-Pilot:
          - ('blocked', reason): network exfiltration or destructive OS command
          - ('needs_permission', reason): package install or state-changing command
          - ('safe', ''): local read/test/run script
        """
        low = (cmd or "").lower().strip()
        if not low:
            return ("blocked", "Empty command rejected.")
        for pat in _EXFIL_CMD_PATTERNS:
            m = pat.search(low)
            if m:
                return (
                    "blocked",
                    f"I paused this command because '{m.group(0)}' can transmit local data externally or open unapproved network connections.",
                )
        for pat in _DANGEROUS_CMD_PATTERNS:
            m = pat.search(low)
            if m:
                return (
                    "blocked",
                    f"I cannot automatically run '{cmd}' because '{m.group(0)}' can cause irreversible file deletion, disk damage, or system disruption.",
                )
        if any(k in low for k in ("remove-item", "del ", "erase ", "rmdir ", "rd ", "ren ", "move-item", "taskkill /f")):
            return (
                "needs_permission",
                f"I paused before running '{cmd}' because it deletes, moves, or forcefully terminates resources on your workstation. Please grant permission if you want me to proceed.",
            )
        if any(k in low for k in ("pip install", "npm install", "winget ", "choco ")):
            return (
                "needs_permission",
                f"I paused before running '{cmd}' because installing packages changes your system environment. Please grant permission to proceed.",
            )
        return ("safe", "")

    @classmethod
    def run_project_command(cls, cmd: str, cwd: str = "") -> str:
        """Executes a verified local command inside PROJECTS_ROOT or workspace."""
        safety, reason = cls.check_command_safety(cmd)
        if safety != "safe":
            return reason
        work_dir = cls.resolve_path(cwd) if cwd.strip() else PROJECTS_ROOT
        if not cls._is_safe_path(work_dir):
            return "Running commands inside Windows system or credential paths is blocked for safety."
        os.makedirs(work_dir, exist_ok=True)
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=work_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out = (proc.stdout + "\n" + proc.stderr).strip()
            if len(out) > 1800:
                out = out[:1800] + "\n... [truncated]"
            return f"Exit code {proc.returncode}:\n{out}" if out else f"Command finished with exit code {proc.returncode}."
        except subprocess.TimeoutExpired:
            return "Command timed out after 45 seconds."
        except Exception as e:
            return f"Command execution failed: {e}"
