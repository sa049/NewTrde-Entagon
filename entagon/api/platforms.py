import time
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from entagon.api.serializers import credential_out
from entagon.config import get_settings
from entagon.db import get_db
from entagon.deps import get_current_user
from entagon.errors import AppError
from entagon.ml import data_fetcher
from entagon.models import Credential, Platform, User
from entagon.schemas import (
    CredentialSummary,
    MarketTestOut,
    PlatformList,
    PlatformOut,
)
from entagon.services import strategies

router = APIRouter(prefix="/platforms", tags=["platforms"])


@router.get("", response_model=PlatformList)
def list_platforms(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    platforms = db.scalars(select(Platform).order_by(Platform.sort_order, Platform.id)).all()
    credentials = db.scalars(
        select(Credential).where(Credential.user_id == user.id).order_by(Credential.environment)
    ).all()
    by_platform: dict[str, list[CredentialSummary]] = {}
    for row in credentials:
        out = credential_out(row)
        by_platform.setdefault(row.platform_id, []).append(
            CredentialSummary(
                id=out.id, environment=out.environment, label=out.label, key_hint=out.key_hint
            )
        )
    return PlatformList(
        items=[
            PlatformOut(
                id=p.id,
                name=p.name,
                kind=p.kind,
                supports_testnet=p.supports_testnet,
                supports_paper=p.supports_paper,
                docs_url=p.docs_url,
                credentials=by_platform.get(p.id, []),
            )
            for p in platforms
        ]
    )


DEFAULT_VENUE = {"crypto": "binance", "forex": "oanda"}


@router.post("/market-test", response_model=MarketTestOut)
def market_test(
    kind: Literal["crypto", "forex"] | None = Query(default=None),
    platform_id: str | None = Query(default=None),
    symbol: str | None = Query(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Probe the real public feed for one market kind and report price and latency.

    Crypto goes to the exchange's public ticker (no key needed); forex goes through the MT5
    terminal, so on a host without one this answers `ok: false` with the terminal's reason.
    """
    if platform_id is None and kind is None:
        raise AppError("market_required", "Pass kind (crypto|forex) or a platform_id.", 422)
    venue = platform_id or DEFAULT_VENUE[kind]
    if platform_id:
        platform = db.get(Platform, platform_id)
        if platform is None:
            raise AppError("platform_not_found", f"No platform {platform_id}.", 404)
        kind = platform.kind
        venue = platform.id
    spec = strategies.get("momentum")
    pair = symbol or (spec.symbols_for(kind) or ("",))[0]
    market = get_settings().crypto_market if kind == "crypto" else "spot"
    started = time.monotonic()
    try:
        price = data_fetcher.fetch_last_price(venue, pair, market)
        ok, error = True, None
    except AppError as exc:
        price, ok, error = None, False, exc.message
    except Exception as exc:  # noqa: BLE001 - a probe reports failures, it does not raise them
        price, ok, error = None, False, f"{type(exc).__name__}: {exc}"
    return MarketTestOut(
        platform_id=venue,
        kind=kind,
        symbol=pair,
        ok=ok,
        price=price,
        latency_ms=int((time.monotonic() - started) * 1000),
        checked_at=datetime.now(timezone.utc),
        error=error,
    )
