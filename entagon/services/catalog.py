"""Reference catalog of supported exchanges and brokers (not user data)."""

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from entagon.models import Platform

PLATFORMS = [
    {
        "id": "binance",
        "name": "Binance",
        "kind": "crypto",
        "supports_testnet": True,
        "supports_paper": True,
        "docs_url": "https://developers.binance.com/docs",
        "sort_order": 10,
    },
    {
        "id": "bybit",
        "name": "Bybit",
        "kind": "crypto",
        "supports_testnet": True,
        "supports_paper": True,
        "docs_url": "https://bybit-exchange.github.io/docs/v5/intro",
        "sort_order": 20,
    },
    {
        "id": "kraken",
        "name": "Kraken",
        "kind": "crypto",
        "supports_testnet": False,
        "supports_paper": True,
        "docs_url": "https://docs.kraken.com/api/",
        "sort_order": 30,
    },
    {
        "id": "oanda",
        "name": "OANDA",
        "kind": "forex",
        "supports_testnet": True,
        "supports_paper": True,
        "docs_url": "https://developer.oanda.com/rest-live-v20/introduction/",
        "sort_order": 40,
    },
    {
        "id": "exness",
        "name": "Exness",
        "kind": "forex",
        "supports_testnet": False,
        "supports_paper": True,
        "docs_url": "https://www.exness.com/",
        "sort_order": 50,
    },
]


def seed_platforms(db: Session) -> int:
    statement = insert(Platform).values(PLATFORMS)
    statement = statement.on_conflict_do_update(
        index_elements=[Platform.id],
        set_={
            "name": statement.excluded.name,
            "kind": statement.excluded.kind,
            "supports_testnet": statement.excluded.supports_testnet,
            "supports_paper": statement.excluded.supports_paper,
            "docs_url": statement.excluded.docs_url,
            "sort_order": statement.excluded.sort_order,
        },
    )
    db.execute(statement)
    db.commit()
    return len(PLATFORMS)


def get_platform(db: Session, platform_id: str) -> Platform | None:
    return db.get(Platform, platform_id)
