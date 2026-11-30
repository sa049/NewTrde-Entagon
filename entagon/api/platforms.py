from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from entagon.api.serializers import credential_out
from entagon.db import get_db
from entagon.deps import get_current_user
from entagon.models import Credential, Platform, User
from entagon.schemas import CredentialSummary, PlatformList, PlatformOut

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
