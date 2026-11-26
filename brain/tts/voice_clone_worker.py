#!/usr/bin/env python3
"""
KAKU — Zero-Shot Voice Cloning Worker (Chatterbox TTS)
Runs inside the isolated .venv_voice environment (PyTorch CUDA) and communicates
with the main Kaku Brain via newline-delimited JSON over stdin/stdout.
"""

import base64
import json
import os
import sys
import traceback
from math import gcd

import numpy as np

# Ensure stdout uses UTF-8 and isolate real IPC stdout from third-party print() calls
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

_IPC_OUT = sys.stdout
sys.stdout = sys.stderr

_TARGET_SR = 16000


def _resample_to_16khz(audio_float: np.ndarray, src_sr: int) -> bytes:
    """Converts float32 [-1, 1] mono audio at src_sr to 16kHz 16-bit PCM bytes."""
    if audio_float.size == 0:
        return b""
    audio_float = np.nan_to_num(audio_float.astype(np.float32), nan=0.0)
    peak = float(np.max(np.abs(audio_float)))
    if peak > 1.0:
        audio_float = audio_float / peak

    if src_sr != _TARGET_SR:
        try:
            from scipy.signal import resample_poly
            g = gcd(int(src_sr), _TARGET_SR)
            up = _TARGET_SR // g
            down = int(src_sr) // g
            audio_float = resample_poly(audio_float, up, down)
        except Exception:
            target_len = max(1, int(len(audio_float) * _TARGET_SR / src_sr))
            x_old = np.linspace(0, 1, len(audio_float), endpoint=False)
            x_new = np.linspace(0, 1, target_len, endpoint=False)
            audio_float = np.interp(x_new, x_old, audio_float)

    pcm_int16 = np.clip(audio_float * 32767.0, -32768, 32767).astype(np.int16)
    return pcm_int16.tobytes()


class WorkerEngine:
    def __init__(self):
        import torch
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model = None
        self.model_kind = None
        self._last_ref_path = None
        self._last_ref_mtime = None

    def load(self):
        if self.model is not None:
            return
        # Prefer ChatterboxTurboTTS for low latency; fall back to ChatterboxTTS if needed
        try:
            from chatterbox.tts_turbo import ChatterboxTurboTTS
            sys.stderr.write(f"[VoiceCloneWorker] Loading ChatterboxTurboTTS on {self.device}...\n")
            sys.stderr.flush()
            self.model = ChatterboxTurboTTS.from_pretrained(device=self.device)
            # Fix NumPy 2.x float64 promotion in norm_loudness & s3tokenizer._mel_filters
            _orig_norm = self.model.norm_loudness
            self.model.norm_loudness = lambda w, sr, *a, **kw: np.asarray(_orig_norm(w, sr, *a, **kw), dtype=np.float32)
            if hasattr(self.model, "s3gen") and hasattr(self.model.s3gen, "tokenizer"):
                tok = self.model.s3gen.tokenizer
                if hasattr(tok, "_mel_filters") and tok._mel_filters is not None:
                    tok._mel_filters = tok._mel_filters.float()
            self.model_kind = "chatterbox-turbo"
            sys.stderr.write(f"[VoiceCloneWorker] ChatterboxTurboTTS ready (sr={self.model.sr}).\n")
            sys.stderr.flush()
            return
        except Exception as turbo_err:
            sys.stderr.write(f"[VoiceCloneWorker] Turbo unavailable ({turbo_err}), trying ChatterboxTTS...\n")
            sys.stderr.flush()

        from chatterbox.tts import ChatterboxTTS
        self.model = ChatterboxTTS.from_pretrained(device=self.device)
        self.model_kind = "chatterbox"
        sys.stderr.write(f"[VoiceCloneWorker] ChatterboxTTS ready (sr={self.model.sr}).\n")
        sys.stderr.flush()

    def synthesize(self, text: str, ref_wav: str) -> bytes:
        self.load()
        if not os.path.isfile(ref_wav):
            raise FileNotFoundError(f"Reference voice sample not found: {ref_wav}")

        # Re-prepare voice conditionals only when reference file changes
        mtime = os.path.getmtime(ref_wav)
        if (self._last_ref_path != ref_wav or self._last_ref_mtime != mtime) and hasattr(self.model, "prepare_conditionals"):
            self.model.prepare_conditionals(ref_wav)
            self._last_ref_path = ref_wav
            self._last_ref_mtime = mtime
            wav = self.model.generate(text)
        else:
            try:
                wav = self.model.generate(text, audio_prompt_path=ref_wav)
            except TypeError:
                wav = self.model.generate(text)

        audio_np = wav.squeeze().detach().cpu().numpy()
        return _resample_to_16khz(audio_np, self.model.sr)


def main():
    engine = WorkerEngine()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            cmd = req.get("cmd")
            if cmd == "ping":
                engine.load()
                ref_wav = req.get("ref_wav")
                if ref_wav and os.path.isfile(ref_wav) and hasattr(engine.model, "prepare_conditionals"):
                    engine.model.prepare_conditionals(ref_wav)
                    engine._last_ref_path = ref_wav
                    engine._last_ref_mtime = os.path.getmtime(ref_wav)
                resp = {
                    "ok": True,
                    "device": engine.device,
                    "model": engine.model_kind,
                    "sr": getattr(engine.model, "sr", 24000),
                }
            elif cmd == "synthesize":
                pcm = engine.synthesize(req.get("text", ""), req.get("ref_wav", ""))
                resp = {
                    "ok": True,
                    "pcm_b64": base64.b64encode(pcm).decode("ascii"),
                }
            elif cmd == "quit":
                _IPC_OUT.write(json.dumps({"ok": True}) + "\n")
                _IPC_OUT.flush()
                break
            else:
                resp = {"ok": False, "error": f"Unknown command: {cmd}"}
        except Exception as e:
            resp = {"ok": False, "error": str(e), "trace": traceback.format_exc()}
        _IPC_OUT.write(json.dumps(resp) + "\n")
        _IPC_OUT.flush()


if __name__ == "__main__":
    main()

