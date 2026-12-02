"""
Plaud transcription orchestration: convert audio → upload → diarize → normalize.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings
from app.services.plaud_client import (
    check_api_host_reachable,
    is_plaud_diarization_failure,
    plaud_embedded_configured,
    poll_transcription,
    submit_transcription,
    upload_audio_file,
)

logger = logging.getLogger(__name__)


def _ffmpeg_to_mp3(src: Path, dst: Path) -> bool:
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(src),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-codec:a",
                "libmp3lame",
                "-q:a",
                "4",
                str(dst),
            ],
            check=True,
            capture_output=True,
            timeout=max(120, int(settings.PLAUD_POLL_TIMEOUT_SEC)),
        )
        return dst.is_file() and dst.stat().st_size > 0
    except Exception as e:
        logger.warning("ffmpeg mp3 conversion for Plaud failed: %s", e)
        return False


def _prepare_plaud_audio(src_path: str) -> Tuple[Path, Optional[Path]]:
    """
    Return (path_for_plaud, temp_path_to_cleanup_or_none).
    Converts webm/other formats to mp3 when needed.
    """
    src = Path(src_path)
    ext = (src.suffix or "").lower()
    if ext in (".mp3", ".opus", ".m4a", ".wav"):
        return src, None
    tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    if _ffmpeg_to_mp3(src, tmp_path):
        return tmp_path, tmp_path
    # Last resort: try uploading original (may fail if Plaud rejects format)
    try:
        tmp_path.unlink(missing_ok=True)
    except OSError:
        pass
    return src, None


def _speaker_label_from_segment(seg: Dict[str, Any]) -> str:
    for key in ("speaker_id", "speaker", "speaker_label", "spk", "speakerId"):
        v = seg.get(key)
        if v is not None and str(v).strip():
            label = str(v).strip()
            if label.isdigit():
                return f"Speaker {label}"
            # Preserve Plaud Note renamed speakers (real names) and "Speaker N" labels as-is
            return label
    return "Speaker 0"


def _extract_embedding(obj: Any) -> Optional[List[float]]:
    if obj is None:
        return None
    if isinstance(obj, list) and obj and all(isinstance(x, (int, float)) for x in obj):
        return [float(x) for x in obj]
    if isinstance(obj, dict):
        for key in ("embedding", "voice_embedding", "speaker_embedding", "vector"):
            if key in obj:
                return _extract_embedding(obj.get(key))
    return None


def normalize_plaud_transcription_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Convert Plaud SUCCESS payload into our transcription_diarized shape.
    """
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        data = {}

    segments = (
        data.get("results")
        or data.get("segments")
        or data.get("source_list")
        or []
    )
    if not isinstance(segments, list):
        segments = []

    utterances: List[Dict[str, Any]] = []
    speaker_embeddings: Dict[str, List[float]] = {}
    embedding_sums: Dict[str, List[float]] = {}
    embedding_counts: Dict[str, int] = {}

    # Top-level speaker embeddings map if present
    top_emb = data.get("speaker_embeddings") or data.get("embeddings") or {}
    if isinstance(top_emb, dict):
        for k, v in top_emb.items():
            emb = _extract_embedding(v)
            if emb:
                label = str(k).strip()
                if label.isdigit():
                    label = f"Speaker {label}"
                elif not label.lower().startswith("speaker"):
                    label = f"Speaker {label}"
                speaker_embeddings[label] = emb

    speakers_arr = data.get("speakers") or data.get("speaker_list") or []
    if isinstance(speakers_arr, list):
        for item in speakers_arr:
            if not isinstance(item, dict):
                continue
            label = _speaker_label_from_segment(item)
            emb = _extract_embedding(item)
            if emb:
                speaker_embeddings[label] = emb

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        text = (seg.get("text") or seg.get("content") or "").strip()
        if not text:
            continue
        # Official Plaud Transcription API uses seconds; account exports often use *_ms.
        if any(k in seg for k in ("start_ms", "start_time_ms", "end_ms", "end_time_ms")):
            start_ms = int(round(float(seg.get("start_ms") or seg.get("start_time_ms") or 0)))
            end_ms = int(round(float(seg.get("end_ms") or seg.get("end_time_ms") or start_ms)))
        else:
            start_f = float(seg.get("start") if seg.get("start") is not None else seg.get("start_time") or 0)
            end_f = float(
                seg.get("end") if seg.get("end") is not None else seg.get("end_time") or start_f
            )
            # If values look like milliseconds already, keep them.
            if start_f >= 1000 or end_f >= 1000:
                start_ms = int(round(start_f))
                end_ms = int(round(end_f))
            else:
                start_ms = int(round(start_f * 1000))
                end_ms = int(round(end_f * 1000))
        if end_ms < start_ms:
            end_ms = start_ms
        label = _speaker_label_from_segment(seg)
        utt: Dict[str, Any] = {
            "start_ms": start_ms,
            "end_ms": end_ms,
            "speaker_label": label,
            "text": text,
        }
        # Plaud Note rename metadata (MCP get_file source_list segments)
        orig = seg.get("original_speaker") or seg.get("originalSpeaker")
        if orig is not None and str(orig).strip():
            utt["original_speaker"] = str(orig).strip()
        emb_key = seg.get("embeddingKey") or seg.get("embedding_key")
        if emb_key is not None and str(emb_key).strip():
            utt["embedding_key"] = str(emb_key).strip()
        emb = _extract_embedding(seg)
        if emb:
            utt["embedding"] = emb
            if label not in embedding_sums:
                embedding_sums[label] = [0.0] * len(emb)
                embedding_counts[label] = 0
            if len(embedding_sums[label]) == len(emb):
                for i, v in enumerate(emb):
                    embedding_sums[label][i] += float(v)
                embedding_counts[label] += 1
        utterances.append(utt)

    for label, total in embedding_sums.items():
        n = embedding_counts.get(label) or 0
        if n > 0 and label not in speaker_embeddings:
            speaker_embeddings[label] = [x / n for x in total]

    plain = (data.get("text") or "").strip()
    if not plain:
        plain = "\n\n".join(
            f'{u["speaker_label"]}: {u["text"]}'.strip() for u in utterances if u.get("text")
        )

    speaker_embedding_keys: Dict[str, str] = {}
    for u in utterances:
        label = str(u.get("speaker_label") or "").strip()
        ek = u.get("embedding_key")
        if label and ek and label not in speaker_embedding_keys:
            speaker_embedding_keys[label] = str(ek)

    out: Dict[str, Any] = {
        "utterances": utterances,
        "plain_text": plain,
        "diarization_backend": "plaud",
        "speakers": sorted({str(u.get("speaker_label")) for u in utterances if u.get("speaker_label")}),
        "plaud": {
            "transcription_id": payload.get("transcription_id"),
            "language": data.get("language"),
            "duration": data.get("duration"),
            "model": settings.PLAUD_TRANSCRIBE_MODEL,
        },
    }
    if speaker_embeddings:
        out["speaker_embeddings"] = speaker_embeddings
    if speaker_embedding_keys:
        out["speaker_embedding_keys"] = speaker_embedding_keys
    return out


async def transcribe_with_plaud(
    audio_path: str,
    *,
    user_id: str,
    language: Optional[str] = None,
    file_url: Optional[str] = None,
) -> Tuple[str, str, Dict[str, Any], Dict[str, Any]]:
    """
    Returns (plain_text, summary, diarized, speaker_contact_map_placeholder).
    speaker_contact_map is empty here; identity matching is applied by caller.
    """
    if not plaud_embedded_configured():
        raise RuntimeError("Plaud Embedded credentials are not configured")

    reachable, dns_error = await check_api_host_reachable()
    if not reachable:
        raise RuntimeError(
            f"Plaud API host is unreachable ({dns_error}); check PLAUD_REGION/PLAUD_API_BASE"
        )

    cleanup: Optional[Path] = None
    plaud_file_id: Optional[str] = None
    try:
        if file_url:
            download_url = file_url
        else:
            prepared, cleanup = _prepare_plaud_audio(audio_path)
            download_url, plaud_file_id = await upload_audio_file(prepared, user_id=user_id)

        lang = language
        if lang in ("", "auto", "detect", None):
            lang = settings.PLAUD_TRANSCRIBE_LANGUAGE or "auto"

        want_diarization = bool(settings.PLAUD_DIARIZATION_ENABLED)
        want_embedding = bool(settings.PLAUD_RETURN_EMBEDDING)

        async def _run(*, diarization: bool) -> Tuple[str, str, Dict[str, Any], Dict[str, Any]]:
            transcription_id = await submit_transcription(
                download_url,
                language=lang,
                diarization=diarization,
                return_embedding=bool(want_embedding and diarization),
            )
            result = await poll_transcription(transcription_id)
            diarized = normalize_plaud_transcription_payload(result)
            if plaud_file_id:
                meta = diarized.setdefault("plaud", {})
                if isinstance(meta, dict):
                    meta["file_id"] = plaud_file_id
            if not diarization:
                diarized["diarization_backend"] = "plaud_no_diarization"
                plaud_meta = diarized.setdefault("plaud", {})
                if isinstance(plaud_meta, dict):
                    plaud_meta["diarization_disabled"] = True
            plain = (diarized.get("plain_text") or "").strip()
            n = len(diarized.get("utterances") or [])
            summary = (
                f"Plaud transcription_id={transcription_id}, "
                f"language={diarized.get('plaud', {}).get('language')}, "
                f"segments={n}, diarization={diarization}"
            )
            return plain, summary, diarized, {}

        try:
            return await _run(diarization=want_diarization)
        except Exception as e:
            if want_diarization and is_plaud_diarization_failure(e):
                logger.warning(
                    "Plaud diarization failed; retrying once without diarization: %s",
                    e,
                )
                return await _run(diarization=False)
            raise
    finally:
        if cleanup is not None:
            try:
                cleanup.unlink(missing_ok=True)
            except OSError:
                pass
