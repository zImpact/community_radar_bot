import asyncio
import logging
from typing import Any

import httpx

from communityradarbot.config import Settings, get_settings
from communityradarbot.models import CommentEvent
from communityradarbot.sources.steam import SteamCommentsWatcher
from communityradarbot.sources.telegram_channel import TelegramWebhookHandler
from communityradarbot.sources.vk import build_comment_event
from communityradarbot.sources.youtube import YouTubeCommentsWatcher
from communityradarbot.telegram_client import TelegramClient


class CommunityRadarService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.logger = logging.getLogger("communityradar.service")
        self._http: httpx.AsyncClient | None = None
        # self._repository = CommentEventRepository(str(settings.database_url))  # DB disabled
        self._telegram: TelegramClient | None = None
        self._telegram_webhook: TelegramWebhookHandler | None = None
        self._tasks: list[asyncio.Task] = []
        self._memory_seen: set[tuple[str, str]] = set()  # (source, comment_id)

    async def start(self) -> None:
        if self._http is not None:
            return

        timeout = httpx.Timeout(self.settings.http_timeout_seconds)
        self._http = httpx.AsyncClient(
            timeout=timeout,
            headers={"User-Agent": self.settings.app_name},
        )
        # await self._repository.connect()  # DB disabled
        self._telegram = TelegramClient(self.settings.telegram, self._http)
        await self._init_telegram_webhook()
        await self._start_watchers()

        self.logger.info("Service started (callback mode)")

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                continue
        self._tasks.clear()

        if self._http is not None:
            await self._http.aclose()
            self._http = None

        # await self._repository.close()  # DB disabled
        self._telegram = None
        self._telegram_webhook = None

    async def handle_comment_event(self, event: CommentEvent) -> None:
        await self._handle_event(event)

    async def _handle_event(self, event: CommentEvent) -> None:
        key = (event.source.value, event.comment_id)
        if key in self._memory_seen:
            return
        self._memory_seen.add(key)
        if self._telegram is None:
            self.logger.debug("Telegram is disabled, dropping event %s", event.comment_id)
            return
        try:
            await self._telegram.send_comment(event)
        except httpx.HTTPError as exc:  # pragma: no cover - network error path
            self.logger.warning("Failed to send comment to Telegram: %s", exc)

    async def handle_vk_callback(self, payload: dict[str, Any]) -> tuple[str, int]:
        secret = payload.get("secret")
        if secret != self.settings.vk.secret.get_secret_value():
            return "forbidden", 403

        group_id = int(payload.get("group_id") or 0)
        if group_id != self.settings.vk.group_id:
            return "forbidden", 403

        event_type = payload.get("type")
        if event_type == "confirmation":
            return self.settings.vk.confirmation_code, 200

        if event_type is None:
            return "ok", 200

        event = build_comment_event(payload, fallback_group_id=self.settings.vk.group_id)
        if event:
            await self._enrich_author(event)
            await self._handle_event(event)

        return "ok", 200

    async def handle_telegram_webhook(self, payload: dict[str, Any]) -> tuple[str, int]:
        settings = self.settings.telegram_source
        if settings is None:
            self.logger.debug("Telegram webhook received but source is disabled")
            return "telegram source disabled", 404

        if self._telegram_webhook is None:
            if self._http is None:
                self.logger.warning("Telegram webhook received but service HTTP client not ready")
                return "service not ready", 503
            await self._init_telegram_webhook()

        if self._telegram_webhook is None:
            self.logger.error("Telegram webhook handler is not initialised")
            return "telegram source not initialised", 500

        self.logger.info("Telegram webhook payload received")
        event = await self._telegram_webhook.handle_update(payload)
        if event:
            self.logger.info(
                "Telegram webhook accepted message_id=%s chat=%s",
                event.comment_id,
                event.origin_id,
            )
            await self._handle_event(event)
        else:
            self.logger.debug("Telegram webhook skipped update: no event parsed")
        return "ok", 200

    async def health(self) -> dict[str, Any]:
        return {
            "app": self.settings.app_name,
            "mode": "callback",
            "comments_processed": len(self._memory_seen),
        }

    async def _enrich_author(self, event: CommentEvent) -> None:
        token = self.settings.vk.token
        if self._http is None:
            return

        raw = event.raw or {}
        obj = raw.get("object") or {}
        from_id = obj.get("from_id") or obj.get("deleter_id")
        if from_id is None:
            return

        try:
            if int(from_id) > 0:
                params = {
                    "user_ids": from_id,
                    "access_token": token.get_secret_value(),
                    "v": self.settings.vk.api_version,
                    "fields": "screen_name",
                }
                response = await self._http.get(
                    "https://api.vk.com/method/users.get", params=params
                )
                response.raise_for_status()
                data = response.json().get("response") or []
                if data:
                    first = data[0].get("first_name") or ""
                    last = data[0].get("last_name") or ""
                    name = (first + " " + last).strip()
                    screen_name = data[0].get("screen_name")
                    event.author = name or screen_name or event.author
                    if screen_name:
                        event.author_url = f"https://vk.com/{screen_name}"
                    else:
                        event.author_url = f"https://vk.com/id{from_id}"
            else:
                params = {
                    "group_ids": abs(int(from_id)),
                    "access_token": token.get_secret_value(),
                    "v": self.settings.vk.api_version,
                }
                response = await self._http.get(
                    "https://api.vk.com/method/groups.getById", params=params
                )
                response.raise_for_status()
                data = response.json().get("response") or []
                if data:
                    name = data[0].get("name")
                    screen_name = data[0].get("screen_name") or f"club{abs(int(from_id))}"
                    event.author = name or event.author
                    event.author_url = f"https://vk.com/{screen_name}"
        except Exception:  # pragma: no cover - network errors
            self.logger.debug("Failed to resolve VK author for %s", from_id, exc_info=True)

    async def _start_watchers(self) -> None:
        if self._http is None:
            return
        if self.settings.youtube:
            yt_watcher = YouTubeCommentsWatcher(
                settings=self.settings.youtube, http_client=self._http, handler=self._handle_event
            )
            task = asyncio.create_task(yt_watcher.run(), name="youtube-comments")
            self._tasks.append(task)
            self.logger.info(
                "YouTube watcher enabled for channel_id=%s", self.settings.youtube.channel_id
            )
        if self.settings.steam:
            steam_watcher = SteamCommentsWatcher(
                settings=self.settings.steam, http_client=self._http, handler=self._handle_event
            )
            task = asyncio.create_task(steam_watcher.run(), name="steam-comments")
            self._tasks.append(task)
            self.logger.info("Steam watcher enabled for steamid=%s", self.settings.steam.steamid64)

    async def _init_telegram_webhook(self) -> None:
        if self._http is None or not self.settings.telegram_source:
            return
        token = self.settings.telegram_source.bot_token or self.settings.telegram.bot_token
        try:
            handler = TelegramWebhookHandler(
                settings=self.settings.telegram_source,
                bot_token=token.get_secret_value(),
                http_client=self._http,
            )
            await handler.prepare()
            self._telegram_webhook = handler
            self.logger.info(
                "Telegram webhook source enabled for channel=%s",
                self.settings.telegram_source.channel_username,
            )
        except Exception:
            self.logger.exception("Failed to initialise Telegram webhook source")


def create_service(settings: Settings | None = None) -> CommunityRadarService:
    return CommunityRadarService(settings=settings or get_settings())
