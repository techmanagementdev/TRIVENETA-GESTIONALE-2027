"""Unit tests for project chatbot preset resolution and strategic context helpers."""

from datetime import date, datetime, timezone
from types import SimpleNamespace

from app.routers.chatbot import (
    _PRESET_MSG,
    _SYS_MAP,
    _contact_name,
    _format_open_task,
    _is_overdue,
    _signal_rank,
    _task_due_date,
    resolve_preset,
)

# UI advertises exactly these two; ai_advisor stays for legacy resolve only.
_UI_PRESETS = ("market_insight", "win_faster")
_LEGACY_PRESET = "ai_advisor"


def test_resolve_preset_explicit_keys():
    for key in (*_UI_PRESETS, _LEGACY_PRESET):
        assert resolve_preset(key, "ignored") == key
        assert key in _PRESET_MSG
        assert key in _SYS_MAP


def test_resolve_preset_button_labels():
    assert resolve_preset(None, "Analisi di mercato") == "market_insight"
    assert resolve_preset(None, "Come vincere più in fretta?") == "win_faster"
    assert resolve_preset(None, "Come vincere più in fretta") == "win_faster"
    # Legacy labels still resolve
    assert resolve_preset(None, "Come accelerare") == "win_faster"
    assert resolve_preset(None, "Analisi progetto") == "ai_advisor"


def test_resolve_preset_legacy_embedded_prompts():
    assert resolve_preset(
        None,
        "Sei un project manager senior. ... Prossimo obiettivo: ...",
    ) == "ai_advisor"
    assert resolve_preset(
        None,
        "Sei un consulente strategico. ... vantaggi competitivi ...",
    ) == "market_insight"
    assert resolve_preset(
        None,
        "specializzato nell'accelerazione dei progetti. Impatto stimato: 3 giorni",
    ) == "win_faster"


def test_resolve_preset_empty():
    assert resolve_preset(None, None) == ""
    assert resolve_preset("unknown", "ciao") == ""


def test_task_due_and_overdue():
    today = date(2026, 7, 25)
    overdue = SimpleNamespace(status="todo", end_date=date(2026, 7, 1), due_datetime=None)
    open_future = SimpleNamespace(status="todo", end_date=date(2026, 8, 1), due_datetime=None)
    done = SimpleNamespace(status="done", end_date=date(2026, 7, 1), due_datetime=None)
    from_dt = SimpleNamespace(
        status="todo",
        end_date=None,
        due_datetime=datetime(2026, 7, 20, tzinfo=timezone.utc),
    )

    assert _task_due_date(overdue) == date(2026, 7, 1)
    assert _is_overdue(overdue, today) is True
    assert _is_overdue(open_future, today) is False
    assert _is_overdue(done, today) is False
    assert _task_due_date(from_dt) == date(2026, 7, 20)
    assert _is_overdue(from_dt, today) is True


def test_signal_rank_prioritizes_overdue_and_in_progress():
    today = date(2026, 7, 25)
    overdue = SimpleNamespace(
        status="todo", priority="media", end_date=date(2026, 7, 1),
        due_datetime=None, planned_progress=0, actual_progress=0,
    )
    in_prog = SimpleNamespace(
        status="in_progress", priority="bassa", end_date=None,
        due_datetime=None, planned_progress=0, actual_progress=0,
    )
    todo = SimpleNamespace(
        status="todo", priority="media", end_date=None,
        due_datetime=None, planned_progress=0, actual_progress=0,
    )
    assert _signal_rank(overdue, today) < _signal_rank(in_prog, today) < _signal_rank(todo, today)


def test_format_open_task_includes_phase_and_note():
    today = date(2026, 7, 25)
    t = SimpleNamespace(
        status="todo",
        name="Feedback cliente",
        priority="alta",
        end_date=date(2026, 7, 20),
        due_datetime=None,
        planned_progress=80,
        actual_progress=20,
        note="Aspetta risposta CDA",
        description="",
    )
    line = _format_open_task(t, "TN Sviluppo 80k", "Mario Rossi", today)
    assert "Feedback cliente" in line
    assert "fase:TN Sviluppo 80k" in line
    assert "SCADUTO:2026-07-20" in line
    assert "owner:Mario Rossi" in line
    assert "Aspetta risposta CDA" in line
    assert "progresso:20/80%" in line


def test_contact_name():
    assert _contact_name(None) == ""
    assert _contact_name(SimpleNamespace(first_name="Ada", last_name="Lovelace")) == "Ada Lovelace"
    assert _contact_name(SimpleNamespace(first_name="Ada", last_name=None)) == "Ada"


def test_market_prompt_mentions_portfolio_tracks():
    market = _SYS_MAP["market_insight"]
    win = _SYS_MAP["win_faster"]
    assert "PORTFOLIO TRACKS" in market
    assert "ASSUNZIONE" in market
    assert "Portafoglio" in market or "portafoglio" in market
    assert "non ci sono abbastanza dati" in market.lower() or "NON rispondere" in market
    assert "Diagnosi" in win
    assert "Collo di bottiglia" in win
    assert "ASSUNZIONE" in win
    assert "NON ripetere" in market or "NON ripetere" in win


def test_ui_presets_are_exactly_two_in_messages():
    """Primary preset user messages must cover both UI buttons; legacy may remain."""
    for key in _UI_PRESETS:
        assert key in _PRESET_MSG
        assert key in _SYS_MAP


def test_preset_messages_are_short():
    for key, msg in _PRESET_MSG.items():
        assert len(msg) < 320, f"{key} len={len(msg)}"
        assert "task" in msg.lower() or "fasi" in msg.lower() or "tracce" in msg.lower()
