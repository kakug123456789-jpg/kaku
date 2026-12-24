"""
KAKU Bridge — Interruptible Audio Pipeline & Echo-Safe STOP STOP Barge-In Engine
Single-flight speech turn orchestration with pre-roll VAD, sliding-window overlap,
and instant epoch-guarded TTS cancellation.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from collections import deque
from typing import Any, Awaitable, Callable, Dict, List, Optional

import numpy as np

from brain.stt.whisper_engine import FasterWhisperEngine
from bridge.state import BridgeMetrics, ConnectionManager

logger = logging.getLogger("KakuBridge")

MAX_BUFFER_SIZE = 5 * 1024 * 1024   # 5 MB safety cap
MAX_SPEECH_DURATION_S = 30.0
BASE_SPEECH_THRESHOLD = 95.0        # Default fallback calibrated for Intel SST laptop mics
MIN_ADAPTIVE_THRESHOLD = 45.0       # Quiet studio/headset floor (can tune lower than 95.0)
MAX_ADAPTIVE_THRESHOLD = 1800.0
MAX_SILENCE_BYTES = 22400           # ~700ms pause prevents cutting off after 'Hey Kaku...'
MIN_SPEECH_BYTES = 8000             # ~250ms minimum valid speech


class AdaptiveVADThreshold:
    """
    Rolling ambient-noise calibrator using an initial N-frame calibration window
    followed by an exponential moving average (EMA). Overridable via env or runtime API.
    """

    def __init__(
        self,
        *,
        base_threshold: float = BASE_SPEECH_THRESHOLD,
        min_threshold: float = MIN_ADAPTIVE_THRESHOLD,
        max_threshold: float = MAX_ADAPTIVE_THRESHOLD,
        calibration_frames: int = 30,
        ema_alpha: float = 0.04,
        snr_multiplier: float = 3.2,
        headroom: float = 25.0,
    ):
        self.base_threshold = float(base_threshold)
        self.min_threshold = float(min_threshold)
        self.max_threshold = float(max_threshold)
        self.calibration_frames = max(1, int(calibration_frames))
        self.ema_alpha = min(0.5, max(0.005, float(ema_alpha)))
        self.snr_multiplier = max(1.5, float(snr_multiplier))
        self.headroom = max(0.0, float(headroom))

        self._calib_samples: List[float] = []
        self.ambient_ema: Optional[float] = None
        self.calibrated: bool = False
        self.last_rms: float = 0.0
        self.manual_override: Optional[float] = self._read_env_override()

    @staticmethod
    def _read_env_override() -> Optional[float]:
        raw = (os.environ.get("KAKU_VAD_THRESHOLD_OVERRIDE") or "").strip()
        if not raw:
            return None
        try:
            val = float(raw)
            return val if math.isfinite(val) and val > 0 else None
        except ValueError:
            return None

    @staticmethod
    def is_auto_enabled() -> bool:
        raw = (os.environ.get("KAKU_VAD_AUTO_CALIBRATE") or "1").strip().lower()
        return raw not in ("0", "false", "off", "no")

    def set_override(self, value: Optional[float]) -> Optional[float]:
        if value is None:
            self.manual_override = None
            return None
        val = float(value)
        if not math.isfinite(val) or val <= 0:
            self.manual_override = None
            return None
        self.manual_override = max(self.min_threshold, min(self.max_threshold, val))
        return self.manual_override

    def observe_ambient(self, rms: float) -> None:
        """Records a non-speech RMS sample to calibrate and track the ambient noise floor."""
        if not isinstance(rms, (int, float)) or not math.isfinite(rms) or rms < 0:
            return
        self.last_rms = float(rms)
        if not self.calibrated:
            if rms < self.max_threshold * 0.5:
                self._calib_samples.append(float(rms))
            if len(self._calib_samples) >= self.calibration_frames:
                ordered = sorted(self._calib_samples)
                # Use 60th percentile to stay resilient against occasional brief clicks
                idx = min(len(ordered) - 1, int(len(ordered) * 0.6))
                self.ambient_ema = ordered[idx]
                self.calibrated = True
                self._calib_samples.clear()
            return
        if self.ambient_ema is None:
            self.ambient_ema = float(rms)
        else:
            # Clamp single spike influence so sudden coughs/clicks don't blow up noise floor
            capped = min(float(rms), max(self.ambient_ema * 2.5, self.base_threshold))
            self.ambient_ema = (1.0 - self.ema_alpha) * self.ambient_ema + self.ema_alpha * capped

    def current_threshold(self) -> float:
        if self.manual_override is not None:
            return self.manual_override
        if not self.is_auto_enabled():
            return self.base_threshold
        if self.ambient_ema is None:
            # Use partial calibration average if available; otherwise static fallback
            if self._calib_samples:
                avg = sum(self._calib_samples) / len(self._calib_samples)
                return min(self.max_threshold, max(self.min_threshold, avg * self.snr_multiplier + self.headroom))
            return self.base_threshold
        raw = self.ambient_ema * self.snr_multiplier + self.headroom
        return min(self.max_threshold, max(self.min_threshold, raw))

    def snapshot(self) -> Dict[str, Any]:
        mode = (
            "override"
            if self.manual_override is not None
            else ("disabled" if not self.is_auto_enabled() else ("adaptive" if self.calibrated else "calibrating"))
        )
        return {
            "mode": mode,
            "threshold": round(self.current_threshold(), 1),
            "base_threshold": round(self.base_threshold, 1),
            "ambient_rms": round(self.ambient_ema, 1) if self.ambient_ema is not None else None,
            "calibrated": self.calibrated,
            "calibration_progress": f"{len(self._calib_samples)}/{self.calibration_frames}" if not self.calibrated else "done",
            "override": round(self.manual_override, 1) if self.manual_override is not None else None,
        }


class AudioPipeline:
    """Manages continuous PCM framing, VAD, speech turns, and instant STOP STOP interruption."""

    def __init__(
        self,
        manager: ConnectionManager,
        metrics: BridgeMetrics,
        get_agent: Callable[[], Optional[Any]],
        on_mode_changed: Callable[[], Awaitable[None]],
    ):
        self.manager = manager
        self.metrics = metrics
        self._get_agent = get_agent
        self._on_mode_changed = on_mode_changed

        self.turn_in_progress: bool = False
        self.turn_started_at: Optional[float] = None
        self.watchdog_recoveries: int = 0
        self.ignore_audio_until: float = 0.0
        self.speech_epoch: int = 0
        self._active_turn_task: Optional[asyncio.Task] = None
        self._barge_probe_in_flight: bool = False
        self._post_interrupt_grace_until: float = 0.0
        self.vad = AdaptiveVADThreshold()

    def get_vad_status(self) -> Dict[str, Any]:
        return self.vad.snapshot()

    def current_turn_age_s(self) -> float:
        if not self.turn_in_progress or not self.turn_started_at:
            return 0.0
        return max(0.0, time.time() - self.turn_started_at)

    async def run_watchdog(self, interval_s: float = 15.0, max_turn_s: float = 110.0) -> None:
        """Autonomic watchdog ensuring a stalled speech turn can never lock KAKU's ears permanently."""
        while True:
            try:
                await asyncio.sleep(interval_s)
                if self.turn_in_progress and self.current_turn_age_s() > max_turn_s:
                    age = self.current_turn_age_s()
                    self.watchdog_recoveries += 1
                    logger.warning("Watchdog detected stalled speech turn (%.0fs); self-healing.", age)
                    await self.interrupt_speaking("watchdog_recovery")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Watchdog loop notice: %s", exc)

    def extend_ignore_window(self, duration_s: float, tail_pad_s: float = 0.25) -> None:
        self.ignore_audio_until = max(self.ignore_audio_until, time.time()) + duration_s + tail_pad_s

    async def interrupt_speaking(self, reason: str = "stop_stop") -> bool:
        """Immediately aborts active TTS playback and any running speech generation turn."""
        self.speech_epoch += 1
        self.ignore_audio_until = 0.0
        self.turn_in_progress = False
        self.turn_started_at = None
        self._post_interrupt_grace_until = time.time() + 0.14

        task = self._active_turn_task
        self._active_turn_task = None
        cur_task = asyncio.current_task()
        if task and not task.done() and task is not cur_task:
            task.cancel()

        self.manager.drain_audio_queue()
        await self.manager.send_audio_control({"type": "stop_speaking", "reason": reason})
        await self.manager.broadcast_event({"event": "speech_interrupted", "reason": reason})
        logger.info("Instant barge-in triggered (%s). Speakers stopped & listening resumed.", reason)
        return True

    async def _probe_barge_in_stop(self, pcm_bytes: bytes) -> None:
        """Fast Whisper check during TTS playback listening specifically for 'STOP STOP'."""
        agent = self._get_agent()
        if self._barge_probe_in_flight or not agent or not agent.mode_manager.can_use_mic():
            return
        self._barge_probe_in_flight = True
        try:
            txt, _ = await asyncio.to_thread(
                agent.stt.transcribe_with_meta,
                pcm_bytes,
                16000,
                "Stop stop. Stop talking.",
                True,
            )
            matched, trailing = FasterWhisperEngine.is_stop_stop(txt)
            if matched:
                await self.manager.broadcast_event({"event": "transcription", "text": txt})
                await self.interrupt_speaking(reason="stop_stop")
                if trailing and len(trailing.strip()) >= 3:
                    await asyncio.sleep(0.16)
                    self.launch_speech_turn(b"", initial_text=trailing.strip())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("Barge-in probe error: %s", exc)
        finally:
            self._barge_probe_in_flight = False

    def launch_speech_turn(self, audio_bytes: bytes, initial_text: Optional[str] = None) -> None:
        self._active_turn_task = asyncio.create_task(
            self.handle_speech_turn(audio_bytes, initial_text=initial_text)
        )

    async def handle_speech_turn(self, audio_bytes: bytes, initial_text: Optional[str] = None) -> None:
        """Processes a speech turn with streaming LLM -> interruptible sentence TTS pipelining."""
        agent = self._get_agent()
        if not agent or self.turn_in_progress:
            return
        self.turn_in_progress = True
        self.turn_started_at = time.time()
        my_epoch = self.speech_epoch
        turn_start = time.time()
        try:
            if not agent.mode_manager.can_use_mic() and initial_text is None:
                return

            if initial_text is not None:
                user_text = initial_text.strip()
            else:
                user_text = await asyncio.to_thread(agent.transcribe_safe, audio_bytes)
                if not user_text.strip():
                    logger.info("Audio segment analyzed; no distinct speech transcribed.")
                    return
                stt_ms = (time.time() - turn_start) * 1000.0
                logger.info("Transcribed (%.0fms): '%s'", stt_ms, user_text)
                await self.manager.broadcast_event({"event": "transcription", "text": user_text})

            if my_epoch != self.speech_epoch:
                return

            matched_stop, trailing = FasterWhisperEngine.is_stop_stop(user_text)
            if matched_stop:
                await self.interrupt_speaking(reason="stop_stop")
                if not trailing or len(trailing.strip()) < 3:
                    return
                user_text = trailing.strip()
                my_epoch = self.speech_epoch
                self.turn_in_progress = True

            prev_mode = agent.mode_manager.active_mode_id
            reply_text = ""
            options = []
            sources = []
            thinking = ""
            active_model = ""
            first_audio_sent = False
            can_speak = agent.mode_manager.can_use_speaker()
            tts_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

            async def _tts_worker() -> None:
                nonlocal first_audio_sent
                while True:
                    chunk_txt = await tts_queue.get()
                    if chunk_txt is None:
                        return
                    if my_epoch != self.speech_epoch:
                        return
                    tts_pcm = await asyncio.to_thread(agent.synthesize_safe, chunk_txt)
                    if my_epoch != self.speech_epoch:
                        return
                    if tts_pcm:
                        self.extend_ignore_window(len(tts_pcm) / 32000.0)
                        if not first_audio_sent:
                            first_audio_sent = True
                            logger.info(
                                "First TTS audio streamed in %.0f ms (%d bytes).",
                                (time.time() - turn_start) * 1000.0,
                                len(tts_pcm),
                            )
                        await self.manager.send_audio_to_clients(tts_pcm)

            tts_task = asyncio.create_task(_tts_worker()) if can_speak else None
            try:
                async for item in agent.stream_user_input(user_text):
                    if my_epoch != self.speech_epoch:
                        logger.info("Speech turn aborted mid-stream due to interruption.")
                        return
                    if item.get("type") == "chunk":
                        chunk_txt = item.get("text", "").strip()
                        if chunk_txt and can_speak:
                            # Enqueue immediately so LLM keeps streaming while Piper synthesizes
                            await tts_queue.put(chunk_txt)
                    elif item.get("type") == "done":
                        reply_text = item.get("text", "")
                        options = list(item.get("options") or [])
                        sources = list(item.get("sources") or [])
                        thinking = str(item.get("thinking") or "")
                        active_model = str(item.get("model") or "")
                if tts_task is not None:
                    await tts_queue.put(None)
                    await tts_task
            except BaseException:
                if tts_task is not None and not tts_task.done():
                    tts_task.cancel()
                    try:
                        await tts_task
                    except BaseException:
                        pass
                raise

            if my_epoch != self.speech_epoch:
                return

            if agent.mode_manager.active_mode_id != prev_mode:
                await self._on_mode_changed()

            await self.manager.broadcast_event({
                "event": "response",
                "text": reply_text,
                "options": options,
                "sources": sources,
                "thinking": thinking,
                "model": active_model,
                "source": "voice",
            })

            elapsed_ms = (time.time() - turn_start) * 1000.0
            self.metrics.record_turn(elapsed_ms)
            logger.info("Speech turn completed in %.0f ms", elapsed_ms)
        except asyncio.CancelledError:
            logger.info("Speech turn task cancelled immediately.")
        except Exception as exc:
            logger.error("Error processing speech turn: %s", exc)
        finally:
            self.manager.drain_audio_queue()
            if my_epoch == self.speech_epoch:
                self.turn_in_progress = False
                self.turn_started_at = None
            if self._active_turn_task is asyncio.current_task():
                self._active_turn_task = None

    async def run_worker(self) -> None:
        """
        Continuous low-latency loop draining incoming 16kHz PCM chunks:
        - Maintains a 192ms pre-roll buffer so opening consonants aren't clipped.
        - While KAKU is speaking/thinking, monitors voice bursts for 'STOP STOP' barge-in.
        """
        logger.info("Audio pipeline worker initiated (pre-roll & STOP STOP barge-in enabled).")
        speech_buffer = bytearray()
        pre_roll: deque[bytes] = deque(maxlen=6)
        silence_bytes = 0
        is_speaking = False
        speech_start_time: Optional[float] = None

        barge_buffer = bytearray()
        barge_pre_roll: deque[bytes] = deque(maxlen=4)
        barge_silence = 0
        barge_speaking = False

        while True:
            try:
                chunk = await self.manager.audio_in_queue.get()
                if not chunk or len(chunk) < 2:
                    continue

                agent = self._get_agent()
                if agent and not agent.mode_manager.can_use_mic():
                    speech_buffer.clear()
                    pre_roll.clear()
                    barge_buffer.clear()
                    barge_pre_roll.clear()
                    silence_bytes = 0
                    barge_silence = 0
                    is_speaking = False
                    barge_speaking = False
                    speech_start_time = None
                    continue

                samples = np.frombuffer(chunk, dtype=np.int16)
                if len(samples) == 0:
                    continue
                s64 = samples.astype(np.int64, copy=False)
                rms = float(np.sqrt(np.dot(s64, s64) / s64.size))

                speech_threshold = self.vad.current_threshold()

                now = time.time()
                if self.turn_in_progress or now < self.ignore_audio_until:
                    speech_buffer.clear()
                    pre_roll.clear()
                    silence_bytes = 0
                    is_speaking = False
                    speech_start_time = None

                    if now < self._post_interrupt_grace_until:
                        barge_buffer.clear()
                        barge_pre_roll.clear()
                        barge_silence = 0
                        barge_speaking = False
                        continue

                    barge_threshold = min(1600.0, max(speech_threshold * 3.0, 520.0))
                    if rms > barge_threshold:
                        if not barge_speaking:
                            barge_speaking = True
                            for pr in barge_pre_roll:
                                barge_buffer.extend(pr)
                            barge_pre_roll.clear()
                        barge_buffer.extend(chunk)
                        barge_silence = 0
                    elif barge_speaking:
                        barge_buffer.extend(chunk)
                        barge_silence += len(chunk)
                    else:
                        barge_pre_roll.append(chunk)

                    if barge_speaking and len(barge_buffer) >= 12800 and (barge_silence >= 4480 or len(barge_buffer) >= 32000):
                        if not self._barge_probe_in_flight:
                            asyncio.create_task(self._probe_barge_in_stop(bytes(barge_buffer)))
                        if barge_silence >= 4480:
                            barge_buffer.clear()
                            barge_speaking = False
                        else:
                            # Keep ~640ms overlap so 'stop ... stop' across boundary is never split
                            tail = bytes(barge_buffer[-20480:])
                            barge_buffer.clear()
                            barge_buffer.extend(tail)
                        barge_silence = 0
                    elif barge_speaking and barge_silence >= 22400:
                        barge_buffer.clear()
                        barge_silence = 0
                        barge_speaking = False
                    continue

                if barge_speaking or barge_buffer:
                    barge_buffer.clear()
                    barge_pre_roll.clear()
                    barge_silence = 0
                    barge_speaking = False

                if now < self._post_interrupt_grace_until:
                    pre_roll.append(chunk)
                    continue

                if rms > speech_threshold:
                    if not is_speaking:
                        is_speaking = True
                        speech_start_time = now
                        for pr in pre_roll:
                            speech_buffer.extend(pr)
                        pre_roll.clear()
                        logger.info("Speech started (RMS=%.1f > threshold=%.1f)", rms, speech_threshold)
                        await self.manager.broadcast_event({"event": "speech_start", "rms": rms})
                    speech_buffer.extend(chunk)
                    silence_bytes = 0
                elif is_speaking:
                    speech_buffer.extend(chunk)
                    silence_bytes += len(chunk)
                else:
                    pre_roll.append(chunk)
                    self.vad.observe_ambient(rms)

                should_flush = False
                flush_reason = ""
                if is_speaking and len(speech_buffer) > MAX_BUFFER_SIZE:
                    should_flush, flush_reason = True, "buffer_cap"
                elif is_speaking and speech_start_time and (now - speech_start_time) > MAX_SPEECH_DURATION_S:
                    should_flush, flush_reason = True, "timeout"
                elif is_speaking and silence_bytes >= MAX_SILENCE_BYTES:
                    should_flush, flush_reason = True, ""

                if should_flush:
                    logger.info("Speech ended (%d bytes, %.2fs).", len(speech_buffer), len(speech_buffer) / 32000.0)
                    payload = {"event": "speech_end", "bytes": len(speech_buffer)}
                    if flush_reason:
                        payload["reason"] = flush_reason
                    await self.manager.broadcast_event(payload)
                    if len(speech_buffer) >= MIN_SPEECH_BYTES and agent:
                        self.launch_speech_turn(bytes(speech_buffer))
                    speech_buffer.clear()
                    silence_bytes = 0
                    is_speaking = False
                    speech_start_time = None

            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Audio pipeline worker error: %s. Resetting state.", exc)
                speech_buffer.clear()
                barge_buffer.clear()
                silence_bytes = 0
                barge_silence = 0
                is_speaking = False
                barge_speaking = False
                speech_start_time = None
                await asyncio.sleep(0.03)
