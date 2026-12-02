"""Unit tests for Plaud _parse_start_time (Europe/Rome naive ISO → UTC)."""

from datetime import datetime, timezone

from app.services.plaud_account_sync import _parse_start_time


def test_parse_start_time_epoch_seconds_utc():
    # 2024-06-15 12:00:00 UTC
    dt = _parse_start_time({"start_time": 1718452800})
    assert dt == datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)


def test_parse_start_time_epoch_ms_utc():
    dt = _parse_start_time({"ctime": 1718452800000})
    assert dt == datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)


def test_parse_start_time_iso_z_keeps_utc():
    dt = _parse_start_time({"start_time": "2024-06-15T12:00:00Z"})
    assert dt == datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)


def test_parse_start_time_iso_offset_converts_to_utc():
    # CEST (UTC+2) in June
    dt = _parse_start_time({"start_at": "2024-06-15T14:00:00+02:00"})
    assert dt == datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)


def test_parse_start_time_naive_iso_as_rome_cest():
    # Summer: Europe/Rome is CEST (UTC+2). 14:00 Rome → 12:00 UTC.
    dt = _parse_start_time({"begin_time": "2024-06-15T14:00:00"})
    assert dt == datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)


def test_parse_start_time_naive_iso_as_rome_cet():
    # Winter: Europe/Rome is CET (UTC+1). 14:00 Rome → 13:00 UTC.
    dt = _parse_start_time({"start_time": "2024-01-15T14:00:00"})
    assert dt == datetime(2024, 1, 15, 13, 0, tzinfo=timezone.utc)


def test_parse_start_time_falls_back_to_listing():
    dt = _parse_start_time({}, {"created_at": "2024-06-15T14:00:00"})
    assert dt == datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)
