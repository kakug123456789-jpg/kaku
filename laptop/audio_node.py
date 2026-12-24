#!/usr/bin/env python3
"""
KAKU — PC Interactive Audio Node
Streams 16kHz PCM audio from the PC microphone to the Kaku Bridge Server,
and plays Kaku's synthesized voice responses gaplessly via native Windows WASAPI:
- Pre-resamples incoming TTS chunks to hardware rate (e.g. 48kHz) immediately on receipt.
- Holds one smooth WASAPI OutputStream (latency=0.12s) continuously across consecutive
  sentences with zero reopen gaps/clicks, and auto-closes cleanly after 1.8s idle.
- Fresh per-utterance MME fallback (never DirectSound, which outputs silence on Intel SST).
- Instant (<30ms) STOP STOP abort via stream.abort() + epoch invalidation.
"""

import argparse
import asyncio
import inspect
import json
import logging
import socket
import sys
import threading
from math import gcd

import numpy as np
import sounddevice as sd
import websockets

if sys.stdout is None or sys.stderr is None:
    import os as _os
    _log_dir = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "temp")
    _os.makedirs(_log_dir, exist_ok=True)
    _log_f = open(_os.path.join(_log_dir, "kaku_audio.log"), "a", encoding="utf-8", errors="replace")
    if sys.stdout is None:
        sys.stdout = _log_f
    if sys.stderr is None:
        sys.stderr = _log_f

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [PCAudio] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("KakuPCAudio")

SAMPLE_RATE = 16000
CHANNELS = 1
BLOCK_SIZE = 512   # ~32ms chunks for low-latency real-time streaming
_LOCK_PORT = 18766
_IDLE_CLOSE_S = 1.8


def _resample_int16(audio_1d: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Resamples mono int16 PCM cleanly from src_rate to dst_rate."""
    if dst_rate == src_rate or audio_1d.size == 0:
        return audio_1d.astype(np.int16, copy=False)
    try:
        from scipy.signal import resample_poly
        g = gcd(int(src_rate), int(dst_rate))
        up = int(dst_rate) // g
        down = int(src_rate) // g
        out = resample_poly(audio_1d.astype(np.float32), up, down)
        return np.clip(out, -32768, 32767).astype(np.int16)
    except Exception:
        target_len = max(1, int(round(len(audio_1d) * dst_rate / src_rate)))
        x_old = np.linspace(0.0, 1.0, len(audio_1d), endpoint=False)
        x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
        out = np.interp(x_new, x_old, audio_1d.astype(np.float32))
        return np.clip(out, -32768, 32767).astype(np.int16)


class LaptopAudioNode:
    def __init__(self, host: str = "127.0.0.1", port: int = 8765):
        self.uri = f"ws://{host}:{port}/ws/audio"
        self.running = False
        self.playback_queue: asyncio.Queue = asyncio.Queue()
        self._playback_epoch: int = 0
        self._abort_playback_event = threading.Event()
        self._out_stream = None
        self._out_stream_cfg = None  # (api_name, dev, target_sr)
        self._stream_lock = threading.Lock()
        self.allow_mic: bool = True
        self.allow_speaker: bool = True

    def _close_out_stream(self) -> None:
        with self._stream_lock:
            stream = self._out_stream
            self._out_stream = None
            self._out_stream_cfg = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def abort_playback(self, reason: str = "stop_speaking"):
        """Stops PC speaker hardware stream immediately (<30ms) and drains queued TTS chunks."""
        self._playback_epoch += 1
        self._abort_playback_event.set()
        while not self.playback_queue.empty():
            try:
                self.playback_queue.get_nowait()
            except Exception:
                break
        with self._stream_lock:
            stream = self._out_stream
            if stream is not None:
                try:
                    stream.abort()
                except Exception:
                    pass
        self._close_out_stream()
        logger.info("🛑 Speaker playback aborted immediately (%s).", reason)

    @staticmethod
    def _output_candidates():
        """
        1. Windows WASAPI default output at native sample rate (zero MME error 6,
           zero DirectSound silence bug, crisp low-latency playback).
        2. Fresh MME default output at 16kHz (audible fallback).
        """
        candidates = []
        try:
            hostapis = sd.query_hostapis()
            for h in hostapis:
                if "wasapi" in h.get("name", "").lower():
                    dev_id = h.get("default_output_device", -1)
                    if dev_id is not None and dev_id >= 0:
                        info = sd.query_devices(dev_id)
                        sr = int(round(float(info.get("default_samplerate") or 48000)))
                        candidates.append(("WASAPI", dev_id, sr))
                    break
        except Exception:
            pass
        candidates.append(("MME", None, SAMPLE_RATE))
        return candidates

    def _ensure_out_stream(self):
        """Reuses active healthy OutputStream across sentences, or opens the best backend."""
        with self._stream_lock:
            if self._out_stream is not None and self._out_stream_cfg is not None:
                if getattr(self._out_stream, "active", False):
                    return self._out_stream, self._out_stream_cfg
        self._close_out_stream()

        last_err = None
        for api_name, dev, target_sr in self._output_candidates():
            try:
                stream = sd.OutputStream(
                    device=dev,
                    samplerate=target_sr,
                    channels=CHANNELS,
                    dtype="int16",
                    latency=0.12,
                )
                stream.start()
                cfg = (api_name, dev, target_sr)
                with self._stream_lock:
                    self._out_stream = stream
                    self._out_stream_cfg = cfg
                return stream, cfg
            except Exception as exc:
                last_err = exc
                logger.warning("⚠️ Output %s dev=%s failed (%s); trying fallback...", api_name, dev, exc)
        raise RuntimeError(f"All speaker backends failed: {last_err}")

    def _prepare_pcm(self, raw_bytes: bytes, target_sr: int) -> np.ndarray:
        """Converts raw 16kHz PCM bytes into contiguous hardware-rate int16 frames."""
        if len(raw_bytes) % 2 != 0:
            raw_bytes = raw_bytes[:-1]
        if not raw_bytes:
            return np.empty((0, CHANNELS), dtype=np.int16)
        mono_16k = np.frombuffer(raw_bytes, dtype=np.int16)
        return _resample_int16(mono_16k, SAMPLE_RATE, target_sr).reshape(-1, CHANNELS).copy()

    async def mic_streamer(self, ws, loop):
        """Captures and streams PC microphone PCM continuously, surviving mic unplugs cleanly."""
        while self.running:
            if not self.allow_mic:
                await asyncio.sleep(0.25)
                continue

            input_queue: asyncio.Queue = asyncio.Queue(maxsize=64)

            def _enqueue(frame: np.ndarray) -> None:
                if input_queue.full():
                    try:
                        input_queue.get_nowait()
                    except Exception:
                        pass
                try:
                    input_queue.put_nowait(frame)
                except Exception:
                    pass

            def input_callback(indata, frames, time_info, status):
                if status:
                    logger.debug("Mic status: %s", status)
                try:
                    loop.call_soon_threadsafe(_enqueue, indata.copy())
                except RuntimeError:
                    pass

            try:
                with sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype="int16",
                    blocksize=BLOCK_SIZE,
                    callback=input_callback,
                ):
                    logger.info("🎙️ PC microphone active (barge-in enabled). Say 'Hey Kaku...' anytime!")
                    while self.running and self.allow_mic:
                        try:
                            chunk = await asyncio.wait_for(input_queue.get(), timeout=0.3)
                        except asyncio.TimeoutError:
                            continue
                        if not self.allow_mic:
                            break
                        await ws.send(chunk.tobytes())
                    if not self.allow_mic:
                        logger.info("🔒 Mode 1 active — PC microphone hardware stream closed.")
            except sd.PortAudioError as exc:
                logger.warning("⚠️ Microphone temporarily unavailable (%s); retrying in 2s (speaker stays active).", exc)
                await asyncio.sleep(2.0)

    async def speaker_receiver(self, ws):
        """Receives TTS bytes (pre-resampling immediately) and control frames from Bridge Server."""
        logger.info("🔊 PC speaker receiver active.")
        primary_sr = self._output_candidates()[0][2]
        while self.running:
            try:
                message = await ws.recv()
                if isinstance(message, str):
                    try:
                        ctrl = json.loads(message)
                        ctype = ctrl.get("type")
                        if ctype == "mode_control":
                            self.allow_mic = bool(ctrl.get("allow_mic", True))
                            self.allow_speaker = bool(ctrl.get("allow_speaker", True))
                            if not self.allow_speaker:
                                self.abort_playback("mode_lock")
                            logger.info(
                                "🎛️ Audio node mode updated (mode=%s, mic=%s, speaker=%s)",
                                ctrl.get("mode_id"), self.allow_mic, self.allow_speaker,
                            )
                        elif ctype == "stop_speaking":
                            self.abort_playback(str(ctrl.get("reason") or "stop_stop"))
                    except Exception:
                        pass
                elif isinstance(message, bytes) and len(message) >= 2 and self.allow_speaker:
                    self._abort_playback_event.clear()
                    # Pre-resample right away so playback transitions between sentences are gapless
                    prepared = await asyncio.to_thread(self._prepare_pcm, message, primary_sr)
                    await self.playback_queue.put((self._playback_epoch, primary_sr, message, prepared))
            except (websockets.ConnectionClosed, OSError):
                logger.warning("⚠️ Connection closed by Kaku Bridge Server.")
                break

    def _write_samples(self, samples_sr: int, raw_16k: bytes, prepared: np.ndarray, item_epoch: int):
        """Writes audio smoothly in 40ms interruptible slices on a reused WASAPI stream."""
        dur_s = (len(raw_16k) / 2) / float(SAMPLE_RATE)
        for attempt in range(2):
            if self._abort_playback_event.is_set() or item_epoch != self._playback_epoch or not self.allow_speaker:
                return
            try:
                stream, (api_name, dev, target_sr) = self._ensure_out_stream()
                samples = prepared if target_sr == samples_sr else self._prepare_pcm(raw_16k, target_sr)
                if attempt == 0:
                    logger.info(
                        "🔊 Playing TTS (%.2fs via %s dev=%s @ %dHz)",
                        dur_s, api_name, dev, target_sr,
                    )
                slice_frames = max(512, int(target_sr * 0.04))  # 40ms slices balance smoothness & instant stop
                idx = 0
                total = len(samples)
                while idx < total:
                    if self._abort_playback_event.is_set() or item_epoch != self._playback_epoch or not self.allow_speaker:
                        return
                    end = min(total, idx + slice_frames)
                    stream.write(samples[idx:end])
                    idx = end
                return
            except Exception as exc:
                if self._abort_playback_event.is_set() or item_epoch != self._playback_epoch:
                    return
                self._close_out_stream()
                if attempt == 0:
                    logger.debug("Retrying audio output stream after error: %s", exc)
                    continue
                logger.warning("⚠️ Playback error: %s", exc)

    async def speaker_player(self):
        """Drains queued TTS chunks gaplessly on one WASAPI stream, auto-closing after idle timeout."""
        try:
            while self.running:
                try:
                    item_epoch, samples_sr, raw_16k, prepared = await asyncio.wait_for(
                        self.playback_queue.get(), timeout=_IDLE_CLOSE_S
                    )
                except asyncio.TimeoutError:
                    self._close_out_stream()
                    continue
                if not self.allow_speaker or item_epoch != self._playback_epoch:
                    continue
                await asyncio.to_thread(self._write_samples, samples_sr, raw_16k, prepared, item_epoch)
        finally:
            self._close_out_stream()

    async def run(self):
        self.running = True
        connect_params = inspect.signature(websockets.connect).parameters
        header_kwarg = "additional_headers" if "additional_headers" in connect_params else "extra_headers"
        ws_kwargs = {header_kwarg: {"X-Node-Type": "pc"}}
        if "max_size" in connect_params:
            ws_kwargs["max_size"] = 16 * 1024 * 1024

        while self.running:
            try:
                logger.info("Connecting PC audio node to %s...", self.uri)
                async with websockets.connect(self.uri, **ws_kwargs) as ws:
                    logger.info("✅ PC Audio Node connected to Kaku Brain!")
                    loop = asyncio.get_running_loop()
                    tasks = [
                        asyncio.create_task(self.mic_streamer(ws, loop)),
                        asyncio.create_task(self.speaker_receiver(ws)),
                        asyncio.create_task(self.speaker_player()),
                    ]
                    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for t in pending:
                        t.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    for t in done:
                        exc = t.exception()
                        if exc and not isinstance(exc, (asyncio.CancelledError, websockets.ConnectionClosed)):
                            logger.debug("Audio task exited: %s", exc)
            except (websockets.WebSocketException, OSError) as e:
                logger.warning("Reconnecting to Kaku Bridge in 2s (%s)...", e)
                await asyncio.sleep(2)
            except Exception as e:
                logger.warning("Audio node loop error (%s). Reconnecting in 2s...", e)
                await asyncio.sleep(2)


def acquire_single_instance_lock() -> socket.socket | None:
    """Prevents multiple duplicate PC audio daemons from running simultaneously."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", _LOCK_PORT))
        sock.listen(1)
        return sock
    except OSError:
        sock.close()
        return None


def main():
    parser = argparse.ArgumentParser(description="Kaku PC Interactive Audio Node")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Kaku Bridge host")
    parser.add_argument("--port", type=int, default=8765, help="Kaku Bridge port")
    args = parser.parse_args()

    lock = acquire_single_instance_lock()
    if lock is None:
        logger.info("ℹ️ PC Audio Node is already running. Exiting duplicate instance.")
        return

    node = LaptopAudioNode(host=args.host, port=args.port)
    try:
        asyncio.run(node.run())
    except KeyboardInterrupt:
        logger.info("Stopping PC Audio Node...")
    finally:
        lock.close()


if __name__ == "__main__":
    main()
