#!/usr/bin/env python3
"""Download open-source Kannada (kn) and English (en) STT/TTS models for voice-service.

Downloads:
  1. faster-whisper 'small' (int8 multilingual STT: English + Kannada)
  2. Piper 'vits-piper-en_US-lessac-medium' (ONNX English TTS)
  3. Meta MMS 'vits-mms-kan' (ONNX Kannada TTS)
"""
from __future__ import annotations

import os
import tarfile
import tempfile
import urllib.request
from pathlib import Path


ENGLISH_PIPER_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    "vits-piper-en_US-lessac-medium.tar.bz2"
)
KANNADA_MMS_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    "vits-mms-kan.tar.bz2"
)


def _resolve_dir(env_name: str, docker_path: str, local_rel: str) -> Path:
    val = os.getenv(env_name)
    if val:
        return Path(val)
    p = Path(docker_path)
    if p.exists() or os.access(p.parent, os.W_OK):
        return p
    return Path(__file__).resolve().parents[2] / ".local_run" / "models" / local_rel


def _download_and_extract(url: str, target_parent: Path, folder_name: str) -> None:
    dest = target_parent / folder_name
    if dest.exists() and any(dest.iterdir()):
        print(f"[SKIP] {folder_name} already exists at {dest}")
        return
    target_parent.mkdir(parents=True, exist_ok=True)
    print(f"[DOWNLOAD] {url} -> {dest}")
    with tempfile.NamedTemporaryFile(suffix=".tar.bz2", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        urllib.request.urlretrieve(url, tmp_path)
        with tarfile.open(tmp_path, "r:bz2") as tar:
            tar.extractall(target_parent)
        print(f"[OK] Extracted {folder_name}")
    finally:
        tmp_path.unlink(missing_ok=True)


def main() -> None:
    voice_models_dir = _resolve_dir("VOICE_MODELS_DIR", "/models/voice", "voice")
    whisper_dir = _resolve_dir("WHISPER_DOWNLOAD_ROOT", "/models/whisper", "whisper")
    whisper_dir.mkdir(parents=True, exist_ok=True)

    _download_and_extract(ENGLISH_PIPER_URL, voice_models_dir, "vits-piper-en_US-lessac-medium")
    _download_and_extract(KANNADA_MMS_URL, voice_models_dir, "vits-mms-kan")

    try:
        from faster_whisper import WhisperModel
        model_size = os.getenv("WHISPER_MODEL", "small")
        print(f"[DOWNLOAD] faster-whisper '{model_size}' -> {whisper_dir}")
        WhisperModel(model_size, device="cpu", compute_type="int8", download_root=str(whisper_dir))
        print("[OK] faster-whisper model cached")
    except ImportError:
        print("[WARN] faster-whisper is not installed yet; pip install -r voice-service/requirements.txt first.")


if __name__ == "__main__":
    main()
