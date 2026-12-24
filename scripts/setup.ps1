<#
.SYNOPSIS
    One-command Windows bootstrap script for Project KAKU.
.DESCRIPTION
    Checks Python (3.11+, 3.13 recommended) and Ollama, pulls any missing required
    local models, creates .venv, installs requirements.txt, offers explicit opt-in
    prompts for pypdf / openwakeword / playwright, and ends with `main.py --mode doctor`.
.PARAMETER SkipModelPull
    Skip pulling missing Ollama models.
.PARAMETER NonInteractive
    Skip interactive opt-in prompts (installs core requirements only).
.PARAMETER DryRun
    Simulate every check and step without modifying .venv, packages, or models.
#>
param(
    [switch]$SkipModelPull,
    [switch]$NonInteractive,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$RequiredModels = @(
    "llama3.2:3b",
    "nomic-embed-text:v1.5",
    "qwen2.5-coder:7b",
    "deepseek-r1:8b",
    "gemma4:e4b",
    "qwen3.5:9b"
)

function Write-Step([string]$Msg) {
    Write-Host "`n==> $Msg" -ForegroundColor Cyan
}

function Ask-OptIn([string]$PromptText) {
    if ($NonInteractive) {
        Write-Host "    [skip -NonInteractive] $PromptText" -ForegroundColor DarkGray
        return $false
    }
    $ans = Read-Host "    $PromptText [y/N]"
    return ($ans -match "^(?i)y(?:es)?$")
}

# 1. Check Python version (3.13 preferred, 3.11+ minimum)
Write-Step "1/6 Checking Python runtime..."
$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    Write-Host "ERROR: Python is not installed or not on PATH. Install Python 3.13 from https://www.python.org/downloads/" -ForegroundColor Red
    exit 1
}
$PyVerRaw = (& python -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}')").Trim()
$PyMajor = [int]($PyVerRaw.Split('.')[0])
$PyMinor = [int]($PyVerRaw.Split('.')[1])
if ($PyMajor -lt 3 -or ($PyMajor -eq 3 -and $PyMinor -lt 11)) {
    Write-Host "ERROR: Found Python $PyVerRaw. Project KAKU requires Python 3.11+ (3.13 recommended)." -ForegroundColor Red
    exit 1
}
if ($PyMinor -ne 13) {
    Write-Host "    WARN: Found Python $PyVerRaw (3.13 recommended for verified wheel parity)." -ForegroundColor Yellow
} else {
    Write-Host "    OK: Python $PyVerRaw" -ForegroundColor Green
}

# 2. Check Ollama installation & service
Write-Step "2/6 Checking Ollama..."
$OllamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $OllamaCmd) {
    Write-Host "WARN: 'ollama' CLI not found on PATH. Install Ollama from https://ollama.com/download" -ForegroundColor Yellow
    $InstalledModels = @()
} else {
    try {
        $ListOut = (& ollama list 2>&1) | Out-String
        if ($LASTEXITCODE -ne 0) {
            Write-Host "WARN: Ollama CLI found, but service is not reachable. Start Ollama and re-run." -ForegroundColor Yellow
            $InstalledModels = @()
        } else {
            $InstalledModels = ($ListOut -split "`r?`n" | Select-Object -Skip 1 | ForEach-Object {
                ($_ -split "\s+")[0].Trim()
            } | Where-Object { $_ -ne "" })
            Write-Host "    OK: Ollama reachable ($($InstalledModels.Count) model(s) installed)" -ForegroundColor Green
        }
    } catch {
        Write-Host "WARN: Could not query Ollama models: $_" -ForegroundColor Yellow
        $InstalledModels = @()
    }
}

# 3. Pull missing required Ollama models
Write-Step "3/6 Checking required Ollama models (6)..."
if ($SkipModelPull) {
    Write-Host "    [skip -SkipModelPull]" -ForegroundColor DarkGray
} elseif (-not $OllamaCmd) {
    Write-Host "    [skip - ollama CLI missing]" -ForegroundColor DarkGray
} else {
    foreach ($mdl in $RequiredModels) {
        if ($InstalledModels -contains $mdl) {
            Write-Host "    OK: $mdl already present" -ForegroundColor Green
        } elseif ($DryRun) {
            Write-Host "    [dry-run] Would run: ollama pull $mdl" -ForegroundColor Yellow
        } else {
            Write-Host "    Pulling $mdl..." -ForegroundColor Cyan
            & ollama pull $mdl
            if ($LASTEXITCODE -ne 0) {
                Write-Host "    WARN: Failed to pull $mdl (continuing)." -ForegroundColor Yellow
            }
        }
    }
}

# 4. Create .venv & install core requirements.txt
Write-Step "4/6 Setting up virtual environment (.venv) & core dependencies..."
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
if ($DryRun) {
    Write-Host "    [dry-run] Would ensure venv at $VenvDir and install requirements.txt" -ForegroundColor Yellow
} else {
    if (-not (Test-Path $VenvPy)) {
        & python -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { exit 1 }
    }
    & $VenvPy -m pip install --upgrade pip --quiet
    & $VenvPy -m pip install -r (Join-Path $RepoRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: Installing requirements.txt failed." -ForegroundColor Red
        exit 1
    }
    Write-Host "    OK: Core requirements installed." -ForegroundColor Green
}

# 5. Explicit opt-in optional packages (never forced)
Write-Step "5/6 Optional enhancements (all have graceful fallbacks if skipped)..."
if ($DryRun) {
    Write-Host "    [dry-run] Would prompt opt-in for: pypdf, openwakeword, playwright" -ForegroundColor Yellow
} else {
    if (Ask-OptIn "Install optional 'pypdf' for local PDF study-note/paper extraction?") {
        & $VenvPy -m pip install pypdf
    }
    if (Ask-OptIn "Install optional 'openwakeword' (+ ONNX runtime deps & hey_jarvis model)?") {
        & $VenvPy -m pip install openwakeword --no-deps
        & $VenvPy -m pip install "scikit-learn<2,>=1" "tqdm<5,>=4" "requests<3,>=2"
        & $VenvPy -c "import openwakeword.utils as u; u.download_models(model_names=['hey_jarvis'])"
    }
    if (Ask-OptIn "Install optional 'playwright' + Chromium for headless E2E UI tests?") {
        & $VenvPy -m pip install playwright
        & $VenvPy -m playwright install chromium
    }
}

# 6. Final diagnostics
Write-Step "6/6 Running KAKU doctor diagnostics..."
if ($DryRun) {
    Write-Host "    [dry-run] Would run: $VenvPy main.py --mode doctor" -ForegroundColor Yellow
    Write-Host "`nSetup dry-run complete." -ForegroundColor Green
} else {
    & $VenvPy (Join-Path $RepoRoot "main.py") --mode doctor
    if ($LASTEXITCODE -ne 0) {
        Write-Host "`nDoctor reported issues above." -ForegroundColor Yellow
        exit $LASTEXITCODE
    }
    Write-Host "`nSetup complete! Launch KAKU with: .\.venv\Scripts\python.exe main.py --mode server" -ForegroundColor Green
}
