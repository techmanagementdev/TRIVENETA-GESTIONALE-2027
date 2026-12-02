"""Unit tests for Plaud diarization failure detection and retry-without-diarization."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.services.plaud_client import (
    PlaudTranscriptionError,
    is_plaud_diarization_failure,
)
from app.services.plaud_transcription_service import transcribe_with_plaud


def _diarization_failure_body(transcription_id: str = "task_exec_fail") -> dict:
    return {
        "transcription_id": transcription_id,
        "status": "FAILURE",
        "data": {"error": "speaker diarization failed"},
    }


def test_plaud_transcription_error_user_message_italian_diarization():
    err = PlaudTranscriptionError(status="FAILURE", body=_diarization_failure_body())
    msg = err.user_message()
    assert "diarizzazione" in msg.lower() or "parlanti" in msg.lower()
    assert "body=" not in msg
    assert "transcription_id" not in msg


def test_plaud_transcription_error_user_message_generic():
    err = PlaudTranscriptionError(
        status="FAILURE",
        body={"transcription_id": "x", "status": "FAILURE", "data": {"error": "timeout"}},
    )
    assert err.user_message() == "Trascrizione Plaud non riuscita: timeout"
    assert "body=" not in str(err)


def test_is_plaud_diarization_failure_structured():
    err = PlaudTranscriptionError(status="FAILURE", body=_diarization_failure_body())
    assert is_plaud_diarization_failure(err) is True


def test_is_plaud_diarization_failure_legacy_string():
    legacy = RuntimeError(
        "Plaud transcription failed: status=FAILURE "
        "body={'transcription_id': 't', 'status': 'FAILURE', "
        "'data': {'error': 'speaker diarization failed'}}"
    )
    assert is_plaud_diarization_failure(legacy) is True


def test_is_plaud_diarization_failure_unrelated():
    err = PlaudTranscriptionError(
        status="FAILURE",
        body={"status": "FAILURE", "data": {"error": "quota exceeded"}},
    )
    assert is_plaud_diarization_failure(err) is False
    assert is_plaud_diarization_failure(RuntimeError("network timeout")) is False


@pytest.mark.asyncio
async def test_transcribe_with_plaud_retries_without_diarization():
    success_payload = {
        "transcription_id": "task_ok",
        "status": "SUCCESS",
        "data": {
            "text": "Ciao mondo",
            "language": "it",
            "duration": 5,
            "results": [
                {"start": 0, "end": 2.0, "text": "Ciao mondo", "speaker_id": "0"},
            ],
        },
    }
    diar_err = PlaudTranscriptionError(status="FAILURE", body=_diarization_failure_body())

    submit = AsyncMock(side_effect=["tid_with_diar", "tid_no_diar"])
    poll = AsyncMock(side_effect=[diar_err, success_payload])

    with (
        patch(
            "app.services.plaud_transcription_service.plaud_embedded_configured",
            return_value=True,
        ),
        patch(
            "app.services.plaud_transcription_service.check_api_host_reachable",
            new=AsyncMock(return_value=(True, None)),
        ),
        patch(
            "app.services.plaud_transcription_service.upload_audio_file",
            new=AsyncMock(return_value=("https://cdn.example/audio.mp3", "file_1")),
        ),
        patch(
            "app.services.plaud_transcription_service.submit_transcription",
            new=submit,
        ),
        patch(
            "app.services.plaud_transcription_service.poll_transcription",
            new=poll,
        ),
        patch(
            "app.services.plaud_transcription_service.settings"
        ) as mock_settings,
    ):
        mock_settings.PLAUD_TRANSCRIBE_LANGUAGE = "it"
        mock_settings.PLAUD_DIARIZATION_ENABLED = True
        mock_settings.PLAUD_RETURN_EMBEDDING = True
        mock_settings.PLAUD_TRANSCRIBE_MODEL = "plaud-fast-whisper"
        mock_settings.PLAUD_POLL_TIMEOUT_SEC = 120

        plain, summary, diarized, spk_map = await transcribe_with_plaud(
            "/tmp/fake.mp3",
            user_id="user-1",
        )

    assert plain == "Ciao mondo"
    assert "diarization=False" in summary
    assert diarized["diarization_backend"] == "plaud_no_diarization"
    assert diarized.get("plaud", {}).get("diarization_disabled") is True
    assert spk_map == {}
    assert submit.await_count == 2
    assert submit.await_args_list[0].kwargs.get("diarization") is True
    assert submit.await_args_list[1].kwargs.get("diarization") is False
    assert poll.await_count == 2


@pytest.mark.asyncio
async def test_transcribe_with_plaud_does_not_retry_unrelated_failure():
    err = PlaudTranscriptionError(
        status="FAILURE",
        body={"status": "FAILURE", "data": {"error": "quota exceeded"}},
    )
    submit = AsyncMock(return_value="tid_1")
    poll = AsyncMock(side_effect=err)

    with (
        patch(
            "app.services.plaud_transcription_service.plaud_embedded_configured",
            return_value=True,
        ),
        patch(
            "app.services.plaud_transcription_service.check_api_host_reachable",
            new=AsyncMock(return_value=(True, None)),
        ),
        patch(
            "app.services.plaud_transcription_service.upload_audio_file",
            new=AsyncMock(return_value=("https://cdn.example/audio.mp3", "file_1")),
        ),
        patch(
            "app.services.plaud_transcription_service.submit_transcription",
            new=submit,
        ),
        patch(
            "app.services.plaud_transcription_service.poll_transcription",
            new=poll,
        ),
        patch(
            "app.services.plaud_transcription_service.settings"
        ) as mock_settings,
    ):
        mock_settings.PLAUD_TRANSCRIBE_LANGUAGE = "it"
        mock_settings.PLAUD_DIARIZATION_ENABLED = True
        mock_settings.PLAUD_RETURN_EMBEDDING = True
        mock_settings.PLAUD_TRANSCRIBE_MODEL = "plaud-fast-whisper"
        mock_settings.PLAUD_POLL_TIMEOUT_SEC = 120

        with pytest.raises(PlaudTranscriptionError) as ei:
            await transcribe_with_plaud("/tmp/fake.mp3", user_id="user-1")

    assert "quota exceeded" in ei.value.user_message()
    assert submit.await_count == 1
    assert poll.await_count == 1
