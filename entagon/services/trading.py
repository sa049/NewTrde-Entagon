from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from entagon.errors import AppError
from entagon.models import Credential, Platform, User

DIRECTION = {"long": 1, "short": -1}


def require_platform(db: Session, platform_id: str) -> Platform:
    platform = db.get(Platform, platform_id)
    if platform is None:
        raise AppError("platform_not_found", f"Unknown platform '{platform_id}'.", 404)
    return platform


def require_credential(db: Session, user: User, platform_id: str, environment: str) -> None:
    """Live and testnet records must belong to a configured account."""
    if environment == "paper":
        return
    exists = db.scalar(
        select(Credential.id).where(
            Credential.user_id == user.id,
            Credential.platform_id == platform_id,
            Credential.environment == environment,
        )
    )
    if exists is None:
        raise AppError(
            "credential_required",
            f"Add a {environment} API key for {platform_id} before recording {environment} trades.",
            409,
            {"platform_id": platform_id, "environment": environment},
        )


def unrealized_pnl(side: str, quantity: Decimal, entry_price: Decimal, mark_price: Decimal) -> Decimal:
    pnl = (Decimal(mark_price) - Decimal(entry_price)) * Decimal(quantity) * DIRECTION[side]
    return pnl.quantize(Decimal("0.00000001"))


def realized_pnl(side: str, quantity: float, entry_price: float, exit_price: float, fees: float) -> Decimal:
    pnl = (Decimal(str(exit_price)) - Decimal(str(entry_price))) * Decimal(str(quantity))
    pnl = pnl * DIRECTION[side] - Decimal(str(fees))
    return pnl.quantize(Decimal("0.00000001"))
