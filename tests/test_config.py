from entagon.config import Settings


def test_blank_optional_env_is_unset(monkeypatch, tmp_path):
    # `.env.example` ships blank optional lines; a copy must load, not crash on `int`.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENTAGON_MT5_LOGIN", "")
    monkeypatch.setenv("ENTAGON_MT5_SERVER", "")
    monkeypatch.setenv("ENTAGON_RATE_LIMIT_PER_MINUTE", "120")

    settings = Settings()

    assert settings.mt5_login is None
    assert settings.mt5_server is None
    assert settings.rate_limit_per_minute == 120
