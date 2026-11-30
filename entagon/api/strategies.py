from fastapi import APIRouter, Depends

from entagon.deps import get_current_user
from entagon.schemas import StrategyOut
from entagon.services import strategies

router = APIRouter(prefix="/strategies", tags=["strategies"])


@router.get("", response_model=list[StrategyOut])
def list_strategies(user=Depends(get_current_user)):
    """Every strategy a bot may run, with the symbols it trades and its stop/target ATRs."""
    return [strategies.get(name).as_dict() for name in strategies.names()]
