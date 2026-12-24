from __future__ import annotations

import time

import pytest

from backend.auth import InitDataError, build_init_data, parse_referrer_id, validate_init_data


def test_init_data_roundtrip_and_start_param():
    token = "12345:ABCdef"
    user = {"id": 500100200, "first_name": "Аня", "username": "anya"}
    raw = build_init_data(user, token, start_param="ref_500100200")
    parsed = validate_init_data(raw, token)
    assert parsed["user"] == user
    assert parsed["start_param"] == "ref_500100200"
    assert parsed["auth_date"] > 0


def test_init_data_tamper_fails():
    token = "12345:ABCdef"
    raw = build_init_data({"id": 500100200, "first_name": "Аня"}, token)
    tampered = raw.replace("500100200", "500100201")
    with pytest.raises(InitDataError):
        validate_init_data(tampered, token)


def test_init_data_wrong_token_fails():
    raw = build_init_data({"id": 500100200}, "token-one")
    with pytest.raises(InitDataError):
        validate_init_data(raw, "token-two")


def test_init_data_expired():
    raw = build_init_data({"id": 500100200}, "token", auth_date=int(time.time()) - 90000)
    with pytest.raises(InitDataError):
        validate_init_data(raw, "token", max_age_seconds=3600)


def test_init_data_empty_or_broken():
    for value in ["", "hash=abc", "user=not-json&auth_date=1&hash=deadbeef"]:
        with pytest.raises(InitDataError):
            validate_init_data(value, "token")


@pytest.mark.parametrize(
    ("param", "expected"),
    [
        ("ref_123", 123),
        ("ref_500100200", 500100200),
        ("ref_0", None),
        ("ref_abc", None),
        ("ref_", None),
        ("admin", None),
        ("ref_123_extra", None),
        (None, None),
    ],
)
def test_parse_referrer_id(param, expected):
    assert parse_referrer_id(param) == expected
