import os
import uuid
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
TEST_DB = "entagon_test"
ADMIN_URL = "postgresql+psycopg://ubuntu:ubuntu@localhost:5432/postgres"
TEST_URL = f"postgresql+psycopg://ubuntu:ubuntu@localhost:5432/{TEST_DB}"

os.environ["ENTAGON_DATABASE_URL"] = TEST_URL
os.environ["ENTAGON_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["ENTAGON_RATE_LIMIT_PER_MINUTE"] = "100000"
os.environ["ENTAGON_AUTH_DISABLED"] = "false"
os.environ["ENTAGON_STREAM_INTERVAL_SECONDS"] = "0"
os.environ["ENTAGON_MODEL_DIR"] = str(ROOT / ".pytest_cache" / "models")
os.environ["ENTAGON_CACHE_DIR"] = str(ROOT / ".pytest_cache" / "candles")
os.environ["ENTAGON_TRADE_HISTORY_PATH"] = str(ROOT / ".pytest_cache" / "trade_history.csv")

from entagon.config import get_settings  # noqa: E402

get_settings.cache_clear()

from entagon.db import get_session_factory  # noqa: E402
from entagon.main import app  # noqa: E402
from entagon.models import User  # noqa: E402
from entagon.security import hash_token, new_token  # noqa: E402

CLEARED_TABLES = (
    "users, credentials, bots, balances, positions, trades, "
    "news_items, user_settings, idempotency_keys, market_prices, "
    "order_records, brain_runs, model_artifacts, risk_pauses, worker_runs"
)


@pytest.fixture(scope="session")
def engine():
    from alembic import command
    from alembic.config import Config

    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{TEST_DB}"'))

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(config, "head")

    test_engine = create_engine(TEST_URL)
    yield test_engine
    test_engine.dispose()
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture(autouse=True)
def clean_database(engine):
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {CLEARED_TABLES} RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture
def client(engine):
    with TestClient(app) as test_client:
        yield test_client


def create_user(email: str | None = None, name: str = "Operator") -> tuple[str, uuid.UUID]:
    token = new_token()
    with get_session_factory()() as session:
        user = User(
            email=email or f"op-{uuid.uuid4().hex[:8]}@example.com",
            display_name=name,
            token_hash=hash_token(token),
        )
        session.add(user)
        session.commit()
        return token, user.id


@pytest.fixture
def auth() -> dict[str, str]:
    token, _ = create_user()
    return {"Authorization": f"Bearer {token}"}
