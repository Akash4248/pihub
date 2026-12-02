from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import struct
import wave
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from .base import TTSEngine
from .mock import MockTTSEngine

logger = logging.getLogger(__name__)

_KANNADA_RE = re.compile(r"[\u0C80-\u0CFF]")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।\n])\s+")


def resolve_voice_models_dir() -> Path:
    env_dir = os.getenv("VOICE_MODELS_DIR")
    if env_dir:
        return Path(env_dir)
    docker_dir = Path("/models/voice")
    if docker_dir.exists() or os.access(docker_dir.parent, os.W_OK):
        return docker_dir
    return Path(__file__).resolve().parents[2] / ".local_run" / "models" / "voice"


def detect_tts_language(text: str, language: str | None = None) -> str:
    if _KANNADA_RE.search(text or ""):
        return "kn"
    cleaned = (language or "en").strip().lower().replace("_", "-")
    if cleaned.startswith("kn") or cleaned == "kannada":
        return "kn"
    return "en"


def _float_samples_to_wav_bytes(samples: list[float], sample_rate: int) -> bytes:
    pcm = bytearray()
    for s in samples:
        clamped = max(-1.0, min(1.0, float(s)))
        pcm.extend(struct.pack("<h", int(clamped * 32767)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(bytes(pcm))
    return buf.getvalue()


class SherpaOnnxTTSEngine(TTSEngine):
    """Lightweight open-source ONNX TTS supporting English (Piper) and Kannada (MMS-TTS).

    Uses pure ONNX Runtime via `sherpa_onnx` (no PyTorch dependency). If `sherpa_onnx`
    or a language's ONNX model is not installed yet, falls back gracefully to
    `MockTTSEngine` so the service never fails hard.
    """

    def __init__(self, models_dir: Path | None = None) -> None:
        self.models_dir = models_dir or resolve_voice_models_dir()
        self._engines: dict[str, Any] = {}
        self._load_lock = asyncio.Lock()
        self._fallback = MockTTSEngine()
        self.last_error: str | None = None

    def _model_paths(self, lang: str) -> dict[str, Path]:
        if lang == "kn":
            base = self.models_dir / "vits-mms-kan"
            return {
                "dir": base,
                "model": base / "model.onnx",
                "tokens": base / "tokens.txt",
            }
        base = self.models_dir / "vits-piper-en_US-lessac-medium"
        return {
            "dir": base,
            "model": base / "en_US-lessac-medium.onnx",
            "tokens": base / "tokens.txt",
            "data_dir": base / "espeak-ng-data",
        }

    def available_languages(self) -> list[str]:
        langs: list[str] = []
        for lang in ("en", "kn"):
            paths = self._model_paths(lang)
            if paths["model"].exists() and paths["tokens"].exists():
                langs.append(lang)
        return langs

    def _load_language_sync(self, lang: str) -> Any | None:
        if lang in self._engines:
            return self._engines[lang]

        paths = self._model_paths(lang)
        if not (paths["model"].exists() and paths["tokens"].exists()):
            self.last_error = f"ONNX voice model missing for '{lang}' under {paths['dir']}. Run voice-service/scripts/download_models.py."
            return None

        try:
            import sherpa_onnx  # type: ignore
        except ImportError as exc:
            self.last_error = f"sherpa-onnx not installed: {exc}"
            return None

        vits_kwargs: dict[str, Any] = {
            "model": str(paths["model"]),
            "tokens": str(paths["tokens"]),
        }
        if "data_dir" in paths and paths["data_dir"].exists():
            vits_kwargs["data_dir"] = str(paths["data_dir"])

        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(**vits_kwargs),
                provider="cpu",
                num_threads=int(os.getenv("VOICE_TTS_THREADS", "4")),
            )
        )
        tts = sherpa_onnx.OfflineTts(config)
        self._engines[lang] = tts
        self.last_error = None
        logger.info("Loaded Sherpa-ONNX TTS model for language=%s from %s", lang, paths["dir"])
        return tts

    async def _get_engine(self, lang: str) -> Any | None:
        if lang in self._engines:
            return self._engines[lang]
        async with self._load_lock:
            return await asyncio.to_thread(self._load_language_sync, lang)

    async def synthesize(self, text: str, voice: str = "default", language: str = "en", audio_format: str = "wav") -> bytes:
        lang = detect_tts_language(text, language)
        engine = await self._get_engine(lang)
        if engine is None:
            logger.warning("SherpaOnnxTTSEngine fallback to MockTTSEngine (%s): %s", lang, self.last_error)
            return await self._fallback.synthesize(text, voice, lang, audio_format)

        def _generate() -> bytes:
            audio = engine.generate(text.strip() or " ", sid=0, speed=1.0)
            return _float_samples_to_wav_bytes(audio.samples, int(audio.sample_rate))

        return await asyncio.to_thread(_generate)

    async def stream(self, text: str, voice: str = "default", language: str = "en", audio_format: str = "wav") -> AsyncIterator[bytes]:
        lang = detect_tts_language(text, language)
        engine = await self._get_engine(lang)
        if engine is None:
            async for chunk in self._fallback.stream(text, voice, lang, audio_format):
                yield chunk
            return

        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text.strip()) if s.strip()] or [text.strip() or " "]
        for sentence in sentences:
            wav_bytes = await self.synthesize(sentence, voice, lang, audio_format)
            for offset in range(0, len(wav_bytes), 16384):
                yield wav_bytes[offset : offset + 16384]

    async def health_check(self) -> dict[str, object]:
        langs = self.available_languages()
        try:
            import sherpa_onnx  # type: ignore  # noqa: F401
            pkg_installed = True
        except ImportError:
            pkg_installed = False

        return {
            "provider": "sherpa_onnx",
            "loaded": pkg_installed and bool(langs),
            "package_installed": pkg_installed,
            "available_languages": langs,
            "models_dir": str(self.models_dir),
            "status": "ready" if (pkg_installed and langs) else "fallback_mock",
            "last_error": self.last_error,
        }
