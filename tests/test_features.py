"""Feature board: statuses follow the real switches, so a flip in the UI shows up here."""

from datetime import datetime, timezone

from sqlalchemy import select

from entagon.db import get_session_factory
from entagon.models import ModelArtifact, User
from entagon.security import hash_token


def _by_key(payload: dict) -> dict:
    return {item["key"]: item for item in payload["items"]}


def test_feature_board_reports_every_switch_and_counts_them(client, auth):
    response = client.get("/api/v1/features", headers=auth)
    assert response.status_code == 200, response.text
    payload = response.json()

    items = payload["items"]
    assert len(items) >= 18
    assert payload["on_count"] + payload["off_count"] == len(items)
    assert payload["on_count"] == sum(1 for item in items if item["on"])
    assert {item["group"] for item in items} == {
        "Trading",
        "AI brain",
        "Signals",
        "Risk guardrails",
    }
    assert len({item["key"] for item in items}) == len(items)
    assert all(item["detail"] and item["hint"] for item in items)


def test_a_fresh_desk_has_bot_trading_off_and_ai_key_off(client, auth):
    features = _by_key(client.get("/api/v1/features", headers=auth).json())
    assert features["bot_trading"]["on"] is False
    assert features["ai_ea"]["on"] is False
    assert features["ai_key"]["on"] is False


def test_arming_a_bot_and_saving_a_key_turns_those_switches_on(client, auth):
    saved = client.put(
        "/api/v1/settings",
        headers=auth,
        json={"ai_provider": "openai", "ai_model": "gpt-4o-mini", "ai_api_key": "sk-test-12345678"},
    )
    assert saved.status_code == 200, saved.text
    armed = client.patch(
        "/api/v1/bots/binance",
        headers=auth,
        json={"environment": "paper", "strategy": "breakout", "enabled": True, "ai_enabled": True},
    )
    assert armed.status_code == 200, armed.text

    payload = client.get("/api/v1/features", headers=auth).json()
    features = _by_key(payload)
    assert features["bot_trading"]["on"] is True
    assert "binance" in features["bot_trading"]["detail"]
    assert features["ai_ea"]["on"] is True
    assert features["ai_key"]["on"] is True
    assert features["ai_key"]["detail"].startswith("openai / gpt-4o-mini")
    assert payload["on_count"] >= 3


def test_a_trained_model_turns_the_ml_switch_on(client, auth):
    token = auth["Authorization"].split()[1]
    session = get_session_factory()()
    try:
        user = session.scalar(select(User).where(User.token_hash == hash_token(token)))
        session.add(
            ModelArtifact(
                user_id=user.id,
                symbol="BTC/USDT",
                timeframe="1h",
                horizon=5,
                version="abc123",
                path="/tmp/abc123.pkl",
                metrics={"auc": 0.61},
                trained_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
            )
        )
        session.commit()
    finally:
        session.close()

    features = _by_key(client.get("/api/v1/features", headers=auth).json())
    assert features["ml_model"]["on"] is True
    assert "BTC/USDT 1h" in features["ml_model"]["detail"]
    assert "2026-11-01" in features["ml_model"]["detail"]


def test_feature_board_requires_auth(client):
    assert client.get("/api/v1/features").status_code in (401, 403)


def test_feature_details_pluralise_instead_of_using_day_s(client, auth):
    """A detail line reads "3 open positions", never "3 open position(s)"."""
    from entagon.api.features import _plural

    assert _plural(1, "headline") == "1 headline"
    assert _plural(3, "open position") == "3 open positions"
    assert _plural(7, "day") == "7 days"

    features = _by_key(client.get("/api/v1/features", headers=auth).json())
    details = " ".join(item["detail"] for item in features.values())
    assert "(s)" not in details
    assert features["max_positions"]["detail"].startswith("At most ")
    assert features["max_positions"]["detail"].endswith(" at once.")
    assert "position" in features["max_positions"]["detail"]
