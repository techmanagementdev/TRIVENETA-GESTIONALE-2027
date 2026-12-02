"""
Whisper Service - Free open-source speech-to-text
Uses OpenAI's Whisper (openai-whisper package) - completely free, no API costs

CPU/GPU inference runs in a worker thread so the asyncio event loop stays responsive
(other API routes keep working during transcription).
"""

import asyncio
import logging
import threading
from pathlib import Path
from typing import Optional

import torch
import whisper

from app.core.config import settings

logger = logging.getLogger(__name__)


def _resolve_whisper_device() -> str:
    want = (settings.WHISPER_DEVICE or "cpu").strip().lower()
    if want == "cuda":
        if torch.cuda.is_available():
            return "cuda"
        logger.warning("WHISPER_DEVICE=cuda but CUDA is not available; using cpu")
        return "cpu"
    return "cpu"


class WhisperService:
    """Service for transcribing audio using free Whisper model"""
    
    def __init__(self):
        self.model = None
        self.model_name = settings.WHISPER_MODEL
        self._device = _resolve_whisper_device()
        self._infer_lock = threading.RLock()

    def load_model(self):
        """Lazy load the Whisper model (only when needed). Safe under RLock with transcribe_audio_sync."""
        with self._infer_lock:
            if self.model is not None:
                return
            try:
                self._device = _resolve_whisper_device()
                logger.info("Loading Whisper model %s on device=%s", self.model_name, self._device)
                self.model = whisper.load_model(self.model_name, device=self._device)
                logger.info("Whisper model %s loaded successfully", self.model_name)
            except Exception as e:
                logger.error(f"Failed to load Whisper model: {e}")
                raise

    def transcribe_audio_sync(
        self,
        audio_file_path: str,
        language: Optional[str] = None,
        task: str = "transcribe",
    ) -> dict:
        """Blocking transcription + model load (run via asyncio.to_thread)."""
        if not Path(audio_file_path).exists():
            raise FileNotFoundError(f"Audio file not found: {audio_file_path}")

        env_lang = (settings.WHISPER_TRANSCRIBE_LANGUAGE or "").strip()
        effective_language = language if language is not None else (env_lang or None)

        with self._infer_lock:
            self.load_model()
            try:
                result = self.model.transcribe(
                    audio_file_path,
                    language=effective_language,
                    task=task,
                    verbose=False,
                    fp16=self._device == "cuda",
                )
            except Exception as e:
                logger.error("Transcription failed: %s", e)
                raise

        segments = result.get("segments") or []
        return {
            "text": result["text"],
            "language": result.get("language", "unknown"),
            "segments": segments,
            "duration": sum(
                float(segment.get("end", 0) or 0) - float(segment.get("start", 0) or 0)
                for segment in segments
            ),
        }

    async def transcribe_audio(
        self,
        audio_file_path: str,
        language: Optional[str] = None,
        task: str = "transcribe",
    ) -> dict:
        """
        Transcribe audio file using free Whisper model (offloads CPU/GPU work from the event loop).

        Args:
            audio_file_path: Path to audio file
            language: Language code (e.g., 'en', 'it') - auto-detect if None
            task: 'transcribe' or 'translate'

        Returns:
            dict with 'text' and 'segments'
        """
        return await asyncio.to_thread(
            self.transcribe_audio_sync,
            audio_file_path,
            language,
            task,
        )
    
    def get_available_models(self) -> list:
        """Get list of available Whisper models"""
        return ["tiny", "base", "small", "medium", "large", "large-v2", "large-v3"]
    
    def get_model_info(self) -> dict:
        """Get information about current model"""
        return {
            "model_name": self.model_name,
            "device": self._device,
            "loaded": self.model is not None,
            "available_models": self.get_available_models()
        }

# Global instance
whisper_service = WhisperService()




