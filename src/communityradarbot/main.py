import logging
from typing import Annotated, Any

from fastapi import Depends, FastAPI
from fastapi.responses import PlainTextResponse

from communityradarbot.config import get_settings
from communityradarbot.services import CommunityRadarService, create_service

logging.basicConfig(level=logging.INFO)

settings = get_settings()
service = create_service(settings)

app = FastAPI(title=settings.app_name)


def get_service() -> CommunityRadarService:
    return service


@app.on_event("startup")
async def _startup() -> None:
    await service.start()


@app.on_event("shutdown")
async def _shutdown() -> None:
    await service.stop()


@app.get("/health")
async def health(
    svc: Annotated[CommunityRadarService, Depends(get_service)],
) -> dict[str, Any]:
    return await svc.health()


@app.post("/vk-callback", response_class=PlainTextResponse)
async def vk_callback(
    payload: dict[str, Any],
    svc: Annotated[CommunityRadarService, Depends(get_service)],
) -> PlainTextResponse:
    text, status = await svc.handle_vk_callback(payload)
    return PlainTextResponse(content=text, status_code=status)


@app.post("/telegram-webhook", response_class=PlainTextResponse)
async def telegram_webhook(
    payload: dict[str, Any],
    svc: Annotated[CommunityRadarService, Depends(get_service)],
) -> PlainTextResponse:
    text, status = await svc.handle_telegram_webhook(payload)
    return PlainTextResponse(content=text, status_code=status)
