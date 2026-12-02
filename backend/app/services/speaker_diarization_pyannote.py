"""
Neural speaker diarization (pyannote.audio) aligned to Whisper ASR segments.

Whisper alone does not identify speakers. Pyannote runs a neural model on the
waveform (learned spectral / embedding features — not “silence between words”)
to produce who spoke when. We then attach ASR text to those **diarization
intervals** by maximal time overlap, so block boundaries follow voice activity
from the model, not gaps in the transcript.

Requires: pip install -r requirements-speaker-diarization.txt
Hugging Face: accept model terms for pyannote/segmentation-3.0 and
pyannote/speaker-diarization-3.1, then set PYANNOTE_AUTH_TOKEN or HF_TOKEN in .env.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_pipeline = None


def _settings_token() -> str:
    from app.core.config import settings

    for key in ("PYANNOTE_AUTH_TOKEN", "HF_TOKEN", "HUGGINGFACE_HUB_TOKEN"):
        raw = getattr(settings, key, None)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def pyannote_diarization_available() -> bool:
    from app.core.config import settings

    if not _settings_token():
        return False
    if not bool(getattr(settings, "PYANNOTE_DIARIZATION_ENABLED", True)):
        return False
    try:
        import pyannote.audio  # noqa: F401
    except ImportError:
        return False
    return True


def _ffmpeg_to_wav_16k_mono(src: Path, dst: Path) -> bool:
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(src),
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "wav",
                str(dst),
            ],
            check=True,
            capture_output=True,
            timeout=900,
        )
        return dst.is_file() and dst.stat().st_size > 0
    except Exception as e:
        logger.warning("ffmpeg wav conversion for diarization failed: %s", e)
        return False


def _load_pipeline():
    global _pipeline
    if _pipeline is not None:
        return _pipeline
    token = _settings_token()
    if not token:
        return None
    try:
        from pyannote.audio import Pipeline
        import torch
    except ImportError:
        logger.info("pyannote.audio not installed; neural diarization disabled")
        return None

    from app.core.config import settings

    try:
        # use_auth_token still works on older hub; token= for newer pyannote
        try:
            _pipeline = Pipeline.from_pretrained(
                "pyannote/speaker-diarization-3.1",
                token=token,
            )
        except TypeError:
            _pipeline = Pipeline.from_pretrained(
                "pyannote/speaker-diarization-3.1",
                use_auth_token=token,
            )
    except Exception as e:
        logger.error("Failed to load pyannote/speaker-diarization-3.1: %s", e)
        return None

    dev = (getattr(settings, "PYANNOTE_DEVICE", None) or "cpu").strip().lower()
    try:
        if dev == "cuda" and torch.cuda.is_available():
            _pipeline.to(torch.device("cuda"))
    except Exception as e:
        logger.warning("Could not move pyannote pipeline to cuda: %s", e)

    logger.info("pyannote speaker-diarization-3.1 ready (device=%s)", dev)
    return _pipeline


def _annotation_to_turns(diarization: Any) -> List[Tuple[float, float, str]]:
    turns: List[Tuple[float, float, str]] = []
    if diarization is None:
        return turns
    try:
        for segment, _track, label in diarization.itertracks(yield_label=True):
            turns.append((float(segment.start), float(segment.end), str(label)))
    except Exception as e:
        logger.error("Could not read pyannote annotation: %s", e)
        return []
    turns.sort(key=lambda x: x[0])
    return turns


def _merge_consecutive_turns_same_speaker(
    turns: List[Tuple[float, float, str]],
) -> List[Tuple[float, float, str]]:
    """Join adjacent timeline regions with the same raw diarization label (same voice cluster)."""
    if not turns:
        return []
    merged: List[Tuple[float, float, str]] = [turns[0]]
    for a, b, spk in turns[1:]:
        la, lb, lspk = merged[-1]
        if spk == lspk:
            merged[-1] = (la, max(lb, b), lspk)
        else:
            merged.append((a, b, spk))
    return merged


def _display_labels_for_turns(turns: List[Tuple[float, float, str]]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for _a, _b, raw in turns:
        if raw not in mapping:
            mapping[raw] = f"Speaker {len(mapping) + 1}"
    return mapping


def _normalize_whisper_pieces(
    whisper_segments: List[Dict[str, Any]],
) -> List[Tuple[float, float, str]]:
    pieces: List[Tuple[float, float, str]] = []
    for seg in whisper_segments or []:
        if not isinstance(seg, dict):
            continue
        text = (seg.get("text") or "").strip()
        if not text:
            continue
        w0 = float(seg.get("start") or 0.0)
        w1 = float(seg.get("end")) if seg.get("end") is not None else w0
        if w1 < w0:
            w1 = w0
        pieces.append((w0, w1, text))
    pieces.sort(key=lambda x: x[0])
    return pieces


def _best_turn_index_for_whisper(
    w0: float,
    w1: float,
    turns: List[Tuple[float, float, str]],
) -> int:
    """Pick the diarization region with largest time overlap; fallback to nearest interval by midpoint."""
    mid = (w0 + w1) * 0.5
    best_i = 0
    best_ov = -1.0
    for i, (t0, t1, _spk) in enumerate(turns):
        ov = max(0.0, min(w1, t1) - max(w0, t0))
        if ov > best_ov:
            best_ov = ov
            best_i = i
    if best_ov > 1e-6:
        return best_i
    best_d = 1e18
    best_i2 = 0
    for i, (t0, t1, _spk) in enumerate(turns):
        if t0 <= mid <= t1:
            return i
        d = (t0 - mid) if mid < t0 else (mid - t1) if mid > t1 else 0.0
        if d < best_d:
            best_d = d
            best_i2 = i
    return best_i2


def _utterances_from_diarization_turns_and_whisper(
    merged_turns: List[Tuple[float, float, str]],
    whisper_segments: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """One transcript row per continuous diarization region; text = Whisper in that window."""
    if not merged_turns:
        return []
    raw_to_display = _display_labels_for_turns(merged_turns)
    wpieces = _normalize_whisper_pieces(whisper_segments)
    buckets: List[List[Tuple[float, str]]] = [[] for _ in merged_turns]
    for w0, w1, text in wpieces:
        bi = _best_turn_index_for_whisper(w0, w1, merged_turns)
        buckets[bi].append((w0, text))
    utterances: List[Dict[str, Any]] = []
    for i, (t0, t1, raw) in enumerate(merged_turns):
        parts = sorted(buckets[i], key=lambda x: x[0])
        body = " ".join(t for _, t in parts).strip()
        if not body:
            continue
        utterances.append(
            {
                "start_ms": int(round(t0 * 1000)),
                "end_ms": int(round(t1 * 1000)),
                "speaker_label": raw_to_display.get(str(raw), "Speaker 1"),
                "text": body,
            }
        )
    return utterances


def merge_consecutive_same_speaker_utterances(
    utterances: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Join consecutive rows when the diarization speaker label matches (no silence / gap threshold)."""
    if not utterances:
        return []
    out: List[Dict[str, Any]] = []
    cur: Dict[str, Any] = {
        "start_ms": int(utterances[0].get("start_ms") or 0),
        "end_ms": int(utterances[0].get("end_ms") or 0),
        "speaker_label": str(utterances[0].get("speaker_label") or "Speaker 1"),
        "text": str(utterances[0].get("text") or "").strip(),
    }
    for u in utterances[1:]:
        sm = int(u.get("start_ms") or 0)
        em = int(u.get("end_ms") or sm)
        spk = str(u.get("speaker_label") or "")
        tx = str(u.get("text") or "").strip()
        if not tx:
            continue
        if spk == cur["speaker_label"]:
            cur["text"] = f'{cur["text"]} {tx}'.strip()
            cur["end_ms"] = max(int(cur["end_ms"]), em)
            cur["start_ms"] = min(int(cur["start_ms"]), sm)
        else:
            if cur.get("text"):
                out.append(cur)
            cur = {"start_ms": sm, "end_ms": em, "speaker_label": spk, "text": tx}
    if cur.get("text"):
        out.append(cur)
    return out


# Backwards-compatible name for callers
def merge_adjacent_diarization_utterances(
    utterances: List[Dict[str, Any]],
    max_gap_ms: Optional[int] = None,
) -> List[Dict[str, Any]]:
    del max_gap_ms  # unused: merging is speaker-identity only
    return merge_consecutive_same_speaker_utterances(utterances)


def align_whisper_segments_with_pyannote(
    audio_file_path: str,
    whisper_segments: List[Dict[str, Any]],
    speaker_count_hint: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """
    Run pyannote on the waveform, then build one transcript block per continuous
    diarization region (voice cluster timeline). Whisper text is grouped into each
    region by maximal time overlap with that region — not by pauses between words.
    """
    if not pyannote_diarization_available():
        return None
    pipeline = _load_pipeline()
    if pipeline is None:
        return None
    src = Path(audio_file_path)
    if not src.is_file():
        return None

    with tempfile.TemporaryDirectory(prefix="osint_pyannote_") as td:
        wav = Path(td) / "diar_input.wav"
        if not _ffmpeg_to_wav_16k_mono(src, wav):
            return None
        hints: Dict[str, int] = {}
        if speaker_count_hint is not None and speaker_count_hint > 0:
            lo = max(1, min(speaker_count_hint, 12))
            hints["min_speakers"] = lo
            hints["max_speakers"] = max(lo, min(speaker_count_hint + 2, 12))
        try:
            diarization = pipeline(str(wav), **hints)
        except TypeError:
            # Older pipeline without min/max_speakers
            diarization = pipeline(str(wav))
        except Exception as e:
            logger.exception("pyannote inference failed: %s", e)
            return None

    turns = _annotation_to_turns(diarization)
    if not turns:
        logger.warning("pyannote returned no speech turns")
        return None

    merged_turns = _merge_consecutive_turns_same_speaker(turns)
    utterances = _utterances_from_diarization_turns_and_whisper(merged_turns, whisper_segments)
    if not utterances:
        return None
    utterances = merge_consecutive_same_speaker_utterances(utterances)

    plain = "\n\n".join(
        f'{u["speaker_label"]}: {u["text"]}'.strip() for u in utterances if u.get("text")
    )
    return {
        "utterances": utterances,
        "plain_text": plain,
        "diarization_backend": "pyannote-whisper-align",
    }
