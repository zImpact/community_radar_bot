from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any


class Source(str, Enum):
    YOUTUBE = "youtube"
    VK = "vk"
    TELEGRAM = "telegram"
    STEAM = "steam"

    @property
    def label(self) -> str:
        return {
            Source.YOUTUBE: "YouTube",
            Source.VK: "VK",
            Source.TELEGRAM: "Telegram",
            Source.STEAM: "Steam",
        }.get(self, self.value)


@dataclass(slots=True)
class CommentEvent:
    source: Source
    origin_id: str
    comment_id: str
    text: str
    author: str | None
    created_at: datetime
    url: str | None = None
    author_url: str | None = None
    raw: dict[str, Any] | None = None
