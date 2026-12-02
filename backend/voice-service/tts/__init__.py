from __future__ import annotations

import os
from config import get_runtime_settings
from .base import TTSEngine
from .mock import MockTTSEngine
from .svara_tts import SvaraTTSEngine
from .sherpa_onnx_tts import SherpaOnnxTTSEngine
from .providers import AudioResult, SvaraLocalProvider


def get_tts_engine() -> TTSEngine:
    provider = os.getenv("TTS_PROVIDER", "auto").strip().lower()
    if provider == "mock":
        return MockTTSEngine()
    if provider == "sherpa":
        return SherpaOnnxTTSEngine()
    if provider == "svara":
        return SvaraTTSEngine()

    # In auto mode: prefer Svara if explicitly provisioned, otherwise use
    # SherpaOnnxTTSEngine (which supports en + kn ONNX and falls back cleanly to MockTTSEngine).
    runtime = get_runtime_settings()
    if runtime.voice_tts_enabled and runtime.svara_model_path.exists() and runtime.svara_snac_decoder_path.exists():
        return SvaraTTSEngine()
    if runtime.voice_tts_enabled:
        return SherpaOnnxTTSEngine()
    return MockTTSEngine()


__all__ = [
    "TTSEngine",
    "MockTTSEngine",
    "SvaraTTSEngine",
    "SherpaOnnxTTSEngine",
    "AudioResult",
    "SvaraLocalProvider",
    "get_tts_engine",
]
