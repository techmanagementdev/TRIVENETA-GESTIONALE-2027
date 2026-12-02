"""Unit tests for Area Personale helpers (no DB / network)."""

from app.services.personal_area_service import (
    _deterministic_meeting_insight,
    _extract_strengths_gaps,
    _merge_evidence_items,
    empty_personal_area,
    normalize_personal_area,
    resolve_self_per_person,
)


def test_empty_personal_area_has_default_goal_and_steps():
    area = empty_personal_area()
    assert area["version"] == 1
    assert area["setup_needed"] is True
    assert len(area["goals"]) == 1
    assert len(area["goals"][0]["steps"]) == 5
    assert area["goals"][0]["steps"][0]["status"] == "current"


def test_normalize_preserves_self_contact():
    area = normalize_personal_area({"self_contact_id": "abc-123", "goals": []})
    assert area["self_contact_id"] == "abc-123"
    assert len(area["goals"]) == 1  # restored default
    assert area["setup_needed"] is False  # linked voice
    assert area["personal_links"] == []


def test_normalize_personal_links():
    from app.services.personal_area_service import normalize_personal_links

    links = normalize_personal_links(
        ["https://linkedin.com/in/x", "linkedin.com/in/x", "not a url", "https://a.com/"]
    )
    assert links == ["https://linkedin.com/in/x", "https://a.com"]
    from_text = normalize_personal_links("https://a.com\nhttps://b.com,foo")
    assert from_text == ["https://a.com", "https://b.com"]


def test_unenriched_detects_placeholder_and_sparse():
    from app.services.personal_area_service import is_personal_area_unenriched

    assert is_personal_area_unenriched({}) is True
    assert is_personal_area_unenriched(
        {
            "snapshot": {
                "updated_at": "2026-01-01T00:00:00+00:00",
                "meetings_count": 1,
                "strengths": [],
                "gaps": [],
                "situazione": "Ultimo talk ratio ~100%. Identificato come speaker (solo_synthetic).",
            }
        }
    ) is True
    assert is_personal_area_unenriched(
        {
            "snapshot": {
                "updated_at": "2026-01-01T00:00:00+00:00",
                "meetings_count": 3,
                "strengths": [{"text": "Chiaro", "meeting_ids": ["m1"]}],
                "gaps": [],
                "situazione": "Aggregati 3 incontri.",
            }
        }
    ) is False


def test_personal_links_out_of_sync():
    from app.services.personal_area_service import personal_links_out_of_sync

    # Legacy snapshot with links → needs catch-up
    assert personal_links_out_of_sync(
        {
            "personal_links": ["https://a.com"],
            "snapshot": {
                "updated_at": "2026-01-01T00:00:00+00:00",
                "meetings_count": 2,
                "strengths": [{"text": "x", "meeting_ids": ["m1"]}],
                "gaps": [],
                "situazione": "ok",
            },
        }
    ) is True
    # Fingerprint matches → in sync
    assert personal_links_out_of_sync(
        {
            "personal_links": ["https://a.com"],
            "snapshot": {
                "updated_at": "2026-01-01T00:00:00+00:00",
                "meetings_count": 2,
                "strengths": [{"text": "x", "meeting_ids": ["m1"]}],
                "gaps": [],
                "situazione": "ok",
                "personal_links_fingerprint": "https://a.com",
            },
        }
    ) is False
    # Links changed after last apply
    assert personal_links_out_of_sync(
        {
            "personal_links": ["https://a.com", "https://b.com"],
            "snapshot": {
                "updated_at": "2026-01-01T00:00:00+00:00",
                "meetings_count": 2,
                "strengths": [{"text": "x", "meeting_ids": ["m1"]}],
                "gaps": [],
                "situazione": "ok",
                "personal_links_fingerprint": "https://a.com",
            },
        }
    ) is True
    # No links, no fingerprint → not out of sync
    assert personal_links_out_of_sync({}) is False


def test_should_attempt_lazy_enrich_cooldown():
    from datetime import datetime, timezone

    from app.services.personal_area_service import should_attempt_lazy_enrich

    enriched = {
        "snapshot": {
            "updated_at": "2026-01-01T00:00:00+00:00",
            "meetings_count": 3,
            "strengths": [{"text": "Chiaro", "meeting_ids": ["m1"]}],
            "gaps": [],
            "situazione": "Aggregati 3 incontri.",
        }
    }
    assert should_attempt_lazy_enrich(enriched) is False
    assert should_attempt_lazy_enrich({}) is True
    recent = {
        "lazy_enrich_attempted_at": datetime.now(timezone.utc).isoformat(),
        "snapshot": {"updated_at": None, "meetings_count": 0},
    }
    assert should_attempt_lazy_enrich(recent) is False


def test_resolve_self_by_contact_map():
    analysis = {
        "per_person": [
            {"speaker_label": "Speaker 1", "display_name": "Mario", "share_percent": 40},
            {"speaker_label": "Speaker 2", "display_name": "Anna", "share_percent": 60},
        ]
    }
    entry, reason = resolve_self_per_person(
        analysis=analysis,
        speaker_contact_map={"Speaker 1": "cid-me"},
        personal_area={"self_contact_id": "cid-me", "self_speaker_labels": {}},
        user_full_name="Mario Rossi",
    )
    assert entry is not None
    assert entry["speaker_label"] == "Speaker 1"
    assert reason == "self_contact_map"


def test_resolve_self_by_full_name():
    analysis = {
        "per_person": [
            {"speaker_label": "Speaker 1", "display_name": "Luca Bianchi", "share_percent": 33},
        ]
    }
    entry, reason = resolve_self_per_person(
        analysis=analysis,
        speaker_contact_map={},
        personal_area={"self_contact_id": None, "self_speaker_labels": {}},
        user_full_name="Luca Bianchi",
    )
    assert entry is not None
    assert reason == "full_name"


def test_resolve_self_by_meeting_label():
    analysis = {
        "per_person": [
            {"speaker_label": "Speaker 2", "display_name": "Host", "share_percent": 50},
        ]
    }
    entry, reason = resolve_self_per_person(
        analysis=analysis,
        speaker_contact_map={},
        personal_area={
            "self_contact_id": None,
            "self_speaker_labels": {"mid-1": "Speaker 2"},
        },
        user_full_name=None,
        meeting_id="mid-1",
    )
    assert entry is not None
    assert reason == "self_speaker_label"


def test_resolve_self_unresolved():
    entry, reason = resolve_self_per_person(
        analysis={"per_person": [{"speaker_label": "Speaker 1", "display_name": "X"}]},
        speaker_contact_map={},
        personal_area={"self_contact_id": None, "self_speaker_labels": {}},
        user_full_name="Someone Else",
    )
    assert entry is None
    assert reason is None


def test_resolve_self_solo_single_speaker():
    entry, reason = resolve_self_per_person(
        analysis={
            "per_person": [
                {"speaker_label": "Speaker 1", "display_name": "Host", "share_percent": 100},
            ]
        },
        speaker_contact_map={"Speaker 1": "cid-me"},
        personal_area={"self_contact_id": "cid-me", "self_speaker_labels": {}},
        user_full_name="EMI",
        solo_or_self_only=True,
    )
    assert entry is not None
    assert reason in {"self_contact_map", "solo_single_speaker"}


def test_resolve_self_solo_synthetic_when_no_per_person():
    entry, reason = resolve_self_per_person(
        analysis={"per_person": []},
        speaker_contact_map={"Speaker 1": "cid-me"},
        personal_area={"self_contact_id": "cid-me", "self_speaker_labels": {}},
        user_full_name="EMI",
        solo_or_self_only=True,
    )
    assert entry is not None
    assert reason == "solo_synthetic"
    assert entry.get("share_percent") == 100.0


def test_resolve_self_by_speaker_label_name():
    analysis = {
        "per_person": [
            {"speaker_label": "Luca Bianchi", "display_name": "Speaker 1", "share_percent": 40},
            {"speaker_label": "Speaker 2", "display_name": "Anna", "share_percent": 60},
        ]
    }
    entry, reason = resolve_self_per_person(
        analysis=analysis,
        speaker_contact_map={},
        personal_area={"self_contact_id": None, "self_speaker_labels": {}},
        user_full_name="Luca Bianchi",
    )
    assert entry is not None
    assert entry["speaker_label"] == "Luca Bianchi"
    assert reason == "full_name"


def test_split_account_name_and_strip_setup_steps():
    from app.services.personal_area_service import _split_account_name, _strip_setup_next_steps, empty_personal_area

    assert _split_account_name("Luca Bazzanella") == ("Luca", "Bazzanella")
    assert _split_account_name(None, "luca.b@example.com")[0].lower().startswith("luca")
    area = empty_personal_area()
    assert any("Collega la tua voce" in (s.get("text") or "") for s in area["next_steps"])
    area["self_contact_id"] = "cid"
    _strip_setup_next_steps(area)
    assert not any("collega la tua voce" in (s.get("text") or "").lower() for s in area["next_steps"])


def test_apply_self_name_to_speaker_map():
    from app.services.plaud_speaker_identity import apply_self_name_to_speaker_map

    diarized = {
        "utterances": [
            {"speaker_label": "Luca Bazzanella", "text": "ciao"},
            {"speaker_label": "Speaker 2", "text": "hello"},
        ]
    }
    out = apply_self_name_to_speaker_map(
        diarized=diarized,
        speaker_map={"Speaker 2": "other"},
        self_contact_id="self-1",
        user_full_name="Luca Bazzanella",
    )
    assert out["Luca Bazzanella"] == "self-1"
    assert out["Speaker 2"] == "other"


def test_deterministic_insight_and_strengths():
    entry = {
        "share_percent": 62,
        "topics": ["budget", "timeline"],
        "style_behavior": ["Chiaro e strutturato", "Interrompe spesso"],
        "influence": "leads",
        "decision_making_style": "analitico",
    }
    strengths, gaps = _extract_strengths_gaps(entry, "m1")
    assert any("Chiaro" in s["text"] for s in strengths)
    assert any("Interrompe" in g["text"] for g in gaps)
    insight = _deterministic_meeting_insight(
        entry=entry,
        meeting_title="Kickoff",
        meeting_id="m1",
        prev_insight=None,
    )
    assert "62%" in insight["delta"]
    assert 1 <= len(insight["next_actions"]) <= 3
    merged = _merge_evidence_items(strengths + strengths)
    assert len(merged) <= len(strengths)
