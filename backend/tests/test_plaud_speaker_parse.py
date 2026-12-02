"""Unit tests for Plaud speaker label parsing / name matching / first-name disambiguation."""

from uuid import uuid4

from app.services.plaud_speaker_identity import (
    build_name_index,
    build_recording_context,
    contacts_sharing_first_name,
    extract_person_names_from_text,
    extract_speaker_mention_hints,
    is_generic_speaker_label,
    match_speakers_by_name,
    parse_plaud_speaker_label,
    _deterministic_first_name_pick,
    _is_first_name_only,
)


class _C:
    def __init__(self, id, first, last, profile=None, email=None, notes=None):
        self.id = id
        self.first_name = first
        self.last_name = last
        self.profile_data = profile
        self.email = email
        self.notes = notes


def test_parse_role_suffix():
    p = parse_plaud_speaker_label("Alberto Ravagni CEO Net zero hub")
    assert p["is_generic"] is False
    assert p["person_name"] == "Alberto Ravagni"
    assert "CEO" in p["role_org"]
    assert p["first_name"] == "Alberto"
    assert p["last_name"] == "Ravagni"


def test_generic_speaker():
    assert is_generic_speaker_label("Speaker 1")
    assert parse_plaud_speaker_label("Speaker 2")["is_generic"] is True


def test_match_prefix_against_contact():
    contacts = [_C("c1", "Alberto", "Ravagni")]
    idx = build_name_index(contacts)
    diarized = {
        "utterances": [
            {"speaker_label": "Alberto Ravagni CEO Net zero hub", "text": "ciao"},
            {"speaker_label": "Speaker 1", "text": "ok"},
        ]
    }
    m = match_speakers_by_name(diarized, idx)
    assert m["Alberto Ravagni CEO Net zero hub"] == "c1"
    assert "Speaker 1" not in m


def test_ambiguous_first_name_not_indexed():
    contacts = [
        _C("c1", "Alberto", "Ravagni"),
        _C("c2", "Alberto", "Rossi"),
    ]
    idx = build_name_index(contacts)
    assert "alberto" not in idx
    assert "alberto ravagni" in idx
    assert "alberto rossi" in idx


def test_unique_first_name_is_indexed():
    contacts = [_C("c1", "Alberto", "Ravagni"), _C("c2", "Marco", "Bianchi")]
    idx = build_name_index(contacts)
    assert idx.get("alberto") == "c1"


def test_first_name_only_label_does_not_substring_match_homonyms():
    """Regression: 'Alberto' must not randomly match longest 'Alberto …' contact."""
    contacts = [
        _C("c1", "Alberto", "Ravagni"),
        _C("c2", "Alberto", "Rossi"),
    ]
    idx = build_name_index(contacts)
    diarized = {
        "utterances": [
            {"speaker_label": "Alberto", "text": "ciao"},
        ]
    }
    m = match_speakers_by_name(diarized, idx)
    assert "Alberto" not in m


def test_is_first_name_only():
    assert _is_first_name_only("Alberto") is True
    assert _is_first_name_only("Alberto Ravagni") is False


def test_contacts_sharing_first_name():
    contacts = [
        _C("c1", "Alberto", "Ravagni"),
        _C("c2", "Alberto", "Rossi"),
        _C("c3", "Marco", "Bianchi"),
    ]
    shared = contacts_sharing_first_name(contacts, "Alberto")
    assert {c.id for c in shared} == {"c1", "c2"}


def test_deterministic_pick_by_surname_in_context():
    candidates = [
        _C("c1", "Alberto", "Ravagni"),
        _C("c2", "Alberto", "Rossi"),
    ]
    ctx = {
        "title": "Call Net Zero",
        "summary": "Discussione con Ravagni sul progetto",
        "transcript_excerpt": "grazie Ravagni per il supporto",
        "other_participants": [],
        "org_cues": [],
    }
    picked = _deterministic_first_name_pick(
        first_name="alberto", candidates=candidates, recording_ctx=ctx
    )
    assert picked is not None
    assert picked.id == "c1"


def test_deterministic_abstain_when_no_unique_signal():
    candidates = [
        _C("c1", "Alberto", "Ravagni"),
        _C("c2", "Alberto", "Rossi"),
    ]
    ctx = {
        "title": "Call generica",
        "summary": "Parliamo di Alberto",
        "transcript_excerpt": "ciao Alberto come stai",
        "other_participants": [],
        "org_cues": [],
    }
    picked = _deterministic_first_name_pick(
        first_name="alberto", candidates=candidates, recording_ctx=ctx
    )
    assert picked is None


def test_deterministic_pick_by_email_domain_org():
    candidates = [
        _C(
            "c1",
            "Alberto",
            "Ravagni",
            profile={"plaud_identity": {"role_org": "CEO Net zero hub"}},
        ),
        _C("c2", "Alberto", "Rossi", email="alberto.rossi@fincantieri.com"),
    ]
    ctx = {
        "title": "Fincantieri sync",
        "summary": "email_domain unused — company name in text",
        "transcript_excerpt": "meeting con fincantieri.com team",
        "other_participants": [],
        "org_cues": ["azienda Fincantieri"],
    }
    # email domain cue on contact: email_domain:fincantieri.com should hit blob
    picked = _deterministic_first_name_pick(
        first_name="alberto", candidates=candidates, recording_ctx=ctx
    )
    # Org cue "net zero" not in blob; email domain fincantieri.com IS in transcript
    assert picked is not None
    assert picked.id == "c2"


def test_extract_names_and_partecipanti():
    text = "Mi chiamo Luca Bianchi e lavoro qui."
    names = extract_person_names_from_text(text)
    assert any("Luca" in n for n in names)
    hints = extract_speaker_mention_hints(
        {
            "utterances": [
                {"speaker_label": "Speaker 1", "text": "Mi chiamo Marco Verdi"},
            ],
            "plain_text": "",
        },
        extra_text="> Partecipanti: Anna Rossi, Paolo Neri",
    )
    assert any("Marco" in n for n in (hints.get("Speaker 1") or []))
    assert any("Anna Rossi" == n or "Anna" in n for n in (hints.get("__global__") or []))


def test_build_recording_context():
    c1 = _C(str(uuid4()), "Marco", "Verdi")
    ctx = build_recording_context(
        diarized={"plain_text": "Discussione progetto Padova"},
        extra_text="Summary about Net zero hub",
        meeting_title="Kickoff",
        speaker_map={"Speaker 1": str(c1.id)},
        contacts=[c1],
    )
    assert ctx["title"] == "Kickoff"
    assert "Marco Verdi" in ctx["other_participants"]
    assert "Padova" in ctx["transcript_excerpt"]


def test_rejects_italian_phrase_false_positive_names():
    from app.services.plaud_speaker_identity import _looks_like_person_name

    assert _looks_like_person_name("Società Separate") is False
    assert _looks_like_person_name("Di Settore Non") is False
    assert _looks_like_person_name("Un Mercato Molto") is False
    assert _looks_like_person_name("Due Milioni") is False
    assert _looks_like_person_name("Anna Rossi") is True
    assert _looks_like_person_name("Marco Verdi") is True


def test_solo_detection_generic_speaker_only():
    from app.services.plaud_speaker_identity import (
        apply_solo_self_speaker_map,
        is_solo_or_self_only_meeting,
    )

    diarized = {
        "utterances": [
            {"speaker_label": "Speaker 1", "text": "Promemoria: chiamare il commercialista"},
            {"speaker_label": "Speaker 1", "text": "Poi preparare la call di Padova"},
        ]
    }
    solo, reason = is_solo_or_self_only_meeting(
        diarized=diarized,
        self_contact_id="self-1",
        user_full_name="Luca Bianchi",
    )
    assert solo is True
    assert reason == "single_generic_speaker"
    smap = apply_solo_self_speaker_map(
        diarized=diarized, self_contact_id="self-1", existing_map={"__mention__x": "other"}
    )
    assert smap == {"Speaker 1": "self-1"}


def test_solo_detection_rejects_single_external_named():
    from app.services.plaud_speaker_identity import is_solo_or_self_only_meeting

    diarized = {
        "utterances": [
            {"speaker_label": "Alberto Ravagni", "text": "Parliamo del progetto"},
        ]
    }
    solo, reason = is_solo_or_self_only_meeting(
        diarized=diarized,
        self_contact_id="self-1",
        user_full_name="Luca Bianchi",
    )
    assert solo is False
    assert reason == ""


def test_solo_detection_all_mapped_to_self():
    from app.services.plaud_speaker_identity import is_solo_or_self_only_meeting

    diarized = {
        "utterances": [
            {"speaker_label": "Speaker 1", "text": "a"},
            {"speaker_label": "Speaker 2", "text": "b"},
        ]
    }
    solo, reason = is_solo_or_self_only_meeting(
        diarized=diarized,
        speaker_contact_map={"Speaker 1": "self-1", "Speaker 2": "self-1"},
        self_contact_id="self-1",
        user_full_name="Luca Bianchi",
    )
    assert solo is True
    assert reason == "all_speakers_self"
