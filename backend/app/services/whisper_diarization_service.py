"""
Run the whisper-diarization pipeline (external repo) and parse SRT into structured utterances.

Upstream: https://github.com/MahmoudAshraf97/whisper-diarization
Requires WHISPER_DIARIZATION_ROOT pointing at a clone with dependencies installed
(see repo README: ffmpeg, cython, pip install -c constraints.txt -r requirements.txt).
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

_SRT_TIME_RE = re.compile(
    r"^(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,.]\d{3})\s*$",
    re.MULTILINE,
)
_SPEAKER_PREFIX_RE = re.compile(r"^(Speaker\s+\d+)\s*:\s*(.*)$", re.DOTALL)


def _srt_timestamp_to_ms(ts: str) -> int:
    ts = ts.strip().replace(".", ",")
    h, m, s_ms = ts.split(":")
    s, ms = s_ms.split(",")
    return int(h) * 3_600_000 + int(m) * 60_000 + int(s) * 1_000 + int(ms)


def parse_whisper_diarization_srt(content: str) -> list[dict[str, Any]]:
    """Parse SRT written by whisper-diarization helpers.write_srt into utterance dicts."""
    text = content.replace("\r\n", "\n").strip()
    if not text:
        return []

    blocks = re.split(r"\n\s*\n", text)
    utterances: list[dict[str, Any]] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        if len(lines) < 3:
            continue
        time_line = lines[1]
        body = "\n".join(lines[2:]).strip()
        m = _SRT_TIME_RE.match(time_line)
        if not m:
            continue
        start_ms = _srt_timestamp_to_ms(m.group(1))
        end_ms = _srt_timestamp_to_ms(m.group(2))
        speaker_label = "Speaker"
        line_text = body
        sm = _SPEAKER_PREFIX_RE.match(body)
        if sm:
            speaker_label = sm.group(1).strip()
            line_text = sm.group(2).strip()
        utterances.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "speaker_label": speaker_label,
                "text": line_text,
            }
        )
    return utterances


def _diarization_configured() -> bool:
    root = (settings.WHISPER_DIARIZATION_ROOT or "").strip()
    if not root:
        return False
    p = Path(root) / "diarize.py"
    return p.is_file()


def run_whisper_diarization(
    audio_file_path: str,
    language: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """
    Execute diarize.py on a copy of the audio file inside a disposable work directory.

    Returns:
      {
        "utterances": [...],
        "plain_text": str,
        "diarization_backend": "whisper-diarization",
      }
    or None if not configured / failure.
    """
    if not _diarization_configured():
        return None

    src = Path(audio_file_path)
    if not src.is_file():
        logger.error("whisper-diarization: audio file missing: %s", audio_file_path)
        return None

    root = Path(settings.WHISPER_DIARIZATION_ROOT).resolve()
    diarize_py = root / "diarize.py"
    py_exe = (settings.WHISPER_DIARIZATION_PYTHON or "").strip() or sys.executable
    work_parent = root / "_osint_diar_work"
    work_id = str(uuid.uuid4())
    work_dir = work_parent / work_id
    try:
        work_dir.mkdir(parents=True, exist_ok=True)
        ext = src.suffix or ".webm"
        audio_in = work_dir / f"input{ext}"
        shutil.copy2(src, audio_in)

        cmd: list[str] = [
            py_exe,
            str(diarize_py),
            "-a",
            str(audio_in),
            "--device",
            (settings.WHISPER_DIARIZATION_DEVICE or "cpu").strip(),
            "--whisper-model",
            (settings.WHISPER_MODEL or "base").strip(),
            "--batch-size",
            str(int(settings.WHISPER_DIARIZATION_BATCH_SIZE)),
            "--diarizer",
            (settings.WHISPER_DIARIZER or "sortformer").strip(),
        ]
        lang = (language or "").strip() or (settings.WHISPER_LANGUAGE or "").strip()
        if lang:
            cmd.extend(["--language", lang])
        if settings.WHISPER_DIARIZATION_NO_STEM:
            cmd.append("--no-stem")

        timeout = max(60, int(settings.WHISPER_DIARIZATION_TIMEOUT_SEC))
        logger.info("Starting whisper-diarization (timeout=%ss): %s", timeout, " ".join(cmd[:6]) + " ...")

        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            logger.error(
                "whisper-diarization failed rc=%s stderr=%s stdout=%s",
                proc.returncode,
                (proc.stderr or "")[-4000:],
                (proc.stdout or "")[-2000:],
            )
            return None

        srt_path = work_dir / f"input.srt"
        txt_path = work_dir / "input.txt"
        if not srt_path.is_file():
            logger.error("whisper-diarization: expected SRT missing: %s", srt_path)
            return None

        srt_body = srt_path.read_text(encoding="utf-8-sig", errors="replace")
        utterances = parse_whisper_diarization_srt(srt_body)
        plain = ""
        if txt_path.is_file():
            plain = txt_path.read_text(encoding="utf-8-sig", errors="replace").strip()
        if not plain and utterances:
            plain = "\n\n".join(
                f'{u["speaker_label"]}: {u["text"]}'.strip() for u in utterances if u.get("text")
            )

        return {
            "utterances": utterances,
            "plain_text": plain,
            "diarization_backend": "whisper-diarization",
        }
    except subprocess.TimeoutExpired:
        logger.error("whisper-diarization timed out after %s s", settings.WHISPER_DIARIZATION_TIMEOUT_SEC)
        return None
    except Exception as e:
        logger.exception("whisper-diarization error: %s", e)
        return None
    finally:
        try:
            shutil.rmtree(work_dir, ignore_errors=True)
        except Exception:
            pass
