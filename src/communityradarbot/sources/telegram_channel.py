import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from communityradarbot.config import TelegramSourceSettings
from communityradarbot.models import CommentEvent, Source

LOGGER = logging.getLogger("communityradar.telegram")


class TelegramWebhookHandler:
    def __init__(
        self, settings: TelegramSourceSettings, bot_token: str, http_client: httpx.AsyncClient
    ):
        self.settings = settings
        self._http = http_client
        self._base_url = f"https://api.telegram.org/bot{bot_token}"
        self._discussion_chat_id: int | None = None

    async def prepare(self) -> None:
        if self._discussion_chat_id is not None:
            return
        await self._ensure_discussion_chat_id()

    async def handle_update(self, update: dict[str, Any]) -> CommentEvent | None:
        if self._discussion_chat_id is None:
            await self._ensure_discussion_chat_id()
        return self._update_to_event(update)

    async def _ensure_discussion_chat_id(self) -> None:
        username = (self.settings.channel_username or "").strip()
        if not username:
            raise RuntimeError("Telegram channel_username is empty")
        chat_param = (
            username
            if username.startswith("@") or username.lstrip("-").isdigit()
            else f"@{username}"
        )
        response = await self._http.get(
            f"{self._base_url}/getChat",
            params={"chat_id": chat_param},
            timeout=15,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok", False):
            raise RuntimeError(f"Telegram getChat failed: {payload}")
        chat = payload.get("result") or {}
        linked_chat_id = chat.get("linked_chat_id")
        if linked_chat_id is None:
            raise RuntimeError("Channel has no linked discussion chat (linked_chat_id is empty)")
        self._discussion_chat_id = int(linked_chat_id)
        LOGGER.info(
            "Telegram webhook resolved discussion chat_id=%s for channel=%s",
            self._discussion_chat_id,
            self.settings.channel_username,
        )

    def _update_to_event(self, update: dict[str, Any]) -> CommentEvent | None:
        message = update.get("message")
        if not message:
            LOGGER.debug("Telegram webhook skip: no message in update")
            return None

        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is None:
            LOGGER.debug("Telegram webhook skip: no chat id")
            return None
        if self._discussion_chat_id is not None and not self._chat_matches(chat_id):
            LOGGER.debug(
                "Telegram webhook skip: chat_id=%s does not match discussion=%s",
                chat_id,
                self._discussion_chat_id,
            )
            return None

        channel_post_id = self._resolve_channel_post_id(message)
        if channel_post_id is None:
            LOGGER.debug("Telegram webhook skip: no linked channel post id")
            return None

        text = (message.get("text") or message.get("caption") or "").strip()
        if not text:
            LOGGER.debug("Telegram webhook skip: empty text/caption")
            return None

        message_id = message.get("message_id")
        if message_id is None:
            LOGGER.debug("Telegram webhook skip: no message_id")
            return None

        timestamp = message.get("date")
        if timestamp is None:
            LOGGER.debug("Telegram webhook skip: no date")
            return None
        created_at = datetime.fromtimestamp(int(timestamp), tz=timezone.utc)

        author, author_url = self._format_author(message)
        if author is None and author_url is None:
            LOGGER.debug("Telegram webhook skip: no author")
            return None

        thread_id = message.get("message_thread_id") or self._resolve_reply_to_top(message)
        url = self._build_comment_url(chat_id, message_id, thread_id, channel_post_id)

        return CommentEvent(
            source=Source.TELEGRAM,
            origin_id=str(channel_post_id),
            comment_id=str(message_id),
            text=text,
            author=author,
            author_url=author_url,
            url=url,
            created_at=created_at,
            raw=update,
        )

    @staticmethod
    def _format_author(message: dict[str, Any]) -> tuple[str | None, str | None]:
        sender_chat = message.get("sender_chat") or {}
        if sender_chat:
            username = sender_chat.get("username")
            title = (sender_chat.get("title") or "").strip()
            author_name = title or username
            author_url: str | None = None
            chat_id = sender_chat.get("id")
            if username:
                author_url = f"https://t.me/{username}"
            elif chat_id:
                author_url = f"tg://user?id={chat_id}"
            if author_name or author_url:
                return author_name or author_url, author_url

        sender = message.get("from") or {}
        if not sender:
            return None, None
        username = sender.get("username")
        parts = [
            (sender.get("first_name") or "").strip(),
            (sender.get("last_name") or "").strip(),
        ]
        display_name = " ".join(part for part in parts if part).strip() or username

        author_url = None
        user_id = sender.get("id")
        if username:
            author_url = f"https://t.me/{username}"
        elif user_id:
            author_url = f"tg://user?id={user_id}"

        return display_name or None, author_url

    @staticmethod
    def _resolve_reply_to_top(message: dict[str, Any]) -> int | None:
        reply = message.get("reply_to_message") or {}
        top_id = reply.get("message_thread_id") or reply.get("message_id")
        return int(top_id) if top_id is not None else None

    def _build_comment_url(
        self,
        chat_id: int | str,
        message_id: int,
        thread_id: int | None,
        channel_post_id: int | None,
    ) -> str:
        chat_part = str(chat_id)
        try:
            chat_int = int(chat_id)
            if str(chat_int).startswith("-100"):
                chat_part = str(chat_int)[4:]
            else:
                chat_part = str(abs(chat_int))
        except Exception:
            chat_part = chat_part.lstrip("-")

        post_id = channel_post_id or thread_id
        if self.settings.channel_username and post_id:
            return f"https://t.me/{self.settings.channel_username}/{post_id}?comment={message_id}"
        return f"https://t.me/c/{chat_part}/{message_id}"

    def _chat_matches(self, chat_id: int | str) -> bool:
        try:
            target = int(self._discussion_chat_id or 0)
            incoming = int(chat_id)
        except Exception:
            return False
        return incoming == target or abs(incoming) == abs(target)

    def _resolve_channel_post_id(self, message: dict[str, Any]) -> int | None:
        seen = set()
        current = message.get("reply_to_message")
        username = self._normalize_username(self.settings.channel_username)
        while current and id(current) not in seen:
            seen.add(id(current))
            fwd = current.get("forward_from_chat") or {}
            fwd_id = fwd.get("id")
            fwd_username = self._normalize_username(fwd.get("username"))
            if fwd_id is not None or fwd_username:
                if fwd_username and username and fwd_username == username:
                    return current.get("forward_from_message_id")
                if (
                    fwd_id
                    and self._discussion_chat_id
                    and abs(int(fwd_id)) == abs(int(self._discussion_chat_id))
                ):
                    return current.get("forward_from_message_id")
            current = current.get("reply_to_message")
        return None

    @staticmethod
    def _normalize_username(name: str | None) -> str:
        if not name:
            return ""
        name = name.strip()
        if name.startswith("@"):
            return name[1:].lower()
        return name.lower()
