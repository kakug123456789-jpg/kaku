"""
KAKU — 4-Mode Prompt Builders, Deep-Reasoning Classifier & Text Hygiene Utilities
Stateless, testable helpers governing persona prompts, capability boundaries,
token budgets, reply sanitization, and speech-ready prose normalization.
"""

from __future__ import annotations

import re
from typing import Tuple

from brain.modes.mode_manager import ModeSpec

ACTION_TAG_RE = re.compile(r"\[ACTION:\s*([a-zA-Z_]+)(?:\s*\|\s*([^\]]+))?\]")
SENTENCE_SPLIT_RE = re.compile(r"(?<!\d)(?<=[.!?])\s+|\n+")
INLINE_SPLIT_RE = re.compile(r"(?<!\d)([.!?]\s+|\n)")

_NON_LATIN_ARTIFACT_RE = re.compile(r"[\u4e00-\u9fff\U00010000-\U0010ffff\u2600-\u27bf]")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_URL_RE = re.compile(r"https?://\S+")
_CODE_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_MARKDOWN_NOISE_RE = re.compile(r"[*_`#>\[\]]+")
_WHITESPACE_RE = re.compile(r"\s+")

_DEEP_REASONING_RE = re.compile(
    r"\b(prove|proof|derive|derivation|theorem|lemma|derivative|integral|calculus|"
    r"recurrence|master theorem|induction|asymptotic|race condition|deadlock|"
    r"think deeply|deep reasoning|step[- ]by[- ]step proof|deepseek|trade[- ]?offs?)\b",
    re.IGNORECASE,
)

_ERROR_MARKERS = (
    "unable to reach",
    "taking longer than expected",
    "internal error",
)


def is_deep_reasoning_query(text: str) -> bool:
    """Detects prompts in Mode 3 (Scholar) that benefit from DeepSeek-R1 chain-of-thought."""
    return bool(_DEEP_REASONING_RE.search(text or ""))


def sanitize_reply(text: str) -> str:
    """Removes stray non-Latin/CJK/emoji artifacts while preserving clean readable text."""
    if not text:
        return ""
    cleaned = _NON_LATIN_ARTIFACT_RE.sub("", text)
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def to_speech_text(text: str) -> str:
    """Prepares natural spoken English prose for Piper TTS (strips URLs, code blocks, markdown)."""
    if not text:
        return ""
    spoken = _URL_RE.sub("", text)
    spoken = _CODE_BLOCK_RE.sub(" code snippet shown on dashboard ", spoken)
    spoken = _MARKDOWN_NOISE_RE.sub(" ", spoken)
    return _WHITESPACE_RE.sub(" ", spoken).strip()


def is_error_reply(text: str) -> bool:
    """Identifies transient LLM failure replies that should not pollute conversation history."""
    low = (text or "").lower()
    return any(marker in low for marker in _ERROR_MARKERS)


def effective_max_tokens(mode_id: int, base_max_tokens: int, deep_reasoning: bool = False) -> int:
    """Computes token budget tailored to the active mode (M1–M4)."""
    base = int(base_max_tokens)
    if deep_reasoning:
        return 1400
    if mode_id == 3:
        return max(base, 440)
    if mode_id == 4:
        return max(base, 640)
    return base


def extract_action_tag(text: str) -> Tuple[str, str] | None:
    """Extracts the first `[ACTION: verb | args]` directive, if present."""
    match = ACTION_TAG_RE.search(text or "")
    if not match:
        return None
    verb = match.group(1).lower().strip()
    arg = (match.group(2) or "").strip()
    return verb, arg


def build_multimodal_system_prompt(system_prompt: str, mode: ModeSpec) -> str:
    """Dedicated direct prompt for Mode 3 media analysis (prevents spurious action tags)."""
    return (
        f"{system_prompt}\n\n"
        f"You are operating in {mode.name} ({mode.badge}). "
        "The user's image or audio recording is ALREADY attached directly to their message. "
        "Inspect, describe, extract, or transcribe its exact contents directly in poised, concise English. "
        "NEVER emit [ACTION: ...] tags or ask for a file path."
    )


RESPONSE_STYLE_DIRECTIVES = {
    "balanced": (
        "- STYLE (Balanced): Lead with the direct answer first, then crisp supporting detail. "
        "Be candid about uncertainty instead of guessing, use clean structure (bullets/tables when comparing), "
        "and connect theory cleanly to practical examples."
    ),
    "concise": (
        "- STYLE (Concise): Give the sharpest direct answer in 1-4 tight bullets or sentences. "
        "Skip preamble, filler, and repetition unless specifically asked to expand."
    ),
    "tutor": (
        "- STYLE (Socratic Tutor): Build intuition first with a clear analogy, break mechanisms step by step, "
        "highlight common misconceptions, and finish with one quick active-recall check question."
    ),
    "engineer": (
        "- STYLE (Senior Engineer): Think critically about edge cases, complexity, and architectural trade-offs. "
        "Deliver clean, idiomatic, production-ready code with concise rationale and verification steps."
    ),
    "exam_prep": (
        "- STYLE (Exam Prep): Prioritize definitions, key formulas/complexity bounds, worked step-by-step derivations, "
        "likely exam traps, and rapid-fire revision bullets."
    ),
}


def build_mode_system_prompt(
    system_prompt: str,
    mode: ModeSpec,
    extra_context: str = "",
    response_style: str = "balanced",
) -> str:
    """Constructs dignified, mode-aware directives with flagship clarity, rigor, and synthesis."""
    web_rule = (
        "- LIVE ACADEMIC RESEARCH: Read-only web & Wikipedia synthesis is active for your studies (never upload local files)."
        if mode.allow_internet
        else "- NEVER open external websites or search the browser without asking explicit user permission first."
    )
    style_key = (response_style or "balanced").strip().lower()
    if style_key in RESPONSE_STYLE_DIRECTIVES and style_key != "balanced":
        convo_style = RESPONSE_STYLE_DIRECTIVES[style_key]
    elif mode.id in (3, 4):
        convo_style = (
            "- STYLE: Lead with the core insight first, then structured, rigorous reasoning—clear first-principles intuition, "
            "concrete examples/code, explicit trade-offs, and candid honesty wherever uncertain."
        )
    else:
        convo_style = (
            "- STYLE: Deliver poised, executive English in 1-3 direct sentences unless detail is requested. "
            "Answer the latest message directly without repetition or filler; state uncertainty plainly instead of guessing."
        )

    privacy = (
        "\n\n[Sovereign Governance & Interaction Protocol]\n"
        "- NEVER transmit or exfiltrate local files, credentials, or private workstation data externally.\n"
        f"{web_rule}\n"
        f"{convo_style}\n"
        "- FRONTIER TRAITS: Lead with the answer (clarity), reason honestly through edge cases (rigor), and synthesize sources cleanly.\n"
        "- Avoid emojis, slang, or boilerplate disclaimers. Never wrap casual conversation in action tags.\n"
        f"- Active Operational Mode: {mode.name} ({mode.badge}) | Primary Engine: {mode.primary_model} ({mode.model_role}).\n"
        f"- Scope: {mode.description}\n"
    )
    extra_block = f"\n\n{extra_context}\n" if extra_context else ""

    if mode.id == 1:
        return (
            system_prompt + privacy
            + "- SOVEREIGN LOCKDOWN: Zero access to microphone, speaker, camera, applications, files, internet, or PC tools. Reply concisely in text."
        )
    if mode.id == 2:
        return (
            system_prompt + privacy
            + "- VOICE & WORKSTATION ASSISTANT: Natural two-way voice conversation, app launching, volume/media control, and read-only local file inspection (file edits require Mode 4).\n"
            "Available action tags (emit ONE tag cleanly when executing a tool):\n"
            "  [ACTION: open | <app, folder, or file>]\n"
            "  [ACTION: close | <app>]\n"
            "  [ACTION: list_dir | <optional path>]\n"
            "  [ACTION: read_file | <path>]\n"
            "  [ACTION: find | <file query>]\n"
            "  [ACTION: volume | <0-100>]\n  [ACTION: media | <play_pause|next|prev>]\n"
            "  [ACTION: web | <query>] (always triggers permission prompt first)."
        ) + extra_block
    if mode.id == 3:
        return (
            system_prompt + privacy
            + "- SCHOLAR — STUDY, VISION & REASONING LAB: Synthesize authoritative study explanations grounded in [LIVE INTERNET STUDY SOURCES] and [NEURAL SEMANTIC RECALL], inspect uploaded diagrams/equations/audio clips, and derive rigorous first-principles proofs.\n"
            "- Structure lessons cleanly (Core Intuition -> Rigorous Mechanism / Formula / Code -> Practical Takeaway & Active-Recall Check). Inspect local notes via [ACTION: read_file | <path>] or [ACTION: find | <query>], or local media via [ACTION: inspect_media | <path> | <question>]."
        ) + extra_block
    # Mode 4: Builder — Code Studio & Safety-Gated Auto-Pilot
    return (
        system_prompt + privacy
        + "- BUILDER (CODE STUDIO & AUTO-PILOT): Write production code, scaffold CSE AI/ML projects, read/edit workspace files, run local tests/checks, and complete multi-step tasks autonomously.\n"
        + "- SAFETY EXCEPTION RULE: If any action is unacceptable, destructive (deleting files/folders, altering Windows system directories, shutting down PC), sends local data externally, installs packages, or overwrites existing files, STOP before executing it—ask explicit permission and state the exact reason why.\n"
        "Available action tags (emit ONE tag at a time; receive [TOOL RESULT] to proceed):\n"
        "  [ACTION: scaffold_project | <project_name> | <ml_pipeline|pytorch_dl|fastapi_ai|dsa_practice|python>]\n"
        "  [ACTION: write_file | <path> | <file content>]\n"
        "  [ACTION: edit_file | <path> | <exact old text> | <new text>]\n"
        "  [ACTION: read_file | <path>]\n"
        "  [ACTION: list_dir | <path>]\n"
        "  [ACTION: run_cmd | <local command>]\n"
        "  [ACTION: open | <app/file/folder>]\n"
        "  [ACTION: close | <app>]\n"
        "  [ACTION: web | <query>]\n"
        "Once finished, present a clear executive summary without any [ACTION:] tag."
    ) + extra_block
