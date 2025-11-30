import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import httpx

from communityradarbot.config import YouTubeSettings
from communityradarbot.models import CommentEvent, Source

LOGGER = logging.getLogger("communityradar.youtube")


class YouTubeCommentsWatcher:
    def __init__(
        self,
        settings: YouTubeSettings,
        http_client: httpx.AsyncClient,
        handler: Callable[[CommentEvent], Awaitable[None]],
    ):
        self.settings = settings
        self._http = http_client
        self._handler = handler
        self._stop_event = asyncio.Event()
        self._seen_ids: set[str] = set()
        self._initialized = False

    async def stop(self) -> None:
        self._stop_event.set()

    async def run(self) -> None:
        LOGGER.info(
            "YouTube watcher started for channel_id=%s, interval=%ss",
            self.settings.channel_id,
            self.settings.poll_interval_seconds,
        )
        while not self._stop_event.is_set():
            try:
                comments = await self._fetch_latest_comments()
                if not self._initialized:
                    self._seen_ids.update(evt.comment_id for evt in comments)
                    self._initialized = True
                else:
                    for event in comments:
                        if event.comment_id in self._seen_ids:
                            continue
                        self._seen_ids.add(event.comment_id)
                        await self._handler(event)
            except asyncio.CancelledError:
                break
            except Exception:
                LOGGER.exception("YouTube poll failed; retrying soon")
                await asyncio.sleep(5)
            await asyncio.sleep(self.settings.poll_interval_seconds)

    async def _fetch_latest_comments(self) -> list[CommentEvent]:
        params: dict[str, str | int] = {
            "part": "snippet",
            "allThreadsRelatedToChannelId": self.settings.channel_id,
            "order": "time",
            "maxResults": self.settings.max_results,
            "key": self.settings.api_key.get_secret_value(),
        }
        response = await self._http.get(
            "https://www.googleapis.com/youtube/v3/commentThreads", params=params
        )
        response.raise_for_status()
        data = response.json()
        items = data.get("items") or []
        events: list[CommentEvent] = []
        for item in items:
            try:
                evt = self._to_event(item)
            except Exception:
                evt = None
            if evt:
                events.append(evt)
        return events

    def _to_event(self, item: dict[str, Any]) -> CommentEvent | None:
        snippet = (item.get("snippet") or {}).get("topLevelComment") or {}
        sn = snippet.get("snippet") or {}
        comment_id = snippet.get("id") or item.get("id")
        if not comment_id:
            return None

        text = (sn.get("textOriginal") or "").strip()
        if not text:
            return None

        published_at = sn.get("publishedAt") or sn.get("updatedAt")
        if not published_at:
            return None
        created_at = datetime.fromisoformat(published_at.replace("Z", "+00:00")).astimezone(
            timezone.utc
        )

        author_name = sn.get("authorDisplayName")
        author_channel = ((sn.get("authorChannelId") or {}).get("value")) or None
        author_url = f"https://www.youtube.com/channel/{author_channel}" if author_channel else None
        video_id = sn.get("videoId") or (item.get("snippet") or {}).get("videoId")
        url = f"https://www.youtube.com/watch?v={video_id}&lc={comment_id}" if video_id else None

        return CommentEvent(
            source=Source.YOUTUBE,
            origin_id=str(video_id or ""),
            comment_id=str(comment_id),
            text=text,
            author=author_name,
            author_url=author_url,
            url=url,
            created_at=created_at,
            raw=item,
        )
