"""
KAKU — Local Ollama Model Catalog & Capability Descriptions
Single source of truth describing each local model's strengths, abilities,
and how it helps the user across KAKU's 4 operational modes.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence

_CODE_SIGNAL_RE = re.compile(
    r"(```|\b(def|class|import|async def|function|const|let|var|select\s+.+\s+from|traceback)\b|=>|;\s*$)",
    re.IGNORECASE | re.MULTILINE,
)
_MATH_SYMBOL_RE = re.compile(
    r"([∀∃∑∫√∂λ≤≥⇒≈≠πθσμ∞]|\\(frac|sum|int|sqrt|lim|partial|nabla)|O\([^)]+\)|d/d[a-z]|\^[0-9{])"
)
_DEEP_REASONING_RE = re.compile(
    r"\b(prove|proof|derive|derivation|theorem|lemma|induction|big-o|complexity|eigenvalue|eigenvector|"
    r"gradient|backprop|bayesian|first principles|architect|architecture|trade-?offs?|deadlock|"
    r"race condition|multi-?step|step by step|formalize|optimize|refactor)\b",
    re.IGNORECASE,
)
_TRIVIAL_RE = re.compile(
    r"^(hi|hello|hey|yo|thanks|thank you|ok|okay|yes|no|sure|cool|nice|good (morning|afternoon|evening|night)|"
    r"bye|goodbye|how are you|what time|what's the time|what is the time|today'?s date|who are you)\b[!.? ]*$",
    re.IGNORECASE,
)


def classify_query_complexity(
    query_text: Optional[str],
    conversation_depth: int = 0,
) -> Dict[str, object]:
    """
    Lightweight heuristic classifier mapping a query + conversation depth to a routing tier.
    Gracefully falls back to 'normal' (recommended_model=None) for empty/missing/ambiguous inputs.
    """
    if not isinstance(query_text, str):
        return {
            "tier": "normal",
            "score": 0,
            "reasons": ["missing_query"],
            "recommended_model": None,
            "think": None,
        }
    text = query_text.strip()
    if not text:
        return {
            "tier": "normal",
            "score": 0,
            "reasons": ["empty_query"],
            "recommended_model": None,
            "think": None,
        }

    score = 0
    reasons: List[str] = []
    words = text.split()
    n_words = len(words)
    n_chars = len(text)
    depth = max(0, int(conversation_depth)) if isinstance(conversation_depth, (int, float)) else 0

    has_code = bool(_CODE_SIGNAL_RE.search(text))
    has_math = bool(_MATH_SYMBOL_RE.search(text))
    deep_hits = len(_DEEP_REASONING_RE.findall(text))
    is_trivial_greeting = bool(_TRIVIAL_RE.match(text))

    if is_trivial_greeting:
        score -= 3
        reasons.append("greeting_or_ack")
    elif n_chars <= 48 and n_words <= 8 and not has_code and not has_math and deep_hits == 0:
        score -= 1
        reasons.append("short_simple")

    if n_chars >= 450 or n_words >= 80:
        score += 3
        reasons.append("long_prompt")
    elif n_chars >= 220 or n_words >= 40:
        score += 2
        reasons.append("multi_sentence")

    if has_code:
        score += 2
        reasons.append("code_block")
    if has_math:
        score += 3
        reasons.append("math_symbols")
    if deep_hits >= 2:
        score += 3
        reasons.append("multiple_reasoning_cues")
    elif deep_hits == 1:
        score += 2
        reasons.append("reasoning_cue")

    if depth >= 20:
        score += 2
        reasons.append("deep_thread")
    elif depth >= 10:
        score += 1
        reasons.append("extended_thread")

    if score <= -1:
        return {
            "tier": "trivial",
            "score": score,
            "reasons": reasons or ["trivial"],
            "recommended_model": "llama3.2:3b",
            "think": False,
        }
    if score >= 3:
        if has_math or deep_hits > 0:
            rec = "deepseek-r1:8b"
        elif has_code:
            rec = "qwen2.5-coder:7b"
        else:
            rec = "qwen3.5:9b"
        return {
            "tier": "hard",
            "score": score,
            "reasons": reasons,
            "recommended_model": rec,
            "think": rec in ("deepseek-r1:8b", "qwen3.5:9b"),
        }
    return {
        "tier": "normal",
        "score": score,
        "reasons": reasons or ["ambiguous_default"],
        "recommended_model": None,
        "think": None,
    }

MODEL_CATALOG: Dict[str, Dict[str, object]] = {
    "llama3.2:3b": {
        "label": "Llama 3.2 · 3B",
        "size_hint": "2.0 GB",
        "tags": ["Fast", "Voice", "Lightweight"],
        "role": "Instant Everyday & Voice Core",
        "abilities": "Ultra-fast text generation and low-latency voice conversation with minimal GPU memory footprint.",
        "how_it_helps": "Ideal for snappy everyday chats, quick summaries, app/system voice commands, and keeping your GPU cool.",
        "supports_vision": False,
        "supports_thinking": False,
        "is_embed": False,
    },
    "gemma4:e4b": {
        "label": "Gemma 4 · E4B",
        "size_hint": "6.6 GB",
        "tags": ["Study", "Vision", "Audio"],
        "role": "Multimodal Study & Research Lab",
        "abilities": "Understands text, images, diagrams, and audio clips directly, with strong grounded synthesis.",
        "how_it_helps": "Ideal for studying concepts with web/note sources, reading screenshots or charts, and analyzing lecture audio.",
        "supports_vision": True,
        "supports_thinking": True,
        "is_embed": False,
    },
    "deepseek-r1:8b": {
        "label": "DeepSeek-R1 · 8B",
        "size_hint": "5.2 GB",
        "tags": ["Reasoning", "Math", "Proofs"],
        "role": "Deep Chain-of-Thought Specialist",
        "abilities": "Deliberate step-by-step reasoning that surfaces a collapsible Reasoning Trace before answering.",
        "how_it_helps": "Ideal for mathematical proofs, derivations, algorithm complexity, tough debugging, and architectural trade-offs.",
        "supports_vision": False,
        "supports_thinking": True,
        "is_embed": False,
    },
    "qwen2.5-coder:7b": {
        "label": "Qwen 2.5 Coder · 7B",
        "size_hint": "4.7 GB",
        "tags": ["Coding", "Debugging", "Builder"],
        "role": "Software Engineering Specialist",
        "abilities": "High-accuracy code generation, refactoring, debugging, and multi-file scaffolding across major languages.",
        "how_it_helps": "Ideal for building projects, editing workspace files, writing unit tests, and creating live HTML/SVG Canvas previews.",
        "supports_vision": False,
        "supports_thinking": False,
        "is_embed": False,
    },
    "qwen3.5:9b": {
        "label": "Qwen 3.5 · 9B",
        "size_hint": "6.6 GB",
        "tags": ["Generalist", "Depth", "Writing"],
        "role": "High-Capacity Generalist",
        "abilities": "Largest local model with strong instruction following, nuanced writing, and broad subject knowledge.",
        "how_it_helps": "Ideal for detailed long-form explanations, structured planning, essays, or an all-round upgrade for any mode.",
        "supports_vision": False,
        "supports_thinking": True,
        "is_embed": False,
    },
    "nomic-embed-text:v1.5": {
        "label": "Nomic Embed · v1.5",
        "size_hint": "274 MB",
        "tags": ["Memory", "RAG", "Background"],
        "role": "Semantic Vector Memory Engine",
        "abilities": "Generates 768-dimensional embeddings locally to match meaning across past chats and indexed notes.",
        "how_it_helps": "Runs automatically in the background so Scholar and Builder recall relevant notes—not selected as a chat model.",
        "supports_vision": False,
        "supports_thinking": False,
        "is_embed": True,
    },
}


def describe_model(model_name: str) -> Dict[str, object]:
    """Returns rich metadata for *model_name*, with clean fallback info for custom Ollama pulls."""
    clean = (model_name or "").strip()
    low = clean.lower()
    if clean in MODEL_CATALOG:
        return {"name": clean, **MODEL_CATALOG[clean]}
    for key, info in MODEL_CATALOG.items():
        if key.split(":", 1)[0] in low:
            return {"name": clean, **info}
    is_embed = "embed" in low
    is_coder = "coder" in low or "code" in low
    is_reason = "r1" in low or "reason" in low or "think" in low
    tags = ["Background", "RAG"] if is_embed else (
        ["Coding"] if is_coder else (["Reasoning"] if is_reason else ["Local LLM"])
    )
    return {
        "name": clean,
        "label": clean,
        "size_hint": "Local",
        "tags": tags,
        "role": "Custom Installed Ollama Model",
        "abilities": "Locally installed Ollama language model available for inference in any KAKU mode.",
        "how_it_helps": "Select this model if you pulled it for a custom workflow, language, or speed/quality balance.",
        "supports_vision": any(k in low for k in ("vision", "llava", "gemma4", "vl")),
        "supports_thinking": is_reason or "qwen3" in low,
        "is_embed": is_embed,
    }


def build_models_payload(
    installed_models: Sequence[str],
    *,
    default_only_fallback: bool = True,
) -> Dict[str, List[Dict[str, object]]]:
    """Groups installed (or catalog fallback) models into selectable chat models and background engines."""
    names: List[str] = list(installed_models)
    if not names and default_only_fallback:
        names = list(MODEL_CATALOG.keys())

    # Deduplicate preserving order
    seen = set()
    chat_models: List[Dict[str, object]] = []
    background_models: List[Dict[str, object]] = []
    for name in names:
        if not name or name in seen:
            continue
        seen.add(name)
        meta = describe_model(name)
        if meta.get("is_embed"):
            background_models.append(meta)
        else:
            chat_models.append(meta)

    return {"chat_models": chat_models, "background_models": background_models}
