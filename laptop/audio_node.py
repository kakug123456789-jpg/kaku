#!/usr/bin/env python3
"""
KAKU — PC Interactive Audio Node
Streams 16kHz PCM audio from the PC microphone to the Kaku Bridge Server,
and plays Kaku's synthesized voice responses through the PC speakers with
playback echo suppression AND hardware Mode 1 (Text-Only Lockdown) enforcement.
"""

import argparse
import asyncio
import inspect
import json
import logging
import socket
import sys
import time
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
    datefmt="%H:%M:%S"
)
logger = logging.getLogger("KakuPCAudio")

SAMPLE_RATE = 16000
CHANNELS = 1
BLOCK_SIZE = 512   # ~32ms chunks for low-latency real-time streaming
_LOCK_PORT = 18766


class LaptopAudioNode:
    def __init__(self, host: str = "127.0.0.1", port: int = 8765):
        self.uri = f"ws://{host}:{port}/ws/audio"
        self.running = False
        self.playback_queue: asyncio.Queue = asyncio.Queue()
        self._mute_mic_until: float = 0.0
        self._playback_end_ts: float = 0.0
        self.allow_mic: bool = True
        self.allow_speaker: bool = True

    async def mic_streamer(self, ws, loop):
        """Captures PC microphone PCM only when allow_mic is True (closed in Mode 1)."""
        while self.running:
            if not self.allow_mic:
                await asyncio.sleep(0.25)
                continue

            input_queue: asyncio.Queue = asyncio.Queue()
            silence_bytes = b"\x00" * (BLOCK_SIZE * 2)

            def input_callback(indata, frames, time_info, status):
                if status:
                    logger.debug("Mic status: %s", status)
                loop.call_soon_threadsafe(input_queue.put_nowait, indata.copy())

            with sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=BLOCK_SIZE,
                callback=input_callback,
            ):
                logger.info("🎙️ PC microphone active. Say 'Hey Kaku...' anytime!")
                while self.running and self.allow_mic:
                    try:
                        chunk = await asyncio.wait_for(input_queue.get(), timeout=0.3)
                    except asyncio.TimeoutError:
                        continue
                    if time.time() < self._mute_mic_until:
                        await ws.send(silence_bytes)
                    else:
                        await ws.send(chunk.tobytes())
                if not self.allow_mic:
                    logger.info("🔒 Mode 1 active — PC microphone hardware stream closed.")

    async def speaker_receiver(self, ws):
        """Receives TTS audio bytes and mode_control JSON frames from Bridge Server."""
        logger.info("🔊 PC speaker receiver active.")
        while self.running:
            try:
                message = await ws.recv()
                if isinstance(message, str):
                    try:
                        ctrl = json.loads(message)
                        if ctrl.get("type") == "mode_control":
                            self.allow_mic = bool(ctrl.get("allow_mic", True))
                            self.allow_speaker = bool(ctrl.get("allow_speaker", True))
                            logger.info(
                                "🎛️ Audio node mode updated (mode=%s, mic=%s, speaker=%s)",
                                ctrl.get("mode_id"), self.allow_mic, self.allow_speaker
                            )
                    except Exception:
                        pass
                elif isinstance(message, bytes) and len(message) >= 2 and self.allow_speaker:
                    audio_array = np.frombuffer(message, dtype=np.int16).reshape(-1, CHANNELS)
                    dur_s = len(audio_array) / float(SAMPLE_RATE)
                    self._playback_end_ts = max(self._playback_end_ts, time.time()) + dur_s
                    self._mute_mic_until = self._playback_end_ts + 0.35
                    await self.playback_queue.put(audio_array)
            except websockets.ConnectionClosed:
                logger.warning("⚠️ Connection closed by Kaku Bridge Server.")
                break

    async def speaker_player(self):
        """Plays streamed TTS audio chunks sequentially via a persistent OutputStream with short echo tail."""
        out_stream = None
        try:
            out_stream = sd.OutputStream(samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16")
            out_stream.start()
        except Exception as e:
            logger.debug("Persistent OutputStream unavailable (%s), falling back to sd.play.", e)
            out_stream = None

        try:
            while self.running:
                audio_array = await self.playback_queue.get()
                if not self.allow_speaker:
                    continue
                duration_s = len(audio_array) / float(SAMPLE_RATE)
                self._mute_mic_until = max(self._mute_mic_until, time.time() + duration_s + 0.35)
                try:
                    if out_stream is not None:
                        await asyncio.to_thread(out_stream.write, audio_array)
                    else:
                        await asyncio.to_thread(self._play_blocking, audio_array)
                except Exception as e:
                    logger.warning("⚠️ Playback error: %s", e)
                finally:
                    if self.playback_queue.empty():
                        self._mute_mic_until = max(self._mute_mic_until, time.time() + 0.35)
        finally:
            if out_stream is not None:
                try:
                    out_stream.stop()
                    out_stream.close()
                except Exception:
                    pass

    @staticmethod
    def _play_blocking(audio_array: np.ndarray):
        sd.play(audio_array, samplerate=SAMPLE_RATE, blocking=True)

    async def run(self):
        self.running = True
        connect_params = inspect.signature(websockets.connect).parameters
        header_kwarg = "additional_headers" if "additional_headers" in connect_params else "extra_headers"

        while self.running:
            try:
                logger.info("Connecting PC audio node to %s...", self.uri)
                async with websockets.connect(self.uri, **{header_kwarg: {"X-Node-Type": "pc"}}) as ws:
                    logger.info("✅ PC Audio Node connected to Kaku Brain!")
                    loop = asyncio.get_running_loop()
                    await asyncio.gather(
                        self.mic_streamer(ws, loop),
                        self.speaker_receiver(ws),
                        self.speaker_player(),
                    )
            except (websockets.WebSocketException, OSError) as e:
                logger.warning("Reconnecting to Kaku Bridge in 3s (%s)...", e)
                await asyncio.sleep(3)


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
