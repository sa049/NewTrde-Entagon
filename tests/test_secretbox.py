from entagon.config import get_settings
from entagon.secretbox import decrypt, encrypt, key_available, resolve_key


def _no_env_key(monkeypatch, tmp_path):
    settings = get_settings()
    monkeypatch.setattr(settings, "encryption_key", None)
    monkeypatch.setattr(settings, "key_file", str(tmp_path / "keys" / "encryption.key"))
    return tmp_path / "keys" / "encryption.key"


def test_key_file_is_created_on_first_use(monkeypatch, tmp_path):
    path = _no_env_key(monkeypatch, tmp_path)

    assert key_available() is False
    key = resolve_key()

    assert key and path.read_text(encoding="utf-8").strip() == key
    assert path.stat().st_mode & 0o777 == 0o600
    assert key_available() is True
    assert resolve_key() == key


def test_key_file_round_trips_secrets(monkeypatch, tmp_path):
    _no_env_key(monkeypatch, tmp_path)

    sealed = encrypt("binance-secret")

    assert sealed != "binance-secret"
    assert decrypt(sealed) == "binance-secret"


def test_exchange_key_saves_with_only_the_key_file(client, auth, monkeypatch, tmp_path):
    _no_env_key(monkeypatch, tmp_path)

    created = client.post(
        "/api/v1/credentials",
        headers=auth,
        json={
            "platform_id": "binance",
            "environment": "testnet",
            "api_key": "test-key-1234",
            "api_secret": "test-secret-abcdef",
        },
    )

    assert created.status_code == 201, created.text
    rows = client.get("/api/v1/credentials", headers=auth).json()
    assert [row["key_hint"] for row in rows] == ["****1234"]
