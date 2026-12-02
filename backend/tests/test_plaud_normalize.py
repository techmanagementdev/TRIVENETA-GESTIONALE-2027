"""Unit tests for Plaud transcript normalization (no network)."""

from app.services.plaud_transcription_service import normalize_plaud_transcription_payload


def test_normalize_plaud_results_seconds():
    payload = {
        "transcription_id": "task_exec_test",
        "status": "SUCCESS",
        "data": {
            "text": "Hello world",
            "language": "en",
            "duration": 10,
            "results": [
                {"start": 0, "end": 1.5, "text": "Hello", "speaker_id": "Speaker 1"},
                {"start": 1.5, "end": 3.0, "text": "world", "speaker_id": "Speaker 2"},
            ],
            "speaker_embeddings": {
                "Speaker 1": [0.1, 0.2, 0.3],
                "Speaker 2": [0.9, 0.8, 0.7],
            },
        },
    }
    out = normalize_plaud_transcription_payload(payload)
    assert out["diarization_backend"] == "plaud"
    assert len(out["utterances"]) == 2
    assert out["utterances"][0]["start_ms"] == 0
    assert out["utterances"][0]["end_ms"] == 1500
    assert out["utterances"][0]["speaker_label"] == "Speaker 1"
    assert out["speaker_embeddings"]["Speaker 1"] == [0.1, 0.2, 0.3]


def test_normalize_account_ms_segments():
    payload = {
        "data": {
            "segments": [
                {
                    "start_ms": 1000,
                    "end_ms": 2500,
                    "text": "Ciao",
                    "speaker": "Mario Rossi",
                }
            ]
        }
    }
    out = normalize_plaud_transcription_payload(payload)
    assert out["utterances"][0]["start_ms"] == 1000
    assert out["utterances"][0]["end_ms"] == 2500
    assert out["utterances"][0]["speaker_label"] == "Mario Rossi"
