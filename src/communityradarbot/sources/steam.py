import asyncio
import html
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from html import unescape

import httpx

from communityradarbot.config import SteamSettings
from communityradarbot.models import CommentEvent, Source

LOGGER = logging.getLogger("communityradar.steam")


class SteamCommentsWatcher:
    def __init__(
        self,
        settings: SteamSettings,
        http_client: httpx.AsyncClient,
        handler: Callable[[CommentEvent], Awaitable[None]],
    ):
        self.settings = settings
        self._http = http_client
        self._handler = handler
        self._stop_event = asyncio.Event()
        self._seen_ids: set[str] = set()
        self._last_timestamp: datetime | None = None
        self._start_time = datetime.now(tz=timezone.utc)

    async def stop(self) -> None:
        self._stop_event.set()

    async def run(self) -> None:
        LOGGER.info(
            "Steam watcher started for steamid=%s, interval=%ss",
            self.settings.steamid64,
            self.settings.poll_interval_seconds,
        )

        while not self._stop_event.is_set():
            try:
                targets = await self._fetch_targets()
                events: list[CommentEvent] = []
                max_ts = self._last_timestamp or self._start_time
                for thread_type, target_id in targets:
                    evts, ts_hint = await self._fetch_comments(thread_type, target_id)
                    events.extend(evts)
                    if ts_hint:
                        max_ts = max(max_ts, ts_hint)
                events.sort(key=lambda e: e.created_at)

                if self._last_timestamp is None:
                    for evt in events:
                        self._seen_ids.add(evt.comment_id)
                        max_ts = max(max_ts, evt.created_at)

                    self._last_timestamp = max(
                        max_ts, self._start_time, datetime.now(tz=timezone.utc)
                    )
                    LOGGER.info(
                        "Steam watcher warm-up: cached %s comments, last_ts=%s",
                        len(events),
                        self._last_timestamp,
                    )
                else:
                    sent = 0
                    for event in events:
                        if event.created_at <= (self._last_timestamp or self._start_time):
                            continue
                        if event.comment_id in self._seen_ids:
                            continue
                        self._seen_ids.add(event.comment_id)
                        await self._handler(event)
                        self._last_timestamp = max(self._last_timestamp, event.created_at)
                        sent += 1
                    if sent:
                        LOGGER.info(
                            "Steam watcher sent %s new comments; last_ts=%s",
                            sent,
                            self._last_timestamp,
                        )
            except asyncio.CancelledError:
                break
            except Exception:
                LOGGER.exception("Steam watcher poll failed; retrying soon")
                await asyncio.sleep(5)
            await asyncio.sleep(self.settings.poll_interval_seconds)

    async def _fetch_targets(self) -> list[tuple[str, str]]:
        targets: list[tuple[str, str]] = [("Profile", self.settings.steamid64)]
        try:
            published_ids = await self._discover_published_files()
            targets.extend([("PublishedFile_Public", pfid) for pfid in published_ids])
        except Exception:
            LOGGER.exception("Steam published files discovery failed")
        return targets

    async def _discover_published_files(self) -> list[str]:
        url = f"https://steamcommunity.com/profiles/{self.settings.steamid64}/myworkshopfiles/"
        params = {
            "appid": 0,
            "browsefilter": "myfiles",
            "view": "grid",
            "l": "english",
        }
        resp = await self._http.get(url, params=params)
        resp.raise_for_status()
        html_body = unescape(resp.text)
        pattern = re.compile(r'data-publishedfileid="(?P<pfid>\d+)"')
        return list({m.group("pfid") for m in pattern.finditer(html_body)})

    async def _fetch_comments(
        self, thread_type: str, target_id: str
    ) -> tuple[list[CommentEvent], datetime | None]:
        if thread_type == "PublishedFile_Public":
            path = f"{thread_type}/render/{self.settings.steamid64}/{target_id}/"
        else:
            path = f"{thread_type}/render/{target_id}/-1/"
        url = f"https://steamcommunity.com/comment/{path}"
        params: dict[str, str | int | float | bool | None | list[str]] = {
            "start": 0,
            "count": 30,
            "l": "english",
        }
        resp = await self._http.get(url, params=params)
        resp.raise_for_status()
        payload = resp.json()
        if not payload.get("success", True):
            LOGGER.debug(
                "Steam render failed for %s:%s payload=%s", thread_type, target_id, payload
            )
            return [], None
        html_blob = html.unescape(payload.get("comments_html") or "")
        events = self._parse_comments_html(html_blob, thread_type, target_id)
        if not events:
            LOGGER.warning(
                "Steam parser: no comments parsed for %s:%s (len=%s)",
                thread_type,
                target_id,
                len(html_blob),
            )
        ts_hint = payload.get("timelastpost")
        ts_dt = datetime.fromtimestamp(ts_hint, tz=timezone.utc) if ts_hint else None
        return events, ts_dt

    def _parse_comments_html(
        self, content: str, thread_type: str, target_id: str
    ) -> list[CommentEvent]:
        events: list[CommentEvent] = []
        pattern = re.compile(
            r'id="comment_(?P<cid>\d+)"[^>]*'
            r'.*?data-timestamp="(?P<ts>\d+)"[^>]*'
            r'.*?class="hoverunderline commentthread_author_link"[^>]*'
            r'href="(?P<link>[^"]+)"[^>]*>\s*(?P<name>.*?)\s*</a>'
            r'.*?class="commentthread_comment_text"[^>]*>\s*(?P<text>.*?)\s*</div>',
            flags=re.DOTALL | re.IGNORECASE,
        )
        for match in pattern.finditer(content):
            cid = match.group("cid")
            ts_val = int(match.group("ts"))
            author_url = match.group("link")
            author_name = self._strip_tags(html.unescape(match.group("name").strip()))
            text_raw = self._strip_tags(html.unescape(match.group("text").strip()))
            if "needs_content_check" in match.group("text"):
                continue
            created_at = datetime.fromtimestamp(ts_val, tz=timezone.utc)
            if not text_raw:
                continue
            events.append(
                CommentEvent(
                    source=Source.STEAM,
                    origin_id=f"{thread_type}:{target_id}",
                    comment_id=str(cid),
                    text=text_raw,
                    author=author_name or author_url,
                    author_url=author_url,
                    url=self._build_comment_url(thread_type, target_id, cid),
                    created_at=created_at,
                    raw={"thread_type": thread_type, "target_id": target_id},
                )
            )
        return events

    @staticmethod
    def _strip_tags(value: str) -> str:
        no_tags = re.sub(r"<[^>]+>", "", value)
        return " ".join(no_tags.split()).strip()

    def _build_comment_url(self, thread_type: str, target_id: str, comment_id: str) -> str:
        if thread_type == "Profile":
            return (
                f"https://steamcommunity.com/profiles/{self.settings.steamid64}/posts/{comment_id}"
            )
        if thread_type == "PublishedFile_Public":
            return (
                "https://steamcommunity.com/sharedfiles/"
                f"filedetails/?id={target_id}&commentid={comment_id}"
            )
        return (
            f"https://steamcommunity.com/comment/{thread_type}/render/{target_id}/-1/"
            f"?commentid={comment_id}"
        )
