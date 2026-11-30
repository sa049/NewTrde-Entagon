from tests.conftest import create_user


def _create(client, auth, **overrides):
    body = {
        "platform_id": "binance",
        "environment": "testnet",
        "label": "binance testnet",
        "api_key": "test-key-1234",
        "api_secret": "test-secret-abcdef",
    }
    body.update(overrides)
    return client.post("/api/v1/credentials", headers=auth, json=body)


def test_testnet_and_live_are_separate_credentials(client, auth):
    testnet = _create(client, auth)
    assert testnet.status_code == 201, testnet.text
    live = _create(
        client, auth, environment="live", api_key="live-key-9999", api_secret="live-secret-xyz"
    )
    assert live.status_code == 201, live.text

    items = client.get("/api/v1/credentials", headers=auth).json()
    assert {row["environment"] for row in items} == {"testnet", "live"}
    assert {row["key_hint"] for row in items} == {"****1234", "****9999"}

    platforms = client.get("/api/v1/platforms", headers=auth).json()["items"]
    binance = next(p for p in platforms if p["id"] == "binance")
    assert {c["environment"] for c in binance["credentials"]} == {"testnet", "live"}


def test_secret_is_never_returned(client, auth):
    created = _create(client, auth).json()
    assert "api_key" not in created
    assert "api_secret" not in created
    assert "test-secret-abcdef" not in str(created)
    listing = client.get("/api/v1/credentials", headers=auth)
    assert "test-secret-abcdef" not in listing.text
    assert "test-key-1234" not in listing.text


def test_duplicate_environment_is_409(client, auth):
    assert _create(client, auth).status_code == 201
    duplicate = _create(client, auth)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "credential_exists"


def test_testnet_not_supported_on_exness(client, auth):
    response = _create(client, auth, platform_id="exness", environment="testnet")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "environment_not_supported"


def test_paper_credential_needs_no_keys(client, auth):
    response = _create(
        client, auth, environment="paper", api_key=None, api_secret=None, label="paper"
    )
    assert response.status_code == 201, response.text
    assert response.json()["key_hint"] == "paper"


def test_missing_secret_is_validation_error(client, auth):
    response = _create(client, auth, api_secret=None)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_update_and_delete(client, auth):
    credential_id = _create(client, auth).json()["id"]
    renamed = client.patch(
        f"/api/v1/credentials/{credential_id}",
        headers=auth,
        json={"label": "renamed", "api_key": "rotated-key-5555"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["label"] == "renamed"
    assert renamed.json()["key_hint"] == "****5555"

    deleted = client.delete(f"/api/v1/credentials/{credential_id}", headers=auth)
    assert deleted.status_code == 200
    assert client.get(f"/api/v1/credentials/{credential_id}", headers=auth).status_code == 404


def test_other_user_cannot_touch_credential(client):
    token_a, _ = create_user()
    token_b, _ = create_user()
    credential_id = _create(client, {"Authorization": f"Bearer {token_a}"}).json()["id"]
    other = {"Authorization": f"Bearer {token_b}"}
    assert client.get(f"/api/v1/credentials/{credential_id}", headers=other).status_code == 404
    assert client.delete(f"/api/v1/credentials/{credential_id}", headers=other).status_code == 404
    assert client.get("/api/v1/credentials", headers=other).json() == []


def test_idempotent_create_and_conflict(client, auth):
    body = {
        "platform_id": "bybit",
        "environment": "live",
        "label": "bybit live",
        "api_key": "bybit-key-1111",
        "api_secret": "bybit-secret-2222",
    }
    headers = {**auth, "Idempotency-Key": "idem-creds-1"}
    first = client.post("/api/v1/credentials", headers=headers, json=body)
    second = client.post("/api/v1/credentials", headers=headers, json=body)
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]
    assert len(client.get("/api/v1/credentials", headers=auth).json()) == 1

    conflicting = client.post(
        "/api/v1/credentials", headers=headers, json={**body, "label": "different"}
    )
    assert conflicting.status_code == 409
    assert conflicting.json()["error"]["code"] == "idempotency_conflict"
