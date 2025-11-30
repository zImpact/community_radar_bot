import html
from typing import Any

import httpx

from communityradarbot.config import TelegramSettings
from communityradarbot.models import CommentEvent


class TelegramClient:
    def __init__(self, settings: TelegramSettings, http_client: httpx.AsyncClient):
        self.settings = settings
        self._http = http_client
        self._base_url = f"https://api.telegram.org/bot{settings.bot_token.get_secret_value()}"

    async def send_comment(self, event: CommentEvent) -> dict[str, Any]:
        text = self._format_comment(event)
        payload = self._build_payload(text)
        response = await self._http.post(
            f"{self._base_url}/sendMessage",
            json=payload,
            timeout=15,
        )
        response.raise_for_status()
        return response.json()

    async def send_text(self, text: str) -> dict[str, Any]:
        payload = self._build_payload(self._escape(text))
        response = await self._http.post(f"{self._base_url}/sendMessage", json=payload, timeout=15)
        response.raise_for_status()
        return response.json()

    def _build_payload(self, text: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": self.settings.chat_id,
            "text": text,
            "parse_mode": self.settings.parse_mode,
            "message_thread_id": self.settings.thread_id,
            "disable_web_page_preview": self.settings.disable_web_page_preview,
            "disable_notification": self.settings.disable_notification,
        }
        return payload

    def _format_comment(self, event: CommentEvent) -> str:
        timestamp = event.created_at.astimezone()
        formatted_ts = timestamp.strftime("%d.%m.%Y %H:%M:%S UTC%z")
        parts = [
            f"<b>Новый комментарий из {event.source.label}</b>",
            f"<b>Автор:</b> {self._format_author(event)}",
            f"<b>Текст:</b> {self._escape(event.text)}",
            f"<b>Дата и время написания:</b> {formatted_ts}",
        ]
        if event.url:
            parts.append(f'<b>Ссылка:</b> <a href="{self._escape(event.url)}">открыть</a>')
        return "\n".join(parts)

    @staticmethod
    def _escape(value: str) -> str:
        return html.escape(value, quote=False)

    def _format_author(self, event: CommentEvent) -> str:
        name = (event.author or "").strip()
        url = (event.author_url or "").strip()
        if url:
            label = name or url.rstrip("/").split("/")[-1] or "автор"
            return f'<a href="{self._escape(url)}">{self._escape(label)}</a>'
        if name:
            return self._escape(name)
        return "неизвестно"
