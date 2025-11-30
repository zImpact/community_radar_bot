from datetime import datetime, timezone
from typing import Any

from communityradarbot.models import CommentEvent, Source

COMMENT_NEW_EVENT_TYPES = {
    "wall_reply_new",
    "photo_comment_new",
    "video_comment_new",
    "board_comment_new",
    "market_comment_new",
    "topic_comment_new",
}

COMMENT_DELETE_EVENT_TYPES = {
    "wall_reply_delete",
    "photo_comment_delete",
    "video_comment_delete",
    "board_comment_delete",
    "market_comment_delete",
    "topic_comment_delete",
}


def build_comment_event(update: dict[str, Any], fallback_group_id: int) -> CommentEvent | None:
    event_type = update.get("type")
    if event_type not in COMMENT_NEW_EVENT_TYPES | COMMENT_DELETE_EVENT_TYPES:
        return None

    obj = update.get("object") or {}
    comment_id = obj.get("id")
    if comment_id is None:
        return None

    is_delete = event_type in COMMENT_DELETE_EVENT_TYPES
    author_url = _format_author_url(obj.get("from_id"), fallback_group_id)

    if is_delete:
        text = "Комментарий удалён"
        author = _format_author(obj.get("deleter_id") or obj.get("from_id"))
        created_at = datetime.now(tz=timezone.utc)
        comment_key = f"{comment_id}-deleted"
    else:
        text = (obj.get("text") or "").strip()
        if not text:
            return None
        author = _format_author(obj.get("from_id"))
        created_at = datetime.fromtimestamp(obj.get("date", 0), tz=timezone.utc)
        comment_key = str(comment_id)

    origin_id = _resolve_origin_id(obj, fallback_group_id)
    url = _build_url(obj, origin_id, comment_id)
    return CommentEvent(
        source=Source.VK,
        origin_id=origin_id,
        comment_id=comment_key,
        text=text,
        author=author,
        author_url=author_url,
        url=url,
        created_at=created_at,
        raw=update,
    )


def _format_author(from_id: int | None) -> str | None:
    if from_id is None:
        return None
    prefix = "club" if from_id < 0 else "id"
    return f"https://vk.com/{prefix}{abs(from_id)}"


def _format_author_url(from_id: int | None, fallback_group_id: int) -> str | None:
    if from_id is None:
        return None
    prefix = "club" if from_id < 0 else "id"
    target = abs(from_id) if from_id else abs(fallback_group_id)
    return f"https://vk.com/{prefix}{target}"


def _resolve_origin_id(obj: dict[str, Any], fallback_group_id: int) -> str:
    owner_id = (
        obj.get("owner_id")
        or obj.get("post_owner_id")
        or obj.get("video_owner_id")
        or obj.get("photo_owner_id")
        or obj.get("market_owner_id")
    )
    if owner_id is None:
        owner_id = -abs(fallback_group_id)
    item_id = (
        obj.get("post_id")
        or obj.get("photo_id")
        or obj.get("video_id")
        or obj.get("topic_id")
        or obj.get("market_item_id")
    )
    item_part = item_id if item_id is not None else "unknown"
    return f"{owner_id}:{item_part}"


def _build_url(obj: dict[str, Any], origin_id: str, comment_id: int | str) -> str | None:
    owner_id_str, _, _ = origin_id.partition(":")
    post_id = obj.get("post_id")
    photo_id = obj.get("photo_id")
    video_id = obj.get("video_id")
    topic_id = obj.get("topic_id")
    market_item_id = obj.get("market_item_id")

    if post_id is not None:
        return f"https://vk.com/wall{owner_id_str}_{post_id}?reply={comment_id}"
    if photo_id is not None:
        return f"https://vk.com/photo{owner_id_str}_{photo_id}?reply={comment_id}"
    if video_id is not None:
        return f"https://vk.com/video{owner_id_str}_{video_id}?reply={comment_id}"
    if topic_id is not None:
        return f"https://vk.com/topic{owner_id_str}_{topic_id}?comment={comment_id}"
    if market_item_id is not None:
        return (
            f"https://vk.com/market{owner_id_str}"
            f"?w=product{owner_id_str}_{market_item_id}/comment{comment_id}"
        )

    if owner_id_str:
        return f"https://vk.com/club{abs(int(owner_id_str))}"
    return None
