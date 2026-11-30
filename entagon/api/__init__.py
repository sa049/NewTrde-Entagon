from fastapi import APIRouter

from entagon.api import balances, bots, brain, credentials, features, news, overview, platforms
from entagon.api import positions, settings, strategies, stream, summaries, trades, worker

api_router = APIRouter()
api_router.include_router(platforms.router)
api_router.include_router(credentials.router)
api_router.include_router(balances.router)
api_router.include_router(positions.router)
api_router.include_router(trades.router)
api_router.include_router(summaries.router)
api_router.include_router(news.router)
api_router.include_router(bots.router)
api_router.include_router(settings.router)
api_router.include_router(overview.router)
api_router.include_router(stream.router)
api_router.include_router(brain.router)
api_router.include_router(strategies.router)
api_router.include_router(worker.router)
api_router.include_router(features.router)
