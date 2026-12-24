#!/usr/bin/env python3
"""
KAKU — Model & Asset Downloader
Pre-downloads offline models (Piper TTS ONNX, Whisper STT) to guarantee 100% turnkey offline readiness.
"""

import os
import sys
import urllib.request
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("KakuDownloader")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS_DIR = os.path.join(ROOT_DIR, "models")

PIPER_MODEL_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx"
PIPER_CONFIG_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json"


def download_file(url: str, dest_path: str):
    if os.path.exists(dest_path):
        size_mb = os.path.getsize(dest_path) / (1024 * 1024)
        logger.info("File already exists (%0.2f MB): %s", size_mb, os.path.basename(dest_path))
        return

    logger.info("Downloading %s -> %s...", url, dest_path)
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    
    def reporthook(block_num, block_size, total_size):
        if total_size > 0:
            percent = (block_num * block_size / total_size) * 100
            downloaded_mb = (block_num * block_size) / (1024 * 1024)
            total_mb = total_size / (1024 * 1024)
            sys.stdout.write(f"\r  Progress: {percent:0.1f}% ({downloaded_mb:0.1f}MB / {total_mb:0.1f}MB)")
            sys.stdout.flush()

    try:
        urllib.request.urlretrieve(url, dest_path, reporthook=reporthook)
        print()
        logger.info("Successfully downloaded: %s", os.path.basename(dest_path))
    except Exception as e:
        print()
        logger.error("Download failed for %s: %s", url, e)
        if os.path.exists(dest_path):
            os.remove(dest_path)


def setup_piper():
    logger.info("=== 1. Checking Piper TTS Offline Voice Models ===")
    onnx_dest = os.path.join(MODELS_DIR, "en_US-lessac-medium.onnx")
    json_dest = os.path.join(MODELS_DIR, "en_US-lessac-medium.onnx.json")
    download_file(PIPER_MODEL_URL, onnx_dest)
    download_file(PIPER_CONFIG_URL, json_dest)


def setup_whisper():
    logger.info("=== 2. Pre-caching Faster-Whisper Model ===")
    try:
        from faster_whisper import WhisperModel
        logger.info("Initializing Faster-Whisper (small.en)...")
        WhisperModel("small.en", device="cpu", compute_type="int8", download_root=os.path.join(MODELS_DIR, "whisper"))
        logger.info("Faster-Whisper small.en cached successfully.")
    except ImportError:
        logger.warning("'faster-whisper' package not yet installed. Run: pip install faster-whisper")
    except Exception as e:
        logger.warning("Whisper pre-cache error (will download on first run): %s", e)


def main():
    print("=" * 65)
    print("       PROJECT KAKU — OFFLINE ASSET & MODEL PROVISIONER       ")
    print("=" * 65)
    os.makedirs(MODELS_DIR, exist_ok=True)
    setup_piper()
    setup_whisper()
    print("\n" + "=" * 65)
    print(" Model setup complete! Models stored in 'models/' directory.")
    print("=" * 65)


if __name__ == "__main__":
    main()
