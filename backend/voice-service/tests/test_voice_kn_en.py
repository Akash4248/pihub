from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from stt.faster_whisper import normalize_whisper_language
from tts.sherpa_onnx_tts import SherpaOnnxTTSEngine, detect_tts_language


def test_normalize_whisper_language_kannada_and_english():
    assert normalize_whisper_language("en") == "en"
    assert normalize_whisper_language("English") == "en"
    assert normalize_whisper_language("en-IN") == "en"
    assert normalize_whisper_language("kn") == "kn"
    assert normalize_whisper_language("Kannada") == "kn"
    assert normalize_whisper_language("kn-IN") == "kn"
    assert normalize_whisper_language("auto") is None
    assert normalize_whisper_language(None) is None


def test_detect_tts_language_kannada_script_and_explicit():
    assert detect_tts_language("ನಮಸ್ಕಾರ ವಿದ್ಯಾರ್ಥಿಗಳೇ", "en") == "kn"
    assert detect_tts_language("Hello students", "kn") == "kn"
    assert detect_tts_language("Hello students", "kannada") == "kn"
    assert detect_tts_language("Photosynthesis uses sunlight", "en") == "en"


def test_sherpa_onnx_tts_fallback_when_models_missing(tmp_path: Path):
    engine = SherpaOnnxTTSEngine(models_dir=tmp_path)
    assert engine.available_languages() == []

    wav_en = asyncio.run(engine.synthesize("Hello world", language="en"))
    assert wav_en[:4] == b"RIFF"

    wav_kn = asyncio.run(engine.synthesize("ನಮಸ್ಕಾರ", language="kn"))
    assert wav_kn[:4] == b"RIFF"

    health = asyncio.run(engine.health_check())
    assert health["provider"] == "sherpa_onnx"
    assert health["loaded"] is False


def test_sherpa_onnx_tts_with_mocked_onnx_runtime(tmp_path: Path, monkeypatch):
    # Create dummy ONNX model files for both en and kn
    en_dir = tmp_path / "vits-piper-en_US-lessac-medium"
    en_dir.mkdir(parents=True)
    (en_dir / "en_US-lessac-medium.onnx").write_bytes(b"onnx")
    (en_dir / "tokens.txt").write_text("a 0\n", encoding="utf-8")

    kn_dir = tmp_path / "vits-mms-kan"
    kn_dir.mkdir(parents=True)
    (kn_dir / "model.onnx").write_bytes(b"onnx")
    (kn_dir / "tokens.txt").write_text("ಅ 0\n", encoding="utf-8")

    class _FakeOfflineTts:
        def __init__(self, config):
            self.config = config

        def generate(self, text, sid=0, speed=1.0):
            return SimpleNamespace(samples=[0.0, 0.25, -0.25, 0.0], sample_rate=22050)

    fake_sherpa = types.ModuleType("sherpa_onnx")
    fake_sherpa.OfflineTtsVitsModelConfig = lambda **kw: kw
    fake_sherpa.OfflineTtsModelConfig = lambda **kw: kw
    fake_sherpa.OfflineTtsConfig = lambda **kw: kw
    fake_sherpa.OfflineTts = _FakeOfflineTts
    monkeypatch.setitem(sys.modules, "sherpa_onnx", fake_sherpa)

    engine = SherpaOnnxTTSEngine(models_dir=tmp_path)
    assert set(engine.available_languages()) == {"en", "kn"}

    wav_en = asyncio.run(engine.synthesize("Hello", language="en"))
    wav_kn = asyncio.run(engine.synthesize("ನಮಸ್ಕಾರ", language="kn"))
    assert wav_en[:4] == b"RIFF"
    assert wav_kn[:4] == b"RIFF"

    health = asyncio.run(engine.health_check())
    assert health["loaded"] is True
    assert set(health["available_languages"]) == {"en", "kn"}
