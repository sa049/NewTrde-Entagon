import uuid
from datetime import timedelta

from entagon.main import RateLimiter
from entagon.utils import utcnow
from tests.conftest import create_user


def test_health_endpoints(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["checks"]["platforms"] >= 5
    assert body["checks"]["encryption_key"] is True


def test_missing_token_is_401_with_error_shape(client):
    response = client.get("/api/v1/platforms")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_invalid_token_is_401(client):
    response = client.get(
        "/api/v1/platforms", headers={"Authorization": "Bearer not-a-real-token"}
    )
    assert response.status_code == 401


def test_request_id_header_is_echoed(client, auth):
    response = client.get("/api/v1/platforms", headers={**auth, "X-Request-Id": "abc-123"})
    assert response.status_code == 200
    assert response.headers["X-Request-Id"] == "abc-123"


def test_platform_catalog_is_seeded(client, auth):
    body = client.get("/api/v1/platforms", headers=auth).json()
    ids = {item["id"] for item in body["items"]}
    assert {"binance", "exness", "oanda", "bybit", "kraken"} <= ids
    kinds = {item["id"]: item["kind"] for item in body["items"]}
    assert kinds["binance"] == "crypto"
    assert kinds["exness"] == "forex"
    exness = next(item for item in body["items"] if item["id"] == "exness")
    assert exness["supports_testnet"] is False


def test_validation_error_shape(client, auth):
    response = client.post("/api/v1/positions", headers=auth, json={"platform_id": "binance"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    fields = {item["field"] for item in error["details"]["errors"]}
    assert {"environment", "symbol", "side", "quantity", "entry_price"} <= fields


def test_unknown_field_is_rejected(client, auth):
    response = client.post(
        "/api/v1/positions",
        headers=auth,
        json={
            "platform_id": "binance",
            "environment": "paper",
            "symbol": "BTCUSDT",
            "side": "long",
            "quantity": 1,
            "entry_price": 100,
            "surprise": True,
        },
    )
    assert response.status_code == 422
    assert "surprise" in str(response.json())


def test_unknown_platform_is_404(client, auth):
    response = client.post(
        "/api/v1/positions",
        headers=auth,
        json={
            "platform_id": "nope",
            "environment": "paper",
            "symbol": "BTCUSDT",
            "side": "long",
            "quantity": 1,
            "entry_price": 100,
        },
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "platform_not_found"


def test_not_found_uses_error_shape(client, auth):
    response = client.get(f"/api/v1/positions/{uuid.uuid4()}", headers=auth)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "position_not_found"


def test_rate_limiter_units():
    limiter = RateLimiter(2)
    assert limiter.check("k", 0.0)[0] is True
    assert limiter.check("k", 0.1)[0] is True
    allowed, retry_after = limiter.check("k", 0.2)
    assert allowed is False
    assert retry_after > 0
    assert limiter.check("k", 61.0)[0] is True


def test_two_users_are_isolated(client):
    token_a, _ = create_user()
    token_b, _ = create_user()
    created = client.post(
        "/api/v1/positions",
        headers={"Authorization": f"Bearer {token_a}"},
        json={
            "platform_id": "binance",
            "environment": "paper",
            "symbol": "BTCUSDT",
            "side": "long",
            "quantity": 1,
            "entry_price": 100,
            "opened_at": (utcnow() - timedelta(minutes=1)).isoformat(),
        },
    )
    assert created.status_code == 201
    position_id = created.json()["id"]

    other = client.get(
        f"/api/v1/positions/{position_id}",
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert other.status_code == 404

    listing = client.get(
        "/api/v1/positions", headers={"Authorization": f"Bearer {token_b}"}
    ).json()
    assert listing["items"] == []
