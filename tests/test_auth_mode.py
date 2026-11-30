from sqlalchemy import select

from entagon.config import get_settings
from entagon.db import get_session_factory
from entagon.models import User


def _enable_local_mode(monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_disabled", True)


def test_auth_mode_reports_token_required(client):
    assert client.get("/auth-mode").json() == {"token_required": True}


def test_auth_mode_off_serves_without_token(client, monkeypatch):
    _enable_local_mode(monkeypatch)

    assert client.get("/auth-mode").json() == {"token_required": False}
    assert client.get("/api/v1/platforms").status_code == 200
    assert client.get("/api/v1/balances").status_code == 200


def test_no_token_mode_uses_one_local_operator(client, monkeypatch):
    _enable_local_mode(monkeypatch)

    client.get("/api/v1/platforms")
    client.get("/api/v1/balances")

    with get_session_factory()() as session:
        emails = list(session.scalars(select(User.email)))
    assert emails == [get_settings().local_user_email]
